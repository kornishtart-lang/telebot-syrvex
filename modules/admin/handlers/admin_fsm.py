# admin_fsm.py — stub نظيف بعد المرحلة 5
# [NEW-CRIT-02 FIX] إزالة router.include_router() الذي كان يُعدّل كائنات الـ router الأصلية
# التي تُسجَّل أيضاً مباشرة في main.py، مما يُسبب تعارض handlers.
#
# كل المحتوى موجود في:
#   admin_categories_fsm.py  ← CategoryEditState flows + admin_categories_main
#   admin_products_fsm.py    ← ProductAddState + ProductEditState + ProductFieldEditState flows
#   admin_users_handler.py   ← user handlers (منقول في M4)
#
# main.py يُسجِّل admin_categories_fsm_module.router وadmin_products_fsm_module.router مباشرة.
# هذا الملف لا يُنشئ router مدمجاً لتجنب التضمين المزدوج.

import logging

logger = logging.getLogger(__name__)
# لا يوجد router هنا — التسجيل يتم في main.py مباشرة
