from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional

from .config import load_config, now_ist
from .fyers_client import FyersClient
from .storage import get_open_position
from .premium_expansion_engine import get_open_pet_position
from .straddle_engine import get_open_straddle_position


def _extract_vix_value(option_chain_response: Dict[str, Any]) -> Optional[float]:
    def parse(vix: Any) -> Optional[float]:
        if not isinstance(vix, dict):
            return None
        for key in ["ltp", "lp", "last_price", "last", "value", "Ltp"]:
            if vix.get(key) is not None:
                try:
                    return float(vix[key])
                except Exception:
                    pass
        return None

    try:
        data = (option_chain_response or {}).get("data", {}) or {}
        for key in ["indiavixData", "indiaVixData", "IndiaVixData", "india_vix_data"]:
            value = parse(data.get(key))
            if value is not None:
                return value
        for row in data.get("optionsChain", []) or []:
            text = " ".join(str(row.get(k, "")) for k in ["symbol", "description", "ex_symbol", "fyToken"]).upper()
            if "VIX" in text:
                value = parse(row)
                if value is not None:
                    return value
    except Exception:
        return None
    return None


class OptionalFyersWebSocket:
    """Optional FYERS WebSocket wrapper.

    Uses official fyers_apiv3.FyersWebsocket.data_ws if installed. If the SDK is
    missing or fails, the LiveDataHub automatically falls back to REST polling.
    """

    def __init__(self, hub: "LiveDataHub") -> None:
        self.hub = hub
        self.socket = None
        self.started = False
        self.connected = False
        self.subscribed: set[str] = set()
        self.lock = threading.RLock()
        self.last_error = ""
        self.thread: Optional[threading.Thread] = None

    def available(self) -> bool:
        try:
            from fyers_apiv3.FyersWebsocket import data_ws  # type: ignore
            return True
        except Exception as exc:
            self.last_error = f"fyers_apiv3 websocket not installed: {exc}"
            return False

    def start(self, access_token: str, symbols: list[str]) -> bool:
        with self.lock:
            if self.started:
                self.ensure_subscriptions(symbols)
                return True
            try:
                from fyers_apiv3.FyersWebsocket import data_ws  # type: ignore
            except Exception as exc:
                self.last_error = f"fyers_apiv3 websocket not installed: {exc}"
                return False

            # The SDK websocket expects raw JWT token, not client_id:token.
            token = access_token.split(":", 1)[1] if ":" in access_token else access_token

            def on_message(message):
                self._on_message(message)

            def on_error(message):
                self.last_error = str(message)
                self.hub._set_market(source="WS_ERROR", error=self.last_error[:200], updated=now_ist().strftime("%H:%M:%S"))

            def on_connect():
                self.connected = True
                self.ensure_subscriptions(symbols)

            def on_close(message):
                self.connected = False
                self.last_error = str(message)

            try:
                self.socket = data_ws.FyersDataSocket(
                    access_token=token,
                    write_to_file=False,
                    log_path="",
                    litemode=False,
                    reconnect=True,
                    on_message=on_message,
                    on_error=on_error,
                    on_connect=on_connect,
                    on_close=on_close,
                    reconnect_retry=5,
                )

                def runner():
                    try:
                        self.socket.connect()
                        self.socket.keep_running()
                    except Exception as exc:
                        self.last_error = str(exc)
                        self.connected = False

                self.thread = threading.Thread(target=runner, name="fyers-ws-data", daemon=True)
                self.thread.start()
                self.started = True
                return True
            except Exception as exc:
                self.last_error = str(exc)
                self.started = False
                return False

    def ensure_subscriptions(self, symbols: list[str]) -> None:
        clean = [s for s in symbols if s and isinstance(s, str)]
        new_symbols = [s for s in clean if s not in self.subscribed]
        if not new_symbols or self.socket is None:
            return
        try:
            self.socket.subscribe(symbols=new_symbols, data_type="SymbolUpdate")
            self.subscribed.update(new_symbols)
        except Exception as exc:
            self.last_error = str(exc)

    def _on_message(self, message: Dict[str, Any]) -> None:
        if not isinstance(message, dict):
            return
        # Ignore auth/subscription acks.
        if message.get("s") == "ok" and message.get("code") == 200 and "ltp" not in message:
            return
        symbol = message.get("symbol") or message.get("n") or message.get("name")
        ltp = message.get("ltp") or message.get("lp") or message.get("last_price")
        if symbol is None or ltp is None:
            return
        try:
            self.hub.update_ws_ltp(str(symbol), float(ltp), raw=message)
        except Exception:
            return


class LiveDataHub:
    """Central server-side live-data poller.

    The UI should read from this in-memory cache instead of calling FYERS directly.
    This gives broker-like live labels without rebuilding tables/tabs and without
    every browser client making its own API calls.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._config_provider: Callable[[], Dict[str, Any]] = load_config
        self._next_market_poll = 0.0
        self._next_position_poll = 0.0
        self._ws = OptionalFyersWebSocket(self)
        self._ws_ltps: Dict[str, Dict[str, Any]] = {}
        self._ws_enabled = False
        self._market: Dict[str, Any] = {
            "values": {"NIFTY": None, "INDIA VIX": None, "BANKNIFTY": None, "SENSEX": None},
            "source": "BOOT",
            "updated": "-",
            "error": "",
        }
        self._position: Dict[str, Any] = {
            "kind": "NO_POSITION",
            "symbol": "-",
            "side": "-",
            "ltp": 0.0,
            "pnl": 0.0,
            "entry": 0.0,
            "sl": 0.0,
            "target": 0.0,
            "qty": 0,
            "source": "BOOT",
            "updated": "-",
            "error": "",
        }

    def start(self, config_provider: Optional[Callable[[], Dict[str, Any]]] = None) -> None:
        with self._lock:
            if config_provider is not None:
                self._config_provider = config_provider
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="live-data-hub", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def market_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._market)

    def position_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._position)

    def _set_market(self, **kwargs: Any) -> None:
        with self._lock:
            self._market.update(kwargs)

    def _set_position(self, **kwargs: Any) -> None:
        with self._lock:
            self._position.update(kwargs)

    def update_ws_ltp(self, symbol: str, ltp: float, raw: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self._ws_ltps[str(symbol)] = {
                "ltp": float(ltp),
                "updated": now_ist().strftime("%H:%M:%S"),
                "raw": raw or {},
            }

    def _ws_ltp(self, symbol: str) -> Optional[float]:
        with self._lock:
            item = self._ws_ltps.get(str(symbol))
            if not item:
                return None
            return float(item.get("ltp"))

    def _desired_symbols(self, cfg: Dict[str, Any]) -> list[str]:
        symbols = cfg.get("dashboard", {}).get("symbols", {}) or {}
        desired = [
            symbol for name, symbol in symbols.items()
            if symbol and name.strip().upper() not in {"INDIA VIX", "INDIAVIX", "VIX"}
        ]
        pos = get_open_position()
        if pos:
            desired.append(pos.symbol)
        pet = get_open_pet_position()
        if pet:
            desired.append(pet.symbol)
        straddle = get_open_straddle_position()
        if straddle:
            desired.extend([straddle.ce_symbol, straddle.pe_symbol])
        # De-duplicate preserving order.
        out: list[str] = []
        for s in desired:
            if s not in out:
                out.append(s)
        return out

    def _ensure_websocket(self, cfg: Dict[str, Any]) -> None:
        live_cfg = cfg.get("live_feed", {})
        self._ws_enabled = bool(live_cfg.get("use_websocket", False))
        if not self._ws_enabled:
            return
        try:
            fyers = FyersClient()
            token = fyers.access_token()
            symbols = self._desired_symbols(cfg)
            ok = self._ws.start(token, symbols)
            if ok:
                self._ws.ensure_subscriptions(symbols)
        except Exception as exc:
            self._set_market(source="WS_ERROR", error=str(exc)[:200], updated=now_ist().strftime("%H:%M:%S"))

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                cfg = self._config_provider()
                now_mono = time.monotonic()
                ticker_interval = max(float(cfg.get("dashboard", {}).get("ticker_refresh_seconds", 3)), 1.0)
                position_interval = max(float(cfg.get("auto_scanner", {}).get("position_manage_interval_seconds", 3)), 1.0)
                self._ensure_websocket(cfg)

                if now_mono >= self._next_market_poll:
                    self._next_market_poll = now_mono + ticker_interval
                    self._poll_market(cfg)

                if now_mono >= self._next_position_poll:
                    self._next_position_poll = now_mono + position_interval
                    self._poll_position(cfg)
            except Exception as exc:
                self._set_market(source="ERROR", updated=now_ist().strftime("%H:%M:%S"), error=str(exc)[:200])
                self._set_position(source="ERROR", updated=now_ist().strftime("%H:%M:%S"), error=str(exc)[:200])
            time.sleep(0.5)

    def _poll_market(self, cfg: Dict[str, Any]) -> None:
        symbols = cfg.get("dashboard", {}).get("symbols", {}) or {}
        values = {name: None for name in symbols.keys()}
        values.setdefault("NIFTY", None)
        values.setdefault("INDIA VIX", None)
        values.setdefault("BANKNIFTY", None)
        values.setdefault("SENSEX", None)

        fyers = FyersClient()
        if not fyers.is_authenticated():
            self._set_market(values=values, source="AUTH", updated=now_ist().strftime("%H:%M:%S"), error="login required")
            return

        error = ""
        regular_symbols = {
            name: symbol
            for name, symbol in symbols.items()
            if name.strip().upper() not in {"INDIA VIX", "INDIAVIX", "VIX"}
        }
        # Prefer websocket LTP if available.
        ws_hit = False
        for name, symbol in regular_symbols.items():
            ws_val = self._ws_ltp(symbol)
            if ws_val is not None:
                values[name] = ws_val
                ws_hit = True

        # REST fallback for missing values or when websocket is disabled/unavailable.
        missing_symbols = {name: symbol for name, symbol in regular_symbols.items() if values.get(name) is None}
        if missing_symbols:
            try:
                ltp_map = fyers.quote_ltp_map(list(missing_symbols.values()))
                for name, symbol in missing_symbols.items():
                    values[name] = ltp_map.get(symbol)
            except Exception as exc:
                error = str(exc)[:160]

        # Fallback individual quotes for any still missing normal index.
        for name, symbol in regular_symbols.items():
            if values.get(name) is None:
                try:
                    values[name] = fyers.quote_ltp(symbol)
                except Exception:
                    pass

        vix_value: Optional[float] = None
        vix_aliases = [symbols.get("INDIA VIX"), "NSE:INDIAVIX-INDEX", "NSE:INDIAVIX", "NSE:INDIA VIX-INDEX"]
        for alias in [x for x in vix_aliases if x]:
            try:
                vix_value = fyers.quote_ltp(str(alias))
                if vix_value is not None:
                    break
            except Exception:
                pass
        if vix_value is None:
            try:
                chain = fyers.option_chain(cfg.get("index_symbol", "NSE:NIFTY50-INDEX"), 1, "")
                vix_value = _extract_vix_value(chain)
            except Exception:
                pass
        values["INDIA VIX"] = vix_value
        source = "WS" if ws_hit else "LIVE"
        if self._ws_enabled and self._ws.last_error and not ws_hit:
            error = (error + " | " if error else "") + self._ws.last_error[:160]
        self._set_market(values=values, source=source, updated=now_ist().strftime("%H:%M:%S"), error=error)

    def _poll_position(self, cfg: Dict[str, Any]) -> None:
        pos = get_open_position()
        pet = get_open_pet_position()
        straddle = get_open_straddle_position()
        fyers = FyersClient()
        authed = fyers.is_authenticated()

        # PET is independent; show it first in the live monitor if active.
        if pet:
            ltp = float(pet.last_ltp or pet.entry_price)
            source = "STATE"
            error = ""
            ws_val = self._ws_ltp(pet.symbol)
            if ws_val is not None:
                ltp = float(ws_val)
                source = "WS"
            else:
                try:
                    if authed:
                        fresh = fyers.quote_ltp(pet.symbol)
                        if fresh is not None:
                            ltp = float(fresh)
                            source = "LIVE"
                except Exception as exc:
                    error = str(exc)[:160]
            pnl = (ltp - float(pet.entry_price)) * int(pet.qty)
            self._set_position(
                kind="PET",
                symbol=pet.symbol,
                side=pet.direction,
                ltp=ltp,
                pnl=pnl,
                entry=float(pet.entry_price),
                sl=float(pet.stop_loss),
                target=float(pet.target),
                qty=int(pet.qty),
                source=source,
                updated=now_ist().strftime("%H:%M:%S"),
                error=error,
            )
            return

        if pos:
            ltp = float(pos.last_ltp or pos.entry_price)
            source = "STATE"
            error = ""
            ws_val = self._ws_ltp(pos.symbol)
            if ws_val is not None:
                ltp = float(ws_val)
                source = "WS"
            else:
                try:
                    if authed:
                        fresh = fyers.quote_ltp(pos.symbol)
                        if fresh is not None:
                            ltp = float(fresh)
                            source = "LIVE"
                except Exception as exc:
                    error = str(exc)[:160]
            pnl = (ltp - float(pos.entry_price)) * int(pos.qty)
            self._set_position(
                kind="DIRECTIONAL",
                symbol=pos.symbol,
                side=pos.direction,
                ltp=ltp,
                pnl=pnl,
                entry=float(pos.entry_price),
                sl=float(pos.stop_loss),
                target=float(pos.target),
                qty=int(pos.qty),
                source=source,
                updated=now_ist().strftime("%H:%M:%S"),
                error=error,
            )
            return

        if straddle:
            ce_ltp = float(straddle.ce_ltp or straddle.ce_entry)
            pe_ltp = float(straddle.pe_ltp or straddle.pe_entry)
            source = "STATE"
            error = ""
            ce_ws = self._ws_ltp(straddle.ce_symbol)
            pe_ws = self._ws_ltp(straddle.pe_symbol)
            if ce_ws is not None:
                ce_ltp = float(ce_ws)
                source = "WS"
            if pe_ws is not None:
                pe_ltp = float(pe_ws)
                source = "WS"
            if ce_ws is None or pe_ws is None:
                try:
                    if authed:
                        ce_fresh = fyers.quote_ltp(straddle.ce_symbol) if ce_ws is None else ce_ltp
                        pe_fresh = fyers.quote_ltp(straddle.pe_symbol) if pe_ws is None else pe_ltp
                        if ce_fresh is not None:
                            ce_ltp = float(ce_fresh)
                            if source != "WS": source = "LIVE"
                        if pe_fresh is not None:
                            pe_ltp = float(pe_fresh)
                            if source != "WS": source = "LIVE"
                except Exception as exc:
                    error = str(exc)[:160]
            pnl = ((ce_ltp - float(straddle.ce_entry)) + (pe_ltp - float(straddle.pe_entry))) * int(straddle.qty)
            self._set_position(
                kind="STRADDLE",
                symbol=straddle.symbol,
                side="LONG_STRADDLE",
                ltp=ce_ltp + pe_ltp,
                ce_ltp=ce_ltp,
                pe_ltp=pe_ltp,
                pnl=pnl,
                entry=float(straddle.total_entry),
                sl=-abs(float(straddle.max_loss)),
                target=float(straddle.target_profit),
                qty=int(straddle.qty),
                source=source,
                updated=now_ist().strftime("%H:%M:%S"),
                error=error,
            )
            return

        self._set_position(
            kind="NO_POSITION",
            symbol="-",
            side="-",
            ltp=0.0,
            pnl=0.0,
            entry=0.0,
            sl=0.0,
            target=0.0,
            qty=0,
            source="LIVE" if authed else "AUTH",
            updated=now_ist().strftime("%H:%M:%S"),
            error="" if authed else "login required",
        )


LIVE_DATA = LiveDataHub()
