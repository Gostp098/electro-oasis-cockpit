"""Statistics page: calculations (pure) and the page through Odoo on its own small data.

The Odoo tests use their own category, products, customer and orders, inside a
transaction that is rolled back: nothing is left in the database.
"""
from datetime import date, datetime

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..core import shop_stats as S

AS_OF = date(2026, 6, 15)     # Monday


@tagged("post_install", "-at_install", "season_cockpit")
class TestShopStatsCore(TransactionCase):

    def test_period_bounds(self):
        self.assertEqual(S.period_bounds("month", AS_OF), (date(2026, 6, 1), AS_OF))
        self.assertEqual(S.period_bounds("3m", AS_OF), (date(2026, 3, 16), AS_OF))
        self.assertEqual(S.period_bounds("12m", AS_OF), (date(2025, 6, 16), AS_OF))
        # a custom period never ends after the as-of date
        self.assertEqual(S.period_bounds("custom", AS_OF, date(2026, 6, 1), date(2026, 7, 31)),
                         (date(2026, 6, 1), AS_OF))
        self.assertEqual(S.period_bounds("custom", AS_OF, date(2026, 8, 1), date(2026, 9, 1)), (AS_OF, AS_OF))
        self.assertEqual(S.shift_year(date(2028, 2, 29)), date(2027, 2, 28))
        self.assertEqual(S.add_months(date(2026, 5, 31), -3), date(2026, 2, 28))

    def _line(self, **kw):
        vals = dict(line_id=1, product_id=1, day=AS_OF, ordered=2, subtotal=200.0, returned=0, layer_cost=140.0,
                    unvalued_qty=0, delivered=2, std_cost=70.0)
        vals.update(kw)
        return S.SaleLine(**vals)

    def test_margin_estimated_and_missing_cost(self):
        ln = self._line()
        self.assertEqual((ln.sales, ln.cost, ln.estimated, ln.cost_missing), (200.0, 140.0, False, False))
        # not delivered by the as-of date: today's cost is used, the margin is "estimated"
        ln = self._line(layer_cost=0.0, delivered=0)
        self.assertEqual((ln.cost, ln.estimated), (140.0, True))
        # a return takes back the units and their sales
        ln = self._line(returned=1, layer_cost=70.0, delivered=1)
        self.assertEqual((ln.units, ln.sales, ln.cost), (1, 100.0, 70.0))
        # no cost anywhere: "cost missing", out of the margin
        ln = self._line(layer_cost=0.0, std_cost=0.0)
        self.assertTrue(ln.cost_missing)
        self.assertEqual(ln.loss, 0.0)
        # sold below cost: the loss is counted on its own
        self.assertEqual(self._line(layer_cost=260.0).loss, 60.0)

    def test_rankings(self):
        lines = [self._line(line_id=1, product_id=1, subtotal=200.0, layer_cost=140.0),     # margin 60
                 self._line(line_id=2, product_id=2, subtotal=900.0, layer_cost=0.0, std_cost=0.0),  # cost missing
                 self._line(line_id=3, product_id=3, subtotal=300.0, layer_cost=150.0)]     # margin 150
        totals = S.by_product(lines)
        self.assertEqual([t.product_id for t in S.heroes(totals, "margin")], [3, 1])
        self.assertEqual([t.product_id for t in S.heroes(totals, "sales")], [2, 3, 1])
        self.assertEqual([t.product_id for t in S.lowest_margins(totals)], [1, 3])
        self.assertEqual(S.below_cost(totals), [])
        summ = S.summary(lines)
        self.assertEqual((summ["sales"], summ["margin"], summ["cost_missing"]), (1400.0, 210.0, 1))

    def test_lateness_level(self):
        self.assertEqual(S.lateness_level(86.0, False), "often")
        self.assertEqual(S.lateness_level(50.0, False), "often")
        self.assertEqual(S.lateness_level(20.0, False), "sometimes")
        self.assertEqual(S.lateness_level(5.7, False), "reliable")
        self.assertEqual(S.lateness_level(100.0, True), "uncertain")

    def test_missed_sales(self):
        start, end = date(2026, 1, 1), date(2026, 3, 31)
        is_open = lambda d: True
        # 1 unit a day while in stock; stock runs out on 1 March (31 days without stock)
        sales = {}
        moves = {}
        d = start
        while d < date(2026, 3, 1):
            sales[d] = 1.0
            moves[d] = -1.0
            d = d.fromordinal(d.toordinal() + 1)
        m = S.missed_sales(7, start, end, 59.0, moves, sales, is_open, 10.0)
        self.assertEqual((m.out_days, m.in_days), (31, 59))
        self.assertAlmostEqual(m.units, 31.0)
        self.assertAlmostEqual(m.amount, 310.0)
        # too few in-stock days: no estimate
        self.assertIsNone(S.missed_sales(7, start, end, 59.0, moves, sales, is_open, 10.0, min_in_days=60))
        # season split: out-of-stock days off season, no sale off season in stock -> nothing to estimate
        self.assertIsNone(S.missed_sales(7, start, end, 59.0, moves, sales, is_open, 10.0,
                                         in_season=lambda day: day.month < 3))
        # no stock-out: nothing
        self.assertIsNone(S.missed_sales(7, start, end, 1000.0, moves, sales, is_open, 10.0))


@tagged("post_install", "-at_install", "season_cockpit")
class TestStatsPage(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env["season.cockpit.settings"]._get().write({"as_of_date": AS_OF})
        cls.stock = env.ref("stock.stock_location_stock")
        cls.supplier_loc = env.ref("stock.stock_location_suppliers")
        cls.categ = env["product.category"].create({"name": "SC stats test category"})
        cls.vendor = env["res.partner"].create({"name": "SC stats supplier"})
        cls.customer = env["res.partner"].create({"name": "SC stats customer"})
        cls.prod = cls._product("SC-STAT-1", 70.0)
        cls.free = cls._product("SC-STAT-0", 0.0)       # no cost
        cls.Stats = env["season.cockpit.stats"]
        env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")   # avatars: not in the filestore
        cls.owner = new_test_user(env, "sc_stats_owner", groups="base.group_user,season_cockpit.group_owner")
        cls.plain = new_test_user(env, "sc_stats_plain", groups="base.group_user")

    @classmethod
    def _product(cls, code, cost):
        p = cls.env["product.product"].create({
            "name": code, "default_code": code, "detailed_type": "product", "categ_id": cls.categ.id,
            "list_price": 100.0, "standard_price": cost, "taxes_id": [(6, 0, [])],
        })
        cls.env["product.supplierinfo"].create({"partner_id": cls.vendor.id, "product_tmpl_id": p.product_tmpl_id.id,
                                                "delay": 7, "min_qty": 1, "price": 70.0})
        return p

    def _receive(self, product, qty, day):
        move = self.env["stock.move"].create({
            "name": "test", "product_id": product.id, "product_uom_qty": qty, "product_uom": product.uom_id.id,
            "location_id": self.supplier_loc.id, "location_dest_id": self.stock.id,
        })
        move._action_confirm()
        move.quantity = qty
        move.picked = True
        move._action_done()
        when = datetime.combine(day, datetime.min.time()).replace(hour=9)
        move.write({"date": when})

    def _sell(self, product, qty, day, deliver_on=None):
        """Confirmed sale order dated ``day``, delivered on ``deliver_on`` (default: same day; False: never)."""
        so = self.env["sale.order"].create({
            "partner_id": self.customer.id,
            "order_line": [(0, 0, {"product_id": product.id, "product_uom_qty": qty, "price_unit": 100.0,
                                   "tax_id": [(6, 0, [])]})],
        })
        so.action_confirm()
        when = datetime.combine(day, datetime.min.time()).replace(hour=10)
        so.write({"date_order": when})
        if deliver_on is not False:
            picking = so.picking_ids
            picking.move_ids.write({"quantity": qty, "picked": True})
            picking.button_validate()
            moved = datetime.combine(deliver_on or day, datetime.min.time()).replace(hour=11)
            picking.move_ids.write({"date": moved})
        return so

    def _data(self, **kw):
        kw.setdefault("categ_id", self.categ.id)
        return self.Stats.get_data(**kw)

    def _tile(self, data, key):
        return next(s for s in data["summary"] if s["key"] == key)

    # ------------------------------------------------------------------
    def test_margin_from_recorded_cost(self):
        self._receive(self.prod, 10, date(2026, 6, 1))
        self._sell(self.prod, 2, date(2026, 6, 10))
        data = self._data(period="month")
        lines = self.Stats._sale_lines(date(2026, 6, 1), AS_OF, AS_OF, [self.prod.id])
        self.assertEqual(len(lines), 1)
        ln = lines[0]
        self.assertEqual((ln.units, ln.sales, ln.cost, ln.estimated), (2, 200.0, 140.0, False))
        self.assertFalse(self._tile(data, "margin")["estimated"])
        self.assertEqual(data["heroes"]["rows"][0]["product_id"], self.prod.id)
        self.assertIn("SC-STAT-1", data["heroes"]["reason"])
        self.assertTrue(data["heroes"]["rows"][0]["can_order"])

    def test_not_delivered_by_as_of_is_estimated(self):
        self._receive(self.prod, 10, date(2026, 6, 1))
        self._sell(self.prod, 2, date(2026, 6, 12), deliver_on=date(2026, 6, 20))   # after the as-of date
        ln = self.Stats._sale_lines(date(2026, 6, 1), AS_OF, AS_OF, [self.prod.id])[0]
        self.assertTrue(ln.estimated)
        self.assertEqual(ln.cost, 140.0)
        self.assertTrue(self._tile(self._data(period="month"), "margin")["estimated"])

    def test_missing_cost_left_out_of_margin_ranking(self):
        self._receive(self.prod, 10, date(2026, 6, 1))
        self._receive(self.free, 10, date(2026, 6, 1))
        self._sell(self.prod, 1, date(2026, 6, 10))
        self._sell(self.free, 5, date(2026, 6, 10))
        data = self._data(period="month")
        self.assertEqual(data["cost_missing_count"], 1)
        self.assertEqual([r["product_id"] for r in data["heroes"]["rows"]], [self.prod.id])
        by_sales = self._data(period="month", rank_by="sales")
        first = by_sales["heroes"]["rows"][0]
        self.assertEqual((first["product_id"], first["cost_missing"]), (self.free.id, True))

    def test_period_limits_and_as_of(self):
        self._receive(self.prod, 20, date(2026, 5, 1))
        self._sell(self.prod, 1, date(2026, 5, 31))      # day before the period
        self._sell(self.prod, 2, date(2026, 6, 1))       # first day of the period
        self._sell(self.prod, 3, AS_OF)                  # the as-of day itself
        self._sell(self.prod, 4, date(2026, 6, 16))      # after the as-of date: never counted
        lines = self.Stats._sale_lines(date(2026, 6, 1), AS_OF, AS_OF, [self.prod.id])
        self.assertEqual(sorted(ln.units for ln in lines), [2, 3])
        data = self._data(period="custom", date_from="2026-06-01", date_to="2026-06-30")
        self.assertEqual(data["end"], AS_OF.isoformat())
        self.assertEqual(sum(1 for r in data["heroes"]["rows"]), 1)
        self.assertEqual(data["heroes"]["rows"][0]["units"], "5")

    def test_empty_period(self):
        data = self._data(period="custom", date_from="2026-01-05", date_to="2026-01-10")
        self.assertEqual(data["heroes"]["rows"], [])
        self.assertEqual(data["lowest"], [])
        self.assertEqual(data["missed"], [])
        self.assertTrue(self._tile(data, "sales")["value"].startswith("0"))
        self.assertEqual(data["trend"]["series"], [])

    def test_access_rights(self):
        with self.assertRaises(AccessError):
            self.Stats.with_user(self.plain).get_data(categ_id=self.categ.id)
        with self.assertRaises(AccessError):
            self.Stats.with_user(self.plain).action_order_product(self.prod.id)
        data = self.Stats.with_user(self.owner).get_data(period="month", categ_id=self.categ.id)
        self.assertFalse(data["can_sales"])           # owners have no Sales rights: figures are not links
        self.assertIsNone(self._tile(data, "sales")["open"])
        self.assertTrue(data["can_purchase"])

    def test_no_duplicate_draft_order(self):
        owner_stats = self.Stats.with_user(self.owner)
        first = owner_stats.action_order_product(self.prod.id)
        self.assertEqual(first["res_model"], "season.cockpit.po.wizard")
        wizard = self.env["season.cockpit.po.wizard"].with_user(self.owner).browse(first["res_id"])
        wizard.write({"partner_id": self.vendor.id, "quantity": 3})
        po = self.env["purchase.order"].browse(wizard.action_create()["res_id"])
        self.assertEqual((po.state, po.order_line.product_qty), ("draft", 3))
        # again from the Statistics page: the same draft opens
        again = owner_stats.action_order_product(self.prod.id)
        self.assertEqual((again["res_model"], again["res_id"]), ("purchase.order", po.id))
        # an old wizard confirmed later does not make a second draft either
        other = self.env["season.cockpit.po.wizard"].with_user(self.owner).create({"product_id": self.prod.id})
        other.write({"partner_id": self.vendor.id, "quantity": 5})
        self.assertEqual(other.action_create()["res_id"], po.id)
        self.assertEqual(self.env["purchase.order"].search_count(
            [("state", "=", "draft"), ("order_line.product_id", "=", self.prod.id)]), 1)
        # a stock-out alert on the product uses that draft too
        alert = self.env["season.cockpit.alert"].create({
            "key": "stockout:test-%s" % self.prod.id, "alert_type": "stockout", "severity": "high",
            "product_id": self.prod.id, "as_of_date": AS_OF, "suggested_qty": 3,
        })
        self.assertEqual(alert.action_draft_po()["res_id"], po.id)
        self.assertEqual(alert.draft_purchase_id, po)
