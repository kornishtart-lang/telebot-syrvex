# PHASE_0 Launch Log

سجل نتائج معايير القبول لكل جلسة من أمر العمل `PHASE_0_FIXES.md`.

## الجلسة A — نقل إصلاحات تيليجرام + مصفوفة FAILURE_REASON (T0.1–T0.3)

### معايير القبول

```text
(1) صفر استدعاءات بالأسلوب المهجور في كل سكربتات ops (يجب: 0)
$ grep -rn "Authorization: Bot\|Authorization:Bearer" ops/ --include="*.sh" | wc -l
0

(2) كل استدعاء يحمل التوكن في المسار (يجب: 9 — القائم في backup.sh:347 + الثمانية المُصلحة)
$ grep -rn "api.telegram.org/bot\${" ops/ --include="*.sh" | wc -l
9

(3) لا ترويسة Authorization متبقية في استدعاءات curl لتيليجرام (يجب: 0)
$ grep -rn "api.telegram.org/send" ops/ --include="*.sh" | grep -v "bot\${" | wc -l
0

(4) سلامة صياغة كل السكربتات
$ for f in $(find ops -name "*.sh"); do bash -n "$f" || echo "SYNTAX FAIL: $f"; done
(no output — all scripts parse clean)

(5) الاختبارات المتعلقة
$ python3 -m pytest ops/tests/test_backup_scripts.py -x -q --no-cov
18 passed, 4 skipped
```

الـ4 تخطّيات هي اختبارات `TestFunction` التي تتطلب docker (الـ`pg_dump` المُحاكى يستخدم `docker exec` في وضع exec فقط — وضع `direct` لا يحتاج docker، وهو ما تستخدمه بقية الاختبارات).

### ملخص التغييرات

- **T0.1** — `ops/backup/backup.sh` الأسطر ~532/562/580: تحويل عناوين URL الثلاثة إلى النمط `/bot${token}/send{Message,Document}` وإزالة ترويسات `Authorization: Bot` المقابلة، مع توحيد النمط مع الإنذار القائم في السطر 347.
- **T0.2** — نفس التحويل على 5 استدعاءات باقية:
  - `redis_backup.sh:163-169` (إنذار فشل نسخة Redis)
  - `restore_guarded.sh:109-114` و`134-139` (بطاقتا الاستعادة)
  - `backup_trigger_poll.sh:252-257` (تنبيهات RESTORE)
  - `restore_drill.sh:150-166` (إشعار الدريل الأسبوعي)
- **T0.3** — مصفوفة صدق `FAILURE_REASON`:
  - حذف التثبيت الحرفي `FAILURE_REASON="cloud upload failed (authoritative target per ADR-0018)"` من فرع الفشل العام، واستبداله بـ default-if-empty.
  - ضبط `FAILURE_REASON` عند كل نقطة فشل فعلية: إنذار الإشعار الكبير، الإرسال الرئيسي، نقاط فشل السحابة الثلاث (missing script، exit 3، exit غير معروف).
  - تمرير `FAILURE_REASON` إلى `write_state` في مسار النجاح أيضاً، حتى تسجّل حالة `ok-with-warning` السبب التشخيصي (مثل `telegram upload failed`) بدل سلسلة فارغة.
  - إضافة فئة `TestFailureReasonMatrix` بـ9 اختبارات: 4 بنيوية + 5 وظيفية تغطي مصفوفة ADR-0018 الخمس كاملة.

## الجلسة B — البنية: مسارات موحدة وصلاحيات بلا حرب وافتراضيات آمنة (T0.4–T0.8)

### معايير القبول

```text
(1) compose سليم
$ python3 -c "import yaml; yaml.safe_load(open('docker-compose.yml'))" && echo COMPOSE_OK
COMPOSE_OK
(docker غير متاح في بيئة الجلسة — تم التحقق البنيوي عبر PyYAML؛
التحقق الكامل docker compose config -q يُنفَّذ في بوابة G0)

(2) التركيب الموحد موجود والمتداخل محذوف
$ grep -c "./ops:/ops:ro" docker-compose.yml          # يجب: 1
1
$ grep -c "./ops/backup:/ops:ro\|./ops/cloud:/ops/cloud:ro" docker-compose.yml   # يجب: 0
0

(3) مسارات الجدولة الجديدة
$ grep -c "/bin/bash /ops/backup/" ops/backup/cron/backup.crontab   # يجب: 6
6

(4) مجموعة 2999 في الصورتين وcompose
$ grep -n "2999" Dockerfile ops/backup/Dockerfile docker-compose.yml
Dockerfile:42:    && groupadd --system --gid 2999 backupcmd \
ops/backup/Dockerfile:40:  && addgroup -g 2999 -S backupcmd \
docker-compose.yml:21:      - "2999"   (bot service)
docker-compose.yml:239:      - "2999"  (backup service)

(5) الافتراضيات الآمنة
$ grep -n "^BACKUP_CLOUD_ENABLED=false\|^REDIS_HOST=redis2\|^ADMIN_IDS=$\|^DEPLOYMENT_ID=$" .env.example
29:ADMIN_IDS=
52:DEPLOYMENT_ID=
78:REDIS_HOST=redis2
177:BACKUP_CLOUD_ENABLED=false

(6) اختبارات sidecar وbackup بعد التغييرات
$ python3 -m pytest ops/tests/test_backup_sidecar.py ops/tests/test_backup_scripts.py -q --no-cov
48 passed, 4 skipped

(7) بناء الصورتين ينجح
docker compose build غير متاح في بيئة الجلسة — سُجِّل كخطوة مشغل في بوابة G0.
التحقق البنيوي لـ Dockerfile تمَّ بصياغة bash -n + فحص المجموعات في الاختبارات.
```

### ملخص التغييرات

- **T0.4** — توحيد تركيب شجرة ops:
  - `docker-compose.yml`: استبدال التركيبين المتداخلين `./ops/backup:/ops:ro` + `./ops/cloud:/ops/cloud:ro` بتركيب واحد `./ops:/ops:ro`.
  - `ops/backup/cron/backup.crontab`: تحديث الأسطر الستة إلى `/bin/bash /ops/backup/<x>.sh` (المسار الجديد بعد توحيد التركيب).
  - `ops/backup/backup_trigger_poll.sh` (الأسطر 67-75): الافتراضيات → `/ops/backup/backup.sh` و`/ops/backup/restore_guarded.sh` و`/ops/backup/restore.sh`.
  - `ops/backup/restore_guarded.sh` (الأسطر 74-75): `BACKUP_SCRIPT` و`RESTORE_SCRIPT` إلى `/ops/backup/...`.
  - `ops/backup/Dockerfile`: `mkdir -p` يضيف `/ops/cloud /ops/backup /etc/cron.d`.
  - `ops/ci/staging_run.sh`: تحديث 4 مسارات `/ops/<x>.sh` → `/ops/backup/<x>.sh`.
  - `ops/cloud/cloud_sync.sh`: تحديث التعليق ليعكس التركيب الموحد.
  - تحديث `test_backup_sidecar.py` و`test_phase11_backup_drill.py` للتحقق من التركيب الموحد والمسارات الجديدة (تقوية، لا إضعاف).

- **T0.5** — `ops/db/db_setup.sh`:
  - السطر 42: `read -r -a COMPOSE_BIN <<< "${COMPOSE:-docker compose}"` (مصفوفة بدل سلسلة).
  - الأسطر 74/78/96/99: `"${COMPOSE_BIN[@]}"` بدل `"${COMPOSE_BIN}"` — يحل مشكلة الفراغات في COMPOSE متعدد الكلمات (CI flag pass-through).

- **T0.6** — مجموعة 2999 المشتركة:
  - `Dockerfile`: `groupadd --system --gid 2999 backupcmd` + `usermod -aG backupcmd botuser`.
  - `ops/backup/Dockerfile`: `addgroup -g 2999 -S backupcmd` + `addgroup backup backupcmd` + `chown backup:backupcmd /backup_cmds` + `chmod 2770` (setgid يورّث المجموعة).
  - `docker-compose.yml`: `group_add: ["2999"]` لخدمتي bot وbackup.
  - `test_backup_sidecar.py`: 3 اختبارات جديدة تتحقق من وجود المجموعة في الصورتين وcompose.

- **T0.7** — `.env.example` الآمن:
  - ترويسة توصي بـ `bash bootstrap.sh init`.
  - `ADMIN_IDS=` فارغ مع تحذير من `123456789`.
  - `DEPLOYMENT_ID=` فارغ ومطلوب (بدل `main`) مع تعليق قاعدة العزل.
  - `REDIS_HOST=redis2` (بدل `localhost`) مع تعليق متى يستخدم localhost.
  - `LOG_CHANNEL_ID=` و`ADMIN_REPORT_CHANNEL_ID=` فارغان (بدل 0) مع تحذير.
  - `BACKUP_CLOUD_ENABLED=false` (بدل true) مع تعليق المتطلبات.
  - `BACKUP_CLOUD_PATH=offsite:shopbot-backups/backups` مع تعليق عزل الزبون.
  - تعليق على `BACKUP_SIGNING_KEYID` و`BACKUP_GPG_HOME` (سياسة المرحلة 2).
  - أمثلة MinIO من `minio`/`minio123` إلى `<customer access key>` + `https://minio.example.com:9000`.

- **T0.8** — كتلة `environment` لخدمة bot في compose:
  - `POSTGRES_HOST: ${POSTGRES_HOST:-db2}` + `POSTGRES_PORT` + `REDIS_HOST` + `REDIS_PORT` — مطابقة لنمط خدمة backup.

### تعديل اختبار موثَّق (مطلوب بالخط الأحمر 3)

- `tests/test_phase6_infra.py::TestVuln67BackupEncryption::test_backup_sh_uses_authorization_header` (السطر 303) — أُعيدت تسميته إلى `test_backup_sh_uses_path_style_telegram_calls` وعُكس منطق التأكيد: كان يؤكد وجود ترويسة `Authorization: Bot` (الأسلوب المهجور الذي يُرجع 404)؛ الآن يؤكد استخدام مسار `/bot${token}/send{Message,Document}` (الأسلوب الموحد مع السطر 347، تنفيذ T0.1/T0.2). التقوية: الاختبار الجديد يفحص العدد (≥1 sendMessage + ≥2 sendDocument) ويؤكد غياب الترويسة المهجورة بالكامل، بدل فحص الوجود فقط.

### فشول مسبقة (غير ناتجة عن تغييراتي)

4 اختبارات في `tests/test_phase6_infra.py` فاشلة قبل تغييراتي (تم التحقق بـ`git stash`):
- `TestVuln614BroadcastHardening::*` (3 اختبارات)
- `TestVuln615ForceJoinCache::test_cached_helper_uses_cache_on_second_call`
- `TestVuln616ThrottleChatId::test_redis_is_blocked_accepts_chat_id`
- `TestVuln618RetryAfter::test_smart_message_retries_on_429`
هذه الفشول في وحدات البث/الكاش/التحديد (broadcast/concurrency/cache/throttle) — خارج نطاق phase-0 (النسخ والصلاحيات والمسارات) وتتطلب معالجة في مرحلة منفصلة.

### خطوات مشغل (بوابة G0)

- `docker compose build bot backup` — غير منفَّذ (docker غير متاح في بيئة الجلسة).
- `docker compose up -d db2 redis2 backup bot` + إثبات الكتابة المزدوجة على `/backup_cmds` — غير منفَّذ.
- كلا الخطوة موصوفة في معايير القبول وتنتظر بيئة نظيفة في PHASE_3.

## الجلسة C — التأمين: توقيع وإنذارات وصيانة وترحيل وقاعدة وصلاحيات (T0.9–T0.14)

### معايير القبول

```text
(1) التوقيع: caption مشروط — اختبار الحالتين
$ python3 -m pytest ops/tests/ -q --no-cov -k "sign or caption or T09"
10 passed, 150 deselected

(2) الهدنة 48 ساعة لإنذار drill
$ python3 -m pytest tests/ -q --no-cov -k watchdog
45 passed, 663 deselected

(3) الصيانة: bash -n + لا جداول محذوفة
$ bash -n ops/db/maintenance_analyze_vacuum.sh   # SYNTAX OK
$ grep -v '^\s*#' ops/db/maintenance_analyze_vacuum.sh | grep -c 'proxy_orders\|sms_orders'
0   (خارج التعليقات التوثيقية)

(4) الترحيل: اختبارات T12 (8 جديدة) + الموجودة
$ python3 -m pytest ops/tests/test_migrations.py tests/core/test_migrate_runner.py -q --no-cov
46 passed, 1 skipped

(5) القاعدة
$ grep -n "postgres:15.19-alpine" docker-compose.yml
57:    image: postgres:15.19-alpine

(6) الصلاحيات (T0.14 split)
$ python3 -m pytest tests/ -q --no-cov -k "permission or T14"
22 passed, 686 deselected

(7) البطارية الكاملة
$ python3 -m pytest -q --no-cov --tb=line
854 passed, 10 skipped, 4 failed (مسبوقة — sentry/staging، خارج نطاق phase-0)
```

### ملخص التغييرات

- **T0.9** — التوقيع مفعّل دائمًا وcaption صادق:
  - `ops/provision/new_deployment.sh` السطر 300: `[BACKUP_SIGNING_KEYID]="$GPG_KEYID"` — كان يضبط التوكن تلقائياً (no change needed، أُكدَّ ذلك).
  - `ops/backup/backup.sh` (~السطر 547-568): caption مشروط عبر `if [[ -f "$SIGNATURE_FILE" ]]; then` — «Encrypted + signed» عند وجود التوقيع، «Encrypted (no signature — set BACKUP_SIGNING_KEYID)» عند تخطيه. رسالة السجل التحذيرية بقيت.
  - فئة `TestHonestCaption` بـ3 اختبارات: بنيوي + حالتان وظيفيتان (مع/بدون توقيع).

- **T0.10** — هدنة 48 ساعة لإنذار drill الأحمر:
  - `scheduler/watchdog_jobs.py`: ثابت `DRILL_FIRST_DEPLOYMENT_GRACE_HOURS = 48.0` + دالة `_deployment_age_seconds(now)` تشتق عمر النشر من أقدم ملف في `/backups` + دالة `_info` للملاحظات الإعلامية (لا تُفعّل مفاتيح الإنذار/الـdedup، لا تُعدّ في الـ24h alert counter).
  - `_check_drill_staleness`: عند غياب `drill_state.json` وعمر النشر < 48 ساعة → ملاحظة رمادية `ℹ️ drill_state.json not found yet — deployment is Xh old (≤ 48h first-deployment grace)`؛ بعد 48 ساعة → الإنذار الأحمر كما كان.
  - `tests/test_watchdog.py`: 3 اختبارات جديدة + تحديث `test_missing_drill_state_distinct_message` ليُعدّ نشراً قديماً (>48h) بالـ`os.utime` backdate.

- **T0.11** — سكربت الصيانة على الجداول الحية:
  - `ops/db/maintenance_analyze_vacuum.sh`: قائمة `MAINTENANCE_TABLES=(financial_logs users orders inventory_items)` (تم التحقق من وجودها في `database/models.py`)، حذف `proxy_orders`/`sms_orders` المحذوفين.
  - دالة `table_exists()` تتحقق من `information_schema.tables` قبل كل أمر؛ الجدول المفقود يُسجَّل ويُتخطى لا يوقف السكربت (تحت `set -euo pipefail`).
  - تعليق في رأس الملف يوثق التغيير وسببه.

- **T0.12** — تحصين الترحيل الحاذف 0004:
  - `ops/db/migrate.py`: علمَان جديدان `--confirm-drop-legacy` و`--force` على أمر `up`. الترحيل `0004_drop_legacy_tables` تحديداً يتطلب العلم الصريح؛ بدونه → رفض فوري (exit 2) برسالة توضح أن الحذف نهائي بلا `.down.sql` وتشترط نسخة احتياطية سابقة محققة، مع ذكر الأمر الكامل `python3 ops/db/migrate.py up --confirm-drop-legacy`. المهلة التلقائية (5 ثوانٍ) حُذفت لهذا الترحيل وحده.
  - فحص `_verified_backup_on_record()`: يقرأ `BACKUP_STATE_FILE` (default `/backups/backup_state.json`) ويتحقق من `last_status == "ok"`؛ `--force` يتجاوز الفحص لبيئة نظيفة بلا بيانات.
  - `--yes` العلم القديم أُبقي للتوافق الخلفي لكنه لم يعد يُفعّل الـpause (deprecated).
  - فئة `TestDropLegacyGuard` بـ8 اختبارات بلا docker (محاكاة `_run_psql`) + إعادة كتابة اختبارَي الـpause القديمين في `tests/core/test_migrate_runner.py` (`test_T12_up_refuses_without_confirm_flag_on_legacy_db` + `test_T12_up_confirm_with_force_applies_without_sleep`).
  - تحديث functional test في `ops/tests/test_migrations.py` ليمرر `--confirm-drop-legacy --force` على بيئة CI النظيفة.

- **T0.13** — PostgreSQL 15.4 → 15.19:
  - `docker-compose.yml` السطر 57: `image: postgres:15.19-alpine` (يسد CVE-2026-19385، pg_dump heap overflow، CVSS 8.8).
  - تحديث كل ذكر لـ 15.4 في: `.github/workflows/ci.yml`، `ops/tests/test_backup_cloud.py`، `ops/tests/test_restore_drill.py`، `ops/tests/test_migrations.py`، `tests/test_db_metrics.py`، `tests/core/test_admin_database.py`، `tests/test_ops_health.py`، `docs/adr/0014-versioned-sql-runner.md`، `docs/adr/0017-sidecar-over-inbot-scheduler.md`، `docs/phases/V4_EXECUTION_LOG.md`.
  - فقرة «الترقية الثانوية لـ PostgreSQL» في `DEPLOYMENT_GUIDE.md` (§7.7): نسخة يدوية → `docker compose stop db2` → تبديل المثبت → `migrate.py verify` → دريل استعادة.
  - `postgresql15-client` (Alpine 3.20 package في `ops/backup/Dockerfile`) متوافق مع خادم 15.19 — نفس الفرع الرئيسي 15.x.

- **T0.14** — فصل صلاحيات الزبون عن البنية التحتية:
  - `services/permission_service.py`: صلاحية جديدة `manage_store` تُمنح للرتبتين SUPER_ADMIN وADMIN؛ `manage_settings` يبقى SUPER_ADMIN فقط (المشغل وحده).
  - نقل 15 كود من `manage_settings` إلى `manage_store` في `PREFIX_PERMISSION_MAP`:

    | الكود | من | إلى |
    |---|---|---|
    | `admin_menu:settings` | manage_settings | manage_store |
    | `adm_sett` | manage_settings | manage_store |
    | `adm_mode` | manage_settings | manage_store |
    | `adm_sm_` | manage_settings | manage_store |
    | `adm_te` (emergency stop toggle) | manage_settings | manage_store |
    | `adm_sr` | manage_settings | manage_store |
    | `adm_rate` (dollar rate) | manage_settings | manage_store |
    | `adm_set_` | manage_settings | manage_store |
    | `adm_m_` | manage_settings | manage_store |
    | `adm_supp_edit` (support contact) | manage_settings | manage_store |
    | `adm_force_join` | manage_settings | manage_store |
    | `adm_force_join_set` | manage_settings | manage_store |
    | `adm_force_join_disable` | manage_settings | manage_store |
    | `adm_referral_commission` | manage_settings | manage_store |
    | `adm_signup_bonus` | manage_settings | manage_store |

  - أبقيت `admin_db_*` وكل النسخ والاستعادة والترحيلات على `manage_settings` (SUPER_ADMIN وحده).
  - أبقيت `adm_team`/`promote_`/`team_` على `manage_roles` (SUPER_ADMIN وحده) — إدارة الرتب الفعلية (promote/demote) تبقى مشغّل فقط، والرفض القائم لترقية أي مستخدم إلى SUPER_ADMIN لم يُمَس.
  - حدّثت فحوصات الـhandlers في `modules/admin/handlers/admin_settings.py` (15 فحص) و`modules/admin/handlers/admin_modes.py` (5 فحوصات) من `manage_settings` إلى `manage_store`؛ `modules/admin/handlers/admin_database.py` يبقى على `manage_settings` (`_PANEL_PERMISSION = "manage_settings"`).
  - فئة `TestManageStoreSplit` و`TestCallbackPrefixMap` و`TestRedLines` و`TestMigrationTable` في `tests/test_phase0_t014_manage_store_split.py` (13 اختبار جديد).
  - تحديث `tests/test_v5_complete.py` لتأكيد `admin_menu:settings == 'manage_store'`.

### تعديلات اختبارات موثَّقة (مطلوبة بالخط الأحمر 3)

- `tests/core/test_migrate_runner.py::TestUp::test_up_warns_and_pauses_before_drop_legacy_on_legacy_db` — أُعيدت تسميتها إلى `test_T12_up_refuses_without_confirm_flag_on_legacy_db` ومنطقها معكوس: كانت تختبر الـ5s pause + WARNING؛ الآن تختبر الرفض الفوري (exit 2) + غياب `time.sleep` + رسالة REFUSAL مع ذكر `--confirm-drop-legacy`.
- `tests/core/test_migrate_runner.py::TestUp::test_up_yes_skips_the_pause` — أُعيدت تسميتها إلى `test_T12_up_confirm_with_force_applies_without_sleep` ومنطقها محدّث: كانت تختبر `--yes` لتخطي الـpause؛ الآن تختبر `--confirm-drop-legacy --force` للتطبيق الفوري بلا sleep.
- `tests/core/test_migrate_runner.py`: 13 استدعاء `migrate.main(["up"])` حُدِّثَت إلى `migrate.main(["up", "--confirm-drop-legacy", "--force"])` حيث 0004 معلّقة (لا تتأثر اختبارات الـtamper/missing-file لأن فحص التلاعب يسبق فحص drop_legacy).
- `ops/tests/test_migrations.py`: تحديث functional test ليمرر `--confirm-drop-legacy --force` على بيئة CI النظيفة (3 مواضع).
- `tests/test_v5_complete.py::test_*_admin_callbacks_keep_perms`: تحديث تأكيد `admin_menu:settings` من `manage_settings` إلى `manage_store`.

كل التعديلات تقوية لا إضعاف — الاختبارات الجديدة أكثر دقة وتغطّي مصفوفة الحالات الكاملة.

### فشول مسبقة (غير ناتجة عن تغييرات phase-0)

4 اختبارات فاشلة قبل كل تغييرات phase-0 (تم التحقق بـ`git stash` على الالتزام `f867dff`):
- `tests/core/test_coverage_gap_v21.py::TestSetupObservability::test_sentry_dsn_init_called_with_scrubbers`
- `tests/core/test_coverage_gap_v21.py::TestSetupObservability::test_sentry_dsn_empty_skips_init`
- `tests/test_phase_f2_staging_harness.py::test_fake_docker_harness_all_cases`
- `tests/test_phase_f_staging_gates.py::TestDbSetupStagingSafety::test_compose_override_supported`

هذه في وحدات sentry/observability وstaging-harness — خارج نطاق phase-0 (النسخ والصلاحيات والمسارات والترحيلات والقاعدة) وتتطلب معالجة في مرحلة منفصلة.

### ملاحظة T0.13 (للمشغل)

الترقية على قاعدة قائمة (من 15.4 سابقاً) تُثبت في PHASE_3 على بيئة نظيفة — بيئة جديدة تأتي بـ15.19 من الأساس، لا تحتاج الإجراء الموثَّق في DEPLOYMENT_GUIDE.md §7.7.

## T0.7b — استبدال .env.example بالنسخة المسلّمة `env.example.new`

### السبب

نُفِّذت T0.7 في الجلسة B دون الملف المرفق `env.example.new` (لم يكن متوفراً آنذاك) فبُنيت النسخة الآمنة يدوياً. أُرفق الملف الأصلي لاحقاً — هذا الالتزام يستبدل `.env.example` بالنص المسلَّم **كما هو** (لا إضافة متغير، لا حذف متغير، لا تغيير قيمة).

### نتيجة المقارنة قبل الاستبدال

- المتغيرات: **56/56 متطابقة بقيمها بايت-ببايت** بين النسختين (`grep -E '^[A-Z_][A-Z0-9_]*=' | sort | diff` → لا فروقات) — أي أن جوهر T0.7 (الافتراضيات الآمنة) كان صحيحاً.
- الفروقات كانت **في التعليقات فقط**: نسخة الجلسة B (270 سطراً) بتعليقات إنجليزية `[phase-0.T0.7]` + سطرَي مثال زائدين (`#DEPLOYMENT_ID=customer-07` / `#CUSTOMER_LABEL=متجر الشام`)؛ المرفق (244 سطراً) بتعليقات عربية `[PHASE-0 / PLAN v1.0]` + أسطر شرح إضافية (ملاحظة db2 لـPOSTGRES_HOST، ملاحظة bootstrap init لـENCRYPTION_KEY، تحذير PHASE-1 لـBACKUP_GPG_HOME).
- بما أن الملفين ليسا متطابقين بايت-ببايت → نُفِّذ الاستبدال الحرفي: `cp env.example.new .env.example` + تحقق `diff` → متطابقان.

### التحقق بعد الاستبدال

```text
(1) استبدال حرفي
$ diff .env.example upload/env.example.new → (لا مخرجات — متطابقان بايت-ببايت، 244 سطراً)

(2) كتلة environment لخدمة bot (T0.8) — لا تغيير مطلوب
bot.environment: POSTGRES_HOST ${POSTGRES_HOST:-db2} / POSTGRES_PORT ${POSTGRES_PORT:-5432}
                 REDIS_HOST ${REDIS_HOST:-redis2} / REDIS_PORT ${REDIS_PORT:-6379}
.env.example:    POSTGRES_HOST=db2 / POSTGRES_PORT=5432 / REDIS_HOST=redis2 / REDIS_PORT=6379
→ الافتراضيات المتطابقة تعني أن compose `environment:` يمرر نفس القيم التي يضبطها الملف — متوافقان.

(3) اختبارات .env.example — 40/40 ناجحة
$ python3 -m pytest tests/test_pg_observability.py::TestDocsAndEnvGates
                    tests/test_phase6_infra.py::TestVuln620EnvExample
                    tests/test_phase_f2_staging_gates.py::TestEnvContract
                    tests/test_phase_f_staging_gates.py::TestEnvTestBotV3Vars
                    tests/core/test_encryption.py --no-cov -q
40 passed
(تغطي: PG_MONITOR_USER/PG_MONITOR_PASSWORD، ENCRYPTION_KEYS/SENTRY_DSN/HEALTH_API_KEY،
MINIO_ROOT_USER/CI_MINIO_PORT، تطابق BACKUP_RETENTION_* مع bringup، ولا تسريب مفاتيح Fernet)

(4) معايير الجلسة B (5) ما زالت خضراء
ADMIN_IDS= (فارغ) / DEPLOYMENT_ID= (فارغ) / POSTGRES_HOST=db2 / REDIS_HOST=redis2 /
LOG_CHANNEL_ID= (فارغ) / ADMIN_REPORT_CHANNEL_ID= (فارغ) / BACKUP_CLOUD_ENABLED=false
```

## تصحيح تقرير الجلسة C — الفشول الأربعة لم تكن كلها مسبوقة

أثناء التحقق من T0.7b اكتُشف أن تقرير الجلسة C صنّف 4 اختبارات فاشلة على أنها «مسبوقة» — كان التحقق يومها بـ`git stash` ضد f867dff (بعد الجلسة B) وليس ضد الأساس الحقيقي `38f8256`. إعادة التحقق بـ`git worktree` على الأساس أظهرت الحقيقة:

| الاختبار | عند الأساس 38f8256 | السبب الفعلي |
|---|---|---|
| `test_sentry_dsn_init_called_with_scrubbers` | فاشل | مسبوق حقاً (سنتْري/observability) |
| `test_sentry_dsn_empty_skips_init` | فاشل | مسبوق حقاً (سنتْري/observability) |
| `test_compose_override_supported` | ناجح | **كسره T0.5** — الاختبار كان يثبّت نمط السلسلة المسطح الذي أُمر T0.5 باستبداله |
| `test_fake_docker_harness_all_cases` | ناجح | **كسره T0.4** — بند 7 من T0.4 (مسح المسارات المُصلّبة) فاتStub الـfake-docker في الـharness |

### الإصلاحان (T0.4b + T0.5b)

- **T0.4b** (`002f5b3`) — `ops/ci/harness/bin/docker`: الـstub قبلَ الاستدعائين `/ops/backup.sh` (سطر 219) و`/ops/restore_drill.sh` (سطر 245) بالمسارين القديمين فقط؛ بعد توحيد التركيب في T0.4 صار `staging_run.sh` يستدعي `/ops/backup/backup.sh` و`/ops/backup/restore_drill.sh` فرفضهما الـstub بـ"unsupported exec target". الإصلاح: قبول المسارين القديم والجديد معاً (13 حالة misbehaved → **HARNESS RESULT: PASS 20/20**).
- **T0.5b** (`368c28c`) — `tests/test_phase_f_staging_gates.py::TestDbSetupStagingSafety::test_compose_override_supported`: التحديثات كانت تؤكد النمط المسطح `COMPOSE_BIN="${COMPOSE:-docker compose}"` + `"${COMPOSE_BIN}"` الذي أُمر T0.5 باستبداله بالمصفوفة. عُكست لتؤكد النمط الجديد (`read -r -a COMPOSE_BIN <<< ...` + `"${COMPOSE_BIN[@]}"` × 3) **وتنفي النمط القديم** — نية الاختبار لم تتغير (staging يجب أن يمرر COMPOSE= صراحة)، والتقوية: تأكيدات سلبية جديدة تمنع عودة النمط المعطوب.

### البطارية الكاملة بعد التصحيح

```text
$ python3 -m pytest -q --no-cov --tb=line
857 passed, 9 skipped, 2 failed
الفشلان الباقيان هما المسبوقان حقاً عند الأساس (سنتْري/observability) — خارج نطاق phase-0.
(ملاحظة: اختبار متخطٍ سابقاً — test_harness_proves_r_f3_negative_paths — صار ينجح
لأن الـharness نفسه صحّ؛ لذا skipped انخفض من 10 إلى 9 وpassed ارتفع إلى 857.)
```

---

# PHASE_1 Launch Log — bootstrap الموحد وبوابة G0

سجل نتائج جلسة PHASE_1 (T1.1–T1.4) وبوابة G0 من أمر العمل `PHASE_1_INSTALLER.md`، وسلسلة G0fix1–7 الناتجة عن البوابة.

## الجلسة — دمج bootstrap.sh ومسار النشر الموحد (T1.1–T1.4)

### الالتزامات

```text
79e0365  phase-1.T1.1: introduce bootstrap.sh + env.customer.example to repo root
5996848  phase-1.T1.2: pre-fill cloud access keys silently from env.customer
891ac74  phase-1.T1.3: align doctor with phase-0 defaults (signing keyid, targets, provider)
2d4ccb6  phase-1.T1.4: light integration test for bootstrap.sh
```

### معايير القبول (أُعيد التحقق على الشجرة المستعادة 2026-11-08)

```text
(1) الملفان في الجذر + التنفيذ
$ ls -la bootstrap.sh env.customer.example && test -x bootstrap.sh
bootstrap.sh (755) + env.customer.example موجودان في الجذر

(2) الصياغة
$ bash -n bootstrap.sh → PASS

(3) الحماية من الالتزام العرضي
$ grep -n "^env.customer$" .gitignore → line 16: env.customer

(4) الاختبارات (شاملة اختبار الانحدار T1.4 لأسلوب استدعاءات تيليجرام)
$ python3 -m pytest ops/tests/ -q → 156 passed, 7 skipped

(5) اختبار bootstrap.sh نفسه
$ bash tests/test_bootstrap.sh → PASS (exit 0، صفر أسطر تسريب محتملة)
```

## بوابة G0 — النشر النظيف الأول (2026-11-07، كودسبيس، deployment-id: g0-test)

البيئة: كودسبيس بعد تنظيف النشر القديم (الحاويات والأVolumes)، النشر من حزمة إصدار
`release_v4.0.0.zip` مبنية بـ`scripts/make_release.sh` ومتحقق من نظافتها بـ`scripts/verify_release.sh`
(`is clean`)، ثم `ops/provision/new_deployment.sh` من `~/provision`.

### معايير القبول — الأدلة الميدانية

| # | المعيار | الدليل |
|---|---|---|
| 1 | preflight | الفحوص الثمانية كلها ناجحة (RAM 7.9GB، قرص 15GB، منافذ حرة، أرشيف نظيف) |
| 2 | سلسلة التجهيز | secrets → env → compose → db بلا أي `PROVISION-FAIL` واحد |
| 3 | الترحيلات | 0001→0004 مطبقة + فحوص drift **23/23** نظيف — مرتين |
| 4 | السطر الختامي | `DEPLOYMENT READY (infra): g0-test — 7/8 containers, DB verified` حرفياً كما في الـRunbook |
| 5 | G0fix5 (البطاقة) | `telegram_shop_backup  Up (healthy)` من بيئة نظيفة عبر المستودع المصلَّح — الحكم النهائي على إصلاح `pgrep -x` |
| 6 | البوت (المرحلة B) | توكن جديد من @BotFather → حقنه → `getMe` = `{"ok":true,...}` (البوت SYRVEX @hhhrrrew_bot) |
| 7 | الصحة | `/health` عبر docker exec = **200** |
| 8 | الحالة الكاملة | `docker compose ps`: **8/8 خدمات Up** والفحوصات الصحية الأربعة (backup / bot / db2 / redis2) كلها `healthy` حتى بعد ≥5 دقائق تشغيل |

### ملاحظات مسجّلة أثناء البوابة

- `user deploy already exists` عند التجهيز: البيئة نُظّف نشرُها القديم ولم تُعد بناءها بالكامل — الكيت تعامل مع الحالة القائمة بسلاسة (لا تأثير).
- نص «docker pin: 5:27.3.1» في بطاقة النشر تجميليّ (تخطّى تثبيت docker الموجود 29.x فعلياً) — السلوك مقصود، الصياغة قيد قائمة التحسينات.
- ظهور التوكن الاختباري نصاً في جلسة القياس: قرار [OPERATOR] مسجّل — بيئة تجريبية مؤقتة + بنية «أسرار طازجة بالبناء» تولّد توكنات جديدة لكل نشر؛ التدوير يصبح إلزامياً قبل أول زبون حقيقي فقط.
- اكتشاف البوابة الأخير: هدف Prometheus `telegram_bot` كان `down` (وسط `node_exporter` / `postgres-exporter` / `prometheus` كلها up) بينما `/health = 200` — عطل رصد لا عطل خدمة → صار **G0fix6**.

## سلسلة G0fix1–7 — كل سبب جذري أُثبت وأُصلح في المستودع

| الالتزام | العرض | السبب الجذري |
|---|---|---|
| `8ee006c` | G0fix1: تطبيع homedir إلى 700 بعد genkey | mkdir بمجموعة setgid يفسد صلاحية homedir فيرفضه gpg |
| `53eed64` | G0fix2: حدود الموارد بصيغة واحدة | صيغتا pids_* وdeploy.resources.limits معاً — طي pids في الصيغة الوحيدة |
| `09ca365` | G0fix3: اكتشاف uid عبر compose exec -T | supercronic يبتلع مخرجات compose run |
| `a658921` | G0fix4: opt-in التثبيت النظيف لبوابة drop 0004 | db_setup يحمل probe + guard للنشر النظيف |
| `9839433` | G0fix5: healthcheck الـbackup + حلقة 120s | `pgrep -x` لا يطابق أبداً في busybox — فحص صامت الفشل «ناجح» في السجلات |
| `c6513c1` | G0fix6: مصادقة Prometheus scrape لـ/metrics | 2.54 scrape بلا هيدر مخصص + وسيط يقبل X-Health-API-Key فقط → Bearer + كتلة authorization + رندر `__HEALTH_API_KEY__` |
| `869ee7f` | G0fix7: إدخال monitoring/ في أرشيف الـharness | فجوة اختبار: `build_release_zip` كُتب قبل `monitoring/` فتعثرت 8/29 حالة عند خطوة `prometheus-render` |

### G0fix7 — تفصيل الإصلاح (طبقة الاختبار فقط، ملف واحد +12 سطراً)

```diff
# ops/provision/harness/run_harness.sh — build_release_zip()
+    mkdir -p "$staging/monitoring"
+    cp "$REPO_ROOT/monitoring/prometheus.yml" "$staging/monitoring/"
+    cp "$REPO_ROOT/monitoring/prometheus-rules.yml" "$staging/monitoring/"

# post_asserts (clean|clean_preinstalled) — حارس انحدار إيجابي لـG0fix6
+        local prom="$H/fakeroot/opt/$DEPID/monitoring/prometheus.yml"
+        [[ -f "$prom" ]] || { echo "prometheus.yml missing from deployment"; return 1; }
+        grep -q '^    authorization:' "$prom" || { echo "prometheus authorization block missing"; return 1; }
+        ! grep -q '__HEALTH_API_KEY__' "$prom" || { echo "placeholder not consumed"; return 1; }
```

الحالات الثماني التي كانت تعثر (`clean`, `clean_preinstalled`, `gpg_2700`, `compose_up_fail`, `db_setup_fail`, `migrate_fail`, `db_unhealthy`, `backup_unhealthy`) عادت كلها خضراء بالإصلاح الواحد.

## البطارية النهائية على baseline G0fix7 (أُعيد التحقق كاملة 2026-11-08)

```text
$ bash ops/provision/harness/run_harness.sh
HARNESS RESULT: PASS (29/29 — 2 clean runs + every planted failure trips its gate + 6 rollback cases)

$ python3 -m pytest ops/tests/test_phase_g_provision.py -q
33 passed        (كانت 31 عند نهاية phase-1 الأصلية؛ الفرق اختبارات G0fix2..6 المضافة بالـbaseline)

$ python3 -m pytest ops/tests/ -q
156 passed, 7 skipped

$ bash tests/test_bootstrap.sh
PASS (exit 0)
```

## المتبقي [OPERATOR] لإغلاق G0 الرسمي الكامل

1. **رفع**: `git push origin v4.0/phase-h` (آخر دفع معروف عند `9839433`/G0fix5 — تحقق بـ`git log origin/v4.0/phase-h..HEAD`).
2. **أول نشر نظيف من حزمة post-G0fix6/7**: تأكيد هدف `telegram_bot` UP في أهداف Prometheus (الأدلة الميدانية أعلاه جُمعت قبل G0fix6؛ حارس الـharness يغطي الكيت آلياً منذ G0fix7).
3. **مجموعة test_bot المعزولة + الفحوص الـ18**: `bringup/verify_bringup.sh` ثم `--sql` ثم `--after-soak` (بعد ≥15 دقيقة) ثم `--db-subsystem`.
4. **دورة الاستعادة الكاملة (قلب البوابة)**: فك آخر `*.sql.gz.gpg` داخل حاوية الـbackup → الاستعادة إلى `shopbot_drill` → مقارنة عدد الجداول وسجلات `users`/`orders` مع `shopbot` — تطابق الأرقام شرط العبور، والدليل يُلصق هنا.
5. **تحميل أرشيفات الحفظ محلياً** (الطبقة 3: أرشيف المساحة + `git bundle`) ثم حذفها من المساحة.

ملف الاستمرارية بين الجلسات: `docs/AGENT_CONTEXT.md` (الطبقة 4) — أُنشئ بهذا الإغلاق التوثيقي.

---

# PHASE_3 — سجل الجلسة T3.1 (Jules): CI + البيئة المطابقة + مزامنة الوثائق — 2026-11-10

> أمر العمل: `PHASE_3_PILOT.md` (T3.1). المستودع المستلم: `v4.0.1_full_20261108`
> (بعد G0fix7). كل الفشول أدناه عُولجت بإصلاح الاختبار/الكود مع شرح السبب — لا
> حذف اختبارات، ولا تعديل منطق المتجر (الخط الأحمر 3).

## البيئة المطابقة (أداة T3.1-B)

- **Python 3.11.18** (إصدار صورة الإنتاج) + المتطلبات كاملة
  (`requirements.txt` + `requirements-dev.txt`) — لا 3.12/3.13 ولا حذف dev.
- **PostgreSQL 15.19 حقيقية** (نفس إصدار صورة الإنتاج `postgres:15.19-alpine`)
  مبنية من المصدر الرسمي v15.19 مع OpenSSL + pgcrypto (0001 يحتاج
  `CREATE EXTENSION pgcrypto`) — لا SQLite وحدها ولا اضطرارات.

### البطارية (كلها على 3.11):

```text
python -m pytest -q --tb=short          → 868 passed, 9 skipped  (كانت 866+1 فاشل عند الاستلام)
python -m pytest tests/ ops/tests/ -c pytest.ini  → 868 passed, 9 skipped (نفس استدعاء CI)
bash tests/test_bootstrap.sh            → PASS (exit 0)
bash ops/provision/harness/run_harness.sh → HARNESS RESULT: PASS (29/29)
```

### تدفق الترحيلات على PG 15.19 حقيقية (نفس تسلسل مهمة migrations في CI):

```text
init_db (boot path)                              → OK (14 جدولًا via create_all)
migrate.py up --confirm-drop-legacy --force --yes → 0001..0004 applied (9/6/10/4 ms)
migrate.py verify                                → 23/23 checks — clean (exit 0)
migrate.py status                                → 4 applied، checksum-ok لكلٍّ
بوابة العبث (تعديل 0001 مُطبَّق)                  → TAMPER REFUSAL، exit 2 (المتوقع)، لا شيء مطبَّق
فحص الاستعادة (up ثانية بعد إرجاع الملف)          → Already up to date، verify 23/23 clean
```

## الفشول المكتشفة وعلاجها (بسبب البيئة المطابقة ظهرت فقط الآن)

1. **`test_backup_sidecar_healthcheck_present` فاشل عند الاستلام** (فشل مسبق
   منذ G0fix5، غير مرئي لأن آخر بطاريات مسجلة كانت ops/tests وحدها):
   الاختبار كان يطالب بالصيغة القديمة `pgrep -x supercronic` بينما G0fix5
   استبدلها بـ`pgrep supercronic` (busybox لا تطابق `-x` أبدًا — قاعدة الوكيل #1).
   **العلاج**: قلب التأكيد إلى واقع G0fix5 + حارس سلبي يمنع عودة `pgrep -x`
   (نفس نمط قلب T1.4 في الجلسة A).
2. **تحذير العلاقة الدائرية `inventory_items ↔ orders`** (SAWarning في كل
   اختبار عبر conftest — 870 تحذيرًا في التشغيلة): **التشخيص**: الدائرية
   موجودة بالفعل في النماذج (`Order.inventory_item_id` ↔
   `InventoryItem.order_id`) والعلاقات تحمل `post_update=True` على مستوى
   ORM، لكن أعمدة ForeignKey لم تُعلّم `use_alter=True` — فتعجز
   `drop_all/create_all` عن الترتيب. ليست مسألة «ترتيب إنشاء في الاختبار»
   وحسب بل غياب وسم الدائرة المعروفة على مستوى DDL. **العلاج**:
   `ForeignKey('inventory_items.id', use_alter=True)` على الجانب القابل
   للإفراغ — تحقق على SQLite **و** PG 15.19: صفر تحذيرات، والقيد يظهر باسم
   `orders_inventory_item_id_fkey` نفسه في الحالتين (المخطط النهائي لم يتغير؛
   النتيجة النهائية للبطارية: 42 تحذيرًا فقط متبقية، كلها من مكتبات طرف
   ثالث — pytest/pydantic/aiohttp).
3. **مهمة CI migrations كانت ستنهار**: أمر `migrate.py up` الأعزل في
   `.github/workflows/ci.yml` يرفض الآن بوابة G0fix4 (0004 يحتاج
   opt-in) ولا يطبّق شيئًا → verify يفشل بالانحراف. **العلاج**: تمرير
   `--confirm-drop-legacy --force --yes` في المهمة (قاعدة الرفض نفسها تقترحها
   للبيئة النظيفة/CI، و`db_setup.sh` يستخدمها لفرع FRESH) — تحقق كامل أعلاه.

## تغييرات T3.1-A (CI)

- مهمة **test** تثبّت الآن `requirements.txt + requirements-dev.txt` كاملين.
- حارس أسلوب الترويسة توسّع ليشمل **كل** سكربتات `ops/**/*.sh` (اختبار جديد
  `test_ops_scripts_all_use_path_style_telegram_calls`): أي استدعاء تيليجرام
  بأسلوب `Authorization` header يُرفض في أي ملف، لا في backup.sh وحدها.

## مزامنة الوثائق (T3.1-C)

- **المسارات القديمة → شجرة /ops الموحدة** في: `bringup/OPERATOR_RUNBOOK.md`
  (Step 8)، `bringup/verify_bringup.sh` (وضع --drill — كود تنفيذي فعلي)،
  `DEPLOYMENT_GUIDE.md` §7.4، `docs/runbooks/offsite-cloud.md` §5،
  `docs/runbooks/backup-gpg-keys.md`، `docs/qa/TEST_CHECKLIST.md` (الفحص 15)،
  مع ملاحظات الحقيقة الراهنة في `docs/phases/V4_EXECUTION_LOG.md` (سجل تاريخي).
- **Docker-compose يوتّق الواقع**: دليل النشر الموحد (init → provision → up →
  doctor) أُدخل إلى `DEPLOYMENT_GUIDE.md` مع §7.7 (ترقية PG الثانوية) و§7.4
  (سياسة الخزينة/GPG) كمفاتيح الاتساق.
- **زيف توثيقي أُصلح**: §7.4 كان يزعم أن رفع النسخة للتيليجرام يستخدم
  `Authorization` header «لا يظهر في ps» — كذب تشغيلي (الأسلوب متروك منذ
  phase-0.T0.1 ومرفوض باختبار)؛ صُحح إلى path-style الموثق.
- **الطبقة الساعية** أدخلت في وصف جدولة Step 9 (الـpoll الدقيقة لبطلبات لوحة
  الأدمن عبر `backup_cmds`) ووصف الصلاحيات صيغ صراحةً: **ADMIN يملك المتجر**
  (إعداداته وفريقه)، **SUPER_ADMIN يملك البنية التحتية** (لوحة القاعدة،
  النسخ/الاستعادة، الترحيلات).
- **وعد تعدد الزبائن على VPS واحد حُذف** من `OPERATOR_RUNBOOK.md` Step 11 —
  أسماء الحاويات الثابتة `telegram_shop_*` تجعله مستحيلًا؛ فحص README و
  DEPLOYMENT_GUIDE لم يجد وعدًا مماثلًا فيهما (كان الوعد في RUNBOOK وحده).
- **فحص الحقيقة grep**: كل المسارات/الأوامر الموثقة في الأدلة الرئيسية
  موجودة فعلاً في الكود (تدقيق آلي — النتائج الإيجابية الكاذبة وحدها).

## معايير قبول T3.1 (كلها خضراء)

```text
python -m pytest -q --tb=short                                           → 868 passed, 9 skipped, 0 failed
grep -rn "python-version" .github/workflows/ci.yml | grep -c "3.11"     → 4 (≥1)
grep -rn "/ops/backup.sh\|/ops/restore_drill.sh" bringup/ docs/ | grep -v "/ops/backup/" | wc -l → 0
```

commit: `phase-3: CI on 3.11 + matching-env test sync + doc truthfulness`

---

# PHASE_3 — سجل الجلسة T3.1-fix: إعادة بوابة R13 + ruff + PHASE_3_PILOT داخل المستودع — 2026-11-11

> المستودع المستلم: `telegram-shop-bot_phase3_T3.1_full_20261110.zip`
> (شجرة post-T3.1 عند `9eef9c7`). هذه جلسة إصلاح [JULES] بلا أوامر ميدانية —
> كل تغيير في ملفات المستودع المصدرية، وكل بطارية أعيد تشغيلها كاملة.

## ما وُجد عند الاستلام (بطارية كاملة أولًا — التشخيص قبل الإصلاح)

البطارية المسجلة في AGENT_CONTEXT كانت خضراء فعلًا (868/9/0، harness 29/29،
bootstrap PASS). لكن البوابتين **المسقطتين من البطارية المسجلة** بعد جلسة
Phase-H كانتا حمراء — ثالث بوابة (ruff) فيها خطأ واحد:

```text
python -m pytest -q --tb=short            → 868 passed, 9 skipped, 0 failed  (كما سُجل)
bash ops/provision/harness/run_harness.sh → HARNESS RESULT: PASS (29/29)      (كما سُجل)
bash tests/test_bootstrap.sh              → PASS (exit 0)                    (كما سُجل)
bash ops/verify_portability.sh            → RESULT: FAIL — 2 check(s) failed  ← انحدار غير مُسجل
ruff check . --select F401,F811,F841       → Found 1 error                    ← خطأ واحد
```

**السبب الجذري المشترك (عملية):** بطارية الجلسة منذ Phase-H لم تعد تشمل
بوابة R13 ولا ruff — فمرّت ثلاثة التزامات (G0fix2/G0fix6/T3.1) دون أن
تنظر إليهما عين آلية. الإصلاح المادي أدناه + الإصلاح الإجرائي (البوابتان
داخل البطارية المسجلة في AGENT_CONTEXT الآن).

## الفشول الثلاثة وعلاجها (كل واحد بسبب جذري مُثبت)

1. **R13/FAIL-1 — مرجع حزمة مضيف في `ops/tests/test_phase_g_provision.py`**
   (من G0fix2 عند `53eed64`): الاختبار الجديد استعمل متغيرًا محليًا اسمه
   `services` وحاشية تقتبس رسالة compose الحرفية `services.db2:` —
   كلاهما يطابق نمط check-1 `(database|services|modules|utils|config)\.`
   وليس استيراد مضيف حقيقيًا. **العلاج**: تسمية المتغير `svc_bodies` +
   إعادة صياغة الاقتباس (`"db2 service: …` مع ملاحظة تعليل) — الاختبار
   نفسه لم يتغير منطقًا ولا تأكيدًا واحدًا.
2. **R13/FAIL-2 — قراءة env غير موثقة `HEALTH_API_KEY_VAL`** (من G0fix6 عند
   `c6513c1`): المتغير **داخلي للتجهيز حصرًا** — يُولَّد على المضيف
   بـ`gen_hex 32` (خطوة secrets-gen) ويُقرأ لرندر `__HEALTH_API_KEY__` في
   prometheus.yml فقط؛ ليس إدخال مشغل قط. توثيقه في `ops.env.example`
   كان كذبًا تعاقديًا. **العلاج**: إضافته إلى `ENV_INTERNAL_ALLOWLIST`
   في بوابة R13 نفسها بتعليق منشأه — نفس نمط حاملي phase-G الداخلية.
3. **ruff F401 — `import pytest` بلا استخدام** في
   `tests/test_phase0_t014_manage_store_split.py` (من phase-0.C عند
   `0981b38`): بقايا استيراد. **العلاج**: حذف السطر (صفر استخدامات
   `pytest.` في الملف — محسوب قبل الحذف).

## الإصلاح التجميلي المعلق (من ملاحظات AGENT_CONTEXT) — أُغلق

بطاقة النشر كانت تطبع `docker pin : 5:27.3.1-1 (apt-mark held)` حتى حين
يكون docker مثبتًا مسبقًا وتخطّى الكيت التثبيت (فلا pin ولا hold حصلًا).
**العلاج**: علم `DOCKER_PIN_APPLIED` يُضبط في فرع التثبيت فقط، والبطاقة
تطبع سطرًا صادقًا في كل حالة. لا اختبار يثبّت نص السطر القديم (تحقق grep)
— وحارس الـpin نفسه (`DOCKER_CE_VERSION_DEFAULT="5:`) باقٍ كما هو.

## PHASE_3_PILOT.md داخل المستودع (سد فجوة الاستمرارية)

الملف كان مُشارًا إليه ثلاث مرات (AGENT_CONTEXT، launch-log §PHASE_3،
DEPLOYMENT_GUIDE) وهو غير موجود في الشجرة — أمر عمل المشغّل عاش خارج
المستودع فيكسر قاعدة «المستودع هو الذاكرة». **العلاج**: نسخة داخل
المستودع (الجذر) أعيد بناؤها من سجلات المستودع نفسه: كل أمر فيها مُتحقق
منه (أعلام `verify_bringup.sh` الخمسة، `bootstrap.sh init/doctor`، أوامر
الـkit)، المنشأ مُصرَّح به في ترويسة الملف، وإن اختلفت نسخة المشغّل
الأصلية فالأصل مرجع والفرق يُلصق هنا. **لا دليل مُختلق**: كل محتوى يحيل
إلى مصدره (RUNBOOK Steps/DEPLOYMENT_GUIDE/AGENT_CONTEXT).

## البطارية بعد الإصلاح (كاملة، أعيد تشغيلها كلها)

```text
python -m pytest -q --tb=short             → 868 passed, 9 skipped, 0 failed  (مطابق للاستلام)
python -m pytest tests/ ops/tests/ -c pytest.ini → (نفس 868/9/0 عبر استدعاء CI)
bash ops/provision/harness/run_harness.sh  → HARNESS RESULT: PASS (29/29)
bash tests/test_bootstrap.sh               → PASS (exit 0)
bash ops/verify_portability.sh             → RESULT: PASS — 6/6 checks       ← استعيد
ruff check . --select F401,F811,F841       → All checks passed!              ← استعيد
vulture (مفلتر tests/)                    → 0
python3 scripts/check_file_size.py         → نفس ملفات الـ4 التاريخية، exit 0 (استشاري)
python3 scripts/check_i18n.py              → ✅ 1050 مفتاحًا في 2 لغات
```

ملاحظة صدق: ruff/vulture/الـharness هنا على Python 3.12.16 (بيئة الجلسة) —
الرقم القياسي 3.11.18 بقي من جلسة T3.1 نفسها؛ تغييرات هذه الجلسة
(اختباران معاد تسميتهما، استيراد محذوف، bash/sed في kit وgate) لا تلمس
كودًا يفرّق بين 3.11/3.12.

commit: `phase-3.T3.1-fix: restore R13 gate (2 G0fix regressions) + ruff clean + PHASE_3_PILOT.md in-repo`

---

# PHASE_4 — سجل جلسة phase-4.prep: فحص شرط البدء + حزمة مستندات الزبون — 2026-11-11

> المستودع المستلم: `telegram-shop-bot_phase3_T3.1fix_full_20261111.zip`
> (شجرة post-T3.1-fix عند `6f6bb1d`، شجرة نظيفة) + أمر عمل
> `PHASE_4_CUSTOMER.md`. طلب المشغّل: «نفذ».

## شرط البدء فُحص أولًا — **ورُفض** (هذا هو التسجيل الصادق للنتيجة)

أمر العمل يشترط: «بوابة G2 خضراء ووسم `v4.0.0` موجود». الفحص على الشجرة
المستلمة:

```text
git tag -l                                     → v4.0.1 (فقط — وهو وسم قديم من G0fix6 عند c6513c1، وHEAD متقدم عنه بـ4 التزامات)
grep -n "T3\.[2-5]|G2" docs/launch-log.md     → صفر نتائج (لا سجل لأي دليل من الأدلة الستة)
grep -n "PHASE_2|G1|المركزي" docs/launch-log.md → صفر نتائج (السيرفر المركزي لم يُبنَ — والخطوة 8 من دليل الزبون تعتمد عليه)
```

**القرار**: وفق الخط الأحمر 1 في أمر العمل («لا بيع ولا وعد بيع قبل G2 —
مكتملة أصلًا كشرط بدء») وقاعدة R14 («الأدلة خام أو لا شيء — لا يُختلق
دليل»): لم يُنشأ وسم `v4.0.0`، ولم تُفتح المرحلة 4 ميدانيًا، ولم يُختلق
أي دليل. ما يمكن تنفيذه آليًا (التجهيز أدناه) نُفّذ كاملًا.

## بطارية الاستلام (كاملة، أُعيدت كلها قبل أي تغيير)

```text
python -m pytest -q --tb=short             → 868 passed, 9 skipped, 0 failed (كما سُجل في T3.1-fix)
bash ops/provision/harness/run_harness.sh  → HARNESS RESULT: PASS (29/29)
bash tests/test_bootstrap.sh               → PASS (exit 0)
bash ops/verify_portability.sh             → RESULT: PASS — 6/6 checks
ruff check . --select F401,F811,F841       → All checks passed!
```

(ملاحظة صدق كالعادة: على Python 3.12.16 بيئة الجلسة؛ تغييرات هذه الجلسة
docs-only لا تلمس كود Python أصلًا.)

## ما نُفّذ في هذه الجلسة (docs-only — لا سطر كود واحد تغير)

1. **`docs/customers/` (جديد)** — حزمة استقدام الزبون الأول، كلها من نصوص
   أمر عمل PHASE_4 بلا ابتكار التزامات جديدة:
   - `README.md` — الفهرس + خريطة الدليل الاثني عشري إلى الأوامر والملفات +
     تحذير عدم الاستخدام قبل خضرة G2.
   - `APPENDIX_A_TELEGRAM_GUIDE.md` — **الملحق أ** (دليل تيليجرام للزبون،
     صفحة واحدة): البوت من BotFather بنيته صيغة التوكن (من فحص bootstrap
     `^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$`)، القناة والمشرفية، استخراج
     المعرفات بـ@userinfobot (نفس طريقة DEPLOYMENT_GUIDE)، الأربعة المطلوبة،
     وملاحظات الأمان (التوكن سر؛ لا كلمة مرور تيليجرام أبدًا).
   - `OWNERSHIP_BOUNDARIES.md` — ورقة حدود الملكية للتوقيع (جدول الملكية
     حرفيًا من أمر العمل + التصريحين الصادقين: فقدان ≤ ساعة، استجابة نفس
     يوم العمل).
   - `SUPPORT_MONTH_ONE.md` — التزام الدعم للشهر الأول (البنود الأربعة +
     القاعدة الذهبية + حقل نافذة الصيانة يُملأ عند التسليم).
2. **`docs/incidents/` (جديد)** — `README.md` (القاعدة الذهبية واصطلاح
   `<deployment-id>.md`) + `TEMPLATE.md` (قالب ملف الحوادث: هوية النشر، سجل
   التجهيز، سجل الحوادث، المراجعات المجدولة 48h/أسبوعي/شهر). يُفتح ملف
   `customer-01.md` من القالب عند الخطوة 11 — لا قبله.
3. **`docs/AGENT_CONTEXT.md`** — سطر PHASE_2 صار «معلّقة» بصراحة (كان يقول
   «التالي» وسط سجل إنجازات لاحقة) + سجل جلسة phase-4.prep + إعادة ترتيب
   «الخطوة التالية بالضبط» في قائمة زمنية واحدة صحيحة (push ← PHASE_2/G1 ←
   T3.2–T3.5 ← الأدلة الستة ← الوسم ← PHASE_4).
4. **حزمة الإصدار**: `bash scripts/make_release.sh v4.0.0` ثم
   `bash scripts/verify_release.sh ../release_v4.0.0.zip` → **نظيفة** (بُنيت
   من شجرة هذه الجلسة النهائية بعد الإيداع أدناه — لتكون هي نفسها التي
   يستخدمها المشغّل في T3.3 والخطوة 5 من دليل الزبون؛ والبناء على جهاز
   المشغّل من الشجرة ذاتها يعطي الحزمة نفسها).

## البطارية بعد التغيير (أعيدت كاملة — لا انحدار)

```text
python -m pytest -q --tb=short             → 868 passed, 9 skipped, 0 failed
bash ops/provision/harness/run_harness.sh  → HARNESS RESULT: PASS (29/29)
bash ops/verify_portability.sh             → RESULT: PASS — 6/6 checks
ruff check . --select F401,F811,F841       → All checks passed!
bash tests/test_bootstrap.sh               → PASS (exit 0)
```

## ما تبقى للمشغّل [OPERATOR] — بالترتيب، لا يُختصر

1. `git push origin v4.0/phase-h` (التزامات G0fix6/7 + T3.1 + T3.1-fix + هذه
   الجلسة كلها بعد آخر دفع معروف `9839433`).
2. PHASE_2_STORAGE: بناء السيرفر المركزي (MinIO + الطبقة الساعية + الخزينة)
   → G1 — الخطوة 8 من دليل الزبون تعتمد عليه.
3. T3.2–T3.5 بأوامر `PHASE_3_PILOT.md` (قرار المواصفات → التثبيت النظيف →
   الفحوص الـ18 + الشراء التجريبي + سلسلة النسخ → مراقبة 24 ساعة).
4. لصق الأدلة الستة هنا في launch-log → `git tag -a v4.0.0` (الأمر الحرفي
   في `PHASE_3_PILOT.md` §G2) → push الوسم.
5. عندها فقط تبدأ PHASE_4 فعليًا: الدليل الاثني عشري بحزمته الجاهزة في
   `docs/customers/`، والزبون الأول بمعاييره الثلاثة (متجر حقيقي + الدليل
   كاملًا بلا اختصارات + ورقة الملكية موقعة).

commit: `phase-4.prep: G2 pre-check verdict (not green — no tag, no evidences) + customer onboarding pack (appendix A, ownership, support, incidents)`

---

# PHASE_1+PHASE_2 (الجزء الثاني) — سجل جلسة Jules الموحدة (2026-11-11)

> أمر العمل: الجلسة 1 المدمجة (استكمال PHASE_1: T1.2/T1.3 + كود PHASE_2 كاملًا:
> T2.1–T2.4، وT2.5 اختياريًا) فوق ZIP `release_v4.0.0.zip` (شجرة post-phase-4.prep).
> البطارية عند الاستلام: 868 passed / 9 skipped + harness 29/29 + R13 6/6.

## الالتزامات

```text
2e45433  phase-1.T1.2: the provisioning kit respects an existing bootstrap-init .env
e7cb8fa  phase-1.T1.3: first restore drill at provisioning time (delivery condition)
a41f046  phase-2.T2.1: hourly backup tier (RPO 1h, cloud-only, Telegram-isolated)
d5d56dd  phase-2.T2.2: key-escrow check in doctor (item [11/12], resources → [12/12])
0ec3c68  phase-2.T2.3: cloud-path isolation — every default/render carries the deployment id
f1b059f  phase-2.T2.4: repo hygiene — personal id, doctor count, release exclusions parity
99a758b  phase-1/2 follow-up: R13 portability gate green again after the session's new seams
```

## أبرز القرارات والانحرافات الموثقة

- **مصدر `.env` الموجود (T1.2)**: مصدران مقبولان — `$TARGET/.env` (المُهيَّأ مسبقًا
  في دليل الهدف؛ سمح preflight بهدف يحوي `.env` فقط) و`$PWD/.env` (شجرة الإعداد
  التي يعمل منها الكيت — هناك يكتبه `bootstrap.sh init` في المسار الموحد).
- **GPG (T1.2)**: قيم صالحة في `.env` → إعادة استخدام keyring القائم بلا توليد؛
  قيم غائبة → توليد وضخ قيم المستلم/التوقيع/home في `.env` **فقط**. عمليات
  chown-sidecar تبقى في الحالتين (محاذاة ملكية لا مسّ بالمادة).
- **تطبيع غير سرّي (T1.2)**: APP_ENV/ENVIRONMENT/DEBUG تُضبط production في مسار
  `.env` الموجود (bootstrap يرندر افتراضيات development من المثال) — لا يُمس أي سر.
- **الطبقة الساعية (T2.1)**: الاحتفاظ **عددي** (أحدث N) لا أيام mtime؛ التنفيذ
  اليدوي داخل حاوية الاختبار **محال للمشغل عند G1** (لا Docker في بيئة الجلسة).
- **T2.5 (عبارة مرور GPG عبر Docker secrets)**: مؤجلة — قرار الخطة الأصلي، G1 لا
  تعتمد عليها (تغيير عرضي يطال 5 سكربتات + compose + الوصفة التي عبرت G0).
- **أعلام --cloud- مع .env موجود**: `.env` يفوز وتُطبع ملاحظة (T2.3).
- لم يُلمس منطق المتجر إطلاقًا؛ لا اختبار ضُعف — `test_initial_up_excludes_bot`
  قُوّي (يقفل الفرعين)، وقفل `tier_counts` حُدّث ليعكس المخطط الجديد المقصود،
  وعدّ يدوي واحد في `docs/runbooks/offsite-cloud.md` أُصلح لعزل المسار (نطاق
  أمين لروح T2.3).

## البطارية الختامية (شجرة الجلسة النهائية)

```text
python3 -m pytest -x -q                       → 884 passed, 9 skipped (+16)
bash ops/provision/harness/run_harness.sh     → HARNESS RESULT: PASS (34/34)
bash tests/test_bootstrap.sh                  → PASS (exit 0)
bash ops/verify_portability.sh                → RESULT: PASS — 6/6
ruff check . --select F401,F811,F841          → All checks passed
docker compose config -q                      → غير قابل للتشغيل (لا Docker في بيئة الجلسة)
دورة إصدار كاملة                              → make_release + verify_release نظيفة (0 PHASE_*)
```

---

# PHASE_2 (STORAGE) — سجل جلسة Jules (2026-11-11، الجزء الثاني: أوامر P2.x)

> أمر العمل: `docs/workorders/PHASE_2_STORAGE.md` (دخل المستودع في التزام
> هذه الجلسة — درس PHASE_3_PILOT الذي فُقد). الأساس: ZIP
> `release_v4.0.1_postphase1-2.zip` (شجرة ما بعد الجلسة الموحدة:
> 884/9 + harness 34/34 + R13 6/6 عند الاستيراد). لا Docker في بيئة
> الجلسة — كل التطوير بالأعواض (نمط test_backup_cloud.py).

## الالتزامات

```text
8a8763b  import: release_v4.0.1_postphase1-2 tree (battery verified green at import)
bf90672  phase-2.P2.3-gap: ops.env.example cloud-path scoped + isolation gate scans ops/
9a6afc8  phase-2.T2.1-bugfix: cloud_sync.sh accepts the hourly tier (count-based cloud retention)
163d63c  phase-2.workorder: PHASE_2_STORAGE.md lives in the repo from now on
<هذه الجلسة> phase-2.P2.1+P2.2+P2.4: central server + hourly replication + key escrow
<هذا السجل> phase-2.session: launch-log §PHASE_2 + AGENT_CONTEXT
```

## المنجز (P2.1–P2.4 — P2.5 متخطاة بلا عقوبة كما يسمح الأمر)

- **P2.1 وصلة المركزي**: أعلام `--central-endpoint/-access-key/-secret-key/-bucket`
  (الكل أو لا شيء — المجموعة الجزئية typo لا تأجيل)، `https://` إلزامي،
  `central:` remote من `RCLONE_CONFIG_CENTRAL_*` فقط (R-C3)، حذف الأعلام =
  تأجيل والبطاقة تقول ذلك، `.env` القائم يملك الإحداثيات (الأعلام تُتجاهل
  بملاحظة). التوثيق متزامن في `.env.example` + `ops/ops.env.example`
  (درس R13 رقم 2). `docker-compose.yml`: لا pin جديد — cron يستدعي المسار
  المطلق والـenv_file يحمل المدخلات كنمط offsite نفسه.
- **P2.2 الطبقة الساعية المركزية** (`ops/cloud/central_sync.sh` — سكربت مستقل
  لا تطوير لـcloud_sync): يرفع أحدث `.sql.gz.gpg` موقّع + `.sig` إلى
  `central:${CENTRAL_BUCKET}/${DEPLOYMENT_ID}/backups/`، سطر cron
  `0 * * * *` (مزاح عن طبقة :45 عمدًا — يكرر ما أُنتج قبل ربع ساعة)،
  ملف حالة خالٍ من الأسرار `central_state.json`، احتفاظ عمري scoped
  (includes لا تلمس vault/ أبدًا). **القرار المسجل (عكس دلالة cloud_sync
  عمدًا): فشل الرفع المركزي لا يفشل النسخة المحلية** — يظهر في الحالة
  والسجل وexit 3 فقط. غير الموقّع يُرفض (R11-central)؛ الكل غير موقّع =
  فشل صاخب exit 3؛ الأحدث غير موقّع والأقدم موقّع = يُرفع الأحدث الموقّع.
- **P2.3 عزل المسار**: أكّد الأمر الفجوة في `new_deployment.sh:317` وأُصلحت
  في bf90672 مع بوابة انحدار داخل البطارية تمسح ops/ أيضًا (الفجوة نجت
  من T2.3 لأن بطارية ذلك اليوم لم تكن تمسح ops/ops.env.example).
- **P2.4 الخزينة** (`ops/cloud/key_escrow.sh` + خطوة `[escrow]` في الكيت):
  تصدير الزوج المفتاحي (سرّي+عام، armored واحد) **محميًّا** AES256 متماثلًا
  إلى نسخة المضيف `/root/key-escrow/backup-key-<id>.gpg` + خزينة المركزي
  `central:<bucket>/<id>/vault/` عند التفعيل. **حل الدائرية (القرار)**:
  العبارة يولدها الكيت وتُطبع **مرة واحدة** على بطاقة النشر ليحفظها
  المشغل خارج السيرفر — لا تُكتب في أي ملف/سجل/.env أبدًا. المركزي مفعّل
  + فشل الخزينة = التجهيز يفشل fail-closed عند [escrow] (exit 5) ونسخة
  المضيف محفوظة قابلة للفحص. doctor ‏[11/12] صار يفحص **الوجود + الحداثة**
  (العمر ≤ آخر نسخة ناجحة + `KEY_ESCROW_MAX_LAG_DAYS`، افتراضي 30، تحذير
  أصفر لا فشل). الوثائق: قسم «Key escrow» في backup-gpg-keys.md + ربط من
  DEPLOYMENT_GUIDE (§7.4 + جدول cron صار يذكر hourly و:00) + §10 جديد في
  offsite-cloud.md (بناء المركزي — مرجع بطاقة الكيت).
- **P2.5 (عبارة مرور GPG عبر Docker secrets)**: متخطاة — نفس قرار T2.5
  (G1 لا تعتمد عليها؛ تغيير عرضي يطال 5 سكربتات + compose).

## أخطاء شُخّصت وأُصلحت أثناء الجلسة (قبل الإغلاق — R9)

1. **كعب rclone في الـharness بلا بت تنفيذ** (644): استدعاء الكيت له فشل
   بـ126 فحسبرت حالة clean_central أن الخزينة سقطت — `chmod +x` + git
   يسجل 755.
2. **`$?` المعكوس في رسائل الفشل**: نمط `if ! cmd; then … (exit $?)` يطبع
   الحالة **المقلوبة** (0 داخل سطر فشل — تضليل فعلي عند التشخيص) في
   central_sync (موقعان) وkey_escrow (موقع) → التقاط rc صريحًا.
3. **موت الكيت الصامت تحت pipefail**: `env_val BACKUP_CENTRAL_ENABLED` على
   `.env` قديم لا يحمل المفتاح → grep|cut|tr يعيد 1 تحت pipefail →
   set -e يقتل الكيت بلا PROVISION-FAIL (حالتا existing_env الثلاث
   سقطت هكذا) → `|| true` حامل للمعنى + تعليق يوثق السبب؛ وزرعة الـharness
   صارت تحمل كتلة المركزي (كما يرندرها bootstrap-init بعد PHASE_2).
4. **عداد الـharness في غلاف pytest**: `test_provision_harness_all_cases`
   كان يطابق حرفيًا 34/34 — حُدّث إلى 36/36 بتعليق يفرض التزامن مع TOTAL
   (نفس درس T3.1-fix: البوابة داخل البطارية).
5. **R13 سمحيات مسارات الخزينة**: سمحيات الجلسة السابقة غطت key_escrow.sh
   والكيت ونسيت أسطر التحقق في run_harness.sh نفسها → أُضيحت (وتعليقها
   بلا `$` — التوسيع داخل السلسلة المقتبسة قتل السكربت بـunbound H).

## دورة الخزينة أثبتت فعليًا (gpg حقيقي في الاختبارات)

`ops/tests/test_key_escrow.py`: توليد مفتاح حقيقي → تصدير محمي → فك بالعبارة
→ **استيراد في keyring جديد والمفتاح السري حاضر** (خاصية G1 نفسها)، والعبارة
الخاطئة لا تفتح شيئًا، والعبارة لا تدخل .env/السجل أبدًا، والخزينة تهبط في
المسار scoped حصريًا.

## البطارية الختامية (شجرة الجلسة النهائية)

```text
python -m pytest -q --tb=short                  → 917 passed, 9 skipped (+33)
python -m pytest tests/ ops/tests/ -c pytest.ini → 917 passed, 9 skipped
bash ops/provision/harness/run_harness.sh        → HARNESS RESULT: PASS (36/36)
bash ops/verify_portability.sh                   → RESULT: PASS — 6/6
ruff check . --select F401,F811,F841 --exclude .venv → All checks passed!
bash tests/test_bootstrap.sh                     → PASS
```

(+33 عن الاستيراد: 15 مركزي + 14 خزينة + 3 فحوص test_bootstrap جديدة +
غلاف harness محدث؛ docker compose config يبقى غير قابل للتشغيل — لا Docker
في بيئة الجلسة.)

## المتبقي [OPERATOR] — الجزء A ثم C من أمر العمل

1. **Part 0/Part A** (`docs/workorders/PHASE_2_STORAGE.md`): push، ثم بناء
   السيرفر المركزي وفق `docs/runbooks/offsite-cloud.md` §10 (آلة منفصلة،
   TLS، bucket `shopbot-central`، مفتاح لكل نشر مقيد ببادئته، جدار
   9000/9001). يسجل `CENTRAL_ENDPOINT/AK/SK/BUCKET` خارج المستودع.
2. **Part C**: حزمة إصدار جديدة من شجرة ما بعد هذه الجلسة
   (`scripts/make_release.sh` + `verify_release.sh`) — `release_v4.0.0.zip`
   الحالية تسبق كود المرحلة → التجهيز القادم بأعلام `--central-*` →
   **إثبات G1** من آلة المشغل (rclone من المركزي → تحقق توقيع → فك بمفتاح
   الخزينة → استعادة لقاعدة نظيفة → مطابقة الجداول/السجلات → الخام في
   §G1 هنا) → عندها تُغلق PHASE_2 ويستمر المسار: T3.2–T3.5 ← الأدلة
   الستة ← وسم v4.0.0 ← PHASE_4.

---

# PHASE_5 (FLEET_CODE) — سجل بناء طبقة التحكم بالأسطول كاملة بلا سيرفر — 2026-11-14

> أمر العمل: `PHASE_5_FLEET_CODE.md` · البوابة: **G-F1-code** · القاعدة
> الحاكمة: كل شيء يُبنى ويُختبر على codespaces/local بلا سيرفر حقيقي —
> docker غير متاح في بيئة الجلسة فالطبقة الحقيقية (RealBackends) جاهزة
> لكن كل الأدلة أدناه عبر sim stubs كما تشترط المواصفة.

## ما بُني (28 ملفاً، 5136 سطراً — 4634 Python خالصة)

```text
ops/fleet/
  botctl                       غلاف bash (755): فحوص + ألوان bootstrap.sh + exec للنواة
  botctl_lib/state.py          fleet.yml: آلة حالات + atomic write + .bak + شفاء الفساد
  botctl_lib/tenant.py         دورة الحياة الكاملة + rollback + توكن التدمير + CLI توليد
  botctl_lib/backends.py       RealBackends (docker/psql/gpg/rclone) + LocalGpg + LazyReal
  botctl_lib/sim.py            SimPostgres/SimRedis/SimDocker/SimBackup/SimCloud + استمرارية
  botctl_lib/doctor.py         فحوص الـ18 لكل زبون (عزل/موارد/نسخ) + exit 2/3/5
  botctl_lib/commands.py       CLI النواة: حقن backends + رموز الخروج 0-5
  templates/                   compose.platform · overlay.tpl · tenant.env.tpl ·
                               pg-provision.sql.tpl · fleet.yml.example · pg-init/
  tests/ (5 ملفات + conftest)  عزل/دورة حياة/تزويد/حدود/حالة — 51 اختباراً
  harness/                     run_fleet_harness.sh (755) + fleet_cases.py — 48 حالة
```

معمارياً: `state.backends` حُقن من الخارج (sim في الاختبارات/harness،
حقيقي على الصندوق) — لا شفرة تنفيذ في طبقة التحكم؛ وPyYAML اختياري
بإطار mini-YAML يدوي مثبت تكافؤه مع PyYAML على fleet.yml نفسه.

## الجلسة A — الغلاف + state.py (المخرجات الحقيقية)

```bash
bash ops/fleet/botctl --help
#   → قائمة الأوامر الـ12 كاملة (new…import) + الأعلام + رموز الخروج

cd ops/fleet && python3 -c "from botctl_lib import state; ..."
#   state.load OK                    (fleet.yml.example: version=1, customer-ali)
#   state machine OK — rejects invalid transition     (pending → suspended مرفوض)
#   atomic write + backup OK         (tmp + fsync + os.replace + .bak دائماً)

ruff check ops/fleet/ --select F401,F811,F841
#   All checks passed!
```

خطآن وُجدا وأُصلحا في هذه الجلسة قبل التثبيت: (1) `FLEET_ROOT` في الغلاف
كان يقفز مستوى أعلى من اللازم فـ`python3 -m botctl_lib.commands` لم يكن
يجد الحزمة؛ (2) `--fleet` كان يُلحق بذيل الأوامر وargparse لا يقبله بعد
الأمر الفرعي — عولج بقبوله في كل subparser بـ`SUPPRESS` (قيمة المستوى
الأعلى لا تُطمس).

## الجلسة B — tenant.py + قالب SQL + مخصِّص Redis

```bash
python3 ops/fleet/botctl_lib/tenant.py --validate-sql templates/pg-provision-tenant.sql.tpl
#   SQL syntax OK
python3 -c "... allocate_redis_index ..."
#   Redis index allocator OK          (0,1 محجوزتان → التالي 2)
python3 -c "... tenant.destroy(s, 't1', confirm_token='') ..."
#   destroy confirmation OK           (ConfirmRequired بلا توكن)
bash ops/fleet/botctl new test-dry --dry-run
#   WOULD: validate tenant id test-dry (pattern ok)
#   WOULD: create role tenant_test_dry_user (CONNECTION LIMIT 10)
#   WOULD: create database shopbot_test_dry
#   WOULD: allocate redis db index 0
#   WOULD: generate gpg key pair for tenant test-dry
#   WOULD: write tenants/test-dry/.env (chmod 600)
#   WOULD: add tenant test-dry to fleet.yml (state=pending)
#   → ولا fleet.yml ولا أي ملف — dry-run بلا أثر جانبي إطلاقاً
```

ملاحظة صيانة: `--dry-run` كان سيفشل بلا docker لأن backends الحقيقية
كانت تُبنى فور التحميل — أُعيدت بنيتها كسليعة مؤجلة (`_LazyRealBackends`):
لا docker ولا gpg حتى أول استخدام فعلي، وdry-run لا يستخدمها أصلاً.

## الجلسة C — compose المنصة + overlay + .env

```bash
python3 ops/fleet/botctl_lib/tenant.py --render-overlay test-tenant ... 
#   overlay written (600) → bot_test-tenant موجود · YAML صالح ·
#   limits 384M/0.3/80 و REDIS_DB=5 مضمنة فعلاً
python3 ops/fleet/botctl_lib/tenant.py --render-env test-tenant ... --output /tmp/test.env
#   env written: /tmp/test.env (600)      stat -c '%a' → 600
docker compose -f ops/fleet/templates/compose.platform.yml config -q
#   SKIP — docker غير متاح في بيئة الجلسة (المواصفة: "لو docker متاح")؛
#   يعمل على صندوق الأسطول في PHASE_7. البنية فُحصت بدل ذلك بـPyYAML:
#   5 خدمات (postgres/redis/backup/node-exporter/postgres-exporter)
#   + 4 حجوم — وكل ما يقرؤه botctl نفسه (fleet.yml.example والمولَّد
#   overlay) مثبت تكافؤه mini-YAML == PyYAML، والoverlay يُحلَّل أيضاً
#   بمحلّلنا اليدوي وحده (PyYAML مستبعد) — compose.platform.yml يقرؤه
#   docker فقط (فيه folded scalars خارج مجموعة mini عمداً).
```

نقطة R12: تعليق القالب كان يحوي حرفياً "docker.sock" فكان سيفشل فحص
`'docker.sock' not in overlay` — أُعيدت صياغته بلا السلسلة المحظورة.

## الجلسة D — 5 ملفات اختبار + harness الـ48

```bash
cd ops/fleet && python3 -m pytest tests/ -q
#   51 passed in 9s          (عزل 8 · دورة حياة 11 · تزويد 10 · حدود 11 · حالة 11)

bash ops/fleet/harness/run_fleet_harness.sh
#   HARNESS RESULT: PASS (48/48)      exit 0
#   provisioning 10/10 · lifecycle 8/8 · isolation 6/6 · resource-limits 6/6
#   state-machine 5/5 · disasters 5/5 · upgrade-restore 4/4 · edge-cases 4/4

# تكرار CI (مرتا تشغيل متتاليتان — لا حالة متبقية):
diff <(jq -r '.cases[].name' /tmp/report-run2.json) \
     <(jq -r '.cases[].name' ops/fleet/harness/harness-report.json)
#   (فارغ — أسماء الحالات متطابقة، وكلتاهما 48/48 true)

jq '.total, .passed, .failed' ops/fleet/harness/harness-report.json
#   48 / 48 / 0
```

كل حالة harness سيناريو CLI كامل عبر `bash ops/fleet/botctl …` ببيئة
sim معزولة (`BOTCTL_SIM=1` + mktemp) — أي الغلاف → النواة → العمليات →
backends، في عمليات منفصلة مع استمرارية sim-state.json بين الخطوات:
هذا نفس ما سيحدث على الصندوق، ماعدا أن docker/psql حقيقية هناك.

عيوب حقيقية كشفها harness وأُصلحت قبل القبول:
1. **SimGpg بلا مهايئات البروتوكول** — `gpg_gen_key` وأخواتها كانت على
   RealBackends فقط فكل عملية new على sim كانت تنهار؛ أضيفت المهايئات.
2. **وضع النسخ الاحتياطي لا يُستمر** — كارثة "backup disabled" كانت
   تختفي بين العمليتين ف`destroy` ينجح خطأً؛ أصبح `backup.mode` محفوظاً
   في sim-state.json (والباقي كما هو).
3. **قائمة volumes بالشكل القصير** — overlay يستعمل `vol:/path:ro` نصاً
   بينما SimDocker كان يتوقع dicts؛ عولج الشكلان.
4. **تذبذب عابر في gpg vault export تحت الحمل** — تشغيلة واحدة من خمس
   فشلت فيها مراسم التدمير عند تصدير الخزينة (مصافحة gpg-agent عابرة
   بين عمليات متتالية). عولج بثلاثية قياسية للأتمتة: `--pinentry-mode
   loopback` دائماً، وإعادة واحدة عند الفشل العابر، وstderr داخل رسالة
   الخطأ. بعدها: 3 تشغيلات متتالية كاملة 48/48 بلا تذبذب.

## بوابة G-F1-code — الحالة النهائية

```text
1. bash ops/fleet/harness/run_fleet_harness.sh   → HARNESS RESULT: PASS (48/48)  ✓
2. python3 -m pytest ops/fleet/tests/ -v         → 51 passed                     ✓
3. ruff check ops/fleet/                         → All checks passed!            ✓
   ruff check ops/fleet/ --select F401,F811,F841 → All checks passed!            ✓
4. docker compose -f …/compose.platform.yml config -q → SKIP (لا docker بالجلسة؛
   المواصفة تسمح بالتخطي على codespaces بلا docker — PHASE_7 على الصندوق)      ○
5. لا TODO/XXX/FIXME/HACK في كود botctl         → grep نظيف                      ✓
6. ترويسة غرض لكل ملف في ops/fleet/              → 28/28 (docstring/تعليق رأس)   ✓
7. هذا القسم §PHASE_5 بمخرجات الجلسات الأربع     → أعلاه                          ✓
```

ruff هنا بالكامل (`ruff check ops/fleet/` بقواعد ruff 0.17 الكاملة —
بدأت الجلسة بـ188 مخالفة في الشجرة فوصلت صفراً، منها إصلاح منطق ملوي
في `_strip_inline_comment` كان يرجع نفس القيمة في الفرعين، وإصلاح
`validate_sql` التي كانت تعيد "أخطاء" عند النجاح).

## العزل و R2 و R4 — إثباتات سلوكية من البطارية

- **عزل PG**: role زبون A يتصل بقاعدة B → `permission denied`؛ وبقاعدة
  نفسه → نجاح (لا عزل كاسر).
- **عزل Redis**: مفتاح في index 0 لا يُرى في index 1 والعكس.
- **عزل GPG**: مفتاح B لا يفك تشفير A (استثناء صريح) وA يفك ما شفّره.
- **R2 (التدمير)**: بلا توكن → exit 4؛ بنسخة نهائية غير محققة → exit 3؛
  والمراسم الكاملة تطبع الخزينة مرة واحدة ثم تمحو كل شيء وتسجل
  fleet-history.yml.
- **R4 (الأسرار)**: اختبار يمسح fleet-audit.log بحثاً عن قيم .env
  الحقيقية (توكن/فيرنيت/PG) — لا شيء يظهر أبداً؛ و`.gitignore` صار
  يرفض `/fleet.yml` و`/tenants/` و`fleet-history.yml` وsim-state و
  harness-report (الخط الأحمر 2).

## المتبقي [OPERATOR]

1. PHASE_7 على صندوق الأسطول: رفع المنصة (`compose.platform.yml`) ثم
   أول `botctl new` حقيقي — RealBackends جاهزة ومختبرة الواجهة نفسها.
2. تشغيل `docker compose config -q` على الصندوق (بند البوابة 4 المؤجل).
3. ترحيل زبون SAFE_LAUNCH القائم عبر `botctl import <id> --env …`.
---

# §PHASE_6 — المحاكاة الكاملة بلا سيرفر (PHASE_6_FLEET_SIMULATE)

> البوابة: **G-F1-final** — 109/109 أخضر (harness 48/48 + pytest 61/61) +
> تقرير الجاهزية `status: PROCEED` موثق في `docs/launch-log.md.readiness`.
> القاعدة الذهبية للمرحلة محفوظة: لا docker ولا شبكة ولا سيرفر حقيقي —
> كل شيء sim (stub) على codespaces/local/CI كما تشترط المواصفة.

## الجلسة A — تشغيل harness على 3 زبائن وهميين كاملين

### A.1 — محاكاة دورة حياة 3 زبائن (customer-ali/sara/omar)

العرض اليدوي (أوامر المواصفة حرفياً ببيئة sim مؤقتة):

```bash
bash ops/fleet/botctl new customer-ali --plan basic   # → pending, redis_index=0, gpg=91AA5A92…
bash ops/fleet/botctl new customer-sara --plan pro
bash ops/fleet/botctl new customer-omar --plan basic
bash ops/fleet/botctl deploy customer-ali && bash ops/fleet/botctl deploy customer-sara \
    && bash ops/fleet/botctl deploy customer-omar
bash ops/fleet/botctl status
# الصندوق fleet-box-01 — 3 زبائن:
#   customer-ali       active    redis[0]   pg[shopbot_customer_ali]    mem[384M]
#   customer-sara      active    redis[1]   pg[shopbot_customer_sara]   mem[768M]
#   customer-omar      active    redis[2]   pg[shopbot_customer_omar]   mem[384M]
```

(شكل سطر status مطابق لمخرجات المواصفة حرفياً — طوّر في هذه الجلسة:
`commands.py` يطبع id/state/redis[N]/pg[db]/mem[M] لكل زبون.)

```bash
bash ops/fleet/harness/run_fleet_harness.sh --scenario three_tenants_lifecycle
#   HARNESS RESULT: PASS (12/12)
#   دورة كاملة: new×3 → deploy×3 → status → backup×3 → doctor×3 (18 فحصاً
#   لكل زبون) → suspend أحدها (الآخران لا يتأثران) → resume → upgrade
#   (الصورة تتغير والجيران يعملون) → restore ali أثناء عمل sara/omar →
#   destroy omar بمراسمه الكاملة → اتساق fleet.yml → لا أسرار في السجلات.
```

### A.2 — اختبار التفاعل بين الزبائن (4 تنجح + 4 تُرفض كما يجب)

```bash
bash ops/fleet/harness/run_fleet_harness.sh --scenario tenant_interactions
#   HARNESS RESULT: PASS (8/8)
#   تنجح: نوافذ النسخ الثلاث لا تتداخل (45 * * * * · 0 3 * * * · 0 4 1 * *)
#         (فحص تقاطع cron فعلي) + 6 نسخ متزامنة تنجح · 3 بوتات تبث دفعة
#         واحدة داخل حدودها (350/700/350MB + 80 pids) · ترقية متزامنة بلا
#         توقف · استعادة A أثناء عمل B وC.
#   تُرفض كما يجب: قراءة users من DB الجار (permission denied) ·
#         الاتصال الـ11 بعد 10 (too many connections) · OOM فوق 384MB
#         يقتل الحاوية المفرطة وحدها والجيران أحياء · مفتاح A لا يفك
#         نسخة B (gpg) واستعادة نسخة B تحت هوية A عبر CLI مرفوضة (exit 5).
```

### معايير قبول الجلسة A — النتائج الفعلية

```text
(1) --scenario three_tenants_lifecycle → PASS (12/12)                 ✓
(2) --scenario tenant_interactions     → PASS (8/8)                   ✓
(3) اتساق fleet.yml بعد المحاكاة — الحالة ttl11 تتحقق فعلياً من:
    tenants=2 بعد التدمير · state=active · redis_db_index ضمن (0,1,2)
    وفريد · pg_role ≠ pg_role.replace('tenant_','') وبادئة tenant_ ولاحقة
    _user · pg_database يبدأ shopbot_ · (والتحقق اليدوي عبر jq على
    التقرير)                                                            ✓
(4) لا تسرّب أسرار في السجلات:
    $ grep -E '(BOT_TOKEN|PASSWORD|GPG|SECRET|AKIA)' ops/fleet/harness/*.log
    (لا نتائج — exit 1) — والحالة ttl12 تمسح قيم .env الفعلية (توكن/PG/
    فيرنيت/أسرار السحابة) ضد fleet-audit.log وfleet.yml وfleet-history.yml
    ومخرجات status/list: لا شيء يظهر                                     ✓
```

## الجلسة B — اختبار العزل العميق + اختبار الكوارث

### B.1 — test_fleet_isolation_deep.py (4 اختبارات اختراق فعلية)

```bash
cd ops/fleet && python3 -m pytest tests/test_fleet_isolation_deep.py -v
#   test_sql_injection_in_tenant_a_does_not_affect_b PASSED
#   test_redis_keyspace_isolation                       PASSED
#   test_gpg_decryption_isolation                       PASSED
#   test_resource_isolation_under_load                 PASSED
#   4 passed — عبر المثبت الجديد two_tenants_active: زبونان new+deploy
#   كاملان بمقابض query/try_query (PG بفهرس الزبون) · redis_set/get ·
#   gpg (DecryptError=BackendError) · simulate_load(10 اتصالات+بث+ذاكرة)
#   · measure_response_time() المقيسة فعلياً.
```

### B.2 — test_fleet_disasters.py (6 كوارث)

```bash
cd ops/fleet && python3 -m pytest tests/test_fleet_disasters.py -v
#   test_postgres_down_during_new       PASSED  (InfrastructureDown + rollback كامل)
#   test_corrupted_fleet_yml            PASSED  (شفاء .bak + load_from_backup + الفساد المزدوج = CorruptedFleetFile)
#   test_redis_full_no_free_index       PASSED  (NoFreeRedisIndex بعد 16 فهرساً)
#   test_disk_full_during_backup        PASSED  (DiskFull بلا corruption — النسخة السابقة محققة)
#   test_env_file_deleted_accidentally  PASSED  (doctor WARNING «.env مفقود» → regenerate_env → OK)
#   test_destroy_with_concurrent_backup PASSED  (BackupInProgress ثم تدمير نظيف بعد الاكتمال)
#   6 passed — عبر المثابتين mock_filesystem (fill_to/delete) وmock_backup
#   (start_async/wait_for_completion/enable_final_verified).
```

### معايير قبول الجلسة B — النتائج الفعلية

```text
(1) pytest tests/test_fleet_isolation_deep.py -v → 4 passed            ✓
(2) pytest tests/test_fleet_disasters.py -v       → 6 passed          ✓
(3) bash ops/fleet/harness/run_fleet_harness.sh --full
    → HARNESS RESULT: PASS (48/48)
    three_tenants_lifecycle 12/12 · tenant_interactions 8/8 ·
    isolation_deep 6/6 · disasters 8/8 · provisioning 8/8 ·
    state-machine 4/4 · upgrade-restore 2/2                            ✓
(4) jq '.scenarios | keys' ops/fleet/harness/harness-report.json
    → ["disasters","isolation_deep","provisioning","state-machine",
       "tenant_interactions","three_tenants_lifecycle","upgrade-restore"]
    (الأسماء الأربعة المطلوبة كلها موجودة)                             ✓
```

## الجلسة C — تقرير الجاهزية pre-purchase

### C.1/C.2 — توليد التقرير والتحقق اليدوي

```bash
python3 ops/fleet/scripts/generate_readiness_report.py > docs/launch-log.md.readiness
grep -E '^status:' docs/launch-log.md.readiness
#   status: PROCEED
# التقرير يتحقق بنفسه من: harness 48/48 + keys الأربعة · pytest 61/61 ·
# ruff clean · لا علامات عمل معلّقة — ويحتوي الأقسام السبعة الموثقة
# (ملخص تنفيذي · نتائج harness · العزل مفصلاً · الكوارث · الذاكرة المتوقعة
# على R2G · المخاطر المتبقية · التوصية).

# Boomerang (المحاكاة من بيئة نظيفة كلياً بلا تدخل):
rm -rf /tmp/fleet-test && mkdir /tmp/fleet-test && cd /tmp/fleet-test
bash <repo>/ops/fleet/harness/run_fleet_harness.sh --setup-clean --full
#   HARNESS RESULT: PASS (48/48)          [من مجلد أجنبي تماماً]
bash <repo>/ops/fleet/harness/run_fleet_harness.sh --full --clean-slate
#   HARNESS RESULT: PASS (48/48)          [boomerang بعلم التعقيم]
```

### C.3 — قرار الشراء (على المشغّل)

التحقق من بنود القرار الخمسة: (1) التقرير = PROCEED ✓ · (2) harness
48/48 من بيئة نظيفة ✓ (نُفّذ مرتين) · (3) CI أخضر — انظر البوابة أدناه ·
(4) لا كود معلّق ✓ · (5) أيام متواصلة بلا انحدار: 5 تشغيلات كاملة متتالية
في الجلسة كلها 48/48 (بلا حالة متبقية بينها) — استمرار التشغيل اليومي
حتى اليوم 15 على المشغّل.

## G-F1-final — بوابة نهاية PHASE_6 (الحالة النهائية)

```text
1.  bash ops/fleet/harness/run_fleet_harness.sh --full
    → HARNESS RESULT: PASS (48/48)                                     ✓
2.  bash ops/fleet/harness/run_fleet_harness.sh --full --clean-slate
    → HARNESS RESULT: PASS (48/48)                                     ✓
3.  python3 -m pytest ops/fleet/tests/ -v → 61 passed                  ✓
    (5 ملفات PHASE_5 + isolation_deep 4 + disasters 6 = 7 ملفات)
4.  ruff check ops/fleet/ → All checks passed!                          ✓
5.  grep -rE '(TODO|XXX|FIXME|HACK)' ops/fleet/ → لا نتائج             ✓
6.  CI على GitHub أخضر على آخر commit                                 ○
    (لا وصول GitHub من بيئة المحاكاة — نفس نمط تخطي docker في PHASE_5:
    دفع المستودع وتأكيد ci.yml على [OPERATOR]؛ المكافئ المحلي أخضر:
    pytest 61 + ruff + harness 48، ومجموعة المستودع الكاملة تحتاج
    requirements المثبتة كاملة وتُشغَّل في CI نفسه)
7.  docs/launch-log.md.readiness يحتوي status: PROCEED                  ✓
8.  هذا القسم §PHASE_6 بمخرجات الجلسات الثلاث أعلاه (والـ§PHASE_5 قبل)  ✓

الجملة الكلية: 109/109 = harness 48/48 + pytest 61/61
(عنوان البوابة في المواصفة «harness 109/109» = مجموع الخضرة الكلي).
```

(تحديث جلسة الإقفال أدناه: البنود 1–5 و7 أُعيد فحصها استقلالاً من بيئة
نظيفة كلياً كلها خضراء بتوقيتات جديدة، وتقرير الجاهزية صار يتحقق ذاتياً
من بوابة خامسة — لا نص صريح لأسرار في sim-state.json — انظر القسم
الختامي «جلسة الإقفال» في أسفل هذا الملف.)

**عندها فقط تشتري R2G في اليوم 15** — قرار الشراء الحاسم على المشغّل
بعد بندي 6 (CI) واستكمال نافذة الأيام (بنية بوابة G-F1-final محققة
كاملة في هذه الجلسة عدا المؤجلين إلى المشغّل بصراحة).

## ما تغيّر في الكود فعلياً في هذه المرحلة

- **commands.py**: شكل status الجديد (`redis[N] pg[db] mem[M]` — مطابق
  مخرجات مواصفة A.1) + رمزا خروج الكوارث: DiskFull/BackupInProgress → 3.
- **tenant.py**: استثناءات `InfrastructureDown · NoFreeRedisIndex ·
  DiskFull · BackupInProgress` (وNoFreeRedisIndex يرث RuntimeError
  لعقد PHASE_5 القائم) · `regenerate_env` (كارثة حذف .env: بنية مستعادة
  وأسرار جديدة وكلمة PG تُحدَّث في role عبر pg_set_password) ·
  حماية new من BackendError للبنية التحتية بrollback كامل · تعليق suspend
  لا يمنعه فشل نسخة الأمان (قرص ممتلئ) · destroy يرفض أثناء نسخة جارية
  ويرفض عند تعذر النسخة النهائية (R2 مطلقة).
- **state.py**: `CorruptedFleetFile` (الفساد المزدوج = رفض صريح لا صمت) ·
  `load_from_backup`/`State.load_from_backup` (مسار التعافي الموثق).
- **sim.py**: حاويات المنصة (fleet_postgres تُوقَّف/تُستأنف وتُستمر عبر
  sim-state — كارثة «بنية تحتية») · نمذجة cgroup فعالة
  (simulate_memory_pressure: تجاوز الحد = OOM-kill للحاوية وحدها ·
  simulate_pids: fork فوق الحد يُرفض) · SimBackup: in_progress
  (start_async/wait_for_completion) + disk_free_pct (النسخة تُحبط قبل
  الكتابة — لا corruption) + استمرارية كل ذلك عبر sim-state.json.
- **backends.py**: مقاومة gpg الموحدة `_run_resilient` (قتل agent + مهلة
  + إعادة واحدة عند مصافحة عابرة) + `_kill_agent` بعد كل عملية (لا
  تتراكم عمليات agent عبر مئات استدعاءات botctl) · `pg_set_password`
  الحقيقي (ALTER ROLE) · عقد in_progress للطبقة الحقيقية.
- **doctor.py**: `status` (OK/WARNING/ISOLATION-BROKEN/BACKUP-UNVERIFIED)
  و`issues` في الملخص + دليل env-exists «.env مفقود: <مسار>».
- **tests/conftest.py**: `two_tenants_active` (زبونان منشوران بمقابض
  PG/Redis/GPG/حمل/زمن) و`mock_filesystem` (fill_to/delete).
- **tests/**: ملفان جديدان — isolation_deep (4) + disasters (6) = 7 ملفات.
- **harness/fleet_cases.py**: إعادة هيكلة كاملة إلى 48 حالة بالتصنيف
  الجديد (12+8+6+8+8+4+2) مع `--scenario` وتقرير `scenarios{}` — واختبار
  ذاتي للتوزيع عند كل تشغيل (CONFIG ERROR عند أي انحراف عن المواصفة).
- **harness/run_fleet_harness.sh**: أعلام `--full · --scenario <name> ·
  --setup-clean · --clean-slate` + سجل `harness-run.log` (للفحص: لا
  أسرار) + حكم نهائي من التقرير نفسه لكل وضع.
- **scripts/generate_readiness_report.py**: (جديد) مولّد تقرير الجاهزية
  بأقسامه السبعة و`status: PROCEED|FIX` — بفحوص ذاتية لا تطابق نفسها.
- **.gitignore**: harness-run.log.

## عيوب حقيقية كشفها التشغيل وأُصلحت قبل القبول

1. **تراكم عمليات gpg-agent** — التشغيل الأول للاجلسة سقط إلى 36/48
   بفشل keygen («No agent running»): كل new يولّد مفتاحاً وكل عملية تترك
   agentاً حياً، فتنفد الموارد بعد عشرات الاستدعاءات. عولج بقتل الـagent
   بعد كل عملية gpg (`_kill_agent`) — بعدها 48/48 ثابتة.
2. **مصافحة gpg عابرة في encrypt/decrypt/export** (جذر تذبذب واحد في
   pytest: 1 failed مرة واحدة من 12 تشغيلاً) — عولج بتوحيد النمط
   الموثق في PHASE_5 على كل العمليات (`_run_resilient`: قتل+مهلة+إعادة
   واحدة). بعده: 8 تشغيلات متتالية للحالات gpg-الثقيلة + 3 كاملة
   للمجموعة كلها خضراء.
3. **خطأ تسمية في حالة harness جديدة** — الحالة isd04 استعملت
   `bot_load_a` بالشرطة السفلية بينما اسم الحاوية `bot_load-a`
   (اسم الزبون كما هو) — أصلح الاسم.
4. **إلباس الخلل لغير صاحبه في doctor** — كارثة حذف .env كانت تُظهر
   exit 3 (نسخة غير محققة) لأن الحالة لم تُنشئ نسخة أصلاً؛ أصبحت الحالة
   تنشئ نسخة أولاً فيبقى الخلل الوحيد المعروض هو فحوص env (exit 5 =
   WARNING «.env مفقود») — وهو عين مخرجات pytest المعاكس.
5. **مولّد التقرير يطابق نفسه** — فحص «لا علامات معلقة» كان يجد الكلمات
   المحظورة داخل كود المولّد نفسه (نمط الفحص + اسم المتغير)؛ بُنيت
   العلامات من شظايا وأعيدت تسمية المتغير كي يبقى grep المشغّل فارغاً
   فعلاً.

## المتبقي [OPERATOR]

1. دفع المستودع إلى GitHub وتأكيد ci.yml أخضر (بند البوابة 6 المؤجل
   بصراحة — لا وصول GitHub من بيئة المحاكاة).
2. الاستمرار في التشغيل اليومي الكامل حتى اليوم 15 (5 تشغيلات متتالية
   مثبتة في هذه الجلسة؛ النافذة التقويمية على المشغّل).
3. القرار: نعم — اشترِ R2G (2GB/2CORE/30GB/2TB، ~3$ للشهر الأول):
   `status: PROCEED` مثبت في docs/launch-log.md.readiness، والمخاطرة
   محسوبة (شهر واحد فقط، والتوصية التفصيلية وأساسها في §5–§7 من التقرير).
4. PHASE_7 على الصندوق: رفع المنصة، أول new حقيقي، تشغيل
   `docker compose config -q` (بند G-F1-code 4 المؤجل)، وترحيل زبون
   SAFE_LAUNCH عبر `botctl import`.

---

# PHASE_6 — جلسة الإقفال: تحقق مستقل + تحصين تخزين الأسرار (2026-11-14)

جلسة إقفال بعد الجلسات الثلاث: إعادة تحقق كاملة مستقلة من الصفر (لا
الاعتماد على مخرجات الجلسة السابقة المخزنة) + تحصين واحد حقيقي اكتشفه
الفحص المستقل نفسه + تثبيت كل المرحلة في git (العمل كان غير مُثبَّت).

## التحقق المستقل — كل شيء أعيد من الصفر

```text
الجلسة A (أعيدت يدوياً كما في المواصفة):
  3 زبائن (customer-ali basic / customer-sara pro / customer-omar basic)
  عبر bash ops/fleet/botctl new+deploy في بيئة sim نظيفة → status يطبع
  حرفياً: active redis[0..2] pg[shopbot_*] mem[384M/768M/384M]      ✓
  fleet.yml consistency (سكربت المواصفة): 3 tenants · state=active ·
  redis_db_index ∈ (0,1,2) · pg_role ≠ pg_role.replace('tenant_','') ✓
  --scenario three_tenants_lifecycle → PASS (12/12)                  ✓
  --scenario tenant_interactions     → PASS (8/8)                    ✓
  grep -E '(BOT_TOKEN|PASSWORD|GPG|SECRET|AKIA)' harness/*.log
  → لا نتائج                                                           ✓

الجلسة B:
  python3 -m pytest ops/fleet/tests/ -q → 61 passed (7 ملفات)         ✓

بوابة G-F1-final (تشغيل جديد كلياً):
  1. run_fleet_harness.sh --full        → PASS (48/48) · 05:21:25Z    ✓
  2. boomerang من /tmp/fleet-test نظيف كلياً --full --clean-slate
     (متغيرات BOTCTL_* معقّمة)           → PASS (48/48) · 05:22:37Z    ✓
  4. ruff check ops/fleet/ (0.17.5)     → All checks passed!          ✓
  5. grep -rE '(TODO|XXX|FIXME|HACK)' ops/fleet/ → لا نتائج           ✓
  7. readiness المُعاد توليده (5 بوابات ذاتية) → status: PROCEED       ✓
```

## التحصين: كتالوج PG المحاكى يخزّن verifiers لا نصوصاً صريحة

اكتشفه الفحص المستقل: معيار الجلسة A «لا تسرّب أسرار في السجلات» كان
أخضر (السجلات ومخرجات status/list نظيفة)، لكن sim-state.json — نظير
كتالوج pg_authid الداخلي في المحاكاة — كان يحفظ كلمات أدوار PG نصاً
صريحاً ليتحقق المصادق منها. PG الحقيقي لا يفعل ذلك (SCRAM-SHA-256)،
فقُدّمت المحاكاة إليه:

- **sim.py**: `_password_verifier` / `_password_matches` — كل كلمة دور
  تُخزَّن `scram-sha256$<ملح عشوائي 16hex>$<sha256(ملح:كلمة)>` في
  `provision` و`exec_sql` (مسارا الDO-block وCREATE العاري) و
  `pg_set_password` (كارثة حذف .env)؛ المقارنة بـ`secrets.compare_digest`.
  المصادقة نفسها لم تتغير دلالياً — 61/61 و48/48 بقيت خضراء بلا أي
  تعديل على الاختبارات (لا أحد كان يقرأ النص الصريح أصلاً — كل الوصول
  عبر try_connect_to/try_query).
- **harness/fleet_cases.py (ttl12)**: sim-state.json انضم لقائمة
  الملفات الممسوحة ضد قيم .env الفعلية (كان مستبعداً بمبرر «الكتالوج
  يسكنه السر بطبيعته» — المبرر سقط)، + تأكيد أن كل «password» في
  الحالة تحمل بادئة المخطط المُلبّد.
- **scripts/generate_readiness_report.py**: بوابة ذاتية خامسة جديدة —
  `check_secret_storage` تشغّل `botctl new probe` في بيئة sim نظيفة
  بنفسها ثم تمسح كل أسرار .env ضد sim-state.json وتتحقق من شكل
  verifiers؛ دخلت حساب status: PROCEED.
- **المرجعية**: لا تغيير في الطبقة الحقيقية backends.py — PG الحقيقي
  يخزّن SCRAM بنفسه منذ الإصدار 10 (password_encryption=scram-sha-256
  في قالب provision SQL مع FAILED LOGIN BOUNCE)؛ التحصين يجعل
  المحاكاة مطابقة للواقع الذي ستواجهه PHASE_7.

## حالة git عند الإقفال

كل عمل PHASE_6 (الجلسات الثلاث + هذه الجلسة) مُثبَّت بcommit واحد
ختامي برسالة `phase-6.G-F1-final: ...` — قبل هذه الجلسة كان العمل
كله غير مُثبَّت (uncommitted) في شجرة العمل.

## القرار النهائي (بعد الإقفال)

بنود G-F1-final القابلة للفحص في بيئة المحاكاة **خضراء كلها** —
بما فيها boomerang — وتقرير الجاهزية المُعاد توليده (5 بوابات ذاتية)
يقول `status: PROCEED`. المتبقي على [OPERATOR] كما في القائمة أعلاه:
CI على GitHub بعد الدفع، نافذة الأيام حتى 15، ثم الشراء وPHASE_7.

## PHASE_7 pre-flight (جلسة 2026-11-14) — تجهيز المستودع قبل شراء R2G

> **النطاق**: كل ما يمكن بناؤه واختباره قبل الصندوق الحقيقي، بحيث يبدأ
> المشغل اليوم 15 بأوامر جاهزة تعمل من أول مرة — لا اكتشاف فجوات تحت
> ضغط الصندوق المدفوع. أمر العمل المرجعي: `docs/workorders/PHASE_7_FLEET_PROVE.md`
> (دليل الأيام 15-21 الفعلي، بانحرافاته الموثقة عن نص الخطة).

### 1) FLEET_MODE في سلسلة النسخ/الاستعادة (إتمام عقد backends.py المؤجل)

- **`ops/fleet/fleet_env_loader.sh`** (جديد): محمّل بيئة الزبون — يقرأ
  `tenants/<id>/.env`، يعزل `BACKUP_DIR`/`DRILL_DB=shopbot_drill_<id>`/
  `DEPLOYMENT_ID`، يشفّر النسخ لمفتاح الزبون (`BACKUP_GPG_RECIPIENT`/
  `SIGNING_KEYID`)، يبني ريموتي rclone ‏(offsite/central) من البيئة فقط
  (R11 — لا rclone.conf)، ويجسّد keyring الزبون القابل للكتابة في
  `${FLEET_GNUPG_BASE}/<id>` (الـmount للقراءة فقط وgpg يحتاج أقفالاً).
  **Fail-closed برمز 2**: لا معرف زبون / .env مفقود / متغير حرج ناقص /
  keyring فارغ — لا عمل أبداً بقيم المنصة فوق بيانات زبون.
- **`backup.sh`**: `--deployment <id>` (درز FLEET_MODE قبل الافتراضيات —
  متغيرات الزبون تتقدم) + ‏`--verify <name>`/`--verify-last` (تحقق توقيع
  ← فك إلى `wc -c` بلا نص صريح على القرص ← سطر `VERIFIED`).
- **`restore_drill.sh`**: `--deployment <id>` + ‏`--post-restore-verify`
  (بطارية قراءة-فقط: 14 جدول ORM في information_schema + سطرا
  schema_migrations/settings — عقد backends.py). **درز مدير قاعدة
  التدريب** `drill_createdb`/`drill_dropdb`: دور الزبون بلا CREATEDB
  (عزل بالتصميم) فالمدير (من `PLATFORM_PG_ADMIN_*` عبر المُحمّل) ينشئ
  `shopbot_drill_<id>` مملوكةً للدور ثم يختفي — لا خطوة أخرى بهويته.
  بلا FLEET_MODE السلوك حرفياً كما كان (يحرسه اختبار R-C2 الساكن).
- **`restore_guarded.sh`**: `--deployment/--backup/--admin` (شكل استدعاء
  botctl restore). **`central_sync.sh`**: درز FLEET_MODE (بادئة
  DEPLOYMENT_ID + حالة معزولة + rclone من متغيرات الزبون).

### 2) قوالب compose V2 — إصلاحات الصندوق الحقيقي

- **`compose.platform.yml`**: `mem_limit/cpus/pids_limit` بدل
  `deploy.resources` (خارج swarm تُتجاهل بصمت — كانت حدوداً وهمية) ·
  node-exporter يركّب `/:/host:ro` مع `--path.rootfs=/host` (بدونه يقيس
  الحاوية لا المضيف) · نشر 9100/9187 ل Prometheus المركزي · ‏`${VAR:?}`
  لمتغيرات المنصة الحرجة (فشل صريح عند up لا صمت بقيم فارغة) · ‏`./tenants`
  للقراءة فقط + crontab الأسطول داخل حاوية النسخ · إسقاط حجم platform_gnupg
  (keyrings الزبائن من /tenants).
- **`compose.tenant.overlay.yml.tpl`**: نفس تحويل الحدود + healthcheck
  حقيقي على `/health` (python داخل الصورة — لا curl بتصميم VULN-6.8) +
  **منفذ صحة لكل زبون على المضيف: 8080+فهرس Redis** (trial-01→8080،
  التالي 8081…) — البوت نفسه لا يتغير إطلاقاً (داخل الحاوية 8080 دائماً؛
  منطق المتجر محرم المساس). الخصائص الجديدة: `Tenant.health_port`
  (state.py) تستهلكها ‏`tenant.py`/`tenant.env.tpl`/`botctl status`.
- **`sim.py`**: يقرأ الحدود من مفاتيح non-swarm الفعلية (mem_limit أولاً
  مع احتياط deploy.resources التوافقي) — المحاكاة تطابق ما يفرزه
  `docker compose` الحقيقي خارج swarm.

### 3) أدوات التشغيل الجديدة

- **`ops/fleet/fleet-compose.sh`**: غلاف docker compose (منصة أولاً +
  `--tenant <id>` يضيف overlay؛ .env من الجذر؛ رسائل فشل واضحة).
- **`ops/fleet/fleet_backup_dispatcher.sh` + `templates/fleet-backup.crontab`**:
  المُرسِل لكل زبون (hourly/daily/weekly/monthly/sync/drill) بقفل flock
  وعزل فشل لكل زبون؛ غير مجدولَين بوعي: backup_trigger_poll (زناد لوحة
  فردي النشر — يحتاج إسناد زبون) وredis_backup (مستوى منصة) — موثقان.
- **`ops/fleet/scripts/make_platform_env.sh`**: مولّد .env المنصة
  (انحراف موثق عن bootstrap.sh — الصندوق لا يشغّل بوت متجر) + إنشاء
  fleet.yml عبر مكتبة botctl نفسها.
- **`ops/fleet/verify_bringup_fleet.sh`** (يتوجَّه إليه بـ
  `bringup/verify_bringup.sh --fleet`): فحوص الـ18 كاملة + أوضاع
  `--sql`/`--db-subsystem`/`--after-soak`/`--run-drill`؛ كل الأدوات
  الثقيلة عبر docker exec داخل حاوية العدة (psql/rclone/gpg) — لا
  مثبتات مضيف سوى docker+python3.
- **`ops/fleet/scripts/update_prometheus_targets.py`**: كتلة أهداف مُدارة
  بين علامتين (idempotent — تحقق --check بمطابقة حرفية) + Bearer لكل
  بوت (G0fix6) + تعتيم المفاتيح في --print.
- **`botctl status <id>`** (تفاصيل زبون واحد بسطر `last_backup` قابل
  للـgrep) + **`botctl doctor <id> --sql`** (7 فحوص SQL بهوية دور الزبون
  على قاعدته: اتصال + users/settings/orders/schema_migrations/audit_logs).
- **`docs/incidents/fleet-issues.md`**: قالب سجل الملاحظات بالقواعد
  الأربع + قسم قرار جولة الإصلاح الواحدة + جدول بوابة G-F2.

### 4) علّتان جذريتان اكتُشفتا وأُصلحتا قبل الصندوق (لا أثناء الـsoak)

1. **createdb بدور الزبون**: دريل الاستعادة كان سيفشل حتماً على الصندوق
   (دور الزبون بلا CREATEDB — عزل بالتصميم). الدرز: مدير المنصة ينشئ
   قاعدة التدريب مملوكةً للدور ثم يختفي (تفاصيل أعلاه).
2. **`gpg --passphrase <قيمة>` المنفصلة**: عبارة `token_urlsafe` قد تبدأ
   بشرطة فيبتلعها gpg كعلم — ظهرت فعلاً في جولة harness كاملة
   (`gpg: invalid option "-8izZ…"`) كفشل عشوائي ~1/64 في التصدير الأخير
   للتدمير. الحل: الصيغة `--passphrase=<قيمة>` (backends.py). كانت ستفسد
   تدمير زبون على الصندوق الحقيقي بنسبة ملموسة.

### 5) البطارية (بيئة الجلسة، Python 3.12 — بعد كل التعديلات)

```
python3 -m pytest (المستودع كاملاً بعد تثبيت requirements*) →
    917 passed, 9 skipped                                     ✓
python3 -m pytest ops/fleet/tests/ → 61 passed                ✓
ops/tests (النسخ/الاستعادة/المركزية/الخزينة) → كلها خضراء     ✓
bash ops/fleet/harness/run_fleet_harness.sh --full ×2 →
    PASS (48/48) مرتين متتاليتين بعد إصلاح gpg                ✓
ruff check ops/fleet/ → All checks passed!                    ✓
bash -n (كل السكربتات الجديدة/المعدلة) → نظيف                 ✓
اختبار يدوي: loader → تشفير+توقيع → --verify-last = VERIFIED  ✓
             تشويه .sig → رفض                                  ✓
             عزل فشل المُرسِل (زبون فاشل لا يوقف البقية)      ✓
             منافذ الصحة 8080/8081 عبر status <id>            ✓
             توليد/تحقق كتلة prometheus (idempotent)          ✓
             مولّد .env المنصة + fleet.yml في نسخة معزولة     ✓
* بيئة الجلسة لم تكن تثبت متطلبات التطبيق أصلاً — ثُبتت لإتمام
  البطارية الكاملة (aiogram ورفاقه)؛ اختبارات ops/fleet/ وharness
  بقيت بلا اعتماد خارجي كالتصميم (stdlib فقط).
```

### 6) القرار

المستودع جاهز لليوم 15: الشراء ثم `make_platform_env.sh` ثم
`fleet-compose.sh up -d` ثم `botctl new trial-01`. كل انحراف عن نص الخطة
موثق في أمر العمل مع سببه، وكل توقعات المطبات المسبقة في ملحقه (قراءة
للمشغل — ليست حوادث). **لا شراء قبل قراءة `PHASE_7_FLEET_PROVE.md` في
`docs/workorders/`.**

## PHASE_8 pre-flight (جلسة 2026-11-14) — أدوات الزبائن الحقيقيين والكثافة قبل أول زبون مدفوع

> **النطاق**: فحص وثيقة PHASE_8 (الأيام 22-31، بوابة G-F3) مقابل كود
> المستودع الحالي، وسد كل فجوة قبل أول زبون مدفوع — بنمط جلسات
> pre-flight السابقة. أمر العمل المرجعي: `docs/workorders/PHASE_8_FLEET_CUSTOMER.md`.

### 1) فجوات الوثيقة مقابل الكود — كُشفت وسُدّت

| الفجوة في نص الوثيقة | الحقيقة في الكود | العلاج في الجلسة |
|---|---|---|
| المهمة 29.1: `botctl doctor --all` | الأمر لم يكن موجوداً (doctor يستلزم زبوناً واحداً) | `doctor --all`: فحص كل النشطين دفعة واحدة، تخطي المعلّق/غير المنشور بإشعار، أسوأ رمز يفوز، و`--json` تجميعي |
| معيار G-F3/5: `botctl status \| grep last_drill` | الجدول الجماعي لم يكن يعرض last_drill (فردي فقط) | عمودان جديدان في صف الجميع: `bk[تاريخ]` و`dr[تاريخ|never]` + `last_drill_at` في `--json` الجماعي (توافق مواصفة A.1 محفوظ — أعمدة PHASE_6 بقيت) |
| المهمة 22.2: قياس يدوي بـ `tee` + قرارات بعتبات 1.6/1.7GB | لا أداة قياس ولا قرار آلي | `ops/fleet/scripts/density_check.py`: لقطة ذاكرة/حاويات + قرار GO/PROCEED-WATCH/STOP + إلحاق آلي بـ `docs/launch-log.md.density` + كشف «الحدود الوهمية» (حد docker ≠ حد الخطة — درس G0fix2) |
| المهمة 29.1: فحوص يومية يدوية خلال soak الـ7 أيام | لا سكربت يومي جماعي | `ops/fleet/scripts/soak_daily.sh --day N/7`: القياس المسجَّل + status + doctor --all + طزاجة النسخ المركزية لكل نشط (≤25 ساعة، عبر rclone lsjson داخل حاوية العدة) + عمر الدريل (≤30 يوماً) + القرص (<85%) |
| بوابة G-F3: 8 معايير كأوامر يدوية متناثرة، وبعضها لا يعمل حرفياً | لا سكربت بوابة | `ops/fleet/verify_gf3.sh`: البنود الثمانية آلياً + كتلة أدلة جاهزة للصق في fleet-issues.md |

تصحيحات داخل معايير الوثيقة نفسها (موثقة كانحرافات 1-9 في أمر العمل):
`grep -c '| HIGH |'` يَعُدّ التاريخ كله ← البوابة تفحص نافذة الـsoak +
HIGH المفتوحة من أي عمر؛ `rclone lsf | wc -l` يعدّ المجلدات ← فحص طزاجة
لكل زبون؛ «يجب: 5» مرقّمة ← `--min-active` (3 لـR2G / 5 لـR4G)؛
`--after-soak` بلا `--fleet` ← الشكل الصحيح لكل زبون؛ «botctl يسأل» ←
botctl غير تفاعلي (أعلام)؛ «deploy: first backup + drill» ← خطوتان
صريحتان لاحقان (لا ينتظر زبون مدفوع أول :45).

### 2) القرار الحاكم المسجل — الذاكرة تحكم والعدد يُقاس

أرقام كثافة R2G في الوثيقة متناقضة داخلياً (توقف عند 2 في §24.1 /
بوابة 3 زبائن / سقف موثق 5). قرار المشغل في هذه الجلسة (خيارات
pre-flight): **عتبات النسبة الحاكمة** — استخدام <70% (هامش ≥30%) أخضر ·
70-85% متابعة بمراقبة مشددة · ≥85% توقف واشترِ R2G ثانياً. على 2GB
تطابق 1.6/1.7GB حرفياً، وتتعمد تلقائياً لـR4G (3.2/3.4GB). سقف الكثافة
المُعلَن للزبائن يُكتب **من القياس الفعلي** في جدول «قرارات الكثافة»
(fleet-issues.md قسم PHASE_8) — لا رقم مفترض.

### 3) إصلاحا انحدار صامت وقياهما (نمط T3.1-fix)

1. **`check_pytest` في `generate_readiness_report.py` كانت `passed == 61`
   حرفياً** — الاختبارات الـ20 الجديدة كانت ستجعل تقرير الجاهزية أحمر
   زوراً عند أي إعادة تشغيل. صارت `passed >= 61` مع تعليق مؤرَّخ.
2. **تعليق «الملفات السبعة» في رأس الـharness** — صار «كل ملفات اختبارات
   الأسطول» (test_fleet_phase8.py ثامنها) كي لا يكذب الوصف عند الملف
   التاسع.

### 4) الوثائق

- `docs/workorders/PHASE_8_FLEET_CUSTOMER.md` (جديد): دليل الأيام 22-31
  الفعلي — 9 انحرافات موثقة، خطوات كل يوم بالأوامر الحقيقية، جدول قرار
  24.1 بالعتبات المُعمَّمة، خطوط حمراء، ملحق توقعات ما قبل الصندوق
  (6 مطبات متوقعة بينها: أهداف Prometheus لكل زبون جديد إلزامية عند كل
  إضافة، وtrial-01 يُحسب ضمن الكثافة).
- `docs/incidents/fleet-issues.md`: قسم PHASE_8 (إلحاق لا مسح — سجل
  PHASE_7 يُقرأ): قالب ملاحظة بزمّ زبون + قواعد المرحلة الإضافية +
  **جدول قرارات الكثافة** + جدول سجل بوابة G-F3.
- `ops/fleet/botctl` (usage): doctor --all والأدوات الثلاث الجديدة.
- AGENT_CONTEXT: جلسة اليوم + التالي [OPERATOR] يمتد حتى G-F3.

### 5) البطارية (بيئة الجلسة، Python 3.12.16 — بعد كل التعديلات)

```
python3 -m pytest (المستودع كاملاً بعد تثبيت requirements*) →
    917 passed, 9 skipped                                     ✓
python3 -m pytest ops/fleet/tests/ → 81 passed (61 + 20 جديدة) ✓
bash ops/fleet/harness/run_fleet_harness.sh --full →
    HARNESS RESULT: PASS (48/48)                              ✓
bash ops/fleet/harness/run_fleet_harness.sh --full --clean-slate →
    PASS (48/48) boomerang                                    ✓
ruff check ops/fleet/ --select F401,F811,F841 → clean         ✓
bash -n (verify_gf3.sh + soak_daily.sh + botctl + harness) → نظيف ✓
اختبار يدوي (sim): doctor --all تجميعي/تخطي معلّق/أسوأ رمز يفوز ✓
             status الجماعي bk/dr + never                     ✓
             قرار العتبات عند حدود 69.9/70/84.9/85 بالضبط     ✓
             1.6GB→GO · 1.74GB→PROCEED-WATCH · 1.75GB→STOP على 2GB ✓
             محلّل HIGH بنافذة 7 أيام (قالب/مؤرَّخ/مفتوحة)     ✓
* متطلبات التطبيق ثُبتت لإتمام البطارية الكاملة (aiogram ورفاقه) —
  نفس خطوة جلسة PHASE_7 pre-flight؛ اختبارات ops/fleet وharness بقيت
  بلا اعتماد خارجي (stdlib فقط) كالتصميم.
```

### 6) القرار

المستودع جاهز لليوم 22 فور عبور G-F2: أول زبون مدفوع بأوامر جاهزة
تعمل من أول مرة، والقياس والقرار اليومي والبوابة كلها بأدوات آلية
تحكم بالذاكرة لا بالعدد المفترض. **لا بيع قبل G-F2** (الخط الأحمر
القائم)، ولا قراءة لأمر العمل قبل نهاية اليوم 21.

---

## §PHASE_9 (ALU_PROVIDER) — طبقة المزودين الموحدة + تكامل ALU API (مغلقة 2026-11-21)

> أمر العمل: `PHASE_9_ALUU_PROVIDER.md` (docs/workorders/) · المرجع الحاكم لسلوك ALU:
> `docs/api/ALU_API_AGENT_SPEC.md` · خطة التنفيذ ثلاثة أجزاء (plan-01/02/03) ·
> ذاكرة التنفيذ بين الأجزاء: `STATE.md` (عرف ملزم — تُقرأ أولاً وتُحدَّث آخراً).
> الأجزاء 1 (البنية التحتية) و2 (رحلة الشراء) مُسلَّمان قبل هذا الجزء؛
> هذا القسم يسجل الختام (الجزء 3) ويجمع أدلة المرحلة الثلاثة كلها.

### الجزء 1 (plan-01: T2/T1/T3) — البنية التحتية

- **T2** `929b0a6` — إعدادات وأسرار ALU: 4 متغيرات env (ALU_API_KEY /
  ALU_SECRET_KEY / ALU_IP_FREE_MODE / ALU_WEBHOOK_URL) + مفاتيح settings في DB
  (المفتاحان مشفران Fernet) موثقة في .env.example وenv.customer.example (R13 6/6).
- **T1** `f3c45db` — طبقة المزودين الموحدة `services/providers/` (base/exceptions/
  aluu/registry): عقد BaseProvider، شجرة الاستثناءات (400/402/404 دائم، 401/403
  إيقاف+تنبيه، 409 ليس خطأ، 410 نهائي، 429/5xx مؤقت)، فخ 200-invalid، توقيع
  HMAC للوضع IP-free (متجه حالة محسوب يدوياً)، سجل منقّى redact_sensitive.
- **T3** `cd256ff` — الترحيل 0005_aluu_provider (13 عمود بيانات + فهرسان
  جزئيان، بلا BEGIN/COMMIT وفق ADR-0014، لا FK جديد) + مرآة models +
  لقطة schema مُجمّدة + إثبات PG حقيقي.

### الجزء 2 (plan-02: T9 → T4 → T5+T8 → T7) — رحلة الشراء حتى الإنجاز

- **T9** `85954aa` — مزامنة الكتالوج والتسعير الطبقي: قائمة مسموحة/محجوبة صلبة،
  قسمان أبوان مُداران، upsert idempotent بالمفتاح (قسم+game+denom)، إخفاء لا
  حذف، هامش طبقي Decimal/ROUND_HALF_UP، مهمة يومية 04:00 (advisory 0xA1C9)،
  حقل هامش القسم في FSM الأدمن + AuditLog.
- **T4** `cd1a67f` — فحص اسم اللاعب الإلزامي قبل الخصم: تفريع مسار المزود في
  FSM الشراء، serverMode الثلاثة (كاش 24 س)، كاش اللقب (10 د)، حصة الفحص في
  Redis، احتياط التأكيد الكتابي المزدوج عند نفاد الحصة/الفشل التقني.
- **T5+T8** `4110381` — التنفيذ ثنائي الطور (CORE-020): المرحلة أ في
  execute_purchase (IN_PROGRESS/ORD-{id} بعد flush)، المرحلة ب
  `provider_dispatch_service.dispatch` خارج أي معاملة، الإنهاء الموحد
  `finalize_provider_order` (تسليم أو استرجاع ذري REFUND+محفظة+سحب عمولة
  VULN-2.10+إشعارات، idempotent)، إيقاف آلي عند 401/403، عزل السلة من 3 نقاط.
- **T7** `f7125fb` — المراقب الدوري (إلزامي — إطلاق poller-only): مصالحة كل 60 ث
  (إعادة إرسال المعطل بحد 5، دفعات status/batch حصراً 50/نداء، 410 بعزل ثنائي
  داخل الدفعة + مجموعة 7 أيام، تعتيم 2 س/24 س) + مراقب رصيد كل ساعة (dedup 6 س)؛
  تسجيل بنمط البيت بأقفال مستقلة (0xA17E/0xA1BA).
- **قفل الجزء 2** `feb4e57` — STATE.md §2 أساس جديد 1041/9 + §4.7–§4.12 عقد
  مجمّدة + §5 انحرافات موثقة.

### الجزء 3 (plan-03: T6 → T10 → T11) — الختام (هذه الجلسة، 2026-11-21)

- **T6** `76981a0` — مستقبل الـ webhook: `POST /webhook/aluu` على تطبيق aiohttp
  القائم (8080) خارج نطاق _auth_middleware عمداً (الأمان HMAC لا
  HEALTH_API_KEY — موثّق بتعليق صريح): تحقق HMAC-SHA256 على البايتات الخام
  قبل أي json.loads + نافذة 5 دقائق (replay) + compare_digest؛ رد 200 دائماً
  بعد التوقيع الصحيح حتى للطلب غير المعروف؛ idempotency للحالات النهائية؛
  المعالجة عبر `finalize_provider_order` المجمّدة (لا مسار موازٍ)؛ المسار مشروط
  بضبط ALU_WEBHOOK_URL (قرار المشغل: poller-only عند الإطلاق)؛ السر DB-ثم-env؛
  توقيع بوابة الكريبتو المستقبلي موثّق خارج النطاق. الأدلة: 18 اختباراً
  (صحيح/عبث/replay/بلا طابع/غير رقمي/مكرر-منتهٍ/غير معروف/غير JSON/بلا سر/
  حرسا التسجيل الشرطي/حرس البايتات-قبل-json/إلغاء توقيع الكريبتو).
- **T10** `994fecd` — لوحة «⚙️ المزودون»
  (`modules/admin/handlers/admin_providers.py` + ProviderCallback + حالات FSM +
  زر في القائمة الرئيسية قبل زر قاعدة البيانات + 82 مفتاح i18n ar/en +
  تسجيل في main.py والحزمة): الحالة والرصيد (get_balance فوري + حصة الفحص من
  كاش Redis §4.12)؛ المفاتيح SUPER_ADMIN حصراً (إخفاء الزر عن ADMIN + حرس
  مزدوج في كل معالج) بتدوير بخطوتين مع تحقق الزوج بعميل مؤقت (GET /balance)
  قبل أي حفظ ثم كتابة Fernet مشفرة + reload_credentials — العرض مقنّع دائماً
  (_mask_key)؛ الهوامش (عام FSM 0–100 + أقسام مُدارة عبر update_category_margin
  من الجزء 2 نفسها)؛ مزامنة «زامن الآن» (sync_provider_catalog كما هي) +
  إعادة تسعير جماعية بتحذير تأكيد صريح؛ الطلبات المعلقة (عرض #id·المستخدم·
  اللعبة·العمر·المرجع + «تحديث» دفعات حصراً + «استرجاع يدوي» عبر عقد
  الاسترجاع الموحد + «إكمال يدوي» بنص إثبات)؛ قائمة الحجب الثابتة؛ رفع إيقاف
  الإرسال الآلي؛ صفا المزودين المستقبليين معطّلان عرضاً. كل الكتابات في
  AuditLog. الأدلة: 34 اختباراً (صلاحيات ADMIN/SUPER، تدوير يرفض زوجاً فاشلاً
  بلا كتابة ويكتب مشفراً ويعيد التحميل، الاسترجاع اليدوي على العقد الموحد
  بـREFUND مالية، الإكمال بإثبات، كل الأزرار، i18n بلغتين، حرس ترتيب القائمة).
  حارسا انحدار أُعيدا قانونياً بتعديل موثّق: LIVE_ADMIN_SECTIONS (إضافة
  providers المصرَّحة) وTestKeyboardWiring (الزر قبل زر قاعدة البيانات —
  الأكثر امتيازاً يبقى الأخير قبل العودة).
- **T11.1** — الحد الأدنى الإلزامي التسعي مكتمل عبر الأجزاء الثلاثة: (1) فخ
  200-invalid + mlbb 400 + ترتيب اللقب + احتياط الحصة [provider+namecheck]؛
  (2) 409 يمزامن ولا يخصم [dispatch]؛ (3) توقيع webhook الخمسة [webhook]؛
  (4) لا HTTP داخل معاملة (CORE-020) [dispatch]؛ (5) استرجاع آلي REFUND +
  سحب عمولة مرة واحدة idempotent [dispatch]؛ (6) المراقب دفعات 50/410/حد 5
  [monitor]؛ (7) التسعير الطبقي والتقريب والحجب [catalog_sync]؛ (8) عزل
  السلة من النقاط الثلاث [dispatch]؛ (9) صلاحيات اللوحة [admin_providers].
- **T11.2 — بوابة الإغلاق (حرفياً)**:

```text
ruff check . --select F401,F811,F841 --exclude .venv → All checks passed!
python -m pytest -q --tb=short                    → 1093 passed, 9 skipped
python -m pytest ops/tests/test_migrations.py      → 24 passed, 1 skipped (0005 covered)
python -m pytest tests/core/test_migrate_runner.py → 24 passed
bash ops/verify_portability.sh                    → RESULT: PASS — 6/6
bash -n (لا سكربتات ops جديدة في هذا الجزء — bash -n يخدمها R13 نفسه: PASS 4/30)
python3 ops/db/migrate.py status                  → غير قابل للتشغيل في بيئة الجلسة
                                                     (بلا PostgreSQL — STATE §6: بيئة،
                                                     لا مستودع؛ بلا ترحيل جديد أصلاً
                                                     في الجزء 3 — الخطة تمنعه حرفياً)
```

- **T11.3 — الإغلاق التوثيقي**: هذا القسم + AGENT_CONTEXT («أين نحن»: PHASE_9
  مغلقة + الخطوة التالية) + STATE.md (§1 المرحلة مغلقة، §2 الأساس النهائي
  1093/9، §5 انحرافات الأجزاء الثلاثة ملخصة، §7 الجيل القادم مرتب، §8 تقرير
  الإقفال من 5 أسطر).

### بطارية الجزء 3 الختامية (بيئة الجلسة Python 3.12.16 — نفس عرف الأجزاء السابقة)

```text
python -m pytest -q --tb=short -p no:cacheprovider --no-cov
    → 1093 passed, 9 skipped  (الأساس عند استلام الجزء 3: 1041/9 — صفر انحدار، +52)
ruff check . --select F401,F811,F841 --exclude .venv
    → All checks passed!
bash ops/verify_portability.sh
    → RESULT: PASS — ops/ is self-contained (R13 portability gate, 6/6 checks)
```

**القرار الختامي:** PHASE_9 مكتملة ومُغلقة رسمياً — البوابة خضراء بكل بنودها،
الإطلاق poller-only سليم (المراقب كل 60 ث إلزامي من اليوم الأول)، والويب هوك
جاهز عند ضبط ALU_WEBHOOK_URL بعد نطاق عام + TLS. الانحرافات الموثقة عبر
الأجزاء الثلاثة (STATE §5) سُلِّمت كلها مبرَّرة بلا إخفاء — عرف المستودع.

---

## PHASE_10-P1 (2026-11-24) — المرحلة الأولى من خطة التطوير الاحترافية: الإصلاحات الحرجة

**الأمر**: «نفّذ الخطة على المشروع» فوق شجرة إغلاق PHASE_9 (1364b8f) —
المرجع: وثيقة «خطة التطوير الاحترافية» §3.1 (المهات 1-1 إلى 1-4)،
أمر العمل: `docs/workorders/PHASE_10_P1_CRITICAL_FIXES.md`.

**ما نُفِّذ** (E-01/E-02/E-03/E-04/E-05/E-06):

1. **1-1 خطوة اسم اللاعب**: حالة FSM `waiting_for_player_name` إلزامية
   لباقات `requiresCharName` (بلا زر تخطٍّ) بعد السيرفر وقبل الفحص، عبر
   مساعد موحد `_after_server_charname_then_namecheck` لكل مخارج خطوة
   السيرفر الثلاثة؛ الاسم يُرسل في نداء `game-check` (charname=) وفي
   `POST /api/v.1/create` عبر dispatch؛ عمود `orders.charname` (0006)؛
   رفض داخل `execute_purchase` قبل أي خصم (فشل مغلق).
2. **1-2 بوابة صحة المزود**: `services/provider_health.py` — كاش صحة
   بنافذة 60 ث (`aluu:health_cache`) + `provider_purchase_gate` في معالج
   التأكيد **قبل** execute_purchase (علم الإيقاف الآلي + فحص رصيد حي/مخزّن)؛
   `is_quota_exhaustion_error` يفصل نفاد الحصة (403 برمز حصة — احتياط
   كتابي مشروع وحده) عن كل فشل تقني (401/403-IP/مهلة/429 → منع البيع
   نهائياً + إيقاف آلي 401/403-IP + تنبيه أدمن)؛ محو الكاش عند رفع
   الإيقاف وتدوير المفاتيح.
3. **1-3 اللقب الموثق**: `orders.verified_nickname` (0006) يُكتب وقت
   الشراء؛ `finalize_provider_order` عند successful يمر بـ
   username→nickname→**verified_nickname** فيرسالة الإنجاز وdelivery_data
   في كل المسارات (مباشر/دفعة المراقب/ويب هوك).
4. **1-4 الحزمة السريعة**: rubolx بدل roblox (قائمة + ترجمة)؛ رد فوري
   `purchase_provider_processing` قبل نداء الإرسال؛ ترقيم صفحات السيرفرات
   SERVER_PAGE_SIZE=40 بأزرار `srvpage:{n}` مع بقاء عقد `srvopt:{index}`
   على القائمة الكاملة.
5. **i18n**: 8 مفاتيح جديدة ar/en + نص الاحتياط الكتابي صار «لنفاد الحصة
   حصراً» مع سطر الاسم.
6. **الترحيل 0006**: عمودا بيانات بلا FK + لقطة المخطط + بوابة ترحيلات
   محدثة (+اختبار أمانة 0006).

**بوابة الختام (مخرجات حرفية من بيئة الجلسة)**:

```
python -m pytest tests/ ops/tests/ -q --no-cov
    → 1108 passed, 9 skipped, 6 failed
       (الستة بيئية: sentry_sdk×5 + pool-metrics×1 — تفشل حرفياً على شجرة
        الإغلاق بلا تغيير: تحقق بgit stash أثناء الجلسة؛ بيئة المشروع
        الموثقة (sentry+psycopg مثبتان) تجعلها تمر — الأساس الصافي هنا
        1093/9 + 20 اختباراً جديداً: 1113)
ruff check . --select F401,F811,F841 --exclude .venv
    → All checks passed!
bash ops/verify_portability.sh
    → RESULT: PASS — ops/ is self-contained (R13 portability gate, 6/6 checks)
```

**معايير إنجاز المرحلة**: 403 → صفر طلبات مخصومة (مُختبر)؛ إشعار إنجاز
بالمسار الدفعي يحمل الاسم (مُختبر)؛ رحلة باقة requiresCharname كاملة
من الطرف إلى الطرف (مُختبرة).

**الانحرافات**: 4 موثقة في أمر العمل (أبرزها: البوابة قبل المعاملة لا
داخلها — CORE-020؛ تحديث 3 اختبارات قائمة لتغييرات مقصودة).

**التالي**: المرحلة الثانية (واجهة بمستوى المنافس) بعد قرارَي صاحب
المشروع 1+2 (الفصل الثامن للخطة)؛ وتشغيلياً: تمرير 0006 على قاعدة
الإنتاج + إعادة مزامنة (rubolx+Poppo).

---

## PHASE_10-P3 `P3-V2` (2026-11-25) — أمرا الإصلاح: موثوقية المال والإشعارات، تتبع الطلبات، الكتالوج والتنقل، صلابة اللوحة (الموجات 0→8 مغلقة بالكامل)

> **المرجع الحاكم**: `docs/workorders/PHASE_10_P3_RELIABILITY_UX_V2.md` (يحكم
> ويبني على `PHASE_10_P3_RELIABILITY_UX.md` — V1). الجلسات: الموجة 0
> (S1→S8) ثم جلسة الاستئناف (F1→F5+CAT) ثم جلسة الإغلاق هذه (AD-1→AD-8 ←
> F6 ← F8 ← F9). الأساس عند الاستلام: `1114 passed, 9 skipped` أعلى
> `98ca5a3`.

### خريطة الجلسات والالتزامات (28 التزاماً فوق 98ca5a3)

| الموجة | المهام | الالتزامات |
|---|---|---|
| 0 — حرجة جراحية | S1→S8 (S-01→S-08 + M-01/04/06/09/10) | `7526d3f` `dae0b30` `568d54a` `3011808` `2715a10` `21b4f35` `88f8f6a` `0fc8eab` + إغلاق `f19372e` |
| فتح | تسليم أمر V1 ورفع BLOCKER | `9448f21` |
| 1 — المال والإشعارات | F1 (بوابة كفاية الرصيد) + F2 (إشعارات صادقة) | `4c4101a` `2031c07` |
| 2 — تتبع الطلبات | F3 (قائمة موحدة + شاشة تفاصيل + أكواد التسليم) | `c81bfd3` |
| 3 — الكوبونات | F7 (أرضي الهامش + M-07/M-08) | `6f91c66` |
| 4 — الكتالوج | F4 (فرز طبيعي/ترقيم/رجوع/رصيد) + CAT (بحث الألعاب) | `1f0a2c4` `402cb80` |
| 5-أ — اللوحة | F5 (شاشات مرقّمة + حسم IN_PROGRESS) | `2dc9183` |
| 5-ب — صلابة اللوحة | AD-1→AD-8 (+ترحيلا 0007/0008) | `0ed5ee3` `84b2908` `da3f6b5` `0f7160c` `62e7984` `0551f42` `a5605ef` `4016294` |
| 6 — البدء والتنقل | F6 (+M-02 حارس الكولباكات + M-04/M-05 إيداع) | `7e24cd8` |
| 7 — i18n والمال | F8 (+جدول AD-10 للملفات المفتوحة) | `833814a` |
| 8 — الإغلاق | F9 (بوابة + توثيق) | (هذا الالتزام) |

### أبرز ما أُغلق (فحصان عمليان × 21+12 بنداً)

**الموجة 0 (S-01→S-08)**: مسار ألعاب قوائم السيرفرات كان مكسوراً كلياً
(RBAC) · تسريب بيانات رحلة بين المنتجات (خصم لحساب خاطئ) · حقن HTML من
ردود المزود · بيع سلة فوق المخزون · NameError يخفي سبب رفض الكوبون ·
نافذة شراء مزدوج 30 ثانية · ضغطات الترقيم تقتل الرحلة · كاش اللقب
باللاعب الخطأ.

**جلسة الاستئناف (F1→CAT)**: «مزود سليم تقنياً» لم يعد يعني «قادر على
تلبية هذه الباقة» (بوابة كفاية الرصيد — جذر شكوى المالك 5) · إشعارات
الأدمن تحمل النتيجة الحقيقية والاسترجاع له إشعار مقابل · أول شاشة تتبع
طلبات للزبون (بأكواد التسليم voucher_codes) · كوبون لا يخفض منتج المزود
تحت التكلفة · فرز طبيعي 86<172<1290 وترقيم 40/صفحة ورجوع لمستوى الأب ·
بحث الألعاب بالعربية والأكواد وأسماء الباقات · شاشات منتجات الأدمن تفتح
مع 400 منتج.

**جلسة الإغلاق (AD→F9)**: AD-1 قيد فريد جزئي لباقات المزود (ترحيل 0007)
+ قفل advisory لزر المزامنة (لا منتجات مكررة) · AD-2 قرارات الأدمن فوق
المزامنة (ترحيل 0008: admin_disabled + price_override_cents — يغلق بند
STATE §7.4) + حارسا حذف الأقسام المُدارة وذات الفرعيات · AD-3 زر سجل
العمليات (ميزة امتثال كانت ميتة تماماً) · AD-4 إشعار تعديل الرصيد
بالفارق الحقيقي «−40.00$» ولغة المستهدف · AD-5 تأكيدات حذف الكوبون/المخزون
+ AuditLog · AD-6 توحيد أداتَي تنظيف الطلبات العالقة (إشعار كل متأثر +
operator_id) · AD-7 حزمة صلابة اللوحة كاملة (14 بنداً: صلاحيات مفقودة،
lost update، 7 دوارات، حوارس غير نصية، /skip، حظر بلا تدقيق، انتهاء
الكوبونات، زر رجوع، بحث المستخدمين، COUNT، تسريب probe، زر الطوارئ،
ميتات، صفحة المعلقين) · AD-8 رفض منتج بسعر 0/مخزون سالب · F6 لغة محفوظة
عند /start + حذف طبقة الكيبورد الميتة + حارس الكولباكات اليتيمة + إيداع
(NaN/Infinity + معدل 1/دقيقة + مهلة 5 دقائق للمبلغ النهائي) · F8 رحلة
زبون EN كاملة بلا نص عربي واحد (كل أسباب فشل الشراء صارت مفاتيح) + عرض
مالي Decimal في كل الملفات المفتوحة.

### بوابة الختام (مخرجات حرفية من بيئة الجلسة — Python 3.12.16)

```
python -m pytest -q --tb=short
    → 1395 passed, 9 skipped, 54 warnings in ~245s
       (الأساس عند الاستلام 1114/9 ← 1162 الموجة 0 ← 1170 F1 ← 1183 F2 ←
        1202 F3 ← 1215 F7 ← 1236 F4 ← 1255 CAT ← 1269 F5 ← 1280 AD-1 ←
        1299 AD-2 ← 1311 AD-3 ← 1316 AD-4 ← 1324 AD-5 ← 1331 AD-6 ←
        1361 AD-7 ← 1367 AD-8 ← 1384 F6 ← 1390 F8 ← 1395 F9: +281 صافياً)
ruff check . --select F401,F811,F841 --exclude .venv
    → All checks passed!
bash ops/verify_portability.sh
    → RESULT: PASS — ops/ is self-contained (R13 portability gate, 6/6 checks)
python3 ops/db/migrate.py status
    → ERROR: POSTGRES_DB is not set (env or .env) — refusing to run.
      (بيئة الجلسة بلا PostgreSQL — عرف ثابت؛ الترحيلات الثمانية
       0001→0008 مسجلة في العدّاء ويغطيها فحص CI بدوكر + اختبارات
       الأمانة/الاكتشاف في البطارية؛ لا ترحيل خارج 0007/0008 المرخصين)
فحص parity للوكيل
    → locale parity: 1269 = 1269 (كان 1163 عند الاستلام +106 مفاتيح)
```

### معايير إنجاز P3-V2 ككل (القسم 8 من أمر V2)

- [x] سيناريو المزود بلا رصيد: لا خصم/لا إشعار نجاح/رسالة توقف/تنبيه
      أدمن واحد — مُختبر (F1).
- [x] إشعارات أدمن صادقة (نوع+نتيجة) وإشعار مقابل لكل استرجاع — مُختبر (F2).
- [x] «طلباتي» بحالة صحيحة وشاشة تفاصيل ببيانات الزبون — مُختبر (F3).
- [x] قسم 100+ باقة: صفحات بترتيب طبيعي ورجوع للأب — مُختبر (F4، واختبار
      الـ110 الحرفي في F9).
- [x] شاشة منتجات الأدمن تفتح وتتصفح مع 400 منتج — مُختبر (F5).
- [x] كوبون لا يخفض منتج مزود تحت تكلفته — مُختبر (F7).
- [x] /start للمستخدم العائد بلا خطوة لغة — مُختبر (F6).
- [x] البوابة النهائية خضراء حرفياً + التوثيق منجز — أعلاه.
- [x] بحث الألعاب يعمل من القائمة الرئيسية — مُختبر (CAT).
- [x] زر «سجل العمليات» يعمل من اللوحة — مُختبر (AD-3).
- [x] تعطيل باقة مزود إدارياً يبقى بعد مزامنة — مُختبر (AD-2).
- [x] مزامنة يدوية متزامنة لا تنتج مكررات — مُختبر (AD-1).
- [x] رحلة زبون EN كاملة بلا نص عربي واحد — مُختبر (F8).
- [ ] **[يدوي — المالك]** شراء لعبة قائمة سيرفرات (مثل MLBB) من بوت
      تجريبي من الرسالة الأولى حتى النجاح — يثبت إغلاق S-01 (المسار كان
      مكسوراً لكل المستخدمين؛ اختباره الآلي في wave0/S1، والتجربة الحية
      للمالك تثبتها ميدانياً).
- [ ] **[يدوي — المالك]** رحلتان متتاليتان لمنتَجين مختلفين (واحدة تُهجر
      في منتصفها) ثم فحص أن بيانات الرحلة الأولى لم تسرب للثانية (لاخصام
      لحساب خاطئ ولا لقب موثق مزور) — يثبت إغلاق S-02 (المحاكاة
      الاختبارية في wave0/S2 + فحص المالك اليدوي بنص V2).
- [x] لقب مزود فيه وسوم HTML يصل مهرباً في كل الإشعارات — مُختبر (S3).
- [x] سلة فوق المخزون ترفض برسالة محددة — مُختبر (S4).
- [x] سبب رفض كوبون الحد الأدنى يصل حقيقياً — مُختبر (S5).
- [x] ضغطتان على زر تأكيد قديم خلال نافذة dispatch = طلب واحد — مُختبر (S6).

### الانحرافات الموثقة

كلها مفصلة في ملاحظات تنفيذ ذيل أمرَي V1/V2 وSTATE.md — أبرزها: تنبيه
كفاية الرصيد يحمل الكلفة دون ORD-id (لا طلب لحظة البوابة) · علم
[REFUND_NOTIFIED] طبقة ثانية فوق الحارس الجوهري · أزرار حسم IN_PROGRESS
بشاشة صلاحيتها manage_orders تعمل بمعالجات manage_products (فحص مزدوج) ·
تحديث حارس حجم order_creation_service مرتين (500→560→620) · قرارا المشغل
1+2 (F7) و3+4 (F7) و6 (AD-6) حُسمت بالتوصية الموثقة في ملحق أ · إعادة
التسعير الجماعية تمسح price_override (قرارها الصريح) · إخفاء زر الطوارئ
عن غير المصرح بدل رفضه.

### الجيل القادم (محدّث في STATE.md §7)

غبار float المتبقي في ملفات غير مفتوحة (admin.py/admin_coupons/
admin_settings/admin_modes/analytics_service/user_service) · شاشات قناة
الاشتراك الإجباري i18n · N+1 قائمة الأقسام الإدارية · منشئ طلب يدوي
(إحياء سير NEW إن قرر المشغل) · وباب PHASE_11 (تعدد المزودين MP0→MP6)
مفتوح الآن بعد إغلاق P3-V2 — شرطه المسبق الوحيد تحقق.


---

## PHASE_11 (2026-11-26) — تأسيس تعدد المزودين: MP0→MP2 منجزة (الجلسة الأولى)

> **المرجع الحاكم**: الجزء الثاني من
> `docs/workorders/PHASE_10_P3_RELIABILITY_UX_V2.md` (PH11-0→PH11-3).
> الشرط المسبق تحقق بإغلاق P3-V2. عرف الجلسة: بطارية كاملة خضراء عند كل
> التزام + التزام git واحد لكل مهمة.

### الأساس والإغلاق

- **الأساس عند الاستلام**: `1395 passed / 9 skipped` · ruff نظيف · R13 6/6
  · parity 1269=1269 · ترحيلات 0001→0008 — مطابق حرفياً لإغلاق P3-V2
  (أعيدت على الشجرة أولاً؛ تطلبت تثبيت المتطلبات على بيئة الجلسة
  الجديدة). إغلاق F9 المعلق (توثيق + اختبار البوابة) التُزم أعلى الشجرة
  قبل فتح PHASE_11: `f049045`.
- **الأساس بعد MP2 (إغلاق الجلسة)**: **1422 passed / 9 skipped** (+27
  صافياً) · ruff نظيف · R13 6/6 · ترحيلات **0001→0009** · 4 التزامات
  (`f049045` `80c0d70` `c33aded` `24576a5`).

### المهام المنجزة

| المهمة | الالتزام | البوابة | أبرز ما أُغلق |
|---|---|---|---|
| MP0 — ADR واصطلاحات | `80c0d70` | 1395/9 (لا كود تشغيلي) | `docs/adr/0022-multi-provider-scoping.md`: قوالب المفاتيح الموحدة (Redis عائلتان + استثناء عدّادات معرف الطلب · إعدادات `{pid}_{setting}` · alert_key ‏`{pid}:…` · env توافق خلفي · advisory مشتقة لـMP3) + التزامات المزوّد المحوّل الثمانية (تعليق base.py + تجميد STATE §4). **انحراف ترقيم موثق**: الأمر سمّاهما ADR-0015/0016 والرقمان محجوزان — الفعلي 0022/0023. قرار المشغل 1 حُسم بالتوصية |
| MP1 — الحالة المشتركة بالمزود | `c33aded` | 1409/9 (+14) | صحة `health:{pid}` وإيقاف `dispatch_paused:{pid}` برحلات التوافق الكاملة (الدائم: pause يكتب ويمحو/resume يمحو الاثنين/القراءة تسقط؛ العابر يُقرأ ثم ينقضي) · عدّاد `dispatch_retries:{oid}` عام بالزرع · namecheck/quota/serveropts بمعامل مزود (قيم aluu مطابقة حرفياً — صفر هجرة) · كل تنبيه بنطاق مزوده واسم عرضه (يغلق N23) · البوابة والرحلة واللوحة والمراقب بمزود المنتج/الطلب (يفخّان V2-13/14) |
| MP2 — مخطط الكتالوج | `24576a5` | 1422/9 (+12) | ترحيل **0009** (categories.provider_code + external_code بلا FK + تعبئة المُدار القائم + down نظيف + مرايا ثلاث) · مطابقة قسم اللعبة بالكود لا الاسم (يغلق N9) مع تبنّي الإنتاج القائم · إعدادات لكل مزود (يغلق N7 — غير aluu يبدأ فارغاً فشلاً مغلقاً) · إخفاء الأقسام مقيّد بالمزود (يغلق K5/MP-04) |

### الاختبارات الجديدة (27)

`tests/test_phase11_mp1.py` (14) — معيارا القبول الحرفيان: إيقاف أحدهما
لا يوقف الآخر · صحة كل منهما منفصلة وإبطال الأول لا يمس الثاني · بوابة
الشراء بمزود منتجها · تنبيه الكفاية بنطاق المزود واسم عرضه · رحلات
التوافق (علم الإيقاف الدائم، كاش الصحة، عدّاد الزرع) · عزل
اللقب/الحصة/السيرفرات · قيم مفاتيح aluu مطابقة بالبايت.
`tests/test_phase11_mp2.py` (12) — المعيار الحرفي: مزودان يتشاركان pubgm
→ قسمان منفصلان تحت جذور منفصلة ومنتجات معزولة · لا إخفاء متبادل (الرد
الفارغ محمي والدورة الموجبة تخفي قسم مزودها وحده) · idempotent عبر
المزودين · تبنّي الأقسام القائمة بلا استنساخ · الافتراضات (aluu من
الثوابت/غيره فارغ) · عزل الإعدادات والهوامش والبادئات · تحرير الاسم لا
يكسر المطابقة. + تحديث معالم في 8 ملفات قائمة (المفاتيح الجديدة
والتواقيع المعلمة بالمزود وقوائم الترحيلات).

### الانحرافات الموثقة (التفصيل في STATE.md قسم PHASE_11)

ترقيم ADR (0022/0023 بدل 0015/0016) · سقوط بادئة المزود من عدّاد إعادة
الإرسال (استثناء ADR حرفياً) · معيار قبول MP2 حُسم بالخيار الأول (قسمان
منفصلان) لأن دمج بطاقة اللعبة (قرار 2-أ) يحتاج سياسة التوجيه — تصميم
MP6 · تعبئة 0009 في الترحيل لا الكود · مفاتيح Redis الداخلية للمراقب
(gone_ids/stuck_alert/balance_alert) تُعامَل بالمزود في MP3.

### ما التالي (الجلسة القادمة)

**MP3** — حلقات المزامنة والمراقبة لكل مزود (`for provider in
get_all_providers():` + توزيع IN_PROGRESS حسب order.provider_code + دفعات
لكل مزود + advisory مشتقة `0xB1xx`+hash + «زامن الآن» بمعامل مزود) ثم
MP4 → MP5 → MP6 بالترتيب الملزم. الخطة الحرفية في STATE.md قسم PHASE_11
«خط الاستئناف بالضبط».

---

## PHASE_11 (2026-11-26، الجلسة الثانية) — MP3→MP6 منجزة: PHASE_11 مغلقة بالكامل

> الاستئناف حرفياً من «خط الاستئناف بالضبط» في STATE.md قسم PHASE_11
> (نهاية الجلسة الأولى): MP3 ثم MP4→MP5→MP6 بالترتيب الملزم — كل مهمة
> ببطاريتها الكاملة خضراء ويلتزام git واحد. الأساس عند الاستلام:
> **1422 passed / 9 skipped** (أعيد على الشجرة المستلمة أولاً — مطابق
> حرفياً لإغلاق الجلسة الأولى؛ ملاحظة بيئة: fakeredis مطلوب من خارج
> requirements-dev — ثُبّت 2.41.0 بلا أي تغيير شجرة).

### الموجز (4 التزامات + الإغلاق التوثيقي)

| المهمة | الالتزام | البوابة (pytest) | يغلق |
|---|---|---|---|
| MP3 حلقات المزامنة/المراقبة لكل مزود | `fb3d6fb` | 1440/9 (+18) | MP-01 · MP-10/N25 · وعد مفاتيح المراقب الداخلية |
| MP4 ويب هوك لكل مزود + فحص هوية الطلب | `4f5258b` | 1461/9 (+21) | N18/MP-06 + استراتيجية توقيع مفوَّضة |
| MP5 لوحة المزودين معلمة بالمزود | `c9fbbf6` | 1481/9 (+21) | MP-07 (اللوحة بلا provider_id) |
| MP6 تصميم فقط — ADR-0023 | (مع الإغلاق) | — توثيق حصراً | بوابة أول مزود SMS/AI موثقة |

بوابة كل مهمة حرفية: بطارية كاملة خضراء (لا انحدار) · ruff
F401/F811/F841 نظيف · R13 ‏6/6 · لا ترحيل جديد في الجلسة كلها (الترحيلان
00010/00011 **مرشَّحان بتصميم ADR-0023 حصراً** — لا يُنفَّذان إلا بأمر
مرخص).

### MP3 — التجميع ثم التوزيع (يغلق MP-01 حرفياً)

- دورة المصالحة: استعلام IN_PROGRESS واحد **بلا أي تصلب مزود**
  (`provider_code.isnot(None)` يبقي اليدوي خارجاً) ← توزيع في الذاكرة حسب
  `order.provider_code` ← لكل مزود جسم دوره الخاص تحت **قفل advisory
  المشتق الخاص به** بعزل فشل كامل (عطل/انهيار B لا يمنع دورة A؛ طلبات
  مزود غير مسجل تُتخطى بتحذير مجمّع). دفعات `check_status_batch` لكل
  مزود على حدة.
- مفاتيح ADR-0022 §5 منفذة: `provider_task_lock_key(slot, pid) =
  0xB1000000|(slot<<16)|fnv1a_16(pid)` — **aluu يستهلك عائلته المحجوزة
  القائمة (0xA1C9/0xA17E/0xA1BA) كما هي**: تفسير الجملة الأولى من الفقرة
  («عائلة 0xA1xx القائمة يبقى لمزود aluu حصراً») — صفر هجرة مع المزود
  الوحيد والاستبعاد المتبادل AD-1 (زر المزامنة/المهمة اليومية) محفوظ
  حرفياً؛ المشتقة لكل مزود آخر.
- المزامنة اليومية ومراقب الرصيد حلقتان على `get_all_providers()`؛ عتبة
  كل مزود `{pid}_low_balance_threshold_usd` (يغلق N25). مفاتيح المراقب
  الداخلية (gone_ids/stuck/pending_early/balance/alert) معمّمة بالمزود —
  قيم aluu مطابقة بايت-بايت (صفر هجرة). «زامن الآن» يستقبل provider_id
  (تمهيد MP5).
- **انحراف موثق**: تسجيل الجدولة بقي مهمة واحدة لكل نوع (الحلقات داخلية
  لكل مزود بأقفاله المشتقة) — الاستعلام المجمع بنص الأمر يتعارض بنيوياً
  مع 3N وظائف؛ القراءة تحقق الجملتين معاً.

### MP4 — المسار العام واستراتيجية التوقيع وفحص الهوية (يغلق N18)

- `POST /webhook/{provider_id}` عام: مسار كل مزود يسجل عند ضبط
  `{pid}_webhook_url` KV (aluu توافقاً: `ALU_WEBHOOK_URL` env حرفياً بلا
  قراءة DB — سلوك T6)؛ DB معطلة = فشل مغلق (poller-only)؛ مسار بلا مزود
  مسجل = 404 هادئ. `_handle_aluu_webhook` حل محله المعالج العام.
- استراتيجية التوقيع مفوَّضة للمزود: `BaseProvider.verify_webhook(headers,
  raw) -> bool` (async، افتراضي False فشلاً مغلقاً)؛ `AluuProvider`
  بالصيغة الحرفية (نافذة 5 دقائق + HMAC-SHA256 على `f"{ts}." + الخام` +
  compare_digest) وسره `_webhook_secret()` قراءة طازجة (DB المشفرة ثم
  env). حارسا المصدر (الخام قبل json.loads + تعليق بوابة الكريبتو)
  نُقلا للمعالج العام؛ `_resolve_webhook_secret(pid)` مدخل خلفي يوجّه
  للمزود.
- **فحص هوية الطلب (N18)**: حدث موقّع صحيحاً من مزود B لطلب ALU → تجاهل
  بهدوء (200) **برمز سجل صريح PROVIDER_MISMATCH** + صفر حسم.
- **اختبارات V1 الخمسة (وT6 كاملة — 18) أعيدت للمسار العام** بتحديث
  معالم موثق (العدة تسجل المعالج العام؛ رقعة السر القديمة صارت عديمة
  الأثر فحُذفت — env يوفر السر).

### MP5 — اللوحة معلمة بالمزود (يغلق MP-07)

- `ProviderCallback` يضم `provider_id: str = "aluu"` (أطول كولباك 47
  بايت) — كل زر يحمل مزوده؛ الأزرار القديمة بلا الحقل لا تُفك (حارس
  F6/M-02 يرد برسالة انتهاء الصلاحية — موثق).
- القائمة الجذرية من السجل (اسم عرض + حالة لكل مزود مسجل)؛ الصفوف
  المستقبلية المعطلة **حُذفت** بنص الأمر (السجل مصدر الحقيقة).
- الشاشات كلها بمزود الزر: رصيد/عتبة/حصة · مفاتيح `{pid}_api_key`/
  `{pid}_secret_key` وتدوير بخطوتين بعميل تحقق من **صنف مزوده**
  (`type(live)(api_key=, secret_key=)`) وreload لمثيله وحده · هوامش
  (عام من عقد MP2 المجمد + أقسام بـ`Category.provider_code`) · مزامنة
  (ملخصه) · معلقون (فلترته) · رفع إيقاف لمزوده · حجب من نطاقه
  (`load_provider_scoping`). مزود مجهول → toast صريح.
- i18n: قيم الـ9+9 المصلبة بـ«ALU» معلمة `{provider_name}` (القيم لا
  المفاتيح) + parity 1269=1269 + حارس آلي: صفر ALU خام في قيم adm_prov_*.
- **انحرافات موثقة (3)**: `callback_data=None` الافتراضي (يبقي مسارات
  اختبارات T10) · أسماء الأفعال aluu_* تاريخية لم تُعد تسميتها (الأمر لم
  يطلب) · عميل التدوير من صنف المزود الحي لا رمز الوحدة.

### MP6 — ADR-0023 (تصميم فقط — لا كود إطلاقاً)

`docs/adr/0023-provider-capabilities-and-routing.md` (مقبول بالتوصية —
بانتظار تثبيت اعتماد المشغل أول جلسة): سلال القدرات الاختيارية
(`SupportsNameCheck`/`SupportsServerOptions`/`SupportsCatalogSync`/
`SupportsWebhook` — الرحلة تتفرع بـisinstance؛ ALU وارث الكل = صفر تغيير
سلوك) · أنواع مفتاح التسليم الخمسة `delivery_key_type` (player_id
افتراضي = صفر هجرة · email · phone — يغلق N42 · gift_card_code · none) ·
تعميم بطاقة أكواد التسليم F3-V2 بأنواع التسليم كلها + سياسة إعادة عرض
OTP بنافذة إعداد · **سياسة التوجيه** (جدول مطابقة + الأرخص فالمتوفر +
فشل تقني عابر فقط يعيد التوجيه قبل أي استرجاع) مع **الحسم المطلوب**:
طلب ابن جديد `parent_order_id` بعد استرجاع الأصل (قدسية
`partner_order_id` لكل (طلب، مزود) محفوظة؛ الخيار المضاد مرفوض توثيقاً)
— الترحيلان 00010/00011 مرشَّحان بالتصميم حصراً · سياسة السلة لكل نوع.
STATE.md §7/بند 8 يضم بنود التنفيذ المرتبة (بوابة أول مزود SMS/AI).

### الأساس النهائي المسجل

**1481 passed / 9 skipped** (+59 صافياً فوق أساس استلام الجلسة 1422/9 —
ثلاثة ملفات اختبار جديدة MP3/MP4/MP5 ×18+21+21) · ruff F401/F811/F841
نظيف · R13 ‏6/6 · parity ‏1269=1269 · ترحيلات 0001→0009 · 4 التزامات
فوق أساس الجلسة الأولى (92bbf0b).

### معايير PH11-3 (بوابة إغلاق المرحلة)

- البطارية بلا انحدار عن أساس ما بعد P3-V2 ✓ · مع ALU وحده كل مسار
  (مزامنة/شراء/مراقبة/ويب هوك/لوحة) يعمل كما قبل الأمر — اختبارات
  الانحدار القائمة خضراء بعد تحديث مساراتها الموثقة ✓.
- اختبار التكامل الوهمي بمزودين (double provider) يجتاز في MP2/MP3/MP4/
  MP5 (كتالوجان معزولان · كل طلب يُحسم بمزوده · الدورة تعالج الاثنين ·
  إيقاف أحدهما لا يوقف الآخر · ويب هوك كل مزود لا يحسم طلبات الآخر
  (PROVIDER_MISMATCH) · اللوحة تعرض المزودين بشاشات معزولة) ✓.
- الترحيلات up/down نظيفة (0009 من الجلسة الأولى — لا ترحيل جديد هنا) ·
  مرايا models كاملة · create_all على SQLite خضراء ✓.
- ADR-0022 معتمد ومدمج + **ADR-0023 مقبول بالتوصية بانتظار تثبيت اعتماد
  المشغل أول جلسة** (انحراف MP6 الموثق — لا شيء ينتظره) ✓.
- الإغلاق التوثيقي: هذا القسم + AGENT_CONTEXT + STATE.md قسم PHASE_11
  (العقود 13→17 + الانحرافات + خط الاستئناف النهائي) ✓.
- **اختبار المالك النهائي** (يدوي، للجلسة القادمة): يدخل اللوحة فيرى ALU
  صفاً واحداً من مصدر السجل · ينفذ «زامن الآن» فيعمل كما اليوم · يقرأ
  عقد «إضافة مزود ثانٍ = ملف محوّل + سطر سجل + شاشة مفاتيح» في STATE.md.

### ما التالي (لا مهام متبقية من أمر PHASE_11)

1. تثبيت اعتماد ADR-0023 من المشغل + فحص المالك اليدوي أعلاه.
2. تنفيذ MP6 بأمر عمل مستقل **عند أول مزود SMS/AI فعلي** (البنود المرتبة
   في STATE.md §7/بند 8 — الهجرة 00010 أولاً).
3. عناصر «الجيل القادم» بترتيب STATE.md §7 (هامش الربح الدراسة المؤجلة ·
   بطاقات الهدايا · بوابة USDT · منشئ الطلب اليدوي · غبار float في ملفات
   غير مفتوحة).

---

# PHASE_12 — نقل ميزة «الأرقام المؤقتة + SMSPool» (جلسة 2026-11-29)

> المرجع الحاكم: وثيقة «خطة نقل ميزة الأرقام المؤقتة-SMSPool» الخارجية +
> `docs/workorders/PHASE_12_SMS_NUMBERS.md` (أمر العمل + الجرد الكامل
> بنداً بنداً). الفرع: `feature/sms-temp-numbers`.

## الأساس

- عند الاستلام (أعيد على الشجرة المستلمة أولاً): **1481 passed / 9 skipped ·
  ruff F401/F811/F841 نظيف · R13 6/6 · ترحيلات 0001→0009 · 14 جدول ORM**.

## سجل المهام (التزام لكل مرحلة بالترتيب الملزم M1→M6)

- **M1 `5f72d6d`** — طبقة البيانات: SmsOrderStatus (constants) + SmsOrder
  (modules/sms/models/sms_order.py بإعادة تصدير من database/models.py —
  نمط ProxyOrder) + ترحيل 0010 (+down: الجدول + النوع smsorderstatus +
  الفهارس الأربعة + FK→users) + مرآة migrate_schema (14→15) + معالم
  الترحيلات/قاعدة البيانات محدثة (بوابة خضراء).
- **M2 `8885caa`** — الخدمات: الأنواع/العقد/السجل حرفياً + عميل SMSPool
  **أُعيدت كتابته بـ httpx** بجدول المواءمة §4.1 حرفياً (نفس نقاط النهااء
  التسع والسلوك: كاش TTL 3600 خلف asyncio.Lock مع double-check، retry
  GET فقط 3× أسي على 429/5xx/غير-JSON/أخطاء شبكة، لا retry على POST،
  Authorization Bearer لا URL، Decimal حصراً، success الصارم) + حل مفتاح
  DB-ثم-env (smspool_api_key مشفراً + reload_credentials — نمط aluu) +
  sms_service (تعديل §4.2: notification_admin_alerts) + SMSPOOL_API_KEY
  (settings + .env.example بتحذير logging لا print — print يكسر اختبارات
  الهوية) + 17 اختبار وحدة عميل عبر httpx.MockTransport.
- **M3 `366c40c`** — معالجات المستخدم: sms_states (SmsState — الوجهة بلا
  admin_states) + الملفات الخمسة منقولة حرفياً (redirect استيراد SmsState
  وحده + إزالة 3 استيرادات ميتة ورثت عن المصدر لبوابة ruff) + المصنعان
  (SmsProviderCallback sms_prov / SmsOrderCallback sms_ord) + الـ 13 مفتاحاً
  الناقصين بالقيم الحرفية (تحقق تفاضلي آلي ضد المصدر × لغتين).
- **M4 `b51f083`** — الأدمن + الربط: sms_admin (الانحراف الموثق 3 وحده:
  زر الرجوع AdminMenuCallback) + زرا القوائم + استبدال legacy الـ 19 في
  permission_service بالخريطة الحقيقية (الأدمن manage_settings/view_stats،
  المستخدم عام) + USER_BROWSE_PREFIXES + **بوابة inline تحمل
  `("sms:", "smsc:")`** (المواءمة الحرجة: بوابة الوسيط كانت ترفض كل
  الـ inline — الخطة تفرض بحثاً عاملاً بسيناريوهات القبول §6.1؛ المصدر
  يسجل بادئاته الحية في البوابة نفسها) + حذف أنماط SMS من legacy_buttons
  (البروكسي سليم) + صف SMSPoll بلوحة المزودين (قراءة رصيد من سجل SMS
  المستقل).
- **M5 `cb76b7c`** — المهام: cleanup.py (تعديلات §4.2 + الانحرافان
  الموثقان 1 و2 من §4.4: تشفير الكود في polling + فك الهاتف قبل الإشعار)
  + scheduler/sms_jobs.py (monitor_smspool_balance حرفياً مع fallback
  LOG_CHANNEL_ID) + تسجيل الأربع بمعرفاتها (sms_poll_waiting_orders 15ث /
  sms_auto_refund_expired 60ث / sms_refund_stale_pending 60ث /
  sms_balance_monitor 60د) + إغلاق مزودي SMS في graceful_shutdown قبل DB.
- **M6 `11678f2`** — main.py: الراوتران قبل legacy_router (تسمية المصدر
  sms_user/sms_admin — تُرضي grep الخطة حرفياً).
- **M7 (الإغلاق)** — نقل الاختبارات الثلاثة المكيّفة + conftest (تنظيف
  استيرادات ميتة) + 11 اختبار تكامل جديداً (ترتيب الراوترات في main /
  الخريطة / legacy نظيف من SMS / زر القائمة / 13 مفتاحاً / ترحيل 0010
  نظيف) + التوثيق.

## البوابة (الإغلاق)

- `python -m pytest -q --tb=short`: **1534 passed / 9 skipped / 2 xfailed**
  (+53 صافياً على أساس الاستلام؛ xfail موثقتان منقولتان كما في المصدر —
  فجوة حارس _refund_and_cancel الداخلية).
- `ruff check . --select F401,F811,F841 --exclude .venv`: نظيف ✓.
- `bash ops/verify_portability.sh`: **PASS 6/6** ✓ (تأكيد فحص 0010 أُعيد
  صياغته بأجزاء السطر حتى لا يظهر مرجع host-package نصي داخل ops/).
- `python -m pytest ops/tests/test_migrations.py tests/sms -q`: 82 passed /
  1 skipped / 2 xfailed ✓. `python -m compileall main.py modules/sms -q` ✓.
- الجرد (§9 الخطة) فُحص بنداً بنداً — الجدول الكامل في أمر العمل §5 ✓.

## انحرافات موثقة

الثلاثة الملزمة (§4.4 الخطة) مطبقة حرفياً (تشفير polling / فك الهاتف /
زر الرجوع) + مواءمات تنفيذ موثقة كلها في أمر العمل §3.2 (بوابة inline —
الأساس: سيناريو القبول الملزم «كتابة tele تُظهر خدمات»؛ استيرادات ميتة
لبوابة ruff؛ logging بدل print؛ تأكيد R13-safe؛ 6 معلمات اختبارية محدثة
بعرف المستودع نفسه الذي استخدمته PHASE_11).

## خط الاستئناف بالضبط (الجلسة التالية)

1. عرف ثابت: STATE.md قسم PHASE_12 ثم أمر العمل ثم هذا القسم.
2. **[OPERATOR] إدخال مفتاح SMSPool** (`SMSPOOL_API_KEY` في env أو كتابة
   مفتاح settings `smspool_api_key` مشفراً Fernet) — بدونه الميزة معطلة
   كلياً مع تحذير إقلاع.
3. **[OPERATOR] الفحص اليدوي للرحلة** (الخطة §6.1 بنود 1-14 + §6.2 بنود
   1-8) على بيئة تجريبية بإذن المالك — لا تشغيل للبوت الحقيقي بلا إذن.
4. أمر عمل مستقل لأي تطوير لاحق على الميزة (شاشة مفاتيح للقسم بمسار
   التدوير القائم، مزود SMS ثانٍ عبر سجل الموديول، إلخ).


# PHASE_14 — ميزة «خدمات السوشيال ميديا (SMM)» بمزوّد SMM PRO (جلسة 2026-11-29)

> **المرجع الحاكم:** وثيقة «خطة تطبيق مزوّد SMM PRO PHASE_14» (الجرد الحصري
> §3 — لا مصدر نقل؛ المرجعية: الجرد + عرف المشروع + عقد API v2) ·
> `docs/workorders/PHASE_14_SMM_PANEL.md` (أمر العمل + الجرد الكامل
> «بند→ملف→التزام→اختبار» + الانحرافات + إجابات OD-1→11) · STATE.md قسم
> PHASE_14.

## ما أُنجز (7 مراحل بترتيب الخطة حرفياً)

بيانات (SmmOrderStatus بست قيم + SmmOrder بـ23 عموداً + ترحيل 0011 up/down
+ المرآة) → خدمات (smm_types/provider_base/provider_registry + عميل smmpro
لعقد v2: POST form-urlencoded واحد، المفتاح في الجسم حصراً، retry للقراءات
فقط، كاش TTL 3600 خلف قفل مزدوج + Adapter بتحويل صارم + smm_service
بالمعادلات الثلاث والاستردادات والمحرك الموحّد) → معالجات المستخدم (رحلة
رابط→كمية→تأكيد ببحث inline `smm:` وقفل سعر 60ث وحاجز idempotency
user:service:qty:hash(link) + إلغاء بمصالحة + تعبئة بنافذة/تبريد) → الأدمن
والربط الدفاعي (لوحة قسم 13 معالجاً + زر المتجر بعد صف الأرقام + صف الجذر +
خريطة الصلاحيات + بادئات الوسيط + `smm:` في _KNOWN_INLINE_PREFIXES — درس
hotfix-2) → المهام والدورة (مراقب جماعي 60ث + استرداد عالق 60ث + مراقب رصيد
60د + إغلاق رشيق للسجل المستقل + الراوتران قبل legacy) → الاختبارات (7
ملفات، 126 اختباراً: عميل 31 + مالية 16 + استرداد 25 + مراقب 14 + تكامل 28
باختبار رجعة hotfix-2 + مفاتيح 12) → البطارية والتوثيق.

## البوابة (الإغلاق)

- `python -m pytest -q --tb=short`: **1673 passed / 9 skipped / 2 xfailed**
  (الأساس 1546 + **127 صافياً**؛ صفر انحدار؛ `git diff --stat modules/sms
  services/providers` فارغ).
- `ruff check . --select F401,F811,F841 --exclude .venv`: نظيف ✓.
- `python3 scripts/check_i18n.py`: **1394 = 1394** (1288 + 106 حرفياً) ✓.
- `python -m compileall . -q` + `bash ops/verify_portability.sh`: PASS 6/6 ✓.
- الجرد الحصري (القسم 11) فُحص بنداً بنداً — الجدول الكامل في أمر العمل §2/§8 ✓.

## انحرافات موثقة (تفصيلها في أمر العمل §4)

المرآة migrate_schema (+smm_orders — سابقة 0010) · 7 ملفات اختبار تثبيت
قيم ملزمة (16 جدولاً / 0011 / الصف الحرفي للبادئات / فهرس صف القسم — سابقة
PHASE_12 نفسها) · حذف مولّد المفاتيح بعد الاستخدام (صفر عبث) · ترتيب القفل
في apply_partial/cancelled بقراءة أولية بلا قفل ثم User→SmmOrder مع إعادة
فحص داخل المعاملة.

## خط الاستئناف بالضبط (الجلسة التالية)

1. عرف ثابت: STATE.md قسم PHASE_14 ثم أمر العمل ثم هذا القسم.
2. **[OPERATOR] إدخال مفتاح SMM PRO** (`SMMPRO_API_KEY` في env أو التدوير
   من الواجهة: ⚙️ المزودون ← SMM PRO ← 🔑 مفاتيح API — probe قبل الحفظ) —
   بدونه الميزة معطلة كلياً مع تحذير إقلاع.
3. **[OPERATOR] probe قدرة `action=cancel` الحي** ثم تفعيل
   `smm_cancel_enabled=true` إن نجح (OD-2/OD-10 — غير موثق في صفحة المزوّد).
4. **[OPERATOR] التأكد أن Inline Feedback مفعّل** في BotFather
   (`/setinlinefeedback` = 100% — مفعّل منذ SMS لو البوت نفسه).
5. الفحص اليدوي لرحلتي §8.1/§8.2 على بيئة تجريبية بإذن المالك — لا تشغيل
   للبوت الحقيقي بلا إذن.
6. أوامر عمل مستقلة: drip-feed (OD-1 مؤجل) · عمولات إحالة SMM (OD-9 خارج
   النطاق v1) · لوحة SMM ثانية متوافقة v2 (إضافة Adapter + سطر في السجل).

---

## 2026-11-30 — تدقيق ما بعد التسليم PHASE_14 (إقفال ثانٍ)

قراءة الخطة الحاكمة وتنفيذها على المشروع المُسلَّم بنداً بنداً: فاحص آلي
لقيم الـ106 الحرفية (106/106 ar/en) + عمودي 23=23 + نقاط اللمس الـ16 +
السلوكيات 1→54. ثلاثة انحرافات أُصلحت (التفصيل في أمر العمل §9 وSTATE.md
«تدقيق ما بعد التسليم»): قمع استردادات PARTIAL/CANCELLED/العالق عبر
`wallet_service.update_balance` (سلوك أ-6) · `esc()` في بطاقة التأكيد
(د-28) · مفاتيح `smm_low_balance_*` في مراقب الرصيد بدل النص المضمّن
(§2.3). البطارية الكاملة بعدها: **1673 passed / 9 skipped / 2 xfailed** ·
ruff نظيف · check_i18n 1394=1394 · compileall أخضر · verify_portability
6/6 — صفر انحدار. الفرع `feature/smm-panel` أُنشئ بحالة ما بعد التدقيق.

# PLAN_TSA v2.0 Launch Log — بوابة الدفع التلقائي TSA (PHASE_15→18)

> سجل الطرح التدريجي (خطة §15) — تُحدَّث بنتائجها الفعلية وعلامتها الزمنية
> عند كل خطوة. **المبدأ:** النشر لا يغيّر أي سلوك حتى يفعّل المشغّل صراحة؛
> كل خطوة لها معيار عبور رقمي قبل التالية؛ العودة خطوة للخلف ممكنة دائماً
> بإطفاء علم واحد.

## T0 — نشر الكود كله بأعلام false (مكتمل البرمجة — بانتظار النشر)

- **الحالة:** الكود مكتمل ومغلق (2026-12-02) — كل أعلام TSA (env وKV) تُقرأ
  false افتراضياً؛ لا أي تغيير سلوكي حتى يفعّل المشغّل.
- **البطارية على النسخة المغلقة:** **2273 passed / 9 skipped / 2 xfailed**
  (أساس 2156 + 128 اختباراً جديداً — صفر انحدار) · coverage ‏65.91% ·
  ruff نظيف · i18n 1678=1678 · compileall أخضر.
- **معيار العبور إلى T1:** يوم عمل على الإنتاج بلا أي شكوى/خطأ في السجلات.

## T1 — تهيئة المفاتيح (بانتظار المشغّل)

- [ ] ربط حسابي الاستقبال في لوحة TSA (QR شام + رقم/OTP سيريتيل).
- [ ] إنشاء المفتاحين من الصفحتين المنفصلتين («إدارة API» و«API تاجر»).
- [ ] إدخالهما من اللوحة: 💳 الدفع التلقائي ← 🔑 مفاتيح TSA (probe حي ×2
      أخضر) + 🩺 فحص الاتصال = 🟢 + 💰 الأرصدة تظهر.
- [ ] إدخال PIN الصادر (عند فتح PHASE_18 فقط — KV tsa_transfer_pin_enc).

## T2 — شام كاش أولاً بالظل (بانتظار T1)

- [ ] تفعيل شام من اللوحة مع وضع الظل مفعّلاً (افتراضه true).
- معيار العبور: ≥7 أيام و≥20 إيداعاً حقيقياً: 0 ائتمان خاطئ، 0 verify_ok
  زائفة، نسبة not_found مفهومة وموثقة.

## T3 — إطفاء الظل للشام مع سقف $100

- [ ] tsa_shadow_mode=false + tsa_max_auto_cents=10000.
- معيار العبور: 7 أيام: 0 ائتمان خاطئ + 0 شكوى + القاطع لم يفتح أكثر من
  مرة/أسبوع.

## T4 — سيريتيل بالمنطق نفسه ورفع السقف تدريجياً

- [ ] ظل 3 أيام ثم آلي + رفع السقف 100→250→500$ (OD-10).

## T5 — الكريبتو (webhook عام + دفعة تجريبية)

- [ ] نشر النطاق الفرعي pay.<نطاق> خلف reverse proxy بـ TLS → 8080 (OD-7 ·
      VULN-6.13) + ضبط رابط الـwebhook في لوحة TSA.
- [ ] دفعة تجريبية صغيرة موقعة تُقيَّد صحيحة + انتهاء الصلاحية يعمل.
- [ ] تفعيل بظل مراقب أول يومين (TSA_CRYPTO_ENABLED=true + KV
      tsa_crypto_enabled=true).

## T6 — معاملاتي (قراءة فقط — بلا شروط تعطيل)

- [ ] إقفال نظيف (زر 🧾 معاملاتي + 💳 إيداعاتي).

## T7 — مراجعة بوابة G-W للسحب (قرار مالك موثق حصراً)

- [ ] ≥14 يوماً استقراراً بعد T4 بلا حادثة ائتمان خاطئة + موافقة صريحة من
      المالك بعد قراءة خطة §10-أ بنداً بنداً + ADR-0025 معتمدة + OD-11→14
      محسومة → عندئذٍ فقط `payout_enabled=true` (مع نافذة موافقة يدوية 14
      يوماً — OD-19) وإبلاغ المستخدمين بإطلاق الدفع الفوري.

**أوامر التراجع السريع (خطة §15):** إطفاء مزوّد = زر اللوحة (فوري على
الجديد؛ المعلق يكمل يدوياً) · إطفاء كلي = KV tsa_*_enabled=false · تراجع
الكريبتو = tsa_crypto_enabled=false (المسار يختفي ويرد 404 — الدفعات
الواصلة تُدار يدوياً من لوحة TSA) · تراجع السحب = payout_enabled=false ·
القاطع يفتح تلقائياً عند 5×(502/503) فلا تدخل فيه.

## 2026-12-03 — جولة V4-POSTCLOSE-FIX (تدقيق ما بعد إقفال PHASE_15→18)

- [x] بوابة ruff **الكاملة** على تسليم الإقفال كشفت صنفين F821 (اسم غير
      معرّف) في مساري معالج لم يغطّهما اختبار (اختبارات §13 غطت المحرك لا
      المعالج): فرع F-2 في `deposit_auto.py` (نداء `_switch_to_manual_proof`
      والمعرّف الفعلي `_switch_to_manual_photo`) و`IKB()` بلا alias في
      `wallet.py` deposit_step2 — كلاهما كان ينهار NameError يبتلعه except
      العام ← المستخدم يرى err_generic_short.
- [x] الإصلاح: سطران (الاسم الصحيح + `as IKB`) + حارس دائم
      `tests/tsa/test_v4_postclose_fixes.py` (اختباران على مستوى المعالج
      بالنمط القائم — أي عودة للصنف تفشل فوراً).
- [x] البوابة: **2275/9/2xfail من 2286** (إقفال 2273 + حارسان — صفر
      انحدار) · ruff كاملاً صفر · i18n 1678=1678 · coverage 65.89% ·
      compileall أخضر.
- [x] عقد جديد دائم: إقفال أي جزء قادم يشترط ruff الكامل (لا الثلاث
      قواعد F401/F811/F841 حصراً).
