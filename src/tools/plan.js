// Tools 6-8: generateDraftPlan (LLM), estimateCost, validatePlan, plus a rule-based planner
// used when the LLM is unavailable. The LLM only chooses candidate ids, order, durations and
// the explanations; code does the arithmetic (times, distances, money) so numbers are always right.
import { llmJSON } from '../llm.js';
import { haversineKm } from './geo.js';

const ROAD_FACTOR = 1.35; // straight-line -> road distance
const CITY_KMH = 18; // average Saturday city speed by auto/cab
const WALK_KM = 0.9; // legs shorter than this are walked

export function currencyFor(countryCode, prefs) {
  const cur = countryCode === 'IN' || !countryCode ? { sym: '₹', code: 'INR', perKm: 18, scale: 1 } : { sym: '$', code: 'USD', perKm: 1.5, scale: 1 / 60 };
  // Tight budget per person -> plan with bus / metro instead of autos and cabs.
  cur.cheap = prefs.budget / prefs.group_size < 700 * cur.scale;
  if (cur.cheap) cur.perKm = cur.perKm / 6;
  return cur;
}

function toMin(hhmm) {
  const [h, m] = hhmm.split(':').map(Number);
  return h * 60 + m;
}
function fmt(min) {
  const h = Math.floor(min / 60) % 24;
  const m = Math.round(min % 60);
  const ampm = h >= 12 ? 'PM' : 'AM';
  return `${((h + 11) % 12) + 1}:${String(m).padStart(2, '0')} ${ampm}`;
}

function leg(from, to, cur) {
  if (from.known === false) return { km: 0, min: 0, mode: 'start', cost: 0 }; // start point unknown: begin at stop 1
  const km = haversineKm(from.lat, from.lon, to.lat, to.lon) * ROAD_FACTOR;
  if (km < WALK_KM) return { km: +km.toFixed(1), min: Math.max(3, Math.round((km / 4.5) * 60)), mode: 'walk', cost: 0 };
  if (cur.cheap) {
    const min = Math.round((km / 14) * 60 + 10); // bus/metro: slower, plus waiting
    return { km: +km.toFixed(1), min, mode: 'bus / metro', cost: Math.round(Math.max(20 * cur.scale, km * cur.perKm)) };
  }
  const min = Math.round((km / CITY_KMH) * 60 + 6); // +6 min to find a ride / park
  const cost = Math.round(Math.max(40 * cur.scale, km * cur.perKm));
  return { km: +km.toFixed(1), min, mode: km < 2.5 ? 'auto / short ride' : 'auto / cab', cost };
}

export function maxStopsFor(prefs) {
  if (prefs.energy === 'low') return prefs.available_minutes > 330 ? 4 : 3;
  return prefs.available_minutes > 300 ? 5 : 4;
}

/**
 * Time fitting: the LLM chooses places and order; code fits the stay durations to the window.
 * Drops extra stops beyond the energy limit (lowest-scored first, never the only meal), then
 * scales stays so the outing fills ~90% of the available time (each stay kept between 20 min
 * and 1.7x its typical length).
 */
export function fitSkeleton(skeleton, byId, prefs, geo, cur) {
  const isMeal = (s) => ['restaurant', 'cafe', 'fast_food'].includes(byId[s.candidate_id]?.kind);
  let list = (skeleton.stops || []).filter((s) => byId[s.candidate_id]);
  const seen = new Set();
  list = list.filter((s) => !seen.has(s.candidate_id) && seen.add(s.candidate_id));
  const changes = [];
  while (list.length > maxStopsFor(prefs)) {
    const meals = list.filter(isMeal).length;
    const victim = [...list].filter((s) => !isMeal(s) || meals > 1).sort((a, b) => (byId[a.candidate_id].score ?? 0) - (byId[b.candidate_id].score ?? 0))[0];
    list = list.filter((s) => s !== victim);
    changes.push(`dropped ${byId[victim.candidate_id].name} (too many stops for a ${prefs.energy}-energy day)`);
  }
  const rideMin = schedule({ stops: list.map((s) => ({ ...s, duration_min: 15 })) }, byId, prefs, geo, cur).reduce((a, s) => a + s.travel.min, 0);
  const target = prefs.available_minutes * 0.9 - rideMin;
  const sum = list.reduce((a, s) => a + (s.duration_min || byId[s.candidate_id].duration_min), 0);
  if (sum > 0 && target > 0 && Math.abs(target - sum) > 10) {
    const k = target / sum;
    list = list.map((s) => {
      const typical = byId[s.candidate_id].duration_min;
      const d = Math.round(Math.min(typical * 1.7, Math.max(20, (s.duration_min || typical) * k)) / 5) * 5;
      return { ...s, duration_min: d };
    });
    changes.push(`${k > 1 ? 'stretched' : 'shortened'} stays to fit ${prefs.available_minutes} min (rides ≈ ${rideMin} min)`);
  }
  return { skeleton: { ...skeleton, stops: list }, changes };
}

/** Build the concrete itinerary from the LLM's (or the rule planner's) skeleton. */
export function schedule(skeleton, byId, prefs, geo, cur) {
  let t = toMin(prefs.start_time);
  let pos = geo.start;
  const stops = [];
  for (const s of skeleton.stops || []) {
    const c = byId[s.candidate_id];
    if (!c) continue;
    const l = leg(pos, c, cur);
    t += l.min;
    const dur = Math.max(15, Math.min(180, Math.round(s.duration_min || c.duration_min)));
    stops.push({
      candidate_id: c.id,
      name: c.name,
      kind: c.kind,
      label: c.label,
      lat: c.lat,
      lon: c.lon,
      start: fmt(t),
      end: fmt(t + dur),
      start_min: t,
      duration_min: dur,
      what_to_do: s.what_to_do || '',
      why_it_fits: s.why_it_fits || '',
      est_cost: Math.round(c.est_cost_pp * prefs.group_size),
      travel: l,
      veg: c.veg,
      crowd_risk: c.crowd_risk,
      outdoor: c.outdoor,
      opening_hours: c.opening_hours,
      source: c.source,
      osm: c.osm,
      maps: `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(`${c.name}, ${geo.name}`)}`,
    });
    t += dur;
    pos = c;
  }
  return stops;
}

export function estimateCost(stops, prefs, cur) {
  const places = stops.reduce((a, s) => a + s.est_cost, 0);
  const travel = stops.reduce((a, s) => a + s.travel.cost, 0);
  const buffer = Math.round((places + travel) * 0.1);
  return { places, travel, buffer, total: places + travel + buffer, budget: prefs.budget, currency: cur.sym, note: 'Estimates: OpenStreetMap has no prices, so costs use typical per-person rates for each kind of place, plus ~10% buffer.' };
}

export function validatePlan(stops, cost, prefs, weather, skeleton) {
  const issues = [];
  const add = (severity, code, msg) => issues.push({ severity, code, msg });
  if (!stops.length) add('error', 'empty', 'Plan has no valid stops.');
  const startMin = toMin(prefs.start_time);
  const last = stops[stops.length - 1];
  const used = last ? last.start_min + last.duration_min - startMin : 0;
  if (used > prefs.available_minutes + 15) add('error', 'time', `Plan takes ${used} min but only ${prefs.available_minutes} min are available.`);
  if (used && used < prefs.available_minutes * 0.55 && stops.length < 3) add('error', 'short', `Plan uses only ${used} of ${prefs.available_minutes} min; add a stop or stay longer.`);
  else if (used && used < prefs.available_minutes * 0.7) add('warn', 'short', `Plan uses ${used} of ${prefs.available_minutes} min, leaving free time at the end.`);

  const overBy = cost.total - prefs.budget;
  const tradeoffMentionsBudget = (skeleton?.tradeoffs || []).some((t) => /budget|over|cost|price|expens/i.test(t));
  if (overBy > prefs.budget * 0.1) add('error', 'budget', `Estimated ${cost.currency}${cost.total} is over the ${cost.currency}${prefs.budget} budget by ${cost.currency}${overBy}.`);
  else if (overBy > 0 && !tradeoffMentionsBudget) add('error', 'budget_unexplained', `Slightly over budget (${cost.currency}${overBy}) without explaining the trade-off.`);

  const c = prefs.constraints;
  for (const s of stops) {
    if ((c.vegetarian || c.vegan) && s.veg === 'non_veg_focused') add('error', 'veg', `${s.name} looks non-vegetarian.`);
    if ((c.vegetarian || c.vegan) && s.veg === 'unknown') add('warn', 'veg_unknown', `${s.name}: vegetarian options not confirmed in map data; check the menu.`);
    if (c.avoid_crowds && s.crowd_risk) add('error', 'crowd', `${s.name} is usually crowded, which conflicts with "avoid crowded places".`);
    if (weather && !weather.outdoor_ok && s.outdoor) add('warn', 'weather', `${s.name} is outdoors but Saturday looks wet/hot (${weather.summary}, ${weather.rain_chance}% rain).`);
    if (s.travel.min > 45) add('warn', 'far', `${s.travel.min} min to reach ${s.name}; that is a long ride.`);
  }
  const ids = stops.map((s) => s.candidate_id);
  if (new Set(ids).size !== ids.length) add('error', 'duplicate', 'The same place appears twice.');
  const maxStops = maxStopsFor(prefs);
  if (stops.length > maxStops) add('error', 'too_many', `${stops.length} stops is too many for a ${prefs.energy}-energy day (max ${maxStops}).`);
  const travelMin = stops.reduce((a, s) => a + s.travel.min, 0);
  if (used && travelMin > used * 0.35) add('warn', 'travel_heavy', `${travelMin} of ${used} min is spent travelling.`);
  if (prefs.interests.includes('food') && !stops.some((s) => ['restaurant', 'cafe', 'fast_food'].includes(s.kind) || s.kind === 'market'))
    add(prefs.budget / prefs.group_size < 300 ? 'warn' : 'error', 'no_food', prefs.budget / prefs.group_size < 300 ? 'No sit-down food stop: the budget only covers street snacks or chai.' : 'User loves food but the plan has no food stop.');
  return { ok: !issues.some((i) => i.severity === 'error'), issues, used_minutes: used, travel_minutes: travelMin };
}

const PLAN_SCHEMA = {
  type: 'object',
  properties: {
    title: { type: 'string' },
    summary: { type: 'string' },
    stops: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          candidate_id: { type: 'string' },
          duration_min: { type: 'number' },
          what_to_do: { type: 'string' },
          why_it_fits: { type: 'string' },
        },
        required: ['candidate_id', 'duration_min', 'what_to_do', 'why_it_fits'],
      },
    },
    tradeoffs: { type: 'array', items: { type: 'string' } },
    tips: { type: 'array', items: { type: 'string' } },
  },
  required: ['title', 'summary', 'stops', 'tradeoffs', 'tips'],
};

function compactCandidate(c) {
  return {
    id: c.id, name: c.name, type: c.label, km_from_start: c.dist_km, est_cost_pp: c.est_cost_pp, typical_min: c.duration_min,
    ...(c.veg ? { veg: c.veg } : {}), ...(c.cuisine ? { cuisine: c.cuisine } : {}), ...(c.crowd_risk ? { often_crowded: true } : {}),
    ...(c.outdoor ? { outdoor: true } : {}), ...(c.relaxing ? { relaxing: true } : {}), ...(c.opening_hours ? { hours: c.opening_hours.slice(0, 60) } : {}),
  };
}

export async function generateDraftPlan(env, { prefs, geo, weather, shortlist, cur, feedback, previous }) {
  const system = [
    'You plan a fun, realistic Saturday outing. Return ONLY JSON matching the schema.',
    'HARD RULES:',
    '- Use ONLY places from the candidate lists, referenced by their id. Never invent places.',
    '- 2 to 5 stops in a sensible geographic order (keep travel short; km_from_start helps). The outing should fill about 75-100% of available_minutes: stay longer at good places rather than ending early.',
    '- If start_point_known is false, the person starts at the first stop: pick a compact cluster of places close to each other.',
    '- duration_min per stop is realistic; the whole outing (stops + travel, ~15-25 min per ride) must fit the available minutes.',
    '- Respect constraints exactly (vegetarian -> only veg_only / veg_options / likely_veg_options food; avoid crowds -> no often_crowded places; no alcohol -> no bars).',
    '- Low energy -> fewer stops (max 3 unless > 5.5 hours), relaxing places, short hops, sit-down food.',
    '- Total estimated cost (est_cost_pp x group size + rides) must stay within budget; if you knowingly go slightly over, say so in tradeoffs.',
    '- If weather says rain likely, prefer indoor places and mention it.',
    '- Cover the person\'s main interests where possible (e.g. one stop for each). Dessert belongs after a meal or near the end, not first.',
    '- If the person likes food, include at least one proper meal (restaurant, café or cheap eats), not only dessert. Also include food if the outing spans lunch (12-2pm) or dinner (7-9pm).',
    '- Prefer well-known, specific places over generic-sounding ones. Tight budget -> free places (parks, promenades, galleries) plus chai / cheap eats.',
    '- The outing starts at start_time: only say lunch/dinner/breakfast if it matches the time of day (after 5pm it is evening snacks or dinner).',
    '- tradeoffs must be TRUE statements about this plan; do not claim it is over budget unless it is.',
    'WRITING: why_it_fits must reference the person\'s mood, interests or constraints specifically (1-2 sentences). what_to_do is concrete (what to order / see / do). tradeoffs: honest compromises you made (e.g. "slightly further but quieter"). tips: 2-3 practical tips. Use the local currency symbol given.',
  ].join('\n');
  const user = JSON.stringify({
    person: {
      city: geo.name, start_from: geo.start.label, start_time: prefs.start_time, available_minutes: prefs.available_minutes,
      budget_total: prefs.budget, currency: cur.sym, group_size: prefs.group_size, max_stops: maxStopsFor(prefs), transport: cur.cheap ? 'bus / metro (tight budget)' : 'auto / cab',
      start_point_known: geo.start.known, mood: prefs.mood, energy: prefs.energy,
      vibe: prefs.vibe_summary, interests: prefs.interests, constraints: Object.entries(prefs.constraints).filter(([, v]) => v).map(([k]) => k),
      other_constraints: prefs.raw_constraints,
    },
    weather_saturday: weather ? `${weather.summary}, ${weather.t_min}-${weather.t_max}°C, ${weather.rain_chance}% rain. ${weather.note}` : 'unknown',
    activity_candidates: shortlist.activities.map(compactCandidate),
    food_candidates: shortlist.food.map(compactCandidate),
    ...(feedback ? { previous_plan: previous, validator_feedback: feedback, instruction: 'Fix every error in validator_feedback. Keep what was good.' } : {}),
  });
  const { data, model } = await llmJSON(env, { system, user, schema: { name: 'plan', schema: PLAN_SCHEMA }, maxTokens: 1200, temperature: feedback ? 0.2 : 0.5 });
  return { skeleton: normalizeSkeleton(data), model };
}

// Models sometimes return a string where a list is expected, or numbers as strings. Coerce once here.
export function normalizeSkeleton(d = {}) {
  const list = (v) => (Array.isArray(v) ? v : typeof v === 'string' && v.trim() ? v.split(/\n|(?<=\.)\s+(?=[A-Z])/) : []).map((x) => String(x).trim()).filter(Boolean);
  return {
    title: String(d.title || ''),
    summary: String(d.summary || ''),
    stops: (Array.isArray(d.stops) ? d.stops : []).filter((s) => s && typeof s === 'object').map((s) => ({
      candidate_id: String(s.candidate_id ?? s.id ?? ''),
      duration_min: Number(s.duration_min) || 0,
      what_to_do: String(s.what_to_do || ''),
      why_it_fits: String(s.why_it_fits || ''),
    })),
    tradeoffs: list(d.tradeoffs),
    tips: list(d.tips),
  };
}

/** Rule-based planner: used when the LLM fails, and as the last-resort repair. */
export function ruleBasedPlan({ prefs, shortlist, geo, cur }) {
  const low = prefs.energy === 'low';
  const target = low ? 3 : 4;
  const acts = [...shortlist.activities];
  const foods = [...shortlist.food];
  const picks = [];
  let remaining = prefs.available_minutes;
  let money = prefs.budget * 0.85;
  let pos = geo.start;
  const take = (c, why) => {
    const l = leg(pos, c, cur);
    const cost = c.est_cost_pp * prefs.group_size + l.cost;
    if (l.min + c.duration_min > remaining || cost > money) return false;
    picks.push({ candidate_id: c.id, duration_min: c.duration_min, what_to_do: `Spend some time at ${c.name}.`, why_it_fits: why });
    remaining -= l.min + c.duration_min;
    money -= cost;
    pos = c;
    return true;
  };
  const nearest = (list) => list.sort((a, b) => haversineKm(pos.lat, pos.lon, a.lat, a.lon) - haversineKm(pos.lat, pos.lon, b.lat, b.lon));
  const firstAct = acts.shift();
  if (firstAct) take(firstAct, `Matches your interest in ${firstAct.interests.filter((i) => prefs.interests.includes(i)).join(', ') || 'a relaxed outing'} and is close to where you start.`);
  const f = nearest(foods)[0];
  if (f) take(f, `${f.label} nearby${prefs.constraints.vegetarian ? ' with vegetarian food' : ''}, a good break in the middle of the outing.`);
  while (picks.length < target && acts.length) {
    const c = nearest(acts).shift();
    take(c, `Close to your previous stop, so little travel; fits your interest in ${c.interests.filter((i) => prefs.interests.includes(i)).join(', ') || 'exploring'}.`);
  }
  return {
    title: `A ${low ? 'gentle' : 'fun'} Saturday in ${geo.name}`,
    summary: 'Built by the rule-based planner (the language model was unavailable), picking the best-scored places nearby within your time and budget.',
    stops: picks,
    tradeoffs: ['Explanations are template-based because the AI model was unavailable.'],
    tips: ['Check opening hours before you leave.', 'Carry some cash for autos and small cafés.'],
  };
}
