"""tests/test_phase6_admin_state_clearing.py — [NAV-CAT v3.0 / المرحلة 6 — 6.6-د]

اختبار «مسح الحالة الإداري» التكاملي لكل زر إلغاء/رجوع إداري أُصلح في
المرحلة 5 (5.12-أ/ب/ج/د/هـ/و/ز + جذر الطلبات): الضغط عليه ثم كتابة نص
عشوائي:
  1. لا يغيّر أي إعداد (لقطة كاملة لجدول Setting قبل/بعد — تطابق تام).
  2. لا يُبتلع كمدخل: النص يُغذّى عبر **Dispatcher حقيقي** (aiogram) بعد
     الضغط — يجب أن يعبر راوتر الوحدة (معالجاتها النصية كلها مقيّدة
     بحالة FSM — يتحقق الاختبار) وأن يصل إلى راوتر الحارس الأخير، لا أن
     تلتقطه معالجات الإدخال القديمة.

لماذا Dispatcher حقيقي بدل تحقق الحالة فقط؟ جذر العلة (P-66) هو أن
الضغط كان ينقل الشاشة وتبقى الحالة حية — والدليل القاطع على الإصلاح هو
سلوك التوزيع الفعلي: مع الحالة الممسوحة لا يطابق معالجُ الإدخال الرسالةَ
(فلتر الحالة يرفضها) فتسقط للحارس. عيّنة الضبط المعاكس (اختبار التحقق
الذاتي) تثبت أن الآلية تعمل: بحالة حية النص يُبتلع فعلاً.

كل وجهة أُصلحت في المرحلة 5 مغطاة:
  أ  admin_coupons_main          (كل وجهات الإلغاء الست تجتمع في الجذر)
  ب  aluu_keys_view              (تدوير مفاتيح ALUU)
  ج  admin_settings_main_menu    (عمولة الإحالة) + admin_force_join_menu
  د  show_team_menu              (ترقية الطاقم)
  هـ db_restore_list_view        (خطوتا تأكيد الاستعادة)
  و  smm_admin_main              (هامش SMM)
  ز  sms_admin_main              (هامش SMS) + شاشة مفاتيح SMSPool
  +  admin_orders_main           (بيانات تسليم/بحث برقم الطلب)
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Message, Update
from aiogram.types import User as AiogramUser

from database.constants import UserRole
from database.manager import db_manager
from database.models import Setting, User

# ════════════════════════════════════════════════════════════════════════════
# عدة الاختبار
# ════════════════════════════════════════════════════════════════════════════

TEST_USER_ID = 555
RANDOM_TEXT = "نص عشوائي 50 غير مقصود"


class FakeMessage:
    def __init__(self):
        self.sent: list = []
        self.edited: list = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.edited.append((text, reply_markup))

    async def delete(self):
        pass


class FakeCallback:
    def __init__(self, user_id: int = TEST_USER_ID):
        self.data = ""
        self.message = FakeMessage()
        self.bot = None
        self.from_user = SimpleNamespace(id=user_id)
        self.answered: list = []

    async def answer(self, text=None, show_alert=False):
        self.answered.append((text, show_alert))
        return True


def make_user(role=UserRole.SUPER_ADMIN, lang="ar", telegram_id=TEST_USER_ID):
    user = User(telegram_id=telegram_id, balance=0, language=lang)
    user.role = role
    return user


SUPER = make_user(UserRole.SUPER_ADMIN)


async def settings_snapshot() -> dict:
    """لقطة كاملة لجدول الإعدادات — عقد «لا يغيّر أي إعداد»."""
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            __import__("sqlalchemy").select(Setting))).scalars().all()
        return {s.key: s.value for s in rows}


def clone_router(src: Router) -> Router:
    """نسخة عذراء من راوتر وحدة (بلا أب) تحمل نفس المعالجات والمرشحات.

    راوتر aiogram له أب واحد مدى الحياة (include_router يلحقه نهائياً) —
    والاختبار يبني Dispatcher جديداً لكل حالة (تخزين FSM نظيف)، فيُنسخ
    الراوتر بدل تحييد راوتر الوحدة الحقيقي.
    """
    fresh = Router(name=f"clone:{src.name}")
    for h in src.message.handlers:
        fresh.message.register(h.callback, *[f.callback for f in h.filters])
    for h in src.callback_query.handlers:
        fresh.callback_query.register(
            h.callback, *[f.callback for f in h.filters])
    return fresh


async def _press_then_type(module_router, press) -> dict:
    """السيناريو الموحَّد: حالة إدارية عالقة ← ضغط وجهة الإلغاء ← كتابة
    نص عشوائي عبر التوزيع الحقيقي.

    نسخة الراوتر تُلحق بـ Dispatcher الاختبار مع راوتر حارس أخير يستقبل
    أي نص لم تلتقطه معالجات الوحدة — ابتلاع النص (وصوله لمعالج إدخال
    الوحدة) يُكشف بغيابه عن الحارس.
    """
    sentinel = Router()
    seen: list[str] = []

    @sentinel.message(F.text)
    async def _catch_all(message: Message):
        seen.append(message.text)

    dp = Dispatcher()
    dp.include_router(clone_router(module_router))
    dp.include_router(sentinel)
    bot = Bot(token="1:TEST")

    key = StorageKey(bot_id=bot.id, chat_id=TEST_USER_ID,
                     user_id=TEST_USER_ID)
    ctx = FSMContext(storage=dp.fsm.storage, key=key)
    await press(ctx)
    report = {
        "state_after_press": await ctx.get_state(),
        "data_after_press": await ctx.get_data(),
    }
    msg = Message.model_construct(
        message_id=9, date=datetime.now(timezone.utc),
        chat=Chat.model_construct(id=TEST_USER_ID, type="private"),
        from_user=AiogramUser.model_construct(
            id=TEST_USER_ID, is_bot=False, first_name="Tester"),
        text=RANDOM_TEXT,
    )
    await dp.feed_update(bot, Update.model_construct(update_id=1,
                                                     message=msg))
    report["sentinel_seen"] = seen
    report["swallowed"] = RANDOM_TEXT not in seen
    return report


# ════════════════════════════════════════════════════════════════════════════
# 0 — التحقق الذاتي من آلية الابتلاع (عينة معاكسة تثبت دقة الاختبار)
# ════════════════════════════════════════════════════════════════════════════

class TestSwallowingMechanism:

    async def test_active_state_actually_swallows(self):
        """بحالة حية، معالج الإدخال المقيّد بالحالة يلتقط النص فعلاً —
        هذه الآلية نفسها التي تجعل «مسح الحالة» هو الإصلاح الصحيح."""
        from aiogram.fsm.state import State, StatesGroup

        class Probe(StatesGroup):
            waiting = State()

        router = Router()
        calls: list[str] = []

        @router.message(Probe.waiting, F.text)
        async def _gated(message: Message):
            calls.append(message.text)

        sentinel = Router()
        seen: list[str] = []

        @sentinel.message(F.text)
        async def _catch_all(message: Message):
            seen.append(message.text)

        dp = Dispatcher()
        dp.include_router(router)
        dp.include_router(sentinel)
        bot = Bot(token="1:TEST")
        ctx = FSMContext(
            storage=dp.fsm.storage,
            key=StorageKey(bot_id=bot.id, chat_id=TEST_USER_ID,
                           user_id=TEST_USER_ID))
        await ctx.set_state(Probe.waiting)

        msg = Message.model_construct(
            message_id=9, date=datetime.now(timezone.utc),
            chat=Chat.model_construct(id=TEST_USER_ID, type="private"),
            from_user=AiogramUser.model_construct(
                id=TEST_USER_ID, is_bot=False, first_name="T"),
            text=RANDOM_TEXT)
        await dp.feed_update(bot, Update.model_construct(update_id=1,
                                                         message=msg))
        assert calls == [RANDOM_TEXT], "بحالة حية النص يُبتلع فعلاً"
        assert seen == []


# ════════════════════════════════════════════════════════════════════════════
# 1 — الوجهات الثمان المصلحة (البوابة)
# ════════════════════════════════════════════════════════════════════════════

class TestAdminCancelClearsState:

    async def test_referral_commission_back_button(self):
        """5.12-ج: «رجوع» شاشة عمولة الإحالة ← كتابة 50 لا يغيّر العمولة
        ولا يُبتلع (كانت العمولة تتغير فعلياً بعد الإلغاء — P-66)."""
        from modules.admin.handlers import admin_settings as mod

        await mod.settings_service.set_setting(
            "referral_commission_percentage", "10")
        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.AdminState.
                                waiting_for_referral_commission_percentage)
            cb = FakeCallback()
            await mod.admin_settings_main_menu(cb, make_user(
                UserRole.SUPER_ADMIN), state=ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert report["data_after_press"] == {}
        assert not report["swallowed"], (
            "النص العشوائي ابتُلع بعد «إلغاء» عمولة الإحالة")
        assert report["sentinel_seen"] == [RANDOM_TEXT]
        value = await mod.settings_service.get_setting(
            "referral_commission_percentage")
        assert value == "10", "العمولة تغيّرت بصمت بعد الإلغاء!"
        assert await settings_snapshot() == before

    async def test_force_join_channel_cancel_button(self):
        """5.12-ج: «إلغاء» شاشة قناة الانضمام يمسح waiting_for_channel."""
        from modules.admin.handlers import admin_settings as mod

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.AdminState.
                                waiting_for_force_join_channel)
            cb = FakeCallback()
            await mod.admin_force_join_menu(cb, make_user(
                UserRole.SUPER_ADMIN), bot=None, state=ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert not report["swallowed"], (
            "النص ابتُلع كمعرّف قناة بعد الإلغاء")
        assert await settings_snapshot() == before

    async def test_key_rotation_cancel_then_random_text(self):
        """5.12-ب: «إلغاء» تدوير مفاتيح ALUU ← نص عشوائي لا يصبح مفتاح
        API (المفتاح المخزن يبقى كما هو)."""
        from modules.admin.handlers import admin_providers as mod
        from utils.callback_factories import ProviderCallback

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.ProviderKeysState.waiting_for_api_key)
            await ctx.update_data(provider_pid="aluu")
            cb = FakeCallback()
            await mod.aluu_keys_view(
                cb, make_user(UserRole.SUPER_ADMIN),
                ProviderCallback(action="aluu_keys", provider_id="aluu"),
                ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert report["data_after_press"] == {}, "سر وهمي بقى في الحالة"
        assert not report["swallowed"], (
            "النص العشوائي اعتُبر مفتاح API (تحوّل سر فعلي)")
        key = await mod.settings_service.get_setting("aluu_api_key")
        assert key is None or key == before.get("aluu_api_key")
        assert await settings_snapshot() == before

    async def test_team_promotion_cancel_clears_target(self):
        """5.12-د: إلغاء تدفق الترقية يمسح target_id وبيانات الطاقم."""
        from modules.admin.handlers import admin_team as mod

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.TeamState.confirm_promotion)
            await ctx.update_data(target_id=999)
            cb = FakeCallback()
            await mod.show_team_menu(cb, make_user(UserRole.SUPER_ADMIN),
                                     state=ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert report["data_after_press"] == {}, "target_id بقى حياً"
        assert not report["swallowed"], (
            "النص اعتُبر معرّف أدمن للترقية بعد الإلغاء")
        assert await settings_snapshot() == before

    async def test_restore_confirm_cancel_clears_code_wait(self, monkeypatch):
        """5.12-هـ: إلغاء خطوتي تأكيد الاستعادة يمسح waiting_for_code —
        أي رسالة لاحقة لم تعد تُفحص كرمز استعادة."""
        from modules.admin.handlers import admin_database as mod

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.RestoreConfirm.waiting_for_code)
            cb = FakeCallback()
            # قائمة نسخ فارغة (لا artifacts في بيئة الاختبار) — الشاشة
            # تُعرض وتُمسح الحالة قبلها.
            # monkeypatch يسترجع الدالة الأصلية بعد الاختبار (لا تلوث
            # لاختبارات الاستعادة اللاحقة في نفس الجلسة).
            monkeypatch.setattr(mod.db_admin_service,
                                "list_restore_artifacts", lambda: [])
            await mod.db_restore_list_view(
                cb, make_user(UserRole.SUPER_ADMIN), state=ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert not report["swallowed"], (
            "النص العشوائي فُحص كرمز استعادة بعد الإلغاء")
        assert await settings_snapshot() == before

    async def test_smm_margin_cancel_then_typing_number(self):
        """5.12-و: «إلغاء» شاشة هامش SMM ← كتابة «50» لا يغيّر الهامش
        (سيناريو التجربة اليدوية حرفياً)."""
        from modules.smm.handlers import smm_admin as mod

        await mod.settings_service.set_setting(
            "smm_profit_multiplier", "2.0")
        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.SmmAdminState.waiting_markup)
            cb = FakeCallback()
            await mod.smm_admin_main(cb, state=ctx,
                                     user=make_user(UserRole.SUPER_ADMIN))

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None, (
            "حالة هامش SMM بقيت حية بعد الإلغاء (P-66)")
        assert not report["swallowed"], "«50» ابتُلعت كهامش بعد الإلغاء"
        value = await mod.settings_service.get_setting(
            "smm_profit_multiplier")
        assert value == "2.0", "هامش SMM تغيّر بصمت بعد الإلغاء!"
        assert await settings_snapshot() == before

    async def test_sms_markup_cancel_then_typing_number(self):
        """5.12-ز: «إلغاء» شاشة هامش SMS ← كتابة رقم لا يغيّر شيئاً."""
        from modules.sms.handlers import sms_admin as mod

        await mod.settings_service.set_setting("sms_profit_multiplier",
                                               "1.5")
        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.SmsAdminState.waiting_markup)
            cb = FakeCallback()
            await mod.sms_admin_main(cb, state=ctx,
                                     user=make_user(UserRole.SUPER_ADMIN))

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert not report["swallowed"], "الرقم ابتُلع كهامش SMS"
        value = await mod.settings_service.get_setting(
            "sms_profit_multiplier")
        assert value == "1.5"
        assert await settings_snapshot() == before

    async def test_sms_api_key_screen_cancel(self):
        """5.12-ز: إلغاء شاشة إدخال مفتاح SMSPool يمسح waiting_api_key."""
        from modules.sms.handlers import sms_admin as mod

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.SmsAdminState.waiting_api_key)
            cb = FakeCallback()
            # وجهة الإلغاء: شاشة المفاتيح (aluu_keys النمط المكافئ في SMS)
            await mod.sms_admin_keys_view(cb, state=ctx,
                                          user=make_user(
                                              UserRole.SUPER_ADMIN))

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert report["data_after_press"] == {}
        assert not report["swallowed"], (
            "النص ابتُلع كمفتاح SMSPool بعد الإلغاء")
        assert await settings_snapshot() == before

    async def test_orders_root_clears_delivery_input(self):
        """5.12 (جذر الطلبات): بيانات التسليم المعلّقة لا تبتلع رسائل
        الأدمن بعد العودة للجذر."""
        from modules.admin.handlers import admin_orders as mod

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.AdminOrderStates.
                                waiting_for_delivery_data)
            await ctx.update_data(order_id=777)
            cb = FakeCallback()
            await mod.admin_orders_main(
                cb, make_user(UserRole.SUPER_ADMIN), state=ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert report["data_after_press"] == {}
        assert not report["swallowed"], (
            "النص ابتُلع كبيانات تسليم بعد العودة للجذر")
        assert await settings_snapshot() == before

    async def test_coupons_root_clears_waiting_code(self):
        """5.12-أ: جذر الكوبونات (وجهة الإلغاءات الست) يمسح الخطوة
        القديمة — النص اللاحق ليس كود كوبون."""
        from modules.admin.handlers import admin_coupons as mod

        before = await settings_snapshot()

        async def press(ctx):
            await ctx.set_state(mod.CouponStates.waiting_for_code)
            cb = FakeCallback()
            await mod.admin_coupons_main(cb, make_user(UserRole.SUPER_ADMIN),
                                         state=ctx)

        report = await _press_then_type(mod.router, press)
        assert report["state_after_press"] is None
        assert not report["swallowed"], (
            "النص ابتُلع ككود كوبون جديد بعد الإلغاء")
        assert await settings_snapshot() == before


# ════════════════════════════════════════════════════════════════════════════
# 2 — عقود بنية: معالجات الإدخال الإدارية كلها مقيّدة بالحالة
# ════════════════════════════════════════════════════════════════════════════

class TestInputModuleContract:

    @pytest.mark.parametrize("module_name", [
        "modules.admin.handlers.admin_settings",
        "modules.admin.handlers.admin_coupons",
        "modules.admin.handlers.admin_team",
        "modules.admin.handlers.admin_providers",
        "modules.admin.handlers.admin_orders",
        "modules.smm.handlers.smm_admin",
        "modules.sms.handlers.sms_admin",
    ])
    def test_every_message_handler_is_state_gated(self, module_name):
        """بنية الحماية: كل معالج نصي في وحدات الإدارة مقيّد بحالة FSM —
        هذا ما يجعل مسح الحالة كافياً لمنع الابتلاع (دفاع في العمق)."""
        import importlib

        mod = importlib.import_module(module_name)
        router = mod.router
        assert router.message.handlers, (
            f"{module_name} بلا معالجات نصية — غريب")
        for handler in router.message.handlers:
            reprs = [repr(f.callback) for f in handler.filters]
            gated = any(
                "StateFilter" in r or r.startswith("<State")
                or "State" in r[:40] for r in reprs)
            assert gated, (
                f"{module_name}: معالج نصي بلا فلتر حالة — النص العشوائي "
                f"سيُبتلع دائماً: {reprs}")
