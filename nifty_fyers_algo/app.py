from __future__ import annotations

import calendar
import json
import time
from datetime import timedelta
from io import BytesIO, StringIO
from typing import Any, Dict, Iterable, Optional

import pandas as pd
import plotly.graph_objects as go
from nicegui import events, ui

from src.auto_scanner import AUTO_SCANNER
from src.backtest import run_underlying_signal_backtest
from src.broker import ExecutionBroker
from src.config import CONFIG_PATH, TOKEN_PATH, load_config, load_env, now_ist, save_config
from src.engine import AlgoEngine
from src.fyers_client import FyersClient
from src.indicators import add_indicators, remove_incomplete_last_candle
from src.live_data import LIVE_DATA
from src.premium_expansion_engine import PremiumExpansionEngine, clear_open_pet_position, get_open_pet_position
from src.option_selector import option_chain_dataframe, option_chain_summary
try:
    from src.storage import clear_open_position, get_open_position, load_trades, realized_pnl_today, sync_trades_excel, trades_today_count
except ImportError:
    # Compatibility fallback if app.py is deployed before the latest storage.py.
    from src.storage import clear_open_position, get_open_position, load_trades, realized_pnl_today, trades_today_count

    def sync_trades_excel() -> None:
        return None
from src.straddle_engine import StraddleEngine, clear_open_straddle_position, get_open_straddle_position
from src.strategy import NiftyMomentumStrategy
from src.regime import classify_regime
from src.reports import filter_trades, generate_excel_report, grouped_summary, paired_trade_rows, summarize_trades
from src.safety import kill_switch_status, set_kill_switch
from src.telegram_notifier import send_telegram_message
try:
    from src.trade_insights import build_trade_insight, format_insight_text
except Exception:
    # Fallback so the dashboard still starts if trade_insights.py was not copied to the server.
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


APP_TITLE = 'NIFTY OPTIONS COMMAND CENTER'


# ----------------------------- Styling -----------------------------

ui.add_head_html(
    '''
    <style>
        :root {
            --bg-0: #020617;
            --bg-1: #07111f;
            --bg-2: #0b1220;
            --panel: rgba(10, 18, 32, .86);
            --panel-solid: #0b1220;
            --panel-2: rgba(15, 23, 42, .94);
            --stroke: rgba(148, 163, 184, .18);
            --stroke-hot: rgba(34, 211, 238, .34);
            --text: #f8fafc;
            --muted: #94a3b8;
            --cyan: #22d3ee;
            --blue: #3b82f6;
            --gold: #f59e0b;
            --green: #22c55e;
            --red: #f43f5e;
            --violet: #8b5cf6;
        }

        body, .q-layout {
            color: var(--text) !important;
            background:
                radial-gradient(circle at 12% 10%, rgba(34,211,238,.14), transparent 26%),
                radial-gradient(circle at 88% 8%, rgba(245,158,11,.12), transparent 24%),
                radial-gradient(circle at 70% 82%, rgba(139,92,246,.10), transparent 30%),
                linear-gradient(135deg, #020617 0%, #050b16 42%, #030712 100%) !important;
        }
        body::before {
            content: "";
            position: fixed;
            inset: 0;
            pointer-events: none;
            background-image:
                linear-gradient(rgba(148,163,184,.045) 1px, transparent 1px),
                linear-gradient(90deg, rgba(148,163,184,.045) 1px, transparent 1px);
            background-size: 42px 42px;
            mask-image: linear-gradient(to bottom, rgba(0,0,0,.75), rgba(0,0,0,.15));
            z-index: 0;
        }
        .nicegui-content { padding: 0 !important; position: relative; z-index: 1; }

        .pro-header {
            min-height: 74px;
            background: linear-gradient(90deg, rgba(2,6,23,.98), rgba(8,20,35,.96), rgba(2,6,23,.98)) !important;
            border-bottom: 1px solid rgba(34,211,238,.22) !important;
            box-shadow: 0 18px 48px rgba(0,0,0,.45), inset 0 -1px 0 rgba(245,158,11,.16);
            backdrop-filter: blur(16px);
        }
        .pro-drawer {
            background: linear-gradient(180deg, rgba(2,6,23,.98), rgba(8,13,25,.98)) !important;
            border-right: 1px solid rgba(34,211,238,.18) !important;
            box-shadow: 16px 0 38px rgba(0,0,0,.34);
        }
        .app-shell { max-width: 1780px; margin: 0 auto; }

        .glass-card {
            position: relative;
            overflow: hidden;
            background: linear-gradient(145deg, rgba(15,23,42,.86), rgba(2,6,23,.82)) !important;
            border: 1px solid var(--stroke-hot) !important;
            border-radius: 24px !important;
            box-shadow: 0 22px 65px rgba(0,0,0,.42), inset 0 1px 0 rgba(255,255,255,.06);
            backdrop-filter: blur(18px);
        }
        .glass-card::before {
            content: "";
            position: absolute;
            inset: 0;
            pointer-events: none;
            background:
                linear-gradient(90deg, transparent, rgba(34,211,238,.07), transparent),
                radial-gradient(circle at top right, rgba(245,158,11,.11), transparent 32%);
        }
        .metric-card {
            position: relative;
            min-height: 116px;
            overflow: hidden;
            background: linear-gradient(155deg, rgba(15,23,42,.96), rgba(3,7,18,.96)) !important;
            border: 1px solid rgba(148,163,184,.18) !important;
            border-radius: 22px !important;
            padding: 17px 18px !important;
            box-shadow: 0 18px 42px rgba(0,0,0,.34), inset 0 1px 0 rgba(255,255,255,.05);
            transition: transform .18s ease, border-color .18s ease, box-shadow .18s ease;
        }
        .metric-card::after {
            content: "";
            position: absolute;
            left: 0; top: 0; right: 0;
            height: 3px;
            background: linear-gradient(90deg, var(--cyan), var(--gold), var(--violet));
            opacity: .9;
        }
        .metric-card:hover { transform: translateY(-2px); border-color: rgba(34,211,238,.44) !important; box-shadow: 0 22px 58px rgba(34,211,238,.10), 0 20px 48px rgba(0,0,0,.36); }
        .metric-title { color: #93a4b8; font-size: 11px; letter-spacing: .12em; text-transform: uppercase; font-weight: 900; }
        .metric-value { color: #fff; font-size: 28px; font-weight: 950; line-height: 1.1; text-shadow: 0 0 24px rgba(34,211,238,.16); }

        .ticker-shell {
            overflow:hidden; white-space:nowrap;
            border:1px solid rgba(245,158,11,.28);
            border-radius:22px;
            background: linear-gradient(90deg, rgba(2,6,23,.88), rgba(15,23,42,.88), rgba(2,6,23,.88));
            box-shadow:0 16px 42px rgba(0,0,0,.32), inset 0 1px 0 rgba(255,255,255,.05);
        }
        .ticker-track { display:inline-block; padding:14px 0; animation:ticker 34s linear infinite; }
        .ticker-item { display:inline-block; margin:0 38px; font-weight:950; color:#e0f2fe; }
        .ticker-name { color:#fbbf24; font-size:12px; letter-spacing:.11em; }
        .ticker-value { color:#fff; font-size:19px; margin-left:10px; }
        .ticker-up { color:#22c55e; }
        .ticker-down { color:#fb7185; }
        @keyframes ticker { 0% { transform: translateX(0); } 100% { transform: translateX(-50%); } }

        .subtle { color: var(--muted); }
        .pill { display:inline-block; padding:5px 12px; border-radius:999px; font-weight:950; font-size:12px; letter-spacing:.05em; box-shadow: inset 0 1px 0 rgba(255,255,255,.18); }
        .pill-green { background:linear-gradient(135deg,#22c55e,#86efac); color:#03140a; }
        .pill-yellow { background:linear-gradient(135deg,#f59e0b,#fde68a); color:#1f1300; }
        .pill-red { background:linear-gradient(135deg,#f43f5e,#fda4af); color:#2a050b; }
        .pill-blue { background:linear-gradient(135deg,#22d3ee,#93c5fd); color:#04121a; }
        .section-title { font-size: 22px; font-weight: 950; color: #ffffff; margin-bottom: 8px; letter-spacing: -.02em; }
        .section-title::before { content: "▰"; color: var(--gold); margin-right: 9px; font-size: 16px; }

        .q-tabs { border: 1px solid rgba(34,211,238,.18); box-shadow: 0 14px 38px rgba(0,0,0,.28); }
        .q-tab__label { font-weight: 900; letter-spacing: .02em; }
        .q-tab--active { color: #fbbf24 !important; }
        .q-tab--active .q-tab__indicator { background: linear-gradient(90deg, var(--cyan), var(--gold)) !important; height: 3px !important; }
        .q-table__container { background: rgba(2,6,23,.76) !important; color: #e8eefc !important; border: 1px solid rgba(34,211,238,.18) !important; border-radius: 18px !important; box-shadow: 0 18px 45px rgba(0,0,0,.30); }
        .q-table th { color: #fbbf24 !important; font-weight: 950 !important; background: rgba(15,23,42,.96) !important; }
        .q-table td { color: #e8eefc !important; border-color: rgba(148,163,184,.10) !important; }
        .q-table tbody tr:hover td { background: rgba(34,211,238,.06) !important; }
        .q-field__control, .q-field__native, .q-field__label { color: #e8eefc !important; }
        .q-field__control { background: rgba(2,6,23,.68) !important; border-radius: 14px !important; }
        .q-field--outlined .q-field__control:before { border-color: rgba(148,163,184,.22) !important; }
        .q-field--focused .q-field__control:after { border-color: var(--cyan) !important; }
        .q-btn { border-radius: 13px !important; font-weight: 900 !important; letter-spacing: .02em; box-shadow: 0 10px 24px rgba(0,0,0,.25); }
        .mobile-menu-btn { border: 1px solid rgba(245,158,11,.35) !important; background: rgba(245,158,11,.10) !important; color: #fbbf24 !important; }
        @media (min-width: 1024px) { .mobile-menu-btn { display: none !important; } }
        @media (max-width: 640px) {
            .pro-header { min-height: 66px; padding-left: 10px !important; padding-right: 10px !important; }
            .app-shell { padding-left: 10px !important; padding-right: 10px !important; }
            .metric-value { font-size: 22px; }
            .section-title { font-size: 18px; }
        }
        .q-btn.bg-primary { background: linear-gradient(135deg, #0891b2, #2563eb) !important; }
        .q-btn.bg-positive { background: linear-gradient(135deg, #16a34a, #22c55e) !important; color: #04130a !important; }
        .q-btn.bg-negative { background: linear-gradient(135deg, #be123c, #fb7185) !important; }
        .q-expansion-item { border: 1px solid rgba(148,163,184,.18); border-radius: 16px; overflow: hidden; margin: 10px 0; background: rgba(2,6,23,.42); }
        .q-expansion-item > .q-expansion-item__container > .q-item { min-height: 54px !important; padding: 12px 14px !important; color: #f8fafc !important; }
        .q-expansion-item .q-item__label { color: #f8fafc !important; font-weight: 900 !important; font-size: 15px !important; letter-spacing: .01em !important; opacity: 1 !important; visibility: visible !important; }
        .q-expansion-item .q-item__section--avatar { color: #fbbf24 !important; min-width: 34px !important; }
        .q-expansion-item .q-icon { color: #fbbf24 !important; opacity: 1 !important; }
        .q-expansion-item__content { padding: 10px 10px 14px 10px !important; border-top: 1px solid rgba(148,163,184,.10); }
        .pro-drawer .q-expansion-item { box-shadow: inset 0 1px 0 rgba(255,255,255,.03); }
        .command-section-btn {
            width: 100% !important;
            min-height: 58px !important;
            margin: 8px 0 !important;
            padding: 10px 14px !important;
            justify-content: flex-start !important;
            text-align: left !important;
            color: #f8fafc !important;
            background: linear-gradient(135deg, rgba(15,23,42,.94), rgba(2,6,23,.82)) !important;
            border: 1px solid rgba(34,211,238,.20) !important;
            border-radius: 17px !important;
            box-shadow: inset 0 1px 0 rgba(255,255,255,.04), 0 10px 26px rgba(0,0,0,.26) !important;
        }
        .command-section-btn .q-icon { color: #fbbf24 !important; font-size: 22px !important; }
        .command-section-btn .q-btn__content { justify-content: flex-start !important; gap: 10px !important; }
        .command-dialog-card { width: min(94vw, 560px) !important; max-height: 86vh !important; overflow-y: auto !important; }
        code, pre { background: rgba(2,6,23,.85) !important; border: 1px solid rgba(34,211,238,.16); border-radius: 14px; color: #dbeafe !important; }
        a { color: #67e8f9; font-weight: 800; }
    </style>
    ''',
    shared=True,
)


# ----------------------------- Helpers -----------------------------

def safe_json(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def dataframe_rows(df: pd.DataFrame, limit: int = 100) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    clean = df.copy().head(limit)
    for col in clean.columns:
        if pd.api.types.is_datetime64_any_dtype(clean[col]):
            clean[col] = clean[col].astype(str)
    clean = clean.replace({pd.NA: None}).where(pd.notnull(clean), None)
    return clean.to_dict('records')


def table_columns(names: Iterable[str]) -> list[dict[str, Any]]:
    return [{'name': c, 'label': c.replace('_', ' ').title(), 'field': c, 'align': 'left', 'sortable': True} for c in names]


def make_candle_chart(df: pd.DataFrame, title: str = 'NIFTY 5-min + VWAP') -> go.Figure:
    plot_df = df.tail(120).copy()
    fig = go.Figure()
    fig.add_trace(
        go.Candlestick(
            x=plot_df['datetime'],
            open=plot_df['open'],
            high=plot_df['high'],
            low=plot_df['low'],
            close=plot_df['close'],
            name='Candles',
            increasing_line_color='#22c55e',
            decreasing_line_color='#fb7185',
        )
    )
    if 'vwap' in plot_df.columns:
        fig.add_trace(go.Scatter(x=plot_df['datetime'], y=plot_df['vwap'], name='VWAP', line=dict(color='#facc15', width=2)))
    fig.update_layout(
        title=title,
        template='plotly_dark',
        height=500,
        margin=dict(l=10, r=10, t=48, b=10),
        xaxis_rangeslider_visible=False,
        paper_bgcolor='rgba(0,0,0,0)',
        plot_bgcolor='rgba(7,11,22,0.92)',
        legend=dict(orientation='h', yanchor='bottom', y=1.02, xanchor='right', x=1),
    )
    return fig


def metric_card(title: str, value: str, subtitle: str = '', color_class: str = '') -> None:
    with ui.card().classes('metric-card w-full'):
        ui.label(title).classes('metric-title')
        ui.label(value).classes(f'metric-value {color_class}')
        if subtitle:
            ui.label(subtitle).classes('subtle text-xs')


def status_pill(status: str) -> str:
    good = {'ENTERED', 'EXITED', 'HOLD', 'OK', 'RUNNING'}
    warn = {'NO_SIGNAL', 'SKIPPED', 'MARKET_CLOSED', 'NO_POSITION', 'BLOCKED', 'WAITING', 'OFF', 'BOOT'}
    bad = {'AUTH_ERROR', 'DATA_ERROR', 'ERROR'}
    cls = 'pill-green' if status in good else 'pill-yellow' if status in warn else 'pill-red' if status in bad else 'pill-blue'
    return f"<span class='pill {cls}'>{status}</span>"


def render_result(container: ui.element, result: Any) -> None:
    container.clear()
    with container:
        with ui.card().classes('glass-card w-full p-4'):
            ui.html(f"{status_pill(result.status)} <span style='margin-left:10px'>{result.message}</span>")
            if getattr(result, 'signal', None) and result.signal.reason:
                with ui.expansion('Signal details', icon='travel_explore').classes('w-full'):
                    ui.code(safe_json(result.signal.to_dict())).classes('w-full')
            if getattr(result, 'position', None):
                with ui.expansion('Position', icon='account_balance_wallet', value=True).classes('w-full'):
                    ui.code(safe_json(result.position.to_dict())).classes('w-full')
            if getattr(result, 'diagnostics', None):
                with ui.expansion('Diagnostics', icon='analytics').classes('w-full'):
                    ui.code(safe_json(result.diagnostics)).classes('w-full')
            if getattr(result, 'order', None):
                with ui.expansion('Order', icon='receipt_long').classes('w-full'):
                    payload = result.order.raw or {'ok': result.order.ok, 'id': result.order.order_id, 'message': result.order.message}
                    ui.code(safe_json(payload)).classes('w-full')


def section(title: str, subtitle: str = '') -> None:
    ui.label(title).classes('section-title')
    if subtitle:
        ui.label(subtitle).classes('subtle mb-2')


def hhmm_to_minutes(value: str) -> int:
    try:
        hh, mm = str(value).split(':')[:2]
        return int(hh) * 60 + int(mm)
    except Exception:
        return 0


def in_time_window(start_hhmm: str, end_hhmm: str) -> bool:
    now = now_ist()
    current = now.hour * 60 + now.minute
    return hhmm_to_minutes(start_hhmm) <= current <= hhmm_to_minutes(end_hhmm)


def after_time(hhmm: str) -> bool:
    now = now_ist()
    return now.hour * 60 + now.minute >= hhmm_to_minutes(hhmm)


def extract_vix_value(option_chain_response: Dict[str, Any]) -> Optional[float]:
    """FYERS option chain often carries India VIX inside data.indiavixData.

    FYERS has used slightly different key spellings in different examples, so this
    parser is intentionally tolerant.
    """
    def parse_vix_dict(vix: Any) -> Optional[float]:
        if not isinstance(vix, dict):
            return None
        for key in ['ltp', 'lp', 'last_price', 'last', 'value', 'Ltp']:
            if vix.get(key) is not None:
                try:
                    return float(vix[key])
                except Exception:
                    pass
        return None

    try:
        data = (option_chain_response or {}).get('data', {}) or {}
        for key in ['indiavixData', 'indiaVixData', 'IndiaVixData', 'india_vix_data']:
            value = parse_vix_dict(data.get(key))
            if value is not None:
                return value

        # Fallback: search option-chain rows for an India VIX-like instrument.
        for row in data.get('optionsChain', []) or []:
            text = ' '.join(str(row.get(k, '')) for k in ['symbol', 'description', 'ex_symbol', 'fyToken']).upper()
            if 'VIX' in text:
                value = parse_vix_dict(row)
                if value is not None:
                    return value
    except Exception:
        return None
    return None


def market_snapshot(config: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """Fetch NIFTY, BANKNIFTY, SENSEX, and INDIA VIX values for the rolling ticker.

    India VIX is handled separately because FYERS often exposes it through the
    option-chain payload instead of the normal quotes endpoint. Keeping it out of
    the batch quote request also prevents one invalid VIX symbol from breaking the
    index ticker values.
    """
    symbols = config.get('dashboard', {}).get('symbols', {}) or {}
    fyers = FyersClient()
    snapshot: Dict[str, Optional[float]] = {name: None for name in symbols.keys()}
    if not fyers.is_authenticated():
        return snapshot

    # 1) Normal index quotes, excluding India VIX.
    regular_symbols = {
        name: symbol
        for name, symbol in symbols.items()
        if name.strip().upper() not in {'INDIA VIX', 'INDIAVIX', 'VIX'}
    }
    try:
        ltp_map = fyers.quote_ltp_map(list(regular_symbols.values()))
        for name, symbol in regular_symbols.items():
            snapshot[name] = ltp_map.get(symbol)
    except Exception:
        pass

    # Fallback individual quote requests for any missing normal index.
    for name, symbol in regular_symbols.items():
        if snapshot.get(name) is None:
            try:
                snapshot[name] = fyers.quote_ltp(symbol)
            except Exception:
                snapshot[name] = None

    # 2) India VIX: try quote aliases first, then option-chain indiavixData.
    vix_value: Optional[float] = None
    vix_aliases = [
        symbols.get('INDIA VIX'),
        'NSE:INDIAVIX-INDEX',
        'NSE:INDIAVIX',
        'NSE:INDIA VIX-INDEX',
    ]
    for vix_symbol in [x for x in vix_aliases if x]:
        try:
            vix_value = fyers.quote_ltp(str(vix_symbol))
            if vix_value is not None:
                break
        except Exception:
            pass

    if vix_value is None:
        try:
            chain = fyers.option_chain(config.get('index_symbol', 'NSE:NIFTY50-INDEX'), 1, '')
            vix_value = extract_vix_value(chain)
        except Exception:
            pass
    snapshot['INDIA VIX'] = vix_value
    return snapshot


def format_ticker_html(snapshot: Dict[str, Optional[float]]) -> str:
    def one_round() -> str:
        parts = []
        for name, value in snapshot.items():
            display = 'N/A' if value is None else f'{value:,.2f}'
            parts.append(f"<span class='ticker-item'><span class='ticker-name'>{name}</span><span class='ticker-value'>{display}</span></span>")
        return ''.join(parts)

    content = one_round() + one_round()
    return f"<div class='ticker-shell'><div class='ticker-track'>{content}</div></div>"


def live_position_snapshot() -> Dict[str, Any]:
    """Read current live position values from the server-side LiveDataHub cache."""
    return LIVE_DATA.position_snapshot()


def open_pnl_text() -> str:
    snap = live_position_snapshot()
    return f"₹{float(snap.get('pnl', 0.0)):,.0f}"


# ----------------------------- Main page -----------------------------

@ui.page('/')
def main_page() -> None:
    cfg = load_config()
    env = load_env()
    sync_trades_excel()  # keep data/trades.xlsx updated from existing CSV records
    uploaded_bt: dict[str, pd.DataFrame | None] = {'df': None}
    control_drawer = None

    with ui.header().classes('pro-header text-white px-6'):
        with ui.row().classes('w-full items-center justify-between'):
            with ui.row().classes('items-center gap-3'):
                ui.button(icon='menu', on_click=lambda: control_drawer.toggle() if control_drawer else None).props('flat round dense').classes('mobile-menu-btn')
                ui.icon('shield').classes('text-amber-300 text-4xl')
                with ui.column().classes('gap-0'):
                    ui.label(APP_TITLE).classes('text-2xl font-black tracking-tight')
                    ui.label('Institutional Options Desk • Auto Scanner • FYERS • Telegram • Reports').classes('text-xs text-cyan-100/80 tracking-wide')
            clock_label = ui.label(now_ist().strftime('%d %b %Y  %H:%M:%S IST')).classes('text-slate-200')
            ui.timer(1.0, lambda: clock_label.set_text(now_ist().strftime('%d %b %Y  %H:%M:%S IST')))

    # Left control drawer. On mobile it opens with the hamburger button in the header.
    control_drawer = ui.left_drawer(value=False).props('show-if-above bordered').classes('pro-drawer text-white p-4')
    with control_drawer:
        with ui.row().classes('w-full items-center justify-between'):
            with ui.column().classes('gap-0'):
                ui.label('COMMAND PANEL').classes('text-lg font-black mb-1 tracking-widest text-amber-200')
                ui.label('Risk • Execution • Scanner').classes('text-xs text-cyan-100/60 mb-3')
            ui.button(icon='close', on_click=lambda: control_drawer.toggle()).props('flat round dense').classes('mobile-menu-btn')

        ui.label('Tap a section to edit settings').classes('text-xs text-cyan-100/60 mb-2')

        # Dialogs are used instead of collapsed drawer stacks. This is more reliable on mobile
        # and prevents hidden/overlapped headings.
        with ui.dialog() as execution_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Execution Mode').classes('section-title')
                mode_toggle = ui.toggle(['PAPER', 'LIVE'], value=cfg.get('mode', 'PAPER')).props('spread color=primary').classes('w-full')
                ui.label('PAPER is safe simulation. LIVE places real FYERS orders.').classes('text-xs text-slate-400 mb-3')
                live_confirm_input = ui.input('LIVE unlock text', value='LIVE').props('outlined dense type=hidden').classes('hidden')
                ui.label('LIVE orders are enabled by selecting LIVE mode. No extra unlock text required.').classes('text-xs text-amber-200')
                ui.button('Done', icon='check', on_click=execution_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as risk_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Risk & 3-Stage Trailing').classes('section-title')
                lots_input = ui.number('Lots', value=int(cfg['risk'].get('lots', 1)), min=1, max=50, step=1).props('outlined dense').classes('w-full')
                lot_size_input = ui.number('Lot size', value=int(cfg['risk'].get('lot_size', 65)), min=1, max=1000, step=1).props('outlined dense').classes('w-full')
                max_loss_input = ui.number('Max daily loss ₹', value=int(cfg['risk'].get('max_daily_loss', 3000)), min=0, step=500).props('outlined dense').classes('w-full')
                max_trades_input = ui.number('Max trades/day', value=int(cfg['risk'].get('max_trades_per_day', 3)), min=1, max=20, step=1).props('outlined dense').classes('w-full')
                sl_pct_input = ui.number('Premium SL %', value=int(float(cfg['risk'].get('stop_loss_pct', 0.20)) * 100), min=5, max=50, step=1).props('outlined dense').classes('w-full')
                sl_mode_input = ui.select(['PCT', 'POINTS'], label='SL Mode', value=str(cfg['risk'].get('sl_mode', 'POINTS'))).props('outlined dense').classes('w-full')
                sl_points_input = ui.number('SL Points', value=float(cfg['risk'].get('stop_loss_points', 10.0)), min=1, max=500, step=1).props('outlined dense').classes('w-full')
                target_mode_input = ui.select(['R', 'POINTS'], label='Target Mode', value=str(cfg['risk'].get('target_mode', 'POINTS'))).props('outlined dense').classes('w-full')
                target_points_input = ui.number('Target Points', value=float(cfg['risk'].get('target_points', 15.0)), min=1, max=1000, step=1).props('outlined dense').classes('w-full')
                ui.separator().classes('my-3')
                ui.label('3-Stage Trailing').classes('font-bold text-amber-200')
                move_cost_points_input = ui.number('Move SL to cost after +points', value=float(cfg['risk'].get('move_sl_to_cost_after_points', 10.0)), min=1, max=500, step=1).props('outlined dense').classes('w-full')
                lock_after_points_input = ui.number('Lock profit after +points', value=float(cfg['risk'].get('lock_profit_after_points', 13.0)), min=1, max=500, step=1).props('outlined dense').classes('w-full')
                lock_profit_points_input = ui.number('Lock profit points', value=float(cfg['risk'].get('lock_profit_points', 5.0)), min=0, max=500, step=1).props('outlined dense').classes('w-full')
                trail_after_points_input = ui.number('Trail after +points', value=float(cfg['risk'].get('trail_after_points', 15.0)), min=1, max=1000, step=1).props('outlined dense').classes('w-full')
                ui.button('Done', icon='check', on_click=risk_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as option_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Option Selection').classes('section-title')
                money_input = ui.select(['ATM', 'ITM', 'OTM'], label='Moneyness', value=str(cfg['option_selection'].get('moneyness', 'ATM'))).props('outlined dense').classes('w-full')
                strike_count_input = ui.number('Option chain strike count', value=int(cfg['option_selection'].get('strike_count', 10)), min=2, max=30, step=1).props('outlined dense').classes('w-full')
                ui.label('Expiry day premium selection near ₹100 is controlled from config.yaml.').classes('text-xs text-slate-400')
                ui.button('Done', icon='check', on_click=option_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as strategy_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Strategy Modules').classes('section-title')
                ui.label('All strategy modules restored. Use switches to control what the scanner is allowed to trade.').classes('text-xs text-slate-400 mb-3')
                lsm_enabled_input = ui.switch('Liquidity Sweep Momentum', value=bool(cfg['strategy'].get('enable_liquidity_sweep_momentum', True))).props('color=positive').classes('w-full')
                trap_enabled_input = ui.switch('Trap Reversal at Extreme', value=bool(cfg['strategy'].get('enable_institutional_trap', True))).props('color=positive').classes('w-full')
                pullback_enabled_input = ui.switch('VWAP Pullback Continuation', value=bool(cfg['strategy'].get('enable_pullback', True))).props('color=positive').classes('w-full')
                orb_enabled_input = ui.switch('ORB', value=bool(cfg['strategy'].get('enable_orb', True))).props('color=positive').classes('w-full')
                pdh_enabled_input = ui.switch('PDH / PDL', value=bool(cfg['strategy'].get('enable_pdh_pdl', True))).props('color=positive').classes('w-full')
                momentum_enabled_input = ui.switch('VWAP Momentum', value=bool(cfg['strategy'].get('enable_vwap_momentum', True))).props('color=positive').classes('w-full')
                zone_enabled_input = ui.switch('Smart Money Zone Reaction', value=bool(cfg['strategy'].get('enable_zone_reaction', True))).props('color=positive').classes('w-full')
                zone_reversal_input = ui.switch('Supply/Demand Reversal', value=bool(cfg['strategy'].get('enable_supply_demand_reversal', True))).props('color=positive').classes('w-full')
                zone_continuation_input = ui.switch('Higher-Low / Lower-High Continuation', value=bool(cfg['strategy'].get('enable_hl_lh_continuation', True))).props('color=positive').classes('w-full')
                ui.label('Note: enabling all strategies can increase trade count. Quality gate, regime filter and 1-min trigger still apply.').classes('text-xs text-amber-200')
                ui.button('Done', icon='check', on_click=strategy_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as pet_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Premium Expansion Trap').classes('section-title')
                pet_cfg = cfg.get('premium_expansion', {})
                pet_enabled_input = ui.switch('Enable PET Strategy', value=bool(pet_cfg.get('enabled', True))).props('color=positive').classes('w-full')
                pet_lots_input = ui.number('PET lots', value=int(pet_cfg.get('lots', 1)), min=1, max=20, step=1).props('outlined dense').classes('w-full')
                pet_sl_points_input = ui.number('PET SL points', value=float(pet_cfg.get('stop_loss_points', 10.0)), min=1, max=500, step=1).props('outlined dense').classes('w-full')
                pet_target_points_input = ui.number('PET target points', value=float(pet_cfg.get('target_points', 30.0)), min=1, max=1000, step=1).props('outlined dense').classes('w-full')
                pet_min_score_input = ui.number('PET min score', value=float(pet_cfg.get('min_score', 8.0)), min=5, max=10, step=0.1).props('outlined dense').classes('w-full')
                pet_max_chase_input = ui.number('PET max chase points', value=float(pet_cfg.get('max_chase_points', 5.0)), min=1, max=50, step=0.5).props('outlined dense').classes('w-full')
                pet_compression_input = ui.number('Premium compression max points', value=float(pet_cfg.get('premium_compression_max_points', 10.0)), min=1, max=100, step=0.5).props('outlined dense').classes('w-full')
                ui.label('PET runs independently and may enter/manage its own position even if a normal directional position is open.').classes('text-xs text-amber-200')
                ui.button('Done', icon='check', on_click=pet_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as straddle_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Long Straddle').classes('section-title')
                straddle_cfg = cfg.get('straddle', {})
                straddle_enabled_input = ui.switch('Enable straddle module', value=bool(straddle_cfg.get('enabled', False))).props('color=warning').classes('w-full')
                straddle_lots_input = ui.number('Straddle lots', value=int(straddle_cfg.get('lots', 1)), min=1, max=20, step=1).props('outlined dense').classes('w-full')
                straddle_target_input = ui.number('Straddle target ₹', value=float(straddle_cfg.get('target_profit', 1300)), min=100, max=100000, step=100).props('outlined dense').classes('w-full')
                straddle_loss_input = ui.number('Straddle max loss ₹', value=float(straddle_cfg.get('max_loss', 1000)), min=100, max=100000, step=100).props('outlined dense').classes('w-full')
                ui.label('₹1300 is a target, never a guaranteed profit. Paper-test first.').classes('text-xs text-slate-400')
                ui.button('Done', icon='check', on_click=straddle_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as regime_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Regime Filter & Whipsaw Lock').classes('section-title')
                regime_enabled_input = ui.switch('Enable regime filter', value=bool(cfg.get('regime_filter', {}).get('enabled', True))).props('color=positive').classes('w-full')
                whipsaw_enabled_input = ui.switch('Enable whipsaw lock', value=bool(cfg.get('regime_filter', {}).get('whipsaw_enabled', True))).props('color=positive').classes('w-full')
                whipsaw_losses_input = ui.number('Whipsaw max losses', value=int(cfg.get('regime_filter', {}).get('whipsaw_max_losses', 2)), min=1, max=10, step=1).props('outlined dense').classes('w-full')
                whipsaw_cooldown_input = ui.number('Whipsaw cooldown minutes', value=int(cfg.get('regime_filter', {}).get('whipsaw_cooldown_minutes', 45)), min=5, max=240, step=5).props('outlined dense').classes('w-full')
                countertrend_score_input = ui.number('Countertrend min score', value=float(cfg.get('regime_filter', {}).get('countertrend_min_score', 9.0)), min=7, max=10, step=0.1).props('outlined dense').classes('w-full')
                range_min_score_input = ui.number('Range min score', value=float(cfg.get('regime_filter', {}).get('range_min_score', 8.5)), min=7, max=10, step=0.1).props('outlined dense').classes('w-full')
                ui.label('Trend up blocks normal PE. Trend down blocks normal CE. Whipsaw lock blocks all directional trades temporarily.').classes('text-xs text-slate-400')
                ui.button('Done', icon='check', on_click=regime_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        with ui.dialog() as scanner_dialog:
            with ui.card().classes('glass-card command-dialog-card p-5'):
                ui.label('Auto Scanner').classes('section-title')
                auto_cfg = cfg.get('auto_scanner', {})
                auto_enabled_input = ui.switch('Auto scanner enabled', value=bool(auto_cfg.get('enabled', True))).props('color=positive').classes('w-full')
                scan_interval_input = ui.number('New-entry scan seconds', value=int(auto_cfg.get('scan_interval_seconds', 60)), min=15, max=300, step=15).props('outlined dense').classes('w-full')
                manage_interval_input = ui.number('Position manage seconds', value=int(auto_cfg.get('position_manage_interval_seconds', 3)), min=3, max=120, step=1).props('outlined dense').classes('w-full')
                scan_start_input = ui.input('Scanner start', value=str(auto_cfg.get('start_time', '09:30'))).props('outlined dense mask=##:##').classes('w-full')
                scan_stop_input = ui.input('Stop new entries', value=str(auto_cfg.get('stop_new_entries_time', '14:30'))).props('outlined dense mask=##:##').classes('w-full')
                ui.label('Existing positions are still managed until square-off.').classes('text-xs text-slate-400')
                ui.button('Done', icon='check', on_click=scanner_dialog.close).props('color=primary unelevated').classes('w-full mt-3')

        ui.button('Execution Mode', icon='bolt', on_click=execution_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Risk & 3-Stage Trailing', icon='shield', on_click=risk_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Option Selection', icon='tune', on_click=option_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Strategy Modules', icon='extension', on_click=strategy_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Premium Expansion Trap', icon='rocket_launch', on_click=pet_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Regime Filter', icon='route', on_click=regime_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Long Straddle', icon='call_split', on_click=straddle_dialog.open).props('flat no-caps').classes('command-section-btn')
        ui.button('Auto Scanner', icon='smart_toy', on_click=scanner_dialog.open).props('flat no-caps').classes('command-section-btn')

        def current_config() -> Dict[str, Any]:
            cfg['mode'] = str(mode_toggle.value or 'PAPER')
            cfg.setdefault('execution', {})
            cfg['execution']['live_requires_text_confirmation'] = False
            cfg['risk']['lots'] = int(lots_input.value or 1)
            cfg['risk']['lot_size'] = int(lot_size_input.value or 65)
            cfg['risk']['max_daily_loss'] = float(max_loss_input.value or 0)
            cfg['risk']['max_trades_per_day'] = int(max_trades_input.value or 1)
            cfg['risk']['stop_loss_pct'] = float(sl_pct_input.value or 20) / 100
            cfg['risk']['sl_mode'] = str(sl_mode_input.value or 'POINTS')
            cfg['risk']['stop_loss_points'] = float(sl_points_input.value or 10.0)
            cfg['risk']['target_mode'] = str(target_mode_input.value or 'POINTS')
            cfg['risk']['target_points'] = float(target_points_input.value or 15.0)
            cfg['risk']['move_sl_to_cost_after_points'] = float(move_cost_points_input.value or 10.0)
            cfg['risk']['lock_profit_after_points'] = float(lock_after_points_input.value or 13.0)
            cfg['risk']['lock_profit_points'] = float(lock_profit_points_input.value or 5.0)
            cfg['risk']['trail_after_points'] = float(trail_after_points_input.value or 15.0)
            cfg['risk']['trail_method'] = 'OPTION_CANDLE_LOW'
            cfg['option_selection']['moneyness'] = str(money_input.value or 'ATM')
            cfg['option_selection']['strike_count'] = int(strike_count_input.value or 10)
            cfg['strategy']['enable_liquidity_sweep_momentum'] = bool(lsm_enabled_input.value)
            cfg['strategy']['enable_institutional_trap'] = bool(trap_enabled_input.value)
            cfg['strategy']['enable_pullback'] = bool(pullback_enabled_input.value)
            cfg['strategy']['enable_orb'] = bool(orb_enabled_input.value)
            cfg['strategy']['enable_pdh_pdl'] = bool(pdh_enabled_input.value)
            cfg['strategy']['enable_vwap_momentum'] = bool(momentum_enabled_input.value)
            cfg['strategy']['enable_zone_reaction'] = bool(zone_enabled_input.value)
            cfg['strategy']['enable_supply_demand_reversal'] = bool(zone_reversal_input.value)
            cfg['strategy']['enable_hl_lh_continuation'] = bool(zone_continuation_input.value)
            cfg.setdefault('regime_filter', {})
            cfg['regime_filter']['enabled'] = bool(regime_enabled_input.value)
            cfg['regime_filter']['whipsaw_enabled'] = bool(whipsaw_enabled_input.value)
            cfg['regime_filter']['whipsaw_max_losses'] = int(whipsaw_losses_input.value or 2)
            cfg['regime_filter']['whipsaw_cooldown_minutes'] = int(whipsaw_cooldown_input.value or 45)
            cfg['regime_filter']['countertrend_min_score'] = float(countertrend_score_input.value or 9.0)
            cfg['regime_filter']['range_min_score'] = float(range_min_score_input.value or 8.5)
            cfg.setdefault('auto_scanner', {})
            cfg['auto_scanner']['enabled'] = bool(auto_enabled_input.value)
            cfg['auto_scanner']['scan_interval_seconds'] = int(scan_interval_input.value or 60)
            cfg['auto_scanner']['position_manage_interval_seconds'] = int(manage_interval_input.value or 10)
            cfg['auto_scanner']['start_time'] = str(scan_start_input.value or '09:30')
            cfg.setdefault('premium_expansion', {})
            cfg['premium_expansion']['enabled'] = bool(pet_enabled_input.value)
            cfg['premium_expansion']['independent'] = True
            cfg['premium_expansion']['lots'] = int(pet_lots_input.value or 1)
            cfg['premium_expansion']['stop_loss_points'] = float(pet_sl_points_input.value or 10.0)
            cfg['premium_expansion']['target_points'] = float(pet_target_points_input.value or 30.0)
            cfg['premium_expansion']['min_score'] = float(pet_min_score_input.value or 8.0)
            cfg['premium_expansion']['max_chase_points'] = float(pet_max_chase_input.value or 5.0)
            cfg['premium_expansion']['premium_compression_max_points'] = float(pet_compression_input.value or 10.0)
            cfg.setdefault('straddle', {})
            cfg['straddle']['enabled'] = bool(straddle_enabled_input.value)
            cfg['straddle']['lots'] = int(straddle_lots_input.value or 1)
            cfg['straddle']['target_profit'] = float(straddle_target_input.value or 1300)
            cfg['straddle']['max_loss'] = float(straddle_loss_input.value or 1000)
            cfg['auto_scanner']['stop_new_entries_time'] = str(scan_stop_input.value or '14:30')
            # Keep strategy entry window aligned with the automatic scanner window.
            cfg['strategy']['start_time'] = cfg['auto_scanner']['start_time']
            cfg['strategy']['no_new_entry_after'] = cfg['auto_scanner']['stop_new_entries_time']
            return cfg

        def save_current_config() -> None:
            save_config(current_config())
            ui.notify(f'Saved {CONFIG_PATH}', type='positive')

        ui.button('Save config.yaml', icon='save', on_click=save_current_config).props('color=primary unelevated').classes('w-full mt-3')
        ui.button('Refresh page', icon='refresh', on_click=lambda: ui.run_javascript('location.reload()')).props('flat color=secondary').classes('w-full')

    auto_scan_state: Dict[str, Any] = AUTO_SCANNER.state()

    with ui.column().classes('app-shell w-full px-6 py-5 gap-4'):
        # Top metrics
        metric_row = ui.row().classes('w-full grid grid-cols-1 md:grid-cols-7 gap-4')
        with metric_row:
            mode_card_value = ui.label('')
            trades_card_value = ui.label('')
            pnl_card_value = ui.label('')
            open_pnl_card_value = ui.label('')
            scanner_card_value = ui.label('')
            regime_card_value = ui.label('')
            regime_card_subtitle = ui.label('')
            time_card_value = ui.label('')

        # Re-render metric cards through a container for fresh values.
        metric_row.clear()
        with metric_row:
            with ui.card().classes('metric-card w-full'):
                ui.label('Mode').classes('metric-title')
                mode_card_value = ui.label(str(mode_toggle.value)).classes('metric-value')
                ui.label('PAPER recommended first').classes('subtle text-xs')
            with ui.card().classes('metric-card w-full'):
                ui.label('Trades Today').classes('metric-title')
                trades_card_value = ui.label(str(trades_today_count())).classes('metric-value')
                ui.label('Entry count from local trade log').classes('subtle text-xs')
            with ui.card().classes('metric-card w-full'):
                ui.label('Realized P&L Today').classes('metric-title')
                pnl_card_value = ui.label(f"₹{realized_pnl_today():,.0f}").classes('metric-value')
                ui.label('Closed trades after brokerage approximation').classes('subtle text-xs')
            with ui.card().classes('metric-card w-full'):
                ui.label('Open P&L').classes('metric-title')
                open_pnl_card_value = ui.label(open_pnl_text()).classes('metric-value')
                ui.label('Auto-updates from option LTP if available').classes('subtle text-xs')
            with ui.card().classes('metric-card w-full'):
                ui.label('Auto Scanner').classes('metric-title')
                scanner_card_value = ui.label(auto_scan_state['last_status']).classes('metric-value')
                ui.label('09:30 to 14:30 new-entry window').classes('subtle text-xs')
            with ui.card().classes('metric-card w-full'):
                ui.label('Regime').classes('metric-title')
                regime_card_value = ui.label('Loading').classes('metric-value')
                regime_card_subtitle = ui.label('Regime filter status').classes('subtle text-xs')
            with ui.card().classes('metric-card w-full'):
                ui.label('IST Time').classes('metric-title')
                time_card_value = ui.label(now_ist().strftime('%H:%M:%S')).classes('metric-value')
                ui.label('NSE market timezone').classes('subtle text-xs')

        def refresh_metrics() -> None:
            mode_card_value.set_text(str(mode_toggle.value))
            trades_card_value.set_text(str(trades_today_count()))
            pnl_card_value.set_text(f"₹{realized_pnl_today():,.0f}")
            open_pnl_card_value.set_text(open_pnl_text())
            scanner_card_value.set_text(str(auto_scan_state.get('last_status', 'WAITING')))
            time_card_value.set_text(now_ist().strftime('%H:%M:%S'))

        ui.timer(3.0, refresh_metrics)

        def refresh_regime_card() -> None:
            try:
                config = current_config()
                if not bool(config.get('regime_filter', {}).get('enabled', True)):
                    regime_card_value.set_text('OFF')
                    regime_card_subtitle.set_text('Regime filter disabled')
                    return
                fy = FyersClient()
                if not fy.is_authenticated():
                    regime_card_value.set_text('AUTH')
                    regime_card_subtitle.set_text('Login required')
                    return
                end = now_ist().date()
                start = end - timedelta(days=5)
                hist = fy.history_df(config.get('index_symbol', 'NSE:NIFTY50-INDEX'), config.get('resolution', '5'), start, end)
                if config.get('use_last_completed_candle', True):
                    hist = remove_incomplete_last_candle(hist, config.get('resolution', '5'))
                state = classify_regime(hist, config)
                regime_card_value.set_text(state.regime)
                regime_card_subtitle.set_text(state.reason[:80])
            except Exception as exc:
                regime_card_value.set_text('UNKNOWN')
                regime_card_subtitle.set_text(str(exc)[:80])

        ui.timer(30.0, refresh_regime_card)
        refresh_regime_card()

        # Rolling live market tape: NIFTY, India VIX, Bank Nifty, Sensex.
        ticker_box = ui.html(format_ticker_html({'NIFTY': None, 'INDIA VIX': None, 'BANKNIFTY': None, 'SENSEX': None})).classes('w-full')

        def refresh_ticker() -> None:
            try:
                snap = LIVE_DATA.market_snapshot().get('values', {})
                # Order the tape as requested. Values are read from server-side cache;
                # this does not block the UI with direct FYERS calls.
                ordered = {
                    'NIFTY': snap.get('NIFTY'),
                    'INDIA VIX': snap.get('INDIA VIX'),
                    'BANKNIFTY': snap.get('BANKNIFTY'),
                    'SENSEX': snap.get('SENSEX'),
                }
                ticker_box.set_content(format_ticker_html(ordered))
            except Exception:
                ticker_box.set_content(format_ticker_html({'NIFTY': None, 'INDIA VIX': None, 'BANKNIFTY': None, 'SENSEX': None}))

        ui.timer(float(cfg.get('dashboard', {}).get('ticker_refresh_seconds', 5)), refresh_ticker)
        refresh_ticker()

        # Broker-like live position monitor. Only labels update; no table/card rebuild.
        with ui.card().classes('glass-card w-full p-4'):
            ui.label('Live Position Monitor').classes('section-title')
            with ui.row().classes('w-full grid grid-cols-1 md:grid-cols-6 gap-4'):
                live_kind_label = ui.label('NO POSITION').classes('metric-value')
                live_symbol_label = ui.label('-').classes('subtle')
                live_ltp_label = ui.label('LTP: -').classes('subtle')
                live_pnl_label = ui.label('P&L: ₹0').classes('subtle')
                live_sl_target_label = ui.label('SL/TGT: -').classes('subtle')
                live_update_label = ui.label('Updated: -').classes('subtle')

        def refresh_live_position_monitor() -> None:
            snap = live_position_snapshot()
            kind = str(snap.get('kind', 'NO_POSITION'))
            live_kind_label.set_text(kind)
            live_symbol_label.set_text(f"{snap.get('side', '-')} | {snap.get('symbol', '-')}")
            if kind == 'STRADDLE':
                live_ltp_label.set_text(f"CE {float(snap.get('ce_ltp', 0)):.2f} | PE {float(snap.get('pe_ltp', 0)):.2f} | Total {float(snap.get('ltp', 0)):.2f}")
                live_sl_target_label.set_text(f"MaxLoss ₹{abs(float(snap.get('sl', 0))):,.0f} | Target ₹{float(snap.get('target', 0)):,.0f}")
            elif kind == 'DIRECTIONAL':
                live_ltp_label.set_text(f"LTP {float(snap.get('ltp', 0)):.2f} | Entry {float(snap.get('entry', 0)):.2f}")
                live_sl_target_label.set_text(f"SL {float(snap.get('sl', 0)):.2f} | Target {float(snap.get('target', 0)):.2f}")
            else:
                live_ltp_label.set_text('LTP: -')
                live_sl_target_label.set_text('SL/TGT: -')
            live_pnl_label.set_text(f"P&L ₹{float(snap.get('pnl', 0)):,.0f} | Qty {int(snap.get('qty', 0))}")
            live_update_label.set_text(f"{snap.get('source', '-')} | {snap.get('updated', '-')}")

        ui.timer(3.0, refresh_live_position_monitor)
        refresh_live_position_monitor()

        with ui.tabs().classes('w-full bg-[#0f172a] rounded-xl text-white') as tabs:
            auth_tab = ui.tab('Auth', icon='lock')
            dashboard_tab = ui.tab('Dashboard', icon='monitoring')
            trade_tab = ui.tab('Trade Control', icon='smart_toy')
            pet_tab = ui.tab('PET', icon='rocket_launch')
            straddle_tab = ui.tab('Straddle', icon='call_split')
            reports_tab = ui.tab('Reports', icon='summarize')
            backtest_tab = ui.tab('Backtest', icon='science')
            rules_tab = ui.tab('Strategy Rules', icon='rule')

        with ui.tab_panels(tabs, value=dashboard_tab).classes('w-full bg-transparent'):
            # ---------------- Auth ----------------
            with ui.tab_panel(auth_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    section('FYERS Authentication', 'Generate FYERS login URL, paste auth_code, and save data/token.json.')
                    missing = [k for k, v in env.items() if k.startswith('FYERS_') and not v]
                    if missing:
                        ui.html(f"{status_pill('BLOCKED')} <span style='margin-left:8px'>Missing in .env: {', '.join(missing)}. Copy .env.example to .env.</span>")
                    else:
                        ui.html(f"{status_pill('OK')} <span style='margin-left:8px'>FYERS credentials found in .env</span>")

                    if TOKEN_PATH.exists():
                        ui.html(f"{status_pill('OK')} <span style='margin-left:8px'>Token file exists: {TOKEN_PATH}</span>")
                    else:
                        ui.html(f"{status_pill('NO_POSITION')} <span style='margin-left:8px'>No token yet. Generate auth URL and save token.</span>")

                    auth_url_box = ui.column().classes('w-full')
                    auth_code_input = ui.input('Paste auth_code from redirected URL').props('outlined type=password').classes('w-full')

                    def generate_auth_url() -> None:
                        auth_url_box.clear()
                        try:
                            url = FyersClient().generate_auth_url()
                            with auth_url_box:
                                ui.label('Open this FYERS login URL:').classes('font-bold text-sky-200')
                                ui.link(url, url, new_tab=True).classes('break-all')
                                ui.code(url).classes('w-full')
                        except Exception as exc:
                            with auth_url_box:
                                ui.html(f"{status_pill('ERROR')} <span style='margin-left:8px'>{exc}</span>")

                    def save_token() -> None:
                        try:
                            token = FyersClient().generate_token(str(auth_code_input.value or '').strip())
                            ui.notify('Token saved. You can use Dashboard / Trade Control now.', type='positive')
                            auth_url_box.clear()
                            with auth_url_box:
                                ui.html(f"{status_pill('OK')} <span style='margin-left:8px'>Token saved to {TOKEN_PATH}</span>")
                                ui.code(safe_json({k: v for k, v in token.items() if k != 'access_token'})).classes('w-full')
                        except Exception as exc:
                            ui.notify(str(exc), type='negative')

                    with ui.row().classes('gap-3 mt-3'):
                        ui.button('Generate FYERS Login URL', icon='link', on_click=generate_auth_url).props('color=primary unelevated')
                        ui.button('Exchange auth_code and Save Token', icon='vpn_key', on_click=save_token).props('color=positive unelevated')

                    with ui.expansion('Telegram Notification Setup', icon='send', value=False).classes('w-full mt-4'):
                        ui.markdown('Add `TELEGRAM_ENABLED`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID` in `.env`.')
                        sample_msg = "🟢 <b>OPTION TRADE | ENTRY</b>\n<b>Mode:</b> PAPER\n<b>Symbol:</b> NSE:NIFTY...CE\n<b>Side:</b> CE\n<b>Qty:</b> 75\n<b>Price:</b> 112.50\n<b>Time:</b> 06-Jul-2026 10:15:00 IST\n<b>Reason:</b> Institutional Bear Trap Reversal | score=8.5/10"
                        ui.code(sample_msg).classes('w-full')
                        ui.button('Send Telegram Test', icon='send', on_click=lambda: ui.notify('Telegram test sent' if send_telegram_message(sample_msg) else 'Telegram not enabled or send failed', type='positive')).props('color=secondary unelevated')

            # ---------------- Dashboard ----------------
            with ui.tab_panel(dashboard_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    with ui.row().classes('w-full items-center justify-between'):
                        section('Live Market Dashboard', 'NIFTY chart, signal read, and option-chain snapshot.')
                        dashboard_status = ui.label('Click Refresh Dashboard').classes('subtle')
                    dashboard_container = ui.column().classes('w-full gap-4')

                    def refresh_dashboard() -> None:
                        config = current_config()
                        dashboard_container.clear()
                        dashboard_status.set_text('Refreshing...')
                        try:
                            fyers = FyersClient()
                            if not fyers.is_authenticated():
                                dashboard_status.set_text('Not authenticated')
                                with dashboard_container:
                                    ui.html(f"{status_pill('AUTH_ERROR')} <span style='margin-left:8px'>Authenticate first in Auth tab.</span>")
                                return

                            quote = fyers.quote_ltp(config.get('index_symbol', 'NSE:NIFTY50-INDEX'))
                            end = now_ist().date()
                            start = end - timedelta(days=5)
                            hist = fyers.history_df(config.get('index_symbol', 'NSE:NIFTY50-INDEX'), config.get('resolution', '5'), start, end)
                            if config.get('use_last_completed_candle', True):
                                hist = remove_incomplete_last_candle(hist, config.get('resolution', '5'))
                            ind = add_indicators(hist, config['strategy']['rsi_period'], config['strategy']['swing_lookback'])
                            if ind.empty:
                                dashboard_status.set_text('No candle data')
                                with dashboard_container:
                                    ui.html(f"{status_pill('DATA_ERROR')} <span style='margin-left:8px'>No NIFTY candle data returned. Check FYERS token/session or market data availability.</span>")
                                return
                            signal = NiftyMomentumStrategy(config).evaluate(ind, require_option_confirmation=False)

                            with dashboard_container:
                                with ui.row().classes('w-full grid grid-cols-1 md:grid-cols-3 gap-4'):
                                    metric_card('NIFTY LTP', f'{quote:,.2f}' if quote else 'N/A', 'FYERS quote')
                                    sig_label = signal.direction if not signal.strategy_name else f"{signal.direction} | {signal.strategy_name}"
                                    metric_card('Preliminary Signal', sig_label, f"Score {signal.score:.1f}/10; option confirmation happens during entry cycle")
                                    metric_card('Entry Window', f"{config['strategy']['start_time']}–{config['strategy']['no_new_entry_after']}", 'IST')

                                # Graph removed as requested. Show an institutional level board instead.
                                last_row = ind.iloc[-1]
                                level_rows = [
                                    {'Metric': 'Spot Close', 'Value': f"{float(last_row['close']):.2f}"},
                                    {'Metric': 'VWAP', 'Value': f"{float(last_row['vwap']):.2f}"},
                                    {'Metric': 'RSI', 'Value': f"{float(last_row['rsi']):.1f}"},
                                    {'Metric': 'Prev Swing High', 'Value': f"{float(last_row['prev_swing_high']):.2f}"},
                                    {'Metric': 'Prev Swing Low', 'Value': f"{float(last_row['prev_swing_low']):.2f}"},
                                    {'Metric': 'Last Candle Time', 'Value': str(last_row['datetime'])},
                                ]
                                ui.table(columns=table_columns(['Metric', 'Value']), rows=level_rows, row_key='Metric').classes('w-full')

                                with ui.expansion('Why this signal?', icon='psychology', value=True).classes('w-full'): 
                                    ui.markdown('\n'.join([f'- {x}' for x in signal.reason]) or '- No reason data')

                                with ui.expansion('Option chain snapshot', icon='view_list').classes('w-full'):
                                    chain = fyers.option_chain(config.get('index_symbol', 'NSE:NIFTY50-INDEX'), config['option_selection']['strike_count'], '')
                                    ui.code(safe_json(option_chain_summary(chain))).classes('w-full')
                                    oc_df = option_chain_dataframe(chain)
                                    if not oc_df.empty:
                                        ui.table(
                                            columns=table_columns(oc_df.columns),
                                            rows=dataframe_rows(oc_df.sort_values(['strike', 'option_type']), 100),
                                            row_key='symbol',
                                        ).classes('w-full')
                                    else:
                                        ui.label('No option-chain rows returned.').classes('subtle')
                            dashboard_status.set_text(f'Last refresh: {now_ist().strftime("%H:%M:%S") }')
                        except Exception as exc:
                            dashboard_status.set_text('Error')
                            with dashboard_container:
                                ui.html(f"{status_pill('ERROR')} <span style='margin-left:8px'>{exc}</span>")

                    ui.button('Refresh Dashboard Now', icon='refresh', on_click=refresh_dashboard).props('color=primary unelevated').classes('mt-2')
                    ui.label('Auto refresh for this heavy dashboard panel is disabled to keep controls responsive. Market tape, P&L and scanner status still update automatically.').classes('subtle text-xs mt-2')

            # ---------------- Trade Control ----------------
            with ui.tab_panel(trade_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    section('Trade Control', 'Run one algo cycle, manage an open position, or square off manually.')
                    ui.label('One cycle: if no position, scan for entry; if a position exists, manage SL/trailing/exit.').classes('subtle')

                    with ui.card().classes('glass-card w-full p-4 mt-3'):
                        ui.label('Automatic Scanner Status').classes('font-bold text-sky-200')
                        auto_status_html = ui.html(status_pill(auto_scan_state['last_status']))
                        auto_message_label = ui.label(auto_scan_state['last_message']).classes('subtle')
                        auto_last_label = ui.label(f"Last run: {auto_scan_state['last_run']}").classes('subtle text-xs')
                        ui.label('The scanner checks continuously. New entries only 09:30–14:30; open positions are managed automatically until square-off.').classes('text-xs text-slate-400')

                    with ui.card().classes('glass-card w-full p-4 mt-3'):
                        ui.label('Emergency Controls').classes('font-bold text-red-200')
                        kill_status_label = ui.label('').classes('subtle')

                        def refresh_kill_status() -> None:
                            st = kill_switch_status()
                            kill_status_label.set_text(f"Kill switch: {'ACTIVE' if st['active'] else 'OFF'} | reason: {st.get('reason') or '-'}")

                        def activate_kill() -> None:
                            set_kill_switch(True, 'Activated from dashboard')
                            refresh_kill_status(); refresh_metrics()
                            ui.notify('Emergency kill switch activated', type='negative')

                        def deactivate_kill() -> None:
                            set_kill_switch(False, 'Deactivated from dashboard')
                            refresh_kill_status(); refresh_metrics()
                            ui.notify('Emergency kill switch deactivated', type='positive')

                        with ui.row().classes('gap-3'):
                            ui.button('Activate Kill Switch', icon='dangerous', on_click=activate_kill).props('color=negative unelevated')
                            ui.button('Deactivate', icon='check_circle', on_click=deactivate_kill).props('color=positive unelevated')
                        refresh_kill_status()
                        ui.timer(10.0, refresh_kill_status)

                    result_container = ui.column().classes('w-full mt-4')
                    diagnostic_container = ui.column().classes('w-full mt-4')
                    state_container = ui.column().classes('w-full mt-4')

                    def refresh_state() -> None:
                        state_container.clear()
                        with state_container:
                            pos = get_open_position()
                            with ui.expansion('Open Directional Position', icon='account_balance_wallet', value=True).classes('w-full'):
                                if pos:
                                    ui.code(safe_json(pos.to_dict())).classes('w-full')
                                else:
                                    ui.label('No open directional position in local state.').classes('subtle')

                            with ui.expansion('Open Straddle Position', icon='call_split', value=True).classes('w-full'):
                                spos = get_open_straddle_position()
                                if spos:
                                    ui.code(safe_json(spos.to_dict())).classes('w-full')
                                else:
                                    ui.label('No open straddle in local state.').classes('subtle')

                            trades = load_trades()
                            today = now_ist().date()
                            today_trades = trades[trades['timestamp'].dt.date == today].copy() if not trades.empty else trades

                            with ui.expansion('Latest Trade Intelligence', icon='psychology', value=True).classes('w-full'):
                                if today_trades.empty:
                                    ui.label('No trade intelligence for today yet.').classes('subtle')
                                else:
                                    latest = today_trades.sort_values('timestamp', ascending=False).iloc[0]
                                    insight = build_trade_insight(
                                        latest.get('event', ''),
                                        latest.get('direction', ''),
                                        latest.get('pnl', 0),
                                        latest.get('message', ''),
                                        latest.get('timestamp', None),
                                        latest.get('strategy_name', ''),
                                        latest.get('signal_score', 0),
                                    )
                                    with ui.row().classes('w-full grid grid-cols-1 md:grid-cols-4 gap-4'):
                                        metric_card('Quality', insight['exit_quality'])
                                        metric_card('Reason', insight['reason_summary'])
                                        metric_card('P&L', insight['pnl'])
                                        metric_card('Time Context', insight['time_context'])
                                    ui.markdown(format_insight_text(insight)).classes('w-full')

                            with ui.expansion("Today's Trade Log", icon='receipt_long', value=True).classes('w-full'):
                                ui.label('Showing one row per trade for today. Raw ENTRY/EXIT events remain saved for audit and reports.').classes('subtle text-xs')
                                today_trade_summary = paired_trade_rows(today_trades)
                                if today_trade_summary.empty:
                                    ui.label('No trades logged today.').classes('subtle')
                                else:
                                    rows = dataframe_rows(today_trade_summary, 250)
                                    ui.table(columns=table_columns(today_trade_summary.columns), rows=rows, row_key='entry_time').classes('w-full')

                    def run_cycle() -> None:
                        if AUTO_SCANNER.state().get('running'):
                            ui.notify('Auto scanner cycle is running. Wait a few seconds.', type='warning')
                            return
                        engine = AlgoEngine(current_config(), mode=str(mode_toggle.value or 'PAPER'))
                        result = engine.run_cycle(live_confirmation=str(live_confirm_input.value or ''))
                        render_result(result_container, result)
                        refresh_state()
                        refresh_metrics()

                    def manage_position() -> None:
                        if AUTO_SCANNER.state().get('running'):
                            ui.notify('Auto scanner cycle is running. Wait a few seconds.', type='warning')
                            return
                        engine = AlgoEngine(current_config(), mode=str(mode_toggle.value or 'PAPER'))
                        result = engine.manage_open_position()
                        render_result(result_container, result)
                        refresh_state()
                        refresh_metrics()

                    def squareoff() -> None:
                        if AUTO_SCANNER.state().get('running'):
                            ui.notify('Auto scanner cycle is running. Wait a few seconds before manual square-off.', type='warning')
                            return
                        engine = AlgoEngine(current_config(), mode=str(mode_toggle.value or 'PAPER'))
                        result = engine.manual_squareoff()
                        render_result(result_container, result)
                        refresh_state()
                        refresh_metrics()

                    def clear_local_directional_state() -> None:
                        clear_open_position()
                        ui.notify('Local directional position state cleared. Use only after confirming broker position is already closed.', type='warning')
                        refresh_state()
                        refresh_metrics()

                    def run_no_trade_diagnostic() -> None:
                        diagnostic_container.clear()
                        engine = AlgoEngine(current_config(), mode=str(mode_toggle.value or 'PAPER'))
                        result = engine.diagnostic_scan()
                        checks = result.diagnostics.get('checks', []) if result.diagnostics else []
                        with diagnostic_container:
                            with ui.card().classes('glass-card w-full p-4'):
                                ui.html(f"{status_pill(result.status)} <span style='margin-left:8px'>{result.message}</span>")
                                ui.label('This is a dry-run diagnostic. It never places orders.').classes('subtle text-xs')
                                if checks:
                                    checks_df = pd.DataFrame(checks)
                                    ui.table(columns=table_columns(checks_df.columns), rows=dataframe_rows(checks_df, 100), row_key='check').classes('w-full')
                                if result.signal:
                                    with ui.expansion('Signal snapshot', icon='psychology', value=False).classes('w-full'):
                                        ui.code(safe_json(result.signal.to_dict())).classes('w-full')
                                if result.diagnostics:
                                    with ui.expansion('Full diagnostics', icon='bug_report', value=False).classes('w-full'):
                                        ui.code(safe_json(result.diagnostics)).classes('w-full')

                    def refresh_auto_status() -> None:
                        # Push current dashboard controls into the server-side scanner, then display scanner state.
                        AUTO_SCANNER.configure(config=current_config(), live_confirmation=str(live_confirm_input.value or ''))
                        auto_scan_state.clear()
                        auto_scan_state.update(AUTO_SCANNER.state())
                        auto_status_html.set_content(status_pill(str(auto_scan_state.get('last_status', 'WAITING'))))
                        auto_message_label.set_text(str(auto_scan_state.get('last_message', '')))
                        auto_last_label.set_text(
                            f"Last run: {auto_scan_state.get('last_run', '-')}; "
                            f"next: {auto_scan_state.get('next_run', '-')}; "
                            f"cycles: {auto_scan_state.get('cycles', 0)}; "
                            f"mode: {auto_scan_state.get('mode', 'PAPER')}"
                        )

                    # UI updater only. The real scanner runs server-side in AUTO_SCANNER.
                    ui.timer(5.0, refresh_auto_status)
                    refresh_auto_status()

                    with ui.row().classes('gap-3 mt-3'):
                        ui.button('Run Algo Cycle', icon='play_arrow', on_click=run_cycle).props('color=primary unelevated')
                        ui.button('Why No Trade?', icon='help', on_click=run_no_trade_diagnostic).props('color=secondary unelevated')
                        ui.button('Manage / Sync Position', icon='sync', on_click=manage_position).props('color=secondary unelevated')
                        ui.button('Manual Square-off', icon='stop_circle', on_click=squareoff).props('color=negative unelevated')
                        ui.button('Clear Local Position State', icon='delete_sweep', on_click=clear_local_directional_state).props('color=warning unelevated')
                        ui.button('Refresh State', icon='refresh', on_click=refresh_state).props('flat color=primary')

                    with ui.expansion('Manual Order Test', icon='bolt', value=False).classes('w-full'):
                        ui.label('Use this to verify FYERS order placement. PAPER mode creates a paper order only. LIVE mode sends real FYERS order after LIVE unlock.').classes('subtle text-xs')
                        manual_symbol = ui.input('Option Symbol', placeholder='NSE:NIFTY2670724500CE').props('outlined dense').classes('w-full')
                        with ui.row().classes('gap-3 items-end'):
                            manual_side = ui.select(['BUY', 'SELL'], value='BUY', label='Side').props('outlined dense').classes('w-32')
                            manual_qty = ui.number('Qty', value=int(cfg.get('risk', {}).get('lot_size', 65)), min=1, step=1).props('outlined dense').classes('w-40')
                        manual_order_result = ui.column().classes('w-full mt-2')

                        def clear_manual_output() -> None:
                            manual_order_result.clear()
                            result_container.clear()
                            ui.notify('Manual order output cleared', type='info')

                        def place_manual_order() -> None:
                            symbol = str(manual_symbol.value or '').strip()
                            if not symbol:
                                ui.notify('Enter symbol first', type='warning')
                                return
                            mode = str(mode_toggle.value or 'PAPER')
                            fy = FyersClient()
                            try:
                                ref_price = fy.quote_ltp(symbol) or 0.0
                            except Exception:
                                ref_price = 0.0
                            broker = ExecutionBroker(fy, mode=mode, config=current_config())
                            if str(manual_side.value).upper() == 'BUY':
                                result = broker.buy_market(symbol, int(manual_qty.value or 1), reference_price=ref_price)
                            else:
                                result = broker.sell_market(symbol, int(manual_qty.value or 1), reference_price=ref_price)
                            ui.notify(result.message if result.ok else f'Order failed: {result.message}', type='positive' if result.ok else 'negative')
                            manual_order_result.clear()
                            with manual_order_result:
                                ui.code(safe_json({'ok': result.ok, 'order_id': result.order_id, 'message': result.message, 'raw': result.raw})).classes('w-full')

                        with ui.row().classes('gap-3'):
                            ui.button('Place Test Order', icon='send', on_click=place_manual_order).props('color=warning unelevated')
                            ui.button('Clear Output', icon='delete', on_click=clear_manual_output).props('flat color=secondary')

                    refresh_state()
                    ui.label('Position state is manual-refresh to avoid interrupting controls. Scanner status and P&L update automatically.').classes('subtle text-xs')

            # ---------------- Premium Expansion Trap ----------------
            with ui.tab_panel(pet_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    section('Premium Expansion Trap', 'Independent premium-expansion option buying strategy. Runs separately from normal directional position.')
                    ui.markdown('''
**Concept:** Wait for option premium compression, then enter only when premium expands from compression after active range pressure.  
**Risk:** Uses 10-point default SL and 30-point target for 1:3 structure. This module can run independently.
                    ''')
                    pet_result = ui.column().classes('w-full mt-3')
                    pet_state_box = ui.column().classes('w-full mt-3')

                    def show_pet_state() -> None:
                        pet_state_box.clear()
                        with pet_state_box:
                            pos = get_open_pet_position()
                            if pos:
                                ui.code(safe_json(pos.to_dict())).classes('w-full')
                            else:
                                ui.label('No open PET position. Enable PET in Command Panel → Premium Expansion Trap.').classes('subtle')

                    def pet_scan_enter() -> None:
                        result = PremiumExpansionEngine(current_config(), mode=str(mode_toggle.value or 'PAPER')).enter(live_confirmation=str(live_confirm_input.value or ''))
                        render_result(pet_result, result)
                        show_pet_state(); refresh_metrics()

                    def pet_manage() -> None:
                        result = PremiumExpansionEngine(current_config(), mode=str(mode_toggle.value or 'PAPER')).manage()
                        render_result(pet_result, result)
                        show_pet_state(); refresh_metrics()

                    def clear_local_pet() -> None:
                        clear_open_pet_position()
                        ui.notify('Local PET state cleared. Use only after confirming broker position is already closed.', type='warning')
                        show_pet_state(); refresh_metrics()

                    with ui.row().classes('gap-3'):
                        ui.button('Scan / Enter PET', icon='rocket_launch', on_click=pet_scan_enter).props('color=primary unelevated')
                        ui.button('Manage PET', icon='sync', on_click=pet_manage).props('color=secondary unelevated')
                        ui.button('Clear Local PET State', icon='delete_sweep', on_click=clear_local_pet).props('color=warning unelevated')
                        ui.button('Refresh PET State', icon='refresh', on_click=show_pet_state).props('flat color=primary')

                    show_pet_state()

            # ---------------- Straddle ----------------
            with ui.tab_panel(straddle_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    section('Long ATM Straddle', 'Option-buying volatility strategy. ₹1300 is a target, not a guaranteed profit.')
                    ui.markdown('''
**Concept:** Buy ATM CE + ATM PE only when NIFTY is compressed near VWAP and total premium is tradable.  
**Exit:** target profit, max loss, trailing giveback, or time exit.
                    ''')
                    straddle_result = ui.column().classes('w-full mt-3')
                    straddle_state_box = ui.column().classes('w-full mt-3')

                    def show_straddle_state() -> None:
                        straddle_state_box.clear()
                        with straddle_state_box:
                            pos = get_open_straddle_position()
                            if pos:
                                ui.code(safe_json(pos.to_dict())).classes('w-full')
                            else:
                                ui.label('No open straddle. Enable straddle in config/sidebar before auto trading.').classes('subtle')

                    def straddle_scan_enter() -> None:
                        result = StraddleEngine(current_config(), mode=str(mode_toggle.value or 'PAPER')).enter(live_confirmation=str(live_confirm_input.value or ''))
                        render_result(straddle_result, result)
                        show_straddle_state(); refresh_metrics()

                    def straddle_manage() -> None:
                        result = StraddleEngine(current_config(), mode=str(mode_toggle.value or 'PAPER')).manage()
                        render_result(straddle_result, result)
                        show_straddle_state(); refresh_metrics()

                    def clear_local_straddle() -> None:
                        clear_open_straddle_position()
                        ui.notify('Local straddle state cleared. Use only after confirming broker position is already closed.', type='warning')
                        show_straddle_state(); refresh_metrics()

                    with ui.row().classes('gap-3'):
                        ui.button('Scan / Enter Straddle', icon='add_circle', on_click=straddle_scan_enter).props('color=primary unelevated')
                        ui.button('Manage / Sync Straddle', icon='sync', on_click=straddle_manage).props('color=secondary unelevated')
                        ui.button('Clear Local Straddle State', icon='delete_sweep', on_click=clear_local_straddle).props('color=warning unelevated')
                        ui.button('Refresh Straddle State', icon='refresh', on_click=show_straddle_state).props('flat color=primary')

                    show_straddle_state()
                    ui.label('Straddle state is manual-refresh/sync to avoid interrupting controls.').classes('subtle text-xs')

            # ---------------- Reports ----------------
            with ui.tab_panel(reports_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    section('Trade Reports & History', 'Filter old trades by date/month, view win-loss statistics, and generate Excel reports.')
                    report_box = ui.column().classes('w-full mt-4')
                    today_text = str(now_ist().date())
                    report_start = ui.input('Start date', value=today_text).props('outlined dense mask=####-##-##')
                    report_end = ui.input('End date', value=today_text).props('outlined dense mask=####-##-##')
                    report_month = ui.input('Month filter YYYY-MM', value=now_ist().strftime('%Y-%m')).props('outlined dense mask=####-##')

                    def apply_month_filter() -> None:
                        try:
                            y, m = [int(x) for x in str(report_month.value).split('-')]
                            last_day = calendar.monthrange(y, m)[1]
                            report_start.value = f'{y:04d}-{m:02d}-01'
                            report_end.value = f'{y:04d}-{m:02d}-{last_day:02d}'
                            render_report()
                        except Exception as exc:
                            ui.notify(f'Invalid month: {exc}', type='negative')

                    def render_report() -> None:
                        report_box.clear()
                        df = filter_trades(str(report_start.value), str(report_end.value))
                        summary = summarize_trades(df)
                        with report_box:
                            with ui.row().classes('w-full grid grid-cols-1 md:grid-cols-6 gap-4'):
                                metric_card('Entries', str(summary.get('entries', 0)))
                                metric_card('Wins', str(summary.get('wins', 0)))
                                metric_card('Losses', str(summary.get('losses', 0)))
                                metric_card('Win Rate', f"{summary.get('win_rate', 0):.2f}%")
                                metric_card('Net P&L', f"₹{summary.get('net_pnl', 0):,.0f}")
                                metric_card('Profit Factor', str(summary.get('profit_factor', 0)))
                            if df.empty:
                                ui.label('No trades found for selected date range.').classes('subtle')
                            else:
                                strat_df = grouped_summary(df, 'strategy_name')
                                slot_df = grouped_summary(df, 'time_slot')
                                with ui.expansion('Strategy-wise Performance', icon='analytics', value=True).classes('w-full'):
                                    if strat_df.empty:
                                        ui.label('No closed trades for strategy summary.').classes('subtle')
                                    else:
                                        ui.table(columns=table_columns(strat_df.columns), rows=dataframe_rows(strat_df, 100), row_key='strategy_name').classes('w-full')
                                with ui.expansion('Time-slot Performance', icon='schedule', value=False).classes('w-full'):
                                    if slot_df.empty:
                                        ui.label('No closed trades for time-slot summary.').classes('subtle')
                                    else:
                                        ui.table(columns=table_columns(slot_df.columns), rows=dataframe_rows(slot_df, 100), row_key='time_slot').classes('w-full')
                                trade_summary_df = paired_trade_rows(df)
                                with ui.expansion('Trade Summary — One Row Per Trade', icon='table_rows', value=True).classes('w-full'):
                                    if trade_summary_df.empty:
                                        ui.label('No paired trades found for selected range.').classes('subtle')
                                    else:
                                        ui.table(columns=table_columns(trade_summary_df.columns), rows=dataframe_rows(trade_summary_df, 1000), row_key='entry_time').classes('w-full')
                                with ui.expansion('Raw Event Log — Audit View', icon='receipt_long', value=False).classes('w-full'):
                                    ui.table(columns=table_columns(df.columns), rows=dataframe_rows(df.sort_values('timestamp', ascending=False), 1000), row_key='timestamp').classes('w-full')

                    def generate_report_file() -> None:
                        try:
                            path = generate_excel_report(str(report_start.value), str(report_end.value))
                            ui.notify(f'Excel report generated: {path}', type='positive')
                            render_report()
                        except Exception as exc:
                            ui.notify(f'Report failed: {exc}', type='negative')

                    with ui.row().classes('gap-3 mt-3'):
                        ui.button('Load Date Range', icon='search', on_click=render_report).props('color=primary unelevated')
                        ui.button('Load Month', icon='calendar_month', on_click=apply_month_filter).props('color=secondary unelevated')
                        ui.button('Generate Excel', icon='table_view', on_click=generate_report_file).props('color=positive unelevated')
                    render_report()

            # ---------------- Backtest ----------------
            with ui.tab_panel(backtest_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    section('Backtest — Underlying Signal Quality', 'This validates NIFTY signal quality, not exact historical option premium P&L.')
                    ui.html(f"{status_pill('NO_SIGNAL')} <span style='margin-left:8px'>For precise option P&L, use historical option candle data with spread/slippage/taxes.</span>")

                    bt_result = ui.column().classes('w-full mt-4')
                    start_input = ui.input('Start date', value=str(now_ist().date() - timedelta(days=30))).props('outlined dense mask=####-##-##')
                    end_input = ui.input('End date', value=str(now_ist().date())).props('outlined dense mask=####-##-##')

                    def render_backtest(df: pd.DataFrame) -> None:
                        bt_result.clear()
                        with bt_result:
                            if df is None or df.empty:
                                ui.html(f"{status_pill('DATA_ERROR')} <span style='margin-left:8px'>No backtest data.</span>")
                                return
                            trades_df, metrics, _ = run_underlying_signal_backtest(df, current_config())
                            with ui.row().classes('w-full grid grid-cols-1 md:grid-cols-5 gap-4'):
                                metric_card('Trades', str(metrics.get('trades', 0)))
                                metric_card('Win Rate', f"{metrics.get('win_rate', 0)}%")
                                metric_card('Net Points', str(metrics.get('net_points', 0)))
                                metric_card('Proxy ₹', f"₹{metrics.get('net_rupees_proxy', 0):,.0f}")
                                metric_card('Max DD pts', str(metrics.get('max_drawdown_points', 0)))

                            if trades_df.empty:
                                ui.label('No trades generated in selected data.').classes('subtle')
                            else:
                                ui.label('Backtest trade table').classes('font-bold text-sky-200')
                                ui.table(columns=table_columns(trades_df.columns), rows=dataframe_rows(trades_df, 500), row_key='entry_time').classes('w-full')

                    def fetch_fyers_backtest() -> None:
                        try:
                            fyers = FyersClient()
                            df = fyers.history_df(
                                current_config().get('index_symbol', 'NSE:NIFTY50-INDEX'),
                                current_config().get('resolution', '5'),
                                str(start_input.value),
                                str(end_input.value),
                            )
                            render_backtest(df)
                        except Exception as exc:
                            bt_result.clear()
                            with bt_result:
                                ui.html(f"{status_pill('ERROR')} <span style='margin-left:8px'>{exc}</span>")

                    def handle_upload(e: events.UploadEventArguments) -> None:
                        try:
                            content = e.content.read() if hasattr(e.content, 'read') else e.content
                            if isinstance(content, bytes):
                                uploaded_bt['df'] = pd.read_csv(BytesIO(content))
                            else:
                                uploaded_bt['df'] = pd.read_csv(StringIO(str(content)))
                            ui.notify(f'Uploaded {e.name}', type='positive')
                        except Exception as exc:
                            ui.notify(f'Upload failed: {exc}', type='negative')

                    def run_uploaded_backtest() -> None:
                        if uploaded_bt['df'] is None:
                            ui.notify('Upload CSV first.', type='warning')
                            return
                        render_backtest(uploaded_bt['df'])

                    with ui.row().classes('gap-3 items-end mt-3'):
                        ui.button('Fetch FYERS History + Backtest', icon='cloud_download', on_click=fetch_fyers_backtest).props('color=primary unelevated')
                        ui.upload(on_upload=handle_upload, label='Upload CSV').props('accept=.csv color=secondary')
                        ui.button('Run Uploaded CSV Backtest', icon='science', on_click=run_uploaded_backtest).props('color=secondary unelevated')

            # ---------------- Rules ----------------
            with ui.tab_panel(rules_tab).classes('p-0'):
                with ui.card().classes('glass-card w-full p-5'):
                    config = current_config()
                    section('Strategy Rules')
                    ui.markdown(
                        f'''
### Entry window
- New entries: **{config['strategy']['start_time']} to {config['strategy']['no_new_entry_after']} IST**
- Forced square-off: **{config['strategy']['squareoff_time']} IST**

### Active strategy stack
1. **Institutional Bear Trap Reversal** → CE after support/swing/OR/PDL sweep and reclaim
2. **Institutional Bull Trap Reversal** → PE after resistance/swing/OR/PDH sweep and rejection
3. **Opening Range Breakout / Breakdown** → OR high/low break with VWAP + RSI + strong body
4. **Previous Day High / Low Breakout** → PDH CE or PDL PE continuation
5. **VWAP Pullback Continuation** → trend pullback near VWAP then continuation
6. **VWAP Swing Momentum** → original VWAP + swing breakout + RSI setup

### Signal scoring
- Minimum multi-strategy score: **{config['strategy'].get('multi_strategy_min_score', 7.0)}/10**
- Trap minimum score: **{config['strategy'].get('trap_min_score', 7.0)}/10**
- Final entry still needs selected option premium breakout confirmation.

### Risk
- Quantity = lots × lot size = **{config['risk']['lots']} × {config['risk']['lot_size']}**
- Initial option SL = **{int(config['risk']['stop_loss_pct'] * 100)}%** premium
- Target-1 = **{config['risk']['target_r_multiple']}R**
- After Target-1: SL moves to cost and trails using previous option candle low
- Daily lock: max trades/day **{config['risk']['max_trades_per_day']}**, max realized loss **₹{config['risk']['max_daily_loss']}**

### Safety
Run PAPER mode first. Use LIVE only after forward testing and after verifying FYERS symbols, lot size, slippage, brokerage, and order behavior.
                        '''
                    )


if __name__ in {'__main__', '__mp_main__'}:
    # Server-side scanner and live-data hub start with the NiceGUI process.
    # LiveDataHub polls FYERS in the background and the UI only reads cached values.
    LIVE_DATA.start(load_config)
    AUTO_SCANNER.start()
    ui.run(title=APP_TITLE, host='0.0.0.0', port=8081, reload=False, show=False)
