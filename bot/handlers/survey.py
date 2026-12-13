from __future__ import annotations

import html
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReactionTypeEmoji,
    ReplyKeyboardRemove,
    User,
)

from bot.callbacks import (
    DirCB,
    NavCB,
    PaxCB,
    RecoveryCB,
    SubDirCB,
    VacCB,
)
from bot.db.database import Database
from bot.keyboards.survey_kb import (
    agent_dative_name,
    agent_genitive_name,
    agent_instrumental_name,
    build_back_only_kb,
    build_contact_reply_kb,
    build_dates_kb,
    build_directions_kb,
    build_final_guide_kb,
    build_pax_kb,
    build_sub_directions_kb,
    build_vacation_type_kb,
    build_wishes_kb,
)
from bot.services.lead_card import normalize_phone
from bot.services.validators import (
    ValidationResult,
    validate_budget_custom,
    validate_children_ages,
    validate_city,
    validate_dates,
    validate_direction,
    validate_pax_custom,
    validate_wishes,
)
from bot.settings import ContentConfig, EnvSettings
from bot.states import SurveyStates

logger = logging.getLogger(__name__)
router = Router(name="survey")
fallback_router = Router(name="survey_fallback")

CONFETTI_EFFECT_ID = "5046509860389126442"
TOTAL_STEPS = 7
MAX_INVALID_ATTEMPTS = 5
TELEGRAM_ONLY_TEXT = "💬 Связаться только в Telegram"

# Plain text answers only: slash-commands fall through to other routers / fallback.
TEXT = F.text & ~F.text.startswith("/")

StepRenderer = Callable[
    [Bot, int, User, FSMContext, Database, ContentConfig], Awaitable[None]
]


# ----------------------------------------------------------------------
# Low-level helpers
# ----------------------------------------------------------------------


async def safe_delete_message(message: Message) -> None:
    try:
        await message.delete()
    except TelegramBadRequest:
        pass


async def safe_react(message: Message, emoji: str = "👍") -> None:
    try:
        await message.react([ReactionTypeEmoji(emoji=emoji)])
    except Exception:
        pass


async def dismiss_reply_keyboard(bot: Bot, chat_id: int) -> None:
    """Collapse a lingering ReplyKeyboard: deleting its message does not hide it."""
    try:
        tmp = await bot.send_message(
            chat_id=chat_id, text="⌛", reply_markup=ReplyKeyboardRemove()
        )
        await bot.delete_message(chat_id=chat_id, message_id=tmp.message_id)
    except TelegramBadRequest:
        pass


async def render_anchor_step(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    text: str,
    reply_markup: Any,
) -> int:
    """Update the existing anchor message in place or send a fresh one if needed."""
    data = await state.get_data()
    anchor_msg_id = data.get("anchor_msg_id")

    if anchor_msg_id:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=int(anchor_msg_id),
                text=text,
                reply_markup=reply_markup,
            )
            return int(anchor_msg_id)
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return int(anchor_msg_id)

    sent = await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
    await state.update_data(anchor_msg_id=sent.message_id)
    return sent.message_id


async def _render(
    bot: Bot,
    chat_id: int,
    user: User,
    state: FSMContext,
    db: Database,
    *,
    step: str,
    text: str,
    kb: Any,
    source: str | None = None,
    reset_session: bool = False,
) -> None:
    """Render a survey step into the anchor message, prefixing a pending input error."""
    data = await state.get_data()
    err = data.get("step_error")
    if err:
        text = f"⚠️ <i>{html.escape(str(err))}</i>\n\n{text}"
    anchor_id = await render_anchor_step(bot, chat_id, state, text, kb)
    if err:
        await state.update_data(step_error=None)
    await db.upsert_session(
        user_id=user.id,
        chat_id=chat_id,
        full_name=user.full_name,
        username=user.username,
        source=source,
        current_step=step,
        anchor_msg_id=anchor_id,
        reset_session=reset_session,
    )


async def _accept(state: FSMContext, **values: Any) -> None:
    """Store a valid answer and reset the invalid-input counter."""
    await state.update_data(invalid_attempts=0, step_error=None, **values)


def _summary_header(data: dict[str, Any], *, step_title: str) -> str:
    parts: list[str] = [f"<b>{html.escape(step_title)}</b>"]
    chosen: list[str] = []
    for key, label in (
        ("direction", "Направление"),
        ("departure_city", "Вылет из"),
        ("departure_dates", "Даты"),
        ("pax", "Состав"),
        ("vacation_type", "Формат"),
        ("budget", "Бюджет"),
    ):
        if data.get(key):
            chosen.append(f"{label}: <b>{html.escape(str(data[key]))}</b>")
    if chosen:
        parts.append("\n".join(chosen))
    return "\n\n".join(parts)


def _limit_text(content: ContentConfig, latest_lead_id: int | None) -> str:
    dative = html.escape(agent_dative_name(content.agent.name))
    num = f" #{latest_lead_id}" if latest_lead_id else ""
    return (
        f"Ваша заявка{num} уже передана {dative} ☀️\n\n"
        "Если хотите дополнить детали поездки, просто напишите их сообщением прямо сюда, "
        "и я прикреплю дополнение к заявке. А если потеряли контакт — нажмите кнопку ниже:"
    )


def _direct_agent_kb(content: ContentConfig) -> InlineKeyboardMarkup:
    instrumental = agent_instrumental_name(content.agent.name)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"💬 Личный чат с {instrumental}",
                    url=f"https://t.me/{content.agent.username}",
                    style="primary",
                )
            ]
        ]
    )


# ----------------------------------------------------------------------
# Step renderers (uniform signature)
# ----------------------------------------------------------------------


async def show_step_direction(
    bot: Bot,
    chat_id: int,
    user: User,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    *,
    include_welcome: bool = False,
    source: str | None = None,
    reset_session: bool = False,
) -> None:
    await state.set_state(SurveyStates.direction)
    if include_welcome and content.agent.welcome_text:
        text = f"<b>Шаг 1 из {TOTAL_STEPS}</b>\n\n{html.escape(content.agent.welcome_text)}"
    else:
        text = (
            f"<b>Шаг 1 из {TOTAL_STEPS}. Куда планируете поехать?</b>\n\n"
            "Выберите направление или нажмите «Помогите выбрать»:"
        )
    await _render(
        bot, chat_id, user, state, db,
        step="direction", text=text, kb=build_directions_kb(content),
        source=source, reset_session=reset_session,
    )


async def show_step_sub_direction(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    data = await state.get_data()
    direction_opt = content.get_direction(str(data.get("direction_key") or ""))
    if direction_opt is None or not direction_opt.sub_options:
        await show_step_direction(bot, chat_id, user, state, db, content)
        return
    await state.set_state(SurveyStates.sub_direction)
    text = (
        f"<b>Шаг 1 из {TOTAL_STEPS}. Уточните страну или регион "
        f"({html.escape(direction_opt.label)})</b>\n\nВыберите вариант кнопкой ниже:"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="sub_direction", text=text, kb=build_sub_directions_kb(direction_opt),
    )


async def show_step_custom_direction(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.custom_direction)
    data = await state.get_data()
    prefix = data.get("custom_prefix")
    if prefix:
        hint = f"Напишите страну или курорт ({html.escape(str(prefix))}) одним сообщением:"
    else:
        hint = (
            "Напишите страну или курорт одним сообщением "
            "(например: <i>Куба</i>, <i>Мексика</i>, <i>Сочи</i>):"
        )
    text = f"<b>Шаг 1 из {TOTAL_STEPS}. Какое направление вас интересует?</b>\n\n{hint}"
    await _render(
        bot, chat_id, user, state, db,
        step="custom_direction", text=text, kb=build_back_only_kb(),
    )


async def show_step_city(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.departure_city)
    data = await state.get_data()
    header = _summary_header(data, step_title=f"Шаг 2 из {TOTAL_STEPS}. Город вылета")
    text = (
        f"{header}\n\n"
        "Напишите ваш город вылета одним сообщением.\n"
        "Например: <i>Минск</i>, <i>Москва</i>, <i>Варшава</i> или <i>Екатеринбург</i>:"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="departure_city", text=text, kb=build_back_only_kb(),
    )


async def show_step_dates(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.departure_dates)
    data = await state.get_data()
    header = _summary_header(
        data, step_title=f"Шаг 3 из {TOTAL_STEPS}. Когда и на сколько ночей?"
    )
    text = (
        f"{header}\n\n"
        "Напишите примерные даты и длительность поездки.\n"
        "Например: <i>10–15 ноября на 9–10 ночей</i>"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="departure_dates", text=text, kb=build_dates_kb(),
    )


async def show_step_pax(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.pax_preset)
    data = await state.get_data()
    header = _summary_header(data, step_title=f"Шаг 4 из {TOTAL_STEPS}. Кто полетит?")
    await _render(
        bot, chat_id, user, state, db,
        step="pax_preset", text=f"{header}\n\nВыберите состав туристов:",
        kb=build_pax_kb(content),
    )


async def show_step_children_ages(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.children_ages)
    data = await state.get_data()
    pax_base = html.escape(str(data.get("pax_base") or "С детьми"))
    text = (
        f"<b>Шаг 4 из {TOTAL_STEPS}. Уточните возраст детей</b>\n\n"
        f"Состав: <b>{pax_base}</b>\n\n"
        "Напишите возраст каждого ребёнка на момент поездки (это сильно влияет на стоимость). "
        "Например: <i>5 лет</i> или <i>3 и 9 лет</i>:"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="children_ages", text=text, kb=build_back_only_kb(),
    )


async def show_step_pax_custom(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.pax_custom)
    text = (
        f"<b>Шаг 4 из {TOTAL_STEPS}. Укажите состав компании</b>\n\n"
        "Напишите сколько взрослых и детей (с возрастом), и сколько номеров нужно. "
        "Например: <i>4 взрослых + 1 ребёнок (6 лет), 2 номера</i>:"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="pax_custom", text=text, kb=build_back_only_kb(),
    )


async def show_step_vacation_type(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.vacation_type)
    data = await state.get_data()
    header = _summary_header(
        data, step_title=f"Шаг 5 из {TOTAL_STEPS}. Какой формат отдыха ближе?"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="vacation_type", text=f"{header}\n\nВыберите главный сценарий поездки:",
        kb=build_vacation_type_kb(content),
    )


async def show_step_budget(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.budget)
    data = await state.get_data()
    header = _summary_header(
        data, step_title=f"Шаг 6 из {TOTAL_STEPS}. Комфортный бюджет на весь тур"
    )
    text = (
        f"{header}\n\n"
        "Напишите сумму, которую готовы выделить на весь тур (за всех туристов), "
        "и обязательно укажите валюту: <b>доллары ($)</b>, <b>евро (€)</b> или <b>российские рубли (₽)</b>.\n"
        "Например: <i>2500 $</i>, <i>3000 €</i> или <i>250 тыс. ₽</i>:"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="budget", text=text, kb=build_back_only_kb(),
    )


async def show_step_wishes(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.wishes)
    data = await state.get_data()
    header = _summary_header(data, step_title=f"Шаг 7 из {TOTAL_STEPS}. Важные пожелания")
    text = (
        f"{header}\n\n"
        "Напишите важные детали для отеля и перелёта (первая линия, подогрев бассейна, "
        "всё включено, день рождения, без длинного трансфера) или нажмите кнопку ниже:"
    )
    await _render(
        bot, chat_id, user, state, db,
        step="wishes", text=text, kb=build_wishes_kb(),
    )


async def _send_contact_prompt(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    content: ContentConfig,
    *,
    error: str | None = None,
) -> None:
    """(Re)send the single service message holding the contact ReplyKeyboard."""
    data = await state.get_data()
    old_prompt = data.get("contact_prompt_msg_id")
    if old_prompt:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=int(old_prompt))
        except TelegramBadRequest:
            pass

    instrumental = agent_instrumental_name(content.agent.name)
    body = (
        "Нажмите кнопку ниже, чтобы передать номер для WhatsApp или Telegram, "
        f"введите телефон вручную или выберите связь только с {instrumental} в Telegram:"
    )
    if error:
        body = f"⚠️ <i>{html.escape(error)}</i>\n\n{body}"
    prompt_msg = await bot.send_message(
        chat_id=chat_id, text=body, reply_markup=build_contact_reply_kb()
    )
    await state.update_data(contact_prompt_msg_id=prompt_msg.message_id)


async def show_step_contact(
    bot: Bot, chat_id: int, user: User, state: FSMContext, db: Database, content: ContentConfig
) -> None:
    await state.set_state(SurveyStates.contact)
    data = await state.get_data()
    wishes = html.escape(str(data.get("wishes") or "Без особых пожеланий"))
    header = _summary_header(data, step_title="Финальный шаг. Куда прислать подборку?")
    text = (
        f"{header}\nПожелания: <b>{wishes}</b>\n\n"
        "Остался последний шаг: выберите удобный способ связи, и я сразу открою памятку."
    )
    await _render(
        bot, chat_id, user, state, db,
        step="contact", text=text, kb=build_back_only_kb(),
    )
    await _send_contact_prompt(bot, chat_id, state, content)


STEP_RENDERERS: dict[str, StepRenderer] = {
    SurveyStates.direction.state: show_step_direction,
    SurveyStates.sub_direction.state: show_step_sub_direction,
    SurveyStates.custom_direction.state: show_step_custom_direction,
    SurveyStates.departure_city.state: show_step_city,
    SurveyStates.departure_dates.state: show_step_dates,
    SurveyStates.pax_preset.state: show_step_pax,
    SurveyStates.children_ages.state: show_step_children_ages,
    SurveyStates.pax_custom.state: show_step_pax_custom,
    SurveyStates.vacation_type.state: show_step_vacation_type,
    SurveyStates.budget.state: show_step_budget,
    SurveyStates.wishes.state: show_step_wishes,
    SurveyStates.contact.state: show_step_contact,
}

TEXT_INPUT_STATES = {
    SurveyStates.custom_direction.state,
    SurveyStates.departure_city.state,
    SurveyStates.departure_dates.state,
    SurveyStates.children_ages.state,
    SurveyStates.pax_custom.state,
    SurveyStates.budget.state,
    SurveyStates.wishes.state,
}


async def _reject_input(
    message: Message,
    bot: Bot,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    error: str,
) -> None:
    """Delete garbage input, show the reason in place, reset after too many attempts."""
    if message.from_user is None:
        return
    await safe_delete_message(message)

    data = await state.get_data()
    current = await state.get_state()
    attempts = int(data.get("invalid_attempts") or 0) + 1

    if attempts >= MAX_INVALID_ATTEMPTS:
        anchor_id = data.get("anchor_msg_id")
        prompt_id = data.get("contact_prompt_msg_id")
        if prompt_id:
            try:
                await bot.delete_message(chat_id=message.chat.id, message_id=int(prompt_id))
            except TelegramBadRequest:
                pass
        if anchor_id:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=message.chat.id, message_id=int(anchor_id), reply_markup=None
                )
            except TelegramBadRequest:
                pass
        if current == SurveyStates.contact.state:
            await dismiss_reply_keyboard(bot, message.chat.id)
        await state.clear()
        await db.clear_session_step(message.from_user.id)
        await message.answer(
            "Похоже, с анкетой что-то не складывается. Нажмите /start, чтобы начать заново, "
            "или напишите турагенту напрямую:",
            reply_markup=_direct_agent_kb(content),
        )
        return

    await state.update_data(invalid_attempts=attempts)

    if current == SurveyStates.contact.state:
        await _send_contact_prompt(bot, message.chat.id, state, content, error=error)
        return

    await state.update_data(step_error=error)
    renderer = STEP_RENDERERS.get(current or "")
    if renderer is not None:
        await renderer(bot, message.chat.id, message.from_user, state, db, content)


async def _handle_text_step(
    message: Message,
    bot: Bot,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    result: ValidationResult,
) -> bool:
    """Common branch for text steps: reject invalid input or delete the accepted message."""
    if not result.ok:
        await _reject_input(message, bot, state, db, content, result.error)
        return False
    await safe_delete_message(message)
    return True


async def _resume_from_state(
    bot: Bot,
    chat_id: int,
    user: User,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
) -> bool:
    current = await state.get_state()
    renderer = STEP_RENDERERS.get(current or "")
    if renderer is None:
        return False
    await state.update_data(anchor_msg_id=None)
    await renderer(bot, chat_id, user, state, db, content)
    return True


async def _start_new_survey(
    *,
    bot: Bot,
    chat_id: int,
    user: User,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
    source: str,
) -> None:
    if await state.get_state() == SurveyStates.contact.state:
        await dismiss_reply_keyboard(bot, chat_id)

    allowed, _reason, latest_id = await db.check_lead_rate_limit(
        user.id,
        settings.lead_cooldown_minutes * 60,
        settings.max_leads_per_day,
    )
    if not allowed:
        await state.clear()
        await bot.send_message(
            chat_id=chat_id,
            text=_limit_text(content, latest_id),
            reply_markup=_direct_agent_kb(content),
        )
        return

    await state.clear()
    await state.update_data(source=source)
    await show_step_direction(
        bot, chat_id, user, state, db, content,
        include_welcome=True, source=source, reset_session=True,
    )


async def finalize_survey(
    message: Message,
    bot: Bot,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
    *,
    phone: str | None,
    contact_method: str,
) -> None:
    user = message.from_user
    if user is None:
        return

    data = await state.get_data()
    # Clear state immediately before network calls to prevent duplicate submissions (TOCTOU).
    await state.clear()

    anchor_id = data.get("anchor_msg_id")
    prompt_id = data.get("contact_prompt_msg_id")
    if prompt_id:
        try:
            await bot.delete_message(chat_id=message.chat.id, message_id=int(prompt_id))
        except TelegramBadRequest:
            pass
    if anchor_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=message.chat.id, message_id=int(anchor_id), reply_markup=None
            )
        except TelegramBadRequest:
            pass

    allowed, _reason, latest_id = await db.check_lead_rate_limit(
        user.id,
        settings.lead_cooldown_minutes * 60,
        settings.max_leads_per_day,
    )
    if not allowed:
        await db.clear_session_step(user.id)
        await message.answer(
            _limit_text(content, latest_id), reply_markup=ReplyKeyboardRemove()
        )
        await bot.send_message(
            chat_id=message.chat.id,
            text="Прямой контакт турагента:",
            reply_markup=_direct_agent_kb(content),
        )
        return

    direction = str(data.get("direction") or "Помогите выбрать")
    guide_key = str(data.get("guide_key") or "default")
    source = str(data.get("source") or "direct")

    lead_id = await db.create_lead(
        user_id=user.id,
        chat_id=message.chat.id,
        full_name=user.full_name,
        username=user.username,
        phone=phone,
        contact_method=contact_method,
        source=source,
        direction=direction,
        guide_key=guide_key,
        departure_and_dates=str(data.get("departure_and_dates") or "Не указано"),
        pax=str(data.get("pax") or "Не указан"),
        vacation_type=str(data.get("vacation_type") or "Не указан"),
        budget=str(data.get("budget") or "Не указан"),
        wishes=str(data.get("wishes") or "Без особых пожеланий"),
    )
    await db.mark_session_completed(user.id)

    dative = agent_dative_name(content.agent.name)
    genitive = agent_genitive_name(content.agent.name)
    await message.answer(
        f"✅ Заявка #{lead_id} принята! Передаю параметры {dative} и открываю памятку…",
        reply_markup=ReplyKeyboardRemove(),
    )

    guide = content.get_guide(guide_key)
    has_username = bool(user.username)
    blocks: list[str] = [f"🎉 <b>Готово! Ваша заявка #{lead_id} уже у {genitive}.</b>"]
    if not has_username:
        blocks.append(
            "🔒 Заметил, что у вас скрыт @username в Telegram. Из-за настроек приватности "
            f"{html.escape(content.agent.name)} может не суметь написать вам первой.\n"
            "Нажмите зелёную кнопку ниже и отправьте заготовленное приветствие, "
            "чтобы мы прислали подборку прямо в Telegram:"
        )
    else:
        blocks.append(
            f"{html.escape(content.agent.name)} изучит параметры и скоро свяжется с вами "
            "с первыми вариантами отелей."
        )
    blocks.append(
        f"📖 <b>{html.escape(guide.title)}</b>\n"
        f"<blockquote expandable>{html.escape(guide.summary)}</blockquote>"
    )
    final_text = "\n\n".join(blocks)
    final_kb = build_final_guide_kb(
        content, lead_id=lead_id, direction=direction, has_username=has_username
    )

    try:
        await bot.send_message(
            chat_id=message.chat.id,
            text=final_text,
            reply_markup=final_kb,
            message_effect_id=CONFETTI_EFFECT_ID,
        )
    except TelegramBadRequest:
        await bot.send_message(chat_id=message.chat.id, text=final_text, reply_markup=final_kb)

    if guide.pdf_path is not None:
        pdf_file = Path(guide.pdf_path)
        if pdf_file.is_file():
            await message.answer_document(FSInputFile(pdf_file), caption=f"📄 {guide.title}")


# ----------------------------------------------------------------------
# Commands & Recovery
# ----------------------------------------------------------------------


@router.message(Command("myid"))
async def cmd_myid(message: Message) -> None:
    uid = message.from_user.id if message.from_user else 0
    await message.answer(
        f"Ваш Telegram ID: <code>{uid}</code>\nID этого чата: <code>{message.chat.id}</code>"
    )


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
) -> None:
    user = message.from_user
    if user is None:
        return
    raw_source = (command.args or "").strip()
    source = raw_source[:64] if raw_source else "direct"
    await _start_new_survey(
        bot=bot, chat_id=message.chat.id, user=user, state=state,
        db=db, content=content, settings=settings, source=source,
    )


@router.callback_query(NavCB.filter(F.action == "new_survey"))
async def on_new_survey_button(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
) -> None:
    if callback.message is None:
        return
    await _start_new_survey(
        bot=bot, chat_id=callback.message.chat.id, user=callback.from_user,
        state=state, db=db, content=content, settings=settings, source="repeat",
    )


@router.callback_query(RecoveryCB.filter(F.action == "resume"))
async def on_recovery_resume(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    resumed = await _resume_from_state(
        bot, callback.message.chat.id, callback.from_user, state, db, content
    )
    if not resumed:
        await callback.message.answer(
            "Анкета уже завершена или сброшена. Нажмите /start, чтобы начать новый подбор!"
        )


# ----------------------------------------------------------------------
# Step 1: Direction & Sub-direction
# ----------------------------------------------------------------------


@router.callback_query(StateFilter(SurveyStates.direction), DirCB.filter())
async def on_direction_selected(
    callback: CallbackQuery,
    callback_data: DirCB,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    opt = content.get_direction(callback_data.key)
    if opt is None:
        return

    await _accept(
        state,
        direction_key=opt.key,
        guide_key=opt.guide_key,
        has_sub_options=bool(opt.sub_options),
        direction=opt.label,
        custom_prefix=None,
    )
    chat_id, user = callback.message.chat.id, callback.from_user
    if opt.sub_options:
        await show_step_sub_direction(bot, chat_id, user, state, db, content)
    elif opt.custom_input:
        await show_step_custom_direction(bot, chat_id, user, state, db, content)
    else:
        await show_step_city(bot, chat_id, user, state, db, content)


@router.callback_query(StateFilter(SurveyStates.sub_direction), SubDirCB.filter())
async def on_sub_direction_selected(
    callback: CallbackQuery,
    callback_data: SubDirCB,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    data = await state.get_data()
    direction_opt = content.get_direction(str(data.get("direction_key") or ""))
    if direction_opt is None or not (0 <= callback_data.idx < len(direction_opt.sub_options)):
        return
    sub_label = direction_opt.sub_options[callback_data.idx]
    await _accept(state, direction=f"{direction_opt.label} ({sub_label})")
    await show_step_city(bot, callback.message.chat.id, callback.from_user, state, db, content)


@router.callback_query(
    StateFilter(SurveyStates.sub_direction), NavCB.filter(F.action == "custom_subdir")
)
async def on_custom_subdir(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    data = await state.get_data()
    direction_opt = content.get_direction(str(data.get("direction_key") or ""))
    prefix = direction_opt.label if direction_opt else None
    await _accept(state, custom_prefix=prefix)
    await show_step_custom_direction(
        bot, callback.message.chat.id, callback.from_user, state, db, content
    )


@router.message(StateFilter(SurveyStates.custom_direction), TEXT)
async def on_custom_direction_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_direction(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    data = await state.get_data()
    prefix = data.get("custom_prefix")
    if prefix:
        await _accept(state, direction=f"{prefix} ({result.cleaned})")
    else:
        await _accept(state, direction=result.cleaned, guide_key="default")
    await show_step_city(bot, message.chat.id, message.from_user, state, db, content)


# ----------------------------------------------------------------------
# Step 2: Departure city (free text)
# ----------------------------------------------------------------------


@router.message(StateFilter(SurveyStates.departure_city), TEXT)
async def on_city_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_city(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    await _accept(state, departure_city=result.cleaned)
    await show_step_dates(bot, message.chat.id, message.from_user, state, db, content)


# ----------------------------------------------------------------------
# Step 3: Dates
# ----------------------------------------------------------------------


async def _store_dates(state: FSMContext, dates: str) -> None:
    data = await state.get_data()
    city = str(data.get("departure_city") or "Город не указан")
    await _accept(state, departure_dates=dates, departure_and_dates=f"{city}, {dates}")


@router.callback_query(
    StateFilter(SurveyStates.departure_dates),
    NavCB.filter(F.action.in_({"flex_dates", "soon_dates"})),
)
async def on_quick_dates(
    callback: CallbackQuery,
    callback_data: NavCB,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    dates = (
        "Гибкие даты (обсудим при подборе)"
        if callback_data.action == "flex_dates"
        else "Ближайшие 2–3 недели"
    )
    await _store_dates(state, dates)
    await show_step_pax(bot, callback.message.chat.id, callback.from_user, state, db, content)


@router.message(StateFilter(SurveyStates.departure_dates), TEXT)
async def on_dates_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_dates(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    await _store_dates(state, result.cleaned)
    await show_step_pax(bot, message.chat.id, message.from_user, state, db, content)


# ----------------------------------------------------------------------
# Step 4: Travelers composition & children ages
# ----------------------------------------------------------------------


@router.callback_query(StateFilter(SurveyStates.pax_preset), PaxCB.filter())
async def on_pax_selected(
    callback: CallbackQuery,
    callback_data: PaxCB,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    if not (0 <= callback_data.idx < len(content.pax_options)):
        return
    opt = content.pax_options[callback_data.idx]
    chat_id, user = callback.message.chat.id, callback.from_user

    if opt.needs_kids_age:
        await _accept(state, pax_base=opt.label, pax=None)
        await show_step_children_ages(bot, chat_id, user, state, db, content)
    elif opt.custom_input:
        await show_step_pax_custom(bot, chat_id, user, state, db, content)
    else:
        await _accept(state, pax=opt.label)
        await show_step_vacation_type(bot, chat_id, user, state, db, content)


@router.message(StateFilter(SurveyStates.children_ages), TEXT)
async def on_children_ages_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_children_ages(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    data = await state.get_data()
    pax_base = str(data.get("pax_base") or "С детьми")
    await _accept(state, pax=f"{pax_base} ({result.cleaned})")
    await show_step_vacation_type(bot, message.chat.id, message.from_user, state, db, content)


@router.message(StateFilter(SurveyStates.pax_custom), TEXT)
async def on_pax_custom_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_pax_custom(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    await _accept(state, pax=result.cleaned)
    await show_step_vacation_type(bot, message.chat.id, message.from_user, state, db, content)


# ----------------------------------------------------------------------
# Step 5: Vacation type
# ----------------------------------------------------------------------


@router.callback_query(StateFilter(SurveyStates.vacation_type), VacCB.filter())
async def on_vacation_type_selected(
    callback: CallbackQuery,
    callback_data: VacCB,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    if not (0 <= callback_data.idx < len(content.vacation_types)):
        return
    await _accept(state, vacation_type=content.vacation_types[callback_data.idx])
    await show_step_budget(bot, callback.message.chat.id, callback.from_user, state, db, content)


# ----------------------------------------------------------------------
# Step 6: Budget (free text with currency)
# ----------------------------------------------------------------------


@router.message(StateFilter(SurveyStates.budget), TEXT)
async def on_budget_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_budget_custom(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    await _accept(state, budget=result.cleaned)
    await show_step_wishes(bot, message.chat.id, message.from_user, state, db, content)


# ----------------------------------------------------------------------
# Step 7: Wishes
# ----------------------------------------------------------------------


@router.callback_query(StateFilter(SurveyStates.wishes), NavCB.filter(F.action == "skip_wishes"))
async def on_skip_wishes(
    callback: CallbackQuery, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if callback.message is None:
        return
    await _accept(state, wishes="Без особых пожеланий")
    await show_step_contact(bot, callback.message.chat.id, callback.from_user, state, db, content)


@router.message(StateFilter(SurveyStates.wishes), TEXT)
async def on_wishes_text(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    if message.from_user is None or not message.text:
        return
    result = validate_wishes(message.text)
    if not await _handle_text_step(message, bot, state, db, content, result):
        return
    await _accept(state, wishes=result.cleaned)
    await show_step_contact(bot, message.chat.id, message.from_user, state, db, content)


# ----------------------------------------------------------------------
# Final: Contact collection
# ----------------------------------------------------------------------


@router.message(StateFilter(SurveyStates.contact), F.contact)
async def on_contact_shared(
    message: Message,
    bot: Bot,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
) -> None:
    if message.contact is None:
        return
    await safe_react(message, "👍")
    normalized = normalize_phone(message.contact.phone_number) or message.contact.phone_number
    await finalize_survey(
        message, bot, state, db, content, settings,
        phone=normalized, contact_method="contact_button",
    )


@router.message(StateFilter(SurveyStates.contact), F.text == TELEGRAM_ONLY_TEXT)
async def on_contact_telegram_only(
    message: Message,
    bot: Bot,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
) -> None:
    await finalize_survey(
        message, bot, state, db, content, settings,
        phone=None, contact_method="telegram_only",
    )


@router.message(StateFilter(SurveyStates.contact), TEXT)
async def on_contact_manual_phone(
    message: Message,
    bot: Bot,
    state: FSMContext,
    db: Database,
    content: ContentConfig,
    settings: EnvSettings,
) -> None:
    if not message.text:
        return
    phone = normalize_phone(message.text)
    if phone is None:
        await _reject_input(
            message, bot, state, db, content,
            "Не получилось распознать номер. Введите его в формате +7 999 123-45-67 "
            "или нажмите кнопку внизу.",
        )
        return
    await safe_react(message, "👍")
    await finalize_survey(
        message, bot, state, db, content, settings,
        phone=phone, contact_method="manual_phone",
    )


# ----------------------------------------------------------------------
# Universal Back Navigation
# ----------------------------------------------------------------------


@router.callback_query(NavCB.filter(F.action == "back"))
async def on_nav_back(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    db: Database,
    content: ContentConfig,
) -> None:
    if callback.message is None:
        return
    current = await state.get_state()
    if current is None:
        return
    data = await state.get_data()
    chat_id, user = callback.message.chat.id, callback.from_user
    await state.update_data(invalid_attempts=0, step_error=None)
    S = SurveyStates

    if current == S.custom_direction.state and data.get("custom_prefix"):
        await state.update_data(custom_prefix=None)
        await show_step_sub_direction(bot, chat_id, user, state, db, content)
    elif current in (S.sub_direction.state, S.custom_direction.state):
        await state.update_data(
            direction=None, direction_key=None, has_sub_options=False, custom_prefix=None
        )
        await show_step_direction(bot, chat_id, user, state, db, content)
    elif current == S.departure_city.state:
        if data.get("has_sub_options"):
            await show_step_sub_direction(bot, chat_id, user, state, db, content)
        else:
            await state.update_data(direction=None)
            await show_step_direction(bot, chat_id, user, state, db, content)
    elif current == S.departure_dates.state:
        await state.update_data(departure_city=None)
        await show_step_city(bot, chat_id, user, state, db, content)
    elif current == S.pax_preset.state:
        await state.update_data(departure_dates=None, departure_and_dates=None)
        await show_step_dates(bot, chat_id, user, state, db, content)
    elif current in (S.children_ages.state, S.pax_custom.state, S.vacation_type.state):
        await state.update_data(pax=None, pax_base=None)
        await show_step_pax(bot, chat_id, user, state, db, content)
    elif current == S.budget.state:
        await state.update_data(vacation_type=None)
        await show_step_vacation_type(bot, chat_id, user, state, db, content)
    elif current == S.wishes.state:
        await state.update_data(budget=None)
        await show_step_budget(bot, chat_id, user, state, db, content)
    elif current == S.contact.state:
        prompt_id = data.get("contact_prompt_msg_id")
        if prompt_id:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=int(prompt_id))
            except TelegramBadRequest:
                pass
        await state.update_data(contact_prompt_msg_id=None, wishes=None)
        await dismiss_reply_keyboard(bot, chat_id)
        await show_step_wishes(bot, chat_id, user, state, db, content)


# ----------------------------------------------------------------------
# Fallback: anything unexpected while the survey is active
# (registered in main.py AFTER the admin router so admin commands still work)
# ----------------------------------------------------------------------


@fallback_router.message(StateFilter(SurveyStates))
async def on_survey_unexpected_input(
    message: Message, state: FSMContext, bot: Bot, db: Database, content: ContentConfig
) -> None:
    current = await state.get_state()
    if message.text and message.text.startswith("/"):
        error = "Команды недоступны во время анкеты. Ответьте на вопрос или нажмите /start, чтобы начать заново."
    elif current == SurveyStates.contact.state:
        error = "Нажмите кнопку внизу или введите номер телефона текстом."
    elif current in TEXT_INPUT_STATES:
        error = "Ответьте, пожалуйста, текстом."
    else:
        error = "Выберите вариант кнопкой ниже 👇"
    await _reject_input(message, bot, state, db, content, error)
