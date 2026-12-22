"""ML in use: fallback to rules, model versions on alerts, training and the admin switch."""
from datetime import date, timedelta

from odoo.api import call_kw
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import BaseCase, TransactionCase, new_test_user, tagged

from ..core.arrival import RuleArrival
from ..core.calendar import OpenCalendar
from ..core.data import Delivery, Params, Product
from ..core.ml import Ridge
from ..core.ml_delay import FEATURES as DELAY_FEATURES, DelayModel
from ..core.ml_runtime import MLArrival, MLSales
from ..core.ml_sales import FEATURES as SALES_FEATURES, WeeklySalesModel


def _constant_sales_model(value):
    """A model whose ridge always predicts ``value`` (before scaling)."""
    m = WeeklySalesModel()
    m.ridge = Ridge.from_dict({"alpha": 1.0, "means": [0.0] * len(SALES_FEATURES), "stds": [1.0] * len(SALES_FEATURES),
                               "coef": [0.0] * len(SALES_FEATURES), "intercept": value})
    return m


def _constant_delay_model(days):
    m = DelayModel()
    m.ridge = Ridge.from_dict({"alpha": 1.0, "means": [0.0] * len(DELAY_FEATURES), "stds": [1.0] * len(DELAY_FEATURES),
                               "coef": [0.0] * len(DELAY_FEATURES), "intercept": float(days)})
    m.offset = 0.0
    return m


@tagged("post_install", "-at_install", "season_cockpit")
class TestMLRuntime(BaseCase):

    def _product(self, weeks):
        start = date(2026, 6, 15) - timedelta(weeks=weeks)
        cal = OpenCalendar((6,))
        sales = {d: 1.0 for d in cal.between(start, date(2026, 6, 13))}
        return Product(id=1, code="P", name="P", price=1, cost=1, stock=0, history_start=start, sales=sales)

    def test_sales_short_history_stays_on_rules(self):
        cal = OpenCalendar((6,))
        p = self._product(4)                       # fewer than 8 full weeks: no ML features
        fc = MLSales(_constant_sales_model(1.0), "sales-1").forecast(p, cal, date(2026, 6, 13))
        self.assertTrue(fc is None or fc.method != "ml")          # rules (here: no estimate, so none)

    def test_sales_long_history_uses_ml_then_rules(self):
        cal = OpenCalendar((6,))
        p = self._product(70)
        fc = MLSales(_constant_sales_model(1.0), "sales-1").forecast(p, cal, date(2026, 6, 13))
        self.assertEqual(fc.method, "ml")
        self.assertEqual(fc.version, "sales-1")
        self.assertEqual(fc.origin, date(2026, 6, 15))          # week fully known: starts next Monday
        days = cal.between(date(2026, 6, 15), date(2026, 6, 20))
        # weekly prediction (1 x scale) spread on the 6 open days of the week
        self.assertAlmostEqual(sum(fc.rate(d) for d in days), fc.preds[1], places=6)
        self.assertAlmostEqual(fc.total(days), fc.preds[1], places=6)
        later = date(2026, 8, 3)                                  # beyond 4 weeks: rules
        self.assertAlmostEqual(fc.rate(later), fc.fallback.rate(later), places=6)

    def test_origin_mid_week(self):
        cal = OpenCalendar((6,))
        self.assertEqual(MLSales.origin_for(date(2026, 6, 17), cal), date(2026, 6, 15))
        self.assertEqual(MLSales.origin_for(date(2026, 6, 20), cal), date(2026, 6, 22))   # Saturday: week done

    def test_arrival_few_deliveries_stay_on_rules(self):
        params = Params(as_of=date(2026, 6, 15))
        few = [Delivery(i, "P%s" % i, 7, date(2026, 1, 1 + i), date(2026, 1, 3 + i)) for i in range(3)]
        many = [Delivery(10 + i, "Q%s" % i, 8, date(2026, 1, 1 + i), date(2026, 1, 3 + i)) for i in range(8)]
        ml = MLArrival(few + many, params, _constant_delay_model(9), "delay-1")
        rules = RuleArrival(few + many, params)
        self.assertEqual(ml.usual_delay(7, params.as_of), rules.usual_delay(7, params.as_of))
        info = ml.usual_delay(8, params.as_of)
        self.assertEqual((info.days, info.source), (9, "ml"))
        self.assertEqual(ml.order_by_delay(8, 10, params.as_of).source, "ml")


@tagged("post_install", "-at_install", "season_cockpit")
class TestMLSwitch(TransactionCase):
    """Uses the shop's own data (rolled back at the end)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env["season.cockpit.settings"]._get()
        cls.Model = cls.env["season.cockpit.ml.model"]
        cls.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        cls.admin = new_test_user(cls.env, "sc_ml_admin", groups="base.group_user,season_cockpit.group_admin")
        cls.owner = new_test_user(cls.env, "sc_ml_owner", groups="base.group_user,season_cockpit.group_owner")
        # start from rules whatever the shop chose (rolled back at the end)
        cls.settings.write({"sales_mode": "rules", "delay_mode": "rules"})

    def test_switch_needs_a_model_and_only_admin_trains(self):
        self.Model.search([]).unlink()
        self.assertEqual(self.settings.sales_mode, "rules")
        with self.assertRaises(ValidationError):
            self.settings.write({"sales_mode": "ml"})
        with self.assertRaises(AccessError):
            self.Model.with_user(self.owner).action_train()
        with self.assertRaises(ValidationError):
            self.settings.write({"ml_min_months": 999, "delay_mode": "ml"})

    def test_train_and_use(self):
        if self.settings.ml_months < 12:
            self.skipTest("not enough sales history in this database to train")
        call_kw(self.Model.with_user(self.admin), "action_train", [[]], {})   # as the list-header button does
        sales, delay = self.Model._latest("sales"), self.Model._latest("delay")
        self.assertTrue(sales and delay)
        self.assertEqual(sales.test_end, self.settings.as_of_date or self.env["season.cockpit.loader"]._today())
        self.assertLess(sales.train_end, sales.test_start)
        self.assertTrue(sales.comparison_html)
        # training never switches ML on
        self.assertEqual((self.settings.sales_mode, self.settings.delay_mode), ("rules", "rules"))
        if not self.settings.ml_offered:
            return
        Alert = self.env["season.cockpit.alert"]
        # settings switch: alerts are recalculated at once, with the model versions
        self.settings.with_user(self.admin).write({"use_ml_sales": True})
        self.assertEqual((self.settings.sales_mode, self.settings.delay_mode), ("ml", "rules"))
        self.assertIn(sales.name, Alert.search([("is_open", "=", True)]).mapped("model_version"))
        # dashboard switches
        dash = self.env["season.cockpit.dashboard"]
        with self.assertRaises(AccessError):
            dash.with_user(self.owner).set_ml("delay", True)
        dash.with_user(self.admin).set_ml("delay", True)
        data = dash.with_user(self.admin).get_data()
        self.assertTrue(data["ml_sales"] and data["ml_delay"] and data["ml_sales_ready"])
        versions = set(Alert.search([("is_open", "=", True)]).mapped("model_version"))
        self.assertTrue(versions <= {False, sales.name, delay.name, "%s + %s" % (sales.name, delay.name)}, versions)
        dash.with_user(self.admin).set_ml("sales", False)
        dash.with_user(self.admin).set_ml("delay", False)
        self.assertFalse(any(Alert.search([("is_open", "=", True)]).mapped("model_version")))
