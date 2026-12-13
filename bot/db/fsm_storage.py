from __future__ import annotations

from typing import Any, Mapping

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

from bot.db.database import Database


def serialize_storage_key(key: StorageKey) -> str:
    """Build deterministic primary key from aiogram StorageKey."""
    thread_part = key.thread_id or 0
    return f"{key.bot_id}:{key.chat_id}:{key.user_id}:{thread_part}:{key.destiny}"


class SQLiteFSMStorage(BaseStorage):
    """Persistent aiogram 3 FSM storage backed by SQLite."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        state_str = state.state if isinstance(state, State) else state
        await self.db.fsm_set_state(serialize_storage_key(key), state_str)

    async def get_state(self, key: StorageKey) -> str | None:
        return await self.db.fsm_get_state(serialize_storage_key(key))

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        await self.db.fsm_set_data(serialize_storage_key(key), dict(data))

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        return await self.db.fsm_get_data(serialize_storage_key(key))

    async def close(self) -> None:
        # Connection lifecycle is managed by Database.close() at app shutdown.
        return None
