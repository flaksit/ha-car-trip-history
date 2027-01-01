"""A made-up car: a test says what it did, and gets the readings that Home Assistant would have."""

import dataclasses
import datetime as dt
import zoneinfo

from trip_history.reconstruct import Habits, LoggedTrip, Outing, Reading, charging, find_outings, find_trips
from trip_history.statistics import Gap, split_gaps

TZ = zoneinfo.ZoneInfo("Europe/Paris")
HABITS = Habits(10, 1)
POLL = 900.0


def at(text: str) -> float:
    """'5 14:30' is the 5th of March 2030, a Tuesday, local time."""
    day, clock = text.split()
    hour, minute = map(int, clock.split(":"))
    return dt.datetime(2030, 3, int(day), hour, minute, tzinfo=TZ).timestamp()


def clock(t: float | None) -> str | None:
    return None if t is None else f"{dt.datetime.fromtimestamp(t, TZ):%-d %H:%M}"


@dataclasses.dataclass
class Drive:
    start: str
    end: str
    km: int
    home: bool  # where it ends
    logged: bool = True  # the trip log has it


@dataclasses.dataclass
class Car:
    """Polled every 15 minutes. While it is offline every poll brings the last reading again."""

    drives: list[Drive]
    offline: tuple[str, str] | None = None
    begin: str = "1 00:00"
    end: str = "20 00:00"
    charges: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    statistics: bool = True

    def readings(self, now: str | None = None) -> list[Reading]:
        out: list[Reading] = []
        t = at(self.begin)
        until = at(now or self.end)
        while t <= until:
            if not (self.offline and at(self.offline[0]) <= t < at(self.offline[1])):
                out.append(self._reading(t))
            t += POLL
        return out

    def _reading(self, t: float) -> Reading:
        km, home, stamp = 1000, True, t - 60
        for d in self.drives:
            if at(d.end) <= stamp:
                km, home = km + d.km, d.home
            elif at(d.start) <= stamp:  # on the road the server has the position, and the odometer of before
                home = False
        return Reading(t, stamp, km, home)

    def log(self, now: str | None = None) -> list[LoggedTrip]:
        """Trips of a time without connection are never fetched."""
        until = at(now or self.end)
        return [
            LoggedTrip(at(d.start), at(d.end), d.km)
            for d in self.drives
            if d.logged and at(d.end) <= until and not self._hidden(at(d.end))
        ]

    def _hidden(self, t: float) -> bool:
        return self.offline is not None and at(self.offline[0]) <= t < at(self.offline[1])

    def days(self, now: str | None = None) -> dict[dt.date, tuple[float, float]]:
        """What the statistics say by `now`: of a time without connection all at once, afterwards."""
        out: dict[dt.date, tuple[float, float]] = {}
        until = at(now or self.end)
        if not self.statistics:
            return out
        for d in self.drives:
            known = at(self.offline[1]) if self.offline and self._hidden(at(d.end)) else at(d.end)
            if known <= until:
                day = dt.datetime.fromtimestamp(at(d.start), TZ).date()
                km, kwh = out.get(day, (0.0, 0.0))
                out[day] = (km + d.km, kwh + d.km * 0.15)
        return out

    def counter(self) -> list[tuple[float, float | None]]:
        out: list[tuple[float, float | None]] = [(at(self.begin), 50.0)]
        kwh = 50.0
        for start, end in self.charges:
            t = at(start)
            out.append((t, kwh))
            while t < at(end):
                t += 300
                kwh += 0.5
                out.append((t, kwh))
        return out


def history(car: Car, now: str | None = None) -> tuple[list[Outing], list[Gap]]:
    readings = car.readings(now)
    outings = find_outings(readings, find_trips(readings, car.log(now), HABITS), charging(car.counter()))
    return split_gaps(outings, car.days(now), readings[0].at, TZ)


def shown(outings: list[Outing]) -> list[tuple[str | None, str | None, float]]:
    return [(clock(o.left), clock(o.back), round(o.km, 1)) for o in outings]
