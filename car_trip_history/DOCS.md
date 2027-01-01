# Car Trip History

The app rebuilds the trips of a car from the states that Home Assistant recorded in TimescaleDB, and writes them to tables of its own in the schema `car_history`. Dashboards and other programs read them there.

- A **trip** is one drive, from setting off until the car is parked. Drives that overlap in the data count as one.
- An **outing** runs from leaving home until the car is home again, with all trips and stops in between.
- A **gap** is a time of which the trips are not known, because the car had no connection.

## Installation

You need:

- The integration [kia_uvo](https://github.com/Hyundai-Kia-Connect/kia_uvo) with a sensor that holds the trips of a day, and one with the driving statistics per day.
- [ha-timescaledb-recorder](https://github.com/flaksit/ha-timescaledb-recorder), which writes these states to the database.
- A database with the role `car_history` and a schema of the same name. The [TimescaleDB app](https://github.com/flaksit/ha-timescaledb) from version 1.2.0 on makes them: turn on *Enable Car Trip History Role* in its configuration and restart it. Its log then shows the password.

Then:

1. Add the repository `https://github.com/flaksit/ha-car-trip-history` to the app store and install *Car Trip History*.
2. Fill in the password and the entities in the configuration.
3. Start the app. The log tells how many outings it found.

In another PostgreSQL, make the role and its schema by hand: the role has to own the schema `car_history` and may read the table `public.states`. It needs no other rights.

## Options

| Option | Meaning |
| --- | --- |
| `db_host`, `db_port`, `db_name`, `db_user`, `db_password` | The database |
| `readers` | Roles that get the right to read the tables. One that does not exist is skipped, and named in the log |
| `car_entity` | The data entity of kia_uvo, with the attribute `vehicle_data`. It may have to be enabled first |
| `trips_entity` | The sensor with the trips of a day in its attribute `trip_list` |
| `statistics_entity` | The sensor with the driving statistics: an attribute per day, with `distance` and `total_consumed` |
| `tracker_entity` | The location of the car: `home` or something else |
| `charger_energy_entity` | Optional. The energy counter of the charger at home, in kWh. While it delivers, the car is at home |
| `points_per_kwh` | How many points the battery level falls per kWh that the car says it consumed. About 100 divided by the usable capacity in kWh, and some more for what the car does not count. Better measured: the fall of the level over some long days, divided by their kWh |
| `trip_minutes`, `trip_minutes_per_km` | How long a trip that is not in the trip log took: the minutes of any trip, and those per km |
| `time_zone` | Time zone of the car, such as `Europe/Paris`. Empty: that of Home Assistant |

## Tables

Fields are only added. Levels are in battery points, from 0 to 100; so is energy, as each reader may convert it to kWh in its own way.

### outings

| Field | Meaning |
| --- | --- |
| `left_at`, `back_at` | Departure and return. An outing under way has an empty `back_at`, with its km and energy so far |
| `left_earliest` | The departure can be this early. The same as `left_at` if a logged trip dates it |
| `km`, `trips` | Km by the odometer, number of trips |
| `km_logged` | Of those km, in trips of the trip log |
| `used_pct` | Battery points that the km took. Empty: no statistics of the consumption |
| `to_recharge_pct` | What home has to recharge: `used_pct`, at most 100 |
| `place_sure` | False: the car stood over an hour where nothing tells, which then counts as away |
| `settled` | True once later runs leave its times and km as they are. Its energy can still change until the month is over |
| `level_left`, `level_back`, `charged_away_pct`, each with `_low` and `_high` | Not filled yet |

`left_at` is the key, but it can shift by minutes when the trip log comes in. So do not store it as a reference.

### trips

| Field | Meaning |
| --- | --- |
| `started_at`, `ended_at`, `km` | The trip |
| `started_earliest` | It can have started this early. The same as `started_at` if the trip is in the log |
| `logged` | Whether all its km are in the trip log. Else its end is the time of the car's position, and its start an estimate |
| `outing` | `left_at` of its outing |

### gaps

| Field | Meaning |
| --- | --- |
| `from_at`, `until_at` | From the last return before the unknown trips, until the km showed; or until the return, if the car was then on the road. Empty `until_at`: it still is |
| `km` | Driven in that time |
| `asked`, `asked_at`, `not_at_hyundai` | Not used yet |

Nothing that begins in a gap is in `outings`: `km` includes what is known of it. So for the days in a gap the history does not tell whether the car was home.

### status

| Field | Meaning |
| --- | --- |
| `version`, `last_run` | Of the last successful run |
| `covered_from`, `covered_until` | The car's first and last reading, by its own clock. Days that do not lie wholly in between are not complete |

## How it works

- **When**: the app looks every 5 minutes whether there is news of the car, and then runs. It also runs every night, and when it starts. If the database does not answer, or has no states of one of the entities in the options, it tries again after 5 minutes.
- **What**: a run rebuilds the last 21 days and the outing at their start, in one transaction: a reader sees the history of before or the new one. It starts earlier if the car had no connection since. The first run rebuilds everything. The log names every outing and gap that is new, gone or changed.
- **Km** are those of the odometer. **Times** come from the trip log, and for a trip that it misses from the time of the car's position. Whether the car was **home** comes from the tracker and the charger.
- **Energy** is the km times the consumption of that day, steadied with 80 km at the mean of the month. Days over 150 km are not in that mean. A month with less than 200 km is filled up with the month before.
- **Gaps** show by the statistics: a day on which they have over 15 km more than the trips. Without statistics: over 25 km that show over an hour after the return, while the car seemed home.

What was recorded later under an old date is no news to the app. Rebuild from that day yourself, in a shell of Home Assistant OS:

```bash
docker exec $(docker ps -qf name=car_trip_history) python3 -m trip_history rebuild 2030-01-31
```

What the recorded states no longer tell, because they were deleted, stays in the tables as it is.

## Sensor

`sensor.car_trip_history_last_run` holds the time of the last successful run. It needs the MQTT integration. There is a run every night, so an automation can warn when the time is over 26 hours ago, or unknown: that also works when the app itself does not run.
