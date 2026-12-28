"""Standalone SS3 Pure-Chartink + Kotak-Only Paper Mode Runner for execution_engine (port 8080)."""
from __future__ import annotations

import csv
import io
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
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
KOTAK_NSE_MAP_FILE = DATA_DIR / "kotak_nse_eq_map.json"

_LOCK = threading.Lock()
_KOTAK_NSE_MAP: dict[str, str] = {}

SS3_BE_TRIGGER_PCT = 20.0
SS3_SL_COOLDOWN_DAYS = 21  # ~15 trading days

FULL_SS3_CLAUSE = (
    "( {cash} ( market cap > 1000 "
    "and daily close >= 100 and daily close <= 3000 "
    "and daily close > daily open "
    "and daily close * daily volume >= 100000000 "
    "and daily close * daily volume <= 10000000000 "
    "and daily volume >= daily sma( daily volume , 60 ) * 6.0 "
    "and daily close - daily low >= ( daily high - daily low ) * 0.80 "
    "and daily close <= daily max( 500 , daily high ) * 0.90 "
    "and ( "
    "( daily close >= 1 day ago close * 1.10 "
    "and daily ema( daily close , 50 ) > 20 days ago ema( daily close , 50 ) "
    "and ( daily ema( daily close , 200 ) > 20 days ago ema( daily close , 200 ) "
    "or daily close <= daily max( 500 , daily high ) * 0.30 ) ) "
    "or ( daily close <= daily max( 500 , daily high ) * 0.60 "
    "and daily close > daily ema( daily close , 200 ) "
    "and daily close >= 1 day ago close * 1.08 ) "
    ") ) )"
)

DEFAULT_CONFIG = {
    "mode": "paper",  # Flip to "live" in swing/data/config.json to auto-place CNC Limit Buy wick orders
    "enabled": True,
    "strategy": "SS3 Pure-Chartink (MCap > 1000 Cr · Rs 100-3000 · Path A+B · Vol >= 6x · Wick >= 0.80 · Turn Rs 10-1000 Cr · DD500 <= -10%)",
    "capital_allocated": 300000.0,
    "base_position_size": 25000.0,
    "option_reserve_cash": 50000.0,  # Hard reserve kept untouched for option-buying strategies
    "max_open_positions": 12,
    "cooldown_target_retrace_pct": 40.0,
    "cooldown_max_wait_days": 3,
    "scan_clause": FULL_SS3_CLAUSE,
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


def _get_today_quote(sym: str) -> dict[str, Any] | None:
    """Fetch today's OHLCV quote from Kotak Neo (primary) with lightweight yfinance 5d fallback."""
    sym_u = sym.upper().strip()
    now_ist = datetime.now(IST)
    today_s = now_ist.strftime("%Y-%m-%d")
    if now_ist.weekday() < 5 and (now_ist.hour, now_ist.minute) >= (9, 15):
        try:
            from broker_kotak import get_kotak_client
            client = get_kotak_client()
            tok = _get_kotak_nse_token(sym_u, client) if client else None
            if client and tok:
                res = client.quotes(instrument_tokens=[{"instrument_token": tok, "exchange_segment": "nse_cm"}], quote_type="all")
                rows = res if isinstance(res, list) else (res.get("data") if isinstance(res, dict) else None)
                if rows and isinstance(rows, list):
                    q = rows[0]
                    ohlc = q.get("ohlc") or {}
                    ltp = float(q.get("ltp") or 0)
                    vv = float(q.get("last_volume") or q.get("volume") or 0)
                    if ltp > 0 and vv > 0:
                        bar_ts = today_s
                        try:
                            if q.get("lstup_time"):
                                ts_dt = datetime.fromtimestamp(int(q["lstup_time"]), tz=IST)
                                if ts_dt.weekday() >= 5:
                                    return None
                                bar_ts = ts_dt.strftime("%Y-%m-%d")
                        except Exception:
                            pass
                        return {
                            "date": bar_ts,
                            "open": float(ohlc.get("open") or ltp),
                            "high": float(ohlc.get("high") or ltp),
                            "low": float(ohlc.get("low") or ltp),
                            "close": ltp,
                            "volume": vv,
                            "source": "kotak",
                        }
        except Exception:
            pass
    try:
        import yfinance as yf
        ydf = yf.download(f"{sym_u}.NS", period="5d", interval="1d", progress=False, auto_adjust=True)
        if ydf is not None and not ydf.empty:
            if hasattr(ydf.columns, "levels"):
                ydf.columns = [c[0] for c in ydf.columns]
            ydf = ydf[["Open", "High", "Low", "Close", "Volume"]].dropna()
            if not ydf.empty:
                r = ydf.iloc[-1]
                return {
                    "date": str(ydf.index[-1])[:10],
                    "open": float(r["Open"]),
                    "high": float(r["High"]),
                    "low": float(r["Low"]),
                    "close": float(r["Close"]),
                    "volume": float(r["Volume"]),
                    "source": "yahoo",
                }
    except Exception:
        pass
    return None


def _in_sl_cooldown(sym: str, trades: list[dict[str, Any]], today_s: str) -> bool:
    sl_dates = [t.get("exit_date") for t in trades if t.get("symbol") == sym and float(t.get("pnl", 0)) < 0 and t.get("exit_date")]
    if not sl_dates:
        return False
    try:
        last_sl = datetime.fromisoformat(max(sl_dates)[:10]).date()
        cur = datetime.fromisoformat(today_s[:10]).date()
        return (cur - last_sl).days < SS3_SL_COOLDOWN_DAYS
    except Exception:
        return False


def _trading_days_between(start_s: str, end_s: str) -> int:
    try:
        s = datetime.fromisoformat(start_s[:10]).date()
        e = datetime.fromisoformat(end_s[:10]).date()
        if e <= s:
            return 0
        cnt = 0
        d = s + timedelta(days=1)
        while d <= e:
            if d.weekday() < 5:
                cnt += 1
            d += timedelta(days=1)
        return cnt
    except Exception:
        return 0


def run_swing_cycle(radar_only: bool = False) -> dict[str, Any]:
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
        max_slots = int(cfg.get("max_open_positions", 12))
        max_wait = int(cfg.get("cooldown_max_wait_days", 3))
        retrace_frac = float(cfg.get("cooldown_target_retrace_pct", 40.0)) / 100.0

        # 1. Update open positions & check SS3 exits (hold winners; SL below signal low * 0.99, BE +0.5% after +20%)
        surviving: list[dict[str, Any]] = []
        closed_now: list[dict[str, Any]] = []
        if not radar_only:
            for pos in positions:
                sym = pos["symbol"]
                q = _get_today_quote(sym)
                if not q:
                    surviving.append(pos)
                    continue
                bar_dt, c, hh = q["date"], q["close"], q["high"]
                ep = float(pos["entry_price"])
                sl_px = float(pos.get("sl_price", ep * 0.88))
                if pos.get("_last_bar_dt") != bar_dt:
                    pos["days_held"] = int(pos.get("days_held", 0)) + 1
                    pos["_last_bar_dt"] = bar_dt
                pos["highest_price"] = max(float(pos.get("highest_price", ep)), hh)
                pos["highest_close"] = max(float(pos.get("highest_close", ep)), c)
                pos["cmp"] = round(c, 2)
                hr = (pos["highest_close"] - ep) / ep * 100.0

                ex, exp, reason = False, c, ""
                if c < sl_px:
                    ex, reason = True, f"Signal-Low SL (₹{sl_px:,.2f})"
                elif pos.get("be_active", False) and c < ep * 1.005:
                    ex, reason = True, "Break-Even Shield Exit (+0.5%)"

                if ex:
                    qty = int(pos["qty"])
                    if str(cfg.get("mode", "paper")).lower() == "live":
                        sell_oid, _, sell_err = _place_live_cnc_market_sell(sym, qty)
                        if not sell_oid:
                            logger.error(f"[SWING] Live EXIT failed for {sym}: {sell_err}")
                            _notify_tg(f"⚠️ <b>SS3 LIVE EXIT FAILED · {sym}</b>\n{sell_err}")
                            surviving.append(pos)
                            continue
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
                        f"🏁 <b>SS3 EXIT · {sym}</b>\n"
                        f"{icon} <b>PnL:</b> {'+' if pnl >= 0 else ''}₹{pnl:,.0f} ({pnl_pct:+.1f}%)\n"
                        f"💵 ₹{ep:,.2f} → ₹{exp:,.2f} ({qty} qty)\n"
                        f"📍 {reason} · Held {ct['days_held']}d"
                    )
                else:
                    if hr >= SS3_BE_TRIGGER_PCT:
                        pos["be_active"] = True
                    qty = int(pos["qty"])
                    pos["unrealized_pnl"] = round(qty * (c - ep), 2)
                    pos["unrealized_pnl_pct"] = round((c / ep - 1.0) * 100.0, 2)
                    surviving.append(pos)
            positions = surviving

        held = {p["symbol"] for p in positions}

        # 2. Check Radar pullbacks for entries
        rem_wl: list[dict[str, Any]] = []
        if not radar_only:
            for item in watchlist:
                sym = item["symbol"]
                if sym in held:
                    continue
                q = _get_today_quote(sym)
                if not q:
                    rem_wl.append(item)
                    continue
                bar_dt = q["date"]
                alert_dt = item["alert_date"]
                if bar_dt <= alert_dt:
                    rem_wl.append(item)
                    continue
                days_since = _trading_days_between(alert_dt, bar_dt)
                if days_since > max_wait:
                    continue
                oo, hh, ll, c = q["open"], q["high"], q["low"], q["close"]
                bl = float(item["blast_low"])
                pb = float(item["target_pb_price"])
                # In live mode, entries happen intraday via 09:16 IST CNC Limit Buy orders (poll_live_radar_fills).
                if str(cfg.get("mode", "paper")).lower() == "live":
                    item.pop("live_order_id", None)
                    item.pop("live_order_date", None)
                    item["current_price"] = round(c, 2)
                    item["days_on_radar"] = days_since
                    item["status"] = "Awaiting next-day Limit Buy"
                    rem_wl.append(item)
                    continue
                if ll <= pb and len(positions) < max_slots:
                    ep = round(min(oo, pb) if oo < pb else pb, 2)
                    qty = int(lot_size // ep)
                    if qty > 0:
                        inv = round(qty * ep, 2)
                        sl_px = round(bl * 0.99, 2)
                        positions.append({
                            "symbol": sym,
                            "signal_date": alert_dt,
                            "entry_date": bar_dt,
                            "entry_price": ep,
                            "cmp": round(c, 2),
                            "qty": qty,
                            "invested": inv,
                            "sl_price": sl_px,
                            "highest_price": max(hh, ep),
                            "highest_close": max(c, ep),
                            "be_active": False,
                            "days_held": 0,
                            "unrealized_pnl": round(qty * (c - ep), 2),
                            "unrealized_pnl_pct": round((c / ep - 1.0) * 100.0, 2),
                            "_last_bar_dt": bar_dt,
                        })
                        held.add(sym)
                        _notify_tg(
                            f"🟢 <b>SS3 ENTRY · {sym}</b>\n"
                            f"💵 ₹{ep:,.2f} ({qty} qty · ₹{inv:,.0f})\n"
                            f"🛑 SL: ₹{sl_px:,.2f} (Signal Low −1%)\n"
                            f"⚡ <i>SS3 Pure-Chartink Paper</i>"
                        )
                        continue
                item["current_price"] = round(c, 2)
                item["days_on_radar"] = days_since
                rem_wl.append(item)
        else:
            rem_wl = list(watchlist)

        # 3. Run full SS3 Chartink scan (all EMA/Volume/Wick/DD500/Turnover filtering happens on Chartink!)
        scan_day, raw_syms = _fetch_chartink_today(cfg["scan_clause"])
        new_radar_cnt = 0
        for sym in raw_syms:
            if sym in held or any(w["symbol"] == sym for w in rem_wl):
                continue
            if _in_sl_cooldown(sym, closed_trades, scan_day):
                continue
            q = _get_today_quote(sym)
            if not q:
                continue
            oo, ll, c = q["open"], q["low"], q["close"]
            pb = round(c - retrace_frac * (c - oo), 2)
            rem_wl.append({
                "symbol": sym,
                "alert_date": scan_day,
                "alert_price": round(c, 2),
                "current_price": round(c, 2),
                "target_pb_price": pb,
                "blast_low": round(ll, 2),
                "days_on_radar": 0,
                "status": "Awaiting pullback",
            })
            new_radar_cnt += 1
            _notify_tg(
                f"📡 <b>SS3 RADAR · {sym}</b>\n"
                f"🚀 Breakout Close: ₹{c:,.2f}\n"
                f"🎯 Pullback Target: ₹{pb:,.2f} | Floor: ₹{ll:,.2f}"
            )

        total_inv = round(sum(float(p["invested"]) for p in positions), 2)
        total_unrl = round(sum(float(p.get("unrealized_pnl", 0.0)) for p in positions), 2)
        _write_json(PORTFOLIO_FILE, {
            "capital_allocated": float(cfg.get("capital_allocated", 300000.0)),
            "total_open": len(positions),
            "total_invested": total_inv,
            "total_unrealized_pnl": total_unrl,
            "last_updated": datetime.now(IST).isoformat(),
            "positions": positions,
        })
        _write_json(TRADES_FILE, {"trades": closed_trades})
        _write_json(WATCHLIST_FILE, {"last_scan": today, "scan_date": scan_day, "watchlist": rem_wl})
        logger.info(f"[SWING] SS3 Pure-Chartink ({'radar_only' if radar_only else 'full'}, {scan_day}): Open={len(positions)}, Radar={len(rem_wl)} (+{new_radar_cnt}), ClosedToday={len(closed_now)}")
        return get_swing_state()


def update_swing_config(updates: dict[str, Any]) -> dict[str, Any]:
    """Safely update runtime SS3 swing config fields (mode, capital, lot, reserve, max_slots)."""
    with _LOCK:
        ensure_initialized()
        cfg = _read_json(CONFIG_FILE, DEFAULT_CONFIG)
        if "mode" in updates:
            m = str(updates["mode"]).strip().lower()
            if m in ("paper", "live"):
                cfg["mode"] = m
        for k, lo in (
            ("capital_allocated", 25000.0),
            ("base_position_size", 5000.0),
            ("option_reserve_cash", 0.0),
        ):
            if k in updates and updates[k] is not None:
                cfg[k] = max(lo, float(updates[k]))
        if "max_open_positions" in updates and updates["max_open_positions"] is not None:
            cfg["max_open_positions"] = max(1, int(updates["max_open_positions"]))
        _write_json(CONFIG_FILE, cfg)
        logger.info(
            f"[SWING] Config updated: mode={cfg.get('mode')}, pool={cfg.get('capital_allocated')}, "
            f"lot={cfg.get('base_position_size')}, reserve={cfg.get('option_reserve_cash')}, slots={cfg.get('max_open_positions')}"
        )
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
            "capital_allocated": float(cfg.get("capital_allocated", 300000.0)),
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


def _get_kotak_cash(client: Any) -> float:
    """Best-effort live available cash from Kotak Neo limits()."""
    try:
        res = client.limits()
        if not isinstance(res, dict):
            return 0.0
        for key in ("Net", "net", "MarginAvailable", "availableCash", "CollateralValue"):
            val = res.get(key)
            if val is not None:
                return float(str(val).replace(",", ""))
        data = res.get("data")
        if isinstance(data, dict):
            for key in ("Net", "net", "availableCash", "cash"):
                val = data.get(key)
                if val is not None:
                    return float(str(val).replace(",", ""))
    except Exception:
        pass
    return 0.0


def _place_live_cnc_limit_buy(sym: str, pb_price: float, lot_size: float, reserve_cash: float) -> tuple[str | None, int, str]:
    """Place a live Kotak CNC DAY Limit Buy at pb_price (protects option_reserve_cash)."""
    try:
        from broker_kotak import get_kotak_client
        client = get_kotak_client()
        if not client:
            return None, 0, "Kotak client not connected"
        cash = _get_kotak_cash(client)
        usable_cash = cash - reserve_cash
        if usable_cash < lot_size:
            return None, 0, f"Insufficient free cash after ₹{reserve_cash:,.0f} option reserve (cash=₹{cash:,.0f})"
        qty = int(lot_size // pb_price)
        if qty <= 0:
            return None, 0, f"Lot ₹{lot_size:,.0f} too small for price ₹{pb_price:.2f}"
        trd_sym = f"{sym.upper().strip()}-EQ"
        resp = client.place_order(
            exchange_segment="nse_cm",
            product="CNC",
            price=f"{round(pb_price, 2):.2f}",
            order_type="L",
            quantity=str(qty),
            validity="DAY",
            trading_symbol=trd_sym,
            transaction_type="B",
            amo="NO",
        )
        if isinstance(resp, dict) and resp.get("stat") == "Ok" and resp.get("nOrdNo"):
            return str(resp["nOrdNo"]), qty, ""
        return None, 0, str(resp)
    except Exception as exc:
        return None, 0, str(exc)


def _place_live_cnc_market_sell(sym: str, qty: int) -> tuple[str | None, float, str]:
    """Place a live Kotak CNC Market SELL on SL/BE exit (checks sellable qty first)."""
    try:
        from broker_kotak import get_kotak_client
        client = get_kotak_client()
        if not client:
            return None, 0.0, "Kotak client not connected"
        sym_u = sym.upper().strip()
        sellable = qty
        try:
            hres = client.holdings()
            rows = (hres.get("data") or []) if isinstance(hres, dict) else []
            for h in rows:
                hsym = str(h.get("symbol") or h.get("displaySymbol") or "").strip().upper()
                if hsym == sym_u:
                    sellable = int(h.get("sellableQuantity") or h.get("quantity") or 0)
                    break
        except Exception:
            pass
        if sellable <= 0:
            return None, 0.0, f"Sellable qty is 0 for {sym_u}"
        sell_qty = min(qty, sellable)
        resp = client.place_order(
            exchange_segment="nse_cm",
            product="CNC",
            price="0",
            order_type="MKT",
            quantity=str(sell_qty),
            validity="DAY",
            trading_symbol=f"{sym_u}-EQ",
            transaction_type="S",
            amo="NO",
        )
        if isinstance(resp, dict) and resp.get("stat") == "Ok" and resp.get("nOrdNo"):
            return str(resp["nOrdNo"]), 0.0, ""
        return None, 0.0, str(resp)
    except Exception as exc:
        return None, 0.0, str(exc)


def arm_live_radar_orders() -> None:
    """At 09:16 IST (live mode only), place DAY CNC Limit Buy orders at PB for active Radar setups."""
    with _LOCK:
        ensure_initialized()
        cfg = _read_json(CONFIG_FILE, DEFAULT_CONFIG)
        if str(cfg.get("mode", "paper")).lower() != "live":
            return
        port = _read_json(PORTFOLIO_FILE, {"positions": []})
        wl_db = _read_json(WATCHLIST_FILE, {"watchlist": []})
        positions = list(port.get("positions", []))
        watchlist = list(wl_db.get("watchlist", []))
        if not watchlist:
            return
        today_s = datetime.now(IST).strftime("%Y-%m-%d")
        lot_size = float(cfg.get("base_position_size", 25000.0))
        reserve_cash = float(cfg.get("option_reserve_cash", 50000.0))
        max_slots = int(cfg.get("max_open_positions", 12))
        max_wait = int(cfg.get("cooldown_max_wait_days", 3))
        held = {p["symbol"] for p in positions}
        changed = False
        for item in watchlist:
            sym = item["symbol"]
            if sym in held or len(positions) >= max_slots:
                continue
            if item.get("live_order_date") == today_s and item.get("live_order_id"):
                continue
            if _trading_days_between(item["alert_date"], today_s) > max_wait:
                continue
            pb = float(item["target_pb_price"])
            oid, qty, err = _place_live_cnc_limit_buy(sym, pb, lot_size, reserve_cash)
            if oid:
                item["live_order_id"] = oid
                item["live_order_date"] = today_s
                item["live_order_qty"] = qty
                item["status"] = f"Live LIMIT BUY @ ₹{pb:,.2f}"
                changed = True
                _notify_tg(
                    f"📌 <b>SS3 LIVE LIMIT PLACED · {sym}</b>\n"
                    f"🎯 Buy {qty} qty @ <b>₹{pb:,.2f}</b> (CNC DAY)\n"
                    f"🧾 Order ID: <code>{oid}</code>\n"
                    f"⏳ Fills instantly on intraday wick"
                )
            else:
                logger.warning(f"[SWING] Live limit buy skipped for {sym}: {err}")
        if changed:
            wl_db["watchlist"] = watchlist
            _write_json(WATCHLIST_FILE, wl_db)


def poll_live_radar_fills() -> None:
    """Poll Kotak order_report() during market hours to detect filled wick Limit Buys immediately."""
    with _LOCK:
        ensure_initialized()
        cfg = _read_json(CONFIG_FILE, DEFAULT_CONFIG)
        if str(cfg.get("mode", "paper")).lower() != "live":
            return
        wl_db = _read_json(WATCHLIST_FILE, {"watchlist": []})
        watchlist = list(wl_db.get("watchlist", []))
        today_s = datetime.now(IST).strftime("%Y-%m-%d")
        active = [w for w in watchlist if w.get("live_order_id") and w.get("live_order_date") == today_s]
        if not active:
            return
        try:
            from broker_kotak import get_kotak_client
            client = get_kotak_client()
            if not client:
                return
            rep = client.order_report()
            orders = (rep.get("data") or []) if isinstance(rep, dict) else []
            by_id = {str(o.get("nOrdNo")): o for o in orders if o.get("nOrdNo")}
        except Exception:
            return
        port = _read_json(PORTFOLIO_FILE, {"positions": []})
        positions = list(port.get("positions", []))
        held = {p["symbol"] for p in positions}
        rem_wl = []
        filled_any = False
        for item in watchlist:
            oid = str(item.get("live_order_id") or "")
            ord_row = by_id.get(oid) if (oid and item.get("live_order_date") == today_s) else None
            st = str((ord_row or {}).get("ordSt") or "").lower()
            if ord_row and ("complete" in st or "traded" in st):
                sym = item["symbol"]
                if sym not in held:
                    ep = round(float(ord_row.get("avgPrc") or item["target_pb_price"]), 2)
                    qty = int(ord_row.get("fldQty") or item.get("live_order_qty") or 0)
                    bl = float(item["blast_low"])
                    sl_px = round(bl * 0.99, 2)
                    inv = round(qty * ep, 2)
                    if qty > 0:
                        positions.append({
                            "symbol": sym,
                            "signal_date": item["alert_date"],
                            "entry_date": today_s,
                            "entry_price": ep,
                            "cmp": ep,
                            "qty": qty,
                            "invested": inv,
                            "sl_price": sl_px,
                            "highest_price": ep,
                            "highest_close": ep,
                            "be_active": False,
                            "days_held": 0,
                            "unrealized_pnl": 0.0,
                            "unrealized_pnl_pct": 0.0,
                            "_last_bar_dt": today_s,
                            "live_order_id": oid,
                        })
                        held.add(sym)
                        filled_any = True
                        _notify_tg(
                            f"🟢 <b>SS3 LIVE ENTRY FILLED · {sym}</b>\n"
                            f"💵 ₹{ep:,.2f} ({qty} qty · ₹{inv:,.0f})\n"
                            f"🛑 SL: ₹{sl_px:,.2f} (Signal Low −1%)\n"
                            f"🧾 Order ID: <code>{oid}</code>"
                        )
                continue
            rem_wl.append(item)
        if filled_any:
            port["positions"] = positions
            port["total_open"] = len(positions)
            port["total_invested"] = round(sum(float(p["invested"]) for p in positions), 2)
            port["total_unrealized_pnl"] = round(sum(float(p.get("unrealized_pnl", 0.0)) for p in positions), 2)
            port["last_updated"] = datetime.now(IST).isoformat()
            _write_json(PORTFOLIO_FILE, port)
            wl_db["watchlist"] = rem_wl
            _write_json(WATCHLIST_FILE, wl_db)


def refresh_open_positions() -> None:
    """Refresh CMP and unrealized P&L for open positions only (no entries/exits/alerts)."""
    with _LOCK:
        ensure_initialized()
        port = _read_json(PORTFOLIO_FILE, {"positions": []})
        positions: list[dict[str, Any]] = list(port.get("positions", []))
        if not positions:
            return
        updated = False
        for pos in positions:
            q = _get_today_quote(pos["symbol"])
            if not q:
                continue
            ep = float(pos["entry_price"])
            qty = int(pos["qty"])
            c = q["close"]
            pos["cmp"] = round(c, 2)
            pos["highest_price"] = max(float(pos.get("highest_price", ep)), q["high"])
            pos["highest_close"] = max(float(pos.get("highest_close", ep)), c)
            pos["unrealized_pnl"] = round(qty * (c - ep), 2)
            pos["unrealized_pnl_pct"] = round((c / ep - 1.0) * 100.0, 2)
            pos["last_bar_date"] = q["date"]
            updated = True
        if updated:
            port["total_invested"] = round(sum(float(p["invested"]) for p in positions), 2)
            port["total_unrealized_pnl"] = round(sum(float(p.get("unrealized_pnl", 0.0)) for p in positions), 2)
            port["last_updated"] = datetime.now(IST).isoformat()
            port["positions"] = positions
            _write_json(PORTFOLIO_FILE, port)
            logger.info(f"[SWING] Startup refresh updated {len(positions)} open positions.")


def run_swing_paper_loop(stop_event: threading.Event) -> None:
    """Refresh on startup; in live mode arm 09:16 IST CNC Limit Buys + poll fills every 60s; run 15:25/15:40 IST scans."""
    ensure_initialized()
    try:
        refresh_open_positions()
    except Exception as exc:
        logger.warning(f"[SWING] Startup refresh skipped: {exc}")
    last_arm_day: str | None = None
    last_full_day: str | None = None
    last_radar_day: str | None = None
    poll_tick = 0
    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today_s = now.strftime("%Y-%m-%d")
            hm = (now.hour, now.minute)
            if now.weekday() < 5:
                if (9, 16) <= hm < (15, 20) and last_arm_day != today_s:
                    arm_live_radar_orders()
                    last_arm_day = today_s
                if (9, 15) <= hm <= (15, 30) and poll_tick % 2 == 0:
                    poll_live_radar_fills()
                if hm >= (15, 25) and last_full_day != today_s:
                    run_swing_cycle(radar_only=False)
                    last_full_day = today_s
                if hm >= (15, 40) and last_radar_day != today_s:
                    run_swing_cycle(radar_only=True)
                    last_radar_day = today_s
            poll_tick += 1
        except Exception as exc:
            logger.error(f"[SWING] Daily loop error: {exc}")
        stop_event.wait(30.0)
