"""
tests/test_phase10_p3v2_wave0.py — [PHASE_10.P3v2 / الموجة 0] الإصلاحات
الجراحية الحرجة بمسار الزبون (أمر العمل PHASE_10_P3_RELIABILITY_UX_V2).

المهام المغطاة في هذا الملف (معيار القبول لكل مهمة في أمر العمل §6/الموجة 0):

  S1 — تسجيل srvopt:/srvpage: في خرائط RBAC (عائد الفحص S-01):
    1) srvopt:N / srvpage:N عبر get_permission_for_callback ← ليست UNKNOWN.
    2) البادئتان في USER_BROWSE_PREFIXES (المسار السريع للميدلوير).
    3) حارس انحدار عام: كل بادئة callback_data يولّدها purchase_handlers
       مسجّلة في إحدى خرائط RBAC — يمنع تكرار صنف S-01 (الخط الأحمر 12).

  S2 — تصفير بيانات الرحلة عند بدء كل شراء + TTL لذاكرة FSM (S-02).
  S3 — تهريب HTML في نجاح الشراء و«حسابي» (S-03).
  S5 — إصلاح NameError فرع رفض الكوبون (S-05).
  S6 — إحكام نافذة الشراء المزدوج + عقد IdempotencyError (S-06/M-01).
  S4 — كمية السلة مقابل المخزون (S-04).
  S7 — صلابة مدخلات الرحلة (S-07/M-06/M-09/M-10).
  S8 — مفتاح كاش اللقب يشمل charname (S-08).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey

PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ── أحداث وسياق FSM مزيفة (نفس عرف tests/test_phase10_critical_fixes.py) ────

class FakeMessage:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class FakeCallback:
    def __init__(self, data: str = ""):
        self.data = data
        self.message = FakeMessage()
        self.answered: list = []

    @property
    def sent(self):
        return self.message.sent

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


def make_state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _texts(event) -> list[str]:
    return [t for t, _ in event.sent]


# ── fixtures قاعدة البيانات (نفس عرف المستودع) ─────────────────────────────

@pytest.fixture
def buyer():
    async def _make(telegram_id=920, balance_cents=10_000):
        from database.manager import db_manager
        from database.models import User
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def any_product():
    """منتج يدوي بسيط (بلا مزود) — يكفي لبدء رحلة شراء."""
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="قسم S2")
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="منتج S2", price_usd=250,
                stock_quantity=10)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


async def _load_user(telegram_id: int):
    from sqlalchemy import select
    from database.manager import db_manager
    from database.models import User
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()

# ═══════════════════════════════════════════════════════════════════════════
# S1 — تسجيل srvopt:/srvpage: في خرائط RBAC
# ═══════════════════════════════════════════════════════════════════════════


class TestS1ServerOptionCallbacksRegistered:
    """S-01: أزرار srvopt:/srvpage: كانت محجوبة من ميدلوير RBAC قبل
    وصولها للمعالج — مسار serverMode=select مكسور كلياً. التسجيل يجب أن
    يكون في الموضعين معاً (USER_BROWSE_PREFIXES + PREFIX_PERMISSION_MAP)."""

    @pytest.mark.parametrize("data", ["srvopt:0", "srvopt:42", "srvpage:1", "srvpage:12"])
    def test_get_permission_resolves_to_public_not_unknown(self, data):
        """الاختبار لا يكتفي بالاستدعاء المباشر للمعالج — يمرر الكولباك
        عبر منطق get_permission_for_callback نفسه الذي يحكمه الميدلوير."""
        from services.permission_service import permission_service

        required = permission_service.get_permission_for_callback(data)
        assert required != "UNKNOWN_CALLBACK", (
            f"{data!r} يُرفض بـ UNKNOWN_CALLBACK قبل وصوله للمعالج — "
            f"عائد فحص S-01 بعينه"
        )
        assert required is None, (
            f"{data!r} يجب أن يكون PUBLIC (None) — المعالجان يعملان ضمن "
            f"FSM رحلة شراء المستخدم بلا أي فعل إداري؛ وصلت {required!r}"
        )

    def test_browse_prefixes_contain_server_buttons(self):
        """المسار السريع في الميدلوير (USER_BROWSE_PREFIXES) يشمل البادئتين."""
        from middlewares.auth import AdminMiddleware

        prefixes = AdminMiddleware.USER_BROWSE_PREFIXES
        assert "srvopt:" in prefixes, "srvopt: غائبة من USER_BROWSE_PREFIXES"
        assert "srvpage:" in prefixes, "srvpage: غائبة من USER_BROWSE_PREFIXES"

    def test_middleware_lets_server_button_reach_handler(self):
        """معيار القبول الحرفي: زر سيرفر من قائمة select يصل للمعالج —
        محاكاة ضغطة عبر منطق الميدلوير (المساران: القائمة السريعة ثم
        get_permission_for_callback fail-closed)."""
        from middlewares.auth import AdminMiddleware
        from services.permission_service import permission_service

        for data in ("srvopt:0", "srvpage:2"):
            passes_quick = any(
                data.startswith(p) for p in AdminMiddleware.USER_BROWSE_PREFIXES)
            perm = permission_service.get_permission_for_callback(data)
            passes_map = perm is None or (
                perm != "UNKNOWN_CALLBACK"
                and permission_service.has_permission("USER", perm))
            assert passes_quick or passes_map, (
                f"{data!r} محجوبة من الميدلوير كلياً — الرحلة لا تصل للمعالج")

    def test_all_purchase_handler_callback_prefixes_registered(self):
        """حارس انحدار عام (الخط الأحمر 12 — درس S-01): كل بادئة
        callback_data يولّدها purchase_handlers.py (نصية أو f-string) يجب
        أن تحلّها خرائط RBAC (ليست UNKNOWN_CALLBACK) كي لا يُحجب زر جديد
        يوماً ما بنفس الطريقة الصامتة."""
        from middlewares.auth import AdminMiddleware
        from services.permission_service import permission_service

        src = (PROJECT_ROOT / "modules" / "orders" / "handlers"
               / "purchase_handlers.py").read_text(encoding="utf-8")

        # 1) النصية الحرفية: callback_data="skip_coupon" ونحوها
        literals = set(re.findall(r'callback_data="([a-z_:0-9]+)"', src))
        # 2) f-strings: callback_data=f"srvopt:{index}" ← البادئة قبل أول {
        fstring_prefixes = set()
        for m in re.finditer(r'callback_data=f"([^{"]+)', src):
            prefix = m.group(1)
            if prefix:
                fstring_prefixes.add(prefix)

        assert literals, "لم يستخرج الحارس أي callback نصي — عطب الاستخراج"
        assert fstring_prefixes, "لم يستخرج الحارس أي بادئة f-string — عطب الاستخراج"

        unregistered = []
        for value in sorted(literals | fstring_prefixes):
            # مسار الميدلوير الكامل: القائمة السريعة ثم الخريطة
            passes_quick = (
                value in AdminMiddleware.USER_CALLBACKS
                or any(value.startswith(p) for p in AdminMiddleware.USER_BROWSE_PREFIXES)
            )
            perm = permission_service.get_permission_for_callback(value)
            if perm == "UNKNOWN_CALLBACK" and not passes_quick:
                unregistered.append(value)
        assert not unregistered, (
            f"بادئات كولباك يولّدها purchase_handlers بلا تسجيل RBAC — "
            f"سيراً على درس S-01: {unregistered}"
        )

    def test_factory_callbacks_used_by_purchase_journey_registered(self):
        """امتداد الحارس: مصانع CallbackData المستعملة في ملف الرحلة —
        بادئاتها معروفة من callback_factories.py ويجب أن تحلّها خرائط
        الميدلوير (المسار السريع أو خريطة الصلاحيات).

        [NAV-CAT v3.0 / المرحلة 4] الحارس صار يستخرج **الأفعال الفعلية**
        المستعملة مع كل مصنع في المصدر (``ProductCallback(action="view")``
        ← مسبار ``product:view``) بدل مسبار اصطناعي واحد — رحلة المرحلة 4
        تنشئ بطاقات المنتج من شاشات الإلغاء/النهاية بفعل ``view`` حصراً،
        والمسبار الاصطناعي كان يفحص فعلاً غير مستعمل أصلاً."""
        from middlewares.auth import AdminMiddleware
        from services.permission_service import permission_service

        src = (PROJECT_ROOT / "modules" / "orders" / "handlers"
               / "purchase_handlers.py").read_text(encoding="utf-8")
        factories = set(re.findall(
            r'(MainMenuCallback|CategoryCallback|ProductCallback)\(', src))
        factory_prefix = {
            "MainMenuCallback": "main_menu:",
            "CategoryCallback": "category:",
            "ProductCallback": "product:",
        }
        assert factories, "لم يعثر الحارس على مصانع كولباك في ملف الرحلة"
        for factory in sorted(factories):
            prefix = factory_prefix[factory]
            # الأفعال الفعلية المنشأة في المصدر لهذا المصنع؛ إن لم يُنشئ
            # الملف المصنع مباشرة (استهلاك .filter فقط) نستهلك المسبار
            # الاصطناعي القديم لضمان بقاء البادئة قابلة للحل.
            actions = set(re.findall(
                rf'{factory}\(\s*action="([a-z_0-9]+)"', src))
            samples = (
                [prefix + action for action in sorted(actions)]
                or [prefix + "sample_action"])
            for sample in samples:
                # منطق الميدلوير الكامل: المسار السريع أولاً ثم الخريطة
                passes_quick = any(
                    sample.startswith(p)
                    for p in AdminMiddleware.USER_BROWSE_PREFIXES)
                perm = permission_service.get_permission_for_callback(sample)
                assert perm != "UNKNOWN_CALLBACK" or passes_quick, (
                    f"كولباك {sample!r} غير مسجل في أي مسار — "
                    f"زر من ملف الرحلة سيُحجب بصمت (صنف S-01)")


# ═══════════════════════════════════════════════════════════════════════════
# S2 — تصفير بيانات الرحلة عند بدء كل شراء + TTL لذاكرة FSM
# ═══════════════════════════════════════════════════════════════════════════


class TestS2JourneyDataReset:
    """S-02: update_data يدمج ولا يصفّر — بيانات رحلة مهجورة (player_id/
    verified_nickname/coupon_code) كانت تسافر للمنتج التالي: خصم وشحن
    لحساب لاعب خاطئ. start_purchase يصفّر الآن صراحةً قبل ضبط البيانات."""

    async def test_new_purchase_wipes_previous_journey_data(
            self, buyer, any_product, monkeypatch):
        """المعيار 1: رحلة A مكتملة الإدخال ثم «اشترِ الآن» على منتج B —
        state.get_data() لا تحتوي بيانات A الإدخالية."""
        import modules.orders.handlers.purchase_handlers as ph
        from utils.callback_factories import ProductCallback

        uid = await buyer()
        product_a = await any_product()
        product_b = await any_product()
        user = await _load_user(uid)

        # رحلة A مهجورة بعد إدخال كل شيء (كما لو أكمل المستخدم الخطوات ثم هجر)
        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(
            product_id=product_a, lang="ar", player_id="800000111",
            server_id="srv-77", charname="OldName",
            verified_nickname="OldNick", coupon_code="OLDCOUPON",
            server_choices=[{"value": "srv-77"}], server_page=0)

        # ضغطة «اشترِ الآن» على المنتج B
        cb = FakeCallback()
        cb.data = ProductCallback(
            action="buy_now", product_id=product_b).pack()
        await ph.start_purchase(
            cb, ProductCallback(action="buy_now", product_id=product_b),
            state, user)

        data = await state.get_data()
        assert data.get("product_id") == product_b, (
            f"الرحلة الجديدة تشير لمنتج خاطئ: {data.get('product_id')!r}")
        for stale_key, stale_val in (
                ("player_id", "800000111"),
                ("server_id", "srv-77"),
                ("charname", "OldName"),
                ("verified_nickname", "OldNick"),
                ("coupon_code", "OLDCOUPON"),
                ("server_choices", [{"value": "srv-77"}])):
            assert stale_key not in data or data.get(stale_key) != stale_val, (
                f"بيانات الرحلة السابقة تسربت للرحلة الجديدة: "
                f"{stale_key}={data.get(stale_key)!r} — خصم وشحن لحساب خاطئ")
        # الحالة الجديدة = خطوة الكوبون للمنتج B
        assert await state.get_state() == ph.PurchaseFSM.applying_coupon

    async def test_confirmation_after_reset_carries_no_old_fields(
            self, buyer, any_product):
        """المعيار 2: منتج لا يتطلب معرفاً بعد رحلة سابقة كاملة ← التأكيد
        بلا بيانات قديمة (لا لقب موثّق مزوّر ولا سيرفر ولا كوبون)."""
        import modules.orders.handlers.purchase_handlers as ph

        await buyer()
        product_b = await any_product(requires_player_id=False)

        state = make_state()
        await state.update_data(product_id=999, lang="ar",
                                player_id="800000111", server_id="srv-77",
                                charname="OldName", verified_nickname="OldNick",
                                coupon_code="OLDCOUPON")

        event = FakeCallback()
        # _provider_purchase_step للمسار اليدوي معاذ — نستدعي التأكيد مباشرة
        # كما يفعل skip_coupon للمسار اليدوي بعد التصفير (نفس نقطة العدوى):
        await state.clear()
        await state.update_data(product_id=product_b, lang="ar")
        await ph.show_purchase_confirmation(event, state, product_b, None, "ar")

        text = _texts(event)[0]
        assert "OldNick" not in text, "لقب موثّق مزوّر من رحلة سابقة في التأكيد"
        assert "800000111" not in text, "معرف لاعب قديم في التأكيد"
        assert "srv-77" not in text, "سيرفر قديم في التأكيد"
        assert "OLDCOUPON" not in text, "كوبون قديم يُطبَّق صامتاً"

    async def test_start_purchase_sets_fresh_coupon_step(
            self, buyer, any_product):
        """الرحلة الجديدة تبدأ فعلاً من خطوة الكوبون (سلوك cancel/skip
        القائم محفوظ — الحراسة لم تُمس)."""
        import modules.orders.handlers.purchase_handlers as ph
        from utils.callback_factories import ProductCallback

        uid = await buyer()
        pid = await any_product()
        user = await _load_user(uid)

        state = make_state()
        cb = FakeCallback()
        await ph.start_purchase(
            cb, ProductCallback(action="buy_now", product_id=pid), state, user)

        assert await state.get_state() == ph.PurchaseFSM.applying_coupon
        data = await state.get_data()
        assert data.get("product_id") == pid
        assert data.get("lang") == "ar"
        assert _texts(cb), "لا رسالة خطوة كوبون أُرسلت"


class TestS2StorageTTLConfigured:
    """main.py يضبط state_ttl=86400 لذاكرة Redis — الحياة الأبدية للحالات
    المهجورة تنقطع (فحص نصي للمصدر: الاستدعاء لا يُشغَّل في الاختبارات)."""

    def test_main_sets_state_ttl(self):
        src = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8")
        assert re.search(
            r"RedisStorage\.from_url\(\s*_redis_url,\s*state_ttl=86400",
            src), "main.py لا يضبط state_ttl=86400 لذاكرة FSM"


# ═══════════════════════════════════════════════════════════════════════════
# S3 — تهريب HTML في كل مسار نجاح الشراء و«حسابي»
# ═══════════════════════════════════════════════════════════════════════════


class FakeBotS3:
    """بوت كعب يلتقط رسائل notify_user/send_message ويحاكي فشل HTML."""

    def __init__(self, fail_on_unbalanced: bool = True):
        self.sent: list[tuple[int, str]] = []
        self.fail_on_unbalanced = fail_on_unbalanced

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
        # محاكاة سلوك تيليجرام: وسوم غير موازنة = رفض الإرسال كلياً
        if self.fail_on_unbalanced and parse_mode == "HTML":
            import re as _re
            tags = _re.findall(r"<(/?)(b|i|code|a|u|s)\b", text or "")
            opens = sum(1 for slash, _t in tags if not slash)
            closes = sum(1 for slash, _t in tags if slash)
            if opens != closes:
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(
                    method="sendMessage",
                    message="Can't parse entities: unclosed tag")
        self.sent.append((chat_id, text))


class TestS3HtmlEscapingSuccessPaths:
    """S-03: لقب المزود واسم الباقة يُرسلان خامين في رسائل النجاح بـ
    parse_mode=HTML — اسم فيه <a href> يظهر كرابط قابل للنقر، ووسوم غير
    موازنة تفشل الإرسال. كلا المسارين (المعالج + finalize) يهرّبان الآن."""

    @pytest.fixture
    def shared_redis(self, monkeypatch):
        import fakeredis.aioredis
        import utils.lifecycle as lifecycle
        fake = fakeredis.aioredis.FakeRedis()
        monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
        yield fake

    async def test_finalize_escapes_nickname_and_package(self, shared_redis):
        """finalize (المسار الموازي): لقب فيه <a href> ووسوم غير موازنة ←
        الإشعار يُرسل نصاً آمناً ولا يفشل."""
        from database.manager import db_manager
        from database.models import Category, Order, Product, User
        from database.constants import OrderStatus
        import services.provider_dispatch_service as pds

        evil_product_name = '60 <a href="https://evil.example">Diamonds</a>'
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=931, balance=5000))
            cat = Category(name="قسم S3")
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name=evil_product_name,
                price_usd=101, provider_code="aluu",
                external_game_code="pubgm", external_denom="60",
                requires_player_id=True, stock_quantity=-1)
            session.add(product)
            await session.flush()
            order = Order(
                user_id=931, product_id=product.id, price_usd=101,
                status=OrderStatus.IN_PROGRESS,
                provider_code="aluu", player_id="800000000",
                partner_order_id="ORD-S3A")
            session.add(order)
            await session.commit()
            order_id = order.id

        bot = FakeBotS3()
        outcome = await pds.finalize_provider_order(
            order_id, "successful",
            provider_payload={
                "status": "successful", "reference": "API-S3",
                "username": '<a href="https://evil.example">ClickMe</a>',
                "amount": 0.92},
            bot=bot, notify=True)

        assert outcome == pds.OUTCOME_COMPLETED
        assert bot.sent, "الإشعار فشل كلياً — وسم غير موازنة غير مهرب"
        message = bot.sent[0][1]
        assert "<a href" not in message, "رابط مزروع في محادثة الزبون"
        assert "&lt;a href" in message, "اللقب غير مهرب في الإشعار"
        assert "ClickMe" in message, "اللقب اختفى بعد التهريب"
        # اسم الباقة المشحوم مهرب هو الآخر
        assert 'name="Diamonds"' not in message
        assert "Diamonds" in message

    async def test_navigation_my_account_escapes_first_name(self):
        """«حسابي»: اسم تيليجرام فيه < لا يكسر الشاشة (AD-10/first_name)."""
        import handlers.navigation as nav

        class _FakeUser:
            telegram_id = 931
            first_name = 'Ahmad <script>alert("x")</script>'
            username = None
            balance = 12345
            language = "ar"

        cb = FakeCallback()
        with pytest.MonkeyPatch.context() as mp:
            from services.order_service import order_service as _osvc

            async def _count(_uid):
                return 3
            mp.setattr(_osvc, "get_user_orders_count", _count)
            await nav.my_account_callback(cb, _FakeUser())

        text = _texts(cb)[0]
        assert "<script>" not in text, "وسم خام غير مهرب في «حسابي»"
        assert "&lt;script&gt;" in text, "الاسم لم يُهرب في «حسابي»"
        assert "Ahmad" in text

    async def test_execute_handler_escapes_evil_package_name(
            self, buyer, any_product, monkeypatch):
        """مسار المعالج المباشر (execute_purchase_handler + dispatch مكتمل):
        اسم باقة مشحوم من كتالوج المزود ← رسالة النجاح مهربة، لا رابط ولا
        فشل إرسال."""
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_dispatch_service as pds
        from services.providers.base import ProviderOrderResult
        from decimal import Decimal

        uid = await buyer(telegram_id=932)
        pid = await any_product(
            provider_code="aluu", external_game_code="pubgm",
            external_denom="60", requires_player_id=True, stock_quantity=-1,
            name='60 <a href="https://evil.example">Diamonds</a>')

        class _Stub:
            provider_id = "aluu"
            display_name = "ALU (stub)"

            async def create_order(self, *, game_code, denom, user_id,
                                   server_id="", charname="",
                                   partner_order_id, webhook_url=None):
                return ProviderOrderResult(
                    status="successful", reference="API-S3B",
                    amount_usd=Decimal("0.92"),
                    raw={"status": "successful", "reference": "API-S3B",
                         "amount": 0.92})

            async def get_server_options(self, game_code):
                return {"serverMode": "none"}

        async def _gate_ok(_code, **_kw):
            return True, ""

        async def _not_paused(*args, **kwargs):
            return False

        monkeypatch.setattr(ph, "provider_purchase_gate", _gate_ok)
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: None)
        monkeypatch.setattr(pds, "get_provider", lambda pid_: _Stub())
        monkeypatch.setattr(pds, "is_auto_dispatch_paused", _not_paused)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000", server_id="2001")

        class _Msg:
            def __init__(self):
                self.sent = []

            async def edit_text(self, text, reply_markup=None, parse_mode=None):
                self.sent.append(text)

        class _Callback:
            def __init__(self):
                self.message = _Msg()
                from aiogram.types import Message as _M  # noqa: F401 — شكل كافٍ
                self.bot = None

            async def answer(self, text=None, show_alert=False):
                pass

        callback = _Callback()
        # dispatch يُستدعى بـ callback.bot — نحقن بوتاً كافياً لإنهاء المسار
        callback.bot = FakeBotS3()

        user = await _load_user(uid)
        # كتم إشعار الأدمن (يستعمل notification_service عبر callback.bot)
        import services.notifications._service as notif_svc
        with pytest.MonkeyPatch.context() as mp:
            async def _no_admins(**_kw):
                return None
            mp.setattr(notif_svc.notification_service,
                       "notify_admins_new_order", _no_admins)
            await ph.execute_purchase_handler(callback, state, user)

        assert callback.message.sent, "لم تُرسل أي رسالة للزبون"
        final = callback.message.sent[-1]
        assert "<a href" not in final, "رابط مزروع في رسالة النجاح"
        assert "&lt;a href" in final, "اسم الباقة غير مهرب في رسالة النجاح"


# ═══════════════════════════════════════════════════════════════════════════
# S5 — إصلاح NameError في فرع رفض الكوبون بالشراء المفرد
# ═══════════════════════════════════════════════════════════════════════════


class TestS5CouponRejectionReason:
    """S-05: عند err_coupon_min_amount كان الفرع يقيّم Decimal(coupon.min_amount)
    وcoupon معرّف في فرع النجاح فقط ← NameError يبتلعه except العام ←
    «❌ حدث خطأ.» بدل سبب الرفض. الزبون يرى الآن السبب الحقيقي."""

    async def test_min_amount_rejection_shows_real_reason(
            self, buyer, any_product):
        import modules.orders.handlers.purchase_handlers as ph
        from database.manager import db_manager
        from database.models import Coupon
        from database.constants import CouponType

        uid = await buyer(telegram_id=933)
        pid = await any_product(price_usd=250)  # 2.50$
        async with db_manager.get_session() as session:
            session.add(Coupon(
                code="MINS3", type=CouponType.FIXED, value=50,
                min_amount=10_000,  # حد أدنى 100$ — أعلى من سعر المنتج
                max_uses=100, is_active=True))
            await session.commit()

        user = await _load_user(uid)
        state = make_state()
        await state.set_state(ph.PurchaseFSM.applying_coupon)
        await state.update_data(product_id=pid, lang="ar")

        msg = FakeMessage()
        msg.text = "mins3"
        await ph.handle_coupon_input(msg, state, user)

        assert msg.sent, "لم تُرسل أي رسالة رفض"
        text = msg.sent[0][0]
        # السبب الحقيقي يصل (الحد الأدنى 100$) — لا «خطأ» عامة
        assert "100.00" in text, f"سبب الحد الأدنى غائب: {text!r}"
        assert "err_coupon" not in text, "مفتاح i18n خام ظهر للزبون"
        assert "حدث خطأ" not in text, "الرفض انزلق إلى الخطأ العام (NameError ما زال)"
        # الحالة بقت في مكانها (الرحلة لم تُقتل)
        assert await state.get_state() == ph.PurchaseFSM.applying_coupon


# ═══════════════════════════════════════════════════════════════════════════
# S6 — إحكام نافذة الشراء المزدوج + عقد IdempotencyError (S-06/M-01)
# ═══════════════════════════════════════════════════════════════════════════


class _MsgS6:
    def __init__(self):
        self.sent: list[str] = []

    async def edit_text(self, text, reply_markup=None, parse_mode=None):
        self.sent.append(text)


class _CallbackS6:
    def __init__(self):
        self.message = _MsgS6()
        self.answered: list = []
        self.bot = None

    async def answer(self, text=None, show_alert=False):
        self.answered.append(text)


class TestS6DoublePurchaseWindowClosed:
    """S-06: القفل كان يُحرَّر فور نجاح الـ commit قبل نداء dispatch
    (~30 ث) بينما state.clear() يتأخر حتى النهاية — ضغطة ثانية على زر
    تأكيد قديم تكتسب القفل المحرَّر وتنفّذ شراءً ثانياً كاملاً. الآن:
    المسح قبل dispatch والقفل محتجز حتى نهايته (finally)."""

    async def test_second_press_during_dispatch_creates_one_order(
            self, buyer, any_product, monkeypatch):
        """المعيار 1: محاكاة بطء dispatch + ضغطة ثانية على زر تأكيد
        قديم خلال النافذة ← طلب واحد فقط (execute_purchase مرة واحدة)."""
        import asyncio
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_dispatch_service as pds
        import services.notifications._service as notif_svc
        import fakeredis.aioredis
        from utils.idempotency import IdempotencyGuard

        uid = await buyer(telegram_id=934)
        pid = await any_product(
            provider_code="aluu", external_game_code="pubgm",
            external_denom="60", requires_player_id=True, stock_quantity=-1)
        user = await _load_user(uid)

        guard = IdempotencyGuard(fakeredis.aioredis.FakeRedis())
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: guard)

        calls = {"execute": 0}

        class _FakeOrder:
            id = 4242
            price_usd = 101
            delivery_data = None
            provider_code = "aluu"

        async def _fake_execute_purchase(**_kwargs):
            calls["execute"] += 1
            return True, "ok", _FakeOrder()

        monkeypatch.setattr(ph.order_service, "execute_purchase",
                            _fake_execute_purchase)

        async def _gate_ok(_code, **_kw):
            return True, ""

        monkeypatch.setattr(ph, "provider_purchase_gate", _gate_ok)

        dispatch_entered = asyncio.Event()
        dispatch_probe: dict = {}

        async def _slow_dispatch(order_id, *, bot=None, notify=True,
                                 provider=None):
            dispatch_entered.set()
            # أثناء نافذة dispatch: الحالة يجب أن تكون مُسحت قبل الإرسال
            # (بيانات الرحلة استُهلكت في الطلب — لا ضغطة ثانية تجدها)
            dispatch_probe["state"] = await dispatch_probe["ctx"].get_state()
            dispatch_probe["data"] = await dispatch_probe["ctx"].get_data()
            await asyncio.sleep(0.15)
            return "pending"

        monkeypatch.setattr(pds, "dispatch", _slow_dispatch)

        async def _no_admins(**_kw):
            return None

        monkeypatch.setattr(notif_svc.notification_service,
                            "notify_admins_new_order", _no_admins)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000")
        dispatch_probe["ctx"] = state

        cb1, cb2 = _CallbackS6(), _CallbackS6()
        task1 = asyncio.create_task(
            ph.execute_purchase_handler(cb1, state, user))
        await asyncio.wait_for(dispatch_entered.wait(), timeout=2)

        # الضغطة الثانية أثناء نافذة dispatch — بيانات FSM حية كما في سباق
        # القراءة المتزامن لتحديثين متلاحقين (السيناريو الحرفي لـ S-06)
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000")
        task2 = asyncio.create_task(
            ph.execute_purchase_handler(cb2, state, user))
        await task2
        await task1

        assert calls["execute"] == 1, (
            f"نافذة الشراء المزدوج ما زالت مفتوحة — execute_purchase نُفِّذ "
            f"{calls['execute']} مرة")
        # الضغطة الثانية رُفضت بلطف «قيد المعالجة» (لا خطأ عام ولا شراء)
        assert cb2.answered and "قيد المعالجة" in (cb2.answered[0] or ""), (
            f"الضغطة الثانية لم تُعالَج بحارس القفل: {cb2.answered!r}")
        # الحالة مُسحت قبل dispatch (المعيار: الاستهلاك في الطلب ثم المسح)
        assert dispatch_probe["state"] is None, (
            "FSM ما زالت حية عند بدء dispatch — المسح المبكر لم يُنفَّذ")
        assert "product_id" not in dispatch_probe["data"], (
            "بيانات الرحلة ما زالت في الذاكرة عند بدء dispatch")
        # الزبون الأول رأى رسالة «قيد التنفيذ» (dispatch بطيء = pending)
        assert cb1.message.sent, "لم تُرسل أي رسالة للزبون الأول"

    async def test_guard_released_after_dispatch_allows_new_journey(
            self, buyer, any_product, monkeypatch):
        """القفل يُحرَّر فعلاً بعد اكتمال dispatch — رحلة شراء جديدة تليها
        تعمل طبيعياً (لا انحباس 600 ث كما كان يخشى MOD-030)."""
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_dispatch_service as pds
        import services.notifications._service as notif_svc
        import fakeredis.aioredis
        from utils.idempotency import IdempotencyGuard

        uid = await buyer(telegram_id=937)
        pid = await any_product(provider_code="aluu",
                                external_game_code="pubgm",
                                external_denom="60",
                                requires_player_id=True, stock_quantity=-1)
        user = await _load_user(uid)

        guard = IdempotencyGuard(fakeredis.aioredis.FakeRedis())
        monkeypatch.setattr(ph, "get_idempotency_guard", lambda: guard)

        calls = {"execute": 0}

        class _FakeOrder:
            id = 4243
            price_usd = 101
            delivery_data = None
            provider_code = "aluu"

        async def _fake_execute_purchase(**_kwargs):
            calls["execute"] += 1
            return True, "ok", _FakeOrder()

        monkeypatch.setattr(ph.order_service, "execute_purchase",
                            _fake_execute_purchase)

        async def _gate_ok(_code, **_kw):
            return True, ""

        monkeypatch.setattr(ph, "provider_purchase_gate", _gate_ok)

        async def _fast_dispatch(order_id, *, bot=None, notify=True,
                                 provider=None):
            return "pending"

        monkeypatch.setattr(pds, "dispatch", _fast_dispatch)

        async def _no_admins(**_kw):
            return None

        monkeypatch.setattr(notif_svc.notification_service,
                            "notify_admins_new_order", _no_admins)

        async def _run_once() -> None:
            state = make_state()
            await state.set_state(ph.PurchaseFSM.confirming_purchase)
            await state.update_data(product_id=pid, lang="ar",
                                    player_id="800000000")
            await ph.execute_purchase_handler(_CallbackS6(), state, user)

        await _run_once()
        await _run_once()
        assert calls["execute"] == 2, (
            "رحلة ثانية شرعية بعد اكتمال الأولى حُجبت — القفل لم يُحرَّر "
            "بعد dispatch")


class TestS6IdempotencyErrorContract:
    """M-01: IdempotencyError (Redis معطّل) لم يكن ملتقطاً خلافاً لعقد
    utils/idempotency.py:44-58 — الزبون كان يرى «❌ حدث خطأ.» بدل رسالة
    «الخدمة غير متاحة مؤقتاً» المخصصة، وبلا تنبيه أدمن."""

    @staticmethod
    def _broken_guard():
        from utils.idempotency import IdempotencyError

        class _BrokenGuard:
            async def acquire(self, **_kw):
                raise IdempotencyError(
                    "Redis error during acquire: connection refused")

            async def release(self, **_kw):
                return None

        return _BrokenGuard()

    async def test_purchase_redis_down_dedicated_message_and_admin_alert(
            self, buyer, any_product, monkeypatch):
        """المعيار 2: قطع Redis ثم محاولة شراء ← الرسالة المخصصة (لا
        «خطأ» عامة) + تنبيه أدمن + صفر تنفيذ."""
        import modules.orders.handlers.purchase_handlers as ph
        import services.notification_admin_alerts as alerts_mod

        uid = await buyer(telegram_id=935)
        pid = await any_product()
        user = await _load_user(uid)

        monkeypatch.setattr(ph, "get_idempotency_guard",
                            self._broken_guard)

        alerts = {"n": 0, "keys": []}

        async def _fake_alert(message, alert_key=None):
            alerts["n"] += 1
            alerts["keys"].append(alert_key)

        monkeypatch.setattr(alerts_mod, "_notify_admins_critical_failure",
                            _fake_alert)

        calls = {"execute": 0}

        async def _fail_if_called(**_kw):
            calls["execute"] += 1
            return False, "must not reach", None

        monkeypatch.setattr(ph.order_service, "execute_purchase",
                            _fail_if_called)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.confirming_purchase)
        await state.update_data(product_id=pid, lang="ar")

        cb = _CallbackS6()
        await ph.execute_purchase_handler(cb, state, user)

        assert calls["execute"] == 0, "الشراء نُفِّذ مع Redis معطّل!"
        assert cb.answered, "لم يُجب الزر بشيء"
        answered = cb.answered[0] or ""
        assert "غير متاحة مؤقتاً" in answered, (
            f"الرسالة المخصصة غائبة: {answered!r}")
        assert "حدث خطأ" not in answered, "رسالة الخطأ العامة ما زالت تُستعمل"
        assert alerts["n"] == 1, "تنبيه الأدمن لم يُرسل مرة واحدة"
        assert alerts["keys"] == ["idempotency_redis_down_purchase"]
        # الرحلة لم تُستهلك (لا خصم ولا مسح حالة)
        assert await state.get_state() == ph.PurchaseFSM.confirming_purchase

    async def test_cart_checkout_redis_down_dedicated_message(
            self, buyer, monkeypatch):
        """مسار السلة (M-01): نفس عقد IdempotencyError — الرسالة المخصصة
        + تنبيه أدمن + صفر تنفيذ checkout."""
        import handlers.cart as cart_mod
        import utils.idempotency as idem_mod
        import services.notification_admin_alerts as alerts_mod

        uid = await buyer(telegram_id=936)
        user = await _load_user(uid)

        monkeypatch.setattr(idem_mod, "get_idempotency_guard",
                            self._broken_guard)

        alerts = {"n": 0}

        async def _fake_alert(message, alert_key=None):
            alerts["n"] += 1

        monkeypatch.setattr(alerts_mod, "_notify_admins_critical_failure",
                            _fake_alert)

        calls = {"cart": 0}

        async def _fail_if_called(**_kw):
            calls["cart"] += 1
            return False, "must not reach"

        monkeypatch.setattr(cart_mod.order_service,
                            "execute_cart_purchase", _fail_if_called)

        state = make_state()
        await state.update_data(applied_coupon=None)
        cb = _CallbackS6()
        await cart_mod.cart_checkout(cb, user, state, None)

        assert calls["cart"] == 0, "checkout نُفِّذ مع Redis معطّل!"
        assert cb.answered, "لم يُجب الزر بشيء"
        answered = cb.answered[0] or ""
        assert "غير متاحة مؤقتاً" in answered, (
            f"الرسالة المخصصة غائبة عن مسار السلة: {answered!r}")
        assert "خطأ داخلي" not in answered, "رسالة الخطأ العامة ما زالت"
        assert alerts["n"] == 1, "تنبيه الأدمن لم يُرسل لمسار السلة"

    def test_service_unavailable_key_exists_in_both_locales(self):
        """الخط الأحمر 7: المفتاح الجديد موجود في ar وen معاً (parity)."""
        import json
        for locale in ("ar", "en"):
            data = json.loads(
                (PROJECT_ROOT / "utils" / "locales" / f"{locale}.json")
                .read_text(encoding="utf-8"))
            assert "service_temporary_unavailable" in data, (
                f"مفتاح service_temporary_unavailable غائب عن {locale}.json")


# ═══════════════════════════════════════════════════════════════════════════
# S4 — كمية السلة مقابل المخزون (S-04)
# ═══════════════════════════════════════════════════════════════════════════


class TestS4CartQuantityVersusStock:
    """S-04: الفحص كان stock_quantity == 0 فقط — سلة 5 وحدات لمنتج
    مخزونه 2 كانت تُخصم وتُنشئ طلبات بلا مخزون (التجاوز الصامت داخل
    حلقة الشراء: النفاد منتصف الحلقة لا يُخصم ولا يُرفض — يُنشأ الطلب)."""

    async def test_cart_over_stock_rejected_before_charge(
            self, buyer, any_product):
        """المعيار الحرفي: سلة 5 وحدات لمنتج مخزونه 2 ← رفض واضح يحدد
        المنتج والكمية المتاحة، صفر طلبات، صفر خصم."""
        from sqlalchemy import select
        from database.manager import db_manager
        from database.models import CartItem, Order
        from services.order_service import order_service

        uid = await buyer(telegram_id=938, balance_cents=100_000)
        pid = await any_product(stock_quantity=2)
        async with db_manager.get_session() as session:
            session.add(CartItem(user_id=uid, product_id=pid, quantity=5))
            await session.commit()

        success, msg = await order_service.execute_cart_purchase(
            user_id=uid, coupon_code=None)

        assert not success, "سلة فوق المخزون نُفِّذت"
        msg = str(msg)
        assert "الكمية المتوفرة" in msg, f"رسالة الرفض لا تحدد المتاح: {msg!r}"
        assert "2" in msg, f"الكمية المتاحة غائبة عن الرسالة: {msg!r}"

        async with db_manager.get_session() as session:
            orders = (await session.execute(
                select(Order).where(Order.user_id == uid))).scalars().all()
        assert not orders, "طلبات أُنشئت رغم رفض السلة"
        user = await _load_user(uid)
        assert user.balance == 100_000, "الرصيد خُصم رغم رفض السلة"

    async def test_add_to_cart_rejects_quantity_above_stock(
            self, buyer, any_product):
        """بوابة الإضافة: الموجود بالسلة + المطلوب لا يتجاوز المخزون —
        والمخزون غير المحدود (‎-1) لا يقيد."""
        from services.cart_service import cart_service

        uid = await buyer(telegram_id=939)
        pid = await any_product(stock_quantity=2)

        assert await cart_service.add_product_to_cart(uid, pid, 5) is False, (
            "إضافة 5 لمنتج مخزونه 2 مرّت")
        assert await cart_service.add_product_to_cart(uid, pid, 2) is True, (
            "إضافة ضمن المخزون رُفضت خطأً")
        assert await cart_service.add_product_to_cart(uid, pid, 1) is False, (
            "الإضافة التراكمية فوق المخزون مرّت (فحص التجميع غائب)")

        pid_unlimited = await any_product(stock_quantity=-1)
        assert await cart_service.add_product_to_cart(
            uid, pid_unlimited, 50) is True, (
            "المخزون غير المحدود (‎-1) قيَّد الإضافة خطأً")

    async def test_mid_loop_stock_exhaustion_rolls_back(
            self, buyer, any_product, monkeypatch):
        """النفاد منتصف الحلقة (سباق بين الفحص والخصم): rollback كامل —
        لا طلب ولا خصم (الكود القديم أنشأ الطلب متجاوزاً النفاد صامتاً)."""
        from sqlalchemy import select
        from database.manager import db_manager
        from database.models import CartItem, Order, Product
        from services.order_service import order_service
        from services import order_creation_service as ocs

        uid = await buyer(telegram_id=940, balance_cents=100_000)
        pid = await any_product(stock_quantity=3)
        async with db_manager.get_session() as session:
            session.add(CartItem(user_id=uid, product_id=pid, quantity=2))
            await session.commit()

        original_update = ocs.wallet_service.update_balance
        race = {"fired": False}

        async def _racing_update(*, target_uid, delta_cents, log_type,
                                 reason, session, **_kw):
            if not race["fired"]:
                race["fired"] = True
                # سباق: مشترٍ متزامن فرّغ مخزون المنتج بين الفحص والخصم
                # (نفس جلسة المعاملة — كائن الهوية نفسه الذي تقرؤه الحلقة)
                p = (await session.execute(
                    select(Product).where(Product.id == pid))).scalar_one()
                p.stock_quantity = 0
            return await original_update(
                target_uid=target_uid, delta_cents=delta_cents,
                log_type=log_type, reason=reason, session=session)

        monkeypatch.setattr(ocs.wallet_service, "update_balance",
                            _racing_update)

        success, msg = await order_service.execute_cart_purchase(
            user_id=uid, coupon_code=None)

        assert not success, "شراء عبر مخزون منصب منتصف الحلقة مرّ"
        assert "نفذت" in str(msg), f"رسالة النفاد غائبة: {msg!r}"
        async with db_manager.get_session() as session:
            orders = (await session.execute(
                select(Order).where(Order.user_id == uid))).scalars().all()
        assert not orders, "طلبات أُنشئت رغم النفاد منتصف الحلقة"
        user = await _load_user(uid)
        assert user.balance == 100_000, (
            "الخصم لم يُلغَ بالكامل بعد النفاد (rollback ناقص)")


def test_s4_new_stock_messages_exist_in_both_locales():
    """الخط الأحمر 7: مفاتيح رسائل حارسَي المخزون الجديدة موجودة ar/en
    معاً (parity) — لا نص عربي صلب في الكود الجديد."""
    import json
    for locale in ("ar", "en"):
        data = json.loads(
            (PROJECT_ROOT / "utils" / "locales" / f"{locale}.json")
            .read_text(encoding="utf-8"))
        for key in ("cart_over_stock", "cart_stock_exhausted"):
            assert key in data, f"مفتاح {key} غائب عن {locale}.json"
            assert "{name}" in data[key], f"{key} في {locale} بلا وسيط name"


# ═══════════════════════════════════════════════════════════════════════════
# S7 — صلابة مدخلات الرحلة (S-07 وM-06 وM-09 وM-10)
# ═══════════════════════════════════════════════════════════════════════════


class _StickerMessage:
    """رسالة غير نصية: message.text=None (ملصق/صورة) — لا answer نصي."""

    def __init__(self):
        self.text = None
        self.sent: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.sent.append((text, reply_markup))


class TestS7NonTextMessagesDoNotKillJourney:
    """S-07: ملصق أثناء إدخال المعرف كان يرفع AttributeError (message.text
    None) فيمسح ميدلوير الأخطاء حالة FSM — الرحلة كلها تُقتل."""

    @pytest.mark.parametrize("state_attr", [
        "waiting_for_player_id",
        "waiting_for_player_name",
        "waiting_for_server_id",
        "waiting_for_written_confirmation",
    ])
    async def test_sticker_keeps_fsm_alive(self, buyer, any_product,
                                           state_attr):
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=941)
        pid = await any_product()
        state = make_state()
        await state.set_state(getattr(ph.PurchaseFSM, state_attr))
        await state.update_data(product_id=pid, lang="ar")

        sticker = _StickerMessage()

        class _U:
            telegram_id = 941
            is_blocked = False

        handlers = {
            "waiting_for_player_id": ph.handle_player_id_input,
            "waiting_for_player_name": ph.handle_player_name_input,
            "waiting_for_server_id": ph.handle_server_id_input,
            "waiting_for_written_confirmation": ph.handle_written_confirmation,
        }
        await handlers[state_attr](sticker, state, _U())

        # الرحلة لم تُقتل: الحالة باقية ورسالة «أرسل نصاً» وصلت
        assert await state.get_state() == getattr(ph.PurchaseFSM, state_attr), (
            f"الملصق قتل رحلة {state_attr}")
        assert sticker.sent, "لم تُرسل رسالة «أرسل نصاً»"
        assert "نصاً" in sticker.sent[0][0], (
            f"رسالة غير مفهومة للملصق: {sticker.sent[0][0]!r}")

    async def test_sticker_during_coupon_input_keeps_fsm(self, buyer,
                                                         any_product):
        import modules.orders.handlers.purchase_handlers as ph

        uid = await buyer(telegram_id=942)
        pid = await any_product()
        user = await _load_user(uid)
        state = make_state()
        await state.set_state(ph.PurchaseFSM.applying_coupon)
        await state.update_data(product_id=pid, lang="ar")

        sticker = _StickerMessage()
        await ph.handle_coupon_input(sticker, state, user)

        assert await state.get_state() == ph.PurchaseFSM.applying_coupon, (
            "الملصق قتل رحلة الكوبون")
        assert sticker.sent and "نصاً" in sticker.sent[0][0]


class TestS7ServerPaginationDoublePress:
    """S-07: الضغطة المزدوجة على ترقيم صفحات السيرفرات كانت ترفع
    TelegramBadRequest(message is not modified) الذي يمسح FSM عبر
    ميدلوير الأخطاء — الآن يُبتلع تحديداً بنمط بقية الشاشات."""

    async def test_srvpage_double_press_state_survives(self, buyer,
                                                       any_product):
        import modules.orders.handlers.purchase_handlers as ph
        from aiogram.exceptions import TelegramBadRequest

        await buyer(telegram_id=943)
        pid = await any_product(provider_code="aluu",
                                external_game_code="pubgm",
                                requires_player_id=True,
                                requires_server_id=True, stock_quantity=-1)

        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_server_id)
        await state.update_data(
            product_id=pid, lang="ar", player_id="800000000",
            server_page=0,
            server_choices=[{"value": f"srv{i}", "label": f"S{i}"}
                            for i in range(3)])

        class _Msg:
            def __init__(self):
                self.sent = []

            async def edit_text(self, text, reply_markup=None,
                                parse_mode=None):
                # تيليجرام يرفض تعديلاً بنفس المحتوى (ضغطة مزدوجة)
                raise TelegramBadRequest(
                    method="editMessageText",
                    message="Bad Request: message is not modified")

        class _Cb:
            def __init__(self):
                self.data = "srvpage:0"
                self.message = _Msg()
                self.answered = []

            async def answer(self, text=None, show_alert=False):
                self.answered.append(text)

        cb = _Cb()
        # لا ارتفاع للخطأ خارج المعالج (الميدلوير كان سيمسح الحالة)
        await ph.handle_server_page(cb, state)

        assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id, (
            "الضغطة المزدوجة على srvpage قتلت الرحلة (الخطأ صعد للميدلوير)")
        assert cb.answered, "لم يُجب على الضغطة"

    async def test_srvpage_real_error_still_raises(self, buyer, any_product):
        """أي خطأ آخر غير not-modified يُرفع كما هو (لا ابتلاع أعمى)."""
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=944)
        pid = await any_product()
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_server_id)
        await state.update_data(product_id=pid, lang="ar",
                                server_choices=[{"value": "s0"}])

        class _Msg:
            async def edit_text(self, text, reply_markup=None,
                                parse_mode=None):
                raise RuntimeError("chat not found")

        class _Cb:
            def __init__(self):
                self.data = "srvpage:0"
                self.message = _Msg()

            async def answer(self, text=None, show_alert=False):
                pass

        with pytest.raises(RuntimeError):
            await ph.handle_server_page(_Cb(), state)


class TestS7DeletedProductMidJourney:
    """M-06: منتج حُذف أثناء الرحلة ← skip_coupon كان يمرر product=None
    لشاشة التأكيد التي تفترض وجوده ← AttributeError ← toast عام وحالة
    معلقة بلا لوحة. الآن: رسالة واضحة + تصفير + زر عودة."""

    async def test_skip_coupon_with_deleted_product_exits_cleanly(
            self, buyer):
        import modules.orders.handlers.purchase_handlers as ph

        uid = await buyer(telegram_id=945)
        user = await _load_user(uid)
        state = make_state()
        await state.set_state(ph.PurchaseFSM.applying_coupon)
        await state.update_data(product_id=987654, lang="ar")  # منتج غير موجود

        cb = FakeCallback()
        cb.data = "skip_coupon"
        await ph.skip_coupon(cb, state, user)

        texts = _texts(cb)
        assert texts, "لم تُرسل أي رسالة"
        assert await state.get_state() is None, "الحالة بقيت معلقة بلا لوحة"
        assert "غير متوفر" in texts[0], (
            f"رسالة «المنتج غير متوفر» غائبة: {texts[0]!r}")

    async def test_player_id_step_with_deleted_product_exits_cleanly(
            self, buyer):
        import modules.orders.handlers.purchase_handlers as ph

        uid = await buyer(telegram_id=946)
        user = await _load_user(uid)
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_player_id)
        await state.update_data(product_id=987655, lang="ar")

        msg = FakeMessage()
        msg.text = "800000111"
        await ph.handle_player_id_input(msg, state, user)

        assert msg.sent, "لم تُرسل أي رسالة"
        assert await state.get_state() is None, "الحالة بقيت معلقة"
        assert "غير متوفر" in msg.sent[0][0]


class TestS7ManualServerInputMlbbZone:
    """M-09: إدخال السيرفر اليدوي كان يقبل أي أحرف Unicode — لزون MLBB
    (أرقام 4-5 خانات عند المزود) الخطأ كان يظهر متأخراً من المزود."""

    @pytest.fixture
    def mlbb_product(self, any_product):
        async def _make():
            return await any_product(
                provider_code="aluu", external_game_code="mlbb",
                requires_player_id=True, requires_server_id=True,
                stock_quantity=-1)
        return _make

    async def test_mlbb_rejects_non_numeric_zone(self, buyer, mlbb_product):
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=947)
        pid = await mlbb_product()
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_server_id)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000")

        msg = FakeMessage()
        msg.text = "أبجد"  # حروف — ليست زوناً رقمياً
        await ph.handle_server_id_input(msg, state, None)

        assert msg.sent and "غير صالح" in msg.sent[0][0], (
            "زون MLBB غير الرقمي قُبل")
        assert await state.get_state() == ph.PurchaseFSM.waiting_for_server_id, (
            "الرحلة يجب أن تبقى لخطوة السيرفر")

    async def test_mlbb_accepts_4_5_digit_zone(self, buyer, mlbb_product,
                                               monkeypatch):
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=948)
        pid = await mlbb_product()
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_server_id)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000")

        reached = {}

        async def _fake_after(event, st, product, lang):
            reached["ok"] = True

        monkeypatch.setattr(ph, "_after_server_charname_then_namecheck",
                            _fake_after)

        msg = FakeMessage()
        msg.text = "2345"
        await ph.handle_server_id_input(msg, state, None)

        assert reached.get("ok"), "زون رقمي 4 خانات رُفض خطأً"
        data = await state.get_data()
        assert data.get("server_id") == "2345"

    async def test_other_games_keep_general_pattern(self, buyer,
                                                    any_product):
        """بقية الألعاب: معرفات السيرفرات النصية تُقبل كما كانت."""
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=949)
        pid = await any_product(
            provider_code="aluu", external_game_code="freefire_me",
            requires_player_id=True, requires_server_id=True,
            stock_quantity=-1)
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_server_id)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000")

        reached = {}

        async def _fake_after(event, st, product, lang):
            reached["ok"] = True

        import pytest as _pytest
        with _pytest.MonkeyPatch.context() as mp:
            mp.setattr(ph, "_after_server_charname_then_namecheck",
                       _fake_after)
            msg = FakeMessage()
            msg.text = "srv-eu-1"
            await ph.handle_server_id_input(msg, state, None)

        assert reached.get("ok"), "معرف سيرفر نصي رُفض خطأً للعبة غير MLBB"


class TestS7WrittenConfirmationWidened:
    """M-10: «نعم.» و«نعم!» كانتا تُرفضان حرفياً — التطبيع الآن يقبل
    المرادفات بأي حالة أحرف بعد تشذيب الترقيم؛ ورسالة الخطأ تحمل زر
    الإلغاء (كانت بلا لوحة)."""

    @pytest.mark.parametrize("answer", ["نعم", "نعم.", "نعم!", "نعم للتأكيد",
                                        "نعم للتأكيد.", "Yes", "YES", "yes!"])
    async def test_variants_accepted(self, buyer, any_product, monkeypatch,
                                     answer):
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=950)
        pid = await any_product()
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_written_confirmation)
        await state.update_data(product_id=pid, lang="ar",
                                player_id="800000000")

        confirmed = {}

        async def _fake_confirm(event, st, product_id, coupon_code, lang):
            confirmed["ok"] = True

        monkeypatch.setattr(ph, "show_purchase_confirmation", _fake_confirm)

        msg = FakeMessage()
        msg.text = answer
        await ph.handle_written_confirmation(msg, state, None)

        assert confirmed.get("ok"), f"الرد المقبول «{answer}» رُفض"

    async def test_wrong_answer_has_cancel_button(self, buyer, any_product):
        import modules.orders.handlers.purchase_handlers as ph

        await buyer(telegram_id=951)
        pid = await any_product()
        state = make_state()
        await state.set_state(ph.PurchaseFSM.waiting_for_written_confirmation)
        await state.update_data(product_id=pid, lang="ar")

        msg = FakeMessage()
        msg.text = "لا"
        await ph.handle_written_confirmation(msg, state, None)

        assert msg.sent, "لم تُرسل رسالة الرفض"
        reply_markup = msg.sent[0][1]
        assert reply_markup is not None, "رسالة الرفض بلا زر إلغاء (M-10)"
        assert await state.get_state() == ph.PurchaseFSM.waiting_for_written_confirmation, (
            "الرد الخاطئ قتل الرحلة")


# ═══════════════════════════════════════════════════════════════════════════
# S8 — مفتاح كاش اللقب يشمل charname (S-08)
# ═══════════════════════════════════════════════════════════════════════════


class TestS8NicknameCacheKeyIncludesCharname:
    """S-08: المفتاح كان بلا charname — نفس اللاعب/السيرفر باسمَي لاعب
    مختلفين خلال 10 دقائق: الفحص الثاني يعيد لقب الاسم الأول من الكاش
    ويُعرض ويُخزَّن كـ verified_nickname (ضمانة بصرية مالية خاطئة)."""

    async def test_two_charnames_two_real_checks(self, buyer, any_product,
                                                 monkeypatch):
        """المعيار الحرفي: نفس اللاعب/السيرفر باسمَي لاعب مختلفين خلال
        نافذة الكاش ← فحصان حقيقيان (النداء الثاني لا يعيد كاش الأول)."""
        import modules.orders.handlers.purchase_handlers as ph
        import services.provider_namecheck as pnc
        from services.providers.base import PlayerCheckResult
        import fakeredis.aioredis

        fake_redis = fakeredis.aioredis.FakeRedis()
        monkeypatch.setattr(pnc, "_shared_redis", lambda: fake_redis)

        await buyer(telegram_id=952)
        pid = await any_product(
            provider_code="aluu", external_game_code="pubgm",
            external_denom="60", requires_player_id=True,
            requires_charname=True, stock_quantity=-1)

        checks = {"n": 0, "names": []}

        class _Stub:
            provider_id = "aluu"
            display_name = "ALU (stub)"

            async def check_player(self, game_code, *, user_id, server_id="",
                                   charname=""):
                checks["n"] += 1
                checks["names"].append(charname)
                # لقب مختلف لكل اسم — الفحص الحقيقي يعيده
                return PlayerCheckResult(
                    valid=True, nickname=f"Nick-{charname}",
                    quota_remaining=99)

        monkeypatch.setattr(ph, "get_provider", lambda _code: _Stub())

        async def _run(charname: str):
            from services.catalog_service import catalog_service as _catalog
            product = await _catalog.get_product_details(pid)
            state = make_state()
            await state.set_state(ph.PurchaseFSM.waiting_for_player_name)
            await state.update_data(
                product_id=pid, lang="ar", player_id="800000000",
                server_id="2001", charname=charname)
            event = FakeMessage()
            await ph._provider_namecheck_step(event, state, product, "ar")
            return await state.get_data()

        # الفحص الأول باسم NameA — يُخزَّن في الكاش بلقبه
        data_a = await _run("NameA")
        assert data_a.get("verified_nickname") == "Nick-NameA"
        assert checks["n"] == 1

        # الفحص الثاني باسم NameB خلال نافذة 10 دقائق — يجب أن يكون فحصاً
        # حقيقياً (لا كاش الاسم الأول) ولقباً مختلفاً
        data_b = await _run("NameB")
        assert checks["n"] == 2, (
            "الفحص الثاني أعاد كاش الفحص الأول — لقب اسم لاعب آخر "
            "يُعرض «موثقاً» (S-08)")
        assert data_b.get("verified_nickname") == "Nick-NameB", (
            f"لقب خاطئ عُرض كموثَّق: {data_b.get('verified_nickname')!r}")

        # نفس الاسم مرة ثالثة = كاش (لا فحص إضافي — توفير الحصة سليم)
        data_c = await _run("NameA")
        assert checks["n"] == 2, "كاش نفس الاسم كسر (فحص زائد بلا داعٍ)"
        assert data_c.get("verified_nickname") == "Nick-NameA"

    def test_key_format_backward_compatible(self):
        """التوافق الخلفي: المستدعون القدماء (بلا charname) يحصلون على
        مفتاح بصيغة موسعة بلا استثناء — والدالة تُصدَّر بنفس الاسم."""
        from services.provider_namecheck import namecheck_cache_key

        key_plain = namecheck_cache_key("pubgm", "800000000", "2001")
        key_char = namecheck_cache_key("pubgm", "800000000", "2001", "NameA")
        assert key_plain.endswith(":2001:"), (
            f"المفتاح القديم الشكل غيّر البنية: {key_plain!r}")
        assert key_char == key_plain + "NameA", (
            "charname لا يلحق بنهاية المفتاح كما هو موثَّق")
        assert namecheck_cache_key("pubgm", "800000000", "") .endswith(
            "800000000::"), "بادئة السيرفر الفارغ تغيرت"
