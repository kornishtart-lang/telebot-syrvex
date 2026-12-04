# ADR 0013: Notification Priority Levels

> ⚠️ **ملاحظة تاريخية**: الإشارات إلى خدمات البروكسي/ SMS في هذا
> ADR هي أمثلة تاريخية من فترة كانت فيها هذه الوحدات موجودة. تم
> إزالة هذه الخدمات نهائياً في أكتوبر 2026 (v2.0). يحفظ هذا الملف
> لأغراض تاريخية فقط.

## الحالة
مقبول — [TASK-4.5 / DOC 04]

## السياق
المشكلة: كل الإشعارات لها نفس الأولوية. النتيجة:

1. **Spam للأدمن:** كل خطأ صغير يُنبِّه الأدمن → يبدأ الأدمن بتجاهل
   التنبيهات → تفوت التنبيهات الحرجة.
2. **تأخير الإشعارات الحرجة:** لو 100 إشعار في queue، الإشعار الحرج
   (استرداد فشل) ينتظر دوره.
3. **لا filterable:** لا توجد طريقة لعرض "الإشعارات الحرجة فقط" في logs.

## القرار

أضفنا **3 مستويات أولوية** للإشعارات:

| المستوى | متى يُستخدم | كيف يُعالَج |
|---------|-------------|-------------|
| `CRITICAL` | فشل مالي (استرداد فشل، فقدان أموال)، تسريب أمان، تعطل كامل | يُنبِّه الأدمن فوراً + log channel + retry 3x |
| `WARNING` | مشاكل قابلة للاسترداد (cron فشل، provider timeout) | يُنبِّه الأدمن بـ batch كل ساعة + log channel |
| `INFO` | إشعارات روتينية (تمديد ناجح، تفعيل بروكسي) | log فقط |

### التطبيق

```python
# services/notification_service.py
class NotificationPriority(Enum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"

async def notify_admins(bot, message, priority=NotificationPriority.WARNING):
    if priority == NotificationPriority.CRITICAL:
        # فوري + retry
        ...
    elif priority == NotificationPriority.WARNING:
        # batch كل ساعة
        ...
    else:  # INFO
        # log فقط
        ...
```

### استخدام

- `monitor_proxycheap_balance`: WARNING (رصيد منخفض)
- `_refund_and_cancel` فشل: CRITICAL
- `partial_activation`: WARNING (مستخدم حصل 1/N)
- `proxy_buy_activated`: INFO (log فقط)
- `auto_extend_failed`: CRITICAL
- `recover_stale_activation_in_progress`: WARNING

## التبعات

### إيجابيات
- **أدمن يرى المهم فقط:** CRITICALs فقط تُطلق تنبيهات فورية.
- **logs قابلة للفلترة:** `grep "priority=CRITICAL"` يُرجع المشاكل الحرجة فقط.
- **أداء أفضل:** INFO لا يُرسل للأدمن، يوفِّر API calls.

### سلبيات
- **تصنيف يدوي:** المطور يحدد الأولوية لكل notification. خطأ التصنيف = خطأ
  في المعالجة. مراجعة الكود إلزامية.
- **تأخير WARNINGs:** حتى ساعة قبل رؤية التنبيه. مقبول للمشاكل القابلة
  للاسترداد.

## البدائل المُعتبرة

### بديل 1: قائمة انتظار منفصلة لكل أولوية
- **ميزة:** ضمان أفضل للترتيب.
- **عيب:** تعقيد بنية تحتية. لا يستحق للمشروع الحالي.

### بديل 2: نفس الأولوية + filter في الـ admin UI
- **ميزة:** بساطة.
- **عيب:** الإشعارات تتأخر كلها، بلا أولوية فعلية.

## المراجع
- [TASK-4.5 / DOC 04] Notification priority
- `services/notification_service.py` — NotificationPriority enum
- `utils/observability.py` — Structured logging
