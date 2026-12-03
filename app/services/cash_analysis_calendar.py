"""Local NSE session reference for high-screen coverage, never trading gates."""

import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from functools import lru_cache
from pathlib import Path

from .market_data_store import IST


@lru_cache(maxsize=1)
def reference():
    return json.loads((Path(__file__).resolve().parents[1] / "data/nse_cash_calendar.json").read_text())


@dataclass
class Calendar:
    closed: set
    special: dict
    known_years: set

    def session(self, day):
        return str(day) in self.special or day.weekday() < 5 and str(day) not in self.closed

    def close(self, day):
        return time.fromisoformat(self.special.get(str(day), "15:30"))

    def completed(self, now):
        now = now.astimezone(IST)
        day = now.date()
        if not self.session(day) or now.time() < self.close(day):
            day -= timedelta(days=1)
        while not self.session(day):
            day -= timedelta(days=1)
        return day

    def sessions(self, first, last):
        result = []
        while first < last:
            if self.session(first):
                result.append(first)
            first += timedelta(days=1)
        return result

    def covers(self, first, last):
        return set(range(first.year, last.year + 1)) <= self.known_years

    def token(self):
        return {
            "reference": reference()["version"],
            "closed": sorted(self.closed),
            "special": self.special,
            "known_years": sorted(self.known_years),
        }


def build(saved_dates=(), provider_payload=None):
    ref = reference()
    closed = set(saved_dates)
    special = {}
    years = {int(year) for year in ref["years"]}
    for row in ref["years"].values():
        closed.update(row["closed"])
        special.update(row["special_sessions"])
    # The saved broker response covers its fetched year, not every earlier
    # year crossed by a rolling window. The local reference supplies those.
    try:
        years.add(datetime.fromisoformat((provider_payload or {})["fetched_at"].replace("Z", "+00:00")).year)
    except (KeyError, TypeError, ValueError):
        pass
    return Calendar(closed, special, years)
