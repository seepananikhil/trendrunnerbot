#!/usr/bin/env python3
"""
Kotak Neo WebSocket Streaming Client (SFeedWebSocket + OrderFeedWebSocket).

Provides real-time index ticks (NIFTY 50, SENSEX, India VIX), option scrip LTPs,
and order/position feed dirty notifications so the web panel and risk guardian
do not need to hammer Kotak REST endpoints during market hours.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import threading
import time
from typing import Any, Optional

import pytz

from broker_kotak import get_kotak_client, kotak_token_status

logger = logging.getLogger("kotak_ws")
IST = pytz.timezone("Asia/Kolkata")

_LOCK = threading.Lock()
_INDEX_TICKS: dict[str, dict[str, Any]] = {}
_SCRIP_TICKS: dict[str, dict[str, Any]] = {}  # key: "{seg}|{tok}" and also "{tok}"
_WANTED_SCRIPS: set[tuple[str, str]] = set()
_SUBSCRIBED_SCRIPS: set[tuple[str, str]] = set()
_MAX_WANTED_SCRIPS = 24

_MARKET_WS_CONNECTED = False
_ORDER_WS_CONNECTED = False
_ORDER_DIRTY = False
_STARTED = False
_FRESH_TTL_SEC = 12.0


_POSITION_SCRIPS: dict[str, tuple[str, str]] = {}


def set_position_scrip(owner: str, segment: str = "", token: str = "") -> None:
    """Keep subscriptions shared by multiple positions or quote consumers."""
    with _LOCK:
        if token and segment:
            _POSITION_SCRIPS[owner] = (segment.lower(), token)
        else:
            _POSITION_SCRIPS.pop(owner, None)


def request_ws_scrip(exchange_segment: str, token: str) -> None:
    """Register an option/scrip token to be streamed via SFeedWebSocket."""
    seg = str(exchange_segment or "").strip().lower()
    tok = str(token or "").strip()
    if not seg or not tok:
        return
    with _LOCK:
        if len(_WANTED_SCRIPS) >= _MAX_WANTED_SCRIPS and (seg, tok) not in _WANTED_SCRIPS:
            # Keep index/core scrips bounded by evicting an arbitrary older non-subscribed/oldest entry
            _WANTED_SCRIPS.pop()
        _WANTED_SCRIPS.add((seg, tok))


def get_ws_index_quotes() -> dict[str, dict[str, Any]]:
    """Return fresh WebSocket index quotes (nifty, sensex, vix) or {} if stale/unavailable."""
    now_ts = time.time()
    out: dict[str, dict[str, Any]] = {}
    with _LOCK:
        for key, entry in _INDEX_TICKS.items():
            if (now_ts - float(entry.get("ts") or 0.0)) <= _FRESH_TTL_SEC:
                out[key] = {
                    "ltp": entry["ltp"],
                    "change": entry["change"],
                    "per_change": entry["per_change"],
                    "time": entry["time"],
                }
    return out


def get_ws_scrip_ltp(token: str, exchange_segment: str = "") -> Optional[dict[str, Any]]:
    """Return fresh WebSocket tick dict for a scrip token if recent, else None."""
    tok = str(token or "").strip()
    if not tok:
        return None
    seg = str(exchange_segment or "").strip().lower()
    now_ts = time.time()
    with _LOCK:
        entry = _SCRIP_TICKS.get(f"{seg}|{tok}") if seg else None
        if entry is None:
            entry = _SCRIP_TICKS.get(tok)
        if entry and (now_ts - float(entry.get("ts") or 0.0)) <= _FRESH_TTL_SEC:
            return dict(entry)
    return None


def pop_order_feed_dirty() -> bool:
    """Return True once if OrderFeedWebSocket reported an order/position update."""
    global _ORDER_DIRTY
    with _LOCK:
        was_dirty = _ORDER_DIRTY
        _ORDER_DIRTY = False
        return was_dirty


def get_ws_status() -> dict[str, Any]:
    with _LOCK:
        return {
            "market_ws": _MARKET_WS_CONNECTED,
            "order_ws": _ORDER_WS_CONNECTED,
            "subscribed_scrips": len(_SUBSCRIBED_SCRIPS),
        }


def _classify_index_key(msg: Any) -> Optional[str]:
    seg = str(getattr(msg, "exchange_segment", "") or "").strip().lower()
    if seg in ("nse_fo", "bse_fo"):
        return None
    text = " ".join(
        str(getattr(msg, attr, "") or "")
        for attr in ("instrument_token", "trading_symbol", "name")
    ).upper()
    if "CE" in text.split() or "PE" in text.split() or any(tag in text for tag in ("CE", "PE", "FUT")) and seg not in ("nse_cm", "bse_cm"):
        return None
    if "SENSEX" in text:
        return "sensex"
    if "NIFTY" in text and "VIX" not in text:
        return "nifty"
    if "VIX" in text:
        return "vix"
    return None


def _handle_market_message(msg: Any) -> None:
    ltp_raw = getattr(msg, "last_traded_price", None)
    if ltp_raw is None:
        return
    try:
        ltp = float(ltp_raw)
    except (TypeError, ValueError):
        return
    if ltp <= 0:
        return

    now_ts = time.time()
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    idx_key = _classify_index_key(msg)
    if idx_key:
        try:
            chg = float(getattr(msg, "change", 0.0) or 0.0)
        except (TypeError, ValueError):
            chg = 0.0
        try:
            pchg = float(getattr(msg, "net_change_percent", 0.0) or 0.0)
        except (TypeError, ValueError):
            pchg = 0.0
        with _LOCK:
            _INDEX_TICKS[idx_key] = {
                "ltp": round(ltp, 2),
                "change": round(chg, 2),
                "per_change": round(pchg, 2),
                "time": now_str,
                "ts": now_ts,
            }
        return

    tok = str(getattr(msg, "instrument_token", "") or "").strip()
    seg = str(getattr(msg, "exchange_segment", "") or "").strip().lower()
    if not tok:
        return
    tick_obj = {
        "ltp": round(ltp, 2),
        "token": tok,
        "exchange_segment": seg,
        "time": now_str,
        "ts": now_ts,
    }
    with _LOCK:
        if seg:
            _SCRIP_TICKS[f"{seg}|{tok}"] = tick_obj
        _SCRIP_TICKS[tok] = tick_obj


async def _market_ws_loop(stop_event: Optional[threading.Event]) -> None:
    global _MARKET_WS_CONNECTED
    from neo_api_client.websocket.feed import WsToken

    index_tokens = [
        WsToken("nse_cm", "Nifty 50"),
        WsToken("bse_cm", "SENSEX"),
        WsToken("nse_cm", "India VIX"),
    ]

    while not (stop_event and stop_event.is_set()):
        tok_status = kotak_token_status(auto_login=True)
        client = get_kotak_client() if tok_status.get("valid") else None
        if not client or not getattr(client.configuration, "edit_token", None):
            with _LOCK:
                _MARKET_WS_CONNECTED = False
                _SUBSCRIBED_SCRIPS.clear()
            await asyncio.sleep(3.0)
            continue

        try:
            async with client.create_websocket() as ws:
                with _LOCK:
                    _MARKET_WS_CONNECTED = True
                    _SUBSCRIBED_SCRIPS.clear()
                    initial_scrips = list(_WANTED_SCRIPS.union(_POSITION_SCRIPS.values()))

                await ws.subscribe_index(index_tokens)
                if initial_scrips:
                    await ws.subscribe_scrips([WsToken(seg, tok) for seg, tok in initial_scrips])
                    with _LOCK:
                        _SUBSCRIBED_SCRIPS.update(initial_scrips)

                logger.info("Kotak SFeedWebSocket connected (index + %d scrips).", len(initial_scrips))

                async def _sync_subscriptions() -> None:
                    while ws.is_connected and not (stop_event and stop_event.is_set()):
                        await asyncio.sleep(0.5)
                        with _LOCK:
                            wanted = _WANTED_SCRIPS.union(_POSITION_SCRIPS.values())
                            pending = list(wanted - _SUBSCRIBED_SCRIPS)
                            retired = _SUBSCRIBED_SCRIPS - wanted
                        if retired:
                            await ws.unsubscribe_scrips([WsToken(seg, tok) for seg, tok in retired])
                            with _LOCK:
                                _SUBSCRIBED_SCRIPS.difference_update(retired)
                        if pending:
                            await ws.subscribe_scrips([WsToken(seg, tok) for seg, tok in pending])
                            with _LOCK:
                                _SUBSCRIBED_SCRIPS.update(pending)

                sync_task = asyncio.create_task(_sync_subscriptions())
                try:
                    async for message in ws:
                        if stop_event and stop_event.is_set():
                            break
                        _handle_market_message(message)
                finally:
                    sync_task.cancel()
        except Exception as exc:
            logger.debug(f"Kotak SFeedWebSocket reconnect: {exc}")
        finally:
            with _LOCK:
                _MARKET_WS_CONNECTED = False
                _SUBSCRIBED_SCRIPS.clear()

        await asyncio.sleep(3.0)


async def _order_ws_loop(stop_event: Optional[threading.Event]) -> None:
    global _ORDER_WS_CONNECTED, _ORDER_DIRTY

    while not (stop_event and stop_event.is_set()):
        tok_status = kotak_token_status(auto_login=True)
        client = get_kotak_client() if tok_status.get("valid") else None
        if not client or not getattr(client.configuration, "edit_token", None):
            with _LOCK:
                _ORDER_WS_CONNECTED = False
            await asyncio.sleep(3.0)
            continue

        try:
            async with client.create_order_feed() as feed:
                with _LOCK:
                    _ORDER_WS_CONNECTED = True
                logger.info("Kotak OrderFeedWebSocket connected.")
                async for _msg in feed:
                    if stop_event and stop_event.is_set():
                        break
                    with _LOCK:
                        _ORDER_DIRTY = True
        except Exception as exc:
            logger.debug(f"Kotak OrderFeedWebSocket reconnect: {exc}")
        finally:
            with _LOCK:
                _ORDER_WS_CONNECTED = False

        await asyncio.sleep(4.0)


def start_kotak_ws(stop_event: Optional[threading.Event] = None) -> None:
    """Start background Kotak SFeedWebSocket + OrderFeedWebSocket threads once."""
    global _STARTED
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True

    def _runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _main() -> None:
            await asyncio.gather(
                _market_ws_loop(stop_event),
                _order_ws_loop(stop_event),
            )

        try:
            loop.run_until_complete(_main())
        except Exception as exc:
            logger.warning(f"Kotak WS runner exited: {exc}")
        finally:
            loop.close()

    threading.Thread(target=_runner, daemon=True, name="kotak-ws-stream").start()
