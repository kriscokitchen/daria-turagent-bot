from __future__ import annotations

import time
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import (
    CallbackQuery,
    Chat,
    Contact,
    Message,
    ReplyKeyboardRemove,
    Update,
    User,
)

from bot.callbacks import DirCB, LeadCB, NavCB, PaxCB, SubDirCB, VacCB
from bot.db.database import Database
from bot.db.fsm_storage import SQLiteFSMStorage
from bot.services.outbox_worker import process_outbox_batch
from bot.services.recovery_worker import process_abandoned_sessions
from bot.settings import ContentConfig, EnvSettings
from tests.conftest import FakeBotSession

_UPDATE_SEQ = 0


def _next_update_id() -> int:
    global _UPDATE_SEQ
    _UPDATE_SEQ += 1
    return _UPDATE_SEQ


def _make_user(user_id: int, first_name: str, username: str | None = None) -> User:
    return User(id=user_id, is_bot=False, first_name=first_name, username=username)


def _msg_update(
    user: User,
    *,
    text: str | None = None,
    contact: Contact | None = None,
    msg_id: int | None = None,
) -> Update:
    uid = _next_update_id()
    return Update(
        update_id=uid,
        message=Message(
            message_id=msg_id or (1000 + uid),
            date=datetime.now(timezone.utc),
            chat=Chat(id=user.id, type="private"),
            from_user=user,
            text=text,
            contact=contact,
        ),
    )


def _cb_update(user: User, data: str, anchor_msg_id: int = 101) -> Update:
    uid = _next_update_id()
    return Update(
        update_id=uid,
        callback_query=CallbackQuery(
            id=f"cb_{uid}",
            from_user=user,
            chat_instance=f"ci_{user.id}",
            data=data,
            message=Message(
                message_id=anchor_msg_id,
                date=datetime.now(timezone.utc),
                chat=Chat(id=user.id, type="private"),
                from_user=User(id=123456789, is_bot=True, first_name="Bot"),
                text="anchor",
            ),
        ),
    )


async def _complete_survey_for_private_user(
    dp: Dispatcher,
    bot: Bot,
    session: FakeBotSession,
    user: User,
) -> None:
    # /start threads_dec10
    await dp.feed_update(bot, _msg_update(user, text="/start threads_dec10"))
    # Select Asia
    await dp.feed_update(bot, _cb_update(user, DirCB(key="asia").pack()))
    # Select Thailand (idx=0)
    await dp.feed_update(bot, _cb_update(user, SubDirCB(idx=0).pack()))
    # Test Back navigation to sub_direction, then select Thailand again
    await dp.feed_update(bot, _cb_update(user, NavCB(action="back").pack()))
    await dp.feed_update(bot, _cb_update(user, SubDirCB(idx=0).pack()))
    # Departure city (free text)
    await dp.feed_update(bot, _msg_update(user, text="Минск"))
    # Departure dates (free text)
    await dp.feed_update(bot, _msg_update(user, text="10 декабря на 10 ночей"))
    # Pax preset: 2 adults + 1 child (idx=1)
    await dp.feed_update(bot, _cb_update(user, PaxCB(idx=1).pack()))
    # Children age
    await dp.feed_update(bot, _msg_update(user, text="5 лет"))
    # Vacation type: family (idx=2)
    await dp.feed_update(bot, _cb_update(user, VacCB(idx=2).pack()))
    # Budget (free text with currency)
    await dp.feed_update(bot, _msg_update(user, text="3000 $"))
    # Wishes
    await dp.feed_update(
        bot, _msg_update(user, text="Первая линия и детский клуб")
    )
    # Contact shared via button
    await dp.feed_update(
        bot,
        _msg_update(
            user,
            contact=Contact(
                phone_number="8 (999) 555-44-33",
                first_name=user.first_name,
                user_id=user.id,
            ),
        ),
    )


async def test_full_survey_flow_outbox_and_admin_bridge(
    dp: Dispatcher,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    bot_and_session: tuple[Bot, FakeBotSession],
) -> None:
    bot, session = bot_and_session
    client = _make_user(5001, "Мария", username=None)
    admin_user = _make_user(90001, "Дарья", username="daria_travel_agent")

    await _complete_survey_for_private_user(dp, bot, session, client)

    # 1. Verify lead created accurately in SQLite
    lead = await db.get_latest_lead_for_user(client.id)
    assert lead is not None
    assert lead["source"] == "threads_dec10"
    assert lead["direction"] == "🌴 Азия (Таиланд)"
    assert lead["guide_key"] == "asia"
    assert lead["departure_and_dates"] == "Минск, 10 декабря на 10 ночей"
    assert lead["pax"] == "2 взрослых + 1 ребёнок (5 лет)"
    assert lead["budget"] == "3000 $"
    assert lead["phone"] == "+79995554433"
    assert lead["admin_notified"] == 0

    # Verify guide message + privacy trigger + Russian declension ("у Дарьи")
    sent_to_client = [
        c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == client.id
    ]
    assert any(isinstance(c.reply_markup, ReplyKeyboardRemove) for c in sent_to_client)
    guide_msg = sent_to_client[-1]
    assert "у Дарьи" in guide_msg.text
    assert "Памятка по Азии перед бронированием" in guide_msg.text
    assert "скрыт @username" in guide_msg.text
    btn_urls = [
        btn.url
        for row in guide_msg.reply_markup.inline_keyboard
        for btn in row
        if btn.url
    ]
    assert any("https://t.me/xydzhni?text=" in u for u in btn_urls)

    # 2. Outbox delivery with simulated effect rejection fallback
    session.calls.clear()
    session.fail_on_effect = True
    delivered = await process_outbox_batch(bot, db, settings, content)
    assert delivered == 1

    delivered_lead = await db.get_lead(lead["id"])
    assert delivered_lead is not None
    assert delivered_lead["admin_notified"] == 1
    assert "90001" in delivered_lead["admin_messages"]
    admin_card_msg_id = delivered_lead["admin_messages"]["90001"]

    # 3. Admin clicks "Взять в работу"
    session.fail_on_effect = False
    session.calls.clear()
    await dp.feed_update(
        bot,
        _cb_update(
            admin_user,
            LeadCB(action="work", lead_id=lead["id"]).pack(),
            anchor_msg_id=admin_card_msg_id,
        ),
    )
    worked_lead = await db.get_lead(lead["id"])
    assert worked_lead is not None
    assert worked_lead["status"] == "in_progress"
    assert any(
        isinstance(c, EditMessageText) and c.message_id == admin_card_msg_id
        for c in session.calls
    )

    # 4. Admin replies via bot bridge
    session.calls.clear()
    await dp.feed_update(
        bot,
        _cb_update(
            admin_user,
            LeadCB(action="reply", lead_id=lead["id"]).pack(),
            anchor_msg_id=admin_card_msg_id,
        ),
    )
    await dp.feed_update(
        bot,
        _msg_update(admin_user, text="Подобрала 3 отеля на Пхукете!"),
    )
    bridge_to_client = [
        c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == client.id
    ]
    assert len(bridge_to_client) == 1
    assert "Подобрала 3 отеля на Пхукете!" in bridge_to_client[0].text

    # 5. Client replies back in idle state -> forwarded to admin with reply_to_message_id
    session.calls.clear()
    await dp.feed_update(
        bot,
        _msg_update(client, text="Спасибо, второй вариант супер!"),
    )
    forwarded = [
        c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == 90001
    ]
    assert len(forwarded) == 1
    assert "Спасибо, второй вариант супер!" in forwarded[0].text
    assert forwarded[0].reply_to_message_id == admin_card_msg_id

    # 6. Unknown slash command from client must NOT be forwarded to admin
    session.calls.clear()
    await dp.feed_update(bot, _msg_update(client, text="/unknown_cmd"))
    forwarded_cmd = [
        c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == 90001
    ]
    assert forwarded_cmd == []


async def test_recovery_worker_sends_exactly_one_reminder(
    dp: Dispatcher,
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    bot_and_session: tuple[Bot, FakeBotSession],
) -> None:
    bot, session = bot_and_session
    client = _make_user(6002, "Сергей", username="sergey_k")

    await dp.feed_update(bot, _msg_update(client, text="/start thr_recovery"))
    await dp.feed_update(bot, _cb_update(client, DirCB(key="turkey").pack()))

    session.calls.clear()
    storage = SQLiteFSMStorage(db)
    future_now = time.time() + 1800

    first_run = await process_abandoned_sessions(
        bot, db, settings, content, storage, now=future_now
    )
    second_run = await process_abandoned_sessions(
        bot, db, settings, content, storage, now=future_now + 60
    )

    assert first_run == 1
    assert second_run == 0
    reminders = [
        c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == client.id
    ]
    assert len(reminders) == 1
    assert "Продолжить подбор" in str(reminders[0].reply_markup)


async def test_outbox_skips_unreachable_admin_chat_and_delivers_to_others(
    db: Database,
    settings: EnvSettings,
    content: ContentConfig,
    bot_and_session: tuple[Bot, FakeBotSession],
) -> None:
    bot, session = bot_and_session
    session.bad_request_chat_ids.add(8344542428)

    multi_settings = EnvSettings(
        bot_token=settings.bot_token,
        admin_chat_ids=[8344542428, 90001],
        db_path=settings.db_path,
        content_config_path=settings.content_config_path,
        reminder_delay_minutes=settings.reminder_delay_minutes,
        outbox_poll_interval=0.1,
    )

    lead_id = await db.create_lead(
        user_id=7001,
        chat_id=7001,
        full_name="Тест Админ",
        username="test_user",
        phone=None,
        contact_method="telegram_only",
        source="threads_test",
        direction="🌴 Азия (Таиланд)",
        guide_key="asia",
        departure_and_dates="Москва, ноябрь",
        pax="2 взрослых",
        vacation_type="🏖 Пляжный релакс",
        budget="250 000 – 350 000 ₽",
        wishes="Без пожеланий",
    )

    delivered = await process_outbox_batch(bot, db, multi_settings, content)
    assert delivered == 1

    saved = await db.get_lead(lead_id)
    assert saved is not None
    assert saved["admin_notified"] == 1
    assert list(saved["admin_messages"].keys()) == ["90001"]


def test_multiple_agent_channels_in_final_keyboard(content: ContentConfig) -> None:
    from dataclasses import replace
    from bot.keyboards.survey_kb import build_final_guide_kb

    multi_agent = replace(
        content.agent,
        channels=(
            ("📖 Канал 1", "https://t.me/channel_one"),
            ("🔥 Горящие туры", "https://t.me/channel_two"),
        ),
    )
    multi_content = replace(content, agent=multi_agent)
    kb = build_final_guide_kb(
        multi_content, lead_id=1, direction="🇹🇷 Турция", has_username=True
    )
    urls = [btn.url for row in kb.inline_keyboard for btn in row if btn.url]
    assert "https://t.me/channel_one" in urls
    assert "https://t.me/channel_two" in urls
