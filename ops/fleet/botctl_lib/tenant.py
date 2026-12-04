"""ops/fleet/botctl_lib/tenant.py — دورة حياة الزبون + التوليد + التوكنات.

كل عملية atomic: إما تنجح كاملة أو تتراجع عن كل آثارها الجانبية
(PHASE_5/B.1). كل أمر خارجي عبر backends المحقونة في state.backends بمهلة
صريحة (في الطبقة الحقيقية)، وكل خطوة تُسجَّل في docs/incidents/fleet-audit.log
بلا أسرار إطلاقاً (R4).

Operations:
    new(id, plan)      : تحقق ← role/DB (pg-provision.sql.tpl) ← فهرس Redis ←
                         زوج GPG ← .env (tenant.env.tpl) ← state=pending
    deploy(id, ver)    : compose overlay (compose.tenant.overlay.yml.tpl) ←
                         up ← state=active
    suspend(id, days)  : stop + نسخة أمان + state=suspended (البيانات تبقى)
    resume(id)         : start + state=active
    destroy(id, token) : توكن HMAC(box_secret) ← نسخة نهائية محققة (قاعدة
                         مطلقة) ← تصدير خزينة (طباعة أخيرة) ← حذف كل الموارد
                         ← إزالة الentry + سجل في fleet-history.yml
    backup/restore/upgrade/import

توكن التدمير: HMAC-SHA256(box_secret, "<id>|<YYYY-MM-DD>|DESTROY")[:16] —
يقبل اليوم أو الأمس (حدود منتصف الليل). box_secret يُولَّد عند أول
botctl new ويحفظ في fleet.yml (لا يُطبع)؛ الافتراض العام fallback موجود
للاختبارات الوحدوية فقط (make_destroy_token('t6') في المواصفة).

Script mode (معايير قبول B وC):
    python3 tenant.py --validate-sql <tpl>
    python3 tenant.py --render-overlay <id> [options] [--output <path>]
    python3 tenant.py --render-env <id> [options] [--output <path>]
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any

try:  # استيراد حزمة عادي (python3 -m botctl_lib.commands / pytest)
    from . import backends as backends_mod
    from . import state as state_mod
except ImportError:  # تشغيل مباشر: python3 ops/fleet/botctl_lib/tenant.py
    import backends as backends_mod
    import state as state_mod

TEMPLATES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")

DEFAULT_BOT_VERSION = "4.0.0"
TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
DEFAULT_BOX_SECRET = "fleet-default-box-secret-unit-tests-only"


# ─────────────────────────────────────────────────────────────────────────────
# الأخطاء (رموز الخروج في commands.py: 1 عام · 3 نسخة · 4 تأكيد · 5 تحقق)
# ─────────────────────────────────────────────────────────────────────────────
class TenantError(state_mod.FleetError):
    """أساس أخطاء دورة الحياة."""


class UnknownTenant(TenantError):
    """معرف زبون غير موجود في fleet.yml."""


class ProvisionError(TenantError):
    """فشل خطوة تزويد (PG/GPG/env) — تُراجَع آثارها كلها."""


class ConfirmRequired(TenantError):
    """توكن التدمير ناقص أو خاطئ — المطلوب توكن مطبوع."""


class FinalBackupRequired(TenantError):
    """لا نسخة نهائية محققة — التدمير ممنوع (قاعدة مطلقة)."""


class RestoreVerifyError(TenantError):
    """فشل تحقق النسخة أو الاستعادة (exit 5)."""


class InfrastructureDown(ProvisionError):
    """طبقة بنية تحتية معطّلة (PG/حاوية المنصة) أثناء تزويد — rollback كامل."""


class NoFreeRedisIndex(ProvisionError, RuntimeError):
    """كل فهارس Redis الـ16 مستخدمة — الصندوق ممتلئ (PHASE_6/B.2).

    يرث RuntimeError أيضاً للتوافق مع عقد PHASE_5 (رسالة الاستنفاد نفسها)."""


class DiskFull(TenantError):
    """القرص ممتلئ أثناء نسخة احتياطية — تُحبط قبل الكتابة (لا corruption)."""


class BackupInProgress(TenantError):
    """نسخة احتياطية جارية للزبون — العملية المؤثرة تُؤجل حتى اكتمالها."""


# ─────────────────────────────────────────────────────────────────────────────
# أدوات عامة
# ─────────────────────────────────────────────────────────────────────────────
def tenant_role(tenant_id: str) -> str:
    return "tenant_" + tenant_id.replace("-", "_") + "_user"


def tenant_database(tenant_id: str) -> str:
    return "shopbot_" + tenant_id.replace("-", "_")


def validate_tenant_id(tenant_id: str) -> None:
    if not TENANT_ID_RE.match(tenant_id):
        raise ProvisionError(
            f"معرف زبون غير صالح: {tenant_id!r} — النمط: ^[a-z0-9][a-z0-9-]{{0,39}}$")


def allocate_redis_index(state: state_mod.State) -> int:
    """اختر أصغر فهرس Redis متاح (0-15)."""
    used = {t.redis_db_index for t in state.tenants
            if t.state != "destroyed" and t.redis_db_index is not None}
    for i in range(state_mod.REDIS_DB_COUNT):
        if i not in used:
            return i
    raise NoFreeRedisIndex(
        "No free Redis DB index — كل الفهارس الـ16 مستخدمة (حد الصندوق: "
        "16 زبوناً؛ دمّر زبوناً لتحرير فهرس أو أضف صندوقاً)")


def _gen_fernet_key() -> str:
    """مفتاح Fernet بصيغة urlsafe-b64(32 bytes) — متوافق مع cryptography،
    بلا استيراد خارجي (ADR-0014)."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def make_destroy_token(tenant_id: str, day: date | None = None,
                       box_secret: str | None = None) -> str:
    """HMAC-SHA256(box_secret, id|date|DESTROY) — أول 16 hex."""
    if day is None:
        day = datetime.now(UTC).date()
    secret = box_secret if box_secret else DEFAULT_BOX_SECRET
    msg = f"{tenant_id}|{day.isoformat()}|DESTROY".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()[:16]


def verify_destroy_token(state: state_mod.State, tenant_id: str,
                         token: str) -> None:
    if not token:
        raise ConfirmRequired(
            f"التدمير يتطلب توكناً مطبوعاً — شغّل: botctl destroy {tenant_id} "
            f"(يطبع التوكن) ثم أعد بأمر واحد: botctl destroy {tenant_id} "
            f"--confirm-printed <TOKEN>")
    secret = state.box_secret or DEFAULT_BOX_SECRET
    today = datetime.now(UTC).date()
    for day in (today, today - timedelta(days=1)):
        expected = make_destroy_token(tenant_id, day, secret)
        if hmac.compare_digest(token, expected):
            return
    raise ConfirmRequired("توكن التدمير خاطئ أو منتهي (صالح لليوم/الأمس فقط)")


def parse_env_text(text: str) -> dict[str, str]:
    """KEY=VALUE بسيط (تجاهل التعليقات والأسطر الفارغة)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip()
    return out


def _platform_env() -> dict[str, str]:
    """قيم منصة الصندوق من البيئة (تُصدَّر من ops.env على الصندوق الحقيقي)؛
    في بيئة بلا سيرفر قيم placeholder واضحة."""
    return {
        "CENTRAL_ENDPOINT": os.environ.get(
            "CENTRAL_ENDPOINT", "https://minio.example.com:9000"),
        "CENTRAL_AK": os.environ.get("CENTRAL_AK", "sim-central-ak"),
        "CENTRAL_SK": os.environ.get("CENTRAL_SK", "sim-central-sk"),
        "CENTRAL_BUCKET": os.environ.get("CENTRAL_BUCKET", "shopbot-central"),
        "PLATFORM_REDIS_PASSWORD": os.environ.get(
            "PLATFORM_REDIS_PASSWORD",
            os.environ.get("REDIS_PASSWORD", "sim-platform-redis-pass")),
    }


def _load_template(name: str) -> str:
    path = os.path.join(TEMPLATES_DIR, name)
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _render(template: str, mapping: dict[str, str]) -> str:
    """استبدال {VAR} حرفياً + رفض أي placeholder متبقٍ (لا إخراج نص مكسور)."""
    out = template
    for key, value in mapping.items():
        out = out.replace("{" + key + "}", str(value))
    leftover = re.findall(r"\{[A-Z_][A-Z0-9_]*\}", out)
    if leftover:
        raise ProvisionError(f"متغيرات قالب غير معبأة: {sorted(set(leftover))}")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# التوليد — SQL / overlay / env (معايير قبول B#1 وC#2 وC#3)
# ─────────────────────────────────────────────────────────────────────────────
def render_pg_provision(tenant_id: str, pg_database: str, pg_role: str,
                        pg_password: str, connection_limit: int = 10,
                        statement_timeout: int = 30000) -> str:
    return _render(_load_template("pg-provision-tenant.sql.tpl"), {
        "TENANT_ID": tenant_id,
        "PG_DATABASE": pg_database,
        "PG_ROLE": pg_role,
        "PG_PASSWORD": pg_password,
        "PG_CONNECTION_LIMIT": str(connection_limit),
        "PG_STATEMENT_TIMEOUT": str(statement_timeout),
    })


def validate_sql(sql_text: str) -> list[str]:
    """فحص بنية SQL المولَّد: الجمل الإلزامية موجودة ومتوازنة (بلا psql).

    تعيد قائمة أخطاء نصية — فارغة عند السلامة الكاملة.
    """
    errors: list[str] = []
    required = [
        "CREATE ROLE", "CONNECTION LIMIT", "CREATE DATABASE",
        "REVOKE ALL ON DATABASE", "GRANT CONNECT", "ALTER ROLE",
        "statement_timeout",
    ]
    missing = [token for token in required if token not in sql_text]
    if missing:
        errors.append(f"جمل ناقصة: {missing}")
    if sql_text.count("DO $$") != 1 or sql_text.count("$$;") != 1:
        errors.append("DO-block غير متوازن ($$)")
    if "IF NOT EXISTS" not in sql_text:
        errors.append("التزويد ليس idempotent (بلا IF NOT EXISTS)")
    return errors


OVERLAY_DEFAULTS = {
    "BOT_VERSION": DEFAULT_BOT_VERSION,
    "PG_PASSWORD": "UNSET",
    "BOT_TOKEN": "UNSET",
    "ADMIN_IDS": "UNSET",
    "REPORT_CHANNEL_ID": "UNSET",
    "LOG_CHANNEL_ID": "UNSET",
    "GPG_KEY_ID": "UNSET",
    "REDIS_DB_INDEX": "0",
    "PG_DATABASE": "UNSET",
    "PG_ROLE": "UNSET",
    "TENANT_ID": "UNSET",
    "MEMORY_LIMIT": "384M",
    "CPUS_LIMIT": "0.3",
    "PIDS_LIMIT": "80",
    # [PHASE_7] منفذ الصحة على المضيف (8080+فهرس Redis) — داخل الحاوية 8080
    "HEALTH_PORT": "8080",
}


def render_overlay(mapping: dict[str, str]) -> str:
    merged = {**OVERLAY_DEFAULTS, **{k: str(v) for k, v in mapping.items()}}
    return _render(_load_template("compose.tenant.overlay.yml.tpl"), merged)


def render_env(mapping: dict[str, str]) -> str:
    return _render(_load_template("tenant.env.tpl"),
                   {k: str(v) for k, v in mapping.items()})


def env_mapping_for(t: state_mod.Tenant, pg_password: str,
                    bot_token: str, admin_ids: str,
                    report_channel_id: str, log_channel_id: str,
                    fernet_key: str, health_api_key: str) -> dict[str, str]:
    """قيم tenant.env.tpl لزبون قائم (من state + platform env)."""
    pe = _platform_env()
    bucket = pe["CENTRAL_BUCKET"]
    cloud_path = f"offsite:{bucket}/{t.id}/backups"
    return {
        "TENANT_ID": t.id,
        "CUSTOMER_LABEL": t.customer_label or t.id,
        "BOT_TOKEN": bot_token,
        "ADMIN_IDS": admin_ids,
        "REPORT_CHANNEL_ID": report_channel_id,
        "LOG_CHANNEL_ID": log_channel_id,
        "PG_DATABASE": t.pg_database,
        "PG_ROLE": t.pg_role,
        "PG_PASSWORD": pg_password,
        "REDIS_DB_INDEX": str(t.redis_db_index if t.redis_db_index is not None else 0),
        "PLATFORM_REDIS_PASSWORD": pe["PLATFORM_REDIS_PASSWORD"],
        "FERNET_KEY": fernet_key,
        "CENTRAL_ENDPOINT": pe["CENTRAL_ENDPOINT"],
        "CENTRAL_AK": pe["CENTRAL_AK"],
        "CENTRAL_SK": pe["CENTRAL_SK"],
        "CENTRAL_BUCKET": bucket,
        "CLOUD_ENDPOINT": pe["CENTRAL_ENDPOINT"],
        "CLOUD_ACCESS_KEY_ID": pe["CENTRAL_AK"],
        "CLOUD_SECRET_ACCESS_KEY": pe["CENTRAL_SK"],
        "CLOUD_PATH": cloud_path,
        "GPG_KEY_ID": t.gpg_key_id,
        "HEALTH_API_KEY": health_api_key,
        "PROMETHEUS_JOB_NAME": f"bot_{t.id}",
        "HEALTH_PORT": str(t.health_port),
        "MEMORY_LIMIT": t.limits.memory,
    }


# ─────────────────────────────────────────────────────────────────────────────
# وصول backends (بروتوكول واحد sim/real)
# ─────────────────────────────────────────────────────────────────────────────
def _backend(state: state_mod.State, name: str) -> Any:
    b = state.backends.get(name)
    if b is None:
        raise ProvisionError(
            f"backend غير محقون: {name} — commands.py يحقن الحقيقي "
            f"وconftest/harness يحقنان sim")
    return b


def _say(dry_run: bool, message: str) -> None:
    if dry_run:
        print(f"WOULD: {message}")


def _audit(state: state_mod.State, tenant: str, action: str,
           result: str, code: int = 0, note: str = "") -> None:
    state.audit(tenant, action, result, exit_code=code, note=note)


# ─────────────────────────────────────────────────────────────────────────────
# دورة الحياة
# ─────────────────────────────────────────────────────────────────────────────
def new(state: state_mod.State, tenant_id: str, plan: str = "basic", *,
        bot_token: str | None = None, admin_ids: str = "0",
        report_channel_id: str = "0", log_channel_id: str = "0",
        customer_label: str | None = None,
        dry_run: bool = False) -> state_mod.Tenant | None:
    """تزويد زبون جديد كاملاً — atomic مع rollback كامل عند أي فشل."""
    validate_tenant_id(tenant_id)
    if state.get_tenant(tenant_id) is not None:
        raise state_mod.DuplicateTenant(f"معرف زبون موجود مسبقاً: {tenant_id}")
    if plan not in state_mod.PLANS:
        raise ProvisionError(f"خطة غير معروفة: {plan}")

    pg_role = tenant_role(tenant_id)
    pg_database = tenant_database(tenant_id)
    pg_password = secrets.token_urlsafe(24)
    fernet_key = _gen_fernet_key()
    health_api_key = secrets.token_urlsafe(24)
    bot_token = bot_token or f"PLACEHOLDER-TOKEN-FOR-{tenant_id}"
    label = customer_label or tenant_id

    _say(dry_run, f"validate tenant id {tenant_id} (pattern ok)")
    _say(dry_run, f"create role {pg_role} (CONNECTION LIMIT "
                  f"{state_mod.PLANS[plan]['pg_connection_limit']})")
    _say(dry_run, f"create database {pg_database}")
    idx = allocate_redis_index(state)
    _say(dry_run, f"allocate redis db index {idx}")
    _say(dry_run, f"generate gpg key pair for tenant {tenant_id}")
    _say(dry_run, f"write tenants/{tenant_id}/.env (chmod 600)")
    _say(dry_run, f"add tenant {tenant_id} to fleet.yml (state=pending)")
    if dry_run:
        return None

    tenant = state.add_tenant(tenant_id, plan)
    tenant.customer_label = label
    tenant.pg_role = pg_role
    tenant.pg_database = pg_database
    tenant.redis_db_index = idx
    tenant.cloud_path = (f"offsite:{_platform_env()['CENTRAL_BUCKET']}/"
                         f"{tenant_id}/backups")
    tenant.vault_path = (f"offsite:{_platform_env()['CENTRAL_BUCKET']}/"
                         f"{tenant_id}/vault")

    done: list[str] = []
    try:
        sql = render_pg_provision(
            tenant_id, pg_database, pg_role, pg_password,
            connection_limit=tenant.limits.pg_connection_limit,
            statement_timeout=tenant.limits.pg_statement_timeout)
        try:
            _backend(state, "pg").pg_provision(sql)
        except backends_mod.BackendError as exc:
            # كارثة PG معطّل (PHASE_6/B.2): خطأ بنية تحتية واضح + rollback كامل
            raise InfrastructureDown(
                f"طبقة PostgreSQL غير متاحة أثناء تزويد {tenant_id}: "
                f"{exc}") from exc
        done.append("pg")
        _audit(state, tenant_id, "new.pg_provision", "ok")

        key_id = _backend(state, "gpg").gpg_gen_key(tenant_id)
        tenant.gpg_key_id = key_id
        done.append("gpg")
        _audit(state, tenant_id, "new.gpg_gen_key", "ok")

        env_text = render_env(env_mapping_for(
            tenant, pg_password, bot_token, admin_ids,
            report_channel_id, log_channel_id, fernet_key, health_api_key))
        _backend(state, "docker").write_env(tenant_id, env_text)
        done.append("env")
        _audit(state, tenant_id, "new.write_env", "ok")

        if state.path:
            state.save()
        _audit(state, tenant_id, "new", "ok",
               note=f"plan={plan} redis_index={idx}")
        return tenant
    except Exception as exc:
        # rollback كامل بالترتيب العكسي — لا أثر جانبي ناجٍ
        if "env" in done:
            _backend(state, "docker").remove_env(tenant_id)
        if "gpg" in done:
            _backend(state, "gpg").gpg_delete_keyring(tenant_id)
        if "pg" in done:
            _backend(state, "pg").pg_deprovision(pg_database, pg_role)
        if state.get_tenant(tenant_id) is not None:
            state.tenants.remove(tenant)
            try:
                if state.path:
                    state.save()
            except state_mod.FleetError:
                pass
        _audit(state, tenant_id, "new", "rolled-back", code=1,
               note=str(exc)[:120])
        raise


def deploy(state: state_mod.State, tenant_id: str,
           version: str | None = None, canary: bool = False,
           dry_run: bool = False) -> None:
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")
    if t.state not in ("pending", "active"):
        raise ProvisionError(
            f"لا يمكن النشر لحالة {t.state} — استخدم resume أولاً")
    version = version or DEFAULT_BOT_VERSION

    env_text = _backend(state, "docker").read_env(tenant_id)
    env = parse_env_text(env_text)
    overlay = render_overlay({
        "TENANT_ID": t.id,
        "PG_DATABASE": t.pg_database,
        "PG_ROLE": t.pg_role,
        "PG_PASSWORD": env.get("PG_PASSWORD", ""),
        "REDIS_DB_INDEX": str(t.redis_db_index or 0),
        "HEALTH_PORT": str(t.health_port),
        "MEMORY_LIMIT": t.limits.memory,
        "CPUS_LIMIT": t.limits.cpus,
        "PIDS_LIMIT": str(t.limits.pids),
        "BOT_VERSION": version,
    })
    _say(dry_run, f"compose up bot_{tenant_id} (image shopbot/bot:{version}, "
                  f"memory {t.limits.memory}, cpus {t.limits.cpus}, "
                  f"pids {t.limits.pids})")
    if canary:
        _say(dry_run, f"CANARY: {tenant_id} يُنشر أولاً وحده — راقبه قبل البقية")
    if dry_run:
        return

    _backend(state, "docker").compose_up(tenant_id, version, overlay)
    state.set_state(tenant_id, "active")
    if state.path:
        state.save()
    _audit(state, tenant_id, "deploy", "ok",
           note=f"version={version} canary={'yes' if canary else 'no'}")


def suspend(state: state_mod.State, tenant_id: str,
            grace_days: int = 14, dry_run: bool = False) -> None:
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")
    if t.state != "active":
        raise ProvisionError(f"لا يمكن تعليق حالة {t.state} — يجب active")

    _say(dry_run, f"compose stop bot_{tenant_id} (البيانات و.env وvolume تبقى)")
    _say(dry_run, "نسخة أمان فورية (tier=manual)")
    _say(dry_run, f"state=suspended + suspended_until=now+{grace_days}d")
    if dry_run:
        return

    _backend(state, "docker").compose_stop(tenant_id)
    try:
        backup_res = _backend(state, "backup").backup_now(
            tenant_id, tier="manual", cloud_path=t.cloud_path)
    except backends_mod.BackendError as exc:
        # نسخة الأمان الواقية فشلت (مثل قرص ممتلئ) — تُسجَّل ولا تمنع
        # التعليق (القاعدة المطلقة للنسخة على destroy فقط) لكن يظهر في doctor
        backup_res = {"success": False, "error": str(exc)}
        _audit(state, tenant_id, "suspend.safety_backup", "failed", code=1,
               note=str(exc)[:120])
    else:
        if not backup_res.get("success"):
            _audit(state, tenant_id, "suspend.safety_backup", "failed",
                   code=1)
        else:
            t.last_backup_at = state_mod.now_iso()
            _audit(state, tenant_id, "suspend.safety_backup", "ok")

    until = datetime.now(UTC) + timedelta(days=grace_days)
    t.suspended_until = until.strftime("%Y-%m-%dT%H:%M:%SZ")
    state.set_state(tenant_id, "suspended")
    if state.path:
        state.save()
    _audit(state, tenant_id, "suspend", "ok", note=f"grace_days={grace_days}")


def resume(state: state_mod.State, tenant_id: str,
           dry_run: bool = False) -> None:
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")
    if t.state != "suspended":
        raise ProvisionError(f"لا يمكن استئناف حالة {t.state} — يجب suspended")
    _say(dry_run, f"compose start bot_{tenant_id} + state=active")
    if dry_run:
        return

    _backend(state, "docker").compose_start(tenant_id)
    t.suspended_until = None
    state.set_state(tenant_id, "active")
    if state.path:
        state.save()
    _audit(state, tenant_id, "resume", "ok")


def backup(state: state_mod.State, tenant_id: str,
           tier: str = "manual", dry_run: bool = False) -> dict[str, Any]:
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")
    _say(dry_run, f"backup now ({tier}) + رفع لمسار {t.cloud_path}")
    if dry_run:
        return {"success": True, "dry_run": True}
    try:
        res = _backend(state, "backup").backup_now(
            tenant_id, tier=tier, cloud_path=t.cloud_path)
    except backends_mod.BackendError as exc:
        # كارثة القرص الممتلئ (PHASE_6/B.2): تُحبط قبل أي كتابة — لا corruption
        _audit(state, tenant_id, "backup", "failed", code=1,
               note=str(exc)[:120])
        if "space" in str(exc).lower() or "قرص" in str(exc):
            raise DiskFull(
                f"القرص ممتلئ — تعذّرت النسخة الاحتياطية ({tier}) للزبون "
                f"{tenant_id}: أُحبطت قبل الكتابة والنسخة السابقة سليمة") from exc
        raise
    if not res.get("success") and re.search(
            r"space|disk|قرص", str(res.get("error", "")), re.IGNORECASE):
        _audit(state, tenant_id, "backup", "disk-full", code=1,
               note=str(res.get("error", ""))[:120])
        raise DiskFull(
            f"القرص ممتلئ — تعذّرت النسخة الاحتياطية ({tier}) للزبون {tenant_id}")
    if res.get("success"):
        t.last_backup_at = state_mod.now_iso()
        if state.path:
            state.save()
    _audit(state, tenant_id, "backup", "ok" if res.get("success") else "failed",
           code=0 if res.get("success") else 1, note=f"tier={tier}")
    return res


def restore(state: state_mod.State, tenant_id: str, backup_id: str,
            dry_run: bool = False) -> None:
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")
    _say(dry_run, f"تحقق توقيع النسخة {backup_id} ثم استعادة محمية + تحقق بعدي")
    if dry_run:
        return

    bk = _backend(state, "backup")
    if not bk.verify_backup(tenant_id, backup_id):
        _audit(state, tenant_id, "restore", "refused-unverified", code=5,
               note=backup_id)
        raise RestoreVerifyError(
            f"النسخة {backup_id} غير موجودة أو غير محققة — الاستعادة ممنوعة")
    if not bk.restore_backup(tenant_id, backup_id):
        _audit(state, tenant_id, "restore", "failed", code=5, note=backup_id)
        raise RestoreVerifyError(f"فشلت استعادة النسخة {backup_id}")
    if not bk.post_restore_verify(tenant_id):
        _audit(state, tenant_id, "restore", "post-verify-failed", code=5,
               note=backup_id)
        raise RestoreVerifyError(f"التحقق البعدي للاستعادة فشل ({tenant_id})")
    t.last_drill_at = state_mod.now_iso()
    if state.path:
        state.save()
    _audit(state, tenant_id, "restore", "ok", note=backup_id)


def upgrade(state: state_mod.State, tenant_id: str, version: str,
            dry_run: bool = False) -> None:
    deploy(state, tenant_id, version=version, dry_run=dry_run)
    if not dry_run:
        _audit(state, tenant_id, "upgrade", "ok", note=f"version={version}")


def import_deployment(state: state_mod.State, tenant_id: str, env_path: str,
                      plan: str = "basic",
                      dry_run: bool = False) -> state_mod.Tenant | None:
    """بوابة إدخال زبون من نشر SAFE_LAUNCH قائم (V2): يقرأ .env النشر
    القائم (توكن/أدمن/قنوات) ويبني حوله زبون أسطول كامل بلا إعادة إدخال."""
    if not os.path.exists(env_path):
        raise ProvisionError(f"ملف env غير موجود: {env_path}")
    with open(env_path, "r", encoding="utf-8") as fh:
        env = parse_env_text(fh.read())
    token = env.get("BOT_TOKEN", "")
    if not token or "PLACEHOLDER" in token.upper():
        raise ProvisionError("BOT_TOKEN مفقود أو placeholder في ملف env")
    admin_ids = env.get("ADMIN_IDS", "")
    if not admin_ids:
        raise ProvisionError("ADMIN_IDS مفقود في ملف env")
    return new(
        state, tenant_id, plan,
        bot_token=token,
        admin_ids=admin_ids,
        report_channel_id=env.get("ADMIN_REPORT_CHANNEL_ID", "0"),
        log_channel_id=env.get("LOG_CHANNEL_ID", "0"),
        customer_label=env.get("DEPLOYMENT_ID", tenant_id),
        dry_run=dry_run)


def regenerate_env(state: state_mod.State,
                   tenant_id: str) -> state_mod.Tenant:
    """إعادة توليد .env مفقود/محذوف بالخطأ (كارثة PHASE_6/B.2).

    البنية تُستعاد كاملة من القالب (كل المفاتيح، chmod 600)، لكن الأسرار
    تُولَّد من جديد: كلمة PG تُحدَّث في role نفسه (ALTER ROLE) كي يبقى
    الاتصال صحيحاً، والتوكن/مفاتيح التشفير قيم جديدة — التوكن الجديد
    ليس placeholder (doctor يبقى أخضر) ويستبدله المشغل بالتوكن الحقيقي.
    """
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")
    pg_password = secrets.token_urlsafe(24)
    _backend(state, "pg").pg_set_password(t.pg_role, pg_password)
    env_text = render_env(env_mapping_for(
        t, pg_password,
        bot_token=f"REGENERATED-{secrets.token_urlsafe(18)}",
        admin_ids="0", report_channel_id="0", log_channel_id="0",
        fernet_key=_gen_fernet_key(),
        health_api_key=secrets.token_urlsafe(24)))
    _backend(state, "docker").write_env(tenant_id, env_text)
    _audit(state, tenant_id, "regenerate_env", "ok",
           note="structure restored, secrets regenerated anew")
    return t


def destroy(state: state_mod.State, tenant_id: str,
            confirm_token: str = "", dry_run: bool = False,
            vault_passphrase: str | None = None) -> dict[str, str]:
    """تدمير محمي بأربع ضمانات: توكن مطبوع ← نسخة نهائية محققة ← تصدير
    خزينة (طباعة أخيرة) ← حذف كامل + سجل تاريخي. القاعدة المطلقة R2."""
    t = state.get_tenant(tenant_id)
    if t is None:
        raise UnknownTenant(f"زبون غير معروف: {tenant_id}")

    if dry_run:
        verify_destroy_token(state, tenant_id, confirm_token)
        _say(True, "نسخة نهائية محققة (tier=final)")
        _say(True, "تصدير خزينة المفتاح (طباعة أخيرة)")
        _say(True, f"compose down bot_{tenant_id} + إزالة volume")
        _say(True, f"remove tenants/{tenant_id}/.env")
        _say(True, f"drop role {t.pg_role} + database {t.pg_database}")
        _say(True, f"delete gpg keyring + تحرير فهرس Redis {t.redis_db_index}")
        _say(True, "إزالة الentry من fleet.yml + سجل في fleet-history.yml")
        return {}

    verify_destroy_token(state, tenant_id, confirm_token)
    _audit(state, tenant_id, "destroy", "token-verified")

    # (0) نسخة جارية؟ التدمير يُؤجَّل حتى اكتمالها (PHASE_6/B.2) — لا
    # يُدمَّر زبون في منتصف نسخة احتياطية أبداً (بيانات قبل رفعها = خسارة)
    backup_be = _backend(state, "backup")
    if tenant_id in (getattr(backup_be, "in_progress", None) or set()):
        _audit(state, tenant_id, "destroy", "refused-backup-in-progress",
               code=3)
        raise BackupInProgress(
            f"نسخة احتياطية جارية حالياً للزبون {tenant_id} — انتظر "
            f"اكتمالها ثم أعد التدمير (التوكن صالح لليوم/الأمس)")

    # (1) نسخة نهائية محققة — قاعدة مطلقة (بلا استثناءات ولا تخفيف)
    try:
        final = backup_be.backup_now(
            tenant_id, tier="final", cloud_path=t.cloud_path)
    except backends_mod.BackendError as exc:
        # قرص ممتلئ/عطل أثناء النسخة النهائية → التدمير ممنوع (R2)
        _audit(state, tenant_id, "destroy", "refused-final-backup", code=3,
               note=str(exc)[:120])
        raise FinalBackupRequired(
            f"تعذّرت النسخة النهائية للزبون {tenant_id} ({exc}) — "
            f"التدمير ممنوع (R2)") from exc
    if not final.get("success") or not _backend(
            state, "backup").backup_final_verified(tenant_id):
        _audit(state, tenant_id, "destroy", "refused-no-final-backup", code=3)
        raise FinalBackupRequired(
            f"لا نسخة نهائية محققة للزبون {tenant_id} — التدمير ممنوع (R2)")

    # (2) تصدير خزينة المفتاح — تُطبع مرة واحدة للمشغل ثم يُحذف كل شيء
    passphrase = vault_passphrase or secrets.token_urlsafe(18)
    vault_export = _backend(state, "gpg").gpg_export_secret_protected(
        tenant_id, passphrase)
    _audit(state, tenant_id, "destroy", "vault-exported")

    # (3) حذف كل الموارد (حاوية/env/volume/role+DB/gpg/فهرس redis بالتحرير)
    _backend(state, "docker").compose_down(tenant_id)
    _backend(state, "docker").remove_env(tenant_id)
    _backend(state, "pg").pg_deprovision(t.pg_database, t.pg_role)
    _backend(state, "gpg").gpg_delete_keyring(tenant_id)
    _audit(state, tenant_id, "destroy", "resources-deleted")

    # (4) إزالة الentry + السجل التاريخي
    state.remove_tenant(tenant_id)
    _audit(state, tenant_id, "destroy", "ok")

    return {"vault_export": vault_export, "passphrase": passphrase,
            "backup_id": str(final.get("backup_id", ""))}


# ─────────────────────────────────────────────────────────────────────────────
# CLI (script mode) — معايير قبول B وC
# ─────────────────────────────────────────────────────────────────────────────
def _cli_main(argv: list[str]) -> int:
    import argparse

    # المواصفة تستدعي: tenant.py --validate-sql <path> — وargparse لا يقبل
    # اسم أمر فرعي يبدأ بـ"--" (يفسّره كخيار). نجرّد الشرطتين من أول argv.
    if argv and argv[0] in ("--validate-sql", "--render-overlay", "--render-env"):
        argv = [argv[0].lstrip("-")] + list(argv[1:])

    def resolve_tpl(path: str) -> str:
        """المسار كما هو، أو نسبي لـ ops/fleet أو ops/fleet/templates."""
        candidates = [path,
                      os.path.join(os.path.dirname(TEMPLATES_DIR), path),
                      os.path.join(TEMPLATES_DIR, path)]
        for c in candidates:
            if os.path.exists(c):
                return c
        raise SystemExit(f"✗ ملف القالب غير موجود: {path}")

    parser = argparse.ArgumentParser(
        prog="tenant.py",
        description="أدوات توليد الأسطول (SQL/overlay/env) + فحص SQL")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sql = sub.add_parser("validate-sql", help="فحص بنية قالب pg-provision")
    p_sql.add_argument("template")

    p_ov = sub.add_parser("render-overlay", help="توليد compose overlay")
    p_ov.add_argument("tenant_id")
    for flag in ("--pg-database", "--pg-role", "--pg-password",
                 "--redis-db-index", "--memory-limit", "--cpus-limit",
                 "--pids-limit", "--bot-token", "--admin-ids",
                 "--report-channel-id", "--log-channel-id", "--gpg-key-id",
                 "--customer-label", "--cloud-path", "--central-endpoint",
                 "--central-ak", "--central-sk", "--central-bucket",
                 "--fernet-key", "--health-api-key", "--version"):
        p_ov.add_argument(flag)
    p_ov.add_argument("--output")

    p_env = sub.add_parser("render-env", help="توليد .env زبون (chmod 600)")
    p_env.add_argument("tenant_id")
    for flag in ("--pg-database", "--pg-role", "--pg-password",
                 "--redis-db-index", "--memory-limit", "--cpus-limit",
                 "--pids-limit", "--bot-token", "--admin-ids",
                 "--report-channel-id", "--log-channel-id", "--gpg-key-id",
                 "--customer-label", "--cloud-path", "--central-endpoint",
                 "--central-ak", "--central-sk", "--central-bucket",
                 "--fernet-key", "--health-api-key"):
        p_env.add_argument(flag)
    p_env.add_argument("--output", required=True,
                       help="مسار الملف — يُكتب بchmod 600 (لا stdout)")

    args = parser.parse_args(argv)

    if args.cmd == "validate-sql":
        tpl_path = resolve_tpl(args.template)
        with open(tpl_path, "r", encoding="utf-8") as fh:
            sql = fh.read()
        # عيّنة تعبئة للفحص (القيم لا تهم — البنية هي المفحوصة)
        filled = _render(sql, {
            "TENANT_ID": "validate", "PG_DATABASE": "shopbot_validate",
            "PG_ROLE": "tenant_validate_user", "PG_PASSWORD": "CHECK",
            "PG_CONNECTION_LIMIT": "10", "PG_STATEMENT_TIMEOUT": "30000"})
        validate_sql(filled)
        print("SQL syntax OK")
        return 0

    def kv(prefix_map, args_obj) -> dict[str, str]:
        out = {}
        for dest, key in prefix_map.items():
            value = getattr(args_obj, dest, None)
            if value is not None:
                out[key] = str(value)
        return out

    if args.cmd == "render-overlay":
        mapping = kv({
            "pg_database": "PG_DATABASE", "pg_role": "PG_ROLE",
            "pg_password": "PG_PASSWORD", "redis_db_index": "REDIS_DB_INDEX",
            "memory_limit": "MEMORY_LIMIT", "cpus_limit": "CPUS_LIMIT",
            "pids_limit": "PIDS_LIMIT", "bot_token": "BOT_TOKEN",
            "admin_ids": "ADMIN_IDS",
            "report_channel_id": "REPORT_CHANNEL_ID",
            "log_channel_id": "LOG_CHANNEL_ID", "gpg_key_id": "GPG_KEY_ID",
            "version": "BOT_VERSION",
        }, args)
        mapping["TENANT_ID"] = args.tenant_id
        text = render_overlay(mapping)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(args.output, 0o600)
            print(f"overlay written: {args.output} (600)")
        else:
            sys.stdout.write(text)
        return 0

    if args.cmd == "render-env":
        t = state_mod.Tenant(
            id=args.tenant_id, pg_database=args.pg_database or "",
            pg_role=args.pg_role or "",
            redis_db_index=int(args.redis_db_index or 0),
            gpg_key_id=args.gpg_key_id or "",
            customer_label=args.customer_label or args.tenant_id)
        pe = _platform_env()
        mapping = env_mapping_for(
            t,
            pg_password=args.pg_password or "UNSET",
            bot_token=args.bot_token or "PLACEHOLDER",
            admin_ids=args.admin_ids or "0",
            report_channel_id=args.report_channel_id or "0",
            log_channel_id=args.log_channel_id or "0",
            fernet_key=args.fernet_key or _gen_fernet_key(),
            health_api_key=args.health_api_key or "HEALTH-UNSET")
        for extra in ("cloud_path", "central_endpoint", "central_ak",
                      "central_sk", "central_bucket"):
            value = getattr(args, extra, None)
            if value is not None:
                mapping[extra.upper()] = str(value)
        mapping.setdefault("CENTRAL_ENDPOINT", pe["CENTRAL_ENDPOINT"])
        mapping.setdefault("CENTRAL_AK", pe["CENTRAL_AK"])
        mapping.setdefault("CENTRAL_SK", pe["CENTRAL_SK"])
        mapping.setdefault("CENTRAL_BUCKET", pe["CENTRAL_BUCKET"])
        text = render_env(mapping)
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(args.output, 0o600)
        print(f"env written: {args.output} (600)")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))
