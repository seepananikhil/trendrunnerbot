"""Autonomous 50% Midpoint Scalper Runner for execution_engine.

Runs in parallel with Trend Runner (NIFTY & SENSEX) inside execution_engine/main.py,
using Muse's shipped strategies.midpoint_scalper engine (1,291 trades / +8,224.12 pts).
"""

from __future__ import annotations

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
from strategies.midpoint_scalper import SENSEX_MIDPOINT_PARAMS, midpoint_day_state

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger("engine.midpoint")

NIFTY_LOT_SIZE = 65


def df_to_closed_bars(df: pd.DataFrame) -> list[dict]:
    """Convert live 1m DataFrame (all closed bars except the forming last bar) to midpoint bar dicts."""
    if df is None or len(df) < 2:
        return []
    closed = df.iloc[:-1]
    bars = []
    ts_series = pd.to_datetime(closed["timestamp"])
    for idx, row in closed.reset_index(drop=True).iterrows():
        ts = ts_series.iloc[idx]
        bars.append({
            "hm": ts.strftime("%H:%M"),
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

    entered_keys: set[tuple[str, int]] = set()
    exited_keys: set[tuple[str, int]] = set()
    active_pos: Optional[dict] = None
    trades_today = 0

    while not stop_event.is_set():
        try:
            now = datetime.now(IST)
            day = now.strftime("%Y-%m-%d")
            if day != cur_day:
                cur_day = day
                live_file = live_dir / f"{sym_l}_1min_{cur_day}.csv"
                last_mtime = 0.0
                last_bar_hm = ""
                entered_keys.clear()
                exited_keys.clear()
                active_pos = None
                trades_today = 0

            if not live_file.exists():
                time.sleep(3)
                continue

            try:
                mtime = live_file.stat().st_mtime
            except OSError:
                time.sleep(2)
                continue

            if mtime == last_mtime:
                time.sleep(1.5)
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
                time.sleep(1.5)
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
                if tkey in entered_keys and tkey not in exited_keys and active_pos is not None:
                    exited_keys.add(tkey)
                    pnl_pts = round((ex_px - sig["entry"]) * sig["sign"], 2)
                    if live_on and is_realtime_bar_fn(bars[ex_idx]["hm"]):
                        opt_sym = active_pos["option_symbol"]
                        try:
                            oid, fill_px = place_order_fn(
                                symbol=opt_sym, qty=qty, side=-1, product=product, exchange_segment=ex_seg
                            )
                            en_px = float(active_pos.get("option_entry_price") or 0.0)
                            real_rs = round((fill_px - en_px) * qty, 2) if (fill_px > 0 and en_px > 0) else None
                            rs_txt = f" | Real P&L ₹{real_rs:+,.2f}" if real_rs is not None else ""
                            log_order_fn("SELL", opt_sym, qty, oid, fill_px, f"MIDPOINT:{ex_reason}", "LIVE", pnl_rs=real_rs or 0.0, status="FILLED")
                            notify_fn(
                                f"Midpoint {sym_u} EXIT ({sig['kind']}:{ex_reason})",
                                f"{opt_sym} qty={qty} @ ₹{fill_px:.2f} | Spot {pnl_pts:+.2f} pts{rs_txt}",
                                level="OK" if (real_rs >= 0 if real_rs is not None else pnl_pts >= 0) else "WARN",
                            )
                        except Exception as exc:
                            log_order_fn("SELL", opt_sym, qty, "", 0.0, f"MIDPOINT:{ex_reason}", "LIVE", status=f"ERR: {exc}")
                            notify_fn(f"Midpoint {sym_u} Exit Error", f"{opt_sym}: {exc}", level="ERROR")
                    elif is_realtime_bar_fn(bars[ex_idx]["hm"]):
                        q_ex = get_option_ltp_fn(sym_u, active_pos["strike"], active_pos["opt_type"], bypass_cache=True)
                        ex_ltp = float((q_ex or {}).get("ltp") or 0.0)
                        notify_fn(
                            f"Midpoint {sym_u} [PAPER] EXIT ({sig['kind']}:{ex_reason})",
                            f"{active_pos['option_symbol']} qty={qty} @ ₹{ex_ltp:.2f} | Spot {pnl_pts:+.2f} pts",
                            level="OK" if pnl_pts >= 0 else "WARN",
                        )
                    active_pos = None
                elif tkey not in entered_keys:
                    # Historical replay bar before engine started — mark as seen so we don't fire stale orders
                    entered_keys.add(tkey)
                    exited_keys.add(tkey)

            # 2. Check for a newly opened position on the latest closed bar
            enabled = is_enabled_fn() if is_enabled_fn is not None else True
            open_sig = state["open"] if enabled else None
            if open_sig is not None:
                tkey = (cur_day, int(open_sig["index"]))
                if tkey not in entered_keys:
                    entered_keys.add(tkey)
                    if open_sig["index"] == len(bars) - 1 and is_realtime_bar_fn(open_sig["hm"]):
                        side_str = "CALL" if open_sig["sign"] == 1 else "PUT"
                        opt_type = "CE" if open_sig["sign"] == 1 else "PE"
                        strike = int(round(open_sig["entry"] / float(strike_step)) * strike_step)
                        from strategy_registry import resolve_non_conflicting_strike
                        strike = resolve_non_conflicting_strike(tel_key, sym_u, strike, opt_type, engines_dict)
                        q = get_option_ltp_fn(sym_u, strike, opt_type, bypass_cache=True)
                        opt_sym = str((q or {}).get("symbol") or "")
                        sig_ltp = float((q or {}).get("ltp") or 0.0)

                        entry_fill_px = sig_ltp
                        if live_on and not is_risk_locked_fn() and not stop_file.exists() and opt_sym and " " not in opt_sym:
                            try:
                                oid, fill_px = place_order_fn(
                                    symbol=opt_sym, qty=qty, side=1, product=product, exchange_segment=ex_seg
                                )
                                if fill_px > 0:
                                    entry_fill_px = fill_px
                                log_order_fn("BUY", opt_sym, qty, oid, fill_px, f"MIDPOINT:{open_sig['kind']}", "LIVE", signal_price=sig_ltp, status="FILLED")
                                notify_fn(
                                    f"Midpoint {sym_u} ENTRY {side_str} ({open_sig['kind']})",
                                    f"{opt_sym} qty={qty} @ ₹{fill_px:.2f} | Spot {open_sig['entry']:.2f} | Mid {open_sig['midpoint']:.2f}",
                                    level="OK",
                                )
                            except Exception as exc:
                                log_order_fn("BUY", opt_sym, qty, "", sig_ltp, f"MIDPOINT:{open_sig['kind']}", "LIVE", status=f"ERR: {exc}")
                                notify_fn(f"Midpoint {sym_u} Entry Error", f"{opt_sym}: {exc}", level="ERROR")
                        else:
                            notify_fn(
                                f"Midpoint {sym_u} [PAPER] ENTRY {side_str} ({open_sig['kind']})",
                                f"{opt_sym or f'{sym_u} {strike} {opt_type}'} qty={qty} @ ₹{sig_ltp:.2f} | Spot {open_sig['entry']:.2f} | Mid {open_sig['midpoint']:.2f}",
                                level="INFO",
                            )
                        active_pos = {
                            "side": side_str,
                            "kind": open_sig["kind"],
                            "strike": strike,
                            "opt_type": opt_type,
                            "option_symbol": opt_sym or f"{sym_u} {strike} {opt_type}",
                            "option_entry_price": entry_fill_px,
                            "entry_spot": open_sig["entry"],
                            "midpoint": open_sig["midpoint"],
                            "entry_time": open_sig["hm"],
                        }
                        trades_today += 1
                    else:
                        logger.info(f"[MIDPOINT {sym_u}] Skipping historical replay open signal @ {open_sig['hm']} ({open_sig['kind']})")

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
        time.sleep(1.5)
