"""ML implementations of the two prediction interfaces (pure Python).

* ``MLSales`` implements ``ExpectedSales``: weekly predictions for the next 4
  weeks; beyond that, and for products with too little history, the rules.
* ``MLArrival`` implements ``ExpectedArrival``: predicted delay for suppliers
  with enough deliveries; others stay on the rules.
"""
from datetime import timedelta

from .arrival import DelayInfo, RuleArrival
from .ml_delay import OrderRow, features as delay_features
from .ml_sales import HORIZONS, WEEK, WeeklySales, week_of
from .sales import ExpectedSales, RuleSales, SalesForecast


class MLForecast(SalesForecast):
    method = "ml"

    def __init__(self, preds, origin, cal, fallback, version):
        self.preds = preds          # {h: units in week origin + (h-1) weeks}
        self.origin = origin
        self.cal = cal
        self.fallback = fallback    # rules forecast (may be None)
        self.version = version
        self.trend = fallback.trend if fallback else 1.0

    def _h(self, day):
        return max(1, (week_of(day) - self.origin).days // 7 + 1)

    def _week_rate(self, h):
        week = self.origin + (h - 1) * WEEK
        n = len(self.cal.between(week, week + timedelta(days=6)))
        return self.preds[h] / n if n else 0.0

    def rate(self, day):
        h = self._h(day)
        if h in self.preds:
            return self._week_rate(h)
        if self.fallback:
            return self.fallback.rate(day)
        return self._week_rate(max(self.preds))

    def total(self, days):
        within = [d for d in days if self._h(d) in self.preds]
        beyond = [d for d in days if self._h(d) not in self.preds]
        total = sum(self.rate(d) for d in within)
        if beyond:
            total += self.fallback.total(beyond) if self.fallback else sum(self.rate(d) for d in beyond)
        return total


class MLSales(ExpectedSales):
    def __init__(self, model, version, fallback=None):
        self.model = model
        self.version = version
        self.fallback = fallback or RuleSales()

    @staticmethod
    def origin_for(as_of, cal):
        """First Monday whose previous weeks are all known at the end of ``as_of``."""
        week = week_of(as_of)
        open_days = cal.between(week, week + timedelta(days=6))
        return week + WEEK if all(d <= as_of for d in open_days) else week

    def forecast(self, product, cal, as_of):
        rules = self.fallback.forecast(product, cal, as_of)
        ws = WeeklySales(product)
        origin = self.origin_for(as_of, cal)
        preds = {}
        for h in HORIZONS:
            f = ws.features(origin, h)
            if f is None:
                return rules             # too little history: rules
            preds[h] = self.model.predict(*f)
        return MLForecast(preds, origin, cal, rules, self.version)


class MLArrival(RuleArrival):
    def __init__(self, deliveries, params, model, version):
        super().__init__(deliveries, params)
        self.model = model
        self.version = version

    def _predict(self, partner_id, as_of):
        h = self.history(partner_id, as_of)
        if len(h) < self.params.min_deliveries:
            return None, len(h)
        rows = [OrderRow(d.po_id, d.po_name, d.partner_id, None, d.promised, d.receipt) for d in h]
        return self.model.predict(delay_features(rows, None, self.params.late_threshold_days)), len(h)

    def usual_delay(self, partner_id, as_of):
        days, n = self._predict(partner_id, as_of)
        if days is None:
            return super().usual_delay(partner_id, as_of)
        return DelayInfo(days, n, False, "ml")

    def order_by_delay(self, partner_id, lead_time, as_of):
        days, n = self._predict(partner_id, as_of)
        if days is None:
            return super().order_by_delay(partner_id, lead_time, as_of)
        return DelayInfo(days, n, False, "ml")
