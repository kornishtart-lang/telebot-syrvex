"""tests/tsa/test_v18_phase1_withdrawal_removal.py — حراس بتر السحب [V18/PHASE_1/O-1].

حراس نهاية المرحلة (بوابة PHASE_1 المقسومة من خطة PLAN_V18 v3.0):

  أ-1  صفر استعمال وظيفي للسحب في الكود التشغيلي (فحص مصدري للملفات
       الحية — استثناء recharge_service.py الموثق حتى PHASE_5/D-2).
  أ-2  لوحة المحفظة لا تولّد أي زر من عائلة السحب (wd:/wdadm:) و/start
       لا يعرض مسار سحب.
  أ-3  (بوابة البطارية الكاملة — يُسجل العدد في STATE.md لا هنا.)
  أ-4  [PHASE_9/R-3 — معكوس] صيد wd:/wdadm: أُزيل من legacy_buttons
       كما تنص الخطة والبادئتان رُفعا من خريطة RBAC (يسقطهما حرس
       الكولباكات اليتيمة برسالة انتهاء الصلاحية).

[PHASE_9/R-3] صيد legacy_buttons للبادئتين أُزيل كما تنص الخطة — الضغطات
المتبقية يسقطها حرس الكولباكات اليتيمة العام (fallback_buttons) ولا تسجيل
RBAC يبقى لهما (UNKNOWN_CALLBACK).
"""
from __future__ import annotations

from pathlib import Path

from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[2]

# الملفات التشغيلية التي يفحصها حارس أ-1 (نفس نطاق grep في الخطة).
_OPS_DIRS = ("services", "modules", "scheduler", "utils", "middlewares",
             "monitoring")
_DOCUMENTED_EXCEPTIONS = (
    # (D-2): recharge_service يستورد WithdrawalRequest حتى PHASE_5
    "services/recharge_service.py",
    # تعليقات الإحالة التاريخية (لا كود وظيفي):
    "modules/admin/handlers/admin_pay_queues.py",
    "scheduler/registration.py",
    "scheduler/tsa_jobs.py",
)


def _op_sources() -> list[Path]:
    out: list[Path] = [ROOT / "main.py"]
    for d in _OPS_DIRS:
        out.extend((ROOT / d).rglob("*.py"))
    return out


def test_guard_a1_no_functional_withdraw_usage():
    """حارس أ-1 — صفر استعمال وظيفي لكلمة payout/withdraw خارج الاستثناءات.

    «الاستعمال الوظيفي» هنا = سطر كود غير تعليق يذكر payout/withdraw
    (استيراد · نداء · صنف · ثابت) — التعليقات التاريخية والتوثيق مسموحة
    (عرف الخطة نفسها).
    """
    offenders: list[str] = []
    import ast
    for f in _op_sources():
        rel = str(f.relative_to(ROOT))
        if rel in _DOCUMENTED_EXCEPTIONS:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Name):
                names.append(node.id)
            elif isinstance(node, ast.Attribute):
                names.append(node.attr)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.ClassDef)):
                names.append(node.name)
            elif isinstance(node, ast.keyword) and node.arg:
                names.append(node.arg)
            for n in names:
                ln = n.lower()
                if "payout" in ln or "withdraw" in ln:
                    offenders.append(f"{rel}:{node.lineno}:{n}")
                    break
    assert not offenders, (
        "استعمال وظيفي للسحب خارج الاستثناءين الموثقين (D-2): "
        f"{offenders[:12]}")


async def test_guard_a2_wallet_keyboard_has_no_withdraw_buttons():
    """حارس أ-2 — لا زر wd:/wdadm: في لوحة المحفظة أبداً (D-1: بتر لا إخفاء)."""
    from utils.keyboards import get_wallet_keyboard
    kb = get_wallet_keyboard("ar", None)
    flat = [b.callback_data for row in kb.inline_keyboard for b in row]
    bad = [c for c in flat if c.startswith(("wd:", "wdadm:"))]
    assert not bad, f"أزرار سحب متبقية في المحفظة: {bad}"
    # أزرار المحفظة الحية بعد V18: الإيداع/معاملاتي/إيداعاتي/رجوع
    assert any(c.startswith("wallet:deposit") for c in flat), flat


def test_guard_a2_no_withdraw_symbols_in_callback_factories():
    """مصانع الكولباك لم تعد تعرف WdCallback/WdAdminCallback (الرموز محذوفة)."""
    src = (ROOT / "utils" / "callback_factories.py").read_text(
        encoding="utf-8")
    assert "class WdCallback" not in src
    assert "class WdAdminCallback" not in src
    import ast
    tree = ast.parse(src)
    names = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    assert "WdCallback" not in names and "WdAdminCallback" not in names


class _FakeCb:
    """كولباك خفيف (نمط test_v12_payment_hub.FakeCb — كائنات aiogram مجمّدة)."""

    def __init__(self, data: str):
        self.data = data
        self.answered: list[str] = []
        self.sent: list[str] = []
        self.bot = MagicMock()
        self.message = MagicMock()
        self.message.answer = AsyncMock(side_effect=self._record)
        self.from_user = MagicMock(id=1, first_name="A")

    def _record(self, text=None, **kw):
        if text:
            self.sent.append(str(text))
        return MagicMock()

    async def answer(self, text=None, show_alert=False, **kw):
        self.answered.append(str(text or ""))
        return True


async def test_guard_a4_reversed_wd_catch_removed():
    """[PHASE_9/R-3] صيد wd:/wdadm: أُزيل من legacy_buttons — الكولباكات
    المتقاعدة لم تعد تلتقطها رسالة الإيقاف (يسقطها حرس اليتامى العام)."""
    from handlers.legacy_buttons import router
    for data in ("wd:withdraw", "wdadm:page", "wdadm:do_approve:12345"):
        cb = _FakeCb(data)
        matched = False
        for handler in router.callback_query.handlers:
            ok, _ = await handler.check(cb, bot=None, handler=handler)
            if ok:
                matched = True
                break
        assert matched is False, f"{data!r} ما زال يُصطاد — الصيد أُزيل في PHASE_9"


def test_guard_a4_middleware_retired_prefixes_unregistered():
    """[PHASE_9/R-3] مدخلا wd:/wdadm: رُفعا من خريطة RBAC — لا تسجيل
    متقاعداً يبقى بعد إزالة الصيد (UNKNOWN_CALLBACK للضغطات القديمة)."""
    from services.permission_service import permission_service
    for prefix in ("wd:", "wdadm:"):
        perm = permission_service.get_permission_for_callback(prefix + "x")
        assert perm == "UNKNOWN_CALLBACK", (
            f"{prefix} يجب ألا تبقى مسجلة — حصلنا {perm!r}")


def test_guard_bonus_deleted_files_stay_deleted():
    """ملفات السحب السبعة لا تعود (حارس البتر الجذري — D-1)."""
    for rel in (
        "modules/wallet/handlers/withdraw_user.py",
        "modules/admin/handlers/admin_withdraw.py",
        "services/payout_service.py",
        "services/payout_guards.py",
        "scheduler/payout_jobs.py",
        "scripts/prove_wd_scale.py",
        "docs/runbooks/tsa-payout-ambiguous.md",
        "services/tsa_transfers.py",
        # [V18/PHASE_10] runbooks هُدمت مع ميزاتها أو أُعيدت تسميتها —
        # المسارات القديمة لا تعود (الأسماء الجديدة: recharge-failed.md
        # وprovider-upstream-downgrade.md).
        "docs/runbooks/tsa-webhook-silence.md",
        "docs/runbooks/tsa-crypto-underpaid.md",
        "docs/runbooks/tsa-recharge-failed.md",
        "docs/runbooks/tsa-upstream-downgrade.md",
    ):
        assert not (ROOT / rel).exists(), f"الملف المحذوف عاد: {rel}"
    # العميل المنتقل موجود في بيت الجديد (قصّ ولصق PHASE_1)
    assert (ROOT / "services" / "payments" / "providers" /
            "tsa_recharge.py").exists()
    # [V18/PHASE_10] الأسماء الجديدة للـ runbooks المحدثة موجودة
    for renamed in ("recharge-failed.md", "provider-upstream-downgrade.md",
                    "crypto-txid-ambiguous.md", "apisyria-activation.md"):
        assert (ROOT / "docs" / "runbooks" / renamed).exists(), renamed
