"""Stateless Telegram Bot API client for one-way notifications and receipt previews."""

from __future__ import annotations

import logging
import mimetypes
import re

import aiohttp

from config import BOT_TOKEN

logger = logging.getLogger(__name__)

_SAFE_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")


class TelegramNotifier:
    """Sends one-way Telegram notifications and fetches receipt files without polling."""

    def __init__(self, token: str | None = None, timeout_sec: int = 12) -> None:
        self.token = (token if token is not None else BOT_TOKEN).strip()
        self.timeout = aiohttp.ClientTimeout(total=timeout_sec)

    @property
    def configured(self) -> bool:
        return bool(self.token)

    async def send_message(
        self, chat_id: int | str, text: str, parse_mode: str = "HTML"
    ) -> bool:
        """Send a one-way message via Telegram Bot API; never raises on failure."""
        if not self.token or not chat_id:
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
        }
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.post(url, json=payload) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        logger.warning(
                            "Telegram sendMessage failed (%s): %s",
                            resp.status,
                            body[:200],
                        )
                        return False
                    return True
        except Exception as exc:
            logger.warning("Telegram sendMessage error: %s", exc)
            return False

    async def fetch_file_bytes(self, file_id: str) -> tuple[bytes, str] | None:
        """Resolve a Telegram file_id via getFile and return (bytes, content_type)."""
        if not self.token or not _SAFE_FILE_ID_RE.match(file_id or ""):
            return None

        meta_url = f"https://api.telegram.org/bot{self.token}/getFile"
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.get(meta_url, params={"file_id": file_id}) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                    if not data.get("ok"):
                        return None
                    file_path = data.get("result", {}).get("file_path")
                    if not file_path:
                        return None

                dl_url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
                async with session.get(dl_url) as dl_resp:
                    if dl_resp.status != 200:
                        return None
                    raw = await dl_resp.read()
                    ctype = (
                        mimetypes.guess_type(file_path)[0]
                        or dl_resp.headers.get("Content-Type", "image/jpeg")
                    )
                    return raw, ctype
        except Exception as exc:
            logger.warning("Telegram fetch_file_bytes error: %s", exc)
            return None
