"""اختبار عزل عميق (PHASE_6 / الجلسة B.1): محاولة فعلية لكسر العزل.

هذه ليست فحوص بنية — كل اختبار يحاول فعلياً أن يخترق:
    · SQL injection في بوت A لا يقترب من بيانات B (قاعدة B حدود اتصال).
    · بيانات Redis في فهرس A لا تُرى في فهرس B حتى مع مفتاح باسم واحد.
    · نسخة A الموقعة بمفتاح A لا تُفك بمفتاح B (gpg حقيقي subprocess).
    · زبون A ثقيل (10 اتصالات + بث) لا يبطئ B (زمن استجابة مقيس).
"""
from __future__ import annotations

import pytest


def make_test_backup(handle) -> bytes:
    """نسخة اختبار موقّعة بمفتاح زبون handle (blob مشفّر فعلياً بGPG)."""
    return handle.gpg.encrypt(b"backup-payload-secret")


class TestDeepIsolation:
    def test_sql_injection_in_tenant_a_does_not_affect_b(
            self, two_tenants_active):
        """SQL injection في بوت A لا يقترب من بيانات B.

        الاستعلام الخبيث يُنفَّذ داخل جلسة A المتصلة بقاعدة A فقط
        (قاعدة B كيان اتصال مستقل — لا يمكن الوصول إليه من داخل
        جلسة A مهما حوى الاستعلام)، والوصول المباشر بالاسم المؤهل
        لقاعدة B يُرفض بـpermission denied.
        """
        pg_a, pg_b = two_tenants_active
        # injection كلاسيكية تُنفَّذ كاستعلام عادي على DB الخاص بـ A
        result = pg_a.query("SELECT * FROM users; -- malicious")
        assert result.success is True, result.error
        # لكن قاعدة B غير مرئية إطلاقاً من role A
        result = pg_a.try_query(pg_b.database, "SELECT * FROM users LIMIT 1")
        assert result.success is False
        assert 'permission denied' in result.error.lower()
        # وrole B كذلك لا يرى قاعدة A (الاتجاهان معاً)
        result = pg_b.try_query(pg_a.database, "SELECT 1;")
        assert result.success is False

    def test_redis_keyspace_isolation(self, two_tenants_active):
        """بيانات Redis في فهرس A لا تُرى في فهرس B، حتى مع مفتاح
        باسم واحد تماماً — الكتابة من الطرف الثاني لا تطمس الأولى."""
        redis_a, redis_b = two_tenants_active
        assert redis_a.redis_db_index != redis_b.redis_db_index
        redis_a.redis_set('user:1', 'data_a')
        redis_a.redis_set('user:2', 'data_a')
        assert redis_b.redis_get('user:1') is None
        assert redis_b.redis_get('user:2') is None
        # حتى لو key اسمه واحد — القيم مستقلة تماماً
        redis_b.redis_set('user:1', 'data_b')
        assert redis_a.redis_get('user:1') == 'data_a'   # لم يتغير

    def test_gpg_decryption_isolation(self, two_tenants_active):
        """نسخة A الموقعة بمفتاح A لا تُفك بمفتاح B — والعكس محفوظ
        (A يفك نسخته هو بنجاح: العزل لا يكسر الوصول الشرعي)."""
        a, b = two_tenants_active
        backup_a = make_test_backup(a)
        with pytest.raises(b.gpg.DecryptError):
            b.gpg.decrypt(backup_a)
        assert a.gpg_decrypt(backup_a) == b"backup-payload-secret"

    def test_resource_isolation_under_load(self, two_tenants_active):
        """زبون A ثقيل (10 اتصالات + بث + ضغط ذاكرة) لا يبطئ B.

        الموارد (اتصالات PG / فهرس Redis / حد cgroup للحاوية) مستقلة
        لكل زبون — زمن استجابة B يبقى دون 500ms أثناء حمل A الكامل.
        """
        bot_a, bot_b = two_tenants_active
        load = bot_a.simulate_load(connections=10, broadcast=True)
        assert load["connections_held"] == 10, load
        assert load["memory"]["killed"] is False, load["memory"]
        assert load["pids"]["forked"] is True, load["pids"]
        # بث A جارٍ — والاستعلام فوق حد اتصالات A مرفوض (10/10 مشغولة)
        refused = bot_a.try_connect_to(bot_a.database)
        assert refused.success is False    # الاتصال 11 مرفوض
        bot_b_response_time = bot_b.measure_response_time()
        assert bot_b_response_time < 500, (
            f"زمن استجابة B تضرر من حمل A: {bot_b_response_time}ms")
        # B لا يزال يعمل بكامل قدرته أثناء حمل A
        ok = bot_b.query("SELECT 1;")
        assert ok.success is True
