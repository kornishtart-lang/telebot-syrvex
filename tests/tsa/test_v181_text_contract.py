"""tests/tsa/test_v181_text_contract.py — [V18.1 / PHASE_F5 / F5-6+F5-7]
الحارس الدائم لعقد نصوص رحلتي الإيداع والشحن (استبدال A-6 — قرارات
المالك F-O3/F-O4): موجز، صادق، ديناميكي.

يمنع عودة الأنماط الملغاة كلها (خطة F5-6):
  1. لا «بصورة الإيصال» في نصوص الإيداع التلقائي (الوعد الكاذب — عطل 3).
  2. لا أرقام ل.س صلبة بخانات ≥ 5 في مفاتيح رحلة المبالغ (يلتقط 50000
     وأخواتها — الأمثلة ديناميكية {example} حصراً بقرار F-O3).
  3. وجود «تحويل كاش» + «دفع لحساب» في تعليمات سيريتيل (ar/en) — التوجيه
     الحاسم الحرفي بقرار F-O4.
  4. لا ترقيم «الخطوة X من Y» في أي نص رحلة (كان بلا قاعدة أصلاً).
  5. [F5-7 — الخصوصية د-17] لا رقم سيريتيل حقيقياً (09xxxxxxxx) في أي
     نص موجه للزبون.
  6. وعد المحاولات الثلاث يطابق السلوك الفعلي (إغلاق تلقائي — F-2).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2] / "utils" / "locales"

# مفاتيح رحلة الإيداع والشحن الموجهة للزبون (عائلتا العقد)
JOURNEY_PREFIXES = ("tsa_dep_", "rech_")
# استثناء موثق: مثال رقم العملية (9 خانات) في شاشات إدخال الرقم — ليس مبلغاً
# [V19/PHASE_5/D-10 — تحديث التوقع بإسناد O-1] مثال رقم العملية 288100001
# حرفي من قالب الخطة (البند ب) في المفتاحين — ليس مبلغ ل.س صلباً.
HARD_NUMBER_ALLOWLIST = {
    "tsa_dep_enter_tx",       # مثال رقم العملية 288100001 (ليس مبلغ ل.س)
    "tsa_dep_card_tx_hint",   # [V19] مثال رقم العملية في بطاقة D-8 (ليس مبلغاً)
}


def _load(lang: str) -> dict:
    return json.loads((_ROOT / f"{lang}.json").read_text(encoding="utf-8"))


def _journey_keys(lang: str):
    data = _load(lang)
    return {k: v for k, v in data.items()
            if k.startswith(JOURNEY_PREFIXES)}


# ── 1: لا وعد كاذب «بصورة الإيصال» في نصوص الإيداع التلقائي ────────────────

def test_f56_no_receipt_photo_promise():
    """[F5-6/1 — عطل 3] وعد «المراجعة اليدوية بصورة الإيصال» كاذب منذ
    V14-UNMIX (الفعل: إغلاق تلقائي) — لا يعود في أي لغة."""
    for lang in ("ar", "en"):
        for k, v in _journey_keys(lang).items():
            assert "بصورة الإيصال" not in v, f"{lang}/{k}"
            assert "receipt photo" not in v.lower(), f"{lang}/{k}"


# ── 2: لا أرقام ل.س صلبة بخانات ≥ 5 في مفاتيح الرحلة ──────────────────────

def test_f56_no_hard_syp_numbers():
    """[F5-6/2 — قرار F-O3] الأمثلة الرقمية بالليرة ديناميكية ({example}
    من سعر الصرف الحالي) — أي رقم صلب بخانات ≥5 في مفاتيح الرحلة يعني
    عودة العملة القديمة القابلة للتقادم."""
    pattern = re.compile(r"\d{5,}")
    for lang in ("ar", "en"):
        for k, v in _journey_keys(lang).items():
            if k in HARD_NUMBER_ALLOWLIST:
                continue
            hits = pattern.findall(v.replace(",", ""))
            assert not hits, f"{lang}/{k}: أرقام صلبة {hits} — استعمل {{example}}"


# ── 3: توجيه التحويل بمصطلحات التطبيق الحقيقية (V19/O-1) ──────────────────

def test_f56_cash_transfer_directive_present():
    """[V18.1/F5-6/3 — قرار F-O4] كان يفحص «تحويل كاش/دفع لحساب».

    [V19/PHASE_5/D-10 + O-1 — تحديث التوقع بإسناد، لا تمرير فشل]: بلاغ
    الميدان B-1 → مسار التدفق بمصطلحات التطبيق (tsa_menu_*).

    [V20-P2/O-1 · O-2 — إقفال V-1]: «تحويل يدوي حصراً» · الوجهة «كود
    المتجر» (لا «بطاقة»).

    [V21-NOVA-PARITY — تحديث التوقع بإسناد قرار المالك 2026-12-09 («هكذا
    يجب أن يكون عنا السيريتيل كاش» بلقطة بوت نوفا المرجعي)، لا تمرير
    فشل]: البطاقة تُبنى بنمط نوفا — مسار قوائم التطبيق (tsa_menu_*) حُذف
    مع المفتاحين نهائياً، وحلّ محله عقد البطاقة المرجعية: كود المتجر +
    سطر سعر الصرف + سطر الحد الأدنى (دولار + مكافئ ل.س) + توجيه زر
    «✅ تحقق من الدفعة» (نقطة التحول بلا خطوة مبلغ). مصطلحات O-1/O-2
    (يدوي حصراً · كود المتجر) تبقى حرفية."""
    for lang, store_code in (("ar", "كود المتجر"), ("en", "Store code")):
        data = _load(lang)
        intro = data["tsa_dep_intro_syriatel"]
        # عقد بطاقة نوفا: الكود + السعر + الحد الأدنى + توجيه زر التحقق
        assert "<code>{code}</code>" in intro, f"{lang}: الكود غائب"
        assert "{rate}" in intro, f"{lang}: سطر السعر غائب"
        assert "{min_usd}" in intro and "{min_syp}" in intro, (
            f"{lang}: سطر الحد الأدنى غائب")
        # مفاتيح نوفا الجديدة موجودة وغير فارغة
        for k in ("btn_tsa_verify_payment", "btn_back_main_menu",
                  "tsa_dep_amount_auto", "tsa_verify_toast"):
            assert data[k].strip(), f"{lang}/{k}: فارغ"
        # مسار القوائم أُزيل نهائياً (المفتاحان حُذفا من اللغتين)
        assert "tsa_menu_transfer" not in data, f"{lang}: tsa_menu_transfer باقٍ"
        assert "tsa_menu_to_card" not in data, f"{lang}: tsa_menu_to_card باقٍ"
        # «كود المتجر» (O-2) — لا «بطاقة» في أي لغة
        assert store_code in intro, f"{lang}: مصطلح كود المتجر غائب"
        if lang == "ar":
            assert "بطاقة" not in intro, "ar: مصطلح البطاقة عاد (O-2)"
            assert "تحويل يدوي حصراً" in intro, "ar: تصريح اليدوي غائب (O-1)"
            assert "تحقق من الدفعة" in intro, "ar: توجيه زر التحقق غائب"
        else:
            assert "card" not in intro.replace("{code}", "").lower(), (
                "en: card عاد (O-2)")
            assert "manual transfer only" in intro, "en: manual-only غائب (O-1)"
            assert "Verify payment" in intro, "en: توجيه زر التحقق غائب"
        # الكود فوق توجيه الزر (موضع بارز)
        assert intro.index("<code>{code}</code>") < intro.index("الدفع" if lang == "ar" else "payment"), (
            f"{lang}: الكود ليس فوق التوجيه")
        # تذكير السطر الواحد في شاشة إدخال رقم العملية (بطاقة D-8)
        hint = data["tsa_dep_card_tx_hint"]
        assert "رقم العملية" in hint or "operation number" in hint.lower(), (
            f"{lang}: تذكير شاشة الرقم غائب")
        # [V20-P2/D-3] سطر الشفافية المشروط موجود بالقيمتين
        assert data["tsa_dep_cards_note"].strip(), f"{lang}: tsa_dep_cards_note فارغ"


# ── 4: صفر ترقيم «الخطوة X من Y» ───────────────────────────────────────────

def test_f56_no_step_numbering():
    """[F5-6/4 — عطل 7] الترقيم «الخطوة X من 3» كان بلا قاعدة (لا توجد
    خطوة 3 ظاهرة أصلاً) — ملغى كلياً في كل نصوص الرحلة."""
    pattern = re.compile(r"الخطوة\s*\d|Step\s*\d", re.IGNORECASE)
    for lang in ("ar", "en"):
        for k, v in _journey_keys(lang).items():
            assert not pattern.search(v), f"{lang}/{k}: ترقيم ملغى عاد"


# ── 5: [F5-7] لا رقم سيريتيل حقيقياً في نصوص الزبون ────────────────────────

def test_f57_no_real_syriatel_numbers():
    """[F5-7 — الخصوصية د-17] لا رقم 09xxxxxxxx (10 خانات يبدأ بـ09) في
    أي نص موجه للزبون — الكود حصراً هو ما يُعرض."""
    pattern = re.compile(r"09\d{8}")
    for lang in ("ar", "en"):
        for k, v in _journey_keys(lang).items():
            assert not pattern.search(v), f"{lang}/{k}: رقم حقيقي تسرب!"


# ── 6: وعد المحاولات الثلاث يطابق السلوك (V19/D-10) ───────────────────────

def test_f56_three_tries_promise_matches_behavior():
    """[V18.1/F5-6/6] كان يفحص الوعد داخل شاشة إدخال الرقم.

    [V19/PHASE_5/D-10 — تحديث التوقع بإسناد، لا تمرير فشل]: قالب الخطة
    (البند ب) حذف الوعد من بطاقة إدخال الرقم نهائياً — «يكفي في رسالة
    الخطأ نفسها»: عدّاد المحاولات يعيش في رسالة الخطأ (tsa_dep_not_found)
    والإغلاق الصادق في الرسالة النهائية — بطاقة الرقم تبقى نقية بلا محاضرة."""
    ar = _load("ar")
    enter_tx = ar["tsa_dep_enter_tx"]
    # [V19] البطاقة نقية — الوعد انتقل لرسالة الخطأ (لا يعود هنا)
    assert "3 محاولات" not in enter_tx, (
        "وعد المحاولات عاد لبطاقة الرقم — قالب V19 يحذفه")
    # العدّاد الصادق في رسالة الخطأ نفسها + تصويب الوجهة
    # [V20-P2/O-2 — تحديث التوقع بإسناد إقفال V-1]: «كود المتجر الصحيح»
    not_found = ar["tsa_dep_not_found"]
    assert "من 3" in not_found and "كود المتجر" in not_found, (
        "عدّاد المحاولات/تصويب الوجهة غائب عن رسالة الخطأ")
    # الإغلاق الصادق + توجيه الدعم في الرسالة النهائية (F-2 حرفياً)
    final = ar["tsa_dep_not_found_final_closed"]
    assert "أُغلق طلب" in final and "الدعم" in final


# ── F5-3: وحدات syp_example الدالة النقية ──────────────────────────────────

def test_f53_syp_example_dynamic_clean_rounded():
    """[F5-3 — قرار F-O3] المثال الديناميكي: مكافئ ≈5$ مقرباً لرقم نظيف
    منتهٍ بأصفار (رقمان معنويان) بفواصل آلاف — مشتق من السعر الحي لا صلب."""
    from decimal import Decimal
    from modules.wallet.handlers.deposit_auto_parse import syp_example

    # سعر 12500 ل.س/$ (المخزَّن 1250000) → 5×12500=62500 → 63,000
    assert syp_example(Decimal("12500")) == "63,000"
    # سعر 13000 → 65000 → 65,000 (نظيف أصلاً)
    assert syp_example(Decimal("13000")) == "65,000"
    # سعر 620 → 3100 → 3,100
    assert syp_example(Decimal("620")) == "3,100"
    # سعر كبير 1,500,000 → 7,500,000
    assert syp_example(Decimal("1500000")) == "7,500,000"
    # كل المخرجات منتهية بأصفار كافية (لا كسور) وبفواصل آلاف
    for rate in ("999", "12500", "999999"):
        out = syp_example(Decimal(rate))
        assert "," in out or len(out) <= 3, out
        assert "." not in out, out


def test_f53_syp_example_invalid_rate_defensive():
    """[F5-3] سعر غير صالح → قيمة دفاعية محايدة (الرحلة التلقائية لا تصل
    هنا أصلاً — تتحول يدوية قبل العرض)."""
    from modules.wallet.handlers.deposit_auto_parse import syp_example
    assert syp_example(None) == "0"
    assert syp_example(__import__("decimal").Decimal("-5")) == "0"
    assert syp_example(__import__("decimal").Decimal("0")) == "0"


def test_f53_no_hard_50000_in_syp_example_keys():
    """[F5-3] المفاتيح ذات الرقم الصلب القديم (50000) صارت تحمل {example}
    الديناميكي حصراً (ar/en).

    [V21-NOVA-PARITY — تحديث التوقع بإسناد قرار المالك 2026-12-09]:
    tsa_dep_intro_syriatel لم يعد شاشة إدخال مبلغ أصلاً (بطاقة نوفا بلا
    {example}) — يُفحص اليوم في عقد بطاقة نوفا (F56 أعلاه)."""
    for lang in ("ar", "en"):
        data = _load(lang)
        for k in ("tsa_dep_amount_first_syp", "tsa_dep_amount_prompt_syp",
                  "tsa_dep_invalid_syp"):
            assert "{example}" in data[k], f"{lang}/{k}: بلا معامل {{example}}"
            assert "50000" not in data[k], f"{lang}/{k}: الرقم الصلب عاد!"
