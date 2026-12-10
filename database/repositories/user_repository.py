"""user_repository.py — مستودع المستخدمين والإحالات (Referral).

تم استخراجه من database/manager.py (God Class) في الجولة 5.
يحتوي على 13 دالة:
  - get_user
  - get_or_create_user (يستدعي self.get_user + self.create_referral داخلياً)
  - update_user_language
  - update_user_role_atomic (يستدعي self.get_user + permission_service)
  - update_user_status
  - iter_all_users (مولد — keyset pagination)
  - get_staff_members
  - create_referral (قفل صفي لمنع Race Condition)
  - get_referral_by_referred_id
  - get_referrer_id
  - add_referral_commission
  - get_referrals_for_user
  - get_referral_commissions_for_user

القيود المحفوظة:
  - لا تغيير في الـ signature.
  - create_referral يحتفظ بآلية القفل الصفية + تعليق [ZERO-TRUST FIX].
  - update_user_role_atomic يحتفظ بفحص permission_service.manage_roles.
"""
import logging
from typing import List, Optional, AsyncGenerator

from sqlalchemy import update
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import User, Referral, ReferralCommission
from database.constants import UserRole

logger = logging.getLogger(__name__)


class UserRepository:
    """مستودع المستخدمين والإحالات — يُفوِّض إليه DatabaseManager كل عمليات User/Referral."""

    def __init__(self, db_manager):
        # مرجع للـ Facade لاستدعاء get_session / AsyncSessionLocal
        self.db = db_manager

    # ──────────────────── User ────────────────────

    async def get_user(self, telegram_id: int) -> Optional[User]:
        """جلب بيانات مستخدم بواسطة معرف تيليجرام"""
        try:
            async with self.db.get_session() as session:  # 
                stmt = select(User).where(User.telegram_id == telegram_id)
                result = await session.execute(stmt)
                return result.scalar_one_or_none()
        except Exception as e:
            logger.error(f"Error in get_user: {e}")
            return None

    async def get_or_create_user(self, telegram_id: int, username: Optional[str] = None, first_name: Optional[str] = None, last_name: Optional[str] = None, referrer_id: Optional[int] = None) -> Optional[User]:
        """جلب بيانات مستخدم أو إنشاؤه إذا كان جديداً"""
        try:
            async with self.db.get_session() as session:
                stmt = select(User).where(User.telegram_id == telegram_id)
                result = await session.execute(stmt)
                user = result.scalar_one_or_none()

                if user:
                    # مستخدم موجود مسبقاً
                    return user, False  # False = مستخدم موجود مسبقاً
                if not user:
                    user = User(
                        telegram_id=telegram_id,
                        username=username,
                        first_name=first_name,
                        last_name=last_name
                    )
                    session.add(user)
                    await session.commit()
                    await session.refresh(user)
                    if referrer_id:
                        # [BUG-FUNC-01 FIX] التحقق من وجود المحيل قبل إنشاء الإحالة
                        # [BUG-ROOT-REFERRAL] try/except مستقل — فشل الإحالة لا يُفقد is_new=True
                        try:
                            referrer = await self.get_user(referrer_id)
                            if referrer:
                                await self.create_referral(referrer_id, user.telegram_id)
                                logger.info(f"[REFERRAL] تم إنشاء إحالة: المحيل {referrer_id} → الجديد {telegram_id}")
                            else:
                                logger.warning(f"[REFERRAL] المحيل {referrer_id} غير موجود في DB")
                        except Exception as ref_err:
                            logger.error(f"[REFERRAL] فشل create_referral للمستخدم {telegram_id}: {ref_err}")
                    # [BUG-C01 FIX] إضافة return الناقصة للمستخدمين الجدد
                    return user, True  # True = مستخدم جديد
        except Exception as e:
            logger.error(f"Error in get_or_create_user: {e}")
            # [BUG-ROOT-REFERRAL] إعادة tuple دائماً لمنع crash في middleware
            return None, False

    async def update_user_language(self, user_id: int, lang: str):
        """تحديث لغة واجهة البوت للمستخدم"""
        async with self.db.get_session() as session:
            stmt = update(User).where(User.telegram_id == user_id).values(language=lang)
            await session.execute(stmt)
            await session.commit()

    async def update_user_role_atomic(self, user_id: int, role: str, actor_id: Optional[int] = None):
        """تحديث رتبة المستخدم (مثلاً ترقيته لمشرف) بشكل ذري.

        فحص صلاحية manage_roles داخلياً إذا تم تمرير
        actor_id. هذا طبقة دفاع أخيرة في database layer — حتى لو أُستدعيت
        الدالة من سكربت إداري أو cron job بدون المرور بـ AdminMiddleware،
        يُرفض التغيير إذا لم يكن actor_id يملك manage_roles.

        التوافق مع الوراء (backward-compat): إذا لم يُمرَّر actor_id (None)،
        نحافظ على السلوك القديم (لا فحص صلاحية). هذا ضروري لعدم كسر:
          - سكربتات الإعداد الأولية (initial bootstrap) التي تُنشئ أول SUPER_ADMIN.
          - اختبارات الوحدة التي تستدعي الدالة مباشرة.
          - migrate_encrypt_pii.py الذي قد يحتاج لتعديل بيانات المستخدم.
        في الإنتاج، يجب دائماً تمرير actor_id من المُتصلات الإدارية.
        """
        # فحص صلاحية if actor_id مُمرَّر.
        if actor_id is not None:
            try:
                actor = await self.get_user(actor_id)
                if actor is None:
                    raise PermissionError(
                        f"update_user_role_atomic: actor_id={actor_id} غير موجود في DB — رفض"
                    )
                # فحص صلاحية manage_roles باستخدام permission_service (استيراد داخلي
                # لتفادي circular import).
                from services.permission_service import permission_service
                if not permission_service.has_permission(actor.role, "manage_roles"):
                    raise PermissionError(
                        f"update_user_role_atomic: actor_id={actor_id} (role={actor.role}) "
                        f"ليس لديه manage_roles — رفض تغيير رتبة user_id={user_id} إلى {role}"
                    )
            except PermissionError:
                raise
            except Exception as e:
                # أي خطأ في فحص الصلاحية يُعتبر رفضاً (Fail-Closed).
                logger.error(f"update_user_role_atomic: فشل فحص صلاحية actor_id={actor_id}: {e}")
                raise PermissionError(
                    f"update_user_role_atomic: فشل التحقق من صلاحية actor_id={actor_id}: {e}"
                )
        async with self.db.get_session() as session:
            stmt = update(User).where(User.telegram_id == user_id).values(role=role)
            await session.execute(stmt)
            await session.commit()

    async def update_user_status(self, user_id: int, is_blocked: bool):
        """حظر أو فك حظر مستخدم من استخدام البوت"""
        async with self.db.get_session() as session:  # 
            stmt = update(User).where(User.telegram_id == user_id).values(is_blocked=is_blocked)
            await session.execute(stmt)
            await session.commit()

    async def iter_all_users(self, chunk_size: int = 100, exclude_blocked: bool = False) -> AsyncGenerator[User, None]:
        """مولد (Generator) للمرور على جميع المستخدمين (مفيد للإذاعة الجماعية)

        keyset pagination بدل جلسة مفتوحة طول عمر المهمة —
        نُطلق جلسة منفصلة لكل دفعة (chunk) ونُغلقه بين الدفعات لتجنب exhaustion
        الـ connection pool عند المرور على مئات الآلاف من المستخدمين.
        مع exclude_blocked=True نُرحّل الفلترة لـ SQL بدل
        تطبيقها في Python، يوفّر load + network لكل مستخدم محظور.
        chunk_size يُحترَم فعلياً الآن (تم في P5) — يمر لـ
        LIMIT في كل دفعة. قبل P5 كان يُتجاهل وتُجلب كل الصفوف في جلسة واحدة.
        """
        last_id = 0
        while True:
            # جلسة منفصلة لكل دفعة — تُحرَّر تلقائياً عند exit
            async with self.db.get_session() as session:  # 
                stmt = select(User).where(User.id > last_id).order_by(User.id).limit(chunk_size)
                # فلترة المحظورين في SQL إن طُلب
                if exclude_blocked:
                    stmt = stmt.where(User.is_blocked == False)  # noqa: E712 — explicit False for SQLAlchemy
                result = await session.execute(stmt)
                batch = result.scalars().all()

            if not batch:
                break
            for user_obj in batch:
                yield user_obj
            last_id = batch[-1].id
            # الجلسة أُغلقت هنا — الـ connection رجع للـ pool

    async def get_staff_members(self) -> List[User]:
        """جلب قائمة أعضاء الفريق الإداري (غير المستخدمين العاديين)"""
        async with self.db.get_session() as session:  # 
            stmt = select(User).where(
                User.role.in_([
                    UserRole.SUPER_ADMIN,
                    UserRole.ADMIN,
                    UserRole.OPERATOR,
                    UserRole.SUPPORT
                ])
            )
            result = await session.execute(stmt)
            return result.scalars().all()

    # ──────────────────── Referral ────────────────────

    async def create_referral(self, referrer_id: int, referred_id: int) -> Optional[Referral]:
        """إنشاء سجل إحالة جديد — مؤمّن ضد Race Condition (BUG-CRIT-02 FIX)"""
        # [ZERO-TRUST FIX] الفحص والإدراج في نفس الجلسة مع with_for_update()
        # لمنع حالة التنافس التي كانت تُسبب خسارة صامتة للإحالات
        async with self.db.get_session() as session:  # 
            try:
                # التحقق من أن المحيل والمحال ليسا نفس الشخص
                if referrer_id == referred_id:
                    logger.warning(f"المحيل {referrer_id} لا يمكن أن يحيل نفسه.")
                    return None

                # ✅ فحص وجود إحالة سابقة في نفس الجلسة مع قفل FOR UPDATE
                # يمنع طلبين متزامنين من تجاوز الفحص معاً
                existing_stmt = select(Referral).where(
                    Referral.referred_id == referred_id
                ).with_for_update()
                existing = (await session.execute(existing_stmt)).scalar_one_or_none()

                if existing:
                    logger.warning(f"المستخدم {referred_id} تم إحالته بالفعل بواسطة {existing.referrer_id}")
                    return None

                referral = Referral(
                    referrer_id=referrer_id,
                    referred_id=referred_id
                )
                session.add(referral)
                await session.commit()
                await session.refresh(referral)
                return referral
            except Exception as e:
                await session.rollback()
                logger.error(f"Error in create_referral (referrer={referrer_id}, referred={referred_id}): {e}")
                return None

    async def get_referral_by_referred_id(self, referred_id: int) -> Optional[Referral]:
        """جلب سجل الإحالة بناءً على معرف المستخدم المحال"""
        async with self.db.get_session() as session:  # 
            stmt = select(Referral).where(Referral.referred_id == referred_id)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_referrer_id(self, referred_id: int) -> Optional[int]:
        """جلب معرف المحيل لمستخدم معين"""
        async with self.db.get_session() as session:  # 
            stmt = select(Referral.referrer_id).where(Referral.referred_id == referred_id)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def add_referral_commission(self, referral_id: int, amount: int, commission_type: str, order_id: Optional[int] = None, deposit_id: Optional[int] = None, session: Optional[AsyncSession] = None) -> ReferralCommission:
        """إضافة عمولة إحالة — دعم deposit_id منفصل عن order_id"""
        _session = session
        should_commit = False
        if _session is None:
            _session = self.db.AsyncSessionLocal()
            should_commit = True

        try:
            commission = ReferralCommission(
                referral_id=referral_id,
                order_id=order_id,
                deposit_id=deposit_id,  # 
                amount=amount,
                commission_type=commission_type
            )
            _session.add(commission)
            if should_commit:
                await _session.commit()
            return commission
        except Exception:
            if should_commit:
                await _session.rollback()
            raise
        finally:
            if should_commit:
                await _session.close()

    async def get_referrals_for_user(self, user_id: int) -> List[Referral]:
        """جلب جميع المستخدمين الذين أحالهم مستخدم معين"""
        async with self.db.get_session() as session:  # 
            stmt = select(Referral).where(Referral.referrer_id == user_id).options(selectinload(Referral.referred))
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_referral_commissions_for_user(self, user_id: int) -> List[ReferralCommission]:
        """جلب جميع عمولات الإحالة لمستخدم معين (كمحيل)"""
        async with self.db.get_session() as session:  # 
            stmt = select(ReferralCommission).join(Referral).where(Referral.referrer_id == user_id).options(selectinload(ReferralCommission.referral))
            result = await session.execute(stmt)
            return result.scalars().all()
