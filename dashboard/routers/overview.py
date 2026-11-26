"""Overview (Executive Summary) and historical trend routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from dashboard.deps import (
    AdminContext,
    base_template_context,
    get_db,
    templates,
    verify_admin,
)
from dashboard.metrics import get_executive_summary, get_history_trends
from database.db import Database

router = APIRouter(tags=["overview"])


@router.get("/", response_class=HTMLResponse)
async def dashboard_home(
    request: Request,
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
) -> HTMLResponse:
    summary = await get_executive_summary()
    ctx = await base_template_context(request, admin, active_nav="overview", db=db)
    ctx["s"] = summary
    return templates.TemplateResponse(request=request, name="overview.html", context=ctx)


@router.get("/partials/summary", response_class=HTMLResponse)
async def dashboard_summary_partial(
    request: Request,
    _admin: AdminContext = Depends(verify_admin),
) -> HTMLResponse:
    summary = await get_executive_summary()
    return templates.TemplateResponse(
        request=request,
        name="partials/summary.html",
        context={"s": summary},
    )


@router.get("/api/trends")
async def dashboard_trends(
    days: int = 14,
    agg: str = "mean",
    _admin: AdminContext = Depends(verify_admin),
) -> JSONResponse:
    data = await get_history_trends(days=days, agg=agg)
    return JSONResponse(data)
