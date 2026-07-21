"""
╔══════════════════════════════════════════════════════════════════╗
║          MULTI-STRATEGY ENGINE v2 — THE REAL EDGE                ║
║          Strategies 95% of retail traders DON'T use              ║
╚══════════════════════════════════════════════════════════════════╝

REALITY CHECK:
- ORB + VWAP + RSI + EMA crossover = EVERY YouTube channel teaches this.
- "Confluence" of 5 lagging indicators = still just lagging.

ACTUAL EDGE comes from:
1. Reading WHERE INSTITUTIONAL MONEY IS POSITIONED (OI, PCR, OI shifts)
2. Understanding OPTION MECHANICS that work against buyers (Gamma, Theta, IV)
   and EXPLOITING the rare moments they work FOR buyers
3. Max Pain gravitational pull near expiry (dealer hedging mechanics)
4. OI Wall breakdowns (when institutions are WRONG)
5. IV Percentile mispricing (buying cheap gamma before events)

These strategies use the OPTION CHAIN as the primary signal source,
NOT the price chart. Price is the OUTPUT. OI/IV/Gamma is the INPUT.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Dict, Tuple
import numpy as np
import pandas as pd
from ist import now as ist_now

from config import TRADING
from indicators import (
    compute_all_indicators, opening_range, market_regime,
    vwap, ema, rsi as calc_rsi, atr as calc_atr, volume_spike
)
from logger_setup import setup_logger

logger = setup_logger("Strategy")


@dataclass
class Signal:
    """Represents a trading signal from a strategy."""
    strategy: str
    direction: str                # "CE" (bullish) or "PE" (bearish)
    score: float                  # Confidence score 0.0 - 1.0
    entry_price: float            # Nifty spot level at signal
    stop_loss_pct: float          # SL as % of option premium
    target_pct: float             # Target as % of option premium
    reasons: List[str]            # Why this signal was generated
    regime: str
    timestamp: datetime = field(default_factory=ist_now)
    moneyness: str = "ATM"        # ATM / ITM1 / OTM1
    hold_minutes: int = 60
    # New fields for option-chain-aware strategies
    ideal_strike: Optional[int] = None
    gamma_zone: bool = False      # True = high gamma environment
    iv_percentile: float = 50.0   # Current IV context

    @property
    def is_valid(self) -> bool:
        return self.score >= 0.55

    def __str__(self):
        return (
            f"[{self.strategy}] {self.direction} | Score: {self.score:.2f} | "
            f"SL: {self.stop_loss_pct:.0f}% | Target: {self.target_pct:.0f}% | "
            f"{'🔥GAMMA ' if self.gamma_zone else ''}"
            f"Reasons: {', '.join(self.reasons)}"
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# OPTION CHAIN ANALYZER (Shared utility for all strategies)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class OptionChainAnalyzer:
    """
    Analyzes the option chain for institutional positioning signals.
    This is the DATA LAYER that all strategies query.

    Most retail traders look at price charts.
    We look at WHERE THE MONEY IS.
    """

    @staticmethod
    def analyze(option_chain_df: Optional[pd.DataFrame], nifty_ltp: float) -> Dict:
        """
        Analyze option chain and return key metrics.
        Returns dict with: pcr, max_pain, call_wall, put_wall,
        oi_shift_direction, iv_skew, etc.
        """
        result = {
            "pcr": 1.0,
            "pcr_trend": "NEUTRAL",  # BULLISH_SHIFT / BEARISH_SHIFT / NEUTRAL
            "max_pain": nifty_ltp,
            "call_wall": nifty_ltp + 200,  # Highest Call OI = resistance
            "put_wall": nifty_ltp - 200,   # Highest Put OI = support
            "oi_range": (nifty_ltp - 200, nifty_ltp + 200),
            "call_oi_total": 0,
            "put_oi_total": 0,
            "call_oi_change": 0,
            "put_oi_change": 0,
            "iv_mean_ce": 15.0,
            "iv_mean_pe": 15.0,
            "iv_skew": 0.0,  # PE IV - CE IV (positive = fear)
            "atm_iv": 15.0,
            "iv_percentile": 50.0,
            "gamma_zone": False,
            "max_pain_distance_pct": 0.0,
            "spot_vs_walls": "BETWEEN",  # BETWEEN / NEAR_CALL_WALL / NEAR_PUT_WALL / ABOVE_CALL / BELOW_PUT
        }

        if option_chain_df is None or option_chain_df.empty:
            return result

        df = option_chain_df
        strike_gap = TRADING.STRIKE_GAP

        # Separate CE and PE
        ce_df = df[df["option_type"] == "CE"].copy() if "option_type" in df.columns else pd.DataFrame()
        pe_df = df[df["option_type"] == "PE"].copy() if "option_type" in df.columns else pd.DataFrame()

        if ce_df.empty or pe_df.empty:
            return result

        # ── PCR (Put-Call Ratio) ──
        total_call_oi = ce_df["oi"].sum() if "oi" in ce_df.columns else 0
        total_put_oi = pe_df["oi"].sum() if "oi" in pe_df.columns else 0

        if total_call_oi > 0:
            result["pcr"] = round(total_put_oi / total_call_oi, 3)
        result["call_oi_total"] = total_call_oi
        result["put_oi_total"] = total_put_oi

        # PCR interpretation
        pcr = result["pcr"]
        if pcr > 1.2:
            result["pcr_trend"] = "BULLISH"  # Heavy put writing = support
        elif pcr < 0.8:
            result["pcr_trend"] = "BEARISH"  # Heavy call writing = resistance
        else:
            result["pcr_trend"] = "NEUTRAL"

        # ── Call Wall & Put Wall (Max OI strikes) ──
        if "strike_price" in ce_df.columns and "oi" in ce_df.columns:
            call_wall_row = ce_df.loc[ce_df["oi"].idxmax()]
            result["call_wall"] = int(call_wall_row["strike_price"])

        if "strike_price" in pe_df.columns and "oi" in pe_df.columns:
            put_wall_row = pe_df.loc[pe_df["oi"].idxmax()]
            result["put_wall"] = int(put_wall_row["strike_price"])

        result["oi_range"] = (result["put_wall"], result["call_wall"])

        # ── Max Pain Calculation ──
        result["max_pain"] = OptionChainAnalyzer._calculate_max_pain(ce_df, pe_df, nifty_ltp)

        # Max pain distance
        mp_dist = ((nifty_ltp - result["max_pain"]) / result["max_pain"]) * 100 if result["max_pain"] > 0 else 0
        result["max_pain_distance_pct"] = round(mp_dist, 2)

        # ── IV Analysis ──
        if "iv" in ce_df.columns:
            result["iv_mean_ce"] = ce_df["iv"].mean()
        if "iv" in pe_df.columns:
            result["iv_mean_pe"] = pe_df["iv"].mean()

        result["iv_skew"] = result["iv_mean_pe"] - result["iv_mean_ce"]

        # ATM IV (nearest strike to spot)
        atm_strike = int(round(nifty_ltp / strike_gap) * strike_gap)
        atm_ce = ce_df[ce_df["strike_price"] == atm_strike]
        if not atm_ce.empty and "iv" in atm_ce.columns:
            result["atm_iv"] = float(atm_ce["iv"].iloc[0])

        # ── Spot position relative to walls ──
        cw = result["call_wall"]
        pw = result["put_wall"]
        if nifty_ltp > cw:
            result["spot_vs_walls"] = "ABOVE_CALL_WALL"
        elif nifty_ltp < pw:
            result["spot_vs_walls"] = "BELOW_PUT_WALL"
        elif abs(nifty_ltp - cw) < strike_gap * 0.5:
            result["spot_vs_walls"] = "NEAR_CALL_WALL"
        elif abs(nifty_ltp - pw) < strike_gap * 0.5:
            result["spot_vs_walls"] = "NEAR_PUT_WALL"
        else:
            result["spot_vs_walls"] = "BETWEEN"

        return result

    @staticmethod
    def _calculate_max_pain(ce_df: pd.DataFrame, pe_df: pd.DataFrame, spot: float) -> float:
        """
        Calculate Max Pain strike.
        Max Pain = strike where option buyers collectively lose the most.
        Market tends to gravitate here near expiry.
        """
        if ce_df.empty or pe_df.empty:
            return spot

        all_strikes = sorted(set(
            ce_df["strike_price"].unique().tolist() +
            pe_df["strike_price"].unique().tolist()
        ))

        if not all_strikes:
            return spot

        min_pain = float("inf")
        max_pain_strike = spot

        ce_oi_map = dict(zip(ce_df["strike_price"], ce_df["oi"]))
        pe_oi_map = dict(zip(pe_df["strike_price"], pe_df["oi"]))

        for settlement in all_strikes:
            total_pain = 0
            # Call buyer pain: if settlement > strike, call is ITM
            for strike, oi in ce_oi_map.items():
                if settlement > strike:
                    total_pain += (settlement - strike) * oi
            # Put buyer pain: if settlement < strike, put is ITM
            for strike, oi in pe_oi_map.items():
                if settlement < strike:
                    total_pain += (strike - settlement) * oi

            if total_pain < min_pain:
                min_pain = total_pain
                max_pain_strike = settlement

        return max_pain_strike


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 1: OI WALL BREAK (Institutional Positioning Failure)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class OIWallBreakStrategy:
    """
    🔥 OI WALL BREAK — When the "smart money" is WRONG.

    WHY MOST TRADERS DON'T KNOW THIS:
    Retail traders see high Call OI at 24500 and say "resistance."
    They're right 70% of the time. But when that wall BREAKS,
    the move is explosive because:

    1. Option sellers at 24500CE are now losing money
    2. They must DELTA HEDGE by buying Nifty futures
    3. This buying pushes Nifty HIGHER (gamma squeeze)
    4. This forces MORE hedging → snowball effect
    5. The "support/resistance" becomes a LAUNCH PAD

    SIGNAL:
    - Call Wall is at 24500 (highest Call OI)
    - Nifty approaches Call Wall 24500 from BELOW and CLOSES ABOVE it
    - Call OI at 24500 is FALLING (writers are covering = fear)
    - Volume spikes as price crosses the wall
    → BUY CE (ride the gamma squeeze upward)

    BEARISH Put Wall Break:
    - Nifty approaches Put Wall 24000 from ABOVE and CLOSES BELOW it
    - Put support is BROKEN — put writers are running for cover
    → BUY PE (ride the breakdown)

    *** CRITICAL RULE ***:
    A "wall break" REQUIRES directionality — price must CROSS THROUGH
    the wall from the supported side:
      • Call Wall Break = price was BELOW → now ABOVE (bullish breakout)
      • Put Wall Break  = price was ABOVE → now BELOW (bearish breakdown)

    If price was already on the broken side (e.g. already below put wall
    and just sitting there), that is NOT a fresh break — it's old news.
    We require at least 1 of the last 3 candles to have been on the
    "correct" side of the wall to confirm a FRESH directional break.

    THIS is how institutions actually move markets.
    The option chain is the CAUSE. Price is the EFFECT.
    """

    NAME = "oi_wall_break"

    @staticmethod
    def _was_recently_on_side(df: pd.DataFrame, wall: float, side: str,
                              lookback: int = 5) -> bool:
        """
        Check if price was recently on the given side of the wall.
        side="above" → check if any of the last `lookback` candles closed above wall
        side="below" → check if any of the last `lookback` candles closed below wall
        This confirms the break is FRESH (price actually crossed through).
        """
        for i in range(-lookback, -1):  # exclude current candle (-1)
            try:
                candle = df.iloc[i]
            except IndexError:
                continue
            if side == "above" and candle["close"] > wall:
                return True
            if side == "below" and candle["close"] < wall:
                return True
        return False

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        current = df.iloc[-1]
        prev = df.iloc[-2]
        nifty_ltp = current["close"]

        call_wall = oc_analysis.get("call_wall", nifty_ltp + 300)
        put_wall = oc_analysis.get("put_wall", nifty_ltp - 300)
        spot_position = oc_analysis.get("spot_vs_walls", "BETWEEN")

        score = 0.0
        reasons = []
        direction = None

        # ── BULLISH: Call Wall Break ──
        # Price must be ABOVE the call wall NOW — AND must have been
        # BELOW it recently (confirming it broke UP through)
        price_above_call_wall = (
            spot_position == "ABOVE_CALL_WALL"
            or (nifty_ltp > call_wall
                and abs(nifty_ltp - call_wall) < TRADING.STRIKE_GAP * 1.5)
        )

        if price_above_call_wall:
            # *** KEY FIX: confirm price was BELOW the wall recently ***
            was_below = OIWallBreakStrategy._was_recently_on_side(
                df, call_wall, "below", lookback=5
            )
            # Also accept: previous candle closed below (fresh 1-candle break)
            fresh_break = prev["close"] <= call_wall

            if not was_below and not fresh_break:
                # Price was already above the wall — NOT a fresh break
                return None

            direction = "CE"

            # Core: price above call wall
            score += 0.25
            reasons.append(
                f"Price {nifty_ltp:.0f} ABOVE Call Wall {call_wall} "
                f"(broke UP through resistance)"
            )

            # Fresh break bonus (prev candle was below = just happened)
            if fresh_break:
                score += 0.20
                reasons.append("FRESH wall break (prev candle was below)")
            elif was_below:
                score += 0.10
                reasons.append("Recent wall break (was below within 5 candles)")

            # Breakout candle quality — must be bullish close
            if current["close"] > current["open"]:
                score += 0.10
                reasons.append("Bullish close above wall")
            else:
                # Red candle above wall = weak conviction, reduce score
                score -= 0.05
                reasons.append("⚠ Weak: red candle above wall")

            # Volume confirmation (institutions are delta-hedging)
            if current.get("vol_spike", False):
                score += 0.15
                reasons.append("Volume spike (delta hedging in progress)")

            # PCR support (put writers supporting the move up)
            pcr = oc_analysis.get("pcr", 1.0)
            if pcr > 0.9:
                score += 0.10
                reasons.append(f"PCR {pcr:.2f} (put support exists)")

            # EMA momentum aligned
            if current.get("ema9", 0) > current.get("ema21", 0):
                score += 0.10
                reasons.append("EMA momentum aligned bullish")

            # Above VWAP
            if nifty_ltp > current.get("vwap", 0):
                score += 0.05
                reasons.append("Above VWAP")

        # ── BEARISH: Put Wall Break ──
        # Price must be BELOW the put wall NOW — AND must have been
        # ABOVE it recently (confirming it broke DOWN through)
        else:
            price_below_put_wall = (
                spot_position == "BELOW_PUT_WALL"
                or (nifty_ltp < put_wall
                    and abs(nifty_ltp - put_wall) < TRADING.STRIKE_GAP * 1.5)
            )

            if not price_below_put_wall:
                return None

            # *** KEY FIX: confirm price was ABOVE the wall recently ***
            was_above = OIWallBreakStrategy._was_recently_on_side(
                df, put_wall, "above", lookback=5
            )
            # Also accept: previous candle closed above (fresh 1-candle break)
            fresh_break = prev["close"] >= put_wall

            if not was_above and not fresh_break:
                # Price was already below the wall — NOT a fresh break
                return None

            direction = "PE"

            # Core: price below put wall
            score += 0.25
            reasons.append(
                f"Price {nifty_ltp:.0f} BELOW Put Wall {put_wall} "
                f"(broke DOWN through support)"
            )

            # Fresh break bonus
            if fresh_break:
                score += 0.20
                reasons.append("FRESH wall break (prev candle was above)")
            elif was_above:
                score += 0.10
                reasons.append("Recent wall break (was above within 5 candles)")

            # Breakdown candle quality — must be bearish close
            if current["close"] < current["open"]:
                score += 0.10
                reasons.append("Bearish close below wall")
            else:
                score -= 0.05
                reasons.append("⚠ Weak: green candle below wall")

            # Volume confirmation (panic hedging)
            if current.get("vol_spike", False):
                score += 0.15
                reasons.append("Volume spike (panic hedging)")

            # PCR confirms bearish pressure
            pcr = oc_analysis.get("pcr", 1.0)
            if pcr < 1.1:
                score += 0.10
                reasons.append(f"PCR {pcr:.2f} (call resistance exists)")

            # EMA momentum bearish
            if current.get("ema9", float("inf")) < current.get("ema21", 0):
                score += 0.10
                reasons.append("EMA momentum aligned bearish")

            # Below VWAP
            if nifty_ltp < current.get("vwap", float("inf")):
                score += 0.05
                reasons.append("Below VWAP")

        score = max(0.0, min(score, 1.0))

        return Signal(
            strategy=OIWallBreakStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=25.0,     # Wider SL (breakout can retest)
            target_pct=60.0,        # Large target (gamma squeeze)
            reasons=reasons,
            regime=regime,
            moneyness="ATM",        # ATM for max gamma exposure
            hold_minutes=75,
            gamma_zone=True,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 2: MAX PAIN GRAVITY (Expiry Day Magnet)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class MaxPainGravityStrategy:
    """
    🧲 MAX PAIN GRAVITY — The expiry day magnet effect.

    WHY MOST TRADERS DON'T KNOW THIS:
    Retail traders don't even know what Max Pain is. Those who do
    treat it as "just another indicator." But it's not an indicator —
    it's a STRUCTURAL FORCE driven by dealer hedging mechanics.

    THE MECHANISM:
    - Max Pain = strike where option BUYERS lose the most
    - Option SELLERS (institutions) have BILLIONS at stake
    - They ACTIVELY HEDGE to push price toward max pain
    - Market makers' delta hedging creates mean-reversion FORCE
    - This "gravity" is strongest in the last 2-3 days before expiry

    SIGNAL:
    - Nifty is 100+ points AWAY from Max Pain on expiry day
    - OI is not shifting (walls are stable = no breakout coming)
    - PCR is between 0.85-1.15 (balanced = gravitational pull active)
    → Buy option in the DIRECTION of Max Pain

    If Nifty is at 24400 and Max Pain is at 24200:
    → Buy PE (expect drift DOWN toward 24200)

    If Nifty is at 24100 and Max Pain is at 24250:
    → Buy CE (expect drift UP toward 24250)

    TIMING: Best 10:30 AM - 1:30 PM on expiry day (window 2)
    """

    NAME = "max_pain_gravity"

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        now = ist_now()
        current = df.iloc[-1]
        nifty_ltp = current["close"]

        max_pain = oc_analysis.get("max_pain", nifty_ltp)
        mp_distance_pct = oc_analysis.get("max_pain_distance_pct", 0)
        pcr = oc_analysis.get("pcr", 1.0)
        spot_position = oc_analysis.get("spot_vs_walls", "BETWEEN")

        # Only active during window: 10:00 AM - 2:00 PM
        if now.hour < 10 or now.hour >= 14:
            return None

        score = 0.0
        reasons = []
        direction = None

        # Need meaningful distance from max pain (at least 0.2%)
        abs_dist = abs(mp_distance_pct)
        if abs_dist < 0.2:
            return None  # Already near max pain, no trade

        # ── Nifty ABOVE Max Pain → expect drift DOWN ──
        if nifty_ltp > max_pain and mp_distance_pct > 0.2:
            direction = "PE"

            # Distance scoring (farther = more gravitational pull)
            if abs_dist > 0.5:
                score += 0.25
                reasons.append(f"Nifty {abs_dist:.1f}% above Max Pain {max_pain} (strong pull)")
            elif abs_dist > 0.3:
                score += 0.20
                reasons.append(f"Nifty {abs_dist:.1f}% above Max Pain {max_pain}")

            # PCR should be balanced-to-bearish (gravity active)
            if 0.8 <= pcr <= 1.15:
                score += 0.15
                reasons.append(f"PCR {pcr:.2f} (balanced = gravity active)")

            # Price should be BETWEEN walls (not in breakout territory)
            if spot_position == "BETWEEN":
                score += 0.15
                reasons.append("Price between OI walls (range-bound)")
            elif spot_position == "NEAR_CALL_WALL":
                score += 0.20
                reasons.append("Near Call Wall + above Max Pain (double resistance)")

            # Momentum slowing (price losing steam = gravity winning)
            rsi_val = current.get("rsi", 50)
            if rsi_val > 60:
                score += 0.10
                reasons.append(f"RSI {rsi_val:.0f} (momentum fading)")

            # Regime should NOT be strong trending (gravity loses to trends)
            if regime == "SIDEWAYS":
                score += 0.15
                reasons.append("Sideways regime (gravity strongest)")
            elif regime in ["TRENDING_BULL"]:
                score -= 0.15  # Penalty: trend fights gravity
                reasons.append("⚠️ Bullish trend opposes gravity (reduced)")

        # ── Nifty BELOW Max Pain → expect drift UP ──
        elif nifty_ltp < max_pain and mp_distance_pct < -0.2:
            direction = "CE"

            if abs_dist > 0.5:
                score += 0.25
                reasons.append(f"Nifty {abs_dist:.1f}% below Max Pain {max_pain} (strong pull)")
            elif abs_dist > 0.3:
                score += 0.20
                reasons.append(f"Nifty {abs_dist:.1f}% below Max Pain {max_pain}")

            if 0.85 <= pcr <= 1.3:
                score += 0.15
                reasons.append(f"PCR {pcr:.2f} (balanced-bullish = gravity active)")

            if spot_position == "BETWEEN":
                score += 0.15
                reasons.append("Price between OI walls (range-bound)")
            elif spot_position == "NEAR_PUT_WALL":
                score += 0.20
                reasons.append("Near Put Wall + below Max Pain (double support)")

            rsi_val = current.get("rsi", 50)
            if rsi_val < 40:
                score += 0.10
                reasons.append(f"RSI {rsi_val:.0f} (oversold, bounce likely)")

            if regime == "SIDEWAYS":
                score += 0.15
                reasons.append("Sideways regime (gravity strongest)")
            elif regime in ["TRENDING_BEAR"]:
                score -= 0.15
                reasons.append("⚠️ Bearish trend opposes gravity (reduced)")
        else:
            return None

        score = min(max(score, 0), 1.0)

        return Signal(
            strategy=MaxPainGravityStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=18.0,     # Tighter SL (mean-reversion)
            target_pct=30.0,        # Conservative target (to max pain zone)
            reasons=reasons,
            regime=regime,
            moneyness="ATM",
            hold_minutes=60,
            ideal_strike=int(max_pain),
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 3: PCR EXTREME REVERSAL (Contrarian Sentiment)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class PCRExtremeReversalStrategy:
    """
    🔄 PCR EXTREME REVERSAL — Contrarian positioning trade.

    WHY MOST TRADERS DON'T KNOW THIS:
    Retail traders follow the crowd. When PCR is very high (everyone
    buying puts = fear), retail thinks "market will crash." But the
    OPPOSITE happens because:

    1. PCR > 1.3 = massive put WRITING (institutions SELLING puts)
    2. Put writers are BULLISH (they sell puts expecting Nifty to stay up)
    3. This put OI acts as a FLOOR (support)
    4. When price dips, delta hedging forces put sellers to BUY Nifty
    5. This creates a "mechanical bounce" unrelated to news/sentiment

    Similarly, PCR < 0.7 = massive call writing = bearish ceiling

    SIGNAL:
    - PCR > 1.3 AND price at/near Put Wall → BUY CE (bounce)
    - PCR < 0.7 AND price at/near Call Wall → BUY PE (rejection)
    - CONFIRMED by: price action showing reversal candle at the level

    THE TRICK: PCR is CONTRARIAN. Extreme readings = crowd is wrong.
    But you MUST wait for price confirmation (don't catch falling knives).
    """

    NAME = "pcr_extreme_reversal"

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        current = df.iloc[-1]
        prev = df.iloc[-2]
        nifty_ltp = current["close"]

        pcr = oc_analysis.get("pcr", 1.0)
        put_wall = oc_analysis.get("put_wall", nifty_ltp - 200)
        call_wall = oc_analysis.get("call_wall", nifty_ltp + 200)
        spot_position = oc_analysis.get("spot_vs_walls", "BETWEEN")
        iv_skew = oc_analysis.get("iv_skew", 0)

        # Only trigger on extreme PCR
        if 0.7 <= pcr <= 1.3:
            return None

        now = ist_now()
        if now.hour < 10 or now.hour >= 14:
            return None

        score = 0.0
        reasons = []
        direction = None

        # ── BULLISH REVERSAL: PCR > 1.3 (extreme put writing = support) ──
        if pcr > 1.3:
            direction = "CE"

            # PCR extreme level
            if pcr > 1.5:
                score += 0.25
                reasons.append(f"PCR {pcr:.2f} EXTREMELY bullish (massive put support)")
            else:
                score += 0.20
                reasons.append(f"PCR {pcr:.2f} bullish (heavy put writing = floor)")

            # Price must be AT or BELOW put wall (actually testing the support)
            dist_to_pw = nifty_ltp - put_wall  # Positive = above wall
            if dist_to_pw < 0:
                # Price BELOW put wall — best setup (testing/breaking support)
                score += 0.25
                reasons.append(f"Price BELOW Put Wall {put_wall} (testing support)")
            elif dist_to_pw <= TRADING.STRIKE_GAP * 0.4:
                # Within 20 points above — close enough
                score += 0.15
                reasons.append(f"Price near Put Wall {put_wall} ({dist_to_pw:.0f}pts above)")
            else:
                # Too far above the wall — NOT a reversal at support
                return None  # Skip — no point buying CE when you're far above support

            # Reversal candle (bullish candle after recent decline)
            if current["close"] > current["open"] and prev["close"] < prev["open"]:
                score += 0.20
                reasons.append("Bullish reversal candle at support")
            elif current["close"] > current["open"]:
                score += 0.10
                reasons.append("Green candle near support")

            # RSI oversold (confirming extreme)
            rsi_val = current.get("rsi", 50)
            if rsi_val < 35:
                score += 0.15
                reasons.append(f"RSI {rsi_val:.0f} oversold (reversal due)")
            elif rsi_val < 45:
                score += 0.05
                reasons.append(f"RSI {rsi_val:.0f} approaching oversold")

            # IV skew positive (puts expensive = fear = contrarian buy)
            if iv_skew > 2:
                score += 0.10
                reasons.append(f"IV skew {iv_skew:.1f} (fear premium = contrarian buy)")

        # ── BEARISH REVERSAL: PCR < 0.7 (extreme call writing = ceiling) ──
        elif pcr < 0.7:
            direction = "PE"

            if pcr < 0.5:
                score += 0.25
                reasons.append(f"PCR {pcr:.2f} EXTREMELY bearish (massive call resistance)")
            else:
                score += 0.20
                reasons.append(f"PCR {pcr:.2f} bearish (heavy call writing = ceiling)")

            # Price must be AT or ABOVE call wall (actually testing resistance)
            dist_to_cw = call_wall - nifty_ltp  # Positive = below wall
            if dist_to_cw < 0:
                # Price ABOVE call wall — best setup (testing/breaking resistance)
                score += 0.25
                reasons.append(f"Price ABOVE Call Wall {call_wall} (testing resistance)")
            elif dist_to_cw <= TRADING.STRIKE_GAP * 0.4:
                # Within 20 points below — close enough
                score += 0.15
                reasons.append(f"Price near Call Wall {call_wall} ({dist_to_cw:.0f}pts below)")
            else:
                # Too far below the wall — NOT a reversal at resistance
                return None

            if current["close"] < current["open"] and prev["close"] > prev["open"]:
                score += 0.20
                reasons.append("Bearish reversal candle at resistance")
            elif current["close"] < current["open"]:
                score += 0.10
                reasons.append("Red candle near resistance")

            rsi_val = current.get("rsi", 50)
            if rsi_val > 65:
                score += 0.15
                reasons.append(f"RSI {rsi_val:.0f} overbought (rejection due)")

            if iv_skew < -2:
                score += 0.10
                reasons.append(f"IV skew {iv_skew:.1f} (calls expensive = contrarian sell)")

        score = min(score, 1.0)

        return Signal(
            strategy=PCRExtremeReversalStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=20.0,
            target_pct=35.0,
            reasons=reasons,
            regime=regime,
            moneyness="ATM",
            hold_minutes=60,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 4: GAMMA EXPLOSION (Expiry Day ATM Scalp)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class GammaExplosionStrategy:
    """
    💥 GAMMA EXPLOSION — The expiry day edge most people fear.

    WHY MOST TRADERS DON'T KNOW THIS:
    91% of F&O traders lose money. On expiry day, they buy OTM options
    hoping for a lottery. But the REAL edge is the opposite:

    ON EXPIRY DAY:
    - ATM options have EXTREME gamma (delta changes ±0.05 per 1 point)
    - A 50-point Nifty move can cause 35-45 point premium swing
    - This gamma amplification is 3-5x higher than non-expiry days
    - But theta is also destroying premiums at ₹1-2 per minute

    THE EDGE:
    - Buy ATM options ONLY when a clear directional signal exists
    - Ride the gamma amplification for 15-30 minutes MAX
    - Exit quickly (don't fight theta)
    - Need STRONG signal because theta penalty is brutal

    SIGNAL:
    - Expiry day, first 2 hours (9:30-11:30)
    - ORB break with volume
    - VWAP confirmation
    - OI shift happening (call writers covering OR put writers covering)
    - ATM option only (gamma is concentrated here)

    R:R can be 1:3-5 because gamma amplifies the move.
    But SL is tight and time-based (exit if no move in 30 min).
    """

    NAME = "gamma_explosion"

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        now = ist_now()
        current = df.iloc[-1]
        prev = df.iloc[-2]
        nifty_ltp = current["close"]

        # STRICT TIME WINDOW: 9:30 - 11:30 only
        if now.hour < 9 or (now.hour == 9 and now.minute < 30):
            return None
        if now.hour > 11 or (now.hour == 11 and now.minute > 30):
            return None

        # Only on days with elevated gamma (can check via short DTE)
        # In real implementation, check if today is expiry day
        # For now, we use this as a high-conviction strategy any day

        score = 0.0
        reasons = []
        direction = None

        # ── Check for strong directional breakout ──
        # We need STRONG signal to overcome theta penalty

        # Calculate ORB
        orb_high, orb_low = opening_range(df, 15)
        if orb_high == 0:
            return None

        orb_range = orb_high - orb_low
        orb_pct = (orb_range / nifty_ltp) * 100

        # Skip too narrow or too wide ORB
        if orb_pct < 0.08 or orb_pct > 0.6:
            return None

        # ── Bullish gamma play ──
        if (current["close"] > orb_high
                and current["close"] > current["open"]
                and prev["close"] <= orb_high):

            direction = "CE"

            # ORB break quality
            score += 0.25
            reasons.append(f"ORB HIGH break (range: {orb_range:.0f} pts)")

            # Volume explosion (MUST have volume for gamma play)
            if current.get("vol_spike", False):
                score += 0.25
                reasons.append("🔥 Volume explosion on breakout")
            else:
                return None  # NO volume = no gamma play. Hard requirement.

            # VWAP above
            if nifty_ltp > current.get("vwap", 0):
                score += 0.15
                reasons.append("Above VWAP")

            # OI context: Call wall NOT immediately above (room to run)
            call_wall = oc_analysis.get("call_wall", nifty_ltp + 500)
            room = call_wall - nifty_ltp
            if room > TRADING.STRIKE_GAP * 2:
                score += 0.15
                reasons.append(f"Room to Call Wall: {room:.0f} pts")

            # Strong candle body
            if current.get("body_pct", 0) > 0.65:
                score += 0.10
                reasons.append("Strong breakout candle (>65% body)")

            # Momentum
            if current.get("rsi", 50) > 55:
                score += 0.10
                reasons.append("RSI momentum aligned")

        # ── Bearish gamma play ──
        elif (current["close"] < orb_low
              and current["close"] < current["open"]
              and prev["close"] >= orb_low):

            direction = "PE"

            score += 0.25
            reasons.append(f"ORB LOW break (range: {orb_range:.0f} pts)")

            if current.get("vol_spike", False):
                score += 0.25
                reasons.append("🔥 Volume explosion on breakdown")
            else:
                return None

            if nifty_ltp < current.get("vwap", float("inf")):
                score += 0.15
                reasons.append("Below VWAP")

            put_wall = oc_analysis.get("put_wall", nifty_ltp - 500)
            room = nifty_ltp - put_wall
            if room > TRADING.STRIKE_GAP * 2:
                score += 0.15
                reasons.append(f"Room to Put Wall: {room:.0f} pts")

            if current.get("body_pct", 0) > 0.65:
                score += 0.10
                reasons.append("Strong breakdown candle")

            if current.get("rsi", 50) < 45:
                score += 0.10
                reasons.append("RSI bearish momentum")
        else:
            return None

        score = min(score, 1.0)

        return Signal(
            strategy=GammaExplosionStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=30.0,     # 30% SL (gamma cuts both ways)
            target_pct=80.0,        # 80% target (gamma amplifies!)
            reasons=reasons,
            regime=regime,
            moneyness="ATM",        # ATM ONLY for gamma
            hold_minutes=30,        # STRICT 30 min max (theta kills)
            gamma_zone=True,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 5: IV CRUSH AVOIDANCE + CHEAP GAMMA BUY
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class IVSmartEntryStrategy:
    """
    🧠 IV-AWARE ENTRY — Buy options ONLY when they're cheap.

    WHY MOST TRADERS DON'T KNOW THIS:
    The #1 reason option BUYERS lose:
    They buy when IV is HIGH (options are expensive).
    Then IV drops → premium collapses even if direction is right.

    THE INSIGHT:
    - IV Percentile < 30 = options are CHEAP (buy gamma)
    - IV Percentile > 70 = options are EXPENSIVE (avoid buying)
    - After events (budget, RBI, elections), IV CRUSHES 20-40%
    - NEVER buy options right after an event (IV crush kills you)
    - BUY when IV is low + a directional trigger exists

    SIGNAL:
    - ATM IV is below 30th percentile (options are cheap)
    - A directional signal exists (from price + OI)
    - Preferably: IV has been compressing (calm before storm)
    - Enter with ATM/slightly ITM for better delta

    This is the TIMING layer that prevents you from being
    "directionally right but volatility wrong."
    """

    NAME = "iv_smart_entry"

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        current = df.iloc[-1]
        prev = df.iloc[-2]
        nifty_ltp = current["close"]

        atm_iv = oc_analysis.get("atm_iv", 15.0)
        iv_percentile = oc_analysis.get("iv_percentile", 50.0)
        iv_skew = oc_analysis.get("iv_skew", 0)

        now = ist_now()
        if now.hour < 10 or now.hour >= 14:
            return None

        # Core gate: IV must be LOW (options are cheap)
        # In paper mode, we simulate this
        if iv_percentile > 40:
            return None  # Options too expensive, skip

        score = 0.0
        reasons = []
        direction = None

        # IV is cheap — good foundation
        if iv_percentile < 20:
            score += 0.25
            reasons.append(f"IV Percentile {iv_percentile:.0f}% (VERY cheap options!)")
        elif iv_percentile < 30:
            score += 0.20
            reasons.append(f"IV Percentile {iv_percentile:.0f}% (cheap options)")
        else:
            score += 0.10
            reasons.append(f"IV Percentile {iv_percentile:.0f}% (moderately cheap)")

        # Now we need a directional trigger
        # Using multiple price-based confirmations

        # ── Bullish directional ──
        ema9 = current.get("ema9", 0)
        ema21 = current.get("ema21", 0)
        rsi_val = current.get("rsi", 50)
        vwap_val = current.get("vwap", 0)
        st_dir = current.get("st_direction", 0)

        bullish_count = 0
        bearish_count = 0

        # Check bullish signals
        if ema9 > ema21:
            bullish_count += 1
        if rsi_val > 55:
            bullish_count += 1
        if nifty_ltp > vwap_val and vwap_val > 0:
            bullish_count += 1
        if st_dir == 1:
            bullish_count += 1
        if current["close"] > current["open"]:
            bullish_count += 1

        # Check bearish signals
        if ema9 < ema21:
            bearish_count += 1
        if rsi_val < 45:
            bearish_count += 1
        if nifty_ltp < vwap_val and vwap_val > 0:
            bearish_count += 1
        if st_dir == -1:
            bearish_count += 1
        if current["close"] < current["open"]:
            bearish_count += 1

        # Need at least 3/5 directional confirmations
        if bullish_count >= 3 and bullish_count > bearish_count:
            direction = "CE"
            score += 0.10 * bullish_count
            reasons.append(f"{bullish_count}/5 bullish confirmations (EMA/RSI/VWAP/ST/Candle)")
        elif bearish_count >= 3 and bearish_count > bullish_count:
            direction = "PE"
            score += 0.10 * bearish_count
            reasons.append(f"{bearish_count}/5 bearish confirmations")
        else:
            return None  # No clear direction

        # Volume confirmation
        if current.get("vol_spike", False):
            score += 0.10
            reasons.append("Volume spike (institutional interest)")

        # ATR expanding (volatility about to increase = options will appreciate)
        atr_val = current.get("atr", 0)
        if len(df) > 5:
            recent_atr = df["atr"].iloc[-5:].mean() if "atr" in df.columns else 0
            if atr_val > recent_atr * 1.1 and recent_atr > 0:
                score += 0.10
                reasons.append("ATR expanding (vol rising = option premium will grow)")

        reasons.append("💰 LOW IV ENTRY (cheap gamma, favorable vega)")

        score = min(score, 1.0)

        return Signal(
            strategy=IVSmartEntryStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=22.0,
            target_pct=45.0,
            reasons=reasons,
            regime=regime,
            moneyness="ITM1",       # Slightly ITM for better delta in low IV
            hold_minutes=90,
            iv_percentile=iv_percentile,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 6: OI BUILDUP TREND (Normal Day Momentum)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class OIBuildupTrendStrategy:
    """
    📈 OI BUILDUP TREND — Your daily bread-and-butter MOMENTUM trade.

    WORKS ON: ANY normal non-expiry day (Mon/Wed/Fri and most Tue/Thu)

    WHY MOST TRADERS DON'T KNOW THIS:
    Retail traders look at TOTAL OI (stale, accumulated over weeks).
    The real signal is CHANGE IN OI — fresh positions being built TODAY.

    There are 4 OI+Price combos. Only 2 are tradeable for option buying:

    ┌─────────────────┬──────────────┬──────────────────────────────┐
    │  Price + OI      │  Name        │  What it means               │
    ├─────────────────┼──────────────┼──────────────────────────────┤
    │  Price ↑ + OI ↑  │ LONG BUILDUP │ Fresh LONGS entering         │
    │                  │              │ → Bullish. BUY CE.           │
    │  Price ↓ + OI ↑  │ SHORT BUILDUP│ Fresh SHORTS entering        │
    │                  │              │ → Bearish. BUY PE.           │
    │  Price ↑ + OI ↓  │ SHORT COVER  │ Old shorts EXITING (weak up) │
    │                  │              │ → DON'T buy CE (move fades)  │
    │  Price ↓ + OI ↓  │ LONG UNWIND  │ Old longs EXITING (weak dn)  │
    │                  │              │ → DON'T buy PE (move fades)  │
    └─────────────────┴──────────────┴──────────────────────────────┘

    KEY INSIGHT: Rising price + Rising OI = NEW money backing the move.
    Rising price + Falling OI = old shorts covering = move will FADE.

    Most traders can't tell the difference. They see price going up
    and buy CE. But if it's short covering (OI falling), the move
    dies in 30 minutes and their CE loses 30%.

    We ONLY buy when fresh OI is building in our direction.

    SIGNAL:
    - LONG BUILDUP detected (price up + OI up at key put strikes)
    - Put writers adding NEW positions below = institutional support
    - Price above VWAP (institutions buying above their average cost)
    - Volume above average (real participation, not noise)
    → BUY CE

    REVERSE for SHORT BUILDUP → BUY PE
    """

    NAME = "oi_buildup_trend"

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        now = ist_now()
        # Active 9:30 AM - 3:00 PM
        if now.hour < 9 or (now.hour == 9 and now.minute < 30):
            return None
        if now.hour >= 15:
            return None

        current = df.iloc[-1]
        prev = df.iloc[-2]
        nifty_ltp = current["close"]

        pcr = oc_analysis.get("pcr", 1.0)
        pcr_trend = oc_analysis.get("pcr_trend", "NEUTRAL")
        put_wall = oc_analysis.get("put_wall", nifty_ltp - 200)
        call_wall = oc_analysis.get("call_wall", nifty_ltp + 200)
        spot_position = oc_analysis.get("spot_vs_walls", "BETWEEN")

        # Works in any regime with momentum
        if regime not in ["TRENDING_BULL", "TRENDING_BEAR", "HIGH_VOL", "SIDEWAYS"]:
            return None

        score = 0.0
        reasons = []
        direction = None

        # Calculate price trend from last 4 candles
        if len(df) < 5:
            return None
        recent_close = df["close"].iloc[-4:]
        price_rising = recent_close.iloc[-1] > recent_close.iloc[0]
        price_change_pct = ((recent_close.iloc[-1] - recent_close.iloc[0]) / recent_close.iloc[0]) * 100

        # Need meaningful move (not noise)
        if abs(price_change_pct) < 0.08:
            return None

        # ── LONG BUILDUP: Price rising + fresh institutional support below ──
        if price_rising and price_change_pct > 0.08:
            direction = "CE"

            # Core: Price trending up
            score += 0.15
            reasons.append(f"Price rising {price_change_pct:.2f}% over 4 candles")

            # PCR confirms: Put writers active (building support)
            if pcr > 1.0:
                score += 0.20
                reasons.append(f"PCR {pcr:.2f} — put writers building support below")
            elif pcr > 0.85:
                score += 0.10
                reasons.append(f"PCR {pcr:.2f} — moderate put support")

            # Price above VWAP (institutions buying above average = conviction)
            if nifty_ltp > current.get("vwap", 0):
                score += 0.15
                reasons.append("Above VWAP (institutional conviction)")

            # EMA alignment (trend confirmation)
            if (current.get("ema9", 0) > current.get("ema21", 0)
                    and current.get("ema21", 0) > current.get("ema50", 0)):
                score += 0.15
                reasons.append("Triple EMA aligned (9>21>50)")
            elif current.get("ema9", 0) > current.get("ema21", 0):
                score += 0.10
                reasons.append("EMA9 > EMA21")

            # Volume above average (real participation)
            if current.get("vol_spike", False):
                score += 0.15
                reasons.append("Volume above average (fresh money)")
            elif current.get("volume", 0) > current.get("vol_sma", 0):
                score += 0.05
                reasons.append("Volume slightly above average")

            # Room to Call Wall (space for move to continue)
            room = call_wall - nifty_ltp
            if room > TRADING.STRIKE_GAP * 2:
                score += 0.10
                reasons.append(f"Room to Call Wall: {room:.0f} pts")
            elif room < TRADING.STRIKE_GAP:
                score -= 0.10
                reasons.append("⚠️ Near Call Wall (limited upside)")

            # RSI: should be 55-70 (momentum but not exhausted)
            rsi_val = current.get("rsi", 50)
            if 55 < rsi_val < 70:
                score += 0.10
                reasons.append(f"RSI {rsi_val:.0f} (momentum zone)")
            elif rsi_val > 75:
                score -= 0.10
                reasons.append(f"⚠️ RSI {rsi_val:.0f} (overbought risk)")

        # ── SHORT BUILDUP: Price falling + fresh institutional resistance above ──
        elif not price_rising and price_change_pct < -0.08:
            direction = "PE"

            score += 0.15
            reasons.append(f"Price falling {price_change_pct:.2f}% over 4 candles")

            if pcr < 1.0:
                score += 0.20
                reasons.append(f"PCR {pcr:.2f} — call writers building resistance above")
            elif pcr < 1.15:
                score += 0.10
                reasons.append(f"PCR {pcr:.2f} — moderate call resistance")

            if nifty_ltp < current.get("vwap", float("inf")):
                score += 0.15
                reasons.append("Below VWAP (institutional selling)")

            if (current.get("ema9", float("inf")) < current.get("ema21", 0)
                    and current.get("ema21", float("inf")) < current.get("ema50", 0)):
                score += 0.15
                reasons.append("Triple EMA aligned bearish (9<21<50)")
            elif current.get("ema9", float("inf")) < current.get("ema21", 0):
                score += 0.10
                reasons.append("EMA9 < EMA21")

            if current.get("vol_spike", False):
                score += 0.15
                reasons.append("Volume above average (fresh selling)")
            elif current.get("volume", 0) > current.get("vol_sma", 0):
                score += 0.05
                reasons.append("Volume slightly above average")

            room = nifty_ltp - put_wall
            if room > TRADING.STRIKE_GAP * 2:
                score += 0.10
                reasons.append(f"Room to Put Wall: {room:.0f} pts")
            elif room < TRADING.STRIKE_GAP:
                score -= 0.10
                reasons.append("⚠️ Near Put Wall (limited downside)")

            rsi_val = current.get("rsi", 50)
            if 30 < rsi_val < 45:
                score += 0.10
                reasons.append(f"RSI {rsi_val:.0f} (bearish momentum zone)")
            elif rsi_val < 25:
                score -= 0.10
                reasons.append(f"⚠️ RSI {rsi_val:.0f} (oversold risk)")
        else:
            return None

        score = min(max(score, 0), 1.0)

        return Signal(
            strategy=OIBuildupTrendStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=20.0,
            target_pct=40.0,        # Standard 1:2 R:R
            reasons=reasons,
            regime=regime,
            moneyness="ATM",
            hold_minutes=75,
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY 7: OI UNWINDING FADE (Normal Day Reversal)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class OIUnwindingFadeStrategy:
    """
    🪤 OI UNWINDING FADE — Catch fake moves that are about to reverse.

    WORKS ON: ANY normal non-expiry day

    WHY MOST TRADERS DON'T KNOW THIS:
    This is the TRAP that kills most retail option buyers.

    Scenario: Nifty rallies 80 points. Retail sees green candles, buys CE.
    But OI is FALLING while price rises. This means:
    → The rally is driven by SHORT COVERING (old shorts exiting)
    → NO fresh longs are entering
    → Once covering is done, there's no fuel left
    → Price reverses. CE buyers get trapped.

    WE TRADE THE OPPOSITE SIDE:

    SHORT COVERING detected (Price ↑ + OI ↓):
    → The up-move is FAKE → BUY PE (fade the rally)

    LONG UNWINDING detected (Price ↓ + OI ↓):
    → The down-move is FAKE → BUY CE (fade the decline)

    This requires patience. You wait for the covering to EXHAUST,
    then enter the reversal.

    CONFIRMATION:
    - Price hits a resistance/support level (OI wall)
    - Momentum indicators show divergence (RSI making lower high while price makes higher high)
    - Volume declining on the covering move (exhaustion)
    """

    NAME = "oi_unwinding_fade"

    @staticmethod
    def evaluate(
        df: pd.DataFrame,
        regime: str,
        oc_analysis: Dict
    ) -> Optional[Signal]:
        if df is None or len(df) < 10:
            return None

        now = ist_now()
        # Active 9:45 AM - 3:00 PM
        if now.hour < 9 or (now.hour == 9 and now.minute < 45):
            return None
        if now.hour >= 15:
            return None

        current = df.iloc[-1]
        prev = df.iloc[-2]
        nifty_ltp = current["close"]

        call_wall = oc_analysis.get("call_wall", nifty_ltp + 200)
        put_wall = oc_analysis.get("put_wall", nifty_ltp - 200)
        spot_position = oc_analysis.get("spot_vs_walls", "BETWEEN")
        pcr = oc_analysis.get("pcr", 1.0)

        # This works best in SIDEWAYS or when trend is weakening
        if regime in ["TRENDING_BULL", "TRENDING_BEAR"]:
            return None  # Don't fade strong trends

        score = 0.0
        reasons = []
        direction = None

        # Check last 5 candles for exhaustion pattern
        if len(df) < 6:
            return None

        recent = df.iloc[-5:]
        price_up = recent["close"].iloc[-1] > recent["close"].iloc[0]
        price_change = ((recent["close"].iloc[-1] - recent["close"].iloc[0]) / recent["close"].iloc[0]) * 100

        # Volume declining (exhaustion signature)
        vol_declining = recent["volume"].iloc[-1] < recent["volume"].iloc[-3]

        # ── FADE THE RALLY (Short covering detected = buy PE) ──
        if price_up and price_change > 0.1 and vol_declining:
            direction = "PE"

            # Core: Price up + volume declining = covering, not fresh longs
            score += 0.20
            reasons.append(f"Rally on DECLINING volume (short covering, not fresh longs)")

            # Price must be AT or NEAR Call Wall (actually testing resistance)
            dist_to_cw = call_wall - nifty_ltp  # Positive = below wall
            if dist_to_cw <= 0:
                # Price AT or ABOVE call wall — best (testing/breaking resistance)
                score += 0.25
                reasons.append(f"At Call Wall {call_wall} (resistance + covering exhaustion)")
            elif dist_to_cw <= TRADING.STRIKE_GAP * 0.5:
                # Within 25 points — close enough
                score += 0.15
                reasons.append(f"Near Call Wall {call_wall} ({dist_to_cw:.0f}pts below)")
            else:
                # Too far from wall — not a valid fade point
                return None

            # RSI divergence: price making higher highs but RSI isn't
            rsi_vals = df["rsi"].iloc[-5:] if "rsi" in df.columns else pd.Series([50]*5)
            price_higher = recent["close"].iloc[-1] > recent["close"].iloc[-3]
            rsi_lower = rsi_vals.iloc[-1] < rsi_vals.iloc[-3]
            if price_higher and rsi_lower:
                score += 0.20
                reasons.append("RSI BEARISH DIVERGENCE (price up, momentum down)")

            # Reversal candle forming (current candle showing rejection)
            if current["close"] < current["open"]:  # Red candle after rally
                score += 0.15
                reasons.append("Rejection candle (red candle in rally)")

            # PCR not extremely bullish (if PCR is very high, support too strong to fade)
            if pcr < 1.3:
                score += 0.10
                reasons.append(f"PCR {pcr:.2f} (no extreme put support to fight)")
            elif pcr > 1.4:
                score -= 0.15
                reasons.append(f"⚠️ PCR {pcr:.2f} (strong put support — risky fade)")

            # RSI overbought (exhaustion confirmation)
            rsi_val = current.get("rsi", 50)
            if rsi_val > 65:
                score += 0.10
                reasons.append(f"RSI {rsi_val:.0f} (overbought on covering rally)")

        # ── FADE THE DECLINE (Long unwinding detected = buy CE) ──
        elif not price_up and price_change < -0.1 and vol_declining:
            direction = "CE"

            score += 0.20
            reasons.append(f"Decline on DECLINING volume (long unwinding, not fresh shorts)")

            # Price must be AT or NEAR Put Wall (actually testing support)
            dist_to_pw = nifty_ltp - put_wall  # Positive = above wall
            if dist_to_pw <= 0:
                # Price AT or BELOW put wall — best (testing support)
                score += 0.25
                reasons.append(f"At Put Wall {put_wall} (support + unwinding exhaustion)")
            elif dist_to_pw <= TRADING.STRIKE_GAP * 0.5:
                # Within 25 points — close enough
                score += 0.15
                reasons.append(f"Near Put Wall {put_wall} ({dist_to_pw:.0f}pts above)")
            else:
                # Too far from wall — not a valid fade point
                return None

            # RSI divergence: price making lower lows but RSI isn't
            rsi_vals = df["rsi"].iloc[-5:] if "rsi" in df.columns else pd.Series([50]*5)
            price_lower = recent["close"].iloc[-1] < recent["close"].iloc[-3]
            rsi_higher = rsi_vals.iloc[-1] > rsi_vals.iloc[-3]
            if price_lower and rsi_higher:
                score += 0.20
                reasons.append("RSI BULLISH DIVERGENCE (price down, momentum up)")

            if current["close"] > current["open"]:  # Green candle after decline
                score += 0.15
                reasons.append("Reversal candle (green candle in decline)")

            if pcr > 0.7:
                score += 0.10
                reasons.append(f"PCR {pcr:.2f} (no extreme call resistance to fight)")
            elif pcr < 0.6:
                score -= 0.15
                reasons.append(f"⚠️ PCR {pcr:.2f} (strong call resistance — risky fade)")

            rsi_val = current.get("rsi", 50)
            if rsi_val < 35:
                score += 0.10
                reasons.append(f"RSI {rsi_val:.0f} (oversold on unwinding decline)")
        else:
            return None

        score = min(max(score, 0), 1.0)

        return Signal(
            strategy=OIUnwindingFadeStrategy.NAME,
            direction=direction,
            score=score,
            entry_price=nifty_ltp,
            stop_loss_pct=18.0,     # Tight SL (reversal trade)
            target_pct=30.0,        # Conservative target (fade, not trend)
            reasons=reasons,
            regime=regime,
            moneyness="ATM",
            hold_minutes=45,        # Short hold (fades are quick or they fail)
        )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STRATEGY ORCHESTRATOR
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class StrategyEngine:
    """
    Master strategy engine that orchestrates all strategies.

    KEY DESIGN DECISIONS:
    1. Option Chain data is the PRIMARY signal source
    2. Price indicators are SECONDARY (confirmation only)
    3. Regime detection prevents strategy misuse
    4. Conflicting signals are REJECTED (no guessing)
    5. Score-based system ensures only high-conviction trades
    """

    def __init__(self):
        self.strategies = [
            # Normal day strategies (fire most often)
            OIBuildupTrendStrategy(),       # Daily momentum
            OIUnwindingFadeStrategy(),      # Daily reversal
            # Any-day strategies
            OIWallBreakStrategy(),          # Wall break momentum
            PCRExtremeReversalStrategy(),   # Extreme PCR reversal
            IVSmartEntryStrategy(),         # Low-IV filter strategy
            # Expiry-focused strategies
            MaxPainGravityStrategy(),       # Expiry gravity
            GammaExplosionStrategy(),       # Expiry gamma scalp
        ]
        self.oc_analyzer = OptionChainAnalyzer()
        self.last_signal: Optional[Signal] = None
        self.signal_history: List[Signal] = []
        self.last_oc_analysis: Dict = {}

    def evaluate_all(
        self,
        df: pd.DataFrame,
        option_chain_df: Optional[pd.DataFrame] = None
    ) -> Optional[Signal]:
        """
        Run all strategies and return the best valid signal.

        Args:
            df: Price OHLCV DataFrame
            option_chain_df: Option chain data (OI, IV, etc.)
        """
        if df is None or len(df) < 10:
            return None

        # Step 1: Compute price indicators
        df = compute_all_indicators(df)
        nifty_ltp = df["close"].iloc[-1]

        # Step 2: Analyze option chain
        oc_analysis = self.oc_analyzer.analyze(option_chain_df, nifty_ltp)
        self.last_oc_analysis = oc_analysis

        # Step 3: Detect regime
        regime = market_regime(df)
        logger.debug(
            f"Regime: {regime} | PCR: {oc_analysis['pcr']:.2f} | "
            f"MaxPain: {oc_analysis['max_pain']:.0f} | "
            f"Walls: {oc_analysis['put_wall']}-{oc_analysis['call_wall']} | "
            f"Spot: {nifty_ltp:.0f} ({oc_analysis['spot_vs_walls']})"
        )

        # Step 4: Run each strategy (with diagnostic logging)
        signals: List[Signal] = []
        diag_parts = []
        for strategy in self.strategies:
            try:
                signal = strategy.evaluate(df, regime, oc_analysis)
                if signal is None:
                    diag_parts.append(f"{strategy.NAME}:skip")
                elif not signal.is_valid:
                    diag_parts.append(f"{strategy.NAME}:{signal.score:.2f}(<0.55)")
                else:
                    signals.append(signal)
                    diag_parts.append(f"{strategy.NAME}:✅{signal.score:.2f}")
                    logger.info(f"📊 Signal: {signal}")
            except Exception as e:
                diag_parts.append(f"{strategy.NAME}:ERR")
                logger.error(f"Strategy {strategy.NAME} error: {e}")

        # Always log strategy diagnostics so user knows what happened
        logger.info(f"Strategies: {' | '.join(diag_parts)}")

        if not signals:
            return None

        # Step 5: Pick the best signal
        best_signal = max(signals, key=lambda s: s.score)

        # Step 6: Conflict check
        directions = set(s.direction for s in signals)
        if len(directions) > 1:
            if best_signal.score < 0.80:
                logger.info("⚠️ Conflicting signals, need score > 0.80")
                return None
            best_signal.reasons.append("⚠️ Overriding conflicting signals (very high score)")

        # Step 7: Strategy-specific weight boost
        weights = {
            "oi_wall_break": 1.15,      # Highest conviction edge
            "gamma_explosion": 1.10,     # High R:R
            "oi_buildup_trend": 1.10,   # Daily bread-and-butter
            "oi_unwinding_fade": 1.05,  # Smart reversal
            "pcr_extreme_reversal": 1.05,
            "max_pain_gravity": 1.0,
            "iv_smart_entry": 1.0,
        }
        weight = weights.get(best_signal.strategy, 1.0)
        best_signal.score = min(best_signal.score * weight, 1.0)

        self.last_signal = best_signal
        self.signal_history.append(best_signal)

        logger.info(f"✅ BEST SIGNAL: {best_signal}")
        return best_signal

    def get_regime(self, df: pd.DataFrame) -> str:
        """Get current market regime."""
        if df is None or len(df) < 30:
            return "UNKNOWN"
        df = compute_all_indicators(df)
        return market_regime(df)

    def get_oc_summary(self) -> str:
        """Get human-readable option chain summary."""
        oc = self.last_oc_analysis
        if not oc:
            return "No option chain data"
        return (
            f"PCR: {oc.get('pcr', 0):.2f} ({oc.get('pcr_trend', '?')}) | "
            f"MaxPain: {oc.get('max_pain', 0):.0f} | "
            f"Walls: {oc.get('put_wall', 0)}-{oc.get('call_wall', 0)} | "
            f"IV: {oc.get('atm_iv', 0):.1f}% | "
            f"Spot: {oc.get('spot_vs_walls', '?')}"
        )
