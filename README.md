# Lightweight Single-Tenant Trading Execution Engine

Standalone, headless execution engine extracted for isolated single-user VM deployments (SEBI & broker static-IP whitelisting compliant).

## What's Included
- **`main.py`** — Autonomous orchestrator (pre-market TOTP login, market data, NIFTY/SENSEX strategy loops, Risk Guardian, EOD Telegram summary, midnight rollover).
- **`broker_kotak.py`** — Single-user Kotak Neo client (`.env` credentials, TOTP + MPIN auto-login, market order placement, margin & session checks).
- **`market_data.py`** — Live 1-min OHLC & 3-sec quote streamer for NIFTY 50, SENSEX, and INDIA VIX.
- **`option_pricing.py`** — Real-time nearest weekly option strike & LTP resolver.
- **`strategy_engine.py`** — Trend Runner & VIX Trap signal evaluation with Dual-Confluence / Race Guard & trailing SL ratchets.
- **`risk_guardian.py`** — Real-time MTM P&L watcher with hard `MAX_DAILY_LOSS` auto square-off & daily lock.
- **`telegram_notifier.py` & `telegram_bot.py`** — Trade entry/exit/ratchet/EOD/error alerts + single-user bot commands (`/status`, `/funds`, `/positions`, `/login`, `/pause`, `/resume`, `/eod`).

## Quick Start (Docker)
1. Whitelist your VM's static public IP with Kotak Neo.
2. Configure credentials:
   ```bash
   cp .env.example .env
   nano .env
   ```
3. Launch:
   ```bash
   docker compose up -d --build
   docker compose logs -f
   ```

## Quick Start (Bare-Metal Linux VM)
```bash
chmod +x setup.sh
./setup.sh
nano .env
.venv/bin/python -u main.py
```
To run as a background service, update paths/user in `trading-engine.service` and install it with `systemctl enable --now trading-engine`.

## Manual Trade Setup & New User Cautions (`NO_MANUAL_TRADES`)

- **Why `NO_MANUAL_TRADES=true` by default:** Protects new and live accounts from impulse/revenge trades or accidental orders placed in the Kotak Neo app that could drain your automated strategy's `MAX_DAILY_LOSS` budget.
- **What happens when ON:** Orders on `/manual` are blocked, and `RiskGuardian` automatically squares off any non-algo open position detected on Kotak within seconds.
- **How to enable Manual Scalp (`/manual`):**
  1. Outside live market hours (before `09:14` or after `15:35 IST`), open **Settings → Risk & Targets → Manual Trade Setup**.
  2. Switch **No Manual Trades** to **Allowed (Manual Scalp Terminal Enabled)** and enter the confirmation phrase `ALLOW MANUAL TRADES`, then click **Save**.
- **Cautions when Manual Trading is enabled:**
  - Manual P&L shares the same Kotak margin and `MAX_DAILY_LOSS` circuit breaker as your live algo strategies.
  - Avoid manually trading the exact same option strike/side as an active algo position (Kotak nets identical symbols).
