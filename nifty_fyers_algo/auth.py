from __future__ import annotations

import argparse

from src.fyers_client import FyersClient


def main() -> None:
    parser = argparse.ArgumentParser(description="FYERS auth helper")
    parser.add_argument("--code", help="Auth code from FYERS redirect URL")
    args = parser.parse_args()

    fyers = FyersClient()
    if args.code:
        token = fyers.generate_token(args.code)
        print("Token saved to data/token.json")
        print({k: v for k, v in token.items() if k != "access_token"})
    else:
        print("Open this URL, approve the app, then copy auth_code from redirected URL:")
        print(fyers.generate_auth_url())
        print("\nThen run:")
        print("python auth.py --code YOUR_AUTH_CODE")


if __name__ == "__main__":
    main()
