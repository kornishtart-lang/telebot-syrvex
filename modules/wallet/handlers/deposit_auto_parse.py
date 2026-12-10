"""modules/wallet/handlers/deposit_auto_parse.py — دوال تحليل إدخال رحلة
الإيداع التلقائي النقية [V15-SPLIT — فُصلت حرفياً من deposit_auto.py (كان
666 سطراً — فوق حد الـ500 الملزم لملفات الخطة الجديدة) بنمط الأرحلة
القائمة (deposit_manual/…): **لا أي تغيير سلوكي** — نفس الشيفرة مكاناً
جديداً، وdeposit_auto يعيد استيرادها بالأسماء القديمة (عرف Facade — كل
مستورد قائم يعمل بلا تعديل).

المحتوى: تحليل مبلغ ل.س المتسامح (فواصل آلاف/أرقام هندية/ألفاظ — V13)
· حارس «رقم عملية مكان المبلغ» بعتبات المسارين · سعر ل.س من المخزَّن
×100 (عقد C-3) · مساعدات ادعاء الزبون بعملته الحقيقية · كيبوردات إبحار
الرحلة وزرّا اختيار عملة شام (V13).
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Optional

from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from services.settings_service import settings_service
from utils.translations import get_text

# S-4: تنظيف رقم العملية (4..64 محرفاً — أرقام وحروف إنجليزية فقط)
TX_ID_RE = re.compile(r"^[A-Za-z0-9]+$")

# [V13] حدود المبلغ بالليرة السورية: أرقام/كسر عشري فقط (يُرفض العلمي 1e5)
SYP_RE = re.compile(r"^\d+(?:\.\d+)?$")

# [V13] الأرقام العربية-الهندية والفارسية → لاتينية (٥٠٠٠٠ → 50000)
DIGIT_MAP = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# [V13] ألفاظ شائعة تُطرد من إدخال المبلغ («50000 ليرة سورية» → 50000)
SYP_WORDS = ("ل.س", "ل.س.", "ليرة", "ليره", "سورية", "سوريا", "syp", "$")


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


def _journey_kb(lang: str, with_change_amount: bool = False):
    """[V8-JOURNEY-FIX] إبحار سلس داخل الرحلة: تغيير المبلغ (wallet:amount
    → إعادة شاشة الإدخال حسب المسار) · تغيير الطريقة (wallet:deposit →
    قائمة الطرق القائمة) · إلغاء (wallet:main) — لا زبون عالق أبداً."""
    kb = InlineKeyboardBuilder()
    if with_change_amount:
        kb.row(
            InlineKeyboardButton(
                text=get_text("btn_dep_change_amount", lang),
                callback_data="wallet:amount"),
            InlineKeyboardButton(
                text=get_text("btn_dep_change_method", lang),
                callback_data="wallet:deposit"))
    else:
        kb.row(InlineKeyboardButton(
            text=get_text("btn_dep_change_method", lang),
            callback_data="wallet:deposit"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="wallet:main"))
    return kb.as_markup()


def _verify_intro_kb(lang: str):
    """[V21-NOVA-PARITY — قرار المالك 2026-12-09] كيبورد افتتاحية سيريتيل
    بنمط بوت نوفا المرجعي: زر «✅ تحقق من الدفعة» وحده في الصف الأول
    (نقطة التحول للرحلة — يحلّ محل إدخال المبلغ النصي)، ثم إبحار V8
    (تغيير الطريقة + العودة للقائمة الرئيسية) — لا زبون عالق أبداً."""
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text=get_text("btn_tsa_verify_payment", lang),
        callback_data="tsa_verify_payment"))
    kb.row(
        InlineKeyboardButton(
            text=get_text("btn_dep_change_method", lang),
            callback_data="wallet:deposit"),
        InlineKeyboardButton(
            text=get_text("btn_back_main_menu", lang),
            callback_data="wallet:main"))
    return kb.as_markup()


def _currency_kb(lang: str):
    """[V13] كيبورد اختيار عملة شام كاش: زرّا العملة + إبحار الرحلة."""
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(
            text=get_text("btn_dep_curr_syp", lang),
            callback_data="tsa_curr_syp"),
        InlineKeyboardButton(
            text=get_text("btn_dep_curr_usd", lang),
            callback_data="tsa_curr_usd"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_dep_change_method", lang),
        callback_data="wallet:deposit"))
    kb.row(InlineKeyboardButton(
        text=get_text("btn_cancel", lang),
        callback_data="wallet:main"))
    return kb.as_markup()


def _looks_like_tx_number(raw: str, digits: int = 8) -> bool:
    """[V8-JOURNEY-FIX] نص يبدو رقم عملية تحويل (خانات رقمية+ فوق العتبة)
    لا مبلغاً بالدولار — أي مبلغ $ مشروع ≤ 10000$ لا يتجاوز 5 خانات.
    [V13] مسار ل.س يستدعيها بعتبة **9 خانات حصراً**: مبالغ ل.س المشروعة
    تتجاوز 8 خانات بسهولة عند أسعار الصرف الحالية (1000$ @12500 =
    12,500,000 ل.س — 8 خانات) بينما رقم العملية الكلاسيكي 9 خانات
    (288100001) — فالحدان منفصلان لا يتصادمان."""
    return raw.isdigit() and len(raw) >= digits


def _parse_syp_amount(raw: str) -> Optional[Decimal]:
    """[V13] تحليل مبلغ بالليرة السورية بتسامح الإدخال البشري:

    * أرقام عربية-هندية/فارسية → لاتينية.
    * إزالة الألفاظ («ليرة»، «ل.س»، «سورية»، SYP) والمسافات.
    * فاصل الآلاف: "," يُزال دوماً · "." متبوعاً بثلاث أصفار (50.000)
      يُقرأ فاصل آلاف لا كسراً (٥٠٠٠٠).
    * ما تبقى يجب أن يكون أرقاماً (± كسر عشري) — يُرفض العلمي (1e5)
      وأي محارف غريبة (None → رسالة إدخال صحيحة).
    """
    if not raw:
        return None
    s = str(raw).translate(DIGIT_MAP)
    for word in SYP_WORDS:
        s = s.replace(word, "")
    s = s.replace(" ", "").replace(",", "").strip()
    if not s:
        return None
    head, dot, tail = s.partition(".")
    if dot and len(tail) == 3 and set(tail) <= {"0"}:
        s = head + tail          # 50.000 = فاصل آلاف (لا 50 بالضبط)
    if not SYP_RE.match(s):
        return None
    try:
        value = Decimal(s)
    except InvalidOperation:
        return None
    if value.is_nan() or value.is_infinite():
        return None
    return value


def _fmt_syp(x: Decimal) -> str:
    """عرض مبلغ ل.س: صحيح بلا كسور (50,000) أو بكسريه (50,000.50)."""
    return f"{x:,.0f}" if x == x.to_integral_value() else f"{x:,.2f}"


def syp_example(rate: Optional[Decimal]) -> str:
    """[V18.1/F5-3 — قرار F-O3] مثال مبلغ ل.س **ديناميكي** لشاشات الإدخال:
    مكافئ ≈ 5$ بسعر الصرف الحالي، مقرباً إلى أقرب رقم «نظيف» منتهٍ بأصفار
    كافية (رقمان معنويان) وبفواصل الآلاف.

    الأمثلة الرقمية الصلبة (50000) كانت بعملة «قديمة» في لغة المالك بعد
    إعادة هيكلة الليرة فتشتت المستخدم — كل مثال الآن مشتق من السعر الحي
    (لا أرقام صلبة قابلة للتقادم). دالة نقية بلا IO — تُختبر بوحدات خاصة
    (لا منطق في القوالب)."""
    from decimal import ROUND_HALF_UP
    if rate is None or rate <= 0:
        # سعر غير صالح: رحلة الإيداع التلقائي لا تصل هنا أصلاً (تتحول
        # يدوية قبل العرض) — قيمة محايدة دفاعية فقط
        return "0"
    raw = Decimal("5") * Decimal(str(rate))
    digits = len(str(int(raw))) if raw >= 1 else 1
    # رقمان معنويان → رقم نظيف منتهٍ بأصفار (62500 → 63,000 · 6250 → 6,300)
    magnitude = Decimal(10) ** max(0, digits - 2)
    clean = (raw / magnitude).quantize(Decimal("1"),
                                        rounding=ROUND_HALF_UP) * magnitude
    return f"{clean:,.0f}"


async def _syp_rate() -> Optional[Decimal]:
    """[V13] ل.س الحقيقية لكل 1$ = المخزَّن ÷100 (عقد لوحة الأدمن —
    المُخزَّن ×100). غير صالح → None (fail-closed — نفس عقد D13/C-3)."""
    try:
        rate_raw = await settings_service.get_dollar_rate()
    except Exception:
        return None
    rate = Decimal(str(rate_raw)) / Decimal("100")
    if rate <= 0:
        return None
    return rate


def _claim_currency(data: dict) -> str:
    """[V13] عملة ادعاء الزبون من سياق الرحلة (توافق قديم: بلا قيمة =
    دولار كما كان — الرحلات القديمة الجارية لا تتعطل بتحديث النسخة)."""
    return str(data.get("tsa_currency") or "USD").upper()


def _claim_raw_text(data: dict, amount_usd: Decimal) -> str:
    """[V13] النص الخام للادعاء بعملته الحقيقية (صف PENDING يسجّل ما
    ادعاه الزبون فعلاً — شفافية القناة) — ل.س بالس text وإلا الدولار."""
    if _claim_currency(data) == "SYP":
        return str(data.get("amount_syp") or amount_usd)
    return str(amount_usd)


def _claim_display(data: dict, amount_usd: Decimal, lang: str = "ar") -> str:
    """[V13] صدى المبلغ في رسائل الزبون: ل.س + المكافئ بالدولار معاً
    («50,000 ل.س (≈ 4.00$)») أو «20.00$» — الزبون لا يخمن أبداً.

    [V21-NOVA-PARITY] رحلة بلا ادعاء مبلغ (افتتاحية نوفا: زر «تحقق من
    الدفعة» بدل خطوة المبلغ) → المبلغ يُستخلص من عملية التحويل نفسها
    عند التحقق — لا عرض «0.00$» مضلل على بطاقة الرحلة."""
    if _claim_currency(data) == "SYP":
        amount_syp = data.get("amount_syp")
        if amount_syp is not None:
            try:
                return (f"{_fmt_syp(Decimal(str(amount_syp)))} ل.س "
                        f"(≈ {amount_usd:.2f}$)")
            except (InvalidOperation, ValueError):
                pass
    if not amount_usd or amount_usd <= 0:
        return get_text("tsa_dep_amount_auto", lang)
    return f"{amount_usd:.2f}$"


# ══ [V19/PHASE_5/D-8 — O-8] بطاقة الإيداع: رسالة واحدة تُحرَّر عبر الرحلة ═════

def journey_card_text(lang: str, deposit_id, method: str, amount_display: str,
                      status_key: str = "tsa_dep_card_status_tx") -> str:
    """بناء نص بطاقة الرحلة بحالتها — كل الحقول من مصادرها المقفلة
    (قوالب i18n حصراً). سطر الحالة (📊) يُستبدل حسب status_key:
    بانتظار رقم العملية (الافتراضي) ← جارٍ التحقق ← بانتظار الإدارة."""
    base = get_text(
        "tsa_dep_enter_tx", lang, id=int(deposit_id or 0),
        method=str(method or ""), amount=str(amount_display or ""))
    if status_key != "tsa_dep_card_status_tx":
        lines = base.split("\n")
        for i, ln in enumerate(lines):
            if ln.startswith("📊"):
                lines[i] = get_text(status_key, lang)
                break
        base = "\n".join(lines)
    return base


async def store_journey_card(state, message) -> None:
    """تذكّر رسالة البطاقة (chat_id, message_id) في FSM — تُستدعى عند عرض
    الافتتاحية (show_auto_intro) وكل مرة تُنشأ فيها بطاقة بديلة (fallback)."""
    try:
        await state.update_data(
            journey_card_chat_id=message.chat.id,
            journey_card_msg_id=message.message_id)
    except Exception:  # pragma: no cover — FSM بلا تخزين (اختبارات)
        pass


async def journey_card_edit(bot, state, fallback_message, text: str,
                            reply_markup=None) -> bool:
    """تحرير بطاقة الرحلة في مكانها (D-8: رسالة واحدة للرحلة كلها) —
    عند فشل التحرير (رسالة قديمة/محذوفة) تُرسل بطاقة جديدة وتُخزَّن
    مكان القديمة (لا يشعر الزبون بأي انقطاع)."""
    try:
        data = await state.get_data()
    except Exception:
        data = {}
    chat_id = data.get("journey_card_chat_id")
    msg_id = data.get("journey_card_msg_id")
    if chat_id and msg_id and bot is not None:
        try:
            # [V21.3-F1 — جذر بلاغ الميدان «البوت يصبح عشوائي ويرسل العديد
            # من الأزرار»] الاستدعاء كان موضعياً: ``edit_message_text(chat_id,
            # msg_id, text)`` — لكن توقيع aiogram 3.x يضع ``text`` أولاً
            # حصراً (chat_id/message_id معاملات تالية)، فكان النداء يرمي
            # ValidationError في **كل** تحرير للبطاقة → السقوط الدائم لفرع
            # «بطاقة بديلة» (رسالة جديدة بكيبورد خاص عند كل خطوة) — كومة
            # رسائل وأزرار متراكبة بالضبط كما في لقطات الميدان. الاختبارات
            # لم تبصره لأن MockBot لا يتحقق من ترتيب الوسائط. النداء الآن
            # بوسائط كلمات مفتاحية حصراً — يطابق التوقيع مهما تغير موضعُه.
            await bot.edit_message_text(
                text=text, chat_id=chat_id, message_id=msg_id,
                reply_markup=reply_markup, parse_mode="HTML")
            return True
        except Exception as exc:
            # [V20-P3/O-5] «الرسالة لم تتغير» (تكرار نفس حالة الخطأ مرتين)
            # ليس فشلاً — البطاقة تعرض الحالة المطلوبة أصلاً: نجاح صامت بلا
            # بطاقة بديلة (يحرس عقد صفر الرسائل في خطوة الرقم عند التكرار).
            if "not modified" in str(exc).lower():
                return True
            pass  # رسالة قديمة/محذوفة → بطاقة بديلة أدناه
    try:
        sent = await fallback_message.answer(
            text, reply_markup=reply_markup, parse_mode="HTML")
        await store_journey_card(state, sent)
        return True
    except Exception:
        return False
