from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from bot.db.database import Database
from bot.keyboards.admin_kb import build_admin_lead_kb
from bot.services.lead_card import format_lead_card
from bot.settings import ContentConfig, EnvSettings

logger = logging.getLogger(__name__)

FIRE_EFFECT_ID = "5104841245755180586"


async def send_lead_to_admin_chat(
    bot: Bot,
    admin_chat_id: int,
    lead: dict[str, Any],
    agent_name: str,
) -> int | None:
    """Deliver a single lead card to one admin chat with flood and fallback handling."""
    text = format_lead_card(lead)
    kb = build_admin_lead_kb(lead, agent_name)
    kb_no_copy = build_admin_lead_kb(lead, agent_name, allow_copy_text=False)
    is_private = admin_chat_id > 0

    for attempt in range(4):
        try:
            kwargs: dict[str, Any] = {
                "chat_id": admin_chat_id,
                "text": text,
                "reply_markup": kb,
            }
            if is_private:
                kwargs["message_effect_id"] = FIRE_EFFECT_ID
            msg = await bot.send_message(**kwargs)
            return msg.message_id
        except TelegramRetryAfter as exc:
            wait_sec = float(exc.retry_after) + 1.0
            logger.warning(
                "Flood wait on admin chat %s for lead #%s: sleeping %.1fs",
                admin_chat_id,
                lead["id"],
                wait_sec,
            )
            await asyncio.sleep(wait_sec)
        except TelegramBadRequest as exc:
            err_msg = str(exc).lower()
            if (
                "chat not found" in err_msg
                or "bot can't initiate" in err_msg
                or "user is deactivated" in err_msg
            ):
                logger.warning(
                    "Admin chat %s is unreachable for lead #%s (admin must press /start in bot): %s",
                    admin_chat_id,
                    lead["id"],
                    exc,
                )
                return None

            logger.warning(
                "BadRequest sending lead #%s to %s (attempt %s): %s",
                lead["id"],
                admin_chat_id,
                attempt + 1,
                exc,
            )
            # Fallback without message_effect_id and CopyTextButton if client/API rejects them.
            try:
                msg = await bot.send_message(
                    chat_id=admin_chat_id,
                    text=text,
                    reply_markup=kb,
                )
                return msg.message_id
            except TelegramBadRequest:
                try:
                    msg = await bot.send_message(
                        chat_id=admin_chat_id,
                        text=text,
                        reply_markup=kb_no_copy,
                    )
                    return msg.message_id
                except TelegramBadRequest as fallback_exc:
                    logger.warning(
                        "Fallback send failed for lead #%s to admin chat %s: %s",
                        lead["id"],
                        admin_chat_id,
                        fallback_exc,
                    )
                    return None
        except TelegramForbiddenError:
            logger.error(
                "Bot cannot send lead #%s to admin chat %s (Forbidden/blocked)",
                lead["id"],
                admin_chat_id,
            )
            return None
        except Exception:
            logger.exception(
                "Unexpected error sending lead #%s to admin chat %s",
                lead["id"],
                admin_chat_id,
            )
            await asyncio.sleep(1.5)
    return None


async def process_outbox_batch(
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> int:
    """Process one batch of unnotified leads from the transactional outbox."""
    pending = await db.get_unnotified_leads(limit=10)
    processed = 0

    for lead in pending:
        admin_messages: dict[str, int] = dict(lead.get("admin_messages") or {})
        for admin_chat_id in settings.admin_chat_ids:
            key = str(admin_chat_id)
            if key in admin_messages:
                continue
            msg_id = await send_lead_to_admin_chat(
                bot, admin_chat_id, lead, content.agent.name
            )
            if msg_id is not None:
                admin_messages[key] = msg_id
            # Respect Telegram per-chat limits: 1 msg/s private, ~20 msg/min groups.
            await asyncio.sleep(1.1 if admin_chat_id > 0 else 3.2)

        if admin_messages:
            await db.mark_lead_notified(int(lead["id"]), admin_messages)
            processed += 1
        else:
            logger.warning(
                "Lead #%s was not delivered to any admin chat; will retry later",
                lead["id"],
            )

    return processed


async def run_outbox_worker(
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    """Continuously drain pending lead notifications in the background."""
    logger.info("Outbox worker started")
    try:
        while True:
            sleep_sec = settings.outbox_poll_interval
            try:
                processed = await process_outbox_batch(bot, db, settings, content)
                if processed == 0 and await db.get_unnotified_leads(limit=1):
                    sleep_sec = max(settings.outbox_poll_interval, 10.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Outbox worker iteration failed")
            await asyncio.sleep(sleep_sec)
    except asyncio.CancelledError:
        logger.info("Outbox worker stopped")
        raise
