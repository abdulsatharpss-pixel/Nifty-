from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from .broker import ExecutionBroker
from .config import IST, now_ist
from .fyers_client import FyersClient, FyersAuthError, FyersDependencyError
from .indicators import add_indicators, normalize_candles, remove_incomplete_last_candle
from .models import CycleResult, OrderResult, Position, Signal
from .option_selector import OptionContract, is_expiry_day, option_chain_summary, select_option_contract
from .regime import regime_gate
from .safety import is_kill_switch_active
from .storage import (
    append_trade_event,
    clear_open_position,
    get_open_position,
    mark_strategy_used,
    realized_pnl_today,
    save_open_position,
    strategy_in_cooldown,
    trades_today_count,
)
from .strategy import NiftyMomentumStrategy
from .telegram_notifier import cooldown_message, send_telegram_message, signal_detected_message


class AlgoEngine:
    """One-cycle engine for dashboard button, auto-refresh, or scheduled loop."""

    def __init__(self, config: Dict[str, Any], fyers: Optional[FyersClient] = None, mode: Optional[str] = None):
        self.config = config
        self.mode = (mode or config.get("mode", "PAPER")).upper()
        self.fyers = fyers or FyersClient()
        self.strategy = NiftyMomentumStrategy(config)
        self.broker = ExecutionBroker(self.fyers, self.mode, config)

    def _history_df(self, symbol: str, days: int = 5, resolution: Optional[str] = None) -> pd.DataFrame:
        res = str(resolution or self.config.get("resolution", "5"))
        end = now_ist().date()
        start = end - timedelta(days=days)
        df = self.fyers.history_df(
            symbol=symbol,
            resolution=res,
            range_from=start,
            range_to=end,
        )
        if self.config.get("use_last_completed_candle", True):
            df = remove_incomplete_last_candle(df, res)
        return normalize_candles(df)

    def _ltp(self, symbol: str, fallback: Optional[float] = None) -> Optional[float]:
        try:
            ltp = self.fyers.quote_ltp(symbol)
            return ltp if ltp is not None else fallback
        except Exception:
            return fallback

    def _risk_block_reason(self) -> Optional[str]:
        risk = self.config.get("risk", {})
        max_trades = int(risk.get("max_trades_per_day", 3))
        max_daily_loss = float(risk.get("max_daily_loss", 3000))
        trades = trades_today_count()
        pnl = realized_pnl_today()
        if trades >= max_trades:
            return f"max trades reached: {trades}/{max_trades}"
        if pnl <= -abs(max_daily_loss):
            return f"daily loss lock active: realized P&L {pnl:.2f} <= -{max_daily_loss:.2f}"
        return None

    def _token_block_reason(self) -> Optional[str]:
        if not bool(self.config.get("execution", {}).get("token_health_check", True)):
            return None
        ok, msg = self.fyers.token_health()
        return None if ok else f"FYERS token health failed: {msg}"

    def _broker_reconciliation_block_reason(self) -> Optional[str]:
        """In LIVE mode, block new entries if broker already has open NIFTY option positions not in local state."""
        if self.mode != "LIVE" or not bool(self.config.get("execution", {}).get("reconcile_positions", True)):
            return None
        if get_open_position() is not None:
            return None
        try:
            response = self.fyers.positions()
            rows = response.get("netPositions") or response.get("positions") or []
            suspicious = []
            for row in rows:
                symbol = str(row.get("symbol") or row.get("id") or "")
                qty = int(float(row.get("netQty") or row.get("qty") or row.get("net_qty") or 0))
                if qty != 0 and "NIFTY" in symbol.upper():
                    suspicious.append(f"{symbol} qty={qty}")
            if suspicious:
                return "broker/local mismatch: open broker positions found: " + ", ".join(suspicious[:3])
        except Exception as exc:
            return f"broker reconciliation failed: {exc}"
        return None

    def _vix_from_chain(self, chain: Dict[str, Any]) -> float:
        try:
            data = chain.get("data", {}) or {}
            vix = data.get("indiavixData") or data.get("indiaVixData") or {}
            if isinstance(vix, dict):
                for key in ["ltp", "lp", "last_price", "value"]:
                    if vix.get(key) is not None:
                        return float(vix[key])
        except Exception:
            pass
        return 0.0

    def _spread_block_reason(self, contract: OptionContract) -> Optional[str]:
        opt_cfg = self.config.get("option_selection", {})
        raw = contract.raw or {}
        bid = raw.get("bid") or raw.get("bid_price") or raw.get("best_bid") or raw.get("bp")
        ask = raw.get("ask") or raw.get("ask_price") or raw.get("best_ask") or raw.get("ap")
        require_bidask = bool(opt_cfg.get("require_bidask", False))
        if bid is None or ask is None:
            return "bid/ask unavailable" if require_bidask else None
        try:
            bid_f = float(bid)
            ask_f = float(ask)
            if bid_f <= 0 or ask_f <= 0 or ask_f < bid_f:
                return "invalid bid/ask quote" if require_bidask else None
            spread = ask_f - bid_f
            mid = (ask_f + bid_f) / 2
            spread_pct = (spread / mid * 100) if mid else 999
            if spread > float(opt_cfg.get("max_spread_points", 3.0)):
                return f"spread too wide: {spread:.2f} pts"
            if spread_pct > float(opt_cfg.get("max_spread_pct", 3.0)):
                return f"spread too wide: {spread_pct:.2f}%"
        except Exception:
            return "bid/ask parse failed" if require_bidask else None
        return None

    def _broker_net_qty_for_symbol(self, symbol: str) -> Optional[int]:
        """Return broker net quantity for a symbol in LIVE mode.

        None means reconciliation was not available. 0 means broker has no open
        position for the symbol. This prevents the algo from repeatedly trying to
        exit a position that was already closed manually from FYERS/dashboard.
        """
        if self.mode != "LIVE" or not bool(self.config.get("execution", {}).get("reconcile_positions", True)):
            return None
        try:
            response = self.fyers.positions()
            if response.get("s") == "error":
                return None
            rows = response.get("netPositions") or response.get("positions") or []
            target = str(symbol or "").upper()
            target_no_exch = target.replace("NSE:", "").replace("BSE:", "")
            qty_sum = 0
            found = False
            for row in rows or []:
                text = " ".join(str(row.get(k, "")) for k in ["symbol", "id", "fyToken", "description"]).upper()
                if target in text or (target_no_exch and target_no_exch in text):
                    found = True
                    qty_sum += int(float(row.get("netQty") or row.get("qty") or row.get("net_qty") or 0))
            return qty_sum if found else 0
        except Exception:
            return None

    def _wait_until_broker_position_flat(self, symbol: str, timeout_seconds: int = 8) -> tuple[bool, str]:
        if self.mode != "LIVE" or not bool(self.config.get("execution", {}).get("reconcile_positions", True)):
            return True, "broker confirmation skipped"
        last_qty = None
        deadline = time.monotonic() + max(int(timeout_seconds), 1)
        while time.monotonic() <= deadline:
            qty = self._broker_net_qty_for_symbol(symbol)
            last_qty = qty
            if qty is None:
                return False, "unable to confirm broker position from FYERS positions"
            if int(qty) == 0:
                return True, "broker position flat"
            time.sleep(1)
        return False, f"broker position still open qty={last_qty}"

    def _reconcile_directional_manual_exit(self, pos: Position, ltp: float) -> Optional[CycleResult]:
        broker_qty = self._broker_net_qty_for_symbol(pos.symbol)
        if broker_qty is None:
            return None
        if broker_qty == 0:
            reason = "manual broker/dashboard exit detected; local position state reconciled"
            exit_price = float(ltp or pos.last_ltp or pos.entry_price)
            gross_pnl = (exit_price - float(pos.entry_price)) * int(pos.qty)
            brokerage = float(self.config.get("risk", {}).get("brokerage_per_order", 20)) * 2
            pnl = gross_pnl - brokerage
            pos.status = "CLOSED"
            pos.last_ltp = exit_price
            pos.realized_pnl = float(pnl)
            append_trade_event(
                "EXIT",
                pos,
                price=exit_price,
                pnl=pnl,
                order_id="BROKERMANUALEXIT",
                message=reason,
                strategy_name=getattr(pos, "strategy_name", ""),
                signal_score=float(getattr(pos, "signal_score", 0.0) or 0.0),
                exit_reason=reason,
            )
            clear_open_position()
            return CycleResult(status="EXITED", message=reason, position=pos)
        if broker_qty != int(pos.qty):
            old_qty = pos.qty
            pos.qty = abs(int(broker_qty))
            save_open_position(pos)
            return CycleResult(
                status="SYNCED",
                message=f"broker/local quantity mismatch adjusted: local {old_qty} → broker {broker_qty}",
                position=pos,
            )
        return None

    def _signal_expiry_check(self, signal: Signal) -> Tuple[bool, str]:
        trig = self.config.get("execution_trigger", {})
        valid_minutes = int(trig.get("signal_valid_minutes", 3))
        try:
            ts = pd.Timestamp(signal.timestamp)
            if ts.tzinfo is None:
                ts = ts.tz_localize(IST)
            else:
                ts = ts.tz_convert(IST)
            # FYERS intraday candles are timestamped at candle start. A 5-min signal
            # is actionable from candle close, then only for a short validity window.
            setup_res = int(self.config.get("resolution", "5"))
            candle_close = ts + pd.Timedelta(minutes=setup_res)
            expires_at = candle_close + pd.Timedelta(minutes=valid_minutes)
            if pd.Timestamp(now_ist()) > expires_at:
                return False, f"signal expired: setup close {candle_close.strftime('%H:%M:%S')}, valid until {expires_at.strftime('%H:%M:%S')}"
        except Exception:
            return True, "signal expiry unavailable"
        return True, "signal within validity window"

    def _one_min_execution_trigger(
        self,
        underlying_5m: pd.DataFrame,
        contract: OptionContract,
        signal: Signal,
        live_ltp: float,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Precision execution trigger: 5-min setup, 1-min entry confirmation.

        This prevents stale option confirmation and avoids chasing a premium spike.
        """
        trig = self.config.get("execution_trigger", {})
        if not bool(trig.get("enabled", True)):
            return True, "1-min execution trigger disabled", {}

        valid, valid_msg = self._signal_expiry_check(signal)
        if not valid:
            return False, valid_msg, {"validity": valid_msg}

        tf = str(trig.get("timeframe", "1"))
        lookback = max(int(trig.get("option_breakout_lookback", 3)), 1)
        max_chase = float(trig.get("max_chase_points", 5.0))
        diagnostics: Dict[str, Any] = {"timeframe": tf, "validity": valid_msg}

        try:
            opt_1m = self._history_df(contract.symbol, days=1, resolution=tf)
            if len(opt_1m) < lookback + 1:
                return False, "not enough 1-min option candles for execution trigger", diagnostics

            current_opt_candle = opt_1m.iloc[-1]
            prev_opt = opt_1m.iloc[-lookback - 1:-1]
            breakout_level = float(prev_opt["high"].max())
            opt_close = float(current_opt_candle["close"])
            live = float(live_ltp)
            diagnostics.update({
                "option_symbol": contract.symbol,
                "breakout_level": round(breakout_level, 2),
                "option_1m_close": round(opt_close, 2),
                "live_ltp": round(live, 2),
                "max_allowed_chase": round(breakout_level + max_chase, 2),
            })

            if bool(trig.get("require_option_close_breakout", True)) and opt_close < breakout_level:
                return False, f"1-min option close {opt_close:.2f} below breakout {breakout_level:.2f}", diagnostics
            if bool(trig.get("block_if_ltp_below_breakout", True)) and live < breakout_level:
                return False, f"live option LTP {live:.2f} below 1-min breakout {breakout_level:.2f}", diagnostics
            if live > breakout_level + max_chase:
                return False, f"chase blocked: live LTP {live:.2f} > breakout {breakout_level:.2f} + {max_chase:.2f}", diagnostics
        except Exception as exc:
            return False, f"1-min option execution trigger error: {exc}", diagnostics

        if bool(trig.get("require_underlying_hold", True)):
            try:
                under_1m = self._history_df(self.config.get("index_symbol", "NSE:NIFTY50-INDEX"), days=1, resolution=tf)
                under_ind = add_indicators(
                    under_1m,
                    rsi_period=int(self.config.get("strategy", {}).get("rsi_period", 14)),
                    swing_lookback=int(self.config.get("strategy", {}).get("swing_lookback", 5)),
                )
                if len(under_ind) < 2:
                    return False, "not enough 1-min underlying candles for hold check", diagnostics
                last = under_ind.iloc[-1]
                close = float(last["close"])
                vwap = float(last.get("vwap", close))
                setup_spot = float(signal.spot or (underlying_5m["close"].iloc[-1] if not underlying_5m.empty else close))
                buffer = float(trig.get("underlying_hold_buffer_points", 3.0))
                diagnostics.update({"underlying_1m_close": round(close, 2), "underlying_1m_vwap": round(vwap, 2), "setup_spot": round(setup_spot, 2)})
                if signal.direction == "CE":
                    if close < setup_spot - buffer:
                        return False, f"underlying hold failed for CE: 1m close {close:.2f} < setup {setup_spot:.2f} - {buffer:.2f}", diagnostics
                    if close < vwap:
                        return False, f"underlying hold failed for CE: 1m close {close:.2f} below VWAP {vwap:.2f}", diagnostics
                elif signal.direction == "PE":
                    if close > setup_spot + buffer:
                        return False, f"underlying hold failed for PE: 1m close {close:.2f} > setup {setup_spot:.2f} + {buffer:.2f}", diagnostics
                    if close > vwap:
                        return False, f"underlying hold failed for PE: 1m close {close:.2f} above VWAP {vwap:.2f}", diagnostics
            except Exception as exc:
                return False, f"1-min underlying hold check error: {exc}", diagnostics

        return True, "1-min execution trigger confirmed", diagnostics

    def _quality_gate_block_reason(self, underlying: pd.DataFrame, signal: Signal, spot: float) -> Optional[str]:
        """Final trade quality gate applied to all directional strategies.

        Purpose: stop good strategy names from entering at bad locations.
        Checks active range, room to next level, and stale/static levels.
        """
        qcfg = self.config.get("quality_gate", {})
        if not bool(qcfg.get("enabled", True)) or signal.direction not in {"CE", "PE"}:
            return None
        if underlying is None or underlying.empty or len(underlying) < 5:
            return None

        df = normalize_candles(underlying)
        last = df.iloc[-1]
        today = pd.Timestamp(last["datetime"]).date()
        today_df = df[df["datetime"].dt.date == today]
        prior_today = today_df.iloc[:-1] if len(today_df) > 1 else today_df
        lookback = int(qcfg.get("active_range_lookback_candles", 12))
        active = df.iloc[-lookback - 1:-1] if len(df) > lookback + 1 else df.iloc[:-1]
        if active.empty:
            active = df.tail(lookback)

        active_high = float(active["high"].max())
        active_low = float(active["low"].min())
        current_high = float(last["high"])
        current_low = float(last["low"])
        close = float(spot)
        min_room = float(qcfg.get("min_room_to_next_level_points", 20.0))
        range_buffer = float(qcfg.get("active_range_break_buffer_points", 3.0))
        max_static_dist = float(qcfg.get("max_static_level_distance_points", 35.0))

        resistance_levels: list[tuple[str, float]] = []
        support_levels: list[tuple[str, float]] = []

        def add_res(name: str, value: Any, static: bool = False) -> None:
            try:
                v = float(value)
                if v > close:
                    if not static or abs(v - close) <= max_static_dist:
                        resistance_levels.append((name, v))
            except Exception:
                pass

        def add_sup(name: str, value: Any, static: bool = False) -> None:
            try:
                v = float(value)
                if v < close:
                    if not static or abs(close - v) <= max_static_dist:
                        support_levels.append((name, v))
            except Exception:
                pass

        # Dynamic active levels.
        add_res("current candle high", current_high)
        add_res("active range high", active_high)
        add_sup("current candle low", current_low)
        add_sup("active range low", active_low)
        if not prior_today.empty:
            add_res("day high", float(prior_today["high"].max()))
            add_sup("day low", float(prior_today["low"].min()))

        # First hour levels.
        try:
            first_hour = today_df[(today_df["datetime"].dt.hour == 9) | ((today_df["datetime"].dt.hour == 10) & (today_df["datetime"].dt.minute <= 15))]
            if not first_hour.empty:
                add_res("first hour high", float(first_hour["high"].max()))
                add_sup("first hour low", float(first_hour["low"].min()))
        except Exception:
            pass

        # Previous day levels, only if nearby; stale far levels ignored.
        prev_days = df[df["datetime"].dt.date < today]
        if not prev_days.empty:
            prev_date = prev_days["datetime"].dt.date.max()
            prev_day = prev_days[prev_days["datetime"].dt.date == prev_date]
            if not prev_day.empty:
                add_res("PDH", float(prev_day["high"].max()), static=True)
                add_sup("PDL", float(prev_day["low"].min()), static=True)

        # Round numbers.
        if bool(qcfg.get("include_round_numbers", True)):
            import math
            for step in (50, 100):
                add_res(f"round {step}", math.ceil(close / step) * step)
                add_sup(f"round {step}", math.floor(close / step) * step)

        # LSM must not fire inside the active range. It must break active range.
        if bool(qcfg.get("block_lsm_inside_active_range", True)) and signal.strategy_name and "Liquidity Sweep" in signal.strategy_name:
            if signal.direction == "CE" and close <= active_high + range_buffer:
                return f"quality gate: CE LSM inside active range; close {close:.2f} <= active high {active_high:.2f}+{range_buffer:.2f}"
            if signal.direction == "PE" and close >= active_low - range_buffer:
                return f"quality gate: PE LSM inside active range; close {close:.2f} >= active low {active_low:.2f}-{range_buffer:.2f}"

        # Room to next important level.
        if signal.direction == "CE" and resistance_levels:
            nearest_name, nearest = sorted(resistance_levels, key=lambda x: x[1] - close)[0]
            room = nearest - close
            if room < min_room:
                return f"quality gate: insufficient CE room to {nearest_name} {nearest:.2f}; room {room:.1f} < {min_room:.1f}"
        if signal.direction == "PE" and support_levels:
            nearest_name, nearest = sorted(support_levels, key=lambda x: close - x[1])[0]
            room = close - nearest
            if room < min_room:
                return f"quality gate: insufficient PE room to {nearest_name} {nearest:.2f}; room {room:.1f} < {min_room:.1f}"

        return None

    def _past_time(self, hhmm: str) -> bool:
        n = now_ist()
        t = pd.Timestamp(f"{n.date()} {hhmm}", tz=IST)
        return pd.Timestamp(n) >= t

    def _two_candles_against(self, direction: str, underlying: pd.DataFrame) -> bool:
        if len(underlying) < 3:
            return False
        c0 = float(underlying["close"].iloc[-1])
        c1 = float(underlying["close"].iloc[-2])
        c2 = float(underlying["close"].iloc[-3])
        if direction == "CE":
            return c0 < c1 < c2
        return c0 > c1 > c2

    def _exit_position(self, pos: Position, exit_price: float, reason: str) -> CycleResult:
        reconciled = self._reconcile_directional_manual_exit(pos, float(exit_price))
        if reconciled is not None:
            return reconciled

        order = self.broker.sell_market(pos.symbol, pos.qty, reference_price=exit_price)
        actual_exit = float(order.raw.get("fill_price", exit_price)) if order.raw else float(exit_price)
        gross_pnl = (actual_exit - float(pos.entry_price)) * int(pos.qty)
        brokerage = float(self.config.get("risk", {}).get("brokerage_per_order", 20)) * 2
        pnl = gross_pnl - brokerage
        if order.ok:
            # In LIVE limit-order mode, FYERS order acceptance does NOT guarantee fill.
            # Confirm that broker position is actually flat before clearing local state
            # and before sending an EXIT log/Telegram message.
            timeout = int(self.config.get("execution", {}).get("exit_confirm_timeout_seconds", 8))
            confirmed, confirm_msg = self._wait_until_broker_position_flat(pos.symbol, timeout)
            if not confirmed:
                pos.last_ltp = float(actual_exit)
                save_open_position(pos)
                return CycleResult(
                    status="EXIT_PENDING",
                    message=(
                        f"Exit limit order placed but fill not confirmed: {confirm_msg}. "
                        f"Order={order.order_id}. Local position kept open; scanner will retry/manage."
                    ),
                    position=pos,
                    order=order,
                )

            pos.status = "CLOSED"
            pos.last_ltp = float(actual_exit)
            pos.realized_pnl = float(pnl)
            append_trade_event(
                "EXIT",
                pos,
                price=actual_exit,
                pnl=pnl,
                order_id=order.order_id,
                message=reason,
                strategy_name=getattr(pos, "strategy_name", ""),
                signal_score=float(getattr(pos, "signal_score", 0.0) or 0.0),
                exit_reason=reason.split(";")[0],
            )
            clear_open_position()
            return CycleResult(status="EXITED", message=reason, position=pos, order=order)

        # If broker rejects the exit because the position is already gone, reconcile
        # local state instead of repeatedly trying to exit on every scanner cycle.
        msg = (order.message + " " + str(order.raw)).lower()
        already_closed_phrases = [
            "no open position",
            "no position",
            "position not",
            "not found in positions",
            "insufficient qty",
            "insufficient quantity",
        ]
        if any(p in msg for p in already_closed_phrases):
            reconcile_reason = "broker says position already closed; local position state reconciled"
            append_trade_event(
                "EXIT",
                pos,
                price=actual_exit,
                pnl=pnl,
                order_id="BROKERNOLOCALPOSITION",
                message=reconcile_reason,
                strategy_name=getattr(pos, "strategy_name", ""),
                signal_score=float(getattr(pos, "signal_score", 0.0) or 0.0),
                exit_reason=reconcile_reason,
            )
            clear_open_position()
            return CycleResult(status="EXITED", message=reconcile_reason, position=pos, order=order)

        return CycleResult(status="ERROR", message=f"exit order failed: {order.message}", position=pos, order=order)

    def manage_open_position(self) -> CycleResult:
        pos = get_open_position()
        if not pos:
            return CycleResult(status="NO_POSITION", message="no open position")

        ltp = self._ltp(pos.symbol, fallback=pos.last_ltp or pos.entry_price)
        if ltp is None:
            return CycleResult(status="DATA_ERROR", message="unable to fetch option LTP", position=pos)

        reconciled = self._reconcile_directional_manual_exit(pos, float(ltp))
        if reconciled is not None:
            return reconciled

        pos.last_ltp = float(ltp)
        pos.highest_ltp = max(float(pos.highest_ltp or pos.entry_price), float(ltp))

        risk_cfg = self.config.get("risk", {})
        entry_price = float(pos.entry_price)
        current_ltp = float(ltp)
        premium_gain = current_ltp - entry_price

        # Reconstruct initial risk from current config. This lets existing positions use
        # the staged trailing model even after a server restart.
        if str(risk_cfg.get("sl_mode", "POINTS")).upper() == "POINTS":
            initial_risk = max(float(risk_cfg.get("stop_loss_points", 10.0)), 0.05)
            move_to_cost_trigger = float(risk_cfg.get("move_sl_to_cost_after_points", initial_risk))
            lock_after = float(risk_cfg.get("lock_profit_after_points", max(move_to_cost_trigger, 13.0)))
            lock_profit = float(risk_cfg.get("lock_profit_points", 5.0))
            trail_after = float(risk_cfg.get("trail_after_points", float(risk_cfg.get("target_points", 15.0))))
        else:
            initial_risk = max(entry_price * float(risk_cfg.get("stop_loss_pct", 0.20)), 0.05)
            move_to_cost_trigger = initial_risk * float(risk_cfg.get("move_sl_to_cost_after_r", 1.0))
            lock_after = initial_risk * float(risk_cfg.get("lock_profit_after_r", 1.3))
            lock_profit = initial_risk * float(risk_cfg.get("lock_profit_r", 0.5))
            trail_after = initial_risk * float(risk_cfg.get("trail_after_r", 1.5))

        messages = [
            f"ltp={current_ltp:.2f}",
            f"entry={entry_price:.2f}",
            f"gain={premium_gain:.2f}",
            f"sl={pos.stop_loss:.2f}",
            f"target={pos.target:.2f}",
        ]

        # Stage 1: once the option moves by around 1R / +10 points, protect capital.
        if premium_gain >= move_to_cost_trigger and float(pos.stop_loss) < entry_price:
            pos.stop_loss = round(entry_price, 2)
            messages.append(f"stage-1: +{move_to_cost_trigger:.2f} reached; SL moved to cost {pos.stop_loss:.2f}")

        # Stage 2: once momentum confirms further, lock fixed profit.
        lock_sl = round(entry_price + lock_profit, 2)
        if premium_gain >= lock_after and float(pos.stop_loss) < lock_sl:
            pos.stop_loss = lock_sl
            messages.append(f"stage-2: +{lock_after:.2f} reached; locked +{lock_profit:.2f} pts at SL {pos.stop_loss:.2f}")

        # Stage 3: after target/trail threshold, trail using previous option candle low.
        if premium_gain >= trail_after:
            if not pos.target_hit:
                pos.target_hit = True
                messages.append(f"stage-3: +{trail_after:.2f} reached; trailing activated")
            trail_method = str(risk_cfg.get("trail_method", "OPTION_CANDLE_LOW")).upper()
            if trail_method == "OPTION_CANDLE_LOW":
                try:
                    opt_df = self._history_df(pos.symbol, days=1)
                    if len(opt_df) >= 2:
                        trail_low = float(opt_df["low"].iloc[-2])
                        if trail_low > float(pos.stop_loss):
                            pos.stop_loss = round(trail_low, 2)
                            messages.append(f"stage-3 trail: SL raised to previous option candle low {trail_low:.2f}")
                except Exception as exc:
                    messages.append(f"trail data unavailable: {exc}")
            else:
                giveback_pct = float(risk_cfg.get("profit_giveback_pct", 35.0)) / 100.0
                locked = entry_price + max((float(pos.highest_ltp) - entry_price) * (1 - giveback_pct), lock_profit)
                if locked > float(pos.stop_loss):
                    pos.stop_loss = round(locked, 2)
                    messages.append(f"stage-3 giveback trail: SL raised to {pos.stop_loss:.2f}")

        # Hard SL.
        if float(ltp) <= float(pos.stop_loss):
            return self._exit_position(pos, float(ltp), "SL/trailing SL hit; " + "; ".join(messages))

        # Time square-off.
        if self._past_time(self.config.get("strategy", {}).get("squareoff_time", "15:10")):
            return self._exit_position(pos, float(ltp), "square-off time; " + "; ".join(messages))

        # Underlying reversal exit.
        try:
            underlying = self._history_df(self.config.get("index_symbol", "NSE:NIFTY50-INDEX"), days=5)
            ind = add_indicators(
                underlying,
                rsi_period=int(self.config.get("strategy", {}).get("rsi_period", 14)),
                swing_lookback=int(self.config.get("strategy", {}).get("swing_lookback", 5)),
            )
            last = ind.iloc[-1]
            if pos.direction == "CE" and float(last["close"]) < float(last["vwap"]):
                return self._exit_position(pos, float(ltp), "CE exit: NIFTY closed below VWAP")
            if pos.direction == "PE" and float(last["close"]) > float(last["vwap"]):
                return self._exit_position(pos, float(ltp), "PE exit: NIFTY closed above VWAP")
            if self._two_candles_against(pos.direction, underlying):
                return self._exit_position(pos, float(ltp), "two consecutive NIFTY candles against position")
        except Exception as exc:
            messages.append(f"underlying exit check unavailable: {exc}")

        save_open_position(pos)
        unrealized = (float(ltp) - float(pos.entry_price)) * int(pos.qty)
        return CycleResult(
            status="HOLD",
            message="; ".join(messages) + f"; unrealized gross P&L={unrealized:.2f}",
            position=pos,
        )

    def scan_and_enter(self, live_confirmation: str = "") -> CycleResult:
        if is_kill_switch_active():
            return CycleResult(status="BLOCKED", message="emergency kill switch active; new entries blocked")

        token_reason = self._token_block_reason()
        if token_reason:
            return CycleResult(status="AUTH_ERROR", message=token_reason)

        if self.mode == "LIVE" and self.config.get("execution", {}).get("live_requires_text_confirmation", True):
            unlock = (live_confirmation or os.getenv("LIVE_ORDER_UNLOCK", "")).strip().upper()
            if unlock != "LIVE":
                return CycleResult(status="BLOCKED", message="LIVE mode blocked. Type LIVE in dashboard unlock field or set LIVE_ORDER_UNLOCK=LIVE in .env.")

        risk_reason = self._risk_block_reason()
        if risk_reason:
            return CycleResult(status="BLOCKED", message=risk_reason)

        existing = get_open_position()
        if existing:
            return CycleResult(status="SKIPPED", message="open position exists; managing instead", position=existing)

        recon_reason = self._broker_reconciliation_block_reason()
        if recon_reason:
            return CycleResult(status="BLOCKED", message=recon_reason)

        index_symbol = self.config.get("index_symbol", "NSE:NIFTY50-INDEX")
        underlying = self._history_df(index_symbol, days=5)
        if underlying.empty:
            return CycleResult(status="DATA_ERROR", message="no NIFTY history from FYERS")

        # Prevent accidental stale-day signals in live/paper execution.
        last_dt = pd.Timestamp(underlying["datetime"].iloc[-1])
        if last_dt.date() != now_ist().date():
            return CycleResult(status="MARKET_CLOSED", message=f"latest candle is not today: {last_dt}")

        prelim = self.strategy.evaluate(underlying, require_option_confirmation=False)
        if not prelim.is_trade:
            return CycleResult(status="NO_SIGNAL", message="no entry", signal=prelim)

        spot = float(prelim.spot or underlying["close"].iloc[-1])
        opt_cfg = self.config.get("option_selection", {})
        chain = self.fyers.option_chain(
            symbol=index_symbol,
            strikecount=int(opt_cfg.get("strike_count", 10)),
            timestamp="",
        )
        contract = select_option_contract(
            chain,
            direction=prelim.direction,
            spot=spot,
            moneyness=str(opt_cfg.get("moneyness", "ATM")),
            min_ltp=float(opt_cfg.get("min_ltp", 0)),
            min_volume=float(opt_cfg.get("min_volume", 0)),
            expiry_day_prefer_premium=bool(opt_cfg.get("expiry_day_prefer_premium", False)),
            expiry_day_target_premium=float(opt_cfg.get("expiry_day_target_premium", 100.0)),
            expiry_day_premium_tolerance=float(opt_cfg.get("expiry_day_premium_tolerance", 60.0)),
        )
        diagnostics = {"option_chain": option_chain_summary(chain)}
        if contract is None:
            return CycleResult(status="DATA_ERROR", message="no suitable option contract in option chain", signal=prelim, diagnostics=diagnostics)
        spread_reason = self._spread_block_reason(contract)
        if spread_reason:
            return CycleResult(status="BLOCKED", message=spread_reason, signal=prelim, diagnostics={**diagnostics, "selected_contract": contract.to_dict()})

        option_df = self._history_df(contract.symbol, days=1)
        final_signal = self.strategy.evaluate(underlying, option_df, require_option_confirmation=True)
        final_signal.selected_symbol = contract.symbol
        if final_signal.direction != prelim.direction:
            return CycleResult(
                status="NO_SIGNAL",
                message="underlying signal did not pass option premium confirmation",
                signal=final_signal,
                diagnostics={**diagnostics, "selected_contract": contract.to_dict()},
            )

        regime_state = regime_gate(underlying, final_signal, self.config)
        diagnostics["regime"] = regime_state.to_dict()
        if not regime_state.allowed:
            return CycleResult(status="BLOCKED", message=f"regime filter blocked trade: {regime_state.reason}", signal=final_signal, diagnostics={**diagnostics, "selected_contract": contract.to_dict()})

        quality_reason = self._quality_gate_block_reason(underlying, final_signal, float(final_signal.spot or spot))
        diagnostics["quality_gate"] = {"allowed": quality_reason is None, "reason": quality_reason or "passed"}
        if quality_reason:
            return CycleResult(status="BLOCKED", message=quality_reason, signal=final_signal, diagnostics={**diagnostics, "selected_contract": contract.to_dict()})

        cooldown_minutes = int(self.config.get("strategy", {}).get("strategy_cooldown_minutes", 0))
        if final_signal.strategy_name and "Opening Range" not in final_signal.strategy_name:
            in_cd, cd_msg = strategy_in_cooldown(final_signal.strategy_name, cooldown_minutes)
            if in_cd:
                send_telegram_message(cooldown_message(cooldown_minutes, cd_msg or "strategy cooldown"))
                return CycleResult(status="BLOCKED", message=cd_msg, signal=final_signal, diagnostics={**diagnostics, "selected_contract": contract.to_dict()})

        entry = self._ltp(contract.symbol, fallback=contract.ltp or (float(option_df["close"].iloc[-1]) if not option_df.empty else None))
        if entry is None:
            return CycleResult(status="DATA_ERROR", message="option LTP unavailable", signal=final_signal)

        trigger_ok, trigger_msg, trigger_diag = self._one_min_execution_trigger(underlying, contract, final_signal, float(entry))
        diagnostics["execution_trigger"] = trigger_diag
        if not trigger_ok:
            return CycleResult(
                status="BLOCKED",
                message=f"1-min execution trigger blocked entry: {trigger_msg}",
                signal=final_signal,
                diagnostics={**diagnostics, "selected_contract": contract.to_dict()},
            )

        vix_value = self._vix_from_chain(chain)
        send_telegram_message(
            signal_detected_message(
                final_signal.strategy_name or "-",
                final_signal.direction,
                int(contract.strike) if float(contract.strike).is_integer() else contract.strike,
                entry,
                float(final_signal.score or 0.0),
            )
        )

        risk = self.config.get("risk", {})
        if float(entry) > float(risk.get("max_entry_premium", 999999)):
            return CycleResult(status="BLOCKED", message=f"entry premium {entry:.2f} exceeds max_entry_premium", signal=final_signal)

        qty = int(risk.get("lots", 1)) * int(risk.get("lot_size", 65))
        if str(risk.get("sl_mode", "PCT")).upper() == "POINTS":
            stop_loss = round(max(float(entry) - float(risk.get("stop_loss_points", 10.0)), 0.05), 2)
        else:
            stop_loss = round(float(entry) * (1 - float(risk.get("stop_loss_pct", 0.20))), 2)
        per_unit_risk = max(float(entry) - stop_loss, 0.05)
        if str(risk.get("target_mode", "R")).upper() == "POINTS":
            target = round(float(entry) + float(risk.get("target_points", 15.0)), 2)
        else:
            target = round(float(entry) + per_unit_risk * float(risk.get("target_r_multiple", 1.5)), 2)

        order = self.broker.buy_market(contract.symbol, qty, reference_price=entry)
        if not order.ok:
            return CycleResult(status="ERROR", message=f"entry order failed: {order.message}", signal=final_signal, order=order)
        actual_entry = float(order.raw.get("fill_price", entry)) if order.raw else float(entry)
        if str(risk.get("sl_mode", "PCT")).upper() == "POINTS":
            stop_loss = round(max(float(actual_entry) - float(risk.get("stop_loss_points", 10.0)), 0.05), 2)
        else:
            stop_loss = round(float(actual_entry) * (1 - float(risk.get("stop_loss_pct", 0.20))), 2)
        per_unit_risk = max(float(actual_entry) - stop_loss, 0.05)
        if str(risk.get("target_mode", "R")).upper() == "POINTS":
            target = round(float(actual_entry) + float(risk.get("target_points", 15.0)), 2)
        else:
            target = round(float(actual_entry) + per_unit_risk * float(risk.get("target_r_multiple", 1.5)), 2)

        pos = Position(
            symbol=contract.symbol,
            direction=final_signal.direction,  # type: ignore[arg-type]
            qty=qty,
            entry_price=round(float(actual_entry), 2),
            stop_loss=stop_loss,
            target=target,
            opened_at=now_ist().isoformat(),
            mode=self.mode,  # type: ignore[arg-type]
            order_id=order.order_id,
            highest_ltp=round(float(actual_entry), 2),
            last_ltp=round(float(actual_entry), 2),
            strategy_name=final_signal.strategy_name or "",
            signal_score=float(final_signal.score or 0.0),
            notes="; ".join(final_signal.reason),
        )
        save_open_position(pos)
        entry_message = "; ".join(final_signal.reason)
        append_trade_event(
            "ENTRY",
            pos,
            price=actual_entry,
            pnl=0.0,
            order_id=order.order_id,
            message=entry_message,
            strategy_name=final_signal.strategy_name or "",
            signal_score=float(final_signal.score or 0.0),
            nifty=float(spot),
            vix=float(vix_value),
        )
        if final_signal.strategy_name:
            mark_strategy_used(final_signal.strategy_name, note=contract.symbol)
            if "Opening Range" in final_signal.strategy_name:
                mark_strategy_used("ORB", note=final_signal.strategy_name)
        return CycleResult(
            status="ENTERED",
            message=f"Bought {qty} {contract.symbol} @ {entry:.2f}; SL={stop_loss:.2f}; T1={target:.2f}",
            signal=final_signal,
            position=pos,
            order=order,
            diagnostics={**diagnostics, "selected_contract": contract.to_dict()},
        )

    def diagnostic_scan(self) -> CycleResult:
        """Dry-run the entry pipeline and explain why a trade is or is not allowed.

        This method never places orders and never sends Telegram alerts. It mirrors
        scan_and_enter up to the final pre-order checks so the dashboard can show a
        clear "Why No Trade?" diagnostic.
        """
        diagnostics: Dict[str, Any] = {
            "active_strategies": {
                "liquidity_sweep_momentum": bool(self.config.get("strategy", {}).get("enable_liquidity_sweep_momentum", False)),
                "institutional_trap": bool(self.config.get("strategy", {}).get("enable_institutional_trap", False)),
                "vwap_pullback": bool(self.config.get("strategy", {}).get("enable_pullback", False)),
                "orb": bool(self.config.get("strategy", {}).get("enable_orb", False)),
                "pdh_pdl": bool(self.config.get("strategy", {}).get("enable_pdh_pdl", False)),
                "vwap_momentum": bool(self.config.get("strategy", {}).get("enable_vwap_momentum", False)),
                "zone_reaction": bool(self.config.get("strategy", {}).get("enable_zone_reaction", False)),
            },
            "checks": [],
        }

        def add_check(name: str, status: str, detail: str = "") -> None:
            diagnostics["checks"].append({"check": name, "status": status, "detail": detail})

        try:
            if is_kill_switch_active():
                add_check("kill_switch", "BLOCKED", "emergency kill switch active")
                return CycleResult(status="BLOCKED", message="emergency kill switch active", diagnostics=diagnostics)
            add_check("kill_switch", "OK", "off")

            token_reason = self._token_block_reason()
            if token_reason:
                add_check("fyers_token", "BLOCKED", token_reason)
                return CycleResult(status="AUTH_ERROR", message=token_reason, diagnostics=diagnostics)
            add_check("fyers_token", "OK", "token valid or health check disabled")

            risk_reason = self._risk_block_reason()
            if risk_reason:
                add_check("risk_limits", "BLOCKED", risk_reason)
                return CycleResult(status="BLOCKED", message=risk_reason, diagnostics=diagnostics)
            add_check("risk_limits", "OK", "daily trade/loss limits not breached")

            existing = get_open_position()
            if existing:
                add_check("open_position", "BLOCKED", f"open directional position exists: {existing.symbol}")
                return CycleResult(status="SKIPPED", message="open position exists; scanner would manage instead of entering", position=existing, diagnostics=diagnostics)
            add_check("open_position", "OK", "no local directional position")

            recon_reason = self._broker_reconciliation_block_reason()
            if recon_reason:
                add_check("broker_reconciliation", "BLOCKED", recon_reason)
                return CycleResult(status="BLOCKED", message=recon_reason, diagnostics=diagnostics)
            add_check("broker_reconciliation", "OK", "no blocking broker/local mismatch")

            index_symbol = self.config.get("index_symbol", "NSE:NIFTY50-INDEX")
            underlying = self._history_df(index_symbol, days=5)
            if underlying.empty:
                add_check("underlying_history", "BLOCKED", "no NIFTY history from FYERS")
                return CycleResult(status="DATA_ERROR", message="no NIFTY history from FYERS", diagnostics=diagnostics)
            add_check("underlying_history", "OK", f"candles={len(underlying)}")

            last_dt = pd.Timestamp(underlying["datetime"].iloc[-1])
            diagnostics["latest_candle"] = str(last_dt)
            if last_dt.date() != now_ist().date():
                add_check("market_session", "BLOCKED", f"latest candle is not today: {last_dt}")
                return CycleResult(status="MARKET_CLOSED", message=f"latest candle is not today: {last_dt}", diagnostics=diagnostics)
            add_check("market_session", "OK", "latest candle is today")

            prelim = self.strategy.evaluate(underlying, require_option_confirmation=False)
            diagnostics["preliminary_signal"] = prelim.to_dict()
            if not prelim.is_trade:
                add_check("preliminary_signal", "NO_SIGNAL", "; ".join(prelim.reason[-6:]))
                return CycleResult(status="NO_SIGNAL", message="no preliminary strategy signal", signal=prelim, diagnostics=diagnostics)
            add_check("preliminary_signal", "OK", f"{prelim.direction} | {prelim.strategy_name or '-'} | score={prelim.score:.1f}")

            spot = float(prelim.spot or underlying["close"].iloc[-1])
            opt_cfg = self.config.get("option_selection", {})
            chain = self.fyers.option_chain(symbol=index_symbol, strikecount=int(opt_cfg.get("strike_count", 10)), timestamp="")
            diagnostics["option_chain"] = option_chain_summary(chain)
            contract = select_option_contract(
                chain,
                direction=prelim.direction,
                spot=spot,
                moneyness=str(opt_cfg.get("moneyness", "ATM")),
                min_ltp=float(opt_cfg.get("min_ltp", 0)),
                min_volume=float(opt_cfg.get("min_volume", 0)),
                expiry_day_prefer_premium=bool(opt_cfg.get("expiry_day_prefer_premium", False)),
                expiry_day_target_premium=float(opt_cfg.get("expiry_day_target_premium", 100.0)),
                expiry_day_premium_tolerance=float(opt_cfg.get("expiry_day_premium_tolerance", 60.0)),
            )
            if contract is None:
                add_check("option_selection", "BLOCKED", "no suitable option contract in option chain")
                return CycleResult(status="DATA_ERROR", message="no suitable option contract in option chain", signal=prelim, diagnostics=diagnostics)
            diagnostics["selected_contract"] = contract.to_dict()
            add_check("option_selection", "OK", f"{contract.symbol} ltp={contract.ltp}")

            spread_reason = self._spread_block_reason(contract)
            if spread_reason:
                add_check("spread_filter", "BLOCKED", spread_reason)
                return CycleResult(status="BLOCKED", message=spread_reason, signal=prelim, diagnostics=diagnostics)
            add_check("spread_filter", "OK", "spread acceptable or bid/ask unavailable and not required")

            option_df = self._history_df(contract.symbol, days=1)
            final_signal = self.strategy.evaluate(underlying, option_df, require_option_confirmation=True)
            final_signal.selected_symbol = contract.symbol
            diagnostics["final_signal"] = final_signal.to_dict()
            if final_signal.direction != prelim.direction:
                add_check("option_confirmation", "BLOCKED", "; ".join(final_signal.reason[-6:]))
                return CycleResult(status="NO_SIGNAL", message="underlying signal did not pass option premium confirmation", signal=final_signal, diagnostics=diagnostics)
            add_check("option_confirmation", "OK", f"{final_signal.direction} confirmed | score={final_signal.score:.1f}")

            regime_state = regime_gate(underlying, final_signal, self.config)
            diagnostics["regime"] = regime_state.to_dict()
            if not regime_state.allowed:
                add_check("regime_filter", "BLOCKED", regime_state.reason)
                return CycleResult(status="BLOCKED", message=f"regime filter blocked trade: {regime_state.reason}", signal=final_signal, diagnostics=diagnostics)
            add_check("regime_filter", "OK", regime_state.reason)

            quality_reason = self._quality_gate_block_reason(underlying, final_signal, float(final_signal.spot or spot))
            diagnostics["quality_gate"] = {"allowed": quality_reason is None, "reason": quality_reason or "passed"}
            if quality_reason:
                add_check("quality_gate", "BLOCKED", quality_reason)
                return CycleResult(status="BLOCKED", message=quality_reason, signal=final_signal, diagnostics=diagnostics)
            add_check("quality_gate", "OK", "passed")

            cooldown_minutes = int(self.config.get("strategy", {}).get("strategy_cooldown_minutes", 0))
            if final_signal.strategy_name and "Opening Range" not in final_signal.strategy_name:
                in_cd, cd_msg = strategy_in_cooldown(final_signal.strategy_name, cooldown_minutes)
                if in_cd:
                    add_check("strategy_cooldown", "BLOCKED", cd_msg)
                    return CycleResult(status="BLOCKED", message=cd_msg, signal=final_signal, diagnostics=diagnostics)
            add_check("strategy_cooldown", "OK", "not in cooldown")

            entry = self._ltp(contract.symbol, fallback=contract.ltp or (float(option_df["close"].iloc[-1]) if not option_df.empty else None))
            if entry is None:
                add_check("option_ltp", "BLOCKED", "option LTP unavailable")
                return CycleResult(status="DATA_ERROR", message="option LTP unavailable", signal=final_signal, diagnostics=diagnostics)
            diagnostics["live_entry_ltp"] = float(entry)
            add_check("option_ltp", "OK", f"live LTP={entry:.2f}")

            trigger_ok, trigger_msg, trigger_diag = self._one_min_execution_trigger(underlying, contract, final_signal, float(entry))
            diagnostics["execution_trigger"] = trigger_diag
            if not trigger_ok:
                add_check("execution_trigger_1m", "BLOCKED", trigger_msg)
                return CycleResult(status="BLOCKED", message=f"1-min execution trigger blocked entry: {trigger_msg}", signal=final_signal, diagnostics=diagnostics)
            add_check("execution_trigger_1m", "OK", trigger_msg)

            risk = self.config.get("risk", {})
            if float(entry) > float(risk.get("max_entry_premium", 999999)):
                msg = f"entry premium {entry:.2f} exceeds max_entry_premium"
                add_check("max_entry_premium", "BLOCKED", msg)
                return CycleResult(status="BLOCKED", message=msg, signal=final_signal, diagnostics=diagnostics)
            add_check("max_entry_premium", "OK", "entry premium within limit")

            return CycleResult(status="TRADE_READY", message="all pre-order checks passed; diagnostic only, no order placed", signal=final_signal, diagnostics=diagnostics)
        except (FyersAuthError, FyersDependencyError) as exc:
            return CycleResult(status="AUTH_ERROR", message=str(exc), diagnostics=diagnostics)
        except Exception as exc:
            return CycleResult(status="ERROR", message=f"diagnostic error: {exc}", diagnostics=diagnostics)

    def run_cycle(self, live_confirmation: str = "") -> CycleResult:
        try:
            pos = get_open_position()
            if is_kill_switch_active():
                if pos:
                    ltp = self._ltp(pos.symbol, fallback=pos.last_ltp or pos.entry_price)
                    if ltp is not None:
                        return self._exit_position(pos, float(ltp), "emergency kill switch square-off")
                return CycleResult(status="BLOCKED", message="emergency kill switch active")
            if pos:
                return self.manage_open_position()
            return self.scan_and_enter(live_confirmation=live_confirmation)
        except (FyersAuthError, FyersDependencyError) as exc:
            return CycleResult(status="AUTH_ERROR", message=str(exc))
        except Exception as exc:
            return CycleResult(status="ERROR", message=f"Unhandled error: {exc}")

    def manual_squareoff(self) -> CycleResult:
        pos = get_open_position()
        if not pos:
            return CycleResult(status="NO_POSITION", message="no open position")
        ltp = self._ltp(pos.symbol, fallback=pos.last_ltp or pos.entry_price)
        if ltp is None:
            return CycleResult(status="DATA_ERROR", message="cannot square off: LTP unavailable", position=pos)
        return self._exit_position(pos, float(ltp), "manual square-off")
