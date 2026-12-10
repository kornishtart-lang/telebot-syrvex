# ADR 0017: Backup Sidecar over In-Bot Scheduler

## الحالة
مقبول — [Phase C / PLAN_V3 — قرار المالك، 2026-10-31]

## السياق

G-5 (PLAN_V3 §0.2): جدولة النسخ الاحتياطي كانت "توثيقًا فقط" — سطر cron مطبوع
في دليل النشر لا يوجد من ينفّذه. الخياران المطروحان للتنفيذ:

1. **مجدول داخل البوت** (APScheduler job في `main.py`): بلا حاوية جديدة، لكنه
   يربط النسخ بعمر العملية نفسها — أي إعادة تشغيل/تعطل/ترقية للبوت تُوقف
   النسخ، وكل فشل في التبعيات الثقيلة (pg_dump, GPG) ينتقل إلى مسار البوت.
2. **Sidecar مستقل** (خدمة `backup` في compose + supercronic): حاوية صغيرة
   مستقلة تجري جدولها مهما فعل البوت.

قرار المالك (2026-10-31): **sidecar مستقل** — النسخ الاحتياطي لا يعتمد أبدًا
على جاهزية البوت.

## القرار

خدمة `backup` (ops/backup/Dockerfile — alpine:3.20، مستخدم غير جذري، tini +
supercronic، بلا أي كود تطبيق مخبوز: كل المنطق يصل عبر mount `./scripts:ro`):

- الجدول في `ops/backup/cron/backup.crontab`: daily/weekly/monthly + تدقيق
  الاستعادة الأسبوعي + poll تريغر النسخ اليدوي + تفريغ Redis اليومي.
- **فصل الأدوار (R12)**: البوت **مراقب فقط** — يقرأ `backups:ro` (حالة +
  مقاييس `/metrics`)؛ كتابته الوحيدة ملف تريغر على volume منفصل صغير
  `backup_cmds`. لا docker socket في أي حاوية.
- least-privilege: حدود موارد كالأشقاء (512M/0.5 CPU/pids 100)، env محصورة
  بمتغيرات التشغيل (compose `environment:` يثبّت رؤية الحاوية الداخلية:
  `POSTGRES_HOST=db2`، `BACKUP_DIR=/backups`، `BACKUP_GPG_HOME=/gnupg`).
- التسجيلات تدور بـ json-file (10m × 3) — تقاعد `scripts/logrotate_bot_backup`.

## المخاطر المقبولة وإعادة الزيارة

- حاوية إضافية على VPS واحد: ~حجم alpine + عملاء pg/gpg (~120 MB قرص، ضغط
  ذاكرة ضئيل) — مقبول مقابل استقلالية النسخ.
- انحراف نسخة client عن خادم PG (postgresql15-client مقابل postgres:15.19):
  مقبول (pg_dump 15 → خادم 15)؛ **محفّز إعادة الزيارة**: ترقية خادم PG
  رئيسية → ترقية حزمة العميل في ops/backup/Dockerfile في نفس الترحيل.

## النتائج

- **إيجابية**: النسخ والتدقيق يعملان أثناء دورة صيانة البوت كاملة؛ عزل فشل
  كامل (فشل GPG في الـ sidecar لا يمس معالجة الطلبات)؛ البوت يبقى خفيفًا.
- **سلبية**: سطح تشغيل إضافي يراقَب (الفجوة تسدها Gauges
  `backup_last_success_age_seconds` / `backup_drill_last_success_age_seconds`
  والـ watchdog في Phase D)؛ فحص الصورة يحتاج docker (مؤجَّل إلى Phase F —
  بروتوكول غياب docker في جلسة Phase C).

**مرتبط**: `docs/adr/0015-telegram-only-offsite.md`، `docker-compose.yml`
(خدمة `backup`)، `ops/backup/Dockerfile`، `ops/backup/cron/backup.crontab`.
