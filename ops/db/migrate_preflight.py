"""ops/db/migrate_preflight.py — operational gates for the migration path
[V18.1 / PHASE_F7 / F7-2 + F7-3 — خطة إصلاحات التجربة الميدانية].

فُصلت هنا احتراماً لحد الـ500 سطر (migrate.py عند الحافة — عرف
migrate_verify.py الشقيق: استيراد كسول من migrate.py و``_query`` يُحل عبر
نطاق أسماء migrate وقت الاستدعاء حتى تبقى رقع الاختبار
``monkeypatch(migrate._run_psql)`` تعمل كما هي).

الأوامران الجديدان:

``preflight`` [F7-2]
    تقرير واحد يقطع التخمين التشغيلي (شكوى ميدانية 8: توثيقات متفرقة
    تقود لأوامر مختلفة ورفض 0004 الصامت لغير العارفين):
      * المطبَّق/المعلق (عددان).
      * هل 0004_drop_legacy_tables معلقاً + **الأعلام المطلوبة حرفياً**
        (--confirm-drop-legacy **و** --force أو نسخة احتياطية موثقة).
      * حالة checksum لكل ملف (ok / MISMATCH / —).
      * **الأمر الكامل الجاهز للنسخ**: التثبيت الجديد = ``bash
        ops/db/db_setup.sh`` حصراً (هو الذي يمرر أعلام 0004) · القاعدة
        المُرقَّاة = ``python3 ops/db/migrate.py up``.
      * حالة verify (نظيف / انحراف / خطأ).
    باب خروج صريح: 0 سليم · 2 مطلوب تدخل (لا تخمين بعد اليوم).

``rebaseline <version> --i-verified-the-file`` [F7-3]
    فك قفل checksum الموثَّق (TAMPER REFUSAL) للحالة الحقيقية التي وقعت
    في HOTFIX-BOOT-MIGRATIONS: تعديل ملف ترحيل **بعد** تطبيقه على نشر
    قائم يجعل كل ``up`` لاحق يرفض بلا مخرج. الأمر يعيد ختم checksum
    لنسخة واحدة بعد تصريح صريح من المشغّل (العلم الإلزامي بالاسم
    أعلاه + توثيق applied_by في stderr بمن قام ومتى) — يُستخدم حصراً بعد
    مطابقة يدوية أن الملف المعدَّل هو المقصود. يُرفض على نسخة غير
    مطبَّقة أصلاً.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_ERROR = 2

# العلم الإلزامي الحرفي (اسم صريح لا --yes عام — الالتباس ممنوع)
REBASELINE_FLAG = "--i-verified-the-file"

# وحدة migrate المستدعية — يضبطها migrate.main() قبل التوزيع (تمرير
# صريح بدل ``import migrate`` كي تعمل رقع الاختبار ``monkeypatch`` على
# النسخة المحمّلة نفسها — نمط T12 في ops/tests/test_migrations.py).
_CALLER = None


def set_caller(module) -> None:
    """يضبطه migrate.main() — اختبارات T12 تمر بنفس المسار تلقائياً."""
    global _CALLER
    _CALLER = module


def _migrate():
    """وحدة migrate المستدعية (أو الاستيراد المباشر عند الاستعمال المنفرد)."""
    if _CALLER is not None:
        return _CALLER
    import migrate
    return migrate


# ── preflight [F7-2] ────────────────────────────────────────────────────────

def cmd_preflight(args) -> int:
    """تقرير واحد جاهز للنسخ — باب خروج صريح (0 سليم / 2 مطلوب تدخل)."""
    mg = _migrate()
    try:
        applied = mg.fetch_applied()
    except Exception as exc:
        print(f"PREFLIGHT ERROR: cannot read schema_migrations: "
              f"{str(exc).strip()[:300]}", file=sys.stderr)
        print("Fix connectivity/credentials, then re-run preflight.",
              file=sys.stderr)
        return EXIT_ERROR
    try:
        migrations = mg.discover_migrations()
    except Exception as exc:
        print(f"PREFLIGHT ERROR: migration store unreadable: "
              f"{str(exc).strip()[:300]}", file=sys.stderr)
        return EXIT_ERROR

    pending = [m for m in migrations if m.key not in applied]
    mismatches = [m.key for m in migrations
                  if m.key in applied
                  and applied[m.key]["checksum"] != m.checksum]
    drop_pending = [m for m in pending if "drop_legacy" in m.name]
    fresh_install = not applied

    lines = ["== migrate preflight =="]
    lines.append(f"applied: {len(applied)}   pending: {len(pending)}")
    if fresh_install:
        lines.append("database: EMPTY (fresh install path)")
    else:
        lines.append("database: EXISTING (upgraded path)")

    # 0004 + الأعلام الحرفية
    if drop_pending:
        lines.append(f"ATTENTION: irreversible migration pending: "
                     f"{drop_pending[0].key}")
        lines.append("  required flags (fresh/clean env):  "
                     "python3 ops/db/migrate.py up --confirm-drop-legacy "
                     "--force --yes")
        lines.append("  OR (production with data): verified backup on record "
                     "(backup_state.json last_status == ok) then:  "
                     "python3 ops/db/migrate.py up --confirm-drop-legacy --yes")
    else:
        lines.append("0004_drop_legacy: not pending (no special flags needed)")

    # checksum لكل ملف
    if mismatches:
        lines.append(f"TAMPER: recorded checksum mismatch for: "
                     f"{', '.join(mismatches)}")
        lines.append(f"  recovery: python3 ops/db/migrate.py rebaseline "
                     f"<version> {REBASELINE_FLAG}")
    else:
        lines.append("checksums: all recorded files OK")

    # الأمر الجاهز للنسخ — القاعدة الواحدة (F7-4)
    lines.append("ready-to-copy command:")
    if fresh_install:
        lines.append("  bash ops/db/db_setup.sh        "
                     "# fresh install — passes the 0004 flags itself")
    elif drop_pending:
        lines.append("  python3 ops/db/migrate.py up --confirm-drop-legacy "
                     "--force --yes   # clean env; see flags above for prod")
    else:
        lines.append("  python3 ops/db/migrate.py up    # existing DB, "
                     "no special flags needed")

    # verify (عبر عدّاء الفحوص الشقيق — فشل تشغيله يُعرض ولا يُسكت)
    verify_state = "error"
    try:
        from migrate_verify import run_verify_checks
        failed = [c for c in run_verify_checks() if not c.ok]
        if failed:
            verify_state = "drift"
            lines.append("verify: DRIFT DETECTED")
            for c in failed:
                lines.append(f"  FAIL {c.name}  ({c.detail})")
        else:
            verify_state = "clean"
            lines.append("verify: clean (exit 0)")
    except Exception as exc:  # اتصال/أداة — التقرير لا يسقط
        lines.append(f"verify: ERROR (could not run: {str(exc).strip()[:200]})")

    print("\n".join(lines))
    if getattr(args, "json", False):
        import json
        print(json.dumps({
            "applied": len(applied),
            "pending": [m.key for m in pending],
            "checksum_mismatches": mismatches,
            "drop_legacy_pending": bool(drop_pending),
            "fresh_install": fresh_install,
            "verify": verify_state,
        }, ensure_ascii=False))
    # باب الخروج الصريح: 0 لا شيء مطلوب · 2 تدخل المشغّل مطلوب
    if pending or mismatches or verify_state != "clean":
        return EXIT_ERROR
    return EXIT_OK


# ── rebaseline [F7-3] ───────────────────────────────────────────────────────

def cmd_rebaseline(args) -> int:
    """إعادة ختم checksum لنسخة **مطبَّقة واحدة** بعد تصريح صريح — فك قفل
    TAMPER REFUSAL الموثَّق (HOTFIX-BOOT-MIGRATIONS)."""
    mg = _migrate()
    version = str(getattr(args, "version", "") or "").strip()
    attested = bool(getattr(args, "i_verified_the_file", False))
    if not version:
        print("ERROR: rebaseline requires a version, e.g.:  "
              f"migrate.py rebaseline 0010 {REBASELINE_FLAG}",
              file=sys.stderr)
        return EXIT_ERROR
    if not attested:
        print("REFUSAL: rebaseline re-stamps a checksum for a migration that "
              "was ALREADY APPLIED — this bypasses the tamper guard.",
              file=sys.stderr)
        print("Only do this after MANUALLY verifying the modified file is "
              "the intended one (e.g. a post-apply hotfix like "
              "HOTFIX-BOOT-MIGRATIONS).", file=sys.stderr)
        print(f"To proceed, re-run with the explicit flag:  {REBASELINE_FLAG}",
              file=sys.stderr)
        print("NOTHING was re-stamped.", file=sys.stderr)
        return EXIT_ERROR

    try:
        applied = mg.fetch_applied()
    except Exception as exc:
        print(f"REBASELINE ERROR: cannot read schema_migrations: "
              f"{str(exc).strip()[:300]}", file=sys.stderr)
        return EXIT_ERROR
    try:
        migrations = mg.discover_migrations()
    except Exception as exc:
        print(f"REBASELINE ERROR: migration store unreadable: "
              f"{str(exc).strip()[:300]}", file=sys.stderr)
        return EXIT_ERROR

    # النسخة يجب أن تكون مطبَّقة أصلاً (إعادة الختم لمطبَّق لا لمعلق)
    target = None
    for m in migrations:
        if m.version == version or m.key == version:
            target = m
            break
    if target is None:
        print(f"REBASELINE REFUSED: no migration file for version "
              f"{version!r}.", file=sys.stderr)
        return EXIT_ERROR
    if target.key not in applied:
        print(f"REBASELINE REFUSED: {target.key} is NOT applied on this "
              "database — rebaseline only re-stamps APPLIED migrations "
              "(use `up` for pending ones).", file=sys.stderr)
        return EXIT_ERROR

    old = applied[target.key]["checksum"]
    who = os.environ.get("USER") or "unknown"
    sql = ("UPDATE schema_migrations SET checksum = "
           f"{mg._sql_str(target.checksum)}, applied_by = "
           f"{mg._sql_str(who + ' (rebaseline)')} WHERE version = "
           f"{mg._sql_str(target.key)};")
    rc, _, err = mg._run_psql(sql)
    if rc != 0:
        print(f"REBASELINE FAILED: {err.strip()[:400]}", file=sys.stderr)
        return EXIT_ERROR
    print(f"rebased {target.key}: checksum {old[:12]} → "
          f"{target.checksum[:12]}")
    print(f"applied_by updated to {who!r} (rebaseline) at "
          "now() — who/when is recorded in schema_migrations.",
          file=sys.stderr)
    if getattr(args, "json", False):
        import json
        print(json.dumps({
            "rebased": target.key,
            "old_checksum": old[:12],
            "new_checksum": target.checksum[:12],
            "by": who,
        }, ensure_ascii=False))
    return EXIT_OK
