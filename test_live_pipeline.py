"""Real-Market Engine Roundtrip & Health Test Utility for execution_engine.

Runs independently of strategy setups: resolves real spot & option contracts,
places a real quick 1-lot BUY -> SELL through Kotak Neo, logs to live_orders_<today>.csv,
and sends Telegram alerts.

Usage:
  python test_live_pipeline.py                        # Read-only health & real option quote check
  python test_live_pipeline.py --telegram             # Also send a test Telegram ping
  python test_live_pipeline.py --roundtrip            # Real 1-lot NIFTY ATM CE BUY -> wait 2s -> SELL
  python test_live_pipeline.py --roundtrip --opt-type PE --hold-sec 3
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IST = timezone(timedelta(hours=5, minutes=30))
LIVE_DIR = ROOT / "data" / "live"


def _append_live_order(
    action: str,
    symbol: str,
    qty: int,
    order_id: str,
    signal_price: float,
    fill_price: float,
    latency_ms: float,
    reason: str,
    pnl_rs: float = 0.0,
    status: str = "FILLED",
) -> None:
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(IST).strftime("%Y-%m-%d")
    path = LIVE_DIR / f"live_orders_{today}.csv"
    is_new = not path.exists()
    slippage = round((fill_price - signal_price) if action == "BUY" else (signal_price - fill_price), 2) if (fill_price > 0 and signal_price > 0) else 0.0
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow([
                "timestamp", "action", "symbol", "qty", "order_id",
                "signal_price", "fill_price", "slippage", "latency_ms",
                "status", "reason", "mode", "pnl_rs",
            ])
        w.writerow([
            datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
            action, symbol, qty, order_id,
            round(signal_price, 2), round(fill_price, 2), slippage, round(latency_ms, 1),
            status, reason, "LIVE_TEST", round(pnl_rs, 2),
        ])


def _resolve_live_spot(sym: str, client) -> float:
    from kotak_ws import get_ws_index_quotes

    ws_q = get_ws_index_quotes()
    spot = float((ws_q.get(sym.lower()) or {}).get("ltp") or 0.0)
    if spot > 0:
        return spot
    today = datetime.now(IST).strftime("%Y-%m-%d")
    qf = LIVE_DIR / f"quotes_{today}.json"
    if qf.exists():
        try:
            qdata = json.loads(qf.read_text(encoding="utf-8"))
            spot = float((qdata.get(sym.lower()) or {}).get("ltp") or 0.0)
            if spot > 0:
                return spot
        except Exception:
            pass
    q_idx = client.quotes([{
        "instrument_token": "SENSEX" if sym == "SENSEX" else "Nifty 50",
        "exchange_segment": "bse_cm" if sym == "SENSEX" else "nse_cm",
    }])
    if isinstance(q_idx, list) and q_idx:
        return float(q_idx[0].get("ltp") or 0.0)
    return 0.0


def check_pipeline(symbol: str = "NIFTY", send_tg: bool = False) -> bool:
    from broker_kotak import get_kotak_client, kotak_token_status
    from kotak_ws import get_ws_index_quotes, get_ws_status
    from option_pricing import get_live_option_ltp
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

    spot = _resolve_live_spot(sym, client) if client else 0.0
    csv_path = LIVE_DIR / f"{sym.lower()}_1min_{today}.csv"
    if csv_path.exists():
        df = pd.read_csv(csv_path)
        last_ts = df["timestamp"].iloc[-1] if not df.empty else "EMPTY"
        print(f"3. Live 1m CSV   : {csv_path.name} rows={len(df)} last={last_ts} spot={spot:.2f}")
    else:
        print(f"3. Live 1m CSV   : {csv_path.name} not created yet (spot={spot:.2f})")

    if spot > 0:
        strike = int(round(spot / float(step)) * step)
        ce = get_live_option_ltp(sym, strike, "CE", bypass_cache=True)
        pe = get_live_option_ltp(sym, strike, "PE", bypass_cache=True)
        print(f"4. Option Chain  : {sym} {strike} CE -> {ce}")
        print(f"                   {sym} {strike} PE -> {pe}")
    else:
        ce = pe = None
        print("4. Option Chain  : skipped (live spot unavailable)")

    tg = load_telegram_config()
    print(f"5. Telegram      : enabled={tg.get('enabled')} chat_id={bool(tg.get('chat_id'))}")
    if send_tg:
        notify_system("Pipeline Test Ping", f"{sym} spot={spot:.2f} | CE={((ce or {}).get('ltp'))}", level="INFO")
        print("   Sent test Telegram notification.")

    return bool(tok.get("valid") and client and ce and pe)


def run_live_roundtrip(symbol: str = "NIFTY", opt_type: str = "CE", hold_sec: float = 2.0) -> None:
    from broker_kotak import get_kotak_client, place_kotak_order
    from option_pricing import get_live_option_ltp
    from telegram_notifier import notify_system

    sym = symbol.strip().upper()
    step = 100 if sym == "SENSEX" else 50
    lot_size = 20 if sym == "SENSEX" else 65
    ex_seg = "bse_fo" if sym == "SENSEX" else "nse_fo"
    product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"

    client = get_kotak_client()
    if not client:
        raise RuntimeError("Kotak client unavailable — authenticate first.")

    spot = _resolve_live_spot(sym, client)
    if spot <= 0:
        raise RuntimeError(f"Could not resolve live spot for {sym}.")

    strike = int(round(spot / float(step)) * step)
    q = get_live_option_ltp(sym, strike, opt_type, bypass_cache=True)
    opt_sym = str((q or {}).get("symbol") or "")
    sig_ltp = float((q or {}).get("ltp") or 0.0)
    if not opt_sym or " " in opt_sym or sig_ltp <= 0:
        raise RuntimeError(f"Could not resolve real contract & LTP for {sym} {strike} {opt_type}: {q}")

    print(f"Spot={spot:.2f} -> Resolved {opt_sym} @ ₹{sig_ltp:.2f} | Placing REAL 1-lot BUY (qty={lot_size}, {product})...")
    t0 = time.perf_counter()
    buy_oid, buy_px = place_kotak_order(symbol=opt_sym, qty=lot_size, side=1, product=product, exchange_segment=ex_seg)
    buy_ms = (time.perf_counter() - t0) * 1000.0
    if buy_px <= 0:
        buy_px = sig_ltp
    _append_live_order("BUY", opt_sym, lot_size, buy_oid, sig_ltp, buy_px, buy_ms, "ENGINE_TEST_ROUNDTRIP")
    print(f"  BUY FILLED -> oid={buy_oid} fill=₹{buy_px:.2f} ({buy_ms:.0f}ms)")
    notify_system("ENGINE TEST BUY", f"{opt_sym} qty={lot_size} @ ₹{buy_px:.2f} | Spot {spot:.2f} (oid={buy_oid})", level="OK")

    time.sleep(max(0.5, hold_sec))

    q_ex = get_live_option_ltp(sym, strike, opt_type, bypass_cache=True)
    ex_sig_ltp = float((q_ex or {}).get("ltp") or buy_px)
    print(f"Placing REAL 1-lot SELL: {opt_sym} qty={lot_size} (LTP ₹{ex_sig_ltp:.2f})...")
    t1 = time.perf_counter()
    sell_oid, sell_px = place_kotak_order(symbol=opt_sym, qty=lot_size, side=-1, product=product, exchange_segment=ex_seg)
    sell_ms = (time.perf_counter() - t1) * 1000.0
    if sell_px <= 0:
        sell_px = ex_sig_ltp
    pnl_rs = round((sell_px - buy_px) * lot_size, 2)
    _append_live_order("SELL", opt_sym, lot_size, sell_oid, ex_sig_ltp, sell_px, sell_ms, "ENGINE_TEST_ROUNDTRIP", pnl_rs=pnl_rs)
    print(f"  SELL FILLED -> oid={sell_oid} fill=₹{sell_px:.2f} ({sell_ms:.0f}ms) | Real P&L ₹{pnl_rs:+,.2f}")
    notify_system("ENGINE TEST SELL", f"{opt_sym} qty={lot_size} @ ₹{sell_px:.2f} | Real P&L ₹{pnl_rs:+,.2f} (oid={sell_oid})", level="OK" if pnl_rs >= 0 else "WARN")


def main() -> None:
    p = argparse.ArgumentParser(description="Real-market engine roundtrip & health test utility.")
    p.add_argument("--symbol", default="NIFTY", choices=["NIFTY", "SENSEX"])
    p.add_argument("--telegram", action="store_true", help="Send a test Telegram message")
    p.add_argument("--roundtrip", action="store_true", help="Place a REAL 1-lot BUY then SELL on Kotak")
    p.add_argument("--opt-type", default="CE", choices=["CE", "PE"])
    p.add_argument("--hold-sec", type=float, default=2.0)
    args = p.parse_args()

    if args.roundtrip:
        run_live_roundtrip(args.symbol, args.opt_type, args.hold_sec)
    else:
        ok = check_pipeline(args.symbol, send_tg=args.telegram)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
