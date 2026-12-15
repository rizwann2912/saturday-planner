"""Tools: get_activity_options + get_food_options (one round trip), and rank_candidates.

Real places from OpenStreetMap: Overpass API first (rich tags: opening hours, diet), raced across
three public mirrors. If every mirror fails, Photon search (another OpenStreetMap index). Curated
local picks are always mixed in, and become the whole list when both live sources are down.
"""
import asyncio
import hashlib
import math
import re
from urllib.parse import quote

from .data import CURATED, FOOD_KINDS, KINDS, OVERPASS_MIRRORS, PHOTON
from .geo import haversine_km

_FILTER = re.compile(r'\["([^"]+)"(?:(=|~)"([^"]+)")?\]')


def kind_of(tags, table):
    """Evaluate the simple Overpass tag filters locally to classify an element."""
    for kind, d in table.items():
        ok = True
        for key, op, val in _FILTER.findall(d["q"]):
            v = tags.get(key)
            if not op:
                ok = v is not None
            elif v is None:
                ok = False
            else:
                ok = v == val if op == "=" else bool(re.search(val, v))
            if not ok:
                break
        if ok:
            return kind
    return None


def veg_status(tags, name=""):
    """Vegetarian confidence from OSM tags + names (in India, 'Bhavan', 'Sagar', 'Udupi' are usually pure veg)."""
    cuisine = (tags.get("cuisine") or "").lower()
    n = name.lower()
    if (
        tags.get("diet:vegetarian") == "only"
        or tags.get("diet:vegan") == "only"
        or re.search(r"vegetarian|vegan", cuisine)
        or re.search(r"pure veg|\bveg\b|bhavan|bhawan|sagar|udupi|saravana|haldiram|bikanervala|\bjain\b|sweets|annapoorna|vaishno", n)
    ):
        return "veg_only"
    if re.search(r"chicken|kebab|kabab|mutton|fish|seafood|meat|non[- ]?veg|biryani|tandoori nights|bbq|barbeque|steak|grill house", n) or re.search(
        r"kebab|chicken|seafood|steak|barbecue|bbq|meat", cuisine
    ):
        return "non_veg_focused"
    if tags.get("diet:vegetarian") == "yes" or tags.get("diet:vegan") == "yes":
        return "veg_options"
    if re.search(r"south_indian|indian|pizza|ice_cream|dessert|coffee|cafe|bakery|chaat|italian|juice", cuisine) or tags.get("amenity") in ("cafe", "ice_cream"):
        return "likely_veg_options"
    return "unknown"


def is_junk_name(name):
    """Generic or placeholder names from map data ('park 2', 'Garden', 'Ward 12') make bad suggestions."""
    n = name.strip()
    return (
        len(n) < 4
        or bool(re.fullmatch(r"(park|garden|playground|ground|lake|cafe|restaurant|hotel|temple|library|ward|layout)\s*(no\.?\s*)?\d*", n, re.I))
        or bool(re.fullmatch(r"(the\s+)?(coffee|tea|chai|food|snacks?|bakery|juice|ice cream|cafe|café|canteen|dhaba|fast food|eatery|mess|bar|pub|shop|store|books?|museum|gallery|market|mall)(\s+(shop|corner|point|centre|center|house|stall))?", n, re.I))
        or bool(re.match(r"\d", n))
        or bool(re.search(r"\b(ward|bbmp|plot|sector)\s*(no\.?)?\s*\d+", n, re.I))
    )


def pretty_name(name):
    return re.sub(r"\b[a-z]", lambda m: m.group(0).upper(), name) if name == name.lower() else name


def cheap_food(name, tags):
    """Cheap-eats signal from names (chai stalls, tiffin rooms, chaat): OSM has no prices."""
    return bool(re.search(r"chai|\btea\b|tapri|juice|chaat|vada ?pav|tiffin|canteen|darshini|dhaba|bhel|momo|sweets|bakery|snacks", name, re.I)) or bool(
        re.search(r"tea|juice", tags.get("cuisine") or "")
    )


def closed_on_saturday(oh):
    return bool(oh) and bool(re.search(r"\bSa\b[^;]*\boff\b", oh, re.I) or re.search(r"\bSa\s+closed", oh, re.I))


def _dedupe_key(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def to_candidate(el, kind, d, start, cid):
    t = el.get("tags") or {}
    lat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
    lon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
    return {
        "id": cid,
        "name": pretty_name(t.get("name:en") or t.get("name")),
        "kind": kind,
        "label": d["label"],
        "lat": lat,
        "lon": lon,
        "dist_km": round(haversine_km(start["lat"], start["lon"], lat, lon), 1),
        "est_cost_pp": 0 if t.get("fee") == "no" else d["cost"],
        "duration_min": d["dur"],
        "outdoor": bool(d.get("outdoor")),
        "relaxing": bool(d.get("relax")),
        "crowd_risk": bool(d.get("crowd")) or t.get("tourism") == "attraction",
        "alcohol": bool(d.get("alcohol")),
        "interests": d["interests"],
        "opening_hours": t.get("opening_hours"),
        "cuisine": t.get("cuisine"),
        "veg": None,
        "website": t.get("website") or t.get("contact:website"),
        "source": "OpenStreetMap",
        "osm": f"https://www.openstreetmap.org/{el.get('type', 'node')}/{el.get('id')}",
    }


def build_query(lat, lon, act_kinds, food_kinds, r_act, r_food):
    lines = ["[out:json][timeout:20];"]
    for k in act_kinds:
        lines.append(f'nwr(around:{r_act},{lat},{lon}){KINDS[k]["q"]}["name"];out center tags 25;')
    for k in food_kinds:
        lines.append(f'nwr(around:{r_food},{lat},{lon}){FOOD_KINDS[k]["q"]}["name"];out center tags {70 if k == "restaurant" else 35};')
    # Veg-tagged places are rare in OSM; query them explicitly so the limits above don't cut them off.
    lines.append(
        f'nwr(around:{round(r_food * 1.5)},{lat},{lon})["amenity"~"^(restaurant|cafe|fast_food)$"]["name"]["diet:vegetarian"~"^(yes|only)$"];out center tags 40;'
    )
    return "\n".join(lines)


def kinds_for_interests(interests, prefs, weather):
    kinds = ["park"] + [k for k, d in KINDS.items() if k != "park" and any(i in interests for i in d["interests"])]
    if prefs["constraints"].get("no_alcohol") or "nightlife" not in interests:
        kinds = [k for k in kinds if k != "pub"]
    if prefs["constraints"].get("no_alcohol"):
        kinds = [k for k in kinds if k != "live_bar"]
    if weather and not weather.get("outdoor_ok"):
        kinds += [k for k in ("gallery", "museum", "bookshop") if k not in kinds]
    return kinds


def _reason(e):
    s = str(e) or type(e).__name__
    return "timeout" if "timeout" in s.lower() or isinstance(e, asyncio.TimeoutError) else s


async def overpass(rt, query):
    key = "https://cache.local/overpass?h=" + hashlib.sha1(query.encode()).hexdigest()
    hit = await rt.cache_get(key)
    if hit:
        return {**hit, "cached": True}

    async def attempt(url):
        host = url.split("/")[2]
        data = await rt.fetch_json(url, method="POST", body="data=" + quote(query), headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=6)
        elements = (data or {}).get("elements") or []
        if not elements:
            raise RuntimeError(f"{host} returned no elements")
        return {"elements": elements, "endpoint": host}

    # Public Overpass servers are often overloaded: race the mirrors instead of trying them in turn.
    tasks = [asyncio.ensure_future(attempt(u)) for u in OVERPASS_MIRRORS]
    errors = []
    try:
        for fut in asyncio.as_completed(tasks):
            try:
                out = await fut
            except Exception as e:  # noqa: BLE001
                errors.append(_reason(e))
                continue
            await rt.cache_put(key, out, 21600)
            return out
    finally:
        for t in tasks:
            t.cancel()
    raise RuntimeError(f"Overpass unavailable ({'; '.join(errors)})")


async def photon(rt, lat, lon, kinds, radius_m, vegetarian):
    d_lat = radius_m / 111000
    d_lon = radius_m / (111000 * math.cos(math.radians(lat)))
    bbox = ",".join(f"{x:.4f}" for x in (lon - d_lon, lat - d_lat, lon + d_lon, lat + d_lat))
    jobs = [job for k in kinds for job in PHOTON.get(k, [])]
    if vegetarian:
        jobs += [("veg", ["amenity:restaurant", "amenity:cafe", "amenity:fast_food"]), ("bhavan", ["amenity:restaurant"])]
    sem = asyncio.Semaphore(3)  # shared Worker egress IPs get rate-limited fast

    async def one(q, tags):
        url = f"https://photon.komoot.io/api/?q={quote(q)}&bbox={bbox}&limit=20&lang=en&" + "&".join(f"osm_tag={t}" for t in tags)
        async with sem:
            try:
                return await rt.fetch_json(url, timeout=7, ttl=21600)
            except Exception as e:  # noqa: BLE001 - one retry on rate limiting
                if "429" not in str(e):
                    raise
                await asyncio.sleep(1.2)
                return await rt.fetch_json(url, timeout=7, ttl=21600)

    results = await asyncio.gather(*(one(q, tags) for q, tags in jobs), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, BaseException)]
    if not ok:
        raise RuntimeError(f"Photon unavailable ({_reason(results[0]) if results else 'no response'})")
    types = {"N": "node", "W": "way", "R": "relation"}
    out = []
    for r in ok:
        for f in r.get("features") or []:
            p = f.get("properties") or {}
            tags = {"name": p.get("name"), p.get("osm_key"): p.get("osm_value"), "addr:area": p.get("locality") or p.get("district") or p.get("street")}
            if p.get("osm_value") == "water" and re.search(r"lake|tank|pond|kere|talab|sarovar|reservoir", p.get("name") or "", re.I):
                tags["water"] = "lake"
            coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
            out.append({"type": types.get(p.get("osm_type"), "node"), "id": p.get("osm_id"), "lat": coords[1], "lon": coords[0], "tags": tags})
    return out


async def fetch_places(rt, geo, prefs, weather=None, radius_scale=1.0):
    start = geo["start"]
    act_kinds = kinds_for_interests(prefs["interests"], prefs, weather)
    food_kinds = ["cafe", "restaurant", "dessert", "fast_food"]
    near = prefs["constraints"].get("avoid_long_travel")
    r_act = round((4000 if near else 7000) * radius_scale)
    r_food = round((2500 if near else 4000) * radius_scale)

    elements, error = [], None
    source = "OpenStreetMap (live)"
    try:
        r = await overpass(rt, build_query(start["lat"], start["lon"], act_kinds, food_kinds, r_act, r_food))
        elements = r["elements"]
        source = f"OpenStreetMap via Overpass ({r.get('endpoint') or 'cache'}){', cached' if r.get('cached') else ''}"
    except Exception as e:  # noqa: BLE001
        error = str(e)
        try:
            veg = prefs["constraints"].get("vegetarian") or prefs["constraints"].get("vegan")
            elements = await photon(rt, start["lat"], start["lon"], act_kinds + food_kinds, r_act, veg)
            source = "OpenStreetMap via Photon search (Overpass servers busy right now, switched automatically)"
        except Exception as e2:  # noqa: BLE001
            error += f"; {e2}"

    seen, activities, food = set(), [], []
    for el in elements:
        t = el.get("tags") or {}
        name = t.get("name:en") or t.get("name")
        if not name or el.get("lat", (el.get("center") or {}).get("lat")) is None or is_junk_name(name):
            continue
        key = _dedupe_key(name)
        if key in seen:
            continue
        fk = kind_of(t, FOOD_KINDS)
        ak = None if fk else kind_of(t, KINDS)
        if not fk and not ak:
            continue
        seen.add(key)
        if closed_on_saturday(t.get("opening_hours")):
            continue
        if fk:
            c = to_candidate(el, fk, FOOD_KINDS[fk], start, f"f{len(food) + 1}")
            if c["dist_km"] > r_food * 1.6 / 1000:  # Photon searches a square of the activity radius
                continue
            c["veg"] = veg_status(t, name)
            if cheap_food(name, t):
                c.update(est_cost_pp=80, label="Chai / cheap eats", duration_min=25)
            food.append(c)
        else:
            activities.append(to_candidate(el, ak, KINDS[ak], start, f"a{len(activities) + 1}"))

    used_curated = False
    city_key = next((k for k in CURATED if re.search(k, f"{geo['name']} {geo.get('admin') or ''}", re.I)), None)
    if city_key:
        used_curated = True
        for p in CURATED[city_key]:
            dk = _dedupe_key(p["name"])
            if any(dk[:10] in x or x[:10] in dk for x in seen):
                continue
            seen.add(dk)
            is_food = p["kind"] in FOOD_KINDS
            lst = food if is_food else activities
            d = FOOD_KINDS[p["kind"]] if is_food else KINDS[p["kind"]]
            el = {"type": "node", "id": 0, "lat": p["lat"], "lon": p["lon"], "tags": {"name": p["name"], "cuisine": p.get("cuisine")}}
            c = to_candidate(el, p["kind"], d, start, f"{'f' if is_food else 'a'}{len(lst) + 1}")
            c.update(source="curated local pick", osm=None)
            if p.get("alcohol"):
                c["alcohol"] = True
            if p.get("cost") is not None:
                c["est_cost_pp"] = p["cost"]
            if p.get("crowd"):
                c["crowd_risk"] = True
            if is_food:
                c["veg"] = p.get("veg") or veg_status({"cuisine": p.get("cuisine")}, p["name"])
            lst.append(c)
        source = f"{source} + curated local picks" if elements else "Curated local picks only (live map data unavailable)"

    return {"activities": activities, "food": food, "source": source, "error": error, "used_curated": used_curated, "radius": {"r_act": r_act, "r_food": r_food}}


VEG_SCORE = {"veg_only": 4, "veg_options": 2.5, "likely_veg_options": 1, "unknown": -1, "non_veg_focused": -20}


def rank_candidates(places, prefs, weather, n_act=14, n_food=10):
    """Deterministic scoring, so the LLM sees a short, relevant list instead of 300 places."""
    want = set(prefs["interests"])
    low = prefs["energy"] == "low"
    c = prefs["constraints"]
    veg = c.get("vegetarian") or c.get("vegan")

    def score_act(x):
        s = len([i for i in x["interests"] if i in want]) * 3 - x["dist_km"] * (0.6 if low else 0.3)
        s += 2 if low and x["relaxing"] else 0
        s -= 6 if c.get("avoid_crowds") and x["crowd_risk"] else 0
        s -= 20 if c.get("no_alcohol") and x["alcohol"] else 0
        s -= 3 if weather and not weather.get("outdoor_ok") and x["outdoor"] else 0
        s += 0.5 * bool(x.get("opening_hours")) + 0.5 * bool(x.get("website")) + (1.5 if x["source"] == "curated local pick" else 0)
        return s

    def score_food(x):
        s = 3 if "coffee" in want and x["kind"] == "cafe" else 0
        s += (2 if x["kind"] == "restaurant" else 1) if "food" in want else 0
        s -= x["dist_km"] * (0.6 if low else 0.3)
        s += VEG_SCORE.get(x.get("veg"), 0) if veg else 0
        s += 0.5 * bool(x.get("cuisine")) + 0.5 * bool(x.get("opening_hours")) + (1.5 if x["source"] == "curated local pick" else 0)
        return s

    acts = [{**x, "score": round(score_act(x), 2)} for x in places["activities"] if not (c.get("no_alcohol") and x["alcohol"])]
    foods = [{**x, "score": round(score_food(x), 2)} for x in places["food"] if not (veg and x.get("veg") == "non_veg_focused")]
    acts.sort(key=lambda x: -x["score"])
    foods.sort(key=lambda x: -x["score"])

    def diverse(lst, n):  # variety: at most 3 of the same kind
        per, out = {}, []
        for x in lst:
            per[x["kind"]] = per.get(x["kind"], 0) + 1
            if per[x["kind"]] <= 3:
                out.append(x)
        return out[:n]

    return {"activities": diverse(acts, n_act), "food": diverse(foods, n_food)}
