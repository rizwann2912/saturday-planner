"""Tool: parse_user_preferences.

Rules first (deterministic, never fail), then the LLM fills gaps from free text and reads the mood.
Explicit form values always win over anything the LLM infers. Missing city or intent -> clarifying
questions; anything else missing -> a sensible default that is listed as an assumption.
"""
import json
import re

from .data import INTEREST_CATEGORIES

INTEREST_SYNONYMS = {
    "food": r"\bfood(ie)?s?\b|\beat(ing)?\b|restaurant|dinner|lunch|brunch|dessert|chaat|biryani|snack|cuisine",
    "coffee": r"coffee|\bcaf(e|é)s?\b|\btea\b|\bchai\b",
    "music": r"music|\bgigs?\b|concert|jazz|live band|\bindie\b|karaoke",
    "walks": r"\bwalk(s|ing)?\b|stroll|wander",
    "nature": r"nature|\bparks?\b|garden|\blakes?\b|greenery|\btrees\b|outdoors?|sunset|\bhike\b|\btrek\b",
    "art": r"\barts?\b|gallery|galleries|exhibit|theatre|theater|painting|\bcrafts?\b",
    "culture_history": r"history|historic|heritage|monument|\bforts?\b|culture|museum",
    "books": r"\bbooks?\b|bookstore|library|\breading\b",
    "shopping": r"shopping|\bshops?\b|\bmarkets?\b|\bmalls?\b|thrift|flea",
    "movies": r"\bmovies?\b|\bfilms?\b|cinema",
    "games": r"\bgames?\b|gaming|bowling|arcade|escape room",
    "nightlife": r"night ?life|\bpubs?\b|\bbars?\b|\bclubs?\b|\bdrinks\b|brewery",
    "spiritual": r"temple|spiritual|church|mosque|gurudwara|meditat",
}
_SYN = {k: re.compile(v, re.I) for k, v in INTEREST_SYNONYMS.items()}
_NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_minutes(v):
    if v is None or v == "":
        return None
    if _is_num(v):
        return int(v) if v > 24 else round(v * 60)
    s = str(v).lower()
    if re.search(r"half ?a?n? ?day", s):
        return 300
    if re.search(r"full ?day|whole day|all day", s):
        return 600
    if ("evening" in s or "afternoon" in s) and not re.search(r"\d", s):
        return 240
    rng = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(h|hr|hour)", s)
    if rng:
        return round((float(rng.group(1)) + float(rng.group(2))) / 2 * 60)
    h = re.search(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)\b", s)
    m = re.search(r"(\d+)\s*(m|min|mins|minutes)\b", s)
    total = (float(h.group(1)) * 60 if h else 0) + (int(m.group(1)) if m else 0)
    if total:
        return round(total)
    bare = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", s)
    return round(float(bare.group(1)) * 60) if bare else None


def parse_budget(v):
    if v is None or v == "":
        return None
    if _is_num(v):
        return round(v)
    s = str(v).lower().replace(",", "")
    k = re.search(r"(\d+(?:\.\d+)?)\s*k\b", s)
    if k:
        return round(float(k.group(1)) * 1000)
    n = re.search(r"(\d+(?:\.\d+)?)", s)
    return round(float(n.group(1))) if n else None


def parse_start_time(v):
    if not v:
        return None
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", str(v).lower().strip())
    if not m:
        return None
    h, mins = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3) == "pm" and h < 12:
        h += 12
    if m.group(3) == "am" and h == 12:
        h = 0
    if h > 23 or mins > 59:
        return None
    return f"{h:02d}:{mins:02d}"


def constraints_from_text(items):
    t = (" | ".join(items) if isinstance(items, list) else str(items or "")).lower()
    return {
        "vegetarian": bool(re.search(r"\bveg(etarian)?\b|no meat|jain", t)) and not re.search(r"non[- ]?veg", t),
        "vegan": "vegan" in t,
        "avoid_crowds": bool(re.search(r"crowd|quiet|calm|peaceful|not busy|less people", t)),
        "no_alcohol": bool(re.search(r"no (alcohol|drinks|booze)|sober|teetotal|don'?t drink", t)),
        "wheelchair": bool(re.search(r"wheelchair|accessib|mobility", t)),
        "kid_friendly": bool(re.search(r"kid|child|family", t)),
        "avoid_long_travel": bool(re.search(r"no long travel|nearby|close by|walking distance|avoid travel|stay nearby", t)),
    }


def interests_from_text(items):
    t = " | ".join(items) if isinstance(items, list) else str(items or "")
    return [c for c in INTEREST_CATEGORIES if _SYN[c].search(t)]


def energy_from_mood(mood):
    m = str(mood or "").lower()
    if re.search(r"tired|exhausted|lazy|low energy|chill|relax|slow|sleepy|drained|burnt", m):
        return "low"
    if re.search(r"energetic|pumped|adventur|hyper|active|excited|party", m):
        return "high"
    return "medium"


def budget_from_free_text(free):
    """'around 1500 total', '₹2k', 'budget of 800', '1500 rupees' -> number. Ignores '3 hours'."""
    not_time = r"(?!\s*(?:h|hr|hrs|hour|hours|min|mins|minutes|pm|am|people|of us|friends)\b)"
    b = re.search(rf"(?:₹|rs\.?|inr|budget(?: of| is)?|around|about|under|max)\s*(\d[\d,]*(?:\.\d+)?\s*k?)\b{not_time}", free, re.I) or re.search(
        r"\b(\d[\d,]{2,}|\d+(?:\.\d+)?\s*k)\s*(?:rs|rupees|inr|bucks|total|budget)\b", free, re.I
    )
    val = parse_budget(b.group(1)) if b else None
    return val if val and val >= 50 else None


def group_from_free_text(free):
    size = None
    if re.search(
        r"\bwith (a|my|one) (friend|buddy|partner|wife|husband|girlfriend|boyfriend|date|colleague|sister|brother|mom|mother|dad|father)\b|\bcouple\b|\bthe two of us\b",
        free,
        re.I,
    ):
        size = 2
    n = re.search(r"\b(\d+|two|three|four|five|six) (of us|people|friends)\b", free, re.I)
    if n:
        word = n.group(1).lower()
        size = _NUM_WORDS.get(word) or int(word) + (1 if "friends" in n.group(2).lower() else 0)
    return size


def city_from_free_text(free):
    explicit = re.search(r"\bcity:\s*([^.\n]+)", free, re.I)  # answer to the clarifying question
    if explicit:
        return explicit.group(1).strip()
    m = re.search(r"\b(?:in|at|visiting|from)\s+([A-Z][a-zA-Z]+(?:\s[A-Z][a-zA-Z]+)?)", free)
    if m and not re.fullmatch(r"The|My|A|An|Saturday|Sunday|Weekend|Morning|Evening|Afternoon", m.group(1)):
        return m.group(1)
    return None


def split_city_area(prefs):
    """'Delhi, near Hauz Khas' / 'near Hauz Khas, Delhi' -> city + starting area."""
    city = prefs.get("city")
    if city and re.search(r",|\bnear\b", city, re.I):
        parts = [p.strip() for p in re.split(r",|\bnear\b", city, flags=re.I) if p.strip()]
        near_first = bool(re.match(r"\s*near\b", city, re.I))
        if len(parts) >= 2:
            prefs["city"] = parts[-1] if near_first else parts[0]
            if not prefs.get("start_area"):
                prefs["start_area"] = parts[0] if near_first else ", ".join(parts[1:])


PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "city": {"type": ["string", "null"]},
        "start_area": {"type": ["string", "null"]},
        "budget": {"type": ["number", "null"]},
        "available_minutes": {"type": ["number", "null"]},
        "start_time": {"type": ["string", "null"]},
        "group_size": {"type": ["number", "null"]},
        "mood": {"type": ["string", "null"]},
        "energy": {"type": "string", "enum": ["low", "medium", "high"]},
        "interests": {"type": "array", "items": {"type": "string"}},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "vibe_summary": {"type": "string"},
    },
    "required": ["energy", "interests", "constraints", "vibe_summary"],
}

PARSE_SYSTEM = (
    "You extract Saturday-outing preferences from user text. Return ONLY JSON. "
    f"interests: ONLY what the text actually mentions, chosen from: {', '.join(INTEREST_CATEGORIES)}; [] if none are mentioned. "
    'constraints: short lowercase phrases such as "vegetarian", "avoid crowded places", "no alcohol". '
    "energy: low if tired/drained/wants calm, high if energetic, else medium. "
    "available_minutes: number of minutes if stated. start_time: 24h HH:MM if stated. budget: number in local currency if stated. "
    "city: the CITY mentioned (\"I'm in Pune\" -> \"Pune\"; \"Delhi, near Hauz Khas\" -> city \"Delhi\", start_area \"Hauz Khas\"); "
    'null only if no place is mentioned. group_size: count the person plus anyone they mention ("with a friend" -> 2). '
    "Use null for anything else not stated. vibe_summary: one short phrase describing what would feel good for this person."
)


def rule_prefs(inp):
    """Deterministic pass over structured fields + free text."""
    free = (inp.get("text") or "").strip()
    interests_in = inp.get("interests") or []
    constraints_in = inp.get("constraints") or []
    try:
        group = max(1, int(inp.get("group_size") or 1))
    except (TypeError, ValueError):
        group = 1
    prefs = {
        "city": (inp.get("city") or "").strip() or None,
        "start_area": (inp.get("start_area") or "").strip() or None,
        "budget": parse_budget(inp.get("budget")),
        "available_minutes": parse_minutes(inp.get("available_time")),
        "start_time": parse_start_time(inp.get("start_time")),
        "group_size": group,
        "mood": (inp.get("mood") or "").strip() or None,
        "interests": interests_from_text([*interests_in, free]),
        "raw_interests": interests_in,
        "constraints": constraints_from_text([*constraints_in, free]),
        "raw_constraints": constraints_in,
        "energy": energy_from_mood(inp.get("mood") or free),
        "vibe_summary": None,
    }
    if free:
        if not prefs["budget"]:
            prefs["budget"] = budget_from_free_text(free)
        if not inp.get("group_size"):
            prefs["group_size"] = group_from_free_text(free) or prefs["group_size"]
        if not prefs["available_minutes"]:
            m = re.search(r"\d+(?:\.\d+)?\s*(?:-|to)?\s*\d*\s*(?:hours?|hrs?)\b", free, re.I)
            prefs["available_minutes"] = parse_minutes(m.group(0)) if m else None
        if not prefs["city"]:
            prefs["city"] = city_from_free_text(free)
    return prefs, free


def merge_llm(prefs, data, inp):
    """LLM output only fills fields the rules left empty (explicit input always wins)."""
    def fill(key, value):
        if prefs.get(key) is None and value is not None:
            prefs[key] = value

    fill("city", data.get("city") or None)
    fill("start_area", data.get("start_area") or None)
    fill("budget", parse_budget(data.get("budget")))
    fill("available_minutes", parse_minutes(data.get("available_minutes")))
    fill("start_time", parse_start_time(data.get("start_time")))
    if not inp.get("group_size") and _is_num(data.get("group_size")) and data["group_size"] >= 1:
        prefs["group_size"] = max(prefs["group_size"], round(data["group_size"]))
    fill("mood", data.get("mood") or None)
    # A clear mood word ("tired", "energetic") beats the model's reading; otherwise trust the model.
    if data.get("energy") in ("low", "medium", "high") and energy_from_mood(inp.get("mood") or inp.get("text")) == "medium":
        prefs["energy"] = data["energy"]
    llm_interests = [x for x in (data.get("interests") or []) if x in INTEREST_CATEGORIES]
    prefs["interests"] = list(dict.fromkeys([*prefs["interests"], *llm_interests]))
    c2 = constraints_from_text([str(x) for x in (data.get("constraints") or [])])
    for k, v in c2.items():
        prefs["constraints"][k] = prefs["constraints"][k] or v
    prefs["vibe_summary"] = data.get("vibe_summary") or None


def finalize(prefs, free):
    split_city_area(prefs)
    if free and not prefs.get("start_area"):
        a = re.search(r"\b(?:near|around|from|in)\s+([A-Z][a-zA-Z]+(?:\s[A-Z][a-zA-Z]+)?),\s*([A-Z][a-zA-Z]+)", free)
        if a and prefs.get("city") and a.group(2).lower() == prefs["city"].lower():
            prefs["start_area"] = a.group(1)

    # Ask only what blocks a good plan; assume the rest and say so.
    questions, assumptions = [], []
    if not prefs.get("city"):
        questions.append({"id": "city", "q": "Which city (and ideally which area) will you be in on Saturday?"})
    if not prefs["interests"] and not prefs.get("mood"):
        questions.append({"id": "vibe", "q": "What sounds fun right now: food, music, a walk in a park, art, books, a movie, or something else?"})
    if not prefs.get("budget"):
        prefs["budget"] = 1500
        assumptions.append("No budget given, so I assumed ₹1,500 in total.")
    if not prefs.get("available_minutes"):
        prefs["available_minutes"] = 240
        assumptions.append("No time window given, so I assumed about 4 hours.")
    if not prefs.get("start_time"):
        prefs["start_time"] = "11:00" if prefs["available_minutes"] > 360 else "15:30"
        assumptions.append(f"Start time assumed {prefs['start_time']} (pick your own in the form, or ask in the chat, to change it).")
    if not prefs["interests"]:
        prefs["interests"] = ["coffee", "walks"] if prefs["energy"] == "low" else ["food", "walks"]
        assumptions.append(f"No clear interests, so I leaned on {' + '.join(prefs['interests'])} to match your mood.")
    return questions[:2], assumptions


async def parse_user_preferences(rt, inp):
    prefs, free = rule_prefs(inp)
    used = {"llm": False, "model": None, "llm_error": None}
    if free or prefs["mood"]:
        try:
            data, model = await rt.llm_json(
                system=PARSE_SYSTEM,
                user=json.dumps({"free_text": free or None, "mood": prefs["mood"], "interests": prefs["raw_interests"], "constraints": prefs["raw_constraints"]}),
                schema={"name": "prefs", "schema": PARSE_SCHEMA},
                max_tokens=500,
                temperature=0.1,
                timeout=8,  # rules already cover the basics; don't make the user wait on the mood read
            )
            merge_llm(prefs, data, inp)
            used.update(llm=True, model=model)
        except Exception as e:  # noqa: BLE001 - rules-only is a valid result
            used["llm_error"] = str(e)
    questions, assumptions = finalize(prefs, free)
    return {"prefs": prefs, "questions": questions, "assumptions": assumptions, "used": used}
