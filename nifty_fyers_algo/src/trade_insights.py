from __future__ import annotations

from typing import Any, Dict

import pandas as pd


def _money(value: Any) -> str:
    try:
        return f"₹{float(value):,.0f}"
    except Exception:
        return "₹0"


def _lower(text: Any) -> str:
    return str(text or "").lower()


def classify_reason(event: str, message: str) -> Dict[str, str]:
    msg = _lower(message)
    event_u = str(event or "").upper()

    if "two consecutive" in msg:
        return {
            "reason_summary": "Momentum failure detected",
            "system_behavior": "Exited early because the underlying printed two candles against the position.",
            "recommendation": "Avoid immediate re-entry in the same direction until a fresh high-score signal appears.",
        }
    if "vwap" in msg and ("below" in msg or "above" in msg or "lost" in msg):
        return {
            "reason_summary": "VWAP trend invalidation",
            "system_behavior": "Exited because the underlying failed the VWAP trend filter.",
            "recommendation": "Wait for VWAP reclaim/rejection confirmation before considering another trade.",
        }
    if "sl" in msg or "stop" in msg or "trailing" in msg:
        return {
            "reason_summary": "Stop-loss / trailing-stop exit",
            "system_behavior": "Risk manager closed the trade as per predefined stop logic.",
            "recommendation": "Review whether the entry was late or if the SL percentage needs adjustment after enough samples.",
        }
    if "target" in msg or "profit achieved" in msg:
        return {
            "reason_summary": "Target/profit exit",
            "system_behavior": "Trade reached the configured profit objective or profit lock.",
            "recommendation": "Good trade. Track whether trailing gives back too much versus fixed target booking.",
        }
    if "square-off" in msg or "time exit" in msg or "time" in msg:
        return {
            "reason_summary": "Time-based exit",
            "system_behavior": "Trade was closed to avoid late-session premium decay and overnight risk.",
            "recommendation": "Check if late exits are reducing profit; consider earlier time-exit after more samples.",
        }
    if "manual" in msg or "broker" in msg:
        return {
            "reason_summary": "Manual/broker reconciliation exit",
            "system_behavior": "Position was manually closed or broker/local state was reconciled.",
            "recommendation": "Prefer dashboard square-off for cleaner logs unless emergency action is needed.",
        }
    if event_u in {"ENTRY", "STRADDLE_ENTRY", "PET_ENTRY"}:
        return {
            "reason_summary": "Entry accepted by strategy engine",
            "system_behavior": "Signal passed strategy, risk and execution checks.",
            "recommendation": "Let the system manage SL/target/trailing. Avoid manual interference unless risk changes.",
        }
    return {
        "reason_summary": "Event logged",
        "system_behavior": "System recorded this event for audit and reporting.",
        "recommendation": "Review in context with strategy score and market condition.",
    }


def pnl_quality(pnl: Any) -> Dict[str, str]:
    try:
        value = float(pnl)
    except Exception:
        value = 0.0

    if value > 0:
        if value >= 1300:
            return {"quality": "Strong profitable exit", "loss_size": "No loss", "verdict": "Positive trade outcome."}
        return {"quality": "Profitable / controlled exit", "loss_size": "No loss", "verdict": "Positive, but review whether target capture can improve."}
    if value == 0:
        return {"quality": "Breakeven exit", "loss_size": "Flat", "verdict": "Capital preserved."}
    abs_loss = abs(value)
    if abs_loss <= 500:
        return {"quality": "Protective small-loss exit", "loss_size": "Small controlled loss", "verdict": "Good capital protection."}
    if abs_loss <= 1500:
        return {"quality": "Moderate-loss exit", "loss_size": "Moderate loss", "verdict": "Acceptable if within planned risk; review entry quality."}
    return {"quality": "Large-loss exit", "loss_size": "Large loss", "verdict": "Needs review before scaling live size."}


def time_context(timestamp: Any) -> Dict[str, str]:
    try:
        ts = pd.to_datetime(timestamp)
        hhmm = ts.strftime("%H:%M")
        minutes = int(ts.hour) * 60 + int(ts.minute)
    except Exception:
        return {"time_context": "Time unavailable", "time_warning": ""}

    if 11 * 60 + 30 <= minutes <= 13 * 60 + 15:
        return {
            "time_context": f"{hhmm} IST — midday chop zone",
            "time_warning": "Midday option buying often suffers from slow movement and premium decay.",
        }
    if 9 * 60 + 30 <= minutes <= 11 * 60 + 15:
        return {"time_context": f"{hhmm} IST — morning momentum window", "time_warning": ""}
    if 13 * 60 + 30 <= minutes <= 14 * 60 + 30:
        return {"time_context": f"{hhmm} IST — afternoon momentum window", "time_warning": ""}
    return {"time_context": f"{hhmm} IST", "time_warning": ""}


def build_trade_insight(
    event: str,
    direction: str = "",
    pnl: Any = 0,
    message: str = "",
    timestamp: Any = None,
    strategy_name: str = "",
    signal_score: Any = 0,
) -> Dict[str, str]:
    event_u = str(event or "").upper()
    reason = classify_reason(event_u, message)
    quality = pnl_quality(pnl) if event_u in {"EXIT", "STRADDLE_EXIT", "PET_EXIT"} else {
        "quality": "New risk opened",
        "loss_size": "Risk defined by SL/strategy rules",
        "verdict": "Monitor according to system exit rules.",
    }
    tctx = time_context(timestamp)

    concern = ""
    if tctx.get("time_warning"):
        concern = tctx["time_warning"]
    elif event_u in {"EXIT", "STRADDLE_EXIT", "PET_EXIT"} and float(pnl or 0) < 0:
        concern = "Loss was controlled, but collect more samples before changing rules."
    elif event_u in {"ENTRY", "STRADDLE_ENTRY", "PET_ENTRY"}:
        concern = "Do not override the system unless token/order/risk issue occurs."

    return {
        "title": "Trade Intelligence",
        "event": event_u,
        "strategy": strategy_name or "-",
        "score": str(signal_score or "-"),
        "direction": direction or "-",
        "pnl": _money(pnl),
        "exit_quality": quality["quality"],
        "loss_size": quality["loss_size"],
        "reason_summary": reason["reason_summary"],
        "system_behavior": reason["system_behavior"],
        "concern": concern or "No major concern detected.",
        "recommendation": reason["recommendation"],
        "verdict": quality["verdict"],
        "time_context": tctx.get("time_context", ""),
    }


def format_insight_text(insight: Dict[str, str], html: bool = False) -> str:
    if html:
        return (
            f"\n\n🧠 <b>Desk Review</b>\n"
            f"<b>Quality:</b> {insight['exit_quality']}\n"
            f"<b>Reason:</b> {insight['reason_summary']}\n"
            f"<b>System:</b> {insight['system_behavior']}\n"
            f"<b>Time:</b> {insight['time_context']}\n"
            f"<b>Concern:</b> {insight['concern']}\n"
            f"<b>Action:</b> {insight['recommendation']}\n"
            f"<b>Verdict:</b> {insight['verdict']}"
        )
    return (
        f"### 🧠 Desk Review\n"
        f"- **Quality:** {insight['exit_quality']}\n"
        f"- **Reason:** {insight['reason_summary']}\n"
        f"- **System:** {insight['system_behavior']}\n"
        f"- **Time:** {insight['time_context']}\n"
        f"- **Concern:** {insight['concern']}\n"
        f"- **Action:** {insight['recommendation']}\n"
        f"- **Verdict:** {insight['verdict']}"
    )
