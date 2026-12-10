# ADR-0002: تبني Repository Pattern لطبقة قاعدة البيانات

- **الحالة:** مقبول (Accepted)
- **التاريخ:** 2026-07-02
- **المسؤول:** مهندس البرمجيات (Bot Maintenance Team)
- **يرتبط بـ:** ADR-0001 (تأجيل إعادة الهيكلة)، الجولة 5 من 7 (`round5-database-manager-split`)

---

## 1. السياق (Context)

`database/manager.py` وصل إلى 879 سطراً كـ God Class واحد (`DatabaseManager`)
يحمل 55+ method تغطي كيانات غير مترابطة: مستخدمون، طلبات، منتجات، كوبونات،
سلة، محفظة، تدقيق. أي تعديل بسيط على منطق طلب واحد كان يتطلب فتح ملف
بحجم 879 سطراً ومراجعته بالكامل، وارتفع احتمال تعارضات الدمج (merge
conflicts) بين مطورين يعملون على كيانات مختلفة في نفس الملف.

56 موقعاً في الكود يستوردون `from database.manager import db_manager`،
لذا أي حل يكسر هذه الواجهة كان مرفوضاً سلفاً.

## 2. القرار (Decision)

تقسيم `DatabaseManager` إلى **7 مستودعات متخصصة** في
`database/repositories/`، كل واحد مسؤول عن كيان أو مجموعة كيانات مترابطة
بنيوياً:

`UserRepository`, `OrderRepository`, `ProductRepository`,
`CouponRepository`, `CartRepository`, `WalletRepository`,
`AuditRepository`.

`database/manager.py` نفسه يبقى موجوداً لكن يتحول إلى **Facade** (270
سطراً) يفوِّض كل استدعاء على `db_manager` إلى المستودع المناسب، بنفس
الـ signature بالضبط.

## 3. البدائل المرفوضة (Alternatives Considered)

- **تقسيم حسب نوع العملية (قراءة/كتابة) بدل الكيان:** رُفض لأنه يزيد
  التنقل بين ملفين لفهم دورة حياة كيان واحد (مثلاً: قراءة وكتابة Wallet
  مترابطتان منطقياً أكثر من ترابط "كل الكتابات" ببعضها).
- **ORM-level split (عبر SQLAlchemy declarative mixins):** رُفض لأنه
  يتطلب تعديل `database/models.py`، وهو ملف مُقيَّد صراحة بعدم اللمس
  ("لم يُمَس" — مؤكَّد بـ `diff` في كل تقرير جولة).

## 4. العواقب (Consequences)

**إيجابيات:**
- كل مستودع ≤ 291 سطراً (حالياً)، أبعد ما يكون عن حد الـ 500.
- مراجعة PR على منطق المحفظة مثلاً تلمس `wallet_repository.py` فقط، لا
  879 سطراً غير ذات صلة.
- الاستيراد القائم (`db_manager`) يعمل دون أي تعديل في 56 موقعاً — تحقُّق
  فعلي عبر `scripts/verify_database_split.py`.

**سلبيات / مخاطر مقبولة:**
- طبقة تفويض إضافية (Facade → Repository) تضيف قفزة استدعاء واحدة —
  أثر أداء مهمل عملياً.
- أي method جديدة يجب إضافتها في مكانين: المستودع + توقيع التفويض في
  الـ Facade. يُخفَّف هذا بـ `scripts/verify_database_split.py` الذي
  يتحقق AST-based من تطابق التوقيعات.

## 5. التحقق

`grep with_for_update database/repositories/*.py | wc -l` = 10 (مطابق
للأصل)، `database/models.py` diff فارغ، 55 method موجودة كـ callable على
`db_manager` — تفاصيل كاملة في سجل الجولات (الجولة 5؛ مؤرشف خارجيًا — `docs/history/README.md`).
