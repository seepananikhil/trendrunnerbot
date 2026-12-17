#!/usr/bin/env python3
"""
Trend Catcher (VIX Runner) — Live Paper Forward Trading Engine & Replay Simulator.

Key Strategy Architecture:
- Instrument: NIFTY 50 Index (ATM Options: 1 Lot / 25 qty)
- Timeframe: 5-minute bars aggregated from live 1-min stream
- Entry Window: 09:30 to 10:30 IST (Max 1 trade / day)
- Setup:
    * 15m Opening Range (09:15 - 09:30), filter: OR Range >= 30.0 pts
    * Long: 5m Close > OR High & Close > Open & Close > VWAP
    * Short: 5m Close < OR Low & Close < Open & Close < VWAP
    * Confluence: Early (09:30-09:55) |Delta VIX| >= 2.2%, Late (10:00-10:30) |Delta VIX| >= 2.5%
- Risk & Trade Management:
    * Stop Loss: 28.0 pts (configurable via --sl / --sl-mode)
    * 3-Tier Progressive Ratchet:
        - Max Fav >= 70 pts  -> Ratchet SL to +20 pts
        - Max Fav >= 130 pts -> Ratchet SL to +60 pts
        - Max Fav >= 180 pts -> Ratchet SL to +100 pts
    * Chandelier Volatility Trail:
        - Max Fav >= 60 pts  -> Trail at Peak - (3.0 * ATR15)
    * Max Hold / Time Exit: 15:15 IST auto square-off
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List, Callable

logger = logging.getLogger(__name__)

import numpy as np
import pandas as pd

from apex_duo_rules import (
    evaluate_bo_candle,
    evaluate_slow_vix_put_candle,
    check_initial_sl,
    is_ema20_armed,
    check_ema20_cross,
    get_initial_sl_pts,
    get_vix_trap_sl_dist,
    is_high_conviction_sizing,
    compute_auto_scaled_lots,
    is_vix_crush_regime,
    REENTRY_CUTOFF_TIME,
    TREND_RUNNER_START_TIME,
)

try:
    from telegram_notifier import notify_trade_entry, notify_trade_exit
except ImportError:
    notify_trade_entry = notify_trade_exit = None

IST = timezone(timedelta(hours=5, minutes=30))
_EXT_ROOT = os.environ.get("APEX_ROOT_DIR", "").strip()
if _EXT_ROOT:
    ROOT = Path(_EXT_ROOT).resolve()
    LIVE_DIR = ROOT / "captured_data" / "live"
    CAPTURED_DIR = ROOT / "captured_data"
    PERF_DIR = ROOT / "performance"
else:
    ROOT = Path(__file__).resolve().parent
    LIVE_DIR = ROOT / "data" / "live"
    CAPTURED_DIR = ROOT / "data"
    PERF_DIR = ROOT / "data" / "performance"
LIVE_DIR.mkdir(parents=True, exist_ok=True)
PERF_DIR.mkdir(parents=True, exist_ok=True)
PAPER_LOG_CSV = PERF_DIR / "trend_runner_trades.csv"
LIVE_PAPER_CSV = LIVE_DIR / "trend_runner_live.csv"
SIGNALS_LOG_CSV = PERF_DIR / "trend_runner_signals.csv"
LIVE_SIGNALS_CSV = LIVE_DIR / "trend_runner_live_signals.csv"

LOT_SIZE = 25  # Nifty standard lot size


_VIX_DAILY_CACHE: Dict[str, tuple[float, float]] = {}


def get_vix_level_and_sma20(date_str: str) -> tuple[float, float]:
    """Return (vix_level, prior_20d_sma) for date_str using live quotes cache or daily VIX CSVs."""
    if date_str in _VIX_DAILY_CACHE:
        return _VIX_DAILY_CACHE[date_str]

    vix_lvl = 0.0
    vix_sma20 = 0.0

    # Check today's live quotes cache for current VIX level
    quotes_file = LIVE_DIR / f"quotes_{date_str}.json"
    if quotes_file.exists():
        try:
            qdata = json.loads(quotes_file.read_text(encoding="utf-8"))
            vnode = qdata.get("vix") or {}
            vix_lvl = float(vnode.get("ltp") or vnode.get("last_price") or vnode.get("close") or 0.0)
        except Exception:
            pass

    for fname in ("india_vix_daily.csv", "india_vix_10y.csv"):
        vix_csv = CAPTURED_DIR / fname
        if vix_csv.exists():
            try:
                vdf = pd.read_csv(vix_csv)
                vdf["date_str"] = vdf["date"].astype(str)
                vdf = vdf.sort_values("date_str")
                prior = vdf[vdf["date_str"] < date_str]
                if len(prior) >= 20:
                    vix_sma20 = float(prior["close"].tail(20).mean())
                if vix_lvl <= 0.0:
                    today_sub = vdf[vdf["date_str"] == date_str]
                    if not today_sub.empty:
                        vix_lvl = float(today_sub.iloc[-1]["close"])
                if vix_sma20 > 0.0:
                    break
            except Exception:
                pass

    res = (vix_lvl, vix_sma20)
    if vix_lvl > 0.0 and vix_sma20 > 0.0:
        _VIX_DAILY_CACHE[date_str] = res
    return res


def _lookup_vix_csv(date_str: str) -> Optional[float]:
    for fname in ("india_vix_daily.csv", "india_vix_10y.csv"):
        vix_csv = CAPTURED_DIR / fname
        if vix_csv.exists():
            try:
                vdf = pd.read_csv(vix_csv)
                vdf["date_str"] = vdf["date"].astype(str)
                sub = vdf[vdf["date_str"] == date_str]
                if not sub.empty:
                    val = sub.iloc[-1].get("vix_change_pct")
                    if pd.notna(val):
                        return float(val)
            except Exception:
                pass
    return None


def get_vix_change_pct(date_str: str) -> float:
    """Fetch daily VIX change % from Kotak Neo live quotes, today's quote cache, or historical CSV."""
    today_now = datetime.now().strftime("%Y-%m-%d")

    # If asking for a past date, check captured VIX CSVs first
    if date_str != today_now:
        cached_vix = _lookup_vix_csv(date_str)
        if cached_vix is not None:
            return cached_vix

    # 1. Try checking today's live quotes cache
    quotes_file = LIVE_DIR / f"quotes_{date_str}.json"
    if quotes_file.exists():
        try:
            qdata = json.loads(quotes_file.read_text(encoding="utf-8"))
            if "vix" in qdata:
                chp = float(qdata["vix"].get("per_change") or 0.0)
                if chp != 0.0:
                    return chp
        except Exception:
            pass

    # 2. Try querying Kotak Neo directly (for live trading today)
    if date_str == today_now:
        try:
            from broker_kotak import get_kotak_client
            client = get_kotak_client()
            if client:
                res = client.quotes([{"instrument_token": "INDIA VIX", "exchange_segment": "nse_cm"}])
                if isinstance(res, list) and res:
                    item = res[0]
                    chp = float(item.get("per_change") or 0.0)
                    return chp
        except Exception:
            pass

    # 3. Fallback to captured VIX CSVs
    cached_vix = _lookup_vix_csv(date_str)
    if cached_vix is not None:
        return cached_vix

    return 0.0


def compute_indicators(df1m: pd.DataFrame) -> tuple[pd.DataFrame, float, float, float]:
    """Resample 1-minute bars into 5-minute bars, calculate VWAP, 15m ATR, and 15m OR."""
    df1 = df1m.copy()
    if not pd.api.types.is_datetime64_any_dtype(df1["timestamp"]):
        df1["timestamp"] = pd.to_datetime(df1["timestamp"])
    df1.sort_values("timestamp", inplace=True)
    df1.set_index("timestamp", inplace=True)

    # 5m Resample
    df5 = df1.resample("5min").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum"
    }).dropna().reset_index()

    df5["time_str"] = df5["timestamp"].dt.strftime("%H:%M")
    df5["date_str"] = df5["timestamp"].dt.strftime("%Y-%m-%d")

    # 15m Resample for ATR
    df15 = df1.resample("15min").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
    }).dropna().reset_index()

    df15["tr"] = np.maximum(
        df15["high"] - df15["low"],
        np.maximum(
            abs(df15["high"] - df15["close"].shift(1)),
            abs(df15["low"] - df15["close"].shift(1))
        )
    )
    df15["atr14"] = df15["tr"].rolling(14, min_periods=1).mean()
    df15["avail_ts"] = df15["timestamp"] + pd.to_timedelta(15, unit="m")

    # Merge 15m ATR to 5m bars
    df15_ready = df15[["avail_ts", "atr14"]].dropna()
    if not df15_ready.empty:
        df5 = pd.merge_asof(df5, df15_ready, left_on="timestamp", right_on="avail_ts", direction="backward")
    else:
        df5["atr14"] = 30.0
    df5["atr14"] = df5["atr14"].fillna(30.0)

    # VWAP
    tp = (df5["high"] + df5["low"] + df5["close"]) / 3.0
    pv = tp * df5["volume"]
    cum_pv = pv.cumsum()
    cum_vol = df5["volume"].cumsum()
    df5["vwap"] = np.where(cum_vol > 0, cum_pv / cum_vol, tp.expanding().mean())

    # Opening Range (09:15 to 09:30)
    or_bars = df5[(df5["time_str"] >= "09:15") & (df5["time_str"] <= "09:30")]
    if not or_bars.empty:
        or_high = float(or_bars["high"].max())
        or_low = float(or_bars["low"].min())
        or_range = or_high - or_low
    else:
        or_high, or_low, or_range = 0.0, 0.0, 0.0

    return df5, or_high, or_low, or_range


class TrendRunnerPaperEngine:
    def __init__(
        self,
        symbol: str = "NIFTY",
        sl_points: float = 30.0,
        reentry_sl_points: float = 30.0,
        sl_mode: str = "fixed",
        lots: int = 1,
        sizing_mode: str = "dynamic",
        pyramid: bool = False,
        reentry: bool = False,
        max_trades_per_day: int = 2,
        vix_th: float = 1.8,
        vix_call_th: Optional[float] = None,
        vix_put_th: Optional[float] = 0.0,
        target_pts: Optional[float] = None,
        be_trigger: Optional[float] = None,
        be_lock: float = 10.0,
        r1_trigger: float = 70.0,
        r1_lock: float = 20.0,
        r2_trigger: float = 110.0,
        r2_lock: float = 50.0,
        r3_trigger: float = 180.0,
        r3_lock: float = 110.0,
        r4_trigger: Optional[float] = 230.0,
        r4_lock: float = 165.0,
        r5_trigger: Optional[float] = 280.0,
        r5_lock: float = 220.0,
        r6_trigger: Optional[float] = 330.0,
        r6_lock: float = 270.0,
        williams_fallback: bool = False,
        strike_mode: str = "itm150",
        reentry_be_trigger: Optional[float] = None,
        reentry_be_lock: float = 5.0,
        reentry_req_color: bool = False,
        body_conviction_th: float = 0.80,
        body_standard_th: float = 0.70,
        reentry_cooloff_bars: int = 30,
        call_cutoff_time: str = "10:45",
        allow_call_reentry: bool = True,
        entry_gate_fn: Optional[Callable[[str, str, str], bool]] = None,
        exit_gate_fn: Optional[Callable[[str, str, str, float, float], bool]] = None,
        dual_follow_fn: Optional[Callable[[str, str], Optional[str]]] = None,
        on_entry_fn: Optional[Callable[[dict], None]] = None,
        on_exit_fn: Optional[Callable[[dict, dict], None]] = None,
        live_trading: bool = False,
        track_paper_variants: bool = False,
        **kwargs,
    ) -> None:
        self.entry_gate_fn = entry_gate_fn
        self.exit_gate_fn = exit_gate_fn
        self.dual_follow_fn = dual_follow_fn
        self.on_entry_fn = on_entry_fn
        self.on_exit_fn = on_exit_fn
        self.live_trading = live_trading
        self.track_paper_variants = bool(track_paper_variants)
        # Set True only by the live execution loop (main.py) so replay/backtest
        # runs never pollute the per-strategy Paper/Live performance ledger.
        self.record_ledger = False
        self.last_completed_5m_time: Optional[str] = None
        self.last_completed_5m_close: Optional[float] = None
        self.last_completed_5m_ema20: Optional[float] = None
        self.last_1m_close: Optional[float] = None
        self.last_1m_ema200: Optional[float] = None
        self.bar_1m_ema_map: Dict[str, Tuple[float, float]] = {}
        self.sl_points = sl_points
        self.reentry_sl_points = reentry_sl_points
        self.reentry_be_trigger = reentry_be_trigger
        self.reentry_be_lock = reentry_be_lock
        self.reentry_req_color = reentry_req_color
        self.body_conviction_th = body_conviction_th
        self.body_standard_th = body_standard_th
        self.reentry_cooloff_bars = reentry_cooloff_bars
        self.call_cutoff_time = call_cutoff_time
        self.allow_call_reentry = allow_call_reentry
        self.symbol = symbol.upper()
        self.lot_size = 20 if self.symbol == "SENSEX" else 65
        self.sl_points = sl_points
        self.reentry_sl_points = reentry_sl_points
        self.reentry_be_trigger = reentry_be_trigger
        self.reentry_be_lock = reentry_be_lock
        self.reentry_req_color = reentry_req_color
        self.body_conviction_th = body_conviction_th
        self.body_standard_th = body_standard_th
        self.reentry_cooloff_bars = reentry_cooloff_bars
        self.call_cutoff_time = call_cutoff_time
        self.allow_call_reentry = allow_call_reentry
        self.sl_mode = sl_mode
        self.lots = lots
        self.sizing_mode = sizing_mode
        self.pyramid = False  # Pyramiding permanently disabled
        self.reentry = reentry
        self.max_trades_per_day = max_trades_per_day if reentry else 1
        self.vix_th = vix_th
        self.vix_call_th = vix_call_th if vix_call_th is not None else vix_th
        self.vix_put_th = vix_put_th if vix_put_th is not None else 0.0
        self.target_pts = target_pts
        self.be_trigger = be_trigger
        self.be_lock = be_lock
        self.r1_trigger = r1_trigger
        self.r1_lock = r1_lock
        self.r2_trigger = r2_trigger
        self.r2_lock = r2_lock
        self.r3_trigger = r3_trigger
        self.r3_lock = r3_lock
        self.r4_trigger = r4_trigger
        self.r4_lock = r4_lock
        self.r5_trigger = r5_trigger
        self.r5_lock = r5_lock
        self.r6_trigger = r6_trigger
        self.r6_lock = r6_lock
        self.williams_fallback = williams_fallback
        self.strike_mode = strike_mode
        self.log_trades: bool = kwargs.get("log_trades", True)
        self.notify_telegram: bool = kwargs.get("notify_telegram", False)
        self.fetch_live_quotes: bool = kwargs.get("fetch_live_quotes", True)
        cfg_setups = {}
        cfg_path = ROOT / "master_portfolio_config.json"
        if cfg_path.exists():
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    cfg_data = json.load(f)
                    cfg_setups = cfg_data.get("setups", {})
                    # Also read root config keys if present
                    for k in ("trailing_mode", "sensex_trailing_mode", "nifty_trailing_mode"):
                        if k in cfg_data:
                            cfg_setups[k] = cfg_data[k]
            except Exception:
                pass

        self.enable_trend_runner: bool = kwargs.get("enable_trend_runner", cfg_setups.get("trend_runner", True))
        self.enable_vix_trap: bool = kwargs.get("enable_vix_trap", cfg_setups.get("vix_trap", True))
        if "williams_fallback" not in kwargs and "williams_fractal" in cfg_setups:
            self.williams_fallback = bool(cfg_setups["williams_fractal"])

        # Trailing mode: "ema20_5m" (Model D locked) or "spot_ratchet"
        default_trailing = cfg_setups.get("sensex_trailing_mode" if self.symbol == "SENSEX" else "nifty_trailing_mode",
                                          cfg_setups.get("trailing_mode", "ema20_5m"))
        self.trailing_mode: str = str(kwargs.get("trailing_mode", default_trailing)).lower()
        self.current_5m_bar: Optional[Dict[str, Any]] = None
        self.ema20_5m: Optional[float] = None
        self.ema200_1m: Optional[float] = None
        self.last_day_processed: str = ""

        # Static SL from Single Source of Truth (apex_duo_rules)
        self.sl_points = get_initial_sl_pts(self.symbol)
        self.reentry_sl_points = get_initial_sl_pts(self.symbol)

        if self.symbol == "SENSEX":
            if r1_trigger == 70.0:
                self.r1_trigger = 240.0
                self.r1_lock = 80.0
                self.r2_trigger = 340.0
                self.r2_lock = 180.0
                self.r3_trigger = 480.0
                self.r3_lock = 280.0
                self.r4_trigger = 650.0
                self.r4_lock = 420.0
                self.r5_trigger = 850.0
                self.r5_lock = 600.0
                self.r6_trigger = 1100.0
                self.r6_lock = 850.0
            if call_cutoff_time == "10:45":
                self.call_cutoff_time = "10:45"

        self.active_position: Optional[Dict[str, Any]] = None
        self.trades_today: int = 0
        self.last_trade_sig: str = ""
        self.last_trade_exit_reason: str = ""
        self.last_trade_max_fav: float = 0.0
        self.last_trade_sl: float = 0.0
        self.last_trade_pnl: float = 0.0
        self.last_candle_time: str = ""
        self.current_day_str: str = ""
        self.rolling_day_high: float = 0.0
        self.rolling_day_low: float = 999999.0
        self.midday_high: float = 0.0
        self.midday_low: float = 999999.0
        self.dyn_or_high: float = 0.0
        self.dyn_or_low: float = 999999.0
        self.bars_since_last_exit: int = 999
        self.slow_vix_put_done: bool = False
        self.has_tested_or_high: bool = False
        self.has_tested_or_low: bool = False

    def evaluate_bar(
        self,
        bar: pd.Series,
        or_high: float,
        or_low: float,
        or_range: float,
        vix_chg: float,
        next_bar_open: Optional[float] = None,
        **kwargs,
    ) -> Optional[Dict[str, Any]]:
        """Evaluate a closed 1m/5m bar for entry signal or update an active position."""
        t_str = str(bar["time_str"])
        c = float(bar["close"])
        o = float(bar["open"])
        h = float(bar["high"])
        l = float(bar["low"])
        candle_rng = h - l
        candle_body = abs(c - o)
        body_ratio = candle_body / candle_rng if candle_rng > 0 else 0.0
        vwap = float(bar["vwap"])
        atr = float(bar["atr14"]) if "atr14" in bar and pd.notna(bar["atr14"]) else 30.0

        # Initialize day extremes with Opening Range baseline if first bar
        if self.rolling_day_high == 0.0:
            self.rolling_day_high = or_high
        if self.rolling_day_low == 999999.0:
            self.rolling_day_low = or_low

        # Rolling day extremes prior to this bar
        prev_dh = self.rolling_day_high
        prev_dl = self.rolling_day_low

        # Update rolling day extremes for subsequent bars
        if h > self.rolling_day_high:
            self.rolling_day_high = h
        if l < self.rolling_day_low:
            self.rolling_day_low = l

        # Simple, robust Rolling Day High/Low for both Nifty and Sensex
        self.dyn_or_high = prev_dh
        self.dyn_or_low = prev_dl

        # Track whether price tested OR high / low after 09:30
        if t_str >= "09:30":
            if h >= or_high:
                self.has_tested_or_high = True
            if l <= or_low:
                self.has_tested_or_low = True

        # Update Midday Consolidation Box (09:45 to 12:00) for Williams Afternoon Fallback
        if "09:45" <= t_str <= "12:00":
            if h > self.midday_high:
                self.midday_high = h
            if l < self.midday_low:
                self.midday_low = l

        # --- Incremental 5m Bar & 20-EMA Tracker (for Model D Trailing) ---
        day_str = str(bar.get("date") or self.current_day_str)
        if day_str and day_str != self.last_day_processed:
            self.last_day_processed = day_str
            self.current_5m_bar = None
            self.ema20_5m = None
            self.slow_vix_put_done = False

        try:
            minute = int(t_str.split(":")[1])
        except Exception:
            minute = 0

        if self.current_5m_bar is None:
            self.current_5m_bar = {"open": o, "high": h, "low": l, "close": c, "start_time": t_str}
        else:
            if h > self.current_5m_bar["high"]:
                self.current_5m_bar["high"] = h
            if l < self.current_5m_bar["low"]:
                self.current_5m_bar["low"] = l
            self.current_5m_bar["close"] = c

        # Continuous 1m 200-EMA (never reset at day boundary so it carries across sessions)
        alpha_200 = 2.0 / 201.0
        if self.ema200_1m is None:
            self.ema200_1m = float(c)
        else:
            self.ema200_1m = (float(c) * alpha_200) + (self.ema200_1m * (1.0 - alpha_200))
        self.last_1m_close = float(c)
        self.last_1m_ema200 = float(self.ema200_1m)
        if t_str == "09:15":
            self.bar_1m_ema_map = {}
        self.bar_1m_ema_map[t_str] = (float(c), float(self.ema200_1m))

        is_5m_close = (minute % 5 == 4) or (t_str in ("15:15", "15:29"))
        if is_5m_close and self.current_5m_bar is not None:
            c_5m = self.current_5m_bar["close"]
            alpha = 2.0 / 21.0
            if self.ema20_5m is None:
                self.ema20_5m = c_5m
            else:
                self.ema20_5m = (c_5m * alpha) + (self.ema20_5m * (1.0 - alpha))
            self.last_completed_5m_time = t_str
            self.last_completed_5m_close = float(c_5m)
            self.last_completed_5m_ema20 = float(self.ema20_5m)

        # ----------------------------------------------------
        # 1. POSITION MANAGEMENT (If Position is Open)
        # ----------------------------------------------------
        if self.active_position is not None:
            pos = self.active_position
            sig = pos["side"]
            entry_px = pos["entry_price"]
            curr_sl = pos["current_sl"]

            # Update Peak and Favorable Excursion
            if h > pos["peak_high"]:
                pos["peak_high"] = h
            if l < pos["peak_low"]:
                pos["peak_low"] = l

            fav = (h - entry_px) if sig == "LONG" else (entry_px - l)
            if fav > pos["max_fav"]:
                pos["max_fav"] = fav

            # --- Check Exit Conditions ---
            closed = False
            exit_px = c
            exit_reason = "EOD"

            if self.trailing_mode in ("ema20_5m", "ema200_1m"):
                # MODEL D: Single Source of Truth (apex_duo_rules) — 1m 200-EMA + 10p/30p buffer
                init_sl = pos.get("initial_sl")
                if init_sl is not None and check_initial_sl(sig, h, l, float(init_sl)):
                    exit_px = float(init_sl)
                    exit_reason = "STOP_LOSS"
                    closed = True

                ema_armed = is_ema20_armed(self.symbol, pos["max_fav"])

                if not closed:
                    if self.ema200_1m is not None:
                        pos["current_sl"] = round(self.ema200_1m, 2)
                        curr_sl = pos["current_sl"]
                        crossed = check_ema20_cross(self.symbol, sig, float(c), float(self.ema200_1m))
                        if ema_armed and crossed:
                            can_exit = True
                            if self.exit_gate_fn is not None:
                                try:
                                    can_exit = bool(self.exit_gate_fn(self.symbol, sig, t_str, float(c), float(self.ema200_1m)))
                                except Exception as exc:
                                    logger.warning(f"Error in exit_gate_fn: {exc}")
                                    can_exit = True
                            if can_exit:
                                pos.pop("pending_5m_cross", None)
                                exit_px = c
                                exit_reason = "EMA20_CROSS"
                                closed = True
                            else:
                                pos["pending_5m_cross"] = (t_str, float(c), float(self.ema200_1m))
                                logger.info(f"[{self.symbol}] 1m 200-EMA cross detected @ {c:.2f} but partner index has NOT crossed yet. Holding trade under Dual-Cross Confluence.")
                        else:
                            pos.pop("pending_5m_cross", None)

                # Market Close / Time Exit at 15:15 IST
                if not closed and t_str >= "15:15":
                    exit_px = c
                    exit_reason = "EOD_RUNNER_1515"
                    closed = True
                    exit_reason = "EOD_RUNNER_1515"
                    closed = True

            else:
                # 1. Hit Stop Loss / Ratchet Lock
                if sig == "LONG" and l <= curr_sl:
                    exit_px = curr_sl
                    exit_reason = "RATCHET_LOCK" if curr_sl > entry_px else "STOP_LOSS"
                    closed = True
                elif sig == "SHORT" and h >= curr_sl:
                    exit_px = curr_sl
                    exit_reason = "RATCHET_LOCK" if curr_sl < entry_px else "STOP_LOSS"
                    closed = True

                # 2. Hit Max Target (if configured)
                if not closed and self.target_pts is not None:
                    if sig == "LONG" and h >= entry_px + self.target_pts:
                        exit_px = entry_px + self.target_pts
                        exit_reason = "TARGET_REACHED"
                        closed = True
                    elif sig == "SHORT" and l <= entry_px - self.target_pts:
                        exit_px = entry_px - self.target_pts
                        exit_reason = "TARGET_REACHED"
                        closed = True

                # 3. Market Close / Time Exit at 15:15 IST
                if not closed and t_str >= "15:15":
                    exit_px = c
                    exit_reason = "EOD_RUNNER_1515"
                    closed = True

            if closed:
                pnl_pts = (exit_px - entry_px) if sig == "LONG" else (entry_px - exit_px)
                base_lots = pos.get("base_lots", self.lots)
                pyr_pnl_pts = 0.0
                if pos.get("pyramided"):
                    pyr_e = pos["pyramid_entry_px"]
                    pyr_sl = pos.get("pyramid_sl", pyr_e)
                    pyr_exit = pyr_sl if (sig == "LONG" and exit_px <= pyr_sl) or (sig == "SHORT" and exit_px >= pyr_sl) else exit_px
                    pyr_pnl_pts = (pyr_exit - pyr_e) if sig == "LONG" else (pyr_e - pyr_exit)
                
                total_lots = base_lots + (1 if pos.get("pyramided") else 0)
                weighted_pnl_pts = (pnl_pts * base_lots) + (pyr_pnl_pts * 1)
                futures_pnl_rs = weighted_pnl_pts * self.lot_size

                opt_symbol = pos.get("option_symbol", "")
                opt_entry_px = float(pos.get("option_entry_price") or 0.0)
                opt_exit_px = 0.0
                strike = pos.get("strike", 0)
                opt_type = pos.get("opt_type", "CE")

                if strike > 0:
                    try:
                        is_replay_exit = False
                        try:
                            bar_day = str(day_str or self.current_day_str or "").strip()
                            if bar_day and ":" in t_str:
                                bar_dt = datetime.strptime(f"{bar_day} {t_str}", "%Y-%m-%d %H:%M")
                                now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
                                if (now_ist - bar_dt).total_seconds() > 150:
                                    is_replay_exit = True
                        except Exception:
                            pass
                        if is_replay_exit:
                            from option_pricing import get_historical_option_price
                            h_sym, h_px = get_historical_option_price(self.symbol, strike, opt_type, str(day_str or self.current_day_str), t_str)
                            if h_px > 0:
                                opt_exit_px = h_px
                            if h_sym and (not opt_symbol or "(" in opt_symbol):
                                opt_symbol = h_sym
                        else:
                            from option_pricing import get_live_option_ltp
                            q = get_live_option_ltp(self.symbol, strike, opt_type)
                            if q and q.get("ltp"):
                                opt_exit_px = float(q.get("bid") or q.get("ltp") or 0.0)
                                if not opt_symbol:
                                    opt_symbol = q.get("symbol", "")
                    except Exception as exc:
                        print(f"  [Warning] Live option exit quote fetch failed: {exc}")

                if opt_entry_px > 0 and opt_exit_px > 0:
                    opt_pnl_pts = round(opt_exit_px - opt_entry_px, 2)
                    opt_pnl_rs = round(opt_pnl_pts * total_lots * self.lot_size, 2)
                else:
                    # Do NOT fabricate synthetic option prices if real option quotes were not captured
                    opt_pnl_pts = None
                    opt_pnl_rs = None
                    opt_entry_px = None
                    opt_exit_px = None

                paper_variants = self._finalize_paper_variants(
                    pos=pos,
                    entry_px=entry_px,
                    exit_px=exit_px,
                    pnl_pts=pnl_pts,
                    futures_pnl_rs=futures_pnl_rs,
                    total_lots=total_lots,
                    primary_strike=strike,
                    primary_exit_px=opt_exit_px,
                    exit_time=t_str,
                )

                diff_rs = round(futures_pnl_rs - (opt_pnl_rs if opt_pnl_rs is not None else futures_pnl_rs), 2)

                trade_result = {
                    "date": self.current_day_str,
                    "trade_num": pos.get("trade_num", 1),
                    "stage": pos.get("stage", "STAGE1_MORNING"),
                    "side": pos["side"],
                    "option": pos["option"],
                    "option_symbol": opt_symbol,
                    "option_entry_price": opt_entry_px,
                    "option_exit_price": opt_exit_px,
                    "option_pnl_points": opt_pnl_pts,
                    "option_pnl_rupees": opt_pnl_rs,
                    "entry_time": pos["entry_time"],
                    "entry_price": round(entry_px, 2),
                    "exit_time": t_str,
                    "exit_price": round(exit_px, 2),
                    "initial_sl": round(pos["initial_sl"], 2),
                    "final_sl": round(curr_sl, 2),
                    "pnl_points": round(pnl_pts, 2),
                    "pnl_rupees": opt_pnl_rs if opt_pnl_rs is not None else futures_pnl_rs,
                    "futures_pnl_rupees": round(futures_pnl_rs, 2),
                    "diff_rupees": round(diff_rs, 2),
                    "max_fav": round(pos["max_fav"], 2),
                    "rr": round(weighted_pnl_pts / (base_lots * pos["sl_pts"]), 2),
                    "exit_reason": exit_reason,
                    "vix_chg": round(vix_chg, 2),
                    "base_lots": base_lots,
                    "is_a_plus": bool(pos.get("is_a_plus", False)),
                    "pyramided": pos.get("pyramided", False),
                    "total_lots": total_lots,
                    "weighted_pnl_points": round(weighted_pnl_pts, 2),
                    "paper_variants": paper_variants,
                }

                self.last_trade_sig = sig
                self.last_trade_exit_reason = exit_reason
                self.last_trade_max_fav = pos.get("max_fav", 0.0)
                self.last_trade_sl = pos.get("initial_sl", curr_sl)
                self.last_trade_pnl = pnl_pts
                self.bars_since_last_exit = 0
                if self.log_trades:
                    self._print_exit(trade_result)
                    self._log_trade(trade_result)
                is_replay_exit = False
                try:
                    bar_day = str(day_str or self.current_day_str or "").strip()
                    if bar_day and ":" in t_str:
                        bar_dt = datetime.strptime(f"{bar_day} {t_str}", "%Y-%m-%d %H:%M")
                        now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
                        if (now_ist - bar_dt).total_seconds() > 150:
                            is_replay_exit = True
                except Exception:
                    pass
                if self.notify_telegram and notify_trade_exit and (not is_replay_exit):
                    try:
                        notify_trade_exit(
                            symbol=self.symbol,
                            side=trade_result["side"],
                            option_str=trade_result["option"],
                            pnl_pts=trade_result["pnl_points"],
                            option_pnl_pts=trade_result["option_pnl_points"],
                            pnl_rupees=trade_result["pnl_rupees"],
                            exit_reason=trade_result["exit_reason"],
                            exit_price=trade_result["exit_price"],
                            exit_time=trade_result["exit_time"],
                            total_lots=trade_result["total_lots"],
                            qty=trade_result["total_lots"] * self.lot_size,
                        )
                    except Exception:
                        pass
                if self.on_exit_fn:
                    try:
                        self.on_exit_fn(pos, trade_result)
                    except Exception as exc:
                        print(f"  [Warning] on_exit_fn failed: {exc}")
                self.active_position = None
                self.trades_today += 1
                return trade_result

            return None

        # Position is currently None -> increment cool-off counter
        self.bars_since_last_exit += 1

        # ----------------------------------------------------
        # 2. ENTRY SIGNAL EVALUATION
        # ----------------------------------------------------
        if self.trades_today >= self.max_trades_per_day:
            return None

        # VIX-Crush Guard: sit silent when India VIX > 15.0 and falling below its 20-day SMA
        vix_lvl = float(kwargs.get("vix_level") or 0.0)
        vix_sma20 = float(kwargs.get("vix_sma20") or 0.0)
        if vix_lvl <= 0.0 or vix_sma20 <= 0.0:
            c_lvl, c_sma = get_vix_level_and_sma20(day_str)
            if vix_lvl <= 0.0:
                vix_lvl = c_lvl
            if vix_sma20 <= 0.0:
                vix_sma20 = c_sma
        in_vix_crush = is_vix_crush_regime(vix_lvl, vix_sma20)

        trade_num = self.trades_today + 1
        sig = None
        stage_name = "MORNING_TREND"

        if trade_num == 1:
            # Midday Chop Blackout (11:00–11:59) and VIX-Crush Guard apply to standard T1/VIX-Trap setups
            if (not in_vix_crush) and not ("11:00" <= t_str < "12:00"):
                # --- SETUP 1: Trend Runner ORB Breakout (T1 Priority) ---
                if self.enable_trend_runner and (TREND_RUNNER_START_TIME <= t_str <= "13:00"):
                    if or_range >= 30.0:
                        bo_side = evaluate_bo_candle(
                            self.symbol, o, h, l, c, vix_chg, t_str, self.dyn_or_high, self.dyn_or_low, vwap=vwap, trade_num=1
                        )
                        if bo_side == "CALL":
                            sig = "LONG"
                            stage_name = "STAGE1_TREND"
                        elif bo_side == "PUT":
                            sig = "SHORT"
                            stage_name = "STAGE1_TREND"

                # --- SETUP 2: VIX Trap (if Trend Runner hasn't fired; max 1 setup/day when max_trades_per_day=1) ---
                if sig is None and self.enable_vix_trap and ("09:30" <= t_str <= REENTRY_CUTOFF_TIME):
                    if (vix_chg >= 2.0) and self.has_tested_or_high and (c < o) and (c < vwap) and (c < or_high):
                        sig = "SHORT"
                        stage_name = "VIX_TRAP"
                    elif (vix_chg <= -2.0) and self.has_tested_or_low and (c > o) and (c > vwap) and (c > or_low):
                        sig = "LONG"
                        stage_name = "VIX_TRAP"

            # --- SETUP 3: Slow-VIX PUT (10:15–12:30, allowed even during 11:00–11:59 & VIX-Crush days) ---
            if sig is None and self.enable_trend_runner and (not self.slow_vix_put_done):
                sv_side = evaluate_slow_vix_put_candle(
                    self.symbol, o, h, l, c, vix_chg, t_str, self.dyn_or_low, vwap, self.last_1m_ema200
                )
                if sv_side == "PUT":
                    sig = "SHORT"
                    stage_name = "SLOW_VIX_PUT"

            # --- SETUP 4: Simultaneous Dual-Confluence Follow (enter when partner confirms our armed setup) ---
            if sig is None and self.dual_follow_fn is not None and (not in_vix_crush) and not ("11:00" <= t_str < "12:00"):
                try:
                    follow_sig = self.dual_follow_fn(self.symbol, t_str)
                    if follow_sig in ("LONG", "SHORT"):
                        sig = follow_sig
                        stage_name = "STAGE1_TREND"
                except Exception:
                    pass

        elif trade_num == 2 and self.reentry:
            if in_vix_crush:
                return None
            # --- SETUP 2: VIX Trap Reverse-After-TR-SL (only if Trade 1 stopped out) ---
            if self.enable_vix_trap and self.last_trade_pnl < 0 and ("09:30" <= t_str <= REENTRY_CUTOFF_TIME):
                if (vix_chg >= 2.0) and self.has_tested_or_high and (c < o) and (c < vwap) and (c < or_high):
                    sig = "SHORT"
                    stage_name = "VIX_TRAP"
                elif (vix_chg <= -2.0) and self.has_tested_or_low and (c > o) and (c > vwap) and (c > or_low):
                    sig = "LONG"
                    stage_name = "VIX_TRAP"

            if sig is None:
                # 1. Strict Cool-off Gate: Must wait at least reentry_cooloff_bars (30 min) after Trade 1 exit
                # Prevents immediate revenge entries (e.g. 2 min after stop out)
                if self.bars_since_last_exit < self.reentry_cooloff_bars:
                    return None

            # 2. Matured Trend Protection Gate:
            # If Trade 1 secured >= +60 pts (Tier 2+ Ratchet lock, excursion >= 130 pts), the daily trend
            # is already matured/exhausted. Re-entering after a >= +60 pt win yields 0% win rate.
            # Blocking Trade 2 here locks in the day's profit and saves -180 pts.
            if self.last_trade_pnl >= 60.0:
                return None

            # 3. Symmetric Re-entry Gate:
            # Window: 12:00 to REENTRY_CUTOFF_TIME (13:30 IST) (Trade 2 allowed ONLY AFTER 12:00 PM to bypass morning revenge & lunch chop)
            # Both CALL and PUT re-entries are enabled symmetrically with 30-min cool-off and Day High/Low expansion.
            if "12:00" <= t_str <= REENTRY_CUTOFF_TIME:
                # Dynamic Expansion Re-entry (Breakout continuation after 30-min cool-off)
                candle_rng = h - l
                candle_body = abs(c - o)
                body_ratio = candle_body / candle_rng if candle_rng > 0 else 0.0
                upper_wick_pct = (h - max(o, c)) / candle_rng if candle_rng > 0 else 0.0
                lower_wick_pct = (min(o, c) - l) / candle_rng if candle_rng > 0 else 0.0

                wick_noise_tol = 15.0 if self.symbol == "SENSEX" else 4.0
                upper_wick_pts = h - max(o, c)
                lower_wick_pts = min(o, c) - l
                long_reentry_conv = (upper_wick_pct <= 0.30) or (upper_wick_pts <= wick_noise_tol)
                short_reentry_conv = (lower_wick_pct <= 0.30) or (lower_wick_pts <= wick_noise_tol)

                if body_ratio >= 0.70 and self.last_trade_sig:
                    if self.last_trade_sig == "LONG" and self.allow_call_reentry and c >= prev_dh and c > o and c > vwap and long_reentry_conv:
                        sig = "LONG"
                        stage_name = "REENTRY_EXPANSION"
                    elif self.last_trade_sig == "SHORT" and c <= prev_dl and c < o and c < vwap and short_reentry_conv:
                        sig = "SHORT"
                        stage_name = "REENTRY_EXPANSION"

        if sig in ("LONG", "SHORT"):
            if self.entry_gate_fn is not None and not self.entry_gate_fn(self.symbol, sig, t_str):
                return None
            entry_px = next_bar_open if next_bar_open is not None else c
            is_sx = (self.symbol == "SENSEX")

            if stage_name == "VIX_TRAP":
                sl_dist = get_vix_trap_sl_dist(self.symbol, sig, entry_px, self.rolling_day_low, self.rolling_day_high)
                sl_px = (entry_px - sl_dist) if sig == "LONG" else (entry_px + sl_dist)
                effective_sl_pts = sl_dist
            else:
                sl_floor = 100.0 if is_sx else 35.0
                sl_cap = 220.0 if is_sx else 65.0
                sl_buffer = 15.0 if is_sx else 5.0

                if self.sl_mode in ("swing", "adaptive", "adaptive_swing"):
                    if sig == "LONG":
                        swing_ref = self.rolling_day_low if self.rolling_day_low < 900000 else entry_px - sl_floor
                        sl_dist = max(sl_floor, min(sl_cap, entry_px - swing_ref + sl_buffer))
                        sl_px = entry_px - sl_dist
                    else:
                        swing_ref = self.rolling_day_high if self.rolling_day_high > 0 else entry_px + sl_floor
                        sl_dist = max(sl_floor, min(sl_cap, swing_ref - entry_px + sl_buffer))
                        sl_px = entry_px + sl_dist
                    effective_sl_pts = sl_dist
                else:
                    dyn_sl = get_initial_sl_pts(self.symbol, entry_px)
                    cfg_sl = self.sl_points if trade_num == 1 else self.reentry_sl_points
                    effective_sl_pts = max(float(cfg_sl), dyn_sl)
                    sl_px = entry_px - effective_sl_pts if sig == "LONG" else entry_px + effective_sl_pts
            opt_type = "CE" if sig == "LONG" else "PE"

            # Strike Selection: ATM, ITM-<offset>, or OTM+<offset> (up to 500)
            mode_str = str(self.strike_mode or "itm150").strip().lower()
            digits = "".join(ch for ch in mode_str if ch.isdigit())
            step_val = 100.0 if self.symbol == "SENSEX" else 50.0
            if mode_str.startswith("otm"):
                otm_offset = min(500, max(0, int(digits))) if digits else int(step_val)
                raw_strike = (entry_px + otm_offset) if sig == "LONG" else (entry_px - otm_offset)
                strike = int(round(raw_strike / step_val) * step_val)
                opt_str = f"{self.symbol} {strike} {opt_type} (OTM+{otm_offset})" if otm_offset > 0 else f"{self.symbol} {strike} {opt_type} (ATM)"
            elif mode_str.startswith("itm"):
                itm_offset = min(500, max(0, int(digits))) if digits else 150
                if itm_offset > 0:
                    raw_strike = (entry_px - itm_offset) if sig == "LONG" else (entry_px + itm_offset)
                    strike = int(round(raw_strike / step_val) * step_val)
                    opt_str = f"{self.symbol} {strike} {opt_type} (ITM-{itm_offset})"
                else:
                    strike = int(round(entry_px / step_val) * step_val)
                    opt_str = f"{self.symbol} {strike} {opt_type} (ATM)"
            else:
                strike = int(round(entry_px / step_val) * step_val)
                opt_str = f"{self.symbol} {strike} {opt_type} (ATM)"

            # Unified Auto-Scaling (Compounding + A+ Conviction)
            final_lots, is_a_plus, scale_reason = compute_auto_scaled_lots(
                symbol=self.symbol,
                sizing_mode=self.sizing_mode,
                base_lots=self.lots,
                account_capital=float(getattr(self, "account_capital", 25000.0)),
                capital_per_lot=float(getattr(self, "capital_per_lot", 25000.0)),
                vix_chg=vix_chg,
                or_range=or_range,
                max_lots_cap=int(getattr(self, "max_lots_cap", 5)),
                spot_px=entry_px,
            )
            base_lots = final_lots
            if scale_reason:
                logger.info(f"[{self.symbol}] {scale_reason}")

            is_replay_bar = False
            try:
                bar_day = str(day_str or self.current_day_str or "").strip()
                if bar_day and ":" in t_str:
                    bar_dt = datetime.strptime(f"{bar_day} {t_str}", "%Y-%m-%d %H:%M")
                    now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
                    if (now_ist - bar_dt).total_seconds() > 150:
                        is_replay_bar = True
            except Exception:
                pass

            opt_symbol = opt_str
            opt_entry_px = 0.0
            opt_expiry = ""
            # 1. Fetch live market option quote (or historical 1m close on replay) — never fabricate synthetic prices
            try:
                from option_pricing import get_live_option_ltp, get_historical_option_price, resolve_option_symbol
                q = get_live_option_ltp(self.symbol, strike, opt_type, bypass_cache=not is_replay_bar)
                if q:
                    opt_symbol = q.get("symbol") or opt_str
                    opt_expiry = str(q.get("expiry") or "")
                    if not is_replay_bar and q.get("ltp"):
                        opt_entry_px = float(q.get("ask") or q.get("ltp") or 0.0)
                if not opt_symbol or " " in opt_symbol or "(" in opt_symbol:
                    s_info = resolve_option_symbol(self.symbol, strike, opt_type)
                    if s_info and s_info.get("symbol"):
                        opt_symbol = s_info["symbol"]
                        opt_expiry = opt_expiry or str(s_info.get("expiry") or "")
                if is_replay_bar and opt_entry_px <= 0.0:
                    h_sym, h_px = get_historical_option_price(self.symbol, strike, opt_type, str(day_str or self.current_day_str), t_str)
                    if h_px > 0:
                        opt_entry_px = h_px
                    elif q and q.get("ltp"):
                        opt_entry_px = float(q.get("ltp") or 0.0)
                    if h_sym and (not opt_symbol or "(" in opt_symbol or " " in opt_symbol):
                        opt_symbol = h_sym
            except Exception as exc:
                print(f"  [Warning] Live option quote fetch failed: {exc}")

            if opt_entry_px <= 0.0:
                print(f"  [Warning] No real option quote available for {opt_symbol}; leaving option_entry_price=0.0")

            self.active_position = {
                "trade_num": trade_num,
                "stage": stage_name,
                "side": sig,
                "option": opt_str,
                "strike": strike,
                "opt_type": opt_type,
                "option_symbol": opt_symbol,
                "option_expiry": opt_expiry,
                "option_entry_price": opt_entry_px,
                "is_replay_entry": is_replay_bar,
                "entry_time": t_str,
                "entry_price": entry_px,
                "sl_pts": effective_sl_pts,
                "initial_sl": sl_px,
                "current_sl": sl_px,
                "peak_high": entry_px,
                "peak_low": entry_px,
                "max_fav": 0.0,
                "base_lots": base_lots,
                "is_a_plus": bool(is_a_plus),
                "pyramided": False,
                "pyramid_entry_px": None,
                "paper_variants": self._snapshot_paper_variants(
                    entry_px=entry_px,
                    sig=sig,
                    opt_type=opt_type,
                    primary_strike=strike,
                    primary_symbol=opt_symbol,
                    primary_entry_px=opt_entry_px,
                    is_replay=is_replay_bar,
                    bar_day=str(day_str or self.current_day_str),
                    bar_time=t_str,
                ),
            }
            if stage_name == "SLOW_VIX_PUT":
                self.slow_vix_put_done = True

            if self.on_entry_fn:
                try:
                    self.on_entry_fn(self.active_position)
                except Exception as exc:
                    print(f"  [Warning] on_entry_fn failed: {exc}")

            if self.log_trades:
                self._print_entry(self.active_position, effective_sl_pts, or_high, or_low, or_range, vix_chg)

        return None

    def _print_entry(self, pos: dict, sl_pts: float, or_high: float, or_low: float, or_range: float, vix: float) -> None:
        lots = pos["base_lots"]
        vix_tier = "HIGH CONVICTION (2 Lots)" if lots == 2 else "STANDARD (1 Lot)"
        stage_tag = pos.get("stage", "MORNING_TREND")
        print("\n" + "=" * 70)
        print(f" [{stage_tag} TRIGGERED]  Side: {pos['side']}  Time: {pos['entry_time']}")
        print("=" * 70)
        print(f"  Underlying Spot Entry : {pos['entry_price']:.2f}")
        print(f"  Option Contract       : {pos['option']} ({lots} Lot(s) / {lots * self.lot_size} qty)")
        if pos.get("option_entry_price"):
            print(f"  Live Option Quote     : {pos.get('option_symbol')} @ Rs {pos['option_entry_price']:.2f}")
        print(f"  VIX Conviction Sizing : {vix_tier} (|Delta VIX|: {abs(vix):.2f}%)")
        print(f"  Initial Stop Loss     : {pos['initial_sl']:.2f} ({sl_pts:.1f} pts risk, max Rs {sl_pts * LOT_SIZE * lots:.0f})")
        tgt_str = f"{pos['entry_price'] + (self.target_pts if pos['side'] == 'LONG' else -self.target_pts):.2f} (+{self.target_pts} pts)" if self.target_pts is not None else "Uncapped (Pure Ride to 15:15)"
        print(f"  Target                : {tgt_str}")
        or_desc = f"Dyn OR [{self.dyn_or_low:.1f} - {self.dyn_or_high:.1f}] (Static: {or_low:.1f}-{or_high:.1f})" if (self.dyn_or_high != or_high or self.dyn_or_low != or_low) else f"OR [{or_low:.1f} - {or_high:.1f}]"
        print(f"  Confluence Check      : {or_desc} (Range: {or_range:.1f} pts) | VIX Chg: {vix:+.2f}%")
        print("=" * 70 + "\n")
        self._log_signal(pos, sl_pts, vix)
        if self.notify_telegram and notify_trade_entry and (not pos.get("is_replay_entry", False)):
            try:
                notify_trade_entry(
                    symbol=self.symbol,
                    stage=stage_tag,
                    side=pos["side"],
                    option_str=pos["option"],
                    spot_entry=pos["entry_price"],
                    sl_pts=sl_pts,
                    initial_sl=pos["initial_sl"],
                    lots=lots,
                    qty=lots * self.lot_size,
                    target_pts=self.target_pts,
                    option_symbol=pos.get("option_symbol"),
                    option_entry_price=pos.get("option_entry_price"),
                    vix_chg=vix,
                    mode="LIVE" if self.live_trading else "PAPER",
                    entry_time=pos.get("entry_time"),
                    option_expiry=pos.get("option_expiry"),
                    expiry_mode=os.getenv("EXPIRY_MODE", "WEEKLY").strip().upper() or "WEEKLY",
                )
            except Exception:
                pass

    def _log_signal(self, pos: dict, sl_pts: float, vix: float) -> None:
        signal_cols = [
            "date", "trade_num", "stage", "side", "option", "entry_time",
            "entry_price", "sl_pts", "initial_sl", "target", "vix_chg", "lots", "qty"
        ]
        target_val = (pos["entry_price"] + (self.target_pts if pos["side"] == "LONG" else -self.target_pts)) if self.target_pts is not None else "UNCAPPED"
        row_dict = {
            "date": self.current_day_str,
            "trade_num": pos.get("trade_num", 1),
            "stage": pos.get("stage", "STAGE1_MORNING"),
            "side": pos["side"],
            "option": pos["option"],
            "entry_time": pos["entry_time"],
            "entry_price": round(pos["entry_price"], 2),
            "sl_pts": round(sl_pts, 2),
            "initial_sl": round(pos["initial_sl"], 2),
            "target": target_val,
            "vix_chg": round(vix, 2),
            "lots": pos.get("base_lots", self.lots),
            "qty": pos.get("base_lots", self.lots) * self.lot_size,
        }
        for fpath in [SIGNALS_LOG_CSV, LIVE_SIGNALS_CSV]:
            exists = fpath.exists() and (fpath.stat().st_size > 0)
            if exists:
                try:
                    existing = pd.read_csv(fpath)
                    match = existing[
                        (existing["date"] == row_dict["date"])
                        & (existing["entry_time"] == row_dict["entry_time"])
                        & (existing["side"] == row_dict["side"])
                    ]
                    if not match.empty:
                        continue
                except Exception:
                    pass
            with open(fpath, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=signal_cols)
                if not exists:
                    writer.writeheader()
                writer.writerow(row_dict)

    def _paper_variant_specs(self) -> tuple[tuple[str, int, Optional[str]], ...]:
        offset = 300 if self.symbol == "SENSEX" else 100
        return (
            ("ATM", 0, None),
            ("MONTH ATM", 0, "MONTHLY"),
            (f"OTM -{offset}", -offset, None),
            (f"OTM +{offset}", offset, None),
        )

    def _calc_variant_strike(self, spot_px: float, sig: str, otm_offset: int) -> int:
        step_val = 100.0 if self.symbol == "SENSEX" else 50.0
        raw = (spot_px + otm_offset) if sig == "LONG" else (spot_px - otm_offset)
        return int(round(raw / step_val) * step_val)

    def _fetch_variant_quote(self, strike: int, opt_type: str, is_exit: bool = False, expiry_mode: Optional[str] = None) -> tuple[str, float]:
        try:
            from option_pricing import get_live_option_ltp
            q = get_live_option_ltp(self.symbol, strike, opt_type, expiry_mode=expiry_mode)
            if q and q.get("ltp"):
                px_key = "bid" if is_exit else "ask"
                px = float(q.get(px_key) or q.get("ltp") or 0.0)
                return str(q.get("symbol") or ""), px
        except Exception:
            pass
        return "", 0.0

    def _snapshot_paper_variants(
        self,
        entry_px: float,
        sig: str,
        opt_type: str,
        primary_strike: int,
        primary_symbol: str,
        primary_entry_px: float,
        is_replay: bool = False,
        bar_day: str = "",
        bar_time: str = "",
    ) -> dict:
        if not self.track_paper_variants:
            return {}
        variants: dict = {}
        for label, otm_offset, v_exp_mode in self._paper_variant_specs():
            strike = self._calc_variant_strike(entry_px, sig, otm_offset)
            if is_replay:
                if v_exp_mode is None and strike == primary_strike and primary_entry_px > 0.0:
                    sym, px = primary_symbol, float(primary_entry_px)
                elif bar_day and bar_time:
                    try:
                        from option_pricing import get_historical_option_price
                        sym, px = get_historical_option_price(self.symbol, strike, opt_type, bar_day, bar_time, expiry_mode=v_exp_mode)
                        if not sym:
                            sym = f"{self.symbol} {strike} {opt_type} ({label})"
                    except Exception:
                        sym, px = f"{self.symbol} {strike} {opt_type} ({label})", 0.0
                else:
                    sym, px = f"{self.symbol} {strike} {opt_type} ({label})", 0.0
            elif v_exp_mode is None and strike == primary_strike and primary_entry_px > 0.0:
                sym, px = primary_symbol, float(primary_entry_px)
            else:
                sym, px = self._fetch_variant_quote(strike, opt_type, is_exit=False, expiry_mode=v_exp_mode)
                if not sym:
                    sym = f"{self.symbol} {strike} {opt_type} ({label})"
            variants[label] = {
                "variant": label,
                "strike": strike,
                "opt_type": opt_type,
                "option_symbol": sym,
                "entry_price": round(px, 2) if px > 0 else None,
            }
        variants["FUT"] = {
            "variant": "FUT",
            "strike": 0,
            "opt_type": "FUT",
            "option_symbol": f"{self.symbol} FUT",
            "entry_price": round(entry_px, 2),
        }
        return variants

    def _finalize_paper_variants(
        self,
        pos: dict,
        entry_px: float,
        exit_px: float,
        pnl_pts: float,
        futures_pnl_rs: float,
        total_lots: int,
        primary_strike: int,
        primary_exit_px: Optional[float],
        exit_time: str = "",
    ) -> list[dict]:
        snap = pos.get("paper_variants") or {}
        if not self.track_paper_variants or not snap:
            return []
        qty = total_lots * self.lot_size
        results: list[dict] = []
        is_replay_pos = bool(pos.get("is_replay_entry"))
        for label, _, v_exp_mode in self._paper_variant_specs():
            info = snap.get(label) or {}
            strike = int(info.get("strike") or 0)
            opt_type = info.get("opt_type") or pos.get("opt_type", "CE")
            in_px = info.get("entry_price")
            out_px = None
            sym = info.get("option_symbol") or ""
            if strike > 0:
                if is_replay_pos and exit_time:
                    try:
                        from option_pricing import get_historical_option_price
                        q_sym, q_px = get_historical_option_price(
                            self.symbol, strike, opt_type, str(self.current_day_str), str(exit_time), expiry_mode=v_exp_mode
                        )
                        if q_px > 0:
                            out_px = q_px
                        if q_sym and (not sym or "(" in sym):
                            sym = q_sym
                    except Exception:
                        pass
                elif (not is_replay_pos) and in_px and float(in_px) > 0:
                        if v_exp_mode is None and strike == primary_strike and primary_exit_px and primary_exit_px > 0:
                            out_px = float(primary_exit_px)
                        else:
                            q_sym, q_px = self._fetch_variant_quote(strike, opt_type, is_exit=True, expiry_mode=v_exp_mode)
                            if q_px > 0:
                                out_px = q_px
                            if q_sym and (not sym or "(" in sym):
                                sym = q_sym
            if in_px and out_px and in_px > 0 and out_px > 0:
                v_pts = round(out_px - float(in_px), 2)
                v_rs = round(v_pts * qty, 2)
            else:
                v_pts = None
                v_rs = None
            results.append({
                "variant": label,
                "option_symbol": sym,
                "entry_price": round(float(in_px), 2) if in_px else "",
                "exit_price": round(float(out_px), 2) if out_px else "",
                "pnl_points": v_pts if v_pts is not None else "",
                "pnl_rupees": v_rs if v_rs is not None else "",
            })
        results.append({
            "variant": "FUT",
            "option_symbol": f"{self.symbol} FUT",
            "entry_price": round(entry_px, 2),
            "exit_price": round(exit_px, 2),
            "pnl_points": round(pnl_pts, 2),
            "pnl_rupees": round(futures_pnl_rs, 2),
        })
        return results

    def _log_paper_variants(self, res: dict) -> None:
        variants = res.get("paper_variants") or []
        if not variants:
            return
        cols = [
            "date", "symbol", "trade_num", "stage", "side",
            "entry_time", "exit_time", "exit_reason",
            "spot_entry", "spot_exit", "spot_pnl_pts", "lots", "qty",
            "variant", "option_symbol", "entry_price", "exit_price",
            "pnl_points", "pnl_rupees",
        ]
        qty = int(res.get("total_lots", 1)) * self.lot_size
        for fpath in (PERF_DIR / "paper_strike_comparison.csv", LIVE_DIR / "paper_strike_comparison.csv"):
            fpath.parent.mkdir(parents=True, exist_ok=True)
            exists = fpath.exists() and (fpath.stat().st_size > 0)
            existing_df = None
            if exists:
                try:
                    existing_df = pd.read_csv(fpath)
                except Exception:
                    existing_df = None
            rows_to_write = []
            for v in variants:
                if existing_df is not None and not existing_df.empty:
                    dup = existing_df[
                        (existing_df["date"].astype(str) == str(res["date"]))
                        & (existing_df["symbol"].astype(str) == str(self.symbol))
                        & (existing_df["entry_time"].astype(str) == str(res["entry_time"]))
                        & (existing_df["side"].astype(str) == str(res["side"]))
                        & (existing_df["variant"].astype(str) == str(v["variant"]))
                    ]
                    if not dup.empty:
                        continue
                rows_to_write.append({
                    "date": res["date"],
                    "symbol": self.symbol,
                    "trade_num": res.get("trade_num", 1),
                    "stage": res.get("stage", ""),
                    "side": res["side"],
                    "entry_time": res["entry_time"],
                    "exit_time": res["exit_time"],
                    "exit_reason": res["exit_reason"],
                    "spot_entry": res["entry_price"],
                    "spot_exit": res["exit_price"],
                    "spot_pnl_pts": res["pnl_points"],
                    "lots": res.get("total_lots", 1),
                    "qty": qty,
                    "variant": v["variant"],
                    "option_symbol": v["option_symbol"],
                    "entry_price": v["entry_price"],
                    "exit_price": v["exit_price"],
                    "pnl_points": v["pnl_points"],
                    "pnl_rupees": v["pnl_rupees"],
                })
            if rows_to_write:
                with open(fpath, "a", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=cols)
                    if not exists:
                        writer.writeheader()
                    writer.writerows(rows_to_write)

    def _print_exit(self, res: dict) -> None:
        pnl_sign = "+" if res["pnl_rupees"] > 0 else ""
        pyr_str = " (Base + 1 Pyramid Lot @ +70)" if res.get("pyramided") else " (Base only)"
        print("\n" + "#" * 70)
        print(f" [POSITION CLOSED]  {res['side']}  Exit Time: {res['exit_time']}  Reason: {res['exit_reason']}")
        print("#" * 70)
        fut_pnl = res.get('futures_pnl_rupees', res['pnl_points'] * res['total_lots'] * self.lot_size)
        fut_sign = "+" if fut_pnl > 0 else ""
        print(f"  Futures (1.0 Delta)  : Entry {res['entry_price']:.2f} -> Exit {res['exit_price']:.2f} | PnL: {fut_sign}Rs {fut_pnl:,.2f} ({res['pnl_points']:+.2f} pts)")
        if res.get("option_entry_price") and res.get("option_exit_price"):
            opt_pnl = res.get("option_pnl_rupees", res["pnl_rupees"])
            opt_sign = "+" if opt_pnl > 0 else ""
            print(f"  Option (ITM-150)     : {res.get('option_symbol')} Buy Rs {res['option_entry_price']:.2f} -> Sell Rs {res['option_exit_price']:.2f} | PnL: {opt_sign}Rs {opt_pnl:,.2f} ({res.get('option_pnl_points', 0):+.2f} pts)")
            print(f"  Futures vs Option    : Difference Rs {res.get('diff_rupees', 0):+,.2f}")
        print(f"  Lots Traded          : {res['total_lots']} Lot(s){pyr_str}  |  R:R: {res['rr']}R")
        print(f"  Peak Run             : +{res['max_fav']:.2f} pts  |  Trailing Stop: {res['final_sl']:.2f}")
        if res.get("paper_variants"):
            print("  Paper 4-Way Compare  :")
            for pv in res["paper_variants"]:
                if pv["pnl_rupees"] != "":
                    print(f"    - {pv['variant']:8s}: {pv['option_symbol']} | {pv['entry_price']} -> {pv['exit_price']} | {pv['pnl_points']:+.2f} pts | Rs {pv['pnl_rupees']:+,.2f}")
                else:
                    print(f"    - {pv['variant']:8s}: {pv['option_symbol']} | quote unavailable")
        print("#" * 70 + "\n")

    def _log_trade(self, res: dict) -> None:
        if not res.get("date"):
            res["date"] = self.current_day_str or datetime.now().strftime("%Y-%m-%d")
        canonical_cols = [
            "date", "trade_num", "stage", "side", "option", "option_symbol",
            "option_entry_price", "option_exit_price", "option_pnl_points", "option_pnl_rupees",
            "entry_time", "entry_price", "sl", "final_sl", "target", "exit_time", "exit_price", "exit_reason",
            "pnl_points", "pnl_rupees", "futures_pnl_rupees", "diff_rupees",
            "max_fav", "max_adv", "rr", "lots", "qty", "vix_chg", "initial_sl", "base_lots", "total_lots", "pyramided", "is_a_plus"
        ]

        if self.symbol == "SENSEX":
            perf_csv = PERF_DIR / "trend_runner_sensex_paper_trades.csv"
            live_csv = LIVE_DIR / "trend_runner_sensex_live_paper.csv"
            parts = str(res.get("date", "")).split("-")
            sess_dir = ROOT / "paper" / "trend_runner_sensex" / parts[0] / parts[1] / parts[2] if len(parts) == 3 else None
        else:
            perf_csv = PERF_DIR / "trend_runner_paper_trades.csv"
            live_csv = LIVE_DIR / "trend_runner_live_paper.csv"
            parts = str(res.get("date", "")).split("-")
            sess_dir = ROOT / "paper" / "trend_runner" / parts[0] / parts[1] / parts[2] if len(parts) == 3 else None

        fpaths = [perf_csv, live_csv]
        if sess_dir:
            sess_dir.mkdir(parents=True, exist_ok=True)
            fpaths.append(sess_dir / f"trend_runner_trades_{res.get('date')}.csv")

        wrote_new_primary = False
        for idx_f, fpath in enumerate(fpaths):
            exists = fpath.exists() and (fpath.stat().st_size > 0)
            if exists:
                try:
                    existing = pd.read_csv(fpath)
                    if "symbol" in existing.columns and "trade_num" in existing.columns:
                        match = existing[
                            (existing["date"].astype(str) == str(res["date"]))
                            & (existing["symbol"].astype(str) == str(res["symbol"]))
                            & (existing["trade_num"].astype(str) == str(res["trade_num"]))
                        ]
                    elif "trade_num" in existing.columns:
                        match = existing[
                            (existing["date"].astype(str) == str(res["date"]))
                            & (existing["trade_num"].astype(str) == str(res["trade_num"]))
                        ]
                    else:
                        match = existing[
                            (existing["date"].astype(str) == str(res["date"]))
                            & (existing["entry_time"].astype(str) == str(res["entry_time"]))
                            & (existing["side"].astype(str) == str(res["side"]))
                        ]
                    if not match.empty:
                        continue  # Already logged
                except Exception:
                    pass

            row_dict = {c: res.get(c, "") for c in canonical_cols}
            write_header = not exists
            with open(fpath, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=canonical_cols)
                if write_header:
                    writer.writeheader()
                writer.writerow(row_dict)
            if idx_f == 0:
                wrote_new_primary = True

        # Automatically sync finalized trade to master backtests (only if not duplicate)
        if wrote_new_primary:
            self._log_paper_variants(res)
            if getattr(self, "record_ledger", False):
                try:
                    from trade_ledger import record_closed_trade

                    _qty = res.get("qty") or (int(res.get("total_lots") or 1) * int(self.lot_size))
                    record_closed_trade(
                        PERF_DIR, date=str(res.get("date") or ""), strategy_id="trend_runner",
                        mode="LIVE" if self.live_trading else "PAPER",
                        symbol=str(res.get("symbol") or self.symbol), side=str(res.get("side") or ""),
                        option=str(res.get("option_symbol") or res.get("option") or ""),
                        entry_time=str(res.get("entry_time") or ""), exit_time=str(res.get("exit_time") or ""),
                        entry_price=float(res.get("entry_price") or 0.0), exit_price=float(res.get("exit_price") or 0.0),
                        exit_reason=str(res.get("exit_reason") or ""),
                        pnl_points=float(res.get("pnl_points") or 0.0),
                        option_entry_price=float(res.get("option_entry_price") or 0.0),
                        option_exit_price=float(res.get("option_exit_price") or 0.0),
                        option_pnl_points=float(res.get("option_pnl_points") or 0.0),
                        qty=int(_qty or 0), pnl_rupees=float(res.get("pnl_rupees") or 0.0),
                    )
                except Exception:
                    pass
        try:
            import subprocess, sys
            sync_script = ROOT / "scripts" / "sync_eod_trades_to_backtest.py"
            if sync_script.exists():
                subprocess.Popen([sys.executable, str(sync_script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


def run_replay(
    target_date: str,
    symbol: str = "NIFTY",
    sl_pts: float = 30.0,
    sl_mode: str = "swing",
    lots: int = 1,
    sizing_mode: str = "dynamic",
    reentry: bool = True,
    be_trigger: Optional[float] = None,
    vix_chg_override: Optional[float] = None,
    williams_fallback: bool = False,
    strike_mode: str = "itm150",
    pyramid: bool = False,
) -> None:
    """Replay simulation for any historical day with captured 1m or 5m data."""
    be_desc = "Disabled (Path A: Pure Ride)" if be_trigger is None else f"@{be_trigger} pts"
    williams_desc = "Enabled (12:00-14:15 Seamless Fallback)" if williams_fallback else "Disabled"
    print("=" * 75)
    print(f"  TREND CATCHER (VIX RUNNER) — DAY REPLAY: {target_date}")
    print(f"  Configuration: {lots} Lot(s) | Stop Loss: {sl_pts} pts | Strike: {strike_mode.upper()} | Breakeven: {be_desc}")
    print(f"  Williams Afternoon Fallback: {williams_desc} | Target: Uncapped (Pure Ride to 15:15) | Re-entry: {reentry}")
    print("=" * 75)

    # 1. Search for day's 1m candle file, check completeness
    csv_1m = LIVE_DIR / f"{symbol.lower()}_1min_{target_date}.csv"
    loaded_1m = False
    if csv_1m.exists():
        df1m = pd.read_csv(csv_1m)
        if len(df1m) >= 15:
            df5, or_high, or_low, or_range = compute_indicators(df1m)
            loaded_1m = True

    if not loaded_1m:
        # Check master historical file
        master_file = CAPTURED_DIR / "nifty_5min.csv"
        if master_file.exists():
            df_all = pd.read_csv(master_file)
            df_all["timestamp"] = pd.to_datetime(df_all["timestamp"])
            df_day = df_all[df_all["timestamp"].dt.strftime("%Y-%m-%d") == target_date].copy().reset_index(drop=True)
            if df_day.empty:
                print(f"Error: No candle data found for {target_date} in live or master CSV.")
                return
            df5 = df_day.copy()
            df5["time_str"] = df5["timestamp"].dt.strftime("%H:%M")
            df5["date_str"] = target_date
            tp = (df5["high"] + df5["low"] + df5["close"]) / 3.0
            df5["vwap"] = tp.expanding().mean()
            df5["atr14"] = 30.0
            or_bars = df5[(df5["time_str"] >= "09:15") & (df5["time_str"] <= "09:30")]
            or_high = float(or_bars["high"].max()) if not or_bars.empty else 0.0
            or_low = float(or_bars["low"].min()) if not or_bars.empty else 0.0
            or_range = or_high - or_low
        else:
            print(f"Error: Could not locate data for {target_date}.")
            return

    # 2. Get VIX change %
    if vix_chg_override is not None:
        vix_chg = vix_chg_override
    else:
        vix_chg = get_vix_change_pct(target_date)

    print(f"\n[DAY CONTEXT: {target_date}]")
    print(f"  Opening Range (09:15-09:30) : High: {or_high:.2f} | Low: {or_low:.2f} | Range: {or_range:.2f} pts")
    print(f"  India VIX Daily Change      : {vix_chg:+.2f}%")
    if or_range < 30.0:
        if not williams_fallback:
            print(f"  -> Day Filter: OR Range ({or_range:.2f} pts) < 30.0 pts. No trades permitted today.\n")
            return
        else:
            print(f"  -> Morning OR Range ({or_range:.2f} pts) < 30.0 pts. Morning setup skipped; standing down to Midday Williams Fallback.")

    engine = TrendRunnerPaperEngine(
        symbol=symbol,
        sl_points=sl_pts,
        sl_mode=sl_mode,
        lots=lots,
        sizing_mode=sizing_mode,
        reentry=reentry,
        be_trigger=be_trigger,
        williams_fallback=williams_fallback,
        strike_mode=strike_mode,
        pyramid=pyramid,
        fetch_live_quotes=False,
    )
    engine.current_day_str = target_date

    if loaded_1m:
        # High precision 1m evaluation for true tick-level entry
        df_eval = df1m.copy()
        if not pd.api.types.is_datetime64_any_dtype(df_eval["timestamp"]):
            df_eval["timestamp"] = pd.to_datetime(df_eval["timestamp"])
        df_eval.sort_values("timestamp", inplace=True)
        df_eval["time_str"] = df_eval["timestamp"].dt.strftime("%H:%M")
        df_eval["date_str"] = target_date
        tp = (df_eval["high"] + df_eval["low"] + df_eval["close"]) / 3.0
        pv = tp * df_eval["volume"]
        cum_pv = pv.cumsum()
        cum_vol = df_eval["volume"].cumsum()
        df_eval["vwap"] = np.where(cum_vol > 0, cum_pv / cum_vol, tp)
        df_eval["atr14"] = 30.0
    else:
        df_eval = df5

    n_bars = len(df_eval)
    trade_executed = False

    for i in range(n_bars):
        bar = df_eval.iloc[i]
        next_open = float(df_eval.iloc[i + 1]["open"]) if i + 1 < n_bars else None
        res = engine.evaluate_bar(bar, or_high, or_low, or_range, vix_chg, next_bar_open=next_open)
        if res is not None:
            trade_executed = True

    if not trade_executed and engine.active_position is None:
        print("  -> No entry signals triggered on this day (conditions not fully met).\n")


def run_live_monitor(
    symbol: str = "NIFTY",
    poll_interval: int = 5,
    sl_pts: float = 30.0,
    sl_mode: str = "swing",
    lots: int = 1,
    sizing_mode: str = "dynamic",
    reentry: bool = True,
    be_trigger: Optional[float] = None,
    vix_chg_override: Optional[float] = None,
    williams_fallback: bool = False,
    strike_mode: str = "itm150",
    pyramid: bool = False,
) -> None:
    """Continuously monitor today's live 1-min stream during market hours."""
    be_desc = "Disabled (Path A: Pure Ride)" if be_trigger is None else f"@{be_trigger} pts"
    print("=" * 75)
    print("  TREND CATCHER (VIX RUNNER) — LIVE FORWARD PAPER MONITOR")
    print(f"  Lots: {lots} | Stop Loss: {sl_pts} pts | Strike: {strike_mode.upper()} | Breakeven: {be_desc}")
    print(f"  Entry Window: 09:30-13:00 IST (1:00 PM Hard Cutoff) | Target: Uncapped (Pure Ride to 15:15) | Re-entry: {reentry}")
    print(f"  Polling Interval: {poll_interval}s | Saving to: {PAPER_LOG_CSV.name}")
    print("=" * 75)

    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    live_1m_csv = LIVE_DIR / f"{symbol.lower()}_1min_{today_str}.csv"

    engine = TrendRunnerPaperEngine(
        symbol=symbol,
        sl_points=sl_pts,
        sl_mode=sl_mode,
        lots=lots,
        sizing_mode=sizing_mode,
        reentry=reentry,
        be_trigger=be_trigger,
        williams_fallback=williams_fallback,
        strike_mode=strike_mode,
        pyramid=pyramid,
        fetch_live_quotes=True,
        notify_telegram=True,
    )
    engine.current_day_str = today_str

    vix_chg = vix_chg_override if vix_chg_override is not None else get_vix_change_pct(today_str)
    processed_times = set()
    print(f"Waiting for live 1-min feed: {live_1m_csv}")
    print("Execution Precision: 1-Minute Candle Close")
    print(f"Today's VIX Change: {vix_chg:+.2f}%\n")

    while True:
        try:
            if not live_1m_csv.exists():
                time.sleep(poll_interval)
                continue

            df1 = pd.read_csv(live_1m_csv)
            if df1.empty or len(df1) < 15:
                time.sleep(poll_interval)
                continue

            if not pd.api.types.is_datetime64_any_dtype(df1["timestamp"]):
                df1["timestamp"] = pd.to_datetime(df1["timestamp"])
            df1.sort_values("timestamp", inplace=True)
            df1["time_str"] = df1["timestamp"].dt.strftime("%H:%M")
            tp = (df1["high"] + df1["low"] + df1["close"]) / 3.0
            pv = tp * df1["volume"]
            cum_pv = pv.cumsum()
            cum_vol = df1["volume"].cumsum()
            df1["vwap"] = np.where(cum_vol > 0, cum_pv / cum_vol, tp)
            df1["atr14"] = 30.0

            or_bars = df1[(df1["time_str"] >= "09:15") & (df1["time_str"] <= "09:30")]
            or_high = float(or_bars["high"].max()) if not or_bars.empty else 0.0
            or_low = float(or_bars["low"].min()) if not or_bars.empty else 0.0
            or_range = or_high - or_low

            # Process all newly completed 1-minute bars sequentially
            # iloc[-1] is the forming/uncompleted candle, so we iterate up to len(df1) - 1
            for idx in range(len(df1) - 1):
                completed_bar = df1.iloc[idx]
                curr_1m_time = str(completed_bar["time_str"])
                if curr_1m_time not in processed_times:
                    next_open = float(df1.iloc[idx + 1]["open"]) if idx + 1 < len(df1) else None
                    engine.evaluate_bar(completed_bar, or_high, or_low, or_range, vix_chg, next_bar_open=next_open)
                    processed_times.add(curr_1m_time)

            time.sleep(poll_interval)

        except KeyboardInterrupt:
            print("\nLive Paper Monitor stopped by user.")
            break
        except Exception as exc:
            print(f"[Warning] Error during live cycle: {exc}")
            time.sleep(poll_interval)


if __name__ == "__main__":
    config_file = ROOT / "fyers_config.json"
    default_lots = 3
    if config_file.exists():
        try:
            cfg = json.loads(config_file.read_text(encoding="utf-8"))
            default_lots = int(cfg.get("trend_runner_lots", 3))
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Trend Catcher (VIX Runner) Live Paper & Replay Engine")
    parser.add_argument("--symbol", choices=["NIFTY", "SENSEX"], default="NIFTY", help="Index to trade (default: NIFTY)")
    parser.add_argument("--replay", type=str, default="", help="Replay a specific date (YYYY-MM-DD), e.g. 2026-10-15")
    parser.add_argument("--lots", type=int, default=1, help="Number of lots to trade (default: 1)")
    parser.add_argument("--sl", type=float, default=30.0, help="Stop loss in spot points (default: 30.0)")
    parser.add_argument("--sl-mode", choices=["fixed", "adaptive"], default="fixed", help="SL mode (default: fixed)")
    parser.add_argument("--sizing", choices=["dynamic", "hybrid", "fixed"], default="dynamic", help="Position sizing mode (default: dynamic)")
    parser.add_argument("--vix-chg", type=float, default=None, help="Override India VIX %% change for testing")
    parser.add_argument("--poll", type=int, default=5, help="Live monitor polling interval in seconds (default: 5)")
    parser.add_argument("--reentry", action="store_true", default=True, help="Enable smart re-entry after morning stopout (default: True)")
    parser.add_argument("--no-reentry", action="store_false", dest="reentry", help="Disable smart re-entry")
    parser.add_argument("--be-trigger", type=float, default=None, help="Breakeven trigger in spot points (default: None for Path A Pure Ride)")
    parser.add_argument("--williams", action="store_true", default=False, help="Enable Williams Afternoon Fallback (12:00-14:15 Seamless) (default: False)")
    parser.add_argument("--no-williams", action="store_false", dest="williams", help="Disable Williams Afternoon Fallback")
    parser.add_argument("--strike-mode", choices=["itm150", "atm"], default="itm150", help="Strike selection mode (default: itm150)")
    parser.add_argument("--pyramid", action="store_true", default=False, help="Enable pyramiding (adding Lot 2 at +70 pts) (default: False)")
    parser.add_argument("--no-pyramid", action="store_false", dest="pyramid", help="Disable pyramiding")
    args = parser.parse_args()

    if args.replay:
        run_replay(
            target_date=args.replay,
            symbol=args.symbol,
            sl_pts=args.sl,
            sl_mode=args.sl_mode,
            lots=args.lots,
            sizing_mode=args.sizing,
            reentry=args.reentry,
            be_trigger=args.be_trigger,
            vix_chg_override=args.vix_chg,
            williams_fallback=args.williams,
            strike_mode=args.strike_mode,
            pyramid=args.pyramid,
        )
    else:
        run_live_monitor(
            symbol=args.symbol,
            poll_interval=args.poll,
            sl_pts=args.sl,
            sl_mode=args.sl_mode,
            lots=args.lots,
            sizing_mode=args.sizing,
            reentry=args.reentry,
            be_trigger=args.be_trigger,
            vix_chg_override=args.vix_chg,
            williams_fallback=args.williams,
            strike_mode=args.strike_mode,
            pyramid=args.pyramid,
        )
