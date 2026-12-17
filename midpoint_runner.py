"""Autonomous 50% Midpoint Scalper Runner for execution_engine.

Runs in parallel with Trend Runner (NIFTY & SENSEX) inside execution_engine/main.py,
using Muse's shipped strategies.midpoint_scalper engine (1,291 trades / +8,224.12 pts).
"""

from __future__ import annotations

import csv
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if (REPO_ROOT / "strategies" / "midpoint_scalper").exists() and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import midpoint_strategy
from strategies.midpoint_scalper import (
    NIFTY_SL_FLIP_TARGET,
    NIFTY_SL_FLIP_TRAIL_ARM,
    NIFTY_SL_FLIP_TRAIL_GAP,
    SENSEX_MIDPOINT_PARAMS,
    midpoint_day_state,
)

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("engine.midpoint")

NIFTY_LOT_SIZE = 65


def df_to_closed_bars(df: pd.DataFrame) -> list[dict]:
    """Convert live 1m DataFrame to midpoint bar dicts, keeping all already-closed bars."""
    if df is None or df.empty:
        return []
    cur_hm = datetime.now(IST).strftime("%H:%M")
    bars = []
    ts_series = pd.to_datetime(df["timestamp"])
    for idx, row in df.reset_index(drop=True).iterrows():
        ts = ts_series.iloc[idx]
        hm = ts.strftime("%H:%M")
        if hm >= cur_hm:
            continue
        bars.append({
            "hm": hm,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        })
    return bars


def step_midpoint_state(bars: list[dict], symbol: str = "NIFTY", scale: float = 1.0) -> dict[str, Any]:
    """Evaluate closed bars through Muse's phase machine and return closed trades + any open signal."""
    if symbol.strip().upper() == "SENSEX":
        return midpoint_day_state(bars, **SENSEX_MIDPOINT_PARAMS)
    return midpoint_day_state(bars, scale=scale)


def _get_live_spot_ltp(sym_l: str, live_dir: Path, cur_day: str) -> float:
    """Fetch freshest spot LTP from Kotak SFeedWebSocket, falling back to quotes_<day>.json."""
    try:
        from kotak_ws import get_ws_index_quotes

        ws_q = get_ws_index_quotes()
        ltp = float((ws_q.get(sym_l) or {}).get("ltp") or 0.0)
        if ltp >= 1000.0:
            return ltp
    except Exception:
        pass
    try:
        qf = live_dir / f"quotes_{cur_day}.json"
        if qf.exists():
            data = json.loads(qf.read_text(encoding="utf-8"))
            ltp = float((data.get(sym_l) or {}).get("ltp") or 0.0)
            if ltp >= 1000.0:
                return ltp
    except Exception:
        pass
    return 0.0


def _midpoint_exit_params(sym_u: str, kind: str, scale: float) -> tuple[float, float, float, float, float]:
    """Return (sl_pts, target_pts, trail_arm, trail_gap, floor_pts) matching midpoint_scalper."""
    if sym_u == "SENSEX":
        return (
            float(SENSEX_MIDPOINT_PARAMS["sl_pts"]),
            float(SENSEX_MIDPOINT_PARAMS["target_pts"]),
            float(SENSEX_MIDPOINT_PARAMS["trail_arm"]),
            float(SENSEX_MIDPOINT_PARAMS["trail_gap"]),
            5.0 * float(SENSEX_MIDPOINT_PARAMS["scale"]),
        )
    if kind == "SL_FLIP" and scale == 1.0:
        return 30.0, float(NIFTY_SL_FLIP_TARGET), float(NIFTY_SL_FLIP_TRAIL_ARM), float(NIFTY_SL_FLIP_TRAIL_GAP), 5.0
    return 30.0, 100.0, 45.0, 4.0, 5.0 * scale


def _record_midpoint_paper_trade(
    perf_dir: Path,
    cur_day: str,
    sym_u: str,
    active_pos: dict,
    ex_time: str,
    ex_spot: float,
    ex_ltp: float,
    ex_reason: str,
    pnl_pts: float,
    qty: int,
) -> None:
    """Persist closed 50% Midpoint paper trade so /live Apex Duo (Paper) displays it."""
    perf_dir.mkdir(parents=True, exist_ok=True)
    csv_path = perf_dir / "midpoint_paper_trades.csv"
    is_new = not csv_path.exists()
    en_opt = float(active_pos.get("option_entry_price") or 0.0)
    opt_pnl_pts = round(ex_ltp - en_opt, 2) if (ex_ltp > 0 and en_opt > 0) else 0.0
    opt_pnl_rs = round(opt_pnl_pts * qty, 2) if (ex_ltp > 0 and en_opt > 0) else round(pnl_pts * 0.5 * qty, 2)
    kind = str(active_pos.get("kind") or "BOUNCE")
    opt_sym = str(active_pos.get("option_symbol") or f"{sym_u} {active_pos.get('strike', '')} {active_pos.get('opt_type', '')}")
    cols = [
        "date", "symbol", "side", "option", "option_symbol",
        "entry_time", "entry_price", "exit_time", "exit_price", "exit_reason",
        "pnl_points", "option_entry_price", "option_exit_price",
        "option_pnl_points", "option_pnl_rupees", "pnl_rupees",
        "mode", "trigger_label", "qty",
    ]
    row = [
        cur_day, sym_u, str(active_pos.get("side") or ""), opt_sym, opt_sym,
        str(active_pos.get("entry_time") or ""), round(float(active_pos.get("entry_spot") or 0.0), 2),
        ex_time, round(ex_spot, 2), f"MIDPOINT:{ex_reason}",
        round(pnl_pts, 2), round(en_opt, 2), round(ex_ltp, 2),
        opt_pnl_pts, opt_pnl_rs, opt_pnl_rs,
        "PAPER", f"50% Midpoint ({kind})", qty,
    ]
    try:
        with csv_path.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(cols)
            w.writerow(row)
    except Exception as exc:
        logger.warning(f"[MIDPOINT {sym_u}] Failed to record paper trade CSV: {exc}")


def _execute_midpoint_exit(
    active_pos: dict,
    sym_u: str,
    ex_seg: str,
    qty: int,
    product: str,
    live_on: bool,
    ex_reason: str,
    pnl_pts: float,
    get_option_ltp_fn: Callable[..., Optional[dict]],
    place_order_fn: Callable[..., tuple[str, float]],
    log_order_fn: Callable[..., None],
    notify_fn: Callable[..., None],
    ex_time: str = "",
    ex_spot: float = 0.0,
    perf_dir: Optional[Path] = None,
    cur_day: str = "",
) -> None:
    """Place live SELL or paper exit notification for an active midpoint position."""
    kind = str(active_pos.get("kind") or "BOUNCE")
    opt_sym = str(active_pos.get("option_symbol") or "")
    if live_on:
        try:
            oid, fill_px = place_order_fn(
                symbol=opt_sym, qty=qty, side=-1, product=product, exchange_segment=ex_seg
            )
            en_px = float(active_pos.get("option_entry_price") or 0.0)
            real_rs = round((fill_px - en_px) * qty, 2) if (fill_px > 0 and en_px > 0) else None
            rs_txt = f" | Real P&L ₹{real_rs:+,.2f}" if real_rs is not None else ""
            log_order_fn("SELL", opt_sym, qty, oid, fill_px, f"MIDPOINT:{ex_reason}", "LIVE", pnl_rs=real_rs or 0.0, status="FILLED")
            notify_fn(
                f"Midpoint {sym_u} EXIT ({kind}:{ex_reason})",
                f"{opt_sym} qty={qty} @ ₹{fill_px:.2f} | Spot {pnl_pts:+.2f} pts{rs_txt}",
                level="OK" if (real_rs >= 0 if real_rs is not None else pnl_pts >= 0) else "WARN",
            )
        except Exception as exc:
            log_order_fn("SELL", opt_sym, qty, "", 0.0, f"MIDPOINT:{ex_reason}", "LIVE", status=f"ERR: {exc}")
            notify_fn(f"Midpoint {sym_u} Exit Error", f"{opt_sym}: {exc}", level="ERROR")
    else:
        q_ex = get_option_ltp_fn(sym_u, active_pos["strike"], active_pos["opt_type"], bypass_cache=True)
        ex_ltp = float((q_ex or {}).get("ltp") or 0.0)
        if perf_dir is not None and cur_day:
            _record_midpoint_paper_trade(
                perf_dir, cur_day, sym_u, active_pos, ex_time, ex_spot, ex_ltp, ex_reason, pnl_pts, qty
            )
        notify_fn(
            f"Midpoint {sym_u} [PAPER] EXIT ({kind}:{ex_reason})",
            f"{opt_sym} qty={qty} @ ₹{ex_ltp:.2f} | Spot {pnl_pts:+.2f} pts",
            level="OK" if pnl_pts >= 0 else "WARN",
        )


def _execute_midpoint_entry(
    *,
    open_sig: dict,
    cur_day: str,
    tkey: tuple,
    sym_u: str,
    tel_key: str,
    ex_seg: str,
    strike_step: int,
    scale: float,
    qty: int,
    product: str,
    live_on: bool,
    stop_file: Path,
    engines_dict: dict,
    is_risk_locked_fn: Callable[[], bool],
    get_option_ltp_fn: Callable[..., dict],
    place_order_fn: Callable[..., tuple[str, float]],
    log_order_fn: Callable[..., None],
    notify_fn: Callable[..., None],
) -> Optional[dict]:
    """Resolve ATM option, place live BUY (if live_on), and return active_pos dict or None if skipped/blocked."""
    side_str = "CALL" if open_sig["sign"] == 1 else "PUT"
    opt_type = "CE" if open_sig["sign"] == 1 else "PE"
    strike = int(round(open_sig["entry"] / float(strike_step)) * strike_step)
    from strategy_registry import resolve_non_conflicting_strike
    strike = resolve_non_conflicting_strike(tel_key, sym_u, strike, opt_type, engines_dict)
    opt_sym = ""
    sig_ltp = 0.0
    try:
        from option_pricing import resolve_option_symbol
        from kotak_ws import get_ws_scrip_ltp, request_ws_scrip
        info = resolve_option_symbol(sym_u, strike, opt_type)
        if info and info.get("symbol"):
            opt_sym = str(info["symbol"])
            tok = str(info.get("token") or "")
            seg = str(info.get("exchange_segment") or ex_seg)
            if tok:
                request_ws_scrip(seg, tok)
                wt = get_ws_scrip_ltp(tok, seg)
                if wt and float(wt.get("ltp") or 0.0) > 0:
                    sig_ltp = float(wt["ltp"])
    except Exception as exc:
        logger.warning(f"[MIDPOINT {sym_u}] resolve_option_symbol failed: {exc}")
    if not opt_sym or " " in opt_sym:
        q = get_option_ltp_fn(sym_u, strike, opt_type, bypass_cache=True)
        opt_sym = str((q or {}).get("symbol") or "")
        sig_ltp = float((q or {}).get("ltp") or 0.0)

    entry_fill_px = sig_ltp
    entry_ok = not live_on
    if live_on and not is_risk_locked_fn() and not stop_file.exists() and opt_sym and " " not in opt_sym:
        try:
            from risk_guardian import register_algo_symbol
            register_algo_symbol(opt_sym, ttl_sec=60.0)
        except Exception:
            pass
        try:
            oid, fill_px = place_order_fn(
                symbol=opt_sym, qty=qty, side=1, product=product, exchange_segment=ex_seg
            )
            if fill_px > 0:
                entry_fill_px = fill_px
            entry_ok = True
            log_order_fn("BUY", opt_sym, qty, oid, fill_px, f"MIDPOINT:{open_sig['kind']}", "LIVE", signal_price=sig_ltp, status="FILLED")
            notify_fn(
                f"Midpoint {sym_u} ENTRY {side_str} ({open_sig['kind']})",
                f"{opt_sym} qty={qty} @ ₹{fill_px:.2f} | Spot {open_sig['entry']:.2f} | Mid {open_sig['midpoint']:.2f}",
                level="OK",
            )
        except Exception as exc:
            log_order_fn("BUY", opt_sym, qty, "", sig_ltp, f"MIDPOINT:{open_sig['kind']}", "LIVE", status=f"ERR: {exc}")
            notify_fn(f"Midpoint {sym_u} Entry Error", f"{opt_sym}: {exc}", level="ERROR")
    elif live_on:
        why = "RISK_LOCKED" if is_risk_locked_fn() else ("STOP_FILE" if stop_file.exists() else f"CONTRACT_UNRESOLVED({sym_u} {strike} {opt_type})")
        logger.error(f"[MIDPOINT {sym_u}] Live entry skipped: {why}")
        log_order_fn("BUY", opt_sym or f"{sym_u} {strike} {opt_type}", qty, "", sig_ltp, f"MIDPOINT:{open_sig['kind']}", "LIVE", status=f"SKIPPED: {why}")
        notify_fn(
            f"Midpoint {sym_u} Entry Blocked",
            f"{sym_u} {strike} {opt_type} ({open_sig['kind']}) blocked: {why}",
            level="ERROR",
        )
    else:
        notify_fn(
            f"Midpoint {sym_u} [PAPER] ENTRY {side_str} ({open_sig['kind']})",
            f"{opt_sym or f'{sym_u} {strike} {opt_type}'} qty={qty} @ ₹{sig_ltp:.2f} | Spot {open_sig['entry']:.2f} | Mid {open_sig['midpoint']:.2f}",
            level="INFO",
        )
    if not entry_ok:
        return None
    sl_pts, tgt_pts, trail_arm, trail_gap, floor_pts = _midpoint_exit_params(sym_u, open_sig["kind"], scale)
    s_sign = int(open_sig["sign"])
    s_entry = s_sign * float(open_sig["entry"])
    return {
        "tkey": tkey,
        "sign": s_sign,
        "side": side_str,
        "kind": open_sig["kind"],
        "strike": strike,
        "opt_type": opt_type,
        "option_symbol": opt_sym or f"{sym_u} {strike} {opt_type}",
        "option_entry_price": entry_fill_px,
        "entry_spot": open_sig["entry"],
        "midpoint": open_sig["midpoint"],
        "entry_time": open_sig["hm"],
        "best_spot": s_entry,
        "trailing": False,
        "stop_level": s_entry - sl_pts,
        "target_level": s_entry + tgt_pts,
        "trail_arm": trail_arm,
        "trail_gap": trail_gap,
        "floor_pts": floor_pts,
    }


def run_midpoint_loop(
    live_dir: Path,
    stop_event: Any,
    stop_file: Path,
    is_live_fn: Callable[[], bool],
    is_risk_locked_fn: Callable[[], bool],
    is_realtime_bar_fn: Callable[[str], bool],
    get_option_ltp_fn: Callable[..., Optional[dict]],
    place_order_fn: Callable[..., tuple[str, float]],
    log_order_fn: Callable[..., None],
    notify_fn: Callable[..., None],
    telemetry_dict: dict,
    engines_dict: dict,
    is_enabled_fn: Optional[Callable[[], bool]] = None,
    symbol: str = "NIFTY",
    scale: float = 1.0,
    lot_size: int = NIFTY_LOT_SIZE,
    strike_step: int = 50,
) -> None:
    """Continuously run 50% Midpoint Scalper on NIFTY or SENSEX 1m live candles."""
    sym_u = symbol.strip().upper()
    sym_l = sym_u.lower()
    tel_key = "midpoint" if sym_u == "NIFTY" else f"midpoint_{sym_l}"
    ex_seg = "bse_fo" if sym_u == "SENSEX" else "nse_fo"
    lot_env = "MIDPOINT_SENSEX_LOTS" if sym_u == "SENSEX" else "MIDPOINT_LOTS"

    cur_day = datetime.now(IST).strftime("%Y-%m-%d")
    live_file = live_dir / f"{sym_l}_1min_{cur_day}.csv"
    last_mtime = 0.0
    last_bar_hm = ""

    entered_keys: set[tuple] = set()
    exited_keys: set[tuple] = set()
    active_pos: Optional[dict] = None
    armed_pending: Optional[dict] = None
    trades_today = 0

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            day = now.strftime("%Y-%m-%d")
            hm_now = now.strftime("%H:%M")
            fast_poll = active_pos is not None or ("09:15" <= hm_now <= "10:30")
            if day != cur_day:
                cur_day = day
                live_file = live_dir / f"{sym_l}_1min_{cur_day}.csv"
                last_mtime = 0.0
                last_bar_hm = ""
                entered_keys.clear()
                exited_keys.clear()
                active_pos = None
                armed_pending = None
                trades_today = 0

            if not live_file.exists():
                time.sleep(3)
                continue

            # 0a. Real-time WebSocket spot trigger for armed pullback entries (_arm_wait_pullback)
            if active_pos is None and armed_pending is not None:
                live_spot = _get_live_spot_ltp(sym_l, live_dir, cur_day)
                if live_spot > 0:
                    a_sign = int(armed_pending["sign"])
                    target_px = float(armed_pending["entry"])
                    touched = (live_spot <= target_px) if a_sign == 1 else (live_spot >= target_px)
                    if touched:
                        sig_idx = int(armed_pending.get("sig_index", armed_pending["index"]))
                        arm_key = (cur_day, f"ARM_{sig_idx}")
                        if arm_key not in entered_keys:
                            entered_keys.add(arm_key)
                            lots = max(1, int(os.getenv(lot_env, os.getenv("MIDPOINT_LOTS", os.getenv("TRADING_LOTS", "1"))) or 1))
                            qty = lots * lot_size
                            product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
                            trig_sig = {**armed_pending, "entry": round(live_spot, 2), "hm": datetime.now(IST).strftime("%H:%M")}
                            pos = _execute_midpoint_entry(
                                open_sig=trig_sig,
                                cur_day=cur_day,
                                tkey=arm_key,
                                sym_u=sym_u,
                                tel_key=tel_key,
                                ex_seg=ex_seg,
                                strike_step=strike_step,
                                scale=scale,
                                qty=qty,
                                product=product,
                                live_on=is_live_fn(),
                                stop_file=stop_file,
                                engines_dict=engines_dict,
                                is_risk_locked_fn=is_risk_locked_fn,
                                get_option_ltp_fn=get_option_ltp_fn,
                                place_order_fn=place_order_fn,
                                log_order_fn=log_order_fn,
                                notify_fn=notify_fn,
                            )
                            if pos is not None:
                                pos["armed_sig_index"] = sig_idx
                                active_pos = pos
                                trades_today += 1
                                logger.info(f"[MIDPOINT {sym_u}] [WS-ARM] Entered {pos['side']} @ spot {live_spot:.2f} (target {target_px:.2f})")
                        armed_pending = None

            # 0. Real-time WebSocket spot monitoring for active positions (exact-second SL / Trail / Target exit)
            if active_pos is not None:
                live_spot = _get_live_spot_ltp(sym_l, live_dir, cur_day)
                if live_spot > 0:
                    s_sign = int(active_pos["sign"])
                    signed_spot = s_sign * live_spot
                    signed_entry = s_sign * float(active_pos["entry_spot"])
                    ex_reason = ""
                    if signed_spot <= float(active_pos["stop_level"]):
                        ex_reason = "TRAIL_STOP" if active_pos.get("trailing") else "STOP"
                    elif signed_spot >= float(active_pos["target_level"]):
                        ex_reason = "TARGET"
                    if ex_reason:
                        lots = max(1, int(os.getenv(lot_env, os.getenv("MIDPOINT_LOTS", os.getenv("TRADING_LOTS", "1"))) or 1))
                        qty = lots * lot_size
                        product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
                        pnl_pts = round(signed_spot - signed_entry, 2)
                        exited_keys.add(tuple(active_pos["tkey"]))
                        _execute_midpoint_exit(
                            active_pos=active_pos,
                            sym_u=sym_u,
                            ex_seg=ex_seg,
                            qty=qty,
                            product=product,
                            live_on=is_live_fn(),
                            ex_reason=ex_reason,
                            pnl_pts=pnl_pts,
                            get_option_ltp_fn=get_option_ltp_fn,
                            place_order_fn=place_order_fn,
                            log_order_fn=log_order_fn,
                            notify_fn=notify_fn,
                            ex_time=datetime.now(IST).strftime("%H:%M"),
                            ex_spot=float(live_spot),
                            perf_dir=live_dir.parent / "performance",
                            cur_day=cur_day,
                        )
                        logger.info(
                            f"[MIDPOINT {sym_u}] [WS-TICK] Exit {ex_reason} @ spot {live_spot:.2f} ({pnl_pts:+.2f} pts)"
                        )
                        active_pos = None
                        if tel_key in telemetry_dict:
                            telemetry_dict[tel_key]["status"] = "SCANNING"
                            telemetry_dict[tel_key]["in_position"] = False
                            telemetry_dict[tel_key]["active_position"] = None
                            telemetry_dict[tel_key]["spot"] = round(live_spot, 2)
                        if tel_key in engines_dict:
                            engines_dict[tel_key]["active_position"] = None
                    else:
                        if signed_spot > float(active_pos["best_spot"]):
                            active_pos["best_spot"] = signed_spot
                        if float(active_pos["best_spot"]) - signed_entry >= float(active_pos["trail_arm"]):
                            active_pos["trailing"] = True
                            cand = float(active_pos["best_spot"]) - float(active_pos["trail_gap"])
                            active_pos["stop_level"] = max(
                                float(active_pos["stop_level"]),
                                signed_entry + float(active_pos["floor_pts"]),
                                cand,
                            )

            try:
                mtime = live_file.stat().st_mtime
            except OSError:
                time.sleep(0.25 if fast_poll else 2.0)
                continue

            if mtime == last_mtime:
                time.sleep(0.25 if fast_poll else 1.5)
                continue

            df = pd.read_csv(live_file)
            if df.empty or len(df) < 4:
                time.sleep(2)
                continue
            last_mtime = mtime

            bars = df_to_closed_bars(df)
            if len(bars) < 3:
                time.sleep(2)
                continue

            latest_hm = bars[-1]["hm"]
            if latest_hm == last_bar_hm:
                time.sleep(0.25 if fast_poll else 1.5)
                continue
            last_bar_hm = latest_hm

            state = step_midpoint_state(bars, symbol=sym_u, scale=scale)
            lots = max(1, int(os.getenv(lot_env, os.getenv("MIDPOINT_LOTS", os.getenv("TRADING_LOTS", "1"))) or 1))
            qty = lots * lot_size
            product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
            live_on = is_live_fn()

            # 1. Process any newly closed trades (exit active live position if open)
            for sig, ex in state["closed"]:
                tkey = (cur_day, int(sig["index"]))
                ex_idx, ex_px, ex_reason = ex
                matched_armed = active_pos is not None and active_pos.get("armed_sig_index") is not None and tkey not in exited_keys
                if (tkey in entered_keys or matched_armed) and tkey not in exited_keys and active_pos is not None:
                    exited_keys.add(tkey)
                    if active_pos.get("tkey"):
                        exited_keys.add(tuple(active_pos["tkey"]))
                    pnl_pts = round((ex_px - sig["entry"]) * sig["sign"], 2)
                    if is_realtime_bar_fn(bars[ex_idx]["hm"]):
                        _execute_midpoint_exit(
                            active_pos=active_pos,
                            sym_u=sym_u,
                            ex_seg=ex_seg,
                            qty=qty,
                            product=product,
                            live_on=live_on,
                            ex_reason=ex_reason,
                            pnl_pts=pnl_pts,
                            get_option_ltp_fn=get_option_ltp_fn,
                            place_order_fn=place_order_fn,
                            log_order_fn=log_order_fn,
                            notify_fn=notify_fn,
                            ex_time=str(bars[ex_idx]["hm"]),
                            ex_spot=float(ex_px),
                            perf_dir=live_dir.parent / "performance",
                            cur_day=cur_day,
                        )
                    active_pos = None
                elif tkey not in entered_keys:
                    # Historical replay bar before engine started — mark as seen so we don't fire stale orders
                    entered_keys.add(tkey)
                    exited_keys.add(tkey)

            # Sync closed-bar high/low into active_pos trail state in case a wick peaked between WS polls
            if active_pos is not None and len(bars) > 0:
                s_sign = int(active_pos["sign"])
                signed_entry = s_sign * float(active_pos["entry_spot"])
                fav = float(bars[-1]["high"]) if s_sign == 1 else -float(bars[-1]["low"])
                if fav > float(active_pos["best_spot"]):
                    active_pos["best_spot"] = fav
                if float(active_pos["best_spot"]) - signed_entry >= float(active_pos["trail_arm"]):
                    active_pos["trailing"] = True
                    cand = float(active_pos["best_spot"]) - float(active_pos["trail_gap"])
                    active_pos["stop_level"] = max(
                        float(active_pos["stop_level"]),
                        signed_entry + float(active_pos["floor_pts"]),
                        cand,
                    )

            # 2. Check for a newly opened position on the latest closed bar
            enabled = is_enabled_fn() if is_enabled_fn is not None else True
            open_sig = state["open"] if enabled else None
            if open_sig is not None:
                tkey = (cur_day, int(open_sig["index"]))
                if active_pos is not None and active_pos.get("armed_sig_index") is not None:
                    entered_keys.add(tkey)
                    active_pos["tkey"] = tkey
                elif tkey not in entered_keys and active_pos is None:
                    entered_keys.add(tkey)
                    if open_sig["index"] == len(bars) - 1 and is_realtime_bar_fn(open_sig["hm"]):
                        pos = _execute_midpoint_entry(
                            open_sig=open_sig,
                            cur_day=cur_day,
                            tkey=tkey,
                            sym_u=sym_u,
                            tel_key=tel_key,
                            ex_seg=ex_seg,
                            strike_step=strike_step,
                            scale=scale,
                            qty=qty,
                            product=product,
                            live_on=live_on,
                            stop_file=stop_file,
                            engines_dict=engines_dict,
                            is_risk_locked_fn=is_risk_locked_fn,
                            get_option_ltp_fn=get_option_ltp_fn,
                            place_order_fn=place_order_fn,
                            log_order_fn=log_order_fn,
                            notify_fn=notify_fn,
                        )
                        if pos is not None:
                            active_pos = pos
                            trades_today += 1
                    else:
                        logger.info(f"[MIDPOINT {sym_u}] Skipping historical replay open signal @ {open_sig['hm']} ({open_sig['kind']})")
            armed_cand = state.get("armed") if (enabled and active_pos is None and open_sig is None) else None
            if armed_cand is not None and is_realtime_bar_fn(latest_hm):
                arm_key = (cur_day, f"ARM_{int(armed_cand.get('sig_index', armed_cand['index']))}")
                armed_pending = None if arm_key in entered_keys else armed_cand
            else:
                armed_pending = None

            telemetry_dict[tel_key] = {
                "status": "IN_POSITION" if active_pos else ("DISABLED" if not enabled else ("SCANNING" if latest_hm >= "09:17" else "BUILDING_OR")),
                "spot": round(bars[-1]["close"], 2),
                "bar_time": latest_hm,
                "trades_today": trades_today,
                "in_position": bool(active_pos),
                "active_position": active_pos,
            }
            engines_dict[tel_key] = {
                "active_position": active_pos,
                "trades_today": trades_today,
                "lot_size": lot_size,
            }
            logger.info(
                f"[MIDPOINT {sym_u}] [{latest_hm}] Spot {bars[-1]['close']:.2f} | {telemetry_dict[tel_key]['status']} | Trades: {trades_today}"
            )
        except Exception as exc:
            logger.exception(f"Error in Midpoint runner loop: {exc}")
        time.sleep(0.25 if fast_poll else 1.5)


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
    only_date: str = "2026-12-17",
    sl_pts: float = 15.0,
    tgt_pts: float = 40.0,
    trail_arm: float = 15.0,
    trail_gap: float = 4.0,
) -> None:
    """One-day live verification loop: 1m 5-bar Swing-High Long (SL 15 / Trail 15-4 / TGT 40) on NIFTY."""
    if datetime.now(IST).strftime("%Y-%m-%d") != only_date:
        return
    logger.info(f"[SWING5_TEST] Started for {only_date} only (NIFTY 1m 5-bar Swing-High Long, SL={sl_pts}, Trail={trail_arm}/{trail_gap}, TGT={tgt_pts}).")
    live_file = live_dir / f"nifty_1min_{only_date}.csv"
    last_mtime = 0.0
    last_bar_hm = ""
    active_pos: Optional[dict] = None
    entered_hms: set[str] = set()

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            if now.strftime("%Y-%m-%d") != only_date or now.strftime("%H:%M") >= "15:15":
                break
            if active_pos is not None:
                live_spot = _get_live_spot_ltp("nifty", live_dir, only_date)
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
                            perf_dir=live_dir.parent / "performance",
                            cur_day=only_date,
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
            if active_pos is None and latest_hm not in entered_hms and is_realtime_bar_fn(latest_hm):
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
                        cur_day=only_date,
                        tkey=(only_date, f"SW5_{latest_hm}"),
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
