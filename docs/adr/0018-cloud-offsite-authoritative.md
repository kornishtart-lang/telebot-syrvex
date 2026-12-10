# ADR 0018: S3-Compatible Cloud as the Authoritative Off-Site Backup Store

## الحالة
مقبول — [V4 Phase C / PLAN_V4 — قرار المالك، 2026-11]

**يُلغي (جزئياً)**: البند الخاص بـ "Telegram-only" في ADR-0015. ADR-0015 يبقى
ساري المفعول فيما يخص تشفير GPG قبل الرفع والتوقيع المنفصل — هذه الخصائص
(R11) لا تتغير. ما يُلغى هو حصرية Telegram كمخزن خارجي وحيد.

## السياق

ADR-0015 (Phase C / PLAN_V3، أكتوبر 2026) قرّر أن قناة Telegram هي المتجر
الواقعي (off-site) الوحيد للنسخ الاحتياطية، مع سقف 50 MB لكل ملف عبر
`sendDocument`. القرار كان صحيحاً لإطلاق v3.0: صفر اعتمادات جديدة، مسار مُختبَر،
بلا مفاتيح جديدة على القرص.

مع توسّع المنظومة (V4: هوية لكل deployment، تقرير صحة يومي، إطلاق fleet)،
أصبحت القيود الفيزيائية للخيار (2) في ADR-0015 عاملاً مقيداً:

1. **سقف 50 MB**: قاعدة الإنتاج الحالية ~مئات الكيلوبايتات بعد gzip، لكن
   بيانات العملاء (orders, audit_logs, financial_logs) تنمو. محفّز إعادة
   الزيارة في ADR-0015 (تجاوز 40 MB بشكل مستدام) يصبح مسألة وقت لا احتمالاً.
2. **مزوّد واحد**: Telegram كطرف ثالث وحيد للـ off-site يُخلق نقطة فشل واحدة
   (انقطاع Telegram > 24 ساعة أثناء نافذة نسخ = فقدان الـ off-site).
3. **استرداد يدوي**: استرجاع نسخة شهرية قديمة من القناة عملية يدوية (تنزيل
   من القناة)، لا آلية آلية. مع N deployments، هذا عنق زجاجة تشغيلي.
4. **لا drill من الـ off-site**: drill الأسبوعي (restore_drill.sh) يقرأ النسخة
   المحلية فقط — سلسلة الـ off-site (تنزيل → تحقق → استعادة) غير مُختبَرة.

## القرار

**مخزن S3-compatible (عبر rclone) هو الوجهة المعتمدة (authoritative) للنسخ
الاحتياطية خارج الموقع.** Telegram يبقى كـ immediate secondary + قناة الإشعار.

التنفيذ (PLAN_V4 §Phase C):

- **rclone** مُثبَّت في sidecar الـ backup (ops/backup/Dockerfile، إصدار مُثبَّت
  per R7). الـ remote يُموَّد من **env vars فقط** (rclone env-config mode:
  `RCLONE_CONFIG_<NAME>_*`) — لا يوجد ملف `rclone.conf` يحمل أسراراً على القرص
  (R11-cloud extension).
- **cloud_sync.sh** (ops/cloud/) يرفع الـ artifact المُشفَّر + التوقيع إلى
  `<remote>:<bucket>/backups/<tier>/` بعد التشفير (encrypt-then-upload — R11).
- **backup.sh v6** يستدعي cloud_sync.sh بعد رفع Telegram، ويكتب مصفوفة
  `"targets":{"telegram":"ok|failed|skipped","cloud":"ok|failed|skipped"}` في
  `backup_state.json`.
- **restore_drill.sh --source cloud|local**: drill الأسبوعي يتنزّل أحدث نسخة
  daily من السحابة (افتراضي عند التفعيل) ويتحقق منها → يُثبت أن سلسلة
  الـ off-site قابلة للاستعادة.
- **الاحتفاظ per-tier** (7/28/180 يوم) في السحابة يطابق المحلي، عبر
  `rclone delete --min-age`.
- **cloud_state.json**: names/sizes/modtimes فقط (R11-cloud)، يُقرأ من الـ bot
  read-only للوحة الإدارة و `/metrics` و الـ watchdog.

### مصفوفة الحالة (status matrix)

| Telegram | Cloud | final status | rationale |
|----------|-------|--------------|-----------|
| ok | ok | `ok` | كلا الوجهتين نجحتا |
| ok | failed | `failed` | السحابة هي الوجهة المعتمدة — فشلها = فشل |
| failed | ok | `ok-with-warning` | Telegram ثانوي الآن؛ السحابة OK |
| failed | failed | `failed` | كلاهما فشل |
| ok | skipped | `ok` | السحابة معطّلة (BACKUP_CLOUD_ENABLED=false) — سلوك v3 |
| failed | skipped | `failed` | Telegram فشل وحده (سلوك v3) |
| skipped | skipped | `ok` | local-only (لا GPG recipient) — سلوك v3 |

**Fail-closed**: `BACKUP_CLOUD_ENABLED=true` مع config مكسور → خروج فوري عند
بدء التشغيل (R-C6). الوجهة المعتمدة لا تُتخطَّى أبداً بصمت.

## المزوّدون المدعومون

أي مزوّد S3-compatible (rclone `type=s3`):
- **Cloudflare R2**: لا رسوم خروج، مثالي للنسخ الاحتياطية.
- **Backblaze B2**: رخيص، S3-compatible.
- **AWS S3**: المعيار.
- **MinIO**: self-hosted، يُستخدم في CI (Phase F) كبدل اختبار.

## المخاطر المقبولة وإعادة الزيارة

- **طرف ثالث جديد**: السحابة تُدخِل طرفاً ثالثاً في نموذج التهديد. مُخفَّف
  بـ: التشفير قبل الرفع (R11-cloud: GPG encrypt + detached-sign BEFORE upload)،
  IAM key بقراءة/كتابة على prefix واحد فقط، ولا أسرار على القرص (env-config).
- **تكلفة التخزين**: تعتمد على المزوّد وحجم البيانات. R2 (لا رسوم خروج) أو B2
  (رخيص) موصى به. الـ runbook (docs/runbooks/offsite-cloud.md) يوثّق التقديرات.
- **تعقيد التشغيل**: إعداد bucket + IAM key + env vars خطوة إضافية على
  الإطلاق. مُخفَّف بـ: provisioning kit (Phase G)، runbook واضح، وفشل صريح
  عند config مكسور (R-C6).

**محفّز إعادة الزيارة**: أي تغيير في سياسة الاحتفاظ، أو تجاوز حجم monthly
لمستوى التسعير.

## النتائج

- **إيجابية**: الوجهة المعتمدة بلا سقف 50 MB؛ drill من السحابة يُثبت
  الاستعادة خارج الموقع؛ احتفاظ per-tier آلي؛ هوية deployment في cloud_state.
- **سلبية**: خطوة إعداد إضافية (bucket + key + envs)؛ اعتماد على rclone في
  الـ sidecar؛ مراقبة إضافية (cloud staleness gauge + watchdog check).

**مرتبط**: `ops/cloud/cloud_sync.sh` (التنفيذ)، `ops/backup/backup.sh` v6
(الـ targets matrix)، `ops/backup/restore_drill.sh` (--source cloud)，
`monitoring/backup_metrics.py` (cloud gauges)، `scheduler/watchdog_jobs.py`
(cloud staleness check)، `docs/runbooks/offsite-cloud.md` (runbook)，
ADR-0015 (مُلغى جزئياً)، ADR-0017 (sidecar ينفِّذ الرفع).
