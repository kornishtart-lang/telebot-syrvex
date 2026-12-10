"""ops/fleet/botctl_lib/sim.py — طبقة المحاكاة (harness + الاختبارات، بلا سيرفر).

نفس بروتوكول backends.py الحقيقي تماماً (الأسماء والدلالات)، لكن بلا docker
ولا psql: القاعدة الصريحة في PHASE_5 — «لو docker غير متاح، harness يستخدم
stubs». الأمانة هنا في المحاكاة:

    SimPostgres  — يدافع عن نفسه بمنطق PostgreSQL نفسه المعتمد في التزويد:
                   REVOKE FROM PUBLIC + GRANT CONNECT للمالك فقط، فيرفض
                   role الزبون A الاتصال بقاعدة الزبون B بـ«permission
                   denied»، ويفرض CONNECTION LIMIT، وينفّذ SQL المولَّد فعلياً
                   (exec_sql) بدلالات idempotent مطابقة للقالب (IF NOT EXISTS
                   محترمة؛ CREATE العاري على موجود = خطأ، كما في psql).
    SimRedis     — 16 فهرساً منفصلة فعلاً (dict لكل فهرس) — عزل حقيقي للبيانات.
    SimGpg       — GPG حقيقي 100% (subprocess gpg --quick-generate-key rsa2048،
                   ~0.1s للمفتاح) بمجلد GNUPGHOME لكل زبون — مفتاح A لا يفك
                   تشفير B أبداً لأن فك التشفير يحدث فعلياً بـgpg.
    SimDocker    — حاويات/حجوم/ملفات env بحدود موارد تُقرأ من overlay
                   المُحلَّل (docker inspect مكافئ).
    SimBackup    — سجل نسخ بتحقق توقيع؛ يمكن تعطيله (كوارث) أو جعله يفشل.
    SimCloud     — مسارات سحابية معزولة ببادئة لكل زبون (rclone lsf مكافئ).

لا شيء هنا يُستخدم في الإنتاج — PHASE_7 يشغّل backends.py الحقيقي على R2G.
كل الأسرار المولدة قيم عشوائية محلية لا قيمة لها خارج بيئة الاختبار.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import state as state_mod
from .backends import BackendError, LocalGpg

REDIS_DB_COUNT = state_mod.REDIS_DB_COUNT


def _password_verifier(password: str) -> str:
    """verifier مُلبّد لكلمة دور PG — كما يخزّن PG الحقيقي SCRAM-SHA-256
    (ملح عشوائي + هضم) لا النص الصريح؛ بذلك لا يظهر نص واضح لأي سر في
    sim-state.json إطلاقاً، ومع ذلك تظل المصادقة قابلة للتحقق."""
    salt = secrets.token_hex(8)
    digest = hashlib.sha256(
        (salt + ":" + password).encode("utf-8")).hexdigest()
    return f"scram-sha256${salt}${digest}"


def _password_matches(candidate: str, stored: str) -> bool:
    """تحقق كلمة مرور مقابل verifier مخزّن (شكل scram-sha256$ملح$هضم)."""
    parts = stored.split("$", 2)
    if len(parts) != 3 or parts[0] != "scram-sha256":
        return False
    _scheme, salt, digest = parts
    check = hashlib.sha256(
        (salt + ":" + candidate).encode("utf-8")).hexdigest()
    return secrets.compare_digest(check, digest)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class SimResult:
    """نتيجة عملية خارجية مكافئة لاتصال PG: نجاح/خطأ نصي."""
    success: bool
    error: str = ""
    rows: list[dict[str, Any]] | None = None


# ─────────────────────────────────────────────────────────────────────────────
# SimPostgres — خادم PostgreSQL مشترك محاكى بدلالات التزويد الحقيقية
# ─────────────────────────────────────────────────────────────────────────────
class SimPostgres:
    def __init__(self) -> None:
        # role -> {password: verifier (scram-sha256$ملح$هضم — لا نص صريح)،
        #          connlimit, statement_timeout, lock_timeout, idle_timeout, grants}
        self.roles: dict[str, dict[str, Any]] = {}
        # database -> {owner, public_access}
        self.databases: dict[str, dict[str, Any]] = {}
        self.open_sessions: dict[str, int] = {}

    # ── تزويد/إزالة ──────────────────────────────────────────────────────────
    def provision(self, database: str, role: str, password: str,
                  connection_limit: int = 10,
                  statement_timeout: int = 30000) -> None:
        self.roles[role] = {
            "password": _password_verifier(password),
            "connlimit": connection_limit,
            "statement_timeout": statement_timeout,
            "lock_timeout": 5000, "idle_in_transaction_session_timeout": 60000,
        }
        self.databases[database] = {"owner": role, "public_access": False}
        self.open_sessions[role] = 0

    def deprovision(self, database: str, role: str) -> None:
        self.databases.pop(database, None)
        self.roles.pop(role, None)
        self.open_sessions.pop(role, None)

    def role_exists(self, role: str) -> bool:
        return role in self.roles

    def database_exists(self, database: str) -> bool:
        return database in self.databases

    def connlimit(self, role: str) -> int:
        return int(self.roles[role]["connlimit"])

    def statement_timeout(self, role: str) -> int:
        return int(self.roles[role]["statement_timeout"])

    # ── محاولات وصول (أساس اختبار العزل) ────────────────────────────────────
    def try_connect_to(self, role: str, password: str, database: str) -> SimResult:
        if role not in self.roles:
            return SimResult(False, f'role "{role}" does not exist')
        if not _password_matches(password, self.roles[role]["password"]):
            return SimResult(False, "password authentication failed for user "
                                    f"\"{role}\"")
        if database not in self.databases:
            # PG لا يكشف عن قواعد لا صلاحية CONNECT عليها — نفس الرسالة
            return SimResult(False, f'database "{database}" does not exist')
        db = self.databases[database]
        if db["owner"] != role:
            return SimResult(
                False, f"permission denied for database \"{database}\"")
        if self.open_sessions.get(role, 0) >= self.roles[role]["connlimit"]:
            return SimResult(
                False, f"too many connections for role \"{role}\"")
        self.open_sessions[role] = self.open_sessions.get(role, 0) + 1
        return SimResult(True)

    def try_query(self, role: str, password: str, database: str,
                  sql: str) -> SimResult:
        conn = self.try_connect_to(role, password, database)
        if not conn.success:
            return conn
        # الاتصال نجح (الملك) — الاستعلام يمر؛ نغلق الجلسة فوراً
        self.close(role)
        return SimResult(True, rows=[])

    def close(self, role: str) -> None:
        if self.open_sessions.get(role, 0) > 0:
            self.open_sessions[role] -= 1

    # ── exec_sql — تنفيذ SQL المولَّد فعلياً (اختبار idempotency) ────────────
    def exec_sql(self, sql_text: str) -> list[str]:
        """طبّق جمل التزويد بدلالات PostgreSQL: الDO-block محروس بـIF NOT
        EXISTS؛ CREATE العاري على موجود = duplicate error (كما في psql)."""
        notices: list[str] = []
        # 1) DO block الداخلي
        m = re.search(
            r"IF NOT EXISTS \(SELECT FROM pg_roles WHERE rolname = '([^']+)'\)"
            r"\s*THEN\s*CREATE ROLE (\S+) LOGIN PASSWORD '([^']*)'\s*"
            r"CONNECTION LIMIT (\d+)", sql_text)
        if m:
            _guard, role, password, limit = m.groups()
            if role in self.roles:
                notices.append(f"Role {role} already exists")
            else:
                self.roles.setdefault(role, {
                    "password": _password_verifier(password),
                    "connlimit": int(limit),
                    "statement_timeout": 30000, "lock_timeout": 5000,
                    "idle_in_transaction_session_timeout": 60000})
                self.open_sessions.setdefault(role, 0)
                notices.append(f"Created role {role}")
        else:
            bare = re.search(r"CREATE ROLE (\S+) LOGIN PASSWORD '([^']*)'"
                             r"\s*CONNECTION LIMIT (\d+)", sql_text)
            if bare:
                role, password, limit = bare.groups()
                if role in self.roles:
                    raise RuntimeError(
                        f'ERROR: role "{role}" already exists')
                self.roles[role] = {
                    "password": _password_verifier(password),
                    "connlimit": int(limit),
                    "statement_timeout": 30000, "lock_timeout": 5000,
                    "idle_in_transaction_session_timeout": 60000}
                self.open_sessions[role] = 0
                notices.append(f"Created role {role}")

        m = re.search(
            r"IF NOT EXISTS \(SELECT FROM pg_database WHERE datname = "
            r"'([^']+)'\)\s*THEN\s*EXECUTE 'CREATE DATABASE (\S+) OWNER (\S+)'",
            sql_text)
        if m:
            _guard, database, owner = m.groups()
            if database in self.databases:
                notices.append(f"Database {database} already exists")
            else:
                self.databases[database] = {"owner": owner,
                                            "public_access": False}
                notices.append(f"Created database {database}")
        else:
            bare = re.search(r"CREATE DATABASE (\S+)", sql_text)
            if bare and bare.group(1) not in self.databases \
                    and "EXECUTE" not in sql_text:
                self.databases[bare.group(1)] = {"owner": "postgres",
                                                "public_access": False}

        # 2) GRANT / REVOKE
        if re.search(r"REVOKE ALL ON DATABASE \S+ FROM PUBLIC", sql_text):
            notices.append("revoked public access")
        for db_m in re.finditer(
                r"GRANT (ALL|CONNECT) ON DATABASE (\S+) TO (\S+)", sql_text):
            _kind, database, role = db_m.groups()
            if database in self.databases:
                self.databases[database]["public_access"] = False

        # 3) ALTER ROLE ... SET (على role موجود فقط — وإلا خطأ كما في PG)
        for key, pat in (
                ("statement_timeout", r"ALTER ROLE (\S+) SET statement_timeout = (\d+)"),
                ("lock_timeout", r"ALTER ROLE (\S+) SET lock_timeout = (\d+)"),
                ("idle_in_transaction_session_timeout",
                 r"ALTER ROLE (\S+) SET idle_in_transaction_session_timeout = (\d+)")):
            for am in re.finditer(pat, sql_text):
                role, value = am.groups()
                if role not in self.roles:
                    raise RuntimeError(f'ERROR: role "{role}" does not exist')
                self.roles[role][key] = int(value)
                notices.append(f"alter {role} set {key}={value}")
        return notices


# ─────────────────────────────────────────────────────────────────────────────
# SimRedis — 16 فهرساً منفصلة فعلاً
# ─────────────────────────────────────────────────────────────────────────────
class SimRedisClient:
    def __init__(self, store: dict[str, str], index: int):
        self._store = store
        self.db_index = index

    def set(self, key: str, value: str) -> None:
        self._store[key] = value

    def get(self, key: str) -> str | None:
        return self._store.get(key)

    def delete(self, key: str) -> None:
        self._store.pop(key, None)

    def keys(self) -> list[str]:
        return sorted(self._store)


class SimRedis:
    def __init__(self, password: str = "") -> None:
        self.dbs: list[dict[str, str]] = [{} for _ in range(REDIS_DB_COUNT)]
        self.password = password

    def client(self, index: int, password: str = "") -> SimRedisClient:
        if password != self.password:
            raise RuntimeError("ERR invalid password")
        if not (0 <= index < REDIS_DB_COUNT):
            raise RuntimeError("ERR DB index is out of range")
        return SimRedisClient(self.dbs[index], index)


# ─────────────────────────────────────────────────────────────────────────────
# SimGpg — GPG حقيقي 100% (LocalGpg من backends.py — مصدر واحد لا تكرار)
# ─────────────────────────────────────────────────────────────────────────────
class SimGpg(LocalGpg):
    """زوج مفاتيح GPG حقيقي لكل زبون — نفس التنفيذ الذي سيعمل على الصندوق
    في PHASE_7 (subprocess gpg حقيقي، لا محاكاة تشفير إطلاقاً)."""

    # ── مهايئات البروتوكول (نفس أسماء RealBackends — يستدعيها tenant.py) ─────
    def gpg_gen_key(self, tenant_id: str) -> str:
        return self.gen_key(tenant_id)

    def gpg_fingerprint(self, tenant_id: str) -> str:
        return self.fingerprint(tenant_id)

    def gpg_key_id(self, tenant_id: str) -> str:
        return self.key_id(tenant_id)

    def gpg_delete_keyring(self, tenant_id: str) -> None:
        self.delete_keyring(tenant_id)

    def gpg_export_public(self, tenant_id: str) -> str:
        return self.export_public(tenant_id)

    def gpg_export_secret_protected(self, tenant_id: str,
                                    passphrase: str) -> str:
        return self.export_secret_protected(tenant_id, passphrase)




# ─────────────────────────────────────────────────────────────────────────────
# SimDocker — حاويات/حجوم/ملفات env بحدود تُقرأ من overlay
# ─────────────────────────────────────────────────────────────────────────────
class SimDocker:
    def __init__(self, root: str) -> None:
        self.root = os.path.join(root, "tenants")
        os.makedirs(self.root, exist_ok=True)
        # name -> {running, image, limits{memory,cpus,pids}, mounts[]}
        self.containers: dict[str, dict[str, Any]] = {}
        # حاويات المنصة المشتركة (compose.platform.yml): fleet_postgres /
        # fleet_redis / fleet_backup — توقّفها = كارثة بنية تحتية (PHASE_6/B.2)
        self.platform_containers: dict[str, dict[str, Any]] = {
            "fleet_postgres": {"running": True},
            "fleet_redis": {"running": True},
            "fleet_backup": {"running": True},
            "fleet_node_exporter": {"running": True},
            "fleet_postgres_exporter": {"running": True},
        }
        self.volumes: set = set()
        self._env_paths: dict[str, str] = {}
        self._overlays: dict[str, dict[str, Any]] = {}

    def _tenant_dir(self, tenant_id: str) -> str:
        d = os.path.join(self.root, tenant_id)
        os.makedirs(d, exist_ok=True)
        return d

    # env
    def write_env(self, tenant_id: str, content: str) -> str:
        path = os.path.join(self._tenant_dir(tenant_id), ".env")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(path, 0o600)
        self._env_paths[tenant_id] = path
        return path

    def read_env(self, tenant_id: str) -> str:
        path = self._env_paths.get(tenant_id)
        if not path or not os.path.exists(path):
            raise RuntimeError(f".env غير موجود للزبون {tenant_id}")
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()

    def env_path(self, tenant_id: str) -> str:
        return self._env_paths.get(tenant_id, "")

    def remove_env(self, tenant_id: str) -> None:
        path = self._env_paths.pop(tenant_id, None)
        if path and os.path.exists(path):
            os.unlink(path)

    def env_file_exists(self, tenant_id: str) -> bool:
        path = self._env_paths.get(tenant_id)
        return bool(path and os.path.exists(path))

    # compose
    def compose_up(self, tenant_id: str, version: str,
                   overlay_text: str) -> None:
        overlay = state_mod._yaml_load_any(overlay_text)
        self._overlays[tenant_id] = overlay
        name = f"bot_{tenant_id}"
        service = overlay.get("services", {}).get(name, {})
        # [PHASE_7 / V2] الحدود التي يفرضها docker compose فعلياً خارج swarm
        # هي mem_limit/cpus/pids_limit — هذه هي الحقيقة عند التشغيل، فهي
        # المصدر عند القراءة. deploy.resources (swarm-only) احتياط توافقي
        # مع القوالب القديمة كي لا تنكسر استدعاءات sim القائمة.
        swarm_limits = (service.get("deploy", {}).get("resources", {})
                        .get("limits", {}))
        limits = {
            "memory": str(service.get("mem_limit",
                                      swarm_limits.get("memory", ""))),
            "cpus": str(service.get("cpus",
                                    swarm_limits.get("cpus", ""))),
            "pids": int(service.get("pids_limit",
                                    swarm_limits.get("pids", 0)) or 0),
        }
        # volumes بالشكل القصير (str: "vol:/container:ro") أو الطويل (dict)
        mounts = []
        for v in service.get("volumes", []):
            if isinstance(v, str):
                mounts.append(v)
            elif isinstance(v, dict):
                mounts.append(
                    f"{v.get('source', '')}:{v.get('target', '')}")
        self.containers[name] = {
            "running": True,
            "image": f"shopbot/bot:{version}",
            "limits": {
                "memory": str(limits.get("memory", "")),
                "cpus": str(limits.get("cpus", "")),
                "pids": int(limits.get("pids", 0) or 0)},
            "mounts": mounts,
        }
        self.volumes.add(f"tenant_{tenant_id}_data")

    def compose_stop(self, tenant_id: str) -> None:
        name = f"bot_{tenant_id}"
        if name in self.containers:
            self.containers[name]["running"] = False

    def compose_start(self, tenant_id: str) -> None:
        name = f"bot_{tenant_id}"
        if name not in self.containers:
            raise RuntimeError(f"لا حاوية للزبون {tenant_id} لتشغيلها")
        self.containers[name]["running"] = True

    def compose_down(self, tenant_id: str) -> None:
        self.containers.pop(f"bot_{tenant_id}", None)
        self._overlays.pop(tenant_id, None)
        self.volumes.discard(f"tenant_{tenant_id}_data")

    def stop_container(self, name: str) -> None:
        """إيقاف أي حاوية بالاسم (منصة أو زبون) — زر كوارث الاختبارات."""
        if name in self.platform_containers:
            self.platform_containers[name]["running"] = False
        elif name in self.containers:
            self.containers[name]["running"] = False
        else:
            raise RuntimeError(f"حاوية غير معروفة: {name}")

    def start_container(self, name: str) -> None:
        if name in self.platform_containers:
            self.platform_containers[name]["running"] = True
        elif name in self.containers:
            self.containers[name]["running"] = True
        else:
            raise RuntimeError(f"حاوية غير معروفة: {name}")

    def container_exists(self, name: str) -> bool:
        return name in self.containers or name in self.platform_containers

    def container_running(self, name: str) -> bool:
        if name in self.platform_containers:
            return bool(self.platform_containers[name]["running"])
        c = self.containers.get(name)
        return bool(c and c["running"])

    # ── نمذجة cgroup (حدود الموارد تُفرض فعلاً — PHASE_6/A.2) ────────────────
    @staticmethod
    def _mb(limit: str) -> int:
        """'384M'/'1G' → ميغابايت (حد cgroup كما يقرأه docker inspect)."""
        text = str(limit).strip().upper()
        if text.endswith("G"):
            return int(float(text[:-1]) * 1024)
        if text.endswith("M"):
            return int(text[:-1])
        return int(text or 0)

    def simulate_memory_pressure(self, name: str,
                                 megabytes: int) -> dict[str, Any]:
        """تخصيص ذاكرة لحاوية: تجاوز حد cgroup → OOM-kill لها وحدها
        (الجيران لا يسقطون — عزل الموارد)."""
        c = self.containers.get(name)
        if c is None:
            raise RuntimeError(f"لا حاوية باسم {name}")
        limit_mb = self._mb(c["limits"]["memory"])
        if megabytes > limit_mb:
            c["running"] = False
            c["oom_killed"] = True
            return {"killed": True,
                    "reason": f"OOM: {megabytes}MB > حد {limit_mb}MB"}
        return {"killed": False, "within_limit": limit_mb}

    def simulate_pids(self, name: str, count: int) -> dict[str, Any]:
        """محاولة spawn عمليات: تجاوز pids-limit → fork يفشل (الحاوية تبقى)."""
        c = self.containers.get(name)
        if c is None:
            raise RuntimeError(f"لا حاوية باسم {name}")
        limit = int(c["limits"].get("pids", 0) or 0)
        if count > limit:
            return {"forked": False,
                    "reason": f"fork رُفض: pids-limit {limit}"}
        return {"forked": True, "within_limit": limit}

    def container_limits(self, name: str) -> dict[str, Any]:
        c = self.containers.get(name)
        return dict(c["limits"]) if c else {}

    def container_image(self, name: str) -> str:
        c = self.containers.get(name)
        return str(c["image"]) if c else ""

    def volume_exists(self, tenant_id: str) -> bool:
        return f"tenant_{tenant_id}_data" in self.volumes

    def overlay_of(self, tenant_id: str) -> dict[str, Any]:
        return dict(self._overlays.get(tenant_id, {}))


# ─────────────────────────────────────────────────────────────────────────────
# SimBackup — سجل نسخ بتحقق توقيع (قابل للتعطيل لكوارث الجلسة D)
# ─────────────────────────────────────────────────────────────────────────────
class SimBackup:
    def __init__(self, cloud: SimCloud | None = None) -> None:
        self.backups: dict[str, list[dict[str, Any]]] = {}
        self.mode = "ok"          # ok | disabled | unverified
        self.in_progress: set[str] = set()   # نسخ جارية (زر كوارث الاختبارات)
        self.disk_free_pct: float = 100.0   # امتلاء القرص (زر كوارث الاختبارات)
        self._cloud = cloud        # النسخة تُدرج في مسار الزبون السحابي المعزول

    # أزرار الاختبارات (mock_backup)
    def disable(self) -> None:
        self.mode = "disabled"

    def enable(self) -> None:
        self.mode = "ok"

    def enable_final_verified(self) -> None:
        self.mode = "ok"

    def enable_unverified(self) -> None:
        """النسخة تُنشأ لكن توقيعها لا يتحقق (سيناريو restore)."""
        self.mode = "unverified"

    def start_async(self, tenant_id: str) -> None:
        """نسخة «جارية» (كارثة: destroy أثناء نسخة قيد التنفيذ)."""
        self.in_progress.add(tenant_id)

    def wait_for_completion(self, tenant_id: str) -> dict[str, Any]:
        """اكتمال النسخة الجارية: تُسجَّل محققة ويُحرَّر القفل."""
        self.in_progress.discard(tenant_id)
        seq = len(self.backups.get(tenant_id, [])) + 1
        record = {
            "backup_id": f"bk-{tenant_id}-{seq:04d}", "tier": "manual",
            "success": True,
            "signature_ok": self.mode != "unverified",
            "verified": self.mode != "unverified",
            "at": _now(),
        }
        self.backups.setdefault(tenant_id, []).append(record)
        return dict(record)

    def backup_now(self, tenant_id: str, tier: str = "manual",
                   cloud_path: str = "") -> dict[str, Any]:
        if tenant_id in self.in_progress:
            raise BackendError(
                f"نسخة جارية بالفعل للزبون {tenant_id} — انتظر اكتمالها")
        if self.disk_free_pct < 2.0:
            # القرص ممتلئ: تُحبط النسخة قبل أي كتابة — لا corruption إطلاقاً
            raise BackendError(
                "no space left on device — القرص ممتلئ؛ أُحبطت النسخة "
                "قبل الكتابة (النسخة السابقة سليمة)")
        if self.mode == "disabled":
            return {"success": False, "error": "backup subsystem disabled"}
        seq = len(self.backups.get(tenant_id, [])) + 1
        record = {
            "backup_id": f"bk-{tenant_id}-{seq:04d}", "tier": tier,
            "success": True,
            "signature_ok": self.mode != "unverified",
            "verified": self.mode != "unverified",
            "at": _now(),
        }
        self.backups.setdefault(tenant_id, []).append(record)
        if self._cloud is not None and cloud_path:
            self._cloud.put(cloud_path, f"{record['backup_id']}.tar.gz.gpg")
        return dict(record)

    def last_backup(self, tenant_id: str) -> dict[str, Any] | None:
        bs = self.backups.get(tenant_id, [])
        return dict(bs[-1]) if bs else None

    def backup_final_verified(self, tenant_id: str) -> bool:
        if self.mode == "disabled":
            return False
        last = self.last_backup(tenant_id)
        return bool(last and last.get("verified")
                    and last.get("signature_ok"))

    def verify_backup(self, tenant_id: str, backup_id: str) -> bool:
        if self.mode == "disabled":
            return False
        for b in self.backups.get(tenant_id, []):
            if b["backup_id"] == backup_id:
                return bool(b.get("verified") and b.get("signature_ok"))
        return False

    def restore_backup(self, tenant_id: str, backup_id: str) -> bool:
        """استعادة محمية: تُرفض إن لم توجد أو لم تتحقق (R: exit 5)."""
        return self.verify_backup(tenant_id, backup_id)

    def post_restore_verify(self, tenant_id: str) -> bool:
        return self.mode != "disabled"


# ─────────────────────────────────────────────────────────────────────────────
# SimCloud — مسارات سحابية معزولة ببادئة لكل زبون
# ─────────────────────────────────────────────────────────────────────────────
class SimCloud:
    def __init__(self) -> None:
        self._files: dict[str, list[str]] = {}

    def put(self, prefix: str, name: str) -> None:
        self._files.setdefault(prefix, []).append(name)

    def list_prefix(self, prefix: str) -> list[str]:
        return sorted(self._files.get(prefix, []))

    def all_prefixes(self) -> list[str]:
        return sorted(self._files)


# ─────────────────────────────────────────────────────────────────────────────
# مهايئات البروتوكول — نفس أسماء RealBackends فوق الخوادم المحاكاة
# ─────────────────────────────────────────────────────────────────────────────
class SimPgBackend:
    """بروتوكول pg الموحد: يستقبل SQL المولَّد فعلياً وينفذه exec_sql —
    فيثبت كل تشغيل أن قالب pg-provision نفسه يعمل (لا بنية موازية).

    حاوية المنصة fleet_postgres يجب أن تعمل (تُراقَب عبر SimDocker):
    توقيفها = كارثة «بنية تحتية معطّلة» → BackendError واضح (PHASE_6/B.2).
    """

    def __init__(self, server: SimPostgres,
                 docker: SimDocker | None = None) -> None:
        self.server = server
        self._docker = docker

    def _require_pg_up(self) -> None:
        if (self._docker is not None
                and not self._docker.container_running("fleet_postgres")):
            raise BackendError(
                "fleet_postgres معطّلة — طبقة PostgreSQL غير متاحة")

    def pg_provision(self, sql_text: str) -> None:
        self._require_pg_up()
        self.server.exec_sql(sql_text)

    def pg_deprovision(self, database: str, role: str) -> None:
        self._require_pg_up()
        self.server.deprovision(database, role)

    def pg_role_exists(self, role: str) -> bool:
        self._require_pg_up()
        return self.server.role_exists(role)

    def pg_database_exists(self, database: str) -> bool:
        self._require_pg_up()
        return self.server.database_exists(database)

    def pg_connlimit(self, role: str) -> int:
        self._require_pg_up()
        return self.server.connlimit(role)

    def pg_statement_timeout(self, role: str) -> int:
        self._require_pg_up()
        return self.server.statement_timeout(role)

    def pg_set_password(self, role: str, password: str) -> None:
        """ALTER ROLE ... PASSWORD — يخزّن verifier مُلبّداً كما يفعل PG
        الحقيقي (توليد .env من جديد — كارثة حذف .env)."""
        self._require_pg_up()
        if role not in self.server.roles:
            raise BackendError(f'role "{role}" غير موجود')
        self.server.roles[role]["password"] = _password_verifier(password)

    def pg_try_connect(self, role: str, password: str,
                       database: str) -> dict[str, Any]:
        self._require_pg_up()
        r = self.server.try_connect_to(role, password, database)
        return {"success": r.success, "error": r.error}

    def pg_try_query(self, role: str, password: str, database: str,
                     sql: str) -> dict[str, Any]:
        self._require_pg_up()
        r = self.server.try_query(role, password, database, sql)
        return {"success": r.success, "error": r.error}


class SimRedisBackend:
    def __init__(self, server: SimRedis) -> None:
        self.server = server

    def redis_set(self, index: int, key: str, value: str) -> None:
        self.server.client(index, self.server.password).set(key, value)

    def redis_get(self, index: int, key: str) -> str | None:
        return self.server.client(index, self.server.password).get(key)


# ─────────────────────────────────────────────────────────────────────────────
# التجميع — نفس شكل حقن backends.py الحقيقي
# ─────────────────────────────────────────────────────────────────────────────
def make_sim_backends(root: str) -> dict[str, Any]:
    """حزمة sim كاملة في مجلد جذر مؤقت (mktemp في harness/الاختبارات).

    المفاتيح pg/redis/gpg/docker/backup/cloud = بروتوكول backends الموحد؛
    المفاتيح pg_server/redis_server = الخوادم الخام لfixtures العزل
    (two_tenants_postgres / two_tenants_redis تتعامل معها مباشرة).

    الاستمرارية: كل استدعاء botctl عملية منفصلة، فتُحفظ حالة الخوادم
    المحاكاة في <root>/sim-state.json بعد كل أمر ناجح (persist_sim_state)
    وتُحمَّل تلقائياً هنا — بذلك تعمل سيناريوهات CLI متعددة الخطوات
    (new ثم deploy ثم doctor) كل واحدة في عملية مستقلة.
    """
    root = os.path.abspath(root)
    os.makedirs(root, exist_ok=True)
    pg_server = SimPostgres()
    redis_server = SimRedis(password="sim-platform-redis-pass")
    cloud = SimCloud()
    docker = SimDocker(root)
    backup = SimBackup(cloud)
    bundle: dict[str, Any] = {
        "pg": SimPgBackend(pg_server, docker),
        "pg_server": pg_server,
        "redis": SimRedisBackend(redis_server),
        "redis_server": redis_server,
        "gpg": SimGpg(root),
        "docker": docker,
        "backup": backup,
        "cloud": cloud,
        "kind": "sim",
        "root": root,
    }
    load_sim_state(bundle)
    return bundle


SIM_STATE_FILE = "sim-state.json"


def persist_sim_state(bundle: dict[str, Any]) -> None:
    """احفظ حالة الخوادم المحاكاة (يستدعيها commands بعد كل أمر ناجح)."""
    import json
    root = bundle["root"]
    docker: SimDocker = bundle["docker"]
    pg: SimPostgres = bundle["pg_server"]
    backup: SimBackup = bundle["backup"]
    cloud: SimCloud = bundle["cloud"]
    data = {
        "pg": {"roles": pg.roles, "databases": pg.databases},
        "docker": {
            "containers": docker.containers,
            "volumes": sorted(docker.volumes),
            "env_tenants": sorted(docker._env_paths),
            "overlays": {k: json.dumps(v, ensure_ascii=False)
                         for k, v in docker._overlays.items()},
            "platform_containers": docker.platform_containers,
        },
        "backup": {"backups": backup.backups, "mode": backup.mode,
                   "in_progress": sorted(backup.in_progress),
                   "disk_free_pct": backup.disk_free_pct},
        "cloud": {"files": cloud._files},
    }
    path = os.path.join(root, SIM_STATE_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_sim_state(bundle: dict[str, Any]) -> None:
    """حمّل حالة محفوظة إن وجدت (تُستدعى من make_sim_backends تلقائياً)."""
    import json
    root = bundle["root"]
    path = os.path.join(root, SIM_STATE_FILE)
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    pg: SimPostgres = bundle["pg_server"]
    pg.roles = {k: dict(v) for k, v in data.get("pg", {}).get("roles", {}).items()}
    pg.databases = {k: dict(v) for k, v in data.get("pg", {}).get("databases", {}).items()}
    pg.open_sessions = {r: 0 for r in pg.roles}
    docker: SimDocker = bundle["docker"]
    d = data.get("docker", {})
    docker.containers = {k: dict(v) for k, v in d.get("containers", {}).items()}
    docker.volumes = set(d.get("volumes", []))
    docker._overlays = {k: json.loads(v)
                        for k, v in d.get("overlays", {}).items()}
    # حاويات المنصة (حالة كوارث مثل توقيف fleet_postgres) — تُستعاد كما حُفظت
    saved_platform = d.get("platform_containers") or {}
    for name, state in docker.platform_containers.items():
        if name in saved_platform:
            state["running"] = bool(saved_platform[name].get("running", True))
    # إعادة بناء خريطة ملفات env من القرص (مصدر الحقيقة)
    docker._env_paths = {}
    for tenant_id in d.get("env_tenants", []):
        candidate = os.path.join(docker.root, tenant_id, ".env")
        if os.path.exists(candidate):
            docker._env_paths[tenant_id] = candidate
    backup: SimBackup = bundle["backup"]
    backup.backups = {k: [dict(b) for b in v]
                      for k, v in data.get("backup", {}).get("backups", {}).items()}
    saved_mode = data.get("backup", {}).get("mode")
    if saved_mode in ("ok", "disabled", "unverified"):
        backup.mode = saved_mode
    backup.in_progress = set(data.get("backup", {}).get("in_progress", []))
    try:
        backup.disk_free_pct = float(
            data.get("backup", {}).get("disk_free_pct", 100.0))
    except (TypeError, ValueError):
        backup.disk_free_pct = 100.0
    cloud: SimCloud = bundle["cloud"]
    cloud._files = {k: list(v)
                    for k, v in data.get("cloud", {}).get("files", {}).items()}
