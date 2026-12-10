"""تثبيتات pytest لاختبارات الأسطول (PHASE_5_FLEET_CODE / الجلسة D).

كل اختبار يأخذ بيئة sim نظيفة تحت tmp_path: كائن State مع backends
محاكاة محقونة (make_sim_backends) — لا docker ولا psql ولا شبكة حقيقية
إطلاقاً (قاعدة المرحلة: كل شيء يُبنى ويُختبر بلا سيرفر).

الfixtures:
    fleet_state            — State جاهز بمسار fleet.yml مؤقت + backends sim
    mock_docker / mock_backup — نفس كائنات sim المحقونة في fleet_state
                                (حتى تؤثر أزرار الاختبار على العمليات)
    mock_filesystem        — امتلاء القرص/حذف ملفات (كوارث PHASE_6/B.2)
    two_tenants_postgres   — خادم PG محاكاة فيه زبونان مُزوَّدان فعلياً
    two_tenants_redis      — عميلان على فهرسين منفصلين
    two_tenants_gpg        — زوجا مفاتيح GPG حقيقيان (gpg subprocess)
    two_tenants_active     — زبونان كاملان (new+deploy) بمقابض عمليات
                                (PG/Redis/GPG/حمل/زمن استجابة — PHASE_6/B.1)
    real_postgres          — غلاف exec/role_exists/database_exists
"""
from __future__ import annotations

import os
import sys
from time import perf_counter
from types import SimpleNamespace

import pytest

# اجعل botctl_lib قابلاً للاستيراد أيّاً كان مكان استدعاء pytest.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from botctl_lib import backends as backends_mod
from botctl_lib import sim as sim_mod
from botctl_lib import state as state_mod
from botctl_lib import tenant as tenant_mod


# ─────────────────────────────────────────────────────────────────────────────
# بيئة sim مشتركة لكل اختبار (state + backends + خوادم خام)
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture()
def sim_env(tmp_path):
    """بيئة كاملة لاختبار واحد: state بمسار مؤقت + backends sim محقونة."""
    root = str(tmp_path / "sim")
    backends = sim_mod.make_sim_backends(root)
    fleet_yml = str(tmp_path / "fleet.yml")
    st = state_mod.State(fleet_yml)
    st.backends = backends
    return SimpleNamespace(
        state=st, backends=backends, fleet_yml=fleet_yml, root=root)


@pytest.fixture()
def fleet_state(sim_env):
    """State جاهز — العمليات تحفظ fleet.yml في tmp_path."""
    return sim_env.state


@pytest.fixture()
def mock_docker(sim_env):
    """نفس كائن Docker المحاكاة المحقون في fleet_state (أثر فوري)."""
    return sim_env.backends["docker"]


@pytest.fixture()
def mock_backup(sim_env):
    """نفس كائن النسخ المحاكاة المحقون في fleet_state (أزرار disable/enable)."""
    return sim_env.backends["backup"]


@pytest.fixture()
def mock_filesystem(sim_env):
    """قرص وملفات قابلة للتخريب (كوارث PHASE_6/B.2): fill_to(pct) يمزّق
    القرص (تُحبط النسخ قبل الكتابة)، delete(path) يحذف ملفاً بالخطأ."""

    class _MockFilesystem:
        def __init__(self, backends):
            self._backends = backends

        def fill_to(self, pct: float) -> None:
            self._backends["backup"].disk_free_pct = 100.0 - float(pct)

        def delete(self, path: str) -> None:
            if os.path.exists(path):
                os.unlink(path)

    return _MockFilesystem(sim_env.backends)


# ─────────────────────────────────────────────────────────────────────────────
# زبونان نشطان كاملان — مقابض العمليات لاختبار العزل العميق (PHASE_6/B.1)
# ─────────────────────────────────────────────────────────────────────────────
class _ActiveTenantHandle:
    """مقبض زبون منشور فعلياً: query/try_query (PG) · redis_set/get
    (بفهرس الزبون) · gpg (تشفير/فك بمعرّف الزبون) · simulate_load ·
    measure_response_time — الأسماء كما في مواصفة PHASE_6/B.1."""

    def __init__(self, sim_env, tenant_id: str):
        self.env = sim_env
        self.tenant_id = tenant_id
        self.role = f"tenant_{tenant_id.replace('-', '_')}_user"
        self.database = f"shopbot_{tenant_id.replace('-', '_')}"
        env_text = sim_env.backends["docker"].read_env(tenant_id)
        self._pg_password = tenant_mod.parse_env_text(env_text).get(
            "POSTGRES_PASSWORD", "")
        idx = sim_env.state.get_tenant(tenant_id).redis_db_index
        self.redis_db_index = idx if idx is not None else 0

    # ── PostgreSQL ─────────────────────────────────────────────────────────
    def query(self, sql: str):
        r = self.env.backends["pg_server"].try_query(
            self.role, self._pg_password, self.database, sql)
        return SimpleNamespace(success=r.success, error=r.error)

    def try_query(self, database: str, sql: str):
        r = self.env.backends["pg_server"].try_query(
            self.role, self._pg_password, database, sql)
        return SimpleNamespace(success=r.success, error=r.error)

    def try_connect_to(self, database: str):
        r = self.env.backends["pg_server"].try_connect_to(
            self.role, self._pg_password, database)
        return SimpleNamespace(success=r.success, error=r.error)

    # ── Redis (بفهرس الزبون المحجوز له) ────────────────────────────────────
    def redis_set(self, key: str, value: str) -> None:
        client = self.env.backends["redis_server"].client(
            self.redis_db_index, "sim-platform-redis-pass")
        client.set(key, value)

    def redis_get(self, key: str):
        client = self.env.backends["redis_server"].client(
            self.redis_db_index, "sim-platform-redis-pass")
        return client.get(key)

    # ── GPG (زوج مفتاح الزبون) ─────────────────────────────────────────────
    @property
    def gpg(self):
        gpg_obj = self.env.backends["gpg"]
        tid = self.tenant_id

        def _encrypt(data: bytes) -> bytes:
            return gpg_obj.encrypt(tid, data)

        def _decrypt(blob: bytes) -> bytes:
            return gpg_obj.decrypt(tid, blob)

        return SimpleNamespace(encrypt=_encrypt, decrypt=_decrypt,
                               DecryptError=backends_mod.BackendError)

    def gpg_decrypt(self, blob: bytes) -> bytes:
        return self.env.backends["gpg"].decrypt(self.tenant_id, blob)

    # ── الحمل وزمن الاستجابة (عزل الموارد تحت الحمل) ──────────────────────
    def simulate_load(self, connections: int = 0, broadcast: bool = False):
        server = self.env.backends["pg_server"]
        held = 0
        for _ in range(connections):
            r = server.try_connect_to(
                self.role, self._pg_password, self.database)
            if r.success:
                held += 1                    # الجلسة تبقى مفتوحة (لا close)
        docker = self.env.backends["docker"]
        name = f"bot_{self.tenant_id}"
        memory = docker.simulate_memory_pressure(name, 350)
        pids = docker.simulate_pids(name, 80)
        if broadcast:
            self.redis_set("broadcast:pending", "1")
        return {"connections_held": held, "memory": memory, "pids": pids}

    def measure_response_time(self) -> float:
        """زمن استجابة (ms) لعمليات تمثيلية: Redis + PG + فحص حاوية."""
        t0 = perf_counter()
        self.redis_set("__probe__", "1")
        self.redis_get("__probe__")
        self.query("SELECT 1;")
        self.env.backends["docker"].container_running(f"bot_{self.tenant_id}")
        return (perf_counter() - t0) * 1000.0


@pytest.fixture()
def two_tenants_active(sim_env):
    """زبونان مُزوَّدان ومنشوران فعلياً (new+deploy) — alpha وbravo."""
    st = sim_env.state
    for tid in ("alpha", "bravo"):
        tenant_mod.new(st, tid, "basic",
                      bot_token=f"123456:TT-{tid.upper()}")
        tenant_mod.deploy(st, tid)
    return (_ActiveTenantHandle(sim_env, "alpha"),
            _ActiveTenantHandle(sim_env, "bravo"))


# ─────────────────────────────────────────────────────────────────────────────
# أدوات الزبون المزدوج لاختبارات العزل
# ─────────────────────────────────────────────────────────────────────────────
class _PgTenantHandle:
    """زبون واحد في PG المحاكاة: role+password مقيدة بدوال محاولة الوصول."""

    def __init__(self, server: sim_mod.SimPostgres, tenant_id: str):
        self.server = server
        self.tenant_id = tenant_id
        self.role = f"tenant_{tenant_id.replace('-', '_')}_user"
        self.database = f"shopbot_{tenant_id.replace('-', '_')}"
        self.password = f"pw-{tenant_id}"

    def try_connect_to(self, database: str):
        r = self.server.try_connect_to(self.role, self.password, database)
        return SimpleNamespace(success=r.success, error=r.error)

    def try_query(self, database: str, sql: str):
        r = self.server.try_query(self.role, self.password, database, sql)
        return SimpleNamespace(success=r.success, error=r.error)


@pytest.fixture()
def two_tenants_postgres():
    """خادم PG محاكاة فيه زبونان مُزوَّدان بقاعدة وrole مستقلين فعلياً."""
    server = sim_mod.SimPostgres()
    handles = []
    for tid in ("alpha", "bravo"):
        sql = tenant_mod.render_pg_provision(
            tid, f"shopbot_{tid}", f"tenant_{tid}_user", f"pw-{tid}")
        notices = server.exec_sql(sql)
        assert notices, f"provision لم يصدر إشعارات للزبون {tid}"
        handles.append(_PgTenantHandle(server, tid))
    return {"tenants": handles, "server": server}


@pytest.fixture()
def two_tenants_redis():
    """خادم Redis محاكاة: عميلان على فهرسين مختلفين (0 و1)."""
    server = sim_mod.SimRedis(password="sim-pw")
    return [server.client(0, "sim-pw"), server.client(1, "sim-pw")]


class _GpgHandle:
    """مفتاح زبون واحد: encrypt/decrypt مقيدة بمعرّف الزبون."""

    def __init__(self, gpg: sim_mod.SimGpg, tenant_id: str):
        self.gpg = gpg
        self.tenant_id = tenant_id

    def encrypt(self, data: bytes) -> bytes:
        return self.gpg.encrypt(self.tenant_id, data)

    def decrypt(self, blob: bytes) -> bytes:
        return self.gpg.decrypt(self.tenant_id, blob)


@pytest.fixture()
def two_tenants_gpg(tmp_path):
    """زوجا مفاتيح GPG حقيقيان (gpg subprocess) لزبونين مستقلين."""
    gpg = sim_mod.SimGpg(str(tmp_path))
    handles = []
    for tid in ("alpha", "bravo"):
        key_id = gpg.gen_key(tid)          # وُلِّد فعلياً قبل أي تشفير
        assert key_id, f"توليد مفتاح {tid} فشل"
        handles.append(_GpgHandle(gpg, tid))
    return handles


class _RealPostgresHandle:
    """الواجهة المسماة real_postgres في المواصفة فوق SimPostgres —
    تنفّذ SQL المولَّد فعلياً فتثبت idempotency قالب pg-provision نفسه."""

    def __init__(self, server: sim_mod.SimPostgres):
        self.server = server

    def exec(self, sql: str):
        return self.server.exec_sql(sql)

    def role_exists(self, role: str) -> bool:
        return self.server.role_exists(role)

    def database_exists(self, database: str) -> bool:
        return self.server.database_exists(database)


@pytest.fixture()
def real_postgres():
    return _RealPostgresHandle(sim_mod.SimPostgres())
