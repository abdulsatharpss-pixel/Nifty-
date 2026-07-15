# NIFTY FYERS Algo GUI — NiceGUI Version

A Python + **NiceGUI** dashboard for a **NIFTY intraday option-buying algo** using FYERS API v3.

The old Streamlit dashboard has been preserved as `app_streamlit.py`, but the main dashboard is now:

```text
app.py   # NiceGUI dashboard
```

Default mode is **PAPER**. LIVE mode is locked behind explicit `LIVE` confirmation.

---

## Latest UI design update

The dashboard theme has been upgraded to a professional **Institutional Command Center** design:

- Midnight graphite background with subtle grid overlay
- Cyan/gold institutional accent colors
- Glassmorphism control cards
- Premium rolling ticker tape
- Professional metric cards with status highlights
- Redesigned header and control deck
- Graph removed from the dashboard as requested

## Latest professional risk/safety upgrades

Added except VIX filter:

```text
1. Strategy-wise trade logging
   - strategy_name
   - signal_score
   - exit_reason
   - time_slot

2. ORB controls
   - only one successful ORB trade per day
   - ORB allowed only 09:30 to 10:45 by default

3. Emergency kill switch
   - dashboard activate/deactivate buttons
   - optional .env KILL_SWITCH=true
   - blocks new entries and squares off open positions

4. FYERS token health alert
   - scanner checks token health before trade cycles
   - Telegram alert if login/token is invalid

5. Spread/liquidity guard
   - if bid/ask is available, reject wide option spreads
   - configurable max_spread_points and max_spread_pct

6. Broker reconciliation
   - in LIVE mode, blocks new entries if FYERS already has open NIFTY positions but local state is empty

7. Strategy cooldown
   - prevents repeated same-strategy firing within configured cooldown window

8. Dashboard strategy switches
   - enable/disable Trap, ORB, PDH/PDL, VWAP Pullback, VWAP Momentum from dashboard

9. Report analytics
   - strategy-wise performance
   - time-slot performance
   - Excel sheets for Summary, Trades, By Strategy, By Time Slot
```

VIX filter was intentionally not added as requested.

## 5-min setup + 1-min execution trigger

The system now uses a two-step execution model:

```text
5-minute candles = institutional setup / strategy signal
1-minute candles = precision entry trigger
```

Before any order is placed, the selected option must pass the 1-minute trigger:

```text
1. The original 5-min signal must still be valid.
2. The selected option must close above recent 1-min option highs.
3. Live option LTP must still be above the 1-min breakout level.
4. Live option LTP must not be more than max_chase_points above the breakout.
5. NIFTY 1-min close must still hold the setup direction and VWAP side.
```

Config:

```yaml
execution_trigger:
  enabled: true
  timeframe: "1"
  signal_valid_minutes: 3
  option_breakout_lookback: 3
  max_chase_points: 5.0
  require_underlying_hold: true
  underlying_hold_buffer_points: 3.0
  require_option_close_breakout: true
  block_if_ltp_below_breakout: true
```

This is designed to avoid stale option premium confirmations and late/chased entries.

## What changed

You no longer need to run:

```bash
streamlit run app.py
```

Now run:

```bash
python app.py
```

Then open:

```text
http://127.0.0.1:8080
```

Also, the project no longer installs the official `fyers-apiv3` SDK by default. That SDK pins `requests==2.31.0`, while NiceGUI requires `requests>=2.32.x`, causing pip dependency conflicts. The project now uses direct FYERS REST API calls in `src/fyers_client.py`, so `pip install -r requirements.txt` should resolve cleanly.

---

## Project structure

```text
nifty_fyers_algo/
├── app.py                  # NiceGUI dashboard
├── app_streamlit.py        # Old Streamlit version, kept as backup
├── auth.py                 # FYERS auth helper
├── run_engine.py           # CLI algo runner
├── config.yaml             # Strategy/risk configuration
├── requirements.txt
├── start_gui_windows.bat   # Windows one-click launcher
├── .env.example
├── data/
│   ├── token.json          # created after auth; do not share
│   ├── state.json          # open position state
│   └── trades.csv          # trade log
└── src/
    ├── backtest.py
    ├── broker.py
    ├── config.py
    ├── engine.py
    ├── fyers_client.py
    ├── indicators.py
    ├── models.py
    ├── option_selector.py
    ├── storage.py
    └── strategy.py
```

---

## Setup on Windows PowerShell

Go to the project folder:

```powershell
cd path\to\nifty_fyers_algo
```

Create and activate virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If activation is blocked, run once:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

Then install requirements:

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Start NiceGUI:

```powershell
python app.py
```

Open browser:

```text
http://127.0.0.1:8080
```

---

## Quick Windows launcher

You can also double-click:

```text
start_gui_windows.bat
```

It will install requirements and run:

```powershell
python app.py
```

---

## FYERS and Telegram credentials

Copy `.env.example` or `ENV_TEMPLATE.txt` to `.env`:

```powershell
copy ENV_TEMPLATE.txt .env
```

Edit `.env`:

```env
FYERS_CLIENT_ID=YOUR_APP_ID-100
FYERS_SECRET_KEY=YOUR_SECRET_KEY
FYERS_REDIRECT_URI=https://127.0.0.1:5000/callback

TELEGRAM_ENABLED=false
TELEGRAM_BOT_TOKEN=YOUR_TELEGRAM_BOT_TOKEN
TELEGRAM_CHAT_ID=YOUR_TELEGRAM_CHAT_ID
TELEGRAM_PARSE_MODE=HTML
TELEGRAM_NOTIFY_NO_SIGNAL=false
```

The FYERS redirect URI must match your FYERS app settings. Telegram is optional; set `TELEGRAM_ENABLED=true` after adding a valid bot token and chat id.

---

## FYERS authentication

You can authenticate inside the NiceGUI dashboard under the **Auth** tab.

Alternative terminal method:

```powershell
python auth.py
```

Open the printed FYERS login URL, approve the app, copy the `auth_code` from the redirected URL, then run:

```powershell
python auth.py --code YOUR_AUTH_CODE
```

This creates:

```text
data/token.json
```

Do not share this file.

---

## Dashboard tabs

### Auth

- Shows missing `.env` values
- Generates FYERS login URL
- Saves FYERS access token

### Dashboard

- Auto-refreshing NIFTY LTP
- Rolling market tape: **NIFTY, India VIX, Bank Nifty, Sensex**
- Graph removed by request
- Institutional level board: VWAP, RSI, swing high/low, last candle time
- Preliminary CE / PE / NONE signal
- Strategy name and signal score
- Signal explanation
- Option-chain snapshot

### Trade Control

- Automatic scanner runs while the dashboard is open
- New entries only from **09:30 to 14:30 IST**
- Existing positions are managed automatically until square-off
- Run one manual algo cycle
- Manage open position
- Manual square-off
- Auto-updating realized/open P&L
- View local open position state
- View trade log

### Straddle

- Long ATM CE + PE straddle module
- Designed for volatility expansion after compression
- Default target profit: ₹1,300
- Default max loss: ₹1,000
- Target is not guaranteed; it is only an exit rule

### Reports

- Date-range trade history
- Month filter in YYYY-MM format
- Entries, wins, losses, win rate, net P&L, profit factor
- Excel report generation using today's or selected historical data
- Automatic day-end Excel report after configured report time

### Backtest

- Fetch FYERS NIFTY history
- Upload CSV
- Run underlying signal-quality backtest
- Trade table and metrics

### Strategy Rules

- Full CE / PE entry logic
- Risk management rules
- Time filters

---

## Strategy

**Signal source:** NIFTY index 5-minute candles  
**Trade instrument:** NIFTY weekly option selected from FYERS option chain

The engine is now a **professional multi-strategy option-buying scanner**. It does not manipulate or trap anyone; it detects common institutional-style liquidity events where retail stop losses are often swept, then trades only after confirmation.

### Strategy modules

```text
1. Institutional Bear Trap Reversal
   - Price sweeps below visible support / swing low / OR low / PDL
   - Price closes back above the swept level
   - Long lower wick + RSI recovery + premium breakout
   - Trade: Buy CE

2. Institutional Bull Trap Reversal
   - Price sweeps above visible resistance / swing high / OR high / PDH
   - Price closes back below the swept level
   - Long upper wick + RSI rejection + premium breakout
   - Trade: Buy PE

3. FII Liquidity Sweep Momentum
   - Price sweeps likely retail SL zones and accepts beyond the level
   - Uses PDH/PDL, ORH/ORL, swing highs/lows, first-hour highs/lows and round numbers
   - Requires VWAP alignment, strong candle body, range expansion, RSI momentum and option premium breakout

4. Opening Range Breakout / Breakdown
   - 9:15-9:30 range breakout with VWAP, RSI and candle-body confirmation

5. Previous Day High / Low Breakout
   - PDH breakout for CE, PDL breakdown for PE

6. VWAP Pullback Continuation
   - Trend pullback near VWAP, then continuation candle

7. VWAP Swing Momentum
   - Original VWAP + swing breakout + RSI strategy
```

### Signal scoring

Each candidate receives a score out of 10. Default minimum score:

```text
7 / 10
```

Final entry still requires:

```text
Selected option premium breakout confirmation
Risk limits pass
No existing open position
Time window valid
```

---

## Auto scanner flow

The NiceGUI dashboard now has a built-in automatic scanner.

Default timing:

```text
Scanner active for new entries: 09:30 to 14:30 IST
Position management: continues until square-off
Square-off time: 15:10 IST
Scan interval: 60 seconds
```

Every scan cycle:

```text
1. If no position exists and time is 09:30-14:30, scan for CE/PE entry.
2. If a position exists, manage SL, target, trailing SL, VWAP reversal, and square-off.
3. Update scanner status, open P&L, realized P&L, position state, and trade log.
```

Important: the built-in scanner starts with the NiceGUI server process. The dashboard is used to monitor/control it. For a separate headless process, you can still use `run_engine.py` with nohup/systemd.

## Risk and trailing logic

- Quantity = `lots × lot_size`
- Default NIFTY lot size = 65
- Default SL mode = premium points
- Initial SL = `entry premium - 10 points`
- Target display/trigger = `entry premium + 15 points`

### 3-stage directional trailing

```text
Stage 1: At +10 premium points → SL moves to entry/cost
Stage 2: At +13 premium points → SL locks +5 premium points
Stage 3: At +15 premium points → trailing activates using previous option candle low
```

This protects capital earlier and avoids a good option spike turning into a full SL.

Other controls:

- Square-off time = 15:10 IST
- Max trades/day lock
- Max daily realized loss lock

Edit these values in `config.yaml` or from the left control panel in the dashboard.

---

## CLI algo loop

Paper mode:

```powershell
python run_engine.py --mode PAPER --interval 60
```

One cycle only:

```powershell
python run_engine.py --mode PAPER --once
```

Live mode requires confirmation:

```powershell
python run_engine.py --mode LIVE --confirm-live LIVE --interval 60
```

---

## Important safety notes

1. Start with **PAPER** mode only.
2. Verify current NIFTY lot size in `config.yaml` before live use.
3. Verify FYERS option symbols and expiry selection from the dashboard option chain.
4. Run forward testing for multiple sessions before live orders.
5. Slippage can be large in fast option moves.
6. This is a research/algo template, not financial advice or a profit guarantee.
