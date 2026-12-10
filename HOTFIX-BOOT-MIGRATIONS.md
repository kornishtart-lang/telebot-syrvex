# HOTFIX — إصلاحان حرجان بعد إصدار لوحة SMM المحسّنة

**التاريخ:** 2026-12-01
**الحالة:** إصلاح فوري لعطلين ظهرا بعد التطبيق على الإنتاج
**الأساس:** commit `3db472b` «Replace with improved SMM panel release»

---

## ما الذي كان معطلاً؟

### 1) البوت لا يعمل إطلاقاً (crash loop)

`modules/smm/handlers/smm_admin.py` — سطر 191 كان يحوي **f-string ممتداً على
سطرين**. هذه صياغة صالحة فقط على Python 3.12+، بينما صورة الإنتاج هي
`python:3.11-slim-bookworm` — النتيجة:

```
SyntaxError: unterminated string literal (detected at line 191)
```

البوت يدخل في حلقة إعادة تشغيل لا نهائية ولا يستجيب لأي مستخدم.

**الإصلاح (HOTFIX-4):** تمهيد القيم المنسَّقة في متغيرات قبل بناء النص، ثم
f-strings على سطر واحد — نفس الرسالة ونفس الترجمات تماماً.

تم فحص المشروع **كاملاً (316 ملفاً)** بمفسِر Python 3.11 حقيقي:
`compileall` نظيف 100% — لا يوجد أي موضع آخر بنفس المشكلة.

### 2) الترحيلان 0010/0011 يفشلان دائماً

`CREATE TYPE IF NOT EXISTS` **ليست صياغة PostgreSQL صالحة على أي إصدار**
(الأمر CREATE TYPE لا يدعم IF NOT EXISTS أساساً) — لذلك فشل:

```
python3 ops/db/migrate.py up
ERROR: syntax error at or near "NOT" (rc=3)
```

وبقي الترحيلان `0010_sms_orders` و `0011_smm_orders` في حالة pending للأبد.

**الإصلاح (HOTFIX-5):** تغليف إنشاء النوع ببلوك `DO $$ ... $$` مع التقاط
`duplicate_object` — نفس الدلالة idempotent تماماً (إنشاء إن لم يوجد،
وتجاهل رشيق إن وُجد)، وهي نفسها الصيغة التي يتوقعها عدّاء الترحيلات
(ADR-0014: بلوك plpgsql عارٍ لا يُحسب BEGIN/COMMIT).

---

## الملفات المتغيرة (6 ملفات)

| الملف | التغيير |
|---|---|
| `modules/smm/handlers/smm_admin.py` | إصلاح SyntaxError — f-strings على سطر واحد |
| `ops/db/migrations/0010_sms_orders.sql` | DO $$ بدل CREATE TYPE IF NOT EXISTS |
| `ops/db/migrations/0011_smm_orders.sql` | DO $$ بدل CREATE TYPE IF NOT EXISTS |
| `ops/tests/test_migrations.py` | تحديث توكيدات فحص الترحيلين للصيغة الجديدة |
| `tests/sms/test_sms_integration.py` | تحديث توكيدات فحص الترحيل 0010 |
| `tests/smm/test_smm_integration.py` | تحديث توكيدات فحص الترحيل 0011 |

---

## خطوات التطبيق

```bash
cd /workspaces/telegram-shop-bot-phase8

# 1) طبّق ملفات الإصلاح الستة (فك ضغط HOTFIX-patch فوق المستودع، أو انسخها يدوياً)
unzip -o telegram-shop-bot-HOTFIX-patch.zip -d .

# 2) تحقق سريع من سلامة الصياغة على 3.11
python3 -m compileall -q modules/smm/handlers/smm_admin.py

# 3) طبّق الترحيلين المعلّقين (آمن ومتكرر — idempotent)
#    [V18.1/F7-4 — القاعدة الواحدة] التثبيت الجديد = bash ops/db/db_setup.sh
#    حصراً · القاعدة القائمة = status ثم up · أي رفض يُقرأ من preflight.
python3 ops/db/migrate.py up        # ← applied 0010_sms_orders + applied 0011_smm_orders
#
#    ⚠️ [V18.1/F7-3] لو عدّلتَ ملف ترحيل مطبَّق بالفعل (كما في هذا الـ
#    hotfix على نشر قائم) فكل up لاحق يرفض بـ TAMPER REFUSAL (exit 2) —
#    فك القفل بالتصريح الصريح بعد فحص الملف يدوياً:
#      python3 ops/db/migrate.py rebaseline 0010 --i-verified-the-file
#      python3 ops/db/migrate.py rebaseline 0011 --i-verified-the-file
#      python3 ops/db/migrate.py up
#    (rebaseline يرفض بلا العلم، ويرفض على نسخة غير مطبَّقة أصلاً، ويوثّق
#    من أعاد الختم ومتى في schema_migrations.applied_by)

# 4) تحقق شامل
python3 ops/db/migrate.py status    # كل الصفوف applied / ok
python3 ops/db/migrate.py verify    # 27/27 checks passed — clean

# 5) أعد بناء البوت وشغّله
docker compose up -d --build bot
docker compose logs --tail=50 bot  # لا Traceback ولا SyntaxError — رسائل [PHASE_*] فقط
```

> **ملاحظة:** الجداول `sms_orders` و `smm_orders` و النوعان موجودان أصلاً في
> قاعدة بياناتك (أنشأهما init_db/create_all) — الترحيلان بعد الإصلاح يعملان
> كـ no-op نظيف ويسجّلان فقط في `schema_migrations`. تم التحقق من هذا
> السيناريو حرفياً على PostgreSQL حقيقي.

---

## ما تم اختباره قبل التسليم

| الفحص | النتيجة |
|---|---|
| `compileall` كامل على Python 3.11.18 (نفس إصدار صورة الإنتاج) | 316 ملفاً — صفر أخطاء |
| `pytest` كامل على Python 3.11 | **1737 passed / 0 failed** (تغطية 60%) |
| الترحيلات على PostgreSQL حقيقي (16.2) | **19/19 سيناريو ناجح** — تشمل محاكاة حالة قاعدة بياناتك بالضبط: الجداول موجودة والترحيلان pending → `up` نظيف، إعادة تطبيق خام = no-op، `down 2` ثم `up` يعمل، قاعدة جديدة create_all ثم `up` يعمل، الأعمدة والقيم الست/السبع للنوعين والفهارس كلها مطابقة |
| مفاتيح الترجمة الجديدة (`adm_smm_multiplier` مع pct، `adm_smm_margin_example`) | موجودة في `utils/locales/ar.json` و `en.json` |

## علامات النجاح بعد التطبيق

- `docker compose ps` → البوت `Up (healthy)` ويتوقف عن إعادة التشغيل.
- `/panel` في لوحة الأدمن ← ⚙️ المزودون ← SMM PRO تعمل وتعرض:
  «هامش الربح: ×2 (+100%)» وشريط الأزرار كاملاً.
- `migrate.py status` → `0010_sms_orders` و `0011_smm_orders` بحالة `applied` و `ok`.
