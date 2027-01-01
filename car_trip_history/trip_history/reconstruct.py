"""Rebuild trips and outings from the readings of the car. No database, no clock: the same input gives the same result.

A trip is one drive. An outing runs from leaving home until the car is home again. Times are seconds since 1970.
"""

import bisect
import dataclasses
import itertools
import math
from collections.abc import Iterable, Sequence

EDGE = 900.0  # s: a position in the last quarter hour of a drive, and its second half, can still show where it ended
STEADY = 400.0  # s: counter rises further apart than this leave time for a drive in between
LONG_STOP = 3600.0  # s: a shorter stop at an unknown place leaves no doubt worth a flag
MIN_CHARGE_KW = 0.3  # a slower rise is the charger's own use
OUTAGE = 3600.0  # s without a counter: what it rose meanwhile does not say when
SETTLE = 900.0  # s after an outage in which the counter still catches up


@dataclasses.dataclass(frozen=True, slots=True)
class Reading:
    """A poll that brought something new. `at` is the car's own stamp, which can be much older than `seen`.

    Polls that repeat the one before are left out: without a connection they do so for days, and would seem to show
    that the car did not drive.
    """

    seen: float
    at: float
    odometer: float | None  # None: the poll did not bring it
    home: bool | None  # None: the tracker does not tell


@dataclasses.dataclass(frozen=True, slots=True)
class LoggedTrip:
    """A trip from the manufacturer's trip log."""

    start: float
    end: float
    km: float


@dataclasses.dataclass(frozen=True, slots=True)
class Habits:
    """How long a trip of a given length usually takes: for trips that are not in the log."""

    minutes: float
    minutes_per_km: float

    def duration(self, km: float) -> float:
        return (self.minutes + self.minutes_per_km * km) * 60


@dataclasses.dataclass(slots=True)
class Trip:
    """The car drove `km` from `start` to `end`. Not in the log: `start` is an estimate, as early as `earliest`."""

    earliest: float
    start: float
    end: float
    km: float
    logged_km: float
    # Of the km that are not in the log: the car's last stamp that still had the old odometer value.
    silent_from: float = math.inf

    @property
    def missing_km(self) -> float:
        return self.km - self.logged_km

    @property
    def logged(self) -> bool:
        return math.isinf(self.silent_from)


@dataclasses.dataclass(slots=True)
class Outing:
    trips: list[Trip]
    unsure: bool = False  # parked for a while where nothing tells, taken as away
    under_way: bool = False
    # Positions that show the car gone before, or home after, the trips whose km tell it.
    gone: float = math.inf
    home: float = -math.inf

    @property
    def left(self) -> float:
        return min(self.trips[0].start, self.gone) if self.trips else self.gone

    @property
    def left_earliest(self) -> float:
        return min(self.trips[0].earliest, self.left) if self.trips else self.left

    @property
    def back(self) -> float | None:
        """None: still away."""
        return None if self.under_way else max(self.trips[-1].end, self.home)

    @property
    def km(self) -> float:
        return sum(t.km for t in self.trips)

    @property
    def logged_km(self) -> float:
        return sum(t.logged_km for t in self.trips)


def find_trips(readings: Iterable[Reading], log: Sequence[LoggedTrip], habits: Habits) -> list[Trip]:
    """Date the km. Each rise of the odometer takes the logged trips that fall in it; the rest of its km is a trip that
    the log misses. Trips that overlap become one."""
    first: dict[float, float] = {}  # per odometer value: the car's stamp that brought it
    stamped: dict[float, float] = {}  # the car's last stamp that still had it
    polled: dict[float, float] = {}  # the last reading that still showed it
    top = 0
    for r in readings:
        # A lower value is an old reading that the manufacturer serves again.
        if r.odometer is None or math.floor(r.odometer) < top:
            continue
        top = math.floor(r.odometer)
        first.setdefault(top, r.at)
        stamped[top] = max(stamped.get(top, r.at), r.at)
        polled[top] = r.seen

    found: list[Trip] = []
    used: set[int] = set()
    for lo, hi in itertools.pairwise(sorted(first)):
        km, end = hi - lo, first[hi]
        # A poll during a drive still shows the old value, so the window also allows for the drive itself.
        begin = min(polled[lo], end - km / 50 * 3600, end - 60)
        inside = [
            i for i, t in enumerate(log) if i not in used and t.km > 0 and t.end > begin - 600 and t.start < end + 600
        ]
        used.update(inside)
        total = sum(log[i].km for i in inside)
        slack = max(3, 0.1 * km)  # the log and the odometer round
        scale = km / total if total and (abs(total - km) <= slack or total >= km) else 1.0
        for t in (log[i] for i in inside):
            found.append(Trip(t.start, t.start, t.end, t.km * scale, t.km * scale))
        if not inside or km - total * scale > slack:
            rest = km - total * scale
            # The car sends its position at the end of a drive, so the drive ends with the window.
            start = max(begin, end - habits.duration(rest))
            found.append(Trip(begin, start, end, rest, 0.0, min(stamped[lo], end)))

    out: list[Trip] = []
    for t in sorted(found, key=lambda t: t.start):
        if out and t.start <= out[-1].end:
            last = out[-1]
            last.earliest = min(last.earliest, t.earliest)
            last.end = max(last.end, t.end)
            last.km += t.km
            last.logged_km += t.logged_km
            last.silent_from = min(last.silent_from, t.silent_from)
        else:
            out.append(t)
    return out


def charging(counter: Iterable[tuple[float, float | None]]) -> list[tuple[float, float]]:
    """When the charger at home delivered energy, from its energy counter in kWh (None: not available)."""
    out: list[tuple[float, float]] = []
    previous: tuple[float, float] | None = None
    down: float | None = None
    settled = -math.inf
    for t, kwh in counter:
        if kwh is None:
            down = t if down is None else down
            continue
        if down is not None and t - down > OUTAGE:
            settled = t + SETTLE
        down = None
        if previous:
            before, rise = t - previous[0], kwh - previous[1]
            if rise > 0 and rise >= MIN_CHARGE_KW * before / 3600 and t > settled:
                # After a longer time it is only known that it delivered just before `t`.
                out.append((previous[0] if before <= STEADY else t - 1, t))
        previous = (t, kwh)
    return out


def find_outings(
    readings: Sequence[Reading], trips: Sequence[Trip], charges: Sequence[tuple[float, float]]
) -> list[Outing]:
    """Chain the trips: a car parked anywhere but at home between two trips is still on the same outing."""
    known: dict[float, bool] = {}
    for r in readings:
        if r.home is not None:
            known.setdefault(r.at, r.home)
    places = sorted(known.items())
    times = [t for t, _ in places]

    def parked(begin: float, since: float, until: float) -> list[tuple[float, bool]]:
        """What shows where the car was from `since`, the end of a trip that began at `begin`, to `until`."""
        i, j = bisect.bisect_left(times, since), bisect.bisect_right(times, until)
        late = max(since - EDGE, (begin + since) / 2)
        seen = places[i:j] or places[max(bisect.bisect_left(times, late), i - 1) : i]
        return sorted(seen + [(max(a, since), True) for a, b in charges if a < until and b > since])

    out: list[Outing] = []
    current: Outing | None = None  # the outing that the trip before belongs to
    begin = since = times[0] if times else -math.inf
    for trip in [*trips, None]:
        until = trip.start if trip else math.inf
        seen = parked(begin, since, until)
        at_home = [t for t, home in seen if home]
        if current and not at_home:
            if trip:
                current.trips.append(trip)
                current.unsure |= not seen and trip.start - since > LONG_STOP
            else:
                current.under_way = True
        else:
            # The odometer can come late, so positions between two trips can show an end or a start before its km.
            if current and any(t < at_home[0] for t, _ in seen):
                current.home = at_home[0]
            last_home = at_home[-1] if at_home else -math.inf
            gone = min((t for t, home in seen if not home and t > last_home), default=math.inf)
            if trip:
                current = Outing([trip], gone=gone)
                trip.earliest = min(max(trip.earliest, last_home), current.left)
                out.append(current)
            elif gone < math.inf:
                out.append(Outing([], under_way=True, gone=gone))
        if trip:
            begin, since = trip.start, trip.end
    return out
