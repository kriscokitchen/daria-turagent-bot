from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

ButtonStyle = Literal["primary", "success", "danger"]


@dataclass(frozen=True)
class EnvSettings:
    """Environment configuration loaded from .env and OS environment."""

    bot_token: str
    admin_chat_ids: list[int]
    db_path: Path
    content_config_path: Path
    reminder_delay_minutes: int
    outbox_poll_interval: float
    lead_cooldown_minutes: int = 15
    max_leads_per_day: int = 3
    max_bridge_msgs_per_hour: int = 5


@dataclass(frozen=True)
class AgentProfile:
    """Travel agent identity and public channel links."""

    name: str
    username: str
    channel_url: str
    channel_button_text: str
    welcome_text: str
    channels: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class DirectionOption:
    """Destination button configuration for step 1."""

    key: str
    label: str
    guide_key: str
    sub_options: tuple[str, ...]
    custom_input: bool = False
    style: ButtonStyle | None = None


@dataclass(frozen=True)
class PaxOption:
    """Travelers composition preset configuration."""

    label: str
    needs_kids_age: bool = False
    custom_input: bool = False


@dataclass(frozen=True)
class CountryGuide:
    """Post-survey value guide for a direction."""

    key: str
    title: str
    summary: str
    pdf_path: Path | None = None


@dataclass(frozen=True)
class ContentConfig:
    """Full survey and guide configuration parsed from TOML."""

    agent: AgentProfile
    directions: tuple[DirectionOption, ...]
    pax_options: tuple[PaxOption, ...]
    vacation_types: tuple[str, ...]
    guides: dict[str, CountryGuide]

    def get_direction(self, key: str) -> DirectionOption | None:
        for direction in self.directions:
            if direction.key == key:
                return direction
        return None

    def get_guide(self, guide_key: str) -> CountryGuide:
        return self.guides.get(guide_key) or self.guides["default"]


def parse_admin_chat_ids(raw: str) -> list[int]:
    """Parse comma-separated Telegram user/chat IDs into a deduplicated list."""
    ids: list[int] = []
    for chunk in raw.split(","):
        cleaned = chunk.strip()
        if not cleaned:
            continue
        chat_id = int(cleaned)
        if chat_id not in ids:
            ids.append(chat_id)
    if not ids:
        raise ValueError("ADMIN_CHAT_IDS must contain at least one valid integer chat ID")
    return ids


def load_env_settings(env_file: str | Path | None = None) -> EnvSettings:
    """Load and validate environment settings."""
    load_dotenv(dotenv_path=env_file, override=False)

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("BOT_TOKEN is required in environment or .env")

    raw_admins = os.getenv("ADMIN_CHAT_IDS", "").strip()
    admin_chat_ids = parse_admin_chat_ids(raw_admins)

    db_path = Path(os.getenv("DB_PATH", "data/bot.sqlite3").strip() or "data/bot.sqlite3")
    content_config_path = Path(
        os.getenv("CONTENT_CONFIG_PATH", "config/content.toml").strip() or "config/content.toml"
    )
    reminder_delay_minutes = max(1, int(os.getenv("REMINDER_DELAY_MINUTES", "15")))
    outbox_poll_interval = max(0.2, float(os.getenv("OUTBOX_POLL_INTERVAL", "1.0")))
    lead_cooldown_minutes = max(0, int(os.getenv("LEAD_COOLDOWN_MINUTES", "15")))
    max_leads_per_day = max(1, int(os.getenv("MAX_LEADS_PER_DAY", "3")))
    max_bridge_msgs_per_hour = max(1, int(os.getenv("MAX_BRIDGE_MSGS_PER_HOUR", "5")))

    return EnvSettings(
        bot_token=bot_token,
        admin_chat_ids=admin_chat_ids,
        db_path=db_path,
        content_config_path=content_config_path,
        reminder_delay_minutes=reminder_delay_minutes,
        outbox_poll_interval=outbox_poll_interval,
        lead_cooldown_minutes=lead_cooldown_minutes,
        max_leads_per_day=max_leads_per_day,
        max_bridge_msgs_per_hour=max_bridge_msgs_per_hour,
    )


def _clean_username(raw: str) -> str:
    return raw.strip().lstrip("@")


def _clean_style(raw: str | None) -> ButtonStyle | None:
    if raw in ("primary", "success", "danger"):
        return raw
    return None


def load_content_config(path: str | Path) -> ContentConfig:
    """Load, parse, and validate config/content.toml."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Content config not found: {config_path}")

    with config_path.open("rb") as fh:
        raw = tomllib.load(fh)

    agent_raw = raw.get("agent", {})
    username = _clean_username(str(agent_raw.get("username", "")))
    if not username:
        raise ValueError("agent.username in content.toml must not be empty")

    channel_url = str(agent_raw.get("channel_url", "")).strip()
    channel_button_text = str(
        agent_raw.get("channel_button_text", "📖 Канал турагента")
    ).strip()

    channels_list: list[tuple[str, str]] = []
    for ch in agent_raw.get("channels", []):
        ch_url = str(ch.get("url", "")).strip()
        if not ch_url:
            continue
        ch_text = str(ch.get("text") or channel_button_text).strip()
        channels_list.append((ch_text, ch_url))
    if not channels_list and channel_url:
        channels_list.append((channel_button_text, channel_url))

    agent = AgentProfile(
        name=str(agent_raw.get("name", "Дарья")).strip(),
        username=username,
        channel_url=channel_url,
        channel_button_text=channel_button_text,
        welcome_text=str(agent_raw.get("welcome_text", "")).strip(),
        channels=tuple(channels_list),
    )

    guides_raw = raw.get("guides", {})
    if "default" not in guides_raw:
        raise ValueError("guides.default section is required in content.toml")

    guides: dict[str, CountryGuide] = {}
    for gkey, gval in guides_raw.items():
        raw_pdf = str(gval.get("pdf_path", "")).strip()
        pdf_path = Path(raw_pdf) if raw_pdf else None
        guides[gkey] = CountryGuide(
            key=gkey,
            title=str(gval.get("title", "")).strip(),
            summary=str(gval.get("summary", "")).strip(),
            pdf_path=pdf_path,
        )

    directions_list: list[DirectionOption] = []
    seen_keys: set[str] = set()
    for d in raw.get("directions", []):
        key = str(d["key"]).strip()
        if not key or key in seen_keys:
            raise ValueError(f"Duplicate or empty direction key: {key!r}")
        seen_keys.add(key)

        guide_key = str(d.get("guide_key", "default")).strip()
        if guide_key not in guides:
            raise ValueError(
                f"Direction {key!r} references missing guide_key {guide_key!r}"
            )

        directions_list.append(
            DirectionOption(
                key=key,
                label=str(d["label"]).strip(),
                guide_key=guide_key,
                sub_options=tuple(str(s).strip() for s in d.get("sub_options", [])),
                custom_input=bool(d.get("custom_input", False)),
                style=_clean_style(d.get("style")),
            )
        )

    if not directions_list:
        raise ValueError("directions must contain at least one entry")

    pax_raw = raw.get("pax", {}).get("options", [])
    pax_options = tuple(
        PaxOption(
            label=str(item["label"]).strip(),
            needs_kids_age=bool(item.get("needs_kids_age", False)),
            custom_input=bool(item.get("custom_input", False)),
        )
        for item in pax_raw
    )
    if not pax_options:
        raise ValueError("pax.options must contain at least one entry")

    vacation_types = tuple(
        str(v).strip() for v in raw.get("vacation_types", {}).get("options", [])
    )
    if not vacation_types:
        raise ValueError("vacation_types.options must contain at least one entry")

    return ContentConfig(
        agent=agent,
        directions=tuple(directions_list),
        pax_options=pax_options,
        vacation_types=vacation_types,
        guides=guides,
    )
