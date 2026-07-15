from __future__ import annotations

from typing import Any, Dict, Optional

from .fyers_client import FyersClient
from .models import OrderResult
from .storage import new_paper_order_id


class ExecutionBroker:
    """Paper/live order executor.

    Despite the historical method names `buy_market` / `sell_market`, the default
    execution is now LIMIT with a configurable buffer. The names are retained for
    backward compatibility with the engine.
    """

    def __init__(self, fyers: Optional[FyersClient], mode: str = "PAPER", config: Optional[Dict[str, Any]] = None):
        self.fyers = fyers
        self.mode = mode.upper()
        self.config = config or {}
        self.exec_cfg = self.config.get("execution", {})

    @property
    def is_live(self) -> bool:
        return self.mode == "LIVE"

    def _round_price(self, price: float) -> float:
        # NSE option tick is normally 0.05; use two decimals to keep FYERS payload clean.
        return round(max(float(price), 0.05), 2)

    def _reference_price(self, symbol: str, reference_price: Optional[float] = None) -> float:
        if reference_price is not None and float(reference_price) > 0:
            return float(reference_price)
        if self.fyers is not None:
            try:
                ltp = self.fyers.quote_ltp(symbol)
                if ltp is not None and float(ltp) > 0:
                    return float(ltp)
            except Exception:
                pass
        return 0.05

    def _limit_price(self, symbol: str, side: int, reference_price: Optional[float] = None) -> float:
        ref = self._reference_price(symbol, reference_price)
        entry_buffer = float(self.exec_cfg.get("limit_buffer_points", 0.25))
        exit_buffer = float(self.exec_cfg.get("exit_limit_buffer_points", entry_buffer))
        if int(side) == 1:
            # Buy limit: LTP/trigger + buffer, so it behaves like protected marketable limit.
            return self._round_price(ref + entry_buffer)
        # Sell limit: LTP/trigger - buffer, so exit is also protected but likely fillable.
        return self._round_price(ref - exit_buffer)

    def _order_payload(self, symbol: str, qty: int, side: int, reference_price: Optional[float] = None) -> Dict[str, Any]:
        order_type = str(self.exec_cfg.get("order_type", "LIMIT")).upper()
        use_limit = order_type != "MARKET"
        limit_price = self._limit_price(symbol, side, reference_price) if use_limit else 0
        return {
            "symbol": symbol,
            "qty": int(qty),
            "type": 1 if use_limit else 2,  # 1 LIMIT, 2 MARKET
            "side": int(side),  # 1 buy, -1 sell
            "productType": self.exec_cfg.get("product_type", "INTRADAY"),
            "limitPrice": limit_price,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
            "stopLoss": 0,
            "takeProfit": 0,
            "orderTag": self.exec_cfg.get("order_tag", "NIFTYALGOV1"),
        }

    def buy_market(self, symbol: str, qty: int, reference_price: Optional[float] = None) -> OrderResult:
        payload = self._order_payload(symbol, qty, side=1, reference_price=reference_price)
        fill_price = payload["limitPrice"] or self._reference_price(symbol, reference_price)
        if not self.is_live:
            return OrderResult(
                ok=True,
                order_id=new_paper_order_id("PAPER-BUY"),
                message=f"paper buy limit filled @ {fill_price:.2f}",
                raw={"payload": payload, "fill_price": fill_price},
            )
        if self.fyers is None:
            return OrderResult(ok=False, message="FYERS client missing for LIVE order")
        raw = self.fyers.place_order(payload)
        ok = raw.get("s") == "ok" or raw.get("code") in {1101, 200}
        raw.setdefault("payload", payload)
        raw.setdefault("fill_price", fill_price)
        return OrderResult(ok=ok, order_id=str(raw.get("id", "")), message=str(raw.get("message", raw)), raw=raw)

    def sell_market(self, symbol: str, qty: int, reference_price: Optional[float] = None) -> OrderResult:
        payload = self._order_payload(symbol, qty, side=-1, reference_price=reference_price)
        fill_price = payload["limitPrice"] or self._reference_price(symbol, reference_price)
        if not self.is_live:
            return OrderResult(
                ok=True,
                order_id=new_paper_order_id("PAPER-SELL"),
                message=f"paper sell limit filled @ {fill_price:.2f}",
                raw={"payload": payload, "fill_price": fill_price},
            )
        if self.fyers is None:
            return OrderResult(ok=False, message="FYERS client missing for LIVE order")
        raw = self.fyers.place_order(payload)
        ok = raw.get("s") == "ok" or raw.get("code") in {1101, 200}
        raw.setdefault("payload", payload)
        raw.setdefault("fill_price", fill_price)
        return OrderResult(ok=ok, order_id=str(raw.get("id", "")), message=str(raw.get("message", raw)), raw=raw)
