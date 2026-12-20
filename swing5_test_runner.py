"""Standalone SENSEX 1m 5-Bar Swing runner (-25pt pullback within 10 bars · SL 35 · Trail 45/10 · VIX >= 14.0)."""

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from midpoint_runner import (
    SENSEX_LOT_SIZE,
    _execute_midpoint_entry,
    _execute_midpoint_exit,
    _get_live_spot_ltp,
    df_to_closed_bars,
)

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("engine.sensex_swing5")


def _get_today_0930_vix(live_dir: Path, cur_day: str) -> Optional[float]:
    """Read today's India VIX at <= 09:30 from live CSV or Kotak WS fallback."""
    vix_csv = live_dir / f"india_vix_1min_{cur_day}.csv"
    if vix_csv.exists():
        try:
            vdf = pd.read_csv(vix_csv)
            ts_col = "timestamp" if "timestamp" in vdf.columns else "Timestamp"
            cl_col = "close" if "close" in vdf.columns else "Close"
            if ts_col in vdf.columns and cl_col in vdf.columns and not vdf.empty:
                hms = vdf[ts_col].astype(str).str.slice(11, 16)
                sub = vdf[hms <= "09:30"]
                if not sub.empty:
                    val = float(sub[cl_col].iloc[-1])
                    if val > 0:
                        return val
        except Exception:
            pass
    try:
        from kotak_ws import get_ws_index_quotes
        vq = get_ws_index_quotes().get("vix") or {}
        val = float(vq.get("ltp") or 0.0)
        if val > 0:
            return val
    except Exception:
        pass
    return None


def run_sensex_swing5_loop(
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
    sl_pts: float = 40.0,
    trail_arm: float = 60.0,
    trail_gap: float = 15.0,
    body_min: float = 10.0,
    pullback_pts: float = 25.0,
    arm_window_bars: int = 10,
    vix_min: float = 14.0,
) -> None:
    """Live SENSEX 1m 5-Bar Swing CE+PE loop with WS-tick SL/Trailing monitoring."""
    logger.info(
        f"[SWING5_SENSEX] Loop ready (SENSEX 1m CE+PE · -{pullback_pts:.0f}pt pullback within {arm_window_bars} bars · SL={sl_pts}, Trail={trail_arm}/{trail_gap}, VIX>={vix_min})."
    )
    cur_day = datetime.now(IST).strftime("%Y-%m-%d")
    live_file = live_dir / f"sensex_1min_{cur_day}.csv"
    last_mtime = 0.0
    last_bar_hm = ""
    active_pos: Optional[dict] = None
    entered_hms: set[str] = set()
    armed_sig: Optional[tuple[str, float, float, int, str]] = None
    armed_deepest: float = 0.0  # deepest pullback (pts) seen since arming, for EXPIRED logging
    day_vix_checked: Optional[str] = None
    day_vix_ok: bool = True

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            today_d = now.strftime("%Y-%m-%d")
            if today_d != cur_day:
                cur_day = today_d
                live_file = live_dir / f"sensex_1min_{cur_day}.csv"
                last_mtime = 0.0
                last_bar_hm = ""
                entered_hms.clear()
                active_pos = None
                armed_sig = None
                armed_deepest = 0.0
                day_vix_checked = None
                day_vix_ok = True

            enabled = True if is_enabled_fn is None else bool(is_enabled_fn())
            if not enabled and active_pos is None:
                time.sleep(2.0)
                continue

            if active_pos is not None:
                live_spot = _get_live_spot_ltp("sensex", live_dir, cur_day)
                if live_spot > 0:
                    sgn = int(active_pos["sign"])
                    en = float(active_pos["entry_spot"])
                    stop_lvl = float(active_pos["sw_stop"])
                    best = max(float(active_pos["sw_best"]), live_spot) if sgn == 1 else min(float(active_pos["sw_best"]), live_spot)
                    active_pos["sw_best"] = best
                    armed = bool(active_pos.get("sw_armed", False))
                    hit_stop = (live_spot <= stop_lvl) if sgn == 1 else (live_spot >= stop_lvl)
                    ex_reason = (
                        ("TRAIL_STOP" if armed else "STOP")
                        if hit_stop
                        else ("TIME_EXIT" if now.strftime("%H:%M") >= "15:15" else "")
                    )
                    if ex_reason:
                        pnl_pts = round(sgn * (live_spot - en), 2)
                        _execute_midpoint_exit(
                            active_pos=active_pos,
                            sym_u="SENSEX",
                            ex_seg="bse_fo",
                            qty=SENSEX_LOT_SIZE,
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
                            label="SENSEX 5-Bar Swing",
                            tag="SWING5_SENSEX",
                            strategy_id="sensex_swing5",
                            ledger_dir=live_dir.parent / "performance",
                        )
                        logger.info(f"[SWING5_SENSEX] [WS-TICK] Exit {ex_reason} @ {live_spot:.2f} ({pnl_pts:+.2f} pts)")
                        active_pos = None
                        if "sensex_swing5" in engines_dict:
                            engines_dict["sensex_swing5"]["active_position"] = None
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
            bars = df_to_closed_bars(df)
            if len(bars) < 12:
                time.sleep(0.25)
                continue
            latest_hm = bars[-1]["hm"]
            if latest_hm == last_bar_hm:
                time.sleep(0.25)
                continue
            last_bar_hm = latest_hm

            if day_vix_checked != cur_day and now.strftime("%H:%M") >= "09:30":
                v930 = _get_today_0930_vix(live_dir, cur_day)
                day_vix_checked = cur_day
                if v930 is not None:
                    day_vix_ok = (v930 >= vix_min)
                    logger.info(f"[SWING5_SENSEX] Today 09:30 VIX = {v930:.2f} ({'PASS' if day_vix_ok else f'SKIP < {vix_min}'})")

            if not day_vix_ok or not enabled or active_pos is not None:
                time.sleep(0.25)
                continue

            i = len(bars) - 1
            b = bars[i]

            if armed_sig is not None:
                as_side, as_lvl, as_close, as_exp, as_hm = armed_sig
                armed_deepest = max(
                    armed_deepest,
                    (as_close - b["low"]) if as_side == "LONG" else (b["high"] - as_close),
                )
                if i > as_exp:
                    logger.info(
                        f"[SWING5_SENSEX] EXPIRED {'CE' if as_side == 'LONG' else 'PE'} armed@{as_hm} lvl={as_lvl:.2f} "
                        f"deepest={'dip' if as_side == 'LONG' else 'bounce'} {armed_deepest:.0f}pts (needed {pullback_pts:.0f} + reclaim, window {arm_window_bars} bars)"
                    )
                    armed_sig = None
                    armed_deepest = 0.0
                else:
                    lim = as_close - pullback_pts if as_side == "LONG" else as_close + pullback_pts
                    trig = (
                        (as_side == "LONG" and b["low"] <= lim <= b["high"] and b["close"] > as_lvl)
                        or (as_side == "SHORT" and b["low"] <= lim <= b["high"] and b["close"] < as_lvl)
                    )
                    if trig and latest_hm not in entered_hms and is_realtime_bar_fn(latest_hm):
                        entered_hms.add(latest_hm)
                        sgn = 1 if as_side == "LONG" else -1
                        sig = {
                            "index": i,
                            "sign": sgn,
                            "entry": lim,
                            "midpoint": as_lvl,
                            "hm": latest_hm,
                            "kind": f"SWING5_PB{pullback_pts:.0f}",
                        }
                        pos = _execute_midpoint_entry(
                            open_sig=sig,
                            cur_day=cur_day,
                            tkey=(cur_day, f"SW5_{latest_hm}"),
                            sym_u="SENSEX",
                            tel_key="sensex_swing5",
                            ex_seg="bse_fo",
                            strike_step=100,
                            scale=1.0,
                            qty=SENSEX_LOT_SIZE,
                            product=os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML",
                            live_on=is_live_fn(),
                            stop_file=stop_file,
                            engines_dict=engines_dict,
                            is_risk_locked_fn=is_risk_locked_fn,
                            get_option_ltp_fn=get_option_ltp_fn,
                            place_order_fn=place_order_fn,
                            log_order_fn=log_order_fn,
                            notify_fn=notify_fn,
                            label="SENSEX 5-Bar Swing",
                            tag="SWING5_SENSEX",
                        )
                        armed_sig = None
                        armed_deepest = 0.0
                        if pos is not None:
                            pos["sw_stop"] = lim - sgn * sl_pts
                            pos["sw_best"] = lim
                            pos["sw_armed"] = False
                            active_pos = pos
                            engines_dict["sensex_swing5"] = {"active_position": {**pos, "symbol": "SENSEX"}}
                            logger.info(f"[SWING5_SENSEX] ENTERED {'CE' if sgn == 1 else 'PE'} @ {lim:.2f} @{latest_hm} (arm @{as_hm}, -{pullback_pts:.0f}pt pullback, lvl {as_lvl:.2f})")
                        else:
                            logger.warning(f"[SWING5_SENSEX] ENTRY_FAIL {'CE' if sgn == 1 else 'PE'} @{latest_hm} lim={lim:.2f} arm@{as_hm} (entry returned None, signal dropped)")
                        continue

            if "09:30" <= latest_hm <= "14:45":
                e100 = bars[0]["close"]
                pe100 = e100
                k100 = 2.0 / 101.0
                e20 = bars[0]["close"]
                k20 = 2.0 / 21.0
                tp_sum = 0.0
                tp_cnt = 0
                for x in bars:
                    pe100 = e100
                    e100 = x["close"] * k100 + e100 * (1.0 - k100)
                    e20 = x["close"] * k20 + e20 * (1.0 - k20)
                    tp_sum += (x["high"] + x["low"] + x["close"]) / 3.0
                    tp_cnt += 1
                vwap = tp_sum / tp_cnt
                rng = max(0.5, b["high"] - b["low"])
                p5h = max(x["high"] for x in bars[i - 5 : i])
                p6h = max(x["high"] for x in bars[i - 6 : i - 1])
                p5l = min(x["low"] for x in bars[i - 5 : i])
                p6l = min(x["low"] for x in bars[i - 6 : i - 1])

                ce_ok = (
                    b["close"] > p5h
                    and bars[i - 1]["close"] <= p6h
                    and (b["close"] - b["open"]) >= body_min
                    and (b["close"] - b["low"]) / rng >= 0.70
                    and b["close"] > e100
                    and e100 > pe100
                    and b["close"] > vwap
                    and any(x["low"] <= e20 + 25.0 for x in bars[i - 5 : i])
                )
                pe_ok = (
                    b["close"] < p5l
                    and bars[i - 1]["close"] >= p6l
                    and (b["open"] - b["close"]) >= body_min
                    and (b["high"] - b["close"]) / rng >= 0.70
                    and b["close"] < e100
                    and e100 < pe100
                    and b["close"] < vwap
                    and any(x["high"] >= e20 - 25.0 for x in bars[i - 5 : i])
                )
                new_arm = None
                if ce_ok:
                    new_arm = ("LONG", p5h)
                elif pe_ok:
                    new_arm = ("SHORT", p5l)
                if new_arm is not None:
                    n_side, n_lvl = new_arm
                    n_lim = b["close"] - pullback_pts if n_side == "LONG" else b["close"] + pullback_pts
                    exp_hm = bars[min(i + arm_window_bars, len(bars) - 1)]["hm"]
                    if armed_sig is not None:
                        logger.info(
                            f"[SWING5_SENSEX] OVERRIDE {'CE' if armed_sig[0] == 'LONG' else 'PE'} armed@{armed_sig[4]} "
                            f"replaced by {'CE' if n_side == 'LONG' else 'PE'} @{latest_hm}"
                        )
                    armed_sig = (n_side, n_lvl, b["close"], i + arm_window_bars, latest_hm)
                    armed_deepest = 0.0
                    logger.info(
                        f"[SWING5_SENSEX] ARM {'CE' if n_side == 'LONG' else 'PE'} @{latest_hm} lvl={n_lvl:.2f} "
                        f"close={b['close']:.2f} pullback_lim={n_lim:.2f} expires~{exp_hm}"
                    )
        except Exception as exc:
            logger.error(f"[SWING5_SENSEX] Loop error: {exc}", exc_info=True)
            time.sleep(2.0)
        time.sleep(0.25)
