"""Alerts 2, 4, 5 + diagnosis of missed stockouts (H=14). Uses replay_alerts.py functions."""
import numpy as np, pandas as pd
from replay_alerts import *

H = 14
warn, i0 = replay(H)

# ---- diagnosis: why were some stockout episodes not warned about? ----
miss = []
for c in codes:
    lost_days = [d for d in days[i0:] if LOST[c].loc[d] > 0]
    wd = warn[c]
    for s, e_ in episodes(lost_days, 3):
        w = [d for d in wd if s - pd.Timedelta(days=21) <= d <= s - pd.Timedelta(days=3)]
        if not w:
            i = didx[s]; ex = expected_daily(c, max(i-3, i0))
            lost_units = float(LOST[c].loc[s:e_].sum())
            miss.append((c, fam[c], s.date(), round(float(ex or 0)*H,1), lost_units))
m = pd.DataFrame(miss, columns=["code","family","start","expected_units_in_14d","lost_units"])
print("== missed stockout episodes ==", len(m)); print(m.to_string(index=False))

# ---- alert 2: order-by date for the 2026 AC season (season starts 1 May) ----
t = pd.Timestamp("2026-01-15"); season = pd.Timestamp("2026-05-01")
print("\n== alert 2: order-by date for 1 May 2026 (known on 15 Jan 2026) ==")
for v, lead in (("Global Cool Imports", 50), ("Tunis Clim Négoce", 10)):
    p = p80_late(v, t); ob = season - pd.Timedelta(days=lead + p)
    print(f"{v}: lead {lead} d + p80 lateness {p} d -> order by {ob.date()}")
actual = po[(po.vendor == "Global Cool Imports") & (po.order_date.dt.year == 2026) & (po.order_date.dt.month == 2)]
print("owner actually ordered:", actual.order_date.iloc[0].date(), "| arrived:", actual.receipt_date.iloc[0].date())

# ---- alert 4: dead-stock risk on 1 Sep 2026 (AC + fans) ----
t = pd.Timestamp("2026-09-01"); i = days.searchsorted(t)
rows = []
for c in codes:
    if fam[c] not in ("AC_FROID", "AC_REVERSIBLE", "VENTILATION"): continue
    ly_i = days.searchsorted(t - pd.Timedelta(days=364))
    exp60 = SOLD[c].iloc[ly_i: ly_i + 52].sum()
    cur = SOLD[c].iloc[i-27:i+1].sum(); ly = SOLD[c].iloc[ly_i-27:ly_i+1].sum()
    trend = float(np.clip((cur+1)/(ly+1), .5, 2)); exp60 *= trend
    stock = STOCK[c].iloc[i]; end = STOCK[c].iloc[-1]
    flag = stock > 1.5*max(exp60, 1)
    rows.append((c, int(stock), round(exp60,1), flag, int(end), round(end/max(stock,1), 2)))
r = pd.DataFrame(rows, columns=["code","stock_1sep","expected_sales_next_60d","flagged","stock_30nov","share_left"])
print("\n== alert 4: dead stock on 1 Sep 2026 =="); print(r.to_string(index=False))
f = r[r.flagged]
print("flagged:", len(f), "| of those, still >=50% unsold on 30 Nov:", int((f.share_left >= .5).sum()))

# ---- alert 5: supplier reliability drop (late = >3 days after promised) ----
print("\n== alert 5: supplier reliability drop ==")
pol["is_late"] = pol.late > 3
for v in ("Tunis Clim Négoce", "Sahel Électro Distribution", "Gaz & Chaleur SARL"):
    g = pol[(pol.vendor == v) & (pol.receipt <= days[-1])].sort_values("receipt").reset_index(drop=True)
    fired = []
    for k in range(MIN_HIST + 10, len(g)):
        recent = g.is_late.iloc[k-10:k].mean(); longrun = g.is_late.iloc[:k-10].mean()
        if recent >= longrun + 0.25: fired.append(g.receipt.iloc[k])
    ep = episodes(pd.DatetimeIndex(fired), 30) if fired else []
    print(v, "| deliveries:", len(g), "| alert episodes:", [(a.date().isoformat(), b.date().isoformat()) for a, b in ep])
