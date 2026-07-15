from __future__ import annotations

from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

from .config import IST
from .indicators import add_indicators, normalize_candles
from .strategy import NiftyMomentumStrategy


def _past_bar_time(ts: pd.Timestamp, hhmm: str) -> bool:
    t = pd.Timestamp(f"{ts.date()} {hhmm}", tz=IST)
    return pd.Timestamp(ts) >= t


def run_underlying_signal_backtest(candles: pd.DataFrame, config: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, Any], pd.DataFrame]:
    """
    Signal-quality backtest using NIFTY underlying candles.

    This is NOT a full historical options backtest. It checks whether the entry logic
    catches directional NIFTY moves. For exact option P&L, import/buy historical
    option candles and extend this function with actual premium candles.
    """
    df = normalize_candles(candles)
    if df.empty:
        return pd.DataFrame(), {}, df

    s_cfg = config.get("strategy", {})
    risk_cfg = config.get("risk", {})
    df = add_indicators(df, int(s_cfg.get("rsi_period", 14)), int(s_cfg.get("swing_lookback", 5)))
    strategy = NiftyMomentumStrategy(config)

    trades: List[Dict[str, Any]] = []
    open_trade = None
    qty = int(risk_cfg.get("lots", 1)) * int(risk_cfg.get("lot_size", 75))
    target_r = float(risk_cfg.get("target_r_multiple", 1.5))
    min_proxy_risk_points = float(risk_cfg.get("proxy_min_underlying_risk_points", 20))

    for i in range(max(25, int(s_cfg.get("rsi_period", 14)) + 5), len(df)):
        hist = df.iloc[: i + 1].copy()
        bar = df.iloc[i]
        ts = pd.Timestamp(bar["datetime"])
        close = float(bar["close"])
        high = float(bar["high"])
        low = float(bar["low"])
        vwap = float(bar["vwap"])

        if open_trade is None:
            signal = strategy.evaluate(hist, require_option_confirmation=False)
            if signal.direction == "CE":
                raw_risk = close - float(bar["prev_swing_low"])
                risk_points = max(raw_risk, min_proxy_risk_points)
                open_trade = {
                    "entry_time": ts,
                    "direction": "CE",
                    "entry": close,
                    "sl": close - risk_points,
                    "target": close + risk_points * target_r,
                    "risk_points": risk_points,
                    "entry_reason": " | ".join(signal.reason),
                }
            elif signal.direction == "PE":
                raw_risk = float(bar["prev_swing_high"]) - close
                risk_points = max(raw_risk, min_proxy_risk_points)
                open_trade = {
                    "entry_time": ts,
                    "direction": "PE",
                    "entry": close,
                    "sl": close + risk_points,
                    "target": close - risk_points * target_r,
                    "risk_points": risk_points,
                    "entry_reason": " | ".join(signal.reason),
                }
            continue

        # Manage open proxy trade on underlying candles.
        direction = open_trade["direction"]
        exit_reason = None
        exit_price = None

        if direction == "CE":
            if low <= open_trade["sl"]:
                exit_price = open_trade["sl"]
                exit_reason = "SL"
            elif high >= open_trade["target"]:
                exit_price = open_trade["target"]
                exit_reason = "TARGET"
            elif close < vwap:
                exit_price = close
                exit_reason = "VWAP_REVERSAL"
        else:
            if high >= open_trade["sl"]:
                exit_price = open_trade["sl"]
                exit_reason = "SL"
            elif low <= open_trade["target"]:
                exit_price = open_trade["target"]
                exit_reason = "TARGET"
            elif close > vwap:
                exit_price = close
                exit_reason = "VWAP_REVERSAL"

        if exit_reason is None and _past_bar_time(ts, s_cfg.get("squareoff_time", "15:10")):
            exit_price = close
            exit_reason = "TIME_EXIT"

        if exit_reason:
            if direction == "CE":
                pnl_points = float(exit_price) - float(open_trade["entry"])
            else:
                pnl_points = float(open_trade["entry"]) - float(exit_price)
            trades.append(
                {
                    **open_trade,
                    "exit_time": ts,
                    "exit": float(exit_price),
                    "exit_reason": exit_reason,
                    "pnl_points": pnl_points,
                    "pnl_rupees_proxy": pnl_points * qty,
                }
            )
            open_trade = None

    trades_df = pd.DataFrame(trades)
    if trades_df.empty:
        metrics = {
            "trades": 0,
            "win_rate": 0,
            "net_points": 0,
            "net_rupees_proxy": 0,
            "profit_factor": 0,
            "max_drawdown_points": 0,
        }
        return trades_df, metrics, df

    trades_df["equity_points"] = trades_df["pnl_points"].cumsum()
    wins = trades_df[trades_df["pnl_points"] > 0]
    losses = trades_df[trades_df["pnl_points"] <= 0]
    gross_profit = float(wins["pnl_points"].sum())
    gross_loss = abs(float(losses["pnl_points"].sum()))
    equity = trades_df["equity_points"]
    dd = equity - equity.cummax()
    metrics = {
        "trades": int(len(trades_df)),
        "wins": int(len(wins)),
        "losses": int(len(losses)),
        "win_rate": round(float(len(wins) / len(trades_df) * 100), 2),
        "net_points": round(float(trades_df["pnl_points"].sum()), 2),
        "net_rupees_proxy": round(float(trades_df["pnl_rupees_proxy"].sum()), 2),
        "avg_points": round(float(trades_df["pnl_points"].mean()), 2),
        "profit_factor": round(gross_profit / gross_loss, 2) if gross_loss else np.inf,
        "max_drawdown_points": round(float(dd.min()), 2),
    }
    return trades_df, metrics, df
