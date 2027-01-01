import dataclasses

import pytest
from house import HABITS, Car, Drive, at, clock, history, shown
from trip_history.reconstruct import LoggedTrip, Reading, charging, find_outings, find_trips

ERRAND = [Drive("5 10:00", "5 10:20", 12, home=False), Drive("5 11:00", "5 11:25", 12, home=True)]


def test_trips_with_a_stop_are_one_outing():
    (outing,), gaps = history(Car(ERRAND))
    assert shown([outing]) == [("5 10:00", "5 11:25", 24)]
    assert len(outing.trips) == 2
    assert outing.logged_km == 24
    assert not gaps


def test_home_in_between_makes_two_outings():
    car = Car([dataclasses.replace(ERRAND[0], home=True), ERRAND[1]])
    assert shown(history(car)[0]) == [("5 10:00", "5 10:20", 12), ("5 11:00", "5 11:25", 12)]


def test_without_the_log_the_position_tells_the_end_and_the_km_the_start():
    readings = [Reading(at("5 09:00"), at("5 09:00"), 100, True), Reading(at("5 11:00"), at("5 10:50"), 112, True)]
    (trip,) = find_trips(readings, [], HABITS)
    assert (clock(trip.earliest), clock(trip.start), clock(trip.end)) == ("5 09:00", "5 10:28", "5 10:50")
    assert (trip.km, trip.logged_km, trip.logged) == (12, 0, False)


def test_a_trip_missing_in_the_log_gets_the_rest_of_the_km():
    car = Car([ERRAND[0], dataclasses.replace(ERRAND[1], logged=False)])
    (outing,), _ = history(car)
    assert [t.logged for t in outing.trips] == [True, False]
    assert (outing.km, outing.logged_km) == (24, 12)


def test_an_old_reading_served_again_is_no_trip():
    readings = Car(ERRAND).readings()
    old = next(r for r in readings if r.seen == at("5 09:00"))
    again = [*readings, dataclasses.replace(old, seen=readings[-1].seen + 60)]
    assert find_trips(again, [], HABITS) == find_trips(readings, [], HABITS)


def test_the_km_are_those_of_the_odometer():
    readings = [Reading(at("5 09:00"), at("5 09:00"), 100, True), Reading(at("5 11:00"), at("5 11:00"), 131, True)]
    (trip,) = find_trips(readings, [LoggedTrip(at("5 10:00"), at("5 10:40"), 30)], HABITS)
    assert trip.km == pytest.approx(31)
    assert trip.logged


def test_overlapping_trips_are_one():
    readings = [Reading(at("5 09:00"), at("5 09:00"), 100, True), Reading(at("5 11:00"), at("5 11:00"), 120, True)]
    log = [LoggedTrip(at("5 10:00"), at("5 10:20"), 10), LoggedTrip(at("5 10:15"), at("5 10:30"), 10)]
    (trip,) = find_trips(readings, log, HABITS)
    assert (clock(trip.start), clock(trip.end), trip.km) == ("5 10:00", "5 10:30", 20)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("5 10:00", []),
        ("5 10:15", [("5 10:14", None, 0)]),  # seen away, no km yet
        ("5 10:45", [("5 10:00", None, 12)]),
        ("5 11:30", [("5 10:00", "5 11:25", 24)]),
    ],
)
def test_an_outing_under_way_has_no_return(now, expected):
    assert shown(history(Car(ERRAND), now)[0]) == expected


def test_the_charger_at_home_proves_the_car_was_home():
    car = Car([Drive("5 10:00", "5 10:20", 12, home=False), Drive("5 12:00", "5 12:25", 12, home=True)])
    readings = [
        dataclasses.replace(r, home=None) if at("5 10:30") <= r.seen <= at("5 12:00") else r for r in car.readings()
    ]
    trips = find_trips(readings, car.log(), HABITS)
    assert shown(find_outings(readings, trips, [])) == [("5 10:00", "5 12:25", 24)]
    trips = find_trips(readings, car.log(), HABITS)
    charges = [(at("5 10:40"), at("5 11:30"))]
    assert shown(find_outings(readings, trips, charges)) == [
        ("5 10:00", "5 10:40", 12),
        ("5 12:00", "5 12:25", 12),
    ]


def test_a_long_stop_where_nothing_tells_is_marked():
    car = Car([Drive("5 10:00", "5 11:00", 40, home=False), Drive("5 14:00", "5 15:00", 40, home=True)])
    readings = [r for r in car.readings() if not at("5 10:10") < r.seen < at("5 15:10")]
    (outing,) = find_outings(readings, find_trips(readings, car.log(), HABITS), [])
    assert outing.unsure
    assert not history(car)[0][0].unsure


def test_counter():
    steady = [(0.0, 10.0), (300.0, 10.5), (600.0, 11.0)]
    assert charging(steady) == [(0, 300), (300, 600)]
    assert charging([(0.0, 10.0), (3600.0, 10.1)]) == []  # the charger's own use
    assert charging([(0.0, 10.0), (3600.0, 12.0)]) == [(3599, 3600)]
    # After an outage the rise does not say when; once it has settled, it does.
    outage = [(0.0, 10.0), (10.0, None), (7200.0, 20.0), (7500.0, 21.0), (8400.0, 21.0), (8700.0, 22.0)]
    assert charging(outage) == [(8400, 8700)]
