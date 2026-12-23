from datetime import datetime

from twiggy.geo import IST, delivery_eta, haversine_km, normalize_city, travel_minutes, within_hours


def test_haversine_known_distance():
    # Bengaluru centre to a point ~1.1 km north
    assert 1.0 < haversine_km(12.9716, 77.5946, 12.9816, 77.5946) < 1.2


def test_eta_is_prep_plus_travel():
    assert travel_minutes(0) == 5
    assert delivery_eta(15, 10) == 15 + 5 + 24


def test_hours_regular_and_overnight():
    at = lambda h, m=0: datetime(2026, 12, 23, h, m, tzinfo=IST)
    assert within_hours("10:00-23:00", at(12))
    assert not within_hours("10:00-23:00", at(23, 30))
    assert within_hours("18:00-02:00", at(1))
    assert within_hours("18:00-02:00", at(20))
    assert not within_hours("18:00-02:00", at(12))


def test_city_aliases():
    assert normalize_city("bangalore") == "Bengaluru"
    assert normalize_city("MUMBAI") == "Mumbai"
    assert normalize_city("Kolkata") is None
