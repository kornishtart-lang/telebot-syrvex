# ADR 0024: TSA Payment Gateway — الدفع التلقائي عبر TSA API (شام/سيريتيل/USDT)

## الحالة

مقبول — [PLAN_TSA_PAYMENTS v2.0 / PHASE_15 — 2026-12-02] (الخطة الملزمة
المرجع الحاكم؛ هذه ADR تجسّد قراراتها المعمارية D1→D20 كما هي).

> **طبيعة هذه الوثيقة:** قرار معماري موثق — سلوك TSA الفعلي مرجعه الحاكم
> `docs/api/TSA_API_AGENT_SPEC.md`؛ وكيفية الدمج مرجعها الخطة v2.0.
> عائلة أقفال advisory ‏`0x75Ax` هنا **تمدد** سجل ADR-0022 §5.

## السياق

رحلة الإيداع القائمة يدوية 100% (طريقة → مبلغ → صورة إيصال → اعتماد أدمن
من القناة). الخطة v2.0 (بعد تدقيق 360° فعلي للمستودع ومطابقة حية مع
`tsa-api.com/api/docs` بتاريخ 2026-12-02) تضيف الدفع التلقائي عبر TSA:
إيداع شام/سيريتيل برقم العملية (find_tx)، إيداع USDT كريبتو بعنوان
white-label صالح مؤقتاً + webhook، ثم (ADR-0025) السحب والتحويلات الصادرة
وشحن الرصيد الهاتفي. الفجوات المسجلة: G-1→G-19 (خطة §3-ب). الخطر الجوهري:
المال — كل قرار هنا يخدم «fail-closed للمال، كل شك → يدوي».

## القرار

1. **D1 — عميل TSA خدمة مستقلة** `services/tsa_client.py` +
   `services/tsa_errors.py`: TSA مزوّد **دفع** لا مزوّد طلبات SMM — لا
   دخول لعقد `services/providers/` المجمد (ADR-0022/0023): لا تسجيل في
   `PROVIDERS` ولا في `_PROVIDER_FACTORIES` ولا وراثة `BaseProvider`.
2. **D2 — هيدران ونظاما مصادقة منفصلان داخلياً:** `X-Api-Key` على
   `https://tsa-api.com/api/v1` للمحافظ المحلية، و`merchant_api_key` على
   `https://tsa-api.com` للكريبتو (خطأ الخلط أشهر أخطاء الدمج — تأكيد حي).
3. **D3 — `PaymentMethod.code`** عمود جديد قابل للقراءة آلياً:
   `sham_cash`/`syriatel_cash`/`usdt`/NULL — بلا كود = طريقة يدوية كما هي
   (فهرس UNIQUE جزئي حيث NOT NULL؛ NULL يحفظ التوافق الخلفي R13).
4. **D4 — `PendingDeposit` يمتد بـ** `provider` (افتراضي `'manual'`) ·
   `external_tx_id` (**فهرس UNIQUE جزئي** `WHERE external_tx_id IS NOT
   NULL`) · `currency` · `raw_amount_text` · `fx_rate_used` · `track_id`
   (فهرس عادي — يُرشَّح عليه في webhook) · `crypto_address` (انحراف موثق عن
   المواصفة: لإعادة عرض العنوان للمستخدم ضمن مدة الصلاحية دون نداء جديد) ·
   `expires_at`.
5. **D5 — مصدر وحيد لسعر SYP/USD:** إعداد KV القائم `dollar_rate` (المخزَّن
   ×100) — **لا** يُضاف `TSA_SYP_PER_USD` المقترح في المواصفة §5.1 (منع
   مصدرَي سعر متنافسين).
6. **D6 — صف `PendingDeposit` بـ provider=tsa_* يُنشأ PENDING عند تقديم
   المستخدم tx_id** (قبل نداء API) لا عند الائتمان فقط — صف واحد نشط لكل
   مستخدم/مزوّد يُعاد استخدامه ويُحدَّث حتى يكتمل (لا عمليات مخفية عن
   الأدمن؛ reconcile يجد عملاً؛ fallback المسار اليدوي طبيعي).
7. **D7 — الائتمان التلقائي عبر `complete_auto_verified_deposit(...)` بنفس
   عقد `process_deposit_approval` الذري وبترتيب القفل نفسه حرفياً (C-2):**
   صف الإيداع أولاً (`with_for_update` + إعادة فحص PENDING داخل المعاملة)
   ثم `User` عبر `update_balance` بنفس الجلسة + `AuditLog` → commit، مع
   `admin_id=None` و`audit action="TSA_AUTO_VERIFIED"` — يلغي deadlock
   AB-BA بين مسارَي الإيداع اليدوي والتلقائي على نفس الصف. `IntegrityError`
   على الفهرس الفريد الجزئي → rollback → DUP («خسر السباق — سليم»).
8. **D8 — لا قيم enum جديدة:** `DepositStatus` يبقى
   (PENDING/COMPLETED/REJECTED) — انتهاء صلاحية الكريبتو = `REJECTED`
   بسبب مخصص؛ `FinancialLogType` يبقى (الإيداع التلقائي = `DEPOSIT_APPROVED`؛
   السحب = `WITHDRAWAL` الموجود؛ استرداد السحب = `ADJUSTMENT` الموجود).
9. **D9 — وضع الظل** `tsa_shadow_mode` (افتراضي `true` عند أول تفعيل):
   التحقق التلقائي يعمل ويرسل نتائجه للأدمن مع أزرار الاعتماد القائمة —
   بلا قيد آلي (يبني ثقة المشغّل ويكشف EUR وفروقات المبالغ قبل أذى حقيقي).
10. **D10 — قاطع دائرة:** 5 أعطال 502/503 متتالية (عدّاد Redis
    `tsa:upstream_fails` TTL ساعة) → `tsa_auto_paused=true` + تنبيه
    CRITICAL + `AuditLog(TSA_CIRCUIT_OPEN)` → كل الإيداعات التلقائية تتحول
    يدوية فوراً حتى استئناف الأدمن (`tsaadm:resume` +
    `AuditLog(TSA_CIRCUIT_RESUMED)`).
11. **D11 — الكريبتو يتطلب webhook عاماً:** `TSA_CRYPTO_ENABLED` (env) **و**
    KV `tsa_crypto_enabled` **و** مسار `POST /webhook/tsa-crypto` معرَّض
    للعموم — لا polling API موثق، فالتفعيل بلا webhook = رفض إقلاع الميزة
    (fail-closed) مع تحذير صاخب.
12. **D12 — الشرط الثلاثي لسيريتيل حرفياً:** `found is True` **و**
    `str(status)=="1"` **و** `history_type=="incoming"` (find_tx سيريتيل
    يبحث الوارد والصادر معاً — ثغرة الائتمان بعملية صادرة)؛ أي إخفاق شرط
    يُسجَّل بسببه الدقيق للأدمن. شام يبحث الوارد حصراً (تأكيد حي) فيُقبل
    بشرطين فقط (found + العملة قابلة للتحويل).
13. **D13 — تحويل العملة عند الائتمان (الصيغة المصححة C-3):**
    `syp_per_usd = Decimal(get_dollar_rate())/100` ثم SYP →
    `usd_cents = (amount_syp*100/syp_per_usd)` بـ ROUND_HALF_UP (8500 SYP
    بسعر 12500 → 68 سنتاً بالضبط) · USD → مباشرة ×100 · EUR → توجيه يدوي
    آلي بلا تحويل (بلا سعر صرف موثق).
14. **D14 — المبلغ المُقيَّد هو الفعلي من API حصراً** (never الادعاء) +
    نافذة حداثة `tsa_tx_recency_hours` (افتراضي 24) + سقف ائتمان فوري
    `tsa_max_auto_cents` (افتراضي 10000 = $100 — فوقه: طابور أدمن
    «مُتحقَّق مسبقاً»).
15. **D15 — عائلة أقفال advisory محجوزة `0x75Ax`** (تُمدد سجل ADR-0022 §5؛
    75A = «TSA» بأسلوب leet العائلي نفسه المتبع في 0xA1=ALU و0x0DBA):
    `TSA_RECONCILE_LOCK_KEY=0x75A1` · `TSA_CRYPTO_EXPIRE_LOCK_KEY=0x75A2` ·
    `TSA_HEALTH_LOCK_KEY=0x75A3` · `TSA_BALANCE_LOCK_KEY=0x75A4` ·
    `TSA_WEBHOOK_HEARTBEAT_LOCK_KEY=0x75A5` · PHASE_18:
    `TSA_PAYOUT_PROCESS_LOCK_KEY=0x75A6` · `TSA_PAYOUT_STALE_LOCK_KEY=0x75A7`.
    تُنسخ في `scheduler/tsa_jobs.py` كثوابت موثقة، ويشاركها زر `tsaadm:retry`
    (مفتاح reconcile نفسه) و`payout_jobs.py` (0x75A6/0x75A7).
16. **D16 — علاقة الطوارئ:** مداخل الرحلات الجديدة (deposit_auto/crypto/سحب)
    تفحص `is_emergency_stop()` وتحجب البدء (كالمسار القائم `wallet.py:77`)؛
    **معالجات التسوية تستمر** (webhook · reconcile · معالج طابور السحب) —
    الأموال وصلت فعلاً وقضاؤها حق، وحجبها يخلق ديون غير مرئية.
17. **D17 — قيود القيم من الوثائق الحية:** `tsa_crypto_lifetime_minutes`
    يُقص في 15→2880 (افتراضي 60) و`tsa_crypto_underpaid_coverage` في 0→60
    (افتراضي 2) عند القراءة — قيم خارج النطاق تُقص للحد الأقرب مع سجل
    تحذيري (لا رفض للمستخدم).
18. **D18 — الأنواع المختلطة من TSA:** رصيد شام أرقام JSON (0.05) ورصيد
    سيريتيل نصاً ("482500") ومبالغ find_tx نصوصاً — العميل يطبق
    `Decimal(str(value))` عند كل قراءة مهما كان النوع الظاهري.
19. **D19 — مفاتيح بحث الـ webhook:** الأساس `track_id` (فهرس
    `idx_pending_deposits_track_id`)؛ `order_id` (بصيغة `DEP-{id}` المرسلة
    عند الإنشاء — تُعاد حرفياً في كل إشعار حسب الوثائق الحية، ≤100 محرف)
    مفتاح ثانوي احتياطي فقط إذا فشل track_id.
20. **D20 — إقفال أزرار الحسم القائمة على الرسائل النصية:** رسائل القناة
    للمسار التلقائي (fallback/الظل/طابور التحقق) رسائل **نصية** لا صور —
    أزرار `get_deposit_verification_keyboard` تعمل عليها (مسارات
    `edit_caption` القائمة ملفوفة بـ try/except مكبوت أصلاً — فلا كسر)؛
    و`admin_message_id` يُحدَّث بمعرف الرسالة النصية — صفر تعلم جديد للأدمن.

### خريطة حالة الإيداع التلقائي المحلي (شام/سيريتيل) — من الخطة §5-ب

```
[زر طريقة code=sham_cash/syriatel_cash] (deposit_step2 الموجَّه — بلا كود: يدوي)
  → فحص الطوارئ → شاشة التعليمات (العنوان/GSM بـ <code>{esc}</code> + السعر
    من get_dollar_rate()/100) → المبلغ (نفس تحققات deposit_step3 القائمة
    حرفياً: علمي/NaN/Inf/quantize/min_deposit/MAX_DEPOSIT_USD=10000)
  → إنشاء/تحديث صف PENDING (provider=tsa_sham|tsa_syriatel، external_tx_id=NULL،
    currency=USD الادعاء، raw_amount_text=الادعاء)
  → رقم العملية (FSM waiting_for_tx_id: 4..64 محرفاً + ^[A-Za-z0-9]+$)
    (خارج أي معاملة DB — CORE-020)
    ├── pre-flight: external_tx_id مكتمل سابقاً → DUP (نهاية)
    ├── حارس محاولات check_rate_limit("tsa_find:{uid}", 6, 3600) → مجاوز → انتظار
    → TSA find_tx (خارج أي جلسة):
        ├── 429 → «أعد بعد {retry_after}ث» (يبقى PENDING → reconcile يُعيد)
        ├── 502/503 → عدّاد القاطع++ → تحويل يدوي (زر صورة الإيصال يحول لحالة
        │     waiting_for_proof القائمة على نفس الصف + رسالة قناة نصية بأزرار
        │     الاعتماد القائمة)؛ عند 5 → القاطع (كل جديد يدخل يدوياً من التوجيه)
        ├── found=false → «لم نعثر» (محاولة {n} من 3؛ الثالثة → يدوي نهائي + تلميح صورة)
        ├── سيريتيل: أخفق الشرط الثلاثي → سبب إداري دقيق → رفض
        └── ✅ متحقق: قِدَم > recency → طابور «مُتحقَّق قديم» · EUR → طابور يدوي ·
              فعلي > سقف → طابور «مُتحقَّق مسبقاً» (زر approve_fixed_ask القائم) ·
              الظل → رسالة قناة verify_ok + بانر الظل + أزرار القائمة (بلا قيد)
              → وإلا القيد الذري D7 (ترتيب المسار القائم حرفياً) → IntegrityError → DUP
  → بعد الـ commit حصراً: إشعار المستخدم (بالفرق mismatch إن وجد) +
    notify_balance_change + رسالة LOG_CHANNEL (verify_ok) +
    distribute_commission_on_deposit (idempotent بـ deposit_id — نفس نداء المسار اليدوي)
```

### خريطة حالة إيداع USDT كريبتو — من الخطة §5-ج

```
[زر طريقة code=usdt] → الطوارئ → اختيار الشبكة (tsa_net: — BEP20/ERC20/SOL
  حسب OD-6؛ لا TRC20 — غير موجودة في TSA أصلاً + سطر تحذير) → المبلغ
  (نفس تحققات القائمة) → صف PENDING (provider=tsa_crypto, currency=USDT) → commit
  → create_white_label خارج الجلسة (amount=Decimal(cents)/100 "USDT", network,
    order_id=f"DEP-{id}", lifetime=clamp(15..2880), under_paid_coverage=clamp(0..60))
    ├── فشل → tsa_crypto_create_failed + الصف يبقى PENDING بمرجع NULL (إعادة/إلغاء)
    └── نجاح → UPDATE الصف (track_id + crypto_address + expires_at + raw_amount_text=pay_amount)
      → بطاقة العرض (العنوان <code>{esc}</code> + المبلغ الدقيق من الرد + الشبكة + الصلاحية)
  → Webhook POST /webhook/tsa-crypto (HMAC-SHA512 على الجسم الخام — هيدر HMAC بلا طابع زمني):
      الجسم الخام يُقرأ ويُوقَّع قبل أي json.loads · توقيع خاطئ → 401 (بلا تسريب)
      · جسم غير JSON بتوقيع صالح → 200 "ok" بهدوء · track_id مجهول → fallback
      order_id (DEP-{id}) → مجهول كلياً → 200 "ok" فوراً · صف بحالة نهائية سابقاً
      → 200 "ok" فوراً (idempotent) · Paying → إبقاء PENDING + إشعار «رُصدت الدفعة»
      · Paid → قيد received_amount (وليس amount — under_paid_coverage!) بنفس عقد D7
      (external_tx_id=track_id) · Manual_accept → قيد received_amount · Underpaid
      → لا قيد + تنبيه CRITICAL + إبقاء PENDING (قرار يدوي من لوحة TSA أو رفض)
      · Refunded → REJECTED(سبب=tsa_crypto_refunded) + إشعار
  → مهمة tsa_crypto_expire (كل 60ث، advisory 0x75A2): PENDING كريبتو expires_at
    أقدم من now()-5د → REJECTED(سبب tsa_crypto_expired) + إشعار المستخدم
  → webhook متأخر بعد REJECTED(منتهي) → لا قيد آلي + تنبيه أدمن «دفعة متأخرة»
    (F-15 — ممنوع القيد الصامت: قرار يدوي موثق)
```

## العواقب

- **إيجابية:** ائتمان فوري بلا انتظار أدمن · حماية رياضية من الائتمان
  المزدوج (فهرس فريد جزئي + إعادة فحص PENDING) · كل فشل له مخرج يدوي
  (مصفوفة F-1→F-19) · وضع الظل يبني الثقة قبل أول قيد آلي · تراجع كامل
  بإطفاء علم واحد.
- **سلبية مقبولة:** تعقيد تشغيلي أعلى (webhook عام + قاطع + طوابير أدمن
  جديدة) · ترحيل 0014/0015 يمس جداول مالية (يُحرس بفحوص وفاء ORM↔SQL
  + up/down قابلين للعكس) · الاعتماد على توافر TSA (يعالجه القاطع
  والتحويل اليدوي الشامل).
- **دين موثق (لا يُصلح في نطاق الخطة):** نصوص عربية مضمّنة قائمة في
  `wallet.py:367/:534-536` و`handlers/payments.py:206/212/244` تُنقل حرفياً
  بلا تغيير سلوك (R-18/G-17)؛ إصلاح واحد مقصود ضمن الخطة: محرر طرق الدفع
  يمرر `current.description_en` بدل None (G-18 — يكف عن مسح الوصف الإنجليزي).

## المراجع

- `PLAN_TSA_PAYMENTS_v2.md` (الوثيقة الملزمة — §5 القرارات D1→D20 حرفياً)
- `docs/api/TSA_API_AGENT_SPEC.md` — المرجع الحاكم لسلوك TSA
- ADR-0004 (ترتيب الأقفال — أداة كشف فقط) · ADR-0007 (سياسة fail) ·
  ADR-0010 (Fernet متعدد المفاتيح) · ADR-0013 (أولويات التنبيه) ·
  ADR-0014 (الترحيلات المُرقّاة) · ADR-0022 (النطاقات + سجل advisory §5) ·
  ADR-0023 (عقد المزودين — TSA خارجه)
- ADR-0025 (السحب/التحويلات الصادرة — PHASE_18)
