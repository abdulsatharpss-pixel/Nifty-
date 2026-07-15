from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Dict

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

try:
    from streamlit_autorefresh import st_autorefresh
except Exception:  # optional dependency
    st_autorefresh = None

from src.backtest import run_underlying_signal_backtest
from src.config import CONFIG_PATH, TOKEN_PATH, load_config, load_env, now_ist, save_config
from src.engine import AlgoEngine
from src.fyers_client import FyersAuthError, FyersClient, FyersDependencyError
from src.indicators import add_indicators, normalize_candles, remove_incomplete_last_candle
from src.option_selector import option_chain_dataframe, option_chain_summary
from src.storage import get_open_position, load_trades, realized_pnl_today, trades_today_count
from src.strategy import NiftyMomentumStrategy


st.set_page_config(
    page_title="NIFTY FYERS Algo",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
<style>
    .main {background: #0b1020; color: #e8eefc;}
    .block-container {padding-top: 1.4rem;}
    div[data-testid="stMetric"] {
        background: linear-gradient(135deg, #111a33 0%, #172449 100%);
        border: 1px solid #263a73;
        padding: 14px;
        border-radius: 16px;
        box-shadow: 0 8px 24px rgba(0,0,0,.22);
    }
    .algo-card {
        background: linear-gradient(135deg, #101936, #111827);
        border: 1px solid #2a3d77;
        border-radius: 18px;
        padding: 18px;
        margin-bottom: 12px;
    }
    .success-pill {color:#0b1020;background:#43d17a;padding:3px 9px;border-radius:999px;font-weight:700;}
    .warn-pill {color:#0b1020;background:#ffd166;padding:3px 9px;border-radius:999px;font-weight:700;}
    .danger-pill {color:#fff;background:#ef476f;padding:3px 9px;border-radius:999px;font-weight:700;}
</style>
""",
    unsafe_allow_html=True,
)


@st.cache_data(ttl=10)
def cached_history(_stamp: str, symbol: str, resolution: str, start: str, end: str) -> pd.DataFrame:
    fyers = FyersClient()
    return fyers.history_df(symbol=symbol, resolution=resolution, range_from=start, range_to=end)


def make_candle_chart(df: pd.DataFrame, title: str = "NIFTY") -> go.Figure:
    plot_df = df.tail(120).copy()
    fig = go.Figure()
    fig.add_trace(
        go.Candlestick(
            x=plot_df["datetime"],
            open=plot_df["open"],
            high=plot_df["high"],
            low=plot_df["low"],
            close=plot_df["close"],
            name="Candles",
        )
    )
    if "vwap" in plot_df.columns:
        fig.add_trace(go.Scatter(x=plot_df["datetime"], y=plot_df["vwap"], name="VWAP", line=dict(color="#ffd166", width=2)))
    fig.update_layout(
        title=title,
        template="plotly_dark",
        height=480,
        margin=dict(l=10, r=10, t=45, b=10),
        xaxis_rangeslider_visible=False,
        paper_bgcolor="#0b1020",
        plot_bgcolor="#0b1020",
    )
    return fig


def show_cycle_result(result) -> None:
    if result.status in {"ENTERED", "EXITED", "HOLD"}:
        st.success(f"{result.status}: {result.message}")
    elif result.status in {"NO_SIGNAL", "SKIPPED", "MARKET_CLOSED", "NO_POSITION"}:
        st.info(f"{result.status}: {result.message}")
    elif result.status in {"BLOCKED", "AUTH_ERROR", "DATA_ERROR"}:
        st.warning(f"{result.status}: {result.message}")
    else:
        st.error(f"{result.status}: {result.message}")

    if result.signal:
        with st.expander("Signal details", expanded=False):
            st.json(result.signal.to_dict())
    if result.position:
        with st.expander("Position", expanded=True):
            st.json(result.position.to_dict())
    if result.diagnostics:
        with st.expander("Diagnostics", expanded=False):
            st.json(result.diagnostics)
    if result.order:
        with st.expander("Order", expanded=False):
            st.json(result.order.raw or {"ok": result.order.ok, "id": result.order.order_id, "message": result.order.message})


def main() -> None:
    cfg = load_config()
    env = load_env()

    st.title("📈 NIFTY Option Buyer — FYERS Algo GUI")
    st.caption("VWAP + swing breakout + RSI momentum + option-premium confirmation. Paper mode first; live mode only with explicit confirmation.")

    # ---------------- Sidebar controls ----------------
    st.sidebar.header("Control Panel")
    mode = st.sidebar.radio("Mode", ["PAPER", "LIVE"], index=0 if cfg.get("mode", "PAPER") == "PAPER" else 1, horizontal=True)
    cfg["mode"] = mode

    st.sidebar.subheader("Risk")
    cfg["risk"]["lots"] = st.sidebar.number_input("Lots", min_value=1, max_value=50, value=int(cfg["risk"].get("lots", 1)), step=1)
    cfg["risk"]["lot_size"] = st.sidebar.number_input("Lot size", min_value=1, max_value=1000, value=int(cfg["risk"].get("lot_size", 75)), step=1)
    cfg["risk"]["max_daily_loss"] = st.sidebar.number_input("Max daily loss ₹", min_value=0, value=int(cfg["risk"].get("max_daily_loss", 3000)), step=500)
    cfg["risk"]["max_trades_per_day"] = st.sidebar.number_input("Max trades/day", min_value=1, max_value=20, value=int(cfg["risk"].get("max_trades_per_day", 3)), step=1)
    cfg["risk"]["stop_loss_pct"] = st.sidebar.slider("Premium SL %", 5, 50, int(float(cfg["risk"].get("stop_loss_pct", 0.20)) * 100), 1) / 100

    st.sidebar.subheader("Option")
    cfg["option_selection"]["moneyness"] = st.sidebar.selectbox("Moneyness", ["ATM", "ITM", "OTM"], index=["ATM", "ITM", "OTM"].index(str(cfg["option_selection"].get("moneyness", "ATM"))))
    cfg["option_selection"]["strike_count"] = st.sidebar.slider("Option chain strike count", 2, 30, int(cfg["option_selection"].get("strike_count", 10)))

    live_confirm = ""
    if mode == "LIVE":
        st.sidebar.error("LIVE mode places real FYERS orders. Use only after forward testing.")
        live_confirm = st.sidebar.text_input("Type LIVE to unlock real orders", type="password")

    if st.sidebar.button("💾 Save config.yaml"):
        save_config(cfg)
        st.sidebar.success(f"Saved {CONFIG_PATH}")

    auto_refresh = st.sidebar.checkbox("Auto refresh dashboard", value=False)
    if auto_refresh:
        if st_autorefresh:
            st_autorefresh(interval=30_000, key="dashboard_refresh")
        else:
            st.sidebar.warning("Install streamlit-autorefresh for auto refresh.")

    # ---------------- Top metrics ----------------
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Mode", mode)
    c2.metric("Trades today", trades_today_count())
    c3.metric("Realized P&L today", f"₹{realized_pnl_today():,.0f}")
    c4.metric("IST time", now_ist().strftime("%H:%M:%S"))

    tabs = st.tabs(["🔐 Auth", "📊 Dashboard", "🕹 Trade Control", "🧪 Backtest", "📜 Strategy Rules"])

    # ---------------- Auth tab ----------------
    with tabs[0]:
        st.subheader("FYERS Authentication")
        missing = [k for k, v in env.items() if not v]
        if missing:
            st.warning(f"Missing in .env: {', '.join(missing)}. Copy .env.example to .env first.")
        else:
            st.success("FYERS credentials found in .env")

        if TOKEN_PATH.exists():
            st.success(f"Token file exists: {TOKEN_PATH}")
        else:
            st.info("No token yet. Generate auth URL and paste auth_code.")

        fyers = FyersClient()
        col_a, col_b = st.columns([1, 2])
        with col_a:
            if st.button("Generate FYERS Login URL"):
                try:
                    st.session_state["auth_url"] = fyers.generate_auth_url()
                except Exception as exc:
                    st.error(str(exc))
        with col_b:
            if st.session_state.get("auth_url"):
                st.code(st.session_state["auth_url"])
                st.link_button("Open FYERS Login", st.session_state["auth_url"])

        auth_code = st.text_input("Paste auth_code from redirected URL", type="password")
        if st.button("Exchange auth_code and Save Token"):
            try:
                token = fyers.generate_token(auth_code)
                st.success("Token saved. You can now use Dashboard / Trade Control.")
                st.json({k: v for k, v in token.items() if k != "access_token"})
            except Exception as exc:
                st.error(str(exc))

    # ---------------- Dashboard tab ----------------
    with tabs[1]:
        st.subheader("Live Market Dashboard")
        fyers = FyersClient()
        if not fyers.is_authenticated():
            st.warning("Authenticate first in the Auth tab.")
        else:
            try:
                quote = fyers.quote_ltp(cfg.get("index_symbol", "NSE:NIFTY50-INDEX"))
                m1, m2, m3 = st.columns(3)
                m1.metric("NIFTY LTP", f"{quote:,.2f}" if quote else "N/A")
                m2.metric("Signal model", "VWAP + Swing + RSI")
                m3.metric("Entry window", f"{cfg['strategy']['start_time']}–{cfg['strategy']['no_new_entry_after']}")

                end = now_ist().date()
                start = end - timedelta(days=5)
                hist = fyers.history_df(cfg.get("index_symbol", "NSE:NIFTY50-INDEX"), cfg.get("resolution", "5"), start, end)
                if cfg.get("use_last_completed_candle", True):
                    hist = remove_incomplete_last_candle(hist, cfg.get("resolution", "5"))
                ind = add_indicators(hist, cfg["strategy"]["rsi_period"], cfg["strategy"]["swing_lookback"])
                st.plotly_chart(make_candle_chart(ind, "NIFTY 5-min + VWAP"), use_container_width=True)

                strategy = NiftyMomentumStrategy(cfg)
                signal = strategy.evaluate(ind, require_option_confirmation=False)
                if signal.direction == "CE":
                    st.success("Preliminary signal: CE")
                elif signal.direction == "PE":
                    st.error("Preliminary signal: PE")
                else:
                    st.info("Preliminary signal: NONE")
                with st.expander("Why?", expanded=False):
                    st.write("\n".join([f"- {x}" for x in signal.reason]))

                with st.expander("Option chain snapshot", expanded=False):
                    chain = fyers.option_chain(cfg.get("index_symbol", "NSE:NIFTY50-INDEX"), cfg["option_selection"]["strike_count"], "")
                    st.json(option_chain_summary(chain))
                    oc_df = option_chain_dataframe(chain)
                    if not oc_df.empty:
                        st.dataframe(oc_df.sort_values(["strike", "option_type"]).head(60), use_container_width=True)
            except Exception as exc:
                st.error(f"Dashboard error: {exc}")

    # ---------------- Trade Control tab ----------------
    with tabs[2]:
        st.subheader("Trade Control")
        st.markdown(
            "<div class='algo-card'>Run one cycle: if no position, scan for entry; if position exists, manage SL/trailing/exit. PAPER mode is safe simulation; LIVE mode sends FYERS orders.</div>",
            unsafe_allow_html=True,
        )
        engine = AlgoEngine(cfg, mode=mode)
        col1, col2, col3 = st.columns(3)
        with col1:
            if st.button("▶ Run Algo Cycle", type="primary"):
                result = engine.run_cycle(live_confirmation=live_confirm)
                show_cycle_result(result)
        with col2:
            if st.button("🛡 Manage Open Position"):
                result = engine.manage_open_position()
                show_cycle_result(result)
        with col3:
            if st.button("⛔ Manual Square-off"):
                result = engine.manual_squareoff()
                show_cycle_result(result)

        pos = get_open_position()
        st.subheader("Open Position")
        if pos:
            st.json(pos.to_dict())
        else:
            st.info("No open position in local state.")

        st.subheader("Trade Log")
        trades = load_trades()
        if trades.empty:
            st.info("No trades logged yet.")
        else:
            st.dataframe(trades.sort_values("timestamp", ascending=False), use_container_width=True)

    # ---------------- Backtest tab ----------------
    with tabs[3]:
        st.subheader("Backtest — Underlying Signal Quality")
        st.warning("This is a NIFTY underlying signal backtest, not exact historical options P&L. Use real historical option premium data for precise option P&L.")

        source = st.radio("Data source", ["FYERS history", "Upload CSV"], horizontal=True)
        bt_df = pd.DataFrame()
        if source == "FYERS history":
            start_date = st.date_input("Start date", value=now_ist().date() - timedelta(days=30))
            end_date = st.date_input("End date", value=now_ist().date())
            if st.button("Fetch and Run Backtest"):
                try:
                    fyers = FyersClient()
                    bt_df = fyers.history_df(cfg.get("index_symbol", "NSE:NIFTY50-INDEX"), cfg.get("resolution", "5"), start_date, end_date)
                except Exception as exc:
                    st.error(f"FYERS fetch failed: {exc}")
        else:
            uploaded = st.file_uploader("Upload CSV with datetime, open, high, low, close, volume", type=["csv"])
            if uploaded:
                bt_df = pd.read_csv(uploaded)

        if not bt_df.empty:
            try:
                trades_df, metrics, enriched = run_underlying_signal_backtest(bt_df, cfg)
                m1, m2, m3, m4, m5 = st.columns(5)
                m1.metric("Trades", metrics.get("trades", 0))
                m2.metric("Win rate", f"{metrics.get('win_rate', 0)}%")
                m3.metric("Net points", metrics.get("net_points", 0))
                m4.metric("Proxy ₹", f"₹{metrics.get('net_rupees_proxy', 0):,.0f}")
                m5.metric("Max DD pts", metrics.get("max_drawdown_points", 0))

                if not trades_df.empty:
                    fig = go.Figure()
                    fig.add_trace(go.Scatter(x=trades_df["exit_time"], y=trades_df["equity_points"], mode="lines+markers", name="Equity points"))
                    fig.update_layout(template="plotly_dark", height=360, paper_bgcolor="#0b1020", plot_bgcolor="#0b1020")
                    st.plotly_chart(fig, use_container_width=True)
                    st.dataframe(trades_df, use_container_width=True)
                else:
                    st.info("No trades generated in selected data.")
            except Exception as exc:
                st.error(f"Backtest error: {exc}")

    # ---------------- Strategy Rules tab ----------------
    with tabs[4]:
        st.subheader("Strategy Rules")
        st.markdown(
            f"""
### Entry window
- New entries: **{cfg['strategy']['start_time']} to {cfg['strategy']['no_new_entry_after']} IST**
- Forced square-off: **{cfg['strategy']['squareoff_time']} IST**

### CE entry
1. NIFTY close > VWAP  
2. NIFTY close breaks previous swing high  
3. RSI({cfg['strategy']['rsi_period']}) ≥ {cfg['strategy']['rsi_buy_ce']}  
4. Selected option premium closes above previous option candle high  
5. Spot is outside opening 15-minute range  
6. Not chopping near VWAP

### PE entry
1. NIFTY close < VWAP  
2. NIFTY close breaks previous swing low  
3. RSI({cfg['strategy']['rsi_period']}) ≤ {cfg['strategy']['rsi_buy_pe']}  
4. Selected option premium closes above previous option candle high  
5. Spot is outside opening 15-minute range

### Risk
- Quantity = lots × lot size = **{cfg['risk']['lots']} × {cfg['risk']['lot_size']}**
- Initial option SL = **{int(cfg['risk']['stop_loss_pct'] * 100)}%** premium
- Target-1 = **{cfg['risk']['target_r_multiple']}R**
- After Target-1: SL moves to cost and trails by previous option candle low
- Daily lock: max trades/day **{cfg['risk']['max_trades_per_day']}**, max realized loss **₹{cfg['risk']['max_daily_loss']}**

### Important
Start in PAPER mode. Do not run LIVE until you have verified FYERS symbols, lot size, slippage, brokerage, margin, and order behavior.
"""
        )


if __name__ == "__main__":
    main()
