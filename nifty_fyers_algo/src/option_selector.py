from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd

from .config import now_ist


@dataclass
class OptionContract:
    symbol: str
    option_type: str
    strike: float
    ltp: float = 0.0
    volume: float = 0.0
    oi: float = 0.0
    raw: Dict[str, Any] | None = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "option_type": self.option_type,
            "strike": self.strike,
            "ltp": self.ltp,
            "volume": self.volume,
            "oi": self.oi,
            "raw": self.raw or {},
        }


def _float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except Exception:
        return default


def extract_option_contracts(option_chain_response: Dict[str, Any]) -> List[OptionContract]:
    """Flatten FYERS optionchain response into OptionContract rows."""
    data = (option_chain_response or {}).get("data", {})
    rows = data.get("optionsChain", []) if isinstance(data, dict) else []
    contracts: List[OptionContract] = []

    for row in rows or []:
        option_type = str(row.get("option_type") or row.get("optionType") or "").upper()
        if option_type not in {"CE", "PE"}:
            continue
        symbol = str(row.get("symbol") or row.get("fyToken") or "")
        if not symbol or ":" not in symbol:
            # fyToken alone cannot be traded with place_order; skip.
            continue
        contracts.append(
            OptionContract(
                symbol=symbol,
                option_type=option_type,
                strike=_float(row.get("strike_price") or row.get("strikePrice") or row.get("strike")),
                ltp=_float(row.get("ltp") or row.get("lp")),
                volume=_float(row.get("volume") or row.get("vol_traded_today")),
                oi=_float(row.get("oi") or row.get("open_interest")),
                raw=row,
            )
        )
    return contracts


def option_chain_dataframe(option_chain_response: Dict[str, Any]) -> pd.DataFrame:
    contracts = extract_option_contracts(option_chain_response)
    if not contracts:
        return pd.DataFrame(columns=["symbol", "option_type", "strike", "ltp", "volume", "oi"])
    return pd.DataFrame([c.to_dict() for c in contracts]).drop(columns=["raw"])


def is_expiry_day(option_chain_response: Dict[str, Any]) -> bool:
    """Best-effort check whether the nearest FYERS option-chain expiry is today."""
    data = (option_chain_response or {}).get("data", {}) or {}
    expiry_rows = data.get("expiryData") or data.get("expiry_data") or []
    if not expiry_rows:
        return False
    first = expiry_rows[0]
    raw = None
    if isinstance(first, dict):
        raw = first.get("date") or first.get("expiry") or first.get("expiryDate") or first.get("timestamp")
    else:
        raw = first
    if raw is None:
        return False
    today = now_ist().date()
    try:
        # epoch timestamp support
        if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.isdigit()):
            val = int(raw)
            if val > 10_000_000_000:  # milliseconds
                val //= 1000
            return datetime.fromtimestamp(val, tz=now_ist().tzinfo).date() == today
        return pd.to_datetime(str(raw), dayfirst=True, errors="coerce").date() == today
    except Exception:
        return False


def select_option_contract(
    option_chain_response: Dict[str, Any],
    direction: str,
    spot: float,
    moneyness: str = "ATM",
    min_ltp: float = 0.0,
    min_volume: float = 0.0,
    expiry_day_prefer_premium: bool = False,
    expiry_day_target_premium: float = 100.0,
    expiry_day_premium_tolerance: float = 60.0,
) -> Optional[OptionContract]:
    """
    Select a liquid NIFTY option contract from current option chain.

    direction: CE or PE.
    moneyness:
      - ATM: nearest strike
      - ITM: CE strike <= spot, PE strike >= spot
      - OTM: CE strike >= spot, PE strike <= spot
    """
    direction = direction.upper()
    moneyness = moneyness.upper()
    contracts = [c for c in extract_option_contracts(option_chain_response) if c.option_type == direction]
    contracts = [c for c in contracts if c.ltp >= min_ltp and c.volume >= min_volume]
    if not contracts:
        return None

    if expiry_day_prefer_premium and is_expiry_day(option_chain_response):
        target = float(expiry_day_target_premium)
        tol = float(expiry_day_premium_tolerance)
        premium_candidates = [c for c in contracts if abs(c.ltp - target) <= tol]
        if premium_candidates:
            return sorted(premium_candidates, key=lambda c: (abs(c.ltp - target), abs(c.strike - spot), -c.volume))[0]
        # If tolerance fails, still choose nearest to target premium on expiry day.
        return sorted(contracts, key=lambda c: (abs(c.ltp - target), abs(c.strike - spot), -c.volume))[0]

    if moneyness == "ITM":
        if direction == "CE":
            preferred = [c for c in contracts if c.strike <= spot]
            if preferred:
                return sorted(preferred, key=lambda c: (abs(c.strike - spot), -c.volume))[0]
        else:
            preferred = [c for c in contracts if c.strike >= spot]
            if preferred:
                return sorted(preferred, key=lambda c: (abs(c.strike - spot), -c.volume))[0]

    if moneyness == "OTM":
        if direction == "CE":
            preferred = [c for c in contracts if c.strike >= spot]
            if preferred:
                return sorted(preferred, key=lambda c: (abs(c.strike - spot), -c.volume))[0]
        else:
            preferred = [c for c in contracts if c.strike <= spot]
            if preferred:
                return sorted(preferred, key=lambda c: (abs(c.strike - spot), -c.volume))[0]

    # ATM fallback.
    return sorted(contracts, key=lambda c: (abs(c.strike - spot), -c.volume, -c.oi))[0]


def option_chain_summary(option_chain_response: Dict[str, Any]) -> Dict[str, Any]:
    data = (option_chain_response or {}).get("data", {})
    return {
        "callOi": data.get("callOi"),
        "putOi": data.get("putOi"),
        "expiryData": data.get("expiryData", []),
        "indiaVixData": data.get("indiavixData", {}),
        "rows": len(data.get("optionsChain", []) or []),
    }
