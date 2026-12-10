"""services/syriatel_capacity.py — [V22-CAP] سعة استقبال سيريتيل كاش.

**جذر الخطة (شرح المالك 2026-12-10 — «انت هناك شيء لا تفهم»):** كل حساب
سيريتيل كاش (رقم 09XXXXXXXX + كود عرض 00XXXXXX) يستوعب رصيداً أقصى
**15000 ل.س** بعد تحديث سيريتيل 2025 (كان 5500) — لذلك يضيف التجار
**عدة حسابات/أكواد** (نمط بوت نوفا): الزبون يرى الأكواد كلها ويحوّل إلى
أيٍّ منها، فإذا كان كود ممتلئاً حوّل إلى التالي. الحساب التجاري (مرتبط
بسيريتيل بأوراق رسمية — يقبل الدفع اليدوي) بلا سقف استقبال.

**ما يضيفه هذا المقياس فوق V21.3:** V21.3 يعرض الأكواد ويتحقق مروحاً
لكنه **أعمى عن الامتلاء** — لا يعرف أي كود ممتلئ فلا يستطيع تنبييه
الزبون ولا إدارة الأدمن أرصدتها. هنا:

  * ``account_states()`` — الحالة الموحّدة لكل حساب مؤهل: السقف (الافتراضي
    أو الخاص بالحساب · 0 = تجاري بلا سقف) · الرصيد المقروء (أو غير معروف)
    · المتبقي · الحالة ok/near/full/unknown.
  * ``sync_all_accounts`` / ``sync_stale_accounts`` — قراءة الأرصدة عبر
    الواجهة المحايدة (``syriatel_balance_for`` — نداء لكل gsm بتبريد
    منفصل) مع إيقاع ≥31ث بين النداءين (حد الوثائق: نداءان/دقيقة).
  * ``apply_local_credit`` — بعد كل ائتمان متحقَّق يُرفع الرصيد المحلي
    فوراً (بلا نداء API) فتظهر الحسابات الممتلئة حال إمتلائها.
  * KV التشغيل: ``tsa_syriatel_balances`` = ``{"<gsm>": {"bal","ts"}}``
    — قراءة فقط للعرض؛ الشرح أن «آخر قراءة قبل X د» صادق عن الطابع.

**عقد الخصوصية (V8/D-17) محفوظ:** كل ما يظهر للزبون هو الكود + علامة
الامتلاء — الرقم الحقيقي لا يظهر له في أي مسار من هذا المقياس.
"""
from __future__ import annotations

import asyncio
import logging
import time
from decimal import Decimal
from typing import Optional

logger = logging.getLogger(__name__)

# ── الحالات ────────────────────────────────────────────────────────────────
STATE_OK = "ok"            # يستقبل
STATE_NEAR = "near"        # يقترب من الامتلاء (المتبقي ≤ 15% من السقف)
STATE_FULL = "full"        # ممتلئ — الزبون يحوّل لكود آخر
STATE_UNKNOWN = "unknown"  # الرصيد غير مقروء بعد — لا علامة للزبون

# عتبة «يقترب»: المتبقي ≤ 15% من السقف (15000 → آخر 2250 ل.س)
_NEAR_RATIO = Decimal("0.15")

# KV التشغيل (أرصدة مقروءة): {"gsm": {"bal": "13850", "ts": 1733790000.0}}
_BALANCES_KV = "tsa_syriatel_balances"

# إيقاع قراءات الرصيد: ≥31ث بين نداءين (حد الوثائق الحية: نداءان/دقيقة)
_BALANCE_PACING_S = 31.0

# المهمة الخلفية لزر «🔄 مزامنة الأرصدة» (مرجع يمنع جمع المهام)
_background_sync_task: Optional[asyncio.Task] = None


# ── القراءة والكتابة (KV) ───────────────────────────────────────────────────

async def _read_balances_kv() -> dict[str, dict]:
    from services.settings_service import settings_service
    raw = await settings_service.get_setting(_BALANCES_KV)
    if not raw:
        return {}
    try:
        import json
        parsed = json.loads(str(raw))
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict] = {}
    for gsm, row in parsed.items():
        if isinstance(row, dict):
            out[str(gsm)] = {"bal": str(row.get("bal") or ""),
                             "ts": float(row.get("ts") or 0.0)}
    return out


async def _write_balances_kv(data: dict[str, dict]) -> None:
    import json
    from services.settings_service import settings_service
    await settings_service.set_setting(
        _BALANCES_KV, json.dumps(data, ensure_ascii=False))


async def set_balance(gsm: str, bal) -> None:
    """تسجيل قراءة رصيد لحساب (أفضل جهد — فشل الكتابة لا يُسقط شيئاً)."""
    gsm = str(gsm or "").strip()
    value = Decimal(str(bal or "0"))
    if not gsm:
        return
    data = await _read_balances_kv()
    data[gsm] = {"bal": str(value), "ts": time.time()}
    try:
        await _write_balances_kv(data)
    except Exception as exc:  # أفضل جهد — عرض فقط
        logger.warning("V22-CAP: تعذر حفظ رصيد %s: %s", gsm, exc)


# ── الحالة الموحّدة لكل حساب مؤهل ──────────────────────────────────────────

async def account_states() -> list[dict]:
    """[V22-CAP] مقياس واحد لكل حساب مؤهل (نفس ترتيب syriatel_eligible_accounts:
    الرئيسي ثم الإضافيون). كل صف: gsm · code · cap (0=تجاري بلا سقف ·
    الافتراضي عند غياب الخاص) · bal (Decimal|None) · remaining (Decimal|None)
    · state (ok/near/full/unknown) · bal_age_min (int|None) · primary (bool).

    القراءة KV حصراً (عقد مقياس V12/F4-3: لا نداء API عند الرسم) — الرصيد
    من آخر مزامنة/ائتمان محلي، والحقيقة الحية على بعد ضغطة «🔄 مزامنة»."""
    from services.settings_service import settings_service
    primary_gsm = await settings_service.get_tsa_syriatel_gsm()
    primary_code = await settings_service.get_tsa_syriatel_cash_code()
    default_cap = await settings_service.get_tsa_syriatel_capacity_default()
    primary_cap = await settings_service.get_tsa_syriatel_capacity_primary()
    extras = await settings_service.get_tsa_syriatel_accounts()
    balances = await _read_balances_kv()

    rows: list[dict] = []

    def _row(gsm: str, code: str, primary: bool, cap_override) -> dict:
        gsm, code = str(gsm).strip(), str(code).strip()
        cap = default_cap if cap_override is None else int(cap_override)
        entry = balances.get(gsm)
        bal: Optional[Decimal] = None
        bal_ts: Optional[float] = None
        if entry and str(entry.get("bal") or "").strip():
            try:
                bal = Decimal(str(entry["bal"]))
            except Exception:
                bal = None
            bal_ts = float(entry.get("ts") or 0.0) or None
        if bal is None or cap == 0:
            remaining = None          # غير معروف · أو تجاري بلا سقف
        else:
            remaining = Decimal(cap) - bal
        if bal is None:
            state = STATE_UNKNOWN
        elif cap == 0:
            state = STATE_OK            # تجاري بلا سقف — يستقبل دائماً
        elif remaining <= 0:
            state = STATE_FULL
        elif remaining <= (Decimal(cap) * _NEAR_RATIO):
            state = STATE_NEAR
        else:
            state = STATE_OK
        age_min = (int((time.time() - bal_ts) // 60)
                   if (bal is not None and bal_ts) else None)
        return {"gsm": gsm, "code": code, "cap": cap,
                # [V23-HUB] السقف الخاص الفعلي (None = سقف المتجر الافتراضي
                # — يعرض بلا وسم «سقف خاص» كاذب؛ جذر تشويش لوحة V22)
                "own_cap": (None if cap_override is None
                            else int(cap_override)),
                "bal": bal,
                "remaining": remaining, "state": state,
                "bal_age_min": age_min, "primary": bool(primary)}

    seen: set[str] = set()
    if primary_gsm and primary_code:
        rows.append(_row(primary_gsm, primary_code, True, primary_cap))
        seen.add(primary_gsm)
    for acc in extras:
        gsm = str(acc.get("gsm") or "").strip()
        code = str(acc.get("code") or "").strip()
        if gsm and code and gsm not in seen:
            rows.append(_row(gsm, code, False, acc.get("cap")))
            seen.add(gsm)
    return rows


def state_of_code(states: list[dict], code: str) -> str:
    """حالة كود بعينه (UNKNOWN إن لم يعد معروضاً — رحلة قديمة)."""
    code = str(code or "").strip()
    for row in states:
        if str(row.get("code") or "") == code:
            return str(row.get("state") or STATE_UNKNOWN)
    return STATE_UNKNOWN


# ── الائتمان المحلي (بلا نداء API) ─────────────────────────────────────────

async def apply_local_credit(gsm: str, amount_syp) -> None:
    """[V22-CAP] رصيد الحساب القابض يرتفع بمقدار العملية فور الائتمان —
    بلا نداء API (المصالحة المجدولة تعدّل الحقيقة لاحقاً). أفضل جهد: حساب
    بلا قراءة سابقة يبقى «غير معروف» (لا نضيف فوق مجهول)."""
    gsm = str(gsm or "").strip()
    if not gsm:
        return
    try:
        amount = Decimal(str(amount_syp or "0"))
    except Exception:
        return
    data = await _read_balances_kv()
    entry = data.get(gsm)
    if not entry or not str(entry.get("bal") or "").strip():
        return  # غير معروف — تُسدّه المزامنة الحية
    try:
        current = Decimal(str(entry["bal"]))
    except Exception:
        return
    data[gsm] = {"bal": str(current + amount), "ts": time.time()}
    try:
        await _write_balances_kv(data)
    except Exception as exc:
        logger.warning("V22-CAP: تعذر رفع رصيد %s بعد الائتمان: %s", gsm, exc)


# ── المزامنة (نداء API بإيقاع الوثائق) ─────────────────────────────────────

async def sync_all_accounts(provider=None, *, max_accounts: Optional[int] = None,
                            pacing_s: float = _BALANCE_PACING_S) -> tuple[int, int]:
    """قراءة رصيد كل حساب مؤهل (الرئيسي أولاً) عبر ``syriatel_balance_for``
    بإيقاع ≥31ث بين النداءين (نداءان/دقيقة — §3.5). يعيد (نجح، فشل).

    429 يوقف الجولة فوراً (retry_after للنداء التالي) · فشل حساب واحد لا
    يوقف البقية (عرف V16 للقراءات المستقلة)."""
    from services.payments import get_payment_provider, ProviderRateLimitedError
    if provider is None:
        provider = await get_payment_provider()
    reader = getattr(provider, "syriatel_balance_for", None)
    if reader is None:
        logger.warning(
            "V22-CAP: المزوّد النشط لا يملك syriatel_balance_for — لا مزامنة")
        return 0, 0
    rows = await account_states()
    if max_accounts is not None:
        rows = rows[:max(int(max_accounts), 0)]
    ok = fail = 0
    first = True
    for row in rows:
        gsm = str(row.get("gsm") or "").strip()
        if not gsm:
            continue
        if not first:
            await asyncio.sleep(pacing_s)
        first = False
        try:
            bal = await reader(gsm)
            await set_balance(gsm, bal)
            ok += 1
        except ProviderRateLimitedError as exc:
            logger.warning(
                "V22-CAP: 429 أثناء مزامنة رصيد %s — إيقاف الجولة (%s ث)",
                gsm, getattr(exc, "retry_after", 0))
            break
        except Exception as exc:
            fail += 1
            logger.warning("V22-CAP: فشل قراءة رصيد %s: %s", gsm, exc)
    if ok or fail:
        logger.info("V22-CAP: مزامنة أرصدة — نجح %s / فشل %s", ok, fail)
    return ok, fail


async def sync_stale_accounts(provider=None, limit: int = 2) -> tuple[int, int]:
    """خطوة المهمة المجدولة: قراءة أقدم حسابين (غير المقروء أولاً — الأقرب
    للتقادم أولاً) بإيقاع الوثائق؛ دورة كاملة = ⌈N/2⌉ جولات على N حساباً."""
    from services.payments import get_payment_provider
    if provider is None:
        provider = await get_payment_provider()
    if getattr(provider, "syriatel_balance_for", None) is None:
        return 0, 0
    rows = await account_states()
    # غير المقروء أولاً (رصيد مجهول) ثم الأقدم قراءةً أولاً — دورة كاملة
    # على N حساباً = ⌈N/2⌉ جولات مجدولة (كل جولة حسابان بإيقاع 31ث).
    ordered = sorted(
        rows, key=lambda r: (r.get("bal") is not None,
                              -(r.get("bal_age_min") or 0)))
    ordered = ordered[:max(int(limit), 0)]
    ok = fail = 0
    first = True
    for row in ordered:
        gsm = str(row.get("gsm") or "").strip()
        if not gsm:
            continue
        if not first:
            await asyncio.sleep(_BALANCE_PACING_S)
        first = False
        try:
            bal = await provider.syriatel_balance_for(gsm)
            await set_balance(gsm, bal)
            ok += 1
        except Exception as exc:
            fail += 1
            logger.warning("V22-CAP: فشل قراءة رصيد %s (مهمة): %s", gsm, exc)
    return ok, fail


def spawn_full_sync() -> bool:
    """زر «🔄 مزامنة الأرصدة» للأدمن: جولة كاملة في الخلفية (create_task)
    بلا حجب المعالج — يعيد False إن كانت جولة سابقة ما زالت حية (لا سبام
    نداءات). النتائج تظهر عند إعادة فتح الشاشة (عقد الصدق: لا وعد لحظي)."""
    global _background_sync_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    if _background_sync_task is not None and not _background_sync_task.done():
        return False
    _background_sync_task = loop.create_task(_run_full_sync())
    return True


async def _run_full_sync() -> None:
    try:
        await sync_all_accounts()
    except Exception:
        logger.exception("V22-CAP: جولة المزامنة الخلفية فشلت")
