#!/usr/bin/env python3
"""Self-contained Execution Engine Runner: Frozen VWAP + ±1 SD + CVD (`B_1m E1`).

ZERO external ../scripts/ imports — safe for standalone VM/Docker deploy inside execution_engine/.

Mode:
  - Controlled by strategy_registry.is_strategy_live("vwap_cvd_b1m", portfolio_cfg)
  - Defaults to PAPER mode in strategy_registry.py ("default_mode": "paper")
  - When toggled to LIVE in Settings UI, uses the exact same execution_engine hooks as
    midpoint_runner / trend_runner (place_order_fn, get_option_ltp_fn, log_order_fn, is_risk_locked_fn)

Frozen Strategy Spec (`B_1m E1`, POLARITY CVD, Bug #1 fixed, no re-entry):
  - Signal series: Front-month NIFTY Futures 1m OHLCV (default: NIFTY27JANFUT / 54749)
  - Strike reference: NIFTY Spot -> round(spot_close / 50) * 50 (never Futures)
  - Window: 09:35 - 14:30 IST | Hard square-off: 15:15 IST | Max 2 trades/day | 5-bar cooldown
  - CVD: POLARITY (+vol if C > O, -vol if C < O, 0 else), reset daily at 09:15 IST
  - Setup B (±1 SD Breakout):
      CE: 2 consec 1m closes > upper_1sd AND close > vwap AND cvd > max(cvd[t-15:t-1]) AND (cvd-cvd[t-3]) > 0
      PE: exact mirror below lower_1sd
  - Phase-1 Hard SL (while mfe_idx_pts < 30.0):
      |entry - vwap| <= 25 -> SL = vwap; else SL = ±1 SD ± 12 pts inside channel (max 20p risk)
  - Phase-2 Exit (strictly once mfe_idx_pts >= 30.0):
      First of: 5m close back inside ±1 SD | 1m close crossing ema_20_1m |
      CVD Cliff (3-bar CVD reversal > p95 AND ema20/±1 SD cross) | 15:15 IST square-off
  - Shadows (read-only columns logged alongside every trade):
      E3_DUAL_BO (N=10) & E4_CONFIRMED_BO (N=10, .shift(2))
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
ENGINE_DIR = Path(__file__).resolve().parent
OUT_DIR = ENGINE_DIR / "paper" / "vwap_cvd_b1m"
TRADES_CSV = OUT_DIR / "forward_trades.csv"
NIFTY_LOT_SIZE = 65
logger = logging.getLogger("engine.vwap_cvd_b1m")


# ==============================================================================
# INLINED STRATEGY MATH (100% parity with backtest scripts, zero external imports)
# ==============================================================================

def spot_atm_strike(spot_close: float) -> int:
    return int(round(float(spot_close) / 50.0) * 50)


def fixed_strike_opt_pnl(
    idx_gross: float, hold_min: float, is_tue: bool, *, delta: float = 0.52, gamma: float = 0.0012,
    brokerage_rt: float = 0.0, slippage_pts_rt: float = 1.0,
) -> tuple[float, float, float]:
    base_prem = 65.0 if is_tue else 110.0
    theta_drag = (8.0 if is_tue else 4.0) * (hold_min / 60.0)
    eff = idx_gross * delta + 0.5 * gamma * (idx_gross ** 2) * (1.0 if idx_gross >= 0 else -0.5)
    p_in = base_prem
    p_out = max(0.5, p_in + eff - theta_drag)
    gross_inr = (p_out - p_in) * NIFTY_LOT_SIZE
    buy_v, sell_v = p_in * NIFTY_LOT_SIZE, p_out * NIFTY_LOT_SIZE
    turn = buy_v + sell_v
    txn = 0.0003503 * turn
    fric = brokerage_rt + 0.001 * sell_v + txn + 0.00003 * buy_v + 0.18 * (brokerage_rt + txn) + slippage_pts_rt * NIFTY_LOT_SIZE
    return gross_inr, fric, gross_inr - fric


def _build_features_with_5m(df1: pd.DataFrame) -> pd.DataFrame:
    d = df1.copy()
    d.columns = [c.strip().lower() for c in d.columns]
    tc = "timestamp" if "timestamp" in d.columns else "datetime"
    d["dt"] = pd.to_datetime(d[tc], format="mixed")
    d = d.drop_duplicates("dt").sort_values("dt")
    for col in ("open", "high", "low", "close", "volume"):
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["open", "high", "low", "close", "volume"])
    hm_m = d["dt"].dt.hour * 60 + d["dt"].dt.minute
    d = d[(hm_m >= 9 * 60 + 15) & (hm_m < 15 * 60 + 30)].reset_index(drop=True)
    if d.empty:
        return d

    d["day"] = d["dt"].dt.strftime("%Y-%m-%d")
    d["hm"] = d["dt"].dt.strftime("%H:%M")
    d["is_tue"] = d["dt"].dt.dayofweek == 1

    o, h, l, c, v = d["open"].to_numpy(float), d["high"].to_numpy(float), d["low"].to_numpy(float), d["close"].to_numpy(float), d["volume"].to_numpy(float)
    hlc3 = (h + l + c) / 3.0
    d["pv"] = hlc3 * v
    d["pv2"] = (hlc3 ** 2) * v
    grp = d.groupby("day", sort=False)
    cv = grp["volume"].cumsum().clip(lower=1.0)
    d["vwap"] = grp["pv"].cumsum() / cv
    d["sd"] = np.sqrt((grp["pv2"].cumsum() / cv - d["vwap"] ** 2).clip(lower=0.0))
    d["u1"] = d["vwap"] + d["sd"]
    d["l1"] = d["vwap"] - d["sd"]

    # POLARITY CVD (reset daily at 09:15) + parallel CLV delta (diagnostic only)
    bd = np.where(c > o, v, np.where(c < o, -v, 0.0))
    rng = h - l
    clv = np.where(rng > 1e-6, ((c - l) - (h - c)) / np.maximum(rng, 1e-6), 0.0)
    d["bar_delta"] = bd
    d["clv_delta"] = v * clv
    d["cvd"] = d.groupby("day", sort=False)["bar_delta"].cumsum()

    d["cvd_chg3"] = d.groupby("day", sort=False)["cvd"].diff(3)
    d["cvd_chg4"] = d.groupby("day", sort=False)["cvd"].diff(4)
    a3 = d["cvd_chg3"].abs()
    d["delta_p90"] = a3.shift(1).rolling(60, min_periods=15).quantile(0.90).fillna(a3.shift(1).expanding(min_periods=1).quantile(0.90))
    d["delta_p95"] = a3.shift(1).rolling(60, min_periods=15).quantile(0.95).fillna(a3.shift(1).expanding(min_periods=1).quantile(0.95))
    d["ema20"] = d["close"].ewm(span=20, adjust=False).mean()

    g = d.groupby("day", sort=False)
    d["prev_cvd_max15"] = g["cvd"].transform(lambda s: s.shift(1).rolling(15, min_periods=5).max())
    d["prev_cvd_min15"] = g["cvd"].transform(lambda s: s.shift(1).rolling(15, min_periods=5).min())
    d["close_lag4"] = g["close"].shift(4)

    # Causal 5m bars merged strictly at 5m_start + 5min
    b5 = (
        d.set_index("dt")
        .resample("5min", offset="0min")
        .agg(c5=("close", "last"), v5=("volume", "sum"), pv5=("pv", "sum"), pv25=("pv2", "sum"))
        .dropna(subset=["c5"])
        .reset_index()
    )
    b5["day"] = b5["dt"].dt.strftime("%Y-%m-%d")
    g5 = b5.groupby("day", sort=False)
    cv5 = g5["v5"].cumsum().clip(lower=1.0)
    b5["vwap5"] = g5["pv5"].cumsum() / cv5
    b5["sd5"] = np.sqrt((g5["pv25"].cumsum() / cv5 - b5["vwap5"] ** 2).clip(lower=0.0))
    b5["u1_5"] = b5["vwap5"] + b5["sd5"]
    b5["l1_5"] = b5["vwap5"] - b5["sd5"]
    b5["avail_dt"] = b5["dt"] + pd.Timedelta(minutes=5)
    b5m = b5[["avail_dt", "c5", "u1_5", "l1_5"]]

    out = d.merge(b5m, left_on="dt", right_on="avail_dt", how="left")
    out["new_5m"] = out["c5"].notna()
    for col in ("c5", "u1_5", "l1_5"):
        out[col] = out.groupby("day", sort=False)[col].ffill()
    return out.drop(columns=["avail_dt"])


def _shadow_exit(d1: pd.DataFrame, ei: int, eo: float, sgn: int, sl_px: float, mode: str) -> tuple[str, float, float, str]:
    """Simulate E3_DUAL_BO (N=10, .shift(1)) or E4_CORE_3BOX (N=10, .shift(2)) from entry index ei."""
    o = d1["open"].to_numpy(float)
    h = d1["high"].to_numpy(float)
    l = d1["low"].to_numpy(float)
    c = d1["close"].to_numpy(float)
    vwap = d1["vwap"].to_numpy(float)
    u1 = d1["u1"].to_numpy(float)
    l1 = d1["l1"].to_numpy(float)
    cvd = d1["cvd"].to_numpy(float)
    hms = d1["hm"].to_numpy()
    days = d1["day"].to_numpy()
    day = days[ei]
    sh = 1 if mode == "E3" else 2

    g = d1.groupby("day", sort=False)
    hi10 = g["high"].transform(lambda s: s.rolling(10, min_periods=10).max().shift(sh)).to_numpy(float)
    lo10 = g["low"].transform(lambda s: s.rolling(10, min_periods=10).min().shift(sh)).to_numpy(float)
    chi10 = g["cvd"].transform(lambda s: s.rolling(10, min_periods=10).max().shift(sh)).to_numpy(float)
    clo10 = g["cvd"].transform(lambda s: s.rolling(10, min_periods=10).min().shift(sh)).to_numpy(float)

    p2, mfe, vw_opp = False, 0.0, 0
    ex_i, ex_px, reason = ei, c[ei], "OPEN_LATEST"
    t = ei
    while t < len(d1) and days[t] == day:
        fav = (h[t] - eo) if sgn == 1 else (eo - l[t])
        mfe = max(mfe, fav)
        if hms[t] >= "15:15":
            ex_i, ex_px, reason = t, o[t], "EOD_1515"
            break
        if (sgn == 1 and l[t] <= sl_px) or (sgn == -1 and h[t] >= sl_px):
            ex_i, ex_px, reason = t, (min(o[t], sl_px) if sgn == 1 else max(o[t], sl_px)), "HARD_SL"
            break
        if (not p2) and mfe >= 30.0:
            p2 = True
        if not p2:
            opp = (sgn == 1 and c[t] < vwap[t]) or (sgn == -1 and c[t] > vwap[t])
            vw_opp = (vw_opp + 1) if opp else 0
            if vw_opp >= 2 and (t + 1) < len(d1) and days[t + 1] == day:
                ex_i, ex_px, reason = t + 1, o[t + 1], "P1_VWAP_2B"
                break
        else:
            inside_sd = (sgn == -1 and c[t] > l1[t]) or (sgn == 1 and c[t] < u1[t])
            bo = False
            if mode == "E3" and np.isfinite(hi10[t]) and np.isfinite(chi10[t]):
                bo = ((c[t] > hi10[t]) and (cvd[t] > chi10[t])) if sgn == -1 else ((c[t] < lo10[t]) and (cvd[t] < clo10[t]))
            elif mode == "E4" and t >= 2 and days[t - 2] == day and np.isfinite(hi10[t]) and np.isfinite(chi10[t]):
                if sgn == -1:
                    bo = (c[t - 1] > hi10[t]) and (c[t] > hi10[t]) and (cvd[t] > chi10[t]) and (c[t] > c[t - 2]) and (cvd[t] > cvd[t - 2])
                else:
                    bo = (c[t - 1] < lo10[t]) and (c[t] < lo10[t]) and (cvd[t] < clo10[t]) and (c[t] < c[t - 2]) and (cvd[t] < cvd[t - 2])
            if (bo or inside_sd) and (t + 1) < len(d1) and days[t + 1] == day:
                ex_i, ex_px = t + 1, o[t + 1]
                reason = ("DUAL_BO" if mode == "E3" else "CONFIRMED_BO") if bo else "SD1_BACKSTOP"
                break
        ex_i, ex_px, reason = t, c[t], "OPEN_LATEST"
        t += 1

    return str(hms[ex_i]), round(float(ex_px), 2), round(float((ex_px - eo) * sgn), 2), reason


def evaluate_b1m_e1(
    fut_1m_df: pd.DataFrame,
    *,
    spot_close_map: dict[str, float] | None = None,
    quote_snap_map: dict[str, dict] | None = None,
    symbol: str = "NIFTY27JANFUT",
) -> tuple[pd.DataFrame, Optional[dict]]:
    """Return (closed_trades_df, active_open_pos_or_None)."""
    d1 = _build_features_with_5m(fut_1m_df)
    if d1.empty or len(d1) < 6:
        return pd.DataFrame(), None

    o, h, l, c = d1["open"].to_numpy(float), d1["high"].to_numpy(float), d1["low"].to_numpy(float), d1["close"].to_numpy(float)
    vwap, u1, l1 = d1["vwap"].to_numpy(float), d1["u1"].to_numpy(float), d1["l1"].to_numpy(float)
    cvd, chg3, chg4 = d1["cvd"].to_numpy(float), d1["cvd_chg3"].to_numpy(float), d1["cvd_chg4"].to_numpy(float)
    p90, p95, ema20 = d1["delta_p90"].to_numpy(float), d1["delta_p95"].to_numpy(float), d1["ema20"].to_numpy(float)
    cmax15, cmin15, clag4 = d1["prev_cvd_max15"].to_numpy(float), d1["prev_cvd_min15"].to_numpy(float), d1["close_lag4"].to_numpy(float)
    clv_d = d1["clv_delta"].to_numpy(float)
    new5, c5, u1_5, l1_5 = d1["new_5m"].to_numpy(bool), d1["c5"].to_numpy(float), d1["u1_5"].to_numpy(float), d1["l1_5"].to_numpy(float)
    dts, hms, days, is_tue = pd.to_datetime(d1["dt"]).to_list(), d1["hm"].to_numpy(), d1["day"].to_numpy(), d1["is_tue"].to_numpy(bool)

    trades = []
    pos = None
    day_trades = 0
    last_exit_idx = -999

    def close_pos(ex_i: int, ex_px: float, reason: str, tue: bool) -> None:
        nonlocal pos, last_exit_idx
        sgn = pos["s"]
        idx_pts = (ex_px - pos["e"]) * sgn
        hold_min = max(0.0, (dts[ex_i] - dts[pos["ei"]]).total_seconds() / 60.0)
        g_inr, fric_inr, n_inr = fixed_strike_opt_pnl(idx_pts, hold_min, tue)
        e3_t, e3_px, e3_pts, e3_rsn = _shadow_exit(d1, pos["ei"], pos["e"], sgn, pos["sl"], "E3")
        e4_t, e4_px, e4_pts, e4_rsn = _shadow_exit(d1, pos["ei"], pos["e"], sgn, pos["sl"], "E4")
        sp_in = (spot_close_map or {}).get(pos["et"], pos["e"])
        qin = (quote_snap_map or {}).get(pos["et"], {})
        qout = (quote_snap_map or {}).get(str(hms[ex_i]), {})
        trades.append({
            "date": pos["day"], "symbol": symbol, "side": pos["side"],
            "spot_strike": spot_atm_strike(sp_in),
            "entry_time": pos["et"], "exit_time": str(hms[ex_i]),
            "entry_px": round(pos["e"], 2), "exit_px": round(ex_px, 2),
            "idx_pts": round(idx_pts, 2), "hold_min": round(hold_min, 1),
            "opt_gross_inr": round(g_inr, 0), "friction_inr": round(fric_inr, 0), "opt_net_inr": round(n_inr, 0),
            "reason": reason, "cvd_zero_aligned": pos["cvd_aligned"],
            "e3_exit_time": e3_t, "e3_exit_px": e3_px, "e3_idx_pts": e3_pts, "e3_exit_reason": e3_rsn,
            "e4_exit_time": e4_t, "e4_exit_px": e4_px, "e4_idx_pts": e4_pts, "e4_exit_reason": e4_rsn,
            "clv_bar_delta_in": round(float(clv_d[pos["ei"]]), 1),
            "bid_in": qin.get("bid", ""), "ask_in": qin.get("ask", ""),
            "bid_out": qout.get("bid", ""), "ask_out": qout.get("ask", ""),
            "logged_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        })
        last_exit_idx = ex_i
        pos = None

    for t in range(5, len(d1) - 1):
        day, hm, tue = days[t], hms[t], bool(is_tue[t])
        if day != days[t - 1]:
            pos = None
            day_trades = 0
            last_exit_idx = -999
            continue

        if pos is not None:
            sgn = pos["s"]
            pos["mfe"] = max(pos["mfe"], (h[t] - pos["e"]) if sgn == 1 else (pos["e"] - l[t]))
            if hm >= "15:15":
                close_pos(t, o[t], "EOD_1515", tue)
                continue
            if (sgn == 1 and l[t] <= pos["sl"]) or (sgn == -1 and h[t] >= pos["sl"]):
                close_pos(t, (min(o[t], pos["sl"]) if sgn == 1 else max(o[t], pos["sl"])), "HARD_SL", tue)
                continue
            if (not pos["p2"]) and pos["mfe"] >= 30.0:
                pos["p2"] = True
            if not pos["p2"]:
                opp_vw = (sgn == 1 and c[t] < vwap[t]) or (sgn == -1 and c[t] > vwap[t])
                pos["vw_opp"] = (pos["vw_opp"] + 1) if opp_vw else 0
                if pos["vw_opp"] >= 2 and days[t + 1] == day:
                    close_pos(t + 1, o[t + 1], "P1_VWAP_2B", tue)
                    continue
            else:
                inside_sd = (sgn == 1 and c[t] < u1[t]) or (sgn == -1 and c[t] > l1[t])
                cross_ema = (sgn == 1 and c[t] < ema20[t]) or (sgn == -1 and c[t] > ema20[t])
                cliff = np.isfinite(p95[t]) and np.isfinite(chg3[t]) and ((sgn == 1 and -chg3[t] > p95[t]) or (sgn == -1 and chg3[t] > p95[t]))
                if cliff and (inside_sd or cross_ema) and days[t + 1] == day:
                    close_pos(t + 1, o[t + 1], "P2_CVD_CLIFF", tue)
                    continue
                sd5_in = new5[t] and np.isfinite(c5[t]) and ((sgn == 1 and c5[t] < u1_5[t]) or (sgn == -1 and c5[t] > l1_5[t]))
                if (sd5_in or cross_ema) and days[t + 1] == day:
                    close_pos(t + 1, o[t + 1], "P2_E1_5MSD" if sd5_in else "P2_E1_EMA20", tue)
                    continue
            continue

        if day_trades >= 2 or (t - last_exit_idx) < 5:
            continue
        if hm < "09:35" or hm > "14:30" or days[t + 1] != day:
            continue
        if np.isfinite(p90[t]) and np.isfinite(chg4[t]) and np.isfinite(clag4[t]):
            if abs(chg4[t]) > p90[t] and abs(c[t] - clag4[t]) < 8.0:
                continue

        ce_sig = np.isfinite(cmax15[t]) and np.isfinite(chg3[t]) and (c[t] > u1[t]) and (c[t - 1] > u1[t - 1]) and (c[t] > vwap[t]) and (cvd[t] > cmax15[t]) and (chg3[t] > 0)
        pe_sig = np.isfinite(cmin15[t]) and np.isfinite(chg3[t]) and (c[t] < l1[t]) and (c[t - 1] < l1[t - 1]) and (c[t] < vwap[t]) and (cvd[t] < cmin15[t]) and (chg3[t] < 0)
        if not (ce_sig or pe_sig):
            continue

        sgn = 1 if ce_sig else -1
        side = "CE" if sgn == 1 else "PE"
        eo = o[t + 1]
        sl_px = vwap[t] if abs(eo - vwap[t]) <= 25.0 else (max(eo - 20.0, u1[t] - 12.0) if sgn == 1 else min(eo + 20.0, l1[t] + 12.0))
        if (sgn == 1 and sl_px >= eo) or (sgn == -1 and sl_px <= eo):
            sl_px = eo - sgn * 15.0
        pos = {
            "s": sgn, "side": side, "day": str(day), "e": float(eo), "et": str(hms[t + 1]),
            "ei": t + 1, "sl": float(sl_px), "p2": False, "vw_opp": 0, "mfe": 0.0,
            "cvd_aligned": bool((sgn == 1 and cvd[t] > 0) or (sgn == -1 and cvd[t] < 0)),
        }
        day_trades += 1

    return pd.DataFrame(trades), pos


# ==============================================================================
# LIVE / PAPER EXECUTION LOOP (uses standard execution_engine hooks)
# ==============================================================================

def _resolve_kotak_client():
    try:
        from broker_kotak import get_client  # type: ignore
        c = get_client()
        if c:
            return c
    except Exception:
        pass
    try:
        from kotak_orders import get_kotak_client
        return get_kotak_client()
    except Exception:
        return None


def _ledger_perf_dir() -> Path:
    try:
        from strategy_engine import PERF_DIR as _ENG_PERF_DIR
        return Path(_ENG_PERF_DIR)
    except Exception:
        return ENGINE_DIR / "data" / "performance"


def _record_ledger_safe(**kwargs) -> None:
    try:
        from trade_ledger import record_closed_trade
        record_closed_trade(_ledger_perf_dir(), **kwargs)
    except Exception as exc:
        logger.debug(f"[VWAP_CVD_B1M] ledger skip: {exc}")


def _append_trades_dedup(new_trades: pd.DataFrame) -> pd.DataFrame:
    if new_trades.empty:
        return pd.DataFrame()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if TRADES_CSV.exists():
        old = pd.read_csv(TRADES_CSV)
        keys_old = set(zip(old["date"].astype(str), old["entry_time"].astype(str), old["side"].astype(str)))
        keep = [(str(r["date"]), str(r["entry_time"]), str(r["side"])) not in keys_old for _, r in new_trades.iterrows()]
        to_add = new_trades[keep].copy()
    else:
        to_add = new_trades.copy()
    if to_add.empty:
        return to_add
    to_add.to_csv(TRADES_CSV, mode="a", header=not TRADES_CSV.exists(), index=False)
    return to_add


def resolve_option_order(sig_side: str, option_side_mode: str) -> tuple[str, int, int, str, str]:
    """Map signal direction ('CE'/'PE') to exact option leg & order sides.

    Returns: (opt_type, entry_side, exit_side, entry_action, exit_action)
      - 'buy_atm':      CE -> BUY CE,  PE -> BUY PE
      - 'sell_opp_atm': CE -> SELL PE, PE -> SELL CE  (theta tailwind!)
    """
    if str(option_side_mode).strip().lower() == "sell_opp_atm":
        opt_type = "PE" if sig_side == "CE" else "CE"
        return opt_type, -1, 1, "SELL", "BUY"
    return sig_side, 1, -1, "BUY", "SELL"


def run_vwap_cvd_b1m_paper_loop(
    stop_event: threading.Event,
    *,
    is_enabled_fn: Optional[Callable[[], bool]] = None,
    is_live_fn: Optional[Callable[[], bool]] = None,
    is_risk_locked_fn: Optional[Callable[[], bool]] = None,
    get_option_ltp_fn: Optional[Callable[..., dict]] = None,
    place_order_fn: Optional[Callable[..., tuple[str, float]]] = None,
    log_order_fn: Optional[Callable[..., None]] = None,
    notify_fn: Optional[Callable[..., None]] = None,
    get_settings_fn: Optional[Callable[[], dict]] = None,
    engines_dict: Optional[dict] = None,
    poll_sec: int = 20,
    token: str = "54749",
    symbol: str = "NIFTY27JANFUT",
) -> None:
    """Runs PAPER by default; places LIVE ATM option orders only when is_live_fn() is True."""
    logger.info(f"[VWAP_CVD_B1M] Runner ready ({symbol}/{token} | self-contained | paper by default).")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cur_day = ""
    spot_map: dict[str, float] = {}
    quote_snap_map: dict[str, dict] = {}
    live_pos: Optional[dict] = None  # tracks live option order currently open
    client = None

    while not stop_event.is_set():
        try:
            enabled = True if is_enabled_fn is None else bool(is_enabled_fn())
            if not enabled and live_pos is None:
                stop_event.wait(5.0)
                continue

            now = datetime.now(IST)
            day, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
            if day != cur_day:
                cur_day = day
                spot_map.clear()
                quote_snap_map.clear()
                live_pos = None
                client = _resolve_kotak_client()

            if hm < "09:15" or hm > "15:25":
                stop_event.wait(30.0)
                continue

            if client is None:
                client = _resolve_kotak_client()
                if client is None:
                    stop_event.wait(30.0)
                    continue

            try:
                q = client.quotes([
                    {"instrument_token": "Nifty 50", "exchange_segment": "nse_cm"},
                    {"instrument_token": str(token), "exchange_segment": "nse_fo"},
                ])
                if isinstance(q, list):
                    for item in q:
                        if not isinstance(item, dict):
                            continue
                        if "Nifty" in str(item.get("display_symbol", "")) and item.get("exchange") == "nse_cm":
                            if item.get("ltp"):
                                spot_map[hm] = float(item["ltp"])
                        elif str(item.get("exchange_token", "")) == str(token):
                            dp = item.get("depth") or {}
                            buys, sells = dp.get("buy") or [], dp.get("sell") or []
                            quote_snap_map[hm] = {
                                "bid": float(buys[0]["price"]) if buys else "",
                                "ask": float(sells[0]["price"]) if sells else "",
                            }
            except Exception as qexc:
                logger.debug(f"[VWAP_CVD_B1M] quote poll skipped: {qexc}")

            res = client.historical_data(neosymbol=f"nse_fo|{token}", interval="1min", from_date=day, to_date=day)
            candles = (res or {}).get("data", {}).get("candles", []) if isinstance(res, dict) else []
            if not candles:
                stop_event.wait(float(poll_sec))
                continue

            df = pd.DataFrame([
                {"Timestamp": r[0][:19].replace("T", " "), "Open": float(r[1]), "High": float(r[2]), "Low": float(r[3]), "Close": float(r[4]), "Volume": float(r[5])}
                for r in candles if len(r) >= 6
            ]).drop_duplicates("Timestamp", keep="last").sort_values("Timestamp")
            df.to_csv(OUT_DIR / f"bars_{day}.csv", index=False)

            closed_tr, open_sig = evaluate_b1m_e1(df, spot_close_map=spot_map, quote_snap_map=quote_snap_map, symbol=symbol)
            is_live = bool(is_live_fn()) if is_live_fn is not None else False
            locked = bool(is_risk_locked_fn()) if is_risk_locked_fn is not None else False

            # Live ENTRY (only when toggled LIVE, not risk-locked, and no live position open)
            st_cfg = (get_settings_fn() or {}) if get_settings_fn else {}
            opt_side_mode = str(st_cfg.get("option_side_mode") or "buy_atm").strip().lower()
            lots = max(1, int(st_cfg.get("lots") or 1))
            qty = lots * NIFTY_LOT_SIZE

            if is_live and (not locked) and live_pos is None and open_sig is not None and place_order_fn and get_option_ltp_fn:
                sp = spot_map.get(open_sig["et"], spot_map.get(hm, open_sig["e"]))
                strike = spot_atm_strike(sp)
                opt_type, entry_side, exit_side, entry_act, exit_act = resolve_option_order(open_sig["side"], opt_side_mode)
                # Avoid strike collision with other live strategies (same convention as midpoint/trend_runner)
                if engines_dict is not None:
                    try:
                        from strategy_registry import resolve_non_conflicting_strike
                        strike = resolve_non_conflicting_strike("vwap_cvd_b1m", "NIFTY", strike, opt_type, engines_dict)
                    except Exception:
                        pass
                oq = get_option_ltp_fn("NIFTY", strike, opt_type, bypass_cache=True) or {}
                opt_sym = str(oq.get("symbol") or f"NIFTY{strike}{opt_type}")
                sig_ltp = float(oq.get("ltp") or 0.0)
                oid, fill_px = place_order_fn(symbol=opt_sym, qty=qty, side=entry_side, product="MIS", exchange_segment="nse_fo")
                eff_en = float(fill_px or sig_ltp)
                live_pos = {
                    "opt_sym": opt_sym, "strike": strike, "opt_type": opt_type, "qty": qty,
                    "entry_side": entry_side, "exit_side": exit_side, "exit_act": exit_act,
                    "entry_et": open_sig["et"], "entry_px": eff_en, "mode": opt_side_mode,
                }
                if log_order_fn:
                    log_order_fn(entry_act, opt_sym, qty, str(oid), eff_en, f"VWAP_CVD_B1M_{opt_side_mode.upper()}_ENTRY", "LIVE", 0.0, sig_ltp)
                if notify_fn:
                    notify_fn(f"[LIVE][VWAP_CVD_B1M] {entry_act} {opt_sym} x{qty} @{eff_en:.1f} ({opt_side_mode}, sig {open_sig['et']})")

            # Live EXIT (when strategy closed the open signal)
            if live_pos is not None and open_sig is None and place_order_fn:
                oid, fill_px = place_order_fn(symbol=live_pos["opt_sym"], qty=live_pos["qty"], side=live_pos["exit_side"], product="MIS", exchange_segment="nse_fo")
                ex_px = float(fill_px or 0.0)
                en_px = float(live_pos["entry_px"])
                if ex_px > 0 and en_px > 0:
                    pts = (en_px - ex_px) if live_pos["entry_side"] == -1 else (ex_px - en_px)
                    pnl_rs = round(pts * live_pos["qty"], 2)
                else:
                    pnl_rs = 0.0
                if log_order_fn:
                    log_order_fn(live_pos["exit_act"], live_pos["opt_sym"], live_pos["qty"], str(oid), ex_px, f"VWAP_CVD_B1M_{live_pos['mode'].upper()}_EXIT", "LIVE", pnl_rs)
                _record_ledger_safe(
                    date=day,
                    strategy_id="vwap_cvd_b1m",
                    mode="LIVE",
                    symbol="NIFTY",
                    side=str(live_pos.get("opt_type") or ""),
                    option=str(live_pos["opt_sym"]),
                    entry_time=str(live_pos.get("entry_et") or ""),
                    exit_time=hm,
                    entry_price=en_px,
                    exit_price=ex_px,
                    exit_reason=f"VWAP_CVD_B1M_{live_pos['mode'].upper()}_EXIT",
                    pnl_points=(en_px - ex_px) if live_pos["entry_side"] == -1 else (ex_px - en_px),
                    option_entry_price=en_px,
                    option_exit_price=ex_px,
                    option_pnl_points=(en_px - ex_px) if live_pos["entry_side"] == -1 else (ex_px - en_px),
                    qty=int(live_pos["qty"]),
                    pnl_rupees=pnl_rs,
                )
                if notify_fn:
                    notify_fn(f"[LIVE][VWAP_CVD_B1M] {live_pos['exit_act']} {live_pos['opt_sym']} @{ex_px:.1f} | PnL=Rs {pnl_rs:+.0f}")
                live_pos = None

            # Always record paper + shadow E3/E4 trade ledger
            added = _append_trades_dedup(closed_tr)
            if not added.empty:
                for _, r in added.iterrows():
                    opt_type = "CE" if str(r["side"]).upper() in ("CE", "CALL", "LONG") else "PE"
                    _record_ledger_safe(
                        date=str(r["date"]),
                        strategy_id="vwap_cvd_b1m",
                        mode="PAPER",
                        symbol="NIFTY",
                        side=opt_type,
                        option=f"NIFTY {r['spot_strike']} {opt_type} (ATM)",
                        entry_time=str(r["entry_time"]),
                        exit_time=str(r["exit_time"]),
                        entry_price=float(r["entry_px"]),
                        exit_price=float(r["exit_px"]),
                        exit_reason=str(r["reason"]),
                        pnl_points=float(r["idx_pts"]),
                        qty=int(qty),
                        pnl_rupees=float(r["opt_net_inr"]),
                    )
                    if notify_fn is not None:
                        notify_fn(
                            f"[PAPER][VWAP_CVD_B1M] {r['side']} {r['spot_strike']} "
                            f"{r['entry_time']}->{r['exit_time']} | E1={r['idx_pts']:+.1f}p (Rs {r['opt_net_inr']:+.0f}, {r['reason']}) | "
                            f"E3={r['e3_idx_pts']:+.1f}p ({r['e3_exit_reason']}) | "
                            f"E4={r['e4_idx_pts']:+.1f}p ({r['e4_exit_reason']})"
                        )
        except Exception as exc:
            logger.error(f"[VWAP_CVD_B1M] loop error: {exc}")

        stop_event.wait(float(poll_sec))


def _self_test() -> None:
    fp = ENGINE_DIR.parent / "captured_data" / "dhan_nifty_futures" / "1min" / "NIFTY_Dec2026_FUT_1min.csv"
    df = pd.read_csv(fp)
    d29 = df[df["Timestamp"].str.startswith("2026-12-29")].copy()
    tr, open_pos = evaluate_b1m_e1(d29, symbol="NIFTY26DECFUT")
    assert len(tr) == 2 and open_pos is None, f"Expected 2 closed trades, got {len(tr)}"
    print("[STANDALONE SELF-TEST OK — ZERO ../scripts/ IMPORTS]")
    print(tr[["side", "entry_time", "exit_time", "idx_pts", "opt_net_inr", "reason", "e3_exit_time", "e3_idx_pts", "e3_exit_reason", "e4_exit_time", "e4_idx_pts", "e4_exit_reason"]].to_string(index=False))


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        _self_test()
    else:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        run_vwap_cvd_b1m_paper_loop(threading.Event())
