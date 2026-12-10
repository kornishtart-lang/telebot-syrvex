"""ops/fleet/botctl_lib/commands.py — CLI الذي يستدعيه غلاف ops/fleet/botctl.

    python3 -m botctl_lib.commands <command> [args...] [--fleet <path>]

البنية: الغلاف (bash) يفحص المتطلبات ويمرر الأوامر؛ هذا الملف يفك
الحجج، يحمّل fleet.yml، يحقن backends (sim عبر BOTCTL_SIM=1 أو الحقيقي)，
يستدعي عمليات tenant/doctor، ويحوّل الاستثناءات إلى رموز الخروج الموثقة:

    0 نجاح                 1 خطأ عام (usage/حالة/بنية/تزويد)
    2 عزل مكسور (doctor)    3 نسخة احتياطية مطلوبة/مفقودة (destroy)
    4 تأكيد مطبوع ناقص/خاطئ  5 فشل تحقق (restore/doctor)

قاعدة 2 (MASTER_PLAN): لا كتابة يدوية لـ.env/compose/fleet.yml — هذا CLI
هو الواجهة الوحيدة، وfleet.yml مصدر الحقيقة الواحد. لا أسرار في المخرجات
إطلاقاً (R4): توكن التدمير يُطبع مرة واحدة بطلب صريح، والخزينة عند
التصدير النهائي فقط.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import backends as backends_mod
from . import doctor as doctor_mod
from . import state as state_mod
from . import tenant as tenant_mod

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_ISOLATION = 2
EXIT_BACKUP = 3
EXIT_CONFIRM = 4
EXIT_VERIFY = 5

DEFAULT_FLEET = os.environ.get(
    "BOTCTL_FLEET_YML",
    os.path.join(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
        "fleet.yml"))


def _print_ok(msg: str) -> None:
    print(f"✓ {msg}")


def _print_fail(msg: str) -> None:
    print(f"✗ {msg}", file=sys.stderr)


def _print_warn(msg: str) -> None:
    print(f"! {msg}", file=sys.stderr)


# ─────────────────────────────────────────────────────────────────────────────
# تحميل fleet.yml + حقن backends
# ─────────────────────────────────────────────────────────────────────────────
class _LazyRealBackends:
    """بناء مؤجل للطبقة الحقيقية: لا docker ولا gpg حتى أول استخدام فعلي.

    --dry-run لا يلمس backends إطلاقاً (طباعة WOULD فقط)، لذا فحص توفر
    docker يجب ألا يُفشل dry-run على جهاز بلا docker (PHASE_5 تُبنى بلا
    سيرفر). أول get() لغير "kind" يبني RealBackends ويخزّنه.
    """

    def __init__(self, factory) -> None:
        self._factory = factory
        self._built: dict[str, Any] | None = None

    def _ensure(self) -> dict[str, Any]:
        if self._built is None:
            self._built = self._factory()
        return self._built

    def get(self, name: str, default: Any = None) -> Any:
        if name == "kind":
            return "real"
        return self._ensure().get(name, default)


def _inject_backends(state: state_mod.State, allow_create: bool) -> None:
    if os.environ.get("BOTCTL_SIM") == "1":
        root = os.environ.get("BOTCTL_SIM_ROOT")
        if not root:
            fleet_dir = os.path.dirname(state.path or DEFAULT_FLEET)
            root = os.path.join(fleet_dir, ".botctl-sim")
        state.backends = backends_mod.make_backends(sim=True, root=root)
        return
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))

    def _factory() -> dict[str, Any]:
        return backends_mod.make_backends(
            sim=False, root="", repo_root=repo_root)

    state.backends = _LazyRealBackends(_factory)


def _load_state(fleet_path: str, allow_create: bool) -> state_mod.State:
    """حمّل fleet.yml؛ عند أول new يُنشأ صندوق جديد (box_secret يُولَّد)."""
    if os.path.exists(fleet_path):
        s = state_mod.load(fleet_path)
    elif allow_create:
        s = state_mod.fresh_state(fleet_path)
    else:
        raise state_mod.FleetFileMissing(
            f"fleet.yml غير موجود: {fleet_path} — ابدأ بـ botctl new <id>")
    _inject_backends(s, allow_create)
    return s


def _persist(state: state_mod.State) -> None:
    """حفظ state + استمرارية sim (بعد كل أمر ناجح)."""
    if state.backends.get("kind") == "sim":
        from . import sim as sim_mod
        sim_mod.persist_sim_state(state.backends)


# ─────────────────────────────────────────────────────────────────────────────
# بناء الparser
# ─────────────────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="botctl",
        description="طبقة تحكم أسطول التأجير متعدد الزبائن (PHASE_5)")
    p.add_argument("--fleet", default=DEFAULT_FLEET,
                   help="مسار fleet.yml (الافتراضي: جذع المستودع)")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser, mutating: bool = True) -> None:
        # --fleet يُقبل أيضاً بعد الأمر (الغلاف botctl يمرره بذيل الأوامر)؛
        # SUPPRESS حتى لا يطمس قيمة المستوى الأعلى عند غيابه.
        sp.add_argument("--fleet", default=argparse.SUPPRESS,
                        help=argparse.SUPPRESS)
        if mutating:
            sp.add_argument("--dry-run", action="store_true",
                            help="طباعة ما سيُفعل فقط — لا أثر جانبي")

    s = sub.add_parser("new", help="زبون جديد (role/DB/Redis/GPG/.env)")
    s.add_argument("tenant_id")
    s.add_argument("--plan", choices=["basic", "pro"], default="basic")
    s.add_argument("--customer-label")
    s.add_argument("--bot-token", help="توكن البوت (أو placeholder إن حُذف)")
    s.add_argument("--admin-ids", default="0")
    s.add_argument("--report-channel-id", default="0")
    s.add_argument("--log-channel-id", default="0")
    common(s)

    s = sub.add_parser("deploy", help="تشغيل/ترقية زبون")
    s.add_argument("tenant_id")
    s.add_argument("--version")
    s.add_argument("--canary", action="store_true",
                   help="نشر هذا الزبون أولاً وحده قبل البقية")
    common(s)

    s = sub.add_parser("suspend", help="إيقاف مؤقت — البيانات تبقى")
    s.add_argument("tenant_id")
    s.add_argument("--grace-days", type=int, default=14)
    common(s)

    s = sub.add_parser("resume", help="استئناف بعد السداد")
    s.add_argument("tenant_id")
    common(s)

    s = sub.add_parser("destroy", help="تدمير محمي (4 ضمانات)")
    s.add_argument("tenant_id")
    s.add_argument("--confirm-printed", default="",
                   help="التوكن المطبوع من الاستدعاء السابق")
    common(s)

    s = sub.add_parser(
        "doctor", help="فحص زبون واحد (18 فحصاً + --sql) أو كل النشطين بـ --all")
    s.add_argument("tenant_id", nargs="?", default=None,
                   help="معرف الزبون — أو استخدم --all لكل النشطين")
    s.add_argument("--all", action="store_true",
                   help="[PHASE_8] فحص كل الزبائن النشطين دفعة واحدة "
                        "(المهمة 29.1/soak): الزبائن المعلّقة/غير المنشورة "
                        "تُتخطى بإشعار لأن حاوياتها متوقفة بالتصميم")
    s.add_argument("--json", action="store_true")
    s.add_argument("--sql", action="store_true",
                   help="فحوص SQL إضافية بهوية دور الزبون على قاعدته "
                        "(جداول المخطط + اتصال الدور — عقد PHASE_7 فحص 18)")
    common(s, mutating=False)

    s = sub.add_parser("status", help="حالة كل الزبائن أو زبون واحد (status <id>)")
    s.add_argument("tenant_id", nargs="?", default=None,
                   help="معرف زبون لعرض تفاصيله وحده (اختياري)")
    s.add_argument("--json", action="store_true")
    common(s, mutating=False)

    s = sub.add_parser("list", help="قائمة الزبائن + حدودهم")
    common(s, mutating=False)

    s = sub.add_parser("backup", help="نسخة فورية")
    s.add_argument("tenant_id")
    s.add_argument("--tier", choices=["hourly", "daily", "manual"],
                   default="manual")
    common(s)

    s = sub.add_parser("restore", help="استعادة محمية")
    s.add_argument("tenant_id")
    s.add_argument("backup_id")
    common(s)

    s = sub.add_parser("upgrade", help="ترقية صورة البوت لزبون")
    s.add_argument("tenant_id")
    s.add_argument("version")
    common(s)

    s = sub.add_parser("import", help="استيراد نشر SAFE_LAUNCH قائم")
    s.add_argument("tenant_id")
    s.add_argument("--env", required=True, help="مسار env.customer القائم")
    s.add_argument("--plan", choices=["basic", "pro"], default="basic")
    common(s)

    return p


# ─────────────────────────────────────────────────────────────────────────────
# تنفيذ الأوامر
# ─────────────────────────────────────────────────────────────────────────────
def cmd_new(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=True)
    t = tenant_mod.new(
        state, args.tenant_id, args.plan,
        bot_token=args.bot_token, admin_ids=args.admin_ids,
        report_channel_id=args.report_channel_id,
        log_channel_id=args.log_channel_id,
        customer_label=args.customer_label, dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"زبون جديد {args.tenant_id} (pending) — "
                  f"role={t.pg_role} db={t.pg_database} "
                  f"redis_index={t.redis_db_index} "
                  f"gpg={t.gpg_key_id[:8]}…")
        _print_warn("التوكن placeholder إن لم تمرر --bot-token — "
                    "استبدله بـ import أو أعد new قبل النشر الحقيقي")
    return EXIT_OK


def cmd_deploy(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    tenant_mod.deploy(state, args.tenant_id, version=args.version,
                      canary=args.canary, dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"نُشر bot_{args.tenant_id} — state=active")
    return EXIT_OK


def cmd_suspend(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    tenant_mod.suspend(state, args.tenant_id,
                       grace_days=args.grace_days, dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"عُلّق {args.tenant_id} — البيانات والنسخ باقية "
                  f"(سماح {args.grace_days} يوماً)")
    return EXIT_OK


def cmd_resume(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    tenant_mod.resume(state, args.tenant_id, dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"استُؤنف {args.tenant_id} — state=active")
    return EXIT_OK


def cmd_destroy(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    if not args.confirm_printed and not args.dry_run:
        # المرحلة 1 من التأكيد المطبوع: نطبع التوكن ونرفض التنفيذ (exit 4)
        token = tenant_mod.make_destroy_token(
            args.tenant_id, box_secret=state.box_secret or None)
        _print_fail("التدمير يتطلب تأكيداً مطبوعاً على خطوتين (R2):")
        print(f"  1) احتفظ بهذا التوكن (صالح اليوم/الأمس): {token}")
        print(f"  2) أعد الأمر: botctl destroy {args.tenant_id} "
              f"--confirm-printed {token}")
        state.audit(args.tenant_id, "destroy", "token-printed", exit_code=4)
        return EXIT_CONFIRM
    result = tenant_mod.destroy(
        state, args.tenant_id, confirm_token=args.confirm_printed,
        dry_run=args.dry_run)
    if args.dry_run:
        return EXIT_OK
    _persist(state)
    _print_ok(f"دُمّر {args.tenant_id} — نسخة نهائية {result.get('backup_id')} "
              f"محفوظة، السجل في fleet-history.yml")
    _print_warn("تصدير الخزينة أدناه — لن يُطبع مرة أخرى. احتفظ به الآن:")
    print(f"--- PASSPHRASE (مرة واحدة) ---\n{result.get('passphrase', '')}"
          f"\n--- SECRET KEY EXPORT ---\n{result.get('vault_export', '')}"
          f"\n--- END ---")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    # [PHASE_8] doctor --all: فحص كل الزبائن النشطين دفعة واحدة (المهمة
    # 29.1/soak — الوثيقة الأصلية تفترض الأمر موجوداً). بلا معرف وبلا --all:
    # خطأ استخدام واضح (الأوامر القديمة تحدد زبوناً دائماً — توافق محفوظ).
    if getattr(args, "all", False):
        return _doctor_all(state, args)
    if not args.tenant_id:
        _print_fail("حدد زبوناً: botctl doctor <id> — أو --all لكل النشطين")
        return EXIT_ERROR
    summary = doctor_mod.doctor(state, args.tenant_id, sql=args.sql)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    else:
        print(doctor_mod.render_report(summary, args.tenant_id))
    if summary["exit_code"] != 0:
        _print_fail(f"doctor فشل برمز {summary['exit_code']} "
                    f"({summary['failed']} فحص/فحوص حمراء)")
    return summary["exit_code"]


def _doctor_all(state: state_mod.State,
                args: argparse.Namespace) -> int:
    """فحص كل الزبائن النشطين + تجميع النتيجة (أسوأ رمز يفوز).

    الزبائن غير النشطين (suspended/pending) تُتخطى بإشعار — حاوياتهم
    متوقفة بالتصميم ففحوص الحاوية حمراء زوراً لا تعني عطلاً. التقرير
    الكامل يُطبع لكل زبون (دليل البوابة)، والـJSON يلخص لكل زبون:
    id/status/passed/total/exit_code/issues.
    """
    checked: list[dict[str, Any]] = []
    skipped: list[str] = []
    worst = EXIT_OK
    for t in state.list_tenants():
        if t.state != "active":
            skipped.append(f"{t.id} ({t.state})")
            continue
        summary = doctor_mod.doctor(state, t.id, sql=args.sql)
        if not args.json:
            print(doctor_mod.render_report(summary, t.id))
            print()
        checked.append({
            "id": t.id, "status": summary["status"],
            "passed": summary["passed"], "total": summary["total"],
            "failed": summary["failed"], "exit_code": summary["exit_code"],
            "issues": summary["issues"],
        })
        if summary["exit_code"] != EXIT_OK:
            worst = summary["exit_code"] if worst == EXIT_OK else max(
                worst, summary["exit_code"])
    if not checked and not skipped:
        _print_fail("لا زبائن في fleet.yml — ابدأ بـ botctl new <id>")
        return EXIT_ERROR
    if args.json:
        print(json.dumps(
            {"box_id": state.box_id, "mode": "all",
             "sql": bool(args.sql), "checked": checked,
             "skipped": skipped, "exit_code": worst},
            ensure_ascii=False, indent=1))
    else:
        print(f"doctor --all — {len(checked)} زبون نشط فُحص، "
              f"{len(skipped)} تُخُطّي")
        for c in checked:
            mark = "✓" if c["exit_code"] == EXIT_OK else "✗"
            print(f"  {mark} {c['id']}: {c['status']} "
                  f"({c['passed']}/{c['total']})")
        for s_entry in skipped:
            print(f"  ⏭ {s_entry} — متوقف بالتصميم (تخطي)")
        if worst != EXIT_OK:
            _print_fail(f"doctor --all فشل: أسوأ رمز {worst} — "
                        f"التفاصيل في التقارير أعلاه")
    return worst


def cmd_status(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    # [PHASE_7] status <id>: تفاصيل زبون واحد (يستهلكها PHASE_7 §17.2:
    # botctl status trial-01 | grep last_backup) — بلا معرف: جدول الجميع
    # كما في مواصفة PHASE_6/A.1.
    if getattr(args, "tenant_id", None):
        t = state.get_tenant(args.tenant_id)
        if t is None:
            _print_fail(f"زبون غير معروف: {args.tenant_id}")
            return EXIT_ERROR
        if args.json:
            print(json.dumps(
                {"box_id": state.box_id, "tenant": {
                    "id": t.id, "state": t.state, "plan": t.plan,
                    "redis_db_index": t.redis_db_index,
                    "health_port": t.health_port,
                    "pg_database": t.pg_database, "pg_role": t.pg_role,
                    "cloud_path": t.cloud_path,
                    "memory": t.limits.memory, "cpus": t.limits.cpus,
                    "pids": t.limits.pids,
                    "created_at": t.created_at,
                    "last_backup_at": t.last_backup_at or "never",
                    "last_drill_at": t.last_drill_at or "never",
                    "suspended_until": t.suspended_until or "-",
                }}, ensure_ascii=False, indent=1))
            return EXIT_OK
        print(f"الزبون {t.id} — الصندوق {state.box_id}")
        print(f"  state:           {t.state}")
        print(f"  plan:            {t.plan} "
              f"(mem {t.limits.memory} / cpus {t.limits.cpus} / "
              f"pids {t.limits.pids} / pglim {t.limits.pg_connection_limit})")
        print(f"  redis_index:     {t.redis_db_index}")
        print(f"  health_port:     {t.health_port}")
        print(f"  pg_database:     {t.pg_database}")
        print(f"  pg_role:         {t.pg_role}")
        print(f"  cloud_path:      {t.cloud_path}")
        print(f"  created_at:      {t.created_at or '-'}")
        print(f"  last_backup:     {t.last_backup_at or 'never'}")
        print(f"  last_drill:      {t.last_drill_at or 'never'}")
        if t.suspended_until:
            print(f"  suspended_until: {t.suspended_until}")
        return EXIT_OK

    rows = [{
        "id": t.id, "state": t.state, "plan": t.plan,
        "redis_db_index": t.redis_db_index,
        "health_port": t.health_port,
        "pg_database": t.pg_database, "memory": t.limits.memory,
        "created_at": t.created_at, "last_backup_at": t.last_backup_at,
        # [PHASE_8] last_drill في الصف الجماعي أيضاً — معيار البوابة
        # G-F3 رقم 5 يقرأه من الأمر الجماعي (كان فردياً فقط).
        "last_drill_at": t.last_drill_at,
        "suspended_until": t.suspended_until,
    } for t in state.list_tenants()]
    if args.json:
        print(json.dumps({"box_id": state.box_id, "tenants": rows},
                         ensure_ascii=False, indent=1))
        return EXIT_OK
    if not rows:
        print(f"الصندوق {state.box_id}: لا زبائن بعد — ابدأ بـ botctl new <id>")
        return EXIT_OK
    # سطر لكل زبون كما في مواصفة PHASE_6/A.1 (مع امتداد PHASE_8):
    #   customer-ali   active   redis[0]   port[8080]   pg[shopbot_customer_ali]
    #   mem[384M]  bk[2026-11-14]  dr[2026-11-01]
    # bk/dr = تاريخ آخر نسخة/دريل (أول 10 خانات من ISO) — never قبل الأولى.
    def _d(iso: str) -> str:
        return iso[:10] if iso else "never"
    print(f"الصندوق {state.box_id} — {len(rows)} زبائن:")
    for r in rows:
        print(f"  {r['id']:<18} {r['state']:<9} "
              f"redis[{r['redis_db_index']}]   "
              f"port[{r['health_port']}]   "
              f"pg[{r['pg_database']}]    mem[{r['memory']}]  "
              f"bk[{_d(r['last_backup_at'])}]  dr[{_d(r['last_drill_at'])}]")
    return EXIT_OK


def cmd_list(_: argparse.Namespace) -> int:
    state = _load_state(_.fleet, allow_create=False)
    rows = [{
        "id": t.id, "state": t.state, "plan": t.plan,
        "limits": t.limits.to_dict(),
        "redis_db_index": t.redis_db_index,
        "cloud_path": t.cloud_path,
    } for t in state.list_tenants()]
    if not rows:
        print("لا زبائن بعد — botctl new <id>")
        return EXIT_OK
    print(f"{'ID':<24} {'STATE':<11} {'PLAN':<6} {'MEM':<6} {'CPUS':<6} "
          f"{'PIDS':<6} {'PGLIM':<6} {'REDIS':<6}")
    for r in rows:
        lim = r["limits"]
        print(f"{r['id']:<24} {r['state']:<11} {r['plan']:<6} "
              f"{lim['memory']:<6} {lim['cpus']:<6} {lim['pids']:<6} "
              f"{lim['pg_connection_limit']:<6} "
              f"{r['redis_db_index']!s:<6}")
    return EXIT_OK


def cmd_backup(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    res = tenant_mod.backup(state, args.tenant_id, tier=args.tier,
                            dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        if res.get("success"):
            _print_ok(f"نسخة {res.get('backup_id')} ({args.tier}) محققة "
                      f"ورُفعت للمسار المعزول")
            return EXIT_OK
        _print_fail(f"فشل النسخ: {res.get('error', '')}")
        return EXIT_BACKUP
    return EXIT_OK


def cmd_restore(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    tenant_mod.restore(state, args.tenant_id, args.backup_id,
                       dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"استُعيدت {args.backup_id} لـ {args.tenant_id} "
                  f"(تحقق بعدي ناجح)")
    return EXIT_OK


def cmd_upgrade(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=False)
    tenant_mod.upgrade(state, args.tenant_id, args.version,
                       dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"رُقّي {args.tenant_id} إلى shopbot/bot:{args.version}")
    return EXIT_OK


def cmd_import(args: argparse.Namespace) -> int:
    state = _load_state(args.fleet, allow_create=True)
    tenant_mod.import_deployment(
        state, args.tenant_id, args.env, plan=args.plan, dry_run=args.dry_run)
    if not args.dry_run:
        _persist(state)
        _print_ok(f"استُورد {args.tenant_id} من {args.env} — pending، "
                  f"bot_token حقيقي من النشر القائم")
        _print_warn(f"راجع ثم انشر: botctl doctor {args.tenant_id} && "
                    f"botctl deploy {args.tenant_id}")
    return EXIT_OK


HANDLERS = {
    "new": cmd_new, "deploy": cmd_deploy, "suspend": cmd_suspend,
    "resume": cmd_resume, "destroy": cmd_destroy, "doctor": cmd_doctor,
    "status": cmd_status, "list": cmd_list, "backup": cmd_backup,
    "restore": cmd_restore, "upgrade": cmd_upgrade, "import": cmd_import,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return HANDLERS[args.command](args)
    except tenant_mod.ConfirmRequired as exc:
        _print_fail(str(exc))
        return EXIT_CONFIRM
    except tenant_mod.FinalBackupRequired as exc:
        _print_fail(str(exc))
        return EXIT_BACKUP
    except (tenant_mod.DiskFull, tenant_mod.BackupInProgress) as exc:
        # كوارث النسخ (PHASE_6/B.2): قرص ممتلئ أو نسخة جارية → 3
        _print_fail(str(exc))
        return EXIT_BACKUP
    except tenant_mod.RestoreVerifyError as exc:
        _print_fail(str(exc))
        return EXIT_VERIFY
    except (state_mod.FleetFileMissing, state_mod.FleetValidationError,
            state_mod.DuplicateTenant, state_mod.InvalidTransition,
            tenant_mod.TenantError, tenant_mod.ProvisionError,
            backends_mod.BackendError, RuntimeError) as exc:
        _print_fail(str(exc))
        return EXIT_ERROR
    except KeyboardInterrupt:
        _print_fail("أُلغي بالإشارة")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
