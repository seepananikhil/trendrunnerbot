"""Standalone ELITE_V7 Paper Mode Runner for execution_engine (port 8080)."""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import pickle
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

logger = logging.getLogger("engine.swing")

IST = timezone(timedelta(hours=5, minutes=30))
SWING_DIR = Path(__file__).resolve().parent
DATA_DIR = SWING_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

CONFIG_FILE = DATA_DIR / "config.json"
PORTFOLIO_FILE = DATA_DIR / "portfolio.json"
TRADES_FILE = DATA_DIR / "trades.json"
WATCHLIST_FILE = DATA_DIR / "watchlist.json"
FUND_CACHE_FILE = DATA_DIR / "fundamentals_cache.json"
CANDLES_CACHE_FILE = DATA_DIR / "candles_cache.pkl"
KOTAK_NSE_MAP_FILE = DATA_DIR / "kotak_nse_eq_map.json"

_LOCK = threading.Lock()
_FUND_CACHE: dict[str, dict[str, Any]] = {}
_CANDLES_CACHE: dict[str, pd.DataFrame] = {}
_KOTAK_NSE_MAP: dict[str, str] = {}

ELITE_MIN_BO_PCT = 10.0
ELITE_MIN_VOL_MULT = 5.0
ELITE_MIN_TURNOVER = 100_000_000.0  # Rs 10 Cr
ELITE_MIN_WICK = 0.65
ELITE_MIN_ROE = 12.0
ELITE_SL_PCT = -12.0
ELITE_CAT_SL_PCT = -15.0
ELITE_BE_TRIGGER_PCT = 15.0
ELITE_RUNNER_TRIGGER_PCT = 20.0
ELITE_RUNNER_TRAIL_PCT = 35.0
ELITE_SL_COOLDOWN_BARS = 90

DEFAULT_CONFIG = {
    "mode": "paper",
    "enabled": True,
    "strategy": "ELITE_V7 (MCap > 5000 Cr · BO >= 10% · Vol >= 5x · ROE >= 12% · Rising 50 EMA · 35% Trail)",
    "capital_allocated": 1500000.0,
    "base_position_size": 25000.0,
    "max_open_positions": 999,
    "cooldown_target_retrace_pct": 40.0,
    "cooldown_max_wait_days": 8,
    "cooldown_entry_buffer_pct": 1.5,
    "scan_clause": "( {cash} ( ( daily ema( daily close , 200 ) > 20 days ago ema( daily close , 200 ) or daily close <= daily max( 1000 , daily high ) * 0.30 or daily close <= daily max( 500 , daily high ) * 0.30 ) and market cap > 5000 and daily close >= 20 and daily close > daily open and daily close * daily volume >= 25000000 and ( ( daily close >= 1 day ago close * 1.10 and daily volume > daily sma( daily volume , 60 ) * 3.5 and daily rsi( 14 ) > 54 ) or ( daily close >= 1 day ago close * 1.05 and daily volume >= daily sma( daily volume , 60 ) * 3.0 and daily rsi( 14 ) > 54 and daily rsi( 14 ) <= 72 and 1 day ago rsi( 14 ) <= 60 and daily close > daily ema( daily close , 20 ) and daily close - daily low >= ( daily high - daily low ) * 0.65 ) ) ) )",
}


def _read_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _write_json(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def ensure_initialized() -> None:
    if not CONFIG_FILE.exists():
        _write_json(CONFIG_FILE, DEFAULT_CONFIG)
    if not PORTFOLIO_FILE.exists():
        _write_json(PORTFOLIO_FILE, {
            "capital_allocated": DEFAULT_CONFIG["capital_allocated"],
            "total_open": 0,
            "total_invested": 0.0,
            "total_unrealized_pnl": 0.0,
            "last_updated": datetime.now(IST).isoformat(),
            "positions": [],
        })
    if not TRADES_FILE.exists():
        _write_json(TRADES_FILE, {"trades": []})
    if not WATCHLIST_FILE.exists():
        _write_json(WATCHLIST_FILE, {"last_scan": None, "watchlist": []})


def _notify_tg(text: str) -> None:
    try:
        from telegram_notifier import send_telegram_message
        send_telegram_message(text)
    except Exception:
        pass


def _fetch_screener_fundamentals(sym: str) -> dict[str, Any]:
    for path in (f"https://www.screener.in/company/{sym}/consolidated/", f"https://www.screener.in/company/{sym}/"):
        try:
            r = requests.get(path, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            roe = None
            for li in soup.select("#top-ratios li"):
                nm = li.select_one(".name")
                if nm and "ROE" in nm.get_text():
                    num = li.select_one(".number")
                    if num and num.get_text(strip=True):
                        roe = float(num.get_text(strip=True).replace(",", ""))
                        break
            rev_g = earn_g = None
            for tbl in soup.select("table.ranges-table"):
                th = tbl.select_one("th")
                if not th:
                    continue
                hdr = th.get_text(strip=True)
                for tr in tbl.select("tr"):
                    tds = [td.get_text(strip=True) for td in tr.select("td")]
                    if len(tds) == 2 and "TTM" in tds[0]:
                        m = re.search(r"-?\d+(?:\.\d+)?", tds[1].replace(",", ""))
                        if m:
                            if "Sales Growth" in hdr:
                                rev_g = float(m.group(0))
                            elif "Profit Growth" in hdr:
                                earn_g = float(m.group(0))
            if roe is not None and rev_g is not None and earn_g is not None:
                return {"roe": roe, "rev_growth": rev_g, "earn_growth": earn_g, "source": "screener"}
        except Exception:
            continue
    return {}


def _get_fundamentals(sym: str) -> dict[str, Any]:
    global _FUND_CACHE
    s = sym.upper().replace(".NS", "").replace(".BO", "").strip()
    if not _FUND_CACHE and FUND_CACHE_FILE.exists():
        _FUND_CACHE = _read_json(FUND_CACHE_FILE, {})
    cached = _FUND_CACHE.get(s)
    if cached and cached.get("updated_at"):
        try:
            if (datetime.now(IST).date() - datetime.fromisoformat(cached["updated_at"]).date()).days < 30:
                return cached
        except Exception:
            pass
    data = _fetch_screener_fundamentals(s)
    if not data:
        try:
            info = yf.Ticker(f"{s}.NS").info or {}
            if info.get("returnOnEquity") is not None:
                data = {
                    "roe": round(info["returnOnEquity"] * 100.0, 2),
                    "rev_growth": round(info["revenueGrowth"] * 100.0, 2) if info.get("revenueGrowth") is not None else None,
                    "earn_growth": round(info["earningsGrowth"] * 100.0, 2) if info.get("earningsGrowth") is not None else None,
                    "source": "yahoo",
                }
        except Exception:
            data = {}
    if data:
        data["updated_at"] = datetime.now(IST).strftime("%Y-%m-%d")
        _FUND_CACHE[s] = data
        _write_json(FUND_CACHE_FILE, _FUND_CACHE)
        return data
    return cached or {}


def _is_fundamentally_strong(sym: str) -> bool:
    fd = _get_fundamentals(sym)
    roe, rev, earn = fd.get("roe"), fd.get("rev_growth"), fd.get("earn_growth")
    return roe is not None and roe >= ELITE_MIN_ROE and rev is not None and rev > 0 and earn is not None and earn > 0


def _fetch_chartink_today(scan_clause: str) -> tuple[str, list[str]]:
    url = "https://chartink.com/screener/swingernew"
    with requests.Session() as sess:
        sess.headers.update({"User-Agent": "Mozilla/5.0"})
        page = sess.get(url, timeout=15)
        page.raise_for_status()
        tok = BeautifulSoup(page.text, "html.parser").find("meta", {"name": "csrf-token"})
        if not tok:
            raise RuntimeError("Chartink CSRF token unavailable")
        resp = sess.post(
            "https://chartink.com/backtest/process",
            headers={"X-CSRF-TOKEN": tok["content"], "Referer": url, "X-Requested-With": "XMLHttpRequest"},
            data={"scan_clause": scan_clause},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        times = data.get("metaData", [{}])[0].get("tradeTimes", [])
        rows = data.get("aggregatedStockList", [])
        if not times or len(times) != len(rows):
            return datetime.now(IST).strftime("%Y-%m-%d"), []
        latest_day = datetime.fromtimestamp(times[-1] / 1000, tz=IST).date().isoformat()
        latest_syms = sorted(set(rows[-1][::3])) if rows[-1] else []
        return latest_day, latest_syms


def _load_candles_cache() -> dict[str, pd.DataFrame]:
    global _CANDLES_CACHE
    if not _CANDLES_CACHE and CANDLES_CACHE_FILE.exists():
        try:
            with CANDLES_CACHE_FILE.open("rb") as f:
                _CANDLES_CACHE = pickle.load(f)
        except Exception:
            _CANDLES_CACHE = {}
    return _CANDLES_CACHE


def _save_candles_cache(keep_syms: set[str] | None = None) -> None:
    if keep_syms is not None:
        for k in [s for s in list(_CANDLES_CACHE.keys()) if s not in keep_syms]:
            _CANDLES_CACHE.pop(k, None)
    try:
        tmp = CANDLES_CACHE_FILE.with_suffix(".tmp")
        with tmp.open("wb") as f:
            pickle.dump(_CANDLES_CACHE, f)
        tmp.replace(CANDLES_CACHE_FILE)
    except Exception:
        pass


def _get_kotak_nse_token(sym: str, client: Any) -> str | None:
    global _KOTAK_NSE_MAP
    today_s = datetime.now(IST).strftime("%Y-%m-%d")
    if not _KOTAK_NSE_MAP and KOTAK_NSE_MAP_FILE.exists():
        raw = _read_json(KOTAK_NSE_MAP_FILE, {})
        if raw.get("date") == today_s and isinstance(raw.get("tokens"), dict):
            _KOTAK_NSE_MAP = raw["tokens"]
    if not _KOTAK_NSE_MAP and client:
        try:
            url = client.scrip_master(exchange_segment="nse_cm")
            if isinstance(url, str) and url.startswith("http"):
                r = requests.get(url, timeout=15)
                if r.status_code == 200:
                    tokens: dict[str, str] = {}
                    for row in csv.DictReader(io.StringIO(r.text)):
                        grp = (row.get("pGroup") or "").strip().upper()
                        if grp not in ("EQ", "BE", "SM", "ST"):
                            continue
                        sname = (row.get("pSymbolName") or "").strip().upper()
                        psym = (row.get("pSymbol") or "").strip()
                        if sname and psym and (sname not in tokens or grp == "EQ"):
                            tokens[sname] = psym
                    if tokens:
                        _KOTAK_NSE_MAP = tokens
                        _write_json(KOTAK_NSE_MAP_FILE, {"date": today_s, "tokens": tokens})
        except Exception:
            pass
    return _KOTAK_NSE_MAP.get(sym.upper().strip())


def _kotak_today_bar(sym: str, today_s: str) -> pd.DataFrame | None:
    try:
        from broker_kotak import get_kotak_client
        client = get_kotak_client()
        if not client:
            return None
        tok = _get_kotak_nse_token(sym, client)
        if not tok:
            return None
        res = client.quotes(instrument_tokens=[{"instrument_token": tok, "exchange_segment": "nse_cm"}], quote_type="all")
        rows = res if isinstance(res, list) else (res.get("data") if isinstance(res, dict) else None)
        if not rows or not isinstance(rows, list):
            return None
        q = rows[0]
        ohlc = q.get("ohlc") or {}
        ltp = float(q.get("ltp") or 0)
        oo = float(ohlc.get("open") or ltp)
        hh = float(ohlc.get("high") or ltp)
        ll = float(ohlc.get("low") or ltp)
        vv = float(q.get("last_volume") or q.get("volume") or 0)
        if ltp <= 0:
            return None
        bar_ts = today_s
        try:
            if q.get("lstup_time"):
                bar_ts = datetime.fromtimestamp(int(q["lstup_time"]), tz=IST).strftime("%Y-%m-%d")
        except Exception:
            pass
        return pd.DataFrame(
            [{"Open": oo, "High": hh, "Low": ll, "Close": ltp, "Volume": vv}],
            index=pd.DatetimeIndex([pd.Timestamp(bar_ts)]),
        )
    except Exception:
        return None


def _fetch_daily_df(sym: str, force_refresh: bool = True) -> pd.DataFrame | None:
    cache = _load_candles_cache()
    sym_u = sym.upper().strip()
    df = cache.get(sym_u)
    today_s = datetime.now(IST).strftime("%Y-%m-%d")

    need_fetch = df is None or df.empty or (force_refresh and str(df.index[-1])[:10] < today_s)
    if need_fetch:
        delta_df = _kotak_today_bar(sym_u, today_s) if (df is not None and not df.empty) else None
        if delta_df is None or delta_df.empty:
            try:
                ydf = yf.download(f"{sym_u}.NS", period="1y" if df is None else "1mo", interval="1d", progress=False, auto_adjust=True)
                if ydf is not None and not ydf.empty:
                    if isinstance(ydf.columns, pd.MultiIndex):
                        ydf.columns = [c[0] for c in ydf.columns]
                    delta_df = ydf[["Open", "High", "Low", "Close", "Volume"]].dropna()
                    delta_df.index = pd.to_datetime(delta_df.index).tz_localize(None)
            except Exception:
                delta_df = None
        if delta_df is not None and not delta_df.empty:
            if df is not None and not df.empty:
                df = pd.concat([df[["Open", "High", "Low", "Close", "Volume"]], delta_df])
            else:
                df = delta_df
            df = df[~df.index.duplicated(keep="last")].sort_index().tail(350)
            cache[sym_u] = df

    if df is None or df.empty:
        return None
    out = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    out.index = pd.to_datetime(out.index).tz_localize(None)
    out = out.sort_index()
    out["EMA20"] = out["Close"].ewm(span=20, adjust=False).mean()
    out["EMA50"] = out["Close"].ewm(span=50, adjust=False).mean()
    out["VSMA60"] = out["Volume"].rolling(60, min_periods=10).mean()
    return out


def _in_sl_cooldown(sym: str, trades: list[dict[str, Any]], df: pd.DataFrame) -> bool:
    sl_dates = [t.get("exit_date") for t in trades if t.get("symbol") == sym and float(t.get("pnl", 0)) < 0 and t.get("exit_date")]
    if not sl_dates:
        return False
    last_sl = pd.Timestamp(max(sl_dates))
    return len(df.loc[df.index > last_sl]) < ELITE_SL_COOLDOWN_BARS


def run_swing_cycle() -> dict[str, Any]:
    with _LOCK:
        ensure_initialized()
        cfg = _read_json(CONFIG_FILE, DEFAULT_CONFIG)
        port = _read_json(PORTFOLIO_FILE, {"positions": []})
        trade_db = _read_json(TRADES_FILE, {"trades": []})
        wl_db = _read_json(WATCHLIST_FILE, {"watchlist": []})

        positions: list[dict[str, Any]] = list(port.get("positions", []))
        closed_trades: list[dict[str, Any]] = list(trade_db.get("trades", []))
        watchlist: list[dict[str, Any]] = list(wl_db.get("watchlist", []))

        today = datetime.now(IST).strftime("%Y-%m-%d")
        lot_size = float(cfg.get("base_position_size", 25000.0))
        max_wait = int(cfg.get("cooldown_max_wait_days", 8))
        retrace_frac = float(cfg.get("cooldown_target_retrace_pct", 40.0)) / 100.0
        entry_buf = 1.0 + float(cfg.get("cooldown_entry_buffer_pct", 1.5)) / 100.0

        # 1. Update open positions & check exits
        surviving: list[dict[str, Any]] = []
        closed_now: list[dict[str, Any]] = []
        for pos in positions:
            sym = pos["symbol"]
            df = _fetch_daily_df(sym)
            if df is None or df.empty:
                surviving.append(pos)
                continue
            bar_dt = df.index[-1].strftime("%Y-%m-%d")
            c = float(df["Close"].iloc[-1])
            hh = float(df["High"].iloc[-1])
            ll = float(df["Low"].iloc[-1])
            oo = float(df["Open"].iloc[-1])
            ep = float(pos["entry_price"])
            if pos.get("_last_bar_dt") != bar_dt:
                pos["days_held"] = int(pos.get("days_held", 0)) + 1
                pos["_last_bar_dt"] = bar_dt
            pos["highest_price"] = max(float(pos.get("highest_price", ep)), hh)
            pos["highest_close"] = max(float(pos.get("highest_close", ep)), c)
            pos["cmp"] = round(c, 2)
            hr = (pos["highest_close"] - ep) / ep * 100.0

            ex, exp, reason = False, c, ""
            if not pos.get("runner_mode", False):
                if ll <= ep * (1.0 + ELITE_CAT_SL_PCT / 100.0) and not pos.get("be_active", False):
                    ex = True
                    cat_px = ep * (1.0 + ELITE_CAT_SL_PCT / 100.0)
                    exp = min(oo, cat_px) if oo < cat_px else cat_px
                    reason = "Catastrophe Stop (-15% Intraday)"
                elif pos.get("be_active", False) and c <= ep * 1.005:
                    ex, reason = True, "Break-Even Shield Exit (+0.5%)"
                elif c <= ep * (1.0 + ELITE_SL_PCT / 100.0):
                    ex, reason = True, "Initial SL (-12% Close)"
            else:
                pk = float(pos.get("runner_peak_price", pos["highest_close"]))
                trail_sl = max(pk * (1.0 - ELITE_RUNNER_TRAIL_PCT / 100.0), ep * 1.005 if pos.get("be_active") else 0.0)
                if c < trail_sl:
                    ex, reason = True, f"Long-Term Runner Trail (-{ELITE_RUNNER_TRAIL_PCT:.0f}%)"

            if ex:
                qty = int(pos["qty"])
                pnl = round(qty * (exp - ep), 2)
                pnl_pct = round((exp / ep - 1.0) * 100.0, 2)
                ct = {
                    "symbol": sym,
                    "signal_date": pos.get("signal_date", ""),
                    "entry_date": pos["entry_date"],
                    "exit_date": bar_dt,
                    "entry_price": round(ep, 2),
                    "exit_price": round(exp, 2),
                    "qty": qty,
                    "invested": round(qty * ep, 2),
                    "pnl": pnl,
                    "pnl_pct": pnl_pct,
                    "days_held": pos.get("days_held", 0),
                    "reason": reason,
                }
                closed_now.append(ct)
                closed_trades.append(ct)
                icon = "✅" if pnl >= 0 else "❌"
                _notify_tg(
                    f"🏁 <b>SWINGER EXIT · {sym}</b>\n"
                    f"{icon} <b>PnL:</b> {'+' if pnl >= 0 else ''}₹{pnl:,.0f} ({pnl_pct:+.1f}%)\n"
                    f"💵 ₹{ep:,.2f} → ₹{exp:,.2f} ({qty} qty)\n"
                    f"📍 {reason} · Held {ct['days_held']}d"
                )
            else:
                if hr >= ELITE_BE_TRIGGER_PCT:
                    pos["be_active"] = True
                if hr >= ELITE_RUNNER_TRIGGER_PCT and not pos.get("runner_mode", False):
                    pos["runner_mode"] = True
                    pos["runner_peak_price"] = pos["highest_close"]
                elif pos.get("runner_mode", False) and pos["highest_close"] > float(pos.get("runner_peak_price", ep)):
                    pos["runner_peak_price"] = pos["highest_close"]
                qty = int(pos["qty"])
                pos["unrealized_pnl"] = round(qty * (c - ep), 2)
                pos["unrealized_pnl_pct"] = round((c / ep - 1.0) * 100.0, 2)
                surviving.append(pos)

        positions = surviving
        held = {p["symbol"] for p in positions}

        # 2. Check Radar pullbacks for entries
        rem_wl: list[dict[str, Any]] = []
        for item in watchlist:
            sym = item["symbol"]
            if sym in held:
                continue
            df = _fetch_daily_df(sym)
            if df is None or df.empty:
                rem_wl.append(item)
                continue
            bar_dt = df.index[-1].strftime("%Y-%m-%d")
            alert_dt = item["alert_date"]
            if bar_dt <= alert_dt:
                rem_wl.append(item)
                continue
            bars_since = len(df.loc[df.index > pd.Timestamp(alert_dt)])
            c = float(df["Close"].iloc[-1])
            ll = float(df["Low"].iloc[-1])
            ema20 = float(df["EMA20"].iloc[-1])
            bl = float(item["blast_low"])
            pb = float(item["target_pb_price"])
            if bars_since > max_wait or c < bl:
                continue
            if (ll <= pb * entry_buf or (ema20 > 0 and ll <= ema20 * (entry_buf + 0.005))) and c >= bl:
                qty = int(lot_size // c)
                if qty > 0:
                    inv = round(qty * c, 2)
                    sl_px = round(c * (1.0 + ELITE_SL_PCT / 100.0), 2)
                    positions.append({
                        "symbol": sym,
                        "signal_date": alert_dt,
                        "entry_date": bar_dt,
                        "entry_price": round(c, 2),
                        "cmp": round(c, 2),
                        "qty": qty,
                        "invested": inv,
                        "sl_price": sl_px,
                        "highest_price": float(df["High"].iloc[-1]),
                        "highest_close": c,
                        "runner_mode": False,
                        "runner_peak_price": c,
                        "be_active": False,
                        "days_held": 0,
                        "unrealized_pnl": 0.0,
                        "unrealized_pnl_pct": 0.0,
                        "_last_bar_dt": bar_dt,
                    })
                    held.add(sym)
                    _notify_tg(
                        f"🟢 <b>SWINGER ENTRY · {sym}</b>\n"
                        f"💵 ₹{c:,.2f} ({qty} qty · ₹{inv:,.0f})\n"
                        f"🛑 SL: ₹{sl_px:,.2f} ({ELITE_SL_PCT:.0f}%)\n"
                        f"⚡ <i>ELITE_V7 Paper</i>"
                    )
                    continue
            item["current_price"] = round(c, 2)
            item["days_on_radar"] = bars_since
            rem_wl.append(item)

        # 3. Scan today's Chartink hits for new ELITE_V7 Radar setups
        scan_day, raw_syms = _fetch_chartink_today(cfg["scan_clause"])
        for sym in raw_syms:
            if sym in held or any(w["symbol"] == sym for w in rem_wl):
                continue
            df = _fetch_daily_df(sym)
            if df is None or len(df) < 21:
                continue
            bar_dt = df.index[-1].strftime("%Y-%m-%d")
            if bar_dt != scan_day or _in_sl_cooldown(sym, closed_trades, df):
                continue
            c = float(df["Close"].iloc[-1])
            prev_c = float(df["Close"].iloc[-2])
            oo = float(df["Open"].iloc[-1])
            hh = float(df["High"].iloc[-1])
            ll = float(df["Low"].iloc[-1])
            vv = float(df["Volume"].iloc[-1])
            vsma60 = float(df["VSMA60"].iloc[-1])
            if (c * vv) < ELITE_MIN_TURNOVER or vsma60 <= 0:
                continue
            wk = (c - ll) / (hh - ll) if (hh - ll) > 0 else 1.0
            bo = ((c - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0
            vx = vv / vsma60
            if wk < ELITE_MIN_WICK or bo < ELITE_MIN_BO_PCT or vx < ELITE_MIN_VOL_MULT:
                continue
            if float(df["EMA50"].iloc[-1]) <= float(df["EMA50"].iloc[-21]):
                continue
            if not _is_fundamentally_strong(sym):
                continue
            pb = round(c - retrace_frac * (c - oo), 2)
            rem_wl.append({
                "symbol": sym,
                "alert_date": bar_dt,
                "alert_price": round(c, 2),
                "current_price": round(c, 2),
                "bo_pct": round(bo, 2),
                "vol_mult": round(vx, 1),
                "target_pb_price": pb,
                "blast_low": round(ll, 2),
                "days_on_radar": 0,
                "status": "Awaiting pullback",
            })
            _notify_tg(
                f"📡 <b>SWINGER RADAR · {sym}</b>\n"
                f"🚀 ₹{c:,.2f} ({bo:+.1f}% · {vx:.1f}x Vol)\n"
                f"🎯 Pullback Target: ₹{pb:,.2f} | Floor: ₹{ll:,.2f}"
            )

        total_inv = round(sum(float(p["invested"]) for p in positions), 2)
        total_unrl = round(sum(float(p.get("unrealized_pnl", 0.0)) for p in positions), 2)
        port_out = {
            "capital_allocated": float(cfg.get("capital_allocated", 1500000.0)),
            "total_open": len(positions),
            "total_invested": total_inv,
            "total_unrealized_pnl": total_unrl,
            "last_updated": datetime.now(IST).isoformat(),
            "positions": positions,
        }
        _write_json(PORTFOLIO_FILE, port_out)
        _write_json(TRADES_FILE, {"trades": closed_trades})
        _write_json(WATCHLIST_FILE, {"last_scan": today, "scan_date": scan_day, "watchlist": rem_wl})
        _save_candles_cache(held | {w["symbol"] for w in rem_wl})
        _unrl_sign = "+" if total_unrl >= 0 else "-"
        _realized_today = round(sum(float(t.get("pnl", 0.0)) for t in closed_now), 2)
        _rt_sign = "+" if _realized_today >= 0 else "-"
        _notify_tg(
            f"📈 <b>SWINGER DAILY SUMMARY ({scan_day})</b>\n"
            f"📦 <b>Open Positions:</b> {len(positions)} (Invested ₹{total_inv:,.0f})\n"
            f"💰 <b>Unrealized PnL:</b> {_unrl_sign}₹{abs(total_unrl):,.0f}\n"
            f"📡 <b>Radar:</b> {len(rem_wl)} | <b>Closed Today:</b> {len(closed_now)} ({_rt_sign}₹{abs(_realized_today):,.0f})"
        )
        logger.info(f"[SWING] Paper cycle complete ({scan_day}): Open={len(positions)}, Radar={len(rem_wl)}, ClosedToday={len(closed_now)}")
        return get_swing_state()


def get_swing_state() -> dict[str, Any]:
    ensure_initialized()
    cfg = _read_json(CONFIG_FILE, DEFAULT_CONFIG)
    port = _read_json(PORTFOLIO_FILE, {"positions": []})
    trades = _read_json(TRADES_FILE, {"trades": []}).get("trades", [])
    wl = _read_json(WATCHLIST_FILE, {"watchlist": []})
    realized = round(sum(float(t.get("pnl", 0.0)) for t in trades), 2)
    unrl = round(float(port.get("total_unrealized_pnl", 0.0)), 2)
    wins = sum(1 for t in trades if float(t.get("pnl", 0.0)) > 0)
    return {
        "ok": True,
        "config": cfg,
        "portfolio": port,
        "watchlist": wl.get("watchlist", []),
        "last_scan": wl.get("last_scan"),
        "scan_date": wl.get("scan_date"),
        "trades": trades,
        "summary": {
            "capital_allocated": float(cfg.get("capital_allocated", 1500000.0)),
            "base_position_size": float(cfg.get("base_position_size", 25000.0)),
            "active_positions": len(port.get("positions", [])),
            "radar_count": len(wl.get("watchlist", [])),
            "closed_trades": len(trades),
            "wins": wins,
            "losses": len(trades) - wins,
            "total_invested": float(port.get("total_invested", 0.0)),
            "realized_pnl": realized,
            "unrealized_pnl": unrl,
            "combined_pnl": round(realized + unrl, 2),
        },
    }


def run_swing_paper_loop(stop_event: threading.Event) -> None:
    """Run ELITE_V7 paper scan daily pre-close (15:25 IST, weekdays)."""
    ensure_initialized()
    last_run_day: str | None = None
    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today_s = now.strftime("%Y-%m-%d")
            if now.weekday() < 5 and (now.hour, now.minute) >= (15, 25) and last_run_day != today_s:
                run_swing_cycle()
                last_run_day = today_s
        except Exception as exc:
            logger.error(f"[SWING] Daily loop error: {exc}")
        stop_event.wait(30.0)
