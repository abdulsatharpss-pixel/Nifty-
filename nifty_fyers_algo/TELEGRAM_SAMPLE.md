# Telegram Message Format Sample

Please approve or tell me changes you want.

## Directional entry

```text
🟢 OPTION TRADE | ENTRY
Mode: PAPER
Symbol: NSE:NIFTY26JUL24500CE
Side: CE
Qty: 75
Price: 112.50
Order: PAPER-BUY-20260706-101500
Time: 06-Jul-2026 10:15:00 IST
Reason: Institutional Bear Trap Reversal | score=8.5/10 | bear-trap sweep below PDL and reclaim | option premium breakout
```

## Directional exit

```text
🔴 OPTION TRADE | EXIT
Mode: PAPER
Symbol: NSE:NIFTY26JUL24500CE
Side: CE
Qty: 75
Price: 132.30
P&L: ₹1,465
Order: PAPER-SELL-20260706-104200
Time: 06-Jul-2026 10:42:00 IST
Reason: Target/trailing SL exit | LTP=132.30 | SL=124.00 | target hit
```

## Straddle entry

```text
🟢 STRADDLE TRADE | STRADDLE_ENTRY
Mode: PAPER
Symbol: NSE:NIFTY26JUL24500CE + NSE:NIFTY26JUL24500PE
Side: LONG_STRADDLE
Qty: 75
Price: 205.40
Order: CE_ORDER_ID|PE_ORDER_ID
Time: 06-Jul-2026 11:05:00 IST
Reason: Long ATM Straddle | score=7.0/10 | volatility compression near VWAP | ATM total premium tradable
```

## Straddle exit

```text
🔴 STRADDLE TRADE | STRADDLE_EXIT
Mode: PAPER
Symbol: NSE:NIFTY26JUL24500CE + NSE:NIFTY26JUL24500PE
Side: LONG_STRADDLE
Qty: 75
Price: 223.20
P&L: ₹1,335
Order: CE_EXIT_ID|PE_EXIT_ID
Time: 06-Jul-2026 11:36:00 IST
Reason: target profit achieved; CE 140.10, PE 83.10, P&L ₹1,335, target ₹1,300
```

## Daily report

```text
📊 DAILY TRADE REPORT | 06-Jul-2026
Total Entries: 3
Total Exits: 3
Wins: 2
Losses: 1
Win Rate: 66.67%
Net P&L: ₹2,450
Generated: 15:25:03 IST
```
