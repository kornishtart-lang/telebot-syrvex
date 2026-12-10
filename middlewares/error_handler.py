import logging
import re
import traceback
from html import escape
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery, Update

logger = logging.getLogger(__name__)

# رسائل خطأ احترافية للمستخدمين
FRIENDLY_ERROR_AR = (
    "⚠️ عذراً، حدث خطأ فني مؤقت.\n"
    "تم إبلاغ الفريق التقني تلقائياً وسيتم الإصلاح قريباً.\n"
    "يمكنك المحاولة مجدداً أو التواصل مع الدعم."
)
FRIENDLY_ERROR_EN = (
    "⚠️ Sorry, a temporary technical error occurred.\n"
    "Our team has been notified automatically.\n"
    "Please try again or contact support."
)


# [VULN-12.4] Generic secret redaction.
# Previously this module redacted a hardcoded list of secrets. Any secret NOT
# in the list — e.g. ENCRYPTION_KEY (which decrypts ALL PII!), SENTRY_DSN,
# or future *_KEY/*_SECRET/*_TOKEN/*_PASSWORD env vars — was leaked in full
# to admin DMs and log files on the first error.
# This function iterates over every attribute of config.settings that matches
# the secret pattern and redacts it. It auto-covers future additions to
# settings.py without code changes. It also re-extracts the password from
# DATABASE_URL (URL-embedded passwords are easy to miss when the URL itself
# is reconstructed from components).
_SECRET_PATTERN = re.compile(r".*(KEY|SECRET|TOKEN|PASSWORD|API_KEY)$", re.IGNORECASE)
# Hardcoded additions that don't match the suffix pattern but are sensitive:
_EXTRA_SENSITIVE_ATTRS = (
    "DATABASE_URL",
    "SENTRY_DSN",            # DSN contains an auth token
    "ENCRYPTION_KEYS",       # plural form (matches KEY but only as substring — be explicit)
)


def _redact_all_secrets(text: str) -> str:
    """Redact ALL secrets from ``text`` by iterating over config.settings attributes.

    Catches any attribute whose name matches ``*(KEY|SECRET|TOKEN|PASSWORD|API_KEY)$``
    (case-insensitive), plus DATABASE_URL, SENTRY_DSN, and ENCRYPTION_KEYS.

    For DATABASE_URL, also extracts the URL-embedded password (``user:pass@host``)
    and redacts it separately — the URL itself may be reconstructed from components
    elsewhere and bypass a pure-string match.
    """
    if not text:
        return text

    try:
        from config import settings as _settings_mod
    except Exception as imp_err:
        # If settings can't be imported, fall back to returning text unchanged —
        # we'd rather log a slightly-too-verbose traceback than crash inside the
        # exception handler.
        logger.debug(f"_redact_all_secrets: settings import failed: {imp_err}")
        return text

    for attr_name in dir(_settings_mod):
        if attr_name.startswith("_"):
            continue
        is_secret = (
            _SECRET_PATTERN.match(attr_name)
            or attr_name in _EXTRA_SENSITIVE_ATTRS
        )
        if not is_secret:
            continue
        try:
            value = getattr(_settings_mod, attr_name, None)
        except Exception:
            # Some settings may raise on access if env vars are missing — skip them.
            continue
        if not value:
            continue
        # Coerce to string (settings may be Decimal, int, Path, etc.).
        try:
            value_str = str(value)
        except Exception:
            continue
        # Skip short values — replacing "1" or "0" everywhere would corrupt tracebacks.
        if len(value_str) < 4:
            continue
        # Skip obviously-non-secret defaults (empty string, "None", "null", "localhost").
        if value_str.lower() in ("none", "null", "localhost", "", "0", "false", "true"):
            continue
        text = text.replace(value_str, f"[REDACTED:{attr_name}]")

        # Special handling for DATABASE_URL: also extract and redact the embedded password.
        if attr_name == "DATABASE_URL" and "@" in value_str and ":" in value_str.split("@")[0]:
            try:
                password = value_str.split("@")[0].split(":")[-1]
                if password and len(password) >= 3 and password in text:
                    text = text.replace(password, "[REDACTED:DB_PASSWORD]")
            except Exception:
                pass  # best-effort; URL structure varies

    return text


class ErrorHandlerMiddleware(BaseMiddleware):
    """
    ميدل وير مركزي لمعالجة الاستثناءات غير المتوقعة.
    - يمنع توقف البوت عند حدوث أخطاء غير معالجة.
    - يسجل تفاصيل الخطأ (Stack Trace) بالكامل في ملفات السجل.
    - يرسل تقارير أخطاء "منظفة" للمشرفين.
    - يعرض رسائل احترافية للمستخدمين.
    """

    async def __call__(
        self,
        handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: Dict[str, Any]
    ) -> Any:
        try:
            return await handler(event, data)

        except Exception as exc:
            # استخراج معلومات الحدث
            actual_event = None
            user_id = "غير معروف"
            from config.settings import DEFAULT_LANGUAGE
            user_lang = DEFAULT_LANGUAGE  # 

            if isinstance(event, Update):
                actual_event = event.message or event.callback_query
            elif isinstance(event, (Message, CallbackQuery)):
                actual_event = event

            if actual_event and actual_event.from_user:
                user_id = actual_event.from_user.id

            # تحديد لغة المستخدم
            user_obj = data.get("user")
            if user_obj and hasattr(user_obj, "language"):
                user_lang = user_obj.language or DEFAULT_LANGUAGE  # 

            # التقاط وتنظيف تفاصيل الخطأ (Traceback)
            full_traceback = traceback.format_exc()

            # [VULN-12.4] Generic secret redaction.
            # Replaces the previous hardcoded key list with a generic pattern
            # that catches ANY *_KEY / *_SECRET / *_TOKEN / *_PASSWORD attr
            # in config.settings, plus DATABASE_URL, SENTRY_DSN,
            # ENCRYPTION_KEYS. This closes holes where ENCRYPTION_KEY (which
            # decrypts ALL PII!) was being leaked to admin DMs and log files.
            # See _redact_all_secrets() above.
            sanitized_traceback = _redact_all_secrets(full_traceback)

            logger.critical(
                f"خطأ غير معالج | user_id={user_id} | "
                f"نوع_الخطأ={type(exc).__name__}: {exc}\n{sanitized_traceback}"
            )

            # إخطار المشرفين بتفاصيل تقنية منظفة
            bot = data.get("bot")
            if bot:
                try:
                    from config.settings import ADMIN_IDS
                    if ADMIN_IDS:
                        # تقرير محسّن للمشرفين مع مقتطف من الخطأ لتسهيل التشخيص
                        traceback_lines = sanitized_traceback.splitlines()
                        last_lines = "\n".join(traceback_lines[-5:]) # جلب آخر 5 أسطر من الخطأ
                        # حد رسائل Telegram: 4096 حرف
                        last_lines_truncated = last_lines[:500] if len(last_lines) > 500 else last_lines
                        admin_report = (
                            f"🚨 <b>خطأ في النظام</b>\n"
                            f"👤 user: <code>{user_id}</code>\n"
                            f"❌ type: <code>{escape(type(exc).__name__)}</code>\n"
                            f"📝 msg: <code>{escape(str(exc)[:150])}</code>\n"
                            f"<pre>{last_lines_truncated}</pre>"
                        )
                        # الحد القصوى لـ Telegram: 4096 حرف
                        if len(admin_report) > 4000:
                            admin_report = admin_report[:4000] + "\n...</pre>"
                        for admin_id in ADMIN_IDS:
                            try:
                                await bot.send_message(
                                    chat_id=admin_id,
                                    text=admin_report,
                                    parse_mode="HTML"
                                )
                            except Exception as notify_err:
                                logger.error(f"فشل إخطار المشرف {admin_id}: {notify_err}")
                except Exception as e:
                    logger.error(f"خطأ أثناء إخطار المشرفين: {e}")

            # مسح حالة FSM لمنع المستخدم من التعليق في حالة معطلة
            try:
                state = data.get("state")
                if state:
                    await state.clear()
            except Exception:
                pass  # non-critical

            # إرسال رسالة احترافية للمستخدم
            friendly_msg = FRIENDLY_ERROR_AR if user_lang == "ar" else FRIENDLY_ERROR_EN
            try:
                if isinstance(actual_event, Message):
                    await actual_event.answer(friendly_msg)
                elif isinstance(actual_event, CallbackQuery):
                    await actual_event.answer(friendly_msg, show_alert=True)
            except Exception as reply_err:
                logger.error(f"فشل إرسال رسالة الخطأ للمستخدم {user_id}: {reply_err}")

            return None
