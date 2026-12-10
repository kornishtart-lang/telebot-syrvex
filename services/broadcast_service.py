"""
services/broadcast_service.py — Background broadcast with hardening.


Hardening layers added in Phase 6:
  1. ADMIN+ only — enforced at handler (admin_broadcast.py) via permission_service.
  2. Length cap (4096 chars for text messages) — enforced at handler.
  3. Concurrency control — at most ONE broadcast at a time per bot process
     (otherwise an admin could stack N tasks and trigger Telegram flood ban).
  4. Rate limit — Semaphore(5) limits concurrent sends to 5 simultaneous
     Telegram API calls. Combined with the existing 0.04s sleep, this stays
     well under Telegram's 30-msg/sec limit.
  5. Dry-run / preview mode — admin can preview the broadcast to themselves
     only, without sending to any users.
  6. Audit trail — BROADCAST_STARTED logged at task launch, BROADCAST_SENT or
     BROADCAST_FAILED logged at completion. Previously only success was logged,
     so a crash mid-broadcast left no trail.
  7. TelegramRetryAfter handling — already present, kept as-is.
  8. Fixed latent NameError: `total` was defined after json.loads in the
     try block; if json.loads raised, the except block referenced `total`.
     Moved `total = 0` above try.
"""
import asyncio
import json
import logging
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

from database.manager import db_manager
from services.notification_service import notification_service

logger = logging.getLogger(__name__)

# VULN-6.14: Constants
BROADCAST_MAX_LENGTH = 4096          # Telegram message text limit
BROADCAST_CONCURRENCY = 5            # simultaneous in-flight sends
BROADCAST_INTER_SEND_DELAY = 0.04    # 25 msg/sec sustained
BROADCAST_CAPTION_MAX_LENGTH = 1024  # Telegram caption limit


class BroadcastService:
    def __init__(self):
        self._background_tasks: set = set()
        # VULN-6.14: Concurrency control — at most ONE broadcast at a time.
        # If another broadcast is already running, refuse with a clear message.
        self._active_broadcast_lock = asyncio.Lock()
        self._is_broadcasting = False

    @property
    def is_broadcasting(self) -> bool:
        """VULN-6.14: True if a broadcast task is currently running."""
        return self._is_broadcasting

    async def preview_broadcast(self, bot: Bot, admin_id: int, message_data_json: str) -> bool:
        """VULN-6.14: Dry-run — send the broadcast to the admin only, no users.

        Returns True on success, False on failure.
        """
        try:
            msg_data = json.loads(message_data_json)
            await bot.copy_message(
                chat_id=admin_id,
                from_chat_id=msg_data['chat']['id'],
                message_id=msg_data['message_id'],
            )
            # VULN-6.14: Audit the preview
            try:
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="BROADCAST_PREVIEW",
                    target_type="SYSTEM",
                    details=f"Preview sent to admin {admin_id} (no users contacted)",
                )
            except Exception as audit_err:
                logger.warning(f"[MODULE] Failed to log BROADCAST_PREVIEW: {audit_err}")
            return True
        except Exception as e:
            logger.error(f"[MODULE] preview_broadcast failed: {type(e).__name__}: {e}")
            return False

    async def run_broadcast(self, bot: Bot, admin_id: int, message_data_json: str):
        """مهمة خلفية لإرسال الرسائل دون تعليق البوت.

        VULN-6.14 hardening:
          - Concurrency lock — refuses to start if another broadcast is running.
          - BROADCAST_STARTED audit entry at launch.
          - BROADCAST_SENT or BROADCAST_FAILED audit entry at completion.
          - Latent NameError fix: `total` initialized BEFORE try block.
          - Semaphore-based concurrency cap on simultaneous sends.
        """
        # VULN-6.14: Initialize counters BEFORE try block — fixes latent NameError
        # where json.loads raising would leave `total` undefined in except branch.
        success = 0
        failed = 0
        total = 0

        # VULN-6.14: Concurrency control — only one broadcast at a time
        if self._is_broadcasting:
            logger.warning(f"[MODULE] Broadcast refused — another broadcast is already running (admin={admin_id})")
            try:
                await notification_service.notify_user(
                    bot, admin_id,
                    "⚠️ <b>يوجد بث جاري بالفعل</b>\n"
                    "⏳ يرجى الانتظار حتى انتهاء البث الحالي قبل بدء بث جديد."
                )
            except Exception:
                pass
            return

        async with self._active_broadcast_lock:
            self._is_broadcasting = True
            try:
                msg_data = json.loads(message_data_json)
                logger.info(f"Starting broadcast from admin {admin_id}")

                # VULN-6.14: Audit BROADCAST_STARTED — leaves a trail even if we crash mid-broadcast
                try:
                    await db_manager.add_audit_log(
                        admin_id=admin_id,
                        action="BROADCAST_STARTED",
                        target_type="SYSTEM",
                        details=f"Broadcast initiated by admin {admin_id}",
                    )
                except Exception as audit_err:
                    logger.warning(f"[MODULE] Failed to log BROADCAST_STARTED: {audit_err}")

                # VULN-6.14: Semaphore limits concurrent sends (defends against flood ban)
                semaphore = asyncio.Semaphore(BROADCAST_CONCURRENCY)

                async def send_one(user_obj):
                    nonlocal success, failed
                    async with semaphore:
                        try:
                            await bot.copy_message(
                                chat_id=user_obj.telegram_id,
                                from_chat_id=msg_data['chat']['id'],
                                message_id=msg_data['message_id']
                            )
                            success += 1
                            # Sustained rate limit — stays under Telegram's 30 msg/sec
                            await asyncio.sleep(BROADCAST_INTER_SEND_DELAY)
                        except TelegramForbiddenError:
                            # المستخدم حظر البوت طوعاً
                            failed += 1
                            logger.info(
                                f"[Broadcast] User {user_obj.telegram_id} blocked the bot — skipped"
                            )
                        except TelegramRetryAfter as e:
                            logger.warning(f"[MODULE] Flood limit hit, sleeping for {e.retry_after}s")
                            await asyncio.sleep(e.retry_after + 0.5)
                            try:
                                await bot.copy_message(
                                    chat_id=user_obj.telegram_id,
                                    from_chat_id=msg_data['chat']['id'],
                                    message_id=msg_data['message_id']
                                )
                                success += 1
                            except Exception:
                                failed += 1
                        except Exception as e:
                            logger.error(f"Broadcast error for user {user_obj.telegram_id}: {type(e).__name__}")
                            failed += 1

                # تم تطبيقه سابقاً في Python.
                # الآن الفلترة تتم في SQL (exclude_blocked=True في iter_all_users)
                async for user_obj in db_manager.iter_all_users(chunk_size=100, exclude_blocked=True):
                    if getattr(user_obj, "is_blocked", False):
                        continue
                    total += 1
                    await send_one(user_obj)

                    if total % 500 == 0:
                        await notification_service.notify_user(
                            bot, admin_id,
                            f"⏳ جاري البث... تم إرسال <b>{escape(str(total))}</b> رسالة حتى الآن."
                        )

                report = (
                    f"📢 <b>اكتملت عملية البث الجماعي!</b>\n\n"
                    f"✅ وصلت لـ: <b>{escape(str(success))}</b> مستخدم\n"
                    f"❌ فشلت لـ: <b>{escape(str(failed))}</b> مستخدم\n"
                    f"👥 الإجمالي: <b>{escape(str(total))}</b>"
                )
                await notification_service.notify_user(bot, admin_id, report)

                # VULN-6.14: Audit BROADCAST_SENT on success
                try:
                    await db_manager.add_audit_log(
                        admin_id=admin_id,
                        action="BROADCAST_SENT",
                        target_type="SYSTEM",
                        details=f"Broadcast sent to {success} users (failed: {failed}, total: {total})",
                    )
                except Exception as audit_err:
                    logger.warning(f"[MODULE] Failed to log BROADCAST_SENT: {audit_err}")

            except Exception as e:
                # لا نبتلع الأخطاء القاتلة صامتة
                logger.critical(f"Fatal error in broadcast task: {type(e).__name__}: {e}")

                # VULN-6.14: Audit BROADCAST_FAILED
                try:
                    await db_manager.add_audit_log(
                        admin_id=admin_id,
                        action="BROADCAST_FAILED",
                        target_type="SYSTEM",
                        details=f"Broadcast failed after {total} messages: {type(e).__name__}: {str(e)[:200]}",
                    )
                except Exception as audit_err:
                    logger.warning(f"[MODULE] Failed to log BROADCAST_FAILED: {audit_err}")

                try:
                    await notification_service.notify_user(
                        bot,
                        admin_id,
                        f"❌ <b>فشل البث الجماعي</b>\n"
                        f"الخطأ: <code>{escape(type(e).__name__)}: {escape(str(e)[:300])}</code>\n"
                        f"تمت معالجة <b>{escape(str(total))}</b> رسالة قبل الفشل."
                    )
                except Exception as notify_err:
                    logger.error(f"[Broadcast] فشل إشعار الأدمن بالخطأ القاتل: {notify_err}")
            finally:
                self._is_broadcasting = False

    def start_broadcast_task(self, bot: Bot, admin_id: int, msg_json: str):
        task = asyncio.create_task(self.run_broadcast(bot, admin_id, msg_json))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)


broadcast_service = BroadcastService()
