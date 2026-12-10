# 🚀 دليل نشر البوت على VPS عبر Docker

> **[V4 Phase G] الطريقة المعتمدة للنشر الآن هي السكربت الآلي**
> `ops/provision/new_deployment.sh` — ينفِّذ ما قبل الفحص، يثبِّت Docker بإصدار مثبَّت،
> ينشئ مستخدم `deploy` + sudoers مقيَّد، يولِّد كل الأسرار جديدة على الخادم (بما فيها
> مفتاح GPG للنسخ الاحتياطي)، يكتب `.env` بصلاحيات 600، ويشغِّل البنية التحتية.
> الدليل الكامل خطوة بخطوة في `bringup/OPERATOR_RUNBOOK.md`.
> هذا الملف يبقى **مرجعاً يدوياً** (الشرح والتفسير) — لا تتبعه لنشر عبر السكربت.
>
> دليل كامل خطوة بخطوة لنشر بوت Telegram على خادم VPS باستخدام WinSCP + Docker Compose.
> البوت **جاهز للنشر** — كل ملفات Docker (`Dockerfile`, `docker-compose.yml`, `monitoring/prometheus.yml`) موجودة ومُهيَّأة.

### 🧭 مسار النشر الموحد (init → provision → up → doctor) — [phase-3.T3.1-C]

الترتيب الصحيح الكامل على سيرفر نظيف (كما في `PHASE_3_PILOT.md` T3.3 —
الأمر نفسه في `bringup/OPERATOR_RUNBOOK.md`):

```bash
# 1) المقابلة والتحقق الحي وكتابة .env (قيم النشر التجريبي):
bash bootstrap.sh init
# 2) التجهيز الكامل من الحزمة (احترام .env الذي كتبه init — لا دوس لأسراره):
sudo bash ops/provision/new_deployment.sh \
  --deployment-id pilot-01 --customer-label "نشر تجريبي" \
  --release-zip ~/release_v4.0.0.zip   # أعلام --cloud-* تلزم فقط عند النشر بلا bootstrap
# 3) التحقق الحي النهائي:
bash bootstrap.sh doctor              # 12 بندًا — كله أخضر
```

- `bootstrap.sh init` يتحقق حيًا من التوكن/القنوات قبل أي تثبيت ويكتب `.env`
  (يحترم الملف القائم — لا يدوس قيمًا موجودة).
- [phase-1.T1.2] `new_deployment.sh` **يحترم `.env` الذي كتبه init**: إن وجده
  (في دليل الهدف أو في شجرة الإعداد التي يعمل منها) استخدمه كما هو — لا يُستبدل
  ولا يُعاد توليد أي سر فيه إطلاقًا (يفحصه فقط: الصلاحية 600 والأسرار الحرجة غير
  فارغة)، وإن غاب `.env` تمامًا رندره جديدًا من `.env.example` بتوكن placeholder
  (نشر بلا bootstrap).
- [phase-1.T1.2] البنية التحتية كاملة (`db2`, `redis2`, `backup`, المراقبة)
  تُرفع مع **البوت نفسه إن كان توكن `.env` حقيقيًا** (من init) — 8 خدمات من
  أول أمر up؛ وإن كان التوكن placeholder (نشر بلا bootstrap) يبقى البوت معلقًا
  حتى تضعه (RUNBOOK Step 4).
- `bootstrap.sh doctor` هو دليل الإثبات الحي: نسخة أولى من التجهيز + دريل
  استعادة + بند الخزينة — كلها قبل أي بيع.
- ترقية PostgreSQL الثانوية (مثل 15.4 → 15.19): §7.7 أدناه.
- سياسة الخزينة (backup keys / GPG): §7.4 + `docs/runbooks/backup-gpg-keys.md`
  (بما فيها قسم **key escrow** الجديد — النصف الخاص محميًا خارج السيرفر:
  [PHASE_2 / P2.4] خطوة `[escrow]` في التجهيز تصدّره إلى
  `/root/key-escrow/` + خزينة السيرفر المركزي، والعَبارة تُطبع مرة واحدة
  على بطاقة النشر — راجع القسم «Key escrow» في الـrunbook).

---

## 📋 ما ستحتاجه قبل البدء

| العنصر | الوصف | من أين تحصل عليه |
|---|---|---|
| **BOT_TOKEN** | توكن البوت من BotFather | [@BotFather](https://t.me/BotFather) → `/newbot` |
| **ADMIN_IDS** | معرّفك الرقمي في تيليجرام | [@userinfobot](https://t.me/userinfobot) |
| **LOG_CHANNEL_ID** | معرّف قناة السجلات (يبدأ بـ `-100...`) | أنشئ قناة، أضف البوت admin، أرسل رسالة، استخرج ID |
| **ADMIN_REPORT_CHANNEL_ID** | معرّف قناة التقارير | نفس الطريقة (يمكن استخدام نفس القناة) |
| **ENCRYPTION_KEY** | مفتاح Fernet لتشفير PII | يُولَّد بأمر python واحد (سنذكره) |
| **GRAFANA_PASSWORD** | كلمة مرور لوحة Grafana | اختر أي كلمة مرور قوية |

### ⚠️ خطوتان إضافيتان في BotFather لميزة الأرقام المؤقتة (SMS)

ميزة «📱 أرقام المؤقتة» تعتمد على البحث inline واختيار النتيجة، وكلاهما
يحتاج تفعيلاً يدوياً في BotFather بعد إنشاء التوكن — **بدونهما يظهر البحث
لكن اختيار الخدمة لا يفعل شيئاً** (العَرَض الذي واجهه المشغّل):

1. **تفعيل وضع Inline:** @BotFather → `/setinline` → اختر بوتك → أرسل
   نص placeholder قصيراً (مثل `بحث...`).
2. **تفعيل Inline Feedback بـ 100%:** @BotFather → `/setinlinefeedback`
   → اختر بوتك → حرّك الشريط إلى **100%**. بدونها لا يرسل تيليجرام تحديث
   `chosen_inline_result` للبوت إطلاقاً (الافتراضي 0%) — فلا يعرف البوت أن
   الزبون اختار خدمة ولا تظهر لوحة الدول أبداً.

---

## 🌐 المرحلة 1: الدخول إلى VPS لأول مرة

### 1.1 المعلومات التي تعطيك إياها شركة الاستضافة

عند شراء VPS ستصلك رسالة بريدية تحتوي على:
```
IP Address:    203.0.113.50        ← عنوان السيرفر
Username:      root                ← (أو ubuntu / debian)
Password:      xxxx-xxxx-xxxx      ← كلمة المرور الأولية
SSH Port:      22                  ← (افتراضي)
```

### 1.2 الدخول عبر SSH (من Windows 10/11 — PowerShell مدمج)

افتح **PowerShell** أو **Command Prompt** ونفِّذ:
```bash
ssh root@203.0.113.50
# اكتب yes عند أول مرة (تأكيد البصمة)
# أدخل كلمة المرور (لن ترى الأحرف أثناء الكتابة — هذا طبيعي)
```

### 1.3 الدخول عبر PuTTY (من Windows القديم)

1. نزِّل [PuTTY](https://www.putty.org/)
2. Host Name: `203.0.113.50`
3. Port: `22`
4. Connection type: SSH
5. اضغط **Open** → أدخل username + password

### 1.4 أول تحديث وأمني (مُوصى به جداً)

بعد الدخول الأول، نفِّذ:
```bash
# تحديث الحزم
apt update && apt upgrade -y

# إنشاء مستخدم جديد (بدل استخدام root دائماً)
adduser botadmin
# اكتب كلمة مرور قوية، اضغط Enter للباقي

# إعطاء صلاحيات sudo
usermod -aG sudo botadmin

# نسخ مفاتيح SSH (مُوصى به بدل كلمة المرور)
# على جهازك المحلي (PowerShell):
#   ssh-keygen -t ed25519 -C "vps-bot"
#   type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh botadmin@203.0.113.50 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
```

---

## 🐳 المرحلة 2: تثبيت Docker + Docker Compose

### 2.1 تثبيت Docker (على Ubuntu/Debian)

```bash
# الدخول بحساب botadmin
su - botadmin

# تثبيت Docker بالسكريبت الرسمي
curl -fsSL https://get.docker.com | sudo sh

# VULN-6.5: ⚠️ NEVER add the bot user to the docker group!
# Membership in the docker group is root-equivalent:
#   docker run -v /:/host alpine chroot /host
# gives full host access. We use a restricted sudoers entry instead (see below).
# The OLD guide added the bot user to the docker group here — that line is REMOVED.

# VULN-6.5: Restricted sudoers — allow botadmin to run ONLY specific docker compose
# commands without a password. Anything else still requires the botadmin password.
sudo tee /etc/sudoers.d/botadmin-docker >/dev/null <<'EOF'
botadmin ALL=(root) NOPASSWD: /usr/bin/docker compose up -d
botadmin ALL=(root) NOPASSWD: /usr/bin/docker compose down
botadmin ALL=(root) NOPASSWD: /usr/bin/docker compose restart
botadmin ALL=(root) NOPASSWD: /usr/bin/docker compose logs *
botadmin ALL=(root) NOPASSWD: /usr/bin/docker compose ps
EOF
sudo chmod 440 /etc/sudoers.d/botadmin-docker
sudo visudo -c  # validate syntax — must report "parsed OK"

# التحقق من التثبيت
docker --version
docker compose version
```

المتوقع:
```
Docker version 24.0.x
Docker Compose version v2.20.x
```

### 2.2 تفعيل Docker ليبدأ مع إقلاع السيرفر

```bash
sudo systemctl enable docker
sudo systemctl start docker
```

---

## 📤 المرحلة 3: رفع البوت عبر WinSCP

### 3.1 تنزيل WinSCP

نزِّل من [winscp.net](https://winscp.net/eng/download.php) (مجاني).

### 3.2 إنشاء اتصال

1. افتح WinSCP → **New Session**
2. املأ:
   - **File protocol:** SFTP
   - **Host name:** `203.0.113.50`
   - **Port number:** `22`
   - **User name:** `botadmin` (أو `root` لو لم تنشئ مستخدماً)
   - **Password:** كلمة المرور
3. اضغط **Save** → أعطِ اسماً (مثلاً: `My VPS Bot`)
4. اضغط **Login** → اقبل البصمة عند أول مرة

### 3.3 رفع ملفات البوت

1. في الجانب الأيمن (السيرفر)، انتقل إلى:
   ```
   /home/botadmin
   ```
2. أنشئ مجلداً جديداً: `telegram-bot` (انقر правاً → New → Directory)
3. ادخل المجلد
4. في الجانب الأيسر (جهازك)، انتقل إلى مجلد `bot` (الذي استخرجته من `bot_doc06_complete.zip`)
5. حدِّد **كل محتويات** مجلد `bot` (Ctrl+A) واسحبها للمجلد في السيرفر
6. انتظر حتى ينتهي الرفع (~30 ثانية للملفات الصغيرة، أكثر للمشاريع الكبيرة)

### 3.4 (بديل أسرع: استخدام scp من PowerShell)

لو تفضِّل سطر الأوامر:
```powershell
# على جهازك المحلي في مجلد bot
scp -r ./* botadmin@203.0.113.50:/home/botadmin/telegram-bot/
```

---

## ⚙️ المرحلة 4: إنشاء ملف `.env`

### 4.1 توليد ENCRYPTION_KEY (مرة واحدة فقط)

في جهازك المحلي (أو السيرفر):
```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

سيُخرج مفتاحاً بصيغة urlsafe-b64 بطول 44 حرفاً (مثال: `AbCdEf...wXyZ123=`). انسخه (هذا مفتاح تشفير PII، لا تفقده أبداً ولا تُلتزم commit أبداً!).

### 4.2 إنشاء قناة السجلات في تيليجرام

1. أنشئ قناة جديدة في تيليجرام (مثلاً: `Bot Logs`)
2. أضف البوت كـ **Administrator** (ضروري لكي يستطيع الإرسال)
3. أرسل أي رسالة في القناة
4. استخرج معرّف القناة عبر [@userinfobot](https://t.me/userinfobot) — أرسل له رسالة مُحوَّلة من القناة
5. سيُعطيك معرّفاً مثل `-1001234567890` — هذا هو `LOG_CHANNEL_ID`

### 4.3 إنشاء ملف `.env` على السيرفر

عبر SSH:
```bash
cd /home/botadmin/telegram-bot
nano .env
```

ألصق المحتوى التالي مع تعبئة قيمك الحقيقية:

```env
# === Telegram Bot ===
BOT_TOKEN=1234567890:AAH_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
ADMIN_IDS=123456789

# === Application ===
APP_ENV=production
DEBUG=false
DEFAULT_LANGUAGE=ar

# === Database (PostgreSQL) ===
# ملاحظة: POSTGRES_HOST = اسم خدمة Docker (db2) وليس localhost
POSTGRES_USER=botuser
POSTGRES_PASSWORD=Choose_a_strong_password_here_2024
POSTGRES_DB=shopbot
POSTGRES_HOST=db2
POSTGRES_PORT=5432

# === Redis ===
# ملاحظة: REDIS_HOST = اسم خدمة Docker (redis2) وليس localhost
REDIS_HOST=redis2
REDIS_PORT=6379
REDIS_DB=0
REDIS_PASSWORD=Choose_a_strong_redis_password_here

# === Logging / Alerts ===
LOG_CHANNEL_ID=-1001234567890
ADMIN_REPORT_CHANNEL_ID=-1001234567890

# === Encryption (مفتاح Fernet — ضروري) ===
# [PHASE1 VULN-1.2] لا تستخدم أي مفتاح مثالي — ولِّد مفتاحك الخاص بطول 44 حرفاً:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# لدوران المفاتيح المتعدد (موصى به)، استخدم ENCRYPTION_KEYS (مفصولة بفواصل):
#   ENCRYPTION_KEYS=key1,key2,key3
# المفتاح الأول يُستخدم للتشفير الجديد. كل المفاتيح تُجرَّب لفك التشفير (للبيانات القديمة).
# التحقق من الصحة يحدث عند بدء التشغيل (config/settings.py + scripts/verify_encryption_key.py).
ENCRYPTION_KEY=<paste your generated 44-char key here>

# === مزوّد الدفع (V18 — ADR-0027) ===
# TSA هو المزوّد النشط — لا يحتاج شيئاً إضافياً هنا: المفتاح ورمز PIN
# التحويلات يُدخلان من لوحة الأدمن داخل البوت (يُخزَّنان مشفّرَين في DB).
# القيم التالية احتياطية فقط (KV المشفرة تسبقها):
PAYMENT_PROVIDER=tsa
TSA_BASE_URL=https://tsa-api.com/api/v1
TSA_API_KEY=
TSA_AUTO_DEPOSIT_ENABLED=n
# [V18] متغيرات white-label القديمة (TSA_MERCHANT_API_KEY ·
# TSA_CRYPTO_WEBHOOK_PUBLIC_URL · TSA_CRYPTO_ENABLED) حُذفت نهائياً.

# === Webhook (اتركه فارغاً لاستخدام long-polling) ===
WEBHOOK_HOST=
WEBHOOK_PATH=/webhook

# === Grafana ===
GRAFANA_PASSWORD=Choose_a_strong_grafana_password
```

احفظ: `Ctrl+O` → `Enter` → `Ctrl+X`

### 4.4 تأمين ملف `.env`

```bash
chmod 600 .env    # فقط المالك يستطيع القراءة
```

### 4.5 مزوّد الدفع بعد أول إقلاع (V18)

**TSA نشط من يوم النشر ولا يحتاج شيئاً إضافياً**: بعد إقلاع البوت افتح
لوحة الأدمن ← 💳 الدفع التلقائي ثم بالترتيب:

1. 🔑 مفتاح مزوّد الدفع — ألصق مفتاح TSA (من صفحة «إدارة API» في لوحة
   tsa-api.com) — يُفحص حياً قبل الحفظ ويُخزَّن مشفراً؛ فشل الفحص يعيد
   المفتاح القديم فوراً.
2. 🔢 PIN التحويلات — رمز تحويلات TSA (إلزامي لرحلة شحن الرصيد: بلا PIN
   زر الشحن يعرض «الخدمة غير مهيأة» ولا تبدأ رحلة أبداً).
3. 📍 الوجهات — عنوان شام كاش ورقم سيريتيل + كود العرض (والفئة تُفعّل
   من شاشة المزوّد نفسها).

**API SYRIA مهيّأة وغير منفّذة** (زرها «قادم — غير منفَّذ» في شاشة 🔀
مزوّد الدفع — اختيارها معلوماتي فقط): يوم تفعيلها المستقبلي موثق خطوة
بخطوة في `docs/runbooks/apisyria-activation.md` — يومها لا يُلمس أي ملف
خارج `services/payments/providers/apisyria.py` والاختبارات.

**السحب حُذف نهائياً** (ADR-0026): لا مسار مال صادر من البوت سوى الشحن،
والسحب الخارجي يدار من لوحة المزوّد مباشرة.

---

## 🚀 المرحلة 5: تشغيل البوت عبر Docker

### 5.1 بناء الصور وتشغيل الحاويات

```bash
cd /home/botadmin/telegram-bot

# بناء صورة البوت وتشغيل كل الخدمات
docker compose up -d --build
```

أول مرة ستستغرق ~3-5 دقائق (تنزيل صور PostgreSQL, Redis, Prometheus, Grafana + تثبيت Python dependencies).

المتوقع:
```
[+] Running 7/7
 ✔ Network telegram-bot_shop_network  Created
 ✔ Container telegram_shop_db2         Healthy
 ✔ Container telegram_shop_redis2      Healthy
 ✔ Container telegram_shop_bot         Started
 ✔ Container telegram_shop_node_exporter  Started
 ✔ Container telegram_shop_prometheus  Started
 ✔ Container telegram_shop_grafana     Started
```

### 5.2 إعداد قاعدة البيانات: الترحيلات (إلزامي بعد أول إقلاع)

الجداول الـ 14 تُنشأ تلقائياً عند أول إقلاع (`Base.metadata.create_all` عبر
`database/manager.py::init_db`)، لكن **ضمانات قاعدة البيانات** (سلسلة hash
للـ audit + منع التعديل عليه، فهرس منع تكرار مكافأة الإحالة، قيد الرصيد غير
السالب، الـ enum المالي، الفهارس) لا تُنشئها النماذج — هذه مسؤولية نظام
الترحيلات المُرقّمة في `ops/db/migrations/` (المرحلة B من PLAN_V3).

**التثبيت الجديد — سطر واحد:**

```bash
bash ops/db/db_setup.sh
```

السكربت ينفّذ التدفق كاملاً: تشغيل `db2` وانتظار جهوزيته ← `init_db` داخل
حاوية البوت ← `python3 ops/db/migrate.py up` (يطبّق `0001_auditing` ←
`0002_financial_guards` ← `0003_types_and_indexes` ← `0004_drop_legacy_tables`،
كل ملف داخل معاملة واحدة ومتحقق منه بـ sha256) ← `migrate.py verify` كبوابة
انحراف (يجب أن يخرج بـ 0).

**القاعدة الواحدة [V18.1/F7-4 — خطة إصلاحات التجربة الميدانية]:**

| الحالة | الأمر الحصري |
|---|---|
| تثبيت جديد | `bash ops/db/db_setup.sh` **حصراً** — هو الذي يمرر أعلام 0004 (`--confirm-drop-legacy --force --yes`) |
| قاعدة قائمة مُرقّاة | `python3 ops/db/migrate.py status` ثم `python3 ops/db/migrate.py up` |
| أي رفض (0004 معلق / TAMPER / انحراف) | `python3 ops/db/migrate.py preflight` — يطبع التقرير الواحد: الأعلام المطلوبة حرفياً + الأمر الكامل الجاهز للنسخ + حالة الـ checksum + حالة verify |
| تعديل ملف ترحيل **مطبَّق** عمداً (نمط HOTFIX-BOOT-MIGRATIONS) | `python3 ops/db/migrate.py rebaseline <version> --i-verified-the-file` ثم `up` |

**التحقق اللاحق في أي وقت:**

```bash
python3 ops/db/migrate.py status      # جدول: applied/pending + حالة الـ checksum
python3 ops/db/migrate.py verify      # بوابة الانحراف: 0 = نظيف، 1 = انحراف
python3 ops/db/migrate.py preflight   # [V18.1] التقرير الواحد الجاهز للنسخ
```

**قاعدة إنتاج قائمة (مُرقّاة من v1.x/v2.x — لا تُستخدم مع تثبيت جديد):**
تنفّذ في المرحلة G من PLAN_V3 وليس الآن:

```bash
python3 ops/db/migrate.py baseline   # يختم 0001–0003 فقط بعد نجاح verify،
                                      # ولا يختم 0004 أبداً (تُطبَّق في المرحلة H
                                      # بعد استقرار ≥ 7 أيام + نسخة احتياطية
                                      # موثّقة < 24 ساعة)
python3 ops/db/migrate.py verify
```

ملاحظات أمان:
- العدوّ (runner) يرفض العمل إذا لم يضبط `POSTGRES_DB`، ولا يطبع كلمة المرور
  أبداً (تمرير عبر `PGPASSWORD` في بيئة العملية الفرعية فقط).
- تعديل ملف ترحيل مُطبَّق يكسر checksumه → `up` يرفض بالكود 2 ولا يطبّق شيئاً.
- لا يوجد `.down.sql` للترحيل `0004` (إسقاط الجداول القديمة غير قابل للاسترجاع
  بالسياسة — مسار الاستعادة هو النسخة الاحتياطية).

### 5.3 التحقق من حالة الحاويات

```bash
docker compose ps
```

كل الحاويات يجب أن تكون `Up` أو `healthy`.

### 5.4 متابعة سجلات البوت

```bash
# سجلات حية للبوت
docker compose logs -f bot

# آخر 100 سطر
docker compose logs --tail=100 bot
```

ابحث عن رسائل مثل:
```
INFO | Bot started successfully
INFO | Scheduler started
INFO | Database connection established
```

### 5.5 التحقق من health check

```bash
curl http://127.0.0.1:8080/health
```

المتوقع: `{"status":"ok"}` أو مشابه.

---

## 🔍 المرحلة 6: التحقق من عمل البوت

### 6.1 اختبار في تيليجرام

1. افتح بوتك في تيليجرام
2. اضغط **Start** أو أرسل `/start`
3. يجب أن يرد البوت برسالة الترحيب

### 6.2 لوحة Grafana للمراقبة (اختياري)

لأن Grafana مرتبطة على `127.0.0.1:3000` فقط، للوصول إليها:

**الطريقة 1: SSH Tunnel (مُوصى بها)**
```bash
# على جهازك المحلي (PowerShell)
ssh -L 3000:127.0.0.1:3000 botadmin@203.0.113.50
```
ثم افتح المتصفح: `http://localhost:3000`
- Username: `admin`
- Password: قيمة `GRAFANA_PASSWORD` من `.env`

**الطريقة 2: تغيير الربط للإنترنت (غير مُوصى بها للأمان)**
عدِّل `docker-compose.yml`:
```yaml
grafana:
  ports:
    - "0.0.0.0:3000:3000"  # مفتوح للإنترنت
```
ثم أعد التشغيل: `docker compose up -d`

---

## 🛠️ المرحلة 7: أوامر إدارة يومية

### 7.1 إعادة تشغيل البوت

```bash
cd /home/botadmin/telegram-bot
docker compose restart bot
```

### 7.2 إيقاف كل الخدمات

```bash
docker compose down
```

### 7.3 إعادة بناء بعد تعديل الكود

```bash
# بعد رفع ملفات محدَّثة عبر WinSCP
docker compose up -d --build bot
```

### 7.4 النسخ الاحتياطي (sidecar مؤتمت — Phase C)

**لا تحتاج أي cron على المضيف.** خدمة `backup` في `docker-compose.yml`
(ADR-0017) هي حاوية مستقلة (alpine + supercronic) تشغّل جدول
`ops/backup/cron/backup.crontab` — النسخ لا يعتمد أبدًا على عمل البوت نفسه:

| الوقت | المهمة |
|-------|--------|
| 02:00 يوميًا | نسخة daily (احتفاظ 7 أيام) |
| 03:00 كل أحد | نسخة weekly (احتفاظ 28 يومًا) |
| 04:00 أول الشهر | نسخة monthly (احتفاظ 180 يومًا) |
| 02:15 يوميًا | تفريغ Redis مشفَّر (FSM/Idempotency — R11) |
| 05:30 كل أحد | تدقيق استعادة آلي (`restore_drill.sh`) على قاعدة scratch |
| كل دقيقة | poll لملف تريغر النسخ اليدوي (لوحة الأدمن — Phase E) |
| :45 كل ساعة | نسخة hourly [phase-2.T2.1] (احتفاظ عددي — أحدث N، RPO ساعة) |
| :00 كل ساعة | تكرار مركزي [PHASE_2 / P2.2] — `central_sync.sh` يرفع أحدث نسخة موقّعة إلى السيرفر المركزي (`central:<bucket>/<deployment-id>/backups/`؛ فشله لا يفشل النسخة المحلية — راجع `docs/runbooks/offsite-cloud.md` §10) |

- كل نسخة **تُشفَّر بـ GPG قبل أي رفع** (VULN-6.7)، ثم تُوقَّع توقيعًا منفصلًا
  (`.sig`)، ثم تُرفع النسخة والتوقيع إلى قناة التقارير في Telegram.
  [phase-3.T3.1-C] **أسلوب الاستدعاء هو path-style**
  (`/bot${token}/send{Message,Document}` — التوكن في مسار الـ URL، هذا ما
  يوثّقه Bot API ويستخدمه `backup.sh` فعليًا). أسلوب `Authorization` header
  القديم كان يُرجع 404 من Telegram وقد أُزيل كليًا — والاختبار
  `test_backup_sh_uses_path_style_telegram_calls` يرفض عودته.
- **لا تستخدم `pg_dump` يدويًا** — النسخة النصية غير المشفَّرة على القرص تسريبٌ لبيانات
  PII (VULN-6.7).
- سجل حالة خالٍ من الأسرار (`/backups/backup_state.json` + `drill_state.json`)
  تُحدِّثه كل دورة (نجاحًا أو فشلًا) وتقرأه مقاييس `/metrics` — البطارية الميتة
  تظهر كـ Gauge متقادم، لا كصمت (R-C3).
- سجلات الحاوية تدور تلقائيًا (json-file، max-size 10m × 3) — لا حاجة لـ
  logrotate على المضيف بعد الآن.
- احتفاظ كل فئة عبر `BACKUP_RETENTION_DAILY/WEEKLY/MONTHLY` (انظر `.env.example`).

**تجهيز مفاتيح GPG (مرة واحدة):** اتبع `docs/runbooks/backup-gpg-keys.md`
(مفتاح مخصص في `/opt/bot/backup-keys`، ثم ضَع في `.env`:
`BACKUP_GPG_RECIPIENT` و `BACKUP_SIGNING_KEYID`).
**[PHASE_2 / P2.4] خزينة المفتاح (escrow):** التجهيز يصدّر الزوج المفتاحي
محميًا (AES256 متماثل) تلقائيًا في خطوة `[escrow]` — نسخة المضيف
`/root/key-escrow/` + خزينة السيرفر المركزي عند تفعيله، والعَبارة تُطبع
**مرة واحدة** على بطاقة النشر (احفظها في مدير كلمات المرور خارج السيرفر
فورًا — بدونها لا تُفتح الخزينة، وهذا مقصود). فحص doctor ‏[11/12] يتحقق من
وجود النسخة وحداثتها؛ إعادة التصدير: `sudo bash ops/cloud/key_escrow.sh`.
التفاصيل واستعادة G1 من الخزينة: قسم «Key escrow» في
`docs/runbooks/backup-gpg-keys.md`.

```bash
# نسخة يدوية فورية (داخل الـ sidecar — الوضع الموصى به):
# [phase-3.T3.1-C] مسارات شجرة /ops الموحدة — ./ops كلها مركّبة على /ops
# في الحاوية، فكل سكربتات النسخ تحت /ops/backup/:
docker compose exec backup /ops/backup/backup.sh --tier manual

# نسخة يدوية من المضيف (بدون شبكة compose — عبر docker exec):
bash ops/backup/backup.sh --mode exec --tier manual

# تشغيل التدقيق يدويًا (استعادة + مطابقة صفوف + إسقاط قاعدة scratch):
docker compose exec backup /ops/backup/restore_drill.sh
# أو حراسات فقط بلا لمس أي قاعدة:
docker compose exec backup /ops/backup/restore_drill.sh --dry-run
```

الناتج: `/backups/db_backup_<tier>_<TIMESTAMP>.sql.gz.gpg` (+ `.sig`) — لا
توجد أي نسخة نصية على القرص في أي مسار (R11).

### 7.5 استعادة النسخة الاحتياطية

`ops/backup/restore.sh` — استعادة آمنة: يتحقق من توقيع GPG **قبل** فك التشفير، يفك
التشفير إلى pipe مباشرة (لا نسخة نصية على القرص)، ثم يستبدل محتوى قاعدة
البيانات كاملة (`DROP SCHEMA public CASCADE` ثم الاستعادة — يمنع دمج بيانات
قديمة مع الجديدة):

```bash
bash ops/backup/restore.sh /var/backups/telegram_shop/db_backup_20260515_020000.sql.gz.gpg
# لنسخة قديمة غير مشفَّرة (لا يُنصح بها — يتطلب تأكيدًا صريحًا):
bash ops/backup/restore.sh /path/to/legacy.sql.gz --allow-plaintext
# لنسخة مشفَّرة بلا توقيع (خطرة — الأصل رفضها؛ خيار صريح للحالات الاستثنائية):
bash ops/backup/restore.sh /path/to/unsigned.sql.gz.gpg --allow-unsigned
```

⚠️ **تحذير (Phase 11 — DEV-11-E):** النسخة المشفَّرة **بدون** ملف التوقيع `.sig`
المجاور تُرفَض رفضًا قاطعًا — أي شخص يملك المفتاح العام يستطيع توليد `.gpg` يُفكّ
تشفيره، فالتشفير وحده لا يثبت المصدر. الرفض يحدث **قبل** أي مسّ لقاعدة البيانات
(حتى `DROP SCHEMA`). خيار `--allow-unsigned` الصريح للحالات الاستثنائية الموثَّقة فقط.

⚠️ **تحذير:** الاستعادة تحذف محتوى قاعدة البيانات الحالي وتستبدله بالنسخة المحددة.

### 7.6 تحديث الكود (بعد تعديلاتك)

```bash
# 1. ارفع الملفات الجديدة عبر WinSCP
# 2. على السيرفر:
cd /home/botadmin/telegram-bot
docker compose up -d --build bot
docker compose logs -f bot    # راجع السجلات
```

### 7.7 الترقية الثانوية لـ PostgreSQL (مثل 15.4 → 15.19)

[phase-0.T0.13] PostgreSQL 15.19-alpine هو المثبت الافتراضي منذ هذه المرحلة.
الترقية داخل نفس الفرع الرئيسي (15.x → 15.x) **آمنة موضعياً** — لا تتطلب
`pg_upgrade` أو استعادة بيانات. الإجراء الموثَّق:

```bash
# 1. نسخة يدوية أولاً (إلزامي قبل أي تبديل صورة)
docker compose exec backup bash /ops/backup/backup.sh --tier manual
# تأكد أن backup_state.json يُظهر last_status == "ok"
cat /opt/bot/backup-keys/backup_state.json 2>/dev/null || \
  docker compose exec backup cat /backups/backup_state.json | grep last_status

# 2. أوقف db2 فقط (البوت والـsidecar يبقيان يعملان لكنهما سيعيدان الاتصال)
docker compose stop db2

# 3. عدّل docker-compose.yml: image: postgres:15.X-alpine → postgres:15.19-alpine
#    (أو استخدم sed:)
sed -i 's|image: postgres:15\.[0-9]\+-alpine|image: postgres:15.19-alpine|' \
  docker-compose.yml

# 4. شغّل db2 بالصورة الجديدة
docker compose up -d db2

# 5. تحقق من الترحيلات والاستعداد
docker compose exec bot python3 ops/db/migrate.py verify
# يجب: exit 0 (clean)

# 6. دريل استعادة أسبوعي للتأكد أن pg_dump 15.19 يُنتج نسخة قابلة للاستعادة
docker compose exec backup bash /ops/backup/restore_drill.sh
# تأكد: drill_state.json last_status == "ok"
```

**ملاحظات**:
- خادم 15.19 + عميل `postgresql15-client` (Alpine 3.20 package في
  `ops/backup/Dockerfile`) متوافقان — نفس الفرع الرئيسي 15.x، لا انحراف نسخة.
- ترقية قاعدة قائمة (من 15.4 سابقاً) تُثبت في PHASE_3 على بيئة نظيفة —
  بيئة جديدة تأتي بـ15.19 من الأساس، لا تحتاج هذا الإجراء.
- CVE-2026-19385 (pg_dump heap overflow، CVSS 8.8) هو الدافع — الترقية
  إلزامية لأي نشر إنتاجي.

---

## 🔄 المرحلة 8 (اختياري): تشغيل البوت تلقائياً مع إقلاع السيرفر

### 8.1 إنشاء systemd service

```bash
sudo nano /etc/systemd/system/telegram-bot.service
```

ألصق (مع تعديل المسار):
```ini
[Unit]
Description=Telegram Shop Bot Service (Docker Compose)
Requires=docker.service
After=docker.service network-online.target

[Service]
Type=forking
RemainAfterExit=yes
WorkingDirectory=/home/botadmin/telegram-bot
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose down
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

فعِّل:
```bash
sudo systemctl daemon-reload
sudo systemctl enable telegram-bot
sudo systemctl start telegram-bot
sudo systemctl status telegram-bot
```

الآن لو أُعيد تشغيل السيرفر، البوت سيبدأ تلقائياً.

---

## 🚨 استكشاف الأخطاء

### المشكلة: البوت لا يبدأ

```bash
docker compose logs bot | tail -50
```

أخطاء شائعة:
- `BOT_TOKEN غير محدد` → تأكد من تعبئة `.env`
- `LOG_CHANNEL_ID يساوي 0 في وضع الإنتاج` → `APP_ENV=production` يتطلب قناة صحيحة
- `connection refused` لـ PostgreSQL → انتظر حتى يصبح `db2` healthy (`docker compose ps`)
- `ENCRYPTION_KEY invalid` → تأكد من نسخ مفتاح Fernet كاملاً

### المشكلة: البوت يبدأ لكن لا يرد في تيليجرام

1. تأكد من أن `BOT_TOKEN` صحيح (افتح `https://api.telegram.org/bot<TOKEN>/getMe`)
2. راجع السجلات: `docker compose logs -f bot`
3. تأكد من اتصال السيرفر بالإنترنت: `curl -I https://api.telegram.org`

### المشكلة: فشل بناء صورة Docker

```bash
# امسح الصور القديمة وأعد البناء
docker compose down
docker system prune -a --volumes
docker compose up -d --build
```

### المشكلة: قاعدة البيانات لا تتصل

```bash
# تحقق من أن PostgreSQL جاهز
docker compose ps db2
# يجب أن يكون Healthy

# تحقق من السجلات
docker compose logs db2

# اختبر الاتصال
docker compose exec bot python -c "import asyncio; from database.manager import db_manager; asyncio.run(db_manager.connect()); print('DB OK')"
```

---

## ✅ قائمة فحص قبل الإطلاق

```
☐ حصلت على BOT_TOKEN من BotFather
☐ حصلت على ADMIN_IDS (معرّفك الرقمي)
☐ أنشأت قناة السجلات وأضفت البوت admin
☐ استخرجت LOG_CHANNEL_ID (يبدأ بـ -100)
☐ ولّدت ENCRYPTION_KEY وحفظته في مكان آمن
☐ ملأت كل الحقول في .env
☐ شغّلت docker compose up -d --build
☐ تحققت docker compose ps (كلها Up/Healthy)
☐ راجعت docker compose logs bot (لا أخطاء)
☐ اختبرت /start في تيليجرام (البوت يرد)
☐ فعّلت systemd service (إقلاع تلقائي)
☐ أنشأت نسخة احتياطية أولية لقاعدة البيانات
```

---

## 🎯 هل البوت جاهز؟

**نعم، البوت جاهز للنشر.** ملفات Docker (`Dockerfile` + `docker-compose.yml` + `monitoring/prometheus.yml`) مُهيَّأة بالكامل وتشمل:

- ✅ صورة Python 3.11-slim محسَّنة (مرحلتين: builder + final)
- ✅ تشغيل كمستخدم غير root (botuser) للأمان
- ✅ tini كـ init process لمعالجة signals
- ✅ Healthcheck حقيقي عبر HTTP على `/health`
- ✅ PostgreSQL 15 + Redis 7 (مع volumes دائمة)
- ✅ Prometheus + Grafana للمراقبة (مرتبطة على localhost فقط)
- ✅ node-exporter لمقاييس النظام
- ✅ شبكة Docker معزولة (`shop_network`)
- ✅ إعادة تشغيل تلقائية (`restart: always`)
- ✅ دعم كلمة مرور Redis اختيارية
- ✅ كل ثغرات P0/P1/P2/P3 من DOC 01-06 مُعالَجة

كل ما تحتاجه:
1. تعبئة `.env` بالقيم الحقيقية
2. `docker compose up -d --build`
3. البوت يعمل! 🎉

---

## 📞 الخطوة التالية

بعد إطلاق البوت بنجاح:
1. **مراقبة 24 ساعة:** راقب `docker compose logs -f bot` و Grafana
2. **اختبار الميزات:** جرّب شراء بروكسي، شحن المحفظة، التمديد، إلخ
3. **النسخ الاحتياطي:** مؤتمت بالكامل عبر الـ sidecar (`docker compose logs -f backup`)
   — **لا يلزم أي cron على المضيف** (الجدول داخل `ops/backup/cron/backup.crontab`).
   تحقق من `/metrics` أو من `backup_state.json` أن آخر نسخة عمرها < 25 ساعة.
   [OPERATOR] جهّز مفاتيح GPG مرة واحدة: `docs/runbooks/backup-gpg-keys.md`.
4. **تحديثات الأمان:** `apt update && apt upgrade` شهرياً
5. **مراجعة ADRs:** اقرأ `docs/adr/` لفهم القرارات المعمارية

بالتوفيق! 🚀
