"""The agent: a small, explicit workflow. Each step is a tool call that shows up in the trace.

The LLM is used where judgment is needed (reading the request, choosing and explaining the plan,
repairing it, understanding chat feedback); code does everything that must be exact (geo,
distances, money, validation).

run_agent  -> first plan from the form / free text.
run_refine -> one chat turn: change the plan, answer a question, or start over in another city.
Both stream events through `emit` and share build_plan (draft -> fit -> cost -> validate ->
repair -> trim/fill). The server keeps no state: each plan event carries a `context` that the
browser sends back with the next chat message.
"""
import asyncio
import copy
import json
import re
import time

from .data import FOOD_KINDS, MEAL_KINDS
from .geo import geocode_city, get_weather
from .parse import parse_user_preferences
from .places import fetch_places, rank_candidates
from .plan import (currency_for, estimate_cost, fit_skeleton, generate_draft_plan, rule_based_plan, schedule, validate_plan)
from .refine import interpret_feedback


class Tracer:
    def __init__(self, emit):
        self.emit = emit
        self.n = 0

    async def step(self, tool, detail, fn, summarize=lambda r: ""):
        self.n += 1
        sid, t0 = self.n, time.time()
        await self.emit({"type": "step", "id": sid, "tool": tool, "status": "running", "detail": detail})
        try:
            out = await fn()
        except Exception as e:
            await self.emit({"type": "step", "id": sid, "tool": tool, "status": "error", "detail": detail, "result": str(e), "ms": round((time.time() - t0) * 1000)})
            raise
        await self.emit({"type": "step", "id": sid, "tool": tool, "status": "done", "detail": detail, "result": summarize(out), "ms": round((time.time() - t0) * 1000)})
        return out

    async def note(self, tool, result):
        self.n += 1
        await self.emit({"type": "step", "id": self.n, "tool": tool, "status": "done", "detail": "", "result": result, "ms": 0})


def _errors(check):
    return [i for i in check["issues"] if i["severity"] == "error"]


def summarize_check(c):
    e = _errors(c)
    w = [i for i in c["issues"] if i["severity"] == "warn"]
    return f"{'PASS' if c['ok'] else 'FAIL'} · {c['used_minutes']} min used · {len(e)} error(s){': ' + ', '.join(x['code'] for x in e) if e else ''} · {len(w)} warning(s)"


def _model_name(model):
    return model.split("/")[-1]


# ---------------------------------------------------------------- first plan

async def run_agent(rt, inp, emit):
    tr = Tracer(emit)

    def parse_summary(r):
        p, used = r["prefs"], r["used"]
        cons = [k for k, v in p["constraints"].items() if v]
        llm = f" · mood read by {_model_name(used['model'])}" if used["llm"] else " · LLM unavailable, rules only" if used["llm_error"] else ""
        return (f"{p['city'] or 'city ?'} · budget {p['budget']} · {p['available_minutes']} min from {p['start_time']} · energy {p['energy']} · "
                f"interests [{', '.join(p['interests'])}] · constraints [{', '.join(cons) or 'none'}]{llm}")

    # 1. Understand the request.
    parsed = await tr.step("parse_user_preferences", "Reading city, budget, time, mood, interests and constraints",
                           lambda: parse_user_preferences(rt, inp), parse_summary)
    prefs, questions, assumptions, used = parsed["prefs"], parsed["questions"], parsed["assumptions"], parsed["used"]

    # 2. Ask before guessing, but only about what blocks a good plan.
    if questions and not inp.get("skip_clarify"):
        await emit({"type": "clarify", "questions": questions, "partial": prefs})
        return
    if not prefs.get("city"):
        await emit({"type": "error", "code": "no_city", "message": "I need a city to plan anything. Add one and try again."})
        return

    # 3. Where is this?
    area = f' and "{prefs["start_area"]}"' if prefs.get("start_area") else ""
    geo = await tr.step("geocode_city", f'Finding "{prefs["city"]}"{area}', lambda: geocode_city(rt, prefs["city"], prefs.get("start_area")),
                        lambda g: f"{g['name']}, {g.get('admin') or ''} {g.get('country') or ''} ({g['lat']:.3f}, {g['lon']:.3f}) · start: {g['start']['label']}" if g else "not found")
    if not geo:
        await emit({"type": "error", "code": "city_not_found", "message": f'I couldn\'t find a city called "{prefs["city"]}". Check the spelling or try a nearby larger city.'})
        return
    cur = currency_for(geo["country_code"], prefs)
    if not geo["start"]["known"]:
        assumptions.append("No starting area given, so travel is counted from the first stop. Add your area for door-to-door timing.")
    if cur["cheap"]:
        assumptions.append("Tight budget, so rides are planned by bus / metro.")

    # 4. Weather + places in parallel (independent tools).
    async def weather_or_none():
        try:
            return await get_weather(rt, geo["lat"], geo["lon"])
        except Exception:  # noqa: BLE001 - plan without a forecast
            return None

    weather, places = await asyncio.gather(
        tr.step("get_weather", "Saturday forecast (Open-Meteo)", weather_or_none,
                lambda w: f"{w['date']}: {w['summary']}, {w['t_min']}–{w['t_max']}°C, {w['rain_chance']}% rain → {w['note']}" if w else "forecast unavailable, continuing without it"),
        tr.step("get_activity_options + get_food_options", f"Real places from OpenStreetMap near {geo['start']['label']}", lambda: fetch_places(rt, geo, prefs),
                lambda p: f"{len(p['activities'])} activities, {len(p['food'])} food places · {p['source']}"),
    )
    if places.get("error"):
        await emit({"type": "debug", "tool": "get_activity_options", "detail": places["error"]})

    # 5. Fallback: widen the search if the area is thin.
    shortlist = rank_candidates(places, prefs, weather)
    if len(shortlist["activities"]) < 2 or len(shortlist["food"]) < 1:
        places = await tr.step("widen_search", "Too few matches nearby, searching a wider radius", lambda: fetch_places(rt, geo, prefs, weather, 2.2),
                               lambda p: f"{len(p['activities'])} activities, {len(p['food'])} food places within {p['radius']['r_act'] / 1000:.0f} km · {p['source']}")
        shortlist = rank_candidates(places, prefs, weather)
    await tr.note("rank_candidates", f"Shortlisted {len(shortlist['activities'])} activities + {len(shortlist['food'])} food places "
                                     f"(scored on interests, distance, mood, constraints{', weather' if weather else ''})")

    if not shortlist["activities"] and not shortlist["food"]:
        await emit({"type": "plan", "plan": generic_fallback(prefs, geo, weather, assumptions, cur, places)})
        return
    res = await build_plan(rt, tr, prefs=prefs, geo=geo, weather=weather, shortlist=shortlist, cur=cur, assumptions=assumptions, used=used, source=places["source"])
    await emit({"type": "plan", "plan": res["plan"], "context": res["context"]})


# ---------------------------------------------------------------- shared planning pipeline

async def build_plan(rt, tr, *, prefs, geo, weather, shortlist, cur, assumptions, used, source, draft=None, keep_title=None):
    by_id = {c["id"]: c for c in shortlist["activities"] + shortlist["food"]}

    # 6. Draft with the LLM (rule-based planner if the LLM is down).
    planner = "llm"
    try:
        if draft:
            skeleton, _ = await draft()
        else:
            skeleton, _ = await tr.step("generate_plan", "LLM picks places from the shortlist, orders them and explains each choice",
                                        lambda: generate_draft_plan(rt, prefs, geo, weather, shortlist, cur),
                                        lambda r: f"{len(r[0]['stops'])} stops drafted by {_model_name(r[1])}")
    except Exception:  # noqa: BLE001
        planner = "rules"

        async def rules():
            return rule_based_plan(prefs, shortlist, geo, cur)

        skeleton = await tr.step("rule_based_planner", "LLM unavailable, using the deterministic planner", rules, lambda s: f"{len(s['stops'])} stops")
    invented = [s for s in skeleton["stops"] if s["candidate_id"] not in by_id]
    if invented:
        await tr.note("guardrail", f"Dropped {len(invented)} stop(s) that were not in the candidate list (no invented places).")

    # 7. Fit durations in code, compute times/costs, then validate.
    skeleton, changes = fit_skeleton(skeleton, by_id, prefs, geo, cur)
    await tr.note("fit_schedule", "; ".join(changes) if changes else "Durations already fit the time window")
    stops = schedule(skeleton, by_id, prefs, geo, cur)

    async def cost_fn():
        return estimate_cost(stops, prefs, cur)

    cost = await tr.step("estimate_cost", "Entry, food and rides, plus a 10% buffer", cost_fn,
                         lambda c: f"{c['currency']}{c['total']} of {c['currency']}{c['budget']} (places {c['currency']}{c['places']}, rides {c['currency']}{c['travel']}, buffer {c['currency']}{c['buffer']})")

    async def check_fn(st=stops, co=cost, sk=skeleton):
        return validate_plan(st, co, prefs, weather, sk)

    check = await tr.step("validate_plan", "Time, budget, constraints, crowding, weather, travel", check_fn, summarize_check)

    # 8. Self-correct once with the validator's feedback.
    if not check["ok"] and planner == "llm":
        try:
            errs = [i["msg"] for i in _errors(check)]
            # Show the model the numbers code computed, so it can see where the time and money went.
            errs.append("Computed schedule: " + "; ".join(f"{s['name']}: ride {s['travel']['min']} min ({cur['sym']}{s['travel']['cost']}) + stay {s['duration_min']} min, {cur['sym']}{s['est_cost']}" for s in stops)
                        + f". Total {check['used_minutes']} of {prefs['available_minutes']} min, {cur['sym']}{cost['total']} of {cur['sym']}{prefs['budget']}. "
                        "Rides between far-apart places are what cost time: choose places close to each other, or fewer stops.")
            sk2, _ = await tr.step("repair_plan", f"Sending {len(errs)} validator error(s) back to the LLM",
                                   lambda: generate_draft_plan(rt, prefs, geo, weather, shortlist, cur, feedback=errs, previous=skeleton),
                                   lambda r: f"{len(r[0]['stops'])} stops in revised draft")
            sk2, _ = fit_skeleton(sk2, by_id, prefs, geo, cur)
            st2 = schedule(sk2, by_id, prefs, geo, cur)
            co2 = estimate_cost(st2, prefs, cur)
            ch2 = await tr.step("validate_plan", "Re-checking the revised plan", lambda: check_fn(st2, co2, sk2), summarize_check)
            if len(_errors(ch2)) <= len(_errors(check)) and st2:
                skeleton, stops, cost, check = sk2, st2, co2, ch2
        except Exception:  # noqa: BLE001 - keep the first draft and trim below
            pass

    # 9. Last resort: trim deterministically until the hard rules pass.
    if not check["ok"]:
        before = len(stops)
        r = trim(skeleton, by_id, prefs, geo, cur, weather)
        if r["stops"]:
            skeleton, stops, cost, check = r["skeleton"], r["stops"], r["cost"], r["check"]
            await tr.note("trim_plan", f"Removed {before - len(stops)} stop(s) to satisfy time/budget/constraints → {'now valid' if check['ok'] else 'best possible, see warnings'}")

    # 10. If the plan is now too thin (often after trimming), fill it with nearby places that fit.
    if any(i["code"] in ("short", "no_food") for i in check["issues"]):
        before = len(stops)
        r = fill(skeleton, by_id, shortlist, prefs, geo, cur, weather, check)
        if len(r["stops"]) > before:
            skeleton, stops, cost, check = r["skeleton"], r["stops"], r["cost"], r["check"]
            await tr.note("fill_plan", f"Added {len(stops) - before} nearby stop(s) that fit the remaining time and budget → {'valid' if check['ok'] else 'best possible, see warnings'}")

    # Guardrail on the LLM's prose: drop trade-offs that contradict the computed numbers.
    def tidy(t):
        t = re.sub(r"^[\s,;.:-]+", "", str(t))
        return t[:1].upper() + t[1:]

    over_budget = cost["total"] > prefs["budget"]
    tradeoffs = [t for t in map(tidy, skeleton.get("tradeoffs") or []) if len(t) > 3 and (over_budget or not re.search(r"over (the |your )?budget|slightly over|exceed", t, re.I))]
    tips = [t for t in map(tidy, skeleton.get("tips") or []) if len(t) > 3]
    title = keep_title or re.sub(r"^[\W_]+", "", skeleton.get("title") or "")
    if not title or len(title) > 70:
        title = f"Your Saturday in {geo['name']}"

    plan = {
        "title": title, "summary": skeleton.get("summary") or "", "city": geo["name"] + (f", {geo['admin']}" if geo.get("admin") else ""),
        "start": geo["start"], "weather": weather, "stops": stops, "cost": cost, "check": check, "tradeoffs": tradeoffs, "tips": tips,
        "assumptions": assumptions, "data_source": source, "planner": planner,
        "prefs": {**prefs, "constraints": [k for k, v in prefs["constraints"].items() if v]}, "parse": used,
    }
    context = {"prefs": prefs, "geo": geo, "weather": weather, "shortlist": shortlist, "skeleton": {**skeleton, "title": title}, "assumptions": assumptions, "source": source}
    return {"plan": plan, "context": context, "skeleton": skeleton, "stops": stops, "cost": cost, "check": check, "planner": planner}


# ---------------------------------------------------------------- chat refinement

def _next_ids(shortlist):
    nums = [int(m.group(1)) for c in shortlist["activities"] + shortlist["food"] if (m := re.match(r"[af](\d+)$", c["id"]))]
    return (max(nums) if nums else 0) + 1


def merge_shortlists(old, fresh):
    """Merge a new search into the current shortlist. New places get fresh ids, so the ids in the
    current plan stay valid."""
    names = {c["name"].lower() for c in old["activities"] + old["food"]}
    n = _next_ids(old)
    out = {"activities": list(old["activities"]), "food": list(old["food"])}
    for key, prefix in (("activities", "a"), ("food", "f")):
        for c in fresh[key]:
            if c["name"].lower() in names:
                continue
            names.add(c["name"].lower())
            out[key].append({**c, "id": f"{prefix}{n}"})
            n += 1
    return out


def apply_updates(prefs, u):
    changed = []
    for k in ("budget", "available_minutes", "start_time", "group_size", "energy"):
        if u.get(k) is not None and u[k] != prefs.get(k):
            changed.append(f"{k.replace('_', ' ')} {prefs.get(k)} → {u[k]}")
            prefs[k] = u[k]
    new_interests = [i for i in u["add_interests"] if i not in prefs["interests"]]
    removed = [i for i in u["remove_interests"] if i in prefs["interests"]]
    prefs["interests"] = [i for i in prefs["interests"] if i not in removed] + new_interests
    if new_interests or removed:
        changed.append(f"interests → {', '.join(prefs['interests'])}")
    before = dict(prefs["constraints"])
    for k in u["add_constraints"]:
        prefs["constraints"][k] = True
    for k in u["remove_constraints"]:
        prefs["constraints"][k] = False
    if before != prefs["constraints"]:
        changed.append(f"constraints → {', '.join(k for k, v in prefs['constraints'].items() if v) or 'none'}")
    return changed, new_interests


async def run_refine(rt, body, emit):
    tr = Tracer(emit)
    ctx = body.get("context") or {}
    message = (body.get("message") or "").strip()
    history = body.get("history") or []
    plan = body.get("plan") or {}
    if not message:
        await emit({"type": "reply", "text": "Tell me what you'd like to change."})
        return
    if not all(k in ctx for k in ("prefs", "geo", "shortlist")):
        await emit({"type": "reply", "text": "I lost track of the plan. Please plan again, then ask for changes here."})
        return
    prefs = copy.deepcopy(ctx["prefs"])
    geo, weather, old_shortlist = ctx["geo"], ctx.get("weather"), ctx["shortlist"]
    old_skeleton = ctx.get("skeleton") or {"stops": []}

    # 1. Understand the message (falls back to "treat it as a change request" if the LLM is down).
    def fb_summary(f):
        u = [f"{k}={'/'.join(v) if isinstance(v, list) else v}" for k, v in f["updates"].items() if (v if isinstance(v, list) else v is not None)]
        return f"{f['intent']}{' → ' + f['instruction'] if f['intent'] == 'change' else ''}{' · updates: ' + ', '.join(u) if u else ''}"

    try:
        fb = await tr.step("interpret_feedback", f'"{message[:80]}"', lambda: interpret_feedback(rt, message, plan, prefs, history), fb_summary)
    except Exception:  # noqa: BLE001
        from .refine import clean_updates, rule_updates
        fb = {"intent": "change", "reply": "", "instruction": message, "updates": {**clean_updates({}), **rule_updates(message)}}
        await tr.note("interpret_feedback", "LLM unavailable; passing your message straight to the planner")

    if fb["intent"] == "question":
        await emit({"type": "reply", "text": fb["reply"] or "I'm not sure about that from the map data I have."})
        return
    u = fb["updates"]
    if fb["intent"] == "new_plan" and u.get("city") and u["city"].lower() != str(prefs.get("city")).lower():
        await emit({"type": "reply", "text": f"Starting a fresh plan for {u['city']}, keeping your other preferences."})
        await run_agent(rt, {
            "city": u["city"], "start_area": u.get("start_area"), "budget": u.get("budget") or prefs["budget"],
            "available_time": f"{u.get('available_minutes') or prefs['available_minutes']} min", "start_time": u.get("start_time") or prefs["start_time"],
            "group_size": u.get("group_size") or prefs["group_size"], "mood": prefs.get("mood"), "interests": prefs["interests"],
            "constraints": [k.replace("_", " ") for k, v in prefs["constraints"].items() if v], "skip_clarify": True,
        }, emit)
        return

    # 2. Apply structured preference updates.
    changed, new_interests = apply_updates(prefs, u)
    if changed:
        await tr.note("update_preferences", " · ".join(changed))

    need_search = bool(new_interests)
    if u.get("start_area") and u["start_area"] != prefs.get("start_area"):
        g = await tr.step("geocode_city", f'New starting area "{u["start_area"]}"', lambda: geocode_city(rt, prefs["city"], u["start_area"]),
                          lambda g: f"start: {g['start']['label']}" if g else "not found")
        if g and g["start"]["known"]:
            geo, prefs["start_area"], need_search = g, u["start_area"], True
            changed.append(f"start area → {u['start_area']}")
    cur = currency_for(geo["country_code"], prefs)

    # New interest or new area: search again and merge with what we already had.
    source = ctx.get("source") or ""
    shortlist = old_shortlist
    if need_search:
        what = ", ".join(new_interests) or "places"
        fresh = await tr.step("get_activity_options + get_food_options", f"Searching for {what} near {geo['start']['label']}", lambda: fetch_places(rt, geo, prefs, weather),
                              lambda p: f"{len(p['activities'])} activities, {len(p['food'])} food places · {p['source']}")
        source = fresh["source"]
        shortlist = merge_shortlists(old_shortlist, fresh)
    shortlist = rank_candidates(shortlist, prefs, weather, 18, 12)
    # Keep the current plan's places available, so "keep the rest" is always possible.
    keep = {s["candidate_id"] for s in old_skeleton.get("stops") or []}
    for c in old_shortlist["activities"] + old_shortlist["food"]:
        if c["id"] in keep:
            lst = shortlist["food"] if c["kind"] in FOOD_KINDS else shortlist["activities"]
            if not any(x["id"] == c["id"] for x in lst):
                lst.append(c)
    await tr.note("rank_candidates", f"{len(shortlist['activities'])} activities + {len(shortlist['food'])} food places available for the revision")

    # 3. Revise with the LLM, then the shared fit / cost / validate / repair pipeline.
    sym = cur["sym"]
    old_cost = (plan.get("cost") or {}).get("total")
    old_travel = sum(((s.get("travel") or {}).get("min") or 0) for s in plan.get("stops") or [])
    goal = goal_of(message)
    user_change = {"message": message, "instruction": fb["instruction"], "history": history[-6:]}
    if goal == "cost" and old_cost is not None:
        user_change["requirement"] = f"The revised plan must cost less in total than the current {sym}{old_cost}: prefer free places and cheaper food, keep rides short."
    elif goal == "travel":
        user_change["requirement"] = f"The revised plan must spend less time on rides than the current {old_travel} min: choose places close to each other, or fewer stops."

    def drafter(change):
        return lambda: tr.step("revise_plan", "LLM applies your change to the current plan",
                               lambda: generate_draft_plan(rt, prefs, geo, weather, shortlist, cur, previous=old_skeleton, user_change=change),
                               lambda r: f"{len(r[0]['stops'])} stops in the revised plan ({_model_name(r[1])})")

    stale = {"budget": r"budget", "available_minutes": r"time window", "start_time": r"Start time", "start_area": r"starting area"}
    assumptions = [a for a in ctx.get("assumptions") or [] if not any(u.get(k) and re.search(p, a, re.I) for k, p in stale.items())]
    kw = dict(prefs=prefs, geo=geo, weather=weather, shortlist=shortlist, cur=cur, assumptions=assumptions, used=None, source=source, keep_title=old_skeleton.get("title"))
    res = await build_plan(rt, tr, draft=drafter(user_change), **kw)

    # 4. Check the change did what was asked (computed, not claimed). One retry with the numbers.
    def met(r):
        if goal == "cost" and old_cost is not None:
            return r["cost"]["total"] < old_cost
        if goal == "travel":
            return r["check"]["travel_minutes"] < old_travel
        return True

    if not met(res) and res["planner"] == "llm":
        got = f"{sym}{res['cost']['total']} (current plan {sym}{old_cost})" if goal == "cost" else f"{res['check']['travel_minutes']} min of rides (current plan {old_travel} min)"
        await tr.note("check_goal", f"Revision did not achieve '{goal_label(goal)}': {got}. Retrying once with these numbers.")
        retry = {**user_change, "requirement": f"{user_change.get('requirement', '')} Your last attempt gave {got}, which does not meet this. Swap the most expensive or farthest stop for a cheaper or closer one."}
        res2 = await build_plan(rt, tr, draft=drafter(retry), **kw)
        if met(res2):
            res = res2
    if not met(res):
        await tr.note("check_goal", f"Could not achieve '{goal_label(goal)}'; kept the current plan.")
        best = f"{sym}{old_cost}" if goal == "cost" else f"{old_travel} min of rides"
        await emit({"type": "reply", "text": f"I couldn't find a version that is {goal_label(goal)} than your current plan ({best}) with the places nearby, so I kept it as it is. "
                                             "You could drop a stop, or tell me which stop to swap."})
        return
    await emit({"type": "plan", "plan": res["plan"], "context": res["context"]})

    # 5. Tell the user what actually changed (computed from the two plans, not claimed by the model).
    names = {c["id"]: c["name"] for c in old_shortlist["activities"] + old_shortlist["food"] + shortlist["activities"] + shortlist["food"]}
    before = [s["candidate_id"] for s in old_skeleton.get("stops") or []]
    after = [s["candidate_id"] for s in res["skeleton"]["stops"]]
    added = [names.get(i, i) for i in after if i not in before]
    removed = [names.get(i, i) for i in before if i not in after]
    parts = []
    if added:
        parts.append(f"added {', '.join(added)}")
    if removed:
        parts.append(f"removed {', '.join(removed)}")
    if not added and not removed and before != after:
        parts.append("reordered the stops")
    parts += changed
    new_cost = res["cost"]["total"]
    cost_line = f"Cost {sym}{old_cost} → {sym}{new_cost}." if old_cost is not None and old_cost != new_cost else f"Cost {sym}{new_cost}."
    if goal == "travel":
        cost_line += f" Rides {old_travel} → {res['check']['travel_minutes']} min."
    warn = "" if res["check"]["ok"] else " Some checks still warn; see Checks in the plan."
    if res["planner"] == "rules":
        text = f"The language model is unavailable right now, so I rebuilt the plan with the rule-based planner. {cost_line}"
    elif parts:
        text = f"Done: {'; '.join(parts)}. {cost_line}{warn}"
    else:
        old_dur = [s.get("duration_min") for s in old_skeleton.get("stops") or []]
        new_dur = [s.get("duration_min") for s in res["skeleton"]["stops"]]
        text = (f"Same places, adjusted timings and notes. {cost_line}{warn}" if old_dur != new_dur
                else f'I kept the plan as it was: nothing nearby fit "{message}" better within your time and budget. Try naming a type of place, a budget or a time.')
    await emit({"type": "reply", "text": text})


GOALS = (
    ("cost", r"cheap|less money|save money|budget[- ]friendly|lower (the )?cost|too expensive|costly|spend less"),
    ("travel", r"less travel|less (time )?(on|in) (the )?(road|auto|cab|traffic)|closer|nearer|too far|walkable|walking distance|fewer rides"),
)


def goal_of(message):
    """Changes code can verify: 'cheaper' must lower the total, 'less travel' must cut ride time."""
    return next((g for g, pattern in GOALS if re.search(pattern, message, re.I)), None)


def goal_label(goal):
    return {"cost": "cheaper", "travel": "less travel"}.get(goal, goal)


# ---------------------------------------------------------------- deterministic repairs

def trim(skeleton, by_id, prefs, geo, cur, weather):
    c = prefs["constraints"]

    def bad(cid):
        x = by_id.get(cid)
        return (not x or ((c.get("vegetarian") or c.get("vegan")) and x.get("veg") == "non_veg_focused")
                or (c.get("avoid_crowds") and x["crowd_risk"]))

    seen, lst = set(), []
    for s in skeleton.get("stops") or []:
        if not bad(s["candidate_id"]) and s["candidate_id"] not in seen:
            seen.add(s["candidate_id"])
            lst.append(s)

    def is_food(s):
        return by_id[s["candidate_id"]]["kind"] in ("restaurant", "cafe", "fast_food", "dessert")

    sk = {**skeleton, "stops": lst}
    stops = schedule(sk, by_id, prefs, geo, cur)
    cost = estimate_cost(stops, prefs, cur)
    check = validate_plan(stops, cost, prefs, weather, sk)
    while not check["ok"] and len(lst) > 1:
        # Drop the most expensive stop first (keeping at least one meal unless money is the problem).
        budget_err = any(i["code"] in ("budget", "budget_unexplained") for i in check["issues"])
        foods = sum(1 for s in lst if is_food(s))
        removable = [s for s in lst if budget_err or not is_food(s) or foods > 1] or [lst[-1]]
        victim = max(removable, key=lambda s: by_id[s["candidate_id"]]["est_cost_pp"])
        lst = [s for s in lst if s is not victim]
        sk = {**skeleton, "stops": lst, "tradeoffs": [*(skeleton.get("tradeoffs") or []), f"Dropped {by_id[victim['candidate_id']]['name']} to stay within your time and budget."]}
        stops = schedule(sk, by_id, prefs, geo, cur)
        cost = estimate_cost(stops, prefs, cur)
        check = validate_plan(stops, cost, prefs, weather, sk)
    return {"skeleton": sk, "stops": stops, "cost": cost, "check": check}


def fill(skeleton, by_id, shortlist, prefs, geo, cur, weather, check0):
    sk = skeleton
    stops = schedule(sk, by_id, prefs, geo, cur)
    cost = estimate_cost(stops, prefs, cur)
    check = check0
    c = prefs["constraints"]
    used = {s["candidate_id"] for s in sk.get("stops") or []}

    def ok(x):
        return (x["id"] not in used and not ((c.get("vegetarian") or c.get("vegan")) and x.get("veg") in ("non_veg_focused", "unknown"))
                and not (c.get("avoid_crowds") and x["crowd_risk"]) and not (c.get("no_alcohol") and x["alcohol"]))

    for _ in range(3):
        last = stops[-1] if stops else geo["start"]
        has_meal = any(s["kind"] in MEAL_KINDS for s in stops)
        pool = []
        for x in shortlist["food"] + shortlist["activities"]:
            if not ok(x):
                continue
            d = ((x["lat"] - last["lat"]) ** 2 + (x["lon"] - last["lon"]) ** 2) ** 0.5 * 111
            if d < 6:
                pool.append((0 if (not has_meal and x["kind"] in MEAL_KINDS) else 1, d, x))
        pool.sort(key=lambda p: (p[0], p[1]))
        added = False
        for _, _, x in pool:
            if x["kind"] in MEAL_KINDS:
                why = f"A {x['label'].lower()} close to your previous stop{' with vegetarian food' if c.get('vegetarian') else ''}, so you can eat without a long ride."
            else:
                interests = ", ".join(i for i in x["interests"] if i in prefs["interests"]) or "exploring"
                why = f"Close to your previous stop and fits your interest in {interests}{'' if x['est_cost_pp'] else ', and it is free'}."
            trial = {**sk, "stops": [*(sk.get("stops") or []), {"candidate_id": x["id"], "duration_min": x["duration_min"], "what_to_do": f"Take your time at {x['name']}.", "why_it_fits": why}]}
            st = schedule(trial, by_id, prefs, geo, cur)
            co = estimate_cost(st, prefs, cur)
            ch = validate_plan(st, co, prefs, weather, trial)
            if len(_errors(ch)) <= len(_errors(check)) and not any(i["code"] in ("time", "budget", "budget_unexplained") for i in ch["issues"]):
                sk, stops, cost, check = trial, st, co, ch
                used.add(x["id"])
                added = True
                break
        if not added or not any(i["code"] in ("short", "no_food") for i in check["issues"]):
            break
    return {"skeleton": sk, "stops": stops, "cost": cost, "check": check}


def generic_fallback(prefs, geo, weather, assumptions, cur, places):
    sym = cur["sym"]
    veg = "vegetarian " if prefs["constraints"].get("vegetarian") else ""
    return {
        "title": f"A simple Saturday in {geo['name']}",
        "summary": "I could not find mapped places matching your filters near you, so here is a fallback plan you can fill in with places you know.",
        "city": geo["name"], "start": geo["start"], "weather": weather, "stops": [],
        "fallback_steps": [
            f"{prefs['start_time']}: start with a slow walk in the nearest park or a quiet street (free).",
            f"About an hour in: sit-down {veg}meal at a local place you trust (about {sym}{round(prefs['budget'] * 0.4)}).",
            f"Then something for your interests ({', '.join(prefs['interests'])}): a bookshop, gallery or café within 2 km.",
            "End with dessert or chai and head home before you feel drained.",
        ],
        "cost": {"total": 0, "budget": prefs["budget"], "currency": sym, "places": 0, "travel": 0, "buffer": 0, "note": "No specific places, so no estimate."},
        "check": {"ok": True, "issues": [{"severity": "warn", "code": "fallback", "msg": f"No places found ({places['source']}{': ' + places['error'] if places.get('error') else ''})."}], "used_minutes": 0, "travel_minutes": 0},
        "tradeoffs": ["Generic plan because the map data had nothing matching nearby."],
        "tips": ["Try a larger nearby city, or remove a constraint, for specific suggestions."],
        "assumptions": assumptions, "data_source": places["source"], "planner": "fallback",
        "prefs": {**prefs, "constraints": [k for k, v in prefs["constraints"].items() if v]},
    }


def dumps(ev):
    return json.dumps(ev, ensure_ascii=False, default=str)
