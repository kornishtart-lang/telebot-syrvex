# HOTFIX — V19.1: إزالة تسجيل راوترات الدفع المزدوج الذي أسقط الإقلاع

**التاريخ:** 2026-12-08
**الحالة:** إصلاح فوري لعطل إقلاع ظهر بعد إصدار V19 payment experience
**الأساس:** commit `0068a78` «Fix duplicate payment router registration» (فوق `7f0fba3`)

---

## ما الذي كان معطلاً؟

البوت كان ينهار قبل الوصول إلى `Start polling` فلا يعالج حتى `/start`:

```
File "/app/main.py", line 382, in main
    dp.include_router(admin_pay_queue_tabs_module.router)
RuntimeError: Router is already attached to <Router '0x733fbc009790'>
```

تكرر الأمر مرتين على التوالي: أولاً `payments_manual` (أصلحه `0068a78`)
ثم `admin_pay_queue_tabs` — وهذا الإصلاح يغلق الحلقة كاملة.

## السبب الجذري

عرف المشروع (V10-SPLIT / ADR-0003): عندما يتجاوز ملف 500 سطر يُفصل جزء
منه إلى ملف شقيق **يُعلَّق راوتره على راوتر الأب عند الاستيراد**:

| الابن | الأب (مواضع التوصيل) |
|---|---|
| `payments_code` / `payments_manual` / `payments_auto` | `handlers/payments.py` (سطور 407/413/414) |
| `admin_pay_queue_tabs` / `admin_pay_balances` / `admin_recharge` | `modules/admin/handlers/admin_pay_queues.py` (سطور 323/332/339) |
| `admin_pay_accounts` / `admin_pay_limits` / `admin_pay_provider` / `admin_pay_dest_sync` | `modules/admin/handlers/admin_pay_setup.py` (سطور 435/440/445/451) |
| `deposit_auto` (+`_intro`) / `deposit_crypto` / `wallet_history` / `deposit_manual` / `wallet_admin_deps` (+`wallet_admin_tx`) | `modules/wallet/handlers/wallet.py` (سطور 353–357) |

إصدار V19 أضاف **تسجيلاً مباشراً ثانياً** في `main.py` لراوترات معلّقة أصلاً
على آبائها — والراوتر في aiogram له **أب واحد مدى الحياة**، فأي إدراج ثانٍ
يرفع `RuntimeError` ويسقط الإقلاع بالكامل.

## الإصلاح

1. **`main.py`:** حذف التسجيل المباشر لـ `admin_pay_queue_tabs` (كان في
   السطر 382) — توصيله الصحيح موجود أصلاً في `admin_pay_queues.py:323`.
   تحديث تعليقي الموضعين (payments والطابور المبوّب) ليوثّقا قاعدة
   «لا تسجيل مباشر في main.py لراورت معلّقة على أب».
2. **`tests/tsa/test_v5_runtime_fixes.py`:** تصحيح تعليق مضلل كان يقول
   إن الطابور المبوّب «مسجل في main.py».
3. **`tests/core/test_router_wiring_guard.py` (جديد):** حارس من ثلاث طبقات
   يقرأ `main.py` من مصدره مباشرة (بلا نسخة يدوية تتقادم):
   - يعيد تشغيل تسلسل `dp.include_router` كاملاً بنفس الترتيب على
     Dispatcher جديد — أي تسجيل مزدوج يفشل برسالة تحدد `main.py:<سطر>`
     (تم التحقق عملياً: بإعادة إدخال السطر المعطوب يفشل الحارس بنفس
     رسالة الإنتاج).
   - يتحقق أن كل أبناء عرف الفصل ظاهرون في الشجرة (يمنع النقيض: راوتر
     يتيم تسقط أزراره في fallback).
   - يرفض نصياً أي تسجيل مباشر في `main.py` لراورت مجمّعة.

## التحقق

- الحارس الجديد: 3/3 نجاح؛ وبإعادة إدخال السطر المعطوب يفشل بالضبط عند
  `main.py:382` — أي أن هذا الخطأ لن يعود للإنتاج دون أن يُمسك في CI.
- حراس `main.py` النصيون القائمون + اختبارات TSA/SMM/SMS ولوحات الدفع:
  218 اختباراً كلها نجاح.
- المجموعة الكاملة: راجع تقرير التشغيل المرفق مع التسليم.

## قاعدة للمستقبل

> أي ملف شقيق جديد (فصل فوق 500 سطر): يُوصَّل راوتره عند راوتر أبيه فقط،
> ويُدرج في `AGGREGATED_CHILDREN` داخل `tests/core/test_router_wiring_guard.py`
> ليحميه الحارس من اليُتم — ولا يُلمس `main.py` إطلاقاً.
