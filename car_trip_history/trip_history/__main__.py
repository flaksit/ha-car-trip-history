"""python3 -m trip_history                       the app: rebuild at each news of the car, and every night
python3 -m trip_history rebuild [YYYY-MM-DD]  one run, from that day if given"""

import datetime as dt
import logging
import os
import subprocess
import sys
import time

import psycopg

from . import publish, sources, store
from .options import Options
from .rebuild import NoData, connect, rebuild

LOG = logging.getLogger("trip_history")
WAIT = 300  # s between two looks at the database


def run(options: Options, since: dt.date | None) -> None:
    begin = dt.datetime.combine(since, dt.time(), options.tz) if since else None
    with connect(options) as conn:
        try:
            rebuild(conn, options, os.environ.get("APP_VERSION", "dev"), dt.datetime.now(dt.UTC), begin)
        except NoData as error:
            LOG.error("%s", error)
            sys.exit(1)


def watch(options: Options) -> None:
    done: object = None
    prepared = False
    while True:
        try:
            with connect(options) as conn:
                if not prepared:
                    for reader in store.prepare(conn, options.readers):
                        LOG.warning("No role %s in the database: it can't read the history", reader)
                    prepared = True
                # The day is part of it, so there is a run every night too.
                news = (dt.datetime.now(options.tz).date(), sources.newest(conn, options))
        except psycopg.Error as error:
            LOG.error("The database does not answer, next try in %d min: %s", WAIT // 60, error)
        else:
            # In a process of its own, so that its memory is free again afterwards.
            if (
                news != done
                and subprocess.run([sys.executable, "-m", "trip_history", "rebuild"], check=False).returncode == 0
            ):
                done = news
                publish.last_run(dt.datetime.now(dt.UTC))
        time.sleep(WAIT)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    os.nice(10)  # it can wait for anything else on the machine
    options = Options.load()
    match sys.argv[1:]:
        case []:
            LOG.info("Car Trip History %s, time zone %s", os.environ.get("APP_VERSION", "dev"), options.tz)
            watch(options)
        case ["rebuild"]:
            run(options, None)
        case ["rebuild", day]:
            run(options, dt.date.fromisoformat(day))
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main()
