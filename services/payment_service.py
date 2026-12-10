import logging
from typing import List, Optional, Tuple
from database.manager import db_manager
from database.models import PaymentMethod

logger = logging.getLogger(__name__)

class PaymentService:
    """خدمة إدارة طرق الدفع"""

    async def get_all_payment_methods(self, only_active: bool = False) -> List[PaymentMethod]:
        """جلب جميع طرق الدفع"""
        try:
            return await db_manager.get_payment_methods(only_active=only_active)
        except Exception as e:
            logger.error(f"Error in PaymentService.get_all_payment_methods: {e}", exc_info=True)
            return []

    async def get_payment_method_by_id(self, method_id: int) -> Optional[PaymentMethod]:
        """جلب طريقة دفع معينة بواسطة المعرف"""
        try:
            return await db_manager.get_payment_method_by_id(method_id)
        except Exception as e:
            logger.error(f"Error in PaymentService.get_payment_method_by_id: {e}", exc_info=True)
            return None

    async def add_payment_method(
        self,
        name: str,
        description_ar: str,
        admin_id: int,
        description_en: Optional[str] = None,
        code: Optional[str] = None,
    ) -> bool:
        """إضافة طريقة دفع جديدة.

         قبل هذا الإصلاح، description_en كان يُمرَّر NULL
        دائماً (لأن الـ signature لم يكن يطلبه)، فالمستخدمون الإنجليز يرون الوصف
        العربي أو None. الآن يُمرَّر صراحةً. الـ callers الذين يستخدمون الـ
        signature القديم سيستمرون بالعمل (description_en=None)، لكن أي واجهة
        FSM جديدة يجب أن تطلب الـ description الإنجليزي كلغة ثانية.

        [PLAN_TSA / ج-9] code: sham_cash | syriatel_cash | usdt | NULL=يدوي (D3).
        """
        try:
            # إذا لم يُمرَّر description_en، نستخدم description_ar كـ fallback
            # أفضل من NULL — على الأقل المستخدم الإنجليزي يرى وصفاً بدل فراغ.
            desc_en = description_en if description_en is not None else description_ar
            await db_manager.add_payment_method(
                name, description_ar, description_en=desc_en, code=code)
            await db_manager.add_audit_log(
                admin_id=admin_id,
                action="ADD_PAYMENT_METHOD",
                target_type="SETTING",
                details=f"Added payment method: {name}"
            )
            return True
        except Exception as e:
            logger.error(f"Error in PaymentService.add_payment_method: {e}", exc_info=True)
            return False

    async def delete_payment_method(self, method_id: int, admin_id: int) -> bool:
        """حذف طريقة دفع نهائياً عبر طبقة مدير قاعدة البيانات."""
        try:
            deleted = await db_manager.delete_payment_method(method_id)
            if not deleted:
                return False
            await db_manager.add_audit_log(
                admin_id=admin_id,
                action="DELETE_PAYMENT_METHOD",
                target_type="SETTING",
                target_id=str(method_id),
                details=f"Hard deleted payment method ID: {method_id}"
            )
            return True
        except Exception as e:
            logger.error(f"Error in PaymentService.delete_payment_method: {e}", exc_info=True)
            return False

    async def update_payment_method(self, method_id: int, name: str, description_ar: Optional[str], description_en: Optional[str], is_active: bool, admin_id: int, code: Optional[str] = None) -> Tuple[bool, str]:
        """تحديث بيانات طريقة الدفع

        [PLAN_TSA / ج-9] code: None يُبقي القيمة الحالية · "" يصفرها (يدوي).
        """
        try:
            # تمرير admin_id لـ db_manager ليدمج audit_log في نفس الـ transaction
            success, msg = await db_manager.update_payment_method(
                method_id, name, description_ar, description_en, is_active,
                admin_id=admin_id, code=code)
            return success, msg
        except Exception as e:
            logger.error(f"Error in PaymentService.update_payment_method: {e}", exc_info=True)
            return False, str(e)

payment_service = PaymentService()
