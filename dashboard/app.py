"""FastAPI application for the Outline VPN Executive & Operations Dashboard."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from config import DASHBOARD_PASSWORD, DB_PATH, SCHEMA_PATH
from dashboard.metrics import (
    ensure_metrics_db,
    record_host_metric_1m,
    record_traffic_snapshot_15m,
)
from dashboard.routers import keys, overview, payments, users
from database.db import Database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def _host_metrics_loop() -> None:
    """Record local host CPU/RAM/Disk metrics every 60 seconds to metrics.db."""
    await asyncio.sleep(3)
    while True:
        try:
            await record_host_metric_1m()
        except Exception as exc:
            logger.warning("Host metrics 1m loop error: %s", exc)
        await asyncio.sleep(60)


async def _traffic_snapshot_loop() -> None:
    """Record Outline traffic snapshots every 15 minutes to metrics.db."""
    await asyncio.sleep(5)
    while True:
        try:
            await record_traffic_snapshot_15m()
        except Exception as exc:
            logger.warning("Traffic snapshot 15m loop error: %s", exc)
        await asyncio.sleep(900)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await ensure_metrics_db()
    if Path(DB_PATH).exists():
        # Run safe idempotent migrations so admin_audit_logs is available immediately
        db = Database(db_path=DB_PATH, schema_path=SCHEMA_PATH)
        await db.init_db()
    if not DASHBOARD_PASSWORD:
        logger.warning(
            "DASHBOARD_PASSWORD is empty — keep dashboard bound to 127.0.0.1 or behind Cloudflare Access."
        )
    host_task = asyncio.create_task(_host_metrics_loop())
    traffic_task = asyncio.create_task(_traffic_snapshot_loop())
    try:
        yield
    finally:
        for task in (host_task, traffic_task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="Subscription & Access Command Center",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})


app.include_router(overview.router)
app.include_router(users.router)
app.include_router(keys.router)
app.include_router(payments.router)
