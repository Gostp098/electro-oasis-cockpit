"""Statistics page: pure calculations (no Odoo import; the Odoo layer loads the rows).

Definitions (shown to the owner before coding, Phase C):
- Sales: confirmed sales orders (state sale or done) dated in the period, tax excluded
  (line subtotal, after line discounts), minus returns at their sale price.
- Units: ordered units minus returned units.
- Cost: the cost recorded on the stock valuation of each delivery; units with no
  recorded cost (not delivered by the as-of date, or no valuation) use today's product
  cost and make the margin "estimated". Cost 0 or missing: "cost missing", left out of
  margin rankings.
- Margin = sales - cost. Margin rate = margin / sales x 100.
- Missed sales (stock-outs): open days that started with no stock x average units sold
  per open day on in-stock open days of the same period x average sale price; only with
  at least MIN_IN_STOCK_DAYS in-stock open days. Seasonal products: in-season and
  off-season days separately. An estimate, not an accounting loss.
"""
from dataclasses import dataclass, field
from datetime import date, timedelta

MIN_IN_STOCK_DAYS = 20
TOP = 5
# Statistics display only (not used by the alerts): share of late deliveries
OFTEN_LATE_PCT = 50.0
SOMETIMES_LATE_PCT = 20.0
LATE_RANK = {"often": 0, "sometimes": 1, "reliable": 2, "uncertain": 3}


def lateness_level(late_pct, uncertain):
    """'often' / 'sometimes' / 'reliable', or 'uncertain' when there are too few deliveries."""
    if uncertain:
        return "uncertain"
    if late_pct >= OFTEN_LATE_PCT:
        return "often"
    if late_pct >= SOMETIMES_LATE_PCT:
        return "sometimes"
    return "reliable"


def shift_year(day, years=-1):
    """Same day one year earlier (29 February -> 28 February)."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def add_months(day, months):
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    for d in (day.day, 30, 29, 28):
        try:
            return date(year, month, d)
        except ValueError:
            continue


def period_bounds(kind, as_of, date_from=None, date_to=None):
    """(first day, last day) of the period; it never ends after the as-of date."""
    if kind == "month":
        return as_of.replace(day=1), as_of
    if kind in ("3m", "12m"):
        months = 3 if kind == "3m" else 12
        return add_months(as_of, -months) + timedelta(days=1), as_of
    end = min(date_to or as_of, as_of)
    start = date_from or end.replace(day=1)
    if start > end:
        start = end
    return start, end


def change_pct(now, before):
    """Change from last year in %, or None when last year is 0 or unknown."""
    if before is None or not before:
        return None
    return (now - before) / abs(before) * 100.0


@dataclass
class SaleLine:
    line_id: int
    product_id: int
    day: date
    ordered: float          # units ordered on the line
    subtotal: float         # tax excluded, after line discount
    returned: float         # units returned (done moves back from the customer)
    layer_cost: float       # recorded cost of the done moves (deliveries minus returns)
    unvalued_qty: float     # units of done moves with no recorded cost (net of returns)
    delivered: float        # units delivered minus returned, by the as-of date
    std_cost: float         # today's product cost, for units with no recorded cost

    @property
    def units(self):
        return self.ordered - self.returned

    @property
    def sales(self):
        if not self.ordered:
            return 0.0
        return self.subtotal * self.units / self.ordered

    @property
    def pending(self):
        """Units sold but not delivered by the as-of date: no recorded cost yet."""
        return max(0.0, self.units - self.delivered)

    @property
    def estimated(self):
        return bool(self.unvalued_qty > 1e-9 or self.pending > 1e-9)

    @property
    def cost(self):
        return self.layer_cost + self.std_cost * (self.unvalued_qty + self.pending)

    @property
    def cost_missing(self):
        return self.units > 0 and self.cost <= 1e-9

    @property
    def loss(self):
        """Money lost on this line when sold below cost (0 otherwise)."""
        if self.cost_missing:
            return 0.0
        return max(0.0, self.cost - self.sales)


@dataclass
class ProductTotal:
    product_id: int
    sales: float = 0.0
    units: float = 0.0
    cost: float = 0.0
    estimated: bool = False
    cost_missing: bool = False
    loss: float = 0.0
    loss_units: float = 0.0
    line_ids: list = field(default_factory=list)
    loss_line_ids: list = field(default_factory=list)

    @property
    def margin(self):
        return self.sales - self.cost

    @property
    def margin_rate(self):
        return self.margin / self.sales * 100.0 if self.sales else None


def by_product(lines):
    """{product_id: ProductTotal} from SaleLine rows."""
    out = {}
    for ln in lines:
        t = out.setdefault(ln.product_id, ProductTotal(ln.product_id))
        t.sales += ln.sales
        t.units += ln.units
        t.cost += ln.cost
        t.estimated = t.estimated or ln.estimated
        t.cost_missing = t.cost_missing or ln.cost_missing
        t.line_ids.append(ln.line_id)
        if ln.loss > 1e-9:
            t.loss += ln.loss
            t.loss_units += ln.units
            t.loss_line_ids.append(ln.line_id)
    return out


def summary(lines):
    totals = by_product(lines).values()
    known = [t for t in totals if not t.cost_missing]
    sales = sum(t.sales for t in totals)
    return {
        "sales": sales,
        "units": sum(t.units for t in totals),
        "margin": sum(t.margin for t in known),       # products with a missing cost are left out
        "margin_sales": sum(t.sales for t in known),
        "estimated": any(t.estimated for t in known),
        "cost_missing": sum(1 for t in totals if t.cost_missing),
    }


RANK_KEYS = {"margin": lambda t: t.margin, "sales": lambda t: t.sales, "units": lambda t: t.units}


def heroes(totals, rank_by="margin", top=TOP):
    """Best products. Ranking by margin leaves out products whose cost is missing."""
    key = RANK_KEYS.get(rank_by, RANK_KEYS["margin"])
    rows = [t for t in totals.values() if t.units > 0 and (rank_by != "margin" or not t.cost_missing)]
    rows.sort(key=lambda t: (-key(t), t.product_id))
    return rows[:top]


def below_cost(totals, top=TOP):
    rows = [t for t in totals.values() if t.loss > 1e-9]
    rows.sort(key=lambda t: (-t.loss, t.product_id))
    return rows[:top]


def lowest_margins(totals, top=TOP):
    rows = [t for t in totals.values() if t.sales > 0 and not t.cost_missing]
    rows.sort(key=lambda t: (t.margin_rate, t.product_id))
    return rows[:top]


@dataclass
class MissedSales:
    product_id: int
    out_days: int           # open days that started with no stock
    in_days: int            # open days that started with stock
    rate: float             # units sold per in-stock open day
    units: float
    amount: float
    price: float


def missed_sales(product_id, start, end, stock_before, moves_by_day, sales_by_day, is_open, price,
                 first_day=None, in_season=None, min_in_days=MIN_IN_STOCK_DAYS):
    """Estimated missed sales of one product over [start, end], or None if not sound.

    ``stock_before``: stock at the end of the day before ``start``.
    ``moves_by_day``: {day: net stock change}; ``sales_by_day``: {day: units sold}.
    Days before the product's first stock move (``first_day``) are not counted.
    ``in_season(day)``: for a seasonal product, in-season and off-season days are estimated
    separately (a winter day out of stock is not priced at the summer rate). A part with fewer
    than ``min_in_days`` in-stock open days is left out.
    """
    groups = {}                     # True/False (in season) -> [out days, in days, units sold on in days]
    stock = stock_before
    day = start
    while day <= end:
        opening = stock
        if is_open(day) and (first_day is None or day >= first_day):
            g = groups.setdefault(bool(in_season(day)) if in_season else True, [0, 0, 0.0])
            if opening <= 1e-9:
                g[0] += 1
            else:
                g[1] += 1
                g[2] += sales_by_day.get(day, 0.0)
        stock = opening + moves_by_day.get(day, 0.0)
        day += timedelta(days=1)
    if price <= 0:
        return None
    out_days = in_days = 0
    units = 0.0
    for out_g, in_g, sold_g in groups.values():
        if out_g and in_g >= min_in_days and sold_g > 0:
            out_days += out_g
            in_days += in_g
            units += sold_g / in_g * out_g
    if not out_days or units <= 0:
        return None
    return MissedSales(product_id, out_days, in_days, units / out_days, units, units * price, price)


def months_between(start, end):
    """[(year, month)] covered by [start, end]."""
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out
