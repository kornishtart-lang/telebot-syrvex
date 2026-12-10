"""ops/fleet/botctl_lib/doctor.py — فحوص doctor الحقيقية لزبون واحد (18 فحصاً).

كل فحص له معرّف ونتيجة pass/fail + دليل نصي. الفحوص تعمل عبر بروتوكول
backends الموحد — فتعمل على sim (PHASE_5/harness) وعلى الصندوق الحقيقي
(PHASE_7) بلا تغيير. طبقات العزل السبع من 00_MASTER_PLAN §2 مغطاة
بالفحوص: 01/11/12/13 (PG role+DB) · 12 (connlimit) · 13 (statement_timeout)
· 14 (عزل PG) · 15 (عزل Redis) · 16 (GPG) · 17 (مسار سحابي معزول)
· 07-10 (حاوية معزولة بحدود وبلا docker socket).

رموز الخروج: 0 كل الفحوص خضراء · 2 عزل مكسور (فحوص 14/15/17)
· 3 نسخة احتياطية غير محققة (فحص 18) · 5 فشل فحوص أخرى.
"""
from __future__ import annotations

from typing import Any

from . import state as state_mod
from . import tenant as tenant_mod

ISOLATION_CHECKS = ("pg-isolation", "redis-isolation", "cloud-path-isolation")
BACKUP_CHECKS = ("backup-verified",)

# [PHASE_7] فحوص --sql: تُشغّل بهوية دور الزبون نفسه على قاعدته (وليس
# بمدير المنصة) — بهذا تُثبت معاً: الجداول موجودة (مخطط migrator كامل)
# والدور يملك صلاحية القراءة الفعلية (لا مجرد وجود الجداول). كل استعلام
# قراءة فقط؛ لا أي أثر جانبي.
SQL_PROBES: tuple[tuple[str, str], ...] = (
    ("sql-users", "SELECT count(*) FROM users"),
    ("sql-settings", "SELECT count(*) FROM settings"),
    ("sql-orders", "SELECT count(*) FROM orders"),
    ("sql-migrations", "SELECT count(*) FROM schema_migrations"),
    ("sql-audit", "SELECT count(*) FROM audit_logs"),
)


class DoctorError(Exception):
    """فشل فحوص doctor — الرسالة تحمل التفصيل، والرمز يحدده commands.py."""


def run_checks(state: state_mod.State, tenant_id: str) -> list[dict[str, Any]]:
    """شغّل الفحوص الـ18 وأرجع قائمة نتائج [{id, ok, evidence}]."""
    t = state.get_tenant(tenant_id)
    if t is None:
        raise tenant_mod.UnknownTenant(f"زبون غير معروف: {tenant_id}")

    docker = state.backends.get("docker")
    pg = state.backends.get("pg")
    redis = state.backends.get("redis")
    gpg = state.backends.get("gpg")
    backup = state.backends.get("backup")
    cloud = state.backends.get("cloud")

    results: list[dict[str, Any]] = []

    def add(check_id: str, ok: bool, evidence: str) -> None:
        results.append({"id": check_id, "ok": bool(ok), "evidence": evidence})

    env_text = ""
    if docker is not None:
        try:
            env_text = docker.read_env(tenant_id)
        except (OSError, ValueError, RuntimeError):
            # env مفقود/غير مقروء = فحص env-lives في doctor يعلّمه أحمر
            env_text = ""
    env = tenant_mod.parse_env_text(env_text)

    # ── fleet.yml + .env ─────────────────────────────────────────────────────
    add("fleet-entry", t.state in state_mod.VALID_STATES,
        f"state={t.state} plan={t.plan}")
    env_exists = docker is not None and docker.env_file_exists(tenant_id)
    add("env-exists", env_exists,
        f".env {'موجود' if env_exists else 'مفقود'}: "
        f"{(docker.env_path(tenant_id) if docker is not None else 'no backend')}")
    env_mode = ""
    if docker is not None and env_exists:
        env_mode = oct(
            __import__("os").stat(docker.env_path(tenant_id)).st_mode & 0o777)
    add("env-perms", env_mode in ("0o600", "0600"),
        f"chmod={env_mode or 'missing'} (المطلوب 600)")
    required_keys = ("BOT_TOKEN", "POSTGRES_DB", "POSTGRES_USER",
                     "POSTGRES_PASSWORD", "REDIS_DB", "ENCRYPTION_KEY",
                     "BACKUP_GPG_KEY_ID", "CLOUD_PATH")
    missing = [k for k in required_keys if not env.get(k)]
    placeholder = ("PLACEHOLDER" in env.get("BOT_TOKEN", "").upper())
    add("env-complete", not missing and not placeholder,
        f"missing={missing or 'none'} token={'placeholder' if placeholder else 'real'}")

    # ── الحاوية وحدودها ──────────────────────────────────────────────────────
    name = f"bot_{tenant_id}"
    exists = docker is not None and docker.container_exists(name)
    add("container-defined",
        exists if t.state in ("active", "suspended") else True,
        f"state={t.state} container={'yes' if exists else 'no'}")
    running = docker is not None and docker.container_running(name)
    expected_running = t.state == "active"
    add("container-running", running == expected_running,
        f"running={running} expected={expected_running}")
    limits = docker.container_limits(name) if (docker is not None and exists) else {}
    add("limit-memory", limits.get("memory", "") == t.limits.memory,
        f"container={limits.get('memory', '-')} plan={t.limits.memory}")
    add("limit-cpus", str(limits.get("cpus", "")) == str(t.limits.cpus),
        f"container={limits.get('cpus', '-')} plan={t.limits.cpus}")
    add("limit-pids", limits.get("pids", 0) == t.limits.pids,
        f"container={limits.get('pids', '-')} plan={t.limits.pids}")
    overlay = docker.overlay_of(tenant_id) if docker is not None else {}
    overlay_text = str(overlay)
    has_socket = "docker.sock" in overlay_text or "/var/run/docker" in overlay_text
    add("no-docker-socket", not has_socket,
        "R12: لا docker socket في الحاوية" if not has_socket
        else "docker socket موجود — انتهاك R12")

    # ── PostgreSQL ───────────────────────────────────────────────────────────
    role_exists = pg is not None and pg.pg_role_exists(t.pg_role)
    add("pg-role-exists", role_exists, f"role={t.pg_role}")
    connlimit = pg.pg_connlimit(t.pg_role) if (pg is not None and role_exists) else -1
    add("pg-connlimit", connlimit == t.limits.pg_connection_limit,
        f"rolconnlimit={connlimit} plan={t.limits.pg_connection_limit}")
    st_timeout = (pg.pg_statement_timeout(t.pg_role)
                  if (pg is not None and role_exists) else -1)
    add("pg-statement-timeout",
        st_timeout == t.limits.pg_statement_timeout,
        f"statement_timeout={st_timeout} plan={t.limits.pg_statement_timeout}")

    # عزل PG: role هذا الزبون لا يستطيع الوصول لقاعدة أي زبون آخر
    isolation_ok, isolation_ev = True, "لا زبائن آخرون — لا شيء لفحصه"
    pg_password = env.get("POSTGRES_PASSWORD", "")
    others = [o for o in state.tenants if o.id != tenant_id and o.pg_database]
    for other in others:
        probe = pg.pg_try_connect(t.pg_role, pg_password, other.pg_database)
        if probe.get("success"):
            isolation_ok = False
            isolation_ev = (f"{t.pg_role} اتصل بقاعدة {other.pg_database} "
                            f"الخاصة بـ{other.id} — عزل مكسور")
            break
    else:
        if others:
            isolation_ev = (f"رُفض الوصول إلى {len(others)} قاعدة/قواعد "
                            f"للزبائن الآخرين (permission denied)")
    add("pg-isolation", isolation_ok, isolation_ev)

    # ── Redis ────────────────────────────────────────────────────────────────
    idx = t.redis_db_index if t.redis_db_index is not None else -1
    idx_ok = 0 <= idx < state_mod.REDIS_DB_COUNT
    redis_ev = f"index={idx}"
    redis_ok = idx_ok
    if redis is not None and idx_ok:
        probe_key = f"__doctor_probe_{tenant_id}"
        redis.redis_set(idx, probe_key, "1")
        leaked = [o.redis_db_index for o in state.tenants
                  if o.id != tenant_id and o.redis_db_index is not None
                  and redis.redis_get(o.redis_db_index, probe_key) == "1"]
        redis_ok = not leaked
        redis_ev += (" — المفتاح التجريبي لم يتسرب لأي فهرس آخر"
                     if redis_ok else f" — تسرب للفهارس {leaked}")
    add("redis-isolation", redis_ok, redis_ev)

    # ── GPG ──────────────────────────────────────────────────────────────────
    fpr = gpg.gpg_fingerprint(tenant_id) if gpg is not None else ""
    key_matches = bool(fpr) and (
        not t.gpg_key_id or t.gpg_key_id.upper() in fpr.upper()
        or fpr.upper().endswith(t.gpg_key_id.upper()))
    add("gpg-key", key_matches,
        f"fingerprint={'موجود' if fpr else 'مفقود'} key_id={t.gpg_key_id or '-'}")

    # ── المسار السحابي ───────────────────────────────────────────────────────
    bucket = state.platform.get("central_minio_bucket", "shopbot-central")
    expected_prefix = f"offsite:{bucket}/{tenant_id}/"
    prefix_ok = t.cloud_path.startswith(expected_prefix)
    cross_ok, cross_ev = True, "لا ملفات متقاطعة"
    if cloud is not None and prefix_ok:
        own_files = cloud.list_prefix(t.cloud_path)
        # تسرب عكسي (R11): اسم زبوننا يظهر تحت بادئة زبون آخر = خرق عزل
        # يُبلَّغ فوراً — بوت زبون لا يجب أن يرى/يكتب خارج بادئته أبداً.
        cross_tenant_leaks = [
            p for p in cloud.all_prefixes()
            if p != t.cloud_path
            and any(tenant_id in name for name in cloud.list_prefix(p))]
        cross_ok = not cross_tenant_leaks
        cross_ev = (f"{len(own_files)} ملف تحت البادئة المعزولة "
                    f"{expected_prefix}"
                    if cross_ok else
                    f"اسم هذا الزبون يظهر تحت بادئات أخرى: "
                    f"{cross_tenant_leaks}")
    add("cloud-path-isolated", prefix_ok and cross_ok,
        f"prefix={t.cloud_path} — {cross_ev}" if prefix_ok
        else f"المسار لا يبدأ بالبادئة المعزولة {expected_prefix}")

    # ── النسخ الاحتياطي ──────────────────────────────────────────────────────
    last_verified = backup is not None and backup.backup_final_verified(tenant_id)
    add("backup-verified", last_verified,
        f"آخر نسخة {'محققة+موقعة' if last_verified else 'غير محققة أو غير موجودة'} "
        f"(last_backup_at={t.last_backup_at or 'never'})")

    return results


def run_sql_checks(state: state_mod.State,
                   tenant_id: str) -> list[dict[str, Any]]:
    """فحوص SQL الإضافية (doctor --sql) بهوية دور الزبون على قاعدته.

    تعمل عبر بروتوكول backends نفسه (pg_try_query) فتنجح في sim (المالك
    يمر) وعلى الصندوق الحقيقي (الجداول فعلاً موجودة بعد أول migrate).
    استعلام محفوظ حرفياً فقط — لا تركيب SQL من مدخلات إطلاقاً.
    """
    t = state.get_tenant(tenant_id)
    if t is None:
        raise tenant_mod.UnknownTenant(f"زبون غير معروف: {tenant_id}")
    pg = state.backends.get("pg")
    docker = state.backends.get("docker")

    results: list[dict[str, Any]] = []

    def add(check_id: str, ok: bool, evidence: str) -> None:
        results.append({"id": check_id, "ok": bool(ok), "evidence": evidence})

    env_text = ""
    if docker is not None:
        try:
            env_text = docker.read_env(tenant_id)
        except (OSError, ValueError, RuntimeError):
            env_text = ""
    env = tenant_mod.parse_env_text(env_text)
    pg_password = env.get("POSTGRES_PASSWORD", "")

    if pg is None:
        add("sql-backend", False, "لا طبقة pg محقونة")
        return results
    add("sql-backend", True, "طبقة pg متاحة")

    conn = pg.pg_try_connect(t.pg_role, pg_password, t.pg_database)
    add("sql-connect", bool(conn.get("success")),
        f"اتصال بدور الزبون {t.pg_role} → {t.pg_database}: "
        f"{'ناجح' if conn.get('success') else conn.get('error', 'فشل')[-120:]}")
    if not conn.get("success"):
        # بلا اتصال بالدور لا معنى للاستعلامات — كل البقية حمراء صريحة
        for check_id, _sql in SQL_PROBES:
            add(check_id, False, "متعذر — اتصال الدور فشل (انظر sql-connect)")
        return results

    for check_id, sql in SQL_PROBES:
        probe = pg.pg_try_query(t.pg_role, pg_password, t.pg_database, sql)
        ok = bool(probe.get("success"))
        ev = (f"{sql} — {'ناجح' if ok else probe.get('error', 'فشل')[-120:]}")
        add(check_id, ok, ev)
    return results


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    failed = [r for r in results if not r["ok"]]
    isolation_failed = [r for r in failed if r["id"] in ISOLATION_CHECKS]
    backup_failed = [r for r in failed if r["id"] in BACKUP_CHECKS]
    exit_code = 0
    if isolation_failed:
        exit_code = 2
    elif backup_failed:
        exit_code = 3
    elif failed:
        exit_code = 5
    # الحالة القريرة (PHASE_6/B.2): OK خالص، أو تحذير قابل للإصلاح
    # (فحوص غير حرجة فشلت مثل .env مفقود)، أو عزل مكسور/نسخة غير محققة.
    status = {0: "OK", 2: "ISOLATION-BROKEN", 3: "BACKUP-UNVERIFIED",
              5: "WARNING"}[exit_code]
    return {
        "total": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "exit_code": exit_code,
        "status": status,
        # القضايا القابلة للقراءة: فحص فاشل واحد لكل سطر مع دليله
        "issues": [f"{r['id']}: {r['evidence']}" for r in failed],
        "results": results,
    }


def doctor(state: state_mod.State, tenant_id: str,
           sql: bool = False) -> dict[str, Any]:
    """فحص كامل + سطر تدقيق. يرفع DoctorError بالرمز المناسب عند الفشل.

    sql=True يضيف فحوص --sql (بهوية دور الزبون على قاعدته — عقد
    botctl doctor <id> --sql في PHASE_7 §17.1 فحص 18).
    """
    results = run_checks(state, tenant_id)
    if sql:
        results += run_sql_checks(state, tenant_id)
    summary = summarize(results)
    state.audit(tenant_id, "doctor" + (" --sql" if sql else ""),
                "ok" if summary["exit_code"] == 0 else "failed",
                exit_code=summary["exit_code"],
                note=f"{summary['passed']}/{summary['total']}")
    return summary


def render_report(summary: dict[str, Any], tenant_id: str) -> str:
    lines = [(f"doctor {tenant_id} — {summary['passed']}/{summary['total']} "
             f"فحوص ناجحة")]
    for r in summary["results"]:
        mark = "✓" if r["ok"] else "✗"
        lines.append(f"  {mark} {r['id']}: {r['evidence']}")
    return "\n".join(lines)
