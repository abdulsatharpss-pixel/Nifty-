from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from .config import DATA_DIR, ensure_dirs, now_ist
from .storage import load_trades
from .telegram_notifier import report_message, send_telegram_document, send_telegram_message

REPORT_DIR = DATA_DIR / "reports"


def _date_only(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return pd.to_datetime(value).date()
    except Exception:
        return None


def filter_trades(start_date: Any = None, end_date: Any = None) -> pd.DataFrame:
    df = load_trades()
    if df.empty:
        return df
    start = _date_only(start_date)
    end = _date_only(end_date)
    if start:
        df = df[df["timestamp"].dt.date >= start]
    if end:
        df = df[df["timestamp"].dt.date <= end]
    return df.copy()


def summarize_trades(df: pd.DataFrame) -> Dict[str, Any]:
    if df is None or df.empty:
        return {
            "entries": 0,
            "exits": 0,
            "wins": 0,
            "losses": 0,
            "breakeven": 0,
            "win_rate": 0.0,
            "net_pnl": 0.0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "profit_factor": 0.0,
        }
    out = df.copy()
    out["pnl"] = pd.to_numeric(out.get("pnl", 0), errors="coerce").fillna(0.0)
    entries = out[out["event"].isin(["ENTRY", "STRADDLE_ENTRY", "PET_ENTRY"])]
    exits = out[out["event"].isin(["EXIT", "STRADDLE_EXIT", "PET_EXIT"])]
    wins = exits[exits["pnl"] > 0]
    losses = exits[exits["pnl"] < 0]
    breakeven = exits[exits["pnl"] == 0]
    gross_profit = float(wins["pnl"].sum())
    gross_loss = float(losses["pnl"].sum())
    win_rate = (len(wins) / len(exits) * 100) if len(exits) else 0.0
    return {
        "entries": int(len(entries)),
        "exits": int(len(exits)),
        "wins": int(len(wins)),
        "losses": int(len(losses)),
        "breakeven": int(len(breakeven)),
        "win_rate": round(float(win_rate), 2),
        "net_pnl": round(float(exits["pnl"].sum()), 2),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "avg_win": round(float(wins["pnl"].mean()) if len(wins) else 0.0, 2),
        "avg_loss": round(float(losses["pnl"].mean()) if len(losses) else 0.0, 2),
        "profit_factor": round(gross_profit / abs(gross_loss), 2) if gross_loss else (999.0 if gross_profit else 0.0),
    }


def grouped_summary(df: pd.DataFrame, group_col: str) -> pd.DataFrame:
    if df is None or df.empty or group_col not in df.columns:
        return pd.DataFrame(columns=[group_col, "trades", "wins", "losses", "win_rate", "net_pnl"])
    out = df.copy()
    out["pnl"] = pd.to_numeric(out.get("pnl", 0), errors="coerce").fillna(0.0)
    exits = out[out["event"].isin(["EXIT", "STRADDLE_EXIT", "PET_EXIT"])]
    if exits.empty:
        return pd.DataFrame(columns=[group_col, "trades", "wins", "losses", "win_rate", "net_pnl"])
    rows = []
    for key, g in exits.groupby(exits[group_col].fillna("UNKNOWN")):
        wins = int((g["pnl"] > 0).sum())
        losses = int((g["pnl"] < 0).sum())
        trades = int(len(g))
        rows.append({
            group_col: key or "UNKNOWN",
            "trades": trades,
            "wins": wins,
            "losses": losses,
            "win_rate": round(wins / trades * 100, 2) if trades else 0,
            "net_pnl": round(float(g["pnl"].sum()), 2),
        })
    return pd.DataFrame(rows).sort_values("net_pnl", ascending=False)


def paired_trade_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Convert ENTRY/EXIT event rows into one row per trade.

    The raw CSV remains event-based for audit safety. This view pairs each exit with
    the earliest unmatched entry of the same symbol/direction/mode using FIFO.
    """
    columns = [
        "entry_time", "exit_time", "status", "mode", "symbol", "direction", "qty",
        "entry_price", "exit_price", "pnl", "strategy_name", "signal_score",
        "exit_reason", "duration_min", "entry_order_id", "exit_order_id", "entry_message", "exit_message",
    ]
    if df is None or df.empty:
        return pd.DataFrame(columns=columns)

    data = df.copy().sort_values("timestamp")
    data["pnl"] = pd.to_numeric(data.get("pnl", 0), errors="coerce").fillna(0.0)
    data["price"] = pd.to_numeric(data.get("price", 0), errors="coerce").fillna(0.0)
    data["qty"] = pd.to_numeric(data.get("qty", 0), errors="coerce").fillna(0).astype(int)
    data["signal_score"] = pd.to_numeric(data.get("signal_score", 0), errors="coerce").fillna(0.0)

    open_trades: list[dict[str, Any]] = []
    paired: list[dict[str, Any]] = []

    def match_index(row: pd.Series) -> Optional[int]:
        for i, entry in enumerate(open_trades):
            if (
                str(entry.get("symbol")) == str(row.get("symbol"))
                and str(entry.get("direction")) == str(row.get("direction"))
                and str(entry.get("mode")) == str(row.get("mode"))
            ):
                return i
        return None

    for _, row in data.iterrows():
        event = str(row.get("event", "")).upper()
        if event in {"ENTRY", "STRADDLE_ENTRY", "PET_ENTRY"}:
            open_trades.append(row.to_dict())
        elif event in {"EXIT", "STRADDLE_EXIT", "PET_EXIT"}:
            idx = match_index(row)
            if idx is not None:
                entry = open_trades.pop(idx)
                entry_time = pd.Timestamp(entry.get("timestamp"))
                exit_time = pd.Timestamp(row.get("timestamp"))
                duration = round((exit_time - entry_time).total_seconds() / 60, 2) if pd.notna(entry_time) and pd.notna(exit_time) else 0
                paired.append({
                    "entry_time": entry_time,
                    "exit_time": exit_time,
                    "status": "CLOSED",
                    "mode": entry.get("mode", row.get("mode", "")),
                    "symbol": entry.get("symbol", row.get("symbol", "")),
                    "direction": entry.get("direction", row.get("direction", "")),
                    "qty": int(entry.get("qty", row.get("qty", 0)) or 0),
                    "entry_price": float(entry.get("price", 0) or 0),
                    "exit_price": float(row.get("price", 0) or 0),
                    "pnl": float(row.get("pnl", 0) or 0),
                    "strategy_name": entry.get("strategy_name") or row.get("strategy_name", ""),
                    "signal_score": float(entry.get("signal_score", 0) or row.get("signal_score", 0) or 0),
                    "exit_reason": row.get("exit_reason") or row.get("message", ""),
                    "duration_min": duration,
                    "entry_order_id": entry.get("order_id", ""),
                    "exit_order_id": row.get("order_id", ""),
                    "entry_message": entry.get("message", ""),
                    "exit_message": row.get("message", ""),
                })
            else:
                exit_time = pd.Timestamp(row.get("timestamp"))
                paired.append({
                    "entry_time": pd.NaT,
                    "exit_time": exit_time,
                    "status": "EXIT_WITHOUT_ENTRY",
                    "mode": row.get("mode", ""),
                    "symbol": row.get("symbol", ""),
                    "direction": row.get("direction", ""),
                    "qty": int(row.get("qty", 0) or 0),
                    "entry_price": 0.0,
                    "exit_price": float(row.get("price", 0) or 0),
                    "pnl": float(row.get("pnl", 0) or 0),
                    "strategy_name": row.get("strategy_name", ""),
                    "signal_score": float(row.get("signal_score", 0) or 0),
                    "exit_reason": row.get("exit_reason") or row.get("message", ""),
                    "duration_min": 0,
                    "entry_order_id": "",
                    "exit_order_id": row.get("order_id", ""),
                    "entry_message": "",
                    "exit_message": row.get("message", ""),
                })

    for entry in open_trades:
        paired.append({
            "entry_time": pd.Timestamp(entry.get("timestamp")),
            "exit_time": pd.NaT,
            "status": "OPEN",
            "mode": entry.get("mode", ""),
            "symbol": entry.get("symbol", ""),
            "direction": entry.get("direction", ""),
            "qty": int(entry.get("qty", 0) or 0),
            "entry_price": float(entry.get("price", 0) or 0),
            "exit_price": 0.0,
            "pnl": 0.0,
            "strategy_name": entry.get("strategy_name", ""),
            "signal_score": float(entry.get("signal_score", 0) or 0),
            "exit_reason": "",
            "duration_min": 0,
            "entry_order_id": entry.get("order_id", ""),
            "exit_order_id": "",
            "entry_message": entry.get("message", ""),
            "exit_message": "",
        })

    if not paired:
        return pd.DataFrame(columns=columns)
    out = pd.DataFrame(paired)
    return out[columns].sort_values(["entry_time", "exit_time"], ascending=False, na_position="last")


def _style_sheet(ws) -> None:
    header_fill = PatternFill("solid", fgColor="111827")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Side(style="thin", color="CBD5E1")
    for row in ws.iter_rows():
        for cell in row:
            cell.border = Border(top=thin, left=thin, right=thin, bottom=thin)
            cell.alignment = Alignment(vertical="center")
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
    for column_cells in ws.columns:
        length = max(len(str(cell.value or "")) for cell in column_cells)
        ws.column_dimensions[get_column_letter(column_cells[0].column)].width = min(max(length + 2, 12), 60)


def generate_excel_report(start_date: Any = None, end_date: Any = None, file_path: str | Path | None = None) -> Path:
    ensure_dirs()
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    start = _date_only(start_date) or now_ist().date()
    end = _date_only(end_date) or start
    df = filter_trades(start, end)
    summary = summarize_trades(df)

    if file_path is None:
        if start == end:
            file_path = REPORT_DIR / f"trade_report_{start.isoformat()}.xlsx"
        else:
            file_path = REPORT_DIR / f"trade_report_{start.isoformat()}_to_{end.isoformat()}.xlsx"
    else:
        file_path = Path(file_path)

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Metric", "Value"])
    for key, value in summary.items():
        ws.append([key.replace("_", " ").title(), value])
    ws.append(["Start Date", start.isoformat()])
    ws.append(["End Date", end.isoformat()])
    ws.append(["Generated At", now_ist().strftime("%Y-%m-%d %H:%M:%S IST")])
    _style_sheet(ws)

    ws2 = wb.create_sheet("Trades")
    if df.empty:
        ws2.append(["No trades found"])
    else:
        clean = df.copy()
        clean["timestamp"] = clean["timestamp"].astype(str)
        ws2.append(list(clean.columns))
        for row in clean.itertuples(index=False):
            ws2.append(list(row))
    _style_sheet(ws2)

    ws_pair = wb.create_sheet("Trade Summary")
    paired = paired_trade_rows(df)
    if paired.empty:
        ws_pair.append(["No paired trade data"])
    else:
        clean_pair = paired.copy()
        for col in ["entry_time", "exit_time"]:
            clean_pair[col] = clean_pair[col].astype(str)
        ws_pair.append(list(clean_pair.columns))
        for row in clean_pair.itertuples(index=False):
            ws_pair.append(list(row))
    _style_sheet(ws_pair)

    for sheet_name, group_col in [("By Strategy", "strategy_name"), ("By Time Slot", "time_slot")]: 
        ws_g = wb.create_sheet(sheet_name)
        gdf = grouped_summary(df, group_col)
        if gdf.empty:
            ws_g.append(["No grouped data"])
        else:
            ws_g.append(list(gdf.columns))
            for row in gdf.itertuples(index=False):
                ws_g.append(list(row))
        _style_sheet(ws_g)

    wb.save(file_path)
    return Path(file_path)


def generate_daily_report(report_date: Any = None, send_telegram: bool = True) -> Tuple[Path, Dict[str, Any]]:
    d = _date_only(report_date) or now_ist().date()
    df = filter_trades(d, d)
    summary = summarize_trades(df)
    path = generate_excel_report(d, d)
    if send_telegram:
        send_telegram_message(report_message(d.strftime("%d-%b-%Y"), summary))
        send_telegram_document(path, caption=f"Daily trade report {d.strftime('%d-%b-%Y')}")
    return path, summary
