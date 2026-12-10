from typing import Any, Awaitable, Callable, Dict, Optional, Tuple
from aiogram import BaseMiddleware, types
from aiogram.types import Update
from database.manager import db_manager
from database.constants import UserRole
from config.settings import ADMIN_IDS
import logging
import time
from services.permission_service import permission_service
from utils.translations import get_text, get_user_language  # i18n

logger = logging.getLogger(__name__)

# ── VULN-6.15: Cache force-join channel membership ──────────────────────────
# Telegram API rate limit is ~30 req/s. Calling bot.get_chat_member() on every
# update (when force-join is configured) quickly triggers flood control. We
# cache the membership check result per (user_id, channel_id) for 5 minutes.
# On Telegram API error, we fail CLOSED (deny the request) — never let an
# API hiccup bypass the force-join requirement.
_CHANNEL_MEMBERSHIP_CACHE: Dict[Tuple[int, str], Tuple[bool, float]] = {}
_CHANNEL_CACHE_TTL_SECONDS = 300  # 5 minutes


async def _check_channel_membership_cached(bot, user_id: int, channel_id: str) -> bool:
    """VULN-6.15: Check if user is a member of the required channel, with caching.

    Returns True if the user is a member/admin/creator of the channel.
    Returns False if not a member OR if the Telegram API call fails (fail-closed).
    Caches the result for _CHANNEL_CACHE_TTL_SECONDS to avoid per-update API calls.
    """
    cache_key = (user_id, str(channel_id))
    now = time.time()

    # Cache hit?
    cached = _CHANNEL_MEMBERSHIP_CACHE.get(cache_key)
    if cached is not None:
        is_member, expires_at = cached
        if now < expires_at:
            return is_member

    # Cache miss or expired — call Telegram API
    try:
        # [FORCE-JOIN-FIX] مرّر المعرف بصيغة صحيحة: int للمعرفات الرقمية
        # (النص الرقمي يُفسَّر كـ @username فيفشل النداء دائماً)،
        # و@username كما هو.
        chat_member = await bot.get_chat_member(_parse_channel_ref(channel_id), user_id)
        is_member = chat_member.status in ("member", "administrator", "creator")
    except Exception as e:
        # Fail-closed: treat API error as "not a member" — never bypass force-join.
        # The caller (auth middleware) will show the join prompt and refuse the request.
        logger.warning(
            f"Failed to check channel membership for user={user_id}, "
            f"channel={channel_id}: {type(e).__name__}: {e} — fail-closed (treating as not member)"
        )
        is_member = False

    # Cache the result (including the fail-closed False, with a SHORTER TTL so we
    # retry sooner — a transient API error shouldn't lock the user out for 5 min).
    ttl = _CHANNEL_CACHE_TTL_SECONDS if is_member else 60  # 1 min retry on False
    _CHANNEL_MEMBERSHIP_CACHE[cache_key] = (is_member, now + ttl)
    return is_member


def _invalidate_channel_membership_cache(user_id: Optional[int] = None) -> None:
    """VULN-6.15: Invalidate the membership cache.

    Called when user clicks "check_channel_subscription" button — we want to
    re-check immediately rather than serve a stale cached "not member" result.
    If user_id is None, clears the entire cache.
    """
    if user_id is None:
        _CHANNEL_MEMBERSHIP_CACHE.clear()
    else:
        # Remove all entries for this user (across all channels)
        to_remove = [k for k in _CHANNEL_MEMBERSHIP_CACHE if k[0] == user_id]
        for k in to_remove:
            del _CHANNEL_MEMBERSHIP_CACHE[k]


# ── [FORCE-JOIN-FIX 2026-11-19] ─────────────────────────────────────────────
# العيوب الثلاثة التي كانت تجعل الاشتراك الإجباري "مستحيلاً":
#   (1) معرف القناة الرقمي كان يُخزَّن ويُمرَّر كنص "-1001234567890".
#       عند إرساله كنص لـ get_chat_member يفسّره تيليجرام كـ @username
#       فيفشل النداء بـ "chat not found" (ثم fail-closed) — فيبقى كل
#       المستخدمين محجوبين حتى بعد اشتراكهم فعلياً.
#   (2) رابط الانضمام كان يُبنى من المعرف الرقمي مباشرة:
#       https://t.me/-1001234567890 — رابط غير صالح إطلاقاً (لا يفتح القناة)،
#       فكان المستخدم يرى "-100..." مكان رابط القناة.
#   (3) لوحة الأدمن كانت ترفض الروابط الكاملة (https://t.me/...) أصلاً.
# الإصلاح: (1) نحوّل الأرقام إلى int قبل نداءات API، (2) نحلّ رابطاً
# صالحاً (username أو رابط دعوة) بدل الرابط المكسور.

def _parse_channel_ref(value: str):
    """[FORCE-JOIN-FIX] تحويل قيمة إعداد القناة إلى مرجع صالح لنداءات API.

    "-1001234567890" (نص) → int(-1001234567890) — لأن تيليجرام يفسّر النص
    كـ @username ويفشل النداء. "@name" تبقى كما هي، و"name" تُطبَّع "@name".
    """
    v = str(value).strip()
    if not v:
        return None
    if v.lstrip("-").isdigit():
        return int(v)
    if v.startswith("@"):
        return v
    return "@" + v


# كاش رابط الانضمام (نص الرابط، تاريخ الانتهاء) لكل قيمة إعداد — TTL ساعة
_CHANNEL_JOIN_URL_CACHE: Dict[str, Tuple[str, float]] = {}
_CHANNEL_JOIN_URL_TTL_SECONDS = 3600


async def _resolve_channel_join_url(bot, channel_id_value: str) -> str:
    """[FORCE-JOIN-FIX] بناء رابط انضمام صالح للقناة.

    الأولوية:
      1. الإعداد المخزَّن required_channel_join_url (يُكتب من لوحة الأدمن عند
         حفظ القناة) — بلا أي نداء API.
      2. get_chat → username → https://t.me/username (قناة عامة).
      3. invite_link من كائن get_chat (قناة خاصة).
      4. export_chat_invite_link (يتطلب صلاحية دعوة لدى البوت — best-effort).
      5. fallback: https://t.me/c/<id> (يعمل فقط لمن هو عضو أصلاً) + تحذير
         في السجل يطلب من الأدمن إعادة حفظ القناة من اللوحة.
    النتيجة تُخزَّن مؤقتاً لساعة كي لا تتكرر نداءات API عند كل رفض عضوية.
    """
    key = str(channel_id_value).strip()
    now = time.time()
    cached = _CHANNEL_JOIN_URL_CACHE.get(key)
    if cached is not None and now < cached[1]:
        return cached[0]

    url = ""
    # 1) الإعداد المخزَّن من لوحة الأدمن
    try:
        from services.settings_service import settings_service as _ss
        stored = await _ss.get_setting("required_channel_join_url", "")
        if stored and str(stored).strip():
            url = str(stored).strip()
    except Exception:
        pass  # best-effort — سنكمل بالحل المباشر

    # 2-4) حل مباشر من تيليجرام (يشفي الحالات المحفوظة قبل هذا الإصلاح)
    if not url:
        ref = _parse_channel_ref(key)
        if ref is not None:
            try:
                chat = await bot.get_chat(ref)
                if getattr(chat, "username", None):
                    url = f"https://t.me/{chat.username}"
                else:
                    url = getattr(chat, "invite_link", None) or ""
                    if not url:
                        try:
                            url = await bot.export_chat_invite_link(ref)
                        except Exception:
                            url = ""
            except Exception as e:
                logger.warning(
                    f"[ForceJoin] تعذّر حل رابط القناة {key!r}: {type(e).__name__}: {e}"
                )

    # 5) الملاذ الأخير — رابط داخلي يعمل فقط للأعضاء الحاليين
    if not url:
        digits = key
        if digits.startswith("-100"):
            digits = digits[len("-100"):]
        elif digits.startswith("-"):
            digits = digits[1:]
        url = f"https://t.me/c/{digits}"
        logger.warning(
            "[ForceJoin] لا يوجد رابط انضمام صالح للقناة "
            f"{key!r} — الأدمن يُنصح بإعادة حفظ القناة من "
            "الإعدادات ← الاشتراك الإجباري (أرسل رابط القناة أو @username)"
        )

    _CHANNEL_JOIN_URL_CACHE[key] = (url, now + _CHANNEL_JOIN_URL_TTL_SECONDS)
    return url


class AuthMiddleware(BaseMiddleware):
    """ميدل وير المصادقة: التحقق من هوية المستخدم وإنشاء حسابه إذا لم يكن موجوداً"""
    async def __call__(
        self,
        handler: Callable[[Update, Dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: Dict[str, Any]
    ) -> Any:
        try:
            if isinstance(event, types.Update):
                actual_event = (
                    event.message or
                    event.callback_query or
                    event.edited_message or
                    event.inline_query or
                    event.chosen_inline_result
                )
            else:
                actual_event = event
            if not actual_event:
                # VULN-4.2: Deny by default for unmapped update types.
                # The previous code did `return await handler(event, data)`
                # which bypassed ALL auth (no user loaded, no blocked check,
                # no force-join, no role sync). Update types that land here
                # are: chat_member, my_chat_member, pre_checkout_query,
                # shipping_query, poll_answer, poll, web_app_data,
                # chat_join_request, removed_chat_members, channel_post,
                # edited_channel_post, message_reaction, etc.
                # Codebase audit (D6 sub-agent) confirmed NO router handlers
                # exist for any of these types — `grep -rn "router.chat_member|
                # router.pre_checkout_query|router.poll_answer|router.shipping_query|
                # router.web_app_data" bot/` returns 0 matches. So deny-by-
                # default cannot break any existing handler.
                logger.warning(
                    "Unauthenticated update type bypass attempt "
                    "blocked: %s (update_id=%s)",
                    type(event).__name__,
                    getattr(event, "update_id", "?"),
                )
                return  # do NOT call handler — that would bypass auth
            
            user_id = actual_event.from_user.id
            referrer_id = None
            if isinstance(actual_event, types.Message) and actual_event.text:
                text = actual_event.text.strip()
                start_param = None
                if text.startswith("/start "):
                    start_param = text.split(" ", 1)[1].strip()
                if start_param and start_param.startswith("ref_"):
                    try:
                        referrer_id = int(start_param.replace("ref_", ""))
                    except ValueError:
                        logger.warning(f"معرف المحيل غير صالح: {start_param}")
                        referrer_id = None
            
            # استخدام db_manager مباشرة كونه كائن عالمي
            result = await db_manager.get_or_create_user(
                telegram_id=user_id,
                username=actual_event.from_user.username,
                first_name=actual_event.from_user.first_name,
                last_name=actual_event.from_user.last_name,
                referrer_id=referrer_id
            )
            # MED-04: get_or_create_user يُرجع (user, is_new)
            if isinstance(result, tuple):
                user, is_new = result
            else:
                user, is_new = result, False

            # [BUG-ROOT-REFERRAL] إذا كان user=None (فشل DB) نوقف المعالجة بأمان
            if user is None:
                logger.error(f"[AuthMiddleware] فشل جلب/إنشاء المستخدم {user_id} — إيقاف المعالجة")
                return

            if user:
                # إضافة db_manager إلى البيانات لاستخدامه في الهاندلرز
                data['db_manager'] = db_manager
                data['is_new_user'] = is_new
                data['referrer_id'] = referrer_id
                
                # التأكد من أن المشرف الخارق (المحدد في .env) لديه الدور المناسب دائماً
                if user_id in ADMIN_IDS:
                    if not permission_service.is_super_admin(user.role):
                        await db_manager.update_user_role_atomic(user_id, UserRole.SUPER_ADMIN)
                        user.role = UserRole.SUPER_ADMIN
                elif permission_service.is_super_admin(user.role):
                    # تخفيض إلى ADMIN بدل USER — منع فقدان صلاحيات إداريين شرعيين عند تعديل .env
                    # (SUPER_ADMIN الحقيقيون يُعاد تعيينهم أعلاه؛ من وصل هنا كان في .env سابقاً ثم حُذف)
                    await db_manager.update_user_role_atomic(user_id, UserRole.ADMIN)
                    user.role = UserRole.ADMIN
                    logger.warning(f"[AUTH] user_id={user_id} كان SUPER_ADMIN لكنه غير موجود في ADMIN_IDS — تم تخفيضه إلى ADMIN")
                    
                if user.is_blocked:
                    # رسالة الحظر بلغة المستخدم
                    _lang = get_user_language(user)
                    _blocked_msg = get_text("auth_account_suspended", _lang)
                    if isinstance(actual_event, types.CallbackQuery):
                        await actual_event.answer(_blocked_msg, show_alert=True)
                    elif isinstance(actual_event, types.Message):
                        await actual_event.answer(_blocked_msg)
                    return

                # الاشتراك الإجباري بقناة تيليغرام — الأدمن مستثنى دائماً
                try:
                    from services.settings_service import settings_service as _ss
                    required_channel_id = await _ss.get_required_channel_id()
                    if required_channel_id:
                        # ── استثناءات الفحص ──────────────────────────────────
                        # 1) الأدمن (محدد في .env أو is_staff) مستثنى دائماً
                        is_admin = (
                            user_id in ADMIN_IDS
                            or permission_service.is_staff(user.role)
                        )
                        # 2) أمر /start مستثنى لتجنب حلقة لا نهائية
                        is_start_cmd = (
                            isinstance(actual_event, types.Message)
                            and actual_event.text
                            and actual_event.text.startswith("/start")
                        )
                        # 3) callback التحقق من الاشتراك مستثنى لتجنب الحلقة
                        is_check_cb = (
                            isinstance(actual_event, types.CallbackQuery)
                            and actual_event.data == "check_channel_subscription"
                        )
                        if not is_admin and not is_start_cmd and not is_check_cb:
                            # VULN-6.15: use cached channel membership check instead of
                            # calling bot.get_chat_member() on every update (which was
                            # triggering Telegram flood control under load).
                            is_member = await _check_channel_membership_cached(
                                data["bot"], user_id, required_channel_id
                            )
                            if not is_member:
                                # [FORCE-JOIN-FIX] رابط صالح (username أو دعوة)
                                # بدل الرابط المكسور https://t.me/-100...
                                channel_link = await _resolve_channel_join_url(
                                    data["bot"], required_channel_id
                                )
                                # أزرار الاشتراك بلغة المستخدم
                                _lang = get_user_language(user)
                                keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
                                    [types.InlineKeyboardButton(
                                        text=get_text("auth_join_channel_btn", _lang), url=channel_link
                                    )],
                                    [types.InlineKeyboardButton(
                                        text=get_text("auth_check_subscription_btn", _lang),
                                        callback_data="check_channel_subscription"
                                    )]
                                ])
                                # رسالة الاشتراك بلغة المستخدم
                                _lang = get_user_language(user)
                                join_msg = get_text("auth_must_join", _lang, channel_link=channel_link)
                                if isinstance(actual_event, types.CallbackQuery):
                                    await actual_event.message.edit_text(
                                        join_msg, reply_markup=keyboard
                                    )
                                    await actual_event.answer()
                                elif isinstance(actual_event, types.Message):
                                    await actual_event.answer(join_msg, reply_markup=keyboard)
                                return
                except Exception as _fj_err:
                    # Fail-Closed: عند فشل التحقق نرفض الطلب بدل تمريره
                    # تمرير الطلب بدون تحقق يتيح تجاوز القناة الخاصة عند أي خطأ Telegram API
                    logger.error(f"[ForceJoin] خطأ في التحقق من الاشتراك — رفض الطلب (Fail-Closed): {_fj_err}")
                    try:
                        _lang = get_user_language(user)
                        _err_msg = get_text("auth_check_failed_retry", _lang)
                        if isinstance(actual_event, types.CallbackQuery):
                            await actual_event.answer(_err_msg, show_alert=True)
                        elif isinstance(actual_event, types.Message):
                            await actual_event.answer(_err_msg)
                    except Exception:
                        pass  # فشل إرسال رسالة الرفض — غير حرج 
                    return  # رفض الطلب دون تمريره

                data['user'] = user
            
            return await handler(event, data)
        except Exception as e:
            # [VULN-12.5] Don't silently swallow exceptions.
            # Previously this block logged at ERROR and returned — the bot appeared
            # unresponsive to the user, and the outer ErrorHandlerMiddleware never
            # saw the exception (so it couldn't log the full traceback or alert
            # admins). Now we:
            # 1. Log with full traceback.
            # 2. Alert admins via _notify_admins_critical_failure (deduped via alert_key).
            # 3. Show a best-effort error to the user.
            # 4. Re-raise so ErrorHandlerMiddleware can do its own logging/alerting.
            # Zero-Trust is preserved: data['user'] is unset, so even though we
            # re-raise, the outer handler will not pass the request through — it
            # returns None after showing its friendly error message.
            import traceback as _tb_mod
            logger.error(
                f"AuthMiddleware critical failure: {e}\n"
                f"{_tb_mod.format_exc()}",
                exc_info=True,
            )

            # 1. Alert admins (deduped via alert_key — won't flood on storms).
            try:
                from services.notification_admin_alerts import _notify_admins_critical_failure
                await _notify_admins_critical_failure(
                    message=(
                        f"🚨 AuthMiddleware FAILED: "
                        f"{type(e).__name__}: {str(e)[:300]}. "
                        f"User updates may be dropped — bot may appear unresponsive. "
                        f"See error logs for full traceback."
                    ),
                    alert_key="auth_middleware_failure",
                )
            except Exception as notify_e:
                logger.error(
                    f"Failed to notify admins of AuthMiddleware failure: {notify_e}"
                )

            # 2. Best-effort user feedback. The outer ErrorHandlerMiddleware will
            # ALSO show a friendly message, but that one is generic — this one
            # is a hint that the issue is on the auth side specifically.
            try:
                if isinstance(event, types.Update):
                    _ev = (
                        event.message or
                        event.callback_query or
                        event.edited_message or
                        event.inline_query
                    )
                    if _ev is not None:
                        if isinstance(_ev, types.CallbackQuery):
                            await _ev.answer("⚠️ حدث خطأ داخلي. حاول لاحقاً.", show_alert=True)
                        elif isinstance(_ev, types.Message):
                            await _ev.answer("⚠️ حدث خطأ داخلي. حاول مرة أخرى لاحقاً.")
            except Exception:
                pass  # best-effort — outer handler will retry

            # 3. Re-raise so ErrorHandlerMiddleware can log the full traceback
            # and apply its own friendly-error fallback.
            raise

class AdminMiddleware(BaseMiddleware):
    """ميدل وير الإدارة: التحقق من صلاحيات المستخدم قبل تنفيذ العمليات الحساسة"""

    # [PHASE_10.P3v2 / S1] ثوابت مستوى الوحدة (كانت محلية داخل __call__) —
    # أصبحت قابلة للاستيراد في اختبارات حارس RBAC المقترنة (الخط الأحمر 12:
    # كل بادئة callback_data جديدة تُولَّد في المعالجات يجب أن تُسجَّل هنا أو
    # في PREFIX_PERMISSION_MAP، ويومئ الاختبار العام إلى أي نسيان).
    USER_CALLBACKS = [
        "browse_categories", "my_account", "my_orders", "support",
        "select_language", "wallet_main", "back_to_main",
    ]

    # بادئات التصفح المفتوحة لكل المستخدمين — [S1] إضافة srvopt:/srvpage:
    # (أزرار اختيار السيرفر وترقيم صفحاته من E-06) كانت غائبة فكان الميدلوير
    # يرفضها بـ UNKNOWN_CALLBACK قبل وصولها للمعالج — مسار serverMode=select
    # مكسور كلياً حتى لـ SUPER_ADMIN (عائدة فحص P3v2 رقم S-01). التسجيل في
    # الموضعين معاً (هنا + PREFIX_PERMISSION_MAP) هو عرف RBAC-SYNC-FIX.
    USER_BROWSE_PREFIXES = (
        "category:browse", "category:view",   # تصفح الأقسام
        "product:view", "product:buy_now",    # عرض المنتج + الشراء
        # [RBAC-SYNC-FIX] إضافة للسلة — كانت غائبة فكان الميدلوير
        # يرفض زر "أضف للسلة" بـ UNKNOWN_CALLBACK حتى للمشرف الخارق.
        "product:add_to_cart",
        "wallet:", "dep_method:", "lang:",    # المحفظة + الإيداع + اللغة
        "main_menu:", "cancel:",              # القائمة الرئيسية + الإلغاء
        "skip_coupon", "skip_player_id",      # تخطي خطوات الشراء
        "cancel_purchase", "confirm_final_purchase",  # تأكيد/إلغاء الشراء
        # [PHASE_10.P3v2 / S1] أزرار السيرفرات (select) وترقيمها.
        "srvopt:", "srvpage:",
        # [NAV-CAT v3.0 / المرحلة 4 — RBAC-SYNC-FIX] زر [⬅️ رجوع] في خطوات
        # المعرف/السيرفر/الاسم برحلة الشراء (purchase_back:*) + أزرار كمية
        # السلة (CartCallback — cart:qty_inc/qty_dec) — كلاهما تصفح عام
        # داخل FSM المستخدم نفسه (مسجل هنا وفي PREFIX_PERMISSION_MAP معاً).
        "purchase_back:", "cart:",
        # [PHASE_10.P3 / F3] شاشات «طلباتي» الموحدة: الترقيم والتفاصيل
        # (فحص ملكية الطلب داخل المعالج — order.user_id == user.telegram_id).
        "myord:", "my_order:",
        # [PHASE_10.P3 / F4 → NAV-CAT v3.0 / المرحلة 2 — P-20] ترقيم صفحات
        # قائمة باقات القسم للزبون (prods:{category_id}:{page} و
        # prods:{category_id}:{page}:{sort} — تصفح متجر بلا أي فعل إداري).
        "prods:",
        # [PHASE_10.P3v2 / CAT] بحث الألعاب — فتح/إلغاء (حالة FSM قصيرة
        # للمستخدم نفسه بلا أي فعل إداري).
        "search_open", "search_cancel",
        # [PHASE_12 / خطة النقل §4.3 بند 8] بادئات ميزة الأرقام المؤقتة —
        # نفس قائمة المصدر + امتدادات الخطة (sms_prov:/sms_ord:/
        # sms_pick_ctr|/sms_back_to_countries|)؛ الصلاحيات الفعلية للأدمن
        # محكومة في PREFIX_PERMISSION_MAP والملكية تُفحص داخل المعالجات.
        "smsprice|", "sms_countries|", "sms_confirm_purchase",
        "sms_refresh|", "sms_cancel|", "sms_resend|",
        "sms_history", "sms_main",
        "sms_prov:", "sms_ord:",
        "sms_pick_ctr|", "sms_back_to_countries|",
        # [NAV-CAT v3.0 / المرحلة 3 — RBAC-SYNC-FIX] مداخل التصفّح/البحث/
        # السجل الجديدة للأرقام — مسجَّلة هنا وفي PREFIX_PERMISSION_MAP
        # معاً (None = تصفح عام؛ الملكية تُفحص داخل المعالجات).
        "sms_browse", "sms_cat:", "sms_ctr:",
        "sms_search", "sms_search:", "sms_hist:",
        # [PHASE_14 / خطة §4-8] بادئات ميزة خدمات السوشيال ميديا — مداخل
        # المستخدم العامة (الصلاحيات الفعلية للأدمن محكومة في
        # PREFIX_PERMISSION_MAP والملكية تُفحص داخل المعالجات).
        "smm_main", "smm_history",
        "smm_confirm_purchase", "smm_change_link",
        "smm_prov:", "smm_ord:",
        # [RBAC-SYNC-FIX 2026-12 / V3-N1] زر المستخدم [🔄 إعادة حساب السعر]
        # في شاشة انتهاء صلاحية قفل السعر (smm_user_input.py:264 — من إصلاح
        # P-58 نفسه): كان غير مسجل فكان الميدلوير يرفضه بـ UNKNOWN_CALLBACK
        # قبل وصوله للمعالج، فيرى العميل «هذا الإجراء غير متاح» بدل استرداد
        # رحلته. تصفح عام داخل FSM المستخدم نفسه (مسجل هنا وفي
        # PREFIX_PERMISSION_MAP معاً كعرف RBAC-SYNC-FIX).
        "smm_recalc_price",
        # [PLAN_TSA v2.0 / PHASE_15 — ج-10 / الخط الأحمر 11] بادئات ميزة TSA
        # العامة للمستخدمين — مسجلة هنا وفي PREFIX_PERMISSION_MAP معاً كعرف
        # RBAC-SYNC-FIX (الملكية/الحالة تُفحص داخل المعالجات):
        # tsa_net: اختيار شبكة الكريبتو · depcry: إلغاء/إعادة الكريبتو ·
        # whis: معاملاتي (فحص الملكية داخل المعالج). [V18/PHASE_1] بادئة
        # wd: رُفعت من هنا (السحب متقاعد) — وصيدها المؤقت في legacy_buttons
        # أُزيل بدوره في PHASE_9 (R-3: يسقطها حرس الكولباكات اليتيمة) +
        # الكولباكان النصيان داخل FSM المستخدم: tsa_fallback_photo (F-4)
        # وrech_go (18-ط).
        "tsa_net:", "depcry:", "whis:",
        "tsa_fallback_photo", "rech_go",
        # [V18/PHASE_4] رحلة USDT-TXID الجديدة (نسخ العنوان/إعادة الإدخال)
        "txidcopy:", "txidret",
        # [V18/PHASE_6] رحلة فئات الشحن (اختيار الفئة)
        "rechcat:",
        # [V13-CURRENCY-NATIVE] زرّا اختيار عملة شام كاش (ل.س/$) — داخل
        # FSM المستخدم نفسه (الحارس الحقيقي: سياق tsa_sham داخل المعالج)
        # — مسجلة هنا وفي PREFIX_PERMISSION_MAP معاً كعرف RBAC-SYNC-FIX.
        "tsa_curr_syp", "tsa_curr_usd",
        # [V21-NOVA-PARITY] زر «✅ تحقق من الدفعة» في افتتاحية سيريتيل
        # (نقطة تحوّل الرحلة داخل FSM المستخدم — الحارس الحقيقي: سياق
        # tsa_syriatel داخل المعالج) — مسجل هنا وفي PREFIX_PERMISSION_MAP
        # معاً كعرف RBAC-SYNC-FIX.
        "tsa_verify_payment",
    )

    # [P3-V2 / AD-7 / AD-09-13] خريطة أوامر بلا معالجات أُفرغت — كان فيها
    # تسعة أوامر (/admin /stats /users...) لا يوجد لها أي معالج Command
    # في المستودع (البوت يقاد بالأزرار حصراً): بوابة صلاحيات لأوامر لا
    # تنفذ شيئاً = انطباع زائف بالدعم. الآلية تبقى نقطة الامتداد يوم
    # تضاف أوامر فعلية (سجّل الأمر هنا + أنشئ معالجه معاً).
    ADMIN_COMMAND_PERMISSIONS = {}

    async def __call__(
        self,
        handler: Callable[[Update, Dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: Dict[str, Any]
    ) -> Any:
        try:
            user = data.get("user")
            # Zero-Trust: رفض الطلب عند غياب المستخدم بدل تمريره —
            # التمرير يسمح بتجهيل layer الميدلوير والوصول للـ handlers دون مصادقة
            if not user:
                logger.warning("[AdminMiddleware] No user in data — rejecting request (zero-trust)")
                return
                
            from aiogram.types import Message, CallbackQuery, Update, InlineQuery
            # VULN-4.3: Handle InlineQuery explicitly. Previously the
            # AdminMiddleware silently passed InlineQuery events through to
            # the handler with no RBAC check, because neither _event_cb nor
            # _event_msg was set. Defense-in-depth: even though no admin
            # inline-query handlers exist today, we route InlineQuery
            # through a dedicated branch so future admin inline-query
            # handlers inherit RBAC by default.
            _event_inline = None
            if isinstance(event, Update):
                _event_cb = event.callback_query
                _event_msg = event.message
                _event_inline = event.inline_query  # VULN-4.3
            elif isinstance(event, CallbackQuery):
                _event_cb = event
                _event_msg = None
            elif isinstance(event, Message):
                _event_cb = None
                _event_msg = event
            elif isinstance(event, InlineQuery):  # VULN-4.3
                _event_cb = None
                _event_msg = None
                _event_inline = event
            else:
                _event_cb = None
                _event_msg = None
                _event_inline = None
            # VULN-4.3: InlineQuery handling — currently all inline queries
            # in the codebase are user-facing. If a future admin inline query
            # is added, it MUST be filtered here by query prefix and checked
            # via permission_service.
            if _event_inline is not None:
                # Known-prefixes tuple: any inline query NOT starting with a
                # registered prefix is denied explicitly with a switch_pm
                # message ("⚠️ هذه الخدمة لم تعد متاحة") so users see a
                # friendly notice instead of an empty results panel.
                #
                # [PHASE_12] the tuple carries the LIVE inline handlers'
                # prefixes (fail-closed for everything else). Before the
                # SMS-numbers feature it was empty — now it lists the sms:
                # service search and smsc: country search of modules/sms/
                # (the exact pattern the source repo used for its own live
                # inline prefixes proxyc:/proxyi:).
                # [PHASE_14] بادئة البحث inline لميزة SMM (smm:) — نفس
                # التسجيل (درس hotfix-2: أي بادئة حية غير مسجلة تُرفض هنا
                # فتُعطَّل الميزة كلها بصمت).
                _inline_query = _event_inline.query or ""
                _KNOWN_INLINE_PREFIXES = ("sms:", "smsc:", "smm:")
                if not _inline_query.startswith(_KNOWN_INLINE_PREFIXES):
                    logger.warning(
                        "Unregistered inline query prefix denied: "
                        "%r (user=%s, role=%s)",
                        _inline_query[:30], user.telegram_id, user.role,
                    )
                    try:
                        # Show a friendly "service retired" message via the
                        # `switch_pm` button at the top of the inline results
                        # panel. The button text matches the legacy_buttons.py
                        # callback message for visual consistency. The
                        # `switch_pm_parameter` lets us route the user to a
                        # /start legacy handler if we want to show full
                        # details (currently not implemented — the button
                        # just opens a PM with the bot).
                        await _event_inline.answer(
                            results=[],
                            cache_time=60,
                            switch_pm_text="⚠️ هذه الخدمة لم تعد متاحة",
                            switch_pm_parameter="legacy_inline",
                        )
                    except Exception:
                        pass
                    return
                return await handler(event, data)
            if _event_cb:
                callback_data = _event_cb.data
                
                # التحقق من الاستدعاءات المسموح بها لجميع المستخدمين (بدون صلاحيات خاصة)
                # [PHASE_10.P3v2 / S1] الثوابت صارت على مستوى الصف (قابلة
                # للاستيراد في اختبار الحارس) — نفس القيم، لا تغيير سلوك.
                if callback_data in self.USER_CALLBACKS:
                    return await handler(event, data)
                
                # السماح بأزرار تصفح الأقسام والمنتجات للمستخدمين العاديين
                # TECH-06: توسيع القائمة لتشمل جميع callbacks المستخدم العادي.
                # Legacy callback prefixes from retired services are kept
                # PUBLIC (None) in PREFIX_PERMISSION_MAP, so AdminMiddleware
                # still lets them through, and they reach
                # handlers/legacy_buttons.py (registered LAST in main.py) which
                # shows a friendly "service retired" message instead of the
                # generic "غير متاح" rejection.
                if any(callback_data.startswith(p) for p in self.USER_BROWSE_PREFIXES):
                    return await handler(event, data)

                # جلب الصلاحية المطلوبة لهذا الاستدعاء
                required_permission = permission_service.get_permission_for_callback(callback_data)

                # Fail-CLOSED للـ callbacks غير المُسجَّلة في الخريطة —
                # sentinel "UNKNOWN_CALLBACK" يعني غير مُسجَّل → رفض بدل التمرير لمنع تصعيد الصلاحيات الكامن
                # (يحمي من نسيان تسجيل callback إداري جديد في PREFIX_PERMISSION_MAP)
                if required_permission == "UNKNOWN_CALLBACK":
                    logger.warning(
                        f"[RBAC] Unregistered callback denied: {callback_data} "
                        f"(user={user.telegram_id}, role={user.role})"
                    )
                    await _event_cb.answer("⚠️ هذا الإجراء غير متاح.", show_alert=True)
                    return

                # None يعني PUBLIC — مسجَّل صراحةً في الخريطة بقيمة None (مثل category:browse)
                if required_permission is None:
                    return await handler(event, data)

                if not permission_service.has_permission(user.role, required_permission):
                    logger.info(f"[DEBUG] callback_data={callback_data} role={user.role}")
                    logger.warning(f"محاولة وصول غير مصرح بها: المستخدم {user.telegram_id} (الدور: {user.role}) حاول تنفيذ {callback_data} (المطلوب: {required_permission})")
                    await _event_cb.answer("⚠️ ليس لديك الصلاحية الكافية لتنفيذ هذا الإجراء.", show_alert=True)
                    return

            elif _event_msg and _event_msg.text:
                # HIGH-04 FIX: فحص الصلاحيات على أوامر الرسائل الإدارية أيضاً
                msg_text = _event_msg.text.strip().split()[0].lower()
                required_permission = self.ADMIN_COMMAND_PERMISSIONS.get(msg_text)
                if required_permission:
                    if not permission_service.has_permission(user.role, required_permission):
                        logger.warning(f"محاولة وصول غير مصرح بها عبر رسالة: المستخدم {user.telegram_id} (الدور: {user.role}) حاول تنفيذ الأمر {msg_text} (المطلوب: {required_permission})")
                        await _event_msg.answer("⚠️ ليس لديك الصلاحية الكافية لتنفيذ هذا الأمر.")
                        return
                        
            return await handler(event, data)
        except Exception as e:
            import traceback
            logger.error(f"خطأ في AdminMiddleware: {e}\n{traceback.format_exc()}")
            # Zero-Trust: عند أي استثناء في فحص الصلاحيات نوقف التنفيذ
            return