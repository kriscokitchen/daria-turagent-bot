from __future__ import annotations

import html
import re
from pathlib import Path

from bot.keyboards.admin_kb import build_admin_lead_kb
from bot.services.lead_card import (
    build_greeting_template,
    format_lead_card,
    normalize_phone,
)


def _sample_lead(**overrides) -> dict:
    base = {
        "id": 104,
        "user_id": 777001,
        "chat_id": 777001,
        "full_name": "Анна Иванова",
        "username": "anna_travels",
        "phone": "+79991234567",
        "contact_method": "contact_button",
        "source": "threads_dec10",
        "direction": "🌴 Азия (Таиланд)",
        "guide_key": "asia",
        "departure_and_dates": "Москва, 12 декабря на 10 ночей",
        "pax": "2 взрослых + 1 ребёнок (5 лет)",
        "vacation_type": "👨‍👩‍👧 Семейный с детьми",
        "budget": "250 000 – 350 000 ₽",
        "wishes": "Первая линия, хороший детский клуб",
        "status": "new",
        "history": [],
        "admin_messages": {},
    }
    base.update(overrides)
    return base


def test_format_lead_card_escapes_html_and_expands_long_blocks() -> None:
    dangerous_wishes = '<300 тыс & "Rixos" > 5* ' + ("хочу тихий пляж " * 14)
    lead = _sample_lead(
        full_name='Анна <VIP> & "Тест"',
        source="threads_<post>&1",
        departure_and_dates="Москва <10-15> & 10 ночей",
        wishes=dangerous_wishes,
        history=["10:15: ⚡ Взята в работу <тест>", "10:20: ✉️ Ответ отправлен"],
        status="in_progress",
    )
    rendered = format_lead_card(lead)

    assert "Заявка #104" in rendered
    assert "⚡ В работе" in rendered
    assert html.escape('Анна <VIP> & "Тест"', quote=True) in rendered
    assert "threads_&lt;post&gt;&amp;1" in rendered
    assert "Москва &lt;10-15&gt; &amp; 10 ночей" in rendered
    assert "<blockquote expandable>✨ <b>Пожелания:</b>" in rendered
    assert "<blockquote expandable>📋 <b>История заявки:</b>" in rendered
    # Ensure no raw unescaped dangerous text leaks outside valid tags.
    assert "<VIP>" not in rendered
    assert "<10-15>" not in rendered


def test_build_greeting_template_never_exceeds_256_chars() -> None:
    long_lead = _sample_lead(
        full_name="АлександрКонстантинопольский ОченьДлинноеИмя",
        direction="🌴 Азия (Таиланд, Пхукет, Као Лак, Краби и Самуи с комбинированным перелётом и трансфером)" * 2,
        departure_and_dates="Санкт-Петербург или Москва, гибкие даты в конце декабря или январе на 14-21 ночь" * 2,
        pax="4 взрослых + 3 детей (2 года, 6 лет, 11 лет), два смежных номера" * 2,
        budget="от 450 000 до 650 000 рублей на весь состав с перелётом" * 2,
    )
    greeting = build_greeting_template(long_lead, "Дарья")
    assert 1 <= len(greeting) <= 256


def test_admin_keyboard_variants_and_no_tg_user_url() -> None:
    def _all_urls(kb) -> list[str]:
        return [
            btn.url
            for row in kb.inline_keyboard
            for btn in row
            if getattr(btn, "url", None)
        ]

    def _all_texts(kb) -> list[str]:
        return [btn.text for row in kb.inline_keyboard for btn in row]

    # Case 1: has @username and phone
    kb1 = build_admin_lead_kb(_sample_lead(), "Дарья")
    urls1 = _all_urls(kb1)
    assert "https://t.me/anna_travels" in urls1
    assert "https://wa.me/79991234567" in urls1
    assert all(not u.startswith("tg://user?id=") for u in urls1)
    assert "📇 Выгрузить контакт" in _all_texts(kb1)

    # Case 2: no @username, has phone
    kb2 = build_admin_lead_kb(_sample_lead(username=None), "Дарья")
    urls2 = _all_urls(kb2)
    assert "https://wa.me/79991234567" in urls2
    assert "https://t.me/+79991234567" in urls2
    assert all(not u.startswith("tg://user?id=") for u in urls2)
    assert "📇 Выгрузить контакт" in _all_texts(kb2)

    # Case 3: neither @username nor phone
    kb3 = build_admin_lead_kb(_sample_lead(username=None, phone=None), "Дарья")
    urls3 = _all_urls(kb3)
    assert urls3 == []
    texts3 = _all_texts(kb3)
    assert "✉️ Ответить через бота" in texts3
    assert "📋 Шаблон приветствия" in texts3
    assert "📇 Выгрузить контакт" not in texts3


def test_normalize_phone() -> None:
    assert normalize_phone("8 (999) 123-45-67") == "+79991234567"
    assert normalize_phone("9991234567") == "+79991234567"
    assert normalize_phone("+7 999 123 45 67") == "+79991234567"
    assert normalize_phone("8029 123-45-67") == "+375291234567"
    assert normalize_phone("+375 29 123-45-67") == "+375291234567"
    assert normalize_phone("+971 50 123 4567") == "+971501234567"
    assert normalize_phone("12345") is None
    assert normalize_phone("позвоните мне позже") is None
    assert normalize_phone("abc+79991234567") is None


def test_anonymity_and_formatting_rules_across_repo() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    check_files = [
        repo_root / "pyproject.toml",
        repo_root / "README.md",
        repo_root / "config" / "content.toml",
    ]
    for path in check_files:
        text = path.read_text(encoding="utf-8")
        assert "Владислав" not in text
        assert "Саматов" not in text
        assert "·" not in text
        assert not re.search(r"\[0\d\]", text)
