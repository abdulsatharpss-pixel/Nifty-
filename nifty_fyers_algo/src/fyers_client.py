from __future__ import annotations

import hashlib
import json
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

import pandas as pd
import requests

from .config import IST, TOKEN_PATH, ensure_dirs, load_env, now_ist


class FyersDependencyError(RuntimeError):
    """Kept for backward compatibility with the engine error handling."""


class FyersAuthError(RuntimeError):
    pass


class FyersClient:
    """
    Lightweight FYERS API v3 REST client.

    Important: this project intentionally does NOT require the official `fyers-apiv3`
    Python package because that package pins `requests==2.31.0`, while NiceGUI needs
    newer requests versions. Direct REST calls avoid that dependency conflict.
    """

    API = "https://api-t1.fyers.in/api/v3"
    DATA_API = "https://api-t1.fyers.in/data"

    def __init__(
        self,
        client_id: Optional[str] = None,
        secret_key: Optional[str] = None,
        redirect_uri: Optional[str] = None,
        token_path: Path | str = TOKEN_PATH,
        log_path: str = "",
    ):
        env = load_env()
        self.client_id = client_id or env.get("FYERS_CLIENT_ID")
        self.secret_key = secret_key or env.get("FYERS_SECRET_KEY")
        self.redirect_uri = redirect_uri or env.get("FYERS_REDIRECT_URI")
        self.token_path = Path(token_path)
        self.log_path = log_path
        self.session = requests.Session()
        ensure_dirs()

    # -------------------------- Auth helpers --------------------------

    def validate_credentials(self) -> None:
        missing = []
        if not self.client_id:
            missing.append("FYERS_CLIENT_ID")
        if not self.secret_key:
            missing.append("FYERS_SECRET_KEY")
        if not self.redirect_uri:
            missing.append("FYERS_REDIRECT_URI")
        if missing:
            raise FyersAuthError(f"Missing credentials: {', '.join(missing)}. Create .env from .env.example.")

    def generate_auth_url(self) -> str:
        """Generate FYERS login URL. Open it, approve, then paste auth_code into generate_token()."""
        self.validate_credentials()
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "state": "sample_state",
        }
        return f"{self.API}/generate-authcode?{urllib.parse.urlencode(params)}"

    def _app_id_hash(self) -> str:
        self.validate_credentials()
        return hashlib.sha256(f"{self.client_id}:{self.secret_key}".encode()).hexdigest()

    def generate_token(self, auth_code: str) -> Dict[str, Any]:
        """Exchange FYERS auth_code for access_token and save it to data/token.json."""
        if not auth_code:
            raise FyersAuthError("auth_code is empty")
        payload = {
            "grant_type": "authorization_code",
            "appIdHash": self._app_id_hash(),
            "code": auth_code,
        }
        response = self.session.post(f"{self.API}/validate-authcode", json=payload, timeout=30)
        try:
            data = response.json()
        except Exception as exc:
            raise FyersAuthError(f"FYERS token response was not JSON: HTTP {response.status_code} {response.text[:300]}") from exc

        if response.status_code >= 400 or data.get("s") == "error" or "access_token" not in data:
            raise FyersAuthError(f"FYERS token generation failed: {data}")

        data["created_at"] = now_ist().isoformat()
        self.save_token(data)
        return data

    def save_token(self, token_response: Dict[str, Any]) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        with self.token_path.open("w", encoding="utf-8") as f:
            json.dump(token_response, f, indent=2)

    def load_token(self) -> Optional[Dict[str, Any]]:
        if not self.token_path.exists():
            return None
        with self.token_path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def access_token(self) -> str:
        token = self.load_token()
        if not token or not token.get("access_token"):
            raise FyersAuthError("No access token. Generate token first from Auth tab or python auth.py.")
        return str(token["access_token"])

    def is_authenticated(self) -> bool:
        try:
            _ = self.access_token()
            return True
        except Exception:
            return False

    # -------------------------- Low-level REST helpers --------------------------

    def _auth_header(self) -> str:
        if not self.client_id:
            raise FyersAuthError("FYERS_CLIENT_ID missing")
        return f"{self.client_id}:{self.access_token()}"

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": self._auth_header(),
            "Content-Type": "application/json",
            "version": "3",
        }

    @staticmethod
    def _json_or_error(response: requests.Response) -> Dict[str, Any]:
        try:
            data = response.json()
        except Exception:
            return {"s": "error", "code": response.status_code, "message": response.text[:500]}
        return data

    def _get(self, endpoint: str, params: Optional[Dict[str, Any]] = None, data_api: bool = False) -> Dict[str, Any]:
        base = self.DATA_API if data_api else self.API
        response = self.session.get(f"{base}{endpoint}", params=params or {}, headers=self._headers(), timeout=30)
        return self._json_or_error(response)

    def _post(self, endpoint: str, payload: Optional[Dict[str, Any]] = None, data_api: bool = False) -> Dict[str, Any]:
        base = self.DATA_API if data_api else self.API
        response = self.session.post(f"{base}{endpoint}", json=payload or {}, headers=self._headers(), timeout=30)
        return self._json_or_error(response)

    def _delete(self, endpoint: str, payload: Optional[Dict[str, Any]] = None, data_api: bool = False) -> Dict[str, Any]:
        base = self.DATA_API if data_api else self.API
        response = self.session.delete(f"{base}{endpoint}", json=payload or {}, headers=self._headers(), timeout=30)
        return self._json_or_error(response)

    # -------------------------- Market data helpers --------------------------

    def history(
        self,
        symbol: str,
        resolution: str = "5",
        range_from: date | datetime | str | None = None,
        range_to: date | datetime | str | None = None,
        date_format: str = "1",
        cont_flag: str = "1",
    ) -> Dict[str, Any]:
        if range_to is None:
            range_to = now_ist().date()
        if range_from is None:
            range_from = now_ist().date() - timedelta(days=5)

        def fmt(x: date | datetime | str) -> str:
            if isinstance(x, datetime):
                return x.strftime("%Y-%m-%d")
            if isinstance(x, date):
                return x.strftime("%Y-%m-%d")
            return str(x)

        params = {
            "symbol": symbol,
            "resolution": str(resolution),
            "date_format": str(date_format),
            "range_from": fmt(range_from),
            "range_to": fmt(range_to),
            "cont_flag": str(cont_flag),
        }
        return self._get("/history", params=params, data_api=True)

    def history_df(self, *args, **kwargs) -> pd.DataFrame:
        response = self.history(*args, **kwargs)
        candles = response.get("candles") if isinstance(response, dict) else None
        if not candles:
            return pd.DataFrame(columns=["datetime", "open", "high", "low", "close", "volume"])
        df = pd.DataFrame(candles, columns=["epoch", "open", "high", "low", "close", "volume"])
        df["datetime"] = pd.to_datetime(df["epoch"], unit="s", utc=True).dt.tz_convert(IST)
        return df[["datetime", "open", "high", "low", "close", "volume"]]

    def quotes(self, symbols: Iterable[str] | str) -> Dict[str, Any]:
        symbol_string = symbols if isinstance(symbols, str) else ",".join(symbols)
        return self._get("/quotes", params={"symbols": symbol_string}, data_api=True)

    def quote_ltp(self, symbol: str) -> Optional[float]:
        response = self.quotes(symbol)
        try:
            for item in response.get("d", []):
                if item.get("n") == symbol or len(response.get("d", [])) == 1:
                    value = item.get("v", {})
                    lp = value.get("lp") or value.get("ltp")
                    return float(lp) if lp is not None else None
        except Exception:
            return None
        return None

    def quote_ltp_map(self, symbols: Iterable[str] | str) -> Dict[str, Optional[float]]:
        """Return {symbol: ltp}. Missing/invalid quotes are returned as None."""
        symbol_list = [symbols] if isinstance(symbols, str) else list(symbols)
        result: Dict[str, Optional[float]] = {s: None for s in symbol_list}
        response = self.quotes(symbol_list)
        try:
            for item in response.get("d", []):
                name = item.get("n")
                value = item.get("v", {}) or {}
                lp = value.get("lp") or value.get("ltp")
                if name in result:
                    result[name] = float(lp) if lp is not None else None
        except Exception:
            pass
        return result

    def option_chain(self, symbol: str = "NSE:NIFTY50-INDEX", strikecount: int = 10, timestamp: str = "") -> Dict[str, Any]:
        params = {"symbol": symbol, "strikecount": int(strikecount), "timestamp": timestamp or ""}
        # Official SDK v3 uses /data/options-chain-v3.
        return self._get("/options-chain-v3", params=params, data_api=True)

    # -------------------------- Account / health helpers --------------------------

    def profile(self) -> Dict[str, Any]:
        return self._get("/profile")

    def token_health(self) -> tuple[bool, str]:
        if not self.is_authenticated():
            return False, "No FYERS access token. Login required."
        try:
            response = self.profile()
            if response.get("s") == "ok" or response.get("code") in {200, 1101}:
                return True, "FYERS token valid"
            return False, str(response.get("message") or response)
        except Exception as exc:
            return False, str(exc)

    # -------------------------- Trading helpers --------------------------

    def place_order(self, data: Dict[str, Any]) -> Dict[str, Any]:
        return self._post("/orders/sync", payload=data)

    def orderbook(self) -> Dict[str, Any]:
        return self._get("/orders")

    def positions(self) -> Dict[str, Any]:
        return self._get("/positions")

    def exit_position(self, position_id: str = "") -> Dict[str, Any]:
        payload = {"id": position_id} if position_id else {"exit_all": 1}
        return self._delete("/positions", payload=payload)

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        return self._delete("/orders/sync", payload={"id": order_id})
