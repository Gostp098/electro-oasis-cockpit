"""Plain data passed from the Odoo layer to the calculation (no Odoo objects)."""
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple


@dataclass
class Params:
    as_of: date
    horizon_days: int = 14
    closed_weekdays: Tuple[int, ...] = (6,)
    dead_factor: float = 1.5
    dead_period_days: int = 60
    late_threshold_days: int = 3
    min_deliveries: int = 5
    default_delay_open: int = 3
    default_delay_orderby_pct: float = 25.0
    drop_points: float = 25.0
    drop_window: int = 10
    orderby_window_days: int = 7
    order_cover_open_days: int = 48


@dataclass
class Season:
    """Season months, e.g. 5..9 (May-September) or 11..2 (November-February)."""
    start_month: int
    end_month: int

    def months(self):
        m, out = self.start_month, []
        while True:
            out.append(m)
            if m == self.end_month:
                return out
            m = m % 12 + 1

    def contains(self, day):
        return day.month in self.months()

    def next_start(self, after):
        """First day of the next season start strictly after ``after``."""
        start = date(after.year, self.start_month, 1)
        if start <= after:
            start = date(after.year + 1, self.start_month, 1)
        return start


@dataclass
class SupplierLine:
    id: int
    partner_id: int
    partner_name: str
    delay: int              # lead time in days (product.supplierinfo.delay)
    min_qty: float
    price: float
    sequence: int = 10


@dataclass
class OpenLine:
    """Quantity still on order at the end of the as-of day."""
    line_id: int
    po_id: int
    po_name: str
    partner_id: int
    partner_name: str
    product_id: int
    qty: float
    promised: date
    ordered: date


@dataclass
class Delivery:
    """One past purchase order: promised date and first receipt date."""
    po_id: int
    po_name: str
    partner_id: int
    promised: date
    receipt: date

    @property
    def delay(self):
        return (self.receipt - self.promised).days


@dataclass
class Product:
    id: int
    code: str
    name: str
    price: float
    cost: float
    stock: float
    season: Optional[Season] = None
    history_start: Optional[date] = None      # first done stock move
    sales: Dict[date, float] = field(default_factory=dict)
    est_season: Optional[float] = None         # units in a season month (or any month if all-year)
    est_off: Optional[float] = None            # units in an off-season month
    suppliers: List[SupplierLine] = field(default_factory=list)
    open_lines: List[OpenLine] = field(default_factory=list)

    @property
    def label(self):
        return self.name

    @property
    def on_order(self):
        return sum(l.qty for l in self.open_lines)

    @property
    def has_estimate(self):
        return bool(self.est_season) or bool(self.est_off)


@dataclass
class AlertResult:
    key: str
    type: str                      # stockout | orderby | dead_stock | supplier_drop | data_quality
    severity: str                  # low | medium | high
    product_id: Optional[int] = None
    partner_id: Optional[int] = None
    po_id: Optional[int] = None
    supplierinfo_id: Optional[int] = None
    method: Optional[str] = None   # rule_starter | rule_history | ml
    score: float = 0.0
    low_confidence: bool = False
    date_run_out: Optional[date] = None
    date_order_by: Optional[date] = None
    suggested_partner_id: Optional[int] = None
    suggested_qty: Optional[float] = None
    model_version: Optional[str] = None     # empty for rules
    data: dict = field(default_factory=dict)   # numbers for the explanation
