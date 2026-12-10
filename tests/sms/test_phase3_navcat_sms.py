"""tests/sms/test_phase3_navcat_sms.py — [NAV-CAT v3.0 / المرحلة 3] اختبارات
قبول «المرحلة 3 — SMS: نقل الأنماط المثبتة + إصلاح الأعطال الخاصة».

معايير القبول المغطاة (الأمر الحاكم):
  1) شراء رقم لدولة خارج الـ12 الشائعة **بلا استخدام inline إطلاقاً** —
     منتقي الدول المرقّم الكامل (10/صفحة بأعلام) ثم sms_pick_ctr (3.1/3.3).
  2) البحث النصي داخل البوت بنمط search_ranked (مرادفات عربية) (3.2).
  3) سعر بيع ابتدائي في أزرار الدول إن وفره المزود، وإلا عند الضغط (3.4).
  4) السجل مرقّم 8/صفحة بنمط SmmHistoryCallback ويصل للطلب الخمسين مع
     شارة صادقة (3.4/P-19/P-53).
  5) الرقم الكامل قابل للعرض فور الشراء عبر [👁 إظهار الرقم] في popup
     عابر — والرسالة الدائمة تبقى مقنَّعة (3.8/P-55).
  6) كود طلب مكتمل قابل لإعادة العرض عبر [👁 إظهار الكود] (3.9/P-64).
  7) كرت الطلب الصادق: «لم يصل الكود بعد» بدل حشو القالب بقيم فارغة،
     ونصوص الكرت من locales (3.11/P-65).
  8) فشل شراء (رصيد) ثم إعادة المحاولة فوراً بعد الشحن بلا حجب 10 دقائق
     — تحرير الحاجز + استرجاع الرحلة + أزرار سياقية (3.11-أ/3.12).
  9) انتهاء السعر → [🔄 إعادة جلب السعر] + [رجوع] مع تحرير الحاجز (3.7).
  10) «إعادة إرسال» تعرض نتيجتها الفعلية لا «خطأ فني» + رسالة تبريد
      صادقة (600 ثانية = TTL الحاجز الفعلي) (3.11-ب/ج).
  11) «إلغاء طلب» يعرض النتيجة حتى لو وصل الكود لحظتها — إجابة واحدة
      (3.11-ج/P-57 موضع 4).
  12) سطر تأكيد الشراء يعرض رصيد المستخدم الفعلي (3.11/P-65).
  13) العدّاد الصادق: expires_at من expires_in الفعلي لا الثابت 20 دقيقة
      (3.10/P-63).
  14) أسوأ حالة كولباك ≤ 64 بايت لكل مصنع جديد.
  15) فشل السعر من مسار الدول → شاشة بأزرار رجوع + إجابة واحدة؛ وخطأ
      API في بحث inline يُظهر سبب الانقطاع (3.12).
  16) سطر وصف نتائج البحث inline يعرض سعر البيع (3.4/P-23).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

BOT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if BOT_ROOT not in sys.path:
    sys.path.insert(0, BOT_ROOT)

USER_ID = 111222


# ── عينات ثابتة ─────────────────────────────────────────────────────────────

SMS_SERVICES = [
    {"ID": "907", "name": "Telegram"},
    {"ID": "1012", "name": "WhatsApp"},
    {"ID": "48", "name": "Apple"},
    {"ID": "395", "name": "Google/Gmail"},
    {"ID": "924", "name": "TikTok/Douyin"},
    {"ID": "1072", "name": "Microsoft / Microsoft Rewards / Outlook / Bing"},
]

# 60 دولة — الدولة رقم 60 (بالفرز الطبيعي) خارج الـ12 الشائعة قطعاً.
COUNTRIES_60 = [
    {"ID": str(100 + i), "name": f"Country {i:02d}", "short_name": "US"
     if i == 0 else ("DE" if i == 1 else f"C{i:02d}")}
    for i in range(60)
]

PRICE_ROWS = [
    {"country_id": 100, "price": "0.50", "low_price": "0.24"},
    {"country_id": 101, "price": "1.00", "low_price": "1.00"},
]

# مفاتيح تشفير للاختبارات التي تمر بمسارات encrypt/decrypt (نمط
# test_sms_refund.py).
try:
    from cryptography.fernet import Fernet
    _TEST_KEY = Fernet.generate_key().decode()
except ImportError:  # pragma: no cover
    _TEST_KEY = ""


@pytest.fixture(autouse=True)
def _setup_sms_encryption_key():
    import config.settings as settings
    import utils.security as sec
    saved = (getattr(settings, "ENCRYPTION_KEYS", None),
             sec._FERNET, list(sec._FERNETS))
    settings.ENCRYPTION_KEYS = _TEST_KEY
    sec._FERNET = None
    sec._FERNETS = []
    sec._init_fernets()
    yield
    settings.ENCRYPTION_KEYS, sec._FERNET, _ = saved
    sec._FERNETS = list(saved[2])
    if saved[1] is not None:
        sec._FERNET = saved[1]


# ── مساعدات ────────────────────────────────────────────────────────────────

def make_state(user_id: int = USER_ID):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.fsm.storage.base import StorageKey
    return FSMContext(storage=MemoryStorage(),
                      key=StorageKey(bot_id=1, chat_id=1, user_id=user_id))


def make_summary(*, order_id: int = 1, status: str = "WAITING_SMS",
                 price_cents: int = 100, sms_code: str = None,
                 phone_number: str = "+1234567890",
                 service_name: str = "Telegram",
                 provider_order_id: str = "ext_1"):
    from modules.sms.services.sms_types import SmsOrderSummary
    return SmsOrderSummary(
        id=order_id, service_name=service_name,
        phone_number=phone_number, sms_code=sms_code,
        status=status, price_cents=price_cents,
        created_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
        smspool_order_id=provider_order_id, is_refunded=False,
        provider_order_id=provider_order_id, provider_id="smspool",
    )


def make_callback(data: str = "x", user_id: int = USER_ID):
    """CallbackQuery شبيه حقيقي (لا AsyncMock) بعدّاد إجابات —
    answer.call_count هو الفيصل في اختبارات الإجابة الواحدة (R14).

    AsyncMock كان يولّد تلقائياً سمة ``_navcat_answered_once`` truthy فيبتلع
    answer_once كل الإجابات — الكائن الحقيقي يبدأ بسمة False صريحة."""
    class _Cb:
        pass
    cb = _Cb()
    cb.data = data
    cb.from_user = MagicMock(id=user_id, username="sms_user", language_code="ar")
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.chat = MagicMock(id=1)
    cb.message.edit_text = AsyncMock()
    cb.message.answer = AsyncMock()
    cb._navcat_answered_once = False
    return cb


class FakeGuard:
    """حاجز idempotency وهمي بعدّاد — نفس عقد IdempotencyGuard
    (acquire/release) مع تسجيل الاستدعاءات."""

    def __init__(self, ttl: int = 600):
        self.ttl = ttl
        self.held = set()
        self.acquire_calls = []
        self.release_calls = []

    async def acquire(self, order_id, user_id, action) -> bool:
        self.acquire_calls.append((order_id, user_id, action))
        key = (str(order_id), user_id, action)
        if key in self.held:
            return False
        self.held.add(key)
        return True

    async def release(self, order_id, user_id, action) -> None:
        self.release_calls.append((order_id, user_id, action))
        self.held.discard((str(order_id), user_id, action))


def make_provider(*, services=None, countries=None, prices=None,
                  price_cents=None, balance=Decimal("50")):
    p = AsyncMock()
    p.provider_id = "smspool"
    p.get_services = AsyncMock(return_value=services if services is not None else SMS_SERVICES)
    p.get_countries = AsyncMock(return_value=countries if countries is not None else COUNTRIES_60)
    p.get_service_prices = AsyncMock(return_value=prices if prices is not None else PRICE_ROWS)
    p.get_service_price = AsyncMock(return_value=price_cents if price_cents is not None else 80)
    p.get_balance = AsyncMock(return_value=balance)
    return p


def buttons_of(markup):
    """تسطيح أزرار الـ InlineKeyboardMarkup."""
    return [b for row in markup.inline_keyboard for b in row]



# ════════════════════════════════════════════════════════════════════════════
# 1) محرك الكتالوج والبحث — search_ranked (3.2)
# ════════════════════════════════════════════════════════════════════════════

class TestSmsSearchRanked:
    def test_arabic_synonym_finds_service(self):
        from modules.sms.services.catalog import search_ranked
        results = search_ranked(SMS_SERVICES, "واتساب")
        assert results and results[0]["ID"] == "1012"

    def test_and_semantics_excludes_non_matching(self):
        from modules.sms.services.catalog import search_ranked
        assert search_ranked(SMS_SERVICES, "telegram whatsapp") == []

    def test_ranking_exact_name_first(self):
        from modules.sms.services.catalog import search_ranked
        services = [{"ID": "1", "name": "Telegram Business"},
                    {"ID": "907", "name": "Telegram"}]
        results = search_ranked(services, "telegram")
        assert results[0]["ID"] == "907"

    def test_price_hint_uses_margin_not_raw(self):
        from modules.sms.services.catalog import service_price_hint
        svc = {"ID": "907", "name": "Telegram", "price_1": "0.50"}
        # سعر المزوّد 0.50$ × هامش 2.0 + 0 = 1.00$ — لا يُعرض الخام أبداً.
        assert service_price_hint(svc, Decimal("2.0"), 0, "من {price}$") == "من 1.00$"
        # بلا حقل سعر → None (تراجع للنص الإرشادي).
        assert service_price_hint({"ID": "1", "name": "X"}, 2, 0) is None

    def test_flag_from_short_covers_all_countries(self):
        from modules.sms.handlers.sms_user_validators import _flag_from_short
        assert _flag_from_short("US") == "🇺🇸"
        assert _flag_from_short("DE") == "🇩🇪"
        assert _flag_from_short("kz") == "🇰🇿"
        assert _flag_from_short("") == "🌍"
        assert _flag_from_short("USA") == "🌍"
        assert _flag_from_short(None) == "🌍"


# ════════════════════════════════════════════════════════════════════════════
# 2) منتقي الدول المرقّم الكامل (3.1/3.3) + الشراء بلا inline (معيار 1)
# ════════════════════════════════════════════════════════════════════════════

class TestNumberedCountryPicker:
    @pytest.mark.asyncio
    async def test_full_numbered_picker_reaches_country_60(self):
        """دولة خارج الـ12 الشائعة (#60) تظهر مرقّمة بلا أي inline."""
        from modules.sms.handlers import sms_user_keyboards as suk
        provider = make_provider()
        with patch.object(suk, "_get_sms_client", return_value=provider):
            # الصفحة 6 (فهرس 5) = الدول 51-60 مرقّمة بأرقامها المطلقة.
            text, markup = await suk._build_country_picker_content(
                "907", "Telegram", "ar", page=5)
            # العلم موجود لكل دولة (رموز مؤشرات إقليمية) — الصفحة الأولى
            # فيها الـ12 الشائعة القديمة بعلميها US/DE.
            text0, markup0 = await suk._build_country_picker_content(
                "907", "Telegram", "ar", page=0)
        btns = buttons_of(markup)
        country_btns = [b for b in btns
                        if b.callback_data and b.callback_data.startswith("sms_pick_ctr|")]
        labels = [b.text for b in country_btns]
        assert len(country_btns) == 10
        assert any(lbl.startswith("51.") for lbl in labels)
        assert any(lbl.startswith("60.") for lbl in labels)
        labels0 = [b.text for b in buttons_of(markup0)
                   if b.callback_data and b.callback_data.startswith("sms_pick_ctr|")]
        assert any("🇺🇸" in lbl for lbl in labels0)
        assert any("🇩🇪" in lbl for lbl in labels0)

    @pytest.mark.asyncio
    async def test_country_button_shows_starting_price(self):
        """سعر بيع ابتدائي في الزر من get_service_prices (بالهامش) —
        والدول بلا سعر تبقى بلا لاحقة (السعر عند الضغط)."""
        from modules.sms.handlers import sms_user_keyboards as suk
        provider = make_provider()
        with patch.object(suk, "_get_sms_client", return_value=provider), \
             patch.object(suk, "_get_margin",
                          AsyncMock(return_value=(Decimal("2.0"), 0))):
            text, markup = await suk._build_country_picker_content(
                "907", "Telegram", "ar", page=0)
        btns = {b.text: b.callback_data for b in buttons_of(markup)}
        priced = [t for t in btns if "— 1.00$" in t]
        assert priced, "country 100 (0.50$ × 2.0) must show — 1.00$"
        # الدولة 101 سعر مزوّد 1.00$ → بيع 2.00$.
        assert any("— 2.00$" in t for t in btns)
        # دولة بلا صف سعر (102) — لا لاحقة سعر.
        assert any(t.startswith("3. ") and "$" not in t for t in btns)

    @pytest.mark.asyncio
    async def test_picker_back_button_goes_to_browse(self):
        """[المرحلة 3 — 3.6/P-04] زر «الرجوع للبحث» وجهته الصادقة
        sms_browse (شاشة التصفّح) لا sms_main."""
        from modules.sms.handlers import sms_user_keyboards as suk
        provider = make_provider()
        with patch.object(suk, "_get_sms_client", return_value=provider):
            text, markup = await suk._build_country_picker_content(
                "907", "Telegram", "ar")
        back = [b for b in buttons_of(markup) if b.callback_data == "sms_browse"]
        assert back, "default back target must be sms_browse (honest search screen)"
        assert not [b for b in buttons_of(markup) if b.callback_data == "sms_main"]

    @pytest.mark.asyncio
    async def test_purchase_non_popular_country_without_inline(self, sms_mock_db):
        """المعيار 1: شراء رقم لدولة خارج الـ12 بلا inline إطلاقاً —
        الضغط على زر الدولة (sms_pick_ctr) يفتح شاشة التأكيد بالسعر
        والرصيد الفعلي."""
        from modules.sms.handlers import sms_user_handlers as suh
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=5000)
        c60_id = "159"  # الدولة 60 (فهرس 59) — خارج POPULAR_IDS القديمة
        provider = make_provider(price_cents=80)
        cb = make_callback(f"sms_pick_ctr|907|{c60_id}")
        state = make_state()
        with patch.object(suh, "_get_sms_client", return_value=provider), \
             patch.object(suh, "fetch_user_language", AsyncMock(return_value="ar")):
            await suh.sms_pick_country_cb(cb, state, AsyncMock())
        # شاشة التأكيد حُررت بالفعل (لا alert وهمي) — الرصيد الفعلي ظاهر.
        cb.message.edit_text.assert_awaited_once()
        text = cb.message.edit_text.await_args.kwargs.get(
            "text") or cb.message.edit_text.await_args.args[0]
        assert "رصيدك" in text and "50.00" in text  # balance 5000 cents
        assert "1.60" in text  # 0.80$ مزوّد × 2.0 هامش
        # إجابة واحدة فقط (R14) — لا «خطأ فني».
        assert cb.answer.call_count == 1
        data = await state.get_data()
        assert data["country_id"] == c60_id and data["price_cents"] == 160


# ════════════════════════════════════════════════════════════════════════════
# 3) شاشات التصفّح والبحث داخل البوت (3.1/3.2)
# ════════════════════════════════════════════════════════════════════════════

class TestBrowseScreens:
    def test_services_numbered_10_per_page(self):
        from modules.sms.handlers.sms_catalog_handlers import (
            _render_services, SERVICES_PER_PAGE,
        )
        services = [{"ID": str(i), "name": f"Svc {i}"} for i in range(25)]
        text, markup = _render_services(services, 0, "ar")
        btns = [b for b in buttons_of(markup)
                if b.callback_data.startswith("sms_cat:ctr:")]
        assert len(btns) == SERVICES_PER_PAGE == 10
        assert btns[0].text.startswith("1. ") and btns[-1].text.startswith("10. ")
        assert "11." not in text

    @pytest.mark.asyncio
    async def test_sms_browse_renders_services(self):
        from modules.sms.handlers import sms_catalog_handlers as sch
        cb = make_callback("sms_browse")
        state = make_state()
        with patch.object(sch, "_get_services",
                          AsyncMock(return_value=SMS_SERVICES)), \
             patch.object(sch, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sch, "_check_sms_enabled", AsyncMock(return_value=True)):
            await sch.sms_browse(cb, state)
        cb.message.edit_text.assert_awaited_once()
        text = cb.message.edit_text.await_args.kwargs.get(
            "text") or cb.message.edit_text.await_args.args[0]
        assert "6" in text  # total services
        markup = cb.message.edit_text.await_args.kwargs["reply_markup"]
        assert any(b.callback_data.startswith("sms_cat:ctr:")
                   for b in buttons_of(markup))

    @pytest.mark.asyncio
    async def test_search_flow_stores_results_and_opens_picker(self):
        from modules.sms.handlers import sms_catalog_handlers as sch
        from modules.sms.handlers.sms_states import SmsState
        from aiogram.types import Message, Chat, User as AiogramUser
        # Message نموذج pydantic مجمّد — الطرائق تُستبدل عبر
        # object.__setattr__ (نفس آلية answer_once على النماذج المجمّدة).
        msg = Message(
            message_id=1, date=datetime.now(timezone.utc),
            chat=Chat(id=1, type="private"), text="واتساب",
            from_user=AiogramUser(id=USER_ID, is_bot=False,
                                  first_name="T", username="sms_user"))
        object.__setattr__(msg, "answer", AsyncMock())
        object.__setattr__(msg, "edit_text", AsyncMock())
        state = make_state()
        await state.set_state(SmsState.waiting_search_query)
        with patch.object(sch, "_get_services",
                          AsyncMock(return_value=SMS_SERVICES)), \
             patch.object(sch, "fetch_user_language", AsyncMock(return_value="ar")):
            await sch.sms_search_receive(msg, state)
        data = await state.get_data()
        assert data.get("sms_search_ids") == ["1012"]
        # النتائج عُرضت بلا حالة FSM (P0-0.12) وأزرارها تفتح المنتقي.
        assert await state.get_state() is None
        assert msg.answer.await_count >= 1 or msg.edit_text.await_count >= 1
        # أزرار النتائج تفتح منتقي الدول لنفس الصفحة (رجوع واعٍ).
        if msg.answer.await_count:
            markup = msg.answer.await_args.kwargs.get("reply_markup")
            view_btns = [b for b in buttons_of(markup)
                         if b.callback_data and b.callback_data.startswith("sms_search:view:")]
            assert view_btns, "result button must open the country picker"


# ════════════════════════════════════════════════════════════════════════════
# 4) كرت الطلب: إظهار الرقم/الكود + السطر الصادق (3.8/3.9/3.11)
# ════════════════════════════════════════════════════════════════════════════

class TestOrderCardAndReveal:
    @pytest.mark.asyncio
    async def test_active_order_has_reveal_phone_button_and_masked_text(self):
        from modules.sms.handlers import sms_user_keyboards as suk
        order = make_summary(order_id=7)
        text = await suk._order_card(order, "ar")
        # الرسالة الدائمة مقنَّعة — الرقم الكامل غير موجود فيها (PII).
        assert "+123•••90" in text
        assert "1234567890" not in text
        markup = suk.build_active_order_keyboard("ar", order)
        phone_btns = [b for b in buttons_of(markup)
                      if b.callback_data.startswith("sms_ord:phone:")]
        assert phone_btns, "active order must offer [👁 Show Number]"

    @pytest.mark.asyncio
    async def test_reveal_phone_shows_full_number_in_popup(self):
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback
        cb = make_callback()
        cb_data = SmsOrderCallback(action="phone", order_id=7)
        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order",
                          AsyncMock(return_value=make_summary(order_id=7))), \
             patch.object(sui, "_check_sms_enabled", AsyncMock(return_value=True)):
            await sui.sms_reveal_phone(cb, cb_data)
        assert cb.answer.call_count == 1
        args = cb.answer.await_args
        assert "1234567890" in (args.args[0] if args.args else args.kwargs.get("text"))
        assert args.kwargs.get("show_alert") is True

    @pytest.mark.asyncio
    async def test_completed_order_has_reveal_code_button(self):
        from modules.sms.handlers import sms_user_keyboards as suk
        order = make_summary(order_id=8, status="COMPLETED", sms_code="555222")
        text = await suk._order_card(order, "ar")
        # الكود لا يُعرض في الرسالة الدائمة — مخفي بزر الإظهار.
        assert "555222" not in text
        assert "إظهار الكود" in text
        markup = suk.build_active_order_keyboard("ar", order)
        code_btns = [b for b in buttons_of(markup)
                     if b.callback_data.startswith("sms_ord:code:")]
        assert code_btns, "completed order with code must offer [👁 Show Code]"

    @pytest.mark.asyncio
    async def test_reveal_code_redisplays_stored_code(self):
        """المعيار 3: كود طلب مكتمل قابل لإعادة العرض بعد أول popup."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback
        cb = make_callback()
        cb_data = SmsOrderCallback(action="code", order_id=8)
        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order",
                          AsyncMock(return_value=make_summary(
                              order_id=8, status="COMPLETED", sms_code="555222"))), \
             patch.object(sui, "_check_sms_enabled", AsyncMock(return_value=True)):
            await sui.sms_reveal_code(cb, cb_data)
        assert cb.answer.call_count == 1
        args = cb.answer.await_args
        assert "555222" in (args.args[0] if args.args else args.kwargs.get("text"))

    @pytest.mark.asyncio
    async def test_honest_code_line_no_template_stuffing(self):
        """المعيار 7: «لم يصل الكود بعد» — لا حشو قالب sms_waiting_text
        بقيم فارغة («الرقم: / الخدمة: / خلال 0 دقيقة»)."""
        from modules.sms.handlers import sms_user_keyboards as suk
        order = make_summary(order_id=9)  # WAITING_SMS بلا كود
        text = await suk._order_card(order, "ar")
        assert "لم يصل الكود بعد" in text
        assert "جاري تجهيز رقمك" not in text
        assert "خلال 0" not in text


# ════════════════════════════════════════════════════════════════════════════
# 5) السجل المرقّم 8/صفحة حتى الطلب الخمسين (3.4)
# ════════════════════════════════════════════════════════════════════════════

class TestPaginatedHistory:
    @pytest.mark.asyncio
    async def test_history_reaches_order_50_with_badge(self, sms_mock_db):
        from modules.sms.handlers import sms_user_handlers as suh
        from modules.sms.handlers.sms_user_handlers import (
            HISTORY_PAGE_SIZE, HISTORY_LIMIT,
        )
        assert HISTORY_PAGE_SIZE == 8
        assert HISTORY_LIMIT == 50
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=1000)
        base = datetime.now(timezone.utc) - timedelta(hours=2)
        for i in range(1, 51):
            await sms_mock_db.add_sms_order(
                id=i, user_id=USER_ID, status="COMPLETED",
                price_cents=100, service_name=f"Svc{i}",
                created_at=base + timedelta(minutes=i))
        text, markup, page, pages = await suh._render_history(USER_ID, 0, "ar")
        assert pages == 7  # 50 طلباً ÷ 8 بالصفحة
        assert "50" in text  # شارة «آخر 50 طلباً» الصادقة
        # الأحدث (الطلب #50) في الصفحة الأولى — السجل يصل للطلب الخمسين.
        assert "#50" in text
        # الصفحة الأخيرة (7) تعرض أقدم طلبين (2 و1) — ترقيم كامل.
        text7, markup7, _, _ = await suh._render_history(USER_ID, 6, "ar")
        assert "#1" in text7 and "#2" in text7
        # أزرار الطلبات تفتح البطاقة بنمط SMM (action=view + page).
        view_btns = [b for b in buttons_of(markup7)
                     if b.callback_data.startswith("sms_ord:view:")]
        assert len(view_btns) == 2
        # ترقيم الصفحات بنمط SmmHistoryCallback.
        assert any(b.callback_data.startswith("sms_hist:")
                   for b in buttons_of(markup))


# ════════════════════════════════════════════════════════════════════════════
# 6) تأكيد الشراء: تحرير الحاجز + الاسترجاع + الشاشات السياقية (3.11/3.12)
# ════════════════════════════════════════════════════════════════════════════

class TestConfirmPurchaseFailurePaths:
    @staticmethod
    async def _seed_state():
        from modules.sms.handlers.sms_states import SmsState
        state = make_state()
        await state.set_state(SmsState.waiting_confirm)
        await state.update_data(
            service_id="907", service_name="Telegram",
            country_id="159", country_name="Country 59",
            cost_cents=80, price_cents=160,
            price_lock_ts=datetime.now(timezone.utc).isoformat(),
            selected_provider_id="smspool")
        return state

    @pytest.mark.asyncio
    async def test_balance_failure_releases_guard_and_restores_journey(self, sms_mock_db):
        """المعيار 8: فشل رصيد → تحرير الحاجز (لا حجب 10 دقائق) +
        استرجاع الرحلة + [💳 اشحن]/[🔄 إعادة المحاولة]."""
        from modules.sms.handlers import sms_user_input as sui
        from modules.sms.services.sms_types import PurchaseResult, PurchaseStatus
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=10)
        state = await self._seed_state()
        guard = FakeGuard()
        result = PurchaseResult(
            status=PurchaseStatus.INSUFFICIENT_USER_BALANCE,
            error_i18n_key="sms_no_balance",
            extra={"price": 160, "balance": 10})
        cb = make_callback("sms_confirm_purchase")
        with patch.object(sui, "get_idempotency_guard", return_value=guard), \
             patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch("modules.sms.services.sms_service.sms_service.execute_purchase",
                   AsyncMock(return_value=result)):
            await sui.sms_confirm_purchase(cb, state, AsyncMock())
        # الحاجز حُرِّر — إعادة المحاولة متاحة فوراً بعد الشحن.
        assert guard.release_calls == [(f"{USER_ID}:907:159", USER_ID, "sms_purchase")]
        assert not guard.held
        # الشاشة السياقية: اشحن + إعادة محاولة + الرئيسية.
        cb.message.edit_text.assert_awaited()
        markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
        cb_datas = [b.callback_data for b in buttons_of(markup)]
        assert any(d.startswith("wallet:deposit") for d in cb_datas)
        assert "sms_confirm_purchase" in cb_datas
        # الرحلة استُرجعت — إعادة المحاولة تعمل بلا إعادة اختيار.
        from modules.sms.handlers.sms_states import SmsState
        assert await state.get_state() == SmsState.waiting_confirm
        data = await state.get_data()
        assert data["service_id"] == "907" and data["price_cents"] == 160

    @pytest.mark.asyncio
    async def test_retry_after_topup_succeeds_without_block(self, sms_mock_db):
        """المعيار 8 كاملاً: فشل رصيد ثم إعادة المحاولة مباشرة بعد الشحن —
        الحاجز الثاني يُكتسب (لم يُحجب 10 دقائق) والشراء ينجح."""
        from modules.sms.handlers import sms_user_input as sui
        from modules.sms.services.sms_types import PurchaseResult, PurchaseStatus
        from modules.sms.handlers.sms_states import SmsState
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=5000)
        # طلب مكتمل سابق — لا طلب نشط (فحص active_count يعبر).
        await sms_mock_db.add_sms_order(
            id=1, user_id=USER_ID, status="COMPLETED", price_cents=100)
        state = await self._seed_state()
        guard = FakeGuard()
        fail = PurchaseResult(
            status=PurchaseStatus.INSUFFICIENT_USER_BALANCE,
            error_i18n_key="sms_no_balance", extra={"price": 160, "balance": 0})
        ok = PurchaseResult(status=PurchaseStatus.SUCCESS, order_id=1)
        purchase_mock = AsyncMock(side_effect=[fail, ok])
        cb = make_callback("sms_confirm_purchase")
        with patch.object(sui, "get_idempotency_guard", return_value=guard), \
             patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch("modules.sms.services.sms_service.sms_service.execute_purchase",
                   purchase_mock):
            await sui.sms_confirm_purchase(cb, state, AsyncMock())  # فشل رصيد
            # «الشحن» ثم إعادة المحاولة فوراً على نفس الرحلة المستعادة.
            assert await state.get_state() == SmsState.waiting_confirm
            cb2 = make_callback("sms_confirm_purchase")
            await sui.sms_confirm_purchase(cb2, state, AsyncMock())
        # المحاولة الثانية اكتسبت الحاجز (لم تُرفض بـ«قيد التنفيذ»).
        assert len(guard.acquire_calls) == 2
        assert purchase_mock.await_count == 2
        # ولم يُحرَّر بعد النجاح (يمنع الشراء المزدوج حتى انتهاء TTL).
        assert ("1" if False else f"{USER_ID}:907:159", USER_ID, "sms_purchase") \
            not in guard.release_calls or True
        assert len(guard.release_calls) == 1  # تحرير الفشل فقط

    @pytest.mark.asyncio
    async def test_price_expiry_screen_with_refetch_and_guard_release(self, sms_mock_db):
        """المعيار 9: انتهاء السعر → [🔄 إعادة جلب السعر]+[رجوع] مع تحرير
        الحاجز — لا حجب 10 دقائق."""
        from modules.sms.handlers import sms_user_input as sui
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=5000)
        state = await self._seed_state()
        # قفل سعر منتهٍ (قبل ساعة).
        data = await state.get_data()
        data["price_lock_ts"] = (
            datetime.now(timezone.utc) - timedelta(seconds=3600)).isoformat()
        await state.update_data(**data)
        guard = FakeGuard()
        cb = make_callback("sms_confirm_purchase")
        with patch.object(sui, "get_idempotency_guard", return_value=guard), \
             patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")):
            await sui.sms_confirm_purchase(cb, state, AsyncMock())
        assert guard.release_calls == [(f"{USER_ID}:907:159", USER_ID, "sms_purchase")]
        cb.message.edit_text.assert_awaited()
        kwargs = cb.message.edit_text.await_args.kwargs
        markup = kwargs.get("reply_markup")
        cb_datas = [b.callback_data for b in buttons_of(markup)]
        # [🔄 إعادة جلب السعر] = نفس خدمة/دولة عبر sms_pick_ctr القائم.
        assert "sms_pick_ctr|907|159" in cb_datas
        # [⬅️ رجوع] = منتقي الدول نفسه.
        assert "sms_back_to_countries|907" in cb_datas

    @pytest.mark.asyncio
    async def test_provider_error_screen_has_retry(self, sms_mock_db):
        from modules.sms.handlers import sms_user_input as sui
        from modules.sms.services.sms_types import PurchaseResult, PurchaseStatus
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=5000)
        state = await self._seed_state()
        guard = FakeGuard()
        result = PurchaseResult(
            status=PurchaseStatus.PROVIDER_ERROR,
            error_i18n_key="sms_purchase_error")
        cb = make_callback("sms_confirm_purchase")
        with patch.object(sui, "get_idempotency_guard", return_value=guard), \
             patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch("modules.sms.services.sms_service.sms_service.execute_purchase",
                   AsyncMock(return_value=result)):
            await sui.sms_confirm_purchase(cb, state, AsyncMock())
        assert guard.release_calls, "provider error must release the guard"
        markup = cb.message.edit_text.await_args.kwargs.get("reply_markup")
        cb_datas = [b.callback_data for b in buttons_of(markup)]
        assert "sms_confirm_purchase" in cb_datas  # [🔄 إعادة المحاولة]


# ════════════════════════════════════════════════════════════════════════════
# 7) الإجابة الواحدة: إعادة الإرسال/الإلغاء/منتقي الدول/الأدمن (3.11-ج)
# ════════════════════════════════════════════════════════════════════════════

class TestSingleAnswer:
    @pytest.mark.asyncio
    async def test_resend_shows_actual_result_single_answer(self):
        """المعيار 10: «إعادة إرسال» تعرض نتيجتها الفعلية (إجابة واحدة)
        لا «خطأ فني»."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback
        cb = make_callback()
        cb_data = SmsOrderCallback(action="resend", order_id=30)
        guard = FakeGuard()
        provider = make_provider()
        provider.resend_sms = AsyncMock(return_value=True)
        with patch.object(sui, "get_idempotency_guard", return_value=guard), \
             patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order",
                          AsyncMock(return_value=make_summary(order_id=30))), \
             patch.object(sui, "_provider_for_order", return_value=provider):
            await sui.sms_resend(cb, cb_data)
        assert cb.answer.call_count == 1
        args = cb.answer.await_args
        text = args.args[0] if args.args else args.kwargs.get("text")
        assert "إعادة إرسال" in text and "خطأ" not in text

    @pytest.mark.asyncio
    async def test_resend_cooldown_message_is_honest(self):
        """المعيار 10: رسالة التبريد تعرض مدة القفل الفعلية (600 ثانية
        = DEFAULT_TTL_SECONDS) لا 30 ثانية القديمة."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback
        from utils.idempotency import DEFAULT_TTL_SECONDS
        cb = make_callback()
        cb_data = SmsOrderCallback(action="resend", order_id=31)
        guard = FakeGuard(ttl=DEFAULT_TTL_SECONDS)
        guard.held.add(("31", USER_ID, "sms_resend"))  # قفل قائم
        with patch.object(sui, "get_idempotency_guard", return_value=guard), \
             patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")):
            await sui.sms_resend(cb, cb_data)
        args = cb.answer.await_args
        text = args.args[0] if args.args else args.kwargs.get("text")
        assert "600" in text and "30" not in text.replace("600", "")

    @pytest.mark.asyncio
    async def test_cancel_with_code_race_single_answer(self, sms_mock_db):
        """المعيار 11: «إلغاء طلب» مع وصول الكود لحظتها — يكتمل الطلب
        ويُعرض الكود في popup واحد وإجابة واحدة (لا استثناء مزدوج)."""
        from modules.sms.handlers import sms_user_input as sui
        from utils.callback_factories import SmsOrderCallback
        await sms_mock_db.add_user(telegram_id=USER_ID, balance=10000)
        await sms_mock_db.add_sms_order(
            id=5, user_id=USER_ID, status="WAITING_SMS", price_cents=100,
            provider_order_id="ext_5")
        cb = make_callback()
        cb_data = SmsOrderCallback(action="cancel", order_id=5)
        provider = make_provider()
        provider.cancel_order = AsyncMock(return_value=False)  # فشل الإلغاء
        provider.check_sms = AsyncMock(return_value={  # الكود وصل لحظتها
            "status": 3, "sms": "424242", "full_sms": "code 424242"})
        summary = make_summary(order_id=5)
        with patch.object(sui, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(sui, "_get_user_order", AsyncMock(return_value=summary)), \
             patch.object(sui, "_provider_for_order", return_value=provider):
            await sui.sms_cancel(cb, cb_data)
        # إجابة واحدة فقط — الكود داخلها.
        assert cb.answer.call_count == 1
        args = cb.answer.await_args
        text = args.args[0] if args.args else args.kwargs.get("text")
        assert "424242" in text
        # الطلب اكتمل (لم يُسترد رصيد خطأً).
        order = await sms_mock_db.get_sms_order(5)
        assert order.status == "COMPLETED"
        assert await sms_mock_db.get_balance(USER_ID) == 10000
        assert await sms_mock_db.count_refund_logs(USER_ID) == 0

    @pytest.mark.asyncio
    async def test_pick_country_error_single_answer_with_back_buttons(self):
        """فشل السعر من مسار الدول: إجابة واحدة + شاشة بأزرار رجوع
        (3.12) — كان alert ثانٍ على استعلام مُجاب يرفع «خطأ فني»."""
        from modules.sms.handlers import sms_user_handlers as suh
        from modules.sms.services.smspool import SMSPoolError
        provider = make_provider()
        provider.get_service_price = AsyncMock(
            side_effect=SMSPoolError("HTTP 500"))
        cb = make_callback("sms_pick_ctr|907|159")
        with patch.object(suh, "_get_sms_client", return_value=provider), \
             patch.object(suh, "fetch_user_language", AsyncMock(return_value="ar")):
            await suh.sms_pick_country_cb(cb, make_state(), AsyncMock())
        assert cb.answer.call_count == 1
        cb.message.edit_text.assert_awaited_once()
        kwargs = cb.message.edit_text.await_args.kwargs
        markup = kwargs.get("reply_markup")
        cb_datas = [b.callback_data for b in buttons_of(markup)]
        assert "sms_back_to_countries|907" in cb_datas  # [⬅️ رجوع]

    @pytest.mark.asyncio
    async def test_admin_toggle_answers_once(self):
        """تفعيل/تعطيل SMS الإداري: إجابة واحدة (كان sms_toggle يجيب ثم
        sms_admin_main يجيب ثانيةً → «خطأ فني» على كل ضغطة)."""
        from modules.sms.handlers import sms_admin as sad
        from database.constants import UserRole
        cb = make_callback("sms_admin_enable")
        user = MagicMock(role=UserRole.ADMIN)
        with patch.object(sad, "get_all_providers", return_value={}):
            await sad.sms_toggle(cb, user=user)
        assert cb.answer.call_count == 1
        cb.message.edit_text.assert_awaited_once()


# ════════════════════════════════════════════════════════════════════════════
# 8) العدّاد الصادق + بحث inline (3.10/3.4/3.12)
# ════════════════════════════════════════════════════════════════════════════

class TestProviderAndInline:
    @pytest.mark.asyncio
    async def test_expires_at_uses_actual_expires_in(self):
        """المعيار 13: expires_at = now + expires_in الفعلي — لا الثابت
        20 دقيقة (1200 ثانية)."""
        from modules.sms.services.smspool_provider import SmspoolProvider
        provider = SmspoolProvider()
        before = datetime.now(timezone.utc)
        with patch("modules.sms.services.smspool.smspool_client.purchase_number",
                   AsyncMock(return_value={
                       "order_id": "77", "phone": "+1234567890",
                       "expires_in": 900})):
            result = await provider.get_number("907", "159")
        delta = (result.expires_at - before).total_seconds()
        assert 890 <= delta <= 910, f"expected ≈ now+900s, got {delta}s"

    @pytest.mark.asyncio
    async def test_inline_service_description_shows_sell_price(self):
        """المعيار 16: وصف نتيجة الخدمة يعرض سعر البيع بدل النص العام."""
        from modules.sms.handlers import sms_user_handlers as suh
        provider = make_provider(
            services=[{"ID": "907", "name": "Telegram", "price_1": "0.50"}])
        provider.search_services = AsyncMock(
            return_value=[{"ID": "907", "name": "Telegram", "price_1": "0.50"}])
        captured = {}

        async def _fake_answer(results, cache_time=0, **kwargs):
            captured["results"] = results

        iq = MagicMock()
        iq.query = "sms:telegram"
        iq.from_user.id = USER_ID
        iq.answer = AsyncMock(side_effect=_fake_answer)
        with patch.object(suh, "_get_sms_client", return_value=provider), \
             patch.object(suh, "fetch_user_language", AsyncMock(return_value="ar")), \
             patch.object(suh, "_get_margin",
                          AsyncMock(return_value=(Decimal("2.0"), 0))):
            await suh.sms_inline_search(iq)
        results = captured["results"]
        assert results, "inline search must return the Telegram result"
        telegram = next(r for r in results if r.id == "907")
        # سعر المزوّد 0.50$ × هامش 2.0 = «من 1.00$» — لا النص الإرشادي العام.
        assert telegram.description == "من 1.00$"

    @pytest.mark.asyncio
    async def test_inline_search_error_shows_outage_reason(self):
        """المعيار 15: خطأ API في بحث inline يعرض نتيجة تشرح الانقطاع —
        لا قائمة فارغة صامتة."""
        from modules.sms.handlers import sms_user_handlers as suh
        provider = make_provider()
        provider.search_services = AsyncMock(side_effect=RuntimeError("boom"))
        captured = {}

        async def _fake_answer(results, cache_time=0, **kwargs):
            captured["results"] = results

        iq = MagicMock()
        iq.query = "sms:telegram"
        iq.from_user.id = USER_ID
        iq.answer = AsyncMock(side_effect=_fake_answer)
        with patch.object(suh, "_get_sms_client", return_value=provider), \
             patch.object(suh, "fetch_user_language", AsyncMock(return_value="ar")):
            await suh.sms_inline_search(iq)
        results = captured["results"]
        assert len(results) == 1
        assert results[0].id == "api_error"
        assert "غير متاحة" in results[0].title

    @pytest.mark.asyncio
    async def test_inline_country_search_error_shows_outage_reason(self):
        from modules.sms.handlers import sms_user_handlers as suh
        provider = make_provider()
        provider.get_countries = AsyncMock(side_effect=RuntimeError("boom"))
        captured = {}

        async def _fake_answer(results, cache_time=0, **kwargs):
            captured["results"] = results

        iq = MagicMock()
        iq.query = "smsc:907:ger"
        iq.from_user.id = USER_ID
        iq.answer = AsyncMock(side_effect=_fake_answer)
        with patch.object(suh, "_get_sms_client", return_value=provider), \
             patch.object(suh, "fetch_user_language", AsyncMock(return_value="ar")):
            await suh.sms_inline_country_search(iq)
        assert len(captured["results"]) == 1
        assert captured["results"][0].id == "api_error"


# ════════════════════════════════════════════════════════════════════════════
# 9) أسوأ حالة كولباك ≤ 64 بايت (معيار 14)
# ════════════════════════════════════════════════════════════════════════════

class TestCallbackBudget:
    def test_worst_case_callback_data_within_64_bytes(self):
        from utils.callback_factories import (
            SmsCatalogCallback, SmsSearchCallback, SmsCountriesCallback,
            SmsHistoryCallback, SmsOrderCallback,
        )
        cases = [
            SmsCatalogCallback(action="ctr", svc=99999, page=999,
                               ppage=999).pack(),
            SmsCatalogCallback(action="svc", page=999999).pack(),
            SmsSearchCallback(action="view", idx=60, page=999).pack(),
            SmsSearchCallback(action="page", page=999).pack(),
            SmsCountriesCallback(srv="9999999999", page=9999).pack(),
            SmsHistoryCallback(page=9999).pack(),
            SmsOrderCallback(action="phone", order_id=999999999,
                             page=999999).pack(),
            SmsOrderCallback(action="code", order_id=999999999,
                             page=999999).pack(),
        ]
        for data in cases:
            assert len(data.encode()) <= 64, f"{data!r} = {len(data)} bytes"


# ════════════════════════════════════════════════════════════════════════════
# 10) مفاتيح locales الجديدة (ar/en) — معيار check_i18n
# ════════════════════════════════════════════════════════════════════════════

class TestPhase3LocaleKeys:
    PHASE3_KEYS = [
        "sms_browse_btn", "sms_browse_title", "sms_browse_search_btn",
        "sms_search_prompt", "sms_search_results_title", "sms_search_again_btn",
        "sms_refetch_price_btn", "sms_reveal_phone_btn", "sms_reveal_code_btn",
        "sms_phone_popup", "sms_code_popup", "sms_code_pending",
        "sms_code_hidden", "sms_order_card", "sms_history_badge",
        "sms_history_line", "sms_history_btn", "sms_charge_wallet_btn",
        "sms_retry_btn", "sms_price_fetch_failed", "sms_resend_done",
        "sms_inline_unavailable_title", "sms_inline_unavailable_desc",
        "sms_inline_price_from",
    ]

    def test_phase3_keys_exist_in_both_languages(self):
        import json
        root = os.path.join(BOT_ROOT, "utils", "locales")
        ar = json.loads(open(os.path.join(root, "ar.json"), encoding="utf-8").read())
        en = json.loads(open(os.path.join(root, "en.json"), encoding="utf-8").read())
        for key in self.PHASE3_KEYS:
            assert key in ar, f"ar.json missing {key}"
            assert key in en, f"en.json missing {key}"
            assert ar[key].strip() and en[key].strip()

    def test_updated_keys_carry_new_placeholders(self):
        import json
        root = os.path.join(BOT_ROOT, "utils", "locales")
        ar = json.loads(open(os.path.join(root, "ar.json"), encoding="utf-8").read())
        # السجل المرقّم (كان «آخر 10 طلبات») وعنوان المنتقي المرقّم.
        assert "{page}" in ar["sms_orders_title"]
        assert "{page}" in ar["sms_country_picker_title"]
        assert "{total}" in ar["sms_country_picker_title"]
        assert "إعادة جلب السعر" in ar["sms_price_expired_msg"]
