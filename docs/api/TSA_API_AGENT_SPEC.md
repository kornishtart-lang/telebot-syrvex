# TSA API — Agent Spec (tsa-api.com)

> **هوية هذه الوثيقة:** المرجع الحاكم الوحيد لسلوك TSA API داخل هذا المستودع
> (نفس عرف `docs/api/ALU_API_AGENT_SPEC.md` من PHASE_9). الخطة الحاكمة
> لبنية الدمج هي `PLAN_TSA_PAYMENTS v2.0` (PHASE_15→PHASE_18)؛ عند أي
> تعارض بين هذه المواصفة وحدس الوكيل: المواصفة تُلزم في سلوك TSA،
> والخطة تُلزم في كيفية الدمج، والتعارض يُوثَّق ويُرفع للمالك (OD-17).
>
> **ملاحظة توثيقية [PHASE_15 — 15-أ-1]:** هذه النسخة مطابقة للعقد كما
> وصل مع الخطة الملزمة v2.0 (التي وثّقت مطابقة حية مع `tsa-api.com/api/docs`
> بتاريخ 2026-12-02: هيدران منفصلان · الشرط الثلاثي لسيريتيل · حدود
> الطلبات · مصفوفة الأخطاء · white-label بمعاملاته). كل بند أدناه من
> الخطة حرفياً — أي انحراف مستقبلي عن الوثائق الحية يُوثَّق هنا ولا
> يُحسم ذاتياً.
>
> **[V14-LIVE-ENVELOPE — تعديل موثّق 2026-12-05]:** إعادة عرض حية للوثائق
> (tsa-api.com/api/docs) كشفت أن **كل** الردود تُغلَّف ``{success, data}``،
> وأن ``find_tx`` يعيد ``found`` و``transaction`` **داخل data** لا في جذر
> الرد (كما كانت هذه المواصفة تفترض والعميل يقرأ) — فكان كل تحقق إيداع
> يُقرأ «غير موجودة» وتسقط الرحلة 3 محاولات ثم تحويلاً يدوياً (بلاغ
> المالك الحرفي). البنود أدناه صُحّحت على الحي، والعميل
> (``services/tsa_client.py`` — V14-LIVE-ENVELOPE) يقرأ الغلاف الحي
> مع توافق الشكل المسطح القديم. تفاصيل الحقول الحية حرفياً في §3.3.

---

## 1) الهوية والمصادقة — هيدران ونظاما مصادقة منفصلان (D2)

| النظام | الهيدر | القاعدة | الاستخدام |
|---|---|---|---|
| المحافظ المحلية (شام كاش + سيريتيل كاش) | `X-Api-Key` | `https://tsa-api.com/api/v1` | status · accounts · find_tx · balance · resolve · transfer · mobile_recharge |
| بوابة الكريبتو (white-label) | `merchant_api_key` | `https://tsa-api.com` | `POST /v1/payment/white-label` + توقيع webhook |

- اسم الترويسة كما هو بالضبط: `merchant_api_key` — **ليس** `Authorization`
  ولا `X-Api-Key` (تأكيد حي). خطأ الخلط بين الهيدرين أشهر أخطاء الدمج.
- المفتاحان يُنشآن من صفحتين مختلفتين في لوحة TSA («إدارة API» و«API تاجر»)
  ولا علاقة لأحدهما بالآخر إطلاقاً.
- **لا مفاتيح في الروابط أبداً** (توصية TSA الأمنية الصريحة): المفاتيح
  هيدرات حصراً، وكل تسجيل يمر عبر `utils/log_redaction.redact_sensitive`.
- PIN التحويلات: يُدخل مرة واحدة من لوحة الأدمن (SUPER_ADMIN) ويُخزَّن
  Fernet (KV `tsa_transfer_pin_enc` — OD-18) ولا يدخل أي سجل ولا رابط
  أبداً؛ يُمرَّر حصرياً داخل جسم نداءات transfer/mobile_recharge.

## 2) التسعير والاشتراك

- تجربة مجانية 24 ساعة (حسابان) ثم خطة **Basic ‏$5/شهر** حتى **10 حسابات**
  مرتبطة (تأكيد حي من صفحة الأسئلة الشائعة).
- `403` = حساب موقوف أو اشتراك منتهٍ → يعامل كفشل مزوّد (يغذي تنبيه
  الاشتراك `tsaadm_subscription_alert` وليس القاطع فحسب — §17-R7).

## 3) المحافظ المحلية — الموارد

كل النداءات `GET` على `/api/v1` بمعاملات استعلام:
`?resource=<resource>&action=<action>&...`. النداءات المالية (`transfer` /
`transfer_cash` / `mobile_recharge`) هي `POST` بالعنوان في الاستعلام
والباقي في جسم JSON حرفياً (انظر §3.4).

### 3.1 `resource=status` — فحص الاتصال (probe المفاتيح)

`GET /api/v1?resource=status` → يعيد هوية الحساب + حدود الاشتراك
(`user` + `limits`) — يُستخدم كـ probe حي قبل حفظ أي مفتاح من لوحة
الأدمن.

### 3.2 `resource=accounts&action=list` — الحسابات المرتبطة

يعيد قائمة الحسابات المرتبطة (عنوان شام مرتبط؟ أي GSM سيريتيل؟) —
يُعرض في لوحة الأدمن.

### 3.3 `resource=shamcash|syriatel&action=find_tx` — التحقق المسبق من عملية واردة

#### شام كاش:
`GET ?resource=shamcash&action=find_tx&account_address=<عنوان المتجر>&tx=<رقم العملية>`

- يبحث **الوارد حصراً** (تأكيد حي) فيُقبل بشرطين فقط: `found is True` +
  العملة قابلة للتحويل (SYP/USD).
- **HTTP 200 رغم عدم الوجود** — يعيد `found: false` (لا خطأ 404 أبداً
  هنا؛ تأكيد حي).
- [V14-LIVE-ENVELOPE] الرد عند الوجود (الحرفي الحي — الغلاف `{success,
  data}` وصف العملية تحت `data.transaction`):
```json
{
  "success": true,
  "data": {
    "found": true,
    "transaction": {
      "tran_id": "288100001", "from_name": "Sender", "to_name": "Receiver",
      "currency": "SYP", "amount": 8500,
      "datetime": "2026-06-15 09:22:11",
      "account": "b7c2d1e0f9a84b5632109876fedcba98", "note": ""
    },
    "account": {"account_address": "a8f3e2b1c9d04f5678901234abcdef01"}
  }
}
```
- [V14-LIVE-ENVELOPE] رصيد شام الحي (`action=balance`) **مصفوفة عملات**
  (محفظة شام تحمل SYP+USD+EUR معاً):
```json
{"success": true, "data": {"account_address": "...", "balances": [
  {"currency": "USD", "balance": 0.05},
  {"currency": "SYP", "balance": 6880},
  {"currency": "EUR", "balance": 0}]}}
```

#### سيريتيل كاش (⚠️ CRITICAL — الشرط الثلاثي):
`GET ?resource=syriatel&action=find_tx&gsm=<رقم المتجر>&tx=<رقم العملية>`

- **يبحث الوارد والصادر معاً** — ثغرة الائتمان بعملية صادرة: توفير رقم
  عملية حوّلها المتجر صادراً (مثلاً سحب مستخدم سابق) كان سيُقيَّد
  إيداعاً! القاعدة الملزمة حرفياً (D12): `found is True` **و**
  `str(status) == "1"` **و** `history_type == "incoming"` — أي إخفاق
  شرط يُرفض بسببه الدقيق للأدمن:
  - `tsaadm_verify_rej_outgoing` — العملية صادرة (`history_type=outgoing`)
  - `tsaadm_verify_rej_status` — الحالة غير مكتملة (`status != "1"`)
- [V14-LIVE-ENVELOPE] الرد عند الوجود (الحرفي الحي — أسماء مختلفة عن شام:
  `transaction_no` · `date` · `from`، **وبلا حقل currency أصلاً** لأن
  سيريتيل كاش ل.س حصراً — العميل يطبق SYP افتراضاً):
```json
{
  "success": true,
  "data": {
    "found": true,
    "transaction": {
      "transaction_no": "600100002", "date": "2026-06-14 18:40:02",
      "from": "09440000002", "to": "09330000001",
      "amount": "5000", "fee": "0", "channel": "أقرب إليك",
      "status": "1", "history_type": "incoming"
    },
    "account": {"gsm": "09330000001"}
  }
}
```

#### أنواع المبالغ المختلطة (D18):
رصيد شام يعود **أرقاماً JSON** (مثل `0.05`) ورصيد سيريتيل يعود **نصاً**
(مثل `"482500"`) ومبالغ find_tx تعود نصوصاً — العميل يطبق
`Decimal(str(value))` عند كل قراءة مهما كان النوع الظاهري (لا float
مطلقاً — القاعدة الذهبية 7).

### 3.4 التحويلات الصادرة (PHASE_18)

| الدالة | النداء | الجسم (JSON) | الرد |
|---|---|---|---|
| `sham_transfer` | `POST ?resource=shamcash&action=transfer&account_address=<عنوان المرسل>` | `{to_address, amount: str, currency, note, pin}` — العنوان في query والباقي في الجسم حرفياً | `tran_id` · `amount` · `currency` · `to_address` |
| `syriatel_transfer_cash` | `POST ?resource=syriatel&action=transfer_cash` | `{gsm, to_gsm, amount: str, pin_code}` — to_gsm/amount/pin_code في الجسم حصراً | `tran_id` · `source_gsm` · `beneficiary_gsm` · `amount` · `fee` |
| `mobile_recharge` | `POST ?resource=syriatel&action=mobile_recharge` | `{gsm, to_gsm, amount: str, pin_code}` | **مظروف `success`** + `data: {recharge_amount, tax, fee_amount, (bill_code اختياري)}` — انظر التصحيح الميداني أدناه |
| `resolve_sham_recipient` | `GET ?resource=shamcash&action=resolve&account_address&to_address` | — (بلا جسم) | `address` · `name` · `account_number` |

- **`amount` في `mobile_recharge` هو المبلغ المخصوم كاملاً شاملاً الضريبة
  والعمولة** (عقد §3.3 «amount هو المبلغ المخصوم») — والرد يوثق
  `recharge_amount` الحقيقية + `tax` + `fee` (E13).
- **[الانحراف #V18.1-DEV-1 — مُصحَّح بدليل ميداني 2026-12-08]:** الصف
  أعلاه ادّعى سابقاً أن رد `mobile_recharge` يعيد `bill_code ·
  recharge_amount · tax · fee` — ادعاء انتُقل بالنسخ من سلوك
  `transfer_cash` ولم يُبرهن ميدانياً. **التجربة الحية للمالك على بوت
  منشور (أول تشغيل V18 — 2026-12-08) دحضته**: شحن نُفِّذ وتحقق منه
  المزوّد بينما الرد لم يحمل `bill_code` أصلاً، فصنَّفه البوت (بقاعدة
  M-1 القديمة) حالةً مجهولة وحوّله للمراجعة اليدوية. **الشكل الحاكم
  للرد الحي**: مظروف `{success: true|false, message?, data:
  {recharge_amount, tax, fee_amount, (bill_code اختياري)}}` — النجاح
  يُقرأ من مظروف `success:true` حصراً (قرار المالك F-O5 / استبدال A-1
  في خطة V18.1) · مظروف `success:false` مع HTTP 200 = فشل أعمال معلوم
  (رسالة المزوّد في `message`) · العمولة باسم `fee_amount` لا `fee`.
  المصدر الحاكم عند أي تعارض مستقبلي: الدليل الحي لا هذا التوثيق.
- صادر شام كاش يُفتح **24 ساعة بعد ربط الحساب** (لا يهم الإيداع — يهم
  السحب PHASE_18 فقط).
- `transfer` **غير تكافؤية** (لا مفتاح idempotency موثق): انقطاع الشبكة
  بعد إرسال الطلب وقبل الرد = حالة مجهولة — سياسة «لا retry أبداً على
  الكتابات غير التكافؤية» + تحقق يدوي عبر find_tx الصادر
  (الشرط المعكوس: `found` + `status=1` + `history_type=outgoing`) قبل
  أي إعادة (E5).
- PIN لا يدخل السجلات أبداً (خط أحمر 5 — فحص نصي دائم في البطارية).

### 3.5 حدود الطلبات (rate limits) — من الوثائق الحية حرفياً

| المورد | الحد |
|---|---|
| sham `balance` / `logs` / `outgoing_logs` | نداء واحد كل ≥30 ثانية (1/30ث) |
| syriatel `balance` | حدان في الدقيقة (2/د → ≥30ث بين النداءين) |
| `find_tx` / `resolve` | **بلا تبريد** حسب الوثائق |
| `transfer` / `mobile_recharge` | بلا تبريد موثق |

تجاوز الحد → `429` مع `retry_after` بالثواني في الرد (يُحترم حرفياً —
يُعرض للمستخدم/الأدمن ويعاد بعد الثواني).

## 4) بوابة الكريبتو — white-label

### 4.1 إنشاء عنوان إيداع مخصص

`POST https://tsa-api.com/v1/payment/white-label` بهيدر `merchant_api_key`
حصراً:

```json
{
  "amount": "10.00",
  "pay_currency": "USDT",
  "network": "BEP20",
  "order_id": "DEP-123",
  "lifetime": 60,
  "under_paid_coverage": 2
}
```

> **[V14-LIVE-ENVELOPE]:** اسم معامل العملة في الجسم **`pay_currency`**
> حرفياً (توثيق tsa-api.com/api/docs الحي — قائمة معاملاته: amount ·
> pay_currency · network · order_id · email · description · lifetime ·
> under_paid_coverage). الاسم `currency` ليس معاملاً موثقاً ويرجَّح أن
> يُرفض بـ400 «معاملات ناقصة» — كان العميل يرسله فيفشل إنشاء كل عنوان
> إيداع USDT. العميل الآن يرسل `pay_currency` (الوسيطة الداخلية تحتفظ
> باسم `currency` حفاظاً على العقد §11).

- `network`: الشبكات المدعومة هي `BEP20/ERC20/SOL/BTC/LTC/TRX/GRAM` —
  **USDT حصراً على الثلاث الأولى (BEP20/ERC20/SOL)**؛ **TRC20 غير موجودة
  إطلاقاً في TSA** (مؤكد حياً — شائعة خطيرة لدى المستخدمين السوريين
  تستوجب نص تحذير صريح `tsa_crypto_no_trc20`).
- `order_id`: حتى **100 محرف** ويُعاد **حرفياً** في كل إشعار webhook —
  مفتاح بحث ثانوي (الأساس `track_id`). الصيغة المرسلة من هذا المتجر:
  `DEP-{deposit_id}`.
- `lifetime`: مداه **15→2880 دقيقة** (افتراضي 60) — القيم خارج النطاق
  تُقص للحد الأقرب قبل الإرسال (D17).
- `under_paid_coverage`: مداه **0→60%** (الافتراضي إعداد المفتاح لدى
  TSA) — يُقص للنطاق قبل الإرسال (D17).
- الرد: `track_id` · عنوان الإيداع (`crypto_address` — 42 محرفاً هكس
  على الشبكات EVM) · `pay_amount` (**المبلغ الدقيق المطلوب من الرد لا من
  الطلب**) · زمن انتهاء الصلاحية.

### 4.2 إشعارات webhook

- المسار: يُضبط في لوحة TSA (رابط عام HTTPS خلف reverse proxy — OD-7:
  `pay.<نطاق>/webhook/tsa-crypto` → 8080).
- **التوقيع: HMAC-SHA512 على الجسم الخام بلا طابع زمني** — هيدر
  `HMAC` (اسم الترويسة كما هو بالضبط). يُقرأ الجسم الخام
  (`await request.read()`) ويُوقَّع **قبل أي json.loads** (خط أحمر 20).
- الحالات: `Paying` (رُصدت على الشبكة، بانتظار التأكيد) · `Paid` (مؤكدة
  كاملة) · `Underpaid` (ناقصة — قرار Manual_accept من لوحة TSA أو رفض)
  · `Manual_accept` (قُبلت يدوياً بعد نقص) · `Refunded` (مستردة).
- **بند CRITICAL (§4.3): عند Paid يُقيَّد `received_amount` (وليس
  `amount`)** — under_paid_coverage قد تجعل المستلم أقل من المطلوب،
  والقيد للفعلي حصراً.
- البحث: الأساس `track_id`؛ `order_id` (بصيغة `DEP-{id}` المرسلة عند
  الإنشاء) مفتاح ثانوي احتياطي إذا فشل track_id (D19).
- لا يوجد أي polling API موثق للكريبتو — التفعيل بلا webhook معرَّض
  للعموم = رفض إقلاع الميزة (fail-closed — D11).

## 5) مصفوفة الأخطاء (تأكيد حي)

| HTTP | المعنى | الاستثناء في `services/tsa_errors.py` |
|---|---|---|
| 400 | طلب غير صالح (دائم) | `TsaPermanentError` |
| 401 | مصادقة فاشلة (مفتاح خاطئ) | `TsaAuthError` |
| 403 | حساب موقوف / اشتراك منتهٍ | `TsaForbiddenError` (تنبيه اشتراك CRITICAL) |
| 404 | غير موجود (دائم) | `TsaNotFoundError` |
| 405 | فعل غير مسموح للمورد | `TsaPermanentError` |
| 429 | حد المعدل — يحمل `retry_after` | `TsaRateLimitedError(retry_after)` |
| 502/503 | مزود الدفع معطل (يغذي القاطع D10) | `TsaUpstreamError` |
| بقية ≥500/مهلة/شبكة | فشل عابر | `TsaTransientError` |

## 6) فرضيات المشغّل المرتبطة بهذه المواصفة (§3-ج من الخطة)

- حسابا استقبال مخصَّصان (شام + سيريتيل) لا يُستخدمان لغير المتجر —
  توصية TSA الصريحة في شروط الاستخدام.
- المفتاحان `tsa_api_key` / `tsa_merchant_api_key` يُخزَّنان Fernet في
  جدول settings (ADR-0010) ويُدارَان من لوحة الأدمن بـ probe حي قبل
  الحفظ؛ متغيرا env `TSA_API_KEY` / `TSA_MERCHANT_API_KEY` احتياط
  (الأولوية للمشفر في DB — قراءة طازجة عند كل استخدام تحترم التدوير
  الفوري).
- كل مبالغ TSA تعود نصوصاً أو أرقاماً حسب المورد (D18) → `Decimal(str(value))`
  حصراً، وكل قيد للمحفظة بالسنتات Integer.
