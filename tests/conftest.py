import os

import psycopg
import pytest
from trip_history import store
from trip_history.options import Options

OPTIONS = {
    "db_user": "car_history",
    "db_password": "made-up",
    "readers": ["reader", "nobody"],
    "car_entity": "sensor.car_data",
    "trips_entity": "sensor.car_trips",
    "statistics_entity": "sensor.car_statistics",
    "tracker_entity": "device_tracker.car",
    "charger_energy_entity": "sensor.charger_energy",
    "points_per_kwh": 1.5,
    "trip_minutes": 10,
    "trip_minutes_per_km": 1,
    "time_zone": "Europe/Paris",
}


@pytest.fixture
def admin():
    """A new database with the recorder's table, and the role and schema as ha-timescaledb makes them."""
    server = os.environ.get("TEST_DATABASE")
    if not server:
        pytest.skip("TEST_DATABASE is not set")
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS trip_history_test WITH (FORCE)")
        conn.execute("CREATE DATABASE trip_history_test")
        for role in ("car_history", "reader"):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'made-up'".encode())
    with psycopg.connect(server, dbname="trip_history_test", autocommit=True) as conn:
        conn.execute("""
            CREATE TABLE states (last_updated timestamptz NOT NULL, last_changed timestamptz NOT NULL,
                                 entity_id text NOT NULL, state text, attributes jsonb);
            CREATE INDEX ON states (entity_id, last_updated DESC);
            CREATE SCHEMA car_history AUTHORIZATION car_history;
            GRANT SELECT ON states TO car_history""")
        yield conn


@pytest.fixture
def options(admin) -> Options:
    info = admin.info
    return Options.parse({**OPTIONS, "db_host": info.host, "db_port": info.port, "db_name": info.dbname})


@pytest.fixture
def conn(options):
    from trip_history.rebuild import connect

    with connect(options) as conn:
        conn.autocommit = True
        assert store.prepare(conn, options.readers) == ["nobody"]
        yield conn
