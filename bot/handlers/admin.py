from __future__ import annotations

import html
import logging
from datetime import datetime
from typing import Any

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.callbacks import ClientReplyCB, LeadCB
from bot.db.database import Database
from bot.keyboards.admin_kb import build_admin_lead_kb
from bot.keyboards.survey_kb import (
    agent_dative_name,
    agent_genitive_name,
    build_client_bridge_kb,
)
from bot.services.lead_card import STATUS_META, format_lead_card
from bot.services.validators import check_common_spam
from bot.settings import ContentConfig, EnvSettings
from bot.states import AdminStates, ClientBridgeStates

logger = logging.getLogger(__name__)
router = Router(name="admin")
idle_router = Router(name="idle")

ACTION_TO_STATUS: dict[str, tuple[str, str]] = {
    "work": ("in_progress", "⚡ Взята в работу"),
    "sent": ("sent_options", "📤 Подборка отправлена"),
    "book": ("booked", "💳 Оформлена бронь"),
    "reject": ("rejected", "✖️ Отказ"),
    "reopen": ("in_progress", "🔄 Возвращена в работу"),
}


def is_admin(user_id: int | None, chat_id: int, settings: EnvSettings) -> bool:
    allowed = set(settings.admin_chat_ids)
    return (user_id is not None and user_id in allowed) or (chat_id in allowed)


def _now_hhmm() -> str:
    return datetime.now().strftime("%H:%M")


async def sync_admin_cards(
    bot: Bot,
    lead: dict[str, Any],
    agent_name: str,
) -> None:
    """Update lead cards across all admin chats where this lead was delivered."""
    admin_messages: dict[str, int] = lead.get("admin_messages") or {}
    if not admin_messages:
        return

    card_text = format_lead_card(lead)
    kb = build_admin_lead_kb(lead, agent_name)
    kb_fallback = build_admin_lead_kb(lead, agent_name, allow_copy_text=False)

    for raw_chat_id, msg_id in admin_messages.items():
        try:
            chat_id = int(raw_chat_id)
            message_id = int(msg_id)
        except (TypeError, ValueError):
            continue

        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=card_text,
                reply_markup=kb,
            )
        except TelegramBadRequest as exc:
            err = str(exc).lower()
            if "message is not modified" in err:
                continue
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=card_text,
                    reply_markup=kb_fallback,
                )
            except TelegramBadRequest:
                logger.warning(
                    "Failed to sync admin card lead=%s chat=%s: %s",
                    lead.get("id"),
                    chat_id,
                    exc,
                )


# ----------------------------------------------------------------------
# Admin Commands
# ----------------------------------------------------------------------


@router.message(Command("stats"))
async def cmd_stats(
    message: Message,
    db: Database,
    settings: EnvSettings,
) -> None:
    uid = message.from_user.id if message.from_user else None
    if not is_admin(uid, message.chat.id, settings):
        return

    stats = await db.get_stats()
    by_status = stats["by_status"]
    status_lines = [
        f"• {STATUS_META.get(st, ('', st))[1]}: <b>{by_status.get(st, 0)}</b>"
        for st in ("new", "in_progress", "sent_options", "booked", "rejected", "spam")
    ]

    top_sources = stats["top_sources"]
    if top_sources:
        source_lines = [
            f"• <code>{html.escape(src['source'])}</code>: стартов {src['starts']}, заявок {src['leads']}"
            for src in top_sources
        ]
    else:
        source_lines = ["• Пока нет переходов"]

    text = (
        "📊 <b>Аналитика воронки</b>\n\n"
        f"Запусков бота: <b>{stats['total_starts']}</b>\n"
        f"Заявок оформлено: <b>{stats['total_leads']}</b>\n"
        f"Конверсия в заявку: <b>{stats['conversion_pct']}%</b>\n\n"
        "<b>По статусам:</b>\n"
        + "\n".join(status_lines)
        + "\n\n<b>Топ источников (?start=):</b>\n"
        + "\n".join(source_lines)
    )
    await message.answer(text)


@router.message(Command("reset_me"))
async def cmd_reset_me(
    message: Message,
    db: Database,
    settings: EnvSettings,
) -> None:
    uid = message.from_user.id if message.from_user else None
    if uid is None or not is_admin(uid, message.chat.id, settings):
        return
    await db.reset_user_lead_cooldown(uid)
    await message.answer("🔄 Кулдаун заявок для вашего аккаунта сброшен (режим теста).")


# ----------------------------------------------------------------------
# Admin Lead Card Callbacks
# ----------------------------------------------------------------------


@router.callback_query(LeadCB.filter(F.action.in_(set(ACTION_TO_STATUS))))
async def on_lead_status_change(
    callback: CallbackQuery,
    callback_data: LeadCB,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    if not is_admin(callback.from_user.id, callback.message.chat.id, settings):
        await callback.answer("Доступ только для администратора", show_alert=True)
        return

    new_status, label = ACTION_TO_STATUS[callback_data.action]
    updated = await db.update_lead_status(
        callback_data.lead_id,
        new_status,
        f"{_now_hhmm()}: {label}",
    )
    if updated is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return

    # If the card was not yet linked to this admin message, ensure it gets synced.
    if not updated.get("admin_messages"):
        updated["admin_messages"] = {
            str(callback.message.chat.id): callback.message.message_id
        }
        await db.mark_lead_notified(updated["id"], updated["admin_messages"])

    await sync_admin_cards(bot, updated, content.agent.name)
    await callback.answer(label)


@router.callback_query(LeadCB.filter(F.action == "ban"))
async def on_lead_ban(
    callback: CallbackQuery,
    callback_data: LeadCB,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    if not is_admin(callback.from_user.id, callback.message.chat.id, settings):
        await callback.answer("Доступ только для администратора", show_alert=True)
        return

    lead = await db.get_lead(callback_data.lead_id)
    if lead is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return
    if int(lead["user_id"]) in settings.admin_chat_ids:
        await callback.answer("Нельзя заблокировать администратора", show_alert=True)
        return

    await db.block_user(int(lead["user_id"]), reason=f"lead #{lead['id']}")
    updated = await db.update_lead_status(
        callback_data.lead_id,
        "spam",
        f"{_now_hhmm()}: 🚫 Заблокирован за спам",
    )
    if updated is not None:
        if not updated.get("admin_messages"):
            updated["admin_messages"] = {
                str(callback.message.chat.id): callback.message.message_id
            }
            await db.mark_lead_notified(updated["id"], updated["admin_messages"])
        await sync_admin_cards(bot, updated, content.agent.name)
    await callback.answer("Пользователь заблокирован")


@router.callback_query(LeadCB.filter(F.action == "unban"))
async def on_lead_unban(
    callback: CallbackQuery,
    callback_data: LeadCB,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    if not is_admin(callback.from_user.id, callback.message.chat.id, settings):
        await callback.answer("Доступ только для администратора", show_alert=True)
        return

    lead = await db.get_lead(callback_data.lead_id)
    if lead is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return

    await db.unblock_user(int(lead["user_id"]))
    updated = await db.update_lead_status(
        callback_data.lead_id,
        "in_progress",
        f"{_now_hhmm()}: 🔓 Разблокирован",
    )
    if updated is not None:
        await sync_admin_cards(bot, updated, content.agent.name)
    await callback.answer("Пользователь разблокирован")


@router.callback_query(LeadCB.filter(F.action == "vcard"))
async def on_lead_vcard(
    callback: CallbackQuery,
    callback_data: LeadCB,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
) -> None:
    if callback.message is None:
        return
    if not is_admin(callback.from_user.id, callback.message.chat.id, settings):
        await callback.answer("Доступ только для администратора", show_alert=True)
        return

    lead = await db.get_lead(callback_data.lead_id)
    if lead is None or not lead.get("phone"):
        await callback.answer("У этой заявки нет номера телефона", show_alert=True)
        return

    await bot.send_contact(
        chat_id=callback.message.chat.id,
        phone_number=str(lead["phone"]),
        first_name=str(lead["full_name"])[:60],
        reply_to_message_id=callback.message.message_id,
    )
    await callback.answer("Контакт выгружен")


@router.callback_query(LeadCB.filter(F.action == "reply"))
async def on_lead_reply_start(
    callback: CallbackQuery,
    callback_data: LeadCB,
    state: FSMContext,
    db: Database,
    settings: EnvSettings,
) -> None:
    if callback.message is None:
        return
    if not is_admin(callback.from_user.id, callback.message.chat.id, settings):
        await callback.answer("Доступ только для администратора", show_alert=True)
        return

    lead = await db.get_lead(callback_data.lead_id)
    if lead is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return

    await state.set_state(AdminStates.replying_to_lead)
    await state.update_data(reply_lead_id=lead["id"])

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✖️ Отмена",
                    callback_data=LeadCB(action="cancel_reply", lead_id=lead["id"]).pack(),
                    style="danger",
                )
            ]
        ]
    )
    await callback.message.reply(
        f"✍️ Напишите ответ клиенту по заявке <b>#{lead['id']}</b> "
        f"({html.escape(str(lead['full_name']))}). Можно отправить текст, фото или PDF:",
        reply_markup=cancel_kb,
    )
    await callback.answer()


@router.callback_query(LeadCB.filter(F.action == "cancel_reply"))
async def on_lead_reply_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    settings: EnvSettings,
) -> None:
    if callback.message is None:
        return
    if not is_admin(callback.from_user.id, callback.message.chat.id, settings):
        await callback.answer("Доступ только для администратора", show_alert=True)
        return

    await state.clear()
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        pass
    await callback.answer("Ответ отменён")


@router.message(StateFilter(AdminStates.replying_to_lead))
async def on_admin_reply_message(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    uid = message.from_user.id if message.from_user else None
    if not is_admin(uid, message.chat.id, settings):
        return

    if message.text and message.text.startswith("/"):
        if message.text.strip().lower().startswith("/cancel"):
            await state.clear()
            await message.answer("Ответ клиенту отменён.")
        else:
            await message.answer(
                "Команды не отправляются клиенту. Напишите текст без слэша, "
                "пришлите файл или введите /cancel для отмены."
            )
        return

    data = await state.get_data()
    lead_id = data.get("reply_lead_id")
    if not lead_id:
        await state.clear()
        return

    lead = await db.get_lead(int(lead_id))
    if lead is None:
        await state.clear()
        await message.answer("Заявка больше не найдена в базе.")
        return

    client_chat_id = int(lead["chat_id"])
    bridge_kb = build_client_bridge_kb(content, lead["id"])
    genitive = agent_genitive_name(content.agent.name)
    prefix = f"💬 <b>Сообщение от вашего турагента {html.escape(genitive)}:</b>"
    logged_text = message.text or message.caption or "[медиафайл]"

    try:
        if message.text:
            await bot.send_message(
                chat_id=client_chat_id,
                text=f"{prefix}\n\n{html.escape(message.text[:3800])}",
                reply_markup=bridge_kb,
            )
        elif message.photo:
            caption = (
                f"{prefix}\n\n{html.escape(message.caption[:850])}"
                if message.caption
                else prefix
            )
            await bot.send_photo(
                chat_id=client_chat_id,
                photo=message.photo[-1].file_id,
                caption=caption,
                reply_markup=bridge_kb,
            )
        elif message.document:
            caption = (
                f"{prefix}\n\n{html.escape(message.caption[:850])}"
                if message.caption
                else prefix
            )
            await bot.send_document(
                chat_id=client_chat_id,
                document=message.document.file_id,
                caption=caption,
                reply_markup=bridge_kb,
            )
        else:
            await message.answer(
                "Поддерживаются текст, фото или документ (PDF). Попробуйте отправить ещё раз."
            )
            return
    except TelegramForbiddenError:
        await state.clear()
        await message.answer(
            f"⚠️ Не удалось доставить сообщение по заявке #{lead['id']} — клиент заблокировал бота. "
            "Используйте телефон или WhatsApp из карточки."
        )
        return
    except TelegramBadRequest as exc:
        await state.clear()
        logger.warning("Failed to deliver admin reply for lead #%s: %s", lead["id"], exc)
        await message.answer(
            f"⚠️ Telegram отклонил отправку сообщения по заявке #{lead['id']}. "
            "Попробуйте сократить текст или отправить напрямую."
        )
        return

    await state.clear()
    await db.log_message(lead["id"], "admin", logged_text)

    history_note = f"{_now_hhmm()}: ✉️ Отправлено сообщение через бота"
    if lead.get("status") == "new":
        updated = await db.update_lead_status(lead["id"], "in_progress", history_note)
    else:
        updated = await db.append_lead_history(lead["id"], history_note)

    if updated is not None:
        await sync_admin_cards(bot, updated, content.agent.name)

    await message.answer(f"✅ Сообщение доставлено клиенту по заявке #{lead['id']}.")


# ----------------------------------------------------------------------
# Client -> Agent Bridge (outside active survey)
# ----------------------------------------------------------------------


@router.callback_query(ClientReplyCB.filter())
async def on_client_reply_button(
    callback: CallbackQuery,
    callback_data: ClientReplyCB,
    state: FSMContext,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    await state.set_state(ClientBridgeStates.replying_to_agent)
    await state.update_data(bridge_lead_id=callback_data.lead_id)
    genitive = agent_genitive_name(content.agent.name)
    await callback.message.answer(
        f"✍️ Напишите ваш ответ для {html.escape(genitive)} (можно текстом, фото или файлом):"
    )
    await callback.answer()


async def _forward_client_message_to_admins(
    message: Message,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    lead: dict[str, Any],
) -> None:
    lead_id = int(lead["id"])
    sender_name = html.escape(str(lead.get("full_name") or "Клиент"))
    body = message.text or message.caption or ""
    await db.log_message(lead_id, "client", body or "[медиафайл]")

    header = f"📩 <b>Ответ клиента по заявке #{lead_id}</b> ({sender_name}):"
    reply_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✉️ Ответить клиенту",
                    callback_data=LeadCB(action="reply", lead_id=lead_id).pack(),
                    style="primary",
                )
            ]
        ]
    )

    async def _send_to_admin(cid: int, extra: dict[str, Any]) -> None:
        if message.text:
            await bot.send_message(
                chat_id=cid,
                text=f"{header}\n\n{html.escape(message.text[:3800])}",
                **extra,
            )
        elif message.photo:
            cap = (
                f"{header}\n\n{html.escape(message.caption[:850])}"
                if message.caption
                else header
            )
            await bot.send_photo(
                chat_id=cid, photo=message.photo[-1].file_id, caption=cap, **extra
            )
        elif message.document:
            cap = (
                f"{header}\n\n{html.escape(message.caption[:850])}"
                if message.caption
                else header
            )
            await bot.send_document(
                chat_id=cid, document=message.document.file_id, caption=cap, **extra
            )

    admin_messages: dict[str, int] = lead.get("admin_messages") or {}
    for admin_chat_id in settings.admin_chat_ids:
        reply_to = admin_messages.get(str(admin_chat_id))
        kwargs: dict[str, Any] = {"reply_markup": reply_kb}
        if reply_to:
            kwargs["reply_to_message_id"] = int(reply_to)

        try:
            await _send_to_admin(admin_chat_id, kwargs)
        except TelegramBadRequest:
            kwargs.pop("reply_to_message_id", None)
            try:
                await _send_to_admin(admin_chat_id, kwargs)
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                logger.warning(
                    "Failed to forward client reply lead=#%s to admin %s: %s",
                    lead_id,
                    admin_chat_id,
                    exc,
                )
        except TelegramForbiddenError as exc:
            logger.warning(
                "Admin chat %s unreachable for client reply lead=#%s: %s",
                admin_chat_id,
                lead_id,
                exc,
            )

    updated = await db.append_lead_history(
        lead_id, f"{_now_hhmm()}: 📩 Клиент ответил через бота"
    )
    if updated is not None:
        await sync_admin_cards(bot, updated, content.agent.name)


@router.message(StateFilter(ClientBridgeStates.replying_to_agent))
async def on_client_bridge_message(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    if message.from_user is None:
        return
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer("Отправка ответа отменена. Нажмите /start, чтобы начать новый подбор.")
        return
    if not (message.text or message.photo or message.document):
        await message.answer("Поддерживаются текст, фото или файл (PDF). Попробуйте отправить ещё раз.")
        return

    data = await state.get_data()
    lead_id = data.get("bridge_lead_id")
    lead = await db.get_lead(int(lead_id)) if lead_id else None
    if lead is not None and int(lead["user_id"]) != message.from_user.id:
        lead = None
    if lead is None:
        lead = await db.get_latest_lead_for_user(message.from_user.id)

    await state.clear()
    if lead is None:
        await message.answer("Нажмите /start, чтобы оставить заявку на подбор тура.")
        return

    if not await _check_bridge_allowed(message, db, settings, content, lead):
        return

    await _forward_client_message_to_admins(message, bot, db, settings, content, lead)
    dative = agent_dative_name(content.agent.name)
    await message.answer(f"✅ Передал ваше сообщение {html.escape(dative)}!")


async def _check_bridge_allowed(
    message: Message,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    lead: dict[str, Any],
) -> bool:
    """Filter spam and enforce hourly rate limit on client -> admin bridge messages."""
    text_body = message.text or message.caption or ""
    if text_body:
        if spam_err := check_common_spam(text_body, allow_mentions=True):
            await message.answer(f"⚠️ Сообщение не отправлено: {html.escape(spam_err)}")
            return False

    recent = await db.count_recent_client_messages(int(lead["id"]), window_sec=3600.0)
    if recent >= settings.max_bridge_msgs_per_hour:
        genitive = html.escape(agent_genitive_name(content.agent.name))
        await message.answer(
            f"Я уже передал ваши последние сообщения. Дождитесь ответа {genitive}, "
            "чтобы ничего не потерялось 🙏"
        )
        return False
    return True


@idle_router.message(StateFilter(None))
async def on_idle_user_message(
    message: Message,
    bot: Bot,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
) -> None:
    if message.from_user is None:
        return
    if is_admin(message.from_user.id, message.chat.id, settings):
        return

    if message.text and message.text.startswith("/"):
        await message.answer(
            "Чтобы запустить новый подбор тура, нажмите /start. "
            "Если хотите отправить сообщение турагенту, напишите его обычным текстом без слэша."
        )
        return

    latest_lead = await db.get_latest_lead_for_user(message.from_user.id)
    if latest_lead is not None and (message.text or message.photo or message.document):
        if not await _check_bridge_allowed(message, db, settings, content, latest_lead):
            return
        await _forward_client_message_to_admins(
            message, bot, db, settings, content, latest_lead
        )
        dative = agent_dative_name(content.agent.name)
        await message.answer(
            f"✅ Передал ваше сообщение {html.escape(dative)} по заявке #{latest_lead['id']}. "
            "Если нужен новый подбор тура, нажмите /start."
        )
        return

    await message.answer(
        "Чтобы подобрать тур и получить памятку по стране, нажмите /start."
    )
