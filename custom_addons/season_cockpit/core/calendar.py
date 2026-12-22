"""Open-day calendar (pure Python).

An "open day" is a day the shop is open. Closed days are given as weekday
numbers (Monday = 0 ... Sunday = 6).
"""
import calendar as _cal
import math
from bisect import bisect_left
from datetime import date, timedelta

SUNDAY = 6
ONE_DAY = timedelta(days=1)


class OpenCalendar:
    def __init__(self, closed_weekdays=(SUNDAY,)):
        self.closed = frozenset(closed_weekdays)
        if len(self.closed) >= 7:
            raise ValueError("The shop must be open at least one day a week.")

    @property
    def open_per_week(self):
        return 7 - len(self.closed)

    def is_open(self, day):
        return day.weekday() not in self.closed

    def next_open(self, day):
        """``day`` itself if open, else the next open day."""
        while not self.is_open(day):
            day += ONE_DAY
        return day

    def last_open(self, day):
        """``day`` itself if open, else the previous open day."""
        while not self.is_open(day):
            day -= ONE_DAY
        return day

    def between(self, first, last):
        """Open days from ``first`` to ``last``, both included."""
        out, d = [], first
        while d <= last:
            if self.is_open(d):
                out.append(d)
            d += ONE_DAY
        return out

    def back(self, last, n):
        """The ``n`` open days ending on ``last`` (included if open), oldest first."""
        out, d = [], last
        while len(out) < n:
            if self.is_open(d):
                out.append(d)
            d -= ONE_DAY
        return out[::-1]

    def forward(self, first, n):
        """The ``n`` open days starting on ``first`` (included if open)."""
        out, d = [], first
        while len(out) < n:
            if self.is_open(d):
                out.append(d)
            d += ONE_DAY
        return out

    def open_days_in_month(self, year, month):
        last = _cal.monthrange(year, month)[1]
        return len(self.between(date(year, month, 1), date(year, month, last)))

    def open_days_for_period(self, calendar_days):
        """Open days in a period of ``calendar_days`` (rounded up): 60 days -> 52 with Sundays closed."""
        return math.ceil(calendar_days * self.open_per_week / 7)


def index_on_or_after(days, day):
    """Index of the first element of sorted ``days`` that is >= ``day`` (like pandas searchsorted)."""
    return bisect_left(days, day)


def stock_cover(stock, daily_rate):
    """Stock cover in open days, or None when nothing is expected to sell."""
    if not daily_rate or daily_rate <= 0:
        return None
    return max(stock, 0.0) / daily_rate
