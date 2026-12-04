# البنية المعمارية (Architecture)

> ⚠️ **ملاحظة تاريخية**: الإشارات إلى خدمات البروكسي/ SMS في هذا
> الملف هي أمثلة تاريخية من فترة كانت فيها هذه الوحدات موجودة. تم
> إزالة هذه الخدمات نهائياً في أكتوبر 2026 (v2.0). يحفظ هذا الملف
> لأغراض تاريخية فقط.

**الحالة:** بعد الجولة 7/7 — مرحلة 4 (توثيق فقط، بلا تعديل على أي ملف `.py` تشغيلي)
**آخر تحديث:** 2026-07-02
**المرجع:** سجل الجولات — مؤرشف خارجيًا (المؤشر: `docs/history/README.md`)؛ جولات إعادة الهيكلة 3–6 موثَّقة فيه

> ملاحظة منهجية: الأرقام في هذا المستند مأخوذة من فحص فعلي لشجرة الملفات
> (`wc -l`, `find`) عند وقت كتابته، وليست نسخاً من أي وصف مهمة. حيث اختلف
> رقم فعلي عن رقم متوقَّع، وُثِّق الفرق صراحة بدل تجاهله — نفس المنهج
> المتّبع في تقارير الجولات السابقة.

---

## 1. نظرة عامة

المشروع بوت تيليجرام تجاري (طلبات، محفظة، أرقام SMS، بروكسي) كان يعاني من
عدة "ملفات إله" (God Files) تجاوزت 500–1500 سطر، مما صعّب المراجعة
والاختبار. عبر 6 جولات هيكلة سابقة (الجولات 1–6) طُبِّقت ثلاثة أنماط
تصميمية بشكل متسق على الملفات الأكبر:

1. **Repository Pattern** — لطبقة الوصول لقاعدة البيانات (`database/`).
2. **Service Layer** — لفصل منطق الأعمال حسب المسؤولية (CQRS خفيف: query
   منفصلة عن creation/payment/cancellation).
3. **Facade Pattern** — للحفاظ على التوافق الخلفي (backward compatibility)
   مع كل الاستيرادات القائمة (`from database.manager import db_manager`،
   `from services.order_service import order_service`، إلخ) دون تعديل أي
   ملف مستدعٍ (caller).

الهدف من الأنماط الثلاثة مجتمعة: **تقليص حجم كل ملف تشغيلي منفرد** مع
**عدم كسر أي واجهة استيراد خارجية قائمة**.

---

## 2. Repository Pattern — `database/`

`database/manager.py` (كان 879 سطراً، God Class واحد بـ 55+ method) أصبح
**Facade** بحجم **270 سطراً**، يفوِّض كل استدعاء إلى أحد **7 مستودعات
متخصصة** في `database/repositories/`:

| المستودع | المسؤولية | الأسطر |
|---|---|---:|
| `user_repository.py` | المستخدمون + الإحالات (Referral) | 291 |
| `wallet_repository.py` | المحفظة + الشحنات + طرق الدفع | 249 |
| `product_repository.py` | المنتجات + الأقسام | 199 |
| `cart_repository.py` | سلة التسوق | 96 |
| `audit_repository.py` | سجلات التدقيق + الإعدادات العامة | 90 |
| `coupon_repository.py` | الكوبونات | 77 |
| `order_repository.py` | الطلبات (استعلامات فقط) | 76 |

كل الاستدعاءات القائمة عبر `db_manager` تعمل دون أي تعديل، لأن الـ Facade
يحافظ على نفس الـ signatures بالضبط. `database/models.py` لم يُمَس إطلاقاً
عبر كل الجولات (تحقُّق `diff` في كل تقرير).

---

## 3. Service Layer — `services/order_*`

`services/order_service.py` (كان 901 سطراً، 14 method) قُسِّم إلى **4
خدمات متخصصة** حسب نوع العملية + Facade رفيع:

| الملف | المسؤولية | الأسطر |
|---|---|---:|
| `order_query_service.py` | استعلامات فقط (0 `with_for_update`) | 202 |
| `order_creation_service.py` | إنشاء الطلبات + تنفيذ الشراء (أعلى تركيز أقفال) | 473 |
| `order_payment_service.py` | الموافقة/الدفع/الاسترجاع | 161 |
| `order_cancellation_service.py` | الرفض/الإلغاء | 109 |
| `order_service.py` (Facade) | تفويض فقط، بلا منطق أعمال | 194 |

تسلسل الأقفال (`with_for_update`) داخل `execute_cart_purchase` محفوظ
بدقة 100% كما كان في الأصل — لم يُعَد ترتيبه أثناء الفصل.

---

## 4. Facade Pattern — أمثلة إضافية (proxy / sms)

نفس نمط "قسّم حسب المسؤولية ثم اجمع بـ Facade رفيع" طُبِّق أيضاً على
وحدتَي `proxy` و `sms`، مع فارق مهم يجب توثيحه بدقة:

### 4.1 `modules/proxy/handlers/proxy_user*.py`

الملف الأصلي `proxy_user.py` (1,505 سطراً وفق تحليل الوثيقة الأصلية) أصبح
اليوم **6 ملفات** فعلياً في `modules/proxy/handlers/`:

| الملف | الأسطر |
|---|---:|
| `proxy_user_handlers.py` | 491 |
| `proxy_user_pricing.py` | 465 |
| `proxy_user_input.py` | 451 |
| `proxy_user_keyboards.py` | 272 |
| `proxy_user.py` (نقطة دخول/تجميع) | 55 |
| `proxy_user_validators.py` | 52 |

> **ملاحظة انحراف موثَّقة:** وصف المهمة الأصلي ذكر "5 ملفات". العدّ الفعلي
> بالفحص المباشر (`find` + `wc -l`) هو **6 ملفات**. لم يُعدَّل أي ملف `.py`
> في هذه الجولة (توثيق فقط)، لذا لم يكن ممكناً "تصحيح" العدد بدمج ملفين —
> هذا قرار هندسي يخص جولة تعديل كود مستقبلية، لا جولة التوثيق الحالية.
> الرقم الحقيقي (6) هو ما وُثِّق هنا بدل تكرار الرقم غير الدقيق.

`proxy_admin.py` (715 سطراً سابقاً) **تم تقسيمه في DOC 05 TASK-5.1** إلى
3 وحدات متخصصة + Facade (نمط ADR-0003):

- `proxy_admin.py` (78 سطراً) — Facade يُعيد تصدير كل الدوال ويجمع sub-routers.
- `proxy_admin_settings.py` (395) — markups, fees, keys, thresholds.
- `proxy_admin_orders.py` (157) — قائمة الطلبات paginated.
- `proxy_admin_stats.py` (271) — اللوحة الرئيسية + إحصائيات + toggle.

كذلك `sync.py` (1165 سطراً سابقاً) **تم تقسيمه في DOC 05 TASK-5.2** إلى
4 وحدات + Facade:

- `sync.py` (99 سطراً) — Facade يُعيد تصدير كل الـ crons.
- `sync_activation.py` (430) — activate_pending_proxies.
- `sync_notifications.py` (202) — notify_expiring_proxies.
- `sync_status.py` (307) — monitor_proxycheap_balance + sync_active_proxies_status.
- `sync_extend.py` (429) — process_auto_extend_proxies.

### 4.2 `modules/sms/handlers/sms_user*.py`

نفس النمط، بفارق مماثل:

| الملف | الأسطر |
|---|---:|
| `sms_user_handlers.py` | 495 |
| `sms_user_input.py` | 366 |
| `sms_user_keyboards.py` | 122 |
| `sms_user_validators.py` | 111 |
| `sms_user.py` (نقطة دخول/تجميع) | 95 |

> **ملاحظة انحراف موثَّقة:** وصف المهمة الأصلي ذكر "4 ملفات". العدّ الفعلي
> هو **5 ملفات**. نفس السبب: هذه جولة توثيق فقط، فالرقم المُدرَج هنا هو
> الرقم الحقيقي المُتحقَّق منه، لا الرقم المتوقَّع مسبقاً.

### 4.3 `database/manager.py` → 7 مستودعات

هذا الرقم **مطابق تماماً** لوصف المهمة (7) — تم التحقق أعلاه في القسم 2.

---

## 5. قاعدة الـ 500 سطر

كل الملفات التشغيلية الجديدة أو المعدَّلة عبر الجولات 3–6 تخضع لحد أقصى
**500 سطر** (باستثناء `tests/`)، مطبَّق آلياً عبر:

- `scripts/check_file_size.py` — سكربت مستقل بلا اعتماديات، يفحص كل ملفات
  `.py` في المشروع (عدا `tests/`, `__pycache__`, البيئات الافتراضية)
  ويرفع `SystemExit(1)` عند أي تجاوز.
- Pre-commit hook `check-file-size` (انظر `CONTRIBUTING.md`) — يمنع أي
  `commit` يحتوي ملفاً متجاوزاً قبل وصوله للمستودع أصلاً.

اعتباراً من DOC 05، **جميع ملفات القسم تلتزم بقاعدة الـ 500 سطر**.
الملفات التي كانت فوق الحد سابقاً وتم تقسيمها:

| الملف | الأسطر قبل | الأسطر بعد | الحالة |
|---|---:|---:|---|
| `modules/proxy/handlers/proxy_admin.py` | 715 | 78 (Facade) + 395 + 157 + 271 = 901 ✅ | 🟢 تم في TASK-5.1 |
| `modules/proxy/tasks/sync.py` | 1165 | 99 (Facade) + 430 + 202 + 307 + 429 = 1467 ✅ | 🟢 تم في TASK-5.2 |
| `modules/sms/services/sms_service.py` | 508 | 508 (لم يُقسَّم في DOC 05) | 🟡 خارج النطاق |

**ملاحظة:** `sms_service.py` (508) خارج نطاق DOC 05 (الذي يخص قسم البروكسي).
يُترك لجولة تنظيف مستقبلية لقسم SMS.

---

## 6. حماية `asyncio.gather` (Pattern 3 safety)

النمط الحرج المعروف بـ "Pattern 3" (استدعاء `asyncio.gather` على قائمة
مهام متعددة تتنافس على نفس صفوف قاعدة البيانات دون تحديد تزامن) يُدار في
موقعين معروفين:

- `modules/proxy/tasks/sync.py::activate_pending_proxies` — محمي بـ
  `asyncio.Semaphore(5)` + `return_exceptions=True` (وسم `[GATHER-LOG-FIX]`).
- `modules/sms/tasks/cleanup.py::_do_poll_waiting_sms_orders` — محمي بـ
  `asyncio.Semaphore(10)` + `return_exceptions=True` (وسم
  `[AUDIT-FIX-P4 SMS-020]`).

كلا الموقعين تم التحقق منهما فعلياً في الجولة 6 وهما محميان مسبقاً — لا
حاجة لتعديل إضافي. الالتزام الإلزامي لأي `asyncio.gather` جديد يُضاف
مستقبلاً على مهام تلمس صفوفاً مقفلة:

```python
semaphore = asyncio.Semaphore(N)  # N يُحدَّد حسب حساسية المورد المستهدف

async def _process_one(item):
    async with semaphore:
        ...

results = await asyncio.gather(
    *[_process_one(i) for i in items],
    return_exceptions=True,   # إلزامي — يمنع إسقاط استثناء واحد لكل الدفعة
)
```

أدوات وقائية إضافية (غير مُطبَّقة بعد على كود قائم، اختيارية للتبني
التدريجي — انظر ADR-0004 وADR-0006):

- `utils/lock_ordering.py` — `LockOrderGuard` يكشف انتهاكات ترتيب الأقفال
  (User→Order مقابل Order→User) عبر `LockOrderViolation`.
- `utils/deadlock_monitor.py` — `monitor_row_lock()` context manager
  يقيس ويُسجِّل زمن انتظار القفل، مع عتبتَي تحذير/حرج قابلتين للتهيئة.

---

## 7. خريطة الأنماط → المجلدات

| النمط | أين يُطبَّق | الغرض |
|---|---|---|
| Repository Pattern | `database/repositories/*.py` | عزل استعلامات/كتابات كل كيان (User, Order, Wallet...) في ملف مستقل |
| Service Layer | `services/order_*_service.py`, `modules/*/services/*.py` | فصل منطق الأعمال حسب المسؤولية (query/creation/payment/cancellation) |
| Facade Pattern | `database/manager.py`, `services/order_service.py`, `modules/proxy/handlers/proxy_user.py`, `modules/proxy/handlers/proxy_admin.py`, `modules/proxy/tasks/sync.py`, `modules/sms/handlers/sms_user.py` | حفاظ على واجهة استيراد واحدة ثابتة لكل الـ callers القائمة رغم تفكك التنفيذ داخلياً |
| Fail-Fast/Closed/Open Policy | كل الدوال (راجع ADR-0007) | توحيد سلوك الأخطاء حسب الفئة (أمان/مال/إشعارات) |
| Fencing Token | `utils/lifecycle.py` | حماية من split-brain في distributed lock |
| Extending-in-Progress Flag (CAS) | `modules/proxy/services/extending_flag.py` | منع السباق بين التمديد اليدوي والتلقائي |
| Notification Priority | `services/notification_service.py` | 3 مستويات (CRITICAL/WARNING/INFO) لتنبيهات الأدمن |
| PENDING_VERIFICATION State | `modules/proxy/services/proxy_reconciliation.py` | منع الاسترداد الخاطئ بعد timeout |

---

## 8. State Machine لطلب البروكسي (بعد DOC 03)

```
                              ┌─────────────────────────┐
                              │                         ▼
PENDING ──→ AWAITING_PROVISIONING ──→ ACTIVE ──→ EXPIRED
   │                ▲                          ▲
   │ timeout        │                          │
   ▼                │ verify_pending_verif     │
PENDING_VERIFICATION ┘                         │
   │                                            │
   │ مزود رفض                                   │
   ▼                                            │
FAILED ←─── _refund_and_cancel ─────────────────┘
```

- `PENDING`: الطلب أُنشئ، `execute_order` لم يُستدعَ بعد.
- `PENDING_VERIFICATION` (DOC 03 TASK-3.6): timeout حدث، ننتظر التحقق.
- `AWAITING_PROVISIONING`: المزود قبِل، ننتظر تفعيل البروكسي.
- `ACTIVE`: البروكسي مُفعَّل لدى المزود ومخزَّن في DB.
- `EXPIRED`: انتهت صلاحية البروكسي (تلقائياً من cron، أو يدوياً).
- `FAILED`: فشل + استرداد الرصيد.

---

## 9. ملاحظات للقارئ الجديد

- ابدأ من الـ Facade (`database/manager.py` أو `services/order_service.py`
  أو `modules/proxy/tasks/sync.py`) لفهم "ماذا تفعل الوحدة"، ثم انزل إلى
  المستودع/الخدمة المتخصصة لفهم "كيف".
- أي تعديل على منطق أقفال الصفوف (`with_for_update`) يجب أن يمر عبر
  مراجعة إضافية — انظر `CONTRIBUTING.md` وقسم "ملفات حرجة" في
  `.github/CODEOWNERS`.
- كل دالة جديدة يجب أن تُعلَّق بـ `[POLICY:fail-closed|fail-fast|fail-open]`
  (راجع ADR-0007).
- لسجل تفصيلي بكل قرار وانحراف موثَّق جولة بجولة، راجع سجل الجولات (مؤرشف خارجيًا —
  المؤشر `docs/history/README.md`) و `docs/adr/` (0001-0013) و `docs/runbooks/` (9 سيناريوهات).
