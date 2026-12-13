from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite


class Database:
    """Async SQLite repository configured in WAL mode for bot persistence."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        """Open SQLite connection, apply WAL pragmas, and ensure schema exists."""
        if self._conn is not None:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode = WAL;")
        await conn.execute("PRAGMA synchronous = NORMAL;")
        await conn.execute("PRAGMA busy_timeout = 5000;")
        await conn.execute("PRAGMA foreign_keys = ON;")
        await self._init_schema(conn)
        self._conn = conn

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected; call connect() first")
        return self._conn

    @asynccontextmanager
    async def _write_tx(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialize write transactions using BEGIN IMMEDIATE outside network calls."""
        async with self._write_lock:
            conn = self.conn
            await conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    @staticmethod
    async def _init_schema(conn: aiosqlite.Connection) -> None:
        await conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS fsm_storage (
                storage_key TEXT PRIMARY KEY,
                state TEXT,
                data_json TEXT NOT NULL DEFAULT '{}',
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS survey_sessions (
                user_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                full_name TEXT,
                username TEXT,
                source TEXT NOT NULL DEFAULT 'direct',
                current_step TEXT,
                anchor_msg_id INTEGER,
                reminder_sent INTEGER NOT NULL DEFAULT 0,
                completed INTEGER NOT NULL DEFAULT 0,
                started_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_abandoned
                ON survey_sessions (completed, reminder_sent, updated_at);

            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                username TEXT,
                phone TEXT,
                contact_method TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'direct',
                direction TEXT NOT NULL,
                guide_key TEXT NOT NULL,
                departure_and_dates TEXT NOT NULL,
                pax TEXT NOT NULL,
                vacation_type TEXT NOT NULL,
                budget TEXT NOT NULL,
                wishes TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                history_json TEXT NOT NULL DEFAULT '[]',
                admin_notified INTEGER NOT NULL DEFAULT 0,
                admin_messages_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_leads_outbox
                ON leads (admin_notified, id);

            CREATE INDEX IF NOT EXISTS idx_leads_user
                ON leads (user_id, id);

            CREATE TABLE IF NOT EXISTS messages_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER NOT NULL,
                sender_role TEXT NOT NULL,
                text TEXT,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_lead
                ON messages_log (lead_id, sender_role, created_at);

            CREATE TABLE IF NOT EXISTS blocked_users (
                user_id INTEGER PRIMARY KEY,
                reason TEXT,
                created_at REAL NOT NULL
            );
            """
        )
        await conn.commit()

    # ------------------------------------------------------------------
    # FSM storage primitives
    # ------------------------------------------------------------------

    async def fsm_get_state(self, storage_key: str) -> str | None:
        async with self.conn.execute(
            "SELECT state FROM fsm_storage WHERE storage_key = ?",
            (storage_key,),
        ) as cur:
            row = await cur.fetchone()
            return row["state"] if row else None

    async def fsm_set_state(self, storage_key: str, state: str | None) -> None:
        now = time.time()
        async with self._write_tx() as conn:
            await conn.execute(
                """
                INSERT INTO fsm_storage (storage_key, state, data_json, updated_at)
                VALUES (?, ?, '{}', ?)
                ON CONFLICT(storage_key) DO UPDATE SET
                    state = excluded.state,
                    updated_at = excluded.updated_at
                """,
                (storage_key, state, now),
            )

    async def fsm_get_data(self, storage_key: str) -> dict[str, Any]:
        async with self.conn.execute(
            "SELECT data_json FROM fsm_storage WHERE storage_key = ?",
            (storage_key,),
        ) as cur:
            row = await cur.fetchone()
            if not row or not row["data_json"]:
                return {}
            parsed = json.loads(row["data_json"])
            return parsed if isinstance(parsed, dict) else {}

    async def fsm_set_data(self, storage_key: str, data: dict[str, Any]) -> None:
        now = time.time()
        payload = json.dumps(data, ensure_ascii=False)
        async with self._write_tx() as conn:
            await conn.execute(
                """
                INSERT INTO fsm_storage (storage_key, state, data_json, updated_at)
                VALUES (?, NULL, ?, ?)
                ON CONFLICT(storage_key) DO UPDATE SET
                    data_json = excluded.data_json,
                    updated_at = excluded.updated_at
                """,
                (storage_key, payload, now),
            )

    # ------------------------------------------------------------------
    # Survey session tracking & abandoned-quiz recovery
    # ------------------------------------------------------------------

    async def upsert_session(
        self,
        *,
        user_id: int,
        chat_id: int,
        full_name: str | None = None,
        username: str | None = None,
        source: str | None = None,
        current_step: str | None = None,
        anchor_msg_id: int | None = None,
        reset_session: bool = False,
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.time()
        async with self._write_tx() as conn:
            if reset_session:
                effective_source = source or "direct"
                await conn.execute(
                    """
                    INSERT INTO survey_sessions (
                        user_id, chat_id, full_name, username, source,
                        current_step, anchor_msg_id, reminder_sent, completed,
                        started_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        chat_id = excluded.chat_id,
                        full_name = COALESCE(excluded.full_name, survey_sessions.full_name),
                        username = excluded.username,
                        source = excluded.source,
                        current_step = excluded.current_step,
                        anchor_msg_id = excluded.anchor_msg_id,
                        reminder_sent = 0,
                        completed = 0,
                        started_at = excluded.started_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        user_id,
                        chat_id,
                        full_name,
                        username,
                        effective_source,
                        current_step,
                        anchor_msg_id,
                        ts,
                        ts,
                    ),
                )
            else:
                effective_source = source or "direct"
                await conn.execute(
                    """
                    INSERT INTO survey_sessions (
                        user_id, chat_id, full_name, username, source,
                        current_step, anchor_msg_id, reminder_sent, completed,
                        started_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        chat_id = excluded.chat_id,
                        full_name = COALESCE(excluded.full_name, survey_sessions.full_name),
                        username = COALESCE(excluded.username, survey_sessions.username),
                        current_step = COALESCE(excluded.current_step, survey_sessions.current_step),
                        anchor_msg_id = COALESCE(excluded.anchor_msg_id, survey_sessions.anchor_msg_id),
                        updated_at = excluded.updated_at
                    """,
                    (
                        user_id,
                        chat_id,
                        full_name,
                        username,
                        effective_source,
                        current_step,
                        anchor_msg_id,
                        ts,
                        ts,
                    ),
                )

    async def mark_session_completed(
        self, user_id: int, now: float | None = None
    ) -> None:
        ts = now if now is not None else time.time()
        async with self._write_tx() as conn:
            await conn.execute(
                """
                UPDATE survey_sessions
                SET completed = 1, current_step = NULL, updated_at = ?
                WHERE user_id = ?
                """,
                (ts, user_id),
            )

    async def clear_session_step(self, user_id: int) -> None:
        """Mark a survey as aborted so the recovery worker never pings it."""
        async with self._write_tx() as conn:
            await conn.execute(
                "UPDATE survey_sessions SET current_step = NULL, updated_at = ? WHERE user_id = ?",
                (time.time(), user_id),
            )

    async def get_abandoned_sessions(
        self, older_than_sec: float, now: float | None = None
    ) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        cutoff = ts - older_than_sec
        async with self.conn.execute(
            """
            SELECT * FROM survey_sessions
            WHERE completed = 0
              AND reminder_sent = 0
              AND current_step IS NOT NULL
              AND updated_at <= ?
            ORDER BY updated_at ASC
            LIMIT 50
            """,
            (cutoff,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def mark_reminder_sent(self, user_id: int) -> bool:
        async with self._write_tx() as conn:
            cur = await conn.execute(
                """
                UPDATE survey_sessions
                SET reminder_sent = 1
                WHERE user_id = ? AND reminder_sent = 0 AND completed = 0
                """,
                (user_id,),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Leads & transactional outbox
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_lead(row: aiosqlite.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        try:
            data["history"] = json.loads(data.get("history_json") or "[]")
        except json.JSONDecodeError:
            data["history"] = []
        try:
            data["admin_messages"] = json.loads(data.get("admin_messages_json") or "{}")
        except json.JSONDecodeError:
            data["admin_messages"] = {}
        return data

    async def create_lead(
        self,
        *,
        user_id: int,
        chat_id: int,
        full_name: str,
        username: str | None,
        phone: str | None,
        contact_method: str,
        source: str,
        direction: str,
        guide_key: str,
        departure_and_dates: str,
        pax: str,
        vacation_type: str,
        budget: str,
        wishes: str,
        now: float | None = None,
    ) -> int:
        ts = now if now is not None else time.time()
        async with self._write_tx() as conn:
            cur = await conn.execute(
                """
                INSERT INTO leads (
                    user_id, chat_id, full_name, username, phone, contact_method,
                    source, direction, guide_key, departure_and_dates, pax,
                    vacation_type, budget, wishes, status, history_json,
                    admin_notified, admin_messages_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', '[]', 0, '{}', ?, ?)
                """,
                (
                    user_id,
                    chat_id,
                    full_name,
                    username,
                    phone,
                    contact_method,
                    source or "direct",
                    direction,
                    guide_key,
                    departure_and_dates,
                    pax,
                    vacation_type,
                    budget,
                    wishes,
                    ts,
                    ts,
                ),
            )
            if cur.lastrowid is None:
                raise RuntimeError("Failed to insert lead row")
            return int(cur.lastrowid)

    async def get_lead(self, lead_id: int) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT * FROM leads WHERE id = ?",
            (lead_id,),
        ) as cur:
            row = await cur.fetchone()
            return self._row_to_lead(row)

    async def get_latest_lead_for_user(self, user_id: int) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT * FROM leads WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            return self._row_to_lead(row)

    async def get_unnotified_leads(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self.conn.execute(
            "SELECT * FROM leads WHERE admin_notified = 0 ORDER BY id ASC LIMIT ?",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
            leads: list[dict[str, Any]] = []
            for row in rows:
                lead = self._row_to_lead(row)
                if lead is not None:
                    leads.append(lead)
            return leads

    async def mark_lead_notified(
        self,
        lead_id: int,
        admin_messages: dict[str, int],
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.time()
        payload = json.dumps(admin_messages, ensure_ascii=False)
        async with self._write_tx() as conn:
            await conn.execute(
                """
                UPDATE leads
                SET admin_notified = 1, admin_messages_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (payload, ts, lead_id),
            )

    async def update_lead_status(
        self,
        lead_id: int,
        new_status: str,
        history_entry: str,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        ts = now if now is not None else time.time()
        async with self._write_tx() as conn:
            async with conn.execute(
                "SELECT * FROM leads WHERE id = ?",
                (lead_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None

            try:
                history = json.loads(row["history_json"] or "[]")
            except json.JSONDecodeError:
                history = []
            history.append(history_entry)
            history_payload = json.dumps(history, ensure_ascii=False)

            await conn.execute(
                """
                UPDATE leads
                SET status = ?, history_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, history_payload, ts, lead_id),
            )
            async with conn.execute(
                "SELECT * FROM leads WHERE id = ?",
                (lead_id,),
            ) as cur:
                updated_row = await cur.fetchone()
            return self._row_to_lead(updated_row)

    async def append_lead_history(
        self,
        lead_id: int,
        history_entry: str,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        ts = now if now is not None else time.time()
        async with self._write_tx() as conn:
            async with conn.execute(
                "SELECT * FROM leads WHERE id = ?",
                (lead_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None

            try:
                history = json.loads(row["history_json"] or "[]")
            except json.JSONDecodeError:
                history = []
            history.append(history_entry)
            history_payload = json.dumps(history, ensure_ascii=False)

            await conn.execute(
                """
                UPDATE leads
                SET history_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (history_payload, ts, lead_id),
            )
            async with conn.execute(
                "SELECT * FROM leads WHERE id = ?",
                (lead_id,),
            ) as cur:
                updated_row = await cur.fetchone()
            return self._row_to_lead(updated_row)

    async def log_message(
        self,
        lead_id: int,
        sender_role: str,
        text: str | None,
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.time()
        async with self._write_tx() as conn:
            await conn.execute(
                """
                INSERT INTO messages_log (lead_id, sender_role, text, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (lead_id, sender_role, text, ts),
            )

    # ------------------------------------------------------------------
    # Anti-spam: blocklist, lead rate limits, bridge message limits
    # ------------------------------------------------------------------

    async def block_user(self, user_id: int, reason: str = "spam") -> None:
        async with self._write_tx() as conn:
            await conn.execute(
                """
                INSERT INTO blocked_users (user_id, reason, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET reason = excluded.reason
                """,
                (user_id, reason, time.time()),
            )

    async def unblock_user(self, user_id: int) -> None:
        async with self._write_tx() as conn:
            await conn.execute("DELETE FROM blocked_users WHERE user_id = ?", (user_id,))

    async def is_user_blocked(self, user_id: int) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM blocked_users WHERE user_id = ?", (user_id,)
        ) as cur:
            return (await cur.fetchone()) is not None

    async def check_lead_rate_limit(
        self,
        user_id: int,
        cooldown_sec: float,
        max_per_day: int,
        now: float | None = None,
    ) -> tuple[bool, str | None, int | None]:
        """Return (allowed, reason, latest_lead_id) for creating a new lead."""
        ts = now if now is not None else time.time()
        async with self.conn.execute(
            "SELECT id, created_at FROM leads WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ) as cur:
            latest = await cur.fetchone()
        if latest is None:
            return True, None, None

        latest_id = int(latest["id"])
        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM leads WHERE user_id = ? AND created_at >= ?",
            (user_id, ts - 86400.0),
        ) as cur:
            day_count = int((await cur.fetchone())["cnt"])
        if day_count >= max_per_day:
            return False, "daily_limit", latest_id

        if cooldown_sec > 0 and ts - float(latest["created_at"]) < cooldown_sec:
            return False, "cooldown", latest_id

        return True, None, latest_id

    async def reset_user_lead_cooldown(self, user_id: int) -> None:
        async with self._write_tx() as conn:
            await conn.execute(
                "UPDATE leads SET created_at = created_at - 86401 WHERE user_id = ?",
                (user_id,),
            )

    async def count_recent_client_messages(
        self,
        lead_id: int,
        window_sec: float = 3600.0,
        now: float | None = None,
    ) -> int:
        ts = now if now is not None else time.time()
        async with self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM messages_log
            WHERE lead_id = ? AND sender_role = 'client' AND created_at >= ?
            """,
            (lead_id, ts - window_sec),
        ) as cur:
            return int((await cur.fetchone())["cnt"])

    # ------------------------------------------------------------------
    # Analytics
    # ------------------------------------------------------------------

    async def get_stats(self) -> dict[str, Any]:
        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM survey_sessions"
        ) as cur:
            total_starts = int((await cur.fetchone())["cnt"])

        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM survey_sessions WHERE completed = 1"
        ) as cur:
            completed_sessions = int((await cur.fetchone())["cnt"])

        async with self.conn.execute("SELECT COUNT(*) AS cnt FROM leads") as cur:
            total_leads = int((await cur.fetchone())["cnt"])

        by_status: dict[str, int] = {}
        async with self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM leads GROUP BY status"
        ) as cur:
            for row in await cur.fetchall():
                by_status[str(row["status"])] = int(row["cnt"])

        starts_by_source: dict[str, int] = {}
        async with self.conn.execute(
            "SELECT source, COUNT(*) AS cnt FROM survey_sessions GROUP BY source"
        ) as cur:
            for row in await cur.fetchall():
                starts_by_source[str(row["source"])] = int(row["cnt"])

        leads_by_source: dict[str, int] = {}
        async with self.conn.execute(
            "SELECT source, COUNT(*) AS cnt FROM leads GROUP BY source"
        ) as cur:
            for row in await cur.fetchall():
                leads_by_source[str(row["source"])] = int(row["cnt"])

        all_sources = set(starts_by_source) | set(leads_by_source)
        top_sources = sorted(
            (
                {
                    "source": src,
                    "starts": starts_by_source.get(src, 0),
                    "leads": leads_by_source.get(src, 0),
                }
                for src in all_sources
            ),
            key=lambda item: (item["leads"], item["starts"], item["source"]),
            reverse=True,
        )[:5]

        conversion_pct = (
            round((total_leads / total_starts) * 100, 1) if total_starts > 0 else 0.0
        )

        return {
            "total_starts": total_starts,
            "completed_sessions": completed_sessions,
            "total_leads": total_leads,
            "conversion_pct": conversion_pct,
            "by_status": by_status,
            "top_sources": top_sources,
        }
