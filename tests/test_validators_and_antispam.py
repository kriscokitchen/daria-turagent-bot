from __future__ import annotations

from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage

from bot.callbacks import LeadCB
from bot.db.database import Database
from bot.keyboards.survey_kb import (
    agent_dative_name,
    agent_genitive_name,
    agent_instrumental_name,
)
from bot.services.validators import (
    check_common_spam,
    strip_leading_emoji,
    validate_budget_custom,
    validate_children_ages,
    validate_city,
    validate_dates,
    validate_direction,
    validate_pax_custom,
    validate_wishes,
)
from bot.settings import ContentConfig, EnvSettings
from tests.conftest import FakeBotSession
from tests.test_survey_and_admin import (
    _cb_update,
    _complete_survey_for_private_user,
    _make_user,
    _msg_update,
)


def test_agent_declensions_for_daria() -> None:
    assert agent_genitive_name("Дарья") == "Дарьи"
    assert agent_dative_name("Дарья") == "Дарье"
    assert agent_instrumental_name("Дарья") == "Дарьей"
    assert agent_genitive_name("Анна") == "Анны"
    assert agent_instrumental_name("Анна") == "Анной"
    assert agent_genitive_name("Ольга") == "Ольги"


def test_passport_rules_are_six_months_everywhere(content: ContentConfig) -> None:
    for key, guide in content.guides.items():
        assert "120 дней" not in guide.summary
        assert "4 месяцев" not in guide.summary
        assert "6 месяцев" in guide.summary, f"Guide {key!r} missing 6-month passport note"


def test_common_spam_no_false_positives_and_blocks_junk() -> None:
    # Real tourist inputs must NOT trigger false positives
    for ok_text in (
        "250 тысяч рублей",
        "подстрахуйте по датам",
        "Санкт-Петербург",
        "встреча в аэропорту",
        "колебания курса рубля",
        "скидка на раннее бронирование",
        "100000 ₽",
    ):
        assert check_common_spam(ok_text) is None, f"False positive on {ok_text!r}"

    # Spam, links, profanity, keyboard smash must be rejected
    for bad_text in (
        "https://casino.xyz",
        "t.me/spam_channel",
        "ааааааааа",
        "фывапролд",
        "йцукенгшщ",
        "asdfghjkl",
        "😂😂😂",
        "иди нахуй",
    ):
        assert check_common_spam(bad_text) is not None, f"Missed spam {bad_text!r}"


def test_field_validators() -> None:
    assert validate_direction("Япония").ok
    assert not validate_direction("12345").ok

    assert validate_city("Минск").ok
    assert validate_city("Минск (Беларусь)").ok
    assert validate_city("Минск / Варшава").ok
    assert validate_city("Санкт-Петербург").ok
    assert validate_city("Ростов-на-Дону").ok
    assert not validate_city("Москва 123").ok

    assert validate_dates("10–15 ноября на 10 ночей").ok
    assert validate_dates("в мае на неделю").ok
    assert not validate_dates("привет как дела").ok

    assert validate_children_ages("5 лет").ok
    assert validate_children_ages("3 и 9 лет").ok
    assert validate_children_ages("8 месяцев").ok
    assert not validate_children_ages("25 лет").ok
    assert not validate_children_ages("привет").ok

    assert validate_pax_custom("4 взрослых + 1 ребёнок 6 лет").ok
    assert not validate_pax_custom("999 человек").ok

    # Budget with $, €, ₽ (including European thousand separators & repeated digits)
    assert validate_budget_custom("2500 $").ok
    assert validate_budget_custom("2.500 $").ok
    assert validate_budget_custom("2,500 €").ok
    assert validate_budget_custom("150.000 руб").ok
    assert validate_budget_custom("от 2 до 2к $").ok
    assert validate_budget_custom("3000 евро").ok
    assert validate_budget_custom("250 тыс. ₽").ok
    assert validate_budget_custom("250 000 рублей").ok
    assert validate_budget_custom("1.5 млн руб").ok
    assert not validate_budget_custom("2500").ok  # missing currency
    assert not validate_budget_custom("5 рублей").ok
    assert not validate_budget_custom("бесплатно").ok

    assert validate_wishes("Первая линия, песчаный пляж").ok
    assert not validate_wishes("https://spam.ru").ok

    assert strip_leading_emoji("🌴 Азия (Таиланд)") == "Азия (Таиланд)"


async def test_cooldown_repeat_survey_ban_and_bridge_limit(
    dp: Dispatcher,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    bot_and_session: tuple[Bot, FakeBotSession],
) -> None:
    bot, session = bot_and_session
    client = _make_user(8001, "Елена", username="elena_trip")
    admin_user = _make_user(90001, "Дарья", username="xydzhni")

    await _complete_survey_for_private_user(dp, bot, session, client)
    lead = await db.get_latest_lead_for_user(client.id)
    assert lead is not None

    # 1. Immediate repeat /start is blocked by 15-min cooldown, with direct link to Daria
    session.calls.clear()
    await dp.feed_update(bot, _msg_update(client, text="/start"))
    replies = [
        c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == client.id
    ]
    assert len(replies) == 1
    assert "уже передана Дарье" in replies[0].text
    urls = [
        b.url
        for row in replies[0].reply_markup.inline_keyboard
        for b in row
        if b.url
    ]
    assert "https://t.me/xydzhni" in urls

    # 2. After cooldown expires (simulate aging lead), user CAN submit a repeat request
    await db.reset_user_lead_cooldown(client.id)
    allowed, reason, _ = await db.check_lead_rate_limit(client.id, 900.0, 3)
    assert allowed is True and reason is None

    # 3. Bridge spam filter rejects links and enforces hourly cap (5 msgs/hr)
    session.calls.clear()
    await dp.feed_update(bot, _msg_update(client, text="Смотрите https://spam.xyz"))
    to_admin = [c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == 90001]
    assert to_admin == []

    for i in range(5):
        await dp.feed_update(bot, _msg_update(client, text=f"Уточнение номер {i + 1}"))
    session.calls.clear()
    await dp.feed_update(bot, _msg_update(client, text="Шестое сообщение подряд"))
    to_admin_6 = [c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == 90001]
    assert to_admin_6 == []

    # 4. Admin bans spammer in 1 tap -> AntiSpamMiddleware drops all further updates
    await dp.feed_update(
        bot,
        _cb_update(admin_user, LeadCB(action="ban", lead_id=lead["id"]).pack()),
    )
    assert await db.is_user_blocked(client.id) is True

    session.calls.clear()
    await dp.feed_update(bot, _msg_update(client, text="/start"))
    assert session.calls == []
