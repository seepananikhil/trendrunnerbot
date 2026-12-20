"""Live runner for NIFTY First Red Pullback BO (CE) — 09:15 green -> break above 1st red bar's high."""

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from midpoint_runner import (
    NIFTY_LOT_SIZE,
    _execute_midpoint_entry,
    _execute_midpoint_exit,
    _get_live_spot_ltp,
    df_to_closed_bars,
)

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("engine.nifty_first_red_bo")


def run_nifty_first_red_bo_loop(
    *,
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
    sl_pts: float = 20.0,
    tgt_pts: float = 65.0,
    trail_arm: float = 22.0,
    trail_gap: float = 7.0,
) -> None:
    """Live NIFTY First Red Pullback BO (CE) loop with WS-tick SL/Trailing/Target monitoring."""
    logger.info(
        f"[FIRST_RED_BO] Loop ready (NIFTY CE · SL={sl_pts}, TGT={tgt_pts}, Trail={trail_arm}/{trail_gap})."
    )
    cur_day = datetime.now(IST).strftime("%Y-%m-%d")
    live_file = live_dir / f"nifty_1min_{cur_day}.csv"
    last_mtime = 0.0
    last_bar_hm = ""
    active_pos: Optional[dict] = None
    taken_today = False

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today_d = now.strftime("%Y-%m-%d")
            if today_d != cur_day:
                cur_day = today_d
                live_file = live_dir / f"nifty_1min_{cur_day}.csv"
                last_mtime = 0.0
                last_bar_hm = ""
                active_pos = None
                taken_today = False

            enabled = True if is_enabled_fn is None else bool(is_enabled_fn())
            if not enabled and active_pos is None:
                time.sleep(2.0)
                continue

            if active_pos is not None:
                live_spot = _get_live_spot_ltp("nifty", live_dir, cur_day)
                if live_spot > 0:
                    en = float(active_pos["entry_spot"])
                    stop_lvl = float(active_pos["sw_stop"])
                    best = max(float(active_pos["sw_best"]), live_spot)
                    active_pos["sw_best"] = best
                    armed = bool(active_pos.get("sw_armed", False))
                    ex_reason = (
                        ("TRAIL_STOP" if armed else "STOP")
                        if live_spot <= stop_lvl
                        else ("TARGET" if live_spot >= en + tgt_pts else ("TIME_EXIT" if now.strftime("%H:%M") >= "15:10" else ""))
                    )
                    if ex_reason:
                        pnl_pts = round(live_spot - en, 2)
                        _execute_midpoint_exit(
                            active_pos=active_pos,
                            sym_u="NIFTY",
                            ex_seg="nse_fo",
                            qty=NIFTY_LOT_SIZE,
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
                            label="NIFTY First Red BO",
                            tag="FIRST_RED_BO",
                        )
                        logger.info(f"[FIRST_RED_BO] [WS-TICK] Exit {ex_reason} @ {live_spot:.2f} ({pnl_pts:+.2f} pts)")
                        active_pos = None
                        if "nifty_first_red_bo" in engines_dict:
                            engines_dict["nifty_first_red_bo"]["active_position"] = None
                    elif best - en >= trail_arm:
                        active_pos["sw_armed"] = True
                        active_pos["sw_stop"] = max(stop_lvl, best - trail_gap)

            if not live_file.exists():
                time.sleep(1.0)
                continue
            mtime = live_file.stat().st_mtime
            if mtime == last_mtime:
                time.sleep(0.25)
                continue
            df = pd.read_csv(live_file)
            last_mtime = mtime
            bars = df_to_closed_bars(df)
            if len(bars) < 3:
                time.sleep(0.25)
                continue
            latest_hm = bars[-1]["hm"]
            if latest_hm == last_bar_hm:
                time.sleep(0.25)
                continue
            last_bar_hm = latest_hm

            if (
                enabled
                and not taken_today
                and active_pos is None
                and "09:16" <= latest_hm <= "10:30"
                and bars[0]["hm"] == "09:15"
                and bars[0]["close"] > bars[0]["open"]
                and is_realtime_bar_fn(latest_hm)
            ):
                first_red_hi = None
                for prev_b in bars[1:-1]:
                    if prev_b["close"] < prev_b["open"]:
                        first_red_hi = prev_b["high"]
                        break
                b = bars[-1]
                if first_red_hi is not None and b["close"] > first_red_hi and b["close"] > b["open"]:
                    taken_today = True
                    sig = {
                        "index": len(bars) - 1,
                        "sign": 1,
                        "entry": b["close"],
                        "midpoint": first_red_hi,
                        "hm": latest_hm,
                        "kind": "FIRST_RED_BO",
                    }
                    pos = _execute_midpoint_entry(
                        open_sig=sig,
                        cur_day=cur_day,
                        tkey=(cur_day, f"FRB_{latest_hm}"),
                        sym_u="NIFTY",
                        tel_key="nifty_first_red_bo",
                        ex_seg="nse_fo",
                        strike_step=50,
                        scale=1.0,
                        qty=NIFTY_LOT_SIZE,
                        product=os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML",
                        live_on=is_live_fn(),
                        stop_file=stop_file,
                        engines_dict=engines_dict,
                        is_risk_locked_fn=is_risk_locked_fn,
                        get_option_ltp_fn=get_option_ltp_fn,
                        place_order_fn=place_order_fn,
                        log_order_fn=log_order_fn,
                        notify_fn=notify_fn,
                        label="NIFTY First Red BO",
                        tag="FIRST_RED_BO",
                    )
                    if pos is not None:
                        pos["sw_stop"] = b["close"] - sl_pts
                        pos["sw_best"] = b["close"]
                        pos["sw_armed"] = False
                        active_pos = pos
                        engines_dict["nifty_first_red_bo"] = {"active_position": {**pos, "symbol": "NIFTY"}}
                        logger.info(f"[FIRST_RED_BO] Entered CE @ {b['close']:.2f} (> 1st red high {first_red_hi:.2f})")
        except Exception as exc:
            logger.error(f"[FIRST_RED_BO] Loop error: {exc}", exc_info=True)
            time.sleep(2.0)
        time.sleep(0.25)
