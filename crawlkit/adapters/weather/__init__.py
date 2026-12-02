"""Example adapter 2: Open-Meteo hourly weather (JSON API, no key). Proves the core is
niche-agnostic: different format, different schema, zero core changes."""
from pydantic import BaseModel

from crawlkit.core.adapter import Adapter, RawResponse

CITIES = {  # name: (lat, lon)
    "hanoi": (21.03, 105.85),
    "hcmc": (10.82, 106.63),
    "danang": (16.05, 108.20),
}
URL = ("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
       "&hourly=temperature_2m,precipitation,relative_humidity_2m"
       "&past_days=1&forecast_days=1&timezone=Asia%2FBangkok")


class WeatherHour(BaseModel):
    city: str
    time: str
    temperature_c: float | None = None
    precipitation_mm: float | None = None
    humidity_pct: float | None = None


class Weather(Adapter):
    name = "weather"
    description = "Open-Meteo hourly weather, 3 cities - forecast revisions over time."
    schema = WeatherHour
    min_delay = 0.5
    respect_robots = False  # public JSON API intended for programmatic use

    def seeds(self):
        return [URL.format(lat=a, lon=b) + f"&_city={c}" for c, (a, b) in CITIES.items()]

    def parse(self, raw: RawResponse):
        city = raw.url.split("_city=")[-1]
        h = raw.json()["hourly"]
        return [
            WeatherHour(city=city, time=t, temperature_c=tp, precipitation_mm=p,
                        humidity_pct=rh)
            for t, tp, p, rh in zip(h["time"], h["temperature_2m"], h["precipitation"],
                                    h["relative_humidity_2m"], strict=False)
        ]

    def key(self, record: WeatherHour) -> str:
        return f"{record.city}|{record.time}"


ADAPTER = Weather
