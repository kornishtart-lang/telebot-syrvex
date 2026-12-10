# Runbook: Split-Brain Detection

## الأعراض
- في logs: `[FENCING] Rejected stale write` متكرر.
- بوتان يعملان في نفس الوقت (غير مقصود).
- بيانات غير متسقة (بعض الـ updates تُرفض).
- `deadlock_monitor` يُطلق تنبيهات.

## السبب الجذري
- Single-instance lock انتهى (TTL) لكن البوت القديم ما زال يعمل.
- Redis كان معطّل، ثم عاد — أ acquire lock جديدة بينما القديم لم يُحرَّر.
- نسختان تعملان بسبب deployment بدون cleanup.

## التشخيص

### 1. تحقّق من الـ lock
```bash
redis-cli get "instance_lock:bot"
# يجب أن يُرجع معرّف النسخة الحالية
```

### 2. تحقّق من fencing_token
```bash
grep "fencing_token" /var/log/bot/*.log | tail -20
```
لو fencing_tokens متسلسلة من نسختين مختلفتين → split-brain.

### 3. تحقّق من العمليات
```bash
ps aux | grep "python.*main.py" | grep -v grep
# يجب أن يُرجع process واحد فقط
```

## الإصلاح

### سيناريو 1: نسختان تعملان على نفس الخادم
1. حدِّد النسخة الشرعية (الأحدث `started_at`):
```bash
ps -eo pid,lstart,cmd | grep "python.*main.py" | grep -v grep
```
2. اقتل النسخة الأقدم:
```bash
kill -TERM <older_pid>
```
3. تحقّق من الـ lock:
```bash
redis-cli get "instance_lock:bot"
```

### سيناريو 2: نسختان على خادمين مختلفين (deployment خاطئ)
1. حدِّد الخادم الذي يجب أن يعمل:
```bash
# على كل خادم
hostname
redis-cli get "instance_lock:bot"  # تحقّق من المالك
```
2. أوقف البوت على الخادم الزائد:
```bash
sudo systemctl stop telegram-bot
```
3. تحقّق من DNS/Load balancer يشير للخادم الصحيح فقط.

### سيناريو 3: Fencing token رفض عمليات مشروعة
هذا يعني أن النسخة الحالية acquireها قديم. أعد تشغيل البوت:
```bash
sudo systemctl restart telegram-bot
```

## ما بعد الإصلاح
- تحقّق من logs: لا `[FENCING] Rejected stale write` لمدة 10 دقائق.
- تحقّق من `deadlock_monitor` لا يُطلق تنبيهات.
- راجع أي طلبات رُفضت كتابتها — قد تحتاج إعادة إدخال يدوي.

## الـ Rollback (إن لزم)
لو الإصلاح سبب فقدان lock من النسخة الصحيحة:
1. تحقّق من أن النسخة الصحيحة هي الوحيدة العاملة.
2. أعد تشغيلها لتُعيد acquire الـ lock.

## المراجع
- DOC 02 TASK-2.6: Split-brain detection
- ADR 0011: Fencing Token
- `utils/lifecycle.py`, `utils/deadlock_monitor.py`
