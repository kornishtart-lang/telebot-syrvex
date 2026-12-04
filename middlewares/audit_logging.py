"""
Middleware لتسجيل العمليات الإدارية الحساسة (Audit Logging Middleware)
يسجل جميع العمليات الإدارية في قاعدة البيانات وفي قناة تيليجرام خاصة
"""

import logging
from typing import Callable, Dict, Any, Awaitable
from datetime import datetime, timezone
from aiogram import BaseMiddleware
from aiogram.types import User, Update  # Update مُضاف — كان محذوفاً ويُسبب NameError في 5 مواضع
from html import escape

from aiogram.types import Message as _M, CallbackQuery as _CB, Update as _U

def _get_msg_cb(event):
    """ iterative version — no recursion on Update events."""
    if isinstance(event, _U):
        msg = event.message
        cb = event.callback_query
        if cb is not None:
            return None, cb
        if msg is not None:
            return msg, None
        # Inline query / chosen_inline_result / etc.
        return None, None
    elif isinstance(event, _M):
        return event, None
    elif isinstance(event, _CB):
        return None, event
    return None, None

logger = logging.getLogger(__name__)


class AuditLoggingMiddleware(BaseMiddleware):
    """
    Middleware لتسجيل العمليات الإدارية الحساسة
    يتتبع جميع الإجراءات الإدارية والعمليات المالية
    """
    
    # العمليات التي تحتاج تسجيل
    AUDITABLE_ACTIONS = {
        "edit_user_balance",
        "approve_order",
        "reject_order",
        "add_product",
        "edit_product",
        "delete_product",
        "add_coupon",
        "edit_coupon",
        "delete_coupon",
        "broadcast_message",
        "ban_user",
        "unban_user",
        "change_settings",
        "add_admin",
        "remove_admin",
    }
    
    def __init__(self, audit_service=None, log_channel_id: int = None, bot=None):
        self.audit_service = audit_service
        self.log_channel_id = log_channel_id
        # bot instance لإرسال حقيقي للقناة
        self._bot = bot
    
    async def __call__(
        self,
        handler: Callable[[Update, Dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: Dict[str, Any],
    ) -> Any:
        """
        معالجة الحدث وتسجيل العمليات الحساسة
        """
        # استخراج bot من data إذا لم يُمرَّر في __init__
        if self._bot is None and "bot" in data:
            self._bot = data["bot"]
        # استخراج معلومات المستخدم والرسالة
        user = None
        message_text = None
        callback_data = None
        
        from aiogram.types import Message as _M, CallbackQuery as _CB, Update as _U
        _msg = _get_msg_cb(event)[0] if isinstance(event, _U) else (event if isinstance(event, _M) else None)
        _cb  = _get_msg_cb(event)[1] if isinstance(event, _U) else (event if isinstance(event, _CB) else None)
        if _msg:
            user = _msg.from_user
            message_text = _msg.text
        elif _cb:
            user = _cb.from_user
            callback_data = _cb.data
        
        # تسجيل محاولة العملية قبل handler — يضمن أن الإجراءات
        # الإدارية الفاشلة (التي تُطلق استثناء) تترك أثراً. الكود القديم يستدعي handler
        # أولاً ثم يسجل، فإذا أطلق handler استثناء تخطى التسجيل تماماً.
        # النموذج: "attempted" قبل، "failed" في except، والـ handler نفسه قد يُحقن "completed".
        injected_action = data.get("_audit_action")
        injected_details = data.get("_audit_details", {})

        if injected_action and user:
            try:
                await self._record_audit_log(
                    admin_id=user.id,
                    admin_name=escape(user.full_name or "Unknown"),
                    action=injected_action,
                    details={**injected_details, "outcome": "attempted"},
                    timestamp=datetime.now(timezone.utc)
                )
            except Exception as pre_log_err:
                logger.error(f"[AuditLogging] Pre-handler audit log failed: {pre_log_err}")

        # استدعاء المعالج الأصلي
        try:
            result = await handler(event, data)
        except Exception:
            # تسجيل الفشل قبل إعادة إطلاق الاستثناء —
            # الإجراء الإداري الفاشل يُتركن أثر "failed" للمراجعة اللاحقة.
            if injected_action and user:
                try:
                    await self._record_audit_log(
                        admin_id=user.id,
                        admin_name=escape(user.full_name or "Unknown"),
                        action=injected_action,
                        details={**injected_details, "outcome": "failed"},
                        timestamp=datetime.now(timezone.utc)
                    )
                except Exception as post_log_err:
                    logger.error(f"[AuditLogging] Post-failure audit log failed: {post_log_err}")
            raise

        # الأولوية للـ action المُحقَن مباشرة من الـ handler الحساس
        # يتجاوز الكشف بالنص ويغطي العمليات عبر callback_data المعقدة
        if injected_action and user:
            try:
                await self._record_audit_log(
                    admin_id=user.id,
                    admin_name=escape(user.full_name or "Unknown"),
                    action=injected_action,
                    details={**injected_details, "outcome": "completed"},
                    timestamp=datetime.now(timezone.utc)
                )
            except Exception as post_log_err:
                logger.error(f"[AuditLogging] Post-success audit log failed: {post_log_err}")
        elif user and (message_text or callback_data):
            await self._log_if_auditable(
                user=user,
                message_text=message_text,
                callback_data=callback_data,
                event=event
            )

        return result
    
    async def _log_if_auditable(
        self,
        user: User,
        message_text: str = None,
        callback_data: str = None,
        event: Update = None
    ) -> None:
        """
        تسجيل العملية إذا كانت من العمليات الحساسة
        """
        try:
            action = None
            details = {}
        
            # تحديد العملية بناءً على النص أو callback_data
            if message_text:
                if "/edit_balance" in message_text:
                    action = "edit_user_balance"
                elif "/broadcast" in message_text:
                    action = "broadcast_message"
                elif "/add_product" in message_text:
                    action = "add_product"
                elif "/delete_product" in message_text:
                    action = "delete_product"
                elif "/add_coupon" in message_text:
                    action = "add_coupon"
        
            if callback_data:
                if callback_data.startswith("approve_order_"):
                    action = "approve_order"
                    details["order_id"] = callback_data.replace("approve_order_", "")
                elif callback_data.startswith("reject_order_"):
                    action = "reject_order"
                    details["order_id"] = callback_data.replace("reject_order_", "")
                elif callback_data.startswith("ban_user_"):
                    action = "ban_user"
                    details["target_user_id"] = callback_data.replace("ban_user_", "")
                elif callback_data.startswith("unban_user_"):
                    action = "unban_user"
                    details["target_user_id"] = callback_data.replace("unban_user_", "")
                # تغطية إضافية لـ callback_data المعقدة
                elif callback_data.startswith("adm_edit_bal:") or "edit_balance" in callback_data:
                    action = "edit_user_balance"
                    details["raw_cb"] = callback_data
                elif callback_data.startswith("adm_del_prod:") or "delete_product" in callback_data:
                    action = "delete_product"
                    details["raw_cb"] = callback_data
                elif callback_data.startswith("adm_del_coupon:") or "delete_coupon" in callback_data:
                    action = "delete_coupon"
                    details["raw_cb"] = callback_data
                elif callback_data.startswith("adm_change_role:") or "change_role" in callback_data:
                    action = "add_admin"
                    details["raw_cb"] = callback_data
                elif callback_data.startswith("adm_settings:") or "change_settings" in callback_data:
                    action = "change_settings"
                    details["raw_cb"] = callback_data
        
            # تسجيل العملية إذا كانت من العمليات الحساسة
            if action and action in self.AUDITABLE_ACTIONS:
                await self._record_audit_log(
                    admin_id=user.id,
                    admin_name=escape(user.full_name or "Unknown"),
                    action=action,
                    details=details,
                    timestamp=datetime.now(timezone.utc)
                )
        except Exception as e:
            logger.error(f"[AuditLogging] فشل تسجيل العملية — لن يؤثر على الطلب: {e}")
    
    async def _record_audit_log(
        self,
        admin_id: int,
        admin_name: str,
        action: str,
        details: Dict[str, Any],
        timestamp: datetime
    ) -> None:
        """
        تسجيل العملية في قاعدة البيانات والقناة
        """
        try:
            # تسجيل في قاعدة البيانات (إذا كان audit_service متاحاً)
            if self.audit_service:
                await self.audit_service.log_action(
                    admin_id=admin_id,
                    action=action,
                    details=details,
                    timestamp=timestamp
                )
            
            # تسجيل في السجل
            logger.info(
                f"Audit: Admin {admin_id} ({admin_name}) performed {action}",
                extra={"details": details}
            )
            
            # إرسال رسالة إلى قناة التدقيق (إذا كانت متاحة)
            if self.log_channel_id:
                await self._send_audit_message_to_channel(
                    admin_id=admin_id,
                    admin_name=admin_name,
                    action=action,
                    details=details,
                    timestamp=timestamp
                )
        
        except Exception as e:
            logger.error(f"Failed to record audit log: {e}")
    
    async def _send_audit_message_to_channel(
        self,
        admin_id: int,
        admin_name: str,
        action: str,
        details: Dict[str, Any],
        timestamp: datetime
    ) -> None:
        """
         إرسال رسالة تدقيق حقيقية للقناة عبر bot instance.
        كانت placeholder تكتفي بـ logger.info — عمليات الأدمن الحساسة كانت تختفي.
        """
        message = (
            f"🔍 <b>سجل التدقيق الإداري</b>\n\n"
            f"👤 <b>المسؤول:</b> {admin_name} (ID: {admin_id})\n"
            f"⚙️ <b>العملية:</b> {action}\n"
            f"⏰ <b>الوقت:</b> {timestamp.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"📋 <b>التفاصيل:</b>"
        )
        for key, value in details.items():
            message += f"\n• {key}: {escape(str(value))}"

        if self._bot and self.log_channel_id:
            try:
                await self._bot.send_message(
                    chat_id=self.log_channel_id,
                    text=message,
                    parse_mode="HTML"
                )
                return
            except Exception as e:
                logger.error(f"[AuditLogging] فشل إرسال رسالة القناة: {e}")
        logger.info(f"Audit message (no channel): {message}")


class AdminActionMiddleware(BaseMiddleware):
    """
    Middleware لتتبع الإجراءات الإدارية بدقة
    يسجل كل محاولة للوصول إلى الوظائف الإدارية
    """
    
    def __init__(self):
        self.admin_actions = {}
    
    async def __call__(
        self,
        handler: Callable[[Update, Dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: Dict[str, Any],
    ) -> Any:
        """
        معالجة الحدث وتتبع الإجراءات الإدارية
        """
        # استخراج معلومات المستخدم
        user = None
        if _get_msg_cb(event)[0]:
            user = _get_msg_cb(event)[0].from_user
        elif _get_msg_cb(event)[1]:
            user = _get_msg_cb(event)[1].from_user
        
        # تسجيل محاولة الوصول
        if user:
            user_id = user.id
            if user_id not in self.admin_actions:
                self.admin_actions[user_id] = []
            
            self.admin_actions[user_id].append({
                "timestamp": datetime.now(timezone.utc),
                "action": _get_msg_cb(event)[1].data if _get_msg_cb(event)[1] else _get_msg_cb(event)[0].text,
                "status": "pending"
            })
            # حد الذاكرة: الاحتفاظ بآخر 100 إجراء لكل مستخدم فقط
            if len(self.admin_actions[user_id]) > 100:
                self.admin_actions[user_id] = self.admin_actions[user_id][-100:]
            # سقف أقصى لعدد المستخدمين في الـ LRU (max 1000).
            # بدون هذا السقف، بوت يعمل لشهور ويخدم مئات الآلاف من المستخدمين
            # يُتراكم في self.admin_actions بلا حد، فيُصبح memory leak صامت.
            # نطبّق FIFO eviction: أول user_id أُدخِل يُحذَف عند تجاوز 1000.
            # Python 3.7+ dicts تحافظ على ترتيب الإدراج، لذا list(dict.keys())[:N]
            # يُرجِع أقدم N مفاتيح. نحذف 100 دفعة لتقليل تكرار العملية.
            MAX_TRACKED_USERS = 1000
            if len(self.admin_actions) > MAX_TRACKED_USERS:
                _to_evict = list(self.admin_actions.keys())[:100]
                for _old_uid in _to_evict:
                    self.admin_actions.pop(_old_uid, None)
        
        # استدعاء المعالج الأصلي
        result = await handler(event, data)
        
        # تحديث حالة العملية
        if user:
            if self.admin_actions[user_id]:
                self.admin_actions[user_id][-1]["status"] = "completed"
        
        return result
    
    def get_user_actions(self, user_id: int) -> list:
        """الحصول على إجراءات مستخدم معين"""
        return self.admin_actions.get(user_id, [])
    
    def get_recent_actions(self, limit: int = 50) -> list:
        """الحصول على أحدث الإجراءات"""
        all_actions = []
        for user_id, actions in self.admin_actions.items():
            all_actions.extend(actions)
        
        # ترتيب حسب الوقت (الأحدث أولاً)
        all_actions.sort(key=lambda x: x["timestamp"], reverse=True)
        return all_actions[:limit]
