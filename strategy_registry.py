"""Central Strategy Registry & Cross-Strategy Strike Conflict Resolver.

Adding a new strategy only requires:
1. Appending its descriptor to `STRATEGY_CATALOG` (auto-appears in Settings UI).
2. Starting its runner thread in `main.py` gated by `is_strategy_enabled(id, ...)`.
3. Calling `resolve_non_conflicting_strike(...)` before live option entry.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger("strategy_registry")

STRATEGY_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "trend_runner",
        "name": "Trend Runner",
        "description": "15m ORB + VIX Dual Confluence (NIFTY / SENSEX)",
        "instruments": ["NIFTY", "SENSEX"],
        "default_enabled": True,
    },
    {
        "id": "midpoint",
        "name": "50% Midpoint",
        "description": "NIFTY & SENSEX ATM 1m midpoint scalper",
        "instruments": ["NIFTY", "SENSEX"],
        "default_enabled": True,
    },
    {
        "id": "sensex_swing5",
        "name": "SENSEX 5-Bar Swing",
        "description": "SENSEX 1m 5-Bar Swing CE+PE (-15pt pullback · SL 35 · Trail 45/10 · VIX >= 14.0)",
        "instruments": ["SENSEX"],
        "default_enabled": False,
    },
    {
        "id": "nifty_5m_swing",
        "name": "NIFTY 5m 3-Bar Swing",
        "description": "NIFTY 5m 3-Bar Swing CE+PE (SL 20 · TGT 65 · Trail 20/6 · Body >= 10 · Max 1/day)",
        "instruments": ["NIFTY"],
        "default_enabled": False,
    },
    {
        "id": "sensex_5m_swing",
        "name": "SENSEX 5m 3-Bar Swing",
        "description": "SENSEX 5m 3-Bar Swing CE+PE (SL 60 · TGT 200 · Trail 65/22 · Body >= 30 · Max 1/day)",
        "instruments": ["SENSEX"],
        "default_enabled": False,
    },
]


def is_strategy_enabled(strategy_id: str, portfolio_cfg: Dict[str, Any]) -> bool:
    """Return True if `strategy_id` is enabled in portfolio_config setups (or its default)."""
    setups = (portfolio_cfg or {}).get("setups") or {}
    if strategy_id in setups:
        return bool(setups[strategy_id])
    for item in STRATEGY_CATALOG:
        if item["id"] == strategy_id:
            return bool(item.get("default_enabled", False))
    return False


def get_strategy_catalog(portfolio_cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return catalog items annotated with current enabled state from portfolio_config."""
    out: List[Dict[str, Any]] = []
    for item in STRATEGY_CATALOG:
        out.append({
            **item,
            "enabled": is_strategy_enabled(item["id"], portfolio_cfg),
        })
    return out


def resolve_non_conflicting_strike(
    owner_key: str,
    symbol: str,
    strike: int,
    opt_type: str,
    engines_dict: Dict[str, Any],
) -> int:
    """Shift strike by +-50 (NIFTY) / +-100 (SENSEX) if another live strategy holds the same strike+type."""
    sym_u = symbol.strip().upper()
    opt_u = opt_type.strip().upper()
    step = 100 if sym_u == "SENSEX" else 50
    delta = step if opt_u == "CE" else -step

    taken: set[int] = set()
    for key, eng in (engines_dict or {}).items():
        if str(key).lower() == owner_key.lower():
            continue
        pos = eng.get("active_position") if isinstance(eng, dict) else getattr(eng, "active_position", None)
        if not pos:
            continue
        pos_sym = str(pos.get("symbol") or ("NIFTY" if str(key).lower() in ("nifty", "midpoint") else str(key))).upper()
        if pos_sym != sym_u:
            continue
        if str(pos.get("opt_type") or "").upper() != opt_u:
            continue
        st_val = int(pos.get("strike") or 0)
        if st_val > 0:
            taken.add(st_val)

    cand = int(strike)
    for _ in range(5):
        if cand not in taken:
            break
        cand += delta

    if cand != int(strike):
        logger.info(f"[{owner_key.upper()}] Strike {strike}{opt_u} already live in another strategy; shifting to {cand}{opt_u}.")
    return cand
