"""The tables of the history. DOCS.md describes them: they are what other programs read."""

import dataclasses
import datetime as dt
from collections.abc import Iterable, Sequence
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

SCHEMA = "car_history"

# The levels and the charges away are not filled yet.
TABLES = """
CREATE TABLE IF NOT EXISTS car_history.outings (
    left_at timestamptz PRIMARY KEY,
    back_at timestamptz,
    left_earliest timestamptz NOT NULL,
    km float8 NOT NULL,
    trips integer NOT NULL,
    km_logged float8 NOT NULL,
    used_pct float8,
    level_left float8, level_left_low float8, level_left_high float8,
    level_back float8, level_back_low float8, level_back_high float8,
    charged_away_pct float8, charged_away_pct_low float8, charged_away_pct_high float8,
    to_recharge_pct float8,
    place_sure boolean NOT NULL,
    settled boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS car_history.trips (
    started_at timestamptz PRIMARY KEY,
    started_earliest timestamptz NOT NULL,
    ended_at timestamptz NOT NULL,
    km float8 NOT NULL,
    logged boolean NOT NULL,
    outing timestamptz NOT NULL REFERENCES car_history.outings ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS trips_outing ON car_history.trips (outing);
CREATE TABLE IF NOT EXISTS car_history.gaps (
    from_at timestamptz PRIMARY KEY,
    until_at timestamptz,
    km float8 NOT NULL,
    asked integer NOT NULL DEFAULT 0,
    asked_at timestamptz,
    not_at_hyundai boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS car_history.status (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    version text NOT NULL,
    last_run timestamptz NOT NULL,
    covered_from timestamptz NOT NULL,
    covered_until timestamptz NOT NULL
);
"""


@dataclasses.dataclass(frozen=True, slots=True)
class Status:
    version: str
    last_run: dt.datetime
    covered_from: dt.datetime
    covered_until: dt.datetime


@dataclasses.dataclass(frozen=True, slots=True)
class TripRow:
    started_at: dt.datetime
    started_earliest: dt.datetime
    ended_at: dt.datetime
    km: float
    logged: bool
    outing: dt.datetime


@dataclasses.dataclass(frozen=True, slots=True)
class OutingRow:
    left_at: dt.datetime
    back_at: dt.datetime | None
    left_earliest: dt.datetime
    km: float
    trips: int
    km_logged: float
    used_pct: float | None
    to_recharge_pct: float | None
    place_sure: bool


@dataclasses.dataclass(frozen=True, slots=True)
class GapRow:
    from_at: dt.datetime
    until_at: dt.datetime | None
    km: float


def prepare(conn: psycopg.Connection, readers: Sequence[str]) -> list[str]:
    """Make the tables and let the readers in. Returns the readers that do not exist."""
    conn.execute("SET LOCAL client_min_messages = warning")
    conn.execute(TABLES.encode())
    missing = []
    for reader in readers:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (reader,)).fetchone():
            missing.append(reader)
            continue
        role = sql.Identifier(reader)
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA car_history TO {}").format(role))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA car_history TO {}").format(role))
    return missing


def status(conn: psycopg.Connection) -> Status | None:
    row = conn.execute("SELECT version, last_run, covered_from, covered_until FROM car_history.status").fetchone()
    return Status(*row) if row else None


def last_return(
    conn: psycopg.Connection, before: dt.datetime, left_before: dt.datetime | None = None
) -> dt.datetime | None:
    """The last return until `before`, or a later one of an outing that left before `left_before`."""
    row = conn.execute(
        "SELECT max(back_at) FROM car_history.outings WHERE back_at <= %s OR left_at < %s", (before, left_before)
    ).fetchone()
    return row[0] if row else None


def load[Row: (OutingRow, TripRow, GapRow)](
    conn: psycopg.Connection, kind: type[Row], since: dt.datetime | None
) -> list[Row]:
    """The rows that begin at `since` (None: all) or later."""
    table, key = _TABLE[kind]
    names = [f.name for f in dataclasses.fields(kind)]
    query = sql.SQL("SELECT {} FROM car_history.{} WHERE {} >= %s ORDER BY 1").format(
        sql.SQL(", ").join(map(sql.Identifier, names)), sql.Identifier(table), sql.Identifier(key)
    )
    with conn.cursor(row_factory=dict_row) as cursor:
        rows: Iterable[dict[str, Any]] = cursor.execute(query, (since or _EVER,)).fetchall()
    return [kind(**row) for row in rows]


def replace[Row: (OutingRow, TripRow, GapRow)](
    conn: psycopg.Connection, kind: type[Row], old: Sequence[Row], new: Sequence[Row]
) -> None:
    """Write only what differs, so that a run without news does not fill the backups."""
    table, key = _TABLE[kind]
    names = [f.name for f in dataclasses.fields(kind)]
    was = {getattr(row, key): row for row in old}
    now = {getattr(row, key): row for row in new}
    for gone in was.keys() - now.keys():
        conn.execute(
            sql.SQL("DELETE FROM car_history.{} WHERE {} = %s").format(sql.Identifier(table), sql.Identifier(key)),
            (gone,),
        )
    # A row keeps the columns that are not named here, such as how often a gap was asked for.
    upsert = sql.SQL("INSERT INTO car_history.{} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, names)),
        sql.SQL(", ").join([sql.Placeholder()] * len(names)),
        sql.Identifier(key),
        sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(n)) for n in names if n != key),
    )
    for at, row in now.items():
        if was.get(at) != row:
            conn.execute(upsert, [getattr(row, n) for n in names])


def settle(conn: psycopg.Connection, before: dt.datetime) -> None:
    conn.execute("UPDATE car_history.outings SET settled = true WHERE left_at < %s AND NOT settled", (before,))
    conn.execute("UPDATE car_history.outings SET settled = false WHERE left_at >= %s AND settled", (before,))


def write_status(conn: psycopg.Connection, new: Status) -> None:
    conn.execute(
        """INSERT INTO car_history.status (version, last_run, covered_from, covered_until) VALUES (%s, %s, %s, %s)
        ON CONFLICT (only_row) DO UPDATE SET version = EXCLUDED.version, last_run = EXCLUDED.last_run,
            covered_from = EXCLUDED.covered_from, covered_until = EXCLUDED.covered_until""",
        (new.version, new.last_run, new.covered_from, new.covered_until),
    )


_EVER = dt.datetime.min.replace(tzinfo=dt.UTC)
_TABLE: dict[type, tuple[str, str]] = {
    OutingRow: ("outings", "left_at"),
    TripRow: ("trips", "started_at"),
    GapRow: ("gaps", "from_at"),
}
