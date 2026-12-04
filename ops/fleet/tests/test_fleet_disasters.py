"""اختبار الكوارث (PHASE_6 / الجلسة B.2): كيف يتعامل botctl مع الظروف القاسية.

كل كارثة مُدخَّلة عمداً (PG معطّلة، fleet.yml فاسد، فهارس Redis ممتلئة،
قرص ممتلئ، .env محذوف، نسخة جارية أثناء تدمير) — والمطلوب دائماً:
    فشل نظيف + rollback كامل + رسالة واضحة + لا corruption للبقية.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from botctl_lib import doctor as doctor_mod
from botctl_lib import state as state_mod
from botctl_lib import tenant

BROKEN_YML = "fleet: [broken {{{\n  bad"


class TestDisasters:
    def test_postgres_down_during_new(self, fleet_state, mock_docker):
        """PG معطّلة أثناء new → العملية تفشل نظيفاً + rollback كامل."""
        tenant.new(fleet_state, 'd1', 'basic')          # نجاح قبل الكارثة
        mock_docker.stop_container('fleet_postgres')     # الكارثة: PG معطّلة
        with pytest.raises(tenant.InfrastructureDown):
            tenant.new(fleet_state, 'd2', 'basic')
        # لا entry ناقص في fleet.yml — rollback كامل والزبون الأول سليم
        assert fleet_state.get_tenant('d2') is None
        assert [t.id for t in fleet_state.tenants] == ['d1']
        assert fleet_state.get_tenant('d1').state == 'pending'

    def test_corrupted_fleet_yml(self, fleet_state):
        """fleet.yml فاسد → شفاء تلقائي من .bak، والمسار الصريح متاح
        دائماً (load_from_backup)، والفساد المزدوج (الأصل+.bak) →
        رفض صريح CorruptedFleetFile لا صمت ولا state نصف محمّل."""
        tenant.new(fleet_state, 'c1', 'basic')
        fleet_state.save()                              # يكتب .bak سليمة
        # إفساد الملف الأصلي — .bak لا تزال سليمة → الشفاء التلقائي
        Path(fleet_state.path).write_text(BROKEN_YML, encoding='utf-8')
        healed = state_mod.load(fleet_state.path)
        assert healed.get_tenant('c1') is not None
        # التعافي الصريح من .bak يعمل دائماً كمرجع أخير
        backup_state = state_mod.State.load_from_backup(
            fleet_state.path + '.bak')
        assert backup_state is not None
        assert backup_state.get_tenant('c1') is not None
        # الكارثة الكاملة: الأصل و.bak معاً فاسدان → رفض صريح
        Path(fleet_state.path).write_text(BROKEN_YML, encoding='utf-8')
        Path(fleet_state.path + '.bak').write_text(BROKEN_YML, encoding='utf-8')
        with pytest.raises(state_mod.CorruptedFleetFile):
            state_mod.load(fleet_state.path)

    def test_redis_full_no_free_index(self, fleet_state):
        """كل فهارس Redis الـ16 ممتلئة → رسالة خطأ واضحة لا سلوك غامض."""
        for i in range(16):                             # 16 فهرساً (0-15)
            t = fleet_state.add_tenant(f't{i:02d}', 'basic')
            t.redis_db_index = i
        with pytest.raises(tenant.NoFreeRedisIndex):
            tenant.new(fleet_state, 'overflow', 'basic')
        assert fleet_state.get_tenant('overflow') is None

    def test_disk_full_during_backup(self, fleet_state, mock_filesystem):
        """قرص ممتلئ أثناء نسخة احتياطية → لا corruption: النسخة تُحبط
        قبل الكتابة والنسخة السابقة تظل محققة وسليمة."""
        tenant.new(fleet_state, 'disk1', 'basic')
        tenant.deploy(fleet_state, 'disk1')
        res = tenant.backup(fleet_state, 'disk1')       # نسخة سليمة أولاً
        assert res.get('success') is True
        mock_filesystem.fill_to(99)                     # 99% ممتلئ
        with pytest.raises(tenant.DiskFull):
            tenant.backup(fleet_state, 'disk1')
        # النسخة السابقة لا تزال سليمة ومحققة (لا corruption إطلاقاً)
        backup_be = fleet_state.backends['backup']
        assert backup_be.backup_final_verified('disk1') is True
        assert backup_be.verify_backup(
            'disk1', backup_be.last_backup('disk1')['backup_id']) is True

    def test_env_file_deleted_accidentally(
            self, fleet_state, mock_filesystem):
        """حذف .env بالخطأ → doctor يكشف WARNING بـ«.env missing»،
        والتوليد التلقائي يستعيد البنية (الأسرار تُولَّد من جديد)
        فيعود doctor أخضر OK."""
        tenant.new(fleet_state, 'env1', 'basic')
        tenant.deploy(fleet_state, 'env1')
        tenant.backup(fleet_state, 'env1')              # نسخة محققة للفحوص
        env_path = fleet_state.backends['docker'].env_path('env1')
        mock_filesystem.delete(env_path)                # الكارثة: حُذف .env
        report = doctor_mod.doctor(fleet_state, 'env1')
        assert report['status'] == 'WARNING'
        assert any('مفقود' in issue for issue in report['issues'])
        # التوليد التلقائي يستعيد البنية لكن الأسرار تُولد anew
        tenant.regenerate_env(fleet_state, 'env1')
        report = doctor_mod.doctor(fleet_state, 'env1')
        assert report['status'] == 'OK'
        # .env الجديد بالبنية الكاملة والتصريح الصحيح
        assert os.stat(env_path).st_mode & 0o777 == 0o600

    def test_destroy_with_concurrent_backup(self, fleet_state, mock_backup):
        """destroy أثناء نسخة جارية → يُرفض (BackupInProgress)؛ بعد
        اكتمالها وإتاحة النسخة النهائية المحققة → التدمير يكتمل نظيفاً."""
        tenant.new(fleet_state, 'conc', 'basic')
        tenant.deploy(fleet_state, 'conc')
        mock_backup.start_async('conc')                 # نسخة جارية الآن
        token = tenant.make_destroy_token(
            'conc', box_secret=fleet_state.box_secret or None)
        with pytest.raises(tenant.BackupInProgress):
            tenant.destroy(fleet_state, 'conc', confirm_token=token)
        # الزبون لم يُدمَّر بعد — ينتظر اكتمال النسخة
        assert fleet_state.get_tenant('conc') is not None
        mock_backup.wait_for_completion('conc')
        mock_backup.enable_final_verified()
        token = tenant.make_destroy_token(
            'conc', box_secret=fleet_state.box_secret or None)
        tenant.destroy(fleet_state, 'conc', confirm_token=token)
        assert fleet_state.get_tenant('conc') is None
        assert fleet_state.history_contains('conc', 'destroyed')
