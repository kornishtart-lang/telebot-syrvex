"""services/deposit_account_search.py — [V21.3 — قرار المالك 2026-12-09
بلاغ الميدان: «عند اضافة اكثر من رقم سرتيل كاش عند المزود … يجب ان يظهر له
اكثر من رقم وانحول لاي رقم كان كل ما عليه ارسال رقم عملية التحويل فقط
والبوت بنفسه يجب ان يعرف لاي كود تابع ويتحقق من العملية»].

المسألة الجذرية القائمة (V8/V20-P2): الرحلة كانت تختار **حساباً واحداً**
للتناوب وتعرض كوده وحده؛ التحقق يقع على ذلك الحساب حصراً — فأي زبون حوّل
إلى كود آخر من أكواد المتجر (أو كود رآه في زيارة سابقة) يعطي found=false
إلى الأبد وتُغلق رحلته رغم أن المال وصل فعلاً.

العقد الجديد (V21.3/D-1): الزبون يرى **كل** الأكواد المؤهلة و يحوّل إلى
أيٍّ منها؛ التحقق يبحث رقم العملية عبر **كل** الحسابات المؤهلة فيحدّد
البوت أيّ حساب قبض المال ويستخرج العملية منه — الزبون لا يذكر الكود أصلاً.

فُصل كوحدة مستقلة احتراماً لحد الـ500 سطر لملفات الخطة (deposit_auto_service
عند الحافة 496 — عرف V15-SPLIT): المسار الحي (verify_and_credit) والمصالحة
(tsa_jobs) يستهلكانه معاً — مقياس واحد لمسارين.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)


async def pick_syriatel_account() -> tuple[Optional[str], Optional[str]]:
    """[V8-JOURNEY-FIX — تقاعد من الاستهلاك في V21.3/D-1] اختيار حساب
    سيريتيل للتناوب (دقيقة بدقيقة) — بقي موصولاً كـ Facade (كل مستورد/
    رقعة اختبار قائمة تعمل) لكن الرحلة اليوم تعرض كل الأكواد وتتحقق
    مروحاً فلا تناوب أحادياً بعد الآن.

    الحسابات المؤهلة = القائمة الموحدة ``syriatel_eligible_accounts``
    ([V20-P2/D-3] — رئيسي + إضافية بثنائي مكتمل (رقم+كود) بلا تكرار؛
    حساب بلا كود لا يُعرض للزبون — الرقم محجوب دوماً).
    """
    from services.deposit_readiness import syriatel_eligible_accounts
    entries = await syriatel_eligible_accounts()
    if not entries:
        return None, None
    idx = int(time.time() // 60) % len(entries)
    return entries[idx]


async def find_syriatel_tx_any_account(
        pay_provider, tx_id: str,
        preferred_gsm: str = "") -> tuple[Optional[object], Optional[str],
                                          Optional[str]]:
    """[V21.3/D-1 — O-1] بحث رقم عملية سيريتيل عبر كل الحسابات المؤهلة.

    * الترتيب: حساب الرحلة المفضل (``preferred_gsm`` — TH-4 على الصف)
      أولاً ثم بقية المؤهلة (رئيسي + إضافية — ``syriatel_eligible_accounts``)
      بلا تكرار؛ بلا حسابات موجهة إطلاقاً → نداء واحد بوجهة المزوّد
      الرئيسية (``gsm=""`` — سلوك ما قبل V8 حرفياً).
    * يعيد ``(tx, matched_gsm, reject_reason)``: أول حساب يجد العملية
      (الشرط الثلاثي D12 داخل العميل) يُعاد فوراً مع رقمه (يُسجَّل على
      الصف — الأدمن يرى أيّ حساب قبض المال فعلاً).
    * ``outgoing`` على أي حساب = إشارة احتيال حتمية (سحب قُدِّم إيداعاً)
      → توقف فوري وإرجاع السبب (لا مزيد من النداءات).
    * أي رفض لحظي آخر (``status=0`` أثناء تسجيل العملية) يُحفظ كسبب
      أخير (يفضَّل على found=false الصامت) — نفس دلالة المسار الأحادي.
    * أخطاء المزوّد (429/502/503/استثناء) **تُرفع كما هي** — ترجمة
      النتائج (OUTCOME_*) مسؤولية ``verify_and_credit`` كما كان.
    """
    from services.deposit_readiness import syriatel_eligible_accounts
    gsms: list[str] = []
    preferred = (preferred_gsm or "").strip()
    if preferred:
        gsms.append(preferred)
    for gsm, _code in await syriatel_eligible_accounts():
        gsm = str(gsm or "").strip()
        if gsm and gsm not in gsms:
            gsms.append(gsm)
    if not gsms:
        gsms = [""]          # وجهة المزوّد الرئيسية (بلا حسابات موجهة)
    last_reject: Optional[str] = None
    for gsm in gsms:
        tx = await pay_provider.find_syriatel_tx(tx_id, gsm)
        if tx is not None:
            return tx, (gsm or None), None
        reject = str(getattr(pay_provider, "last_reject_reason", None) or "")
        if reject == "outgoing":
            return None, None, reject
        if reject:
            last_reject = last_reject or reject
    return None, None, last_reject
