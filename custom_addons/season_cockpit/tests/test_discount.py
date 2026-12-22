"""Discount action: suggestion rule, guards, real price rule on sales orders, cancel, measured effect."""
import json
from datetime import date, datetime

from odoo.exceptions import UserError
from odoo.tests import BaseCase, TransactionCase, new_test_user, tagged

from ..models.discount import suggested_percent

AS_OF = date(2026, 6, 15)     # Monday


@tagged("post_install", "-at_install", "season_cockpit")
class TestSuggestion(BaseCase):

    def test_rule_of_thumb(self):
        # (avail, expected, price, cost, max, allow_below_cost) -> percent
        self.assertEqual(suggested_percent(15, 10, 100, 50, 40, False)[0], 10)    # 1.5x
        self.assertEqual(suggested_percent(25, 10, 100, 50, 40, False)[0], 20)    # 2.5x
        self.assertEqual(suggested_percent(50, 10, 100, 50, 40, False)[0], 30)    # 5x
        self.assertEqual(suggested_percent(50, 0, 100, 50, 40, False)[0], 30)     # no expected sales
        self.assertEqual(suggested_percent(50, 10, 100, 85, 40, False), (15, 15))  # capped at cost
        self.assertEqual(suggested_percent(50, 10, 100, 85, 40, True)[0], 30)     # below cost allowed
        self.assertEqual(suggested_percent(50, 10, 100, 50, 25, False)[0], 25)    # capped by maximum
        self.assertEqual(suggested_percent(50, 10, 1790, 1432, 40, False), (20, 20))  # 1 - 0.8 rounding


@tagged("post_install", "-at_install", "season_cockpit")
class TestDiscount(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.settings = env["season.cockpit.settings"]._get()
        cls.settings.write({"as_of_date": AS_OF, "discount_max_pct": 40, "discount_allow_below_cost": False,
                            "discount_days": 28})
        cls.stock = env.ref("stock.stock_location_stock")
        cls.supplier_loc = env.ref("stock.stock_location_suppliers")
        cls.customer_loc = env.ref("stock.stock_location_customers")
        cls.product = env["product.product"].create({
            "name": "SC-DISC", "default_code": "SC-DISC", "detailed_type": "product",
            "list_price": 100.0, "standard_price": 60.0,
        })
        cls.customer = env["res.partner"].create({"name": "SC discount customer"})
        cls.alert = env["season.cockpit.alert"].sudo().create({
            "key": "test:dead:SC-DISC", "alert_type": "dead_stock", "product_id": cls.product.id,
            "as_of_date": AS_OF, "severity": "medium",
            "data_json": json.dumps({"stock": 50, "on_order": 0, "expected": 20, "excess": 20, "cost": 60.0,
                                     "period": 60, "factor": 1.5}),
        })

    def _move(self, qty, day, src, dst):
        move = self.env["stock.move"].create({
            "name": "test", "product_id": self.product.id, "product_uom_qty": qty,
            "product_uom": self.product.uom_id.id, "location_id": src.id, "location_dest_id": dst.id,
        })
        move._action_confirm()
        move._action_assign()
        move.quantity = qty
        move.picked = True
        move._action_done()
        when = datetime.combine(day, datetime.min.time()).replace(hour=10)
        move.write({"date": when})
        move.move_line_ids.write({"date": when})

    def _wizard(self, user=None, **vals):
        Wizard = self.env["season.cockpit.discount.wizard"]
        if user:
            Wizard = Wizard.with_user(user)
        return Wizard.create(dict({"alert_id": self.alert.id}, **vals))

    def _order_price(self, day):
        order = self.env["sale.order"].create({
            "partner_id": self.customer.id, "pricelist_id": self.settings.pricelist_id.id,
            "date_order": datetime.combine(day, datetime.min.time()).replace(hour=12),
            "order_line": [(0, 0, {"product_id": self.product.id, "product_uom_qty": 1})],
        })
        return order.order_line.price_unit

    def test_setup(self):
        self.assertTrue(self.settings.pricelist_id)
        self.assertIn(self.env.ref("product.group_product_pricelist"),
                      self.env.ref("base.group_user").implied_ids)

    def test_proposal_and_guards(self):
        wiz = self._wizard()
        self.assertEqual(wiz.proposed_percent, 20)              # 50 / 20 = 2.5x
        self.assertEqual(wiz.date_start, date(2026, 6, 16))     # next open day after the as-of date
        self.assertEqual((wiz.date_end - wiz.date_start).days, 27)
        self.assertAlmostEqual(wiz.new_price, 80.0)
        self.assertIn("-20 %", wiz.options_html)
        wiz.percent = 45                                         # above the maximum
        with self.assertRaises(UserError):
            wiz.action_create()
        wiz.percent = 41
        self.settings.discount_max_pct = 50
        with self.assertRaises(UserError):                       # 59 < cost 60
            wiz.action_create()

    def test_price_rule_applies_in_its_dates_only(self):
        self._wizard().action_create()
        discount = self.alert.discount_id
        self.assertTrue(self.alert.discount_active)
        self.assertEqual(discount.pricelist_item_id.pricelist_id, self.settings.pricelist_id)
        self.assertAlmostEqual(self._order_price(date(2026, 6, 20)), 80.0)    # during
        self.assertAlmostEqual(self._order_price(date(2026, 7, 13)), 80.0)    # last day included
        self.assertAlmostEqual(self._order_price(date(2026, 7, 14)), 100.0)   # after
        self.assertAlmostEqual(self._order_price(date(2026, 6, 15)), 100.0)   # before
        with self.assertRaises(UserError):                                     # overlapping discount
            self._wizard().action_create()
        discount.action_cancel()
        self.assertFalse(discount.pricelist_item_id)
        self.assertEqual(discount.state, "cancelled")
        self.assertFalse(self.alert.discount_active)
        self.assertAlmostEqual(self._order_price(date(2026, 6, 20)), 100.0)
        self._wizard().action_create()                                         # possible again once cancelled

    def test_effect_is_measured(self):
        self._move(100, date(2026, 5, 1), self.supplier_loc, self.stock)
        self._move(6, date(2026, 6, 2), self.stock, self.customer_loc)     # before: 6 units in 24 open days
        self._wizard().action_create()
        discount = self.alert.discount_id
        self.assertEqual(discount.state, "planned")
        self._move(5, date(2026, 6, 17), self.stock, self.customer_loc)
        self.settings.as_of_date = date(2026, 6, 20)                       # 16-20 June: 5 open days
        discount.invalidate_recordset()
        self.assertEqual(discount.state, "running")
        self.assertEqual(discount.days_during, 5)
        self.assertAlmostEqual(discount.units_during, 5)
        self.assertAlmostEqual(discount.rate_before, 6 / 24)
        self.assertAlmostEqual(discount.rate_during, 1.0)
        self.assertAlmostEqual(discount.change_pct, 300.0)
        self.assertAlmostEqual(discount.stock_now, 89)

    def test_owner_can_create_and_cancel(self):
        self.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        owner = new_test_user(self.env, "sc_disc_owner", groups="base.group_user,season_cockpit.group_owner")
        action = self.alert.with_user(owner).action_discount()
        self.assertEqual(action["views"], [(False, "form")])     # the dashboard (orm.call) needs "views"
        wiz = self.env["season.cockpit.discount.wizard"].with_user(owner).browse(action["res_id"])
        wiz.action_create()
        discount = self.alert.discount_id.with_user(owner)
        self.assertEqual(discount.percent, 20)
        discount.action_cancel()
        self.assertTrue(discount.cancelled)
