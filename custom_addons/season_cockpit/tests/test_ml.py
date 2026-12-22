"""Tests of the pure-Python ML code, with small hand-made data."""
import random
from datetime import date, timedelta

from odoo.tests import BaseCase, tagged

from ..core.calendar import OpenCalendar
from ..core.data import Params, Product, Season
from ..core.ml import Ridge
from ..core.ml_delay import DelayModel, OrderRow, backtest as delay_backtest, known_history
from ..core.ml_sales import HISTORY_WEEKS, WEEK, WeeklySales, WeeklySalesModel, training_rows, week_of


@tagged("post_install", "-at_install", "season_cockpit")
class TestML(BaseCase):

    def test_ridge_recovers_a_line(self):
        rnd = random.Random(1)
        X = [[rnd.uniform(-5, 5), rnd.uniform(0, 10)] for _ in range(200)]
        y = [3 + 2 * a - 0.5 * b for a, b in X]
        r = Ridge(alpha=1e-6).fit(X, y)
        self.assertAlmostEqual(r.predict_one([1.0, 2.0]), 4.0, places=4)
        again = Ridge.from_dict(r.to_dict())
        self.assertAlmostEqual(again.predict_one([0.0, 0.0]), 3.0, places=4)

    def test_ridge_constant_feature(self):
        r = Ridge(1.0).fit([[1.0, 5.0], [1.0, 7.0], [1.0, 9.0]], [1.0, 2.0, 3.0])
        self.assertAlmostEqual(r.predict_one([1.0, 7.0]), 2.0, places=6)

    def _product(self, weeks, per_week=7.0, season=None):
        start = date(2024, 12, 2)                       # a Monday
        cal = OpenCalendar((6,))
        sales = {d: per_week / 6 for d in cal.between(start, start + timedelta(weeks=weeks) - timedelta(days=1))}
        return Product(id=1, code="P", name="P", price=1, cost=1, stock=0, season=season,
                       history_start=start, sales=sales)

    def test_weekly_features_use_only_the_past(self):
        p = self._product(80)
        ws = WeeklySales(p)
        origin = week_of(date(2026, 3, 2))
        x1, scale = ws.features(origin, 1)
        # changing sales on or after the origin must not change the features
        for d in list(p.sales):
            if d >= origin:
                p.sales[d] = 100.0
        x2, scale2 = WeeklySales(p).features(origin, 1)
        self.assertEqual(x1, x2)
        self.assertEqual(scale, scale2)
        self.assertEqual(x1[0], 1.0)                     # last year known after 57 weeks

    def test_weekly_short_history(self):
        p = self._product(HISTORY_WEEKS + 2)
        ws = WeeklySales(p)
        self.assertIsNone(ws.features(ws.first_full + (HISTORY_WEEKS - 1) * WEEK, 1))
        x, _scale = ws.features(ws.first_full + HISTORY_WEEKS * WEEK, 1)
        self.assertEqual(x[0], 0.0)                      # no last year yet: flag off

    def test_weekly_model_learns_flat_sales(self):
        p = self._product(70, per_week=6.0, season=Season(5, 9))
        rows = training_rows([p], p.history_start, p.history_start + timedelta(weeks=70))
        model = WeeklySalesModel(1.0).fit(rows)
        x, scale = rows[-1][0], rows[-1][2]
        self.assertAlmostEqual(model.predict(x, scale), 6.0, places=3)

    def test_delay_no_future_and_cautious(self):
        params = Params(as_of=date(2026, 6, 1))
        rnd = random.Random(2)
        rows, d = [], date(2025, 1, 1)
        for i in range(60):
            promised = d + timedelta(days=10)
            rows.append(OrderRow(i, "PO%02d" % i, 9, d, promised, promised + timedelta(days=rnd.randint(0, 6))))
            d += timedelta(days=7)
        h = known_history(rows, 9, rows[20].ordered)
        self.assertTrue(all(r.receipt < rows[20].ordered for r in h))
        model, n, res = delay_backtest(rows, params, date(2025, 1, 1), date(2025, 12, 31),
                                       date(2026, 1, 1), date(2026, 3, 31))
        self.assertGreater(n, 20)
        self.assertTrue(res)
        self.assertTrue(all(r["ml"] >= 0 for r in res))
        # with the p80 offset, most orders arrive by the predicted day
        self.assertGreaterEqual(sum(r["actual"] <= r["ml"] for r in res) / len(res), 0.6)
        self.assertEqual(DelayModel.from_dict(model.to_dict()).predict([3, 5, 0.3, 3, 3, 3]),
                         model.predict([3, 5, 0.3, 3, 3, 3]))
