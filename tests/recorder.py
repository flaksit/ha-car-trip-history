"""Write the states that the recorder would have written of a made-up car."""

import datetime as dt
import json
from collections.abc import Mapping

import psycopg
from house import POLL, TZ, Car, Drive, at


def utc(t: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(t, dt.UTC)


def record(admin: psycopg.Connection, car: Car, until: str | None = None) -> None:
    rows = []
    last: dict[str, str] = {}

    def add(t: float, entity: str, state: str, attributes: Mapping[str, object]) -> None:
        text = json.dumps(attributes)
        if last.get(entity) != state + text:
            last[entity] = state + text
            rows.append((utc(t), utc(t), entity, state, text))

    data: dict[str, object] = {}
    heard = {r.seen: r for r in car.readings(until)}
    t = at(car.begin)
    while t <= at(until or car.end):
        if r := heard.get(t):
            stamp = f"{dt.datetime.fromtimestamp(r.at, TZ):%Y%m%d%H%M%S}"
            data = {"odometer": {"value": r.odometer}, "vehicleLocation": {"time": stamp}}
            add(t + 1, "device_tracker.car", "home" if r.home else "not_home", {"stamp": stamp})
        now = f"{dt.datetime.fromtimestamp(t, TZ):%-d %H:%M}"
        # The count makes every poll a state of its own, also one that repeats the last reading.
        add(t, "sensor.car_data", "on", {"vehicle_data": data, "count": t // POLL})
        listed = [
            {"start_time": f"{dt.datetime.fromtimestamp(x.start, TZ):%Y-%m-%dT%H:%M:%S}",
             "end_time": f"{dt.datetime.fromtimestamp(x.end, TZ):%Y-%m-%dT%H:%M:%S}", "distance": x.km}
            for x in car.log(now)[-3:]
        ]  # fmt: skip
        add(t + 2, "sensor.car_trips", str(len(listed)), {"trip_list": listed})
        days = {str(d): {"distance": km, "total_consumed": kwh * 1000} for d, (km, kwh) in car.days(now).items()}
        add(t + 2, "sensor.car_statistics", str(len(days)), days)
        t += POLL
    rows += [(utc(a), utc(a), "sensor.charger_energy", str(kwh), None) for a, kwh in car.counter()]
    with admin.cursor().copy("COPY states FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


def fetch_later(admin: psycopg.Connection, drives: list[Drive], when: str) -> None:
    """The trip log of some drives, written at `when`."""
    listed = [
        {"start_time": f"{utc(at(d.start)).astimezone(TZ):%Y-%m-%dT%H:%M:%S}",
         "end_time": f"{utc(at(d.end)).astimezone(TZ):%Y-%m-%dT%H:%M:%S}", "distance": d.km}
        for d in drives
    ]  # fmt: skip
    admin.execute(
        "INSERT INTO states VALUES (%s, %s, 'sensor.car_trips', '1', %s)",
        (utc(at(when)), utc(at(when)), json.dumps({"trip_list": listed})),
    )
