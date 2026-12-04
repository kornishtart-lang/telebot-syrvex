"""
utils.i18n — نقطة الدخول الموحَّدة لمساعدات التدويل (i18n).

يجمع هذا الملف مساعدات اللغة المُوزَّعة سابقاً على ملفَّين:
  - ``utils.translations.get_user_language`` — دالة متزامنة (sync) تستقبل
    كائن ``User`` وتُرجع لغته المخزَّنة (أو ``"ar"`` كـ fallback). تُستخدم
    في المعالجات التي تستقبل ``user: User`` مُحقوناً من middleware.
  - ``utils.user_lang.fetch_user_language`` — دالة غير متزامنة (async)
    تستقبل ``user_id: int`` (telegram_id) وتجلب اللغة من قاعدة البيانات
    عبر جلسة منفصلة آمنة. تُستخدم في سياقات لا تتوفر فيها كائن ``User``
    (مثل inline queries و chosen_inline_result).

الهدف من هذا الملف (النمط 1 من تقرير تحليل التعقيد — DRY):
توحيد نقطة استيراد مساعدات اللغة في مكان واحد، بحيث تستدعي الملفات
الجديدة دالة واحدة موحَّدة:

    from utils.i18n import get_user_language, fetch_user_language

بدل الاستيراد من ملفَّين منفصلين (``utils.translations`` و ``utils.user_lang``).
هذا يُسهّل الصيانة المستقبلية ويمنع تكرار منطق جلب اللغة.

ملاحظات:
  - هذا الملف يُعيد التصدير فقط (re-export) — لا يُعرِّف دوال جديدة،
    ولا يُغيِّر سلوك أي دالة موجودة.
  - يُجهِّز نقطة الاستيراد الموحَّدة لموجات الـ refactoring القادمة.
"""
# استيراد وتُصدير الدالتين الموحَّدتين من مصادرهما الأصلية
from utils.translations import get_user_language  # noqa: F401 (sync, takes User)
from utils.user_lang import fetch_user_language   # noqa: F401 (async, takes user_id)

__all__ = [
    "get_user_language",
    "fetch_user_language",
]
