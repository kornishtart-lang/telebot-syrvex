"""utils/callback_answers.py — مساعد «الإجابة الواحدة» (NAV-CAT v3.0 / المحور A.5).

[PHASE_0 / P0-0.10] قاعدة R14: تيليجرام تجيز ``callback.answer()`` واحدة لكل
استعلام — أي استدعاء ثانٍ على نفس الاستعلام يرفع ``TelegramBadRequest``
("query is too old / already answered") يلتقطه وسيط الأخطاء فيمحو حالة FSM
ويبلّغ الأدمن «🚨 خطأ في النظام» (P-57).

``answer_once(callback, ...)`` يجيب الاستعلام مرة واحدة فقط ويبتلع بأمان أي
استدعاء لاحق على نفس كائن الاستعلام (Idempotent per CallbackQuery object).
قاعدة الاستخدام الملزمة (R14): يُستدعى مرة في بداية المعالج (أو عند أي فرع
خروج مبكر حصري)، وبعد أي نداء مزود/عملية بطيئة (> 3 ثوانٍ) يُمنع
``callback.answer()`` نهائياً — كل إشعار لاحق عبر ``edit_text``.

التعليم (marking): كائنات aiogram 3 CallbackQuery نماذج pydantic مجمَّدة
(frozen) — التعليم عبر ``object.__setattr__`` الذي يعمل على النماذج
المجمَّدة (متحقق منه في بيئة aiogram 3.7)، وبلا اسم حقل يتعارض مع نموذج
تيليجرام. فشل التعليم (كائنات غريبة/مترجمة) لا يكسر المسار أبداً.
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# اسم علامة «أُجيب هذا الاستعلام» على كائن CallbackQuery — بادئة خاصة
# بنا كي لا تتصادم مع حقول نموذج تيليجرام.
_ANSWERED_ATTR = "_navcat_answered_once"


async def answer_once(callback, text: Optional[str] = None,
                      show_alert: bool = False) -> None:
    """إجابة استعلام الكولباك مرة واحدة على الأكثر (R14).

    - الاستدعاء الأول يجيب فعلياً (يمرر text/show_alert كما هي).
    - أي استدعاء لاحق على نفس كائن الاستعلام يُبتلع بأمان (no-op).
    - تعليم الكائن يتم حتى لو فشلت الإجابة نفسها (استعلام عتيق مثلاً) —
      محاولة إجابة ثانية على استعلام ميت بلا معنى، والاستثناء الأصلي
      يُمرَّر للمستدعي كما في السلوك القائم (وسيط الأخطاء يتعامل معه).
    - ``callback=None`` (مكالمات برمجية بلا استعلام) = no-op فوري.
    """
    if callback is None:
        return
    if getattr(callback, _ANSWERED_ATTR, False):
        # استعلام أُجيب من قبل — الإجابة الثانية ترفع TelegramBadRequest
        # (P-57)؛ الابتلاع الآمن هو عقد هذه الدالة.
        logger.debug("answer_once: query already answered — suppressed")
        return
    try:
        await callback.answer(text=text, show_alert=show_alert)
    finally:
        try:
            object.__setattr__(callback, _ANSWERED_ATTR, True)
        except Exception as mark_err:  # كائنات لا تقبل التعليم — لا نكسر المسار
            logger.debug("answer_once: marking failed: %s", mark_err)


__all__ = ["answer_once"]
