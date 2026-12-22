"""Alert 2 (order-by date) and alert 4 (dead stock), improved versions. Replays on the simulated history."""
import numpy as np, pandas as pd
from replay_alerts import *

LEAD = {"Global Cool Imports": 50, "Tunis Clim Négoce": 10, "Euro Home Supply": 28,
        "Gaz & Chaleur SARL": 10, "Sahel Électro Distribution": 7, "Cap Bon Électro Gros": 6}

def lateness_estimate(vendor, t):
    """p80 lateness if enough history; otherwise a cautious 25% of the lead time, flagged."""
    n = int(((pol.vendor == vendor) & (pol.receipt <= t)).sum())
    if n >= MIN_HIST:
        return p80_late(vendor, t), n, False
    return int(np.ceil(0.25 * LEAD[vendor])), n, True

# ---------------- alert 2 ----------------
print("== alert 2: order-by date for the season start (known on 15 Jan 2026) ==")
t = pd.Timestamp("2026-01-15"); season = pd.Timestamp("2026-05-01")
for v in ("Global Cool Imports", "Tunis Clim Négoce"):
    late, n, low = lateness_estimate(v, t)
    ob = season - pd.Timedelta(days=LEAD[v] + late)
    print(f"{v}: lead {LEAD[v]} d + lateness {late} d ({'cautious default, only '+str(n)+' deliveries' if low else 'p80 of '+str(n)+' deliveries'})"
          f" -> order by {ob.date()}{'  [LOW CONFIDENCE]' if low else ''}")
a = po[(po.vendor == "Global Cool Imports") & (po.order_date.dt.year == 2026) & (po.order_date.dt.month == 2)].iloc[0]
print(f"owner ordered {a.order_date.date()} -> arrived {a.receipt_date.date()} (promised {a.promised_date.date()}, {a.lateness_days if 'lateness_days' in a else (a.receipt_date-a.promised_date).days} days late)")
# would the rule have protected last year's pre-season order if it had been used?
t25 = pd.Timestamp("2025-01-15"); late25, n25, low25 = lateness_estimate("Global Cool Imports", t25)
a25 = po[(po.vendor == "Global Cool Imports") & (po.order_date.dt.year == 2025) & (po.order_date.dt.month == 2)].iloc[0]
print(f"2025: only {n25} deliveries known -> flagged low confidence, cautious lateness {late25} d, order by {(season.replace(year=2025)-pd.Timedelta(days=50+late25)).date()};"
      f" owner ordered {a25.order_date.date()}, arrived {a25.receipt_date.date()}")

# ---------------- alert 4 ----------------
def on_order(c, t):
    return int(po[(po.code == c) & (po.order_date <= t) & (po.receipt_date > t)].qty.sum())

def dead_stock(t_str, count_on_order, thresh=1.5):
    t = pd.Timestamp(t_str); i = days.searchsorted(t); rows = []
    for c in codes:
        if fam[c] not in ("AC_FROID", "AC_REVERSIBLE", "VENTILATION"): continue
        ly_i = days.searchsorted(t - pd.Timedelta(days=364))
        exp60 = SOLD[c].iloc[ly_i: ly_i + 52].sum()
        cur = SOLD[c].iloc[i-27:i+1].sum(); ly = SOLD[c].iloc[ly_i-27:ly_i+1].sum()
        exp60 *= float(np.clip((cur+1)/(ly+1), .5, 2))
        s = int(STOCK[c].iloc[i]); oo = on_order(c, t)
        avail = s + (oo if count_on_order else 0)
        flagged = avail > thresh * max(exp60, 1)
        # truth: at least half of (stock + incoming) is still unsold at 30 Nov
        truth = int(STOCK[c].iloc[-1]) >= 0.5 * (s + oo)
        rows.append((c, s, oo, round(exp60,1), flagged, truth))
    return pd.DataFrame(rows, columns=["code","stock","on_order","exp_sales_60d","flagged","truly_dead"])

print("\n== alert 4: dead-stock risk, AC and fans ==")
tot = {False: [0,0,0], True: [0,0,0]}
for d in ("2026-08-15", "2026-09-01", "2026-09-15"):
    for oo in (False, True):
        r = dead_stock(d, oo)
        tp = int((r.flagged & r.truly_dead).sum()); fp = int((r.flagged & ~r.truly_dead).sum()); fn = int((~r.flagged & r.truly_dead).sum())
        for k, v in zip(range(3), (tp, fp, fn)): tot[oo][k] += v
for oo in (False, True):
    tp, fp, fn = tot[oo]
    print(f"{'WITH' if oo else 'WITHOUT'} stock on order: flagged correctly {tp}, wrongly {fp}, missed {fn}  "
          f"(precision {tp/max(tp+fp,1):.0%}, recall {tp/max(tp+fn,1):.0%})  [30 product-checks]")
r = dead_stock("2026-09-01", True); print(r.to_string(index=False))
