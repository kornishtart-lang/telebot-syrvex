#!/usr/bin/env bash
# tests/test_bootstrap.sh — اختبار تكامل خفيف لـ bootstrap.sh (PHASE_1 T1.4)
# يتحقق بلا سيرفر حقيقي من: سلامة الصياغة، وجود الدالتين do_init/do_doctor،
# وجود سؤال المزود، وعدم تسريب أي قيمة سرّية عبر echo.
set -uo pipefail

# bootstrap.sh يقع في جذر المستودع، وهذا الاختبار في tests/.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BOOT="${REPO_ROOT}/bootstrap.sh"
fails=0

chk() { if eval "$2"; then echo "  ✓ $1"; else echo "  ✗ $1"; fails=$((fails+1)); fi; }

echo "اختبار bootstrap.sh — ${BOOT}"

[[ -f "$BOOT" ]] || { echo "  ✗ bootstrap.sh غير موجود في ${BOOT}"; exit 1; }

# 1) سلامة الصياغة
chk "bash -n bootstrap.sh ينجح" \
   "bash -n '$BOOT' >/dev/null 2>&1"

# 2) الدالتان الأساسيتان موجودتان
chk "do_init معرَّفة" \
   "grep -qE '^[[:space:]]*do_init[[:space:]]*\(\)[[:space:]]*\{' '$BOOT'"
chk "do_doctor معرَّفة" \
   "grep -qE '^[[:space:]]*do_doctor[[:space:]]*\(\)[[:space:]]*\{' '$BOOT'"

# 3) سؤال المزود / التحقق من قيمة المزود موجود
chk "فحص المزود (Minio|Cloudflare|Other|AWS) موجود" \
   "grep -q 'Minio|Cloudflare|Other|AWS' '$BOOT'"

# 4) [phase-2.T2.2] بند الخزينة في doctor + الترقيم الجديد 12 بندًا
chk "بند الخزينة موجود في doctor (نسخة الخزينة)" \
   "grep -q 'نسخة الخزينة' '$BOOT'"
chk "الترقيم الجديد [11/12] و[12/12] صحيح" \
   "grep -q '\[11/12\]' '$BOOT' && grep -q '\[12/12\]' '$BOOT'"
chk "لا بقاء للترقيم القديم [11/11]" \
   "! grep -q '\[11/11\]' '$BOOT'"
chk "عبارة تحذير غياب الخزينة حرفية" \
   "grep -qF 'لا نسخة خزينة لمفتاح هذا النشر — نفّذ خطوة التصدير في دليل التشغيل؛ ضياع السيرفر يعني فقدان النسخ كلها' '$BOOT'"
chk "عبارة تعذر التحقق موجودة" \
   "grep -qF 'تعذر التحقق — شغّل doctor بصلاحيات sudo للتحقق من الخزينة' '$BOOT'"
chk "KEY_ESCROW_HINT موثق في .env.example" \
   "grep -q 'KEY_ESCROW_HINT' '${REPO_ROOT}/.env.example'"

# 4b) [PHASE_2 / P2.4] فحص حداثة الخزينة في doctor — تحذير لا فشل
chk "KEY_ESCROW_MAX_LAG_DAYS موثق في .env.example" \
   "grep -q 'KEY_ESCROW_MAX_LAG_DAYS' '${REPO_ROOT}/.env.example'"
chk "doctor يقرأ KEY_ESCROW_MAX_LAG_DAYS (الحداثة موصولة)" \
   "grep -q 'KEY_ESCROW_MAX_LAG_DAYS' '$BOOT'"
chk "doctor يقارن الخزينة بآخر نسخة ناجحة (last_success)" \
   "grep -q 'last_success' '$BOOT'"
chk "تجاوز الحداثة تحذير أصفر لا فشل (stale → warn)" \
   "grep -qF 'أعد التصدير: sudo bash ops/cloud/key_escrow.sh' '$BOOT'"
chk "حكم الحداثة لا يُخرج أحمر (لا bad في فرع الحداثة)" \
   "! grep -qF 'bad \"نسخة الخزينة أقدم' '$BOOT'"

# 5) لا تسريب لأي قيمة سرّية عبر echo — فحص سطري صارم.
#    نرفض أي سطر يطبع مباشرة BOT_TOKEN أو C_SK (متغيّر المفتاح السري)
#    أو C_AK (مفتاح الوصول) كقيمة، لا كنص ثابت للسؤال.
no_leak=1
while IFS= read -r ln; do
  # echo متبوع بمرجع قيمة سرّية (مع وجود $ قبلها) = تسريب محتمل
  if printf '%s' "$ln" | grep -qE 'echo.*\$\{?BOT_TOKEN\}?|echo.*\$\{?C_SK\}?|echo.*\$\{?C_AK\}?'; then
    echo "  ✗ سطر تسريب محتمل: ${ln}"
    no_leak=0
  fi
done < "$BOOT"
chk "لا يوجد echo لقيمة BOT_TOKEN/C_SK/C_AK" "[ '$no_leak' = '1' ]"

# ملخص عدد صريح للمطابقة مع معيار القبول: | wc -l == 0
leak_count=$(grep -nE 'echo.*\$\{?BOT_TOKEN\}?|echo.*\$\{?C_SK\}?|echo.*\$\{?C_AK\}?' "$BOOT" | wc -l)
echo "  عدد أسطر التسريب المحتملة: ${leak_count} (المتوقع 0)"

echo ""
if [[ "$fails" -eq 0 ]]; then
  echo "النتيجة: كل الفحوص ناجحة"
  exit 0
else
  echo "النتيجة: ${fails} فحص فاشل"
  exit 1
fi
