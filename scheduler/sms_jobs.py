"""
scheduler/sms_jobs.py — [PHASE_12] SMS-related cron job functions.

منقول من bot_phase25_clean/scheduler/sms_jobs.py (خطة النقل §5 - المرحلة
5) — الدالة الوحيدة الخاصة بالميزة هنا: ``monitor_smspool_balance``
(مهمة مصالحة عمولات الإحالة المفقودة موجودة أصلاً في الوجهة في
``scheduler/referral_jobs.py`` — لا تكرار).

NOT wrapped with advisory lock — scheduled directly by
``register_all_jobs`` because it is a read-only alert (no DB writes).
"""

import logging

from aiogram import Bot

from modules.sms.services.smspool import SMSPoolError
from services.settings_service import settings_service

logger = logging.getLogger("scheduler")


async def monitor_smspool_balance(bot: Bot) -> None:
    """تفحص رصيد كل مزودي SMS كل ساعة وتنبّه الأدمن.

     تكرار على كل المزودين المسجَّلين بدل استدعاء
    smspool_client.get_balance() مباشرة. الكود القديم كان يتجاهل المزودين
    المستقبليين. الآن نفحص كل مزود ونُنبِّه الأدمن عند انخفاض رصيد أيٍّ منها."""
    try:
        from decimal import Decimal
        # استخدم get_all_providers() بدل smspool_client مباشرة
        from modules.sms.services.provider_registry import get_all_providers
        providers = get_all_providers()
        threshold_str = await settings_service.get_setting("sms_balance_alert_threshold", "5.0")
        threshold = Decimal(threshold_str)  # Decimal بدل float للمقارنة الدقيقة

        from config.settings import ADMIN_IDS
        for p_id, provider in providers.items():
            try:
                balance = await provider.get_balance()
                if balance < threshold:
                    display = getattr(provider, "display_name", p_id)
                    text = (
                        f"🔴 <b>تحذير: رصيد مزود SMS منخفض جداً</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━━\n"
                        f"المزود: <b>{display}</b>\n"
                        f"الرصيد الحالي : <b>{balance:.2f}$</b>\n"
                        f"الحد الأدنى   : <b>{threshold:.2f}$</b>\n\n"
                        f"اشحن الرصيد قبل توقف الخدمة."
                    )
                    for admin_id in ADMIN_IDS:
                        try:
                            await bot.send_message(admin_id, text, parse_mode="HTML")
                        except Exception as e:
                            # لا نتجاهل الفشل صامتاً — نسجّل الخطأ،
                            # ثم نُعيد المحاولة عبر LOG_CHANNEL_ID كfallback إن كان مُهيّأً.
                            logger.warning(
                                f"[SMS-Monitor] فشل إرسال تنبيه رصيد منخفض للمزود {p_id} "
                                f"إلى الأدمن {admin_id}: {e}"
                            )
                            try:
                                from config.settings import LOG_CHANNEL_ID
                                if LOG_CHANNEL_ID:
                                    await bot.send_message(
                                        LOG_CHANNEL_ID,
                                        f"⚠️ <b>Fallback alert</b> (admin {admin_id} unreachable)\n\n{text}",
                                        parse_mode="HTML"
                                    )
                            except Exception as fallback_err:
                                logger.error(
                                    f"[SMS-Monitor] فشل fallback عبر LOG_CHANNEL_ID: {fallback_err}"
                                )
            except SMSPoolError as e:
                logger.error(f"[SMS-Monitor] فشل فحص رصيد المزود {p_id}: {e}")
            except Exception as e:
                logger.error(f"[SMS-Monitor] خطأ غير متوقع للمزود {p_id}: {e}")
    except Exception as e:
        logger.error(f"[SMS-Monitor] خطأ عام: {e}")
