"""handlers/legacy_buttons.py — Phase 6 / Decoupling.

Catches callback presses and inline queries that reference the Proxy
service whose router was unregistered from the bot in Phase 5
(``proxy module (deleted Phase 7)/`). Without this catch-all, the buttons
would either:

  * Show ``AdminMiddleware``'s generic "⚠️ هذا الإجراء غير متاح." message
    (if the callback is not in ``PREFIX_PERMISSION_MAP``), or
  * Spin forever (if the callback IS in ``USER_BROWSE_PREFIXES`` but no
    router handles it).

The friendly retirement message we serve here is clearer UX for users
who still have OLD in-message buttons from before Phase 5 (e.g. a "my
proxies" navigation button from the Proxy service).

[PHASE_12] the SMS prefixes were REMOVED from this router: the temporary
numbers feature is live again (``modules/sms/``) and its own routers
claim every ``sms_*`` callback first (this router stays registered LAST,
so it only ever catches what nobody else handles). Keeping the SMS
patterns here would have swallowed the live feature's buttons.

This router MUST be registered LAST in ``main.py`` (after every other
router) so that any still-active router can claim its own callbacks
first. We only catch what nobody else handles.

Security note
-------------
The legacy buttons are listed as PUBLIC (``None``) in
``services/permission_service.PREFIX_PERMISSION_MAP`` so they pass
``AdminMiddleware`` and reach this router. That does NOT weaken RBAC:

  * The original Proxy admin handlers are NO LONGER registered as
    routers in ``main.py`` (Phase 5). No matter what permission a legacy
    admin button (e.g. ``proxy_admin_all_prev``) had previously, the
    gated handler cannot fire — only this no-op router catches it.
  * This router is a NO-OP: it only echoes a retirement message. No
    sensitive data is exposed, no state is mutated, no audit log is
    written (the press itself is uninteresting — the service is gone).
"""
import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineQuery

logger = logging.getLogger(__name__)

router = Router(name="legacy_buttons")


# Unified retirement message — shown for every legacy button press.
# Parameterized with the service name (البروكسي) so the user knows which
# service the button referred to.
LEGACY_MESSAGE = (
    "<b>⚠️ هذه الخدمة لم تعد متاحة</b>\n\n"
    "تم إيقاف خدمة {service} نهائياً. لأي استفسار عن طلبك السابق، "
    "تواصل مع الدعم."
)


def _resolve_service_name(callback_data: str) -> str:
    """Map a legacy callback_data string to the service name shown in
    the retirement message.

    Returns ``"البروكسي"`` for anything Proxy-related, and a neutral
    ``"هذه"`` as a fallback (should never trigger in practice — this
    router is only registered for proxy_* prefixes).
    """
    lowered = (callback_data or "").lower()
    if "proxy" in lowered:
        return "البروكسي"
    # [V18 / PHASE_1] كولباكات السحب المتقاعدة (wd:/wdadm:)
    if lowered.startswith("wd:") or lowered.startswith("wdadm:"):
        return "السحب"
    return "هذه"


# Callback filters: any callback that begins with a Proxy prefix. We use
# ``F.data.startswith(...)`` rather than listing every exact callback
# string because some legacy buttons are generated dynamically (e.g.
# ``proxy_act:extend:{proxy_id}``). The prefix matches cover both the
# literal-string buttons and the CallbackData-factory buttons (since the
# factories' ``prefix=`` arguments all start with ``proxy``).
# [PHASE_12] SMS prefixes removed — the live module claims them first.
#
# [V10-DEAD-BUTTONS FIX] كانت القائمة تُمرَّرة كوسائط متعددة
# (``@router.callback_query(*LEGACY_CALLBACK_PATTERNS)``) — وaiogram يدمج
# الوسائط الموضعية بمنطق **AND** (كل الفلاتر معاً) لا OR، فلا يمكن لبيانات
# أن تبدأ بالبادئات الست جميعاً في وقت واحد = المعالج **لا يُطلق أبداً**
# وكل زر قديم كان يسقط في fallback «انتهت صلاحية هذه العملية» بدل رسالة
# التقاعد المقصودة (أثبت ماسح V10 للأزرار الميتة). الأنماط تُدمج الآن
# بعامل ``|`` الصريح (نفس نمط inline_query أدناه).
LEGACY_CALLBACK_PATTERNS = (
    # Proxy user-facing literal
    F.data.startswith("proxy_main")
    # Proxy CallbackData factories — note ProxyMainCallback has prefix="proxy"
    # which collides with the literal "proxy_main" above (startswith is
    # order-insensitive). Listing both is harmless and self-documenting.
    | F.data.startswith("proxy:")
    | F.data.startswith("proxy_buy:")
    | F.data.startswith("proxy_act:")
    | F.data.startswith("proxy_pg:")
    # Proxy admin buttons (AdminMenuCallback with action="proxy_admin_*")
    | F.data.startswith("admin_menu:proxy_admin_")
    # [V18 / PHASE_9 / R-3] صيد كولباكات السحب المتقاعدة (wd:/wdadm:) الذي
    # سُجِّل في PHASE_1 أُزيل هنا كما تنص الخطة — مضى وقت كافٍ على التقاعد،
    # والضغطات المتبقية يلتقطها حرس الكولباكات اليتيمة (fallback_buttons)
    # برسالة انتهاء الصلاحية — لا دوران لا نهائياً ولا انفلات.
)

# [NAV-CAT v3.0 / المرحلة 6 — 6.3] جرد البادئات المتقاعدة في المراحل 0→5:
# **صفر بادئات جديدة أُضيفت هنا** — التحليل الكامل (جرد آلي: كل
# callback_data مبني في modules/handlers/utils/services مقابل معالجات
# startswith/==/in_/CallbackData.filter المسجلة) أثبت أن المراحل 0→5 لم
# تقاعد أي بادئة:
#   * عقد التوافق الخلفي R13 حافظ على كل مسار قائم حياً — البادئات
#     التاريخية (زر شراء SMM القديم، كولباكات الأنبوب «|» في SMS،
#     منتقي خيارات السيرفر، ترقيم باقات المتجر...) ما تزال بمعالجاتها
#     الأصلية أو بمصانعها الموسعة بحقول اختيارية قيم الافتراضي.
#   * النمط الوحيد الذي «تقاعد فعلاً» هو كولباك اسم النسخة في شاشة
#     الاستعادة (P-54: 68+ بايتاً) — لكنه لم يبلغ رسائل المستخدمين أصلاً:
#     تيليجرام ترفض إنشاء الزر المتجاوز 64 بايتاً وقت البناء، فلا رسائل
#     قديمة تحمله في البرية، وبالتالي لا حاجة لالتقاطه هنا. البديل
#     (``admin_db_restore_card:{idx}`` بمؤشر قصير) حي بمعالجه.
#   * أزرار لوحة المزودين القديمة (``adm_prov:`` بلا provider_id بعد
#     ترقية المصنع) لا تنفك — يلتقطها حرس الكولباكات اليتيمة
#     (handlers/fallback_buttons.py — F6/M-02) برسالة انتهاء صلاحية
#     العملية، وهو السلوك المقصود الموثق في المصنع.
# أي إضافة لاحقة إلى هذه القائمة يجب أن تذكر المرحلة/العلة هنا.


@router.callback_query(LEGACY_CALLBACK_PATTERNS)  # [V10] معامل OR واحد
async def handle_legacy_callback(callback: CallbackQuery):
    """Respond to legacy Proxy buttons with an informative message.

    Behavior:
      * ``callback.answer()`` clears the spinner so the button stops
        loading (Telegram's UI convention).
      * ``callback.message.answer(...)`` sends a NEW message with the
        retirement notice. We deliberately do NOT use
        ``callback.message.edit_text(...)`` because (a) the original
        message might be an old order-confirmation that the user wants
        to keep for reference, and (b) editing old messages from a
        different bot revision can fail with "message is too old".
      * We do NOT raise or propagate — the press is uninteresting and
        should not trigger the error handler middleware.
    """
    service = _resolve_service_name(callback.data)
    logger.info(
        "Legacy button pressed: callback_data=%r service=%s user=%s",
        callback.data, service, getattr(callback.from_user, "id", "?"),
    )
    try:
        # answer() clears the spinner on the button — required so the
        # button doesn't keep "loading" indefinitely on the user's side.
        await callback.answer()
    except Exception as e:
        # Best-effort — if answer() fails (e.g. user took too long to
        # press and Telegram no longer accepts the answer), we still
        # want to send the retirement message below.
        logger.debug("callback.answer() failed (continuing): %s", e)
    try:
        await callback.message.answer(LEGACY_MESSAGE.format(service=service))
    except Exception as e:
        # If message.answer() fails (e.g. user blocked the bot), there's
        # nothing we can do — log and move on. Re-raising would just
        # trigger the error handler middleware for no benefit.
        logger.warning(
            "Failed to send legacy retirement message: %s (callback_data=%r)",
            e, callback.data,
        )


@router.inline_query(
    F.query.startswith("proxyc:") | F.query.startswith("proxyi:")
)
async def handle_legacy_inline(query: InlineQuery):
    """Respond to legacy inline queries with an informative message.

    NOTE: This handler is effectively dead code in Phase 6 because
    ``AdminMiddleware`` now rejects ALL inline queries outside the
    registered live prefixes (the ``sms:``/``smsc:`` temporary-numbers
    searches since PHASE_12) before they reach the dispatcher, and shows
    the same switch_pm message itself. We keep this handler for defensive
    documentation: if a future change re-allows proxyc:/proxyi: prefixes
    in ``_KNOWN_INLINE_PREFIXES`` (or if the middleware is bypassed for
    some reason), this handler will catch them and show the retirement
    notice instead of an empty results panel.
    """
    logger.info(
        "Legacy inline query: query=%r user=%s",
        query.query, getattr(query.from_user, "id", "?"),
    )
    await query.answer(
        results=[],
        cache_time=60,
        switch_pm_text="⚠️ خدمة البروكسي لم تعد متاحة",
        switch_pm_parameter="legacy_proxy",
    )
