"""One run: rebuild the last weeks of the history in one transaction."""

import dataclasses
import datetime as dt
import logging
import math

import psycopg

from . import sources, store
from .options import Options
from .reconstruct import Outing, charging, find_outings, find_trips
from .statistics import Consumption, Gap, split_gaps, used_points

LOG = logging.getLogger(__name__)


class NoData(Exception):
    """The run has nothing to work with. It counts as failed, so that the alert on the last good run tells."""


# Data of the car that comes later than this changes nothing by itself.
WINDOW = dt.timedelta(days=21)
# The states are read from this long before the window, so that what happens at its start is seen whole.
LEAD = dt.timedelta(days=3)
# A rebuilt outing that began before the window and reaches this far into it: the window starts too late.
REACH = dt.timedelta(hours=1)
LOCK = 0x636172  # any number that is the same in every run


def connect(options: Options) -> psycopg.Connection:
    return psycopg.connect(
        host=options.db_host,
        port=options.db_port,
        dbname=options.db_name,
        user=options.db_user,
        password=options.db_password,
        application_name="car_trip_history",
        connect_timeout=10,
    )


def rebuild(
    conn: psycopg.Connection,
    options: Options,
    version: str,
    now: dt.datetime,
    since: dt.datetime | None = None,
) -> None:
    """Rebuild the window, from `since` if that is earlier. Without a history: everything."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        if missing := sources.without_states(conn, options):
            raise NoData(f"The database has no states of {', '.join(missing)}")
        status = store.status(conn)
        settled = now - WINDOW
        # Of outings that began before the first state nothing can be rebuilt, or only a part: they stay as they are.
        begin = sources.first_reading(conn, options)
        floor = store.last_return(conn, begin, begin - REACH) if begin else None
        # After a time without connection the window has to start before it.
        target = min(t for t in (settled, status.covered_until, since) if t) if status else None
        while True:
            start = store.last_return(conn, target) if target else None
            if floor and (start is None or start < floor):
                start = floor
            read = sources.read(conn, options, start - LEAD if start else None, now)
            if not read.readings:
                raise NoData(f"No readings of the car in the states of {options.car_entity}")
            outings, gaps, cut = _rebuilt(read, options, start)
            if cut is None or start == floor:
                break
            target = cut

        consumption = Consumption(read.statistics)
        rows, trips = [], []
        for outing in outings:
            row, its_trips = _rows(outing, consumption, options)
            rows.append(row)
            trips += its_trips
        old = store.load(conn, store.OutingRow, start)
        old_trips = store.load(conn, store.TripRow, start)
        old_gaps = store.load(conn, store.GapRow, start)
        new_gaps = [
            store.GapRow(_time(g.start), _time(g.until) if g.until is not None else None, round(g.km, 1)) for g in gaps
        ]
        # Trips refer to outings: the old ones go first, the new ones come last.
        store.replace(conn, store.TripRow, old_trips, [t for t in old_trips if t in trips])
        store.replace(conn, store.OutingRow, old, rows)
        store.replace(conn, store.TripRow, [t for t in old_trips if t in trips], trips)
        store.replace(conn, store.GapRow, old_gaps, new_gaps)
        if start:
            _refresh_energy(conn, start, consumption, options)
        store.settle(conn, store.last_return(conn, settled) or dt.datetime.min.replace(tzinfo=dt.UTC))
        stamps = [r.at for r in read.readings]
        newest = _time(max(stamps))
        store.write_status(
            conn,
            store.Status(
                version,
                now,
                status.covered_from if status and start else _time(min(stamps)),
                max(newest, status.covered_until) if status else newest,
            ),
        )
    _report(old, rows, old_gaps, new_gaps, first=status is None, tz=options.tz)


def _rebuilt(
    read: sources.Sources, options: Options, start: dt.datetime | None
) -> tuple[list[Outing], list[Gap], dt.datetime | None]:
    """The outings and gaps after `start`; or a moment to start before, if one of them is cut off there."""
    trips = find_trips(read.readings, read.log, options.habits)
    found = find_outings(read.readings, trips, charging(read.counter))
    outings, gaps = split_gaps(found, read.statistics, read.readings[0].at, options.tz)
    if start is None:
        return outings, gaps, None
    edge, reach = start.timestamp(), REACH.total_seconds()
    spans = [(o.left, o.back) for o in outings] + [(g.start, g.until) for g in gaps]
    cut = [a for a, b in spans if a < edge - reach and (b is None or b > edge + reach)]
    return (
        [o for o in outings if o.left >= edge],
        # A gap begins at a return, here of the last outing before the window: that is `start`.
        [
            dataclasses.replace(g, start=max(g.start, edge))
            for g in gaps
            if g.start >= edge - reach and (g.until is None or g.until > edge)
        ],
        _time(min(cut)) if cut else None,
    )


def _rows(outing: Outing, consumption: Consumption, options: Options) -> tuple[store.OutingRow, list[store.TripRow]]:
    left = _time(outing.left)
    trips = [
        store.TripRow(_time(t.start), _time(t.earliest), _time(t.end), round(t.km, 1), t.logged, left)
        for t in outing.trips
    ]
    # From the rows, as _refresh_energy() does later: so the energy does not change by rounding.
    used = _used([(t.started_at.timestamp(), t.km) for t in trips], consumption, options)
    row = store.OutingRow(
        left_at=left,
        back_at=_time(outing.back) if outing.back is not None else None,
        left_earliest=_time(outing.left_earliest),
        km=round(outing.km, 1),
        trips=len(outing.trips),
        km_logged=round(outing.logged_km, 1),
        used_pct=used,
        to_recharge_pct=_to_recharge(used),
        place_sure=not outing.unsure,
    )
    return row, trips


def _used(trips: list[tuple[float, float]], consumption: Consumption, options: Options) -> float | None:
    used = used_points(trips, consumption, options.points_per_kwh, options.tz)
    return None if used is None else round(used, 2)


def _to_recharge(used: float | None) -> float | None:
    """Home recharges at most a full battery, however much was charged on the way."""
    return None if used is None else min(max(used, 0.0), 100.0)


def _refresh_energy(conn: psycopg.Connection, start: dt.datetime, consumption: Consumption, options: Options) -> None:
    """The consumption of a month changes until the month is over, also for its outings before the window."""
    month = start.astimezone(options.tz).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = conn.execute(
        """SELECT o.left_at, o.used_pct, array_agg(ARRAY[extract(epoch FROM t.started_at)::float8, t.km])
        FROM car_history.outings AS o JOIN car_history.trips AS t ON t.outing = o.left_at
        WHERE o.left_at < %s AND o.back_at >= %s GROUP BY o.left_at""",
        (start, month),
    ).fetchall()
    for left, was, trips in rows:
        used = _used([(t, km) for t, km in trips], consumption, options)
        if used is not None and used != was:
            conn.execute(
                "UPDATE car_history.outings SET used_pct = %s, to_recharge_pct = %s WHERE left_at = %s",
                (used, _to_recharge(used), left),
            )


def _report(
    old: list[store.OutingRow],
    new: list[store.OutingRow],
    old_gaps: list[store.GapRow],
    new_gaps: list[store.GapRow],
    first: bool,
    tz: dt.tzinfo,
) -> None:
    """Name every outing and gap that is new, gone or changed."""
    if first:
        LOG.info("First run: %d outings, %.0f km, %d gaps", len(new), math.fsum(o.km for o in new), len(new_gaps))
        return

    def show(value: object) -> str:
        return f"{value.astimezone(tz):%Y-%m-%d %H:%M}" if isinstance(value, dt.datetime) else str(value)

    for what, was, now in (
        ("Outing", {o.left_at: o for o in old}, {o.left_at: o for o in new}),
        ("Gap", {g.from_at: g for g in old_gaps}, {g.from_at: g for g in new_gaps}),
    ):
        for at in sorted(was.keys() | now.keys()):
            a, b = was.get(at), now.get(at)
            if a == b:
                continue
            fields = [f.name for f in dataclasses.fields(a or b)]  # type: ignore[arg-type]
            if a is None or b is None:
                values = ", ".join(f"{n} {show(getattr(a or b, n))}" for n in fields[1:])
                LOG.info("%s of %s %s: %s", what, show(at), "new" if a is None else "gone", values)
            else:
                values = ", ".join(
                    f"{n} {show(getattr(a, n))} -> {show(getattr(b, n))}"
                    for n in fields
                    if getattr(a, n) != getattr(b, n)
                )
                LOG.info("%s of %s changed: %s", what, show(at), values)


def _time(t: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(round(t), dt.UTC)
