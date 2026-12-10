"""اختبارات PHASE_8 (pre-flight جلسة 2026-11-14) — أدوات مرحلة الزبائن
الحقيقيين والكثافة:

    A. botctl doctor --all      فحص كل النشطين دفعة واحدة (المهمة 29.1)
    B. status الجماعي           عمودا bk/dr = آخر نسخة/دريل (معيار G-F3/5)
    C. density_check.py         العتبات والقرار GO/NO-GO (الذاكرة تحكم)
    D. عقود الملفات             سكربتات البوابة والـsoak اليومي موجودة
                                وتُفهم بـ bash -n وبنودها الثمانية حاضرة

كلها بلا سيرفر ولا docker حقيقي (قاعدة المرحلة) — sim backends + دوال
نقية + عقود ثابتة على النصوص.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "scripts"))

import density_check as dc  # بعد ضبط المسار أعلاه
from botctl_lib import commands as commands_mod  # بعد ضبط المسار أعلاه
from botctl_lib import tenant as tenant_mod  # بعد ضبط المسار أعلاه

FLEET_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_ROOT = os.path.abspath(os.path.join(FLEET_ROOT, "..", ".."))


def _args(**kw):
    """Namespace بمعاملات doctor/status الافتراضية — كما يبنيها parser."""
    base = {"tenant_id": None, "all": False, "sql": False, "json": False,
            "fleet": "", "dry_run": False}
    base.update(kw)
    return SimpleNamespace(**base)


# ─────────────────────────────────────────────────────────────────────────────
# A. doctor --all — كل النشطين دفعة واحدة (فجوة المهمة 29.1 في الوثيقة)
# ─────────────────────────────────────────────────────────────────────────────
class TestDoctorAll:
    def test_doctor_all_aggregates_active_and_skips_others(
            self, sim_env, capsys):
        """--all يفحص النشطين فقط ويتخطى المعلّق/غير المنشور بإشعار،
        ورمز الخروج أسوأ نتيجة (كله أخضر = 0)."""
        st = sim_env.state
        for tid in ("alpha", "bravo"):
            tenant_mod.new(st, tid, "basic", bot_token=f"123:TT-{tid}")
            tenant_mod.deploy(st, tid)
            tenant_mod.backup(st, tid)                 # يخضّر backup-verified
        tenant_mod.suspend(st, "bravo")                # suspended → يتخطى
        tenant_mod.new(st, "charlie", "basic",
                       bot_token="123:TT-charlie")     # pending → يتخطى

        rc = commands_mod._doctor_all(
            st, _args(all=True, json=True))
        out = capsys.readouterr().out
        data = json.loads(out)
        assert rc == 0, data
        assert [c["id"] for c in data["checked"]] == ["alpha"]
        assert data["skipped"] == ["bravo (suspended)", "charlie (pending)"]
        assert data["checked"][0]["status"] == "OK"
        assert data["checked"][0]["total"] == 18       # الفحوص الـ18 كاملة

    def test_doctor_all_worst_exit_wins(self, sim_env, capsys):
        """زبون أحمر واحد يلوّن المجموع برمزه — لا يُخفي فشل جار."""
        st = sim_env.state
        for tid in ("alpha", "bravo"):
            tenant_mod.new(st, tid, "basic", bot_token=f"123:TT-{tid}")
            tenant_mod.deploy(st, tid)
            tenant_mod.backup(st, tid)
        # كارثة مُدارة: .env زبون محذوف → WARNING (رمز 5) لا عزل مكسور
        os.unlink(sim_env.backends["docker"].env_path("bravo"))

        rc = commands_mod._doctor_all(st, _args(all=True, json=True))
        data = json.loads(capsys.readouterr().out)
        assert rc == 5, data
        assert len(data["checked"]) == 2
        assert data["checked"][0]["id"] == "alpha"
        assert data["checked"][0]["exit_code"] == 0
        assert data["checked"][1]["id"] == "bravo"
        assert data["checked"][1]["exit_code"] == 5
        assert data["checked"][1]["issues"]            # دليل الفشل حاضر

    def test_doctor_without_tenant_or_all_is_usage_error(
            self, sim_env, capsys):
        """doctor بلا معرف وبلا --all = خطأ استخدام واضح (1) لا صمت."""
        tenant_mod.new(sim_env.state, "alpha", "basic", bot_token="123:TT-a")
        rc = commands_mod.cmd_doctor(
            _args(tenant_id=None, all=False, fleet=sim_env.fleet_yml))
        assert rc == commands_mod.EXIT_ERROR
        assert "حدد زبوناً" in capsys.readouterr().err

    def test_parser_wiring_for_all_and_optional_tenant(self):
        """الparser يقبل --all ويجعل المعرف اختيارياً — توافق الاستدعاءات
        القديمة (doctor <id>) محفوظ حرفياً."""
        p = commands_mod.build_parser()
        a = p.parse_args(["doctor", "--all", "--fleet", "x"])
        assert a.all is True and a.tenant_id is None
        b = p.parse_args(["doctor", "t1", "--fleet", "x"])
        assert b.all is False and b.tenant_id == "t1"
        c = p.parse_args(["doctor", "--all", "--sql", "--fleet", "x"])
        assert c.sql is True


# ─────────────────────────────────────────────────────────────────────────────
# B. status الجماعي — bk/dr في صف الجميع (معيار G-F3/5 كان فردياً فقط)
# ─────────────────────────────────────────────────────────────────────────────
class TestStatusCollective:
    def test_table_shows_backup_and_drill_dates(self, sim_env, capsys):
        """صف الزبون الجماعي يعرض bk[تاريخ] وdr[تاريخ|never] — grep المهمة
        23.1/29.1 يعمل من الأمر الجماعي مباشرة."""
        st = sim_env.state
        for tid in ("alpha", "bravo"):
            tenant_mod.new(st, tid, "basic", bot_token=f"123:TT-{tid}")
            tenant_mod.deploy(st, tid)
        st.get_tenant("alpha").last_backup_at = "2026-11-14T03:45:00Z"
        st.get_tenant("alpha").last_drill_at = "2026-11-01T04:00:00Z"
        st.save()

        rc = commands_mod.cmd_status(
            _args(tenant_id=None, fleet=sim_env.fleet_yml))
        out = capsys.readouterr().out
        assert rc == commands_mod.EXIT_OK
        alpha = next(ln for ln in out.splitlines() if "alpha" in ln)
        bravo = next(ln for ln in out.splitlines() if "bravo" in ln)
        assert "bk[2026-11-14]" in alpha and "dr[2026-11-01]" in alpha
        assert "bk[never]" in bravo and "dr[never]" in bravo
        # التوافق الخلفي: أعمدة مواصفة PHASE_6/A.1 بقيت كما هي
        assert "active" in alpha and "mem[384M]" in alpha
        assert "redis[0]" in alpha and "redis[1]" in bravo

    def test_json_rows_include_drill_and_backup(self, sim_env, capsys):
        """--json الجماعي يحمل last_drill_at/last_backup_at لكل صف —
        تستهلكه soak_daily.sh وverify_gf3.sh (البندان 5-6)."""
        st = sim_env.state
        tenant_mod.new(st, "alpha", "basic", bot_token="123:TT-a")
        tenant_mod.deploy(st, "alpha")
        st.get_tenant("alpha").last_drill_at = "2026-11-01T04:00:00Z"
        st.save()
        commands_mod.cmd_status(
            _args(tenant_id=None, json=True, fleet=sim_env.fleet_yml))
        data = json.loads(capsys.readouterr().out)
        row = data["tenants"][0]
        assert row["id"] == "alpha"
        assert row["last_drill_at"] == "2026-11-01T04:00:00Z"
        assert row["last_backup_at"] in ("", "never") or \
            row["last_backup_at"]


# ─────────────────────────────────────────────────────────────────────────────
# C. density_check — القاعدة الحاكمة: الذاكرة تحكم والعدد يُقاس
# ─────────────────────────────────────────────────────────────────────────────
class TestDensityPureFunctions:
    def test_mb_from_human_variants(self):
        assert dc.mb_from_human("384M") == 384.0
        assert dc.mb_from_human("768MiB") == 768.0
        assert dc.mb_from_human("163.2MiB") == 163.2
        assert dc.mb_from_human("1.5GiB") == 1536.0
        assert dc.mb_from_human("garbage") == 0.0
        assert dc.mb_from_human("") == 0.0

    def test_parse_meminfo(self):
        text = ("MemTotal:       2048000 kB\n"
                "MemFree:         900000 kB\n"
                "MemAvailable:    614400 kB\n")
        assert dc.parse_meminfo(text) == (2048000, 614400)
        assert dc.parse_meminfo("") == (0, 0)

    def test_parse_docker_mem(self):
        assert dc.parse_docker_mem("163.2MiB / 384MiB") == (163.2, 384.0)
        assert dc.parse_docker_mem("جديد") == (0.0, 0.0)

    def test_verdict_bands_match_plan_thresholds(self):
        """عتبات الخطة معَمَّمة كنسب: <70% أخضر (هامش ≥30%)، 70-85 متابعة
        بمراقبة، ≥85 توقف (1.7GB من 2GB = 85% بالضبط → STOP)."""
        assert dc.verdict_from_pct(69.9)["action"] == "GO"
        assert dc.verdict_from_pct(69.9)["level"] == "GREEN"
        assert dc.verdict_from_pct(70.0)["action"] == "PROCEED-WATCH"
        assert dc.verdict_from_pct(84.9)["action"] == "PROCEED-WATCH"
        stop = dc.verdict_from_pct(85.0)
        assert stop["action"] == "STOP" and stop["level"] == "RED"
        assert "R2G ثان" in dc.verdict_from_pct(99.0)["message"]
        # R2G بالأرقام الأصلية: 1390/2048=67.9% أخضر، 1740/2048=84.9% متابعة،
        # 1750/2048=85.4% توقف — الخطة 1.6GB/1.7GB تعمل بلا تعديل عتبات
        assert dc.verdict_from_pct(1390 / 2048 * 100)["action"] == "GO"
        assert dc.verdict_from_pct(1740 / 2048 * 100)[
            "action"] == "PROCEED-WATCH"
        assert dc.verdict_from_pct(1750 / 2048 * 100)["action"] == "STOP"

    def test_check_container_matrix(self):
        # سليم تماماً
        assert dc.check_container("bot_x", 163.0, 384.0, 384.0) == []
        # قرب الحد (أصفر تحذيري)
        near = dc.check_container("bot_x", 360.0, 384.0, 384.0)
        assert len(near) == 1 and near[0]["type"] == "near-limit"
        # فوق حد الخطة (يجب أن يستحيل مع mem_limit — وجوده = حداً وهمياً)
        over = dc.check_container("bot_x", 400.0, 384.0, 384.0)
        assert any(v["type"] == "over-plan" and v["severity"] == "RED"
                   for v in over)
        # حد docker ≠ حد الخطة (overlay غير مطبَّق — درس G0fix2)
        mismatch = dc.check_container("bot_x", 163.0, 2048.0, 384.0)
        assert any(v["type"] == "limit-mismatch" and v["severity"] == "RED"
                   for v in mismatch)


class TestDensitySnapshot:
    def test_collect_snapshot_with_fake_docker(self, sim_env, monkeypatch):
        """لقطة كاملة ببيئة sim + docker وهمي: الخطة تُقرأ من fleet.yml،
        الحاويات تُطابق، والقرار يُبنى على العتبات (بلا أثر جانبي)."""
        st = sim_env.state
        tenant_mod.new(st, "alpha", "basic", bot_token="123:TT-a")
        tenant_mod.deploy(st, "alpha")
        tenant_mod.new(st, "bravo", "pro", bot_token="123:TT-b")
        tenant_mod.deploy(st, "bravo")

        monkeypatch.setattr(dc, "_docker_stats", lambda: {
            "bot_alpha": (163.2, 384.0),
            "bot_bravo": (401.0, 768.0),
            "fleet_postgres": (98.0, 256.0),
            "fleet_redis": (12.0, 64.0),
        })
        snap = dc.collect_snapshot(sim_env.fleet_yml, None, "alpha",
                                   dc.GO_PCT, dc.STOP_PCT, "اختبار")
        assert snap["after_tenant"] == "alpha" and snap["note"] == "اختبار"
        assert 0 < snap["mem"]["used_pct"] <= 100
        bots = {b["tenant"]: b for b in snap["bots"]}
        assert bots["alpha"]["limit_mb"] == 384.0
        assert bots["bravo"]["limit_mb"] == 768.0          # خطة pro
        assert bots["bravo"]["pct"] == round(401.0 / 768.0 * 100, 1)
        assert {p["name"] for p in snap["platform"]} == {
            "fleet_postgres", "fleet_redis"}
        assert snap["violations"] == []                    # كله ضمن الحدود
        assert snap["overcommit"]["limits_mb"] == 384.0 + 768.0 + 256.0 + 64.0

    def test_collect_snapshot_container_violation_lowers_verdict(
            self, sim_env, monkeypatch):
        """تجاوز أحمر في حاوية يخفض القرار إلى STOP فوراً — عزل الموارد
        مكسور ولو كان هامش الذاكرة الكلي مريحاً."""
        st = sim_env.state
        tenant_mod.new(st, "alpha", "basic", bot_token="123:TT-a")
        tenant_mod.deploy(st, "alpha")
        monkeypatch.setattr(dc, "_docker_stats", lambda: {
            "bot_alpha": (512.0, 512.0),                   # حد docker ≠ 384
        })
        snap = dc.collect_snapshot(sim_env.fleet_yml, None, None,
                                   dc.GO_PCT, dc.STOP_PCT, None)
        assert any(v["type"] == "limit-mismatch"
                   for v in snap["violations"])
        assert snap["verdict"]["action"] == "STOP"

    def test_total_mb_override_is_planning_only(self, sim_env, monkeypatch):
        """--total-mb يقيس الاستهلاك الملموس نفسه على مقام أكبر (تقدير
        ترقية R2G→R4G) — لا يزوّر القياس إلى 100%."""
        tenant_mod.new(sim_env.state, "alpha", "basic", bot_token="123:TT-a")
        monkeypatch.setattr(dc, "_docker_stats", dict)
        snap = dc.collect_snapshot(sim_env.fleet_yml, 65536.0, None,
                                   dc.GO_PCT, dc.STOP_PCT, None)
        assert snap["mem"]["total_mb"] == 65536.0
        assert snap["mem"]["used_pct"] < 100.0
        assert snap["verdict"]["level"] == "GREEN"

    def test_render_and_append_log(self, tmp_path):
        """الكتلة تُرسم بقابلة للقراءة والسجل يُنشأ بترويسة ثم ينمو —
        لا لمس لملف السجل الحقيقي (tmp_path معزول)."""
        snap = {
            "ts": "2026-11-14T10:00:00Z", "after_tenant": "customer-02",
            "note": None,
            "mem": {"total_mb": 2048.0, "used_mb": 1390.0,
                    "used_pct": 67.9, "margin_pct": 32.1},
            "verdict": {"level": "GREEN", "action": "GO",
                        "message": "GO — أضف الزبون التالي"},
            "bots": [{"name": "bot_trial-01", "used_mb": 163.0,
                      "limit_mb": 384.0}],
            "platform": [{"name": "fleet_postgres", "used_mb": 98.0,
                          "limit_mb": 256.0}],
            "violations": [],
            "overcommit": {"limits_mb": 640.0, "total_mb": 2048.0,
                           "pct": 31.3},
        }
        block = dc.render_block(snap)
        assert "density snapshot" in block and "customer-02" in block
        assert "GO" in block and "overcommit" in block

        log = str(tmp_path / "sub" / "density.md")
        dc.append_log(snap, log)
        with open(log, encoding="utf-8") as fh:
            text1 = fh.read()
        assert "سجل كثافة الصندوق" in text1          # ترويسة الملف الجديد
        assert "density snapshot" in text1
        dc.append_log(snap, log)
        with open(log, encoding="utf-8") as fh:
            assert fh.read().count("density snapshot") == 2  # إلحاق لا استبدال


# ─────────────────────────────────────────────────────────────────────────────
# D. عقود ملفات PHASE_8 — السكربتات موجودة، سليمة البنية، وبنودها حاضرة
# ─────────────────────────────────────────────────────────────────────────────
class TestPhase8Contracts:
    def _script(self, *parts):
        path = os.path.join(REPO_ROOT, *parts)
        assert os.path.isfile(path), path
        return path

    def test_scripts_parse_with_bash_n(self):
        for parts in (("ops", "fleet", "verify_gf3.sh"),
                      ("ops", "fleet", "scripts", "soak_daily.sh"),
                      ("ops", "fleet", "scripts", "density_check.py"),
                      ("ops", "fleet", "botctl")):
            path = self._script(*parts)
            if path.endswith(".sh") or not path.endswith(".py"):
                subprocess.run(["bash", "-n", path], check=True,
                               capture_output=True)
            else:
                subprocess.run([sys.executable, "-m", "py_compile", path],
                               check=True, capture_output=True)

    def test_verify_gf3_carries_the_eight_criteria(self):
        with open(self._script("ops", "fleet", "verify_gf3.sh"),
                  encoding="utf-8") as fh:
            text = fh.read()
        for marker in ("--min-active", "--soak-days", "--prometheus-url",
                       "── [1]", "── [2]", "── [3]", "── [4]", "── [5]",
                       "── [6]", "── [7]", "── [8]",
                       "verify_bringup.sh --fleet --tenant",
                       "update_prometheus_targets.py", "حدود الحاويات"):
            assert marker in text, marker
        # القرار المسجل: العتبة تحكم — البوابة تُخالف لو تجاوزتها ولو
        # تحقق العدد
        assert "85" in text and "70" in text
        assert "R4G" in text                        # --min-active 5 سيناريو

    def test_soak_daily_covers_daily_checklist(self):
        with open(self._script("ops", "fleet", "scripts", "soak_daily.sh"),
                  encoding="utf-8") as fh:
            text = fh.read()
        for marker in ("--day", "doctor --all", "launch-log.md.density",
                       "rclone lsjson", "25", "30", "85%",
                       "fleet-issues.md"):
            assert marker in text, marker

    def test_fleet_issues_carries_phase8_and_gf3_table(self):
        with open(self._script("docs", "incidents", "fleet-issues.md"),
                  encoding="utf-8") as fh:
            text = fh.read()
        assert "PHASE_8" in text
        assert "سجل بوابة G-F3" in text
        for row in ("زبائن نشطون", "هامش الذاكرة", "الفحوص الـ18",
                    "دريل", "MinIO", "Prometheus", "حدود الحاويات"):
            assert row in text, row

    def test_workorder_phase8_exists(self):
        """أمر العمل (دليل الأيام 22-31) داخل المستودع — النمط المتبع:
        الخطة خارج المستودع مفاهيمية، والدليل الفعلي هنا."""
        path = self._script("docs", "workorders", "PHASE_8_FLEET_CUSTOMER.md")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        assert "اليوم 22" in text and "اليوم 31" in text
        assert "verify_gf3.sh" in text and "density_check.py" in text
        assert "soak_daily.sh" in text and "doctor --all" in text
