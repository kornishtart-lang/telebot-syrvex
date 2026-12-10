# services/catalog_service.py
# المرحلة 2 من خطة إعادة الهيكلة الجراحية
# منقول من: services/order_service.py
# المسؤولية: إدارة الكتالوج — الأقسام والمنتجات والمخزون فقط
# ⚠️ لا تحتوي هذا الملف على: execute_purchase, execute_cart_purchase,
# أو أي منطق مالي — هذه تبقى في order_service.py (الذرية المالية FA-01)
# methods الـ Inventory انتُقلت لـ catalog_inventory.py كـ Mixin
# (CatalogInventoryMixin) للحفاظ على قاعدة الـ 500 سطر.

import logging
from decimal import Decimal
from typing import List, Tuple, Optional
from sqlalchemy.future import select
from sqlalchemy import select as sa_select
from sqlalchemy import func as sa_func
from sqlalchemy import or_ as sa_or

from database.manager import db_manager
from database.models import Product, Category, InventoryItem, Order
from database.constants import InventoryStatus, OrderStatus
# CatalogInventoryMixin يوفر add_inventory_items و clear_inventory.
from services.catalog_inventory import CatalogInventoryMixin

logger = logging.getLogger(__name__)


class CatalogService(CatalogInventoryMixin):
    """خدمة إدارة الكتالوج — المنتجات والأقسام والمخزون"""

    # ═══════════════════════════════════════════════════
    # المجموعة الأولى: الأقسام (Categories)
    # ═══════════════════════════════════════════════════

    async def get_categories(self, only_active: bool = True):
        """جلب الأقسام المتاحة للمستخدمين"""
        try:
            return await db_manager.get_categories(only_active=only_active)
        except Exception as e:
            logger.error(f"Error in get_categories: {e}")
            return []

    async def get_categories_admin(self):
        """جلب كافة الأقسام للمشرفين (بما فيها غير النشطة)"""
        try:
            return await db_manager.get_categories(only_active=False)
        except Exception as e:
            logger.error(f"Error in get_categories_admin: {e}")
            return []

    async def get_category_details(self, category_id: int):
        """جلب تفاصيل قسم محدد"""
        try:
            return await db_manager.get_category(category_id)
        except Exception as e:
            logger.error(f"Error in get_category_details: {e}")
            return None

    async def create_category(
        self,
        name: str,
        admin_id: int,
        parent_id: int | None = None,
        description_ar: str | None = None,
        description_en: str | None = None,
        sort_order: int | None = None,
        icon: str | None = None,
    ) -> Category:
        """إنشاء قسم جديد — يقبل الآن parent_id + description + sort_order + icon

        [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-29] ``sort_order`` و``icon``
        يقبلان هنا (كل استعلامات الترتيب تستهلك sort_order أصلاً).
        """
        try:
            async with db_manager.get_session() as session:
                category = Category(
                    name=name,
                    is_active=True,
                    parent_id=parent_id,
                    description_ar=description_ar,
                    description_en=description_en,
                    sort_order=sort_order if sort_order is not None else 0,
                    icon=icon,
                )
                session.add(category)
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="CREATE_CATEGORY",
                    target_type="Category",
                    target_id=name,
                    details=f"تم إنشاء قسم جديد: {name} (parent={parent_id})",
                    session=session
                )
                await session.commit()
                await session.refresh(category)
                return category
        except Exception as e:
            logger.error(f"Error in create_category: {e}")
            raise e

    async def update_category(
        self,
        category_id: int,
        admin_id: int,
        name: str = None,
        description_ar: str = None,
        description_en: str = None,
        sort_order: int = None,
        icon: str = None,
    ) -> Tuple[bool, str]:
        """تحديث بيانات قسم — يدعم تعديل الاسم والنص التوضيحي وsort_order وicon

        [NAV-CAT v3.0 / المرحلة 5 — 5.3/P-29] قبول ``sort_order`` (كان
        الحقل موجوداً ويُستهلك في كل استعلامات الترتيب لكن لا واجهة
        تكتبه) و``icon``. ``icon=""`` تعني إزالة الأيقونة (NULL).
        """
        try:
            async with db_manager.get_session() as session:
                stmt = select(Category).where(Category.id == category_id).with_for_update()
                category = (await session.execute(stmt)).scalar_one_or_none()
                if not category:
                    return False, "القسم غير موجود"

                changes = []
                if name is not None and name != category.name:
                    changes.append(f"الاسم: {category.name} → {name}")
                    category.name = name
                if description_ar is not None:
                    category.description_ar = description_ar
                    changes.append("النص التوضيحي (عربي)")
                if description_en is not None:
                    category.description_en = description_en
                    changes.append("النص التوضيحي (إنجليزي)")
                if sort_order is not None and sort_order != category.sort_order:
                    changes.append(f"الترتيب: {category.sort_order} → {sort_order}")
                    category.sort_order = sort_order
                if icon is not None:
                    new_icon = icon if icon.strip() else None
                    if new_icon != category.icon:
                        changes.append("الأيقونة")
                        category.icon = new_icon

                if not changes:
                    return True, "لا توجد تغييرات"

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="UPDATE_CATEGORY",
                    target_type="Category",
                    target_id=str(category_id),
                    details=f"تحديث القسم: {', '.join(changes)}",
                    session=session
                )
                await session.commit()
                return True, "تم تحديث القسم بنجاح"
        except Exception as e:
            logger.error(f"Error in update_category: {e}")
            return False, f"خطأ: {str(e)}"

    async def move_category(
        self, category_id: int, direction: str, admin_id: int,
    ) -> Tuple[bool, str]:
        """[NAV-CAT v3.0 / المرحلة 5 — 5.3/P-29] تحريك القسم خطوة واحدة
        بتبديل ``sort_order`` مع جاره المباشر داخل نفس نطاق الأب.

        ``direction``: 'up' أو 'down'. الإخوان يرتَّبون بـ
        (sort_order, name) — عند تساوي القيم (قديمة كلها 0) تُطبَّع القيم
        تسلسلياً أولاً (0,1,2,…) بالترتيب المعروض ثم يجري التبديل، فلا
        يعلق الزران على قسمين متساويين.
        """
        try:
            async with db_manager.get_session() as session:
                stmt = select(Category).where(Category.id == category_id).with_for_update()
                category = (await session.execute(stmt)).scalar_one_or_none()
                if not category:
                    return False, "القسم غير موجود"
                siblings = (await session.execute(
                    sa_select(Category)
                    .where(Category.parent_id == category.parent_id)
                    .order_by(Category.sort_order, Category.name)
                )).scalars().all()
                if len(siblings) < 2:
                    return True, "لا يوجد إخوة لتبديل الترتيب معهم"
                # تطبيع القيم المتساوية (ترحيل القديم كله 0) بترتيب العرض.
                if len({s.sort_order for s in siblings}) != len(siblings):
                    for pos, s in enumerate(siblings):
                        s.sort_order = pos
                ids = [s.id for s in siblings]
                pos = ids.index(category_id)
                swap_pos = pos - 1 if direction == "up" else pos + 1
                if swap_pos < 0 or swap_pos >= len(siblings):
                    return True, "القسم عند حافة الترتيب أصلاً"
                neighbor = siblings[swap_pos]
                category.sort_order, neighbor.sort_order = (
                    neighbor.sort_order, category.sort_order)
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="MOVE_CATEGORY",
                    target_type="Category",
                    target_id=str(category_id),
                    details=(
                        f"تحريك القسم {category.name} خطوة "
                        f"{'للأعلى' if direction == 'up' else 'للأسفل'} "
                        f"(تبديل sort_order مع القسم {neighbor.name})"),
                    session=session,
                )
                await session.commit()
                return True, "تم تحديث ترتيب القسم بنجاح"
        except Exception as e:
            logger.error(f"Error in move_category: {e}")
            return False, f"خطأ: {str(e)}"

    async def update_category_margin(
        self,
        category_id: int,
        admin_id: int,
        margin_percent: Optional[Decimal],
    ) -> Tuple[bool, str]:
        """[PHASE_9 / T9.3] تعديل هامش القسم الطبقي (للأقسام المُدارة بالمزود فقط).

        margin_percent=None تعني «وراثة الأب ثم العام» (NULL في العمود).
        القيمة تُطبَّق عند مزامنة الكتالوج القادمة (أو إعادة التسعير الجماعية —
        الجزء 3)؛ الأسعار القائمة لا تُلمس هنا.
        """
        from decimal import ROUND_HALF_UP
        try:
            async with db_manager.get_session() as session:
                stmt = select(Category).where(Category.id == category_id).with_for_update()
                category = (await session.execute(stmt)).scalar_one_or_none()
                if not category:
                    return False, "القسم غير موجود"
                if not category.is_provider_managed:
                    return False, "الهامش يُعدَّل للأقسام المُدارة بالمزود فقط"

                if margin_percent is None:
                    category.margin_percent = None
                    details = f"إلغاء تجاوز هامش القسم (يرث الأب ثم العام): {category.name}"
                else:
                    if margin_percent < 0 or margin_percent > 100:
                        return False, "الهامش يجب أن يكون بين 0 و 100"
                    category.margin_percent = margin_percent.quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP)
                    details = (
                        f"ضبط هامش القسم إلى {category.margin_percent}%: {category.name}"
                    )

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="UPDATE_CATEGORY_MARGIN",
                    target_type="Category",
                    target_id=str(category_id),
                    details=details,
                    session=session
                )
                await session.commit()
                return True, "تم تحديث هامش القسم بنجاح"
        except Exception as e:
            logger.error(f"Error in update_category_margin: {e}")
            return False, f"خطأ: {str(e)}"

    async def toggle_category(self, category_id: int, admin_id: int) -> Tuple[bool, str]:
        """تفعيل أو تعطيل قسم.

        [P3-V2 / AD-2] الأقسام المُدارة بالمزود: التعطيل قرار إداري يُسجَّل
        في `admin_disabled` (وis_active يتبعه فوراً للإخفاء الفوري) — المزامنة
        لا تفعّل قسماً عطّله الأدمن. الأقسام اليدوية كما كانت (is_active فقط).
        """
        try:
            async with db_manager.get_session() as session:
                stmt = select(Category).where(Category.id == category_id).with_for_update()
                category = (await session.execute(stmt)).scalar_one_or_none()
                if not category:
                    return False, "القسم غير موجود"

                if getattr(category, "is_provider_managed", False):
                    category.admin_disabled = not category.admin_disabled
                    category.is_active = not category.admin_disabled
                    status = "نشط" if category.is_active else "معطل إدارياً (فوق المزامنة)"
                else:
                    category.is_active = not category.is_active
                    status = "نشط" if category.is_active else "معطل"
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="TOGGLE_CATEGORY",
                    target_type="Category",
                    target_id=str(category_id),
                    details=f"تم تغيير حالة القسم إلى: {status}",
                    session=session
                )
                await session.commit()
                return True, f"تم تغيير حالة القسم إلى: {status}"
        except Exception as e:
            logger.error(f"Error in toggle_category: {e}")
            return False, f"خطأ: {str(e)}"

    # ═══════════════════════════════════════════════════
    # المجموعة الثانية: المنتجات (Products)
    # ═══════════════════════════════════════════════════

    async def get_products_by_category(self, category_id: int, only_active: bool = True):
        """جلب المنتجات التابعة لقسم معين"""
        try:
            return await db_manager.get_products(category_id=category_id, only_active=only_active)
        except Exception as e:
            logger.error(f"Error in get_products_by_category: {e}")
            return []

    async def get_products_by_category_admin(self, category_id: int) -> List[Product]:
        """جلب كافة منتجات قسم معين (للمشرفين)"""
        try:
            return await db_manager.get_products(category_id=category_id, only_active=False)
        except Exception as e:
            logger.error(f"Error in get_products_by_category_admin: {e}")
            return []

    async def get_product_details(self, product_id: int):
        """جلب تفاصيل منتج محدد"""
        try:
            return await db_manager.get_product(product_id)
        except Exception as e:
            logger.error(f"Error in get_product_details: {e}")
            return None

    async def get_product_price(self, product_id: int) -> Optional[int]:
        """جلب سعر منتج محدد"""
        try:
            product = await db_manager.get_product(product_id)
            return product.price_usd if product else None
        except Exception as e:
            logger.error(f"Error in get_product_price: {e}")
            return None

    async def create_product(self, category_id: int, name: str, description: str, price_usd: int, stock_quantity: int, has_auto_inventory: bool, requires_player_id: bool = False, product_type: str = "digital", admin_id: Optional[int] = None, description_en: str = None) -> Product:
        """إنشاء منتج جديد في قاعدة البيانات — إضافة description_en

        [P3-V2 / AD-8 / AD-08] دفاع عمق بنفس قواعد مسار التعديل
        (update_product): سعر <= 0 ومخزون < ‎-1 مرفوضان — القاعدة في الخدمة
        تحرس أي مستدعٍ مستقبلي لا رحلة FSM وحدها.
        """
        if int(price_usd) <= 0:
            logger.warning(
                "[AD-8] create_product رفض سعراً غير موجب: %s", price_usd)
            return None
        if int(stock_quantity) < -1:
            logger.warning(
                "[AD-8] create_product رفض مخزوناً سالباً: %s", stock_quantity)
            return None
        async with db_manager.get_session() as session:
            product = Product(
                category_id=category_id,
                name=name,
                description_ar=description,
                # حفظ الوصف الإنجليزي — fallback للعربي إن لم يُمرَّر
                description_en=description_en if description_en else description,
                price_usd=price_usd,
                stock_quantity=stock_quantity,
                has_auto_inventory=has_auto_inventory,
                requires_player_id=requires_player_id,
                product_type=product_type,
                is_active=True
            )
            session.add(product)

            if admin_id:
                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="CREATE_PRODUCT",
                    target_type="PRODUCT",
                    target_id=name,
                    details=f"تم إنشاء منتج جديد: {name} في القسم {category_id}",
                    session=session
                )

            await session.commit()
            await session.refresh(product)
            return product

    async def update_product(self, product_id: int, admin_id: int, **kwargs) -> Tuple[bool, str]:
        """تحديث بيانات منتج"""
        try:
            async with db_manager.get_session() as session:
                stmt = select(Product).where(Product.id == product_id).with_for_update()
                product = (await session.execute(stmt)).scalar_one_or_none()
                if not product:
                    return False, "المنتج غير موجود"

                # خريطة الحقول لتصحيح المسميات بين FSM وقاعدة البيانات
                field_map = {
                    "price_cents": "price_usd",
                    "stock": "stock_quantity",
                    "name": "name",
                    "description": "description_ar"
                }

                # Mass-assignment guard — قائمة بيضاء صريحة للحقول
                # المسموح بتحديثها. الكود القديم يستخدم hasattr(product, db_field) فيسمح
                # بتعيين id, created_at, is_active (عبر تجاوز الـ toggle)، وغيرها.
                ALLOWED_FIELDS = {
                    "name", "description_ar", "description_en", "price_usd",
                    "stock_quantity", "requires_player_id", "is_active",
                    "product_type", "has_auto_inventory"
                }

                for key, value in kwargs.items():
                    db_field = field_map.get(key, key)
                    if db_field not in ALLOWED_FIELDS:
                        # رفض صريح بدل التجاهل الصامت —
                        # يكشف محاولات حقن حقول داخلية (id, created_at) في الـ logs.
                        logger.warning(
                            f"[update_product] Rejected attempt to set field: {db_field} "
                            f"(product_id={product_id}, admin_id={admin_id})"
                        )
                        continue
                    # type validation لمنع قيم خاطئة تصل قاعدة البيانات صامتة
                    if db_field in ("price_usd", "stock_quantity"):
                        try:
                            value = int(value)
                        except (TypeError, ValueError):
                            return False, f"قيمة غير صالحة للحقل '{db_field}': يجب أن يكون رقماً صحيحاً"
                        if db_field == "price_usd" and value <= 0:
                            return False, "السعر يجب أن يكون أكبر من صفر"
                        if db_field == "stock_quantity" and value < -1:
                            return False, "المخزون يجب أن يكون -1 (غير محدود) أو أكبر من 0"
                    setattr(product, db_field, value)
                    # [P3-V2 / AD-2] تحرير سعر منتج مزود يدوياً ← يُسجَّل
                    # في price_override_cents فلا تلغيه المزامنة القادمة (يغلق
                    # بند STATE §7.4: التحرير المفرد كان يُدفَع كل دورة).
                    # إعادة التسعير الجماعية هي الأداة الصريحة التي تمسحه.
                    if (db_field == "price_usd"
                            and getattr(product, "provider_code", None)):
                        product.price_override_cents = int(product.price_usd)

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="UPDATE_PRODUCT",
                    target_type="Product",
                    target_id=str(product_id),
                    details=f"تحديث بيانات المنتج: {kwargs}",
                    session=session
                )
                await session.commit()
                return True, "تم تحديث المنتج بنجاح"
        except Exception as e:
            logger.error(f"Error in update_product: {e}")
            return False, f"خطأ: {str(e)}"

    async def toggle_product(self, product_id: int, admin_id: int) -> Tuple[bool, str]:
        """تفعيل أو تعطيل منتج (toggle is_active).

        [P3-V2 / AD-2] منتج المزود: التعطيل قرار إداري يُسجَّل في
        `admin_disabled` (وis_active يتبعه فوراً) — صيغة المزامنة
        `is_active = (لا نفاد) AND (لا تعطيل إداري)` تُبقي قرار الأدمن فوق
        كل دورة (يغلق AD-02: كان التعطيل يُلغى بالمزامنة التالية). المنتج
        اليدوي كما كان حرفياً (is_active فقط، admin_disabled لا يُمس).
        """
        try:
            async with db_manager.get_session() as session:
                stmt = select(Product).where(Product.id == product_id).with_for_update()
                product = (await session.execute(stmt)).scalar_one_or_none()
                if not product:
                    return False, "المنتج غير موجود"

                if getattr(product, "provider_code", None):
                    product.admin_disabled = not product.admin_disabled
                    product.is_active = not product.admin_disabled
                    new_state = "مفعّل" if product.is_active else (
                        "معطّل إدارياً — قرارك يبقى فوق المزامنة")
                else:
                    # ضمان التحديث الفعلي
                    product.is_active = not product.is_active
                    new_state = "مفعّل" if product.is_active else "معطّل"
                session.add(product)

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="TOGGLE_PRODUCT",
                    target_type="Product",
                    target_id=str(product_id),
                    details=f"تغيير حالة المنتج '{product.name}' إلى: {new_state}",
                    session=session
                )
                await session.commit()
                return True, f"تم تغيير حالة المنتج إلى: {new_state}"
        except Exception as e:
            logger.error(f"Error in toggle_product: {e}")
            return False, f"خطأ: {str(e)}"

    async def delete_product(self, product_id: int, admin_id: int) -> Tuple[bool, str]:
        """ حذف منتج بأمان مع تنظيف المخزون وفصل الطلبات التاريخية"""
        try:
            async with db_manager.get_session() as session:
                stmt = select(Product).where(Product.id == product_id).with_for_update()
                product = (await session.execute(stmt)).scalar_one_or_none()
                if not product:
                    return False, "المنتج غير موجود"

                product_name = product.name

                # التحقق من عدم وجود طلبات نشطة/معلقة مرتبطة بالمنتج
                # ASSERT: حذف منتج له طلب PAID → يجب أن يُرفض
                # ASSERT: حذف منتج بدون طلبات → يجب أن ينجح
                active_orders_stmt = select(Order).where(
                    Order.product_id == product_id,
                    Order.status.in_([
                        OrderStatus.NEW,
                        OrderStatus.PENDING,
                        OrderStatus.PAID,
                        OrderStatus.IN_PROGRESS
                    ])
                )
                active_orders = (await session.execute(active_orders_stmt)).scalars().all()
                if active_orders:
                    return False, f"لا يمكن حذف المنتج: يوجد {len(active_orders)} طلب نشط مرتبط به"

                # تنظيف العلاقات غير النشطة قبل الحذف.
                # حذف كتلة except StopAsyncIteration — كانت تخفي
                # أخطاءً حقيقية في الإنتاج (StopAsyncIteration لا تُطلق من SQLAlchemy
                # الحقيقي، فقط من mocks الاختبار). أي استثناء فعلي يجب أن يطفو للأعلى.
                from sqlalchemy import update as sa_update, delete as sa_delete
                from database.models import CartItem
                await session.execute(
                    sa_update(Order).where(
                        Order.product_id == product_id,
                        Order.status.notin_([
                            OrderStatus.NEW,
                            OrderStatus.PENDING,
                            OrderStatus.PAID,
                            OrderStatus.IN_PROGRESS
                        ])
                    ).values(product_id=None)
                )

                await session.execute(
                    sa_delete(CartItem).where(CartItem.product_id == product_id)
                )

                await session.execute(
                    sa_delete(InventoryItem).where(
                        InventoryItem.product_id == product_id,
                        InventoryItem.status == InventoryStatus.AVAILABLE
                    )
                )
                await session.execute(
                    sa_update(InventoryItem).where(
                        InventoryItem.product_id == product_id,
                        InventoryItem.status != InventoryStatus.AVAILABLE
                    ).values(product_id=None)
                )

                await db_manager.add_audit_log(
                    admin_id=admin_id,
                    action="DELETE_PRODUCT",
                    target_type="Product",
                    target_id=str(product_id),
                    details=f"حذف المنتج: {product_name} مع تنظيف المخزون وفصل الطلبات التاريخية",
                    session=session
                )
                await session.delete(product)
                await session.commit()
                return True, f"تم حذف المنتج '{product_name}' بنجاح"
        except Exception as e:
            logger.error(f"Error in delete_product: {e}")
            return False, f"خطأ: {str(e)}"

    # ═══════════════════════════════════════════════════
    # المجموعة الثالثة (Inventory) انتُقلت لـ catalog_inventory.py
    # (CatalogInventoryMixin). التوافق الخلفي محفوظ عبر الوراثة.
    # ═══════════════════════════════════════════════════

    async def get_root_categories(self, only_active: bool = True):
        """ جلب الأقسام الجذرية فقط (parent_id IS NULL)"""
        try:
            async with db_manager.get_session() as session:
                stmt = sa_select(Category).where(Category.parent_id.is_(None))
                if only_active:
                    stmt = stmt.where(Category.is_active.is_(True))
                stmt = stmt.order_by(Category.sort_order, Category.name)
                result = await session.execute(stmt)
                return result.scalars().all()
        except Exception as e:
            logger.error(f"Error in get_root_categories: {e}")
            return []

    async def get_subcategories(self, parent_id: int):
        """ جلب الأقسام الفرعية لقسم معين"""
        try:
            async with db_manager.get_session() as session:
                result = await session.execute(
                    sa_select(Category)
                    .where(Category.parent_id == parent_id, Category.is_active.is_(True))
                    .order_by(Category.sort_order, Category.name)
                )
                return result.scalars().all()
        except Exception as e:
            logger.error(f"Error in get_subcategories: {e}")
            return []

    async def search_game_categories(self, query: str, limit: int = 20):
        """[PHASE_10.P3v2 / CAT → NAV-CAT v3.0 / المرحلة 2 — P-26/P-50]
        بحث الألعاب للزبون (عربي/إنجليزي/جزئي — حساسية أحرف مسترخية).

        الأهداف الثلاثة (نص V2 + توسيع المرحلة 2):
          1. اسم قسم اللعبة (Category.name) — كل الأقسام النشطة لا
             المُدارة حصراً (شرط ``is_provider_managed`` أُسقط — P-26).
          2. كود اللعبة: استعلام مثل «mlbb» يطابق الكود فيُرشد لاسمه العربي
             (GAME_NAMES_AR من مزامنة الكتالوج — استيراد كسول لتفادي الحلقة).
          3. أسماء المنتجات («Twilight» ← قسم لعبتها) — كل المنتجات النشطة
             (المزوّد واليدوي معاً — شرط ``provider_code`` أُسقط: منتج يدوي
             كان غير قابل للعثور عليه إطلاقاً — P-26).

        [المرحلة 2 — P-50] المطابقة صارت ILIKE موحّداً داخل SQL بـ LIMIT
        في جلب الأقسام (كان مسح Python للجدول كاملاً بلا LIMIT)، وأقسام
        المنتجات تُجلب دفعة واحدة بـ IN (كان استعلام Category لكل منتج —
        N+1).

        المخرجات: قائمة أقسام (≤ limit) — أزرارها تعيد استخدام
        CategoryCallback(action="view") القائمة (مسجلة أصلاً).
        """
        try:
            q = (query or "").strip().lower()
            if not q:
                return []
            # أسماء مطابقة إضافية من أكواد الألعاب («mlbb» ← الاسم العربي).
            match_names = {q}
            try:
                from services.provider_catalog_service import GAME_NAMES_AR
                for code, ar_name in GAME_NAMES_AR.items():
                    if q in code.lower():
                        match_names.add(ar_name.lower())
            except Exception as imp_err:  # استيراد كسول — لا يكسر البحث
                logger.debug(f"search: GAME_NAMES_AR unavailable: {imp_err}")

            async with db_manager.get_session() as session:
                # 1) أقسام الألعاب بالاسم (parent غير فارغ = لعبة) — ILIKE
                #    موحّد في SQL + LIMIT، وكل الأقسام النشطة (P-26/P-50).
                cat_stmt = (
                    sa_select(Category)
                    .where(
                        Category.is_active.is_(True),
                        Category.parent_id.isnot(None),
                        sa_or(*[
                            Category.name.ilike(f"%{name}%")
                            for name in match_names
                        ]),
                    )
                    .order_by(Category.sort_order, Category.name)
                    .limit(limit)
                )
                results: list = list(
                    (await session.execute(cat_stmt)).scalars().all())
                # 2) المنتجات (كل المنتجات النشطة — المزوّد واليدوي معاً) ←
                #    أقسامها بجلب دفعة واحدة بـ IN (لا Category لكل منتج).
                if len(results) < limit:
                    seen_ids = {c.id for c in results}
                    prod_stmt = (
                        sa_select(Product)
                        .where(
                            Product.is_active.is_(True),
                            Product.name.ilike(f"%{query.strip()}%"),
                        )
                        .order_by(Product.name)
                        .limit(200)
                    )
                    prods = (await session.execute(prod_stmt)).scalars().all()
                    cat_ids = {
                        p.category_id for p in prods
                        if p.category_id and p.category_id not in seen_ids
                    }
                    cats_by_id: dict = {}
                    if cat_ids:
                        cats_stmt = sa_select(Category).where(
                            Category.id.in_(cat_ids),
                            Category.is_active.is_(True))
                        cats_by_id = {
                            c.id: c
                            for c in (await session.execute(
                                cats_stmt)).scalars().all()
                        }
                    # ترتيب النتائج بترتيب أسماء المنتجات (كما كان) مع
                    # إزالة التكرار (منتجات عدة في القسم نفسه).
                    for p in prods:
                        cat = (cats_by_id.get(p.category_id)
                               if p.category_id else None)
                        if cat is not None and cat.id not in seen_ids:
                            results.append(cat)
                            seen_ids.add(cat.id)
                        if len(results) >= limit:
                            break
                return results[:limit]
        except Exception as e:
            logger.error(f"Error in search_game_categories: {e}")
            return []

    async def get_category_starting_price(self, category_id: int) -> Optional[int]:
        """[NAV-CAT v3.0 / المرحلة 2 — R7] أرخص باقة في القسم (سنتات) —
        ترويسة «ابتداءً من X$» في شاشات الأقسام.

        النطاق: باقات القسم مباشرة + باقات أقسامه الفرعية المباشرة النشطة
        (شاشة جذر «شحن الألعاب» تعرض أرخص باقة بين ألعابه كلها). استعلام
        MIN واحد — بلا جلب صفوف. ``None`` إذا لا باقات نشطة في النطاق.
        """
        try:
            async with db_manager.get_session() as session:
                # (is_(True) لا == True — نمط SQLAlchemy النظيف: لا يضيف
                # E712 جديد فوق أساس الفرع.)
                sub_ids = sa_select(Category.id).where(
                    Category.parent_id == category_id,
                    Category.is_active.is_(True))
                stmt = sa_select(sa_func.min(Product.price_usd)).where(
                    Product.is_active.is_(True),
                    sa_or(Product.category_id == category_id,
                          Product.category_id.in_(sub_ids)))
                return (await session.execute(stmt)).scalar_one_or_none()
        except Exception as e:
            logger.error(f"Error in get_category_starting_price: {e}")
            return None



    async def has_subcategories(self, category_id: int) -> bool:
        """ هل للقسم أقسام فرعية نشطة؟ — مطلوب لمنطق العرض الذكي في products.py"""
        try:
            async with db_manager.get_session() as session:
                stmt = sa_select(Category.id).where(
                    Category.parent_id == category_id,
                    Category.is_active.is_(True)
                ).limit(1)
                result = await session.execute(stmt)
                return result.scalar_one_or_none() is not None
        except Exception as e:
            logger.error(f"Error in has_subcategories: {e}")
            return False

    async def get_subcategory_counts(self, parent_ids: list) -> dict:
        """[NAV-CAT v3.0 / المرحلة 5 — 5.9/P-46] عدد الأبناء النشطين لكل
        قسم في استعلام GROUP BY واحد — بديل N+1 عن استدعاء
        ``has_subcategories`` لكل جذر في شاشات الأقسام.

        تعيد قاموساً {category_id: عدد_الأبناء_النشطين} — القسم بلا أبناء
        يغيب من القاموس (``.get(cid, 0)`` في المستهلك).
        """
        if not parent_ids:
            return {}
        try:
            async with db_manager.get_session() as session:
                stmt = (
                    sa_select(Category.parent_id, sa_func.count(Category.id))
                    .where(Category.parent_id.in_(parent_ids),
                           Category.is_active.is_(True))
                    .group_by(Category.parent_id)
                )
                rows = (await session.execute(stmt)).all()
                return {pid: int(cnt or 0) for pid, cnt in rows}
        except Exception as e:
            logger.error(f"Error in get_subcategory_counts: {e}")
            return {}

    async def search_products_admin(
        self, query: str, category_id: int | None = None,
        limit: int = 10, offset: int = 0,
    ) -> Tuple[list, int]:
        """[NAV-CAT v3.0 / المرحلة 5 — 5.1/P-27] بحث منتجات الأدمن بالاسم
        الجزئي (ILIKE على products.name) مع فلترة قسم اختيارية — مقسّم
        LIMIT/OFFSET من اليوم الأول (يتجنب عيب بحث المستخدمين المقصوص عند
        20 بلا ترقيم — user_service.SEARCH_USERS_LIMIT).

        النمط المرجعي: ``search_users_advanced`` (تهريب حروف LIKE
        ``\\\\``/``%``/``_`` + escape) — ترتيب حتمي بالاسم ثم المعرف.
        تعيد (شريحة الصفحة، الإجمالي).
        """
        q = (query or "").strip()
        if not q:
            return [], 0
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        try:
            async with db_manager.get_session() as session:
                base = [Product.name.ilike(pattern, escape="\\")]
                if category_id:
                    base.append(Product.category_id == category_id)
                total = int((await session.execute(
                    sa_select(sa_func.count(Product.id)).where(*base)
                )).scalar() or 0)
                if not total:
                    return [], 0
                products = (await session.execute(
                    sa_select(Product)
                    .where(*base)
                    .order_by(Product.name, Product.id)
                    .limit(limit).offset(max(0, offset))
                )).scalars().all()
                return list(products), total
        except Exception as e:
            logger.error(f"Error in search_products_admin: {e}")
            return [], 0

    async def get_category_by_id(self, category_id: int):
        """ جلب قسم واحد بالـ ID"""
        try:
            async with db_manager.get_session() as session:
                result = await session.execute(
                    sa_select(Category).where(Category.id == category_id)
                )
                return result.scalar_one_or_none()
        except Exception as e:
            logger.error(f"Error in get_category_by_id: {e}")
            return None

catalog_service = CatalogService()