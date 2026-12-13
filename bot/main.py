from __future__ import annotations

import asyncio
import contextlib
import logging
import os

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.utils.callback_answer import CallbackAnswerMiddleware

from bot.db.database import Database
from bot.db.fsm_storage import SQLiteFSMStorage
from bot.handlers import admin, survey
from bot.middlewares import AntiSpamMiddleware
from bot.services.outbox_worker import run_outbox_worker
from bot.services.recovery_worker import run_recovery_worker
from bot.settings import load_content_config, load_env_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def create_health_app() -> web.Application:
    """Create lightweight HTTP app for PaaS health checks and anti-sleep pings."""
    app = web.Application()

    async def handle_root(_request: web.Request) -> web.Response:
        return web.Response(text="OK", status=200)

    async def handle_health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"}, status=200)

    app.router.add_get("/", handle_root)
    app.router.add_get("/health", handle_health)
    return app


async def main() -> None:
    settings = load_env_settings()
    content = load_content_config(settings.content_config_path)

    db = Database(settings.db_path)
    await db.connect()
    storage = SQLiteFSMStorage(db)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )

    dp = Dispatcher(storage=storage)
    dp["db"] = db
    dp["settings"] = settings
    dp["content"] = content

    antispam = AntiSpamMiddleware()
    dp.message.outer_middleware(antispam)
    dp.callback_query.outer_middleware(antispam)
    dp.callback_query.middleware(CallbackAnswerMiddleware())
    dp.include_router(survey.router)
    dp.include_router(admin.router)
    dp.include_router(admin.idle_router)
    dp.include_router(survey.fallback_router)

    background_tasks: list[asyncio.Task[None]] = []
    health_runner: web.AppRunner | None = None

    @dp.startup()
    async def on_startup() -> None:
        nonlocal health_runner
        logger.info("Starting background workers (admins=%s)", settings.admin_chat_ids)
        background_tasks.append(
            asyncio.create_task(
                run_outbox_worker(bot, db, settings, content),
                name="outbox_worker",
            )
        )
        background_tasks.append(
            asyncio.create_task(
                run_recovery_worker(bot, db, settings, content, storage),
                name="recovery_worker",
            )
        )
        port_raw = os.getenv("PORT", "").strip()
        if port_raw.isdigit():
            port = int(port_raw)
            health_runner = web.AppRunner(create_health_app())
            await health_runner.setup()
            site = web.TCPSite(health_runner, "0.0.0.0", port)
            await site.start()
            logger.info("Healthcheck HTTP server listening on 0.0.0.0:%s", port)

    @dp.shutdown()
    async def on_shutdown() -> None:
        logger.info("Shutting down background workers")
        for task in background_tasks:
            task.cancel()
        for task in background_tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if health_runner is not None:
            await health_runner.cleanup()
        await db.close()

    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
