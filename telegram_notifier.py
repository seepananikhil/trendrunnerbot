#!/usr/bin/env python3
"""Lightweight Single-User Telegram Notification Engine.

Non-blocking (daemon thread pool) alerts for:
- Trade Entries (Symbol, Option Strike, Spot Price, SL, Lots, Order ID)
- Profit Ratchet / Stop-Loss Trail updates
- Trade Exits & P&L (Spot points, Option points, Realized INR P&L, Exit Reason)
- Daily EOD P&L Summaries
- System & Session Errors (Token expiration, Risk Guardian breach, Order failures)
"""

from __future__ import annotations

import concurrent.futures
import csv
import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger("telegram_notifier")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] [Telegram] %(message)s", "%H:%M:%S"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "telegram_config.json"
IST = timezone(timedelta(hours=5, minutes=30))

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="tg_worker")
_last_sent_cache: Dict[str, tuple[float, str]] = {}
_send_lock = threading.Lock()


def load_telegram_config() -> Dict[str, Any]:
    """Load single-user Telegram config from env vars or optional telegram_config.json."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    env_enabled = os.getenv("TELEGRAM_ENABLED", "").strip().lower()

    for cfg_file in (CONFIG_PATH, ROOT.parent / "telegram_config.json"):
        if cfg_file.exists():
            try:
                file_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                bot_token = bot_token or str(file_cfg.get("bot_token", "")).strip()
                chat_id = chat_id or str(file_cfg.get("chat_id", "")).strip()
                if bot_token and chat_id:
                    break
            except Exception:
                pass

    if env_enabled in ("0", "false", "no", "off"):
        enabled = False
    elif env_enabled in ("1", "true", "yes", "on"):
        enabled = bool(bot_token and chat_id)
    else:
        enabled = bool(bot_token and chat_id)

    return {
        "bot_token": bot_token,
        "chat_id": chat_id,
        "enabled": enabled,
    }


def is_configured() -> bool:
    cfg = load_telegram_config()
    return bool(cfg["enabled"] and cfg["bot_token"] and cfg["chat_id"])


def _escape_html(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _post_telegram_sync(
    message: str,
    parse_mode: str = "HTML",
    dedup_key: Optional[str] = None,
    cooldown_sec: float = 3.0,
) -> bool:
    cfg = load_telegram_config()
    if not cfg["enabled"] or not cfg["bot_token"] or not cfg["chat_id"]:
        return False

    now = time.time()
    clean_text = re.sub(r"<[^>]+>", "", message).strip()
    if dedup_key:
        with _send_lock:
            last = _last_sent_cache.get(dedup_key)
            if last and (now - last[0]) < cooldown_sec and last[1] == clean_text:
                return True
            _last_sent_cache[dedup_key] = (now, clean_text)

    url = f"https://api.telegram.org/bot{cfg['bot_token']}/sendMessage"
    payload = {
        "chat_id": cfg["chat_id"],
        "text": message,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }

    for attempt in range(3):
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                return True
            if resp.status_code == 429:
                retry_after = 2
                try:
                    retry_after = int(resp.json().get("parameters", {}).get("retry_after", 2))
                except Exception:
                    pass
                time.sleep(min(retry_after, 5))
                continue
            logger.warning(f"Telegram API error {resp.status_code}: {resp.text[:200]}")
            return False
        except Exception as exc:
            if attempt == 2:
                logger.warning(f"Telegram send failed: {exc}")
            time.sleep(1)
    return False


def send_telegram_message(
    message: str,
    parse_mode: str = "HTML",
    dedup_key: Optional[str] = None,
    cooldown_sec: float = 3.0,
    blocking: bool = False,
) -> None:
    if not is_configured():
        return
    if blocking:
        _post_telegram_sync(message, parse_mode, dedup_key, cooldown_sec)
    else:
        _executor.submit(_post_telegram_sync, message, parse_mode, dedup_key, cooldown_sec)


def _format_strategy_name(strategy: Optional[str]) -> str:
    s = (strategy or "").upper()
    if "MANUAL" in s and "SCALP" in s:
        return "Manual Scalp"
    if "REENTRY" in s or "STAGE2" in s:
        return "Trend Runner (Re-Entry)"
    if "TREND" in s or "RUNNER" in s or "MORNING" in s or "STAGE1" in s or "ORB" in s:
        return "Trend Runner (15m ORB)"
    if "KEY_LEVEL" in s or "FADE" in s or "REVERSE" in s:
        return "Key Levels"
    if "MIDPOINT" in s:
        return "Midpoint Scalp"
    return strategy.replace("_", " ").title() if strategy else "Trend Runner (15m ORB)"


def _clean_option_name(option_str: str) -> str:
    """Strip strike moneyness tags like (ITM-150) / (ATM) for clean display."""
    if not option_str:
        return ""
    return re.sub(r"\s*\([^)]*\)", "", option_str).strip()


def notify_trade_entry(
    symbol: str,
    stage: str,
    side: str,
    option_str: str,
    spot_entry: Optional[float] = None,
    sl_pts: float = 0.0,
    initial_sl: Optional[float] = None,
    lots: int = 1,
    qty: int = 0,
    target_pts: Optional[float] = None,
    option_symbol: Optional[str] = None,
    option_entry_price: Optional[float] = None,
    vix_chg: Optional[float] = None,
    order_id: Optional[str] = None,
    mode: str = "PAPER",
    option_sl_px: Optional[float] = None,
    entry_time: Optional[str] = None,
    option_expiry: Optional[str] = None,
    expiry_mode: Optional[str] = None,
) -> None:
    is_bullish = side.upper() in ("LONG", "CALL")
    action = "BUY CALL" if is_bullish else "BUY PUT"
    dot = "🟢" if is_bullish else "🔴"
    strat_name = _format_strategy_name(stage)
    raw_opt = option_symbol or option_str
    clean_opt = _clean_option_name(raw_opt)
    if clean_opt and symbol.upper() not in clean_opt.upper():
        clean_opt = f"{symbol} {clean_opt}"
    now_ist = entry_time or datetime.now(IST).strftime("%H:%M")

    prem_lines = []
    if option_entry_price and option_entry_price > 0:
        prem_lines.append(f"💵 <b>Option Entry Price:</b> ₹{option_entry_price:,.2f}")
        total_prem = option_entry_price * qty
        prem_lines.append(f"💼 <b>Capital Deployed:</b> ₹{total_prem:,.2f}")
    prem_block = ("\n" + "\n".join(prem_lines)) if prem_lines else ""

    loc_lines = []
    if spot_entry is not None and spot_entry > 0 and initial_sl is not None:
        loc_lines.append(f"📍 <b>Spot Entry:</b> {spot_entry:,.2f}")
        loc_lines.append(f"🛑 <b>Stop Loss:</b> {initial_sl:,.2f} ({sl_pts:.1f} pts)")
    elif option_sl_px is not None and option_sl_px > 0:
        loc_lines.append(f"🛑 <b>Stop Loss:</b> ₹{option_sl_px:,.2f} ({sl_pts:.1f} pts)")
    elif sl_pts > 0:
        loc_lines.append(f"🛑 <b>Trailing SL:</b> {sl_pts:.1f} pts")
    if target_pts:
        loc_lines.append(f"🎯 <b>Target:</b> +{target_pts:.0f} pts")
    if vix_chg is not None:
        mom = "Bullish Momentum Confirmed" if is_bullish else "Bearish Momentum Confirmed"
        loc_lines.append(f"🌊 <b>India VIX Δ:</b> {vix_chg:+.2f}% ({mom})")
    loc_block = ("\n\n" + "\n".join(loc_lines)) if loc_lines else ""

    if "MANUAL" in (stage or "").upper():
        footer = f"🛡️ <i>Trailing SL / Target active · Order #{_escape_html(order_id)}</i>" if order_id else "🛡️ <i>Manual Scalp Live Execution</i>"
    else:
        footer = "🛡️ <i>Trailing 1m 200-EMA active (No ratchets · Clean exit on signal)</i>"

    exp_line = ""
    if option_expiry or expiry_mode:
        exp_lbl = option_expiry or ""
        if exp_lbl:
            try:
                exp_lbl = datetime.strptime(exp_lbl, "%Y-%m-%d").strftime("%d %b %Y")
            except Exception:
                pass
        mode_lbl = (expiry_mode or "").strip().upper()
        exp_txt = f"{exp_lbl} ({mode_lbl})" if (exp_lbl and mode_lbl) else (exp_lbl or mode_lbl)
        exp_line = f"\n📅 <b>Expiry:</b> {_escape_html(exp_txt)}"
    if raw_opt and raw_opt != clean_opt and " " not in raw_opt:
        exp_line += f"\n🏷️ <b>Contract:</b> <code>{_escape_html(raw_opt)}</code>"

    msg = (
        f"{dot} <b>TRADE ENTRY · {_escape_html(symbol)}</b>\n\n"
        f"⚡ <b>Setup:</b> {_escape_html(strat_name)}\n"
        f"🎯 <b>Position Taken:</b> <b>{action} · {_escape_html(clean_opt)}</b>"
        f"{exp_line}\n"
        f"📦 <b>Size:</b> {lots} Lot{'s' if lots > 1 else ''} ({qty} qty)"
        f"{prem_block}"
        f"{loc_block}\n\n"
        f"⏰ <b>Entry Time:</b> {_escape_html(now_ist)} IST\n"
        f"{footer}"
    )
    dedup = f"entry_{symbol}_{option_str}_{order_id}" if order_id else f"entry_{symbol}_{option_str}"
    send_telegram_message(msg, dedup_key=dedup)


def notify_trade_exit(
    symbol: str,
    side: str,
    option_str: str,
    pnl_pts: Optional[float],
    option_pnl_pts: Optional[float],
    pnl_rupees: float,
    exit_reason: str,
    exit_price: Optional[float],
    exit_time: str,
    total_lots: int,
    qty: int,
    order_id: Optional[str] = None,
    mode: str = "PAPER",
    option_exit_price: Optional[float] = None,
    strategy: Optional[str] = "Trend Runner",
) -> None:
    badge_icon = "🟢" if pnl_rupees >= 0 else "🔴"
    badge_pnl = f"+₹{pnl_rupees:,.2f}" if pnl_rupees >= 0 else f"-₹{abs(pnl_rupees):,.2f}"
    clean_opt = _clean_option_name(option_str)
    if clean_opt and symbol.upper() not in clean_opt.upper():
        clean_opt = f"{symbol} {clean_opt}"
    reason_up = str(exit_reason or "").strip().upper()
    if reason_up in ("EMA20_CROSS", "EMA200_CROSS"):
        clean_reason = "200-EMA Cross"
    else:
        clean_reason = exit_reason.replace("_", " ").title()
    strat_name = _format_strategy_name(strategy)
    opt_pts_str = f" ({option_pnl_pts:+.2f} pts)" if option_pnl_pts is not None and option_pnl_pts != 0 else ""

    exit_px_val = option_exit_price if (option_exit_price is not None and option_exit_price > 0) else (exit_price or 0.0)
    px_line = f"💵 <b>Exit Price:</b> ₹{exit_px_val:,.2f}\n" if exit_px_val > 0 else ""
    spot_line = f"📊 <b>Spot Movement:</b> {pnl_pts:+.1f} pts\n" if pnl_pts is not None else ""
    time_display = exit_time if "IST" in exit_time else f"{exit_time} IST"
    ord_note = f" · Order #{_escape_html(order_id)}" if order_id else ""

    msg = (
        f"🏁 <b>TRADE EXIT · {_escape_html(symbol)}</b>\n\n"
        f"💰 <b>Realized PnL:</b> {badge_icon} <b>{badge_pnl}</b>{opt_pts_str}\n"
        f"🎯 <b>Position Closed:</b> {_escape_html(clean_opt)} ({total_lots} Lot{'s' if total_lots > 1 else ''} / {qty} qty)\n\n"
        f"{px_line}"
        f"📍 <b>Exit Reason:</b> <b>{_escape_html(clean_reason)}</b>\n"
        f"⏰ <b>Exit Time:</b> {_escape_html(time_display)}\n"
        f"{spot_line}\n"
        f"⚡ <i>Strategy: {_escape_html(strat_name)}{ord_note}</i>"
    )
    dedup = f"exit_{symbol}_{order_id}" if order_id else f"exit_{symbol}_{exit_time}"
    send_telegram_message(msg, dedup_key=dedup)


def notify_system(title: str, details: str, level: str = "INFO") -> None:
    icons = {"INFO": "ℹ️", "WARN": "⚠️", "ERROR": "🚨", "OK": "✅"}
    icon = icons.get(level.upper(), "ℹ️")
    msg = (
        f"{icon} <b>{_escape_html(title)}</b>\n"
        f"<pre>{_escape_html(details)}</pre>"
    )
    send_telegram_message(msg, dedup_key=f"sys_{title}_{level}", cooldown_sec=30.0)


def _format_rs(val: float) -> str:
    return f"+₹{val:,.0f}" if val >= 0 else f"-₹{abs(val):,.0f}"


def _strategy_display_name(strategy_id: str, symbol: str) -> str:
    sid = str(strategy_id or "").strip().lower()
    sym = str(symbol or "").strip().upper() or "NIFTY"
    if sid in ("trend_runner", ""):
        return f"Trend Runner ({sym})"
    if sid == "trend_runner_sensex":
        return "Trend Runner (SENSEX)"
    if sid == "trend_runner_expiry":
        return f"Trend Runner Expiry ({sym})"
    if sid == "trend_runner_expiry_sensex":
        return "Trend Runner Expiry (SENSEX)"
    if sid == "midpoint":
        return f"50% Midpoint ({sym})"
    if sid == "midpoint_sensex":
        return "50% Midpoint (SENSEX)"
    if sid == "liquidity_trap":
        return "Liquidity Trap (SENSEX)"
    return sid.replace("_", " ").title()


def dispatch_daily_eod_report(
    target_date: Optional[str] = None,
    available_funds: Optional[float] = None,
) -> bool:
    """Summarize today's closed trades across all strategies (LIVE + PAPER) and send EOD report."""
    date_str = target_date or datetime.now(IST).strftime("%Y-%m-%d")
    perf_dirs = [ROOT / "data" / "performance", ROOT / "paper" / "performance"]

    rows = []
    seen_keys = set()

    def _add_row(r: dict, default_sid: str, default_mode: str, default_sym: str) -> None:
        sym = str(r.get("symbol") or default_sym or "NIFTY").strip().upper()
        sid = str(r.get("strategy_id") or default_sid).strip().lower()
        if sym == "SENSEX" and sid == "trend_runner":
            sid = "trend_runner_sensex"
        elif sym == "SENSEX" and sid == "trend_runner_expiry":
            sid = "trend_runner_expiry_sensex"
        elif sym == "SENSEX" and sid == "midpoint":
            sid = "midpoint_sensex"
        mode = str(r.get("mode") or default_mode or "PAPER").strip().upper()
        if mode not in ("LIVE", "PAPER"):
            mode = "PAPER"
        entry_t = str(r.get("entry_time") or "").strip()[:5]
        opt = str(r.get("option") or r.get("option_symbol") or "").strip()
        k = (date_str, sid, mode, sym, entry_t, opt)
        if k in seen_keys:
            return
        seen_keys.add(k)
        row_copy = dict(r)
        row_copy["symbol"] = sym
        row_copy["strategy_id"] = sid
        row_copy["mode"] = mode
        row_copy["option"] = opt or sym
        rows.append(row_copy)

    # 1. Unified per-strategy ledger first (captures Trend Runner, Expiry, Midpoint, etc.)
    for pdir in perf_dirs:
        ledger = pdir / "strategy_trades.csv"
        if not ledger.exists():
            continue
        try:
            with ledger.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if str(r.get("date", "")).strip()[:10] == date_str:
                        _add_row(r, str(r.get("strategy_id") or "trend_runner"), str(r.get("mode") or "PAPER"), "NIFTY")
        except Exception as exc:
            logger.warning(f"Failed reading {ledger}: {exc}")

    # 2. Strategy-specific CSVs (fallback & Liquidity Trap which writes its own CSVs)
    csv_candidates = [
        ("trend_runner_paper_trades.csv", "trend_runner", "PAPER", "NIFTY"),
        ("trend_runner_sensex_paper_trades.csv", "trend_runner_sensex", "PAPER", "SENSEX"),
        ("trend_runner_trades.csv", "trend_runner", "LIVE", "NIFTY"),
        ("midpoint_paper_trades.csv", "midpoint", "PAPER", "NIFTY"),
        ("liquidity_trap_paper_trades.csv", "liquidity_trap", "PAPER", "SENSEX"),
        ("liquidity_trap_trades.csv", "liquidity_trap", "LIVE", "SENSEX"),
    ]
    for pdir in perf_dirs:
        for fname, def_sid, def_mode, def_sym in csv_candidates:
            trades_csv = pdir / fname
            if not trades_csv.exists():
                continue
            try:
                with trades_csv.open("r", encoding="utf-8") as f:
                    for r in csv.DictReader(f):
                        if str(r.get("date", "")).strip()[:10] == date_str:
                            _add_row(r, def_sid, def_mode, def_sym)
            except Exception as exc:
                logger.warning(f"Failed reading {trades_csv.name} for EOD report: {exc}")

    total_pnl = sum(float(r.get("pnl_rupees") or 0.0) for r in rows)
    live_rows = [r for r in rows if r.get("mode") == "LIVE"]
    paper_rows = [r for r in rows if r.get("mode") == "PAPER"]
    live_pnl = sum(float(r.get("pnl_rupees") or 0.0) for r in live_rows)
    paper_pnl = sum(float(r.get("pnl_rupees") or 0.0) for r in paper_rows)

    wins = [r for r in rows if float(r.get("pnl_rupees") or 0.0) >= 0]
    losses = [r for r in rows if float(r.get("pnl_rupees") or 0.0) < 0]
    win_count = len(wins)
    loss_count = len(losses)
    total_trades = len(rows)
    win_rate = (win_count / total_trades * 100.0) if total_trades > 0 else 0.0

    total_win_pnl = sum(float(r.get("pnl_rupees") or 0.0) for r in wins)
    total_loss_pnl = abs(sum(float(r.get("pnl_rupees") or 0.0) for r in losses))
    pf = (total_win_pnl / total_loss_pnl) if total_loss_pnl > 0 else (99.0 if total_win_pnl > 0 else 1.0)

    pnl_dot = "🟢" if total_pnl >= 0 else "🔴"
    lines = [
        "📊 <b>EOD FnO PERFORMANCE REPORT</b>",
        f"📅 <b>Date:</b> {date_str}",
        "",
        f"💰 <b>Overall Realized PnL:</b> {pnl_dot} <b>{_format_rs(total_pnl)}</b>",
    ]
    if live_rows and paper_rows:
        lines.append(
            f"   ├ <b>LIVE:</b> {_format_rs(live_pnl)} ({len(live_rows)} trades)\n"
            f"   └ <b>PAPER:</b> {_format_rs(paper_pnl)} ({len(paper_rows)} trades)"
        )
    elif live_rows:
        lines.append(f"   └ <b>Mode:</b> LIVE ({len(live_rows)} trades)")
    elif paper_rows:
        lines.append(f"   └ <b>Mode:</b> PAPER ({len(paper_rows)} trades)")

    if total_trades > 0:
        lines.extend([
            f"🎯 <b>Win Rate:</b> {win_rate:.1f}% ({win_count}W / {loss_count}L)",
            f"⚖️ <b>Profit Factor:</b> {pf:.2f} (Total {total_trades} trades)",
            "",
            "<b>Strategy-wise PnL:</b>",
        ])

        by_strat: dict[tuple[str, str], list[dict]] = {}
        for r in rows:
            label = _strategy_display_name(str(r.get("strategy_id") or ""), str(r.get("symbol") or ""))
            by_strat.setdefault((label, str(r.get("mode") or "PAPER")), []).append(r)

        for (label, mode), srows in sorted(by_strat.items(), key=lambda kv: (kv[0][1] != "LIVE", kv[0][0])):
            spnl = sum(float(x.get("pnl_rupees") or 0.0) for x in srows)
            sw = sum(1 for x in srows if float(x.get("pnl_rupees") or 0.0) >= 0)
            sl = len(srows) - sw
            sdot = "🟢" if spnl >= 0 else "🔴"
            lines.append(f"• {sdot} <b>{_escape_html(label)} [{mode}]:</b> <b>{_format_rs(spnl)}</b> ({sw}W/{sl}L)")

        lines.extend(["", "<b>Trades Closed Today:</b>"])
        for r in rows[:20]:
            p = float(r.get("pnl_rupees") or 0.0)
            dot = "🟢" if p >= 0 else "🔴"
            sym = str(r.get("symbol") or "NIFTY")
            opt = _clean_option_name(str(r.get("option") or sym))
            if sym.upper() not in opt.upper():
                opt = f"{sym} {opt}"
            label = _strategy_display_name(str(r.get("strategy_id") or ""), sym)
            mode = str(r.get("mode") or "PAPER")
            reason = str(r.get("exit_reason") or "").replace("_", " ").title()
            reason_str = f" · <i>{_escape_html(reason)}</i>" if reason else ""
            lines.append(f"• {dot} <b>{_escape_html(opt)}</b> [{_escape_html(label)} · {mode}]: {_format_rs(p)}{reason_str}")
        if len(rows) > 20:
            lines.append(f"<i>...and {len(rows) - 20} more trades.</i>")
    else:
        lines.append("ℹ️ <i>No trades closed today.</i>")

    if available_funds is not None:
        lines.extend(["", f"💼 <b>Available Funds:</b> ₹{available_funds:,.2f}"])

    lines.extend(["", "⚡ <i>Nikhil Algo Trading Engine</i>"])
    summary = "\n".join(lines)
    send_telegram_message(summary, dedup_key=f"eod_{date_str}", cooldown_sec=300.0)
    return True
