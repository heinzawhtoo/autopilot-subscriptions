"""System resource metrics, SQLite analytics, and local time-series storage."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from config import (
    DASHBOARD_SERVER_NAME,
    DB_PATH,
    METRICS_DB_PATH,
    OUTLINE_API_URL,
    OUTLINE_CERT_SHA256,
    SERVER_MONTHLY_COST_MMK,
)
from services.outline_api import OutlineClient

logger = logging.getLogger(__name__)
MMT_TZ = timezone(timedelta(hours=6, minutes=30))

METRICS_DDL = """
CREATE TABLE IF NOT EXISTS host_metrics_1m (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_name TEXT NOT NULL,
    cpu_pct REAL NOT NULL,
    ram_pct REAL NOT NULL,
    disk_pct REAL NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_host_1m_recorded_at
    ON host_metrics_1m(recorded_at);

CREATE TABLE IF NOT EXISTS traffic_snapshots_15m (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server_name TEXT NOT NULL,
    total_traffic_gb REAL NOT NULL DEFAULT 0,
    active_keys INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_traffic_15m_recorded_at
    ON traffic_snapshots_15m(recorded_at);
"""

_host_insert_counter = 0


def _sample_proc_stat() -> tuple[int, int] | None:
    """Read (idle_ticks, total_ticks) from Linux /proc/stat including steal time."""
    stat_path = Path("/proc/stat")
    if not stat_path.exists():
        return None
    line = stat_path.read_text(encoding="utf-8").splitlines()[0]
    parts = [int(x) for x in line.split()[1:9]]  # user..steal
    idle = parts[3] + parts[4]  # idle + iowait
    total = sum(parts)
    return idle, total


async def _read_linux_cpu_pct() -> float:
    """Compute real-time CPU utilization using a 250ms /proc/stat delta (matches top/htop)."""
    try:
        s1 = _sample_proc_stat()
        if s1 is None:
            load1 = os.getloadavg()[0]
            cores = os.cpu_count() or 1
            return round(min(100.0, (load1 / cores) * 100.0), 1)
        await asyncio.sleep(0.25)
        s2 = _sample_proc_stat()
        if s2 is None:
            return 0.0
        delta_total = max(1, s2[1] - s1[1])
        delta_idle = max(0, s2[0] - s1[0])
        return round(max(0.0, min(100.0, (1.0 - delta_idle / delta_total) * 100.0)), 1)
    except Exception:
        return 0.0


def _read_linux_ram() -> dict[str, Any]:
    """Read RAM usage from /proc/meminfo (Linux) with safe fallback."""
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return {"used_mb": 0, "total_mb": 0, "pct": 0.0}
    try:
        values: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, rest = line.split(":", 1)
                values[k.strip()] = int(rest.strip().split()[0])
        total_kb = values.get("MemTotal", 0)
        avail_kb = values.get("MemAvailable", values.get("MemFree", 0))
        used_kb = max(0, total_kb - avail_kb)
        pct = round((used_kb / total_kb) * 100.0, 1) if total_kb else 0.0
        return {
            "used_mb": round(used_kb / 1024),
            "total_mb": round(total_kb / 1024),
            "pct": pct,
        }
    except Exception:
        return {"used_mb": 0, "total_mb": 0, "pct": 0.0}


def _read_uptime_str() -> str:
    """Return human-readable host uptime from /proc/uptime."""
    up_path = Path("/proc/uptime")
    if not up_path.exists():
        return "N/A"
    try:
        secs = int(float(up_path.read_text(encoding="utf-8").split()[0]))
        days, rem = divmod(secs, 86400)
        hours, rem = divmod(rem, 3600)
        mins = rem // 60
        if days > 0:
            return f"{days}d {hours}h {mins}m"
        return f"{hours}h {mins}m"
    except Exception:
        return "N/A"


def _utc_to_mmt_label(ts_raw: str) -> str:
    """Convert an ISO/SQLite UTC timestamp string to MMT (UTC+6:30) display label."""
    cleaned = ts_raw.replace("Z", "")
    try:
        dt_utc = datetime.fromisoformat(cleaned).replace(tzinfo=timezone.utc)
        return dt_utc.astimezone(MMT_TZ).strftime("%m-%d %H:%M")
    except ValueError:
        return cleaned[5:16]


async def get_host_resources() -> dict[str, Any]:
    """Collect lightweight CPU, RAM, Disk, and uptime stats."""
    cpu_pct = await _read_linux_cpu_pct()
    ram = _read_linux_ram()
    disk = shutil.disk_usage("/")
    disk_used_gb = round(disk.used / (1024 ** 3), 1)
    disk_total_gb = round(disk.total / (1024 ** 3), 1)
    disk_pct = round((disk.used / disk.total) * 100.0, 1) if disk.total else 0.0

    return {
        "server_name": DASHBOARD_SERVER_NAME,
        "cpu_pct": cpu_pct,
        "ram_pct": ram["pct"],
        "ram_used_mb": ram["used_mb"],
        "ram_total_mb": ram["total_mb"],
        "disk_pct": disk_pct,
        "disk_used_gb": disk_used_gb,
        "disk_total_gb": disk_total_gb,
        "uptime": _read_uptime_str(),
    }


async def ensure_metrics_db() -> None:
    """Initialize the local metrics.db (excluded from Litestream replication)."""
    db_file = Path(METRICS_DB_PATH)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(str(db_file)) as conn:
        await conn.execute("PRAGMA journal_mode = WAL;")
        await conn.execute("PRAGMA synchronous = NORMAL;")
        await conn.execute("PRAGMA busy_timeout = 5000;")
        await conn.executescript(METRICS_DDL)
        await conn.commit()


async def fetch_outline_live_metrics() -> dict[str, Any]:
    """Fetch live key transfer metrics from Outline API with graceful error handling."""
    if not OUTLINE_API_URL:
        return {"online": False, "error": "OUTLINE_API_URL not set", "metrics": {}, "keys": []}
    try:
        client = OutlineClient(
            api_url=OUTLINE_API_URL,
            cert_sha256=OUTLINE_CERT_SHA256,
            timeout_sec=8,
        )
        keys = await client.list_keys()
        metrics = await client.get_transfer_metrics()
        total_gb = round(sum(metrics.values()) / (1024 ** 3), 2)
        return {
            "online": True,
            "error": "",
            "key_count": len(keys),
            "total_gb": total_gb,
            "total_tb": round(total_gb / 1000.0, 2),
            "metrics": metrics,
            "keys": keys,
        }
    except Exception as exc:
        msg = str(exc).strip() or type(exc).__name__
        logger.warning("Dashboard Outline API check failed: %s", msg)
        return {
            "online": False,
            "error": msg,
            "key_count": 0,
            "total_gb": 0.0,
            "total_tb": 0.0,
            "metrics": {},
            "keys": [],
        }


async def record_host_metric_1m() -> None:
    """Persist one 1-minute host CPU/RAM/Disk sample to local metrics.db."""
    global _host_insert_counter
    host = await get_host_resources()

    async with aiosqlite.connect(METRICS_DB_PATH) as conn:
        await conn.execute("PRAGMA busy_timeout = 5000;")
        await conn.execute(
            """
            INSERT INTO host_metrics_1m (server_name, cpu_pct, ram_pct, disk_pct)
            VALUES (?, ?, ?, ?)
            """,
            (
                host["server_name"],
                host["cpu_pct"],
                host["ram_pct"],
                host["disk_pct"],
            ),
        )
        _host_insert_counter += 1
        # Prune rows older than 31 days once per hour to keep local metrics.db compact
        if _host_insert_counter % 60 == 0:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=31)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            await conn.execute(
                "DELETE FROM host_metrics_1m WHERE recorded_at < ?",
                (cutoff,),
            )
        await conn.commit()


async def record_traffic_snapshot_15m() -> None:
    """Persist one 15-minute Outline traffic & active key snapshot to local metrics.db."""
    outline = await fetch_outline_live_metrics()
    active_keys = 0
    if Path(DB_PATH).exists():
        async with aiosqlite.connect(DB_PATH) as bot_conn:
            await bot_conn.execute("PRAGMA busy_timeout = 5000;")
            c = await bot_conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE status = 'active'"
            )
            active_keys = (await c.fetchone())[0]

    async with aiosqlite.connect(METRICS_DB_PATH) as conn:
        await conn.execute("PRAGMA busy_timeout = 5000;")
        await conn.execute(
            """
            INSERT INTO traffic_snapshots_15m (server_name, total_traffic_gb, active_keys)
            VALUES (?, ?, ?)
            """,
            (
                DASHBOARD_SERVER_NAME,
                outline["total_gb"],
                active_keys,
            ),
        )
        cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        await conn.execute(
            "DELETE FROM traffic_snapshots_15m WHERE recorded_at < ?",
            (cutoff,),
        )
        await conn.commit()


def _classify_cpu(
    avg_pct: float, max_pct: float, spikes_85: int, live_pct: float | None = None
) -> str:
    """Classify 1-vCPU Outline server CPU health as healthy, warning, or critical."""
    if (
        (max_pct >= 90.0 and spikes_85 >= 10)
        or avg_pct >= 65.0
        or (live_pct is not None and live_pct >= 90.0)
    ):
        return "critical"
    if (
        max_pct >= 80.0
        or avg_pct >= 45.0
        or spikes_85 >= 3
        or (live_pct is not None and live_pct >= 75.0)
    ):
        return "warning"
    return "healthy"


def _classify_ram(
    avg_pct: float, max_pct: float, live_pct: float | None = None
) -> str:
    """Classify host RAM health as healthy, warning, or critical."""
    if max_pct >= 90.0 or avg_pct >= 85.0 or (live_pct is not None and live_pct >= 90.0):
        return "critical"
    if max_pct >= 80.0 or avg_pct >= 75.0 or (live_pct is not None and live_pct >= 80.0):
        return "warning"
    return "healthy"


def _classify_disk(max_pct: float, live_pct: float | None = None) -> str:
    """Classify host Disk health as healthy, warning, or critical."""
    if max_pct >= 90.0 or (live_pct is not None and live_pct >= 90.0):
        return "critical"
    if max_pct >= 80.0 or (live_pct is not None and live_pct >= 80.0):
        return "warning"
    return "healthy"


def _build_capacity_assessment(
    cpu_stats: dict[str, float],
    ram_stats: dict[str, float],
    disk_stats: dict[str, float],
    sample_count: int,
    spikes_85: int,
    window_label: str,
    live_host: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute severity levels and an actionable scaling suggestion for the admin."""
    live_cpu = float(live_host["cpu_pct"]) if live_host else None
    live_ram = float(live_host["ram_pct"]) if live_host else None
    live_disk = float(live_host["disk_pct"]) if live_host else None

    cpu_level = _classify_cpu(cpu_stats["avg"], cpu_stats["max"], spikes_85, live_cpu)
    ram_level = _classify_ram(ram_stats["avg"], ram_stats["max"], live_ram)
    disk_level = _classify_disk(disk_stats["max"], live_disk)

    rank = {"healthy": 0, "warning": 1, "critical": 2}
    overall = max((cpu_level, ram_level, disk_level), key=lambda lvl: rank[lvl])

    reasons: list[str] = []
    if cpu_level == "critical":
        reasons.append(
            f"CPU saturated over {window_label} (Mean {cpu_stats['avg']}%, Peak {cpu_stats['max']}%, {spikes_85}m ≥85%) — upgrade to 2 vCPU or add a 2nd Outline server (rssg02)."
        )
    elif cpu_level == "warning":
        reasons.append(
            f"CPU nearing peak over {window_label} (Mean {cpu_stats['avg']}%, Peak {cpu_stats['max']}%) — watch evening peaks (8–11 PM MMT) and prepare a 2-vCPU upgrade or 2nd node."
        )

    if ram_level == "critical":
        reasons.append(
            f"RAM critical (Peak {ram_stats['max']}%, Mean {ram_stats['avg']}%) — upgrade RAM or inspect container memory."
        )
    elif ram_level == "warning":
        reasons.append(
            f"RAM elevated (Peak {ram_stats['max']}%, Mean {ram_stats['avg']}%) — monitor container memory growth."
        )

    if disk_level == "critical":
        reasons.append(
            f"Disk nearly full (Peak {disk_stats['max']}%) — prune Docker logs/images or expand NVMe storage."
        )
    elif disk_level == "warning":
        reasons.append(
            f"Disk usage high (Peak {disk_stats['max']}%) — clean unused Docker images/logs soon."
        )

    if reasons:
        suggestion = " ".join(reasons)
    elif sample_count < 15:
        suggestion = (
            f"Collecting {window_label} baseline ({sample_count} samples) — check back after evening peak (8–11 PM MMT)."
        )
    else:
        suggestion = (
            f"Healthy headroom over {window_label} (CPU Mean {cpu_stats['avg']}%, Peak {cpu_stats['max']}%) — no server upgrade needed."
        )

    return {
        "overall": overall,
        "cpu_level": cpu_level,
        "ram_level": ram_level,
        "disk_level": disk_level,
        "sample_count": sample_count,
        "spikes_85": spikes_85,
        "cpu": cpu_stats,
        "ram": ram_stats,
        "disk": disk_stats,
        "suggestion": suggestion,
    }


async def _query_host_window_stats(
    cutoff_ts: str,
    window_label: str,
    live_host: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Query raw 1-minute host_metrics_1m for true Min/Mean/Max and spike counts."""
    fallback_cpu = float(live_host["cpu_pct"]) if live_host else 0.0
    fallback_ram = float(live_host["ram_pct"]) if live_host else 0.0
    fallback_disk = float(live_host["disk_pct"]) if live_host else 0.0

    cpu_stats = {"min": fallback_cpu, "avg": fallback_cpu, "max": fallback_cpu}
    ram_stats = {"min": fallback_ram, "avg": fallback_ram, "max": fallback_ram}
    disk_stats = {"min": fallback_disk, "avg": fallback_disk, "max": fallback_disk}
    sample_count = 0
    spikes_85 = 0

    if Path(METRICS_DB_PATH).exists():
        async with aiosqlite.connect(METRICS_DB_PATH) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA busy_timeout = 5000;")
            c = await conn.execute(
                """
                SELECT
                    COUNT(*) AS cnt,
                    ROUND(MIN(cpu_pct), 1) AS cpu_min,
                    ROUND(AVG(cpu_pct), 1) AS cpu_avg,
                    ROUND(MAX(cpu_pct), 1) AS cpu_max,
                    SUM(CASE WHEN cpu_pct >= 85.0 THEN 1 ELSE 0 END) AS spikes_85,
                    ROUND(MIN(ram_pct), 1) AS ram_min,
                    ROUND(AVG(ram_pct), 1) AS ram_avg,
                    ROUND(MAX(ram_pct), 1) AS ram_max,
                    ROUND(MIN(disk_pct), 1) AS disk_min,
                    ROUND(AVG(disk_pct), 1) AS disk_avg,
                    ROUND(MAX(disk_pct), 1) AS disk_max
                FROM host_metrics_1m
                WHERE recorded_at >= ?
                """,
                (cutoff_ts,),
            )
            row = await c.fetchone()
            if row and row["cnt"]:
                sample_count = int(row["cnt"])
                spikes_85 = int(row["spikes_85"] or 0)
                cpu_stats = {
                    "min": float(row["cpu_min"]),
                    "avg": float(row["cpu_avg"]),
                    "max": float(row["cpu_max"]),
                }
                ram_stats = {
                    "min": float(row["ram_min"]),
                    "avg": float(row["ram_avg"]),
                    "max": float(row["ram_max"]),
                }
                disk_stats = {
                    "min": float(row["disk_min"]),
                    "avg": float(row["disk_avg"]),
                    "max": float(row["disk_max"]),
                }

    return _build_capacity_assessment(
        cpu_stats=cpu_stats,
        ram_stats=ram_stats,
        disk_stats=disk_stats,
        sample_count=sample_count,
        spikes_85=spikes_85,
        window_label=window_label,
        live_host=live_host,
    )


async def get_executive_summary() -> dict[str, Any]:
    """Assemble all KPIs, resource stats, expiring keys, top users, and recent cashflow."""
    host = await get_host_resources()
    outline = await fetch_outline_live_metrics()
    now_utc = datetime.now(timezone.utc)
    now_str = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    in_3d = (now_utc + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    in_7d = (now_utc + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_24h = (now_utc - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    now_mmt = now_utc.astimezone(MMT_TZ)
    today_prefix = now_mmt.strftime("%Y-%m-%d")
    month_prefix = now_mmt.strftime("%Y-%m")
    capacity_24h = await _query_host_window_stats(
        cutoff_ts=cutoff_24h,
        window_label="24h",
        live_host=host,
    )

    summary: dict[str, Any] = {
        "updated_mmt": now_utc.astimezone(MMT_TZ).strftime("%Y-%m-%d %H:%M:%S MMT"),
        "host": host,
        "capacity": capacity_24h,
        "outline": outline,
        "server_cost_mmk": SERVER_MONTHLY_COST_MMK,
        "kpi": {
            "today_rev": 0,
            "month_rev": 0,
            "total_rev": 0,
            "net_profit": -SERVER_MONTHLY_COST_MMK,
            "active_total": 0,
            "active_tg": 0,
            "active_off": 0,
            "expiring_3d": 0,
            "expired_cnt": 0,
            "suspended_cnt": 0,
            "total_users": 0,
            "pending_topups": 0,
        },
        "expiring_keys": [],
        "top_users": [],
        "recent_tx": [],
    }

    if not Path(DB_PATH).exists():
        return summary

    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA busy_timeout = 5000;")

        # Counts
        c = await conn.execute(
            """
            SELECT
                COUNT(CASE WHEN s.status = 'active' AND u.source = 'telegram' THEN 1 END) AS active_tg,
                COUNT(CASE WHEN s.status = 'active' AND u.source = 'offline' THEN 1 END) AS active_off,
                COUNT(CASE WHEN s.status = 'expired' THEN 1 END) AS expired_cnt,
                COUNT(CASE WHEN s.status = 'suspended' THEN 1 END) AS suspended_cnt
            FROM subscriptions s
            JOIN users u ON u.id = s.user_id
            """
        )
        r = await c.fetchone()
        active_tg = r["active_tg"] or 0
        active_off = r["active_off"] or 0

        c = await conn.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE status = 'active' AND expires_at > ? AND expires_at <= ?",
            (now_str, in_3d),
        )
        expiring_3d = (await c.fetchone())[0]

        c = await conn.execute("SELECT COUNT(*) FROM users")
        total_users = (await c.fetchone())[0]

        c = await conn.execute("SELECT COUNT(*) FROM topup_requests WHERE status = 'pending'")
        pending_topups = (await c.fetchone())[0]

        # Revenue (grouped by Myanmar Time, UTC+6:30)
        c = await conn.execute(
            """
            SELECT COALESCE(SUM(amount_mmk), 0) FROM transactions
            WHERE type IN ('topup', 'offline_sale')
              AND SUBSTR(datetime(created_at, '+390 minutes'), 1, 10) = ?
            """,
            (today_prefix,),
        )
        today_rev = (await c.fetchone())[0]

        c = await conn.execute(
            """
            SELECT COALESCE(SUM(amount_mmk), 0) FROM transactions
            WHERE type IN ('topup', 'offline_sale')
              AND SUBSTR(datetime(created_at, '+390 minutes'), 1, 7) = ?
            """,
            (month_prefix,),
        )
        month_rev = (await c.fetchone())[0]

        c = await conn.execute(
            "SELECT COALESCE(SUM(amount_mmk), 0) FROM transactions WHERE type IN ('topup', 'offline_sale')"
        )
        total_rev = (await c.fetchone())[0]

        summary["kpi"] = {
            "today_rev": today_rev,
            "month_rev": month_rev,
            "total_rev": total_rev,
            "net_profit": month_rev - SERVER_MONTHLY_COST_MMK,
            "active_total": active_tg + active_off,
            "active_tg": active_tg,
            "active_off": active_off,
            "expiring_3d": expiring_3d,
            "expired_cnt": r["expired_cnt"] or 0,
            "suspended_cnt": r["suspended_cnt"] or 0,
            "total_users": total_users,
            "pending_topups": pending_topups,
        }

        # Expiring within 7 days (or already expired recently)
        c = await conn.execute(
            """
            SELECT s.id, s.key_label, s.data_limit_gb, s.expires_at, s.status,
                   u.display_name, u.source
            FROM subscriptions s
            JOIN users u ON u.id = s.user_id
            WHERE (s.status = 'active' AND s.expires_at <= ?)
               OR s.status = 'expired'
            ORDER BY s.expires_at ASC
            LIMIT 12
            """,
            (in_7d,),
        )
        for row in await c.fetchall():
            exp_dt = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
            days_left = (exp_dt - now_utc).days
            summary["expiring_keys"].append(
                {
                    "sub_id": row["id"],
                    "key_label": row["key_label"],
                    "owner": row["display_name"],
                    "source": row["source"],
                    "expires_date": exp_dt.astimezone(MMT_TZ).strftime("%Y-%m-%d"),
                    "days_left": days_left,
                    "status": row["status"],
                }
            )

        # Top data usage across active keys (join DB subscriptions with live Outline metrics)
        c = await conn.execute(
            """
            SELECT s.id, s.key_label, s.outline_key_id, s.data_limit_gb,
                   s.usage_baseline_bytes, s.expires_at, u.display_name
            FROM subscriptions s
            JOIN users u ON u.id = s.user_id
            WHERE s.status = 'active'
            """
        )
        metrics_map = outline.get("metrics") or {}
        top_list: list[dict[str, Any]] = []
        for row in await c.fetchall():
            raw_bytes = int(metrics_map.get(str(row["outline_key_id"]), 0))
            baseline = int(row["usage_baseline_bytes"] or 0)
            used_gb = round(max(0, raw_bytes - baseline) / (1024 ** 3), 2)
            limit_gb = float(row["data_limit_gb"] or 1.0)
            pct = round(min(100.0, (used_gb / limit_gb) * 100.0), 1)
            top_list.append(
                {
                    "key_label": row["key_label"],
                    "owner": row["display_name"],
                    "used_gb": used_gb,
                    "limit_gb": int(limit_gb) if limit_gb.is_integer() else limit_gb,
                    "pct": pct,
                }
            )
        top_list.sort(key=lambda x: x["used_gb"], reverse=True)
        summary["top_users"] = top_list[:5]

        # Recent cashflow transactions
        c = await conn.execute(
            """
            SELECT t.id, t.type, t.amount_mmk, t.balance_after, t.description,
                   t.created_at, u.display_name, u.source
            FROM transactions t
            JOIN users u ON u.id = t.user_id
            ORDER BY t.id DESC
            LIMIT 12
            """
        )
        for row in await c.fetchall():
            item = dict(row)
            item["created_mmt"] = _utc_to_mmt_label(item["created_at"])
            summary["recent_tx"].append(item)

    return summary


async def get_history_trends(days: int = 14, agg: str = "mean") -> dict[str, Any]:
    """Return cashflow, server resource trends (min/mean/max), and traffic trends in MMT."""
    days = max(1, min(days, 90))
    agg = agg.lower() if agg and agg.lower() in {"min", "mean", "max"} else "mean"
    now_utc = datetime.now(timezone.utc)
    now_mmt = now_utc.astimezone(MMT_TZ)
    start_date = (now_mmt - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    cutoff_ts = (now_utc - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    # Pre-fill continuous MMT day labels so cashflow charts never have missing dates
    date_labels = [
        (now_mmt - timedelta(days=i)).strftime("%Y-%m-%d")
        for i in range(days - 1, -1, -1)
    ]
    rev_by_day = {d: 0 for d in date_labels}

    if Path(DB_PATH).exists():
        async with aiosqlite.connect(DB_PATH) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA busy_timeout = 5000;")
            c = await conn.execute(
                """
                SELECT SUBSTR(datetime(created_at, '+390 minutes'), 1, 10) AS day,
                       COALESCE(SUM(amount_mmk), 0) AS total
                FROM transactions
                WHERE type IN ('topup', 'offline_sale')
                  AND SUBSTR(datetime(created_at, '+390 minutes'), 1, 10) >= ?
                GROUP BY day
                ORDER BY day ASC
                """,
                (start_date,),
            )
            for row in await c.fetchall():
                if row["day"] in rev_by_day:
                    rev_by_day[row["day"]] = int(row["total"])

    server_labels: list[str] = []
    cpu_series: list[float] = []
    cpu_peak_series: list[float] = []
    ram_series: list[float] = []
    disk_series: list[float] = []
    if days == 1:
        server_resolution = "1m" if agg == "mean" else "15m"
    else:
        server_resolution = "1h"
    window_label = "24h" if days == 1 else f"{days}d"
    server_stats = await _query_host_window_stats(
        cutoff_ts=cutoff_ts, window_label=window_label
    )

    traffic_labels: list[str] = []
    traffic_series: list[float] = []
    traffic_resolution = "15m" if days == 1 else "1h"

    sql_fn = {"min": "MIN", "mean": "AVG", "max": "MAX"}[agg]

    if Path(METRICS_DB_PATH).exists():
        async with aiosqlite.connect(METRICS_DB_PATH) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA busy_timeout = 5000;")

            if days == 1 and agg == "mean":
                c = await conn.execute(
                    """
                    SELECT recorded_at, cpu_pct, ram_pct, disk_pct
                    FROM host_metrics_1m
                    WHERE recorded_at >= ?
                    ORDER BY id ASC
                    """,
                    (cutoff_ts,),
                )
            elif days == 1:
                # 15-minute bucket aggregation for Min / Max (Peak) over last 24h
                c = await conn.execute(
                    f"""
                    SELECT SUBSTR(recorded_at, 1, 14) ||
                           printf('%02d', (CAST(SUBSTR(recorded_at, 15, 2) AS INTEGER) / 15) * 15) ||
                           ':00' AS bucket_ts,
                           ROUND({sql_fn}(cpu_pct), 1) AS cpu_pct,
                           ROUND({sql_fn}(ram_pct), 1) AS ram_pct,
                           ROUND({sql_fn}(disk_pct), 1) AS disk_pct
                    FROM host_metrics_1m
                    WHERE recorded_at >= ?
                    GROUP BY bucket_ts
                    ORDER BY bucket_ts ASC
                    """,
                    (cutoff_ts,),
                )
            else:
                c = await conn.execute(
                    f"""
                    SELECT SUBSTR(recorded_at, 1, 13) || ':00:00' AS bucket_ts,
                           ROUND({sql_fn}(cpu_pct), 1) AS cpu_pct,
                           ROUND(MAX(cpu_pct), 1) AS cpu_peak_pct,
                           ROUND({sql_fn}(ram_pct), 1) AS ram_pct,
                           ROUND({sql_fn}(disk_pct), 1) AS disk_pct
                    FROM host_metrics_1m
                    WHERE recorded_at >= ?
                    GROUP BY SUBSTR(recorded_at, 1, 13)
                    ORDER BY bucket_ts ASC
                    """,
                    (cutoff_ts,),
                )
            for row in await c.fetchall():
                ts_val = (
                    row["recorded_at"]
                    if (days == 1 and agg == "mean")
                    else row["bucket_ts"]
                )
                server_labels.append(_utc_to_mmt_label(ts_val))
                cpu_series.append(float(row["cpu_pct"]))
                if days > 1 and agg == "mean":
                    cpu_peak_series.append(float(row["cpu_peak_pct"]))
                ram_series.append(float(row["ram_pct"]))
                disk_series.append(float(row["disk_pct"]))

            if days == 1:
                c = await conn.execute(
                    """
                    SELECT recorded_at, total_traffic_gb
                    FROM traffic_snapshots_15m
                    WHERE recorded_at >= ?
                    ORDER BY id ASC
                    """,
                    (cutoff_ts,),
                )
            else:
                c = await conn.execute(
                    """
                    SELECT SUBSTR(recorded_at, 1, 13) || ':00:00' AS recorded_at,
                           ROUND(AVG(total_traffic_gb), 2) AS total_traffic_gb
                    FROM traffic_snapshots_15m
                    WHERE recorded_at >= ?
                    GROUP BY SUBSTR(recorded_at, 1, 13)
                    ORDER BY recorded_at ASC
                    """,
                    (cutoff_ts,),
                )
            for row in await c.fetchall():
                traffic_labels.append(_utc_to_mmt_label(row["recorded_at"]))
                traffic_series.append(float(row["total_traffic_gb"]))

    return {
        "days": days,
        "agg": agg,
        "timezone": "MMT (UTC+6:30)",
        "cashflow": {
            "labels": [d[5:] for d in date_labels],
            "revenue_mmk": [rev_by_day[d] for d in date_labels],
        },
        "server": {
            "agg": agg,
            "resolution": server_resolution,
            "labels": server_labels,
            "cpu_pct": cpu_series,
            "cpu_peak_pct": cpu_peak_series,
            "ram_pct": ram_series,
            "disk_pct": disk_series,
            "stats": server_stats,
        },
        "traffic": {
            "resolution": traffic_resolution,
            "labels": traffic_labels,
            "traffic_gb": traffic_series,
        },
    }
