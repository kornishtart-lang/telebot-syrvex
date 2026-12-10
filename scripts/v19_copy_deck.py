#!/usr/bin/env python3
"""scripts/v19_copy_deck.py — [V19/PHASE_5/D-10 — O-1 · O-2 · O-8]

تحديث مفاتيح رحلة الدفع بمصطلحات تطبيق سيريتيل كاش الحقيقية + مفاتيح
لوحة الأدمن الجديدة (payadm2_ — D-14) + مفاتيح مسار «اعتماد برقم
العملية» (D-1). يعمل على ar.json وen.json معاً (i18n متساوية حرفياً).

✅ [V20-P2 — علامة V-1 **مقفلة** [2026-12-09] بقرار المالك الحرفي
(O-1/O-2 في جلسة خطة V20)]: مفيدا `tsa_menu_transfer` /
`tsa_menu_to_card` يحملان القيمتين النهائيتين («التحويل» /
«تحويل إلى حساب سيريتيل كاش») — تحويل يدوي حصراً والوجهة «كود
المتجر» لا «بطاقة». التحذير المعلق أُزيل؛ هذا الملف يبقى الموضع
الواحد لتحديث مصطلحات التطبيق عند أي فرق ميداني لاحق.

الاستخدام: python3 scripts/v19_copy_deck.py
"""
import json
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "utils" / "locales"

AR = {
    # ── [V-1 — مقفلة V20-P2 (قرار المالك O-1/O-2)] مصطلحات سيريتيل كاش ──
    "tsa_menu_transfer": "التحويل",
    "tsa_menu_to_card": "تحويل إلى حساب سيريتيل كاش",

    # ── [PHASE_5/D-10 · V20/O-2] افتتاحية سيريتيل — كود المتجر لا بطاقة ──
    "tsa_dep_intro_syriatel": (
        "⚡ سيريتيل كاش — إيداع تلقائي\n\n"
        "🔢 كود المتجر: <code>{code}</code>\n"
        "💱 السعر: <b>{rate} ل.س</b> لكل 1$\n\n"
        "📱 من تطبيق سيريتيل كاش (تحويل يدوي حصراً):\n"
        "{menu_transfer} ← {menu_to_card} ← <code>{code}</code> ← المبلغ ← تأكيد\n"
        "ثم أرسل «رقم العملية» من رسالة التأكيد هنا.\n\n"
        "⚠️ حوّل حصراً إلى الكود أعلاه — أي وجهة أخرى لن تُعتمد.\n\n"
        "أرسل الآن المبلغ الذي ستُحوّله (مثال: <code>{example}</code>)"
    ),
    # [V20-P2/D-3 — O-3] سطر الشفافية المشروط (تعدد حسابات ≥2 فقط)
    "tsa_dep_cards_note": (
        "ℹ️ قد يختلف كود المتجر بين الزيارات — استخدم الكود الظاهر أمامك "
        "الآن حصراً."
    ),
    "tsa_dep_intro_sham": (
        "⚡ شام كاش — إيداع تلقائي\n\n"
        "🏦 حساب المتجر: <code>{account}</code>\n"
        "💱 السعر: <b>{rate} ل.س</b> لكل 1$ (يُقبل ل.س و$).\n\n"
        "📱 حوّل المبلغ إلى حساب المتجر أعلاه من تطبيق شام كاش، ثم أرسل "
        "«رقم العملية» من رسالة التأكيد هنا.\n\n"
        "اختر عملة التحويل من الأزرار بالأسفل 👇"
    ),

    # ── [D-8] بطاقة الإيداع — هوية الرحلة (رسالة واحدة تُحرَّر) ──
    "tsa_dep_card_tx_hint": (
        "🔢 أرسل «رقم العملية» من رسالة تأكيد التحويل في التطبيق "
        "(مثال: <code>288100001</code>)"
    ),
    "tsa_dep_card_auto_note": "⏱️ الاعتماد التلقائي عادةً خلال أقل من دقيقة.",
    "tsa_dep_card_status_tx": "📊 الحالة: بانتظار رقم العملية",
    "tsa_dep_tx_already_received": (
        "⏳ تم استلام رقم العملية بالفعل — جارٍ التحقق منه.\n"
        "لا تكرر الإرسال، سيصلك الإيصال هنا."),
    "tsa_dep_card_status_verifying": "📊 الحالة: ⏳ جارٍ التحقق…",
    "tsa_dep_card_status_done_admin": "📊 الحالة: ✅ تم التحقق — بانتظار اعتماد الإدارة",
    "tsa_dep_verifying": "📊 الحالة: ⏳ جارٍ التحقق… (العملية <code>{tx_id}</code>)",

    # ── [D-8] بطاقة «بانتظار رقم العملية» بعد إدخال المبلغ ──
    "tsa_dep_enter_tx": (
        "🧾 إيداع #{id} · {method} ⚡\n\n"
        "💰 المبلغ: {amount}\n"
        "📊 الحالة: بانتظار رقم العملية\n\n"
        "🔢 أرسل «رقم العملية» من رسالة تأكيد التحويل في التطبيق "
        "(مثال: <code>288100001</code>)\n"
        "⏱️ الاعتماد التلقائي عادةً خلال أقل من دقيقة."
    ),

    # ── [D-9] الإيصال النهائي الموحد ──
    "tsa_dep_success": (
        "✅ تم اعتماد إيداعك فوراً\n\n"
        "💰 أُضيف: <b>{amount}$</b>"
    ),
    "tsa_dep_receipt_body": (
        "\n\n🧾 الإيداع: #{id}\n"
        "💰 الرصيد الآن: <b>{balance}$</b>\n"
        "🔗 العملية: <code>{tx_id}</code>\n"
        "💳 {method} ⚡"
    ),
    "tsa_dep_underpaid": (
        "✅ اعتُمد الإيداع بالمبلغ المستلم: <b>{actual}$</b>\n\n"
        "⚠️ أقل من المبلغ المطلوب ({requested}) بفارق {diff} — "
        "أُضيف الفعلي لرصيدك كاملاً."
    ),
    "tsa_dep_overpaid": (
        "✅ تم اعتماد إيداعك: <b>{actual}$</b>\n\n"
        "➕ زائد عن المطلوب ({requested}) بمقدار {diff} — "
        "الفائض أُضيف لرصيدك كاملاً."
    ),
    "tsa_dep_double_transfer": (
        "\n\n🔁 يبدو أنك حولت المبلغ مرتين خلال دقائق — "
        "أُضيف الاثنان كإيداعين مستقلين."
    ),

    # ── [PHASE_2/D-5] تحت الحد الأدنى → طابور قرار ──
    "tsa_dep_underpaid_min_user": (
        "✅ تم التحقق من عمليتك — المبلغ المستلم أقل من الحد الأدنى للتلقائي.\n"
        "أُحيلت لمراجعة الإدارة وسيُعتمد إيداعك قريباً."
    ),

    # ── [D-10/و] الأخطاء — ≤4 أسطر ──
    "tsa_dep_dup": (
        "❌ رقم العملية هذا مستخدم في إيداع سابق.\n"
        "تأكد من الرقم الأخير من رسالة التأكيد أو راسل الدعم."
    ),
    "tsa_dep_not_found": (
        "🔍 لم نعثر على العملية بعد (المحاولة {attempt} من 3).\n"
        "تأكد أنك حوّلت إلى كود المتجر الصحيح ثم أعد إرسال الرقم."
    ),

    # ── [V20-P1/O-4/D-4] قائمة الزبون: ترويستان نصيتان + الدليل مطابق ──
    "wallet_method_legend": (
        "الأزرار بشارة ⚡ = دفع فوري تلقائي (أقل من دقيقة) · بلا شارة = "
        "اعتماد الإدارة بصورة الإيصال"
    ),
    "wallet_methods_group_auto": "<b>⚡ دفع فوري تلقائي</b>",
    "wallet_methods_group_manual": "<b>🧾 دفع يدوي (اعتماد الإدارة)</b>",

    # ── [PHASE_1/D-1] مسار «اعتماد برقم العملية» الإداري ──
    "adm_deposit_approve_with_tx": "✅ اعتماد برقم العملية ({amount}$)",
    "adm_deposit_approve_bare": "⏭ اعتماد بلا رقم (غير موصى به)",
    "adm_deposit_enter_tx_prompt": (
        "🧾 أرسل رقم العملية من إيصال الإيداع #{id} (المبلغ {amount}$) — "
        "من رسالة التأكيد لدى المزوّد."
    ),
    "adm_deposit_tx_invalid": (
        "⚠️ رقم عملية غير صالح (4-64 محرفاً أرقام/حروف إنجليزية) — أعد الإرسال."
    ),
    "adm_deposit_tx_approved": "✅ اعتُمد الإيداع #{id} برقم العملية <code>{tx}</code>.",
    "adm_deposit_bare_done": "✅ اعتُمد بلا رقم ({amount}$) — تخطٍّ موثّق.",

    # ── [PHASE_2/D-5] سبب طابور الحد الأدنى ──
    "tsaadm_reason_underpaid_min": (
        "أقل من الحد الأدنى للتلقائي ({amount}$ &lt; {min}$) — المال متحقق، قرارك"
    ),

    # ── [PHASE_6/D-11 · D-14] طابور الأدمن — بطاقات وتبويبات ──
    "payadm2_queue_title": "🤖 طابور الإيداعات المعلقة — اختر التبويب",
    "payadm2_tab_decision": "⚖️ قرارك ({n})",
    "payadm2_tab_waiting": "🔍 تحقق تلقائي ({n})",
    "payadm2_tab_running": "⏳ جارية ({n})",
    "payadm2_tab_all": "📋 الكل ({n})",
    "payadm2_row_card": (
        "🧐 #{id} · {user} · {method}\n"
        "💵 ادّعى {claimed} · 🔗 عملية <code>{tx}</code>\n"
        "⏱ {age} · {next}"
    ),
    "payadm2_row_decision_needed": "⚖️ بانتظار قرارك — المال متحقق لدى المزوّد",
    "payadm2_next_auto_retry": "يعيد البوت التحقق تلقائياً كل دقيقة",
    "payadm2_next_none": "لا شيء مطلوب منك الآن على هذا الصف",
    "payadm2_bulk_close": "🧹 إغلاق الرحلات الجارية",
    "payadm2_bulk_done": "✅ أُغلقت {n} رحلة مهجورة — لم يُحرَّك مال",
    "payadm2_empty": "لا صفوف في هذا التبويب 👌",
    "payadm2_method_sham": "شام كاش ⚡",
    "payadm2_method_syriatel": "سيريتيل كاش ⚡",
    "payadm2_method_crypto": "USDT",
    # [V20-P5/D-5] عدّاد إخفاقات find_tx الموحّد في بطاقة الصف
    "payadm2_nf_progress": " · فشل {n}/{tries}",

    # ── [PHASE_4/D-7 — O-7] شاشات فصل الطرق ──
    "apm_title": "🧾 الطرق اليدوية — إضافة/تحرير/تفعيل/حذف (بلا خطوة كود إطلاقاً)",
    "apm_add_name_prompt": "أرسل اسم الطريقة اليدوية كما سيراها الزبون (مثال: حوالة مصرفية)",
    "apm_add_ar_prompt": "أرسل تعليمات الدفع بالعربية كما سيراها الزبون (الوجهة/الخطوات)",
    "apm_add_en_prompt": "أرسل التعليمات بالإنجليزية أو اضغط تخطيّ ⏭",
    "apm_skip_en": "⏭ تخطّي الإنجليزية (تُعرض العربية)",
    "apm_added": "✅ أُضيفت الطريقة اليدوية «{name}» — بلا كود: اعتماد الإدارة بالصورة حصراً.",
    "apm_none": "لا طرق يدوية بعد — أضف أولى من زر الإضافة.",
    "apa_title": "⚡ الطرق التلقائية — صف لكل قدرة مزوّد (لا نصوص تعليمات هنا)",
    "apa_row_missing": "لا طريقة زبائن بعد",
    "apa_row_exists": "✅ موجودة ({status})",
    "apa_create_btn": "➕ إنشاء طريقة الزبائن",
    "apa_provider_btn": "⚙️ إعدادات المزوّد",
    "apa_created": "✅ أُنشئت طريقة الزبائن «{name}» — أكمل وجهة الاستقبال من شاشة المزوّد الآن.",
    "apa_ready": "جاهزة ⚡",
    "apa_not_ready": "نواقص: {items}",
    "ap_choose_title": "إضافة طريقة دفع — اختر النوع (مساران منفصلان تماماً)",
    "ap_choose_manual": "🧾 طريقة يدوية (اعتماد الإدارة بالصورة)",
    "ap_choose_auto": "⚡ طريقة تلقائية (مزوّد — شام/سيريتيل/USDT)",
    "paym_auto_name_syriatel": "سيريتيل كاش",
    "paym_auto_name_sham": "شام كاش",
    "paym_auto_name_usdt": "USDT",
}

EN = {
    "tsa_menu_transfer": "Transfer",
    "tsa_menu_to_card": "Transfer to Syriatel Cash account",
    "tsa_dep_intro_syriatel": (
        "⚡ Syriatel Cash — instant deposit\n\n"
        "🔢 Store code: <code>{code}</code>\n"
        "💱 Rate: <b>{rate} SYP</b> per 1$\n\n"
        "📱 From the Syriatel Cash app (manual transfer only):\n"
        "{menu_transfer} ← {menu_to_card} ← <code>{code}</code> ← Amount ← "
        "Confirm\n"
        "Then send us the «operation number» from the confirmation message.\n\n"
        "⚠️ Transfer only to the store code above — any other destination "
        "will not be approved.\n\n"
        "Send now the amount you will transfer (example: <code>{example}</code>)"
    ),
    "tsa_dep_cards_note": (
        "ℹ️ The store code may differ between visits — use only the code "
        "shown in front of you now."
    ),
    "tsa_dep_intro_sham": (
        "⚡ Sham Cash — instant deposit\n\n"
        "🏦 Store account: <code>{account}</code>\n"
        "💱 Rate: <b>{rate} SYP</b> per 1$ (SYP and $ accepted).\n\n"
        "📱 Transfer the amount to the store account above from the Sham Cash "
        "app, then send us the «operation number» from the confirmation.\n\n"
        "Pick the transfer currency from the buttons below 👇"
    ),
    "tsa_dep_card_tx_hint": (
        "🔢 Send the «operation number» from the transfer confirmation in "
        "the app (example: <code>288100001</code>)"
    ),
    "tsa_dep_card_auto_note": "⏱️ Auto approval usually in under a minute.",
    "tsa_dep_card_status_tx": "📊 Status: waiting for operation number",
    "tsa_dep_tx_already_received": (
        "⏳ The operation number was already received — verification is "
        "running.\nDo not resend; the receipt will arrive here."),
    "tsa_dep_card_status_verifying": "📊 Status: ⏳ verifying…",
    "tsa_dep_card_status_done_admin": "📊 Status: ✅ verified — awaiting admin approval",
    "tsa_dep_verifying": "📊 Status: ⏳ verifying… (operation <code>{tx_id}</code>)",
    "tsa_dep_enter_tx": (
        "🧾 Deposit #{id} · {method} ⚡\n\n"
        "💰 Amount: {amount}\n"
        "📊 Status: waiting for operation number\n\n"
        "🔢 Send the «operation number» from the transfer confirmation in the "
        "app (example: <code>288100001</code>)\n"
        "⏱️ Auto approval usually in under a minute."
    ),
    "tsa_dep_success": (
        "✅ Your deposit was approved instantly\n\n"
        "💰 Added: <b>{amount}$</b>"
    ),
    "tsa_dep_receipt_body": (
        "\n\n🧾 Deposit: #{id}\n"
        "💰 Balance now: <b>{balance}$</b>\n"
        "🔗 Operation: <code>{tx_id}</code>\n"
        "💳 {method} ⚡"
    ),
    "tsa_dep_underpaid": (
        "✅ Deposit approved with the received amount: <b>{actual}$</b>\n\n"
        "⚠️ Below the requested amount ({requested}) by {diff} — "
        "the received amount was added to your balance in full."
    ),
    "tsa_dep_overpaid": (
        "✅ Your deposit was approved: <b>{actual}$</b>\n\n"
        "➕ Above the requested ({requested}) by {diff} — "
        "the surplus was added to your balance in full."
    ),
    "tsa_dep_double_transfer": (
        "\n\n🔁 Looks like you transferred the amount twice within minutes — "
        "both were added as two separate deposits."
    ),
    "tsa_dep_underpaid_min_user": (
        "✅ Your operation was verified — the received amount is below the "
        "instant minimum.\n"
        "It was queued for admin review and will be approved shortly."
    ),
    "tsa_dep_dup": (
        "❌ This operation number was already used in a deposit.\n"
        "Double-check the last number in the confirmation message or contact "
        "support."
    ),
    "tsa_dep_not_found": (
        "🔍 Operation not found yet (try {attempt} of 3).\n"
        "Make sure you transferred to the correct store code, then resend "
        "the number."
    ),
    "wallet_method_legend": (
        "Buttons with a ⚡ badge = instant automatic payment (under a minute) "
        "· no badge = admin approval with receipt photo"
    ),
    "wallet_methods_group_auto": "<b>⚡ Instant automatic</b>",
    "wallet_methods_group_manual": "<b>🧾 Manual (admin approval)</b>",
    "adm_deposit_approve_with_tx": "✅ Approve with operation number ({amount}$)",
    "adm_deposit_approve_bare": "⏭ Approve without number (not recommended)",
    "adm_deposit_enter_tx_prompt": (
        "🧾 Send the operation number from deposit #{id}'s receipt "
        "(amount {amount}$) — from the provider's confirmation message."
    ),
    "adm_deposit_tx_invalid": (
        "⚠️ Invalid operation number (4-64 chars, letters/digits only) — "
        "resend it."
    ),
    "adm_deposit_tx_approved": "✅ Deposit #{id} approved with operation <code>{tx}</code>.",
    "adm_deposit_bare_done": "✅ Approved without number ({amount}$) — documented skip.",
    "tsaadm_reason_underpaid_min": (
        "Below the instant minimum ({amount}$ &lt; {min}$) — money verified, "
        "your call"
    ),
    "payadm2_queue_title": "🤖 Pending deposits queue — pick a tab",
    "payadm2_tab_decision": "⚖️ Your decision ({n})",
    "payadm2_tab_waiting": "🔍 Auto verifying ({n})",
    "payadm2_tab_running": "⏳ Running ({n})",
    "payadm2_tab_all": "📋 All ({n})",
    "payadm2_row_card": (
        "🧐 #{id} · {user} · {method}\n"
        "💵 Claimed {claimed} · 🔗 operation <code>{tx}</code>\n"
        "⏱ {age} · {next}"
    ),
    "payadm2_row_decision_needed": "⚖️ Awaiting your decision — money verified at the provider",
    "payadm2_next_auto_retry": "The bot retries verification automatically every minute",
    "payadm2_next_none": "Nothing required from you on this row",
    "payadm2_bulk_close": "🧹 Close running journeys",
    "payadm2_bulk_done": "✅ Closed {n} abandoned journeys — no money moved",
    "payadm2_empty": "No rows in this tab 👌",
    "payadm2_method_sham": "Sham Cash ⚡",
    "payadm2_method_syriatel": "Syriatel Cash ⚡",
    "payadm2_method_crypto": "USDT",
    "payadm2_nf_progress": " · {n}/{tries} failed",

    # ── [PHASE_4/D-7 — O-7] payment-method separation screens ──
    "apm_title": "🧾 Manual methods — add/edit/toggle/delete (no code step at all)",
    "apm_add_name_prompt": "Send the manual method name as customers will see it (example: bank transfer)",
    "apm_add_ar_prompt": "Send the Arabic payment instructions as customers will see them (destination/steps)",
    "apm_add_en_prompt": "Send the English instructions or press skip ⏭",
    "apm_skip_en": "⏭ Skip English (Arabic is shown)",
    "apm_added": "✅ Manual method «{name}» added — no code: admin photo approval only.",
    "apm_none": "No manual methods yet — add the first from the add button.",
    "apa_title": "⚡ Automatic methods — one row per provider capability (no instruction texts here)",
    "apa_row_missing": "No customer method yet",
    "apa_row_exists": "✅ exists ({status})",
    "apa_create_btn": "➕ Create the customer method",
    "apa_provider_btn": "⚙️ Provider settings",
    "apa_created": "✅ Customer method «{name}» created — complete the destination from the provider screen now.",
    "apa_ready": "ready ⚡",
    "apa_not_ready": "missing: {items}",
    "ap_choose_title": "Add a payment method — pick the type (two fully separate paths)",
    "ap_choose_manual": "🧾 Manual method (admin photo approval)",
    "ap_choose_auto": "⚡ Automatic method (provider — Sham/Syriatel/USDT)",
    "paym_auto_name_syriatel": "Syriatel Cash",
    "paym_auto_name_sham": "Sham Cash",
    "paym_auto_name_usdt": "USDT",
}


def main() -> int:
    ar_path = LOCALES / "ar.json"
    en_path = LOCALES / "en.json"
    ar = json.loads(ar_path.read_text(encoding="utf-8"))
    en = json.loads(en_path.read_text(encoding="utf-8"))
    before = (len(ar), len(en))
    ar.update(AR)
    en.update(EN)
    # مفاتيح tsa_dep_mismatch تقاعدت — أُعيدت صياغتها في tsa_dep_underpaid/
    # overpaid (D-5) — إزالة من اللغتين معاً (لا يتيمة).
    for legacy in ("tsa_dep_mismatch",):
        ar.pop(legacy, None)
        en.pop(legacy, None)
    ar_path.write_text(
        json.dumps(ar, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    en_path.write_text(
        json.dumps(en, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    after = (len(ar), len(en))
    assert len(ar) == len(en), f"i18n drift: ar={len(ar)} en={len(en)}"
    print(f"copy deck OK: ar {before[0]}→{after[0]} · en {before[1]}→{after[1]} "
          f"(متساويتان)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
