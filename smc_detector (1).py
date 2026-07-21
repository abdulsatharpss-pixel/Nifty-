"""
╔══════════════════════════════════════════════════════════════════╗
║          SMART MONEY CONCEPTS DETECTOR v3                        ║
║          Order Block + FVG Confluence + 1-Min CHoCH Entry        ║
║                                                                  ║
║  v3 LOGIC:                                                       ║
║  1. Detect ORDER BLOCKS (OB) on 5-min                           ║
║  2. Detect FVGs on 5-min                                        ║
║  3. FVG is VALID only if an OB is nearby (within 2× ATR)        ║
║  4. Trade zone = OB + FVG confluence area                       ║
║  5. Entry: price returns to confluence zone + 1-min CHoCH        ║
║                                                                  ║
║  ORDER BLOCK DEFINITION:                                         ║
║  ─ Bullish OB: last BEARISH candle before a strong bullish move  ║
║    (institutions bought at that red candle — it's hidden demand)  ║
║  ─ Bearish OB: last BULLISH candle before a strong bearish move  ║
║    (institutions sold at that green candle — it's hidden supply)  ║
║                                                                  ║
║  The OB is the CAUSE. The FVG is the EFFECT (imbalance left      ║
║  behind by the aggressive move). When price returns to the       ║
║  OB+FVG area, institutions defend their position → price        ║
║  bounces in the original direction.                              ║
╚══════════════════════════════════════════════════════════════════╝
"""

from dataclasses import dataclass, field
from typing import List, Optional, Dict
from datetime import datetime
import numpy as np
import pandas as pd

from ist import now as ist_now
from indicators import atr as calc_atr
from logger_setup import setup_logger

logger = setup_logger("SMC")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# DATA STRUCTURES
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@dataclass
class OrderBlock:
    """An Order Block detected on 5-min chart."""
    direction: str          # "BULL" (bullish OB = demand) or "BEAR" (bearish OB = supply)
    top: float              # OB high (candle high)
    bottom: float           # OB low (candle low)
    body_top: float         # OB body top (max of open/close)
    body_bottom: float      # OB body bottom (min of open/close)
    move_strength: float    # ATR multiple of the move AFTER the OB
    volume_ratio: float     # Volume on OB candle vs average
    index: int              # Candle index in dataframe
    created_at: datetime = field(default_factory=ist_now)
    mitigated: bool = False

    @property
    def midline(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return self.top - self.bottom


@dataclass
class FVGZone:
    """A Fair Value Gap + associated Order Block."""
    direction: str          # "BULL" or "BEAR"
    top: float              # FVG top
    bottom: float           # FVG bottom
    midline: float
    ob: Optional[OrderBlock]  # The validating Order Block (None if no OB nearby)
    # Confluence zone = where OB and FVG overlap/meet
    conf_top: float         # Trade zone top (union of OB + FVG)
    conf_bottom: float      # Trade zone bottom
    sweep_level: float      # Liquidity sweep level (if detected)
    displacement_size: float
    target: float
    score: float = 0.0
    reasons: List[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=ist_now)
    mitigated: bool = False
    traded: bool = False

    @property
    def is_active(self) -> bool:
        if self.mitigated or self.traded:
            return False
        return (ist_now() - self.created_at).total_seconds() / 60 < 120  # 2 hours

    @property
    def age_minutes(self) -> float:
        return (ist_now() - self.created_at).total_seconds() / 60

    @property
    def has_ob(self) -> bool:
        return self.ob is not None


@dataclass
class SMCSignal:
    direction: str          # "CE" or "PE"
    entry_price: float
    sl_price: float
    target1: float
    target2: float
    fvg_zone: FVGZone
    choch_price: float
    score: float
    reasons: List[str] = field(default_factory=list)
    timestamp: datetime = field(default_factory=ist_now)

    @property
    def sl_points(self) -> float:
        return abs(self.entry_price - self.sl_price)

    @property
    def rr_ratio(self) -> float:
        if self.sl_points == 0: return 0
        return abs(self.target2 - self.entry_price) / self.sl_points

    @property
    def is_valid(self) -> bool:
        return self.score >= 0.50 and self.rr_ratio >= 1.5


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SWING DETECTION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_swings(df: pd.DataFrame, lookback: int = 3) -> List[Dict]:
    """Detect swing highs and lows."""
    swings = []
    if len(df) < lookback * 2 + 1:
        return swings
    highs = df["high"].values
    lows = df["low"].values
    for i in range(lookback, len(df) - lookback):
        window_h = highs[max(0, i-lookback):min(len(highs), i+lookback+1)]
        window_l = lows[max(0, i-lookback):min(len(lows), i+lookback+1)]
        if highs[i] == max(window_h):
            swings.append({"type": "SH", "price": float(highs[i]), "index": i})
        if lows[i] == min(window_l):
            swings.append({"type": "SL", "price": float(lows[i]), "index": i})
    return swings


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ORDER BLOCK DETECTION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_order_blocks(df: pd.DataFrame, atr_val: float) -> List[OrderBlock]:
    """
    Detect Order Blocks on 5-min chart.

    BULLISH OB: The last BEARISH (red) candle before a strong BULLISH move.
      - Candle[i] is red (close < open)
      - Candle[i+1] or [i+1..i+3] move strongly upward (> 1× ATR)
      - The red candle = institutional accumulation (they bought here)

    BEARISH OB: The last BULLISH (green) candle before a strong BEARISH move.
      - Candle[i] is green (close > open)
      - Candle[i+1] or [i+1..i+3] move strongly downward (> 1× ATR)
      - The green candle = institutional distribution (they sold here)
    """
    obs = []
    if len(df) < 6 or atr_val <= 0:
        return obs

    vol_avg = df["volume"].rolling(20).mean()

    for i in range(2, len(df) - 3):
        candle = df.iloc[i]
        c_open = candle["open"]
        c_close = candle["close"]
        c_high = candle["high"]
        c_low = candle["low"]
        c_body = abs(c_close - c_open)
        c_range = c_high - c_low
        if c_range <= 0:
            continue

        # Volume ratio
        avg_v = vol_avg.iloc[i] if i < len(vol_avg) and not np.isnan(vol_avg.iloc[i]) else 1
        v_ratio = candle["volume"] / avg_v if avg_v > 0 else 1.0

        # ── BULLISH OB: red candle → followed by strong up move ──
        if c_close < c_open:  # Red candle
            # Check move AFTER this candle (next 1-3 candles)
            move_high = max(df["high"].iloc[i+1:min(i+4, len(df))])
            move_up = move_high - c_low
            up_mult = move_up / atr_val

            if up_mult >= 1.0:
                # Verify the next candle(s) are actually bullish
                next_c = df.iloc[i+1]
                if next_c["close"] > next_c["open"]:  # Next candle is green
                    obs.append(OrderBlock(
                        direction="BULL",
                        top=float(c_high), bottom=float(c_low),
                        body_top=float(c_open), body_bottom=float(c_close),  # Red: open > close
                        move_strength=float(up_mult),
                        volume_ratio=float(v_ratio),
                        index=i,
                    ))

        # ── BEARISH OB: green candle → followed by strong down move ──
        elif c_close > c_open:  # Green candle
            move_low = min(df["low"].iloc[i+1:min(i+4, len(df))])
            move_down = c_high - move_low
            down_mult = move_down / atr_val

            if down_mult >= 1.0:
                next_c = df.iloc[i+1]
                if next_c["close"] < next_c["open"]:  # Next candle is red
                    obs.append(OrderBlock(
                        direction="BEAR",
                        top=float(c_high), bottom=float(c_low),
                        body_top=float(c_close), body_bottom=float(c_open),  # Green: close > open
                        move_strength=float(down_mult),
                        volume_ratio=float(v_ratio),
                        index=i,
                    ))

    return obs


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# FVG DETECTION + OB VALIDATION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def find_validated_fvg_zones(df: pd.DataFrame) -> List[Dict]:
    """
    Find FVGs that are VALIDATED by a nearby Order Block.
    FVGs without a nearby OB are DISCARDED.

    Steps:
      1. Detect all Order Blocks
      2. Detect all FVGs
      3. For each FVG, check if an OB exists within 2× ATR distance
      4. Only keep FVGs with a validating OB
      5. Build confluence zone (OB + FVG overlap area)
    """
    zones = []
    if len(df) < 10:
        return zones

    atr_vals = calc_atr(df, 14)
    swings = detect_swings(df, lookback=3)
    swing_lows = [s for s in swings if s["type"] == "SL"]
    swing_highs = [s for s in swings if s["type"] == "SH"]

    # Step 1: Detect all Order Blocks
    atr_last = float(atr_vals.iloc[-1]) if len(atr_vals) > 0 and not np.isnan(atr_vals.iloc[-1]) else 1.0
    if atr_last <= 0:
        atr_last = 1.0
    all_obs = detect_order_blocks(df, atr_last)

    bull_obs = [ob for ob in all_obs if ob.direction == "BULL"]
    bear_obs = [ob for ob in all_obs if ob.direction == "BEAR"]

    # Step 2 + 3 + 4: Detect FVGs and validate against OBs
    for i in range(4, len(df)):
        atr_val = float(atr_vals.iloc[i]) if i < len(atr_vals) and not np.isnan(atr_vals.iloc[i]) else atr_last
        if atr_val <= 0:
            atr_val = atr_last

        # ── BULLISH FVG: candle[i-2].high < candle[i].low ──
        if df["high"].iloc[i-2] < df["low"].iloc[i]:
            fvg_top = float(df["low"].iloc[i])
            fvg_bottom = float(df["high"].iloc[i-2])
            fvg_gap = fvg_top - fvg_bottom

            if fvg_gap < atr_val * 0.10:
                continue  # Too small

            # Displacement candle must be strong
            disp = df.iloc[i-1]
            body = abs(disp["close"] - disp["open"])
            rng = disp["high"] - disp["low"]
            if rng <= 0 or body / rng < 0.45:
                continue

            # ── FIND VALIDATING OB ──
            # Bullish FVG needs a Bullish OB nearby (below or overlapping the FVG)
            # OB should be within 2× ATR distance from FVG bottom
            validating_ob = None
            max_dist = atr_val * 2.0
            best_dist = float("inf")

            for ob in bull_obs:
                # OB must be BEFORE the FVG (ob.index < i-2)
                if ob.index >= i - 1:
                    continue
                # OB must not be too old (within 20 candles)
                if i - ob.index > 20:
                    continue
                # Distance: OB top should be near or below FVG bottom
                dist = abs(ob.midline - fvg_bottom)
                # OB can overlap with FVG or be just below it
                if dist <= max_dist and dist < best_dist:
                    # Verify OB is in the right position (below or overlapping FVG)
                    if ob.top >= fvg_bottom - max_dist:
                        validating_ob = ob
                        best_dist = dist

            if validating_ob is None:
                continue  # NO OB nearby → FVG is invalid, skip it

            # ── BUILD CONFLUENCE ZONE ──
            # Confluence = union of OB and FVG range (the area where both exist)
            conf_bottom = min(fvg_bottom, validating_ob.bottom)
            conf_top = max(fvg_top, validating_ob.top)

            # Check for sweep in recent candles
            sweep_found = False
            sweep_level = 0.0
            for j in range(max(0, i-12), i-1):
                candle_j = df.iloc[j]
                for sl in swing_lows:
                    if sl["index"] < j and sl["index"] > j - 15:
                        if candle_j["low"] < sl["price"]:
                            sweep_found = True
                            sweep_level = sl["price"]
                            break
                if sweep_found:
                    break

            # Find target
            target_candidates = [s["price"] for s in swing_highs
                                 if s["price"] > df["close"].iloc[i] and s["index"] < i]
            target = target_candidates[-1] if target_candidates else df["close"].iloc[i] + atr_val * 3

            # Score
            score = 0.0
            reasons = []

            score += 0.15
            reasons.append(f"Bull FVG [{fvg_bottom:.0f}-{fvg_top:.0f}]")

            # OB validation bonus (this is the KEY differentiator)
            score += 0.20
            ob_dist_str = f"{best_dist:.0f}pts" if best_dist > 1 else "overlapping"
            reasons.append(f"OB [{validating_ob.bottom:.0f}-{validating_ob.top:.0f}] {ob_dist_str}")

            # OB strength
            if validating_ob.move_strength > 2.0:
                score += 0.15
                reasons.append(f"Strong OB ({validating_ob.move_strength:.1f}x ATR)")
            elif validating_ob.move_strength > 1.5:
                score += 0.10

            # OB volume
            if validating_ob.volume_ratio > 1.3:
                score += 0.10
                reasons.append("High volume on OB")

            if sweep_found:
                score += 0.15
                reasons.append(f"Sweep @ {sweep_level:.0f}")

            disp_mult = rng / atr_val
            if disp_mult > 1.5:
                score += 0.10
                reasons.append(f"Displacement {disp_mult:.1f}x ATR")
            elif disp_mult > 1.0:
                score += 0.05

            vol_avg = df["volume"].iloc[max(0,i-20):i].mean()
            if vol_avg > 0 and disp["volume"] > vol_avg * 1.3:
                score += 0.05

            if score >= 0.40:
                zones.append({
                    "direction": "BULL",
                    "fvg_top": fvg_top, "fvg_bottom": fvg_bottom,
                    "midline": (fvg_top + fvg_bottom) / 2,
                    "ob": validating_ob,
                    "conf_top": conf_top, "conf_bottom": conf_bottom,
                    "sweep_level": sweep_level,
                    "target": float(target),
                    "score": score, "index": i,
                    "reasons": reasons,
                })

        # ── BEARISH FVG: candle[i-2].low > candle[i].high ──
        if df["low"].iloc[i-2] > df["high"].iloc[i]:
            fvg_top = float(df["low"].iloc[i-2])
            fvg_bottom = float(df["high"].iloc[i])
            fvg_gap = fvg_top - fvg_bottom

            if fvg_gap < atr_val * 0.10:
                continue

            disp = df.iloc[i-1]
            body = abs(disp["close"] - disp["open"])
            rng = disp["high"] - disp["low"]
            if rng <= 0 or body / rng < 0.45:
                continue

            # FIND VALIDATING OB (Bearish OB — above or overlapping FVG)
            validating_ob = None
            max_dist = atr_val * 2.0
            best_dist = float("inf")

            for ob in bear_obs:
                if ob.index >= i - 1:
                    continue
                if i - ob.index > 20:
                    continue
                dist = abs(ob.midline - fvg_top)
                if dist <= max_dist and dist < best_dist:
                    if ob.bottom <= fvg_top + max_dist:
                        validating_ob = ob
                        best_dist = dist

            if validating_ob is None:
                continue  # NO OB nearby → skip

            conf_bottom = min(fvg_bottom, validating_ob.bottom)
            conf_top = max(fvg_top, validating_ob.top)

            sweep_found = False
            sweep_level = 0.0
            for j in range(max(0, i-12), i-1):
                candle_j = df.iloc[j]
                for sh in swing_highs:
                    if sh["index"] < j and sh["index"] > j - 15:
                        if candle_j["high"] > sh["price"]:
                            sweep_found = True
                            sweep_level = sh["price"]
                            break
                if sweep_found:
                    break

            target_candidates = [s["price"] for s in swing_lows
                                 if s["price"] < df["close"].iloc[i] and s["index"] < i]
            target = target_candidates[-1] if target_candidates else df["close"].iloc[i] - atr_val * 3

            score = 0.0
            reasons = []
            score += 0.15
            reasons.append(f"Bear FVG [{fvg_bottom:.0f}-{fvg_top:.0f}]")

            score += 0.20
            ob_dist_str = f"{best_dist:.0f}pts" if best_dist > 1 else "overlapping"
            reasons.append(f"OB [{validating_ob.bottom:.0f}-{validating_ob.top:.0f}] {ob_dist_str}")

            if validating_ob.move_strength > 2.0:
                score += 0.15
                reasons.append(f"Strong OB ({validating_ob.move_strength:.1f}x ATR)")
            elif validating_ob.move_strength > 1.5:
                score += 0.10

            if validating_ob.volume_ratio > 1.3:
                score += 0.10
                reasons.append("High volume on OB")

            if sweep_found:
                score += 0.15
                reasons.append(f"Sweep @ {sweep_level:.0f}")

            disp_mult = rng / atr_val
            if disp_mult > 1.5:
                score += 0.10
            elif disp_mult > 1.0:
                score += 0.05

            vol_avg = df["volume"].iloc[max(0,i-20):i].mean()
            if vol_avg > 0 and disp["volume"] > vol_avg * 1.3:
                score += 0.05

            if score >= 0.40:
                zones.append({
                    "direction": "BEAR",
                    "fvg_top": fvg_top, "fvg_bottom": fvg_bottom,
                    "midline": (fvg_top + fvg_bottom) / 2,
                    "ob": validating_ob,
                    "conf_top": conf_top, "conf_bottom": conf_bottom,
                    "sweep_level": sweep_level,
                    "target": float(target),
                    "score": score, "index": i,
                    "reasons": reasons,
                })

    return zones


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1-MIN CHoCH CONFIRMATION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_1min_choch(df_1m: pd.DataFrame, direction: str) -> Optional[Dict]:
    """1-min Change of Character for entry confirmation."""
    if len(df_1m) < 8:
        return None
    recent = df_1m.iloc[-12:]
    if len(recent) < 6:
        return None

    highs = recent["high"].values
    lows = recent["low"].values
    closes = recent["close"].values

    if direction == "BULL":
        min_idx = int(np.argmin(lows[:max(4, len(lows)-3)]))
        min_val = lows[min_idx]

        for j in range(min_idx + 1, len(lows)):
            if lows[j] > min_val + 2:
                interim_high = max(highs[min_idx:j+1])
                if closes[-1] > interim_high and closes[-1] > recent.iloc[-1]["open"]:
                    body = abs(recent.iloc[-1]["close"] - recent.iloc[-1]["open"])
                    rng = recent.iloc[-1]["high"] - recent.iloc[-1]["low"]
                    if rng > 0 and body / rng > 0.4:
                        return {"type": "BULL_CHOCH", "entry": float(closes[-1]),
                                "sl": float(lows[j]), "choch_level": float(interim_high),
                                "body_pct": body / rng}
                break

    elif direction == "BEAR":
        max_idx = int(np.argmax(highs[:max(4, len(highs)-3)]))
        max_val = highs[max_idx]

        for j in range(max_idx + 1, len(highs)):
            if highs[j] < max_val - 2:
                interim_low = min(lows[max_idx:j+1])
                if closes[-1] < interim_low and closes[-1] < recent.iloc[-1]["open"]:
                    body = abs(recent.iloc[-1]["close"] - recent.iloc[-1]["open"])
                    rng = recent.iloc[-1]["high"] - recent.iloc[-1]["low"]
                    if rng > 0 and body / rng > 0.4:
                        return {"type": "BEAR_CHOCH", "entry": float(closes[-1]),
                                "sl": float(highs[j]), "choch_level": float(interim_low),
                                "body_pct": body / rng}
                break

    return None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# SMC ENGINE
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

class SMCEngine:
    def __init__(self):
        self.active_zones: List[FVGZone] = []
        self.last_signal: Optional[SMCSignal] = None
        self.max_zones = 6

    def scan_5min(self, df_5m: pd.DataFrame) -> List[FVGZone]:
        """Scan 5-min for OB-validated FVG zones."""
        if df_5m is None or len(df_5m) < 10:
            return self.active_zones

        self.active_zones = [z for z in self.active_zones if z.is_active]

        raw_zones = find_validated_fvg_zones(df_5m)

        for rz in raw_zones:
            is_dup = any(abs(z.midline - rz["midline"]) < 15 for z in self.active_zones)
            if is_dup:
                continue

            zone = FVGZone(
                direction=rz["direction"],
                top=rz["fvg_top"], bottom=rz["fvg_bottom"],
                midline=rz["midline"],
                ob=rz["ob"],
                conf_top=rz["conf_top"], conf_bottom=rz["conf_bottom"],
                sweep_level=rz["sweep_level"],
                displacement_size=0, target=rz["target"],
                score=rz["score"],
                reasons=rz["reasons"],
            )

            if len(self.active_zones) < self.max_zones:
                self.active_zones.append(zone)
                ob_info = f"OB[{zone.ob.bottom:.0f}-{zone.ob.top:.0f}]" if zone.ob else "no OB"
                logger.info(
                    f"🎯 SMC: {zone.direction} FVG[{zone.bottom:.0f}-{zone.top:.0f}] "
                    f"+ {ob_info} | Conf[{zone.conf_bottom:.0f}-{zone.conf_top:.0f}] "
                    f"score={zone.score:.2f} | {', '.join(rz['reasons'][:4])}"
                )

        # Check mitigated
        if len(df_5m) > 0:
            price = float(df_5m["close"].iloc[-1])
            for z in self.active_zones:
                if z.direction == "BULL" and price < z.conf_bottom - (z.conf_top - z.conf_bottom):
                    z.mitigated = True
                elif z.direction == "BEAR" and price > z.conf_top + (z.conf_top - z.conf_bottom):
                    z.mitigated = True

        return self.active_zones

    def check_1min_entry(self, df_1m: pd.DataFrame, nifty_ltp: float,
                         oc_analysis: Optional[Dict] = None) -> Optional[SMCSignal]:
        """Check 1-min for CHoCH entry inside OB+FVG confluence zone."""
        if df_1m is None or len(df_1m) < 8 or not self.active_zones:
            return None

        for zone in self.active_zones:
            if not zone.is_active:
                continue

            # Price must be inside or near the CONFLUENCE zone (OB + FVG)
            conf_h = zone.conf_top - zone.conf_bottom
            buffer = conf_h * 0.3
            near = (zone.conf_bottom - buffer) <= nifty_ltp <= (zone.conf_top + buffer)
            if not near:
                continue

            choch_dir = "BULL" if zone.direction == "BULL" else "BEAR"
            choch = detect_1min_choch(df_1m, choch_dir)
            if choch is None:
                continue

            score = zone.score
            reasons = list(zone.reasons)  # Copy zone reasons
            reasons.append(f"1m CHoCH @ {choch['choch_level']:.0f}")

            # Bonus: price is inside FVG specifically
            in_fvg = zone.bottom <= nifty_ltp <= zone.top
            if in_fvg:
                score += 0.10
                reasons.append("Price IN FVG")

            # Bonus: price is inside OB specifically
            if zone.ob:
                in_ob = zone.ob.bottom <= nifty_ltp <= zone.ob.top
                if in_ob:
                    score += 0.10
                    reasons.append("Price IN Order Block")

            # OI confirmation
            if oc_analysis:
                pcr = oc_analysis.get("pcr", 1.0)
                if zone.direction == "BULL" and pcr > 0.9:
                    score += 0.05
                elif zone.direction == "BEAR" and pcr < 1.1:
                    score += 0.05

            entry = choch["entry"]
            sl = choch["sl"]
            target2 = zone.target
            target1 = entry + (target2 - entry) * 0.5

            risk = abs(entry - sl)
            rr = abs(target2 - entry) / risk if risk > 0 else 0
            reasons.append(f"R:R=1:{rr:.1f}")

            direction = "CE" if zone.direction == "BULL" else "PE"
            signal = SMCSignal(
                direction=direction, entry_price=entry, sl_price=sl,
                target1=target1, target2=target2, fvg_zone=zone,
                choch_price=choch["choch_level"], score=min(score, 1.0),
                reasons=reasons,
            )

            if signal.is_valid:
                zone.traded = True
                self.last_signal = signal
                ob_info = f"OB[{zone.ob.bottom:.0f}-{zone.ob.top:.0f}]" if zone.ob else ""
                logger.info(
                    f"🏦 SMC ENTRY: {direction} Score:{score:.2f} R:R=1:{rr:.1f} "
                    f"FVG[{zone.bottom:.0f}-{zone.top:.0f}] {ob_info}"
                )
                return signal

        return None

    def get_active_zones_summary(self) -> str:
        active = [z for z in self.active_zones if z.is_active]
        if not active:
            return "No active SMC zones"
        parts = []
        for z in active:
            ob = f"+OB" if z.has_ob else ""
            parts.append(
                f"{'🟢' if z.direction=='BULL' else '🔴'} "
                f"FVG[{z.bottom:.0f}-{z.top:.0f}]{ob} s:{z.score:.2f} {z.age_minutes:.0f}m"
            )
        return " | ".join(parts)

    def get_zones_for_dashboard(self) -> List[Dict]:
        """Zones as dicts for structured dashboard display."""
        return [{
            "type": "DEMAND" if z.direction == "BULL" else "SUPPLY",
            "direction": z.direction,
            "fvg_top": z.top,
            "fvg_bottom": z.bottom,
            "conf_top": z.conf_top,
            "conf_bottom": z.conf_bottom,
            "has_ob": z.has_ob,
            "ob_top": z.ob.top if z.ob else 0,
            "ob_bottom": z.ob.bottom if z.ob else 0,
            "ob_strength": z.ob.move_strength if z.ob else 0,
            "sweep": z.sweep_level,
            "score": z.score,
            "age_min": z.age_minutes,
            "reasons": z.reasons if hasattr(z, 'reasons') else [],
        } for z in self.active_zones if z.is_active]
