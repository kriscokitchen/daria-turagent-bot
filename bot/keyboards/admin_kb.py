from __future__ import annotations

from typing import Any

from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup

from bot.callbacks import LeadCB
from bot.services.lead_card import build_greeting_template, phone_digits


def build_admin_lead_kb(
    lead: dict[str, Any],
    agent_name: str,
    *,
    allow_copy_text: bool = True,
) -> InlineKeyboardMarkup:
    """Build inline action keyboard for an admin lead card.

    Note: Never puts tg://user?id=... inside InlineKeyboardButton.url because
    Telegram raises 400 BUTTON_USER_PRIVACY_RESTRICTED for privacy-locked users.
    """
    lead_id = int(lead["id"])
    status = str(lead.get("status") or "new")
    username = str(lead.get("username") or "").strip().lstrip("@")
    digits = phone_digits(lead.get("phone"))

    rows: list[list[InlineKeyboardButton]] = []

    # Row 1: direct contact channels
    contact_row: list[InlineKeyboardButton] = []
    if username:
        contact_row.append(
            InlineKeyboardButton(
                text="💬 Открыть чат TG",
                url=f"https://t.me/{username}",
                style="primary",
            )
        )
        if digits:
            contact_row.append(
                InlineKeyboardButton(
                    text="🟢 WhatsApp",
                    url=f"https://wa.me/{digits}",
                    style="success",
                )
            )
    elif digits:
        contact_row.append(
            InlineKeyboardButton(
                text="🟢 WhatsApp",
                url=f"https://wa.me/{digits}",
                style="success",
            )
        )
        contact_row.append(
            InlineKeyboardButton(
                text="📱 TG по номеру",
                url=f"https://t.me/+{digits}",
                style="primary",
            )
        )

    if contact_row:
        rows.append(contact_row)

    # Row 2: bot bridge + 1-tap greeting copy
    bridge_row: list[InlineKeyboardButton] = [
        InlineKeyboardButton(
            text="✉️ Ответить через бота",
            callback_data=LeadCB(action="reply", lead_id=lead_id).pack(),
            style="primary",
        )
    ]
    if allow_copy_text:
        greeting = build_greeting_template(lead, agent_name)
        bridge_row.append(
            InlineKeyboardButton(
                text="📋 Шаблон приветствия",
                copy_text=CopyTextButton(text=greeting),
            )
        )
    rows.append(bridge_row)

    # Row 3: funnel status transitions
    if status == "new":
        rows.append(
            [
                InlineKeyboardButton(
                    text="⚡ Взять в работу",
                    callback_data=LeadCB(action="work", lead_id=lead_id).pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="✖️ Отказ",
                    callback_data=LeadCB(action="reject", lead_id=lead_id).pack(),
                    style="danger",
                ),
                InlineKeyboardButton(
                    text="🚫 Спам / Блок",
                    callback_data=LeadCB(action="ban", lead_id=lead_id).pack(),
                    style="danger",
                ),
            ]
        )
    elif status == "in_progress":
        rows.append(
            [
                InlineKeyboardButton(
                    text="📤 Подборка отправлена",
                    callback_data=LeadCB(action="sent", lead_id=lead_id).pack(),
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="💳 Бронь!",
                    callback_data=LeadCB(action="book", lead_id=lead_id).pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text="✖️ Отказ",
                    callback_data=LeadCB(action="reject", lead_id=lead_id).pack(),
                    style="danger",
                ),
            ]
        )
    elif status == "sent_options":
        rows.append(
            [
                InlineKeyboardButton(
                    text="💳 Бронь!",
                    callback_data=LeadCB(action="book", lead_id=lead_id).pack(),
                    style="success",
                ),
                InlineKeyboardButton(
                    text="🔄 В работу",
                    callback_data=LeadCB(action="reopen", lead_id=lead_id).pack(),
                ),
                InlineKeyboardButton(
                    text="✖️ Отказ",
                    callback_data=LeadCB(action="reject", lead_id=lead_id).pack(),
                    style="danger",
                ),
            ]
        )
    elif status == "spam":
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔓 Разблокировать",
                    callback_data=LeadCB(action="unban", lead_id=lead_id).pack(),
                    style="primary",
                )
            ]
        )
    elif status == "rejected":
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔄 Вернуть в работу",
                    callback_data=LeadCB(action="reopen", lead_id=lead_id).pack(),
                ),
                InlineKeyboardButton(
                    text="🚫 В блок",
                    callback_data=LeadCB(action="ban", lead_id=lead_id).pack(),
                    style="danger",
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔄 Вернуть в работу",
                    callback_data=LeadCB(action="reopen", lead_id=lead_id).pack(),
                )
            ]
        )

    # Row 4: contact card export (only when phone is provided)
    if digits:
        rows.append(
            [
                InlineKeyboardButton(
                    text="📇 Выгрузить контакт",
                    callback_data=LeadCB(action="vcard", lead_id=lead_id).pack(),
                )
            ]
        )

    return InlineKeyboardMarkup(inline_keyboard=rows)
