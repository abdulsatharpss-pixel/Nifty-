from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from .broker import ExecutionBroker
from .config import DATA_DIR, now_ist
from .fyers_client import FyersClient
from .indicators import add_indicators, normalize_candles, remove_incomplete_last_candle
from .models import CycleResult, Signal
from .option_selector import OptionContract, select_option_contract
from .safety import is_kill_switch_active
from .storage import append_trade_event_raw, read_json, write_json

PET_STATE_PATH = DATA_DIR / "premium_expansion_state.json"


@dataclass
class PremiumExpansionPosition:
    symbol: str
    direction: str
    qty: int
    entry_price: float
    stop_loss: float
    target: float
    opened_at: str
    mode: str = "PAPER"
    order_id: str = ""
    status: str = "OPEN"
    last_ltp: float = 0.0
    highest_ltp: float = 0.0
    realized_pnl: float = 0.0
    strategy_name: str = "Premium Expansion Trap"
    signal_score: float = 0.0
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PremiumExpansionPosition":
        return cls(**data)


def get_open_pet_position() -> Optional[PremiumExpansionPosition]:
    state = read_json(PET_STATE_PATH, default={})
    data = state.get("position")
    if not data:
        return None
    try:
        pos = PremiumExpansionPosition.from_dict(data)
        if pos.status == "OPEN":
            return pos
    except Exception:
        return None
    return None


def save_open_pet_position(position: PremiumExpansionPosition) -> None:
    write_json(PET_STATE_PATH, {"position": position.to_dict(), "updated_at": now_ist().isoformat()})


def clear_open_pet_position() -> None:
    write_json(PET_STATE_PATH, {"updated_at": now_ist().isoformat()})


class PremiumExpansionEngine:
    """Premium Expansion Trap Strategy.

    This engine is intentionally independent from the normal directional engine.
    It may open/manage a PET position even when another directional position exists.
    """

    def __init__(self, config: Dict[str, Any], fyers: Optional[FyersClient] = None, mode: Optional[str] = None):
        self.config = config
        self.cfg = config.get("premium_expansion", {})
        self.mode = (mode or config.get("mode", "PAPER")).upper()
        self.fyers = fyers or FyersClient()
        self.broker = ExecutionBroker(self.fyers, self.mode, config)

    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", False))

    def _history_df(self, symbol: str, days: int = 3, resolution: str = "5") -> pd.DataFrame:
        end = now_ist().date()
        start = end - timedelta(days=days)
        df = self.fyers.history_df(symbol=symbol, resolution=str(resolution), range_from=start, range_to=end)
        if self.config.get("use_last_completed_candle", True):
            df = remove_incomplete_last_candle(df, resolution)
        return normalize_candles(df)

    def _ltp(self, symbol: str, fallback: float = 0.0) -> float:
        try:
            ltp = self.fyers.quote_ltp(symbol)
            return float(ltp) if ltp is not None else float(fallback)
        except Exception:
            return float(fallback)

    @staticmethod
    def _candle_stats(row: pd.Series) -> Dict[str, float]:
        o = float(row["open"])
        h = float(row["high"])
        l = float(row["low"])
        c = float(row["close"])
        rng = max(h - l, 0.01)
        body = max(abs(c - o), 0.01)
        return {
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "range": rng,
            "body": body,
            "body_pct": body / rng,
            "close_location": (c - l) / rng,
            "bullish": 1.0 if c > o else 0.0,
            "bearish": 1.0 if c < o else 0.0,
        }

    def _time_ok(self) -> bool:
        start = str(self.cfg.get("start_time", "09:35"))
        end = str(self.cfg.get("last_entry_time", "14:15"))
        n = now_ist()
        cur = n.hour * 60 + n.minute
        sh, sm = [int(x) for x in start.split(":")]
        eh, em = [int(x) for x in end.split(":")]
        return sh * 60 + sm <= cur <= eh * 60 + em

    def _nearest_room_ok(self, df: pd.DataFrame, direction: str, close: float) -> Tuple[bool, str]:
        lookback = int(self.cfg.get("range_lookback_candles", 12))
        active = df.iloc[-lookback - 1:-1] if len(df) > lookback + 1 else df.iloc[:-1]
        if active.empty:
            return True, "room check unavailable"
        min_room = float(self.cfg.get("min_room_to_next_level_points", 25))
        active_high = float(active["high"].max())
        active_low = float(active["low"].min())
        today = pd.Timestamp(df["datetime"].iloc[-1]).date()
        today_df = df[df["datetime"].dt.date == today]
        prior_today = today_df.iloc[:-1] if len(today_df) > 1 else today_df
        levels: List[Tuple[str, float]] = []
        if direction == "CE":
            for name, val in [("active range high", active_high)]:
                if val > close:
                    levels.append((name, val))
            if not prior_today.empty and float(prior_today["high"].max()) > close:
                levels.append(("day high", float(prior_today["high"].max())))
            # round resistance
            import math
            levels.append(("round 50", math.ceil(close / 50) * 50))
            levels.append(("round 100", math.ceil(close / 100) * 100))
            levels = [(n, v) for n, v in levels if v > close]
            if levels:
                n, v = sorted(levels, key=lambda x: x[1] - close)[0]
                room = v - close
                if room < min_room:
                    return False, f"insufficient CE room to {n} {v:.2f}: {room:.1f} < {min_room:.1f}"
        else:
            for name, val in [("active range low", active_low)]:
                if val < close:
                    levels.append((name, val))
            if not prior_today.empty and float(prior_today["low"].min()) < close:
                levels.append(("day low", float(prior_today["low"].min())))
            import math
            levels.append(("round 50", math.floor(close / 50) * 50))
            levels.append(("round 100", math.floor(close / 100) * 100))
            levels = [(n, v) for n, v in levels if v < close]
            if levels:
                n, v = sorted(levels, key=lambda x: close - x[1])[0]
                room = close - v
                if room < min_room:
                    return False, f"insufficient PE room to {n} {v:.2f}: {room:.1f} < {min_room:.1f}"
        return True, "room OK"

    def _premium_expansion_ok(self, contract: OptionContract) -> Tuple[bool, str, Dict[str, Any]]:
        tf = str(self.cfg.get("execution_timeframe", "1"))
        lookback = int(self.cfg.get("premium_lookback", 6))
        compression_max = float(self.cfg.get("premium_compression_max_points", 10.0))
        expansion_mult = float(self.cfg.get("premium_expansion_multiplier", 1.4))
        max_chase = float(self.cfg.get("max_chase_points", 5.0))
        opt = self._history_df(contract.symbol, days=1, resolution=tf)
        if len(opt) < lookback + 2:
            return False, "not enough option candles for premium expansion", {}
        current = opt.iloc[-1]
        prev = opt.iloc[-lookback - 1:-1]
        prev_high = float(prev["high"].max())
        compression_range = float(prev["high"].max() - prev["low"].min())
        current_range = float(current["high"] - current["low"])
        avg_range = float((prev["high"] - prev["low"]).mean())
        close = float(current["close"])
        live = self._ltp(contract.symbol, fallback=contract.ltp or close)
        diag = {
            "option_symbol": contract.symbol,
            "prev_high": round(prev_high, 2),
            "compression_range": round(compression_range, 2),
            "current_range": round(current_range, 2),
            "avg_range": round(avg_range, 2),
            "option_close": round(close, 2),
            "live_ltp": round(live, 2),
        }
        if compression_range > compression_max:
            return False, f"premium not compressed: range {compression_range:.2f} > {compression_max:.2f}", diag
        if close <= prev_high:
            return False, f"option premium not breaking out: close {close:.2f} <= prev high {prev_high:.2f}", diag
        if current_range < max(avg_range * expansion_mult, 0.05):
            return False, f"premium range not expanding: {current_range:.2f} < avg {avg_range:.2f}x{expansion_mult:.1f}", diag
        if live < prev_high:
            return False, f"live option LTP {live:.2f} below breakout {prev_high:.2f}", diag
        if live > prev_high + max_chase:
            return False, f"premium chase blocked: live {live:.2f} > breakout {prev_high:.2f}+{max_chase:.2f}", diag
        return True, "premium expansion confirmed", diag

    def _scan_signal(self) -> Tuple[Signal, Optional[OptionContract], Dict[str, Any]]:
        if not self.enabled():
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", reason=["premium expansion disabled"]), None, {}
        if not self._time_ok():
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", reason=["outside PET entry window"]), None, {}

        df = self._history_df(self.config.get("index_symbol", "NSE:NIFTY50-INDEX"), days=5, resolution=str(self.config.get("resolution", "5")))
        if df.empty or len(df) < 25:
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", reason=["not enough underlying data"]), None, {}
        ind = add_indicators(df, int(self.config.get("strategy", {}).get("rsi_period", 14)), int(self.config.get("strategy", {}).get("swing_lookback", 5)))
        last = ind.iloc[-1]
        c = self._candle_stats(last)
        close = float(last["close"])
        vwap = float(last["vwap"])
        rsi = float(last["rsi"])
        lookback = int(self.cfg.get("range_lookback_candles", 12))
        active = ind.iloc[-lookback - 1:-1]
        active_high = float(active["high"].max())
        active_low = float(active["low"].min())
        buffer = float(self.cfg.get("breakout_buffer_points", 5))
        min_body = float(self.cfg.get("min_body_pct", 0.55))
        close_loc_req = float(self.cfg.get("close_location_pct", 0.70))
        range_mult = float(self.cfg.get("range_expansion_multiplier", 1.2))
        prev_ranges = (active["high"] - active["low"]).tail(10)
        avg_range = float(prev_ranges.mean()) if len(prev_ranges) else c["range"]
        range_expanded = c["range"] >= max(avg_range * range_mult, 0.01)

        candidates: List[Tuple[str, float, List[str]]] = []
        if close > active_high + buffer and close > vwap and rsi >= float(self.cfg.get("ce_rsi_min", 58)):
            score = 0.0
            reasons = [f"active range high {active_high:.2f} broken by close {close:.2f}"]
            score += 2.0
            if close > vwap: score += 1.0; reasons.append("above VWAP")
            if c["body_pct"] >= min_body and c["bullish"]: score += 1.5; reasons.append(f"strong bullish body {c['body_pct']:.0%}")
            if c["close_location"] >= close_loc_req: score += 1.0; reasons.append(f"bullish close location {c['close_location']:.0%}")
            if range_expanded: score += 1.0; reasons.append(f"range expansion {c['range']:.1f} > avg {avg_range:.1f}x{range_mult:.1f}")
            if rsi >= float(self.cfg.get("ce_rsi_min", 58)): score += 1.0; reasons.append(f"RSI {rsi:.1f}")
            room_ok, room_msg = self._nearest_room_ok(ind, "CE", close)
            if room_ok: score += 1.0; reasons.append(room_msg)
            else: reasons.append(room_msg)
            candidates.append(("CE", score, reasons))

        if close < active_low - buffer and close < vwap and rsi <= float(self.cfg.get("pe_rsi_max", 42)):
            score = 0.0
            reasons = [f"active range low {active_low:.2f} broken by close {close:.2f}"]
            score += 2.0
            if close < vwap: score += 1.0; reasons.append("below VWAP")
            if c["body_pct"] >= min_body and c["bearish"]: score += 1.5; reasons.append(f"strong bearish body {c['body_pct']:.0%}")
            if c["close_location"] <= (1 - close_loc_req): score += 1.0; reasons.append(f"bearish close location {c['close_location']:.0%}")
            if range_expanded: score += 1.0; reasons.append(f"range expansion {c['range']:.1f} > avg {avg_range:.1f}x{range_mult:.1f}")
            if rsi <= float(self.cfg.get("pe_rsi_max", 42)): score += 1.0; reasons.append(f"RSI {rsi:.1f}")
            room_ok, room_msg = self._nearest_room_ok(ind, "PE", close)
            if room_ok: score += 1.0; reasons.append(room_msg)
            else: reasons.append(room_msg)
            candidates.append(("PE", score, reasons))

        if not candidates:
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", reason=[f"no active range expansion; close={close:.2f}, range={active_low:.2f}-{active_high:.2f}"]), None, {}

        direction, score, reasons = sorted(candidates, key=lambda x: x[1], reverse=True)[0]
        min_score = float(self.cfg.get("min_score", 8.0))
        if score < min_score:
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", score=score, reason=[f"score {score:.1f} < {min_score}"] + reasons, spot=close, timestamp=str(last["datetime"])), None, {}

        chain = self.fyers.option_chain(self.config.get("index_symbol", "NSE:NIFTY50-INDEX"), int(self.config.get("option_selection", {}).get("strike_count", 10)), "")
        opt_cfg = self.config.get("option_selection", {})
        contract = select_option_contract(chain, direction, close, str(opt_cfg.get("moneyness", "ATM")), float(opt_cfg.get("min_ltp", 0)), float(opt_cfg.get("min_volume", 0)), bool(opt_cfg.get("expiry_day_prefer_premium", False)), float(opt_cfg.get("expiry_day_target_premium", 100.0)), float(opt_cfg.get("expiry_day_premium_tolerance", 60.0)))
        if not contract:
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", score=score, reason=["no option contract"] + reasons, spot=close, timestamp=str(last["datetime"])), None, {}
        premium_ok, premium_msg, premium_diag = self._premium_expansion_ok(contract)
        if not premium_ok:
            return Signal(direction="NONE", strategy_name="Premium Expansion Trap", score=score, reason=[premium_msg] + reasons, spot=close, timestamp=str(last["datetime"])), contract, {"premium": premium_diag}

        score += 2.0
        signal = Signal(direction=direction, strength=min(score / 10, 1), score=score, strategy_name="Premium Expansion Trap", reason=[f"STRATEGY=Premium Expansion Trap", f"score={score:.1f}/10", premium_msg] + reasons, spot=close, timestamp=str(last["datetime"]))
        return signal, contract, {"premium": premium_diag, "active_range_high": active_high, "active_range_low": active_low}

    def enter(self, live_confirmation: str = "") -> CycleResult:
        if is_kill_switch_active():
            return CycleResult(status="BLOCKED", message="kill switch active; PET entry blocked")
        if get_open_pet_position() is not None:
            return CycleResult(status="SKIPPED", message="PET position already open")
        signal, contract, diagnostics = self._scan_signal()
        if not signal.is_trade or not contract:
            return CycleResult(status="NO_SIGNAL", message="no PET entry", signal=signal, diagnostics=diagnostics)
        entry = self._ltp(contract.symbol, fallback=contract.ltp)
        risk = self.config.get("risk", {})
        qty = int(self.cfg.get("lots", risk.get("lots", 1))) * int(risk.get("lot_size", 65))
        stop_loss = round(max(entry - float(self.cfg.get("stop_loss_points", risk.get("stop_loss_points", 10))), 0.05), 2)
        target = round(entry + float(self.cfg.get("target_points", risk.get("target_points", 30))), 2)
        order = self.broker.buy_market(contract.symbol, qty, reference_price=entry)
        if not order.ok:
            return CycleResult(status="ERROR", message=f"PET entry order failed: {order.message}", signal=signal, order=order)
        actual_entry = float(order.raw.get("fill_price", entry)) if order.raw else float(entry)
        stop_loss = round(max(actual_entry - float(self.cfg.get("stop_loss_points", risk.get("stop_loss_points", 10))), 0.05), 2)
        target = round(actual_entry + float(self.cfg.get("target_points", risk.get("target_points", 30))), 2)
        pos = PremiumExpansionPosition(contract.symbol, signal.direction, qty, round(actual_entry, 2), stop_loss, target, now_ist().isoformat(), self.mode, order.order_id, last_ltp=round(actual_entry, 2), highest_ltp=round(actual_entry, 2), signal_score=float(signal.score or 0), notes="; ".join(signal.reason))
        save_open_pet_position(pos)
        append_trade_event_raw("PET_ENTRY", self.mode, pos.symbol, pos.direction, pos.qty, pos.entry_price, 0.0, pos.order_id, pos.notes, strategy_name=pos.strategy_name, signal_score=pos.signal_score)
        return CycleResult(status="ENTERED", message=f"PET entered {pos.direction} {pos.symbol} @ {pos.entry_price:.2f}; SL={pos.stop_loss:.2f}; TGT={pos.target:.2f}", signal=signal, diagnostics=diagnostics)

    def manage(self) -> CycleResult:
        pos = get_open_pet_position()
        if not pos:
            return CycleResult(status="NO_POSITION", message="no PET position")
        ltp = self._ltp(pos.symbol, fallback=pos.last_ltp or pos.entry_price)
        pos.last_ltp = ltp
        pos.highest_ltp = max(float(pos.highest_ltp or pos.entry_price), ltp)
        risk = self.config.get("risk", {})
        gain = ltp - float(pos.entry_price)
        move_cost = float(self.cfg.get("move_sl_to_cost_after_points", risk.get("move_sl_to_cost_after_points", 15)))
        lock_after = float(self.cfg.get("lock_profit_after_points", risk.get("lock_profit_after_points", 22)))
        lock_pts = float(self.cfg.get("lock_profit_points", risk.get("lock_profit_points", 10)))
        trail_after = float(self.cfg.get("trail_after_points", risk.get("trail_after_points", 30)))
        messages = [f"ltp={ltp:.2f}", f"entry={pos.entry_price:.2f}", f"sl={pos.stop_loss:.2f}", f"target={pos.target:.2f}"]
        if gain >= move_cost and pos.stop_loss < pos.entry_price:
            pos.stop_loss = round(pos.entry_price, 2)
            messages.append("PET stage1 SL to cost")
        if gain >= lock_after and pos.stop_loss < pos.entry_price + lock_pts:
            pos.stop_loss = round(pos.entry_price + lock_pts, 2)
            messages.append(f"PET stage2 lock +{lock_pts:.1f}")
        if gain >= trail_after:
            try:
                opt = self._history_df(pos.symbol, days=1, resolution=str(self.config.get("resolution", "5")))
                if len(opt) >= 2:
                    low = float(opt["low"].iloc[-2])
                    if low > pos.stop_loss:
                        pos.stop_loss = round(low, 2)
                        messages.append(f"PET trail previous candle low {low:.2f}")
            except Exception as exc:
                messages.append(f"trail unavailable {exc}")
        if ltp <= pos.stop_loss:
            return self.exit(pos, ltp, "PET SL/trailing SL hit; " + "; ".join(messages))
        if ltp >= pos.target:
            return self.exit(pos, ltp, "PET target hit; " + "; ".join(messages))
        save_open_pet_position(pos)
        return CycleResult(status="HOLD", message="; ".join(messages), position=None)

    def exit(self, pos: PremiumExpansionPosition, exit_price: float, reason: str) -> CycleResult:
        order = self.broker.sell_market(pos.symbol, pos.qty, reference_price=exit_price)
        actual_exit = float(order.raw.get("fill_price", exit_price)) if order.raw else float(exit_price)
        pnl = (actual_exit - float(pos.entry_price)) * int(pos.qty) - float(self.config.get("risk", {}).get("brokerage_per_order", 20)) * 2
        if order.ok:
            pos.status = "CLOSED"
            pos.last_ltp = actual_exit
            pos.realized_pnl = pnl
            clear_open_pet_position()
            append_trade_event_raw("PET_EXIT", pos.mode, pos.symbol, pos.direction, pos.qty, actual_exit, pnl, order.order_id, reason, strategy_name=pos.strategy_name, signal_score=pos.signal_score, exit_reason=reason.split(';')[0], entry_price=pos.entry_price, stop_loss=pos.stop_loss, target=pos.target)
            return CycleResult(status="EXITED", message=reason, order=order)
        save_open_pet_position(pos)
        return CycleResult(status="ERROR", message=f"PET exit order failed: {order.message}", order=order)

    def run_cycle(self, live_confirmation: str = "") -> CycleResult:
        if get_open_pet_position() is not None:
            return self.manage()
        return self.enter(live_confirmation=live_confirmation)
