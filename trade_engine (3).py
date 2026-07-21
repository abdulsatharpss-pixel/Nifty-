"""
╔══════════════════════════════════════════════════════════════════╗
║          TRADE ENGINE v3 — Full Integration                      ║
║          Scanner + Telegram + TradeStore + Smart Strikes          ║
║          WebSocket for live LTP + REST for OC                    ║
╚══════════════════════════════════════════════════════════════════╝
"""

import time, threading
from datetime import datetime
from ist import now as ist_now
from typing import Optional, Dict, List

import pandas as pd

from config import TRADING, APP
from fyers_client import FyersClient
from strategies import StrategyEngine, Signal, OptionChainAnalyzer
from risk_manager import RiskManager, Position
from indicators import compute_all_indicators, market_regime
from telegram_bot import TelegramBot
from trade_store import TradeStore
from smc_detector import SMCEngine, SMCSignal
from sd_detector import SDEngine, SDSignal
from position_store import load_positions, save_positions
from logger_setup import setup_logger, setup_trade_logger

logger = setup_logger("TradeEngine")
trade_logger = setup_trade_logger()


class TradeEngine:
    def __init__(self):
        self.client = FyersClient()
        self.strategy_engine = StrategyEngine()
        self.risk_manager = RiskManager()
        self.telegram = TelegramBot()
        self.trade_store = TradeStore()
        self.smc_engine = SMCEngine()
        self.sd_engine = SDEngine()

        self.is_running = False
        self._engine_thread: Optional[threading.Thread] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._refresh_thread: Optional[threading.Thread] = None
        self._smc_thread: Optional[threading.Thread] = None
        self._sd_thread: Optional[threading.Thread] = None
        self._daily_report_sent = False
        self._last_signal_time: Optional[datetime] = None
        self._cooldown_seconds = 300
        self._strategy_last_fired: Dict[str, datetime] = {}  # Per-strategy cooldown

        # Live state for dashboard
        self.fyers_user_name: str = ""
        self.current_nifty_ltp: float = 0.0
        self.prev_nifty_close: float = 0.0
        self.current_regime: str = "UNKNOWN"
        self.current_oc: Dict = {}
        self.atm_data: Dict = {"atm_strike": 0, "ce_symbol": "", "ce_ltp": 0, "pe_symbol": "", "pe_ltp": 0}
        self.last_signal: Optional[Signal] = None
        self.engine_status: str = "STOPPED"
        self.logs: List[str] = []

        self._scheduler_thread: Optional[threading.Thread] = None

        logger.info("TradeEngine v3 initialized")

    def start_scheduler(self):
        """Start the auto-scheduler that starts/stops engine based on market hours."""
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._scheduler_thread.start()
        logger.info("⏰ Auto-scheduler started — engine will auto-start at 09:15 and stop at 15:40")

    def _scheduler_loop(self):
        """
        Auto-scheduler:
        - 09:10: Send Telegram confirmation "Login & Start?"
        - If YES clicked: TOTP login + start engine
        - If NO clicked: stay off
        - If no response in 5 min: start with saved token
        - 15:40: Auto-stop + exit all
        """
        confirmation_sent_today = False
        engine_started_today = False

        while True:
            try:
                now = ist_now()
                is_weekday = now.weekday() < 5
                today_date = now.strftime("%Y-%m-%d")

                # Reset daily flags at midnight
                if now.hour == 0 and now.minute < 1:
                    confirmation_sent_today = False
                    engine_started_today = False

                oh, om = map(int, TRADING.ALGO_START_TIME.split(":"))
                ch, cm = map(int, TRADING.MARKET_CLOSE.split(":"))
                market_end = now.replace(hour=ch, minute=cm, second=0, microsecond=0)

                # ── 09:10: Send login confirmation via Telegram ──
                if (is_weekday and now.hour == 9 and 10 <= now.minute <= 12
                        and not confirmation_sent_today and not engine_started_today):

                    confirmation_sent_today = True
                    self._log("📩 Sending login confirmation to Telegram...")

                    if self.telegram.enabled:
                        self.telegram.send_login_confirmation()

                        # Wait for response (up to 5 min)
                        self._log("⏳ Waiting for Telegram response (5 min)...")
                        response = self.telegram.check_callback(timeout_sec=300)

                        if response == "login_yes":
                            self._log("✅ Confirmed YES — logging in & starting")
                            self.authenticate()
                            self.start()
                            engine_started_today = True
                        elif response == "login_no":
                            self._log("🛑 Confirmed NO — staying off today")
                            engine_started_today = True  # Don't ask again
                        else:
                            # No response — start with saved token
                            self._log("⏰ No response — starting with saved token")
                            self.authenticate()
                            self.start()
                            engine_started_today = True
                    else:
                        # No Telegram — just auto-start
                        self._log("⏰ No Telegram — auto-starting")
                        self.authenticate()
                        self.start()
                        engine_started_today = True

                # ── Fallback: If 09:16+ and engine not started, start it ──
                if (is_weekday and now.hour == 9 and now.minute >= 16
                        and not engine_started_today and not self.is_running):
                    self._log("⏰ Fallback auto-start at 09:16")
                    self.authenticate()
                    self.start()
                    engine_started_today = True

                # ── 15:40: Auto-stop ──
                if is_weekday and now >= market_end and self.is_running:
                    logger.info("⏰ Auto-stopping engine (market closed)")
                    self._log("⏰ AUTO-STOP: Market closed at 15:40")
                    self.risk_manager.force_exit_all()
                    self.stop()

            except Exception as e:
                logger.error(f"Scheduler err: {e}")

            time.sleep(30)

    def _log(self, msg: str):
        ts = ist_now().strftime("%H:%M:%S")
        entry = f"[{ts}] {msg}"
        self.logs.append(entry)
        if len(self.logs) > 300:
            self.logs = self.logs[-300:]

    # ━━━━━━━━━━━━━━ AUTH ━━━━━━━━━━━━━━

    def authenticate(self, auth_code: str = "") -> bool:
        if self.client.auto_login():
            self._fetch_user_name()
            self._log("✅ Authenticated (auto-login)")
            return True
        if auth_code:
            ok = self.client.authenticate_with_authcode(auth_code)
            if ok:
                self._fetch_user_name()
                self._log("✅ Authenticated (manual)")
            return ok
        self._log("⚠️ Not authenticated")
        return False

    def _fetch_user_name(self):
        """Get FYERS display name after auth."""
        try:
            if self.client.fyers and self.client._use_live_data:
                p = self.client.fyers.get_profile()
                if p and p.get("s") == "ok":
                    self.fyers_user_name = p["data"].get("name", "")
        except Exception:
            pass

    def get_auth_url(self) -> str:
        return self.client.generate_auth_url()

    # ━━━━━━━━━━━━━━ ENGINE CONTROL ━━━━━━━━━━━━━━

    def start(self):
        if self.is_running:
            return
        self.is_running = True
        self.engine_status = "RUNNING"
        self.risk_manager.reset_daily()
        self._daily_report_sent = False

        # Restore any open positions from disk (survives restart)
        self._restore_positions()

        # Fetch initial prev_close
        self._fetch_initial_data()

        # Start WebSocket for live LTP (if live mode + authenticated)
        if self.client.is_authenticated and not self.client.is_paper_mode:
            try:
                self.client.start_websocket(
                    [TRADING.NIFTY_SYMBOL],
                    on_tick=self._on_ws_tick
                )
                self._log("📡 WebSocket started for live LTP")
            except Exception as e:
                self._log(f"⚠️ WebSocket failed: {e}, falling back to REST polling")

        # Start background threads
        self._engine_thread = threading.Thread(target=self._engine_loop, daemon=True)
        self._monitor_thread = threading.Thread(target=self._position_monitor_loop, daemon=True)
        self._refresh_thread = threading.Thread(target=self._refresh_loop, daemon=True)
        self._smc_thread = threading.Thread(target=self._smc_1min_loop, daemon=True)
        self._sd_thread = threading.Thread(target=self._sd_1min_loop, daemon=True)
        self._engine_thread.start()
        self._monitor_thread.start()
        self._refresh_thread.start()
        self._smc_thread.start()
        self._sd_thread.start()

        self._log("🚀 Engine started — scanner active 09:20–15:30")
        self.telegram.on_engine_start()

    def stop(self):
        self.is_running = False
        self.engine_status = "STOPPED"
        self._log("🛑 Engine stopped")
        self.telegram.on_engine_stop()

    def _restore_positions(self):
        """Restore open positions from disk after restart."""
        try:
            saved = load_positions()
            for p in saved:
                if p.get("status") != "OPEN":
                    continue
                from datetime import datetime as dt
                entry_time = ist_now()
                try:
                    entry_time = dt.fromisoformat(p["entry_time"])
                except Exception:
                    pass
                pos = Position(
                    id=p["id"], symbol=p["symbol"], direction=p["direction"],
                    entry_price=p["entry_price"], qty=p["qty"],
                    stop_loss=p["stop_loss"], target=p["target"],
                    strategy=p.get("strategy", "restored"), score=p.get("score", 0),
                    current_premium=p.get("current_premium", p["entry_price"]),
                    peak_premium=p.get("peak_premium", p["entry_price"]),
                    hold_minutes_max=p.get("hold_minutes_max", 90),
                    trailing_active=p.get("trailing_active", False),
                    trailing_sl=p.get("trailing_sl", 0),
                    broker_sl_order_id=p.get("broker_sl_order_id", ""),
                    broker_sl_price=p.get("broker_sl_price", 0.0),
                    broker_tgt_order_id=p.get("broker_tgt_order_id", ""),
                    broker_tgt_price=p.get("broker_tgt_price", 0.0),
                )
                pos.entry_time = entry_time
                self.risk_manager.positions[pos.id] = pos
                self.risk_manager.total_trades_today += 1
                bsl = f" | BrokerSL:{pos.broker_sl_order_id}" if pos.broker_sl_order_id else ""
                self._log(f"♻️ Restored position: {pos.symbol} | Entry:₹{pos.entry_price:.2f} | SL:₹{pos.stop_loss:.2f}{bsl}")
            if saved:
                self._log(f"♻️ Restored {len(saved)} positions from last session")
        except Exception as e:
            logger.error(f"Restore positions err: {e}")

    def _fetch_initial_data(self):
        """Fetch LTP + prev_close once at startup."""
        try:
            resp = self.client.get_quotes_raw([TRADING.NIFTY_SYMBOL])
            if resp and "d" in resp:
                for item in resp["d"]:
                    v = item.get("v", {})
                    ltp = v.get("lp", 0)
                    if ltp and ltp > 0:
                        self.current_nifty_ltp = ltp
                    pc = v.get("prev_close_price", 0)
                    if pc and pc > 0:
                        self.prev_nifty_close = pc
                self._log(f"📊 Nifty: ₹{self.current_nifty_ltp:,.2f} | PrevClose: ₹{self.prev_nifty_close:,.2f}")
        except Exception as e:
            self._log(f"⚠️ Initial data fetch: {e}")

    def _on_ws_tick(self, msg):
        """WebSocket callback — updates LTP in real-time."""
        try:
            sym = msg.get("symbol", "")
            ltp = msg.get("ltp", 0)
            if sym == TRADING.NIFTY_SYMBOL and ltp > 0:
                self.current_nifty_ltp = ltp
        except Exception:
            pass

    # ━━━━━━━━━━━━━━ REFRESH LOOP (LTP + OC) ━━━━━━━━━━━━━━

    def _refresh_loop(self):
        """
        REST polling fallback + OC refresh.
        - LTP: every 3 sec (only if WebSocket not active)
        - OC: every 30 sec
        - prev_close: once per minute
        """
        oc_counter = 0
        pc_counter = 0

        while self.is_running:
            try:
                is_active = self._is_market_hours() or self.client.is_paper_mode
                if not is_active:
                    time.sleep(10)
                    continue

                # ── LTP via REST (fallback if no WebSocket) ──
                ws_active = (self.client.websocket is not None
                             and not self.client.is_paper_mode)
                if not ws_active:
                    try:
                        resp = self.client.get_quotes_raw([TRADING.NIFTY_SYMBOL])
                        if resp and "d" in resp:
                            for item in resp["d"]:
                                v = item.get("v", {})
                                ltp = v.get("lp", 0)
                                if ltp and ltp > 0:
                                    self.current_nifty_ltp = ltp
                    except Exception:
                        pass

                # ── Prev close — every 1 min ──
                pc_counter += 1
                if pc_counter >= 20 and self.prev_nifty_close == 0:
                    pc_counter = 0
                    try:
                        pc = self.client.get_prev_close(TRADING.NIFTY_SYMBOL)
                        if pc and pc > 0:
                            self.prev_nifty_close = pc
                    except Exception:
                        pass

                # ── ATM CE/PE prices — every 5 sec ──
                if self.current_nifty_ltp > 0:
                    try:
                        self.atm_data = self.client.get_atm_options_data(self.current_nifty_ltp)
                    except Exception:
                        pass

                # ── Option chain — every 30 sec ──
                oc_counter += 1
                if oc_counter >= 30:
                    oc_counter = 0
                    try:
                        oc_df = self.client.get_option_chain(TRADING.NIFTY_SYMBOL)
                        if oc_df is not None and not oc_df.empty and self.current_nifty_ltp > 0:
                            oc_analysis = OptionChainAnalyzer.analyze(oc_df, self.current_nifty_ltp)
                            self.current_oc = oc_analysis
                            self.strategy_engine.last_oc_analysis = oc_analysis
                    except Exception:
                        pass

            except Exception:
                pass
            time.sleep(1)

    # ━━━━━━━━━━━━━━ MAIN SCANNER LOOP ━━━━━━━━━━━━━━

    def _engine_loop(self):
        """Background scanner: runs every candle interval."""
        while self.is_running:
            try:
                now = ist_now()
                if now.hour == 15 and now.minute >= 25 and not self._daily_report_sent:
                    self._send_daily_report()
                    self._daily_report_sent = True

                if self._is_market_hours():
                    self._run_cycle()
                else:
                    self.engine_status = "WAITING (Market Closed)"
            except Exception as e:
                logger.error(f"Engine loop error: {e}", exc_info=True)
                self._log(f"❌ Error: {e}")

            sleep_sec = int(TRADING.PRIMARY_TIMEFRAME) * 60
            for _ in range(sleep_sec):
                if not self.is_running:
                    break
                time.sleep(1)

    def _run_cycle(self):
        now = ist_now()
        self.engine_status = "SCANNING"

        df = self.client.get_intraday_data(TRADING.NIFTY_SYMBOL, TRADING.PRIMARY_TIMEFRAME)
        if df is None or df.empty:
            self._log("⚠️ No data")
            return

        self.current_nifty_ltp = df["close"].iloc[-1]

        oc_df = self.client.get_option_chain(TRADING.NIFTY_SYMBOL)
        if oc_df is None or (hasattr(oc_df, 'empty') and oc_df.empty):
            self._log("⚠️ No OC data — OI strategies skip")
        else:
            self._log(f"📊 OC: {len(oc_df)} rows")

        df = compute_all_indicators(df)
        self.current_regime = market_regime(df)

        # SMC: Scan 5-min for new zones (sweep + displacement + FVG)
        self.smc_engine.scan_5min(df)
        smc_zones = self.smc_engine.get_active_zones_summary()
        self._log(f"🏦 SMC: {smc_zones}")

        # S&D: Scan 5-min for supply/demand zones
        self.sd_engine.scan_5min(df)
        sd_zones = self.sd_engine.get_zones_summary()
        self._log(f"📦 S&D: {sd_zones}")

        signal = self.strategy_engine.evaluate_all(df, oc_df)
        self.last_signal = signal

        oc_summary = self.strategy_engine.get_oc_summary()
        self._log(f"📋 {oc_summary}")

        # Show strategy diagnostics in dashboard log
        import logging
        for handler in logging.getLogger("Strategy").handlers:
            if hasattr(handler, 'stream'):
                break
        # Get last log line from Strategy logger
        for record in logging.getLogger("Strategy").handlers:
            break
        # Simpler: read from strategy engine
        self._log(f"🔍 Regime: {self.current_regime} | Spot: {self.current_nifty_ltp:,.0f}")

        if signal and signal.is_valid:
            self._log(f"📊 Signal: {signal}")
            self.telegram.on_signal(signal)

            can, reason = self.risk_manager.can_take_trade()
            if not can:
                self._log(f"⛔ Risk: {reason}")
                self.telegram._send(f"⛔ <b>BLOCKED</b>: {reason}")
                return

            if self._last_signal_time:
                elapsed = (now - self._last_signal_time).total_seconds()
                if elapsed < self._cooldown_seconds:
                    msg = f"⏳ Cooldown: {self._cooldown_seconds - elapsed:.0f}s remaining"
                    self._log(msg)
                    self.telegram._send(f"⏳ <b>COOLDOWN</b>: Wait {self._cooldown_seconds - elapsed:.0f}s")
                    return

            # Per-strategy cooldown check
            strat_name = signal.strategy
            strat_cd = TRADING.STRATEGY_COOLDOWN_MINUTES * 60
            last_fired = self._strategy_last_fired.get(strat_name)
            if last_fired:
                elapsed = (now - last_fired).total_seconds()
                if elapsed < strat_cd:
                    msg = f"⏳ {strat_name} cooldown: {strat_cd - elapsed:.0f}s remaining"
                    self._log(msg)
                    self.telegram._send(f"⏳ <b>{strat_name} COOLDOWN</b>: {(strat_cd - elapsed)/60:.0f}min remaining")
                    return

            self._execute_signal(signal)
            self._last_signal_time = now
            self._strategy_last_fired[strat_name] = now

    # ━━━━━━━━━━━━━━ SHARED SL/TGT CALCULATOR ━━━━━━━━━━━━━━

    def _calc_sl_tgt(self, option_ltp: float) -> tuple:
        """
        Calculate SL and Target from DASHBOARD SETTINGS.
        Returns: (sl_price, tgt_price, sl_pct_for_sizing)
        Always uses TRADING.SL_TGT_MODE, TRADING.DEFAULT_SL_PCT, etc.
        """
        if TRADING.SL_TGT_MODE == "points":
            sl = max(1, option_ltp - TRADING.SL_POINTS)
            tgt = option_ltp + TRADING.TGT_POINTS
            sl_pct = (TRADING.SL_POINTS / option_ltp) * 100 if option_ltp > 0 else 20
        else:
            sl_pct = TRADING.DEFAULT_SL_PCT
            sl = option_ltp * (1 - TRADING.DEFAULT_SL_PCT / 100)
            tgt = option_ltp * (1 + TRADING.DEFAULT_TARGET_PCT / 100)
        return round(sl, 2), round(tgt, 2), sl_pct

    # ━━━━━━━━━━━━━━ SMART STRIKE FINDER ━━━━━━━━━━━━━━
    # If preferred strike premium is out of range, auto-walk
    # ITM (if too low) or OTM (if too high) until premium fits.

    def _find_valid_strike(self, nifty_ltp: float, direction: str,
                            preferred_moneyness: str) -> tuple:
        """
        Find a strike whose premium is within MIN-MAX range.
        Starts with preferred moneyness, then walks ITM if too cheap
        or OTM if too expensive.

        Returns: (strike, symbol, premium, moneyness_used)
                 or (None, None, None, None) if nothing fits.
        """
        gap = TRADING.STRIKE_GAP
        atm = self.client.get_atm_strike(nifty_ltp)

        # Build ordered list of strikes to try
        # For CE: ITM = lower strikes (more expensive), OTM = higher (cheaper)
        # For PE: ITM = higher strikes (more expensive), OTM = lower (cheaper)
        itm_dir = -1 if direction == "CE" else 1   # direction to go deeper ITM
        otm_dir = 1 if direction == "CE" else -1    # direction to go OTM

        # Map moneyness to offset from ATM
        moneyness_offsets = {
            "ATM": 0, "ITM1": 1, "ITM2": 2, "ITM3": 3,
            "OTM1": -1, "OTM2": -2,
        }
        start_offset = moneyness_offsets.get(preferred_moneyness, 0)

        # Generate strike offsets to try:
        # Start with preferred, then walk ITM, then walk OTM
        offsets_to_try = [start_offset]
        # Walk ITM (1, 2, 3 steps deeper)
        for i in range(1, 4):
            off = start_offset + i
            if off not in offsets_to_try and off <= 3:
                offsets_to_try.append(off)
        # Walk OTM (1, 2 steps)
        for i in range(1, 3):
            off = start_offset - i
            if off not in offsets_to_try and off >= -2:
                offsets_to_try.append(off)

        offset_names = {0: "ATM", 1: "ITM1", 2: "ITM2", 3: "ITM3", -1: "OTM1", -2: "OTM2"}

        for offset in offsets_to_try:
            strike = atm + (offset * itm_dir * gap)
            symbol = self.client.build_option_symbol(strike, direction)
            premium = self.client.get_ltp(symbol)
            moneyness_name = offset_names.get(offset, f"OFF{offset}")

            if premium is None or premium < 0.5:
                self._log(f"   ↳ {strike} {direction} ({moneyness_name}): no LTP")
                continue

            if TRADING.MIN_OPTION_PREMIUM <= premium <= TRADING.MAX_OPTION_PREMIUM:
                if offset != start_offset:
                    self._log(
                        f"🔄 Strike adjusted: {moneyness_name} {strike} {direction} "
                        f"₹{premium:.2f} (preferred {preferred_moneyness} was out of range)"
                    )
                return strike, symbol, premium, moneyness_name

            if premium < TRADING.MIN_OPTION_PREMIUM:
                self._log(f"   ↳ {strike} {direction} ({moneyness_name}): ₹{premium:.2f} too low, going deeper ITM")
            elif premium > TRADING.MAX_OPTION_PREMIUM:
                self._log(f"   ↳ {strike} {direction} ({moneyness_name}): ₹{premium:.2f} too high, going OTM")

        return None, None, None, None

    # ━━━━━━━━━━━━━━ EXECUTION ━━━━━━━━━━━━━━

    def _execute_signal(self, signal: Signal):
        try:
            moneyness = TRADING.STRIKE_MAP.get(signal.strategy, signal.moneyness)

            # ── Smart strike finder: auto-adjust if premium out of range ──
            strike, option_symbol, option_ltp, used_moneyness = self._find_valid_strike(
                self.current_nifty_ltp, signal.direction, moneyness
            )

            if strike is None:
                msg = f"⚠️ No valid strike found for {signal.direction} (all premiums out of ₹{TRADING.MIN_OPTION_PREMIUM}-₹{TRADING.MAX_OPTION_PREMIUM} range)"
                self._log(msg)
                self.telegram._send(f"⚠️ <b>NO VALID STRIKE</b>\n{signal.direction} | Tried ATM→ITM3→OTM2\nAll premiums outside ₹{TRADING.MIN_OPTION_PREMIUM:.0f}-₹{TRADING.MAX_OPTION_PREMIUM:.0f}")
                return

            self._log(f"🔍 Strike:{strike} {signal.direction} ({used_moneyness}) → {option_symbol} → ₹{option_ltp}")

            # Pre-calculate SL for verification
            pre_sl, _, _ = self._calc_sl_tgt(option_ltp)

            # VERIFY: SL must not already be breached
            verify_ltp = self.client.get_ltp(option_symbol)
            if verify_ltp and verify_ltp < pre_sl:
                self._log(f"⚠️ Price already at/below SL! LTP ₹{verify_ltp:.2f} < SL ₹{pre_sl:.2f} — SKIP")
                self.telegram._send(f"⚠️ <b>SL ALREADY BREACHED</b>: ₹{verify_ltp:.2f} < SL ₹{pre_sl:.2f}")
                return

            qty = self.risk_manager.get_qty()

            self._log(f"🔔 {signal.direction} {option_symbol} @ ₹{option_ltp:.2f} x {qty}")

            # ── SMART ORDER: Limit with buffer for BUY ──
            resp = self.client.place_smart_order(
                option_symbol, qty, 1, reference_price=option_ltp
            )

            if resp and resp.get("s") == "ok":
                oid = resp.get("id", f"P_{int(time.time())}")

                # ── KEY: Use ACTUAL fill price for SL/TGT ──
                fill_price = resp.get("fill_price", option_ltp)
                sl, tgt, sl_pct = self._calc_sl_tgt(fill_price)

                # Check slippage
                if fill_price > option_ltp:
                    slip = fill_price - option_ltp
                    slip_pct = (slip / option_ltp) * 100
                    self._log(f"📊 Slippage: ₹{slip:.2f} ({slip_pct:+.1f}%) | Signal:₹{option_ltp:.2f} → Fill:₹{fill_price:.2f}")
                    if slip_pct > TRADING.MAX_SLIPPAGE_PCT:
                        self._log(f"⚠️ High slippage {slip_pct:.1f}% > max {TRADING.MAX_SLIPPAGE_PCT}%")

                pos = Position(id=oid, symbol=option_symbol, direction=signal.direction,
                               entry_price=fill_price, qty=qty, stop_loss=sl, target=tgt,
                               strategy=signal.strategy, score=signal.score,
                               current_premium=fill_price, peak_premium=fill_price,
                               hold_minutes_max=signal.hold_minutes)
                self.risk_manager.register_position(pos)
                self._place_broker_sl(pos)
                self.telegram.on_trade_entry(option_symbol, signal.direction, qty,
                                             fill_price, sl, tgt, signal.strategy)
                self._log(f"✅ OPENED {signal.direction} {option_symbol} | Fill:₹{fill_price:.2f} x {qty} | SL:₹{sl:.0f} Tgt:₹{tgt:.0f}")
                self.engine_status = "POSITION ACTIVE"
            else:
                self._log(f"❌ Order not filled (limit expired or failed): {resp}")
                self.telegram._send(f"❌ <b>ORDER NOT FILLED</b>\n{option_symbol}\nLimit expired or rejected")
        except Exception as e:
            logger.error(f"Execute err: {e}", exc_info=True)
            self._log(f"❌ {e}")
            self.telegram._send(f"❌ <b>EXECUTION ERROR</b>: {str(e)[:100]}")

    def _get_premium(self, symbol: str) -> Optional[float]:
        """Get option premium for position monitoring."""
        ltp = self.client.get_ltp(symbol)
        if ltp and 0.5 < ltp < 10000:
            return ltp
        return None

    # ━━━━━━━━━━━━━━ SMC 1-MIN ENTRY MONITOR ━━━━━━━━━━━━━━

    def _smc_1min_loop(self):
        """
        Every 60 seconds: fetch 1-min data, check for CHoCH inside active FVG zones.
        This is the PRECISION ENTRY layer of the smart money strategy.
        """
        while self.is_running:
            try:
                if not self._is_market_hours():
                    time.sleep(10)
                    continue

                # Only check if there are active zones
                if not self.smc_engine.active_zones:
                    time.sleep(30)
                    continue

                # Risk check
                can_trade, reason = self.risk_manager.can_take_trade()
                if not can_trade:
                    time.sleep(30)
                    continue

                # Cooldown check
                if self._last_signal_time:
                    elapsed = (ist_now() - self._last_signal_time).total_seconds()
                    if elapsed < self._cooldown_seconds:
                        time.sleep(30)
                        continue

                # Fetch 1-min data
                df_1m = self.client.get_historical_data(
                    TRADING.NIFTY_SYMBOL, "1", days_back=1
                )
                if df_1m is None or len(df_1m) < 15:
                    time.sleep(30)
                    continue

                # Check for SMC entry signal
                oc = self.current_oc or {}
                smc_signal = self.smc_engine.check_1min_entry(
                    df_1m, self.current_nifty_ltp, oc
                )

                if smc_signal and smc_signal.is_valid:
                    self._log(
                        f"🏦 SMC ENTRY: {smc_signal.direction} | "
                        f"Score:{smc_signal.score:.2f} | R:R=1:{smc_signal.rr_ratio:.1f} | "
                        f"Entry:{smc_signal.entry_price:.0f} SL:{smc_signal.sl_price:.0f} "
                        f"Tgt:{smc_signal.target2:.0f}"
                    )
                    self.telegram.on_signal_smc(smc_signal)
                    self._execute_smc_signal(smc_signal)
                    self._last_signal_time = ist_now()

            except Exception as e:
                logger.error(f"SMC 1min err: {e}", exc_info=True)
            time.sleep(60)  # Check every 60 seconds

    def _execute_smc_signal(self, smc_signal: SMCSignal):
        """Execute a Smart Money entry signal."""
        try:
            # ── Smart strike finder ──
            strike, option_symbol, option_ltp, used_moneyness = self._find_valid_strike(
                smc_signal.entry_price, smc_signal.direction, "ATM"
            )
            if strike is None:
                self._log(f"⚠️ SMC: No valid strike for {smc_signal.direction}")
                self.telegram._send(f"⚠️ <b>SMC NO VALID STRIKE</b>\n{smc_signal.direction} | All premiums out of range")
                return

            self._log(f"🔍 SMC: {strike} {smc_signal.direction} ({used_moneyness}) → {option_symbol} → ₹{option_ltp}")

            qty = self.risk_manager.get_qty()
            self._log(f"🔔 SMC: {smc_signal.direction} {option_symbol} @ ₹{option_ltp:.2f} x {qty}")

            # ── SMART ORDER ──
            resp = self.client.place_smart_order(
                option_symbol, qty, 1, reference_price=option_ltp
            )
            if resp and resp.get("s") == "ok":
                oid = resp.get("id", f"SMC_{int(time.time())}")
                fill_price = resp.get("fill_price", option_ltp)

                # Recalculate SL/TGT on ACTUAL fill price
                sl_price, tgt_price, sl_pct = self._calc_sl_tgt(fill_price)

                if fill_price > option_ltp:
                    slip = fill_price - option_ltp
                    self._log(f"📊 SMC Slippage: ₹{slip:.2f} | Signal:₹{option_ltp:.2f} → Fill:₹{fill_price:.2f}")

                pos = Position(
                    id=oid, symbol=option_symbol, direction=smc_signal.direction,
                    entry_price=fill_price, qty=qty,
                    stop_loss=sl_price, target=tgt_price,
                    strategy="smart_money_fvg", score=smc_signal.score,
                    current_premium=fill_price, peak_premium=fill_price,
                    hold_minutes_max=45,
                )
                self.risk_manager.register_position(pos)
                self._place_broker_sl(pos)  # Broker SL safety net
                self.telegram.on_trade_entry(
                    option_symbol, smc_signal.direction, qty,
                    fill_price, sl_price, tgt_price, "smart_money_fvg"
                )
                self._log(
                    f"✅ SMC OPENED: {smc_signal.direction} {option_symbol} | "
                    f"Fill:₹{fill_price:.2f} x {qty} | SL:₹{sl_price:.0f} Tgt:₹{tgt_price:.0f}"
                )
                self.engine_status = "SMC POSITION ACTIVE"
            else:
                self._log(f"❌ SMC order not filled: {resp}")
                self.telegram._send(f"❌ <b>SMC ORDER NOT FILLED</b>")
        except Exception as e:
            logger.error(f"SMC execute err: {e}", exc_info=True)
            self._log(f"❌ SMC: {e}")
            self.telegram._send(f"❌ <b>SMC ERROR</b>: {str(e)[:100]}")

    # ━━━━━━━━━━━━━━ S&D 1-MIN ENTRY MONITOR ━━━━━━━━━━━━━━

    def _sd_1min_loop(self):
        """Every 60s: check 1-min for confirmation inside active S&D zones."""
        while self.is_running:
            try:
                if not self._is_market_hours():
                    time.sleep(10); continue
                if not self.sd_engine.active_zones:
                    time.sleep(30); continue

                can, reason = self.risk_manager.can_take_trade()
                if not can:
                    time.sleep(30); continue

                # Per-strategy cooldown
                last = self._strategy_last_fired.get("supply_demand")
                if last:
                    elapsed = (ist_now() - last).total_seconds()
                    if elapsed < TRADING.STRATEGY_COOLDOWN_MINUTES * 60:
                        time.sleep(30); continue

                df_1m = self.client.get_historical_data(TRADING.NIFTY_SYMBOL, "1", days_back=1)
                if df_1m is None or len(df_1m) < 10:
                    time.sleep(30); continue

                oc = self.current_oc or {}
                sd_signal = self.sd_engine.check_1min_entry(
                    df_1m, self.current_nifty_ltp, oc,
                    regime=self.current_regime or "unknown"
                )

                if sd_signal and sd_signal.is_valid:
                    self._log(
                        f"📦 S&D ENTRY: {sd_signal.direction} | "
                        f"{sd_signal.zone.pattern} | Score:{sd_signal.score} | "
                        f"R:R=1:{sd_signal.rr_ratio:.1f} | {sd_signal.confirmation}"
                    )
                    self.telegram.on_signal_sd(sd_signal)
                    self._execute_sd_signal(sd_signal)
                    self._strategy_last_fired["supply_demand"] = ist_now()

            except Exception as e:
                logger.error(f"S&D 1min err: {e}", exc_info=True)
            time.sleep(45)

    def _execute_sd_signal(self, sd_signal: SDSignal):
        """Execute a Supply & Demand entry signal."""
        try:
            # ── Smart strike finder ──
            strike, option_symbol, option_ltp, used_moneyness = self._find_valid_strike(
                sd_signal.entry_price, sd_signal.direction, "ATM"
            )
            if strike is None:
                self._log(f"⚠️ S&D: No valid strike for {sd_signal.direction}")
                self.telegram._send(f"⚠️ <b>S&D NO VALID STRIKE</b>\n{sd_signal.direction} | All premiums out of range")
                return

            self._log(f"🔍 S&D: {strike} {sd_signal.direction} ({used_moneyness}) → {option_symbol} → ₹{option_ltp}")

            qty = self.risk_manager.get_qty()

            # ── SMART ORDER ──
            resp = self.client.place_smart_order(
                option_symbol, qty, 1, reference_price=option_ltp
            )
            if resp and resp.get("s") == "ok":
                oid = resp.get("id", f"SD_{int(time.time())}")
                fill_price = resp.get("fill_price", option_ltp)

                # Recalculate SL/TGT on ACTUAL fill price
                sl, tgt, sl_pct = self._calc_sl_tgt(fill_price)

                if fill_price > option_ltp:
                    slip = fill_price - option_ltp
                    self._log(f"📊 S&D Slippage: ₹{slip:.2f} | Signal:₹{option_ltp:.2f} → Fill:₹{fill_price:.2f}")

                pos = Position(id=oid, symbol=option_symbol, direction=sd_signal.direction,
                               entry_price=fill_price, qty=qty, stop_loss=sl, target=tgt,
                               strategy="supply_demand", score=sd_signal.score,
                               current_premium=fill_price, peak_premium=fill_price,
                               hold_minutes_max=60)
                self.risk_manager.register_position(pos)
                self._place_broker_sl(pos)  # Broker SL safety net
                self.telegram.on_trade_entry(option_symbol, sd_signal.direction, qty,
                                             fill_price, sl, tgt, "supply_demand")
                self._log(f"✅ S&D OPENED: {sd_signal.direction} {option_symbol} | Fill:₹{fill_price:.2f}×{qty} | SL:₹{sl:.0f} Tgt:₹{tgt:.0f}")
                self.engine_status = "S&D POSITION ACTIVE"
            else:
                self._log(f"❌ S&D order not filled: {resp}")
                self.telegram._send(f"❌ <b>S&D ORDER NOT FILLED</b>")
        except Exception as e:
            logger.error(f"S&D exec err: {e}", exc_info=True)
            self._log(f"❌ S&D: {e}")
            self.telegram._send(f"❌ <b>S&D ERROR</b>: {str(e)[:100]}")

    # ━━━━━━━━━━━━━━ POSITION MONITOR ━━━━━━━━━━━━━━

    def _position_monitor_loop(self):
        while self.is_running:
            try:
                for pid, pos in list(self.risk_manager.positions.items()):
                    if pos.status != "OPEN":
                        continue
                    ltp = self._get_premium(pos.symbol)
                    if ltp is None:
                        continue
                    old_trail = pos.trailing_active
                    action = self.risk_manager.update_position(pid, ltp)

                    if not old_trail and pos.trailing_active:
                        self.telegram.on_trailing_sl(pos.symbol, pos.pnl_pct)
                        self._log(f"🔒 TSL {pos.symbol} at +{pos.pnl_pct:.1f}%")

                    if action == "MODIFY_BROKER_SL":
                        # Trailing SL moved up — update broker safety net
                        self._modify_broker_sl(pos)
                    elif action:
                        self._handle_exit(pos, action)
            except Exception as e:
                logger.error(f"Monitor err: {e}")
            time.sleep(2)

    def _place_broker_sl(self, pos: Position):
        """Place broker SL-M order + broker TGT LIMIT order after entry fill."""
        # ── SL: SL-M (Stop Loss Market) — guaranteed exit on loss ──
        try:
            sl_order_id = self.client.place_broker_sl_order(
                pos.symbol, pos.qty, pos.stop_loss
            )
            if sl_order_id:
                pos.broker_sl_order_id = sl_order_id
                pos.broker_sl_price = pos.stop_loss
                self._log(f"🛡️ Broker SL-M placed: {sl_order_id} | Trigger ₹{pos.stop_loss:.2f}")
            else:
                self._log(f"⚠️ Broker SL failed for {pos.symbol} — software SL only")
        except Exception as e:
            self._log(f"⚠️ Broker SL error: {e} — software SL only")

        # ── TGT: LIMIT SELL — zero slippage on profit ──
        try:
            tgt_order_id = self.client.place_broker_tgt_order(
                pos.symbol, pos.qty, pos.target
            )
            if tgt_order_id:
                pos.broker_tgt_order_id = tgt_order_id
                pos.broker_tgt_price = pos.target
                self._log(f"🎯 Broker TGT placed: {tgt_order_id} | Limit ₹{pos.target:.2f}")
            else:
                self._log(f"⚠️ Broker TGT failed for {pos.symbol} — software TGT only")
        except Exception as e:
            self._log(f"⚠️ Broker TGT error: {e} — software TGT only")

        save_positions(self.risk_manager.positions)

    def _modify_broker_sl(self, pos: Position):
        """Update broker SL order when trailing SL moves up."""
        if not pos.broker_sl_order_id:
            return
        try:
            new_sl = pos.stop_loss  # Already updated by risk_manager
            ok = self.client.modify_broker_sl_order(pos.broker_sl_order_id, new_sl)
            if ok:
                pos.broker_sl_price = new_sl
                save_positions(self.risk_manager.positions)
                self._log(f"🛡️ Broker SL updated: ₹{pos.broker_sl_price:.2f} → ₹{new_sl:.2f}")
            else:
                self._log(f"⚠️ Broker SL modify failed — software SL still active at ₹{new_sl:.2f}")
        except Exception as e:
            self._log(f"⚠️ Broker SL modify error: {e}")

    def _modify_broker_tgt(self, pos: Position, new_tgt: float):
        """Update broker TGT order when target is changed."""
        if not pos.broker_tgt_order_id:
            return
        try:
            ok = self.client.modify_broker_tgt_order(pos.broker_tgt_order_id, new_tgt)
            if ok:
                pos.broker_tgt_price = new_tgt
                save_positions(self.risk_manager.positions)
                self._log(f"🎯 Broker TGT updated → ₹{new_tgt:.2f}")
            else:
                self._log(f"⚠️ Broker TGT modify failed")
        except Exception as e:
            self._log(f"⚠️ Broker TGT modify error: {e}")

    def _cancel_broker_orders(self, pos: Position):
        """Cancel BOTH broker SL and TGT orders before software-initiated exit."""
        if pos.broker_sl_order_id:
            try:
                self.client.cancel_broker_sl_order(pos.broker_sl_order_id)
                pos.broker_sl_order_id = ""
            except Exception as e:
                self._log(f"⚠️ Broker SL cancel error: {e}")
        if pos.broker_tgt_order_id:
            try:
                self.client.cancel_broker_tgt_order(pos.broker_tgt_order_id)
                pos.broker_tgt_order_id = ""
            except Exception as e:
                self._log(f"⚠️ Broker TGT cancel error: {e}")

    # Legacy alias
    def _cancel_broker_sl(self, pos: Position):
        """Cancel broker SL order (and TGT if present)."""
        self._cancel_broker_orders(pos)

    def _handle_exit(self, pos: Position, action: str):
        e = "🟢" if pos.pnl >= 0 else "🔴"
        self._log(f"{e} EXIT {pos.symbol} | {action} | ₹{pos.pnl:,.0f}")

        if action == "EXIT_SL":
            # SL hit — broker SL-M may have already triggered on exchange.
            # Cancel broker TGT (it's still pending on exchange).
            # Check if broker SL already sold, to avoid double execution.
            if pos.broker_tgt_order_id:
                self.client.cancel_broker_tgt_order(pos.broker_tgt_order_id)
                pos.broker_tgt_order_id = ""

            broker_positions = self.client.get_positions()
            still_open = any(
                p.get("symbol") == pos.symbol and p.get("netQty", 0) != 0
                for p in broker_positions
            )
            if still_open:
                # Broker SL hasn't triggered yet — sell ourselves
                if pos.broker_sl_order_id:
                    self.client.cancel_broker_sl_order(pos.broker_sl_order_id)
                    pos.broker_sl_order_id = ""
                self.client.place_market_order(pos.symbol, pos.qty, -1)
            else:
                # Broker SL already executed — just clean up
                pos.broker_sl_order_id = ""

        elif action == "EXIT_TARGET":
            # TGT hit — broker LIMIT SELL may have already filled on exchange.
            # Cancel broker SL (it's still pending).
            if pos.broker_sl_order_id:
                self.client.cancel_broker_sl_order(pos.broker_sl_order_id)
                pos.broker_sl_order_id = ""

            broker_positions = self.client.get_positions()
            still_open = any(
                p.get("symbol") == pos.symbol and p.get("netQty", 0) != 0
                for p in broker_positions
            )
            if still_open:
                # Broker TGT hasn't filled yet — cancel it and sell at market
                if pos.broker_tgt_order_id:
                    self.client.cancel_broker_tgt_order(pos.broker_tgt_order_id)
                    pos.broker_tgt_order_id = ""
                self.client.place_market_order(pos.symbol, pos.qty, -1)
            else:
                # Broker TGT already filled at limit price — clean up
                pos.broker_tgt_order_id = ""

        else:
            # Trailing / timeout / force —
            # cancel BOTH broker orders, then sell at market
            self._cancel_broker_orders(pos)
            self.client.place_market_order(pos.symbol, pos.qty, -1)
        self.telegram.on_trade_exit(pos.symbol, pos.direction, pos.entry_price,
                                    pos.exit_price, pos.pnl, action, pos.minutes_held)
        self.trade_store.add_trade({
            "symbol": pos.symbol, "direction": pos.direction,
            "entry": pos.entry_price, "exit": pos.exit_price,
            "pnl": pos.pnl, "qty": pos.qty, "status": action,
            "strategy": pos.strategy, "score": pos.score,
            "minutes_held": round(pos.minutes_held, 1),
            "date": ist_now().strftime("%Y-%m-%d"),
            "time": ist_now().strftime("%H:%M:%S"),
        })
        if self.risk_manager.daily_pnl <= -TRADING.MAX_DAILY_LOSS:
            self.telegram.on_daily_loss_limit(self.risk_manager.daily_pnl, TRADING.MAX_DAILY_LOSS)

    # ━━━━━━━━━━━━━━ MANUAL ACTIONS ━━━━━━━━━━━━━━

    def manual_exit_position(self, position_id: str) -> Dict:
        """
        Manually exit a single open position by its ID.
        Returns: {"ok": True/False, "msg": "..."}
        """
        try:
            pos = self.risk_manager.positions.get(position_id)
            if not pos or pos.status != "OPEN":
                return {"ok": False, "msg": f"Position {position_id} not found or already closed"}

            # Get latest premium for PnL calculation
            ltp = self._get_premium(pos.symbol)
            if ltp:
                pos.current_premium = ltp

            # Mark as manual exit
            pos.status = "MANUAL_EXIT"
            pos.exit_price = pos.current_premium
            pos.exit_time = ist_now()

            # Cancel broker SL order first (prevent double execution)
            self._cancel_broker_sl(pos)

            # Place sell order on broker
            resp = self.client.place_market_order(pos.symbol, pos.qty, -1)
            self._log(f"🖐 MANUAL EXIT: {pos.symbol} | ₹{pos.exit_price:.2f} | Order: {resp}")

            # Close in risk manager
            self.risk_manager._close_position(pos)

            # Log + Telegram
            self.telegram.on_trade_exit(pos.symbol, pos.direction, pos.entry_price,
                                        pos.exit_price, pos.pnl, "MANUAL_EXIT", pos.minutes_held)
            self.trade_store.add_trade({
                "symbol": pos.symbol, "direction": pos.direction,
                "entry": pos.entry_price, "exit": pos.exit_price,
                "pnl": pos.pnl, "qty": pos.qty, "status": "MANUAL_EXIT",
                "strategy": pos.strategy, "score": pos.score,
                "minutes_held": round(pos.minutes_held, 1),
                "date": ist_now().strftime("%Y-%m-%d"),
                "time": ist_now().strftime("%H:%M:%S"),
            })

            e = "🟢" if pos.pnl >= 0 else "🔴"
            msg = f"{e} Manual exit {pos.symbol} | PnL: ₹{pos.pnl:,.0f}"
            self._log(msg)
            return {"ok": True, "msg": msg, "pnl": pos.pnl}

        except Exception as e:
            logger.error(f"Manual exit err: {e}", exc_info=True)
            return {"ok": False, "msg": f"Error: {e}"}

    def manual_exit_all(self) -> Dict:
        """Manually exit ALL open positions."""
        results = []
        open_ids = [p.id for p in self.risk_manager.positions.values() if p.status == "OPEN"]
        if not open_ids:
            return {"ok": True, "msg": "No open positions", "results": []}
        for pid in open_ids:
            r = self.manual_exit_position(pid)
            results.append(r)
        total_pnl = sum(r.get("pnl", 0) for r in results if r.get("ok"))
        return {"ok": True, "msg": f"Exited {len(open_ids)} position(s) | Total PnL: ₹{total_pnl:,.0f}",
                "results": results}

    def modify_position_sl(self, position_id: str, new_sl: float) -> Dict:
        """Modify the stop-loss of an open position."""
        try:
            pos = self.risk_manager.positions.get(position_id)
            if not pos or pos.status != "OPEN":
                return {"ok": False, "msg": "Position not found or closed"}
            if new_sl <= 0:
                return {"ok": False, "msg": "SL must be positive"}
            if new_sl >= pos.current_premium:
                return {"ok": False, "msg": f"SL ₹{new_sl:.2f} must be below current ₹{pos.current_premium:.2f}"}

            old_sl = pos.stop_loss
            pos.stop_loss = new_sl
            save_positions(self.risk_manager.positions)

            # Update broker SL order too
            if pos.broker_sl_order_id:
                ok = self.client.modify_broker_sl_order(pos.broker_sl_order_id, new_sl)
                if ok:
                    pos.broker_sl_price = new_sl
                    save_positions(self.risk_manager.positions)

            msg = f"✏️ SL modified: {pos.symbol} | ₹{old_sl:.2f} → ₹{new_sl:.2f}"
            self._log(msg)
            self.telegram._send(f"✏️ <b>SL Modified</b>\n{pos.symbol}\n₹{old_sl:.2f} → ₹{new_sl:.2f}")
            return {"ok": True, "msg": msg}
        except Exception as e:
            return {"ok": False, "msg": f"Error: {e}"}

    def modify_position_tgt(self, position_id: str, new_tgt: float) -> Dict:
        """Modify the target of an open position."""
        try:
            pos = self.risk_manager.positions.get(position_id)
            if not pos or pos.status != "OPEN":
                return {"ok": False, "msg": "Position not found or closed"}
            if new_tgt <= 0:
                return {"ok": False, "msg": "Target must be positive"}
            if new_tgt <= pos.entry_price:
                return {"ok": False, "msg": f"Target ₹{new_tgt:.2f} must be above entry ₹{pos.entry_price:.2f}"}

            old_tgt = pos.target
            pos.target = new_tgt
            save_positions(self.risk_manager.positions)

            # Update broker TGT order too
            if pos.broker_tgt_order_id:
                ok = self.client.modify_broker_tgt_order(pos.broker_tgt_order_id, new_tgt)
                if ok:
                    pos.broker_tgt_price = new_tgt
                    save_positions(self.risk_manager.positions)

            msg = f"✏️ TGT modified: {pos.symbol} | ₹{old_tgt:.2f} → ₹{new_tgt:.2f}"
            self._log(msg)
            self.telegram._send(f"✏️ <b>TGT Modified</b>\n{pos.symbol}\n₹{old_tgt:.2f} → ₹{new_tgt:.2f}")
            return {"ok": True, "msg": msg}
        except Exception as e:
            return {"ok": False, "msg": f"Error: {e}"}

    def get_open_positions_list(self) -> List[Dict]:
        """Get list of open positions with IDs for manual actions."""
        return [
            {"id": p.id, "symbol": p.symbol, "direction": p.direction,
             "entry": p.entry_price, "current": p.current_premium,
             "sl": p.stop_loss, "target": p.target,
             "pnl": p.pnl, "pnl_pct": p.pnl_pct, "qty": p.qty,
             "minutes_held": round(p.minutes_held, 1),
             "trailing_active": p.trailing_active, "strategy": p.strategy}
            for p in self.risk_manager.positions.values() if p.status == "OPEN"
        ]

    # ━━━━━━━━━━━━━━ DAILY REPORT ━━━━━━━━━━━━━━

    def _send_daily_report(self):
        stats = self.risk_manager.get_daily_stats()
        closed = [{"symbol": p.symbol, "direction": p.direction, "entry": p.entry_price,
                    "exit": p.exit_price, "pnl": p.pnl, "status": p.status,
                    "strategy": p.strategy} for p in self.risk_manager.closed_positions]
        self.telegram.send_daily_report(stats, closed)
        self._log("📊 Daily report → Telegram")

    def emergency_exit(self):
        self.risk_manager.activate_kill_switch()
        self.client.exit_all_positions()
        self.stop()
        self.telegram.on_kill_switch()
        self._log("🚨 EMERGENCY — All positions closed")

    def _build_pnl_history(self) -> Dict:
        """Build detailed P&L analytics for dashboard."""
        closed = self.risk_manager.closed_positions
        if not closed:
            return {"cumulative": [], "drawdown": [], "per_strategy": {}, "max_dd": 0, "peak": 0}

        # Cumulative P&L + drawdown
        cum = []
        running = 0
        peak = 0
        max_dd = 0
        dd_list = []
        for p in closed:
            running += p.pnl
            cum.append(round(running, 2))
            if running > peak:
                peak = running
            dd = peak - running
            if dd > max_dd:
                max_dd = dd
            dd_list.append(round(-dd, 2))

        # Per-strategy breakdown
        strats: Dict[str, Dict] = {}
        for p in closed:
            s = p.strategy
            if s not in strats:
                strats[s] = {"wins": 0, "losses": 0, "pnl": 0, "trades": 0,
                             "avg_rr": 0, "total_held": 0}
            strats[s]["trades"] += 1
            strats[s]["pnl"] += p.pnl
            strats[s]["total_held"] += p.minutes_held
            if p.pnl >= 0:
                strats[s]["wins"] += 1
            else:
                strats[s]["losses"] += 1

        for s in strats:
            t = strats[s]["trades"]
            strats[s]["win_rate"] = round(strats[s]["wins"] / t * 100, 1) if t > 0 else 0
            strats[s]["avg_held"] = round(strats[s]["total_held"] / t, 1) if t > 0 else 0

        return {
            "cumulative": cum,
            "drawdown": dd_list,
            "per_strategy": strats,
            "max_dd": round(max_dd, 2),
            "peak": round(peak, 2),
        }

    def _is_market_hours(self) -> bool:
        now = ist_now()
        if now.weekday() >= 5:
            return False
        oh, om = map(int, TRADING.ALGO_START_TIME.split(":"))
        ch, cm = map(int, TRADING.MARKET_CLOSE.split(":"))
        return (now.replace(hour=oh, minute=om, second=0) <= now <=
                now.replace(hour=ch, minute=cm, second=0))

    def get_dashboard_data(self) -> Dict:
        stats = self.risk_manager.get_daily_stats()
        oc = self.current_oc or self.strategy_engine.last_oc_analysis or {}
        return {
            "fyers_user_name": self.fyers_user_name,
            "nifty_ltp": self.current_nifty_ltp,
            "nifty_prev_close": self.prev_nifty_close,
            "regime": self.current_regime,
            "engine_status": self.engine_status,
            "is_running": self.is_running,
            "is_authenticated": self.client.is_authenticated,
            "is_paper_mode": self.client.is_paper_mode,
            "is_live_data": self.client._use_live_data,
            "last_signal": str(self.last_signal) if self.last_signal else "No signal yet",
            "oc": oc,
            "smc_zones": self.smc_engine.get_active_zones_summary(),
            "smc_zones_list": self.smc_engine.get_zones_for_dashboard(),
            "atm_data": self.atm_data,
            "sd_zones": self.sd_engine.get_zones_summary(),
            "sd_zones_list": self.sd_engine.get_zones_for_dashboard(),
            "open_positions": [
                {"id": p.id, "symbol": p.symbol, "direction": p.direction,
                 "entry": p.entry_price, "current": p.current_premium,
                 "sl": p.stop_loss, "target": p.target,
                 "pnl": p.pnl, "pnl_pct": p.pnl_pct, "qty": p.qty,
                 "minutes_held": p.minutes_held,
                 "trailing_active": p.trailing_active, "strategy": p.strategy}
                for p in self.risk_manager.positions.values() if p.status == "OPEN"
            ],
            "closed_positions": [
                {"symbol": p.symbol, "direction": p.direction,
                 "entry": p.entry_price, "exit": p.exit_price,
                 "pnl": p.pnl, "status": p.status,
                 "strategy": p.strategy, "minutes_held": p.minutes_held}
                for p in self.risk_manager.closed_positions
            ],
            "pnl_history": self._build_pnl_history(),
            "logs": self.logs[-60:],
            **stats,
        }
