"""Stage 2+3: simulate 24 months of purchases, receipts, stock and sales for Electro Oasis.
Reads  : data/3_products.csv, 4_vendor_lines.csv, 5_sim_*.csv, demand_daily.csv
Writes : data/out_*.csv   (seed 42 -> identical output every run)
"""
import math
import numpy as np, pandas as pd

rng = np.random.default_rng(42)
D = "data/"
prod = pd.read_csv(D+"3_products.csv")
vl = pd.read_csv(D+"4_vendor_lines.csv")
dem = pd.read_csv(D+"5_sim_demand_by_product.csv")
sb = pd.read_csv(D+"5_sim_supplier_behaviour_GROUND_TRUTH.csv").set_index("vendor")
si = pd.read_csv(D+"5_sim_seasonality_by_family.csv").set_index("family")
demand = pd.read_csv(D+"demand_daily.csv", parse_dates=["date"])

name2code = dict(zip(prod["Name"], prod["Internal Reference"]))
price = dict(zip(prod["Internal Reference"], prod["Sales Price"]))
fam = dict(zip(dem["code"], dem["family"]))
avg_m = dict(zip(dem["code"], dem["avg_monthly_units"]))
vl["code"] = vl["Product Template"].map(name2code)
vendors_of = {c: g[["Vendor","Quantity","Unit Price","Delivery Lead Time"]].values.tolist() for c, g in vl.groupby("code")}

EXTRA = {  # vendor -> months (order placement) with extra delay
 "Tunis Clim Négoce":[4,5,6], "Global Cool Imports":[1,2],
 "Euro Home Supply":[7,8], "Gaz & Chaleur SARL":[10,11]}
MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]

days = [d for d in pd.date_range("2024-12-01","2026-11-30") if d.dayofweek != 6]
dem_lookup = demand.set_index(["date","code"])["demand_units"].to_dict()
codes = list(prod["Internal Reference"])

stock = {c: max(2, math.ceil(avg_m[c]*si.loc[fam[c], "Dec"]*1.5)) for c in codes}
opening = dict(stock)
sold_hist = {c: [] for c in codes}
pending = []          # (receipt_date, po_id, code, qty)
po_rows, so_rows, daily = [], [], []
po_n = so_n = 0
customers = [f"Client {i:04d}" for i in range(1, 151)]

def lateness(vendor, order_date):
    b = sb.loc[vendor]
    if rng.random() < b.prob_major_delay_14d_plus:
        late = 14 + rng.exponential(7)
    else:
        late = rng.normal(b.mean_lateness_days, b.sd_lateness_days)
    if order_date.month in EXTRA.get(vendor, []):
        late += b.extra_delay_days
    return int(round(max(-2, late)))

def next_open(d):
    return d + pd.Timedelta(days=1) if d.dayofweek == 6 else d

for i, day in enumerate(days):
    # 1) receipts
    arrived = [p for p in pending if p[0] <= day]
    pending = [p for p in pending if p[0] > day]
    for _, po_id, c, q in arrived:
        stock[c] += q
    # 2) sales limited by stock
    lines = []
    for c in codes:
        dmd = dem_lookup.get((day, c), 0)
        s = min(dmd, stock[c])
        stock[c] -= s
        sold_hist[c].append(s)
        daily.append((day, c, dmd, s, dmd - s, stock[c]))
        if s > 0: lines.append((c, int(s)))
    rng.shuffle(lines)
    k = 0
    while k < len(lines):
        n = int(rng.integers(1, 3)); chunk = lines[k:k+n]; k += n
        so_n += 1
        for c, q in chunk:
            so_rows.append((f"S{so_n:05d}", day.date(), customers[int(rng.integers(0,150))], c, q, price[c]))
    # 3) owner's ordering habit (looks at trailing sales, ignores seasons and supplier lateness)
    placed = {}
    for c in codes:
        hist = sold_hist[c][-56:]
        avg = (sum(hist)/len(hist)) if i >= 28 else avg_m[c]/26
        on_order = sum(p[3] for p in pending if p[2] == c)
        pos = stock[c] + on_order
        if avg <= 0.01 or pos > 24*avg:
            continue
        qty = max(1, math.ceil(48*avg - pos))
        ok = [v for v in vendors_of[c] if v[1] <= qty] or [min(vendors_of[c], key=lambda v: v[1])]
        vend, moq, uprice, lead = min(ok, key=lambda v: v[2])
        placed.setdefault(vend, []).append((c, qty, uprice, lead))
    # seasonal pre-orders by the owner (fixed habit, same every year)
    first_of_month = (i == 0) or (days[i-1].month != day.month)
    if first_of_month and day.month == 2:      # pre-season import of air conditioners
        for c in codes:
            if fam[c] in ("AC_FROID", "AC_REVERSIBLE"):
                v = [x for x in vendors_of[c] if x[0] == "Global Cool Imports"][0]
                placed.setdefault("Global Cool Imports", []).append((c, max(20, math.ceil(avg_m[c]*4)), v[2], v[3]))
    if first_of_month and day.month == 7:      # summer restock of large appliances
        for c in codes:
            if fam[c] in ("FROID_MENAGER", "LAVE_LINGE"):
                v = [x for x in vendors_of[c] if x[0] == "Euro Home Supply"]
                if v:
                    placed.setdefault("Euro Home Supply", []).append((c, max(10, math.ceil(avg_m[c]*3)), v[0][2], v[0][3]))
    for vend, items in placed.items():
        po_n += 1
        late = lateness(vend, day)             # one delay per PO
        for c, qty, uprice, lead in items:
            promised = day + pd.Timedelta(days=int(lead))
            actual = next_open(max(promised + pd.Timedelta(days=late), day + pd.Timedelta(days=1)))
            po_rows.append((f"P{po_n:04d}", vend, day.date(), promised.date(), actual.date(), c, qty, uprice))
            pending.append((actual, f"P{po_n:04d}", c, qty))

pos_df = pd.DataFrame(po_rows, columns=["po_ref","vendor","order_date","promised_date","receipt_date","code","qty","unit_price"])
# receipts after the simulation end are not received yet -> keep but mark
end = pd.Timestamp("2026-11-30")
pos_df["received"] = pd.to_datetime(pos_df.receipt_date) <= end
pos_df["lateness_days"] = (pd.to_datetime(pos_df.receipt_date) - pd.to_datetime(pos_df.promised_date)).dt.days
so_df = pd.DataFrame(so_rows, columns=["so_ref","date","customer","code","qty","unit_price"])
dl = pd.DataFrame(daily, columns=["date","code","demand","sold","lost","stock_end"])
pos_df.to_csv(D+"out_purchase_orders.csv", index=False, encoding="utf-8-sig")
so_df.to_csv(D+"out_sales_orders.csv", index=False, encoding="utf-8-sig")
dl.to_csv(D+"out_daily_stock_and_sales.csv", index=False, encoding="utf-8-sig")
pd.DataFrame({"code":list(opening), "opening_qty":list(opening.values())}).to_csv(D+"out_opening_stock.csv", index=False)
pd.DataFrame({"code":list(stock), "expected_on_hand_end":list(stock.values())}).to_csv(D+"out_expected_end_stock.csv", index=False)
print("POs:", pos_df.po_ref.nunique(), "PO lines:", len(pos_df), "(not yet received at end:", int((~pos_df.received).sum()), ")")
print("SOs:", so_df.so_ref.nunique(), "SO lines:", len(so_df))
