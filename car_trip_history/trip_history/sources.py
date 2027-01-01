"""Read what Home Assistant recorded: the table `states` of ha-timescaledb-recorder."""

import bisect
import dataclasses
import datetime as dt
from typing import Any

import psycopg

from .options import Options
from .reconstruct import LoggedTrip, Reading

UNKNOWN = ("unavailable", "unknown", "")
# The tracker's state is written just after the reading that it is made from.
TRACKER_LAG = 30.0
# The statistics serve the month of an outing and the months before that fill it up. Every state holds many days.
STATISTICS_BACK = dt.timedelta(days=400)


@dataclasses.dataclass(frozen=True, slots=True)
class Sources:
    readings: list[Reading]
    log: list[LoggedTrip]
    statistics: dict[dt.date, tuple[float, float]]
    counter: list[tuple[float, float | None]]


def newest(conn: psycopg.Connection, options: Options) -> tuple[Any, ...]:
    """Something that changes when there is new data of the car."""
    entities = (options.car_entity, options.trips_entity, options.statistics_entity, options.tracker_entity)
    return tuple(
        row[0] if row else None
        for row in (
            conn.execute(
                "SELECT last_updated FROM public.states WHERE entity_id = %s ORDER BY last_updated DESC LIMIT 1",
                (entity,),
            ).fetchone()
            for entity in entities
        )
    )


def without_states(conn: psycopg.Connection, options: Options) -> list[str]:
    """The entities of the options that the database does not have, as when a name is wrong."""
    entities = [options.car_entity, options.trips_entity, options.statistics_entity, options.tracker_entity]
    if options.charger_energy_entity:
        entities.append(options.charger_energy_entity)
    rows = conn.execute(
        """SELECT e FROM unnest(%s::text[]) AS e
        WHERE NOT EXISTS (SELECT 1 FROM public.states WHERE entity_id = e)""",
        (entities,),
    ).fetchall()
    return [row[0] for row in rows]


def first_reading(conn: psycopg.Connection, options: Options) -> dt.datetime | None:
    row = conn.execute(
        "SELECT min(last_updated) FROM public.states WHERE entity_id = %s", (options.car_entity,)
    ).fetchone()
    return row[0] if row else None


def read(conn: psycopg.Connection, options: Options, since: dt.datetime | None, until: dt.datetime) -> Sources:
    """The states from `since` (None: the first) to `until`, and for each entity the last one before."""
    return Sources(
        _readings(conn, options, since, until),
        _log(conn, options, since, until),
        _statistics(conn, options, since, until),
        _counter(conn, options, since, until),
    )


def _states(
    conn: psycopg.Connection,
    entity: str,
    columns: str,
    since: dt.datetime | None,
    until: dt.datetime,
    before: str = "true",
) -> list[tuple[Any, ...]]:
    """`before` is the condition for the last state before `since`."""
    # Constants of this module, no input.
    query = f"""
        (SELECT extract(epoch FROM last_updated)::float8, state, {columns} FROM public.states
         WHERE entity_id = %(entity)s AND last_updated < %(since)s AND {before}
         ORDER BY last_updated DESC LIMIT 1)
        UNION ALL
        (SELECT extract(epoch FROM last_updated)::float8, state, {columns} FROM public.states
         WHERE entity_id = %(entity)s AND last_updated >= %(since)s AND last_updated <= %(until)s
         ORDER BY last_updated)"""
    values = {"entity": entity, "since": since or dt.datetime.min.replace(tzinfo=dt.UTC), "until": until}
    return conn.execute(query.encode(), values).fetchall()


def _readings(
    conn: psycopg.Connection, options: Options, since: dt.datetime | None, until: dt.datetime
) -> list[Reading]:
    data = "attributes->'vehicle_data'"
    rows = _states(
        conn,
        options.car_entity,
        f"md5(({data})::text), {data}->'odometer'->>'value', {data}->'vehicleLocation'->>'time'",
        since,
        until,
        before=f"{data} ? 'odometer'",
    )
    tracker = _states(conn, options.tracker_entity, "1", since, until)
    times = [row[0] for row in tracker]
    out: list[Reading] = []
    previous = None
    for seen, state, digest, odometer, stamp in rows:
        if digest == previous:
            continue
        previous = digest
        if state in UNKNOWN or not stamp:
            continue
        # A reading that wakes the car stamps the position in UTC and has no odometer, one from the
        # manufacturer's server stamps it in local time.
        zone = options.tz if odometer is not None else dt.UTC
        at = dt.datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=zone).timestamp()
        i = bisect.bisect_right(times, seen + TRACKER_LAG) - 1
        place = tracker[i][1] if i >= 0 else None
        home = None if place is None or place in UNKNOWN else place == "home"
        out.append(Reading(seen, min(at, seen), _number(odometer), home))
    return out


def _log(conn: psycopg.Connection, options: Options, since: dt.datetime | None, until: dt.datetime) -> list[LoggedTrip]:
    trips: dict[str, LoggedTrip] = {}
    for _, _, listed in _states(conn, options.trips_entity, "attributes->'trip_list'", since, until):
        for trip in listed or []:
            if "start_time" in trip and "end_time" in trip:
                start, end = (
                    dt.datetime.fromisoformat(trip[key]).replace(tzinfo=options.tz).timestamp()
                    for key in ("start_time", "end_time")
                )
                trips[trip["start_time"]] = LoggedTrip(start, end, float(trip.get("distance") or 0))
    return sorted(trips.values(), key=lambda t: t.start)


def _statistics(
    conn: psycopg.Connection, options: Options, since: dt.datetime | None, until: dt.datetime
) -> dict[dt.date, tuple[float, float]]:
    # A day is in many states, and its km grow as trips come in; so one state per day will do. The most km count, not
    # the last ones: the car lists some weeks, and from the oldest day in that list trips already drop out.
    rows = conn.execute(
        """
        SELECT DISTINCT ON (day) day::date, (v->>'distance')::float8, (v->>'total_consumed')::float8 / 1000
        FROM (SELECT DISTINCT ON (date_trunc('day', last_updated)) last_updated, attributes FROM public.states
              WHERE entity_id = %(entity)s AND state NOT IN ('unavailable', 'unknown')
              AND last_updated > %(since)s AND last_updated <= %(until)s
              ORDER BY date_trunc('day', last_updated), last_updated DESC) AS s,
             jsonb_each(attributes) AS days(day, v)
        WHERE day ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND v ? 'distance' AND v ? 'total_consumed'
        ORDER BY day, (v->>'distance')::float8 DESC, last_updated DESC""",
        {
            "entity": options.statistics_entity,
            "since": since - STATISTICS_BACK if since else dt.datetime.min.replace(tzinfo=dt.UTC),
            "until": until,
        },
    ).fetchall()
    return {day: (km, kwh) for day, km, kwh in rows if km is not None and kwh is not None}


def _counter(
    conn: psycopg.Connection, options: Options, since: dt.datetime | None, until: dt.datetime
) -> list[tuple[float, float | None]]:
    if options.charger_energy_entity is None:
        return []
    rows = _states(conn, options.charger_energy_entity, "1", since, until)
    return [(t, _number(state)) for t, state, _ in rows]


def _number(text: str | None) -> float | None:
    try:
        return float(text) if text is not None else None
    except ValueError:
        return None
