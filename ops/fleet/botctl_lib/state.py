"""ops/fleet/botctl_lib/state.py — fleet.yml: مصدر الحقيقة الواحد للأسطول.

fleet.yml يحمل معرفات الزبائن وحالاتهم وحدودهم — لا أسرار (R4). الأسرار
تُولَّد بالبناء لكل زبون (زوج GPG + قيم .env) وتحفظ في:
    tenants/<id>/.env        (chmod 600 — gitignored)
    tenants/<id>/keyring/    (gpg homedir — gitignored)

State machine:
    pending → active → suspended → destroyed
                ↑         |
                └─ resume ┘

States:
    pending   : تم الإنشاء، لم يُنشَر بعد (لا حاوية؛ .env أولي فقط)
    active    : حاوية تعمل، .env موجود، آخر نسخة محققة
    suspended : حاوية متوقفة، البيانات والنسخ باقية (انتهاء اشتراك)
    destroyed : كل شيء محذوف بعد نسخة نهائية محققة + تصدير خزينة؛
                الـ entry يُزال من fleet.yml ويُحفظ سجله في fleet-history.yml

API: load(path) · State(path=...) · add_tenant · set_state · get_tenant ·
     list_tenants · remove_tenant · history_contains · save · validate · audit

YAML: PyYAML إن توفر، وإلا parser/serializer يدوي مدمج (ADR-0014) يقرأ
ويكتب نفس المجموعة الفرعية المستخدمة (dicts متداخلة + قوائم من dicts +
scalars مقتبسة/عادية) — بما في ذلك مخرجات PyYAML نفسها (round-trip
متكافئ بين الوضعين، يثبته test_fleet_state).

الكتابة: tmp + fsync + os.replace (لا fleet.yml نصف مكتوب أبداً) وقبل كل
كتابة نسخة fleet.yml.bak (+ نسخة مؤرخة fleet.yml.<timestamp>.bak). mode 600
لأن الملف يحمل box_secret (لا يُطبع أبداً — R4).

فساد fleet.yml: load() يجرّب الملف الأصلي؛ عند فشل التحليل/البنية يُشفى
من .bak إن وُجد وكان سليماً (مع سطر تدقيق)، وإلا يُرفع الخطأ الأصلي.
"""
from __future__ import annotations

import dataclasses
import os
import re
import secrets
import sys
import tempfile
from datetime import UTC, datetime
from typing import Any

# ─────────────────────────────────────────────────────────────────────────────
# YAML: توفر PyYAML أو الparser اليدوي (ADR-0014 stdlib-only)
# ─────────────────────────────────────────────────────────────────────────────
try:  # pragma: no cover - البيئة هي التي تحدد الفرع
    import yaml as _pyyaml  # type: ignore
except ImportError:  # pragma: no cover
    _pyyaml = None


FLEET_SCHEMA_VERSION = 1
REDIS_DB_COUNT = 16          # الافتراضي redis: 16 فهرس (0-15) لكل صندوق

VALID_STATES = ("pending", "active", "suspended", "destroyed")

# انتقالات مسموحة؛ الself-loops لـ pending/active/suspended مقصودة (إعادة
# نشر/إعادة تعليق idempotent)، وpending→suspended وpending→destroyed مرفوضان
# صراحة (معيار القبول A#3 + test_fleet_state.test_invalid_state_transition).
VALID_TRANSITIONS: dict[str, set] = {
    "pending": {"active", "pending"},
    "active": {"suspended", "destroyed", "active"},
    "suspended": {"active", "destroyed", "suspended"},
    "destroyed": set(),
}

# خطط الزبائن — الحدود (Session C + test_fleet_resource_limits)
PLANS: dict[str, dict[str, Any]] = {
    "basic": {
        "memory": "384M", "cpus": "0.3", "pids": 80,
        "pg_connection_limit": 10, "pg_statement_timeout": 30000,
    },
    "pro": {
        "memory": "768M", "cpus": "0.6", "pids": 160,
        "pg_connection_limit": 20, "pg_statement_timeout": 30000,
    },
}

DEFAULT_BACKUP_SCHEDULE = {
    "hourly": "45 * * * *",
    "daily": "0 3 * * *",
    "drill_monthly": "0 4 1 * *",
}

PLATFORM_DEFAULTS: dict[str, str] = {
    "postgres_image": "postgres:15.19-alpine",
    "redis_image": "redis:7.2-alpine",
    "backup_image": "shopbot/backup:4.0.0",
    "central_minio_endpoint": "https://minio.example.com:9000",
    "central_minio_bucket": "shopbot-central",
}


# ─────────────────────────────────────────────────────────────────────────────
# الأخطاء — تُلتقط في commands.py وتُخرج برموز الخروج الموثقة
# ─────────────────────────────────────────────────────────────────────────────
class FleetError(Exception):
    """أساس أخطاء طبقة الأسطول."""


class FleetValidationError(FleetError):
    """بنية fleet.yml غير صالحة (معرفات/حدود/حالات)."""


class InvalidTransition(FleetValidationError):
    """انتقال حالة غير صالح في آلة الحالات."""


class DuplicateTenant(FleetValidationError):
    """معرف زبون مكرر."""


class FleetFileMissing(FleetError):
    """fleet.yml غير موجود."""


class CorruptedFleetFile(FleetError):
    """fleet.yml فاسد ولا نسخة .bak سليمة لشفائه — رفض تحميل صريح
    (كارثة PHASE_6/B.2: مسار التعافي الموثق هو .bak عبر load_from_backup)."""

# أخطاء التحليل الموحدة: mini-YAML يرفع ValueError وPyYAML يرفع YAMLError —
# كلها تعني "fleet.yml فاسد" وتستحق محاولة الشفاء من .bak.
_PARSE_ERRORS: tuple[type[Exception], ...] = (
    (ValueError, FleetValidationError, _pyyaml.YAMLError) if _pyyaml is not None
    else (ValueError, FleetValidationError))


# ─────────────────────────────────────────────────────────────────────────────
# Mini YAML — يُستخدم فقط عند غياب PyYAML؛ يقرأ أيضاً مخرجات PyYAML
# ─────────────────────────────────────────────────────────────────────────────
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")
_KEY_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:(\s|$)")


def _strip_inline_comment(raw: str) -> str:
    """قص تعليق نهاية السطر ' # ...' مع احترام الاقتباس."""
    s = raw.strip()
    if not s:
        return ""
    if s[0] in ("'", '"'):
        quote, i = s[0], 1
        while i < len(s):
            if s[i] == quote:
                if i + 1 < len(s) and s[i + 1] == quote:   # '' escape
                    i += 2
                    continue
                break
            i += 1
        if i >= len(s):            # اقتباس غير مغلق — خذ السطر كما هو
            return s
        return s[:i + 1]           # القيمة المقتبسة فقط؛ ما بعدها تعليق
    idx = s.find(" #")
    return s[:idx].rstrip() if idx >= 0 else s


def _convert_scalar(s: str) -> Any:
    if s == "":
        return None
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        inner = s[1:-1]
        return inner.replace("''", "'") if s[0] == "'" else inner
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    if s == "[]":
        return []
    if s == "{}":
        return {}
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s):
        return float(s)
    return s


def _normalize_lines(text: str) -> list[tuple[int, str]]:
    """حوّل النص إلى أسطر منطقية (indent, content) مع فصل بادئات '- '.

    '- key: value' عند عمق i تصبح علامة (i, '-') + سطر مفتاح (i+2, ...) —
    فيصبح المحلّل موحّداً: علامات قوائم + أسطر 'key: value' فقط.
    """
    out: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        content = stripped
        while content.startswith("- "):
            out.append((indent, "-"))
            indent += 2
            content = content[2:].strip()
        if content == "-":
            out.append((indent, "-"))
        elif content:
            out.append((indent, content))
    return out


def _mini_load(text: str) -> dict[str, Any]:
    """محلّل المجموعة الفرعية: dicts متداخلة + قوائم dicts/scalars.

    قيود موثقة: عناصر قوائم غير مقتبسة تحتوي ': ' غير مدعومة (لا تظهر في
    بنية fleet.yml/fleet-history.yml إطلاقاً؛ المولّد يقتبسها دائماً).
    """
    lines = _normalize_lines(text)
    pos = 0

    def parse_block(min_indent: int) -> Any:
        nonlocal pos
        if pos >= len(lines):
            return {}
        base, content = lines[pos]
        if base < min_indent:
            return {}
        if content == "-":
            items: list[Any] = []
            while pos < len(lines) and lines[pos][0] == base and lines[pos][1] == "-":
                pos += 1                                   # استهلاك العلامة
                if pos < len(lines) and lines[pos][0] > base:
                    items.append(parse_block(base + 1))
                else:
                    items.append(None)                     # عنصر فارغ "-"
            return items
        if not _KEY_LINE_RE.match(content):
            pos += 1
            return _convert_scalar(_strip_inline_comment(content))
        return parse_mapping(base)

    def parse_mapping(base: int) -> dict[str, Any]:
        nonlocal pos
        result: dict[str, Any] = {}
        while (pos < len(lines) and lines[pos][0] == base
               and lines[pos][1] != "-"):
            line = lines[pos][1]
            head, _sep, rest = line.partition(":")
            key = head.strip()
            if len(key) >= 2 and key[0] == key[-1] and key[0] in ("'", '"'):
                key = key[1:-1]
            rest = rest.strip()
            pos += 1
            if rest:
                result[key] = _convert_scalar(_strip_inline_comment(rest))
                continue
            if pos < len(lines):
                nxt_indent, nxt_content = lines[pos]
                if nxt_content == "-" and nxt_indent >= base:
                    # قائمة بنفس عمق المفتاح (أسلوب PyYAML) أو أعمق (أسلوبنا)
                    result[key] = parse_list_at(nxt_indent)
                elif nxt_indent > base:
                    result[key] = parse_block(base + 1)
                else:
                    result[key] = None
            else:
                result[key] = None
        return result

    def parse_list_at(base: int) -> list[Any]:
        nonlocal pos
        items: list[Any] = []
        while pos < len(lines) and lines[pos][0] == base and lines[pos][1] == "-":
            pos += 1
            if pos < len(lines) and lines[pos][0] > base:
                items.append(parse_block(base + 1))
            else:
                items.append(None)
        return items

    value = parse_block(0)
    if pos != len(lines):
        raise FleetValidationError(
            f"mini-yaml: أسطر زائدة غير قابلة للتحليل عند السطر {pos + 1}")
    return value if isinstance(value, dict) else {}


_QUOTE_RE = re.compile(r"[\*\&\!\[\]\{\},\#\"\']|:\s|\s#|:\s*$|^\s|\s$")
_AMBIGUOUS_RE = re.compile(r"^(?:-?\d+|-?\d+\.\d+|true|false|yes|no|on|off|null|~)$", re.IGNORECASE)


def _dump_scalar(v: Any) -> str:
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if s == "":
        return "''"
    if _QUOTE_RE.search(s) or _AMBIGUOUS_RE.match(s):
        return "'" + s.replace("'", "''") + "'"
    return s


def _dump_block(data: dict[str, Any], indent: int, out: list[str]) -> None:
    pad = " " * indent
    for key, value in data.items():
        if isinstance(value, dict) and value:
            out.append(f"{pad}{key}:")
            _dump_block(value, indent + 2, out)
        elif isinstance(value, list) and value:
            out.append(f"{pad}{key}:")
            for item in value:
                if isinstance(item, dict) and item:
                    sub: list[str] = []
                    _dump_block(item, indent + 4, sub)
                    out.append(f"{pad}  - {sub[0].lstrip()}")
                    out.extend(sub[1:])
                else:
                    out.append(f"{pad}  - {_dump_scalar(item)}")
        elif isinstance(value, dict):
            out.append(f"{pad}{key}: {{}}")
        elif isinstance(value, list):
            out.append(f"{pad}{key}: []")
        else:
            out.append(f"{pad}{key}: {_dump_scalar(value)}")


def _yaml_load_any(text: str) -> dict[str, Any]:
    if _pyyaml is not None:
        data = _pyyaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    return _mini_load(text)


def _yaml_dump_any(data: dict[str, Any]) -> str:
    if _pyyaml is not None:
        return _pyyaml.safe_dump(
            data, default_flow_style=False, sort_keys=False,
            allow_unicode=True, width=100,
        )
    out: list[str] = []
    _dump_block(data, 0, out)
    return "\n".join(out) + "\n"


# ─────────────────────────────────────────────────────────────────────────────
# نماذج البيانات
# ─────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass
class Limits:
    memory: str = "384M"
    cpus: str = "0.3"
    pids: int = 80
    pg_connection_limit: int = 10
    pg_statement_timeout: int = 30000

    @classmethod
    def from_plan(cls, plan: str) -> Limits:
        base = PLANS[plan]
        return cls(
            memory=str(base["memory"]), cpus=str(base["cpus"]),
            pids=int(base["pids"]),
            pg_connection_limit=int(base["pg_connection_limit"]),
            pg_statement_timeout=int(base["pg_statement_timeout"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory": self.memory, "cpus": str(self.cpus), "pids": self.pids,
            "pg_connection_limit": self.pg_connection_limit,
            "pg_statement_timeout": self.pg_statement_timeout,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Limits:
        return cls(
            memory=str(d.get("memory", "384M")), cpus=str(d.get("cpus", "0.3")),
            pids=int(d.get("pids", 80)),
            pg_connection_limit=int(d.get("pg_connection_limit", 10)),
            pg_statement_timeout=int(d.get("pg_statement_timeout", 30000)),
        )


@dataclasses.dataclass
class BackupSchedule:
    hourly: str = DEFAULT_BACKUP_SCHEDULE["hourly"]
    daily: str = DEFAULT_BACKUP_SCHEDULE["daily"]
    drill_monthly: str = DEFAULT_BACKUP_SCHEDULE["drill_monthly"]

    def to_dict(self) -> dict[str, Any]:
        return {"hourly": self.hourly, "daily": self.daily,
                "drill_monthly": self.drill_monthly}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BackupSchedule:
        return cls(
            hourly=str(d.get("hourly", DEFAULT_BACKUP_SCHEDULE["hourly"])),
            daily=str(d.get("daily", DEFAULT_BACKUP_SCHEDULE["daily"])),
            drill_monthly=str(d.get("drill_monthly", DEFAULT_BACKUP_SCHEDULE["drill_monthly"])),
        )


@dataclasses.dataclass
class Tenant:
    id: str = ""
    state: str = "pending"
    plan: str = "basic"
    pg_database: str = ""
    pg_role: str = ""
    redis_db_index: int | None = None
    gpg_key_id: str = ""
    cloud_path: str = ""
    vault_path: str = ""
    created_at: str = ""
    last_backup_at: str = ""
    last_drill_at: str = ""
    suspended_until: str | None = None
    customer_label: str = ""
    limits: Limits = dataclasses.field(default_factory=lambda: Limits.from_plan("basic"))
    backup_schedule: BackupSchedule = dataclasses.field(default_factory=BackupSchedule)

    # [PHASE_7] منفذ الصحة على المضيف: 8080 + فهرس Redis للزبون (trial-01
    # → 8080، التالي 8081، …). داخل الحاوية يستمع البوت دائماً على 8080 —
    # لا تغيير في منطق التطبيق إطلاقاً؛ التمييز في نشر منفذ المضيف فقط
    # (overlay)، ومن هنا يقرؤه status وprometheus وbotctl doctor.
    @property
    def health_port(self) -> int:
        return 8080 + (self.redis_db_index or 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "state": self.state, "plan": self.plan,
            "pg_database": self.pg_database, "pg_role": self.pg_role,
            "redis_db_index": self.redis_db_index,
            "gpg_key_id": self.gpg_key_id,
            "cloud_path": self.cloud_path, "vault_path": self.vault_path,
            "created_at": self.created_at, "last_backup_at": self.last_backup_at,
            "last_drill_at": self.last_drill_at,
            "suspended_until": self.suspended_until,
            "customer_label": self.customer_label,
            "limits": self.limits.to_dict(),
            "backup_schedule": self.backup_schedule.to_dict(),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Tenant:
        return cls(
            id=str(d.get("id", "")),
            state=str(d.get("state", "pending")),
            plan=str(d.get("plan", "basic")),
            pg_database=str(d.get("pg_database", "")),
            pg_role=str(d.get("pg_role", "")),
            redis_db_index=d.get("redis_db_index"),
            gpg_key_id=str(d.get("gpg_key_id", "")),
            cloud_path=str(d.get("cloud_path", "")),
            vault_path=str(d.get("vault_path", "")),
            created_at=str(d.get("created_at", "")),
            last_backup_at=str(d.get("last_backup_at", "")),
            last_drill_at=str(d.get("last_drill_at", "")),
            suspended_until=d.get("suspended_until"),
            customer_label=str(d.get("customer_label", "")),
            limits=Limits.from_dict(d.get("limits", {}) or {}),
            backup_schedule=BackupSchedule.from_dict(d.get("backup_schedule", {}) or {}),
        )


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ─────────────────────────────────────────────────────────────────────────────
# State — حالة الأسطول الكاملة
# ─────────────────────────────────────────────────────────────────────────────
class State:
    """حالة الأسطول كما في fleet.yml (+ التاريخ في fleet-history.yml).

    backends تُحقن من الخارج (dict): commands.py يحقن الحقيقي (docker/psql/
    gpg/النسخ)، وconftest/harness يحقنان sim.py — state.py نفسه لا يعرف
    شيئاً عن طريقة التنفيذ.
    """

    def __init__(self, path: str | None = None):
        self.path = os.path.abspath(path) if path else None
        self.fleet_version = FLEET_SCHEMA_VERSION
        self.box_id = "fleet-box-01"
        self.box_secret = ""          # يُولَّد عند إنشاء الصندوق — لا يُطبع أبداً
        self.platform: dict[str, str] = dict(PLATFORM_DEFAULTS)
        self.tenants: list[Tenant] = []
        self.history: list[dict[str, Any]] = []
        self.backends: dict[str, Any] = {}
        self.dry_run = False
        self.audit_path: str | None = None
        self._history_dirty = False
        if self.path:
            self.audit_path = os.path.join(
                os.path.dirname(self.path), "docs", "incidents", "fleet-audit.log")

    # ── البحث/الإدراج ────────────────────────────────────────────────────────
    def get_tenant(self, tenant_id: str) -> Tenant | None:
        for t in self.tenants:
            if t.id == tenant_id:
                return t
        return None

    def list_tenants(self) -> list[Tenant]:
        return list(self.tenants)

    def add_tenant(self, tenant_id: str, plan: str = "basic") -> Tenant:
        if self.get_tenant(tenant_id) is not None:
            raise DuplicateTenant(f"معرف زبون موجود مسبقاً: {tenant_id}")
        if plan not in PLANS:
            raise FleetValidationError(f"خطة غير معروفة: {plan} (المتاح: basic|pro)")
        t = Tenant(
            id=tenant_id, state="pending", plan=plan,
            limits=Limits.from_plan(plan), backup_schedule=BackupSchedule(),
            created_at=now_iso(), customer_label=tenant_id,
        )
        self.tenants.append(t)
        return t

    # ── آلة الحالات ──────────────────────────────────────────────────────────
    def set_state(self, tenant_id: str, new_state: str) -> None:
        t = self.get_tenant(tenant_id)
        if t is None:
            raise FleetValidationError(f"زبون غير معروف: {tenant_id}")
        if new_state not in VALID_STATES:
            raise FleetValidationError(f"حالة غير معروفة: {new_state}")
        if new_state not in VALID_TRANSITIONS[t.state]:
            raise InvalidTransition(
                f"انتقال غير صالح: {t.state} → {new_state} (الزبون {tenant_id})")
        t.state = new_state

    # ── الحفظ الذرّي + النسخ ─────────────────────────────────────────────────
    def _fleet_dict(self) -> dict[str, Any]:
        return {
            "fleet": {
                "version": self.fleet_version,
                "box_id": self.box_id,
                "box_secret": self.box_secret,
                "platform": dict(self.platform),
            },
            "tenants": [t.to_dict() for t in self.tenants],
        }

    def save(self) -> None:
        """كتابة ذرّية مع نسخة قبلية — لا fleet.yml نصف مكتوب أبداً."""
        if not self.path:
            raise FleetValidationError("save() بلا مسار — مرر path= للState")
        self.validate()
        previous: bytes | None = None
        if os.path.exists(self.path):
            with open(self.path, "rb") as fh:
                previous = fh.read()
        text = _yaml_dump_any(self._fleet_dict())
        _atomic_write(self.path, text, mode=0o600)
        # .bak دائماً موجودة بعد أول save (معيار القبول A#4):
        #   لا يوجد سابق → .bak = المحتوى الجديد نفسه
        bak_text = previous.decode("utf-8", "replace") if previous is not None else text
        _atomic_write(self.path + ".bak", bak_text, mode=0o600)
        if previous is not None:
            _atomic_write(
                f"{self.path}.{datetime.now().strftime('%Y%m%dT%H%M%S')}.bak",
                bak_text, mode=0o600)
        if self._history_dirty:
            self.save_history()

    def save_history(self) -> None:
        if not self.path:
            return
        _atomic_write(self._history_path(),
                      _yaml_dump_any({"history": self.history}), mode=0o600)
        self._history_dirty = False

    def _history_path(self) -> str:
        assert self.path
        return os.path.join(os.path.dirname(self.path), "fleet-history.yml")

    def load_history(self) -> None:
        if not self.path:
            return
        hp = self._history_path()
        if os.path.exists(hp):
            with open(hp, "r", encoding="utf-8") as fh:
                data = _yaml_load_any(fh.read())
            hist = data.get("history", [])
            self.history = hist if isinstance(hist, list) else []

    # ── الإزالة (نهاية مراسم destroy) ────────────────────────────────────────
    @staticmethod
    def load_from_backup(bak_path: str) -> State:
        """تحميل صريح من .bak فقط — تفويض إلى load_from_backup (كوارث B.2)."""
        return load_from_backup(bak_path)

    def remove_tenant(self, tenant_id: str, reason: str = "destroyed") -> None:
        t = self.get_tenant(tenant_id)
        if t is None:
            raise FleetValidationError(f"زبون غير معروف: {tenant_id}")
        self.history.append({
            "id": t.id, "plan": t.plan, "state": "destroyed",
            "pg_database": t.pg_database, "pg_role": t.pg_role,
            "redis_db_index": t.redis_db_index,
            "gpg_key_id": t.gpg_key_id,
            "cloud_path": t.cloud_path, "vault_path": t.vault_path,
            "destroyed_at": now_iso(), "reason": reason,
        })
        self.tenants.remove(t)
        self._history_dirty = True
        if self.path:
            self.save()          # save() يلتقط _history_dirty → save_history()
        else:
            self.save_history()

    def history_contains(self, tenant_id: str, state: str | None = None) -> bool:
        for h in self.history:
            if h.get("id") == tenant_id and (state is None or h.get("state") == state):
                return True
        return False

    # ── التحقق من البنية ─────────────────────────────────────────────────────
    def validate(self) -> None:
        seen_ids: set = set()
        seen_idx: dict[int, str] = {}
        for t in self.tenants:
            if not t.id or not re.match(r"^[a-z0-9][a-z0-9-]{0,39}$", t.id):
                raise FleetValidationError(f"معرف زبون غير صالح: {t.id!r}")
            if t.id in seen_ids:
                raise DuplicateTenant(f"معرف مكرر: {t.id}")
            seen_ids.add(t.id)
            if t.state not in VALID_STATES:
                raise FleetValidationError(f"حالة غير صالحة {t.state!r} للزبون {t.id}")
            if t.plan not in PLANS:
                raise FleetValidationError(f"خطة غير صالحة {t.plan!r} للزبون {t.id}")
            # فهرس Redis: ضمن 0-15 وغير مكرر بين غير المدمَّرين
            if t.redis_db_index is not None:
                idx = t.redis_db_index
                if isinstance(idx, bool) or not isinstance(idx, int) \
                        or not (0 <= idx < REDIS_DB_COUNT):
                    raise FleetValidationError(
                        f"فهرس Redis خارج النطاق 0-15: {idx!r} ({t.id})")
                if idx in seen_idx:
                    raise FleetValidationError(
                        f"فهرس Redis مكرر {idx} بين {seen_idx[idx]} و {t.id}")
                seen_idx[idx] = t.id
            # الحدود: موجبة وسالبة مرفوضة
            lim = t.limits
            if not re.match(r"^\d+(M|G)$", str(lim.memory)):
                raise FleetValidationError(f"حد ذاكرة غير صالح: {lim.memory!r} ({t.id})")
            try:
                cpus = float(lim.cpus)
            except (TypeError, ValueError):
                raise FleetValidationError(f"حد cpus غير صالح: {lim.cpus!r} ({t.id})")
            if cpus <= 0 or lim.pids <= 0 or lim.pg_connection_limit <= 0 \
                    or lim.pg_statement_timeout < 1000:
                raise FleetValidationError(f"حدود غير موجبة/صغيرة جداً للزبون {t.id}")
            # الحقول التشغيلية تُملأ عند new؛ تُطالب بها فقط بعد النشر
            if t.state in ("active", "suspended"):
                for field_name in ("pg_database", "pg_role", "cloud_path", "vault_path"):
                    if not getattr(t, field_name):
                        raise FleetValidationError(
                            f"الحقل {field_name} فارغ والزبون {t.id} في حالة {t.state}")

    # ── سجل التدقيق ──────────────────────────────────────────────────────────
    def audit(self, tenant: str, action: str, result: str,
              exit_code: int = 0, note: str = "") -> None:
        """سطر واحد بلا أسرار إطلاقاً (R4): هوية/فعل/نتيجة/رمز فقط."""
        target = self.audit_path
        if not target and self.path:
            target = os.path.join(
                os.path.dirname(self.path), "docs", "incidents", "fleet-audit.log")
        if not target:
            return
        line = (f"{now_iso()} | tenant={tenant} | action={action} | "
                f"result={result} | exit={exit_code}")
        if note:
            line += f" | note={note}"
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def _atomic_write(path: str, text: str, mode: int = 0o600) -> None:
    """tmp + fsync + os.replace — القارئ لا يرى أبداً ملفاً نصف مكتوب."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-fleet-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ─────────────────────────────────────────────────────────────────────────────
# load() — مع الشفاء من .bak عند الفساد (حالة كوارث الجلسة D)
# ─────────────────────────────────────────────────────────────────────────────
def _populate(s: State, data: dict[str, Any], source: str) -> State:
    fleet = data.get("fleet")
    if not isinstance(fleet, dict):
        raise FleetValidationError(f"{source}: قسم fleet مفقود")
    try:
        version = int(fleet.get("version", FLEET_SCHEMA_VERSION))
    except (TypeError, ValueError):
        raise FleetValidationError(f"{source}: إصدار بنية غير رقمي")
    if version != FLEET_SCHEMA_VERSION:
        raise FleetValidationError(
            f"{source}: إصدار بنية غير مدعوم: {version} (المتوقع {FLEET_SCHEMA_VERSION})")
    s.fleet_version = version
    s.box_id = str(fleet.get("box_id", ""))
    s.box_secret = str(fleet.get("box_secret", "") or "")
    platform = fleet.get("platform", {}) or {}
    if not isinstance(platform, dict):
        raise FleetValidationError(f"{source}: platform يجب أن تكون كتلة")
    merged = dict(PLATFORM_DEFAULTS)
    merged.update({k: str(v) for k, v in platform.items()})
    s.platform = merged
    tenants_raw = data.get("tenants", []) or []
    if not isinstance(tenants_raw, list):
        raise FleetValidationError(f"{source}: tenants يجب أن تكون قائمة")
    s.tenants = [Tenant.from_dict(d) for d in tenants_raw]
    s.validate()
    return s


def load(path: str) -> State:
    """حمّل fleet.yml؛ عند الفساد: شفاء من .bak إن أمكن، وإلا ارفع الخطأ."""
    p = os.path.abspath(path)
    if not os.path.exists(p):
        raise FleetFileMissing(
            f"fleet.yml غير موجود: {p} — ابدأ بـ botctl new <id> (ينشئه عند أول زبون)")
    with open(p, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        data = _yaml_load_any(text)
        s = State(p)
        s.load_history()
        return _populate(s, data, os.path.basename(p))
    except _PARSE_ERRORS as original:
        bak = p + ".bak"
        if os.path.exists(bak):
            try:
                with open(bak, "r", encoding="utf-8") as fh:
                    bak_text = fh.read()
                bak_data = _yaml_load_any(bak_text)
                s = State(p)
                _populate(s, bak_data, os.path.basename(bak))
                s.load_history()
                # شفاء الملف الأصلي من .bak + سطر تدقيق (لا شفاء صامت)
                _atomic_write(p, bak_text, mode=0o600)
                s.audit("-", "load", "recovered-from-bak", exit_code=0,
                        note=f"fleet.yml فاسد؛ شُفي من .bak ({original})")
                print(f"! fleet.yml فاسد — شُفي من .bak ({original})",
                      file=sys.stderr)
                return s
            except _PARSE_ERRORS:
                pass
        # الكارثة الكاملة: الأصل و.bak معاً فاسدان → رفض صريح لا صمت
        raise CorruptedFleetFile(
            f"fleet.yml فاسد ولا نسخة .bak قابلة للتحميل: {original}") from original


def fresh_state(path: str, box_id: str = "fleet-box-01") -> State:
    """حالة جديدة لصندوق بلا زبائن — يستدعيها commands.new عند أول تشغيل."""
    s = State(path)
    s.box_id = box_id
    s.box_secret = secrets.token_hex(32)
    s.tenants = []
    return s


# ─────────────────────────────────────────────────────────────────────────────
# load_from_backup — التعافي الصريح من .bak (كارثة PHASE_6/B.2)
# ─────────────────────────────────────────────────────────────────────────────
def load_from_backup(bak_path: str) -> State:
    """حمّل الحالة من نسخة .bak فقط — المسار الموثّق عند فساد الأصل.

    لا يلمس fleet.yml إطلاقاً (قراءة فقط) — المرجع النهائي للتعافي بعد
    كشف الفساد؛ يعيد State جاهزاً أو يرفع CorruptedFleetFile إن كانت
    النسخة نفسها فاسدة (عندها لا مصدر حقيقة متبقٍ في الصندوق).
    """
    p = os.path.abspath(bak_path)
    if not os.path.exists(p):
        raise FleetFileMissing(f"نسخة .bak غير موجودة: {p}")
    with open(p, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        data = _yaml_load_any(text)
    except _PARSE_ERRORS as exc:
        raise CorruptedFleetFile(
            f"نسخة .bak فاسدة أيضاً: {bak_path} ({exc})") from exc
    s = State(os.path.join(os.path.dirname(p), "fleet.yml"))
    s.load_history()
    return _populate(s, data, os.path.basename(p))
