"""modules/admin/handlers/admin_pay_balances.py — شاشة أرصدة الاستقبال
[V15-SPLIT — فُصلت من admin_pay_queues.py (كان 609 أسطر — فوق حد الـ500
الذي تلتزمه ملفات TSA) بنمط الأرحلة القائمة (admin_pay_accounts/limits)]

المحتوى (نفس الشيفرة حرفياً بلا أي تغيير سلوكي):
  * شاشة الأرصدة (V7: بطاقة لكل مزوّد + زر رجوع) · [V14] شام بكل عملاته
    (data.balances الحية) · [V15] **تصنيف سبب كل فشل** (401/403/429/502/
    شبكة — كان يُبتلع فيظهر «تعذّرت القراءة (جرّب فحص الاتصال)» العامة)
    + «آخر قراءة ناجحة: قبل X د» حقيقية من طابع العميل (last_balance_ok_ts).
  * زر التحديث: الفشل يُعرض بسببه المُصنّف — لا تنبيه التبريد المضلل
    («أعد بعد 30ث» بينما السبب الحقيقي 401/403/شبكة — لقطة شاشة المشغّل).

[V18/PHASE_7/D-3/ز-3] القراءة عبر **الواجهة المحايدة** حصراً
(``get_payment_provider().balances()`` — لا استيراد tsa_client هنا): تعمل
لأي مزوّد منفَّذ بلا كود خاص — أهم إثبات لمرونة O-3 (يُبرهن بparametrize
على TSA الحقيقي + الفيك). طابع آخر قراءة ناجحة يُقرأ وكالةً من المزوّد
(getattr — بلا نقطة دخول خاصة في الواجهة المجمّدة).
"""
from __future__ import annotations

import logging
import time

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.payments import (  # [V18/PHASE_7/D-3] الواجهة حصراً — لا tsa_client مباشرة
    get_payment_provider,
    reset_provider_cache,
)
from utils.callback_factories import TsaAdminCallback
from utils.security import esc
from utils.translations import get_text

router = Router()
logger = logging.getLogger(__name__)


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _classify_balance_error(exc, lang: str) -> str:
    """[V15-BAL-DIAG] سبب فشل القراءة بلغة الأدمن — كان الاستثناء يُبتلع
    والشاشة تعرض «تعذّرت القراءة (جرّب فحص الاتصال)» العامّة فلا يعرف
    المشغّل إن كانت المشكلة مفتاحه (401) أم اشتراكه (403) أم حد المعدل
    (429) أم المزوّد نفسه (502/503) أم شبكة خادمه — الآن كل صنف يُسمّى.

    [V18/PHASE_7] التصنيف بأصناف TSA القائمة — يشمل تلقائياً أخطاء الواجهة
    الموحدة (كل Provider* يرث نظيره Tsa* في شجرة payments.errors) فيعمل
    للمزوّدَين بلا كود خاص (ز-3)."""
    from services.tsa_errors import (
        TsaAuthError, TsaForbiddenError, TsaRateLimitedError,
        TsaUpstreamError,
    )
    if isinstance(exc, TsaAuthError):
        return get_text("tsaadm_bal_err_auth", lang)
    if isinstance(exc, TsaForbiddenError):
        return get_text("tsaadm_bal_err_forbidden", lang)
    if isinstance(exc, TsaRateLimitedError):
        seconds = int(getattr(exc, "retry_after", 0) or 0)
        return get_text("tsaadm_bal_err_rate", lang, seconds=seconds)
    if isinstance(exc, TsaUpstreamError):
        return get_text("tsaadm_bal_err_upstream", lang)
    # عابر/شبكة/مهلة — نص الاستثناء القصير للفحص اليدوي
    # [V18.1/F4-1] esc إلزامي: نص الاستثناء الخام قد يحمل < أو & فيفجّر
    # رسائل HTML (Can't parse entities) — حادثة الحساب المحذوف.
    from utils.security import esc as _esc
    return get_text("tsaadm_bal_err_net", lang, detail=_esc(str(exc)[:80]))


async def _read_balances():
    """قراءة الأرصدة عبر الواجهة (ز-3): شام بكل عملاته + سيريتيل مع
    **تصنيف سبب كل فشل** [V15] (فشل حساب لا يمنع قراءة الآخر — عرف V16
    محفوظ داخل المزوّد: ``balances_errors`` لكل حساب على حدة)."""
    provider = await get_payment_provider()
    rows = await provider.balances()
    errors = dict(getattr(provider, "balances_errors", {}) or {})
    sham: dict = {}
    syr = None
    for row in rows:
        if row.account == "shamcash":
            sham[str(row.currency)] = row.balance
        elif row.account == "syriatel":
            syr = row.balance
    sham_err = (_classify_balance_error(errors["shamcash"], "ar")
                if "shamcash" in errors else "")
    syr_err = (_classify_balance_error(errors["syriatel"], "ar")
               if "syriatel" in errors else "")
    return sham, syr, sham_err, syr_err


def _last_ok_minutes(provider=None) -> str:
    """[V15] دقائق منذ آخر قراءة رصيد ناجحة — «—» إن لم ينجح أي نداء منذ
    الإقلاع (تنبيه صريح: اضغط 🔄 أو 🩺 فحص الاتصال). [V18/PHASE_7] تُقرأ
    وكالةً من المزوّد النشط (getattr — المزوّد بلا طابع يعرض «—»)."""
    ts = None
    if provider is not None:
        ts = getattr(provider, "last_balance_ok_ts", None)
    if not ts:
        return "—"
    return str(max(0, int((time.time() - float(ts)) // 60)))


async def _render_balances(callback, user):
    """[V7] شاشة الأرصدة — بطاقة لكل مزوّد: الوجهة المضبوطة + الرصيد أو
    **سبب الفشل المُصنّف** [V15] + زر ⚙️ ضبط عند غياب الوجهة + **زر رجوع**
    (كانت الشاشة بلا كيبورد إطلاقاً → المستخدم عالق بلا مخرج — شكوى
    المشغّل الحقيقية).
    [V14-LIVE-ENVELOPE] شام: سطر لكل عملة (ل.س/دولار/يورو).
    [V15] «آخر قراءة ناجحة: قبل X د» حقيقية من طابع المزوّد."""
    lang = _lang_of(user)
    from services.settings_service import settings_service
    try:
        provider = await get_payment_provider()
    except (RuntimeError, ValueError):
        provider = None
    sham, syr, sham_err, syr_err = await _read_balances()
    sham_dest = await settings_service.get_tsa_sham_address()
    syr_dest = await settings_service.get_tsa_syriatel_gsm()

    def _dest_line(dest: str) -> str:
        shown = esc(dest[:24]) + ("…" if len(dest) > 24 else "")
        return get_text("tsaadm_balances_dest", lang, dest=shown)

    lines = [get_text("tsaadm_balances_title", lang,
                      ago=_last_ok_minutes(provider))]
    kb = InlineKeyboardBuilder()
    if sham_dest:
        lines.append(_dest_line(sham_dest))
        if sham:
            for cur in ("SYP", "USD", "EUR"):
                if cur in sham:
                    lines.append(get_text(
                        "tsaadm_balances_row", lang,
                        provider=f"شام كاش ({cur})", amount=f"{sham[cur]:,}"))
        else:
            lines.append(get_text("tsaadm_balances_error",
                                  lang, provider="شام كاش",
                                  reason=sham_err or get_text(
                                      "tsaadm_bal_err_unknown", lang)))
    else:
        lines.append(get_text("tsaadm_balances_unconfigured",
                              lang, provider="شام كاش"))
    if syr_dest:
        lines.append(_dest_line(syr_dest))
        if syr is not None:
            lines.append(get_text("tsaadm_balances_row", lang,
                                  provider="سيريتيل كاش", amount=f"{syr:,}"))
        else:
            lines.append(get_text("tsaadm_balances_error",
                                  lang, provider="سيريتيل كاش",
                                  reason=syr_err or get_text(
                                      "tsaadm_bal_err_unknown", lang)))
    else:
        lines.append(get_text("tsaadm_balances_unconfigured",
                              lang, provider="سيريتيل كاش"))
    lines.append(get_text("tsaadm_balances_hint", lang))
    if not sham_dest:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_setup", lang) + " — شام",
            callback_data=TsaAdminCallback(
                action="setup_sham").pack()))
    if not syr_dest:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_tsa_setup", lang) + " — سيريتيل",
            callback_data=TsaAdminCallback(
                action="setup_syriatel").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_refresh_bal", lang),
        callback_data=TsaAdminCallback(action="refresh_bal").pack()))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_back", lang),
        callback_data=TsaAdminCallback(action="main").pack()))
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=kb.as_markup(), parse_mode="HTML")


@router.callback_query(TsaAdminCallback.filter(F.action == "balances"))
async def tsa_balances(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    await _render_balances(callback, user)
    await callback.answer()


@router.callback_query(TsaAdminCallback.filter(F.action == "refresh_bal"))
async def tsa_refresh_balances(callback: CallbackQuery, callback_data: TsaAdminCallback, user):
    """زر التحديث — قراءة حية محايدة [V18/PHASE_7]: إبطال كاش المزوّد
    (عملاء جدد بلا تبريد) ثم قراءة عبر الواجهة؛ الفشل يُعرض **بسببه
    المُصنّف** (كان يعرض تنبيه التبريد المضلل «أعد بعد 30ث» بينما السبب
    الحقيقي 401/403/شبكة — لقطة شاشة المشغّل)."""
    lang = _lang_of(user)
    from services.settings_service import settings_service
    reset_provider_cache()   # قراءة حية مقصودة من زر الأدمن (بلا تبريد)
    has_dest = (await settings_service.get_tsa_sham_address()
                or await settings_service.get_tsa_syriatel_gsm())
    sham, syr, sham_err, syr_err = await _read_balances()
    if sham_err or syr_err:
        # فشل حقيقي مُصنّف — تنبيه مزدوج: سبب كل مزوّد على سطر
        await callback.answer(
            get_text("tsaadm_bal_err_alert", lang,
                     reasons="\n".join(
                         x for x in (sham_err, syr_err) if x)),
            show_alert=True)
        return
    # التبريد يمنع النداء الثاني خلال 30ث — نعرض ما توفر ([V14] شام قاموس)
    if not sham and syr is None:
        await callback.answer(
            get_text("tsaadm_balances_cooldown", lang, seconds=30), show_alert=True)
        return
    await _render_balances(callback, user)
    if has_dest:
        await callback.answer()
    else:
        await callback.answer(get_text("tsaadm_balances_need_setup",
                                       lang), show_alert=True)
