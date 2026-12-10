"""
services/admin_notifier.py — Singleton Bot holder for admin critical-failure alerts.

This is the canonical home for the three module-level helpers that hold the
injected aiogram.Bot singleton used by ``_notify_admins_critical_failure``:

- ``_admin_notifier_bot``    — the holder
- ``set_admin_notifier_bot`` — injector (called from ``main.on_startup``)
- ``_get_admin_notifier_bot`` — accessor (called by
  ``services.notification_admin_alerts`` and ``utils.gather_reporter``)

The current callers are:
- ``main.py`` (calls ``set_admin_notifier_bot`` at startup)
- ``services/notification_admin_alerts.py`` (calls ``_get_admin_notifier_bot``)
- ``utils/gather_reporter.py`` (calls ``_get_admin_notifier_bot``)
"""

from __future__ import annotations
from typing import Optional

_admin_notifier_bot: Optional["object"] = None  # نوع فعلي: aiogram.Bot


def set_admin_notifier_bot(bot) -> None:
    """حقن Singleton Bot لاستخدامه في _notify_admins_critical_failure.
    يُستدعى مرة واحدة عند بدء التشغيل بعد إنشاء Bot الفعلي."""
    global _admin_notifier_bot
    _admin_notifier_bot = bot


def _get_admin_notifier_bot():
    """يُرجع الـ Singleton Bot أو None إذا لم يُحقَن بعد."""
    return _admin_notifier_bot



__all__ = ["set_admin_notifier_bot", "_get_admin_notifier_bot", "_admin_notifier_bot"]
