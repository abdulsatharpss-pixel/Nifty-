from __future__ import annotations

from datetime import timedelta
from typing import Optional

import numpy as np
import pandas as pd

from .config import IST, now_ist


REQUIRED_COLS = ["datetime", "open", "high", "low", "close", "volume"]


def normalize_candles(df: pd.DataFrame) -> pd.DataFrame:
    """Return a clean candle DataFrame with expected columns and IST datetimes."""
    if df is None or df.empty:
        return pd.DataFrame(columns=REQUIRED_COLS)

    out = df.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]

    if "date" in out.columns and "datetime" not in out.columns:
        out = out.rename(columns={"date": "datetime"})
    if "time" in out.columns and "datetime" not in out.columns:
        out = out.rename(columns={"time": "datetime"})

    missing = [c for c in REQUIRED_COLS if c not in out.columns]
    if missing:
        raise ValueError(f"Missing candle columns: {missing}. Required: {REQUIRED_COLS}")

    out["datetime"] = pd.to_datetime(out["datetime"])
    if out["datetime"].dt.tz is None:
        out["datetime"] = out["datetime"].dt.tz_localize(IST)
    else:
        out["datetime"] = out["datetime"].dt.tz_convert(IST)

    for col in ["open", "high", "low", "close", "volume"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.dropna(subset=["datetime", "open", "high", "low", "close"])
    out["volume"] = out["volume"].fillna(0)
    out = out.sort_values("datetime").drop_duplicates("datetime", keep="last")
    return out[REQUIRED_COLS].reset_index(drop=True)


def add_vwap(df: pd.DataFrame) -> pd.DataFrame:
    out = normalize_candles(df)
    if out.empty:
        out["vwap"] = []
        return out

    # Intraday VWAP resets each trading day.
    typical_price = (out["high"] + out["low"] + out["close"]) / 3
    out["session"] = out["datetime"].dt.date
    pv = typical_price * out["volume"].replace(0, np.nan)
    out["cum_pv"] = pv.groupby(out["session"]).cumsum()
    out["cum_vol"] = out["volume"].replace(0, np.nan).groupby(out["session"]).cumsum()
    out["vwap"] = out["cum_pv"] / out["cum_vol"]

    # If index volume is unavailable/zero, fallback to expanding typical price mean.
    fallback = typical_price.groupby(out["session"]).expanding().mean().reset_index(level=0, drop=True)
    out["vwap"] = out["vwap"].fillna(fallback)
    return out.drop(columns=["session", "cum_pv", "cum_vol"])


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    # Wilder smoothing.
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    value = 100 - (100 / (1 + rs))
    return value.fillna(50)


def add_indicators(df: pd.DataFrame, rsi_period: int = 14, swing_lookback: int = 5) -> pd.DataFrame:
    out = add_vwap(df)
    if out.empty:
        return out
    out["rsi"] = rsi(out["close"], rsi_period)
    out["prev_swing_high"] = out["high"].rolling(swing_lookback, min_periods=1).max().shift(1)
    out["prev_swing_low"] = out["low"].rolling(swing_lookback, min_periods=1).min().shift(1)
    out["prev_high"] = out["high"].shift(1)
    out["prev_low"] = out["low"].shift(1)
    out["prev_close"] = out["close"].shift(1)
    return out


def remove_incomplete_last_candle(df: pd.DataFrame, resolution: str | int = "5") -> pd.DataFrame:
    """Drop the current unclosed candle, if present."""
    out = normalize_candles(df)
    if out.empty:
        return out
    try:
        minutes = int(resolution)
    except Exception:
        # Daily or non-minute resolutions: do nothing.
        return out
    now = now_ist()
    candle_end = out["datetime"] + pd.to_timedelta(minutes, unit="m")
    return out[candle_end <= now].reset_index(drop=True)


def candle_window_today(df: pd.DataFrame, start_hhmm: str, end_hhmm: str) -> pd.DataFrame:
    out = normalize_candles(df)
    if out.empty:
        return out
    last_date = out["datetime"].iloc[-1].date()
    start = pd.Timestamp(f"{last_date} {start_hhmm}", tz=IST)
    end = pd.Timestamp(f"{last_date} {end_hhmm}", tz=IST)
    return out[(out["datetime"] >= start) & (out["datetime"] < end)]
