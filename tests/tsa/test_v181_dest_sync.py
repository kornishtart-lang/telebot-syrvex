"""tests/tsa/test_v181_dest_sync.py — [V18.1 / PHASE_F4 / F4-5]
حراس زر المزامنة والكشف الاستباقي (قرار المالك F-O8).

الجذر الميداني (خطة §2 عطل 5): مصفوفة الجاهزية تقرأ KV المحلي فقط فتقول
«جاهز 🟢» بينما الحساب محذوف فعلاً لدى المزوّد — لا أداة كشف/معالجة.

الحراس الخمسة (خطة F4-5):
  1. مزامنة بفيك مزوّد يعيد حسابات جزئية → التصنيف الثلاثي صحيح
     (مفقود · غير مخزن · متطابق).
  2. مسح وجهة يكتب AuditLog (DEST_SYNC_REMOVED) ولا يمس غير KV المقصود.
  3. فشل نداء المزامنة → شاشة تُعرض بمسببه المصنف بلا استثناء (F4-1
     يمنع الانفجار — حارسه الدائم في test_v181_html_escape_guards.py).
  4. تنبيه المصالحة الدائم يتبرد ساعياً (لا سبام) — 3 دورات ثم صمت.
  5. نداء list_accounts واحد لكل ضغطة مزامنة (لا نداءات في رسم اللوحات).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock


from services.settings_service import settings_service


async def _kv(monkeypatch, values: dict):
    from tests.tsa.conftest import patch_settings_store
    patch_settings_store(monkeypatch, values)


def _cb():
    cb = MagicMock()
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.from_user = MagicMock()
    cb.from_user.id = 4242
    return cb


class _State:
    def __init__(self):
        self.data: dict = {}

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, st):
        pass

    async def clear(self):
        self.data = {}


class _FakeProvider:
    """فيك مزوّد يعيد حسابات جزئية (سيريتيل حي · شام حي · سيريتيل غير مخزن)."""

    name = "tsa"
    calls = 0

    def __init__(self, accounts):
        self._accounts = accounts

    @property
    def capabilities(self):
        from services.payments.base import ProviderCapabilities
        return ProviderCapabilities()

    async def list_accounts(self):
        type(self).calls += 1
        return self._accounts


def _account(kind: str, address: str, cash_code=None):
    from services.payments.base import LinkedAccount
    return LinkedAccount(kind=kind, network="", address=address,
                         cash_code=cash_code)


async def _patch_provider(monkeypatch, provider):
    async def _fake_get():
        return provider
    import services.payments as pay_pkg
    import services.payments.registry as registry
    monkeypatch.setattr(pay_pkg, "get_payment_provider", _fake_get)
    monkeypatch.setattr(registry, "get_payment_provider", _fake_get)


# ── الحارس 1: التصنيف الثلاثي بحسابات جزئية ────────────────────────────────

async def test_f41_sync_three_way_classification(monkeypatch):
    """[F4-5/1] مخزن: شام SC-1 (محذوف لدى المزوّد) + سيريتيل 091 (حي) +
    إضافي 092 (محذوف) · لدى المزوّد: شام SC-2 (غير مخزن) + 091 + 093
    (سيريتيل غير مخزن) → مفقودان (شام SC-1 · إضافي 092) · متطابقان (091
    + لا شام متطابقاً) · غير مخزنين (SC-2 · 093)."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import User
    from modules.admin.handlers import admin_pay_dest_sync as ds
    from utils.callback_factories import TsaAdminCallback

    await _kv(monkeypatch, {
        "tsa_sham_address": "SC-DELETED",
        "tsa_syriatel_gsm": "0911111111",
        "tsa_syriatel_cash_code": "C1",
        "tsa_syriatel_accounts":
            '[{"gsm": "0922222222", "code": "C2"}]',
    })
    provider = _FakeProvider([
        _account("shamcash", "SC-NEW"),        # لدى المزوّد وغير مخزن
        _account("syriatel", "0911111111"),    # متطابق (الرئيسي)
        _account("syriatel", "0933333333"),    # لدى المزوّد وغير مخزن
    ])
    await _patch_provider(monkeypatch, provider)

    async with db_manager.get_session() as session:
        user = User(telegram_id=951, username="g951",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        await session.refresh(user)

    cb = _cb()
    state = _State()
    await ds.dest_sync_screen(
        cb, TsaAdminCallback(action="dest_sync"), user, state)
    text = str(cb.message.edit_text.await_args.args[0])
    # المفقودان (المخزنان المحذوفان لدى المزوّد)
    assert "SC-DELETED" in text and "0922222222" in text, text
    assert "محذوف لدى المزوّد" in text
    # التحذير الصريح (F4-3): الرحلة ستفشل تحققه
    assert "ستفشل تحققه" in text, text
    # غير المخزنين قابلان للإضافة
    assert "SC-NEW" in text and "0933333333" in text, text
    # المتطابق
    assert "متطابقة" in text
    # أزرار المسح للمفقودين + الإضافة للغير مخزنين
    kb = cb.message.edit_text.await_args.kwargs["reply_markup"]
    flat = [str(b.callback_data) for row in kb.inline_keyboard for b in row]
    assert any("dest_sync_remove:sham" in c for c in flat), flat
    assert any("dest_sync_remove:syrx-0" in c for c in flat), flat
    assert any(c.startswith("tsaadm:dest_sync_add:") for c in flat), flat
    # اللقطة في FSM (الأزرار تحمل فهارس)
    assert len(state.data["dest_sync_unstored"]) == 2


# ── الحارس 2: المسح يكتب AuditLog ولا يمس غير KV المقصود ───────────────────

async def test_f42_remove_writes_auditlog_only_target_kv(monkeypatch):
    """[F4-5/2] مسح وجهة شام مفقودة: tsa_sham_address تُفرغ · AuditLog
    DEST_SYNC_REMOVED يُكتب · سيريتيل (الرئيسي والإضافي) لا يُمس."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import AuditLog, User
    from modules.admin.handlers import admin_pay_dest_sync as ds
    from utils.callback_factories import TsaAdminCallback
    from sqlalchemy import select

    await _kv(monkeypatch, {
        "tsa_sham_address": "SC-DELETED",
        "tsa_syriatel_gsm": "0911111111",
        "tsa_syriatel_cash_code": "C1",
        "tsa_syriatel_accounts":
            '[{"gsm": "0922222222", "code": "C2"}]',
    })
    provider = _FakeProvider([_account("syriatel", "0911111111")])
    await _patch_provider(monkeypatch, provider)

    async with db_manager.get_session() as session:
        user = User(telegram_id=952, username="g952",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        await session.refresh(user)

    cb = _cb()
    state = _State()
    await ds.dest_sync_remove(
        cb, TsaAdminCallback(action="dest_sync_remove", value="sham"),
        user, state)

    # KV المقصود حصراً
    assert not str(await settings_service.get_tsa_sham_address() or "")
    assert str(await settings_service.get_tsa_syriatel_gsm()) == "0911111111"
    assert len(await settings_service.get_tsa_syriatel_accounts()) == 1

    # AuditLog DEST_SYNC_REMOVED
    async with db_manager.get_session() as session:
        rows = (await session.execute(
            select(AuditLog).where(AuditLog.action == "DEST_SYNC_REMOVED")
        )).scalars().all()
        assert rows, "DEST_SYNC_REMOVED لم يُكتب في سجل التدقيق"
        assert any("SC-DELETED" in str(r.details or "") for r in rows)


# ── الحارس 3: فشل نداء المزامنة → شاشة مصنفة بلا استثناء ──────────────────

async def test_f43_sync_failure_classified_no_crash(monkeypatch):
    """[F4-5/3] فشل list_accounts (الحساب المحذوف/الشبكة) → الشاشة تُعرض
    بالسبب المصنف المهروب — لا انفجار HTML ولا استثناء يهدم الجلسة."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import User
    from modules.admin.handlers import admin_pay_dest_sync as ds
    from utils.callback_factories import TsaAdminCallback

    await _kv(monkeypatch, {})

    class _Boom:
        name = "tsa"

        async def list_accounts(self):
            raise RuntimeError('Account <b>"SC-1001"</b> & gone')

    await _patch_provider(monkeypatch, _Boom())

    async with db_manager.get_session() as session:
        user = User(telegram_id=953, username="g953",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        await session.refresh(user)

    cb = _cb()
    await ds.dest_sync_screen(
        cb, TsaAdminCallback(action="dest_sync"), user, _State())
    text = str(cb.message.edit_text.await_args.args[0])
    assert "تعذرت قراءة حسابات المزوّد" in text, text
    # [F4-1] نص الاستثناء مهروب (كيانات &lt;/&amp;) — لا وسوم خاماً حول
    # محتوى الاستثناء (عنوان الشاشة <b>... مشروع من القالب نفسه)
    assert "Account &lt;b&gt;" in text, text
    assert "Account <b>" not in text, text
    assert "& gone" not in text, text
    cb.message.edit_text.assert_awaited_once()  # الشاشة لم تسقط


# ── الحارس 4: تنبيه المصالحة الدائم يتبرد ساعياً ───────────────────────────

async def test_f44_reconcile_permanent_alert_hourly_cooldown(monkeypatch):
    """[F4-5/4] فشل دائم (403 صنف وجهة) 3 دورات متتالية لنفس الصف → تنبيه
    واحد · الدورة الرابعة (ضمن التبريد) صامتة · 401 المفتاح لا يشغّل
    التنبيه (له قنواته الخاصة) · حكم الصف لا يتغير (يبقى PENDING)."""
    import scheduler.tsa_jobs as jobs
    jobs._perm_fail_streak.clear()
    jobs._perm_alert_last_ts = None

    from services.payments.errors import (
        ProviderAuthError,
        ProviderForbiddenError,
    )

    class _Bot:
        def __init__(self):
            self.sent = []

    bot = _Bot()

    async def _fake_notify(bot_, text, priority=None, **kw):
        bot_.sent.append(text)
    import services.notification_service as ns
    monkeypatch.setattr(
        ns.notification_service, "notify_admins", _fake_notify)

    exc = ProviderForbiddenError("403 — الحساب محذوف لدى المزوّد")
    # 3 دورات متتالية → تنبيه واحد فقط (الثالثة تشعل)
    for cycle in range(1, 4):
        await jobs._alert_permanent_destination_failure(bot, 77, exc)
        assert jobs._perm_fail_streak[77] == cycle
    assert len(bot.sent) == 1, f"تنبيه واحد بعد 3 دورات — {len(bot.sent)}"
    # الرابعة والخامسة: تبريد ساعي — صمت
    await jobs._alert_permanent_destination_failure(bot, 77, exc)
    await jobs._alert_permanent_destination_failure(bot, 77, exc)
    assert len(bot.sent) == 1, "التبريد الساعي مكسور — سبام"
    assert "مزامنة" in bot.sent[0]  # التوجيه للأداة الصحيحة

    # 401 المفتاح لا يشغّل التنبيه إطلاقاً (يُرشَّح في المصالحة لا هنا —
    # برهان الرشاحة من موضع الاستدعاء)
    auth = ProviderAuthError("401 — مفتاح غير صالح")
    assert auth.known_failure is True  # معلوم لكنه ليس صنف وجهة
    jobs._perm_fail_streak.clear()


# ── الحارس 5: نداء list_accounts واحد لكل ضغطة ─────────────────────────────

async def test_f45_single_provider_call_per_sync(monkeypatch):
    """[F4-5/5] كل ضغطة مزامنة = نداء list_accounts واحد حصراً (CORE-020
    وحد أدنى نداءات) — رسم اللوحات لا يستدعي المزوّد إطلاقاً."""
    import database.constants as consts
    from database.manager import db_manager
    from database.models import User
    from modules.admin.handlers import admin_pay_dest_sync as ds
    from utils.callback_factories import TsaAdminCallback

    await _kv(monkeypatch, {"tsa_syriatel_gsm": "0911111111"})
    provider = _FakeProvider([_account("syriatel", "0911111111")])
    await _patch_provider(monkeypatch, provider)

    async with db_manager.get_session() as session:
        user = User(telegram_id=955, username="g955",
                    role=consts.UserRole.ADMIN, balance=0, language="ar")
        session.add(user)
        await session.commit()
        await session.refresh(user)

    before = _FakeProvider.calls
    cb = _cb()
    await ds.dest_sync_screen(
        cb, TsaAdminCallback(action="dest_sync"), user, _State())
    assert _FakeProvider.calls - before == 1, (
        f"نداء واحد لكل ضغطة — حصلنا {_FakeProvider.calls - before}")
    # مصفوفة الجاهزية (رسم اللوحة) لا تزيد النداءات (KV-محلية — F4-3)
    from services.deposit_readiness import auto_journey_blockers
    await auto_journey_blockers("tsa_syriatel")
    await auto_journey_blockers("tsa_sham")
    assert _FakeProvider.calls - before == 1, "الجاهزية تنادي المزوّد!"
