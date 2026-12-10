# APISYRIA API — Agent Spec (apisyria.com) [V18 / D-23 — مجمدة]

> **🔒 مقفولة [V18/PHASE_10 — 2026-12-08]:** رُوجعت كاملة عند إغلاق V18
> مقابل عقود §4 المجمّدة والقرارات D-16→D-23 — أي تعديل لاحق عليها هو
> جزء من يوم التفعيل نفسه (خطوة 1 أدناه: تعكس التغيير في الفيك أولاً ثم
> هنا ثم في السقالة) لا قبله.
>
> **هوية هذه الوثيقة:** المرجع الحاكم لتنفيذ مزوّد API SYRIA مستقبلاً داخل
> السقالة `services/payments/providers/apisyria.py` (بنفس عرف
> `docs/api/TSA_API_AGENT_SPEC.md`). الخطة الحاكمة هي `PLAN_V18_API_SYRIA
> v3.0` (§4 «العقود المجمّدة» — هذه الوثيقة ترتيبها المنهجي الكامل)؛
> عند أي تعارض: **توثيق API SYRIA الساري هو الحاكم** ولا يُخمَّن أي سلوك
> غير مذكور فيه.
>
> ⚠️ **حالة V18 (O-7/D-21):** API SYRIA **غير منفَّذة** — سقالة محجوبة
> التفعيل (فشل إقلاع صريح لو ضُبطت في env/KV). هذه المواصفة عقد تهيئة
> لا عقد تشغيل: يوم التفعيل يملأ الوكيل السقالة من هنا حرفياً.
>
> **خطوة 1 إلزامية قبل أي ملء (R-9):** إعادة التحقق من كل عقد أدناه ضد
> نسخة التوثيق السارية حينها — أي تغيء يُعكَس في الفيك
> (`tests/payments/fakes.py`) أولاً ثم في السقالة، ثم يُكمل الملء.
>
> **مصدر العقود المجمدة:** `PLAN_V18_API_SYRIA_v3.md` §4.0→§4.8 (نقل
> حرفي من توثيق apisyria كما وصل مع الخطة — 2,589 سطراً · 55 نقطة
> نهاية). ملف التوثيق الأصلي لم يُرفَق بحزمة V18 (موثق انحراف
> #V18-DEV-1 في STATE.md) — لذلك خطوة التحقق أعلاه **مضاعفة الأهمية**.

---

## 1) الهوية والمصادقة

- **العنوان الأساس:** `https://apisyria.com/api/v1` (env احتياط:
  `APISYRIA_BASE_URL`).
- **المصادقة:** ترويسة `X-Api-Key` حصراً (**الطريقة الموصى بها** من
  التوثيق) — المعامل `api_key` في الرابط **ممنوع** («يظهر المفتاح في
  السجلات وسجل المتصفح»). نقاط الربط وإدارة المفاتيح الفرعية ترفض
  `api_key` في الرابط أصلاً.
- **الغلاف العام:** `{"success": bool, ...}` — النجاح: 200 (أو 201 عند
  إنشاء محفظة USDT) مع `success:true`. الخطأ: `success:false` + رسالة في
  `error`؛ أخطاء الربط قد تحمل حقلي `code` و`fields` إضافيين (تُسجَّل
  ولا تعطّل التصنيف).
- **حد الربط:** الحسابات المرتبطة الفعالة هي الأقدم ربطاً حتى
  `max_linked_accounts` — والحسابات الزائدة تُرجع خطأ 403.
- **مفتاح واحد أساسي** لكل نقاط هذه الخطة (المفاتيح الفرعية SK- خارج
  النطاق — O-5).

### أسماء KV وإدارة الأسرار (D-19/D-20)

| السر | KV (الأولوية — Fernet) | env (احتياط) |
|---|---|---|
| مفتاح API | `payment_api_key_apisyria` | `APISYRIA_API_KEY` |
| PIN التحويلات | `payment_transfer_pin_apisyria` (Fernet حصراً — لا سقوط env) | — |

- المفتاح يُدخل من شاشة المفتاح الموحدة (لوحة الأدمن — probe حي قبل
  الحفظ) ويسقط توافقياً… (لا يسقط لشيء: مفاتيح TSA القديمة خاصة بمزوّد
  TSA حصراً — سقوط التوافق `payment_api_key_tsa→tsa_api_key` داخل مزوّد
  TSA فقط).
- **PIN لا يدخل أي سجل ولا رابط أبداً** (الخط الأحمر 5 — يُمرَّر حصرياً
  داخل جسم نداء الشحن، ويُطَبَّق على كل تسجيل `redact_sensitive`).

## 2) قواعد عامة ملزمة (§4.0)

1. **الترميز (D-18):** العمليات المالية POST بجسم
   `x-www-form-urlencoded` (`pin_code` في الجسم حصراً — «لا ترسل
   pin_code في الرابط» نصاً) · نداءات الربط POST بجسم JSON ·
   `resource` و`action` في الرابط دائماً «حتى في طلبات POST».
   الآلية الجاهزة: `services/payments/envelope.py` (`post_form`/
   `post_json`/`get`).
2. **أنواع القيم:** «تُعاد الأرقام والمبالغ والتواريخ كما يعيدها مزوّد
   الخدمة، وقد تكون نصًا أو رقمًا» (مثال موثق: `amount` في شام قد تكون
   `25000` أو `"25000"` أو `null`) — كل محلل يقبل النوعين عبر
   `Decimal(str(value))` (لا float أبداً — القاعدة الذهبية 7).
3. **النجاح:** 200/201 مع `success:true` حصراً.
4. **لا SDK خارجي** — httpx فقط بعرف `tsa_client.py` (الخط الأحمر 1).
5. **تعمية السجلات:** تمديد `utils/log_redaction.py` القائم (176 سطراً)
   لتعميم قيم `X-Api-Key` (الحارس ج-5 في الفحوص).

## 3) العقود الحرفية (المجمّدة)

### 3.1 فحص الحالة — probe (§1)

`GET ?resource=status` →
```json
{ "success": true, "message": "API is working.",
  "user": {"uid": "A123456", "name": "Demo Developer", "email": "developer@example.com"},
  "limits": {"max_linked_accounts": 10} }
```
**التطبيع:** → `ProviderStatus(ok=True, uid=user.uid,
display_name=user.name, max_linked_accounts=limits.max_linked_accounts)`.

### 3.2 الحسابات المرتبطة الفعّالة (§2)

`GET ?resource=accounts&action=list` →
```json
{ "success": true, "data": {
    "syriatel":   [ {"gsm": "0930000001", "cash_code": "123456"} ],
    "shamcash":   [ {"account_address": "a1b2c3d4e5f60718293a4b5c6d7e8f90"} ],
    "usdt-bep20": [ {"network": "bep20", "address": "0x1111...1111"} ],
    "usdt-trc20": [ {"network": "trc20", "address": "TJRabPrwbZy45sbavfcjinPJC18kjpRTv8"} ],
    "tron":       [ {"network": "trx",   "address": "TJRab...RTv8"} ],
    "mtn":        [ {"phone": "0940000001", "wallet_number": "8078000000000001"} ],
    "binance":    [ {"binance_uid": "12345678"} ] } }
```
**قواعد ملزمة:** (1) `cash_code` لحسابات سيريتيل **قد تكون `null`** —
تُعامل غائبة (R-8). (2) نستهلك حصراً: `syriatel` (gsm+cash_code — يغذي
زر «جلب من المزوّد» المقترح في شاشة الوجهات يوم التفعيل — D-17) ·
`shamcash` (account_address) · `usdt-bep20`/`usdt-trc20` (address لكل
شبكة). (3) `tron`/`mtn`/`binance` تُتجاهل الآن (O-5). (4) فوق حد
`max_linked_accounts` → 403.
**التطبيع:** → `[LinkedAccount(kind, network, address, cash_code)]`.

### 3.3 إيداع سيريتيل كاش — find_tx (§17)

`GET ?resource=syriatel&action=find_tx&tx=600000001&gsm=0930000001`
- `tx`: أرقام فقط، 3→30 خانة (إلزامي) · `gsm`: **رقم الموبايل أو كود
  الكاش** (إلزامي — D-17: القيمة المخزنة في `provider_gsm` تصلح كما هي).
- وُجدت:
```json
{ "success": true, "data": { "found": true,
  "transaction": {"transaction_no": "600000001", "date": "2026-05-01 11:20:00",
                  "from": "0930000002", "to": "0930000001", "amount": "25000"},
  "account": {"gsm": "0930000001", "cash_code": "123456"} } }
```
- لم تُوجد: `{"found": false, "transaction_no": "<القيمة المرسلة>",
  "account": {...}}` — كائن `account` يعود **في الحالتين**.
- **لا يوجد في الرد `status` ولا `history_type`** — البحث وارد حصراً؛
  يُطبَّع مباشرة بلا أي شرط ثلاثي (D-4).
**التطبيع:** found=true → `NormalizedIncomingTx(tx_id=transaction_no,
amount=Decimal(str(amount)), currency="SYP", datetime_text=date,
from_info=from)` · found=false → `None`.

### 3.4 إيداع شام كاش — find_tx (§29)

`GET ?resource=shamcash&action=find_tx&tx=700000001&account_address=a1b2...`
- `tx`: أرقام فقط، 3→30 خانة (إلزامي) · `account_address` (إلزامي).
- وُجدت:
```json
{ "success": true, "data": { "found": true,
  "transaction": {"tran_id": "700000001", "from_name": "Demo Customer", "to_name": "Demo Merchant",
                  "currency": "SYP", "amount": 25000, "datetime": "2026-05-01 10:15:00",
                  "account": "f0e1d2c3...", "note": "Order 1001"},
  "account": {"account_address": "a1b2c3d4..."} } }
```
- لم تُوجد: `{"found": false, "tran_id": "<المرسل>", "account": {...}}`.
- ⚠️ **تنبيه ملزم:** `amount` قد تكون `null` صراحة (موثق). القاعدة:
  `amount=null` → `amount=None` في NormalizedIncomingTx — **لا ائتمان
  آلي**؛ السبب `amount_null` يسجَّل في `last_reject_reason` ويظهر للزبون
  «لم يتم التحقق — راجع الدعم»، والصف يبقى PENDING لقرار أدمن (لا يُقيَّد
  مبلغ مجهول أبداً). (الحقل هنا `tran_id` لا `transaction_no` —
  المُطبِّع يوحّدهما إلى `tx_id`.)
- رصيد شام (§25 — `action=balance`): مصفوفة عملات كما هو قائم لدى TSA.

### 3.5 إيداع USDT — TRC20/BEP20 بنموذج TXID (§34 · §38)

`GET ?resource=usdt&action=find_tx&network=bep20&address=0x1111...&tx=0xabab...`
- `network`: `bep20` أو `trc20` (إلزامي) · `address`: المحفظة **المرتبطة**
  (إلزامي) · `tx` (إلزامي): 64 محرفاً Hex — البادئة `0x` اختيارية.
- رد (وُجد):
```json
{ "success": true, "data": {
  "network": "bep20", "token": "USDT", "address": "0x1111...",
  "transactions": [{"txid": "0xabab...", "from": "0x2222...", "to": "0x1111...",
                    "amount": "13.7", "token": "USDT", "network": "bep20",
                    "datetime": "2026-05-01 10:15:00"}],
  "count": 1, "range": null } }
```
- رد (لم تُوجد): `transactions: []`, `count: 0`.
- **دلالة القائمة:** «تبحث عن تحويلات USDT الواردة إلى محفظة مرتبطة داخل
  عملية واحدة، دون التقيد بالسجل الأخير» — كل العناصر المعادة تنتمي
  لنفس الـTXID. قاعدة المعالجة (المحرك): `count==0` → «لم تصل بعد» (لا
  صف يُنشأ) · عنصر واحد مطابق = قيد ذري (`external_tx_id =
  USDT-{NETWORK}:{txid}` — D-9) · **تعدد عناصر = غموض `ambiguous_txid`**
  → صف PENDING لقرار أدمن حصراً (لا ائتمان آلي ولا جمع تلقائي).
**التطبيع:** → `[NormalizedUsdtTx(txid, from_address, to_address,
amount=Decimal(str()), token, network, datetime_text)]`.

### 3.6 فئات شحن سيريتيل (§18)

`GET ?resource=syriatel&action=recharge_categories` →
```json
{ "success": true, "data": { "items": [ {"category": "1.92", "price": "2"},
                                          {"category": "2.88", "price": "3"},
                                          {"category": "3.84", "price": "4"} ] } }
```
**التطبيع:** → `[RechargeCategory(category, price=Decimal(str()))]` —
الكاش (24 ساعة) وهامش الربح في طبقة الشحن (PHASE_6) لا هنا.

### 3.7 شحن رصيد موبايل سيريتيل (§20) — POST form-urlencoded حصراً

الحقول في الجسم:
- `idempotency_key` (اختياري · UUID v4 — **أعد المفتاح نفسه عند تكرار
  الطلب** — D-11) · `gsm` (إلزامي: الحساب المصدر — رقم أو كود كاش) ·
  `target_gsm` (إلزامي: الرقم المشحون) · `category` (إلزامي من
  recharge_categories — يقبل الاسم البديل `recharge_amount`) · `pin_code`
  (إلزامي — D-20: من KV المشفرة داخل المزوّد).
- رد النجاح:
```json
{ "success": true, "data": {
  "source_account": {"gsm": "0930000001"}, "target_gsm": "0930000008",
  "selected_category": "1.92", "sent_amount": "2", "recharge_amount": "1.92",
  "fee_amount": "0", "tax": "0.08", "message": "تم الشحن بنجاح" } }
```
- **لا حقل `billcode` في هذا الرد إطلاقاً** — مرجع العملية الوحيد هو
  `idempotency_key` المُرسل من عندنا؛ دلالة النجاح = `success:true`
  حصراً (لا قاعدة bill_code هنا — D-4).
**التطبيع:** → `NormalizedRechargeResult(outcome=RECHARGE_COMPLETED,
ref=idempotency_key, recharge_amount, sent_amount, tax, fee=fee_amount)`;
فشل معلوم → `RECHARGE_FAILED_KNOWN` · مجهول → `RECHARGE_UNKNOWN`.

## 4) مصفوفة الأخطاء (§مرجع الأخطاء) → شجرة V18 الموحدة (D-12)

| HTTP | المعنى | الاستثناء في `services/payments/errors.py` | known_failure | سلوك الشحن |
|---|---|---|---|---|
| 400 | طلب غير صالح | `ProviderBadRequestError` | ✓ | FAILED + استرداد |
| 401 | مفتاح غير مرسل/خاطئ/منتهٍ | `ProviderAuthError` | ✓ | FAILED + استرداد |
| 403 | غير مسموح (حساب/مفتاح) | `ProviderForbiddenError` | ✓ | FAILED + استرداد |
| 404 | مورد/حساب غير موجود | `ProviderNotFoundError` | ✓ | FAILED + استرداد |
| 405 | طريقة غير مدعومة | `ProviderBadRequestError` | ✓ | FAILED + استرداد |
| 429 | طلبات كثيرة — `Retry-After` | `ProviderRateLimitedError(retry_after)` | ✓ | FAILED + استرداد (لا إعادة داخل النداء) |
| 500 | خطأ داخلي | `ProviderTransientError` | ✗ | PROCESSING + تنبيه أدمن (لا استرداد) |
| 502/503 | مزوّد خارجي/غير متاح | `ProviderTransientError` | ✗ | PROCESSING (لا استرداد) |
| مهلة/انقطاع | بلا رد مؤكد | `ProviderTransientError` / `ProviderUnknownStateError` | ✗ | PROCESSING (لا استرداد) |

- أخطاء الربط قد تحمل `code`/`fields` — تُسجَّل ولا تعطّل التصنيف.
- 429: احترام ترويسة `Retry-After` حرفياً (آلية `envelope.py` الجاهزة —
  D-16).

## 5) حدود المعدل (D-16 — تحفظ مُدار)

- التوثيق لا يوثق حدود المعدل لـ API SYRIA → **حد تحفظي إلزامي عند
  التنفيذ:** `find_tx` بحد أقصى **10 نداءات/دقيقة لكل حساب** (ثابت
  `FIND_TX_RATE_LIMIT_PER_MIN` في السقالة) ثم يُضبط من السلوك الفعلي.
- التطبيق داخل `providers/apisyria.py` يوم التنفيذ حصراً (لا نداءات حية
  قبل ذلك أصلاً — D-21) + احترام `Retry-After` (جاهز في envelope) +
  قاطع المزوّد القائم (`provider_health` المعمم من `tsa:upstream_fails`).

## 6) قائمة فحوص التنفيذ — ماذا يملأ الوكيل يوم التفعيل (D-21)

اليوم الذي يُفعَّل فيه API SYRIA **لا يُلمس فيه أي ملف خارج
`providers/apisyria.py` والاختبارات** (تعريف «الكود يقبل الاستبدال» —
O-7). خطوات الملء:

1. **إعادة التحقق من العقود** (§أعلى — R-9): مقارنة كل عقد §3 أعلاه
   بالتوثيق الساري؛ أي تغيير يُعكس في `tests/payments/fakes.py` أولاً ثم
   هنا (هذه الواصفة) ثم السقالة.
2. **ملء السقالة** `providers/apisyria.py` حرفياً من هذه المواصفة:
   - نداءات httpx عبر `envelope.post_form/post_json/get` حصراً (لا عميل
     مستقل — نفس عرف tsa_client في النقل والخطوط الحمراء).
   - ترويسة `X-Api-Key` حصراً (المفتاح من KV `payment_api_key_apisyria`
     بفك Fernet ثم env احتياطاً — نفس عرف `_resolve_local_api_key`).
   - `post_form` للعمليات المالية (§3.7) — pin_code في الجسم حصراً.
   - `post_json` لنداءات الربط (إن لزمت — ربط الحسابات يبقى خارج البوت).
   - خريطة أخطاء §4 عبر `envelope.check_status` (جاهزة) + الحد التحفظي
     §5 داخل المزوّد.
   - تمديد `utils/log_redaction.py` لتعميم قيم `X-Api-Key`.
   - كل قواعد التطبيع في §3 حرفياً (docstring كل دالة في السقالة = عقد
     مطابق — الملء يحترم النص الموجود).
3. **تحويل الحالة في السجل:** `KNOWN_UNIMPLEMENTED → IMPLEMENTED` بسطر
   واحد (`registry.register_provider("apisyria", ApisyriaProvider)` —
   أو حذف الاسم من المجموعة).
4. **الاختبارات:** حراس ج-1..ج-5 خضراء عبر العميل الحقيقي + البطارية
   كاملة خضراء + حراس انحدار TSA ما زالت خضراء (TSA لم يُمس).
5. **الضبط التشغيلي (من اللوحات القائمة — لا كود):** مفتاح API (شاشة
   المفتاح) · PIN (شاشة PIN — D-20) · الوجهات بزر «جلب من المزوّد»
   (D-17) · التأكد أن `payment_crypto_shadow=true` (D-8).
6. **التبديل والتحقق الحي:** PAYMENT_PROVIDER=apisyria (env أو لوحة
   الأدمن عبر شاشة التأكيد التحذيرية المبنية منذ V18) → probe + أرصدة →
   إيداع تجريبي (شام/سيريتيل) + شحن تجريبي بأصغر فئة + إيداع USDT تجريبي
   صغير على TRC20 — **الكل عبر وضع الظل أولاً** → مراقبة 24–48 ساعة.

التفصيل الكامل خطوة بخطوة في `docs/runbooks/apisyria-activation.md`.

## 7) ما لا يُبنى أبداً من API SYRIA (خارج نطاق حتى بعد التفعيل)

- MTN Cash (§44–§51): ربط/شحن/رصيد فقط — **لا إيداع تلقائي بMTN** (سجل
  MTN لا يعيد رقم عملية فريداً — O-5/ملحق ج).
- Binance Pay (§39–§43): قناة مستقبلية عبر `find_order` — نقطة امتداد
  معلنة في base.py (D-15).
- المفاتيح الفرعية SK- (§3–§9): نموذج SaaS مستقبلي — لا يُلمس.
- الربط البرمجي للحسابات داخل البوت (`syriatel&action=link` بـ gsm+
  password): يبقى من لوحة المزوّد الخارجية (سر المحفظة عبر API — خطر).
- كودات سيريتيل: كود العرض للزبون يبقى **كود التاجر من KV** دوماً
  (D-17/O-6) — لا رقم 09XXXXXXXX لزبون تحت أي مزوّد.
