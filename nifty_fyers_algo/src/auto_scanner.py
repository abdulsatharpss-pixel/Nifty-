from __future__ import annotations

import copy
import threading
import time
from typing import Any, Dict, Optional

from .config import load_config, now_ist
from .engine import AlgoEngine
from .fyers_client import FyersClient
from .reports import generate_daily_report
from .premium_expansion_engine import PremiumExpansionEngine, get_open_pet_position
from .safety import is_kill_switch_active
from .storage import get_open_position
from .straddle_engine import StraddleEngine, get_open_straddle_position
from .telegram_notifier import scanner_message, send_telegram_message


def _hhmm_to_minutes(value: str) -> int:
    try:
        hh, mm = str(value).split(':')[:2]
        return int(hh) * 60 + int(mm)
    except Exception:
        return 0


def _in_window(start_hhmm: str, end_hhmm: str) -> bool:
    now = now_ist()
    current = now.hour * 60 + now.minute
    return _hhmm_to_minutes(start_hhmm) <= current <= _hhmm_to_minutes(end_hhmm)


def _after(hhmm: str) -> bool:
    now = now_ist()
    return now.hour * 60 + now.minute >= _hhmm_to_minutes(hhmm)


class AutoScanner:
    """Server-side automatic scanner/trade manager.

    Runs independently of button clicks. It opens new trades only inside the configured
    entry window and manages existing positions until square-off.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._runtime_config: Optional[Dict[str, Any]] = None
        self._live_confirmation = ""
        self._next_due_ts = 0.0
        self._last_report_date = ""
        self._last_token_alert_key = ""
        self._state: Dict[str, Any] = {
            "enabled": True,
            "running": False,
            "last_status": "BOOT",
            "last_message": "Auto scanner booting",
            "last_run": "-",
            "next_run": "-",
            "cycles": 0,
            "mode": "PAPER",
            "window": "09:30-14:30",
        }

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="nifty-auto-scanner", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def configure(self, config: Optional[Dict[str, Any]] = None, live_confirmation: str = "") -> None:
        with self._lock:
            if config is not None:
                self._runtime_config = copy.deepcopy(config)
            self._live_confirmation = live_confirmation or ""

    def state(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def _set_state(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def _config(self) -> Dict[str, Any]:
        with self._lock:
            if self._runtime_config is not None:
                return copy.deepcopy(self._runtime_config)
        return load_config()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:
                self._set_state(last_status="ERROR", last_message=f"Auto scanner error: {exc}", running=False)
                send_telegram_message(scanner_message("ERROR", f"Auto scanner error: {exc}"))
            time.sleep(1.0)

    def _maybe_daily_report(self, config: Dict[str, Any]) -> None:
        reports_cfg = config.get("reports", {})
        report_time = str(reports_cfg.get("daily_report_time", "15:25"))
        today = now_ist().date().isoformat()
        if self._last_report_date == today or not _after(report_time):
            return
        self._last_report_date = today
        try:
            path, summary = generate_daily_report(now_ist().date(), send_telegram=bool(reports_cfg.get("send_telegram", True)))
            self._set_state(last_message=f"Daily Excel report generated: {path.name}")
        except Exception as exc:
            self._set_state(last_status="ERROR", last_message=f"Daily report failed: {exc}")
            send_telegram_message(scanner_message("REPORT ERROR", str(exc)))

    def _token_ok_or_alert(self, config: Dict[str, Any]) -> bool:
        if not bool(config.get("execution", {}).get("token_health_check", True)):
            return True
        ok, msg = FyersClient().token_health()
        if ok:
            return True
        key = f"{now_ist().date().isoformat()}:{msg[:80]}"
        if self._last_token_alert_key != key:
            self._last_token_alert_key = key
            send_telegram_message(scanner_message("AUTH ERROR", f"FYERS token invalid/expired. Login required. {msg}"))
        self._set_state(last_status="AUTH_ERROR", last_message=f"FYERS token invalid/expired. Login required. {msg}", running=False)
        return False

    def _run_trade_cycle(self, config: Dict[str, Any], mode: str, live_confirmation: str):
        """Run independent PET, directional strategy, and optional straddle module."""
        straddle_cfg = config.get("straddle", {})
        straddle_enabled = bool(straddle_cfg.get("enabled", False))
        straddle_first = str(straddle_cfg.get("priority", "AFTER_DIRECTIONAL")).upper() == "FIRST"

        # 1) Premium Expansion Trap runs independently. It can enter even if a normal
        # directional position is already open. If it just entered/exited, report that.
        pet_result = PremiumExpansionEngine(config, mode=mode).run_cycle(live_confirmation=live_confirmation)
        if pet_result.status in {"ENTERED", "EXITED", "ERROR"}:
            return pet_result

        # 2) Existing straddle has priority for risk management. Use run_cycle so kill switch can square it off.
        if get_open_straddle_position() is not None:
            return StraddleEngine(config, mode=mode).run_cycle(live_confirmation=live_confirmation)

        if straddle_enabled and straddle_first and get_open_position() is None:
            s_result = StraddleEngine(config, mode=mode).run_cycle(live_confirmation=live_confirmation)
            if s_result.status not in {"NO_SIGNAL", "NO_POSITION", "SKIPPED"}:
                return s_result

        # 3) Normal directional engine still respects one-position rule.
        result = AlgoEngine(config, mode=mode).run_cycle(live_confirmation=live_confirmation)

        # 4) If directional setup is absent, allow straddle module to attempt entry.
        if straddle_enabled and get_open_position() is None and result.status in {"NO_SIGNAL", "SKIPPED", "NO_POSITION", "MARKET_CLOSED"}:
            s_result = StraddleEngine(config, mode=mode).run_cycle(live_confirmation=live_confirmation)
            if s_result.status not in {"NO_SIGNAL", "NO_POSITION"}:
                return s_result
        return result

    def _tick(self) -> None:
        config = self._config()
        auto_cfg = config.get("auto_scanner", {})
        enabled = bool(auto_cfg.get("enabled", True))
        start = str(auto_cfg.get("start_time", config.get("strategy", {}).get("start_time", "09:30")))
        stop_entries = str(auto_cfg.get("stop_new_entries_time", config.get("strategy", {}).get("no_new_entry_after", "14:30")))
        manage_until = str(auto_cfg.get("manage_until_time", config.get("strategy", {}).get("squareoff_time", "15:10")))
        scan_interval = max(15, int(auto_cfg.get("scan_interval_seconds", 60)))
        manage_interval = max(5, int(auto_cfg.get("position_manage_interval_seconds", 10)))
        interval = scan_interval
        mode = str(config.get("mode", "PAPER")).upper()

        self._set_state(enabled=enabled, mode=mode, window=f"{start}-{stop_entries}")
        self._maybe_daily_report(config)
        if not enabled:
            self._set_state(last_status="OFF", last_message="Auto scanner disabled", running=False)
            return

        if is_kill_switch_active():
            self._set_state(last_status="KILL", last_message="Emergency kill switch active; scanner will only square off open positions.", running=False)

        pos = get_open_position()
        straddle_pos = get_open_straddle_position()
        pet_pos = get_open_pet_position()
        has_position = bool(pos or straddle_pos or pet_pos)
        interval = manage_interval if has_position else scan_interval
        entry_window = _in_window(start, stop_entries)
        manage_window = _in_window(start, manage_until) or _after(manage_until)

        if not has_position and not entry_window:
            msg = f"New-entry window closed at {stop_entries}. Waiting for next session." if _after(stop_entries) else f"Waiting for scanner start at {start}."
            self._set_state(last_status="WAITING", last_message=msg, running=False)
            return

        if has_position and not manage_window:
            self._set_state(last_status="WAITING", last_message=f"Position exists; waiting for manage window {start}-{manage_until}.", running=False)
            return

        now_mono = time.monotonic()
        if now_mono < self._next_due_ts:
            remaining = max(0, int(self._next_due_ts - now_mono))
            self._set_state(next_run=f"{remaining}s", running=False)
            return

        self._next_due_ts = now_mono + interval
        if not self._token_ok_or_alert(config):
            return
        self._set_state(last_status="RUNNING", last_message="Auto scanner cycle running...", running=True, next_run=f"{interval}s")
        try:
            with self._lock:
                live_confirmation = self._live_confirmation
            result = self._run_trade_cycle(config, mode, live_confirmation)
            st = self.state()
            self._set_state(
                last_status=result.status,
                last_message=result.message,
                last_run=now_ist().strftime("%H:%M:%S"),
                cycles=int(st.get("cycles", 0)) + 1,
                running=False,
            )
        except Exception as exc:
            self._set_state(last_status="ERROR", last_message=str(exc), last_run=now_ist().strftime("%H:%M:%S"), running=False)


AUTO_SCANNER = AutoScanner()
