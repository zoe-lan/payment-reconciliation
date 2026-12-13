"""
workdays.py: working-day helpers (subscriptions).

Working day = not a weekend and not a given holiday (a fund's fund holiday, a Singapore public holiday).
Uses the numpy busday functions, which only take "datetime64[D]" dates, so dates are converted here.
"""
from datetime import date, timedelta

import numpy as np


def _d64(d) -> np.datetime64:
    return np.datetime64(d, "D")


def _holidays(holidays) -> np.ndarray:
    return np.array(sorted(holidays), dtype="datetime64[D]") if holidays else np.array([], dtype="datetime64[D]")


def business_days_between(start: date, end: date, holidays=()) -> int:
    """
    Number of working days from start to end (end excluded).
    e.g. money arrives on a Thursday, SD is the next Monday, no holidays → Thursday, Friday = 2 working days,
    i.e. "arrived 2 working days before SD".
    """
    return int(np.busday_count(_d64(start), _d64(end), holidays=_holidays(holidays)))


def add_business_days(start: date, n: int, holidays=()) -> date:
    """n working days after start (a start on a weekend / holiday first moves to the next working day)."""
    return np.busday_offset(_d64(start), n, roll="forward", holidays=_holidays(holidays)).item()


def is_business_day(d: date, holidays=()) -> bool:
    return bool(np.is_busday(_d64(d), holidays=_holidays(holidays)))


def previous_business_day(d: date, holidays=()) -> date:
    """The last working day before d (skipping weekends and holidays)."""
    day = d - timedelta(days=1)
    while not is_business_day(day, holidays):
        day -= timedelta(days=1)
    return day
