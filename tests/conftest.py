from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageText,
    GetMe,
    SendContact,
    SendDocument,
    SendMessage,
    SendPhoto,
    SetMessageReaction,
    TelegramMethod,
)
from aiogram.methods.base import TelegramType
from aiogram.types import Chat, Message, User
from aiogram.utils.callback_answer import CallbackAnswerMiddleware

from bot.db.database import Database
from bot.db.fsm_storage import SQLiteFSMStorage
from bot.handlers import admin, survey
from bot.middlewares import AntiSpamMiddleware
from bot.settings import ContentConfig, EnvSettings, load_content_config


class FakeBotSession(BaseSession):
    """In-memory aiogram session capturing outgoing API requests for offline tests."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.fail_on_effect: bool = False
        self.bad_request_chat_ids: set[int] = set()
        self._msg_seq: int = 100

    async def close(self) -> None:
        return None

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        if False:
            yield b""

    def _next_id(self) -> int:
        self._msg_seq += 1
        return self._msg_seq

    @staticmethod
    def _dummy_message(
        chat_id: int | str,
        message_id: int,
        text: str | None = None,
    ) -> Message:
        cid = int(chat_id)
        return Message(
            message_id=message_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=cid, type="private" if cid > 0 else "supergroup"),
            text=text,
        )

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> Any:
        self.calls.append(method)

        if isinstance(method, SendMessage):
            if int(method.chat_id) in self.bad_request_chat_ids:
                raise TelegramBadRequest(
                    method=method, message="Bad Request: chat not found"
                )
            if self.fail_on_effect and getattr(method, "message_effect_id", None):
                raise TelegramBadRequest(
                    method=method, message="Bad Request: EFFECT_ID_INVALID"
                )
            return self._dummy_message(method.chat_id, self._next_id(), method.text)

        if isinstance(method, EditMessageText):
            return self._dummy_message(
                method.chat_id or 1,
                int(method.message_id or self._next_id()),
                method.text,
            )

        if isinstance(method, (SendContact, SendPhoto, SendDocument)):
            return self._dummy_message(method.chat_id, self._next_id(), None)

        if isinstance(method, (DeleteMessage, SetMessageReaction, AnswerCallbackQuery)):
            return True

        if isinstance(method, GetMe):
            return User(
                id=123456789,
                is_bot=True,
                first_name="DariaQualBot",
                username="daria_qual_bot",
            )

        return True


@pytest.fixture
async def db(tmp_path: Path) -> AsyncGenerator[Database, None]:
    database = Database(tmp_path / "test_bot.sqlite3")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
def content() -> ContentConfig:
    cfg_path = Path(__file__).resolve().parent.parent / "config" / "content.toml"
    return load_content_config(cfg_path)


@pytest.fixture
def settings(tmp_path: Path) -> EnvSettings:
    return EnvSettings(
        bot_token="123456789:AAE_test_token_placeholder_1234567890",
        admin_chat_ids=[90001],
        db_path=tmp_path / "test_bot.sqlite3",
        content_config_path=Path("config/content.toml"),
        reminder_delay_minutes=15,
        outbox_poll_interval=0.1,
    )


@pytest.fixture
async def bot_and_session() -> AsyncGenerator[tuple[Bot, FakeBotSession], None]:
    session = FakeBotSession()
    bot = Bot(
        token="123456789:AAE_test_token_placeholder_1234567890",
        session=session,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )
    try:
        yield bot, session
    finally:
        await bot.session.close()


@pytest.fixture
def dp(db: Database, settings: EnvSettings, content: ContentConfig) -> AsyncGenerator[Dispatcher, None]:
    routers = (survey.router, admin.router, admin.idle_router, survey.fallback_router)
    for r in routers:
        r._parent_router = None
    storage = SQLiteFSMStorage(db)
    dispatcher = Dispatcher(storage=storage)
    dispatcher["db"] = db
    dispatcher["settings"] = settings
    dispatcher["content"] = content
    antispam = AntiSpamMiddleware(msg_min_interval=0.0, cb_min_interval=0.0, msg_window_limit=1000)
    dispatcher.message.outer_middleware(antispam)
    dispatcher.callback_query.outer_middleware(antispam)
    dispatcher.callback_query.middleware(CallbackAnswerMiddleware())
    for r in routers:
        dispatcher.include_router(r)
    try:
        yield dispatcher
    finally:
        for r in routers:
            r._parent_router = None
