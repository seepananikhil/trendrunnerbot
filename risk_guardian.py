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
    per_trade_auto_cut = os.getenv("PER_TRADE_AUTO_CUT", "true").strip().lower() in ("1", "true", "yes", "on")
    per_trade_target_auto = os.getenv("PER_TRADE_TARGET_AUTO", "false").strip().lower() in ("1", "true", "yes", "on")
    try:
        limit = float(os.getenv("MAX_DAILY_LOSS", "0") or 0.0)
    except ValueError:
        limit = 0.0
    try:
        per_trade_loss_limit = float(os.getenv("PER_TRADE_LOSS_LIMIT", "750.0") or 750.0)
    except ValueError:
        per_trade_loss_limit = 750.0
    try:
        per_trade_loss_pct = float(os.getenv("PER_TRADE_LOSS_PCT", "10.0") or 10.0)
    except ValueError:
        per_trade_loss_pct = 10.0
    try:
        per_trade_target_limit = float(os.getenv("PER_TRADE_TARGET_LIMIT", "1350.0") or 1350.0)
    except ValueError:
        per_trade_target_limit = 1350.0
    try:
        per_trade_target_pct = float(os.getenv("PER_TRADE_TARGET_PCT", "16.0") or 16.0)
    except ValueError:
        per_trade_target_pct = 16.0
    return {
        "enabled": enabled,
        "auto_close": auto_close,
        "daily_loss_limit": abs(limit),
        "per_trade_auto_cut": per_trade_auto_cut,
        "per_trade_loss_limit": abs(per_trade_loss_limit),
        "per_trade_loss_pct": abs(per_trade_loss_pct),
        "per_trade_target_auto": per_trade_target_auto,
        "per_trade_target_limit": abs(per_trade_target_limit),
        "per_trade_target_pct": abs(per_trade_target_pct),
    }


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

        total_pnl = 0.0
        open_positions = []
        for pos in rows:
            try:
                buy_amt = float(pos.get("buyAmt") or 0.0)
                sell_amt = float(pos.get("sellAmt") or 0.0)
                cf_buy_amt = float(pos.get("cfBuyAmt") or 0.0)
                cf_sell_amt = float(pos.get("cfSellAmt") or 0.0)
                fl_buy_qty = int(pos.get("flBuyQty") or 0) + int(pos.get("cfBuyQty") or 0)
                fl_sell_qty = int(pos.get("flSellQty") or 0) + int(pos.get("cfSellQty") or 0)
                net_qty = fl_buy_qty - fl_sell_qty
                mult = float(pos.get("multiplier") or 1.0)
                total_buy = buy_amt + cf_buy_amt
                total_sell = sell_amt + cf_sell_amt
                avg_px = 0.0
                if net_qty > 0 and fl_buy_qty > 0:
                    avg_px = round(total_buy / (fl_buy_qty * mult), 2)
                elif net_qty < 0 and fl_sell_qty > 0:
                    avg_px = round(total_sell / (fl_sell_qty * mult), 2)

                ltp = float(pos.get("ltp") or pos.get("lp") or 0.0)
                if ltp <= 0 and net_qty != 0:
                    tok_id = str(pos.get("tok") or pos.get("instrumentToken") or "").strip()
                    ex_seg = str(pos.get("exSeg") or "nse_fo")
                    if tok_id:
                        try:
                            q_res = client.quotes(instrument_tokens=[{"instrument_token": tok_id, "exchange_segment": ex_seg}], quote_type="ltp")
                            if isinstance(q_res, list) and q_res:
                                ltp = float(q_res[0].get("ltp") or 0.0)
                            elif isinstance(q_res, dict) and isinstance(q_res.get("message"), list) and q_res["message"]:
                                ltp = float(q_res["message"][0].get("ltp") or 0.0)
                        except Exception:
                            pass
                if ltp <= 0 and net_qty != 0:
                    ltp = avg_px

                realized_part = (sell_amt + cf_sell_amt) - (buy_amt + cf_buy_amt)
                unrealized_part = net_qty * ltp * mult if net_qty != 0 else 0.0
                pnl = realized_part + unrealized_part
                total_pnl += pnl

                if net_qty != 0:
                    sym_str = str(pos.get("trdSym") or pos.get("sym") or "")
                    ex_seg = str(pos.get("exSeg") or "nse_fo")
                    lot_sz = int(pos.get("lotSize") or (20 if "SENSEX" in sym_str.upper() else 65))
                    pos_unrealized = (ltp - avg_px) * net_qty * mult if (avg_px > 0 and ltp > 0) else 0.0
                    cost_basis = avg_px * abs(net_qty) * mult
                    pnl_pct = (pos_unrealized / cost_basis * 100.0) if cost_basis > 0 else 0.0
                    open_positions.append({
                        "symbol": sym_str,
                        "exchange": ex_seg,
                        "exchange_segment": ex_seg,
                        "product": str(pos.get("prod") or "NRML"),
                        "net_qty": net_qty,
                        "qty": abs(net_qty),
                        "lot_size": lot_sz,
                        "ltp": round(ltp, 2),
                        "last_price": round(ltp, 2),
                        "avg_price": avg_px,
                        "buy_avg": avg_px if net_qty > 0 else 0.0,
                        "sell_avg": avg_px if net_qty < 0 else 0.0,
                        "average_price": avg_px,
                        "pnl": round(pos_unrealized, 2),
                        "unrealized_pnl": round(pos_unrealized, 2),
                        "pnl_pct": round(pnl_pct, 2),
                    })
            except Exception:
                continue
        return round(total_pnl, 2), open_positions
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
    cut_sl = cfg.get("per_trade_auto_cut", True)
    book_tp = cfg.get("per_trade_target_auto", False)
    if not cut_sl and not book_tp:
        return []
    base_loss_rs = float(cfg.get("per_trade_loss_limit", 750.0) or 750.0)
    max_loss_pct = float(cfg.get("per_trade_loss_pct", 10.0) or 10.0)
    base_tp_rs = float(cfg.get("per_trade_target_limit", 1350.0) or 1350.0)
    max_tp_pct = float(cfg.get("per_trade_target_pct", 16.0) or 16.0)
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


_LAST_PNL_SNAP_TS: float = 0.0


def _record_daily_account_pnl(day: str, net_mtm: float) -> None:
    """Persist today's live Kotak account MTM P&L snapshot to data/performance/daily_account_pnl.csv."""
    global _LAST_PNL_SNAP_TS
    now = time.time()
    if (now - _LAST_PNL_SNAP_TS) < 30.0:
        return
    _LAST_PNL_SNAP_TS = now
    try:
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
        rows[day] = {
            "date": day,
            "net_pnl": f"{round(net_mtm, 2):.2f}",
            "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        }
        import csv
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["date", "net_pnl", "updated_at"])
            w.writeheader()
            for d in sorted(rows.keys()):
                w.writerow(rows[d])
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
