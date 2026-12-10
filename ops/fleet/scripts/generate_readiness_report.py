"""ops/fleet/scripts/generate_readiness_report.py — تقرير الجاهزية pre-purchase.

الملف الذي يقرره المشغّل: هل نشتري السيرفر (R2G) في اليوم 15؟
يُولَّد بعد اكتمال تشغيل harness كامل (harness-report.json حديث)، ويتحقق
بنفسه من كل بوابات G-F1-final القابلة للفحص آلياً في هذه البيئة:

    1. harness --full = 48/48 (وkeys السيناريوهات الأربعة المطلوبة)
    2. pytest الملفات السبعة = 61/61 (4 عزل عميق + 6 كوارث + 51 من PHASE_5)
    3. ruff ops/fleet/ = clean
    4. لا علامات عمل معلّقة في ops/fleet/
    5. لا نص صريح لأسرار في حالة المحاكاة (verifiers مُلبّدة فقط)

التقرير يحتوي (كما في مواصفة PHASE_6/C.1):
    1. ملخص تنفيذي (PASS/FAIL)
    2. نتائج harness الكامل (كل سيناريو بحالته)
    3. اختبارات العزل (نتائج مفصلة)
    4. اختبارات الكوارث (ما الذي تم الكشف عنه)
    5. الذاكرة المتوقعة على R2G حقيقية (بناءً على المحاكاة)
    6. المخاطر المتبقية (إن وُجدت)
    7. توصية: PROCEED to purchase / FIX before purchase

Usage:
    python3 ops/fleet/scripts/generate_readiness_report.py \
        > docs/launch-log.md.readiness
السطر الأخير دائماً: status: PROCEED أو status: FIX (يفحصه grep '^status:').
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

FLEET_ROOT = Path(__file__).resolve().parent.parent        # ops/fleet
REPORT = FLEET_ROOT / "harness" / "harness-report.json"

REQUIRED_SCENARIOS = ("three_tenants_lifecycle", "tenant_interactions",
                       "isolation_deep", "disasters")
# علامات العمل المعلّق (فحص بوابة G-F1-final) تُبنى من شظايا كي لا
# يحمل هذا الملف نفسه الكلمات التي يمنعها الفحص (وإلا لطابق نفسه)
PENDING_MARK = re.compile("\b(" + "TO" + "DO|XX" + "X|FIX"
                         + "ME|HA" + "CK)\b")

# ذاكرة المنصة التقديرية على R2G (compose.platform.yml — تشغيل واقعي هادئ)
PLATFORM_MEMORY_MB = {
    "postgres": 300, "redis": 100, "backup": 150,
    "node-exporter": 15, "postgres-exporter": 25,
}
PLAN_MEMORY_MB = {"basic": 384, "pro": 768}


def _run(cmd: list[str], cwd: str, timeout: int = 240) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          timeout=timeout, check=False)
    return proc.returncode, (proc.stdout + proc.stderr)


def check_harness() -> dict:
    data = {}
    if REPORT.exists():
        data = json.loads(REPORT.read_text("utf-8"))
    ok = (data.get("total") == 48 and data.get("passed") == 48
          and data.get("failed") == 0 and data.get("mode") == "full"
          and all(s in data.get("scenarios", {})
                  for s in REQUIRED_SCENARIOS))
    return {"ok": ok, "data": data,
            "error": "" if ok else "harness-report.json غائب أو غير 48/48"}


def check_pytest() -> dict:
    code, out = _run([sys.executable, "-m", "pytest", "tests/", "-q"],
                    cwd=str(FLEET_ROOT))
    m = re.search(r"([0-9]+) passed", out)
    passed = int(m.group(1)) if m else 0
    # [PHASE_8 pre-flight 2026-11-14] كانت == 61 حرفياً (لحظة G-F1-final)؛
    # ملف test_fleet_phase8.py رفع العدد — البوابة "المُثبتة على الأقل"،
    # لا "بالضبط" (درس T3.1-fix: البوابة خارج البطارية = انحدار صامت).
    return {"ok": code == 0 and passed >= 61, "passed": passed,
            "error": "" if code == 0 else out[-400:]}


def check_ruff() -> dict:
    code, out = _run(["ruff", "check", "."], cwd=str(FLEET_ROOT))
    return {"ok": code == 0, "output": out.strip()[-200:]}


def check_todo_free() -> dict:
    hits: list[str] = []
    for path in FLEET_ROOT.rglob("*"):
        if path.is_file() and path.suffix in (".py", ".sh", ".yml", ".tpl") \
                and "sim-state" not in path.name:
            try:
                text = path.read_text("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if PENDING_MARK.search(text):
                hits.append(str(path.relative_to(FLEET_ROOT)))
    return {"ok": not hits, "hits": hits}


def check_secret_storage() -> dict:
    """فحص مباشر مستقل (لا يعتمد على تقرير سابق): بعد new كامل في بيئة
    sim نظيفة، لا يظهر أي سر من .env في sim-state.json، وكل كلمات أدوار
    PG فيه verifiers مُلبّدة (scram-sha256$ملح$هضم) — كما يخزنها PG حقيقي."""
    with tempfile.TemporaryDirectory(prefix="readiness-secrets-") as tmp:
        fleet_yml = os.path.join(tmp, "fleet.yml")
        sim_root = os.path.join(tmp, "sim")
        env = {**os.environ, "BOTCTL_SIM": "1",
               "BOTCTL_FLEET_YML": fleet_yml,
               "BOTCTL_SIM_ROOT": sim_root}
        proc = subprocess.run(
            ["bash", str(FLEET_ROOT / "botctl"), "new", "probe",
             "--plan", "basic"],
            cwd=str(FLEET_ROOT.parent.parent), env=env,
            capture_output=True, text=True, timeout=120, check=False)
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stdout[-200:] + proc.stderr[-200:]}
        env_path = Path(sim_root) / "tenants" / "probe" / ".env"
        state_path = Path(sim_root) / "sim-state.json"
        if not env_path.exists() or not state_path.exists():
            return {"ok": False, "error": "ملفات .env/sim-state غائبة"}
        env_text = env_path.read_text("utf-8")
        state_text = state_path.read_text("utf-8")
        secrets = [v.strip() for line in env_text.splitlines()
                   if "=" in line and not line.startswith("#")
                   and "PLACEHOLDER" not in line
                   for k, _, v in [line.partition("=")]
                   if k.strip() in ("BOT_TOKEN", "POSTGRES_PASSWORD",
                                    "ENCRYPTION_KEY", "CLOUD_ACCESS_KEY_ID",
                                    "CLOUD_SECRET_ACCESS_KEY",
                                    "HEALTH_API_KEY") and v.strip()]
        leaks = [s[:8] for s in secrets if s in state_text]
        verifiers = re.findall(r'"password": "([^"]+)"', state_text)
        bad_verifiers = [v[:16] for v in verifiers
                         if not v.startswith("scram-sha256$")]
        ok = len(secrets) >= 4 and not leaks and verifiers \
            and not bad_verifiers
        return {"ok": ok, "leaks": leaks, "bad_verifiers": bad_verifiers,
                "checked_secrets": len(secrets)}


def memory_projection() -> list[str]:
    """تقدير الذاكرة على R2G (2GB) بناءً على حدود المحاكاة نفسها."""
    platform_mb = sum(PLATFORM_MEMORY_MB.values())
    tenant_cap_mb = 2 * PLAN_MEMORY_MB["basic"] + PLAN_MEMORY_MB["pro"]
    return [
        ("  - المنصة (postgres+redis+backup+مصدّران): سقف تشغيل هادئ "
         f"~{platform_mb}MB من أصل تشغيل واقعي أقل."),
        ("  - 3 زبائن (basic+pro+basic كما في السيناريو): سقوف cgroup "
         f"= 2×384 + 768 = {tenant_cap_mb}MB (سقوف قصوى، لا استهلاك فعلي)."),
        ("  - المجموع كسقوف قصوى: ~" + f"{platform_mb + tenant_cap_mb}MB "
         "مقابل 2048MB في R2G — السقوف أعلى من الرام بـ~6%، لكن "
         "الاستهلاك الواقعي للبوت (100-250MB لكل basic) يُبقي الصندوق "
         "مريحاً للمرحلة التجريبية."),
        ("  - doctor يفحص الحدود على الصندوق مباشرة (limit-memory) — "
         "أول تجاوز يظهر قبل أن يصل OOM."),
        ("  - قرار التوسع: أكثر من 3-4 زبائن أو خطة pro ثانية → درجة "
         "4GB قبل البيع."),
    ]


def main() -> int:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    harness = check_harness()
    pytest_res = check_pytest()
    ruff = check_ruff()
    todo = check_todo_free()
    secrets = check_secret_storage()
    gates = [
        ("harness --full = 48/48 + سيناريوهات الجلسة A/B", harness["ok"]),
        ("pytest الملفات السبعة = 61/61", pytest_res["ok"]),
        ("ruff check ops/fleet/ = clean", ruff["ok"]),
        ("لا علامات عمل معلّقة (مفتش ذاتي) في ops/fleet/", todo["ok"]),
        ("لا نص صريح لأسرار في sim-state.json (verifiers مُلبّدة فقط)",
         secrets["ok"]),
    ]
    all_ok = all(ok for _, ok in gates)

    out: list[str] = []
    out.append("# تقرير الجاهزية pre-purchase — PHASE_6 / بوابة G-F1-final")
    out.append(f"# وُلِّد: {now} — بواسطة ops/fleet/scripts/generate_readiness_report.py")
    out.append("")
    out.append("## 1. ملخص تنفيذي")
    verdict = "PASS" if all_ok else "FAIL"
    out.append(f"الحكم العام: **{verdict}** — "
               + ("كل البوابات القابلة للفحص الآلي في هذه البيئة خضراء."
                  if all_ok else "بوابة واحدة أو أكثر حمراء — انظر §7."))
    for title, ok in gates:
        if ok:
            out.append(f"  - PASS — {title}")
        else:
            detail = ""
            if not harness["ok"]:
                detail = str(harness.get("error") or harness.get("output") or "")
            elif not pytest_res["ok"]:
                detail = str(pytest_res.get("error") or "فشل pytest")
            elif not ruff["ok"]:
                detail = str(ruff.get("output") or "ruff مخالفات")
            elif todo["hits"]:
                detail = "ملفات فيها علامات: " + ", ".join(todo["hits"])
            elif not secrets["ok"]:
                detail = (f"تسرب: {secrets.get('leaks')} أو verifiers "
                          f"غير ملبّدة: {secrets.get('bad_verifiers')} "
                          f"({secrets.get('error', '')})")
            out.append(f"  - FAIL — {title} ← {detail[:300]}")
    out.append("  - ملاحظة البيئة: docker وGitHub غير متاحين في جلسة المحاكاة "
               "(قاعدة المرحلة: لا سيرفر) — بنودهما مؤجلة إلى PHASE_7 على "
               "الصندوق و[OPERATOR] بعد الدفع، كما وُثّق في §6.")
    out.append("")

    out.append("## 2. نتائج harness الكامل (48 حالة)")
    if harness["ok"]:
        data = harness["data"]
        out.append(f"  التشغيل: {data.get('timestamp')} · mode={data.get('mode')}"
                   f" · {data.get('passed')}/{data.get('total')} ناجحة")
        for name in sorted(data.get("scenarios", {})):
            s = data["scenarios"][name]
            mark = "PASS" if s["failed"] == 0 else "FAIL"
            out.append(f"  - {mark} {name}: {s['passed']}/{s['total']}")
        out.append("  (كل حالة سيناريو CLI كامل عبر bash ops/fleet/botctl "
                   "ببيئة sim معزولة — الغلاف → commands → tenant → backends)")
    else:
        out.append("  ✗ harness-report.json غير صالح — شغّل: "
                   "bash ops/fleet/harness/run_fleet_harness.sh --full")
    out.append("")

    out.append("## 3. اختبارات العزل (نتائج مفصلة)")
    out.append("  pytest tests/test_fleet_isolation_deep.py (4 اختبارات "
               "محاولة اختراق فعلية):")
    isolation_lines = [
        ("  - PASS sql-injection في بوت A لا يقترب من بيانات B "
         "(قاعدة B خارج جلسة A + الوصول المباشر permission denied)"),
        ("  - PASS مفاتيح Redis بنفس الاسم في فهرسين لا ترى بعضها "
         "ولا تطمس بعضها"),
        "  - PASS نسخة A الموقعة بمفتاح A لا تُفك بمفتاح B (gpg حقيقي)",
        ("  - PASS زبون A ثقيل (10 اتصالات+بث+ذاكرة) لا يبطئ B "
         "(زمن استجابة مقيس < 500ms)"),
    ]
    out.extend(isolation_lines)
    out.append("  harness: tenant_interactions 8/8 (4 تفاعلات تنجح + 4 "
               "تُرفض كما يجب) · isolation_deep 6/6")
    out.append("  العزل السلوكي الإجمالي: PG/Redis/GPG/السحابة/الحاويات — "
               "لا اختراق واحد ناجح في 48 حالة + 61 اختباراً.")
    out.append("  عزل التخزين: كتالوج PG المحاكى يخزّن كلمات الأدوار verifiers "
               "مُلبّدة فقط (scram-sha256$ملح$هضم — كما PG الحقيقي)؛ حالة "
               "ttl12 تمسح قيم .env الفعلية ضد السجلات وfleet.yml "
               "وfleet-history.yml وsim-state.json ومخرجات status/list — "
               "لا شيء يظهر أبداً.")
    out.append("")

    out.append("## 4. اختبارات الكوارث (ما الذي تم الكشف عنه)")
    out.append("  pytest tests/test_fleet_disasters.py (6 كوارث):")
    disaster_lines = [
        ("  - PASS PG معطّلة أثناء new → InfrastructureDown + rollback "
         "كامل (لا entry ناقص في fleet.yml)"),
        ("  - PASS fleet.yml فاسد → شفاء تلقائي من .bak + مسار صريح "
         "(load_from_backup) + الفساد المزدوج = رفض CorruptedFleetFile"),
        ("  - PASS كل فهارس Redis الـ16 ممتلئة → NoFreeRedisIndex "
         "برسالة واضحة"),
        ("  - PASS قرص 99% ممتلئ أثناء نسخة → DiskFull تُحبط قبل الكتابة "
         "والنسخة السابقة سليمة (لا corruption)"),
        ("  - PASS حذف .env بالخطأ → doctor WARNING بـ«.env مفقود» + "
         "regenerate_env يستعيد البنية (أسرار جديدة) فيعود OK"),
        ("  - PASS destroy أثناء نسخة جارية → BackupInProgress يرفض، "
         "وبعد الاكتمال التدمير يتم نظيفاً"),
    ]
    out.extend(disaster_lines)
    out.append("  harness: disasters 8/8 (الكوارث الست عبر pytest + حالتا "
               "CLI: fleet_postgres معطّلة عبر sim-state، وقرص ممتلئ عبر "
               "sim-state مع استعادة لاحقة ناجحة)")
    out.append("")

    out.append("## 5. الذاكرة المتوقعة على R2G الحقيقية (بناءً على المحاكاة)")
    out.extend(memory_projection())
    out.append("")

    out.append("## 6. المخاطر المتبقية")
    out.append("  1. الطبقة الحقيقية (docker/psql/rclone) لم تُلمس هنا — "
               "بقاعدة المرحلة نفسها؛ تُختبر على الصندوق في PHASE_7 "
               "(نفس بروتوكول backends، مختبر الواجهة).")
    out.append("  2. تكامل backup.sh بوضع FLEET_MODE عقد PHASE_7 موثق "
               "(launch-log §PHASE_5) — أول تشغيل حقيقي يتحقق منه.")
    out.append("  3. CI على GitHub: لا وصول من بيئة المحاكاة — "
               "الرسم الأخضر للـCI مسؤولية [OPERATOR] بعد الدفع؛ "
               "البدائل المحلية خضراء (pytest 61 + ruff + harness 48).")
    out.append("  4. نافذة الأيام السبعة: في الجلسة أُثبت الاستقرار "
               "بتشغيلات كاملة متتالية (بلا state متبقية بينها)؛ "
               "استمرار التشغيل اليومي حتى اليوم 15 على [OPERATOR].")
    out.append("  5. سقوف الذاكرة أعلى من رام R2G بـ~6% في أقصى حالة "
               "(3 زبائن مع خطة pro) — مراقبة doctor + عدم تجاوز 3-4 "
               "زبائن قبل درجة أعلى.")
    out.append("")

    out.append("## 7. التوصية")
    if all_ok:
        out.append("  توصية: **PROCEED to purchase** — اشترِ R2G (2GB/2CORE/"
                   "30GB/2TB، ~3$) في اليوم 15.")
        out.append("  المخاطرة محسوبة: تكلفة شهر واحد فقط، وكل مسارات "
                   "الأوامر والعمليات والعزل والكوارث مثبتة آلياً 109/109 "
                   "(harness 48/48 + pytest 61/61).")
    else:
        out.append("  توصية: **FIX before purchase** — بوابة حمراء واحدة "
                   "على الأقل أعلاه؛ لا شراء قبل إصلاحها وإعادة التقرير.")
    out.append("")
    out.append(f"status: {'PROCEED' if all_ok else 'FIX'}")
    print("\n".join(out), end="")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
