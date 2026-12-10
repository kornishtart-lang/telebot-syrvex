import os
import re
from dotenv import load_dotenv
from pathlib import Path
from database.constants import StoreMode  # re-exported for admin_modes.py (F-2, Phase 10.5)

__all__ = ["StoreMode"]  # explicit re-export surface for config.settings

# تحميل متغيرات البيئة من ملف .env (اختياري في بيئة Docker)
load_dotenv()

# --- إعدادات البوت الأساسية ---
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("خطأ فادح: توكن البوت (BOT_TOKEN) غير محدد في متغيرات البيئة! يرجى التحقق من ملف .env.")

admin_ids_str = os.getenv("ADMIN_IDS", "")
try:
    ADMIN_IDS = [int(x.strip()) for x in admin_ids_str.split(",") if x.strip()]
except ValueError:
    raise ValueError("خطأ فادح: يجب أن يكون ADMIN_IDS قائمة من الأرقام الصحيحة مفصولة بفواصل.")

if not ADMIN_IDS:
    raise ValueError("خطأ فادح: متغير البيئة ADMIN_IDS غير محدد أو فارغ! يجب تحديد معرف مشرف واحد على الأقل.")
ADMIN_ID = ADMIN_IDS[0]

DEBUG = os.getenv("DEBUG", "False").lower() in ('true', '1', 't')

# VULN-6.11: Production guard — DEBUG must be False in production.
# Misconfiguration (DEBUG=True in prod) leaks verbose stack traces to users,
# exposes internal paths, and disables security hardening in frameworks.
# We accept both APP_ENV and ENVIRONMENT (case-insensitive) for backwards
# compatibility; either being "production" triggers the guard.
ENVIRONMENT = os.getenv("ENVIRONMENT", os.getenv("APP_ENV", "development")).lower()
if ENVIRONMENT == "production" and DEBUG:
    raise SystemExit(
        "FATAL: DEBUG=True is not allowed in production. "
        "Set DEBUG=false or change ENVIRONMENT to 'staging' / 'development'. "
        "Refusing to start — leaking stack traces to end users is a security risk."
    )

# --- [v2.0 / Oct 2026] Module-specific settings from retired services
# were removed along with the modules that consumed them.
# See .env.example for the historical note about which keys were removed.

# --- إعدادات قاعدة البيانات ---
BASE_DIR = Path(__file__).resolve().parent.parent

POSTGRES_USER = os.getenv("POSTGRES_USER")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD")
POSTGRES_DB = os.getenv("POSTGRES_DB")
POSTGRES_HOST = os.getenv("POSTGRES_HOST")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

# مقارنة case-insensitive لـ APP_ENV في كل المواضع —
# 'Production' أو 'PRODUCTION' كانت تتجاوز فحوصات الإنتاج. الآن نُطبِّع القيمة
# مرة واحدة ونُعيد استخدامها. راجع أيضاً LOG_CHANNEL_ID validation أدناه.
_APP_ENV_RAW = os.getenv("APP_ENV", "development").strip()
APP_ENV = _APP_ENV_RAW.lower()
IS_PRODUCTION = APP_ENV == "production"

# الأولوية لـ DATABASE_URL المباشر إذا وجد
DATABASE_URL = os.getenv("DATABASE_URL")

# إذا لم يوجد DATABASE_URL، نقوم ببنائه من المكونات
if not DATABASE_URL and all([POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB, POSTGRES_HOST]):
    # URL-encode لـ POSTGRES_USER و POSTGRES_PASSWORD عبر urllib.parse.quote_plus —
    # كلمات مرور تحتوي على @ أو : أو / كانت تكسر DATABASE_URL وتُسقِط الاتصال بـ PostgreSQL.
    from urllib.parse import quote_plus
    _pg_user_q = quote_plus(POSTGRES_USER)
    _pg_pass_q = quote_plus(POSTGRES_PASSWORD)
    DATABASE_URL = f"postgresql+asyncpg://{_pg_user_q}:{_pg_pass_q}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"

# إذا فشل كل شيء، نستخدم SQLite فقط في وضع التطوير
if not DATABASE_URL:
    if IS_PRODUCTION:
        raise RuntimeError("خطأ فادح: لم يتم العثور على DATABASE_URL أو متغيرات PostgreSQL في وضع الإنتاج!")
    DATABASE_URL = f"sqlite+aiosqlite:///{BASE_DIR}/store_v2.db"
    print(f"⚠️ تحذير: يتم استخدام SQLite كحل بديل في المسار: {DATABASE_URL}")

# [TH-3-FIX / V16-SURGICAL] الإنتاج يرفض SQLite حتى لو جاء DATABASE_URL
# صريحاً بصيغة sqlite (بقايا .env لجلسات تشخيص/خطأ إعداد): كل عقود التزامن
# المالي (FOR UPDATE + advisory locks) لا تعمل على SQLite — الصمت هنا كان
# يفعّل فقد التحديثات وانفصال الدفاتر والسباقات (براهين A/B/F). fail-closed
# حرفياً: لا إقلاع مالي على محرك بلا أقفال.
if IS_PRODUCTION and "sqlite" in str(DATABASE_URL).lower():
    raise RuntimeError(
        "خطأ فادح: DATABASE_URL يشير إلى SQLite في وضع الإنتاج — عقود التزامن "
        "المالي (FOR UPDATE/advisory locks) لا تعمل عليه. اضبط DATABASE_URL "
        "على PostgreSQL (postgresql+asyncpg://...) قبل الإقلاع."
    )

# --- إعدادات Redis ---
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = os.getenv("REDIS_PORT", "6379")
REDIS_DB = os.getenv("REDIS_DB", "0")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", None)

# --- إعدادات المزودين الخارجيين (API) ---

# --- [PHASE_9 / T2] مزود ALU (aluu.in) — الطبقة الموحدة للمزودين -----------
# المرجع الحاكم لسلوك ALU الفعلي: docs/api/ALU_API_AGENT_SPEC.md (حسم التعارض
# لصالحه في سلوك ALU، ولصالح الخطة في بنية المستودع). لا SDK لـ ALU إطلاقاً
# (الخط الأحمر 4) — httpx المثبَّت هو الأداة الوحيدة. التوثيق الكامل للمتغيرات
# في .env.example و env.customer.example (بوابة R13 تحرس العدّة؛ هذه المتغيرات
# على مستوى التطبيق لا ops/).
ALU_BASE_URL = "https://aluu.in"  # ثابت من المواصفة §1 — ليس متغير بيئة

# ALU_API_KEY: مفتاح x-api-key الإلزامي على كل طلب مصادَق. اختياري في env لأنه
# قد يكون مخزناً مشفراً في قاعدة البيانات (مفتاح settings: aluu_api_key —
# يُدار من لوحة الأدمن في الجزء 3). الأولوية عند القراءة: DB المشفرة ثم env
# (عقد AluuProvider._resolve_credentials). لا crash عند الاستيراد بلا أي
# متغير ALU — الاختبارات تستورد settings بلا ALU_*؛ التحذير الصريح عند أول
# استخدام فعلي يُطلقه AluuProvider لا هذا الملف.
ALU_API_KEY = os.getenv("ALU_API_KEY", "")

# ALU_SECRET_KEY: السر الثاني — يُعرض مرة واحدة فقط عند إنشائه في لوحة ALU
# (Profile → API keys). يلزم فقط لـ: توقيع الطلبات الصادرة في وضع IP-free
# (المواصفة §1.2) وتحقق توقيع الـwebhook الواردة (§4). قد يكون مخزناً مشفراً
# في DB أيضاً (aluu_secret_key) — لذا يُفحص توفره الفعلي عند أول استخدام.
ALU_SECRET_KEY = os.getenv("ALU_SECRET_KEY", "")

# ALU_IP_FREE_MODE: true فقط إذا فعّل دعم ALU "IP-free access" للحساب (IP
# ديناميكي بلا قائمة بيضاء) — عندها يوقَّع كل طلب صادر بـ HMAC-SHA256
# (هيدرا X-Timestamp/X-Signature). الافتراضي false = وضع قائمة IP البيضاء.
ALU_IP_FREE_MODE = (
    os.getenv("ALU_IP_FREE_MODE", "false").strip().lower() in ("true", "1", "t", "yes")
)

# ALU_WEBHOOK_URL: رابط HTTPS عام اختياري يُرسل كـ partner_webhook_url مع كل
# طلب — لدينا default محفوظ في ملف ALU، والإطلاق poller-only سليم بدونه
# (المراقب الدوري إلزامي من اليوم الأول لأن ALU لا تضمن إعادة إرسال الـwebhook).
ALU_WEBHOOK_URL = os.getenv("ALU_WEBHOOK_URL", "")

# [PHASE_9 / T2] تحذير مبكر (لا crash — نفس فلسفة بقية الإعدادات الاختيارية):
# IP-free بلا سر في env يعني أن السر يجب أن يكون مخزناً في DB (aluu_secret_key)
# قبل أول طلب موقّع؛ وإلا سيرفض AluuProvider كل طلب صادر بوضوح عند التوقيع
# (ProviderAuthError). لا يمكن فحص DB هنا (الإعدادات متزامنة والقراءة async)
# ولا يصح الإقلاع-crash لأن الاختبارات تستورد settings بلا أي متغير ALU.
if ALU_IP_FREE_MODE and not ALU_SECRET_KEY:
    print(
        "⚠️ تحذير [PHASE_9]: ALU_IP_FREE_MODE=true بلا ALU_SECRET_KEY في env — "
        "يجب تخزين السر في DB (مفتاح aluu_secret_key، مشفراً Fernet) أو ضبطه في "
        "env قبل أول طلب؛ وإلا سيرفض كل طلب صادر عند التوقيع."
    )

# [PHASE_12] مزود SMSPool (الأرقام المؤقتة) — ميزة الأرقام المؤقتة.
# المفتاح الأساسي يُخزَّن مشفراً Fernet في DB (مفتاح settings: smspool_api_key
# — نمط aluu) ويُقرأ عند أول استخدام (SMSPoolClient._resolve_credentials)؛
# متغير البيئة هذا هو الـ fallback (وحده يكفي للتشغيل). بدونه (ولا مفتاح
# DB) تُعطَّل الميزة كلياً — كل نداء للمزود يفشل برسالة واضحة.
# [PHASE_13] يمكن أيضاً تدويره من الواجهة: لوحة الأدمن ← ⚙️ المزودون ←
# SMSPool ← 🔑 مفاتيح API (الكتابة المشفرة تسبق env) — بتحقق GET /balance
# قبل أي حفظ (نمط ALUU) وإعادة تحميل فورية للعميل الحي بلا إعادة تشغيل.
# التحذير عبر logging (لا print) — نفس عرف ALU: لا خرج stdout عند الاستيراد
# (اختبارات الهوية تفحص stdout حرفياً) والتحذير يظهر في السجلات فقط.
SMSPOOL_API_KEY = os.getenv("SMSPOOL_API_KEY", "")
if not SMSPOOL_API_KEY:
    import logging as _logging
    _logging.getLogger(__name__).warning(
        "[PHASE_12] SMSPOOL_API_KEY غير مضبوط في env — ميزة الأرقام المؤقتة "
        "تُعطَّل كلياً ما لم يُخزَّن المفتاح مشفراً في DB (مفتاح smspool_api_key). "
        "[PHASE_13] يمكن أيضاً تدويره من الواجهة: لوحة الأدمن ← ⚙️ المزودون ← "
        "SMSPool ← 🔑 مفاتيح API (الكتابة المشفرة تسبق env)."
    )

# [PHASE_14 / SMM] مفتاح SMM PRO (https://smmpro.one — عقد SMM Panel API v2).
# متغير البيئة هذا هو الـ fallback (وحده يكفي للتشغيل). بدونه (ولا مفتاح
# DB) تُعطَّل الميزة كلياً — كل نداء للمزوّد يفشل برسالة واضحة.
# يمكن تدويره من الواجهة: لوحة الأدمن ← ⚙️ المزودون ← SMM PRO ← 🔑 مفاتيح
# API (الكتابة المشفرة تسبق env) — بتحقق probe (POST balance) قبل أي حفظ
# وإعادة تحميل فورية للعميل الحي بلا إعادة تشغيل. نفس عرف SMSPOOL:
# التحذير عبر logging (لا print) ولا خرج stdout عند الاستيراد.
SMMPRO_API_KEY = os.getenv("SMMPRO_API_KEY", "")
if not SMMPRO_API_KEY:
    import logging as _logging
    _logging.getLogger(__name__).warning(
        "[PHASE_14] SMMPRO_API_KEY غير مضبوط في env — ميزة خدمات السوشيال "
        "ميديا تُعطَّل كلياً ما لم يُخزَّن المفتاح مشفراً في DB (مفتاح smmpro_api_key "
        "— يمكن تدويره من: لوحة الأدمن ← ⚙️ المزودون ← SMM PRO ← 🔑 مفاتيح API)."
    )

# [PHASE_14 / SMM] احتياط نقطة النهاية — إعداد DB (smmpro_base_url) يسبقها
# ثم الثابت الافتراضي (https://smmpro.one/api/v2). تغيير هذا الزوج (Base
# URL + المفتاح) يحوّل الميزة لأي لوحة SMM متوافقة مع API v2 (خطة §2.2-9).
SMMPRO_BASE_URL = os.getenv("SMMPRO_BASE_URL", "")

# ── [V18 / PHASE_2] مزوّد الدفع المحايد (طبقة services/payments) ───────────
# O-3/D-5: المزوّد النشط يُختار KV أولاً (payment_provider من لوحة الأدمن)
# ثم env (الافتراضي tsa). في V18: tsa وحده منفَّذ — apisyria سقالة
# تهيئة ترفع فشل إقلاع صريحاً إن ضُبطت (D-21 — runbook التفعيل مستقبلاً:
# docs/runbooks/apisyria-activation.md).
PAYMENT_PROVIDER = os.getenv("PAYMENT_PROVIDER", "tsa").strip().lower()
# [V18] عنوان بوابة TSA — كان معاملاً افتراضياً مدفوناً في tsa_client (قيمته
# الافتراضية نفسها — صفر تغيير سلوك)؛ الآن env ظاهر قابل للضبط.
TSA_BASE_URL = os.getenv("TSA_BASE_URL", "https://tsa-api.com/api/v1").strip()
# مهلة HTTP الموحدة لنداءات المزوّد (الطبقة المحايدة — يوم التفعيل؛ عميل TSA
# القائم يحتفظ بمهلة V16 المُجرَّبة 30ث داخل tsa_client كعرف انحدار).
try:
    PAYMENT_HTTP_TIMEOUT_SECONDS = float(
        os.getenv("PAYMENT_HTTP_TIMEOUT_SECONDS", "20"))
except ValueError:
    PAYMENT_HTTP_TIMEOUT_SECONDS = 20.0
# ── [تفعيل API SYRIA المستقبلي — معطلة الآن ولا أي تأثير لها (D-21)] ──────
APISYRIA_API_KEY = os.getenv("APISYRIA_API_KEY", "")
APISYRIA_BASE_URL = os.getenv(
    "APISYRIA_BASE_URL", "https://apisyria.com/api/v1").strip()

# ── [PLAN_TSA v2.0 / PHASE_15 — 15-أ-7] بوابة الدفع TSA (tsa-api.com) ──────
# المرجع الحاكم لسلوك TSA: docs/api/TSA_API_AGENT_SPEC.md؛ والمرجع الحاكم
# للدمج: PLAN_TSA_PAYMENTS v2.0. لا SDK لـ TSA على الإطلاق (لا شيء على
# PyPI — مؤكد بالتدقيق) — httpx المثبَّت هو الأداة الوحيدة (الخط الأحمر 1).
# الأولوية عند القراءة: DB المشفرة (مفتاحا settings: tsa_api_key /
# tsa_merchant_api_key — Fernet وفق ADR-0010، يُداران من لوحة الأدمن بـ
# probe حي قبل الحفظ) ثم متغيرات البيئة هذه (عقد tsa_client — قراءة
# طازجة عند كل استخدام تحترم التدوير الفوري بلا إعادة تشغيل).
# الإيداع الافتراضي معطَّل (الخط الأحمر 12): نشر الكود بلا أي تغيير سلوكي
# حتى يفعّل المشغّل (خطة §15 T0).
TSA_AUTO_DEPOSIT_ENABLED = (
    os.getenv("TSA_AUTO_DEPOSIT_ENABLED", "false").strip().lower()
    in ("true", "1", "t", "yes")
)
# مفتاح المحافظ المحلية (X-Api-Key على https://tsa-api.com/api/v1) — شام/سيريتيل.
TSA_API_KEY = os.getenv("TSA_API_KEY", "")
if not TSA_API_KEY:
    import logging as _logging
    _logging.getLogger(__name__).warning(
        "[PHASE_15] TSA_API_KEY غير مضبوط في env — الدفع التلقائي (شام/سيريتيل) "
        "يحتاج المفتاح مشفراً في DB (مفتاح tsa_api_key — لوحة الأدمن ← 💳 الدفع "
        "التلقائي ← 🔑 مفاتيح TSA) أو في env قبل التفعيل."
    )
# عنوان حساب شام كاش لاستقبال إيداعات المتجر (حساب مخصص وفق شروط TSA — §3-ج).
TSA_SHAM_ADDRESS = os.getenv("TSA_SHAM_ADDRESS", "")
# رقم سيريتيل كاش لاستقبال إيداعات المتجر (حساب مخصص وفق شروط TSA).
TSA_SYRIATEL_GSM = os.getenv("TSA_SYRIATEL_GSM", "")
# [V22-CAP] سقف رصيد كل حساب سيريتيل بالليرة (حد سيريتيل الحي 15000 — كان
# 5500 قبل تحديث 2025) — KV tsa_syriatel_capacity_syp يسبق هذا الاحتياط.
TSA_SYRIATEL_CAPACITY_SYP = os.getenv("TSA_SYRIATEL_CAPACITY_SYP", "")

# ── [V18 / PHASE_4 / D-7] بوابة الكريبتو white-label حُذفت كاملة — متغيرات
# التفعيل والمفتاح الثاني وعنوان الويبهوك العام ومفتاح KV الخاص بها كلها
# ميتة (لا قارئ لها — التوثيق الكامل في STATE.md وADR-0027) — الكريبتو في V18
# رحلة TXID سحبَ (find_usdt_tx) لدى مزوّد يملك القدرة (apisyria يوم
# تفعيلها — لا HTTPS عام ولا reverse proxy أصلاً).


# --- إعدادات التنبيهات والسجلات ---
# استبدال os.getenv("APP_ENV") == "production" بـ IS_PRODUCTION
# (المُعرَّفة أعلاه بـ case-insensitive) — يلتقط 'Production' و 'PRODUCTION' أيضاً.
LOG_CHANNEL_ID_STR = os.getenv("LOG_CHANNEL_ID", "0")
try:
    LOG_CHANNEL_ID = int(LOG_CHANNEL_ID_STR)
    if LOG_CHANNEL_ID == 0 and IS_PRODUCTION:
        raise RuntimeError("خطأ فادح: LOG_CHANNEL_ID يساوي 0 في وضع الإنتاج. لا يمكن للبوت العمل بدون قناة سجلات صالحة للتنبيهات.")
except ValueError:
    if IS_PRODUCTION:
        raise RuntimeError(f"خطأ فادح: LOG_CHANNEL_ID غير صالح '{LOG_CHANNEL_ID_STR}' في وضع الإنتاج.")
    LOG_CHANNEL_ID = 0
    print(f"تحذير: LOG_CHANNEL_ID غير صالح '{LOG_CHANNEL_ID_STR}'. سيتم استخدام 0 كبديل.")

# --- قناة التقارير الإدارية التلقائية ---
ADMIN_REPORT_CHANNEL_ID_STR = os.getenv("ADMIN_REPORT_CHANNEL_ID", "0")
try:
    ADMIN_REPORT_CHANNEL_ID = int(ADMIN_REPORT_CHANNEL_ID_STR)
except ValueError:
    ADMIN_REPORT_CHANNEL_ID = 0
    print(f"تحذير: ADMIN_REPORT_CHANNEL_ID غير صالح '{ADMIN_REPORT_CHANNEL_ID_STR}'. سيتم استخدام 0 كبديل.")

# --- إعدادات Webhook (اختياري) ---
WEBHOOK_HOST = os.getenv("WEBHOOK_HOST")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "/webhook")
WEBHOOK_URL = f"https://{WEBHOOK_HOST}{WEBHOOK_PATH}" if WEBHOOK_HOST else None

# [VULN-5.8] Centralized Sentry DSN declaration (the actual sentry_sdk.init
# call lives in utils/observability.py — this constant exists for visibility
# and so that startup checks can verify SENTRY_DSN is set in production).
SENTRY_DSN = os.getenv("SENTRY_DSN", "")

# --- الإعدادات الافتراضية للبوت ---
# [V13-FIN-SCALE] dollar_rate مُخزَّن بمقياس ×100 (عقد لوحة الأدمن:
# يُدخل 12500 ل.س/$ ← يُخزَّن 1250000). القيمة القديمة "12500" كانت
# بمقياس مغاير → تحويل مالي خطأ 100× عند أي تثبيت جديد قبل ضبط السعر
# من اللوحة (كل المستهلكين يقرأون المخزَّن ÷100).
DEFAULT_SETTINGS = [
    ("dollar_rate", "1250000"),
    ("emergency_stop", "false"),
    ("store_mode", "MANUAL"),
    ("min_deposit", "100"),
    ("max_daily_orders", "25"),
    ("support_contact", "@Support"),
    ("referral_commission_percentage", "5"),
    ("referral_signup_bonus_cents", "100"),
    ("referral_bonus_recipient", "both"),
    ("referral_new_user_bonus_cents", "100"),
    ("required_channel_id", ""),
]

DEFAULT_LANGUAGE = os.getenv("DEFAULT_LANGUAGE", "ar")  #

# --- [V4 Phase E / PLAN_V4 §Step E.1] هوية النشر (fleet foundation) ---------
# DEPLOYMENT_ID: معرّف عرض فقط (ليس سراً وليس بيانات اعتماد — R-E2) يُميّز
# هذا النشر عن غيره في: /health JSON، ترويسة التقرير اليومي، وتذييل لوحة
# قاعدة البيانات. مع أسطول من عملاء N (بوت + سيرفر لكل عميل) لا يمكن
# للمشغّيل تمييز هضم أيّ نشرٍ عن الآخر بدونه (V-2).
# المسموح: [a-z0-9-]{1,32} — نفس أسلوب fail-fast المتبع في باقي الإعدادات.
DEPLOYMENT_ID = os.getenv("DEPLOYMENT_ID", "main")
if not re.fullmatch(r"[a-z0-9-]{1,32}", DEPLOYMENT_ID):
    raise ValueError(
        f"خطأ فادح: DEPLOYMENT_ID غير صالح: {DEPLOYMENT_ID!r} — "
        "المسموح فقط: أحرف لاتينية صغيرة وأرقام وشرطات، 1..32 محرفاً "
        "(مثال: customer-07). identity هي بيانات وصفية للعرض فقط، "
        "لكننا نُفشِل الإقلاع مبكراً بدل قبول قيمة مشوّهة تفسد التقارير."
    )

# CUSTOMER_LABEL: نص عرض حر (≤ 64 محرفاً) يظهر بجانب المعرّف في التقرير
# اليومي والتذييل. فارغ افتراضياً. ليس سراً (R-E2) ولا يُسجَّل في logs.
_raw_customer_label = os.getenv("CUSTOMER_LABEL", "")
CUSTOMER_LABEL = _raw_customer_label[:64] if _raw_customer_label else ""

# مفتاح تشفير مستقل — لا يُشتَق من BOT_TOKEN.
# الكود القديم كان يشتق Fernet key من BOT_TOKEN عبر SHA-256، وهذا يعني:
#   1. أي شخص يملك BOT_TOKEN (مثلاً مشرف على BotFather) يمكنه فك تشفير كل PII.
#   2. تدوير BOT_TOKEN يُفشل فك تشفير كل البيانات القديمة بصمت.
#   3. لا يوجد فصل بين سرية الرسائل (BOT_TOKEN) وسرية البيانات المخزَّنة.
# الآن يلزم وجود ENCRYPTION_KEY صراحةً. يُولَّد مرة واحدة عبر:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# ويُخزَّن في .env (لا يُلتزم commit أبداً — راجع .gitignore).
ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY", "")

# قائمة مفاتيح تشفير مفصولة بفواصل لدوران المفاتيح الآمن.
# الأول يُستخدم للتشفير، الكل يُجرَّب للفك بالترتيب.
# التوافق الخلفي: لو ENCRYPTION_KEYS فارغ، يُستخدم ENCRYPTION_KEY (مفرد).
# Runbook لدوران المفاتيح: docs/runbooks/encryption-key-rotation.md
ENCRYPTION_KEYS = os.getenv("ENCRYPTION_KEYS", "")

# Strict startup validation of ENCRYPTION_KEYS/ENCRYPTION_KEY.
# Previously the bot started fine with an empty or weak key and only failed
# hours later when encrypt_value() was first called. Now we fail loudly at
# import time: SystemExit with a clear actionable message.
# Spec: phase_1_encryption_keys.md §4 VULN-1.10.
# Note: conftest.py replaces this module with a MagicMock during tests, so
# this validation only runs in production / CLI scripts that import settings
# directly (e.g. migrate_encrypt_pii.py, verify_encryption_key.py).
def _validate_encryption_keys_at_startup() -> None:
    keys_str = (ENCRYPTION_KEYS or "").strip() or (ENCRYPTION_KEY or "").strip()
    if not keys_str:
        raise SystemExit(
            "FATAL: ENCRYPTION_KEYS/ENCRYPTION_KEY is not set. "
            "Refusing to start without encryption. "
            "Generate a 44-char Fernet key with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\" "
            "and set it as ENCRYPTION_KEYS (comma-separated for multi-key rotation) "
            "or ENCRYPTION_KEY (single key) in your .env."
        )
    keys = [k.strip() for k in keys_str.split(",") if k.strip()]
    if not keys:
        raise SystemExit("FATAL: ENCRYPTION_KEYS parsed to empty list.")
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise SystemExit(
            "FATAL: cryptography package is not installed. "
            "Install with: pip install cryptography"
        )
    for i, key in enumerate(keys):
        if len(key) != 44:
            raise SystemExit(
                f"FATAL: ENCRYPTION_KEYS[{i}] is {len(key)} chars, expected 44. "
                f"Generate a new key with Fernet.generate_key()."
            )
        try:
            f = Fernet(key.encode("utf-8"))
            f.decrypt(f.encrypt(b"__probe__"))  # round-trip probe
        except Exception as e:
            raise SystemExit(
                f"FATAL: ENCRYPTION_KEYS[{i}] is not a valid Fernet key: {e}. "
                f"Generate a new one with Fernet.generate_key()."
            )

_validate_encryption_keys_at_startup()
