#!/usr/bin/env python3
"""Self-contained Execution Engine Runner for the 3 Order Flow Strategies.

ZERO external ../scripts/ imports — safe for standalone VM/Docker deploy inside execution_engine/.

Strategies (all PAPER by default in strategy_registry.py):
  1. futures_vwap_1sd_cvd      : 5m 2 consec closes > VWAP+/-1SD + CVD + Delta (09:25-11:00, DUAL_LOST exit)
  2. futures_box_cvd_bo        : 5m 6-bar box (<=40p) + CVD shift + Vol>=1.2x (09:30-14:55, 1.5R TP, Halt on 1st SL)
  3. futures_pdh_pdl_absorption: 5m PDH/PDL trap wick + Vol>=1.5x (09:30-14:55, 2.0R TP)
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
ENGINE_DIR = Path(__file__).resolve().parent
OUT_DIR = ENGINE_DIR / "paper" / "orderflow"
TRADES_CSV = OUT_DIR / "forward_trades.csv"
NIFTY_LOT_SIZE = 65
logger = logging.getLogger("engine.orderflow")


def _spot_atm_strike(spot_close: float) -> int:
    return int(round(float(spot_close) / 50.0) * 50)


def _to_5m(df1: pd.DataFrame) -> pd.DataFrame:
    if df1.empty:
        return pd.DataFrame()
    d = df1.copy()
    d.columns = [c.strip().lower() for c in d.columns]
    tc = "timestamp" if "timestamp" in d.columns else "datetime"
    d["dt"] = pd.to_datetime(d[tc], format="mixed")
    d = d.drop_duplicates("dt").sort_values("dt")
    for col in ("open", "high", "low", "close", "volume"):
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["open", "high", "low", "close", "volume"])
    hm_m = d["dt"].dt.hour * 60 + d["dt"].dt.minute
    d = d[(hm_m >= 9 * 60 + 15) & (hm_m <= 15 * 60 + 29)].reset_index(drop=True)
    if d.empty:
        return pd.DataFrame()

    rng = d["high"] - d["low"]
    imb = np.where(rng > 0, 2.0 * (d["close"] - d["low"]) / np.where(rng > 0, rng, 1.0) - 1.0, 0.0)
    d["delta"] = d["volume"] * imb
    d["bar5"] = d["dt"].dt.floor("5min").dt.strftime("%H:%M")

    agg_dict: dict[str, Any] = {
        "hm": ("bar5", "first"),
        "open": ("open", "first"),
        "high": ("high", "max"),
        "low": ("low", "min"),
        "close": ("close", "last"),
        "vol": ("volume", "sum"),
        "delta": ("delta", "sum"),
    }
    if "oi" in d.columns:
        d["oi"] = pd.to_numeric(d["oi"], errors="coerce").ffill().fillna(0.0)
        agg_dict["oi"] = ("oi", "last")

    g = d.groupby("bar5", as_index=False, sort=True).agg(**agg_dict)
    tp = (g["high"] + g["low"] + g["close"]) / 3.0
    v = g["vol"].to_numpy(float)
    cv = np.cumsum(v)
    vwap = np.where(cv > 0, np.cumsum(tp.to_numpy(float) * v) / cv, g["close"].to_numpy(float))
    var = np.where(cv > 0, np.cumsum((tp.to_numpy(float) ** 2) * v) / cv - vwap ** 2, 0.0)
    sd = np.sqrt(np.maximum(var, 0.0))
    g["vwap"] = vwap
    g["sd1_hi"] = vwap + sd
    g["sd1_lo"] = vwap - sd
    g["cvd"] = g["delta"].cumsum()
    g["vol_sma20"] = g["vol"].rolling(20, min_periods=5).mean()
    return g


def evaluate_orderflow_strategies(
    df1: pd.DataFrame,
    day: str,
    *,
    cur_hm: str = "15:30",
    pdh: Optional[float] = None,
    pdl: Optional[float] = None,
    enabled_ids: Optional[set[str]] = None,
    spot_map: Optional[dict[str, float]] = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Evaluate closed 5m bars for all enabled Order Flow strategies.

    Returns (closed_trades, active_open_positions_by_strategy_id).
    """
    g = _to_5m(df1)
    if g.empty or len(g) < 4:
        return [], {}

    # Drop currently forming 5m bar so signals only evaluate on completed 5m closes
    cur_bar5 = f"{int(cur_hm[:2]):02d}:{(int(cur_hm[3:5]) // 5) * 5:02d}" if len(cur_hm) >= 5 else "99:99"
    g = g[g["hm"] < cur_bar5].reset_index(drop=True)
    if len(g) < 4:
        return [], {}

    o = g["open"].to_numpy(float)
    h = g["high"].to_numpy(float)
    l = g["low"].to_numpy(float)
    c = g["close"].to_numpy(float)
    v = g["vol"].to_numpy(float)
    vsma = g["vol_sma20"].to_numpy(float)
    dlt = g["delta"].to_numpy(float)
    cvd = g["cvd"].to_numpy(float)
    vwap = g["vwap"].to_numpy(float)
    s1h = g["sd1_hi"].to_numpy(float)
    s1l = g["sd1_lo"].to_numpy(float)
    oi = g["oi"].to_numpy(float) if "oi" in g.columns else None
    hms = g["hm"].tolist()
    n = len(g)

    enabled = enabled_ids or {"futures_box_cvd_bo", "futures_1m_sust_vwap_cvd_runner", "futures_pdh_pdl_absorption"}
    all_closed: list[dict[str, Any]] = []
    open_positions: dict[str, dict[str, Any]] = {}

    def _rec(sid: str, side: str, e_i: int, epx: float, sl: float, tgt: float, ex_i: Optional[int], ex_px: Optional[float], reason: str):
        sp = (spot_map or {}).get(hms[e_i], epx)
        row = {
            "date": day,
            "strategy_id": sid,
            "side": side,
            "spot_strike": _spot_atm_strike(sp),
            "entry_time": hms[e_i],
            "entry_price": round(epx, 2),
            "sl": round(sl, 2),
            "target": round(tgt, 2),
            "exit_time": hms[ex_i] if ex_i is not None else "",
            "exit_price": round(ex_px, 2) if ex_px is not None else "",
            "reason": reason,
            "pnl_points": round(((ex_px - epx) if side == "CALL" else (epx - ex_px)) - 4.0, 2) if ex_px is not None else 0.0,
        }
        if ex_i is not None:
            all_closed.append(row)
        else:
            open_positions[sid] = row

    # 1. futures_vwap_1sd_cvd
    if "futures_vwap_1sd_cvd" in enabled:
        until = -1
        for t in range(2, n - 1):
            e = t + 1
            if e <= until or hms[e] < "09:25" or hms[e] > "11:00":
                continue
            if oi is not None and oi[0] > 0 and oi[t] <= oi[0]:
                continue
            if c[t] > s1h[t] and c[t - 1] > s1h[t - 1] and cvd[t] > 0 and dlt[t] > 0:
                side, sl = "CALL", float(min(l[t], l[t - 1])) - 2.0
            elif c[t] < s1l[t] and c[t - 1] < s1l[t - 1] and cvd[t] < 0 and dlt[t] < 0:
                side, sl = "PUT", float(max(h[t], h[t - 1])) + 2.0
            else:
                continue
            epx = o[e]
            risk = (epx - sl) if side == "CALL" else (sl - epx)
            if risk < 5.0 or risk > 75.0:
                continue
            tgt = epx + 2.0 * risk if side == "CALL" else epx - 2.0 * risk
            ex_i, ex_px, rsn = None, None, "OPEN"
            for j in range(e, n):
                if hms[j] >= "15:20":
                    ex_i, ex_px, rsn = j, o[j], "EOD"; break
                if side == "CALL":
                    if l[j] <= sl: ex_i, ex_px, rsn = j, sl, "SL"; break
                    if c[j] < vwap[j] and dlt[j] < 0 and j + 1 < n:
                        ex_i, ex_px, rsn = j + 1, o[j + 1], "DUAL_LOST"; break
                else:
                    if h[j] >= sl: ex_i, ex_px, rsn = j, sl, "SL"; break
                    if c[j] > vwap[j] and dlt[j] > 0 and j + 1 < n:
                        ex_i, ex_px, rsn = j + 1, o[j + 1], "DUAL_LOST"; break
            _rec("futures_vwap_1sd_cvd", side, e, epx, sl, tgt, ex_i, ex_px, rsn)
            if ex_i is None:
                break
            until = ex_i

    # 2. futures_box_cvd_bo (09:30-13:55 + OI 5m > 0 buildup)
    if "futures_box_cvd_bo" in enabled and n >= 8:
        until = -1
        for t in range(6, n - 1):
            e = t + 1
            if e <= until or hms[e] < "09:30" or hms[e] > "13:55":
                continue
            if np.isnan(vsma[t]) or vsma[t] <= 0 or v[t] < 1.2 * vsma[t]:
                continue
            if oi is not None and oi[t] > 0 and oi[t - 1] > 0 and (oi[t] - oi[t - 1]) <= 0:
                continue
            bh, bl = float(np.max(h[t - 6:t])), float(np.min(l[t - 6:t]))
            if (bh - bl) > 40.0:
                continue
            bd = float(np.sum(dlt[t - 6:t + 1]))
            if c[t] > bh and bd > 0:
                side, sl = "CALL", bl
            elif c[t] < bl and bd < 0:
                side, sl = "PUT", bh
            else:
                continue
            epx = o[e]
            raw_risk = (epx - sl) if side == "CALL" else (sl - epx)
            if raw_risk < 5.0 or raw_risk > 75.0:
                continue
            risk = min(raw_risk, 40.0)
            sl = (epx - risk) if side == "CALL" else (epx + risk)
            tgt = epx + 1.5 * risk if side == "CALL" else epx - 1.5 * risk
            ex_i, ex_px, rsn = None, None, "OPEN"
            armed, was_outside = False, False
            for j in range(e, n):
                if hms[j] >= "15:20":
                    ex_i, ex_px, rsn = j, o[j], "EOD"; break
                if side == "CALL":
                    if l[j] <= sl:
                        ex_i, ex_px, rsn = j, sl, ("LOCK40" if armed else "SL"); break
                    if h[j] >= epx + 50.0:
                        armed = True; sl = max(sl, epx + 40.0)
                    if c[j] > s1h[j]:
                        was_outside = True
                    if armed and was_outside and c[j] < s1h[j]:
                        ex_i, ex_px, rsn = j, c[j], "CLS<1SD"; break
                else:
                    if h[j] >= sl:
                        ex_i, ex_px, rsn = j, sl, ("LOCK40" if armed else "SL"); break
                    if l[j] <= epx - 50.0:
                        armed = True; sl = min(sl, epx - 40.0)
                    if c[j] < s1l[j]:
                        was_outside = True
                    if armed and was_outside and c[j] > s1l[j]:
                        ex_i, ex_px, rsn = j, c[j], "CLS>1SD"; break
            _rec("futures_box_cvd_bo", side, e, epx, sl, tgt, ex_i, ex_px, rsn)
            if ex_i is None:
                break
            until = ex_i

    # 3. futures_pdh_pdl_absorption (09:30-13:55 + OI 5m < 0 unwinding)
    if "futures_pdh_pdl_absorption" in enabled and pdh is not None and pdl is not None:
        until = -1
        for t in range(5, n - 1):
            e = t + 1
            if e <= until or hms[e] < "09:30" or hms[e] > "13:55":
                continue
            if np.isnan(vsma[t]) or vsma[t] <= 0 or v[t] < 1.5 * vsma[t]:
                continue
            if oi is not None and oi[t] > 0 and oi[t - 1] > 0 and (oi[t] - oi[t - 1]) >= 0:
                continue
            if h[t] > pdh and c[t] < pdh:
                side, sl = "PUT", h[t] + 2.0
            elif l[t] < pdl and c[t] > pdl:
                side, sl = "CALL", l[t] - 2.0
            else:
                continue
            epx = o[e]
            risk = (epx - sl) if side == "CALL" else (sl - epx)
            if risk < 5.0 or risk > 75.0:
                continue
            tgt = epx + 2.0 * risk if side == "CALL" else epx - 2.0 * risk
            ex_i, ex_px, rsn = None, None, "OPEN"
            for j in range(e, n):
                if hms[j] >= "15:20":
                    ex_i, ex_px, rsn = j, o[j], "EOD"; break
                if side == "CALL":
                    if l[j] <= sl: ex_i, ex_px, rsn = j, sl, "SL"; break
                    if h[j] >= tgt: ex_i, ex_px, rsn = j, tgt, "TP"; break
                else:
                    if h[j] >= sl: ex_i, ex_px, rsn = j, sl, "SL"; break
                    if l[j] <= tgt: ex_i, ex_px, rsn = j, tgt, "TP"; break
            _rec("futures_pdh_pdl_absorption", side, e, epx, sl, tgt, ex_i, ex_px, rsn)
            if ex_i is None:
                break
            until = ex_i

    # 4. futures_1m_sust_vwap_cvd_runner (1m bars, 10:15-10:59, 1st sig ONLY, OI 15m > 0)
    sust_variants = [sid for sid in ("futures_1m_sustained_vwap_cvd", "futures_1m_sust_vwap_cvd_runner") if sid in enabled]
    if sust_variants:
        d1 = df1.copy()
        d1.columns = [col.strip().lower() for col in d1.columns]
        tc1 = "timestamp" if "timestamp" in d1.columns else "datetime"
        d1["dt"] = pd.to_datetime(d1[tc1], format="mixed")
        d1 = d1.drop_duplicates("dt").sort_values("dt")
        for col in ("open", "high", "low", "close", "volume"):
            d1[col] = pd.to_numeric(d1[col], errors="coerce")
        if "oi" in d1.columns:
            d1["oi"] = pd.to_numeric(d1["oi"], errors="coerce").ffill().fillna(0.0)
        d1 = d1.dropna(subset=["open", "high", "low", "close", "volume"])
        d1["hm"] = d1["dt"].dt.strftime("%H:%M")
        d1 = d1[(d1["hm"] >= "09:15") & (d1["hm"] < cur_hm)].reset_index(drop=True)
        if len(d1) >= 20:
            o1, h1, l1, c1, v1 = d1["open"].to_numpy(float), d1["high"].to_numpy(float), d1["low"].to_numpy(float), d1["close"].to_numpy(float), d1["volume"].to_numpy(float)
            oi1 = d1["oi"].to_numpy(float) if "oi" in d1.columns else None
            hms1 = d1["hm"].tolist()
            rng1 = h1 - l1
            imb1 = np.where(rng1 > 0, 2.0 * (c1 - l1) / np.where(rng1 > 0, rng1, 1.0) - 1.0, 0.0)
            dlt1 = v1 * imb1
            tp1 = (h1 + l1 + c1) / 3.0
            cv1 = np.cumsum(v1)
            vw1 = np.where(cv1 > 0, np.cumsum(tp1 * v1) / np.where(cv1 > 0, cv1, 1.0), c1)
            cvd1 = np.cumsum(dlt1)
            spiked_up1, cb1 = False, 0
            until_map1 = {sid1: -1 for sid1 in sust_variants}
            done_map1 = {sid1: False for sid1 in sust_variants}
            for t in range(15, len(d1) - 1):
                if c1[t] > vw1[t]:
                    spiked_up1, cb1 = True, 0
                elif c1[t] < vw1[t]:
                    cb1 += 1
                else:
                    cb1 = 0
                e = t + 1
                if hms1[e] < "10:15" or hms1[e] > "10:59":
                    continue
                if spiked_up1 and cb1 >= 5 and cvd1[t] < cvd1[t - 5] and cvd1[t] < cvd1[t - 10] and dlt1[t] < 0:
                    # 1st signal ONLY: if OI 15m isn't building on it, skip the day (no delayed retries)
                    if oi1 is not None and oi1[t] > 0 and oi1[t - 15] > 0 and (oi1[t] - oi1[t - 15]) <= 0:
                        break
                    epx1 = o1[e]
                    sp1 = (spot_map or {}).get(hms1[e], epx1)
                    for sid1 in sust_variants:
                        if done_map1[sid1] or e <= until_map1[sid1]:
                            continue
                        done_map1[sid1] = True
                        sl1, tgt1 = epx1 + 25.0, epx1 - 50.0
                        best_lo1, armed1 = epx1, False
                        ex_i1, ex_px1, rsn1 = None, None, "OPEN"
                        is_runner = sid1 == "futures_1m_sust_vwap_cvd_runner"
                        for j in range(e, len(d1)):
                            if hms1[j] >= "15:20":
                                ex_i1, ex_px1, rsn1 = j, o1[j], "EOD"; break
                            if h1[j] >= sl1:
                                ex_i1, ex_px1, rsn1 = j, sl1, (("LOCK25" if is_runner else "TRAIL_STOP") if armed1 else "SL"); break
                            best_lo1 = min(best_lo1, l1[j])
                            if epx1 - best_lo1 >= 50.0:
                                armed1 = True
                                if is_runner:
                                    sl1 = min(sl1, epx1 - 25.0)
                            if armed1:
                                if is_runner:
                                    if c1[j] > vw1[j]:
                                        ex_i1, ex_px1, rsn1 = j, c1[j], "CLS>VWAP"; break
                                else:
                                    sl1 = min(sl1, best_lo1 + 4.0)
                        row1 = {
                            "date": day,
                            "strategy_id": sid1,
                            "side": "PUT",
                            "spot_strike": _spot_atm_strike(sp1),
                            "entry_time": hms1[e],
                            "entry_price": round(epx1, 2),
                            "sl": round(sl1, 2),
                            "target": round(tgt1, 2),
                            "exit_time": hms1[ex_i1] if ex_i1 is not None else "",
                            "exit_price": round(ex_px1, 2) if ex_px1 is not None else "",
                            "reason": rsn1,
                            "pnl_points": round((epx1 - ex_px1) - 4.0, 2) if ex_px1 is not None else 0.0,
                        }
                        if ex_i1 is not None:
                            all_closed.append(row1)
                            until_map1[sid1] = ex_i1
                        else:
                            open_positions[sid1] = row1
                            until_map1[sid1] = len(d1)

    return all_closed, open_positions


def _resolve_kotak_client():
    try:
        from broker_kotak import get_kotak_client
        return get_kotak_client()
    except Exception:
        return None


def _ledger_perf_dir() -> Path:
    try:
        from strategy_engine import PERF_DIR as _ENG_PERF_DIR
        return Path(_ENG_PERF_DIR)
    except Exception:
        return ENGINE_DIR / "data" / "performance"


def _record_ledger_trade(tr: dict[str, Any]) -> None:
    try:
        from trade_ledger import record_closed_trade
        side_raw = str(tr.get("side") or "").upper()
        opt_type = "CE" if side_raw in ("CE", "CALL", "LONG") else "PE"
        pts = float(tr.get("pnl_points") or 0.0)
        lot_sz = 65
        est_opt_pts = round(pts * 0.50, 2)
        est_rs = round(est_opt_pts * lot_sz, 2)
        record_closed_trade(
            _ledger_perf_dir(),
            date=str(tr.get("date") or ""),
            strategy_id=str(tr.get("strategy_id") or ""),
            mode="PAPER",
            symbol="NIFTY",
            side=opt_type,
            option=f"NIFTY {tr.get('spot_strike') or ''} {opt_type} (ATM)".strip(),
            entry_time=str(tr.get("entry_time") or ""),
            exit_time=str(tr.get("exit_time") or ""),
            entry_price=float(tr.get("entry_price") or 0.0),
            exit_price=float(tr.get("exit_price") or 0.0),
            exit_reason=str(tr.get("reason") or ""),
            sl=float(tr.get("sl") or 0.0),
            target=float(tr.get("target") or 0.0),
            pnl_points=pts,
            option_pnl_points=est_opt_pts,
            qty=lot_sz,
            pnl_rupees=est_rs,
        )
    except Exception as exc:
        logger.debug(f"[ORDERFLOW] ledger skip: {exc}")


def _append_trades_dedup(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    new_df = pd.DataFrame(rows)
    if TRADES_CSV.exists():
        old_df = pd.read_csv(TRADES_CSV)
        comb = pd.concat([old_df, new_df], ignore_index=True)
        comb = comb.drop_duplicates(subset=["date", "strategy_id", "entry_time", "side"], keep="last")
    else:
        comb = new_df
    comb.to_csv(TRADES_CSV, index=False)


def run_orderflow_paper_loop(
    stop_event: threading.Event,
    *,
    is_enabled_fn: Optional[Callable[[str], bool]] = None,
    notify_fn: Optional[Callable[[str], None]] = None,
    poll_sec: int = 20,
    token: str = "54749",
    symbol: str = "NIFTY27JANFUT",
) -> None:
    """Poll front-month NIFTY Futures 1m bars and paper-track the 3 Order Flow strategies."""
    logger.info(f"[ORDERFLOW] Runner ready ({symbol}/{token} | paper tracking: vwap_1sd_cvd, box_cvd_bo, pdh_pdl_abs).")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cur_day = ""
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    spot_map: dict[str, float] = {}
    logged_closed: set[tuple[str, str, str]] = set()
    logged_open: set[tuple[str, str, str]] = set()
    client = None

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            day, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
            if day != cur_day:
                cur_day = day
                spot_map.clear()
                logged_closed.clear()
                logged_open.clear()
                client = _resolve_kotak_client()
                if client is not None:
                    try:
                        prev_from = (now - timedelta(days=5)).strftime("%Y-%m-%d")
                        prev_to = (now - timedelta(days=1)).strftime("%Y-%m-%d")
                        hist = client.historical_data(neosymbol=f"nse_fo|{token}", interval="1min", from_date=prev_from, to_date=prev_to)
                        hc = (hist or {}).get("data", {}).get("candles", []) if isinstance(hist, dict) else []
                        if hc:
                            hdf = pd.DataFrame([{"d": r[0][:10], "h": float(r[2]), "l": float(r[3])} for r in hc if len(r) >= 5])
                            last_d = hdf["d"].max()
                            sub = hdf[hdf["d"] == last_d]
                            pdh, pdl = float(sub["h"].max()), float(sub["l"].min())
                            logger.info(f"[ORDERFLOW] Loaded prev Futures ({last_d}) PDH={pdh:.2f} PDL={pdl:.2f}")
                    except Exception as pexc:
                        logger.debug(f"[ORDERFLOW] prev PDH/PDL skipped: {pexc}")

            if hm < "09:15" or hm > "15:25":
                stop_event.wait(30.0)
                continue

            enabled_ids = {
                sid for sid in ("futures_box_cvd_bo", "futures_1m_sust_vwap_cvd_runner", "futures_pdh_pdl_absorption")
                if is_enabled_fn is None or is_enabled_fn(sid)
            }
            if not enabled_ids:
                stop_event.wait(10.0)
                continue

            if client is None:
                client = _resolve_kotak_client()
                if client is None:
                    stop_event.wait(30.0)
                    continue

            try:
                from orderflow_feed import fetch_spot_and_fut_quote, record_live_oi
                spot_ltp, fut_depth = fetch_spot_and_fut_quote(client, str(token), ttl_sec=10.0)
                if spot_ltp is not None:
                    spot_map[hm] = spot_ltp
                if isinstance(fut_depth, dict) and fut_depth.get("oi"):
                    record_live_oi(str(token), day, hm, float(fut_depth["oi"]))
            except Exception:
                pass

            from orderflow_feed import fetch_futures_1m_bars
            df = fetch_futures_1m_bars(client, str(token), day, ttl_sec=15.0)
            if df.empty:
                stop_event.wait(float(poll_sec))
                continue
            df.to_csv(OUT_DIR / f"bars_{day}.csv", index=False)

            closed_tr, open_pos = evaluate_orderflow_strategies(
                df, day, cur_hm=hm, pdh=pdh, pdl=pdl, enabled_ids=enabled_ids, spot_map=spot_map
            )

            for sid, pos in open_pos.items():
                k = (day, sid, pos["entry_time"])
                if k not in logged_open:
                    logged_open.add(k)
                    msg = f"[PAPER][{sid}] ENTRY {pos['side']} {pos['spot_strike']} @{pos['entry_time']} Fut={pos['entry_price']} SL={pos['sl']} TP={pos['target']}"
                    logger.info(msg)
                    if notify_fn:
                        try:
                            notify_fn(msg)
                        except Exception as nexc:
                            logger.debug(f"[ORDERFLOW] notify skip: {nexc}")

            new_closed = []
            for tr in closed_tr:
                k = (day, tr["strategy_id"], tr["entry_time"])
                if k not in logged_closed:
                    logged_closed.add(k)
                    new_closed.append(tr)
                    _record_ledger_trade(tr)
                    msg = f"[PAPER][{tr['strategy_id']}] EXIT {tr['side']} {tr['reason']} @{tr['exit_time']} {tr['exit_price']} ({tr['pnl_points']:+.2f}p)"
                    logger.info(msg)
                    if notify_fn:
                        try:
                            notify_fn(msg)
                        except Exception as nexc:
                            logger.debug(f"[ORDERFLOW] notify skip: {nexc}")
            _append_trades_dedup(new_closed)

        except Exception as exc:
            logger.error(f"[ORDERFLOW] loop error: {exc}")
        stop_event.wait(float(poll_sec))
