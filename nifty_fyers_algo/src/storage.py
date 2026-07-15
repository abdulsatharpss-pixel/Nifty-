from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from .config import DATA_DIR, STATE_PATH, STRATEGY_STATE_PATH, TRADES_PATH, ensure_dirs, now_ist
from .models import Position
from .telegram_notifier import send_telegram_message, trade_message

TRADES_XLSX_PATH = DATA_DIR / "trades.xlsx"


TRADE_COLUMNS = [
    "timestamp",
    "event",
    "mode",
    "symbol",
    "direction",
    "qty",
    "price",
    "pnl",
    "strategy_name",
    "signal_score",
    "exit_reason",
    "time_slot",
    "order_id",
    "message",
]


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path: Path, data: Any) -> None:
    ensure_dirs()
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_state() -> Dict[str, Any]:
    return read_json(STATE_PATH, default={})


def save_state(state: Dict[str, Any]) -> None:
    write_json(STATE_PATH, state)


def get_open_position() -> Optional[Position]:
    state = load_state()
    data = state.get("position")
    if not data:
        return None
    try:
        pos = Position.from_dict(data)
        if pos.status == "OPEN":
            return pos
    except Exception:
        return None
    return None


def save_open_position(position: Position) -> None:
    state = load_state()
    state["position"] = position.to_dict()
    state["updated_at"] = now_ist().isoformat()
    save_state(state)


def clear_open_position() -> None:
    state = load_state()
    state.pop("position", None)
    state["updated_at"] = now_ist().isoformat()
    save_state(state)


def normalize_strategy_key(strategy_key: str) -> str:
    return str(strategy_key or "").upper().replace(" ", "_").replace("/", "_").strip()


def time_slot_label(ts: Optional[str] = None) -> str:
    try:
        dt = pd.to_datetime(ts) if ts else now_ist()
        if getattr(dt, 'tzinfo', None) is None:
            dt = dt.tz_localize(now_ist().tzinfo)  # type: ignore[attr-defined]
        hour = int(dt.hour)
        minute = int(dt.minute)
        start_hour = hour
        end_hour = hour + 1
        return f"{start_hour:02d}:00-{end_hour:02d}:00"
    except Exception:
        n = now_ist()
        return f"{n.hour:02d}:00-{n.hour + 1:02d}:00"


def mark_strategy_used(strategy_key: str, note: str = "") -> None:
    """Persist that a strategy module has been used/fired today."""
    key = normalize_strategy_key(strategy_key)
    if not key:
        return
    state = read_json(STRATEGY_STATE_PATH, default={})
    today = now_ist().date().isoformat()
    state.setdefault(today, {})
    state[today][key] = {
        "used": True,
        "timestamp": now_ist().isoformat(),
        "note": note,
    }
    write_json(STRATEGY_STATE_PATH, state)


def strategy_used_today(strategy_key: str) -> bool:
    key = normalize_strategy_key(strategy_key)
    if not key:
        return False
    today = now_ist().date().isoformat()
    state = read_json(STRATEGY_STATE_PATH, default={})
    if bool(state.get(today, {}).get(key, {}).get("used", False)):
        return True

    # Fallback: infer from today's trade log if the state file was deleted/recreated.
    df = load_trades()
    if df.empty:
        return False
    today_date = now_ist().date()
    today_df = df[df["timestamp"].dt.date == today_date]
    entries = today_df[today_df["event"].isin(["ENTRY", "STRADDLE_ENTRY"])]
    if entries.empty or "message" not in entries.columns:
        return False
    needle_map = {
        "ORB": "Opening Range",
        "OPENING_RANGE_BREAKOUT": "Opening Range",
    }
    needle = needle_map.get(key, key.replace("_", " "))
    return entries["message"].fillna("").astype(str).str.contains(needle, case=False, regex=False).any()


def strategy_in_cooldown(strategy_key: str, cooldown_minutes: int) -> tuple[bool, str]:
    """Return whether the strategy was used within the cooldown window today."""
    key = normalize_strategy_key(strategy_key)
    if not key or cooldown_minutes <= 0:
        return False, ""
    today = now_ist().date().isoformat()
    state = read_json(STRATEGY_STATE_PATH, default={})
    item = state.get(today, {}).get(key)
    if not item:
        return False, ""
    try:
        ts = pd.to_datetime(item.get("timestamp"))
        if getattr(ts, 'tzinfo', None) is None:
            ts = ts.tz_localize(now_ist().tzinfo)  # type: ignore[attr-defined]
        elapsed = now_ist() - ts.to_pydatetime()
        remaining = timedelta(minutes=cooldown_minutes) - elapsed
        if remaining.total_seconds() > 0:
            return True, f"{key} cooldown active; remaining {int(remaining.total_seconds() // 60) + 1} min"
    except Exception:
        return False, ""
    return False, ""


def append_trade_event(
    event: str,
    position: Position,
    price: float,
    pnl: float = 0.0,
    order_id: str = "",
    message: str = "",
    timestamp: Optional[str] = None,
    strategy_name: str = "",
    signal_score: float = 0.0,
    exit_reason: str = "",
    nifty: float = 0.0,
    vix: float = 0.0,
) -> None:
    append_trade_event_raw(
        event=event,
        mode=position.mode,
        symbol=position.symbol,
        direction=str(position.direction),
        qty=int(position.qty),
        price=float(price),
        pnl=float(pnl),
        order_id=order_id or position.order_id,
        message=message,
        timestamp=timestamp,
        strategy_name=strategy_name or getattr(position, "strategy_name", ""),
        signal_score=signal_score or float(getattr(position, "signal_score", 0.0) or 0.0),
        exit_reason=exit_reason,
        entry_price=float(getattr(position, "entry_price", 0.0) or 0.0),
        stop_loss=float(getattr(position, "stop_loss", 0.0) or 0.0),
        target=float(getattr(position, "target", 0.0) or 0.0),
        nifty=float(nifty or 0.0),
        vix=float(vix or 0.0),
    )


def append_trade_event_raw(
    event: str,
    mode: str,
    symbol: str,
    direction: str,
    qty: int,
    price: float,
    pnl: float = 0.0,
    order_id: str = "",
    message: str = "",
    timestamp: Optional[str] = None,
    notify: bool = True,
    strategy_name: str = "",
    signal_score: float = 0.0,
    exit_reason: str = "",
    entry_price: float = 0.0,
    stop_loss: float = 0.0,
    target: float = 0.0,
    nifty: float = 0.0,
    vix: float = 0.0,
) -> None:
    ensure_dirs()
    file_exists = TRADES_PATH.exists()
    row = {
        "timestamp": timestamp or now_ist().isoformat(),
        "event": event,
        "mode": mode,
        "symbol": symbol,
        "direction": direction,
        "qty": int(qty),
        "price": round(float(price), 4),
        "pnl": round(float(pnl), 2),
        "strategy_name": strategy_name,
        "signal_score": round(float(signal_score or 0.0), 2),
        "exit_reason": exit_reason,
        "time_slot": time_slot_label(timestamp),
        "order_id": order_id,
        "message": message,
    }
    with TRADES_PATH.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=TRADE_COLUMNS)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)

    # Keep a live Excel mirror of the complete trade record for backup/reporting.
    sync_trades_excel()

    if notify and event in {"ENTRY", "EXIT", "STRADDLE_ENTRY", "STRADDLE_EXIT", "PET_ENTRY", "PET_EXIT", "ERROR", "MANUAL"}:
        send_telegram_message(
            trade_message(
                event,
                mode,
                symbol,
                direction,
                int(qty),
                float(price),
                float(pnl),
                message,
                order_id,
                strategy_name=strategy_name,
                signal_score=float(signal_score or 0.0),
                entry_price=float(entry_price or 0.0),
                stop_loss=float(stop_loss or 0.0),
                target=float(target or 0.0),
                nifty=float(nifty or 0.0),
                vix=float(vix or 0.0),
            )
        )


def sync_trades_excel() -> None:
    """Write the complete CSV trade record to data/trades.xlsx.

    This is intentionally best-effort so trade logging never fails because of an
    Excel writer issue. The CSV remains the primary record; XLSX is the live mirror.
    """
    try:
        if not TRADES_PATH.exists():
            return
        df = pd.read_csv(TRADES_PATH)
        for col in TRADE_COLUMNS:
            if col not in df.columns:
                df[col] = "" if col not in {"qty", "price", "pnl", "signal_score"} else 0
        df = df[TRADE_COLUMNS]
        with pd.ExcelWriter(TRADES_XLSX_PATH, engine="openpyxl") as writer:
            df.to_excel(writer, sheet_name="Raw Events", index=False)
            if not df.empty and "timestamp" in df.columns:
                tmp = df.copy()
                tmp["timestamp"] = pd.to_datetime(tmp["timestamp"], errors="coerce")
                today = now_ist().date()
                today_df = tmp[tmp["timestamp"].dt.date == today]
                today_df.to_excel(writer, sheet_name="Today Raw", index=False)
                try:
                    from .reports import paired_trade_rows
                    paired_all = paired_trade_rows(tmp)
                    paired_today = paired_trade_rows(today_df)
                    paired_all.to_excel(writer, sheet_name="Trade Summary", index=False)
                    paired_today.to_excel(writer, sheet_name="Today Summary", index=False)
                except Exception:
                    pass
    except Exception:
        pass


def load_trades() -> pd.DataFrame:
    if not TRADES_PATH.exists():
        return pd.DataFrame(columns=TRADE_COLUMNS)
    df = pd.read_csv(TRADES_PATH)
    if df.empty:
        return pd.DataFrame(columns=TRADE_COLUMNS)
    for col in TRADE_COLUMNS:
        if col not in df.columns:
            df[col] = "" if col not in {"qty", "price", "pnl", "signal_score"} else 0
    df = df[TRADE_COLUMNS]
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    if "time_slot" in df.columns:
        missing_slot = df["time_slot"].isna() | (df["time_slot"].astype(str) == "")
        df.loc[missing_slot, "time_slot"] = df.loc[missing_slot, "timestamp"].astype(str).apply(time_slot_label)
    return df


def trades_today_count() -> int:
    df = load_trades()
    if df.empty:
        return 0
    today = now_ist().date()
    entries = df[(df["event"].isin(["ENTRY", "STRADDLE_ENTRY", "PET_ENTRY"])) & (df["timestamp"].dt.date == today)]
    return int(len(entries))


def realized_pnl_today() -> float:
    df = load_trades()
    if df.empty:
        return 0.0
    today = now_ist().date()
    exits = df[(df["event"].isin(["EXIT", "STRADDLE_EXIT", "PET_EXIT"])) & (df["timestamp"].dt.date == today)]
    return float(pd.to_numeric(exits["pnl"], errors="coerce").fillna(0).sum())


def new_paper_order_id(prefix: str = "PAPER") -> str:
    return f"{prefix}-{now_ist().strftime('%Y%m%d-%H%M%S-%f')}"
