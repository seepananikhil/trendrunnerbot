#!/usr/bin/env python3
"""Autonomous Single-Tenant Trading Execution Engine.

Headless orchestrator for a dedicated single-user VM with a whitelisted static IP:
- Loads credentials and runtime flags from .env and portfolio_config.json
- Authenticates with Kotak Neo via TOTP + MPIN (auto-refreshes pre-market)
- Streams live 1-min candles & quotes for NIFTY, SENSEX, and INDIA VIX
- Evaluates Trend Runner & VIX Trap setups with Dual-Confluence & Race Guard
- Executes live Kotak Neo orders (when TRADING_MODE=live) or paper fills
- Enforces hard daily loss limits via Risk Guardian
- Dispatches Telegram alerts & responds to single-user bot commands
"""

from __future__ import annotations

import copy
import csv
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent


def _load_env_file(env_path: Path) -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(env_path)
        return
    except ImportError:
        pass
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file(ROOT / ".env")

IST = timezone(timedelta(hours=5, minutes=30))
DATA_DIR = ROOT / "data"
LIVE_DIR = DATA_DIR / "live"
LOG_DIR = ROOT / "logs"
LIVE_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)
STOP_FILE = ROOT / "STOP_TRADING"
PORTFOLIO_CONFIG_PATH = ROOT / "portfolio_config.json"

# Configure logging (stdout + rotating file)
LOG_LEVEL = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
logging.basicConfig(
    level=LOG_LEVEL,
    format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        RotatingFileHandler(LOG_DIR / "engine.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"),
    ],
)
logger = logging.getLogger("engine")

from broker_kotak import available_kotak_funds, kotak_login, kotak_token_status, place_kotak_order
from market_data import MarketDataStreamer
from option_pricing import clear_scrip_cache, get_live_option_ltp, resolve_option_symbol
from risk_guardian import clear_risk_lock, is_risk_locked, start_risk_guardian
from strategy_engine import TrendRunnerPaperEngine, compute_indicators, get_vix_change_pct
from telegram_bot import start_telegram_bot
from telegram_notifier import dispatch_daily_eod_report, notify_system
from web_panel import start_web_panel
from midpoint_runner import NIFTY_LOT_SIZE, SENSEX_LOT_SIZE, run_midpoint_loop

STOP_EVENT = threading.Event()
LIVE_ENGINES: Dict[str, Any] = {}
BOT_TELEMETRY: Dict[str, Any] = {
    "nifty": {"status": "WAITING", "spot": 0.0, "or_high": 0.0, "or_low": 0.0, "ema20": 0.0, "vix_chg": 0.0, "bar_time": "--:--", "trades_today": 0},
    "sensex": {"status": "WAITING", "spot": 0.0, "or_high": 0.0, "or_low": 0.0, "ema20": 0.0, "vix_chg": 0.0, "bar_time": "--:--", "trades_today": 0},
    "midpoint": {"status": "WAITING", "spot": 0.0, "bar_time": "--:--", "trades_today": 0},
    "midpoint_sensex": {"status": "WAITING", "spot": 0.0, "bar_time": "--:--", "trades_today": 0},
}
DUAL_CONFLUENCE_STATE: Dict[str, Any] = {
    "armed": {},
    "confirmed": None,
    "history": [],
}
DUAL_EXIT_SYNC: Dict[str, Dict[str, Any]] = {}
_STATE_LOCK = threading.Lock()


def today_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def is_live_mode() -> bool:
    return os.getenv("TRADING_MODE", "paper").strip().lower() == "live"


def strategy_is_live(strategy_id: str) -> bool:
    """Effective Paper/Live for one strategy: portfolio_config 'modes' override, else global TRADING_MODE."""
    try:
        import strategy_registry

        return strategy_registry.is_strategy_live(strategy_id, load_portfolio_config())
    except Exception:
        logger.exception("Could not resolve %s execution mode; blocking live entry", strategy_id)
        return False


def any_strategy_live() -> bool:
    from strategy_registry import STRATEGY_CATALOG
    return any(strategy_is_live(item["id"]) for item in STRATEGY_CATALOG)


DATA_PORTFOLIO_CONFIG_PATH = ROOT / "data" / "portfolio_config.json"


def load_portfolio_config() -> dict:
    cfg_path = DATA_PORTFOLIO_CONFIG_PATH if DATA_PORTFOLIO_CONFIG_PATH.exists() else PORTFOLIO_CONFIG_PATH
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"Failed to parse portfolio_config.json: {exc}")
            return {"modes": {key: "paper" for key in ("trend_runner", "midpoint", "midpoint_sensex")}}
    return {
        "trading_instruments": "BOTH",
        "cross_instrument_concurrency": "FIRST_TRIGGERED",
        "require_dual_activation": True,
        "require_dual_ema20_cross": True,
        "dual_activation_window_mins": 60,
        "trailing_mode": "ema200_1m",
        "setups": {"trend_runner": True, "midpoint": True, "midpoint_sensex": True},
    }


def log_live_order_event(
    action: str,
    symbol: str,
    qty: int,
    order_id: str,
    fill_price: float,
    reason: str,
    mode: str,
    pnl_rs: float = 0.0,
    signal_price: float = 0.0,
    slippage: float = 0.0,
    latency_ms: float = 0.0,
    status: str = "FILLED",
) -> None:
    path = LIVE_DIR / f"live_orders_{today_str()}.csv"
    is_new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow([
                "timestamp", "action", "symbol", "qty", "order_id",
                "signal_price", "fill_price", "slippage", "latency_ms",
                "status", "reason", "mode", "pnl_rs",
            ])
        w.writerow([
            datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
            action,
            symbol,
            qty,
            order_id,
            round(signal_price, 2),
            round(fill_price, 2),
            round(slippage, 2),
            round(latency_ms, 1),
            status,
            reason,
            mode,
            round(pnl_rs, 2),
        ])


def check_dual_activation_gate(sym: str, sig: str, t_str: str) -> bool:
    """Concurrency & Dual-Activation Confluence Gate between NIFTY and SENSEX."""
    with _STATE_LOCK:
        port_cfg = load_portfolio_config()
        cross_mode = port_cfg.get("cross_instrument_concurrency", "FIRST_TRIGGERED")
        require_dual = bool(port_cfg.get("require_dual_activation", True))
        window_mins = int(port_cfg.get("dual_activation_window_mins", 60))

        other_sym = "SENSEX" if sym.upper() == "NIFTY" else "NIFTY"
        other_key = other_sym.lower()
        other_sid = "trend_runner" if other_sym == "NIFTY" else "trend_runner_sensex"

        if cross_mode in ("FIRST_TRIGGERED", "DUAL_ACTIVATION_FIRST_TRIGGERED"):
            other_eng = LIVE_ENGINES.get(other_key)
            if other_eng and other_eng.active_position is not None and is_strategy_enabled(other_sid, port_cfg):
                logger.info(f"[{t_str}] [{sym} RACE GATE] {other_sym} already in trade; {sym} blocked.")
                return False

        if require_dual:
            armed = DUAL_CONFLUENCE_STATE["armed"]
            for k in list(armed.keys()):
                try:
                    m_diff = abs((datetime.strptime(t_str, "%H:%M") - datetime.strptime(armed[k]["time"], "%H:%M")).total_seconds()) / 60.0
                    if m_diff > window_mins:
                        del armed[k]
                except Exception:
                    pass

            if other_sym in armed and armed[other_sym]["side"] == sig:
                t_arm = armed[other_sym]["time"]
                m_diff = abs((datetime.strptime(t_str, "%H:%M") - datetime.strptime(t_arm, "%H:%M")).total_seconds()) / 60.0
                if m_diff <= window_mins:
                    conf_event = {
                        "side": sig,
                        "time": t_str,
                        "first_symbol": other_sym,
                        "confirming_symbol": sym,
                        "diff_mins": round(m_diff, 1),
                    }
                    DUAL_CONFLUENCE_STATE["confirmed"] = conf_event
                    DUAL_CONFLUENCE_STATE["history"].append(conf_event)
                    armed.clear()
                    logger.info(f"[{t_str}] [DUAL CONFLUENCE CONFIRMED] {other_sym} + {sym} agree on {sig} (delta {m_diff:.1f}m)")
                    return True

            if other_sym in armed and armed[other_sym]["side"] != sig:
                logger.info(f"[{t_str}] [DUAL DIVERGENCE] {other_sym}={armed[other_sym]['side']} vs {sym}={sig}. Cleared.")
                armed.clear()
                return False

            conf = DUAL_CONFLUENCE_STATE.get("confirmed")
            conf_shadow_ok = bool(conf) and _is_execution_allowed_for_symbol(sym) and (not _is_execution_allowed_for_symbol(str(conf.get("confirming_symbol") or "")))
            if conf and (cross_mode == "CONCURRENT" or conf_shadow_ok) and conf.get("side") == sig and sym.upper() in (conf.get("first_symbol"), conf.get("confirming_symbol")):
                try:
                    c_diff = abs((datetime.strptime(t_str, "%H:%M") - datetime.strptime(conf["time"], "%H:%M")).total_seconds()) / 60.0
                    if c_diff <= window_mins:
                        return True
                except Exception:
                    pass

            if sym not in armed or armed[sym].get("side") != sig:
                armed[sym] = {"side": sig, "time": t_str}
                logger.info(f"[{t_str}] [{sym} DUAL GATE ARMED] {sig} armed; awaiting {other_sym} within {window_mins}m.")
            return False

        return True


def get_pending_dual_entry(sym: str, t_str: str) -> Optional[str]:
    """Allow the first-armed index to enter immediately once the partner confirms Dual Confluence."""
    with _STATE_LOCK:
        conf = DUAL_CONFLUENCE_STATE.get("confirmed")
        if not conf:
            return None
        port_cfg = load_portfolio_config()
        cross_mode = port_cfg.get("cross_instrument_concurrency", "FIRST_TRIGGERED")
        confirming_sym = str(conf.get("confirming_symbol") or "")
        shadow_confirmed = _is_execution_allowed_for_symbol(sym) and (not _is_execution_allowed_for_symbol(confirming_sym))
        if cross_mode != "CONCURRENT" and (not shadow_confirmed):
            return None
        if sym.upper() != str(conf.get("first_symbol") or "").upper():
            return None
        window_mins = int(port_cfg.get("dual_activation_window_mins", 60))
        try:
            dt_now = datetime.strptime(t_str, "%H:%M")
            dt_conf = datetime.strptime(conf["time"], "%H:%M")
            diff_m = (dt_now - dt_conf).total_seconds() / 60.0
            if 0.0 <= diff_m <= window_mins:
                return str(conf.get("side") or "")
        except Exception:
            pass
        return None


def check_dual_ema_cross_exit(sym: str, sig: str, t_str: str, c_1m: float, ema200_1m: float) -> bool:
    """Require sister index to also arm and cross 1m 200-EMA before confirming exit when Dual Activation is enabled."""
    try:
        port_cfg = load_portfolio_config()
        if not (port_cfg.get("require_dual_activation", True) and port_cfg.get("require_dual_ema20_cross", True)):
            return True
        other_sym = "SENSEX" if sym.upper() == "NIFTY" else "NIFTY"
        other_engine = LIVE_ENGINES.get(other_sym.lower())
        if not other_engine or getattr(other_engine, "active_position", None) is None:
            return True

        bar_map = getattr(other_engine, "bar_1m_ema_map", None)
        other_c = None
        other_ema = None
        if isinstance(bar_map, dict):
            # Wait briefly during replay if the sister thread hasn't reached t_str yet
            if t_str not in bar_map:
                deadline = time.time() + 1.5
                while t_str not in bar_map and time.time() < deadline:
                    time.sleep(0.05)
            pair = bar_map.get(t_str)
            if pair is not None:
                other_c, other_ema = pair
        if other_c is None or other_ema is None:
            other_c = getattr(other_engine, "last_1m_close", None)
            other_ema = getattr(other_engine, "last_1m_ema200", None)
        if other_c is None or other_ema is None:
            return True

        other_c = float(other_c)
        other_ema = float(other_ema)
        if other_c == 0.0:
            return True

        from apex_duo_rules import check_ema20_cross, is_ema20_armed
        other_pos = getattr(other_engine, "active_position", None) or {}
        other_armed = is_ema20_armed(other_sym, float(other_pos.get("max_fav") or 0.0))
        other_crossed = check_ema20_cross(other_sym, sig, other_c, other_ema)
        if not (other_armed and other_crossed):
            logger.info(f"[{t_str}] [DUAL EMA HOLD] {sym} crossed 1m 200-EMA, waiting on {other_sym} (armed={other_armed}, crossed={other_crossed}).")
            return False
        return True
    except Exception as exc:
        logger.warning(f"Dual EMA exit check error: {exc}")
        return True


def signal_partner_dual_exit(sym: str, exit_reason: str) -> None:
    """Notify sister index to exit immediately on its next bar when Dual Activation is active."""
    port_cfg = load_portfolio_config()
    if not port_cfg.get("require_dual_activation", True):
        return
    other_sym = "SENSEX" if sym.upper() == "NIFTY" else "NIFTY"
    other_eng = LIVE_ENGINES.get(other_sym.lower())
    if not other_eng or getattr(other_eng, "active_position", None) is None:
        return
    with _STATE_LOCK:
        DUAL_EXIT_SYNC[other_sym] = {
            "trade_num": int(other_eng.active_position.get("trade_num", 1)),
            "reason": f"DUAL_SYNC_{exit_reason}" if not str(exit_reason).startswith("DUAL_SYNC_") else str(exit_reason),
        }


def get_pending_dual_exit(sym: str, trade_num: int) -> Optional[str]:
    """Consume a pending dual-exit signal for sym so both indices exit together."""
    sym_u = sym.upper()
    with _STATE_LOCK:
        ev = DUAL_EXIT_SYNC.get(sym_u)
        if not ev:
            return None
        if int(ev.get("trade_num", 0)) != int(trade_num):
            return None
        DUAL_EXIT_SYNC.pop(sym_u, None)
        return str(ev.get("reason") or "DUAL_SYNC_EXIT")


def _is_realtime_bar(bar_hhmm: str, max_age_mins: int = 3) -> bool:
    """Return True only if bar_hhmm (HH:MM) is within max_age_mins of current IST time."""
    if not bar_hhmm or ":" not in str(bar_hhmm):
        return False
    try:
        now = datetime.now(IST)
        hh, mm = map(int, str(bar_hhmm).strip()[:5].split(":"))
        bar_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        age_mins = abs((now - bar_dt).total_seconds()) / 60.0
        return age_mins <= max_age_mins
    except Exception:
        return False


def _is_execution_allowed_for_symbol(symbol: str) -> bool:
    return True


def make_entry_handler(
    symbol: str,
    lot_size: int,
    strategy_id: str = "trend_runner",
    engine_key: Optional[str] = None,
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
):
    def _on_entry(pos: dict) -> None:
        pos["execution_live"] = strategy_is_live(strategy_id)
        if not pos["execution_live"]:
            return
        if not _is_execution_allowed_for_symbol(symbol):
            logger.info(f"[{symbol}] Dual-confluence shadow leg only (live execution restricted to selected index).")
            return
        if not _is_realtime_bar(str(pos.get("entry_time", ""))):
            logger.info(f"[{symbol}] Skipping live entry on historical replay bar ({pos.get('entry_time')}).")
            return
        locked, _ = is_risk_locked()
        if locked or STOP_FILE.exists():
            logger.warning(f"[{symbol}] Live entry skipped: Risk Lock or STOP_TRADING active.")
            return

        if pos.get("strike") and pos.get("opt_type"):
            from strategy_registry import resolve_non_conflicting_strike
            old_st = int(pos["strike"])
            new_st = resolve_non_conflicting_strike(engine_key or symbol.lower(), symbol, old_st, pos["opt_type"], LIVE_ENGINES)
            if new_st != old_st:
                pos["strike"] = new_st
                pos["option"] = f"{symbol.upper()} {new_st} {pos['opt_type']}"
                pos["option_symbol"] = ""

        opt_symbol = pos.get("option_symbol") or ""
        if not opt_symbol or " " in opt_symbol or opt_symbol == pos.get("option"):
            q = get_live_option_ltp(
                symbol, pos["strike"], pos["opt_type"], bypass_cache=True,
                expiry_mode=expiry_mode, rollover_dte=rollover_dte,
            )
            if q and q.get("symbol"):
                opt_symbol = q["symbol"]
                pos["option_symbol"] = opt_symbol
            if (not opt_symbol or " " in opt_symbol) and pos.get("strike"):
                s_info = resolve_option_symbol(
                    symbol, int(pos["strike"]), pos["opt_type"],
                    expiry_mode=expiry_mode, rollover_dte=rollover_dte,
                )
                if s_info and s_info.get("symbol"):
                    opt_symbol = s_info["symbol"]
                    pos["option_symbol"] = opt_symbol

        if not opt_symbol or " " in opt_symbol:
            err = f"Cannot place live entry for {symbol}: unresolved option trading symbol ({opt_symbol!r})."
            logger.error(err)
            notify_system("Live Order Error", err, level="ERROR")
            return

        qty = int(pos.get("base_lots", 1)) * lot_size
        product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
        ex_seg = "bse_fo" if symbol.upper() == "SENSEX" else "nse_fo"
        signal_px = float(pos.get("option_entry_price") or 0.0)
        try:
            from risk_guardian import register_algo_symbol
            register_algo_symbol(opt_symbol, ttl_sec=60.0)
        except Exception:
            pass
        t0 = time.perf_counter()
        try:
            order_id, fill_px = place_kotak_order(
                symbol=opt_symbol,
                qty=qty,
                side=1,
                product=product,
                exchange_segment=ex_seg,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
            slippage = (fill_px - signal_px) if (fill_px > 0 and signal_px > 0) else 0.0
            pos["live_order_id"] = order_id
            if fill_px > 0:
                pos["option_entry_price"] = fill_px
            log_live_order_event(
                "BUY", opt_symbol, qty, order_id, fill_px, pos.get("stage", "ENTRY"), "LIVE",
                signal_price=signal_px, slippage=slippage, latency_ms=latency_ms, status="FILLED",
            )
            logger.info(f"[{symbol}] LIVE BUY {opt_symbol} qty={qty} -> order_id={order_id} @ {fill_px} (sig={signal_px}, slip={slippage:+.2f}, {latency_ms:.0f}ms)")
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            post_q = get_live_option_ltp(
                symbol, pos["strike"], pos["opt_type"], bypass_cache=True,
                expiry_mode=expiry_mode, rollover_dte=rollover_dte,
            ) if pos.get("strike") else None
            post_px = float((post_q or {}).get("ltp") or 0.0)
            slip = (post_px - signal_px) if (post_px > 0 and signal_px > 0) else 0.0
            if post_px > 0:
                pos["option_entry_price"] = post_px
            log_live_order_event(
                "BUY", opt_symbol, qty, "", post_px, pos.get("stage", "ENTRY"), "LIVE",
                signal_price=signal_px, slippage=slip, latency_ms=latency_ms, status=f"REJECTED_SIM: {exc}",
            )
            logger.error(f"[{symbol}] Live entry API hit ({latency_ms:.0f}ms, post_ltp={post_px}, slip={slip:+.2f}): {exc}")
            notify_system(f"Live Entry API Hit ({symbol})", f"Contract: {opt_symbol}\nQty: {qty}\nSignal Px: ₹{signal_px:.2f} | Post-API LTP: ₹{post_px:.2f} ({slip:+.2f})\nLatency: {latency_ms:.0f}ms\nBroker: {exc}", level="WARN")

    return _on_entry


def make_exit_handler(
    symbol: str,
    lot_size: int,
    expiry_mode: Optional[str] = None,
    rollover_dte: Optional[int] = None,
):
    def _on_exit(pos: dict, trade_result: dict) -> None:
        if not pos.get("execution_live", False):
            return
        if not _is_execution_allowed_for_symbol(symbol):
            return
        if not _is_realtime_bar(str(trade_result.get("exit_time", ""))):
            logger.info(f"[{symbol}] Skipping live exit on historical replay bar ({trade_result.get('exit_time')}).")
            return
        opt_symbol = pos.get("option_symbol") or trade_result.get("option_symbol") or ""
        if (not opt_symbol or " " in opt_symbol or opt_symbol == pos.get("option")) and pos.get("strike"):
            q = get_live_option_ltp(
                symbol, pos["strike"], pos.get("opt_type", "CE"), bypass_cache=True,
                expiry_mode=expiry_mode, rollover_dte=rollover_dte,
            )
            if q and q.get("symbol"):
                opt_symbol = q["symbol"]
            if not opt_symbol or " " in opt_symbol:
                s_info = resolve_option_symbol(
                    symbol, int(pos["strike"]), pos.get("opt_type", "CE"),
                    expiry_mode=expiry_mode, rollover_dte=rollover_dte,
                )
                if s_info and s_info.get("symbol"):
                    opt_symbol = s_info["symbol"]

        if not opt_symbol or " " in opt_symbol:
            err = f"Cannot hit live exit for {symbol}: unresolved option trading symbol ({opt_symbol!r})."
            logger.error(err)
            notify_system("Live Exit Error", err, level="ERROR")
            return

        qty = int(trade_result.get("total_lots", pos.get("base_lots", 1))) * lot_size
        product = os.getenv("ORDER_PRODUCT", "NRML").strip().upper() or "NRML"
        ex_seg = "bse_fo" if symbol.upper() == "SENSEX" else "nse_fo"
        signal_px = float(trade_result.get("option_exit_price") or 0.0)
        pnl_rs = float(trade_result.get("pnl_rupees") or 0.0)
        t0 = time.perf_counter()
        try:
            # Always hit exit API even if entry position wasn't active, to capture slippage & latency
            order_id, fill_px = place_kotak_order(
                symbol=opt_symbol,
                qty=qty,
                side=-1,
                product=product,
                exchange_segment=ex_seg,
            )
            latency_ms = (time.perf_counter() - t0) * 1000.0
            slippage = (signal_px - fill_px) if (fill_px > 0 and signal_px > 0) else 0.0
            entry_fill_px = float(pos.get("option_entry_price") or 0.0)
            if fill_px > 0:
                trade_result["option_exit_price"] = fill_px
                if entry_fill_px > 0:
                    real_rs = round((fill_px - entry_fill_px) * qty, 2)
                    trade_result["real_pnl_rs"] = real_rs
                    trade_result["pnl_rupees"] = real_rs
                    pnl_rs = real_rs
            log_live_order_event(
                "SELL", opt_symbol, qty, order_id, fill_px, trade_result.get("exit_reason", "EXIT"), "LIVE",
                pnl_rs=pnl_rs, signal_price=signal_px, slippage=slippage, latency_ms=latency_ms, status="FILLED",
            )
            logger.info(f"[{symbol}] LIVE SELL {opt_symbol} qty={qty} -> order_id={order_id} @ {fill_px} (sig={signal_px}, slip={slippage:+.2f}, {latency_ms:.0f}ms)")
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            post_q = get_live_option_ltp(symbol, pos["strike"], pos.get("opt_type", "CE"), bypass_cache=True) if pos.get("strike") else None
            post_px = float((post_q or {}).get("ltp") or 0.0)
            slip = (signal_px - post_px) if (post_px > 0 and signal_px > 0) else 0.0
            err_txt = str(exc)
            cleared_note = ""
            if "net open qty is 0" in err_txt.lower():
                sym_l = symbol.lower()
                for ek in (sym_l, f"{sym_l}_expiry"):
                    eng = LIVE_ENGINES.get(ek)
                    apos = getattr(eng, "active_position", None) if eng is not None else None
                    if isinstance(apos, dict) and str(apos.get("option_symbol") or "").upper() == opt_symbol.upper():
                        eng.active_position = None
                        if ek in BOT_TELEMETRY and isinstance(BOT_TELEMETRY[ek], dict):
                            BOT_TELEMETRY[ek]["in_position"] = False
                            BOT_TELEMETRY[ek]["active_position"] = None
                            BOT_TELEMETRY[ek]["status"] = "SCANNING"
                        logger.warning(f"[{symbol}] Cleared dead server position for {opt_symbol} ({ek}) — Kotak net open qty is 0.")
                        cleared_note = f"\nAction: Cleared dead server position ({ek})"
            log_live_order_event(
                "SELL", opt_symbol, qty, "", post_px, trade_result.get("exit_reason", "EXIT"), "LIVE",
                pnl_rs=pnl_rs, signal_price=signal_px, slippage=slip, latency_ms=latency_ms, status=f"REJECTED_SIM: {exc}",
            )
            logger.error(f"[{symbol}] Live exit API hit ({latency_ms:.0f}ms, post_ltp={post_px}, slip={slip:+.2f}): {exc}")
            notify_system(f"Live Exit API Hit ({symbol})", f"Contract: {opt_symbol}\nQty: {qty}\nSignal Px: ₹{signal_px:.2f} | Post-API LTP: ₹{post_px:.2f} ({slip:+.2f})\nLatency: {latency_ms:.0f}ms\nBroker: {exc}{cleared_note}", level="WARN")

    return _on_exit


def _seed_continuous_ema200(sym_lower: str, cur_day: str, max_days: int = 5) -> Optional[float]:
    """Compute continuous 1m 200-EMA from recent prior days' CSVs (fetching from Kotak if missing locally)."""
    try:
        prior = sorted(
            p for p in LIVE_DIR.glob(f"{sym_lower}_1min_*.csv")
            if p.stem.split("_")[-1] < cur_day
        )[-max_days:]
        alpha = 2.0 / 201.0
        ema: Optional[float] = None
        if len(prior) >= 2:
            for fp in prior:
                try:
                    df_p = pd.read_csv(fp, usecols=["close"])
                    for val in df_p["close"].dropna():
                        px = float(val)
                        ema = px if ema is None else (px * alpha + ema * (1.0 - alpha))
                except Exception:
                    continue
            if ema is not None:
                return ema

        # Fallback: fetch prior 7 calendar days (~5 trading days) directly from Kotak Neo
        from broker_kotak import get_kotak_client
        client = get_kotak_client()
        if client:
            cur_dt = datetime.strptime(cur_day, "%Y-%m-%d").date()
            from_d = (cur_dt - timedelta(days=7)).strftime("%Y-%m-%d")
            to_d = (cur_dt - timedelta(days=1)).strftime("%Y-%m-%d")
            neosym = "bse_cm|SENSEX" if sym_lower == "sensex" else "nse_cm|Nifty 50"
            res = client.historical_data(neosymbol=neosym, interval="1min", from_date=from_d, to_date=to_d)
            raw = res.get("data", {}).get("candles", []) if isinstance(res, dict) else []
            if raw:
                bars = sorted((str(r[0])[:19].replace("T", " "), float(r[4])) for r in raw if len(r) >= 5)
                for ts_s, px in bars:
                    if ts_s[:10] < cur_day:
                        ema = px if ema is None else (px * alpha + ema * (1.0 - alpha))
                return ema

        # Use single local file if broker fetch wasn't available
        for fp in prior:
            try:
                df_p = pd.read_csv(fp, usecols=["close"])
                for val in df_p["close"].dropna():
                    px = float(val)
                    ema = px if ema is None else (px * alpha + ema * (1.0 - alpha))
            except Exception:
                continue
        return ema
    except Exception:
        return None


def strategy_runner_loop(symbol: str, expiry_sidecar: bool = False) -> None:
    """Run autonomous 1-min bar evaluation loop for NIFTY or SENSEX (base or expiry sidecar)."""
    sym_upper = symbol.upper()
    sym_lower = symbol.lower()
    sid = (
        ("trend_runner_expiry" if sym_upper == "NIFTY" else "trend_runner_expiry_sensex")
        if expiry_sidecar
        else ("trend_runner" if sym_upper == "NIFTY" else "trend_runner_sensex")
    )
    eng_key = f"{sym_lower}_expiry" if expiry_sidecar else sym_lower
    log_tag = f"{sym_upper}_EXPIRY" if expiry_sidecar else sym_upper
    lot_size = SENSEX_LOT_SIZE if sym_upper == "SENSEX" else NIFTY_LOT_SIZE
    settings_key = "sensex_settings" if sym_upper == "SENSEX" else "nifty_settings"
    trailing_key = "sensex_trailing_mode" if sym_upper == "SENSEX" else "nifty_trailing_mode"

    cur_day = today_str()
    live_file = LIVE_DIR / f"{sym_lower}_1min_{cur_day}.csv"
    engine: Optional[TrendRunnerPaperEngine] = None
    processed_times: set[str] = set()
    last_mtime: float = 0.0
    last_processed_idx: int = 0
    last_logged_bar: str = ""

    logger.info(f"Strategy loop started for {log_tag} (lot_size={lot_size}).")

    while not STOP_EVENT.is_set():
        try:
            now = datetime.now(IST)
            if now.weekday() >= 5:
                time.sleep(60)
                continue

            port_cfg = load_portfolio_config()

            new_day = now.strftime("%Y-%m-%d")
            if new_day != cur_day:
                cur_day = new_day
                live_file = LIVE_DIR / f"{sym_lower}_1min_{cur_day}.csv"
                engine = None
                processed_times.clear()
                last_mtime = 0.0
                last_processed_idx = 0
                last_logged_bar = ""
                with _STATE_LOCK:
                    DUAL_CONFLUENCE_STATE["armed"].clear()
                    DUAL_CONFLUENCE_STATE["confirmed"] = None
                    DUAL_CONFLUENCE_STATE["history"].clear()
                    DUAL_EXIT_SYNC.clear()

            if not live_file.exists():
                time.sleep(5)
                continue

            # Skip disk read & indicator recomputation if CSV hasn't changed
            try:
                cur_mtime = live_file.stat().st_mtime
            except OSError:
                time.sleep(2)
                continue
            if cur_mtime == last_mtime and engine is not None:
                time.sleep(2)
                continue

            df1 = pd.read_csv(live_file)
            if df1.empty or len(df1) < 15:
                time.sleep(5)
                continue
            last_mtime = cur_mtime

            from strategy_registry import is_strategy_enabled
            if expiry_sidecar:
                from option_pricing import is_expiry_day
                enable_trend = is_strategy_enabled(sid, port_cfg) and is_expiry_day(sym_upper, cur_day)
                eng_expiry_mode = "WEEKLY"
                eng_rollover_dte = 0
            else:
                # Keep both legs scanning when Dual Confluence is active so partner ORB confirmation works
                any_tr_on = is_strategy_enabled("trend_runner", port_cfg) or is_strategy_enabled("trend_runner_sensex", port_cfg)
                enable_trend = is_strategy_enabled(sid, port_cfg) or (require_dual and any_tr_on)
                eng_expiry_mode = None
                eng_rollover_dte = None
            enable_trap = False
            inst_cfg = port_cfg.get(settings_key, {})

            if engine is None:
                if expiry_sidecar:
                    lots_cfg = int(os.getenv("EXPIRY_LOTS", "1") or 1)
                    sizing_cfg = "fixed"
                    strike_cfg = os.getenv("EXPIRY_STRIKE_MODE", "atm").strip().lower() or "atm"
                    default_tgt = "500" if sym_upper == "SENSEX" else "150"
                    raw_tgt = float(os.getenv(f"EXPIRY_{sym_upper}_TARGET_PTS", default_tgt) or default_tgt)
                    target_cfg = raw_tgt if raw_tgt > 0 else None
                    default_max_prem = "0" if sym_upper == "SENSEX" else "70"
                    max_prem_cfg = float(os.getenv("EXPIRY_MAX_ENTRY_PREMIUM", default_max_prem) or default_max_prem)
                    def _expiry_inst_ok(sym: str, sig: str = "", *_args, _sid=sid, _sym_u=sym_upper) -> bool:
                        if not is_strategy_enabled(_sid, load_portfolio_config()):
                            return False
                        if _sym_u == "NIFTY" and sig:
                            sf = os.getenv("EXPIRY_SIDE_FILTER", "PUT").strip().upper() or "PUT"
                            if sf == "PUT" and sig != "SHORT":
                                logger.info(f"[{_sym_u}_EXPIRY] Skipped {sig} entry: EXPIRY_SIDE_FILTER=PUT")
                                return False
                            if sf == "CALL" and sig != "LONG":
                                logger.info(f"[{_sym_u}_EXPIRY] Skipped {sig} entry: EXPIRY_SIDE_FILTER=CALL")
                                return False
                        return True
                    entry_gate = _expiry_inst_ok
                    exit_gate = None
                    dual_follow = None
                else:
                    lots_cfg = int(os.getenv("TRADING_LOTS", "1") or 1)
                    sizing_cfg = os.getenv("SIZING_MODE", port_cfg.get("sizing_mode", "fixed")).lower()
                    strike_cfg = os.getenv(
                        f"{sym_upper}_STRIKE_MODE",
                        inst_cfg.get("strike_mode", os.getenv("STRIKE_MODE", "itm300" if sym_upper == "SENSEX" else "itm150")),
                    ).strip().lower()
                    target_cfg = None
                    max_prem_cfg = 0.0
                    entry_gate = lambda sym, sig, t, _sid=sid: (
                        is_strategy_enabled(_sid, load_portfolio_config())
                        and check_dual_activation_gate(sym, sig, t)
                        and (_is_execution_allowed_for_symbol(sym) or not strategy_is_live(_sid))
                    )
                    exit_gate = check_dual_ema_cross_exit
                    dual_follow = get_pending_dual_entry

                engine = TrendRunnerPaperEngine(
                    symbol=sym_upper,
                    trailing_mode="ema200_1m",
                    sl_points=float(inst_cfg.get("initial_sl_pts", 220.0 if sym_upper == "SENSEX" else 55.0)),
                    sl_mode="fixed",
                    lots=lots_cfg,
                    sizing_mode=sizing_cfg,
                    strike_mode=strike_cfg,
                    target_pts=target_cfg,
                    max_entry_premium=(max_prem_cfg if expiry_sidecar and sym_upper == "NIFTY" else 0.0),
                    max_trades_per_day=int(port_cfg.get("max_trades_per_day", 1)),
                    call_cutoff_time=str(inst_cfg.get("call_cutoff_time", "10:45")),
                    reentry_cooloff_bars=int(inst_cfg.get("reentry_cooloff_bars", 20)),
                    vix_th=float(inst_cfg.get("vix_th", 1.8)),
                    vix_call_th=float(inst_cfg.get("vix_call_th", 1.8)),
                    reentry=bool(port_cfg.get("reentry", False)),
                    notify_telegram=True,
                    fetch_live_quotes=True,
                    enable_trend_runner=enable_trend,
                    enable_vix_trap=enable_trap,
                    entry_gate_fn=entry_gate,
                    exit_gate_fn=exit_gate,
                    dual_follow_fn=dual_follow,
                    dual_exit_fn=(None if expiry_sidecar else get_pending_dual_exit),
                    on_entry_fn=make_entry_handler(
                        sym_upper, lot_size, strategy_id=sid, engine_key=eng_key,
                        expiry_mode=eng_expiry_mode, rollover_dte=eng_rollover_dte,
                    ),
                    on_exit_fn=make_exit_handler(
                        sym_upper, lot_size, expiry_mode=eng_expiry_mode, rollover_dte=eng_rollover_dte,
                    ),
                    live_trading=strategy_is_live(sid),
                    strategy_id=sid,
                    expiry_mode=eng_expiry_mode,
                    rollover_dte=eng_rollover_dte,
                )
                engine.record_ledger = True
                engine.current_day_str = cur_day
                engine.account_capital = float(os.getenv("ACCOUNT_CAPITAL", "25000") or 25000.0)
                engine.capital_per_lot = float(os.getenv("CAPITAL_PER_LOT", "25000") or 25000.0)
                engine.max_lots_cap = int(os.getenv("MAX_LOTS_CAP", "100") or 100)
                seed_ema = _seed_continuous_ema200(sym_lower, cur_day)
                if seed_ema is not None:
                    engine.ema200_1m = seed_ema
                    engine.last_1m_ema200 = seed_ema
                    logger.info(f"[{log_tag}] Seeded continuous 1m 200-EMA from prior sessions: {seed_ema:.2f}")
                LIVE_ENGINES[eng_key] = engine
            else:
                engine.enable_trend_runner = enable_trend
                new_tmode = "ema200_1m"
                if new_tmode and getattr(engine, "trailing_mode", None) != new_tmode:
                    logger.info(f"[{log_tag}] Hot-reloaded trailing_mode: {getattr(engine, 'trailing_mode', None)} -> {new_tmode}")
                    engine.trailing_mode = new_tmode

            live_now = (engine.active_position.get("execution_live", engine.live_trading)
                        if engine.active_position is not None else strategy_is_live(sid))
            engine.live_trading = live_now
            engine.record_ledger = True
            engine.notify_telegram = is_strategy_enabled(sid, port_cfg)

            if engine.active_position is None:
                base_cap = float(os.getenv("ACCOUNT_CAPITAL", "25000") or 25000.0)
                if live_now:
                    if (time.time() - float(getattr(engine, "_last_funds_sync", 0.0))) >= 60.0:
                        engine._last_funds_sync = time.time()
                        try:
                            f_res = available_kotak_funds()
                            if f_res.get("ok") and float(f_res.get("available_equity_funds") or 0.0) > 0:
                                engine._cached_live_cap = float(f_res["available_equity_funds"])
                        except Exception:
                            pass
                    if getattr(engine, "_cached_live_cap", 0.0) > 0:
                        base_cap = float(engine._cached_live_cap)
                else:
                    # Paper mode: compound Allocated Capital + cumulative paper realized P&L
                    trades_csv = ROOT / "data" / "performance" / "trend_runner_trades.csv"
                    if trades_csv.exists():
                        try:
                            tdf = pd.read_csv(trades_csv)
                            if "pnl_rupees" in tdf.columns:
                                base_cap = max(10000.0, base_cap + float(tdf["pnl_rupees"].fillna(0.0).sum()))
                        except Exception:
                            pass
                if base_cap > 0:
                    engine.account_capital = base_cap

            df5, or_high, or_low, or_range = compute_indicators(df1)
            if df5.empty:
                time.sleep(5)
                continue

            df1["time_str"] = pd.to_datetime(df1["timestamp"]).dt.strftime("%H:%M")
            tp1 = (df1["high"] + df1["low"] + df1["close"]) / 3.0
            vol1 = df1["volume"] if "volume" in df1.columns else 1.0
            pv1 = tp1 * vol1
            cum_pv1 = pv1.cumsum()
            cum_vol1 = vol1.cumsum()
            df1["vwap"] = np.where(cum_vol1 > 0, cum_pv1 / cum_vol1, tp1.expanding().mean())

            vix_curr = get_vix_change_pct(cur_day)

            for idx in range(last_processed_idx, len(df1) - 1):
                bar = df1.iloc[idx]
                bar_t = str(bar["time_str"])
                if bar_t not in processed_times:
                    next_open = float(df1.iloc[idx + 1]["open"]) if idx + 1 < len(df1) else None
                    res = engine.evaluate_bar(bar, or_high, or_low, or_range, vix_curr, next_bar_open=next_open)
                    if res:
                        logger.info(f"[{log_tag}] Position Event: {res}")
                        if not expiry_sidecar and isinstance(res, dict) and str(res.get("exit_reason") or "") == "STOP_LOSS":
                            signal_partner_dual_exit(sym_upper, "STOP_LOSS")
                    processed_times.add(bar_t)
            last_processed_idx = max(0, len(df1) - 1)
            latest_bar = df1.iloc[-1]
            t1m = str(latest_bar.get("time_str", "--:--"))
            spot_px = float(latest_bar.get("close") or 0.0)
            ema200_val = float(getattr(engine, "last_1m_ema200", None) or 0.0)
            pos_snap = copy.deepcopy(engine.active_position) if engine.active_position else None
            if pos_snap:
                strike = int(pos_snap.get("strike") or 0)
                opt_type = str(pos_snap.get("opt_type") or "")
                opt_in = float(pos_snap.get("option_entry_price") or 0.0)
                lots = int(pos_snap.get("base_lots", 1)) + (1 if pos_snap.get("pyramided") else 0)
                if strike > 0 and opt_type in ("CE", "PE"):
                    try:
                        from option_pricing import get_live_option_ltp
                        q = get_live_option_ltp(
                            sym_upper, strike, opt_type,
                            expiry_mode=eng_expiry_mode, rollover_dte=eng_rollover_dte,
                        )
                        ltp = float((q or {}).get("ltp") or 0.0)
                        if ltp > 0:
                            pos_snap["option_ltp"] = round(ltp, 2)
                            if opt_in > 0 and not pos_snap.get("is_replay_entry"):
                                opt_pts = round(ltp - opt_in, 2)
                                opt_rs = round(opt_pts * lots * lot_size, 2)
                                pos_snap["option_pnl_pts"] = opt_pts
                                pos_snap["option_pnl_rs"] = opt_rs
                                # Track intraday P&L curve & MFE peak on the live position dict
                                live_pos = engine.active_position
                                if isinstance(live_pos, dict):
                                    live_pos["mfe_rs"] = max(float(live_pos.get("mfe_rs") or 0.0), opt_rs)
                                    curve = live_pos.setdefault("pnl_curve", [])
                                    if isinstance(curve, list):
                                        if not curve or curve[-1][0] != t1m:
                                            curve.append([t1m, opt_rs])
                                            try:
                                                c_dir = ROOT / "data" / "performance" / "pnl_curves"
                                                c_dir.mkdir(parents=True, exist_ok=True)
                                                c_file = c_dir / f"{today_s}.json"
                                                c_data = json.loads(c_file.read_text(encoding="utf-8")) if c_file.exists() else {}
                                                et_k = str(live_pos.get("entry_time") or "")[:5]
                                                c_data[f"{eng_key}:{et_k}"] = curve
                                                c_file.write_text(json.dumps(c_data), encoding="utf-8")
                                            except Exception:
                                                pass
                                        else:
                                            curve[-1][1] = opt_rs
                                    pos_snap["mfe_rs"] = live_pos["mfe_rs"]
                                    pos_snap["pnl_curve"] = list(curve) if isinstance(curve, list) else []
                                    # Check MFE Trailing Lock (default: 3k_keep70, per-lot Rupee scaling)
                                    mfe_mode = str(getattr(engine, "mfe_trailing_lock", "3k_keep70") or "3k_keep70").lower()
                                    if mfe_mode in ("3k_keep70", "4k_gap2k"):
                                        mfe_v = float(live_pos.get("mfe_rs") or 0.0)
                                        arm_v = (3000.0 if mfe_mode == "3k_keep70" else 4000.0) * lots
                                        if mfe_v >= arm_v:
                                            floor_v = (mfe_v * 0.70) if mfe_mode == "3k_keep70" else (mfe_v - 2000.0 * lots)
                                            pos_snap["mfe_floor_rs"] = round(floor_v, 2)
                                            if opt_rs <= floor_v and not expiry_sidecar:
                                                logger.warning(f"[{log_tag}] MFE Trailing Lock hit ({mfe_mode}): PnL {opt_rs:+.0f} <= Floor {floor_v:+.0f} (Peak {mfe_v:+.0f})")
                                                try:
                                                    ex_res = engine.force_exit(spot_px, t1m, reason="MFE_LOCK")
                                                    if ex_res:
                                                        logger.info(f"[{log_tag}] MFE_LOCK Exit: {ex_res}")
                                                except Exception as _mfe_exc:
                                                    logger.error(f"[{log_tag}] MFE_LOCK exit failed: {_mfe_exc}")
                    except Exception:
                        pass
            BOT_TELEMETRY[eng_key] = {
                "status": "IN_POSITION" if pos_snap else ("SCANNING" if t1m >= "09:30" else "BUILDING_OR"),
                "spot": round(spot_px, 2),
                "or_high": round(float(or_high or 0.0), 2),
                "or_low": round(float(or_low or 0.0), 2),
                "or_range": round(float(or_high or 0.0) - float(or_low or 0.0), 2),
                "ema200": round(ema200_val, 2),
                "ema20": round(ema200_val, 2),
                "vix_chg": round(float(vix_curr or 0.0), 2),
                "bar_time": t1m,
                "trades_today": engine.trades_today,
                "in_position": bool(pos_snap),
                "active_position": pos_snap,
            }
            if t1m != last_logged_bar:
                last_logged_bar = t1m
                state_txt = "IN_POSITION" if engine.active_position else ("SCANNING" if t1m >= "09:30" else "BUILDING_OR")
                logger.info(
                    f"[{sym_upper}] [{t1m}] Spot {spot_px:.2f} | OR [{or_low:.2f}-{or_high:.2f}] | 1m EMA200 {ema200_val:.2f} | VIX {vix_curr:+.2f}% | {state_txt}"
                )
        except Exception as exc:
            logger.exception(f"Error in {sym_upper} strategy loop: {exc}")
        time.sleep(2)


def _prewarm_indices() -> None:
    from option_pricing import prewarm_option_scrips

    for symbol in ("NIFTY", "SENSEX"):
        try:
            count = prewarm_option_scrips(symbol)
            if not count:
                logger.warning("[SCRIP] %s contract cache unavailable", symbol)
                continue
            logger.info("[SCRIP] %s contract cache ready", symbol)
        except Exception as exc:
            logger.warning("[SCRIP] %s contract load failed: %s", symbol, exc)


def scheduler_loop() -> None:
    """Handle pre-market auth refresh (08:55), EOD summary (15:30), and midnight rollover."""
    last_day = today_str()
    premarket_tag = ""
    prewarm_tag = ""
    eod_tag = ""

    while not STOP_EVENT.is_set():
        try:
            now = datetime.now(IST)
            cur_day = now.strftime("%Y-%m-%d")

            if cur_day != last_day:
                logger.info(f"Midnight rollover: {last_day} -> {cur_day}")
                clear_risk_lock()
                clear_scrip_cache()
                last_day = cur_day

            if now.weekday() < 5:
                # 08:55 IST: Pre-market Kotak Neo TOTP auto-login (weekdays only)
                if (now.hour, now.minute) == (8, 55) and premarket_tag != cur_day:
                    premarket_tag = cur_day
                    res = kotak_login()
                    if res.get("ok"):
                        f_res = available_kotak_funds()
                        avail = f_res.get("available_equity_funds")
                        funds_str = f"₹{float(avail):,.2f}" if (f_res.get("ok") and avail is not None) else "Unavailable"
                        notify_system(
                            "Pre-Market Login Successful",
                            f"UCC: {res.get('ucc')}\nAvailable Funds: {funds_str}\nStatus: Ready for 09:15 IST",
                            level="OK",
                        )
                    else:
                        notify_system("Pre-Market Login Failed", str(res.get("error")), level="ERROR")

                if (9, 0) <= (now.hour, now.minute) <= (9, 10) and prewarm_tag != cur_day:
                    prewarm_tag = cur_day
                    threading.Thread(
                        target=_prewarm_indices, daemon=True, name="scrip-prewarm-0900",
                    ).start()

                # 15:30 IST: Daily EOD P&L summary (live engine only)
                if (now.hour, now.minute) == (15, 30) and eod_tag != cur_day:
                    eod_tag = cur_day
                    if any_strategy_live():
                        f_res = available_kotak_funds()
                        avail = float(f_res["available_equity_funds"]) if (f_res.get("ok") and f_res.get("available_equity_funds") is not None) else None
                        dispatch_daily_eod_report(cur_day, available_funds=avail)
        except Exception as exc:
            logger.warning(f"Scheduler error: {exc}")
        time.sleep(15)


def get_status_summary() -> str:
    lines = []
    for key in ("nifty", "sensex", "midpoint", "midpoint_sensex"):
        eng = LIVE_ENGINES.get(key)
        if eng:
            if isinstance(eng, dict):
                pos = eng.get("active_position")
                trades_today = eng.get("trades_today", 0)
            else:
                pos = eng.active_position
                trades_today = eng.trades_today
            pos_str = f"IN_POS ({pos['side']} {pos.get('option_symbol', pos.get('option'))})" if pos else "SCANNING"
            lines.append(f"{key.upper()}: {pos_str} | Trades: {trades_today}")
    return "\n".join(lines)


def _handle_signal(signum, frame) -> None:
    logger.info(f"Received signal {signum}, shutting down...")
    STOP_EVENT.set()


def main() -> None:
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    mode = "LIVE" if is_live_mode() else "PAPER"
    logger.info(f"Starting Single-Tenant Trading Execution Engine [Global Mode: {mode}]")
    logger.info(
        "Per-strategy modes: "
        + ", ".join(
            f"{s}={'OFF' if not __import__('strategy_registry').is_strategy_enabled(s, load_portfolio_config()) else ('LIVE' if strategy_is_live(s) else 'PAPER')}"
            for s in ("trend_runner", "trend_runner_sensex", "trend_runner_expiry", "trend_runner_expiry_sensex", "midpoint", "midpoint_sensex")
        )
    )

    # Authenticate Kotak Neo on startup
    tok = kotak_token_status(auto_login=True)
    if tok.get("valid"):
        logger.info(f"Kotak Neo session valid for UCC {tok.get('ucc')}")
    else:
        logger.warning(f"Kotak Neo session not ready: {tok.get('reason')}")
        if any_strategy_live():
            notify_system("Trading Engine Auth Warning", f"Mode: {mode}\nReason: {tok.get('reason')}", level="WARN")

    # Start core autonomous threads
    streamer = MarketDataStreamer()
    streamer.stop_event = STOP_EVENT
    threading.Thread(target=streamer.run_forever, daemon=True, name="market-data").start()

    threading.Thread(target=_prewarm_indices, daemon=True, name="scrip-prewarm-boot").start()

    start_risk_guardian(STOP_EVENT)
    start_telegram_bot(STOP_EVENT, status_provider=get_status_summary)
    start_web_panel(STOP_EVENT, engines=LIVE_ENGINES, telemetry=BOT_TELEMETRY, dual_state=DUAL_CONFLUENCE_STATE)
    threading.Thread(target=scheduler_loop, daemon=True, name="scheduler").start()
    threading.Thread(target=strategy_runner_loop, args=("NIFTY",), daemon=True, name="strategy-nifty").start()
    threading.Thread(target=strategy_runner_loop, args=("SENSEX",), daemon=True, name="strategy-sensex").start()
    threading.Thread(target=strategy_runner_loop, args=("NIFTY",), kwargs={"expiry_sidecar": True}, daemon=True, name="strategy-nifty-expiry").start()
    threading.Thread(target=strategy_runner_loop, args=("SENSEX",), kwargs={"expiry_sidecar": True}, daemon=True, name="strategy-sensex-expiry").start()
    def _mp_enabled(sym_u: str) -> bool:
        cfg = load_portfolio_config()
        sid = "midpoint" if sym_u == "NIFTY" else "midpoint_sensex"
        return __import__("strategy_registry").is_strategy_enabled(sid, cfg)

    for mp_sym, mp_scale, mp_lot, mp_step, mp_name, mp_sid in (
        ("NIFTY", 1.0, NIFTY_LOT_SIZE, 50, "strategy-midpoint", "midpoint"),
        ("SENSEX", 3.0, SENSEX_LOT_SIZE, 100, "strategy-midpoint-sensex", "midpoint_sensex"),
    ):
        threading.Thread(
            target=run_midpoint_loop,
            kwargs={
                "live_dir": LIVE_DIR,
                "stop_event": STOP_EVENT,
                "stop_file": STOP_FILE,
                "is_live_fn": (lambda s=mp_sid: strategy_is_live(s)),
                "is_risk_locked_fn": (lambda: bool(is_risk_locked()[0])),
                "is_realtime_bar_fn": _is_realtime_bar,
                "get_option_ltp_fn": get_live_option_ltp,
                "place_order_fn": place_kotak_order,
                "log_order_fn": log_live_order_event,
                "notify_fn": notify_system,
                "is_enabled_fn": (lambda s=mp_sym: _mp_enabled(s)),
                "telemetry_dict": BOT_TELEMETRY,
                "engines_dict": LIVE_ENGINES,
                "symbol": mp_sym,
                "scale": mp_scale,
                "lot_size": mp_lot,
                "strike_step": mp_step,
            },
            daemon=True,
            name=mp_name,
        ).start()

    from swing.swing_runner import run_swing_paper_loop
    threading.Thread(target=run_swing_paper_loop, args=(STOP_EVENT,), daemon=True, name="swing-paper").start()

    from vwap_cvd_b1m_runner import run_vwap_cvd_b1m_paper_loop
    threading.Thread(
        target=run_vwap_cvd_b1m_paper_loop,
        kwargs={
            "stop_event": STOP_EVENT,
            "is_enabled_fn": lambda: __import__("strategy_registry").is_strategy_enabled("vwap_cvd_b1m", load_portfolio_config()),
            "is_live_fn": lambda: strategy_is_live("vwap_cvd_b1m"),
            "is_risk_locked_fn": lambda: bool(is_risk_locked()[0]),
            "get_option_ltp_fn": get_live_option_ltp,
            "place_order_fn": place_kotak_order,
            "log_order_fn": log_live_order_event,
            "notify_fn": notify_system,
            "get_settings_fn": lambda: (load_portfolio_config().get("vwap_cvd_b1m_settings") or {}),
            "engines_dict": LIVE_ENGINES,
        },
        daemon=True,
        name="vwap-cvd-b1m-paper",
    ).start()

    from morning_fno_runner import run_morning_fno_paper_loop
    threading.Thread(
        target=run_morning_fno_paper_loop,
        kwargs={
            "stop_event": STOP_EVENT,
            "is_enabled_fn": lambda: __import__("strategy_registry").is_strategy_enabled("morning_fno", load_portfolio_config()),
            "get_settings_fn": lambda: (load_portfolio_config().get("morning_fno_settings") or {}),
            "notify_fn": notify_system,
            "engines_dict": LIVE_ENGINES,
        },
        daemon=True,
        name="morning-fno-paper",
    ).start()

    from orderflow_runner import run_orderflow_paper_loop
    threading.Thread(
        target=run_orderflow_paper_loop,
        kwargs={
            "stop_event": STOP_EVENT,
            "is_enabled_fn": lambda sid: __import__("strategy_registry").is_strategy_enabled(sid, load_portfolio_config()),
            "notify_fn": notify_system,
        },
        daemon=True,
        name="orderflow-paper",
    ).start()

    while not STOP_EVENT.is_set():
        time.sleep(1)

    logger.info("Trading Execution Engine stopped cleanly.")


if __name__ == "__main__":
    main()
