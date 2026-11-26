#!/usr/bin/env python3
"""Disaster Recovery script to re-provision active Outline keys on a new server.

Reads all active subscriptions from SQLite, creates replacement access keys on
the Outline server defined in environment variables, applies each subscription's
data limit, and updates outline_key_id / access_url while preserving dynamic_slug.
"""

import argparse
import asyncio
import os
import sqlite3
import sys
from typing import Any

import aiohttp


BYTES_PER_GB = 1024 ** 3


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Re-provision active Outline VPN keys on a new Outline server."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview active subscriptions that would be re-provisioned without making changes.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompt.",
    )
    parser.add_argument(
        "--db-path",
        default=os.getenv("DB_PATH", "/app/data/vpn_bot.db"),
        help="Path to the SQLite database file (default: DB_PATH env or /app/data/vpn_bot.db).",
    )
    return parser.parse_args()


def load_active_subscriptions(db_path: str) -> list[dict[str, Any]]:
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"SQLite database not found at: {db_path}")

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT
                id,
                user_id,
                key_label,
                outline_key_id,
                access_url,
                dynamic_slug,
                data_limit_gb,
                usage_baseline_bytes,
                expires_at,
                status
            FROM subscriptions
            WHERE status = 'active'
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def update_subscription_key(
    db_path: str,
    subscription_id: int,
    new_key_id: str,
    new_access_url: str,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            UPDATE subscriptions
            SET outline_key_id = ?,
                access_url = ?,
                usage_baseline_bytes = 0
            WHERE id = ?
            """,
            (new_key_id, new_access_url, subscription_id),
        )
        conn.commit()
    finally:
        conn.close()


async def check_outline_health(session: aiohttp.ClientSession, api_url: str) -> dict[str, Any]:
    async with session.get(f"{api_url}/server") as resp:
        if resp.status != 200:
            body = await resp.text()
            raise RuntimeError(f"Outline API health check failed ({resp.status}): {body}")
        return await resp.json()


async def create_outline_key(
    session: aiohttp.ClientSession,
    api_url: str,
    name: str,
    data_limit_gb: float | None,
) -> tuple[str, str]:
    # 1. Create a new access key on the target Outline server
    async with session.post(f"{api_url}/access-keys") as resp:
        if resp.status not in (200, 201):
            body = await resp.text()
            raise RuntimeError(f"Failed to create access key ({resp.status}): {body}")
        payload = await resp.json()

    key_id = str(payload["id"])
    access_url = str(payload["accessUrl"])

    # 2. Set human-readable key name
    async with session.put(
        f"{api_url}/access-keys/{key_id}/name",
        json={"name": name},
    ) as resp:
        if resp.status not in (200, 204):
            body = await resp.text()
            raise RuntimeError(f"Key {key_id} created but failed to set name ({resp.status}): {body}")

    # 3. Apply data limit if configured
    if data_limit_gb is not None and float(data_limit_gb) > 0:
        limit_bytes = int(round(float(data_limit_gb) * BYTES_PER_GB))
        async with session.put(
            f"{api_url}/access-keys/{key_id}/data-limit",
            json={"limit": {"bytes": limit_bytes}},
        ) as resp:
            if resp.status not in (200, 204):
                body = await resp.text()
                raise RuntimeError(
                    f"Key {key_id} created but failed to set data limit ({resp.status}): {body}"
                )

    return key_id, access_url


async def run_reprovision(args: argparse.Namespace) -> int:
    api_url = os.getenv("OUTLINE_API_URL", "").strip().rstrip("/")
    cert_sha256 = os.getenv("OUTLINE_CERT_SHA256", "").strip().replace(":", "")

    if not api_url or not cert_sha256:
        print("ERROR: OUTLINE_API_URL and OUTLINE_CERT_SHA256 must be set in environment.", file=sys.stderr)
        return 1

    subs = load_active_subscriptions(args.db_path)
    print(f"Database: {args.db_path}")
    print(f"Target Outline API: {api_url}")
    print(f"Active subscriptions found: {len(subs)}")

    if not subs:
        print("Nothing to re-provision. Exiting.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] Subscriptions that would be re-provisioned:")
        for sub in subs:
            label = sub.get("key_label") or "default"
            print(
                f"  - sub_id={sub['id']} | user_id={sub['user_id']} | "
                f"slug={sub['dynamic_slug']} | label={label} | "
                f"old_key_id={sub['outline_key_id']} | limit={sub['data_limit_gb']} GB"
            )
        print("\n[DRY RUN] No changes were made.")
        return 0

    if not args.yes:
        print(
            "\nWARNING: This will create new Outline keys on the target server and "
            "overwrite outline_key_id and access_url in SQLite (dynamic_slug is preserved)."
        )
        confirm = input("Type 'REPROVISION' to continue: ").strip()
        if confirm != "REPROVISION":
            print("Aborted by user.")
            return 1

    try:
        fingerprint = aiohttp.Fingerprint(bytes.fromhex(cert_sha256))
    except ValueError as exc:
        print(f"ERROR: Invalid OUTLINE_CERT_SHA256 hex value: {exc}", file=sys.stderr)
        return 1

    connector = aiohttp.TCPConnector(ssl=fingerprint)
    timeout = aiohttp.ClientTimeout(total=30)

    succeeded = 0
    failed = 0

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        server_info = await check_outline_health(session, api_url)
        print(
            f"Connected to Outline server: {server_info.get('name', 'unnamed')} "
            f"(host: {server_info.get('hostnameForAccessKeys', 'unknown')})\n"
        )

        for sub in subs:
            sub_id = sub["id"]
            slug = sub["dynamic_slug"] or f"sub_{sub_id}"
            label = sub.get("key_label") or ""
            key_name = f"{slug} ({label})" if label else slug

            try:
                new_key_id, new_access_url = await create_outline_key(
                    session=session,
                    api_url=api_url,
                    name=key_name,
                    data_limit_gb=sub.get("data_limit_gb"),
                )
                update_subscription_key(
                    db_path=args.db_path,
                    subscription_id=sub_id,
                    new_key_id=new_key_id,
                    new_access_url=new_access_url,
                )
                succeeded += 1
                print(
                    f"[OK] sub_id={sub_id} slug={slug} -> "
                    f"outline_key_id {sub['outline_key_id']} -> {new_key_id}"
                )
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"[FAIL] sub_id={sub_id} slug={slug}: {exc}", file=sys.stderr)

    print("\n=== Re-provisioning Summary ===")
    print(f"Total active : {len(subs)}")
    print(f"Succeeded    : {succeeded}")
    print(f"Failed       : {failed}")
    print(
        "\nNext step: Open Telegram /admin -> Cloudflare Sync to publish updated "
        "JSON configs to keys.example.com."
    )
    return 0 if failed == 0 else 2


def main() -> int:
    args = parse_args()
    return asyncio.run(run_reprovision(args))


if __name__ == "__main__":
    raise SystemExit(main())

