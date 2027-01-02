"""Shared thread-safe Kotak Neo 1m Futures bar & spot quote cache for Order Flow engines.

Prevents both `vwap_cvd_b1m_runner` and `orderflow_runner` from hitting Kotak Neo's
`historical_data` endpoint concurrently every 20s (which triggers transient `(0)` API errors).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import pandas as pd

logger = logging.getLogger("engine.orderflow_feed")

_LOCK = threading.Lock()
_BAR_CACHE: dict[tuple[str, str], tuple[float, pd.DataFrame]] = {}
_QUOTE_CACHE: dict[str, tuple[float, float, dict]] = {}
_OI_MAP: dict[tuple[str, str], dict[str, float]] = {}


def _extract_oi(item: dict) -> Optional[float]:
    for key in ("oi", "open_interest", "openInterest", "OI"):
        val = item.get(key)
        if val is not None and str(val).strip() != "":
            try:
                f = float(val)
                if f > 0:
                    return f
            except Exception:
                pass
    return None


def record_live_oi(token: str, day: str, hm: str, oi: float) -> None:
    """Record a live OI reading for token/day/HH:MM (thread-safe)."""
    if oi <= 0 or not hm:
        return
    with _LOCK:
        bucket = _OI_MAP.setdefault((str(token), str(day)), {})
        bucket[hm[:5]] = float(oi)


def attach_live_oi(df: pd.DataFrame, token: str, day: str) -> pd.DataFrame:
    """Ensure DataFrame has an OI column populated from historical OI or live sampled OI."""
    if df.empty:
        return df
    out = df.copy()
    if "OI" in out.columns and (pd.to_numeric(out["OI"], errors="coerce").fillna(0.0) > 0).any():
        return out
    with _LOCK:
        bucket = dict(_OI_MAP.get((str(token), str(day)), {}))
    if not bucket or "Timestamp" not in out.columns:
        return out
    hms = out["Timestamp"].astype(str).str.slice(11, 16)
    mapped = hms.map(bucket)
    if mapped.notna().any():
        out["OI"] = mapped.ffill().fillna(0.0)
    return out


def fetch_futures_1m_bars(
    client,
    token: str,
    day: str,
    *,
    ttl_sec: float = 15.0,
    retries: int = 2,
) -> pd.DataFrame:
    """Return today's 1m Futures OHLCV(+OI) DataFrame, shared across all Order Flow runners."""
    key = (str(token), str(day))
    with _LOCK:
        now = time.time()
        cached = _BAR_CACHE.get(key)
        if cached is not None and (now - cached[0]) < ttl_sec and not cached[1].empty:
            return cached[1].copy()

        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                res = client.historical_data(
                    neosymbol=f"nse_fo|{token}",
                    interval="1min",
                    from_date=day,
                    to_date=day,
                )
                candles = (res or {}).get("data", {}).get("candles", []) if isinstance(res, dict) else []
                if candles:
                    df = pd.DataFrame([
                        {
                            "Timestamp": r[0][:19].replace("T", " "),
                            "Open": float(r[1]),
                            "High": float(r[2]),
                            "Low": float(r[3]),
                            "Close": float(r[4]),
                            "Volume": float(r[5]),
                            **({"OI": float(r[6])} if len(r) >= 7 else {}),
                        }
                        for r in candles if len(r) >= 6
                    ]).drop_duplicates("Timestamp", keep="last").sort_values("Timestamp")
                    _BAR_CACHE[key] = (time.time(), df)
                    return attach_live_oi(df, str(token), str(day))
                return attach_live_oi(cached[1].copy(), str(token), str(day)) if cached is not None else pd.DataFrame()
            except Exception as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(0.8 * (attempt + 1))

        if last_exc is not None:
            msg = str(last_exc).strip()
            if msg in ("(0)", "0", ""):
                logger.warning(f"[ORDERFLOW_FEED] Transient Kotak timeout/drop ({type(last_exc).__name__}: {msg}) — serving cached bars")
            else:
                logger.warning(f"[ORDERFLOW_FEED] historical_data error ({type(last_exc).__name__}): {msg}")
        return cached[1].copy() if cached is not None else pd.DataFrame()


def fetch_spot_and_fut_quote(
    client,
    token: str,
    *,
    ttl_sec: float = 10.0,
) -> tuple[Optional[float], dict]:
    """Shared lightweight Spot LTP + Futures top-of-book depth snapshot."""
    key = str(token)
    with _LOCK:
        now = time.time()
        cached = _QUOTE_CACHE.get(key)
        if cached is not None and (now - cached[0]) < ttl_sec:
            return cached[1], dict(cached[2])
        try:
            q = client.quotes([
                {"instrument_token": "Nifty 50", "exchange_segment": "nse_cm"},
                {"instrument_token": str(token), "exchange_segment": "nse_fo"},
            ])
            spot_ltp: Optional[float] = None
            depth: dict = {}
            if isinstance(q, list):
                for item in q:
                    if not isinstance(item, dict):
                        continue
                    if "Nifty" in str(item.get("display_symbol", "")) and item.get("exchange") == "nse_cm":
                        if item.get("ltp"):
                            spot_ltp = float(item["ltp"])
                    elif str(item.get("exchange_token", "")) == str(token):
                        dp = item.get("depth") or {}
                        buys, sells = dp.get("buy") or [], dp.get("sell") or []
                        depth = {
                            "bid": float(buys[0]["price"]) if buys else "",
                            "ask": float(sells[0]["price"]) if sells else "",
                        }
                        live_oi = _extract_oi(item)
                        if live_oi is not None:
                            depth["oi"] = live_oi
            if spot_ltp is not None:
                _QUOTE_CACHE[key] = (time.time(), spot_ltp, depth)
                return spot_ltp, dict(depth)
        except Exception:
            pass
        if cached is not None:
            return cached[1], dict(cached[2])
        return None, {}
