"""
نظام الرسائل الذكي (Smart Messaging System)
يوفر دوال موحدة للتعامل مع الرسائل بطريقة ذكية تقلل تلوث المحادثة

All four helpers now handle TelegramRetryAfter (HTTP 429)
explicitly. Previously, a 429 from Telegram was caught by the bare
`except Exception` and silently swallowed — the message was lost, no retry,
no backoff, and downstream code received None without knowing the cause.
Now: on TelegramRetryAfter, we sleep `retry_after + 0.5s` and retry once.
If the retry also fails, we log and return None (matching the original
contract — callers must handle None defensively).
"""

import asyncio
import logging
from typing import Optional, Union
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup
from aiogram.exceptions import TelegramRetryAfter
from html import escape

logger = logging.getLogger(__name__)


async def _retry_on_429(coro_fn, *, max_retries: int = 1, op_name: str = "send"):
    """VULN-6.18: Execute a coroutine, retrying once on TelegramRetryAfter.

    Args:
        coro_fn: zero-arg callable returning a coroutine (so we can re-await).
        max_retries: how many times to retry after a 429 (default 1).
        op_name: human-readable operation name for logging.

    Returns:
        The coroutine's result, or None if all attempts fail.
    """
    last_exc = None
    for attempt in range(max_retries + 1):
        try:
            return await coro_fn()
        except TelegramRetryAfter as e:
            last_exc = e
            retry_after = float(getattr(e, "retry_after", 1)) + 0.5
            logger.warning(
                f"Telegram 429 during {op_name} (attempt {attempt + 1}/"
                f"{max_retries + 1}): retry_after={e.retry_after}s, sleeping {retry_after}s"
            )
            if attempt < max_retries:
                await asyncio.sleep(retry_after)
                continue
            else:
                logger.error(
                    f"{op_name} lost after {max_retries + 1} attempts "
                    f"(last error: {type(last_exc).__name__}: {last_exc})"
                )
                return None
        except Exception as e:
            # Non-429 error — log and return None (preserves original contract)
            logger.error(f"[MODULE] {op_name} failed with {type(e).__name__}: {e}")
            return None
    return None


async def smart_message(
    source: Union[Message, CallbackQuery],
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML",
    prefer_edit: bool = True
) -> Optional[Message]:
    """
    إرسال رسالة بطريقة ذكية:
    - إذا كانت من CallbackQuery: تحاول تعديل الرسالة الأصلية (edit_text)
    - إذا كانت من Message: ترسل رسالة جديدة (answer)
    - إذا فشل التعديل: تعود للإرسال الجديد
    - VULN-6.18: يُعالج TelegramRetryAfter بإعادة محاولة واحدة بعد الانتظار
    """
    async def _do_edit():
        await source.message.edit_text(
            text=text, reply_markup=reply_markup, parse_mode=parse_mode
        )
        return source.message

    async def _do_answer():
        if isinstance(source, Message):
            return await source.answer(
                text=text, reply_markup=reply_markup, parse_mode=parse_mode
            )
        elif isinstance(source, CallbackQuery):
            return await source.message.answer(
                text=text, reply_markup=reply_markup, parse_mode=parse_mode
            )
        return None

    try:
        if isinstance(source, CallbackQuery) and source.message and prefer_edit:
            result = await _retry_on_429(_do_edit, op_name="smart_message.edit_text")
            if result is not None:
                return result
            # Edit failed (429 exhausted or other error) — fall through to answer
            logger.debug("فشل تعديل الرسالة — سيتم الانتقال لإرسال رسالة جديدة.")
            return await _retry_on_429(_do_answer, op_name="smart_message.answer_fallback")

        # Message or no-edit path
        return await _retry_on_429(_do_answer, op_name="smart_message.answer")
    except Exception as e:
        logger.error(f"خطأ في دالة smart_message: {e}")
        return None


async def smart_edit(
    source: Union[Message, CallbackQuery],
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML"
) -> Optional[Message]:
    """
    محاولة تعديل الرسالة بشكل آمن.
    VULN-6.18: يُعالج TelegramRetryAfter بإعادة محاولة واحدة.
    """
    async def _do_edit():
        if isinstance(source, CallbackQuery) and source.message:
            await source.message.edit_text(
                text=text, reply_markup=reply_markup, parse_mode=parse_mode
            )
            return source.message
        elif isinstance(source, Message):
            logger.warning("لا يمكن تعديل الرسالة مباشرة من كائن Message، استخدم CallbackQuery بدلاً من ذلك")
            return None
        return None

    try:
        return await _retry_on_429(_do_edit, op_name="smart_edit")
    except Exception as e:
        logger.debug(f"فشل تعديل الرسالة: {e}")
        return None


async def smart_answer(
    source: Union[Message, CallbackQuery],
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML",
    show_alert: bool = False
) -> Optional[Message]:
    """
    إرسال رسالة جديدة بشكل آمن.
    VULN-6.18: يُعالج TelegramRetryAfter بإعادة محاولة واحدة.
    """
    async def _do_answer():
        if isinstance(source, CallbackQuery):
            if show_alert:
                await source.answer(text=text, show_alert=True)
            else:
                await source.answer()
            return await source.message.answer(
                text=text, reply_markup=reply_markup, parse_mode=parse_mode
            )
        elif isinstance(source, Message):
            return await source.answer(
                text=text, reply_markup=reply_markup, parse_mode=parse_mode
            )
        return None

    try:
        return await _retry_on_429(_do_answer, op_name="smart_answer")
    except Exception as e:
        logger.error(f"خطأ في دالة smart_answer: {e}")
        return None


async def safe_callback_answer(
    callback: CallbackQuery,
    text: str = "",
    show_alert: bool = False,
    cache_time: int = 0
) -> bool:
    """
    الإجابة على الاستعلام (Callback) بشكل آمن.
    VULN-6.18: يُعالج TelegramRetryAfter بإعادة محاولة واحدة.
    """
    async def _do_answer():
        await callback.answer(text=text, show_alert=show_alert, cache_time=cache_time)
        return True

    try:
        result = await _retry_on_429(_do_answer, op_name="safe_callback_answer")
        return result is not None
    except Exception as e:
        logger.error(f"خطأ في دالة safe_callback_answer: {e}")
        return False


def escape_html(text: Optional[str]) -> str:
    """تنظيف النص من علامات HTML الخطرة"""
    if not text:
        return ""
    return escape(str(text))


def format_user_message(
    title: str,
    content: str,
    footer: Optional[str] = None,
    emoji: str = "ℹ️"
) -> str:
    """تنسيق رسالة موحدة للمستخدم"""
    message = f"{emoji} <b>{escape_html(title)}</b>\n\n{escape_html(content)}"
    if footer:
        message += f"\n\n<i>{escape_html(footer)}</i>"
    return message


def format_error_message(error_text: str, emoji: str = "❌") -> str:
    """تنسيق رسالة خطأ موحدة"""
    return f"{emoji} <b>خطأ:</b> {escape_html(error_text)}"


def format_success_message(success_text: str, emoji: str = "✅") -> str:
    """تنسيق رسالة نجاح موحدة"""
    return f"{emoji} <b>نجح:</b> {escape_html(success_text)}"


def format_warning_message(warning_text: str, emoji: str = "⚠️") -> str:
    """تنسيق رسالة تحذير موحدة"""
    return f"{emoji} <b>تحذير:</b> {escape_html(warning_text)}"
