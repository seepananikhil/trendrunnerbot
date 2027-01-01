"""Central Strategy Registry & Cross-Strategy Strike Conflict Resolver.

Adding a new strategy only requires:
1. Appending its descriptor to `STRATEGY_CATALOG` (auto-appears in Settings UI).
2. Starting its runner thread in `main.py` gated by `is_strategy_enabled(id, ...)`.
3. Calling `resolve_non_conflicting_strike(...)` before live option entry.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List

logger = logging.getLogger("strategy_registry")

STRATEGY_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "trend_runner",
        "name": "Trend Runner (NIFTY)",
        "description": "15m ORB + VIX Dual Confluence (NIFTY)",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "trend_runner_sensex",
        "name": "Trend Runner (SENSEX)",
        "description": "15m ORB + VIX Dual Confluence (SENSEX)",
        "instruments": ["SENSEX"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "trend_runner_expiry",
        "name": "Trend Runner Expiry (NIFTY)",
        "description": "NIFTY expiry-day W1 ATM sidecar with strict spot-point target",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "trend_runner_expiry_sensex",
        "name": "Trend Runner Expiry (SENSEX)",
        "description": "SENSEX expiry-day W1 ATM sidecar with strict spot-point target",
        "instruments": ["SENSEX"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "midpoint",
        "name": "50% Midpoint (NIFTY)",
        "description": "NIFTY ATM 1m midpoint scalper",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "midpoint_sensex",
        "name": "50% Midpoint (SENSEX)",
        "description": "SENSEX ATM 1m midpoint scalper",
        "instruments": ["SENSEX"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "vwap_cvd_b1m",
        "name": "VWAP+CVD B_1m E1 (NIFTY)",
        "description": "Frozen ±1 SD Breakout + POLARITY CVD (paper-only, shadows E3/E4 exits)",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "morning_fno",
        "name": "9:40 Intraday Stocks (MIS)",
        "description": "Nifty 500 {57960} · 15m PDH/PDL · ±3.0% · Vol >= 3x · Top 2/side · SL 0.8% · Hold 15:15 EOD (paper-only)",
        "instruments": ["MIS"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "futures_vwap_1sd_cvd",
        "name": "Fut 5m VWAP 1SD + CVD",
        "description": "5m 2 consec closes > VWAP+/-1SD + CVD + OI buildup (paper-only, DUAL_LOST exit)",
        "instruments": ["NIFTY"],
        "default_enabled": False,
        "default_mode": "paper",
    },
    {
        "id": "futures_box_cvd_bo",
        "name": "Fut 6b Box + CVD (Vol>=1.2x)",
        "description": "5m 6-bar box (<=40p) + CVD shift + Vol>=1.2x (paper-only, 1.5R TP)",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "futures_pdh_pdl_absorption",
        "name": "Fut PDH/PDL Trap (Vol>=1.5x)",
        "description": "5m PDH/PDL trap wick + Vol>=1.5x absorption (paper-only, 2.0R TP)",
        "instruments": ["NIFTY"],
        "default_enabled": False,
        "default_mode": "paper",
    },
    {
        "id": "futures_1m_sustained_vwap_cvd",
        "name": "Fut 1m Sust VWAP + CVD",
        "description": "1m 5-bar sustained < VWAP + bearish CVD slope (10:15-11:15, paper-only, SL=25p TP=50p)",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
    },
    {
        "id": "futures_1m_sust_vwap_cvd_runner",
        "name": "Fut 1m Sust VWAP + CVD (Runner)",
        "description": "1m 5-bar sustained < VWAP + bearish CVD slope (10:15-11:15, +50p arm -> lock +25p + 1m close > VWAP)",
        "instruments": ["NIFTY"],
        "default_enabled": True,
        "default_mode": "paper",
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


def _global_live() -> bool:
    """Global fallback live flag from TRADING_MODE env (same semantics as main.is_live_mode)."""
    return os.getenv("TRADING_MODE", "paper").strip().lower() == "live"


def strategy_configured_mode(strategy_id: str, portfolio_cfg: Dict[str, Any]) -> str:
    """Configured per-strategy mode: 'global' (follow TRADING_MODE), 'paper', or 'live'."""
    modes = (portfolio_cfg or {}).get("modes") or {}
    v = str(modes.get(strategy_id) or "").strip().lower()
    if v in ("paper", "live", "global"):
        return v
    for item in STRATEGY_CATALOG:
        if item["id"] == strategy_id:
            dm = str(item.get("default_mode") or "global").strip().lower()
            if dm in ("paper", "live"):
                return dm
    return "global"


def is_strategy_live(strategy_id: str, portfolio_cfg: Dict[str, Any]) -> bool:
    """Effective live/paper for a strategy: explicit per-strategy mode wins over the global mode."""
    cfg_mode = strategy_configured_mode(strategy_id, portfolio_cfg)
    if cfg_mode == "live":
        return True
    if cfg_mode == "paper":
        return False
    return _global_live()


def get_strategy_catalog(portfolio_cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return catalog items annotated with enabled + mode state from portfolio_config."""
    out: List[Dict[str, Any]] = []
    for item in STRATEGY_CATALOG:
        sid = item["id"]
        cfg_mode = strategy_configured_mode(sid, portfolio_cfg)
        out.append({
            **item,
            "enabled": is_strategy_enabled(sid, portfolio_cfg),
            "mode": cfg_mode,
            "effective_mode": "live" if is_strategy_live(sid, portfolio_cfg) else "paper",
            "live": is_strategy_live(sid, portfolio_cfg),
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
        raw_sym = pos.get("symbol") or (getattr(eng, "symbol", None) if not isinstance(eng, dict) else None)
        if not raw_sym:
            kl = str(key).lower()
            raw_sym = "SENSEX" if "sensex" in kl else "NIFTY"
        pos_sym = str(raw_sym).upper()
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
