# Perfect Saturday Planner

An AI agent that plans a fun, realistic Saturday from your city, budget, time, mood, interests and constraints. It uses **real places from OpenStreetMap** and the **real Saturday weather forecast**, checks its own plan, streams a trace of every step, and lets you **refine the plan in chat** ("make it cheaper", "swap the museum for a park", "start at 5 pm", "is the food veg?").

**Live:** https://saturday-planner.mdrizwn12.workers.dev

Stack: **Python** on Cloudflare Workers (Pyodide) · Workers AI (Llama 3.3 70B) · OpenStreetMap (Overpass + Photon) · Open-Meteo · vanilla HTML/JS + Leaflet. No API keys needed.

## What it does

Input is the JSON from the brief, a form, or free text ("I'm in Gurgaon with 3 hours and ₹1500, feeling lazy, love books and coffee, vegetarian"). The JSON can also be pasted into the free-text box.

```
POST /api/plan   (Server-Sent Events stream: step / clarify / plan / error / end)
{ "city": "Bangalore", "budget": 2000, "available_time": "4 hours",
  "mood": "tired but wants to do something fun",
  "interests": ["food", "music", "walks"], "constraints": ["vegetarian", "avoid crowded places"] }
```

Optional fields: `start_area` (for door-to-door timing), `start_time`, `group_size`, `text`.

```
POST /api/chat   (same SSE stream, plus a `reply` event)
{ "message": "make it cheaper", "context": <context from the last plan event>, "plan": <last plan>, "history": [...] }
```

The server keeps no session state: every `plan` event carries a `context` (preferences, location, weather, shortlist, current plan) that the browser sends back with the next chat message.

## How the agent works

Each step is a separate tool call that appears in the live trace.

| # | Tool | What it does | Where the intelligence is |
|---|------|--------------|---------------------------|
| 1 | `parse_user_preferences` | Normalises budget, time, interests and constraints. Reads free text and mood (energy level, vibe). | Rules + LLM |
| – | *clarify* | If the city or intent is missing, it asks 1–2 questions instead of guessing. It does not ask for things it can sensibly assume (budget, time), and lists those assumptions instead. | Rules |
| 2 | `geocode_city` | Finds the city (Nominatim, then Open-Meteo). It handles aliases such as Bangalore → Bengaluru. | API |
| 3 | `get_weather` | Gets the coming Saturday's forecast. Rain or heat pushes the plan indoors. | API |
| 4 | `get_activity_options` + `get_food_options` | Real named places near you, matched to your interests. Sources run in order: Overpass, then Photon if Overpass is busy, then curated local picks. Vegetarian confidence comes from OSM diet tags and names (e.g. "Bhavan", "Udupi"), plus a cheap-eats signal. | API + heuristics |
| 5 | `rank_candidates` | Scores places on interests, distance, mood, crowding, weather and diet, and keeps a short, varied list (≈14 activities + 10 food). | Code |
| 6 | `generate_plan` | The LLM picks places **by id from the shortlist only**, orders them, and writes "why it fits", what to do, trade-offs and tips. | LLM |
| 7 | `fit_schedule` | Code fits stay lengths to the time window and enforces a max number of stops per energy level. | Code |
| 8 | `estimate_cost` | Code computes entry, food and rides (auto/cab, or bus/metro on a tight budget) plus a 10% buffer. | Code |
| 9 | `validate_plan` | Code checks time, budget, diet, crowds, weather, travel share, duplicates, and that there is a meal for food lovers. | Code |
| 10 | `repair_plan` | Validator errors, plus the computed schedule, go back to the LLM once. | LLM |
| 11 | `trim_plan` / `fill_plan` | Last resort: code drops the offending stops, then fills gaps with nearby places that fit. | Code |

### Chat refinement

| Step | What it does | Where the intelligence is |
|------|--------------|---------------------------|
| `interpret_feedback` | Classifies the message as a change, a question about the plan, or a new city. Extracts structured updates (budget, time, start, group, interests, constraints). A budget only changes when the message states a number: "cheaper" is not a new budget. | LLM + rules |
| question | Answered from the plan's own data only. Nothing is replanned. | LLM |
| `update_preferences` | Applies the updates. A new interest or starting area triggers a fresh search, merged into the shortlist so the current plan's places stay available. | Code |
| `revise_plan` | The LLM gets the current plan and the request, and changes only what was asked. Then the same fit, cost and validate steps run, with repair, trim and fill. | LLM |
| `check_goal` | Code verifies changes it can measure: "cheaper" must lower the total, and "less travel" must cut ride time. If not, it retries once with the numbers. If that also fails, the current plan is kept and the reply says so. | Code |
| reply | Lists what actually changed (stops added or removed, preference changes, cost before and after). This is computed from the two plans, not taken from the model. | Code |

**Design choice:** the LLM does the judgment work (understanding the person, choosing, explaining). Code does everything that must be exact (geography, time, money, rules). As a result:
- The plan never contains an invented place: ids that aren't in the shortlist are dropped and shown in the trace.
- The arithmetic is always right.
- Every claim on screen is checked against computed numbers, so a trade-off like "over budget" is removed if the plan is not over budget.

## Failure cases handled

- **Vague input** ("something fun this Saturday?"): asks for the city and what sounds fun.
- **Unknown city** ("Atlantisville"): friendly error, no crash.
- **Overpass down or overloaded** (it was during the build): switches to Photon search, then to curated picks. The trace says which source was used.
- **Too few matches nearby:** widens the search radius automatically.
- **Nothing matches at all:** clearly labelled generic fallback plan.
- **Tiny budget (₹200):** switches to bus/metro and free places plus cheap eats, and trims or fills until it fits.
- **LLM unavailable or returns bad JSON:** retries with a second model, then a rule-based planner.
- **Plan breaks a rule:** validator → LLM repair → deterministic trim/fill.
- **Chat change that doesn't do what was asked** (a "cheaper" plan that costs more): rejected by `check_goal`, retried once, otherwise the current plan is kept with an honest reply.
- **LLM down during chat:** the message falls back to rules (for example "start at 5pm" or "under 800"), and the plan is rebuilt by the rule-based planner.

## Bonus items from the brief

- Real data instead of mocks: OpenStreetMap places and the live weather forecast.
- Streaming "agent is thinking" trace (SSE), with raw events available as a toggle.
- Fallback plan when nothing matches.
- Clarifying questions on vague input.
- Explicit trade-offs, plus Checks and Assumptions sections.
- Avoids unrealistic suggestions: shortlist-only places, computed rides, energy-based stop limits, weather awareness.

## Code layout

```
src/entry.py            Worker entry: routes, input cleaning, SSE streaming
src/planner/agent.py    The agent: run_agent (first plan), run_refine (chat turn), build_plan, trim/fill
src/planner/parse.py    parse_user_preferences (rules + LLM)
src/planner/geo.py      geocode_city, get_weather
src/planner/places.py   Overpass / Photon / curated places, ranking
src/planner/plan.py     LLM drafting, schedule, cost, validation, rule-based planner
src/planner/refine.py   interpret_feedback for chat
src/planner/runtime.py  The only Workers-specific module (fetch, Cache API, Workers AI)
tests/                  pytest suite: rules + full agent runs against a fake runtime (no network)
scripts/smoke.py        End-to-end scenarios against a deployed URL
```

All I/O goes through `runtime.py`, so the agent logic runs in plain CPython. The tests swap in a fake runtime with canned map data and a scripted LLM.

## Run locally

```bash
uv sync                                   # Python 3.14 (Workers runtime) + dev tools
uv run pytest                             # 24 tests, no network needed
npx wrangler login                        # Workers AI needs a Cloudflare account (free tier is enough)
uv run pywrangler dev                     # http://localhost:8787
python scripts/smoke.py http://localhost:8787        # 5 scenarios with their traces
python scripts/smoke.py http://localhost:8787 chat   # plan, then 3 chat turns
```

Deploy with `uv run pywrangler deploy`.

## Known limits / next steps

- OSM has no prices, so costs are typical rates per kind of place, labelled as estimates.
- Opening hours are only used to drop places closed on Saturdays. Next step: parse `opening_hours` properly against the planned arrival time.
- Live events (concerts, plays) need an events source such as Insider or Meetup. Not added in the time box.
- Crowding is a heuristic (malls, markets, tourist attractions). Google Popular Times or similar would be better.
- Chat context travels with each request (no database). That is fine for a demo. A real product would keep sessions server-side (for example Durable Objects or Postgres) and keep chat history across devices.

## How I used AI tools

Built with Claude Code as the coding agent, end to end: code, deployment, and scenario tests run against the live URL. The first version was JavaScript. I then had the agent rewrite it in Python and add the chat, with a pytest suite written alongside. The tests drove the main changes:
- Geocoding "Bangalore" first returned Bangalore Town in Pakistan, so the app now prefers Nominatim.
- Public Overpass servers were overloaded, so Photon became a second source.
- The model kept overrunning the time window, so code now fits the schedule.
- In chat, "make it cheaper" first produced a more expensive plan, so code now checks measurable goals and rejects revisions that miss them.
