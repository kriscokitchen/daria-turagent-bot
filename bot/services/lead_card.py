from __future__ import annotations

import html
import re
from typing import Any

from bot.services.validators import strip_leading_emoji

STATUS_META: dict[str, tuple[str, str]] = {
    "new": ("🚨", "🔥 Новая"),
    "in_progress": ("⚡", "⚡ В работе"),
    "sent_options": ("📤", "📤 Подборка отправлена"),
    "booked": ("💳", "💳 Бронь!"),
    "rejected": ("✖️", "✖️ Отказ / Нецелевой"),
    "spam": ("🚫", "🚫 Спам / Заблокирован"),
}


def normalize_phone(raw: str) -> str | None:
    """Normalize a phone string into E.164-like format (+digits) or return None."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Allow only typical phone formatting characters before extracting digits.
    if re.search(r"[A-Za-zА-Яа-яЁё]", cleaned):
        return None
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 10 or len(digits) > 15:
        return None
    if len(digits) == 11 and digits.startswith("80"):
        # Local Belarusian format 8-0XX-XXX-XX-XX -> +375XXXXXXXXX
        digits = "375" + digits[2:]
    elif len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    elif len(digits) == 10 and digits.startswith("9"):
        digits = "7" + digits
    return f"+{digits}"


def phone_digits(phone: str | None) -> str:
    """Return raw digits from a phone string for wa.me / t.me links."""
    if not phone:
        return ""
    return re.sub(r"\D", "", phone)


def _truncate(value: str, limit: int) -> str:
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def format_lead_card(lead: dict[str, Any]) -> str:
    """Render an HTML Telegram card for the travel agent."""
    lead_id = int(lead["id"])
    status = str(lead.get("status") or "new")
    header_icon, status_label = STATUS_META.get(status, ("📋", status))

    title = (
        f"🚨 <b>Горячая заявка #{lead_id}</b>"
        if status == "new"
        else f"{header_icon} <b>Заявка #{lead_id}</b>"
    )

    source = html.escape(str(lead.get("source") or "direct"), quote=True)
    user_id = int(lead["user_id"])
    full_name = html.escape(str(lead.get("full_name") or "Турист"), quote=True)
    username = str(lead.get("username") or "").strip().lstrip("@")
    if username:
        username_note = f"(@{html.escape(username, quote=True)})"
    else:
        username_note = "(⚠️ без @username, связь через бота или по номеру)"

    phone = lead.get("phone")
    if phone:
        phone_line = f"<code>{html.escape(str(phone), quote=True)}</code>"
    else:
        phone_line = "не указан (только Telegram)"

    direction = html.escape(str(lead.get("direction") or "—"), quote=True)
    dates = html.escape(str(lead.get("departure_and_dates") or "—"), quote=True)
    pax = html.escape(str(lead.get("pax") or "—"), quote=True)
    vacation_type = html.escape(str(lead.get("vacation_type") or "—"), quote=True)
    budget = html.escape(str(lead.get("budget") or "—"), quote=True)

    raw_wishes = str(lead.get("wishes") or "Без особых пожеланий").strip()
    escaped_wishes = html.escape(raw_wishes, quote=True)
    if len(raw_wishes) > 160:
        wishes_block = (
            f"<blockquote expandable>✨ <b>Пожелания:</b>\n"
            f"{escaped_wishes}</blockquote>"
        )
    else:
        wishes_block = f"✨ <b>Пожелания:</b> {escaped_wishes}"

    lines = [
        title,
        f"Статус: <b>{html.escape(status_label, quote=True)}</b>",
        f"Источник: <code>{source}</code>",
        "",
        f"👤 <b>Клиент:</b> <a href=\"tg://user?id={user_id}\">{full_name}</a> {username_note}",
        f"📱 <b>Телефон:</b> {phone_line}",
        "",
        f"🌍 <b>Куда:</b> {direction}",
        f"✈️ <b>Вылет и даты:</b> {dates}",
        f"👨‍👩‍👧 <b>Кто летит:</b> {pax}",
        f"🏖 <b>Формат отдыха:</b> {vacation_type}",
        f"💰 <b>Бюджет:</b> {budget}",
        wishes_block,
    ]

    history = lead.get("history") or []
    if history:
        escaped_history = "\n".join(
            f"• {html.escape(str(item), quote=True)}" for item in history
        )
        lines.append("")
        lines.append(
            f"<blockquote expandable>📋 <b>История заявки:</b>\n"
            f"{escaped_history}</blockquote>"
        )

    return "\n".join(lines)


def build_greeting_template(lead: dict[str, Any], agent_name: str) -> str:
    """Build a personalized 1-tap greeting string guaranteed to fit within 256 chars."""
    lead_id = int(lead["id"])
    raw_name = str(lead.get("full_name") or "").strip()
    first_name = raw_name.split()[0] if raw_name else ""
    greeting_target = f", {_truncate(first_name, 24)}" if first_name else ""
    safe_agent = _truncate(agent_name.strip() or "Дарья", 24)

    raw_direction = strip_leading_emoji(str(lead.get("direction") or "")) or "подбор тура"
    direction = _truncate(raw_direction, 40)
    dates = _truncate(str(lead.get("departure_and_dates") or "ваши даты"), 45)
    pax = _truncate(str(lead.get("pax") or "ваш состав"), 32)
    budget = _truncate(str(lead.get("budget") or "ваш бюджет"), 28)

    def _render(d: str, dt: str, p: str, b: str) -> str:
        return (
            f"Здравствуйте{greeting_target}! Это {safe_agent}, турагент ☀️ "
            f"Получила вашу заявку #{lead_id} ({d}, {dt}, {p}, {b}). "
            f"Уже смотрю варианты — подскажите, загранпаспорта у всех готовы?"
        )

    text = _render(direction, dates, pax, budget)
    if len(text) > 256:
        direction = _truncate(direction, 22)
        dates = _truncate(dates, 24)
        pax = _truncate(pax, 18)
        budget = _truncate(budget, 18)
        text = _render(direction, dates, pax, budget)

    if len(text) > 256:
        text = text[:255].rstrip() + "…"

    return text
