"""اختبارات PHASE_11 / MP1 — تقييد كل الحالة المشتركة بالمزود (ADR-0022).

معيارا القبول الحرفيان من أمر العمل:
  (1) مع مزود ALU وحده: كل السلوك كما هو — تغطيه البطارية القائمة بعد
      تحديث اختبارات المعالم للمفاتيح الجديدة (dispatch/health/namecheck/
      monitor/admin_providers/f1).
  (2) اختبار وهمي بمزودين: إيقاف أحدهما لا يوقف الآخر؛ صحة كل منهما
      منفصلة؛ إبطال صحة الأول لا يمس الثاني.

يغطي هذا الملف المعيار (2) كاملاً زائداً رحلات التوافق الخلفي للمفاتيح
(الخط الأحمر PH11-1.2: قراءة جديدة ثم قديمة / إسكات العلم الدائم بتعويض /
زرع عدّاد القديم في الجديد).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import services.provider_dispatch_service as pds
import services.provider_health as health_mod
import services.provider_namecheck as namecheck_mod
from services.providers.base import BaseProvider, PlayerCheckResult


# ── مزودان وهميان (test doubles — المسموح الوحيد في PHASE_11) ──────────────

class StubProvider(BaseProvider):
    """مزود وهمي كامل العقد لاختبار العزل بين مزودين."""

    def __init__(self, provider_id: str, display_name: str,
                 balance: Decimal = Decimal("100")):
        self._pid = provider_id
        self._display = display_name
        self._balance = balance
        self.balance_calls = 0

    @property
    def provider_id(self) -> str:
        return self._pid

    @property
    def display_name(self) -> str:
        return self._display

    async def get_balance(self) -> Decimal:
        self.balance_calls += 1
        return self._balance

    async def check_player(self, game_code, user_id, server_id="",
                           charname=""):
        return PlayerCheckResult(valid=True, nickname="Stub")

    async def create_order(self, *, game_code, denom, user_id, server_id="",
                           charname="", partner_order_id, webhook_url=None):
        raise NotImplementedError

    async def check_status_batch(self, partner_order_ids):
        return {pid: None for pid in partner_order_ids}


class FailingProvider(StubProvider):
    """مزود يفشل فحص الرصيد (فشل تقني — ok=False)."""

    async def get_balance(self) -> Decimal:
        self.balance_calls += 1
        from services.providers import ProviderError
        raise ProviderError("technical failure")


@pytest.fixture
def shared_redis(monkeypatch):
    import fakeredis.aioredis
    import utils.lifecycle as lifecycle
    fake = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(lifecycle, "_g_redis", fake, raising=False)
    yield fake


@pytest.fixture
def prov_a():
    return StubProvider("aluu", "ALU API", Decimal("50"))


@pytest.fixture
def prov_b():
    return StubProvider("provb", "Provider B", Decimal("9"))


def _capture_alerts(monkeypatch) -> list[tuple[str, str]]:
    captured: list[tuple[str, str]] = []

    async def _fake_notify(message, alert_key=None):
        captured.append((alert_key or "", message))

    import services.notification_admin_alerts as alerts_mod
    monkeypatch.setattr(alerts_mod, "_notify_admins_critical_failure",
                        _fake_notify)
    return captured


# ═════════════════════════════════════════════════════════════════════════════
# (2) العزل بين مزودين — علم الإيقاف
# ═════════════════════════════════════════════════════════════════════════════

async def test_pausing_one_provider_does_not_stop_the_other(shared_redis):
    """إيقاف أحدهما لا يوقف الآخر (فخ V2-14: علم عام واحد يوقف الجميع)."""
    await pds.pause_auto_dispatch("aluu", "401 test")
    assert await pds.is_auto_dispatch_paused("aluu") is True
    assert await pds.is_auto_dispatch_paused("provb") is False

    await pds.pause_auto_dispatch("provb", "ip block")
    assert await pds.is_auto_dispatch_paused("aluu") is True
    assert await pds.is_auto_dispatch_paused("provb") is True

    await pds.resume_auto_dispatch("aluu")
    assert await pds.is_auto_dispatch_paused("aluu") is False
    assert await pds.is_auto_dispatch_paused("provb") is True  # لم يُمس


async def test_pause_keys_follow_adr_template(shared_redis):
    """المفاتيح على القالب: dispatch_paused:{pid} — لا مفتاح عام."""
    await pds.pause_auto_dispatch("aluu", "x")
    await pds.pause_auto_dispatch("provb", "y")
    assert await shared_redis.exists("dispatch_paused:aluu")
    assert await shared_redis.exists("dispatch_paused:provb")
    assert not await shared_redis.exists("aluu:auto_dispatch_paused")


# ═════════════════════════════════════════════════════════════════════════════
# (2) العزل بين مزودين — الصحة
# ═════════════════════════════════════════════════════════════════════════════

async def test_health_cache_isolated_per_provider(shared_redis, prov_a, prov_b):
    """صحة كل مزود منفصلة (فخ V2-13: مفتاح كاش عام يقرأ صحة مزود لآخر)."""
    health_a = await health_mod.get_provider_health(prov_a)
    health_b = await health_mod.get_provider_health(prov_b)
    assert health_a["ok"] and health_a["balance"] == Decimal("50")
    assert health_b["ok"] and health_b["balance"] == Decimal("9")

    # مفتاحان منفصلان على القالب health:{pid}
    assert await shared_redis.exists("health:aluu")
    assert await shared_redis.exists("health:provb")

    # فشل B التقني لا يمس كاش A: إبطال كاش B أولاً ثم فحص حي فاشل
    await health_mod.invalidate_provider_health("provb")
    failing = FailingProvider("provb", "Provider B")
    health_b2 = await health_mod.get_provider_health(failing)
    assert health_b2["ok"] is False
    cached_a = await health_mod.get_provider_health(prov_a)
    assert cached_a["ok"] is True and cached_a["balance"] == Decimal("50")


async def test_invalidating_one_provider_health_leaves_other(shared_redis,
                                                              prov_a, prov_b):
    """إبطال صحة الأول لا يمس الثاني (معيار القبول الحرفي)."""
    await health_mod.get_provider_health(prov_a)
    await health_mod.get_provider_health(prov_b)
    await health_mod.invalidate_provider_health("aluu")
    assert not await shared_redis.exists("health:aluu")
    assert await shared_redis.exists("health:provb")


async def test_invalidate_none_clears_all_providers(shared_redis, prov_a,
                                                    prov_b, monkeypatch):
    """provider_id=None (توافق خلفي) = محو كل المزودين المسجلين + القديم."""
    import services.providers as providers_mod
    monkeypatch.setattr(providers_mod, "get_all_providers",
                        lambda: {"aluu": prov_a, "provb": prov_b})
    await health_mod.get_provider_health(prov_a)
    await health_mod.get_provider_health(prov_b)
    await shared_redis.set("aluu:health_cache", "{}")
    await health_mod.invalidate_provider_health()
    assert not await shared_redis.exists("health:aluu")
    assert not await shared_redis.exists("health:provb")
    assert not await shared_redis.exists("aluu:health_cache")


# ═════════════════════════════════════════════════════════════════════════════
# البوابة تمرر مزود المنتج
# ═════════════════════════════════════════════════════════════════════════════

async def test_purchase_gate_pause_scoped_to_its_provider(shared_redis,
                                                          prov_a, prov_b):
    """بوابة الشراء تفحص إيقاف مزود المنتج حصراً لا إيقاف الآخرين."""
    await pds.pause_auto_dispatch("provb", "down")
    ok, reason = await health_mod.provider_purchase_gate(
        "aluu", provider=prov_a)
    assert ok is True and reason == ""

    await pds.pause_auto_dispatch("aluu", "401")
    ok, reason = await health_mod.provider_purchase_gate(
        "aluu", provider=prov_a)
    assert ok is False and reason == health_mod.REASON_PAUSED


async def test_insufficient_balance_alert_scoped_per_provider(
        shared_redis, prov_a, prov_b, monkeypatch):
    """تنبيه الكفاية: مفتاح معدل مستقل لكل مزود + اسم عرضه الصادق (N23)."""
    alerts = _capture_alerts(monkeypatch)
    # B رصيده 9$ ولا يغطي تكلفة 20$
    ok, reason = await health_mod.provider_purchase_gate(
        "provb", provider=prov_b, required_cost_cents=2_000)
    assert ok is False and reason == health_mod.REASON_INSUFFICIENT_BALANCE
    assert alerts, "لم يُرسل تنبيه الكفاية"
    assert alerts[0][0] == "provb:balance_insufficient"
    assert "[Provider B]" in alerts[0][1]

    # A رصيده 50$ ويغطي — ولا يقتسم حصة التنبيه مع B
    ok_a, _ = await health_mod.provider_purchase_gate(
        "aluu", provider=prov_a, required_cost_cents=2_000)
    assert ok_a is True
    # dedup مفاتيح Redis لكل مزود (قالب ADR-0022)
    assert await shared_redis.exists("provb:balance_insufficient_alert")


# ═════════════════════════════════════════════════════════════════════════════
# رحلات التوافق الخلفي (PH11-1.2)
# ═════════════════════════════════════════════════════════════════════════════

async def test_legacy_pause_flag_read_until_resumed(shared_redis):
    """العلم القديم العام (بلا TTL) يُقرأ لمزود aluu حتى يُرفع أو يُستبدل."""
    await shared_redis.set("aluu:auto_dispatch_paused", "401 legacy")
    assert await pds.is_auto_dispatch_paused("aluu") is True
    assert await pds.is_auto_dispatch_paused("provb") is False

    # رفع الإيقاف يمحو المسارين (لا علم يتيم)
    await pds.resume_auto_dispatch("aluu")
    assert not await shared_redis.exists("aluu:auto_dispatch_paused")
    assert not await shared_redis.exists("dispatch_paused:aluu")
    assert await pds.is_auto_dispatch_paused("aluu") is False


async def test_new_pause_supersedes_legacy_flag(shared_redis):
    """pause حديثة تنقل القيمة للمسار الجديد وتمحو القديم (تعويض موثق)."""
    await shared_redis.set("aluu:auto_dispatch_paused", "old reason")
    await pds.pause_auto_dispatch("aluu", "new reason")
    assert not await shared_redis.exists("aluu:auto_dispatch_paused")
    val = await shared_redis.get("dispatch_paused:aluu")
    assert val is not None and "new reason" in str(val)


async def test_legacy_health_cache_fallback_read(shared_redis, prov_a):
    """كاش الصحة القديم العام يُقرأ لمزود aluu (رحلة مفتاح واحدة).

    سياسة ADR-0022 للمفتاح العابر (TTL 60 ث): قراءة فقط بلا إعادة كتابة —
    ينقضي طبيعياً، وأول فحص حي بعده يكتب المسار الجديد.
    """
    import json
    await shared_redis.set(
        "aluu:health_cache",
        json.dumps({"ok": True, "balance": "77.5", "error": None}))
    health = await health_mod.get_provider_health(prov_a)
    # القراءة من القديم بلا نداء حي ولا كتابة جديدة (ينقضي طبيعياً)
    assert health["ok"] is True and health["balance"] == Decimal("77.5")
    assert prov_a.balance_calls == 0
    health2 = await health_mod.get_provider_health(prov_a)
    assert health2["balance"] == Decimal("77.5")
    assert prov_a.balance_calls == 0
    # انقضى القديم (محاكاة TTL) ← فحص حي يكتب المسار الجديد حصراً
    await shared_redis.delete("aluu:health_cache")
    health3 = await health_mod.get_provider_health(prov_a)
    assert prov_a.balance_calls == 1
    assert health3["balance"] == Decimal("50")
    assert await shared_redis.exists("health:aluu")
    assert not await shared_redis.exists("aluu:health_cache")


async def test_dispatch_retries_global_prefix_and_legacy_seeding(shared_redis):
    """العدّاد عام (مقيد بمعرف الطلب) + زرع القديم عند أول تسجيل جديد."""
    # مفتاح جديد مباشرة
    assert await pds.register_dispatch_retry(501) == 1
    assert await shared_redis.exists("dispatch_retries:501")
    assert not await shared_redis.exists("aluu:dispatch_retries:501")

    # القديم يُقرط قبل أول تسجيل جديد (سقوط قراءة)
    await shared_redis.set("aluu:dispatch_retries:77", "3")
    assert await pds.get_dispatch_retries(77) == 3
    # أول تسجيل يزرع 3 ثم يزيد → 4، ويمحو القديم
    assert await pds.register_dispatch_retry(77) == 4
    assert not await shared_redis.exists("aluu:dispatch_retries:77")
    assert await pds.get_dispatch_retries(77) == 4
    # التصفير يمحو المسارين
    await shared_redis.set("aluu:dispatch_retries:88", "2")
    await pds.reset_dispatch_retries(88)
    assert not await shared_redis.exists("dispatch_retries:88")
    assert not await shared_redis.exists("aluu:dispatch_retries:88")


# ═════════════════════════════════════════════════════════════════════════════
# كاش اللقب/الحصة/السيرفرات — عزل لكل مزود (قيم aluu مطابقة حرفياً للقديمة)
# ═════════════════════════════════════════════════════════════════════════════

async def test_namecheck_nickname_isolated_per_provider(shared_redis):
    """لقب مخزن لمزود لا يُقرأ لمزود آخر لنفس اللاعب/اللعبة."""
    await namecheck_mod.store_nickname(
        "NickA", shared_redis, game_code="pubgm", user_id="77",
        server_id="s1", charname="", provider_id="aluu")
    a = await namecheck_mod.get_cached_nickname(
        shared_redis, game_code="pubgm", user_id="77", server_id="s1",
        charname="", provider_id="aluu")
    b = await namecheck_mod.get_cached_nickname(
        shared_redis, game_code="pubgm", user_id="77", server_id="s1",
        charname="", provider_id="provb")
    assert a == "NickA"
    assert b is None  # عزل تام بين المزودين


def test_namecheck_keys_aluu_backward_compatible():
    """قيم مفاتيح aluu مطابقة حرفياً للقديمة — صفر هجرة (PH11-1.2)."""
    assert (namecheck_mod.namecheck_cache_key("pubgm", "7", "s1", "n")
            == "aluu:namecheck:pubgm:7:s1:n")
    assert namecheck_mod.quota_remaining_key() == "aluu:quota_remaining"
    assert (namecheck_mod.server_options_key_prefix()
            == "aluu:serveropts:")
    assert (namecheck_mod.namecheck_cache_key("pubgm", "7", provider_id="x")
            == "x:namecheck:pubgm:7::")


async def test_quota_remaining_isolated_per_provider(shared_redis):
    await namecheck_mod.store_quota_remaining(
        40, shared_redis, provider_id="aluu")
    await namecheck_mod.store_quota_remaining(
        5, shared_redis, provider_id="provb")
    assert await namecheck_mod.get_quota_remaining(
        shared_redis, provider_id="aluu") == 40
    assert await namecheck_mod.get_quota_remaining(
        shared_redis, provider_id="provb") == 5
    assert await shared_redis.exists("aluu:quota_remaining")
    assert await shared_redis.exists("provb:quota_remaining")
