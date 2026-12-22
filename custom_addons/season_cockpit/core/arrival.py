"""Expected arrival of supplier orders.

``ExpectedArrival`` is the interface; ``RuleArrival`` is the rules-mode
implementation (80th percentile of past delays). ML can be added later as
another implementation.
"""
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta

from .stats import percentile_linear


@dataclass
class DelayInfo:
    days: int
    deliveries: int
    low_confidence: bool
    source: str          # 'p80' | 'default_open' | 'default_orderby'


@dataclass
class ArrivalInfo:
    date: object
    delay: DelayInfo


class ExpectedArrival(ABC):
    @abstractmethod
    def usual_delay(self, partner_id, as_of):
        """Usual delay (days after the promised date) for open orders of this supplier."""

    @abstractmethod
    def order_by_delay(self, partner_id, lead_time, as_of):
        """Delay to add to the lead time when computing an order-by date."""

    def arrival(self, line, as_of, cal):
        """Expected arrival of an open line: promised + usual delay, not before tomorrow, on an open day."""
        d = self.usual_delay(line.partner_id, as_of)
        when = line.promised + timedelta(days=d.days)
        when = cal.next_open(max(when, as_of + timedelta(days=1)))
        return ArrivalInfo(when, d)


class RuleArrival(ExpectedArrival):
    def __init__(self, deliveries, params):
        self.params = params
        self._by_partner = {}
        for dv in deliveries:
            self._by_partner.setdefault(dv.partner_id, []).append(dv)

    def history(self, partner_id, as_of):
        """Deliveries of this supplier received by the as-of date, oldest receipt first."""
        rows = [d for d in self._by_partner.get(partner_id, []) if d.receipt <= as_of]
        return sorted(rows, key=lambda d: (d.receipt, d.po_name))

    def p80(self, partner_id, as_of):
        h = self.history(partner_id, as_of)
        if len(h) < self.params.min_deliveries:
            return None, len(h)
        return max(0, int(math.ceil(percentile_linear([d.delay for d in h], 80)))), len(h)

    def usual_delay(self, partner_id, as_of):
        days, n = self.p80(partner_id, as_of)
        if days is None:
            return DelayInfo(self.params.default_delay_open, n, True, "default_open")
        return DelayInfo(days, n, False, "p80")

    def order_by_delay(self, partner_id, lead_time, as_of):
        days, n = self.p80(partner_id, as_of)
        if days is None:
            pct = self.params.default_delay_orderby_pct / 100
            return DelayInfo(int(math.ceil(pct * lead_time)), n, True, "default_orderby")
        return DelayInfo(days, n, False, "p80")
