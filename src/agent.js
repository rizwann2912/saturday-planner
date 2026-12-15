// The agent: a small, explicit workflow. Each step is a tool call that shows up in the trace.
// The LLM is used where judgment is needed (reading the request, choosing and explaining the plan,
// repairing it); code does everything that must be exact (geo, distances, money, validation).
import { parseUserPreferences } from './tools/parse.js';
import { geocodeCity, getWeather } from './tools/geo.js';
import { fetchPlaces, rankCandidates } from './tools/places.js';
import { generateDraftPlan, ruleBasedPlan, schedule, estimateCost, validatePlan, currencyFor, fitSkeleton } from './tools/plan.js';

export async function runAgent(env, input, emit) {
  let n = 0;
  const step = async (tool, detail, fn, summarize = () => '') => {
    const id = ++n;
    const t0 = Date.now();
    emit({ type: 'step', id, tool, status: 'running', detail });
    try {
      const out = await fn();
      emit({ type: 'step', id, tool, status: 'done', detail, result: summarize(out), ms: Date.now() - t0 });
      return out;
    } catch (e) {
      emit({ type: 'step', id, tool, status: 'error', detail, result: String(e.message || e), ms: Date.now() - t0 });
      throw e;
    }
  };
  const note = (tool, result) => emit({ type: 'step', id: ++n, tool, status: 'done', detail: '', result, ms: 0 });

  // 1. Understand the request.
  const { prefs, questions, assumptions, used } = await step('parseUserPreferences', 'Reading city, budget, time, mood, interests and constraints', () => parseUserPreferences(env, input), (r) => {
    const p = r.prefs;
    const cons = Object.entries(p.constraints).filter(([, v]) => v).map(([k]) => k);
    return `${p.city || 'city ?'} · budget ${p.budget} · ${p.available_minutes} min from ${p.start_time} · energy ${p.energy} · interests [${p.interests.join(', ')}] · constraints [${cons.join(', ') || 'none'}]${r.used.llm ? ` · mood read by ${r.used.model.split('/').pop()}` : r.used.llm_error ? ' · LLM unavailable, rules only' : ''}`;
  });

  // 2. Ask before guessing, but only about what blocks a good plan.
  if (questions.length && !input.skip_clarify) {
    emit({ type: 'clarify', questions, partial: prefs });
    return;
  }
  if (!prefs.city) {
    emit({ type: 'error', code: 'no_city', message: 'I need a city to plan anything. Add one and try again.' });
    return;
  }

  // 3. Where is this?
  const geo = await step('geocodeCity', `Finding "${prefs.city}"${prefs.start_area ? ` and "${prefs.start_area}"` : ''}`, () => geocodeCity(prefs.city, prefs.start_area), (g) => (g ? `${g.name}, ${g.admin || ''} ${g.country || ''} (${g.lat.toFixed(3)}, ${g.lon.toFixed(3)}) · start: ${g.start.label}` : 'not found'));
  if (!geo) {
    emit({ type: 'error', code: 'city_not_found', message: `I couldn't find a city called "${prefs.city}". Check the spelling or try a nearby larger city.` });
    return;
  }
  const cur = currencyFor(geo.country_code, prefs);
  if (!geo.start.known) assumptions.push('No starting area given, so travel is counted from the first stop. Add your area for door-to-door timing.');
  if (cur.cheap) assumptions.push('Tight budget, so rides are planned by bus / metro.');

  // 4. Weather + places in parallel (independent tools).
  const [weather, places0] = await Promise.all([
    step('getWeather', 'Saturday forecast (Open-Meteo)', () => getWeather(geo.lat, geo.lon).catch(() => null), (w) => (w ? `${w.date}: ${w.summary}, ${w.t_min}–${w.t_max}°C, ${w.rain_chance}% rain → ${w.note}` : 'forecast unavailable, continuing without it')),
    step('getActivityOptions + getFoodOptions', `Real places from OpenStreetMap near ${geo.start.label}`, () => fetchPlaces({ geo, prefs, weather: null }), (p) => `${p.activities.length} activities, ${p.food.length} food places · ${p.source}`),
  ]);
  let places = places0;
  if (places.error) emit({ type: 'debug', tool: 'getActivityOptions', detail: places.error });

  // 5. Fallback: widen the search if the area is thin.
  let shortlist = rankCandidates(places, prefs, weather);
  if (shortlist.activities.length < 2 || shortlist.food.length < 1) {
    places = await step('widenSearch', 'Too few matches nearby, searching a wider radius', () => fetchPlaces({ geo, prefs, weather, radiusScale: 2.2 }), (p) => `${p.activities.length} activities, ${p.food.length} food places within ${(p.radius.rAct / 1000).toFixed(0)} km · ${p.source}`);
    shortlist = rankCandidates(places, prefs, weather);
  }
  note('rankCandidates', `Shortlisted ${shortlist.activities.length} activities + ${shortlist.food.length} food places (scored on interests, distance, mood, constraints${weather ? ', weather' : ''})`);

  if (!shortlist.activities.length && !shortlist.food.length) {
    emit({ type: 'plan', plan: genericFallback(prefs, geo, weather, assumptions, cur, places) });
    return;
  }
  const byId = Object.fromEntries([...shortlist.activities, ...shortlist.food].map((c) => [c.id, c]));

  // 6. Draft with the LLM (rule-based planner if the LLM is down).
  let skeleton;
  let planner = 'llm';
  try {
    const r = await step('generatePlan', 'LLM picks places from the shortlist, orders them and explains each choice', () => generateDraftPlan(env, { prefs, geo, weather, shortlist, cur }), (r) => `${r.skeleton.stops?.length || 0} stops drafted by ${r.model.split('/').pop()}`);
    skeleton = r.skeleton;
  } catch {
    planner = 'rules';
    skeleton = await step('ruleBasedPlanner', 'LLM unavailable, using the deterministic planner', async () => ruleBasedPlan({ prefs, shortlist, geo, cur }), (s) => `${s.stops.length} stops`);
  }
  const invented = (skeleton.stops || []).filter((s) => !byId[s.candidate_id]);
  if (invented.length) note('guardrail', `Dropped ${invented.length} stop(s) that were not in the candidate list (no invented places).`);

  // 7. Fit durations to the window in code, compute times/costs, then validate.
  const fitted = fitSkeleton(skeleton, byId, prefs, geo, cur);
  skeleton = fitted.skeleton;
  note('fitSchedule', fitted.changes.length ? fitted.changes.join('; ') : 'Durations already fit the time window');
  let stops = schedule(skeleton, byId, prefs, geo, cur);
  let cost = await step('estimateCost', 'Entry, food and rides, plus a 10% buffer', async () => estimateCost(stops, prefs, cur), (c) => `${c.currency}${c.total} of ${c.currency}${c.budget} (places ${c.currency}${c.places}, rides ${c.currency}${c.travel}, buffer ${c.currency}${c.buffer})`);
  let check = await step('validatePlan', 'Time, budget, constraints, crowding, weather, travel', async () => validatePlan(stops, cost, prefs, weather, skeleton), summarizeCheck);

  // 8. Self-correct once with the validator's feedback.
  if (!check.ok && planner === 'llm') {
    try {
      const errors = check.issues.filter((i) => i.severity === 'error').map((i) => i.msg);
      // Show the model the numbers code computed, so it can see where the time and money went.
      errors.push('Computed schedule: ' + stops.map((s) => `${s.name}: ride ${s.travel.min} min (${cur.sym}${s.travel.cost}) + stay ${s.duration_min} min, ${cur.sym}${s.est_cost}`).join('; ') + `. Total ${check.used_minutes} of ${prefs.available_minutes} min, ${cur.sym}${cost.total} of ${cur.sym}${prefs.budget}. Rides between far-apart places are what cost time: choose places close to each other, or fewer stops.`);
      const r = await step('repairPlan', `Sending ${errors.length} validator error(s) back to the LLM`, () => generateDraftPlan(env, { prefs, geo, weather, shortlist, cur, feedback: errors, previous: skeleton }), (r) => `${r.skeleton.stops?.length || 0} stops in revised draft`);
      r.skeleton = fitSkeleton(r.skeleton, byId, prefs, geo, cur).skeleton;
      const stops2 = schedule(r.skeleton, byId, prefs, geo, cur);
      const cost2 = estimateCost(stops2, prefs, cur);
      const check2 = await step('validatePlan', 'Re-checking the revised plan', async () => validatePlan(stops2, cost2, prefs, weather, r.skeleton), summarizeCheck);
      const errCount = (c) => c.issues.filter((i) => i.severity === 'error').length;
      if (errCount(check2) <= errCount(check) && stops2.length) {
        skeleton = r.skeleton; stops = stops2; cost = cost2; check = check2;
      }
    } catch { /* keep the first draft and trim below */ }
  }

  // 9. Last resort: trim deterministically until the hard rules pass.
  if (!check.ok) {
    const before = stops.length;
    const r = trim(skeleton, byId, prefs, geo, cur, weather);
    if (r.stops.length) {
      skeleton = r.skeleton; stops = r.stops; cost = r.cost; check = r.check;
      note('trimPlan', `Removed ${before - stops.length} stop(s) to satisfy time/budget/constraints → ${check.ok ? 'now valid' : 'best possible, see warnings'}`);
    }
  }

  // 10. If the plan is now too thin (often after trimming), fill it greedily with nearby places that fit.
  if (check.issues.some((i) => i.code === 'short' || i.code === 'no_food')) {
    const before = stops.length;
    const r = fill(skeleton, byId, shortlist, prefs, geo, cur, weather, check);
    if (r.stops.length > before) {
      skeleton = r.skeleton; stops = r.stops; cost = r.cost; check = r.check;
      note('fillPlan', `Added ${stops.length - before} nearby stop(s) that fit the remaining time and budget → ${check.ok ? 'valid' : 'best possible, see warnings'}`);
    }
  }

  // Guardrail on the LLM's prose: drop trade-offs that contradict the computed numbers.
  const tradeoffs = (skeleton.tradeoffs || [])
    .map((t) => String(t).replace(/^[\s,;.:-]+/, '').replace(/^./, (c) => c.toUpperCase()))
    .filter((t) => t.length > 3 && (cost.total > prefs.budget || !/over (the |your )?budget|slightly over|exceed/i.test(t)));

  emit({
    type: 'plan',
    plan: {
      title: (() => { const t = String(skeleton.title || '').replace(/^[^\p{L}\p{N}]+/u, ''); return t && t.length <= 70 ? t : `Your Saturday in ${geo.name}`; })(),
      summary: skeleton.summary,
      city: `${geo.name}${geo.admin ? ', ' + geo.admin : ''}`,
      start: geo.start,
      weather,
      stops,
      cost,
      check,
      tradeoffs,
      tips: (skeleton.tips || []).map((t) => String(t).replace(/^[\s,;.:-]+/, '').replace(/^./, (c) => c.toUpperCase())).filter((t) => t.length > 3),
      assumptions,
      data_source: places.source,
      planner,
      prefs: { ...prefs, constraints: Object.entries(prefs.constraints).filter(([, v]) => v).map(([k]) => k) },
      parse: used,
    },
  });
}

function summarizeCheck(c) {
  const e = c.issues.filter((i) => i.severity === 'error');
  const w = c.issues.filter((i) => i.severity === 'warn');
  return `${c.ok ? 'PASS' : 'FAIL'} · ${c.used_minutes} min used · ${e.length} error(s)${e.length ? ': ' + e.map((x) => x.code).join(', ') : ''} · ${w.length} warning(s)`;
}

function trim(skeleton, byId, prefs, geo, cur, weather) {
  const bad = (id) => {
    const c = byId[id];
    if (!c) return true;
    if ((prefs.constraints.vegetarian || prefs.constraints.vegan) && c.veg === 'non_veg_focused') return true;
    if (prefs.constraints.avoid_crowds && c.crowd_risk) return true;
    return false;
  };
  const seen = new Set();
  let list = (skeleton.stops || []).filter((s) => !bad(s.candidate_id) && !seen.has(s.candidate_id) && seen.add(s.candidate_id));
  const isFood = (s) => ['restaurant', 'cafe', 'fast_food', 'dessert'].includes(byId[s.candidate_id]?.kind);
  let sk = { ...skeleton, stops: list };
  let stops = schedule(sk, byId, prefs, geo, cur);
  let cost = estimateCost(stops, prefs, cur);
  let check = validatePlan(stops, cost, prefs, weather, sk);
  while (!check.ok && list.length > 1) {
    // Drop the most expensive non-food stop first (keep at least one meal), else the last one.
    const budgetErr = check.issues.some((i) => i.code === 'budget' || i.code === 'budget_unexplained');
    const removable = list.filter((s) => budgetErr || !isFood(s) || list.filter(isFood).length > 1);
    const victim = removable.sort((a, b) => byId[b.candidate_id].est_cost_pp - byId[a.candidate_id].est_cost_pp || 0)[0] || list[list.length - 1];
    list = list.filter((s) => s !== victim);
    sk = { ...skeleton, stops: list, tradeoffs: [...(skeleton.tradeoffs || []), `Dropped ${byId[victim.candidate_id].name} to stay within your time and budget.`] };
    stops = schedule(sk, byId, prefs, geo, cur);
    cost = estimateCost(stops, prefs, cur);
    check = validatePlan(stops, cost, prefs, weather, sk);
  }
  return { skeleton: sk, stops, cost, check };
}

function genericFallback(prefs, geo, weather, assumptions, cur, places) {
  return {
    title: `A simple Saturday in ${geo.name}`,
    summary: 'I could not find mapped places matching your filters near you, so here is a fallback plan you can fill in with places you know.',
    city: geo.name,
    start: geo.start,
    weather,
    stops: [],
    fallback_steps: [
      `${prefs.start_time}: start with a slow walk in the nearest park or a quiet street (free).`,
      `About an hour in: sit-down ${prefs.constraints.vegetarian ? 'vegetarian ' : ''}meal at a local place you trust (about ${cur.sym}${Math.round(prefs.budget * 0.4)}).`,
      `Then something for your interests (${prefs.interests.join(', ')}): a bookshop, gallery or café within 2 km.`,
      'End with dessert or chai and head home before you feel drained.',
    ],
    cost: { total: 0, budget: prefs.budget, currency: cur.sym, places: 0, travel: 0, buffer: 0, note: 'No specific places, so no estimate.' },
    check: { ok: true, issues: [{ severity: 'warn', code: 'fallback', msg: `No places found (${places.source}${places.error ? ': ' + places.error : ''}).` }] },
    tradeoffs: ['Generic plan because the map data had nothing matching nearby.'],
    tips: ['Try a larger nearby city, or remove a constraint, for specific suggestions.'],
    assumptions,
    data_source: places.source,
    planner: 'fallback',
    prefs: { ...prefs, constraints: Object.entries(prefs.constraints).filter(([, v]) => v).map(([k]) => k) },
  };
}

function fill(skeleton, byId, shortlist, prefs, geo, cur, weather, check0) {
  const errs = (c) => c.issues.filter((i) => i.severity === 'error').length;
  let sk = skeleton;
  let stops = schedule(sk, byId, prefs, geo, cur);
  let cost = estimateCost(stops, prefs, cur);
  let check = check0;
  const used = new Set((sk.stops || []).map((s) => s.candidate_id));
  const ok = (c) => !used.has(c.id) && !((prefs.constraints.vegetarian || prefs.constraints.vegan) && ['non_veg_focused', 'unknown'].includes(c.veg)) && !(prefs.constraints.avoid_crowds && c.crowd_risk) && !(prefs.constraints.no_alcohol && c.alcohol);
  const hasMeal = () => stops.some((s) => ['restaurant', 'cafe', 'fast_food'].includes(s.kind));
  for (let round = 0; round < 3; round++) {
    const last = stops[stops.length - 1] || geo.start;
    const pool = [...shortlist.food, ...shortlist.activities].filter(ok)
      .map((c) => ({ c, d: last.lat ? Math.hypot(c.lat - last.lat, c.lon - last.lon) * 111 : c.dist_km }))
      .filter((x) => x.d < 6)
      .sort((a, b) => (!hasMeal() && byId[b.c.id] && ['restaurant', 'cafe', 'fast_food'].includes(b.c.kind) ? 1 : 0) - (!hasMeal() && ['restaurant', 'cafe', 'fast_food'].includes(a.c.kind) ? 1 : 0) || a.d - b.d);
    let added = false;
    for (const { c } of pool) {
      const why = ['restaurant', 'cafe', 'fast_food'].includes(c.kind)
        ? `A ${c.label.toLowerCase()} close to your previous stop${prefs.constraints.vegetarian ? ' with vegetarian food' : ''}, so you can eat without a long ride.`
        : `Close to your previous stop and fits your interest in ${c.interests.filter((i) => prefs.interests.includes(i)).join(', ') || 'exploring'}${c.est_cost_pp ? '' : ', and it is free'}.`;
      const trial = { ...sk, stops: [...(sk.stops || []), { candidate_id: c.id, duration_min: c.duration_min, what_to_do: `Take your time at ${c.name}.`, why_it_fits: why }] };
      const st = schedule(trial, byId, prefs, geo, cur);
      const co = estimateCost(st, prefs, cur);
      const ch = validatePlan(st, co, prefs, weather, trial);
      if (errs(ch) <= errs(check) && !ch.issues.some((i) => ['time', 'budget', 'budget_unexplained'].includes(i.code))) {
        sk = trial; stops = st; cost = co; check = ch; used.add(c.id); added = true;
        break;
      }
    }
    if (!added || !check.issues.some((i) => i.code === 'short' || i.code === 'no_food')) break;
  }
  return { skeleton: sk, stops, cost, check };
}
