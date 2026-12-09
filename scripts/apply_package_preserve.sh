#!/usr/bin/env bash
# ═════════════════════════════════════════════════════════════════════════════
# scripts/apply_package_preserve.sh — [V21-DEPLOY]
# تطبيق حزمة إصدار (zip) فوق مستودع قائم مع حماية الأصول الحساسة.
#
# القواعد الملزمة (بند V21-DEPLOY في STATE.md — حادثة MISMATCH 0010/0011):
#   1) .env محميّ دائماً — لا يُستبدل مهما حملت الحزمة.
#   2) ملفات الترحيل الموجودة في المستودع تفوز على نسخ الحزمة (مثل 0010/0011
#      المطابقة لِ checksum القاعدة)؛ الترحيلات الجديدة فقط (0019+ مستقبلاً)
#      تدخل من الحزمة. القاعدة والـ volumes لا تُلمَس إطلاقاً.
#   3) لا تشغيل migrations تلقائياً إطلاقاً — status للفحص فقط، و up قرار
#      يدوي بعد قراءة preflight.
#   4) نفايات الحزم مستثناة: test_store.db · .coverage* · .ruff_cache ·
#      .pytest_cache · __pycache__ · *.pyc · .DS_Store · coverage.xml.
#
# الاستخدام (من جذر مستودع المشروع — حيث main.py):
#   bash scripts/apply_package_preserve.sh <package.zip> [--dry-run] [--rebuild]
#
# مثال:
#   bash scripts/apply_package_preserve.sh telegram-shop-bot-V21-NOVA-PARITY-READY.zip
#   bash scripts/apply_package_preserve.sh pkg.zip --dry-run   # عرض الخطة فقط
#   bash scripts/apply_package_preserve.sh pkg.zip --rebuild   # بناء + إقلاع البوت بعدها
# ═════════════════════════════════════════════════════════════════════════════
set -euo pipefail

DRY_RUN=0
REBUILD=0
PKG=""

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --rebuild) REBUILD=1 ;;
    -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) PKG="$arg" ;;
  esac
done

C_G='\033[1;32m'; C_R='\033[1;31m'; C_Y='\033[1;33m'; C_B='\033[1;36m'; C_0='\033[0m'
ok()   { printf "  ${C_G}[OK]${C_0} %s\n" "$1"; }
bad()  { printf "  ${C_R}[FAIL] %s${C_0}\n" "$1"; }
info() { printf "  ${C_B}[..]${C_0} %s\n" "$1"; }
warn() { printf "  ${C_Y}[WARN] %s${C_0}\n" "$1"; }

# ── 1) شروط مسبقة ────────────────────────────────────────────────────────────
if [[ -z "$PKG" ]]; then
  echo "الاستخدام: bash scripts/apply_package_preserve.sh <package.zip> [--dry-run] [--rebuild]"
  exit 1
fi
if [[ ! -f main.py || ! -f ops/db/migrate.py ]]; then
  bad "شغّل السكربت من جذر مستودع المشروع (يجب أن يوجد main.py و ops/db/migrate.py)."
  exit 1
fi
if [[ ! -f "$PKG" ]]; then
  bad "الحزمة غير موجودة: $PKG"
  exit 1
fi
command -v unzip    >/dev/null 2>&1 || { bad "unzip غير متوفر."; exit 1; }
command -v python3  >/dev/null 2>&1 || { bad "python3 غير متوفر."; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# فاحص حالة الترحيلات (يقرأ status --json ويطبّع الأحكام)
cat > "$WORK/check.py" <<'PY'
import json, sys

mode = sys.argv[1]          # "pre" أو "post"
path = sys.argv[2]
try:
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
except Exception as exc:
    print("READ_ERROR " + str(exc))
    sys.exit(2)

rows = {m["version"]: m for m in d.get("migrations", [])}

if mode == "pre":
    bad = [v for v, m in rows.items() if m.get("checksum_ok") == "MISMATCH"]
    if bad:
        print("PRE_MISMATCH " + " ".join(bad))
        sys.exit(1)
    print("PRE_OK")
else:
    failed = []
    for v in ("0010_sms_orders", "0011_smm_orders"):
        r = rows.get(v)
        if r is None:
            failed.append(v + ": missing")
        elif r.get("state") != "applied":
            failed.append(v + ": state=" + str(r.get("state")))
        elif r.get("checksum_ok") != "ok":
            failed.append(v + ": checksum_ok=" + str(r.get("checksum_ok")))
    if failed:
        print("POST_BROKEN " + " | ".join(failed))
        sys.exit(1)
    pending = [v for v, m in rows.items() if m.get("state") == "pending"]
    print("POST_OK 0010/0011 applied+ok")
    if pending:
        print("PENDING " + " ".join(pending))
PY

run_status() {  # $1 = ملف الإخراج؛ يعيد 0 إن وصل للقاعدة
  python3 ops/db/migrate.py status --json > "$1" 2>/dev/null || return 1
  [[ -s "$1" ]] || return 1
  return 0
}

if [[ "$DRY_RUN" -eq 1 ]]; then info "وضع dry-run: عرض الخطة دون أي تعديل."; fi
info "الحزمة: $PKG"

# ── 2) فك الحزمة إلى مجلد مؤقت ─────────────────────────────────────────────
unzip -q "$PKG" -d "$WORK/pkg"
if [[ -d "$WORK/pkg/telegram-shop-bot" ]]; then
  SRC="$WORK/pkg/telegram-shop-bot"
else
  SRC="$WORK/pkg"
fi
PKG_FILES_TOTAL="$(find "$SRC" -type f | wc -l)"
ok "فُكَّت الحزمة ($PKG_FILES_TOTAL ملفاً)."

# ── 3) فحص الترحيلات قبل التطبيق (رفض إن وُجد MISMATCH قائم) ─────────────────
if run_status "$WORK/pre.json"; then
  if PRE_LINE="$(python3 "$WORK/check.py" pre "$WORK/pre.json" 2>&1)"; then
    ok "قبل التطبيق: كل الترحيلات المطبَّقة checksum-ok."
  else
    bad "المستودع الحالي فيه MISMATCH قبل التطبيق: $PRE_LINE"
    bad "أصلح المستودع أولاً (استرجاع النسخة المطابقة لـ checksum القاعدة — كما في commit 729ce77 — أو rebaseline بعد تحقق يدوي) ثم أعد السكربت."
    exit 2
  fi
else
  warn "تعذر قراءة حالة الترحيلات (القاعدة غير متاحة من هنا؟) — المواصلة بقواعد الحماية على مستوى الملفات؛ تحقق يدوياً بعد التطبيق: python3 ops/db/migrate.py status"
fi

# ── 4) التطبيق مع قواعد الحماية ──────────────────────────────────────────────
NEW=0; UPDATED=0; UNCHANGED=0
PRES_MIG=(); EXCLUDED=()

while IFS= read -r -d '' f; do
  rel="${f#"$SRC"/}"

  # نفايات الحزم — مستثناة دائماً (ملحوظة: .coveragerc ملف مشروع قائم — ليس
  # نفاية؛ المستثنى هو بيانات التغطية .coverage و .coverage.* فقط)
  case "$rel" in
    test_store.db|*/test_store.db|coverage.xml|*/coverage.xml|\
    .coverage|.coverage.*|*/.coverage|*/.coverage.*|\
    .ruff_cache/*|*/.ruff_cache/*|\
    .pytest_cache/*|*/.pytest_cache/*|\
    __pycache__/*|*/__pycache__/*|\
    *.pyc|.DS_Store)
      EXCLUDED+=("$rel"); continue ;;
  esac

  # .env محميّ دائماً
  [[ "$rel" == ".env" ]] && continue

  # ترحيل موجود أصلاً في المستودع → نسخة المستودع تفوز
  if [[ "$rel" == ops/db/migrations/* ]] && [[ -f "$rel" ]]; then
    PRES_MIG+=("$rel")
    continue
  fi

  if [[ -f "$rel" ]]; then
    if cmp -s "$f" "$rel"; then
      UNCHANGED=$((UNCHANGED + 1))
    else
      UPDATED=$((UPDATED + 1))
      if [[ "$DRY_RUN" -eq 0 ]]; then mkdir -p "$(dirname "$rel")"; cp -p "$f" "$rel"; fi
    fi
  else
    NEW=$((NEW + 1))
    if [[ "$DRY_RUN" -eq 0 ]]; then mkdir -p "$(dirname "$rel")"; cp -p "$f" "$rel"; fi
  fi
done < <(find "$SRC" -type f -print0 | sort -z)

echo ""
echo "──────── النتيجة ────────"
ok "ملفات محدَّثة: $UPDATED · جديدة: $NEW · متطابقة بلا تغيير: $UNCHANGED"
if [[ ${#PRES_MIG[@]} -gt 0 ]]; then
  info "ترحيلات محفوظة بنسخة المستودع (لا تُستبدل أبداً):"
  printf '    %s\n' "${PRES_MIG[@]}"
fi
if [[ ${#EXCLUDED[@]} -gt 0 ]]; then
  info "نفايات مستثناة من الحزمة:"
  printf '    %s\n' "${EXCLUDED[@]}"
fi
[[ -f .env ]] && ok ".env موجود في المستودع ولم يُمَسّ."

# ── 5) تحقق ما بعد التطبيق: 0010/0011 يجب أن تظل applied / ok ────────────────
echo ""
if run_status "$WORK/post.json"; then
  if POST_LINE="$(python3 "$WORK/check.py" post "$WORK/post.json" 2>&1)"; then
    ok "بعد التطبيق: 0010_sms_orders و 0011_smm_orders = applied + ok (كما بعد 729ce77)."
    echo "$POST_LINE" | grep -q "^PENDING" && warn "$POST_LINE (ترحيلات معلّقة — لن تُشغَّل تلقائياً؛ اقرأ preflight وطبّق يدوياً إن قصدتها)" || true
  else
    bad "فشل تحقق ما بعد التطبيق: $POST_LINE"
    bad "لا تُبنَ النسخة قبل حل هذا — راجع ops/db/migrate.py status و ops/db/migrate.py preflight."
    exit 2
  fi
else
  warn "تعذر الفحص بعد التطبيق (القاعدة غير متاحة). تحقق يدوياً فور توفرها:"
  info "  python3 ops/db/migrate.py status   # يجب أن يظهر 0010 و0011: applied  ok"
fi

if [[ -f ops/db/migrations/0010_sms_orders.sql ]]; then
  info "SHA256 للنسختين المحفوظتين في المستودع (قارنهما مباشرة بـ schema_migrations.checksum):"
  sha256sum ops/db/migrations/0010_sms_orders.sql ops/db/migrations/0011_smm_orders.sql | sed 's/^/    /'
fi

# ── 6) لا تشغيل تلقائي لأي ترحيل — تذكير صريح ────────────────────────────────
info "لم يُشغَّل أي migration ولن يُشغَّل تلقائياً (up يدوي بعد preflight فقط إن قصدت ترحيلاً جديداً)."

# ── 7) إعادة البناء والإقلاع (اختياري) ────────────────────────────────────────
if [[ "$REBUILD" -eq 1 && "$DRY_RUN" -eq 0 ]]; then
  echo ""
  info "إعادة بناء البوت وإقلاعه…"
  docker compose build --no-cache bot
  docker compose up -d --force-recreate bot
  docker compose ps bot
  info "آخر 150 سطراً من اللوغات (ابحث عن Traceback):"
  docker compose logs --tail=150 bot
fi

# ── 8) الخلاصة والخطوات التالية ──────────────────────────────────────────────
echo ""
echo "──────── الخطوات التالية (يدوية، بترتيبها) ────────"
echo "  1) git status --short                      # راجع ما تغيّر"
echo "  2) git add -A && git commit -m \"Apply V21 (preserved .env + applied migrations 0010/0011)\""
echo "  3) git push                                # إن كنت تعمل عبر مستودع بعيد"
if [[ "$REBUILD" -eq 0 ]]; then
  echo "  4) docker compose build --no-cache bot && docker compose up -d --force-recreate bot"
  echo "  5) python3 ops/db/migrate.py status        # 0010 و0011: applied  ok"
  echo "  6) docker compose logs --tail=150 bot      # لا Traceback"
fi
ok "انتهى السكربت."
