# Runbook: Redis Failure Recovery

## الأعراض
- في logs: `Redis connection refused` أو `Connection reset by peer`.
- IdempotencyGuard لا يعمل (الشراء المزدوج ممكن).
- Single-instance lock لا يعمل (احتمال split-brain).
- Caching معطَّل (response times أعلى).

## السبب الجذري
- Redis server معطّل (OOM, crash, deployment).
- شبكة: البوت لا يصل لـ Redis.
- Auth: كلمة سر خاطئة بعد تحديث.
- Connection pool exhausted (memory leak في client).

## التشخيص

### 1. تحقّق من Redis
```bash
redis-cli -h $REDIS_HOST -p $REDIS_PORT ping
# يجب أن يُرجع PONG
```

### 2. تحقّق من البوت
```bash
grep "redis" /var/log/bot/*.log | tail -20
grep "IdempotencyGuard" /var/log/bot/*.log | tail -20
```

### 3. تحقّق من connection pool
```bash
redis-cli info clients  # عدد العملاء
redis-cli info stats | grep -i mem  # memory usage
```

## الإصلاح

### سيناريو 1: Redis معطّل
1. أعد تشغيل Redis:
```bash
sudo systemctl restart redis
```
2. تحقّق من الـ data dump:
```bash
ls -la /var/lib/redis/dump.rdb
```
3. راجع logs Redis:
```bash
sudo journalctl -u redis --since "1 hour ago"
```

### سيناريو 2: Connection pool exhausted
1. اقتل connections معلقة:
```bash
redis-cli client list | grep -v "id=" | awk '{print $2}' | xargs -I{} redis-cli client kill {}
```
2. أعد تشغيل البوت (يُنظِّف pool البوت):
```bash
sudo systemctl restart telegram-bot
```

### سيناريو 3: Auth خاطئ
1. تحقّق من `.env`:
```bash
grep REDIS_PASSWORD .env
```
2. تحقّق من Redis config:
```bash
sudo grep requirepass /etc/redis/redis.conf
```
3. حدِّث `.env` إن لزم وأعد تشغيل البوت.

### سيناريو 4: IdempotencyGuard معطّل مؤقتاً
الكود الحالي fail-closed — يرفض العملية عند Redis down. لو احتجت fail-open
مؤقتاً (غير مُوصى به):
```python
# utils/idempotency.py
# غيِّر acquire() ليرجع True عند Redis down
# ⚠️ هذا يُعرِّض النظام للشراء المزدوج — استخدم فقط في طوارئ قصوى
```

## ما بعد الإصلاح
- تحقّق من metric `redis_connections_active` عاد لـ < 50.
- تحقّق من IdempotencyGuard يعمل:
```bash
grep "IdempotencyGuard acquired" /var/log/bot/*.log | tail -10
```
- راجع أي عمليات شراء فشلت خلال العطل — قد تحتاج استرداد يدوي.

## الـ Rollback (إن لزم)
لو الإصلاح سبب مشكلة (مثلاً restart Redis فقد الـ in-memory data):
- الـ data persistent في RDB file — تحقّق منه.
- AOF file (إن كان مفعَّلاً) قد يكون أحدث من RDB.

## المراجع
- DOC 01 TASK-1.8: Redis failure recovery
- ADR 0007: Fail-Fast Policy (fail-closed for security)
- `utils/idempotency.py`
