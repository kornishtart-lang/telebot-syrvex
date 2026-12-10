"""
خدمة الإحصائيات والتحليلات - نظام الإحصائيات المحسّن
المهام:
- دعم نظام السنتات في جميع الحسابات المالية
- إحصائيات شاملة للطلبات والإيرادات والمستخدمين
- نظام التسوية المالية لمنع التسريب المالي
"""
from typing import Dict, Any, List
from datetime import datetime, timedelta, timezone
from sqlalchemy import func, case, and_, select, Date
from database.manager import db_manager
from database.models import User, Order, FinancialLog, OrderStatus
import logging

logger = logging.getLogger(__name__)

class AnalyticsService:
    """خدمة الإحصائيات والتحليلات"""
    
    @staticmethod
    async def get_dashboard_stats() -> Dict[str, Any]:
        """
        إحصائيات لوحة التحكم الرئيسية (دعم نظام السنتات)
        تم تحسين الاستعلامات لتكون متوافقة مع PostgreSQL و SQLite.
        """
        try:
            async with db_manager.get_session() as session:
                stats = {}
                
                # إحصائيات المستخدمين
                user_stats_stmt = select(
                    func.count(User.id).label("total"),
                    func.coalesce(func.sum(case((User.is_blocked.is_(True), 1), else_=0)), 0).label("blocked"),
                    func.coalesce(func.sum(case((func.cast(User.created_at, Date) == func.current_date(), 1), else_=0)), 0).label("today"),
                    func.coalesce(func.sum(case((User.created_at >= (datetime.now(timezone.utc) - timedelta(days=7)), 1), else_=0)), 0).label("week"),
                    func.coalesce(func.sum(User.balance), 0).label("total_balance")
                )
                user_stats_result = await session.execute(user_stats_stmt)
                user_stats_row = user_stats_result.first()

                stats["total_users"] = user_stats_row.total
                stats["blocked_users"] = user_stats_row.blocked or 0
                stats["new_users_today"] = user_stats_row.today or 0
                stats["new_users_week"] = user_stats_row.week or 0
                stats["total_balance_cents"] = user_stats_row.total_balance or 0
                stats["total_balance"] = stats["total_balance_cents"] / 100

                # إحصائيات الطلبات
                order_stats_stmt = select(
                    func.count(Order.id).label("total"),
                    func.coalesce(func.sum(case((Order.status == OrderStatus.COMPLETED, 1), else_=0)), 0).label("completed"),
                    func.coalesce(func.sum(case((Order.status.in_([OrderStatus.PAID, OrderStatus.IN_PROGRESS]), 1), else_=0)), 0).label("in_progress"),
                    func.coalesce(func.sum(case((Order.status == OrderStatus.FAILED, 1), else_=0)), 0).label("failed"),
                    func.coalesce(func.sum(case((func.cast(Order.created_at, Date) == func.current_date(), 1), else_=0)), 0).label("today"),
                    func.coalesce(func.sum(case((Order.created_at >= (datetime.now(timezone.utc) - timedelta(days=7)), 1), else_=0)), 0).label("week")
                )
                order_stats_result = await session.execute(order_stats_stmt)
                order_stats_row = order_stats_result.first()

                stats["total_orders"] = order_stats_row.total
                stats["completed_orders"] = order_stats_row.completed or 0
                stats["pending_orders"] = order_stats_row.in_progress or 0
                stats["failed_orders"] = order_stats_row.failed or 0
                stats["orders_today"] = order_stats_row.today or 0
                stats["orders_week"] = order_stats_row.week or 0

                # إحصائيات الإيرادات
                revenue_stats_stmt = select(
                    func.sum(case((Order.status == OrderStatus.COMPLETED, Order.price_usd), else_=0)).label("total_rev"),
                    func.sum(case((and_(Order.status == OrderStatus.COMPLETED, func.cast(Order.created_at, Date) == func.current_date()), Order.price_usd), else_=0)).label("today_rev"),
                    func.sum(case((and_(Order.status == OrderStatus.COMPLETED, Order.created_at >= (datetime.now(timezone.utc) - timedelta(days=7))), Order.price_usd), else_=0)).label("week_rev"),
                    func.sum(case((and_(Order.status == OrderStatus.COMPLETED, Order.created_at >= (datetime.now(timezone.utc) - timedelta(days=30))), Order.price_usd), else_=0)).label("month_rev"),
                    func.avg(case((Order.status == OrderStatus.COMPLETED, Order.price_usd), else_=None)).label("avg_val")
                )
                revenue_stats_result = await session.execute(revenue_stats_stmt)
                revenue_stats_row = revenue_stats_result.first()

                stats['total_revenue_cents'] = revenue_stats_row.total_rev or 0
                stats['total_revenue'] = stats['total_revenue_cents'] / 100
                stats['revenue_today_cents'] = revenue_stats_row.today_rev or 0
                stats['revenue_today'] = stats['revenue_today_cents'] / 100
                stats['revenue_week'] = (revenue_stats_row.week_rev or 0) / 100
                stats['revenue_month'] = (revenue_stats_row.month_rev or 0) / 100
                stats['avg_order_value'] = (revenue_stats_row.avg_val or 0) / 100

                # إحصائيات الإيداع
                deposit_stats_stmt = select(
                    func.count(FinancialLog.id).label("count"),
                    func.coalesce(func.sum(FinancialLog.amount), 0).label("total"),
                    func.coalesce(func.sum(case((func.cast(FinancialLog.created_at, Date) == func.current_date(), FinancialLog.amount), else_=0)), 0).label("today")
                ).where(FinancialLog.type == 'DEPOSIT_APPROVED')

                deposit_stats_result = await session.execute(deposit_stats_stmt)
                deposit_stats_row = deposit_stats_result.first()

                stats['total_deposits'] = deposit_stats_row.count
                stats['total_deposit_amount'] = (deposit_stats_row.total) / 100
                stats['deposits_today'] = (deposit_stats_row.today) / 100

                # التسوية المالية
                total_logs_stmt = select(func.coalesce(func.sum(FinancialLog.amount), 0))
                total_logs_result = await session.execute(total_logs_stmt)
                total_logs = total_logs_result.scalar_one()

                current_total_balance_stmt = select(func.coalesce(func.sum(User.balance), 0))
                current_total_balance_result = await session.execute(current_total_balance_stmt)
                current_total_balance = current_total_balance_result.scalar_one()

                stats['reconciliation_diff'] = (total_logs - current_total_balance) / 100
                stats['is_financial_healthy'] = abs(stats['reconciliation_diff']) < 0.01

                if stats['total_orders'] > 0:
                    stats['success_rate'] = (stats['completed_orders'] / stats['total_orders']) * 100
                else:
                    stats['success_rate'] = 0

                return stats

        except Exception as e:
            logger.error(f"Error getting dashboard stats: {e}", exc_info=True)
            return {}

    @staticmethod
    async def get_top_products(limit: int = 5) -> List[Dict[str, Any]]:
        """أكثر المنتجات مبيعاً"""
        try:
            from database.models import Product
            async with db_manager.get_session() as session:
                top_products_stmt = select(
                    Product.name,
                    func.count(Order.id).label("order_count"),
                    func.coalesce(func.sum(Order.price_usd), 0).label("total_revenue")
                ).join(Order, Order.product_id == Product.id).where(Order.status == OrderStatus.COMPLETED).group_by(Product.name).order_by(func.count(Order.id).desc()).limit(limit)

                top_products_result = await session.execute(top_products_stmt)
                return [
                    {
                        'name': row.name,
                        'order_count': row.order_count,
                        'total_revenue': row.total_revenue / 100
                    } for row in top_products_result.all()
                ]
        except Exception as e:
            logger.error(f"Error getting top products: {e}")
            return []

    @staticmethod
    async def get_user_activity() -> Dict[str, Any]:
        """نشاط المستخدمين"""
        try:
            async with db_manager.get_session() as session:
                activity = {}
                
                stmt = select(
                    select(func.count(func.distinct(Order.user_id))).where(Order.created_at >= (datetime.now(timezone.utc) - timedelta(days=30))).scalar_subquery().label("active_month"),
                    select(func.count(Order.id)).scalar_subquery().label("total_orders"),
                    select(func.count(User.id)).scalar_subquery().label("total_users")
                )
                
                result = await session.execute(stmt)
                row = result.first()
                
                activity['active_users_month'] = row.active_month or 0
                total_orders = row.total_orders or 0
                total_users = row.total_users or 0

                if total_users > 0:
                    activity['avg_orders_per_user'] = round(total_orders / total_users, 2)
                else:
                    activity['avg_orders_per_user'] = 0
                return activity
        except Exception as e:
            logger.error(f"Error getting user activity: {e}")
            return {}

    @staticmethod
    async def get_orders_by_status() -> Dict[str, int]:
        """إحصائيات الطلبات حسب الحالة"""
        try:
            async with db_manager.get_session() as session:
                orders_by_status_stmt = select(
                    Order.status,
                    func.count(Order.id).label("count")
                ).group_by(Order.status)

                orders_by_status_result = await session.execute(orders_by_status_stmt)
                return {row.status: row.count for row in orders_by_status_result.all()}
        except Exception as e:
            logger.error(f"Error getting orders by status: {e}")
            return {}

    @staticmethod
    async def log_view_stats(admin_id: int):
        await db_manager.add_audit_log(admin_id=admin_id, action="VIEW_STATS", target_type="SYSTEM")

    @staticmethod
    async def get_daily_control_report(hours: int = 24) -> Dict[str, Any]:
        """جلب تقرير الرقابة المتقدم لآخر X ساعة"""
        from database.models import PendingDeposit, Referral, ReferralCommission
        from database.constants import DepositStatus
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        logger.debug(f"Report 'since' timestamp: {since}")
        
        try:
            async with db_manager.get_session() as session:
                # 1. المستخدمين الجدد
                # لا نسجل نص SQL في debug — يكفي اسم العملية.
                # تسجيل الـ statement string يُفصح عن schema ويُلوّث الـ logs.
                logger.debug("[analytics] Executing new_users count query")
                new_users = await session.execute(select(func.count(User.id)).where(User.created_at >= since))
                
                # 2. إحصائيات الطلبات
                orders_stmt = select(
                    func.count(Order.id).label("total"),
                    func.coalesce(func.sum(case((Order.status == OrderStatus.COMPLETED, 1), else_=0)), 0).label("completed"),
                    func.coalesce(func.sum(case((Order.status == OrderStatus.FAILED, 1), else_=0)), 0).label("failed"),
                    func.coalesce(func.sum(case((Order.status == OrderStatus.COMPLETED, Order.price_usd), else_=0)), 0).label("revenue")
                ).where(Order.created_at >= since)
                # اسم العملية فقط
                logger.debug("[analytics] Executing orders stats query")
                orders_res = await session.execute(orders_stmt)
                orders_data = orders_res.first()
                
                # 3. إحصائيات الشحن (الودائع)
                deposits_stmt = select(
                    func.count(PendingDeposit.id).label("count"),
                    func.coalesce(func.sum(PendingDeposit.amount_cents), 0).label("amount")
                ).where(PendingDeposit.status == DepositStatus.COMPLETED, PendingDeposit.created_at >= since)
                # اسم العملية فقط
                logger.debug("[analytics] Executing deposits stats query")
                deposits_res = await session.execute(deposits_stmt)
                deposits_data = deposits_res.first()
                
                # 4. عمولات الإحالة
                referrals_stmt = select(func.count(Referral.id)).where(Referral.created_at >= since)
                # اسم العملية فقط
                logger.debug("[analytics] Executing referrals count query")
                referrals_count = await session.execute(referrals_stmt)
                
                commissions_stmt = select(func.coalesce(func.sum(ReferralCommission.amount), 0)).where(ReferralCommission.created_at >= since)
                # اسم العملية فقط
                logger.debug("[analytics] Executing commissions sum query")
                commissions_amount = await session.execute(commissions_stmt)
                
                # 5. صافي تغير الرصيد (الودائع - المشتريات)
                revenue_cents = orders_data.revenue or 0
                deposits_cents = deposits_data.amount or 0
                net_change = deposits_cents - revenue_cents

                return {
                    "new_users": new_users.scalar() or 0,
                    "total_orders": orders_data.total or 0,
                    "completed_orders": orders_data.completed or 0,
                    "failed_orders": orders_data.failed or 0,
                    "revenue": (revenue_cents) / 100,
                    "deposits_count": deposits_data.count or 0,
                    "deposits_amount": (deposits_cents) / 100,
                    "new_referrals_count": referrals_count.scalar() or 0,
                    "referral_commissions_amount": (commissions_amount.scalar() or 0) / 100,
                    "net_balance_change": (net_change) / 100,
                    "timestamp": datetime.now(timezone.utc)
                }
        except Exception as e:
            logger.error(f"Error in daily control report: {e}", exc_info=True)
            return {}

    @staticmethod
    async def get_financial_audit_report() -> Dict[str, Any]:
        """تقرير تدقيق مالي شامل"""
        try:
            async with db_manager.get_session() as session:
                report = {}

                financial_logs_stmt = select(
                    func.coalesce(func.sum(case((FinancialLog.type == 'DEPOSIT_APPROVED', FinancialLog.amount), else_=0)), 0).label("deposits"),
                    func.coalesce(func.sum(case((FinancialLog.type == 'PURCHASE', FinancialLog.amount), else_=0)), 0).label("purchases"),
                    func.coalesce(func.sum(case((FinancialLog.type.in_(['REFUND', 'ORDER_REFUND']), FinancialLog.amount), else_=0)), 0).label("refunds"),
                    func.coalesce(func.sum(case((FinancialLog.type == 'ADMIN_ADJUST', FinancialLog.amount), else_=0)), 0).label("adjustments"),
                    func.coalesce(func.sum(FinancialLog.amount), 0).label("total_logs")
                )
                financial_logs_result = await session.execute(financial_logs_stmt)
                financial_logs_row = financial_logs_result.first()

                report['total_deposits'] = (financial_logs_row.deposits) / 100
                report['total_purchases'] = abs(financial_logs_row.purchases) / 100
                report['total_refunds'] = (financial_logs_row.refunds) / 100
                report['expected_balance_from_logs'] = (financial_logs_row.total_logs) / 100

                actual_users_balance_stmt = select(func.coalesce(func.sum(User.balance), 0))
                actual_users_balance_result = await session.execute(actual_users_balance_stmt)
                report['actual_users_balance'] = actual_users_balance_result.scalar_one() / 100
                report['leakage'] = report['expected_balance_from_logs'] - report['actual_users_balance']
                report['status'] = "HEALTHY" if abs(report['leakage']) < 0.01 else "WARNING"

                return report
        except Exception as e:
            logger.error(f"Error in financial audit: {e}")
            return {'status': 'ERROR', 'message': str(e)}

analytics_service = AnalyticsService()