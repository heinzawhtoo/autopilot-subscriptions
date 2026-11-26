"""VPN Keys management routes: live usage, sorting, create/VIP, renew, suspend/resume, revoke, rename, CF sync."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from dashboard.deps import (
    DEFAULT_PER_PAGE,
    AdminContext,
    base_template_context,
    generate_csrf_token,
    get_cf_sync,
    get_db,
    get_notifier,
    get_outline,
    get_provisioning,
    paginate_items,
    parse_form_body,
    parse_pagination,
    templates,
    verify_admin,
    verify_csrf,
)
from dashboard.metrics import fetch_outline_live_metrics
from database.db import Database, parse_utc
from services.cloudflare_sync import CloudflareSyncService
from services.outline_api import OutlineClient
from services.provisioning import ProvisioningService, format_mmt
from services.telegram_notify import TelegramNotifier

router = APIRouter(tags=["keys"])

VALID_SORTS = {
    "expiry_asc",
    "expiry_desc",
    "usage_desc",
    "usage_asc",
    "name_asc",
    "name_desc",
}


def _sort_keys_list(items: list[dict[str, Any]], sort_by: str) -> list[dict[str, Any]]:
    if sort_by == "usage_desc":
        return sorted(items, key=lambda x: (-x["used_gb"], x["key_label"].lower()))
    if sort_by == "usage_asc":
        return sorted(items, key=lambda x: (x["used_gb"], x["key_label"].lower()))
    if sort_by == "expiry_desc":
        return sorted(items, key=lambda x: x["expires_at"], reverse=True)
    if sort_by == "name_asc":
        return sorted(items, key=lambda x: (x["key_label"].lower(), x["display_name"].lower()))
    if sort_by == "name_desc":
        return sorted(items, key=lambda x: (x["key_label"].lower(), x["display_name"].lower()), reverse=True)
    # Default: expiry_asc (active soonest-expiring first)
    status_rank = {"active": 0, "expired": 1, "suspended": 2}
    return sorted(items, key=lambda x: (status_rank.get(x["status"], 9), x["expires_at"]))


async def _load_keys_state(
    db: Database,
    prov: ProvisioningService,
    status_filter: str = "all",
    q: str = "",
    user_id: int | None = None,
    sort_by: str = "expiry_asc",
    page: Any = 1,
    per_page: Any = DEFAULT_PER_PAGE,
) -> dict[str, Any]:
    sort_key = sort_by if sort_by in VALID_SORTS else "expiry_asc"
    extra_params = {
        "status_filter": status_filter,
        "q": q,
        "user_id": user_id,
        "sort_by": sort_key,
    }
    if not Path(db.db_path).exists():
        _, pagination = paginate_items(
            [],
            page=page,
            per_page=per_page,
            base_url="/partials/keys",
            hx_target="#keys-root",
            extra_params=extra_params,
        )
        return {
            "status_filter": status_filter,
            "q": q,
            "user_id": user_id,
            "focused_user": None,
            "sort_by": sort_key,
            "page": pagination["page"],
            "per_page": pagination["per_page"],
            "pagination": pagination,
            "keys": [],
            "users": [],
            "plans": [],
            "outline_online": False,
            "counts": {"all": 0, "active": 0, "expired": 0, "suspended": 0},
        }

    outline = await fetch_outline_live_metrics()
    metrics_map = outline.get("metrics") or {}
    subs = await db.list_subscriptions_filtered(
        keyword=q, status_filter=status_filter, user_id=user_id, limit=1000
    )
    all_subs = await db.list_subscriptions_filtered(limit=1000)
    users = await db.list_users_with_key_counts(limit=500)
    focused_user = await db.get_user_by_id(user_id) if user_id is not None else None
    plans = await db.get_active_plans()
    now_utc = datetime.now(timezone.utc)

    enriched: list[dict[str, Any]] = []
    for sub in subs:
        raw_bytes = int(metrics_map.get(str(sub["outline_key_id"]), 0))
        baseline = int(sub.get("usage_baseline_bytes") or 0)
        used_gb = round(max(0, raw_bytes - baseline) / (1024 ** 3), 2)
        limit_gb = float(sub.get("data_limit_gb") or 1.0)
        pct = round(min(100.0, (used_gb / limit_gb) * 100.0), 1)
        exp_dt = parse_utc(sub["expires_at"])
        days_left = (exp_dt - now_utc).days

        item = dict(sub)
        item["used_gb"] = used_gb
        item["limit_gb_display"] = int(limit_gb) if limit_gb.is_integer() else limit_gb
        item["usage_pct"] = pct
        item["days_left"] = days_left
        item["ssconf_link"] = (
            prov.build_dynamic_url(sub.get("dynamic_slug"), sub.get("key_label")) or ""
        )
        item["raw_link"] = sub.get("access_url") or ""
        item["delivery_link"] = prov.get_delivery_link(sub)
        enriched.append(item)

    enriched = _sort_keys_list(enriched, sort_key)
    page_keys, pagination = paginate_items(
        enriched,
        page=page,
        per_page=per_page,
        base_url="/partials/keys",
        hx_target="#keys-root",
        extra_params=extra_params,
    )

    counts = {
        "all": len(all_subs),
        "active": sum(1 for s in all_subs if s["status"] == "active"),
        "expired": sum(1 for s in all_subs if s["status"] == "expired"),
        "suspended": sum(1 for s in all_subs if s["status"] == "suspended"),
    }
    return {
        "status_filter": status_filter,
        "q": q,
        "user_id": user_id,
        "focused_user": focused_user,
        "sort_by": sort_key,
        "page": pagination["page"],
        "per_page": pagination["per_page"],
        "pagination": pagination,
        "keys": page_keys,
        "users": users,
        "plans": plans,
        "outline_online": bool(outline.get("online")),
        "counts": counts,
    }


def _parse_optional_int(raw: str | None) -> int | None:
    clean = (raw or "").strip()
    return int(clean) if clean.isdigit() else None


@router.get("/keys", response_class=HTMLResponse)
async def keys_page(
    request: Request,
    status_filter: str = "all",
    q: str = "",
    user_id: int | None = None,
    sort_by: str = "expiry_asc",
    page: int = 1,
    per_page: int = DEFAULT_PER_PAGE,
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=user_id,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    ctx = await base_template_context(request, admin, active_nav="keys", db=db)
    ctx.update(state)
    ctx["flash"] = None
    return templates.TemplateResponse(request=request, name="keys.html", context=ctx)


@router.get("/partials/keys", response_class=HTMLResponse)
async def keys_partial(
    request: Request,
    status_filter: str = "all",
    q: str = "",
    user_id: int | None = None,
    sort_by: str = "expiry_asc",
    page: int = 1,
    per_page: int = DEFAULT_PER_PAGE,
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=user_id,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = None
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/create", response_class=HTMLResponse)
async def create_key_action(
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
    notifier: TelegramNotifier = Depends(get_notifier),
) -> HTMLResponse:
    form = await parse_form_body(request)
    target_uid = _parse_optional_int(form.get("target_user_id"))
    key_label = (form.get("key_label") or "").strip()[:40]
    mode = (form.get("key_mode") or "offline_plan").strip()
    plan_id = _parse_optional_int(form.get("plan_id"))
    vip_gb_raw = (form.get("vip_gb") or "").strip()
    vip_days_raw = (form.get("vip_days") or "").strip()
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    flash: dict[str, str]
    user = await db.get_user_by_id(target_uid) if target_uid else None
    if not user:
        flash = {"kind": "error", "text": "Please select a valid user."}
    else:
        label = key_label or user["display_name"]
        try:
            if mode == "vip":
                data_gb = float(vip_gb_raw or "0")
                duration_days = int(vip_days_raw or "0")
                if data_gb <= 0 or duration_days <= 0:
                    raise ValueError("VIP GB and duration days must be > 0.")
                sub = await prov.create_vip_free_subscription(
                    user_id=user["id"],
                    data_gb=data_gb,
                    duration_days=duration_days,
                    key_label=label,
                    performed_by=f"web:{admin.actor}",
                )
                link = prov.get_delivery_link(sub)
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action="key_create_vip",
                    target_type="subscription",
                    target_id=sub["id"],
                    details=f"Issued VIP key '{sub['key_label']}' ({data_gb:g}GB / {duration_days}d) for {user['display_name']}",
                )
                if user.get("telegram_id"):
                    await notifier.send_message(
                        user["telegram_id"],
                        (
                            "🎁 <b>VIP VPN Key အသစ် ပေးလိုက်ပါပြီ!</b>\n"
                            f"🏷 Key: <b>{html.escape(sub['key_label'])}</b>\n"
                            f"📊 Data: <b>{data_gb:g} GB</b> | ⏳ <b>{duration_days} ရက်</b>\n"
                            f"🔗 <code>{html.escape(link)}</code>"
                        ),
                    )
                flash = {
                    "kind": "success",
                    "text": f"Issued VIP key '{sub['key_label']}' for {user['display_name']}.",
                    "copy_link": link,
                }
            else:
                plan = await db.get_plan_by_id(plan_id) if plan_id else None
                if not plan:
                    raise ValueError("Please select a valid plan.")
                payment_mode = "wallet" if mode == "wallet_plan" else "offline"
                sub = await prov.create_new_subscription(
                    user_id=user["id"],
                    plan=plan,
                    key_label=label,
                    payment_mode=payment_mode,
                    performed_by=f"web:{admin.actor}",
                )
                link = prov.get_delivery_link(sub)
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action=f"key_create_{payment_mode}",
                    target_type="subscription",
                    target_id=sub["id"],
                    details=f"Created key '{sub['key_label']}' ({plan['name']}, {payment_mode}) for {user['display_name']}",
                )
                if user.get("telegram_id"):
                    await notifier.send_message(
                        user["telegram_id"],
                        (
                            "✅ <b>VPN Key အသစ် ပြုလုပ်ပြီးပါပြီ!</b>\n"
                            f"🏷 Key: <b>{html.escape(sub['key_label'])}</b>\n"
                            f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
                            f"📅 သက်တမ်းကုန်: <b>{format_mmt(sub['expires_at'])}</b>\n"
                            f"🔗 <code>{html.escape(link)}</code>"
                        ),
                    )
                flash = {
                    "kind": "success",
                    "text": f"Created key '{sub['key_label']}' ({plan['name']}) for {user['display_name']}.",
                    "copy_link": link,
                }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Failed to create key: {exc}"}

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/{sub_id}/renew", response_class=HTMLResponse)
async def renew_key_action(
    sub_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
    notifier: TelegramNotifier = Depends(get_notifier),
) -> HTMLResponse:
    form = await parse_form_body(request)
    plan_id = _parse_optional_int(form.get("plan_id"))
    raw_mode = (form.get("payment_mode") or "offline").strip()
    payment_mode = raw_mode if raw_mode in ("offline", "wallet", "vip") else "offline"
    vip_gb_raw = (form.get("vip_gb") or "").strip()
    vip_days_raw = (form.get("vip_days") or "").strip()
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        flash = {"kind": "error", "text": f"Key #{sub_id} not found."}
    elif payment_mode == "vip":
        try:
            data_gb = float(vip_gb_raw or "0")
            duration_days = int(vip_days_raw or "0")
            if data_gb <= 0 or duration_days <= 0:
                raise ValueError("VIP GB and duration days must be > 0.")
            updated = await prov.renew_vip_free_subscription(
                sub_id=sub_id,
                data_gb=data_gb,
                duration_days=duration_days,
                performed_by=f"web:{admin.actor}",
            )
            user = await db.get_user_by_id(updated["user_id"])
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="key_renew_vip",
                target_type="subscription",
                target_id=sub_id,
                details=f"VIP-renewed '{updated['key_label']}' ({data_gb:g}GB / {duration_days}d); expires {updated['expires_at']}",
            )
            if user and user.get("telegram_id"):
                await notifier.send_message(
                    user["telegram_id"],
                    (
                        "🎁 <b>VIP VPN Key သက်တမ်းတိုးပေးလိုက်ပါပြီ!</b>\n"
                        f"🏷 Key: <b>{html.escape(updated['key_label'])}</b>\n"
                        f"📊 Data: <b>{data_gb:g} GB</b> | ⏳ <b>+{duration_days} ရက်</b>\n"
                        f"📅 သက်တမ်းကုန်အသစ်: <b>{format_mmt(updated['expires_at'])}</b>"
                    ),
                )
            flash = {
                "kind": "success",
                "text": f"VIP-renewed '{updated['key_label']}' ({data_gb:g}GB / +{duration_days}d).",
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"VIP renew failed: {exc}"}
    else:
        plan = await db.get_plan_by_id(plan_id) if plan_id else None
        if not plan:
            flash = {"kind": "error", "text": "Please select a valid plan to renew."}
        else:
            try:
                updated = await prov.renew_subscription(
                    sub_id=sub_id,
                    plan=plan,
                    payment_mode=payment_mode,
                    performed_by=f"web:{admin.actor}",
                )
                user = await db.get_user_by_id(updated["user_id"])
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action=f"key_renew_{payment_mode}",
                    target_type="subscription",
                    target_id=sub_id,
                    details=f"Renewed '{updated['key_label']}' with {plan['name']} ({payment_mode}); expires {updated['expires_at']}",
                )
                if user and user.get("telegram_id"):
                    await notifier.send_message(
                        user["telegram_id"],
                        (
                            "✅ <b>VPN Key သက်တမ်းတိုးပြီးပါပြီ!</b>\n"
                            f"🏷 Key: <b>{html.escape(updated['key_label'])}</b>\n"
                            f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
                            f"📅 သက်တမ်းကုန်အသစ်: <b>{format_mmt(updated['expires_at'])}</b>"
                        ),
                    )
                flash = {
                    "kind": "success",
                    "text": f"Renewed '{updated['key_label']}' ({plan['name']}, {payment_mode}).",
                }
            except Exception as exc:
                flash = {"kind": "error", "text": f"Renew failed: {exc}"}

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/{sub_id}/suspend", response_class=HTMLResponse)
async def suspend_key_action(
    sub_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        flash = {"kind": "error", "text": f"Key #{sub_id} not found."}
    else:
        try:
            await prov.suspend_subscription(sub)
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="key_suspend",
                target_type="subscription",
                target_id=sub_id,
                details=f"Suspended key '{sub['key_label']}' (#{sub_id})",
            )
            flash = {
                "kind": "warning",
                "text": f"Suspended key '{sub['key_label']}' (0-byte limit + CF synced).",
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Suspend failed: {exc}"}

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/{sub_id}/resume", response_class=HTMLResponse)
async def resume_key_action(
    sub_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        flash = {"kind": "error", "text": f"Key #{sub_id} not found."}
    else:
        try:
            await prov.resume_subscription(sub)
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="key_resume",
                target_type="subscription",
                target_id=sub_id,
                details=f"Resumed key '{sub['key_label']}' (#{sub_id})",
            )
            flash = {
                "kind": "success",
                "text": f"Resumed key '{sub['key_label']}' (quota restored + CF synced).",
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Resume failed: {exc}"}

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/{sub_id}/revoke", response_class=HTMLResponse)
async def revoke_key_action(
    sub_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        flash = {"kind": "error", "text": f"Key #{sub_id} not found."}
    else:
        try:
            await prov.revoke_subscription(sub, delete_record=True)
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="key_revoke",
                target_type="subscription",
                target_id=sub_id,
                details=f"Revoked and deleted key '{sub['key_label']}' (Outline ID {sub['outline_key_id']})",
            )
            flash = {
                "kind": "warning",
                "text": f"Revoked key '{sub['key_label']}' from Outline & DB (+ CF synced).",
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Revoke failed: {exc}"}

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/{sub_id}/rename", response_class=HTMLResponse)
async def rename_key_action(
    sub_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    outline: OutlineClient = Depends(get_outline),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    new_label = (form.get("key_label") or "").strip()[:40]
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    sub = await db.get_subscription_by_id(sub_id)
    if not sub:
        flash = {"kind": "error", "text": f"Key #{sub_id} not found."}
    elif not new_label:
        flash = {"kind": "error", "text": "Key label cannot be empty."}
    else:
        old_label = sub["key_label"]
        try:
            await db.update_subscription(sub_id, key_label=new_label)
            try:
                await outline.rename_key(
                    str(sub["outline_key_id"]), f"{new_label} (U#{sub['user_id']})"
                )
            except Exception:
                pass
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="key_rename",
                target_type="subscription",
                target_id=sub_id,
                details=f"Renamed key #{sub_id}: '{old_label}' -> '{new_label}'",
            )
            flash = {
                "kind": "success",
                "text": f"Renamed key '{old_label}' to '{new_label}'.",
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Rename failed: {exc}"}

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid,
        sort_by=sort_by, page=page, per_page=per_page,
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )


@router.post("/keys/sync-cf", response_class=HTMLResponse)
async def sync_cloudflare_action(
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    cf_sync: CloudflareSyncService = Depends(get_cf_sync),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    status_filter = form.get("status_filter") or "all"
    q = form.get("q") or ""
    filter_uid = _parse_optional_int(form.get("user_id"))
    sort_by = form.get("sort_by") or "expiry_asc"

    ok, msg = await cf_sync.sync_all()
    await db.record_audit_log(
        actor=admin.actor,
        source="web",
        action="cloudflare_sync",
        target_type="system",
        target_id="demo-keys",
        details=f"{'OK' if ok else 'FAIL'}: {msg}",
    )
    flash = {
        "kind": "success" if ok else "error",
        "text": f"Cloudflare Sync: {msg}",
    }

    state = await _load_keys_state(
        db, prov, status_filter=status_filter, q=q, user_id=filter_uid, sort_by=sort_by
    )
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/keys_content.html", context=state
    )
