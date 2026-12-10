"""
tests/test_phase10_p3v2_f3.py — [PHASE_10.P3v2 / الموجة 2 / F3] تتبع طلبات
الزبون (أمر V1 §6/F3 + إضافات V2 1-3).

معايير قبول F3 المغطاة:

  1) زبون لديه طلب مزود IN_PROGRESS: يظهر «قيد التنفيذ» لا نص enum خام
     (كان سيعرض OrderStatus.IN_PROGRESS حرفياً).
  2) زبون يفتح تفاصيل طلب مكتمل: يرى اللقب والمرجع من delivery_data.
  3) زبون EN يرى القائمة والتفاصيل كاملة بالإنجليزية (لا نص عربي صلب).
  4) طلب زبون آخر: رفض الوصول (اختبار صلاحية).
  5) 25 طلباً: ثلاث صفحات (10/صفحة) بسابق/تالي تعملان.

زائداً (إضافات V2): أكواد التسليم في شاشة التفاصيل (رقم 1) · اللقب في سطر
القائمة (رقم 2) · Decimal في العرض (رقم 3) · حارس تسجيل RBAC للبادئتين
الجديدتين myord:/my_order: (الخط الأحمر 12).
"""
from __future__ import annotations

import json

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.base import StorageKey
from sqlalchemy import select

# ── أحداث مزيفة (نفس عرف المستودع) ─────────────────────────────────────────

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


def _buttons(event) -> list[tuple[str, str]]:
    """(نص الزر، callback_data) لكل أزرار أول رسالة."""
    kb = event.sent[0][1]
    if kb is None:
        return []
    return [(b.text, b.callback_data)
            for row in kb.inline_keyboard for b in row]


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def buyer():
    async def _make(telegram_id=970, balance_cents=10_000, language="ar"):
        from database.manager import db_manager
        from database.models import User
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=telegram_id, balance=balance_cents,
                             language=language))
            await session.commit()
            return telegram_id
    return _make


@pytest.fixture
def provider_product():
    async def _make(**overrides):
        from database.manager import db_manager
        from database.models import Category, Product
        async with db_manager.get_session() as session:
            cat = Category(name="شحن موبايل ليجندز", is_provider_managed=True)
            session.add(cat)
            await session.flush()
            product = Product(
                category_id=cat.id, name="86 Diamonds", price_usd=101,
                provider_code="aluu", external_game_code="mlbb",
                external_denom="86", requires_player_id=True,
                provider_cost_cents=92, stock_quantity=-1)
            for key, value in overrides.items():
                setattr(product, key, value)
            session.add(product)
            await session.commit()
            return product.id
    return _make


async def _make_order(uid, pid, *, status, price=101, player_id="800000000",
                      server_id="2001", verified_nickname=None,
                      delivery_data=None, count=1):
    """إنشاء طلبات مباشرة في DB بحالة محددة."""
    from database.constants import OrderStatus
    from database.manager import db_manager
    from database.models import Order
    ids = []
    async with db_manager.get_session() as session:
        for _ in range(count):
            order = Order(
                user_id=uid, product_id=pid, price_usd=price,
                status=getattr(OrderStatus, status),
                player_id=player_id, server_id=server_id,
                verified_nickname=verified_nickname,
                delivery_data=delivery_data,
                provider_code="aluu",
                partner_order_id=f"ORD-X{uid}-{len(ids)}")
            session.add(order)
            await session.flush()
            ids.append(order.id)
        await session.commit()
    return ids if len(ids) > 1 else ids[0]


async def _load_user(telegram_id: int):
    from database.manager import db_manager
    from database.models import User
    async with db_manager.get_session() as session:
        return (await session.execute(
            select(User).where(User.telegram_id == telegram_id))).scalar_one()


# ═════════════════════════════════════════════════════════════════════════════
# معيار 1 — الحالة الصحيحة لطلبات المزود (F-05)
# ═════════════════════════════════════════════════════════════════════════════

class TestF3UnifiedOrdersList:

    async def test_in_progress_shows_arabic_status_not_raw_enum(
            self, buyer, provider_product):
        """طلب مزود IN_PROGRESS يعرض «قيد التنفيذ» — قبل F3 كان المساران
        يعرضان OrderStatus.IN_PROGRESS خاماً (زر النص) أو لا حالة إطلاقاً
        (الكولباك)."""
        from modules.users.handlers import user as usr
        uid = await buyer(telegram_id=971)
        pid = await provider_product()
        await _make_order(uid, pid, status="IN_PROGRESS")

        user = await _load_user(uid)
        message = FakeMessage()
        # [NAV-CAT v3.0 / P0-0.11] معالج النص الموحد صار في user.py
        # (orders_reply_handler في navigation.py حُذف — كان يُظلّله)؛
        # التوقيع يقبل state وينظف FSM قبل العرض.
        await usr.show_my_orders(message, make_state(), user)

        text = _texts(message)[0]
        assert "قيد التنفيذ" in text
        assert "OrderStatus" not in text, "نص enum خام ما زال يظهر"
        assert "86 Diamonds" in text  # اسم الباقة من selectinload (F-06)
        assert "1.01" in text          # السعر Decimal

    async def test_callback_path_same_implementation(
            self, buyer, provider_product):
        """نقطة الدخول الثانية (الكولباك) تستهلك التنفيذ الموحد نفسه —
        نفس الأسطر ونفس أزرار التفاصيل."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=972)
        pid = await provider_product()
        await _make_order(uid, pid, status="COMPLETED")

        user = await _load_user(uid)
        callback = FakeCallback()
        await nav.my_orders_callback(callback, user)

        text = _texts(callback)[0]
        assert "مكتمل" in text and "86 Diamonds" in text
        buttons = _buttons(callback)
        assert any(c.startswith("my_order:") for _, c in buttons), (
            "لا زر لفتح تفاصيل الطلب")

    async def test_nickname_suffix_in_list_line(
            self, buyer, provider_product):
        """[إضافة V2 رقم 2] سطر الطلب يعرض لقب بيانات التسليم إن وجد."""
        from modules.users.handlers import user as usr
        uid = await buyer(telegram_id=973)
        pid = await provider_product()
        await _make_order(
            uid, pid, status="COMPLETED",
            delivery_data=json.dumps({"nickname": "ProGamer",
                                      "reference": "API-1"}))

        user = await _load_user(uid)
        message = FakeMessage()
        # [NAV-CAT v3.0 / P0-0.11] معالج النص الموحد صار في user.py
        # (orders_reply_handler في navigation.py حُذف — كان يُظلّله)؛
        # التوقيع يقبل state وينظف FSM قبل العرض.
        await usr.show_my_orders(message, make_state(), user)
        assert "ProGamer" in _texts(message)[0]

    async def test_25_orders_three_pages_with_nav(
            self, buyer, provider_product):
        """معيار 5: 25 طلباً → 3 صفحات (10/صفحة) بسابق/تالي تعملان."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=974)
        pid = await provider_product()
        await _make_order(uid, pid, status="COMPLETED", count=25)

        user = await _load_user(uid)
        callback = FakeCallback(data="myord:0")
        await nav.my_orders_page_callback(callback, user)

        text = _texts(callback)[0]
        assert "1/3" in text and "25" in text
        datas = [c for _, c in _buttons(callback)]
        assert "myord:1" in datas, "لا زر «التالي» في الصفحة الأولى"

        # التنقل للصفحة الثانية:
        callback2 = FakeCallback(data="myord:1")
        await nav.my_orders_page_callback(callback2, user)
        text2 = _texts(callback2)[0]
        assert "2/3" in text2
        datas2 = [c for _, c in _buttons(callback2)]
        assert "myord:0" in datas2 and "myord:2" in datas2

    async def test_en_customer_full_english(self, buyer, provider_product):
        """معيار 3: زبون EN يرى القائمة كاملة بالإنجليزية — لا نص عربي
        صلب في أي سطر (الخط الأحمر 7)."""
        from modules.users.handlers import user as usr
        uid = await buyer(telegram_id=975, language="en")
        pid = await provider_product()
        await _make_order(uid, pid, status="IN_PROGRESS")

        user = await _load_user(uid)
        message = FakeMessage()
        # [NAV-CAT v3.0 / P0-0.11] معالج النص الموحد صار في user.py
        # (orders_reply_handler في navigation.py حُذف — كان يُظلّله)؛
        # التوقيع يقبل state وينظف FSM قبل العرض.
        await usr.show_my_orders(message, make_state(), user)
        text = _texts(message)[0]
        assert "In progress" in text
        # لا نص عربي صلب (اسم المنتج بيانات — نموذج إنجليزي هنا):
        for token in ("قيد", "طلب #", "آخر", "ليس لديك"):
            assert token not in text, f"نص عربي صلب في مسار EN: {token}"


# ═════════════════════════════════════════════════════════════════════════════
# معيار 2 — شاشة التفاصيل (F3-ب)
# ═════════════════════════════════════════════════════════════════════════════

class TestF3OrderDetailScreen:

    async def test_completed_order_shows_nickname_and_reference(
            self, buyer, provider_product):
        """معيار 2: تفاصيل طلب مكتمل تعرض اللقب والمرجع من delivery_data."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=976)
        pid = await provider_product()
        oid = await _make_order(
            uid, pid, status="COMPLETED", verified_nickname="Checked Name",
            delivery_data=json.dumps({
                "reference": "API-REF-99", "nickname": "ProGamer",
                "amount": 0.92}))

        user = await _load_user(uid)
        callback = FakeCallback(data=f"my_order:{oid}:0")
        await nav.my_order_detail_callback(callback, user)

        text = _texts(callback)[0]
        assert f"#{oid}" in text
        assert "86 Diamonds" in text          # الباقة
        assert "mlbb" in text                  # اللعبة
        assert "1.01" in text                  # المدفوع Decimal
        assert "مكتمل" in text                  # الحالة
        assert "800000000" in text              # معرف اللاعب
        assert "2001" in text                   # السيرفر
        assert "Checked Name" in text           # اللقب الموثّق
        assert "API-REF-99" in text             # مرجع التسليم
        assert "ProGamer" in text               # لقب التسليم
        assert "0.92" in text                   # مبلغ التسليم

    async def test_voucher_codes_displayed_with_warning(
            self, buyer, provider_product):
        """[إضافة V2 رقم 1] أكواد التسليم تُعرض مع تحذير الخصوصية —
        بنية T5/T6 تُستهلك أول مرة أمام الزبون."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=977)
        pid = await provider_product()
        oid = await _make_order(
            uid, pid, status="COMPLETED",
            delivery_data=json.dumps({
                "reference": "API-GIFT",
                "voucher_codes": ["GIFT-AAAA-BBBB", "GIFT-CCCC-DDDD"]}))

        user = await _load_user(uid)
        callback = FakeCallback(data=f"my_order:{oid}:0")
        await nav.my_order_detail_callback(callback, user)

        text = _texts(callback)[0]
        assert "GIFT-AAAA-BBBB" in text and "GIFT-CCCC-DDDD" in text
        assert "لا تعرضها" in text, "تحذير الخصوصية للأكواد غائب"

    async def test_delivery_data_escaped(self, buyer, provider_product):
        """الأمان: وسوم HTML في بيانات التسليم (مصدر مزود) تُعرض مهربة —
        لا تكرار ثغرة XSS القديمة."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=978)
        pid = await provider_product()
        oid = await _make_order(
            uid, pid, status="COMPLETED",
            delivery_data=json.dumps({
                "nickname": '<a href="https://evil">click</a>'}))

        user = await _load_user(uid)
        callback = FakeCallback(data=f"my_order:{oid}:0")
        await nav.my_order_detail_callback(callback, user)

        text = _texts(callback)[0]
        assert "<a href" not in text
        assert "&lt;a href" in text

    async def test_manual_delivery_shown_as_is_escaped(self, buyer,
                                                       provider_product):
        """طلب يدوي مكتمل: نص التسليم الحر يُعرض كما هو (مهرباً)."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=979)
        pid = await provider_product()
        oid = await _make_order(
            uid, pid, status="COMPLETED",
            delivery_data="CODE-123 <b>raw</b>")

        user = await _load_user(uid)
        callback = FakeCallback(data=f"my_order:{oid}:0")
        await nav.my_order_detail_callback(callback, user)
        text = _texts(callback)[0]
        assert "CODE-123" in text
        assert "<b>raw</b>" not in text and "&lt;b&gt;raw&lt;/b&gt;" in text

    async def test_other_users_order_access_denied(
            self, buyer, provider_product):
        """معيار 4: طلب زبون آخر → رفض الوصول ولا يُعرض أي تفصيل."""
        import handlers.navigation as nav
        uid_owner = await buyer(telegram_id=980)
        uid_other = await buyer(telegram_id=981)
        pid = await provider_product()
        oid = await _make_order(
            uid_owner, pid, status="COMPLETED",
            delivery_data=json.dumps({"reference": "SECRET-REF"}))

        other = await _load_user(uid_other)
        callback = FakeCallback(data=f"my_order:{oid}:0")
        await nav.my_order_detail_callback(callback, other)

        assert callback.answered, "لم يصل أي رد على طلب الوصول"
        assert "لا يمكنك" in callback.answered[0]
        assert not callback.message.sent, "عُرضت تفاصيل طلب غير مملوك!"

    async def test_nonexistent_order_not_found(self, buyer, provider_product):
        import handlers.navigation as nav
        uid = await buyer(telegram_id=982)
        user = await _load_user(uid)
        callback = FakeCallback(data="my_order:99999:0")
        await nav.my_order_detail_callback(callback, user)
        assert callback.answered and "غير موجود" in callback.answered[0]

    async def test_detail_back_button_same_page(
            self, buyer, provider_product):
        """زر الرجوع من التفاصيل يعود لقائمة الطلبات بنفس الصفحة."""
        import handlers.navigation as nav
        uid = await buyer(telegram_id=983)
        pid = await provider_product()
        oid = await _make_order(uid, pid, status="COMPLETED", count=1)

        user = await _load_user(uid)
        callback = FakeCallback(data=f"my_order:{oid}:2")
        await nav.my_order_detail_callback(callback, user)
        datas = [c for _, c in _buttons(callback)]
        assert "myord:2" in datas, "زر الرجوع لا يعود لنفس الصفحة"


# ═════════════════════════════════════════════════════════════════════════════
# حارس RBAC — البادئتان الجديدتان مسجلتان في الخريطتين (الخط الأحمر 12)
# ═════════════════════════════════════════════════════════════════════════════

class TestF3RBACRegistration:

    @pytest.mark.parametrize("data", [
        "myord:0", "myord:12", "my_order:5:0", "my_order:123:2"])
    def test_prefixes_resolve_public_not_unknown(self, data):
        """درس S-01: كولباك بلا تسجيل = مرفوض من الميدلوير قبل المعالج."""
        from services.permission_service import permission_service
        required = permission_service.get_permission_for_callback(data)
        assert required is None, (
            f"{data!r} يجب أن يكون PUBLIC — وصل {required!r}")

    def test_browse_prefixes_registered(self):
        from middlewares.auth import AdminMiddleware
        assert "myord:" in AdminMiddleware.USER_BROWSE_PREFIXES
        assert "my_order:" in AdminMiddleware.USER_BROWSE_PREFIXES

    def test_navigation_callback_prefixes_registered_guard(self):
        """حارس انحدار عام على navigation.py + utils/keyboards.py (نمط حارس
        S1 على purchase_handlers): كل بادئة callback_data خامية مولَّدة في
        الملفين تحلّها خرائط RBAC — يمنع تكرار صنف S-01 صامتاً (navigation
        يولّد عبر مصانع .pack() المسجلة أصلاً؛ الخام الجديد في keyboards)."""
        import re
        from pathlib import Path

        from middlewares.auth import AdminMiddleware
        from services.permission_service import permission_service

        src = "\n".join(
            Path(p).read_text(encoding="utf-8")
            for p in ("handlers/navigation.py", "utils/keyboards.py"))
        literals = set(re.findall(r'callback_data="([a-z_:0-9]+)"', src))
        fstring_prefixes = set()
        for m in re.finditer(r'callback_data=f"([^{"]+)', src):
            if m.group(1):
                fstring_prefixes.add(m.group(1))
        assert literals or fstring_prefixes, "عطب استخراج الحارس"

        unregistered = []
        for value in sorted(literals | fstring_prefixes):
            passes_quick = (
                value in AdminMiddleware.USER_CALLBACKS
                or any(value.startswith(p)
                       for p in AdminMiddleware.USER_BROWSE_PREFIXES))
            perm = permission_service.get_permission_for_callback(value)
            if perm == "UNKNOWN_CALLBACK" and not passes_quick:
                unregistered.append(value)
        assert not unregistered, (
            f"بادئات كولباك بلا تسجيل RBAC في navigation/keyboards: "
            f"{unregistered}")


# ═════════════════════════════════════════════════════════════════════════════
# مفاتيح i18n — parity
# ═════════════════════════════════════════════════════════════════════════════

class TestF3LocaleKeys:

    NEW_KEYS = [
        "my_orders_status_new", "my_orders_status_pending",
        "my_orders_status_paid", "my_orders_status_in_progress",
        "my_orders_status_completed", "my_orders_status_cancelled",
        "my_orders_status_failed", "my_orders_status_refunded",
        "my_orders_line", "my_orders_nickname_suffix",
        "my_orders_page_title", "my_orders_view_btn",
        "my_order_detail_title", "my_order_detail_product",
        "my_order_detail_game", "my_order_detail_price",
        "my_order_detail_status", "my_order_detail_player",
        "my_order_detail_server", "my_order_detail_nickname",
        "my_order_detail_created", "my_order_delivery_title",
        "my_order_delivery_ref", "my_order_delivery_nickname",
        "my_order_delivery_amount", "my_order_codes_title",
        "my_order_code_line", "my_order_not_found",
        "my_order_access_denied",
    ]

    def test_new_keys_in_both_locales(self):
        import json
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        ar = json.loads((root / "utils" / "locales" / "ar.json")
                        .read_text(encoding="utf-8"))
        en = json.loads((root / "utils" / "locales" / "en.json")
                        .read_text(encoding="utf-8"))
        for key in self.NEW_KEYS:
            assert key in ar, f"{key} غائب من ar.json"
            assert key in en, f"{key} غائب من en.json"
        assert len(ar) == len(en), "اختلال parity"
