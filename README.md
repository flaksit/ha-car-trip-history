# Car Trip History

[![License](https://img.shields.io/github/license/flaksit/ha-car-trip-history)](LICENSE)

A Home Assistant app that keeps one history of a car's trips in [TimescaleDB](https://github.com/flaksit/ha-timescaledb): when the car left home, when it was back, its trips in between, their km and energy. It rebuilds them from what Home Assistant recorded, so it also knows the time before it was installed, and corrects itself when data comes late.

It is for cars of the integration [kia_uvo](https://github.com/Hyundai-Kia-Connect/kia_uvo), recorded by [ha-timescaledb-recorder](https://github.com/flaksit/ha-timescaledb-recorder).

Installation, options and tables: [documentation](car_trip_history/DOCS.md).

## Development

```bash
uv run pytest                # without TEST_DATABASE the tests with a database are skipped
uv run ruff check . && uv run ruff format --check . && uv run basedpyright
```

For all tests, start a PostgreSQL in which they may make a database and roles:

```bash
docker run -d --rm --name trip-history-test -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:55432:5432 postgres:18-alpine
TEST_DATABASE="host=127.0.0.1 port=55432 user=postgres" uv run pytest
```

This repository is public. Tests, texts and commits have made-up data only: no positions, entity names, dates or measurements of a real house or car.

The code is in `car_trip_history/trip_history`: `reconstruct.py` and `statistics.py` hold the method and know no database, `sources.py` reads the recorded states, `store.py` holds the tables, and `rebuild.py` makes a run of them.
