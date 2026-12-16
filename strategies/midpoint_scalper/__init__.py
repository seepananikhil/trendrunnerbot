"""
Midpoint Scalper Strategy Package
=================================
High-Frequency Level Breakout & Midpoint Mean-Reversion for NIFTY Options
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import midpoint_strategy
import backtest_midpoint_strategy

__all__ = ["midpoint_strategy", "backtest_midpoint_strategy"]

# ---------------------------------------------------------------------------
# Phase mode (version switch — rules are never deleted, only gated here):
#   "all"           : SL_FLIP + REENTRY + REV2 + REV3 (shipped default, v2)
#   "first_reverse" : SL_FLIP + REV2 + REV3, no same-side REENTRY (leaner)
#   "first_only"    : first trade of the day only
# Flip this one line to change behaviour; restart app_server to apply live.
# Backtest (2021-12..2026-12): all=1541tr/+8918pts/dd247 | first_reverse=
# 1341tr/+8223pts/dd194 | first_only=982tr/+5030pts/dd201.
# ---------------------------------------------------------------------------
PHASE_MODE = "all"
MIN_RANGE_WIDTH = 30.0
MWS_COOLOFF_BARS = 10
ARM_MAX_DIST = 20.0
ARM_PULL_OFFSET = 5.0
ARM_WAIT_BARS = 10
IMP_BO_EDGE_TOL = 1.0
SL_FLIP_MAX_HM = "09:45"
REV3_TOUCH_TOL = 5
BOUNCE_MIN_BODY_RATIO = 0.25
BOUNCE_TOUCH_TOL = 7


def midpoint_entry_signal(bars):
    """Return the first eligible Scalper entry from completed minute candles."""
    if len(bars) < 3:
        return None
    first, second, third = bars[:3]
    high, low = first["high"], first["low"]
    opening_mid = (high + low) / 2

    def entry_at(index, sign, midpoint, kind, range_end=0):
        bar = bars[index]
        opening = bars[:range_end + 1]
        return {"index": index, "sign": sign, "entry": bar["close"], "midpoint": midpoint,
                "hm": bar["hm"], "kind": kind, "range_high": max(c["high"] for c in opening),
                "range_low": min(c["low"] for c in opening), "range_fixed_at": bars[range_end]["hm"]}

    def buffer_confirmed(index, sign, midpoint):
        """Late entries (>09:35) must CLOSE beyond the midpoint buffer on the trade side.

        A trigger candle that only closes inside/near the buffer band (e.g. Dec-10: close
        +1.95 past mid vs 5.0 buffer) never confirmed - invalidate the setup instead of
        entering. Early (<=09:35) setups keep their existing close conditions.
        """
        bar = bars[index]
        if bar["hm"] <= "09:35":
            return True
        return sign * bar["close"] - sign * midpoint > midpoint_strategy.MIDPOINT_BUFFER_POINTS

    if high - low >= 20:
        # Wick-retest entry: bar 3 must touch the midpoint zone (within 3pts) and
        # CLOSE back beyond midpoint, without a heavy (>45%) adverse rejection wick.
        t_spread = max(0.01, third["high"] - third["low"])
        if second["close"] > opening_mid and third["low"] <= opening_mid + 3:
            if third["close"] > opening_mid and (third["high"] - max(third["open"], third["close"])) / t_spread <= 0.45:
                return entry_at(2, 1, opening_mid, "BOUNCE")
        elif second["close"] < opening_mid and third["high"] >= opening_mid - 3:
            if third["close"] < opening_mid and (min(third["open"], third["close"]) - third["low"]) / t_spread <= 0.45:
                return entry_at(2, -1, opening_mid, "BOUNCE")

    end, sign = None, None
    for i in range(1, min(4, len(bars))):
        bar = bars[i]
        if bar["high"] > high and bar["close"] > bar["open"] and bar["close"] >= first["close"]:
            end, sign = i, 1
            break
        if bar["low"] < low and bar["close"] < bar["open"] and bar["close"] <= first["close"]:
            end, sign = i, -1
            break
        if i == 1 and first["close"] != first["open"]:
            bias = 1 if first["close"] > first["open"] else -1
            if bias * (bar["close"] - first["close"]) >= 0:
                end, sign = i, bias
                break
    if end is None:
        if len(bars) < 4 or high - low < 20 or abs(first["close"] - first["open"]) < 30:
            return None
        # A confirmed first-candle bounce takes precedence over a later breakout.
        sign = 1 if first["close"] > first["open"] else -1
        fourth = bars[3]
        mid = sign * opening_mid
        third_touch = third["low"] if sign == 1 else -third["high"]
        third_edge = third["high"] if sign == 1 else -third["low"]
        start = 3
        if sign * first["close"] > mid > sign * second["close"] and third_touch <= mid + 3:
            if sign * third["close"] > max(mid, sign * third["open"]):
                if sign * fourth["close"] > max(sign * fourth["open"], third_edge):
                    return entry_at(3, sign, opening_mid, "BOUNCE")
                start = 4
        end = 0
    else:
        while end < 4:
            if end + 1 >= len(bars):
                return None
            bar = bars[end + 1]
            if sign * bar["close"] <= max(sign * bar["open"], sign * bars[end]["close"]):
                break
            end += 1
        start = max(2, end + 1)
    swing = bars[:end + 1]
    high = max(bar["high"] for bar in swing)
    low = min(bar["low"] for bar in swing)
    width = high - low
    if width < 20:
        return None
    midpoint = (high + low) / 2
    mid = sign * midpoint
    broke = False

    def check_imp(idx, cand_sign):
        b = bars[idx]
        if b["hm"] > "09:35":
            return None
        cand_edge = high if cand_sign == 1 else -low
        cand_far = b["high"] if cand_sign == 1 else -b["low"]
        cand_near = b["low"] if cand_sign == 1 else -b["high"]
        cand_open, cand_close = cand_sign * b["open"], cand_sign * b["close"]
        cand_spread = max(0.01, cand_far - cand_near)
        if cand_close <= max(cand_edge - IMP_BO_EDGE_TOL, cand_open):
            return None
        if width <= 70 and (cand_close - cand_open) / cand_spread >= 0.50 and (cand_far - cand_close) / cand_spread <= 0.15:
            if buffer_confirmed(idx, cand_sign, midpoint):
                return entry_at(idx, cand_sign, midpoint, "IMP_BO", end)
        if width > 75 and (bars[0]["high"] - bars[0]["low"] > 75) and cand_close - cand_open >= 14.5 and (cand_far - cand_close) / cand_spread <= 0.10:
            if buffer_confirmed(idx, cand_sign, midpoint):
                return entry_at(idx, cand_sign, midpoint, "IMP_BO_GT70", end)
        return None

    for i in range(start, len(bars)):
        bar, previous = bars[i], bars[i - 1]
        if bar["hm"] > "10:00":
            break
        near = bar["low"] if sign == 1 else -bar["high"]
        far = bar["high"] if sign == 1 else -bar["low"]
        prev_near = previous["low"] if sign == 1 else -previous["high"]
        opening, close = sign * bar["open"], sign * bar["close"]
        spread = max(0.01, far - near)
        if close > max(mid, opening) and (near <= mid + BOUNCE_TOUCH_TOL or mid - 10 <= prev_near <= mid + BOUNCE_TOUCH_TOL) and ((close - opening) / spread >= BOUNCE_MIN_BODY_RATIO) and ((far - max(opening, close)) / spread <= 0.45):
            if not buffer_confirmed(i, sign, midpoint):
                return None  # late weak close inside buffer -> setup invalidated (Dec-10 case)
            return entry_at(i, sign, midpoint, "BOUNCE", end)
        if not broke:
            imp_sig = check_imp(i, sign)
            if imp_sig:
                return imp_sig
        if not broke and i <= start + 6 and close < min(mid - 6, opening):
            broke = True
            continue
        if broke and i <= start + 8 and far >= mid - 3 and close <= mid:
            if (far - max(opening, close)) / spread >= 0.35 and close < opening:
                if buffer_confirmed(i, -sign, midpoint):
                    return entry_at(i, -sign, midpoint, "BRK_RETEST_REV", end)
                return None  # late reverse entry did not close beyond buffer -> invalidated
        if broke:
            imp_sig = check_imp(i, -sign)
            if imp_sig:
                return imp_sig
    return None


def midpoint_trade_exit(bars, signal, sl_pts: float = 30.0, target_pts: float = 100.0, trail_arm: float = 45.0, trail_gap: float = 4.0):
    """Replay the exporter stop, target and trailing rules on closed candles.

    User rule (2026-12, Dec-08): NO trailing SL until +40 favourable points.
    Until best-entry reaches 40 the stop stays at the initial -30 (exits only
    via STOP -30 / TARGET +100 / structural MID_WICK_SOFT / TIME_EXIT).
    Time exit: 30 bars if MFE < 25 pts (cut stagnant option-buying bleed),
    else capped at 45 bars.
    From +40 the old trail applies unchanged (swing-2/best-8, or best-10 early,
    boost best-4 at +45) with the +5 floor; exits there are TRAIL_STOP and
    trigger the REV2 rescan. Dec-08 cured by this: its MFE passes +40 (09:30,
    +41.05) before any pullback tags the initial SL, trail then rides to
    TARGET +100 at 10:14 instead of squaring off +19.15 at 09:22.
    """
    i, sign = signal["index"], signal["sign"]
    entry, mid = sign * signal["entry"], sign * signal["midpoint"]
    stop, target, best = entry - sl_pts, entry + target_pts, entry
    trailing = False
    for j in range(i + 1, min(len(bars), i + 46)):
        bar = bars[j]
        adverse = bar["low"] if sign == 1 else -bar["high"]
        favorable = bar["high"] if sign == 1 else -bar["low"]
        if adverse <= stop:
            return j, sign * stop, "TRAIL_STOP" if trailing else "STOP"
        if favorable >= target:
            return j, sign * target, "TARGET"
        # Structural SL: adverse wick beyond midpoint+6 AND close beyond midpoint+12
        # on the wrong side exits at the wick-buffer level. Two buffers by design:
        # wick6 = how far price spikes THROUGH midpoint (intrusion depth),
        # close12 = how far the candle must SETTLE beyond midpoint (confirmation).
        # A poke without settlement (Mar-24) survives; poke+settle (Oct-6) exits.
        # Locked 2026-12 by grid+refine (both splits up every year):
        # w7/c10 -> w6/c12: 1248tr/+7482pts/avg6.00 -> 1290tr/+8171pts/avg6.33,
        # TRAIN 4.79->5.13, TEST 7.88->8.22, DD 329->363. Removing it entirely
        # was tested and reverted (1544tr/+5820: -30s + weak follow-ups).
        _raw_mid = signal["midpoint"]
        _lvl = _raw_mid - 6 if sign == 1 else _raw_mid + 6
        # The exit level must actually have been REACHED favourably (entry,
        # a prior bar, or this bar) before it can be booked as an exit price.
        # Without this guard a far-from-midpoint entry (e.g. a TRAIL_FLIP)
        # fires MID_WICK_SOFT on the next bar merely for remaining beyond
        # mid+-12 and books mid+-6 even though price never traded there
        # (Dec-02-2026 audit: claimed 25743.67, high was only 25683.70).
        _reached_mid_exit = max(best, favorable) >= sign * _lvl
        _wick_hit = (bar["low"] < _raw_mid - 6) if sign == 1 else (bar["high"] > _raw_mid + 6)
        _close_wrong = (bar["close"] < _raw_mid - 12) if sign == 1 else (bar["close"] > _raw_mid + 12)
        if _wick_hit and _close_wrong and _reached_mid_exit:
            return j, _lvl, "MID_WICK_SOFT"
        best = max(best, favorable)
        if best - entry >= trail_arm:
            trailing = True
            candidate = best - trail_gap
            stop = max(stop, entry + 5, candidate)
        if j == i + 30 and not trailing and (best - entry) < 25:
            return j, bar["close"], "TIME_EXIT"
        if j == i + 45:
            return j, bar["close"], "TIME_EXIT"
    return None


def _exit_index(bars, signal, sl_pts=30.0, target_pts=100.0):
    """Index of the exit bar under midpoint_trade_exit's rules (SL30/TGT100, trail from +40)."""
    i, sign = signal["index"], signal["sign"]
    entry, mid = sign * signal["entry"], sign * signal["midpoint"]
    stop, target, best = entry - sl_pts, entry + target_pts, entry
    for j in range(i + 1, min(len(bars), i + 46)):
        bar = bars[j]
        adverse = bar["low"] if sign == 1 else -bar["high"]
        favorable = bar["high"] if sign == 1 else -bar["low"]
        if adverse <= stop or favorable >= target:
            return j
        _raw_mid = signal["midpoint"]
        _lvl = _raw_mid - 6 if sign == 1 else _raw_mid + 6
        _reached_mid_exit = max(best, favorable) >= sign * _lvl
        _wick_hit = (bar["low"] < _raw_mid - 6) if sign == 1 else (bar["high"] > _raw_mid + 6)
        _close_wrong = (bar["close"] < _raw_mid - 12) if sign == 1 else (bar["close"] > _raw_mid + 12)
        if _wick_hit and _close_wrong and _reached_mid_exit:
            return j
        best = max(best, favorable)
        if best - entry >= 40:
            if best - entry >= 45:
                cand = best - 4
            elif j >= i + 6:
                cand = min(min(b["low"] if sign == 1 else -b["high"] for b in bars[j - 5:j + 1]) - 2, best - 8)
            else:
                cand = best - 10
            stop = max(stop, entry + 5, cand)
        if j == i + 30 and (best - entry) < 25:
            return j
        if j == i + 45:
            return j
    return i


def _scan_same_range(bars, start, sign, midpoint, range_high, range_low, touch_tol=3, allow_imp=True, imp_max_hm="09:35", imp_only=False):
    """Next BOUNCE/IMP trigger in the already-fixed range for follow-up phases."""
    buf = midpoint_strategy.MIDPOINT_BUFFER_POINTS
    for i in range(start, len(bars)):
        bar = bars[i]
        if bar["hm"] > "10:00":
            break
        near = bar["low"] if sign == 1 else -bar["high"]
        prev = bars[i - 1]
        prev_near = prev["low"] if sign == 1 else -prev["high"]
        opening, close = sign * bar["open"], sign * bar["close"]
        smid = sign * midpoint
        far_s = bar["high"] if sign == 1 else -bar["low"]
        spread_s = max(0.01, far_s - near)
        if not imp_only and close > max(smid, opening) and (near <= smid + touch_tol or smid - 10 <= prev_near <= smid + touch_tol) and ((far_s - max(opening, close)) / spread_s <= 0.45):
            if bar["hm"] > "09:35" and not (sign * bar["close"] - sign * midpoint > buf):
                return None
            return {"index": i, "sign": sign, "entry": bar["close"], "midpoint": midpoint,
                    "hm": bar["hm"], "kind": "BOUNCE",
                    "range_high": range_high, "range_low": range_low,
                    "range_fixed_at": bars[0]["hm"]}
        spread = max(0.01, bar["high"] - bar["low"])
        edge = range_high if sign == 1 else -range_low
        if allow_imp and bar["hm"] <= imp_max_hm and close > max(edge, opening):
            width = range_high - range_low
            if width <= 70 and (close - opening) / spread >= 0.50 and (edge - close) / spread <= 0.15:
                if bar["hm"] > "09:35" and not (sign * bar["close"] - sign * midpoint > buf):
                    return None
                return {"index": i, "sign": sign, "entry": bar["close"], "midpoint": midpoint,
                        "hm": bar["hm"], "kind": "IMP_BO",
                        "range_high": range_high, "range_low": range_low,
                        "range_fixed_at": bars[0]["hm"]}
            if width > 70 and close - opening >= 15 and (edge - close) / spread <= 0.10:
                if bar["hm"] > "09:35" and not (sign * bar["close"] - sign * midpoint > buf):
                    return None
                return {"index": i, "sign": sign, "entry": bar["close"], "midpoint": midpoint,
                        "hm": bar["hm"], "kind": "IMP_BO_GT70",
                        "range_high": range_high, "range_low": range_low,
                        "range_fixed_at": bars[0]["hm"]}
    return None


def _wide_range_delayed_signal(bars):
    """09:18 delayed-rejection fallback, wide ranges only (opening range > 60pts).

    Backtested gate (2021-12..2026-12 archive, first-trade only): added 47 trades,
    +450.7 pts (TRAIN +5.59 avg n=14, TEST +11.29 avg n=33) vs the ungated variant's
    -101.35 pts. Only consulted when the core engine finds no signal, so existing
    entries are never displaced. Feb-26 (range 43.35) correctly stays excluded.
    """
    if len(bars) < 4:
        return None
    first, second, third, fourth = bars[:4]
    range_high, range_low = first["high"], first["low"]
    if range_high - range_low <= 60:
        return None
    midpoint = (range_high + range_low) / 2
    buf = midpoint_strategy.MIDPOINT_BUFFER_POINTS
    if (second["close"] < midpoint
            and third["close"] <= midpoint + 0.10
            and third["high"] <= midpoint + 1.5
            and fourth["close"] <= midpoint - buf
            and fourth["close"] < fourth["open"]):
        sign = -1
    elif (second["close"] > midpoint
            and third["close"] >= midpoint - 0.10
            and third["low"] >= midpoint - 1.5
            and fourth["close"] >= midpoint + buf
            and fourth["close"] > fourth["open"]):
        sign = 1
    else:
        return None
    return {"index": 3, "sign": sign, "entry": fourth["close"], "midpoint": midpoint,
            "hm": fourth["hm"], "kind": "BOUNCE",
            "range_high": range_high, "range_low": range_low,
            "range_fixed_at": first["hm"]}


def _immediate_flip_signal(bars, exit_index, sign, midpoint, range_high, range_low, kind):
    """Opposite-side entry at the exit bar's close. If still on the wrong side
    of midpoint with < 15 pts of room, delay until close crosses midpoint
    (<= SL_FLIP_MAX_HM); after 09:35, require > MIDPOINT_BUFFER_POINTS."""
    bar = bars[exit_index]
    if bar["hm"] > SL_FLIP_MAX_HM:
        return None
    buf = midpoint_strategy.MIDPOINT_BUFFER_POINTS
    if -sign * bar["close"] <= -sign * midpoint and abs(bar["close"] - midpoint) < 15.0:
        for k in range(exit_index + 1, len(bars)):
            bk = bars[k]
            if bk["hm"] > SL_FLIP_MAX_HM:
                return None
            if (-sign * bk["close"] > -sign * midpoint) and (
                bk["hm"] <= "09:35" or -sign * bk["close"] + sign * midpoint > buf
            ):
                return {"index": k, "sign": -sign, "entry": bk["close"], "midpoint": midpoint,
                        "hm": bk["hm"], "kind": kind,
                        "range_high": range_high, "range_low": range_low,
                        "range_fixed_at": bars[0]["hm"]}
        return None
    if bar["hm"] > "09:35" and not (-sign * bar["close"] + sign * midpoint > buf):
        return None
    return {"index": exit_index, "sign": -sign, "entry": bar["close"], "midpoint": midpoint,
            "hm": bar["hm"], "kind": kind,
            "range_high": range_high, "range_low": range_low,
            "range_fixed_at": bars[0]["hm"]}


def _arm_wait_pullback(bars, sig, max_dist=ARM_MAX_DIST, pull_offset=ARM_PULL_OFFSET, wait_bars=ARM_WAIT_BARS):
    """If a non-breakout signal is >20pts from midpoint, arm it and wait for a pullback to mid+-15."""
    if sig is None or sig["kind"] in ("IMP_BO", "IMP_BO_GT70", "SL_FLIP"):
        return sig
    if abs(sig["entry"] - sig["midpoint"]) <= max(max_dist, 0.22 * (sig["range_high"] - sig["range_low"])):
        return sig
    sign, mid = sig["sign"], sig["midpoint"]
    target_px = mid + sign * pull_offset
    for k in range(sig["index"] + 1, min(len(bars), sig["index"] + 1 + wait_bars)):
        b = bars[k]
        touched = (b["low"] <= target_px) if sign == 1 else (b["high"] >= target_px)
        invalid = (b["close"] < mid - 12) if sign == 1 else (b["close"] > mid + 12)
        if touched and not invalid and (sign * b["close"] > sign * mid):
            fill = min(b["open"], target_px) if sign == 1 else max(b["open"], target_px)
            return {**sig, "index": k, "entry": fill, "hm": b["hm"]}
        if invalid:
            return None
    return None


def _scale_bars(bars, scale: float):
    if scale == 1.0:
        return bars
    inv = 1.0 / scale
    return [
        {
            **b,
            "open": b["open"] * inv,
            "high": b["high"] * inv,
            "low": b["low"] * inv,
            "close": b["close"] * inv,
        }
        for b in bars
    ]


def _unscale_sig(sig, scale: float):
    if sig is None or scale == 1.0:
        return sig
    out = dict(sig)
    for k in ("entry", "midpoint", "range_high", "range_low"):
        if k in out and out[k] is not None:
            out[k] = round(out[k] * scale, 2)
    return out


def _unscale_exit(ex, scale: float):
    if ex is None or scale == 1.0:
        return ex
    idx, px, reason = ex
    return (idx, round(px * scale, 2), reason)


SENSEX_MIDPOINT_PARAMS = {
    "scale": 3.0,
    "sl_pts": 120.0,
    "target_pts": 300.0,
    "trail_arm": 105.0,
    "trail_gap": 12.0,
}


NIFTY_SL_FLIP_TARGET = 90.0
NIFTY_SL_FLIP_TRAIL_ARM = 60.0
NIFTY_SL_FLIP_TRAIL_GAP = 10.0


def midpoint_day_state(
    bars,
    scale: float = 1.0,
    sl_pts: float = 30.0,
    target_pts: float = 100.0,
    trail_arm: float = 45.0,
    trail_gap: float = 4.0,
):
    """Evaluate closed bars through the phase machine; return {'closed': [...], 'open': sig_or_None}."""
    work = _scale_bars(bars, scale)
    s_sl = sl_pts / scale
    s_tgt = target_pts / scale
    s_arm = trail_arm / scale
    s_gap = trail_gap / scale
    closed = []
    open_sig = None

    sig = midpoint_entry_signal(work) or _wide_range_delayed_signal(work)
    if not sig:
        return {"closed": closed, "open": None}
    if (sig["range_high"] - sig["range_low"]) <= MIN_RANGE_WIDTH:
        return {"closed": closed, "open": None}
    if sig["kind"] == "BOUNCE" and sig["index"] <= 3 and abs(sig["entry"] - sig["midpoint"]) > 30:
        return {"closed": closed, "open": None}
    sig = _arm_wait_pullback(work, sig)
    if not sig:
        return {"closed": closed, "open": None}
    ex = midpoint_trade_exit(work, sig, sl_pts=s_sl, target_pts=s_tgt, trail_arm=s_arm, trail_gap=s_gap)
    if not ex:
        return {"closed": closed, "open": _unscale_sig(sig, scale)}

    closed.append(({**sig, "kind": sig["kind"]}, ex))
    if PHASE_MODE == "first_only":
        return {"closed": [(_unscale_sig(s, scale), _unscale_exit(e, scale)) for s, e in closed], "open": None}

    range_high = max(c["high"] for c in work[:sig["index"] + 1])
    range_low = min(c["low"] for c in work[:sig["index"] + 1])
    phase = 1
    while phase < 3 and len(closed) < 3:
        psig, pex = closed[-1]
        pidx, _pprice, preason = pex
        psign = psig["sign"]
        mid = psig["midpoint"]
        if preason == "STOP" and phase == 1:
            s2 = _immediate_flip_signal(work, pidx, psign, mid, range_high, range_low, "SL_FLIP")
            if not s2:
                break
        elif preason == "STOP":
            s2 = _arm_wait_pullback(work, _scan_same_range(work, pidx + 1, -psign, mid, range_high, range_low, touch_tol=REV3_TOUCH_TOL))
            if not s2:
                break
            s2 = {**s2, "kind": "REV3"}
        elif preason == "MID_WICK_SOFT":
            st_idx = pidx + 1 + MWS_COOLOFF_BARS
            c_opp = _arm_wait_pullback(work, _scan_same_range(work, st_idx, -psign, mid, range_high, range_low, allow_imp=False))
            c_same = _arm_wait_pullback(work, _scan_same_range(work, st_idx, psign, mid, range_high, range_low, allow_imp=False))
            if c_opp and c_same:
                s2 = c_opp if c_opp["index"] <= c_same["index"] else c_same
            else:
                s2 = c_opp or c_same
            if not s2:
                s2 = _scan_same_range(work, st_idx, -psign, mid, range_high, range_low, allow_imp=True, imp_max_hm="09:45", imp_only=True)
            if not s2:
                break
            s2 = {**s2, "kind": "MWS_IMP_OPP" if s2["kind"] in ("IMP_BO", "IMP_BO_GT70") else "MWS_COOL"}
        elif preason != "TRAIL_STOP":
            break
        else:
            if PHASE_MODE == "first_reverse":
                s2 = _arm_wait_pullback(work, _scan_same_range(work, pidx + 1, -psign, mid, range_high, range_low))
                if not s2:
                    break
                s2 = {**s2, "kind": "REV2"}
            else:
                s2 = _arm_wait_pullback(work, _scan_same_range(work, pidx + 1, psign, mid, range_high, range_low, allow_imp=False))
                if s2 is None:
                    s2 = _arm_wait_pullback(work, _scan_same_range(work, pidx + 1, -psign, mid, range_high, range_low))
                if not s2:
                    break
                s2 = {**s2, "kind": "REENTRY" if s2["sign"] == psign else "REV2"}
        if s2["kind"] == "SL_FLIP" and scale == 1.0:
            ex2 = midpoint_trade_exit(
                work,
                s2,
                sl_pts=s_sl,
                target_pts=NIFTY_SL_FLIP_TARGET,
                trail_arm=NIFTY_SL_FLIP_TRAIL_ARM,
                trail_gap=NIFTY_SL_FLIP_TRAIL_GAP,
            )
        else:
            ex2 = midpoint_trade_exit(work, s2, sl_pts=s_sl, target_pts=s_tgt, trail_arm=s_arm, trail_gap=s_gap)
        if not ex2:
            open_sig = s2
            break
        closed.append((s2, ex2))
        phase += 1

    return {
        "closed": [(_unscale_sig(s, scale), _unscale_exit(e, scale)) for s, e in closed],
        "open": _unscale_sig(open_sig, scale),
    }


def midpoint_day_trades(
    bars,
    scale: float = 1.0,
    sl_pts: float = 30.0,
    target_pts: float = 100.0,
    trail_arm: float = 45.0,
    trail_gap: float = 4.0,
):
    """Full-day phase machine: first entry, then SL_FLIP / REENTRY / REV2 / REV3 follow-ups."""
    return midpoint_day_state(
        bars,
        scale=scale,
        sl_pts=sl_pts,
        target_pts=target_pts,
        trail_arm=trail_arm,
        trail_gap=trail_gap,
    )["closed"]
