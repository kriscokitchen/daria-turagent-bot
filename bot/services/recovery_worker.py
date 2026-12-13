from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.storage.base import BaseStorage, StorageKey

from bot.db.database import Database
from bot.keyboards.survey_kb import agent_dative_name, build_recovery_kb
from bot.settings import ContentConfig, EnvSettings

logger = logging.getLogger(__name__)


async def process_abandoned_sessions(
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    fsm_storage: BaseStorage,
    *,
    now: float | None = None,
) -> int:
    """Send at most one gentle reminder to users stuck mid-survey."""
    older_than_sec = settings.reminder_delay_minutes * 60
    sessions = await db.get_abandoned_sessions(older_than_sec, now=now)
    sent_count = 0
    bot_id = bot.id

    for session in sessions:
        user_id = int(session["user_id"])
        chat_id = int(session["chat_id"])

        marked = await db.mark_reminder_sent(user_id)
        if not marked:
            continue

        key = StorageKey(bot_id=bot_id, chat_id=chat_id, user_id=user_id)
        current_state = await fsm_storage.get_state(key)
        if not current_state or not current_state.startswith("SurveyStates:"):
            continue

        dative = agent_dative_name(content.agent.name)
        text = (
            "Вижу, вы отвлеклись по пути 😊\n\n"
            "До конца анкеты осталось совсем немного, а сразу после неё я открою "
            f"полезную памятку по стране и передам запрос {dative}.\n\n"
            "Продолжим с того же места или хотите написать напрямую?"
        )

        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=build_recovery_kb(content),
            )
            sent_count += 1
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            logger.info("Cannot send recovery message to user %s: %s", user_id, exc)
        except Exception:
            logger.exception("Unexpected error sending recovery message to %s", user_id)

    return sent_count


async def run_recovery_worker(
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    fsm_storage: BaseStorage,
    *,
    poll_interval: float = 30.0,
) -> None:
    """Periodically check for stalled survey sessions and send one reminder."""
    logger.info("Recovery worker started")
    try:
        while True:
            try:
                await process_abandoned_sessions(
                    bot, db, settings, content, fsm_storage
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Recovery worker iteration failed")
            await asyncio.sleep(poll_interval)
    except asyncio.CancelledError:
        logger.info("Recovery worker stopped")
        raise
