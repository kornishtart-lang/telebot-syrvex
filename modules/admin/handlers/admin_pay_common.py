"""modules/admin/handlers/admin_pay_common.py — مشتركات شاشات دفع TSA
[V22-CAP-SPLIT — عرف V10-SPLIT: «الوظيفة الجديدة → ملف شقيق»].

جذر الانقسام: ``admin_pay_accounts`` كان يستورد (الرقم/كود التحقق +
TsaSetupState + مساعدات الصلاحية) من ``admin_pay_setup`` بينما
``admin_pay_setup`` يوصّل راوتر الحسابات **في نهايته** — دورة استيراد
تُفجَّر عند استيراد حسابات سيريتيل مباشرة (اختبارات V22 استوردتها أولاً
فانكشف العيب). المشتركات الآن في ورقة بلا استيراد أخوي — الدورة مكسورة
بالتصميم لا بترتيب الاستيراد (ADR-0003: كل مستورد قائم يعمل).

المحتوى: تعابير التحقق (رقم سيريتيل/كود العرض/طول عنوان شام) ·
TsaSetupState (FSM ضبط الوجهات والحسابات — كائن واحد مشترك) ·
``_lang_of`` و ``_is_manage_store`` (نمط FINAL-FIX MOD-005).
"""
from __future__ import annotations

import re

from aiogram.fsm.state import State, StatesGroup

# رقم سيريتيل السوري: 10 أرقام يبدأ بـ09 (شام 09{3,5,8}/سيريتيل 09{5,6,9})
_SYR_GSM_RE = re.compile(r"^09\d{8}$")
_SHAM_ADDR_MAX = 128

# [V8-JOURNEY-FIX] كود العرض للزبون: 4..16 رقماً/حرفاً إنجليزياً (مثال 00293687)
_TSA_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")


class TsaSetupState(StatesGroup):
    """FSM ضبط الوجهات والحسابات — قصير العمر (يُمسح فور الاستقبال).

    [V22-CAP] حالتا السعة: سقف المتجر الافتراضي + تحرير كود/سقف حساب قائم."""
    waiting_sham_address = State()
    waiting_syriatel_gsm = State()
    # [V8] سيريتيل: بعد الرقم (داخلي للتحقق) يُطلب كود العرض الذي يراه الزبون
    waiting_syriatel_code = State()
    # [V8] إدارة حسابات التناوب (تعدد حسابات سيريتيل — حد إيداع لكل حساب)
    waiting_acc_gsm = State()
    waiting_acc_code = State()
    # [V22-CAP] سقف الحساب الافتراضي + تحرير كود/سقف حساب قائم
    waiting_acc_cap = State()
    waiting_acc_edit = State()


def _lang_of(user) -> str:
    from config.settings import DEFAULT_LANGUAGE
    return user.language if user and user.language else DEFAULT_LANGUAGE


async def _is_manage_store(user) -> bool:
    """إعادة فحص داخلية (نمط FINAL-FIX MOD-005) — الميدلوير يفحص البادئة
    وهذا يفحص الدور للرسائل/الـ FSM."""
    from database.constants import UserRole
    return getattr(user, "role", None) in (UserRole.ADMIN, UserRole.SUPER_ADMIN)
