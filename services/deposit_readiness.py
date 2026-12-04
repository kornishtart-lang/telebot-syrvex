"""services/deposit_readiness.py — المقياس الواحد لجاهزية الرحلة التلقائية
[V12-PAYMENT-HUB — جذر شكوى المالك 2026-12-04]

**الجذر المُثبت من الكود قبل V12:** للتشخيص مقياس وللتوجيه مقياس آخر —
تشخيص اللوحة (admin_tsa.tsa_admin_main) كان يفحص ``tsa_syriatel_gsm``
الرئيسي حصراً (يتجاهل كود العرض والحسابات الإضافية والعلم/القاطع)، بينما
توجيه الإيداع (deposit_step2) يفحص ``is_auto_journey_ready``. النتيجة عند
المالك: اللوحة تقول «ينقص عنوان شام كاش» وحدها، بينما رحلة سيريتيل وقعت
يدوية بلا أي تفسير — وجهتان تقولان أشياء متناقضة عن السؤال نفسه.

**عقد V12:** كل مستهلك يقرأ **مقياساً واحداً**: ``auto_journey_blockers``
(قائمة مفاتيح i18n لما يمنع الرحلة الآن) — تستهلكه:
  * توجيه الإيداع ``deposit_step2`` وشارة ⚡ في ``deposit_step1`` (عبر
    ``is_auto_journey_ready`` — ``not blockers``)؛
  * مصفوفة جاهزية بوابة الدفع (admin_tsa.tsa_admin_main)؛
  * إرشاد إضافة/تحرير طريقة الدفع (payments_code) — فلا يُفاجأ المشغّل
    برسالة «الشحن التلقائي غير متاح» من جهة الزبون أبداً.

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

# مزوّدات الرحلة التلقائية المعروفة (tsa_* — PAYMENT_PROVIDER_CODES في
# database/constants هي خريطة code→provider للمسار العام).
AUTO_PROVIDERS = ("tsa_sham", "tsa_syriatel", "tsa_crypto")


async def auto_journey_blockers(provider: str) -> list[str]:
    """[V12] مفاتيح i18n لما يمنع رحلة المزوّد التلقائية الآن — بترتيب ثابت
    قابل للعرض حرفياً في مصفوفة البوابة. قائمة فارغة = الرحلة جاهزة فعلاً."""
    from services.settings_service import SettingsService as _ss
    blockers: list[str] = []

    if await _ss.is_tsa_auto_paused():
        blockers.append("tsaadm_circuit_open")

    if provider in ("tsa_sham", "tsa_syriatel"):
        # فحص المفتاح صريح: بلا مفتاح التحقق يموت حتماً (TsaAuthError) —
        # الصدق قبل الوعد (شارة/توجيه لا يَعِدان بما سيفشل).
        if not await _ss.is_tsa_local_key_available():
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
        # pick_syriatel_account (رقم بلا كود لا يُعرض للزبون — عقد الخصوصية).
        from services.deposit_auto_service import pick_syriatel_account
        gsm, code = await pick_syriatel_account()
        if not (gsm and code):
            blockers.append("tsaadm_diag_syr_account")
    elif provider == "tsa_crypto":
        if not await _ss.is_tsa_crypto_kv_enabled():
            blockers.append("tsaadm_diag_provider_off")
        if not await _ss.is_tsa_merchant_key_available():
            blockers.append("tsaadm_diag_merchant_key")
        try:
            from monitoring.tsa_webhook import is_tsa_crypto_webhook_enabled
            if not await is_tsa_crypto_webhook_enabled():
                blockers.append("tsaadm_hint_crypto_webhook")
        except Exception as exc:  # فشل فحص الويب هوك = غير جاهز (fail-closed)
            logger.warning("V12: تعذر فحص ويب هوك الكريبتو: %s", exc)
            blockers.append("tsaadm_hint_crypto_webhook")
    else:
        # مزوّد مجهول: كل شيء غير جاهز بحكم التعريف (عقد V7: fail-closed).
        blockers.append("tsaadm_diag_provider_off")
    return blockers


async def is_auto_journey_ready(provider: str) -> bool:
    """هل رحلة المزوّد التلقائية ستعمل فعلاً الآن؟ ``not blockers`` حرفياً —
    المقياس الموحّد (توجيه + شارة + مصفوفة البوابة + إرشاد الإضافة)."""
    return not await auto_journey_blockers(provider)
