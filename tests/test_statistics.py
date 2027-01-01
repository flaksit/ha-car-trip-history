import datetime as dt

import pytest
from house import TZ, Car, Drive, at, clock, history, shown
from trip_history.statistics import Consumption, Gap, used_points

WEEK = [
    Drive("5 10:00", "5 10:30", 25, home=True),
    # Without connection from the 6th at noon to the 10th in the evening.
    Drive("6 15:00", "6 15:40", 30, home=False),
    Drive("6 18:00", "6 18:40", 30, home=True),
    Drive("8 09:00", "8 10:00", 50, home=False),
    Drive("8 20:00", "8 21:00", 50, home=True),
    Drive("12 10:00", "12 10:30", 20, home=True),
]
OFFLINE = ("6 12:00", "10 19:00")
AROUND = [("5 10:00", "5 10:30", 25), ("12 10:00", "12 10:30", 20)]


def spans(gaps: list[Gap]) -> list[tuple[str | None, str | None, float]]:
    return [(clock(g.start), clock(g.until), g.km) for g in gaps]


def test_days_without_connection_are_a_gap():
    outings, gaps = history(Car(WEEK, OFFLINE))
    assert shown(outings) == AROUND
    assert spans(gaps) == [("5 10:30", "10 18:59", 160)]


@pytest.mark.parametrize("hour", range(0, 24 * 18, 3))
def test_as_known_at_any_moment_there_is_no_other_gap(hour):
    now = clock(at("1 03:00") + hour * 3600)
    assert now
    gaps = history(Car(WEEK, OFFLINE), now)[1]
    assert spans(gaps) == ([("5 10:30", "10 18:59", 160)] if at(now) >= at("10 19:00") else [])


def test_with_their_log_the_outings_replace_the_gap():
    """Without a position the charger tells that the car was home in between."""
    car = Car(WEEK, OFFLINE, charges=[("7 01:00", "7 03:00")])
    car._hidden = lambda t: False  # type: ignore[method-assign]
    outings, gaps = history(car)
    assert shown(outings) == [AROUND[0], ("6 15:00", "6 18:40", 60), ("8 09:00", "8 21:00", 100), AROUND[1]]
    assert not gaps


def test_with_a_part_of_the_log_it_stays_a_gap_as_a_whole():
    """Without a position nothing tells whether the known trips of the 8th ended at home."""
    car = Car(WEEK, OFFLINE)
    car._hidden = lambda t: at("6 12:00") <= t < at("7 00:00")  # type: ignore[method-assign]
    outings, gaps = history(car)
    assert shown(outings) == AROUND
    assert spans(gaps) == [("5 10:30", "10 18:59", 160)]


def test_trips_known_before_the_connection_broke_are_kept():
    """The day it broke has known trips too, and the outing before it, of several days, is no part of the gap."""
    road = [
        Drive("2 08:00", "2 13:00", 400, home=False),
        Drive("6 06:00", "6 11:00", 400, home=True, logged=False),
        *WEEK[1:],
    ]
    outings, gaps = history(Car(road, OFFLINE))
    assert shown(outings)[0] == ("2 08:00", "6 11:14", 800)
    assert spans(gaps) == [("6 11:14", "10 18:59", 160)]


def test_an_outing_that_loses_the_connection_is_part_of_the_gap():
    """Its first trip is known, and the charger shows the car home days later; in between it drove unseen."""
    drives = [WEEK[0], Drive("6 10:00", "6 10:30", 20, home=False), *WEEK[3:]]
    outings, gaps = history(Car(drives, OFFLINE, charges=[("8 22:00", "9 02:00")]))
    assert shown(outings) == AROUND
    assert spans(gaps) == [("5 10:30", "10 18:59", 120)]


def test_a_gap_lasts_until_the_return_when_the_car_is_on_the_road():
    drives = [*WEEK[:5], Drive("10 18:30", "10 18:50", 10, home=False), Drive("10 21:00", "10 21:30", 15, home=True)]
    assert spans(history(Car(drives, OFFLINE), "10 20:00")[1]) == [("5 10:30", None, 170)]
    assert spans(history(Car(drives, OFFLINE))[1]) == [("5 10:30", "10 21:30", 185)]


def test_a_trip_over_midnight_is_no_gap():
    outings, gaps = history(Car([Drive("5 23:00", "6 01:00", 120, home=True, logged=False)]))
    assert len(outings) == 1
    assert not gaps


def test_statistics_before_the_odometer_are_no_gap():
    car = Car([Drive("5 10:00", "5 10:30", 25, home=True), Drive("6 10:00", "6 10:30", 25, home=True)])
    readings = Car(car.drives[:1]).readings
    car.readings = readings  # type: ignore[method-assign]
    car.log = lambda now=None: []  # type: ignore[method-assign]
    outings, gaps = history(car)
    assert len(outings) == 1
    assert not gaps


def test_without_statistics_many_km_long_after_the_return_are_a_gap():
    outings, gaps = history(Car(WEEK, OFFLINE, statistics=False))
    assert spans(gaps) == [("5 10:30", "10 18:59", 160)]
    assert shown(outings) == AROUND
    short = [WEEK[0], Drive("8 09:00", "8 09:30", 20, home=True), WEEK[5]]
    assert not history(Car(short, OFFLINE, statistics=False))[1]


def day(month: int, number: int) -> dt.date:
    return dt.date(2030, month, number)


def test_consumption_of_a_day_is_steadied_by_its_month():
    use = Consumption({day(3, 1): (80, 8), day(3, 2): (120, 24), day(3, 3): (400, 100)})
    month = 32 / 200  # the long day is not in it
    assert use.on(day(3, 1)) == pytest.approx((8 + 80 * month) / 160)
    assert use.on(day(3, 3)) == pytest.approx((100 + 80 * month) / 480)
    assert use.on(day(3, 9)) == pytest.approx(month)


def test_a_month_with_few_km_is_filled_up_with_the_one_before():
    use = Consumption({day(2, 1): (100, 10), day(2, 2): (100, 10), day(3, 1): (50, 10)})
    assert use.on(day(3, 9)) == pytest.approx((10 + 150 * 0.1) / 200)
    assert use.on(day(4, 9)) == pytest.approx((10 + 150 * 0.1) / 200)
    assert use.on(day(1, 9)) is None


def test_points():
    use = Consumption({day(3, 5): (200, 30)})
    assert used_points([(at("5 10:00"), 20), (at("5 11:00"), 20)], use, 2, TZ) == pytest.approx(12)
    assert used_points([(at("5 10:00"), 20)], Consumption({}), 2, TZ) is None
