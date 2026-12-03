"""Lightweight Single-User Interactive Telegram Bot.

Strictly authorized for the single configured TELEGRAM_CHAT_ID.
Commands:
  /status    - Engine mode, Kotak session, Risk Guardian & active positions
  /funds     - Live available margin from Kotak Neo
  /positions - Open Kotak Neo positions & real-time MTM P&L
  /buy       - Interactive 1-tap option buy menu (SENSEX / NIFTY)
  /exit      - Open positions with live P&L & 1-tap exit buttons
  /login     - Trigger fresh Kotak Neo TOTP + MPIN authentication
  /pause     - Pause new trade entries (writes STOP_TRADING)
  /resume    - Resume trade entries (if not risk-locked)
  /eod       - Send today's P&L summary
  /help      - Show available commands
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import requests

from broker_kotak import (
    available_kotak_funds,
    get_kotak_client,
    kotak_login,
    kotak_token_status,
    place_kotak_order,
)
from option_pricing import _get_or_search_scrip, get_live_option_pair_ltp
from risk_guardian import (
    _get_today_opening_balance,
    fetch_kotak_mtm_and_positions,
    get_max_allowed_lots,
    is_risk_locked,
    square_off_all_kotak_positions,
    validate_order_risk,
)
from telegram_notifier import dispatch_daily_eod_report, load_telegram_config

logger = logging.getLogger("telegram_bot")

ROOT = Path(__file__).resolve().parent
STOP_FILE = ROOT / "STOP_TRADING"


def _send_reply(bot_token: str, chat_id: str, text: str, reply_markup: Optional[dict] = None) -> None:
    try:
        payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json=payload,
            timeout=10,
        )
    except Exception as exc:
        logger.warning(f"Telegram reply failed: {exc}")


def _edit_reply(bot_token: str, chat_id: str, message_id: int, text: str, reply_markup: Optional[dict] = None) -> None:
    try:
        payload: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/editMessageText",
            json=payload,
            timeout=10,
        )
    except Exception as exc:
        logger.warning(f"Telegram edit failed: {exc}")


def _answer_callback(bot_token: str, callback_id: str, text: str = "") -> None:
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery",
            json={"callback_query_id": callback_id, "text": text[:180]},
            timeout=5,
        )
    except Exception:
        pass


def _get_spot_and_weekly_expiry(sym: str) -> tuple[float, int, str]:
    spot = 83400.0 if sym == "SENSEX" else 25650.0
    try:
        from web_panel import _get_available_expiries, _get_latest_market_quotes
        q = _get_latest_market_quotes(allow_rest=True)
        val = float((q.get(sym.lower(), {}) or {}).get("ltp") or 0.0)
        if val > 0:
            spot = val
        step = 100 if sym == "SENSEX" else 50
        atm = int(round(spot / step) * step)
        exps = _get_available_expiries(sym, atm_strike=atm)
        cur_exp = exps[0] if exps else ""
        return spot, atm, cur_exp
    except Exception:
        step = 100 if sym == "SENSEX" else 50
        return spot, int(round(spot / step) * step), ""


def _build_buy_root_menu() -> tuple[str, dict]:
    max_lots, eff_cap, _ = get_max_allowed_lots(_get_today_opening_balance())
    text = (
        "⚡ <b>QUICK ATM OPTION BUY</b>\n"
        f"Capital: <b>₹{eff_cap:,.0f}</b> · Max Allowed: <b>{max_lots} Lot(s)</b>\n"
        "Choose index:"
    )
    markup = {
        "inline_keyboard": [
            [
                {"text": "📈 SENSEX (ATM)", "callback_data": "buy_idx:SENSEX:1"},
                {"text": "📊 NIFTY (ATM)", "callback_data": "buy_idx:NIFTY:1"},
            ]
        ]
    }
    return text, markup


def _build_buy_strikes_menu(sym: str, lots: int) -> tuple[str, dict]:
    max_lots, _, _ = get_max_allowed_lots(_get_today_opening_balance())
    lots = max(1, min(lots, max_lots))
    spot, atm, cur_exp = _get_spot_and_weekly_expiry(sym)
    lot_sz = 20 if sym == "SENSEX" else 65

    ce_px = pe_px = 0.0
    try:
        ce_q, pe_q = get_live_option_pair_ltp(sym, atm, expiry_date=cur_exp or None, bypass_cache=False, allow_reconnect=False)
        ce_px = float((ce_q or {}).get("ltp") or 0.0)
        pe_px = float((pe_q or {}).get("ltp") or 0.0)
        if not cur_exp:
            cur_exp = str((ce_q or pe_q or {}).get("expiry") or "")
    except Exception:
        pass

    ce_lbl = f"🟢 BUY {atm} CE (₹{ce_px:.1f})" if ce_px > 0 else f"🟢 BUY {atm} CE"
    pe_lbl = f"🔴 BUY {atm} PE (₹{pe_px:.1f})" if pe_px > 0 else f"🔴 BUY {atm} PE"
    exp_tag = cur_exp or "auto"

    rows = [
        [
            {"text": ce_lbl, "callback_data": f"buy_go:{sym}:{atm}:CE:{lots}:{exp_tag}"},
            {"text": pe_lbl, "callback_data": f"buy_go:{sym}:{atm}:PE:{lots}:{exp_tag}"},
        ]
    ]

    lot_row = []
    if lots > 1:
        lot_row.append({"text": "➖ 1 Lot", "callback_data": f"buy_idx:{sym}:{lots - 1}"})
    lot_row.append({"text": f"Lots: {lots}/{max_lots} ({lots * lot_sz} Qty)", "callback_data": f"buy_idx:{sym}:{lots}"})
    if lots < max_lots:
        lot_row.append({"text": "➕ 1 Lot", "callback_data": f"buy_idx:{sym}:{lots + 1}"})
    rows.append(lot_row)
    rows.append([
        {"text": "🔄 Refresh", "callback_data": f"buy_idx:{sym}:{lots}"},
        {"text": "⬅️ Back", "callback_data": "buy_root"},
    ])

    text = (
        f"⚡ <b>{sym} WEEKLY ATM</b>\n"
        f"Spot: <b>{spot:,.1f}</b> · ATM: <b>{atm}</b>\n"
        f"Expiry: <b>{cur_exp or 'Current Weekly'}</b> · Size: <b>{lots} Lot(s) ({lots * lot_sz} Qty)</b>\n"
        "Tap CE or PE to BUY at Market:"
    )
    return text, {"inline_keyboard": rows}


def _build_exit_menu() -> tuple[str, Optional[dict]]:
    pnl, positions = fetch_kotak_mtm_and_positions()
    if not positions:
        return f"📭 No open Kotak Neo positions.\nToday's MTM P&amp;L: <b>₹{pnl:+,.2f}</b>", None

    lines = [f"📌 <b>OPEN POSITIONS</b> (MTM: <b>₹{pnl:+,.2f}</b>)"]
    rows = []
    for idx, p in enumerate(positions):
        sym = str(p.get("symbol") or "")
        qty = int(p.get("net_qty") or 0)
        unr = float(p.get("unrealized_pnl", p.get("pnl", 0.0)) or 0.0)
        ltp = float(p.get("ltp") or 0.0)
        lines.append(f"• <code>{sym}</code> | Qty: {qty} | LTP: ₹{ltp:.2f} | P&amp;L: <b>₹{unr:+,.2f}</b>")
        rows.append([{"text": f"❌ Exit {sym} (₹{unr:+,.0f})", "callback_data": f"exit_sym:{sym}"}])

    action_row = [{"text": "🔄 Refresh P&L", "callback_data": "exit_refresh"}]
    if len(positions) > 1:
        action_row.append({"text": "🚨 Exit ALL", "callback_data": "exit_all"})
    rows.append(action_row)
    return "\n".join(lines), {"inline_keyboard": rows}


def _handle_callback(bot_token: str, chat_id: str, cb: dict) -> None:
    cb_id = str(cb.get("id") or "")
    data = str(cb.get("data") or "")
    msg = cb.get("message") or {}
    msg_id = int(msg.get("message_id") or 0)

    if data == "buy_root":
        _answer_callback(bot_token, cb_id)
        t, m = _build_buy_root_menu()
        _edit_reply(bot_token, chat_id, msg_id, t, m)
        return

    if data.startswith("buy_idx:"):
        parts = data.split(":")
        sym = parts[1] if len(parts) > 1 else "SENSEX"
        lots = int(parts[2]) if len(parts) > 2 else 1
        _answer_callback(bot_token, cb_id, f"Loading {sym}...")
        t, m = _build_buy_strikes_menu(sym, lots)
        _edit_reply(bot_token, chat_id, msg_id, t, m)
        return

    if data.startswith("buy_go:"):
        parts = data.split(":")
        sym = parts[1]
        strike = int(parts[2])
        opt_type = parts[3]
        lots = max(1, int(parts[4]))
        exp_raw = parts[5] if len(parts) > 5 else ""
        expiry = None if (not exp_raw or exp_raw == "auto") else exp_raw
        tok = kotak_token_status(auto_login=True)
        if not tok.get("valid"):
            _answer_callback(bot_token, cb_id, "Kotak session disconnected")
            _send_reply(bot_token, chat_id, "❌ Kotak Neo session disconnected. Send /login first.")
            return
        client = get_kotak_client()
        if not client:
            _answer_callback(bot_token, cb_id, "Kotak client unavailable")
            return
        scrip = _get_or_search_scrip(client, sym, strike, opt_type, expiry_date=expiry)
        opt_sym = str((scrip or {}).get("symbol") or "").strip()
        if not opt_sym:
            _answer_callback(bot_token, cb_id, "Contract not found")
            _send_reply(bot_token, chat_id, f"❌ Contract not found for {sym} {strike} {opt_type} ({expiry or 'weekly'}).")
            return
        _, open_pos = fetch_kotak_mtm_and_positions()
        ok_risk, msg_risk = validate_order_risk(lots, opt_sym, open_pos, available_capital=_get_today_opening_balance())
        if not ok_risk:
            _answer_callback(bot_token, cb_id, "Blocked by Risk Guardian")
            _send_reply(bot_token, chat_id, f"🛡️ <b>Blocked:</b> {msg_risk}")
            return
        lot_sz = 20 if sym == "SENSEX" else 65
        qty = lots * lot_sz
        ex_seg = "bse_fo" if sym == "SENSEX" else "nse_fo"
        try:
            oid, fill_px = place_kotak_order(symbol=opt_sym, qty=qty, side=1, product="NRML", exchange_segment=ex_seg)
            _answer_callback(bot_token, cb_id, f"Filled @ ₹{fill_px:.2f}")
            _send_reply(bot_token, chat_id, f"✅ <b>FILLED BUY {qty}x</b> <code>{opt_sym}</code> @ <b>₹{fill_px:.2f}</b> (#{oid})")
        except Exception as exc:
            _answer_callback(bot_token, cb_id, "Order failed")
            _send_reply(bot_token, chat_id, f"❌ <b>Order Rejected:</b> {exc}")
        return

    if data == "exit_refresh":
        _answer_callback(bot_token, cb_id, "Refreshed")
        t, m = _build_exit_menu()
        _edit_reply(bot_token, chat_id, msg_id, t, m)
        return

    if data == "exit_all":
        _, positions = fetch_kotak_mtm_and_positions()
        if not positions:
            _answer_callback(bot_token, cb_id, "No open positions")
            return
        ok = square_off_all_kotak_positions(positions, "TELEGRAM_EXIT_ALL")
        _answer_callback(bot_token, cb_id, "Exit all sent" if ok else "Exit all failed")
        _send_reply(bot_token, chat_id, "✅ <b>Exited all open positions.</b>" if ok else "❌ Exit all encountered an error.")
        return

    if data.startswith("exit_sym:"):
        target_sym = data.split(":", 1)[1].strip()
        _, positions = fetch_kotak_mtm_and_positions()
        match = next((p for p in positions if str(p.get("symbol") or "").strip() == target_sym), None)
        if not match:
            _answer_callback(bot_token, cb_id, "Position already closed")
            t, m = _build_exit_menu()
            _edit_reply(bot_token, chat_id, msg_id, t, m)
            return
        net_qty = int(match.get("net_qty") or 0)
        side = -1 if net_qty > 0 else 1
        try:
            oid, fill_px = place_kotak_order(
                symbol=target_sym,
                qty=abs(net_qty),
                side=side,
                product=str(match.get("product") or "NRML"),
                exchange_segment=match.get("exchange_segment") or None,
            )
            _answer_callback(bot_token, cb_id, f"Exited @ ₹{fill_px:.2f}")
            _send_reply(bot_token, chat_id, f"✅ <b>EXITED</b> <code>{target_sym}</code> ({abs(net_qty)} qty) @ <b>₹{fill_px:.2f}</b> (#{oid})")
        except Exception as exc:
            _answer_callback(bot_token, cb_id, "Exit failed")
            _send_reply(bot_token, chat_id, f"❌ Exit failed for <code>{target_sym}</code>: {exc}")
        return


def _handle_command(cmd: str, status_provider: Optional[Callable[[], str]] = None) -> tuple[str, Optional[dict]]:
    cmd = cmd.strip().lower().split()[0].split("@")[0]

    if cmd in ("/start", "/help"):
        return (
            "🤖 <b>Single-Tenant Trading Engine</b>\n\n"
            "/buy — 1-tap option buy menu (SENSEX / NIFTY)\n"
            "/exit — Open positions with P&amp;L &amp; 1-tap exit\n"
            "/status — Engine, session &amp; active position status\n"
            "/funds — Available Kotak Neo margin\n"
            "/positions — Open Kotak positions &amp; MTM P&amp;L\n"
            "/login — Refresh Kotak Neo TOTP session\n"
            "/pause — Pause new trade entries\n"
            "/resume — Resume trade entries\n"
            "/eod — Send today's P&amp;L summary"
        ), None

    if cmd == "/buy":
        return _build_buy_root_menu()

    if cmd == "/exit":
        return _build_exit_menu()

    if cmd == "/status":
        tok = kotak_token_status(auto_login=False)
        locked, lock_info = is_risk_locked()
        paused = STOP_FILE.exists()
        mode = os.getenv("TRADING_MODE", "paper").strip().upper()
        lines = [
            f"📊 <b>ENGINE STATUS</b>",
            f"Mode: <b>{mode}</b>",
            f"Kotak Session: {'✅ Valid (' + str(tok.get('ucc', '')) + ')' if tok.get('valid') else '❌ ' + str(tok.get('reason', 'Expired'))}",
            f"Risk Lock: {'🔒 LOCKED (Loss ₹' + str(lock_info.get('pnl', 0)) + ')' if locked else '🟢 Clear'}",
            f"Entries Paused: {'⏸️ Yes' if paused else '▶️ Active'}",
        ]
        if status_provider:
            extra = status_provider()
            if extra:
                lines.append("")
                lines.append(extra)
        return "\n".join(lines), None

    if cmd == "/funds":
        res = available_kotak_funds()
        if res.get("ok"):
            return f"💰 Available Margin: <b>₹{res.get('available_equity_funds', 0.0):,.2f}</b>", None
        return f"❌ Margin check failed: {res.get('error', 'Unknown error')}", None

    if cmd == "/positions":
        pnl, positions = fetch_kotak_mtm_and_positions()
        if not positions:
            return f"📭 No open Kotak Neo positions.\nToday's MTM P&amp;L: <b>₹{pnl:+,.2f}</b>", None
        lines = [f"📌 <b>OPEN POSITIONS</b> (MTM: <b>₹{pnl:+,.2f}</b>)"]
        for p in positions:
            lines.append(f"• <code>{p['symbol']}</code> | Qty: {p['net_qty']} | P&amp;L: ₹{p['pnl']:+,.2f}")
        return "\n".join(lines), None

    if cmd == "/login":
        res = kotak_login()
        if res.get("ok"):
            return f"✅ Kotak Neo authenticated for UCC <code>{res.get('ucc')}</code> ({res.get('greeting_name', '')})", None
        return f"❌ Kotak Neo login failed: {res.get('error')}", None

    if cmd == "/pause":
        STOP_FILE.write_text("manual_telegram_pause\n", encoding="utf-8")
        return "⏸️ New trade entries <b>PAUSED</b>.", None

    if cmd == "/resume":
        locked, _ = is_risk_locked()
        if locked:
            return "🔒 Cannot resume: Risk Guardian daily loss lock is active for today.", None
        if STOP_FILE.exists():
            STOP_FILE.unlink()
        return "▶️ Trading entries <b>RESUMED</b>.", None

    if cmd == "/eod":
        dispatch_daily_eod_report()
        return "📨 EOD report dispatched.", None

    return "Unknown command. Send /help for available commands.", None


def _poll_loop(stop_event: threading.Event, status_provider: Optional[Callable[[], str]]) -> None:
    cfg = load_telegram_config()
    if not cfg["enabled"] or not cfg["bot_token"] or not cfg["chat_id"]:
        logger.info("Telegram bot poller disabled (missing token or chat_id).")
        return

    bot_token = cfg["bot_token"]
    allowed_chat_id = str(cfg["chat_id"]).strip()
    offset = 0
    logger.info("Single-user Telegram bot poller started.")

    while not stop_event.is_set():
        try:
            resp = requests.get(
                f"https://api.telegram.org/bot{bot_token}/getUpdates",
                params={"offset": offset, "timeout": 25},
                timeout=35,
            )
            if resp.status_code != 200:
                time.sleep(5)
                continue

            data = resp.json()
            for upd in data.get("result", []):
                offset = max(offset, int(upd["update_id"]) + 1)
                cb = upd.get("callback_query")
                if cb:
                    cb_chat_id = str(((cb.get("message") or {}).get("chat") or {}).get("id", "")).strip()
                    if cb_chat_id == allowed_chat_id:
                        _handle_callback(bot_token, allowed_chat_id, cb)
                    continue

                msg = upd.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
                text = str(msg.get("text") or "").strip()

                # Strict single-user isolation: ignore any unauthorized chat IDs
                if chat_id != allowed_chat_id or not text.startswith("/"):
                    continue

                reply, markup = _handle_command(text, status_provider=status_provider)
                _send_reply(bot_token, allowed_chat_id, reply, reply_markup=markup)
        except Exception as exc:
            logger.debug(f"Telegram poll error: {exc}")
            time.sleep(5)


def start_telegram_bot(
    stop_event: Optional[threading.Event] = None,
    status_provider: Optional[Callable[[], str]] = None,
) -> threading.Thread:
    ev = stop_event or threading.Event()
    t = threading.Thread(target=_poll_loop, args=(ev, status_provider), daemon=True, name="telegram-bot")
    t.start()
    return t
