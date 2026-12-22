"""Rule-based alert logic + day-by-day replay on the simulated history (no ML).
Every alert at day t uses only data known at day t.
Usage: python replay_alerts.py
"""
import numpy as np, pandas as pd

D = "data/"
dl = pd.read_csv(D+"out_daily_stock_and_sales.csv", parse_dates=["date"])
po = pd.read_csv(D+"out_purchase_orders.csv", parse_dates=["order_date","promised_date","receipt_date"])
dem = pd.read_csv(D+"5_sim_demand_by_product.csv")
codes = list(dem["code"]); fam = dict(zip(dem["code"], dem["family"]))
days = sorted(dl["date"].unique()); days = pd.DatetimeIndex(days)
didx = {d: i for i, d in enumerate(days)}
piv = lambda col: dl.pivot(index="date", columns="code", values=col).reindex(days)
SOLD, STOCK, LOST = piv("sold"), piv("stock_end"), piv("lost")

# PO-level table (one delay per PO)
pol = po.groupby("po_ref").agg(vendor=("vendor","first"), order_date=("order_date","first"),
        promised=("promised_date","first"), receipt=("receipt_date","first")).reset_index()
pol["late"] = (pol.receipt - pol.promised).dt.days

DEFAULT_LATE = 3        # days added to the promised date when a vendor has < MIN_HIST deliveries
MIN_HIST = 5

def p80_late(vendor, t):
    h = pol[(pol.vendor == vendor) & (pol.receipt <= t)]
    if len(h) < MIN_HIST: return DEFAULT_LATE
    return max(0, int(np.ceil(np.percentile(h.late, 80))))

def next_open(d):
    while d not in didx and d < days[-1] + pd.Timedelta(days=30):
        d += pd.Timedelta(days=1)
    return d

def expected_daily(c, i):
    """Expected sales per open day over the next 3 weeks: same weeks last year x recent trend."""
    t = days[i]
    ly_i = days.searchsorted(t - pd.Timedelta(days=364))
    if ly_i < 30 or i < 28: return None
    win = SOLD[c].iloc[ly_i+1: ly_i+19]
    cur = SOLD[c].iloc[i-27: i+1].sum(); ly = SOLD[c].iloc[ly_i-27: ly_i+1].sum()
    trend = float(np.clip((cur+1)/(ly+1), 0.5, 2.0))
    e = win.mean()*trend
    if e == 0: e = SOLD[c].iloc[i-27: i+1].mean()
    return e

def projection(c, i, e, H):
    """Return (run_out_date or None, late_order_flag) for product c at day index i."""
    t = days[i]
    arrivals = {}
    for r in po[(po.code == c) & (po.order_date <= t) & (po.receipt_date > t)].itertuples():
        v = r.vendor
        exp_arr = r.promised_date + pd.Timedelta(days=p80_late(v, t))
        exp_arr = next_open(max(exp_arr, t + pd.Timedelta(days=1)))
        arrivals[exp_arr] = arrivals.get(exp_arr, 0) + r.qty
    s = STOCK[c].iloc[i]; run_out = None
    for k in range(1, 25):
        if i+k >= len(days): break
        d = days[i+k]
        s += arrivals.get(d, 0) - e
        if s <= 0 and run_out is None:
            run_out = d
    return run_out

def replay(H, start="2026-01-15"):
    i0 = days.searchsorted(pd.Timestamp(start))
    warn = {c: [] for c in codes}
    for i in range(i0, len(days)-1):
        for c in codes:
            e = expected_daily(c, i)
            if e is None or e * H < 1:       # not in season / too little demand: stay quiet
                continue
            ro = projection(c, i, e, H)
            if ro is not None and (ro - days[i]).days <= H:
                warn[c].append(days[i])
    return warn, i0

def episodes(dates, gap):
    out = []
    for d in dates:
        if out and (d - out[-1][1]).days <= gap: out[-1][1] = d
        else: out.append([d, d])
    return out

def evaluate(H):
    warn, i0 = replay(H)
    start, end = days[i0], days[-1]
    caught = total = 0; leads = []; false_a = tot_a = 0
    for c in codes:
        lost_days = [d for d in days[i0:] if LOST[c].loc[d] > 0]
        so = episodes(lost_days, 3)
        wd = warn[c]; we = episodes(wd, 7)
        for s, _ in so:
            total += 1
            w = [d for d in wd if s - pd.Timedelta(days=21) <= d <= s - pd.Timedelta(days=3)]
            if w: caught += 1; leads.append((s - min(w)).days)
        for s, _ in we:
            tot_a += 1
            if not any(s <= a <= s + pd.Timedelta(days=21) for a, _ in so): false_a += 1
    weeks = (end - start).days / 7
    return dict(H=H, stockout_episodes=total, caught_3d_ahead=caught, caught_pct=round(100*caught/max(total,1)),
                median_lead_days=int(np.median(leads)) if leads else 0,
                alerts_per_week=round(tot_a/weeks, 1), false_per_week=round(false_a/weeks, 1),
                false_pct=round(100*false_a/max(tot_a,1)))

if __name__ == "__main__":
    res = [evaluate(H) for H in (7, 14, 21)]
    out = pd.DataFrame(res); print(out.to_string(index=False)); out.to_csv(D+"out_replay_summary.csv", index=False)
