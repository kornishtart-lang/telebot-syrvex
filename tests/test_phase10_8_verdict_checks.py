"""tests/test_phase10_8_verdict_checks.py — Phase 10.8 agent-driven verdict checks
================================================================================

PROMPT_PHASE_10.8 §10.8.1 defines three **verdict checks** that the contract
says the agent drives itself ("Checks 9 and 11 you drive yourself — scheduler
invocation path / crafted callback via test — with the operator only
observing"; check 5 is operator-visible but its code contract is asserted
here so the staging run only has to confirm the rendered menu):

  * **Check 5**  — admin panel has NO SMS/Proxy sections (menu shows only
    the live sections).  Code-path evidence: the exact section list emitted
    by ``get_admin_main_menu`` for a super_admin, cross-checked against the
    retired-prefix ban. (Complements tests P60/P61 in test_v5_complete.py,
    which ban sms_/proxy_ prefixes — this test pins the FULL live list.)

  * **Check 9**  — manual run of ``reconcile_missing_referral_commissions_task``
    via the scheduler path, no ImportError/AttributeError.  Evidence:
    (a) ``register_all_jobs`` binds the REAL task callable under job id
    ``commission_reconcile_missing`` with the documented cadence
    (interval 5 min, max_instances=1, args=[bot]); (b) awaiting the task
    against a seeded DB actually reconciles a missing commission
    (500 cents = 5% of a 10,000-cent COMPLETED order, default percentage);
    (c) the task is a safe no-op on a clean DB.

  * **Check 11** — legacy button press (e.g. ``sms_main``) reaches the
    Phase-6 catch-all handler and gets the friendly retirement message with
    NO admin-perm rejection.  Evidence: (a) the crafted callback drives
    ``handle_legacy_callback`` and produces the retirement text
    («هذه الخدمة لم تعد متاحة» + service name); (b) the permission map
    resolves ``sms_main`` / ``proxy_main`` / ``sms_admin_main`` to PUBLIC
    (``None``) — the AdminMiddleware never rejects them, per the Phase-6
    security design (see handlers/legacy_buttons.py docstring).

These tests are the CODE-PATH half of the evidence. The LIVE staging half
(menu screenshot for 5; scheduler-path manual run observed on ``test_bot``
for 9; a real press/crafted callback on the staging bot for 11) still runs
on the staging stack per the [OPERATOR] protocol and is recorded in
``docs/qa/TEST_CHECKLIST.md`` rows 5/9/11.
"""
from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

# ─── Check 5 ──────────────────────────────────────────────────────────────────
from utils.keyboards import get_admin_main_menu


# The live admin-panel sections as of v2.1.0 (utils/keyboards.get_admin_main_menu).
# Anything NOT in this set that appears in the menu is a finding; anything in it
# that disappears is also a finding (regression of a live feature).
# [PHASE_9 / T10] "providers" joined the live set by an explicit workorder
# (لوحة «⚙️ المزودون» — manage_products) — an intentional, documented addition,
# not silent drift; the guard keeps guarding everything else.
# [PHASE_12] "sms" (الأرقام المؤقتة — adm_btn_sms → sms_admin_main، literal
# callback not admin_menu:) joined the live set by the transfer workorder
# (manage_settings) — SMS is a LIVE section again, only proxy stays retired.
# [PHASE_13 / عيب 1] "sms" غادر مجموعة الأقسام الحية في اللوحة الرئيسية
# (U4): الدخول الإداري الوحيد عبر جذر المزودين ← صف SMSPool (يغطيه
# test_root_menu_renders في tests/test_phase9_admin_providers.py).
LIVE_ADMIN_SECTIONS = {
    "categories",   # adm_btn_categories  — manage_products
    "products",     # adm_btn_products    — manage_products
    "orders",       # adm_btn_orders      — manage_orders
    "users",        # adm_btn_users       — manage_users
    "settings",     # adm_btn_settings    — manage_settings
    "broadcast",    # adm_btn_broadcast   — broadcast
    "coupons",      # adm_btn_coupons     — manage_coupons
    "stats",        # adm_btn_stats       — view_stats
    "report_24h",   # btn_report_24h      — view_stats
    "export_users", # btn_export_users    — view_stats
    "providers",    # adm_btn_providers   — manage_products [PHASE_9 / T10]
    "tsa",          # btn_tsaadm_panel    — manage_store [PLAN_TSA v2.0 / PHASE_15 — 15-د-3]
}


class TestCheck5_AdminPanelHasNoSmsOrProxySections:
    """Verdict check 5 — the admin panel menu shows ONLY live sections."""

    def test_check5_admin_menu_exact_live_sections(self):
        """SUPER_ADMIN sees exactly the 11 live admin_menu sections — plus
        the documented literal-callback buttons (adm_audit, admin_db_open)
        — with no RETIRED (proxy) callback anywhere.

        [PLAN_TSA v2.0 / PHASE_15 — 15-د-3] القسم 11: «💳 الدفع التلقائي»
        (admin_menu:tsa — manage_store) بعد صف المزودين مباشرة.

        [PHASE_13 / عيب 1] sms_admin_main غادر اللوحة الرئيسية — الدخول
        عبر «⚙️ المزودون» ← صف SMSPool (لوحة القسم نفسها).
        """
        menu = get_admin_main_menu(lang="ar", user_role="SUPER_ADMIN")
        actions = [
            btn.callback_data
            for row in menu.inline_keyboard for btn in row
        ]
        # AdminMenuCallback packs as "admin_menu:<action>:<page>" (page
        # defaults to 0 — VULN-8.10 pagination field); the back button is
        # MainMenuCallback ("main_menu:back_to_main") and is excluded.
        admin_actions = {
            cb.split(":")[1] for cb in actions if cb.startswith("admin_menu:")
        }
        assert admin_actions == LIVE_ADMIN_SECTIONS, (
            f"admin panel sections drifted: extra={admin_actions - LIVE_ADMIN_SECTIONS} "
            f"missing={LIVE_ADMIN_SECTIONS - admin_actions}"
        )
        # [PHASE_12] الأزرار الحرفية الحية (ليست admin_menu:) — أقسام موثقة
        # بأوامر عمل، لا انجراف صامت.
        # [PHASE_13] sms_admin_main أُزيل — الزر انتقل لجذر المزودين.
        live_literal_callbacks = {
            "adm_audit",        # [PHASE_10.P3v2 / AD-3] سجل العمليات
            "admin_db_open",   # [Phase E] قاعدة البيانات
        }
        literals = {cb for cb in actions if not cb.startswith(("admin_menu:", "main_menu:"))}
        assert literals == live_literal_callbacks, (
            f"literal-button drift: extra={literals - live_literal_callbacks} "
            f"missing={live_literal_callbacks - literals}"
        )
        # لا يزال البروكسي المتقاعد ممنوعاً من اللوحة — SMS غادر اللوحة
        # الرئيسية في PHASE_13 (الدخول عبر المزودين)
        for cb in actions:
            low = cb.lower()
            assert "proxy" not in low, (
                f"retired-service callback leaked into the admin panel: {cb!r}"
            )

    @pytest.mark.parametrize("role", ["ADMIN", "OPERATOR", "SUPPORT"])
    def test_check5_no_retired_sections_for_any_staff_role(self, role):
        """Every staff role renders a menu free of RETIRED (proxy) callbacks
        (sub-set of the live sections per its permissions).

        [PHASE_12] SMS is a live section again — visible to manage_settings
        holders only (SUPER_ADMIN), so ADMIN/OPERATOR/SUPPORT never see it
        either; the guard keeps asserting that.

        [PHASE_13] الزر حُذف من اللوحة الرئيسية كلياً (U4) — الحارس يظل
        صحيحاً بلا أي تغيير في المنطق.
        """
        menu = get_admin_main_menu(lang="en", user_role=role)
        for row in menu.inline_keyboard:
            for btn in row:
                low = btn.callback_data.lower()
                assert "proxy" not in low, (
                    f"role={role}: retired callback {btn.callback_data!r} rendered"
                )
                assert "sms" not in low, (
                    f"role={role}: sms section leaked below manage_settings "
                    f"({btn.callback_data!r} rendered)"
                )


# ─── Check 9 ──────────────────────────────────────────────────────────────────
from scheduler.registration import register_all_jobs  # noqa: E402
from scheduler.referral_jobs import reconcile_missing_referral_commissions_task  # noqa: E402


class TestCheck9_ManualRunOfReconcileTask:
    """Verdict check 9 — the reconciliation task runs via the scheduler
    path with no ImportError / AttributeError."""

    def test_check9_scheduler_path_binds_real_task(self):
        """register_all_jobs registers the REAL task callable (import path
        resolves — no ImportError/AttributeError) under the documented job
        id / cadence / options."""
        scheduler = MagicMock()
        sentinel_bot = object()
        register_all_jobs(scheduler, sentinel_bot)

        reconcile_calls = [
            c for c in scheduler.add_job.call_args_list
            if c.kwargs.get("id") == "commission_reconcile_missing"
        ]
        assert len(reconcile_calls) == 1, "job id 'commission_reconcile_missing' must be registered exactly once"
        call = reconcile_calls[0]
        assert call.args[0] is reconcile_missing_referral_commissions_task, (
            "the scheduler must bind the REAL task callable from scheduler.referral_jobs"
        )
        assert call.args[1] == "interval"
        assert call.kwargs.get("minutes") == 5
        assert call.kwargs.get("args") == [sentinel_bot]
        assert call.kwargs.get("max_instances") == 1
        assert call.kwargs.get("coalesce") is True

    async def test_check9_manual_run_reconciles_missing_commission(self):
        """Awaiting the task directly (the manual-run path) reconciles a
        COMPLETED order that lost its commission: 5% of 10,000 cents =
        500 cents credited to the referrer, one ReferralCommission row,
        one REFERRAL_COMMISSION financial log."""
        from database.manager import db_manager
        from database.models import User, Referral, Order, ReferralCommission, FinancialLog
        from database.constants import OrderStatus

        REFERRER, REFERRED, PRICE_CENTS = 900001, 900002, 10_000
        async with db_manager.get_session() as session:
            session.add(User(telegram_id=REFERRER, balance=0))
            session.add(User(telegram_id=REFERRED, balance=0))
            await session.flush()
            session.add(Referral(referrer_id=REFERRER, referred_id=REFERRED))
            await session.flush()
            # A committed order whose commission was lost (transient failure
            # after the order commit) — created NOW so it is inside the
            # reconcile window (max_age_hours=24).
            session.add(Order(
                user_id=REFERRED, price_usd=PRICE_CENTS,
                status=OrderStatus.COMPLETED,
                created_at=datetime.now(dt_timezone.utc),
            ))
            await session.commit()

        bot = AsyncMock()
        # THE manual run — must not raise ImportError/AttributeError.
        await reconcile_missing_referral_commissions_task(bot)

        async with db_manager.get_session() as session:
            commissions = (await session.execute(select(ReferralCommission))).scalars().all()
            assert len(commissions) == 1, (
                f"expected exactly 1 reconciled commission, got {len(commissions)}"
            )
            assert commissions[0].amount == 500  # 10,000 × 5% (default setting)
            assert commissions[0].commission_type  # recorded
            referrer = (await session.execute(
                select(User).where(User.telegram_id == REFERRER)
            )).scalar_one()
            assert referrer.balance == 500, "referrer wallet must be credited exactly once"
            logs = (await session.execute(
                select(FinancialLog).where(
                    FinancialLog.user_id == REFERRER,
                    FinancialLog.type == "REFERRAL_COMMISSION",
                )
            )).scalars().all()
            assert len(logs) == 1 and logs[0].amount == 500

        # Idempotence: a second manual run must NOT double-credit.
        await reconcile_missing_referral_commissions_task(bot)
        async with db_manager.get_session() as session:
            commissions = (await session.execute(select(ReferralCommission))).scalars().all()
            assert len(commissions) == 1, "second run must not duplicate the commission"

    async def test_check9_manual_run_is_noop_on_clean_db(self):
        """Manual run against a DB with nothing to reconcile returns
        cleanly (count 0, no error)."""
        from database.manager import db_manager
        from database.models import ReferralCommission

        bot = AsyncMock()
        await reconcile_missing_referral_commissions_task(bot)
        async with db_manager.get_session() as session:
            n = len((await session.execute(select(ReferralCommission))).scalars().all())
        assert n == 0


# ─── Check 11 ─────────────────────────────────────────────────────────────────
from aiogram.methods import AnswerCallbackQuery, SendMessage  # noqa: E402
from handlers.legacy_buttons import handle_legacy_callback  # noqa: E402
from services.permission_service import permission_service  # noqa: E402


def _craft_legacy_callback(data: str):
    """Craft a REAL aiogram CallbackQuery carrying legacy callback data —
    the 'crafted callback via test' the contract asks the agent to drive."""
    from aiogram.types import CallbackQuery, Message, User as TgUser, Chat

    message = Message(
        message_id=1,
        date=datetime.now(dt_timezone.utc),
        chat=Chat(id=42, type="private"),
        from_user=TgUser(id=42, is_bot=False, first_name="LegacyPresser"),
    )
    return CallbackQuery(
        id="craft-1",
        chat_instance="test",
        data=data,
        from_user=TgUser(id=42, is_bot=False, first_name="LegacyPresser"),
        message=message,
    )


class TestCheck11_LegacyButtonFriendlyRetirement:
    """Verdict check 11 — old callback data hits the Phase-6 catch-all and
    gets the friendly 'service no longer available' message, with no
    admin-permission rejection."""

    @pytest.mark.parametrize("data,service", [
        ("proxy_main", "البروكسي"),
        ("proxy_act:extend:7", "البروكسي"),
        ("admin_menu:proxy_admin_main", "البروكسي"),
    ])
    async def test_check11_crafted_callback_gets_retirement_message(self, data, service):
        """A crafted legacy press drives the catch-all handler: spinner
        answered, retirement message sent naming the retired service,
        no exception, no admin rejection."""
        bot = AsyncMock()
        callback = _craft_legacy_callback(data)
        # Bind exactly the way the aiogram dispatcher does at runtime: the
        # callback AND its nested message both carry the bot reference
        # (aiogram 3.7 `as_` binds in place and returns self).
        callback.as_(bot)
        callback.message.as_(bot)
        await handle_legacy_callback(callback)

        # 1) the spinner is cleared (callback.answer) — no Telegram-side hang
        # 2) a NEW message with the friendly retirement text is sent
        called = [c.args[0] for c in bot.call_args_list if c.args]
        answered = [m for m in called if isinstance(m, AnswerCallbackQuery)]
        sent = [m for m in called if isinstance(m, SendMessage)]
        assert len(answered) == 1, "callback.answer() must be awaited exactly once"
        assert len(sent) == 1, "exactly one retirement message must be sent"
        sent_text = sent[0].text or ""
        assert "هذه الخدمة لم تعد متاحة" in sent_text, (
            f"retirement message missing for {data!r}: {sent_text!r}"
        )
        assert service in sent_text, f"service name {service!r} missing from message"
        # 3) the log line the staging-side evidence greps for is produced by
        #    the handler itself (logger.info "Legacy button pressed") — the
        #    friendly path, never the AdminMiddleware rejection path.

    @pytest.mark.parametrize("data", ["proxy_main", "proxy_act:extend:7",
                                      "admin_menu:proxy_admin_1"])
    def test_check11_legacy_prefixes_are_public_no_admin_rejection(self, data):
        """The permission map resolves every legacy PROXY prefix to PUBLIC
        (None): AdminMiddleware lets the press through to the catch-all
        router — the 'no admin-perm rejection' half of the pass condition.

        [PHASE_12] the SMS prefixes were REMOVED from the legacy retirement
        surface (the temporary-numbers feature is live again — modules/sms/):
        user-facing sms_* entries are still PUBLIC (registered for the LIVE
        routers) while the sms_admin_* entries are permission-gated again
        (manage_settings/view_stats — asserted in the dedicated test below)."""
        required = permission_service.get_permission_for_callback(data)
        assert required is None, (
            f"{data!r} must be PUBLIC (None) to reach the legacy router; "
            f"got permission {required!r} — an admin-perm rejection would fire"
        )

    def test_check11_sms_is_live_again_not_legacy(self):
        """[PHASE_12] the legacy router no longer claims any sms_* callback —
        the live modules/sms/ routers own them (this router stays registered
        LAST and only catches unclaimed presses)."""
        import inspect
        import handlers.legacy_buttons as legacy
        # لا يوجد أي نمط SMS في قائمة الالتقاط بعد الآن (فحص المصدر — أنماط
        # MagicFilter لا تُستبطد كنصوص)
        src = inspect.getsource(legacy)
        patterns_region = src.split("LEGACY_CALLBACK_PATTERNS")[1]
        assert 'startswith("sms' not in patterns_region, (
            "legacy router must NOT claim sms_* (live feature)"
        )
        # مداخل المستخدم الحية عامة؛ ومداخل الأدمن محكومة بصلاحياتها
        for user_cb in ("sms_main", "sms_history", "sms_ord:refresh:5",
                        "sms_prov:smspool", "sms_pick_ctr|1|2"):
            assert permission_service.get_permission_for_callback(user_cb) is None
        assert permission_service.get_permission_for_callback(
            "sms_admin_main") == "manage_settings"
        assert permission_service.get_permission_for_callback(
            "sms_admin_stats") == "view_stats"
