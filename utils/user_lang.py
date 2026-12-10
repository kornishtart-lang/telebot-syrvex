"""
 دالة موحَّدة لجلب لغة المستخدم من قاعدة البيانات عبر user_id.

تحل محل النسخ المكرَّرة لجلب لغة المستخدم (الأسماء المحلية السابقة
التي كانت موزَّعة على ملفات متعددة) بنسخ شبه متطابقة. تركيز السلوك
في مكان واحد يُسهّل الصيانة ويضمن تطبيق fallback موحَّد مع تسجيل
تحذيرات عند الفشل.

ملاحظة حول التسمية: لم نستخدم الاسم `get_user_language` لأنه محجوز من قِبَل
`utils/translations.py` (دالة متزامنة تستقبل User object).
"""
import logging

logger = logging.getLogger(__name__)


# دالة موحَّدة لجلب لغة المستخدم عبر user_id (telegram_id).
# تستخدم جلسة منفصلة دائماً (نفس نمط cleanup.py الآمن: `notify_session`)
# لتفادي تداخل المعاملات مع أي session خارجي قد يكون مفتوحاً في المُستدعي.
# lazy import داخل الدالة لتفادي أي circular import محتمل بين
# utils.user_lang و database.* و config.*.
# fallback إلى "ar" عند أي استثناء مع logger.warning — لا تبتلع صمتاً.
async def fetch_user_language(user_id: int) -> str:
    """جلب لغة المستخدم من قاعدة البيانات عبر telegram_id.

    Args:
        user_id: مُعرِّف تيليجرام للمستخدم (يطابق ``User.telegram_id``).

    Returns:
        كود اللغة المخزَّن في ``User.language`` (مثل ``"ar"`` / ``"en"``).
        عند غياب القيمة في قاعدة البيانات نُسقط إلى ``DEFAULT_LANGUAGE``
        من ``config.settings`` إن توفّر، ثم إلى ``"ar"`` كـ fallback أخير.
        عند أي استثناء نُسجِّل تحذيراً ونُرجع ``"ar"``.
    """
    try:
        # lazy imports لتفادي circular import
        from database.manager import db_manager
        from database.models import User
        from sqlalchemy import select

        # جلسة منفصلة دائماً (النمط الآمن من cleanup.py)
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(User.language).where(User.telegram_id == user_id)
            )
            lang = result.scalar()
            if lang:
                return lang
            # قيمة NULL في قاعدة البيانات — نُسقط لـ DEFAULT_LANGUAGE إن توفّر
            try:
                from config.settings import DEFAULT_LANGUAGE
                return DEFAULT_LANGUAGE
            except Exception:
                return "ar"
    except Exception as e:
        # لا تبتلع صامتاً — سجِّل تحذيراً مع user_id والاستثناء
        logger.warning(
            "[DRY-FIX-1] fetch_user_language(user_id=%s) failed: %r — "
            "falling back to 'ar'",
            user_id,
            e,
        )
        return "ar"
