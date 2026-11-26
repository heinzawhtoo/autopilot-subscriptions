"""Payments, KPay/WavePay top-up approval queue, receipt preview, and transactions ledger."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response

from dashboard.deps import (
    AdminContext,
    base_template_context,
    generate_csrf_token,
    get_billing,
    get_db,
    get_notifier,
    parse_form_body,
    templates,
    verify_admin,
    verify_csrf,
)
from database.db import Database
from services.billing import BillingService
from services.telegram_notify import TelegramNotifier

router = APIRouter(tags=["payments"])


async def _load_payments_state(
    db: Database,
    topup_status: str = "pending",
    tx_type: str = "all",
    q: str = "",
) -> dict[str, Any]:
    if not Path(db.db_path).exists():
        return {
            "topup_status": topup_status,
            "tx_type": tx_type,
            "q": q,
            "pending_count": 0,
            "topups": [],
            "transactions": [],
            "audit_logs": [],
        }

    pending = await db.get_pending_topups()
    topups = await db.get_topups_filtered(status=topup_status, limit=50)
    transactions = await db.search_transactions(keyword=q, tx_type=tx_type, limit=60)
    audit_logs = await db.get_recent_audit_logs(limit=20)
    return {
        "topup_status": topup_status,
        "tx_type": tx_type,
        "q": q,
        "pending_count": len(pending),
        "topups": topups,
        "transactions": transactions,
        "audit_logs": audit_logs,
    }


@router.get("/payments", response_class=HTMLResponse)
async def payments_page(
    request: Request,
    topup_status: str = "pending",
    tx_type: str = "all",
    q: str = "",
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
) -> HTMLResponse:
    state = await _load_payments_state(
        db, topup_status=topup_status, tx_type=tx_type, q=q
    )
    ctx = await base_template_context(request, admin, active_nav="payments", db=db)
    ctx.update(state)
    ctx["flash"] = None
    return templates.TemplateResponse(request=request, name="payments.html", context=ctx)


@router.get("/partials/payments", response_class=HTMLResponse)
async def payments_partial(
    request: Request,
    topup_status: str = "pending",
    tx_type: str = "all",
    q: str = "",
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
) -> HTMLResponse:
    state = await _load_payments_state(
        db, topup_status=topup_status, tx_type=tx_type, q=q
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = None
    return templates.TemplateResponse(
        request=request, name="partials/payments_content.html", context=state
    )


@router.post("/payments/topups/{topup_id}/approve", response_class=HTMLResponse)
async def approve_topup_action(
    topup_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    billing: BillingService = Depends(get_billing),
) -> HTMLResponse:
    form = await parse_form_body(request)
    raw_amount = (form.get("approved_amount") or "").replace(",", "").strip()
    admin_note = (form.get("admin_note") or "").strip()
    topup_status = form.get("topup_status") or "pending"
    tx_type = form.get("tx_type") or "all"
    q = form.get("q") or ""

    approved_amount: int | None = None
    flash: dict[str, str]

    if raw_amount:
        if not raw_amount.isdigit() or int(raw_amount) <= 0:
            state = await _load_payments_state(
                db, topup_status=topup_status, tx_type=tx_type, q=q
            )
            state["csrf_token"] = generate_csrf_token(admin.actor)
            state["flash"] = {
                "kind": "error",
                "text": f"Invalid amount '{raw_amount}'. Enter a positive MMK integer.",
            }
            return templates.TemplateResponse(
                request=request, name="partials/payments_content.html", context=state
            )
        approved_amount = int(raw_amount)

    result = await billing.approve_topup(
        topup_id,
        approved_amount=approved_amount,
        admin_note=admin_note,
        actor=admin.actor,
        source="web",
    )
    if not result:
        flash = {
            "kind": "error",
            "text": f"Top-up #{topup_id} was already processed or not found.",
        }
    else:
        tg_note = " (Telegram notified)" if result.get("notified") else ""
        flash = {
            "kind": "success",
            "text": (
                f"Approved Top-up #{topup_id}: +{result['amount_mmk']:,} MMK for "
                f"{result['display_name']} (New balance: {result['balance']:,} MMK){tg_note}."
            ),
        }

    state = await _load_payments_state(
        db, topup_status=topup_status, tx_type=tx_type, q=q
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/payments_content.html", context=state
    )


@router.post("/payments/topups/{topup_id}/reject", response_class=HTMLResponse)
async def reject_topup_action(
    topup_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    billing: BillingService = Depends(get_billing),
) -> HTMLResponse:
    form = await parse_form_body(request)
    admin_note = (form.get("admin_note") or "").strip() or "Rejected via Web Dashboard"
    topup_status = form.get("topup_status") or "pending"
    tx_type = form.get("tx_type") or "all"
    q = form.get("q") or ""

    result = await billing.reject_topup(
        topup_id,
        admin_note=admin_note,
        actor=admin.actor,
        source="web",
    )
    if not result:
        flash = {
            "kind": "error",
            "text": f"Top-up #{topup_id} was already processed or not found.",
        }
    else:
        tg_note = " (Telegram notified)" if result.get("notified") else ""
        flash = {
            "kind": "warning",
            "text": (
                f"Rejected Top-up #{topup_id} ({result['amount_mmk']:,} MMK) for "
                f"{result['display_name']}{tg_note}."
            ),
        }

    state = await _load_payments_state(
        db, topup_status=topup_status, tx_type=tx_type, q=q
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/payments_content.html", context=state
    )


@router.get("/api/receipts/{file_id}")
async def proxy_telegram_receipt(
    file_id: str,
    _admin: AdminContext = Depends(verify_admin),
    notifier: TelegramNotifier = Depends(get_notifier),
) -> Response:
    """Proxy Telegram receipt image bytes to authenticated admins without exposing BOT_TOKEN."""
    fetched = await notifier.fetch_file_bytes(file_id)
    if not fetched:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Receipt image unavailable",
        )
    raw, content_type = fetched
    return Response(
        content=raw,
        media_type=content_type,
        headers={"Cache-Control": "private, max-age=300"},
    )
