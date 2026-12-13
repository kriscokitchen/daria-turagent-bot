from __future__ import annotations

from urllib.parse import quote

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import (
    ClientReplyCB,
    DirCB,
    NavCB,
    PaxCB,
    RecoveryCB,
    SubDirCB,
    VacCB,
)
from bot.settings import ContentConfig, DirectionOption


def agent_genitive_name(name: str) -> str:
    """Родительный падеж (у кого / для кого / от кого): Дарья -> Дарьи."""
    cleaned = name.strip()
    if cleaned.endswith("ья") and len(cleaned) > 2:
        return cleaned[:-1] + "и"
    if cleaned.endswith("ия") and len(cleaned) > 2:
        return cleaned[:-1] + "и"
    if cleaned.endswith("я") and len(cleaned) > 1:
        return cleaned[:-1] + "и"
    if cleaned.endswith("а") and len(cleaned) > 1:
        if len(cleaned) > 2 and cleaned[-2] in "гкхжчшщ":
            return cleaned[:-1] + "и"
        return cleaned[:-1] + "ы"
    return cleaned


def agent_dative_name(name: str) -> str:
    """Дательный падеж (кому / написать кому): Дарья -> Дарье."""
    cleaned = name.strip()
    if cleaned.endswith("ия") and len(cleaned) > 2:
        return cleaned[:-1] + "и"
    if cleaned.endswith(("я", "а")) and len(cleaned) > 1:
        return cleaned[:-1] + "е"
    return cleaned


def agent_instrumental_name(name: str) -> str:
    """Творительный падеж (с кем): Дарья -> Дарьей."""
    cleaned = name.strip()
    if cleaned.endswith("я") and len(cleaned) > 1:
        return cleaned[:-1] + "ей"
    if cleaned.endswith("а") and len(cleaned) > 1:
        if len(cleaned) > 2 and cleaned[-2] in "жчшщц":
            return cleaned[:-1] + "ей"
        return cleaned[:-1] + "ой"
    return cleaned


def build_directions_kb(content: ContentConfig) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for d in content.directions:
        kwargs = {"style": d.style} if d.style else {}
        builder.button(
            text=d.label,
            callback_data=DirCB(key=d.key).pack(),
            **kwargs,
        )
    builder.adjust(2)
    return builder.as_markup()


def build_sub_directions_kb(direction: DirectionOption) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for idx, label in enumerate(direction.sub_options):
        builder.button(text=label, callback_data=SubDirCB(idx=idx).pack())
    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(
            text="✍️ Другая страна (ввести)",
            callback_data=NavCB(action="custom_subdir").pack(),
        )
    )
    builder.row(
        InlineKeyboardButton(
            text="← Назад к направлениям",
            callback_data=NavCB(action="back").pack(),
        )
    )
    return builder.as_markup()


def build_back_only_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="← Назад",
                    callback_data=NavCB(action="back").pack(),
                )
            ]
        ]
    )


def build_dates_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔥 Ближайшие 2–3 недели",
                    callback_data=NavCB(action="soon_dates").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🗓 Даты гибкие (обсудим)",
                    callback_data=NavCB(action="flex_dates").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="← Назад",
                    callback_data=NavCB(action="back").pack(),
                )
            ],
        ]
    )


def build_pax_kb(content: ContentConfig) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for idx, opt in enumerate(content.pax_options):
        builder.button(text=opt.label, callback_data=PaxCB(idx=idx).pack())
    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(
            text="← Назад",
            callback_data=NavCB(action="back").pack(),
        )
    )
    return builder.as_markup()


def build_vacation_type_kb(content: ContentConfig) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for idx, label in enumerate(content.vacation_types):
        builder.button(text=label, callback_data=VacCB(idx=idx).pack())
    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(
            text="← Назад",
            callback_data=NavCB(action="back").pack(),
        )
    )
    return builder.as_markup()


def build_wishes_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Пропустить пожелания ➡️",
                    callback_data=NavCB(action="skip_wishes").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="← Назад",
                    callback_data=NavCB(action="back").pack(),
                )
            ],
        ]
    )


def build_contact_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="📱 Поделиться номером в 1 клик",
                    request_contact=True,
                    style="success",
                )
            ],
            [
                KeyboardButton(
                    text="💬 Связаться только в Telegram",
                    style="primary",
                )
            ],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def build_final_guide_kb(
    content: ContentConfig,
    *,
    lead_id: int,
    direction: str,
    has_username: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    channels = content.agent.channels or (
        ((content.agent.channel_button_text, content.agent.channel_url),)
        if content.agent.channel_url
        else ()
    )
    for ch_text, ch_url in channels:
        if ch_url:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=ch_text,
                        url=ch_url,
                        style="primary",
                    )
                ]
            )

    dative = agent_dative_name(content.agent.name)
    instrumental = agent_instrumental_name(content.agent.name)
    prefill = (
        f"Здравствуйте, {content.agent.name}! "
        f"Оставил(а) заявку #{lead_id} на подбор тура ({direction})."
    )
    direct_url = f"https://t.me/{content.agent.username}?text={quote(prefill)}"

    if has_username:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"💬 Личный чат с {instrumental}",
                    url=direct_url,
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✉️ Написать {dative} напрямую (1 клик)",
                    url=direct_url,
                    style="success",
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text="🔄 Оставить ещё одну заявку",
                callback_data=NavCB(action="new_survey").pack(),
            )
        ]
    )

    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_recovery_kb(content: ContentConfig) -> InlineKeyboardMarkup:
    dative = agent_dative_name(content.agent.name)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="▶️ Продолжить подбор",
                    callback_data=RecoveryCB(action="resume").pack(),
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"💬 Написать {dative} напрямую",
                    url=f"https://t.me/{content.agent.username}",
                    style="success",
                )
            ],
        ]
    )


def build_client_bridge_kb(content: ContentConfig, lead_id: int) -> InlineKeyboardMarkup:
    instrumental = agent_instrumental_name(content.agent.name)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"💬 Перейти в личный чат с {instrumental}",
                    url=f"https://t.me/{content.agent.username}",
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="✍️ Ответить здесь в боте",
                    callback_data=ClientReplyCB(lead_id=lead_id).pack(),
                    style="success",
                )
            ],
        ]
    )
