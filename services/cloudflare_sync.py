from __future__ import annotations

import asyncio
import base64
import fcntl
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from config import (
    CF_PAGES_DIR,
    CF_PAGES_PROJECT,
    CF_SYNC_ENABLED,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    DB_PATH,
    OUTLINE_PREFIX,
    WRANGLER_BIN,
)
from database.db import Database
from services.outline_api import OutlineClient

logger = logging.getLogger(__name__)


def parse_ss_url_to_outline_json(
    access_url: str, prefix: str | None = None
) -> dict[str, Any]:
    """Convert an Outline ss:// access URL into an Outline Dynamic Access Key JSON object."""
    parsed = urlparse(access_url.strip())
    if parsed.scheme != "ss" or not parsed.hostname or not parsed.port:
        raise ValueError(f"Invalid Outline ss:// URL: {access_url}")

    raw_user = unquote(parsed.username or "")
    if parsed.password is not None:
        method = raw_user
        password = unquote(parsed.password)
    else:
        b64_norm = raw_user.replace("-", "+").replace("_", "/")
        padded = b64_norm + "=" * (-len(b64_norm) % 4)
        decoded = base64.b64decode(padded.encode("ascii")).decode("utf-8")
        method, password = decoded.split(":", 1)

    payload: dict[str, Any] = {
        "server": parsed.hostname,
        "server_port": int(parsed.port),
        "password": password,
        "method": method,
    }

    effective_prefix = OUTLINE_PREFIX if prefix is None else prefix
    if effective_prefix:
        payload["prefix"] = effective_prefix

    return payload


class CloudflareSyncService:
    """Generates clean Outline JSON configs and deploys them to Cloudflare Pages via Wrangler."""

    def __init__(self, db: Database, outline: OutlineClient | None = None) -> None:
        self.db = db
        self.outline = outline
        self.enabled = CF_SYNC_ENABLED
        self.project = CF_PAGES_PROJECT
        self.dist_dir: Path = CF_PAGES_DIR
        self.detected_port: str = ""
        self._lock = asyncio.Lock()

    async def build_dist_directory(self) -> int:
        """
        Rebuild dist_dir cleanly with:
          1. Live Outline access keys from server (updating cached access_url on port change)
          2. Bot-managed JSON files from SQLite subscriptions with accurate server/port/method/prefix
          3. Cloudflare Pages _headers file disabling CDN caching on JSON configs
          4. Minimal root index.html to avoid exposing directory listing
          5. Custom 404.html to disable Cloudflare Pages SPA fallback and return true HTTP 404
        Returns bot_count.
        """
        self.dist_dir.mkdir(parents=True, exist_ok=True)

        # Clean previous generated files in dist_dir
        for item in self.dist_dir.iterdir():
            if item.is_file():
                item.unlink()
            elif item.is_dir():
                shutil.rmtree(item)

        # 2. Fetch live Outline keys from server to guarantee live server_port and host
        live_keys_map: dict[str, dict[str, Any]] = {}
        detected_ports: set[int] = set()
        if self.outline:
            try:
                live_keys = await self.outline.list_keys()
                live_keys_map = {str(k["id"]): k for k in live_keys if "id" in k}
                for k in live_keys:
                    if k.get("port"):
                        detected_ports.add(int(k["port"]))
                logger.info(
                    "Fetched %d live keys from Outline API for sync (ports: %s).",
                    len(live_keys_map),
                    detected_ports or "unknown",
                )
            except Exception as exc:
                logger.warning(
                    "Could not fetch live keys from Outline API (%s); falling back to cached DB access_url.",
                    exc,
                )

        if detected_ports:
            self.detected_port = ", ".join(str(p) for p in sorted(detected_ports))
        else:
            self.detected_port = ""

        # 3. Write bot-managed subscription JSON configs
        subs = await self.db.get_all_subscriptions_for_sync()
        bot_count = 0
        for sub in subs:
            slug = sub.get("dynamic_slug")
            if not slug:
                continue

            target_file = self.dist_dir / f"{slug}.json"
            if sub["status"] == "active":
                outline_key_id = str(sub.get("outline_key_id") or "")
                live_key = live_keys_map.get(outline_key_id)

                # Prefer live access_url from Outline API so port/host changes propagate immediately
                if live_key and live_key.get("accessUrl"):
                    access_url = live_key["accessUrl"]
                    # If live access_url differs from cached DB URL (e.g. server port changed), update SQLite
                    if access_url != sub.get("access_url"):
                        try:
                            await self.db.update_subscription(sub["id"], access_url=access_url)
                            logger.info(
                                "Updated cached access_url for sub #%s (key %s) with live Outline URL.",
                                sub["id"],
                                outline_key_id,
                            )
                        except Exception as db_exc:
                            logger.warning(
                                "Failed to update cached access_url for sub #%s: %s",
                                sub["id"],
                                db_exc,
                            )
                else:
                    access_url = sub.get("access_url", "")

                try:
                    data = parse_ss_url_to_outline_json(access_url)
                    if live_key and live_key.get("port"):
                        data["server_port"] = int(live_key["port"])
                except Exception as exc:
                    logger.error(
                        "Failed to parse ss:// URL for sub_id=%s: %s", sub["id"], exc
                    )
                    continue
            else:
                # Official Outline Dynamic Key error payload shown inside Outline Client
                data = {
                    "error": {
                        "message": (
                            "Your VPN subscription has expired or been suspended. "
                            "Please renew via Telegram Bot."
                        )
                    }
                }

            target_file.write_text(
                json.dumps(data, ensure_ascii=True, indent=2),
                encoding="utf-8",
            )
            bot_count += 1

        # 4. Write Cloudflare Pages _headers to prevent stale CDN caching of keys
        headers_content = (
            "/*.json\n"
            "  Content-Type: application/json; charset=utf-8\n"
            "  Cache-Control: no-store, no-cache, must-revalidate, max-age=0\n"
        )
        (self.dist_dir / "_headers").write_text(headers_content, encoding="utf-8")

        # 5. Minimal root index.html to avoid exposing directory listing
        (self.dist_dir / "index.html").write_text(
            "<!doctype html><html><head><meta charset='utf-8'><title>Keys</title></head>"
            "<body>OK</body></html>",
            encoding="utf-8",
        )

        # 6. Custom 404.html to disable Cloudflare Pages SPA fallback and return true HTTP 404
        (self.dist_dir / "404.html").write_text(
            "<!doctype html><html><head><meta charset='utf-8'><title>404 Not Found</title></head>"
            "<body>404 Not Found</body></html>",
            encoding="utf-8",
        )

        return bot_count

    async def sync_all(self) -> tuple[bool, str]:
        """Rebuild JSON files and deploy to Cloudflare Pages using a cross-process file lock."""
        async with self._lock:
            lock_path = Path(DB_PATH).resolve().parent / ".cf_sync.lock"
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_fd = lock_path.open("a+", encoding="utf-8")
            try:
                await asyncio.to_thread(fcntl.flock, lock_fd.fileno(), fcntl.LOCK_EX)
                return await self._sync_all_locked()
            finally:
                try:
                    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_fd.close()

    async def _sync_all_locked(self) -> tuple[bool, str]:
        bot_cnt = await self.build_dist_directory()
        port_str = f", Port: {self.detected_port}" if self.detected_port else ""

        if not self.enabled:
            return (
                True,
                f"Local JSON built (Bot keys: {bot_cnt}{port_str}). CF_SYNC_ENABLED=false.",
            )

        if not CLOUDFLARE_API_TOKEN or not CLOUDFLARE_ACCOUNT_ID:
            return (
                False,
                "CLOUDFLARE_API_TOKEN or CLOUDFLARE_ACCOUNT_ID is missing in .env",
            )

        env = os.environ.copy()
        env["CLOUDFLARE_API_TOKEN"] = CLOUDFLARE_API_TOKEN
        env["CLOUDFLARE_ACCOUNT_ID"] = CLOUDFLARE_ACCOUNT_ID

        cmd = [
            WRANGLER_BIN,
            "pages",
            "deploy",
            str(self.dist_dir),
            "--project-name",
            self.project,
            "--branch",
            "main",
            "--commit-dirty=true",
        ]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=90
            )
        except FileNotFoundError:
            return (
                False,
                f"Wrangler binary '{WRANGLER_BIN}' not found on server. Install via: npm install -g wrangler",
            )
        except asyncio.TimeoutError:
            return False, "Wrangler deploy timed out after 90 seconds."

        if proc.returncode != 0:
            err_msg = (stderr_b or stdout_b).decode("utf-8", errors="replace").strip()
            logger.error("Cloudflare Pages deploy failed: %s", err_msg)
            return False, err_msg[-600:]

        summary = f"Deployed to '{self.project}' (Bot keys: {bot_cnt}{port_str})"
        logger.info("Cloudflare Pages sync success: %s", summary)
        return True, summary

