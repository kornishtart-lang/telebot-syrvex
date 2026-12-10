"""botctl_lib — نواة طبقة تحكم الأسطول (يستدعيها غلاف ops/fleet/botctl).

الوحدات:
    state.py    — fleet.yml: تحميل/كتابة ذرّية + آلة الحالات + التاريخ + سجل التدقيق
    tenant.py   — دورة حياة الزبون + التوليد (SQL / compose overlay / .env) + توكنات التدمير
    backends.py — الأثر الجانبي الحقيقي (docker / psql / gpg / النسخ) — subprocess بمهلات
    sim.py      — نفس واجهات backends كمحاكاة (harness + الاختبارات — بلا سيرفر)
    doctor.py   — فحوص زبون واحد (العزل + الموارد + النسخ)
    commands.py — CLI الذي يستدعيه الغلاف (python3 -m botctl_lib.commands)

خط أحمر (00_MASTER_PLAN §6.1): لا يوجد هنا أي منطق متجر — طبقة تحكم فقط،
تعمل فوق الكود الذي لا يُمس. ADR-0014: stdlib فقط (yaml خارجي إن توفر،
وإلا parser يدوي مدمج بنفس الدلالات).
"""
__version__ = "1.0.0"
