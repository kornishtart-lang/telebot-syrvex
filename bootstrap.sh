#!/usr/bin/env bash
# ============================================================================
# bootstrap.sh — الحل الجذري لتهيئة نشر بوت المتجر (phase-h_tree)
# ============================================================================
# الغرض: إنهاء معاناة .env والصلاحيات نهائياً. سكربتان في واحد:
#
#   bash bootstrap.sh init     مقابلة إعداد واحدة + تحقق حي من كل قيمة +
#                             توليد كل الأسرار الناقصة + كتابة .env نهائي (600)
#   bash bootstrap.sh doctor   فحص ذاتي شامل للمنظومة كلها بتقرير واحد
#                             (لا يتوقف عند أول خطأ) + كود خروج صريح
#
# مكان التشغيل: جذر المستودع (بجانب docker-compose.yml) على سيرفر الزبون،
# بعد (أو بالتوازي مع) ops/provision/new_deployment.sh — السكربت يعمل فوق
# أدوات التجهيز القائمة ولا يستبدلها.
#
# مبادئ التصميم:
#   - لا اعتماد إطلاقاً على وصول المشغل إلى تيليجرام الزبون: كل التحقق من
#     تيليجرام يجري بالتوكن نفسه من هذا السيرفر.
#   - لا يكتب أي سر في السجلات أو المخرجات (أطوال فقط).
#   - idempotent: إعادة التشغيل آمنة؛ الأسرار الموجودة في .env لا تُستبدل.
#   - كل فشل يُطبع مع رقم بند وسبب واضحين — لا أكتشاف متسلسل.
#
# المتطلبات: bash 4+، curl، python3، docker (مع compose plugin) بعد التجهيز.
# ============================================================================
set -uo pipefail
umask 077

# ── إعدادات قابلة للتعديل إذا تغيرت أسماء البنية ────────────────────────────
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${REPO_DIR}/.env"
ENV_EXAMPLE="${REPO_DIR}/.env.example"
CUSTOMER_FILE="${REPO_DIR}/env.customer"
COMPOSE_FILE="${REPO_DIR}/docker-compose.yml"
C_BOT="telegram_shop_bot"
C_DB="telegram_shop_db2"
C_REDIS="telegram_shop_redis2"
C_BACKUP="telegram_shop_backup"
SHARED_GID=2999               # مجموعة backup_cmds المشتركة (بند 0.4)
TELEGRAM_API="https://api.telegram.org"
PASS_LEN=28                   # طول كلمات المرور المولدة

# ── ألوان ورسائل ─────────────────────────────────────────────────────────────
if [[ -t 1 ]]; then
  C_G=$'\033[32m'; C_R=$'\033[31m'; C_Y=$'\033[33m'; C_B=$'\033[1m'; C_0=$'\033[0m'
else
  C_G=""; C_R=""; C_Y=""; C_B=""; C_0=""
fi
ok()   { echo "  ${C_G}✓${C_0} $*"; }
bad()  { echo "  ${C_R}✗${C_0} $*"; }
warn() { echo "  ${C_Y}!${C_0} $*"; }
head() { echo ""; echo "${C_B}══ $* ══${C_0}"; }
die()  { echo "${C_R}BOOTSTRAP-FAIL: $*${C_0}" >&2; exit 1; }

# ── أدوات ─────────────────────────────────────────────────────────────────────
compose() {
  if docker compose version >/dev/null 2>&1; then docker compose "$@";
  elif command -v docker-compose >/dev/null 2>&1; then docker-compose "$@";
  else return 127; fi
}
dexec() { docker exec "$@"; }

# قراءة قيمة من ملف env (أول تطابق)
env_get() {
  [[ -f "$2" ]] || return 1
  python3 - "$2" "$1" <<'PY'
import sys
path, key = sys.argv[1], sys.argv[2]
try:
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == key:
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                print(v)
                break
except Exception:
    pass
PY
}

# استدعاء تيليجرام بالطريقة الموثقة فقط: المسار /bot<token>/METHOD
tg() { # tg <method> [بيانات إضافية curl...]
  local method="$1"; shift
  local token; token="$(env_get BOT_TOKEN "$ENV_FILE")" || token=""
  [[ -n "$token" ]] || { echo "NO_TOKEN"; return 9; }
  curl -s --max-time 20 "$@" "${TELEGRAM_API}/bot${token}/${method}"
}

# ============================================================================
#  init — المقابلة والتحقق الحي وكتابة .env
# ============================================================================
do_init() {
  head "المرحلة 1/4 — فحص الموقع"
  [[ -f "$COMPOSE_FILE" ]] || die "شغّل السكربت من جذر المستودع (docker-compose.yml غير موجود هنا)"
  [[ -f "$ENV_EXAMPLE" ]] || die "ملف .env.example غير موجود"
  command -v curl >/dev/null || die "curl غير مثبت"
  command -v python3 >/dev/null || die "python3 غير مثبت"

  # قيم معبأة مسبقاً من env.customer (إن وُجد) تتقدم على كل افتراضي
  cust_get() { env_get "$1" "${REPO_DIR}/env.customer" || true; }
  pref() { local v; v="$(cust_get "$1")"; [[ -n "$v" ]] && { printf '%s' "$v"; return; }; env_get "$1" "$ENV_FILE" || true; }
  if [[ -f "${REPO_DIR}/env.customer" ]]; then
    ok "وُجد env.customer — قيمه ستُستخدم كإجابات جاهزة (يمكن تعديلها عند السؤال)"
  fi

  head "المرحلة 2/4 — مقابلة الإعداد (كل إجابة تُتحقق فوراً)"
  local DEPLOYMENT_ID CUSTOMER_LABEL BOT_TOKEN ADMIN_IDS CH_ID LOG_CH CLOUD_ON

  # 1) معرف النشر
  while :; do
    DEPLOYMENT_ID="$(ask_default "معرف النشر DEPLOYMENT_ID [a-z0-9-] (مثال: customer-01)" "$(pref DEPLOYMENT_ID || echo customer-01)")"
    [[ "$DEPLOYMENT_ID" =~ ^[a-z0-9-]{1,32}$ ]] && break
    bad "الصيغة غير صالحة: حروف صغيرة وأرقام وشرطات فقط، حتى 32 محرفاً"
  done

  # 2) اسم المتجر
  CUSTOMER_LABEL="$(ask_default "اسم المتجر (اختياري، للعرض فقط)" "$(pref CUSTOMER_LABEL)")"

  # 3) التوكن — تحقق حي فوري (إن كان معبأً مسبقاً وصالحاً لا يُسأل عنه)
  BOT_TOKEN="$(pref BOT_TOKEN)"
  while :; do
    if [[ -z "$BOT_TOKEN" ]]; then
      BOT_TOKEN="$(ask_secret "توكن البوت من BotFather (توكن جديد خاص بهذا النشر)")"
    fi
    if [[ "$BOT_TOKEN" =~ ^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$ ]]; then
      echo "  … جارٍ التحقق من التوكن عبر getMe …"
      local resp http
      resp="$(curl -s --max-time 20 "${TELEGRAM_API}/bot${BOT_TOKEN}/getMe")"
      if printf '%s' "$resp" | python3 -c 'import sys,json; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)' 2>/dev/null; then
        local uname
        uname="$(printf '%s' "$resp" | python3 -c 'import sys,json; print("@"+json.load(sys.stdin)["result"]["username"])' 2>/dev/null)"
        ok "التوكن صحيح — البوت: ${uname}"
        break
      else
        bad "التوكن مرفوض من تيليجرام (401/404). تأكد من نسخه كاملاً من BotFather وأنه لم يُستبعد (revoke)"
      fi
    else
      bad "صيغة التوكن غير صحيحة (الشكل: 123456789:AA...)"
    fi
    BOT_TOKEN=""
  done

  # 4) معرفات الأدمن
  while :; do
    ADMIN_IDS="$(ask_default "معرّفات الأدمن (أرقام مفصولة بفواصل)" "$(pref ADMIN_IDS)")"
    [[ "$ADMIN_IDS" =~ ^[0-9]+(,[0-9]+)*$ ]] && [[ "$ADMIN_IDS" != "123456789" ]] && break
    bad "أرقام فقط مفصولة بفواصل — والقيمة 123456789 الافتراضية ممنوعة"
  done

  # 5) قناة التقارير — تحقق حي برسالة فعلية (يكشف: chat not found / البوت ليس مشرفاً)
  while :; do
    CH_ID="$(ask_default "معرف قناة تقارير النسخ الاحتياطي (يبدأ بـ -100… والبوت مشرف فيها)" "$(pref ADMIN_REPORT_CHANNEL_ID)")"
    [[ "$CH_ID" =~ ^-?[0-9]+$ ]] || { bad "رقم فقط (قنوات تبدأ بـ -100)"; continue; }
    echo "  … إرسال رسالة فحص إلى القناة …"
    local code desc
    code="$(curl -s -o /tmp/tg_send.json -w "%{http_code}" --max-time 20 \
      -d "chat_id=${CH_ID}" --data-urlencode "text=✅ رسالة فحص من bootstrap — يمكن حذفها" \
      "${TELEGRAM_API}/bot${BOT_TOKEN}/sendMessage")"
    if [[ "$code" == "200" ]]; then
      ok "القناة تعمل والبوت مشرف فيها — وصلتك رسالة الفحص"
      break
    fi
    desc="$(python3 -c 'import json;print(json.load(open("/tmp/tg_send.json")).get("description",""))' 2>/dev/null || true)"
    if [[ "$code" == "400" || "$desc" == *"chat not found"* ]]; then
      bad "القناة غير موجودة لهذا البوت (chat not found). أضف البوت إلى القناة كعضو ثم ارفعه مشرفاً، وتأكد من نسخ المعرف بصيغة -100…"
    elif [[ "$code" == "403" ]]; then
      bad "البوت ليس لديه صلاحية الإرسال في القناة. ارفعه مشرفاً (Admin) في إعدادات القناة"
    else
      bad "فشل الإرسال (HTTP ${code} ${desc})"
    fi
  done
  rm -f /tmp/tg_send.json

  # 6) قناة السجلات (افتراضياً نفس قناة التقارير)
  LOG_CH="$(ask_default "معرف قناة السجلات (Enter = نفس قناة التقارير)" "$(pref LOG_CHANNEL_ID || echo "$CH_ID")")"
  [[ "$LOG_CH" =~ ^-?[0-9]+$ ]] || LOG_CH="$CH_ID"

  # 7) السحابة
  CLOUD_ON="$(ask_default "تفعيل النسخ إلى التخزين السحابي الآن؟ (y/N)" "$(pref CLOUD_ENABLED || echo n)")"
  local C_AK="" C_SK="" C_EP="" C_PATH=""
  if [[ "$CLOUD_ON" == "y" || "$CLOUD_ON" == "Y" ]]; then
    while :; do
      C_EP="$(ask_default "عنوان الـ endpoint (مثال MinIO: https://minio.example.com:9000)" "$(pref CLOUD_ENDPOINT)")"
      [[ "$C_EP" =~ ^https?:// ]] || { bad "يجب أن يبدأ بـ http:// أو https://"; continue; }
      # مفاتيح الوصول السرية: تُملأ صامتة من env.customer إن وُجدت، وإلا تُسأل مخفية.
      # القيمة لا تُطبع ولا تُسجَّل أبداً (pref يقرأ فقط، ask_secret يخفي الإدخال).
      C_AK="$(pref CLOUD_ACCESS_KEY)"
      [[ -z "$C_AK" ]] && C_AK="$(ask_secret "مفتاح الوصول ACCESS_KEY_ID")"
      C_SK="$(pref CLOUD_SECRET_KEY)"
      [[ -z "$C_SK" ]] && C_SK="$(ask_secret "المفتاح السري SECRET_ACCESS_KEY")"
      # [phase-2.T2.3] المسار الافتراضي يحمل معرف النشر (قاعدة العزل) + مقطع backups
      C_PATH="$(ask_default "المسار الكامل (مثال: offsite:shopbot-backups/${DEPLOYMENT_ID}/backups)" "$(pref CLOUD_PATH || echo "offsite:shopbot-backups/${DEPLOYMENT_ID}/backups")")"
      [[ -n "$C_AK" && -n "$C_SK" && -n "$C_PATH" ]] && break
      bad "كل قيم السحابة مطلوبة"
    done
    echo "  … اختبار الاتصال بالتخزين (سيجري الفحص العميق داخل doctor عبر rclone) …"
    ok "قيم السحابة مكتملة — سيُختبر الاتصال في doctor"
  fi

  head "المرحلة 3/4 — توليد الأسرار وكتابة .env"
  write_env "$DEPLOYMENT_ID" "$CUSTOMER_LABEL" "$BOT_TOKEN" "$ADMIN_IDS" "$CH_ID" "$LOG_CH" \
            "$([[ "$CLOUD_ON" == "y" || "$CLOUD_ON" == "Y" ]] && echo true || echo false)" \
            "$C_EP" "$C_AK" "$C_SK" "$C_PATH"
  chmod 600 "$ENV_FILE"
  ok "كُتب ${ENV_FILE} بصلاحية 600"

  head "المرحلة 4/4 — البطاقة والخطوة التالية"
  cat <<CARD

  ─────────────────────────────────────────────
  بطاقة الإعداد — ${DEPLOYMENT_ID}
  ─────────────────────────────────────────────
  المتجر          : ${CUSTOMER_LABEL:-(بدون اسم)}
  البوت           : تم التحقق من التوكن بنجاح
  قناة التقارير   : ${CH_ID} (تم اختبار الإرسال فعلياً)
  السحابة         : $([[ "$CLOUD_ON" == "y" || "$CLOUD_ON" == "Y" ]] && echo "مفعلة — ${C_PATH}" || echo "معطلة (النسخ إلى تيليجرام فقط)")
  الأسرار         : وُلّد ما كان ناقصاً محلياً (لا تُطبع القيم أبداً)
  ─────────────────────────────────────────────
  الخطوة التالية:
    إن كانت البنية غير مرفوعة:  sudo bash ops/provision/new_deployment.sh ...
    ثم شغّل الحاويات، وبعدها:     bash bootstrap.sh doctor
CARD
}

ask_default() { # السؤال + القيمة الافتراضية
  local q="$1" def="$2" a
  [[ -n "$def" ]] && q="${q} [${def}]"
  read -r -p "  ${C_B}?${C_0} ${q}: " a
  a="${a:-$def}"
  printf '%s' "$a"
}
ask_secret() {
  local a
  read -r -s -p "  ${C_B}?${C_0} $1: " a; echo >&2
  printf '%s' "$a"
}

# كتابة/دمج .env — python3 يتكفل بالدمج الآمن وتوليد الناقص
write_env() {
  python3 - "$ENV_FILE" "$ENV_EXAMPLE" "$@" <<'PY'
import os, sys, secrets, base64
env_path, example_path = sys.argv[1], sys.argv[2]
(depl, label, token, admins, ch, log_ch, cloud_on, c_ep, c_ak, c_sk, c_path) = sys.argv[3:14]

def gen_password(n=28):
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(n))

def gen_fernet():
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()

def gen_hex(n=32):
    return secrets.token_hex(n)

overrides = {
    "DEPLOYMENT_ID": depl,
    "CUSTOMER_LABEL": label,
    "BOT_TOKEN": token,
    "ADMIN_IDS": admins,
    "ADMIN_REPORT_CHANNEL_ID": ch,
    "LOG_CHANNEL_ID": log_ch,
    "POSTGRES_HOST": "db2",
    "REDIS_HOST": "redis2",
    "BACKUP_CLOUD_ENABLED": cloud_on,
}
if cloud_on == "true":
    overrides.update({
        "RCLONE_CONFIG_OFFSITE_TYPE": "s3",
        "RCLONE_CONFIG_OFFSITE_PROVIDER": "Minio",
        "RCLONE_CONFIG_OFFSITE_ENDPOINT": c_ep,
        "RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID": c_ak,
        "RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY": c_sk,
        "BACKUP_CLOUD_PATH": c_path,
    })

# ابدأ من .env القائم إن وجد، وإلا من المثال
src = env_path if os.path.exists(env_path) else example_path
lines = open(src, encoding="utf-8").read().splitlines()
existing = {}
order = []
for ln in lines:
    s = ln.strip()
    if s and not s.startswith("#") and "=" in s:
        k, v = s.split("=", 1)
        k = k.strip()
        existing[k] = v
        order.append(k)

def ensure(k, gen):
    if k not in existing or not existing[k].strip():
        existing[k] = gen()
        order.append(k)

# أسرار تولّد فقط عند غيابها (idempotent)
ensure("POSTGRES_USER", lambda: "shopbot")
ensure("POSTGRES_DB", lambda: "shopbot")
ensure("POSTGRES_PASSWORD", gen_password)
ensure("REDIS_PASSWORD", gen_password)
ensure("GRAFANA_PASSWORD", lambda: gen_password(20))
ensure("HEALTH_API_KEY", lambda: gen_hex(24))
ensure("PG_MONITOR_USER", lambda: "bot_monitor")
ensure("PG_MONITOR_PASSWORD", lambda: gen_hex(16))
ensure("WEBHOOK_SECRET", lambda: gen_hex(24))
ensure("ENCRYPTION_KEY", gen_fernet)
if not existing.get("ENCRYPTION_KEYS", "").strip():
    if "ENCRYPTION_KEYS" not in existing:
        order.append("ENCRYPTION_KEYS")
    existing["ENCRYPTION_KEYS"] = gen_fernet() + "," + gen_fernet()
ensure("DRILL_DB", lambda: "shopbot_drill")
ensure("RESTORE_RATE_LIMIT_MINUTES", lambda: "10")

for k, v in overrides.items():
    if k not in existing:
        order.append(k)
    existing[k] = v

out = ["# .env — كتبه bootstrap.sh بتاريخ " + __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"),
       "# القيم السرية لا تُطبع ولا تُرسل عبر تيليجرام. صلاحية الملف يجب أن تبقى 600."]
seen = set()
for k in order:
    if k in seen:
        continue
    seen.add(k)
    out.append(f"{k}={existing[k]}")
open(env_path, "w", encoding="utf-8").write("\n".join(out) + "\n")
os.chmod(env_path, 0o600)
print("   مفاتيح نهائية:", len(seen))
PY
}

# ============================================================================
#  doctor — الفحص الذاتي الشامل
# ============================================================================
FAILS=0; WARNS=0; PASSES=0
pass_inc() { PASSES=$((PASSES+1)); }
fail_inc() { FAILS=$((FAILS+1)); }
warn_inc() { WARNS=$((WARNS+1)); }

do_doctor() {
  head "الفحص الذاتي الشامل — $(date '+%Y-%m-%d %H:%M')"
  [[ -f "$ENV_FILE" ]] || die "لا يوجد .env — شغّل: bash bootstrap.sh init أولاً"

  # 1) اكتمال المفاتيح الحرجة
  echo "[1/12] ملف البيئة والمفاتيح الحرجة"
  local perms; perms="$(stat -c '%a' "$ENV_FILE")"
  if [[ "$perms" == "600" || "$perms" == "400" ]]; then ok "صلاحية .env = ${perms}"; pass_inc
  else bad "صلاحية .env = ${perms} (المطلوب 600) — صحّح: chmod 600 .env"; fail_inc; fi
  local missing=0
  for k in BOT_TOKEN ENCRYPTION_KEY POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB \
           ADMIN_IDS ADMIN_REPORT_CHANNEL_ID GRAFANA_PASSWORD PG_MONITOR_PASSWORD \
           BACKUP_GPG_RECIPIENT BACKUP_SIGNING_KEYID DEPLOYMENT_ID; do
    v="$(env_get "$k" "$ENV_FILE")" || v=""
    if [[ -z "$v" || "$v" == "0" ]]; then bad "المتغير ${k} فارغ أو صفري"; missing=1; fi
  done
  if [[ "$missing" == "0" ]]; then ok "كل المفاتيح الحرجة موجودة"; pass_inc; else fail_inc; fi
  if [[ "$(env_get ADMIN_IDS "$ENV_FILE")" == "123456789" ]]; then
    bad "ADMIN_IDS ما يزال القيمة الافتراضية 123456789"; fail_inc; fi

  # 2) قاعدة السحابة
  echo "[2/12] اتساق إعداد السحابة"
  if [[ "$(env_get BACKUP_CLOUD_ENABLED "$ENV_FILE")" == "true" ]]; then
    local cmiss=0
    for k in RCLONE_CONFIG_OFFSITE_TYPE RCLONE_CONFIG_OFFSITE_PROVIDER \
             RCLONE_CONFIG_OFFSITE_ENDPOINT RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID \
             RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY BACKUP_CLOUD_PATH; do
      [[ -n "$(env_get "$k" "$ENV_FILE" || true)" ]] || { bad "مفعلة دون ${k}"; cmiss=1; }
    done
    # فحص المزود: يجب أن يكون إحدى القيم المعروفة (مطابقة .env.example)
    local prov; prov="$(env_get RCLONE_CONFIG_OFFSITE_PROVIDER "$ENV_FILE" || true)"
    case "$prov" in
      Minio|Cloudflare|Other|AWS) [[ "$cmiss" == "0" ]] && ok "مزود السحابة: ${prov}";;
      *) bad "RCLONE_CONFIG_OFFSITE_PROVIDER='${prov:-(فارغ)}' ليس Minio/Cloudflare/Other/AWS"; cmiss=1;;
    esac
    [[ "$cmiss" == "0" ]] && { ok "مفاتيح السحابة مكتملة"; pass_inc; } || fail_inc
  else
    ok "السحابة معطلة عمداً (النسخ إلى تيليجرام فقط)"; pass_inc
  fi

  # 3) compose سليم
  echo "[3/12] ملف التشغيل"
  if compose -f "$COMPOSE_FILE" config -q >/dev/null 2>&1; then ok "docker compose config صالح"; pass_inc
  else bad "docker compose config فشل — راجع ملف yaml"; fail_inc; fi

  # 4) الحاويات وصحتها
  echo "[4/12] الحاويات الأربع"
  for c in "$C_DB" "$C_REDIS" "$C_BACKUP" "$C_BOT"; do
    st="$(docker inspect -f '{{.State.Status}}' "$c" 2>/dev/null || echo missing)"
    h="$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null || echo none)"
    if [[ "$st" == "running" ]]; then
      if [[ "$h" == "none" || "$h" == "healthy" ]]; then ok "${c}: running (${h})"; pass_inc
      else bad "${c}: running لكن الحالة ${h}"; fail_inc; fi
    else bad "${c}: ${st} — شغّل: docker compose up -d"; fail_inc; fi
  done

  # 5) قاعدة البيانات والترحيلات
  echo "[5/12] قاعدة البيانات"
  PGU="$(env_get POSTGRES_USER "$ENV_FILE")"; PGD="$(env_get POSTGRES_DB "$ENV_FILE")"
  if dexec "$C_DB" pg_isready -U "$PGU" -d "$PGD" >/dev/null 2>&1; then ok "pg_isready يعمل"; pass_inc
  else bad "القاعدة لا تجيب — docker logs ${C_DB}"; fail_inc; fi
  local mig
  mig="$(dexec "$C_DB" psql -U "$PGU" -d "$PGD" -tAc "select count(*) from schema_migrations" 2>/dev/null || echo -1)"
  if [[ "$mig" =~ ^[0-9]+$ ]] && [[ "$mig" -gt 0 ]]; then ok "schema_migrations فيها ${mig} ترحيلاً"; pass_inc
  else bad "جدول schema_migrations غير مقروء (${mig}) — نفّذ ترحيلات القاعدة"; fail_inc; fi

  # 6) تيليجرام حياً
  echo "[6/12] تيليجرام والقناة"
  local resp
  resp="$(tg getMe)"
  if printf '%s' "$resp" | python3 -c 'import sys,json; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)' 2>/dev/null; then
    local un; un="$(printf '%s' "$resp" | python3 -c 'import sys,json; print("@"+json.load(sys.stdin)["result"]["username"])' 2>/dev/null)"
    ok "getMe ناجح (${un})"; pass_inc
  else bad "getMe فشل — التوكن غير صالح أو لا إنترنت"; fail_inc; fi
  local chid code
  chid="$(env_get ADMIN_REPORT_CHANNEL_ID "$ENV_FILE")"
  code="$(curl -s -o /tmp/tg_doc.json -w "%{http_code}" --max-time 20 -d "chat_id=${chid}" \
    --data-urlencode "text=🔧 doctor: فحص القناة ($(date '+%H:%M'))" \
    "${TELEGRAM_API}/bot$(env_get BOT_TOKEN "$ENV_FILE")/sendMessage")"
  if [[ "$code" == "200" ]]; then ok "إرسال القناة يعمل (HTTP 200)"; pass_inc
  else bad "فشل الإرسال للقناة (HTTP ${code}) — تأكد أن البوت مشرف فيها"; fail_inc; fi
  rm -f /tmp/tg_doc.json

  # 7) GPG بدورة تشفير وفك فعلية
  echo "[7/12] مفتاح GPG ودورة التشفير"
  local rec; rec="$(env_get BACKUP_GPG_RECIPIENT "$ENV_FILE")"
  if dexec "$C_BACKUP" gpg --homedir /gnupg --list-keys "$rec" >/dev/null 2>&1; then
    ok "مفتاح المستلم ${rec} موجود في /gnupg"; pass_inc
    if dexec "$C_BACKUP" sh -c "echo doctor-roundtrip | gpg --homedir /gnupg --batch --yes -e -r '$rec' | gpg --homedir /gnupg --batch --yes -d" 2>/dev/null | grep -q doctor-roundtrip; then
      ok "دورة تشفير→فك التشفير تنجح"; pass_inc
    else bad "فشل فك التشفير — المفتاح الخاص غير قابل للاستخدام داخل الحاوية"; fail_inc; fi
  else bad "مفتاح GPG غير موجود — راجع runbook مفاتيح النسخ"; fail_inc; fi

  # 8) صلاحيات backup_cmds من الحاويتين
  echo "[8/12] مجلد الأوامر المشترك backup_cmds"
  if dexec "$C_BOT" python3 -c "open('/backup_cmds/.dr_bot','w').write('x')" 2>/dev/null; then pass_inc; ok "البوت يكتب في backup_cmds"
  else bad "البوت لا يستطيع الكتابة في backup_cmds (تعارض ملكية — بند 0.4)"; fail_inc; fi
  if dexec "$C_BACKUP" sh -c 'test -w /backup_cmds' 2>/dev/null; then pass_inc; ok "sidecar النسخ يكتب في backup_cmds"
  else bad "sidecar النسخ لا يكتب في backup_cmds"; fail_inc; fi
  dexec "$C_BOT" rm -f /backup_cmds/.dr_bot 2>/dev/null || true

  # 9) نسخة يدوية كاملة عبر الsidecar
  echo "[9/12] نسخة احتياطية يدوية (قد تستغرق دقيقة)"
  local layout bsh
  layout="$(dexec "$C_BACKUP" sh -c 'test -f /ops/backup.sh && echo old || echo new' 2>/dev/null || echo "?")"
  if [[ "$layout" == "old" ]]; then bsh="/ops/backup.sh"; else bsh="/ops/backup/backup.sh"; fi
  if dexec "$C_BACKUP" bash "$bsh" --tier manual --triggered-by bootstrap:doctor >/tmp/backup_run.log 2>&1; then
    # اقرأ backup_state.json مرة واحدة واعرض الحالة والأهداف الكاملة (telegram/cloud).
    local state_json
    state_json="$(dexec "$C_BACKUP" sh -c 'cat /backups/backup_state.json 2>/dev/null' || true)"
    local st art tg_t tg_c
    st="$(printf '%s' "$state_json" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("last_status","?"))' 2>/dev/null || echo "?")"
    art="$(printf '%s' "$state_json" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("last_artifact","?"))' 2>/dev/null || echo "?")"
    tg_t="$(printf '%s' "$state_json" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("targets",{}).get("telegram","?"))' 2>/dev/null || echo "?")"
    tg_c="$(printf '%s' "$state_json" | python3 -c 'import sys,json;print(json.load(sys.stdin).get("targets",{}).get("cloud","?"))' 2>/dev/null || echo "?")"
    if [[ "$st" == "ok" || "$st" == "ok-with-warning" ]]; then
      ok "النسخة اليدوية ${st}: ${art}"
      ok "الأهداف: telegram=${tg_t}  cloud=${tg_c}"
      pass_inc
    else
      bad "النسخة انتهت بحالة ${st} — راجع /tmp/backup_run.log وحالة الأهداف في backup_state.json"
      bad "الأهداف: telegram=${tg_t}  cloud=${tg_c}"
      fail_inc
    fi
  else
    bad "فشل تشغيل backup.sh — أول أسطر السجل:"; sed -n '1,6p' /tmp/backup_run.log 2>/dev/null; fail_inc
  fi

  # 10) دريل استعادة إلى قاعدة الفحص
  echo "[10/12] دريل الاستعادة (قاعدة ${DRILL_DB_NAME:-shopbot_drill} المؤقتة)"
  local dsh
  if [[ "$layout" == "old" ]]; then dsh="/ops/restore_drill.sh"; else dsh="/ops/backup/restore_drill.sh"; fi
  if dexec "$C_BACKUP" bash "$dsh" >/tmp/drill_run.log 2>&1; then
    local dst
    dst="$(dexec "$C_BACKUP" sh -c 'cat /backups/drill_state.json 2>/dev/null' | python3 -c 'import sys,json;print(json.load(sys.stdin).get("last_status","?"))' 2>/dev/null || echo "?")"
    if [[ "$dst" == "ok" ]]; then ok "دريل الاستعادة ناجح — النسخ قابلة للاستعادة فعلاً"; pass_inc
    else bad "حالة الدريل: ${dst} — راجع /tmp/drill_run.log"; fail_inc; fi
  else
    warn "تعذر تشغيل الدريل الآن (راجع /tmp/drill_run.log) — لا يمنع التسليم لكنه يجب أن يخضر قبل بوابة G0"; warn_inc
  fi

  # 11) نسخة الخزينة من مفتاح النسخ المشفّر (طبقة 1 من خطة الحفظ) [phase-2.T2.2]
  # يبحث عن النسخة المشفّرة من مفتاح GPG الخاص بهذا النشر في مسار قابل للتهيئة
  # عبر KEY_ESCROW_HINT في .env (الافتراضي /root/key-escrow/backup-key-<DEPLOYMENT_ID>.gpg).
  # الغياب تحذير أصفر لا فشل: النسخ تعمل، لكن ضياع السيرفر وحده = فقدان النسخ كلها.
  # [PHASE_2 / P2.4] عند الوجود يضاف فحص الحداثة: عمر النسخة ≤ آخر نسخة ناجحة
  # + KEY_ESCROW_MAX_LAG_DAYS (منطق الحداثة داخل الكتلة أدناه).
  echo "[11/12] نسخة الخزينة (key escrow)"
  local escrow depl_id
  depl_id="$(env_get DEPLOYMENT_ID "$ENV_FILE")"
  escrow="$(env_get KEY_ESCROW_HINT "$ENV_FILE" || true)"
  # مسار فارغ/غائب → الافتراضي (لا انفجار)
  [[ -n "$escrow" ]] || escrow="/root/key-escrow/backup-key-${depl_id}.gpg"
  local e_checked=0 e_exists=0 _sudo_out _sudo_rc
  if [[ -f "$escrow" ]]; then
    e_exists=1; e_checked=1
  elif [[ -r "$(dirname "$escrow")" ]]; then
    # الدليل الأب مقروء لجلسة التشغيل → غياب الملف حاسم مباشرة (لا حاجة لـsudo)
    e_checked=1; e_exists=0
  else
    # الدليل الأب غير مقروء (مثل /root/ لغير الجذر) — نجرّب sudo -n (بلا كلمة
    # مرور). نفرّق بدقة: rc=0 موجودة، rc=1 بلا شكوى كلمة مرور = غياب مؤكَّد،
    # وما سواهما (كلمة مرور مطلوبة / sudo غائب) = تعذّر التحقق.
    # ممنوع إظهار أحمر كاذب أو أخضر كاذب.
    _sudo_out="$(sudo -n test -f "$escrow" 2>&1)"; _sudo_rc=$?
    if [[ "$_sudo_rc" -eq 0 ]]; then
      e_exists=1; e_checked=1
    elif [[ "$_sudo_rc" -eq 1 ]] && ! printf '%s' "$_sudo_out" | grep -qi "password"; then
      e_checked=1; e_exists=0
    else
      e_checked=0
    fi
  fi
  if (( e_checked )); then
    if (( e_exists )); then
      local emod e_epoch e_last e_margin e_verdict
      emod="$(stat -c %y "$escrow" 2>/dev/null | cut -d' ' -f1 || true)"
      [[ -n "$emod" ]] || emod="$(sudo -n stat -c %y "$escrow" 2>/dev/null | cut -d' ' -f1 || true)"
      ok "نسخة الخزينة موجودة (${escrow} — تاريخ التعديل ${emod:-غير معروف})"; pass_inc
      # [PHASE_2 / P2.4] الحداثة: عمر نسخة الخزينة ≤ آخر نسخة ناجحة + هامش
      # معلن (KEY_ESCROW_MAX_LAG_DAYS، افتراضي 30). النتيجة تحذير أصفر دائماً
      # لا فشل — خزينة جديدة التجهيز خضراء بعد أول تصدير، وحداثة النسخة لا
      # تعني شيئاً قبل أول نسخة ناجحة أصلاً. المفتاح لا يتدور كثيراً، لذا
      # الهامش سخي عمداً: تجاوزه يعني «أعد التصدير» (رخيص) لا «خطر فوري».
      e_epoch="$(stat -c %Y "$escrow" 2>/dev/null || sudo -n stat -c %Y "$escrow" 2>/dev/null || true)"
      e_last="$(dexec "$C_BACKUP" sh -c 'cat /backups/backup_state.json 2>/dev/null' \
        | grep -o '"last_success":"[^"]*"' 2>/dev/null | head -1 | cut -d'"' -f4 || true)"
      e_margin="$(env_get KEY_ESCROW_MAX_LAG_DAYS "$ENV_FILE" || true)"
      [[ "$e_margin" =~ ^[0-9]+$ ]] || e_margin=30
      if [[ -n "$e_epoch" && "$e_epoch" =~ ^[0-9]+$ ]]; then
        # python3 موجود على المضيف (استُخدم أعلاه في فحص 6 و9) — المقارنة
        # الزمنية هنا أسلم من أي حساب تواريخ في bash
        e_verdict="$(python3 - "$e_epoch" "${e_last:-}" "$e_margin" <<'PYEOF' 2>/dev/null || true
import sys
try:
    from datetime import datetime, timezone
    esc = int(sys.argv[1]); last = sys.argv[2] or ""; margin = int(sys.argv[3]) * 86400
    if not last:
        print("no-success"); raise SystemExit
    ls = int(datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
    print("fresh" if esc >= ls - margin else "stale")
except Exception:
    print("unknown")
PYEOF
)"
        case "$e_verdict" in
          fresh)
            ok "نسخة الخزينة حديثة (ضمن هامش ${e_margin} يوم من آخر نسخة ناجحة)"; pass_inc ;;
          stale)
            warn "نسخة الخزينة أقدم من آخر نسخة ناجحة بأكثر من ${e_margin} يوم — أعد التصدير: sudo bash ops/cloud/key_escrow.sh (واحفظ العبارة الجديدة خارج السيرفر)"; warn_inc ;;
          no-success)
            ok "لا نسخة ناجحة مسجلة بعد — حداثة الخزينة تصبح ذات معنى بعد أول نسخة (نشر جديد: أخضر)"; pass_inc ;;
          *)
            warn "تعذر تقدير حداثة نسخة الخزينة — لا يمنع التسليم؛ أعد التصدير إن شككت: ops/cloud/key_escrow.sh"; warn_inc ;;
        esac
      fi
    else
      warn "لا نسخة خزينة لمفتاح هذا النشر — نفّذ خطوة التصدير في دليل التشغيل؛ ضياع السيرفر يعني فقدان النسخ كلها"; warn_inc
    fi
  else
    warn "تعذر التحقق — شغّل doctor بصلاحيات sudo للتحقق من الخزينة (${escrow})"; warn_inc
  fi

  # 12) الموارد
  echo "[12/12] موارد السيرفر"
  local dfree
  dfree="$(df -m --output=avail / | tail -1 | tr -d ' ')"
  if [[ "$dfree" -ge 10240 ]]; then ok "المساحة الحرة: $((dfree/1024))GB"; pass_inc
  else bad "المساحة الحرة $((dfree/1024))GB فقط (المطلوب 10GB+)"; fail_inc; fi
  local ram; ram="$(free -m | awk '/^Mem:/{print $2}')"
  if [[ "${ram:-0}" -ge 1800 ]]; then ok "الذاكرة: ${ram}MB"; pass_inc
  else warn "الذاكرة ${ram}MB — قريبة من الحد الأدنى؛ راقب الاستهلاك الفعلي"; warn_inc; fi

  # الخلاصة
  echo ""
  echo "${C_B}══════════════ الخلاصة ══════════════${C_0}"
  echo "  ناجح: ${C_G}${PASSES}${C_0}   فاشل: ${C_R}${FAILS}${C_0}   تحذير: ${C_Y}${WARNS}${C_0}"
  if [[ "$FAILS" -eq 0 ]]; then
    echo "  ${C_G}المنظومة سليمة — بوابة doctor مفتوحة${C_0}"
    exit 0
  else
    echo "  ${C_R}عالج البنود الفاشلة أعلاه بالترتيب ثم أعد doctor${C_0}"
    exit 1
  fi
}

# ============================================================================
case "${1:-}" in
  init)   do_init ;;
  doctor) do_doctor ;;
  *)
    sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'
    exit 1 ;;
esac
