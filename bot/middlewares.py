from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.db.database import Database
from bot.settings import EnvSettings


class AntiSpamMiddleware(BaseMiddleware):
    """Drops updates from blocked users and throttles message/callback floods.

    Admins are never throttled or blocked so they can't lock themselves out.
    """

    def __init__(
        self,
        *,
        msg_min_interval: float = 0.7,
        msg_window_sec: float = 20.0,
        msg_window_limit: int = 7,
        cb_min_interval: float = 0.25,
    ) -> None:
        self.msg_min_interval = msg_min_interval
        self.msg_window_sec = msg_window_sec
        self.msg_window_limit = msg_window_limit
        self.cb_min_interval = cb_min_interval
        self._msg_history: dict[int, deque[float]] = defaultdict(deque)
        self._last_cb: dict[int, float] = {}
        self._last_warn: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        settings: EnvSettings | None = data.get("settings")
        db: Database | None = data.get("db")

        if settings is not None and user.id in settings.admin_chat_ids:
            return await handler(event, data)

        if db is not None and await db.is_user_blocked(user.id):
            if isinstance(event, CallbackQuery):
                try:
                    await event.answer()
                except Exception:
                    pass
            return None

        now = time.monotonic()

        if isinstance(event, CallbackQuery):
            last = self._last_cb.get(user.id, 0.0)
            if now - last < self.cb_min_interval:
                try:
                    await event.answer()
                except Exception:
                    pass
                return None
            self._last_cb[user.id] = now
            return await handler(event, data)

        if isinstance(event, Message):
            history = self._msg_history[user.id]
            while history and now - history[0] > self.msg_window_sec:
                history.popleft()

            too_fast = bool(history) and now - history[-1] < self.msg_min_interval
            too_many = len(history) >= self.msg_window_limit
            history.append(now)

            if too_fast or too_many:
                if now - self._last_warn.get(user.id, 0.0) > self.msg_window_sec:
                    self._last_warn[user.id] = now
                    try:
                        await event.answer(
                            "Слишком много сообщений подряд. Подождите немного, пожалуйста 🙏"
                        )
                    except Exception:
                        pass
                return None

        return await handler(event, data)
