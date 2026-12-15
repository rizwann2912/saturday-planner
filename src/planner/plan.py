"""Tools: generate_draft_plan (LLM), fit_skeleton, schedule, estimate_cost, validate_plan, and a
rule-based planner for when the LLM is down.

The LLM only chooses candidate ids, order, durations and the explanations. Code does the
arithmetic (times, distances, money), so the numbers are always right.
"""
import json
import re
from urllib.parse import quote

from .data import MEAL_KINDS
from .geo import haversine_km

ROAD_FACTOR = 1.35  # straight-line -> road distance
CITY_KMH = 18  # average Saturday city speed by auto/cab
WALK_KM = 0.9  # legs shorter than this are walked


def currency_for(country_code, prefs):
    if country_code in ("IN", "", None):
        cur = {"sym": "₹", "code": "INR", "per_km": 18, "scale": 1}
    else:
        cur = {"sym": "$", "code": "USD", "per_km": 1.5, "scale": 1 / 60}
    # Tight budget per person -> plan with bus / metro instead of autos and cabs.
    cur["cheap"] = prefs["budget"] / prefs["group_size"] < 700 * cur["scale"]
    if cur["cheap"]:
        cur["per_km"] /= 6
    return cur


def to_min(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def fmt(minutes):
    h = (minutes // 60) % 24
    m = round(minutes % 60)
    return f"{(h + 11) % 12 + 1}:{m:02d} {'PM' if h >= 12 else 'AM'}"


def leg(frm, to, cur):
    if frm.get("known") is False:  # start point unknown: the outing begins at stop 1
        return {"km": 0, "min": 0, "mode": "start", "cost": 0}
    km = haversine_km(frm["lat"], frm["lon"], to["lat"], to["lon"]) * ROAD_FACTOR
    if km < WALK_KM:
        return {"km": round(km, 1), "min": max(3, round(km / 4.5 * 60)), "mode": "walk", "cost": 0}
    if cur["cheap"]:
        return {"km": round(km, 1), "min": round(km / 14 * 60 + 10), "mode": "bus / metro", "cost": round(max(20 * cur["scale"], km * cur["per_km"]))}
    return {
        "km": round(km, 1),
        "min": round(km / CITY_KMH * 60 + 6),  # +6 min to find a ride / park
        "mode": "auto / short ride" if km < 2.5 else "auto / cab",
        "cost": round(max(40 * cur["scale"], km * cur["per_km"])),
    }


def max_stops_for(prefs):
    if prefs["energy"] == "low":
        return 4 if prefs["available_minutes"] > 330 else 3
    return 5 if prefs["available_minutes"] > 300 else 4


def schedule(skeleton, by_id, prefs, geo, cur):
    """Concrete itinerary (times, rides, costs) from the LLM's or rule planner's skeleton."""
    t = to_min(prefs["start_time"])
    pos = geo["start"]
    stops = []
    for s in skeleton.get("stops") or []:
        c = by_id.get(s.get("candidate_id"))
        if not c:
            continue
        lg = leg(pos, c, cur)
        t += lg["min"]
        dur = max(15, min(180, round(s.get("duration_min") or c["duration_min"])))
        stops.append({
            "candidate_id": c["id"], "name": c["name"], "kind": c["kind"], "label": c["label"], "lat": c["lat"], "lon": c["lon"],
            "start": fmt(t), "end": fmt(t + dur), "start_min": t, "duration_min": dur,
            "what_to_do": s.get("what_to_do") or "", "why_it_fits": s.get("why_it_fits") or "",
            "est_cost": round(c["est_cost_pp"] * prefs["group_size"]), "travel": lg,
            "veg": c.get("veg"), "crowd_risk": c["crowd_risk"], "outdoor": c["outdoor"], "opening_hours": c.get("opening_hours"),
            "source": c["source"], "osm": c.get("osm"),
            "maps": "https://www.google.com/maps/search/?api=1&query=" + quote(f"{c['name']}, {geo['name']}"),
        })
        t += dur
        pos = c
    return stops


def fit_skeleton(skeleton, by_id, prefs, geo, cur):
    """Drop stops beyond the energy limit (lowest score first, never the only meal), then scale the
    stays so the outing fills ~90% of the window (each stay 20 min .. 1.7x its typical length)."""
    def is_meal(s):
        return by_id[s["candidate_id"]]["kind"] in MEAL_KINDS

    seen, lst = set(), []
    for s in skeleton.get("stops") or []:
        if s.get("candidate_id") in by_id and s["candidate_id"] not in seen:
            seen.add(s["candidate_id"])
            lst.append(s)
    changes = []
    while len(lst) > max_stops_for(prefs):
        meals = sum(1 for s in lst if is_meal(s))
        removable = [s for s in lst if not is_meal(s) or meals > 1]
        victim = min(removable, key=lambda s: by_id[s["candidate_id"]].get("score") or 0)
        lst.remove(victim)
        changes.append(f"dropped {by_id[victim['candidate_id']]['name']} (too many stops for a {prefs['energy']}-energy day)")
    ride_min = sum(s["travel"]["min"] for s in schedule({"stops": [{**s, "duration_min": 15} for s in lst]}, by_id, prefs, geo, cur))
    target = prefs["available_minutes"] * 0.9 - ride_min
    total = sum(s.get("duration_min") or by_id[s["candidate_id"]]["duration_min"] for s in lst)
    if total > 0 and target > 0 and abs(target - total) > 10:
        k = target / total
        out = []
        for s in lst:
            typical = by_id[s["candidate_id"]]["duration_min"]
            d = round(min(typical * 1.7, max(20, (s.get("duration_min") or typical) * k)) / 5) * 5
            out.append({**s, "duration_min": d})
        lst = out
        changes.append(f"{'stretched' if k > 1 else 'shortened'} stays to fit {prefs['available_minutes']} min (rides ≈ {ride_min} min)")
    return {**skeleton, "stops": lst}, changes


def estimate_cost(stops, prefs, cur):
    places = sum(s["est_cost"] for s in stops)
    travel = sum(s["travel"]["cost"] for s in stops)
    buffer = round((places + travel) * 0.1)
    return {
        "places": places, "travel": travel, "buffer": buffer, "total": places + travel + buffer, "budget": prefs["budget"], "currency": cur["sym"],
        "note": "Estimates: OpenStreetMap has no prices, so costs use typical per-person rates for each kind of place, plus ~10% buffer.",
    }


def validate_plan(stops, cost, prefs, weather, skeleton):
    issues = []

    def add(sev, code, msg):
        issues.append({"severity": sev, "code": code, "msg": msg})

    if not stops:
        add("error", "empty", "Plan has no valid stops.")
    used = stops[-1]["start_min"] + stops[-1]["duration_min"] - to_min(prefs["start_time"]) if stops else 0
    avail = prefs["available_minutes"]
    if used > avail + 15:
        add("error", "time", f"Plan takes {used} min but only {avail} min are available.")
    if used and used < avail * 0.55 and len(stops) < 3:
        add("error", "short", f"Plan uses only {used} of {avail} min; add a stop or stay longer.")
    elif used and used < avail * 0.7:
        add("warn", "short", f"Plan uses {used} of {avail} min, leaving free time at the end.")

    sym = cost["currency"]
    over = cost["total"] - prefs["budget"]
    explained = any(re.search(r"budget|over|cost|price|expens", t, re.I) for t in (skeleton or {}).get("tradeoffs") or [])
    if over > prefs["budget"] * 0.1:
        add("error", "budget", f"Estimated {sym}{cost['total']} is over the {sym}{prefs['budget']} budget by {sym}{over}.")
    elif over > 0 and not explained:
        add("error", "budget_unexplained", f"Slightly over budget ({sym}{over}) without explaining the trade-off.")

    c = prefs["constraints"]
    veg = c.get("vegetarian") or c.get("vegan")
    for s in stops:
        if veg and s["veg"] == "non_veg_focused":
            add("error", "veg", f"{s['name']} looks non-vegetarian.")
        if veg and s["veg"] == "unknown":
            add("warn", "veg_unknown", f"{s['name']}: vegetarian options not confirmed in map data; check the menu.")
        if c.get("avoid_crowds") and s["crowd_risk"]:
            add("error", "crowd", f'{s["name"]} is usually crowded, which conflicts with "avoid crowded places".')
        if weather and not weather.get("outdoor_ok") and s["outdoor"]:
            add("warn", "weather", f"{s['name']} is outdoors but Saturday looks wet/hot ({weather['summary']}, {weather['rain_chance']}% rain).")
        if s["travel"]["min"] > 45:
            add("warn", "far", f"{s['travel']['min']} min to reach {s['name']}; that is a long ride.")
    ids = [s["candidate_id"] for s in stops]
    if len(set(ids)) != len(ids):
        add("error", "duplicate", "The same place appears twice.")
    if len(stops) > max_stops_for(prefs):
        add("error", "too_many", f"{len(stops)} stops is too many for a {prefs['energy']}-energy day (max {max_stops_for(prefs)}).")
    travel = sum(s["travel"]["min"] for s in stops)
    if used and travel > used * 0.35:
        add("warn", "travel_heavy", f"{travel} of {used} min is spent travelling.")
    if "food" in prefs["interests"] and not any(s["kind"] in MEAL_KINDS or s["kind"] == "market" for s in stops):
        street_only = prefs["budget"] / prefs["group_size"] < 300
        add("warn" if street_only else "error", "no_food",
            "No sit-down food stop: the budget only covers street snacks or chai." if street_only else "User loves food but the plan has no food stop.")
    return {"ok": not any(i["severity"] == "error" for i in issues), "issues": issues, "used_minutes": used, "travel_minutes": travel}


PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "stops": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidate_id": {"type": "string"},
                    "duration_min": {"type": "number"},
                    "what_to_do": {"type": "string"},
                    "why_it_fits": {"type": "string"},
                },
                "required": ["candidate_id", "duration_min", "what_to_do", "why_it_fits"],
            },
        },
        "tradeoffs": {"type": "array", "items": {"type": "string"}},
        "tips": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "summary", "stops", "tradeoffs", "tips"],
}

PLAN_SYSTEM = "\n".join([
    "You plan a fun, realistic Saturday outing. Return ONLY JSON matching the schema.",
    "HARD RULES:",
    "- Use ONLY places from the candidate lists, referenced by their id. Never invent places.",
    "- 2 to 5 stops in a sensible geographic order (keep travel short; km_from_start helps). The outing should fill about 75-100% of available_minutes: stay longer at good places rather than ending early.",
    "- If start_point_known is false, the person starts at the first stop: pick a compact cluster of places close to each other.",
    "- duration_min per stop is realistic; the whole outing (stops + travel, ~15-25 min per ride) must fit the available minutes.",
    "- Respect constraints exactly (vegetarian -> only veg_only / veg_options / likely_veg_options food; avoid crowds -> no often_crowded places; no alcohol -> no bars).",
    "- Low energy -> fewer stops (max 3 unless > 5.5 hours), relaxing places, short hops, sit-down food.",
    "- Total estimated cost (est_cost_pp x group size + rides) must stay within budget; if you knowingly go slightly over, say so in tradeoffs.",
    "- If weather says rain likely, prefer indoor places and mention it.",
    "- Cover the person's main interests where possible (e.g. one stop for each). Dessert belongs after a meal or near the end, not first.",
    "- If the person likes food, include at least one proper meal (restaurant, café or cheap eats), not only dessert. Also include food if the outing spans lunch (12-2pm) or dinner (7-9pm).",
    "- Prefer well-known, specific places over generic-sounding ones. Tight budget -> free places (parks, promenades, galleries) plus chai / cheap eats.",
    "- The outing starts at start_time: only say lunch/dinner/breakfast if it matches the time of day (after 5pm it is evening snacks or dinner).",
    "- tradeoffs must be TRUE statements about this plan; do not claim it is over budget unless it is.",
    "WRITING: why_it_fits must reference the person's mood, interests or constraints specifically (1-2 sentences). what_to_do is concrete "
    "(what to order / see / do). tradeoffs: honest compromises you made (e.g. \"slightly further but quieter\"). tips: 2-3 practical tips. "
    "Use the local currency symbol given.",
])

CHANGE_INSTRUCTION = (
    "Revise current_plan to apply user_request. Change only what the user asked for (plus anything the hard rules then require); "
    "keep the other stops, their order and wording. If the change costs something (time, money, distance), say so in tradeoffs. "
    "If the user names a place that is not in the candidate lists, pick the closest match from the lists and say so in tradeoffs."
)


def compact_candidate(c):
    out = {"id": c["id"], "name": c["name"], "type": c["label"], "km_from_start": c["dist_km"], "est_cost_pp": c["est_cost_pp"], "typical_min": c["duration_min"]}
    for key, val in (("veg", c.get("veg")), ("cuisine", c.get("cuisine")), ("often_crowded", c.get("crowd_risk") or None),
                     ("outdoor", c.get("outdoor") or None), ("relaxing", c.get("relaxing") or None),
                     ("hours", (c.get("opening_hours") or "")[:60] or None)):
        if val:
            out[key] = val
    return out


def active_constraints(prefs):
    return [k for k, v in prefs["constraints"].items() if v]


async def generate_draft_plan(rt, prefs, geo, weather, shortlist, cur, feedback=None, previous=None, user_change=None):
    payload = {
        "person": {
            "city": geo["name"], "start_from": geo["start"]["label"], "start_time": prefs["start_time"], "available_minutes": prefs["available_minutes"],
            "budget_total": prefs["budget"], "currency": cur["sym"], "group_size": prefs["group_size"], "max_stops": max_stops_for(prefs),
            "transport": "bus / metro (tight budget)" if cur["cheap"] else "auto / cab", "start_point_known": geo["start"]["known"],
            "mood": prefs.get("mood"), "energy": prefs["energy"], "vibe": prefs.get("vibe_summary"), "interests": prefs["interests"],
            "constraints": active_constraints(prefs), "other_constraints": prefs.get("raw_constraints") or [],
        },
        "weather_saturday": f"{weather['summary']}, {weather['t_min']}-{weather['t_max']}°C, {weather['rain_chance']}% rain. {weather['note']}" if weather else "unknown",
        "activity_candidates": [compact_candidate(c) for c in shortlist["activities"]],
        "food_candidates": [compact_candidate(c) for c in shortlist["food"]],
    }
    if user_change:
        payload.update(current_plan=previous, user_request=user_change["message"], interpreted_change=user_change["instruction"],
                       conversation_so_far=user_change.get("history") or [], instruction=CHANGE_INSTRUCTION)
        if user_change.get("requirement"):
            payload["requirement"] = user_change["requirement"]
    if feedback:
        payload.update(previous_plan=previous, validator_feedback=feedback, instruction="Fix every error in validator_feedback. Keep what was good.")
    data, model = await rt.llm_json(
        system=PLAN_SYSTEM, user=json.dumps(payload, ensure_ascii=False), schema={"name": "plan", "schema": PLAN_SCHEMA},
        max_tokens=1200, temperature=0.2 if feedback else 0.3 if user_change else 0.5, timeout=22,
        accept=lambda d: isinstance(d.get("stops"), list) and len(d["stops"]) > 0,
    )
    return normalize_skeleton(data), model


def normalize_skeleton(d):
    """Models sometimes return a string where a list is expected, or numbers as strings."""
    d = d if isinstance(d, dict) else {}

    def as_list(v):
        if isinstance(v, list):
            items = v
        elif isinstance(v, str) and v.strip():
            items = re.split(r"\n|(?<=\.)\s+(?=[A-Z])", v)
        else:
            items = []
        return [str(x).strip() for x in items if str(x).strip()]

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0

    stops = []
    for s in d.get("stops") if isinstance(d.get("stops"), list) else []:
        if isinstance(s, dict):
            stops.append({
                "candidate_id": str(s.get("candidate_id") or s.get("id") or ""),
                "duration_min": num(s.get("duration_min")),
                "what_to_do": str(s.get("what_to_do") or ""),
                "why_it_fits": str(s.get("why_it_fits") or ""),
            })
    return {"title": str(d.get("title") or ""), "summary": str(d.get("summary") or ""), "stops": stops, "tradeoffs": as_list(d.get("tradeoffs")), "tips": as_list(d.get("tips"))}


def rule_based_plan(prefs, shortlist, geo, cur):
    """Deterministic planner, used when the LLM is unavailable."""
    low = prefs["energy"] == "low"
    target = 3 if low else 4
    acts, foods = list(shortlist["activities"]), list(shortlist["food"])
    picks = []
    state = {"remaining": prefs["available_minutes"], "money": prefs["budget"] * 0.85, "pos": geo["start"]}

    def take(c, why):
        lg = leg(state["pos"], c, cur)
        cost = c["est_cost_pp"] * prefs["group_size"] + lg["cost"]
        if lg["min"] + c["duration_min"] > state["remaining"] or cost > state["money"]:
            return
        picks.append({"candidate_id": c["id"], "duration_min": c["duration_min"], "what_to_do": f"Spend some time at {c['name']}.", "why_it_fits": why})
        state["remaining"] -= lg["min"] + c["duration_min"]
        state["money"] -= cost
        state["pos"] = c

    def nearest(lst):
        p = state["pos"]
        return sorted(lst, key=lambda x: haversine_km(p["lat"], p["lon"], x["lat"], x["lon"]))

    def matched(c):
        return ", ".join(i for i in c["interests"] if i in prefs["interests"])

    if acts:
        first = acts.pop(0)
        take(first, f"Matches your interest in {matched(first) or 'a relaxed outing'} and is close to where you start.")
    if foods:
        f = nearest(foods)[0]
        take(f, f"{f['label']} nearby{' with vegetarian food' if prefs['constraints'].get('vegetarian') else ''}, a good break in the middle of the outing.")
    while len(picks) < target and acts:
        c = nearest(acts)[0]
        acts.remove(c)
        take(c, f"Close to your previous stop, so little travel; fits your interest in {matched(c) or 'exploring'}.")
    return {
        "title": f"A {'gentle' if low else 'fun'} Saturday in {geo['name']}",
        "summary": "Built by the rule-based planner (the language model was unavailable), picking the best-scored places nearby within your time and budget.",
        "stops": picks,
        "tradeoffs": ["Explanations are template-based because the AI model was unavailable."],
        "tips": ["Check opening hours before you leave.", "Carry some cash for autos and small cafés."],
    }
