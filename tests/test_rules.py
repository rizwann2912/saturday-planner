"""Deterministic pieces: parsing rules, place classification, schedule, cost and validation."""
from planner.parse import (budget_from_free_text, city_from_free_text, constraints_from_text, group_from_free_text, parse_budget,
                           parse_minutes, parse_start_time, rule_prefs, finalize)
from planner.places import closed_on_saturday, is_junk_name, kind_of, veg_status
from planner.data import FOOD_KINDS, KINDS
from planner.plan import currency_for, estimate_cost, fit_skeleton, normalize_skeleton, schedule, validate_plan
from planner.refine import rule_updates


def test_minutes():
    assert parse_minutes("4 hours") == 240
    assert parse_minutes("2-3 hours") == 150
    assert parse_minutes("1h 30m") == 90
    assert parse_minutes("half day") == 300
    assert parse_minutes(3) == 180
    assert parse_minutes("") is None


def test_budget_and_time():
    assert parse_budget("₹2,000") == 2000
    assert parse_budget("2k") == 2000
    assert budget_from_free_text("I have around 1500 total") == 1500
    assert budget_from_free_text("about 3 hours free") is None  # a duration, not money
    assert budget_from_free_text("1500 rupees max") == 1500
    assert parse_start_time("5pm") == "17:00"
    assert parse_start_time("12:30 am") == "00:30"


def test_free_text_people_city_constraints():
    assert group_from_free_text("going with a friend") == 2
    assert group_from_free_text("3 friends and me") == 4
    assert city_from_free_text("I'm in Pune this weekend") == "Pune"
    assert city_from_free_text("City: New Delhi") == "New Delhi"
    c = constraints_from_text(["vegetarian", "avoid crowded places", "no alcohol"])
    assert c["vegetarian"] and c["avoid_crowds"] and c["no_alcohol"]
    assert not constraints_from_text(["non-veg is fine"])["vegetarian"]


def test_city_area_split_and_defaults():
    prefs, free = rule_prefs({"city": "Delhi, near Hauz Khas", "interests": ["books"]})
    questions, assumptions = finalize(prefs, free)
    assert prefs["city"] == "Delhi" and prefs["start_area"] == "Hauz Khas"
    assert not questions
    assert prefs["budget"] == 1500 and any("1,500" in a for a in assumptions)


def test_vague_request_asks():
    prefs, free = rule_prefs({"text": "something fun this Saturday"})
    questions, _ = finalize(prefs, free)
    assert [q["id"] for q in questions] == ["city", "vibe"]


def test_place_rules():
    assert kind_of({"leisure": "park"}, KINDS) == "park"
    assert kind_of({"amenity": "cafe"}, FOOD_KINDS) == "cafe"
    assert kind_of({"amenity": "bar", "live_music": "yes"}, KINDS) == "live_bar"
    assert veg_status({}, "Saravana Bhavan") == "veg_only"
    assert veg_status({}, "Chicken Corner") == "non_veg_focused"
    assert is_junk_name("park 2") and is_junk_name("Ward 12 Ground") and not is_junk_name("Lodhi Garden")
    assert closed_on_saturday("Mo-Fr 10:00-18:00; Sa off")


def _cand(cid, kind, lat, lon, cost, dur, **kw):
    return {"id": cid, "name": cid.upper(), "kind": kind, "label": kind, "lat": lat, "lon": lon, "dist_km": 1, "est_cost_pp": cost,
            "duration_min": dur, "outdoor": False, "relaxing": True, "crowd_risk": False, "alcohol": False, "interests": ["walks"],
            "veg": kw.get("veg"), "source": "OpenStreetMap", "osm": None, "score": kw.get("score", 1)}


PREFS = {"budget": 1000, "group_size": 2, "available_minutes": 180, "start_time": "15:30", "energy": "low", "interests": ["food", "walks"],
         "constraints": {"vegetarian": True}}
GEO = {"name": "Delhi", "country_code": "IN", "start": {"lat": 28.55, "lon": 77.20, "label": "start", "known": True}}


def test_schedule_cost_validate():
    by_id = {c["id"]: c for c in [_cand("a1", "park", 28.551, 77.201, 0, 50), _cand("f1", "restaurant", 28.552, 77.203, 300, 70, veg="veg_only")]}
    cur = currency_for("IN", PREFS)
    sk = {"stops": [{"candidate_id": "a1", "duration_min": 50}, {"candidate_id": "f1", "duration_min": 70}], "tradeoffs": []}
    stops = schedule(sk, by_id, PREFS, GEO, cur)
    assert stops[0]["start"] == "3:33 PM" and stops[0]["travel"]["mode"] == "walk"
    cost = estimate_cost(stops, PREFS, cur)
    assert cost["places"] == 600 and cost["total"] == 660
    assert validate_plan(stops, cost, PREFS, None, sk)["ok"]


def test_validator_catches_problems():
    by_id = {"f1": _cand("f1", "restaurant", 28.552, 77.203, 900, 70, veg="non_veg_focused")}
    cur = currency_for("IN", PREFS)
    sk = {"stops": [{"candidate_id": "f1", "duration_min": 70}], "tradeoffs": []}
    stops = schedule(sk, by_id, PREFS, GEO, cur)
    codes = {i["code"] for i in validate_plan(stops, estimate_cost(stops, PREFS, cur), PREFS, None, sk)["issues"]}
    assert {"veg", "budget", "short"} <= codes


def test_fit_skeleton_drops_and_stretches():
    by_id = {c["id"]: c for c in [_cand(f"a{i}", "park", 28.55 + i / 1000, 77.20, 0, 40, score=i) for i in range(1, 6)]}
    sk = {"stops": [{"candidate_id": f"a{i}", "duration_min": 40} for i in range(1, 6)]}
    fitted, changes = fit_skeleton(sk, by_id, PREFS, GEO, currency_for("IN", PREFS))
    assert len(fitted["stops"]) == 3  # low energy, 3 hours -> max 3 stops
    assert "a1" not in [s["candidate_id"] for s in fitted["stops"]]  # lowest score dropped first
    assert any("stretched" in c for c in changes)


def test_normalize_skeleton_coerces_strings():
    sk = normalize_skeleton({"stops": [{"id": "a1", "duration_min": "45"}], "tradeoffs": "Slightly further. But quieter.", "tips": None})
    assert sk["stops"][0] == {"candidate_id": "a1", "duration_min": 45.0, "what_to_do": "", "why_it_fits": ""}
    assert sk["tradeoffs"] == ["Slightly further.", "But quieter."] and sk["tips"] == []


def test_chat_rule_updates():
    assert rule_updates("can we start at 5pm instead") == {"start_time": "17:00"}
    assert rule_updates("keep it under 800") == {"budget": 800}
    assert rule_updates("make it cheaper") == {}


def test_clear_mood_beats_llm_energy():
    from planner.parse import merge_llm
    inp = {"mood": "tired but wants to do something fun", "interests": ["food"]}
    prefs, _ = rule_prefs(inp)
    merge_llm(prefs, {"energy": "high", "interests": [], "constraints": []}, inp)
    assert prefs["energy"] == "low"
