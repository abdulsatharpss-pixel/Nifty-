from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

from .config import DATA_DIR, ENV_PATH, now_ist
from .storage import read_json, write_json
from .telegram_notifier import scanner_message, send_telegram_message

try:
    from dotenv import load_dotenv
except Exception:
    def load_dotenv(*args, **kwargs):
        return False

KILL_SWITCH_PATH = DATA_DIR / "kill_switch.json"


def env_kill_switch_enabled() -> bool:
    load_dotenv(ENV_PATH)
    return os.getenv("KILL_SWITCH", "false").strip().lower() in {"1", "true", "yes", "on"}


def file_kill_switch_enabled() -> bool:
    data = read_json(KILL_SWITCH_PATH, default={})
    return bool(data.get("enabled", False))


def is_kill_switch_active() -> bool:
    return env_kill_switch_enabled() or file_kill_switch_enabled()


def set_kill_switch(enabled: bool, reason: str = "") -> None:
    write_json(
        KILL_SWITCH_PATH,
        {
            "enabled": bool(enabled),
            "reason": reason,
            "updated_at": now_ist().isoformat(),
        },
    )
    status = "ACTIVATED" if enabled else "DEACTIVATED"
    send_telegram_message(scanner_message(f"KILL SWITCH {status}", reason or f"Kill switch {status.lower()}"))


def kill_switch_status() -> Dict[str, Any]:
    data = read_json(KILL_SWITCH_PATH, default={})
    return {
        "active": is_kill_switch_active(),
        "env_active": env_kill_switch_enabled(),
        "file_active": file_kill_switch_enabled(),
        "reason": data.get("reason", ""),
        "updated_at": data.get("updated_at", ""),
    }
