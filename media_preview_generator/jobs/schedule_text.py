"""A scan's timetable as the page shows it: a time and days, read from and written to the cron line it is saved as."""

from __future__ import annotations

import re

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_SIMPLE = re.compile(r"(\d{1,2}) (\d{1,2}) \* \* (\*|[a-z]{3}(?:,[a-z]{3})*)")
_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def plan_of(kind, value):
    """``{"time", "days", "own"}``; ``own`` is the timetable of a script that is no single time a day, else None."""
    found = _SIMPLE.fullmatch(value.strip().lower()) if kind == "cron" else None
    days = list(DAYS) if found and found[3] == "*" else [d for d in DAYS if found and d in found[3].split(",")]
    if not found or int(found[1]) > 59 or int(found[2]) > 23 or not days:
        return {"time": None, "days": None, "own": value if kind == "cron" else f"every {value} minutes"}
    return {"time": f"{int(found[2]):02d}:{int(found[1]):02d}", "days": days, "own": None}


def cron_of(time, days):
    """The cron line for one time on some days."""
    found = _TIME.fullmatch(str(time))
    picked = [d for d in DAYS if d in (days if isinstance(days, list) else ())]
    if not found:
        raise ValueError("Pick a time.")
    if not picked:
        raise ValueError("Pick at least one day.")
    return f"{int(found[2])} {int(found[1])} * * {'*' if len(picked) == 7 else ','.join(picked)}"
