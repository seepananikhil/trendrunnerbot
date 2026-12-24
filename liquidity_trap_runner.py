"""SENSEX 5m Liquidity Trap Continuation Runner (Mode=B, BE@1.5R + 5m Swing Trail)."""

from __future__ import annotations

import csv
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pandas as pd

from apex_duo_rules import LIQ_TRAP_SENSEX_WICK_BUF, evaluate_liquidity_trap_5m
from strategy_registry import resolve_non_conflicting_strike

logger = logging.getLogger("liquidity_trap")

PERF_DIR = Path(__file__).resolve().parent / "data" / "performance"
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


def _prepare_5m_df(csv_path: Path) -> Optional[pd.DataFrame]:
    if not csv_path.exists():
        return None
    try:
        df = pd.read_csv(csv_path)
    except Exception:
        return None
    if df.empty or len(df) < 40:
        return None
    col_map = {c.lower(): c for c in df.columns}
    ren = {col_map[k]: k.capitalize() for k in ("timestamp", "open", "high", "low", "close", "volume") if k in col_map}
    df = df.rename(columns=ren)
    if "Close" not in df.columns or "Timestamp" not in df.columns:
        return None
    df = df[df["Close"] > 0].copy()
    if df.empty:
        return None
    df["dt"] = pd.to_datetime(df["Timestamp"], format="mixed")
    df = df.sort_values("dt").drop_duplicates("dt").set_index("dt")
    agg: Dict[str, str] = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if "Volume" in df.columns:
        agg["Volume"] = "sum"
    m5 = df.resample("5min", offset="0min").agg(agg).dropna(subset=["Open", "Close"]).reset_index()
    if len(m5) < 10:
        return None
    m15 = df.resample("15min", offset="0min").agg(agg).dropna(subset=["Open", "Close"]).reset_index()
    m15["ema20_15m"] = m15["Close"].ewm(span=20, adjust=False).mean()
    m5 = m5.merge(m15[["dt", "ema20_15m"]], on="dt", how="left")
    m5["ema20_15m"] = m5["ema20_15m"].ffill()
    m5["t_str"] = m5["dt"].dt.strftime("%H:%M")
    tp = (m5["High"] + m5["Low"] + m5["Close"]) / 3.0
    vol = m5["Volume"].fillna(0) if "Volume" in m5.columns else pd.Series(1.0, index=m5.index)
    m5["vwap"] = tp.expanding().mean() if (vol > 0).sum() == 0 else (tp * vol).cumsum() / vol.cumsum().replace(0, 1)
    return m5


def run_liquidity_trap_loop(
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
    """Monitor SENSEX 1m->5m bars for Liquidity Trap Continuation (max 2 trades/day)."""
    logger.info("SENSEX 5m Liquidity Trap runner started.")
    state_day = ""
    last_bar_t = ""
    trades_today = 0
    cooldown_bars = 0
    pos: Optional[Dict[str, Any]] = None

    while not stop_event.is_set():
        if stop_file.exists():
            break
        today_str = datetime.now().strftime("%Y-%m-%d")
        if today_str != state_day:
            state_day = today_str
            last_bar_t = ""
            trades_today = 0
            cooldown_bars = 0
            pos = None
            engines_dict["liquidity_trap_sensex"] = {"active_position": None}

        if not is_enabled_fn():
            time.sleep(2)
            continue

        csv_cand = live_dir / f"sensex_1min_{today_str}.csv"
        if not csv_cand.exists():
            csv_cand = live_dir / f"SENSEX_1min_live_{today_str}.csv"
        m5 = _prepare_5m_df(csv_cand)
        if m5 is None or len(m5) < 10:
            time.sleep(2)
            continue

        # Use the latest completed 5m bar (iloc[-2]) so entries/exits never trigger on forming bars
        row = m5.iloc[-2]
        prev = m5.iloc[-3]
        t_str = str(row["t_str"])
        if t_str == last_bar_t:
            time.sleep(2)
            continue
        last_bar_t = t_str
        if cooldown_bars > 0:
            cooldown_bars -= 1

        # 1. Manage open position
        if pos is not None:
            hi, lo, cl = float(row["High"]), float(row["Low"]), float(row["Close"])
            side = pos["side"]
            epx = pos["entry_price"]
            sl_dist = pos["sl_dist"]
            exit_px = None
            reason = None

            if side == "CALL":
                if lo <= pos["sl_px"]:
                    exit_px, reason = pos["sl_px"], ("SWING_TRAIL" if pos["be_armed"] else "STOP_LOSS")
                elif not pos["be_armed"] and hi >= epx + sl_dist * 1.5:
                    pos["be_armed"] = True
                    pos["sl_px"] = max(pos["sl_px"], epx + LIQ_TRAP_SENSEX_WICK_BUF)
                if pos["be_armed"] and len(m5) >= 6:
                    pos["sl_px"] = max(pos["sl_px"], float(m5["Low"].iloc[-6:-2].min()))
            else:
                if hi >= pos["sl_px"]:
                    exit_px, reason = pos["sl_px"], ("SWING_TRAIL" if pos["be_armed"] else "STOP_LOSS")
                elif not pos["be_armed"] and lo <= epx - sl_dist * 1.5:
                    pos["be_armed"] = True
                    pos["sl_px"] = min(pos["sl_px"], epx - LIQ_TRAP_SENSEX_WICK_BUF)
                if pos["be_armed"] and len(m5) >= 6:
                    pos["sl_px"] = min(pos["sl_px"], float(m5["High"].iloc[-6:-2].max()))

            if exit_px is None and t_str >= "15:15":
                exit_px, reason = cl, "EOD_1515"

            if exit_px is not None:
                pnl_pts = round((exit_px - epx) if side == "CALL" else (epx - exit_px), 2)
                opt_xp = pos["opt_ep"]
                if pos["is_live"] and pos.get("opt_sym"):
                    live_xp = get_option_ltp_fn(pos["opt_sym"], symbol="SENSEX")
                    if live_xp and live_xp > 0:
                        opt_xp = float(live_xp)
                    if is_realtime_bar_fn(today_str, t_str):
                        place_order_fn(symbol=pos["opt_sym"], side="SELL", qty=pos["qty"])
                        log_order_fn(strategy="liquidity_trap", symbol=pos["opt_sym"], side="SELL", qty=pos["qty"], price=opt_xp, reason=reason)
                else:
                    opt_xp = round(max(0.5, pos["opt_ep"] + pnl_pts * 0.60), 2)
                opt_pts = round(opt_xp - pos["opt_ep"], 2)
                pnl_rs = round(opt_pts * pos["qty"], 2)
                rec = {
                    "date": today_str, "symbol": "SENSEX", "side": side,
                    "option_symbol": pos["opt_sym"], "strike": pos["strike"], "opt_type": pos["opt_type"],
                    "entry_time": pos["entry_time"], "entry_price": round(epx, 2),
                    "exit_time": t_str, "exit_price": round(exit_px, 2),
                    "pnl_points": pnl_pts, "option_entry_price": pos["opt_ep"],
                    "option_exit_price": opt_xp, "option_pnl_points": opt_pts,
                    "pnl_rupees": pnl_rs, "exit_reason": reason,
                    "lots": pos["lots"], "mode": "LIVE" if pos["is_live"] else "PAPER",
                }
                _append_trade_csv(PERF_DIR / "liquidity_trap_paper_trades.csv", rec)
                if pos["is_live"]:
                    _append_trade_csv(PERF_DIR / "liquidity_trap_trades.csv", rec)
                notify_fn(
                    f"🪤 <b>Liquidity Trap EXIT · SENSEX</b> ({reason})\n"
                    f"{side} {pos['entry_time']}→{t_str} | Spot {pnl_pts:+.1f} pts | ₹{pnl_rs:+,.0f}"
                )
                pos = None
                cooldown_bars = 2
                engines_dict["liquidity_trap_sensex"] = {"active_position": None}

        # 2. Evaluate new entry
        elif trades_today < 2 and cooldown_bars == 0 and len(m5) >= 10 and not is_risk_locked_fn():
            idx = len(m5) - 2
            res = evaluate_liquidity_trap_5m(
                float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"]),
                float(prev["Close"]), t_str,
                float(m5["Low"].iloc[idx - 8:idx - 2].min()), float(m5["High"].iloc[idx - 8:idx - 2].max()),
                float(m5["Low"].iloc[idx - 2:idx + 1].min()), float(m5["High"].iloc[idx - 2:idx + 1].max()),
                float(row["vwap"]), float(row["ema20_15m"]),
            )
            if res is not None:
                side, sl_dist = res
                epx = float(row["Close"])
                lots = max(1, int(os.getenv("LIQUIDITY_TRAP_LOTS", "1") or 1))
                qty = lots * SENSEX_LOT_SIZE
                live_now = is_live_fn()
                opt_type = "CE" if side == "CALL" else "PE"
                strike = resolve_non_conflicting_strike("liquidity_trap_sensex", "SENSEX", int(round(epx / 100) * 100), opt_type, engines_dict)
                opt_sym = f"SENSEX{strike}{opt_type}"
                opt_ep = 350.0
                if live_now and is_realtime_bar_fn(today_str, t_str):
                    ltp = get_option_ltp_fn(opt_sym, symbol="SENSEX")
                    if ltp and ltp > 0:
                        opt_ep = float(ltp)
                    place_order_fn(symbol=opt_sym, side="BUY", qty=qty)
                    log_order_fn(strategy="liquidity_trap", symbol=opt_sym, side="BUY", qty=qty, price=opt_ep, reason="LIQUIDITY_TRAP_5M")
                sl_px = (epx - sl_dist) if side == "CALL" else (epx + sl_dist)
                pos = {
                    "symbol": "SENSEX", "side": side, "entry_time": t_str, "entry_price": epx,
                    "sl_dist": sl_dist, "sl_px": sl_px, "be_armed": False,
                    "lots": lots, "qty": qty, "strike": strike, "opt_type": opt_type,
                    "opt_sym": opt_sym, "opt_ep": opt_ep, "is_live": live_now,
                }
                trades_today += 1
                engines_dict["liquidity_trap_sensex"] = {"active_position": pos}
                notify_fn(
                    f"🪤 <b>Liquidity Trap ENTRY · SENSEX</b> ({'LIVE' if live_now else 'PAPER'})\n"
                    f"{side} @ {epx:.2f} | SL {sl_px:.2f} ({sl_dist:.0f} pts) | 5m Swing Trail"
                )

        time.sleep(2)
