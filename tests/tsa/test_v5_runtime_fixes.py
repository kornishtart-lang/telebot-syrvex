"""tests/tsa/test_v5_runtime_fixes.py — [RUNTIME-FIX-1/2/3] اختبارات انحدار
لمشاكل التشغيل الفعلية التي رفعها المشغّل بعد نشر PHASE_15→PHASE_18:

  (FIX-1) «انتهت صلاحية هذه العملية» في عدة أماكن: زر ⬅️ رجوع
          ``tsaadm:main`` (شاشات المفاتيح/الطوابير/السحب) كان **بلا
          معالج** فيسقط في fallback_buttons — الآن له معالج يعيد رسم
          اللوحة. الاختبار يمر على كل كولباكات لوحة TSA ببيانات pack
          الحقيقية ويطابقها عبر فلاتر aiogram الحقيقية (نفس دلالة
          trigger.check) — أي زر بلا معالج = فشل.
  (FIX-2) فشل الربط مع المزوّد: دمج httpx base_url مع مسار فارغ يولّد
          ``/api/v1/`` (شرطة زائدة) والبوابة الحية تعيد 307 بجسم فارغ
          (httpx لا يتبع التحويلات) — فكان كل نداء محلي/صادر يفشل.
          الاختبار يطالب بالصيغة الحرفية الموثقة (بلا شرطة زائدة) في
          tsa_client وtsa_transfers معاً.
  (FIX-3) معالج مكرر لـ action="wd" في راوترين — يبقى واحداً حصراً.
"""
from __future__ import annotations

import httpx
from aiogram.types import CallbackQuery, Chat, Message, User as TgUser

from services.tsa_client import TsaClient
from services.tsa_transfers import TsaTransfersClient
from utils.callback_factories import TsaAdminCallback


def _cb(data: str) -> CallbackQuery:
    return CallbackQuery(
        id="1", data=data, chat_instance="t",
        from_user=TgUser(id=1, is_bot=False, first_name="A"),
        message=Message(message_id=1, date=1,
                        chat=Chat(id=1, type="private", first_name="A"),
                        text="x"))


async def _first_matching_handler(routers, data: str):
    """أول معالج يطابق (بنفس دلالة TelegramEventObserver.trigger.check)."""
    cb = _cb(data)
    for name, router in routers:
        for handler in router.callback_query.handlers:
            kwargs = {"bot": None, "handler": handler}
            try:
                ok, _ = await handler.check(cb, **kwargs)
            except Exception:
                continue
            if ok:
                return name, getattr(handler.callback, "__name__", str(handler.callback))
    return None, None


# ── FIX-1: كل أزرار لوحة TSA لها معالج (بيانات pack الحقيقية) ─────────────

async def test_fix1_back_button_tsaadm_main_has_real_handler():
    from modules.admin.handlers import (admin_tsa, admin_tsa_queues,
                                        admin_tsa_setup, admin_withdraw)
    routers = [("admin_tsa", admin_tsa.router),
               ("admin_tsa_queues", admin_tsa_queues.router),
               ("admin_tsa_setup", admin_tsa_setup.router),
               ("admin_withdraw", admin_withdraw.router)]
    packed = TsaAdminCallback(action="main").pack()
    name, handler = await _first_matching_handler(routers, packed)
    # قبل الإصلاح: (None, None) — الكولباك يسقط في fallback برسالة
    # «انتهت صلاحية هذه العملية». الآن: معالج حقيقي يعيد رسم اللوحة.
    assert name == "admin_tsa", (
        f"tsaadm:main لا يلتقطه معالج حقيقي (وصل {name!r}) — "
        "زر الرجوع سيعرض «انتهت صلاحية هذه العملية»")


async def test_fix1_every_panel_action_has_a_handler():
    from modules.admin.handlers import (admin_tsa, admin_tsa_queues,
                                        admin_tsa_setup, admin_withdraw)
    routers = [("admin_tsa", admin_tsa.router),
               ("admin_tsa_queues", admin_tsa_queues.router),
               ("admin_tsa_setup", admin_tsa_setup.router),
               ("admin_withdraw", admin_withdraw.router)]
    # كل الأفعال المعلنة في عقد §11 (docstring TsaAdminCallback) + V7
    actions = ("main", "toggle_sham", "toggle_syriatel", "toggle_crypto",
               "toggle_shadow", "toggle_master", "provider",
               "setup_sham", "setup_syriatel",
               "resume", "keys", "keys_local", "keys_crypto",
               "balances", "refresh_bal", "health", "pending", "review",
               "retry", "resolve", "crypto_list", "wd")
    dead = []
    for action in actions:
        packed = TsaAdminCallback(action=action).pack()
        name, _ = await _first_matching_handler(routers, packed)
        if not name:
            dead.append(packed)
    assert not dead, f"أزرار لوحة TSA بلا معالج (ستسقط في fallback): {dead}"


async def test_fix1_back_button_invokes_panel_render():
    """المعالج نفسه يعيد رسم اللوحة (يعتمد tsa_admin_main) — فحص مصدري بسيط
    يثبت الربط بالدالة الصحيحة لا مجرد تسجيل معالج فارغ."""
    from modules.admin.handlers import admin_tsa
    src = open(admin_tsa.__file__, encoding="utf-8").read()
    needle = '@router.callback_query(TsaAdminCallback.filter(F.action == "main"))'
    assert needle in src
    # داخل معالج الرجوع: نداء tsa_admin_main
    start = src.index(needle)
    end = src.index("@router.callback_query", start + len(needle))
    body = src[start:end]
    assert "tsa_admin_main(" in body


# ── FIX-2: الصيغة الحرفية للعنوان (بلا شرطة زائدة) ─────────────────────────

async def test_fix2_local_url_exact_no_trailing_slash():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"user": "shop", "limits": 10})

    client = TsaClient(api_key="k", transport=httpx.MockTransport(handler))
    await client.health_check()
    await client.aclose()
    assert captured["url"] == "https://tsa-api.com/api/v1?resource=status", (
        f"الصيغة الحرفية الموثقة مطلوبة — المرسل: {captured['url']} "
        "(الشرطة الزائدة تجعل البوابة الحية تعيد 307 فارغاً)")


async def test_fix2_local_find_tx_url_exact():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"found": False})

    client = TsaClient(api_key="k", transport=httpx.MockTransport(handler))
    await client.find_sham_tx("123456")
    await client.aclose()
    assert captured["url"].startswith(
        "https://tsa-api.com/api/v1?resource=shamcash&action=find_tx")
    assert "/api/v1/" not in captured["url"], (
        f"شرطة زائدة في المسار → 307: {captured['url']}")


async def test_fix2_transfers_url_exact_no_trailing_slash(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"found": False})

    # _resolve_local_api_key يقرأ DB ثم env — نحقن env للمفتاح (نمط عزل
    # بلا شبكة حقيقية) حتى يصل النداء للمسار المطلوب حصراً.
    import config.settings as _settings
    monkeypatch.setattr(_settings, "TSA_API_KEY", "tsa-test-key", raising=False)
    client = TsaTransfersClient(transport=httpx.MockTransport(handler))
    await client.resolve_sham_recipient("0xabc")
    await client.aclose()
    assert captured["url"].startswith(
        "https://tsa-api.com/api/v1?resource=shamcash&action=resolve"
    ), f"الصيغة الحرفية الموثقة مطلوبة — المرسل: {captured['url']}"
    assert "/api/v1/" not in captured["url"], (
        f"شرطة زائدة في المسار → 307 من البوابة الحية: {captured['url']}")


# ── FIX-3: معالج واحد حصراً لـ action="wd" ─────────────────────────────────

async def test_fix3_wd_handler_registered_exactly_once():
    from modules.admin.handlers import admin_tsa, admin_tsa_queues, admin_withdraw
    routers = [("admin_tsa", admin_tsa.router),
               ("admin_tsa_queues", admin_tsa_queues.router),
               ("admin_withdraw", admin_withdraw.router)]
    packed = TsaAdminCallback(action="wd").pack()
    cb = _cb(packed)
    matches = []
    for name, router in routers:
        for handler in router.callback_query.handlers:
            kwargs = {"bot": None, "handler": handler}
            try:
                ok, _ = await handler.check(cb, **kwargs)
            except Exception:
                continue
            if ok:
                matches.append((name, getattr(handler.callback, "__name__", "")))
    assert matches == [("admin_withdraw", "wd_entry_from_tsa")], (
        f"يجب أن يبقى معالج واحد (admin_withdraw.wd_entry_from_tsa) — وجد: {matches}")
