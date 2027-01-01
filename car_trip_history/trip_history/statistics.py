"""What the car's driving statistics per day tell: the energy of an outing, and trips that are missing."""

import collections
import dataclasses
import datetime as dt
from collections.abc import Iterable, Mapping, Sequence

from .reconstruct import Outing

# A day's consumption is steadied with this many km at the month's mean: a short day says little by itself.
STEADY_KM = 80.0
LONG_DAY_KM = 150.0  # days above it, mostly motorway, are not in the month's mean
MONTH_KM = 200.0  # a month with fewer km is filled up with the mean of the month before
MISSED_KM = 15.0  # the statistics must give this much more than the trips: both round, and book trips at midnight
# Without statistics: this many km that show so long after the return, with the car at home all the time.
UNSEEN_KM = 25.0
UNSEEN_AFTER = 3600.0

# Per day: km and the kWh that the car says it consumed.
Statistics = Mapping[dt.date, tuple[float, float]]


@dataclasses.dataclass(frozen=True, slots=True)
class Gap:
    """A time of which the trips are not known. `until` None: the car is on the road."""

    start: float
    until: float | None
    km: float


class Consumption:
    """kWh per km on a day."""

    def __init__(self, statistics: Statistics) -> None:
        self.days = statistics
        self.months: dict[tuple[int, int], float] = {}
        sums: dict[tuple[int, int], list[float]] = collections.defaultdict(lambda: [0.0, 0.0])
        for day, (km, kwh) in statistics.items():
            if km <= LONG_DAY_KM:
                month = sums[day.year, day.month]
                month[0] += km
                month[1] += kwh
        mean: float | None = None
        for month in sorted(sums):
            km, kwh = sums[month]
            fill = max(MONTH_KM - km, 0.0) if mean is not None else 0.0
            if km + fill > 0:
                mean = (kwh + fill * (mean or 0.0)) / (km + fill)
                self.months[month] = mean

    def on(self, day: dt.date) -> float | None:
        """None: no statistics of the day, nor of its month or one before."""
        earlier = [m for m in self.months if m <= (day.year, day.month)]
        mean = self.months[max(earlier)] if earlier else None
        km, kwh = self.days.get(day, (0.0, 0.0))
        if mean is None:
            return kwh / km if km > 0 else None
        return (kwh + STEADY_KM * mean) / (km + STEADY_KM)


def used_points(
    trips: Iterable[tuple[float, float]], consumption: Consumption, points_per_kwh: float, tz: dt.tzinfo
) -> float | None:
    """Battery points that the (start, km) of an outing's trips took. None: not known."""
    total = 0.0
    for start, km in trips:
        rate = consumption.on(local_day(start, tz))
        if rate is None:
            return None
        total += km * rate * points_per_kwh
    return total


def local_day(t: float, tz: dt.tzinfo) -> dt.date:
    return dt.datetime.fromtimestamp(t, tz).date()


def split_gaps(
    outings: Sequence[Outing], statistics: Statistics, since: float, tz: dt.tzinfo
) -> tuple[list[Outing], list[Gap]]:
    """Take out the outings that are really several, of days on which the car had no connection.

    Their km show at once when the connection is back, and the statistics tell on which days they were driven.
    `since` is the first reading behind the outings: of that day and before, not all trips are known.
    """
    driven: dict[dt.date, float] = collections.defaultdict(float)
    for trip in (t for o in outings for t in o.trips):
        # Over midnight it counts for both days: the statistics can have it on either.
        for day in {local_day(trip.start, tz), local_day(trip.end, tz)}:
            driven[day] += trip.km
    begin = local_day(since, tz)
    short = sorted(d for d, (km, _) in statistics.items() if d > begin and km - driven[d] > MISSED_KM)
    latest = max(statistics, default=dt.date.min)

    kept: list[Outing] = []
    gaps: list[Gap] = []
    returns: list[float] = []
    for outing in outings:
        start = _gap_start(outing, returns, short, latest, tz)
        if start is None:
            kept.append(outing)
        else:
            km = outing.km
            # What is known after the gap began does not stand on its own: nothing tells what came right after it.
            while kept and kept[-1].left >= start:
                km += kept.pop().km
            while gaps and gaps[-1].start >= start:
                km += gaps.pop().km
            gaps.append(Gap(start, outing.back, km))
        if outing.back is not None:
            returns.append(outing.back)
    return kept, gaps


def _gap_start(
    outing: Outing, returns: Sequence[float], short: Sequence[dt.date], latest: dt.date, tz: dt.tzinfo
) -> float | None:
    """The last return before the missing km, or None if the outing is no gap."""
    for trip in outing.trips:
        if trip.missing_km <= MISSED_KM:
            continue
        # On the day on which the km show they are counted already: what is short there was not driven on this trip.
        first, shown = local_day(trip.silent_from, tz), local_day(trip.start, tz)
        days = [d for d in short if first <= d < shown]
        if days:
            # The km are of these days, so what came before them is known, also within the silence.
            midnight = dt.datetime.combine(days[0], dt.time(), tz).timestamp()
            return max(
                (r for r in returns if r <= max(trip.silent_from, midnight)),
                default=min(trip.silent_from, outing.left),
            )
        # The statistics are missing too. The car then never seemed away, and its km show long after its return.
        never_away = outing.gone > trip.end and len(outing.trips) == 1
        late = bool(returns) and trip.end - returns[-1] > UNSEEN_AFTER
        if latest < first and never_away and late and trip.missing_km > UNSEEN_KM:
            return returns[-1]
    return None
