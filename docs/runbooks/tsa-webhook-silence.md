# Runbook: TSA Webhook Silence — صمت إشعارات الكريبتو [OPERATOR]

> [PLAN_TSA v2.0 / PHASE_16 — 16-8 · F-16/R-8 · OD-7] · audience: المشغّل ·
> زمن تقديري: 10 دقائق · يُقرأ عند: WARNING «صمت webhook الكريبتو» من مهمة
> tsa_webhook_heartbeat (كل 15د).

## ما معنى الصمت؟

توجد إيداعات كريبتو PENDING عمرها >30 دقيقة ولم يصل أي إشعار webhook منذ
ساعة+ (KV `tsa_last_webhook_at`). لا يوجد polling API موثق للكريبتو (D11)
فالـwebhook هو الحسم — الصمت يعني أن الدفعات قد تكون وصلت دون قيد.

## الفحص خطوة بخطوة

1. **المسار معرَّض أصلاً؟** من السيرفر:
   `curl -s -o /dev/null -w "%{http_code}" -X POST https://pay.<نطاقك>/webhook/tsa-crypto`
   — 401 = المسار حي (توقيع خاطئ متوقع بدون HMAC) ✓ · 404 = المسار غير
   مسجل: راجع أن `TSA_CRYPTO_ENABLED=true` + KV `tsa_crypto_enabled=true` +
   مفتاح merchant محفوظ (D11) ثم أعد تشغيل البوت.
2. **الـreverse proxy:** `https://pay.<نطاقك>` يوجّه إلى 8080 عبر TLS، و
   `HEALTH_HOST` مضبوط (VULN-6.13: لا يكشف /metrics — الربط الافتراضي
   127.0.0.1 عبر proxy فقط).
3. **رابط الـwebhook في لوحة TSA:** مطابق حرفياً
   `https://pay.<نطاقك>/webhook/tsa-crypto` (OD-7).
4. **مفتاح merchant:** أدمن → 💳 الدفع التلقائي → 🔑 مفاتيح TSA → probe
   المفتاح (401 = مفتاح خاطئ → تدوير فوري من لوحة TSA ثم إعادة الحفظ).
5. **السجلات:** `journalctl -u telegram-bot | grep TSA-WEBHOOK` — أحداث
   مرفوضة (توقيع) تعني مفتاحاً/إعداداً مختلفاً عن المرسل.

## الإدارة اليدوية أثناء الصمت (R-8)

الدفعات العالقة تُدار يدوياً من لوحة TSA (القبول/الرفض)، وأثرها عند عودة
الـwebhook: أحداث Paying/Paid تُعالج idempotent (صف نهائي = 200 "ok" بلا
قيد ثانٍ) والمتأخرة بعد انتهاء الصلاحية تطلق تنبيه late_alert لقرار يدوي
موثق (F-15 — ممنوع القيد الصامت).
