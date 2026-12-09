"""services/deposit_readiness.py — المقياس الواحد لجاهزية الرحلة التلقائية
[V12-PAYMENT-HUB — جذر شكوى المالك 2026-12-04]

**الجذر المُثبت من الكود قبل V12:** للتشخيص مقياس وللتوجيه مقياس آخر —
تشخيص اللوحة (admin_pay.tsa_admin_main) كان يفحص ``tsa_syriatel_gsm``
الرئيسي حصراً (يتجاهل كود العرض والحسابات الإضافية والعلم/القاطع)، بينما
توجيه الإيداع (deposit_step2) يفحص ``is_auto_journey_ready``. النتيجة عند
المالك: اللوحة تقول «ينقص عنوان شام كاش» وحدها، بينما رحلة سيريتيل وقعت
يدوية بلا أي تفسير — وجهتان تقولان أشياء متناقضة عن السؤال نفسه.

**عقد V12:** كل مستهلك يقرأ **مقياساً واحداً**: ``auto_journey_blockers``
(قائمة مفاتيح i18n لما يمنع الرحلة الآن) — تستهلكه:
  * توجيه الإيداع ``deposit_step2`` وشارة ⚡ في ``deposit_step1`` (عبر
    ``is_auto_journey_ready`` — ``not blockers``)؛
  * مصفوفة جاهزية بوابة الدفع (admin_pay.tsa_admin_main)؛
  * إرشاد إضافة/تحرير طريقة الدفع (payments_code) — فلا يُفاجأ المشغّل
    برسالة «الشحن التلقائي غير متاح» من جهة الزبون أبداً.

[V18.1/F4-3 — توازن موثّق عمداً] هذا المقياس يقرأ **KV المحلي فقط**
(وجود عنوان شام/رقم سيريتيل مخزنين) ولا ينادي ``list_accounts()`` الحية
— عقد مقياس V12: لا نداء API عند كل رسم لوحة. كلفة هذا الاختيار: حساب
يُحذف لدى المزوّد بينما KV المحلي ما زال يقول «جاهز 🟢» (حادثة المالك).
الحقيقة الحية على بعد ضغطة واحدة: زر «🔄 مزامنة مع المزوّد» في شاشة
الوجهات (``admin_pay_dest_sync.py`` — نداء واحد لكل ضغطة، CORE-020) يكشف
الوجهة المفقودة ويعرض التحذير فوق مصفوفة الجاهزية — وأداة الكشف
الاستباقي لفشل التحقق الدائم في المصالحة (``tsa_jobs.py`` F4-4) تنبّه
الأدمن للضغط عليه.

[جديد في المقياس — فحص مفتاح TSA (شام/سيريتيل)]: قبله كانت الرحلة تُعد
جاهزة بلا مفتاح فتموت عند التحقق (TsaAuthError → fallback يدوي في منتصف
الرحلة) — وعقد الصدق يقضي بجاهزية = ما سيعمل فعلاً: بلا مفتاح → يدوي
من البداية بإشعار واضح.

الاستيراد من deposit_auto_service (وليس من هنا) يبقى العقد العام —
هذا الموديول شقيق جديد احتراماً لحد الـ500 سطر (deposit_auto_service عند
الحافة)، ويُعاد تصدير is_auto_journey_ready منه حرفياً.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# [V18 / PHASE_4 / D-10] مزوّدات الرحلة التلقائية تُشتق من **قدرات المزوّد
# النشط** (لا قائمة ثابتة): tsa → (tsa_sham, tsa_syriatel) حصراً —
# tsa_crypto سقط مع الويبهوك (قدرة فارغة) · apisyria يوم تفعيلها →
# (+ apisyria_usdt_trc20/bep20).
async def auto_providers() -> tuple[str, ...]:
    from services.payments.registry import (
        IMPLEMENTED,
        KNOWN_UNIMPLEMENTED,
        get_payment_provider,
    )
    try:
        provider = await get_payment_provider()
    except (RuntimeError, ValueError):
        # غير منفَّذ/مجهول: القيم المعرّفة فقط (الإقلاع يرفض مستقلاً)
        names = sorted(IMPLEMENTED or {"tsa"})
        provider_name = names[0]
    else:
        provider_name = provider.name
    out = [f"{provider_name}_sham", f"{provider_name}_syriatel"]
    if provider_name in KNOWN_UNIMPLEMENTED:
        return tuple(out)  # سقالة — القدرات تُبرهن بالفيك في الاختبارات
    try:
        caps = provider.capabilities
    except Exception:
        return tuple(out)
    for net in caps.crypto_txid_networks:
        out.append(f"{provider_name}_usdt_{net.lower()}")
    return tuple(out)


# ثابت توافقي للقراءة المتزامنة (القيمة الحية الوحيدة في V18 — TSA)
AUTO_PROVIDERS = ("tsa_sham", "tsa_syriatel")


async def syriatel_eligible_accounts() -> list[tuple[str, str]]:
    """[V20-P2/D-3] الحسابات المؤهلة لاستقبال إيداع سيريتيل: الرئيسي
    (tsa_syriatel_gsm + tsa_syriatel_cash_code) **و** الإضافية
    (tsa_syriatel_accounts) — بشرط اكتمال الثنائي (رقم+كود) وبلا تكرار
    (حساب بلا كود يُستبعد: عقد الخصوصية V8/D-17 — الرقم لا يُعرض أبداً).

    يستهلكها (مقياس واحد لثلاثة أسئلة):
      * ``pick_syriatel_account`` (التناوب الدقيقي — V8)؛
      * ``auto_journey_blockers`` (سيريتيل جاهز = قائمة غير فارغة)؛
      * ``show_auto_intro`` لسطر الشفافية المشروط عند تعدد ≥ 2 (O-3/D-3:
        «قد يختلف كود المتجر بين الزيارات» — حساب واحد = لا ضجيج نصي).
    """
    from services.settings_service import settings_service as _ss
    primary_gsm = await _ss.get_tsa_syriatel_gsm()
    primary_code = await _ss.get_tsa_syriatel_cash_code()
    entries: list[tuple[str, str]] = []
    if primary_gsm and primary_code:
        entries.append((primary_gsm, primary_code))
    for acc in await _ss.get_tsa_syriatel_accounts():
        gsm, code = str(acc.get("gsm") or ""), str(acc.get("code") or "")
        if gsm and code and (gsm, code) not in entries:
            entries.append((gsm, code))
    return entries


async def auto_journey_blockers(provider: str) -> list[str]:
    """[V12] مفاتيح i18n لما يمنع رحلة المزوّد التلقائية الآن — بترتيب ثابت
    قابل للعرض حرفياً في مصفوفة البوابة. قائمة فارغة = الرحلة جاهزة فعلاً."""
    from services.settings_service import SettingsService as _ss
    blockers: list[str] = []

    if await _ss.is_tsa_auto_paused():
        blockers.append("tsaadm_circuit_open")

    if provider in ("tsa_sham", "tsa_syriatel") or provider.endswith(
            ("_sham", "_syriatel")):
        # فحص المفتاح صريح: بلا مفتاح التحقق يموت حتماً (TsaAuthError) —
        # الصدق قبل الوعد (شارة/توجيه لا يَعِدان بما سيفشل).
        # [V18/PHASE_7/ز-4] الفحص محايد باسم المزوّد (prefix — على tsa نفس
        # المقياس القائم حرفياً، ويوم apisyria يفحص مفتاحها لا مفتاح TSA).
        if not await _ss.is_payment_key_available(provider.split("_", 1)[0]):
            blockers.append("tsaadm_diag_key_missing")

    if provider == "tsa_sham":
        if not await _ss.is_tsa_auto_deposit_enabled():
            blockers.append("tsaadm_diag_master_off")
        if not await _ss._kv_flag("tsa_sham_enabled"):
            blockers.append("tsaadm_diag_provider_off")
        if not await _ss.get_tsa_sham_address():
            blockers.append("tsaadm_diag_sham_dest")
    elif provider == "tsa_syriatel":
        if not await _ss.is_tsa_auto_deposit_enabled():
            blockers.append("tsaadm_diag_master_off")
        if not await _ss._kv_flag("tsa_syriatel_enabled"):
            blockers.append("tsaadm_diag_provider_off")
        # سيريتيل: الرئيسي **أو** أي حساب إضافي مكتمل (رقم+كود) — نفس مقياس
        # syriatel_eligible_accounts (رقم بلا كود لا يُعرض للزبون — عقد الخصوصية).
        if not await syriatel_eligible_accounts():
            blockers.append("tsaadm_diag_syr_account")
    elif provider.endswith("_usdt_trc20") or provider.endswith("_usdt_bep20"):
        # [V18/PHASE_4 / D-10] رحلة USDT-TXID (خاملة على TSA — قدرة فارغة —
        # وتعمل يوم تفعيل apisyria): الجاهزية = مفتاح المزوّد + عنوان
        # المحفظة الثابت (KV payment_usdt_address_{NETWORK} — يضبطه الأدمن).
        # [V18/PHASE_7/ز-4] فحص المفتاح محايد باسم المزوّد (prefix).
        if not await _ss.is_payment_key_available(
                provider.split("_usdt_", 1)[0]):
            blockers.append("tsaadm_diag_key_missing")
        network = ("TRC20" if provider.endswith("_usdt_trc20")
                   else "BEP20")
        if not await _ss.get_payment_usdt_address(network):
            blockers.append("payadm_diag_usdt_address")
    else:
        # مزوّد مجهول: كل شيء غير جاهز بحكم التعريف (عقد V7: fail-closed).
        blockers.append("tsaadm_diag_provider_off")
    return blockers


async def is_auto_journey_ready(provider: str) -> bool:
    """هل رحلة المزوّد التلقائية ستعمل فعلاً الآن؟ ``not blockers`` حرفياً —
    المقياس الموحّد (توجيه + شارة + مصفوفة البوابة + إرشاد الإضافة)."""
    return not await auto_journey_blockers(provider)
