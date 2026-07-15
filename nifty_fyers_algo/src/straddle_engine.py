from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from .broker import ExecutionBroker
from .config import DATA_DIR, IST, ensure_dirs, now_ist
from .fyers_client import FyersClient
from .indicators import add_indicators, remove_incomplete_last_candle
from .models import CycleResult, OrderResult, Signal
from .option_selector import option_chain_dataframe
from .safety import is_kill_switch_active
from .storage import append_trade_event_raw, get_open_position, new_paper_order_id, read_json, write_json
from .telegram_notifier import send_telegram_message, scanner_message

STRADDLE_STATE_PATH = DATA_DIR / "straddle_state.json"


@dataclass
class StraddlePosition:
    ce_symbol: str
    pe_symbol: str
    qty: int
    ce_entry: float
    pe_entry: float
    total_entry: float
    opened_at: str
    mode: str = "PAPER"
    ce_order_id: str = ""
    pe_order_id: str = ""
    status: str = "OPEN"
    ce_ltp: float = 0.0
    pe_ltp: float = 0.0
    highest_pnl: float = 0.0
    realized_pnl: float = 0.0
    target_profit: float = 1300.0
    max_loss: float = 1000.0
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StraddlePosition":
        return cls(**data)

    @property
    def symbol(self) -> str:
        return f"{self.ce_symbol} + {self.pe_symbol}"


def get_open_straddle_position() -> Optional[StraddlePosition]:
    state = read_json(STRADDLE_STATE_PATH, default={})
    data = state.get("straddle")
    if not data:
        return None
    try:
        pos = StraddlePosition.from_dict(data)
        if pos.status == "OPEN":
            return pos
    except Exception:
        return None
    return None


def save_open_straddle_position(position: StraddlePosition) -> None:
    write_json(STRADDLE_STATE_PATH, {"straddle": position.to_dict(), "updated_at": now_ist().isoformat()})


def clear_open_straddle_position() -> None:
    write_json(STRADDLE_STATE_PATH, {"updated_at": now_ist().isoformat()})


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


class StraddleEngine:
    """Long ATM straddle option-buying strategy.

    This targets volatility expansion. It cannot guarantee ₹1300 profit; the system
    uses ₹1300 as a default profit target and exits when achieved.
    """

    def __init__(self, config: Dict[str, Any], fyers: Optional[FyersClient] = None, mode: Optional[str] = None):
        self.config = config
        self.straddle_cfg = config.get("straddle", {})
        self.mode = (mode or config.get("mode", "PAPER")).upper()
        self.fyers = fyers or FyersClient()
        self.broker = ExecutionBroker(self.fyers, self.mode, config)

    def enabled(self) -> bool:
        return bool(self.straddle_cfg.get("enabled", False))

    def _ltp(self, symbol: str, fallback: float = 0.0) -> float:
        try:
            ltp = self.fyers.quote_ltp(symbol)
            return float(ltp) if ltp is not None else float(fallback)
        except Exception:
            return float(fallback)

    def _broker_leg_qtys(self, pos: StraddlePosition) -> Optional[tuple[int, int]]:
        """Return live broker net quantities for CE/PE legs, if reconciliation is available.

        None means reconciliation could not be performed and local state should not be altered.
        """
        if self.mode != "LIVE" or not bool(self.config.get("execution", {}).get("reconcile_positions", True)):
            return None
        try:
            response = self.fyers.positions()
            if response.get("s") == "error":
                return None
            rows = response.get("netPositions") or response.get("positions") or []
            ce_qty = 0
            pe_qty = 0
            for row in rows or []:
                text = " ".join(str(row.get(k, "")) for k in ["symbol", "id", "fyToken"]).upper()
                qty = int(float(row.get("netQty") or row.get("qty") or row.get("net_qty") or 0))
                if pos.ce_symbol.upper() in text:
                    ce_qty += qty
                if pos.pe_symbol.upper() in text:
                    pe_qty += qty
            return ce_qty, pe_qty
        except Exception:
            return None

    def _reconcile_manual_exit(self, pos: StraddlePosition, ce_ltp: float, pe_ltp: float, pnl: float) -> Optional[CycleResult]:
        leg_qtys = self._broker_leg_qtys(pos)
        if leg_qtys is None:
            return None
        ce_qty, pe_qty = leg_qtys
        if ce_qty == 0 and pe_qty == 0:
            reason = "manual broker exit detected; local straddle state reconciled"
            clear_open_straddle_position()
            append_trade_event_raw(
                event="STRADDLE_EXIT",
                mode=pos.mode,
                symbol=pos.symbol,
                direction="LONG_STRADDLE",
                qty=pos.qty,
                price=round(ce_ltp + pe_ltp, 2),
                pnl=pnl,
                order_id="BROKER_MANUAL_EXIT",
                message=reason,
                strategy_name="Long ATM Straddle",
                exit_reason=reason,
            )
            return CycleResult(status="EXITED", message=reason)
        if ce_qty == 0 or pe_qty == 0:
            return CycleResult(
                status="ERROR",
                message=f"broker/local straddle mismatch: CE qty={ce_qty}, PE qty={pe_qty}. Manual intervention required.",
            )
        return None

    def _select_atm_pair(self, spot: float) -> Optional[Dict[str, Any]]:
        chain = self.fyers.option_chain(
            self.config.get("index_symbol", "NSE:NIFTY50-INDEX"),
            int(self.config.get("option_selection", {}).get("strike_count", 10)),
            "",
        )
        df = option_chain_dataframe(chain)
        if df.empty:
            return None
        df = df[pd.to_numeric(df["ltp"], errors="coerce").fillna(0) >= float(self.straddle_cfg.get("min_leg_ltp", 10))]
        if df.empty:
            return None
        strikes = sorted(df["strike"].dropna().unique(), key=lambda x: abs(float(x) - float(spot)))
        for strike in strikes:
            ce = df[(df["strike"] == strike) & (df["option_type"] == "CE")]
            pe = df[(df["strike"] == strike) & (df["option_type"] == "PE")]
            if not ce.empty and not pe.empty:
                ce_row = ce.sort_values("volume", ascending=False).iloc[0]
                pe_row = pe.sort_values("volume", ascending=False).iloc[0]
                return {
                    "strike": float(strike),
                    "ce_symbol": str(ce_row["symbol"]),
                    "pe_symbol": str(pe_row["symbol"]),
                    "ce_ltp": float(ce_row["ltp"]),
                    "pe_ltp": float(pe_row["ltp"]),
                }
        return None

    def _entry_signal(self) -> Signal:
        if not self.enabled():
            return Signal(direction="NONE", strategy_name="Long Straddle", reason=["straddle disabled"])
        if get_open_position() is not None:
            return Signal(direction="NONE", strategy_name="Long Straddle", reason=["directional position already open"])
        if get_open_straddle_position() is not None:
            return Signal(direction="NONE", strategy_name="Long Straddle", reason=["straddle already open"])

        start = str(self.straddle_cfg.get("start_time", "09:35"))
        end = str(self.straddle_cfg.get("last_entry_time", "13:30"))
        if not _in_window(start, end):
            return Signal(direction="NONE", strategy_name="Long Straddle", reason=[f"outside straddle entry window {start}-{end}"])

        end_date = now_ist().date()
        start_date = end_date - timedelta(days=3)
        df = self.fyers.history_df(self.config.get("index_symbol", "NSE:NIFTY50-INDEX"), self.config.get("resolution", "5"), start_date, end_date)
        if self.config.get("use_last_completed_candle", True):
            df = remove_incomplete_last_candle(df, self.config.get("resolution", "5"))
        ind = add_indicators(df, int(self.config.get("strategy", {}).get("rsi_period", 14)), int(self.config.get("strategy", {}).get("swing_lookback", 5)))
        if len(ind) < 25:
            return Signal(direction="NONE", strategy_name="Long Straddle", reason=["not enough candles for straddle"])

        last = ind.iloc[-1]
        spot = float(last["close"])
        vwap = float(last["vwap"])
        recent = ind.tail(int(self.straddle_cfg.get("compression_lookback", 6)))
        compression_range = float(recent["high"].max() - recent["low"].min())
        max_range = float(self.straddle_cfg.get("max_compression_range_points", 70))
        vwap_buffer = float(self.straddle_cfg.get("vwap_balance_buffer_points", 25))
        score = 0.0
        reasons = [f"spot={spot:.2f}", f"vwap={vwap:.2f}", f"recent range={compression_range:.1f}"]

        if compression_range <= max_range:
            score += 3.0; reasons.append("volatility compression present")
        if abs(spot - vwap) <= vwap_buffer:
            score += 2.0; reasons.append("spot balanced near VWAP; expansion likely")
        # Option buyers should avoid dead premium. We still need both legs liquid.
        pair = self._select_atm_pair(spot)
        if pair:
            total = pair["ce_ltp"] + pair["pe_ltp"]
            min_total = float(self.straddle_cfg.get("min_total_premium", 40))
            max_total = float(self.straddle_cfg.get("max_total_premium", 450))
            reasons.append(f"ATM strike={pair['strike']:.0f}; total premium={total:.2f}")
            if min_total <= total <= max_total:
                score += 3.0; reasons.append("ATM total premium tradable")
        else:
            reasons.append("ATM pair unavailable")

        min_score = float(self.straddle_cfg.get("min_score", 6.0))
        if score >= min_score:
            return Signal(direction="CE", strength=min(score / 10.0, 1.0), score=score, strategy_name="Long ATM Straddle", reason=[f"score={score:.1f}/10"] + reasons, spot=spot, timestamp=str(last["datetime"]))
        return Signal(direction="NONE", strength=score / 10.0, score=score, strategy_name="Long ATM Straddle", reason=[f"score={score:.1f}/10 < {min_score}"] + reasons, spot=spot, timestamp=str(last["datetime"]))

    def enter(self, live_confirmation: str = "") -> CycleResult:
        if is_kill_switch_active():
            return CycleResult(status="BLOCKED", message="emergency kill switch active; straddle entry blocked")
        if self.mode == "LIVE" and self.config.get("execution", {}).get("live_requires_text_confirmation", True):
            unlock = (live_confirmation or os.getenv("LIVE_ORDER_UNLOCK", "")).strip().upper()
            if unlock != "LIVE":
                return CycleResult(status="BLOCKED", message="LIVE straddle blocked. Type LIVE in dashboard unlock field or set LIVE_ORDER_UNLOCK=LIVE in .env.")
        signal = self._entry_signal()
        if not signal.is_trade:
            return CycleResult(status="NO_SIGNAL", message="no straddle entry", signal=signal)

        spot = float(signal.spot or 0)
        pair = self._select_atm_pair(spot)
        if not pair:
            return CycleResult(status="DATA_ERROR", message="unable to select ATM straddle pair", signal=signal)

        ce_ltp = self._ltp(pair["ce_symbol"], pair["ce_ltp"])
        pe_ltp = self._ltp(pair["pe_symbol"], pair["pe_ltp"])
        qty = int(self.straddle_cfg.get("lots", self.config.get("risk", {}).get("lots", 1))) * int(self.config.get("risk", {}).get("lot_size", 75))
        max_cost = float(self.straddle_cfg.get("max_total_cost", 35000))
        total_cost = (ce_ltp + pe_ltp) * qty
        if total_cost > max_cost:
            return CycleResult(status="BLOCKED", message=f"straddle cost {total_cost:.0f} exceeds max_total_cost {max_cost:.0f}", signal=signal)

        ce_order = self.broker.buy_market(pair["ce_symbol"], qty, reference_price=ce_ltp)
        if not ce_order.ok:
            return CycleResult(status="ERROR", message=f"CE leg order failed: {ce_order.message}", signal=signal, order=ce_order)
        pe_order = self.broker.buy_market(pair["pe_symbol"], qty, reference_price=pe_ltp)
        if not pe_order.ok:
            return CycleResult(status="ERROR", message=f"PE leg order failed after CE entry. Manual intervention needed: {pe_order.message}", signal=signal, order=pe_order)
        ce_fill = float(ce_order.raw.get("fill_price", ce_ltp)) if ce_order.raw else float(ce_ltp)
        pe_fill = float(pe_order.raw.get("fill_price", pe_ltp)) if pe_order.raw else float(pe_ltp)

        pos = StraddlePosition(
            ce_symbol=pair["ce_symbol"],
            pe_symbol=pair["pe_symbol"],
            qty=qty,
            ce_entry=round(ce_fill, 2),
            pe_entry=round(pe_fill, 2),
            total_entry=round(ce_fill + pe_fill, 2),
            opened_at=now_ist().isoformat(),
            mode=self.mode,
            ce_order_id=ce_order.order_id,
            pe_order_id=pe_order.order_id,
            ce_ltp=round(ce_ltp, 2),
            pe_ltp=round(pe_ltp, 2),
            target_profit=float(self.straddle_cfg.get("target_profit", 1300)),
            max_loss=float(self.straddle_cfg.get("max_loss", 1000)),
            notes="; ".join(signal.reason),
        )
        save_open_straddle_position(pos)
        append_trade_event_raw(
            event="STRADDLE_ENTRY",
            mode=self.mode,
            symbol=pos.symbol,
            direction="LONG_STRADDLE",
            qty=qty,
            price=pos.total_entry,
            pnl=0,
            order_id=f"{ce_order.order_id}|{pe_order.order_id}",
            message=pos.notes,
            strategy_name="Long ATM Straddle",
            signal_score=float(signal.score or 0.0),
        )
        return CycleResult(status="ENTERED", message=f"Long straddle entered: {pos.symbol}; total={pos.total_entry:.2f}; target ₹{pos.target_profit:.0f}", signal=signal)

    def manage(self) -> CycleResult:
        pos = get_open_straddle_position()
        if not pos:
            return CycleResult(status="NO_POSITION", message="no open straddle")

        ce_ltp = self._ltp(pos.ce_symbol, pos.ce_ltp or pos.ce_entry)
        pe_ltp = self._ltp(pos.pe_symbol, pos.pe_ltp or pos.pe_entry)
        pos.ce_ltp = ce_ltp
        pos.pe_ltp = pe_ltp
        brokerage = float(self.config.get("risk", {}).get("brokerage_per_order", 20)) * 4
        pnl = ((ce_ltp - pos.ce_entry) + (pe_ltp - pos.pe_entry)) * pos.qty - brokerage

        manual_exit_result = self._reconcile_manual_exit(pos, ce_ltp, pe_ltp, pnl)
        if manual_exit_result is not None:
            return manual_exit_result

        pos.highest_pnl = max(float(pos.highest_pnl), float(pnl))
        save_open_straddle_position(pos)

        msg = f"CE {ce_ltp:.2f}, PE {pe_ltp:.2f}, P&L ₹{pnl:.0f}, target ₹{pos.target_profit:.0f}, max loss ₹{pos.max_loss:.0f}"
        exit_reason = ""
        if pnl >= float(pos.target_profit):
            exit_reason = f"target profit achieved; {msg}"
        elif pnl <= -abs(float(pos.max_loss)):
            exit_reason = f"straddle max loss hit; {msg}"
        elif not _in_window("09:15", str(self.straddle_cfg.get("exit_time", "14:45"))):
            exit_reason = f"straddle time exit; {msg}"

        # Optional trailing profit lock.
        trail_trigger = float(self.straddle_cfg.get("trail_after_profit", 900))
        trail_giveback = float(self.straddle_cfg.get("trail_giveback", 500))
        if not exit_reason and pos.highest_pnl >= trail_trigger and pnl <= pos.highest_pnl - trail_giveback:
            exit_reason = f"straddle profit trail hit; high ₹{pos.highest_pnl:.0f}, current ₹{pnl:.0f}"

        if exit_reason:
            ce_exit = self.broker.sell_market(pos.ce_symbol, pos.qty, reference_price=ce_ltp)
            pe_exit = self.broker.sell_market(pos.pe_symbol, pos.qty, reference_price=pe_ltp)
            order_id = f"{ce_exit.order_id}|{pe_exit.order_id}"
            pos.status = "CLOSED"
            pos.realized_pnl = float(pnl)
            save_open_straddle_position(pos)
            clear_open_straddle_position()
            append_trade_event_raw(
                event="STRADDLE_EXIT",
                mode=pos.mode,
                symbol=pos.symbol,
                direction="LONG_STRADDLE",
                qty=pos.qty,
                price=round(ce_ltp + pe_ltp, 2),
                pnl=pnl,
                order_id=order_id,
                message=exit_reason,
                strategy_name="Long ATM Straddle",
                signal_score=0.0,
                exit_reason=exit_reason.split(';')[0],
            )
            return CycleResult(status="EXITED", message=exit_reason)

        return CycleResult(status="HOLD", message=msg)

    def squareoff(self, reason: str = "manual straddle square-off") -> CycleResult:
        pos = get_open_straddle_position()
        if not pos:
            return CycleResult(status="NO_POSITION", message="no open straddle")
        ce_ltp = self._ltp(pos.ce_symbol, pos.ce_ltp or pos.ce_entry)
        pe_ltp = self._ltp(pos.pe_symbol, pos.pe_ltp or pos.pe_entry)
        brokerage = float(self.config.get("risk", {}).get("brokerage_per_order", 20)) * 4
        pnl = ((ce_ltp - pos.ce_entry) + (pe_ltp - pos.pe_entry)) * pos.qty - brokerage
        ce_exit = self.broker.sell_market(pos.ce_symbol, pos.qty, reference_price=ce_ltp)
        pe_exit = self.broker.sell_market(pos.pe_symbol, pos.qty, reference_price=pe_ltp)
        order_id = f"{ce_exit.order_id}|{pe_exit.order_id}"
        pos.status = "CLOSED"
        pos.realized_pnl = float(pnl)
        clear_open_straddle_position()
        append_trade_event_raw(
            event="STRADDLE_EXIT",
            mode=pos.mode,
            symbol=pos.symbol,
            direction="LONG_STRADDLE",
            qty=pos.qty,
            price=round(ce_ltp + pe_ltp, 2),
            pnl=pnl,
            order_id=order_id,
            message=reason,
            strategy_name="Long ATM Straddle",
            exit_reason=reason,
        )
        return CycleResult(status="EXITED", message=reason)

    def run_cycle(self, live_confirmation: str = "") -> CycleResult:
        if is_kill_switch_active():
            if get_open_straddle_position():
                return self.squareoff("emergency kill switch straddle square-off")
            return CycleResult(status="BLOCKED", message="emergency kill switch active")
        if get_open_straddle_position():
            return self.manage()
        return self.enter(live_confirmation=live_confirmation)
