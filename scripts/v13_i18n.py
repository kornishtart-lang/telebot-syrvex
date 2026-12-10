#!/usr/bin/env python3
"""scripts/v13_i18n.py — [V13-CURRENCY-NATIVE] مفاتيح رحلة العملة الأصلية.

يعدّل 3 مفاتيح قائمة (تتحول من «بالدولار حصراً» إلى العملة الأصلية)
ويضيف 9 مفاتيح جديدة في ar.json/en.json معاً (تكافؤ check_i18n).
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "utils" / "locales"

AR = {
    # ── معدّلة: الإدخال بعملة المحفظة الأصلية ──
    "tsa_dep_intro_syriatel": (
        "💳 طريقة الإيداع: <b>سيريتيل كاش</b> — تلقائي ⚡\n\n"
        "🧾 حوّل المبلغ عبر <b>كود سيريتيل كاش</b> الخاص بالمتجر:\n"
        "🧾 الكود: <code>{code}</code>\n"
        "💱 سعر الصرف الحالي: <b>{rate} ل.س</b> لكل 1$\n\n"
        "💵 <b>الخطوة 1 من 3:</b> أرسل الآن <b>المبلغ بالليرة السورية</b> "
        "الذي تريد تحويله (مثال: <code>50000</code>)\n"
        "رصيد محفظتك يُحسب بالدولار تلقائياً بسعر الصرف المعروض.\n"
        "رقم العملية سيُطلب منك بعد إرسال المبلغ."),
    "tsa_dep_intro_sham": (
        "💳 طريقة الإيداع: <b>شام كاش</b> — تلقائي ⚡\n\n"
        "👤 حوّل المبلغ إلى حساب شام كاش الخاص بالمتجر:\n"
        "👤 الحساب: <code>{account}</code>\n"
        "💱 سعر الصرف الحالي: <b>{rate} ل.س</b> لكل 1$\n"
        "💱 شام كاش يقبل <b>الليرة السورية والدولار</b>.\n\n"
        "💵 <b>الخطوة 1 من 3:</b> اختر <b>عملة التحويل</b> من الأزرار "
        "بالأسفل 👇\nسيُطلب المبلغ بعد اختيار العملة، ورصيد محفظتك يُحسب "
        "بالدولار تلقائياً."),
    "tsa_dep_enter_tx": (
        "✅ المبلغ: {amount}\n\n"
        "🔢 <b>الخطوة 2 من 3:</b> أرسل الآن <b>رقم العملية</b> من إيصال "
        "التحويل:\nمثال: <code>288100001</code>\n\n"
        "💡 بعد 3 محاولات خاطئة ستنتقل تلقائياً للمراجعة اليدوية بصورة "
        "الإيصال."),
    # ── جديدة: خطوة العملة والتحقق بالمكافئ ──
    "btn_dep_curr_syp": "🇸🇾 ل.س — ليرة سورية",
    "btn_dep_curr_usd": "💵 $ — دولار",
    "tsa_dep_choose_currency": (
        "💱 اختر <b>عملة التحويل</b> من الأزرار بالأسفل (ل.س أو $) — "
        "المبلغ يُطلب بعد اختيار العملة."),
    "tsa_dep_amount_prompt_syp": (
        "🇸🇾 <b>عملة التحويل: الليرة السورية</b>\n\n"
        "💵 أرسل الآن <b>المبلغ بالليرة السورية</b> (مثال: "
        "<code>50000</code>) — أرسل ما ستدفعه فعلاً بالليرة، والبوت يحوّله "
        "للدولار تلقائياً ويعرض لك المكافئ.\n"
        "رقم العملية سيُطلب بعد إرسال المبلغ."),
    "tsa_dep_amount_prompt_usd": (
        "💵 <b>عملة التحويل: الدولار</b>\n\n"
        "أرسل الآن <b>المبلغ بالدولار</b> (مثال: <code>20</code>).\n"
        "رقم العملية سيُطلب بعد إرسال المبلغ."),
    "tsa_dep_invalid_syp": (
        "⚠️ أرسل مبلغاً صحيحاً بالليرة السورية — أرقام فقط بلا رموز "
        "(مثال: <code>50000</code>)."),
    "tsa_dep_min_syp": (
        "⚠️ الحد الأدنى للشحن هو <b>{min_syp} ل.س</b> (≈ {min_usd}$).\n"
        "أرسل مبلغاً مساوياً أو أكبر بالليرة السورية."),
    "tsa_dep_max_syp": (
        "⚠️ الحد الأقصى للشحن هو <b>{max_syp} ل.س</b> (≈ {max_usd}$).\n"
        "إن أردت مبلغاً أكبر قسّمه على أكثر من عملية شحن."),
    "tsa_dep_claim_syp_admin": (
        "💵 ادعى الزبون: {amount_syp} ل.س (≈ {amount_usd}$)"),
}

EN = {
    "tsa_dep_intro_syriatel": (
        "💳 Deposit method: <b>Syriatel Cash</b> — instant ⚡\n\n"
        "🧾 Transfer the amount using the store's <b>Syriatel Cash code</b>:\n"
        "🧾 Code: <code>{code}</code>\n"
        "💱 Current rate: <b>{rate} SYP</b> per 1$\n\n"
        "💵 <b>Step 1 of 3:</b> now send the <b>amount in Syrian "
        "Pounds</b> you want to transfer (example: <code>50000</code>)\n"
        "Your wallet balance is calculated in USD automatically at the "
        "shown rate.\n"
        "The operation number will be requested after the amount."),
    "tsa_dep_intro_sham": (
        "💳 Deposit method: <b>Sham Cash</b> — instant ⚡\n\n"
        "👤 Transfer the amount to the store's Sham Cash account:\n"
        "👤 Account: <code>{account}</code>\n"
        "💱 Current rate: <b>{rate} SYP</b> per 1$\n"
        "💱 Sham Cash accepts <b>both SYP and USD</b>.\n\n"
        "💵 <b>Step 1 of 3:</b> choose the <b>transfer currency</b> using "
        "the buttons below 👇\nThe amount will be requested after choosing "
        "the currency; your wallet balance is calculated in USD "
        "automatically."),
    "tsa_dep_enter_tx": (
        "✅ Amount: {amount}\n\n"
        "🔢 <b>Step 2 of 3:</b> now send the <b>operation number</b> from "
        "your transfer receipt:\nExample: <code>288100001</code>\n\n"
        "💡 After 3 wrong tries you'll move to manual receipt review "
        "automatically."),
    "btn_dep_curr_syp": "🇸🇾 SYP — Syrian Pound",
    "btn_dep_curr_usd": "💵 $ — Dollar",
    "tsa_dep_choose_currency": (
        "💱 Choose the <b>transfer currency</b> using the buttons below "
        "(SYP or $) — the amount will be requested after choosing."),
    "tsa_dep_amount_prompt_syp": (
        "🇸🇾 <b>Transfer currency: Syrian Pound</b>\n\n"
        "💵 Now send the <b>amount in Syrian Pounds</b> (example: "
        "<code>50000</code>) — send what you will actually pay in SYP; the "
        "bot converts it to USD automatically and shows you the "
        "equivalent.\n"
        "The operation number will be requested after the amount."),
    "tsa_dep_amount_prompt_usd": (
        "💵 <b>Transfer currency: Dollar</b>\n\n"
        "Now send the <b>amount in USD</b> (example: <code>20</code>).\n"
        "The operation number will be requested after the amount."),
    "tsa_dep_invalid_syp": (
        "⚠️ Send a valid amount in Syrian Pounds — digits only, no symbols "
        "(example: <code>50000</code>)."),
    "tsa_dep_min_syp": (
        "⚠️ The minimum deposit is <b>{min_syp} SYP</b> (≈ {min_usd}$).\n"
        "Send an equal or larger amount in Syrian Pounds."),
    "tsa_dep_max_syp": (
        "⚠️ The maximum deposit is <b>{max_syp} SYP</b> (≈ {max_usd}$).\n"
        "If you need more, split it into multiple deposits."),
    "tsa_dep_claim_syp_admin": (
        "💵 Customer claimed: {amount_syp} SYP (≈ {amount_usd}$)"),
}

# نقطة الإدراج: بعد صدى المبلغ (المفاتيح المجاورة كلها tsa_dep_*)
ANCHOR = "tsa_dep_enter_tx"


def apply(lang: str, updates: dict) -> None:
    path = LOCALES / f"{lang}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    # المعدّلة تُستبدل في مكانها (ترتيب الملف محفوظ)
    for key, value in updates.items():
        data[key] = value
    # الجديدة تُدرج بعد المرساة لتبقى مجموعة الرحلة متجاورة
    rebuilt: dict = {}
    inserted = False
    for key, value in data.items():
        rebuilt[key] = value
        if key == ANCHOR:
            for new_key, new_value in updates.items():
                if new_key not in rebuilt:
                    rebuilt[new_key] = new_value
            inserted = True
    if not inserted:  # المرساة آخر مفتاح أو غابت — الإلحاق آمن
        for new_key, new_value in updates.items():
            rebuilt.setdefault(new_key, new_value)
    path.write_text(
        json.dumps(rebuilt, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"{lang}: {len(rebuilt)} مفتاحاً")


def main() -> None:
    apply("ar", AR)
    apply("en", EN)


if __name__ == "__main__":
    main()
