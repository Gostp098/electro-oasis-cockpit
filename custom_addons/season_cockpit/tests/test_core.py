"""Tests of the plain-Python calculation, with small hand-made data."""
from datetime import date, timedelta

from odoo.tests import BaseCase, tagged

from ..core.alerts import Inputs, run_alerts, supplier_drop_state
from ..core.arrival import RuleArrival
from ..core.calendar import OpenCalendar
from ..core.data import Delivery, OpenLine, Params, Product, Season, SupplierLine
from ..core.sales import RuleSales
from ..core.stats import percentile_linear

AS_OF = date(2026, 6, 15)        # a Monday
CAL = OpenCalendar((6,))


def product(**kw):
    vals = dict(id=1, code="P", name="Product", price=100.0, cost=80.0, stock=0.0)
    vals.update(kw)
    return Product(**vals)


def run(products, deliveries=(), **params):
    p = Params(as_of=AS_OF, **params)
    inputs = Inputs(list(products), list(deliveries), {9: "Supplier"})
    return run_alerts(inputs, p, RuleSales(), RuleArrival(list(deliveries), p))


def deliveries(n, delay, partner=9, end=AS_OF):
    out = []
    for i in range(n):
        promised = end - timedelta(days=10 * (n - i) + 5)
        out.append(Delivery(i, "PO%03d" % i, partner, promised, promised + timedelta(days=delay)))
    return out


@tagged("post_install", "-at_install", "season_cockpit")
class TestCore(BaseCase):

    def test_new_shop_estimates_only(self):
        """No history at all: the starter estimate drives the alerts."""
        p = product(stock=5.0, est_season=60.0)       # all-year product, 60 units a month
        out = run([p])
        info = out.products[1]
        self.assertEqual(info.method, "rule_starter")
        self.assertAlmostEqual(info.rate, 60.0 / CAL.open_days_in_month(2026, 6))
        so = [a for a in out.alerts if a.type == "stockout"]
        self.assertEqual(len(so), 1)
        self.assertEqual(so[0].method, "rule_starter")
        self.assertEqual(so[0].date_run_out, date(2026, 6, 18))     # 5 units at 60/26 = 2.3 a day
        self.assertGreater(so[0].score, 0)

    def test_seasonal_estimate_uses_month(self):
        p = product(est_season=52.0, est_off=0.0, season=Season(5, 9))
        f = RuleSales().forecast(p, CAL, AS_OF)
        self.assertAlmostEqual(f.rate(date(2026, 6, 16)), 52.0 / CAL.open_days_in_month(2026, 6))
        self.assertEqual(f.rate(date(2026, 10, 1)), 0.0)

    def test_no_estimate_no_history(self):
        """Never guess: no sales-based alert, method is empty (missing estimate)."""
        p = product(stock=0.0)
        out = run([p])
        self.assertIsNone(out.products[1].method)
        self.assertFalse([a for a in out.alerts if a.product_id == 1])

    def test_28_day_correction(self):
        start = AS_OF - timedelta(days=60)
        days = CAL.between(start, AS_OF)
        sales = {d: 2.0 for d in days[-28:]}            # 56 sold in the last 28 open days
        p = product(est_season=26.0, history_start=start, sales=sales)
        f = RuleSales().forecast(p, CAL, AS_OF)
        self.assertEqual(f.method, "rule_starter")
        self.assertTrue(f.corrected)
        expected = (56 + 1) / (f.estimated_28 + 1)
        self.assertAlmostEqual(f.trend, min(2.0, expected))
        # less than 28 open days of sales: no correction yet
        p2 = product(est_season=26.0, history_start=AS_OF - timedelta(days=20), sales={})
        f2 = RuleSales().forecast(p2, CAL, AS_OF)
        self.assertFalse(f2.corrected)
        self.assertEqual(f2.trend, 1.0)
        # far fewer sales than estimated: limited to 0.5
        p3 = product(est_season=260.0, history_start=start, sales={})
        self.assertEqual(RuleSales().forecast(p3, CAL, AS_OF).trend, 0.5)

    def test_history_method_after_13_months(self):
        start = AS_OF - timedelta(days=420)
        sales = {d: 1.0 for d in CAL.between(start, AS_OF)}
        p = product(history_start=start, sales=sales, est_season=500.0)
        f = RuleSales().forecast(p, CAL, AS_OF)
        self.assertEqual(f.method, "rule_history")
        self.assertAlmostEqual(f.rate(AS_OF), 1.0)

    def test_thin_supplier_history(self):
        p = Params(as_of=AS_OF)
        arr = RuleArrival(deliveries(3, delay=12), p)
        d = arr.usual_delay(9, AS_OF)
        self.assertTrue(d.low_confidence)
        self.assertEqual(d.days, 3)                       # default delay for open orders
        ob = arr.order_by_delay(9, 50, AS_OF)
        self.assertTrue(ob.low_confidence)
        self.assertEqual(ob.days, 13)                     # 25 % of 50 days, rounded up
        arr5 = RuleArrival(deliveries(5, delay=12), p)
        self.assertEqual(arr5.usual_delay(9, AS_OF).days, 12)
        self.assertFalse(arr5.usual_delay(9, AS_OF).low_confidence)

    def test_stockout_with_late_open_order(self):
        """A late open order is used at promised date + usual delay and named in the alert."""
        line = OpenLine(1, 7, "P00007", 9, "Supplier", 1, 50.0, AS_OF + timedelta(days=2), AS_OF - timedelta(days=5))
        p = product(stock=4.0, est_season=52.0,
                    suppliers=[SupplierLine(1, 9, "Supplier", 7, 1.0, 80.0)], open_lines=[line])
        out = run([p], deliveries(6, delay=8))
        so = [a for a in out.alerts if a.type == "stockout"]
        self.assertEqual(len(so), 1)
        self.assertEqual(so[0].data["next_po"], "P00007")
        self.assertEqual(so[0].data["next_date"], CAL.next_open(AS_OF + timedelta(days=10)))
        self.assertEqual(so[0].data["next_delay"], 8)
        self.assertFalse(so[0].low_confidence)

    def test_quiet_when_little_demand(self):
        p = product(stock=0.0, est_season=1.0)            # ~0.04 a day: < 1 unit over 14 days
        self.assertFalse([a for a in run([p]).alerts if a.type == "stockout"])

    def test_dead_stock_counts_on_order(self):
        line = OpenLine(1, 7, "P7", 9, "S", 1, 30.0, AS_OF + timedelta(days=3), AS_OF)
        p = product(stock=10.0, est_season=13.0)          # ~26 sold in 60 days
        self.assertFalse([a for a in run([p]).alerts if a.type == "dead_stock"])
        p.open_lines = [line]                             # 40 available > 1.5 x 26
        self.assertTrue([a for a in run([p]).alerts if a.type == "dead_stock"])

    def test_orderby_date(self):
        sup = [SupplierLine(1, 9, "Far", 50, 1.0, 70.0), SupplierLine(2, 10, "Near", 10, 1.0, 90.0)]
        p = product(stock=0.0, est_season=26.0, season=Season(5, 9), suppliers=sup)
        params = Params(as_of=date(2026, 2, 22))
        arr = RuleArrival([], params)
        out = run_alerts(Inputs([p], []), params, RuleSales(), arr)
        ob = [a for a in out.alerts if a.type == "orderby"]
        self.assertEqual(len(ob), 1)
        # cheapest supplier still possible: 1 May - (50 + 13) days
        self.assertEqual(ob[0].date_order_by, date(2026, 2, 27))
        self.assertEqual(ob[0].partner_id, 9)
        self.assertTrue(ob[0].low_confidence)

    def test_supplier_drop(self):
        p = Params(as_of=AS_OF)
        hist = deliveries(20, delay=0)
        for d in hist[-10:-1]:
            d.receipt = d.promised + timedelta(days=6)    # 9 of the last 10 (before the newest) late
        fired, recent, earlier = supplier_drop_state(hist, p)
        self.assertTrue(fired)
        self.assertEqual(supplier_drop_state(hist[:14], p)[0], False)   # not enough deliveries

    def test_percentile_like_numpy(self):
        self.assertEqual(percentile_linear([9, 10, 13, 15, 16, 29], 80), 16.0)
        self.assertAlmostEqual(percentile_linear([1, 2, 3, 4], 80), 3.4)
