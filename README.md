# Perfect Saturday Planner

An AI agent that plans a fun, realistic Saturday from your city, budget, time, mood, interests and constraints. It uses **real places from OpenStreetMap** and the **real Saturday weather forecast**, checks its own plan, and streams a trace of every step.

**Live:** https://saturday-planner.mdrizwn12.workers.dev

Stack: Cloudflare Workers (JS) · Workers AI (Llama 3.3 70B) · OpenStreetMap (Overpass + Photon) · Open-Meteo · vanilla HTML/JS + Leaflet. No API keys needed.

## What it does

Input is the JSON from the brief, a form, or free text ("I'm in Gurgaon with 3 hours and ₹1500, feeling lazy, love books and coffee, vegetarian"). The JSON can also be pasted into the free-text box.

```
POST /api/plan   (Server-Sent Events stream: step / clarify / plan / error / end)
{ "city": "Bangalore", "budget": 2000, "available_time": "4 hours",
  "mood": "tired but wants to do something fun",
  "interests": ["food", "music", "walks"], "constraints": ["vegetarian", "avoid crowded places"] }
```

Optional fields: `start_area` (for door-to-door timing), `start_time`, `group_size`, `text`.

## How the agent works

Each step is a separate tool call that appears in the live trace.

| # | Tool | What it does | Where the intelligence is |
|---|------|--------------|---------------------------|
| 1 | `parseUserPreferences` | Normalises budget, time, interests and constraints. Reads free text and mood (energy level, vibe). | Rules + LLM |
| – | *clarify* | If the city or intent is missing, it asks 1–2 questions instead of guessing. It does not ask for things it can sensibly assume (budget, time), and lists those assumptions instead. | Rules |
| 2 | `geocodeCity` | Finds the city (Nominatim, then Open-Meteo). It handles aliases such as Bangalore → Bengaluru. | API |
| 3 | `getWeather` | Gets the coming Saturday's forecast. Rain or heat pushes the plan indoors. | API |
| 4 | `getActivityOptions` + `getFoodOptions` | Real named places near you, matched to your interests. Sources run in order: Overpass, then Photon if Overpass is busy, then curated local picks. Vegetarian confidence comes from OSM diet tags and names (e.g. "Bhavan", "Udupi"), plus a cheap-eats signal. | API + heuristics |
| 5 | `rankCandidates` | Scores places on interests, distance, mood, crowding, weather and diet, and keeps a short, varied list (≈14 activities + 10 food). | Code |
| 6 | `generatePlan` | The LLM picks places **by id from the shortlist only**, orders them, and writes "why it fits", what to do, trade-offs and tips. | LLM |
| 7 | `fitSchedule` | Code fits stay lengths to the time window and enforces a max number of stops per energy level. | Code |
| 8 | `estimateCost` | Code computes entry, food and rides (auto/cab, or bus/metro on a tight budget) plus a 10% buffer. | Code |
| 9 | `validatePlan` | Code checks time, budget, diet, crowds, weather, travel share, duplicates, and that there is a meal for food lovers. | Code |
| 10 | `repairPlan` | Validator errors, plus the computed schedule, go back to the LLM once. | LLM |
| 11 | `trimPlan` / `fillPlan` | Last resort: code drops the offending stops, then fills gaps with nearby places that fit. | Code |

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

## Bonus items from the brief

- Real data instead of mocks: OpenStreetMap places and the live weather forecast.
- Streaming "agent is thinking" trace (SSE), with raw events available as a toggle.
- Fallback plan when nothing matches.
- Clarifying questions on vague input.
- Explicit trade-offs, plus Checks and Assumptions sections.
- Avoids unrealistic suggestions: shortlist-only places, computed rides, energy-based stop limits, weather awareness.

## Run locally

```bash
npm install
npx wrangler login      # Workers AI binding needs a Cloudflare account (free tier is enough)
npx wrangler dev        # http://localhost:8787
npm run smoke -- http://localhost:8787   # runs 5 scenarios and prints the trace
```

Deploy with `npx wrangler deploy`.

## Known limits / next steps

- OSM has no prices, so costs are typical rates per kind of place, labelled as estimates.
- Opening hours are only used to drop places closed on Saturdays. Next step: parse `opening_hours` properly against the planned arrival time.
- Live events (concerts, plays) need an events source such as Insider or Meetup. Not added in the time box.
- Crowding is a heuristic (malls, markets, tourist attractions). Google Popular Times or similar would be better.

## How I used AI tools

<!-- Rizwan: edit this so it is exactly true for you before submitting -->
Built with Claude Code as the coding agent, end to end: code, deployment, and scenario tests run against the live URL. The tests drove the main changes:
- Geocoding "Bangalore" first returned Bangalore Town in Pakistan, so the app now prefers Nominatim.
- Public Overpass servers were overloaded, so Photon became a second source.
- The model kept overrunning the time window, so code now fits the schedule.
