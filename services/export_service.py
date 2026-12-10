import csv
import os
import logging
from database.manager import db_manager

logger = logging.getLogger(__name__)

class ExportService:
    """خدمة تصدير البيانات إلى ملفات خارجية"""

    @staticmethod
    async def export_users_to_csv(file_path: str, admin_id: int = None) -> bool:
        """تصدير قائمة المستخدمين بالكامل إلى ملف CSV.

         إضافة:
          1. os.chmod(file_path, 0o600) بعد إنشاء الملف لتقييد القراءة/الكتابة
             للمالك فقط (معلومات مالية حساسة: أرصدة، أرقام هواتف، إلخ).
          2. سجل audit log لتسجيل عملية التصدير (من صدّر، متى، وأين).
        """
        try:
            # التأكد من وجود المجلد
            os.makedirs(os.path.dirname(file_path), exist_ok=True)
            
            with open(file_path, mode='w', encoding='utf-8-sig', newline='') as file:
                writer = csv.writer(file)
                # كتابة العناوين
                writer.writerow([
                    "ID", "Telegram ID", "Username", "First Name", "Last Name", 
                    "Balance (USD)", "Role", "Language", "Is Blocked", "Joined At"
                ])
                
                # جلب المستخدمين وكتابتهم في دفعات لتوفير الذاكرة
                async for user in db_manager.iter_all_users(chunk_size=100):
                    writer.writerow([
                        user.id,
                        user.telegram_id,
                        user.username or "N/A",
                        user.first_name or "N/A",
                        user.last_name or "N/A",
                        user.balance / 100,
                        user.role,
                        user.language,
                        "Yes" if user.is_blocked else "No",
                        user.created_at.strftime("%Y-%m-%d %H:%M:%S")
                    ])
            
            # تقييد صلاحيات الملف: قفل القراءة/الكتابة للمالك فقط.
            # الملف يحتوي بيانات مالية حساسة (أرصدة، أرقام هواتف) ولا يجب أن يقرأه
            # مستخدمون آخرون على الخادم. 0o600 = rw------- (owner only).
            try:
                os.chmod(file_path, 0o600)
            except OSError as chmod_err:
                # على بعض الأنظمة (Windows) أو أنظمة الملفات غير POSIX قد يفشل chmod.
                # نسجِّل التحذير لكن لا نطلق فشلاً — الملف أُنشئ بنجاح.
                logger.warning(f"فشل تطبيق chmod 0600 على {file_path}: {chmod_err}")
            
            # سجل تدقيق لعملية التصدير — من صدّر ومتى وأين.
            # بدون هذا السجل لا يوجد أثر audit trail لمن حمَّل بيانات المستخدمين.
            try:
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="EXPORT_USERS_CSV",
                    target_type="User",
                    target_id="all",
                    details=f"تصدير قائمة المستخدمين إلى {file_path} بواسطة admin_id={admin_id}",
                )
            except Exception as audit_err:
                # فشل التدقيق لا يبطل التصدير — لكن نسجِّل التحذير.
                logger.warning(f"فشل تسجيل audit log لعملية التصدير: {audit_err}")
            
            logger.info(f"تم تصدير {file_path} بنجاح (chmod 0600).")
            return True
        except Exception as e:
            logger.error(f"خطأ أثناء تصدير المستخدمين: {e}", exc_info=True)
            return False

export_service = ExportService()
