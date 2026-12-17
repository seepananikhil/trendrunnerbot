"""Independent per-index 5m 3-Bar Swing Breakout runner (NIFTY & SENSEX)."""

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from midpoint_runner import (
    _execute_midpoint_entry,
    _execute_midpoint_exit,
    _get_live_spot_ltp,
)

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("engine.swing5m")


def _df_to_closed_5m_bars(df: pd.DataFrame, *, include_forming: bool = False) -> tuple[list[dict], Optional[dict]]:
    """Aggregate 1m DataFrame into closed 5m bars (plus optional current forming 5m bar)."""
    if df is None or df.empty:
        return [], None
    ts_col = "timestamp" if "timestamp" in df.columns else "Timestamp"
    if ts_col not in df.columns:
        return [], None
    work = df.copy()
    work["_ts"] = pd.to_datetime(work[ts_col], errors="coerce")
    work = work.dropna(subset=["_ts"]).sort_values("_ts")
    if work.empty:
        return [], None

    # Drop currently forming 1m bar if timestamp is current minute
    now_hm = datetime.now(IST).strftime("%Y-%m-%d %H:%M")
    if len(work) >= 1 and work["_ts"].iloc[-1].strftime("%Y-%m-%d %H:%M") >= now_hm:
        work = work.iloc[:-1]
    if work.empty:
        return [], None

    bars5: list[dict] = []
    cur_bk: Optional[int] = None
    b5: Optional[dict] = None
    for row in work.itertuples():
        hm = row._ts.strftime("%H:%M")
        if hm < "09:15" or hm > "15:29":
            continue
        hh, mm = int(hm[:2]), int(hm[3:5])
        bk = (hh * 60 + mm - 555) // 5
        o = float(getattr(row, "open", getattr(row, "Open", 0.0)))
        h = float(getattr(row, "high", getattr(row, "High", 0.0)))
        l = float(getattr(row, "low", getattr(row, "Low", 0.0)))
        c = float(getattr(row, "close", getattr(row, "Close", 0.0)))
        if cur_bk is None:
            cur_bk = bk
            b5 = {"hm": hm, "open": o, "high": h, "low": l, "close": c, "bk": bk}
        elif bk != cur_bk:
            bars5.append(b5)
            cur_bk = bk
            b5 = {"hm": hm, "open": o, "high": h, "low": l, "close": c, "bk": bk}
        else:
            b5["high"] = max(b5["high"], h)
            b5["low"] = min(b5["low"], l)
            b5["close"] = c

    # Only treat the last 5m bucket as closed once its 5th 1m bar (e.g. :19, :24, :29) is closed
    now_ist = datetime.now(IST)
    cur_now_bk = (now_ist.hour * 60 + now_ist.minute - 555) // 5
    forming = None
    if b5 is not None:
        if b5["bk"] < cur_now_bk:
            bars5.append(b5)
        elif include_forming:
            forming = b5
    return bars5, forming


def run_5m_swing_loop(
    *,
    symbol: str,
    lot_size: int,
    strike_step: int,
    sl_pts: float,
    tgt_pts: float,
    trail_arm: float,
    trail_gap: float,
    body_min: float,
    max_trades: int = 1,
    live_dir: Path,
    stop_event: threading.Event,
    stop_file: Path,
    is_live_fn: Callable[[], bool],
    is_risk_locked_fn: Callable[[], bool],
    is_realtime_bar_fn: Callable[[str], bool],
    get_option_ltp_fn: Callable[..., dict],
    place_order_fn: Callable[..., tuple[str, float]],
    log_order_fn: Callable[..., None],
    notify_fn: Callable[..., None],
    engines_dict: dict,
    is_enabled_fn: Optional[Callable[[], bool]] = None,
) -> None:
    """Independent per-index 5m 3-Bar Swing Breakout loop (CE + PE + 5m EMA20 Slope)."""
    sym_u = symbol.strip().upper()
    sym_l = sym_u.lower()
    ex_seg = "bse_fo" if sym_u == "SENSEX" else "nse_fo"
    tel_key = f"{sym_l}_5m_swing"
    label = f"{sym_u} 5m Swing"
    tag = f"{sym_u}_5M_SWING"

    logger.info(
        f"[{tag}] Loop ready (SL={sl_pts}, TGT={tgt_pts}, Trail={trail_arm}/{trail_gap}, Body>={body_min}, Max={max_trades}/day)."
    )
    cur_day = datetime.now(IST).strftime("%Y-%m-%d")
    live_file = live_dir / f"{sym_l}_1min_{cur_day}.csv"
    last_mtime = 0.0
    last_bar_hm = ""
    active_pos: Optional[dict] = None
    day_trades = 0
    entered_hms: set[str] = set()

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today_d = now.strftime("%Y-%m-%d")
            if today_d != cur_day:
                cur_day = today_d
                live_file = live_dir / f"{sym_l}_1min_{cur_day}.csv"
                last_mtime = 0.0
                last_bar_hm = ""
                day_trades = 0
                entered_hms.clear()
                active_pos = None

            enabled = True if is_enabled_fn is None else bool(is_enabled_fn())
            if not enabled and active_pos is None:
                time.sleep(2.0)
                continue

            if active_pos is not None:
                live_spot = _get_live_spot_ltp(sym_l, live_dir, cur_day)
                if live_spot > 0:
                    sgn = int(active_pos["sign"])
                    en = float(active_pos["entry_spot"])
                    stop_lvl = float(active_pos["sw_stop"])
                    best = max(float(active_pos["sw_best"]), live_spot) if sgn == 1 else min(float(active_pos["sw_best"]), live_spot)
                    active_pos["sw_best"] = best
                    armed = bool(active_pos.get("sw_armed", False))
                    hit_stop = (live_spot <= stop_lvl) if sgn == 1 else (live_spot >= stop_lvl)
                    hit_tgt = (live_spot >= en + tgt_pts) if sgn == 1 else (live_spot <= en - tgt_pts)
                    ex_reason = (
                        ("TRAIL_STOP" if armed else "STOP")
                        if hit_stop
                        else ("TARGET" if hit_tgt else ("TIME_EXIT" if now.strftime("%H:%M") >= "15:10" else ""))
                    )
                    if ex_reason:
                        pnl_pts = round(sgn * (live_spot - en), 2)
                        _execute_midpoint_exit(
                            active_pos=active_pos,
                            sym_u=sym_u,
                            ex_seg=ex_seg,
                            qty=lot_size,
                            product=os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML",
                            live_on=is_live_fn(),
                            ex_reason=ex_reason,
                            pnl_pts=pnl_pts,
                            get_option_ltp_fn=get_option_ltp_fn,
                            place_order_fn=place_order_fn,
                            log_order_fn=log_order_fn,
                            notify_fn=notify_fn,
                            ex_time=now.strftime("%H:%M"),
                            ex_spot=float(live_spot),
                            perf_dir=None,
                            cur_day=cur_day,
                            label=label,
                            tag=tag,
                        )
                        logger.info(f"[{tag}] [WS-TICK] Exit {ex_reason} @ {live_spot:.2f} ({pnl_pts:+.2f} pts)")
                        active_pos = None
                    else:
                        adv = (best - en) if sgn == 1 else (en - best)
                        if adv >= trail_arm:
                            active_pos["sw_armed"] = True
                            new_stop = (best - trail_gap) if sgn == 1 else (best + trail_gap)
                            active_pos["sw_stop"] = max(stop_lvl, new_stop) if sgn == 1 else min(stop_lvl, new_stop)

            if not live_file.exists():
                time.sleep(1.0)
                continue
            mtime = live_file.stat().st_mtime
            if mtime == last_mtime:
                time.sleep(0.25)
                continue
            df = pd.read_csv(live_file)
            last_mtime = mtime
            bars5, _ = _df_to_closed_5m_bars(df)
            if len(bars5) < 6:
                time.sleep(0.25)
                continue
            b = bars5[-1]
            latest_hm = b["hm"]
            if latest_hm == last_bar_hm:
                time.sleep(0.25)
                continue
            last_bar_hm = latest_hm

            if (
                enabled
                and active_pos is None
                and day_trades < max_trades
                and "09:30" <= latest_hm <= "14:45"
                and latest_hm not in entered_hms
                and is_realtime_bar_fn(latest_hm)
            ):
                ema = bars5[0]["close"]
                pema = ema
                k = 2.0 / 21.0
                for x in bars5:
                    pema = ema
                    ema = x["close"] * k + ema * (1.0 - k)

                prev = bars5[-2]
                ph = max(x["high"] for x in bars5[-4:-1])
                pl = min(x["low"] for x in bars5[-4:-1])
                ce_ok = b["close"] > ph and prev["close"] <= ph and (b["close"] - b["open"]) >= body_min and b["close"] > ema and ema > pema
                pe_ok = b["close"] < pl and prev["close"] >= pl and (b["open"] - b["close"]) >= body_min and b["close"] < ema and ema < pema

                if ce_ok or pe_ok:
                    entered_hms.add(latest_hm)
                    sgn = 1 if ce_ok else -1
                    sig = {
                        "index": len(bars5) - 1,
                        "sign": sgn,
                        "entry": b["close"],
                        "midpoint": ph if ce_ok else pl,
                        "hm": latest_hm,
                        "kind": "5M_3BAR",
                    }
                    pos = _execute_midpoint_entry(
                        open_sig=sig,
                        cur_day=cur_day,
                        tkey=(cur_day, f"{tag}_{latest_hm}"),
                        sym_u=sym_u,
                        tel_key=tel_key,
                        ex_seg=ex_seg,
                        strike_step=strike_step,
                        scale=1.0,
                        qty=lot_size,
                        product=os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML",
                        live_on=is_live_fn(),
                        stop_file=stop_file,
                        engines_dict=engines_dict,
                        is_risk_locked_fn=is_risk_locked_fn,
                        get_option_ltp_fn=get_option_ltp_fn,
                        place_order_fn=place_order_fn,
                        log_order_fn=log_order_fn,
                        notify_fn=notify_fn,
                        label=label,
                        tag=tag,
                    )
                    if pos is not None:
                        pos["sw_stop"] = b["close"] - sgn * sl_pts
                        pos["sw_best"] = b["close"]
                        pos["sw_armed"] = False
                        active_pos = pos
                        day_trades += 1
                        logger.info(f"[{tag}] Entered {'CE' if sgn == 1 else 'PE'} @ {b['close']:.2f} (5m 3-bar {'high' if sgn == 1 else 'low'} {sig['midpoint']:.2f})")
        except Exception as exc:
            logger.error(f"[{tag}] Loop error: {exc}", exc_info=True)
            time.sleep(2.0)
        time.sleep(0.25)
