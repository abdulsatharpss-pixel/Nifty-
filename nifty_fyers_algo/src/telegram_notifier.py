from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional

import requests

from .config import ENV_PATH, now_ist
try:
    from .trade_insights import build_trade_insight, format_insight_text
except Exception:
    # Fallback so Telegram still works if trade_insights.py was not copied to the server.
    def build_trade_insight(event='', direction='', pnl=0, message='', timestamp=None, strategy_name='', signal_score=0):
        return {
            'exit_quality': 'Trade event logged',
            'reason_summary': str(message or event or '-'),
            'pnl': f'₹{float(pnl or 0):,.0f}',
            'time_context': str(timestamp or ''),
            'system_behavior': 'Trade insight module unavailable on server.',
            'concern': 'Copy src/trade_insights.py to enable detailed desk review.',
            'recommendation': 'Update server files and restart PM2.',
            'verdict': 'Fallback mode',
        }

    def format_insight_text(insight, html=False):
        if html:
            return f"\n\n🧠 <b>Desk Review:</b> {insight.get('system_behavior', '')}"
        return f"### 🧠 Desk Review\n- {insight.get('system_behavior', '')}"

try:
    from dotenv import load_dotenv
except Exception:
    def load_dotenv(*args, **kwargs):
        return False


BOT_API = "https://api.telegram.org"


def _env() -> Dict[str, str]:
    load_dotenv(ENV_PATH)
    return {
        "enabled": os.getenv("TELEGRAM_ENABLED", "false").strip().lower(),
        "token": os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        "chat_id": os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        "parse_mode": os.getenv("TELEGRAM_PARSE_MODE", "HTML").strip() or "HTML",
        "notify_no_signal": os.getenv("TELEGRAM_NOTIFY_NO_SIGNAL", "false").strip().lower(),
    }


def is_enabled() -> bool:
    e = _env()
    return e["enabled"] in {"1", "true", "yes", "on"} and bool(e["token"]) and bool(e["chat_id"])


def send_telegram_message(text: str, disable_notification: bool = False) -> bool:
    e = _env()
    if not (e["enabled"] in {"1", "true", "yes", "on"} and e["token"] and e["chat_id"]):
        return False
    try:
        url = f"{BOT_API}/bot{e['token']}/sendMessage"
        payload = {
            "chat_id": e["chat_id"],
            "text": text[:3900],
            "parse_mode": e["parse_mode"],
            "disable_notification": disable_notification,
        }
        response = requests.post(url, json=payload, timeout=15)
        return response.ok
    except Exception:
        return False


def send_telegram_document(path: str | Path, caption: str = "") -> bool:
    e = _env()
    if not (e["enabled"] in {"1", "true", "yes", "on"} and e["token"] and e["chat_id"]):
        return False
    file_path = Path(path)
    if not file_path.exists():
        return False
    try:
        url = f"{BOT_API}/bot{e['token']}/sendDocument"
        with file_path.open("rb") as f:
            response = requests.post(
                url,
                data={"chat_id": e["chat_id"], "caption": caption[:1000], "parse_mode": e["parse_mode"]},
                files={"document": (file_path.name, f)},
                timeout=30,
            )
        return response.ok
    except Exception:
        return False


def fmt_money(value: Any) -> str:
    try:
        return f"₹{float(value):,.0f}"
    except Exception:
        return "₹0"


def _line() -> str:
    return "━━━━━━━━━━━━━━━━━━━━"


def _fmt_num(value: Any, decimals: int = 2) -> str:
    try:
        return f"{float(value):,.{decimals}f}"
    except Exception:
        return "-"


def signal_detected_message(strategy_name: str, direction: str, strike: Any, ltp: Any, score: float = 0.0) -> str:
    side = "📈 BUY CE" if str(direction).upper() == "CE" else "📉 BUY PE" if str(direction).upper() == "PE" else str(direction)
    score_txt = f" [S{float(score):.1f}]" if score else ""
    return (
        f"🔍 <b>SIGNAL DETECTED</b>\n"
        f"{_line()}\n"
        f"Strategy: <code>{strategy_name or '-'}</code>{score_txt}\n"
        f"Direction: {side}\n"
        f"Strike: <code>{strike}</code> | LTP: ₹{_fmt_num(ltp, 1)}\n"
        f"Time: {now_ist().strftime('%H:%M:%S')} IST"
    )


def cooldown_message(minutes: int, reason: str = "SL hit") -> str:
    return (
        f"🧊 <b>COOLDOWN ACTIVE</b>\n"
        f"{_line()}\n"
        f"Re-entry blocked for {int(minutes)} min after {reason}.\n"
        f"Time: {now_ist().strftime('%H:%M:%S')} IST"
    )


def trade_message(
    event: str,
    mode: str,
    symbol: str,
    direction: str,
    qty: int,
    price: float,
    pnl: float,
    message: str = "",
    order_id: str = "",
    strategy_name: str = "",
    signal_score: float = 0.0,
    entry_price: float = 0.0,
    stop_loss: float = 0.0,
    target: float = 0.0,
    nifty: float = 0.0,
    vix: float = 0.0,
) -> str:
    event_u = str(event).upper()
    is_entry = event_u in {"ENTRY", "STRADDLE_ENTRY", "PET_ENTRY"}
    is_exit = event_u in {"EXIT", "STRADDLE_EXIT", "PET_EXIT"}
    is_straddle = event_u.startswith("STRADDLE")
    direction_u = str(direction).upper()
    dir_txt = "📈 CE (BULLISH)" if direction_u == "CE" else "📉 PE (BEARISH)" if direction_u == "PE" else direction
    title = "🚀 <b>TRADE ENTRY FIRED</b> 🟡" if is_entry else "🔴 <b>TRADE CLOSED</b>" if is_exit else "ℹ️ <b>TRADE EVENT</b>"
    if is_exit:
        reason_head = "SL HIT" if "sl" in message.lower() or "stop" in message.lower() else "EXIT"
        title = f"🔴 <b>TRADE CLOSED — {reason_head}</b>"
    mode_txt = f" [{mode}]" if is_entry else ""

    risk = abs((float(entry_price or price) - float(stop_loss or 0)) * int(qty)) if stop_loss else 0.0
    reward = abs((float(target or 0) - float(entry_price or price)) * int(qty)) if target else 0.0
    body = [
        f"{title}{mode_txt}",
        _line(),
        f"Symbol    : <code>{symbol}</code>",
        f"Direction : {dir_txt}",
    ]
    if strategy_name:
        score_txt = f" [S{float(signal_score):.1f}]" if signal_score else ""
        body.append(f"Strategy  : <code>{strategy_name}</code>{score_txt}")
    if is_entry:
        body.extend([
            f"Entry     : ₹{_fmt_num(price, 2)}",
            f"SL        : ₹{_fmt_num(stop_loss, 2)}" + (f" (risk ₹{risk:,.0f})" if risk else ""),
            f"Target    : ₹{_fmt_num(target, 2)}" + (f" (reward ₹{reward:,.0f})" if reward else ""),
            f"Qty       : {qty} units",
        ])
    elif is_exit:
        body.extend([
            f"Entry     : ₹{_fmt_num(entry_price, 2)}" if entry_price else f"Price     : ₹{_fmt_num(price, 2)}",
            f"Exit      : ₹{_fmt_num(price, 2)}",
            f"P&L       : {fmt_money(pnl)} {'(PROFIT)' if float(pnl or 0) > 0 else '(LOSS)' if float(pnl or 0) < 0 else '(FLAT)'}",
            f"Qty       : {qty} units",
        ])
    else:
        body.extend([f"Price     : ₹{_fmt_num(price, 2)}", f"Qty       : {qty} units"])
    if nifty:
        body.append(f"Nifty     : {_fmt_num(nifty, 2)}")
    if vix:
        body.append(f"VIX       : {_fmt_num(vix, 2)}")
    body.extend([
        f"Order     : <code>{order_id or '-'}</code>",
        f"Time      : {now_ist().strftime('%H:%M:%S')} IST",
    ])
    if message:
        body.append(f"Reason    : {message[:500]}")

    base = "\n".join(body)
    if is_exit:
        insight = build_trade_insight(event, direction, pnl, message, now_ist(), strategy_name, signal_score)
        base += format_insight_text(insight, html=True)
    return base


def scanner_message(status: str, message: str) -> str:
    return (
        f"🤖 <b>ALGO SCANNER | {status}</b>\n"
        f"<b>Time:</b> {now_ist().strftime('%d-%b-%Y %H:%M:%S')} IST\n"
        f"<b>Message:</b> {message[:1200]}"
    )


def report_message(date_text: str, summary: Dict[str, Any]) -> str:
    return (
        f"📊 <b>DAILY TRADE REPORT | {date_text}</b>\n"
        f"<b>Total Entries:</b> {summary.get('entries', 0)}\n"
        f"<b>Total Exits:</b> {summary.get('exits', 0)}\n"
        f"<b>Wins:</b> {summary.get('wins', 0)}\n"
        f"<b>Losses:</b> {summary.get('losses', 0)}\n"
        f"<b>Win Rate:</b> {summary.get('win_rate', 0):.2f}%\n"
        f"<b>Net P&L:</b> {fmt_money(summary.get('net_pnl', 0))}\n"
        f"<b>Generated:</b> {now_ist().strftime('%H:%M:%S')} IST"
    )
