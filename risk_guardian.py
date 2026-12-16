"""Single-User Risk Guardian & Hard Daily Loss Watcher.

Monitors real-time Kotak Neo account P&L during market hours and enforces
the configured MAX_DAILY_LOSS limit:
- On breach: squares off all open Kotak Neo positions at market, writes
  RISK_LOCK.json + STOP_TRADING, and dispatches a Telegram alert.
- Auto-resets at the start of each new trading day.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from broker_kotak import get_kotak_client, place_kotak_order
from telegram_notifier import notify_system

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent
RISK_LOCK_FILE = ROOT / "RISK_LOCK.json"
STOP_FILE = ROOT / "STOP_TRADING"
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("risk_guardian")


def today_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def is_market_hours() -> bool:
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return False
    t = now.time()
    return datetime.strptime("09:14", "%H:%M").time() <= t <= datetime.strptime("15:35", "%H:%M").time()


def get_guardian_config() -> dict:
    enabled = os.getenv("RISK_GUARDIAN_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
    auto_close = os.getenv("RISK_GUARDIAN_AUTO_CLOSE", "true").strip().lower() in ("1", "true", "yes", "on")
    lot_cap_enabled = os.getenv("LOT_CAP_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
    per_trade_auto_cut = os.getenv("PER_TRADE_AUTO_CUT", "false").strip().lower() in ("1", "true", "yes", "on")
    per_trade_target_auto = os.getenv("PER_TRADE_TARGET_AUTO", "false").strip().lower() in ("1", "true", "yes", "on")
    no_manual_trades = os.getenv("NO_MANUAL_TRADES", "true").strip().lower() in ("1", "true", "yes", "on")
    try:
        raw_daily = os.getenv("MAX_DAILY_LOSS", "").strip()
        limit = float(raw_daily) if raw_daily != "" else 0.0
    except ValueError:
        limit = 0.0
    try:
        per_trade_loss_limit = float(os.getenv("PER_TRADE_LOSS_LIMIT", "1000.0") or 1000.0)
    except ValueError:
        per_trade_loss_limit = 1000.0
    try:
        raw_pct = os.getenv("PER_TRADE_LOSS_PCT", "").strip()
        per_trade_loss_pct = float(raw_pct if raw_pct != "" else "0.0")
    except ValueError:
        per_trade_loss_pct = 0.0
    try:
        raw_cpl = os.getenv("CAPITAL_PER_LOT", "").strip()
        capital_per_lot = max(0.0, float(raw_cpl if raw_cpl != "" else "25000.0"))
    except ValueError:
        capital_per_lot = 25000.0
    try:
        max_lots_cap = max(0, int(float(os.getenv("MAX_LOTS_CAP", "0") or 0)))
    except ValueError:
        max_lots_cap = 0
    try:
        per_trade_target_limit = float(os.getenv("PER_TRADE_TARGET_LIMIT", "1350.0") or 1350.0)
    except ValueError:
        per_trade_target_limit = 1350.0
    try:
        per_trade_target_pct = float(os.getenv("PER_TRADE_TARGET_PCT", "16.0") or 16.0)
    except ValueError:
        per_trade_target_pct = 16.0
    if limit <= 0:
        open_bal = _get_today_opening_balance()
        try:
            cap_env = float(os.getenv("ACCOUNT_CAPITAL", "25000") or 25000.0)
        except ValueError:
            cap_env = 25000.0
        eff_cap = open_bal if (open_bal is not None and open_bal > 0) else max(25000.0, cap_env)
        limit = max(2000.0, round(eff_cap * 0.10, -2))
    return {
        "enabled": enabled,
        "auto_close": auto_close,
        "lot_cap_enabled": lot_cap_enabled,
        "daily_loss_limit": abs(limit),
        "per_trade_auto_cut": per_trade_auto_cut,
        "per_trade_loss_limit": abs(per_trade_loss_limit),
        "per_trade_loss_pct": abs(per_trade_loss_pct),
        "capital_per_lot": capital_per_lot,
        "max_lots_cap": max_lots_cap,
        "per_trade_target_auto": per_trade_target_auto,
        "per_trade_target_limit": abs(per_trade_target_limit),
        "per_trade_target_pct": abs(per_trade_target_pct),
        "no_manual_trades": no_manual_trades,
    }


def get_max_allowed_lots(capital: float | None = None) -> tuple[int, float, float]:
    """Return (max_lots, effective_capital, capital_per_lot) using 1 lot per ₹25,000 rule (0 = disabled)."""
    cfg = get_guardian_config()
    step = float(cfg.get("capital_per_lot") or 0.0)
    hard_cap = int(cfg.get("max_lots_cap") or 0)
    cap_env = 0.0
    try:
        cap_env = float(os.getenv("ACCOUNT_CAPITAL", "25000") or 25000.0)
    except ValueError:
        cap_env = 25000.0
    eff_cap = float(capital) if (capital is not None and capital > 0) else max(25000.0, cap_env)
    if step <= 0.0 and hard_cap <= 0:
        return 0, round(eff_cap, 2), 0.0
    max_lots = max(1, int(eff_cap // step)) if step > 0.0 else hard_cap
    if hard_cap > 0:
        max_lots = min(max_lots, hard_cap)
    return max_lots, round(eff_cap, 2), step


def validate_order_risk(
    requested_lots: int,
    symbol: str,
    open_positions: list[dict] | None = None,
    available_capital: float | None = None,
) -> tuple[bool, str]:
    """Enforce hard daily lock and 25k/lot total open lot cap."""
    locked, _ = is_risk_locked()
    if locked:
        return False, "Trading halted: Risk Guardian daily loss lock is active today."

    max_lots, eff_cap, step = get_max_allowed_lots(available_capital)
    if max_lots <= 0:
        return True, "OK"
    open_lots = 0.0
    for p in (open_positions or []):
        qty = abs(int(p.get("net_qty") or 0))
        if qty <= 0:
            continue
        p_sym = str(p.get("symbol") or "").strip().upper()
        lot_sz = int(p.get("lot_size") or (20 if "SENSEX" in p_sym else 65))
        open_lots += round(float(qty) / float(max(1, lot_sz)), 2)

    if (open_lots + requested_lots) > max_lots + 1e-6:
        return (
            False,
            f"Lot cap exceeded: ₹{eff_cap:,.0f} allows max {max_lots} lot(s) total (₹{step:,.0f}/lot). Open: {open_lots:g}, Requested: {requested_lots}.",
        )
    return True, "OK"


def is_risk_locked() -> tuple[bool, dict]:
    """Return (locked, info) for today's trading session."""
    if not RISK_LOCK_FILE.exists():
        return False, {}
    try:
        data = json.loads(RISK_LOCK_FILE.read_text(encoding="utf-8"))
        if data.get("date") == today_str() and data.get("locked"):
            return True, data
        # Stale lock from previous day -> auto-reset
        clear_risk_lock()
        return False, {}
    except Exception:
        return False, {}


def clear_risk_lock() -> None:
    if RISK_LOCK_FILE.exists():
        try:
            RISK_LOCK_FILE.unlink()
        except Exception:
            pass
    if STOP_FILE.exists():
        try:
            if "risk_guardian" in STOP_FILE.read_text(encoding="utf-8"):
                STOP_FILE.unlink()
        except Exception:
            pass


_LAST_KNOWN_LTPS: dict[str, float] = {}


def _fifo_open_legs(client, target_syms: set[str]) -> dict[str, tuple[float, float]]:
    """Compute (open_avg_price, realized_pnl) via FIFO from today's filled orders for re-entered symbols."""
    out: dict[str, tuple[float, float]] = {}
    if not target_syms:
        return out
    try:
        rep = client.order_report()
        rows = rep.get("data", []) if isinstance(rep, dict) else (rep if isinstance(rep, list) else [])
        by_sym: dict[str, list[dict]] = {}
        for o in rows:
            if not isinstance(o, dict):
                continue
            sym = str(o.get("trdSym") or o.get("sym") or "").strip()
            if sym not in target_syms:
                continue
            st = str(o.get("ordSt") or o.get("status") or "").lower()
            if "complete" not in st and "traded" not in st:
                continue
            by_sym.setdefault(sym, []).append(o)

        for sym, ords in by_sym.items():
            ords.sort(key=lambda x: str(x.get("ordDtTm") or x.get("nOrdNo") or ""))
            open_lots: list[list[float]] = []  # [signed_qty, price]
            realized = 0.0
            for o in ords:
                tt = str(o.get("trnsTp") or "").strip().upper()
                qty = int(o.get("fldQty") or o.get("qty") or 0)
                prc = float(o.get("avgPrc") or 0.0)
                if qty <= 0 or prc <= 0:
                    continue
                signed = qty if tt == "B" else -qty
                rem = signed
                while rem != 0 and open_lots and (open_lots[0][0] * rem < 0):
                    lot = open_lots[0]
                    mq = min(abs(rem), abs(int(lot[0])))
                    if lot[0] > 0:
                        realized += (prc - lot[1]) * mq
                        lot[0] -= mq
                        rem += mq
                    else:
                        realized += (lot[1] - prc) * mq
                        lot[0] += mq
                        rem -= mq
                    if lot[0] == 0:
                        open_lots.pop(0)
                if rem != 0:
                    open_lots.append([float(rem), prc])
            tot_q = sum(abs(l[0]) for l in open_lots)
            if tot_q > 0:
                open_avg = round(sum(abs(l[0]) * l[1] for l in open_lots) / tot_q, 2)
                out[sym] = (open_avg, round(realized, 2))
    except Exception:
        pass
    return out


def fetch_kotak_mtm_and_positions() -> tuple[float, list[dict]]:
    """Fetch current day realized + unrealized MTM P&L and open positions from Kotak Neo."""
    client = get_kotak_client()
    if not client:
        return 0.0, []
    try:
        resp = client.positions()
        if not isinstance(resp, dict):
            return 0.0, []
        rows = resp.get("data") or resp.get("result") or []
        if not isinstance(rows, list):
            return 0.0, []

        reentered_syms = {
            str(pos.get("trdSym") or pos.get("sym") or "").strip()
            for pos in rows
            if (int(pos.get("flBuyQty") or 0) + int(pos.get("cfBuyQty") or 0)) > 0
            and (int(pos.get("flSellQty") or 0) + int(pos.get("cfSellQty") or 0)) > 0
            and (
                (int(pos.get("flBuyQty") or 0) + int(pos.get("cfBuyQty") or 0))
                != (int(pos.get("flSellQty") or 0) + int(pos.get("cfSellQty") or 0))
            )
        }
        reentered_syms.discard("")
        fifo_map = _fifo_open_legs(client, reentered_syms) if reentered_syms else {}

        tot_realized = 0.0
        tot_unrealized = 0.0
        open_positions = []
        tokens = []
        for pos in rows:
            try:
                buy_amt = float(pos.get("buyAmt") or 0.0) + float(pos.get("cfBuyAmt") or 0.0)
                sell_amt = float(pos.get("sellAmt") or 0.0) + float(pos.get("cfSellAmt") or 0.0)
                fl_buy_qty = int(pos.get("flBuyQty") or 0) + int(pos.get("cfBuyQty") or 0)
                fl_sell_qty = int(pos.get("flSellQty") or 0) + int(pos.get("cfSellQty") or 0)
                net_qty = fl_buy_qty - fl_sell_qty
                mult = float(pos.get("multiplier") or 1.0)
                sym_str = str(pos.get("trdSym") or pos.get("sym") or "").strip()

                if net_qty == 0:
                    tot_realized += (sell_amt - buy_amt)
                    continue

                if sym_str in fifo_map:
                    fifo_avg, fifo_realized = fifo_map[sym_str]
                    buy_avg = fifo_avg if net_qty > 0 else 0.0
                    sell_avg = fifo_avg if net_qty < 0 else 0.0
                    tot_realized += fifo_realized
                else:
                    buy_avg = round(buy_amt / (fl_buy_qty * mult), 2) if fl_buy_qty > 0 else 0.0
                    sell_avg = round(sell_amt / (fl_sell_qty * mult), 2) if fl_sell_qty > 0 else 0.0
                    if net_qty > 0 and fl_sell_qty > 0:
                        tot_realized += round(sell_amt - (fl_sell_qty * buy_avg * mult), 2)
                    elif net_qty < 0 and fl_buy_qty > 0:
                        tot_realized += round((fl_buy_qty * sell_avg * mult) - buy_amt, 2)

                tok_id = str(pos.get("tok") or pos.get("instrumentToken") or "").strip()
                ex_seg = str(pos.get("exSeg") or "nse_fo")
                lot_sz = int(pos.get("lotSize") or (20 if "SENSEX" in sym_str.upper() else 65))
                if tok_id:
                    tokens.append({"instrument_token": tok_id, "exchange_segment": ex_seg})
                open_positions.append({
                    "tok": tok_id,
                    "symbol": sym_str,
                    "exchange": ex_seg,
                    "exchange_segment": ex_seg,
                    "product": str(pos.get("prod") or "NRML"),
                    "net_qty": net_qty,
                    "qty": abs(net_qty),
                    "lot_size": lot_sz,
                    "mult": mult,
                    "avg_price": buy_avg if net_qty > 0 else sell_avg,
                    "buy_avg": buy_avg,
                    "sell_avg": sell_avg,
                    "average_price": buy_avg if net_qty > 0 else sell_avg,
                })
            except Exception:
                continue

        quotes_map: dict[str, float] = {}
        missing_tokens = []
        try:
            from kotak_ws import get_ws_scrip_ltp, request_ws_scrip
        except Exception:
            get_ws_scrip_ltp = None  # type: ignore[assignment]
            request_ws_scrip = None  # type: ignore[assignment]

        for t_item in tokens:
            t_id = t_item["instrument_token"]
            t_seg = t_item["exchange_segment"]
            if request_ws_scrip is not None:
                request_ws_scrip(t_seg, t_id)
            ws_tick = get_ws_scrip_ltp(t_id, t_seg) if get_ws_scrip_ltp is not None else None
            if ws_tick and float(ws_tick.get("ltp") or 0.0) > 0:
                ltp_val = float(ws_tick["ltp"])
                quotes_map[t_id] = ltp_val
                _LAST_KNOWN_LTPS[t_id] = ltp_val
            else:
                missing_tokens.append(t_item)

        if missing_tokens:
            try:
                q_resp = client.quotes(instrument_tokens=missing_tokens, quote_type="ltp")
                q_items = q_resp if isinstance(q_resp, list) else (q_resp.get("data") or q_resp.get("result") or [] if isinstance(q_resp, dict) else [])
                for item in q_items:
                    if isinstance(item, dict):
                        t = str(item.get("exchange_token") or item.get("instrument_token") or item.get("tok") or "").strip()
                        try:
                            ltp_val = float(item.get("ltp") or 0.0)
                        except (ValueError, TypeError):
                            ltp_val = 0.0
                        if t and ltp_val > 0:
                            quotes_map[t] = ltp_val
                            _LAST_KNOWN_LTPS[t] = ltp_val
            except Exception:
                pass

        for p in open_positions:
            tok = p.get("tok", "")
            mult = p.get("mult", 1.0)
            net_qty = p["net_qty"]
            avg_px = p["avg_price"]
            ltp = quotes_map.get(tok) or _LAST_KNOWN_LTPS.get(tok) or _LAST_KNOWN_LTPS.get(p["symbol"]) or avg_px
            _LAST_KNOWN_LTPS[tok] = ltp
            _LAST_KNOWN_LTPS[p["symbol"]] = ltp
            if net_qty > 0:
                unrealized = round(net_qty * (ltp - p["buy_avg"]) * mult, 2)
                pnl_pct = round(((ltp - p["buy_avg"]) / p["buy_avg"]) * 100.0, 2) if p["buy_avg"] > 0 else 0.0
            else:
                unrealized = round(abs(net_qty) * (p["sell_avg"] - ltp) * mult, 2)
                pnl_pct = round(((p["sell_avg"] - ltp) / p["sell_avg"]) * 100.0, 2) if p["sell_avg"] > 0 else 0.0
            p["ltp"] = round(ltp, 2)
            p["last_price"] = round(ltp, 2)
            p["pnl"] = unrealized
            p["unrealized_pnl"] = unrealized
            p["pnl_pct"] = pnl_pct
            tot_unrealized += unrealized

        return round(tot_realized + tot_unrealized, 2), open_positions
    except Exception as exc:
        logger.debug(f"Risk guardian position fetch error: {exc}")
        return 0.0, []


_SQOFF_ERR_COOLDOWN: dict[str, float] = {}


def square_off_all_kotak_positions(open_positions: list[dict], reason: str) -> bool:
    """Close all open Kotak Neo positions at market. Returns True if all succeeded."""
    all_ok = True
    now_ts = time.time()
    for pos in open_positions:
        sym = pos["symbol"]
        net_qty = int(pos["net_qty"])
        if not sym or net_qty == 0:
            continue
        side = -1 if net_qty > 0 else 1
        qty = abs(net_qty)
        try:
            order_id, fill_px = place_kotak_order(
                symbol=sym,
                qty=qty,
                side=side,
                product=pos.get("product", "NRML"),
                exchange_segment=pos.get("exchange_segment"),
            )
            _SQOFF_ERR_COOLDOWN.pop(sym, None)
            logger.warning(f"Risk Guardian squared off {sym} qty={qty} side={side} -> order_id={order_id} @ {fill_px} ({reason})")
        except Exception as exc:
            all_ok = False
            logger.error(f"Risk Guardian square-off failed for {sym}: {exc}")
            if (now_ts - _SQOFF_ERR_COOLDOWN.get(sym, 0.0)) >= 300.0:
                _SQOFF_ERR_COOLDOWN[sym] = now_ts
                notify_system("Risk Guardian Square-Off Failed", f"Symbol: {sym}\nError: {exc}", level="ERROR")
    return all_ok


_PER_TRADE_COOLDOWN: dict[str, float] = {}


def enforce_per_trade_stops(open_positions: list[dict], cfg: dict) -> list[dict]:
    """Auto-close any open position that breaches per-lot SL or hits per-lot Target."""
    cut_sl = cfg.get("per_trade_auto_cut", False)
    book_tp = cfg.get("per_trade_target_auto", False)
    if not cut_sl and not book_tp:
        return []
    base_loss_rs = float(cfg.get("per_trade_loss_limit", 750.0) if cfg.get("per_trade_loss_limit") is not None else 750.0)
    max_loss_pct = float(cfg.get("per_trade_loss_pct", 0.0) if cfg.get("per_trade_loss_pct") is not None else 0.0)
    base_tp_rs = float(cfg.get("per_trade_target_limit", 1350.0) if cfg.get("per_trade_target_limit") is not None else 1350.0)
    max_tp_pct = float(cfg.get("per_trade_target_pct", 16.0) if cfg.get("per_trade_target_pct") is not None else 16.0)
    now = time.time()
    cuts: list[dict] = []

    for pos in open_positions:
        sym = str(pos.get("symbol", "")).strip()
        qty = abs(int(pos.get("net_qty", 0)))
        if not sym or qty <= 0:
            continue
        if (now - _PER_TRADE_COOLDOWN.get(sym, 0.0)) < 10.0:
            continue

        lot_sz = int(pos.get("lot_size") or (20 if "SENSEX" in sym.upper() else 65))
        lots = max(1.0, round(float(qty) / float(lot_sz), 2)) if lot_sz > 0 else 1.0
        max_loss_rs = base_loss_rs * lots
        target_rs = base_tp_rs * lots
        unrealized = float(pos.get("unrealized_pnl", pos.get("pnl", 0.0)) or 0.0)
        pnl_pct = float(pos.get("pnl_pct", 0.0) or 0.0)

        breached_rs = cut_sl and max_loss_rs > 0 and unrealized <= -max_loss_rs
        breached_pct = cut_sl and max_loss_pct > 0 and pnl_pct <= -max_loss_pct
        hit_tp_rs = book_tp and target_rs > 0 and unrealized >= target_rs
        hit_tp_pct = book_tp and max_tp_pct > 0 and pnl_pct >= max_tp_pct

        if breached_rs or breached_pct:
            _PER_TRADE_COOLDOWN[sym] = now
            reason = f"PER_TRADE_SL_HIT (Rs {unrealized:+,.2f} / {pnl_pct:+.1f}%, Limit -Rs {max_loss_rs:,.0f} / -{max_loss_pct:.0f}%)"
            logger.warning(f"Per-trade auto-cut triggered for {sym}: {reason}")
            ok = square_off_all_kotak_positions([pos], reason)
            if ok:
                cuts.append({"symbol": sym, "qty": qty, "unrealized": unrealized, "pnl_pct": pnl_pct})
                notify_system("Per-Trade SL Auto-Cut", f"{sym} (Qty {qty})\n{reason}", level="WARNING")
            else:
                _PER_TRADE_COOLDOWN[sym] = now + 110.0
        elif hit_tp_rs or hit_tp_pct:
            _PER_TRADE_COOLDOWN[sym] = now
            reason = f"PER_TRADE_TP_HIT (Rs {unrealized:+,.2f} / {pnl_pct:+.1f}%, Target +Rs {target_rs:,.0f} / +{max_tp_pct:.0f}%)"
            logger.info(f"Per-trade target hit for {sym}: {reason}")
            ok = square_off_all_kotak_positions([pos], reason)
            if ok:
                cuts.append({"symbol": sym, "qty": qty, "unrealized": unrealized, "pnl_pct": pnl_pct})
                notify_system("Per-Trade Target Booked", f"{sym} (Qty {qty})\n{reason}", level="INFO")
            else:
                _PER_TRADE_COOLDOWN[sym] = now + 110.0
    return cuts


_MANUAL_CUT_COOLDOWN: dict[str, float] = {}
_ALGO_REG_LOCK = threading.Lock()
_PENDING_ALGO_SYMBOLS: dict[str, float] = {}


def register_algo_symbol(symbol: str, ttl_sec: float = 60.0) -> None:
    """Register an option trading symbol BEFORE placing a live algo BUY so Risk Guardian never races with it."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return
    with _ALGO_REG_LOCK:
        _PENDING_ALGO_SYMBOLS[sym] = time.time() + max(5.0, float(ttl_sec))


def _is_pending_algo_symbol(symbol: str) -> bool:
    sym = str(symbol or "").strip().upper()
    now = time.time()
    with _ALGO_REG_LOCK:
        exp = _PENDING_ALGO_SYMBOLS.get(sym, 0.0)
        if exp > now:
            return True
        if sym in _PENDING_ALGO_SYMBOLS:
            del _PENDING_ALGO_SYMBOLS[sym]
    return False


def _get_algo_open_symbols_today() -> dict[str, int]:
    """Return net algo-opened qty per trading symbol from today's live_orders CSV (mode=LIVE, status=FILLED)."""
    net_by_sym: dict[str, int] = {}
    csv_path = ROOT / "data" / "live" / f"live_orders_{today_str()}.csv"
    if not csv_path.exists():
        return net_by_sym
    try:
        import csv
        with csv_path.open("r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if str(row.get("mode", "")).strip().upper() != "LIVE":
                    continue
                if str(row.get("status", "")).strip().upper() != "FILLED":
                    continue
                sym = str(row.get("symbol", "")).strip().upper()
                if not sym:
                    continue
                action = str(row.get("action", "")).strip().upper()
                qty = int(float(row.get("qty") or 0))
                if qty <= 0:
                    continue
                delta = qty if action == "BUY" else (-qty if action == "SELL" else 0)
                net_by_sym[sym] = net_by_sym.get(sym, 0) + delta
    except Exception as exc:
        logger.debug(f"Failed reading algo open symbols: {exc}")
    return net_by_sym


def enforce_no_manual_trades(open_positions: list[dict], cfg: dict) -> list[dict]:
    """Auto square-off any open Kotak position not opened by an algo strategy when NO_MANUAL_TRADES is enabled."""
    if not cfg.get("no_manual_trades") or not open_positions:
        return []
    algo_open = _get_algo_open_symbols_today()
    now = time.time()
    closed: list[dict] = []
    for pos in open_positions:
        sym = str(pos.get("symbol") or "").strip().upper()
        net_qty = int(pos.get("net_qty") or 0)
        if not sym or net_qty == 0:
            continue
        if algo_open.get(sym, 0) > 0 or _is_pending_algo_symbol(sym):
            continue
        last_try = _MANUAL_CUT_COOLDOWN.get(sym, 0.0)
        if (now - last_try) < 10.0:
            continue
        _MANUAL_CUT_COOLDOWN[sym] = now
        reason = "NO_MANUAL_TRADES_AUTO_SQUAREOFF"
        logger.warning(f"Manual trade detected for {sym} (net_qty={net_qty}); auto squaring off.")
        ok = square_off_all_kotak_positions([pos], reason)
        if ok:
            closed.append({"symbol": sym, "qty": abs(net_qty)})
            notify_system(
                "Manual Trade Blocked (Auto Square-Off)",
                f"{sym} (Qty {abs(net_qty)}) was not opened by the algo and was automatically squared off.",
                level="WARNING",
            )
    return closed


_OPENING_BAL_CACHE: tuple[str, float] = ("", 0.0)


def _get_today_opening_balance() -> float | None:
    """Return today's opening account balance from daily_account_pnl.csv (cached in memory)."""
    global _OPENING_BAL_CACHE
    day = today_str()
    if _OPENING_BAL_CACHE[0] == day and _OPENING_BAL_CACHE[1] > 0:
        return _OPENING_BAL_CACHE[1]
    csv_path = ROOT / "data" / "performance" / "daily_account_pnl.csv"
    if csv_path.exists():
        try:
            import csv
            with csv_path.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if str(r.get("date", "")).strip() == day:
                        val = float(r.get("opening_balance") or 0.0)
                        if val > 0:
                            _OPENING_BAL_CACHE = (day, val)
                            return val
        except Exception:
            pass
    return None


_LOT_CAP_COOLDOWN: dict[str, float] = {}


def enforce_lot_cap(open_positions: list[dict], cfg: dict, capital: float | None = None) -> list[dict]:
    """Square off excess lots if total open lots exceed max_allowed_lots (even if placed via broker app)."""
    if not cfg.get("lot_cap_enabled", True) or not cfg.get("auto_close", True) or not open_positions:
        return []
    eff_in = capital if (capital is not None and capital > 0) else _get_today_opening_balance()
    max_lots, eff_cap, step = get_max_allowed_lots(eff_in)
    if max_lots <= 0:
        return []
    parsed: list[tuple[dict, str, int, int, float]] = []
    total_lots = 0.0
    for p in open_positions:
        sym = str(p.get("symbol") or "").strip()
        net_qty = int(p.get("net_qty") or 0)
        if not sym or net_qty == 0:
            continue
        lot_sz = max(1, int(p.get("lot_size") or (20 if "SENSEX" in sym.upper() else 65)))
        pos_lots = round(float(abs(net_qty)) / float(lot_sz), 2)
        total_lots += pos_lots
        parsed.append((p, sym, net_qty, lot_sz, pos_lots))

    if total_lots <= max_lots + 1e-6:
        return []

    excess_lots = total_lots - max_lots
    now = time.time()
    trimmed: list[dict] = []
    # Trim largest positions first so excess exposure is reduced immediately
    for p, sym, net_qty, lot_sz, pos_lots in sorted(parsed, key=lambda x: x[4], reverse=True):
        if excess_lots <= 1e-6:
            break
        if (now - _LOT_CAP_COOLDOWN.get(sym, 0.0)) < 10.0:
            continue
        trim_lots = min(pos_lots, excess_lots)
        trim_qty = int(round(trim_lots * lot_sz))
        # Align to lot_sz multiple if >= 1 lot
        if trim_qty >= lot_sz:
            trim_qty = (trim_qty // lot_sz) * lot_sz
        if trim_qty <= 0:
            continue
        side = -1 if net_qty > 0 else 1
        prod = str(p.get("product") or "NRML")
        ex_seg = p.get("exchange_segment") or ("bse_fo" if "SENSEX" in sym.upper() else "nse_fo")
        _LOT_CAP_COOLDOWN[sym] = now
        try:
            oid, px = place_kotak_order(symbol=sym, qty=trim_qty, side=side, product=prod, exchange_segment=ex_seg)
            excess_lots -= round(float(trim_qty) / float(lot_sz), 2)
            trimmed.append({"symbol": sym, "qty": trim_qty, "order_id": oid, "price": px})
            logger.warning(
                f"Lot cap enforced: trimmed {trim_qty}x {sym} (open {total_lots:g} > max {max_lots} for ₹{eff_cap:,.0f} @ ₹{step:,.0f}/lot)"
            )
            notify_system(
                "Lot Cap Enforced — Excess Squared Off",
                f"Trimmed: {trim_qty}x {sym} @ ₹{px:.2f} (#{oid})\nAllowed: max {max_lots} lot(s) for ₹{eff_cap:,.0f} capital.",
                level="WARNING",
            )
        except Exception as exc:
            _LOT_CAP_COOLDOWN[sym] = now + 50.0
            logger.error(f"Lot cap trim failed for {sym}: {exc}")
    return trimmed


_LAST_PNL_SNAP_TS: float = 0.0


def _record_daily_account_pnl(day: str, net_mtm: float, current_balance: Optional[float] = None) -> None:
    """Persist today's live Kotak account balance (open/high/low/close) & MTM P&L to data/performance/daily_account_pnl.csv."""
    global _LAST_PNL_SNAP_TS
    now = time.time()
    if (now - _LAST_PNL_SNAP_TS) < 30.0:
        return
    _LAST_PNL_SNAP_TS = now
    try:
        if current_balance is None:
            from broker_kotak import available_kotak_funds
            f_res = available_kotak_funds()
            if f_res.get("ok") and f_res.get("available_equity_funds") is not None:
                bal_val = float(f_res["available_equity_funds"])
                if bal_val > 0:
                    current_balance = bal_val

        perf_dir = ROOT / "data" / "performance"
        perf_dir.mkdir(parents=True, exist_ok=True)
        csv_path = perf_dir / "daily_account_pnl.csv"
        rows: dict[str, dict] = {}
        if csv_path.exists():
            import csv
            with csv_path.open("r", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    d = str(r.get("date", "")).strip()
                    if d:
                        rows[d] = r

        prev = rows.get(day, {})
        prev_open = float(prev.get("opening_balance") or 0.0)
        prev_high = float(prev.get("high_balance") or 0.0)
        prev_low = float(prev.get("low_balance") or 0.0)

        if current_balance is not None and current_balance > 0:
            close_bal = round(current_balance, 2)
            open_bal = round(prev_open, 2) if prev_open > 0 else round(max(0.0, close_bal - net_mtm), 2)
            high_bal = round(max(prev_high, open_bal, close_bal), 2) if prev_high > 0 else round(max(open_bal, close_bal), 2)
            low_bal = round(min(prev_low, open_bal, close_bal), 2) if prev_low > 0 else round(min(open_bal, close_bal), 2)
        else:
            open_bal = round(prev_open, 2)
            close_bal = round(float(prev.get("closing_balance") or 0.0), 2)
            high_bal = round(prev_high, 2)
            low_bal = round(prev_low, 2)

        day_pnl = round(close_bal - open_bal, 2) if (open_bal > 0 and close_bal > 0) else round(net_mtm, 2)
        rows[day] = {
            "date": day,
            "opening_balance": f"{open_bal:.2f}" if open_bal > 0 else "",
            "closing_balance": f"{close_bal:.2f}" if close_bal > 0 else "",
            "high_balance": f"{high_bal:.2f}" if high_bal > 0 else "",
            "low_balance": f"{low_bal:.2f}" if low_bal > 0 else "",
            "net_pnl": f"{day_pnl:.2f}",
            "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        }
        import csv
        fieldnames = ["date", "opening_balance", "closing_balance", "high_balance", "low_balance", "net_pnl", "updated_at"]
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for d in sorted(rows.keys()):
                row_out = {k: rows[d].get(k, "") for k in fieldnames}
                w.writerow(row_out)
    except Exception as exc:
        logger.debug(f"Daily account PnL snapshot error: {exc}")


def _guardian_loop(stop_event: threading.Event) -> None:
    logger.info("Risk Guardian started.")
    last_day = today_str()
    while not stop_event.is_set():
        try:
            cur_day = today_str()
            if cur_day != last_day:
                clear_risk_lock()
                last_day = cur_day

            cfg = get_guardian_config()
            if not cfg["enabled"] or not is_market_hours():
                time.sleep(10)
                continue

            total_pnl, open_positions = fetch_kotak_mtm_and_positions()
            _record_daily_account_pnl(cur_day, total_pnl)
            locked, _ = is_risk_locked()

            if locked:
                if cfg["auto_close"] and open_positions:
                    square_off_all_kotak_positions(open_positions, "POST_BREACH_GUARD")
                time.sleep(2)
                continue

            if open_positions:
                manual_cuts = enforce_no_manual_trades(open_positions, cfg)
                if manual_cuts:
                    total_pnl, open_positions = fetch_kotak_mtm_and_positions()
            if open_positions:
                trimmed = enforce_lot_cap(open_positions, cfg)
                if trimmed:
                    total_pnl, open_positions = fetch_kotak_mtm_and_positions()
            if open_positions:
                cuts = enforce_per_trade_stops(open_positions, cfg)
                if cuts:
                    total_pnl, open_positions = fetch_kotak_mtm_and_positions()

            limit = cfg["daily_loss_limit"]
            if limit > 0 and total_pnl <= -limit:
                logger.error(f"DAILY LOSS LIMIT BREACHED: P&L ₹{total_pnl:+,.2f} <= -₹{limit:,.2f}")
                lock_payload = {
                    "date": cur_day,
                    "locked": True,
                    "limit": limit,
                    "pnl": total_pnl,
                    "breached_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                }
                RISK_LOCK_FILE.write_text(json.dumps(lock_payload, indent=2), encoding="utf-8")
                STOP_FILE.write_text(f"risk_guardian_halt @ {lock_payload['breached_at']}\n", encoding="utf-8")

                if cfg["auto_close"] and open_positions:
                    square_off_all_kotak_positions(open_positions, "DAILY_LOSS_LIMIT_BREACH")

                notify_system(
                    "RISK GUARDIAN BREACH — TRADING HALTED",
                    f"Daily P&L: ₹{total_pnl:+,.2f}\nLimit: -₹{limit:,.2f}\nAll open positions squared off and trading locked for {cur_day}.",
                    level="ERROR",
                )
        except Exception as exc:
            logger.warning(f"Risk Guardian loop error: {exc}")
        time.sleep(2)


def start_risk_guardian(stop_event: threading.Event | None = None) -> threading.Thread:
    ev = stop_event or threading.Event()
    t = threading.Thread(target=_guardian_loop, args=(ev,), daemon=True, name="risk-guardian")
    t.start()
    return t
