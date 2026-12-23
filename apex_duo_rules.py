"""
Single Source of Truth — Apex Duo Static Strategy Rules.

All entry, exit, stop-loss, and Dual-Cross confluence rules live here.
Both Backtest (`scripts/run_dual_confluence_master_backtest.py`) and
Live/Paper (`trend_runner_paper.py`, `app_server.py`) call these exact
functions so strategy behavior cannot drift across engines.
"""

from __future__ import annotations

from typing import Optional

# --- Static Engine Constants (Non-Tamperable) ---
BODY_STANDARD_TH: float = 0.70
BODY_CONVICTION_TH: float = 0.80
WICK_PCT_MAX: float = 0.30

NIFTY_WICK_TOL: float = 4.0
SENSEX_WICK_TOL: float = 15.0

NIFTY_INITIAL_SL_PTS: float = 60.0
SENSEX_INITIAL_SL_PTS: float = 220.0

NIFTY_EMA_BUFFER_PTS: float = 10.0
SENSEX_EMA_BUFFER_PTS: float = 30.0

EMA_TIMEFRAME: str = "1m"
EMA_PERIOD: int = 200

NIFTY_EMA_ARM_PTS: float = 50.0
SENSEX_EMA_ARM_PTS: float = 150.0

TREND_RUNNER_START_TIME: str = "09:40"
CALL_CUTOFF_TIME: str = "10:45"
REENTRY_CUTOFF_TIME: str = "13:30"
REENTRY_COOLOFF_BARS: int = 20
ADDON_CUTOFF_TIME: str = "14:15"
ADDON_NIFTY_MIN_FAV_PTS: float = 25.0
ADDON_SENSEX_MIN_FAV_PTS: float = 75.0
ADDON_NIFTY_RETRACE_PTS: float = 30.0
ADDON_SENSEX_RETRACE_PTS: float = 90.0
ADDON_NIFTY_BE_ARM_PTS: float = 75.0
ADDON_SENSEX_BE_ARM_PTS: float = 225.0
ADDON_NIFTY_BE_LOCK_PTS: float = 5.0
ADDON_SENSEX_BE_LOCK_PTS: float = 15.0
VIX_CALL_TH: float = 1.8
VIX_PUT_TH: float = 0.0
VIX_CRUSH_MIN_LEVEL: float = 15.0
VIX_CRUSH_SMA_DAYS: int = 20
MIN_TREND_VIX_LEVEL: float = 14.0
MIN_TREND_VIX_EXPANDING_LEVEL: float = 12.5
DUAL_ACTIVATION_WINDOW_SECS: int = 3600
SLOW_VIX_PUT_START_TIME: str = "10:15"
SLOW_VIX_PUT_END_TIME: str = "10:45"
SLOW_VIX_PUT_BODY_TH: float = 0.85
SLOW_VIX_CALL_START_TIME: str = "10:15"
SLOW_VIX_CALL_END_TIME: str = "10:45"
SLOW_VIX_CALL_BODY_TH: float = 0.85


NIFTY_SL_SPOT_PCT: float = 0.0026
SENSEX_SL_SPOT_PCT: float = 0.0026
MAX_OR_STRETCH_PCT: float = 1.0  # No OR-stretch cap: enter immediate breakouts without waiting for pullback


def get_initial_sl_pts(symbol: str, spot_px: float = 0.0) -> float:
    """Return initial SL distance: max(static floor, % of spot) so SL scales automatically with index growth."""
    if symbol.upper() == "SENSEX":
        dyn = round(float(spot_px) * SENSEX_SL_SPOT_PCT, 1) if spot_px and spot_px > 0 else 0.0
        return max(SENSEX_INITIAL_SL_PTS, dyn)
    dyn = round(float(spot_px) * NIFTY_SL_SPOT_PCT, 1) if spot_px and spot_px > 0 else 0.0
    return max(NIFTY_INITIAL_SL_PTS, dyn)


def get_ema_buffer_pts(symbol: str) -> float:
    return SENSEX_EMA_BUFFER_PTS if symbol.upper() == "SENSEX" else NIFTY_EMA_BUFFER_PTS


def get_ema_arm_pts(symbol: str) -> float:
    return SENSEX_EMA_ARM_PTS if symbol.upper() == "SENSEX" else NIFTY_EMA_ARM_PTS


def get_wick_tol_pts(symbol: str) -> float:
    return SENSEX_WICK_TOL if symbol.upper() == "SENSEX" else NIFTY_WICK_TOL


def get_addon_params(symbol: str) -> dict[str, float]:
    """Return Winning-Retrace + Day H/L Break Add-On parameters scaled for NIFTY vs SENSEX."""
    if symbol.upper() == "SENSEX":
        return {
            "min_fav": ADDON_SENSEX_MIN_FAV_PTS,
            "retrace_pts": ADDON_SENSEX_RETRACE_PTS,
            "be_arm": ADDON_SENSEX_BE_ARM_PTS,
            "be_lock": ADDON_SENSEX_BE_LOCK_PTS,
        }
    return {
        "min_fav": ADDON_NIFTY_MIN_FAV_PTS,
        "retrace_pts": ADDON_NIFTY_RETRACE_PTS,
        "be_arm": ADDON_NIFTY_BE_ARM_PTS,
        "be_lock": ADDON_NIFTY_BE_LOCK_PTS,
    }


def evaluate_bo_candle(
    symbol: str,
    o: float,
    h: float,
    l: float,
    c: float,
    vix_chg: float,
    t_str: str,
    level_high: float,
    level_low: float,
    vwap: Optional[float] = None,
    trade_num: int = 1,
) -> Optional[str]:
    """
    Evaluate whether a candle is a valid Breakout (BO) entry candle.
    Returns 'CALL', 'PUT', or None.
    """
    rng = h - l
    body_ratio = abs(c - o) / rng if rng > 0 else 0.0
    upper_wick_pts = h - max(o, c)
    lower_wick_pts = min(o, c) - l
    upper_wick_pct = upper_wick_pts / rng if rng > 0 else 0.0
    lower_wick_pct = lower_wick_pts / rng if rng > 0 else 0.0

    wick_tol = get_wick_tol_pts(symbol)
    long_wick_ok = (upper_wick_pct <= WICK_PCT_MAX) or (upper_wick_pts <= wick_tol)
    short_wick_ok = (lower_wick_pct <= WICK_PCT_MAX) or (lower_wick_pts <= wick_tol)

    vwap_long_ok = True if vwap is None else (c > vwap)
    vwap_short_ok = True if vwap is None else (c < vwap)
    call_time_ok = (t_str <= CALL_CUTOFF_TIME) if trade_num == 1 else True

    valid_call_vix = (body_ratio >= BODY_CONVICTION_TH and vix_chg <= 0.0) or (
        body_ratio >= BODY_STANDARD_TH and vix_chg <= -VIX_CALL_TH
    )
    valid_put_vix = body_ratio >= BODY_STANDARD_TH and vix_chg >= VIX_PUT_TH

    long_stretch_ok = True if c <= 0 else ((c - level_high) / c <= MAX_OR_STRETCH_PCT)
    short_stretch_ok = True if c <= 0 else ((level_low - c) / c <= MAX_OR_STRETCH_PCT)

    if (c > level_high) and (c > o) and vwap_long_ok and long_wick_ok and valid_call_vix and call_time_ok and long_stretch_ok:
        return "CALL"
    if (c < level_low) and (c < o) and vwap_short_ok and short_wick_ok and valid_put_vix and short_stretch_ok:
        return "PUT"
    return None


def _evaluate_slow_vix_candle(
    symbol: str,
    side: str,
    o: float,
    h: float,
    l: float,
    c: float,
    t_str: str,
    level: float,
    vwap: Optional[float],
    ema200: Optional[float],
) -> Optional[str]:
    """
    Shared Slow-VIX high-conviction breakout/breakdown evaluator (10:15-10:45, ignores vix_chg).
    Requires close beyond rolling Day H/L, VWAP, and 1m 200-EMA with >=0.85 body.
    """
    start_t = SLOW_VIX_CALL_START_TIME if side == "CALL" else SLOW_VIX_PUT_START_TIME
    end_t = SLOW_VIX_CALL_END_TIME if side == "CALL" else SLOW_VIX_PUT_END_TIME
    body_th = SLOW_VIX_CALL_BODY_TH if side == "CALL" else SLOW_VIX_PUT_BODY_TH
    if not (start_t <= t_str <= end_t):
        return None
    if vwap is None or ema200 is None or ema200 <= 0.0:
        return None
    rng = h - l
    body_ratio = abs(c - o) / rng if rng > 0 else 0.0
    if body_ratio < body_th:
        return None
    wick_tol = get_wick_tol_pts(symbol)
    if side == "CALL":
        upper_wick_pts = h - max(o, c)
        upper_wick_pct = upper_wick_pts / rng if rng > 0 else 0.0
        wick_ok = (upper_wick_pct <= WICK_PCT_MAX) or (upper_wick_pts <= wick_tol)
        if (c > level) and (c > o) and (c > vwap) and (c > ema200) and wick_ok:
            return "CALL"
    else:
        lower_wick_pts = min(o, c) - l
        lower_wick_pct = lower_wick_pts / rng if rng > 0 else 0.0
        wick_ok = (lower_wick_pct <= WICK_PCT_MAX) or (lower_wick_pts <= wick_tol)
        if (c < level) and (c < o) and (c < vwap) and (c < ema200) and wick_ok:
            return "PUT"
    return None


def evaluate_slow_vix_put_candle(
    symbol: str,
    o: float,
    h: float,
    l: float,
    c: float,
    vix_chg: float,
    t_str: str,
    level_low: float,
    vwap: Optional[float],
    ema200: Optional[float],
) -> Optional[str]:
    """Evaluate high-conviction Slow-VIX PUT breakdown (10:15-10:45, ignores vix_chg)."""
    return _evaluate_slow_vix_candle(symbol, "PUT", o, h, l, c, t_str, level_low, vwap, ema200)


def evaluate_slow_vix_call_candle(
    symbol: str,
    o: float,
    h: float,
    l: float,
    c: float,
    vix_chg: float,
    t_str: str,
    level_high: float,
    vwap: Optional[float],
    ema200: Optional[float],
) -> Optional[str]:
    """Evaluate high-conviction Slow-VIX CALL breakout (10:15-10:45, ignores vix_chg)."""
    return _evaluate_slow_vix_candle(symbol, "CALL", o, h, l, c, t_str, level_high, vwap, ema200)


def evaluate_or_hl_reentry_candle(
    o: float,
    h: float,
    l: float,
    c: float,
    prev_side: str,
    or_high: float,
    or_low: float,
    t_str: str = "",
) -> Optional[str]:
    """
    Same-direction re-entry after Trade 1 STOP_LOSS + 30m cool-off (up to 13:30, excluding 12:30-12:59 chop).
    Requires >=0.70 body candle closing back beyond Opening Range High/Low.
    """
    if t_str and ("12:30" <= t_str <= "12:59"):
        return None
    rng = h - l
    body_ratio = abs(c - o) / rng if rng > 0 else 0.0
    if body_ratio < BODY_STANDARD_TH:
        return None
    side_u = str(prev_side or "").strip().upper()
    if side_u in ("CALL", "LONG") and c > or_high and c > o:
        return "CALL"
    if side_u in ("PUT", "SHORT") and c < or_low and c < o:
        return "PUT"
    return None


def check_initial_sl(side: str, h: float, l: float, initial_sl: float) -> bool:
    """Return True if 1m High/Low breached the protective initial stop loss."""
    is_long = side.upper() in ("LONG", "CALL", "CE")
    return (l <= initial_sl) if is_long else (h >= initial_sl)


def is_vix_crush_regime(vix_level: float, vix_sma20: float) -> bool:
    """Return True when India VIX is elevated (>15.0) and falling below its 20-day SMA (post-spike VIX crush)."""
    return vix_level > VIX_CRUSH_MIN_LEVEL and vix_sma20 > 0.0 and vix_level < vix_sma20


def is_vix_below_min(vix_level: float, vix_sma20: float = 0.0) -> bool:
    """Return True when India VIX is below 14.0 and not an expanding (>=12.5 and >20d SMA) regime."""
    if vix_level <= 0.0:
        return False
    if vix_level >= MIN_TREND_VIX_LEVEL:
        return False
    if vix_level >= MIN_TREND_VIX_EXPANDING_LEVEL and vix_sma20 > 0.0 and vix_level > vix_sma20:
        return False
    return True


def is_ema20_armed(symbol: str, max_fav: float) -> bool:
    """Return True once trade favorable excursion reaches the arming threshold."""
    return max_fav >= get_ema_arm_pts(symbol)


def check_ema20_cross(symbol: str, side: str, close_px: float, ema_px: float) -> bool:
    """Return True if 1m close crossed beyond 1m 200-EMA +/- static noise buffer (10p NIFTY / 30p SENSEX)."""
    buf = get_ema_buffer_pts(symbol)
    is_long = side.upper() in ("LONG", "CALL", "CE")
    return (close_px < (ema_px - buf)) if is_long else (close_px > (ema_px + buf))


def get_vix_trap_sl_dist(
    symbol: str,
    side: str,
    entry_px: float,
    rolling_low: float,
    rolling_high: float,
) -> float:
    """Return swing-anchored VIX Trap stop distance bounded by static floor/cap."""
    is_sx = symbol.upper() == "SENSEX"
    is_long = side.upper() in ("LONG", "CALL", "CE")
    if is_sx:
        swing_ref = (rolling_low if rolling_low < 900000 else entry_px - 60.0) if is_long else (rolling_high if rolling_high > 0 else entry_px + 60.0)
        raw = (entry_px - swing_ref + 10.0) if is_long else (swing_ref - entry_px + 10.0)
        return max(60.0, min(SENSEX_INITIAL_SL_PTS, raw))
    swing_ref = (rolling_low if rolling_low < 900000 else entry_px - 25.0) if is_long else (rolling_high if rolling_high > 0 else entry_px + 25.0)
    raw = (entry_px - swing_ref + 2.0) if is_long else (swing_ref - entry_px + 2.0)
    return max(25.0, min(80.0, raw))


def is_high_conviction_sizing(symbol: str, vix_chg: float, or_range: float, spot_px: float = 0.0) -> bool:
    """
    A+ Dynamic 2-Lot Conviction Gate:
    |VIX| >= 5.0% AND clean Opening Range (< 0.40% of spot; fallback < 100 pts NIFTY / < 325 pts SENSEX).
    """
    if spot_px > 0:
        clean_or = 0.0 < (or_range / spot_px) < 0.0040
    else:
        or_cap = 325.0 if symbol.upper() == "SENSEX" else 100.0
        clean_or = 0.0 < or_range < or_cap
    return abs(vix_chg) >= 5.0 and clean_or


def compute_auto_scaled_lots(
    symbol: str,
    sizing_mode: str,
    base_lots: int = 1,
    account_capital: float = 25000.0,
    capital_per_lot: float = 25000.0,
    vix_chg: float = 0.0,
    or_range: float = 0.0,
    max_lots_cap: int = 100,
    spot_px: float = 0.0,
) -> tuple[int, bool, str]:
    """
    Auto Step-Up Sizing Engine:
    - Fixed mode: always uses base_lots (Default Lots).
    - Auto Step-Up mode: stays at base_lots while capital < ₹50,000;
      once capital >= ₹50,000, steps up to floor(capital / capital_per_lot)
      (e.g. ₹50k -> 2 lots, ₹75k -> 3 lots, ₹1L -> 4 lots).
    - High-Conviction (|VIX| >= 5.0% & OR < 0.40% of spot): adds +1 lot when capital >= ₹50,000.
    """
    mode = str(sizing_mode or "auto_scale").strip().lower()
    default_lots = max(1, int(base_lots or 1))
    if mode in ("fixed", "off", "disabled"):
        return default_lots, False, f"Fixed {default_lots} lot(s)"

    cap = max(10000.0, float(account_capital or 25000.0))
    buffer = max(10000.0, float(capital_per_lot or 25000.0))
    step_threshold = max(50000.0, buffer * 2.0)

    if cap < step_threshold:
        stepped_lots = default_lots
    else:
        stepped_lots = max(default_lots, int(cap // buffer))

    is_momentum = is_high_conviction_sizing(symbol, vix_chg, or_range, spot_px)
    if is_momentum:
        if cap >= step_threshold:
            final_lots = min(max_lots_cap, stepped_lots + 1)
            reason = f"🔥 High-Conviction Setup: Stepped Up to {final_lots} Lots (₹{cap:,.0f})"
        else:
            final_lots = min(max_lots_cap, stepped_lots)
            reason = f"🔥 High-Conviction Setup: {final_lots} Lot (Default < ₹{step_threshold:,.0f})"
    else:
        final_lots = min(max_lots_cap, stepped_lots)
        if cap >= step_threshold:
            reason = f"⚡ Auto Step-Up: {final_lots} Lots (Capital ₹{cap:,.0f})"
        else:
            reason = f"⚡ Default: {final_lots} Lot(s) (Step-Up at ₹{step_threshold:,.0f})"

    return final_lots, is_momentum, reason


# --- Afternoon 200-EMA + VWAP Reclaim Reversal (ext120 · BE@1R · 1:3 R:R) ---
AFTERNOON_REV_START_TIME: str = "12:00"
AFTERNOON_REV_END_TIME: str = "14:30"
AFTERNOON_REV_BODY_TH: float = 0.70
AFTERNOON_REV_NIFTY_EXT: float = 120.0
AFTERNOON_REV_SENSEX_EXT: float = 360.0
AFTERNOON_REV_NIFTY_SL: float = 50.0
AFTERNOON_REV_SENSEX_SL: float = 150.0
AFTERNOON_REV_NIFTY_BE_LOCK: float = 5.0
AFTERNOON_REV_SENSEX_BE_LOCK: float = 15.0
AFTERNOON_REV_RR: float = 3.0
AFTERNOON_REV_DUAL_WINDOW_SECS: int = 1800


def get_afternoon_rev_params(symbol: str) -> tuple[float, float, float, float]:
    """Return (ext_th, sl_pts, tp_pts, be_lock_pts) for NIFTY or SENSEX."""
    if symbol.upper() == "SENSEX":
        return (
            AFTERNOON_REV_SENSEX_EXT,
            AFTERNOON_REV_SENSEX_SL,
            AFTERNOON_REV_SENSEX_SL * AFTERNOON_REV_RR,
            AFTERNOON_REV_SENSEX_BE_LOCK,
        )
    return (
        AFTERNOON_REV_NIFTY_EXT,
        AFTERNOON_REV_NIFTY_SL,
        AFTERNOON_REV_NIFTY_SL * AFTERNOON_REV_RR,
        AFTERNOON_REV_NIFTY_BE_LOCK,
    )


def evaluate_afternoon_reclaim_candle(
    symbol: str,
    o: float,
    h: float,
    l: float,
    c: float,
    prev_c: float,
    t_str: str,
    day_high: float,
    day_low: float,
    vwap: Optional[float],
    ema200: Optional[float],
    prev_vwap: Optional[float],
    prev_ema200: Optional[float],
) -> Optional[str]:
    """
    Evaluate Afternoon 200-EMA + VWAP Reclaim Reversal (12:00-14:30).
    Requires extended day range (>= 120 NIFTY / 360 SENSEX), 40% move off extreme,
    >= 70% body, and close crossing back across both 1m 200-EMA and VWAP.
    """
    if not (AFTERNOON_REV_START_TIME <= t_str <= AFTERNOON_REV_END_TIME):
        return None
    if None in (vwap, ema200, prev_vwap, prev_ema200) or ema200 <= 0.0:
        return None
    ext_th = AFTERNOON_REV_SENSEX_EXT if symbol.upper() == "SENSEX" else AFTERNOON_REV_NIFTY_EXT
    if (day_high - day_low) < ext_th:
        return None
    rng = h - l
    body_ratio = abs(c - o) / rng if rng > 0 else 0.0
    if body_ratio < AFTERNOON_REV_BODY_TH:
        return None
    if (c - day_low) >= ext_th * 0.4 and c > o and c > ema200 and c > vwap and prev_c <= max(prev_ema200, prev_vwap):
        return "CALL"
    if (day_high - c) >= ext_th * 0.4 and c < o and c < ema200 and c < vwap and prev_c >= min(prev_ema200, prev_vwap):
        return "PUT"
    return None


# --- 5m Liquidity Trap Continuation (Mode=B, SENSEX-only, BE@1.5R + 5m Swing Trail) ---
LIQ_TRAP_BODY_TH: float = 0.60
LIQ_TRAP_SENSEX_MIN_SL: float = 45.0
LIQ_TRAP_SENSEX_MAX_SL: float = 150.0
LIQ_TRAP_SENSEX_WICK_BUF: float = 10.0


def evaluate_liquidity_trap_5m(
    o: float,
    h: float,
    l: float,
    c: float,
    prev_c: float,
    t_str: str,
    sw_lo: float,
    sw_hi: float,
    sweep_lo: float,
    sweep_hi: float,
    vwap: Optional[float],
    ema20_15m: Optional[float],
) -> Optional[tuple[str, float]]:
    """
    Evaluate 5m Liquidity Trap Continuation (09:35-11:45 & 13:15-14:40).
    Returns (side, sl_dist_pts) or None.
    """
    if not (("09:35" <= t_str <= "11:45") or ("13:15" <= t_str <= "14:40")):
        return None
    if vwap is None or ema20_15m is None or ema20_15m <= 0.0:
        return None
    rng = h - l
    body_ratio = abs(c - o) / rng if rng > 0 else 0.0
    if body_ratio < LIQ_TRAP_BODY_TH:
        return None
    if c > ema20_15m and c > vwap and sweep_lo < sw_lo and c > sw_lo and c > o and prev_c <= sw_lo:
        sl_dist = min(LIQ_TRAP_SENSEX_MAX_SL, max(LIQ_TRAP_SENSEX_MIN_SL, c - (sweep_lo - LIQ_TRAP_SENSEX_WICK_BUF)))
        return "CALL", sl_dist
    if c < ema20_15m and c < vwap and sweep_hi > sw_hi and c < sw_hi and c < o and prev_c >= sw_hi:
        sl_dist = min(LIQ_TRAP_SENSEX_MAX_SL, max(LIQ_TRAP_SENSEX_MIN_SL, (sweep_hi + LIQ_TRAP_SENSEX_WICK_BUF) - c))
        return "PUT", sl_dist
    return None
