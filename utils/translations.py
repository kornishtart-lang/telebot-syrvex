import os
import re
import json
import logging

logger = logging.getLogger(__name__)

#: [NAV-CAT v3.0 / المرحلة 4] عنصر نائب غير معوّض في قالب ترجمة ({amount} مثلاً)
#: — يُحذف عرضاً كي لا يصل نص مكسور للزبون (انظر translate_if_key).
_PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")

# المسار الأساسي لملفات الترجمة (locales)
LOCALES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")

# ذاكرة تخزين مؤقت للترجمات (Cache) لتجنب القراءة المتكررة من القرص وتحسين الأداء
_translations_cache = {}

def load_translations(lang: str) -> dict:
    """
    تحميل ملف الترجمة للغة معينة من القرص.
    يتم تخزين النتائج في الذاكرة المؤقتة لسرعة الوصول لاحقاً.
    """
    if lang in _translations_cache:
        return _translations_cache[lang]
    
    file_path = os.path.join(LOCALES_DIR, f"{lang}.json")
    if not os.path.exists(file_path):
        logger.warning(f"ملف الترجمة للغة '{lang}' غير موجود في المسار: {file_path}")
        return {}
    
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            _translations_cache[lang] = data
            return data
    except Exception as e:
        logger.error(f"خطأ أثناء تحميل ملف الترجمة {file_path}: {e}")
        return {}

def get_text(key: str, lang: str = "ar", **kwargs) -> str:
    """
    الحصول على النص المترجم بناءً على المفتاح واللغة.
    يدعم تمرير متغيرات ليتم دمجها في النص (Format).
    يدعم نظام الـ Fallback (العودة للغة العربية إذا لم يوجد النص باللغة المطلوبة).
    """
    if not lang:
        lang = "ar"
        
    # محاولة جلب النص من اللغة المطلوبة
    translations = load_translations(lang)
    text = translations.get(key)
    
    # نظام العودة للغة العربية (Fallback) لضمان عدم ظهور نصوص فارغة للمستخدم
    if text is None and lang != "ar":
        translations_ar = load_translations("ar")
        text = translations_ar.get(key)
        
    # إذا لم يوجد النص إطلاقاً، يتم إرجاع اسم المفتاح لسهولة تتبع الأخطاء البرمجية
    if text is None:
        return f"[[{key}]]"
    
    # تعويض المتغيرات في النص إن وجدت (مثلاً: "مرحباً {name}")
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError) as e:
            logger.error(f"خطأ في تنسيق النص للمفتاح '{key}' في اللغة '{lang}': {e}")
            return text
            
    return text

def reload_translations(lang: str = None) -> None:
    """
     إعادة تحميل الترجمات من القرص (Hot Reload).
    إذا لم تُحدَّد لغة، يتم إعادة تحميل جميع اللغات المُخزَّنة.
    """
    global _translations_cache
    if lang:
        _translations_cache.pop(lang, None)
        logger.info(f"[i18n] تم مسح cache اللغة '{lang}' — سيُعاد التحميل عند الطلب التالي")
    else:
        _translations_cache.clear()
        logger.info("[i18n] تم مسح جميع ترجمات الـ cache — سيُعاد التحميل عند الطلب التالي")


def get_user_language(user) -> str:
    """
    استخراج لغة المستخدم من كائن المستخدم (User Model) أو من قاموس البيانات.
    يرجع اللغة العربية 'ar' كخيار افتراضي.
    """
    if hasattr(user, "language") and user.language:
        return user.language
    if isinstance(user, dict):
        return user.get("language", "ar")
    return "ar"


def translate_if_key(message: str, lang: str = "ar", **kwargs) -> str:
    """[NAV-CAT v3.0 / المرحلة 4 — 4.10-ب] ترجمة رسالة قد تكون مفتاح i18n خاماً.

    بعض مسارات الخدمة (مثل سباق انتهاء الكوبون عند التأكيد النهائي —
    order_creation_service يعيد msg من validate_coupon وهو مفتاح مثل
    ``err_coupon_expired``) تُعيد مفتاح ترجمة خاماً بينما بقية المسارات
    تُعيد نصاً مترجماً جاهزاً. هذه الدالة تترجم المفتاح إن كان فعلاً
    مفتاحاً معروفاً في أي locale، وإلا تعيد النص كما هو (نص جاهز أصلاً).

    الفحص عبر عضوية القاموس (لا تنسيق نصي هش): مفتاح مثل ``err_coupon_expired``
    جملة إنجليزية identifier صرفة لا تُنتَج كنص نهائي لأي مستخدم.
    """
    if not message:
        return message
    for probe_lang in (lang, "ar", "en"):
        translations = load_translations(probe_lang)
        if translations and message in translations:
            text = get_text(message, lang, **kwargs)
            # قالب بمعامل لم يُمرَّر (err_coupon_min_amount بمسار السباق
            # مثلاً — المبلغ غير متاح هناك): نحذف العنصر النائب بدل عرضه
            # خاماً للمستخدم — لا نص مكسور يصل الزبون أبداً.
            if "{" in text:
                text = _PLACEHOLDER_RE.sub("", text)
            return text
    return message
