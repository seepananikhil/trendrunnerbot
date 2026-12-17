"""Standalone today-only (2026-12-17) 1m 5-bar Swing-High Long verification runner."""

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
logger = logging.getLogger("engine.swing5_test")


def run_today_swing_test_loop(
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
    sl_pts: float = 15.0,
    tgt_pts: float = 40.0,
    trail_arm: float = 15.0,
    trail_gap: float = 4.0,
) -> None:
    """Live verification loop: 1m 5-bar Swing-High Long (SL 15 / Trail 15-4 / TGT 40) on NIFTY."""
    logger.info(
        f"[SWING5_TEST] Loop ready "
        f"(NIFTY 1m 5-bar Swing-High Long, SL={sl_pts}, Trail={trail_arm}/{trail_gap}, TGT={tgt_pts})."
    )
    cur_day = datetime.now(IST).strftime("%Y-%m-%d")
    live_file = live_dir / f"nifty_1min_{cur_day}.csv"
    last_mtime = 0.0
    last_bar_hm = ""
    active_pos: Optional[dict] = None
    entered_hms: set[str] = set()

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today_d = now.strftime("%Y-%m-%d")
            if today_d != cur_day:
                cur_day = today_d
                live_file = live_dir / f"nifty_1min_{cur_day}.csv"
                last_mtime = 0.0
                last_bar_hm = ""
                entered_hms.clear()
                active_pos = None
            enabled = True if is_enabled_fn is None else bool(is_enabled_fn())
            if not enabled and active_pos is None:
                time.sleep(2.0)
                continue
            if active_pos is not None:
                live_spot = _get_live_spot_ltp("nifty", live_dir, cur_day)
                if live_spot > 0:
                    en = float(active_pos["entry_spot"])
                    stop_lvl = float(active_pos.get("sw_stop", en - sl_pts))
                    best = max(float(active_pos.get("sw_best", en)), live_spot)
                    active_pos["sw_best"] = best
                    armed = bool(active_pos.get("sw_armed", False))
                    ex_reason = (
                        ("TRAIL_STOP" if armed else "STOP")
                        if live_spot <= stop_lvl
                        else ("TARGET" if live_spot >= en + tgt_pts else "")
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
                            label="5-Bar Swing",
                            tag="SWING5_TEST",
                        )
                        logger.info(f"[SWING5_TEST] [WS-TICK] Exit {ex_reason} @ {live_spot:.2f} ({pnl_pts:+.2f} pts)")
                        active_pos = None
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
            if len(bars) < 7:
                time.sleep(0.25)
                continue
            latest_hm = bars[-1]["hm"]
            if latest_hm == last_bar_hm:
                time.sleep(0.25)
                continue
            last_bar_hm = latest_hm
            if enabled and active_pos is None and now.strftime("%H:%M") < "15:15" and latest_hm not in entered_hms and is_realtime_bar_fn(latest_hm):
                prev5_hi = max(b["high"] for b in bars[-6:-1])
                prev6_hi = max(b["high"] for b in bars[-7:-2])
                if bars[-1]["close"] > prev5_hi and bars[-2]["close"] <= prev6_hi:
                    entered_hms.add(latest_hm)
                    sig = {
                        "index": len(bars) - 1,
                        "sign": 1,
                        "entry": bars[-1]["close"],
                        "midpoint": prev5_hi,
                        "hm": latest_hm,
                        "kind": "SWING5_TEST",
                    }
                    pos = _execute_midpoint_entry(
                        open_sig=sig,
                        cur_day=cur_day,
                        tkey=(cur_day, f"SW5_{latest_hm}"),
                        sym_u="NIFTY",
                        tel_key="swing5_test",
                        ex_seg="nse_fo",
                        strike_step=50,
                        scale=1.0,
                        qty=NIFTY_LOT_SIZE,
                        product=os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML",
                        live_on=is_live_fn(),
                        stop_file=stop_file,
                        engines_dict=engines_dict,
                        label="5-Bar Swing",
                        tag="SWING5_TEST",
                        is_risk_locked_fn=is_risk_locked_fn,
                        get_option_ltp_fn=get_option_ltp_fn,
                        place_order_fn=place_order_fn,
                        log_order_fn=log_order_fn,
                        notify_fn=notify_fn,
                    )
                    if pos is not None:
                        active_pos = pos
                        logger.info(f"[SWING5_TEST] Entered CE @ {bars[-1]['close']:.2f} (> 5-bar high {prev5_hi:.2f})")
            time.sleep(0.25)
        except Exception as exc:
            logger.error(f"[SWING5_TEST] Loop error: {exc}", exc_info=True)
            time.sleep(2.0)
