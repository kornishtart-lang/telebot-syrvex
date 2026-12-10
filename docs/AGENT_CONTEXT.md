# AGENT CONTEXT — آخر تحديث: 2026-12-03 (V4-POSTCLOSE-FIX بعد إقفال PHASE_15→18: بوابة الدفع التلقائي TSA — شام/سيريتيل/USDT + السحب + شحن الرصيد — مغلقة)

> **ملف الاستمرارية بين الجلسات (الطبقة 4 من خطة الحفظ).**
> ذاكرة الوكيل لا تنتقل بين الجلسات — المستودع هو الذاكرة. أي جلسة مستقبلية (مع أي وكيل) تفتح المستودع، تقرأ هذا الملف، وتكمل من النقطة نفسها بالضبط.

## أين نحن

خطة SAFE_LAUNCH الكبرى (5 مراحل / 4 بوابات G0–G3 / 21 يوماً):

- **PHASE_15→18 — بوابة الدفع التلقائي عبر TSA (مغلقة 2026-12-02)**: الدفع
  التلقائي عبر **TSA API** (tsa-api.com — الخطة الملزمة PLAN_TSA v2.0):
  إيداع شام/سيريتيل برقم العملية (find_tx بالشرط الثلاثي D12) + إيداع USDT
  كريبتو (white-label صالح 15..2880د + webhook ‏HMAC-SHA512 على الجسم الخام
  — القيد على received_amount حصراً) + 🧾 معاملاتي/إيداعاتي (PHASE_17) +
  💸 السحب (PHASE_18: خصم فوري عند الطلب E3 + استرداد تلقائي E4 + الحالة
  المجهولة E5 بلا retry أبداً + تبريد 24س + حد يومي + نافذة موافقة 14ي) +
  📱 شحن رصيد هاتفي كمنتج متجر ربحي (فئة `phone_recharge` — fulfillment
  يعترض الشراء بـ SkipHandler). **كل الأعلام false افتراضياً — نشر بلا أي
  تغيير سلوكي حتى يفعّل المشغّل (T0)؛ المسار اليدوي القائم سليم حرفياً وهو
  شبكة الأمان الدائمة لكل فشل (مصفوفة F-1→F-19).** البنية: عميل موحد
  `services/tsa_client.py` (هيدران منفصلان D2: X-Api-Key للمحافظ +
  merchant_api_key للكريبتو) + محرك `deposit_auto_service.py` (القيد الذري
  D7 بترتيب القفل الموحد Deposit→User — C-2) + ترحيلات 0014/0015 (فهرس
  UNIQUE جزئي على external_tx_id = خط الدفاع الأخير ضد الائتمان المزدوج)
  + لوحة أدمن «💳 الدفع التلقائي» (admin_menu:tsa بعد صف المزودين — مفاتيح
  SUPER_ADMIN بprobe حي) + 5 مهام بمعيار البيت تحت عائلة advisory ‏0x75Ax
  (D15) + مسار webhook ‏/webhook/tsa-crypto (تسجيل شرطي D11) + 135 مفتاح
  i18n (1543→**1678**). **مداخل الميزة:** زر «💳 الدفع التلقائي» في لوحة
  الأدمن (admin_menu:tsa — manage_store) — طرق payment_methods ذات
  `code=sham_cash/syriatel_cash/usdt` تفتح المسارات الجديدة من deposit_step2
  (الكود يُختار عند الإضافة/التحرير من handlers/payments_code.py) — زر «🧾
  معاملاتي» في المحفظة (whis:) — زر السحب شرطي payout_enabled (wd:) — منتجات
  فئة `phone_recharge` تفتح رحلة الشحن. الجرد والانحرافات الموثقة (7 فصول
  أعلاه في STATE.md): أمر العمل `docs/workorders/PHASE_15_TSA_PAYMENTS.md` +
  STATE.md قسم PHASE_15→18. الأساس الجديد: **2275/9/2xfail** (2273 إقفال +
  حارسا V4-POSTCLOSE-FIX 2026-12-03 — صنفا F821 في المعالجات عولجا:
  فرع F-2 اسم خاطئ والمسار اليدوي IKB بلا alias — عقد دائم: ruff الكامل
  شرط أي إقفال قادم) ·
  ruff نظيف · i18n 1678=1678 · ترحيلات 0001→**0015** · حارس RBAC أخضر.

- **PHASE_14 — ميزة «خدمات السوشيال ميديا (SMM)» بمزوّد SMM PRO (مغلقة
  2026-11-29)**: موديول مستقل `modules/smm/` كامل (20 ملفاً — نفس معمارية
  modules/sms حرفياً): جدول `smm_orders` مستقل (23 عموداً + ترحيل 0011
  up/down) + عميل httpx لعقد **SMM Panel API v2** (POST form-urlencoded
  واحد؛ المفتاح معامل `key` في الجسم حصراً؛ retry للقراءات فقط — لا retry
  على add/refill/cancel أبداً؛ `smmpro_base_url` قابل للضبط → أي لوحة v2
  بتغيير إعدادين) + الطبقة المالية (Decimal/ceiling دالة الكمية؛ قفل
  User→SmmOrder؛ **PARTIAL باسترداد نسبي** — حالة جديدة كلياً؛ محرك حالة
  موحّد يمنع double-spend؛ فشل غامض = استرداد + تنبيه حرج OD-4) + رحلة
  المستخدم (بحث inline ببادئة **`smm:`** ← رابط ← كمية ← تأكيد بقفل سعر
  60ث ← بطاقة بتحديث/إلغاء(خلف علم `smm_cancel_enabled`=false — OD-2)/تعبئة
  30ي+24س) + لوحة أدمن قسم كاملة (مفاتيح SUPER_ADMIN مزدوجاً بprobe قبل
  الحفظ — D4/D5) + 3 مهام (مراقب جماعي 60ث بدفعات ≤100 / استرداد عالق
  60ث / مراقب رصيد 60د) + 106 مفاتيح i18n (parity 1394=1394). **مداخل
  الميزة:** زر «📈 خدمات السوشيال ميديا» في شاشة المتجر (كولباك
  `smm_main` — بعد صف الأرقام المؤقتة OD-11-أ) — صف `📈 SMM PRO` في
  جذر «⚙️ المزودون» (`smm_admin_main`) — البحث inline بكتابة `smm:`.
  الجرد الكامل والانحرافات الموثقة وخطوتا المشغّل المتبقيتان (probe قدرة
  cancel ثم تفعيل العلم + Inline Feedback مفعّل): أمر العمل
  `docs/workorders/PHASE_14_SMM_PANEL.md` + STATE.md قسم PHASE_14. الأساس
  الجديد: **1673/9/2xfail** · ruff نظيف · R13 6/6 · i18n 1394=1394 ·
  ترحيلات 0001→**0011**.
  **تدقيق ما بعد التسليم (2026-11-30):** فحص بنداً بنداً مقابل الخطة
  الحاكمة (106/106 قيم حرفية · عمودي 23=23 · سلوكيات 1→54) — ثلاثة
  انحرافات أُصلحت بلا أي انحدار (wallet_service قمع الاستردادات · esc في
  بطاقة التأكيد · مفاتيح smm_low_balance_* في مراقب الرصيد) — التفصيل في
  أمر العمل §9 وSTATE.md قسم «تدقيق ما بعد التسليم». البطارية بعد
  الإصلاحات: **1673/9/2xfail** كما هي.

- **PHASE_12 — نقل ميزة «الأرقام المؤقتة + SMSPool» (منجزة 2026-11-29)**:
  موديول مستقل `modules/sms/` كامل (نموذج SmsOrder + ترحيل 0010 + عميل
  SMSPool بـ httpx مع مفتاح DB-مشفر ثم env + الطبقة المالية الذرية بقفل
  User→SmsOrder + معالجات المستخدم بالبحث inline `sms:`/`smsc:` + لوحة
  أدمن كاملة + المهام المجدولة الأربع + الإغلاق الرشيق). مداخلها: زر
  «📱 أرقام مؤقتة» بصف «حسابي» بالقائمة الرئيسية (كولباك `sms_main`) —
  «📱 إدارة الأرقام المؤقتة» بلوحة الأدمن (`sms_admin_main`،
  manage_settings) — صف SMSPool بلوحة «⚙️ المزودون» (قراءة رصيد). الجرد
  الكامل والانحرافات: `docs/workorders/PHASE_12_SMS_NUMBERS.md` + STATE.md
  قسم PHASE_12. الأساس الجديد: 1534/9/2xfail · ruff نظيف · R13 6/6 ·
  ترحيلات 0001→0010.
- **PHASE_10 — خطة التطوير الاحترافية (المرجع الخارجي §0)**: المرجع الحاكم
  الجديد لمستقبل المتجر (خمسة أسابيع / خمس مراحل / ستة قرارات من صاحب
  المشروع — الفصل الثامن للخطة).
  - **PHASE_10.1 (الإصلاحات الحرجة) — منفذة 2026-11-24**: المهات 1-1 إلى
    1-4 كاملة (E-01 اسم اللاعب charname في الرحلة والنداء والطلب؛
    E-02 بوابة صحة المزود قبل الخصم مع تمييز الحصة/التقني؛ E-03 اللقب
    الموثق على الطلب بكل مسارات الإنهاء؛ E-04 rubolx؛ E-05 الرد الفوري؛
    E-06 ترقيم السيرفرات) + ترحيل 0006 + 20 اختباراً. سجل التنفيذ:
    `docs/workorders/PHASE_10_P1_CRITICAL_FIXES.md` + STATE.md (قسم
    PHASE_10) + launch-log §PHASE_10-P1. الأساس: 1093/9 + 20 جديد (بيئة
    الجلسة تكشف 6 إخفاقات بيئية معروفة sentry/psycopg تخفق أيضاً على
    شجرة الإغلاق نفسها).
  - **PHASE_10.P3 `P3-V2` — مغلقة بالكامل (2026-11-25، ثلاث جلسات)**:
    أمرا العمل `docs/workorders/PHASE_10_P3_RELIABILITY_UX_V2.md` (الحاكم)
    و`PHASE_10_P3_RELIABILITY_UX.md` (V1). الموجات 0→8 كلها خضراء:
    S1→S8 (حرجة الزبون) · F1→F3/F7 (المال والإشعارات الصادقة والتتبع
    والكوبونات) · F4+CAT (الكتالوج والبحث) · F5+AD-1→AD-8 (اللوحة لا
    تنكسر + قرارات الأدمن فوق المزامنة + ترحيلا 0007/0008) · F6 (بدء
    وتنقل + حارس الكولباكات اليتيمة + إيداع صلب) · F8 (رحلة EN كاملة بلا
    عربية + Decimal) · F9 (البوابة والتوثيق). الأساس النهائي:
    **1395 passed / 9 skipped · ruff نظيف · R13 ‏6/6 · parity ‏1269=1269 ·
    ترحيلات 0001→0008** (+281 اختباراً صافياً فوق أساس الاستلام 1114/9،
    28 التزاماً أعلى `98ca5a3`). بندا فحص المالك اليدويان (S-01/S-02)
    موثقان في launch-log §PHASE_10-P3. **الشرط المسبق لإطلاق PHASE_11
    (تعدد المزودين MP0→MP6) تحقق — أمر عمله الجزء الثاني من ملف V2.**
  - **PHASE_10.2 (الواجهة)**: حُلّت عملياً ضمن P3 (ترقيم/فرز/بحث/ترويسة
    الرصيد) — تبقى قرارات القائمة الكبرى للخطة الأصلية عند توسيع
    الكتالوج (المرحلة الثالثة).
  - **PHASE_11 (تأسيس تعدد المزودين MP0→MP6) — مفتوحة (2026-11-26)**:
    أمر العمل الحاكم في الجزء الثاني من
    `docs/workorders/PHASE_10_P3_RELIABILITY_UX_V2.md` (شرطها المسبق تحقق
    بإغلاق P3-V2). **MP0 منجز** (الالتزام في launch-log §PHASE_11):
    `docs/adr/0022-multi-provider-scoping.md` — قوالب المفاتيح الموحدة
    (Redis ‏`{purpose}:{pid}`/`{pid}:{purpose}:…` + استثناء عدّادات معرف
    الطلب العامة · إعدادات `{pid}_{setting}` · alert_key ‏`{pid}:…` ·
    env: ‏`PROVIDERS` يبقى و`ALU_*` deprecated بتوافق خلفي قراءة · advisory
    مشتقة `0xB1xx`+hash لـMP3) + التزامات المزوّد المحوّل الثمانية
    (تعليق في `services/providers/base.py` + تجميد في STATE.md §4).
    **انحراف ترقيم موثق**: الأمر يسمي الوثيقتين ADR-0015/0016 والرقمان
    محجوزان (offsite/alertmanager) — الترقيم الفعلي **0022/0023**.
    **قرار المشغل 1 حُسم بالتوصية** (ADR-0022 كما صيغ). الترتيب الملزم:
    MP1 (مفاتيح Redis لكل مزود) → MP2 (ترحيل 0009 + إعدادات لكل مزود)
    → MP3 (حلقات لكل مزود) → MP4 (ويب هوك لكل مزود) → MP5 (اللوحة
    معلمة بالمزود) → MP6 (تصميم فقط — ADR-0023). أثر مستخدم صفري مع
    المزود الوحيد القائم؛ لا مزود حقيقي جديد — مزود وهمي في الاختبارات
    حصراً.
  - **PHASE_11 / MP1 منجزة (2026-11-26، هذه الجلسة)** — تقييد كل الحالة
    المشتركة بالمزود: صحة `health:{pid}` وإيقاف `dispatch_paused:{pid}`
    (رحلة المفتاح الدائمة كاملة: pause يكتب ويمحونا، resume يمحو الاثنين،
    القراءة تسقط للقديم) وعدّاد عام `dispatch_retries:{oid}` بالزرع؛
    namecheck/quota/serveropts تقبل provider_id (قيم aluu مطابقة حرفياً —
    صفر هجرة)؛ كل alert_key بنطاق المزود وكل نصوص التنبيه تحمل اسم
    العرض (يغلق N23)؛ البوابة والرحلة واللوحة والمراقب يمرون بمزود
    المنتج/الطلب. الأساس بعد MP1: **1409 passed / 9 skipped · ruff نظيف
    · R13 6/6** (لا ترحيل جديد). الاختبارات: `tests/test_phase11_mp1.py`
    (14 — عزل مزودين + رحلات التوافق) + معالم محدثة في 6 ملفات. العقود
    والانحرافات مجمّدة في STATE.md قسم PHASE_11.
  - **PHASE_11 / MP2 منجزة (2026-11-26، هذه الجلسة)** — مخطط الكتالوج
    متعدد المزودين: ترحيل **0009** (categories.provider_code +
    external_code بلا FK + تعبئة المُدار القائم لمزود aluu + down نظيف +
    مرايا models/اللقطة/بوابات test_migrations) · مطابقة قسم اللعبة
    بـ(parent_id, provider_code, external_code) بدل الاسم (يغلق N9 —
    تحرير الاسم لا يكسر المزامنة) مع **تبنّي** الأقسام القائمة بلا
    استنساخ · إعدادات لكل مزود `{pid}_allowed_codes`/`_blocked_prefixes`/
    `_game_names_ar` + الهامش العام من `{pid}_default_margin_percent`
    (يغلق N7: ثوابت ALU افتراض لـ aluu حصراً؛ غيره يبدأ فارغاً فشلاً
    مغلقاً) · إخفاء الأقسام المُدارة مقيّد بالمزود (يغلق K5). الأساس بعد
    MP2: **1422 passed / 9 skipped · ruff نظيف · R13 6/6 · ترحيلات
    0001→0009**. الاختبارات: `tests/test_phase11_mp2.py` (12 — المعيار
    الحرفي: مزودان يتشاركان pubgm → قسمان منفصلان بلا إخفاء متبادل +
    تبنّي الإنتاج القائم + عزل الإعدادات والهوامش). **التالي: MP3**
    (حلقات المزامنة/المراقبة لكل مزود بمفاتيح advisory مشتقة — ADR-0022).
  - **PHASE_11 / MP3 منجزة (2026-11-26، هذه الجلسة — fb3d6fb)** — حلقات
    المزامنة والمراقبة لكل مزود: دورة المصالحة صارت **تجميعاً ثم
    توزيعاً** (استعلام IN_PROGRESS واحد بلا أي تصلب مزود ← توزيع حسب
    order.provider_code — لكل مزود جسم دورته تحت قفله المشتق وبعزل فشل
    كامل؛ دفعات check_status_batch لكل مزود على حدة — يغلق MP-01) ·
    المزامنة اليومية ومراقب الرصيد حلقات على get_all_providers() بعتبة
    `{pid}_low_balance_threshold_usd` لكل مزود (يغلق N25) · مفاتيح
    المراقب الداخلية (gone_ids/stuck/balance) معمّمة بالمزود بقيم aluu
    مطابقة بايت-بايت · مفاتيح ADR-0022 §5: `provider_task_lock_key(slot,
    pid) = 0xB1000000|(slot<<16)|fnv1a_16(pid)` مع بقاء عائلة 0xA1xx
    المحجوزة لمزود aluu حرفياً (الاستبعاد AD-1 محفوظ). الأساس: **1440
    passed / 9 skipped**. الاختبارات: `tests/test_phase11_mp3.py` (18).
  - **PHASE_11 / MP4 منجزة (2026-11-26، هذه الجلسة — 4f5258b)** — ويب هوك
    لكل مزود: المسار العام `POST /webhook/{pid}` يسجل عند ضبط
    `{pid}_webhook_url` (aluu توافقاً: ALU_WEBHOOK_URL env حرفياً) ·
    استراتيجية التوقيع مفوَّضة للمزود (`BaseProvider.verify_webhook`
    افتراضياً False فشلاً مغلقاً؛ AluuProvider بالصيغة الحرفية وسره
    `_webhook_secret` بقراءة طازجة DB-ثم-env) · **فحص هوية الطلب (يغلق
    N18)**: حدث مزود B لطلب ALU → تجاهل بهدوء برمز PROVIDER_MISMATCH
    وصفر حسم · اختبارات V1 الخمسة (وT6 كاملة) أعيدت للمسار العام. الأساس:
    **1461 passed / 9 skipped**. الاختبارات: `tests/test_phase11_mp4.py`
    (21) + معالم test_phase9_webhook محدثة موثقة.
  - **PHASE_11 / MP5 منجزة (2026-11-26، هذه الجلسة — c9fbbf6)** — لوحة
    المزودين معلمة بالمزود: `ProviderCallback` يضم `provider_id` (كل زر
    يحمل مزوده) · القائمة الجذرية من السجل (الصفوف المستقبلية المعطلة
    حُذفت — السجل مصدر الحقيقة) · الشاشات كلها بمزود الزر (رصيد/عتبة/
    حصة · مفاتيح `{pid}_api_key`/`{pid}_secret_key` وتدوير بعميل تحقق من
    صنف مزوده · هوامش عام وأقسام بنطاقه · مزامنة بملخصه · معلقون
    بفلترته · رفع إيقاف لمزوده · حجب من نطاقه) · مزود مجهول → toast
    صريح · i18n: قيم الـ9+9 المصلبة بـALU معلمة `{provider_name}` (parity
    1269=1269، حارس صفر-ALU-خام). الأساس: **1481 passed / 9 skipped**.
    الاختبارات: `tests/test_phase11_mp5.py` (21) + معالم T10/AD-7 محدثة
    موثقة.
  - **PHASE_11 / MP6 منجزة (2026-11-26، هذه الجلسة — تصميم فقط بلا كود)**:
    `docs/adr/0023-provider-capabilities-and-routing.md` (مقبول
    بالتوصية بانتظار تثبيت اعتماد المشغل) — سلال القدرات
    (SupportsNameCheck/ServerOptions/CatalogSync/Webhook) · أنواع مفتاح
    التسليم الخمسة `delivery_key_type` (email/phone يغلقان N42) · تعميم
    بطاقة أكواد التسليم F3-V2 · سياسة التوجيه بين مزودين (الأرخص
    فالمتوفر + طلب ابن `parent_order_id` بعد استرجاع الأصل — قدسية
    partner_order_id محفوظة؛ الترحيلان 00010/00011 **مرشَّحان بالتصميم
    حصراً**) · سياسة السلة لكل نوع. STATE.md §7/بند 8 يضم بنود التنفيذ
    المرتبة.
  - **PHASE_11 — مغلقة بالكامل (2026-11-26)**: MP0→MP6 كلها خضراء
    (الأساس النهائي: **1481 passed / 9 skipped · ruff نظيف · R13 6/6 ·
    parity 1269=1269 · ترحيلات 0001→0009**). عقد «إضافة مزود ثانٍ = ملف
    محوّل + سطر سجل + شاشة مفاتيح» مثبت في STATE.md قسم PHASE_11. **لا
    مهام متبقية** — ما يلي: تثبيت اعتماد ADR-0023 من المشغل (أول جلسة)
    + فحص المالك اليدوي لـPH11-3 + تنفيذ MP6 بأمر عمل مستقل عند أول مزود
    SMS/AI فعلي + عناصر «الجيل القادم» بترتيب STATE.md §7.

- **PHASE_0 (FIXES) — مغلقة**: الجلسات A/B/C + التصحيحات T0.4b / T0.5b / T0.7b. التوثيق الكامل في `docs/launch-log.md`.
- **PHASE_1 (INSTALLER) — منجزة تقنياً**:
  - T1.1–T1.4 مدمجة في المستودع (bootstrap.sh + env.customer.example في الجذر، عدّة التجهيز تحترم `.env` القائم، دريل أول عند التجهيز، اختبار انحدار أسلوب تيليجرام).
  - بوابة G0 عبرت ميدانياً على بيئة نظيفة (كودسبيس، 2026-11-07): `DEPLOYMENT READY (infra)` من أول محاولة بلا أي `PROVISION-FAIL`، الترحيلات 0001→0004 + فحوص drift 23/23، ثم 8/8 حاويات كلها `healthy` و`/health = 200` و`getMe` سليم.
  - سلسلة G0fix1–7 كلها مرتدة إلى المستودع (لا إصلاحات معلّقة في مجلد النشر).
- **PHASE_2_STORAGE — كود الجزئين منجز [JULES] (الموحدة T2.1–T2.4 + أوامر P2.1–P2.4، 2026-11-11)**:
  - T2.1 الطبقة الساعية (نسخة hourly سحابية عند :45، RPO ساعة، احتفاظ عددي)؛
    T2.2 بند الخزينة في doctor؛ T2.3 عزل مسار السحابة؛ T2.4 نظافة المستودع؛
    T2.5 مؤجلة (قرار الخطة).
  - **جلسة PHASE_2_STORAGE (أوامر P2.x)** — أمر العمل في
    `docs/workorders/PHASE_2_STORAGE.md`، سجلها الكامل في
    `docs/launch-log.md` §PHASE_2 (STORAGE):
    - **P2.1** أعلام `--central-*` (كل الأربعة أو لا شيء، https فقط،
      حذفها = تأجيل) + remote `central:` من env فقط + توثيق متزامن في
      .env.example وops/ops.env.example؛
    - **P2.2** `ops/cloud/central_sync.sh` (cron `0 * * * *` مزاح عن :45):
      يرفع أحدث زوج موقّع إلى `central:<bucket>/<id>/backups/`،
      `central_state.json` بلا أسرار، احتفاظ scoped لا يلمس vault/،
      **فشل الرفع لا يفشل النسخة المحلية (عكس cloud_sync عمدًا — القرار
      مسجل)**، غير الموقّع يُرفض؛
    - **P2.3** الفجوة المؤكدة (مسار سحابي بلا نطاق نشر في الكيت + مثال
      ops.env.example) أُصلحت وبوابة الانحدار صارت تمسح ops/ أيضًا؛
    - **P2.4** `ops/cloud/key_escrow.sh` + خطوة `[escrow]` في الكيت:
      الزوج المفتاحي محمي AES256 (نسخة مضيف + خزينة مركزية scoped)،
      العبارة تُطبع مرة واحدة على البطاقة ولا تدخل أي ملف، فشل الخزينة
      مع مركزي مفعّل = فشل تجهيز fail-closed، doctor ‏[11/12] يفحص الوجود
      **والحداثة** (KEY_ESCROW_MAX_LAG_DAYS، تحذير لا فشل)؛ الدورة أثبتت
      بـgpg حقيقي (فك ← استيراد ← المفتاح السري حاضر)؛
    - **P2.5 متخطاة بلا عقوبة** (كما يسمح الأمر — نفس قرار T2.5).
  - **المتبقي [OPERATOR] لـPHASE_2**: Part A (بناء السيرفر المركزي وفق
    `docs/runbooks/offsite-cloud.md` §10) ثم Part C (حزمة إصدار جديدة من
    شجرة ما بعد الجلسة + تجهيز بأعلام `--central-*` + **إثبات G1**
    «نسخة تُستعاد من خارج السيرفر» من آلة المشغل — الخام في launch-log
    §G1).
- **PHASE_3 (PILOT) — T3.1 [JULES] منجزة (2026-11-10)**:
  - CI: مهمة test تثبّت `requirements.txt + requirements-dev.txt` كاملين على Python 3.11؛ حارس أسلوب ترويسة تيليجرام صار يشمل كل `ops/**/*.sh` (اختبار جديد).
  - البيئة المطابقة: البطارية كاملة على Python 3.11.18 + PostgreSQL 15.19 حقيقية (init_db → up 0001–0004 → verify 23/23 → بوابة العبث exit 2 → فحص الاستعادة) — التفاصيل والأدلة في `docs/launch-log.md` §PHASE_3.
  - عُولج: اختبار G0fix5 قديم (pgrep -x)، تحذير دائرة `inventory_items ↔ orders` (`use_alter=True` — تحقق على SQLite وPG)، مهمة CI migrations كانت ستنهار بعد بوابة G0fix4 (أُعطيت أعلام opt-in للبيئة النظيفة).
  - الوثائق: مسارات شجرة /ops في كل الأدلة (بما فيها `verify_bringup.sh` التنفيذي)، مسار النشر الموحد في DEPLOYMENT_GUIDE، زيف «Authorization header» أُصلح إلى path-style، الطبقة الساعية + صلاحيات ADMIN/SUPER_ADMIN صيغت، وعد تعدد الزبائن على VPS واحد حُذف من RUNBOOK Step 11.
- **T3.1-fix [JULES] منجزة (2026-11-11، فوق ZIP post-T3.1)** — سجلها الكامل في
  `docs/launch-log.md` §PHASE_3 (T3.1-fix):
  - **بوابة R13 (portability) كانت حمراء عند الاستلام** (فشولان دخلا بلا ملاحظة
    عبر G0fix2/G0fix6 لأن البطارية المسجلة أسقطت البوابة بعد جلسة Phase-H):
    متغير محلي `services`/اقتباس `services.db2` في اختبار G0fix2 → إعادة
    تسمية وصياغة؛ `HEALTH_API_KEY_VAL` داخلي للتجهيز → ضم إلى
    `ENV_INTERNAL_ALLOWLIST` بتعليق منشأه. **استعيد: PASS 6/6**.
  - **ruff F401 واحد** (`import pytest` بلا استخدام منذ phase-0.C) → حُذف.
    **ruff صار نظيفًا**.
  - بطاقة النشر صارت صادقة عن docker (علم `DOCKER_PIN_APPLIED`): لا تطبع
    «pin (apt-mark held)» إلا إذا ثبت الكيت فعلًا — ملاحظة AGENT_CONTEXT
    التجميلية أُغلقت.
  - **`PHASE_3_PILOT.md` صار داخل المستودع (الجذر)**: كان مُشارًا إليه 3 مرات
    وهو غير موجود؛ نسخة أعيد بناؤها من سجلات المستودع نفسه (كل أمر
    مُتحقق منه، المنشأ مُصرّح، الأصل مرجع عند الاختلاف).
  - **الإصلاح الإجرائي**: بوابتا R13 + ruff دخلتا البطارية المسجلة أدناه
    (درس: البوابة خارج البطارية تتحول إلى انحدار صامت).
- **phase-4.prep [JULES] منجزة (2026-11-11، فوق ZIP post-T3.1-fix)** — سجلها الكامل في
  `docs/launch-log.md` §PHASE_4-prep:
  - استُلم أمر عمل PHASE_4_CUSTOMER مع ZIP post-T3.1-fix؛ **فحص شرط البدء رفضه
    الآن**: بوابة G2 حمراء (grep T3.2–T3.5/G2 في launch-log = صفر نتائج) والوسم
    `v4.0.0` غير موجود (الوحيد `v4.0.1` قديم من G0fix6 عند `c6513c1`) — وفق
    الخط الأحمر 1 («لا بيع ولا وعد بيع قبل G2») و R14 («لا يُختلق دليل»)
    **لم يُنشأ الوسم ولم تُفتح المرحلة**.
  - بطارية الاستلام أعيدت كاملة على الشجرة المستلمة: خضراء (الأرقام في
    launch-log).
  - **حزمة مستندات الزبون أُنشئت** (docs-only): `docs/customers/` (فهرس +
    الملحق أ لدليل تيليجرام للزبون + ورقة حدود الملكية + التزام الدعم للشهر
    الأول) و`docs/incidents/` (القاعدة + قالب ملف الحوادث) — كلها بأمر عمل
    PHASE_4، بلا ابتكار التزامات جديدة.
  - `release_v4.0.0.zip` بُنيت من `scripts/make_release.sh` وتحققت نظافتها
    بـ`scripts/verify_release.sh` (من الشجرة النهائية لهذه الجلسة).
  - **التالي [OPERATOR] بالترتيب**: PHASE_2 (المركزي + G1) ← T3.2–T3.5
    بأوامر `PHASE_3_PILOT.md` ← لصق الأدلة الستة في launch-log ← إنشاء
    وسم `v4.0.0` (الأمر حرفيًا في PHASE_3_PILOT.md §G2) ← `git push` ← عندها
    تبدأ PHASE_4 فعليًا بحزمتها الجاهزة في `docs/customers/`.
- **تحديث المسار الكبير (2026-11-12..14) — خطة الأسطول FLEET_PLAN_V2 حلّت
  محل تسلسل PHASE_3..PHASE_4 القديم لما بعد G1** (قرار المشغل المسجل):
  - **PHASE_5 (FLEET_CODE) + PHASE_6 (FLEET_SIMULATE) — مغلقتان بـG-F1-final**
    (commit ‏`1b39801`): طبقة تحكم botctl (دورة حياة كاملة + state machine +
    حرس عزل/موارد) + محاكاة بلا سيرفر، ‏harness ‏48/48 مرتين (منها boomerang
    بصفحة نظيفة) + ‏61 اختبار pytest + readiness ‏PROCEED. التفاصيل الكاملة
    في launch-log §PHASE_5/§PHASE_6.
  - **PHASE_7 pre-flight — منجزة (هذه الجلسة، 2026-11-14)** — سجلها الكامل
    في launch-log §PHASE_7 pre-flight، وأمر عملها
    `docs/workorders/PHASE_7_FLEET_PROVE.md` (دليل الأيام 15-21 الفعلي):
    FLEET_MODE في سلسلة النسخ/الاستعادة (loader fail-closed ‏+ ‏--deployment)،
    قوالب compose ‏V2 (حدود non-swarm فعلية + منافذ المصادر + منفذ صحة
    8080+فهرس لكل زبون)، المُرسِل + غلاف compose + مولّد .env المنصة +
    فحوص الـ18 (`bringup/verify_bringup.sh --fleet`) + مدير أهداف
    Prometheus + ‏botctl `status <id>`/`doctor --sql` + قالب
    `docs/incidents/fleet-issues.md`. علّتان جذريتان أُصلحتا قبل الصندوق:
    createdb بدور الزبون في الدرايل (درز مدير المنصة) وعبارة gpg ‏تبدأ
    بشرطة (`--passphrase=`). البطارية: ‏pytest ‏917 passed (كامل المستودع
    بعد تثبيت المتطلبات) + harness ‏48/48 مرتين + ruff نظيف.
  - **PHASE_8 pre-flight — منجزة (هذه الجلسة، 2026-11-14)** — سجلها الكامل
    في launch-log §PHASE_8 pre-flight، وأمر عملها
    `docs/workorders/PHASE_8_FLEET_CUSTOMER.md` (دليل الأيام 22-31 الفعلي):
    فحص وثيقة PHASE_8 مقابل الكود كشف فجوات سُدّت جميعاً: `botctl doctor
    --all` (كان غير موجود — المهمة 29.1 تفترضه) + عمودا bk/dr في جدول
    status الجماعي (معيار G-F3/5 كان فردياً فقط) + `density_check.py`
    (قياس + قرار GO/PROCEED-WATCH/STOP بعتبات هامش مُعَمّمة 70/85% —
    تصلح R2G وR4G) + `soak_daily.sh --day N/7` (فحوص اليوم الواحد) +
    `verify_gf3.sh` (المعايير الثمانية + كتلة أدلة للصق). **القرار الحاكم
    المسجل (المشغل): الذاكرة تحكم والعدد يُقاس لا يُفترض** — تناقض أرقام
    الكثافة في الوثيقة (2/3/5 على R2G) حُسم بالعتبات، والسقف المُعلَن
    يُكتب من القياس الفعلي. البطارية: pytest كامل 917 passed +
    ملفات الأسطول 81 passed (20 جديدة) + harness 48/48 مرتين + ruff نظيف.
  - **التالي [OPERATOR] — حرفياً أمر العمل**: شراء R2G (اليوم 15) ثم
    `bash ops/fleet/scripts/make_platform_env.sh …` ← `ops/fleet/fleet-compose.sh
    up -d` ← اليوم 16: `botctl new trial-01` + deploy ← اليوم 17: الفحوص
    الـ18 + الدرايل ← اليوم 18: soak ‏24h + التسجيل في fleet-issues.md ←
    اليوم 19: **جولة الإصلاح الواحدة (ONE commit — رسالة Jules جاهزة في
    أمر العمل §19.1)** ← اليوم 21: بوابة G-F2 (بنودها الثمانية في
    fleet-issues.md) ← ثم PHASE_8 بأمر عملها الجاهزة (الأيام 22-31 حتى
    G-F3 عبر `verify_gf3.sh`).
  - **PHASE_9 (ALU_PROVIDER) — مغلقة (2026-11-21)** — سجلها الكامل في
    launch-log §PHASE_9، أمر عملها `docs/workorders/PHASE_9_ALUU_PROVIDER.md`،
    والمرجع الحاكم لسلوك ALU: `docs/api/ALU_API_AGENT_SPEC.md`. عبر أجزائها
    الثلاثة (ذاكرة التنفيذ بين الأجزاء: STATE.md — عرف ملزم): طبقة مزودين
    موحدة (`services/providers/` بشجرة استثناءات كاملة) + ترحيل 0005 (أعمدة
    بيانات بلا FK، ADR-0014) + مزامنة كتالوج بتسعير طبقي
    (Decimal/ROUND_HALF_UP، إخفاء لا حذف) + فحص اسم إلزامي بكاش Redis +
    تنفيذ ثنائي الطور (CORE-020: خصم في معاملة، إرسال خارجها) بإنهاء موحد
    idempotent (تسليم أو استرجاع ذري + سحب عمولة VULN-2.10) + مراقب دوري
    كل 60 ث (ضمانة الحسم — الإطلاق poller-only من اليوم الأول) + مستقبل
    webhook موقّع HMAC على البايتات الخام (مشروط بضبط ALU_WEBHOOK_URL بعد
    نطاق عام + TLS) + لوحة أدمن «⚙️ المزودون» (مفاتيح SUPER_ADMIN بتدوير
    بخطوتين وتحقق الزوج قبل الحفظ وكتابة Fernet، طلبات معلقة بحسم يدوي على
    العقد الموحد، هوامش عامة وطبقية، مزامنة فورية، إعادة تسعير جماعية،
    قائمة حجب ثابتة). البطارية النهائية: **1093 passed / 9 skipped · ruff
    نظيف · R13 6/6** (أساس استلام phase8-FIXED4 كان 976/9 — المرحلة أضافت
    117 اختباراً صافياً عبر أجزائها الثلاثة).

## البيئة

- المستودع: `/workspaces/telegram-shop-bot` — الفرع `v4.0/phase-h` (المصدر الحقيقي؛ آخر دفع معروف إلى origin عند `9839433` / G0fix5؛ التزامات G0fix6/7 + T3.1 + T3.1-fix بعده تحتاج رفعًا).
- مجلد النشر: `/opt/g0-test` (خارج git — أي إصلاح فيه يجب أن يُرَدّ إلى ملفات المستودع المصدرية: درس الطبقة 2).
- حزم التسليم: ZIP كامل مع `.git` (آخرها: phase-4.prep — `telegram-shop-bot_phase4_prep_full_20261111.zip`؛ تسبقها T3.1-fix `…_T3.1fix_full_20261111.zip`، post-T3.1 `…_T3.1_full_20261110.zip` وG0fix7 `…_v4.0.1_full_20261108.zip`) + حزمة الإصدار `release_v4.0.0.zip` المبنية من شجرة phase-4.prep (متحقق نظافتها).
- الذاكرة الرسمية للمشروع: هذا الملف + `docs/launch-log.md` (سطر لكل جلسة بأدلتها).

## أسباب جذرية مُثبتة (بوابة G0 — سلسلة G0fix)

| الالتزام | العرض | السبب الجذري المُثبت |
|---|---|---|
| `8ee006c` | G0fix1 | `mkdir` بمجموعة setgid يجعل homedir بغير 700 فيرفضه gpg — تطبيع إلى 700 بعد genkey |
| `53eed64` | G0fix2 | صيغتا حدود موارد في آن واحد (`pids_*` مع `deploy.resources.limits`) — توحيد بصيغة واحدة |
| `09ca365` | G0fix3 | supercronic يبتلع مخرجات `compose run` — اكتشاف uid الـsidecar عبر `compose exec -T` |
| `a658921` | G0fix4 | بوابة drop 0004 تحتاج opt-in التثبيت النظيف في db_setup (probe + guard) |
| `9839433` | G0fix5 | `pgrep -x` لا يطابق أبداً في busybox — فحص الصحة كان يفشل بصمت والسجلات تقول «نجاح» — استُبدل الفحص + حلقة انتظار 120s في final-health |
| `c6513c1` | G0fix6 | Prometheus 2.54 لا يدعم هيدر scrape مخصصاً والوسيط كان يقبل `X-Health-API-Key` فقط — قبول `Authorization: Bearer` + كتلة `authorization` في `prometheus.yml` + رندر `__HEALTH_API_KEY__` عند التجهيز |
| `869ee7f` | G0fix7 | فجوة اختبار: `build_release_zip` في الـharness كُتب قبل وجود `monitoring/` فالأرشيف المُحاكى بلا `prometheus.yml` وتتعثر 8/29 حالة — إدخال `monitoring/` في الأرشيف + حارس انحدار إيجابي (استهلاك الـplaceholder) |
| *(T3.1-fix)* | R13 | انحداران صامتان من G0fix2 (`services` متغير محلي/اقتباس يطابقان نمط check-1) وG0fix6 (`HEALTH_API_KEY_VAL` غاب عن `ENV_INTERNAL_ALLOWLIST`) — البوابة كانت خارج البطارية المسجلة فلم يرصدها أحد؛ العلاج المادي + ضم البوابة للبطارية (سجل كامل: launch-log §PHASE_3 T3.1-fix) |

## الإصلاحات المطبقة

كل السلسلة مرتدة إلى المستودع — لا `sed` عالق في مجلد النشر:

```
869ee7f  phase-1.G0fix7: stage monitoring/ in the harness release zip (close G0fix6 test gap)
99a758b  phase-1/2 follow-up: R13 portability gate green again after the session's new seams
f1b059f  phase-2.T2.4: repo hygiene — personal id, doctor count, release exclusions parity
0ec3c68  phase-2.T2.3: cloud-path isolation — every default/render carries the deployment id
d5d56dd  phase-2.T2.2: key-escrow check in doctor (item [11/12], resources → [12/12])
a41f046  phase-2.T2.1: hourly backup tier (RPO 1h, cloud-only, Telegram-isolated)
e7cb8fa  phase-1.T1.3: first restore drill at provisioning time (delivery condition)
2e45433  phase-1.T1.2: the provisioning kit respects an existing bootstrap-init .env
c6513c1  fix(monitoring): G0fix6 — Prometheus scrape auth for telegram_bot /metrics
9839433  G0fix5: backup sidecar healthcheck (drop pgrep -x) + final-health 120s wait loop
a658921  phase-1.G0fix4: db_setup carries the fresh-install opt-in for the 0004 drop gate
09ca365  phase-1.G0fix3: discover sidecar uid via compose exec -T
53eed64  phase-1.G0fix2: single-syntax resource limits
8ee006c  phase-1.G0fix: normalize GPG homedir to 700 after genkey
2d4ccb6  phase-1.T1.4: light integration test for bootstrap.sh
891ac74  phase-1.T1.3: align doctor with phase-0 defaults
5996848  phase-1.T1.2: pre-fill cloud access keys silently from env.customer
79e0365  phase-1.T1.1: introduce bootstrap.sh + env.customer.example to repo root
```

البطارية الخضراء الأخيرة (أُعيد التحقق على شجرة post-T3.1-fix بتاريخ
2026-11-11 — بطاريات pytest الثلاث على **Python 3.11.18** (إصدار صورة
الإنتاج، مع PostgreSQL 15.19 حقيقية) بقت من جلسة T3.1 نفسها؛ بطاريات
الجلسة (harness/R13/ruff/vulture) أعيدت على 3.12.16 بيئة الجلسة
[تغييرات T3.1-fix لا تلمس كودًا يفرّق بين 3.11/3.12]):

```text
bash ops/provision/harness/run_harness.sh        → HARNESS RESULT: PASS (36/36 — أُضيفت clean_central وescrow_vault_fail)
python -m pytest -q --tb=short                  → 917 passed, 9 skipped (كانت 884 عند استيراد جلسة PHASE_2_STORAGE)
python -m pytest tests/ ops/tests/ -c pytest.ini → 917 passed, 9 skipped (استدعاء CI نفسه)
bash tests/test_bootstrap.sh                     → PASS (exit 0)
bash ops/verify_portability.sh                   → RESULT: PASS — 6/6
ruff check . --select F401,F811,F841 --exclude .venv → All checks passed
docker compose config -q                        → [غير قابل للتشغيل في بيئة الجلسة — لا Docker]
```

(آخر بطارية خضراء كاملة: شجرة جلسة PHASE_2_STORAGE 2026-11-11 — كانت 884/9
+ 34/34 على شجرة الجلسة الموحدة قبلها.)

ملاحظة: البطاريات المسجلة قبل T3.1 كانت `ops/tests/` وحدها (156 اختبارًا) —
لهذا لم يُلحظ فشل `test_backup_sidecar_healthcheck_present` المسبق (راجع
launch-log §PHASE_3: الفشل كان قائمًا منذ G0fix5 وظهر فقط الآن بالتشغيلة
الكاملة على البيئة المطابقة).

## الخطوة التالية بالضبط

> **[PHASE_12 — 2026-11-29] ميزة «الأرقام المؤقتة + SMSPool» منقولة بالكامل**
> (موديول مستقل modules/sms/ — عميل httpx + ترحيل 0010 + المهام الأربع +
> الأزرار + الصلاحيات + بوابة inline + الاختبارات). الأساس الجديد:
> **1534 passed / 9 skipped / 2 xfailed · ruff نظيف · R13 6/6 · ترحيلات
> 0001→0010 · 15 جدول ORM**. التفصيل الكامل + الجرد بنداً بنداً:
> `docs/workorders/PHASE_12_SMS_NUMBERS.md` + قسم PHASE_12 في STATE.md
> (عقود الميزة المثبتة + الانحرافات). **[OPERATOR] الميزة معطلة عملياً حتى
> إدخال مفتاح SMSPool** (`SMSPOOL_API_KEY` في env أو مفتاح settings
> `smspool_api_key` مشفراً Fernet) + الفحص اليدوي للرحلة (الخطة §6.1/
> §6.2 على بيئة تجريبية بإذن المالك). مداخلها للمستخدم: زر «📱 أرقام
> مؤقتة» بصف «حسابي» بالقائمة الرئيسية + بحث inline `sms:`/`smsc:`؛
> للأدمن: «📱 إدارة الأرقام المؤقتة» باللوحة + صف SMSPool بلوحة المزودين.

> ملاحظة phase-4.prep (2026-11-11): البنود أدناه أُعيد ترتيبها في قائمة واحدة
> بالترتيب الزمني الصحيح — البنود 3–5 السابقة هي جوهر T3.3–T3.4 وتفاصيلها
> في `PHASE_3_PILOT.md`، والوسم لا يُنشأ إلا بعد لصق الأدلة الستة كاملة.
> ملاحظة PHASE_9 (2026-11-21): البند 0 أدناه هو شرط تشغيل متجر الشحن
> الآلي الجديد — لا يعمل أي جزء من PHASE_9 في الإنتاج قبل إتمامه.

0. **[OPERATOR] فحصا المالك اليدويان لـP3-V2** (launch-log §PHASE_10-P3):
   (أ) شراء لعبة قائمة سيرفرات من بوت تجريبي (إثبات S-01)؛ (ب) رحلتان
   متتاليتان لمنتَجين مختلفين مع هجر الأولى منتصفها (إثبات S-02).
1. **[الوكيل القادم] PHASE_11 — تعدد المزودين (MP0→MP6)**: أمر العمل
   كامل في الجزء الثاني من
   `docs/workorders/PHASE_10_P3_RELIABILITY_UX_V2.md` (شرطه المسبق تحقق
   بإغلاق P3-V2). يبدأ بـMP0 (سجل قرار معماري واصطلاحات — يحتاج اعتماد
   المشغل لقالب المفاتيح) ثم MP1 (مفاتيح Redis لكل مزود). لا يُضاف أي
   مزود حقيقي — تأسيس معماري محايد السلوك فقط.
2. **[OPERATOR] تشغيل مزود ALU (PHASE_9 — ملحق ج في أمر العمل)**: حساب ALU
   وتوليد المفاتيح ← إدخالها من لوحة «⚙️ المزودون ← 🔑 مفاتيح API» (تدوير
   بخطوتين مع تحقق تلقائي — أو .env) ← إضافة IP العام للـ VPS في القائمة
   البيضاء (أو IP-free: `ALU_IP_FREE_MODE=true` + السر إلزامياً) ← شحن محفظة
   ALU بـ USDT BEP20 (عتبة التنبيه 5$ — المراقب يعمل كل ساعة) ← مزامنة أولى
   يدوية («زامن الآن») لظهور الكتالوج ← الخطة: البدء مجاناً (100 فحص/يوم)،
   Level 1 عند الاستهلاك المنتظم. الويب هوك لاحقاً: نطاق عام + TLS يمثل إلى
   8080 ثم ضبط `ALU_WEBHOOK_URL` — وحتى ذلك الإطلاق poller-only سليم بتأخير
   أقصى ~60 ثانية.
1. **[OPERATOR] push**: `git push origin v4.0/phase-h` — آخر دفع معروف عند `9839433` (G0fix5)؛ التزامات G0fix6/G0fix7 + T3.1 + T3.1-fix + phase-4.prep بعده تحتاج رفعاً (الطبقة 1 من خطة الحفظ). تحقق أولاً بـ `git log origin/v4.0/phase-h..HEAD --oneline`.
2. **[OPERATOR] PHASE_2_STORAGE — Part A ثم Part C** (`docs/workorders/PHASE_2_STORAGE.md`):
   بناء السيرفر المركزي وفق `docs/runbooks/offsite-cloud.md` §10 (آلة منفصلة،
   MinIO+TLS، bucket `shopbot-central`، مفتاح لكل نشر مقيد ببادئة
   `<deployment-id>/*`، جدار 9000/9001 — إحداثيات
   `CENTRAL_ENDPOINT/AK/SK/BUCKET` خارج المستودع دائمًا)، ثم حزمة إصدار
   جديدة من شجرة ما بعد جلسة PHASE_2_STORAGE + التجهيز بأعلام `--central-*`،
   ثم بوابة **G1** («نسخة تُستعاد من خارج السيرفر» من آلة المشغل: rclone
   من المركزي ← تحقق توقيع ← فك بمفتاح الخزينة ← استعادة لقاعدة نظيفة ←
   مطابقة الجداول/السجلات — الخام في launch-log §G1؛ عندها أيضًا التنفيذ
   اليدوي للطبقة الساعية داخل الحاوية: `docker exec telegram_shop_backup
   bash /ops/backup/backup.sh --tier hourly --triggered-by phase2:test`).
3. **[OPERATOR] T3.2–T3.5 بأوامر `PHASE_3_PILOT.md`**: قرار المواصفات (4GB موصى به) ← التثبيت النظيف (عند أول نشر نظيف: تأكيد هدف `telegram_bot` UP في أهداف Prometheus — الكيت يتحقق آلياً والـharness يحرسه) ← الفحوص الـ18 (`bringup/verify_bringup.sh` ثم `--sql` ثم `--db-subsystem` ثم `--after-soak`) + الشراء التجريبي + سلسلة النسخ/الدريل ← مراقبة 24 ساعة.
4. **[OPERATOR] بوابة G2**: لصق الأدلة الستة في `docs/launch-log.md` (بطاقة النشر، 18/18، الشراء E2E، سلسلة النسخ، الـsoak، الوسم) ← ثم `git tag -a v4.0.0` (الأمر الحرفي في `PHASE_3_PILOT.md` §G2) ← push الوسم.
5. **[OPERATOR] PHASE_4 عندها فقط**: أول زبون مدفوع بالدليل الاثني عشري — الحزمة الجاهزة في `docs/customers/` (الملحق أ يُرسل للزبون في الخطوة 4، الورقتان تُوقَّعان في الخطوة 10، ملف الحوادث يُفتح من `docs/incidents/TEMPLATE.md` في الخطوة 11).

### ملاحظات معلقة (تجميلية، غير حاجبة)

- ~~نص «docker pin: 5:27.3.1» في بطاقة النشر تجميليّ ومضلل~~ — **أُغلق في
  T3.1-fix (2026-11-11)**: البطاقة الآن تطبع pin فقط إن ثبت الكيت docker
  فعلاً؛ خلاف ذلك تطبع النسخة الموجودة + «pin not applied (install skipped)».
- توكن البوت الاختباري ظهر نصاً في جلسة اختبار سابقة؛ قرار [OPERATOR] مسجّل: بيئة تجريبية مؤقتة + بنية «أسرار طازجة بالبناء» تولّد توكنات جديدة لكل نشر — التدوير إلزامي قبل أول زبون حقيقي فقط.

## قواعد للوكيل القادم

1. لا تستخدم `pgrep -x` مع busybox (استخدم `-f` أو مطابقة PID).
2. لا ترفع `.env` أو أي أسرار إلى git (توكن، مفاتيح GPG، كلمات مرور) — الأسرار تولد بالبناء لكل نشر.
3. الفشل يُشخَّص قبل أن يُصلح — اعرض السبب الجذري أولاً (R9: فشلان متتاليان في نفس الخطوة → `BLOCKER_REPORT.md`).
4. أي إصلاح يُطبَّق في ملفات المستودع المصدرية، لا في مجلد فكّ الحزمة — مجلد النشر يُعاد بناؤه من المستودع.
5. عند إضافة ملفات إلى الكيت (مثل `monitoring/`) حدّث `build_release_zip` في الـharness في نفس الالتزام — درس G0fix7.
6. لا تعدّل منطق المتجر (شراء/طلبات/سلة/دفع/محفظة/منتجات) إطلاقاً.
7. لا تُفتح بوابة قبل خضرتها، ولا تُرسل مرحلة قبل إغلاق سابقتها.
8. الدائرة المعروفة `orders.inventory_item_id ↔ inventory_items.order_id`
   موسومة بـ`use_alter=True` (T3.1) — أي ForeignKey جديد في دائرة يحتاج
   الوسم نفسه وإلا عاد تحذير «Can't sort tables» في كل اختبار.
9. عرف PHASE_9 للمسارات المالية: **لا مسار موازٍ** — كل حسم لطلب مزود
   (ويب هوك/مراقب/لوحة أدمن) عبر `finalize_provider_order` وحدها، وكل
   استرجاع عبر عقدها الموحد نفسه؛ ولا HTTP داخل معاملة نشطة أبداً
   (CORE-020)، والحالة من `data.status` حصراً لا من `message`، و
   `partner_orderid` المقدس `ORD-{id}` لا يُولَّد ثانية.
10. الاستعادة اليدوية لسمة صفية (staticmethod) كدالة عادية تحوّلها
    method descriptor مرتبطاً — كل الإشعارات بعدها تفشل بصمت في الجلسة
    (دُرس AD-4): استخدم monkeypatch.setattr(Class, name, staticmethod(fake)).
11. حارسا لوحة الأدمن عند أي زر جديد في `get_admin_main_menu`:
    `LIVE_ADMIN_SECTIONS` (tests/test_phase10_8_verdict_checks.py) و
    `TestKeyboardWiring` (tests/core/test_admin_database.py — الأكثر
    امتيازاً يبقى آخر زر قبل العودة) — أي زر جديد يُضاف بإدارة العرفين
    معاً (درس T10).
