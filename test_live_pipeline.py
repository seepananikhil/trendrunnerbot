"""Live Pipeline & Order Roundtrip Test Utility for execution_engine.

Usage:
  python test_live_pipeline.py                 # Read-only health, WS, 1m CSV & real ATM option quote check
  python test_live_pipeline.py --telegram      # Also send a test Telegram notification
  python test_live_pipeline.py --roundtrip     # Place a real 1-lot BUY + immediate SELL on Kotak (explicit!)
  python test_live_pipeline.py --sim-midpoint  # Run midpoint_runner in a temp dir with real option quotes
                                               # (add --live-order to place real Kotak BUY/SELL orders)
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IST = timezone(timedelta(hours=5, minutes=30))


def check_pipeline(symbol: str = "NIFTY", send_tg: bool = False) -> bool:
    from broker_kotak import get_kotak_client, kotak_token_status
    from kotak_ws import get_ws_index_quotes, get_ws_status
    from option_pricing import get_live_option_ltp as get_option_ltp
    from telegram_notifier import load_telegram_config, notify_system

    sym = symbol.strip().upper()
    step = 100 if sym == "SENSEX" else 50
    today = datetime.now(IST).strftime("%Y-%m-%d")

    print(f"=== Live Pipeline Check ({sym} @ {datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S')} IST) ===")
    tok = kotak_token_status(auto_login=True)
    print(f"1. Kotak Session : valid={tok.get('valid')} ucc={tok.get('ucc')} name={tok.get('greeting_name')}")
    client = get_kotak_client()
    print(f"   NeoAPI Client : {'OK' if client else 'MISSING'}")

    ws_st = get_ws_status()
    ws_q = get_ws_index_quotes()
    print(f"2. WebSockets    : {ws_st} | WS quotes={list(ws_q.keys())}")

    csv_path = ROOT / "data" / "live" / f"{sym.lower()}_1min_{today}.csv"
    spot = float((ws_q.get(sym.lower()) or {}).get("ltp") or 0.0)
    if csv_path.exists():
        df = pd.read_csv(csv_path)
        last_ts = df["timestamp"].iloc[-1] if not df.empty else "EMPTY"
        if spot <= 0 and not df.empty:
            spot = float(df["close"].iloc[-1])
        print(f"3. Live 1m CSV   : {csv_path.name} rows={len(df)} last={last_ts} spot={spot:.2f}")
    else:
        print(f"3. Live 1m CSV   : {csv_path.name} not created yet (spot={spot:.2f})")

    if spot <= 0:
        spot = 25000.0 if sym == "NIFTY" else 82000.0
    strike = int(round(spot / float(step)) * step)
    ce = get_option_ltp(sym, strike, "CE", bypass_cache=True)
    pe = get_option_ltp(sym, strike, "PE", bypass_cache=True)
    print(f"4. Option Chain  : {sym} {strike} CE -> {ce}")
    print(f"                   {sym} {strike} PE -> {pe}")

    tg = load_telegram_config()
    print(f"5. Telegram      : enabled={tg.get('enabled')} chat_id={bool(tg.get('chat_id'))}")
    if send_tg:
        notify_system("Pipeline Test Ping", f"{sym} spot={spot:.2f} | {strike}CE={((ce or {}).get('ltp'))}", level="INFO")
        print("   Sent test Telegram notification.")

    return bool(tok.get("valid") and client and ce and pe)


def run_live_roundtrip(symbol: str = "NIFTY", opt_type: str = "CE", hold_sec: float = 2.0) -> None:
    from broker_kotak import get_kotak_client, place_kotak_order
    from kotak_ws import get_ws_index_quotes
    from option_pricing import get_live_option_ltp as get_option_ltp
    from telegram_notifier import notify_system

    sym = symbol.strip().upper()
    step = 100 if sym == "SENSEX" else 50
    lot_size = 20 if sym == "SENSEX" else 65
    ex_seg = "bse_fo" if sym == "SENSEX" else "nse_fo"
    product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"

    client = get_kotak_client()
    if not client:
        raise RuntimeError("Kotak client unavailable — authenticate first.")

    ws_q = get_ws_index_quotes()
    spot = float((ws_q.get(sym.lower()) or {}).get("ltp") or 0.0)
    if spot <= 0:
        q_idx = client.quotes([{"instrument_token": "SENSEX" if sym == "SENSEX" else "Nifty 50", "exchange_segment": "bse_cm" if sym == "SENSEX" else "nse_cm"}])
        if isinstance(q_idx, list) and q_idx:
            spot = float(q_idx[0].get("ltp") or 0.0)
    if spot <= 0:
        raise RuntimeError(f"Could not resolve live spot for {sym}.")

    strike = int(round(spot / float(step)) * step)
    q = get_option_ltp(sym, strike, opt_type, bypass_cache=True)
    opt_sym = str((q or {}).get("symbol") or "")
    ltp = float((q or {}).get("ltp") or 0.0)
    if not opt_sym or " " in opt_sym:
        raise RuntimeError(f"Could not resolve real contract symbol for {sym} {strike} {opt_type}: {q}")

    print(f"Placing REAL 1-lot BUY: {opt_sym} qty={lot_size} @ ~₹{ltp:.2f} (product={product}, seg={ex_seg})")
    buy_oid, buy_px = place_kotak_order(symbol=opt_sym, qty=lot_size, side=1, product=product, exchange_segment=ex_seg)
    print(f"  BUY placed -> order_id={buy_oid} fill_px=₹{buy_px:.2f}")
    notify_system("TEST BUY", f"{opt_sym} qty={lot_size} @ ₹{buy_px:.2f} (oid={buy_oid})", level="OK")

    time.sleep(max(0.5, hold_sec))

    print(f"Placing REAL 1-lot SELL: {opt_sym} qty={lot_size}")
    sell_oid, sell_px = place_kotak_order(symbol=opt_sym, qty=lot_size, side=-1, product=product, exchange_segment=ex_seg)
    pnl = round((sell_px - buy_px) * lot_size, 2) if (buy_px > 0 and sell_px > 0) else 0.0
    print(f"  SELL placed -> order_id={sell_oid} fill_px=₹{sell_px:.2f} | est P&L ₹{pnl:+,.2f}")
    notify_system("TEST SELL", f"{opt_sym} qty={lot_size} @ ₹{sell_px:.2f} | P&L ₹{pnl:+,.2f}", level="OK")


def run_sim_midpoint(symbol: str = "NIFTY", live_order: bool = False) -> None:
    import kotak_ws
    import midpoint_runner
    from broker_kotak import place_kotak_order
    from option_pricing import get_live_option_ltp as get_option_ltp
    from telegram_notifier import notify_system

    sym = symbol.strip().upper()
    lot_size = 20 if sym == "SENSEX" else 65
    cur_day = datetime.now(IST).strftime("%Y-%m-%d")
    base = 25590.0 if sym == "NIFTY" else 84500.0

    with tempfile.TemporaryDirectory() as td:
        live_dir = Path(td)
        csv_path = live_dir / f"{sym.lower()}_1min_{cur_day}.csv"
        stop_file = live_dir / "STOP"
        stop_ev = threading.Event()
        orders = []
        tel: dict = {}
        eng: dict = {}

        bars = [
            (f"{cur_day} 09:15:00", base, base + 10.0, base - 40.0, base - 16.0, 1000),
            (f"{cur_day} 09:16:00", base - 16.0, base - 1.0, base - 38.0, base - 3.5, 1000),
            (f"{cur_day} 09:17:00", base - 4.5, base + 8.5, base - 20.0, base - 1.0, 1000),
            (f"{cur_day} 09:18:00", base - 1.0, base + 10.0, base - 1.5, base + 5.0, 1000),
        ]
        pd.DataFrame(bars, columns=["timestamp", "open", "high", "low", "close", "volume"]).to_csv(csv_path, index=False)

        def _place(**kw):
            orders.append(kw)
            if live_order:
                return place_kotak_order(**kw)
            return ("SIM_OID", 150.0 if kw["side"] == 1 else 175.0)

        t = threading.Thread(
            target=midpoint_runner.run_midpoint_loop,
            kwargs=dict(
                live_dir=live_dir,
                stop_event=stop_ev,
                stop_file=stop_file,
                is_live_fn=lambda: True,
                is_risk_locked_fn=lambda: False,
                is_realtime_bar_fn=lambda hm: True,
                get_option_ltp_fn=get_option_ltp,
                place_order_fn=_place,
                log_order_fn=lambda *a, **kw: print("  LOG_ORDER:", a, kw),
                notify_fn=lambda title, msg, level="INFO": (print(f"  NOTIFY [{level}] {title}: {msg}"), notify_system(title, msg, level=level) if live_order else None),
                telemetry_dict=tel,
                engines_dict=eng,
                symbol=sym,
                lot_size=lot_size,
                strike_step=100 if sym == "SENSEX" else 50,
            ),
            daemon=True,
        )
        t.start()
        time.sleep(1.2)
        tok_name = "SENSEX" if sym == "SENSEX" else "Nifty 50"
        kotak_ws._handle_market_message(SimpleNamespace(instrument_token=tok_name, last_traded_price=base + 56.0))
        time.sleep(0.5)
        kotak_ws._handle_market_message(SimpleNamespace(instrument_token=tok_name, last_traded_price=base + 51.0))
        time.sleep(0.6)
        stop_ev.set()
        t.join(timeout=2)
        print(f"Sim Midpoint finished (live_order={live_order}) -> orders={orders}")


def main() -> None:
    p = argparse.ArgumentParser(description="Test live execution_engine pipeline & Kotak order roundtrip.")
    p.add_argument("--symbol", default="NIFTY", choices=["NIFTY", "SENSEX"])
    p.add_argument("--telegram", action="store_true", help="Send a test Telegram message")
    p.add_argument("--roundtrip", action="store_true", help="Place a REAL 1-lot BUY then SELL on Kotak")
    p.add_argument("--opt-type", default="CE", choices=["CE", "PE"])
    p.add_argument("--hold-sec", type=float, default=2.0)
    p.add_argument("--sim-midpoint", action="store_true", help="Simulate midpoint entry + WS trail exit")
    p.add_argument("--live-order", action="store_true", help="Used with --sim-midpoint to send real Kotak orders")
    args = p.parse_args()

    if args.roundtrip:
        run_live_roundtrip(args.symbol, args.opt_type, args.hold_sec)
    elif args.sim_midpoint:
        run_sim_midpoint(args.symbol, live_order=args.live_order)
    else:
        ok = check_pipeline(args.symbol, send_tg=args.telegram)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
