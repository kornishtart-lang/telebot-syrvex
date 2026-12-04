import logging
from decimal import Decimal
from typing import List, Tuple, Any
from sqlalchemy.future import select
from sqlalchemy import func

from database.manager import db_manager
from database.models import AuditLog

logger = logging.getLogger(__name__)

class AuditService:
    async def get_recent_audit_logs(self, limit: int = 20) -> List[AuditLog]:
        try:
            return await db_manager.get_audit_logs(limit=limit)
        except Exception as e:
            logger.error(f"Error in AuditService.get_recent_audit_logs: {e}", exc_info=True)
            return []

    async def get_audit_logs_page(
        self, page: int = 0, page_size: int = 20
    ) -> tuple[List[AuditLog], int]:
        """[P3-V2 / AD-3] صفحة سجل التدقيق + الإجمالي (ترقيم اللوحة)."""
        try:
            return await db_manager.get_audit_logs_page(page, page_size)
        except Exception as e:
            logger.error(f"Error in AuditService.get_audit_logs_page: {e}", exc_info=True)
            return [], 0

    async def get_audit_statistics(self) -> Tuple[List[Any], List[Any]]:
        try:
            async with db_manager.get_session() as session:
                stmt_actions = (
                    select(AuditLog.action, func.count(AuditLog.id).label("count"))
                    .group_by(AuditLog.action)
                    .order_by(func.count(AuditLog.id).desc())
                    .limit(10)
                )
                action_stats = (await session.execute(stmt_actions)).all()

                stmt_admins = (
                    select(AuditLog.admin_id, func.count(AuditLog.id).label("count"))
                    .group_by(AuditLog.admin_id)
                    .order_by(func.count(AuditLog.id).desc())
                    .limit(5)
                )
                admin_stats = (await session.execute(stmt_admins)).all()
            return action_stats, admin_stats
        except Exception as e:
            logger.error(f"Error in AuditService.get_audit_statistics: {e}", exc_info=True)
            return [], []

    async def log_deposit_request(self, user_id: int, amount_cents: int, deposit_id: str, receipt_file_id: str):
        """تسجيل طلب شحن جديد في سجل التدقيق"""
        try:
            await db_manager.add_audit_log(
                # admin_id=None بدل 0 — عمود admin_id FK إلى users.telegram_id
                # والقيمة 0 لا تطابق أي مستخدم → مخالفة FK في PostgreSQL. nullable=True يسمح بسجل النظام.
                admin_id=None,
                action="DEPOSIT_REQUEST",
                target_type="USER",
                target_id=str(user_id),
                # Decimal division بدل float division —
                # amount_cents/100 يُنتج float قد يفقد الدقة (تمثيل ثنائي) ويسبب
                # مبالغ مثل 0.30000000000000004 في سجل التدقيق.
                details=f"ID: {deposit_id}, Amount: {(Decimal(amount_cents) / Decimal(100))}$, Receipt: {receipt_file_id}"
            )
        except Exception as e:
            logger.error(f"Failed to log deposit request: {e}", exc_info=True)

    async def log_action(self, admin_id: int, action: str, details: Any, timestamp: Any = None):
        """تسجيل عملية إدارية عامة"""
        try:
            await db_manager.add_audit_log(
                admin_id=admin_id,
                action=action,
                target_type="SYSTEM",
                target_id="0",
                details=str(details)
            )
        except Exception as e:
            logger.error(f"Failed to log audit action: {e}", exc_info=True)

    async def log_admin_data_access(
        self,
        admin_id: int,
        action: str,
        target_type: str,
        target_id: str = None,
        details: str = None,
    ) -> None:
        """Log admin access to sensitive decrypted data.

        Previously, when an admin opened a list view of sensitive user
        data, the bot decrypted every row for display without writing
        any audit trail. A compromised admin session could mass-harvest
        sensitive data with no forensic trace. This method wraps
        `add_audit_log` so callers can record every bulk
        data-decryption event.

        Args:
            admin_id: telegram_id of the admin who viewed the data.
            action: short uppercase action code, e.g. "ADMIN_VIEW_USERS".
            target_type: e.g. "USER", "ORDER".
            target_id: stringified PK or composite key (e.g. "page:5").
            details: free-form description, e.g.
                     "Viewed page 5 of all users (10 records decrypted)".
        """
        try:
            await db_manager.add_audit_log(
                admin_id=admin_id,
                action=action,
                target_type=target_type,
                target_id=str(target_id) if target_id is not None else None,
                details=details or "",
            )
        except Exception as e:
            # Audit-logging failure must NOT break the admin flow —
            # the admin's view operation already happened. Log and move on.
            logger.error(
                "Failed to log admin data access "
                "(admin=%s, action=%s): %s",
                admin_id, action, e, exc_info=True,
            )

audit_service = AuditService()
