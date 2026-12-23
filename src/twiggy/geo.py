"""Distance, travel time and delivery ETA."""

import math
from datetime import datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Default delivery point per city (used when a user gives no coordinates).
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai"}

# Travel model: fixed pickup/handover overhead plus city riding speed (~25 km/h => 2.4 min/km).
PICKUP_OVERHEAD_MIN = 5
MINUTES_PER_KM = 2.4


def normalize_city(city: str) -> str | None:
    c = city.strip()
    for known in CITY_CENTRES:
        if known.lower() == c.lower():
            return known
    return CITY_ALIASES.get(c.lower())


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    return round(PICKUP_OVERHEAD_MIN + distance_km * MINUTES_PER_KM)


def delivery_eta(prep_minutes: int, distance_km: float) -> int:
    """ETA = prep time + distance-based travel time."""
    return prep_minutes + travel_minutes(distance_km)


def _parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h) % 24, int(m))


def within_hours(open_hours: str, now: datetime | None = None) -> bool:
    """open_hours like '10:00-23:00' or overnight '18:00-02:00', interpreted in IST."""
    now = (now or datetime.now(IST)).astimezone(IST)
    start_s, end_s = open_hours.split("-")
    start, end, t = _parse_hhmm(start_s), _parse_hhmm(end_s), now.time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end
