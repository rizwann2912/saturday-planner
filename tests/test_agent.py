"""End-to-end agent runs against the fake runtime: first plan, fallbacks, and chat refinement."""
from conftest import FakeRuntime, collect, default_plan

from planner.agent import run_agent, run_refine

FORM = {"city": "New Delhi", "start_area": "Hauz Khas", "budget": 1500, "available_time": "3 hours", "start_time": "15:00",
        "group_size": 1, "mood": "tired", "interests": ["books", "walks", "coffee"], "constraints": ["vegetarian", "no alcohol"]}


def plan_event(events):
    return next(e for e in events if e["type"] == "plan")


async def test_first_plan_streams_trace_and_valid_plan(fake):
    events = await collect(lambda emit: run_agent(fake, FORM, emit))
    tools = [e["tool"] for e in events if e["type"] == "step" and e["status"] == "done"]
    assert tools[:2] == ["parse_user_preferences", "geocode_city"]
    assert "generate_plan" in tools and "validate_plan" in tools
    ev = plan_event(events)
    names = [s["name"] for s in ev["plan"]["stops"]]
    assert "Chicken Corner" not in names and "Hauz Khas Social" not in names  # veg + no alcohol respected
    assert "Park 2" not in names  # junk names filtered
    assert ev["plan"]["planner"] == "llm"
    assert set(ev["context"]) >= {"prefs", "geo", "shortlist", "skeleton"}


async def test_llm_down_uses_rule_planner():
    rt = FakeRuntime(llm={})
    ev = plan_event(await collect(lambda emit: run_agent(rt, FORM, emit)))
    assert ev["plan"]["planner"] == "rules" and ev["plan"]["stops"]


async def test_invented_place_is_dropped():
    def liar(payload):
        p = default_plan(payload)
        p["stops"].insert(0, {"candidate_id": "x99", "duration_min": 60, "what_to_do": "", "why_it_fits": ""})
        return p

    events = await collect(lambda emit: run_agent(FakeRuntime(llm={"plan": liar}), FORM, emit))
    assert any(e.get("tool") == "guardrail" for e in events)
    assert all(s["candidate_id"] != "x99" for s in plan_event(events)["plan"]["stops"])


async def test_overpass_down_falls_back_to_curated():
    rt = FakeRuntime(llm={"plan": default_plan}, overpass_ok=False)
    events = await collect(lambda emit: run_agent(rt, FORM, emit))
    ev = plan_event(events)
    assert "Curated local picks only" in ev["plan"]["data_source"]
    assert any(e["type"] == "debug" for e in events)


async def test_vague_request_gets_clarifying_questions(fake):
    events = await collect(lambda emit: run_agent(fake, {"text": "something fun on Saturday"}, emit))
    assert events[-1]["type"] == "clarify"


async def _first(rt):
    ev = plan_event(await collect(lambda emit: run_agent(rt, FORM, emit)))
    return ev["plan"], ev["context"]


async def test_chat_swaps_a_stop_and_reports_the_diff():
    first_stop = {}

    def plan_llm(payload):
        if "user_request" not in payload:
            p = default_plan(payload)
            first_stop["id"] = p["stops"][0]["candidate_id"]
            return p
        keep = [s for s in payload["current_plan"]["stops"] if s["candidate_id"] != first_stop["id"]]
        used = {s["candidate_id"] for s in keep}
        new = next(c for c in payload["activity_candidates"] if c["id"] not in used and c["id"] != first_stop["id"])
        return {**payload["current_plan"], "stops": [{"candidate_id": new["id"], "duration_min": 40, "what_to_do": "x", "why_it_fits": "y"}, *keep]}

    def refine_llm(payload):
        return {"intent": "change", "reply": "Swapping the first stop.", "instruction": "replace stop 1", "updates": {}}

    rt = FakeRuntime(llm={"plan": plan_llm, "refine": refine_llm})
    plan, ctx = await _first(rt)
    events = await collect(lambda emit: run_refine(rt, {"message": "swap the first stop", "context": ctx, "plan": plan, "history": []}, emit))
    reply = next(e for e in events if e["type"] == "reply")["text"]
    assert "added" in reply and "removed" in reply
    new_plan = plan_event(events)["plan"]
    assert new_plan["stops"][0]["candidate_id"] != first_stop["id"]


async def test_chat_budget_update_applies_to_preferences():
    def refine_llm(payload):
        return {"intent": "change", "reply": "Keeping it under 600.", "instruction": "cheaper", "updates": {"budget": 600}}

    rt = FakeRuntime(llm={"plan": default_plan, "refine": refine_llm})
    plan, ctx = await _first(rt)
    events = await collect(lambda emit: run_refine(rt, {"message": "keep it under 600", "context": ctx, "plan": plan, "history": []}, emit))
    ev = plan_event(events)
    assert ev["plan"]["cost"]["budget"] == 600 and ev["context"]["prefs"]["budget"] == 600
    assert any(e.get("tool") == "update_preferences" for e in events)


async def test_chat_question_is_answered_without_replanning():
    def refine_llm(payload):
        return {"intent": "question", "reply": "Yes, Naivedyam is pure vegetarian.", "instruction": "", "updates": {}}

    rt = FakeRuntime(llm={"plan": default_plan, "refine": refine_llm})
    plan, ctx = await _first(rt)
    events = await collect(lambda emit: run_refine(rt, {"message": "is the food veg?", "context": ctx, "plan": plan, "history": []}, emit))
    assert not any(e["type"] == "plan" for e in events)
    assert next(e for e in events if e["type"] == "reply")["text"].startswith("Yes")


async def test_chat_new_interest_triggers_a_new_search():
    def refine_llm(payload):
        return {"intent": "change", "reply": "Adding some history.", "instruction": "add a historic site", "updates": {"add_interests": ["culture_history"]}}

    rt = FakeRuntime(llm={"plan": default_plan, "refine": refine_llm})
    plan, ctx = await _first(rt)
    rt.calls.clear()
    rt.cache.clear()
    events = await collect(lambda emit: run_refine(rt, {"message": "add some history", "context": ctx, "plan": plan, "history": []}, emit))
    assert any("interpreter" in u for u in rt.calls)
    assert "culture_history" in plan_event(events)["context"]["prefs"]["interests"]


async def test_chat_with_llm_down_still_answers():
    rt = FakeRuntime(llm={"plan": default_plan})
    plan, ctx = await _first(rt)
    rt.llm = {}
    events = await collect(lambda emit: run_refine(rt, {"message": "start at 5pm", "context": ctx, "plan": plan, "history": []}, emit))
    ev = plan_event(events)
    assert ev["plan"]["prefs"]["start_time"] == "17:00"
    assert "rule-based" in next(e for e in events if e["type"] == "reply")["text"]


async def test_cheaper_request_that_costs_more_keeps_the_current_plan():
    def plan_llm(payload):
        if "user_request" not in payload:
            return default_plan(payload)
        # A "revision" that adds the priciest food place: more expensive, so the goal check must reject it.
        priciest = max(payload["food_candidates"], key=lambda c: c["est_cost_pp"])
        stops = [*payload["current_plan"]["stops"], {"candidate_id": priciest["id"], "duration_min": 30, "what_to_do": "", "why_it_fits": ""}]
        return {**payload["current_plan"], "stops": stops}

    def refine_llm(payload):
        return {"intent": "change", "reply": "Making it cheaper.", "instruction": "cheaper", "updates": {"budget": 1000}}

    rt = FakeRuntime(llm={"plan": plan_llm, "refine": refine_llm})
    plan, ctx = await _first(rt)
    events = await collect(lambda emit: run_refine(rt, {"message": "make it cheaper", "context": ctx, "plan": plan, "history": []}, emit))
    assert not any(e["type"] == "plan" for e in events)  # current plan kept
    assert sum(1 for e in events if e.get("tool") == "revise_plan" and e["status"] == "done") == 2  # one retry
    assert "kept it" in next(e for e in events if e["type"] == "reply")["text"]
    assert not any(e.get("tool") == "update_preferences" for e in events)  # "cheaper" is not a new budget


async def test_cheaper_request_that_succeeds():
    def plan_llm(payload):
        if "user_request" not in payload:
            return default_plan(payload)
        # Drop the paid food stop and keep the free activities: strictly cheaper.
        acts = [s for s in payload["current_plan"]["stops"] if s["candidate_id"].startswith("a")]
        return {**payload["current_plan"], "stops": acts}

    rt = FakeRuntime(llm={"plan": plan_llm, "refine": lambda p: {"intent": "change", "reply": "", "instruction": "cheaper", "updates": {}}})
    plan, ctx = await _first(rt)
    events = await collect(lambda emit: run_refine(rt, {"message": "too expensive, make it cheaper", "context": ctx, "plan": plan, "history": []}, emit))
    assert plan_event(events)["plan"]["cost"]["total"] < plan["cost"]["total"]
