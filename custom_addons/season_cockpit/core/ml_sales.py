"""ML for expected sales: weekly sales per product (pure Python).

One ridge regression shared by all products. Every quantity is divided by
the product's own scale (average weekly sales over the 52 weeks before the
forecast origin), so slow and fast sellers can share one model.

Forecast origin O = a Monday; only weeks *before* O are known. Target = units
sold in week T = O + (h - 1) weeks, for h = 1..4.
"""
import math
from collections import defaultdict
from datetime import timedelta

from .ml import Ridge, mean
from .sales import RuleSales
from .stats import clip

WEEK = timedelta(days=7)
HORIZONS = (1, 2, 3, 4)
HISTORY_WEEKS = 8           # minimum history; last year's values are used when they exist (flag)
LY_WEEKS = 57               # history needed for last year's weeks around T and before O
FEATURES = ["last year known", "last year same week", "last year weeks around", "last 4 weeks",
            "last 4 weeks last year", "rule-like estimate", "trend", "last 8 weeks",
            "in season", "in season x last 8 weeks", "month sin", "month cos", "weeks ahead"]
MIN_SCALE = 0.1


def week_of(day):
    return day - timedelta(days=day.weekday())


class WeeklySales:
    """Weekly sales of one product, Monday-keyed."""

    def __init__(self, product):
        self.product = product
        self.weeks = defaultdict(float)
        for d, q in product.sales.items():
            self.weeks[week_of(d)] += q
        start = product.history_start
        if start is None:
            self.first_full = None
        else:
            self.first_full = week_of(start) if start.weekday() == 0 else week_of(start) + WEEK

    def get(self, week):
        return self.weeks.get(week, 0.0)

    def eligible(self, origin):
        return self.first_full is not None and origin - HISTORY_WEEKS * WEEK >= self.first_full

    def features(self, origin, h):
        """(feature list, scale) for target week origin + (h-1) weeks, or None if history is too short."""
        if not self.eligible(origin):
            return None
        g = self.get
        target = origin + (h - 1) * WEEK
        known = (origin - self.first_full).days // 7          # full weeks known before the origin
        scale = max(mean(g(origin - k * WEEK) for k in range(1, min(known, 52) + 1)), MIN_SCALE)
        rec4 = mean(g(origin - k * WEEK) for k in range(1, 5))
        rec8 = mean(g(origin - k * WEEK) for k in range(1, 9))
        has_ly = origin - LY_WEEKS * WEEK >= self.first_full
        if has_ly:
            ly = g(target - 52 * WEEK)
            lyn = mean(g(target - k * WEEK) for k in (51, 52, 53))
            lyrec4 = mean(g(origin - (52 + k) * WEEK) for k in range(1, 5))
            trend = clip((4 * rec4 + 1) / (4 * lyrec4 + 1), 0.5, 2.0)
        else:
            ly = lyn = lyrec4 = 0.0
            trend = 1.0
        mid = target + timedelta(days=3)
        season = self.product.season
        in_season = 1.0 if season is not None and season.contains(mid) else 0.0
        angle = 2 * math.pi * (mid.month - 1) / 12
        x = [1.0 if has_ly else 0.0, ly / scale, lyn / scale, rec4 / scale, lyrec4 / scale,
             lyn * trend / scale, trend, rec8 / scale, in_season, in_season * rec8 / scale,
             math.sin(angle), math.cos(angle), float(h)]
        return x, scale


def mondays(first, last):
    d = first + timedelta(days=(7 - first.weekday()) % 7)
    out = []
    while d <= last:
        out.append(d)
        d += WEEK
    return out


def training_rows(products, first_origin, last_day):
    """Rows (x, y, scale, meta) for every eligible product, origin and horizon whose target week ends by last_day."""
    rows = []
    for p in products:
        ws = WeeklySales(p)
        for o in mondays(first_origin, last_day):
            for h in HORIZONS:
                target = o + (h - 1) * WEEK
                if target + timedelta(days=6) > last_day:
                    continue
                f = ws.features(o, h)
                if f is None:
                    continue
                x, scale = f
                rows.append((x, ws.get(target) / scale, scale, (p, o, h, target)))
    return rows


class WeeklySalesModel:
    def __init__(self, alpha=1.0):
        self.ridge = Ridge(alpha)

    def fit(self, rows):
        self.ridge.fit([r[0] for r in rows], [r[1] for r in rows])
        return self

    def predict(self, x, scale):
        return max(0.0, self.ridge.predict_one(x)) * scale

    def to_dict(self):
        return {"kind": "weekly_sales_ridge", "features": FEATURES, "ridge": self.ridge.to_dict()}

    @classmethod
    def from_dict(cls, d):
        m = cls()
        m.ridge = Ridge.from_dict(d["ridge"])
        return m


def rules_weekly(product, cal, origin, target):
    """What rules mode expects for week ``target``, known at the end of the day before ``origin``."""
    fc = RuleSales().forecast(product, cal, origin - timedelta(days=1))
    if fc is None:
        return None
    days = cal.between(target, target + timedelta(days=6))
    return sum(fc.rate(d) for d in days)


def backtest(products, cal, train_end, test_start, test_end, alpha=1.0):
    """Train on targets ending by ``train_end``; test on targets in [test_start, test_end]. Pure, no I/O."""
    train = training_rows(products, min(p.history_start for p in products if p.history_start), train_end)
    model = WeeklySalesModel(alpha).fit(train)
    test = [r for r in training_rows(products, test_start, test_end) if r[3][3] >= test_start]
    res, weekly, rule_fc = [], {}, {}
    for x, _y, scale, (p, o, h, target) in test:
        ws = weekly.setdefault(p.id, WeeklySales(p))
        actual = ws.get(target)
        if (p.id, o) not in rule_fc:
            rule_fc[(p.id, o)] = RuleSales().forecast(p, cal, o - timedelta(days=1))
        fc = rule_fc[(p.id, o)]
        rule = sum(fc.rate(d) for d in cal.between(target, target + timedelta(days=6))) if fc else None
        res.append(dict(product=p, origin=o, h=h, target=target, actual=actual,
                        ml=model.predict(x, scale), rules=rule))
    return model, len(train), res


def error_summary(res, key):
    rows = [r for r in res if r[key] is not None]
    act = sum(r["actual"] for r in rows)
    abs_err = sum(abs(r[key] - r["actual"]) for r in rows)
    return dict(rows=len(rows), mae=abs_err / len(rows) if rows else 0.0,
                wape=abs_err / act if act else 0.0,
                bias=sum(r[key] - r["actual"] for r in rows) / act if act else 0.0)
