"""scripts/migrate_recharge_history.py — نقل سجلات الشحن التاريخية (اختياري)
[V18 / ملحق ب — O-2: لا يُشغَّل ضمن الخطة].

الغرض: لمن أراد حفظ تاريخ صفوف mobile_recharge من قاعدة قديمة (عهد
withdrawal_requests) إلى recharge_requests الجديدة عند النشر — المالك
أعفى منه صراحة (O-2: القاعدة تُعاد من الصفر). يُسلَّم بلا تشغيل ويوثَّق
هنا فقط.

الاستعمال (يدوي من مشغّل يعرف ما يفعل):
    # 1) صدّر التاريخ من القاعدة القديمة إلى JSON:
    #    psql old_db -c "COPY (SELECT * FROM withdrawal_requests
    #                     WHERE provider='mobile_recharge') TO STDOUT
    #                    WITH (FORMAT csv, HEADER)" > history.csv
    # 2) python scripts/migrate_recharge_history.py history.csv

التعيينات (أعمدة 0015 → 0017):
    user_id→user_id · amount_cents→charged_cents · destination→target_gsm ·
    tx_ref→ref · status→status (COMPLETED فقط عادة — السجل يُكتب بعد النجاح)
    idempotency_key=NULL للصفوف التاريخية (المفتاح لم يكن موجوداً — NULL
    متعدد مسموح في UNIQUE على PG وSQLite معاً) · provider='tsa' ·
    processed_at=created_at.

⚠️ لا يُشغَّل آلياً أبداً — عقد التسليم: «يُسلَّم بلا تشغيل وفق O-2».
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path

# الاستيراد داخل المشروع فقط عند التشغيل اليدوي من جذر المستودع
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def run(csv_path: Path) -> int:
    from database.manager import db_manager
    from database.models import RechargeRequest

    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    moved = 0
    async with db_manager.get_session() as session:
        for row in rows:
            if str(row.get("provider", "")).strip() != "mobile_recharge":
                continue  # سحوبات فعلية — لا مكان لها بعد V18 (O-1)
            session.add(RechargeRequest(
                user_id=int(row["user_id"]),
                provider="tsa",
                source=None,
                category=None,
                charged_cents=int(row["amount_cents"]),
                cost_amount=None,
                target_gsm=str(row["destination"])[:16],
                idempotency_key=None,          # تاريخي — NULL (ملحق ب)
                ref=str(row.get("tx_ref") or "")[:128],
                status=str(row.get("status") or "COMPLETED"),
                processed_at=None,
                created_at=None))
            moved += 1
        await session.commit()
    print(f"نُقل {moved} سجل شحن تاريخي إلى recharge_requests")
    return moved


def main() -> None:
    parser = argparse.ArgumentParser(description=(
        "نقل صفوف mobile_recharge التاريخية من تصدير withdrawal_requests "
        "إلى recharge_requests (ملحق ب — اختياري، لا يُشغَّل آلياً)"))
    parser.add_argument("csv_path", type=Path,
                        help="ملف CSV المصدَّر من القاعدة القديمة")
    args = parser.parse_args()
    if not args.csv_path.exists():
        raise SystemExit(f"الملف غير موجود: {args.csv_path}")
    asyncio.run(run(args.csv_path))


if __name__ == "__main__":
    main()
