#!/usr/bin/env python3
"""ops/fleet/scripts/density_check.py — [PHASE_8] قياس كثافة الصندوق بعد كل
زبون جديد + قرار GO/NO-GO آلي بعتبات الهامش (المهام 22.2 / 24.1 / 27.1 / 28.1).

الفلسفة (قرار المشغل المسجل): **الذاكرة تحكم، والعدد يُقاس لا يُفترض** —
عتبات الخطة الأصلية (1.6GB/1.7GB من 2GB على R2G) تُعمَّم إلى نسب من
إجمالي الصندوق فتعمل على R2G وR4G بالسواء:

    used < 70%  (هامش > 30%)  → GREEN  / GO            أضف التالي ثم أعد القياس
    70%..85%    (هامش 15-30%) → YELLOW / PROCEED-WATCH متابعة بمراقبة لصيقة
    used ≥ 85%  (هامش < 15%)  → RED    / STOP          لا زبون إضافي — اشترِ
                                                       R2G ثانياً (الخط الأحمر 2)

فحوص الحاويات (معيار البوابة G-F3 رقم 8 مكيّفاً للاستخدام اليومي):
    - استهلاك كل بوت ≤ حد خطته (384M basic / 768M pro من PLANS في fleet.yml)
    - حد docker المفروض فعلاً = حد الخطة (كشف «الحدود الوهمية» — درس G0fix2:
      mem_limit غير مطبّق يظهر هنا قبل أن يصبح OOM في الـsoak)
    - تحذير مبكر عند > 90% من الحد

سجل الكثافة: كتلة تُلحق بـ docs/launch-log.md.density (الملف الجانبي
للذاكرة — لا يلوث سجل الجلسات) عند --after-tenant أو --append صريح.

Usage (على الصندوق، من جذع المستودع):
    python3 ops/fleet/scripts/density_check.py                     # قياس + طباعة
    python3 ops/fleet/scripts/density_check.py --after-tenant customer-02
    python3 ops/fleet/scripts/density_check.py --append --note "ad-hoc"
    python3 ops/fleet/scripts/density_check.py --json              # آلي (soak_daily)
أعلام: --fleet <path> · --log-file <path> · --total-mb N (محاكاة صندوق أكبر)
       · --go-pct 70 --stop-pct 85 · --note "نص حر"

Exit codes: 0 GREEN/GO · 3 YELLOW/PROCEED-WATCH · 1 RED/STOP أو خطأ قياس.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(_REPO, "ops", "fleet"))

from botctl_lib import state as state_mod  # بعد ضبط المسار أعلاه  # noqa: E402

# العتبات الافتراضية — نسب مئوية من إجمالي ذاكرة الصندوق (تعمل R2G/R4G)
GO_PCT = 70.0        # دونها: هامش ≥ 30%
STOP_PCT = 85.0      # فوقها: هامش < 15% (1.7GB من 2GB في نص الخطة الأصلي)
NEAR_LIMIT_PCT = 90.0  # تحذير مبكر لاستهلاك حاوية من حدّها
DEFAULT_LOG = os.path.join("docs", "launch-log.md.density")

_MEM_HUMAN = re.compile(r"^\s*([\d.]+)\s*([KMG]i?B?)\s*$", re.IGNORECASE)
_UNIT_MB = {"b": 1.0 / (1024 * 1024), "k": 1.0 / 1024, "kb": 1.0 / 1024,
            "kib": 1.0 / 1024, "m": 1.0, "mb": 1.0, "mib": 1.0,
            "g": 1024.0, "gb": 1024.0, "gib": 1024.0}


# ─────────────────────────────────────────────────────────────────────────────
# دوال نقية (تُختبر مباشرة في test_fleet_phase8.py — بلا صندوق ولا docker)
# ─────────────────────────────────────────────────────────────────────────────
def mb_from_human(text: str) -> float:
    """حوّل '384M' / '163.2MiB' / '1.5GiB' إلى ميغابايت (0.0 عند صيغة غريبة)."""
    m = _MEM_HUMAN.match(text or "")
    if not m:
        return 0.0
    return float(m.group(1)) * _UNIT_MB[m.group(2).lower()]


def parse_meminfo(text: str) -> tuple[int, int]:
    """اقرأ نص /proc/meminfo ← (MemTotal_kb, MemAvailable_kb) — (0, 0) غياباً."""
    total = avail = 0
    for line in (text or "").splitlines():
        if line.startswith("MemTotal:"):
            total = int(line.split()[1])
        elif line.startswith("MemAvailable:"):
            avail = int(line.split()[1])
    return total, avail


def parse_docker_mem(text: str) -> tuple[float, float]:
    """اقرأ '163.2MiB / 384MiB' من docker stats ← (used_mb, limit_mb)."""
    parts = [p.strip() for p in (text or "").split("/", 1)]
    if len(parts) != 2:
        return 0.0, 0.0
    return mb_from_human(parts[0]), mb_from_human(parts[1])


def verdict_from_pct(used_pct: float,
                     go_pct: float = GO_PCT,
                     stop_pct: float = STOP_PCT) -> dict[str, str]:
    """قرار الإضافة التالية من نسبة الاستخدام — القاعدة: الذاكرة تحكم."""
    margin = round(100.0 - used_pct, 1)
    if used_pct < go_pct:
        return {"level": "GREEN", "action": "GO", "margin_pct": f"{margin}",
                "message": f"GO — الهامش {margin}% (≥{100 - go_pct:.0f}%): "
                           f"أضف الزبون التالي ثم أعد القياس"}
    if used_pct < stop_pct:
        return {"level": "YELLOW", "action": "PROCEED-WATCH",
                "margin_pct": f"{margin}",
                "message": f"PROCEED-WATCH — الهامش {margin}% "
                           f"(بين {100 - stop_pct:.0f}% و{100 - go_pct:.0f}%): "
                           f"المتابعة جائزة بمراقبة لصيقة (قياس كل 6 ساعات + "
                           f"أي تحذير يوقف) وسجّل القرار في launch-log"}
    return {"level": "RED", "action": "STOP", "margin_pct": f"{margin}",
            "message": f"STOP — الهامش {margin}% "
                       f"(<{100 - stop_pct:.0f}%): لا زبون إضافي على هذا "
                       f"الصندوق — سجّل السقف في launch-log واشترِ R2G ثانياً"}


def check_container(name: str, used_mb: float, docker_limit_mb: float,
                    plan_limit_mb: float) -> list[dict[str, str]]:
    """فحص حاوية بوت واحدة ضد خطة زبونها — يعيد قائمة تجاوزات (فارغة = سليم).

    over-plan:    استهلاك فوق حد الخطة (يجب أن يستحيل مع mem_limit — وجوده
                  يعني حداً وهمياً غير مفروض)
    limit-mismatch: الحد الذي يفرضه docker ≠ حد الخطة (overlay لم يُطبَّق)
    near-limit:   استهلاك > 90% من الحد — تحذير مبكر لا إيقاف
    """
    out: list[dict[str, str]] = []
    if docker_limit_mb and plan_limit_mb and \
            abs(docker_limit_mb - plan_limit_mb) > 1.0:
        out.append({
            "container": name, "type": "limit-mismatch", "severity": "RED",
            "detail": f"حد docker {docker_limit_mb:.0f}MB ≠ حد الخطة "
                      f"{plan_limit_mb:.0f}MB — overlay/mem_limit غير مطبَّق "
                      f"(درس G0fix2: حدود وهمية)"})
    if plan_limit_mb and used_mb > plan_limit_mb:
        out.append({
            "container": name, "type": "over-plan", "severity": "RED",
            "detail": f"استهلاك {used_mb:.0f}MB > حد الخطة "
                      f"{plan_limit_mb:.0f}MB"})
    elif plan_limit_mb and used_mb > plan_limit_mb * NEAR_LIMIT_PCT / 100.0:
        out.append({
            "container": name, "type": "near-limit", "severity": "YELLOW",
            "detail": f"استهلاك {used_mb:.0f}MB = "
                      f"{used_mb / plan_limit_mb * 100:.0f}% من الحد "
                      f"{plan_limit_mb:.0f}MB — راقبه"})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# جمع القياس الحي (الصندوق فقط — docker + /proc/meminfo + fleet.yml)
# ─────────────────────────────────────────────────────────────────────────────
def _docker_stats() -> dict[str, tuple[float, float]]:
    """اسم الحاوية → (used_mb, limit_mb) من docker stats --no-stream."""
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format",
             "{{.Name}}\t{{.MemUsage}}"],
            capture_output=True, text=True, timeout=60, check=True).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"✗ تعذر قراءة docker stats: {exc}\n"
              f"  هذه أداة الصندوق — على codespaces اختبر الدوال النقية فقط",
              file=sys.stderr)
        sys.exit(1)
    stats: dict[str, tuple[float, float]] = {}
    for line in out.splitlines():
        if "\t" not in line:
            continue
        name, mem = line.split("\t", 1)
        stats[name.strip()] = parse_docker_mem(mem)
    return stats


def collect_snapshot(fleet_path: str, total_mb_override: float | None,
                     after_tenant: str | None,
                     go_pct: float, stop_pct: float,
                     note: str | None) -> dict[str, Any]:
    """اجمع القياس الكامل: ذاكرة + حاويات + حدود الخطط + القرار.

    --total-mb أداة تخطيط فقط: الاستهلاك الملموس يُقاس من /proc/meminfo
    دائماً، والتجاوز يستبدل المقام («لو انقلب نفس الاستهلاك إلى صندوق
    4096MB، كم يصبح الهامش؟») — لتقدير ترقية R2G→R4G قبل الشراء.
    """
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            total_kb, avail_kb = parse_meminfo(fh.read())
    except OSError as exc:
        print(f"✗ تعذر قراءة /proc/meminfo: {exc}", file=sys.stderr)
        sys.exit(1)
    if not total_kb or avail_kb is None:
        print("✗ MemTotal/MemAvailable غير مقروءين — قياس غير صالح",
              file=sys.stderr)
        sys.exit(1)
    # «المستخدم» = الإجمالي − المتاح (فلسفة free: المتاح هو الصادق أمام OOM)
    used_mb = (total_kb - avail_kb) / 1024.0
    total_mb = total_mb_override if total_mb_override else total_kb / 1024.0
    used_pct = used_mb / total_mb * 100.0 if total_mb else 0.0

    fleet = state_mod.load(fleet_path)
    plan_limit = {t.id: mb_from_human(t.limits.memory)
                  for t in fleet.list_tenants()}

    stats = _docker_stats()
    bots: list[dict[str, Any]] = []
    platform: list[dict[str, Any]] = []
    violations: list[dict[str, str]] = []
    limits_sum = 0.0
    for t in fleet.list_tenants():
        name = f"bot_{t.id}"
        lim = plan_limit.get(t.id, 0.0)
        if name not in stats:
            bots.append({"name": name, "tenant": t.id, "plan": t.plan,
                         "state": t.state, "used_mb": None, "limit_mb": lim,
                         "pct": None})
            continue
        used, dlim = stats[name]
        limits_sum += lim
        if t.state == "active":
            violations += check_container(name, used, dlim, lim)
        bots.append({"name": name, "tenant": t.id, "plan": t.plan,
                     "state": t.state, "used_mb": round(used, 1),
                     "limit_mb": lim, "pct": round(used / lim * 100, 1)
                     if lim else None})
    for name, (used, dlim) in sorted(stats.items()):
        if name.startswith("bot_"):
            continue
        limits_sum += dlim
        platform.append({"name": name, "used_mb": round(used, 1),
                         "limit_mb": round(dlim, 1) if dlim else None})

    verdict = verdict_from_pct(used_pct, go_pct, stop_pct)
    # تجاوز أحمر من حاوية يخفض القرار إلى STOP فوراً (عزل الموارد مكسور)
    if any(v["severity"] == "RED" for v in violations):
        verdict = {"level": "RED", "action": "STOP",
                   "margin_pct": verdict["margin_pct"],
                   "message": "STOP — تجاوز أحمر في حدود الحاويات "
                              "(over-plan / limit-mismatch): عالجه قبل أي "
                              "زبون إضافي"}

    return {
        "ts": ts, "after_tenant": after_tenant, "note": note,
        "mem": {"total_mb": round(total_mb, 1), "used_mb": round(used_mb, 1),
                "used_pct": round(used_pct, 1),
                "margin_pct": round(100.0 - used_pct, 1)},
        "verdict": verdict, "bots": bots, "platform": platform,
        "violations": violations,
        "overcommit": {"limits_mb": round(limits_sum, 1),
                       "total_mb": round(total_mb, 1),
                       "pct": round(limits_sum / total_mb * 100.0, 1)
                       if total_mb else None},
    }


# ─────────────────────────────────────────────────────────────────────────────
# العرض + السجل
# ─────────────────────────────────────────────────────────────────────────────
def render_block(snap: dict[str, Any]) -> str:
    """كتلة السجل الإنسية (تُلحق بـ launch-log.md.density)."""
    head = f"## [{snap['ts']}] density snapshot"
    if snap.get("after_tenant"):
        head += f" — بعد الزبون {snap['after_tenant']}"
    if snap.get("note"):
        head += f" ({snap['note']})"
    bots = " · ".join(
        f"{b['name']} {b['used_mb']:.0f}/{b['limit_mb']:.0f} MB"
        if b["used_mb"] is not None else f"{b['name']} غير مشغّلة"
        for b in snap["bots"]) or "لا بوتات"
    plat = " · ".join(
        f"{p['name']} {p['used_mb']:.0f}"
        + (f"/{p['limit_mb']:.0f} MB" if p.get("limit_mb") else " MB")
        for p in snap["platform"]) or "لا حاويات منصة"
    lines = [
        head,
        f"- box: {snap['mem']['total_mb']:.0f} MB إجمالي · "
        f"{snap['mem']['used_mb']:.0f} MB مستخدم "
        f"({snap['mem']['used_pct']}%) · هامش "
        f"{snap['mem']['margin_pct']}% → {snap['verdict']['level']}/"
        f"{snap['verdict']['action']}",
        f"- bots: {bots}",
        f"- platform: {plat}",
    ]
    oc = snap.get("overcommit") or {}
    if oc.get("pct") is not None:
        lines.append(
            f"- overcommit: مجموع الحدود {oc['limits_mb']:.0f} MB / "
            f"{oc['total_mb']:.0f} MB ({oc['pct']}%) — القمم لا تجتمع دائماً "
            f"(طبيعي > 100% مع mem_limit لكل حاوية؛ يصبح خطراً مع الهوامر)")
    for v in snap["violations"]:
        lines.append(f"- ⚠ {v['container']}: {v['type']} — {v['detail']}")
    lines.append(f"- verdict: {snap['verdict']['message']}")
    return "\n".join(lines) + "\n"


def append_log(snap: dict[str, Any], log_file: str) -> None:
    os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
    fresh = not os.path.exists(log_file)
    with open(log_file, "a", encoding="utf-8") as fh:
        if fresh:
            fh.write("# density log — سجل كثافة الصندوق (PHASE_8)\n"
                     "> تُلحقه أداة ops/fleet/scripts/density_check.py "
                     "تلقائياً بعد كل زبون — لا تحرر يدوياً إلا لتعليق.\n\n")
        fh.write(render_block(snap) + "\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="density_check.py",
        description="قياس كثافة الصندوق بعد كل زبون + قرار GO/NO-GO "
                    "(PHASE_8 — الذاكرة تحكم والعدد يُقاس)")
    p.add_argument("--fleet", default=os.environ.get(
        "BOTCTL_FLEET_YML", os.path.join(_REPO, "fleet.yml")),
        help="مسار fleet.yml")
    p.add_argument("--after-tenant", default=None,
                   help="سجّل القياس كقياس ما بعد هذا الزبون (يُلحق بالسجل)")
    p.add_argument("--append", action="store_true",
                   help="ألحق القياس بالسجل حتى بلا --after-tenant")
    p.add_argument("--log-file", default=DEFAULT_LOG,
                   help=f"ملف السجل (الافتراضي {DEFAULT_LOG})")
    p.add_argument("--json", action="store_true",
                   help="مخرجات JSON آلية (يستهلكها soak_daily/verify_gf3)")
    p.add_argument("--total-mb", type=float, default=None,
                   help="محاكاة صندوق بإجمالي مختلف (تخطيط R4G مثلاً)")
    p.add_argument("--go-pct", type=float, default=GO_PCT,
                   help=f"عتبة GO بالنسبة (الافتراضي {GO_PCT})")
    p.add_argument("--stop-pct", type=float, default=STOP_PCT,
                   help=f"عتبة STOP بالنسبة (الافتراضي {STOP_PCT})")
    p.add_argument("--note", default=None, help="تعليق حر يُحفظ مع القياس")
    args = p.parse_args(argv)

    if not os.path.exists(args.fleet):
        print(f"✗ fleet.yml غير موجود: {args.fleet}\n"
              f"  هذه أداة صندوق — تحتاج fleet.yml مأهولاً", file=sys.stderr)
        return 1

    snap = collect_snapshot(args.fleet, args.total_mb, args.after_tenant,
                            args.go_pct, args.stop_pct, args.note)
    snap["appended_to"] = None
    if args.after_tenant or args.append:
        append_log(snap, args.log_file)
        snap["appended_to"] = args.log_file

    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=1))
    else:
        print(render_block(snap), end="")
        where = snap["appended_to"]
        print(f"✓ سُجّل القياس في {where}" if where else
              "! لم يُسجّل — مرّر --after-tenant <id> (أو --append) للتسجيل")

    if snap["verdict"]["level"] == "RED":
        return 1
    if snap["verdict"]["level"] == "YELLOW":
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
