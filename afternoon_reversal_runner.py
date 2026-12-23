"""Afternoon 200-EMA + VWAP Reclaim Reversal Runner (12:00-14:30, Dual Confluence)."""

from __future__ import annotations

import csv
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pandas as pd

from apex_duo_rules import (
    AFTERNOON_REV_DUAL_WINDOW_SECS,
    evaluate_afternoon_reclaim_candle,
    get_afternoon_rev_params,
)
from strategy_registry import resolve_non_conflicting_strike

logger = logging.getLogger("afternoon_reversal")

PERF_DIR = Path(__file__).resolve().parent / "data" / "performance"
NIFTY_LOT_SIZE = 65
SENSEX_LOT_SIZE = 20

CSV_HEADERS = [
    "date", "symbol", "side", "option_symbol", "strike", "opt_type",
    "entry_time", "entry_price", "exit_time", "exit_price",
    "pnl_points", "option_entry_price", "option_exit_price",
    "option_pnl_points", "pnl_rupees", "exit_reason", "lots", "mode",
]


def _append_trade_csv(path: Path, row: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        if not exists:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in CSV_HEADERS})


def _prepare_1m_df(csv_path: Path) -> Optional[pd.DataFrame]:
    if not csv_path.exists():
        return None
    try:
        df = pd.read_csv(csv_path)
    except Exception:
        return None
    if df.empty or len(df) < 20:
        return None
    df = df[df["Close"] > 0].copy()
    if df.empty:
        return None
    df["dt"] = pd.to_datetime(df["Timestamp"], format="mixed")
    df = df.sort_values("dt").drop_duplicates("dt").reset_index(drop=True)
    df["t_str"] = df["dt"].dt.strftime("%H:%M")
    df["ema200"] = df["Close"].ewm(span=200, adjust=False).mean()
    tp = (df["High"] + df["Low"] + df["Close"]) / 3.0
    vol = df["Volume"].fillna(0) if "Volume" in df.columns else pd.Series(1.0, index=df.index)
    df["vwap"] = tp.expanding().mean() if (vol > 0).sum() == 0 else (tp * vol).cumsum() / vol.cumsum().replace(0, 1)
    return df


def run_afternoon_reversal_loop(
    live_dir: Path,
    stop_event: Any,
    stop_file: Path,
    is_live_fn: Callable[[], bool],
    is_risk_locked_fn: Callable[[], bool],
    is_realtime_bar_fn: Callable[[str, str], bool],
    get_option_ltp_fn: Callable[..., Any],
    place_order_fn: Callable[..., Any],
    log_order_fn: Callable[..., Any],
    notify_fn: Callable[[str], None],
    is_enabled_fn: Callable[[], bool],
    engines_dict: Dict[str, Any],
) -> None:
    """Monitor NIFTY + SENSEX 1m live CSVs for 12:00-14:30 dual-confirmed 200-EMA+VWAP reclaim."""
    logger.info("Afternoon Reclaim Reversal runner started.")
    state_day = ""
    last_bar: Dict[str, str] = {"NIFTY": "", "SENSEX": ""}
    armed: Dict[str, Optional[Dict[str, Any]]] = {"NIFTY": None, "SENSEX": None}
    positions: Dict[str, Optional[Dict[str, Any]]] = {"NIFTY": None, "SENSEX": None}
    done_today = False

    while not stop_event.is_set():
        if stop_file.exists():
            break
        today_str = datetime.now().strftime("%Y-%m-%d")
        if today_str != state_day:
            state_day = today_str
            last_bar = {"NIFTY": "", "SENSEX": ""}
            armed = {"NIFTY": None, "SENSEX": None}
            positions = {"NIFTY": None, "SENSEX": None}
            done_today = False
            engines_dict["afternoon_reversal_nifty"] = {"active_position": None}
            engines_dict["afternoon_reversal_sensex"] = {"active_position": None}

        if not is_enabled_fn():
            time.sleep(2)
            continue

        dfs = {
            "NIFTY": _prepare_1m_df(live_dir / f"NIFTY_1min_live_{today_str}.csv"),
            "SENSEX": _prepare_1m_df(live_dir / f"SENSEX_1min_live_{today_str}.csv"),
        }

        # 1. Manage open positions first (SL, BE@1R, 1:3 TP, 15:15 EOD)
        for sym in ("NIFTY", "SENSEX"):
            pos = positions[sym]
            df = dfs[sym]
            if not pos or df is None or df.empty:
                continue
            row = df.iloc[-1]
            t_str = str(row["t_str"])
            if t_str <= pos["last_chk"]:
                continue
            pos["last_chk"] = t_str
            hi, lo, cl = float(row["High"]), float(row["Low"]), float(row["Close"])
            side = pos["side"]
            epx = pos["entry_price"]
            sl_pts = pos["sl_pts"]
            be_lock_pts = pos["be_lock_pts"]
            tp_px = pos["tp_px"]

            exit_px = None
            reason = None
            if side == "CALL":
                if lo <= pos["sl_px"]:
                    exit_px, reason = pos["sl_px"], ("BREAKEVEN_LOCK" if pos["be_armed"] else "STOP_LOSS")
                elif hi >= epx + sl_pts and not pos["be_armed"]:
                    pos["be_armed"] = True
                    pos["sl_px"] = max(pos["sl_px"], epx + be_lock_pts)
                if exit_px is None and hi >= tp_px:
                    exit_px, reason = tp_px, "TARGET_3R"
            else:
                if hi >= pos["sl_px"]:
                    exit_px, reason = pos["sl_px"], ("BREAKEVEN_LOCK" if pos["be_armed"] else "STOP_LOSS")
                elif lo <= epx - sl_pts and not pos["be_armed"]:
                    pos["be_armed"] = True
                    pos["sl_px"] = min(pos["sl_px"], epx - be_lock_pts)
                if exit_px is None and lo <= tp_px:
                    exit_px, reason = tp_px, "TARGET_3R"

            if exit_px is None and t_str >= "15:15":
                exit_px, reason = cl, "EOD_1515"

            if exit_px is not None:
                pnl_pts = round((exit_px - epx) if side == "CALL" else (epx - exit_px), 2)
                opt_xp = pos["opt_ep"]
                if pos["is_live"] and pos.get("opt_sym"):
                    live_xp = get_option_ltp_fn(pos["opt_sym"], symbol=sym)
                    if live_xp and live_xp > 0:
                        opt_xp = float(live_xp)
                    if is_realtime_bar_fn(today_str, t_str):
                        place_order_fn(symbol=pos["opt_sym"], side="SELL", qty=pos["qty"])
                        log_order_fn(strategy="afternoon_reversal", symbol=pos["opt_sym"], side="SELL", qty=pos["qty"], price=opt_xp, reason=reason)
                else:
                    opt_xp = round(max(0.5, pos["opt_ep"] + pnl_pts * 0.55), 2)

                opt_pts = round(opt_xp - pos["opt_ep"], 2)
                pnl_rs = round(opt_pts * pos["qty"], 2)
                rec = {
                    "date": today_str, "symbol": sym, "side": side,
                    "option_symbol": pos.get("opt_sym", ""), "strike": pos.get("strike", 0),
                    "opt_type": pos.get("opt_type", ""),
                    "entry_time": pos["entry_time"], "entry_price": round(epx, 2),
                    "exit_time": t_str, "exit_price": round(exit_px, 2),
                    "pnl_points": pnl_pts, "option_entry_price": pos["opt_ep"],
                    "option_exit_price": opt_xp, "option_pnl_points": opt_pts,
                    "pnl_rupees": pnl_rs, "exit_reason": reason,
                    "lots": pos["lots"], "mode": "LIVE" if pos["is_live"] else "PAPER",
                }
                _append_trade_csv(PERF_DIR / "afternoon_reversal_paper_trades.csv", rec)
                if pos["is_live"]:
                    _append_trade_csv(PERF_DIR / "afternoon_reversal_trades.csv", rec)
                notify_fn(
                    f"🔄 <b>Afternoon Reclaim EXIT · {sym}</b> ({reason})\n"
                    f"{side} {pos['entry_time']}→{t_str} | Spot {pnl_pts:+.1f} pts | ₹{pnl_rs:+,.0f}"
                )
                positions[sym] = None
                engines_dict[f"afternoon_reversal_{sym.lower()}"] = {"active_position": None}

        # 2. Evaluate new signals if not yet entered today
        if not done_today and not is_risk_locked_fn():
            for sym in ("NIFTY", "SENSEX"):
                df = dfs[sym]
                if df is None or len(df) < 20:
                    continue
                row = df.iloc[-1]
                prev = df.iloc[-2]
                t_str = str(row["t_str"])
                if t_str == last_bar[sym]:
                    continue
                last_bar[sym] = t_str
                day_hi = float(df["High"].max())
                day_lo = float(df["Low"].min())
                sig = evaluate_afternoon_reclaim_candle(
                    sym,
                    float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                    float(prev["Close"]), t_str, day_hi, day_lo,
                    float(row["vwap"]), float(row["ema200"]),
                    float(prev["vwap"]), float(prev["ema200"]),
                )
                if sig is not None:
                    armed[sym] = {"side": sig, "time": t_str, "ts": datetime.now(), "px": float(row["Close"])}

            an, asx = armed["NIFTY"], armed["SENSEX"]
            if an and asx and an["side"] == asx["side"]:
                t_diff = abs((datetime.strptime(an["time"], "%H:%M") - datetime.strptime(asx["time"], "%H:%M")).total_seconds())
                if t_diff <= AFTERNOON_REV_DUAL_WINDOW_SECS:
                    done_today = True
                    inst = os.getenv("AFTERNOON_REV_INSTRUMENTS", "BOTH").strip().upper()
                    lots = max(1, int(os.getenv("AFTERNOON_REV_LOTS", "1") or 1))
                    live_now = is_live_fn()
                    targets = ["NIFTY", "SENSEX"] if inst == "BOTH" else ([inst] if inst in ("NIFTY", "SENSEX") else ["NIFTY"])
                    for sym in targets:
                        df = dfs[sym]
                        if df is None or df.empty:
                            continue
                        cur_px = float(df.iloc[-1]["Close"])
                        cur_t = str(df.iloc[-1]["t_str"])
                        side = an["side"]
                        _, sl_pts, tp_pts, be_lock_pts = get_afternoon_rev_params(sym)
                        step = 100 if sym == "SENSEX" else 50
                        lot_sz = SENSEX_LOT_SIZE if sym == "SENSEX" else NIFTY_LOT_SIZE
                        qty = lots * lot_sz
                        opt_type = "CE" if side == "CALL" else "PE"
                        strike = int(round(cur_px / step) * step)
                        owner_key = f"afternoon_reversal_{sym.lower()}"
                        strike = resolve_non_conflicting_strike(owner_key, sym, strike, opt_type, engines_dict)
                        opt_sym = f"{sym}{strike}{opt_type}"
                        opt_ep = 120.0
                        if live_now and is_realtime_bar_fn(today_str, cur_t):
                            ltp = get_option_ltp_fn(opt_sym, symbol=sym)
                            if ltp and ltp > 0:
                                opt_ep = float(ltp)
                            place_order_fn(symbol=opt_sym, side="BUY", qty=qty)
                            log_order_fn(strategy="afternoon_reversal", symbol=opt_sym, side="BUY", qty=qty, price=opt_ep, reason="AFTERNOON_RECLAIM")
                        sl_px = (cur_px - sl_pts) if side == "CALL" else (cur_px + sl_pts)
                        tp_px = (cur_px + tp_pts) if side == "CALL" else (cur_px - tp_pts)
                        pos_obj = {
                            "symbol": sym, "side": side, "entry_time": cur_t, "entry_price": cur_px,
                            "sl_pts": sl_pts, "be_lock_pts": be_lock_pts, "sl_px": sl_px, "tp_px": tp_px,
                            "be_armed": False, "last_chk": cur_t, "lots": lots, "qty": qty,
                            "strike": strike, "opt_type": opt_type, "opt_sym": opt_sym,
                            "opt_ep": opt_ep, "is_live": live_now,
                        }
                        positions[sym] = pos_obj
                        engines_dict[owner_key] = {"active_position": pos_obj}
                        notify_fn(
                            f"🔄 <b>Afternoon Reclaim ENTRY · {sym}</b> ({'LIVE' if live_now else 'PAPER'})\n"
                            f"{side} @ {cur_px:.2f} | SL {sl_px:.2f} | TP {tp_px:.2f} (1:3 · BE@1R)"
                        )

        time.sleep(2)
