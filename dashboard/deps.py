"""Shared FastAPI dependencies: Auth (Basic + CF Access), CSRF, RBAC, and Services."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import math
from typing import Any
from urllib.parse import parse_qs, urlencode

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from config import (
    BOT_TOKEN,
    DASHBOARD_PASSWORD,
    DASHBOARD_USERNAME,
    DB_PATH,
    OUTLINE_API_URL,
    OUTLINE_CERT_SHA256,
    SCHEMA_PATH,
)
from database.db import Database
from services.billing import BillingService
from services.cloudflare_sync import CloudflareSyncService
from services.outline_api import OutlineClient
from services.provisioning import ProvisioningService
from services.telegram_notify import TelegramNotifier

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
security = HTTPBasic(auto_error=False)

MMT_TZ = timezone(timedelta(hours=6, minutes=30))
_FALLBACK_CSRF_SECRET = secrets.token_hex(32)


def _format_mmt_filter(ts_raw: str | None) -> str:
    """Format a UTC SQLite/ISO timestamp into readable MMT (UTC+6:30)."""
    if not ts_raw:
        return "-"
    cleaned = str(ts_raw).replace("Z", "")
    try:
        dt_utc = datetime.fromisoformat(cleaned).replace(tzinfo=timezone.utc)
        return dt_utc.astimezone(MMT_TZ).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return cleaned[:16]


templates.env.filters["mmt"] = _format_mmt_filter


@dataclass(frozen=True)
class AdminContext:
    actor: str
    role: str = "owner"  # Future RBAC: 'owner', 'support', 'viewer'
    auth_via: str = "basic"


def _csrf_key() -> bytes:
    seed = DASHBOARD_PASSWORD or BOT_TOKEN or _FALLBACK_CSRF_SECRET
    return hashlib.sha256(f"outline-vpn-dash-csrf:{seed}".encode("utf-8")).digest()


def generate_csrf_token(actor: str) -> str:
    """Derive a stable per-actor HMAC-SHA256 CSRF token."""
    return hmac.new(_csrf_key(), actor.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_admin(
    request: Request,
    credentials: HTTPBasicCredentials | None = Depends(security),
) -> AdminContext:
    """Authenticate via Cloudflare Access header (when present) or HTTP Basic Auth."""
    cf_email = (request.headers.get("Cf-Access-Authenticated-User-Email") or "").strip()
    if cf_email:
        return AdminContext(actor=cf_email, role="owner", auth_via="cloudflare_access")

    if not DASHBOARD_PASSWORD:
        return AdminContext(actor="local-admin", role="owner", auth_via="local")

    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )
    user_ok = secrets.compare_digest(credentials.username, DASHBOARD_USERNAME)
    pass_ok = secrets.compare_digest(credentials.password, DASHBOARD_PASSWORD)
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return AdminContext(actor=credentials.username, role="owner", auth_via="basic")


async def parse_form_body(request: Request) -> dict[str, str]:
    """Parse URL-encoded POST form data using stdlib (no python-multipart required)."""
    raw = (await request.body()).decode("utf-8", errors="replace")
    parsed = parse_qs(raw, keep_blank_values=True)
    return {k: (v[0] if v else "") for k, v in parsed.items()}


async def verify_csrf(
    request: Request,
    admin: AdminContext = Depends(verify_admin),
) -> AdminContext:
    """Enforce CSRF token verification on state-changing dashboard endpoints."""
    expected = generate_csrf_token(admin.actor)
    provided = (request.headers.get("X-CSRF-Token") or "").strip()
    if not provided:
        form = await parse_form_body(request)
        provided = (form.get("csrf_token") or "").strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token",
        )
    return admin


def get_db() -> Database:
    return Database(db_path=DB_PATH, schema_path=SCHEMA_PATH)


def get_outline() -> OutlineClient:
    return OutlineClient(
        api_url=OUTLINE_API_URL,
        cert_sha256=OUTLINE_CERT_SHA256,
        timeout_sec=12,
    )


def get_cf_sync(
    db: Database = Depends(get_db),
    outline: OutlineClient = Depends(get_outline),
) -> CloudflareSyncService:
    return CloudflareSyncService(db=db, outline=outline)


def get_provisioning(
    db: Database = Depends(get_db),
    outline: OutlineClient = Depends(get_outline),
    cf_sync: CloudflareSyncService = Depends(get_cf_sync),
) -> ProvisioningService:
    return ProvisioningService(db=db, outline=outline, cf_sync=cf_sync)


def get_notifier() -> TelegramNotifier:
    return TelegramNotifier()


def get_billing(
    db: Database = Depends(get_db),
    notifier: TelegramNotifier = Depends(get_notifier),
) -> BillingService:
    return BillingService(db=db, notifier=notifier)


async def get_pending_topup_count(db: Database) -> int:
    if not Path(db.db_path).exists():
        return 0
    try:
        pending = await db.get_pending_topups()
        return len(pending)
    except Exception:
        return 0


async def base_template_context(
    request: Request,
    admin: AdminContext,
    active_nav: str,
    db: Database | None = None,
) -> dict[str, Any]:
    """Assemble shared nav, auth, CSRF, and pending badge context for all pages."""
    database = db or get_db()
    pending_count = await get_pending_topup_count(database)
    return {
        "request": request,
        "admin": admin,
        "active_nav": active_nav,
        "csrf_token": generate_csrf_token(admin.actor),
        "pending_topup_count": pending_count,
    }


ALLOWED_PER_PAGE: tuple[int, ...] = (5, 10, 25, 50, 100)
DEFAULT_PER_PAGE = 10


def parse_pagination(
    page: Any = 1,
    per_page: Any = DEFAULT_PER_PAGE,
) -> tuple[int, int]:
    """Sanitize page (>=1) and per_page (allowed choices) from query or form data."""
    try:
        p = int(str(page).strip())
    except (TypeError, ValueError):
        p = 1
    if p < 1:
        p = 1

    try:
        pp = int(str(per_page).strip())
    except (TypeError, ValueError):
        pp = DEFAULT_PER_PAGE
    if pp not in ALLOWED_PER_PAGE:
        pp = DEFAULT_PER_PAGE

    return p, pp


def paginate_items(
    items: list[Any],
    *,
    page: Any = 1,
    per_page: Any = DEFAULT_PER_PAGE,
    base_url: str,
    hx_target: str,
    extra_params: dict[str, Any] | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """Slice a list into a page and return (page_items, pagination_meta) for partials/pagination.html."""
    cur_page, cur_per_page = parse_pagination(page, per_page)
    total_items = len(items)
    total_pages = max(1, math.ceil(total_items / cur_per_page))
    if cur_page > total_pages:
        cur_page = total_pages

    start = (cur_page - 1) * cur_per_page
    end = start + cur_per_page
    page_items = items[start:end]

    clean_extra = {
        k: str(v)
        for k, v in (extra_params or {}).items()
        if v is not None and str(v) != ""
    }

    def _build_url(target_page: int) -> str:
        params = dict(clean_extra)
        params["page"] = str(target_page)
        params["per_page"] = str(cur_per_page)
        return f"{base_url}?{urlencode(params)}"

    meta: dict[str, Any] = {
        "page": cur_page,
        "per_page": cur_per_page,
        "total_items": total_items,
        "total_pages": total_pages,
        "start_idx": start + 1 if total_items > 0 else 0,
        "end_idx": min(end, total_items),
        "has_prev": cur_page > 1,
        "has_next": cur_page < total_pages,
        "prev_url": _build_url(cur_page - 1) if cur_page > 1 else "",
        "next_url": _build_url(cur_page + 1) if cur_page < total_pages else "",
        "allowed_per_page": ALLOWED_PER_PAGE,
        "base_url": base_url,
        "hx_target": hx_target,
        "extra_params": clean_extra,
    }
    return page_items, meta
