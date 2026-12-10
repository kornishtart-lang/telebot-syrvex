"""database/manager.py — Facade للـ DatabaseManager.

الجولة 5 من إعادة الهيكلة: تقسيم God Class إلى 7 مستودعات متخصصة.
هذا الملف يُحافظ على الـ public API الأصلي بالكامل — أي ملف يستدعي:
    from database.manager import db_manager
يعمل دون أي تغيير.

الـ Facade يقوم بـ delegation فقط لكل الـ 55 method إلى الـ repository المناسب.
البنية:
  - __init__: يُنشئ engine + AsyncSessionLocal + 7 repositories
  - Infrastructure (5 methods): init_db, get_session, get_session_cm, close
  - User delegation (13 methods): → UserRepository
  - Order delegation (3 methods): → OrderRepository
  - Product/Category delegation (10 methods): → ProductRepository
  - Coupon delegation (3 methods): → CouponRepository
  - Cart delegation (5 methods): → CartRepository
  - Wallet/Payment delegation (12 methods): → WalletRepository
  - Audit/Settings delegation (4 methods): → AuditRepository

القيود المحفوظة:
  - جميع الـ signatures كما هي.
  - جميع تعليقات /محفوظة في الـ repositories.
  - 10 mentions لـ with_for_update في repositories/*.py (8 استدعاءات
    فعلية + تعليقان يحتويان على الكلمة).
"""
import contextlib
import logging
import os
from typing import AsyncGenerator, Optional
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from database.models import Base
from database.repositories import (
    UserRepository,
    OrderRepository,
    ProductRepository,
    CouponRepository,
    CartRepository,
    WalletRepository,
    AuditRepository,
)
from config.settings import DATABASE_URL

logger = logging.getLogger(__name__)


# ─── [Phase D / PLAN_V3 §Step D.2 / R-D2] Slow-query observer registry ───────
# monitoring/db_metrics.py registers a callback HERE at startup (see
# register_db_metrics) — the dependency arrow always points monitoring →
# database, so database/manager.py NEVER imports monitoring (no cycle).
# The existing before/after_cursor_execute listener fans every slow query
# out to these handlers as (statement_preview, duration_ms).
_slow_query_handlers: list = []


def register_slow_query_handler(handler) -> None:
    """يُسجِّل observer واحداً للاستعلامات البطيئة (Phase D).

    الـ handler callable يُستدعى كـ ``handler(statement_preview, duration_ms)``
    لكل استعلام يتجاوز ``DB_SLOW_QUERY_MS``. المُسجِّل الحقيقي هو
    monitoring/db_metrics.py (R-D2: الاستيراد يعيش هناك، ليس هنا).
    Idempotent: نفس الـ callable لا يُسجَّل مرتين (تفادي العدّ المزدوج عند
    إعادة تشغيل on_startup في الاختبارات).
    """
    if callable(handler) and handler not in _slow_query_handlers:
        _slow_query_handlers.append(handler)


def _notify_slow_query_handlers(stmt_preview: str, duration_ms: float) -> None:
    """يوزّع حدث استعلام بطيء على كل الـ observers المسجّلين.

    كل handler معزول بـ try/except — observer فاشل لا يكسر مسار تسجيل
    الاستعلام البطيء (defense in depth: المراقبة لا تعطّل قاعدة البيانات).
    """
    for handler in tuple(_slow_query_handlers):
        try:
            handler(stmt_preview, duration_ms)
        except Exception as handler_e:
            logger.warning(f"slow-query handler raised (ignored): {handler_e}")


class DatabaseManager:
    """مدير قاعدة البيانات — Facade يفوِّض كل العمليات إلى 7 مستودعات متخصصة.

    الـ public API (أسماء الدوال + signatures) مطابق 100% للنسخة الأصلية،
    لكن التنفيذ الفعلي موزَّع على database/repositories/*. لذلك:
      - أي ملف `from database.manager import db_manager` يعمل دون تغيير.
      - أي استدعاء db_manager.<method>(...) يُفوَّض تلقائياً للـ repository.
    """

    def __init__(self, database_url: str):
        # رفع سعة pool لمواكبة 1000+ مستخدم نشط.
        # pool_size=20: حجم pool الثابت (يمكن خدمة 20 query متزامن مباشرة).
        # max_overflow=30: يسمح بـ 50 connection وقت الذروة (20 + 30).
        # pool_pre_ping=True: فحص الصحة قبل الاستخدام (تفادي dead connections
        #   بعد restart لـ PostgreSQL أو انقطاع الشبكة).
        # pool_recycle=1800: إعادة تدوير الاتصالات كل 30 دقيقة (تفادي
        #   stale connections خلف load balancer أو firewall timeouts).
        # pool_timeout=10: انتظار 10s قبل رفض الطلب بـ TimeoutError (يميّز
        #   بين بطء مؤقت واختناق حقيقي).
        # إضافة query_time listener لتسجيل
        # slow queries (>500ms) عبر before_cursor_execute / after_cursor_execute.
        if "postgresql" in database_url:
            self.engine = create_async_engine(
                database_url,
                echo=False,
                pool_size=20,
                max_overflow=30,
                pool_timeout=10,
                pool_pre_ping=True,
                pool_recycle=1800,
            )
            # تسجيل slow query listener (PostgreSQL فقط).
            self._register_slow_query_listener()
        else:
            self.engine = create_async_engine(database_url, echo=False)
        self.AsyncSessionLocal = async_sessionmaker(self.engine, expire_on_commit=False)

        # ─── إنشاء الـ 7 repositories وتمرير reference للـ Facade ───
        self.user_repo = UserRepository(self)
        self.order_repo = OrderRepository(self)
        self.product_repo = ProductRepository(self)
        self.coupon_repo = CouponRepository(self)
        self.cart_repo = CartRepository(self)
        self.wallet_repo = WalletRepository(self)
        from database.repositories.tsa_deposits_repository import TsaDepositsRepository
        self.tsa_deposits_repo = TsaDepositsRepository(self)
        self.audit_repo = AuditRepository(self)

    # ──────────────────── Slow Query Monitoring (TASK-4.14) ────────────────────

    # عتبة slow query — 500ms (configurable عبر
    # env DB_SLOW_QUERY_MS). أي استعلام يستغرق أطول يُسجَّل في logger.warning
    # مع statement مختصر + elapsed time.
    SLOW_QUERY_THRESHOLD_MS = float(os.environ.get("DB_SLOW_QUERY_MS", "500"))

    def _register_slow_query_listener(self) -> None:
        """يُسجِّل before/after cursor execute listeners لتسجيل slow queries.

        يعمل فقط مع sync engine بشكل مباشر؛ مع async engine نستخدم
        sqlalchemy.event.listen على self.engine.sync_engine.
        """
        try:
            from sqlalchemy import event
            import time as _time

            threshold_sec = self.SLOW_QUERY_THRESHOLD_MS / 1000.0

            @event.listens_for(self.engine.sync_engine, "before_cursor_execute")
            def _before_cursor_execute(conn, _cursor, statement, parameters, context, _executemany):
                context._query_start_time = _time.monotonic()

            @event.listens_for(self.engine.sync_engine, "after_cursor_execute")
            def _after_cursor_execute(conn, _cursor, statement, parameters, context, _executemany):
                start = getattr(context, "_query_start_time", None)
                if start is None:
                    return
                elapsed = _time.monotonic() - start
                if elapsed >= threshold_sec:
                    # مختصر الـ statement لتجنب إغراق السجل (أول 200 حرف).
                    stmt_preview = " ".join(statement.split())[:200]
                    logger.warning(
                        f"Slow query ({elapsed*1000:.0f}ms >= {self.SLOW_QUERY_THRESHOLD_MS:.0f}ms): "
                        f"{stmt_preview}"
                    )
                    # [Phase D / R-D2] fan-out إلى الـ observers المسجّلين
                    # (monitoring/db_metrics.py يُسجّل handler عند الإقلاع) —
                    # دون أي استيراد لـ monitoring من هذا الملف.
                    _notify_slow_query_handlers(stmt_preview, elapsed * 1000.0)
        except Exception as e:
            logger.warning(f"Failed to register slow query listener: {e}")

    # ──────────────────── Infrastructure (5) ────────────────────

    async def init_db(self):
        """إنشاء جميع الجداول في قاعدة البيانات إذا لم تكن موجودة"""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    @contextlib.asynccontextmanager
    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        """يوفر جلسة عمل (Session) غير متزامنة لاستخدامها مع 'async with' لضمان الإغلاق الصحيح"""
        async with self.AsyncSessionLocal() as session:  # FIX BUG-ROOT-001: was self.get_session() → RecursionError
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    def get_session_cm(self):
        """يعيد مدير سياق للجلسة (Session Context Manager) للاستخدام المباشر"""
        return self.get_session()

    async def close(self):
        """إغلاق محرك قاعدة البيانات وتحرير الاتصالات"""
        await self.engine.dispose()

    # ──────────────────── User / Referral (13) ────────────────────

    async def get_user(self, telegram_id: int):
        return await self.user_repo.get_user(telegram_id)

    async def get_or_create_user(self, telegram_id: int, username=None, first_name=None, last_name=None, referrer_id=None):
        return await self.user_repo.get_or_create_user(telegram_id, username, first_name, last_name, referrer_id)

    async def update_user_language(self, user_id: int, lang: str):
        return await self.user_repo.update_user_language(user_id, lang)

    async def update_user_role_atomic(self, user_id: int, role: str, actor_id=None):
        return await self.user_repo.update_user_role_atomic(user_id, role, actor_id)

    async def update_user_status(self, user_id: int, is_blocked: bool):
        return await self.user_repo.update_user_status(user_id, is_blocked)

    async def iter_all_users(self, chunk_size: int = 100, exclude_blocked: bool = False):
        async for u in self.user_repo.iter_all_users(chunk_size, exclude_blocked):
            yield u

    async def get_staff_members(self):
        return await self.user_repo.get_staff_members()

    async def create_referral(self, referrer_id: int, referred_id: int):
        return await self.user_repo.create_referral(referrer_id, referred_id)

    async def get_referral_by_referred_id(self, referred_id: int):
        return await self.user_repo.get_referral_by_referred_id(referred_id)

    async def get_referrer_id(self, referred_id: int):
        return await self.user_repo.get_referrer_id(referred_id)

    async def add_referral_commission(self, referral_id: int, amount: int, commission_type: str, order_id=None, deposit_id=None, session=None):
        return await self.user_repo.add_referral_commission(referral_id, amount, commission_type, order_id, deposit_id, session)

    async def get_referrals_for_user(self, user_id: int):
        return await self.user_repo.get_referrals_for_user(user_id)

    async def get_referral_commissions_for_user(self, user_id: int):
        return await self.user_repo.get_referral_commissions_for_user(user_id)

    # ──────────────────── Order (3) ────────────────────

    async def get_daily_order_count(self, user_id: int) -> int:
        return await self.order_repo.get_daily_order_count(user_id)

    async def get_orders_by_status_paginated(self, status: str, page: int = 1, page_size: int = 10):
        return await self.order_repo.get_orders_by_status_paginated(status, page, page_size)

    async def get_user_orders(self, user_id: int, limit: int = 10):
        return await self.order_repo.get_user_orders(user_id, limit)

    # ──────────────────── Product / Category (10) ────────────────────

    async def get_category(self, category_id: int):
        return await self.product_repo.get_category(category_id)

    async def get_categories(self, only_active: bool = True):
        return await self.product_repo.get_categories(only_active)

    async def create_category(self, name: str, **kwargs):
        return await self.product_repo.create_category(name, **kwargs)

    async def get_all_categories(self):
        return await self.product_repo.get_all_categories()

    async def get_all_products(self):
        return await self.product_repo.get_all_products()

    async def create_product(self, category_id: int, name: str, description: str, price_usd: int, stock_quantity: int, has_auto_inventory: bool, requires_player_id: bool = False, product_type: str = "digital"):
        return await self.product_repo.create_product(category_id, name, description, price_usd, stock_quantity, has_auto_inventory, requires_player_id, product_type)

    async def update_product(self, product_id: int, **kwargs) -> bool:
        return await self.product_repo.update_product(product_id, **kwargs)

    async def get_products(self, category_id: int = None, only_active: bool = True):
        return await self.product_repo.get_products(category_id, only_active)

    async def get_product(self, product_id: int):
        return await self.product_repo.get_product(product_id)

    async def delete_category(self, category_id: int, admin_id: int):
        return await self.product_repo.delete_category(category_id, admin_id)

    # ──────────────────── Coupon (3) ────────────────────

    async def get_coupon(self, code: str):
        return await self.coupon_repo.get_coupon(code)

    async def create_coupon(self, code: str, type, value: int, min_amount: int = 0, max_uses: int = 1, session=None, expires_at=None):
        return await self.coupon_repo.create_coupon(code, type, value, min_amount, max_uses, session, expires_at=expires_at)

    async def delete_coupon(self, coupon_id: int, admin_id: int = 0) -> bool:
        """[P3-V2 / AD-5] حذف كوبون بفحص وجود + AuditLog (False لمعرف غائب)."""
        return await self.coupon_repo.delete_coupon(coupon_id, admin_id)

    # ──────────────────── Cart (5) ────────────────────

    async def get_cart_details(self, user_id: int):
        return await self.cart_repo.get_cart_details(user_id)

    async def add_to_cart(self, user_id: int, product_id: int, quantity: int = 1) -> bool:
        return await self.cart_repo.add_to_cart(user_id, product_id, quantity)

    async def remove_from_cart(self, user_id: int, product_id: int):
        return await self.cart_repo.remove_from_cart(user_id, product_id)

    async def decrease_cart_quantity(self, user_id: int, product_id: int) -> bool:
        """[NAV-CAT v3.0 / المرحلة 4 — 4.4] تقليل كمية عنصر السلة بواحد
        (زر [-] في شاشة السلة) — لا ينزل تحت 1."""
        return await self.cart_repo.decrease_quantity(user_id, product_id)

    async def clear_cart(self, user_id: int):
        return await self.cart_repo.clear_cart(user_id)

    async def get_cart_summary(self, user_id: int) -> dict:
        return await self.cart_repo.get_cart_summary(user_id)

    # ──────────────────── Wallet / Deposit / Payment (12) ────────────────────

    async def create_pending_deposit(self, user_id: int, amount_cents: int, method_name: str, proof_photo_id: str):
        return await self.wallet_repo.create_pending_deposit(user_id, amount_cents, method_name, proof_photo_id)

    async def get_pending_deposit(self, deposit_id: int):
        return await self.wallet_repo.get_pending_deposit(deposit_id)

    async def update_pending_deposit_admin_msg(self, deposit_id: int, message_id: int):
        return await self.wallet_repo.update_pending_deposit_admin_msg(deposit_id, message_id)

    async def process_deposit_approval(self, deposit_id: int, final_amount_cents: int, admin_id: int, tx_ref: str = "", allow_no_tx: bool = False, session=None):
        # [V19/PHASE_1/D-1] tx_ref صريح + تخطٍّ موثّق يمرّان كما هما (None القديم = بلا تغيير — R13)
        return await self.wallet_repo.process_deposit_approval(deposit_id, final_amount_cents, admin_id, tx_ref, allow_no_tx, session)

    async def process_deposit_rejection(self, deposit_id: int, admin_id: int, reason: str):
        return await self.wallet_repo.process_deposit_rejection(deposit_id, admin_id, reason)

    async def get_payment_methods(self, only_active: bool = True):
        return await self.wallet_repo.get_payment_methods(only_active)

    async def get_payment_method(self, method_id: int):
        return await self.wallet_repo.get_payment_method(method_id)

    async def get_payment_method_by_id(self, method_id: int):
        return await self.wallet_repo.get_payment_method_by_id(method_id)

    async def add_payment_method(self, name: str, description_ar: str = None, description_en: str = None, code: str = None):
        return await self.wallet_repo.add_payment_method(name, description_ar, description_en, code)

    async def delete_payment_method(self, method_id: int) -> bool:
        return await self.wallet_repo.delete_payment_method(method_id)

    async def soft_delete_payment_method(self, method_id: int) -> bool:
        return await self.wallet_repo.soft_delete_payment_method(method_id)

    async def update_payment_method(self, method_id: int, name: str, description_ar=None, description_en=None, is_active: bool = True, admin_id=None, code=None):
        return await self.wallet_repo.update_payment_method(method_id, name, description_ar, description_en, is_active, admin_id, code)

    # ──────────── [PLAN_TSA v2.0 / PHASE_15] الدفع التلقائي (تفويض) ────────────

    async def complete_auto_verified_deposit(self, deposit_id: int, final_amount_cents: int, provider: str, tx_id: str, raw_amount_text: str, fx_rate_used: str):
        return await self.wallet_repo.complete_auto_verified_deposit(
            deposit_id, final_amount_cents, provider, tx_id, raw_amount_text, fx_rate_used)

    async def find_completed_deposit_by_tx(self, external_tx_id: str) -> bool:
        return await self.tsa_deposits_repo.find_completed_deposit_by_tx(external_tx_id)

    async def get_or_create_auto_deposit(self, user_id: int, provider: str, amount_cents: int, method_name: str, currency: str, raw_amount_text: str, provider_gsm: Optional[str] = None, fx_rate_pinned: Optional[str] = None):
        # [V19/PHASE_2/D-4] fx_rate_pinned يُمرَّر كما هو (None = بلا تغيير — R13)
        return await self.tsa_deposits_repo.get_or_create_auto_deposit(
            user_id, provider, amount_cents, method_name, currency, raw_amount_text, provider_gsm, fx_rate_pinned)

    async def attach_proof_to_deposit(self, deposit_id: int, proof_photo_id: str) -> bool:
        return await self.tsa_deposits_repo.attach_proof_to_deposit(deposit_id, proof_photo_id)

    async def reject_deposit_system(self, deposit_id: int, reason: str) -> bool:
        return await self.tsa_deposits_repo.reject_deposit_system(deposit_id, reason)

    async def mark_deposit_queue_reason(self, deposit_id: int, marker: str) -> None:
        return await self.tsa_deposits_repo.mark_deposit_queue_reason(deposit_id, marker)

    # [V20-P5/D-5] وسم TXTRY مع حفظ عدّاد NF + عدّاد الإخفاقات الموحّد
    async def mark_deposit_txtry(self, deposit_id: int, tx: str) -> None:
        return await self.tsa_deposits_repo.mark_deposit_txtry(deposit_id, tx)

    async def bump_txtry_not_found(self, deposit_id: int, tx: str) -> int:
        return await self.tsa_deposits_repo.bump_txtry_not_found(deposit_id, tx)

    async def set_deposit_amount_cents(self, deposit_id: int, amount_cents: int) -> None:
        return await self.tsa_deposits_repo.set_deposit_amount_cents(deposit_id, amount_cents)

    async def set_deposit_provider_gsm(self, deposit_id: int, gsm: str) -> None:
        """[V21.3/D-1] تسجيل الحساب الذي قبض المال (البحث المروح) —
        تفويض مباشر للمستودع (عقد Facade القائم)."""
        return await self.tsa_deposits_repo.set_deposit_provider_gsm(deposit_id, gsm)

    async def list_pending_auto_deposits(self, min_age_seconds: int = 0, limit: int = 32, only_unverified: bool = False):
        return await self.tsa_deposits_repo.list_pending_auto_deposits(min_age_seconds, limit, only_unverified)

    async def count_pending_auto_deposits(self) -> int:
        return await self.tsa_deposits_repo.count_pending_auto_deposits()

    # ── [V19/PHASE_3/D-6] دورة حياة الرحلات المهجورة ──

    async def close_auto_deposit_journey(self, user_id: int, provider: Optional[str], reason: str) -> int:
        """[V19/PHASE_3] إغلاق نظامي لصفوف رحلة بلا علامة — انظر المستودع."""
        return await self.tsa_deposits_repo.close_auto_deposit_journey(
            user_id, provider, reason)

    async def list_abandoned_journeys(self, older_than_minutes: int = 30) -> list:
        return await self.tsa_deposits_repo.list_abandoned_journeys(
            older_than_minutes)

    async def recent_completed_for_double_check(self, user_id: int, provider: str, exclude_deposit_id: int, within_minutes: int = 10) -> list:
        """[V19/PHASE_5/D-13] للتحقق المزدوج اللطيف في الإيصال (لا منع)."""
        return await self.tsa_deposits_repo.recent_completed_for_double_check(
            user_id, provider, exclude_deposit_id, within_minutes)

    # ──────────────────── Audit / Settings (4) ────────────────────

    async def add_audit_log(self, admin_id: int, action: str, target_type: str = None, target_id: str = None, details: str = None, session=None):
        return await self.audit_repo.add_audit_log(admin_id, action, target_type, target_id, details, session)

    async def get_audit_logs(self, limit: int = 20):
        return await self.audit_repo.get_audit_logs(limit)

    async def get_audit_logs_page(self, page: int = 0, page_size: int = 20):
        """[P3-V2 / AD-3] صفحة سجل التدقيق + الإجمالي (ترقيم اللوحة)."""
        return await self.audit_repo.get_audit_logs_page(page, page_size)

    async def get_setting(self, key: str, default=None):
        return await self.audit_repo.get_setting(key, default)

    async def set_setting(self, key: str, value: str, session=None):
        # يقبل الآن session خارجي لتمكين
        # المعاملة الذرية (setting + audit log) في settings_service.set_setting.
        return await self.audit_repo.set_setting(key, value, session=session)


db_manager = DatabaseManager(DATABASE_URL)
