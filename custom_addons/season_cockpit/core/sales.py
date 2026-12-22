"""Expected sales per product.

``ExpectedSales`` is the interface; ``RuleSales`` is the rules-mode
implementation. An ML implementation can be added later with the same
interface (``forecast`` returning a ``SalesForecast``).
"""
from abc import ABC, abstractmethod
from datetime import timedelta

from .calendar import index_on_or_after
from .stats import clip

YEAR = timedelta(days=364)     # 52 weeks: same weekday last year
TREND_DAYS = 28
TREND_MIN, TREND_MAX = 0.5, 2.0
HISTORY_MIN_LY_INDEX = 30      # replay_alerts.expected_daily: ly_i < 30 -> not enough history
HISTORY_WINDOW = 18            # replay_alerts.expected_daily: next 18 open days of last year


class SalesForecast(ABC):
    """Expected sales of one product, known at the as-of date."""
    method = None   # 'rule_history' | 'rule_starter' | 'ml'
    trend = 1.0

    @abstractmethod
    def rate(self, day):
        """Expected units on open day ``day`` (used by the day-by-day projection)."""

    @abstractmethod
    def total(self, days):
        """Expected units over the open days ``days`` (longer windows)."""


class ExpectedSales(ABC):
    @abstractmethod
    def forecast(self, product, cal, as_of):
        """Return a ``SalesForecast`` or None when there is nothing to base it on."""


# ---------------------------------------------------------------------------
class HistoryForecast(SalesForecast):
    """Last year's sales in the same weeks x recent trend (replay_alerts.expected_daily)."""
    method = "rule_history"

    def __init__(self, daily, trend, sales, base_mean, used_fallback):
        self._daily = daily
        self.trend = trend
        self._sales = sales
        self.base_mean = base_mean
        self.used_fallback = used_fallback

    def rate(self, day):
        return self._daily

    def total(self, days):
        return sum(self._sales.get(d - YEAR, 0.0) for d in days) * self.trend


class StarterForecast(SalesForecast):
    """Owner's monthly estimates spread over the open days of each month."""
    method = "rule_starter"

    def __init__(self, product, cal, trend=1.0, corrected=False):
        self._p = product
        self._cal = cal
        self.trend = trend
        self.corrected = corrected

    def base_rate(self, day):
        p = self._p
        if p.season is None:
            units = p.est_season or p.est_off or 0.0
        elif p.season.contains(day):
            units = p.est_season or 0.0
        else:
            units = p.est_off or 0.0
        return units / self._cal.open_days_in_month(day.year, day.month)

    def rate(self, day):
        return self.base_rate(day) * self.trend

    def total(self, days):
        return sum(self.rate(d) for d in days)


class RuleSales(ExpectedSales):
    """Chooses the method per product: history if ~13 months exist, else starter estimate, else nothing."""

    def history_days(self, product, cal, as_of):
        if product.history_start is None:
            return []
        return cal.between(cal.next_open(product.history_start), cal.last_open(as_of))

    def history_forecast(self, product, cal, as_of):
        days = self.history_days(product, cal, as_of)
        if not days:
            return None
        i = len(days) - 1
        t = days[i]
        ly_i = index_on_or_after(days, t - YEAR)
        if ly_i < HISTORY_MIN_LY_INDEX or i < TREND_DAYS:
            return None
        s = product.sales
        win = [s.get(d, 0.0) for d in days[ly_i + 1: ly_i + 1 + HISTORY_WINDOW]]
        cur = sum(s.get(d, 0.0) for d in days[i - TREND_DAYS + 1: i + 1])
        ly = sum(s.get(d, 0.0) for d in days[ly_i - TREND_DAYS + 1: ly_i + 1])
        trend = float(clip((cur + 1) / (ly + 1), TREND_MIN, TREND_MAX))
        base_mean = sum(win) / len(win) if win else 0.0
        e = base_mean * trend
        fallback = False
        if e == 0:
            e = cur / TREND_DAYS
            fallback = True
        return HistoryForecast(e, trend, s, base_mean, fallback)

    def starter_forecast(self, product, cal, as_of):
        if not product.has_estimate:
            return None
        f = StarterForecast(product, cal)
        days = self.history_days(product, cal, as_of)
        if len(days) >= TREND_DAYS:
            last = days[-TREND_DAYS:]
            actual = sum(product.sales.get(d, 0.0) for d in last)
            estimated = sum(f.base_rate(d) for d in last)
            f.trend = float(clip((actual + 1) / (estimated + 1), TREND_MIN, TREND_MAX))
            f.corrected = True
            f.actual_28, f.estimated_28 = actual, estimated
        return f

    def forecast(self, product, cal, as_of):
        return self.history_forecast(product, cal, as_of) or self.starter_forecast(product, cal, as_of)
