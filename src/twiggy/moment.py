"""What time it is and what the weather is like in the user's city, for food suggestions."""

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx2

from twiggy.geo import CITY_CENTRES

# Cuisines in order of preference; the first one available to the user is suggested.
BY_TIME = {
    "morning": ("breakfast", ("South Indian", "Healthy")),
    "afternoon": ("lunch", ("North Indian", "South Indian")),
    "evening": ("a snack", ("Street Food", "Chinese", "South Indian")),
    "night": ("dinner", ("Biryani", "North Indian", "South Indian")),
}
BY_WEATHER = {
    "rain": ("Chinese", "Street Food", "North Indian", "South Indian"),
    "heat": ("Healthy", "Desserts", "South Indian"),
    "cold": ("North Indian", "Chinese", "Biryani", "South Indian"),
}
CACHE_SECONDS = 1800
log = logging.getLogger(__name__)
_cache: dict[str, tuple[float, dict | None]] = {}


@dataclass
class Moment:
    city: str
    hour: int
    temperature: float | None = None
    raining: bool = False

    @property
    def part(self) -> str:
        if 5 <= self.hour < 11:
            return "morning"
        if 11 <= self.hour < 16:
            return "afternoon"
        return "evening" if 16 <= self.hour < 20 else "night"

    @property
    def weather(self) -> str | None:
        """The weather, when it is worth eating for."""
        if self.raining:
            return "rain"
        if self.temperature is None or 18 < self.temperature < 32:
            return None
        return "heat" if self.temperature >= 32 else "cold"

    @property
    def label(self) -> str:
        """For example "Rainy evening in Mumbai, 26°C"."""
        if self.temperature is None:
            return f"{self.part.capitalize()} in {self.city}"
        rainy = f"Rainy {self.part}" if self.raining else self.part.capitalize()
        return f"{rainy} in {self.city}, {self.temperature:.0f}°C"

    def ideas(self, cuisines: set[str]) -> list[str]:
        """Requests that suit the moment, as the user would type them, from cuisines they can order now."""
        meal, by_time = BY_TIME[self.part]
        ideas = [f"{c} for {meal}" for c in by_time if c in cuisines][:1]
        if weather := self.weather:
            ideas += [f"{c} for this {weather}" for c in BY_WEATHER[weather] if c in cuisines][:1]
        return [*ideas, "Kuch halka, 300 ke andar"]


def _weather(city: str) -> dict | None:
    """Current weather from Open-Meteo (free, no key), or None. Sends the city centre, not the user's address."""
    fetched_at, weather = _cache.get(city, (0, None))
    if time.time() - fetched_at < CACHE_SECONDS:
        return weather
    lat, lng = CITY_CENTRES[city]
    try:
        response = httpx2.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lng, "current": "temperature_2m,weather_code"},
            timeout=1.5,
        )
        weather = response.raise_for_status().json()["current"]
    except (httpx2.HTTPError, ValueError, KeyError) as e:
        log.warning("weather unavailable: %s", e)
        weather = None
    _cache[city] = (time.time(), weather)  # a failure is cached too, so a slow service costs one wait
    return weather


def moment(city: str) -> Moment:
    now = Moment(city, datetime.now(ZoneInfo("Asia/Kolkata")).hour)
    if weather := _weather(city):
        now.temperature = weather["temperature_2m"]
        now.raining = weather["weather_code"] >= 51  # WMO codes: 51 and up are drizzle, rain, snow, storms
    return now
