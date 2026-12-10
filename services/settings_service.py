import json
import logging
from typing import Any, Optional
from database.manager import db_manager

logger = logging.getLogger(__name__)

class SettingsService:
    """
    خدمة إدارة إعدادات البوت (Single Source of Truth for Settings).
    توفر واجهة موحدة للوصول للإعدادات وتمنع التكرار في الاستعلامات.
    """
    
    @staticmethod
    async def get_setting(key: str, default: Any = None) -> Any:
        """جلب قيمة إعداد معين من قاعدة البيانات"""
        return await db_manager.get_setting(key, default)

    @staticmethod
    async def set_setting(key: str, value: Any, admin_id: Optional[int] = None) -> bool:
        """تحديث قيمة إعداد مع توثيق العملية في سجل التدقيق الإداري.

        تم إصلاح عيب الـ non-atomicity.
        الكود القديم كان يُنفِّذ خطوتين في معاملتين منفصلتين:
          1. db_manager.set_setting (يُcommit في معاملته الخاصة)
          2. db_manager.add_audit_log (معاملة منفصلة)
        لو فشلت الخطوة 2، الإعداد تغيّر فعلاً لكن سجل التدقيق مفقود — مما يُكسر
        الضمان التاريخي ويعطِّل التحقيقات الجنائية. الآن: نُنفِّذ كلا العمليتين
        في معاملة واحدة (atomic). لو فشل أحدهما، كلاهما يُلغى.

        يستخدم db_manager.set_setting(session=...) الجديد
        الذي يدعم ON CONFLICT DO UPDATE (PostgreSQL) أو SELECT-then-UPDATE/INSERT
        مع savepoint (SQLite) — خالي من سباق TOCTOU.

        Returns:
            True عند النجاح، False عند الفشل (مع تسجيل الخطأ).
        """
        try:
            str_value = str(value)
            async with db_manager.get_session() as session:
                # [VULN-13.2] كلا العمليتين في نفس الـ session/transaction.
                # لو فشل audit log، الـ setting يُلغى أيضاً (rollback).
                await db_manager.set_setting(key, str_value, session=session)
                if admin_id:
                    await db_manager.add_audit_log(
                        admin_id=admin_id,
                        action="UPDATE_SETTING",
                        target_type="SETTING",
                        target_id=key,
                        details=f"تغيير الإعداد {key} إلى {str_value}",
                        session=session,  # [VULN-13.2] نفس الـ session — atomic
                    )
                await session.commit()
                return True
        except Exception as e:
            logger.error(
                f"set_setting failed for key={key}: {e}",
                exc_info=True,
            )
            return False

    @staticmethod
    async def is_emergency_stop() -> bool:
        """التحقق مما إذا كان وضع الطوارئ (توقف المتجر) مفعلاً"""
        val = await SettingsService.get_setting("emergency_stop", "false")
        return str(val).lower() in ("true", "1", "yes")

    @staticmethod
    async def get_dollar_rate() -> int:
        """[V13-FIN-SCALE] سعر الدولار المُخزَّن — مقياس ×100 (عقد لوحة
        الأدمن: يُدخل 13000 ل.س/$ ← يُخزَّن 1300000). القيمة القديمة
        "13000" كانت بمقياس مغاير (÷100 خطأ مالي 100× عند التثبيت الجديد).
        كل المستهلكين يقسمون المخزَّن على 100 للحصول على ل.س/$ الحقيقية."""
        val = await SettingsService.get_setting("dollar_rate", "1300000")
        try:
            return int(val)
        except (ValueError, TypeError):
            return 1300000

    @staticmethod
    async def get_support_contact() -> str:
        """جلب معرف أو رابط الدعم الفني"""
        return await SettingsService.get_setting("support_contact", "N/A")

    @staticmethod
    async def get_max_daily_orders() -> int:
        """جلب الحد الأقصى المسموح به للطلبات اليومية لكل مستخدم"""
        val = await SettingsService.get_setting("max_daily_orders", "100")
        try:
            return int(val)
        except (ValueError, TypeError):
            return 100

    @staticmethod
    async def get_min_deposit() -> int:
        """جلب الحد الأدنى المسموح به لشحن الرصيد (بالسنتات)"""
        val = await SettingsService.get_setting("min_deposit", "100")
        try:
            return int(val)
        except (ValueError, TypeError):
            return 100

    @staticmethod
    async def get_referral_commission_percentage() -> int:
        """جلب نسبة عمولة الإحالة (كعدد صحيح يمثل النسبة المئوية)"""
        val = await SettingsService.get_setting("referral_commission_percentage", "5")
        try:
            return int(val)
        except (ValueError, TypeError):
            return 5

    @staticmethod
    async def get_signup_bonus_cents() -> int:
        """مكافأة التسجيل للمحيل بالسنتات. 0 = معطل."""
        val = await SettingsService.get_setting(
            "referral_signup_bonus_cents", "100"
        )
        try:
            return max(0, int(val))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    async def get_referral_bonus_recipient() -> str:
        """من يحصل على مكافأة التسجيل: referrer | referred | both.

         الافتراضي هنا وفي config/settings.py هو "both"،
        لكن fallback القيمة غير الصالحة كان يُرجِع "referrer" — يُربك المستخدم
        الذي يرى "both" في الـ admin panel لكن السلوك الفعلي "referrer".
        الآن نُرجِع "both" للقيمة غير الصالحة لمطابقة الافتراضي الموثَّق.
        """
        val = await SettingsService.get_setting("referral_bonus_recipient", "both")
        if val not in ("referrer", "referred", "both"):
            return "both"
        return val

    @staticmethod
    async def get_referral_new_user_bonus_cents() -> int:
        """مكافأة التسجيل للمستخدم الجديد بالسنتات. 0 = معطل."""
        val = await SettingsService.get_setting("referral_new_user_bonus_cents", "100")
        try:
            return max(0, int(val))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    async def get_required_channel_id():
        """جلب معرف القناة الإلزامية. None = معطل."""
        val = await SettingsService.get_setting("required_channel_id", None)
        if not val or str(val).strip() == "":
            return None
        return str(val).strip()

    @staticmethod
    async def get_bot_admin_language() -> str:
        """ جلب لغة الأدمن/البوت للإشعارات والقنوات الإدارية"""
        val = await SettingsService.get_setting("bot_admin_lang", "ar")
        from config.settings import DEFAULT_LANGUAGE  # 
        return str(val).strip().lower() if val in ("ar", "en") else DEFAULT_LANGUAGE  # 

    # ── [PLAN_TSA v2.0 / PHASE_15 — 15-أ-9] إعدادات الدفع التلقائي TSA ─────
    # كل الأعلام تُقرأ false افتراضياً (الخط الأحمر 12: نشر الكود بلا أي
    # تغيير سلوكي حتى يفعّل المشغّل — خطة §15 T0).
    #
    # [V7-PANEL-DRIVEN-CONFIG — قرار المالك الموثَّق 2026-12-03]: خطة أ-9
    # الأصلية تشترط «env **و** KV معاً» للعلم الرئيسي ووجهتي الاستقبال من env
    # حصراً — عملياً فرض ذلك على المشغّل تحرير .env وإعادة تشغيل البوت رغم أن
    # كل شيء آخر يُضبط من اللوحة (تجربة المشغّل الحقيقية: «خطأ حفظ — ينقص في
    # env — أعد التشغيل»). الموحَّد الآن: **KV أولاً** (يُضبط من اللوحة ويسري
    # فوراً بلا إعادة تشغيل) ثم env احتياطاً لمن يفضّل الملف. الافتراضي false
    # محفوظ (T0): لا KV ولا env → معطَّل.

    @staticmethod
    def _env_flag(name: str) -> bool:
        """قراءة علم env بأمان (config.settings مُحاكى في الاختبارات — نمط aluu)."""
        try:
            from config import settings as _settings
            value = getattr(_settings, name, False)
            if isinstance(value, bool):
                return value
        except Exception:
            pass
        import os
        raw = os.getenv(name, "")
        return raw.strip().lower() in ("true", "1", "t", "yes")

    @staticmethod
    async def _kv_flag(key: str) -> bool:
        val = await SettingsService.get_setting(key, "false")
        return str(val).strip().lower() in ("true", "1", "yes")

    @staticmethod
    async def _kv_or_env_flag(kv_key: str, env_name: str) -> bool:
        """[V7] KV أولاً (اللوحة — يسري فوراً) ثم env. لا شيء → false (T0)."""
        val = await SettingsService.get_setting(kv_key, None)
        if val is not None and str(val).strip() != "":
            return str(val).strip().lower() in ("true", "1", "yes")
        return SettingsService._env_flag(env_name)

    @staticmethod
    async def _kv_or_env_str(kv_key: str, env_name: str) -> str:
        """[V7] قيمة نصية KV أولاً ثم env (نص حقيقي حصراً — نمط aluu الحرفي:
        config.settings مُحاكى في الاختبارات فلا يُقبل إلا str)."""
        val = await SettingsService.get_setting(kv_key, None)
        if val is not None and str(val).strip():
            return str(val).strip()
        try:
            from config import settings as _cfg
            value = getattr(_cfg, env_name, "")
            if isinstance(value, str) and value.strip():
                return value.strip()
        except Exception:
            pass
        import os
        return os.getenv(env_name, "").strip()

    @staticmethod
    async def is_tsa_auto_deposit_enabled() -> bool:
        """[V7] علم الدفع التلقائي الرئيسي: KV `tsa_auto_deposit_enabled`
        (يُقلب من زر اللوحة ويسري فوراً) ثم env `TSA_AUTO_DEPOSIT_ENABLED`
        احتياطاً. المستهلكون: توجيه الإيداع + صف الحالة في اللوحة."""
        return await SettingsService._kv_or_env_flag(
            "tsa_auto_deposit_enabled", "TSA_AUTO_DEPOSIT_ENABLED")

    @staticmethod
    async def get_tsa_sham_address() -> str:
        """[V7] وجهة استقبال شام كاش: KV `tsa_sham_address` ثم env."""
        return await SettingsService._kv_or_env_str(
            "tsa_sham_address", "TSA_SHAM_ADDRESS")

    @staticmethod
    async def get_tsa_syriatel_gsm() -> str:
        """[V7] وجهة استقبال سيريتيل كاش: KV `tsa_syriatel_gsm` ثم env."""
        return await SettingsService._kv_or_env_str(
            "tsa_syriatel_gsm", "TSA_SYRIATEL_GSM")

    # ── [V8-JOURNEY-FIX] خصوصية سيريتيل: الكود يظهر للزبون لا الرقم ──

    @staticmethod
    async def get_tsa_syriatel_cash_code() -> str:
        """[V8] كود العرض للزبون: KV `tsa_syriatel_cash_code` ثم env — الرقم
        الحقيقي (get_tsa_syriatel_gsm) يبقى داخلياً للتحقق حصراً ولا يظهر
        للزبون أبداً (طلب المالك: خصوصية التاجر عند تعدد الحسابات)."""
        return await SettingsService._kv_or_env_str(
            "tsa_syriatel_cash_code", "TSA_SYRIATEL_CASH_CODE")

    @staticmethod
    async def get_tsa_syriatel_accounts() -> list:
        """[V8] الحسابات الإضافية (تعدد حسابات سيريتيل — حد إيداع لكل حساب):
        KV `tsa_syriatel_accounts` بصيغة JSON `[{"gsm","code"},...]` — تُدار من
        لوحة الأدمن (🗂 إدارة الحسابات) وتقرأ هنا دفاعياً: أي صفحة تالفة تُتجاهل
        فلا يتعطل مسار الإيداع كله.

        [V22-CAP] عنصر اختياري ثالث ``cap`` (سقف الحساب بالليرة — 0 = تجاري
        بلا سقف): يُحفظ ويُعاد كما ورد (صحيحاً موجباً حصراً) — غيابه يعني سقف
        المتجر الافتراضي (get_tsa_syriatel_capacity_default)."""
        raw = await SettingsService._kv_or_env_str(
            "tsa_syriatel_accounts", "TSA_SYRIATEL_ACCOUNTS")
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            logger.error(
                "tsa_syriatel_accounts KV ليس JSON صالحاً — يُتجاهل: %s",
                raw[:120])
            return []
        accounts = []
        if isinstance(parsed, list):
            for item in parsed:
                if (isinstance(item, dict)
                        and str(item.get("gsm") or "").strip()
                        and str(item.get("code") or "").strip()):
                    row = {
                        "gsm": str(item["gsm"]).strip(),
                        "code": str(item["code"]).strip()}
                    try:
                        cap = int(str(item.get("cap", "")).strip())
                    except (ValueError, TypeError):
                        cap = None
                    if cap is not None and cap >= 0:
                        row["cap"] = cap
                    accounts.append(row)
        return accounts

    # ── [V22-CAP] سعة حساب سيريتيل: الحد الأقصى للرصيد الذي يستوعبه ──

    @staticmethod
    async def get_tsa_syriatel_capacity_primary() -> Optional[int]:
        """[V22-CAP] سقف خاص بالحساب الرئيسي (ل.س): KV ``tsa_syriatel_primary_cap``
        — None يعني سقف المتجر الافتراضي · 0 = تجاري بلا سقف."""
        raw = await SettingsService.get_setting("tsa_syriatel_primary_cap")
        if raw is None or str(raw).strip() == "":
            return None
        try:
            value = int(str(raw).strip())
        except (ValueError, TypeError):
            return None
        return value if value >= 0 else None

    @staticmethod
    async def get_tsa_syriatel_capacity_default() -> int:
        """[V22-CAP] سقف الرصيد الافتراضي لكل حساب سيريتيل (ل.س): KV
        ``tsa_syriatel_capacity_syp`` ثم 15000 (حد سيريتيل الحي بعد تحديث
        2025 — كان 5500 قبله). 0 = «كل الحسابات تجارية بلا سقف» (الدفع
        اليدوي المسجَّل تجارياً — قرار المالك)."""
        raw = await SettingsService._kv_or_env_str(
            "tsa_syriatel_capacity_syp", "TSA_SYRIATEL_CAPACITY_SYP")
        try:
            value = int(str(raw).strip())
        except (ValueError, TypeError):
            return 15000
        return value if value >= 0 else 15000

    @staticmethod
    async def set_tsa_syriatel_accounts(accounts: list,
                                        admin_id: Optional[int] = None) -> bool:
        """حفظ قائمة الحسابات الإضافية (JSON) — أزرار الأدمن وحدها تستدعيها."""
        return await SettingsService.set_setting(
            "tsa_syriatel_accounts", json.dumps(accounts, ensure_ascii=False),
            admin_id=admin_id)

    @staticmethod
    async def is_tsa_local_key_available() -> bool:
        """[V12] مفتاح المحافظ المحلية متاح؟ (المقياس الموحّد الذي تستهلكه
        جاهزية الرحلة وشاشة المفاتيح) · [V18/PHASE_7/D-19] القراءة الموحدة
        المشتركة ``tsa_credentials.read_active_api_key`` — الجديد
        payment_api_key_tsa بسقوط توافقي للقديم tsa_api_key ثم env."""
        from services.tsa_credentials import read_active_api_key
        return bool(await read_active_api_key())

    @staticmethod
    async def is_payment_key_available(provider_name: str) -> bool:
        """[V18/PHASE_7/D-6/D-19] مفتاح مزوّد الدفع متاح؟ **محايد باسم
        المزوّد**: tsa يفوّض للمقياس القائم (is_tsa_local_key_available —
        الجديد ثم القديم ثم env) وغيره ``payment_api_key_{provider}`` (DB
        مشفرة) ثم env ``{PROVIDER}_API_KEY`` — المقياس الواحد لجاهزية
        الرحلات على أي مزوّد (عقد V12 محفوظ — ز-4)."""
        name = str(provider_name or "").strip().lower() or "tsa"
        if name == "tsa":
            return await SettingsService.is_tsa_local_key_available()
        from utils.security import DecryptionError, decrypt_value
        try:
            enc = await SettingsService.get_setting(
                f"payment_api_key_{name}")
            if enc and str(enc).strip():
                try:
                    if decrypt_value(str(enc)):
                        return True
                except DecryptionError:
                    pass
        except Exception:
            pass
        return bool(SettingsService._env_str(f"{name.upper()}_API_KEY"))

    @staticmethod
    def _env_str(name: str) -> str:
        """[V12] قيمة env بأمان: attr config.settings أولاً (اختبارات ترقع
        الوحدة) ثم os.getenv حيّاً (نمط _cfg_str في admin_pay — نفس العقد)."""
        try:
            from config import settings as _cfg
            value = getattr(_cfg, name, "")
            if isinstance(value, str) and value.strip():
                return value.strip()
        except Exception:
            pass
        import os
        return os.getenv(name, "").strip()

    @staticmethod
    async def is_tsa_sham_enabled() -> bool:
        """إيداع شام كاش التلقائي: العلم الرئيسي (KV-أو-env) **و** KV المزوّد."""
        return (await SettingsService.is_tsa_auto_deposit_enabled()
                and await SettingsService._kv_flag("tsa_sham_enabled"))

    @staticmethod
    async def is_tsa_syriatel_enabled() -> bool:
        """إيداع سيريتيل كاش التلقائي: العلم الرئيسي **و** KV المزوّد."""
        return (await SettingsService.is_tsa_auto_deposit_enabled()
                and await SettingsService._kv_flag("tsa_syriatel_enabled"))

    @staticmethod
    async def is_tsa_auto_paused() -> bool:
        """قاطع الدائرة (D10): مفتوح = كل الإيداعات التلقائية تتحول يدوية فوراً."""
        return await SettingsService._kv_flag("tsa_auto_paused")

    @staticmethod
    async def get_tx_recency_hours() -> int:
        """نافذة حداثة رقم العملية بالساعات (D14 — افتراضي 24) — محايدة
        المزوّد [V18/PHASE_4]."""
        val = await SettingsService.get_setting("tx_recency_hours", "24")
        try:
            return max(1, int(val))
        except (ValueError, TypeError):
            return 24

    # [V18/PHASE_4] محايد: القيمة القديمة tsa_tx_recency_hours تُقرأ أولاً
    # (توافق خلفي R13 لمن ضبطها من اللوحة سابقاً).
    @staticmethod
    async def get_tsa_tx_recency_hours() -> int:
        """توافق خلفي — يقرأ tsa_tx_recency_hours القديم إن ضُبط ثم المحايد."""
        legacy = await SettingsService.get_setting("tsa_tx_recency_hours", None)
        if legacy is not None and str(legacy).strip():
            try:
                return max(1, int(legacy))
            except (ValueError, TypeError):
                pass
        return await SettingsService.get_tx_recency_hours()

    # [V18/PHASE_4] عناوين محافظ USDT الثابتة (KV يضبطها الأدمن يدوياً —
    # من list_accounts لدى المزوّد صاحب القدرة · §4.2)
    @staticmethod
    async def get_payment_usdt_address(network: str) -> str:
        """عنوان محفظة USDT المرتبطة للشبكة (فارغ = غير مضبوط → الرحلة
        غير جاهزة — عقد صدق V12)."""
        key = f"payment_usdt_address_{str(network).strip().upper()}"
        val = await SettingsService.get_setting(key, "")
        return str(val or "").strip()

    # [V18/PHASE_4 / D-8] وضع الظل للكريبتو TXID — مفعّل افتراضياً
    @staticmethod
    async def is_payment_crypto_shadow() -> bool:
        """D-8: أول عمليات إيداع USDT-TXID تُسجَّل ولا تُقيَّد رصيداً حتى
        اعتماد أدمن من طابور الإيداعات (افتراضي true — يعالج من يومها
        الأول ملاحظة تدقيق ما بعد V16: «الكريبتو يتجاوز وضع الظل»)."""
        val = await SettingsService.get_setting("payment_crypto_shadow", "true")
        return str(val).strip().lower() in ("true", "1", "yes")

    @staticmethod
    async def get_tsa_max_auto_cents() -> int:
        """سقف الإيداع الفوري بالسنتات (D14 — افتراضي 10000 = $100)."""
        val = await SettingsService.get_setting("tsa_max_auto_cents", "10000")
        try:
            return max(0, int(val))
        except (ValueError, TypeError):
            return 10000

    @staticmethod
    async def is_tsa_shadow_mode() -> bool:
        """وضع الظل (D9 — [V18.1/F2-1 — قرار F-O6] الافتراضي **false**:
        النشر الجديد يبدأ بلا ظل — الإيداع المتحقق يقيَّد فوراً؛ القيم
        المخزنة سلفاً لا تُمس (من قلّب الظل بيده تبقى قيمته محترمة)."""
        val = await SettingsService.get_setting("tsa_shadow_mode", "false")
        return str(val).strip().lower() in ("true", "1", "yes")

    @staticmethod
    async def get_tsa_min_auto_cents() -> int:
        """[V15-MIN-AUTO — طلب المالك 2026-12-06] الحد الأدنى **للإيداع
        التلقائي حصراً** (سريتيل/شام TSA) بالسنتات — منفصل عن ``min_deposit``
        اليدوي الذي لا يُمسّ (طلب صريح: «اليدوي ممتاز لا تلمسه»).

        الافتراضي 10 سنتات ($0.10) ليتمكّن المشغّل من اختبار الرحلة بنفسه
        بمبالغ صغيرة حقيقية (طلب: «قبول 0.1$ لأتمكن من تجربة السريتيل كاش
        بنفسي») — يُقص في 10..1_000_000 (‏$0.10..$10,000) كنطاق سليم."""
        val = await SettingsService.get_setting("tsa_min_auto_cents", "10")
        try:
            cents = int(val)
        except (ValueError, TypeError):
            cents = 10
        clamped = min(1_000_000, max(10, cents))
        if clamped != cents:
            logger.warning(
                "tsa_min_auto_cents=%s خارج المدى 10..1000000 — قُص إلى %s",
                cents, clamped)
        return clamped

    # [V18 / PHASE_4 / D-7] قسم الكريبتو white-label (KV tsa_crypto_enabled
    # · tsa_crypto_lifetime_minutes · tsa_crypto_underpaid_coverage ·
    # tsa_merchant_api_key) حُذف كاملاً — قيم KV ميتة تُنظَّف عند النشر
    # (O-2: قاعدة تُعاد من الصفر).

    @staticmethod
    async def get_tsa_balance_alert_usd() -> int:
        """عتبة تنبيه تحوير أرصدة الاستقبال (OD-13 — افتراضي 150$)."""
        val = await SettingsService.get_setting("tsa_balance_alert_usd", "150")
        try:
            return max(1, int(val))
        except (ValueError, TypeError):
            return 150

settings_service = SettingsService()
