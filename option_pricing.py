"""Live Option Pricing Module for Kotak Neo.

Fetches real-time LTP and nearest weekly trading symbol for NIFTY/SENSEX options
directly from the Kotak Neo exchange feed.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from broker_kotak import get_kotak_client, reconnect_kotak_client

logger = logging.getLogger("option_pricing")

_SCRIP_CACHE: Dict[str, Dict[str, Any]] = {}
_QUOTE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_QUOTE_TTL_SEC: float = 2.5
_SCRIP_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="scrip_lookup")


def clear_scrip_cache() -> None:
    """Clear daily scrip token cache (e.g., on midnight rollover)."""
    _SCRIP_CACHE.clear()
    _QUOTE_CACHE.clear()


def _expiry_cache_tag(expiry_date: Optional[str], expiry_mode: Optional[str] = None) -> str:
    """Build cache tag incorporating EXPIRY_MODE and ROLLOVER_DTE when expiry_date is omitted."""
    if expiry_date:
        return expiry_date
    mode = (expiry_mode or os.getenv("EXPIRY_MODE", "WEEKLY")).strip().upper() or "WEEKLY"
    if mode == "MONTHLY":
        try:
            dte = int(float(os.getenv("ROLLOVER_DTE", "2") or 2))
        except Exception:
            dte = 2
        return f"monthly_r{max(0, dte)}"
    return "nearest"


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
    if mode == "MONTHLY":
        if rollover_dte is None:
            try:
                dte_cut = max(0, int(float(os.getenv("ROLLOVER_DTE", "2") or 2)))
            except Exception:
                dte_cut = 2
        else:
            dte_cut = max(0, int(rollover_dte))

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

    return valid[0]


def _get_or_search_scrip(
    client: Any,
    symbol_name: str,
    strike: int,
    opt_type: str,
    expiry_date: Optional[str] = None,
    expiry_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    opt_type = opt_type.upper()
    tag = _expiry_cache_tag(expiry_date, expiry_mode=expiry_mode)
    cache_key = f"{symbol_name}_{strike}_{opt_type}_{tag}"
    scrip_info = _SCRIP_CACHE.get(cache_key)
    if scrip_info:
        return scrip_info

    try:
        exch_seg = "bse_fo" if symbol_name.upper() == "SENSEX" else "nse_fo"
        res = client.search_scrip(
            exchange_segment=exch_seg,
            symbol=symbol_name,
            strike_price=str(strike),
            option_type=opt_type,
        )
        if isinstance(res, list):
            now = datetime.now()
            valid: List[Tuple[datetime, Dict[str, Any]]] = []
            for item in res:
                if str(item.get("pSymbolName", "")).upper() != symbol_name.upper():
                    continue
                if not str(item.get("pTrdSymbol", "")).startswith(symbol_name.upper()):
                    continue
                exp_str = item.get("pExpiryDate")
                try:
                    exp_dt = datetime.strptime(exp_str, "%d%b%Y")
                    if exp_dt.date() >= now.date():
                        valid.append((exp_dt, item))
                except Exception:
                    pass
            if valid:
                valid.sort(key=lambda x: x[0])
                target_exp, target_item = select_target_expiry(
                    valid, now.date(), expiry_date=expiry_date, expiry_mode=expiry_mode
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
    except Exception as exc:
        logger.warning(f"Error searching scrip for {cache_key}: {exc}")
    return None


def get_live_option_ltp(
    symbol_name: str = "NIFTY",
    strike: int = 22500,
    opt_type: str = "CE",
    expiry_date: Optional[str] = None,
    bypass_cache: bool = False,
    expiry_mode: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch real-time market quote for weekly or monthly option contract."""
    opt_type = opt_type.upper()
    cache_key = f"{symbol_name}_{strike}_{opt_type}_{_expiry_cache_tag(expiry_date, expiry_mode=expiry_mode)}"

    now_ts = time.time()
    cached = _QUOTE_CACHE.get(cache_key)
    if not bypass_cache and cached and (now_ts - cached[0] < _QUOTE_TTL_SEC):
        return cached[1]

    client = get_kotak_client()
    if not client:
        return None

    scrip_info = _get_or_search_scrip(client, symbol_name, strike, opt_type, expiry_date, expiry_mode=expiry_mode)
    if not scrip_info:
        return None

    seg = scrip_info.get("exchange_segment", "nse_fo")
    for attempt in range(2):
        try:
            q = client.quotes(
                [{"instrument_token": scrip_info["token"], "exchange_segment": seg}],
                quote_type="ltp",
            )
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
            if allow_reconnect and attempt == 0 and ("disconnected" in err_s or "connection" in err_s or "reset" in err_s):
                reconnect_kotak_client()
                client = get_kotak_client()
                if client:
                    continue
            logger.warning(f"Quote error for {scrip_info['symbol']}: {exc}")
            break

    if cached and (now_ts - cached[0] < 30.0):
        return cached[1]
    return None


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
