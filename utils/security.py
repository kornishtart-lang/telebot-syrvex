"""
utils/security.py — حماية XSS الشاملة + تشفير القيم الحساسة at-rest
 Added Fernet encryption for sensitive values (API keys etc.)
 ENCRYPTION_KEY مستقل عن BOT_TOKEN.
 decrypt_value أصبح Fail-Closed — يرفع DecryptionError.

يوفر دالتَي esc() وsafe_html() لتنقية كل نص
يصدر بـ parse_mode=HTML ومنع حقن HTML Tags.
كما يوفر encrypt_value/decrypt_value لتخزين الأسرار في DB بشكل مشفَّر.
"""
import html
import logging
from typing import Any, List, Optional

logger = logging.getLogger(__name__)


def esc(text: Any) -> str:
    """
    تنقية نص واحد من HTML الخطير.
    بديل مباشر لأي {variable} مدمج في f-string مع parse_mode=HTML.

    مثال:
        f"👤 المستخدم: {esc(username)}"
    """
    if text is None:
        return ""
    return html.escape(str(text))


def safe_html(template: str, **kwargs: Any) -> str:
    """
    تنسيق قالب HTML مع تنقية تلقائية لجميع المتغيرات.
    يُطبق html.escape() على كل قيمة قبل التنسيق.

    مثال:
        safe_html("👤 المستخدم: {name} (<code>{uid}</code>)", name=username, uid=user_id)
    """
    escaped = {key: html.escape(str(value)) if value is not None else "" for key, value in kwargs.items()}
    return template.format(**escaped)


# ──────────────────────────────────────────────────────────────────────────
# Fernet encryption for sensitive values at-rest
# ──────────────────────────────────────────────────────────────────────────

# استثناء مخصص لفشل فك التشفير — يُميِّزه عن ValueError
# العادي ويُتيح للمُستدعي التقاطه بنوعه بدل try/except Exception الواسع.
class DecryptionError(Exception):
    """يُرفع عندما يفشل decrypt_value في فك تشفير قيمة (CRIT-003: Fail-Closed).

    الأسباب المحتملة:
      - القيمة النصية ليست Fernet token صالحاً (تالفة أو مُعدَّلة).
      - ENCRYPTION_KEY خاطئ (لا يطابق المفتاح الذي شُفِّرت به).
      - القيمة نص صريح قديم (قبل تفعيل التشفير) — يجب تشغيل migrate_encrypt_pii.py.
    أي شخص يلتقط هذا الاستثناء يجب أن يقرر صراحةً ماذا يفعل: إخفاء الحقل،
    إظهار placeholder، أو رفض العملية. إرجاع النص المشفَّر كما-is يُعدِّل
    Fail-Open وهو ممنوع.
    """
    pass


_FERNET = None
# Multi-Key Fernet لدوران المفاتيح الآمن.
# _FERNETS قائمة مفاتيح: الأول يُستخدم للتشفير، الكل يُجرَّب للفك.
# هذا يسمح بدوران المفاتيح بدون فقدان البيانات:
# 1. أضِف المفتاح الجديد في بداية ENCRYPTION_KEYS
# 2. أعد التشغيل (البيانات الجديدة تُشفَّر بالجديد)
# 3. شغِّل scripts/migrate_encryption_key.py (يُعيد تشفير البيانات القديمة)
# 4. أزِل المفتاح القديم من ENCRYPTION_KEYS
# التوافق الخلفي: لو ENCRYPTION_KEYS فارغ لكن ENCRYPTION_KEY (مفرد) موجود،
# نستخدمه كمفتاح واحد.
_FERNETS: List[Any] = []


def _build_fernet_from_key_str(key_str: str):
    """ Build a Fernet instance from a STRICT 44-char urlsafe-b64 key.

    Policy: fail-closed. Only a ready-made Fernet key (44 chars) is accepted.
      - The legacy base64-32-byte-raw fallback was REMOVED (confusing, unnecessary).
      - The legacy passphrase-derivation fallback was REMOVED (insecure,
        brute-forceable; previously accepted ANY string and silently produced
        a Fernet instance, defeating the purpose of encryption).
        See phase_1_encryption_keys.md §4 VULN-1.1.

    Raises:
        RuntimeError: if cryptography is not installed, if key_str is not
                      exactly 44 chars, or if Fernet rejects it as invalid.
                      Callers (e.g. _init_fernets) are expected to catch
                      RuntimeError per-key so multi-key rotation can skip
                      a single bad key without aborting startup.
    """
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise RuntimeError(
            "cryptography package is not installed. "
            "Install with: pip install cryptography"
        )

    if not key_str or len(key_str) != 44:
        raise RuntimeError(
            f"ENCRYPTION_KEY must be a 44-char urlsafe-b64 Fernet key "
            f"(got length={len(key_str) if key_str else 0}). "
            f"Generate with: "
            f"python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )

    try:
        f = Fernet(key_str.encode("utf-8"))
        f.decrypt(f.encrypt(b"__probe__"))  # round-trip probe
        return f
    except Exception as e:
        raise RuntimeError(
            f"ENCRYPTION_KEY is not a valid Fernet key: {e}. "
            f"Generate a new one with Fernet.generate_key()."
        )


def _init_fernets() -> None:
    """ يبني قائمة Fernet instances من ENCRYPTION_KEYS أو ENCRYPTION_KEY.

    الترتيب:
      - ENCRYPTION_KEYS (مفصولة بفواصل): كل مفتاح يصبح Fernet منفصل.
        الأول يُستخدم للتشفير، الكل يُجرَّب للفك بالترتيب.
      - لو ENCRYPTION_KEYS فارغ، نستخدم ENCRYPTION_KEY (مفرد) للتوافق الخلفي.
      - لو كلاهما فارغ، نرفع RuntimeError (Fail-Closed).

    ملاحظة: لا نخزّن قيم المفاتيح في السجلات (أمني).
    """
    global _FERNETS, _FERNET

    from config.settings import ENCRYPTION_KEY
    # ENCRYPTION_KEYS قد لا يكون موجوداً في الإعدادات القديمة — نقرأه بأمان.
    try:
        from config.settings import ENCRYPTION_KEYS  # type: ignore
    except ImportError:
        ENCRYPTION_KEYS = ""

    keys_str = (ENCRYPTION_KEYS or "").strip() or (ENCRYPTION_KEY or "").strip()
    if not keys_str:
        # مفتاح مستقل إلزامي — لا fallback على BOT_TOKEN.
        raise RuntimeError(
            "ENCRYPTION_KEYS/ENCRYPTION_KEY is not set. Refusing to encrypt/decrypt sensitive values. "
            "Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\" "
            "and set it as the ENCRYPTION_KEYS environment variable (comma-separated for multi-key)."
        )

    # لو ENCRYPTION_KEYS موجود، استخدمه كقائمة. وإلا استخدم ENCRYPTION_KEY كمفتاح واحد.
    if (ENCRYPTION_KEYS or "").strip():
        keys = [k.strip() for k in ENCRYPTION_KEYS.split(",") if k.strip()]
    else:
        keys = [ENCRYPTION_KEY.strip()] if ENCRYPTION_KEY else []

    if not keys:
        raise RuntimeError(
            "ENCRYPTION_KEYS parsed to empty list. Refusing to operate without a valid key."
        )

    new_fernets: List[Any] = []
    for k in keys:
        # _build_fernet_from_key_str now raises RuntimeError
        # on any malformed key (was: returned None). For multi-key rotation
        # scenarios we still want to skip a single bad key with a warning
        # rather than abort the whole startup. The "no valid keys" backstop
        # below still fires if every key fails.
        try:
            f = _build_fernet_from_key_str(k)
        except RuntimeError as build_err:
            logger.warning(
                "Failed to build Fernet from a key (length=%d, prefix=%r): %s. Skipping.",
                len(k), k[:7], build_err,
            )
            continue
        new_fernets.append(f)

    if not new_fernets:
        raise RuntimeError(
            "ENCRYPTION_KEYS is set but no key could be parsed into a valid "
            "Fernet (each key must be a 44-char urlsafe-b64 Fernet key)."
        )

    _FERNETS = new_fernets
    # للحفاظ على التوافق الخلفي: _FERNET يشير لأول مفتاح (للـ code paths القديمة).
    _FERNET = new_fernets[0]
    logger.info(
        "Initialized %d Fernet key(s). First key is used for encryption; "
        "all keys are tried for decryption.", len(_FERNETS)
    )


def _get_fernet():
    """ Lazy-load Fernet (الأول) باستخدام ENCRYPTION_KEYS/ENCRYPTION_KEY.

    يحافظ على نفس الـ contract القديم: يُرجع Fert instance واحد.
    للتشفير، استخدم encrypt_value (يستخدم الأول دائماً).
    لفك التشفير، استخدم decrypt_value (يجرب كل المفاتيح).

     Previously derived the Fernet key from BOT_TOKEN
    via SHA-256 — this coupled message-channel secrecy (BOT_TOKEN) with
    data-at-rest secrecy (ENCRYPTION_KEY) and allowed anyone with BOT_TOKEN
    access (e.g. a BotFather operator) to decrypt all PII. Now we require a
    dedicated ENCRYPTION_KEY/ENCRYPTION_KEYS.

    Raises:
        RuntimeError: if no ENCRYPTION_KEY/ENCRYPTION_KEYS is set, or if cryptography
                      is not installed.
    """
    if _FERNET is not None and _FERNETS:
        return _FERNET
    _init_fernets()
    return _FERNET


def _get_all_fernets() -> List[Any]:
    """ يُرجع قائمة كل Fernet instances المتاحة لفك التشفير.

    يستخدمها decrypt_value ليجرب كل المفاتيح بالترتيب حتى يجد المطابق.
    هذا يسمح بفك تشفير البيانات القديمة بعد دوران المفاتيح.
    """
    if not _FERNETS:
        _init_fernets()
    return _FERNETS


def encrypt_value(value: str) -> str:
    """[POLICY:fail-closed] تشفير قيمة نصية.

     Fail-CLOSED للقيم الحساسة: إذا لم يكن التشفير متاحاً
    (cryptography غير مثبَّت أو ENCRYPTION_KEY فارغ) نُطلق RuntimeError بدل تخزين نص صريح.
    هذا يمنع وقوع قيم حساسة (مفاتيح API، بيانات اعتماد) في قاعدة البيانات بنص صريح
    بصمت. القيمة الفارغة تُرجع كما هي (لا حاجة لتشفيرها).

     يستخدم ENCRYPTION_KEY المستقل (لا BOT_TOKEN).
    """
    if value is None or value == "":
        return ""
    f = _get_fernet()
    # _get_fernet() raises RuntimeError if unavailable — no silent fail-open.
    return f.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_value(encrypted: str) -> str:
    """[POLICY:fail-closed] فك تشفير قيمة نصية.

     Multi-Key: يجرب كل المفاتيح في _FERNETS بالترتيب.
    الأول الذي ينجح يُرجع النتيجة. لو فشل الجميع، يرفع DecryptionError.
    هذا يسمح بفك تشفير البيانات القديمة بعد دوران المفاتيح بدون فقدانها.

     Fail-Closed: إذا فشل فك التشفير (قيمة تالفة،
    مفتاح خاطئ، أو نص صريح قديم قبل تفعيل التشفير) نُطلق DecryptionError بدل
    إرجاع النص المشفَّر أو النص الصريح كما-is. الفشل الصامت يُتيح:
      - تسريب النص الصريح للقارئ (إذا أعطيناه encrypted كما-is).
      - إخفاء مشاكل تكامل البيانات (صفوف غير مُشفَّرة تظهر طبيعية).
    المُستدعي مسؤول عن التقاط DecryptionError وعرض placeholder مناسب أو
    رفض العملية. للتوافق مع البيانات القديمة، شغِّل migrate_encrypt_pii.py
    أولاً (يُشفِّر كل نص صريح قديم) قبل تفعيل هذا الكود في الإنتاج.

    ملاحظة: القيمة الفارغة تُرجع كما هي (لا حاجة لفك تشفيرها).
    """
    if encrypted is None or encrypted == "":
        return ""
    # نجرب كل المفاتيح بدل مفتاح واحد. هذا يسمح بدوران المفاتيح.
    fernets = _get_all_fernets()  # raises RuntimeError if no key configured
    last_err: Optional[Exception] = None
    for f in fernets:
        try:
            return f.decrypt(encrypted.encode("utf-8")).decode("utf-8")
        except Exception as decrypt_err:
            # جرِّب المفتاح التالي
            last_err = decrypt_err
            continue
    # كل المفاتيح فشلت — Fail-Closed.
    # لا تُرجع النص المشفَّر أو النص الصريح. ارفع DecryptionError صراحةً.
    raise DecryptionError(
        f"Failed to decrypt value with all {len(fernets)} key(s) "
        f"(token corrupted, all ENCRYPTION_KEYS wrong, or legacy plaintext not migrated). "
        f"Length={len(encrypted)}, prefix={encrypted[:7]!r}. Last error: {last_err}"
    ) from last_err


def decrypt_value_or_default(encrypted: str, default: str = "—") -> str:
    """[POLICY:fail-closed] فك تشفير قيمة مع fallback آمن للعرض.

    للسياقات التي لا يُفضَّل فيها تعطل الواجهة عند فشل فك التشفير (مثل عرض
    قائمة بروكسيات — لا نُريد أن تتعطل القائمة كلها بسبب صف واحد تالف).
    للسياقات الأمنية الحساسة (نسخ بيانات اعتماد)، استخدم decrypt_value مباشرة
    لكي يُلتقط الفشل صراحةً.

     يُغلِّف DecryptionError ويُرجع default. لا يُرجع
    النص المشفَّر أو النص الصريح أبداً.
    """
    if not encrypted:
        return default
    try:
        return decrypt_value(encrypted)
    except DecryptionError as e:
        logger.warning(
            "decrypt_value_or_default: returning placeholder '%s' due to: %s",
            default, e,
        )
        return default
