"""Lightweight Single-User Web Control Panel.

Zero external dependencies (uses Python stdlib http.server).
Protected by WEB_PANEL_PIN in .env.
Allows the user to:
- View live Kotak session, margin, MTM P&L, open positions & today's trades
- Toggle TRADING_MODE (paper/live), lots, product, max daily loss, and strategy flags
- Update Kotak Neo & Telegram credentials
- Trigger Pause, Resume, Refresh Login, Test Telegram, and Emergency Square-Off
"""

from __future__ import annotations

import copy
import csv
import hmac
import json
import logging
import os
import tempfile
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from broker_kotak import (
    available_kotak_funds,
    cancel_kotak_order,
    get_kotak_client,
    kotak_login,
    kotak_token_status,
    modify_kotak_sl_order,
    modify_kotak_target_order,
    place_kotak_order,
    place_kotak_sl_order,
    place_kotak_target_order,
    reset_kotak_session,
)
from option_pricing import _get_or_search_scrip, get_live_option_ltp, get_live_option_pair_ltp
import requests
from risk_guardian import (
    _get_today_opening_balance,
    fetch_kotak_mtm_and_positions,
    get_guardian_config,
    get_max_allowed_lots,
    is_market_hours,
    is_risk_locked,
    square_off_all_kotak_positions,
    validate_order_risk,
)
from telegram_notifier import (
    is_configured,
    notify_system,
    notify_trade_entry,
    notify_trade_exit,
    send_telegram_message,
)

logger = logging.getLogger("web_panel")

ROOT = Path(__file__).resolve().parent
WEB_DIST = ROOT / "web" / "dist"
ENV_PATH = ROOT / ".env"
PORTFOLIO_PATH = ROOT / "portfolio_config.json"
DATA_PORTFOLIO_PATH = ROOT / "data" / "portfolio_config.json"


def _active_portfolio_path() -> Path:
    return DATA_PORTFOLIO_PATH if DATA_PORTFOLIO_PATH.exists() else PORTFOLIO_PATH
STOP_FILE = ROOT / "STOP_TRADING"
IST = timezone(timedelta(hours=5, minutes=30))

_ENV_SAFE_KEYS = (
    "TRADING_MODE",
    "TRADING_LOTS",
    "MIDPOINT_LOTS",
    "MIDPOINT_SENSEX_LOTS",
    "MAX_DAILY_LOSS",
    "PER_TRADE_AUTO_CUT",
    "PER_TRADE_LOSS_LIMIT",
    "PER_TRADE_LOSS_PCT",
    "PER_TRADE_TARGET_AUTO",
    "PER_TRADE_TARGET_LIMIT",
    "PER_TRADE_TARGET_PCT",
    "ACCOUNT_CAPITAL",
    "STRIKE_MODE",
    "SENSEX_STRIKE_MODE",
    "NIFTY_STRIKE_MODE",
    "EXPIRY_MODE",
    "ROLLOVER_DTE",
    "SIZING_MODE",
    "CAPITAL_PER_LOT",
    "MAX_LOTS_CAP",
    "LOT_CAP_ENABLED",
    "RISK_GUARDIAN_ENABLED",
    "RISK_GUARDIAN_AUTO_CLOSE",
    "NO_MANUAL_TRADES",
    "ENABLE_EMA200_RETEST_ADDON",
    "EMA200_RETEST_WICK_SL",
    "EMA200_RETEST_SIDE",
    "EMA200_RETEST_CUTOFF",
    "EXPIRY_LOTS",
    "EXPIRY_INSTRUMENTS",
    "EXPIRY_STRIKE_MODE",
    "EXPIRY_NIFTY_TARGET_PTS",
    "EXPIRY_SIDE_FILTER",
    "EXPIRY_MAX_ENTRY_PREMIUM",
    "EXPIRY_SENSEX_TARGET_PTS",
)
_ENGINES_REF: dict = {}
_TELEMETRY_REF: dict = {}
_DUAL_REF: dict = {}
_BROKER_CACHE: dict = {"ts": 0.0, "funds": {"ok": False}, "mtm": 0.0, "positions": [], "orders": [], "broker_trades": []}
_SCALP_MONITORS: dict[str, dict] = {}


def _record_scalp_order_csv(
    action: str,
    symbol: str,
    qty: int,
    order_id: str,
    fill_price: float,
    reason: str,
    status: str = "FILLED",
) -> None:
    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    live_dir = ROOT / "data" / "live"
    live_dir.mkdir(parents=True, exist_ok=True)
    path = live_dir / f"live_orders_{today_s}.csv"
    is_new = not path.exists()
    try:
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
                action,
                symbol,
                qty,
                order_id,
                round(fill_price, 2),
                round(fill_price, 2),
                0.0,
                0.0,
                status,
                reason,
                "MANUAL_SCALP",
                0.0,
            ])
    except Exception as exc:
        logger.warning(f"Failed to record scalp order CSV: {exc}")


def _notify_scalp_exit(
    sym: str,
    qty: int,
    is_long: bool,
    fill_px: float,
    entry_px: float,
    exit_reason: str,
    order_id: str,
) -> None:
    """Send a manual scalp exit notification using the main engine's format."""
    if not is_configured():
        return
    u = sym.upper()
    idx = "SENSEX" if u.startswith("SENSEX") else ("NIFTY" if u.startswith("NIFTY") else sym)
    lot_sz = 20 if idx == "SENSEX" else (65 if idx == "NIFTY" else 1)
    lots = max(1, abs(qty) // lot_sz)
    side = "CALL" if u.endswith("CE") else ("PUT" if u.endswith("PE") else ("LONG" if is_long else "SHORT"))
    opt_pnl_pts = ((fill_px - entry_px) if is_long else (entry_px - fill_px)) if (fill_px > 0 and entry_px > 0) else None
    pnl_rupees = (opt_pnl_pts * abs(qty)) if opt_pnl_pts is not None else 0.0
    notify_trade_exit(
        symbol=idx,
        side=side,
        option_str=sym,
        pnl_pts=None,
        option_pnl_pts=opt_pnl_pts,
        pnl_rupees=pnl_rupees,
        exit_reason=exit_reason,
        exit_price=None,
        exit_time=datetime.now(IST).strftime("%H:%M:%S"),
        total_lots=lots,
        qty=abs(qty),
        order_id=order_id or None,
        mode="LIVE",
        option_exit_price=fill_px if fill_px > 0 else None,
        strategy="Manual Scalp",
    )


def _scalp_sl_tp_watcher_loop(stop_event: Optional[threading.Event] = None) -> None:
    """Monitor manual scalp open positions for auto SL/TP exits."""
    while not (stop_event and stop_event.is_set()):
        try:
            if _SCALP_MONITORS:
                _, positions = fetch_kotak_mtm_and_positions()
                pos_map = {p.get("symbol"): p for p in positions if int(p.get("net_qty", 0) or 0) != 0}
                for sym, mon in list(_SCALP_MONITORS.items()):
                    pos = pos_map.get(sym)
                    if not pos:
                        _SCALP_MONITORS.pop(sym, None)
                        continue
                    ltp = float(pos.get("ltp") or 0.0)
                    entry_px = float(mon.get("entry_px") or pos.get("avg_price") or 0.0)
                    sl_pts = float(mon.get("sl_pts") or 0.0)
                    tp_pts = float(mon.get("tp_pts") or 0.0)
                    if ltp <= 0 or entry_px <= 0:
                        continue
                    net_qty = int(pos.get("net_qty") or 0)
                    is_long = net_qty > 0
                    peak_px = float(mon.get("peak_px") or entry_px)
                    if is_long and ltp > peak_px:
                        peak_px = ltp
                        mon["peak_px"] = peak_px
                    elif not is_long and ltp < peak_px:
                        peak_px = ltp
                        mon["peak_px"] = peak_px

                    is_sensex = sym.upper().startswith("SENSEX")
                    be_trig, be_lock = (25.0, 3.0) if is_sensex else (10.0, 1.5)
                    p1_trig, p1_lock = (45.0, 20.0) if is_sensex else (18.0, 8.0)

                    eff_sl = 0.0
                    if sl_pts > 0 and is_long:
                        mfe = peak_px - entry_px
                        eff_sl = peak_px - sl_pts
                        if mfe >= p1_trig:
                            eff_sl = max(eff_sl, entry_px + p1_lock)
                        elif mfe >= be_trig:
                            eff_sl = max(eff_sl, entry_px + be_lock)
                        last_sl_px = float(mon.get("last_sl_px") or (entry_px - sl_pts))
                        if mon.get("sl_order_id") and (eff_sl - last_sl_px >= 1.0):
                            if modify_kotak_sl_order(mon["sl_order_id"], abs(net_qty), eff_sl):
                                mon["last_sl_px"] = eff_sl

                    trail_diff = (ltp - peak_px) if is_long else (peak_px - ltp)
                    entry_diff = (ltp - entry_px) if is_long else (entry_px - ltp)
                    exit_reason = ""
                    if sl_pts > 0 and is_long and eff_sl > 0 and ltp <= eff_sl:
                        exit_reason = f"SCALP_TL_HIT (SL ₹{eff_sl:.2f} | Peak ₹{peak_px:.2f})"
                    elif sl_pts > 0 and not is_long and trail_diff <= -sl_pts:
                        exit_reason = f"SCALP_TL_HIT (-{sl_pts:.1f}pts from peak {peak_px:.2f})"
                    elif tp_pts > 0 and entry_diff >= tp_pts:
                        exit_reason = f"SCALP_TP_HIT (+{tp_pts:.1f}pts)"
                    if exit_reason:
                        side = -1 if is_long else 1
                        try:
                            if mon.get("sl_order_id"):
                                cancel_kotak_order(mon["sl_order_id"])
                            if mon.get("tp_order_id"):
                                cancel_kotak_order(mon["tp_order_id"])
                            oid, fill_px = place_kotak_order(
                                symbol=sym,
                                qty=abs(net_qty),
                                side=side,
                                product=str(mon.get("product", "NRML")),
                                exchange_segment=mon.get("exchange_segment") or None,
                            )
                            _record_scalp_order_csv("SELL" if side == -1 else "BUY", sym, abs(net_qty), oid, fill_px, exit_reason)
                            _SCALP_MONITORS.pop(sym, None)
                            _BROKER_CACHE["ts"] = 0.0
                            logger.info(f"[SCALP] {exit_reason} -> Exited {sym} @ ₹{fill_px:.2f} (Order {oid})")
                            _notify_scalp_exit(sym, abs(net_qty), is_long, fill_px, entry_px, exit_reason, oid)
                        except Exception as exc:
                            logger.error(f"[SCALP] Auto-exit failed for {sym}: {exc}")
        except Exception:
            pass
        time.sleep(1.5)


_EXPIRY_CACHE: dict[str, tuple[float, list[str]]] = {}


def _get_available_expiries(symbol: str, atm_strike: Optional[int] = None, allow_rest: bool = True) -> list[str]:
    sym = symbol.strip().upper()
    now_ts = time.time()
    cached = _EXPIRY_CACHE.get(sym)
    if cached and (now_ts - cached[0] < 3600.0):
        return cached[1]

    now_ist = datetime.now(IST)
    min_date = now_ist.date() + timedelta(days=1) if (now_ist.hour > 15 or (now_ist.hour == 15 and now_ist.minute >= 30)) else now_ist.date()
    expiries: set[datetime] = set()
    tok = kotak_token_status(auto_login=False) if allow_rest else {"valid": False}
    client = get_kotak_client() if (allow_rest and tok.get("valid")) else None
    if client:
        try:
            exch_seg = "bse_fo" if sym == "SENSEX" else "nse_fo"
            kwargs: dict[str, str] = {"exchange_segment": exch_seg, "symbol": sym, "option_type": "CE"}
            if atm_strike:
                kwargs["strike_price"] = str(int(atm_strike))
            res = client.search_scrip(**kwargs)
            if not isinstance(res, list) and atm_strike:
                res = client.search_scrip(exchange_segment=exch_seg, symbol=sym, option_type="CE")
            if isinstance(res, list):
                for item in res:
                    if str(item.get("pSymbolName", "")).upper() != sym:
                        continue
                    trd_sym = str(item.get("pTrdSymbol", "")).upper()
                    if trd_sym and not trd_sym.startswith(sym):
                        continue
                    exp_str = item.get("pExpiryDate")
                    try:
                        exp_dt = datetime.strptime(str(exp_str), "%d%b%Y")
                        if exp_dt.date() >= min_date:
                            expiries.add(exp_dt)
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug(f"Expiry search failed for {sym}: {exc}")

    if expiries:
        sorted_exp = [dt.strftime("%Y-%m-%d") for dt in sorted(expiries)[:6]]
        _EXPIRY_CACHE[sym] = (now_ts, sorted_exp)
        return sorted_exp

    # Fallback: next 4 weekly expiries (Tuesday for NIFTY, Thursday for SENSEX)
    today_d = now_ist.date()
    target_wd = 1 if sym == "NIFTY" else 3
    days_ahead = (target_wd - today_d.weekday()) % 7
    if days_ahead == 0 and min_date > today_d:
        days_ahead = 7
    base = today_d + timedelta(days=days_ahead)
    return [(base + timedelta(days=7 * i)).strftime("%Y-%m-%d") for i in range(4)]


_DAY_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_MANUAL_QUOTE_CACHE: dict[tuple[str, int, str], tuple[float, dict]] = {}
_QUOTE_HTTP_POOL = None


def _get_quote_http_pool():
    global _QUOTE_HTTP_POOL
    if _QUOTE_HTTP_POOL is None:
        import concurrent.futures
        _QUOTE_HTTP_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="quote_http")
    return _QUOTE_HTTP_POOL


_DAY_SEED_EMA_CACHE: dict[tuple[str, str], Optional[float]] = {}


def _get_prior_ema200_seed(fn: str, day: str, max_days: int = 5) -> Optional[float]:
    key = (fn, day)
    if key in _DAY_SEED_EMA_CACHE:
        return _DAY_SEED_EMA_CACHE[key]
    ema: Optional[float] = None
    try:
        live_dir = ROOT / "data" / "live"
        prior = sorted(p for p in live_dir.glob(f"{fn}_*.csv") if p.stem.split("_")[-1] < day)[-max_days:]
        k = 2.0 / 201.0
        for fp in prior:
            try:
                with fp.open("r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        val = row.get("close") or row.get("Close")
                        if val is not None and str(val).strip() != "":
                            px = float(val)
                            ema = px if ema is None else (px * k + ema * (1.0 - k))
            except Exception:
                continue
    except Exception:
        pass
    if ema is not None:
        _DAY_SEED_EMA_CACHE[key] = ema
    return ema


def _read_day_candles(symbol: str, date_str: str) -> dict:
    """Return 1m OHLC candles for NIFTY/SENSEX from data/live CSV matching live.tsx / candle-chart.tsx."""
    sym = symbol.strip().upper()
    day = date_str.strip() or datetime.now(IST).strftime("%Y-%m-%d")
    now_ts = time.time()
    cached = _DAY_CACHE.get((sym, day))
    if cached and (now_ts - cached[0]) < 2.0:
        return cached[1]

    fn = "sensex_1min" if sym == "SENSEX" else "nifty_1min"
    p = ROOT / "data" / "live" / f"{fn}_{day}.csv"
    candles = []
    setup = {}
    if p.exists():
        try:
            with p.open("r", encoding="utf-8") as f:
                ema = _get_prior_ema200_seed(fn, day)
                k = 2.0 / (200.0 + 1.0)
                for row in csv.DictReader(f):
                    t_raw = str(row.get("timestamp") or row.get("Timestamp") or "").strip()
                    if len(t_raw) >= 16 and t_raw[10] in (" ", "T"):
                        hhmm = t_raw[11:16]
                    else:
                        hhmm = t_raw[:5]
                    c_px = float(row.get("close") or row.get("Close") or 0.0)
                    o_px = float(row.get("open") or row.get("Open") or 0.0)
                    h_px = float(row.get("high") or row.get("High") or 0.0)
                    l_px = float(row.get("low") or row.get("Low") or 0.0)
                    if sym == "NIFTY" and not (5000.0 <= c_px <= 60000.0):
                        continue
                    if sym == "SENSEX" and not (20000.0 <= c_px <= 200000.0):
                        continue
                    if l_px <= 0 or h_px / max(1.0, l_px) > 1.05:
                        continue
                    ema = c_px if ema is None else (c_px * k + ema * (1.0 - k))
                    candles.append({
                        "time": hhmm,
                        "open": o_px,
                        "high": h_px,
                        "low": l_px,
                        "close": c_px,
                        "volume": 0.0,
                        "ema200": round(ema, 2),
                    })
                or_bars = [c for c in candles if "09:15" <= c["time"] < "09:30"]
                if or_bars:
                    rh0 = or_bars[0]["high"]
                    rl0 = or_bars[0]["low"]
                    mid0 = round((rh0 + rl0) / 2.0, 2)
                    buf0 = 15.0 if sym == "SENSEX" else 5.0
                    fixed_at = or_bars[0]["time"]
                    try:
                        from midpoint_runner import step_midpoint_state
                        mp_bars = [
                            {"hm": c["time"], "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]}
                            for c in candles
                            if c["time"] >= "09:15"
                        ]
                        st = step_midpoint_state(mp_bars, symbol=sym, scale=3.0 if sym == "SENSEX" else 1.0)
                        sig0 = None
                        if st.get("closed"):
                            sig0 = st["closed"][0][0]
                        elif st.get("open"):
                            sig0 = st["open"]
                        elif st.get("armed"):
                            sig0 = st["armed"]
                        if sig0 and sig0.get("midpoint") is not None:
                            rh0 = float(sig0.get("range_high") or rh0)
                            rl0 = float(sig0.get("range_low") or rl0)
                            mid0 = round(float(sig0["midpoint"]), 2)
                            fixed_at = str(sig0.get("range_fixed_at") or sig0.get("hm") or fixed_at)
                    except Exception:
                        pass
                    setup = {
                        "or_high": max(c["high"] for c in or_bars),
                        "or_low": min(c["low"] for c in or_bars),
                        "range_high": rh0,
                        "range_low": rl0,
                        "mid": mid0,
                        "buffer": buf0,
                        "range_fixed_at": fixed_at,
                    }
        except Exception as exc:
            logger.debug(f"Failed reading {p}: {exc}")

    day_trades = []
    for tr in _read_today_trades():
        tr_sym = str(tr.get("symbol", "")).upper()
        tr_date = str(tr.get("date", "")).strip()
        if tr_date == day and (sym in tr_sym or (sym == "NIFTY" and not tr_sym)):
            day_trades.append({
                "entry": str(tr.get("entry_time", ""))[:5],
                "exit": str(tr.get("exit_time", ""))[:5],
                "side": str(tr.get("side", "LONG")).upper(),
                "entry_price": float(tr.get("entry_price") or 0.0),
                "exit_price": float(tr.get("exit_price") or 0.0),
                "pnl": float(tr.get("pnl_points") or 0.0),
                "pnl_rs": float(tr.get("real_pnl_rs") or tr.get("pnl_rs") or 0.0),
                "reason": str(tr.get("exit_reason") or ""),
                "option": str(tr.get("option_symbol") or tr.get("option") or ""),
            })

    res = {
        "symbol": sym,
        "date": day,
        "candles": candles,
        "setup": setup,
        "trades": day_trades,
        "boxes": [],
        "signals": [],
        "vix": _get_latest_market_quotes().get("vix_chg"),
    }
    _DAY_CACHE[(sym, day)] = (now_ts, res)
    return res


def _update_env_file(updates: dict[str, str]) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    remaining = {str(k): str(v) for k, v in updates.items()}
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in remaining:
                val = remaining.pop(k)
                new_lines.append(f"{k}={val}")
                os.environ[k] = val
                continue
        new_lines.append(line)
    for k, val in remaining.items():
        new_lines.append(f"{k}={val}")
        os.environ[k] = val
    ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _build_health_checks(tok: dict, locked: bool) -> list[dict]:
    alive_threads = {t.name for t in threading.enumerate() if t.is_alive()}
    today_s = datetime.now(IST).strftime("%Y-%m-%d")

    # 1. Kotak Credentials & Session
    neo_keys = ("NEO_CONSUMER_KEY", "NEO_MOBILE_NUMBER", "NEO_UCC", "NEO_MPIN", "NEO_TOTP_SECRET")
    missing_neo = [k for k in neo_keys if not os.getenv(k, "").strip()]
    if missing_neo:
        kotak_chk = {"name": "Broker Auth", "status": "err", "detail": f"Missing: {', '.join(missing_neo)}"}
    elif not tok.get("valid"):
        kotak_chk = {"name": "Broker Auth", "status": "warn", "detail": str(tok.get("reason") or "Session expired")}
    else:
        kotak_chk = {"name": "Broker Auth", "status": "ok", "detail": f"Active ({tok.get('ucc', '')})"}

    # 1b. Orders & WebSocket Feed Modules
    sfeed_up = False
    ofeed_up = False
    try:
        import kotak_ws as _kws
        sfeed_up = bool(getattr(_kws, "is_sfeed_connected", lambda: False)())
        ofeed_up = bool(getattr(_kws, "is_order_feed_connected", lambda: False)())
    except Exception:
        pass
    ws_ok = sfeed_up and ofeed_up
    ws_chk = {
        "name": "Orders & Feed Modules",
        "status": "ok" if ws_ok else ("warn" if (sfeed_up or ofeed_up or tok.get("valid")) else "err"),
        "detail": f"PriceWS={'UP' if sfeed_up else 'DOWN'} · OrderWS={'UP' if ofeed_up else 'DOWN'}",
    }

    # 2. Live Market Data Feed
    quotes_file = ROOT / "data" / "live" / f"quotes_{today_s}.json"
    nifty_csv = ROOT / "data" / "live" / f"nifty_1min_{today_s}.csv"
    sensex_csv = ROOT / "data" / "live" / f"sensex_1min_{today_s}.csv"
    feed_alive = "market-data" in alive_threads
    if not feed_alive:
        feed_chk = {"name": "Live Market Feed", "status": "err", "detail": "MarketDataStreamer thread stopped"}
    elif quotes_file.exists():
        try:
            q = json.loads(quotes_file.read_text(encoding="utf-8"))
            n_ltp = (q.get("nifty") or {}).get("ltp")
            s_ltp = (q.get("sensex") or {}).get("ltp")
            v_ltp = (q.get("vix") or {}).get("ltp")
            feed_chk = {"name": "Live Market Feed", "status": "ok", "detail": f"NIFTY {n_ltp or '—'} · SENSEX {s_ltp or '—'} · VIX {v_ltp or '—'}"}
        except Exception:
            feed_chk = {"name": "Live Market Feed", "status": "ok", "detail": "Streaming active"}
    else:
        has_csv = nifty_csv.exists() or sensex_csv.exists()
        feed_chk = {
            "name": "Live Market Feed",
            "status": "ok" if has_csv else "warn",
            "detail": "1m candles active" if has_csv else "Waiting for market hours (09:15 IST)",
        }

    # 3. Risk Guardian
    g_cfg = get_guardian_config()
    rg_alive = "risk-guardian" in alive_threads
    if not g_cfg["enabled"]:
        rg_chk = {"name": "Risk Guardian", "status": "warn", "detail": "Disabled in .env"}
    elif not rg_alive:
        rg_chk = {"name": "Risk Guardian", "status": "err", "detail": "Watcher thread stopped"}
    elif locked:
        rg_chk = {"name": "Risk Guardian", "status": "err", "detail": f"LOCKED (Loss limit ₹{g_cfg['daily_loss_limit']:,.0f} hit)"}
    else:
        rg_chk = {"name": "Risk Guardian", "status": "ok", "detail": f"Active · Limit ₹{g_cfg['daily_loss_limit']:,.0f}"}

    # 4. Strategy Loops
    n_up = "strategy-nifty" in alive_threads
    s_up = "strategy-sensex" in alive_threads
    if n_up and s_up:
        strat_chk = {"name": "Strategy Engines", "status": "ok", "detail": "NIFTY & SENSEX listening"}
    else:
        down = [x for x, ok in (("NIFTY", n_up), ("SENSEX", s_up)) if not ok]
        strat_chk = {"name": "Strategy Engines", "status": "err", "detail": f"Stopped: {', '.join(down)}"}

    # 5. Telegram Alerts & Bot
    tg_ok = is_configured()
    tg_bot_up = "telegram-bot" in alive_threads
    if not tg_ok:
        tg_chk = {"name": "Telegram Alerts", "status": "warn", "detail": "Token or Chat ID missing"}
    elif not tg_bot_up:
        tg_chk = {"name": "Telegram Alerts", "status": "warn", "detail": "Alerts OK · Bot poller offline"}
    else:
        tg_chk = {"name": "Telegram Alerts", "status": "ok", "detail": "Alerts & Bot connected"}

    # 6. Execution Config
    mode = os.getenv("TRADING_MODE", "paper").strip().upper()
    strike = os.getenv("STRIKE_MODE", "itm150").strip().upper()
    lots = os.getenv("TRADING_LOTS", "1").strip()
    cap = os.getenv("ACCOUNT_CAPITAL", "25000").strip()
    killed_now = STOP_FILE.exists()
    cfg_chk = {
        "name": "Execution Config",
        "status": "err" if killed_now else ("ok" if mode in ("PAPER", "LIVE") else "warn"),
        "detail": f"EMERGENCY KILLED (trading frozen) · {mode}" if killed_now else f"{mode} · {lots} Lot · {strike} · ₹{cap}",
    }

    # 7. Order Flow & Futures OI Stream
    of_up = "orderflow-paper" in alive_threads
    of_bars_dir = ROOT / "paper" / "orderflow"
    of_today_csv = of_bars_dir / f"bars_{today_s}.csv"
    of_latest_csv = of_today_csv if of_today_csv.exists() else (max(of_bars_dir.glob("bars_*.csv"), default=None) if of_bars_dir.exists() else None)
    if not of_up:
        of_chk = {"name": "Order Flow + OI Stream", "status": "err", "detail": "orderflow-paper thread stopped"}
    elif of_latest_csv is not None and of_latest_csv.exists():
        try:
            lines = of_latest_csv.read_text(encoding="utf-8", errors="ignore").splitlines()
            hdr = lines[0] if lines else ""
            has_oi = "OI" in hdr.split(",")
            nrows = max(0, len(lines) - 1)
            day_tag = of_latest_csv.stem.replace("bars_", "")
            is_today = (day_tag == today_s)
            of_chk = {
                "name": "Order Flow + OI Stream",
                "status": "ok" if (has_oi or not is_today) else "warn",
                "detail": f"{day_tag} · {nrows} bars · OI={'YES' if has_oi else 'waiting (09:15 Mon)'}",
            }
        except Exception:
            of_chk = {"name": "Order Flow + OI Stream", "status": "ok", "detail": "Thread active"}
    else:
        of_chk = {"name": "Order Flow + OI Stream", "status": "warn", "detail": "Thread active · no bars_*.csv yet"}

    # 8. Best 3 Order Flow Setups (locked config check)
    best3_ids = ("futures_box_cvd_bo", "futures_1m_sust_vwap_cvd_runner", "futures_pdh_pdl_absorption")
    try:
        _pc = json.loads((_active_portfolio_path()).read_text(encoding="utf-8")) if _active_portfolio_path().exists() else {}
    except Exception:
        _pc = {}
    _su = _pc.get("setups") or {}
    on_cnt = sum(1 for sid in best3_ids if _su.get(sid, True))
    best3_chk = {
        "name": "Best 3 Order Flow",
        "status": "ok" if on_cnt == 3 else "warn",
        "detail": f"{on_cnt}/3 enabled (Box+CVD, 1m Sust Runner, PDH/PDL Trap)",
    }

    # 9. Private Reports Backup (15:40 IST)
    rep_repo = bool(os.getenv("GITHUB_BACKUP_REPO", "").strip())
    rep_tok = bool(os.getenv("GITHUB_BACKUP_TOKEN", "").strip())
    rep_stamp_f = ROOT / "data" / ".last_github_backup"
    rep_last = rep_stamp_f.read_text(encoding="utf-8").strip() if rep_stamp_f.exists() else "never"
    if not (rep_repo and rep_tok):
        rep_chk = {"name": "Reports Backup (15:40)", "status": "warn", "detail": f"Missing repo/token · last={rep_last}"}
    else:
        rep_chk = {"name": "Reports Backup (15:40)", "status": "ok", "detail": f"Configured · last={rep_last}"}

    checks = [kotak_chk, ws_chk, feed_chk, rg_chk, strat_chk, of_chk, best3_chk, rep_chk, tg_chk, cfg_chk]

    # 10. Admin-only: Marketdata Flush (17:00 IST) — shown only when MARKETDATA_REPO is configured
    md_repo = os.getenv("MARKETDATA_REPO", "").strip()
    if md_repo:
        md_tok = bool((os.getenv("MARKETDATA_TOKEN") or os.getenv("GITHUB_BACKUP_TOKEN") or "").strip())
        md_stamp_f = ROOT / "data" / ".last_marketdata_flush"
        md_last = md_stamp_f.read_text(encoding="utf-8").strip() if md_stamp_f.exists() else "pending first flush"
        md_hhmm = os.getenv("MARKETDATA_FLUSH_HHMM", "17:00").strip()
        checks.append({
            "name": f"Admin: Marketdata Flush ({md_hhmm})",
            "status": "ok" if md_tok else "err",
            "detail": f"{'Token OK' if md_tok else 'Missing token'} · last={md_last}",
        })
        upd_stamp_f = ROOT / "data" / ".last_auto_update"
        upd_last = upd_stamp_f.read_text(encoding="utf-8").strip() if upd_stamp_f.exists() else "pending"
        checks.append({
            "name": "Admin: Auto-Update (00:00)",
            "status": "ok" if ("github-auto-update" in alive_threads or True) else "warn",
            "detail": f"Active · last={upd_last}",
        })

    return checks


def start_health_alert_watcher(stop_event: Optional[threading.Event] = None, interval_sec: float = 60.0) -> None:
    """Send Telegram alerts ONLY when any health check turns RED ('err'), with 30m dedup cooldown."""
    def _loop() -> None:
        last_sent: dict[tuple[str, str], float] = {}
        cooldown = 1800.0
        # Wait 90s on startup so Kotak WebSockets & threads finish connecting first
        if stop_event:
            stop_event.wait(90.0)
        else:
            time.sleep(90.0)
        while not (stop_event and stop_event.is_set()):
            try:
                tok_st = kotak_token_status(auto_login=False)
                r_locked, _ = is_risk_locked()
                errs = [c for c in _build_health_checks(tok_st, r_locked) if c.get("status") == "err"]
                now_t = time.time()
                to_alert = []
                for c in errs:
                    key = (str(c.get("name") or ""), str(c.get("detail") or ""))
                    if (now_t - last_sent.get(key, 0.0)) >= cooldown:
                        last_sent[key] = now_t
                        to_alert.append(f"• {key[0]}: {key[1]}")
                if to_alert and is_configured():
                    notify_system("Health ALERT (RED)", "\n".join(to_alert))
            except Exception:
                pass
            if stop_event:
                stop_event.wait(interval_sec)
            else:
                time.sleep(interval_sec)

    threading.Thread(target=_loop, daemon=True, name="health-alert-watcher").start()


_INDEX_QUOTE_CACHE: dict[str, object] = {"ts": 0.0, "data": {}}


def _get_latest_market_quotes(allow_rest: bool = True) -> dict:
    out: dict[str, dict] = {}
    try:
        from kotak_ws import get_ws_index_quotes
        ws_q = get_ws_index_quotes()
        if isinstance(ws_q, dict):
            for k, v in ws_q.items():
                if isinstance(v, dict) and float(v.get("ltp") or 0.0) > 0:
                    out[k] = v
    except Exception:
        pass

    if float((out.get("nifty") or {}).get("ltp") or 0.0) > 0 and float((out.get("sensex") or {}).get("ltp") or 0.0) > 0:
        return out

    now_ts = time.time()
    cached_data = _INDEX_QUOTE_CACHE.get("data") or {}
    cache_fresh = (not allow_rest) or (now_ts - float(_INDEX_QUOTE_CACHE.get("ts") or 0.0) < 15.0)
    if isinstance(cached_data, dict) and cached_data and cache_fresh:
        for k, v in cached_data.items():
            if k not in out and isinstance(v, dict) and float(v.get("ltp") or 0.0) > 0:
                out[k] = v
        if float((out.get("nifty") or {}).get("ltp") or 0.0) > 0 and float((out.get("sensex") or {}).get("ltp") or 0.0) > 0:
            return out

    if allow_rest:
        tok = kotak_token_status(auto_login=False)
        client = get_kotak_client() if tok.get("valid") else None
        if client:
            try:
                raw = client.quotes(instrument_tokens=[
                    {"instrument_token": "SENSEX", "exchange_segment": "bse_cm"},
                    {"instrument_token": "Nifty 50", "exchange_segment": "nse_cm"},
                    {"instrument_token": "India VIX", "exchange_segment": "nse_cm"},
                ])
                items = raw if isinstance(raw, list) else (raw.get("data", []) if isinstance(raw, dict) else [])
                rest_out: dict[str, dict] = {}
                for item in items:
                    tok_s = str(item.get("exchange_token") or "").upper()
                    ltp = float(item.get("ltp") or (item.get("ohlc") or {}).get("close") or 0.0)
                    if ltp <= 0:
                        continue
                    entry = {
                        "ltp": round(ltp, 2),
                        "change": round(float(item.get("change") or 0.0), 2),
                        "per_change": round(float(item.get("per_change") or 0.0), 2),
                        "time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    if "SENSEX" in tok_s:
                        rest_out["sensex"] = entry
                    elif "NIFTY" in tok_s:
                        rest_out["nifty"] = entry
                    elif "VIX" in tok_s:
                        rest_out["vix"] = entry
                if rest_out:
                    _INDEX_QUOTE_CACHE["ts"] = now_ts
                    _INDEX_QUOTE_CACHE["data"] = rest_out
                    for k, v in rest_out.items():
                        if k not in out:
                            out[k] = v
                    if float((out.get("nifty") or {}).get("ltp") or 0.0) > 0 and float((out.get("sensex") or {}).get("ltp") or 0.0) > 0:
                        return out
            except Exception:
                pass

    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    quotes_file = ROOT / "data" / "live" / f"quotes_{today_s}.json"
    if quotes_file.exists():
        try:
            data = json.loads(quotes_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if k not in out and isinstance(v, dict) and float(v.get("ltp") or 0.0) > 0:
                        out[k] = v
                if out:
                    return out
        except Exception:
            pass

    pattern = list((ROOT / "data" / "live").glob("quotes_*.json"))
    if pattern:
        try:
            data = json.loads(sorted(pattern)[-1].read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if k not in out and isinstance(v, dict) and float(v.get("ltp") or 0.0) > 0:
                        out[k] = v
        except Exception:
            pass
    return out


def _read_today_api_orders() -> list[dict]:
    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    orders_csv = ROOT / "data" / "live" / f"live_orders_{today_s}.csv"
    if not orders_csv.exists():
        pattern = list((ROOT / "data" / "live").glob("live_orders_*.csv"))
        if pattern:
            orders_csv = sorted(pattern)[-1]
        else:
            return []
    rows = []
    try:
        with orders_csv.open("r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows.append(r)
    except Exception:
        pass
    return rows[-30:]


def _redact_logs(raw_lines: list[str]) -> list[str]:
    import re
    secret_re = re.compile(r"(token|mpin|totp|secret|password|authorization)\s*[:=]\s*\S+", re.IGNORECASE)
    return [secret_re.sub(r"\1=***", ln) for ln in raw_lines]


def _read_recent_logs(limit: int = 60) -> list[str]:
    log_file = ROOT / "logs" / "engine.log"
    if not log_file.exists():
        return []
    try:
        # Tail window scales with the requested line count (capped), so a larger
        # ?lines= request doesn't silently come back short on a verbose log.
        window = min(2 * 1024 * 1024, max(256 * 1024, int(limit) * 1024))
        with log_file.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            start = max(0, end - window)
            stream.seek(start)
            tail = stream.read(end - start)
        if start:
            tail = tail.partition(b"\n")[2]
        return tail.decode("utf-8", errors="replace").splitlines()[-limit:]
    except Exception:
        return []


def _read_telemetry_logs(limit: int = 50) -> list[dict]:
    """Format recent engine.log lines into structured {time, symbol, level, message} dicts."""
    out: list[dict] = []
    for raw in reversed(_read_recent_logs(limit)):
        s = raw.strip()
        if not s:
            continue
        t_str, lvl, msg = "", "INFO", s
        if s.startswith("[") and "] [" in s:
            parts = s.split("] ", 3)
            if len(parts) >= 4:
                t_str = parts[0].lstrip("[")[-8:]
                lvl = parts[1].lstrip("[").strip() or "INFO"
                msg = parts[3]
            elif len(parts) >= 2:
                t_str = parts[0].lstrip("[")[-8:]
                msg = "] ".join(parts[1:])
        up = msg.upper()
        sym = "SENSEX" if "SENSEX" in up else "NIFTY"
        if "SIGNAL" in up or "TRIGGERED" in up or "ENTRY" in up or "EXIT" in up:
            lvl = "SIGNAL" if ("SIGNAL" in up or "TRIGGERED" in up) else "ORDER"
        out.append({"time": t_str or "--:--:--", "symbol": sym, "level": lvl, "message": msg})
    return out


def _swing5_events_from_lines(raw_lines: list[str], today_s: str) -> list[dict]:
    """Parse today's SWING5_SENSEX log lines into chart events for /live."""
    import re

    out: list[dict] = []
    line_re = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}):\d{2}\] \[(\w+)\] \[[^\]]+\] \[SWING5_SENSEX\] (.*)$")
    for raw in raw_lines:
        m = line_re.match(raw.strip())
        if not m or m.group(1) != today_s:
            continue
        log_hm, msg = m.group(2), m.group(4)
        kind = side = hm = ""
        if msg.startswith("ARM "):
            kind = "ARM"
            side = "CE" if " CE " in msg[:12] else "PE"
            mm = re.search(r"@(\d{2}:\d{2})", msg)
            hm = mm.group(1) if mm else log_hm
        elif msg.startswith("EXPIRED "):
            kind = "EXPIRED"
            side = "CE" if " CE " in msg[:14] else "PE"
            hm = log_hm
        elif msg.startswith("OVERRIDE "):
            kind = "OVERRIDE"
            side = "CE" if " CE " in msg[:14] else "PE"
            hm = log_hm
        elif msg.startswith("ENTRY_FAIL "):
            kind = "ENTRY_FAIL"
            side = "CE" if " CE " in msg[:16] else "PE"
            hm = log_hm
        elif msg.startswith("ENTERED ") or msg.startswith("Entered "):
            kind = "ENTERED"
            side = "CE" if " CE " in msg[:12] else "PE"
            hm = log_hm
        elif "[WS-TICK] Exit" in msg:
            kind = "EXIT"
            hm = log_hm
        else:
            continue
        out.append({"hm": hm, "kind": kind, "side": side, "text": msg[:160]})
    return out[-80:]


def _format_open_broker_trades() -> list[dict]:
    """Format open Kotak Neo positions from _BROKER_CACHE for /api/trades & /live."""
    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    out: list[dict] = []
    for p in (_BROKER_CACHE.get("positions") or []):
        net_qty = int(p.get("net_qty") or 0)
        if net_qty == 0:
            continue
        sym = str(p.get("symbol") or "").strip()
        if not sym:
            continue
        avg_px = float(p.get("buy_avg") or p.get("average_price") or 0.0) if net_qty > 0 else float(p.get("sell_avg") or p.get("average_price") or 0.0)
        ltp_px = float(p.get("ltp") or p.get("last_price") or avg_px or 0.0)
        unr = float(p.get("unrealized_pnl") if p.get("unrealized_pnl") is not None else (p.get("pnl") or 0.0))
        pts = round((ltp_px - avg_px) if net_qty > 0 else (avg_px - ltp_px), 2) if avg_px > 0 and ltp_px > 0 else 0.0
        mon = _SCALP_MONITORS.get(sym) or {}
        out.append({
            "date": today_s,
            "symbol": sym,
            "option": sym,
            "option_symbol": sym,
            "side": "BUY" if net_qty > 0 else "SELL",
            "mode": "LIVE",
            "strategy": "kotak_live",
            "trigger_label": "Kotak Live",
            "is_open": True,
            "entry": mon.get("entry_time") or datetime.now(IST).strftime("%H:%M"),
            "exit": "",
            "exit_reason": "open",
            "qty": abs(net_qty),
            "buy_price": round(avg_px, 2),
            "sell_price": round(ltp_px, 2),
            "option_pnl_rs": round(unr, 2),
            "pnl_rs": round(unr, 2),
            "pnl_points": pts,
            "tp_pts": mon.get("tp_pts", 0),
            "tl_pts": mon.get("tl_pts", 0),
        })
    return out


def _read_today_trades() -> list[dict]:
    candidates = [
        (ROOT / "data" / "performance" / "strategy_trades.csv", ""),
        (ROOT / "paper" / "performance" / "strategy_trades.csv", ""),
        (ROOT / "data" / "performance" / "trend_runner_paper_trades.csv", "NIFTY"),
        (ROOT / "data" / "performance" / "trend_runner_sensex_paper_trades.csv", "SENSEX"),
        (ROOT / "data" / "performance" / "trend_runner_trades.csv", ""),
        (ROOT / "data" / "performance" / "midpoint_paper_trades.csv", ""),
        (ROOT / "paper" / "performance" / "trend_runner_trades.csv", ""),
    ]
    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    rows = []
    seen: set[tuple] = set()
    for trades_csv, default_sym in candidates:
        if not trades_csv.exists():
            continue
        try:
            with trades_csv.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if default_sym and not r.get("symbol"):
                        r["symbol"] = default_sym
                    d_str = str(r.get("date") or "").strip()[:10]
                    if d_str != today_s:
                        continue
                    mode_u = str(r.get("mode") or ("PAPER" if "paper" in trades_csv.name.lower() else "LIVE")).strip().upper()
                    entry_t = str(r.get("entry") or r.get("entry_time") or "").strip()
                    opt_key = str(r.get("option_symbol") or r.get("option") or r.get("symbol") or "").strip().upper()
                    side_raw = str(r.get("side") or "").strip().upper()
                    side_norm = "CE" if side_raw in ("LONG", "CALL", "CE", "BUY") else ("PE" if side_raw in ("SHORT", "PUT", "PE", "SELL") else side_raw)
                    k = (d_str, mode_u, opt_key, entry_t[:5], side_norm)
                    if k in seen:
                        continue
                    seen.add(k)
                    def _f(v: object) -> float:
                        try:
                            return float(v) if v not in (None, "") else 0.0
                        except (TypeError, ValueError):
                            return 0.0

                    exit_t = str(r.get("exit") or r.get("exit_time") or "").strip()
                    r["entry"] = entry_t
                    r["exit"] = exit_t
                    r["is_open"] = False if exit_t else True
                    r["spot_at_entry"] = _f(r.get("spot_at_entry") or r.get("entry_price"))
                    r["nifty_in"] = _f(r.get("nifty_in") or r.get("entry_price"))
                    r["nifty_out"] = _f(r.get("nifty_out") or r.get("exit_price"))
                    r["buy_price"] = _f(r.get("buy_price") or r.get("option_entry_price") or r.get("entry_price"))
                    r["sell_price"] = _f(r.get("sell_price") or r.get("option_exit_price") or r.get("exit_price"))
                    r["pnl_rs"] = _f(r.get("pnl_rs") or r.get("pnl_rupees"))
                    r["net_rs"] = _f(r.get("net_rs") or r.get("pnl_rupees"))
                    r["nifty_points"] = _f(r.get("nifty_points") or r.get("pnl_points"))
                    for num_k in (
                        "entry_price", "exit_price", "pnl_points", "pnl_rupees",
                        "option_entry_price", "option_exit_price", "option_pnl_points", "option_pnl_rupees",
                        "initial_sl", "final_sl", "max_fav", "rr", "qty", "base_lots", "total_lots",
                    ):
                        if num_k in r:
                            r[num_k] = _f(r.get(num_k))
                    r["mode"] = mode_u
                    r["trigger_label"] = r.get("trigger_label") or r.get("stage") or "Trend Runner"
                    rows.append(r)
        except Exception:
            pass
    return rows[-30:]


def _fetch_kotak_live_orders_and_trades(open_positions: list[dict]) -> tuple[list[dict], list[dict]]:
    """Fetch today's Kotak Neo order_report and reconstruct FIFO round-trip closed trades."""
    client = get_kotak_client()
    if not client:
        return [], []
    try:
        res = client.order_report()
    except Exception:
        return [], []
    if not isinstance(res, dict) or str(res.get("stat", "")).lower() != "ok":
        return [], []

    today_kotak = datetime.now(IST).strftime("%d-%b-%Y").lower()
    raw_orders = []
    for o in (res.get("data") or []):
        dt_str = str(o.get("ordDtTm") or "").strip()
        if dt_str and not dt_str.lower().startswith(today_kotak):
            continue
        raw_orders.append(o)

    def _ord_key(o: dict):
        dt_s = str(o.get("ordDtTm") or "").strip()
        try:
            dt_v = datetime.strptime(dt_s, "%d-%b-%Y %H:%M:%S")
        except Exception:
            dt_v = datetime.min
        try:
            oid = int(str(o.get("nOrdNo") or "0").strip() or "0")
        except Exception:
            oid = 0
        return (dt_v, oid)

    raw_orders.sort(key=_ord_key)

    broker_orders: list[dict] = []
    by_sym: dict[str, list[dict]] = {}
    for o in raw_orders:
        st_raw = str(o.get("ordSt") or "").strip().lower()
        tt = str(o.get("trnsTp") or "").strip().upper()
        sym = str(o.get("trdSym") or "").strip()
        qty = int(o.get("fldQty") or o.get("qty") or 0)
        prc = float(o.get("avgPrc") or o.get("prc") or 0.0)
        dt_s = str(o.get("ordDtTm") or "").strip()
        tm_s = dt_s.split()[1] if len(dt_s.split()) > 1 else dt_s
        if st_raw in ("complete", "trd", "traded", "filled"):
            st_lbl = "FILLED"
            by_sym.setdefault(sym, []).append(o)
        elif "reject" in st_raw:
            st_lbl = "REJECTED"
        elif "cancel" in st_raw:
            st_lbl = "CANCELLED"
        else:
            st_lbl = st_raw.upper() or "OPEN"

        broker_orders.append({
            "timestamp": f"{datetime.now(IST).strftime('%Y-%m-%d')} {tm_s}",
            "action": "BUY" if tt == "B" else "SELL",
            "symbol": sym,
            "qty": qty,
            "fill_price": prc,
            "status": st_lbl,
            "reason": str(o.get("rejRsn") or "Kotak Live"),
            "order_id": str(o.get("nOrdNo") or ""),
        })

    # FIFO round-trip trade reconstruction
    broker_trades: list[dict] = []
    for sym, ords in by_sym.items():
        side_lbl = "CALL" if sym.upper().endswith("CE") else ("PUT" if sym.upper().endswith("PE") else "OPT")
        buys: list[dict] = []
        for o in ords:
            tt = str(o.get("trnsTp") or "").strip().upper()
            qty = int(o.get("fldQty") or o.get("qty") or 0)
            prc = float(o.get("avgPrc") or 0.0)
            dt_parts = str(o.get("ordDtTm") or "").split()
            tm = dt_parts[1][:5] if len(dt_parts) > 1 else "--:--"
            if qty <= 0:
                continue
            if tt == "B":
                buys.append({"qty": qty, "price": prc, "time": tm})
            elif tt == "S":
                rem = qty
                while rem > 0 and buys:
                    b = buys[0]
                    mq = min(rem, b["qty"])
                    pts = round(prc - b["price"], 2)
                    pnl_rs = round(pts * mq, 2)
                    broker_trades.append({
                        "date": datetime.now(IST).strftime("%Y-%m-%d"),
                        "symbol": sym,
                        "option": sym,
                        "option_symbol": sym,
                        "side": side_lbl,
                        "mode": "LIVE",
                        "strategy": "kotak_live",
                        "trigger_label": "Kotak Live",
                        "is_open": False,
                        "entry": b["time"],
                        "exit": tm,
                        "entry_time": b["time"],
                        "exit_time": tm,
                        "entry_price": round(b["price"], 2),
                        "exit_price": round(prc, 2),
                        "buy_price": round(b["price"], 2),
                        "sell_price": round(prc, 2),
                        "qty": mq,
                        "pnl_points": pts,
                        "pnl_rupees": pnl_rs,
                        "pnl_rs": pnl_rs,
                        "net_rs": pnl_rs,
                        "exit_reason": "KOTAK_LIVE",
                    })
                    b["qty"] -= mq
                    rem -= mq
                    if b["qty"] <= 0:
                        buys.pop(0)

    return broker_orders, broker_trades


def _active_strategy_ids() -> set[str]:
    """Return currently registered strategy IDs so removed strategies stay hidden on /performance."""
    from strategy_registry import STRATEGY_CATALOG
    return {str(item.get("id") or "").strip() for item in STRATEGY_CATALOG if item.get("id")}


def _read_ledger_trades(date_str: str, mode: str, strategy: str, symbol: str) -> dict:
    """Return individual ledger trades for one date, filtered by mode/strategy/symbol."""
    active_ids = _active_strategy_ids()
    date_str = str(date_str or "").strip()[:10]
    mode_u = str(mode or "").strip().upper()
    if mode_u not in ("PAPER", "LIVE"):
        mode_u = ""
    strat = str(strategy or "").strip()
    sym = str(symbol or "").strip().upper()
    candidates = [
        ROOT / "data" / "performance" / "strategy_trades.csv",
        ROOT / "paper" / "performance" / "strategy_trades.csv",
    ]
    trades: list[dict] = []
    seen_keys: set[tuple] = set()
    for csv_path in candidates:
        if not csv_path.exists():
            continue
        try:
            with csv_path.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if str(r.get("date") or "").strip()[:10] != date_str:
                        continue
                    r_mode = str(r.get("mode") or "PAPER").strip().upper()
                    if r_mode not in ("PAPER", "LIVE"):
                        r_mode = "PAPER"
                    if mode_u and r_mode != mode_u:
                        continue
                    if strat and strat != "ALL" and str(r.get("strategy_id") or "").strip() != strat:
                        continue
                    row_sid = str(r.get("strategy_id") or "").strip()
                    if row_sid and active_ids and row_sid not in active_ids:
                        continue
                    if sym and sym != "ALL" and str(r.get("symbol") or "").strip().upper() != sym:
                        continue
                    key = (
                        str(r.get("date") or ""), str(r.get("strategy_id") or ""), r_mode,
                        str(r.get("symbol") or ""), str(r.get("entry_time") or ""),
                        str(r.get("exit_time") or ""), str(r.get("option") or ""),
                    )
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)

                    def _f(v, default=0.0):
                        try:
                            return float(v or default)
                        except (TypeError, ValueError):
                            return default

                    sid_s = str(r.get("strategy_id") or "").strip()
                    sym_u = str(r.get("symbol") or "").strip().upper()
                    trades.append({
                        "date": date_str,
                        "strategy_id": sid_s,
                        "mode": r_mode,
                        "symbol": sym_u,
                        "side": str(r.get("side") or "").strip().upper(),
                        "option": str(r.get("option") or "").strip(),
                        "entry_time": str(r.get("entry_time") or "").strip(),
                        "exit_time": str(r.get("exit_time") or "").strip(),
                        "entry_price": _f(r.get("entry_price")),
                        "exit_price": _f(r.get("exit_price")),
                        "exit_reason": str(r.get("exit_reason") or "").strip(),
                        "pnl_points": _f(r.get("pnl_points")),
                        "max_fav": _f(r.get("max_fav")),
                        "mfe_rs": _f(r.get("mfe_rs")),
                        "option_entry_price": _f(r.get("option_entry_price")),
                        "option_exit_price": _f(r.get("option_exit_price")),
                        "option_pnl_points": _f(r.get("option_pnl_points")),
                        "qty": int(_f(r.get("qty"))),
                        "pnl_rupees": round(_f(r.get("pnl_rupees")), 2),
                    })
        except Exception:
            pass
    trades.sort(key=lambda t: (t["entry_time"], t["exit_time"]))
    return {
        "ok": True,
        "date": date_str,
        "mode": mode_u or "COMBINED",
        "trades": trades,
        "count": len(trades),
        "total_pnl_rs": round(sum(t["pnl_rupees"] for t in trades), 2),
    }


def _read_strategy_mode_performance() -> dict:
    """Aggregate the unified strategy_trades ledger by strategy x mode (new data only)."""
    active_ids = _active_strategy_ids()
    candidates = [
        ROOT / "data" / "performance" / "strategy_trades.csv",
        ROOT / "paper" / "performance" / "strategy_trades.csv",
    ]
    rows: list[dict] = []
    seen_keys: set[tuple] = set()
    for csv_path in candidates:
        if not csv_path.exists():
            continue
        try:
            with csv_path.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    key = (
                        str(r.get("date") or ""), str(r.get("strategy_id") or ""),
                        str(r.get("mode") or ""), str(r.get("symbol") or ""),
                        str(r.get("entry_time") or ""), str(r.get("exit_time") or ""),
                        str(r.get("option") or ""),
                    )
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    row_sid = str(r.get("strategy_id") or "").strip()
                    if row_sid and active_ids and row_sid not in active_ids:
                        continue
                    rows.append(r)
        except Exception:
            pass
    rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("exit_time") or "")))

    daily_map: dict[tuple[str, str, str, str], dict] = {}
    for r in rows:
        d_str = str(r.get("date") or "").strip()[:10]
        mode_d = str(r.get("mode") or "PAPER").strip().upper()
        if mode_d not in ("PAPER", "LIVE"):
            mode_d = "PAPER"
        if not d_str:
            continue
        sid_d = str(r.get("strategy_id") or "").strip()
        sym_d = str(r.get("symbol") or "").strip().upper()
        try:
            pnl_d = float(r.get("pnl_rupees") or 0.0)
        except (TypeError, ValueError):
            pnl_d = 0.0
        cell = daily_map.setdefault((d_str, mode_d, sid_d, sym_d), {
            "date": d_str, "mode": mode_d, "strategy_id": sid_d, "symbol": sym_d,
            "pnl_rs": 0.0, "trades": 0, "wins": 0,
        })
        cell["pnl_rs"] = round(cell["pnl_rs"] + pnl_d, 2)
        cell["trades"] += 1
        if pnl_d > 0:
            cell["wins"] += 1
    daily = [daily_map[k] for k in sorted(daily_map.keys())]

    buckets: dict[tuple[str, str], dict] = {}
    for r in rows:
        sid = str(r.get("strategy_id") or "").strip()
        mode = str(r.get("mode") or "PAPER").strip().upper()
        if mode not in ("PAPER", "LIVE"):
            mode = "PAPER"
        if not sid:
            continue
        try:
            pnl = float(r.get("pnl_rupees") or 0.0)
        except (TypeError, ValueError):
            pnl = 0.0
        try:
            pnl_pts = float(r.get("pnl_points") or 0.0)
        except (TypeError, ValueError):
            pnl_pts = 0.0
        b = buckets.setdefault((sid, mode), {
            "strategy_id": sid, "mode": mode, "trades": 0, "wins": 0, "losses": 0,
            "net_pnl_rs": 0.0, "net_pnl_pts": 0.0, "gross_profit_rs": 0.0, "gross_loss_rs": 0.0,
            "_cum": 0.0, "_peak": 0.0, "_max_dd": 0.0,
        })
        b["trades"] += 1
        if pnl > 0:
            b["wins"] += 1
            b["gross_profit_rs"] = round(b["gross_profit_rs"] + pnl, 2)
        elif pnl < 0:
            b["losses"] += 1
            b["gross_loss_rs"] = round(b["gross_loss_rs"] + abs(pnl), 2)
        b["net_pnl_rs"] = round(b["net_pnl_rs"] + pnl, 2)
        b["net_pnl_pts"] = round(b["net_pnl_pts"] + pnl_pts, 2)
        b["_cum"] = round(b["_cum"] + pnl, 2)
        b["_peak"] = max(b["_peak"], b["_cum"])
        b["_max_dd"] = max(b["_max_dd"], b["_peak"] - b["_cum"])

    out_buckets = []
    for (sid, mode), b in sorted(buckets.items()):
        gp = float(b["gross_profit_rs"] or 0.0)
        gl = float(b["gross_loss_rs"] or 0.0)
        out_buckets.append({
            "strategy_id": sid,
            "mode": mode,
            "trades": b["trades"],
            "wins": b["wins"],
            "losses": b["losses"],
            "win_rate": round((b["wins"] / b["trades"]) * 100.0, 1) if b["trades"] > 0 else 0.0,
            "net_pnl_rs": b["net_pnl_rs"],
            "net_pnl_pts": b["net_pnl_pts"],
            "gross_profit_rs": gp,
            "gross_loss_rs": gl,
            "profit_factor": round(gp / gl, 2) if gl > 0 else None,
            "max_drawdown_rs": round(float(b["_max_dd"] or 0.0), 2),
        })
    return {
        "buckets": out_buckets,
        "daily": daily,
        "first_date": str(rows[0].get("date") or "") if rows else None,
        "total_trades": len(rows),
    }


def _read_calendar_performance(month_str: str) -> dict:
    """Group closed trades by YYYY-MM-DD for calendar view."""
    target_month = (month_str or "").strip()[:7] or datetime.now(IST).strftime("%Y-%m")
    candidates = [
        ROOT / "data" / "performance" / "trend_runner_trades.csv",
        ROOT / "paper" / "performance" / "trend_runner_trades.csv",
    ]
    rows: list[dict] = []
    seen_keys: set[tuple] = set()
    for csv_path in candidates:
        if not csv_path.exists():
            continue
        try:
            with csv_path.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    d_str = str(r.get("date", "")).strip()
                    if not d_str.startswith(target_month):
                        continue
                    key = (d_str, r.get("symbol"), r.get("entry_time"), r.get("exit_time"), r.get("option"))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    row_sid = str(r.get("strategy_id") or "").strip()
                    if row_sid and active_ids and row_sid not in active_ids:
                        continue
                    rows.append(r)
        except Exception:
            pass

    days: dict[str, dict] = {}
    month_pnl = 0.0
    month_wins = 0
    for r in rows:
        d_str = str(r.get("date", "")).strip()
        pnl = float(r.get("pnl_rupees") or 0.0)
        month_pnl += pnl
        if pnl >= 0:
            month_wins += 1
        bucket = days.setdefault(d_str, {"net_pnl": 0.0, "trades_count": 0, "wins": 0, "losses": 0, "has_a_plus": False, "a_plus_count": 0, "trades": []})
        is_a_plus = str(r.get("is_a_plus", "")).strip().lower() in ("true", "1", "yes")
        bucket["net_pnl"] = round(bucket["net_pnl"] + pnl, 2)
        bucket["trades_count"] += 1
        if is_a_plus:
            bucket["has_a_plus"] = True
            bucket["a_plus_count"] += 1
        if pnl >= 0:
            bucket["wins"] += 1
        else:
            bucket["losses"] += 1
        bucket["trades"].append({
            "symbol": r.get("symbol", ""),
            "side": r.get("side", ""),
            "option": r.get("option", ""),
            "option_symbol": r.get("option_symbol") or r.get("option", ""),
            "entry_time": r.get("entry_time", ""),
            "exit_time": r.get("exit_time", ""),
            "lots": r.get("lots") or r.get("total_lots") or "1",
            "entry_price": r.get("entry_price", ""),
            "exit_price": r.get("exit_price", ""),
            "option_pnl_points": r.get("option_pnl_points", ""),
            "pnl_rupees": round(pnl, 2),
            "exit_reason": r.get("exit_reason", ""),
            "is_a_plus": is_a_plus,
        })

    total_trades = len(rows)

    # All-time daily capital growth & payoff curve: track Real vs Paper separately + combined
    def _collect_daily_csv(csv_path: Path) -> dict[str, float]:
        daily_map: dict[str, float] = {}
        seen_rows: set[tuple] = set()
        if not csv_path.exists():
            return daily_map
        try:
            with csv_path.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    d_str = str(r.get("date", "")).strip()
                    if not d_str or len(d_str) < 10:
                        continue
                    key = (d_str, r.get("symbol"), r.get("entry_time"), r.get("exit_time"), r.get("option"))
                    if key in seen_rows:
                        continue
                    seen_rows.add(key)
                    pnl_v = float(r.get("pnl_rupees") or r.get("real_pnl_rs") or r.get("pnl_rs") or 0.0)
                    daily_map[d_str] = daily_map.get(d_str, 0.0) + pnl_v
        except Exception:
            pass
        return daily_map

    real_daily = _collect_daily_csv(ROOT / "data" / "performance" / "trend_runner_trades.csv")
    paper_daily: dict[str, float] = {}
    for p_csv in (
        ROOT / "data" / "performance" / "trend_runner_paper_trades.csv",
        ROOT / "data" / "performance" / "trend_runner_sensex_paper_trades.csv",
        ROOT / "paper" / "performance" / "trend_runner_trades.csv",
    ):
        for d_k, v_k in _collect_daily_csv(p_csv).items():
            paper_daily[d_k] = round(paper_daily.get(d_k, 0.0) + v_k, 2)

    acct_rows: dict[str, dict[str, float]] = {}
    acct_csv = ROOT / "data" / "performance" / "daily_account_pnl.csv"
    if acct_csv.exists():
        try:
            with acct_csv.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    d_str = str(r.get("date", "")).strip()
                    if not d_str or len(d_str) < 10:
                        continue
                    net_v = float(r.get("net_pnl") or 0.0)
                    real_daily[d_str] = net_v
                    acct_rows[d_str] = {
                        "opening_balance": float(r.get("opening_balance") or 0.0),
                        "closing_balance": float(r.get("closing_balance") or 0.0),
                        "high_balance": float(r.get("high_balance") or 0.0),
                        "low_balance": float(r.get("low_balance") or 0.0),
                        "net_pnl": net_v,
                    }
        except Exception:
            pass

    # Merge live Kotak balance for today so opening->closing balance updates in real time
    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    live_funds = _BROKER_CACHE.get("funds") or {}
    if live_funds.get("ok") and live_funds.get("available_equity_funds") is not None:
        try:
            live_bal = float(live_funds["available_equity_funds"])
        except (TypeError, ValueError):
            live_bal = 0.0
        if live_bal > 0:
            live_mtm = float(_BROKER_CACHE.get("mtm") or 0.0)
            cur = acct_rows.get(today_s, {})
            open_b = cur.get("opening_balance") or max(0.0, round(live_bal - live_mtm, 2))
            high_b = max(cur.get("high_balance") or 0.0, open_b, live_bal)
            low_b = min(cur.get("low_balance") or live_bal, open_b, live_bal)
            day_pnl = round(live_bal - open_b, 2) if open_b > 0 else round(live_mtm, 2)
            acct_rows[today_s] = {
                "opening_balance": round(open_b, 2),
                "closing_balance": round(live_bal, 2),
                "high_balance": round(high_b, 2),
                "low_balance": round(low_b, 2),
                "net_pnl": day_pnl,
            }
            real_daily[today_s] = day_pnl

    try:
        start_cap = float(os.getenv("ACCOUNT_CAPITAL", "100000") or 100000.0)
    except Exception:
        start_cap = 100000.0
    if start_cap < 50000.0:
        start_cap = 100000.0

    def _build_equity_stats(daily_map: dict[str, float], bal_rows: Optional[dict[str, dict[str, float]]] = None) -> dict:
        c_pnl = 0.0
        p_cap = 0.0
        m_dd = 0.0
        first_open = 0.0
        last_cap = 0.0
        curve = []
        for d_str in sorted(daily_map.keys()):
            dp = round(daily_map[d_str], 2)
            c_pnl = round(c_pnl + dp, 2)
            b_info = (bal_rows or {}).get(d_str) or {}
            open_b = round(float(b_info.get("opening_balance") or 0.0), 2)
            close_b = round(float(b_info.get("closing_balance") or 0.0), 2)
            high_b = round(float(b_info.get("high_balance") or 0.0), 2)
            low_b = round(float(b_info.get("low_balance") or 0.0), 2)

            if open_b > 0 and first_open <= 0:
                first_open = open_b
            cap_val = close_b if close_b > 0 else round((first_open or start_cap) + c_pnl, 2)
            if p_cap <= 0:
                p_cap = max(open_b or cap_val, cap_val)
            else:
                p_cap = max(p_cap, cap_val)
            m_dd = min(m_dd, round(cap_val - p_cap, 2))
            last_cap = cap_val

            curve.append({
                "time": d_str,
                "daily_pnl": dp,
                "cum_pnl": c_pnl,
                "capital": cap_val,
                "opening_balance": open_b or None,
                "closing_balance": close_b or None,
                "high_balance": high_b or None,
                "low_balance": low_b or None,
            })

        base_cap = first_open if first_open > 0 else start_cap
        cur_cap = last_cap if last_cap > 0 else base_cap
        tot_pnl = round(cur_cap - base_cap, 2) if (bal_rows and first_open > 0) else round(c_pnl, 2)
        return {
            "starting_capital": base_cap,
            "current_capital": cur_cap,
            "total_pnl": tot_pnl,
            "max_dd": round(m_dd, 2),
            "equity_curve": curve,
        }

    real_stats = _build_equity_stats(real_daily, acct_rows)
    paper_stats = _build_equity_stats(paper_daily)

    return {
        "ok": True,
        "month": target_month,
        "month_pnl": round(month_pnl, 2),
        "month_trades": total_trades,
        "win_rate": round((month_wins / total_trades) * 100.0, 1) if total_trades > 0 else 0.0,
        "trading_days": len(days),
        "days": days,
        **real_stats,
        "real": real_stats,
        "paper": paper_stats,
        "by_strategy_mode": _read_strategy_mode_performance(),
    }


_SESSIONS_PATH = ROOT / "data" / ".panel_sessions.json"
_PIN_FAILS: dict[str, tuple[int, float]] = {}
_SESSION_TTL_SEC = 30 * 24 * 3600


def _load_sessions() -> dict[str, float]:
    if not _SESSIONS_PATH.exists():
        return {}
    try:
        raw = json.loads(_SESSIONS_PATH.read_text(encoding="utf-8"))
        now_ts = time.time()
        return {str(k): float(v) for k, v in raw.items() if float(v) > now_ts}
    except Exception:
        return {}


def _save_sessions() -> None:
    try:
        now_ts = time.time()
        valid = {k: v for k, v in _PANEL_SESSIONS.items() if v > now_ts}
        _SESSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _SESSIONS_PATH.write_text(json.dumps(valid), encoding="utf-8")
    except Exception:
        pass


_PANEL_SESSIONS: dict[str, float] = _load_sessions()


def _get_active_pin() -> str:
    """Return configured Kotak Neo MPIN (or PANEL_PIN override) used to lock the web panel."""
    return (
        os.getenv("PANEL_PIN", "").strip()
        or os.getenv("WEB_PANEL_PIN", "").strip()
        or os.getenv("NEO_MPIN", "").strip()
        or os.getenv("KOTAK_MPIN", "").strip()
    )


def _extract_session_token(cookie_header: str) -> str:
    for part in (cookie_header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "tr_session" and v:
            return v.strip()
    return ""


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _is_authorized(self) -> bool:
        if not _get_active_pin():
            return True
        tok = _extract_session_token(self.headers.get("Cookie", ""))
        if not tok:
            auth_hdr = str(self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                tok = auth_hdr[7:].strip()
        if not tok:
            return False
        exp = _PANEL_SESSIONS.get(tok, 0.0)
        if exp > time.time():
            return True
        _PANEL_SESSIONS.pop(tok, None)
        return False

    def _send_bytes(self, code: int, content_type: str, raw_body: bytes, extra_headers: Optional[dict] = None) -> None:
        accept_enc = str(self.headers.get("Accept-Encoding") or "").lower()
        use_gzip = ("gzip" in accept_enc) and len(raw_body) >= 1024 and not content_type.startswith("image/png")
        if use_gzip:
            import gzip
            body = gzip.compress(raw_body, compresslevel=5)
        else:
            body = raw_body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, payload: dict, extra_headers: Optional[dict] = None) -> None:
        raw_body = json.dumps(payload).encode("utf-8")
        self._send_bytes(code, "application/json", raw_body, extra_headers=extra_headers)

    def do_GET(self) -> None:
        parsed_path = urlparse(self.path).path
        if parsed_path == "/manifest.webmanifest":
            manifest = {
                "name": "Nikhil Scalp",
                "short_name": "Scalp",
                "start_url": "/scalp",
                "display": "standalone",
                "orientation": "portrait",
                "background_color": "#0f172a",
                "theme_color": "#0f172a",
                "icons": [
                    {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}
                ],
            }
            self._send_json(200, manifest)
            return

        if parsed_path == "/icon.svg":
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
                '<rect width="128" height="128" rx="28" fill="#0f172a"/>'
                '<path d="M24 84 L52 54 L72 70 L104 34" stroke="#10b981" stroke-width="11" '
                'fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
                '<circle cx="104" cy="34" r="7" fill="#38bdf8"/>'
                '</svg>'
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(svg)))
            self.end_headers()
            self.wfile.write(svg)
            return

        if WEB_DIST.exists():
            rel = parsed_path.lstrip("/")
            if rel and (WEB_DIST / rel).is_file():
                import mimetypes
                fpath = WEB_DIST / rel
                ctype, _ = mimetypes.guess_type(str(fpath))
                body = fpath.read_bytes()
                cc = "public, max-age=31536000, immutable" if rel.startswith("assets/") else "public, max-age=3600"
                self._send_bytes(200, ctype or "application/octet-stream", body, extra_headers={"Cache-Control": cc})
                return
            if parsed_path in ("/", "/live", "/scalp", "/paper", "/performance", "/swing", "/orderflow", "/logs", "/settings", "/playground", "/login") and (WEB_DIST / "index.html").is_file():
                body = (WEB_DIST / "index.html").read_bytes()
                self._send_bytes(200, "text/html; charset=utf-8", body, extra_headers={"Cache-Control": "no-store"})
                return

        if parsed_path in ("/", "/scalp", "/performance", "/swing", "/orderflow", "/logs", "/live", "/paper", "/settings", "/playground", "/login"):
            self._send_json(503, {"error": "React UI build missing (web/dist/index.html). Run npm run build in web/."})
            return

        if parsed_path == "/api/health":
            if not self._is_authorized():
                self._send_json(401, {"ok": False, "locked": True, "error": "Kotak Neo PIN required"})
                return
            tok_st = kotak_token_status(auto_login=False)
            r_locked, _ = is_risk_locked()
            all_checks = _build_health_checks(tok_st, r_locked)
            ok_cnt = sum(1 for c in all_checks if c.get("status") == "ok")
            err_cnt = sum(1 for c in all_checks if c.get("status") == "err")
            warn_cnt = sum(1 for c in all_checks if c.get("status") == "warn")
            self._send_json(200, {
                "ok": err_cnt == 0,
                "summary": {"ok": ok_cnt, "warn": warn_cnt, "err": err_cnt, "total": len(all_checks)},
                "ts": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                "checks": all_checks,
            })
            return

        if parsed_path == "/api/auth/status":
            pin_configured = bool(_get_active_pin())
            authed = self._is_authorized()
            self._send_json(200, {
                "ok": True,
                "pin_configured": pin_configured,
                "pin_enabled": pin_configured,
                "authenticated": authed,
                "locked": pin_configured and (not authed),
            })
            return

        if parsed_path == "/api/debug-logs":
            try:
                import re
                qs = parse_qs(urlparse(self.path).query)
                try:
                    limit = max(10, min(500, int((qs.get("lines") or ["150"])[0])))
                except Exception:
                    limit = 150
                filt = str((qs.get("filter") or [""])[0]).strip().lower()

                raw_lines = _read_recent_logs(limit=max(limit, 400))
                if filt:
                    raw_lines = [ln for ln in raw_lines if filt in ln.lower()]
                raw_lines = raw_lines[-limit:]
                safe_lines = _redact_logs(raw_lines)

                tok = kotak_token_status(auto_login=False)
                from kotak_ws import get_ws_index_quotes, get_ws_status
                today_s = datetime.now(IST).strftime("%Y-%m-%d")

                def _tail_csv(p: Path, n: int = 5) -> list[str]:
                    if not p.exists():
                        return []
                    try:
                        return p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
                    except Exception:
                        return []

                self._send_json(200, {
                    "ok": True,
                    "time_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                    "token": {"valid": bool(tok.get("valid")), "ucc": tok.get("ucc"), "logged_in_at": tok.get("logged_in_at")},
                    "ws": get_ws_status(),
                    "ws_quotes": get_ws_index_quotes(),
                    "telemetry": copy.deepcopy(_TELEMETRY_REF),
                    "nifty_csv_tail": _tail_csv(ROOT / "data" / "live" / f"nifty_1min_{today_s}.csv", 6),
                    "orders_csv_tail": _tail_csv(ROOT / "data" / "live" / f"live_orders_{today_s}.csv", 6),
                    "logs": safe_lines,
                })
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return

        if not self._is_authorized():
            self._send_json(401, {"ok": False, "locked": True, "error": "Kotak Neo PIN required"})
            return

        if self.path == "/api/swing/scan":
            from swing.swing_runner import run_swing_cycle
            self._send_json(200, run_swing_cycle())
            return

        if self.path == "/api/update/apply":
            import subprocess as _sp
            if not (ROOT / ".git").exists():
                self._send_json(400, {"ok": False, "error": "Not a git deployment."})
                return
            try:
                from github_backup import backup_client_data as _bkp
                _bkp("pre_update")
            except Exception:
                pass
            try:
                f_res = _sp.run(["git", "fetch", "origin", "main"], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
                if f_res.returncode != 0:
                    self._send_json(500, {"ok": False, "error": (f_res.stderr or f_res.stdout or "git fetch failed").strip()})
                    return
                r_res = _sp.run(["git", "reset", "--hard", "origin/main"], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
                if r_res.returncode != 0:
                    self._send_json(500, {"ok": False, "error": (r_res.stderr or r_res.stdout or "git reset failed").strip()})
                    return
                new_sha = (_sp.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=5).stdout or "").strip()
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
                return

            setattr(type(self), "_update_cache", {"ts": 0.0, "data": None})
            self._send_json(200, {"ok": True, "sha": new_sha, "message": f"Updated to {new_sha}. Restarting server..."})

            def _delayed_restart() -> None:
                time.sleep(1.5)
                try:
                    # On Linux OCI with systemd, try passwordless restart first
                    if sys.platform != "win32":
                        rc = _sp.call(["sudo", "-n", "systemctl", "restart", "trading-engine"], timeout=10)
                        if rc == 0:
                            return
                except Exception:
                    pass
                # Fallback: exit cleanly so systemd (Restart=always) or watch_server.py restarts us
                os._exit(0)

            threading.Thread(target=_delayed_restart, daemon=True, name="self-update-restart").start()
            return

        if self.path == "/api/swing/config":
            from swing.swing_runner import update_swing_config
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            self._send_json(200, update_swing_config(body if isinstance(body, dict) else {}))
            return

        if parsed_path in ("/api/live-logs", "/api/execution-log", "/api/exececution-log"):
            try:
                stat = (ROOT / "logs" / "engine.log").stat()
                version = f"{stat.st_ino}-{stat.st_mtime_ns}-{stat.st_size}"
            except FileNotFoundError:
                version = "empty"
            qs = parse_qs(urlparse(self.path).query)
            previous = qs.get("version", [""])[0]
            try:
                limit = max(10, min(1000, int((qs.get("lines") or ["400"])[0])))
            except Exception:
                limit = 400
            filt = str((qs.get("filter") or [""])[0]).strip().lower()
            level = str((qs.get("level") or [""])[0]).strip().upper()
            # Version short-circuit only applies to an unfiltered tail poll.
            if previous == version and not filt and not level:
                self._send_json(200, {"ok": True, "version": version})
                return
            raw_lines = _read_recent_logs(limit=1000 if (filt or level) else limit)
            if filt:
                raw_lines = [ln for ln in raw_lines if filt in ln.lower()]
            if level == "WARN+":
                raw_lines = [ln for ln in raw_lines if any(f"[{lv}]" in ln for lv in ("WARNING", "ERROR", "CRITICAL"))]
            elif level:
                raw_lines = [ln for ln in raw_lines if f"[{level}]" in ln]
            raw_lines = raw_lines[-limit:]
            self._send_json(200, {
                "ok": True,
                "version": version,
                "time_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                "count": len(raw_lines),
                "lines": _redact_logs(raw_lines),
            })
            return

        if parsed_path == "/api/swing5-events":
            today_s = datetime.now(IST).strftime("%Y-%m-%d")
            events = _swing5_events_from_lines(_read_recent_logs(limit=2000), today_s)
            self._send_json(200, {"ok": True, "date": today_s, "events": events})
            return

        if parsed_path == "/api/swing/state":
            from swing.swing_runner import get_swing_state
            self._send_json(200, get_swing_state())
            return

        if parsed_path == "/api/update/status":
            import subprocess as _sp
            cache = getattr(type(self), "_update_cache", None)
            if cache is None:
                cache = {"ts": 0.0, "data": None}
                setattr(type(self), "_update_cache", cache)
            now_t = time.time()
            force_q = "force=1" in (parsed_query if "parsed_query" in locals() else self.path)
            if (not force_q) and cache["data"] is not None and (now_t - cache["ts"]) < 60.0:
                self._send_json(200, cache["data"])
                return
            info: dict = {
                "ok": False, "available": False, "local_sha": "", "remote_sha": "",
                "behind_count": 0, "commits": [], "is_git": (ROOT / ".git").exists(),
            }
            if info["is_git"]:
                try:
                    _sp.run(["git", "fetch", "origin", "main", "--quiet"], cwd=str(ROOT), timeout=15, check=False, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
                    loc = _sp.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
                    rem = _sp.run(["git", "rev-parse", "--short", "origin/main"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
                    cnt = _sp.run(["git", "rev-list", "--count", "HEAD..origin/main"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
                    log_r = _sp.run(["git", "log", "--oneline", "HEAD..origin/main", "-n", "6"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
                    behind = int((cnt.stdout or "0").strip() or "0") if cnt.returncode == 0 else 0
                    commits = [ln.strip() for ln in (log_r.stdout or "").splitlines() if ln.strip()]
                    info.update({
                        "ok": True,
                        "local_sha": (loc.stdout or "").strip(),
                        "remote_sha": (rem.stdout or "").strip(),
                        "behind_count": behind,
                        "available": behind > 0,
                        "commits": commits,
                    })
                except Exception as exc:
                    info["error"] = str(exc)
            cache["ts"] = now_t
            cache["data"] = info
            self._send_json(200, info)
            return

        if parsed_path == "/api/orderflow/state":
            import csv as _csv
            today_s = datetime.now(IST).strftime("%Y-%m-%d")
            cfg = {}
            try:
                cfg_p = ROOT / "portfolio_config.json"
                if cfg_p.exists():
                    cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
            setups_cfg = cfg.get("setups") or {}
            modes_cfg = cfg.get("modes") or {}
            of_ids = [
                ("vwap_cvd_b1m", "VWAP+CVD B_1m E1"),
                ("futures_1m_sust_vwap_cvd_runner", "Fut 1m Sust VWAP + CVD (Runner)"),
                ("futures_box_cvd_bo", "Fut 6b Box + CVD (Vol>=1.2x)"),
                ("futures_vwap_1sd_cvd", "Fut 5m VWAP 1SD + CVD"),
                ("futures_pdh_pdl_absorption", "Fut PDH/PDL Trap (Vol>=1.5x)"),
            ]
            trades: list[dict] = []
            # 1. vwap_cvd_b1m forward_trades.csv
            p_b1m = ROOT / "paper" / "vwap_cvd_b1m" / "forward_trades.csv"
            if p_b1m.exists():
                try:
                    with p_b1m.open("r", encoding="utf-8", errors="replace") as f:
                        for r in _csv.DictReader(f):
                            trades.append({
                                "date": str(r.get("date") or ""),
                                "strategy_id": "vwap_cvd_b1m",
                                "side": str(r.get("side") or ""),
                                "spot_strike": str(r.get("spot_strike") or ""),
                                "entry_time": str(r.get("entry_time") or ""),
                                "exit_time": str(r.get("exit_time") or ""),
                                "entry_price": float(r.get("entry_px") or 0.0),
                                "exit_price": float(r.get("exit_px") or 0.0),
                                "pnl_points": float(r.get("idx_pts") or 0.0),
                                "pnl_rupees": float(r.get("opt_net_inr") or 0.0),
                                "reason": str(r.get("reason") or ""),
                                "shadow": (
                                    f"E3:{r.get('e3_idx_pts','')}p ({r.get('e3_exit_reason','')}) | "
                                    f"E4:{r.get('e4_idx_pts','')}p ({r.get('e4_exit_reason','')})"
                                ) if r.get("e3_exit_reason") or r.get("e4_exit_reason") else "",
                            })
                except Exception:
                    pass
            # 2. orderflow forward_trades.csv
            p_of = ROOT / "paper" / "orderflow" / "forward_trades.csv"
            if p_of.exists():
                try:
                    with p_of.open("r", encoding="utf-8", errors="replace") as f:
                        for r in _csv.DictReader(f):
                            pts = float(r.get("pnl_points") or 0.0)
                            trades.append({
                                "date": str(r.get("date") or ""),
                                "strategy_id": str(r.get("strategy_id") or ""),
                                "side": str(r.get("side") or ""),
                                "spot_strike": str(r.get("spot_strike") or ""),
                                "entry_time": str(r.get("entry_time") or ""),
                                "exit_time": str(r.get("exit_time") or ""),
                                "entry_price": float(r.get("entry_price") or 0.0),
                                "exit_price": float(r.get("exit_price") or 0.0),
                                "pnl_points": pts,
                                "pnl_rupees": round(pts * 0.50 * 65.0, 0),
                                "reason": str(r.get("reason") or ""),
                                "shadow": "",
                            })
                except Exception:
                    pass
            trades.sort(key=lambda x: (x["date"], x["entry_time"]), reverse=True)

            # Summary per strategy
            strat_rows = []
            for sid, label in of_ids:
                sub = [t for t in trades if t["strategy_id"] == sid]
                wins = sum(1 for t in sub if t["pnl_points"] > 0)
                en = bool(setups_cfg.get(sid, sid != "futures_vwap_1sd_cvd" and sid != "futures_pdh_pdl_absorption"))
                md = str(modes_cfg.get(sid) or "paper").upper()
                strat_rows.append({
                    "id": sid,
                    "label": label,
                    "enabled": en,
                    "mode": "OFF" if not en else md,
                    "trades": len(sub),
                    "today_trades": sum(1 for t in sub if t["date"] == today_s),
                    "wins": wins,
                    "win_rate": round(100.0 * wins / len(sub), 1) if sub else 0.0,
                    "net_points": round(sum(t["pnl_points"] for t in sub), 2),
                    "net_rupees": round(sum(t["pnl_rupees"] for t in sub), 0),
                })

            # Latest futures bar summary (today)
            bar_info: dict = {"count": 0, "first_hm": "", "last_hm": "", "last_close": 0.0, "total_vol": 0.0, "vwap": 0.0, "cvd_pol": 0.0}
            for bp in (ROOT / "paper" / "orderflow" / f"bars_{today_s}.csv", ROOT / "paper" / "vwap_cvd_b1m" / f"bars_{today_s}.csv"):
                if bp.exists():
                    try:
                        with bp.open("r", encoding="utf-8", errors="replace") as f:
                            rows = list(_csv.DictReader(f))
                        if rows:
                            pv = vv = cvd_p = 0.0
                            for r in rows:
                                o_ = float(r.get("Open") or 0); h_ = float(r.get("High") or 0)
                                l_ = float(r.get("Low") or 0); c_ = float(r.get("Close") or 0)
                                v_ = float(r.get("Volume") or 0)
                                pv += ((h_ + l_ + c_) / 3.0) * v_
                                vv += v_
                                if c_ > o_: cvd_p += v_
                                elif c_ < o_: cvd_p -= v_
                            bar_info = {
                                "count": len(rows),
                                "first_hm": str(rows[0].get("Timestamp") or "")[11:16],
                                "last_hm": str(rows[-1].get("Timestamp") or "")[11:16],
                                "last_close": round(float(rows[-1].get("Close") or 0), 2),
                                "total_vol": round(vv, 0),
                                "vwap": round(pv / vv, 2) if vv > 0 else 0.0,
                                "cvd_pol": round(cvd_p, 0),
                            }
                            break
                    except Exception:
                        pass

            of_logs = [
                ln for ln in _read_recent_logs(limit=400)
                if ("ORDERFLOW" in ln or "VWAP_CVD_B1M" in ln)
            ][-40:]

            self._send_json(200, {
                "ok": True,
                "date": today_s,
                "symbol": str((cfg.get("vwap_cvd_b1m_settings") or {}).get("fut_symbol") or "NIFTY27JANFUT"),
                "bars": bar_info,
                "strategies": strat_rows,
                "trades": trades[:100],
                "recent_logs": of_logs,
            })
            return

        if parsed_path == "/api/state":
            tok = kotak_token_status(auto_login=False)
            if not tok.get("valid"):
                _BROKER_CACHE["funds"] = {"ok": False}
                _BROKER_CACHE["mtm"] = 0.0
                _BROKER_CACHE["positions"] = []
                _BROKER_CACHE["orders"] = []
                _BROKER_CACHE["broker_trades"] = []

            funds = _BROKER_CACHE["funds"]
            mtm_pnl = _BROKER_CACHE["mtm"]
            positions = _BROKER_CACHE["positions"]
            b_orders = list(_BROKER_CACHE.get("orders") or [])
            b_trades = list(_BROKER_CACHE.get("broker_trades") or [])
            csv_trades = _read_today_trades()
            csv_orders = _read_today_api_orders()
            is_paper_mode = str(os.getenv("TRADING_MODE", "paper")).strip().lower() != "live"
            # Canonical single-list dedup: prefer strategy CSV rows over synthetic kotak_live rows
            if is_paper_mode:
                merged_trades = csv_trades
            else:
                merged_trades = list(csv_trades)
                owned_keys = {
                    (str(r.get("option_symbol") or r.get("option") or "").strip().upper(), str(r.get("entry") or r.get("entry_time") or "").strip()[:5])
                    for r in csv_trades
                }
                owned_open_syms = {
                    str((e.get("active_position") if isinstance(e, dict) else getattr(e, "active_position", None) or {}).get("option_symbol") or "").strip().upper()
                    for e in _ENGINES_REF.values()
                }
                for bt in (b_trades or []):
                    bsym = str(bt.get("option_symbol") or bt.get("option") or bt.get("symbol") or "").strip().upper()
                    bet = str(bt.get("entry") or bt.get("entry_time") or "").strip()[:5]
                    if (bsym, bet) in owned_keys:
                        continue
                    if bt.get("is_open") and bsym in owned_open_syms:
                        continue
                    merged_trades.append(bt)
            if b_orders:
                rejected_sim = [o for o in csv_orders if "REJECTED_SIM" in str(o.get("status", ""))]
                merged_orders = b_orders + rejected_sim
            else:
                merged_orders = csv_orders
            locked, _ = is_risk_locked()
            env_safe = {k: os.getenv(k, "") for k in _ENV_SAFE_KEYS}
            broker_pos_map = {
                str(bp.get("symbol") or "").strip().upper(): bp
                for bp in (positions or [])
                if bp.get("symbol")
            }
            running_strategy = []
            for sym_key, eng in _ENGINES_REF.items():
                pos = eng.get("active_position") if isinstance(eng, dict) else getattr(eng, "active_position", None)
                if pos:
                    lot_sz = getattr(eng, "lot_size", 65 if sym_key in ("nifty", "midpoint") else 20)
                    lots = int(pos.get("base_lots", 1)) + (1 if pos.get("pyramided") else 0)
                    opt_sym = str(pos.get("option_symbol") or pos.get("option") or "")
                    bp = broker_pos_map.get(opt_sym.strip().upper()) if is_live else None
                    real_rs = float(bp["pnl"]) if (bp and bp.get("pnl") is not None) else pos.get("real_pnl_rs", 0.0)
                    running_strategy.append({
                        "index": sym_key.upper(),
                        "side": pos.get("side"),
                        "option": opt_sym,
                        "qty": lots * lot_sz,
                        "entry_price": float(bp.get("buy_avg") or 0) if (bp and float(bp.get("buy_avg") or 0) > 0) else (pos.get("option_entry_price") or pos.get("entry_price")),
                        "pnl_rs": real_rs,
                        "sl": pos.get("current_sl"),
                    })
            self._send_json(200, {
                "kotak": tok,
                "telegram_configured": is_configured(),
                "funds": funds,
                "mtm_pnl": mtm_pnl,
                "positions": positions,
                "scalp_monitors": _SCALP_MONITORS,
                "running_strategy": running_strategy,
                "risk_locked": locked,
                "paused": STOP_FILE.exists(),
                "env": env_safe,
                "portfolio": json.loads(PORTFOLIO_PATH.read_text(encoding="utf-8")) if PORTFOLIO_PATH.exists() else {},
                "quotes": _get_latest_market_quotes(allow_rest=False),
                "trades": merged_trades,
                "api_orders": merged_orders,
                "telemetry": _TELEMETRY_REF,
                "dual_gate": {"armed": _DUAL_REF.get("armed", {}), "confirmed": _DUAL_REF.get("confirmed")},
                "checks": _build_health_checks(tok, locked),
            })
            return

        if parsed_path == "/api/performance":
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            month_str = str((qs.get("month") or [""])[0]).strip()
            self._send_json(200, _read_calendar_performance(month_str))
            return

        if parsed_path == "/api/performance/trades":
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            self._send_json(200, _read_ledger_trades(
                str((qs.get("date") or [""])[0]),
                str((qs.get("mode") or [""])[0]),
                str((qs.get("strategy") or [""])[0]),
                str((qs.get("symbol") or [""])[0]),
            ))
            return

        if self.path.startswith("/api/scalp/expiries"):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            sym = str((qs.get("symbol") or ["SENSEX"])[0]).strip().upper()
            self._send_json(200, {"ok": True, "symbol": sym, "expiries": _get_available_expiries(sym)})
            return

        if self.path.startswith("/api/scalp/quote"):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            sym = str((qs.get("symbol") or ["SENSEX"])[0]).strip().upper()
            expiry = str((qs.get("expiry") or [""])[0]).strip() or None
            try:
                strike = int(float((qs.get("strike") or ["84500"])[0]))
            except Exception:
                strike = 84500 if sym == "SENSEX" else 25950
            ce_q, pe_q = get_live_option_pair_ltp(sym, strike, expiry_date=expiry, bypass_cache=False, allow_reconnect=False)
            self._send_json(200, {
                "ok": bool(ce_q or pe_q),
                "symbol": sym,
                "strike": strike,
                "expiry": expiry,
                "ce": ce_q or {"symbol": f"{sym} {strike} CE", "ltp": 0.0},
                "pe": pe_q or {"symbol": f"{sym} {strike} PE", "ltp": 0.0},
            })
            return

        if parsed_path == "/api/status":
            tok = kotak_token_status(auto_login=False)
            locked, lock_info = is_risk_locked()
            from risk_guardian import get_guardian_config
            rg_cfg = get_guardian_config()
            funds_cache = _BROKER_CACHE.get("funds") or {}
            avail_cap = float(funds_cache.get("available_equity_funds") or funds_cache.get("available_balance") or 0.0) if funds_cache.get("ok") else 0.0
            open_bal = _get_today_opening_balance()
            max_allowed_lots, eff_cap, cap_per_lot = get_max_allowed_lots(open_bal or (avail_cap if avail_cap > 0 else None))
            open_pos_list = _BROKER_CACHE.get("positions") or []
            open_lots = sum(
                round(abs(int(p.get("net_qty") or 0)) / max(1, int(p.get("lot_size") or (20 if "SENSEX" in str(p.get("symbol") or "").upper() else 65))), 2)
                for p in open_pos_list
                if abs(int(p.get("net_qty") or 0)) > 0
            )
            quotes = _get_latest_market_quotes(allow_rest=False)
            mtm_pnl = float(_BROKER_CACHE.get("mtm") or 0.0)
            today_s = datetime.now(IST).strftime("%Y-%m-%d")
            now_s = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
            hhmm_s = datetime.now(IST).strftime("%H:%M")
            self._send_json(200, {
                "today": today_s,
                "now": now_s,
                "strategy_state": copy.deepcopy(_TELEMETRY_REF),
                "market_open_day": is_market_hours(),
                "mode": str(os.getenv("TRADING_MODE", "paper")).upper(),
                "killed": STOP_FILE.exists(),
                "daily_loss_limit": rg_cfg["daily_loss_limit"],
                "kotak_mtm": round(mtm_pnl, 2),
                "token": {"valid": bool(tok.get("valid")), "ucc": tok.get("ucc"), **tok},
                "kotak": {"connected": bool(tok.get("valid")), "ucc": tok.get("ucc"), **tok},
                "last_tick": {
                    "ltp": quotes.get("nifty", {}).get("ltp"),
                    "change": quotes.get("nifty", {}).get("change"),
                    "per_change": quotes.get("nifty", {}).get("per_change"),
                    "time": hhmm_s,
                },
                "sensex_last_tick": {
                    "ltp": quotes.get("sensex", {}).get("ltp"),
                    "change": quotes.get("sensex", {}).get("change"),
                    "per_change": quotes.get("sensex", {}).get("per_change"),
                    "time": hhmm_s,
                },
                "quotes": quotes,
                "risk_guardian": {
                    "status": "LOCKED" if locked else "ACTIVE",
                    "is_locked": locked,
                    "lock_info": lock_info,
                    "enabled": rg_cfg["enabled"],
                    "daily_loss_limit": rg_cfg["daily_loss_limit"],
                    "per_trade_loss_limit": rg_cfg.get("per_trade_loss_limit", 1000.0),
                    "per_trade_loss_pct": rg_cfg.get("per_trade_loss_pct", 0.0),
                    "per_trade_auto_cut": rg_cfg.get("per_trade_auto_cut", False),
                    "max_allowed_lots": max_allowed_lots,
                    "open_lots": round(open_lots, 2),
                    "capital_per_lot": cap_per_lot,
                    "effective_capital": eff_cap,
                    "remaining_buffer": max(0.0, rg_cfg["daily_loss_limit"] + mtm_pnl),
                },
            })
            return

        if parsed_path == "/api/day":
            qs = parse_qs(urlparse(self.path).query)
            sym = str((qs.get("symbol") or ["NIFTY"])[0]).strip().upper()
            d_str = str((qs.get("date") or [""])[0]).strip()
            self._send_json(200, _read_day_candles(sym, d_str))
            return

        if parsed_path == "/api/strategy-telemetry":
            self._send_json(200, {
                "now": datetime.now(IST).strftime("%H:%M:%S"),
                "state": copy.deepcopy(_TELEMETRY_REF),
                "dual_gate": {"armed": _DUAL_REF.get("armed", {}), "confirmed": _DUAL_REF.get("confirmed")},
                "logs": _read_telemetry_logs(50),
            })
            return

        if parsed_path == "/api/trades":
            open_b = _format_open_broker_trades()
            b_trades = list(_BROKER_CACHE.get("broker_trades") or [])
            c_trades = _read_today_trades()
            self._send_json(200, open_b + b_trades + c_trades)
            return

        if parsed_path == "/api/settings":
            env_safe = {k: os.getenv(k, "") for k in _ENV_SAFE_KEYS}
            _pp = _active_portfolio_path()
            port_cfg = json.loads(_pp.read_text(encoding="utf-8")) if _pp.exists() else {}
            tok_st = kotak_token_status(auto_login=False)
            r_locked, _ = is_risk_locked()
            from strategy_registry import get_strategy_catalog
            _catalog = get_strategy_catalog(port_cfg)
            self._send_json(200, {
                "ok": True,
                "env": env_safe,
                "portfolio": port_cfg,
                "strategy_catalog": _catalog,
                "strategy_modes": {s["id"]: s.get("mode") or "global" for s in _catalog},
                "checks": _build_health_checks(tok_st, r_locked),
            })
            return

        if parsed_path == "/api/positions":
            mtm_pnl = float(_BROKER_CACHE.get("mtm") or 0.0)
            open_pos = _BROKER_CACHE.get("positions") or []
            running = sum(float(p.get("unrealized_pnl", p.get("pnl", 0.0)) or 0.0) for p in open_pos)
            realized = mtm_pnl - running
            self._send_json(200, {
                "ok": True,
                "open_positions": open_pos,
                "closed_positions": [],
                "summary": {
                    "net_pnl": round(mtm_pnl, 2),
                    "realized_pnl": round(realized, 2),
                    "unrealized_pnl": round(running, 2),
                },
            })
            return

        if parsed_path == "/api/funds":
            funds = _BROKER_CACHE.get("funds") or {"ok": False}
            self._send_json(200, funds)
            return

        if parsed_path == "/api/manual-options":
            qs = parse_qs(urlparse(self.path).query)
            sym = str((qs.get("symbol") or ["SENSEX"])[0]).strip().upper()
            q_now = _get_latest_market_quotes(allow_rest=False)
            spot = float((q_now.get("sensex" if sym == "SENSEX" else "nifty", {}) or {}).get("ltp") or (83600.0 if sym == "SENSEX" else 25650.0))
            step = 100 if sym == "SENSEX" else 50
            atm = int(round(spot / step) * step)
            strikes = [atm + i * step for i in range(-15, 16)]
            lot_sz = 20 if sym == "SENSEX" else 65
            exps = [{"expiry": e, "lot_size": lot_sz, "strikes": strikes} for e in _get_available_expiries(sym, atm_strike=atm, allow_rest=False)]
            if sym not in _EXPIRY_CACHE:
                threading.Thread(target=_get_available_expiries, args=(sym, atm, True), daemon=True).start()
            self._send_json(200, {"ok": True, "symbol": sym, "spot": spot, "atm": atm, "expiries": exps})
            return

        if parsed_path == "/api/manual-quote":
            qs = parse_qs(urlparse(self.path).query)
            sym = str((qs.get("symbol") or ["SENSEX"])[0]).strip().upper()
            expiry = str((qs.get("expiry") or [""])[0]).strip() or None
            try:
                strike = int(float((qs.get("strike") or ["83600"])[0]))
            except Exception:
                strike = 83600 if sym == "SENSEX" else 25650
            q_key = (sym, strike, expiry or "")
            q_now = time.time()
            q_cached = _MANUAL_QUOTE_CACHE.get(q_key)
            if q_cached and (q_now - q_cached[0]) < 0.4:
                self._send_json(200, q_cached[1])
                return
            ce_q, pe_q = None, None
            try:
                fut = _get_quote_http_pool().submit(get_live_option_pair_ltp, sym, strike, expiry, False, False)
                ce_q, pe_q = fut.result(timeout=2.5)
            except Exception:
                if q_cached:
                    self._send_json(200, q_cached[1])
                    return
            payload = {
                "ok": bool(ce_q or pe_q),
                "symbol": sym,
                "strike": strike,
                "expiry": expiry,
                "ce": ce_q or {"symbol": f"{sym} {strike} CE", "ltp": 0.0},
                "pe": pe_q or {"symbol": f"{sym} {strike} PE", "ltp": 0.0},
            }
            _MANUAL_QUOTE_CACHE[q_key] = (q_now, payload)
            self._send_json(200, payload)
            return

        if self.path == "/api/test-roundtrip":
            code, payload = _handle_test_roundtrip(data)
            self._send_json(code, payload)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            self._send_json(400, {"ok": False, "error": "Invalid JSON"})
            return

        if self.path in ("/api/auth/unlock", "/api/auth/login"):
            active_pin = _get_active_pin()
            if not active_pin:
                self._send_json(200, {"ok": True, "pin_configured": False})
                return
            client_ip = (self.client_address[0] if self.client_address else "unknown")
            fails, locked_until = _PIN_FAILS.get(client_ip, (0, 0.0))
            now_ts = time.time()
            if locked_until > now_ts:
                wait_s = int(locked_until - now_ts) + 1
                self._send_json(429, {"ok": False, "error": f"Too many attempts. Try again in {wait_s}s."})
                return
            pin = str(data.get("pin", "")).strip()
            if pin and hmac.compare_digest(pin, active_pin):
                _PIN_FAILS.pop(client_ip, None)
                tok = secrets.token_urlsafe(32)
                _PANEL_SESSIONS[tok] = now_ts + _SESSION_TTL_SEC
                _save_sessions()
                cookie = f"tr_session={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={_SESSION_TTL_SEC}"
                self._send_json(200, {"ok": True, "locked": False, "token": tok}, extra_headers={"Set-Cookie": cookie})
            else:
                fails += 1
                lock_until = (now_ts + 30.0) if fails >= 5 else 0.0
                _PIN_FAILS[client_ip] = (0 if fails >= 5 else fails, lock_until)
                self._send_json(401, {"ok": False, "error": "Incorrect Kotak Neo PIN."})
            return

        if self.path == "/api/auth/lock":
            tok = _extract_session_token(self.headers.get("Cookie", ""))
            if tok:
                _PANEL_SESSIONS.pop(tok, None)
                _save_sessions()
            self._send_json(
                200,
                {"ok": True, "locked": bool(_get_active_pin())},
                extra_headers={"Set-Cookie": "tr_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
            )
            return

        if not self._is_authorized():
            self._send_json(401, {"ok": False, "locked": True, "error": "Kotak Neo PIN required"})
            return

        if self.path == "/api/swing/scan":
            from swing.swing_runner import run_swing_cycle
            self._send_json(200, run_swing_cycle())
            return

        if self.path == "/api/update/apply":
            import subprocess as _sp
            if not (ROOT / ".git").exists():
                self._send_json(400, {"ok": False, "error": "Not a git deployment."})
                return
            try:
                from github_backup import backup_client_data as _bkp
                _bkp("pre_update")
            except Exception:
                pass
            try:
                f_res = _sp.run(["git", "fetch", "origin", "main"], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
                if f_res.returncode != 0:
                    self._send_json(500, {"ok": False, "error": (f_res.stderr or f_res.stdout or "git fetch failed").strip()})
                    return
                r_res = _sp.run(["git", "reset", "--hard", "origin/main"], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
                if r_res.returncode != 0:
                    self._send_json(500, {"ok": False, "error": (r_res.stderr or r_res.stdout or "git reset failed").strip()})
                    return
                new_sha = (_sp.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=5).stdout or "").strip()
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
                return

            setattr(type(self), "_update_cache", {"ts": 0.0, "data": None})
            self._send_json(200, {"ok": True, "sha": new_sha, "message": f"Updated to {new_sha}. Restarting server..."})

            def _delayed_restart() -> None:
                time.sleep(1.5)
                try:
                    # On Linux OCI with systemd, try passwordless restart first
                    if sys.platform != "win32":
                        rc = _sp.call(["sudo", "-n", "systemctl", "restart", "trading-engine"], timeout=10)
                        if rc == 0:
                            return
                except Exception:
                    pass
                # Fallback: exit cleanly so systemd (Restart=always) or watch_server.py restarts us
                os._exit(0)

            threading.Thread(target=_delayed_restart, daemon=True, name="self-update-restart").start()
            return

        if self.path == "/api/swing/config":
            from swing.swing_runner import update_swing_config
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            self._send_json(200, update_swing_config(body if isinstance(body, dict) else {}))
            return

        if self.path in ("/api/auth/reset_pin", "/api/auth/factory_reset"):
            expected_ucc = (os.getenv("NEO_UCC") or "").strip()
            confirm_id = str(data.get("confirm_client_id") or "").strip()
            if expected_ucc:
                if confirm_id.upper() != expected_ucc.upper():
                    self._send_json(400, {"ok": False, "message": "Client ID (Kotak UCC) does not match. Full reset cancelled."})
                    return
            elif confirm_id.upper() != "RESET":
                self._send_json(400, {"ok": False, "message": "Type RESET to confirm full reset."})
                return
            _update_env_file({
                "NEO_CONSUMER_KEY": "",
                "NEO_UCC": "",
                "NEO_MOBILE_NUMBER": "",
                "NEO_MPIN": "",
                "NEO_TOTP_SECRET": "",
                "PANEL_PIN": "",
                "WEB_PANEL_PIN": "",
                "TELEGRAM_BOT_TOKEN": "",
                "TELEGRAM_CHAT_ID": "",
                "ACCOUNT_CAPITAL": "25000",
                "TRADING_MODE": "paper",
            })
            for cfg_f in (
                ROOT / "kotak_token.json",
                ROOT / "telegram_config.json",
                ROOT / "RISK_LOCK.json",
                ROOT / "STOP_TRADING",
                _SESSIONS_PATH,
            ):
                if cfg_f.exists():
                    try:
                        cfg_f.unlink()
                    except Exception:
                        pass
            for data_dir in (ROOT / "data", ROOT / "paper", ROOT / "logs"):
                if data_dir.exists():
                    for f in data_dir.rglob("*"):
                        if f.is_file():
                            try:
                                if f.name == "engine.log":
                                    f.write_text("", encoding="utf-8")
                                else:
                                    f.unlink()
                            except Exception:
                                pass
            _SCALP_MONITORS.clear()
            _PANEL_SESSIONS.clear()
            _save_sessions()
            _BROKER_CACHE["funds"] = {"ok": False}
            _BROKER_CACHE["mtm"] = 0.0
            _BROKER_CACHE["positions"] = []
            _BROKER_CACHE["orders"] = []
            _BROKER_CACHE["broker_trades"] = []
            _BROKER_CACHE["ts"] = 0.0
            _INDEX_QUOTE_CACHE["ts"] = 0.0
            _INDEX_QUOTE_CACHE["data"] = {}
            for eng in (_ENGINES_REF or {}).values():
                if eng is None:
                    continue
                for attr, val in (("active_position", None), ("trades_today", []), ("daily_pnl", 0.0)):
                    if hasattr(eng, attr):
                        try:
                            setattr(eng, attr, list(val) if isinstance(val, list) else val)
                        except Exception:
                            pass
            if isinstance(_DUAL_REF, dict):
                for key in ("trades", "closed_trades", "orders"):
                    if isinstance(_DUAL_REF.get(key), list):
                        _DUAL_REF[key].clear()
            self._send_json(
                200,
                {"ok": True, "pin_configured": False, "message": "Full reset complete. All balances, trades, logs, and credentials cleared."},
                extra_headers={"Set-Cookie": "tr_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
            )
            return

        if self.path == "/api/settings":
            try:
                env_updates = data.get("env") or {}
                new_session_cookie = None
                if env_updates:
                    clean_updates = {k: str(v) for k, v in env_updates.items() if str(v).strip() != ""}
                    currently_blocked = os.getenv("NO_MANUAL_TRADES", "true").strip().lower() in ("1", "true", "yes", "on")
                    if currently_blocked and clean_updates.get("NO_MANUAL_TRADES", "").strip().lower() == "false":
                        if is_market_hours():
                            self._send_json(403, {"ok": False, "message": "Locked during live market hours (09:14–15:35 IST). No Manual Trades cannot be disabled while market is open."})
                            return
                        if str(data.get("no_manual_unlock") or "").strip() != "ALLOW MANUAL TRADES":
                            self._send_json(403, {"ok": False, "message": "To disable No Manual Trades, type exact confirmation: ALLOW MANUAL TRADES"})
                            return
                    _update_env_file(clean_updates)
                    if any(k in clean_updates for k in ("NEO_MPIN", "PANEL_PIN", "WEB_PANEL_PIN", "KOTAK_MPIN")):
                        _PANEL_SESSIONS.clear()
                        tok = secrets.token_urlsafe(32)
                        _PANEL_SESSIONS[tok] = time.time() + _SESSION_TTL_SEC
                        _save_sessions()
                        new_session_cookie = f"tr_session={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={_SESSION_TTL_SEC}"
                    if "STRIKE_MODE" in clean_updates:
                        for eng in _ENGINES_REF.values():
                            if hasattr(eng, "strike_mode"):
                                eng.strike_mode = clean_updates["STRIKE_MODE"].strip().lower()
                    if "SENSEX_STRIKE_MODE" in clean_updates and "sensex" in _ENGINES_REF:
                        _ENGINES_REF["sensex"].strike_mode = clean_updates["SENSEX_STRIKE_MODE"].strip().lower()
                    if "NIFTY_STRIKE_MODE" in clean_updates and "nifty" in _ENGINES_REF:
                        _ENGINES_REF["nifty"].strike_mode = clean_updates["NIFTY_STRIKE_MODE"].strip().lower()
                    if "EXPIRY_MODE" in clean_updates or "ROLLOVER_DTE" in clean_updates:
                        try:
                            from option_pricing import clear_scrip_cache
                            clear_scrip_cache()
                        except Exception:
                            pass
                    if "SIZING_MODE" in clean_updates:
                        for eng in _ENGINES_REF.values():
                            if hasattr(eng, "sizing_mode"):
                                eng.sizing_mode = clean_updates["SIZING_MODE"].strip().lower()
                    if "ACCOUNT_CAPITAL" in clean_updates:
                        try:
                            cap_val = float(clean_updates["ACCOUNT_CAPITAL"])
                            for eng in _ENGINES_REF.values():
                                if hasattr(eng, "account_capital"):
                                    eng.account_capital = cap_val
                        except ValueError:
                            pass
                    if "CAPITAL_PER_LOT" in clean_updates:
                        try:
                            cpl_val = float(clean_updates["CAPITAL_PER_LOT"])
                            for eng in _ENGINES_REF.values():
                                if hasattr(eng, "capital_per_lot"):
                                    eng.capital_per_lot = cpl_val
                        except ValueError:
                            pass
                    if "MAX_LOTS_CAP" in clean_updates:
                        try:
                            mlc_val = int(clean_updates["MAX_LOTS_CAP"])
                            for eng in _ENGINES_REF.values():
                                if hasattr(eng, "max_lots_cap"):
                                    eng.max_lots_cap = mlc_val
                        except ValueError:
                            pass
                    if "TRADING_LOTS" in clean_updates:
                        try:
                            new_lots = int(clean_updates["TRADING_LOTS"])
                            for ek, eng in _ENGINES_REF.items():
                                if ek in ("nifty", "sensex") and hasattr(eng, "lots"):
                                    eng.lots = new_lots
                        except ValueError:
                            pass
                    if "EXPIRY_LOTS" in clean_updates:
                        try:
                            exp_lots = max(1, int(clean_updates["EXPIRY_LOTS"]))
                            for ek in ("nifty_expiry", "sensex_expiry"):
                                eng = _ENGINES_REF.get(ek)
                                if eng and hasattr(eng, "lots"):
                                    eng.lots = exp_lots
                        except ValueError:
                            pass
                    if "EXPIRY_STRIKE_MODE" in clean_updates:
                        sm = clean_updates["EXPIRY_STRIKE_MODE"].strip().lower() or "atm"
                        for ek in ("nifty_expiry", "sensex_expiry"):
                            eng = _ENGINES_REF.get(ek)
                            if eng and hasattr(eng, "strike_mode"):
                                eng.strike_mode = sm
                    if "EXPIRY_NIFTY_TARGET_PTS" in clean_updates:
                        try:
                            t_pts = float(clean_updates["EXPIRY_NIFTY_TARGET_PTS"])
                            eng = _ENGINES_REF.get("nifty_expiry")
                            if eng and hasattr(eng, "target_pts"):
                                eng.target_pts = t_pts if t_pts > 0 else None
                        except ValueError:
                            pass
                    if "EXPIRY_MAX_ENTRY_PREMIUM" in clean_updates:
                        try:
                            mp = float(clean_updates["EXPIRY_MAX_ENTRY_PREMIUM"])
                            eng = _ENGINES_REF.get("nifty_expiry")
                            if eng and hasattr(eng, "max_entry_premium"):
                                eng.max_entry_premium = max(0.0, mp)
                        except ValueError:
                            pass
                    if "EXPIRY_SENSEX_TARGET_PTS" in clean_updates:
                        try:
                            t_pts = float(clean_updates["EXPIRY_SENSEX_TARGET_PTS"])
                            eng = _ENGINES_REF.get("sensex_expiry")
                            if eng and hasattr(eng, "target_pts"):
                                eng.target_pts = t_pts if t_pts > 0 else None
                        except ValueError:
                            pass
                    if "ENABLE_EMA200_RETEST_ADDON" in clean_updates:
                        er_on = clean_updates["ENABLE_EMA200_RETEST_ADDON"].strip().lower() in ("1", "true", "yes", "on")
                        for eng in _ENGINES_REF.values():
                            if hasattr(eng, "ema200_retest_addon"):
                                eng.ema200_retest_addon = er_on
                    if "EMA200_RETEST_WICK_SL" in clean_updates:
                        er_sl_on = clean_updates["EMA200_RETEST_WICK_SL"].strip().lower() in ("1", "true", "yes", "on")
                        for eng in _ENGINES_REF.values():
                            if hasattr(eng, "ema200_retest_wick_sl"):
                                eng.ema200_retest_wick_sl = er_sl_on
                    if "EMA200_RETEST_SIDE" in clean_updates:
                        er_side = clean_updates["EMA200_RETEST_SIDE"].strip().upper() or "PUT"
                        for eng in _ENGINES_REF.values():
                            if hasattr(eng, "ema200_retest_side"):
                                eng.ema200_retest_side = er_side
                    if "EMA200_RETEST_CUTOFF" in clean_updates:
                        er_cut = clean_updates["EMA200_RETEST_CUTOFF"].strip()[:5] or "14:30"
                        for eng in _ENGINES_REF.values():
                            if hasattr(eng, "ema200_retest_cutoff"):
                                eng.ema200_retest_cutoff = er_cut

                    neo_changed = any(k.startswith("NEO_") for k in clean_updates)
                    tg_changed = any(k.startswith("TELEGRAM_") for k in clean_updates)

                    if neo_changed:
                        reset_kotak_session()
                        k_res = kotak_login()
                        if not k_res.get("ok"):
                            self._send_json(200, {"ok": False, "message": f"Credentials saved, but Kotak login failed: {k_res.get('error')}"})
                            return

                    if tg_changed:
                        from telegram_bot import start_telegram_bot
                        if not any(t.name == "telegram-bot" and t.is_alive() for t in threading.enumerate()):
                            start_telegram_bot()
                        if is_configured():
                            send_telegram_message("✅ <b>Credentials Updated</b>: Engine reconnected.", blocking=False)

                port_updates = data.get("portfolio") or {}
                if port_updates:
                    try:
                        _pp = _active_portfolio_path()
                        pcfg = json.loads(_pp.read_text(encoding="utf-8")) if _pp.exists() else {}
                        if isinstance(port_updates.get("setups"), dict):
                            merged_setups = dict(pcfg.get("setups") or {})
                            merged_setups.update(port_updates["setups"])
                            port_updates = {**port_updates, "setups": merged_setups}
                        if isinstance(port_updates.get("modes"), dict):
                            merged_modes = dict(pcfg.get("modes") or {})
                            for mk, mv in port_updates["modes"].items():
                                mv_n = str(mv or "global").strip().lower()
                                if mv_n in ("global", "paper", "live"):
                                    merged_modes[str(mk)] = mv_n
                            port_updates = {**port_updates, "modes": merged_modes}
                        pcfg.update(port_updates)
                        for ek, pk in (("nifty", "nifty_trailing_mode"), ("sensex", "sensex_trailing_mode")):
                            tm_val = port_updates.get(pk) or port_updates.get("trailing_mode")
                            if tm_val and ek in _ENGINES_REF and hasattr(_ENGINES_REF[ek], "trailing_mode"):
                                _ENGINES_REF[ek].trailing_mode = str(tm_val).strip().lower()
                        DATA_PORTFOLIO_PATH.parent.mkdir(parents=True, exist_ok=True)
                        with tempfile.NamedTemporaryFile("w", dir=DATA_PORTFOLIO_PATH.parent, encoding="utf-8", delete=False) as tmp:
                            json.dump(pcfg, tmp, indent=2)
                        try:
                            os.replace(tmp.name, DATA_PORTFOLIO_PATH)
                        finally:
                            Path(tmp.name).unlink(missing_ok=True)
                    except Exception as exc:
                        logger.warning(f"Failed to update portfolio_config.json: {exc}")
                        raise

                hdrs = {"Set-Cookie": new_session_cookie} if new_session_cookie else None
                self._send_json(200, {"ok": True, "message": "Settings saved and applied live!"}, extra_headers=hdrs)
            except Exception as exc:
                self._send_json(500, {"ok": False, "message": f"Save failed: {exc}"})
            return

        if self.path == "/api/auth/logout":
            self._send_json(200, {"ok": True})
            return

        if self.path in ("/api/kill-switch/on", "/api/kill-switch/off"):
            if self.path.endswith("/on"):
                STOP_FILE.write_text("paused_via_react_ui\n", encoding="utf-8")
                self._send_json(200, {"ok": True, "killed": True, "message": "Trading PAUSED."})
            else:
                if STOP_FILE.exists():
                    STOP_FILE.unlink()
                self._send_json(200, {"ok": True, "killed": False, "message": "Trading RESUMED."})
            return

        if self.path == "/api/emergency-kill":
            confirm = str(data.get("confirm") or "").strip().upper()
            if confirm != "KILL":
                self._send_json(400, {"ok": False, "error": "Confirmation required: type KILL exactly."})
                return
            ts_kill = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
            STOP_FILE.write_text(f"emergency_kill_{ts_kill}\n", encoding="utf-8")
            squared_off = 0
            err_msg = ""
            try:
                _, open_pos = fetch_kotak_mtm_and_positions()
                squared_off = len(open_pos)
                if open_pos:
                    square_off_all_kotak_positions(open_pos, "EMERGENCY_KILL")
                _SCALP_MONITORS.clear()
            except Exception as exc:
                err_msg = str(exc)
            summary_msg = (
                f"Trading FROZEN & squared off {squared_off} live position(s)."
                if not err_msg
                else f"Trading FROZEN, square-off error: {err_msg} — verify in Kotak app immediately!"
            )
            try:
                if is_configured():
                    notify_system("EMERGENCY KILL ACTIVATED", f"{summary_msg}\nTime: {ts_kill}")
            except Exception:
                pass
            logger.warning(f"[EMERGENCY_KILL] {summary_msg}")
            self._send_json(200, {
                "ok": not bool(err_msg),
                "killed": True,
                "squared_off": squared_off,
                "message": summary_msg,
            })
            return

        if self.path == "/api/risk-guardian/reset":
            from risk_guardian import clear_risk_lock
            clear_risk_lock()
            self._send_json(200, {"ok": True, "message": "Risk Guardian lock cleared."})
            return

        if self.path == "/api/exit-all":
            _, open_pos = fetch_kotak_mtm_and_positions()
            square_off_all_kotak_positions(open_pos, "REACT_EXIT_ALL")
            _SCALP_MONITORS.clear()
            self._send_json(200, {"ok": True, "message": f"Squared off {len(open_pos)} position(s)."})
            return

        if self.path == "/api/exit-position":
            sym = str(data.get("symbol", "")).strip()
            qty = abs(int(data.get("qty") or 0))
            side_str = str(data.get("side", "SELL")).upper()
            side = 1 if side_str == "BUY" else -1
            prod = str(data.get("product") or "NRML")
            ex_seg = str(data.get("exchange_segment") or data.get("exchange") or "") or None
            if not sym or qty <= 0:
                self._send_json(400, {"ok": False, "message": "Symbol and qty required"})
                return
            try:
                oid, fill_px = place_kotak_order(symbol=sym, qty=qty, side=side, product=prod, exchange_segment=ex_seg)
                _SCALP_MONITORS.pop(sym, None)
                self._send_json(200, {"ok": True, "order_id": oid, "fill_price": fill_px, "message": f"Exited {sym} (#{oid})"})
            except Exception as exc:
                self._send_json(200, {"ok": False, "message": f"Exit failed: {exc}"})
            return

        if self.path == "/api/action":
            action = str(data.get("action", "")).lower()
            if action == "pause":
                STOP_FILE.write_text("paused_via_web_panel\n", encoding="utf-8")
                self._send_json(200, {"ok": True, "message": "New trade entries PAUSED."})
            elif action == "resume":
                locked, _ = is_risk_locked()
                if locked:
                    self._send_json(200, {"ok": False, "message": "Cannot resume: Risk Guardian lock is active today."})
                    return
                if STOP_FILE.exists():
                    STOP_FILE.unlink()
                self._send_json(200, {"ok": True, "message": "Trade entries RESUMED."})
            elif action == "reset_risk":
                from risk_guardian import clear_risk_lock
                clear_risk_lock()
                self._send_json(200, {"ok": True, "message": "Risk Guardian lock cleared and trading unlocked."})
            elif action == "login":
                res = kotak_login()
                if res.get("ok"):
                    self._send_json(200, {"ok": True, "message": f"Kotak Neo logged in (UCC: {res.get('ucc')})."})
                else:
                    self._send_json(200, {"ok": False, "message": f"Login failed: {res.get('error')}"})
            elif action == "test_telegram":
                if not is_configured():
                    self._send_json(200, {"ok": False, "message": "Telegram not configured in .env."})
                    return
                send_telegram_message("✅ <b>Test Alert</b> from TrendRunner Control Panel.", blocking=True)
                self._send_json(200, {"ok": True, "message": "Test alert sent to Telegram."})
            elif action == "test_order_roundtrip":
                from option_pricing import get_live_option_ltp, resolve_option_symbol
                from telegram_notifier import notify_trade_entry, notify_trade_exit

                tok = kotak_token_status()
                funds_res = available_kotak_funds()
                avail_funds = funds_res.get("available_equity_funds")
                quotes = _get_latest_market_quotes()
                spot = float(quotes.get("nifty_ltp") or 26000.0)
                strike = int(round(spot / 50.0) * 50)
                q = get_live_option_ltp("NIFTY", strike, "CE", bypass_cache=True)
                opt_sym = str((q or {}).get("symbol") or "")
                opt_exp = str((q or {}).get("expiry") or "")
                if not opt_sym or " " in opt_sym:
                    s_info = resolve_option_symbol("NIFTY", strike, "CE")
                    opt_sym = str((s_info or {}).get("symbol") or f"NIFTY {strike} CE")
                    opt_exp = opt_exp or str((s_info or {}).get("expiry") or "")
                entry_px = float((q or {}).get("ltp") or 0.0)
                if entry_px <= 0:
                    entry_px = 120.0
                exit_px = round(entry_px + 5.0, 2)
                qty = 65
                pnl_rs = round((exit_px - entry_px) * qty, 2)
                ts_tag = datetime.now(IST).strftime("%H%M%S")
                buy_id = f"MOCK-BUY-{ts_tag}"
                sell_id = f"MOCK-SELL-{ts_tag}"
                now_hm = datetime.now(IST).strftime("%H:%M")

                _record_scalp_order_csv("BUY", opt_sym, qty, buy_id, entry_px, "MOCK_TEST_BUY", status="MOCK_FILLED")
                _record_scalp_order_csv("SELL", opt_sym, qty, sell_id, exit_px, "MOCK_TEST_SELL", status="MOCK_FILLED")

                if is_configured():
                    try:
                        notify_trade_entry(
                            symbol="NIFTY",
                            stage="MOCK_TEST",
                            side="LONG",
                            option_str=opt_sym,
                            spot_entry=spot,
                            sl_pts=30.0,
                            initial_sl=spot - 30.0,
                            lots=1,
                            qty=qty,
                            target_pts=90.0,
                            option_symbol=opt_sym,
                            option_entry_price=entry_px,
                            order_id=buy_id,
                            mode="MOCK_TEST",
                            entry_time=now_hm,
                            option_expiry=opt_exp or None,
                            expiry_mode="WEEKLY",
                        )
                        notify_trade_exit(
                            symbol="NIFTY",
                            side="LONG",
                            option_str=opt_sym,
                            pnl_pts=5.0,
                            option_pnl_pts=5.0,
                            pnl_rupees=pnl_rs,
                            exit_reason="MOCK_TEST_SELL",
                            exit_price=spot + 10.0,
                            exit_time=now_hm,
                            total_lots=1,
                            qty=qty,
                            order_id=sell_id,
                            mode="MOCK_TEST",
                            option_exit_price=exit_px,
                            strategy="MOCK_TEST",
                        )
                    except Exception as exc:
                        logger.warning(f"Mock test Telegram warning: {exc}")

                self._send_json(200, {
                    "ok": True,
                    "message": f"Mock BUY & SELL completed: {opt_sym} qty={qty} ₹{entry_px:.2f} → ₹{exit_px:.2f} (+₹{pnl_rs:,.2f})",
                    "details": {
                        "kotak_valid": bool(tok.get("valid")),
                        "ucc": tok.get("ucc"),
                        "available_funds": avail_funds,
                        "contract": opt_sym,
                        "qty": qty,
                        "entry_px": entry_px,
                        "exit_px": exit_px,
                        "pnl_rs": pnl_rs,
                        "buy_id": buy_id,
                        "sell_id": sell_id,
                    },
                })
            elif action == "replay_today_midpoint":
                import pandas as pd
                from option_pricing import get_live_option_ltp, resolve_option_symbol
                from strategies.midpoint_scalper import midpoint_day_state
                from telegram_notifier import notify_trade_entry, notify_trade_exit

                today_s = str(data.get("date") or "").strip()[:10] or datetime.now(IST).strftime("%Y-%m-%d")
                rep_year = today_s[:4]
                bars = []
                cand_paths = [
                    ROOT / "data" / "live" / f"nifty_1min_{today_s}.csv",
                    ROOT.parent / "captured_data" / "dhan_nifty50" / "1min" / f"NIFTY_1min_{rep_year}.csv",
                ]
                for cp in cand_paths:
                    if cp.exists():
                        df_r = pd.read_csv(cp)
                        ts_col = "Timestamp" if "Timestamp" in df_r.columns else "timestamp"
                        df_r["d"] = df_r[ts_col].astype(str).str[:10]
                        g_r = df_r[df_r["d"] == today_s]
                        if len(g_r) >= 10:
                            bars = [
                                {
                                    "hm": str(getattr(r, ts_col))[11:16],
                                    "open": float(getattr(r, "Open", getattr(r, "open", 0.0))),
                                    "high": float(getattr(r, "High", getattr(r, "high", 0.0))),
                                    "low": float(getattr(r, "Low", getattr(r, "low", 0.0))),
                                    "close": float(getattr(r, "Close", getattr(r, "close", 0.0))),
                                }
                                for r in g_r.itertuples()
                                if "09:15" <= str(getattr(r, ts_col))[11:16] <= "10:15"
                            ]
                            break
                if len(bars) < 10:
                    self._send_json(200, {"ok": False, "message": f"Not enough NIFTY 1m bars found for {today_s}."})
                    return

                interval_sec = float(data.get("interval_sec") or 5.0)
                hit_broker = bool(data.get("hit_broker", True))
                now_hm = datetime.now(IST).strftime("%H:%M")
                market_closed = now_hm >= "15:30" or now_hm < "09:15"

                def _run_replay() -> None:
                    entered_idx: set[int] = set()
                    exited_idx: set[int] = set()
                    active_pos: Optional[dict] = None
                    eng_slot = _ENGINES_REF.setdefault("midpoint", {"active_position": None, "closed_trades": [], "lot_size": 65})
                    tel_slot = _TELEMETRY_REF.setdefault("midpoint", {"status": "REPLAY", "spot": 0.0, "bar_time": "--:--", "trades_today": 0})
                    logger.info(f"[REPLAY] Starting {today_s} NIFTY 50% Midpoint replay ({len(bars)} bars @ {interval_sec:.1f}s/bar, hit_broker={hit_broker and market_closed})")

                    for k in range(1, len(bars) + 1):
                        sub = bars[:k]
                        cur_bar = sub[-1]
                        st = midpoint_day_state(sub, scale=1.0)
                        tel_slot["spot"] = cur_bar["close"]
                        tel_slot["bar_time"] = cur_bar["hm"]
                        tel_slot["trades_today"] = len(st["closed"])

                        for sig, ex in st["closed"]:
                            sidx = int(sig["index"])
                            ex_idx, ex_px, ex_rsn = ex
                            if sidx in entered_idx and sidx not in exited_idx and active_pos is not None:
                                exited_idx.add(sidx)
                                pnl_pts = round((ex_px - sig["entry"]) * sig["sign"], 2)
                                opt_sym = active_pos["option_symbol"]
                                exit_ltp = active_pos["option_entry_price"]
                                status_lbl = "REPLAY_FILLED"
                                oid = f"REPLAY-SELL-{cur_bar['hm'].replace(':', '')}"
                                if hit_broker and market_closed:
                                    try:
                                        oid, fill_px = place_kotak_order(symbol=opt_sym, qty=65, side=-1, product="NRML", exchange_segment="nse_fo")
                                        if fill_px > 0:
                                            exit_ltp = fill_px
                                        status_lbl = "FILLED"
                                    except Exception as exc:
                                        status_lbl = f"REJECTED_SIM: {exc}"
                                        logger.info(f"[REPLAY] Kotak SELL API response ({opt_sym}): {exc}")
                                pnl_rs = round((exit_ltp - active_pos["option_entry_price"]) * 65, 2)
                                _record_scalp_order_csv("SELL", opt_sym, 65, oid, exit_ltp, f"REPLAY:{sig['kind']}:{ex_rsn}", status=status_lbl)
                                if is_configured():
                                    try:
                                        notify_trade_exit(
                                            symbol="NIFTY", side="LONG" if sig["sign"] == 1 else "SHORT", option_str=opt_sym,
                                            pnl_pts=pnl_pts, option_pnl_pts=round(exit_ltp - active_pos["option_entry_price"], 2),
                                            pnl_rupees=pnl_rs, exit_reason=f"{sig['kind']}:{ex_rsn}", exit_price=ex_px,
                                            exit_time=cur_bar["hm"], total_lots=1, qty=65, order_id=oid,
                                            mode="REPLAY", option_exit_price=exit_ltp, strategy=f"50% Midpoint ({sig['kind']})",
                                        )
                                    except Exception:
                                        pass
                                active_pos = None
                                eng_slot["active_position"] = None

                        osig = st["open"]
                        if osig is not None and int(osig["index"]) not in entered_idx:
                            sidx = int(osig["index"])
                            entered_idx.add(sidx)
                            opt_type = "CE" if osig["sign"] == 1 else "PE"
                            strike = int(round(osig["entry"] / 50.0) * 50)
                            q = get_live_option_ltp("NIFTY", strike, opt_type, bypass_cache=True)
                            opt_sym = str((q or {}).get("symbol") or "")
                            opt_exp = str((q or {}).get("expiry") or "")
                            if not opt_sym or " " in opt_sym:
                                s_info = resolve_option_symbol("NIFTY", strike, opt_type)
                                opt_sym = str((s_info or {}).get("symbol") or f"NIFTY {strike} {opt_type}")
                                opt_exp = opt_exp or str((s_info or {}).get("expiry") or "")
                            en_ltp = float((q or {}).get("ltp") or 0.0) or 120.0
                            status_lbl = "REPLAY_FILLED"
                            oid = f"REPLAY-BUY-{osig['hm'].replace(':', '')}"
                            if hit_broker and market_closed and opt_sym and " " not in opt_sym:
                                try:
                                    oid, fill_px = place_kotak_order(symbol=opt_sym, qty=65, side=1, product="NRML", exchange_segment="nse_fo")
                                    if fill_px > 0:
                                        en_ltp = fill_px
                                    status_lbl = "FILLED"
                                except Exception as exc:
                                    status_lbl = f"REJECTED_SIM: {exc}"
                                    logger.info(f"[REPLAY] Kotak BUY API response ({opt_sym}): {exc}")
                            _record_scalp_order_csv("BUY", opt_sym, 65, oid, en_ltp, f"REPLAY:{osig['kind']}", status=status_lbl)
                            active_pos = {
                                "side": "LONG" if osig["sign"] == 1 else "SHORT",
                                "opt_type": opt_type,
                                "strike": strike,
                                "option_symbol": opt_sym,
                                "option_entry_price": en_ltp,
                                "entry_price": osig["entry"],
                                "entry_time": osig["hm"],
                                "base_lots": 1,
                            }
                            eng_slot["active_position"] = active_pos
                            tel_slot["status"] = f"IN_TRADE ({osig['kind']})"
                            if is_configured():
                                try:
                                    notify_trade_entry(
                                        symbol="NIFTY", stage=f"MIDPOINT_{osig['kind']}", side=active_pos["side"],
                                        option_str=opt_sym, spot_entry=osig["entry"], sl_pts=30.0,
                                        initial_sl=osig["entry"] - osig["sign"] * 30.0, lots=1, qty=65,
                                        target_pts=90.0 if osig["kind"] == "SL_FLIP" else 100.0,
                                        option_symbol=opt_sym, option_entry_price=en_ltp, order_id=oid,
                                        mode="REPLAY", entry_time=osig["hm"], option_expiry=opt_exp or None, expiry_mode="WEEKLY",
                                    )
                                except Exception:
                                    pass
                        elif active_pos is None:
                            tel_slot["status"] = "REPLAY_SCANNING"

                        if k < len(bars):
                            time.sleep(interval_sec)
                    tel_slot["status"] = "REPLAY_DONE"
                    logger.info(f"[REPLAY] Completed {today_s} NIFTY 50% Midpoint replay.")

                threading.Thread(target=_run_replay, daemon=True, name="replay-today-midpoint").start()
                self._send_json(200, {
                    "ok": True,
                    "message": f"Started {today_s} NIFTY 50% Midpoint replay ({len(bars)} bars @ {interval_sec:.0f}s/bar). Watch /live!",
                })
            elif action == "backup_github":
                from github_backup import backup_client_data
                res = backup_client_data("manual")
                self._send_json(200, res)
            elif action == "detect_chat_id":
                tok = str(data.get("bot_token") or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
                if not tok:
                    self._send_json(200, {"ok": False, "message": "Enter your Telegram Bot Token first."})
                    return
                try:
                    r = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=6)
                    j = r.json() if r.status_code == 200 else {}
                    results = j.get("result") or []
                    if not results:
                        self._send_json(200, {"ok": False, "message": "No messages found. Send /start or any message to your bot in Telegram, then click Detect again."})
                        return
                    seen_ids: set[str] = set()
                    chats: list[dict] = []
                    for upd in reversed(results):
                        msg_obj = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or upd.get("my_chat_member") or {}
                        chat = msg_obj.get("chat") or {}
                        cid = str(chat.get("id") or "").strip()
                        if not cid or cid in seen_ids:
                            continue
                        seen_ids.add(cid)
                        title = str(chat.get("title") or "").strip()
                        first = str(chat.get("first_name") or "").strip()
                        last = str(chat.get("last_name") or "").strip()
                        uname = str(chat.get("username") or "").strip()
                        ctype = str(chat.get("type") or "private")
                        name_part = title or f"{first} {last}".strip() or (f"@{uname}" if uname else "Chat")
                        label = f"{name_part} ({'@' + uname + ', ' if uname and not name_part.startswith('@') else ''}{ctype})"
                        chats.append({"id": cid, "label": label, "type": ctype})
                    if not chats:
                        self._send_json(200, {"ok": False, "message": "Could not read Chat ID. Send /start to your bot and try again."})
                        return
                    self._send_json(200, {
                        "ok": True,
                        "chat_id": chats[0]["id"],
                        "chats": chats,
                        "message": f"Found {len(chats)} chat(s): {chats[0]['label']}",
                    })
                except Exception as exc:
                    self._send_json(500, {"ok": False, "message": f"Telegram lookup failed: {exc}"})
            elif action == "square_off":
                _, open_pos = fetch_kotak_mtm_and_positions()
                if not open_pos:
                    self._send_json(200, {"ok": True, "message": "No open Kotak positions to square off."})
                    return
                for mon in list(_SCALP_MONITORS.values()):
                    if mon.get("sl_order_id"):
                        cancel_kotak_order(mon["sl_order_id"])
                    if mon.get("tp_order_id"):
                        cancel_kotak_order(mon["tp_order_id"])
                square_off_all_kotak_positions(open_pos, "WEB_PANEL_EMERGENCY_SQUARE_OFF")
                _SCALP_MONITORS.clear()
                _BROKER_CACHE["ts"] = 0.0
                self._send_json(200, {"ok": True, "message": f"Square-off sent for {len(open_pos)} open position(s)."})
            elif action == "exit_broker_position":
                sym = str(data.get("symbol", "")).strip()
                net_qty = int(data.get("net_qty", 0) or 0)
                if not sym or net_qty == 0:
                    self._send_json(400, {"ok": False, "message": "Invalid position symbol or quantity."})
                    return
                side = -1 if net_qty > 0 else 1
                try:
                    mon = _SCALP_MONITORS.pop(sym, None) or {}
                    entry_px = float(mon.get("entry_px") or data.get("avg_price") or 0.0)
                    if entry_px <= 0:
                        for p in (_BROKER_CACHE.get("positions") or []):
                            if p.get("symbol") == sym:
                                entry_px = float(p.get("avg_price") or 0.0)
                                break
                    if mon.get("sl_order_id"):
                        cancel_kotak_order(mon["sl_order_id"])
                    if mon.get("tp_order_id"):
                        cancel_kotak_order(mon["tp_order_id"])
                    oid, fill_px = place_kotak_order(
                        symbol=sym,
                        qty=abs(net_qty),
                        side=side,
                        product=str(data.get("product", "NRML")),
                        exchange_segment=data.get("exchange_segment") or None,
                    )
                    _BROKER_CACHE["ts"] = 0.0
                    _record_scalp_order_csv("SELL" if side == -1 else "BUY", sym, abs(net_qty), oid, fill_px, "MANUAL_EXIT")
                    _notify_scalp_exit(sym, abs(net_qty), net_qty > 0, fill_px, entry_px, "MANUAL_EXIT", oid)
                    self._send_json(200, {"ok": True, "message": f"Exited {sym} (Order ID: {oid} @ ₹{fill_px:.2f})."})
                except Exception as exc:
                    self._send_json(500, {"ok": False, "message": f"Exit failed for {sym}: {exc}"})
            else:
                self._send_json(400, {"ok": False, "message": "Unknown action"})
            return

        if self.path in ("/api/scalp/order", "/api/scalp-order", "/api/manual-order"):
            locked, _ = is_risk_locked()
            if locked:
                self._send_json(423, {"ok": False, "error": "Trading halted: Risk Guardian lock active today.", "message": "Trading halted: Risk Guardian lock active today."})
                return
            tok = kotak_token_status(auto_login=False)
            if not tok.get("valid"):
                self._send_json(401, {"ok": False, "error": "Kotak Neo session disconnected. Reconnect in Settings first.", "message": "Kotak Neo session disconnected. Reconnect in Settings first."})
                return

            idx = str(data.get("index_symbol", "SENSEX")).strip().upper()
            opt_type = str(data.get("option_type", "CE")).strip().upper()
            expiry = str(data.get("expiry") or "").strip() or None
            req_sym = str(data.get("symbol") or "").strip()
            try:
                strike = int(float(data.get("strike", 84500 if idx == "SENSEX" else 25950)))
                lots = max(1, int(data.get("lots", 1)))
                sl_pts = max(0.0, float(data.get("sl_pts") or 0.0))
                tp_pts = max(0.0, float(data.get("tp_pts") or data.get("target_pts") or 0.0))
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid order parameters: {exc}", "message": f"Invalid order parameters: {exc}"})
                return

            product = str(data.get("product", "NRML")).strip().upper()
            lot_sz = 20 if idx == "SENSEX" else 65
            qty = lots * lot_sz
            ex_seg = "bse_fo" if idx == "SENSEX" else "nse_fo"

            client = get_kotak_client()
            if not client:
                self._send_json(503, {"ok": False, "error": "Kotak Neo client unavailable.", "message": "Kotak Neo client unavailable."})
                return
            scrip = _get_or_search_scrip(client, idx, strike, opt_type, expiry_date=expiry)
            opt_sym = str((scrip or {}).get("symbol") or req_sym or "").strip()
            if not opt_sym:
                self._send_json(400, {"ok": False, "error": f"Contract not found for {idx} {strike} {opt_type}.", "message": f"Contract not found for {idx} {strike} {opt_type}."})
                return
            if os.getenv("NO_MANUAL_TRADES", "true").strip().lower() in ("1", "true", "yes", "on"):
                msg = "Manual trades are blocked (No Manual Trades is enabled in Settings → Risk & Targets)."
                self._send_json(403, {"ok": False, "error": msg, "message": msg})
                return
            funds_cache = _BROKER_CACHE.get("funds") or {}
            avail_cap = float(funds_cache.get("available_equity_funds") or funds_cache.get("available_balance") or 0.0) if funds_cache.get("ok") else 0.0
            open_bal = _get_today_opening_balance()
            risk_ok, risk_msg = validate_order_risk(
                requested_lots=lots,
                symbol=opt_sym,
                open_positions=_BROKER_CACHE.get("positions") or [],
                available_capital=open_bal or (avail_cap if avail_cap > 0 else None),
            )
            if not risk_ok:
                self._send_json(403, {"ok": False, "error": risk_msg, "message": risk_msg})
                return
            try:
                oid, fill_px = place_kotak_order(
                    symbol=opt_sym,
                    qty=qty,
                    side=1,
                    product=product,
                    exchange_segment=ex_seg,
                )
                if fill_px <= 0:
                    q = get_live_option_ltp(idx, strike, opt_type, expiry_date=expiry, bypass_cache=True)
                    fill_px = float((q or {}).get("ltp") or 0.0)
                _record_scalp_order_csv("BUY", opt_sym, qty, oid, fill_px, "MANUAL_SCALP", status="FILLED")
                sl_order_id = ""
                tp_order_id = ""
                if sl_pts > 0 and fill_px > 0:
                    try:
                        sl_order_id = place_kotak_sl_order(opt_sym, qty, max(0.05, fill_px - sl_pts), product=product, exchange_segment=ex_seg)
                    except Exception as sl_exc:
                        logger.warning(f"[SCALP] Native Kotak SL placement skipped: {sl_exc}")
                elif tp_pts > 0 and fill_px > 0:
                    try:
                        tp_order_id = place_kotak_target_order(opt_sym, qty, fill_px + tp_pts, product=product, exchange_segment=ex_seg)
                    except Exception as tp_exc:
                        logger.warning(f"[SCALP] Native Kotak Target placement skipped: {tp_exc}")

                if sl_pts > 0 or tp_pts > 0:
                    _SCALP_MONITORS[opt_sym] = {
                        "symbol": opt_sym,
                        "entry_px": fill_px,
                        "peak_px": fill_px,
                        "last_mod_peak": fill_px,
                        "qty": qty,
                        "product": product,
                        "exchange_segment": ex_seg,
                        "sl_pts": sl_pts,
                        "tp_pts": tp_pts,
                        "sl_order_id": sl_order_id,
                        "tp_order_id": tp_order_id,
                    }
                _BROKER_CACHE["ts"] = 0.0
                logger.info(f"[SCALP] FILLED BUY {qty}x {opt_sym} @ ₹{fill_px:.2f} (Order {oid} | TL {sl_pts} | TP {tp_pts})")
                if is_configured():
                    quotes = _get_latest_market_quotes(allow_rest=False)
                    threading.Thread(
                        target=notify_trade_entry,
                        kwargs=dict(
                            symbol=idx,
                            stage="MANUAL_SCALP",
                            side="CALL" if opt_type == "CE" else "PUT",
                            option_str=f"{strike}{opt_type}",
                            spot_entry=None,
                            sl_pts=sl_pts,
                            initial_sl=None,
                            lots=lots,
                            qty=qty,
                            target_pts=tp_pts if tp_pts > 0 else None,
                            option_symbol=opt_sym,
                            option_entry_price=fill_px if fill_px > 0 else None,
                            vix_chg=quotes.get("vix_chg"),
                            order_id=oid,
                            mode="LIVE",
                            option_sl_px=max(0.05, fill_px - sl_pts) if (sl_pts > 0 and fill_px > 0) else None,
                        ),
                        daemon=True,
                    ).start()
                self._send_json(200, {
                    "ok": True,
                    "order_id": oid,
                    "symbol": opt_sym,
                    "qty": qty,
                    "fill_price": fill_px,
                    "message": f"FILLED: BUY {qty}x {opt_sym} @ ₹{fill_px:.2f} (#{oid})",
                })
            except Exception as exc:
                _record_scalp_order_csv("BUY", opt_sym, qty, "", 0.0, str(exc), status="REJECTED")
                logger.error(f"[SCALP] REJECTED BUY {qty}x {opt_sym}: {exc}")
                if is_configured():
                    notify_system("Manual Scalp Order Error", f"Contract: {opt_sym}\nQty: {qty}\nError: {exc}", level="ERROR")
                self._send_json(400, {"ok": False, "error": f"REJECTED: {opt_sym} — {exc}", "message": f"REJECTED: {opt_sym} — {exc}"})
            return

        if self.path in ("/api/scalp/update_tp_sl", "/api/update-tp-tl"):
            sym = str(data.get("symbol", "")).strip()
            if not sym:
                self._send_json(400, {"ok": False, "message": "Symbol required"})
                return
            try:
                sl_pts = max(0.0, float(data.get("sl_pts") or 0.0))
                tp_pts = max(0.0, float(data.get("tp_pts") or 0.0))
                entry_px = float(data.get("entry_px") or 0.0)
            except Exception:
                self._send_json(400, {"ok": False, "message": "Invalid SL/TP values"})
                return
            existing = _SCALP_MONITORS.get(sym, {})
            qty = int(data.get("qty") or existing.get("qty") or 0)
            product = str(data.get("product") or existing.get("product") or "NRML")
            ex_seg = str(data.get("exchange_segment") or existing.get("exchange_segment") or "") or None
            base_px = entry_px or float(existing.get("entry_px") or 0.0)
            sl_oid = str(existing.get("sl_order_id") or "")
            tp_oid = str(existing.get("tp_order_id") or "")

            if sl_pts == 0 and sl_oid:
                cancel_kotak_order(sl_oid)
                sl_oid = ""
            if tp_pts == 0 and tp_oid:
                cancel_kotak_order(tp_oid)
                tp_oid = ""

            if sl_pts > 0 and base_px > 0 and qty > 0:
                if tp_oid:
                    cancel_kotak_order(tp_oid)
                    tp_oid = ""
                new_trig = max(0.05, base_px - sl_pts)
                if sl_oid:
                    modify_kotak_sl_order(sl_oid, qty, new_trig)
                else:
                    try:
                        sl_oid = place_kotak_sl_order(sym, qty, new_trig, product=product, exchange_segment=ex_seg)
                    except Exception as exc:
                        logger.warning(f"[SCALP] Native SL place failed: {exc}")
            elif tp_pts > 0 and base_px > 0 and qty > 0:
                new_tp = base_px + tp_pts
                if tp_oid:
                    modify_kotak_target_order(tp_oid, qty, new_tp)
                else:
                    try:
                        tp_oid = place_kotak_target_order(sym, qty, new_tp, product=product, exchange_segment=ex_seg)
                    except Exception as exc:
                        logger.warning(f"[SCALP] Native Target place failed: {exc}")

            if sl_pts == 0 and tp_pts == 0:
                _SCALP_MONITORS.pop(sym, None)
            else:
                _SCALP_MONITORS[sym] = {
                    "symbol": sym,
                    "entry_px": base_px,
                    "peak_px": float(existing.get("peak_px") or base_px),
                    "last_mod_peak": float(existing.get("last_mod_peak") or base_px),
                    "qty": qty,
                    "product": product,
                    "exchange_segment": ex_seg or "",
                    "sl_pts": sl_pts,
                    "tp_pts": tp_pts,
                    "sl_order_id": sl_oid,
                    "tp_order_id": tp_oid,
                }
            broker_note = f" (Kotak SL #{sl_oid})" if sl_oid else (f" (Kotak TP #{tp_oid})" if tp_oid else "")
            self._send_json(200, {"ok": True, "message": f"Updated {sym}: TL {sl_pts} pts · TP {tp_pts} pts{broker_note}"})
            return

        if self.path == "/api/test-roundtrip":
            code, payload = _handle_test_roundtrip(data)
            self._send_json(code, payload)
            return

        self._send_json(404, {"error": "Not found"})

def _handle_test_roundtrip(data: dict) -> tuple[int, dict]:
    """Run read-only option/WS check or real 1-lot Kotak BUY->SELL roundtrip."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout

    def _run_with_timeout(fn, *args, timeout_s: float = 8.0, **kwargs):
        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(fn, *args, **kwargs)
        try:
            return fut.result(timeout=timeout_s)
        finally:
            pool.shutdown(wait=False)

    try:
        action = str(data.get("action") or "check").strip().lower()
        sym = str(data.get("symbol") or "NIFTY").strip().upper()
        if sym not in ("NIFTY", "SENSEX"):
            sym = "NIFTY"
        opt_type = str(data.get("opt_type") or "CE").strip().upper()
        if opt_type not in ("CE", "PE"):
            opt_type = "CE"
        hold_sec = max(0.5, min(10.0, float(data.get("hold_sec") or 2.0)))

        from kotak_ws import get_ws_index_quotes, get_ws_status
        from option_pricing import resolve_option_symbol
        from test_live_pipeline import _append_live_order, _resolve_live_spot

        logger.info(f"[PLAYGROUND] Start action={action} sym={sym} opt={opt_type}")
        tok = kotak_token_status(auto_login=False)
        client = get_kotak_client()
        if not client or not tok.get("valid"):
            return 400, {"ok": False, "error": "Kotak Neo session is offline. Log in first."}

        spot = _run_with_timeout(_resolve_live_spot, sym, client, timeout_s=6.0)
        logger.info(f"[PLAYGROUND] Resolved spot={spot}")
        if spot <= 0:
            return 400, {"ok": False, "error": f"Live spot unavailable for {sym}."}

        step = 100 if sym == "SENSEX" else 50
        strike = int(round(spot / float(step)) * step)

        if action == "check":
            logger.info(f"[PLAYGROUND] Checking option pair for {sym} {strike}")
            try:
                ce_q, pe_q = _run_with_timeout(
                    get_live_option_pair_ltp, sym, strike, allow_reconnect=False, timeout_s=6.0,
                )
            except FuturesTimeout:
                logger.warning(f"[PLAYGROUND] Kotak option pair timed out for {sym} {strike}")
                return 504, {"ok": False, "error": f"Kotak quote check timed out for {sym} {strike} CE/PE."}

            if not ce_q and not pe_q:
                return 503, {"ok": False, "error": f"Kotak quotes unavailable for {sym} {strike} CE/PE."}
            return 200, {
                "ok": True,
                "action": "check",
                "symbol": sym,
                "spot": round(spot, 2),
                "strike": strike,
                "ce": {"symbol": ce_q.get("symbol"), "ltp": ce_q.get("ltp")} if ce_q else None,
                "pe": {"symbol": pe_q.get("symbol"), "ltp": pe_q.get("ltp")} if pe_q else None,
                "ws": get_ws_status(),
                "ws_quotes": list(get_ws_index_quotes().keys()),
            }

        if action == "engine_e2e":
            from midpoint_runner import _midpoint_exit_params, step_midpoint_state
            from risk_guardian import is_risk_locked, register_algo_symbol

            locked, lock_info = is_risk_locked()
            if locked:
                return 400, {"ok": False, "error": f"RISK_LOCKED: {lock_info}"}
            if (DATA_DIR / "STOP").exists():
                return 400, {"ok": False, "error": "STOP file present in data/"}

            scale = 3.0 if sym == "SENSEX" else 1.0
            d = 20.0 * scale
            sgn = 1 if opt_type == "CE" else -1
            dummy_bars = [
                {"hm": "09:15", "open": spot - sgn * d, "high": spot + d, "low": spot - d, "close": spot + sgn * 0.5 * d},
                {"hm": "09:16", "open": spot + sgn * 0.5 * d, "high": spot + sgn * 0.8 * d if sgn == 1 else spot - 0.1 * d, "low": spot + 0.1 * d if sgn == 1 else spot - 0.8 * d, "close": spot + sgn * 0.7 * d},
                {"hm": "09:17", "open": spot + sgn * 0.7 * d, "high": spot + sgn * 0.7 * d if sgn == 1 else spot - 0.2 * d, "low": spot + 0.2 * d if sgn == 1 else spot - 0.7 * d, "close": spot + sgn * 0.3 * d},
                {"hm": "09:18", "open": spot + sgn * 0.1 * d, "high": spot + 0.6 * d if sgn == 1 else spot + 0.05 * d, "low": spot - 0.05 * d if sgn == 1 else spot - 0.6 * d, "close": spot + sgn * 0.55 * d},
            ]
            st = step_midpoint_state(dummy_bars, symbol=sym, scale=scale)
            open_sig = st.get("open")
            if not open_sig:
                return 500, {"ok": False, "error": f"Dummy Midpoint state did not fire open signal: {st}"}
            sig_strike = int(round(float(open_sig["entry"]) / float(step)) * step)
            sig_opt = "CE" if int(open_sig["sign"]) == 1 else "PE"
            q = _run_with_timeout(get_live_option_ltp, sym, sig_strike, sig_opt, bypass_cache=True, timeout_s=8.0)
            opt_sym = str((q or {}).get("symbol") or "")
            sig_ltp = float((q or {}).get("ltp") or 0.0)
            if not opt_sym or " " in opt_sym:
                info = _run_with_timeout(resolve_option_symbol, sym, sig_strike, sig_opt, timeout_s=6.0)
                opt_sym = str((info or {}).get("symbol") or "")
            if not opt_sym or " " in opt_sym:
                return 400, {"ok": False, "error": f"Could not resolve contract for {sym} {sig_strike} {sig_opt}."}

            lot_size = 20 if sym == "SENSEX" else 65
            ex_seg = "bse_fo" if sym == "SENSEX" else "nse_fo"
            product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
            register_algo_symbol(opt_sym, ttl_sec=60.0)
            t0 = time.perf_counter()
            buy_oid, buy_px = _run_with_timeout(
                place_kotak_order, symbol=opt_sym, qty=lot_size, side=1, product=product, exchange_segment=ex_seg, timeout_s=10.0
            )
            buy_ms = (time.perf_counter() - t0) * 1000.0
            if buy_px <= 0:
                buy_px = sig_ltp
            _append_live_order("BUY", opt_sym, lot_size, buy_oid, sig_ltp, buy_px, buy_ms, f"MIDPOINT_E2E:{open_sig['kind']}")

            sl_pts, tgt_pts, trail_arm, trail_gap, floor_pts = _midpoint_exit_params(sym, open_sig["kind"], scale)
            s_entry = int(open_sig["sign"]) * float(open_sig["entry"])
            target_level = s_entry + tgt_pts
            time.sleep(hold_sec)
            sim_exit_spot = float(open_sig["entry"]) + int(open_sig["sign"]) * (tgt_pts + 5.0 * scale)
            assert int(open_sig["sign"]) * sim_exit_spot >= target_level

            q_ex = _run_with_timeout(get_live_option_ltp, sym, sig_strike, sig_opt, bypass_cache=True, timeout_s=5.0)
            ex_sig_ltp = float((q_ex or {}).get("ltp") or buy_px)
            t1 = time.perf_counter()
            sell_oid, sell_px = _run_with_timeout(
                place_kotak_order, symbol=opt_sym, qty=lot_size, side=-1, product=product, exchange_segment=ex_seg, timeout_s=10.0
            )
            sell_ms = (time.perf_counter() - t1) * 1000.0
            if sell_px <= 0:
                sell_px = ex_sig_ltp
            pnl_rs = round((sell_px - buy_px) * lot_size, 2)
            _append_live_order("SELL", opt_sym, lot_size, sell_oid, ex_sig_ltp, sell_px, sell_ms, "MIDPOINT_E2E:TARGET", pnl_rs=pnl_rs)
            notify_system("MIDPOINT E2E TEST", f"{opt_sym} BUY #{buy_oid} @ ₹{buy_px:.2f} -> SELL #{sell_oid} @ ₹{sell_px:.2f} | P&L ₹{pnl_rs:+,.2f}", level="OK" if pnl_rs >= 0 else "WARN")

            return 200, {
                "ok": True,
                "action": "engine_e2e",
                "symbol": sym,
                "spot": round(spot, 2),
                "strike": sig_strike,
                "opt_sym": opt_sym,
                "qty": lot_size,
                "signal": f"{open_sig['kind']} {sig_opt} @ {open_sig['entry']:.2f} (mid {open_sig['midpoint']:.2f})",
                "buy_oid": buy_oid,
                "buy_px": round(buy_px, 2),
                "buy_ms": round(buy_ms, 1),
                "sell_oid": sell_oid,
                "sell_px": round(sell_px, 2),
                "sell_ms": round(sell_ms, 1),
                "pnl_rs": pnl_rs,
            }

        lot_size = 20 if sym == "SENSEX" else 65
        ex_seg = "bse_fo" if sym == "SENSEX" else "nse_fo"
        product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
        logger.info(f"[PLAYGROUND] Resolving {sym} {strike} {opt_type}...")
        try:
            q = _run_with_timeout(get_live_option_ltp, sym, strike, opt_type, bypass_cache=True, timeout_s=8.0)
        except FuturesTimeout:
            logger.error(f"[PLAYGROUND] Timeout (8s) in get_live_option_ltp {sym} {strike} {opt_type}")
            return 504, {"ok": False, "error": f"Kotak timed out looking up {sym} {strike} {opt_type}. Round-trip stopped before BUY."}
        opt_sym = str((q or {}).get("symbol") or "")
        sig_ltp = float((q or {}).get("ltp") or 0.0)
        if not opt_sym or " " in opt_sym or sig_ltp <= 0:
            return 503, {"ok": False, "error": f"No usable Kotak quote for {sym} {strike} {opt_type}. Round-trip stopped before BUY."}

        logger.info(f"[PLAYGROUND] Placing BUY {opt_sym} qty={lot_size}")
        t0 = time.perf_counter()
        buy_oid, buy_px = _run_with_timeout(
            place_kotak_order, symbol=opt_sym, qty=lot_size, side=1, product=product, exchange_segment=ex_seg, timeout_s=10.0
        )
        buy_ms = (time.perf_counter() - t0) * 1000.0
        if buy_px <= 0:
            buy_px = sig_ltp
        _append_live_order("BUY", opt_sym, lot_size, buy_oid, sig_ltp, buy_px, buy_ms, "ENGINE_TEST_ROUNDTRIP")
        notify_system("ENGINE TEST BUY", f"{opt_sym} qty={lot_size} @ ₹{buy_px:.2f} | Spot {spot:.2f} (oid={buy_oid})", level="OK")

        time.sleep(hold_sec)

        try:
            q_ex = _run_with_timeout(get_live_option_ltp, sym, strike, opt_type, bypass_cache=True, timeout_s=5.0)
        except FuturesTimeout:
            q_ex = None
        ex_sig_ltp = float((q_ex or {}).get("ltp") or buy_px)
        logger.info(f"[PLAYGROUND] Placing SELL {opt_sym} qty={lot_size}")
        t1 = time.perf_counter()
        sell_oid, sell_px = _run_with_timeout(
            place_kotak_order, symbol=opt_sym, qty=lot_size, side=-1, product=product, exchange_segment=ex_seg, timeout_s=10.0
        )
        sell_ms = (time.perf_counter() - t1) * 1000.0
        if sell_px <= 0:
            sell_px = ex_sig_ltp
        pnl_rs = round((sell_px - buy_px) * lot_size, 2)
        _append_live_order("SELL", opt_sym, lot_size, sell_oid, ex_sig_ltp, sell_px, sell_ms, "ENGINE_TEST_ROUNDTRIP", pnl_rs=pnl_rs)
        notify_system("ENGINE TEST SELL", f"{opt_sym} qty={lot_size} @ ₹{sell_px:.2f} | Real P&L ₹{pnl_rs:+,.2f} (oid={sell_oid})", level="OK" if pnl_rs >= 0 else "WARN")

        return 200, {
            "ok": True,
            "action": "roundtrip",
            "symbol": sym,
            "spot": round(spot, 2),
            "strike": strike,
            "opt_sym": opt_sym,
            "qty": lot_size,
            "buy_oid": buy_oid,
            "buy_px": round(buy_px, 2),
            "buy_ms": round(buy_ms, 0),
            "sell_oid": sell_oid,
            "sell_px": round(sell_px, 2),
            "sell_ms": round(sell_ms, 0),
            "pnl_rs": pnl_rs,
        }
    except FuturesTimeout:
        logger.error("[PLAYGROUND] Timed out waiting on Kotak Neo API")
        return 504, {"ok": False, "error": "Kotak Neo API timed out (>8s). Check /api/debug-logs."}
    except Exception as exc:
        logger.exception(f"Test roundtrip error: {exc}")
        return 500, {"ok": False, "error": str(exc)}


    def log_message(self, fmt: str, *args) -> None:
        pass


def start_web_panel(
    stop_event: Optional[threading.Event] = None,
    engines: Optional[dict] = None,
    telemetry: Optional[dict] = None,
    dual_state: Optional[dict] = None,
) -> Optional[threading.Thread]:
    global _ENGINES_REF, _TELEMETRY_REF, _DUAL_REF
    if engines is not None:
        _ENGINES_REF = engines
    if telemetry is not None:
        _TELEMETRY_REF = telemetry
    if dual_state is not None:
        _DUAL_REF = dual_state
    enabled = os.getenv("WEB_PANEL_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
    if not enabled:
        logger.info("Web control panel disabled (WEB_PANEL_ENABLED=false).")
        return None

    port = int(os.getenv("WEB_PANEL_PORT", "8080") or 8080)
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.request_queue_size = 64
    server = ThreadingHTTPServer(("0.0.0.0", port), PanelHandler)
    server.daemon_threads = True
    server.timeout = 1.0

    def _broker_bg_poller() -> None:
        from kotak_ws import get_ws_scrip_ltp, get_ws_status, pop_order_feed_dirty

        last_pos_ts = 0.0
        last_funds_ts = 0.0
        last_quotes_ts = 0.0
        realized_base = 0.0
        while not (stop_event and stop_event.is_set()):
            try:
                tok = kotak_token_status(auto_login=False)
                now_ts = time.time()
                if tok.get("valid"):
                    mkt_open = is_market_hours()
                    need_initial = float(_BROKER_CACHE.get("ts") or 0.0) == 0.0
                    quotes_interval = 10.0 if mkt_open else 300.0
                    funds_interval = 15.0 if mkt_open else 300.0
                    if need_initial or (now_ts - last_quotes_ts) >= quotes_interval:
                        q_bg = _get_latest_market_quotes(allow_rest=True)
                        last_quotes_ts = now_ts
                        for idx_sym, def_spot, step in (("NIFTY", 25650.0, 50), ("SENSEX", 83600.0, 100)):
                            if idx_sym not in _EXPIRY_CACHE:
                                sp = float((q_bg.get(idx_sym.lower(), {}) or {}).get("ltp") or def_spot)
                                _get_available_expiries(idx_sym, atm_strike=int(round(sp / step) * step))
                    ws_st = get_ws_status()
                    order_dirty = pop_order_feed_dirty()
                    pos_interval = (3.5 if ws_st.get("order_ws") else 2.0) if mkt_open else 300.0
                    if need_initial or order_dirty or (now_ts - last_pos_ts) >= pos_interval:
                        mtm_pnl, open_pos = fetch_kotak_mtm_and_positions()
                        unreal_sum = sum(float(p.get("unrealized_pnl") or 0.0) for p in open_pos)
                        realized_base = round(mtm_pnl - unreal_sum, 2)
                        _BROKER_CACHE["mtm"] = mtm_pnl
                        _BROKER_CACHE["positions"] = open_pos
                        b_orders, b_trades = _fetch_kotak_live_orders_and_trades(open_pos)
                        _BROKER_CACHE["orders"] = b_orders
                        _BROKER_CACHE["broker_trades"] = b_trades
                        last_pos_ts = now_ts
                        _BROKER_CACHE["ts"] = now_ts
                    elif _BROKER_CACHE.get("positions"):
                        # Recompute open-position unrealized P&L + MTM every 1s from live WebSocket ticks
                        tot_unreal = 0.0
                        for p in _BROKER_CACHE["positions"]:
                            t_id = str(p.get("tok") or "")
                            t_seg = str(p.get("exchange_segment") or "")
                            ws_tick = get_ws_scrip_ltp(t_id, t_seg) if t_id else None
                            ltp_val = float(ws_tick["ltp"]) if (ws_tick and float(ws_tick.get("ltp") or 0.0) > 0) else float(p.get("ltp") or 0.0)
                            if ltp_val > 0:
                                net_qty = int(p.get("net_qty") or 0)
                                mult = float(p.get("mult") or 1.0)
                                buy_avg = float(p.get("buy_avg") or 0.0)
                                sell_avg = float(p.get("sell_avg") or 0.0)
                                if net_qty > 0:
                                    unr = round(net_qty * (ltp_val - buy_avg) * mult, 2)
                                    pct = round(((ltp_val - buy_avg) / buy_avg) * 100.0, 2) if buy_avg > 0 else 0.0
                                else:
                                    unr = round(abs(net_qty) * (sell_avg - ltp_val) * mult, 2)
                                    pct = round(((sell_avg - ltp_val) / sell_avg) * 100.0, 2) if sell_avg > 0 else 0.0
                                p["ltp"] = round(ltp_val, 2)
                                p["last_price"] = round(ltp_val, 2)
                                p["pnl"] = unr
                                p["unrealized_pnl"] = unr
                                p["pnl_pct"] = pct
                            tot_unreal += float(p.get("unrealized_pnl") or 0.0)
                        _BROKER_CACHE["mtm"] = round(realized_base + tot_unreal, 2)
                        _BROKER_CACHE["ts"] = now_ts
                    if need_initial or order_dirty or (now_ts - last_funds_ts) >= funds_interval:
                        f_res = available_kotak_funds()
                        _BROKER_CACHE["funds"] = f_res
                        last_funds_ts = now_ts
                        if f_res.get("ok") and f_res.get("available_equity_funds") is not None:
                            try:
                                bal_v = float(f_res["available_equity_funds"])
                                if bal_v > 0:
                                    from risk_guardian import _record_daily_account_pnl
                                    _record_daily_account_pnl(
                                        datetime.now(IST).strftime("%Y-%m-%d"),
                                        float(_BROKER_CACHE.get("mtm") or 0.0),
                                        current_balance=bal_v,
                                    )
                            except Exception:
                                pass
                else:
                    _BROKER_CACHE["funds"] = {"ok": False}
                    _BROKER_CACHE["mtm"] = 0.0
                    _BROKER_CACHE["positions"] = []
            except Exception:
                pass
            time.sleep(1.0)

    def _serve() -> None:
        logger.info(f"Web control panel listening on http://0.0.0.0:{port}/")
        while not (stop_event and stop_event.is_set()):
            server.handle_request()
        server.server_close()

    try:
        from kotak_ws import start_kotak_ws
        start_kotak_ws(stop_event)
    except Exception as exc:
        logger.warning(f"Kotak WS startup skipped: {exc}")

    try:
        from github_backup import start_eod_backup_scheduler
        start_eod_backup_scheduler(stop_event)
    except Exception as exc:
        logger.warning(f"GitHub EOD backup scheduler skipped: {exc}")

    threading.Thread(target=_broker_bg_poller, daemon=True, name="broker-cache-poller").start()
    t = threading.Thread(target=_serve, daemon=True, name="web-panel")
    t.start()
    w = threading.Thread(target=_scalp_sl_tp_watcher_loop, args=(stop_event,), daemon=True, name="scalp-watcher")
    w.start()
    return t
