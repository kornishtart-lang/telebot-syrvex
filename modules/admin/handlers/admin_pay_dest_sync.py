"""modules/admin/handlers/admin_pay_dest_sync.py — مزامنة الوجهات مع المزوّد
[V18.1 / PHASE_F4 / F4-2 — قرار المالك F-O8].

فُصلت هنا احتراماً لحد الـ500 سطر (admin_pay_provider.py عند الحافة — عرف
«أي وظيفة جديدة لا تدخل ميزانية ملف قائم → ملف جديد في موديولها»).

الجذر الميداني (خطة §2 عطل 5): حذف حساب شام كاش من لوحة المزوّد يفجّر
البوت (انفجار HTML — عولج في F4-1) **ولا آلية تكشف الحساب المحذوف** —
مصفوفة الجاهزية تقرأ KV المحلي فقط فتقول «جاهز 🟢» بينما الحساب محذوف
فعلاً لدى المزوّد، وكل تحقق إيداع لاحق يفشل بلا تفسير معروض.

الشاشة (زر «🔄 مزامنة مع المزوّد» في شاشة الوجهات — F4-2):
  * نداء **واحد** لكل ضغطة: ``get_payment_provider().list_accounts()``
    خارج أي جلسة DB (CORE-020) — لا نداءات في رسم اللوحات (F4-3: مصفوفة
    الجاهزية ذاتها تبقى KV-محلية سريعة — عقد مقياس V12).
  * التصنيف الثلاثي:
    1. **مخزن ولا وجود له لدى المزوّد** (الحساب المحذوف — شكوى المالك):
       سطر تحذير صريح + زر [🗑 مسح من الإعدادات] (يمحو KV بمعاملة موثقة
       AuditLog ``DEST_SYNC_REMOVED``) + اقتراح تعطيل صف المزوّد المعني.
    2. **موجود لدى المزوّد وغير مخزن**: زر [➕ إضافة كوجهة] — لشام يُحفظ
       العنوان مباشرة؛ لسيريتيل يفتح FSM الرقم+الكود القائم (tsa_setup).
    3. **متطابق**: سطر تأكيد واحد موجز.
  * فشل نداء المزوّد → رسالة مصنفة مهروبة (نمط _classify_balance_error)
    بلا انفجار — الشاشة لا تسقط أبداً.
  * لقطة الحسابات الحية تُخزن في FSM عند العرض (الأزرار تحمل فهارس قصيرة
    لا عناوين طويلة — حد الـ64 بايت لكولباك تيليغرام).
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.callback_factories import TsaAdminCallback
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


async def _is_manage_store(user) -> bool:
    from database.constants import UserRole
    return getattr(user, "role", None) in (UserRole.ADMIN, UserRole.SUPER_ADMIN)


# ── جمع الوجهات المخزنة (KV المحلي — نفس مقاييس الجاهزية القائمة) ──────────

async def _stored_destinations() -> dict:
    """الوجهات المخزنة: شام (عنوان) · سيريتيل الرئيسي (رقم) · الإضافية."""
    sham = str(await settings_service.get_tsa_sham_address() or "").strip()
    gsm = str(await settings_service.get_tsa_syriatel_gsm() or "").strip()
    extras = await settings_service.get_tsa_syriatel_accounts()
    return {
        "sham": sham,
        "syr_primary": gsm,
        "syr_extras": [str(a.get("gsm") or "").strip() for a in extras],
        "extras_raw": extras,
    }


def _classify(stored: dict, live_sham: set, live_syr: set) -> dict:
    """التصنيف الثلاثي (F4-2): missing / unstored / matched."""
    missing, matched = [], 0
    if stored["sham"]:
        if stored["sham"] in live_sham:
            matched += 1
        else:
            missing.append({"kind": "sham", "target": "sham",
                            "value": stored["sham"]})
    if stored["syr_primary"]:
        if stored["syr_primary"] in live_syr:
            matched += 1
        else:
            missing.append({"kind": "syriatel", "target": "syr",
                            "value": stored["syr_primary"]})
    for i, gsm in enumerate(stored["syr_extras"]):
        if gsm in live_syr:
            matched += 1
        else:
            missing.append({"kind": "syriatel", "target": f"syrx-{i}",
                            "value": gsm})
    # لدى المزوّد وغير مخزن: شام غير مخزن + سيريتيل غير مخزن (بلا كود
    # مخزن يقابلها — الكود يُدخل من FSM القائم)
    unstored = []
    for addr in sorted(live_sham):
        if addr and addr != stored["sham"]:
            unstored.append({"kind": "sham", "value": addr})
    for gsm in sorted(live_syr):
        if (gsm and gsm != stored["syr_primary"]
                and gsm not in stored["syr_extras"]):
            unstored.append({"kind": "syriatel", "value": gsm})
    return {"missing": missing, "unstored": unstored, "matched": matched}


def _sync_kb(lang: str, result: dict) -> InlineKeyboardBuilder:
    """أزرار شاشة المزامنة: مسح للمفقودات · إضافة للغير مخزنة · رجوع."""
    kb = InlineKeyboardBuilder()
    for m in result["missing"]:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_payadm_dest_remove", lang,
                          target=esc(m["value"][:24])),
            callback_data=TsaAdminCallback(
                action="dest_sync_remove", value=m["target"]).pack()))
    for i, u in enumerate(result["unstored"][:8]):
        kb.row(InlineKeyboardButton(
            text=get_text("btn_payadm_dest_add", lang,
                          kind=get_text(
                              "payadm_dest_kind_sham" if u["kind"] == "sham"
                              else "payadm_dest_kind_syr", lang),
                          value=esc(u["value"][:24])),
            callback_data=TsaAdminCallback(
                action="dest_sync_add", value=str(i)).pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="destinations").pack()))
    return kb


async def _render_sync(callback: CallbackQuery, user, state: FSMContext):
    """نداء المزوّد الوحيد + التصنيف + العرض (الفشل مصنف بلا انفجار)."""
    lang = _lang_of(user)
    try:
        # [CORE-020] النداء خارج أي جلسة DB — عبر الواجهة حصراً (D-3)
        from services.payments import get_payment_provider
        provider = await get_payment_provider()
        live = await provider.list_accounts()
    except Exception as exc:
        logger.warning("payments: فشل نداء مزامنة الوجهات: %s", exc)
        # [F4-1] نص مصنف مهروب — الشاشة لا تسقط أبداً (نمط الأرصدة)
        from modules.admin.handlers.admin_pay_balances import (
            _classify_balance_error)
        kb = InlineKeyboardBuilder()
        kb.row(InlineKeyboardButton(
            text=get_text("btn_back", lang),
            callback_data=TsaAdminCallback(action="destinations").pack()))
        await callback.message.edit_text(
            get_text("payadm_dest_title", lang) + "\n\n"
            + get_text("payadm_dest_sync_fail", lang,
                       reason=_classify_balance_error(exc, "ar")),
            reply_markup=kb.as_markup(), parse_mode="HTML")
        await callback.answer()
        return

    live_sham = {str(a.address) for a in live if a.kind == "shamcash"}
    live_syr = {str(a.address) for a in live if a.kind == "syriatel"}
    stored = await _stored_destinations()
    result = _classify(stored, live_sham, live_syr)

    # لقطة الحسابات الحية في FSM — الأزرار تحمل فهارس قصيرة لا عناوين
    if state is not None:
        await state.update_data(
            dest_sync_unstored=[dict(u) for u in result["unstored"]])

    lines = [get_text("payadm_dest_sync_title", lang)]
    if result["missing"]:
        # [F4-3] تنبيه صريح: الرحلة ستفشل تحققه بهذه الوجهة
        lines.append(get_text("payadm_dest_sync_warning", lang))
        for m in result["missing"]:
            kind = get_text(
                "payadm_dest_kind_sham" if m["kind"] == "sham"
                else "payadm_dest_kind_syr", lang)
            lines.append(get_text(
                "payadm_dest_sync_missing", lang, kind=kind,
                value=esc(m["value"][:40])))
    else:
        lines.append(get_text("payadm_dest_sync_nomissing", lang))
    for u in result["unstored"][:8]:
        kind = get_text(
            "payadm_dest_kind_sham" if u["kind"] == "sham"
            else "payadm_dest_kind_syr", lang)
        lines.append(get_text(
            "payadm_dest_sync_unstored", lang, kind=kind,
            value=esc(u["value"][:40])))
    if result["matched"]:
        lines.append(get_text(
            "payadm_dest_sync_ok", lang, count=result["matched"]))
    if not result["missing"] and not result["unstored"]:
        lines.append(get_text("payadm_dest_sync_empty", lang))

    await callback.message.edit_text(
        "\n".join(lines), reply_markup=_sync_kb(lang, result).as_markup(),
        parse_mode="HTML")
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "dest_sync"))
async def dest_sync_screen(callback: CallbackQuery,
                           callback_data: TsaAdminCallback, user,
                           state: FSMContext = None):
    """🔄 مزامنة مع المزوّد (F4-2) — مقارنة الإعدادات المحلية (KV) بحسابات
    المزوّد الحية وكشف/معالجة المحذوف منها."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    await _render_sync(callback, user, state)


@router.callback_query(TsaAdminCallback.filter(
        F.action == "dest_sync_remove"))
async def dest_sync_remove(callback: CallbackQuery,
                           callback_data: TsaAdminCallback, user,
                           state: FSMContext = None):
    """[🗑 مسح من الإعدادات] لوجهة مخزنة مفقودة لدى المزوّد — يمحو KV
    المقصود حصراً بمعاملة موثقة AuditLog ``DEST_SYNC_REMOVED`` + اقتراح
    تعطيل صف المزوّد المعني (الزر القائم في شاشة المزوّد)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    target = str(callback_data.value or "").strip()
    admin_id = callback.from_user.id
    from database.manager import db_manager

    if target == "sham":
        old = str(await settings_service.get_tsa_sham_address() or "")
        await settings_service.set_setting("tsa_sham_address", "",
                                           admin_id=admin_id)
        await db_manager.add_audit_log(
            admin_id=admin_id, action="DEST_SYNC_REMOVED",
            target_type="PROVIDER", target_id="tsa_sham_address",
            details=f"مسح وجهة شام محذوفة لدى المزوّد (كانت: {old[:80]})")
    elif target == "syr":
        old = str(await settings_service.get_tsa_syriatel_gsm() or "")
        await settings_service.set_setting("tsa_syriatel_gsm", "",
                                           admin_id=admin_id)
        await settings_service.set_setting("tsa_syriatel_cash_code", "",
                                           admin_id=admin_id)
        await db_manager.add_audit_log(
            admin_id=admin_id, action="DEST_SYNC_REMOVED",
            target_type="PROVIDER", target_id="tsa_syriatel_gsm",
            details=f"مسح حساب سيريتيل رئيسي محذوف لدى المزوّد "
                    f"(كان: {old[:40]})")
    elif target.startswith("syrx-"):
        try:
            idx = int(target.split("-", 1)[1])
        except ValueError:
            return await callback.answer(get_text("err_generic_short", lang))
        accounts = await settings_service.get_tsa_syriatel_accounts()
        removed = accounts.pop(idx) if 0 <= idx < len(accounts) else None
        await settings_service.set_tsa_syriatel_accounts(
            accounts, admin_id=admin_id)
        await db_manager.add_audit_log(
            admin_id=admin_id, action="DEST_SYNC_REMOVED",
            target_type="PROVIDER", target_id="tsa_syriatel_accounts",
            details=f"مسح حساب سيريتيل إضافي محذوف لدى المزوّد "
                    f"(كان: {str(removed)[:80]})")
    else:
        return await callback.answer(get_text("err_generic_short", lang))

    await callback.answer(get_text("payadm_dest_removed", lang),
                          show_alert=True)
    await _render_sync(callback, user, state)


@router.callback_query(TsaAdminCallback.filter(F.action == "dest_sync_add"))
async def dest_sync_add(callback: CallbackQuery,
                        callback_data: TsaAdminCallback, user,
                        state: FSMContext = None):
    """[➕ إضافة كوجهة] لحساب موجود لدى المزوّد وغير مخزن — شام: حفظ
    العنوان مباشرة؛ سيريتيل: فتح FSM الرقم+الكود القائم (tsa_setup)."""
    lang = _lang_of(user)
    if not await _is_manage_store(user):
        return await callback.answer(get_text("err_no_permission", lang),
                                     show_alert=True)
    data = (await state.get_data()) if state is not None else {}
    unstored = list(data.get("dest_sync_unstored") or [])
    try:
        idx = int(callback_data.value or 0)
        item = unstored[idx]
    except (ValueError, IndexError, TypeError):
        return await callback.answer(get_text(
            "payadm_dest_sync_stale", lang), show_alert=True)

    if item.get("kind") == "sham":
        await settings_service.set_setting(
            "tsa_sham_address", str(item.get("value") or ""),
            admin_id=callback.from_user.id)
        from database.manager import db_manager
        await db_manager.add_audit_log(
            admin_id=callback.from_user.id, action="PAY_DESTINATION_UPDATED",
            target_type="PROVIDER", target_id="tsa_sham_address",
            details="إضافة عنوان شام من مزامنة المزوّد (F4-2)")
        await callback.answer(get_text(
            "payadm_dest_added", lang, kind=get_text("payadm_dest_kind_sham",
                                                     lang),
            value=str(item.get("value") or "")[:40]), show_alert=True)
        await _render_sync(callback, user, state)
        return
    # سيريتيل → FSM الرقم+الكود القائم (يعيد المشغّل إدخال الرقم والكود —
    # لقطة المزامنة عرضت له الرقم لسيريتيل من قبل)
    from modules.admin.handlers.admin_pay_setup import tsa_setup_prompt
    await tsa_setup_prompt(
        callback, TsaAdminCallback(action="setup_syriatel"), user, state)
