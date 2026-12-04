#!/usr/bin/env python3
"""V9-FIN — إضافة مفتاح i18n واحد (wdadm_refund_failed_alert) ar/en معاً."""
import json
import io

AR = "utils/locales/ar.json"
EN = "utils/locales/en.json"

new_ar = ("🚨 فشل قيد استرداد سحب #{id} — الرصيد لم يُعَد آلياً.\n"
          "تحقق يدوي عاجل من الطلب ومن رصيد المستخدم (لا دين صامت).")
new_en = ("🚨 Withdrawal refund ledger failed for #{id} — balance NOT returned.\n"
          "Urgent manual check of the request and the user's balance (no silent debt).")

for path, val in ((AR, new_ar), (EN, new_en)):
    with io.open(path, encoding="utf-8") as f:
        data = json.load(f)
    assert "wdadm_refund_failed_alert" not in data, f"already in {path}"
    # إدراع بعد wdadm_stuck_alert مباشرة (ترتيب عائلي)
    items = list(data.items())
    out = {}
    for k, v in items:
        out[k] = v
        if k == "wdadm_stuck_alert":
            out["wdadm_refund_failed_alert"] = val
    with io.open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"{path}: {len(out)} keys")

with io.open(AR, encoding="utf-8") as f:
    ar = json.load(f)
with io.open(EN, encoding="utf-8") as f:
    en = json.load(f)
assert len(ar) == len(en) == 1754, (len(ar), len(en))
print("parity OK: 1754 = 1754")
