"""The five alerts (pure Python).

Follows the reference scripts in n2/electro_oasis_history:
  1 stock-out .............. replay_alerts.projection / replay
  2 order-by date .......... fix_alerts_2_and_4.lateness_estimate + description
  3 dead stock ............. fix_alerts_2_and_4.dead_stock (counts stock on order)
  4 supplier reliability ... replay_other_alerts (alert 5 there)
  5 data quality ........... no script (described in the specification)
"""
import math
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Dict, List

from .calendar import OpenCalendar, stock_cover
from .data import AlertResult

PROJECTION_OPEN_DAYS = 24      # replay_alerts.projection: range(1, 25)
ONE_DAY = timedelta(days=1)


@dataclass
class Inputs:
    products: list                                   # [Product] (storable products)
    deliveries: list                                 # [Delivery] for all suppliers
    partners: Dict[int, str] = field(default_factory=dict)
    all_open_lines: list = field(default_factory=list)       # [OpenLine] any product (data quality)
    all_supplier_lines: list = field(default_factory=list)   # [(SupplierLine, product label)]


@dataclass
class ProductInfo:
    product_id: int
    method: str = None             # None = missing estimate
    rate: float = 0.0              # expected units on the next open day
    cover: float = None            # stock cover in open days (None = nothing expected to sell)
    on_order: float = 0.0


@dataclass
class RunOutput:
    alerts: List[AlertResult]
    products: Dict[int, ProductInfo]


# ---------------------------------------------------------------------------
def run_alerts(inputs, params, sales_model, arrival_model):
    cal = OpenCalendar(params.closed_weekdays)
    t = params.as_of
    alerts, infos = [], {}
    for p in inputs.products:
        fc = sales_model.forecast(p, cal, t)
        nxt = cal.next_open(t + ONE_DAY)
        rate = fc.rate(nxt) if fc else 0.0
        infos[p.id] = ProductInfo(p.id, fc.method if fc else None, rate,
                                  stock_cover(p.stock, rate) if fc else None, p.on_order)
        if fc is None:
            continue     # no estimate and no history: no sales-based alert, never guess
        for fn in (stockout_alert, orderby_alert, dead_stock_alert):
            a = fn(p, fc, params, cal, arrival_model)
            if a:
                alerts.append(a)
    alerts += supplier_drop_alerts(inputs, params, arrival_model)
    alerts += data_quality_alerts(inputs, params)
    return RunOutput(alerts, infos)


# ---- helpers -----------------------------------------------------------------
def model_versions(fc, delays, arrival_model):
    """ML model versions used for an alert ('' parts are rules): e.g. 'sales-2 + delay-2'."""
    out = []
    if fc is not None and fc.method == "ml":
        out.append(getattr(fc, "version", "ml"))
    if any(d is not None and d.source == "ml" for d in delays):
        out.append(getattr(arrival_model, "version", "ml"))
    return " + ".join(out) or None



def expected_arrivals(p, t, cal, arrival_model):
    """{date: qty} and details of open lines, as known at ``t``."""
    arrivals, details = {}, []
    for line in p.open_lines:
        info = arrival_model.arrival(line, t, cal)
        arrivals[info.date] = arrivals.get(info.date, 0.0) + line.qty
        details.append((line, info))
    details.sort(key=lambda x: (x[1].date, x[0].po_name))
    return arrivals, details


def project(stock, fc, arrivals, days):
    """Day-by-day stock: stock + arrivals - expected sales. Returns [(day, stock_end)]."""
    s, out = stock, []
    for d in days:
        s += arrivals.get(d, 0.0) - fc.rate(d)
        out.append((d, s))
    return out


def new_order_options(p, fc, params, cal, arrival_model, deadline=None):
    """For each supplier line: lead, delay, expected arrival if ordered today, quantity needed.

    Quantity = expected sales from the as-of date until arrival + N open days
    (order quantity coverage), minus stock, minus on order; rounded up and at
    least the supplier's minimum quantity. Supplier choice: cheapest whose
    minimum quantity is not above the need and that arrives by ``deadline``;
    else the fastest.
    """
    t = params.as_of
    opts = []
    for sl in p.suppliers:
        d = arrival_model.order_by_delay(sl.partner_id, sl.delay, t)
        arrive = cal.next_open(t + timedelta(days=sl.delay + d.days))
        days = cal.between(t + ONE_DAY, arrive - ONE_DAY) + cal.forward(arrive, params.order_cover_open_days)
        need = fc.total(days) - p.stock - p.on_order
        need_units = max(0, math.ceil(need - 1e-9))
        opts.append(dict(line=sl, delay=d, arrive=arrive, need=need_units,
                         qty=max(need_units, math.ceil(sl.min_qty)) if need_units else 0))
    if not opts:
        return None, opts
    ok = [o for o in opts if o["line"].min_qty <= max(o["need"], 1)
          and (deadline is None or o["arrive"] <= deadline)]
    if ok:
        best = min(ok, key=lambda o: (o["line"].price, o["arrive"], o["line"].sequence))
    else:
        best = min(opts, key=lambda o: (o["arrive"], o["line"].price))
    return best, opts


# ---- 1. stock running out ----------------------------------------------------
def stockout_alert(p, fc, params, cal, arrival_model):
    t, H = params.as_of, params.horizon_days
    days = cal.forward(t + ONE_DAY, PROJECTION_OPEN_DAYS)
    mean_rate = sum(fc.rate(d) for d in days) / len(days)
    if mean_rate * H < 1:          # too little demand over the horizon: stay quiet
        return None
    arrivals, details = expected_arrivals(p, t, cal, arrival_model)
    path = project(p.stock, fc, arrivals, days)
    run_out = next((d for d, s in path if s <= 0), None)
    if run_out is None or (run_out - t).days > H:
        return None

    # units short from the run-out until the next expected arrival (or the end of the horizon)
    later = sorted(d for d in arrivals if d > run_out)
    until = later[0] - ONE_DAY if later else max(t + timedelta(days=H), run_out)
    ext = cal.between(t + ONE_DAY, until)
    end_stock = project(p.stock, fc, arrivals, ext)[-1][1] if ext else p.stock
    short = max(0.0, -end_stock)
    best, _ = new_order_options(p, fc, params, cal, arrival_model, deadline=run_out)
    order_by = None
    if best:
        order_by = run_out - timedelta(days=best["line"].delay + best["delay"].days)
    nxt = next(((l, i) for l, i in details if i.date > t), None)
    low = any(i.delay.low_confidence for _, i in details)
    return AlertResult(
        key="stockout:%s" % p.id, type="stockout",
        severity="high" if (run_out - t).days <= max(1, H // 2) or p.stock <= 0 else "medium",
        product_id=p.id, po_id=nxt[0].po_id if nxt else None,
        partner_id=nxt[0].partner_id if nxt else None,
        method=fc.method, score=round(short * p.price, 2), low_confidence=low,
        date_run_out=run_out, date_order_by=order_by,
        suggested_partner_id=best["line"].partner_id if best else None,
        suggested_qty=best["qty"] if best else None,
        model_version=model_versions(fc, [i.delay for _l, i in details] + ([best["delay"]] if best else []),
                                     arrival_model),
        data=dict(stock=p.stock, rate=fc.rate(days[0]), days_left=(run_out - t).days,
                  run_out=run_out, short=short, price=p.price, trend=fc.trend,
                  next_po=nxt[0].po_name if nxt else None,
                  next_partner=nxt[0].partner_name if nxt else None,
                  next_date=nxt[1].date if nxt else None,
                  next_promised=nxt[0].promised if nxt else None,
                  next_delay=nxt[1].delay.days if nxt else None,
                  next_low=nxt[1].delay.low_confidence if nxt else False,
                  until=until, has_later=bool(later),
                  suggested_qty=best["qty"] if best else None),
    )


# ---- 2. order-by date (seasonal products) -----------------------------------
def order_by_dates(p, season_start, params, arrival_model):
    """[(supplier line, DelayInfo, order-by date)] for each supplier of the product."""
    out = []
    for sl in p.suppliers:
        d = arrival_model.order_by_delay(sl.partner_id, sl.delay, params.as_of)
        out.append((sl, d, season_start - timedelta(days=sl.delay + d.days)))
    return out


def orderby_alert(p, fc, params, cal, arrival_model):
    t = params.as_of
    if p.season is None or p.season.contains(t) or not p.suppliers:
        return None
    start = p.season.next_start(t)
    need = fc.total(cal.forward(start, params.order_cover_open_days))
    avail = p.stock + p.on_order
    if avail >= need:
        return None
    short = need - avail
    cands = order_by_dates(p, start, params, arrival_model)
    eligible = [c for c in cands if c[0].min_qty <= math.ceil(short)] or cands
    feasible = [c for c in eligible if c[2] >= t]
    if feasible:
        chosen = min(feasible, key=lambda c: (c[0].price, -c[2].toordinal(), c[0].sequence))
    else:
        chosen = max(eligible, key=lambda c: (c[2], -c[0].price))
    sl, delay, ob = chosen
    if (ob - t).days > params.orderby_window_days:
        return None
    # draft order proposal: same rule as for stock-outs, the goods must arrive before the season starts
    best, _opts = new_order_options(p, fc, params, cal, arrival_model, deadline=start)
    return AlertResult(
        key="orderby:%s:%s" % (p.id, start.isoformat()), type="orderby",
        severity="high" if ob < t else "medium",
        product_id=p.id, partner_id=sl.partner_id,
        suggested_partner_id=best["line"].partner_id if best else sl.partner_id,
        suggested_qty=best["qty"] if best else None,
        model_version=model_versions(fc, [delay] + ([best["delay"]] if best else []), arrival_model),
        method=fc.method, score=round(short * p.price, 2), low_confidence=delay.low_confidence,
        date_order_by=ob,
        data=dict(season_start=start, need=need, stock=p.stock, on_order=p.on_order, short=short,
                  partner=sl.partner_name, lead=sl.delay, delay=delay.days, delay_source=delay.source,
                  deliveries=delay.deliveries, order_by=ob, passed=ob < t,
                  cover_days=params.order_cover_open_days,
                  others=[(c[0].partner_name, c[2]) for c in cands if c is not chosen]),
    )


# ---- 3. dead stock -----------------------------------------------------------
def dead_stock_alert(p, fc, params, cal, arrival_model):
    t = params.as_of
    if p.season is not None and not p.season.contains(t):
        return None       # seasonal products are only judged during their season
    n = cal.open_days_for_period(params.dead_period_days)
    exp = fc.total(cal.forward(t, n))
    avail = p.stock + p.on_order
    if not avail > params.dead_factor * max(exp, 1):
        return None
    excess = avail - exp
    return AlertResult(
        key="dead:%s" % p.id, type="dead_stock", severity="medium",
        product_id=p.id, method=fc.method, score=round(excess * p.cost, 2),
        model_version=model_versions(fc, [], arrival_model),
        data=dict(stock=p.stock, on_order=p.on_order, expected=exp, period=params.dead_period_days,
                  factor=params.dead_factor, excess=excess, cost=p.cost),
    )


# ---- 4. supplier reliability drop -------------------------------------------
def supplier_drop_state(history, params):
    """(fired, recent share, earlier share) for deliveries sorted by receipt, evaluated at the last one."""
    k = len(history) - 1
    w = params.drop_window
    if k < params.min_deliveries + w:
        return False, None, None
    late = [d.delay > params.late_threshold_days for d in history]
    recent = sum(late[k - w:k]) / w
    earlier = sum(late[:k - w]) / (k - w)
    return recent >= earlier + params.drop_points / 100, recent, earlier


def supplier_drop_alerts(inputs, params, arrival_model):
    out = []
    for partner_id in sorted({d.partner_id for d in inputs.deliveries}):
        h = arrival_model.history(partner_id, params.as_of)
        fired, recent, earlier = supplier_drop_state(h, params)
        if not fired:
            continue
        out.append(AlertResult(
            key="supplier_drop:%s" % partner_id, type="supplier_drop", severity="medium",
            partner_id=partner_id, score=round((recent - earlier) * 100, 1),
            data=dict(partner=inputs.partners.get(partner_id, ""), recent=recent, earlier=earlier,
                      window=params.drop_window, threshold=params.late_threshold_days,
                      deliveries=len(h), last_receipt=h[-1].receipt),
        ))
    return out


# ---- 5. data quality ---------------------------------------------------------
def data_quality_alerts(inputs, params):
    t = params.as_of
    out = []
    for p in inputs.products:
        if p.stock < 0:
            out.append(AlertResult(key="dq_negative:%s" % p.id, type="data_quality", severity="medium",
                                   product_id=p.id, data=dict(kind="negative_stock", stock=p.stock)))
    overdue = {}
    for l in inputs.all_open_lines:
        if l.promised < t:
            overdue.setdefault(l.po_id, []).append(l)
    for po_id, lines in sorted(overdue.items()):
        l0 = min(lines, key=lambda l: l.promised)
        out.append(AlertResult(key="dq_overdue:%s" % po_id, type="data_quality", severity="low",
                               po_id=po_id, partner_id=l0.partner_id,
                               data=dict(kind="overdue_order", po=l0.po_name, partner=l0.partner_name,
                                         promised=l0.promised, days=(t - l0.promised).days,
                                         qty=sum(l.qty for l in lines))))
    for sl, label in inputs.all_supplier_lines:
        if sl.delay <= 0:
            out.append(AlertResult(key="dq_nolead:%s" % sl.id, type="data_quality", severity="low",
                                   partner_id=sl.partner_id, supplierinfo_id=sl.id,
                                   data=dict(kind="no_lead_time", partner=sl.partner_name, product=label)))
    return out
