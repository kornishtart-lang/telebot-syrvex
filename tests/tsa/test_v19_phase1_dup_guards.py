"""tests/tsa/test_v19_phase1_dup_guards.py — [V19/PHASE_1 — O-3 · O-5]

حصنات الازدواج الثلاث (D-1) + debounce الأزرار المالية (D-3/D-12):

  1. process_deposit_approval برقم صريح: external_tx_id يُسجَّل من الرقم
     (كان NULL فيسجل نفس التحويل مرتين — ثقب B-2).
  2. نفس الرقم على صفين → الفائز واحد فقط (رفض صريح «مقيّدة بالإيداع #N»).
  3. صف TSA بلا رقم وبلا تخطٍّ → رفض الاعتماد (يلزم الرقم أو ⏭ الصريح).
  4. allow_no_tx=True (تخطٍّ موثّق) يمر.
  5. سباق اعتمادين متزامنين على نفس الصف → قيد واحد (مطالبة ذرية قائمة).
  6. ThrottleFinancialMiddleware: ضغطتان متتاليتان ≤3ث → تنفيذ واحد
     + toast «⏳ جارٍ التنفيذ…».
  7. extract_tx_from_marker يبصر UNDERPAID|min_auto|{claimed}|{tx}
     (parts[3]) — علامة الحد الأدنى تحمل العملية في موضع الرابع.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("BOT_TOKEN", "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("ADMIN_IDS", "12345")
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("LOG_CHANNEL_ID", "0")
# [V19-DEV] ملف مستقل يُمحى قبل كل اختبار وبعده — كان يبقى بين التشغيلات
# فيفجر الإنشاء الثاني بـ UNIQUE (users.telegram_id) — نفس عرف الجذر
# conftest (إسقاط/إنشاء لكل اختبار) لكن على ملف مستقل لهذه الوحدة حصراً.
_DB_FILE = Path(__file__).resolve().parent.parent.parent / "test_v19_phase1.db"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///test_v19_phase1.db"

from database.constants import DepositStatus  # noqa: E402
from database.repositories.tsa_deposits_repository import (  # noqa: E402
    extract_tx_from_marker,
)
from database.repositories.wallet_repository import WalletRepository  # noqa: E402
from middlewares.throttle_financial import (  # noqa: E402
    DEBOUNCE_SECONDS,
    PROTECTED_ACTION_PREFIXES,
    ThrottleFinancialMiddleware,
    _matches,
)


@pytest.fixture
async def db():
    # [V19-DEV] قاعدة نظيفة لكل اختبار (ملف مستقل يُمحى قبل/بعد — كان
    # يلوّث الاختبارات التالية له فيفسدها بـ UNIQUE).
    if _DB_FILE.exists():
        _DB_FILE.unlink()
    from database.manager import DatabaseManager
    mgr = DatabaseManager(os.environ["DATABASE_URL"])
    await mgr.init_db()
    yield mgr
    await mgr.close()
    if _DB_FILE.exists():
        _DB_FILE.unlink()


async def _mk_user(mgr, telegram_id: int, username: str):
    """[V19-DEV] مستخدم حتمي — deposit.user_id يُعامَل كـ telegram_id في
    update_balance (User.telegram_id == target_uid) فلازم أن يطابق."""
    from database.models import User
    async with mgr.get_session() as s:
        s.add(User(telegram_id=telegram_id, username=username,
                   first_name="U", balance=0, role="user", language="ar"))
        await s.commit()


async def _mk_deposit(mgr, user_id: int, provider="tsa_syriatel", amount=400,
                      marker=None, tx=None):
    """[V19-DEV] user_id صريح (telegram_id لمستخدم موجود) — كان id(mgr)%7
    غير حتمي ففشل الائتمان «المستخدم غير موجود» عشوائياً."""
    dep = await mgr.get_or_create_auto_deposit(
        user_id=user_id, provider=provider,
        amount_cents=amount, method_name="syriatel_cash",
        currency="SYP", raw_amount_text="50000",
        fx_rate_pinned="125.0")
    if marker:
        await mgr.mark_deposit_queue_reason(dep.id, marker)
    return dep


# ── 1) الرقم الصريح يُسجَّل في external_tx_id ──────────────────────────────
@pytest.mark.asyncio
async def test_explicit_tx_registered(db, monkeypatch):
    from services.wallet_service import wallet_service  # noqa: F401
    await _mk_user(db, 555001, "u1")
    dep = await _mk_deposit(db, user_id=555001)
    repo = WalletRepository(db)
    ok, msg = await repo.process_deposit_approval(
        dep.id, 400, 555001, tx_ref="288100001")
    assert ok, msg
    row = await db.get_pending_deposit(dep.id)
    assert row.status == DepositStatus.COMPLETED
    assert row.external_tx_id == "288100001"


# ── 2) نفس الرقم على صفين → الثاني مرفوض صراحة ───────────────────────────
@pytest.mark.asyncio
async def test_dup_tx_rejected_with_row_number(db):
    # [V19-DEV] مستخدمان مختلفان → صفان مستقلان فعلاً (get_or_create يعيد
    # استخدام صف PENDING الواحد لنفس المستخدم/المزوّد — عقد D6 القائم).
    await _mk_user(db, 555002, "u2")
    await _mk_user(db, 555012, "u2b")
    dep1 = await _mk_deposit(db, user_id=555002)
    dep2 = await _mk_deposit(db, user_id=555012)
    repo = WalletRepository(db)
    ok1, _ = await repo.process_deposit_approval(
        dep1.id, 400, 555002, tx_ref="777000111")
    assert ok1
    ok2, msg2 = await repo.process_deposit_approval(
        dep2.id, 300, 555002, tx_ref="777000111")
    assert not ok2
    assert f"#{dep1.id}" in str(msg2), "يجب أن يسمّي الرسالة رقم الصف المقيّد"
    row2 = await db.get_pending_deposit(dep2.id)
    assert row2.status == DepositStatus.PENDING  # لم يُمسّ


# ── 3) صف TSA بلا رقم وبلا تخطٍّ → رفض ───────────────────────────────────
@pytest.mark.asyncio
async def test_tsa_row_requires_tx(db):
    await _mk_user(db, 555003, "u3")
    dep = await _mk_deposit(db, user_id=555003)  # بلا علامة = لا marker_tx
    repo = WalletRepository(db)
    ok, msg = await repo.process_deposit_approval(dep.id, 400, 555003)
    assert not ok
    assert "رقم العملية" in str(msg)
    row = await db.get_pending_deposit(dep.id)
    assert row.status == DepositStatus.PENDING


# ── 4) التخطي الصريح الموثّق يمر ─────────────────────────────────────────
@pytest.mark.asyncio
async def test_allow_no_tx_skip_passes(db):
    await _mk_user(db, 555004, "u4")
    dep = await _mk_deposit(db, user_id=555004)
    repo = WalletRepository(db)
    ok, msg = await repo.process_deposit_approval(
        dep.id, 400, 555004, allow_no_tx=True)
    assert ok, msg
    row = await db.get_pending_deposit(dep.id)
    assert row.status == DepositStatus.COMPLETED
    assert row.external_tx_id is None  # تخطٍّ موثّق — بلا مرجع


# ── 5) علامة TSAV تحمل الرقم → الحرس يبصرها (لا حاجة لرقم صريح) ─────────
@pytest.mark.asyncio
async def test_tsav_marker_carries_tx(db):
    await _mk_user(db, 555005, "u5")
    dep = await _mk_deposit(db, user_id=555005,
                            marker="TSAV|over_cap|5000|999000111")
    repo = WalletRepository(db)
    ok, msg = await repo.process_deposit_approval(dep.id, 500, 555005)
    assert ok, msg
    row = await db.get_pending_deposit(dep.id)
    assert row.external_tx_id == "999000111"


# ── 6) سباق اعتمادين متزامنين على نفس الصف → قيد واحد ────────────────────
@pytest.mark.asyncio
async def test_concurrent_approvals_single_credit(db):
    from database.repositories.wallet_repository import WalletRepository as WR
    await _mk_user(db, 555006, "u6")
    dep = await _mk_deposit(db, user_id=555006,
                            marker="TSAV|over_cap|5000|555000111")
    repo = WR(db)
    results = await asyncio.gather(
        repo.process_deposit_approval(dep.id, 500, 555006, tx_ref="555000111"),
        repo.process_deposit_approval(dep.id, 500, 555006, tx_ref="555000111"),
        return_exceptions=True)
    oks = [r[0] for r in results if isinstance(r, tuple)]
    assert oks.count(True) == 1, f"expected single winner, got {results}"


# ── 7) extract: UNDERPAID|min_auto|{claimed}|{tx} ──────────────────────────
def test_extract_underpaid_min_marker():
    assert extract_tx_from_marker(
        "UNDERPAID|min_auto|50000|288100001") == "288100001"
    assert extract_tx_from_marker("TXTRY|1234") == "1234"
    assert extract_tx_from_marker("TSAV|over_cap|5000|999") == "999"
    assert extract_tx_from_marker("") == ""
    assert extract_tx_from_marker(None) == ""


# ── 8) debounce الميدلوير ────────────────────────────────────────────────
class _Cb:
    def __init__(self, data):
        self.data = data
        self.answered = []

    async def answer(self, text=None, **kw):
        self.answered.append(text)
        return True


class _Ev:
    def __init__(self, data, uid=42):
        self.data = data
        self.from_user = type("U", (), {"id": uid})()
        self.answered = []  # [V19-DEV] كان ينقص الكائن فيفطر الحارسة 8

    async def answer(self, text=None, **kw):
        self.answered.append(text)
        return True


def test_matches_protected_prefixes():
    assert _matches("dep_admin:approve:123")
    assert _matches("dep_admin:approve_tx_ask:9")
    assert _matches("dep_admin:reject:7")
    assert _matches("tsaadm:retry:5")
    assert not _matches("tsaadm:pending:0")
    assert not _matches("wallet:main")
    assert not _matches(None)


@pytest.mark.asyncio
async def test_throttle_second_click_dropped(monkeypatch):
    mw = ThrottleFinancialMiddleware()
    calls = []

    async def handler(event, data):
        calls.append(event.data)
        return "done"

    monkeypatch.setattr(
        "middlewares.throttle_financial.time.monotonic",
        lambda: 1000.0)
    ev1 = _Ev("dep_admin:approve:5")
    r1 = await mw(handler, ev1, {})
    assert r1 == "done" and calls == ["dep_admin:approve:5"]
    # بعد ثانيتين (< 3ث) — نفس الأدمن/الكولباك: تُسقط مع toast
    monkeypatch.setattr(
        "middlewares.throttle_financial.time.monotonic",
        lambda: 1002.0)
    ev2 = _Ev("dep_admin:approve:5")
    r2 = await mw(handler, ev2, {})
    assert r2 is None and calls == ["dep_admin:approve:5"]
    assert ev2.answered and "جارٍ التنفيذ" in ev2.answered[0]
    # أدمن مختلف — لا يُخنق
    ev3 = _Ev("dep_admin:approve:5", uid=43)
    r3 = await mw(handler, ev3, {})
    assert r3 == "done"
    # غير محمي — يمر
    ev4 = _Ev("tsaadm:pending:1")
    r4 = await mw(handler, ev4, {})
    assert r4 == "done"


def test_debounce_seconds_and_prefixes_contract():
    assert DEBOUNCE_SECONDS == 3.0
    assert "dep_admin:approve" in PROTECTED_ACTION_PREFIXES
    assert "dep_admin:reject" in PROTECTED_ACTION_PREFIXES
