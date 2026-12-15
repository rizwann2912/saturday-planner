"""Tools: geocode_city and get_weather (free APIs, no keys).

Nominatim (OpenStreetMap) first because it knows alternate names (Bangalore -> Bengaluru,
Gurgaon -> Gurugram); Open-Meteo geocoding as the fallback. Open-Meteo for the forecast.
"""
import math
from datetime import date
from urllib.parse import quote

PLACE_TYPES = {"city", "town", "village", "municipality", "county", "state_district", "suburb"}


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


async def geocode_city(rt, city, start_area=None):
    place = None
    source = None
    try:
        nm = await rt.fetch_json(
            f"https://nominatim.openstreetmap.org/search?q={quote(city)}&format=jsonv2&limit=5&addressdetails=1&accept-language=en",
            ttl=86400,
        )
        hits = [x for x in (nm or []) if x.get("addresstype") in PLACE_TYPES or x.get("category") == "place" or x.get("type") == "administrative"]
        hits.sort(key=lambda x: x.get("importance") or 0, reverse=True)
        if hits:
            r = hits[0]
            a = r.get("address") or {}
            place = {
                "name": a.get("city") or a.get("town") or a.get("village") or r.get("name") or city,
                "admin": a.get("state"),
                "country": a.get("country"),
                "country_code": (a.get("country_code") or "").upper(),
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
            }
            source = "nominatim"
    except Exception:  # noqa: BLE001 - fall through to Open-Meteo
        pass

    if not place:
        om = await rt.fetch_json(f"https://geocoding-api.open-meteo.com/v1/search?name={quote(city)}&count=10&language=en&format=json", ttl=86400)
        results = sorted((om or {}).get("results") or [], key=lambda x: x.get("population") or 0, reverse=True)
        if not results:
            return None
        r = results[0]
        place = {
            "name": r["name"],
            "admin": r.get("admin1"),
            "country": r.get("country"),
            "country_code": (r.get("country_code") or "").upper(),
            "lat": r["latitude"],
            "lon": r["longitude"],
        }
        source = "open-meteo geocoding"

    # Optional neighbourhood, so distances are measured from where the person actually starts.
    start = {"lat": place["lat"], "lon": place["lon"], "label": f"{place['name']} centre", "known": False}
    if start_area:
        try:
            nm = await rt.fetch_json(
                f"https://nominatim.openstreetmap.org/search?q={quote(start_area + ', ' + place['name'])}&format=jsonv2&limit=1&accept-language=en",
                ttl=86400,
            )
            if nm:
                lat, lon = float(nm[0]["lat"]), float(nm[0]["lon"])
                if haversine_km(place["lat"], place["lon"], lat, lon) < 60:
                    start = {"lat": lat, "lon": lon, "label": start_area, "known": True}
        except Exception:  # noqa: BLE001 - keep the city centre
            pass
    return {**place, "start": start, "source": source}


def describe_code(c):
    if c == 0:
        return "Clear sky"
    if c <= 3:
        return "Partly cloudy"
    if c <= 48:
        return "Fog / haze"
    if c <= 67:
        return "Rain"
    if c <= 77:
        return "Snow"
    if c <= 82:
        return "Rain showers"
    return "Thunderstorms"


def saturday_from_forecast(d):
    """Pick the coming Saturday (or today, if today is Saturday) from an Open-Meteo daily forecast."""
    daily = (d or {}).get("daily") or {}
    days = daily.get("time") or []
    idx = next((i for i, t in enumerate(days) if date.fromisoformat(t).weekday() == 5), None)
    if idx is None:
        return None
    rain = daily["precipitation_probability_max"][idx] or 0
    tmax = daily["temperature_2m_max"][idx]
    tmin = daily["temperature_2m_min"][idx]
    if rain >= 55:
        note = "Rain likely: indoor options preferred."
    elif tmax >= 38:
        note = "Very hot: keep outdoor parts short or near sunset."
    else:
        note = "Good weather for being outside."
    return {
        "date": days[idx],
        "summary": describe_code(daily["weather_code"][idx]),
        "rain_chance": rain,
        "t_max": tmax,
        "t_min": tmin,
        "outdoor_ok": rain < 55 and tmax < 38,
        "note": note,
    }


async def get_weather(rt, lat, lon):
    d = await rt.fetch_json(
        f"https://api.open-meteo.com/v1/forecast?latitude={lat:.3f}&longitude={lon:.3f}"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=auto&forecast_days=7",
        timeout=6,
        ttl=3600,
    )
    return saturday_from_forecast(d)
