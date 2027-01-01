"""The app against a real PostgreSQL. Set TEST_DATABASE to one where it may make databases and roles."""

import dataclasses
import datetime as dt
import json
import logging
from typing import Any

import psycopg
import pytest
from house import TZ, Car, Drive, at, clock
from recorder import fetch_later, record, utc
from test_statistics import OFFLINE, WEEK
from trip_history import rebuild as module
from trip_history import sources, store
from trip_history.__main__ import main
from trip_history.options import Options
from trip_history.rebuild import NoData, rebuild

# A month: first some days without connection, later an errand every day.
LONG = Car(
    [*WEEK, *(Drive(f"{d} 10:00", f"{d} 10:30", 20, home=True) for d in range(13, 29))],
    OFFLINE,
    end="31 12:00",
)


def outings(conn: psycopg.Connection) -> list[tuple[str | None, str | None, float]]:
    return [
        (clock(o.left_at.timestamp()), clock(o.back_at.timestamp()) if o.back_at else None, o.km)
        for o in store.load(conn, store.OutingRow, None)
    ]


def gaps(conn: psycopg.Connection) -> list[tuple[str | None, str | None, float]]:
    return [
        (clock(g.from_at.timestamp()), clock(g.until_at.timestamp()) if g.until_at else None, g.km)
        for g in store.load(conn, store.GapRow, None)
    ]


def everything(conn: psycopg.Connection) -> list[list[Any]]:
    return [
        store.load(conn, store.OutingRow, None),
        store.load(conn, store.TripRow, None),
        store.load(conn, store.GapRow, None),
    ]


def test_first_run(admin, conn, options):
    record(admin, LONG)
    rebuild(conn, options, "1", utc(at("31 12:00")))
    assert outings(conn)[:2] == [("5 10:00", "5 10:30", 25), ("12 10:00", "12 10:30", 20)]
    assert len(outings(conn)) == 18
    assert gaps(conn) == [("5 10:30", "10 18:59", 160)]
    status = store.status(conn)
    assert status
    assert clock(status.covered_from.timestamp()) == "28 23:59"  # the stamp of the first poll
    assert clock(status.covered_until.timestamp()) == "31 11:59"
    outing = store.load(conn, store.OutingRow, None)[-1]
    # 20 km at 0.15 kWh per km and 1.5 points per kWh
    assert (outing.used_pct, outing.to_recharge_pct) == (4.5, 4.5)


def test_step_by_step_gives_the_same_as_all_at_once(admin, conn, options):
    """Every 6 hours a run, with what was recorded by then."""
    record(admin, LONG)
    t = at("1 06:00")
    while t <= at("31 12:00"):
        rebuild(conn, options, "1", utc(t))
        known = gaps(conn)
        assert known == ([] if t < at("10 19:00") else [("5 10:30", "10 18:59", 160)])
        t += 6 * 3600
    stepped = everything(conn)
    settled = conn.execute("SELECT count(*) FROM car_history.outings WHERE settled").fetchone()
    assert settled == (1,)
    conn.execute("TRUNCATE car_history.outings, car_history.trips, car_history.gaps, car_history.status")
    rebuild(conn, options, "1", utc(at("31 12:00")))
    assert everything(conn) == stepped


def test_a_run_without_news_writes_no_rows(admin, conn, options):
    record(admin, LONG)
    versions = "SELECT array_agg(xmin::text ORDER BY left_at) FROM car_history.outings"
    rebuild(conn, options, "1", utc(at("31 12:00")))
    before = conn.execute(versions.encode()).fetchone()
    rebuild(conn, options, "1", utc(at("31 12:05")))
    assert conn.execute(versions.encode()).fetchone() == before


def test_an_outing_under_way(admin, conn, options):
    record(admin, Car([*WEEK[:2]]), until="6 17:00")
    rebuild(conn, options, "1", utc(at("6 17:00")))
    assert outings(conn)[-1] == ("6 15:00", None, 30)


def test_a_failing_run_leaves_the_tables(admin, conn, options, monkeypatch):
    record(admin, LONG, until="15 12:00")
    rebuild(conn, options, "1", utc(at("11 12:00")))
    before = everything(conn), store.status(conn)

    def fail(*_: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(module.store, "write_status", fail)
    with pytest.raises(RuntimeError):
        rebuild(conn, options, "1", utc(at("15 12:00")))
    assert (everything(conn), store.status(conn)) == before


def test_the_log_that_comes_later_replaces_the_gap(admin, conn, options, caplog):
    caplog.set_level(logging.INFO)
    record(admin, Car(LONG.drives, LONG.offline, end=LONG.end, charges=[("7 01:00", "7 03:00")]))
    rebuild(conn, options, "1", utc(at("31 12:00")))
    assert gaps(conn)
    fetch_later(admin, WEEK[1:5], "7 12:00")
    rebuild(conn, options, "1", utc(at("31 12:05")), dt.datetime(2030, 3, 6, tzinfo=TZ))
    assert outings(conn)[:4] == [
        ("5 10:00", "5 10:30", 25),
        ("6 15:00", "6 18:40", 60),
        ("8 09:00", "8 21:00", 100),
        ("12 10:00", "12 10:30", 20),
    ]
    assert not gaps(conn)
    assert "Gap of 2030-03-05 10:30 gone" in caplog.text
    assert "Outing of 2030-03-06 15:00 new" in caplog.text


def test_a_long_outing_is_not_cut_by_the_window(admin, conn, options):
    """It began before the window and goes on in it."""
    away = [
        Drive("2 10:00", "2 11:00", 50, home=True),
        Drive("4 10:00", "4 14:00", 300, home=False),
        Drive("9 10:00", "9 11:00", 50, home=False),
        Drive("30 10:00", "30 14:00", 300, home=True),
    ]
    record(admin, Car(away, end="31 12:00"))
    for now in ("3 12:00", "5 12:00", "29 12:00"):
        rebuild(conn, options, "1", utc(at(now)))
    assert outings(conn)[-1] == ("4 10:00", None, 350)
    rebuild(conn, options, "1", utc(at("31 12:00")))
    assert outings(conn) == [("2 10:00", "2 11:00", 50), ("4 10:00", "30 14:00", 650)]


def test_what_the_states_no_longer_tell_stays(admin, conn, options):
    record(admin, LONG)
    rebuild(conn, options, "1", utc(at("31 12:00")))
    before = everything(conn), store.status(conn)
    admin.execute(
        "DELETE FROM states WHERE last_updated < %s AND entity_id <> 'sensor.charger_energy'", (utc(at("14 12:00")),)
    )
    rebuild(conn, options, "1", utc(at("31 12:00")), dt.datetime(2030, 3, 1, tzinfo=TZ))
    assert [o.left_at for o in everything(conn)[0]] == [o.left_at for o in before[0][0]]
    after = store.status(conn)
    assert after
    assert before[1]
    assert after.covered_from == before[1].covered_from


def test_the_energy_of_the_month_reaches_outings_before_the_window(admin, conn, options):
    record(admin, LONG)
    rebuild(conn, options, "1", utc(at("31 12:00")))
    conn.execute("UPDATE car_history.outings SET used_pct = 1, to_recharge_pct = 1 WHERE settled")
    rebuild(conn, options, "1", utc(at("31 12:05")))
    first = store.load(conn, store.OutingRow, None)[0]
    assert first.used_pct == first.to_recharge_pct == pytest.approx(25 * 0.15 * 1.5, abs=0.01)


def test_trips_drop_out_of_the_oldest_day_of_the_statistics(admin, conn, options):
    record(admin, LONG)
    rebuild(conn, options, "1", utc(at("30 12:00")))
    before = everything(conn)
    day = utc(at("5 12:00")).date()
    admin.execute(
        "INSERT INTO states VALUES (%s, %s, 'sensor.car_statistics', '1', %s)",
        (utc(at("30 23:00")), utc(at("30 23:00")), json.dumps({str(day): {"distance": 1, "total_consumed": 900}})),
    )
    conn.execute("TRUNCATE car_history.outings, car_history.trips, car_history.gaps, car_history.status")
    rebuild(conn, options, "1", utc(at("30 23:05")))
    assert everything(conn) == before


def test_an_outing_of_which_the_start_is_deleted_stays(admin, conn, options):
    drives = [
        Drive("2 10:00", "2 11:00", 50, home=True),
        Drive("4 10:00", "4 14:00", 300, home=False),
        Drive("9 10:00", "9 14:00", 300, home=True),
        Drive("20 10:00", "20 11:00", 50, home=True),
    ]
    record(admin, Car(drives, end="31 12:00"))
    rebuild(conn, options, "1", utc(at("31 12:00")))
    before = everything(conn)
    admin.execute(
        "DELETE FROM states WHERE last_updated < %s AND entity_id <> 'sensor.charger_energy'", (utc(at("7 12:00")),)
    )
    rebuild(conn, options, "1", utc(at("31 12:00")), dt.datetime(2030, 3, 1, tzinfo=TZ))
    assert [(o.left_at, o.km) for o in everything(conn)[0]] == [(o.left_at, o.km) for o in before[0]]


def test_a_wrong_entity_fails_the_run(admin, conn, options):
    record(admin, Car(WEEK), until="6 00:00")
    wrong = dataclasses.replace(options, tracker_entity="device_tracker.kar")
    with pytest.raises(NoData, match=r"no states of device_tracker\.kar$"):
        rebuild(conn, wrong, "1", utc(at("6 00:00")))
    assert store.status(conn) is None


def test_a_run_without_data_ends_with_an_error(admin, options, monkeypatch, caplog):
    """So the app does not report it as a good run."""
    monkeypatch.setattr("sys.argv", ["trip_history", "rebuild"])
    monkeypatch.setattr(Options, "load", lambda: options)
    monkeypatch.setattr("os.nice", lambda by: 0)
    with psycopg.connect(admin.info.dsn, password="made-up", user="car_history") as own:
        store.prepare(own, [])
    with pytest.raises(SystemExit) as end:
        main()
    assert end.value.code == 1
    assert "no states of sensor.car_data" in caplog.text


def test_rights(admin, conn, options):
    record(admin, Car(WEEK), until="2 00:00")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("DELETE FROM public.states")
    with psycopg.connect(
        host=options.db_host, port=options.db_port, dbname=options.db_name, user="reader", password="made-up"
    ) as reader:
        assert reader.execute("SELECT count(*) FROM car_history.outings").fetchone() == (0,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("DELETE FROM car_history.outings")


def test_news(admin, conn, options):
    before = sources.newest(conn, options)
    record(admin, Car(WEEK), until="2 00:00")
    after = sources.newest(conn, options)
    assert before != after == sources.newest(conn, options)
