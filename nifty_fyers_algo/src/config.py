from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Any, Dict
from zoneinfo import ZoneInfo

import yaml
try:
    from dotenv import load_dotenv
except Exception:  # python-dotenv is installed via requirements; fallback keeps core modules importable.
    def load_dotenv(*args, **kwargs):
        return False
import os


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = PROJECT_ROOT / "logs"
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
ENV_PATH = PROJECT_ROOT / ".env"
TOKEN_PATH = DATA_DIR / "token.json"
STATE_PATH = DATA_DIR / "state.json"
STRATEGY_STATE_PATH = DATA_DIR / "strategy_state.json"
TRADES_PATH = DATA_DIR / "trades.csv"

IST = ZoneInfo("Asia/Kolkata")


DEFAULT_CONFIG: Dict[str, Any] = {
    "mode": "PAPER",
    "index_symbol": "NSE:NIFTY50-INDEX",
    "resolution": "5",
    "use_last_completed_candle": True,
    "timezone": "Asia/Kolkata",
    "strategy": {
        "name": "NIFTY VWAP RSI Swing Momentum Option Buyer",
        "start_time": "09:30",
        "first_range_start": "09:15",
        "first_range_end": "09:30",
        "no_new_entry_after": "14:30",
        "squareoff_time": "15:10",
        "rsi_period": 14,
        "rsi_buy_ce": 55,
        "rsi_buy_pe": 45,
        "swing_lookback": 5,
        "require_option_confirmation": True,
        "avoid_inside_opening_range": True,
        "avoid_vwap_chop": True,
        "vwap_chop_buffer_points": 8,
        "enable_institutional_trap": True,
        "enable_liquidity_sweep_momentum": True,
        "enable_orb": True,
        "orb_once_per_day": True,
        "enable_pdh_pdl": True,
        "enable_pullback": True,
        "enable_vwap_momentum": True,
        "enable_zone_reaction": True,
        "enable_supply_demand_reversal": True,
        "enable_hl_lh_continuation": True,
        "multi_strategy_min_score": 8.0,
        "breakout_min_body_pct": 0.45,
        "orb_start_time": "09:30",
        "orb_end_time": "10:45",
        "orb_breakout_buffer_points": 3,
        "orb_min_range_points": 20,
        "orb_max_range_points": 180,
        "pdh_pdl_breakout_buffer_points": 5,
        "pdh_pdl_require_opening_range_break": True,
        "pdh_pdl_max_breakout_distance_points": 35,
        "zone_lookback_candles": 12,
        "zone_buffer_points": 12,
        "zone_min_rejection_wicks": 2,
        "zone_wick_to_body_ratio": 1.2,
        "zone_micro_break_buffer_points": 2,
        "zone_min_score": 8.0,
        "zone_continuation_min_score": 7.5,
        "zone_max_distance_to_major_points": 25,
        "zone_min_confluence": 1,
        "pullback_vwap_buffer_points": 12,
        "pullback_min_score": 7.5,
        "trap_min_score": 8.0,
        "trap_sweep_buffer_points": 5,
        "trap_reclaim_buffer_points": 2,
        "trap_min_wick_to_body": 1.0,
        "trap_ce_rsi_min": 45,
        "trap_pe_rsi_max": 55,
        "lsm_min_score": 8.0, 
        "lsm_aggressive_score": 8.5,
        "lsm_sweep_buffer_points": 7,
        "lsm_acceptance_buffer_points": 3,
        "lsm_max_level_distance_points": 25,
        "lsm_min_body_pct": 0.55,
        "lsm_close_location_pct": 0.70,
        "lsm_range_expansion_multiplier": 1.2,
        "lsm_rsi_ce_min": 58,
        "lsm_rsi_pe_max": 42,
        "lsm_morning_start": "09:35",
        "lsm_morning_end": "11:15",
        "lsm_afternoon_start": "13:30",
        "lsm_afternoon_end": "14:30",
        "strategy_cooldown_minutes": 20,
    },
    "option_selection": {
        "strike_step": 50,
        "strike_count": 10,
        "moneyness": "ATM",
        "expiry_day_prefer_premium": True,
        "expiry_day_target_premium": 100.0,
        "expiry_day_premium_tolerance": 60.0,
        "min_ltp": 15,
        "min_volume": 1,
        "max_spread_points": 3.0,
        "max_spread_pct": 3.0,
        "require_bidask": False,
    },
    "risk": {
        "lots": 1,
        "lot_size": 65,
        "max_trades_per_day": 3,
        "max_daily_loss": 3000,
        "max_entry_premium": 300,
        "stop_loss_pct": 0.20,
        "sl_mode": "POINTS",
        "stop_loss_points": 10.0,
        "target_r_multiple": 3.0,
        "target_mode": "POINTS",
        "target_points": 30.0,
        "move_sl_to_cost_after_points": 15.0,
        "lock_profit_after_points": 22.0,
        "lock_profit_points": 10.0,
        "trail_after_points": 30.0,
        "trail_method": "OPTION_CANDLE_LOW",
        "trail_after_r": 1.5,
        "move_sl_to_cost_after_r": 1.0,
        "lock_profit_after_r": 1.3,
        "lock_profit_r": 0.5,
        "slippage_points": 1.0,
        "brokerage_per_order": 20,
    },
    "execution": {
        "product_type": "INTRADAY",
        "order_type": "LIMIT",
        "limit_buffer_points": 0.25,
        "exit_limit_buffer_points": 2.0,
        "exit_confirm_timeout_seconds": 8,
        "paper_fill_mode": "LIMIT_BUFFER",
        "live_requires_text_confirmation": False,
        "order_tag": "NIFTYALGOV1",
        "reconcile_positions": True,
        "token_health_check": True,
    },
    "execution_trigger": {
        "enabled": True,
        "timeframe": "1",
        "signal_valid_minutes": 4, 
        "option_breakout_lookback": 3,
        "max_chase_points": 8.0,
        "require_underlying_hold": True,
        "underlying_hold_buffer_points": 3.0,
        "require_option_close_breakout": True,
        "block_if_ltp_below_breakout": True,
    },
    "live_feed": {
        "use_websocket": True,
        "fallback_to_rest": True,
        "install_note": "pip install fyers-apiv3 --no-deps websocket-client",
    },
    "dashboard": {
        "ticker_refresh_seconds": 1,
        "dashboard_refresh_seconds": 0,
        "symbols": {
            "NIFTY": "NSE:NIFTY50-INDEX",
            "BANKNIFTY": "NSE:NIFTYBANK-INDEX",
            "SENSEX": "BSE:SENSEX-INDEX",
            "INDIA VIX": "NSE:INDIAVIX-INDEX",
        },
    },
    "quality_gate": {
        "enabled": True,
        "active_range_lookback_candles": 12,
        "min_room_to_next_level_points": 12.0,
        "active_range_break_buffer_points": 2.0,
        "block_lsm_inside_active_range": True,
        "max_static_level_distance_points": 35.0,
        "include_round_numbers": True,
    },
    "regime_filter": {
        "enabled": True,
        "whipsaw_enabled": True,
        "whipsaw_lookback_minutes": 60,
        "whipsaw_max_losses": 2,
        "whipsaw_cooldown_minutes": 45,
        "first_hour_lock_enabled": True,
        "first_hour_cutoff": "10:30",
        "first_hour_lock_until": "11:15",
        "first_hour_max_losses": 2,
        "trend_score_min": 4,
        "vwap_slope_min": 3.0,
        "trend_up_rsi_min": 55,
        "trend_down_rsi_max": 45,
        "countertrend_min_score": 9.0,
        "range_min_score": 8.5,
        "range_exception_score": 9.2,
    },
    "auto_scanner": {
        "enabled": True,
        "scan_interval_seconds": 60,
        "position_manage_interval_seconds": 3,
        "start_time": "09:30",
        "stop_new_entries_time": "14:30",
        "manage_until_time": "15:10",
        "auto_trade_instrument": "NIFTY",
    },
    "premium_expansion": {
        "enabled": True,
        "independent": True,
        "lots": 1,
        "start_time": "09:35",
        "last_entry_time": "14:15",
        "range_lookback_candles": 12,
        "breakout_buffer_points": 5.0,
        "min_room_to_next_level_points": 25.0,
        "min_body_pct": 0.55,
        "close_location_pct": 0.70,
        "range_expansion_multiplier": 1.2,
        "ce_rsi_min": 58,
        "pe_rsi_max": 42,
        "min_score": 8.0,
        "execution_timeframe": "1",
        "premium_lookback": 6,
        "premium_compression_max_points": 18.0,
        "premium_expansion_multiplier": 1.4,
        "max_chase_points": 8.0,
        "stop_loss_points": 10.0,
        "target_points": 30.0,
        "move_sl_to_cost_after_points": 15.0,
        "lock_profit_after_points": 22.0,
        "lock_profit_points": 10.0,
        "trail_after_points": 30.0,
    },
    "straddle": {
        "enabled": False,
        "lots": 1,
        "start_time": "09:35",
        "last_entry_time": "13:30",
        "exit_time": "14:45",
        "target_profit": 1300,
        "max_loss": 1000,
        "trail_after_profit": 900,
        "trail_giveback": 500,
        "min_score": 6.0,
        "compression_lookback": 6,
        "max_compression_range_points": 70,
        "vwap_balance_buffer_points": 25,
        "min_leg_ltp": 10,
        "min_total_premium": 40,
        "max_total_premium": 450,
        "max_total_cost": 35000,
        "priority": "AFTER_DIRECTIONAL",
    },
    "reports": {
        "daily_report_time": "15:25",
        "send_telegram": True,
    },
}


def deep_update(base: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively update a nested dict."""
    result = deepcopy(base)
    for key, value in (updates or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_update(result[key], value)
        else:
            result[key] = value
    return result


def load_config(path: Path | str = CONFIG_PATH) -> Dict[str, Any]:
    path = Path(path)
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            user_cfg = yaml.safe_load(f) or {}
    else:
        user_cfg = {}
    return deep_update(DEFAULT_CONFIG, user_cfg)


def save_config(config: Dict[str, Any], path: Path | str = CONFIG_PATH) -> None:
    path = Path(path)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, sort_keys=False)


def load_env() -> Dict[str, str | None]:
    """Load FYERS credentials from .env or environment variables."""
    load_dotenv(ENV_PATH)
    return {
        "FYERS_CLIENT_ID": os.getenv("FYERS_CLIENT_ID"),
        "FYERS_SECRET_KEY": os.getenv("FYERS_SECRET_KEY"),
        "FYERS_REDIRECT_URI": os.getenv("FYERS_REDIRECT_URI"),
        "TELEGRAM_ENABLED": os.getenv("TELEGRAM_ENABLED"),
        "TELEGRAM_BOT_TOKEN": os.getenv("TELEGRAM_BOT_TOKEN"),
        "TELEGRAM_CHAT_ID": os.getenv("TELEGRAM_CHAT_ID"),
        "KILL_SWITCH": os.getenv("KILL_SWITCH"),
    }


def parse_hhmm(value: str) -> time:
    hh, mm = value.split(":")
    return time(int(hh), int(mm), tzinfo=IST)


def now_ist() -> datetime:
    return datetime.now(tz=IST)


def today_ist() -> datetime.date:
    return now_ist().date()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
