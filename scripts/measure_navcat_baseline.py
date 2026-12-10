#!/usr/bin/env python3
"""scripts/measure_navcat_baseline.py — [NAV-CAT v3.0 / المرحلة 6 — 6.5]

قياس أساس NAV-CAT من سجلات البوت قبل الإطلاق — للمقارنة بعد أسبوعين.

المقاييس الثلاثة (عرف «خطة المرحلة 6 — 6.5»):
  M1  معدل رسائل «انتهت صلاحية العملية» لكل مستخدم نشط/أسبوع:
      كل سطر [F6/M-02] من handlers.fallback_buttons = رسالة انتهاء صلاحية
      (يوزَّع على أسابيع ISO، والمقام = المستخدمون النشطون في نفس الأسبوع).
  M2  متوسط النقرات من smm_main حتى بطاقة خدمة معروضة السعر:
      رحلة مستخدم واحدة = تتابع بصمات [NAV-CAT] screen=... لنفس المستخدم
      تبدأ بـ smm_main وتنتهي بأول smm_view (البطاقة تعرض سعر البيع —
      المرحلة 1/P-21). النقرات = عدد البصمات بين النقطتين (شاملة الأولى
      غير شاملة smm_main نفسها). الرحلات الناقصة (بلا بطاقة) تُحصى
      منفصلة ولا تدخل المتوسط.
  M3  معدل ظهور «خطأ داخلي/خطأ فني» عند أفعال إعادة الإرسال والإلغاء:
      البسامات [NAV-CAT] action=sms_resend|sms_cancel|smm_cancel|
      smm_refill|smm_refresh = المحاولات؛ أخطاء «الخطأ الفني» = كل سطر
      «خطأ غير معالج» من middlewares.error_handler (logger CRITICAL)
      يقع خلال نافذة 60 ثانية بعد بصمة محاولة لنفس المستخدم — نسبة
      الأخطاء/المحاولات لكل أسبوع.

مدخل السجل: ملف واحد أو عدة ملفات (gzip مدعوم) بصيغة المشروع:
    2026-12-02 10:00:00,123 - handlers.fallback_buttons - INFO - ...
    (utils/observability.py: logging.basicConfig format)

الاستخدام:
    python3 scripts/measure_navcat_baseline.py LOG [LOG...] \
        [--json OUT.json] [--window 14d]

أساس ما قبل الإطلاق المسجَّل (لا سجل تشغيل مرفق بالمستودع — القيم من
أدلة التدقيق الموثقة في الخطة وSTATE.md):
  M3 = 100% قبل إصلاح P-57 (كل ضغطة إعادة إرسال/إلغاء كانت تكسر —
       خطة NAV-CAT v3.0 §8 «اليوم 100%»).
  M2 (البنية القابلة للتحقق): مسار التصفح 4 نقرات (الرئيسية → منصات →
       فئات → خدمات → بطاقة)، مسار البحث نقرتان — تُقاس فعلياً من
       السجل عند التشغيل.
  M1 = تُقاس عند الإطلاق (البصمات والفحص جاهزان أعلاه).
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ── توقيعات السجل (تُحدَّث عند تغيير مصادرها) ─────────────────────────────

RE_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})"
    r"[^ ]* - (?P<logger>[\w.]+) - (?P<level>\w+) - (?P<msg>.*)$")

RE_FALLBACK = re.compile(r"\[F6/M-02\][^:]*:\s*'?(?P<data>[^']*)'?\s*user=(?P<user>\d+)")
RE_SCREEN = re.compile(r"\[NAV-CAT\] screen=(?P<screen>\w+) user=(?P<user>\d+)")
RE_ACTION = re.compile(r"\[NAV-CAT\] action=(?P<action>\w+) user=(?P<user>\d+) order=(?P<order>\d+)")
RE_UNHANDLED = re.compile(r"خطأ غير معالج \| user_id=(?P<user>\d+) \|")

ERR_WINDOW = timedelta(seconds=60)


def open_log(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


def parse_ts(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("T", " ")) \
        .replace(tzinfo=timezone.utc)


def iso_week(dt: datetime) -> str:
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def measure(paths, window_days=None) -> dict:
    fallbacks = []          # (ts, user)
    screens = []            # (ts, user, screen)
    actions = []            # (ts, user, action)
    unhandled = []          # (ts, user)
    # [V3-N8 FIX 2026-12 / تقرير التدقيق 02 §5-N8-ب] كان المجموع (week,
    # user) — يمحو الطابع الزمني فيصبح فلتر النافذة لاحقاً مستحيلاً (وكان
    # فعلاً no-op حرفياً). الآن (ts, user) والأسبوع يُشتق عند الاستخدام.
    users_seen = set()      # (ts, user) — المستخدمون النشطون (بصمات/أخطاء)
    earliest = None
    latest = None

    for path in paths:
        with open_log(path) as fh:
            for line in fh:
                m = RE_LINE.match(line.strip())
                if not m:
                    continue
                ts = parse_ts(m.group("ts"))
                if earliest is None or ts < earliest:
                    earliest = ts
                if latest is None or ts > latest:
                    latest = ts
                msg, logger_name = m.group("msg"), m.group("logger")

                fb = RE_FALLBACK.search(msg)
                if fb and "fallback_buttons" in logger_name:
                    fallbacks.append((ts, int(fb.group("user"))))
                    users_seen.add((ts, int(fb.group("user"))))
                    continue
                sc = RE_SCREEN.search(msg)
                if sc:
                    screens.append((ts, int(sc.group("user")),
                                    sc.group("screen")))
                    users_seen.add((ts, int(sc.group("user"))))
                    continue
                ac = RE_ACTION.search(msg)
                if ac:
                    actions.append((ts, int(ac.group("user")),
                                    ac.group("action")))
                    users_seen.add((ts, int(ac.group("user"))))
                    continue
                uh = RE_UNHANDLED.search(msg)
                if uh and "error_handler" in logger_name:
                    unhandled.append((ts, int(uh.group("user"))))
                    users_seen.add((ts, int(uh.group("user"))))

    # نافذة القياس
    if window_days and earliest:
        floor = latest - timedelta(days=window_days)
        fallbacks = [x for x in fallbacks if x[0] >= floor]
        screens = [x for x in screens if x[0] >= floor]
        actions = [x for x in actions if x[0] >= floor]
        unhandled = [x for x in unhandled if x[0] >= floor]
        # [V3-N8 FIX 2026-12 / تقرير التدقيق 02 §5-N8-ب] الفلتر كان no-op
        # حرفياً (comprehension بلا شرط) — يبقي مستخدمين خارج النافذة في
        # مقام M1 فينخفض المعدل زوراً. الآن يُطبَّق نفس أرضية النافذة.
        users_seen = {(ts, u) for ts, u in users_seen if ts >= floor}

    # ── M1: انتهاء صلاحية لكل مستخدم نشط/أسبوع ─────────────────────
    # [V3-N8] أزواج (أسبوع → مستخدمون) تُشتق من الطوابع الزمنية بعد فلتر
    # النافذة — مقام M1 مستخدمو الأسبوع الفعليون داخل النافذة حصراً.
    active_by_week = defaultdict(set)
    for ts, u in users_seen:
        active_by_week[iso_week(ts)].add(u)
    fb_by_week = defaultdict(set)
    for ts, user in fallbacks:
        fb_by_week[iso_week(ts)].add(user)
    m1 = {}
    for week, users in sorted(active_by_week.items()):
        active = len(users)
        m1[week] = {
            "expired_msgs": sum(1 for ts, _u in fallbacks
                                if iso_week(ts) == week),
            "active_users": active,
            "rate_per_active_user": round(
                (sum(1 for ts, _u in fallbacks if iso_week(ts) == week)
                 / active), 2) if active else None,
        }

    # ── M2: متوسط نقرات smm_main → أول بطاقة smm_view ───────────────
    # [V3-N8 FIX 2026-12 / تقرير التدقيق 02 §5-N8-أ] كان ``i = j + 1``
    # يُسقط العنصر عند j كلياً: مسار [smm_main, smm_main, smm_view]
    # برحلة مكتملة فعلياً كان ينتج **صفر رحلات** (الsmm_main الثاني مُنهِي
    # للرحلة الأولى ومُستهِل للثانية — تخطيه يقتل الاثنتين معاً). الآن
    # ``i = j`` (بلا تخطٍ)، والرحلة المنتهية بsmm_main تالٍ بلا بطاقة
    # تُحصى «incomplete» كما ينص عرف القياس (كان else-only يُسقطها).
    by_user = defaultdict(list)
    for ts, user, screen in sorted(screens):
        by_user[user].append((ts, screen))
    journeys, clicks = [], []
    for user, trail in by_user.items():
        i = 0
        while i < len(trail):
            if trail[i][1] != "smm_main":
                i += 1
                continue
            # رحلة تبدأ هنا — نبحث أول smm_view قبل smm_main التالي
            j, depth, reached = i + 1, 0, False
            while j < len(trail):
                if trail[j][1] == "smm_main":
                    break
                depth += 1
                if trail[j][1] == "smm_view":
                    clicks.append(depth)
                    journeys.append((user, depth, "reached"))
                    reached = True
                    break
                j += 1
            if not reached:
                # ناقصة: بلا بطاقة — تنتهي بsmm_main تالٍ أو بنهاية المسار
                journeys.append((user, depth, "incomplete"))
            # [V3-N8-أ] لا تخطي العنصر عند j: إن كان smm_main فهو استهلال
            # الرحلة التالية (كان يُسقط)، وإن كان smm_view فتقدّمه الحلقة
            # الخارجية خطوة واحدة فقط.
            i = j
    m2 = {
        "journeys_started": len(journeys),
        "reached_service_card": len(clicks),
        "avg_clicks_to_priced_card": round(
            sum(clicks) / len(clicks), 2) if clicks else None,
        "min_clicks": min(clicks) if clicks else None,
        "max_clicks": max(clicks) if clicks else None,
    }

    # ── M3: أخطاء فنية عند إعادة الإرسال/الإلغاء ─────────────────────────
    err_by_week = defaultdict(int)
    attempt_by_week = defaultdict(int)
    # أخطاء داخل نافذة 60 ث بعد محاولة فعل لنفس المستخدم
    users_actions = defaultdict(list)
    for ts, user, _action in actions:
        users_actions[user].append(ts)
    for ts, user in unhandled:
        if any(abs((ts - at)) <= ERR_WINDOW
               for at in users_actions.get(user, ())):
            err_by_week[iso_week(ts)] += 1
    for ts, _user, _action in actions:
        attempt_by_week[iso_week(ts)] += 1
    m3 = {}
    for week, attempts in sorted(attempt_by_week.items()):
        errors = err_by_week.get(week, 0)
        m3[week] = {
            "resend_cancel_attempts": attempts,
            "technical_errors": errors,
            "error_rate": round(errors / attempts, 4) if attempts else None,
        }

    return {
        "measured": {
            "window": f"{earliest:%Y-%m-%d %H:%M} → {latest:%Y-%m-%d %H:%M} UTC"
                      if earliest and latest else "no signals",
            "m1_expired_per_active_user_per_week": m1,
            "m2_clicks_smm_main_to_priced_card": m2,
            "m3_technical_error_rate_resend_cancel": m3,
        },
        "recorded_pre_launch_baseline": {
            "m3_note": "100% قبل إصلاح P-57 (خطة NAV-CAT v3.0 §8) — "
                       "كل ضغطة إعادة إرسال/إلغاء كانت تكسر بمسار "
                       "«الإجابة المزدوجة»",
            "m2_structural": "تصفح=4 نقرات، بحث=2 (بنية المرحلتين 0-1)",
            "m1_note": "تُقاس عند أسبوع الإطلاق الأول بهذا السكربت",
        },
        "comparison_protocol": "شغّل السكربت بعد أسبوعين على نفس مصدر "
                               "السجل وقارن m1/m2/m3 — المطلوب: m3≈0، "
                               "m1 انخفاض، m2 ≤ 4",
    }


def main():
    parser = argparse.ArgumentParser(
        description="قياس أساس NAV-CAT v3.0 من سجل البوت (المرحلة 6 — 6.5)")
    parser.add_argument("logs", nargs="+", help="ملفات السجل (gzip مدعوم)")
    parser.add_argument("--json", help="حفظ النتيجة JSON إلى هذا المسار")
    parser.add_argument("--window", type=int, default=None,
                        help="حصر القياس بآخر N يوماً من السجل")
    args = parser.parse_args()

    paths = [Path(p) for p in args.logs]
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        print(f"❌ ملفات سجل غير موجودة: {missing}", file=sys.stderr)
        sys.exit(1)

    result = measure(paths, window_days=args.window)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"\n💾 حُفظ: {args.json}")


if __name__ == "__main__":
    main()
