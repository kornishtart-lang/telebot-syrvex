"""
modules/admin/handlers/admin_database.py — [Phase E / PLAN_V3 §Step E.1–E.2]
"🗄 قاعدة البيانات / Database" admin-panel section.

Four views (PLAN_V3 Appendix D):
  Status · Backups · Maintenance · Migrations

Actions executed from inside Telegram (everything else is host-side BY
DESIGN — the panel text carries the exact host command):
  * Backup now   → writes /backup_cmds/trigger_backup + polls the sidecar ack
  * Download     → sends the ENCRYPTED .gpg artifact (≤ 50 MB) to the chat
  * VACUUM       → advisory-locked, autocommit, double-confirmed
  * Stuck orders → preview count → explicit confirm → one transaction

Conventions (R-E1): mirrors admin_stats.py / admin_audit.py — Router +
F.data callbacks, in-handler permission re-check on top of AdminMiddleware
(PREFIX_PERMISSION_MAP: 'admin_db_' → manage_settings), get_text i18n keys
admin.db.* (ar/en parity), InlineKeyboardBuilder menus, HTML rendering,
"message is not modified" tolerance, audit rows written by the service
layer (services/db_admin_service.py — the handler holds NO raw SQL).

R-E2: admin-only — the middleware rejects non-privileged roles with the
standard message; the handler re-checks like every sibling module.
R-E4 (amended by ADR-0019, v4 Phase D): NO migration execution / NO data
deletion in-bot — those stay host-side. In-bot RESTORE is now permitted
EXCLUSIVELY via the guarded sidecar protocol (request → pause-handshake →
safety backup → verified restore → sanity → auto-rollback), SUPER_ADMIN +
typed YYYYMMDD confirmation; the bot never executes SQL, never decrypts,
never touches GPG material, never gets the docker socket. See the Restore
view (`db_restore_*` handlers + `db_admin_service.request_restore_*`) and
`docs/adr/0019-guarded-inbot-restore.md` for the full protocol. Plain
callback buttons can never launch a restore — only the typed code can.
R-E5: the bot never writes backups — only the tiny trigger protocol file
(and, for restore, the `restore_cmd`/`paused_ack`/`verify_cmd` files on
the same `backup_cmds` volume — data-only JSON, never executed).
R-E6: no secrets in any message (names/sizes/hashes only).
"""
from __future__ import annotations

import asyncio
import logging
from html import escape
from typing import Any, Dict, List

from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import FSInputFile, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config.settings import CUSTOMER_LABEL, DEPLOYMENT_ID, StoreMode
from database.models import User
from services.db_admin_service import (
    BACKUP_DOWNLOAD_LIMIT_BYTES,
    RESTORE_RATE_LIMIT_MINUTES,
    STUCK_ORDER_DAYS,
    db_admin_service,
    humanize_bytes,
)
from services.permission_service import permission_service
from services.settings_service import settings_service
from utils.translations import get_text, get_user_language

router = Router()
logger = logging.getLogger(__name__)

# Panel permission — same gate as the admin settings section (SUPER_ADMIN
# only today): the DB panel is the most privileged surface in the bot
# (backup trigger, VACUUM, order cancellation). Enforced by AdminMiddleware
# via PREFIX_PERMISSION_MAP['admin_db_'] and re-checked in every handler.
_PANEL_PERMISSION = "manage_settings"

_INDICATOR_EMOJI = {"green": "🟢", "yellow": "🟡", "red": "🔴"}


# ════════════════════════════════════════════════════════════════════════════
# Keyboard builders (exposed for tests — house style: built inline in
# siblings; kept module-level here so the wiring test can walk every
# callback the panel can ever emit).
# ════════════════════════════════════════════════════════════════════════════

def db_menu_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    """القائمة الفرعية للقسم: الحالة / النسخ / الاستعادة / الصيانة / الهجرات."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_status", lang),
        callback_data="admin_db_status"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_backups", lang),
        callback_data="admin_db_backups"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_restore", lang),
        callback_data="admin_db_restore"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_maintenance", lang),
        callback_data="admin_db_maintenance"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_migrations", lang),
        callback_data="admin_db_migrations"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="admin_db_back"))
    return builder.as_markup()


# [Phase D / ADR-0019] FSM state for the typed-code confirmation step.
# R-D4: the final confirmation requires TYPING the artifact's YYYYMMDD code
# (exact match) — callback buttons alone can NEVER launch a restore.
class RestoreConfirm(StatesGroup):
    waiting_for_code = State()


def _sub_view_keyboard(lang: str, refresh_cb: str) -> types.InlineKeyboardMarkup:
    """زر تحديث + عودة لقسم قاعدة البيانات (مشترك بين الطرق العرضية)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_refresh", lang), callback_data=refresh_cb))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="admin_db_open"))
    return builder.as_markup()


def _confirm_keyboard(lang: str, confirm_cb: str) -> types.InlineKeyboardMarkup:
    """تأكيد/إلغاء — كل إجراء مدمّر يتطلب تأكيداً صريحاً (R-E4)."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_confirm", lang), callback_data=confirm_cb))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="admin_db_back"))
    return builder.as_markup()


def db_backups_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_backup_now", lang),
        callback_data="admin_db_backup_now"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_download", lang),
        callback_data="admin_db_download"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_refresh", lang),
        callback_data="admin_db_backups"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="admin_db_open"))
    return builder.as_markup()


def db_maintenance_keyboard(lang: str) -> types.InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_vacuum", lang),
        callback_data="admin_db_vacuum"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_stuck", lang),
        callback_data="admin_db_stuck"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="admin_db_open"))
    return builder.as_markup()


# ════════════════════════════════════════════════════════════════════════════
# Shared plumbing (sibling style)
# ════════════════════════════════════════════════════════════════════════════

def _denied(callback: types.CallbackQuery, user: User) -> bool:
    """فحص الصلاحية داخل الـ handler — نفس نمط admin_stats/admin_audit."""
    if not permission_service.has_permission(user.role, _PANEL_PERMISSION):
        return True
    return False


async def _edit_or_ack(
    callback: types.CallbackQuery, text: str, lang: str,
    reply_markup: Any = None,
) -> None:
    """edit_text مع تحمّل 'message is not modified' (نمط admin_stats)."""
    try:
        await callback.message.edit_text(
            text, reply_markup=reply_markup, parse_mode="HTML")
    except Exception as e:
        if "message is not modified" in str(e):
            await callback.answer(get_text("adm_data_already_updated", lang))
            return
        raise


async def _safe_view(
    callback: types.CallbackQuery, user: User, render,
) -> None:
    """Renderer guard — أي فشل يُعرض كبطاقة خطأ ودّية، أبداً traceback.

    يقبل render متزامنة (lambda) أو غير متزامنة (استعلامات الخدمة).
    """
    lang = get_user_language(user)
    try:
        outcome = render(lang)
        if asyncio.iscoroutine(outcome):
            outcome = await outcome
        text, markup = outcome
        await _edit_or_ack(callback, text, lang, markup)
        await callback.answer()
    except Exception as e:
        logger.error(f"[admin_db] view error: {e}", exc_info=True)
        try:
            await callback.answer(
                get_text("admin.db.action_error", lang), show_alert=True)
        except Exception:
            pass


# ════════════════════════════════════════════════════════════════════════════
# Section root
# ════════════════════════════════════════════════════════════════════════════

@router.callback_query(F.data == "admin_db_open")
async def db_panel_open(callback: types.CallbackQuery, user: User, **kwargs):
    """فتح قسم قاعدة البيانات — الطرق الأربع."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    await _safe_view(callback, user, lambda lg: (
        get_text("admin.db.panel_title", lg),
        db_menu_keyboard(lg),
    ))


@router.callback_query(F.data == "admin_db_back")
async def db_panel_back(callback: types.CallbackQuery, user: User, **kwargs):
    """العودة للوحة التحكم الرئيسية (نفس عرض admin_panel)."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    from modules.admin.handlers.admin_panel import admin_panel
    await admin_panel(callback, user)


# ════════════════════════════════════════════════════════════════════════════
# View 1 — Status (read-only; كل قسم يتحلّى إلى "—" عند فشله)
# ════════════════════════════════════════════════════════════════════════════

def _render_status(view: Dict[str, Any], lang: str) -> str:
    na = get_text("admin.db.unavailable", lang)
    pg = view.get("pg") or {}
    text = get_text("admin.db.status.title", lang) + "\n\n"

    text += get_text(
        "admin.db.status.pg_version", lang,
        version=escape(str(pg.get("version") or na))) + "\n"
    text += get_text(
        "admin.db.status.uptime", lang,
        uptime=escape(str(pg.get("uptime") or na)),
        started=escape(str(pg.get("started") or na))) + "\n"

    from services.db_admin_service import humanize_bytes
    size = view.get("db_size_bytes")
    text += get_text(
        "admin.db.status.db_size", lang,
        size=humanize_bytes(size)) + "\n\n"

    text += get_text("admin.db.status.top_tables", lang) + "\n"
    tables = view.get("top_tables") or []
    if tables:
        for t in tables[:10]:
            rows = t.get("rows")
            rows_s = str(rows) if rows is not None else na
            text += (
                f"• <code>{escape(str(t.get('name')))}</code> — "
                f"{humanize_bytes(t.get('size_bytes'))} · "
                f"{get_text('admin.db.rows_unit', lang)}: {rows_s}\n")
    else:
        text += f"— {na}\n"

    conn = view.get("connections") or {}
    used, mx = conn.get("used"), conn.get("max")
    conn_s = f"{used}/{mx}" if used is not None and mx is not None else na
    text += "\n" + get_text(
        "admin.db.status.connections", lang, connections=conn_s) + "\n"

    pool = view.get("pool") or {}
    text += get_text(
        "admin.db.status.pool", lang,
        checked_out=pool.get("checked_out", 0),
        pool_size=pool.get("pool_size", 0),
        overflow=pool.get("overflow", 0)) + "\n"

    latency = view.get("ready_latency_ms")
    latency_s = f"{latency:.1f} ms" if latency is not None else na
    text += get_text(
        "admin.db.status.ready_latency", lang, latency=latency_s) + "\n\n"

    migrations = view.get("migrations") or {}
    applied = migrations.get("applied") or []
    pending = migrations.get("pending")
    latest = applied[0]["version"] if applied else None
    pending_s = str(pending) if pending is not None else na
    text += get_text(
        "admin.db.status.migrations", lang,
        latest=escape(str(latest)) if latest else na,
        pending=pending_s) + "\n"

    drift = view.get("drift") or {}
    if drift.get("ok") is True:
        drift_s = get_text("admin.db.status.drift_ok", lang,
                           live=drift.get("live"), expected=drift.get("expected"))
    elif drift.get("ok") is False:
        drift_s = get_text("admin.db.status.drift_bad", lang,
                           live=drift.get("live"), expected=drift.get("expected"))
    else:
        drift_s = na
    text += get_text("admin.db.status.drift", lang, drift=drift_s)

    # [V4 Phase E / §Step E.1] سطر الهوية في تذييل عرض الحالة —
    # هوية النشر (R-E2: بيانات وصفية للعرض فقط، ليست سراً). المعرّف
    # دائماً، والاسم التجاري للعميل عند تعيينه.
    identity_suffix = f" — {escape(CUSTOMER_LABEL)}" if CUSTOMER_LABEL else ""
    text += "\n" + get_text(
        "admin.db.status.identity", lang,
        deployment_id=escape(DEPLOYMENT_ID)) + identity_suffix
    return text


@router.callback_query(F.data == "admin_db_status")
async def db_status_view(callback: types.CallbackQuery, user: User, **kwargs):
    """عرض الحالة: الإصدار/الحجم/الجداول/الاتصالات/الـ pool/الهجرات."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)

    async def render(lang: str):
        view = await db_admin_service.get_status_view()
        return _render_status(view, lang), _sub_view_keyboard(
            lang, "admin_db_status")

    await _safe_view(callback, user, render)


# ════════════════════════════════════════════════════════════════════════════
# View 2 — Backups (state files + Backup now + Download)
# ════════════════════════════════════════════════════════════════════════════

def _render_backups(view: Dict[str, Any], lang: str) -> str:
    na = get_text("admin.db.unavailable", lang)
    from services.db_admin_service import humanize_bytes
    text = get_text("admin.db.backups.title", lang) + "\n\n"

    if view.get("state_missing"):
        text += get_text("admin.db.backups.none", lang) + "\n"
    else:
        indicator = view.get("last_success_indicator")
        emoji = _INDICATOR_EMOJI.get(indicator, "⚪")
        text += get_text(
            "admin.db.backups.last_success", lang,
            indicator=emoji,
            ts=escape(str(view.get("last_success") or na))) + "\n"
        text += get_text(
            "admin.db.backups.last_attempt", lang,
            status=escape(str(view.get("last_status") or na)),
            ts=escape(str(view.get("last_attempt") or na))) + "\n"

        artifact = view.get("artifact")
        sha = view.get("sha256")
        text += get_text(
            "admin.db.backups.artifact", lang,
            artifact=escape(str(artifact)) if artifact else na,
            size=humanize_bytes(view.get("size_bytes")),
            sha=escape(str(sha)[:12]) if sha else na) + "\n"

        tiers = view.get("tier_counts") or {}
        tiers_s = " · ".join(
            f"{k}: {v}" for k, v in tiers.items()) or na
        text += get_text("admin.db.backups.tiers", lang, tiers=tiers_s) + "\n"

    drill_indicator = "🟢" if view.get("drill_indicator") == "green" else "🔴"
    if view.get("drill_missing"):
        drill_line = get_text("admin.db.backups.drill_missing", lang)
    else:
        drill_line = get_text(
            "admin.db.backups.drill", lang,
            indicator=drill_indicator,
            status=escape(str(view.get("drill_status") or na)),
            ts=escape(str(view.get("drill_last_run") or na)))
    text += drill_line + "\n\n"
    return text + get_text("admin.db.backups.host_hint", lang)


@router.callback_query(F.data == "admin_db_backups")
async def db_backups_view(callback: types.CallbackQuery, user: User, **kwargs):
    """عرض النسخ الاحتياطية: آخر نجاح/محاولة + artifact + tiers + drill."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)

    async def render(lang: str):
        view = db_admin_service.get_backups_view()
        return _render_backups(view, lang), db_backups_keyboard(lang)

    await _safe_view(callback, user, render)


@router.callback_query(F.data == "admin_db_backup_now")
async def db_backup_now_confirm_prompt(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """تأكيد إنشاء نسخة يدوية الآن (زر واحد → تأكيد صريح)."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    await _safe_view(callback, user, lambda lg: (
        get_text("admin.db.backup.confirm_text", lg),
        _confirm_keyboard(lg, "admin_db_backup_now_confirm"),
    ))


@router.callback_query(F.data == "admin_db_backup_now_confirm")
async def db_backup_now_execute(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """تنفيذ النسخة اليدوية: trigger → قيد التنفيذ → استطلاع ≤ 90 ث."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    admin_id = callback.from_user.id
    await callback.answer()
    try:
        # بطاقة "قيد التنفيذ…" فوراً — الاستطلاع قد يصل إلى 90 ثانية.
        await _edit_or_ack(
            callback, get_text("admin.db.backup.started", lang), lang)
        result = await db_admin_service.trigger_backup_now(admin_id)
    except Exception as e:
        logger.error(f"[admin_db] backup-now failed: {e}", exc_info=True)
        return await _edit_or_ack(
            callback, get_text("admin.db.backup.trigger_error", lang), lang)

    status = result.get("status")
    if status == "already_queued":
        text = get_text("admin.db.backup.already_queued", lang)
    elif status == "timeout":
        text = get_text("admin.db.backup.timeout", lang)
    elif status == "ok":
        ack = result.get("ack") or {}
        state = result.get("state") or {}
        from services.db_admin_service import humanize_bytes
        text = get_text(
            "admin.db.backup.ok", lang,
            artifact=escape(str(ack.get("artifact") or state.get(
                "last_artifact") or "—")),
            size=humanize_bytes(state.get("last_size_bytes")),
            sha=escape(str(state.get("sha256") or "")[:12] or "—"),
            duration=result.get("duration_s", 0)) + "\n\n" + get_text(
                "admin.db.backups.host_hint", lang)
    else:  # failed / trigger_error / unknown → بطاقة فشل مع سبب إن وُجد
        error = (result.get("error")
                 or (result.get("ack") or {}).get("error")
                 or status)
        text = get_text(
            "admin.db.backup.failed", lang,
            error=escape(str(error))) + "\n\n" + get_text(
                "admin.db.backups.host_hint", lang)
    await _edit_or_ack(callback, text, lang, db_backups_keyboard(lang))


@router.callback_query(F.data == "admin_db_download")
async def db_download_last_backup(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """إرسال آخر نسخة مشفّرة (.gpg فقط) — ≤ 50 MB وإلا رفض مع شرح."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    admin_id = callback.from_user.id
    await callback.answer()
    try:
        info = db_admin_service.get_last_artifact()
    except Exception as e:
        logger.error(f"[admin_db] artifact check failed: {e}", exc_info=True)
        info = {"path": None, "size_bytes": None, "error": "missing"}

    error = info.get("error")
    if error == "too_large":
        from services.db_admin_service import humanize_bytes
        return await _edit_or_ack(
            callback,
            get_text(
                "admin.db.download.too_large", lang,
                size=humanize_bytes(info.get("size_bytes")),
                limit_mb=BACKUP_DOWNLOAD_LIMIT_BYTES // (1024 * 1024),
                path=escape(str(info.get("path")))),
            lang, db_backups_keyboard(lang))
    if error == "missing":
        return await _edit_or_ack(
            callback, get_text("admin.db.download.missing", lang), lang,
            db_backups_keyboard(lang))
    if error:  # invalid / missing_state — أي artifact ليس .gpg يُرفض دائماً
        return await _edit_or_ack(
            callback, get_text("admin.db.download.invalid", lang), lang,
            db_backups_keyboard(lang))

    path = info["path"]
    size = info.get("size_bytes") or 0
    try:
        await callback.message.answer_document(
            FSInputFile(path),
            caption=get_text("admin.db.download.sent", lang))
        await db_admin_service.log_backup_download(
            admin_id, path, size, ok=True)
        await _edit_or_ack(
            callback, get_text("admin.db.download.sent", lang), lang,
            db_backups_keyboard(lang))
    except Exception as e:
        logger.error(f"[admin_db] document send failed: {e}", exc_info=True)
        await db_admin_service.log_backup_download(
            admin_id, path, size, ok=False)
        await _edit_or_ack(
            callback, get_text("admin.db.download.error", lang), lang,
            db_backups_keyboard(lang))


# ════════════════════════════════════════════════════════════════════════════
# View 3 — Maintenance (VACUUM ANALYZE + stuck orders — both confirmed)
# ════════════════════════════════════════════════════════════════════════════

@router.callback_query(F.data == "admin_db_maintenance")
async def db_maintenance_view(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """قائمة الصيانة — العمليات المدمّرة تتطلب تأكيداً مزدوجاً (R-E4)."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    await _safe_view(callback, user, lambda lg: (
        get_text("admin.db.maint.title", lg),
        db_maintenance_keyboard(lg),
    ))


@router.callback_query(F.data == "admin_db_vacuum")
async def db_vacuum_confirm_prompt(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """تأكيد VACUUM ANALYZE (آمن لكنه مؤكد — R-E4)."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    tables = len(db_admin_service.orm_table_names())
    await _safe_view(callback, user, lambda lg: (
        get_text("admin.db.vacuum.confirm_text", lg, tables=tables),
        _confirm_keyboard(lg, "admin_db_vacuum_confirm"),
    ))


@router.callback_query(F.data == "admin_db_vacuum_confirm")
async def db_vacuum_execute(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """تنفيذ VACUUM ANALYZE تحت advisory lock على اتصال autocommit."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    admin_id = callback.from_user.id
    await callback.answer()
    try:
        result = await db_admin_service.run_vacuum_analyze(admin_id)
    except Exception as e:
        logger.error(f"[admin_db] vacuum failed: {e}", exc_info=True)
        result = {"ok": False, "error": "exception"}

    if result.get("ok"):
        def _num(value: Any) -> str:
            return str(value) if value is not None else "—"
        text = get_text(
            "admin.db.vacuum.ok", lang,
            tables=result.get("table_count", 0),
            dead_before=_num(result.get("dead_before")),
            dead_after=_num(result.get("dead_after")),
            duration=result.get("duration_s"))
    elif result.get("error") == "lock_busy":
        text = get_text("admin.db.vacuum.lock_busy", lang)
    elif result.get("error") == "postgres_only":
        text = get_text("admin.db.vacuum.pg_only", lang)
    else:
        text = get_text("admin.db.vacuum.error", lang)
    await _edit_or_ack(callback, text, lang, db_maintenance_keyboard(lang))


@router.callback_query(F.data == "admin_db_stuck")
async def db_stuck_preview(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """معاينة الطلبات العالقة (PENDING/NEW > 30 يوماً) قبل التأكيد."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    try:
        count = await db_admin_service.preview_stuck_orders()
    except Exception as e:
        logger.error(f"[admin_db] stuck preview failed: {e}", exc_info=True)
        count = -1

    if count < 0:
        return await _edit_or_ack(
            callback, get_text("admin.db.stuck.error", lang), lang,
            db_maintenance_keyboard(lang))
    if count == 0:
        return await _edit_or_ack(
            callback, get_text("admin.db.stuck.none", lang), lang,
            db_maintenance_keyboard(lang))
    await _edit_or_ack(
        callback,
        get_text(
            "admin.db.stuck.confirm_text", lang, count=count,
            days=30),
        lang, _confirm_keyboard(lang, "admin_db_stuck_confirm"))
    await callback.answer()


@router.callback_query(F.data == "admin_db_stuck_confirm")
async def db_stuck_execute(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """تنفيذ التنظيف في معاملة واحدة + سجل تدقيق."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    admin_id = callback.from_user.id
    await callback.answer()
    try:
        result = await db_admin_service.cleanup_stuck_orders(admin_id)
    except Exception as e:
        logger.error(f"[admin_db] stuck cleanup failed: {e}", exc_info=True)
        result = {"ok": False, "count": 0}

    if result.get("ok"):
        # [P3-V2 / AD-6] إشعار كل متأثر خارج المعاملة (الخط الأحمر 8) —
        # كان الإلغاء الجماعي صامتاً تجاه كل الزبائن وبلا operator_id.
        from services.notification_service import notification_service
        from utils.translations import get_text as _gt
        for row in result.get("affected", []):
            try:
                await notification_service.notify_order_status_change(
                    bot=callback.bot, user_id=row["user_id"],
                    order_id=row["order_id"], status="CANCELED",
                    details=_gt("adm_db_stuck_reason", row["lang"],
                                days=STUCK_ORDER_DAYS),
                    user_lang=row["lang"])
            except Exception as notify_err:
                logger.error(
                    "[AD-6] فشل إشعار زبون تنظيف الطلبات العالقة "
                    f"{row['order_id']}: {notify_err}")
        text = get_text("admin.db.stuck.ok", lang, count=result.get("count", 0))
    else:
        text = get_text("admin.db.stuck.error", lang)
    await _edit_or_ack(callback, text, lang, db_maintenance_keyboard(lang))


# ════════════════════════════════════════════════════════════════════════════
# View 4 — Migrations (read-only; التنفيذ الكامل على المضيف فقط)
# ════════════════════════════════════════════════════════════════════════════

def _render_migrations(view: Dict[str, Any], lang: str) -> str:
    na = get_text("admin.db.unavailable", lang)
    text = get_text("admin.db.migrations.title", lang) + "\n\n"
    applied = view.get("applied") or []
    if applied:
        for row in applied[:10]:
            duration = row.get("duration_ms")
            duration_s = (
                f"{duration} ms" if duration is not None else na)
            text += (
                f"• <code>{escape(str(row.get('version')))}</code> — "
                f"{escape(str(row.get('applied_at')))} · {duration_s}\n")
    else:
        text += f"— {na}\n"

    from services.db_admin_service import (
        KNOWN_MIGRATION_COUNT, db_admin_service as _svc,
    )
    pending = _svc.get_pending_migration_count(view.get("applied_total"))
    pending_s = str(pending) if pending is not None else na
    text += "\n" + get_text(
        "admin.db.migrations.pending", lang,
        pending=pending_s, total=KNOWN_MIGRATION_COUNT) + "\n"

    drift = view.get("drift") or {}
    if drift.get("ok") is True:
        drift_s = get_text("admin.db.status.drift_ok", lang,
                           live=drift.get("live"), expected=drift.get("expected"))
    elif drift.get("ok") is False:
        drift_s = get_text("admin.db.status.drift_bad", lang,
                           live=drift.get("live"), expected=drift.get("expected"))
    else:
        drift_s = na
    text += get_text("admin.db.status.drift", lang, drift=drift_s) + "\n\n"
    # R-E4: لا تنفيذ هجرات من داخل تيليجرام — الأمر على المضيف فقط.
    return text + get_text("admin.db.migrations.footer", lang)


@router.callback_query(F.data == "admin_db_migrations")
async def db_migrations_view(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """آخر 10 هجرات مطبَّقة + المعلّقة + الانحراف + أمر المضيف."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)

    async def render(lang: str):
        view = await db_admin_service.get_migrations_view()
        return _render_migrations(view, lang), _sub_view_keyboard(
            lang, "admin_db_migrations")

    await _safe_view(callback, user, render)


# ════════════════════════════════════════════════════════════════════════════
# View 5 — Restore (Phase D / ADR-0019 — guarded in-bot restore protocol)
#
# The bot is REQUESTOR + REPORTER only. The sidecar (restore_guarded.sh)
# executes everything (safety backup, signature verify, decrypt, restore,
# sanity, rollback). The bot writes data-only JSON command files on the
# backup_cmds volume, polls restore_state.json (read-only), and renders a
# phase-progress card. R-D4: the final confirmation requires TYPING the
# artifact's YYYYMMDD code — callback buttons alone can NEVER launch a
# restore.
# ════════════════════════════════════════════════════════════════════════════

#: [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] حجم صفحة قائمة النسخ القابلة
#: للاستعادة (كانت مقصوصة عند 10 — نسخ أقدم غير قابلة للوصول نهائياً).
RESTORE_PAGE_SIZE = 8


def _restore_list_keyboard(lang: str, artifacts: List[Dict[str, Any]],
                           page: int = 0) -> types.InlineKeyboardMarkup:
    """[NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] أزرار النسخ مرقّمة 8/صفحة
    (نص واحد لكل صف) + تحديث + عودة.

    الحمولة مؤشر صف قصير (idx) لا اسم النسخة: اسم النسخة الاحتياطية
    (db_backup_<tier>_<ts>.sql.gz.gpg = 41-44 حرفاً) كان يجعل الكولباك
    66-68 بايتاً دائماً — تيليجرام يرفض الرسالة كلياً (الزر لا يرسل أصلاً).
    أسوأ حالة الآن «admin_db_restore_confirm1:999» = 27 بايتاً.
    """
    builder = InlineKeyboardBuilder()
    total = len(artifacts)
    pages = max(1, -(-total // RESTORE_PAGE_SIZE))
    page = min(max(0, page), pages - 1)
    start = page * RESTORE_PAGE_SIZE
    for offset, art in enumerate(
            artifacts[start:start + RESTORE_PAGE_SIZE]):
        idx = start + offset
        name = str(art.get("name") or "")
        tier = str(art.get("tier") or "")
        drilled = "✓" if art.get("drill_verified") else ""
        label = f"📦 {tier} · {name[:48]}{drilled}"
        # callback_data يحمل مؤشر الصف (قيمة قصيرة، تُحل لاسم النسخة عند
        # الضغط — مجموعة مغلقة من list_restore_artifacts).
        builder.row(InlineKeyboardButton(
            text=label, callback_data=f"admin_db_restore_card:{idx}"))
    if pages > 1:
        nav: List[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton(
                text=get_text("btn_prev", lang),
                callback_data=f"admin_db_restore_page:{page - 1}"))
        nav.append(InlineKeyboardButton(
            text=get_text("admin.db.restore.page_info", lang,
                          page=page + 1, pages=pages),
            callback_data=f"admin_db_restore_page:{page}"))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(
                text=get_text("btn_next", lang),
                callback_data=f"admin_db_restore_page:{page + 1}"))
        builder.row(*nav)
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.btn_refresh", lang),
        callback_data="admin_db_restore"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="admin_db_open"))
    return builder.as_markup()


def _render_restore_list(artifacts: List[Dict[str, Any]], lang: str,
                         page: int = 0) -> str:
    """[NAV-CAT v3.0 / المرحلة 5 — 5.11/P-77] صفحة القائمة 8/صفحة — كانت
    تعرض أول 10 فقط (نسخ أقدم غير قابلة للوصول نهائياً)."""
    text = get_text("admin.db.restore.title", lang) + "\n\n"
    if not artifacts:
        return text + get_text("admin.db.restore.empty", lang)
    pages = max(1, -(-len(artifacts) // RESTORE_PAGE_SIZE))
    page = min(max(0, page), pages - 1)
    start = page * RESTORE_PAGE_SIZE
    for art in artifacts[start:start + RESTORE_PAGE_SIZE]:
        name = escape(str(art.get("name") or "—"))
        size = humanize_bytes(art.get("size_bytes"))
        tier = escape(str(art.get("tier") or "—"))
        source = escape(str(art.get("source") or "—"))
        ts = escape(str(art.get("ts") or "—"))
        drilled = get_text("admin.db.restore.drill_verified", lang) \
            if art.get("drill_verified") else ""
        text += get_text(
            "admin.db.restore.row", lang,
            tier=tier, name=name, size=size, source=source, ts=ts,
            drill=drilled) + "\n"
    if pages > 1:
        text += "\n" + get_text("admin.db.restore.page_info", lang,
                                 page=page + 1, pages=pages)
    text += "\n" + get_text("admin.db.restore.hint", lang)
    return text


def _render_restore_card(art: Dict[str, Any], lang: str) -> str:
    name = escape(str(art.get("name") or "—"))
    size = humanize_bytes(art.get("size_bytes"))
    sha = art.get("sha256") or ""
    sha_s = escape(str(sha)[:12]) if sha else "—"
    tier = escape(str(art.get("tier") or "—"))
    source = escape(str(art.get("source") or "—"))
    ts = escape(str(art.get("ts") or "—"))
    drilled = get_text("admin.db.restore.drill_verified", lang) \
        if art.get("drill_verified") else ""
    return get_text(
        "admin.db.restore.card", lang,
        name=name, size=size, sha=sha_s, tier=tier,
        source=source, ts=ts, drill=drilled)


def _restore_card_keyboard(lang: str, artifact_idx: int) -> types.InlineKeyboardMarkup:
    """Preflight + confirm-1 buttons.

    [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] الحمولة مؤشر صف قصير (int) لا
    اسم النسخة — أسوأ حالة «admin_db_restore_preflight:999» = 29 بايتاً
    (كان 68 دائماً — تيليجرام يرفض الكولباك كلياً فلا يعمل الزر إطلاقاً).
    """
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.restore.btn_preflight", lang),
        callback_data=f"admin_db_restore_preflight:{artifact_idx}"))
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.restore.btn_confirm", lang),
        callback_data=f"admin_db_restore_confirm1:{artifact_idx}"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_back", lang), callback_data="admin_db_restore"))
    return builder.as_markup()


def _resolve_restore_artifact(payload: str) -> "str | None":
    """[NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] حل مؤشر الصف لاسم نسخة —
    مجموعة مغلقة من list_restore_artifacts (مصدر واحد). أي حمولة غير
    رقمية/خارج النطاق تعيد None (شاشة «نسخة غير صالحة»)."""
    if not str(payload).isdigit():
        return None
    idx = int(payload)
    artifacts = db_admin_service.list_restore_artifacts()
    if idx < 0 or idx >= len(artifacts):
        return None
    return str(artifacts[idx].get("name") or "") or None


@router.callback_query(F.data == "admin_db_restore")
async def db_restore_list_view(
    callback: types.CallbackQuery, user: User, state: FSMContext = None,
    **kwargs,
):
    """قائمة الاستعادة — دمج backup_state + cloud_state (أسماء/أحجام/تواريخ).

    [NAV-CAT v3.0 / المرحلة 5 — 5.12-هـ/P-66] وجهة زر إلغاء خطوتي التأكيد
    تمسح الحالة قبل العرض — كانت RestoreConfirm.waiting_for_code تبقى
    حية فتُفحص أي رسالة لاحقة كرمز استعادة.
    """
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    if state is not None:
        await state.clear()
    artifacts = db_admin_service.list_restore_artifacts()
    await _safe_view(callback, user, lambda lg: (
        _render_restore_list(artifacts, lg, 0),
        _restore_list_keyboard(lg, artifacts, 0),
    ))


@router.callback_query(F.data.startswith("admin_db_restore_page:"))
async def db_restore_list_page(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """[NAV-CAT v3.0 / المرحلة 5 — 5.11/P-77] ترقيم قائمة النسخ 8/صفحة —
    نسخ أقدم كانت غير قابلة للوصول نهائياً (القائمة كانت [:10])."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    try:
        page = max(0, int(callback.data.split(":", 1)[1]))
    except (ValueError, IndexError):
        page = 0
    artifacts = db_admin_service.list_restore_artifacts()
    await _safe_view(callback, user, lambda lg: (
        _render_restore_list(artifacts, lg, page),
        _restore_list_keyboard(lg, artifacts, page),
    ))


@router.callback_query(F.data.startswith("admin_db_restore_card:"))
async def db_restore_card_view(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """بطاقة artifact واحدة + أزرار preflight / تأكيد.

    [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] الحمولة مؤشر صف قصير — اسم
    النسخة يُحل من قائمة الخدمة (مصدر مغلق).
    """
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    idx_payload = callback.data.split(":", 1)[1]
    artifact = _resolve_restore_artifact(idx_payload)
    if not artifact or not db_admin_service.validate_artifact_name(artifact):
        return await _safe_view(callback, user, lambda lg: (
            get_text("admin.db.restore.invalid_artifact", lg),
            _sub_view_keyboard(lg, "admin_db_restore"),
        ))
    artifacts = db_admin_service.list_restore_artifacts()
    art = next((a for a in artifacts if a.get("name") == artifact), None)
    if not art:
        # The artifact isn't in the merged list — build a minimal card from
        # the name alone (the sidecar will validate the file exists).
        art = {"name": artifact, "size_bytes": None, "sha256": None,
               "tier": db_admin_service._tier_from_name(artifact),
               "source": "—", "ts": "—", "drill_verified": False}
    await _safe_view(callback, user, lambda lg: (
        _render_restore_card(art, lg),
        _restore_card_keyboard(lg, int(idx_payload)),
    ))


@router.callback_query(F.data.startswith("admin_db_restore_preflight:"))
async def db_restore_preflight(
    callback: types.CallbackQuery, user: User, **kwargs,
):
    """Preflight: verify_cmd → poll verify_done → show signature result.

    Unsigned/failing → hard stop with explanation. The bot NEVER touches GPG
    material — the sidecar runs gpg --verify and reports ok/reason only.
    """
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] الحمولة مؤشر صف قصير.
    idx_payload = callback.data.split(":", 1)[1]
    artifact = _resolve_restore_artifact(idx_payload)
    if not artifact or not db_admin_service.validate_artifact_name(artifact):
        return await _safe_view(callback, user, lambda lg: (
            get_text("admin.db.restore.invalid_artifact", lg),
            _sub_view_keyboard(lg, "admin_db_restore"),
        ))
    lang = get_user_language(user)
    admin_id = callback.from_user.id
    await callback.answer()
    await _edit_or_ack(
        callback, get_text("admin.db.restore.preflight_running", lang), lang)
    result = await db_admin_service.preflight_verify(admin_id, artifact)
    if result.get("status") == "timeout":
        text = get_text("admin.db.restore.preflight_timeout", lang)
    elif result.get("status") == "trigger_error":
        text = get_text(
            "admin.db.restore.preflight_error", lang,
            error=escape(str(result.get("error") or "")))
    elif result.get("ok"):
        text = get_text(
            "admin.db.restore.preflight_ok", lang,
            reason=escape(str(result.get("reason") or "")))
    else:
        # Hard stop — unsigned or signature verification failed.
        text = get_text(
            "admin.db.restore.preflight_failed", lang,
            reason=escape(str(result.get("reason") or "")))
    await _edit_or_ack(
        callback, text, lang, _restore_card_keyboard(lang, int(idx_payload)))


@router.callback_query(F.data.startswith("admin_db_restore_confirm1:"))
async def db_restore_confirm1_prompt(
    callback: types.CallbackQuery, user: User, state: FSMContext, **kwargs,
):
    """تأكيد أولي (تحذير أحمر) + زر للمتابعة إلى تأكيد الكتابة (typed code)."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    # [NAV-CAT v3.0 / المرحلة 5 — 5.11/P-54] الحمولة مؤشر صف قصير — اسم
    # النسخة الكامل يُخزن في حالة FSM (نمط confirm2 القائم).
    idx_payload = callback.data.split(":", 1)[1]
    artifact = _resolve_restore_artifact(idx_payload)
    if not artifact or not db_admin_service.validate_artifact_name(artifact):
        return await _safe_view(callback, user, lambda lg: (
            get_text("admin.db.restore.invalid_artifact", lg),
            _sub_view_keyboard(lg, "admin_db_restore"),
        ))
    # Rate limit guard at the prompt (avoid letting the admin walk through
    # confirm only to be rejected at execute).
    rl = db_admin_service.check_restore_rate_limit()
    lang = get_user_language(user)
    if not rl.get("ok"):
        await _safe_view(callback, user, lambda lg: (
            get_text("admin.db.restore.rate_limited", lg,
                     minutes=rl.get("retry_in_minutes", 0)),
            # [V3-N4 FIX 2026-12 / تقرير التدقيق 02 §5-N4] كان يمرر
            # ``artifact`` (اسم النسخة str) حيث تتوقع الدالة مؤشر صف int —
            # تُبنى كولباكات 66-68 بايت (نمط P-54 الذي أصلحه هذا المصنع
            # أصلاً). الاستخدام الصحيح نفسه في :950 و:997: ``int(idx_payload)``.
            _restore_card_keyboard(lg, int(idx_payload)),
        ))
        return
    code = db_admin_service.artifact_code(artifact) or ""
    await state.clear()
    await state.update_data(restore_artifact=artifact, restore_code=code)
    text = get_text("admin.db.restore.confirm1_text", lang,
                    artifact=escape(artifact),
                    rate_limit=RESTORE_RATE_LIMIT_MINUTES)
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("admin.db.restore.btn_proceed_code", lang),
        callback_data="admin_db_restore_confirm2"))
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="admin_db_restore"))
    await _edit_or_ack(callback, text, lang, builder.as_markup())


@router.callback_query(F.data == "admin_db_restore_confirm2")
async def db_restore_confirm2_prompt(
    callback: types.CallbackQuery, user: User, state: FSMContext, **kwargs,
):
    """الخطوة الثانية: يُطلب من المشرف كتابة رمز YYYYMMDD (FSM state)."""
    if _denied(callback, user):
        return await callback.answer(
            get_text("err_no_permission", get_user_language(user)),
            show_alert=True)
    lang = get_user_language(user)
    data = await state.get_data()
    artifact = data.get("restore_artifact")
    if not artifact:
        # State lost (bot restart, stale FSM) — bounce back to the list.
        await state.clear()
        return await _safe_view(callback, user, lambda lg: (
            get_text("admin.db.restore.state_lost", lg),
            _sub_view_keyboard(lg, "admin_db_restore"),
        ))
    await state.set_state(RestoreConfirm.waiting_for_code)
    text = get_text(
        "admin.db.restore.confirm2_prompt", lang,
        artifact=escape(artifact),
        code_hint=db_admin_service.artifact_code(artifact) or "")
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang), callback_data="admin_db_restore"))
    await _edit_or_ack(callback, text, lang, builder.as_markup())


@router.message(RestoreConfirm.waiting_for_code)
async def db_restore_typed_code(
    message: types.Message, state: FSMContext, user: User, **kwargs,
):
    """Receive the typed YYYYMMDD code — exact match required (R-D4).

    Mismatch → cancel with a log line; no restore_cmd written. Match →
    proceed to execute the guarded protocol.
    """
    if _denied_msg(message, user):
        await state.clear()
        return
    lang = get_user_language(user)
    data = await state.get_data()
    artifact = data.get("restore_artifact") or ""
    expected_code = data.get("restore_code") or ""
    typed = (message.text or "").strip()
    await state.clear()
    if not artifact or not expected_code:
        await message.answer(get_text("admin.db.restore.state_lost", lang))
        return
    if typed != expected_code:
        logger.warning(
            "[admin_db_restore] typed code mismatch: admin=%s artifact=%s",
            user.telegram_id, artifact,
        )
        await message.answer(get_text(
            "admin.db.restore.code_mismatch", lang,
            expected=escape(expected_code)))
        return
    # Match → execute the guarded protocol. Render a progress card and
    # poll until a terminal phase.
    admin_id = message.from_user.id
    progress_msg = await message.answer(
        get_text("admin.db.restore.starting", lang,
                 artifact=escape(artifact)))

    async def set_maintenance():
        await settings_service.set_setting(
            "store_mode", StoreMode.MAINTENANCE, admin_id=admin_id)

    async def clear_maintenance():
        await settings_service.set_setting(
            "store_mode", StoreMode.MANUAL, admin_id=admin_id)

    phases_seen: List[str] = []

    async def on_phase(phase: str, _state_dict: Dict[str, Any]) -> None:
        phases_seen.append(phase)
        try:
            await progress_msg.edit_text(
                get_text("admin.db.restore.progress", lang,
                         phase=escape(phase),
                         artifact=escape(artifact)),
                parse_mode="HTML")
        except Exception as e:
            if "message is not modified" not in str(e):
                logger.debug("progress card edit failed: %s", e)

    result = await db_admin_service.request_restore(
        admin_id=admin_id,
        artifact=artifact,
        code=typed,
        set_maintenance=set_maintenance,
        clear_maintenance=clear_maintenance,
        on_phase=on_phase,
    )
    status = result.get("status")
    post = result.get("post_check") or {}
    if status == "done":
        text = get_text(
            "admin.db.restore.done", lang,
            artifact=escape(artifact),
            duration=result.get("duration_s", 0),
            tables=post.get("table_count", "—"),
            select1=("✅" if post.get("select_1") else "⚠️"))
    elif status == "rolled_back":
        text = get_text(
            "admin.db.restore.rolled_back", lang,
            artifact=escape(artifact),
            rollback=escape(str((result.get("state") or {}).get(
                "rollback_artifact") or "—")),
            reason=escape(str((result.get("state") or {}).get("reason") or "")))
    elif status == "rate_limited":
        text = get_text(
            "admin.db.restore.rate_limited", lang,
            minutes=result.get("retry_in_minutes", 0))
    elif status == "timeout":
        text = get_text("admin.db.restore.timeout", lang,
                        artifact=escape(artifact))
    else:
        reason = (result.get("state") or {}).get("reason") or \
            result.get("reason") or status
        text = get_text(
            "admin.db.restore.failed", lang,
            artifact=escape(artifact),
            reason=escape(str(reason)))
    await message.answer(text, parse_mode="HTML",
                         reply_markup=_sub_view_keyboard(
                             lang, "admin_db_restore"))


def _denied_msg(message: types.Message, user: User) -> bool:
    """Permission check for message handlers (the FSM typed-code handler)."""
    return not permission_service.has_permission(user.role, _PANEL_PERMISSION)
