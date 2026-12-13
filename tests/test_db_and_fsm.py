from __future__ import annotations

from pathlib import Path

import pytest
from aiogram.fsm.storage.base import StorageKey

from bot.db.database import Database
from bot.db.fsm_storage import SQLiteFSMStorage
from bot.states import SurveyStates


async def test_wal_mode_and_fsm_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "test.sqlite3"
    db = Database(db_file)
    await db.connect()

    async with db.conn.execute("PRAGMA journal_mode;") as cur:
        row = await cur.fetchone()
        assert str(row[0]).lower() == "wal"

    storage = SQLiteFSMStorage(db)
    key = StorageKey(bot_id=123, chat_id=500, user_id=500)
    await storage.set_state(key, SurveyStates.budget)
    await storage.set_data(key, {"direction": "🌴 Азия (Таиланд)", "pax": "2 взрослых"})

    await db.close()

    # Reopen and verify FSM survives process restart
    db2 = Database(db_file)
    await db2.connect()
    storage2 = SQLiteFSMStorage(db2)
    assert await storage2.get_state(key) == "SurveyStates:budget"
    assert await storage2.get_data(key) == {
        "direction": "🌴 Азия (Таиланд)",
        "pax": "2 взрослых",
    }
    await db2.close()


async def test_lead_lifecycle_recovery_and_stats(tmp_path: Path) -> None:
    db = Database(tmp_path / "leads.sqlite3")
    await db.connect()

    try:
        # 1. Create two sessions: one stalled at t=1000, one recent at t=1950
        await db.upsert_session(
            user_id=101,
            chat_id=101,
            full_name="Ольга",
            username="olga_t",
            source="thr_post_1",
            current_step="budget",
            anchor_msg_id=10,
            reset_session=True,
            now=1000.0,
        )
        await db.upsert_session(
            user_id=102,
            chat_id=102,
            full_name="Игорь",
            username=None,
            source="thr_post_2",
            current_step="direction",
            anchor_msg_id=20,
            reset_session=True,
            now=1950.0,
        )

        abandoned = await db.get_abandoned_sessions(older_than_sec=900.0, now=2000.0)
        assert [s["user_id"] for s in abandoned] == [101]

        assert await db.mark_reminder_sent(101) is True
        # Idempotent: second mark returns False and no longer appears in abandoned
        assert await db.mark_reminder_sent(101) is False
        assert await db.get_abandoned_sessions(older_than_sec=900.0, now=2000.0) == []

        # 2. Create lead and test outbox + status transitions
        lead_id = await db.create_lead(
            user_id=102,
            chat_id=102,
            full_name="Игорь",
            username=None,
            phone="+79991112233",
            contact_method="manual_phone",
            source="thr_post_2",
            direction="🇹🇷 Турция",
            guide_key="turkey",
            departure_and_dates="Москва, май, 7 ночей",
            pax="2 взрослых",
            vacation_type="🏖 Пляжный релакс",
            budget="150 000 – 250 000 ₽",
            wishes="Первая линия",
            now=2005.0,
        )
        await db.mark_session_completed(102, now=2005.0)

        unnotified = await db.get_unnotified_leads()
        assert len(unnotified) == 1
        assert unnotified[0]["id"] == lead_id

        await db.mark_lead_notified(lead_id, {"9999": 444})
        assert await db.get_unnotified_leads() == []

        updated = await db.update_lead_status(lead_id, "in_progress", "12:00: ⚡ Взята в работу")
        assert updated is not None
        assert updated["status"] == "in_progress"
        assert updated["history"] == ["12:00: ⚡ Взята в работу"]

        updated2 = await db.append_lead_history(lead_id, "12:05: ✉️ Отправлено сообщение через бота")
        assert updated2 is not None
        assert len(updated2["history"]) == 2

        stats = await db.get_stats()
        assert stats["total_starts"] == 2
        assert stats["completed_sessions"] == 1
        assert stats["total_leads"] == 1
        assert stats["conversion_pct"] == 50.0
        assert stats["by_status"] == {"in_progress": 1}
        assert len(stats["top_sources"]) == 2
    finally:
        await db.close()
