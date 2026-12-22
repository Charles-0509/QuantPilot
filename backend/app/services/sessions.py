"""Trading dates for completed-bar and daily valuation checks."""

from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars

ET = ZoneInfo("America/New_York")


@lru_cache(maxsize=32)
def previous_close(day: date) -> datetime | None:
    calendar = exchange_calendars.get_calendar("XNYS")
    try:
        if not calendar.is_session(day.isoformat()):
            return None
        previous = calendar.previous_session(day.isoformat())
        return calendar.session_close(previous).to_pydatetime().astimezone(ET)
    except ValueError:
        return None


@lru_cache(maxsize=128)
def trading_dates(start: date, end: date) -> tuple[date, ...]:
    calendar = exchange_calendars.get_calendar("XNYS")
    return tuple(
        stamp.date() for stamp in calendar.sessions_in_range(start.isoformat(), end.isoformat())
    )
