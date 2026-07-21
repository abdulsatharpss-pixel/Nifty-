"""
╔══════════════════════════════════════════════════════════════════╗
║          SENTINEL — WIDGET GRID DASHBOARD  v3                    ║
║          Responsive: 4-col desktop, 2-col tablet, 1-col mobile  ║
║          Rose-red accent · JetBrains Mono · Dark theme           ║
║                                                                  ║
║  v3: Design polish — font sizes, hierarchy, progress bars,       ║
║      active nav, P&L glow, zone cards, OI context, empty states  ║
╚══════════════════════════════════════════════════════════════════╝
"""

from nicegui import ui, app
from datetime import datetime
from typing import Dict, List
from ist import now as ist_now

from config import TRADING, APP
from trade_engine import TradeEngine
from trade_store import TradeStore

engine = TradeEngine()
store = TradeStore()

try: engine.authenticate()
except: pass
engine.start_scheduler()

# ━━━ Colors ━━━
BG="#0a0a0a"; W1="#141414"; W2="#1e1e1e"; BD="#2a2a2a"
AC="#e11d48"; WH="#d4d4d4"; DM="#666"; GR="#22c55e"
RD="#ef4444"; BL="#3b82f6"; YL="#eab308"; CY="#06b6d4"
FONT="'JetBrains Mono','Courier New',monospace"
APP_NAME="SENTINEL"

CSS=f"""
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;700;800&display=swap" rel="stylesheet">
<style>
  *:not(.material-icons):not(.q-icon){{font-family:{FONT}!important;}}
  body{{background:{BG}!important;color:{WH}!important;}}
  .q-header{{background:{BG}!important;border-bottom:2px solid {AC}!important;min-height:44px!important;}}
  .q-card{{background:{W1}!important;border:1px solid {BD}!important;border-radius:10px!important;}}
  .q-field__native,.q-field__input{{font-family:{FONT}!important;color:{WH}!important;}}
  .q-btn,.q-table,.q-expansion-item,.q-toggle__label,.q-tab{{font-family:{FONT}!important;}}
  .q-table thead th{{background:{W1}!important;color:{AC}!important;font-size:10px!important;font-weight:900!important;border-bottom:1px solid {AC}!important;}}
  .q-table tbody td{{border-bottom:1px solid {BD}!important;color:{WH}!important;font-size:11px!important;}}
  .material-icons,.q-icon{{font-family:'Material Icons'!important;}}
  .nicegui-log{{font-family:{FONT}!important;}}
  ::-webkit-scrollbar{{width:5px;}}::-webkit-scrollbar-thumb{{background:#444;border-radius:3px;}}

  .wgrid{{display:grid!important;grid-template-columns:repeat(4,1fr)!important;gap:10px!important;padding:10px!important;width:100%!important;}}
  .w2{{grid-column:span 2!important;}} .w3{{grid-column:span 3!important;}} .w4{{grid-column:span 4!important;}}
  @media(max-width:1100px){{.wgrid{{grid-template-columns:repeat(2,1fr)!important;}}.w3,.w4{{grid-column:span 2!important;}}}}
  @media(max-width:600px){{
    .wgrid{{grid-template-columns:1fr!important;gap:8px!important;padding:8px!important;}}
    .w2,.w3,.w4{{grid-column:span 1!important;}}
    .q-header{{padding:4px 8px!important;flex-wrap:wrap;gap:4px!important;}}
  }}
  .q-card{{overflow:hidden!important;word-break:break-word!important;}}
  @media(max-width:700px){{
    .cal-sidebar{{width:100%!important;min-width:100%!important;border-right:none!important;border-bottom:1px solid {BD}!important;max-height:280px!important;}}
    .detail-panel{{min-width:100%!important;}}
  }}
  .wgrid > .q-card {{margin:0!important;}}
  .nicegui-content {{max-width:100%!important;width:100%!important;padding:0!important;}}

  .pos-card {{cursor:pointer;transition:border-color 0.2s,box-shadow 0.2s,transform 0.15s;}}
  .pos-card:hover {{border-color:{AC}!important;box-shadow:0 0 16px rgba(225,29,72,0.25)!important;transform:translateY(-1px);}}

  .q-dialog__inner > .q-card {{background:#1a1a1a!important;border:1px solid {AC}!important;min-width:320px!important;}}
  .q-dialog .q-card {{border-radius:12px!important;}}

  /* Nav link active */
  .nav-active{{color:#fff!important;background:rgba(225,29,72,0.2)!important;border-radius:4px!important;padding:3px 8px!important;}}
  .nav-link{{color:#888!important;padding:3px 8px!important;border-radius:4px!important;transition:color 0.15s;}}
  .nav-link:hover{{color:#fff!important;}}

  /* SL→TGT progress bar */
  .sl-bar{{height:5px;border-radius:3px;background:#222;position:relative;overflow:hidden;margin-top:8px;}}
  .sl-fill{{position:absolute;left:0;top:0;height:100%;border-radius:3px;transition:width 0.3s;}}
</style>"""

LBL=f"font-size:10px;font-weight:900;color:{AC};letter-spacing:1.5px;text-transform:uppercase;"
VAL=f"font-weight:800;font-family:{FONT};"
WS=f"background:{W1};border:1px solid {BD};border-radius:10px;padding:14px;"


def _header(active_page="/"):
    with ui.header().classes("items-center justify-between px-3 py-1"):
        with ui.row().classes("items-center gap-2"):
            ui.label(APP_NAME).style(f"color:{AC};font-size:16px;font-weight:900;letter-spacing:4px;")
            mode_lbl=ui.label("").style("padding:2px 8px;border-radius:4px;font-size:9px;font-weight:900;")
        with ui.row().classes("items-center gap-1"):
            welcome_lbl=ui.label("").style(f"color:{DM};font-size:10px;")
            for t,h in [("DASH","/"),("HISTORY","/history"),("STRATS","/strategies"),("LOGS","/logs"),("SETTINGS","/settings")]:
                cls = "nav-active" if h == active_page else "nav-link"
                ui.link(t,h).classes(cls).style(f"font-size:10px;font-weight:700;text-decoration:none;")
            now_ist = ist_now()
            date_str = now_ist.strftime("%a %d %b")
            clock_lbl=ui.label("--:--").style(f"color:{AC};font-size:12px;font-weight:700;margin-left:8px;")
    return mode_lbl,clock_lbl,welcome_lbl


def _widget(title, badge="", span=""):
    cls = f"{'w2' if span=='2' else 'w3' if span=='3' else 'w4' if span=='4' else ''}"
    span_style = ""
    if span == "2": span_style = "grid-column:span 2;"
    elif span == "3": span_style = "grid-column:span 3;"
    elif span == "4": span_style = "grid-column:span 4;"
    card = ui.card().classes(cls).style(WS + span_style)
    with card:
        with ui.row().classes("w-full justify-between items-center mb-2"):
            ui.label(title).style(LBL)
            if badge:
                ui.label(badge).style(f"font-size:9px;color:{DM};border:1px solid #333;padding:2px 8px;border-radius:4px;")
    return card


def _empty_state(icon, text, hint=""):
    with ui.column().classes("w-full items-center py-4"):
        ui.label(icon).style("font-size:28px;opacity:0.25;")
        ui.label(text).style(f"color:{DM};font-size:11px;margin-top:4px;")
        if hint:
            ui.label(hint).style(f"color:#333;font-size:9px;margin-top:2px;")


def _pcr_label(pcr):
    if pcr > 1.2: return "BULLISH ▲", GR
    if pcr > 1.0: return "MILD BULL", GR
    if pcr > 0.85: return "NEUTRAL", YL
    if pcr > 0.7: return "MILD BEAR", RD
    return "BEARISH ▼", RD


def _iv_label(iv):
    if iv < 15: return "LOW (buy ✓)", GR
    if iv < 22: return "NORMAL", WH
    if iv < 30: return "HIGH", YL
    return "EXTREME", RD


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# DIALOG-OPEN FLAG (module-level)
# When True, tick() skips rebuilding dynamic sections (positions, zones, etc.)
# Uses a timestamp so it auto-resets after 60s even if close event fails.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_dialog_open = {"v": False, "since": 0.0}

def _open_dialog():
    import time
    _dialog_open["v"] = True
    _dialog_open["since"] = time.time()

def _close_dialog():
    _dialog_open["v"] = False

def _is_dialog_open() -> bool:
    """Returns True if dialog is open. Auto-resets after 60s as safety net."""
    if not _dialog_open["v"]:
        return False
    import time
    if time.time() - _dialog_open["since"] > 60:
        # Safety: if dialog flag stuck for > 60s, force reset
        _dialog_open["v"] = False
        return False
    return True


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# POSITION ACTION DIALOG
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _show_position_dialog(pos_data: Dict):
    pid = pos_data["id"]
    symbol = pos_data["symbol"]
    short_sym = symbol[-20:]
    direction = pos_data["direction"]
    entry = pos_data["entry"]
    current = pos_data["current"]
    sl = pos_data["sl"]
    tgt = pos_data["target"]
    pnl = pos_data["pnl"]
    pnl_pct = pos_data["pnl_pct"]
    qty = pos_data["qty"]
    strategy = pos_data["strategy"]
    mins = pos_data["minutes_held"]
    icon = "📈" if direction == "CE" else "📉"
    pc = GR if pnl >= 0 else RD

    with ui.dialog() as dlg, ui.card().style(
        f"background:#1a1a1a;border:1px solid {AC};border-radius:12px;"
        f"padding:0;min-width:340px;max-width:420px;"
    ):
        def _dismiss():
            _close_dialog()
            dlg.close()

        with ui.row().classes("w-full justify-between items-center px-4 py-3").style(
            f"background:#111;border-bottom:1px solid {AC};border-radius:12px 12px 0 0;"
        ):
            ui.label(f"{icon} {short_sym}").style(f"color:#fff;font-size:13px;font-weight:800;")
            ui.label(f"{'+'if pnl>=0 else''}₹{pnl:,.0f}").style(f"color:{pc};font-size:18px;font-weight:900;")

        with ui.column().classes("w-full px-4 py-3 gap-3"):
            with ui.element("div").style("display:grid;grid-template-columns:repeat(3,1fr);gap:10px;"):
                for lbl, val, col in [
                    ("ENTRY", f"₹{entry:.2f}", WH), ("CURRENT", f"₹{current:.2f}", pc),
                    ("P&L%", f"{pnl_pct:+.1f}%", pc), ("SL", f"₹{sl:.2f}", RD),
                    ("TARGET", f"₹{tgt:.2f}", GR), ("QTY", str(qty), WH),
                ]:
                    with ui.column().classes("gap-0"):
                        ui.label(lbl).style(f"font-size:9px;color:{DM};letter-spacing:1px;")
                        ui.label(val).style(f"font-size:13px;font-weight:800;color:{col};")

            ui.label(f"{strategy} · {mins:.0f}min held").style(f"color:{DM};font-size:10px;")
            ui.separator().style(f"background:{BD};")

            with ui.row().classes("w-full items-end gap-2"):
                sl_input = ui.number("NEW SL ₹", value=round(sl, 2), step=1,
                                     format="%.2f").props("dense outlined").classes("flex-1")
                def _save_sl():
                    r = engine.modify_position_sl(pid, sl_input.value)
                    if r["ok"]: ui.notify(r["msg"], color="positive"); _dismiss()
                    else: ui.notify(r["msg"], color="negative")
                ui.button("SET SL", on_click=_save_sl).style(
                    f"background:{YL};color:#000;font-size:10px;font-weight:900;height:36px;")

            with ui.row().classes("w-full items-end gap-2"):
                tgt_input = ui.number("NEW TGT ₹", value=round(tgt, 2), step=1,
                                      format="%.2f").props("dense outlined").classes("flex-1")
                def _save_tgt():
                    r = engine.modify_position_tgt(pid, tgt_input.value)
                    if r["ok"]: ui.notify(r["msg"], color="positive"); _dismiss()
                    else: ui.notify(r["msg"], color="negative")
                ui.button("SET TGT", on_click=_save_tgt).style(
                    f"background:{GR};color:#000;font-size:10px;font-weight:900;height:36px;")

            ui.separator().style(f"background:{BD};")

            exit_row = ui.row().classes("w-full gap-2")
            with exit_row:
                def _ask_exit():
                    exit_row.clear()
                    with exit_row:
                        ui.label("⚠ Exit this position?").style(f"color:{YL};font-size:11px;font-weight:700;flex:1;line-height:36px;")
                        def _do_exit():
                            r = engine.manual_exit_position(pid)
                            if r["ok"]: ui.notify(r["msg"], color="positive"); _dismiss()
                            else: ui.notify(r["msg"], color="negative")
                        ui.button("YES EXIT", on_click=_do_exit).style(
                            f"background:{AC};color:#fff;font-size:10px;font-weight:900;height:36px;")
                        ui.button("CANCEL", on_click=_dismiss).style(
                            f"background:#333;color:{DM};font-size:10px;font-weight:700;height:36px;")
                ui.button("🖐 MANUAL EXIT", on_click=_ask_exit).style(
                    f"background:transparent;border:1px solid {AC};color:{AC};"
                    f"font-size:10px;font-weight:900;width:100%;height:36px;")

        with ui.row().classes("w-full justify-center pb-3"):
            ui.button("CLOSE", on_click=_dismiss).style(f"background:#222;color:{DM};font-size:10px;font-weight:700;")

    # Also handle backdrop click / escape key dismissal
    dlg.on("hide", lambda: _close_dialog())
    _open_dialog()
    dlg.open()


def _show_exit_all_dialog():
    positions = engine.get_open_positions_list()
    if not positions:
        ui.notify("No open positions", color="warning"); return
    with ui.dialog() as dlg, ui.card().style(
        f"background:#1a1a1a;border:2px solid {AC};border-radius:12px;padding:0;min-width:320px;max-width:400px;"
    ):
        def _dismiss():
            _close_dialog()
            dlg.close()

        with ui.column().classes("w-full px-4 py-4 gap-3"):
            ui.label("🚨 EXIT ALL POSITIONS").style(f"color:{AC};font-size:14px;font-weight:900;letter-spacing:2px;text-align:center;")
            ui.separator().style(f"background:{BD};")
            total_pnl = 0
            for p in positions:
                pc = GR if p["pnl"] >= 0 else RD
                icon = "📈" if p["direction"] == "CE" else "📉"
                total_pnl += p["pnl"]
                with ui.row().classes("w-full justify-between items-center").style(f"border-bottom:1px solid #222;padding:6px 0;"):
                    ui.label(f"{icon} {p['symbol'][-18:]}").style(f"color:{WH};font-size:11px;")
                    ui.label(f"{'+'if p['pnl']>=0 else''}₹{p['pnl']:,.0f}").style(f"color:{pc};font-size:12px;font-weight:800;")
            tc = GR if total_pnl >= 0 else RD
            ui.label(f"Total P&L: {'+'if total_pnl>=0 else''}₹{total_pnl:,.0f}").style(
                f"color:{tc};font-size:15px;font-weight:900;text-align:center;margin-top:4px;")
            ui.separator().style(f"background:{BD};")
            ui.label("⚠ This will market-sell ALL positions immediately").style(f"color:{YL};font-size:10px;text-align:center;")
            with ui.row().classes("w-full gap-2 justify-center"):
                def _do_exit_all():
                    r = engine.manual_exit_all()
                    ui.notify(r["msg"], color="positive" if r["ok"] else "negative"); _dismiss()
                ui.button("✅ YES, EXIT ALL", on_click=_do_exit_all).style(f"background:{AC};color:#fff;font-size:11px;font-weight:900;")
                ui.button("CANCEL", on_click=_dismiss).style(f"background:#333;color:{DM};font-size:11px;font-weight:700;")

    dlg.on("hide", lambda: _close_dialog())
    _open_dialog()
    dlg.open()


# ═══════════════════════════════════════════════
#           PAGE 1: DASHBOARD
# ═══════════════════════════════════════════════

@ui.page("/")
def page_dash():
    ui.dark_mode(True); ui.add_head_html(CSS)
    mode_lbl,clock_lbl,welcome_lbl=_header("/")

    with ui.element("div").classes("wgrid").style("display:grid;grid-template-columns:repeat(4,1fr);gap:10px;padding:10px;width:100%;"):
        # Row 1
        with _widget("NIFTY 50"):
            nifty_v=ui.label("--").style(f"{VAL}font-size:26px;color:#fff;")
            nifty_s=ui.label("").style("font-size:11px;")

        with _widget("ATM STRIKES"):
            with ui.row().classes("w-full justify-between mt-1"):
                with ui.column().classes("gap-0"):
                    ce_sym=ui.label("CE: --").style(f"font-size:10px;color:{DM};")
                    ce_ltp=ui.label("₹--").style(f"{VAL}font-size:20px;color:{GR};")
                with ui.column().classes("gap-0 items-end"):
                    pe_sym=ui.label("PE: --").style(f"font-size:10px;color:{DM};")
                    pe_ltp=ui.label("₹--").style(f"{VAL}font-size:20px;color:{RD};")

        with _widget("ENGINE"):
            status_v=ui.label("STOPPED").style(f"{VAL}font-size:16px;color:{RD};")
            regime_s=ui.label("--").style(f"font-size:10px;color:{DM};margin-top:2px;")

        # P&L widget — priority styling
        pnl_card = ui.card().style(
            f"{WS}border-left:3px solid {GR};"
        )
        with pnl_card:
            ui.label("TODAY'S P&L").style(LBL)
            pnl_v=ui.label("₹0").style(f"{VAL}font-size:28px;color:{GR};margin-top:4px;")
            with ui.row().classes("w-full gap-4 mt-1"):
                with ui.column().classes("gap-0"):
                    ui.label("REALIZED").style(f"font-size:9px;color:{DM};")
                    pnl_real=ui.label("₹0").style(f"font-size:13px;font-weight:700;color:{GR};")
                with ui.column().classes("gap-0"):
                    ui.label("OPEN").style(f"font-size:9px;color:{DM};")
                    pnl_unreal=ui.label("₹0").style(f"font-size:13px;font-weight:700;color:{GR};")
                with ui.column().classes("gap-0"):
                    ui.label("W / L").style(f"font-size:9px;color:{DM};")
                    pnl_wl=ui.label("0/0").style(f"font-size:13px;font-weight:700;color:#fff;")

        # Row 2
        with _widget("ZONES", "", "2"):
            zone_box=ui.column().classes("w-full gap-2 mt-1")

        with _widget("OI INTELLIGENCE", "", "2"):
            oi_grid=ui.element("div").style(f"display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:6px;")

        # Row 3
        with _widget("POSITIONS", "tap to manage", "2"):
            pos_box=ui.column().classes("w-full gap-2 mt-1")

        with _widget("LAST SIGNAL"):
            sig_lbl=ui.label("No signal").style(f"color:{DM};font-size:11px;white-space:pre-wrap;margin-top:4px;line-height:1.6;max-height:160px;overflow-y:auto;")

        with _widget("CONTROLS"):
            with ui.column().classes("gap-2 mt-1"):
                ui.button("▶ START ENGINE",on_click=lambda:(engine.start(),ui.notify("Started",color="positive")))\
                    .style(f"background:{GR};color:#000;font-weight:900;font-size:11px;width:100%;padding:8px;")
                ui.button("⏹ STOP",on_click=lambda:(engine.stop(),ui.notify("Stopped")))\
                    .style(f"background:#222;color:#777;font-weight:700;font-size:10px;width:100%;")
                with ui.row().classes("w-full gap-2"):
                    ui.button("🖐 EXIT ALL",on_click=_show_exit_all_dialog)\
                        .style(f"background:transparent;border:1px solid {YL};color:{YL};font-weight:800;font-size:10px;flex:1;")
                    ui.button("🚨 KILL",on_click=lambda:(engine.emergency_exit(),ui.notify("KILLED!",color="negative")))\
                        .style(f"background:{AC};color:#fff;font-weight:900;font-size:10px;flex:1;")

        # Row 4
        with _widget("CLOSED TODAY", "", "2"):
            closed_box=ui.column().classes("w-full gap-0 mt-1").style("max-height:180px;overflow-y:auto;")

        with _widget("STRATEGY P&L", "", "2"):
            strat_box=ui.column().classes("w-full gap-0 mt-1")

    # ═══ TICK ═══
    def tick():
        try:
            # Skip full rebuild if a dialog is open (prevents card destruction mid-click)
            if _is_dialog_open():
                return

            d=engine.get_dashboard_data()
            now_ist = ist_now()
            clock_lbl.text=now_ist.strftime("%a %d · %H:%M:%S")

            name=d.get("fyers_user_name","")
            welcome_lbl.text=f"Hi, {name}" if name else("✅" if d["is_authenticated"] else "")
            il=d.get("is_live_data",False); ip=d["is_paper_mode"]
            if il and ip: mode_lbl.text="LIVE·PAPER"; mode_lbl.style(f"background:{AC};color:#fff;padding:2px 8px;border-radius:4px;font-size:9px;font-weight:900;")
            elif il: mode_lbl.text="LIVE"; mode_lbl.style(f"background:{GR};color:#000;padding:2px 8px;border-radius:4px;font-size:9px;font-weight:900;")
            else: mode_lbl.text="PAPER"; mode_lbl.style(f"background:{YL};color:#000;padding:2px 8px;border-radius:4px;font-size:9px;font-weight:900;")

            # Nifty
            ltp=d["nifty_ltp"]; prev=d.get("nifty_prev_close",0)
            nifty_v.text=f"₹{ltp:,.2f}" if ltp>0 else "--"
            if ltp>0 and prev>0:
                chg=ltp-prev; nifty_s.text=f"{'▲'if chg>=0 else'▼'} {chg:+.0f} ({(chg/prev)*100:+.1f}%)"
                nifty_s.style(f"color:{GR if chg>=0 else RD};font-size:11px;")

            # ATM
            atm=d.get("atm_data",{})
            if atm.get("atm_strike",0)>0:
                ce_sym.text=f"{atm['atm_strike']} CE"; ce_ltp.text=f"₹{atm.get('ce_ltp',0):,.2f}"
                pe_sym.text=f"{atm['atm_strike']} PE"; pe_ltp.text=f"₹{atm.get('pe_ltp',0):,.2f}"

            # Status
            st=d["engine_status"]; sc=GR if d["is_running"] else RD
            status_v.text=st; status_v.style(f"{VAL}font-size:16px;color:{sc};")
            r=d["regime"]; rc={"TRENDING_BULL":GR,"TRENDING_BEAR":RD,"SIDEWAYS":YL,"HIGH_VOL":CY}.get(r,DM)
            regime_s.text=r; regime_s.style(f"color:{rc};font-size:10px;")

            # P&L — with glow
            total=d["daily_pnl"]+d["unrealized_pnl"]; c=GR if total>=0 else RD
            pnl_v.text=f"{'+'if total>=0 else''}₹{total:,.0f}"; pnl_v.style(f"{VAL}font-size:28px;color:{c};")
            pnl_real.text=f"₹{d['daily_pnl']:,.0f}"; pnl_real.style(f"font-size:13px;font-weight:700;color:{GR if d['daily_pnl']>=0 else RD};")
            pnl_unreal.text=f"₹{d['unrealized_pnl']:,.0f}"; pnl_unreal.style(f"font-size:13px;font-weight:700;color:{GR if d['unrealized_pnl']>=0 else RD};")
            pnl_wl.text=f"{d['winning_trades']}/{d['losing_trades']}"
            pnl_card.style(f"{WS}border-left:3px solid {c};")

            sig_lbl.text=d.get("last_signal","No signal")

            # Zones — structured cards (S&D + SMC)
            zone_box.clear()
            with zone_box:
                # ── S&D Zones ──
                sd_list=d.get("sd_zones_list",[])
                for z in sd_list[:4]:
                    zc=GR if z["type"]=="DEMAND" else RD
                    zbg = "rgba(34,197,94,0.05)" if z["type"]=="DEMAND" else "rgba(239,68,68,0.05)"
                    zbd = "rgba(34,197,94,0.15)" if z["type"]=="DEMAND" else "rgba(239,68,68,0.15)"
                    with ui.element("div").style(f"background:{zbg};border:1px solid {zbd};border-radius:8px;padding:8px 12px;"):
                        with ui.row().classes("items-center gap-2"):
                            ui.label("🟢" if z["type"]=="DEMAND" else "🔴").style("font-size:12px;")
                            ui.label(z["pattern"]).style(f"color:{zc};font-size:12px;font-weight:800;")
                            ui.label("S&D").style(f"font-size:9px;color:{DM};border:1px solid #333;padding:1px 6px;border-radius:3px;")
                        ui.label(f"{z['bottom']:,.0f} — {z['top']:,.0f}").style(f"color:#aaa;font-size:11px;margin-top:2px;")
                        with ui.row().classes("gap-3 mt-1"):
                            ui.label(f"Score: {z['score']}").style(f"font-size:9px;color:{zc};")
                            fresh = "FRESH" if z["fresh"] else f"T{z['touches']}"
                            ui.label(fresh).style(f"font-size:9px;color:{CY};")
                            left = "✓ready" if z.get("price_left") else "…forming"
                            ui.label(left).style(f"font-size:9px;color:{DM};")

                # ── SMC Zones (OB + FVG) ──
                smc_list = d.get("smc_zones_list", [])
                for z in smc_list[:4]:
                    zc = GR if z["type"] == "DEMAND" else RD
                    zbg = "rgba(6,182,212,0.05)"
                    zbd = "rgba(6,182,212,0.15)"
                    with ui.element("div").style(f"background:{zbg};border:1px solid {zbd};border-radius:8px;padding:8px 12px;"):
                        with ui.row().classes("items-center gap-2"):
                            ui.label("🏦").style("font-size:12px;")
                            ui.label("SMC").style(f"color:{CY};font-size:12px;font-weight:800;")
                            ui.label(z["direction"]).style(f"color:{zc};font-size:9px;font-weight:700;border:1px solid #333;padding:1px 6px;border-radius:3px;")
                            if z.get("has_ob"):
                                ui.label("+OB").style(f"font-size:9px;font-weight:800;color:{YL};background:rgba(234,179,8,0.15);padding:1px 6px;border-radius:3px;")
                        # FVG range
                        ui.label(f"FVG: {z['fvg_bottom']:,.0f} — {z['fvg_top']:,.0f}").style(f"color:#aaa;font-size:10px;margin-top:2px;")
                        # OB range (if exists)
                        if z.get("has_ob") and z.get("ob_bottom", 0) > 0:
                            ui.label(f"OB:  {z['ob_bottom']:,.0f} — {z['ob_top']:,.0f} ({z['ob_strength']:.1f}x)").style(f"color:{YL};font-size:10px;")
                        # Confluence zone
                        ui.label(f"Zone: {z['conf_bottom']:,.0f} — {z['conf_top']:,.0f}").style(f"color:{CY};font-size:10px;font-weight:700;")
                        with ui.row().classes("gap-3 mt-1"):
                            ui.label(f"Score: {z['score']:.2f}").style(f"font-size:9px;color:{CY};")
                            ui.label(f"{z['age_min']:.0f}m ago").style(f"font-size:9px;color:{DM};")
                            if z.get("sweep", 0) > 0:
                                ui.label(f"Sweep:{z['sweep']:,.0f}").style(f"font-size:9px;color:{AC};")

                if not sd_list and not smc_list:
                    _empty_state("📭", "No active zones", "Zones appear during market hours")

            # OI — with context labels
            oi_grid.clear()
            with oi_grid:
                oc=d.get("oc",{})
                if oc:
                    pcr_val = oc.get('pcr',0)
                    pcr_lbl, pcr_col = _pcr_label(pcr_val)
                    iv_val = oc.get('atm_iv',0)
                    iv_lbl, iv_col = _iv_label(iv_val)

                    nifty_ltp = d.get("nifty_ltp",0)
                    mp = oc.get('max_pain',0)
                    mp_diff = nifty_ltp - mp if nifty_ltp and mp else 0

                    for k,v,c2,ctx in [
                        ("PCR",f"{pcr_val:.2f}",pcr_col,pcr_lbl),
                        ("MAX PAIN",f"{mp:,.0f}",WH,f"{mp_diff:+.0f}pts" if mp_diff else ""),
                        ("IV",f"{iv_val:.1f}%",iv_col,iv_lbl),
                        ("PUT WALL",f"{oc.get('put_wall',0):,}",GR,"Support"),
                        ("CALL WALL",f"{oc.get('call_wall',0):,}",RD,"Resistance"),
                        ("SPOT VS",oc.get('spot_vs_walls','?'),YL,""),
                    ]:
                        with ui.column().classes("gap-0"):
                            ui.label(k).style(f"font-size:9px;color:{DM};")
                            ui.label(v).style(f"font-size:13px;font-weight:800;color:{c2};")
                            if ctx:
                                ui.label(ctx).style(f"font-size:8px;color:{c2};opacity:0.7;")

            # Positions — with progress bar
            pos_box.clear()
            with pos_box:
                if d["open_positions"]:
                    for p in d["open_positions"]:
                        pc2=GR if p["pnl"]>=0 else RD; icon="📈"if p["direction"]=="CE" else"📉"
                        tsl=" 🔒"if p["trailing_active"] else""
                        _p = dict(p)

                        # Extract strike for cleaner display
                        sym = p["symbol"]
                        # try to show "24600 CE" instead of full symbol
                        strike_dir = f"{sym[-8:-2]} {p['direction']}" if len(sym) > 10 else sym[-16:]

                        card = ui.card().classes("w-full pos-card").style(
                            f"background:#0e0e0e;border:1px solid {BD};border-left:3px solid {pc2};"
                            f"border-radius:8px;padding:10px 14px;cursor:pointer;"
                        )
                        card.on("click", lambda _p=_p: _show_position_dialog(_p))
                        with card:
                            with ui.row().classes("w-full justify-between items-start"):
                                with ui.column().classes("gap-0"):
                                    ui.label(f"{icon} {strike_dir}").style(f"color:#fff;font-size:13px;font-weight:800;")
                                    ui.label(f"{p['strategy']} · {p['minutes_held']:.0f}m{tsl}").style(f"color:{DM};font-size:10px;")
                                with ui.column().classes("gap-0 items-end"):
                                    ui.label(f"{'+'if p['pnl']>=0 else''}₹{p['pnl']:,.0f}").style(f"color:{pc2};font-weight:900;font-size:16px;")
                                    ui.label(f"{p['pnl_pct']:+.1f}%").style(f"color:{pc2};font-size:11px;")

                            # SL → Current → TGT progress bar
                            sl_v = p["sl"]; tgt_v = p["target"]; cur_v = p["current"]; ent_v = p["entry"]
                            rng = tgt_v - sl_v if tgt_v > sl_v else 1
                            pct = max(0, min(100, ((cur_v - sl_v) / rng) * 100))
                            bar_color = f"linear-gradient(90deg, {RD}, {GR})" if pct > 30 else RD
                            with ui.element("div").style(f"height:5px;border-radius:3px;background:#222;position:relative;overflow:hidden;margin-top:8px;"):
                                ui.element("div").style(f"position:absolute;left:0;top:0;height:100%;width:{pct:.0f}%;background:{bar_color};border-radius:3px;")
                            with ui.row().classes("w-full justify-between mt-1"):
                                ui.label(f"SL ₹{sl_v:.0f}").style(f"font-size:9px;color:{RD};")
                                ui.label(f"E ₹{ent_v:.0f}").style(f"font-size:9px;color:{DM};")
                                ui.label(f"₹{cur_v:.0f} ▸").style(f"font-size:9px;color:{pc2};font-weight:700;")
                                ui.label(f"TGT ₹{tgt_v:.0f}").style(f"font-size:9px;color:{GR};")

                            ui.label("tap to manage ▸").style(f"color:{AC};font-size:9px;font-weight:700;margin-top:4px;")
                else:
                    _empty_state("📭", "No open positions", "Signals will appear when engine is running")

            # Closed
            closed_box.clear()
            with closed_box:
                if d["closed_positions"]:
                    for p in reversed(d["closed_positions"][-6:]):
                        pc3=GR if p["pnl"]>=0 else RD; e="✅"if p["pnl"]>=0 else"❌"
                        sym = p["symbol"]
                        strike_dir = f"{sym[-8:-2]} {p.get('direction','')}" if len(sym) > 10 else sym[-16:]
                        with ui.row().classes("w-full justify-between py-2").style(f"border-bottom:1px solid {BD};"):
                            ui.label(f"{e} {strike_dir}").style(f"color:#aaa;font-size:10px;")
                            ui.label(f"{'+'if p['pnl']>=0 else''}₹{p['pnl']:,.0f}").style(f"color:{pc3};font-size:11px;font-weight:700;")
                else:
                    _empty_state("📋", "No closed trades today")

            # Strategy P&L
            sp: Dict[str,Dict]={}
            for p in d["closed_positions"]:
                s=p.get("strategy","?")
                if s not in sp: sp[s]={"w":0,"l":0,"pnl":0}
                sp[s]["pnl"]+=p.get("pnl",0); sp[s]["w" if p.get("pnl",0)>=0 else "l"]+=1
            strat_box.clear()
            with strat_box:
                if sp:
                    for sn,sv in sorted(sp.items(),key=lambda x:-x[1]["pnl"]):
                        sc2=GR if sv["pnl"]>=0 else RD
                        with ui.row().classes("w-full justify-between").style(f"line-height:2.2;border-bottom:1px solid {BD};"):
                            ui.label(sn).style(f"font-size:10px;color:{WH};")
                            ui.label(f"{'+'if sv['pnl']>=0 else''}₹{sv['pnl']:,.0f}").style(f"font-size:11px;font-weight:700;color:{sc2};")
                else:
                    _empty_state("📊", "No strategy data yet")

        except Exception: pass

    ui.timer(APP.REFRESH_INTERVAL_SEC,tick)


# ═══════════════════════════════════════════════
#           PAGE 2: HISTORY
# ═══════════════════════════════════════════════

@ui.page("/history")
def page_history():
    ui.dark_mode(True); ui.add_head_html(CSS); _header("/history")

    selected_date = {"val": ist_now().strftime("%Y-%m-%d")}

    with ui.row().classes("w-full").style("min-height:calc(100vh - 50px);flex-wrap:wrap;"):
        with ui.column().classes("gap-0 cal-sidebar").style(f"width:280px;min-width:260px;border-right:1px solid {BD};overflow-y:auto;flex-shrink:0;"):
            with ui.row().classes("w-full justify-between items-center px-3 py-2").style(f"border-bottom:1px solid {BD};"):
                ui.label(ist_now().strftime("%b %Y")).style(f"font-size:14px;font-weight:800;color:#fff;")
                period_toggle=ui.toggle({"week":"W","month":"M","year":"Y"},value="month").style("font-size:10px;")
            month_sum=ui.column().classes("w-full px-3 py-2").style(f"background:{W1};border-bottom:1px solid {BD};")
            day_list=ui.column().classes("w-full gap-0")

        detail_panel=ui.column().classes("flex-1 gap-0 overflow-y-auto detail-panel").style(f"background:#0e0e0e;min-width:300px;")

    @ui.refreshable
    def render_cal():
        trades=store.get_trades(period_toggle.value)
        by_date={}
        for t in trades:
            d=t.get("date","")
            if d not in by_date: by_date[d]={"trades":[],"pnl":0,"w":0,"l":0}
            by_date[d]["trades"].append(t); by_date[d]["pnl"]+=t.get("pnl",0)
            by_date[d]["w" if t.get("pnl",0)>=0 else "l"]+=1

        tp=sum(v["pnl"]for v in by_date.values()); tt=sum(len(v["trades"])for v in by_date.values())
        tw=sum(v["w"]for v in by_date.values()); tl=sum(v["l"]for v in by_date.values())

        month_sum.clear()
        with month_sum:
            pc=GR if tp>=0 else RD
            ui.label("PERIOD P&L").style(f"font-size:9px;color:{DM};letter-spacing:1.5px;")
            ui.label(f"{'+'if tp>=0 else''}₹{tp:,.0f}").style(f"font-size:22px;font-weight:800;color:{pc};")
            ui.label(f"{tt} trades · {tw}W/{tl}L · {(tw/tt*100 if tt else 0):.0f}%").style(f"font-size:10px;color:{DM};")

        day_list.clear()
        with day_list:
            for ds in sorted(by_date.keys(),reverse=True):
                dd=by_date[ds]; pc=GR if dd["pnl"]>=0 else RD
                try:
                    from datetime import datetime as dt
                    do=dt.strptime(ds,"%Y-%m-%d"); dn=do.strftime("%d"); dw=do.strftime("%a")
                except: dn=ds[-2:]; dw=""
                is_sel=ds==selected_date["val"]
                with ui.row().classes("w-full justify-between items-center px-3 py-2").style(
                    f"border-bottom:1px solid #111;border-left:3px solid {AC if is_sel else pc};"
                    f"background:{'#1a1a1a'if is_sel else'transparent'};cursor:pointer;"
                ).on("click",lambda d=ds:_sel(d)):
                    with ui.row().classes("items-center gap-2"):
                        ui.label(dn).style(f"background:{'rgba(34,197,94,0.15)'if dd['pnl']>=0 else'rgba(239,68,68,0.15)'};"
                            f"color:{pc};font-size:14px;font-weight:800;width:28px;height:28px;display:flex;"
                            f"align-items:center;justify-content:center;border-radius:6px;")
                        ui.label(f"{dw} {ds[-5:]}").style(f"color:#fff;font-size:11px;")
                    with ui.column().classes("items-end gap-0"):
                        ui.label(f"{'+'if dd['pnl']>=0 else''}₹{dd['pnl']:,.0f}").style(f"color:{pc};font-size:12px;font-weight:800;")
                        ui.label(f"{len(dd['trades'])}t {dd['w']}W/{dd['l']}L").style(f"color:{DM};font-size:9px;")
            if not by_date:
                _empty_state("📅", "No trades yet")

    @ui.refreshable
    def render_detail():
        ds=selected_date["val"]; s=store.get_stats(ds); trades=s["trades"]
        detail_panel.clear()
        with detail_panel:
            try:
                from datetime import datetime as dt
                fmt=dt.strptime(ds,"%Y-%m-%d").strftime("📅 %A, %d %B %Y")
            except: fmt=f"📅 {ds}"
            pc=GR if s["pnl"]>=0 else RD
            with ui.row().classes("w-full justify-between items-center px-4 py-3").style(f"background:{W1};border-bottom:1px solid {BD};position:sticky;top:0;z-index:5;"):
                ui.label(fmt).style(f"font-size:12px;font-weight:800;color:#fff;")
                ui.label(f"{'+'if s['pnl']>=0 else''}₹{s['pnl']:,.0f}").style(f"font-size:18px;font-weight:800;color:{pc};")

            with ui.row().classes("w-full flex-wrap").style(f"border-bottom:1px solid {BD};"):
                for lbl,val,col in [("TRADES",str(s["total"]),WH),("WINS",str(s["wins"]),GR),("LOSSES",str(s["losses"]),RD),
                    ("WR",f"{s['win_rate']:.0f}%",AC),("BEST",f"₹{s['best']:,.0f}",GR),("WORST",f"₹{s['worst']:,.0f}",RD)]:
                    with ui.column().classes("flex-1 items-center py-2 min-w-[60px]").style(f"border-right:1px solid {BD};"):
                        ui.label(lbl).style(f"font-size:9px;color:{DM};letter-spacing:1px;")
                        ui.label(val).style(f"font-size:14px;font-weight:800;color:{col};")

            with ui.column().classes("w-full px-4 py-3 gap-2"):
                if trades:
                    for t in reversed(trades):
                        tp2=t.get("pnl",0); tc=GR if tp2>=0 else RD
                        icon="📈"if t.get("direction")=="CE" else"📉"; em="✅"if tp2>=0 else"❌"
                        with ui.card().classes("w-full").style(f"background:#0c0c0c;border:1px solid {BD};border-left:3px solid {tc};border-radius:8px;padding:12px 16px;"):
                            with ui.row().classes("w-full justify-between items-start"):
                                with ui.column().classes("gap-1"):
                                    ui.label(f"{icon} {t.get('symbol','')[-20:]}").style(f"color:#fff;font-size:12px;font-weight:700;")
                                    ui.label(f"{t.get('strategy','')} · {t.get('status','')}").style(f"color:{DM};font-size:10px;")
                                    with ui.row().classes("gap-3"):
                                        ui.label(f"E:₹{t.get('entry',0):.2f}").style(f"color:#888;font-size:10px;")
                                        ui.label(f"X:₹{t.get('exit',0):.2f}").style(f"color:{tc};font-size:10px;font-weight:700;")
                                        ui.label(f"Q:{t.get('qty',0)} {t.get('minutes_held',0):.0f}m").style(f"color:{DM};font-size:10px;")
                                with ui.column().classes("items-end"):
                                    ui.label(f"{em} {'+'if tp2>=0 else''}₹{tp2:,.0f}").style(f"color:{tc};font-size:16px;font-weight:800;")
                                    ui.label(t.get("time","")).style(f"color:{DM};font-size:10px;")
                else:
                    _empty_state("📋", "No trades on this date")

    def _sel(d):
        selected_date["val"]=d; render_detail.refresh()

    render_cal(); render_detail()
    period_toggle.on_value_change(lambda:render_cal.refresh())


# ═══════════════════════════════════════════════
#           PAGE 3: STRATEGIES
# ═══════════════════════════════════════════════

@ui.page("/strategies")
def page_strats():
    ui.dark_mode(True); ui.add_head_html(CSS); _header("/strategies")
    strats=[
        ("📈","OI BUILDUP","m","Daily","ATM","55-65%","1:2","Fresh OI confirms real trends."),
        ("🪤","OI FADE","r","Daily","ATM","60-70%","1:1.7","Declining volume = trap."),
        ("🔥","OI WALL BREAK","m","Any","ATM","55-65%","1:2.5","Wall break → hedge cascade."),
        ("🔄","PCR EXTREME","r","Any","ITM1","60-70%","1:1.75","Contrarian at extremes."),
        ("🧲","MAX PAIN","r","Expiry","ATM","60-70%","1:1.5","Gravity toward Max Pain."),
        ("💥","GAMMA","m","Expiry","ATM","50-60%","1:3-5","ATM gamma 3-5x on expiry."),
        ("🧠","IV FILTER","f","Any","ITM1","55-65%","1:2","Only buy cheap options."),
        ("🏦","SMC FVG","m","Any","ATM","60-70%","1:3-8","5m sweep+FVG → 1m CHoCH."),
        ("📦","S&D ZONES","r","Any","ATM","60-70%","1:2-3.5","5m zones → 1m confirm."),
    ]
    with ui.element("div").classes("wgrid").style("display:grid;grid-template-columns:repeat(4,1fr);gap:10px;padding:10px;width:100%;max-width:1200px;margin:0 auto;"):
        for icon,name,tp,when,strike,wr,rr,desc in strats:
            tc={"m":GR,"r":RD,"f":YL}[tp]; tl={"m":"MOMENTUM","r":"REVERSAL","f":"FILTER"}[tp]
            with ui.card().classes("w2").style(WS):
                with ui.row().classes("items-center gap-2"):
                    ui.label(icon).style("font-size:22px;")
                    ui.label(name).style(f"color:#fff;font-size:13px;font-weight:900;")
                    ui.label(tl).style(f"background:{tc};color:{'#000'if tp!='r' else'#fff'};padding:2px 8px;border-radius:4px;font-size:9px;font-weight:900;")
                with ui.row().classes("gap-2 mt-2"):
                    for txt in [f"{when}",f"Strike:{strike}",f"WR:{wr}",f"R:R={rr}"]:
                        ui.label(txt).style(f"font-size:9px;color:{DM};border:1px solid #333;padding:2px 6px;border-radius:4px;")
                ui.label(desc).style(f"color:#999;font-size:11px;margin-top:6px;")


# ═══════════════════════════════════════════════
#           PAGE 4: LOGS
# ═══════════════════════════════════════════════

@ui.page("/logs")
def page_logs():
    ui.dark_mode(True); ui.add_head_html(CSS); _header("/logs")
    with ui.column().classes("w-full p-4"):
        ui.label("SYSTEM LOG").style(LBL)
        log_d=ui.log(max_lines=500).classes("w-full").style(
            f"background:#0e0e0e;color:{DM};border:1px solid {BD};border-radius:10px;padding:10px;font-size:11px;height:calc(100vh - 100px);")
        def lt():
            d=engine.get_dashboard_data()
            for l in d.get("logs",[])[-5:]: log_d.push(l)
        ui.timer(1,lt)


# ═══════════════════════════════════════════════
#           PAGE 5: SETTINGS
# ═══════════════════════════════════════════════

@ui.page("/settings")
def page_settings():
    ui.dark_mode(True); ui.add_head_html(CSS); _header("/settings")

    with ui.element("div").classes("wgrid").style("display:grid;grid-template-columns:repeat(4,1fr);gap:10px;padding:10px;width:100%;max-width:1100px;margin:0 auto;"):

        with _widget("FYERS AUTH", "", "2"):
            auth_lbl=ui.label("").style(f"color:{DM};font-size:11px;margin:4px 0;")
            with ui.row().classes("gap-2 mt-1"):
                ui.button("🔐 TOTP LOGIN",on_click=lambda:_totp()).style(f"background:{AC};color:#fff;font-size:11px;font-weight:900;")
                ui.button("🔓 LOGOUT",on_click=lambda:_logout()).style(f"background:#333;color:{RD};font-size:11px;font-weight:700;border:1px solid {RD};")
            ui.separator().style(f"background:{BD};margin:8px 0;")
            ui.label("MANUAL LOGIN").style(f"font-size:9px;color:{DM};letter-spacing:1px;")
            with ui.row().classes("gap-2 items-end w-full mt-1"):
                auth_inp=ui.input("Auth Code").props("dense outlined").classes("flex-1")
                ui.button("🔗",on_click=lambda:_url()).style(f"background:transparent;border:1px solid {BL};color:{BL};font-size:11px;")
                ui.button("🔑",on_click=lambda:_auth(auth_inp.value)).style(f"background:{BL};color:#fff;font-size:11px;")

        with _widget("TELEGRAM", "", "2"):
            with ui.row().classes("gap-2 flex-wrap items-end mt-1"):
                tg_t=ui.input("Bot Token",value=engine.telegram.token or "").props("dense outlined").classes("flex-1")
                tg_c=ui.input("Chat ID",value=engine.telegram.chat_id or "").props("dense outlined").style("max-width:130px;")
                ui.button("💾 SAVE",on_click=lambda:_tg(tg_t.value,tg_c.value)).style(f"background:{AC};color:#fff;font-size:11px;font-weight:700;")
            tg_st=ui.label("").style(f"color:{DM};font-size:10px;margin-top:4px;")
            ui.label("@BotFather → /newbot | @userinfobot → /start").style(f"color:{DM};font-size:9px;margin-top:2px;")

        with _widget("SL / TARGET", "", "2"):
            ui.toggle({"pct":"% PREMIUM","points":"POINTS"},value=TRADING.SL_TGT_MODE).on_value_change(lambda e:setattr(TRADING,'SL_TGT_MODE',e.value)).classes("mt-1")
            with ui.row().classes("gap-3 mt-2 flex-wrap"):
                for l,a,v in [("SL%","DEFAULT_SL_PCT",TRADING.DEFAULT_SL_PCT),("TGT%","DEFAULT_TARGET_PCT",TRADING.DEFAULT_TARGET_PCT),
                    ("SL Pts","SL_POINTS",TRADING.SL_POINTS),("TGT Pts","TGT_POINTS",TRADING.TGT_POINTS)]:
                    with ui.column().classes("gap-0"):
                        ui.label(l).style(f"color:{DM};font-size:9px;")
                        ui.number("",value=v,step=5,on_change=lambda e,a=a:setattr(TRADING,a,e.value)).props("dense outlined").classes("w-24")

        with _widget("TRAILING SL", "", "2"):
            ui.switch("Enable TSL",value=TRADING.TRAILING_SL_ENABLED,on_change=lambda e:setattr(TRADING,'TRAILING_SL_ENABLED',e.value)).classes("mt-1")
            with ui.row().classes("gap-3 mt-2"):
                for l,a,v in [("Trigger %","TRAILING_SL_TRIGGER_PCT",TRADING.TRAILING_SL_TRIGGER_PCT),("Lock %","TRAILING_SL_LOCK_PCT",TRADING.TRAILING_SL_LOCK_PCT)]:
                    with ui.column().classes("gap-0"):
                        ui.label(l).style(f"color:{DM};font-size:9px;")
                        ui.number("",value=v,step=5,on_change=lambda e,a=a:setattr(TRADING,a,e.value)).props("dense outlined").classes("w-24")

        with _widget("ORDER EXECUTION", "", "2"):
            ui.toggle({"LIMIT":"LIMIT","MARKET":"MARKET"},value=TRADING.ORDER_TYPE).on_value_change(lambda e:setattr(TRADING,'ORDER_TYPE',e.value)).classes("mt-1")
            ui.label("LIMIT = controlled slippage | MARKET = instant fill").style(f"color:{DM};font-size:9px;margin-top:4px;")
            with ui.row().classes("gap-3 mt-2 flex-wrap"):
                for l,a,v in [("Buffer %","LIMIT_BUFFER_PCT",TRADING.LIMIT_BUFFER_PCT),("Wait(s)","LIMIT_WAIT_SEC",TRADING.LIMIT_WAIT_SEC),
                    ("Max Slip%","MAX_SLIPPAGE_PCT",TRADING.MAX_SLIPPAGE_PCT)]:
                    with ui.column().classes("gap-0"):
                        ui.label(l).style(f"color:{DM};font-size:9px;")
                        ui.number("",value=v,step=0.5 if "%" in l else 1,format="%.1f" if "%" in l else "%.0f",
                                  on_change=lambda e,a=a:setattr(TRADING,a,e.value)).props("dense outlined").classes("w-24")
            ui.label("⚡ BUY=LIMIT with buffer · SELL=always MARKET").style(f"color:{YL};font-size:9px;margin-top:6px;")

        with _widget("RISK MANAGEMENT", "", "2"):
            with ui.row().classes("gap-3 mt-1 flex-wrap"):
                for l,a,v,st in [
                    ("Lots/Trade","LOTS_PER_TRADE",TRADING.LOTS_PER_TRADE,1),
                    ("Lot Size","NIFTY_LOT_SIZE",TRADING.NIFTY_LOT_SIZE,1),
                    ("Max Loss ₹/Day","MAX_DAILY_LOSS",TRADING.MAX_DAILY_LOSS,100),
                    ("Max Trades/Day","MAX_DAILY_TRADES",TRADING.MAX_DAILY_TRADES,1),
                    ("Max Losses/Day","MAX_DAILY_LOSSES",TRADING.MAX_DAILY_LOSSES,1),
                    ("Max Open Pos","MAX_OPEN_POSITIONS",TRADING.MAX_OPEN_POSITIONS,1),
                    ("Cooldown(min)","STRATEGY_COOLDOWN_MINUTES",TRADING.STRATEGY_COOLDOWN_MINUTES,5),
                ]:
                    with ui.column().classes("gap-0"):
                        ui.label(l).style(f"color:{DM};font-size:9px;")
                        ui.number("",value=v,step=st,on_change=lambda e,a=a:setattr(TRADING,a,int(e.value) if a in ('LOTS_PER_TRADE','NIFTY_LOT_SIZE','MAX_DAILY_TRADES','MAX_OPEN_POSITIONS','STRATEGY_COOLDOWN_MINUTES','MAX_DAILY_LOSSES') else e.value)).props("dense outlined").classes("w-24")
            qty_now = TRADING.LOTS_PER_TRADE * TRADING.NIFTY_LOT_SIZE
            ui.label(f"Qty per trade: {TRADING.LOTS_PER_TRADE} × {TRADING.NIFTY_LOT_SIZE} = {qty_now}").style(f"color:{DM};font-size:10px;margin-top:6px;")

        with _widget("TRADING MODE", "", "2"):
            mode_status = ui.label("").style(f"font-size:11px;margin-top:4px;")
            mode_btn_row = ui.row().classes("w-full gap-2 mt-2")

            def _render_mode():
                mode_btn_row.clear()
                if APP.PAPER_TRADING:
                    mode_status.text = "✅ PAPER MODE — simulated orders only"
                    mode_status.style(f"color:{GR};font-size:11px;font-weight:700;")
                    with mode_btn_row:
                        def _ask_go_live():
                            mode_btn_row.clear()
                            with mode_btn_row:
                                ui.label("⚠ REAL MONEY orders will be placed on NSE!").style(f"color:{AC};font-size:11px;font-weight:900;")
                            with mode_btn_row:
                                def _do_go_live():
                                    APP.PAPER_TRADING = False
                                    _render_mode()
                                    ui.notify("🔴 LIVE MODE ACTIVATED — Real money!", color="negative", position="top", timeout=5000)
                                ui.button("⚡ YES, GO LIVE", on_click=_do_go_live).style(f"background:{AC};color:#fff;font-size:11px;font-weight:900;")
                                ui.button("CANCEL", on_click=lambda: _render_mode()).style(f"background:#333;color:{DM};font-size:11px;font-weight:700;")
                        ui.button("🔴 SWITCH TO LIVE", on_click=_ask_go_live).style(
                            f"background:transparent;border:1px solid {AC};color:{AC};font-size:11px;font-weight:900;")
                else:
                    mode_status.text = "🔴 LIVE MODE — Real orders on NSE"
                    mode_status.style(f"color:{AC};font-size:11px;font-weight:900;")
                    with mode_btn_row:
                        def _go_paper():
                            APP.PAPER_TRADING = True
                            _render_mode()
                            ui.notify("✅ Paper mode — safe", color="positive")
                        ui.button("✅ SWITCH TO PAPER", on_click=_go_paper).style(f"background:{GR};color:#000;font-size:11px;font-weight:900;")

            _render_mode()
            ui.label("Data is always LIVE when FYERS is authenticated.").style(f"color:{DM};font-size:9px;margin-top:6px;")
            ui.separator().style(f"background:{BD};margin:8px 0;")
            ui.label("ENGINE STATUS").style(f"font-size:9px;color:{DM};letter-spacing:1px;")
            engine_lbl=ui.label("--").style(f"color:{WH};font-size:11px;margin-top:2px;")

    # Handlers — all logic identical, only font sizes bumped
    def _totp():
        ok=engine.authenticate()
        if ok:
            n=engine.fyers_user_name or "OK"
            auth_lbl.text=f"✅ {n}"; auth_lbl.style(f"color:{GR};font-size:11px;")
            ui.notify(f"✅ Welcome, {n}!",color="positive")
        else:
            auth_lbl.text="❌ Failed — check .env"; auth_lbl.style(f"color:{RD};")
            ui.notify("❌ Auth failed",color="negative")

    def _logout():
        engine.client.is_authenticated=False
        engine.client._use_live_data=False
        engine.client.access_token=None
        engine.fyers_user_name=""
        import os
        token_file=os.path.join(APP.DATA_DIR,"fyers_token.json")
        if os.path.exists(token_file): os.remove(token_file)
        auth_lbl.text="🔓 Logged out"; auth_lbl.style(f"color:{YL};font-size:11px;")
        ui.notify("🔓 Logged out — token deleted",color="warning")

    def _url():
        url=engine.get_auth_url()
        ui.notify("Open URL in browser" if "PAPER" not in url else "Paper mode")
    def _auth(c):
        if not c: return
        if engine.authenticate(c):
            auth_lbl.text=f"✅ {engine.fyers_user_name or 'OK'}"; auth_lbl.style(f"color:{GR};")
            ui.notify("✅",color="positive")
        else: ui.notify("❌",color="negative")

    def _tg(t,c):
        t=t.strip();c=c.strip()
        if not t or not c: ui.notify("Both required",color="warning"); return
        engine.telegram.token=t;engine.telegram.chat_id=c;engine.telegram.enabled=True
        import os;from pathlib import Path
        ep=Path(__file__).parent/".env";lines=[]
        if ep.exists():
            with open(ep)as f:lines=f.readlines()
        nl=[];ft=fc=False
        for l in lines:
            s=l.strip()
            if s.startswith("TELEGRAM_BOT_TOKEN"):nl.append(f"TELEGRAM_BOT_TOKEN={t}\n");ft=True
            elif s.startswith("TELEGRAM_CHAT_ID"):nl.append(f"TELEGRAM_CHAT_ID={c}\n");fc=True
            else:nl.append(l)
        if not ft:nl.append(f"\nTELEGRAM_BOT_TOKEN={t}\n")
        if not fc:nl.append(f"TELEGRAM_CHAT_ID={c}\n")
        with open(ep,"w")as f:f.writelines(nl)
        os.environ["TELEGRAM_BOT_TOKEN"]=t;os.environ["TELEGRAM_CHAT_ID"]=c
        try:
            engine.telegram._send(f"✅ <b>{APP_NAME} Connected!</b>\n⏰ {ist_now().strftime(chr(37)+'H:'+chr(37)+'M IST')}")
            tg_st.text="✅ Connected!";tg_st.style(f"color:{GR};");ui.notify("✅ Test sent!",color="positive")
        except Exception as e:
            tg_st.text=f"❌ {e}";tg_st.style(f"color:{RD};")

    def _tick_settings():
        d=engine.get_dashboard_data()
        if d["is_authenticated"]:
            n=d.get("fyers_user_name","")
            auth_lbl.text=f"✅ {n}" if n else "✅ Authenticated"
            auth_lbl.style(f"color:{GR};font-size:11px;")
        else:
            auth_lbl.text="❌ Not authenticated"
            auth_lbl.style(f"color:{RD};font-size:11px;")
        engine_lbl.text=f"{'🟢 Running' if d['is_running'] else '🔴 Stopped'} | {'LIVE DATA' if d.get('is_live_data') else 'PAPER DATA'} | {'PAPER ORDERS' if d['is_paper_mode'] else 'LIVE ORDERS'}"
    ui.timer(3,_tick_settings)



def run_dashboard():
    ui.run(host=APP.HOST,port=APP.PORT,title=APP_NAME,dark=True,reload=False,show=False)

if __name__ in {"__main__","__mp_main__"}:
    run_dashboard()
