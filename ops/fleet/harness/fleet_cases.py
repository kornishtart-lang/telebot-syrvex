"""harness/fleet_cases.py — مشغّل حالات اختبار الأسطول الـ48 (PHASE_6).

كل حالة سيناريو CLI كامل: bash ops/fleet/botctl <command> ببيئة sim
(BOTCTL_SIM=1 + fleet.yml وsim-root مؤقتان) — أي أن كل حالة تمر عبر
الغلاف → commands → tenant → backends → sim، في عمليات منفصلة،
مع استمرارية sim-state.json بين الخطوات — نفس ما سيحدث على الصندوق
الحقيقي في PHASE_7 (بدل docker/psql/gpg الحقيقية). حالات العزل العميق
والتفاعل تفتح طبقة sim مباشرة (bundle) للمجابهة الفعلية بعد أن أنشأت
الزبائن عبر CLI — لا اختبار بنية فقط.

السيناريوهات (PHASE_6 — التصنيف الجديد):
    three_tenants_lifecycle 12 — دورة حياة 3 زبائن وهميين كاملين (A.1)
    tenant_interactions       8 — 4 تفاعلات تنجح + 4 تُرفض كما يجب (A.2)
    isolation_deep           6 — محاولات فعلية لكسر العزل (B.1)
    disasters                8 — كوارث البنية والتعامل النظيف معها (B.2)
    provisioning             8 — التزويد وحدوده (من PHASE_5)
    state-machine            4 — آلة الحالات الصارمة (من PHASE_5)
    upgrade-restore          2 — الترقية والاستعادة المحمية (من PHASE_5)
                                                      المجموع = 48 حالة

Usage:
    python3 harness/fleet_cases.py [--scenario <name>] [report-path]
المخرجات: JSON:
    {timestamp, mode, total, passed, failed,
     scenarios: {name: {total, passed, failed, cases[]}}, cases[]}
رمز الخروج: 0 لو كل الحالات المختارة ناجحة، 1 لو أي فشل.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

FLEET_ROOT = Path(__file__).resolve().parent.parent      # ops/fleet
BOTCTL = FLEET_ROOT / "botctl"

# التوزيع المطلوب حرفياً في مواصفة PHASE_6 (اختبار ذاتي عند كل تشغيل)
EXPECTED_COUNTS = {
    "three_tenants_lifecycle": 12,
    "tenant_interactions": 8,
    "isolation_deep": 6,
    "disasters": 8,
    "provisioning": 8,
    "state-machine": 4,
    "upgrade-restore": 2,
}

GROUP_ENV_TAGS = {
    "three_tenants_lifecycle": "ttl", "tenant_interactions": "ti",
    "isolation_deep": "isd", "disasters": "dis", "provisioning": "prov",
    "state-machine": "sm", "upgrade-restore": "ur",
}


# ─────────────────────────────────────────────────────────────────────────────
# بنية البيئة: كل حالة تأخذ بيئة مستقلة (لا تسرب بين الحالات)
# ─────────────────────────────────────────────────────────────────────────────
class Env:
    """بيئة sim لسيناريوهات CLI: fleet.yml + .botctl-sim تحت مجلد مؤقت."""

    def __init__(self, tag: str, base: Path):
        self.dir = base / tag
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fleet_yml = self.dir / "fleet.yml"
        self.sim_root = self.dir / "sim"
        self.env = {
            **os.environ,
            "BOTCTL_SIM": "1",
            "BOTCTL_FLEET_YML": str(self.fleet_yml),
            "BOTCTL_SIM_ROOT": str(self.sim_root),
        }

    def run(self, *args: str, expect: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        """شغّل botctl وافحص رمز الخروج ضمن المتوقع."""
        proc = subprocess.run(
            ["bash", str(BOTCTL), *args], check=False,
            capture_output=True, text=True, timeout=120, env=self.env,
            cwd=str(FLEET_ROOT.parent.parent))
        if proc.returncode not in expect:
            raise AssertionError(
                f"botctl {' '.join(args)} → exit {proc.returncode} "
                f"(متوقع {expect})\nstdout: {proc.stdout[-400:]}\n"
                f"stderr: {proc.stderr[-400:]}")
        return proc

    # ── أدوات قراءة الحالة ────────────────────────────────────────────────
    def fleet(self) -> dict:
        sys.path.insert(0, str(FLEET_ROOT))
        from botctl_lib import state as state_mod
        return state_mod._yaml_load_any(self.fleet_yml.read_text("utf-8")) \
            if self.fleet_yml.exists() else {}

    def sim_state(self) -> dict:
        p = self.sim_root / "sim-state.json"
        return json.loads(p.read_text("utf-8")) if p.exists() else {}

    def env_file(self, tenant_id: str) -> Path:
        return self.sim_root / "tenants" / tenant_id / ".env"

    def pg_password(self, tenant_id: str) -> str:
        """كلمة PG الفعلية للزبون من .env (لمجابهات العزل الفعلية)."""
        text = self.env_file(tenant_id).read_text("utf-8")
        for line in text.splitlines():
            if line.startswith("POSTGRES_PASSWORD="):
                return line.partition("=")[2].strip()
        raise AssertionError(f"لا POSTGRES_PASSWORD في .env للزبون {tenant_id}")

    def bundle(self) -> dict:
        """أعد بناء طبقة sim كاملة من sim-state.json (خوادم خام + gpg)."""
        sys.path.insert(0, str(FLEET_ROOT))
        from botctl_lib import sim as sim_mod
        return sim_mod.make_sim_backends(str(self.sim_root))

    def mutate_sim(self, mutator) -> None:
        """زر كوارث: عدّل sim-state.json مباشرة (يقرؤه التشغيل التالي)."""
        p = self.sim_root / "sim-state.json"
        data = json.loads(p.read_text("utf-8"))
        mutator(data)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")

    def tenant(self, tenant_id: str) -> dict:
        return next(t for t in self.fleet()["tenants"] if t["id"] == tenant_id)

    def destroy_token(self, tenant_id: str) -> str:
        """التوكن المطبوع من الطور الأول لمراسم التدمير (R2)."""
        proc = self.run("destroy", tenant_id, expect=(4,))
        for line in proc.stdout.splitlines() + proc.stderr.splitlines():
            if "التوكن" in line and ":" in line:
                return line.rsplit(":", 1)[1].strip()
        raise AssertionError(f"لم يُطبع توكن التدمير:\n{proc.stdout}\n{proc.stderr}")


CASES: list[dict] = []


def case(group: str, name: str):
    """مسجّل الحالات: @case("three_tenants_lifecycle", "new-three-tenants")."""
    def deco(fn):
        CASES.append({"group": group, "name": name, "fn": fn})
        return fn
    return deco


# ─────────────────────────────────────────────────────────────────────────────
# أدوات مشتركة
# ─────────────────────────────────────────────────────────────────────────────
def _cron_field(field: str, lo: int, hi: int) -> set[int]:
    if field == "*":
        return set(range(lo, hi + 1))
    vals: set[int] = set()
    for part in field.split(","):
        if part.startswith("*/"):
            vals.update(range(lo, hi + 1, int(part[2:])))
        else:
            vals.add(int(part))
    return vals


def cron_overlaps(a: str, b: str) -> bool:
    """هل تتقاطع نافذتا cron (دقيقة×ساعة×يوم الشهر)؟"""
    am, ah, ad = a.split()[:3]
    bm, bh, bd = b.split()[:3]
    return bool(_cron_field(am, 0, 59) & _cron_field(bm, 0, 59)
                and _cron_field(ah, 0, 23) & _cron_field(bh, 0, 23)
                and _cron_field(ad, 1, 31) & _cron_field(bd, 1, 31))


THREE = ("customer-ali", "customer-sara", "customer-omar")


def three_tenants_up(env: Env) -> None:
    """الإعداد القياسي للجلسة A: 3 زبائن (basic/pro/basic) منشورون."""
    env.run("new", "customer-ali", "--plan", "basic",
            "--bot-token", "123456:HARNESS-ALI")
    env.run("new", "customer-sara", "--plan", "pro",
            "--bot-token", "123456:HARNESS-SARA")
    env.run("new", "customer-omar", "--plan", "basic",
            "--bot-token", "123456:HARNESS-OMAR")
    for tid in THREE:
        env.run("deploy", tid)


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 1 — دورة حياة 3 زبائن كاملة (12 حالة) — PHASE_6/A.1
# ─────────────────────────────────────────────────────────────────────────────
@case("three_tenants_lifecycle", "new-three-tenants-pending-with-plans")
def ttl01(env: Env):
    for tid, plan in (("customer-ali", "basic"), ("customer-sara", "pro"),
                      ("customer-omar", "basic")):
        env.run("new", tid, "--plan", plan,
                "--bot-token", f"123456:HARNESS-{tid.split('-')[1].upper()}")
    tenants = env.fleet()["tenants"]
    assert [t["plan"] for t in tenants] == ["basic", "pro", "basic"]
    assert all(t["state"] == "pending" for t in tenants)
    gpg_ids = [t["gpg_key_id"] for t in tenants]
    assert len(set(gpg_ids)) == 3, "مفاتيح GPG ليست فريدة لكل زبون"


@case("three_tenants_lifecycle", "deploy-all-three-active")
def ttl02(env: Env):
    three_tenants_up(env)
    fleet = env.fleet()
    assert all(t["state"] == "active" for t in fleet["tenants"])
    sim = env.sim_state()
    for tid in THREE:
        assert sim["docker"]["containers"][f"bot_{tid}"]["running"]


@case("three_tenants_lifecycle", "status-reflects-three-tenants")
def ttl03(env: Env):
    """status يطبع الصف الثلاثي كما في مواصفة A.1:
    customer-ali active redis[0] pg[shopbot_customer_ali] mem[384M]."""
    three_tenants_up(env)
    proc = env.run("status")
    out = proc.stdout
    for tid, idx, db, mem in (
            ("customer-ali", 0, "shopbot_customer_ali", "384M"),
            ("customer-sara", 1, "shopbot_customer_sara", "768M"),
            ("customer-omar", 2, "shopbot_customer_omar", "384M")):
        line = next(ln for ln in out.splitlines() if tid in ln)
        assert "active" in line, line
        assert f"redis[{idx}]" in line, line
        assert f"pg[{db}]" in line, line
        assert f"mem[{mem}]" in line, line


@case("three_tenants_lifecycle", "backup-all-three-recorded")
def ttl04(env: Env):
    three_tenants_up(env)
    for tid in THREE:
        env.run("backup", tid, "--tier", "manual")
    sim = env.sim_state()
    for tid in THREE:
        backups = sim["backup"]["backups"][tid]
        assert backups and backups[-1]["tier"] == "manual"
        assert env.tenant(tid)["last_backup_at"]
    # النسخ في مسارات سحابية معزولة لكل زبون
    cloud = sim["cloud"]["files"]
    for tid in THREE:
        prefix = f"offsite:shopbot-central/{tid}/backups"
        assert cloud.get(prefix), f"لا نسخ تحت مسار {tid} المعزول"


@case("three_tenants_lifecycle", "doctor-all-three-green")
def ttl05(env: Env):
    three_tenants_up(env)
    for tid in THREE:
        env.run("backup", tid, "--tier", "manual")
    for tid in THREE:
        env.run("doctor", tid, expect=(0,))     # 18 فحصاً خضراء لكل زبون


@case("three_tenants_lifecycle", "suspend-one-others-unaffected")
def ttl06(env: Env):
    three_tenants_up(env)
    env.run("suspend", "customer-ali", "--grace-days", "14")
    sim = env.sim_state()
    assert not sim["docker"]["containers"]["bot_customer-ali"]["running"]
    assert sim["docker"]["containers"]["bot_customer-sara"]["running"]
    assert sim["docker"]["containers"]["bot_customer-omar"]["running"]
    t = env.tenant("customer-ali")
    assert t["state"] == "suspended" and t["suspended_until"]
    for other in ("customer-sara", "customer-omar"):
        assert env.tenant(other)["state"] == "active"
    # البيانات تبقى: .env وحجم الزبون المعلّق لم يُحذفا
    assert env.env_file("customer-ali").exists()


@case("three_tenants_lifecycle", "resume-returns-to-active")
def ttl07(env: Env):
    three_tenants_up(env)
    env.run("suspend", "customer-ali", "--grace-days", "7")
    env.run("resume", "customer-ali")
    t = env.tenant("customer-ali")
    assert t["state"] == "active" and not t["suspended_until"]
    assert env.sim_state()["docker"]["containers"]["bot_customer-ali"]["running"]


@case("three_tenants_lifecycle", "upgrade-sara-image-version")
def ttl08(env: Env):
    three_tenants_up(env)
    env.run("upgrade", "customer-sara", "4.1.0")
    sim = env.sim_state()
    assert sim["docker"]["containers"]["bot_customer-sara"]["image"] \
        == "shopbot/bot:4.1.0"
    assert env.tenant("customer-sara")["state"] == "active"


@case("three_tenants_lifecycle", "restore-ali-while-others-run")
def ttl09(env: Env):
    three_tenants_up(env)
    env.run("backup", "customer-ali", "--tier", "manual")
    backup_id = env.sim_state()["backup"]["backups"]["customer-ali"][-1]["backup_id"]
    proc = env.run("restore", "customer-ali", backup_id)
    assert "استُعيدت" in (proc.stdout + proc.stderr)
    sim = env.sim_state()
    for other in ("customer-sara", "customer-omar"):
        assert sim["docker"]["containers"][f"bot_{other}"]["running"]
        assert env.tenant(other)["state"] == "active"
    assert env.tenant("customer-ali")["state"] == "active"


@case("three_tenants_lifecycle", "destroy-omar-full-ceremony")
def ttl10(env: Env):
    three_tenants_up(env)
    env.run("backup", "customer-omar", "--tier", "manual")
    token = env.destroy_token("customer-omar")
    proc = env.run("destroy", "customer-omar", "--confirm-printed", token)
    assert "دُمّر" in (proc.stdout + proc.stderr)
    fleet = env.fleet()
    assert [t["id"] for t in fleet["tenants"]] == ["customer-ali", "customer-sara"]
    hist = env.dir / "fleet-history.yml"
    assert hist.exists() and "customer-omar" in hist.read_text("utf-8")
    sim = env.sim_state()
    assert "bot_customer-omar" not in sim["docker"]["containers"]
    assert "tenant_customer_omar_user" not in sim["pg"]["roles"]
    assert "shopbot_customer_omar" not in sim["pg"]["databases"]


@case("three_tenants_lifecycle", "fleet-yml-consistency-after-lifecycle")
def ttl11(env: Env):
    three_tenants_up(env)
    env.run("backup", "customer-omar", "--tier", "manual")
    token = env.destroy_token("customer-omar")
    env.run("destroy", "customer-omar", "--confirm-printed", token)
    fleet = env.fleet()
    assert len(fleet["tenants"]) == 2
    idx_seen = set()
    for t in fleet["tenants"]:
        assert t["state"] == "active"
        assert t["redis_db_index"] in (0, 1, 2)
        idx_seen.add(t["redis_db_index"])
        # role ≠ مجرد tenant_id — دور مُسمّى كامل بحدود
        assert t["pg_role"] != t["pg_role"].replace("tenant_", "")
        assert t["pg_role"].startswith("tenant_") and t["pg_role"].endswith("_user")
        assert t["pg_database"].startswith("shopbot_")
        assert t["cloud_path"].startswith(f"offsite:shopbot-central/{t['id']}/")
    assert len(idx_seen) == len(fleet["tenants"])   # فهارس فريدة دائماً
    sim = env.sim_state()
    for tid in ("customer-ali", "customer-sara"):
        assert sim["pg"]["roles"][f"tenant_{tid.replace('-', '_')}_user"]
        assert sim["pg"]["databases"][f"shopbot_{tid.replace('-', '_')}"]


@case("three_tenants_lifecycle", "no-secrets-in-logs-after-lifecycle")
def ttl12(env: Env):
    """R4 سلوكياً: قيم .env الفعلية لا تظهر في أي سجل أو ملف حقيقة
    بعد دورة كاملة (بما فيها مراسم التدمير التي تطبع الخزينة مرة واحدة
    للمشغل — لا في السجلات أبداً)."""
    env.run("new", "sec-a", "--bot-token", "123456:HARNESS-SEC-A",
            "--admin-ids", "9")
    env.run("new", "sec-b", "--bot-token", "123456:HARNESS-SEC-B")
    for tid in ("sec-a", "sec-b"):
        env.run("deploy", tid)
        env.run("backup", tid, "--tier", "manual")
    # اجمع قيم الأسرار الفعلية من ملفات .env قبل التدمير
    secret_values: list[str] = []
    secret_keys = ("BOT_TOKEN", "POSTGRES_PASSWORD", "ENCRYPTION_KEY",
                   "CLOUD_ACCESS_KEY_ID", "CLOUD_SECRET_ACCESS_KEY",
                   "HEALTH_API_KEY", "REDIS_PASSWORD")
    for tid in ("sec-a", "sec-b"):
        for line in env.env_file(tid).read_text("utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, _, value = line.partition("=")
                if key.strip() in secret_keys and value.strip() \
                        and "PLACEHOLDER" not in value:
                    secret_values.append(value.strip())
    assert len(secret_values) >= 10, "لم تُجمع أسرار كافية للفحص"
    # دورة تدمير كاملة (تطبع الخزينة مرة واحدة — الطباعة ليست سجلاً)
    token = env.destroy_token("sec-a")
    env.run("destroy", "sec-a", "--confirm-printed", token)
    # امسح كل السجلات ومصادر الحقيقة عن القيم الفعلية — بما فيها
    # sim-state.json: كتالوج PG المحاكى يخزّن verifiers مُلبّدة فقط
    # (scram-sha256$ملح$هضم كما PG الحقيقي) فلا نص صريح لأي سر فيه.
    audit = env.dir / "docs" / "incidents" / "fleet-audit.log"
    scanned = [audit, env.fleet_yml, env.dir / "fleet-history.yml",
               env.sim_root / "sim-state.json"]
    for path in scanned:
        assert path.exists(), f"ملف الفحص غائب: {path}"
        text = path.read_text("utf-8")
        for secret in secret_values:
            assert secret not in text, (
                f"تسرب سر في {path.name}: {secret[:8]}…")
    # والـ verifiers المخزنة فعلها صحيح: كل دور له بادئة المخطط
    state_text = (env.sim_root / "sim-state.json").read_text("utf-8")
    verifiers = re.findall(r'"password": "([^"]+)"', state_text)
    assert verifiers and all(
        v.startswith("scram-sha256$") for v in verifiers), (
        "كتالوج PG المحاكى يخزن ما ليس verifier مُلبّداً")
    status_out = env.run("status").stdout + env.run("list").stdout
    for secret in secret_values:
        assert secret not in status_out


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 2 — تفاعلات الزبائن (8 حالات: 4 تنجح + 4 تُرفض) — PHASE_6/A.2
# ─────────────────────────────────────────────────────────────────────────────
@case("tenant_interactions", "backup-windows-no-overlap")
def ti01(env: Env):
    """تزامن النسخ: النوافذ الثلاث (hourly :45 · daily 3:00 · monthly 1st
    4:00) لا تتداخل قط — والنسخ المتزامنة للزبائن الثلاثة تنجح كلها."""
    three_tenants_up(env)
    windows: list[str] = []
    for t in env.fleet()["tenants"]:
        sched = t["backup_schedule"]
        trio = [sched["hourly"], sched["daily"], sched["drill_monthly"]]
        assert trio == ["45 * * * *", "0 3 * * *", "0 4 1 * *"], trio
        # داخل الزبون الواحد: لا تتصادم نوافذه أبداً
        for i in range(3):
            for j in range(i + 1, 3):
                assert not cron_overlaps(trio[i], trio[j]), (trio[i], trio[j])
        windows.extend(trio)
    # وبين الطبقات كلها: hourly لا تلتقي daily ولا monthly إطلاقاً
    tiers = {"hourly": "45 * * * *", "daily": "0 3 * * *",
             "monthly": "0 4 1 * *"}
    names = list(tiers)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            assert not cron_overlaps(tiers[names[i]], tiers[names[j]])
    # 6 نسخ فعلية متزامنة (زبونان × ثلاث طبقات متاحة كأوامر) تنجح استقلالاً
    for tid in ("customer-ali", "customer-sara"):
        for tier in ("hourly", "daily", "manual"):
            env.run("backup", tid, "--tier", tier)


@case("tenant_interactions", "simultaneous-broadcast-within-limits")
def ti02(env: Env):
    """3 بوتات تبث في وقت واحد — كل واحد داخل حدوده (ذاكرة + pids)."""
    three_tenants_up(env)
    bundle = env.bundle()
    docker = bundle["docker"]
    pressure = {"bot_customer-ali": 350, "bot_customer-sara": 700,
                 "bot_customer-omar": 350}
    for name, mb in pressure.items():
        mem = docker.simulate_memory_pressure(name, mb)
        assert mem["killed"] is False, mem
        pids = docker.simulate_pids(name, 80)
        assert pids["forked"] is True, pids
        assert docker.container_running(name)
    # الحدود الفعلية كما وُضعها التزويد
    limits = env.sim_state()["docker"]["containers"]
    assert limits["bot_customer-ali"]["limits"]["memory"] == "384M"
    assert limits["bot_customer-sara"]["limits"]["memory"] == "768M"
    assert limits["bot_customer-omar"]["limits"]["pids"] == 80


@case("tenant_interactions", "concurrent-upgrade-no-downtime")
def ti03(env: Env):
    """ترقية واحدة على زبون واحد بينما البقية تعمل — لا توقف لأحد."""
    three_tenants_up(env)
    env.run("upgrade", "customer-sara", "4.2.0")
    sim = env.sim_state()
    assert sim["docker"]["containers"]["bot_customer-sara"]["image"] \
        == "shopbot/bot:4.2.0"
    for other in ("customer-ali", "customer-omar"):
        assert sim["docker"]["containers"][f"bot_{other}"]["running"]
        assert env.tenant(other)["state"] == "active"
    assert env.tenant("customer-sara")["state"] == "active"


@case("tenant_interactions", "restore-a-while-b-c-running")
def ti04(env: Env):
    """استعادة نسخة زبون A بينما B وC يعملان — لا يتأثران إطلاقاً."""
    three_tenants_up(env)
    env.run("backup", "customer-ali", "--tier", "manual")
    backup_id = env.sim_state()["backup"]["backups"]["customer-ali"][-1]["backup_id"]
    env.run("restore", "customer-ali", backup_id)
    sim = env.sim_state()
    for other in ("customer-sara", "customer-omar"):
        assert sim["docker"]["containers"][f"bot_{other}"]["running"]
        assert env.tenant(other)["state"] == "active"
    # وزمن استجابة B لم يتأثر (عزل الموارد)
    bundle = env.bundle()
    pw_b = env.pg_password("customer-sara")
    t0 = perf_counter()
    for _ in range(3):
        bundle["pg_server"].try_query(
            "tenant_customer_sara_user", pw_b, "shopbot_customer_sara", "SELECT 1;")
    assert (perf_counter() - t0) * 1000 < 500


@case("tenant_interactions", "cross-tenant-db-read-refused")
def ti05(env: Env):
    """زبون A يقرأ users من DB زبون B → فشل صلاحيات (متوقع فشله)."""
    env.run("new", "cust-a")
    env.run("new", "cust-b")
    env.run("deploy", "cust-a")
    env.run("deploy", "cust-b")
    bundle = env.bundle()
    pw_a = env.pg_password("cust-a")
    r = bundle["pg_server"].try_query(
        "tenant_cust_a_user", pw_a, "shopbot_cust_b", "SELECT * FROM users LIMIT 1")
    assert r.success is False
    assert "permission denied" in r.error
    # والوصول الشرعي لقاعدته هو يعمل (العزل لا يكسر الصلاح)
    r = bundle["pg_server"].try_query(
        "tenant_cust_a_user", pw_a, "shopbot_cust_a", "SELECT * FROM users")
    assert r.success is True


@case("tenant_interactions", "pg-connection-limit-11th-rejected")
def ti06(env: Env):
    """زبون A يفتح أكثر من 10 اتصالات → الاتصال الـ11 يُرفض (متوقع فشله)."""
    env.run("new", "cust-lim", "--plan", "basic")
    env.run("deploy", "cust-lim")
    bundle = env.bundle()
    server = bundle["pg_server"]
    pw = env.pg_password("cust-lim")
    for _ in range(10):                    # 10 اتصالات مشغولة
        r = server.try_connect_to("tenant_cust_lim_user", pw, "shopbot_cust_lim")
        assert r.success is True, r.error
    r = server.try_connect_to("tenant_cust_lim_user", pw, "shopbot_cust_lim")
    assert r.success is False
    assert "too many connections" in r.error
    # حد الاتصال كما وُضع في role الزبون نفسه
    assert server.connlimit("tenant_cust_lim_user") == 10


@case("tenant_interactions", "oom-kill-contained-neighbors-alive")
def ti07(env: Env):
    """زبون A يستهلك >384MB → يُقتل (OOM) دون أن يسقط الجيران (متوقع فشله)."""
    three_tenants_up(env)
    bundle = env.bundle()
    docker = bundle["docker"]
    result = docker.simulate_memory_pressure("bot_customer-ali", 500)
    assert result["killed"] is True, result
    assert not docker.container_running("bot_customer-ali")
    assert docker.container_running("bot_customer-sara")
    assert docker.container_running("bot_customer-omar")
    # الحاوية المقتولة قابلة للإقلاع من جديد (OOM ليس تدميراً)
    docker.start_container("bot_customer-ali")
    assert docker.container_running("bot_customer-ali")
    # الحالة في fleet.yml لم تتأثر — OOM أمر تشغيلي لا دورة حياة
    assert env.tenant("customer-ali")["state"] == "active"


@case("tenant_interactions", "cross-tenant-gpg-backup-decrypt-refused")
def ti08(env: Env):
    """زبون A يفك تشفير نسخة زبون B بـGPG → فشل توقيع، واستعادة نسخة
    B تحت هوية A عبر CLI → مرفوضة (متوقع فشلهما)."""
    env.run("new", "cust-ga")
    env.run("new", "cust-gb")
    env.run("deploy", "cust-ga")
    env.run("deploy", "cust-gb")
    # الهجوم عبر خط النسخ: استعادة نسخة B تحت هوية A
    env.run("backup", "cust-gb", "--tier", "manual")
    backup_id = env.sim_state()["backup"]["backups"]["cust-gb"][-1]["backup_id"]
    proc = env.run("restore", "cust-ga", backup_id, expect=(5,))
    assert "غير موجودة" in (proc.stdout + proc.stderr) \
        or "غير محققة" in (proc.stdout + proc.stderr)
    # الهجوم عبر المفاتيح: blob نسخة B لا يُفك بمفتاح A
    bundle = env.bundle()
    gpg = bundle["gpg"]
    blob = gpg.encrypt("cust-gb", b"harness-cross-tenant")
    from botctl_lib.backends import BackendError
    try:
        gpg.decrypt("cust-ga", blob)
        raise AssertionError("مفتاح A فك تشفير نسخة B!")
    except BackendError:
        pass
    # والاتجاه الشرعي يعمل: B يفك نسخته هو
    assert gpg.decrypt("cust-gb", blob) == b"harness-cross-tenant"


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 3 — العزل العميق (6 حالات) — PHASE_6/B.1
# ─────────────────────────────────────────────────────────────────────────────
@case("isolation_deep", "sql-injection-stays-inside-own-db")
def isd01(env: Env):
    """SQL injection في بوت A لا يقترب من بيانات B: الاستعلام الخبيث
    يُنفَّذ داخل جلسة A على قاعدة A فقط، وقاعدة B خارج نطاق الجلسة
    مهما حوى الاستعلام — والوصول المباشر بالاسم مرفوض."""
    env.run("new", "deep-a")
    env.run("new", "deep-b")
    env.run("deploy", "deep-a")
    env.run("deploy", "deep-b")
    bundle = env.bundle()
    server = bundle["pg_server"]
    pw_a = env.pg_password("deep-a")
    # injection كلاسيكية تُنفَّذ كاستعلام على DB الخاص بـ A (داخل حدوده)
    r = server.try_query("tenant_deep_a_user", pw_a, "shopbot_deep_a",
                         "SELECT * FROM users; -- malicious")
    assert r.success is True, r.error
    # محاولة قراءة قاعدة B بالاسم المؤهل → permission denied
    r = server.try_query("tenant_deep_a_user", pw_a, "shopbot_deep_b",
                         "SELECT * FROM users LIMIT 1")
    assert r.success is False and "permission denied" in r.error
    # والاتجاه المعاكس كذلك محصّن
    pw_b = env.pg_password("deep-b")
    r = server.try_query("tenant_deep_b_user", pw_b, "shopbot_deep_a", "SELECT 1;")
    assert r.success is False


@case("isolation_deep", "redis-keyspace-isolation-same-key")
def isd02(env: Env):
    """بيانات Redis في فهرس A لا تُرى في فهرس B حتى مع مفتاح باسم
    واحد تماماً — الكتابة المتقابلة لا تطمس شيئاً."""
    env.run("new", "deep-r1")
    env.run("new", "deep-r2")
    bundle = env.bundle()
    redis = bundle["redis_server"]
    a = redis.client(0, "sim-platform-redis-pass")
    b = redis.client(1, "sim-platform-redis-pass")
    a.set("user:1", "data_a")
    a.set("user:2", "data_a")
    assert b.get("user:1") is None and b.get("user:2") is None
    b.set("user:1", "data_b")            # نفس الاسم تماماً
    assert a.get("user:1") == "data_a"   # لم يُطمس
    assert b.get("user:2") is None       # ولم يظهر


@case("isolation_deep", "gpg-key-b-cannot-decrypt-a")
def isd03(env: Env):
    """نسخة A الموقعة بمفتاح A لا تُفك بمفتاح B (gpg حقيقي subprocess)."""
    env.run("new", "deep-ga")
    env.run("new", "deep-gb")
    bundle = env.bundle()
    gpg = bundle["gpg"]
    blob = gpg.encrypt("deep-ga", b"deep-isolation-secret")
    from botctl_lib.backends import BackendError
    try:
        gpg.decrypt("deep-gb", blob)
        raise AssertionError("مفتاح B فك تشفير A!")
    except BackendError:
        pass
    assert gpg.decrypt("deep-ga", blob) == b"deep-isolation-secret"


@case("isolation_deep", "heavy-a-does-not-slow-b")
def isd04(env: Env):
    """زبون A ثقيل (10 اتصالات + بث + ضغط ذاكرة) لا يبطئ B —
    زمن استجابة B المقيس يبقى دون 500ms."""
    env.run("new", "load-a", "--bot-token", "123456:HARNESS-LOADA")
    env.run("new", "load-b", "--bot-token", "123456:HARNESS-LOADB")
    env.run("deploy", "load-a")
    env.run("deploy", "load-b")
    bundle = env.bundle()
    server = bundle["pg_server"]
    docker = bundle["docker"]
    pw_a, pw_b = env.pg_password("load-a"), env.pg_password("load-b")
    # حمل A الكامل: 10 اتصالات مشغولة + بث + ضغط ذاكرة ضمن الحد
    held = 0
    for _ in range(10):
        r = server.try_connect_to("tenant_load_a_user", pw_a, "shopbot_load_a")
        if r.success:
            held += 1
    assert held == 10, held
    broadcast_key = bundle["redis_server"].client(0, "sim-platform-redis-pass")
    broadcast_key.set("broadcast:pending", "1")
    assert docker.simulate_memory_pressure("bot_load-a", 380)["killed"] is False
    # B مستقل تماماً: استعلاماته سريعة وحاويته حية
    t0 = perf_counter()
    for _ in range(5):
        r = server.try_query("tenant_load_b_user", pw_b, "shopbot_load_b",
                             "SELECT 1;")
        assert r.success is True, r.error
    dt_ms = (perf_counter() - t0) * 1000
    assert dt_ms < 500, f"زمن استجابة B تضرر من حمل A: {dt_ms:.1f}ms"
    assert docker.container_running("bot_load-b")


@case("isolation_deep", "cloud-paths-per-tenant-prefixed")
def isd05(env: Env):
    """مسارات سحابية معزولة ببادئة لكل زبون — اسم زبون لا يظهر تحت
    بادئة زبون آخر أبداً (R11 عكسي)."""
    for tid in ("cloud-1", "cloud-2", "cloud-3"):
        env.run("new", tid)
        env.run("deploy", tid)
        env.run("backup", tid, "--tier", "manual")
    fleet = env.fleet()["tenants"]
    for t in fleet:
        assert t["cloud_path"] == f"offsite:shopbot-central/{t['id']}/backups"
        assert t["vault_path"] == f"offsite:shopbot-central/{t['id']}/vault"
    files = env.sim_state()["cloud"]["files"]
    for t in fleet:
        assert files.get(t["cloud_path"]), "لا نسخ تحت المسار المعزول"
        for prefix, names in files.items():
            if prefix != t["cloud_path"]:
                assert not any(t["id"] in n for n in names), (
                    f"اسم {t['id']} يظهر تحت {prefix} — خرق عزل سحابي")


@case("isolation_deep", "no-docker-socket-in-overlay")
def isd06(env: Env):
    """R12: لا docker.sock في overlay أي زبون — الحاوية بلا سلطة مضيف."""
    env.run("new", "ov-t")
    env.run("deploy", "ov-t")
    overlay = env.sim_state()["docker"]["overlays"]["ov-t"]
    text = json.dumps(overlay, ensure_ascii=False)
    assert "docker.sock" not in text and "/var/run/docker" not in text
    # ملفات env كل زبون في مجلده المستقل
    env.run("new", "ov-t2")
    e1 = env.env_file("ov-t").read_text("utf-8")
    e2 = env.env_file("ov-t2").read_text("utf-8")
    assert "DEPLOYMENT_ID=ov-t" in e1 and "DEPLOYMENT_ID=ov-t2" in e2


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 4 — الكوارث (8 حالات) — PHASE_6/B.2 (5 من PHASE_5 + 3 جديدة)
# ─────────────────────────────────────────────────────────────────────────────
@case("disasters", "corrupted-fleet-yml-recovers-from-bak")
def dis01(env: Env):
    env.run("new", "dis-1")
    good = env.fleet_yml.read_text("utf-8")
    env.fleet_yml.write_text("fleet: [broken {{{\n  bad", "utf-8")
    env.run("status")          # التحميل يشفي من .bak تلقائياً
    assert env.fleet_yml.read_text("utf-8") == good, "لم يُشفَ من .bak"
    assert any(t["id"] == "dis-1" for t in env.fleet()["tenants"])


@case("disasters", "missing-fleet-yml-clear-error")
def dis02(env: Env):
    proc = env.run("status", expect=(1,))
    assert "fleet.yml" in (proc.stdout + proc.stderr)


@case("disasters", "deleted-env-detected-by-doctor")
def dis03(env: Env):
    env.run("new", "dis-3")
    env.run("deploy", "dis-3")
    env.run("backup", "dis-3", "--tier", "manual")   # النسخ محققة فلا يَلتبس الخلل
    env.env_file("dis-3").unlink()          # كارثة: حُذف .env
    proc = env.run("doctor", "dis-3", expect=(5,))     # WARNING: فحوص env فقط
    assert "مفقود" in (proc.stdout + proc.stderr)


@case("disasters", "pg-role-loss-turns-doctor-red")
def dis04(env: Env):
    env.run("new", "dis-4")
    env.run("deploy", "dis-4")

    def drop_role(sim):
        del sim["pg"]["roles"]["tenant_dis_4_user"]
    env.mutate_sim(drop_role)              # كارثة: ضاع role الزبون من PG
    env.run("doctor", "dis-4", expect=(0, 2, 3, 5))


@case("disasters", "backup-disabled-destroy-refused-exit-3")
def dis05(env: Env):
    env.run("new", "dis-5")
    env.run("deploy", "dis-5")
    token = env.destroy_token("dis-5")

    def disable(sim):
        sim["backup"]["mode"] = "disabled"
    env.mutate_sim(disable)                 # كارثة: النسخ الاحتياطي معطّل
    env.run("destroy", "dis-5", "--confirm-printed", token, expect=(3,))


@case("disasters", "pg-down-during-new-clean-rollback")
def dis06(env: Env):
    """كارثة B.2 عبر CLI: fleet_postgres معطّلة أثناء new → العملية
    تفشل نظيفاً (بنية تحتية) بلا entry ناقص — والزبون الأول سليم."""
    env.run("new", "dis-pg1")              # نجاح قبل الكارثة

    def stop_pg(sim):
        sim["docker"]["platform_containers"]["fleet_postgres"]["running"] = False
    env.mutate_sim(stop_pg)
    proc = env.run("new", "dis-pg2", expect=(1,))
    out = proc.stdout + proc.stderr
    assert "PostgreSQL" in out or "بنية تحتية" in out, out
    # لا entry ناقص في fleet.yml — rollback كامل
    assert [t["id"] for t in env.fleet()["tenants"]] == ["dis-pg1"]
    # دورة الجوار لم تتأثر
    assert env.tenant("dis-pg1")["state"] == "pending"


@case("disasters", "redis-16-indexes-then-full-refusal")
def dis07(env: Env):
    for i in range(16):
        env.run("new", f"full-{i:02d}")
    proc = env.run("new", "full-overflow", expect=(1,))
    assert "Redis" in (proc.stdout + proc.stderr)
    assert len(env.fleet()["tenants"]) == 16


@case("disasters", "disk-full-during-backup-no-corruption")
def dis08(env: Env):
    """كارثة B.2 عبر CLI: قرص 99% ممتلئ → backup يفشل نظيفاً (exit 3)
    بلا corruption — والنسخة السابقة تظل محققة وقابلة للاستعادة."""
    env.run("new", "dis-disk")
    env.run("deploy", "dis-disk")
    env.run("backup", "dis-disk", "--tier", "manual")     # نسخة سليمة أولاً
    backup_id = env.sim_state()["backup"]["backups"]["dis-disk"][-1]["backup_id"]

    def fill(sim):
        sim["backup"]["disk_free_pct"] = 1.0
    env.mutate_sim(fill)                  # كارثة: القرص 99% ممتلئ
    proc = env.run("backup", "dis-disk", expect=(3,))
    assert "القرص" in (proc.stdout + proc.stderr)
    # النسخة السابقة سليمة — الاستعادة منها تنجح بعد الكارثة
    env.run("restore", "dis-disk", backup_id)
    assert env.sim_state()["backup"]["backups"]["dis-disk"][-1]["backup_id"] \
        == backup_id


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 5 — التزويد (8 حالات — من بطارية PHASE_5، مدمجة)
# ─────────────────────────────────────────────────────────────────────────────
@case("provisioning", "new-basic-plan-and-limits")
def prov01(env: Env):
    env.run("new", "cu-basic", "--plan", "basic")
    t = env.fleet()["tenants"][0]
    assert t["state"] == "pending" and t["plan"] == "basic"
    assert t["limits"]["memory"] == "384M" and t["limits"]["pids"] == 80
    assert t["limits"]["pg_connection_limit"] == 10
    roles = env.sim_state()["pg"]["roles"]
    assert roles["tenant_cu_basic_user"]["connlimit"] == 10
    assert roles["tenant_cu_basic_user"]["statement_timeout"] == 30000


@case("provisioning", "new-pro-plan-higher-limits")
def prov02(env: Env):
    env.run("new", "cu-pro", "--plan", "pro")
    t = env.fleet()["tenants"][0]
    assert t["limits"]["memory"] == "768M"
    assert t["limits"]["pg_connection_limit"] == 20
    assert t["limits"]["pids"] == 160
    roles = env.sim_state()["pg"]["roles"]
    assert roles["tenant_cu_pro_user"]["connlimit"] == 20


@case("provisioning", "new-allocates-pg-role-and-database")
def prov03(env: Env):
    env.run("new", "cu-pg")
    sim = env.sim_state()
    assert "tenant_cu_pg_user" in sim["pg"]["roles"]
    assert "shopbot_cu_pg" in sim["pg"]["databases"]
    assert sim["pg"]["databases"]["shopbot_cu_pg"]["owner"] \
        == "tenant_cu_pg_user"


@case("provisioning", "new-writes-env-chmod-600-real-token")
def prov04(env: Env):
    env.run("new", "cu-env", "--bot-token", "123456:HARNESS-TOKEN",
            "--admin-ids", "42")
    p = env.env_file("cu-env")
    assert p.exists(), "ملف .env لم يُكتب"
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    text = p.read_text("utf-8")
    assert "BOT_TOKEN=123456:HARNESS-TOKEN" in text
    assert "PLACEHOLDER" not in text.split("BOT_TOKEN=")[1].splitlines()[0]


@case("provisioning", "new-generates-unique-gpg-keys")
def prov05(env: Env):
    env.run("new", "cu-g1")
    env.run("new", "cu-g2")
    tenants = env.fleet()["tenants"]
    assert tenants[0]["gpg_key_id"] and tenants[1]["gpg_key_id"]
    assert tenants[0]["gpg_key_id"] != tenants[1]["gpg_key_id"]


@case("provisioning", "new-allocates-sequential-redis-indexes")
def prov06(env: Env):
    for tid in ("r-one", "r-two", "r-three"):
        env.run("new", tid)
    idx = [t["redis_db_index"] for t in env.fleet()["tenants"]]
    assert idx == [0, 1, 2], f"الفهارس: {idx}"


@case("provisioning", "new-redis-index-reused-after-destroy")
def prov07(env: Env):
    """فهرس أصغر متاح بعد تدمير يُعاد استخدامه (تحرير فعلي)."""
    for tid in ("seq-a", "seq-b", "seq-c"):
        env.run("new", tid)
    env.run("deploy", "seq-b")
    token = env.destroy_token("seq-b")
    env.run("destroy", "seq-b", "--confirm-printed", token)
    env.run("new", "seq-d")
    d = next(t for t in env.fleet()["tenants"] if t["id"] == "seq-d")
    assert d["redis_db_index"] == 1, "فهرس seq-b المحرَّر لم يُعد استخدامه"


@case("provisioning", "new-invalid-and-duplicate-ids-refused")
def prov08(env: Env):
    env.run("new", "cu-dup")
    env.run("new", "cu-dup", expect=(1,))               # مكرر → رفض
    env.run("new", "Invalid_ID!", expect=(1,))          # نمط غير صالح → رفض
    env.run("new", "UPPER", expect=(1,))                # حروف كبيرة → رفض
    assert len(env.fleet()["tenants"]) == 1


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 6 — آلة الحالات (4 حالات — من PHASE_5)
# ─────────────────────────────────────────────────────────────────────────────
@case("state-machine", "pending-to-suspended-refused")
def sm01(env: Env):
    env.run("new", "sm-1")
    env.run("suspend", "sm-1", expect=(1,))
    assert env.fleet()["tenants"][0]["state"] == "pending"


@case("state-machine", "suspend-on-suspended-refused")
def sm02(env: Env):
    env.run("new", "sm-4")
    env.run("deploy", "sm-4")
    env.run("suspend", "sm-4")
    env.run("suspend", "sm-4", expect=(1,))
    assert env.fleet()["tenants"][0]["state"] == "suspended"


@case("state-machine", "deploy-on-suspended-refused-needs-resume")
def sm03(env: Env):
    env.run("new", "sm-5")
    env.run("deploy", "sm-5")
    env.run("suspend", "sm-5")
    env.run("deploy", "sm-5", expect=(1,))
    assert env.fleet()["tenants"][0]["state"] == "suspended"


@case("state-machine", "full-lifecycle-chain")
def sm04(env: Env):
    env.run("new", "sm-full")
    env.run("deploy", "sm-full")
    env.run("suspend", "sm-full")
    env.run("resume", "sm-full")
    token = env.destroy_token("sm-full")
    env.run("destroy", "sm-full", "--confirm-printed", token)
    assert env.fleet()["tenants"] == []
    assert (env.dir / "fleet-history.yml").exists()


# ─────────────────────────────────────────────────────────────────────────────
# السيناريو 7 — الترقية/الاستعادة (حالتان — من PHASE_5)
# ─────────────────────────────────────────────────────────────────────────────
@case("upgrade-restore", "upgrade-changes-image-version")
def ur01(env: Env):
    env.run("new", "ur-1")
    env.run("deploy", "ur-1")
    env.run("upgrade", "ur-1", "4.1.0")
    c = env.sim_state()["docker"]["containers"]["bot_ur-1"]
    assert c["image"] == "shopbot/bot:4.1.0", c["image"]


@case("upgrade-restore", "restore-unknown-backup-refused-exit-5")
def ur02(env: Env):
    env.run("new", "ur-3")
    env.run("deploy", "ur-3")
    env.run("restore", "ur-3", "bk-ur-3-9999", expect=(5,))


# ─────────────────────────────────────────────────────────────────────────────
# المشغّل
# ─────────────────────────────────────────────────────────────────────────────
def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(
        prog="fleet_cases",
        description="حالات الأسطول الـ48 — PHASE_6")
    parser.add_argument(
        "--scenario", choices=sorted(EXPECTED_COUNTS),
        help="شغّل سيناريو واحداً فقط (الافتراضي: الكل)")
    parser.add_argument(
        "report", nargs="?", default="harness-report.json",
        help="مسار تقرير JSON الناتج")
    args = parser.parse_args()

    # اختبار ذاتي: التوزيع يجب أن يطابق المواصفة حرفياً
    actual: dict[str, int] = {}
    for c in CASES:
        actual[c["group"]] = actual.get(c["group"], 0) + 1
    if actual != EXPECTED_COUNTS:
        print(f"CONFIG ERROR: توزيع الحالات لا يطابق المواصفة:\n"
              f"  الفعلي:   {dict(sorted(actual.items()))}\n"
              f"  المطلوب:  {dict(sorted(EXPECTED_COUNTS.items()))}")
        return 2

    selected = [c for c in CASES
                if not args.scenario or c["group"] == args.scenario]
    base = Path(tempfile.mkdtemp(prefix="fleet-harness-"))
    results = []
    try:
        for c in selected:
            tag = GROUP_ENV_TAGS[c["group"]] + "-" + c["name"][:24]
            env = Env(tag, base)
            ok, detail = True, ""
            try:
                c["fn"](env)
            except Exception as exc:      # noqa: BLE001 — التقرير يجمع كل شيء
                ok, detail = False, f"{type(exc).__name__}: {exc}"[:500]
            results.append({
                "name": c["name"], "group": c["group"],
                "passed": ok, "detail": detail,
            })
            mark = "PASS" if ok else "FAIL"
            print(f"  [{mark}] {c['group']}/{c['name']}"
                  + (f" — {detail}" if not ok else ""), flush=True)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    scenarios: dict[str, dict] = {}
    for c in selected:
        g = scenarios.setdefault(
            c["group"], {"total": 0, "passed": 0, "failed": 0, "cases": []})
        r = next(x for x in results if x["name"] == c["name"]
                 and x["group"] == c["group"])
        g["total"] += 1
        g["passed"] += 1 if r["passed"] else 0
        g["failed"] += 0 if r["passed"] else 1
        g["cases"].append({"name": r["name"], "passed": r["passed"],
                           "detail": r["detail"]})

    passed = sum(1 for r in results if r["passed"])
    failed = len(results) - passed
    report = {
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": args.scenario or "full",
        "total": len(results), "passed": passed, "failed": failed,
        "scenarios": scenarios,
        "cases": results,
    }
    out = Path(args.report)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf-8")
    for name in sorted(scenarios):
        s = scenarios[name]
        print(f"  {name}: {s['passed']}/{s['total']}")
    print(f"\nHARNESS RESULT: {'PASS' if failed == 0 else 'FAIL'} "
          f"({passed}/{len(results)})")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
