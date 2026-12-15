"""Smoke-test a deployed planner: run each scenario end to end and print the trace + verdict.

Usage: python scripts/smoke.py [base_url] [case]
"""
import json
import sys
import time
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://saturday-planner.mdrizwn12.workers.dev"
ONLY = sys.argv[2] if len(sys.argv) > 2 else None

CASES = {
    "sample": {"city": "Bangalore", "budget": 2000, "available_time": "4 hours", "mood": "tired but wants to do something fun",
               "interests": ["food", "music", "walks"], "constraints": ["vegetarian", "avoid crowded places"]},
    "freetext": {"text": "I'm in Gurgaon with about 3 hours and around 1500 total. Feeling lazy but want to get out. Love books and coffee, vegetarian, hate crowds."},
    "vague": {"text": "I want to do something fun this Saturday, not sure what"},
    "tiny_budget": {"city": "Mumbai", "budget": 200, "available_time": "3 hours", "mood": "bored", "interests": ["walks", "food"]},
    "unknown_city": {"city": "Atlantisville", "budget": 1000, "available_time": "3 hours", "interests": ["food"]},
}
CHAT = ["Make it cheaper", "Start at 5 pm instead", "Is the food vegetarian?"]


def stream(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "User-Agent": "saturday-planner-smoke/1.0"})
    events = []
    with urllib.request.urlopen(req, timeout=120) as res:
        for raw in res:
            line = raw.decode("utf-8").strip()
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def show(events, t0):
    for e in events:
        if e["type"] == "step" and e["status"] != "running":
            print(f"   {e['status']:5} {e['tool']:40} {e.get('ms', 0):>6} ms  {str(e.get('result', ''))[:110]}")
        elif e["type"] in ("clarify", "error", "reply"):
            print(f"   {e['type'].upper()}: {e.get('questions') or e.get('message') or e.get('text')}")
    plan = next((e for e in events if e["type"] == "plan"), None)
    if plan:
        p = plan["plan"]
        print(f"   PLAN {p['title']!r} · {len(p['stops'])} stops · {p['cost']['currency']}{p['cost']['total']} of {p['cost']['budget']} · "
              f"{p['check']['used_minutes']} of {p['prefs']['available_minutes']} min · {'VALID' if p['check']['ok'] else 'BEST EFFORT'} · {p['planner']}")
        for s in p["stops"]:
            print(f"     {s['start']:>8} {s['name']} ({s['label']}, {s['duration_min']} min, ~{s['est_cost']})")
    print(f"   [{time.time() - t0:.1f} s]")
    return plan


for name, body in CASES.items():
    if ONLY and name != ONLY and not (ONLY == "chat" and name == "sample"):
        continue
    print(f"== {name}")
    t0 = time.time()
    plan = show(stream("/api/plan", body), t0)
    if ONLY == "chat" and plan:
        history = []
        for msg in CHAT:
            print(f"-- chat: {msg}")
            t0 = time.time()
            body = {"message": msg, "context": plan["context"], "plan": plan["plan"], "history": history}
            events = stream("/api/chat", body)
            new = show(events, t0)
            reply = next((e["text"] for e in events if e["type"] == "reply"), "")
            history += [{"role": "user", "text": msg}, {"role": "agent", "text": reply}]
            plan = new or plan
