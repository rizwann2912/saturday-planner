"""Tool: interpret_feedback. Reads one chat message about the current plan and decides what it is:
a change to the plan, a question about it, or a request for a new plan in another city. For changes
it also extracts structured preference updates (budget, time, interests, constraints...)."""
import json
import re

from .data import CONSTRAINT_KEYS, INTEREST_CATEGORIES
from .parse import parse_start_time

SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["change", "question", "new_plan"]},
        "reply": {"type": "string"},
        "instruction": {"type": "string"},
        "updates": {
            "type": "object",
            "properties": {
                "city": {"type": ["string", "null"]},
                "start_area": {"type": ["string", "null"]},
                "budget": {"type": ["number", "null"]},
                "available_minutes": {"type": ["number", "null"]},
                "start_time": {"type": ["string", "null"]},
                "group_size": {"type": ["number", "null"]},
                "energy": {"type": ["string", "null"]},
                "add_interests": {"type": "array", "items": {"type": "string"}},
                "remove_interests": {"type": "array", "items": {"type": "string"}},
                "add_constraints": {"type": "array", "items": {"type": "string"}},
                "remove_constraints": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    "required": ["intent", "reply", "instruction"],
}

SYSTEM = "\n".join([
    "You are the chat front-end of a Saturday outing planner. The user is talking about the CURRENT plan (given as JSON).",
    "Classify the message:",
    '- "change": they want something different (swap/remove/add a stop, cheaper, less travel, later start, longer somewhere, different food...).',
    '- "question": they only ask about the plan (why, how far, is it veg, what to order). Answer in reply using ONLY facts in the plan JSON; if the JSON does not say, say you are not sure.',
    '- "new_plan": they want to start over in a different city.',
    'For "change": instruction = a precise, short instruction for the planner that names the stops involved. reply = one short sentence saying what you will do.',
    'updates: include ONLY fields the message actually changes. budget = the new TOTAL budget as a number ("cheaper" alone is NOT a budget). '
    "available_minutes = new total minutes. start_time = 24h HH:MM. group_size = new number of people.",
    f"add_interests / remove_interests only from: {', '.join(INTEREST_CATEGORIES)}.",
    f"add_constraints / remove_constraints only from: {', '.join(CONSTRAINT_KEYS)}.",
    "Return ONLY JSON.",
])


def plan_for_llm(plan, prefs):
    return {
        "start_time": prefs["start_time"],
        "budget": prefs["budget"],
        "available_minutes": prefs["available_minutes"],
        "group_size": prefs["group_size"],
        "interests": prefs["interests"],
        "constraints": [k for k, v in prefs["constraints"].items() if v],
        "stops": [
            {"n": i + 1, "name": s.get("name"), "type": s.get("label"), "time": f"{s.get('start')}-{s.get('end')}", "cost": s.get("est_cost"),
             "veg": s.get("veg"), "why": s.get("why_it_fits"), "what_to_do": s.get("what_to_do"), "ride_min": (s.get("travel") or {}).get("min")}
            for i, s in enumerate(plan.get("stops") or [])
        ],
        "total_cost": (plan.get("cost") or {}).get("total"),
        "weather": plan.get("weather"),
    }


def clean_updates(u):
    u = u if isinstance(u, dict) else {}

    def pos_int(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return round(v) if v > 0 else None

    def pick(key, allowed):
        return [x for x in (u.get(key) or []) if isinstance(x, str) and x in allowed]

    return {
        "city": (u.get("city") or "").strip() or None,
        "start_area": (u.get("start_area") or "").strip() or None,
        "budget": pos_int(u.get("budget")),
        "available_minutes": pos_int(u.get("available_minutes")),
        "start_time": parse_start_time(u.get("start_time")),
        "group_size": pos_int(u.get("group_size")),
        "energy": u.get("energy") if u.get("energy") in ("low", "medium", "high") else None,
        "add_interests": pick("add_interests", INTEREST_CATEGORIES),
        "remove_interests": pick("remove_interests", INTEREST_CATEGORIES),
        "add_constraints": pick("add_constraints", CONSTRAINT_KEYS),
        "remove_constraints": pick("remove_constraints", CONSTRAINT_KEYS),
    }


def rule_updates(message):
    """Cheap deterministic hints that back up the LLM (and work when it is down)."""
    m = message.lower()
    u = {}
    t = re.search(r"\b(?:start|begin|leave|go)\b[^.]*?\b(?:at|by|from)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", m)
    if t:
        u["start_time"] = parse_start_time(t.group(1))
    b = re.search(r"(?:budget|under|max|only have|within)\s*(?:of|is|to)?\s*(?:₹|rs\.?|inr)?\s*(\d[\d,]*\s*k?)\b", m)
    if b:
        raw = b.group(1).replace(",", "").strip()
        val = round(float(raw[:-1]) * 1000) if raw.endswith("k") else int(raw)
        if val >= 50:
            u["budget"] = val
    return u


async def interpret_feedback(rt, message, plan, prefs, history):
    data, _ = await rt.llm_json(
        system=SYSTEM,
        user=json.dumps({"message": message, "conversation_so_far": (history or [])[-6:], "current_plan": plan_for_llm(plan, prefs)}, ensure_ascii=False),
        schema={"name": "feedback", "schema": SCHEMA},
        max_tokens=500,
        temperature=0.1,
        timeout=12,
    )
    intent = data.get("intent") if data.get("intent") in ("change", "question", "new_plan") else "change"
    updates = clean_updates(data.get("updates"))
    if not re.search(r"\d", message):  # "make it cheaper" is not a new budget; only a stated number is
        updates["budget"] = None
    for k, v in rule_updates(message).items():
        if v and not updates.get(k):
            updates[k] = v
    return {"intent": intent, "reply": str(data.get("reply") or ""), "instruction": str(data.get("instruction") or message), "updates": updates}
