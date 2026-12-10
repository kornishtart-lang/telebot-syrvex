# Telegram Bot — bot_fixed_v6

## متطلبات التشغيل
- Python 3.11 (Docker)
- PostgreSQL
- Redis

## الإعداد
1. انسخ `.env.example` إلى `.env` وعدِّل القيم
2. `pip install -r requirements.txt`
3. شغّل البوت ثم اطبّق الترحيلات (سكربت واحد — انظر القسم التالي):
   docker compose up -d --build
   bash ops/db/db_setup.sh
4. `python main.py` (عند التشغيل خارج Docker)

### الترحيلات (نظام مُرقّى — المرحلة B من PLAN_V3)

الترحيلات الآن **مُرقّمة ومتحقق منها** في `ops/db/migrations/` ويديرها
`ops/db/migrate.py` (Python قياسي فقط — ADR-0014). جدولات v2.0 الـ 14 —
`users`, `categories`, `products`, `coupons`, `orders`, `financial_logs`,
`audit_logs`, `cart_items`, `settings`, `pending_deposits`, `payment_methods`,
`inventory_items`, `referrals`, `referral_commissions` — تُنشأ **تلقائيًا عند
أول إقلاع** عبر `Base.metadata.create_all` (يستدعيها
`database/manager.py::init_db` من `main.py`)، ثم يضيف كل ملف ترحيل ضماناته
فوقها داخل معاملة واحدة، مسجّلاً checksumه (sha256) في `schema_migrations`؛
وأي تعديل على ملف مُطبّق → رفض قاطع (exit 2) دون تطبيق شيء:

| الملف | ما يضيفه فوق ما تنشئه النماذج |
|---|---|
| `0001_auditing.sql` | امتداد pgcrypto + سلسلة hash للـ `audit_logs` (trigger يحسب `row_hash` عند INSERT) + منع التعديل/الحذف/الاقتطاع (triggers + REVOKE) |
| `0002_financial_guards.sql` | قيد `CHECK (balance >= 0)` على `users` + فهرس UNIQUE جزئي يمنع تكرار مكافأة الإحالة على مستوى قاعدة البيانات + فهرس clawback الجزئي (وعمود `is_clawed_back`) |
| `0003_types_and_indexes.sql` | تحويل `financial_logs.type` إلى الـ enum الأصلي `financiallogtype` + قيد `settings_key_unique` + مجموعة الفهارس النهائية الموحّدة (تسوية تكرارات phase13/phase18 مسوّاة في ترويسة الملف) |
| `0004_drop_legacy_tables.sql` | إسقاط جدولي v1.x القديمين ونوعي الـ enum الخاصين بهما — **لا يُختم أبداً في `baseline`** ويُطبّق فعليًا في المرحلة H (بعد استقرار ≥ 7 أيام + نسخة موثّقة < 24 ساعة). لا `.down.sql` له بالسياسة |

الأوامر:

```bash
python3 ops/db/migrate.py status   # applied/pending + حالة الـ checksum
python3 ops/db/migrate.py up       # تطبيق المعلّق بالترتيب (--dry-run للعرض فقط)
python3 ops/db/migrate.py down 3   # استرجاع آخر 3 ترحيلات قابلة للاسترجاع
python3 ops/db/migrate.py verify   # بوابة الانحراف (0 نظيف / 1 انحراف)
python3 ops/db/migrate.py baseline # لقواعد الإنتاج المُرقّاة فقط (يختم 0001–0003 بعد نجاح verify)
```

- **تثبيت جديد**: `bash ops/db/db_setup.sh` (التدفق الكامل: db2 ← init_db ←
  up ← verify).
- **قاعدة إنتاج قائمة** (المرحلة G): `baseline` ثم `verify` — ويبقى 0004
  معلّقًا حتى المرحلة H.
- حلقة `for f in scripts/migration_*.sql` القديمة أُزيلت — كانت تنهار
  منتصف الطريق على القواعد الجديدة (G-3 في PLAN_V3) لأن 13+ ملفًا منها
  يستهدف جداول محذوفة؛ استُبدلت بهذا النظام المُرقّى.

## البنية
- `modules/` — وحدات المنتجات، المحفظة، الأدمن
- `services/` — منطق الأعمال (wallet, order, catalog...)
- `services/payments/` — **طبقة مزوّد الدفع المحايدة** (V18 — ADR-0027)
- `utils/` — أدوات مشتركة (translations, keyboards, idempotency...)
- `database/` — النماذج والوصول للبيانات (الترحيلات في `ops/db/migrations/`)

## مزوّد الدفع (V18 — ADR-0026/0027)

- **TSA هو المزوّد النشط الآن ولا يحتاج شيئاً إضافياً**: مفتاحه ورمز PIN
  التحويلات يُدخلان من لوحة الأدمن (💳 الدفع التلقائي ← 🔑 المفتاح ←
  🔢 PIN) ويُخزَّنان مشفّرَين — رحلات الزبون على TSA لم تتغير.
- **API SYRIA مهيَّأة وغير منفَّذة**: زرها في شاشة «🔀 مزوّد الدفع» يظهر
  بحالة «قادم — غير منفَّذ» (اختياره معلوماتي فقط). تفعيلها مستقبلاً
  موثق خطوة بخطوة في `docs/runbooks/apisyria-activation.md` (حسابان
  سيريتيل+شام مربوطان باللوحة الخارجية + مفتاح API + PIN للشحن) — يومها
  لا يُلمس أي ملف خارج `services/payments/providers/apisyria.py`
  والاختبارات.
- **السحب حُذف نهائياً** (قرار المالك — ADR-0026): لا مسار مال صادر من
  البوت سوى الشحن، والسحب الخارجي يدار من لوحة المزوّد مباشرة.
- إيداع USDT بنموذج TXID (عنوان ثابت + رقم عملية — لا ويبهوك) يعمل يوم
  تفعيل مزوّد يملك القدرة؛ والشحن بالفئات (بهامش ربح من KV) كذلك.

## البنية المعمارية

المشروع يتبع نمطاً معمارياً موحَّداً عبر وحداته الرئيسية (قاعدة البيانات،
خدمات الطلبات)، طُبِّق تدريجياً عبر 7 جولات إعادة هيكلة موثَّقة. للشرح
الكامل — بما في ذلك خرائط الملفات، الأرقام الفعلية لكل تقسيم، وقاعدة
الـ 500 سطر — راجع **[`ARCHITECTURE.md`](./ARCHITECTURE.md)**.

لسياق القرارات المعمارية الفردية وأسباب كل خيار، راجع سجلات القرار في
**[`docs/adr/`](./docs/adr/)**.

## الأنماط المعتمدة

| النمط | أين | التفاصيل |
|---|---|---|
| **Repository Pattern** | `database/repositories/` | 7 مستودعات متخصصة خلف `database/manager.py` |
| **Service Layer** | `services/order_*_service.py` | فصل query/creation/payment/cancellation |
| **Facade Pattern** | `database/manager.py`, `services/order_service.py` | حفاظ على واجهة استيراد ثابتة رغم التفكيك الداخلي |

للمساهمة في المشروع (قاعدة الـ 500 سطر، pre-commit hooks، مراجعة الملفات
الحرجة)، راجع **[`CONTRIBUTING.md`](./CONTRIBUTING.md)**.

## ملاحظات الأمان
- يُستخدم `with_for_update()` في جميع عمليات الرصيد الحساسة
- IdempotencyGuard في وضع Fail-CLOSED — يرفض العمليات عند غياب Redis

## التاريخ

- **أكتوبر 2026 (v3.0, المرحلة B)**: نظام ترحيلات مُرقّى (`ops/db/migrations/`
  0001–0004 + `ops/db/migrate.py`) يحل محل 21 ملف SQL سائبًا — checksums
  ومعاملات وبوابة انحراف (ADR-0014؛ سجل التنفيذ مؤرشف خارجيًا — انظر `docs/history/README.md`).
- **أكتوبر 2026 (v2.1)**: خطة التحصين النهائية (PLAN_V2.1) — جودة/أمان/
  إصدار/تدريب نسخ احتياطي/قطع/تنظيف. المرحلة 13 (2026-10-31): ترحيل إسقاط
  الجدولين القديمين `sms_orders`/`proxy_orders` ونوعي الـ ENUM الخاصين بهما
  (المسمى التاريخي `migration_v2_1_drop_legacy_tables.sql` — أصبح
  `ops/db/migrations/0004_drop_legacy_tables.sql` في v3.0) — نُفِّذ جوهره
  بالدليل على نسخة مطابقة للإنتاج (الأدلة التاريخية مؤرشفة خارجيًا — انظر `docs/history/README.md`) والحذف الحي
  [OPERATOR]-pending بعد استقرار ≥7 أيام على v2.1.0
  (رَن‌بوك DBCLEANUP مؤرشف خارجيًا — انظر `docs/history/README.md`).
- **أكتوبر 2026 (v2.0)**: إزالة خدمات البروكسي و SMS نهائياً (~32,934 سطر محذوف).
  كانت المرحلة 25 (v1.x) تحتوي على خدمتي البروكسي (ProxyCheap) و SMS (SMSPool)
  كوحدات مستقلة. بعد إعادة التقييم، تقرر إزالة الخدمتين لتبسيط المشروع.
  راجع المؤشر `docs/history/README.md` — التفاصيل الكاملة عن الإصدار v2.0 في الأرشيف الخارجي.
