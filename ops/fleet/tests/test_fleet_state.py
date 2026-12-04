"""اختبار consistency حالة الأسطول (PHASE_5/D.4b).

fleet.yml مصدر الحقيقة الواحد: لا معرفات مكررة، آلة حالات صارمة،
نسخة احتياطية قبل كل كتابة، وسجل تاريخي باقٍ بعد التدمير،
واسترداد من .bak عند فساد الملف.
"""
from __future__ import annotations

import os

import pytest
from botctl_lib import state


class TestStateConsistency:
    def test_no_duplicate_tenant_ids(self, fleet_state):
        fleet_state.add_tenant('dup', 'basic')
        with pytest.raises(state.DuplicateTenant):
            fleet_state.add_tenant('dup', 'basic')

    def test_invalid_state_transition_rejected(self, fleet_state):
        fleet_state.add_tenant('t', 'basic')
        with pytest.raises(state.InvalidTransition):
            fleet_state.set_state('t', 'destroyed')   # pending → destroyed = غير صالح

    def test_full_transition_chain_allowed(self, fleet_state):
        """السلسلة الصحيحة الكاملة مقبولة، والتعليق/الاستئناف متاحان."""
        t = fleet_state.add_tenant('chain', 'basic')
        t.pg_database, t.pg_role = 'shopbot_chain', 'tenant_chain_user'
        t.cloud_path = 'offsite:shopbot-central/chain/backups'
        t.vault_path = 'offsite:shopbot-central/chain/vault'
        fleet_state.set_state('chain', 'active')
        fleet_state.set_state('chain', 'suspended')
        fleet_state.set_state('chain', 'active')     # resume
        fleet_state.set_state('chain', 'suspended')
        fleet_state.set_state('chain', 'destroyed')  # suspended → destroyed
        assert fleet_state.get_tenant('chain').state == 'destroyed'

    def test_fleet_yml_backup_before_save(self, tmp_path):
        path = str(tmp_path / 'fleet.yml')
        s = state.State(path=path)
        s.add_tenant('t1', 'basic')
        s.save()
        # backup موجود
        assert os.path.exists(path + '.bak')

    def test_timestamped_backup_kept(self, tmp_path):
        """كل حفظ يترك نسخة .bak + نسخة بطابع زمني (تاريخ قصير)."""
        import glob
        path = str(tmp_path / 'fleet.yml')
        s = state.State(path=path)
        s.add_tenant('t1', 'basic')
        s.save()
        s.add_tenant('t2', 'basic')
        s.save()
        stamped = glob.glob(path + '.*.bak')
        assert stamped, "لا نسخة بطابع زمني"

    def test_destroyed_tenant_history_preserved(self, fleet_state,
                                                mock_backup):
        """بعد destroy، يُحتفظ بسجل في fleet-history.yml."""
        fleet_state.add_tenant('hist', 'basic')
        t = fleet_state.get_tenant('hist')
        t.pg_database, t.pg_role = 'shopbot_hist', 'tenant_hist_user'
        t.cloud_path = 'offsite:shopbot-central/hist/backups'
        t.vault_path = 'offsite:shopbot-central/hist/vault'
        fleet_state.set_state('hist', 'active')
        fleet_state.set_state('hist', 'suspended')
        fleet_state.set_state('hist', 'destroyed')
        fleet_state.remove_tenant('hist')
        assert fleet_state.get_tenant('hist') is None   # مُزال من fleet.yml
        fleet_state.load_history()
        assert fleet_state.history_contains('hist', 'destroyed')   # لكن في history

    def test_corrupted_fleet_yml_recovers_from_bak(self, tmp_path, capsys):
        """فساد fleet.yml = استرداد من .bak مع تحذير وسطر تدقيق — لا صمت."""
        path = str(tmp_path / 'fleet.yml')
        s = state.State(path=path)
        s.add_tenant('survivor', 'basic')
        s.save()
        # افسد الملف عمداً
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write("fleet: [broken: {{{\n  bad yaml here")
        recovered = state.load(path)
        assert recovered.get_tenant('survivor') is not None
        # تحذير ظاهر للمشغّل (لا شفاء صامت)
        err = capsys.readouterr().err
        assert 'bak' in err.lower() or 'شُفي' in err
        # وسطر تدقيق دائم في سجل الحوادث
        audit_file = tmp_path / 'docs' / 'incidents' / 'fleet-audit.log'
        assert audit_file.exists()
        assert 'recovered-from-bak' in audit_file.read_text(encoding='utf-8')

    def test_validate_rejects_duplicate_redis_indexes(self):
        """فهرسا Redis متطابقان لزبونين = رفض."""
        s = state.State()
        s.add_tenant('r1', 'basic')
        s.add_tenant('r2', 'basic')
        s.tenants[0].redis_db_index = 3
        s.tenants[1].redis_db_index = 3
        with pytest.raises(state.FleetValidationError):
            s.validate()

    def test_validate_rejects_out_of_range_redis_index(self):
        """فهرس Redis خارج 0-15 = رفض."""
        s = state.State()
        s.add_tenant('r9', 'basic')
        s.tenants[0].redis_db_index = 16
        with pytest.raises(state.FleetValidationError):
            s.validate()

    def test_validate_requires_pg_fields_when_active(self):
        """active بدون pg_database/pg_role = رفض (لا نشر ناقص)."""
        s = state.State()
        s.add_tenant('half', 'basic')
        t = s.get_tenant('half')
        t.pg_database, t.pg_role = 'shopbot_half', 'tenant_half_user'
        s.set_state('half', 'active')
        t.pg_database = ''     # active بلا قاعدة = غير متسق
        with pytest.raises(state.FleetValidationError):
            s.validate()

    def test_example_fleet_yml_passes_validation(self):
        """القالب الرسمي fleet.yml.example سليم البنية دائماً."""
        import os
        example = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'templates', 'fleet.yml.example')
        s = state.load(example)
        s.validate()      # لا استثناء = سليم
