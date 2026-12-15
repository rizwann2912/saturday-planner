// Tools 4 + 5: getActivityOptions and getFoodOptions.
// Real places from OpenStreetMap (Overpass API). If Overpass is down or returns nothing,
// fall back to a small curated list for a few cities, and say so in the trace.
import { haversineKm } from './geo.js';
import { CURATED } from '../curated.js';

// Cost is a per-person estimate in INR; OSM has no prices, so these are labelled "estimated".
export const KINDS = {
  park:        { q: '["leisure"~"^(park|garden)$"]', interests: ['walks', 'nature'], cost: 0, dur: 50, outdoor: true, relax: true, label: 'Park / garden' },
  nature:      { q: '["leisure"="nature_reserve"]', interests: ['walks', 'nature'], cost: 0, dur: 75, outdoor: true, relax: true, label: 'Nature reserve' },
  lake:        { q: '["natural"="water"]["water"~"^(lake|reservoir|pond)$"]', interests: ['walks', 'nature'], cost: 0, dur: 40, outdoor: true, relax: true, label: 'Lake' },
  viewpoint:   { q: '["tourism"="viewpoint"]', interests: ['walks', 'nature'], cost: 0, dur: 30, outdoor: true, relax: true, label: 'Viewpoint' },
  museum:      { q: '["tourism"="museum"]', interests: ['art', 'culture_history'], cost: 100, dur: 75, label: 'Museum' },
  gallery:     { q: '["tourism"="gallery"]', interests: ['art'], cost: 0, dur: 45, relax: true, label: 'Art gallery' },
  arts_centre: { q: '["amenity"="arts_centre"]', interests: ['art', 'music'], cost: 200, dur: 75, label: 'Arts centre' },
  theatre:     { q: '["amenity"="theatre"]', interests: ['art', 'music'], cost: 500, dur: 120, label: 'Theatre' },
  music_venue: { q: '["amenity"="music_venue"]', interests: ['music', 'nightlife'], cost: 600, dur: 90, label: 'Live music venue' },
  live_bar:    { q: '["amenity"~"^(bar|pub|biergarten)$"]["live_music"="yes"]', interests: ['music', 'nightlife'], cost: 900, dur: 90, alcohol: true, label: 'Bar with live music' },
  music_shop:  { q: '["shop"~"^(music|musical_instrument)$"]', interests: ['music'], cost: 0, dur: 30, relax: true, label: 'Music store' },
  bookshop:    { q: '["shop"="books"]', interests: ['books'], cost: 0, dur: 40, relax: true, label: 'Bookshop' },
  library:     { q: '["amenity"="library"]', interests: ['books'], cost: 0, dur: 60, relax: true, label: 'Library' },
  cinema:      { q: '["amenity"="cinema"]', interests: ['movies'], cost: 350, dur: 150, label: 'Cinema' },
  historic:    { q: '["historic"~"^(monument|fort|castle|memorial|ruins|archaeological_site|tomb)$"]', interests: ['culture_history', 'walks'], cost: 50, dur: 60, outdoor: true, label: 'Historic site' },
  attraction:  { q: '["tourism"="attraction"]', interests: ['culture_history', 'walks'], cost: 50, dur: 60, crowd: true, label: 'Attraction' },
  mall:        { q: '["shop"="mall"]', interests: ['shopping', 'movies'], cost: 0, dur: 60, crowd: true, label: 'Mall' },
  market:      { q: '["amenity"="marketplace"]', interests: ['shopping', 'food'], cost: 0, dur: 45, crowd: true, outdoor: true, label: 'Market' },
  games:       { q: '["leisure"~"^(bowling_alley|amusement_arcade|escape_game)$"]', interests: ['games'], cost: 600, dur: 75, label: 'Games / bowling' },
  worship:     { q: '["amenity"="place_of_worship"]["wikidata"]', interests: ['spiritual', 'culture_history'], cost: 0, dur: 40, relax: true, label: 'Place of worship' },
  pub:         { q: '["amenity"~"^(pub|bar)$"]', interests: ['nightlife'], cost: 1000, dur: 90, alcohol: true, label: 'Pub / bar' },
};

export const FOOD_KINDS = {
  cafe:       { q: '["amenity"="cafe"]', cost: 350, dur: 45, label: 'Café', interests: ['coffee', 'food'] },
  restaurant: { q: '["amenity"="restaurant"]', cost: 600, dur: 70, label: 'Restaurant', interests: ['food'] },
  fast_food:  { q: '["amenity"="fast_food"]', cost: 250, dur: 30, label: 'Quick eats', interests: ['food'] },
  dessert:    { q: '["amenity"="ice_cream"]', cost: 150, dur: 20, label: 'Dessert / ice cream', interests: ['food'] },
};

const OVERPASS = [
  'https://overpass-api.de/api/interpreter',
  'https://overpass.private.coffee/api/interpreter',
  'https://maps.mail.ru/osm/tools/overpass/api/interpreter',
];

async function overpass(query) {
  const cache = caches.default;
  const key = new Request(`https://cache.local/overpass?q=${encodeURIComponent(query)}`);
  const hit = await cache.match(key);
  if (hit) return { ...(await hit.json()), cached: true };
  // Public Overpass servers are often overloaded; race the mirrors with a short timeout
  // instead of waiting on each one in turn.
  const attempt = async (url) => {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'User-Agent': 'saturday-planner-demo/1.0' },
      body: 'data=' + encodeURIComponent(query),
      signal: AbortSignal.timeout(6000),
    });
    if (!res.ok) throw new Error(`${new URL(url).host} ${res.status}`);
    const data = await res.json(); // mirrors with a broken DB answer 200 + HTML -> throws here
    if (!data.elements?.length) throw new Error(`${new URL(url).host} returned no elements`);
    return { elements: data.elements, endpoint: new URL(url).host };
  };
  try {
    const out = await Promise.any(OVERPASS.map(attempt));
    await cache.put(key, new Response(JSON.stringify(out), { headers: { 'Cache-Control': 'max-age=21600' } }));
    return out;
  } catch (e) {
    const reasons = (e.errors || [e]).map((x) => String(x.message || x).replace(/^The operation was aborted.*$/, 'timeout').replace(/^Unexpected token.*$/, 'mirror returned an error page'));
    throw new Error(`Overpass unavailable (${reasons.join('; ')})`);
  }
}

// Second live source: Photon (komoot's OpenStreetMap search). Fewer tags than Overpass
// (no opening hours / diet tags) but fast and reliable. One small request per kind, in parallel.
const PHOTON = {
  park: [['park', ['leisure:park', 'leisure:garden']]],
  nature: [['nature', ['leisure:nature_reserve']]],
  lake: [['lake', ['natural:water']]],
  viewpoint: [['view', ['tourism:viewpoint']]],
  museum: [['museum', ['tourism:museum']]],
  gallery: [['gallery', ['tourism:gallery']], ['art', ['tourism:gallery', 'amenity:arts_centre']]],
  arts_centre: [['centre', ['amenity:arts_centre']]],
  theatre: [['theatre', ['amenity:theatre']]],
  music_venue: [['music', ['amenity:music_venue', 'amenity:arts_centre']]],
  music_shop: [['music', ['shop:musical_instrument', 'shop:music']]],
  bookshop: [['book', ['shop:books']]],
  library: [['library', ['amenity:library']]],
  cinema: [['cinema', ['amenity:cinema']]],
  historic: [['monument', ['historic:monument', 'historic:memorial', 'historic:fort', 'historic:tomb']]],
  mall: [['mall', ['shop:mall']]],
  market: [['market', ['amenity:marketplace']]],
  games: [['bowling', ['leisure:bowling_alley', 'leisure:amusement_arcade']]],
  worship: [['temple', ['amenity:place_of_worship']]],
  pub: [['pub', ['amenity:pub', 'amenity:bar']]],
  cafe: [['cafe', ['amenity:cafe']], ['coffee', ['amenity:cafe']]],
  restaurant: [['restaurant', ['amenity:restaurant']]],
  dessert: [['ice cream', ['amenity:ice_cream']]],
};

async function photon(lat, lon, kinds, radiusM, vegetarian) {
  const dLat = radiusM / 111000;
  const dLon = radiusM / (111000 * Math.cos((lat * Math.PI) / 180));
  const bbox = [lon - dLon, lat - dLat, lon + dLon, lat + dLat].map((x) => x.toFixed(4)).join(',');
  const jobs = [];
  for (const k of kinds) for (const [q, tags] of PHOTON[k] || []) jobs.push([q, tags]);
  if (vegetarian) jobs.push(['veg', ['amenity:restaurant', 'amenity:cafe', 'amenity:fast_food']], ['bhavan', ['amenity:restaurant']]);
  const cache = caches.default;
  // Max 3 requests in flight and one retry on 429: shared Worker egress IPs get rate-limited fast.
  const limit = (fn) => {
    let active = 0;
    const queue = [];
    const next = () => {
      if (active >= 3 || !queue.length) return;
      active++;
      const [args, res, rej] = queue.shift();
      fn(...args).then(res, rej).finally(() => { active--; next(); });
    };
    return (...args) => new Promise((res, rej) => { queue.push([args, res, rej]); next(); });
  };
  const results = await Promise.allSettled(
    jobs.map(([q, tags]) => limit(async (q, tags) => {
      const url = `https://photon.komoot.io/api/?q=${encodeURIComponent(q)}&bbox=${bbox}&limit=20&lang=en&${tags.map((t) => `osm_tag=${t}`).join('&')}`;
      const key = new Request(url);
      const hit = await cache.match(key);
      if (hit) return hit.json();
      let res = await fetch(url, { headers: { 'User-Agent': 'saturday-planner-demo/1.0' }, signal: AbortSignal.timeout(7000) });
      if (res.status === 429) {
        await new Promise((r) => setTimeout(r, 1200));
        res = await fetch(url, { headers: { 'User-Agent': 'saturday-planner-demo/1.0' }, signal: AbortSignal.timeout(7000) });
      }
      if (!res.ok) throw new Error(`photon ${res.status}`);
      const data = await res.json();
      await cache.put(key, new Response(JSON.stringify(data), { headers: { 'Cache-Control': 'max-age=21600' } }));
      return data;
    })(q, tags)),
  );
  const ok = results.filter((r) => r.status === 'fulfilled');
  if (!ok.length) throw new Error(`Photon unavailable (${String(results[0]?.reason?.message || 'no response')})`);
  const T = { N: 'node', W: 'way', R: 'relation' };
  return ok.flatMap((r) => r.value.features || []).map((f) => {
    const p = f.properties || {};
    return {
      type: T[p.osm_type] || 'node',
      id: p.osm_id,
      lat: f.geometry.coordinates[1],
      lon: f.geometry.coordinates[0],
      tags: { name: p.name, [p.osm_key]: p.osm_value, ...(p.osm_value === 'water' && /lake|tank|pond|kere|talab|sarovar|reservoir/i.test(p.name || '') ? { water: 'lake' } : {}), 'addr:area': p.locality || p.district || p.street },
    };
  });
}

function kindOf(tags, table) {
  for (const [k, def] of Object.entries(table)) {
    // Evaluate the simple Overpass tag filters locally to classify each element.
    const parts = [...def.q.matchAll(/\["([^"]+)"(?:(=|~)"([^"]+)")?\]/g)];
    const ok = parts.every(([, key, op, val]) => {
      const v = tags[key];
      if (op === undefined) return v !== undefined;
      if (v === undefined) return false;
      return op === '=' ? v === val : new RegExp(val).test(v);
    });
    if (ok) return k;
  }
  return null;
}

// Vegetarian confidence from OSM tags + names (Indian context: "Bhavan", "Sagar", "Udupi" are usually pure veg).
export function vegStatus(tags = {}, name = '') {
  const cuisine = (tags.cuisine || '').toLowerCase();
  const n = name.toLowerCase();
  if (tags['diet:vegetarian'] === 'only' || tags['diet:vegan'] === 'only' || /vegetarian|vegan/.test(cuisine) || /pure veg|\bveg\b|bhavan|bhawan|sagar|udupi|saravana|haldiram|bikanervala|\bjain\b|sweets|annapoorna|vaishno/.test(n)) return 'veg_only';
  if (/chicken|kebab|kabab|mutton|fish|seafood|meat|non[- ]?veg|biryani|tandoori nights|bbq|barbeque|steak|grill house/.test(n) || /kebab|chicken|seafood|steak|barbecue|bbq|meat/.test(cuisine)) return 'non_veg_focused';
  if (tags['diet:vegetarian'] === 'yes' || tags['diet:vegan'] === 'yes') return 'veg_options';
  if (/south_indian|indian|pizza|ice_cream|dessert|coffee|cafe|bakery|chaat|italian|juice/.test(cuisine) || tags.amenity === 'cafe' || tags.amenity === 'ice_cream') return 'likely_veg_options';
  return 'unknown';
}

function toCandidate(el, kind, def, start, prefix, i) {
  const t = el.tags || {};
  const lat = el.lat ?? el.center?.lat;
  const lon = el.lon ?? el.center?.lon;
  let cost = def.cost;
  if (t.fee === 'no') cost = 0;
  return {
    id: `${prefix}${i}`,
    name: prettyName(t['name:en'] || t.name),
    kind,
    label: def.label,
    lat,
    lon,
    dist_km: +haversineKm(start.lat, start.lon, lat, lon).toFixed(1),
    est_cost_pp: cost,
    duration_min: def.dur,
    outdoor: !!def.outdoor,
    relaxing: !!def.relax,
    crowd_risk: !!def.crowd || t.tourism === 'attraction',
    alcohol: !!def.alcohol,
    interests: def.interests,
    opening_hours: t.opening_hours || null,
    cuisine: t.cuisine || null,
    veg: null,
    wheelchair: t.wheelchair || null,
    website: t.website || t['contact:website'] || null,
    source: 'OpenStreetMap',
    osm: `https://www.openstreetmap.org/${el.type}/${el.id}`,
  };
}

// Generic or placeholder names from map data ("park 2", "Garden") make bad suggestions.
function isJunkName(name) {
  const n = name.trim();
  return n.length < 4 || /^(park|garden|playground|ground|lake|cafe|restaurant|hotel|temple|library|ward|layout)\s*(no\.?\s*)?\d*$/i.test(n) || /^\d/.test(n) || /\b(ward|bbmp|plot|sector)\s*(no\.?)?\s*\d+/i.test(n);
}

export function prettyName(name) {
  return name === name.toLowerCase() ? name.replace(/\b[a-z]/g, (c) => c.toUpperCase()) : name;
}

// Cheap-eats signal from names (chai stalls, tiffin rooms, chaat): OSM has no prices.
function cheapFood(name, tags) {
  return /chai|\btea\b|tapri|juice|chaat|vada ?pav|tiffin|canteen|darshini|dhaba|bhel|momo|sweets|bakery|snacks/i.test(name) || /tea|juice/.test(tags.cuisine || '');
}

function closedOnSaturday(oh) {
  if (!oh) return false;
  return /\bSa\b[^;]*\boff\b/i.test(oh) || /\bSa\s+closed/i.test(oh);
}

function buildQuery(lat, lon, actKinds, foodKinds, rAct, rFood) {
  const lines = ['[out:json][timeout:20];'];
  for (const k of actKinds) lines.push(`nwr(around:${rAct},${lat},${lon})${KINDS[k].q}["name"];out center tags 25;`);
  for (const k of foodKinds) lines.push(`nwr(around:${rFood},${lat},${lon})${FOOD_KINDS[k].q}["name"];out center tags ${k === 'restaurant' ? 70 : 35};`);
  // Veg-tagged places are rare in OSM, so query them explicitly so they are not cut off by the limit above.
  lines.push(`nwr(around:${rFood * 1.5},${lat},${lon})["amenity"~"^(restaurant|cafe|fast_food)$"]["name"]["diet:vegetarian"~"^(yes|only)$"];out center tags 40;`);
  return lines.join('\n');
}

export function kindsForInterests(interests, prefs, weather) {
  const kinds = new Set(['park']);
  for (const [k, def] of Object.entries(KINDS)) if (def.interests.some((i) => interests.includes(i))) kinds.add(k);
  if (prefs.constraints.no_alcohol || !interests.includes('nightlife')) kinds.delete('pub');
  if (prefs.constraints.no_alcohol) kinds.delete('live_bar');
  if (weather && !weather.outdoor_ok) ['gallery', 'museum', 'bookshop'].forEach((k) => kinds.add(k));
  return [...kinds];
}

/**
 * Fetch both activity and food options in a single Overpass round trip.
 * radiusScale lets the agent widen the search when nothing matches (fallback path).
 */
export async function fetchPlaces({ geo, prefs, weather, radiusScale = 1 }) {
  const start = geo.start;
  const actKinds = kindsForInterests(prefs.interests, prefs, weather);
  const foodKinds = ['cafe', 'restaurant', 'dessert', 'fast_food'];
  const rAct = Math.round((prefs.constraints.avoid_long_travel ? 4000 : 7000) * radiusScale);
  const rFood = Math.round((prefs.constraints.avoid_long_travel ? 2500 : 4000) * radiusScale);
  const query = buildQuery(start.lat, start.lon, actKinds, foodKinds, rAct, rFood);

  let elements = [];
  let source = 'OpenStreetMap (live)';
  let error = null;
  try {
    const r = await overpass(query);
    elements = r.elements;
    source = `OpenStreetMap via Overpass (${r.endpoint || 'cache'})${r.cached ? ', cached' : ''}`;
  } catch (e) {
    error = String(e.message || e);
    try {
      elements = await photon(start.lat, start.lon, [...actKinds, ...foodKinds], rAct, prefs.constraints.vegetarian || prefs.constraints.vegan);
      source = 'OpenStreetMap via Photon search (Overpass servers busy right now, switched automatically)';
    } catch (e2) {
      error += `; ${e2.message || e2}`;
    }
  }
  // Photon covers a square of radius rAct for everything; keep food within the food radius.

  const seen = new Set();
  const activities = [];
  const food = [];
  for (const el of elements) {
    const t = el.tags || {};
    const name = t['name:en'] || t.name;
    if (!name || isJunkName(name)) continue;
    const dedupe = name.toLowerCase().replace(/[^a-z0-9]/g, '');
    if (seen.has(dedupe)) continue;
    const fk = kindOf(t, FOOD_KINDS);
    const ak = fk ? null : kindOf(t, KINDS);
    if (!fk && !ak) continue;
    seen.add(dedupe);
    if (closedOnSaturday(t.opening_hours)) continue;
    if (fk) {
      if (haversineKm(start.lat, start.lon, el.lat ?? el.center?.lat, el.lon ?? el.center?.lon) > (rFood * 1.6) / 1000) continue;
      const c = toCandidate(el, fk, FOOD_KINDS[fk], start, 'f', food.length + 1);
      c.veg = vegStatus(t, name);
      if (cheapFood(name, t)) { c.est_cost_pp = 80; c.label = 'Chai / cheap eats'; c.duration_min = 25; }
      food.push(c);
    } else {
      activities.push(toCandidate(el, ak, KINDS[ak], start, 'a', activities.length + 1));
    }
  }

  // Curated fallback for when the live data is thin or unavailable.
  let usedCurated = false;
  const cityKey = Object.keys(CURATED).find((k) => new RegExp(k, 'i').test(`${geo.name} ${geo.admin || ''}`));
  // Curated local picks are always mixed in (well-known, reliable places), and become the whole
  // list when live data is unavailable.
  if (cityKey) {
    usedCurated = true;
    for (const p of CURATED[cityKey]) {
      const dk = p.name.toLowerCase().replace(/[^a-z0-9]/g, '');
      if ([...seen].some((x) => x.includes(dk.slice(0, 10)) || dk.includes(x.slice(0, 10)))) continue;
      seen.add(dk);
      const isFood = !!FOOD_KINDS[p.kind];
      const def = isFood ? FOOD_KINDS[p.kind] : KINDS[p.kind];
      const list = isFood ? food : activities;
      const c = toCandidate({ type: 'node', id: 0, lat: p.lat, lon: p.lon, tags: { name: p.name, cuisine: p.cuisine } }, p.kind, def, start, isFood ? 'f' : 'a', list.length + 1);
      c.source = 'curated local pick';
      if (p.alcohol) c.alcohol = true;
      c.osm = null;
      if (p.cost != null) c.est_cost_pp = p.cost;
      if (p.crowd) c.crowd_risk = true;
      if (isFood) c.veg = p.veg || vegStatus({ cuisine: p.cuisine }, p.name);
      list.push(c);
    }
    source = elements.length ? `${source} + curated local picks` : 'Curated local picks only (live map data unavailable)';
  }

  return { activities, food, source, error, usedCurated, radius: { rAct, rFood } };
}

// Deterministic scoring so the LLM sees a short, relevant list (and cannot be distracted by 300 places).
export function rankCandidates({ activities, food }, prefs, weather) {
  const want = new Set(prefs.interests);
  const low = prefs.energy === 'low';
  const scoreAct = (c) => {
    let s = 0;
    s += c.interests.filter((i) => want.has(i)).length * 3;
    s -= c.dist_km * (low ? 0.6 : 0.3);
    if (low && c.relaxing) s += 2;
    if (prefs.constraints.avoid_crowds && c.crowd_risk) s -= 6;
    if (prefs.constraints.no_alcohol && c.alcohol) s -= 20;
    if (weather && !weather.outdoor_ok && c.outdoor) s -= 3;
    if (c.opening_hours) s += 0.5;
    if (c.website) s += 0.5;
    if (c.source === 'curated local pick') s += 1.5;
    return s;
  };
  const vegScore = { veg_only: 4, veg_options: 2.5, likely_veg_options: 1, unknown: -1, non_veg_focused: -20 };
  const scoreFood = (c) => {
    let s = 0;
    if (want.has('coffee') && c.kind === 'cafe') s += 3;
    if (want.has('food')) s += c.kind === 'restaurant' ? 2 : 1;
    s -= c.dist_km * (low ? 0.6 : 0.3);
    if (prefs.constraints.vegetarian || prefs.constraints.vegan) s += vegScore[c.veg] ?? 0;
    if (c.cuisine) s += 0.5;
    if (c.opening_hours) s += 0.5;
    if (c.source === 'curated local pick') s += 1.5;
    return s;
  };
  let acts = activities.map((c) => ({ ...c, score: +scoreAct(c).toFixed(2) }));
  let foods = food.map((c) => ({ ...c, score: +scoreFood(c).toFixed(2) }));
  if (prefs.constraints.vegetarian || prefs.constraints.vegan) foods = foods.filter((c) => c.veg !== 'non_veg_focused');
  if (prefs.constraints.no_alcohol) acts = acts.filter((c) => !c.alcohol);
  acts.sort((a, b) => b.score - a.score);
  foods.sort((a, b) => b.score - a.score);
  // Keep variety: at most 3 of the same kind in the shortlist.
  const diverse = (list, n) => {
    const per = {};
    return list.filter((c) => ((per[c.kind] = (per[c.kind] || 0) + 1) <= 3)).slice(0, n);
  };
  return { activities: diverse(acts, 14), food: diverse(foods, 10) };
}
