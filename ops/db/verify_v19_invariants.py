#!/usr/bin/env python3
"""ops/db/verify_v19_invariants.py — [V19/PHASE_0/D-2] بوابة بنية الإنتاج.

فحوصات (خروج 0 = نظيف · 1 = خلل · 2 = خطأ):
  I1. وجود الفهرس الفريد الجزئي uq_pending_deposits_external_tx_id
      (sqlite_master / pg_indexes حرفياً).
  I2. صفر صفوف COMPLETED بexternal_tx_id مكرر (الحصانة الصفرية الثانية —
      لو فشل ترحيل قديم فالفهرس غير موجود أصلاً).
  I3. عمود fx_rate_pinned موجود بعد ترحيل 0018 (PHASE_2) — يُختبر
      وجوده فقط عند طلب --post-v19.

لا يكتب شيئاً في القاعدة أبداً (SELECT حصراً).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "ops" / "db"))

os.environ.setdefault("BOT_TOKEN", "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("ADMIN_IDS", "12345")
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("LOG_CHANNEL_ID", "0")
# مفتاح تشفير اختباري ثابت (44 حرفاً Fernet) — الفحص قراءة فقط،
# لكن مسار الإقلاع يرفع FATAL بدونه. نفس عرف سكربتات verify القائمة.
# قيمة ثابتة مولّدة مسبقاً — لا تحمي شيئاً هنا (سكربت تشخيصي قراءة فقط).
_TEST_FERNET_KEY = "BiUAZHJJcseSCswMfYpLZSKQIKZ958twASh0zpqF_5g="
os.environ.setdefault("ENCRYPTION_KEYS", _TEST_FERNET_KEY)

INDEX_NAME = "uq_pending_deposits_external_tx_id"


async def check_invariants(db_url: str, post_v19: bool) -> tuple[bool, list[str]]:
    from sqlalchemy import text

    from database.manager import DatabaseManager

    mgr = DatabaseManager(db_url)
    await mgr.init_db()
    problems: list[str] = []
    ok = True

    async with mgr.get_session() as session:
        # I1 — الفهرس الفريد الجزئي موجود؟
        if "sqlite" in db_url:
            res = await session.execute(text(
                "SELECT name FROM sqlite_master"
                " WHERE type='index' AND name=:n"), {"n": INDEX_NAME})
        else:
            res = await session.execute(text(
                "SELECT indexname FROM pg_indexes"
                " WHERE indexname=:n"), {"n": INDEX_NAME})
        if res.fetchone() is None:
            ok = False
            problems.append(
                f"I1-FAIL: الفهرس الفريد {INDEX_NAME} غير موجود في الإنتاج — "
                "يجب تنفيذ الترحيل أولاً وإيقاف الخطة حتى وجوده (D-2).")
        else:
            problems.append(f"I1-OK: الفهرس {INDEX_NAME} موجود.")

        # I2 — صفر COMPLETED مكررة المرجع
        res = await session.execute(text(
            "SELECT external_tx_id, COUNT(*) FROM pending_deposits"
            " WHERE status='COMPLETED' AND external_tx_id IS NOT NULL"
            " GROUP BY external_tx_id HAVING COUNT(*) > 1 LIMIT 5"))
        dups = res.fetchall()
        if dups:
            ok = False
            problems.append(
                "I2-FAIL: صفوف COMPLETED مكررة المرجع: "
                + str(dups))
        else:
            problems.append("I2-OK: صفر صفوف مكتملة بمرجع مكرر.")

        # I3 — عمود fx_rate_pinned (بعد ترحيل 0018)
        if post_v19:
            res = await session.execute(text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name='pending_deposits'"
                "   AND column_name='fx_rate_pinned'"))
            if res.fetchone() is None:
                ok = False
                problems.append(
                    "I3-FAIL: عمود fx_rate_pinned غائب — نفّذ "
                    "migrate.py up لترحيل 0018.")
            else:
                problems.append("I3-OK: عمود fx_rate_pinned موجود.")
        else:
            problems.append("I3-SKIP: fx_rate_pinned يُفحص مع --post-v19.")

    await mgr.close()
    return ok, problems


def main() -> int:
    parser = argparse.ArgumentParser(description="V19 invariants gate")
    parser.add_argument("--db", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--post-v19", action="store_true",
                        help="also check fx_rate_pinned (migration 0018)")
    args = parser.parse_args()

    db_url = args.db or os.environ.get("DATABASE_URL", "")
    if not db_url:
        print("verify_v19_invariants: no --db and no DATABASE_URL.")
        return 2
    try:
        ok, problems = asyncio.run(
            check_invariants(db_url, args.post_v19))
    except Exception as exc:
        print(f"verify_v19_invariants: FAILED ({type(exc).__name__}: {exc})")
        return 2
    for line in problems:
        print(line)
    print("═" * 56)
    print("V19 INVARIANTS: " + ("PASS ✅" if ok else "FAIL ❌"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
