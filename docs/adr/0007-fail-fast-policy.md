# ADR 0007: Fail-Fast / Fail-Closed / Fail-Open Policy

> ⚠️ **ملاحظة تاريخية**: الإشارات إلى خدمات البروكسي/ SMS في هذا
> ADR هي أمثلة تاريخية من فترة كانت فيها هذه الوحدات موجودة. تم
> إزالة هذه الخدمات نهائياً في أكتوبر 2026 (v2.0). يحفظ هذا الملف
> لأغراض تاريخية فقط.

## الحالة
مقبول — [TASK-5.4 / DOC 05]

## السياق
قسم البروكسيات يخلط بين ثلاث سياسات للتعامل مع الأخطاء عبر 50+ دالة:

- **fail-fast:** رفع exception فوراً (مثل `encrypt_value` القديم قبل PROXY-025)
- **fail-closed:** رفض العملية بصمت (مثل `IdempotencyGuard` عند Redis down)
- **fail-open:** متابعة العملية رغم الخطأ (مثل `monitor_proxycheap_balance` لو LOG_CHANNEL_ID=0)

هذا الخليط يُربك المطور الجديد ويُنتج سلوكاً غير متوقع. أمثلة محرجة حدثت فعلاً:

1. **PROXY-022 (تم إصلاحه):** `proxy_admin_main` كان يُسكّت خطأ `get_balance` ويعرض
   `$0.00` — مما يُوهم الأدمن بأن المزود مفلس بينما هو مجرد معطوب.
2. **PROXY-010 (تم إصلاحه):** `_serialize_additional_proxies` كان fail-open عند فشل
   التشفير — يُخزِّن بيانات اعتماد بنص صريح بدل الرفض.
3. **SMS-024 (تم إصلاحه):** `monitor_smspool_balance` كان يتجاهل فشل إرسال
   التنبيه للأدمن بصمت — لو فشل كل التنبيهات، الـ balance يبقى منخفضاً دون معرفة.

بدون توثيق رسمي للسياسة، كل PR جديد يخترع سياسته الخاصة، فينمو الكود في
اتجاهات متضاربة.

## القرار

نتبنى **ثلاث سياسات صريحة** حسب فئة العملية:

| الفئة | السياسة | السبب |
|-------|---------|-------|
| **الأمان** (تشفير، مفاتيح API، Idempotency) | **fail-closed** | رفض العملية عند الخطأ — لا نص صريح، لا مفاتيح غير مشفَّرة، لا شراء مزدوج |
| **المال** (شراء، خصم، استرداد، تمديد) | **fail-fast** | رفع exception فوراً + استرجاع تلقائي للرصيد — المستخدم لا يخسر أموالاً بسبب خطأ داخلي |
| **الإشعارات** (Telegram messages, log channel) | **fail-open** | log + continue — لا نوقف دورة cron كاملة بسبب فشل إرسال رسالة واحدة |

### التطبيق العملي

```python
# [POLICY:fail-closed] تشفير القيمة — يرفع RuntimeError عند الفشل.
async def encrypt_value(plaintext: str) -> str:
    """[POLICY:fail-closed] تشفير القيمة — يرفع RuntimeError عند الفشل."""
    if not _fernet:
        raise RuntimeError("Fernet not available — refusing to store plaintext")
    return _fernet.encrypt(plaintext.encode()).decode()


# [POLICY:fail-fast] execute_purchase — يرفع PurchaseResult.error عند الفشل.
async def execute_purchase(...) -> PurchaseResult:
    """[POLICY:fail-fast] يرفع PurchaseResult مع status=ERROR عند الفشل."""
    ...


# [POLICY:fail-open] notify_user — log + continue.
async def notify_user(bot, user_id, text):
    """[POLICY:fail-open] log + continue — لا يوقف العملية عند فشل الإرسال."""
    try:
        await bot.send_message(user_id, text)
    except Exception as e:
        logger.warning(f"notify_user {user_id} failed: {e}")
```

### خريطة التطبيق على دوال القسم

| الدالة | السياسة |
|--------|---------|
| `encrypt_value` | fail-closed |
| `decrypt_value` | fail-closed |
| `decrypt_value_or_default` | fail-closed (يُرجع default آمن، لا يُطلق exception) |
| `IdempotencyGuard.acquire` | fail-closed |
| `execute_purchase` | fail-fast |
| `_refund_and_cancel` | fail-fast (يُطلق exception عند الفشل، يُلتقط في caller) |
| `extend_period` | fail-fast |
| `process_auto_extend_proxies` | fail-open لكل item، fail-closed للاسترداد |
| `notify_user` | fail-open |
| `notify_expiring_proxies` | fail-open لكل user |
| `monitor_proxycheap_balance` | fail-open للتنبيه، fail-closed لقراءة الرصيد |
| `monitor_smspool_balance` | fail-open للتنبيه، fail-closed لقراءة الرصيد |
| `proxy_admin_main` (عرض الرصيد) | fail-closed لـ get_balance (PROXY-022) |
| `reconcile_orphan_pending_proxies` | fail-open لكل item |
| `_serialize_additional_proxies` | fail-closed (PROXY-010) |

## التبعات

### إيجابيات
- **وضوح للمطور الجديد:** تعليق `[POLICY:fail-closed]` يحسم أي سؤال "ماذا يحدث
  عند الخطأ؟"
- **مراجعة كود أسرع:** المُراجِع يرى السياسة المُتوقَّعة في تعليق واحد
- **اختبار أقل تكراراً:** كل سياسة لها pattern اختبار واحد
- **تتبُّع أفضل:** `grep "[POLICY:fail-" يُرجع كل المواضع المُوثَّقة

### سلبيات
- **مخاطر التطبيق الخاطئ:** لو وضعنا `[POLICY:fail-closed]` على دالة إشعار،
  نُعطِّل الدورة كاملة بسبب رسالة واحدة. المراجعة الدقيقة إلزامية.
- **ازدواجية بعض السلوك:** مثلاً `monitor_proxycheap_balance` fail-open للتنبيه
  وfail-closed لقراءة الرصيد — يحتاج تعليقين في الدالة نفسها.
- **ليست كل الدوال تنطبق عليها الفئات الثلاث:** بعض الدوال المساعدة (helpers)
  لها سلوك هجين — نُوثِّقها كاستثناء مع سبب.

### محاذير
- السياسة لا تُطبَّق بأداة تلقائية — هي عقد بين المطورين.
- أي دالة جديدة بدون تعليق `[POLICY:...]` تُرفض في code review.
- تغيير سياسة دالة موجودة يتطلب ADR جديد يُبرِّر التغيير.

## البدائل المُعتبرة

### بديل 1: سياسة واحدة عالمية (fail-fast في كل مكان)
- **ميزة:** بساطة — قاعدة واحدة.
- **عيب:** يُعطِّل دورة cron كاملة بسبب فشل إرسال إشعار واحد لمستخدم one.
  غير مقبول في نظام بـ 5000+ مستخدم.

### بديل 2: سياسة fail-closed في كل مكان
- **ميزة:** أقصى حماية للأمان.
- **عيب:** ينفجر في الإشعارات — أول خطأ في bot.send_message يوقف كل
  notify_expiring_proxies. غير عملي.

### بديل 3: type system مع Result/Either monad
- **ميزة:** أمان نوعي كامل، لا استثناءات أبداً.
- **عيب:** إعادة كتابة كاملة لكل الكود، منحنى تعلُّم عالٍ لفريق يعمل بـ Python
  إيدوماتيكي. غير متناسب مع الفائدة.

## المراجع
- [TASK-5.4 / DOC 05] التنظيف والديون التقنية
- [PROXY-010] `_serialize_additional_proxies` plaintext fallback (تم إصلاحه)
- [PROXY-022] `proxy_admin_main` balance display (تم إصلاحه)
- [PROXY-025] `encrypt_value` fail-closed (تم إصلاحه)
- [SMS-024] `monitor_smspool_balance` fallback alerting (تم إصلاحه)
