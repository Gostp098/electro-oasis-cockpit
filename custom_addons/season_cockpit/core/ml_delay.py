"""ML for expected arrival: delay of a purchase order after its promised date (pure Python).

Features use only what was known when the order was placed (deliveries of the
same supplier received before that day). A ridge regression predicts the
average delay; to stay as cautious as the rules (80th percentile), the 80th
percentile of the training errors is added. Suppliers with fewer than
``min_deliveries`` known deliveries stay on rules.
"""
import math
from dataclasses import dataclass
from datetime import date

from .ml import Ridge, mean
from .stats import percentile_linear

FEATURES = ["average past delay", "80th percentile of past delays", "share late", "last 3 delays",
            "last 10 delays", "deliveries known (log)"]


@dataclass
class OrderRow:
    po_id: int
    po_name: str
    partner_id: int
    ordered: date
    promised: date
    receipt: date = None       # None while not received

    @property
    def delay(self):
        return (self.receipt - self.promised).days if self.receipt else None


def known_history(rows, partner_id, day):
    """Deliveries of this supplier received before ``day``, oldest receipt first."""
    h = [r for r in rows if r.partner_id == partner_id and r.receipt is not None and r.receipt < day]
    return sorted(h, key=lambda r: (r.receipt, r.po_name))


def features(history, order, late_threshold):
    delays = [r.delay for r in history]
    return [mean(delays), percentile_linear(delays, 80), mean(d > late_threshold for d in delays),
            mean(delays[-3:]), mean(delays[-10:]), math.log(len(delays))]


class DelayModel:
    def __init__(self, alpha=1.0):
        self.ridge = Ridge(alpha)
        self.offset = 0.0

    def fit(self, X, y):
        self.ridge.fit(X, y)
        resid = [t - p for t, p in zip(y, self.ridge.predict(X))]
        self.offset = percentile_linear(resid, 80)
        return self

    def predict(self, x):
        """Delay in days (cautious, rounded up, never below 0)."""
        return max(0, int(math.ceil(self.ridge.predict_one(x) + self.offset - 1e-9)))

    def to_dict(self):
        return {"kind": "delay_ridge_p80", "features": FEATURES, "ridge": self.ridge.to_dict(), "offset": self.offset}

    @classmethod
    def from_dict(cls, d):
        m = cls()
        m.ridge = Ridge.from_dict(d["ridge"])
        m.offset = d["offset"]
        return m


def dataset(rows, first, last, params):
    """(X, y, orders) for received orders placed between first and last whose supplier had enough history."""
    X, y, orders = [], [], []
    for r in rows:
        if r.receipt is None or not (first <= r.ordered <= last):
            continue
        h = known_history(rows, r.partner_id, r.ordered)
        if len(h) < params.min_deliveries:
            continue
        X.append(features(h, r, params.late_threshold_days))
        y.append(r.delay)
        orders.append(r)
    return X, y, orders


def rules_delay(rows, order, params):
    """What rules mode uses for this order when it is placed: p80 of known delays, or the default."""
    h = known_history(rows, order.partner_id, order.ordered)
    if len(h) < params.min_deliveries:
        return params.default_delay_open
    return max(0, int(math.ceil(percentile_linear([r.delay for r in h], 80))))


def backtest(rows, params, train_first, train_end, test_start, test_end, alpha=1.0):
    """Train on orders placed and received by ``train_end``; test on orders placed in the test period."""
    # at training time, receipts after train_end are not known yet
    known = [r if r.receipt is not None and r.receipt <= train_end
             else OrderRow(r.po_id, r.po_name, r.partner_id, r.ordered, r.promised, None) for r in rows]
    X, y, _ = dataset(known, train_first, train_end, params)
    model = DelayModel(alpha).fit(X, y)
    Xt, yt, orders = dataset(rows, test_start, test_end, params)
    res = [dict(order=o, actual=t, ml=model.predict(x), rules=rules_delay(rows, o, params))
           for x, t, o in zip(Xt, yt, orders)]
    return model, len(X), res


def delay_summary(res, key):
    if not res:
        return dict(rows=0, mae=0.0, covered=0.0, late_after=0.0, avg=0.0)
    return dict(
        rows=len(res),
        mae=mean(abs(r[key] - r["actual"]) for r in res),
        covered=mean(r["actual"] <= r[key] for r in res),          # goods arrived by the predicted day
        late_after=mean(max(0, r["actual"] - r[key]) for r in res),  # days later than predicted, on average
        avg=mean(r[key] for r in res),
    )
