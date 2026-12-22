"""Live Option Pricing Module for Kotak Neo.

Fetches real-time LTP and nearest weekly trading symbol for NIFTY/SENSEX options
directly from the Kotak Neo exchange feed.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from broker_kotak import get_kotak_client, reconnect_kotak_client

logger = logging.getLogger("option_pricing")

_SCRIP_CACHE: Dict[str, Dict[str, Any]] = {}
_QUOTE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_HIST_OPT_CACHE: Dict[str, Tuple[str, Dict[str, float]]] = {}
_QUOTE_TTL_SEC: float = 2.5
_SCRIP_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="scrip_lookup")
_NSE_EXPIRY_EPOCH_OFFSET = 315511200


def clear_scrip_cache() -> None:
    """Clear daily scrip token cache (e.g., on midnight rollover)."""
    _SEGMENT_LOADED.clear()
    _SCRIP_CACHE.clear()
    _QUOTE_CACHE.clear()
    _HIST_OPT_CACHE.clear()


def _expiry_cache_tag(
    expiry_date: Optional[str],
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
) -> str:
    """Build cache tag incorporating EXPIRY_MODE and ROLLOVER_DTE when expiry_date is omitted."""
    if expiry_date:
        return expiry_date
    mode = (expiry_mode or os.getenv("EXPIRY_MODE", "WEEKLY")).strip().upper() or "WEEKLY"
    default_dte = "2" if mode == "MONTHLY" else "0"
    if rollover_dte is not None:
        dte = max(0, int(rollover_dte))
    else:
        try:
            dte = int(float(os.getenv("ROLLOVER_DTE", default_dte) or default_dte))
        except Exception:
            dte = int(default_dte)
    prefix = "monthly" if mode == "MONTHLY" else "weekly"
    return f"{prefix}_r{max(0, dte)}"


def is_expiry_day(symbol_name: str = "NIFTY", day_date: Any = None) -> bool:
    """Return True if today (or day_date) is weekly expiry for symbol_name."""
    sym_u = str(symbol_name or "NIFTY").strip().upper()
    if day_date is None:
        now_d = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    elif isinstance(day_date, str):
        now_d = datetime.strptime(day_date[:10], "%Y-%m-%d").date()
    elif isinstance(day_date, datetime):
        now_d = day_date.date()
    else:
        now_d = day_date

    day_iso = now_d.strftime("%Y-%m-%d")
    # Check cached scrips first if available
    prefix = f"{sym_u}_"
    for k, v in list(_SCRIP_CACHE.items()):
        if k.startswith(prefix) and isinstance(v, dict) and v.get("expiry") == day_iso:
            return True

    # Fallback: NIFTY weekly expiry = Tuesday (weekday 1), SENSEX = Thursday (weekday 3)
    return now_d.weekday() == (3 if sym_u == "SENSEX" else 1)


def select_target_expiry(
    valid: List[Tuple[datetime, Dict[str, Any]]],
    now_date: Any,
    expiry_date: Optional[str] = None,
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
) -> Tuple[datetime, Dict[str, Any]]:
    """Select target expiry from sorted (exp_dt, item) contracts (supports WEEKLY or MONTHLY + DTE rollover)."""
    if expiry_date:
        for exp_dt, item in valid:
            if exp_dt.strftime("%Y-%m-%d") == expiry_date:
                return exp_dt, item
        return valid[0]

    mode = (expiry_mode or os.getenv("EXPIRY_MODE", "WEEKLY")).strip().upper() or "WEEKLY"
    default_dte = "2" if mode == "MONTHLY" else "0"
    if rollover_dte is None:
        try:
            dte_cut = max(0, int(float(os.getenv("ROLLOVER_DTE", default_dte) or default_dte)))
        except Exception:
            dte_cut = int(default_dte)
    else:
        dte_cut = max(0, int(rollover_dte))

    if mode == "MONTHLY":
        by_month: Dict[Tuple[int, int], Tuple[datetime, Dict[str, Any]]] = {}
        for exp_dt, item in valid:
            ym = (exp_dt.year, exp_dt.month)
            if ym not in by_month or exp_dt > by_month[ym][0]:
                by_month[ym] = (exp_dt, item)
        monthly = sorted(by_month.values(), key=lambda x: x[0])
        if monthly:
            nearest_dt = monthly[0][0].date()
            if (nearest_dt - now_date).days <= dte_cut and len(monthly) > 1:
                return monthly[1]
            return monthly[0]

    if len(valid) > 1 and (valid[0][0].date() - now_date).days <= dte_cut:
        return valid[1]
    return valid[0]


_SCRIP_LOAD_LOCK = threading.Lock()
_SEGMENT_LOADED: Dict[str, str] = {}  # symbol_name -> YYYY-MM-DD


def _parse_scrip_expiry(value: Any, exchange_segment: str) -> datetime:
    """Read dates formatted by the SDK or raw expiry seconds from the scrip master."""
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%d%b%Y")
    except ValueError:
        pass
    seconds = float(text)
    if exchange_segment == "nse_fo":
        seconds += _NSE_EXPIRY_EPOCH_OFFSET
    return datetime.fromtimestamp(seconds, timezone.utc)


def _load_segment_scrips_fast(client: Any, symbol_name: str) -> int:
    """Load all active CE/PE contracts for symbol_name directly from Kotak's scrip_master CSV in <0.5s."""
    import csv as _csv
    import io as _io

    sym_u = symbol_name.strip().upper()
    today_s = datetime.now().strftime("%Y-%m-%d")
    if _SEGMENT_LOADED.get(sym_u) == today_s:
        return 1

    with _SCRIP_LOAD_LOCK:
        if _SEGMENT_LOADED.get(sym_u) == today_s:
            return 1
        exch_seg = "bse_fo" if sym_u == "SENSEX" else "nse_fo"
        csv_bytes = None
        try:
            from neo_api_client.utils import scrip_cache
            csv_bytes = scrip_cache.read_csv(exch_seg)
        except Exception:
            scrip_cache = None  # type: ignore[assignment]

        if csv_bytes is None:
            try:
                import requests
                csv_url = client.scrip_master(exchange_segment=exch_seg)
                if isinstance(csv_url, str) and csv_url.startswith("http"):
                    resp = requests.get(csv_url, timeout=(3, 5))
                    resp.raise_for_status()
                    csv_bytes = resp.content
                    if scrip_cache is not None:
                        try:
                            scrip_cache.write_csv(exch_seg, csv_bytes)
                        except Exception:
                            pass
            except Exception as exc:
                logger.warning(f"[SCRIP] scrip_master download failed for {exch_seg}: {exc}")
                return 0

        if not csv_bytes:
            return 0

        text = csv_bytes.decode("utf-8", errors="replace")
        reader = _csv.reader(_io.StringIO(text))
        header = next(reader, None)
        if not header:
            return 0
        col = {h.strip(): idx for idx, h in enumerate(header)}
        i_sym_name = col.get("pSymbolName")
        i_trd = col.get("pTrdSymbol")
        i_tok = col.get("pSymbol")
        i_opt = col.get("pOptionType")
        i_exp = col.get("pExpiryDate")
        i_strk = col.get("dStrikePrice;") if "dStrikePrice;" in col else col.get("dStrikePrice")
        if None in (i_sym_name, i_trd, i_tok, i_opt, i_exp, i_strk):
            logger.warning(f"[SCRIP] Unexpected CSV columns in {exch_seg}: {header[:15]}")
            return 0

        now_d = datetime.now().date()
        grouped: Dict[Tuple[int, str], List[Tuple[datetime, Dict[str, Any]]]] = {}
        for row in reader:
            if len(row) <= max(i_sym_name, i_trd, i_tok, i_opt, i_exp, i_strk):
                continue
            if row[i_sym_name].strip().upper() != sym_u:
                continue
            opt_t = row[i_opt].strip().upper()
            if opt_t not in ("CE", "PE"):
                continue
            trd = row[i_trd].strip()
            if not trd.upper().startswith(sym_u):
                continue
            try:
                st_f = float(row[i_strk].strip()) / 100.0
                strike_i = int(round(st_f))
                if strike_i <= 0:
                    continue
                exp_dt = _parse_scrip_expiry(row[i_exp], exch_seg)
                if exp_dt.date() < now_d:
                    continue
            except Exception:
                continue
            item = {
                "pSymbol": row[i_tok].strip(),
                "pTrdSymbol": trd,
                "pSymbolName": sym_u,
                "pExpiryDate": exp_dt.strftime("%d%b%Y"),
            }
            grouped.setdefault((strike_i, opt_t), []).append((exp_dt, item))

        cached_count = 0
        for (strike_i, opt_t), valid in grouped.items():
            valid.sort(key=lambda x: x[0])
            for mode_tag, emode, rdte in (
                (_expiry_cache_tag(None, None), None, None),
                (_expiry_cache_tag(None, "monthly"), "monthly", None),
                ("weekly_r0", "weekly", 0),
            ):
                target_exp, target_item = select_target_expiry(
                    valid, now_d, expiry_date=None, expiry_mode=emode, rollover_dte=rdte
                )
                _SCRIP_CACHE[f"{sym_u}_{strike_i}_{opt_t}_{mode_tag}"] = {
                    "token": str(target_item["pSymbol"]),
                    "symbol": str(target_item["pTrdSymbol"]),
                    "expiry": target_exp.strftime("%Y-%m-%d"),
                    "exchange_segment": exch_seg,
                }
            for exp_dt, item in valid:
                exp_iso = exp_dt.strftime("%Y-%m-%d")
                _SCRIP_CACHE[f"{sym_u}_{strike_i}_{opt_t}_{exp_iso}"] = {
                    "token": str(item["pSymbol"]),
                    "symbol": str(item["pTrdSymbol"]),
                    "expiry": exp_iso,
                    "exchange_segment": exch_seg,
                }
            cached_count += 1

        if cached_count > 0:
            _SEGMENT_LOADED[sym_u] = today_s
        logger.info(f"[SCRIP] Fast-loaded {cached_count} {sym_u} strike/type pairs from {exch_seg} CSV")
        return cached_count


def prewarm_option_scrips(symbol_name: str = "NIFTY") -> int:
    """Cache active contracts without requesting option quotes."""
    client = get_kotak_client()
    return _load_segment_scrips_fast(client, symbol_name) if client else 0


def _get_or_search_scrip(
    client: Any,
    symbol_name: str,
    strike: int,
    opt_type: str,
    expiry_date: Optional[str] = None,
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    opt_type = opt_type.upper()
    tag = _expiry_cache_tag(expiry_date, expiry_mode=expiry_mode, rollover_dte=rollover_dte)
    cache_key = f"{symbol_name}_{strike}_{opt_type}_{tag}"
    scrip_info = _SCRIP_CACHE.get(cache_key)
    if scrip_info:
        return scrip_info

    # Fast in-memory load from Kotak scrip_master CSV (avoids 10-20s search_scrip & FINNIFTY substring bug)
    if _load_segment_scrips_fast(client, symbol_name) > 0:
        scrip_info = _SCRIP_CACHE.get(cache_key)
        if scrip_info:
            return scrip_info

    try:
        exch_seg = "bse_fo" if symbol_name.upper() == "SENSEX" else "nse_fo"
        logger.info(f"[SCRIP] Calling search_scrip {exch_seg} {symbol_name} {strike} {opt_type}")
        res = client.search_scrip(
            exchange_segment=exch_seg,
            # Kotak's SDK uses a regex substring match for pSymbolName.
            symbol=f"^{re.escape(symbol_name.strip().lower())}$",
            strike_price=str(strike),
            option_type=opt_type,
        )
        logger.info(f"[SCRIP] search_scrip returned type={type(res).__name__}")
        if isinstance(res, dict) and isinstance(res.get("data"), list):
            res = res["data"]
        if isinstance(res, list):
            now = datetime.now()
            valid: List[Tuple[datetime, Dict[str, Any]]] = []
            rejected_expiries = []
            for item in res:
                if str(item.get("pSymbolName", "")).strip().upper() != symbol_name.strip().upper():
                    continue
                if not str(item.get("pTrdSymbol", "")).startswith(symbol_name.upper()):
                    continue
                raw_expiry = item.get("pExpiryDate")
                try:
                    exp_dt = _parse_scrip_expiry(raw_expiry, exch_seg)
                except (ValueError, OverflowError, OSError):
                    rejected_expiries.append((raw_expiry, "unreadable"))
                    continue
                if exp_dt.date() >= now.date():
                    valid.append((exp_dt, item))
                else:
                    rejected_expiries.append((raw_expiry, "expired"))
            if valid:
                valid.sort(key=lambda x: x[0].date())
                target_exp, target_item = select_target_expiry(
                    valid, now.date(), expiry_date=expiry_date, expiry_mode=expiry_mode, rollover_dte=rollover_dte
                )
                target_info = {
                    "token": str(target_item.get("pSymbol")),
                    "symbol": str(target_item.get("pTrdSymbol")),
                    "expiry": target_exp.strftime("%Y-%m-%d"),
                    "exchange_segment": exch_seg,
                }
                _SCRIP_CACHE[cache_key] = target_info
                for exp_dt, item in valid:
                    exp_iso = exp_dt.strftime("%Y-%m-%d")
                    _SCRIP_CACHE[f"{symbol_name}_{strike}_{opt_type}_{exp_iso}"] = {
                        "token": str(item.get("pSymbol")),
                        "symbol": str(item.get("pTrdSymbol")),
                        "expiry": exp_iso,
                        "exchange_segment": exch_seg,
                    }
                return target_info
            logger.warning(
                "[SCRIP] No valid expiry for %s (%d rows, rejected expiries: %s)",
                cache_key, len(res), rejected_expiries[:3],
            )
        else:
            logger.warning(f"[SCRIP] Unexpected search_scrip payload for {cache_key}: {str(res)[:180]}")
    except Exception as exc:
        logger.warning(f"Error searching scrip for {cache_key}: {exc}")
    return None


def _nearest_hist_px(bars: Dict[str, float], hhmm: str, max_mins: int = 5) -> float:
    if hhmm in bars:
        return float(bars[hhmm])
    if not bars or ":" not in hhmm:
        return 0.0
    try:
        th, tm = map(int, hhmm.split(":"))
        t_min = th * 60 + tm
        best_px = 0.0
        best_diff = max_mins + 1
        for k, px in bars.items():
            kh, km = map(int, k.split(":"))
            d = abs((kh * 60 + km) - t_min)
            if d < best_diff:
                best_diff = d
                best_px = float(px)
        return best_px
    except Exception:
        return 0.0


def get_historical_option_price(
    symbol_name: str,
    strike: int,
    opt_type: str,
    day: str,
    hhmm: str,
    expiry_mode: Optional[str] = None,
) -> Tuple[str, float]:
    """Fetch historical 1m option close for replay entries/exits via Kotak or Dhan."""
    sym_u = symbol_name.strip().upper()
    opt_u = "CALL" if opt_type.upper() in ("CE", "CALL") else "PUT"
    opt_cepe = "CE" if opt_u == "CALL" else "PE"
    tag = _expiry_cache_tag(None, expiry_mode=expiry_mode)
    hkey = f"{sym_u}_{strike}_{opt_cepe}_{day}_{tag}"

    cached = _HIST_OPT_CACHE.get(hkey)
    if cached is not None:
        return cached[0], _nearest_hist_px(cached[1], hhmm)

    sym_lbl = f"{sym_u} {strike} {opt_cepe}"
    bars: Dict[str, float] = {}

    # 1. Try Kotak Neo historical_data if scrip resolves
    try:
        client = get_kotak_client()
        if client:
            s_info = _get_or_search_scrip(client, sym_u, strike, opt_cepe, expiry_mode=expiry_mode)
            if s_info and s_info.get("token"):
                sym_lbl = s_info.get("symbol") or sym_lbl
                seg = s_info.get("exchange_segment", "bse_fo" if sym_u == "SENSEX" else "nse_fo")
                res = client.historical_data(
                    neosymbol=f"{seg}|{s_info['token']}",
                    interval="1min",
                    from_date=day,
                    to_date=day,
                )
                raw = res.get("data", {}).get("candles", []) if isinstance(res, dict) else []
                for r in raw:
                    if len(r) >= 5:
                        ts = str(r[0])[:19].replace("T", " ")
                        if ts[:10] == day:
                            bars[ts[11:16]] = float(r[4])
    except Exception:
        pass

    # 2. Fallback to Dhan rollingoption if DHAN_ACCESS_TOKEN is configured
    if not bars:
        dhan_tok = os.getenv("DHAN_ACCESS_TOKEN", "").strip()
        if dhan_tok:
            try:
                import requests
                ist = timezone(timedelta(hours=5, minutes=30))
                is_sx = sym_u == "SENSEX"
                mode_u = (expiry_mode or os.getenv("EXPIRY_MODE", "WEEKLY")).strip().upper() or "WEEKLY"
                exp_flag = "MONTH" if mode_u == "MONTHLY" else "WEEK"
                step = 100 if is_sx else 50
                headers = {"Content-Type": "application/json", "access-token": dhan_tok}

                def _fetch_dhan_lbl(lbl: str, ec: int = 1) -> Dict[str, Tuple[float, float]]:
                    payload = {
                        "exchangeSegment": "BSE_FNO" if is_sx else "NSE_FNO",
                        "interval": "1",
                        "securityId": "51" if is_sx else "13",
                        "instrument": "OPTIDX",
                        "expiryFlag": exp_flag,
                        "expiryCode": ec,
                        "strike": lbl,
                        "drvOptionType": opt_u,
                        "requiredData": ["open", "high", "low", "close", "strike"],
                        "fromDate": day,
                        "toDate": day,
                    }
                    resp = requests.post("https://api.dhan.co/v2/charts/rollingoption", json=payload, headers=headers, timeout=12)
                    if resp.status_code != 200:
                        return {}
                    node = (resp.json() or {}).get("data", {}).get("ce" if opt_u == "CALL" else "pe") or {}
                    return {
                        datetime.fromtimestamp(ts, tz=ist).strftime("%H:%M"): (float(c), float(st))
                        for ts, c, st in zip(node.get("timestamp") or [], node.get("close") or [], node.get("strike") or [])
                    }

                atm_map = _fetch_dhan_lbl("ATM", 1)
                if atm_map:
                    # Collect all bars matching exact strike across ATM / ATM±steps
                    for t_k, (c_v, st_v) in atm_map.items():
                        if int(round(st_v)) == int(strike):
                            bars[t_k] = c_v
                    # Also check offset relative to entry hhmm ATM strike
                    ref = atm_map.get(hhmm) or next(iter(atm_map.values()))
                    diff_s = int(round((float(strike) - float(ref[1])) / step))
                    for adj in (diff_s, diff_s - 1, diff_s + 1):
                        if adj != 0 and abs(adj) <= 10:
                            sub_map = _fetch_dhan_lbl(f"ATM{adj:+d}", 1)
                            for t_k, (c_v, st_v) in sub_map.items():
                                if int(round(st_v)) == int(strike) and t_k not in bars:
                                    bars[t_k] = c_v
            except Exception:
                pass

    _HIST_OPT_CACHE[hkey] = (sym_lbl, bars)
    return sym_lbl, _nearest_hist_px(bars, hhmm)


def get_live_option_ltp(
    symbol_name: str = "NIFTY",
    strike: int = 22500,
    opt_type: str = "CE",
    expiry_date: Optional[str] = None,
    bypass_cache: bool = False,
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real-time market quote for weekly or monthly option contract."""
    opt_type = opt_type.upper()
    cache_key = f"{symbol_name}_{strike}_{opt_type}_{_expiry_cache_tag(expiry_date, expiry_mode=expiry_mode, rollover_dte=rollover_dte)}"

    now_ts = time.time()
    cached = _QUOTE_CACHE.get(cache_key)
    if not bypass_cache and cached and (now_ts - cached[0] < _QUOTE_TTL_SEC):
        return cached[1]

    client = get_kotak_client()
    if not client:
        return None

    scrip_info = _get_or_search_scrip(
        client, symbol_name, strike, opt_type, expiry_date, expiry_mode=expiry_mode, rollover_dte=rollover_dte
    )
    if not scrip_info:
        return None

    seg = scrip_info.get("exchange_segment", "nse_fo")
    for attempt in range(2):
        try:
            logger.info(f"[QUOTE] Calling client.quotes {scrip_info['symbol']} ({seg}|{scrip_info['token']})")
            q = client.quotes(
                [{"instrument_token": scrip_info["token"], "exchange_segment": seg}],
                quote_type="ltp",
            )
            logger.info(f"[QUOTE] client.quotes returned {q}")
            if q and isinstance(q, list) and len(q) > 0:
                ltp = float(q[0].get("ltp") or 0.0)
                if ltp > 0:
                    result = {
                        "symbol": scrip_info["symbol"],
                        "token": scrip_info["token"],
                        "expiry": scrip_info["expiry"],
                        "exchange_segment": seg,
                        "ltp": ltp,
                        "bid": ltp,
                        "ask": ltp,
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    _QUOTE_CACHE[cache_key] = (now_ts, result)
                    return result
            break
        except Exception as exc:
            err_s = str(exc).lower()
            if attempt == 0 and ("disconnected" in err_s or "connection" in err_s or "reset" in err_s):
                reconnect_kotak_client()
                client = get_kotak_client()
                if client:
                    continue
            logger.warning(f"Quote error for {scrip_info['symbol']}: {exc}")
            break

    if cached and (now_ts - cached[0] < 30.0):
        return cached[1]
    return None


def resolve_option_symbol(
    symbol_name: str = "NIFTY",
    strike: int = 22500,
    opt_type: str = "CE",
    expiry_date: Optional[str] = None,
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve option trading symbol/token without requiring live quote LTP to succeed."""
    tag = _expiry_cache_tag(expiry_date, expiry_mode, rollover_dte=rollover_dte)
    cached = _SCRIP_CACHE.get(f"{symbol_name}_{strike}_{opt_type.upper()}_{tag}")
    if cached:
        return cached
    client = get_kotak_client()
    if not client:
        return None
    info = _get_or_search_scrip(
        client, symbol_name, strike, opt_type, expiry_date, expiry_mode=expiry_mode, rollover_dte=rollover_dte
    )
    if not info:
        reconnect_kotak_client()
        client = get_kotak_client()
        if client:
            info = _get_or_search_scrip(
                client, symbol_name, strike, opt_type, expiry_date, expiry_mode=expiry_mode, rollover_dte=rollover_dte
            )
    return info


def get_live_option_pair_ltp(
    symbol_name: str = "SENSEX",
    strike: int = 84500,
    expiry_date: Optional[str] = None,
    bypass_cache: bool = False,
    allow_reconnect: bool = True,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Fetch CE & PE option quotes in parallel scrip lookup + single batch quotes() call."""
    if not allow_reconnect:
        from broker_kotak import kotak_token_status
        if not kotak_token_status(auto_login=False).get("valid"):
            return None, None
    client = get_kotak_client()
    if not client:
        return None, None

    now_ts = time.time()
    tag = _expiry_cache_tag(expiry_date)
    ce_key = f"{symbol_name}_{strike}_CE_{tag}"
    pe_key = f"{symbol_name}_{strike}_PE_{tag}"

    try:
        from kotak_ws import get_ws_scrip_ltp, request_ws_scrip
    except Exception:
        get_ws_scrip_ltp = None  # type: ignore[assignment]
        request_ws_scrip = None  # type: ignore[assignment]

    if not bypass_cache:
        s_ce = _SCRIP_CACHE.get(ce_key)
        s_pe = _SCRIP_CACHE.get(pe_key)
        if s_ce and s_pe and get_ws_scrip_ltp is not None:
            w_ce = get_ws_scrip_ltp(s_ce["token"], s_ce.get("exchange_segment", "nse_fo"))
            w_pe = get_ws_scrip_ltp(s_pe["token"], s_pe.get("exchange_segment", "nse_fo"))
            if w_ce and w_pe and float(w_ce.get("ltp") or 0.0) > 0 and float(w_pe.get("ltp") or 0.0) > 0:
                ts_ws = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                return (
                    {
                        "symbol": s_ce["symbol"],
                        "token": s_ce["token"],
                        "expiry": s_ce["expiry"],
                        "exchange_segment": s_ce.get("exchange_segment", "nse_fo"),
                        "ltp": float(w_ce["ltp"]),
                        "bid": float(w_ce["ltp"]),
                        "ask": float(w_ce["ltp"]),
                        "timestamp": w_ce.get("time") or ts_ws,
                    },
                    {
                        "symbol": s_pe["symbol"],
                        "token": s_pe["token"],
                        "expiry": s_pe["expiry"],
                        "exchange_segment": s_pe.get("exchange_segment", "nse_fo"),
                        "ltp": float(w_pe["ltp"]),
                        "bid": float(w_pe["ltp"]),
                        "ask": float(w_pe["ltp"]),
                        "timestamp": w_pe.get("time") or ts_ws,
                    },
                )
        c_ce = _QUOTE_CACHE.get(ce_key)
        c_pe = _QUOTE_CACHE.get(pe_key)
        if c_ce and c_pe and (now_ts - c_ce[0] < _QUOTE_TTL_SEC) and (now_ts - c_pe[0] < _QUOTE_TTL_SEC):
            return c_ce[1], c_pe[1]

    f_ce = _SCRIP_POOL.submit(_get_or_search_scrip, client, symbol_name, strike, "CE", expiry_date)
    f_pe = _SCRIP_POOL.submit(_get_or_search_scrip, client, symbol_name, strike, "PE", expiry_date)
    ce_info = f_ce.result()
    pe_info = f_pe.result()

    tokens = []
    info_by_tok: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    ce_res: Optional[Dict[str, Any]] = None
    pe_res: Optional[Dict[str, Any]] = None
    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    try:
        from kotak_ws import get_ws_scrip_ltp, request_ws_scrip
    except Exception:
        get_ws_scrip_ltp = None  # type: ignore[assignment]
        request_ws_scrip = None  # type: ignore[assignment]

    for opt_t, info in (("CE", ce_info), ("PE", pe_info)):
        if info and info.get("token"):
            tok = info["token"]
            seg = info.get("exchange_segment", "nse_fo")
            if request_ws_scrip is not None:
                request_ws_scrip(seg, tok)
            ws_tick = get_ws_scrip_ltp(tok, seg) if get_ws_scrip_ltp is not None else None
            if ws_tick and float(ws_tick.get("ltp") or 0.0) > 0:
                ltp_ws = float(ws_tick["ltp"])
                res_obj = {
                    "symbol": info["symbol"],
                    "token": tok,
                    "expiry": info["expiry"],
                    "exchange_segment": seg,
                    "ltp": ltp_ws,
                    "bid": ltp_ws,
                    "ask": ltp_ws,
                    "timestamp": ws_tick.get("time") or ts_str,
                }
                _QUOTE_CACHE[f"{symbol_name}_{strike}_{opt_t}_{tag}"] = (now_ts, res_obj)
                if opt_t == "CE":
                    ce_res = res_obj
                else:
                    pe_res = res_obj
                continue
            tokens.append({"instrument_token": tok, "exchange_segment": seg})
            info_by_tok[tok] = (opt_t, info)

    if not tokens:
        return ce_res, pe_res

    for attempt in range(2):
        try:
            q_list = client.quotes(tokens, quote_type="ltp")
            if isinstance(q_list, list):
                ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for item in q_list:
                    tok = str(item.get("exchange_token") or item.get("instrument_token") or "")
                    if tok not in info_by_tok:
                        continue
                    opt_t, info = info_by_tok[tok]
                    ltp = float(item.get("ltp") or 0.0)
                    if ltp > 0:
                        res_obj = {
                            "symbol": info["symbol"],
                            "token": tok,
                            "expiry": info["expiry"],
                            "exchange_segment": info.get("exchange_segment", "nse_fo"),
                            "ltp": ltp,
                            "bid": ltp,
                            "ask": ltp,
                            "timestamp": ts_str,
                        }
                        _QUOTE_CACHE[f"{symbol_name}_{strike}_{opt_t}_{tag}"] = (now_ts, res_obj)
                        if opt_t == "CE":
                            ce_res = res_obj
                        else:
                            pe_res = res_obj
            break
        except Exception as exc:
            err_s = str(exc).lower()
            if allow_reconnect and attempt == 0 and ("disconnected" in err_s or "connection" in err_s or "reset" in err_s):
                reconnect_kotak_client()
                client = get_kotak_client()
                if client:
                    continue
            logger.warning(f"Pair quote error for {symbol_name} {strike}: {exc}")
            break

    return ce_res, pe_res
