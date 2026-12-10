"""tests/middlewares/test_throttling.py — Behavioral tests for SmartThrottlingMiddleware.

Covers the missing Phase-7 throttling surface not already covered by
test_auth_rbac.py:

* Inline-query strict rate limit (5 / 10s sliding window, per-user, admin-exempt).
* Message / callback points-based throttling (rapid-fire accumulation, block at
  ``block_threshold=100``, admin exemption).
* Redis-backed block persistence (chat-scoped + legacy keys, fail-closed on
  Redis outage for locally-banned users, fail-open for normal users).
* Idle-user cleanup (BUG-008 memory-leak fix).

The middleware is invoked with real ``aiogram.types.Update`` objects (built
via ``pydantic.model_construct`` to bypass validation) wrapping real
``Message`` / ``CallbackQuery`` / ``InlineQuery`` payloads. This matches the
production dispatch path (the dispatcher always hands the middleware an
``Update``).
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from aiogram.types import (
    CallbackQuery,
    Chat,
    ChosenInlineResult,
    InlineQuery,
    Message,
    Update,
    User,
)

# ─── Production-module loader ──────────────────────────────────────────
# pytest's ``--import-mode=importlib`` imports this test file as
# ``middlewares.test_throttling`` (because ``tests/middlewares/__init__.py``
# exists), which shadows the production ``middlewares/`` package. To get at
# the real ``SmartThrottlingMiddleware`` we force-load the production
# ``middlewares`` package by path and register it in ``sys.modules`` BEFORE
# the ``from middlewares.smart_throttling import …`` line runs. After the
# swap, ``patch("middlewares.smart_throttling.time")`` and friends resolve
# to the production module namespace, which is exactly what we need.
_PROD_MW_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "middlewares")
)
_pkg_spec = importlib.util.spec_from_file_location(
    "middlewares",
    os.path.join(_PROD_MW_DIR, "__init__.py"),
    submodule_search_locations=[_PROD_MW_DIR],
)
_prod_mw_pkg = importlib.util.module_from_spec(_pkg_spec)
sys.modules["middlewares"] = _prod_mw_pkg
_pkg_spec.loader.exec_module(_prod_mw_pkg)

from middlewares.smart_throttling import (  # noqa: E402 — after sys.modules swap
    _CLEANUP_INTERVAL_SECONDS,
    _INLINE_RATE_LIMIT,
    _INLINE_RATE_WINDOW,
    _REDIS_BLOCK_PREFIX,
    _REDIS_BLOCK_PREFIX_LEGACY,
    SmartThrottlingMiddleware,
)


# ─── Helpers ────────────────────────────────────────────────────────────

def _user(uid: int = 100) -> User:
    return User.model_construct(id=uid, is_bot=False, first_name="Test")


def _chat(cid: int = 200) -> Chat:
    return Chat.model_construct(id=cid, type="private")


def _inline(uid: int = 100, query: str = "hi") -> InlineQuery:
    """A real ``InlineQuery`` instance with a mocked async ``answer``."""
    inline = InlineQuery.model_construct(
        id="iq_1", from_user=_user(uid), query=query
    )
    # Pydantic models are frozen — bypass with object.__setattr__.
    object.__setattr__(inline, "answer", AsyncMock())
    return inline


def _chosen(uid: int = 100, query: str = "sms:whatsapp") -> ChosenInlineResult:
    """A real ``ChosenInlineResult`` (user tapped an inline result)."""
    return ChosenInlineResult.model_construct(
        result_id="123", from_user=_user(uid), query=query
    )


def _message(uid: int = 100, cid: int = 200, text: str = "hello") -> Message:
    msg = Message.model_construct(
        message_id=1,
        from_user=_user(uid),
        chat=_chat(cid),
        text=text,
        date=datetime.now(timezone.utc),
    )
    object.__setattr__(msg, "answer", AsyncMock())
    return msg


def _callback(uid: int = 100, cid: int = 200, data: str = "cb_1") -> CallbackQuery:
    msg = Message.model_construct(
        message_id=1,
        from_user=_user(uid),
        chat=_chat(cid),
        text="orig",
        date=datetime.now(timezone.utc),
    )
    cb = CallbackQuery.model_construct(
        id="cb_1",
        from_user=_user(uid),
        message=msg,
        data=data,
        chat_instance="aaa",
    )
    object.__setattr__(cb, "answer", AsyncMock())
    return cb


def _update(**kwargs) -> Update:
    """Wrap a payload in an Update — mirrors the real dispatcher entry path."""
    return Update.model_construct(update_id=1, **kwargs)


# ─── Fixtures ───────────────────────────────────────────────────────────

@pytest.fixture
def mw() -> SmartThrottlingMiddleware:
    """Fresh middleware instance with no Redis (in-memory only)."""
    return SmartThrottlingMiddleware()


@pytest.fixture
def frozen_time():
    """Patch ``time`` inside the middleware module to a constant.

    All ``time.time()`` calls inside ``smart_throttling`` return ``1000.0``
    so rapid-fire events appear simultaneous (interval violations trigger).
    """
    with patch("middlewares.smart_throttling.time") as mock_time:
        mock_time.time.return_value = 1000.0
        yield mock_time


# ─── 1. InlineQuery rate limit (strict, per-user sliding window) ────────

class TestInlineQueryRateLimit:
    """``_INLINE_RATE_LIMIT=5`` per ``_INLINE_RATE_WINDOW=10s`` per user."""

    @pytest.mark.asyncio
    async def test_inline_query_5_per_10s_allowed_6th_blocked(self, mw, frozen_time):
        handler = AsyncMock(return_value="ok")
        # 5 inline queries in quick succession — all pass.
        for _ in range(_INLINE_RATE_LIMIT):
            await mw(handler, _update(inline_query=_inline(100)), {})
        assert handler.call_count == _INLINE_RATE_LIMIT

        # 6th is rejected: handler NOT called, empty answer with cache_time=10.
        inline6 = _inline(100)
        await mw(handler, _update(inline_query=inline6), {})
        assert handler.call_count == _INLINE_RATE_LIMIT  # unchanged
        inline6.answer.assert_called_once_with([], cache_time=10)

    @pytest.mark.asyncio
    async def test_inline_query_admin_exempt(self, mw, frozen_time):
        """Admins (in ADMIN_IDS) bypass throttling entirely."""
        handler = AsyncMock(return_value="ok")
        # 10 rapid inline queries from admin user 999 — all must go through.
        with patch("middlewares.smart_throttling.ADMIN_IDS", [999]):
            for _ in range(10):
                await mw(handler, _update(inline_query=_inline(999)), {})
        assert handler.call_count == 10

    @pytest.mark.asyncio
    async def test_inline_query_per_user_buckets(self, mw, frozen_time):
        """Each user has its own sliding-window bucket."""
        handler = AsyncMock(return_value="ok")
        # 5 from user A + 5 from user B → all 10 should pass.
        for _ in range(_INLINE_RATE_LIMIT):
            await mw(handler, _update(inline_query=_inline(100)), {})
        for _ in range(_INLINE_RATE_LIMIT):
            await mw(handler, _update(inline_query=_inline(200)), {})
        assert handler.call_count == 10

    @pytest.mark.asyncio
    async def test_inline_query_rate_limit_resets_after_window(self, mw):
        """After the 10s window slides past, the bucket resets."""
        handler = AsyncMock(return_value="ok")
        with patch("middlewares.smart_throttling.time") as mock_time:
            # 5 inline queries at t=1000 — all pass.
            mock_time.time.return_value = 1000.0
            for _ in range(_INLINE_RATE_LIMIT):
                await mw(handler, _update(inline_query=_inline(100)), {})
            assert handler.call_count == _INLINE_RATE_LIMIT

            # 6th at t=1000 — rejected.
            inline6 = _inline(100)
            await mw(handler, _update(inline_query=inline6), {})
            assert handler.call_count == _INLINE_RATE_LIMIT
            inline6.answer.assert_called_once_with([], cache_time=10)

            # Advance beyond the 10s window — old timestamps pruned.
            mock_time.time.return_value = 1000.0 + _INLINE_RATE_WINDOW + 1.0
            await mw(handler, _update(inline_query=_inline(100)), {})
            assert handler.call_count == _INLINE_RATE_LIMIT + 1  # 7th goes through


# ─── 1b. chosen_inline_result — own bucket, never starved by typing ──────

class TestChosenInlineResultSeparateBucket:
    """[HOTFIX-2 / عيب المشغّل: «يختار الخدمة ولا يحدث شيء»]

    ``inline_query`` و``chosen_inline_result`` كانا يتشاركان الحوض نفسه
    (``inline_timestamps``، 5/10ث). البحث inline يطلق ``inline_query`` لكل
    حالة كتابة («sms:» ثم «sms:w» ثم «sms:wh»...) فيستهلك الزبون الميزانية
    كلها قبل أن يختار الخدمة، فيُسقَط ``chosen_inline_result`` **بصمت**
    (لا يمكن الرد عليه) — الزبون يضغط الخدمة ولا يحدث شيء.

    العلاج: حوض مستقل لكل نوع — الكتابة لا تأكل ميزانية الاختيار والعكس.
    """

    @pytest.mark.asyncio
    async def test_typing_then_select_not_dropped(self, mw, frozen_time):
        """THE REPORTED BUG: 5 query states while typing (limit reached),
        then the customer taps a service — the chosen event MUST pass."""
        handler = AsyncMock(return_value="ok")
        # Customer presses 🔍 (query "sms:") then types 4 more states.
        for query in ("sms:", "sms:w", "sms:wh", "sms:wha", "sms:what"):
            await mw(handler, _update(inline_query=_inline(100, query)), {})
        assert handler.call_count == _INLINE_RATE_LIMIT  # queries all served

        # Customer taps the service → chosen_inline_result.
        await mw(handler, _update(chosen_inline_result=_chosen(100)), {})
        assert handler.call_count == _INLINE_RATE_LIMIT + 1  # ← was dropped

    @pytest.mark.asyncio
    async def test_chosen_events_do_not_consume_query_bucket(self, mw, frozen_time):
        """5 chosen events (the max) leave the query bucket untouched."""
        handler = AsyncMock(return_value="ok")
        for _ in range(_INLINE_RATE_LIMIT):
            await mw(handler, _update(chosen_inline_result=_chosen(100)), {})
        # A fresh inline_query after 5 chosen must still be served.
        await mw(handler, _update(inline_query=_inline(100, "sms:x")), {})
        assert handler.call_count == _INLINE_RATE_LIMIT + 1

    @pytest.mark.asyncio
    async def test_chosen_own_limit_5_per_10s_6th_dropped(self, mw, frozen_time):
        """The chosen bucket keeps its own anti-spam ceiling (5/10s):
        the 6th rapid chosen event is dropped (custom-client abuse bound)."""
        handler = AsyncMock(return_value="ok")
        for _ in range(_INLINE_RATE_LIMIT):
            await mw(handler, _update(chosen_inline_result=_chosen(100)), {})
        assert handler.call_count == _INLINE_RATE_LIMIT
        await mw(handler, _update(chosen_inline_result=_chosen(100)), {})
        assert handler.call_count == _INLINE_RATE_LIMIT  # 6th dropped

    @pytest.mark.asyncio
    async def test_chosen_admin_exempt(self, mw, frozen_time):
        """Admins bypass the chosen bucket like every other limit."""
        handler = AsyncMock(return_value="ok")
        with patch("middlewares.smart_throttling.ADMIN_IDS", [999]):
            for _ in range(10):
                await mw(handler, _update(chosen_inline_result=_chosen(999)), {})
        assert handler.call_count == 10


# ─── 2. Message throttling (points-based, per-minute window) ────────────

class TestMessageThrottling:
    """``+5`` per rapid message (< ``min_message_interval=0.5s``),
    ``+10`` extra once ``message_count > message_limit=10``."""

    @pytest.mark.asyncio
    async def test_rapid_messages_accumulate_points(self, mw, frozen_time):
        """3 rapid messages: msg 1 adds 0 (last_message_time=0), msgs 2 & 3 add
        +5 each → 10 points. Handler always called (below warning threshold)."""
        handler = AsyncMock(return_value="ok")
        for _ in range(3):
            await mw(handler, _update(message=_message(100, 200)), {})

        assert handler.call_count == 3
        ud = mw.get_user_data(100)
        assert ud.points == 10  # 2 rapid hits * 5 points
        assert ud.message_count == 3

    @pytest.mark.asyncio
    async def test_message_block_at_100_points(self, mw, frozen_time):
        """At ``points >= block_threshold=100`` the user is blocked.

        NOTE: production code only sends the localized ban message for
        *callbacks* (``event.callback_query.answer(...)``); for messages the
        block is silent — handler is simply not called. We assert that
        behavior here so the test reflects reality, not the spec's imprecise
        description.
        """
        handler = AsyncMock(return_value="ok")
        ud = mw.get_user_data(100)
        ud.points = 100  # pre-set to threshold

        msg = _message(100, 200)
        await mw(handler, _update(message=msg), {})

        # Handler NOT called on the blocking message.
        assert handler.called is False
        # Silent block for messages — no answer sent.
        msg.answer.assert_not_called()
        # Local ban state recorded.
        assert ud.blocked_until is not None
        assert ud.blocked_until > datetime.now(timezone.utc)

    @pytest.mark.asyncio
    async def test_message_admin_exempt(self, mw, frozen_time):
        """Admin users bypass all points/block logic."""
        handler = AsyncMock(return_value="ok")
        with patch("middlewares.smart_throttling.ADMIN_IDS", [999]):
            # 20 rapid messages — would normally block a non-admin.
            for _ in range(20):
                await mw(handler, _update(message=_message(999, 200)), {})
        assert handler.call_count == 20
        # Admin never enters user_data (early return before get_user_data).
        assert 999 not in mw.user_data


# ─── 3. Callback throttling (points-based, per-minute window) ───────────

class TestCallbackThrottling:
    """``+3`` per rapid callback (< ``min_callback_interval=0.2s``),
    ``+5`` extra once ``callback_count > callback_limit=20``."""

    @pytest.mark.asyncio
    async def test_rapid_callbacks_accumulate_points(self, mw, frozen_time):
        """3 rapid callbacks: cb 1 adds 0 (last_callback_time=0), cbs 2 & 3 add
        +3 each → 6 points. Handler always called."""
        handler = AsyncMock(return_value="ok")
        for _ in range(3):
            await mw(handler, _update(callback_query=_callback(100, 200)), {})

        assert handler.call_count == 3
        ud = mw.get_user_data(100)
        assert ud.points == 6  # 2 rapid hits * 3 points
        assert ud.callback_count == 3

    @pytest.mark.asyncio
    async def test_callback_block_at_100_points(self, mw, frozen_time):
        """At ``points >= 100`` the callback is blocked with a localized
        ban message + ``show_alert=True``. Handler NOT called."""
        handler = AsyncMock(return_value="ok")
        ud = mw.get_user_data(100)
        ud.points = 100  # pre-set to threshold

        cb = _callback(100, 200)
        await mw(handler, _update(callback_query=cb), {})

        # Handler NOT called.
        assert handler.called is False
        # callback.answer called with the localized ban message + show_alert.
        cb.answer.assert_called_once()
        args, kwargs = cb.answer.call_args
        assert args, "expected the ban message as first positional arg"
        assert "🚫" in args[0]  # Arabic ban-message emoji marker
        assert kwargs.get("show_alert") is True
        # Local ban state recorded.
        assert ud.blocked_until is not None


# ─── 4. Block persistence (Redis-backed, VULN-6.16 / VULN-6.17) ─────────

class TestBlockPersistence:
    """Redis stores active bans with TTL so they survive restarts."""

    @pytest.mark.asyncio
    async def test_redis_set_block_writes_both_keys(self):
        """``_redis_set_block`` writes BOTH the chat-scoped key and the
        legacy user-only key (for backward compat with pre-VULN-6.16 bans)."""
        redis = AsyncMock()
        redis.set = AsyncMock(return_value="OK")
        mw = SmartThrottlingMiddleware(redis_client=redis)

        await mw._redis_set_block(100, 300, chat_id=200)

        keys_written = [c.args[0] for c in redis.set.call_args_list]
        expected_scoped = f"{_REDIS_BLOCK_PREFIX}100:200"
        expected_legacy = f"{_REDIS_BLOCK_PREFIX_LEGACY}100"
        assert expected_scoped in keys_written, (
            f"chat-scoped key {expected_scoped!r} not written (got {keys_written})"
        )
        assert expected_legacy in keys_written, (
            f"legacy key {expected_legacy!r} not written (got {keys_written})"
        )
        # Both writes carry the TTL.
        for call in redis.set.call_args_list:
            assert call.kwargs.get("ex") == 300

    @pytest.mark.asyncio
    async def test_redis_is_blocked_checks_chat_scoped_first(self):
        """A chat-scoped ban key short-circuits the lookup → True."""
        scoped_key = f"{_REDIS_BLOCK_PREFIX}100:200"

        async def fake_get(key):
            return "1234" if key == scoped_key else None

        redis = AsyncMock()
        redis.get = AsyncMock(side_effect=fake_get)
        mw = SmartThrottlingMiddleware(redis_client=redis)

        assert await mw._redis_is_blocked(100, chat_id=200) is True

    @pytest.mark.asyncio
    async def test_redis_outage_fail_closed_for_blocked_users(self):
        """VULN-6.17: when Redis raises, fail-CLOSED for users with a local
        ``blocked_until`` in the future — a ban must survive a Redis outage."""
        redis = AsyncMock()
        redis.get = AsyncMock(side_effect=ConnectionError("Redis down"))
        mw = SmartThrottlingMiddleware(redis_client=redis)

        ud = mw.get_user_data(100)
        ud.blocked_until = datetime.now(timezone.utc) + timedelta(seconds=300)

        # Patch the DB fallback so we don't hit the real test DB.
        with patch(
            "database.manager.db_manager.get_user",
            new=AsyncMock(return_value=None),
        ):
            result = await mw._redis_is_blocked(100, chat_id=200)

        assert result is True, (
            "VULN-6.17: locally-banned user must remain blocked during Redis outage"
        )

    @pytest.mark.asyncio
    async def test_redis_outage_fail_open_for_normal_users(self):
        """VULN-6.17: when Redis raises and the user has NO local ban and NO
        DB ban, fail-OPEN — better than blocking everyone during an outage."""
        redis = AsyncMock()
        redis.get = AsyncMock(side_effect=ConnectionError("Redis down"))
        mw = SmartThrottlingMiddleware(redis_client=redis)

        with patch(
            "database.manager.db_manager.get_user",
            new=AsyncMock(return_value=None),
        ):
            result = await mw._redis_is_blocked(999, chat_id=200)

        assert result is False, (
            "VULN-6.17: unbanned user must NOT be blocked during Redis outage"
        )


# ─── 5. Idle-user cleanup (BUG-008 memory-leak fix) ─────────────────────

class TestCleanup:
    """``_cleanup_idle_users`` drops entries idle > ``_IDLE_TTL_SECONDS=1800``
    every ``_CLEANUP_INTERVAL_SECONDS=300`` seconds."""

    def test_cleanup_idle_users_removes_old_entries(self):
        mw = SmartThrottlingMiddleware()
        # Force the cleanup timer to be in the past so _cleanup_idle_users
        # actually runs (otherwise it short-circuits on the 300s interval).
        mw._last_cleanup_time = time.time() - (_CLEANUP_INTERVAL_SECONDS + 100)

        stale_uid = 1001
        fresh_uid = 1002
        # Stale entry: last activity > 30 min ago.
        stale_ud = mw.get_user_data(stale_uid)
        stale_ud.last_activity_time = time.time() - 3600  # 1h idle
        # Fresh entry: last activity now.
        fresh_ud = mw.get_user_data(fresh_uid)
        fresh_ud.last_activity_time = time.time()

        assert stale_uid in mw.user_data
        assert fresh_uid in mw.user_data

        mw._cleanup_idle_users()

        assert stale_uid not in mw.user_data, "stale entry should be removed"
        assert fresh_uid in mw.user_data, "fresh entry must be kept"
