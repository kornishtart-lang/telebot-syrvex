#!/usr/bin/env python3
"""ops/fleet/scripts/update_prometheus_targets.py — [PHASE_7] مدير أهداف
Prometheus المركزي لصندوق أسطول واحد.

يقرأ مصدر الحقيقة الواحد (fleet.yml) + مفاتيح صحة الزبائن
(tenants/<id>/.env — HEALTH_API_KEY) ويكتب «الكتلة المُدارة» لأهداف
الصندوق داخل ملف prometheus المركزي (على صندوق MinIO):

  - job fleet_<box>_node → <box_host>:9100        (node-exporter)
  - job fleet_<box>_pg   → <box_host>:9187        (postgres-exporter)
  - job bot_<tenant>     → <box_host>:<8080+idx>  (metrics خلف Bearer)

كل ما خارج العلامتين يُحفظ حرفياً — الكتلة وحدها تُستبدل (idempotent):

  ##### BEGIN shopbot-fleet (auto-managed — do not edit inside) #####
  ...
  ##### END shopbot-fleet #####

سير العمل الموثق (PHASE_7 §15.3 — معدل في وثيقة العمل):
  على صندوق MinIO:
    scp r2g:/opt/shopbot-fleet/fleet.yml /tmp/          # لا أسرار فيه
    # (أو انسخ ملف prometheus.yml إلى الـR2G والعمل هناك ثم أعده)
  على الـR2G (حيث tenants/<id>/.env تحمل المفاتيح):
    python3 ops/fleet/scripts/update_prometheus_targets.py \\
        --box-host <R2G_IP> --prometheus /tmp/prometheus.yml --create
  ثم أعده وفعّل إعادة التحميل:
    scp /tmp/prometheus.yml minio:/opt/central-monitoring/prometheus.yml
    curl -X POST http://<MINIO>:9090/-/reload   # يحتاج --web.enable-lifecycle

الأمان (R4/R11): المفاتيح تكتب في ملف الـprometheus فقط (هو أصلاً يحمل
أسرار scrape) — لا تطبع ولا تُسجّل؛ --print يستبدل كل مفتاح بـ«***».

Usage:
  update_prometheus_targets.py [--fleet <fleet.yml>] [--tenants <dir>]
      --box-host <ip|dns> [--prometheus <path>] [--create] [--check] [--print]
Exit codes: 0 نجاح/مطابقة · 1 فشل · 2 استخدام خاطئ · 3 --check وجد اختلافاً.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(_REPO, "ops", "fleet"))

from botctl_lib import state as state_mod  # noqa: E402  (بعد ضبط المسار)

BEGIN_MARK = "##### BEGIN shopbot-fleet (auto-managed — do not edit inside) #####"
END_MARK = "##### END shopbot-fleet #####"


def _read_env_file(path: str) -> dict[str, str]:
    env: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                env[key.strip()] = val.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


def _job_header(job: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", job)
    return f"  - job_name: '{safe}'"


def build_block(fleet_path: str, tenants_dir: str,
                box_host: str) -> tuple[str, list[str]]:
    """أعد نص الكتلة المُدارة + قائمة التحذيرات (بلا أسرار)."""
    st = state_mod.load(fleet_path)
    box_id = re.sub(r"[^a-zA-Z0-9_-]+", "_", st.box_id or "box")
    warnings: list[str] = []
    lines: list[str] = [
        BEGIN_MARK,
        f"  # fleet box: {st.box_id} — مولَّد آلياً من fleet.yml "
        f"(box_host={box_host})",
        "",
        _job_header(f"fleet_{box_id}_node"),
        "    static_configs:",
        f"      - targets: ['{box_host}:9100']   # node-exporter",
        "",
        _job_header(f"fleet_{box_id}_pg"),
        "    static_configs:",
        f"      - targets: ['{box_host}:9187']   # postgres-exporter",
        "",
    ]
    actives = [t for t in st.list_tenants() if t.state == "active"]
    if not actives:
        warnings.append("لا زبائن بحالة active في fleet.yml — أهداف البوتات غائبة")
    for t in actives:
        env_path = os.path.join(tenants_dir, t.id, ".env")
        env = _read_env_file(env_path)
        api_key = env.get("HEALTH_API_KEY", "")
        if not api_key:
            warnings.append(
                f"زبون {t.id}: لا HEALTH_API_KEY في {env_path} — حُذف هدفه")
            continue
        lines.append(_job_header(f"bot_{t.id}"))
        lines.append("    authorization:")
        lines.append(f"      credentials: {api_key}   # Bearer (G0fix6)")
        lines.append("    static_configs:")
        lines.append(
            f"      - targets: ['{box_host}:{t.health_port}']"
            f"   # bot {t.id} (redis {t.redis_db_index})")
        lines.append("")
    lines.append(END_MARK)
    # بلا سطر أخير زائد: الكتلة تنتهي عند علامة النهاية حرفياً كي يكون
    # strip/merge عكسين متطابقين (idempotent عند --check)
    return "\n".join(lines), warnings


def _merge_into(prom_text: str, block: str) -> str:
    """استبدل الكتلة بين العلامتين (أو ألحقها إن غابت) — عكس _strip_block
    بالضبط (تطابق حرفي عند إعادة التوليد = idempotent)."""
    if BEGIN_MARK in prom_text and END_MARK in prom_text:
        pre, _, rest = prom_text.partition(BEGIN_MARK)
        _, _, post = rest.partition(END_MARK)
        return pre + block + post
    # لا كتلة بعد: ألحقها بنهاية نظيفة ومحددة (فاصل سطر واحد)
    if prom_text and not prom_text.endswith("\n"):
        prom_text += "\n"
    if prom_text and not prom_text.endswith("\n\n"):
        prom_text += "\n"
    return prom_text + block


def _redact(block: str) -> str:
    return re.sub(r"(credentials: )\S+", r"\1***", block)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="update_prometheus_targets.py",
        description="مدير أهداف Prometheus المركزي لصندوق الأسطول")
    p.add_argument("--fleet", default=os.path.join(_REPO, "fleet.yml"),
                   help="مسار fleet.yml (مصدر الحقيقة)")
    p.add_argument("--tenants", default=os.path.join(_REPO, "tenants"),
                   help="دليل الزبائن (tenants/<id>/.env يحمل مفاتيح الصحة)")
    p.add_argument("--box-host", default=os.environ.get("FLEET_BOX_HOST", ""),
                   help="عنوان صندوق الأسطول كما يراه Prometheus (IP/DNS)")
    p.add_argument("--prometheus", default="",
                   help="مسار ملف prometheus.yml المركزي (الكتلة تُدار داخله)")
    p.add_argument("--create", action="store_true",
                   help="أنشئ ملف prometheus إن لم يوجد (مع --prometheus)")
    p.add_argument("--check", action="store_true",
                   help="تحقق فقط: هل الكتلة الحالية تطابق fleet.yml؟ (لا كتابة)")
    p.add_argument("--print", dest="print_block", action="store_true",
                   help="اطبع الكتلة (المفاتيح مُقنَّعة ***) دون كتابة")
    args = p.parse_args(argv)

    if not os.path.isfile(args.fleet):
        print(f"❌ fleet.yml غير موجود: {args.fleet}", file=sys.stderr)
        return 1
    if not args.box_host:
        print("❌ --box-host مطلوب (أو متغير البيئة FLEET_BOX_HOST) — "
              "عنوان الصندوق كما يراه Prometheus المركزي", file=sys.stderr)
        return 2
    if not args.check and not args.print_block and not args.prometheus:
        print("❌ حدد --prometheus <path> (أو --check/--print)", file=sys.stderr)
        return 2

    try:
        block, warnings = build_block(args.fleet, args.tenants, args.box_host)
    except state_mod.FleetError as exc:
        print(f"❌ تعذر قراءة fleet.yml: {exc}", file=sys.stderr)
        return 1
    for w in warnings:
        print(f"⚠️  {w}", file=sys.stderr)

    if args.print_block:
        print(_redact(block), end="")
        return 0

    if args.check:
        if not args.prometheus or not os.path.isfile(args.prometheus):
            print("❌ --check يحتاج --prometheus لملف موجود", file=sys.stderr)
            return 2
        with open(args.prometheus, "r", encoding="utf-8") as fh:
            current = fh.read()
        expected = _merge_into(_strip_block(current), block)
        if current.rstrip("\n") == expected.rstrip("\n"):
            print("✓ الكتلة المُدارة مطابقة لـ fleet.yml (لا تغيير مطلوب)")
            return 0
        print("❌ الكتلة المُدارة لا تطابق fleet.yml — أعد التوليد بلا --check",
              file=sys.stderr)
        return 3

    # كتابة/تحديث
    if os.path.isfile(args.prometheus):
        with open(args.prometheus, "r", encoding="utf-8") as fh:
            current = fh.read()
    elif args.create:
        current = (
            "# prometheus.yml — الكتلة المُدارة أدناه تولّدها\n"
            "# ops/fleet/scripts/update_prometheus_targets.py (PHASE_7).\n"
            "# كل ما فوق العلامتين يُحفظ عند كل إعادة توليد.\n")
    else:
        print(f"❌ {args.prometheus} غير موجود — أضف --create لإنشائه",
              file=sys.stderr)
        return 2

    merged = _merge_into(current, block)
    with open(args.prometheus, "w", encoding="utf-8") as fh:
        fh.write(merged)
    print(f"✓ حُدّثت الكتلة المُدارة في {args.prometheus} "
          f"(أعد تحميل Prometheus: curl -X POST http://<prom>:9090/-/reload)")
    return 0


def _strip_block(text: str) -> str:
    """أزل الكتلة المُدارة حرفياً (عكس _merge_into — لأعادة بناء متطابقة
    عند --check)."""
    if BEGIN_MARK in text and END_MARK in text:
        pre, _, rest = text.partition(BEGIN_MARK)
        _, _, post = rest.partition(END_MARK)
        return pre + post
    return text


if __name__ == "__main__":
    raise SystemExit(main())
