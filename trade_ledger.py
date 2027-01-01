"""Unified closed-trade ledger for per-strategy Paper/Live performance tracking.

Every closed trade from a live engine loop (Trend Runner, 50% Midpoint,
SENSEX 5-Bar Swing) is appended to ``strategy_trades.csv`` in the
performance directory with its strategy id and execution mode
(PAPER/LIVE), so the Performance page can break P&L down by
strategy x mode. Historical replay/backtest runs must not call this.
"""

from __future__ import annotations

import csv
import logging
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger("trade_ledger")

LEDGER_NAME = "strategy_trades.csv"
_LOCK = threading.Lock()

COLUMNS = [
    "date", "strategy_id", "mode", "symbol", "side", "option",
    "entry_time", "exit_time", "entry_price", "exit_price", "exit_reason",
    "sl", "final_sl", "target", "max_fav", "max_adv",
    "pnl_points", "option_entry_price", "option_exit_price",
    "option_pnl_points", "qty", "pnl_rupees",
]


def ledger_csv_path(perf_dir: Path) -> Path:
    return Path(perf_dir) / LEDGER_NAME


def _num(v) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def record_closed_trade(
    perf_dir: Path,
    *,
    date: str,
    strategy_id: str,
    mode: str,
    symbol: str,
    side: str = "",
    option: str = "",
    entry_time: str = "",
    exit_time: str = "",
    entry_price: float = 0.0,
    exit_price: float = 0.0,
    exit_reason: str = "",
    sl: float = 0.0,
    final_sl: float = 0.0,
    target: float = 0.0,
    max_fav: float = 0.0,
    max_adv: float = 0.0,
    pnl_points: float = 0.0,
    option_entry_price: float = 0.0,
    option_exit_price: float = 0.0,
    option_pnl_points: float = 0.0,
    qty: int = 0,
    pnl_rupees: float = 0.0,
) -> bool:
    """Append one closed trade to the ledger. Returns True on success."""
    if not strategy_id:
        return False
    mode_u = str(mode or "PAPER").strip().upper()
    if mode_u not in ("PAPER", "LIVE"):
        mode_u = "PAPER"
    row = {
        "date": str(date or "")[:10],
        "strategy_id": str(strategy_id).strip(),
        "mode": mode_u,
        "symbol": str(symbol or "").strip().upper(),
        "side": str(side or "").strip().upper(),
        "option": str(option or "").strip(),
        "entry_time": str(entry_time or "")[:5],
        "exit_time": str(exit_time or "")[:5],
        "entry_price": round(_num(entry_price), 2),
        "exit_price": round(_num(exit_price), 2),
        "exit_reason": str(exit_reason or "").strip(),
        "sl": round(_num(sl), 2),
        "final_sl": round(_num(final_sl), 2),
        "target": round(_num(target), 2),
        "max_fav": round(_num(max_fav), 2),
        "max_adv": round(_num(max_adv), 2),
        "pnl_points": round(_num(pnl_points), 2),
        "option_entry_price": round(_num(option_entry_price), 2),
        "option_exit_price": round(_num(option_exit_price), 2),
        "option_pnl_points": round(_num(option_pnl_points), 2),
        "qty": int(_num(qty)),
        "pnl_rupees": round(_num(pnl_rupees), 2),
    }
    path = ledger_csv_path(Path(perf_dir))
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                with path.open("r", encoding="utf-8", errors="replace") as rf:
                    existing_reader = list(csv.reader(rf))
                if existing_reader and existing_reader[0] != COLUMNS:
                    old_hdr = existing_reader[0]
                    migrated: list[dict] = []
                    for er in existing_reader[1:]:
                        if not er:
                            continue
                        # Map rows matching old header length; fallback to 17-col base schema if mixed
                        if len(er) == len(old_hdr):
                            d_row = dict(zip(old_hdr, er))
                        elif len(er) == len(COLUMNS):
                            d_row = dict(zip(COLUMNS, er))
                        else:
                            base17 = [
                                "date", "strategy_id", "mode", "symbol", "side", "option",
                                "entry_time", "exit_time", "entry_price", "exit_price", "exit_reason",
                                "pnl_points", "option_entry_price", "option_exit_price",
                                "option_pnl_points", "qty", "pnl_rupees",
                            ]
                            d_row = dict(zip(base17, er)) if len(er) == 17 else {}
                        if d_row:
                            migrated.append({c: d_row.get(c, "") for c in COLUMNS})
                    with path.open("w", newline="", encoding="utf-8") as wf:
                        w = csv.DictWriter(wf, fieldnames=COLUMNS)
                        w.writeheader()
                        w.writerows(migrated)
            is_new = not path.exists()
            with path.open("a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=COLUMNS)
                if is_new:
                    w.writeheader()
                w.writerow(row)
        return True
    except Exception as exc:  # never let tracking break trading
        logger.warning(f"[LEDGER] Failed to record {strategy_id}/{mode_u} trade: {exc}")
        return False
