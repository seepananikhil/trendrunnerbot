#!/usr/bin/env python3
"""
EOD GitHub Backup & Restore for Client-Specific Non-Secret Data.

Pushes performance & order CSVs (never .env, tokens, or session files) to a
dedicated `clients/<NEO_UCC>` branch so `main` remains clean for code deploys.
"""

from __future__ import annotations

from datetime import datetime
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Optional

import pytz

logger = logging.getLogger("github_backup")
ROOT = Path(__file__).resolve().parent
IST = pytz.timezone("Asia/Kolkata")
STAMP_FILE = ROOT / "data" / ".last_github_backup"


def get_client_code() -> str:
    raw = str(os.getenv("NEO_UCC", "") or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", raw)
    return cleaned or "default"


def _remote_url_with_token() -> str:
    """Use a dedicated private GITHUB_BACKUP_REPO (never push client data into the distributed code repo)."""
    url = str(os.getenv("GITHUB_BACKUP_REPO", "") or "").strip()
    if not url:
        allow_same = str(os.getenv("ALLOW_SAME_REPO_BACKUP", "") or "").strip().lower() in ("1", "true", "yes")
        if not allow_same:
            return ""
        try:
            res = subprocess.run(
                ["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            url = (res.stdout or "").strip()
        except Exception:
            url = ""
    if not url:
        return ""
    pat = str(os.getenv("GITHUB_BACKUP_TOKEN", "") or "").strip()
    if pat and url.startswith("https://") and "@" not in url:
        return url.replace("https://", f"https://x-access-token:{pat}@", 1)
    return url


def _is_live_only_backup() -> bool:
    """Default True: push only real LIVE trades & orders (skip paper CSVs) for clean reporting."""
    flag = str(os.getenv("GITHUB_BACKUP_LIVE_ONLY", "true") or "true").strip().lower()
    return flag not in ("0", "false", "no")


def _collect_client_files() -> list[tuple[Path, str]]:
    """Return (src_path, rel_dest_path) for non-secret client data files."""
    code = get_client_code()
    prefix = f"clients/{code}"
    live_only = _is_live_only_backup()
    items: list[tuple[Path, str]] = []

    candidates = [
        (ROOT / "data" / "performance" / "daily_account_pnl.csv", f"{prefix}/performance/daily_account_pnl.csv"),
        (ROOT / "data" / "performance" / "trend_runner_trades.csv", f"{prefix}/performance/trend_runner_trades.csv"),
        (ROOT / "data" / "performance" / "strategy_trades.csv", f"{prefix}/performance/strategy_trades.csv"),
    ]
    if not live_only:
        candidates.extend([
            (ROOT / "paper" / "performance" / "trend_runner_trades.csv", f"{prefix}/paper/trend_runner_trades.csv"),
            (ROOT / "paper" / "performance" / "strategy_trades.csv", f"{prefix}/paper/strategy_trades.csv"),
            (ROOT / "paper" / "vwap_cvd_b1m" / "forward_trades.csv", f"{prefix}/paper/vwap_cvd_b1m_forward_trades.csv"),
            (ROOT / "paper" / "orderflow" / "forward_trades.csv", f"{prefix}/paper/orderflow_forward_trades.csv"),
        ])
    for src, dst in candidates:
        if src.is_file():
            items.append((src, dst))

    live_dir = ROOT / "data" / "live"
    if live_dir.is_dir():
        for f in sorted(live_dir.glob("live_orders_*.csv")):
            if f.is_file():
                items.append((f, f"{prefix}/orders/{f.name}"))

    return items


def _is_backup_allowed() -> bool:
    """Only push client backups from Linux servers (OCI) unless explicitly enabled."""
    flag = str(os.getenv("ENABLE_GITHUB_BACKUP", "") or "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    return os.name != "nt"


def backup_client_data(reason: str = "eod") -> dict:
    """Copy non-secret client CSVs to a temp repo on branch `clients/<NEO_UCC>` and push."""
    if not _is_backup_allowed():
        return {"ok": False, "message": "GitHub backup disabled on local Windows (server-only to avoid conflicts)."}
    files = _collect_client_files()
    if not files:
        return {"ok": False, "message": "No client performance or order files to back up yet."}

    remote = _remote_url_with_token()
    if not remote:
        return {
            "ok": False,
            "message": "GITHUB_BACKUP_REPO not set (refusing to push client data into shared code repo).",
        }

    code = get_client_code()
    branch = f"clients/{code}"

    with tempfile.TemporaryDirectory(prefix="tr_backup_") as tmp:
        tmp_dir = Path(tmp)
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

        # Try cloning existing client branch; if missing on remote, init an orphan branch
        clone = subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", branch, remote, str(tmp_dir)],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        if clone.returncode != 0:
            subprocess.run(["git", "-C", str(tmp_dir), "init"], check=True, capture_output=True, timeout=10)
            subprocess.run(["git", "-C", str(tmp_dir), "checkout", "-b", branch], check=True, capture_output=True, timeout=10)
            subprocess.run(["git", "-C", str(tmp_dir), "remote", "add", "origin", remote], check=True, capture_output=True, timeout=10)

        subprocess.run(["git", "-C", str(tmp_dir), "config", "user.name", f"TrendRunner ({code})"], capture_output=True, timeout=5)
        subprocess.run(["git", "-C", str(tmp_dir), "config", "user.email", "bot@trendrunner.local"], capture_output=True, timeout=5)

        live_only = _is_live_only_backup()
        for src, rel_dst in files:
            dest = tmp_dir / rel_dst
            dest.parent.mkdir(parents=True, exist_ok=True)
            if live_only and src.name == "strategy_trades.csv":
                import csv as _csv
                with src.open("r", encoding="utf-8", errors="replace") as rf:
                    reader = _csv.DictReader(rf)
                    fields = reader.fieldnames or []
                    live_rows = [r for r in reader if str(r.get("mode") or "").strip().upper() == "LIVE"]
                if not live_rows:
                    continue
                with dest.open("w", newline="", encoding="utf-8") as wf:
                    writer = _csv.DictWriter(wf, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(live_rows)
            else:
                shutil.copy2(src, dest)

        subprocess.run(["git", "-C", str(tmp_dir), "add", "."], check=True, capture_output=True, timeout=10)
        diff = subprocess.run(["git", "-C", str(tmp_dir), "diff", "--cached", "--quiet"], capture_output=True, timeout=10)
        if diff.returncode == 0:
            return {"ok": True, "branch": branch, "files": len(files), "message": "No new changes to push."}

        stamp = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
        subprocess.run(
            ["git", "-C", str(tmp_dir), "commit", "-m", f"backup({code}): {reason} {stamp}"],
            check=True,
            capture_output=True,
            timeout=15,
        )
        push = subprocess.run(
            ["git", "-C", str(tmp_dir), "push", "-u", "origin", branch],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        if push.returncode != 0:
            err = (push.stderr or push.stdout or "git push failed").strip()
            return {"ok": False, "branch": branch, "message": err}

    return {"ok": True, "branch": branch, "files": len(files), "message": f"Backed up {len(files)} file(s) to {branch}."}


def restore_client_data_if_missing() -> dict:
    """Restore client CSVs from `clients/<NEO_UCC>` branch if local daily_account_pnl.csv is missing."""
    acct_csv = ROOT / "data" / "performance" / "daily_account_pnl.csv"
    if acct_csv.exists():
        return {"ok": True, "restored": 0, "message": "Local data already present."}

    remote = _remote_url_with_token()
    if not remote:
        return {"ok": False, "restored": 0, "message": "Git origin remote URL not found."}

    code = get_client_code()
    branch = f"clients/{code}"
    restored = 0
    with tempfile.TemporaryDirectory(prefix="tr_restore_") as tmp:
        tmp_dir = Path(tmp)
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        clone = subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", branch, remote, str(tmp_dir)],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        if clone.returncode != 0:
            return {"ok": False, "restored": 0, "message": f"No remote backup branch {branch}."}

        base = tmp_dir / "clients" / code
        mapping = [
            (base / "performance" / "daily_account_pnl.csv", ROOT / "data" / "performance" / "daily_account_pnl.csv"),
            (base / "performance" / "trend_runner_trades.csv", ROOT / "data" / "performance" / "trend_runner_trades.csv"),
            (base / "paper" / "trend_runner_trades.csv", ROOT / "paper" / "performance" / "trend_runner_trades.csv"),
        ]
        for src, dst in mapping:
            if src.is_file() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                restored += 1

        orders_src = base / "orders"
        if orders_src.is_dir():
            for f in orders_src.glob("live_orders_*.csv"):
                dst = ROOT / "data" / "live" / f.name
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dst)
                    restored += 1

    return {"ok": True, "restored": restored, "message": f"Restored {restored} file(s) from {branch}."}


def start_eod_backup_scheduler(stop_event: Optional[threading.Event] = None) -> None:
    """Run an automatic EOD backup once per weekday after 15:40 IST (Linux server only)."""
    if not _is_backup_allowed():
        logger.info("[BACKUP] Disabled on local Windows (server-only to avoid conflicts).")
        return

    def _loop() -> None:
        try:
            res = restore_client_data_if_missing()
            if res.get("restored", 0) > 0:
                logger.info(f"GitHub backup restore: {res['message']}")
        except Exception as exc:
            logger.debug(f"GitHub restore skipped: {exc}")

        while not (stop_event and stop_event.is_set()):
            try:
                now = datetime.now(IST)
                if now.weekday() < 5 and (now.hour > 15 or (now.hour == 15 and now.minute >= 40)):
                    today_s = now.strftime("%Y-%m-%d")
                    last_s = STAMP_FILE.read_text(encoding="utf-8").strip() if STAMP_FILE.exists() else ""
                    if last_s != today_s:
                        res = backup_client_data("eod")
                        msg = str(res.get("message") or "")
                        logger.info(f"EOD GitHub backup: {msg}")
                        if res.get("ok") or "could not read Username" in msg or "Authentication failed" in msg:
                            STAMP_FILE.parent.mkdir(parents=True, exist_ok=True)
                            STAMP_FILE.write_text(today_s, encoding="utf-8")
            except Exception as exc:
                logger.debug(f"EOD GitHub backup error: {exc}")
            time.sleep(60.0)

    threading.Thread(target=_loop, daemon=True, name="github-eod-backup").start()


UPDATE_STAMP_FILE = ROOT / "data" / ".last_auto_update"


def start_midnight_auto_update_scheduler(stop_event: Optional[threading.Event] = None) -> None:
    """Check origin/main once daily at midnight (00:00-00:15 IST); Linux server only unless ENABLE_AUTO_UPDATE=true."""
    au_flag = str(os.getenv("ENABLE_AUTO_UPDATE", "") or "").strip().lower()
    if au_flag in ("0", "false", "no") or (au_flag not in ("1", "true", "yes") and os.name == "nt"):
        logger.info("[AUTO-UPDATE] Disabled on local Windows (server-only to avoid conflicts).")
        return

    def _loop() -> None:
        while not (stop_event and stop_event.is_set()):
            try:
                now = datetime.now(IST)
                if now.hour == 0 and now.minute < 15:
                    today_s = now.strftime("%Y-%m-%d")
                    last_s = UPDATE_STAMP_FILE.read_text(encoding="utf-8").strip() if UPDATE_STAMP_FILE.exists() else ""
                    if last_s != today_s and (ROOT / ".git").exists():
                        UPDATE_STAMP_FILE.parent.mkdir(parents=True, exist_ok=True)
                        UPDATE_STAMP_FILE.write_text(today_s, encoding="utf-8")
                        subprocess.run(
                            ["git", "fetch", "origin", "main", "--quiet"],
                            cwd=str(ROOT), timeout=30, check=False,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        )
                        cnt = subprocess.run(
                            ["git", "rev-list", "--count", "HEAD..origin/main"],
                            cwd=str(ROOT), capture_output=True, text=True, timeout=10,
                        )
                        behind = int((cnt.stdout or "0").strip() or "0") if cnt.returncode == 0 else 0
                        if behind > 0:
                            logger.info(f"[AUTO-UPDATE] {behind} new commit(s) found at midnight — backing up client data first...")
                            try:
                                bres = backup_client_data("pre_update")
                                logger.info(f"[AUTO-UPDATE] Pre-update backup: {bres.get('message')}")
                            except Exception as bexc:
                                logger.warning(f"[AUTO-UPDATE] Pre-update backup skipped: {bexc}")
                            r_res = subprocess.run(
                                ["git", "reset", "--hard", "origin/main"],
                                cwd=str(ROOT), capture_output=True, text=True, timeout=30,
                            )
                            if r_res.returncode == 0:
                                logger.info("[AUTO-UPDATE] Code updated to origin/main — restarting engine...")
                                time.sleep(1.5)
                                try:
                                    if os.name != "nt":
                                        rc = subprocess.call(["sudo", "-n", "systemctl", "restart", "trading-engine"], timeout=10)
                                        if rc == 0:
                                            return
                                except Exception:
                                    pass
                                os._exit(0)
                            else:
                                logger.warning(f"[AUTO-UPDATE] git reset failed: {(r_res.stderr or '').strip()}")
                        else:
                            logger.info("[AUTO-UPDATE] Midnight check: already up to date with origin/main.")
            except Exception as exc:
                logger.debug(f"[AUTO-UPDATE] check error: {exc}")
            time.sleep(60.0)

    threading.Thread(target=_loop, daemon=True, name="midnight-auto-update").start()
