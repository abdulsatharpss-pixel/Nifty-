from __future__ import annotations

import argparse
import time

from src.config import load_config, now_ist
from src.engine import AlgoEngine


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NIFTY FYERS algo engine loop")
    parser.add_argument("--mode", choices=["PAPER", "LIVE"], default=None)
    parser.add_argument("--interval", type=int, default=60, help="seconds between cycles")
    parser.add_argument("--once", action="store_true", help="run only one cycle")
    parser.add_argument("--confirm-live", default="", help="type LIVE to allow live orders")
    args = parser.parse_args()

    config = load_config()
    mode = args.mode or config.get("mode", "PAPER")
    engine = AlgoEngine(config, mode=mode)

    while True:
        result = engine.run_cycle(live_confirmation=args.confirm_live)
        print(f"[{now_ist().isoformat()}] {result.status}: {result.message}")
        if result.signal and result.signal.reason:
            print("  Signal:", result.signal.direction, " | ".join(result.signal.reason[-4:]))
        if args.once:
            break
        time.sleep(max(args.interval, 5))


if __name__ == "__main__":
    main()
