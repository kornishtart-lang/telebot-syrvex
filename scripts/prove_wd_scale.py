"""إثبات رقمي لوحدة تحويل مبلغ السحب في execute_withdrawal.

العقد المرجعي (3 مواضع قائمة + خطة C-3):
  syp_per_usd = dollar_rate_stored / 100        (المخزن ×100)
  amount_syp   = (usd_cents / 100) * syp_per_usd  (سنتات → دولار → ليرة)

المشتبه به في payout_service.execute_withdrawal:
  amount_syp = usd_cents * (dollar_rate_stored / 100)   ← يسقط القسمة على 100
"""
from decimal import Decimal as D

RATE_STORED = 1250000          # أدمن أدخل 12500 ل.س/$ → مخزَّن ×100
SYP_PER_USD = D(RATE_STORED) / D(100)   # = 12500 ل.س/$

def correct_syp(usd_cents: int) -> D:
    return (D(usd_cents) / D(100)) * SYP_PER_USD

def buggy_syp(usd_cents: int) -> D:
    # حرفياً كما في payout_service.py:361-362
    return D(int(usd_cents)) * (D(str(RATE_STORED)) / D("100"))

for usd in (1, 10, 50, 100):
    c = usd * 100
    print(f"سحب ${usd:>3} ({c:>5} سنت): "
          f"الصحيح {correct_syp(c):>12,.0f} ل.س · "
          f"الكود الحالي {buggy_syp(c):>14,.0f} ل.س · "
          f"مضاعف الخطأ ×{buggy_syp(c)/correct_syp(c):.0f}")
