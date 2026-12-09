"""modules/wallet/handlers/deposit_auto_receipt.py — [V19/PHASE_5/D-8·D-9 ·
V20-P3/D-1]

مساعدات بطاقة الإيداع والإيصال النهائي — فُصلت من deposit_auto.py احتراماً
لحد الـ500 سطر (عرف V15-SPLIT، نفس نمط deposit_auto_intro). البطاقة:
رسالة واحدة تُحرَّر عبر الرحلة؛ الإيصال: موحد نظيف/ناقص/زائد + الرصيد
الحي بعد القيد (قراءة واحدة) + ملاحظة التحويل المزدوج اللطيفة (D-13).

[V20-P3/D-1 — O-5] بطاقة واحدة للخطأ: ``_card_settle_error`` الجديد
يحلّ محل ثنائية «_card_back_to_waiting + message.answer» في كل فروع
خطأ خطوة الرقم — المساعدان القديمان (``_card_back_to_waiting`` و
``_card_terminal_admin``) صارا يتيمين وحُذفا (لا مستورد قائم لهما —
توثيق انحراف مقصود: عقد ``_card_terminal_admin`` نفسه انتقل إلى
``_card_settle_error(terminal=True)`` بقالب الرحلة نفسه).
"""
from __future__ import annotations

from decimal import Decimal

from modules.wallet.handlers.states import DepositState  # noqa: F401
from services import deposit_auto_service  # noqa: F401
from utils.security import esc
from utils.translations import get_text

# [V19/PHASE_5] نفس عرف deposit_auto: الدوال النقية من deposit_auto_parse.
from modules.wallet.handlers.deposit_auto_parse import (  # noqa: E402,F401
    _claim_currency,
    _claim_display,
    _claim_raw_text,
    _currency_kb,
    _fmt_syp,
    _journey_kb,
    _lang_of,
    _looks_like_tx_number,
    _parse_syp_amount,
    _syp_rate,
    journey_card_edit,
    journey_card_text,
    syp_example,
    store_journey_card,
)


# ── [V19/PHASE_5 · V20-P3] مساعدات البطاقة والإيصال (تُشاركها كل الفروع) ──

async def _card_settle_error(bot, state, message, lang, data,
                             deposit_id, amount_usd: Decimal,
                             status_text: str, terminal: bool = False) -> None:
    """[V20-P3/D-1 — O-5] بطاقة واحدة للخطأ: تحرير بطاقة الرحلة بسطر
    الحالة ← **محتوى مفتاح الخطأ القائم نفسه** (المفاتيح لا تُحذف — تُعاد
    تسخيرها محتوى حالة) — صفر رسائل جديدة من البوت في خطوة رقم العملية
    (بلاغ الميدان C5: كومة رسائل خطأ متراكبة كلٌ بكيبورد خاص + بطاقة
    ترمش فوقها). الكيبورد لا يتبدل.

    * ``terminal=False`` (خطأ قابل للتصحيح — إعادة المحاولة متاحة):
      كيبورد الرحلة نفسه (with_change_amount=True).
    * ``terminal=True`` (الرحلة أُغلقت — FINAL / قرار الإدارة): إسقاط
      سطر التذكير (🔢) وملاحظة السرعة (⏱) بعد الحالة (إغلاق الرحلة
      يلغي «أرسل الرقم») + كيبورد القالب الختامي (تغيير الطريقة/إلغاء)
      — عقد ``_card_terminal_admin`` القائم نفسه بقالب الرحلة.
    تعذر التحرير (رسالة قديمة/محذوفة) → آلية journey_card_edit القائمة
    تفتح بطاقة بديلة (D-8 — لا انقطاع يشعر به الزبون)."""
    try:
        method = str(data.get("method_name") or "")
        base = journey_card_text(lang, deposit_id, method,
                                 _claim_display(data, amount_usd, lang))
        lines = base.split("\n")
        for i, ln in enumerate(lines):
            if ln.startswith("📊"):
                lines[i] = status_text
                if terminal:
                    lines = lines[: i + 1]   # إسقاط التذكير بعد الحالة الختامية
                break
        await journey_card_edit(
            bot, state, message, "\n".join(lines),
            reply_markup=_journey_kb(lang) if terminal
            else _journey_kb(lang, with_change_amount=True))
    except Exception:
        pass


async def _build_final_receipt(bot, state, message, user, lang, data,
                               provider, deposit, result, raw_tx: str):
    """[V19/PHASE_5/D-9 — O-8] الإيصال النهائي الموحد:

    * نظيف: tsa_dep_success · ناقص: tsa_dep_underpaid · زائد: tsa_dep_overpaid
      (كلها بمصطلحات دقيقة والفرق بعملة الادعاء — لا سطر mismatch بارد).
    * الرصيد الحي بعد القيد: قراءة واحدة (خطة D-9: «قراءة واحدة بعد القيد»).
    * ملاحظة التحويل المزدوج (D-13): إيداع مكتمل آخر لنفس المزوّد بمبلغ
      ±1% خلال 10 دقائق → سطر لطيف (لا منع — المال مال الزبون؛ الشفافية).
    * أزرار القائمة الرئيسية (يُستخدم نفس القالب في القناة — deposit_auto_notify)."""
    from services.deposit_auto_service import OUTCOME_UNDERPAID_MIN  # noqa: F401
    final_usd = Decimal(result.final_cents or 0) / Decimal("100")
    actual = f"{final_usd:.2f}"
    requested_disp = result.claimed_display or _claim_display(
        data, Decimal(str(data.get("amount_usd") or "0")), lang)
    diff_disp = result.amount_diff or "—"

    if result.amount_status == "underpaid":
        head = get_text("tsa_dep_underpaid", lang, actual=actual,
                        requested=requested_disp, diff=diff_disp)
    elif result.amount_status == "overpaid":
        head = get_text("tsa_dep_overpaid", lang, actual=actual,
                        requested=requested_disp, diff=diff_disp)
    else:
        head = get_text("tsa_dep_success", lang, amount=actual)

    # الرصيد الحي بعد القيد — قراءة واحدة
    balance_disp = f"{final_usd:.2f}"
    try:
        from database.manager import db_manager as _dbm
        row = await _dbm.get_user(deposit.user_id)
        if row is not None and getattr(row, "balance", None) is not None:
            balance_disp = f"{Decimal(int(row.balance)) / Decimal('100'):.2f}"
    except Exception:
        pass

    method = str(data.get("method_name") or "")
    body = get_text("tsa_dep_receipt_body", lang,
                    id=deposit.id, balance=balance_disp,
                    tx_id=esc(raw_tx), method=esc(method))

    # [D-13] ملاحظة التحويل المزدوج اللطيفة (شفافية لا منع)
    try:
        from database.manager import db_manager as _dbm2
        recent = await _dbm2.recent_completed_for_double_check(
            deposit.user_id, provider, deposit.id, within_minutes=10)
        this_cents = int(result.final_cents or 0)
        for other in recent:
            other_cents = int(getattr(other, "final_amount_cents", 0) or 0)
            if other_cents and this_cents and abs(
                    other_cents - this_cents) <= max(1, this_cents // 100):
                body += get_text("tsa_dep_double_transfer", lang)
                break
    except Exception:
        pass

    from utils.keyboards import get_inline_main_menu
    markup = get_inline_main_menu(user.role, user.language)
    return head + body, markup

# [V14-UNMIX] أُزيل التحويل اليدوي `_switch_to_manual_photo` نهائياً:
# الرحلة التلقائية لم تعد تتحول صامتةً لمسار الصورة اليدوية عند الفشل
# (بلاغ المالك 2026-12-05: «لا نعد نخلط الدفع اليدوي بالتلقائي لقد سبب لنا
# مشاكل جدا جدا») — الفشل النهائي يُغلق الرحلة نظامياً والعابر تُعيده
# المصالحة. المسار اليدوي يبدأ حصراً باختيار الزبون طريقةً يدوية من القائمة.
