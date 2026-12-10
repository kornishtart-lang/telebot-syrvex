"""
conftest.py - إعداد بيئة الاختبار
====================================
يُعيّن متغيرات البيئة الضرورية قبل استيراد أي وحدة من المشروع،
مما يضمن استخدام SQLite بدلاً من PostgreSQL في بيئة الاختبار.
"""
import os

# يجب تعيين هذه المتغيرات قبل أي import للمشروع
os.environ.setdefault("BOT_TOKEN", "0000000000:TEST_FAKE_TOKEN_DO_NOT_USE_xxxxxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("ADMIN_IDS", "12345")
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("LOG_CHANNEL_ID", "0")

# إجبار استخدام SQLite في الاختبارات
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///test_store.db"

# مسح شامل لمتغيرات PostgreSQL لمنع settings.py من بناء رابط خاطئ
for _pg_var in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB",
                "POSTGRES_HOST", "POSTGRES_PORT", "DB_HOST", "DB_USER", "DB_PASS", "DB_NAME"):
    os.environ[_pg_var] = ""
    os.environ.pop(_pg_var, None)

# محاكاة settings.py بشكل استباقي وقوي جداً
import sys  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

# نقوم بإنشاء كائن محاكاة لـ config.settings إذا لم يكن موجوداً، أو تعديله إذا كان موجوداً
if "config.settings" not in sys.modules:
    mock_settings = MagicMock()
    mock_settings.DATABASE_URL = "sqlite+aiosqlite:///test_store.db"
    mock_settings.BOT_TOKEN = "123:abc"
    mock_settings.ADMIN_IDS = [12345]
    mock_settings.ADMIN_ID = 12345
    mock_settings.LOG_CHANNEL_ID = 0
    mock_settings.ADMIN_REPORT_CHANNEL_ID = 0  # [DAILY-REPORT-V3] fixture للتقارير
    # أضفنا DEFAULT_SETTINGS كـ list حقيقي (لا MagicMock)
    # لأن بعض الاختبارات تتحقق من وجود مفاتيح محددة فيه.
    # [v2.0 / Oct 2026] Module-specific settings from retired services
    # were removed from DEFAULT_SETTINGS along with the modules that
    # consumed them.
    mock_settings.DEFAULT_SETTINGS = [
        ("dollar_rate", "1250000"),  # [V13] مقياس ×100 (12500 ل.س/$)
        ("emergency_stop", "false"),
        ("store_mode", "MANUAL"),
        ("min_deposit", "100"),
        ("max_daily_orders", "25"),
        ("support_contact", "@Support"),
        ("referral_commission_percentage", "5"),
        ("referral_signup_bonus_cents", "100"),
        ("referral_bonus_recipient", "both"),
        ("referral_new_user_bonus_cents", "100"),
        ("required_channel_id", ""),
    ]
    sys.modules["config.settings"] = mock_settings
else:
    sys.modules["config.settings"].DATABASE_URL = "sqlite+aiosqlite:///test_store.db"
    sys.modules["config.settings"].IS_PRODUCTION = False



import pytest  # noqa: E402
from database.manager import db_manager  # noqa: E402
from database.models import Base  # noqa: E402

@pytest.fixture(scope="function", autouse=True)
async def setup_test_env():
    """إعادة بناء DB نظيفة لكل test — يمنع تلوث الاختبارات ببيانات سابقة"""
    # بناء الجداول من الصفر قبل كل test
    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    # تنظيف بعد كل test
    async with db_manager.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

