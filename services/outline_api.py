from __future__ import annotations

from typing import Any
import aiohttp


class OutlineAPIError(Exception):
    """Raised when the Outline Management API returns an error."""


class OutlineClient:
    """Async Outline Server Management API client using SHA-256 certificate pinning."""

    def __init__(
        self,
        api_url: str,
        cert_sha256: str | None = None,
        timeout_sec: int = 15,
    ) -> None:
        if not api_url:
            raise ValueError("OUTLINE_API_URL is required")

        self.api_url = api_url.rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout_sec)

        # Pin Outline self-signed certificate using its SHA-256 fingerprint
        if cert_sha256:
            clean_hex = cert_sha256.replace(":", "").replace(" ", "").strip()
            self.ssl_param: Any = aiohttp.Fingerprint(bytes.fromhex(clean_hex))
        else:
            self.ssl_param = False

    async def _request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self.api_url}{endpoint}"
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            async with session.request(
                method=method,
                url=url,
                json=payload,
                ssl=self.ssl_param,
            ) as resp:
                if resp.status >= 400:
                    err_text = await resp.text()
                    raise OutlineAPIError(
                        f"Outline API {method} {endpoint} failed ({resp.status}): {err_text}"
                    )
                if resp.status == 204:
                    return None
                text = await resp.text()
                return await resp.json() if text else None

    async def get_server_info(self) -> dict[str, Any]:
        """Return server metadata."""
        return await self._request("GET", "/server")

    async def list_keys(self) -> list[dict[str, Any]]:
        """List all existing access keys on the Outline server."""
        data = await self._request("GET", "/access-keys")
        return data.get("accessKeys", []) if data else []

    async def create_key(
        self, name: str | None = None, data_limit_gb: float | None = None
    ) -> dict[str, Any]:
        """Create a new access key with optional name and GB data limit."""
        key_obj = await self._request("POST", "/access-keys")
        key_id = str(key_obj["id"])

        if name:
            await self.rename_key(key_id, name)
            key_obj["name"] = name

        if data_limit_gb is not None:
            await self.set_data_limit_gb(key_id, data_limit_gb)

        return key_obj

    async def rename_key(self, key_id: str, name: str) -> None:
        await self._request("PUT", f"/access-keys/{key_id}/name", {"name": name})

    async def set_data_limit_bytes(self, key_id: str, limit_bytes: int) -> None:
        """Set per-key transfer limit in exact bytes (0 disables all traffic)."""
        await self._request(
            "PUT",
            f"/access-keys/{key_id}/data-limit",
            {"limit": {"bytes": max(0, int(limit_bytes))}},
        )

    async def set_data_limit_gb(self, key_id: str, gb: float) -> None:
        """Set per-key transfer limit in GB (base 1024^3)."""
        limit_bytes = int(gb * (1024 ** 3))
        await self.set_data_limit_bytes(key_id, limit_bytes)

    async def disable_key(self, key_id: str) -> None:
        """Disable a key without deleting it by setting its data limit to 0 bytes."""
        await self.set_data_limit_bytes(key_id, 0)

    async def remove_data_limit(self, key_id: str) -> None:
        await self._request("DELETE", f"/access-keys/{key_id}/data-limit")

    async def delete_key(self, key_id: str) -> None:
        await self._request("DELETE", f"/access-keys/{key_id}")

    async def get_transfer_metrics(self) -> dict[str, int]:
        """Return mapping of key_id -> total bytes transferred (rolling 30-day window)."""
        data = await self._request("GET", "/metrics/transfer")
        return data.get("bytesTransferredByUserId", {}) if data else {}

    async def get_key_usage_bytes(self, key_id: str) -> int:
        """Return total usage in bytes for a single key ID."""
        metrics = await self.get_transfer_metrics()
        return int(metrics.get(str(key_id), 0))

    async def get_key_usage_gb(self, key_id: str) -> float:
        """Return total usage in GB for a single key ID."""
        used_bytes = await self.get_key_usage_bytes(key_id)
        return round(used_bytes / (1024 ** 3), 2)

