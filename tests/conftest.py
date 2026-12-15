"""A fake runtime so the agent runs in plain CPython: canned geocoding, weather and OpenStreetMap
answers, and a scripted LLM. No network, no Cloudflare."""
import json

import pytest

from planner import parse, plan, refine

DELHI = [{"lat": "28.6139", "lon": "77.2090", "addresstype": "city", "importance": 0.9, "name": "New Delhi",
          "address": {"city": "New Delhi", "state": "Delhi", "country": "India", "country_code": "in"}}]
HAUZ_KHAS = [{"lat": "28.5494", "lon": "77.2001"}]

# Open-Meteo daily forecast: 2026-12-19 is a Saturday.
FORECAST = {"daily": {"time": ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21"],
                      "weather_code": [0, 1, 2, 3, 1, 0, 0], "temperature_2m_max": [24] * 7, "temperature_2m_min": [9] * 7,
                      "precipitation_probability_max": [0, 0, 5, 10, 10, 0, 0]}}


def el(i, lat, lon, **tags):
    return {"type": "node", "id": i, "lat": lat, "lon": lon, "tags": tags}


OVERPASS = {"elements": [
    el(1, 28.5520, 77.1990, name="Deer Park", leisure="park"),
    el(2, 28.5530, 77.1960, name="Hauz Khas Fort", historic="fort"),
    el(3, 28.5500, 77.2010, name="Kunzum Travel Cafe", amenity="cafe", cuisine="coffee"),
    el(4, 28.5490, 77.2030, name="Naivedyam", amenity="restaurant", cuisine="south_indian"),
    el(5, 28.5480, 77.2050, name="Chicken Corner", amenity="restaurant", cuisine="chicken"),
    el(6, 28.5560, 77.2000, name="Yodakin Bookstore", shop="books"),
    el(7, 28.5510, 77.2040, name="park 2", leisure="park"),
    el(8, 28.5470, 77.1980, name="Hauz Khas Social", amenity="pub"),
]}


class FakeRuntime:
    def __init__(self, llm=None, overpass_ok=True):
        self.llm = llm or {}
        self.overpass_ok = overpass_ok
        self.calls = []
        self.cache = {}

    async def cache_get(self, key):
        return self.cache.get(key)

    async def cache_put(self, key, data, ttl):
        self.cache[key] = data

    async def fetch_json(self, url, **kw):
        self.calls.append(url)
        if "nominatim" in url:
            return HAUZ_KHAS if "Hauz" in url else DELHI
        if "api.open-meteo.com" in url:
            return FORECAST
        if "interpreter" in url:
            if not self.overpass_ok:
                raise RuntimeError("overpass 504")
            return OVERPASS
        raise RuntimeError("photon 521")

    async def llm_json(self, *, system, user, **kw):
        payload = json.loads(user)
        if system == parse.PARSE_SYSTEM:
            handler = self.llm.get("parse")
        elif system == plan.PLAN_SYSTEM:
            handler = self.llm.get("plan")
        elif system == refine.SYSTEM:
            handler = self.llm.get("refine")
        else:
            handler = None
        if handler is None:
            raise RuntimeError("LLM down")
        return handler(payload), "@cf/test/fake-model"


def default_plan(payload):
    """Pick the first two activities and the first food place, in that order."""
    acts = payload["activity_candidates"][:2]
    food = payload["food_candidates"][:1]
    stops = [{"candidate_id": c["id"], "duration_min": c["typical_min"], "what_to_do": f"See {c['name']}.", "why_it_fits": "Fits your mood."} for c in acts + food]
    return {"title": "A calm Saturday", "summary": "Parks, books and coffee.", "stops": stops, "tradeoffs": [], "tips": ["Carry water."]}


@pytest.fixture
def fake():
    return FakeRuntime(llm={"plan": default_plan})


async def collect(coro_fn):
    events = []

    async def emit(ev):
        events.append(json.loads(json.dumps(ev, default=str)))

    await coro_fn(emit)
    return events
