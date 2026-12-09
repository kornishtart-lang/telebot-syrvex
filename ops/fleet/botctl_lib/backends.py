"""ops/fleet/botctl_lib/backends.py — طبقة التنفيذ الحقيقية (PHASE_7).

كل أثر جانبي خارجي (docker / psql داخل الحاوية / gpg / rclone / النسخ)
يمر من هنا فقط، بمهلات صريحة لكل أمر خارجي وتحقق من exit code + stderr
(لا افتراضات — PHASE_5/B.1). نفس بروتوكول sim.py حرفياً، فتتبدل الطبقتان
بلا أي تغيير في tenant.py/doctor.py/commands.py.

اختيار الطبقة: BOTCTL_SIM=1 → sim.make_sim_backends، وإلا هذه الطبقة —
وتحقق أن docker متاح (وإلا خطأ واضح؛ PHASE_5 كلها بلا سيرفر بالتصميم).

GPG حقيقي هنا وهنا (LocalGpg): زوج مفاتيح لكل زبون في tenants/<id>/keyring
(namط P2.4) — لذلك تستورده sim.py بدلاً من تكراره.

عقود PHASE_7 الموثقة هنا (تُستكمل على الصندوق الحقيقي):
    - backup_now يشغّل backup.sh بوضع FLEET_MODE (deployment-id لكل زبون) —
      ترقيع backup.sh نفسه مؤجَّل بوعي إلى PHASE_7 (موثق في launch-log §PHASE_5).
    - cloud_list_prefix عبر rclone lsf على المسار المعزول لكل زبون.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Any, ClassVar

PLATFORM_COMPOSE = "ops/fleet/templates/compose.platform.yml"
PLATFORM_PROJECT = "fleet"
PLATFORM_PG_CONTAINER = "fleet_postgres"
PLATFORM_REDIS_CONTAINER = "fleet_redis"
PLATFORM_BACKUP_CONTAINER = "fleet_backup"
DEFAULT_TIMEOUT = 120


class BackendError(Exception):
    """فشل أمر خارجي (docker/psql/gpg/rclone) برسالة أصلية واضحة."""


def _run(cmd: list[str], timeout: int = DEFAULT_TIMEOUT,
         data: bytes | None = None,
         env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """تشغيل موحّد: مهلة صريحة + التقاط المخرجات — لا shell strings أبداً."""
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        return subprocess.run(
            cmd, input=data, capture_output=True, env=env, timeout=timeout,
            check=False)
    except FileNotFoundError as exc:
        raise BackendError(f"الأداة غير مثبتة: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise BackendError(f"مهلة {timeout}s انتهت للأمر: {' '.join(cmd[:4])}…") from exc


def _checked(cmd: list[str], what: str, timeout: int = DEFAULT_TIMEOUT,
             data: bytes | None = None,
             env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    proc = _run(cmd, timeout=timeout, data=data, env_extra=env_extra)
    if proc.returncode != 0:
        raise BackendError(
            f"{what} فشل (exit {proc.returncode}): "
            f"{proc.stderr.decode(errors='replace')[-400:]}")
    return proc


# ─────────────────────────────────────────────────────────────────────────────
# LocalGpg — GPG حقيقي بمجلد منفصل لكل زبون (يستخدمه sim وreal معاً)
# ─────────────────────────────────────────────────────────────────────────────
class LocalGpg:
    def __init__(self, root: str) -> None:
        self.root = os.path.join(root, "keyrings")
        os.makedirs(self.root, exist_ok=True)
        self._key_ids: dict[str, str] = {}

    def _home(self, tenant_id: str) -> str:
        home = os.path.join(self.root, tenant_id)
        os.makedirs(home, exist_ok=True)
        os.chmod(home, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions — owner-only GPG keyring directory.
        return home

    def _run(self, home: str, args: list[str], data: bytes | None = None,
             timeout: int = 60) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["GNUPGHOME"] = home
        return subprocess.run(
            ["gpg", "--batch", "--yes", "--no-tty",
             "--pinentry-mode", "loopback"] + args,
            input=data, capture_output=True, env=env, timeout=timeout,
            check=False)

    def _kill_agent(self, home: str) -> None:
        """قتل gpg-agent الخاص بهذا home بعد العملية — لا تتراكم عشرات
        عمليات agent عبر مئات استدعاءات botctl المتتالية في harness/CI
        (نفاد الموارد = «No agent running» كما وُثق في PHASE_5). إعادة
        التشغيل تلقائية عند الحاجة التالية (كلفة ~50ms)."""
        env = dict(os.environ)
        env["GNUPGHOME"] = home
        try:
            subprocess.run(["gpg-connect-agent", "killagent", "/bye"],
                           capture_output=True, env=env, timeout=15,
                           check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _run_resilient(self, home: str, args: list[str],
                       data: bytes | None = None,
                       needs_stdout: bool = False) -> subprocess.CompletedProcess:
        """تشغيل gpg بمقاومة الفشل العابر الموثقة (PHASE_5): عند فشل
        مصافحة gpg-agent (تتابع سريع للعمليات) — قتل الـagent العالق
        + مهلة قصيرة + إعادة واحدة تحلها دائماً."""
        proc = self._run(home, args, data=data)
        failed = proc.returncode != 0 or (needs_stdout and not proc.stdout)
        if failed:
            self._kill_agent(home)
            time.sleep(0.3)
            proc = self._run(home, args, data=data)
        return proc

    def gen_key(self, tenant_id: str) -> str:
        """توليد مفتاح rsa2048 (sign+encr) عبر gpg --quick-generate-key."""
        home = self._home(tenant_id)
        uid = f"shopbot-tenant <{tenant_id}@fleet.local>"
        proc = self._run_resilient(home, [
            "--passphrase", "", "--quick-generate-key", uid,
            "rsa2048", "sign,encr", "never"])
        self._kill_agent(home)      # لا agent متبقٍ بعد التوليد
        if proc.returncode != 0:
            raise BackendError(
                f"gpg keygen فشل للزبون {tenant_id}: "
                f"{proc.stderr.decode(errors='replace')[-300:]}")
        key_id = self.fingerprint(tenant_id)[-16:].upper()
        self._key_ids[tenant_id] = key_id
        return key_id

    def fingerprint(self, tenant_id: str) -> str:
        home = self._home(tenant_id)
        proc = self._run(home, ["--list-keys", "--with-colons"])
        if proc.returncode != 0:
            return ""
        for line in proc.stdout.decode().splitlines():
            if line.startswith("fpr:"):
                return line.split(":")[9]
        return ""

    def key_id(self, tenant_id: str) -> str:
        return self._key_ids.get(
            tenant_id, self.fingerprint(tenant_id)[-16:].upper())

    def encrypt(self, tenant_id: str, data: bytes) -> bytes:
        home = self._home(tenant_id)
        fpr = self.fingerprint(tenant_id)
        if not fpr:
            raise BackendError(f"لا مفتاح للزبون {tenant_id}")
        proc = self._run_resilient(home, [
            "--trust-model", "always", "--recipient", fpr,
            "--armor", "--encrypt"], data=data, needs_stdout=True)
        self._kill_agent(home)
        if proc.returncode != 0:
            raise BackendError(
                f"gpg encrypt فشل: {proc.stderr.decode(errors='replace')[-300:]}")
        return proc.stdout

    def decrypt(self, tenant_id: str, blob: bytes) -> bytes:
        home = self._home(tenant_id)
        proc = self._run_resilient(home, ["--decrypt"], data=blob,
                                   needs_stdout=True)
        self._kill_agent(home)
        if proc.returncode != 0:
            raise BackendError(
                "gpg decrypt فشل — المفتاح الخاص لا يفك هذه البيانات "
                f"(زبون {tenant_id}): {proc.stderr.decode(errors='replace')[-200:]}")
        return proc.stdout

    def export_public(self, tenant_id: str) -> str:
        home = self._home(tenant_id)
        fpr = self.fingerprint(tenant_id)
        proc = self._run_resilient(home, ["--armor", "--export", fpr],
                                   needs_stdout=True)
        self._kill_agent(home)
        if proc.returncode != 0 or not proc.stdout:
            raise BackendError(f"gpg export فشل للزبون {tenant_id}")
        return proc.stdout.decode()

    def export_secret_protected(self, tenant_id: str, passphrase: str) -> str:
        """تصدير المفتاح السري محمياً بعبارة (نمط الخزينة P2.4 — الطباعة الأخيرة).

        مقاومة الفشل العابر كالعادة: مصافحة gpg-agent تحت تتابع سريع قد
        تتعثر — إعادة واحدة بعد قتل الـagent تحلها (نمط PHASE_5 الموثق).

        [PHASE_7 pre-flight] صيغة ‎--passphrase=<قيمة>‎ لا الشكل المنفصل:
        token_urlsafe قد يبدأ بشرطة «-» فيبتلعه gpg كعلم (اكتشف في جولة
        harness كاملة: «gpg: invalid option "-8izZ…"») — علة عشوائية كامنة
        كانت ستفسد التصدير الأخير للتدمير على الصندوق الحقيقي أيضاً.
        """
        home = self._home(tenant_id)
        fpr = self.fingerprint(tenant_id)
        proc = self._run_resilient(home, [
            f"--passphrase={passphrase}",
            "--armor", "--export-secret-keys", fpr], needs_stdout=True)
        self._kill_agent(home)
        if proc.returncode != 0 or not proc.stdout:
            tail = proc.stderr.decode(errors="replace")[-300:]
            raise BackendError(
                f"gpg vault export فشل للزبون {tenant_id}: {tail}")
        return proc.stdout.decode()

    def delete_keyring(self, tenant_id: str) -> None:
        import shutil
        home = os.path.join(self.root, tenant_id)
        self._kill_agent(home)     # حرّر العملية قبل حذف الدليل
        shutil.rmtree(home, ignore_errors=True)
        self._key_ids.pop(tenant_id, None)


# ─────────────────────────────────────────────────────────────────────────────
# RealBackends — docker exec/psql/gpg/rclone على صندوق الأسطول
# ─────────────────────────────────────────────────────────────────────────────
class RealBackends:
    """تنفيذ حقيقي عبر docker compose (المنصة) + docker exec (psql/backup).

    المتطلب قبل الإنشاء: docker daemon يعمل والمنصة مرفوعة (compose.platform.yml).
    tenant.py يستدعي فقط دوال البروتوكول — لا يمرّ docker مباشرة أبداً (R12).
    """

    def __init__(self, repo_root: str) -> None:
        self.repo_root = os.path.abspath(repo_root)
        self.tenants_dir = os.path.join(self.repo_root, "tenants")
        os.makedirs(self.tenants_dir, exist_ok=True)
        self.gpg = LocalGpg(self.tenants_dir)
        if not self._docker_available():
            raise BackendError(
                "docker daemon غير متاح — الطبقة الحقيقية تعمل على صندوق "
                "الأسطول (PHASE_7)؛ للمحاكاة: BOTCTL_SIM=1")

    # ── أساسيات docker ───────────────────────────────────────────────────────
    @staticmethod
    def _docker_available() -> bool:
        try:
            proc = _run(["docker", "info"], timeout=15)
            return proc.returncode == 0
        except BackendError:
            return False

    def _docker_checked(self, args: list[str], what: str,
                        timeout: int = DEFAULT_TIMEOUT) -> str:
        proc = _checked(["docker"] + args, what, timeout=timeout)
        return proc.stdout.decode(errors="replace")

    # ── PostgreSQL (عبر psql داخل حاوية المنصة) ─────────────────────────────
    def _psql(self, sql: str, what: str, timeout: int = 60) -> str:
        proc = _checked(
            ["docker", "exec", "-i", PLATFORM_PG_CONTAINER,
             "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1"],
            what, timeout=timeout, data=sql.encode())
        return proc.stdout.decode(errors="replace")

    def pg_provision(self, sql_text: str) -> None:
        self._psql(sql_text, "pg_provision")

    def pg_deprovision(self, database: str, role: str) -> None:
        self._psql(
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE datname = '{database}';\n"
            f"DROP DATABASE IF EXISTS {database};\n"
            f"DROP ROLE IF EXISTS {role};\n",
            "pg_deprovision")

    def pg_role_exists(self, role: str) -> bool:
        out = self._psql(f"SELECT 1 FROM pg_roles WHERE rolname='{role}';",
                         "pg_role_exists")
        return "1" in out

    def pg_database_exists(self, database: str) -> bool:
        out = self._psql(
            f"SELECT 1 FROM pg_database WHERE datname='{database}';",
            "pg_database_exists")
        return "1" in out

    def pg_connlimit(self, role: str) -> int:
        out = self._psql(
            f"SELECT rolconnlimit FROM pg_roles WHERE rolname='{role}';",
            "pg_connlimit")
        m = re.search(r"(-?\d+)", out)
        return int(m.group(1)) if m else -1

    def pg_statement_timeout(self, role: str) -> int:
        out = self._psql(
            f"SELECT unnest(setconfig) FROM pg_db_role_setting s "
            f"JOIN pg_roles r ON r.oid = s.setrole "
            f"WHERE r.rolname='{role}' AND unnest LIKE 'statement_timeout%';",
            "pg_statement_timeout")
        m = re.search(r"statement_timeout=(\d+)", out)
        return int(m.group(1)) if m else 0

    def pg_set_password(self, role: str, password: str) -> None:
        """ALTER ROLE ... PASSWORD — إعادة توليد .env (كارثة PHASE_6/B.2):
        كلمة السر الجديدة تُحدَّث في role نفسه كي يبقى الاتصال صحيحاً."""
        if not re.fullmatch(r"[A-Za-z0-9_-]+", password):
            raise BackendError(
                f"كلمة سر غير صالحة لـALTER ROLE (رموز ممنوعة): {role}")
        self._psql(
            f"ALTER ROLE {role} LOGIN PASSWORD '{password}';",
            "pg_set_password")

    def pg_try_connect(self, role: str, password: str,
                       database: str) -> dict[str, Any]:
        """محاولة اتصال حقيقية كـrole الزبون (فحص عزل doctor)."""
        proc = _run(
            ["docker", "exec", "-e", f"PGPASSWORD={password}",
             PLATFORM_PG_CONTAINER, "psql", "-h", "127.0.0.1", "-U", role,
             "-d", database, "-c", "SELECT 1;"],
            timeout=30)
        ok = proc.returncode == 0
        return {"success": ok,
                "error": "" if ok else proc.stderr.decode(errors="replace")}

    def pg_try_query(self, role: str, password: str, database: str,
                     sql: str) -> dict[str, Any]:
        proc = _run(
            ["docker", "exec", "-e", f"PGPASSWORD={password}",
             PLATFORM_PG_CONTAINER, "psql", "-h", "127.0.0.1", "-U", role,
             "-d", database, "-c", sql],
            timeout=30)
        ok = proc.returncode == 0
        return {"success": ok,
                "error": "" if ok else proc.stderr.decode(errors="replace")}

    # ── Redis (عبر redis-cli داخل حاوية المنصة — لفحوص العزل) ────────────────
    def redis_set(self, index: int, key: str, value: str) -> None:
        pw = os.environ.get("REDIS_PASSWORD", "")
        args = ["docker", "exec", PLATFORM_REDIS_CONTAINER, "redis-cli"]
        if pw:
            args += ["-a", pw]
        args += ["-n", str(index), "SET", key, value]
        _checked(args, "redis_set", timeout=30)

    def redis_get(self, index: int, key: str) -> str | None:
        pw = os.environ.get("REDIS_PASSWORD", "")
        args = ["docker", "exec", PLATFORM_REDIS_CONTAINER, "redis-cli"]
        if pw:
            args += ["-a", pw]
        args += ["-n", str(index), "GET", key]
        proc = _run(args, timeout=30)
        if proc.returncode != 0:
            raise BackendError(
                f"redis_get فشل: {proc.stderr.decode(errors='replace')[-200:]}")
        out = proc.stdout.decode(errors="replace").strip()
        return None if out in ("", '(nil)') else out

    # ── GPG (LocalGpg حقيقي) ─────────────────────────────────────────────────
    def gpg_gen_key(self, tenant_id: str) -> str:
        return self.gpg.gen_key(tenant_id)

    def gpg_fingerprint(self, tenant_id: str) -> str:
        return self.gpg.fingerprint(tenant_id)

    def gpg_key_id(self, tenant_id: str) -> str:
        return self.gpg.key_id(tenant_id)

    def gpg_delete_keyring(self, tenant_id: str) -> None:
        self.gpg.delete_keyring(tenant_id)

    def gpg_export_public(self, tenant_id: str) -> str:
        return self.gpg.export_public(tenant_id)

    def gpg_export_secret_protected(self, tenant_id: str,
                                    passphrase: str) -> str:
        return self.gpg.export_secret_protected(tenant_id, passphrase)

    # ── ملفات env ────────────────────────────────────────────────────────────
    def _tenant_dir(self, tenant_id: str) -> str:
        d = os.path.join(self.tenants_dir, tenant_id)
        os.makedirs(d, exist_ok=True)
        return d

    def write_env(self, tenant_id: str, content: str) -> str:
        path = os.path.join(self._tenant_dir(tenant_id), ".env")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(path, 0o600)
        return path

    def read_env(self, tenant_id: str) -> str:
        path = os.path.join(self._tenant_dir(tenant_id), ".env")
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()

    def env_path(self, tenant_id: str) -> str:
        return os.path.join(self._tenant_dir(tenant_id), ".env")

    def env_file_exists(self, tenant_id: str) -> bool:
        return os.path.exists(self.env_path(tenant_id))

    def remove_env(self, tenant_id: str) -> None:
        path = self.env_path(tenant_id)
        if os.path.exists(path):
            os.unlink(path)

    # ── compose (المنصة + overlay الزبون) ────────────────────────────────────
    def _compose_files(self, tenant_id: str) -> list[str]:
        return ["-f", os.path.join(self.repo_root, PLATFORM_COMPOSE),
                "-f", os.path.join(self._tenant_dir(tenant_id),
                                   "docker-compose.overlay.yml")]

    def compose_up(self, tenant_id: str, version: str,
                   overlay_text: str) -> None:
        overlay_path = os.path.join(self._tenant_dir(tenant_id),
                                    "docker-compose.overlay.yml")
        with open(overlay_path, "w", encoding="utf-8") as fh:
            fh.write(overlay_text)
        os.chmod(overlay_path, 0o600)
        self._docker_checked(
            ["compose", "-p", PLATFORM_PROJECT] + self._compose_files(tenant_id)
            + ["up", "-d", "--no-deps", f"bot_{tenant_id}"],
            f"compose_up {tenant_id}")

    def compose_stop(self, tenant_id: str) -> None:
        self._docker_checked(
            ["compose", "-p", PLATFORM_PROJECT] + self._compose_files(tenant_id)
            + ["stop", f"bot_{tenant_id}"],
            f"compose_stop {tenant_id}")

    def compose_start(self, tenant_id: str) -> None:
        self._docker_checked(
            ["compose", "-p", PLATFORM_PROJECT] + self._compose_files(tenant_id)
            + ["start", f"bot_{tenant_id}"],
            f"compose_start {tenant_id}")

    def compose_down(self, tenant_id: str) -> None:
        self._docker_checked(
            ["compose", "-p", PLATFORM_PROJECT] + self._compose_files(tenant_id)
            + ["rm", "-sf", f"bot_{tenant_id}"],
            f"compose_down {tenant_id}")

    def container_exists(self, name: str) -> bool:
        proc = _run(["docker", "inspect", name], timeout=30)
        return proc.returncode == 0

    def container_running(self, name: str) -> bool:
        try:
            out = self._docker_checked(
                ["inspect", "-f", "{{.State.Running}}", name],
                f"inspect {name}", timeout=30)
            return out.strip() == "true"
        except BackendError:
            return False

    def container_limits(self, name: str) -> dict[str, Any]:
        out = self._docker_checked(
            ["inspect", "-f",
             ("{{json .HostConfig.Memory}},{{json .HostConfig.NanoCpus}},"
             "{{json .HostConfig.PidsLimit}}"), name],
            f"inspect limits {name}", timeout=30)
        try:
            mem, nano_cpus, pids = out.strip().split(",")
            return {
                "memory": f"{int(mem) // (1024 * 1024)}M",
                "cpus": str(int(nano_cpus) / 1e9) if nano_cpus != "null" else "",
                "pids": int(pids) if pids not in ("null", "-1") else 0,
            }
        except (ValueError, TypeError):
            return {}

    def container_image(self, name: str) -> str:
        try:
            return self._docker_checked(
                ["inspect", "-f", "{{.Config.Image}}", name],
                f"inspect image {name}", timeout=30).strip()
        except BackendError:
            return ""

    def volume_exists(self, tenant_id: str) -> bool:
        out = self._docker_checked(
            ["volume", "ls", "-q"], "volume ls", timeout=60)
        return f"fleet_tenant_{tenant_id}_data" in out.split()

    # ── النسخ الاحتياطي (عبر حاوية fleet_backup — عقد PHASE_7) ───────────────
    # in_progress: عقد PHASE_7 — كشف النسخ الجارية على الصندوق الحقيقي
    # (قفل مستوى الملف من backup.sh)؛ الطبقة المحاكاة تحافظ عليه عبر
    # sim-state. الفارغ يعني «لا نسخة جارية» وهو الافتراض الآمن.
    in_progress: ClassVar[set[str]] = set()

    def backup_now(self, tenant_id: str, tier: str = "manual",
                   cloud_path: str = "") -> dict[str, Any]:
        # cloud_path يستهلكه backup.sh نفسه في الوضع السحابي — يُمرّر للعقد
        # فقط؛ النسخة ترفع لمسار الزبون المعزول داخل الحاوية.
        proc = _run(
            ["docker", "exec", PLATFORM_BACKUP_CONTAINER,
             "/ops/backup/backup.sh", "--deployment", tenant_id,
             "--tier", tier],
            timeout=600)
        ok = proc.returncode == 0
        return {"success": ok, "output": proc.stdout.decode(errors="replace")[-400:],
                "error": "" if ok else proc.stderr.decode(errors="replace")[-400:]}

    def backup_final_verified(self, tenant_id: str) -> bool:
        proc = _run(
            ["docker", "exec", PLATFORM_BACKUP_CONTAINER,
             "/ops/backup/backup.sh", "--verify-last", "--deployment", tenant_id],
            timeout=300)
        return proc.returncode == 0 and b"VERIFIED" in proc.stdout

    def verify_backup(self, tenant_id: str, backup_id: str) -> bool:
        proc = _run(
            ["docker", "exec", PLATFORM_BACKUP_CONTAINER,
             "/ops/backup/backup.sh", "--verify", backup_id,
             "--deployment", tenant_id],
            timeout=300)
        return proc.returncode == 0

    def restore_backup(self, tenant_id: str, backup_id: str) -> bool:
        proc = _run(
            ["docker", "exec", PLATFORM_BACKUP_CONTAINER,
             "/ops/backup/restore_guarded.sh", "--deployment", tenant_id,
             "--backup", backup_id],
            timeout=1800)
        return proc.returncode == 0

    def post_restore_verify(self, tenant_id: str) -> bool:
        proc = _run(
            ["docker", "exec", PLATFORM_BACKUP_CONTAINER,
             "/ops/backup/restore_drill.sh", "--deployment", tenant_id,
             "--post-restore-verify"],
            timeout=900)
        return proc.returncode == 0

    # ── السحابة المركزية (rclone) ────────────────────────────────────────────
    def cloud_list_prefix(self, prefix: str) -> list[str]:
        proc = _run(["rclone", "lsf", prefix], timeout=120)
        if proc.returncode != 0:
            raise BackendError(
                f"rclone lsf فشل: {proc.stderr.decode(errors='replace')[-300:]}")
        return [line for line in
                proc.stdout.decode(errors="replace").splitlines() if line]


# ─────────────────────────────────────────────────────────────────────────────
# المصنع — sim أم real (يقرأه commands.py)
# ─────────────────────────────────────────────────────────────────────────────
def make_backends(sim: bool, root: str, repo_root: str = ".") -> dict[str, Any]:
    """حزمة backends موحّدة الشكل: dict بمفاتيح البروتوكول + kind."""
    if sim:
        from . import sim as sim_mod
        return sim_mod.make_sim_backends(root)
    real = RealBackends(repo_root)
    return {
        "pg": real, "redis": real, "gpg": real, "docker": real,
        "backup": real, "cloud": real, "kind": "real",
    }
