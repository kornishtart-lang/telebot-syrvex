#!/usr/bin/env python3
"""scripts/v19_forensic.py — [V19/PHASE_0/D-2] التشخيص الجنائي المالي
(قراءة فقط — لا يكتب في القاعدة أبداً).

يجيب على أربعة أسئلة من نسخة قاعدة الإنتاج (أو الاحتياطية):

  1. الازدواج المكتمل فعلاً: صفوف COMPLETED متعددة بنفس external_tx_id.
  2. الازدواج العرضي عبر الأدمن: FinancialLog من نوع DEPOSIT_APPROVED لنفس
     المستخدم بنفس المبلغ خلال 60 ثانية (قيدان متقاربان = رصيدان).
  3. الاعتمادات اليدوية (provider=manual) المقابلة زمنياً لإيداع تلقي
     مكتمل لنفس المستخدم خلال 24 ساعة — الدليل الجنائي على ثقب B-2
     (اعتماد الصورة بلا رقم عملية ثم تقديم نفس العملية تلقائياً).
  4. صفوف PENDING الحية الآن مصنّفة (بلا علامة / TXTRY / TSAV /
     UNDERPAID) — قياس حجم «الطلبات الوهمية» الحقيقي.

الاستخدام:
    python3 scripts/v19_forensic.py [--db URL] [--json]

--db: رابط قاعدة للفحص (نسخة احتياطية) — الافتراضي DATABASE_URL من البيئة.
لا يفتح أبداً جلسة كتابة؛ كل الاستعلامات SELECT حصراً (fail-safe).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("BOT_TOKEN", "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("ADMIN_IDS", "12345")
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("LOG_CHANNEL_ID", "0")
# مفتاح تشفير اختباري ثابت (44 حرفاً Fernet) — الفحص قراءة فقط،
# لكن مسار الإقلاع يرفع FATAL بدونه. نفس عرف سكربتات verify القائمة.
# قيمة ثابتة مولّدة مسبقاً — لا تحمي شيئاً هنا (سكربت تشخيصي قراءة فقط).
_TEST_FERNET_KEY = "BiUAZHJJcseSCswMfYpLZSKQIKZ958twASh0zpqF_5g="
os.environ.setdefault("ENCRYPTION_KEYS", _TEST_FERNET_KEY)

MARKER_FAMILIES = ("TXTRY|", "TSAV|", "UNDERPAID|", "AMBIG|")


def _parse_dt(raw):
    """تحويل متسامح لعمود طابع زمني (SQLite بلا tz / PG مع tz) —
    None عند الفشل (صف تاريخي) — قابلية نقل بين المحركين."""
    if raw is None:
        return None
    if isinstance(raw, str):
        from datetime import datetime
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return raw


def _classify_marker(raw) -> str:
    marker = str(raw or "").strip()
    if not marker:
        return "bare"
    for fam in MARKER_FAMILIES:
        if marker.startswith(fam):
            return fam.rstrip("|")
    return "other"


async def run_forensic(db_url: str) -> dict:
    from sqlalchemy import text

    from database.manager import DatabaseManager

    mgr = DatabaseManager(db_url)
    await mgr.init_db()
    report: dict = {}

    async with mgr.get_session() as session:
        # ── 1) الازدواج المكتمل: COMPLETED متعددة بنفس external_tx_id ──
        res = await session.execute(text(
            "SELECT external_tx_id, COUNT(*) AS n,"
            "       GROUP_CONCAT(id) AS ids"
            "  FROM pending_deposits"
            " WHERE status='COMPLETED' AND external_tx_id IS NOT NULL"
            " GROUP BY external_tx_id HAVING COUNT(*) > 1"))
        dup_rows = [dict(external_tx_id=r[0], count=r[1], ids=r[2])
                    for r in res.fetchall()]
        report["completed_dup_by_tx"] = dup_rows
        report["completed_dup_count"] = len(dup_rows)

        # ── 2) ازدواج العرض: قيدان DEPOSIT_APPROVED متقاربان (≤60ث) ──
        # (المطابقة في بايثون لا في SQL — قابلية نقل بين SQLite/PG:
        # INTERVAL '60 seconds' صيغة PG حصراً)
        res = await session.execute(text(
            "SELECT id, user_id, amount, created_at FROM financial_logs"
            " WHERE type='DEPOSIT_APPROVED' ORDER BY user_id, created_at"))
        _logs = [(r[0], r[1], r[2], _parse_dt(r[3])) for r in res.fetchall()]
        near = []
        for i in range(len(_logs)):
            for j in range(i + 1, len(_logs)):
                id_a, uid, amount, at_a = _logs[i]
                id_b, _, _, at_b = _logs[j]
                if uid != _logs[j][1] or amount != _logs[j][2]:
                    continue
                gap = abs((at_b - at_a).total_seconds()) if at_a and at_b else None
                if gap is not None and gap <= 60:
                    near.append(dict(user_id=uid, log_a=id_a, log_b=id_b,
                                     amount_cents=amount, gap_seconds=int(gap),
                                     at=str(at_a)))
        report["admin_double_credit_60s"] = near
        report["admin_double_credit_count"] = len(near)

        # ── 3) يدوي×تلقائي لنفس المستخدم خلال 24س (دليل ثقب B-2) ──
        # (المطابقة في بايثون — قابلية نقل بين SQLite/PG)
        res = await session.execute(text(
            "SELECT id, user_id, final_amount_cents, processed_at,"
            "       external_tx_id FROM pending_deposits"
            " WHERE status='COMPLETED'"))
        _done = [(r[0], r[1], r[2], _parse_dt(r[3]), str(r[4] or ""),
                  str(r[5] or "")) for r in res.fetchall()]
        cross = []
        for m in _done:
            m_id, m_uid, m_cents, m_at, m_tx, m_prov = m
            if m_tx or m_at is None:
                continue  # المعتمد اليدوي المسجل بمرجع محصّن أصلاً (TH-1)
            for a in _done:
                a_id, a_uid, a_cents, a_at, a_tx, a_prov = a
                if (a_uid == m_uid and a_tx and a_at and m_at
                        and abs((a_at - m_at).total_seconds()) <= 24 * 3600
                        and a_id != m_id):
                    cross.append(dict(manual_id=m_id, user_id=m_uid,
                                      manual_cents=m_cents,
                                      processed_at=str(m_at),
                                      auto_id=a_id, external_tx_id=a_tx))
        report["manual_x_auto_24h"] = cross
        report["manual_x_auto_count"] = len(cross)

        # ── 4) PENDING الحية مصنّفة ──
        res = await session.execute(text(
            "SELECT id, user_id, provider, amount_cents, admin_message,"
            "       created_at FROM pending_deposits WHERE status='PENDING'"))
        buckets: dict = {}
        rows = res.fetchall()
        for r in rows:
            cat = _classify_marker(r[4])
            entry = buckets.setdefault(cat, {"count": 0, "oldest": None,
                                             "example_ids": []})
            entry["count"] += 1
            entry["example_ids"] = (entry["example_ids"] + [r[0]])[:5]
            created = str(r[5])
            if entry["oldest"] is None or created < entry["oldest"]:
                entry["oldest"] = created
        report["pending_now"] = buckets
        report["pending_total"] = len(rows)

    await mgr.close()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="V19 forensic (read-only)")
    parser.add_argument("--db", default=os.environ.get("DATABASE_URL", ""),
                        help="DB URL to inspect (backup copy) — default env")
    parser.add_argument("--json", action="store_true",
                        help="emit raw JSON")
    args = parser.parse_args()

    db_url = args.db or os.environ.get("DATABASE_URL", "")
    if not db_url:
        print("v19_forensic: no --db and no DATABASE_URL — nothing to scan.")
        return 2
    if "sqlite" not in db_url and "postgresql" not in db_url:
        print(f"v19_forensic: unsupported URL scheme in {db_url[:24]}…")
        return 2

    try:
        report = asyncio.run(run_forensic(db_url))
    except Exception as exc:  # pragma: no cover — تشخيص أفضل جهد
        print(f"v19_forensic: FAILED ({type(exc).__name__}: {exc})")
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("═" * 64)
    print("V19 FORENSIC — PHASE_0 (read-only)")
    print("═" * 64)
    print(f"[1] ازدواج مكتمل بنفس external_tx_id: "
          f"{report['completed_dup_count']} مجموعة")
    for d in report["completed_dup_by_tx"][:20]:
        print(f"    ⚠️ tx={d['external_tx_id']} ×{d['count']} صفوف {d['ids']}")
    print(f"[2] قيدا اعتماد متقاربان ≤60ث: "
          f"{report['admin_double_credit_count']} حالة")
    for d in report["admin_double_credit_60s"][:20]:
        print(f"    ⚠️ user={d['user_id']} cents={d['amount_cents']} "
              f"logs #{d['log_a']}+#{d['log_b']} at {d['at']}")
    print(f"[3] يدوي بلا مرجع × تلقائي مكتمل ≤24س (دليل B-2): "
          f"{report['manual_x_auto_count']} حالة")
    for d in report["manual_x_auto_24h"][:20]:
        print(f"    ⚠️ user={d['user_id']} manual#{d['manual_id']} "
              f"({d['manual_cents']}c) ↔ auto#{d['auto_id']} "
              f"tx={d['external_tx_id']}")
    print(f"[4] PENDING حية الآن: {report['pending_total']} صفاً")
    for cat, entry in sorted(report["pending_now"].items()):
        print(f"    • {cat}: {entry['count']} (أقدم {entry['oldest']}) "
              f"أمثلة {entry['example_ids']}")
    print("═" * 64)
    print("الحكم: "
          + ("نظيف — لا ازدواج مكتمل" if report["completed_dup_count"] == 0
             else "يوجد ازدواج مكتمل — راجع المجموعات أعلاه"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
