from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from .config import now_ist
from .indicators import add_indicators, normalize_candles
from .models import Signal
from .storage import load_trades


@dataclass
class RegimeState:
    enabled: bool = True
    regime: str = "UNKNOWN"
    allowed: bool = True
    reason: str = ""
    details: List[str] = field(default_factory=list)
    up_score: int = 0
    down_score: int = 0
    whipsaw_lock: bool = False
    lock_until: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _hhmm_to_minutes(value: str) -> int:
    try:
        hh, mm = str(value).split(":")[:2]
        return int(hh) * 60 + int(mm)
    except Exception:
        return 0


def _now_minutes() -> int:
    n = now_ist()
    return n.hour * 60 + n.minute


def _is_loss_exit(row: pd.Series) -> bool:
    try:
        return str(row.get("event", "")).upper() in {"EXIT", "STRADDLE_EXIT"} and float(row.get("pnl", 0) or 0) < 0
    except Exception:
        return False


def whipsaw_state(config: Dict[str, Any]) -> Tuple[bool, str, List[str]]:
    cfg = config.get("regime_filter", {})
    if not bool(cfg.get("whipsaw_enabled", True)):
        return False, "", ["whipsaw filter disabled"]

    df = load_trades()
    if df.empty:
        return False, "", ["no trade history for whipsaw check"]

    now = now_ist()
    today = now.date()
    exits = df[(df["timestamp"].dt.date == today) & (df["event"].isin(["EXIT", "STRADDLE_EXIT"]))].copy()
    if exits.empty:
        return False, "", ["no exits today"]
    exits["pnl"] = pd.to_numeric(exits["pnl"], errors="coerce").fillna(0.0)
    losses = exits[exits["pnl"] < 0].sort_values("timestamp")

    details: List[str] = []

    # Rule 1: N losses in lookback window -> cooldown from last loss.
    lookback = int(cfg.get("whipsaw_lookback_minutes", 60))
    max_losses = int(cfg.get("whipsaw_max_losses", 2))
    cooldown = int(cfg.get("whipsaw_cooldown_minutes", 45))
    recent_cutoff = now - timedelta(minutes=lookback)
    recent_losses = losses[losses["timestamp"] >= recent_cutoff]
    details.append(f"recent losses {len(recent_losses)}/{max_losses} in {lookback}m")
    if len(recent_losses) >= max_losses:
        last_loss_time = pd.Timestamp(recent_losses["timestamp"].iloc[-1]).to_pydatetime()
        until = last_loss_time + timedelta(minutes=cooldown)
        if now < until:
            return True, until.strftime("%H:%M"), [f"whipsaw lock: {len(recent_losses)} losses in {lookback}m; locked until {until.strftime('%H:%M')}"]

    # Rule 2: first-hour loss lock.
    if bool(cfg.get("first_hour_lock_enabled", True)):
        cutoff = str(cfg.get("first_hour_cutoff", "10:30"))
        lock_until = str(cfg.get("first_hour_lock_until", "11:15"))
        max_first_hour_losses = int(cfg.get("first_hour_max_losses", 2))
        cutoff_minutes = _hhmm_to_minutes(cutoff)
        lock_until_minutes = _hhmm_to_minutes(lock_until)
        first_hour_losses = losses[
            losses["timestamp"].apply(lambda x: int(pd.Timestamp(x).hour) * 60 + int(pd.Timestamp(x).minute) <= cutoff_minutes)
        ]
        details.append(f"first-hour losses {len(first_hour_losses)}/{max_first_hour_losses}")
        if len(first_hour_losses) >= max_first_hour_losses and _now_minutes() < lock_until_minutes:
            return True, lock_until, [f"first-hour whipsaw lock: {len(first_hour_losses)} losses before {cutoff}; locked until {lock_until}"]

    return False, "", details


def classify_regime(underlying_candles: pd.DataFrame, config: Dict[str, Any]) -> RegimeState:
    cfg = config.get("regime_filter", {})
    enabled = bool(cfg.get("enabled", True))
    if not enabled:
        return RegimeState(enabled=False, regime="DISABLED", allowed=True, reason="regime filter disabled")

    lock, until, lock_details = whipsaw_state(config)
    if lock:
        return RegimeState(
            enabled=True,
            regime="WHIPSAW_LOCK",
            allowed=False,
            reason=lock_details[0] if lock_details else "whipsaw lock active",
            details=lock_details,
            whipsaw_lock=True,
            lock_until=until,
        )

    try:
        df = add_indicators(
            underlying_candles,
            rsi_period=int(config.get("strategy", {}).get("rsi_period", 14)),
            swing_lookback=int(config.get("strategy", {}).get("swing_lookback", 5)),
        )
        df = normalize_candles(df)
    except Exception as exc:
        return RegimeState(regime="UNKNOWN", allowed=True, reason=f"regime data unavailable: {exc}")

    if len(df) < 20:
        return RegimeState(regime="UNKNOWN", allowed=True, reason="not enough candles for regime")

    last = df.iloc[-1]
    close = float(last["close"])
    vwap = float(last.get("vwap", close))
    rsi = float(last.get("rsi", 50))
    lookback = min(8, len(df) - 2)
    prior = df.iloc[-lookback - 1]
    close_then = float(prior["close"])
    vwap_then = float(prior.get("vwap", vwap))
    vwap_slope = vwap - vwap_then

    recent = df.tail(8)
    first_half = recent.head(4)
    second_half = recent.tail(4)
    high_progress = float(second_half["high"].max()) - float(first_half["high"].max())
    low_progress = float(second_half["low"].min()) - float(first_half["low"].min())

    up_score = 0
    down_score = 0
    details: List[str] = [f"close={close:.2f}", f"vwap={vwap:.2f}", f"rsi={rsi:.1f}", f"vwap_slope={vwap_slope:.2f}"]

    if close > vwap:
        up_score += 1
    if close < vwap:
        down_score += 1
    if vwap_slope > float(cfg.get("vwap_slope_min", 3.0)):
        up_score += 1
    if vwap_slope < -float(cfg.get("vwap_slope_min", 3.0)):
        down_score += 1
    if rsi >= float(cfg.get("trend_up_rsi_min", 55)):
        up_score += 1
    if rsi <= float(cfg.get("trend_down_rsi_max", 45)):
        down_score += 1
    if close > close_then:
        up_score += 1
    if close < close_then:
        down_score += 1
    if high_progress > 0 and low_progress > 0:
        up_score += 1
        details.append("higher high/low pressure")
    if high_progress < 0 and low_progress < 0:
        down_score += 1
        details.append("lower high/low pressure")

    trend_min = int(cfg.get("trend_score_min", 4))
    vwap_chop_buffer = float(config.get("strategy", {}).get("vwap_chop_buffer_points", 8))
    if up_score >= trend_min and up_score > down_score:
        regime = "TREND_UP"
        reason = f"TREND_UP score {up_score}/{trend_min}"
    elif down_score >= trend_min and down_score > up_score:
        regime = "TREND_DOWN"
        reason = f"TREND_DOWN score {down_score}/{trend_min}"
    elif abs(close - vwap) <= vwap_chop_buffer or 45 <= rsi <= 55:
        regime = "RANGE"
        reason = "range/chop regime: near VWAP or RSI neutral"
    else:
        regime = "NEUTRAL"
        reason = f"neutral regime up={up_score}, down={down_score}"

    return RegimeState(enabled=True, regime=regime, allowed=True, reason=reason, details=details, up_score=up_score, down_score=down_score)


def regime_gate(underlying_candles: pd.DataFrame, signal: Signal, config: Dict[str, Any]) -> RegimeState:
    state = classify_regime(underlying_candles, config)
    cfg = config.get("regime_filter", {})
    if not bool(cfg.get("enabled", True)):
        return state

    direction = str(signal.direction or "NONE").upper()
    score = float(signal.score or 0.0)
    strategy = str(signal.strategy_name or "")
    countertrend_min = float(cfg.get("countertrend_min_score", 9.0))
    range_min = float(cfg.get("range_min_score", 8.5))

    if state.regime == "WHIPSAW_LOCK":
        state.allowed = False
        return state

    if state.regime == "TREND_UP" and direction == "PE":
        if score >= countertrend_min:
            state.allowed = True
            state.reason += f"; countertrend PE allowed by exceptional score {score:.1f}"
        else:
            state.allowed = False
            state.reason += f"; PE blocked in TREND_UP unless score >= {countertrend_min}"
        return state

    if state.regime == "TREND_DOWN" and direction == "CE":
        if score >= countertrend_min:
            state.allowed = True
            state.reason += f"; countertrend CE allowed by exceptional score {score:.1f}"
        else:
            state.allowed = False
            state.reason += f"; CE blocked in TREND_DOWN unless score >= {countertrend_min}"
        return state

    if state.regime == "RANGE":
        # In range, allow only strong trap/LSM signals; block weak raw momentum.
        is_quality_strategy = any(x in strategy for x in ["Trap", "Liquidity Sweep"])
        if is_quality_strategy and score >= range_min:
            state.allowed = True
            state.reason += f"; range trade allowed by {strategy} score {score:.1f}"
        elif score >= float(cfg.get("range_exception_score", 9.2)):
            state.allowed = True
            state.reason += f"; range exception allowed by score {score:.1f}"
        else:
            state.allowed = False
            state.reason += f"; trade blocked in RANGE unless Trap/LSM score >= {range_min}"
        return state

    return state
