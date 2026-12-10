"""
services/providers/base.py — العقد المجرد لكل مزود [PHASE_9 / T1].

هذا العقد **مجمّد** (STATE.md §4): كل مزود مستقبلي (SMS/SMM/مزود ألعاب ثانٍ)
يرث BaseProvider بنفس التوقيعات الحرفية أدناه دون تعديل على هذا الملف.
تغيير أي اسم/توقيع في جزء لاحق = مخالفة تُوثَّق في STATE.md §5.

════════════════════════════════════════════════════════════════════════
التزامات المزوّد المحوّل (Adapter Obligations) [PHASE_11 / MP0 — ADR-0022]
— تُجمَّد في STATE.md §4؛ أي خلل فيها = مزود معيب لا يُقبل في السجل:

  1. ترجمة الحالات إلى الخريطة الموحدة (T5.3) حصراً:
     pending | successful | error | cancelled — الحالة من حقل الحالة الحرفي
     عند المزود (ALU: data.status) لا من message أبداً، وpending ليست
     نهائية أبداً.
  2. الحقول المعيارية في الرد الخام (payload) — المسار الموحد
     finalize_provider_order يستهلك هذه الأسماء حصراً:
     reference · status · amount · username (اللقب) · voucher_codes
     (أكواد البطاقات/المفاتيح — تُخزَّن فور الوصول).
  3. خطاف نفاد الحصة خاص بالمزود (is_quota_exhaustion): كل مزود يحدد بنفسه
     دلالة «نفاد الحصة اليومية» (احتياط كتابي مشروع) مقابل «الفشل التقني»
     (منع البيع — فشل مغلق). عند ALU: is_quota_exhaustion_error بتمييز
     رموز 403 (provider_health.py).
  4. المال بـ Decimal حصراً بالدولار USD (التحويل للسنتات في طبقة المتجر).
  5. partner_order_id مقدس: دائماً f"ORD-{order.id}" عاماً عبر كل المزودين
     (idempotency عابر للمزودين — الفهرس الفريد على العمود).
  6. لا نداء HTTP داخل معاملة DB نشطة (CORE-020)، وكل رد/طلب يُسجل عبر
     utils/log_redaction.redact_sensitive.
  7. التسمية: provider_id قصير مستقر (يُخزن في products/orders.provider_code)
     وdisplay_name اسم إداري لا يظهر للزبون النهائي إطلاقاً (قرار PHASE_9).
  8. كل حالة تشغيلية مشتركة (Redis/إعدادات/تنبيهات/advisory) تتبع قوالب
     ADR-0022 حصراً — لا مفتاح عام بلا بادئة مزود إلا عدّادات معرف الطلب
     (dispatch_retries:{order_id}).

القدرات الاختيارية (فحص الاسم/خيارات السيرفرات/مزامنة الكتالوج): تقسيمها
إلى قدرات (SupportsNameCheck…) محكوم بـ ADR-0023 (MP6) — حتى اعتماده يبقى
هذا العقد الكامل مفروضاً والمزود غير الداعم لقدرة يرفضها صراحة بـ
NotImplementedError (لا stub كاذب).
════════════════════════════════════════════════════════════════════════
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal

logger = logging.getLogger(__name__)


# ── أنواع النتائج (عقد الجزء 2 — لا تُعاد تسميتها) ─────────────────────────

@dataclass(frozen=True)
class PlayerCheckResult:
    """نتيجة فحص اسم اللاعب قبل الخصم (المواصفة §3).

    Attributes:
        valid: الصلاحية من الحقل فقط — resp["valid"] == "valid" أو
            resp["success"] is True — لا من HTTP status ولا من message.
        nickname: اللقب المعروض للتأكيد بالترتيب
            username → name → nickname (أول غير فارغ)، أو None.
        quota_remaining: ما تبقى من حصة الفحص اليومية من هيدر
            X-Daily-Remaining إن أعاده المزود (وإلا None).
    """
    valid: bool
    nickname: str | None = None
    quota_remaining: int | None = None


@dataclass(frozen=True)
class ProviderOrderResult:
    """نتيجة إنشاء/مزامنة طلب لدى المزود.

    Attributes:
        status: من data.status حصراً — "pending" | "successful" | "error" |
            "cancelled". pending ليست نهائية (انتظر webhook/المراقب الدوري).
        reference: مرجع المزود (ALU: data.reference مثل API-XXXXXXXXX) —
            يُخزن في orders.provider_order_id.
        amount_usd: المبلغ بالدولار لدى المزود (Decimal — للتكلفة والربح).
        voucher_codes: أكواد بطاقات/مفاتيح إن كان الطلب بطاقة هدية/مفتاح لعبة
            (تُخزَّن فوراً — تبقى متاحة لدى ALU ثلاثة أشهر فقط).
        raw: جسم الرد الخام (dict) للتحقيق — لا يُعرض للمستخدم.
    """
    status: str
    reference: str = ""
    amount_usd: Decimal = Decimal("0")
    voucher_codes: list | None = None
    raw: dict = field(default_factory=dict)


# ── العقد المجرد ────────────────────────────────────────────────────────────

class BaseProvider(ABC):
    """واجهة موحدة لكل المزودين — التنفيذات لا تضيف تواقيع عامة جديدة."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """المعرف القصير المستقر ("aluu") — يُخزن في products.provider_code."""
        raise NotImplementedError

    @property
    @abstractmethod
    def display_name(self) -> str:
        """اسم العرض الإداري ("ALU API") — لا يظهر للزبون النهائي إطلاقاً."""
        raise NotImplementedError

    @abstractmethod
    async def get_balance(self) -> Decimal:
        """رصيد محفظة المزود بالدولار (ALU: GET /api/v.1/balance ←
        data.wallet_balance) — للوحة الأدمن وعتبة الرصيد المنخفض."""
        raise NotImplementedError

    @abstractmethod
    async def check_player(
        self,
        game_code: str,
        user_id: str,
        server_id: str = "",
        charname: str = "",
    ) -> PlayerCheckResult:
        """فحص اسم اللاعب قبل الخصم — إلزامي في رحلة الشراء (الجزء 2)."""
        raise NotImplementedError

    @abstractmethod
    async def create_order(
        self,
        *,
        game_code: str,
        denom: str,
        user_id: str,
        server_id: str = "",
        charname: str = "",
        partner_order_id: str,
        webhook_url: str | None = None,
    ) -> ProviderOrderResult:
        """إنشاء طلب شحن لدى المزود بمفتاح idempotency مقدس (partner_order_id).

        إعادة المحاولة بعد مهلة/5xx بنفس partner_order_id آمنة: المزود يعيد
        الطلب الموجود (409) ولا يشحن مرتين أبداً.
        """
        raise NotImplementedError

    @abstractmethod
    async def check_status_batch(
        self, partner_order_ids: list[str]
    ) -> dict[str, dict | None]:
        """فحص حالة دفعة طلبات (حتى 50 معرفاً للنداء الواحد) — عمل المراقب
        الدوري كل 60 ثانية (الجزء 2). القيمة None = المزود لا يعرف المعرف."""
        raise NotImplementedError

    # ── الكتالوج (للمزامنة لاحقاً — الجزء 2/3؛ ليست abstract عمداً) ──────────

    async def get_games(self) -> list[dict]:
        """قائمة ألعاب/خدمات المزود (ALU: GET /api/v.1/games)."""
        raise NotImplementedError("هذا المزود لا يدعم جلب الكتالوج")

    async def get_products(self, game_code: str) -> list[dict]:
        """باقات/فئات لعبة واحدة بأسعارها الحية (ALU: GET /api/v.1/products/:code)."""
        raise NotImplementedError("هذا المزود لا يدعم جلب المنتجات")

    async def get_server_options(self, game_code: str) -> dict:
        """خيارات السيرفرات للألعاب التي تتطلب serverid
        (ALU: POST /api/v.1/server-options — serverMode: select|manual|none)."""
        raise NotImplementedError("هذا المزود لا يدعم خيارات السيرفرات")

    # ── استراتيجية توقيع الـwebhook [PHASE_11 / MP4 — ADR-0022] ──────────────

    async def verify_webhook(self, headers, raw: bytes) -> bool:
        """[PHASE_11/MP4] التحقق من توقيع حدث webhook وارد لمسار هذا المزود.

        مفوَّضة للمزود حصراً (صيغة التوقيع خاصته): المستقبل العام في
        ``monitoring/health`` يستدعيها بالهيدرات والجسم **الخام** قبل أي
        تحليل للجسم. الافتراضي: False — مزود بلا استراتيجية توقيع لا يقبل
        أحداثاً (fail-closed). السر خاص بمزوده (``{provider_id}_secret_key`` —
        عقد ADR-0022) ويُحل داخل المزود (قراءة طازجة تحترم التدوير الفوري).
        """
        return False

    # ── دورة الحياة ──────────────────────────────────────────────────────────

    async def aclose(self) -> None:
        """تحرير الموارد (العميل HTTP) — افتراضياً لا شيء؛ السجل يحتفظ
        بمزاميل المزود طوال عمر العملية، والدوال لا تفتح موارد وهي معطلة."""
        return None


__all__ = ["BaseProvider", "PlayerCheckResult", "ProviderOrderResult"]
