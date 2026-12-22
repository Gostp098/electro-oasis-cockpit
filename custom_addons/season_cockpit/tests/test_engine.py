"""Tests through Odoo: loading data as of a date, saving alerts, reviews, access rights.

Each test creates its own small data (products, supplier, moves) and runs the
engine only on that data, inside a transaction that is rolled back.
"""
from datetime import date, datetime

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged

AS_OF = date(2026, 6, 15)     # Monday


@tagged("post_install", "-at_install", "season_cockpit")
class TestEngine(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.settings = env["season.cockpit.settings"]._get()
        cls.settings.write({"as_of_date": AS_OF})
        cls.stock = env.ref("stock.stock_location_stock")
        cls.supplier_loc = env.ref("stock.stock_location_suppliers")
        cls.customer_loc = env.ref("stock.stock_location_customers")
        cls.categ = env["product.category"].create({"name": "SC test category"})
        cls.vendor = env["res.partner"].create({"name": "SC test supplier"})
        cls.prod = cls._product("SC-TEST-1")
        cls.prod_none = cls._product("SC-TEST-2")
        cls.Estimate = env["season.cockpit.estimate"]
        cls.Estimate._sync_products()
        cls.Estimate.search([("product_id", "=", cls.prod.id)]).units_season = 60.0
        cls.engine = env["season.cockpit.engine"]
        cls.Alert = env["season.cockpit.alert"]

    @classmethod
    def _product(cls, code):
        p = cls.env["product.product"].create({
            "name": code, "default_code": code, "detailed_type": "product", "categ_id": cls.categ.id,
            "list_price": 100.0, "standard_price": 70.0,
        })
        cls.env["product.supplierinfo"].create({"partner_id": cls.vendor.id, "product_tmpl_id": p.product_tmpl_id.id,
                                                "delay": 7, "min_qty": 1, "price": 70.0})
        return p

    def _move(self, product, qty, day, src, dst):
        move = self.env["stock.move"].create({
            "name": "test", "product_id": product.id, "product_uom_qty": qty, "product_uom": product.uom_id.id,
            "location_id": src.id, "location_dest_id": dst.id,
        })
        move._action_confirm()
        move._action_assign()
        move.quantity = qty
        move.picked = True
        move._action_done()
        when = datetime.combine(day, datetime.min.time()).replace(hour=10)
        move.write({"date": when})
        move.move_line_ids.write({"date": when})
        return move

    def _run(self):
        return self.engine._run(product_ids=(self.prod | self.prod_none).ids, partner_ids=[self.vendor.id])

    def _alerts(self, product=None, **kw):
        domain = [("product_id", "=", (product or self.prod).id)] + [(k, "=", v) for k, v in kw.items()]
        return self.Alert.search(domain)

    # ------------------------------------------------------------------
    def test_new_shop_estimates_only(self):
        self._move(self.prod, 3, date(2026, 6, 13), self.supplier_loc, self.stock)
        self._run()
        alert = self._alerts(alert_type="stockout", is_open=True)
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.method, "rule_starter")
        self.assertTrue(alert.explanation)
        self.assertFalse(alert.model_version)

    def test_product_without_estimate(self):
        self._run()
        self.assertFalse(self._alerts(self.prod_none))
        est = self.Estimate.search([("product_id", "=", self.prod_none.id)])
        self.assertTrue(est.missing)
        self.assertFalse(est.method)

    def test_stock_as_of_ignores_later_moves(self):
        self._move(self.prod, 10, date(2026, 6, 10), self.supplier_loc, self.stock)
        self._move(self.prod, 4, date(2026, 6, 20), self.stock, self.customer_loc)
        stock = self.env["season.cockpit.loader"]._stock_as_of([self.prod.id], AS_OF)
        self.assertEqual(stock[self.prod.id], 10)

    def test_order_received_after_as_of_counts_as_open(self):
        po = self.env["purchase.order"].create({
            "partner_id": self.vendor.id,
            "order_line": [(0, 0, {"product_id": self.prod.id, "product_qty": 20, "price_unit": 70,
                                   "date_planned": datetime(2026, 6, 12, 9)})],
        })
        po.button_confirm()
        po.write({"date_approve": datetime(2026, 6, 5, 9), "date_order": datetime(2026, 6, 5, 9)})
        picking = po.picking_ids
        picking.move_ids.write({"quantity": 20, "picked": True})
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        later = datetime(2026, 6, 25, 10)
        picking.move_ids.write({"date": later})
        loader = self.env["season.cockpit.loader"]
        lines = [l for l in loader._open_lines(AS_OF, product_ids=[self.prod.id]) if l.po_id == po.id]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].qty, 20)
        self.assertEqual(lines[0].promised, date(2026, 6, 12))
        self.assertEqual(loader._stock_as_of([self.prod.id], AS_OF).get(self.prod.id, 0), 0)
        # its receipt (after the as-of date) is not part of the supplier's known history
        deliveries = [d for d in loader._deliveries([self.vendor.id]) if d.po_id == po.id]
        self.assertEqual(deliveries[0].receipt, date(2026, 6, 25))
        arrival = self.engine._arrival_model(loader._load_inputs(AS_OF, [self.prod.id], [self.vendor.id]),
                                             self.settings._params(AS_OF))
        self.assertEqual(arrival.history(self.vendor.id, AS_OF), [])
        # after the receipt date it is no longer open
        self.assertFalse([l for l in loader._open_lines(date(2026, 6, 25), product_ids=[self.prod.id])
                          if l.po_id == po.id])

    def test_no_duplicate_and_review_kept(self):
        self._move(self.prod, 3, date(2026, 6, 13), self.supplier_loc, self.stock)
        self._run()
        alert = self._alerts(alert_type="stockout")
        self.assertEqual(len(alert), 1)
        alert.write({"review_comment": "Checked with the owner"})
        alert.action_relevant()
        self._run()
        self._run()
        again = self._alerts(alert_type="stockout")
        self.assertEqual(again, alert)
        self.assertEqual(again.review_state, "relevant")
        self.assertEqual(again.review_comment, "Checked with the owner")
        self.assertTrue(again.reviewer_id)
        # the problem goes away: the alert is closed, the review stays
        self._move(self.prod, 200, date(2026, 6, 14), self.supplier_loc, self.stock)
        self._run()
        self.assertFalse(alert.is_open)
        self.assertEqual(alert.date_closed, AS_OF)
        self.assertEqual(alert.review_state, "relevant")

    def test_draft_purchase_order(self):
        self._move(self.prod, 3, date(2026, 6, 13), self.supplier_loc, self.stock)
        self._run()
        alert = self._alerts(alert_type="stockout")
        self.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        owner = new_test_user(self.env, "sc_owner2", groups="base.group_user,season_cockpit.group_owner")
        self.assertTrue(owner.has_group("purchase.group_purchase_user"))
        a = alert.with_user(owner)
        action = a.action_draft_po()
        wiz = self.env[action["res_model"]].with_user(owner).browse(action["res_id"])
        self.assertEqual(wiz.partner_id, self.vendor)
        # 60 units a month, 7 days lead + 2 days default delay, + 48 open days, minus 3 in stock
        self.assertGreater(wiz.quantity, 100)
        self.assertEqual(wiz.quantity, wiz.proposed_qty)
        self.assertIn("SC test supplier", wiz.options_html)
        wiz.quantity = 120.4                              # the owner can change it
        res = wiz.action_create()
        po = self.env["purchase.order"].browse(res["res_id"])
        self.assertEqual(po.state, "draft")
        self.assertEqual(po.partner_id, self.vendor)
        self.assertEqual(po.order_line.product_qty, 121)
        self.assertEqual(alert.draft_purchase_id, po)
        # second click: the same draft is opened, no new order
        count = self.env["purchase.order"].search_count([])
        again = a.action_draft_po()
        self.assertEqual((again["res_model"], again["res_id"]), ("purchase.order", po.id))
        self.assertEqual(self.env["purchase.order"].search_count([]), count)

    def test_draft_quantity_respects_minimum(self):
        self.prod.seller_ids.min_qty = 500
        self._move(self.prod, 3, date(2026, 6, 13), self.supplier_loc, self.stock)
        best, opts, _params = self.engine._order_proposal(self.prod.id, date(2026, 6, 18))
        self.assertEqual(best["qty"], 500)                # need is below the minimum: order the minimum
        self.assertEqual(len(opts), 1)

    def test_access_rights(self):
        self._move(self.prod, 3, date(2026, 6, 13), self.supplier_loc, self.stock)
        self._run()
        alert = self._alerts(alert_type="stockout")
        # new users get a generated avatar: keep it in the database (rolled back) instead of the filestore
        self.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        owner = new_test_user(self.env, "sc_owner", groups="base.group_user,season_cockpit.group_owner")
        admin = new_test_user(self.env, "sc_admin", groups="base.group_user,season_cockpit.group_admin")
        plain = new_test_user(self.env, "sc_plain", groups="base.group_user")

        # owner: sees and reviews alerts, fills in estimates
        a = alert.with_user(owner)
        a.action_not_relevant()
        self.assertEqual(alert.review_state, "not_relevant")
        self.assertEqual(alert.reviewer_id, owner)
        with self.assertRaises(AccessError):
            a.write({"score": 1})
        self.Estimate.with_user(owner).search([("product_id", "=", self.prod_none.id)]).units_season = 5
        with self.assertRaises(AccessError):
            self.settings.with_user(owner).write({"horizon_days": 7})
        with self.assertRaises(AccessError):
            self.engine.with_user(owner).action_recalculate()
        # admin: settings
        self.settings.with_user(admin).write({"horizon_days": 21})
        self.assertEqual(self.settings.horizon_days, 21)
        # dashboard: owner sees it, with the as-of date and the alert in "orders to place"
        data = self.env["season.cockpit.dashboard"].with_user(owner).get_data()
        self.assertFalse(data["is_admin"])
        self.assertTrue(data["as_of"])
        row = next(o for o in data["orders"] if o["alert_id"] == alert.id)
        self.assertTrue(row["can_order"])
        alert.sudo().suggested_qty = 0                   # nothing to order: no draft button
        data = self.env["season.cockpit.dashboard"].with_user(owner).get_data()
        self.assertFalse(next(o for o in data["orders"] if o["alert_id"] == alert.id)["can_order"])
        self.assertIn(self.prod.id, [c["product_id"] for c in data["cover"]])
        self.assertTrue(self.env["season.cockpit.dashboard"].with_user(admin).get_data()["is_admin"])
        # other users: nothing
        with self.assertRaises(AccessError):
            self.env["season.cockpit.dashboard"].with_user(plain).get_data()
        with self.assertRaises(AccessError):
            self.Alert.with_user(plain).search([])
        with self.assertRaises(AccessError):
            self.Estimate.with_user(plain).search([])
