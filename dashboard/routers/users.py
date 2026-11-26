"""Users and Wallets management routes for the Web Admin Dashboard."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from dashboard.deps import (
    DEFAULT_PER_PAGE,
    AdminContext,
    base_template_context,
    generate_csrf_token,
    get_db,
    get_notifier,
    get_provisioning,
    paginate_items,
    parse_form_body,
    parse_pagination,
    templates,
    verify_admin,
    verify_csrf,
)
from database.db import Database
from services.provisioning import ProvisioningService, format_mmt
from services.telegram_notify import TelegramNotifier

router = APIRouter(tags=["users"])


async def _load_users_state(
    db: Database,
    source: str = "all",
    q: str = "",
    page: Any = 1,
    per_page: Any = DEFAULT_PER_PAGE,
) -> dict[str, Any]:
    if not Path(db.db_path).exists():
        _, pagination = paginate_items(
            [],
            page=page,
            per_page=per_page,
            base_url="/partials/users",
            hx_target="#users-root",
            extra_params={"source": source, "q": q},
        )
        return {
            "source": source,
            "q": q,
            "page": pagination["page"],
            "per_page": pagination["per_page"],
            "pagination": pagination,
            "users": [],
            "plans": [],
            "totals": {"all": 0, "telegram": 0, "offline": 0, "wallet_sum": 0},
        }

    filtered_users = await db.list_users_with_key_counts(keyword=q, source=source, limit=1000)
    all_users = await db.list_users_with_key_counts(limit=1000)
    plans = await db.get_active_plans()
    page_users, pagination = paginate_items(
        filtered_users,
        page=page,
        per_page=per_page,
        base_url="/partials/users",
        hx_target="#users-root",
        extra_params={"source": source, "q": q},
    )
    totals = {
        "all": len(all_users),
        "telegram": sum(1 for u in all_users if u["source"] == "telegram"),
        "offline": sum(1 for u in all_users if u["source"] == "offline"),
        "wallet_sum": sum(int(u["balance"] or 0) for u in all_users),
    }
    return {
        "source": source,
        "q": q,
        "page": pagination["page"],
        "per_page": pagination["per_page"],
        "pagination": pagination,
        "users": page_users,
        "plans": plans,
        "totals": totals,
    }


@router.get("/users", response_class=HTMLResponse)
async def users_page(
    request: Request,
    source: str = "all",
    q: str = "",
    page: int = 1,
    per_page: int = DEFAULT_PER_PAGE,
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
) -> HTMLResponse:
    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    ctx = await base_template_context(request, admin, active_nav="users", db=db)
    ctx.update(state)
    ctx["flash"] = None
    return templates.TemplateResponse(request=request, name="users.html", context=ctx)


@router.get("/partials/users", response_class=HTMLResponse)
async def users_partial(
    request: Request,
    source: str = "all",
    q: str = "",
    page: int = 1,
    per_page: int = DEFAULT_PER_PAGE,
    admin: AdminContext = Depends(verify_admin),
    db: Database = Depends(get_db),
) -> HTMLResponse:
    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = None
    return templates.TemplateResponse(
        request=request, name="partials/users_content.html", context=state
    )


@router.post("/users/offline", response_class=HTMLResponse)
async def create_offline_user_action(
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    display_name = (form.get("display_name") or "").strip()[:60]
    key_label = (form.get("key_label") or display_name).strip()[:40]
    mode = (form.get("provision_mode") or "none").strip()
    plan_id_raw = (form.get("plan_id") or "").strip()
    vip_gb_raw = (form.get("vip_gb") or "").strip()
    vip_days_raw = (form.get("vip_days") or "").strip()
    source = form.get("source") or "all"
    q = form.get("q") or ""
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    flash: dict[str, str]
    if not display_name:
        flash = {"kind": "error", "text": "Display name is required."}
    else:
        user = await db.create_offline_user(display_name=display_name)
        try:
            if mode == "plan" and plan_id_raw.isdigit():
                plan = await db.get_plan_by_id(int(plan_id_raw))
                if not plan:
                    raise ValueError("Selected plan not found.")
                sub = await prov.create_new_subscription(
                    user_id=user["id"],
                    plan=plan,
                    key_label=key_label or display_name,
                    payment_mode="offline",
                    performed_by=f"web:{admin.actor}",
                )
                link = prov.get_delivery_link(sub)
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action="offline_user_create_with_key",
                    target_type="user",
                    target_id=user["id"],
                    details=f"Created offline user '{display_name}' + key '{sub['key_label']}' ({plan['name']})",
                )
                flash = {
                    "kind": "success",
                    "text": f"Created offline user '{display_name}' with key '{sub['key_label']}'.",
                    "copy_link": link,
                }
            elif mode == "vip":
                data_gb = float(vip_gb_raw or "0")
                duration_days = int(vip_days_raw or "0")
                if data_gb <= 0 or duration_days <= 0:
                    raise ValueError("VIP GB and duration days must be greater than zero.")
                sub = await prov.create_vip_free_subscription(
                    user_id=user["id"],
                    data_gb=data_gb,
                    duration_days=duration_days,
                    key_label=key_label or display_name,
                    performed_by=f"web:{admin.actor}",
                )
                link = prov.get_delivery_link(sub)
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action="offline_user_create_vip",
                    target_type="user",
                    target_id=user["id"],
                    details=f"Created offline VIP user '{display_name}' + key '{sub['key_label']}' ({data_gb:g}GB / {duration_days}d)",
                )
                flash = {
                    "kind": "success",
                    "text": f"Created offline VIP user '{display_name}' ({data_gb:g}GB / {duration_days}d).",
                    "copy_link": link,
                }
            else:
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action="offline_user_create",
                    target_type="user",
                    target_id=user["id"],
                    details=f"Created offline user '{display_name}' (no initial key)",
                )
                flash = {
                    "kind": "success",
                    "text": f"Created offline user '{display_name}' (#{user['id']}).",
                }
        except Exception as exc:
            await db.delete_offline_user_if_empty(user["id"])
            flash = {
                "kind": "error",
                "text": f"Failed to provision offline user '{display_name}': {exc}",
            }

    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/users_content.html", context=state
    )


@router.post("/users/{user_id}/rename", response_class=HTMLResponse)
async def rename_user_action(
    user_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
) -> HTMLResponse:
    form = await parse_form_body(request)
    new_name = (form.get("display_name") or "").strip()[:60]
    source = form.get("source") or "all"
    q = form.get("q") or ""
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    user = await db.get_user_by_id(user_id)
    if not user:
        flash = {"kind": "error", "text": f"User #{user_id} not found."}
    elif not new_name:
        flash = {"kind": "error", "text": "Display name cannot be empty."}
    else:
        old_name = user["display_name"]
        await db.update_user_display_name(user_id, new_name)
        await db.record_audit_log(
            actor=admin.actor,
            source="web",
            action="user_rename",
            target_type="user",
            target_id=user_id,
            details=f"Renamed user #{user_id}: '{old_name}' -> '{new_name}'",
        )
        flash = {"kind": "success", "text": f"Renamed '{old_name}' to '{new_name}'."}

    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/users_content.html", context=state
    )


@router.post("/users/{user_id}/wallet", response_class=HTMLResponse)
async def adjust_wallet_action(
    user_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    notifier: TelegramNotifier = Depends(get_notifier),
) -> HTMLResponse:
    form = await parse_form_body(request)
    raw_amount = (form.get("amount_mmk") or "").replace(",", "").strip()
    note = (form.get("description") or "").strip() or f"Manual adjust via Web ({admin.actor})"
    notify_user = form.get("notify_user") == "1"
    source = form.get("source") or "all"
    q = form.get("q") or ""
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    user = await db.get_user_by_id(user_id)
    flash: dict[str, str]
    if not user:
        flash = {"kind": "error", "text": f"User #{user_id} not found."}
    else:
        try:
            amount = int(raw_amount)
            if amount == 0:
                raise ValueError("Adjustment amount cannot be zero.")
            new_bal = await db.adjust_balance(
                user_id=user_id,
                amount_mmk=amount,
                tx_type="admin_adjust",
                description=note,
            )
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="wallet_adjust",
                target_type="user",
                target_id=user_id,
                details=f"Adjusted {user['display_name']} wallet {amount:+,} MMK (new balance: {new_bal:,} MMK) | {note}",
            )
            notified = False
            if notify_user and user.get("telegram_id"):
                notified = await notifier.send_message(
                    user["telegram_id"],
                    (
                        "💳 <b>Wallet လက်ကျန်ငွေ ပြင်ဆင်ပြီးပါပြီ</b>\n"
                        f"💰 ပမာဏ: <b>{amount:+,} MMK</b>\n"
                        f"🏦 လက်ကျန်ငွေအသစ်: <b>{new_bal:,} MMK</b>\n"
                        f"📝 မှတ်ချက်: {html.escape(note)}"
                    ),
                )
            tg_tag = " (Telegram notified)" if notified else ""
            flash = {
                "kind": "success",
                "text": (
                    f"Adjusted {user['display_name']} wallet by {amount:+,} MMK "
                    f"(New balance: {new_bal:,} MMK){tg_tag}."
                ),
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Wallet adjustment failed: {exc}"}

    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/users_content.html", context=state
    )


@router.post("/users/{user_id}/delete", response_class=HTMLResponse)
async def delete_offline_user_action(
    user_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
) -> HTMLResponse:
    form = await parse_form_body(request)
    source = form.get("source") or "all"
    q = form.get("q") or ""
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    user = await db.get_user_by_id(user_id)
    if not user:
        flash = {"kind": "error", "text": f"User #{user_id} not found."}
    elif user["source"] != "offline":
        flash = {
            "kind": "error",
            "text": "Only offline users can be deleted from the dashboard.",
        }
    else:
        try:
            await prov.delete_offline_user(user_id)
            await db.record_audit_log(
                actor=admin.actor,
                source="web",
                action="offline_user_delete",
                target_type="user",
                target_id=user_id,
                details=f"Deleted offline user '{user['display_name']}' (#{user_id}) and revoked any owned keys",
            )
            flash = {
                "kind": "warning",
                "text": f"Deleted offline user '{user['display_name']}' (#{user_id}).",
            }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Delete failed: {exc}"}

    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/users_content.html", context=state
    )


@router.post("/users/{user_id}/keys", response_class=HTMLResponse)
async def issue_user_key_action(
    user_id: int,
    request: Request,
    admin: AdminContext = Depends(verify_csrf),
    db: Database = Depends(get_db),
    prov: ProvisioningService = Depends(get_provisioning),
    notifier: TelegramNotifier = Depends(get_notifier),
) -> HTMLResponse:
    """Issue a new Paid (Offline/Wallet) or VIP Free key directly from the Users page."""
    form = await parse_form_body(request)
    key_label = (form.get("key_label") or "").strip()[:40]
    mode = (form.get("key_mode") or "offline_plan").strip()
    plan_id_raw = (form.get("plan_id") or "").strip()
    vip_gb_raw = (form.get("vip_gb") or "").strip()
    vip_days_raw = (form.get("vip_days") or "").strip()
    notify_user = form.get("notify_user") == "1"
    source = form.get("source") or "all"
    q = form.get("q") or ""
    page, per_page = parse_pagination(form.get("page"), form.get("per_page"))

    user = await db.get_user_by_id(user_id)
    flash: dict[str, str]
    if not user:
        flash = {"kind": "error", "text": f"User #{user_id} not found."}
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
                ssconf_link = prov.build_dynamic_url(sub.get("dynamic_slug"), sub.get("key_label")) or ""
                raw_link = sub.get("access_url") or ""
                delivery_link = prov.get_delivery_link(sub)
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action="key_create_vip",
                    target_type="subscription",
                    target_id=sub["id"],
                    details=f"Issued VIP key '{sub['key_label']}' ({data_gb:g}GB / {duration_days}d) for {user['display_name']}",
                )
                notified = False
                if notify_user and user.get("telegram_id"):
                    notified = await notifier.send_message(
                        user["telegram_id"],
                        (
                            "🎁 <b>VIP VPN Key အသစ် ပေးလိုက်ပါပြီ!</b>\n"
                            f"🏷 Key: <b>{html.escape(sub['key_label'])}</b>\n"
                            f"📊 Data: <b>{data_gb:g} GB</b> | ⏳ <b>{duration_days} ရက်</b>\n"
                            f"🔗 <code>{html.escape(delivery_link)}</code>"
                        ),
                    )
                tg_tag = " (Telegram notified)" if notified else ""
                flash = {
                    "kind": "success",
                    "text": f"Issued VIP key '{sub['key_label']}' ({data_gb:g}GB / {duration_days}d) for {user['display_name']}{tg_tag}.",
                    "copy_ssconf": ssconf_link,
                    "copy_raw": raw_link,
                }
            else:
                plan = await db.get_plan_by_id(int(plan_id_raw)) if plan_id_raw.isdigit() else None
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
                ssconf_link = prov.build_dynamic_url(sub.get("dynamic_slug"), sub.get("key_label")) or ""
                raw_link = sub.get("access_url") or ""
                delivery_link = prov.get_delivery_link(sub)
                await db.record_audit_log(
                    actor=admin.actor,
                    source="web",
                    action=f"key_create_{payment_mode}",
                    target_type="subscription",
                    target_id=sub["id"],
                    details=f"Created key '{sub['key_label']}' ({plan['name']}, {payment_mode}) for {user['display_name']}",
                )
                notified = False
                if notify_user and user.get("telegram_id"):
                    notified = await notifier.send_message(
                        user["telegram_id"],
                        (
                            "✅ <b>VPN Key အသစ် ပြုလုပ်ပြီးပါပြီ!</b>\n"
                            f"🏷 Key: <b>{html.escape(sub['key_label'])}</b>\n"
                            f"📦 Plan: <b>{html.escape(plan['name'])}</b>\n"
                            f"📅 သက်တမ်းကုန်: <b>{format_mmt(sub['expires_at'])}</b>\n"
                            f"🔗 <code>{html.escape(delivery_link)}</code>"
                        ),
                    )
                tg_tag = " (Telegram notified)" if notified else ""
                flash = {
                    "kind": "success",
                    "text": f"Issued key '{sub['key_label']}' ({plan['name']}, {payment_mode}) for {user['display_name']}{tg_tag}.",
                    "copy_ssconf": ssconf_link,
                    "copy_raw": raw_link,
                }
        except Exception as exc:
            flash = {"kind": "error", "text": f"Failed to issue key: {exc}"}

    state = await _load_users_state(db, source=source, q=q, page=page, per_page=per_page)
    state["csrf_token"] = generate_csrf_token(admin.actor)
    state["flash"] = flash
    return templates.TemplateResponse(
        request=request, name="partials/users_content.html", context=state
    )
