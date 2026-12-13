from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ValidationResult:
    """Result of validating a user text input."""

    ok: bool
    cleaned: str = ""
    error: str = ""


_LINK_RE = re.compile(
    r"(https?://|www\.|t\.me/|telegram\.me/|\b[a-z0-9-]{2,}\.(ru|com|net|org|io|me|xyz|site|online|info|pro)\b)",
    re.IGNORECASE,
)
_MENTION_RE = re.compile(r"(?:^|\s)@[a-zA-Z0-9_]{3,}")
_PROFANITY_RE = re.compile(
    r"(?<![а-яёa-z])(ху[йяеёи]|пизд|еба[лтн]|бля[дт]|сук[аи](?![а-яё])|нахуй|мудак|гандон|шлюх|fuck|shit|bitch)",
    re.IGNORECASE,
)
_CHAR_REPEAT_RE = re.compile(r"([^\d\s])\1{4,}")
_CONSONANT_GARBAGE_RE = re.compile(
    r"[бвгджзйклмнпрстфхцчшщbcdfghjklmnpqrstvwxz]{6,}",
    re.IGNORECASE,
)
_KEYBOARD_MASH_TOKENS = ("фывапр", "йцукен", "ячсмит", "qwerty", "asdfgh", "zxcvbn")
_LETTER_RE = re.compile(r"[а-яёa-z]", re.IGNORECASE)
_ALNUM_RE = re.compile(r"[а-яёa-z0-9]", re.IGNORECASE)

_DATE_WORD_RE = re.compile(
    r"(январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр|"
    r"осен|зим|весн|лет[оа]|недел|ноч|дн[еяй]|выходн|праздник|отпуск|скоро|любые|гибк|"
    r"числ|середи|начал|конц)",
    re.IGNORECASE,
)
_PAX_WORD_RE = re.compile(
    r"(взросл|чел|дет|реб|пар|семь|компан|номер|один|одна|дво|тро|четвер|пятер|шестер)",
    re.IGNORECASE,
)


def _normalize_spaces(text: str) -> str:
    return " ".join(text.strip().split())


def strip_leading_emoji(text: str) -> str:
    """Remove leading non-alphanumeric symbols (like button emojis) from a label."""
    return re.sub(r"^[^\wА-Яа-яЁё]+", "", text).strip()


def check_common_spam(text: str, *, allow_mentions: bool = False) -> str | None:
    """Return an error reason if text looks like spam, links, profanity, or gibberish."""
    cleaned = _normalize_spaces(text)
    if not cleaned:
        return "Сообщение не должно быть пустым."
    if not _ALNUM_RE.search(cleaned):
        return "Напишите ответ буквами или цифрами."
    if _LINK_RE.search(cleaned):
        return "Ссылки и реклама в анкете запрещены."
    if not allow_mentions and _MENTION_RE.search(cleaned):
        return "Упоминания аккаунтов через @ в этом поле не допускаются."
    if _PROFANITY_RE.search(cleaned):
        return "Пожалуйста, используйте корректные формулировки."
    if _CHAR_REPEAT_RE.search(cleaned):
        return "Похоже на случайный повтор символов. Напишите ответ словами."
    lowered = cleaned.lower()
    if any(tok in lowered for tok in _KEYBOARD_MASH_TOKENS):
        return "Похоже на случайный набор букв. Попробуйте написать чуть понятнее."
    if _CONSONANT_GARBAGE_RE.search(cleaned):
        return "Похоже на опечатку или набор согласных. Напишите, пожалуйста, словами."
    return None


def validate_direction(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if not (2 <= len(cleaned) <= 80):
        return ValidationResult(
            False, error="Укажите страну или курорт длиной от 2 до 80 символов."
        )
    if len(_LETTER_RE.findall(cleaned)) < 2 or cleaned.isdigit():
        return ValidationResult(
            False, error="Напишите название страны или курорта словами (например: Куба)."
        )
    return ValidationResult(True, cleaned=cleaned)


def validate_city(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if not (2 <= len(cleaned) <= 50):
        return ValidationResult(
            False, error="Укажите город вылета длиной от 2 до 50 символов."
        )
    if re.search(r"\d", cleaned):
        return ValidationResult(
            False, error="В названии города не должно быть цифр (например: Новосибирск)."
        )
    if not re.fullmatch(r"[А-Яа-яЁёA-Za-z\s.,()/\-–—]+", cleaned) or len(_LETTER_RE.findall(cleaned)) < 2:
        return ValidationResult(
            False, error="Напишите название города буквами (например: Минск или Санкт-Петербург)."
        )
    return ValidationResult(True, cleaned=cleaned)


def validate_dates(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if not (3 <= len(cleaned) <= 120):
        return ValidationResult(
            False, error="Опишите даты и длительность поездки длиной от 3 до 120 символов."
        )
    if not (re.search(r"\d", cleaned) or _DATE_WORD_RE.search(cleaned)):
        return ValidationResult(
            False,
            error="Укажите примерные даты, месяц или количество ночей (например: 10–15 ноября на 10 ночей).",
        )
    return ValidationResult(True, cleaned=cleaned)


def validate_children_ages(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if len(cleaned) > 80:
        return ValidationResult(False, error="Слишком длинный текст. Укажите возраст кратко.")

    matches = list(re.finditer(r"\d+", cleaned))
    if not matches or len(matches) > 6:
        return ValidationResult(
            False, error="Укажите возраст детей цифрами (например: 5 лет или 3 и 9 лет)."
        )

    for m in matches:
        age = int(m.group())
        tail = cleaned[m.end() : m.end() + 8].lower()
        is_months = "мес" in tail
        if is_months:
            if not (0 <= age <= 23):
                return ValidationResult(
                    False, error="Возраст в месяцах должен быть от 0 до 23."
                )
        else:
            if age >= 18:
                return ValidationResult(
                    False,
                    error="Детский тариф действует до 17 лет включительно. Для 18+ нажмите «← Назад» и выберите взрослый состав.",
                )
    return ValidationResult(True, cleaned=cleaned)


def validate_pax_custom(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if not (2 <= len(cleaned) <= 120):
        return ValidationResult(
            False, error="Опишите состав компании длиной от 2 до 120 символов."
        )
    nums = [int(n) for n in re.findall(r"\d+", cleaned)]
    if any(n > 30 for n in nums):
        return ValidationResult(
            False, error="Проверьте количество туристов — число выглядит нереалистичным."
        )
    if not (any(1 <= n <= 25 for n in nums) or _PAX_WORD_RE.search(cleaned)):
        return ValidationResult(
            False,
            error="Укажите количество взрослых и детей (например: 4 взрослых + 1 ребёнок 6 лет).",
        )
    return ValidationResult(True, cleaned=cleaned)


def validate_budget_custom(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if not (2 <= len(cleaned) <= 80):
        return ValidationResult(
            False, error="Укажите ориентир по бюджету длиной от 2 до 80 символов."
        )

    # Extract numeric tokens, handling grouped thousands ("250 000", "2.500", "150,000") and decimals ("1.5").
    num_matches = list(
        re.finditer(
            r"\d{1,3}(?:[ \u00a0.,]\d{3})+(?!\d)|\d+(?:[.,]\d+)?",
            cleaned,
        )
    )
    if not num_matches:
        return ValidationResult(
            False, error="Укажите ориентир по бюджету цифрами (например: 2500 $ или 250 тыс. ₽)."
        )

    lowered = cleaned.lower()
    is_fx = any(tok in lowered for tok in ("$", "usd", "долл", "бакс", "евро", "eur", "€"))
    is_rub = any(tok in lowered for tok in ("₽", "руб", "рос", "т.р")) or bool(
        re.search(r"(?:^|\d|\s)р\.?(?:\s|$)", lowered)
    )

    parsed_values: list[float] = []
    for m in num_matches:
        raw_n = m.group()
        if re.fullmatch(r"\d{1,3}(?:[ \u00a0.,]\d{3})+", raw_n):
            norm_n = re.sub(r"[ \u00a0.,]", "", raw_n)
        else:
            norm_n = raw_n.replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            val = float(norm_n)
        except ValueError:
            continue

        tail = lowered[m.end() : m.end() + 12]
        if "млн" in tail or ("млн" in lowered and val < 100):
            val *= 1_000_000
        elif (
            re.search(r"^\s*(тыс|т\.?\s*р|к\b|k\b)", tail)
            or (("тыс" in lowered or "т.р" in lowered) and val < 5_000)
        ):
            val *= 1_000
        parsed_values.append(val)

    if not parsed_values:
        return ValidationResult(
            False, error="Не удалось прочитать сумму. Напишите, например: 2500 $ или 250 тыс. ₽."
        )

    max_val = max(parsed_values)
    if is_fx:
        if not (300 <= max_val <= 200_000):
            return ValidationResult(
                False, error="Укажите реальный бюджет в долларах или евро (от 300 до 200 000)."
            )
        return ValidationResult(True, cleaned=cleaned)

    if not is_rub and max_val < 20_000:
        return ValidationResult(
            False,
            error="Укажите, пожалуйста, валюту: доллары ($), евро (€) или российские рубли (₽). Например: 2500 $, 3000 € или 250 тыс. ₽.",
        )

    if not (20_000 <= max_val <= 50_000_000):
        return ValidationResult(
            False,
            error="Укажите реальный бюджет на тур (от 20 000 ₽ или от 300 $ / €).",
        )
    return ValidationResult(True, cleaned=cleaned)


def validate_wishes(text: str) -> ValidationResult:
    cleaned = _normalize_spaces(text)
    if spam := check_common_spam(cleaned):
        return ValidationResult(False, error=spam)
    if not (3 <= len(cleaned) <= 500):
        return ValidationResult(
            False, error="Опишите пожелания длиной от 3 до 500 символов."
        )
    if len(_LETTER_RE.findall(cleaned)) < 3:
        return ValidationResult(
            False, error="Напишите пожелания словами (например: первая линия, тёплый бассейн)."
        )
    return ValidationResult(True, cleaned=cleaned)
