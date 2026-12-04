
import asyncio
import sys
import os

# إضافة مسار المشروع لتمكين الاستيراد
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from database.manager import db_manager
from database.models import Product
from sqlalchemy import select, update

async def sanitize_products():
    print("🚀 بدء عملية فحص وتنظيف بيانات المنتجات...")
    
    async with db_manager.get_session() as session:
        # 1. جلب كافة المنتجات
        stmt = select(Product)
        result = await session.execute(stmt)
        products = result.scalars().all()
        
        fixed_count = 0
        
        for p in products:
            needs_fix = False
            updates = {}
            
            # القاعدة 1: المنتجات التلقائية لا يجب أن تتطلب معرف لاعب (إلا في حالات نادرة جداً، سنفترض False للتبسيط)
            if p.has_auto_inventory and p.requires_player_id:
                print(f"⚠️ المنتج '{p.name}' (ID: {p.id}) تلقائي ولكن يتطلب معرف لاعب. سيتم التصحيح.")
                updates['requires_player_id'] = False
                needs_fix = True
            
            # القاعدة 2: المنتجات التلقائية يجب أن يكون مخزونها اليدوي 0 (لأن النظام يعتمد على عدد العناصر)
            if p.has_auto_inventory and p.stock_quantity != 0:
                # ملاحظة: قد يكون stock_quantity هو مجموع العناصر، لكننا سنتركه للنظام ليحدثه
                pass 

            # القاعدة 3: التأكد من أن requires_player_id ليس None
            if p.requires_player_id is None:
                updates['requires_player_id'] = False
                needs_fix = True

            if needs_fix:
                await session.execute(
                    update(Product).where(Product.id == p.id).values(**updates)
                )
                fixed_count += 1
        
        await session.commit()
        print(f"✅ تم الانتهاء. عدد المنتجات التي تم تصحيحها: {fixed_count}")

if __name__ == "__main__":
    asyncio.run(sanitize_products())
