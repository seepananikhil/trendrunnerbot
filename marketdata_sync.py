"""Optional EOD market-data flush from execution_engine to a broker-agnostic Git repo.

Strictly server-only (Linux) and opt-in: does nothing unless `MARKETDATA_REPO` is set
in the server `.env`, so multi-client installs never write to the owner's public repo.

Default schedule: once per weekday at/after `17:00 IST` (override with `MARKETDATA_FLUSH_HHMM`).
Layout pushed:
  futures/1min/nifty/daily/NIFTY_FUT_1min_YYYY-MM-DD.csv
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger("engine.marketdata_sync")
IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent
STAMP_FILE = ROOT / "data" / ".last_marketdata_flush"
BARS_DIR = ROOT / "paper" / "orderflow"


def _is_enabled() -> bool:
    if os.name == "nt":
        return False
    return bool((os.getenv("MARKETDATA_REPO") or "").strip())


def _parse_hhmm(raw: str) -> tuple[int, int]:
    try:
        parts = (raw or "17:00").strip().split(":")
        return max(0, min(23, int(parts[0]))), max(0, min(59, int(parts[1])))
    except Exception:
        return 17, 0


def _build_remote_url(repo: str, token: str) -> str:
    clean = repo.strip()
    if not token:
        return clean
    if clean.startswith("https://"):
        body = clean[len("https://"):]
        if "@" in body:
            body = body.split("@", 1)[1]
        return f"https://x-access-token:{token}@{body}"
    return clean


def flush_marketdata_once() -> dict:
    """Copy local daily Futures bars (OHLCV + OI) into the configured marketdata repo and push."""
    repo = (os.getenv("MARKETDATA_REPO") or "").strip()
    if not repo:
        return {"ok": False, "message": "MARKETDATA_REPO not configured."}
    token = (os.getenv("MARKETDATA_TOKEN") or os.getenv("GITHUB_BACKUP_TOKEN") or "").strip()
    if not token:
        return {"ok": False, "message": "Missing MARKETDATA_TOKEN / GITHUB_BACKUP_TOKEN."}

    bars_files = sorted(BARS_DIR.glob("bars_*.csv"))
    if not bars_files:
        return {"ok": False, "message": "No local Futures bars_*.csv files to flush."}

    remote = _build_remote_url(repo, token)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    branch = (os.getenv("MARKETDATA_BRANCH") or "main").strip() or "main"

    with tempfile.TemporaryDirectory(prefix="marketdata_flush_") as td:
        tmp = Path(td)
        clone = subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", branch, remote, str(tmp)],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
        if clone.returncode != 0:
            err = (clone.stderr or clone.stdout or "").strip()[:200]
            return {"ok": False, "message": f"git clone failed: {err}"}

        dst_dir = tmp / "futures" / "1min" / "nifty" / "daily"
        dst_dir.mkdir(parents=True, exist_ok=True)
        copied = 0
        for src in bars_files:
            day = src.stem.replace("bars_", "")
            if len(day) != 10:
                continue
            dst = dst_dir / f"NIFTY_FUT_1min_{day}.csv"
            shutil.copy2(src, dst)
            copied += 1

        if copied == 0:
            return {"ok": False, "message": "No valid bars_YYYY-MM-DD.csv files found."}

        subprocess.run(["git", "-C", str(tmp), "config", "user.name", "marketdata-bot"], check=False, env=env)
        subprocess.run(["git", "-C", str(tmp), "config", "user.email", "marketdata-bot@users.noreply.github.com"], check=False, env=env)
        subprocess.run(["git", "-C", str(tmp), "add", "-A"], check=False, env=env)

        diff = subprocess.run(["git", "-C", str(tmp), "diff", "--cached", "--quiet"], env=env)
        if diff.returncode == 0:
            return {"ok": True, "message": "Marketdata already up to date (no new changes)."}

        day_str = datetime.now(IST).strftime("%Y-%m-%d")
        commit = subprocess.run(
            ["git", "-C", str(tmp), "commit", "-m", f"chore(data): daily futures OHLCV+OI flush ({day_str})"],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        if commit.returncode != 0:
            return {"ok": False, "message": f"git commit failed: {(commit.stderr or '').strip()[:200]}"}

        push = subprocess.run(
            ["git", "-C", str(tmp), "push", "origin", branch],
            capture_output=True,
            text=True,
            timeout=90,
            env=env,
        )
        if push.returncode != 0:
            return {"ok": False, "message": f"git push failed: {(push.stderr or push.stdout or '').strip()[:200]}"}

        return {"ok": True, "message": f"Flushed {copied} daily Futures CSV(s) to {repo} ({branch})."}


def start_marketdata_flush_scheduler(stop_event: Optional[threading.Event] = None) -> None:
    """Flush daily Futures bars once per weekday after 17:00 IST (Linux server + opt-in only)."""
    if not _is_enabled():
        return
    hh, mm = _parse_hhmm(os.getenv("MARKETDATA_FLUSH_HHMM", "17:00"))
    logger.info(f"[MARKETDATA] EOD flush scheduler active (daily at {hh:02d}:{mm:02d} IST).")

    def _loop() -> None:
        while not (stop_event and stop_event.is_set()):
            try:
                now = datetime.now(IST)
                if now.weekday() < 5 and (now.hour > hh or (now.hour == hh and now.minute >= mm)):
                    today_s = now.strftime("%Y-%m-%d")
                    last_s = STAMP_FILE.read_text(encoding="utf-8").strip() if STAMP_FILE.exists() else ""
                    if last_s != today_s:
                        res = flush_marketdata_once()
                        logger.info(f"[MARKETDATA] EOD flush: {res.get('message')}")
                        if res.get("ok"):
                            STAMP_FILE.parent.mkdir(parents=True, exist_ok=True)
                            STAMP_FILE.write_text(today_s, encoding="utf-8")
            except Exception as exc:
                logger.warning(f"[MARKETDATA] EOD flush error: {exc}")
            if stop_event:
                stop_event.wait(60.0)
            else:
                time.sleep(60.0)

    threading.Thread(target=_loop, daemon=True, name="marketdata-eod-flush").start()
