"""اختبار العزل بين الزبائن (PHASE_5/D.1).

لكل زبون: role+DB منفصل + فهرس Redis منفصل + مفتاح GPG منفصل.
هذه الاختبارات تحاول فعلياً كسر العزل: role زبون A يحاول الوصول
لقاعدة زبون B، وبيانات Redis تتسرب بين الفهارس، ومفتاح A يحاول فك
تشفير B — كلها يجب أن تفشل.
"""
from __future__ import annotations

import pytest
from botctl_lib import tenant


class TestIsolation:
    def test_role_a_cannot_see_db_b(self, two_tenants_postgres):
        """Role زبون A لا يستطيع الاتصال بـ DB زبون B."""
        pg_a = two_tenants_postgres['tenants'][0]
        pg_b = two_tenants_postgres['tenants'][1]
        result = pg_a.try_connect_to(pg_b.database)
        assert result.success is False
        assert ('permission denied' in result.error.lower()
                or 'does not exist' in result.error.lower())

    def test_role_a_cannot_query_db_b_tables(self, two_tenants_postgres):
        """Role A لا يستطيع SELECT من جداول DB B."""
        pg_a = two_tenants_postgres['tenants'][0]
        pg_b = two_tenants_postgres['tenants'][1]
        result = pg_a.try_query(pg_b.database, "SELECT * FROM users LIMIT 1")
        assert result.success is False

    def test_role_a_still_reaches_own_db(self, two_tenants_postgres):
        """العزل لا يكسر الوصول الشرعي: role A يتصل بقاعدته هو."""
        pg_a = two_tenants_postgres['tenants'][0]
        result = pg_a.try_connect_to(pg_a.database)
        assert result.success is True

    def test_redis_db_indexes_isolated(self, two_tenants_redis):
        """بيانات Redis في index 0 لا تُرى في index 1."""
        redis_a = two_tenants_redis[0]
        redis_b = two_tenants_redis[1]
        redis_a.set('test_key', 'value_a')
        assert redis_b.get('test_key') is None
        redis_b.set('test_key', 'value_b')
        assert redis_a.get('test_key') == 'value_a'

    def test_gpg_keys_cannot_decrypt_each_other(self, two_tenants_gpg):
        """مفتاح زبون A لا يفك تشفير نسخة زبون B."""
        gpg_a, gpg_b = two_tenants_gpg
        encrypted_with_a = gpg_a.encrypt(b'secret')
        with pytest.raises(Exception):            # noqa: B017 (BLE عند pytest مقصود)
            gpg_b.decrypt(encrypted_with_a)

    def test_gpg_a_decrypts_own_payload(self, two_tenants_gpg):
        """التشفير سليم وظيفياً: A يفك ما شفّره بنفسه."""
        gpg_a, _ = two_tenants_gpg
        blob = gpg_a.encrypt(b'roundtrip')
        assert gpg_a.decrypt(blob) == b'roundtrip'

    def test_new_tenants_never_share_redis_index(self, fleet_state):
        """new لا يعطي فهرس Redis واحداً لزبونين أبداً."""
        for i in range(4):
            tenant.new(fleet_state, f'iso-{i}', 'basic')
        indexes = [t.redis_db_index
                   for t in fleet_state.tenants]
        assert len(set(indexes)) == len(indexes), f"تكرار فهارس: {indexes}"

    def test_cloud_paths_are_per_tenant_prefixed(self, fleet_state):
        """مسار السحابة لكل زبون تحت بادئته المعزولة فقط."""
        tenant.new(fleet_state, 'cu-one', 'basic')
        tenant.new(fleet_state, 'cu-two', 'basic')
        for t in fleet_state.tenants:
            assert t.cloud_path == (
                f"offsite:shopbot-central/{t.id}/backups"), t.cloud_path
            assert t.vault_path == (
                f"offsite:shopbot-central/{t.id}/vault"), t.vault_path
