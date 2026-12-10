"""
scheduler/smm_jobs.py — [PHASE_14] SMM-related cron job functions.

نمط حرفي لـ scheduler/sms_jobs.py (خطة §3.6-3): الدالة الوحيدة الخاصة
بالميزة هنا هي ``monitor_smm_balance`` — مراقب رصيد مزوّدي SMM (تنبيه
قراءة فقط). المراقب الجماعي واسترداد العالق في modules/smm/tasks/reconcile
(عرف المشروع: مهام الجدول بين الوحدات).

NOT wrapped with advisory lock — scheduled directly by
``register_all_jobs`` because it is a read-only alert (no DB writes)
(نفس عرف sms_jobs).
"""

import logging

from aiogram import Bot

from modules.smm.services.smmpro import SmmProError
from services.settings_service import settings_service

logger = logging.getLogger("scheduler")


async def monitor_smm_balance(bot: Bot) -> None:
    """تفحص رصيد كل مزودي SMM كل ساعة وتنبّه الأدمن عند انخفاض الرصيد
    تحت عتبة ``smm_balance_alert_threshold`` (إعداد بالدولار — Decimal
    للمقارنة الدقيقة). تكرار على كل المزودين المسجَّلين في سجل SMM
    المستقل مع fallback قناة ``LOG_CHANNEL_ID`` عند فشل إرسال تنبيه
    لأدمن (نمط monitor_smspool_balance حرفياً)."""
    try:
        from decimal import Decimal
        from modules.smm.services.provider_registry import get_all_providers
        providers = get_all_providers()
        threshold_str = await settings_service.get_setting("smm_balance_alert_threshold", "5.0")
        threshold = Decimal(threshold_str)  # Decimal بدل float للمقارنة الدقيقة

        from config.settings import ADMIN_IDS
        for p_id, provider in providers.items():
            try:
                balance = await provider.get_balance()
                if balance < threshold:
                    display = getattr(provider, "display_name", p_id)
                    # النصوص من locales حصراً (smm_low_balance_* — خطة §3.8-هـ
                    # والخط الأحمر §2.3 «صفر نص مضمّن») بلغة كل أدمن الفعلية
                    # من DB (نفس نمط smm_service.notify_admins_low_balance —
                    # §3.6-3 «بلغة/تنسيق نصي واضح»).
                    from utils.translations import get_text
                    from utils.i18n import fetch_user_language
                    for admin_id in ADMIN_IDS:
                        try:
                            lang = await fetch_user_language(admin_id)
                        except Exception:
                            lang = "ar"
                        text = (
                            f"{get_text('smm_low_balance_admin_title', lang)}\n"
                            f"━━━━━━━━━━━━━━━━━━━━━\n"
                            f"🖥 {display}\n"
                            f"{get_text('smm_low_balance_current', lang, balance=f'{balance:.2f}')}\n"
                            f"{get_text('smm_low_balance_required', lang, required=f'{threshold:.2f}')}\n\n"
                            f"{get_text('smm_low_balance_action', lang)}"
                        )
                        try:
                            await bot.send_message(admin_id, text, parse_mode="HTML")
                        except Exception as e:
                            # لا نتجاهل الفشل صامتاً — نسجّل الخطأ،
                            # ثم نُعيد المحاولة عبر LOG_CHANNEL_ID كfallback إن كان مُهيّأً.
                            logger.warning(
                                f"[SMM-Monitor] فشل إرسال تنبيه رصيد منخفض للمزوّد {p_id} "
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
                                    f"[SMM-Monitor] فشل fallback عبر LOG_CHANNEL_ID: {fallback_err}"
                                )
            except SmmProError as e:
                logger.error(f"[SMM-Monitor] فشل فحص رصيد المزوّد {p_id}: {e}")
            except Exception as e:
                logger.error(f"[SMM-Monitor] خطأ غير متوقع للمزوّد {p_id}: {e}")
    except Exception as e:
        logger.error(f"[SMM-Monitor] خطأ عام: {e}")
