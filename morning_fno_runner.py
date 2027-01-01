"""Standalone Morning 9:30 AM F&O Momentum Paper Runner for execution_engine.

Symmetric 15-minute Opening Candle PDH / PDL Ignition scanner powered by
Chartink's Futures segment ({33489}).

Strictly PAPER-MODE execution on underlying equity spot using Kotak Neo
quotes ONLY (zero Yahoo / yfinance dependency).

Rules (A+ Blast — Short/Bear ONLY by default, configurable via `sides`):
  - Window:  09:40 - 09:50 IST (runs once per trading day when Chartink's
             latest scan_day matches today)
  - Segment: Futures / F&O ({33489}), index symbols stripped
  - Bull:    15m[=1] Close > Open, > VWAP, > PDH, Vol >= 3x SMA(20),
             RSI(14) > 60, ADX(14) > 20, Close >= Prev Close * 1.030
  - Bear:    15m[=1] Close < Open, < VWAP, < PDL, Vol >= 3x SMA(20),
             RSI(14) < 40, ADX(14) > 20, Close <= Prev Close * 0.970
  - Rank:    Sorted by |% move| descending, capped at max_per_side (default 2)
  - Exit:    SL -0.8%, Hold winners to EOD 15:15 IST (no fixed cap / no BE clip)
"""
from __future__ import annotations

import csv
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import requests
from bs4 import BeautifulSoup

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("engine.morning_fno")

ENGINE_DIR = Path(__file__).resolve().parent
PAPER_DIR = ENGINE_DIR / "paper" / "morning_fno"
STATE_FILE = PAPER_DIR / "state.json"

INDEX_SYMS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}
CHARTINK_REFERER = "https://chartink.com/screener/swingernew"
CHARTINK_SCAN_URL = "https://chartink.com/screener/process"
CHARTINK_BT_URL = "https://chartink.com/backtest/process"

BULL_CLAUSE = (
    "( {57960} ( [=1] 15 minute close > [=1] 15 minute open "
    "and [=1] 15 minute close > [=1] 15 minute vwap "
    "and [=1] 15 minute close > 1 day ago high "
    "and [=1] 15 minute volume >= [=1] 15 minute sma( [=1] 15 minute volume , 20 ) * 3.0 "
    "and [=1] 15 minute rsi( 14 ) > 60 "
    "and [=1] 15 minute adx( 14 ) > 20 "
    "and [=1] 15 minute close >= 1 day ago close * 1.030 "
    "and latest close >= [=1] 15 minute close * 0.990 ) )"
)

BEAR_CLAUSE = (
    "( {57960} ( [=1] 15 minute close < [=1] 15 minute open "
    "and [=1] 15 minute close < [=1] 15 minute vwap "
    "and [=1] 15 minute close < 1 day ago low "
    "and [=1] 15 minute volume >= [=1] 15 minute sma( [=1] 15 minute volume , 20 ) * 3.0 "
    "and [=1] 15 minute rsi( 14 ) < 40 "
    "and [=1] 15 minute adx( 14 ) > 20 "
    "and [=1] 15 minute close <= 1 day ago close * 0.970 "
    "and latest close <= [=1] 15 minute close * 1.010 ) )"
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "capital_per_trade": 25000.0,
    "max_per_side": 2,
    "sides": ["LONG", "SHORT"],
    "sl_pct": 0.8,
    "tgt_pct": 0.0,         # 0 = no fixed cap (hold winners to EOD 15:15 IST)
    "be_trigger_pct": 0.0,  # 0 = disabled (5Y backtest: no premature BE clip)
    "poll_seconds": 60,
    "scan_start_hhmm": "09:40",
    "scan_end_hhmm": "09:50",
    "eod_exit_hhmm": "15:15",
}


def _load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "scan_date": None,
        "last_scan_at": None,
        "positions": [],
        "closed_today": [],
        "total_realized_pnl": 0.0,
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
        "breakevens": 0,
    }


def _save_state(state: dict[str, Any]) -> None:
    PAPER_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _ledger_perf_dir() -> Path:
    try:
        from strategy_engine import PERF_DIR as _ENG_PERF_DIR
        return Path(_ENG_PERF_DIR)
    except Exception:
        return ENGINE_DIR / "data" / "performance"


def _record_ledger_trade(trade: dict[str, Any]) -> None:
    try:
        from trade_ledger import record_closed_trade
        sgn = 1.0 if trade["side"] == "LONG" else -1.0
        pts = round(sgn * (float(trade["exit_price"]) - float(trade["entry_price"])), 2)
        record_closed_trade(
            _ledger_perf_dir(),
            date=str(trade["date"]),
            strategy_id="morning_fno",
            mode="PAPER",
            symbol=str(trade["symbol"]),
            side=str(trade["side"]),
            option=f"{trade['symbol']} MIS ({trade['side']})",
            entry_time=str(trade["entry_time"]),
            exit_time=str(trade["exit_time"]),
            entry_price=float(trade["entry_price"]),
            exit_price=float(trade["exit_price"]),
            exit_reason=str(trade["reason"]),
            pnl_points=pts,
            qty=int(trade["qty"]),
            pnl_rupees=float(trade["pnl_rs"]),
        )
    except Exception as exc:
        logger.debug(f"[MORNING_FNO] ledger skip: {exc}")


def _append_trade_csv(trade: dict[str, Any]) -> None:
    day = str(trade.get("date") or datetime.now(IST).strftime("%Y-%m-%d"))
    parts = day.split("-")
    year, month = (parts[0], parts[1]) if len(parts) == 3 else (datetime.now(IST).strftime("%Y"), datetime.now(IST).strftime("%m"))
    out_dir = PAPER_DIR / year / month
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"morning_fno_paper_{day}.csv"
    fields = [
        "date", "symbol", "side", "qty", "entry_time", "entry_price",
        "exit_time", "exit_price", "sl_price", "target_price",
        "mfe_pct", "exit_pct", "pnl_rs", "reason", "be_armed",
    ]
    write_header = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if write_header:
            w.writeheader()
        w.writerow(trade)


def _open_chartink_session(retries: int = 3) -> tuple[requests.Session, dict[str, str]]:
    last_exc: Exception | None = None
    for attempt in range(retries):
        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0"})
        try:
            page = sess.get(CHARTINK_REFERER, timeout=15)
            page.raise_for_status()
            tok = BeautifulSoup(page.text, "html.parser").find("meta", {"name": "csrf-token"})
            if not tok:
                raise RuntimeError("Chartink CSRF token unavailable")
            headers = {
                "X-CSRF-TOKEN": tok["content"],
                "Referer": CHARTINK_REFERER,
                "X-Requested-With": "XMLHttpRequest",
            }
            return sess, headers
        except Exception as exc:
            last_exc = exc
            sess.close()
            if attempt < retries - 1:
                wait_s = 2 ** (attempt + 1)
                logger.warning(f"[MORNING_FNO] Chartink connect failed (attempt {attempt + 1}/{retries}): {exc} — retrying in {wait_s}s")
                time.sleep(wait_s)
    raise RuntimeError(f"Chartink unavailable after {retries} attempts: {last_exc}") from last_exc


def _fetch_chartink_side(sess: requests.Session, headers: dict[str, str], clause: str) -> list[dict[str, Any]]:
    resp = sess.post(CHARTINK_SCAN_URL, headers=headers, data={"scan_clause": clause}, timeout=25)
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("scan_error"):
        raise RuntimeError(f"Chartink scan error: {payload['scan_error']}")
    rows = [r for r in payload.get("data", []) if r.get("nsecode") not in INDEX_SYMS]
    rows.sort(key=lambda x: abs(float(x.get("per_chg") or 0)), reverse=True)
    return [
        {
            "symbol": str(r["nsecode"]),
            "close": float(r.get("close") or 0),
            "per_chg": float(r.get("per_chg") or 0),
            "volume": int(r.get("volume") or 0),
        }
        for r in rows
    ]


def _detect_chartink_day(sess: requests.Session, headers: dict[str, str]) -> str:
    resp = sess.post(CHARTINK_BT_URL, headers=headers, data={"scan_clause": BEAR_CLAUSE}, timeout=25)
    resp.raise_for_status()
    times = resp.json().get("metaData", [{}])[0].get("tradeTimes", [])
    if times:
        return datetime.fromtimestamp(times[-1] / 1000, tz=IST).date().isoformat()
    return datetime.now(IST).date().isoformat()


def fetch_morning_fno_scan(max_per_side: int = 5) -> dict[str, Any]:
    """Fetch symmetric 15m PDH (Bull) & PDL (Bear) hits from Chartink {33489}."""
    sess, headers = _open_chartink_session()
    scan_day = _detect_chartink_day(sess, headers)
    bulls = _fetch_chartink_side(sess, headers, BULL_CLAUSE)[:max_per_side]
    bears = _fetch_chartink_side(sess, headers, BEAR_CLAUSE)[:max_per_side]
    return {"scan_day": scan_day, "bull": bulls, "bear": bears}


def _get_kotak_ltps(symbols: list[str]) -> dict[str, float]:
    """Fetch live NSE CM spot LTPs from Kotak Neo ONLY (no Yahoo/yfinance)."""
    clean_syms = list({s.upper().strip() for s in symbols if s})
    if not clean_syms:
        return {}
    try:
        from broker_kotak import get_kotak_client
        from swing.swing_runner import _get_kotak_nse_token
    except Exception as exc:
        logger.warning(f"[MORNING_FNO] Kotak import failed: {exc}")
        return {}

    client = get_kotak_client()
    if not client:
        logger.warning("[MORNING_FNO] Kotak client not connected; skipping LTP poll.")
        return {}

    tok_to_sym: dict[str, str] = {}
    instruments: list[dict[str, str]] = []
    for sym in clean_syms:
        tok = _get_kotak_nse_token(sym, client)
        if tok:
            tok_to_sym[str(tok)] = sym
            instruments.append({"instrument_token": str(tok), "exchange_segment": "nse_cm"})
    if not instruments:
        return {}

    out: dict[str, float] = {}
    try:
        res = client.quotes(instrument_tokens=instruments, quote_type="ltp")
        rows = res if isinstance(res, list) else (res.get("data") if isinstance(res, dict) else None)
        if isinstance(rows, list):
            for q in rows:
                tok = str(q.get("exchange_token") or q.get("instrument_token") or q.get("tk") or "")
                sym = tok_to_sym.get(tok) or str(q.get("display_symbol") or q.get("symbol") or "").replace("-EQ", "").upper()
                ltp = float(q.get("ltp") or q.get("lp") or 0)
                if sym and ltp > 0:
                    out[sym] = ltp
    except Exception as exc:
        logger.warning(f"[MORNING_FNO] Kotak batch quote failed: {exc}")
    return out


def _sync_engine_view(engines_dict: dict[str, Any] | None, state: dict[str, Any]) -> None:
    if engines_dict is None:
        return
    open_pos = state.get("positions") or []
    engines_dict["morning_fno"] = {
        "mode": "paper",
        "scan_date": state.get("scan_date"),
        "open_count": len(open_pos),
        "closed_today": len(state.get("closed_today") or []),
        "total_realized_pnl": round(float(state.get("total_realized_pnl") or 0.0), 2),
        "positions": [
            {
                "symbol": p["symbol"],
                "side": p["side"],
                "entry": p["entry_price"],
                "ltp": p.get("last_price", p["entry_price"]),
                "sl": p["sl_price"],
                "tgt": p["target_price"],
                "be_armed": p.get("be_armed", False),
                "unrealized_pnl": p.get("unrealized_pnl", 0.0),
            }
            for p in open_pos
        ],
        "active_position": None,  # Keep None so NIFTY/SENSEX strike resolver ignores it
    }


def _safe_notify(notify_fn: Optional[Callable[..., Any]], msg: str) -> None:
    if not notify_fn:
        return
    try:
        notify_fn(msg)
    except Exception:
        pass


def _close_position(
    state: dict[str, Any],
    pos: dict[str, Any],
    exit_price: float,
    reason: str,
    now: datetime,
    notify_fn: Optional[Callable[..., Any]],
) -> dict[str, Any]:
    sgn = 1.0 if pos["side"] == "LONG" else -1.0
    entry = float(pos["entry_price"])
    qty = int(pos["qty"])
    exit_pct = sgn * (exit_price - entry) / entry * 100.0
    pnl_rs = round(sgn * (exit_price - entry) * qty, 2)
    trade = {
        "date": pos["date"],
        "symbol": pos["symbol"],
        "side": pos["side"],
        "qty": qty,
        "entry_time": pos["entry_time"],
        "entry_price": round(entry, 2),
        "exit_time": now.strftime("%H:%M"),
        "exit_price": round(exit_price, 2),
        "sl_price": round(float(pos["sl_price"]), 2),
        "target_price": round(float(pos["target_price"]), 2),
        "mfe_pct": round(float(pos.get("mfe_pct", 0.0)), 2),
        "exit_pct": round(exit_pct, 2),
        "pnl_rs": pnl_rs,
        "reason": reason,
        "be_armed": bool(pos.get("be_armed", False)),
    }
    state.setdefault("closed_today", []).append(trade)
    state["total_realized_pnl"] = round(float(state.get("total_realized_pnl", 0.0)) + pnl_rs, 2)
    state["total_trades"] = int(state.get("total_trades", 0)) + 1
    if pnl_rs > 50:
        state["wins"] = int(state.get("wins", 0)) + 1
    elif pnl_rs < -50:
        state["losses"] = int(state.get("losses", 0)) + 1
    else:
        state["breakevens"] = int(state.get("breakevens", 0)) + 1
    _append_trade_csv(trade)
    _record_ledger_trade(trade)
    logger.info(
        f"[MORNING_FNO] PAPER EXIT {pos['side']} {pos['symbol']} @ {exit_price:.2f} "
        f"({reason} · {exit_pct:+.2f}% · Rs {pnl_rs:+,.0f})"
    )
    icon = "🟢" if pnl_rs > 50 else ("🔴" if pnl_rs < -50 else "⚪")
    _safe_notify(
        notify_fn,
        f"{icon} <b>9:40 STOCKS EXIT · {pos['symbol']}</b>\n"
        f"{pos['side']} | {reason} @ ₹{exit_price:,.2f} ({exit_pct:+.2f}%)\n"
        f"P&L: ₹{pnl_rs:+,.0f} (MFE: {trade['mfe_pct']:+.2f}%) · <i>Paper Mode</i>",
    )
    return trade


def run_morning_fno_paper_loop(
    stop_event: threading.Event,
    *,
    is_enabled_fn: Optional[Callable[[], bool]] = None,
    get_settings_fn: Optional[Callable[[], dict[str, Any]]] = None,
    notify_fn: Optional[Callable[..., Any]] = None,
    engines_dict: Optional[dict[str, Any]] = None,
) -> None:
    """Background daemon loop for Morning 9:30 AM F&O paper trading."""
    state = _load_state()
    _sync_engine_view(engines_dict, state)
    logger.info("[MORNING_FNO] Paper loop ready (Nifty 500 {57960} · ±3.0% · Vol >= 3x · 09:40 Entry · SL 0.8% · EOD 15:15).")

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")

            raw_cfg = (get_settings_fn() if get_settings_fn else {}) or {}
            cfg = {**DEFAULT_SETTINGS, **raw_cfg}
            enabled = True if is_enabled_fn is None else bool(is_enabled_fn())
            poll_s = max(15, int(cfg["poll_seconds"]))

            if state.get("scan_date") and state.get("scan_date") != today and not state.get("positions"):
                state["closed_today"] = []

            if not enabled and not state.get("positions"):
                stop_event.wait(5.0)
                continue

            # Weekdays only (Mon=0 .. Fri=4)
            is_weekday = now.weekday() < 5

            # 1) Morning scan & paper entry (once per trading day inside scan window)
            if (
                enabled
                and is_weekday
                and state.get("scan_date") != today
                and cfg["scan_start_hhmm"] <= hhmm <= cfg["scan_end_hhmm"]
            ):
                logger.info(f"[MORNING_FNO] Running {cfg['scan_start_hhmm']} IST Chartink scan for {today}...")
                scan = fetch_morning_fno_scan(max_per_side=int(cfg["max_per_side"]))
                if scan["scan_day"] != today:
                    logger.info(
                        f"[MORNING_FNO] Chartink latest day is {scan['scan_day']} (waiting for {today})."
                    )
                else:
                    cap = float(cfg["capital_per_trade"])
                    sl_pct = float(cfg["sl_pct"])
                    tgt_pct = float(cfg["tgt_pct"])
                    allowed_sides = {str(s).upper() for s in (cfg.get("sides") or ["SHORT"])}
                    pairs = [("LONG", scan["bull"]), ("SHORT", scan["bear"])]
                    pairs = [(sd, rows) for sd, rows in pairs if sd in allowed_sides]
                    all_syms = [r["symbol"] for _, rows in pairs for r in rows]
                    ltp_map = _get_kotak_ltps(all_syms)
                    new_positions: list[dict[str, Any]] = []
                    for side, rows in pairs:
                        for row in rows:
                            sym = row["symbol"]
                            ltp = ltp_map.get(sym.upper()) or float(row["close"])
                            if ltp <= 0:
                                continue
                            qty = max(1, int(cap // ltp))
                            sl_px = ltp * (1 - sl_pct / 100) if side == "LONG" else ltp * (1 + sl_pct / 100)
                            tgt_px = (
                                (ltp * (1 + tgt_pct / 100) if side == "LONG" else ltp * (1 - tgt_pct / 100))
                                if tgt_pct > 0
                                else 0.0
                            )
                            pos = {
                                "date": today,
                                "symbol": sym,
                                "side": side,
                                "qty": qty,
                                "entry_time": hhmm,
                                "entry_price": round(ltp, 2),
                                "last_price": round(ltp, 2),
                                "sl_price": round(sl_px, 2),
                                "target_price": round(tgt_px, 2),
                                "be_armed": False,
                                "mfe_pct": 0.0,
                                "unrealized_pnl": 0.0,
                                "scan_per_chg": row["per_chg"],
                            }
                            new_positions.append(pos)
                            logger.info(
                                f"[MORNING_FNO] PAPER ENTRY {side} {sym} x{qty} @ {ltp:.2f} "
                                f"(SL={sl_px:.2f} TGT={tgt_px:.2f})"
                            )

                    state["scan_date"] = today
                    state["last_scan_at"] = now.isoformat()
                    state["positions"] = new_positions
                    state["closed_today"] = []
                    _save_state(state)
                    _sync_engine_view(engines_dict, state)

                    bull_txt = ", ".join(p["symbol"] for p in new_positions if p["side"] == "LONG") or "None"
                    bear_txt = ", ".join(p["symbol"] for p in new_positions if p["side"] == "SHORT") or "None"
                    _safe_notify(
                        notify_fn,
                        f"🚀 <b>9:40 INTRADAY STOCKS ({today} · PAPER)</b>\n"
                        f"🟢 Bull: {bull_txt}\n"
                        f"🔴 Bear: {bear_txt}\n"
                        f"Rules: 09:40 entry · SL {sl_pct}% · "
                        f"{f'TGT {tgt_pct}%' if tgt_pct > 0 else 'Hold to 15:15 EOD'} · ₹{cap:,.0f}/trade",
                    )

            # 2) Monitor open paper positions (SL / BE Shield / Target / EOD 15:15)
            open_positions = list(state.get("positions") or [])
            if open_positions:
                be_trig = float(cfg["be_trigger_pct"])
                ltp_map = _get_kotak_ltps([p["symbol"] for p in open_positions])
                remaining: list[dict[str, Any]] = []
                changed = False
                for pos in open_positions:
                    ltp = ltp_map.get(pos["symbol"].upper())
                    if not ltp or ltp <= 0:
                        remaining.append(pos)
                        continue
                    changed = True
                    side = pos["side"]
                    entry = float(pos["entry_price"])
                    sgn = 1.0 if side == "LONG" else -1.0
                    fav_pct = sgn * (ltp - entry) / entry * 100.0
                    pos["last_price"] = round(ltp, 2)
                    pos["mfe_pct"] = round(max(float(pos.get("mfe_pct", 0.0)), fav_pct), 2)
                    pos["unrealized_pnl"] = round(sgn * (ltp - entry) * int(pos["qty"]), 2)

                    sl_px = float(pos["sl_price"])
                    tgt_px = float(pos["target_price"])
                    be_armed = bool(pos.get("be_armed", False))

                    exit_reason = ""
                    exit_px = ltp
                    if side == "LONG":
                        if ltp <= sl_px:
                            exit_reason, exit_px = ("BE" if be_armed else "SL"), sl_px
                        elif tgt_px > 0 and ltp >= tgt_px:
                            exit_reason, exit_px = "TGT", tgt_px
                        elif be_trig > 0 and not be_armed and fav_pct >= be_trig:
                            pos["sl_price"] = round(entry, 2)
                            pos["be_armed"] = True
                            logger.info(f"[MORNING_FNO] BE SHIELD armed for LONG {pos['symbol']} @ {entry:.2f}")
                    else:
                        if ltp >= sl_px:
                            exit_reason, exit_px = ("BE" if be_armed else "SL"), sl_px
                        elif tgt_px > 0 and ltp <= tgt_px:
                            exit_reason, exit_px = "TGT", tgt_px
                        elif be_trig > 0 and not be_armed and fav_pct >= be_trig:
                            pos["sl_price"] = round(entry, 2)
                            pos["be_armed"] = True
                            logger.info(f"[MORNING_FNO] BE SHIELD armed for SHORT {pos['symbol']} @ {entry:.2f}")

                    if not exit_reason and hhmm >= str(cfg["eod_exit_hhmm"]):
                        exit_reason, exit_px = "EOD", ltp

                    if exit_reason:
                        _close_position(state, pos, exit_px, exit_reason, now, notify_fn)
                    else:
                        remaining.append(pos)

                if changed:
                    state["positions"] = remaining
                    _save_state(state)
                    _sync_engine_view(engines_dict, state)

            stop_event.wait(poll_s)
        except Exception as exc:
            logger.error(f"[MORNING_FNO] Loop error: {exc}", exc_info=True)
            stop_event.wait(10.0)
