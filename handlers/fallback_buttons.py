"""
handlers/fallback_buttons.py — [PHASE_10.P3v2 / F6 / M-02] الحارس الأخير
لكولباكات بلا معالج متطابق.

المشكلة (M-02): أزرار الرحلة القديمة (confirm_final_purchase / skip_coupon /
srvopt: / dep_method: …) تظل ظاهرة في رسائل سابقة؛ ضغطتها بعد فقدان حالة
FSM ← لا معالج يجيب (المعالجات الحقيقية مفلترة بالحالة) ← **دوّار تحميل
للأبد** (الميدلوير الخارجي لا يعمل بلا معالج متطابق).

الحل: راوتر أخير يُسجَّل بعد كل الراوترات (بعد legacy_buttons حرفياً) يلتقط
أي كولباك لم يلتقطه أحد قبله ويجيب toast مهذباً: «انتهت صلاحية هذه
العملية — ابدأ من جديد». لا يبتلع شيئاً:
  * الكولباكات المسجلة يلتقطها راوترها الأصلي أولاً (ترتيب التسجيل).
  * الكولباكات غير المسجلة يرفضها AdminMiddleware قبل الوصول إلينا
    (fail-closed برسالتها الخاصة).
  * البقايا الوحيدة التي تصلنا: مسجلة عبرت الميدلوير لكن معالجها مفلتر
    بحالة فُقدت — وهذا بالضبط ما يجب أن يُجاب لا أن يدور.
"""
import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery

from utils.translations import get_text

logger = logging.getLogger(__name__)

router = Router(name="fallback_buttons")


@router.callback_query(F.data)
async def handle_orphan_callback(callback: CallbackQuery, user=None):
    """الحارس الأخير — إجابة أي كولباك يتيم (بلا معالج متطابق)."""
    lang = "ar"
    try:
        if user is not None and getattr(user, "language", None):
            lang = user.language
    except Exception:
        pass
    logger.info(
        "[F6/M-02] كولباك بلا معالج (حالة فُقدت غالباً): %r user=%s",
        callback.data, getattr(callback.from_user, "id", "?"),
    )
    try:
        await callback.answer(
            get_text("operation_expired_retry", lang), show_alert=False)
    except Exception:
        # الرد قد يكون استهلك مسبقاً — لا نرفع أبداً (حارس ختامي).
        pass
