from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from .config import IST
from .indicators import add_indicators, candle_window_today, normalize_candles
from .models import Signal


def _time_in_range(ts: pd.Timestamp, start_hhmm: str, end_hhmm: str) -> bool:
    d = ts.date()
    start = pd.Timestamp(f"{d} {start_hhmm}", tz=IST)
    end = pd.Timestamp(f"{d} {end_hhmm}", tz=IST)
    return start <= ts <= end


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


class NiftyMomentumStrategy:
    """
    Professional multi-strategy NIFTY option-buying scanner.

    The class name is retained for compatibility with the existing engine, but it now
    evaluates multiple institutional-style option-buying setups:

    1) Institutional liquidity trap / stop-hunt reversal
       - Detects bull traps and bear traps after a sweep of visible retail levels.
       - This is NOT manipulation; it is detection of false breakouts/liquidity sweeps.

    2) FII Liquidity Sweep Momentum
       - Detects visible stop-loss sweeps with acceptance beyond the level.
       - Trades continuation after premium expansion.

    3) Opening Range Breakout (ORB)
       - 9:15-9:30 range breakout with VWAP/RSI/body confirmation.

    4) Previous Day High/Low breakout
       - Institutional continuation through PDH/PDL.

    5) VWAP pullback continuation
       - Trend day pullback into VWAP and continuation.

    6) VWAP swing momentum
       - Original base strategy.

    Every entry still requires selected option-premium confirmation when the engine
    performs the final signal check.
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.s = config.get("strategy", {})

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    def _opening_range_levels(self, df: pd.DataFrame) -> Tuple[Optional[float], Optional[float], str]:
        opening = candle_window_today(
            df,
            self.s.get("first_range_start", "09:15"),
            self.s.get("first_range_end", "09:30"),
        )
        if opening.empty:
            return None, None, "opening range unavailable"
        high = float(opening["high"].max())
        low = float(opening["low"].min())
        return high, low, f"opening range {low:.2f}-{high:.2f}"

    def _previous_day_levels(self, df: pd.DataFrame) -> Tuple[Optional[float], Optional[float], Optional[float], str]:
        if df.empty:
            return None, None, None, "previous day levels unavailable"
        last_date = pd.Timestamp(df["datetime"].iloc[-1]).date()
        previous = df[df["datetime"].dt.date < last_date]
        if previous.empty:
            return None, None, None, "previous day levels unavailable"
        prev_date = previous["datetime"].dt.date.max()
        prev_day = previous[previous["datetime"].dt.date == prev_date]
        if prev_day.empty:
            return None, None, None, "previous day levels unavailable"
        pdh = float(prev_day["high"].max())
        pdl = float(prev_day["low"].min())
        pdc = float(prev_day["close"].iloc[-1])
        return pdh, pdl, pdc, f"PDH={pdh:.2f}, PDL={pdl:.2f}, PDC={pdc:.2f}"

    def _option_confirmation(self, option_candles: Optional[pd.DataFrame]) -> Tuple[bool, str]:
        require = bool(self.s.get("require_option_confirmation", True))
        if option_candles is None or len(option_candles) < 2:
            if require:
                return False, "option confirmation missing"
            return True, "option confirmation skipped"

        opt = normalize_candles(option_candles)
        if len(opt) < 2:
            if require:
                return False, "not enough option candles"
            return True, "option confirmation skipped"

        last = opt.iloc[-1]
        prev_high = float(opt["high"].shift(1).iloc[-1])
        prev_close = float(opt["close"].shift(1).iloc[-1])
        if float(last["close"]) > prev_high and float(last["close"]) > prev_close:
            return True, f"option premium breakout: close {last['close']:.2f} > prev high {prev_high:.2f}"
        return False, f"option premium weak: close {last['close']:.2f} <= prev high {prev_high:.2f}"

    @staticmethod
    def _candle_stats(row: pd.Series) -> Dict[str, float]:
        o = float(row["open"])
        h = float(row["high"])
        l = float(row["low"])
        c = float(row["close"])
        rng = max(h - l, 0.01)
        body = max(abs(c - o), 0.01)
        upper_wick = max(h - max(o, c), 0.0)
        lower_wick = max(min(o, c) - l, 0.0)
        return {
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "range": rng,
            "body": body,
            "body_pct": body / rng,
            "upper_wick": upper_wick,
            "lower_wick": lower_wick,
            "upper_wick_to_body": upper_wick / body,
            "lower_wick_to_body": lower_wick / body,
            "bullish": 1.0 if c > o else 0.0,
            "bearish": 1.0 if c < o else 0.0,
        }

    def _make_signal(
        self,
        direction: str,
        strategy_name: str,
        score: float,
        reasons: List[str],
        ts: pd.Timestamp,
        spot: float,
    ) -> Signal:
        return Signal(
            direction=direction,  # type: ignore[arg-type]
            strength=min(max(score / 10.0, 0.0), 1.0),
            score=float(score),
            strategy_name=strategy_name,
            reason=[f"STRATEGY={strategy_name}", f"score={score:.1f}/10"] + reasons,
            timestamp=str(ts),
            spot=float(spot),
        )

    # ------------------------------------------------------------------
    # Strategy modules
    # ------------------------------------------------------------------

    def _institutional_trap_candidates(
        self,
        df: pd.DataFrame,
        option_ok: bool,
        common: Dict[str, Any],
    ) -> List[Signal]:
        """Detect false breakout / liquidity sweep reversals.

        This is the ethical version of a "retail trap" strategy: we detect where stops
        are likely swept and trade only after price reclaims the level.
        """
        if not bool(self.s.get("enable_institutional_trap", True)) or not option_ok:
            return []

        last = common["last"]
        prev = common["prev"]
        ts = common["ts"]
        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        prev_rsi = _safe_float(prev.get("rsi"), rsi_val)
        c = common["candle"]
        option_reason = common["option_reason"]

        sweep_buffer = float(self.s.get("trap_sweep_buffer_points", 5))
        reclaim_buffer = float(self.s.get("trap_reclaim_buffer_points", 2))
        wick_ratio = float(self.s.get("trap_min_wick_to_body", 1.0))
        min_score = float(self.s.get("trap_min_score", 7.0))

        lower_levels: List[Tuple[str, float]] = [("prev swing low", common["prev_swing_low"])]
        upper_levels: List[Tuple[str, float]] = [("prev swing high", common["prev_swing_high"])]
        if common.get("or_low") is not None:
            lower_levels.append(("opening range low", common["or_low"]))
        if common.get("or_high") is not None:
            upper_levels.append(("opening range high", common["or_high"]))
        if common.get("pdl") is not None:
            lower_levels.append(("previous day low", common["pdl"]))
        if common.get("pdh") is not None:
            upper_levels.append(("previous day high", common["pdh"]))

        signals: List[Signal] = []

        # Bear trap -> CE: price sweeps below support, closes back above it.
        for level_name, level in lower_levels:
            swept = c["low"] <= level - sweep_buffer
            reclaimed = close >= level + reclaim_buffer
            if not (swept and reclaimed):
                continue
            score = 3.0  # sweep + reclaim is the core edge
            details = [
                f"bear-trap sweep: low {c['low']:.2f} below {level_name} {level:.2f}, close reclaimed {close:.2f}",
                option_reason,
            ]
            if c["bullish"]:
                score += 1.0; details.append("bullish reclaim candle")
            if c["lower_wick_to_body"] >= wick_ratio:
                score += 1.0; details.append(f"long lower wick {c['lower_wick_to_body']:.1f}x body")
            if close > float(prev["close"]):
                score += 1.0; details.append("close recovered above previous candle close")
            if rsi_val >= float(self.s.get("trap_ce_rsi_min", 45)) and rsi_val >= prev_rsi:
                score += 1.0; details.append(f"RSI recovery {prev_rsi:.1f}->{rsi_val:.1f}")
            if close > vwap:
                score += 1.0; details.append("reclaimed VWAP")
            if option_ok:
                score += 2.0
            if score >= min_score:
                signals.append(self._make_signal("CE", "Institutional Bear Trap Reversal", score, details, ts, close))

        # Bull trap -> PE: price sweeps above resistance, closes back below it.
        for level_name, level in upper_levels:
            swept = c["high"] >= level + sweep_buffer
            rejected = close <= level - reclaim_buffer
            if not (swept and rejected):
                continue
            score = 3.0
            details = [
                f"bull-trap sweep: high {c['high']:.2f} above {level_name} {level:.2f}, close rejected {close:.2f}",
                option_reason,
            ]
            if c["bearish"]:
                score += 1.0; details.append("bearish rejection candle")
            if c["upper_wick_to_body"] >= wick_ratio:
                score += 1.0; details.append(f"long upper wick {c['upper_wick_to_body']:.1f}x body")
            if close < float(prev["close"]):
                score += 1.0; details.append("close lost previous candle close")
            if rsi_val <= float(self.s.get("trap_pe_rsi_max", 55)) and rsi_val <= prev_rsi:
                score += 1.0; details.append(f"RSI rejection {prev_rsi:.1f}->{rsi_val:.1f}")
            if close < vwap:
                score += 1.0; details.append("lost VWAP")
            if option_ok:
                score += 2.0
            if score >= min_score:
                signals.append(self._make_signal("PE", "Institutional Bull Trap Reversal", score, details, ts, close))

        return signals

    def _liquidity_sweep_momentum_candidates(self, option_ok: bool, common: Dict[str, Any]) -> List[Signal]:
        """FII-style liquidity sweep acceptance momentum.

        This is the continuation counterpart to the trap strategy. It looks for a
        sweep of obvious retail stop-loss zones and then acceptance beyond the level
        instead of immediate rejection/reclaim.
        """
        if not bool(self.s.get("enable_liquidity_sweep_momentum", True)) or not option_ok:
            return []

        ts = common["ts"]
        morning_ok = _time_in_range(ts, self.s.get("lsm_morning_start", "09:35"), self.s.get("lsm_morning_end", "11:15"))
        afternoon_ok = _time_in_range(ts, self.s.get("lsm_afternoon_start", "13:30"), self.s.get("lsm_afternoon_end", "14:30"))
        if not (morning_ok or afternoon_ok):
            return []

        df = common["df"]
        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        c = common["candle"]
        option_reason = common["option_reason"]
        sweep_buffer = float(self.s.get("lsm_sweep_buffer_points", 7))
        acceptance_buffer = float(self.s.get("lsm_acceptance_buffer_points", 3))
        min_body_pct = float(self.s.get("lsm_min_body_pct", 0.55))
        range_mult = float(self.s.get("lsm_range_expansion_multiplier", 1.2))
        min_score = float(self.s.get("lsm_min_score", 7.5))

        # Average range excluding current candle.
        prev_ranges = (df["high"] - df["low"]).tail(11).iloc[:-1]
        avg_range = float(prev_ranges.mean()) if len(prev_ranges) else c["range"]
        range_expanded = c["range"] >= max(avg_range * range_mult, 0.01)

        # First-hour liquidity levels.
        first_hour = candle_window_today(df, "09:15", "10:15")
        fh_high = float(first_hour["high"].max()) if not first_hour.empty else None
        fh_low = float(first_hour["low"].min()) if not first_hour.empty else None

        # Round-number liquidity. Use nearest 50 and 100 bands around current price.
        def round_levels(price: float) -> List[Tuple[str, float]]:
            levels: List[Tuple[str, float]] = []
            for step in (50, 100):
                base = round(price / step) * step
                for k in (-1, 0, 1):
                    levels.append((f"round {step}", float(base + k * step)))
            return levels

        upper_levels: List[Tuple[str, float]] = [("prev swing high", common["prev_swing_high"])]
        lower_levels: List[Tuple[str, float]] = [("prev swing low", common["prev_swing_low"])]
        if common.get("or_high") is not None:
            upper_levels.append(("opening range high", common["or_high"]))
        if common.get("or_low") is not None:
            lower_levels.append(("opening range low", common["or_low"]))
        if common.get("pdh") is not None:
            upper_levels.append(("previous day high", common["pdh"]))
        if common.get("pdl") is not None:
            lower_levels.append(("previous day low", common["pdl"]))
        if fh_high is not None:
            upper_levels.append(("first hour high", fh_high))
        if fh_low is not None:
            lower_levels.append(("first hour low", fh_low))

        max_level_distance = float(self.s.get("lsm_max_level_distance_points", 25))
        close_location_req = float(self.s.get("lsm_close_location_pct", 0.70))
        close_location = (close - c["low"]) / max(c["range"], 0.01)

        for name, level in round_levels(close):
            # Round levels are only meaningful when they are near the active sweep zone.
            # For CE, the round level must be near the candle high.
            # For PE, the round level must be near the candle low.
            if 0 <= c["high"] - level <= max_level_distance:
                upper_levels.append((name, level))
            if 0 <= level - c["low"] <= max_level_distance:
                lower_levels.append((name, level))

        # De-duplicate near-identical levels to avoid repeated candidates.
        def dedupe(levels: List[Tuple[str, float]]) -> List[Tuple[str, float]]:
            out: List[Tuple[str, float]] = []
            for name, level in sorted(levels, key=lambda x: x[1]):
                if not any(abs(level - old_level) < 1.0 for _, old_level in out):
                    out.append((name, level))
            return out

        upper_levels = dedupe(upper_levels)
        lower_levels = dedupe(lower_levels)
        # Critical fix: choose active sweep levels near the actual sweep edge, not stale/far levels.
        # This prevents PDH 24134 or round 24000 from being used when candle high is 24216.
        upper_levels = sorted(
            [(name, level) for name, level in upper_levels if 0 <= c["high"] - level <= max_level_distance],
            key=lambda x: abs(c["high"] - x[1]),
        )
        lower_levels = sorted(
            [(name, level) for name, level in lower_levels if 0 <= level - c["low"] <= max_level_distance],
            key=lambda x: abs(x[1] - c["low"]),
        )
        signals: List[Signal] = []

        # CE: sweep above active visible SL zone and accept above it.
        for level_name, level in upper_levels:
            distance = c["high"] - level
            swept = c["high"] >= level + sweep_buffer
            accepted = close >= level + acceptance_buffer
            if not (swept and accepted):
                continue
            if close_location < close_location_req:
                continue
            score = 0.0
            details = [
                f"bullish liquidity sweep accepted: high {c['high']:.2f} swept active {level_name} {level:.2f} (distance {distance:.1f}), close accepted {close:.2f}",
                option_reason,
            ]
            score += 2.0  # sweep
            score += 2.0  # acceptance
            if close > vwap:
                score += 1.0; details.append("VWAP bullish alignment")
            if c["body_pct"] >= min_body_pct and c["bullish"]:
                score += 1.0; details.append(f"strong bullish body {c['body_pct']:.0%}")
            if close_location >= close_location_req:
                score += 1.0; details.append(f"bullish close location {close_location:.0%}")
            if range_expanded:
                score += 1.0; details.append(f"range expansion {c['range']:.1f} > avg {avg_range:.1f}x{range_mult:.1f}")
            if rsi_val >= float(self.s.get("lsm_rsi_ce_min", 58)):
                score += 1.0; details.append(f"RSI momentum {rsi_val:.1f}")
            if option_ok:
                score += 2.0
            if score >= min_score:
                signals.append(self._make_signal("CE", "FII Liquidity Sweep Momentum", score, details, ts, close))

        # PE: sweep below active visible SL zone and accept below it.
        for level_name, level in lower_levels:
            distance = level - c["low"]
            swept = c["low"] <= level - sweep_buffer
            accepted = close <= level - acceptance_buffer
            if not (swept and accepted):
                continue
            if close_location > (1 - close_location_req):
                continue
            score = 0.0
            details = [
                f"bearish liquidity sweep accepted: low {c['low']:.2f} swept active {level_name} {level:.2f} (distance {distance:.1f}), close accepted {close:.2f}",
                option_reason,
            ]
            score += 2.0
            score += 2.0
            if close < vwap:
                score += 1.0; details.append("VWAP bearish alignment")
            if c["body_pct"] >= min_body_pct and c["bearish"]:
                score += 1.0; details.append(f"strong bearish body {c['body_pct']:.0%}")
            if close_location <= (1 - close_location_req):
                score += 1.0; details.append(f"bearish close location {close_location:.0%}")
            if range_expanded:
                score += 1.0; details.append(f"range expansion {c['range']:.1f} > avg {avg_range:.1f}x{range_mult:.1f}")
            if rsi_val <= float(self.s.get("lsm_rsi_pe_max", 42)):
                score += 1.0; details.append(f"RSI momentum {rsi_val:.1f}")
            if option_ok:
                score += 2.0
            if score >= min_score:
                signals.append(self._make_signal("PE", "FII Liquidity Sweep Momentum", score, details, ts, close))

        return signals

    def _zone_reaction_candidates(self, option_ok: bool, common: Dict[str, Any]) -> List[Signal]:
        """Smart Money Zone Reaction strategy.

        Trades only around best levels: recent range edge + rejection evidence +
        confluence with major levels or repeated wick rejection. It is designed to
        detect the support/resistance zones a discretionary trader would mark.
        """
        if not bool(self.s.get("enable_zone_reaction", True)) or not option_ok:
            return []

        df = common["df"]
        lookback = int(self.s.get("zone_lookback_candles", 12))
        if len(df) < lookback + 3:
            return []

        recent = df.iloc[-lookback - 1:-1].copy()
        if recent.empty:
            return []

        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        prev = common["prev"]
        c = common["candle"]
        ts = common["ts"]
        option_reason = common["option_reason"]
        buffer = float(self.s.get("zone_buffer_points", 12))
        micro = float(self.s.get("zone_micro_break_buffer_points", 2))
        wick_ratio = float(self.s.get("zone_wick_to_body_ratio", 1.2))
        min_rejections = int(self.s.get("zone_min_rejection_wicks", 2))
        min_score = float(self.s.get("zone_min_score", 8.0))
        continuation_min_score = float(self.s.get("zone_continuation_min_score", 7.5))
        max_dist = float(self.s.get("zone_max_distance_to_major_points", 25))
        min_confluence = int(self.s.get("zone_min_confluence", 1))

        supply = float(recent["high"].max())
        demand = float(recent["low"].min())
        micro_support = float(recent.tail(3)["low"].min())
        micro_resistance = float(recent.tail(3)["high"].max())

        def stats_for_row(row: pd.Series) -> Dict[str, float]:
            return self._candle_stats(row)

        upper_rejections = 0
        lower_rejections = 0
        for _, row in recent.iterrows():
            st = stats_for_row(row)
            if st["high"] >= supply - buffer and st["close"] < supply - micro and st["upper_wick_to_body"] >= wick_ratio:
                upper_rejections += 1
            if st["low"] <= demand + buffer and st["close"] > demand + micro and st["lower_wick_to_body"] >= wick_ratio:
                lower_rejections += 1

        major_upper: List[Tuple[str, float]] = [("prev swing high", common["prev_swing_high"])]
        major_lower: List[Tuple[str, float]] = [("prev swing low", common["prev_swing_low"])]
        if common.get("or_high") is not None:
            major_upper.append(("opening range high", common["or_high"]))
        if common.get("or_low") is not None:
            major_lower.append(("opening range low", common["or_low"]))
        if common.get("pdh") is not None:
            major_upper.append(("previous day high", common["pdh"]))
        if common.get("pdl") is not None:
            major_lower.append(("previous day low", common["pdl"]))

        first_hour = candle_window_today(df, "09:15", "10:15")
        if not first_hour.empty:
            major_upper.append(("first hour high", float(first_hour["high"].max())))
            major_lower.append(("first hour low", float(first_hour["low"].min())))

        for step in (50, 100):
            base_supply = round(supply / step) * step
            base_demand = round(demand / step) * step
            for k in (-1, 0, 1):
                major_upper.append((f"round {step}", float(base_supply + k * step)))
                major_lower.append((f"round {step}", float(base_demand + k * step)))

        supply_confluence = [(name, float(level)) for name, level in major_upper if abs(float(level) - supply) <= max_dist]
        demand_confluence = [(name, float(level)) for name, level in major_lower if abs(float(level) - demand) <= max_dist]
        supply_best = len(supply_confluence) >= min_confluence or upper_rejections >= max(min_rejections + 1, 3)
        demand_best = len(demand_confluence) >= min_confluence or lower_rejections >= max(min_rejections + 1, 3)

        signals: List[Signal] = []

        near_supply = c["high"] >= supply - buffer
        failed_supply = close < supply - micro
        broke_micro_support = close < micro_support - micro or close < float(prev["low"]) - micro
        if bool(self.s.get("enable_supply_demand_reversal", True)) and supply_best and near_supply and failed_supply and broke_micro_support:
            score = 0.0
            details = [
                f"supply zone rejection: zone high {supply:.2f}, close {close:.2f}, upper rejections {upper_rejections}",
                "confluence: " + ", ".join([f"{n} {l:.2f}" for n, l in supply_confluence[:4]]),
                option_reason,
            ]
            score += 2.0
            if upper_rejections >= min_rejections: score += 2.0; details.append(f"{upper_rejections} upper-wick rejections")
            if c["upper_wick_to_body"] >= wick_ratio: score += 1.0; details.append(f"current upper wick {c['upper_wick_to_body']:.1f}x body")
            if failed_supply: score += 1.0; details.append("failed close above supply")
            if broke_micro_support: score += 1.0; details.append(f"micro support broken {micro_support:.2f}")
            if close < vwap: score += 1.0; details.append("below/lost VWAP")
            if option_ok: score += 2.0
            if score >= min_score:
                signals.append(self._make_signal("PE", "Smart Money Supply Rejection", score, details, ts, close))

        near_demand = c["low"] <= demand + buffer
        failed_demand = close > demand + micro
        broke_micro_resistance = close > micro_resistance + micro or close > float(prev["high"]) + micro
        if bool(self.s.get("enable_supply_demand_reversal", True)) and demand_best and near_demand and failed_demand and broke_micro_resistance:
            score = 0.0
            details = [
                f"demand zone reversal: zone low {demand:.2f}, close {close:.2f}, lower rejections {lower_rejections}",
                "confluence: " + ", ".join([f"{n} {l:.2f}" for n, l in demand_confluence[:4]]),
                option_reason,
            ]
            score += 2.0
            if lower_rejections >= min_rejections: score += 2.0; details.append(f"{lower_rejections} lower-wick rejections")
            if c["lower_wick_to_body"] >= wick_ratio: score += 1.0; details.append(f"current lower wick {c['lower_wick_to_body']:.1f}x body")
            if failed_demand: score += 1.0; details.append("failed close below demand")
            if broke_micro_resistance: score += 1.0; details.append(f"micro resistance broken {micro_resistance:.2f}")
            if close > vwap: score += 1.0; details.append("above/reclaimed VWAP")
            if option_ok: score += 2.0
            if score >= min_score:
                signals.append(self._make_signal("CE", "Smart Money Demand Reversal", score, details, ts, close))

        if bool(self.s.get("enable_hl_lh_continuation", True)):
            older = df.iloc[-(lookback * 2 + 1):-lookback - 1] if len(df) >= lookback * 2 + 2 else pd.DataFrame()
            prior_low = float(older["low"].min()) if not older.empty else demand
            current_pullback_low = float(recent.tail(max(3, lookback // 3))["low"].min())
            higher_low = current_pullback_low > prior_low + micro
            near_quality_demand = abs(current_pullback_low - demand) <= buffer or abs(close - vwap) <= buffer
            if higher_low and near_quality_demand and close > float(prev["high"]) + micro and close >= vwap and rsi_val >= 50:
                score = 0.0
                details = [f"higher-low continuation: prior low {prior_low:.2f}, higher low {current_pullback_low:.2f}", option_reason]
                score += 2.0
                score += 1.0; details.append("previous candle high broken")
                score += 2.0; details.append("above/reclaiming VWAP")
                if rsi_val >= 50: score += 1.0; details.append(f"RSI {rsi_val:.1f} > 50")
                if demand_best: score += 1.0; details.append("quality demand context")
                if option_ok: score += 2.0
                if score >= continuation_min_score:
                    signals.append(self._make_signal("CE", "Higher-Low Continuation", score, details, ts, close))

            prior_high = float(older["high"].max()) if not older.empty else supply
            current_pullback_high = float(recent.tail(max(3, lookback // 3))["high"].max())
            lower_high = current_pullback_high < prior_high - micro
            near_quality_supply = abs(current_pullback_high - supply) <= buffer or abs(close - vwap) <= buffer
            if lower_high and near_quality_supply and close < float(prev["low"]) - micro and close <= vwap and rsi_val <= 50:
                score = 0.0
                details = [f"lower-high continuation: prior high {prior_high:.2f}, lower high {current_pullback_high:.2f}", option_reason]
                score += 2.0
                score += 1.0; details.append("previous candle low broken")
                score += 2.0; details.append("below/losing VWAP")
                if rsi_val <= 50: score += 1.0; details.append(f"RSI {rsi_val:.1f} < 50")
                if supply_best: score += 1.0; details.append("quality supply context")
                if option_ok: score += 2.0
                if score >= continuation_min_score:
                    signals.append(self._make_signal("PE", "Lower-High Continuation", score, details, ts, close))

        return signals

    def _orb_candidates(self, option_ok: bool, common: Dict[str, Any]) -> List[Signal]:
        if not bool(self.s.get("enable_orb", True)) or not option_ok:
            return []
        if bool(self.s.get("orb_once_per_day", True)):
            try:
                from .storage import strategy_used_today
                if strategy_used_today("ORB"):
                    return []
            except Exception:
                pass
        ts = common["ts"]
        if not _time_in_range(ts, self.s.get("orb_start_time", "09:30"), self.s.get("orb_end_time", "10:45")):
            return []
        or_high, or_low = common.get("or_high"), common.get("or_low")
        if or_high is None or or_low is None:
            return []
        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        c = common["candle"]
        ts = common["ts"]
        option_reason = common["option_reason"]
        breakout_buffer = float(self.s.get("orb_breakout_buffer_points", 3))
        min_range = float(self.s.get("orb_min_range_points", 20))
        max_range = float(self.s.get("orb_max_range_points", 180))
        min_body_pct = float(self.s.get("breakout_min_body_pct", 0.45))
        rng = float(or_high - or_low)
        range_ok = min_range <= rng <= max_range

        signals: List[Signal] = []
        if close > or_high + breakout_buffer:
            score = 2.0
            details = [f"ORB upside break: close {close:.2f} > OR high {or_high:.2f}", option_reason]
            if close > vwap: score += 2.0; details.append("above VWAP")
            if rsi_val >= 52: score += 1.0; details.append(f"RSI bullish {rsi_val:.1f}")
            if c["body_pct"] >= min_body_pct and c["bullish"]: score += 1.0; details.append("strong bullish breakout body")
            if range_ok: score += 1.0; details.append(f"opening range tradable width {rng:.1f} pts")
            if option_ok: score += 2.0
            if score >= float(self.s.get("multi_strategy_min_score", 7.0)):
                signals.append(self._make_signal("CE", "Opening Range Breakout", score, details, ts, close))

        if close < or_low - breakout_buffer:
            score = 2.0
            details = [f"ORB downside break: close {close:.2f} < OR low {or_low:.2f}", option_reason]
            if close < vwap: score += 2.0; details.append("below VWAP")
            if rsi_val <= 48: score += 1.0; details.append(f"RSI bearish {rsi_val:.1f}")
            if c["body_pct"] >= min_body_pct and c["bearish"]: score += 1.0; details.append("strong bearish breakout body")
            if range_ok: score += 1.0; details.append(f"opening range tradable width {rng:.1f} pts")
            if option_ok: score += 2.0
            if score >= float(self.s.get("multi_strategy_min_score", 7.0)):
                signals.append(self._make_signal("PE", "Opening Range Breakdown", score, details, ts, close))
        return signals

    def _pdh_pdl_candidates(self, option_ok: bool, common: Dict[str, Any]) -> List[Signal]:
        if not bool(self.s.get("enable_pdh_pdl", True)) or not option_ok:
            return []
        pdh, pdl = common.get("pdh"), common.get("pdl")
        if pdh is None or pdl is None:
            return []
        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        prev = common.get("prev")
        prev_close = float(prev["close"]) if prev is not None else close
        c = common["candle"]
        ts = common["ts"]
        option_reason = common["option_reason"]
        buffer = float(self.s.get("pdh_pdl_breakout_buffer_points", 5))
        max_distance = float(self.s.get("pdh_pdl_max_breakout_distance_points", 35))
        min_body_pct = float(self.s.get("breakout_min_body_pct", 0.45))
        require_or_break = bool(self.s.get("pdh_pdl_require_opening_range_break", True))
        or_high, or_low = common.get("or_high"), common.get("or_low")
        signals: List[Signal] = []

        # CE: PDH breakout must be a FRESH breakout near PDH, not a stale level far below price.
        if close > pdh + buffer:
            distance = close - pdh
            fresh_interaction = prev_close <= pdh + max_distance or c["low"] <= pdh + max_distance
            if distance <= max_distance and fresh_interaction:
                if not (require_or_break and or_high is not None and close <= float(or_high)):
                    score = 2.0
                    details = [
                        f"fresh PDH breakout: close {close:.2f} > PDH {pdh:.2f} by {distance:.1f} pts",
                        option_reason,
                    ]
                    if require_or_break and or_high is not None:
                        details.append(f"opening range high cleared {or_high:.2f}")
                    if close > vwap: score += 2.0; details.append("above VWAP")
                    if rsi_val >= 55: score += 1.0; details.append(f"RSI momentum {rsi_val:.1f}")
                    if c["body_pct"] >= min_body_pct and c["bullish"]: score += 1.0; details.append("strong breakout candle")
                    if option_ok: score += 2.0
                    if score >= float(self.s.get("multi_strategy_min_score", 7.0)):
                        signals.append(self._make_signal("CE", "Previous Day High Breakout", score, details, ts, close))

        # PE: PDL breakdown must be a FRESH breakdown near PDL, not a stale level far above price.
        if close < pdl - buffer:
            distance = pdl - close
            fresh_interaction = prev_close >= pdl - max_distance or c["high"] >= pdl - max_distance
            if distance <= max_distance and fresh_interaction:
                if not (require_or_break and or_low is not None and close >= float(or_low)):
                    score = 2.0
                    details = [
                        f"fresh PDL breakdown: close {close:.2f} < PDL {pdl:.2f} by {distance:.1f} pts",
                        option_reason,
                    ]
                    if require_or_break and or_low is not None:
                        details.append(f"opening range low cleared {or_low:.2f}")
                    if close < vwap: score += 2.0; details.append("below VWAP")
                    if rsi_val <= 45: score += 1.0; details.append(f"RSI momentum {rsi_val:.1f}")
                    if c["body_pct"] >= min_body_pct and c["bearish"]: score += 1.0; details.append("strong breakdown candle")
                    if option_ok: score += 2.0
                    if score >= float(self.s.get("multi_strategy_min_score", 7.0)):
                        signals.append(self._make_signal("PE", "Previous Day Low Breakdown", score, details, ts, close))
        return signals

    def _pullback_candidates(self, option_ok: bool, common: Dict[str, Any]) -> List[Signal]:
        if not bool(self.s.get("enable_pullback", True)) or not option_ok:
            return []
        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        prev = common["prev"]
        c = common["candle"]
        ts = common["ts"]
        option_reason = common["option_reason"]
        buffer = float(self.s.get("pullback_vwap_buffer_points", 12))
        signals: List[Signal] = []

        touched_vwap_from_above = c["low"] <= vwap + buffer and close > vwap
        if touched_vwap_from_above and close > float(prev["high"]):
            score = 2.0
            details = [f"VWAP pullback continuation CE: low near VWAP {vwap:.2f}, close {close:.2f} broke prev high", option_reason]
            if c["bullish"]: score += 1.0; details.append("bullish continuation candle")
            if 50 <= rsi_val <= 70: score += 1.0; details.append(f"RSI trend continuation {rsi_val:.1f}")
            if close > common["prev_swing_high"] or close > float(prev["high"]): score += 1.0; details.append("micro swing reclaim")
            if option_ok: score += 2.0
            if score >= float(self.s.get("pullback_min_score", 7.5)):
                signals.append(self._make_signal("CE", "VWAP Pullback Continuation", score, details, ts, close))

        touched_vwap_from_below = c["high"] >= vwap - buffer and close < vwap
        if touched_vwap_from_below and close < float(prev["low"]):
            score = 2.0
            details = [f"VWAP pullback continuation PE: high near VWAP {vwap:.2f}, close {close:.2f} broke prev low", option_reason]
            if c["bearish"]: score += 1.0; details.append("bearish continuation candle")
            if 30 <= rsi_val <= 50: score += 1.0; details.append(f"RSI trend continuation {rsi_val:.1f}")
            if close < common["prev_swing_low"] or close < float(prev["low"]): score += 1.0; details.append("micro swing rejection")
            if option_ok: score += 2.0
            if score >= float(self.s.get("pullback_min_score", 7.5)):
                signals.append(self._make_signal("PE", "VWAP Pullback Continuation", score, details, ts, close))
        return signals

    def _vwap_momentum_candidates(self, option_ok: bool, common: Dict[str, Any]) -> List[Signal]:
        if not bool(self.s.get("enable_vwap_momentum", True)) or not option_ok:
            return []
        close = common["close"]
        vwap = common["vwap"]
        rsi_val = common["rsi"]
        prev_swing_high = common["prev_swing_high"]
        prev_swing_low = common["prev_swing_low"]
        ts = common["ts"]
        option_reason = common["option_reason"]
        signals: List[Signal] = []

        # Keep the original noise filters for pure momentum only.
        opening_ok = True
        opening_reason = common["opening_reason"]
        if self.s.get("avoid_inside_opening_range", True):
            or_high, or_low = common.get("or_high"), common.get("or_low")
            if or_low is not None and or_high is not None and or_low < close < or_high:
                opening_ok = False

        vwap_chop = False
        if self.s.get("avoid_vwap_chop", True):
            buffer_points = float(self.s.get("vwap_chop_buffer_points", 8))
            vwap_chop = abs(close - vwap) < buffer_points

        if opening_ok and not vwap_chop and close > vwap and close > prev_swing_high and rsi_val >= float(self.s.get("rsi_buy_ce", 55)):
            score = 8.0 if option_ok else 6.0
            details = [
                "CE setup: VWAP + swing breakout + RSI momentum",
                opening_reason,
                option_reason,
            ]
            signals.append(self._make_signal("CE", "VWAP Swing Momentum", score, details, ts, close))

        if opening_ok and not vwap_chop and close < vwap and close < prev_swing_low and rsi_val <= float(self.s.get("rsi_buy_pe", 45)):
            score = 8.0 if option_ok else 6.0
            details = [
                "PE setup: VWAP + swing breakdown + RSI momentum",
                opening_reason,
                option_reason,
            ]
            signals.append(self._make_signal("PE", "VWAP Swing Momentum", score, details, ts, close))
        return signals

    # ------------------------------------------------------------------
    # Public evaluation
    # ------------------------------------------------------------------

    def evaluate(
        self,
        underlying_candles: pd.DataFrame,
        option_candles: Optional[pd.DataFrame] = None,
        require_option_confirmation: Optional[bool] = None,
    ) -> Signal:
        if underlying_candles is None or underlying_candles.empty:
            return Signal(direction="NONE", reason=["no underlying candles"])

        original_require = self.s.get("require_option_confirmation", True)
        if require_option_confirmation is not None:
            self.s["require_option_confirmation"] = require_option_confirmation

        try:
            df = add_indicators(
                underlying_candles,
                rsi_period=int(self.s.get("rsi_period", 14)),
                swing_lookback=int(self.s.get("swing_lookback", 5)),
            )
            if len(df) < max(20, int(self.s.get("rsi_period", 14)) + 2):
                return Signal(direction="NONE", reason=["not enough candles for RSI/swing"])

            last = df.iloc[-1]
            prev = df.iloc[-2]
            ts = pd.Timestamp(last["datetime"])
            close = float(last["close"])
            vwap = float(last["vwap"])
            rsi_val = float(last["rsi"])
            prev_swing_high = float(last["prev_swing_high"])
            prev_swing_low = float(last["prev_swing_low"])
            candle = self._candle_stats(last)

            base_reasons: List[str] = [
                f"spot={close:.2f}",
                f"vwap={vwap:.2f}",
                f"rsi={rsi_val:.1f}",
                f"prev swing high={prev_swing_high:.2f}",
                f"prev swing low={prev_swing_low:.2f}",
            ]

            # Entry time window.
            if not _time_in_range(ts, self.s.get("start_time", "09:30"), self.s.get("no_new_entry_after", "14:30")):
                return Signal(
                    direction="NONE",
                    reason=base_reasons + ["outside new-entry time window"],
                    timestamp=str(ts),
                    spot=close,
                )

            or_high, or_low, opening_reason = self._opening_range_levels(df)
            pdh, pdl, pdc, pd_reason = self._previous_day_levels(df)
            option_ok, option_reason = self._option_confirmation(option_candles)

            common: Dict[str, Any] = {
                "df": df,
                "last": last,
                "prev": prev,
                "ts": ts,
                "close": close,
                "vwap": vwap,
                "rsi": rsi_val,
                "prev_swing_high": prev_swing_high,
                "prev_swing_low": prev_swing_low,
                "candle": candle,
                "or_high": or_high,
                "or_low": or_low,
                "pdh": pdh,
                "pdl": pdl,
                "pdc": pdc,
                "opening_reason": opening_reason,
                "pd_reason": pd_reason,
                "option_reason": option_reason,
            }

            candidates: List[Signal] = []
            # Priority is handled by score first; traps are checked before acceptance momentum.
            candidates.extend(self._institutional_trap_candidates(df, option_ok, common))
            candidates.extend(self._liquidity_sweep_momentum_candidates(option_ok, common))
            candidates.extend(self._zone_reaction_candidates(option_ok, common))
            candidates.extend(self._orb_candidates(option_ok, common))
            candidates.extend(self._pdh_pdl_candidates(option_ok, common))
            candidates.extend(self._pullback_candidates(option_ok, common))
            candidates.extend(self._vwap_momentum_candidates(option_ok, common))

            if candidates:
                # Highest score wins. If same score, preserve earlier priority.
                candidates = sorted(enumerate(candidates), key=lambda x: (-x[1].score, x[0]))  # type: ignore[attr-defined]
                best = candidates[0][1]
                best.reason = base_reasons + [opening_reason, pd_reason] + best.reason
                return best

            failed = [opening_reason, pd_reason, option_reason]
            if not option_ok:
                failed.append("option confirmation failed")
            if self.s.get("avoid_vwap_chop", True):
                buffer_points = float(self.s.get("vwap_chop_buffer_points", 8))
                if abs(close - vwap) < buffer_points:
                    failed.append(f"VWAP chop: |spot-vwap| < {buffer_points} pts")
            failed.extend([
                "no multi-strategy candidate met minimum score",
                "watching for trap reclaim / FII liquidity sweep acceptance / smart zone reaction / ORB / PDH-PDL breakout / VWAP continuation",
            ])
            return Signal(direction="NONE", reason=base_reasons + failed, timestamp=str(ts), spot=close)
        finally:
            self.s["require_option_confirmation"] = original_require
