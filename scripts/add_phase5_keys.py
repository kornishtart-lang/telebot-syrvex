#!/usr/bin/env python3
"""add_phase5_keys.py — يضيف مفاتيح المرحلة 5 (لوحة الإدارة والمزودين)
إلى ar.json و en.json معاً (check_i18n يبقى أخضر — نفس المفاتيح باللغتين).
"""
import json
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "utils" / "locales"

NEW_KEYS = {
    # ── 5.1 بحث المنتجات ───────────────────────────────────────────────
    "adm_psearch_btn": "🔍 بحث",
    "adm_psearch_prompt": (
        "🔍 <b>بحث المنتجات</b>\n\n"
        "أرسل جزءاً من اسم المنتج (حرفان على الأقل)، أو:\n"
        "• <code>/skip</code> — بحث في كل الأقسام\n"
        "• <code>&lt;نص&gt; | &lt;معرف قسم&gt;</code> — بحث داخل قسم بعينه\n\n"
        "مثال: <code>دياموند | 12</code>"),
    "adm_psearch_invalid": "⚠️ أرسل نصاً للبحث (حرفان على الأقل).",
    "adm_psearch_results_title": (
        "🔍 نتائج البحث عن «{query}» — {total} نتيجة\n"
        "📄 صفحة {page}/{pages}\n\n"),
    "adm_psearch_empty": "لا توجد منتجات مطابقة لبحثك.",
    "adm_psearch_canceled": "تم إلغاء البحث.",

    # ── 5.2 بحث الطلبات برقمها ────────────────────────────────────────
    "adm_osearch_btn": "🔍 بحث برقم الطلب",
    "adm_osearch_prompt": "أرسل رقم الطلب المطلوب عرضه (أرقام فقط):",
    "adm_osearch_invalid": "⚠️ أرسل رقم طلب صحيحاً (أرقام فقط).",

    # ── 5.3 sort_order + الأيقونة ─────────────────────────────────────
    "adm_cat_move_up_btn": "⬆️",
    "adm_cat_move_down_btn": "⬇️",
    "adm_cat_icon_btn": "🎨 الأيقونة",
    "adm_cat_icon_picker_title": "🎨 اختر أيقونة القسم «{name}»:",
    "adm_cat_icon_clear": "🗑 افتراضي (بدون)",
    "adm_cat_icon_updated": "✅ تم تحديث الأيقونة.",
    "adm_cats_page_info": "الصفحة {page}/{pages}",

    # ── 5.4 محرر اللائحة البيضاء ──────────────────────────────────────
    "adm_prov_wl_btn": "🎛 اللائحة البيضاء",
    "adm_prov_wl_title": (
        "🎛 <b>اللائحة البيضاء — {provider_name}</b>\n\n"
        "كل لعبة مُزامَنة: تفعيل/إخفاء (تحكم المزامنة القادمة) + الاسم "
        "العربي المعروض للزبون.\n\n{rows}"),
    "adm_prov_wl_row_on": "✅ {name} (<code>{code}</code>)",
    "adm_prov_wl_row_off": "🙈 {name} (<code>{code}</code>) — مخفية",
    "adm_prov_wl_show_btn": "👁 إظهار",
    "adm_prov_wl_hide_btn": "🙈 إخفاء",
    "adm_prov_wl_name_btn": "✏️ الاسم العربي",
    "adm_prov_wl_name_prompt": (
        "✏️ أرسل الاسم العربي للعبة «{game}»:\n"
        "(أو <code>/skip</code> لإزالة الاسم المخصص)"),
    "adm_prov_wl_name_invalid": "⚠️ أرسل اسماً صالحاً (حرفان على الأقل) أو /skip.",
    "adm_prov_wl_name_set": "✅ تم تحديث الاسم العربي.",
    "adm_prov_wl_toggled_on": "✅ تم تفعيل اللعبة — ستُزامَن في الدورة القادمة.",
    "adm_prov_wl_toggled_off": "🙈 تم إخفاء اللعبة — لن تُزامَن بعد الآن.",
    "adm_prov_wl_empty": "لا ألعاب مُزامَنة لهذا المزود بعد.",
    "adm_prov_wl_not_found": "⚠️ اللعبة غير موجودة في القائمة (ربما تغيّرت).",
    "adm_prov_wl_save_failed": "❌ فشل حفظ الإعداد.",
    "adm_prov_wl_confirm_title": (
        "🎛 اللائحة البيضاء — تحديث اللعبة «{game}»\n"
        "الحالة الجديدة: {status}\n\n"
        "الكتابة تتم مباشرة في إعدادات المزود (بلا لمس قاعدة البيانات)."),

    # ── 5.5/5.14/5.15 تأكيدات مالية ───────────────────────────────────
    "adm_ord_payconfirm_text": (
        "⚠️ <b>تأكيد دفع الطلب #{id}</b>\n\n"
        "👤 المستخدم: {user} (<code>{user_id}</code>)\n"
        "💰 المبلغ: {amount}$\n\n"
        "سيصبح الطلب <b>مدفوعاً</b> بانتظار التسليم."),
    "adm_ord_payconfirm_btn": "✅ تأكيد الدفع",
    "adm_ord_cancelconfirm_text": (
        "⚠️ <b>إلغاء الطلب #{id}</b>\n\n"
        "👤 المستخدم: {user} (<code>{user_id}</code>)\n"
        "💰 المبلغ المُرجَع: {amount}$\n\n"
        "سيُلغى الطلب ويُرجَع المبلغ لمحفظة المستخدم."),
    "adm_ord_cancelconfirm_btn": "🗑 تأكيد الإلغاء",
    "adm_ord_rejectconfirm_text": (
        "⚠️ <b>رفض الطلب #{id} واسترجاع المبلغ</b>\n\n"
        "👤 المستخدم: {user} (<code>{user_id}</code>)\n"
        "💰 المبلغ المُرجَع: {amount}$\n\n"
        "لا يمكن التراجع عن هذا الإجراء."),
    "adm_ord_rejectconfirm_btn": "🗑 تأكيد الرفض والاسترجاع",
    "adm_prov_refund_confirm_text": (
        "⚠️ <b>استرجاع يدوي للطلب #{order_id}</b>\n\n"
        "👤 المستخدم: <code>{user_id}</code>\n"
        "💰 المبلغ المُرجَع: {amount}$\n\n"
        "سيصبح الطلب REFUNDED ويُرجَع المبلغ للمحفظة. لا يمكن التراجع."),
    "adm_prov_refund_confirm_btn": "🗑 تأكيد الاسترجاع",
    "adm_smm_refund_confirm_text": (
        "⚠️ <b>استرجاع طلب SMM #{id}</b>\n\n"
        "💰 المبلغ المُرجَع: {amount}$\n\n"
        "لا يمكن التراجع عن هذا الإجراء."),
    "adm_smm_refund_confirm_btn": "🗑 تأكيد الاسترجاع",
    "adm_smm_complete_confirm_text": (
        "⚠️ <b>إكمال يدوي لطلب SMM #{id}</b>\n\n"
        "💰 المبلغ: {amount}$\n\n"
        "سيوسم الطلب مكتسباً (COMPLETED) دون استرجاع."),
    "adm_smm_complete_confirm_btn": "✅ تأكيد الإكمال",

    # ── 5.16 تأكيدات إضافية ───────────────────────────────────────────
    "adm_deposit_approve_fixed_confirm_text": (
        "⚠️ <b>اعتماد إيداع #{id}</b>\n\n"
        "💰 المبلغ الأصلي: {amount}$\n\n"
        "سيُضاف المبلغ لمحفظة المستخدم فوراً."),
    "adm_deposit_approve_fixed_confirm_btn": "✅ تأكيد الاعتماد",
    "adm_deposit_approve_canceled": "تم الإلغاء — لم يُعتمد شيء.",
    "adm_paym_del_confirm_title": "⚠️ حذف طريقة الدفع «{name}» نهائياً؟",
    "adm_paym_del_confirm_btn": "🗑 تأكيد الحذف",

    # ── 5.20 ترجمة النصوص الصلبة ──────────────────────────────────────
    "adm_op_done": "✅ تم بنجاح.",
    "adm_op_failed_reason": "❌ {reason}",
    "adm_broadcast_text_too_long": (
        "⚠️ الرسالة طويلة جدًا ({current} حرف).\n"
        "الحد الأقصى للرسائل النصية: {max} حرف."),
    "adm_broadcast_caption_too_long": (
        "⚠️ التعليق (caption) طويل جدًا ({current} حرف).\n"
        "الحد الأقصى للتعليقات: {max} حرف."),
    "adm_broadcast_preview_btn": "👁 معاينة (Preview)",
    "adm_broadcast_no_message": "⚠️ لا توجد رسالة للمعاينة.",
    "adm_broadcast_preview_sending": "📤 جارٍ إرسال المعاينة...",
    "adm_broadcast_preview_done": (
        "✅ <b>تم إرسال المعاينة</b>\n"
        "هذه الرسالة وصلت لك فقط — لم يتم إرسالها للمستخدمين.\n"
        "اضغط تأكيد للبث الفعلي أو إلغاء للخروج."),
    "adm_broadcast_preview_failed": "❌ فشل إرسال المعاينة. حاول مرة أخرى.",
    "adm_broadcast_preview_error": "❌ خطأ في المعاينة",
    "adm_broadcast_already_running": "⚠️ يوجد بث جاري بالفعل. يرجى الانتظار حتى انتهائه.",
    "adm_broadcast_text_len_alert": "⚠️ النص طويل جدًا ({current} حرف، الحد {max}).",
    "adm_broadcast_caption_len_alert": "⚠️ التعليق طويل جدًا ({current} حرف، الحد {max}).",
    "adm_invalid_id": "⚠️ معرّف غير صالح.",
    "adm_block_self_denied": "❌ لا يمكنك حظر نفسك.",
    "adm_block_super_denied": "❌ لا يمكن حظر Super Admin.",
    "adm_block_staff_denied": "❌ لا يمكن لمشرف عادي حظر عضو آخر من الطاقم.",
    "adm_edit_bal_self_denied": "❌ لا يمكنك تعديل رصيدك الخاص. تواصل مع super admin.",
    "adm_edit_bal_range_error": "❌ القيمة خارج النطاق المسموح (0 - {max}$).",
    "adm_edit_bal_failed": "❌ فشل تحديث الرصيد: {reason}",
    "adm_edit_bal_error": "❌ فشل تحديث الرصيد.",
    "adm_team_unauthorized": "⛔ غير مصرح.",
    "adm_team_role_denied": "⛔ دور غير مسموح به.",
    "adm_team_demote_self_denied": "❌ لا يمكنك تخفيض رتبتك بنفسك.",
    "adm_team_demote_super_denied": "❌ لا يمكن تخفيض رتبة Super Admin.",
    "adm_team_role_support_btn": "🎧 Support",
    "adm_mode_invalid_value": "⚠️ قيمة غير صالحة.",

    # ── 5.11 ترقيم قائمة الاستعادة ────────────────────────────────────
    "admin.db.restore.page_info": "صفحة {page}/{pages}",
}

EN_KEYS = {
    "adm_psearch_btn": "🔍 Search",
    "adm_psearch_prompt": (
        "🔍 <b>Product search</b>\n\n"
        "Send part of the product name (2+ chars), or:\n"
        "• <code>/skip</code> — search all categories\n"
        "• <code>&lt;text&gt; | &lt;category id&gt;</code> — search inside one category\n\n"
        "Example: <code>diamond | 12</code>"),
    "adm_psearch_invalid": "⚠️ Send a search text (2+ characters).",
    "adm_psearch_results_title": (
        "🔍 Results for “{query}” — {total} found\n"
        "📄 Page {page}/{pages}\n\n"),
    "adm_psearch_empty": "No products match your search.",
    "adm_psearch_canceled": "Search cancelled.",
    "adm_osearch_btn": "🔍 Search by order #",
    "adm_osearch_prompt": "Send the order number to open (digits only):",
    "adm_osearch_invalid": "⚠️ Send a valid order number (digits only).",
    "adm_cat_move_up_btn": "⬆️",
    "adm_cat_move_down_btn": "⬇️",
    "adm_cat_icon_btn": "🎨 Icon",
    "adm_cat_icon_picker_title": "🎨 Pick an icon for “{name}”:",
    "adm_cat_icon_clear": "🗑 Default (none)",
    "adm_cat_icon_updated": "✅ Icon updated.",
    "adm_cats_page_info": "Page {page}/{pages}",
    "adm_prov_wl_btn": "🎛 Whitelist",
    "adm_prov_wl_title": (
        "🎛 <b>Whitelist — {provider_name}</b>\n\n"
        "Each synced game: enable/hide (controls the next sync) + the Arabic "
        "display name shown to customers.\n\n{rows}"),
    "adm_prov_wl_row_on": "✅ {name} (<code>{code}</code>)",
    "adm_prov_wl_row_off": "🙈 {name} (<code>{code}</code>) — hidden",
    "adm_prov_wl_show_btn": "👁 Show",
    "adm_prov_wl_hide_btn": "🙈 Hide",
    "adm_prov_wl_name_btn": "✏️ Arabic name",
    "adm_prov_wl_name_prompt": (
        "✏️ Send the Arabic name for game “{game}”:\n"
        "(or <code>/skip</code> to remove the custom name)"),
    "adm_prov_wl_name_invalid": "⚠️ Send a valid name (2+ chars) or /skip.",
    "adm_prov_wl_name_set": "✅ Arabic name updated.",
    "adm_prov_wl_toggled_on": "✅ Game enabled — it will sync on the next run.",
    "adm_prov_wl_toggled_off": "🙈 Game hidden — it will no longer sync.",
    "adm_prov_wl_empty": "No synced games for this provider yet.",
    "adm_prov_wl_not_found": "⚠️ Game not in the list (it may have changed).",
    "adm_prov_wl_save_failed": "❌ Failed to save the setting.",
    "adm_prov_wl_confirm_title": (
        "🎛 Whitelist — updating game “{game}”\n"
        "New state: {status}\n\n"
        "The change writes straight to the provider settings (no DB access)."),
    "adm_ord_payconfirm_text": (
        "⚠️ <b>Confirm payment for order #{id}</b>\n\n"
        "👤 User: {user} (<code>{user_id}</code>)\n"
        "💰 Amount: {amount}$\n\n"
        "The order becomes <b>PAID</b> awaiting delivery."),
    "adm_ord_payconfirm_btn": "✅ Confirm payment",
    "adm_ord_cancelconfirm_text": (
        "⚠️ <b>Cancel order #{id}</b>\n\n"
        "👤 User: {user} (<code>{user_id}</code>)\n"
        "💰 Refund amount: {amount}$\n\n"
        "The order is cancelled and the amount returns to the user's wallet."),
    "adm_ord_cancelconfirm_btn": "🗑 Confirm cancellation",
    "adm_ord_rejectconfirm_text": (
        "⚠️ <b>Reject order #{id} and refund</b>\n\n"
        "👤 User: {user} (<code>{user_id}</code>)\n"
        "💰 Refund amount: {amount}$\n\n"
        "This action cannot be undone."),
    "adm_ord_rejectconfirm_btn": "🗑 Confirm rejection & refund",
    "adm_prov_refund_confirm_text": (
        "⚠️ <b>Manual refund for order #{order_id}</b>\n\n"
        "👤 User: <code>{user_id}</code>\n"
        "💰 Refund amount: {amount}$\n\n"
        "The order becomes REFUNDED and the wallet is credited. No undo."),
    "adm_prov_refund_confirm_btn": "🗑 Confirm refund",
    "adm_smm_refund_confirm_text": (
        "⚠️ <b>Refund SMM order #{id}</b>\n\n"
        "💰 Refund amount: {amount}$\n\n"
        "This action cannot be undone."),
    "adm_smm_refund_confirm_btn": "🗑 Confirm refund",
    "adm_smm_complete_confirm_text": (
        "⚠️ <b>Manual completion for SMM order #{id}</b>\n\n"
        "💰 Amount: {amount}$\n\n"
        "The order is marked COMPLETED without refund."),
    "adm_smm_complete_confirm_btn": "✅ Confirm completion",
    "adm_deposit_approve_fixed_confirm_text": (
        "⚠️ <b>Approve deposit #{id}</b>\n\n"
        "💰 Original amount: {amount}$\n\n"
        "The amount is credited to the user's wallet immediately."),
    "adm_deposit_approve_fixed_confirm_btn": "✅ Confirm approval",
    "adm_deposit_approve_canceled": "Cancelled — nothing was approved.",
    "adm_paym_del_confirm_title": "⚠️ Permanently delete payment method “{name}”?",
    "adm_paym_del_confirm_btn": "🗑 Confirm delete",
    "adm_op_done": "✅ Done.",
    "adm_op_failed_reason": "❌ {reason}",
    "adm_broadcast_text_too_long": (
        "⚠️ Message too long ({current} chars).\n"
        "Text limit: {max} chars."),
    "adm_broadcast_caption_too_long": (
        "⚠️ Caption too long ({current} chars).\n"
        "Caption limit: {max} chars."),
    "adm_broadcast_preview_btn": "👁 Preview",
    "adm_broadcast_no_message": "⚠️ No message to preview.",
    "adm_broadcast_preview_sending": "📤 Sending preview...",
    "adm_broadcast_preview_done": (
        "✅ <b>Preview sent</b>\n"
        "This message reached you only — users were not contacted.\n"
        "Press confirm to broadcast or cancel to exit."),
    "adm_broadcast_preview_failed": "❌ Failed to send the preview. Try again.",
    "adm_broadcast_preview_error": "❌ Preview error",
    "adm_broadcast_already_running": "⚠️ A broadcast is already running. Please wait for it to finish.",
    "adm_broadcast_text_len_alert": "⚠️ Text too long ({current} chars, limit {max}).",
    "adm_broadcast_caption_len_alert": "⚠️ Caption too long ({current} chars, limit {max}).",
    "adm_invalid_id": "⚠️ Invalid ID.",
    "adm_block_self_denied": "❌ You cannot block yourself.",
    "adm_block_super_denied": "❌ Cannot block a Super Admin.",
    "adm_block_staff_denied": "❌ A regular admin cannot block another staff member.",
    "adm_edit_bal_self_denied": "❌ You cannot edit your own balance. Contact a super admin.",
    "adm_edit_bal_range_error": "❌ Value out of allowed range (0 - {max}$).",
    "adm_edit_bal_failed": "❌ Balance update failed: {reason}",
    "adm_edit_bal_error": "❌ Balance update failed.",
    "adm_team_unauthorized": "⛔ Not authorized.",
    "adm_team_role_denied": "⛔ Role not allowed.",
    "adm_team_demote_self_denied": "❌ You cannot demote yourself.",
    "adm_team_demote_super_denied": "❌ Cannot demote a Super Admin.",
    "adm_team_role_support_btn": "🎧 Support",
    "adm_mode_invalid_value": "⚠️ Invalid value.",
    "admin.db.restore.page_info": "Page {page}/{pages}",
}


def main() -> None:
    for lang, payload in (("ar", NEW_KEYS), ("en", EN_KEYS)):
        path = LOCALES / f"{lang}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        added = 0
        for key, value in payload.items():
            if key not in data:
                data[key] = value
                added += 1
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print(f"{lang}: +{added} keys (total {len(data)})")


if __name__ == "__main__":
    main()
