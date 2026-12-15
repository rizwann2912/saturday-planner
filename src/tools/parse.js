// Tool 1: parseUserPreferences
// Rules first (deterministic, never fails), then the LLM fills gaps from free text and reads the mood.
// Explicit form values always win over anything the LLM infers.
import { llmJSON } from '../llm.js';

export const INTEREST_CATEGORIES = [
  'food', 'coffee', 'music', 'walks', 'nature', 'art', 'culture_history',
  'books', 'shopping', 'movies', 'games', 'nightlife', 'spiritual',
];

const INTEREST_SYNONYMS = {
  food: /\bfood(ie)?s?\b|\beat(ing)?\b|restaurant|dinner|lunch|brunch|dessert|chaat|biryani|snack|cuisine/i,
  coffee: /coffee|\bcaf(e|é)s?\b|\btea\b|\bchai\b/i,
  music: /music|\bgigs?\b|concert|jazz|live band|\bindie\b|karaoke/i,
  walks: /\bwalk(s|ing)?\b|stroll|wander/i,
  nature: /nature|\bparks?\b|garden|\blakes?\b|greenery|\btrees\b|outdoors?|sunset|\bhike\b|\btrek\b/i,
  art: /\barts?\b|gallery|galleries|exhibit|theatre|theater|painting|\bcrafts?\b/i,
  culture_history: /history|historic|heritage|monument|\bforts?\b|culture|museum/i,
  books: /\bbooks?\b|bookstore|library|\breading\b/i,
  shopping: /shopping|\bshops?\b|\bmarkets?\b|\bmalls?\b|thrift|flea/i,
  movies: /\bmovies?\b|\bfilms?\b|cinema/i,
  games: /\bgames?\b|gaming|bowling|arcade|escape room/i,
  nightlife: /night ?life|\bpubs?\b|\bbars?\b|\bclubs?\b|\bdrinks\b|brewery/i,
  spiritual: /temple|spiritual|church|mosque|gurudwara|meditat/i,
};

function parseMinutes(v) {
  if (v == null || v === '') return null;
  if (typeof v === 'number') return v > 24 ? v : Math.round(v * 60);
  const s = String(v).toLowerCase();
  if (/half ?a?n? ?day/.test(s)) return 300;
  if (/full ?day|whole day|all day/.test(s)) return 600;
  if (/evening/.test(s) && !/\d/.test(s)) return 240;
  if (/afternoon/.test(s) && !/\d/.test(s)) return 240;
  const range = s.match(/(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(h|hr|hour)/);
  if (range) return Math.round(((+range[1] + +range[2]) / 2) * 60);
  const h = s.match(/(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)\b/);
  const m = s.match(/(\d+)\s*(m|min|mins|minutes)\b/);
  let total = 0;
  if (h) total += parseFloat(h[1]) * 60;
  if (m) total += parseInt(m[1], 10);
  if (total) return Math.round(total);
  const bare = s.match(/^\s*(\d+(?:\.\d+)?)\s*$/);
  if (bare) return Math.round(parseFloat(bare[1]) * 60);
  return null;
}

function parseBudget(v) {
  if (v == null || v === '') return null;
  if (typeof v === 'number') return v;
  const s = String(v).toLowerCase().replace(/,/g, '');
  const k = s.match(/(\d+(?:\.\d+)?)\s*k\b/);
  if (k) return Math.round(parseFloat(k[1]) * 1000);
  const n = s.match(/(\d+(?:\.\d+)?)/);
  return n ? Math.round(parseFloat(n[1])) : null;
}

function parseStartTime(v) {
  if (!v) return null;
  const s = String(v).toLowerCase().trim();
  const m = s.match(/(\d{1,2})(?::(\d{2}))?\s*(am|pm)?/);
  if (!m) return null;
  let h = parseInt(m[1], 10);
  const min = m[2] ? parseInt(m[2], 10) : 0;
  if (m[3] === 'pm' && h < 12) h += 12;
  if (m[3] === 'am' && h === 12) h = 0;
  if (h > 23 || min > 59) return null;
  return `${String(h).padStart(2, '0')}:${String(min).padStart(2, '0')}`;
}

function constraintsFromText(list) {
  const t = (Array.isArray(list) ? list.join(' | ') : String(list || '')).toLowerCase();
  return {
    vegetarian: /\bveg(etarian)?\b|no meat|jain/.test(t) && !/non[- ]?veg/.test(t),
    vegan: /vegan/.test(t),
    avoid_crowds: /crowd|quiet|calm|peaceful|not busy|less people/.test(t),
    no_alcohol: /no (alcohol|drinks|booze)|sober|teetotal|don'?t drink/.test(t),
    wheelchair: /wheelchair|accessib|mobility/.test(t),
    kid_friendly: /kid|child|family/.test(t),
    avoid_long_travel: /no long travel|nearby|close by|walking distance|avoid travel/.test(t),
  };
}

function interestsFromText(list) {
  const t = Array.isArray(list) ? list.join(' | ') : String(list || '');
  return INTEREST_CATEGORIES.filter((c) => INTEREST_SYNONYMS[c].test(t));
}

function energyFromMood(mood) {
  const m = String(mood || '').toLowerCase();
  if (/tired|exhausted|lazy|low energy|chill|relax|slow|sleepy|drained|burnt/.test(m)) return 'low';
  if (/energetic|pumped|adventur|hyper|active|excited|party/.test(m)) return 'high';
  return 'medium';
}

const PARSE_SCHEMA = {
  type: 'object',
  properties: {
    city: { type: ['string', 'null'] },
    start_area: { type: ['string', 'null'] },
    budget: { type: ['number', 'null'] },
    available_minutes: { type: ['number', 'null'] },
    start_time: { type: ['string', 'null'] },
    group_size: { type: ['number', 'null'] },
    mood: { type: ['string', 'null'] },
    energy: { type: 'string', enum: ['low', 'medium', 'high'] },
    interests: { type: 'array', items: { type: 'string' } },
    constraints: { type: 'array', items: { type: 'string' } },
    vibe_summary: { type: 'string' },
  },
  required: ['energy', 'interests', 'constraints', 'vibe_summary'],
};

/**
 * input: { city, budget, available_time, mood, interests[], constraints[], start_time, start_area, group_size, text }
 */
export async function parseUserPreferences(env, input) {
  const free = (input.text || '').trim();

  // 1) Deterministic pass over structured fields + free text.
  const prefs = {
    city: input.city?.trim() || null,
    start_area: input.start_area?.trim() || null,
    budget: parseBudget(input.budget),
    available_minutes: parseMinutes(input.available_time),
    start_time: parseStartTime(input.start_time),
    group_size: Math.max(1, parseInt(input.group_size, 10) || 1),
    mood: input.mood?.trim() || null,
    interests: interestsFromText([...(input.interests || []), free]),
    raw_interests: input.interests || [],
    constraints: constraintsFromText([...(input.constraints || []), free]),
    raw_constraints: input.constraints || [],
    energy: energyFromMood(input.mood || free),
    vibe_summary: null,
  };
  const used = { llm: false, model: null, llm_error: null };
  // Budget in free text: "around 1500 total", "₹2k", "budget of 800", "1500 rupees".
  if (!prefs.budget && free) {
    const notTime = '(?!\\s*(?:h|hr|hrs|hour|hours|min|mins|minutes|pm|am|people|of us|friends)\\b)';
    const b = free.match(new RegExp(`(?:₹|rs\\.?|inr|budget(?: of| is)?|around|about|under|max)\\s*(\\d[\\d,]*(?:\\.\\d+)?\\s*k?)\\b${notTime}`, 'i'))
      || free.match(/\b(\d[\d,]{2,}|\d+(?:\.\d+)?\s*k)\s*(?:rs|rupees|inr|bucks|total|budget)\b/i);
    const val = b ? parseBudget(b[1]) : null;
    if (val && val >= 50) prefs.budget = val;
  }
  // Group size from free text.
  if (!input.group_size && free) {
    if (/\bwith (a|my|one) (friend|buddy|partner|wife|husband|girlfriend|boyfriend|date|colleague|sister|brother|mom|mother|dad|father)\b|\bcouple\b|\bthe two of us\b/i.test(free)) prefs.group_size = 2;
    const n = free.match(/\b(\d+|two|three|four|five|six) (of us|people|friends)\b/i);
    if (n) prefs.group_size = ({ two: 2, three: 3, four: 4, five: 5, six: 6 })[n[1].toLowerCase()] || parseInt(n[1], 10) + (/friends/i.test(n[2]) ? 1 : 0);
  }
  if (!prefs.available_minutes && free) prefs.available_minutes = parseMinutes((free.match(/\d+(?:\.\d+)?\s*(?:-|to)?\s*\d*\s*(?:hours?|hrs?)\b/i) || [])[0]);
  if (!prefs.city && free) {
    // Cheap rule: "I'm in Pune", "around Gurgaon", "visiting Mumbai".
    const explicit = free.match(/\bcity:\s*([^.\n]+)/i); // answer to the clarifying question
    const m = free.match(/\b(?:in|at|visiting|from)\s+([A-Z][a-zA-Z]+(?:\s[A-Z][a-zA-Z]+)?)/);
    if (explicit) prefs.city = explicit[1].trim();
    else if (m && !/^(The|My|A|An|Saturday|Sunday|Weekend|Morning|Evening|Afternoon)$/.test(m[1])) prefs.city = m[1];
  }

  // 2) LLM pass: read free text + mood. Only fills fields the user did not set explicitly.
  if (free || prefs.mood) {
    try {
      const { data, model } = await llmJSON(env, {
        schema: { name: 'prefs', schema: PARSE_SCHEMA },
        maxTokens: 500,
        temperature: 0.1,
        timeoutMs: 8000, // rules already cover the basics; don't make the user wait on the mood read
        system:
          'You extract Saturday-outing preferences from user text. Return ONLY JSON. ' +
          `interests: ONLY what the text actually mentions, chosen from: ${INTEREST_CATEGORIES.join(', ')}; [] if none are mentioned. ` +
          'constraints: short lowercase phrases such as "vegetarian", "avoid crowded places", "no alcohol". ' +
          'energy: low if tired/drained/wants calm, high if energetic, else medium. ' +
          'available_minutes: number of minutes if stated. start_time: 24h HH:MM if stated. budget: number in local currency if stated. ' +
          'city: the CITY mentioned ("I\'m in Pune" -> "Pune"; "Delhi, near Hauz Khas" -> city "Delhi", start_area "Hauz Khas"); null only if no place is mentioned. group_size: count the person plus anyone they mention ("with a friend" -> 2). Use null for anything else not stated. vibe_summary: one short phrase describing what would feel good for this person.',
        user: JSON.stringify({ free_text: free || null, mood: prefs.mood, interests: prefs.raw_interests, constraints: prefs.raw_constraints }),
      });
      used.llm = true;
      used.model = model;
      prefs.city ??= data.city || null;
      prefs.start_area ??= data.start_area || null;
      prefs.budget ??= parseBudget(data.budget);
      prefs.available_minutes ??= parseMinutes(data.available_minutes);
      prefs.start_time ??= parseStartTime(data.start_time);
      if (!input.group_size && data.group_size) prefs.group_size = Math.max(1, Math.round(data.group_size));
      prefs.mood ??= data.mood || null;
      if (['low', 'medium', 'high'].includes(data.energy)) prefs.energy = data.energy;
      const llmInterests = (data.interests || []).filter((x) => INTEREST_CATEGORIES.includes(x));
      prefs.interests = [...new Set([...prefs.interests, ...llmInterests])];
      const c2 = constraintsFromText(data.constraints || []);
      for (const k of Object.keys(c2)) prefs.constraints[k] = prefs.constraints[k] || c2[k];
      prefs.vibe_summary = data.vibe_summary || null;
    } catch (e) {
      used.llm_error = String(e.message || e);
    }
  }

  // "Delhi, near Hauz Khas" / "near Hauz Khas, Delhi" -> city + starting area.
  if (prefs.city && /,|\bnear\b/i.test(prefs.city)) {
    const parts = prefs.city.split(/,|\bnear\b/i).map((x) => x.trim()).filter(Boolean);
    const nearFirst = /^\s*near\b/i.test(prefs.city);
    if (parts.length >= 2) {
      prefs.city = nearFirst ? parts[parts.length - 1] : parts[0];
      prefs.start_area ??= nearFirst ? parts[0] : parts.slice(1).join(', ');
    }
  }
  if (free && !prefs.start_area) {
    const a = free.match(/\b(?:near|around|from|in)\s+([A-Z][a-zA-Z]+(?:\s[A-Z][a-zA-Z]+)?),\s*([A-Z][a-zA-Z]+)/);
    if (a && prefs.city && a[2].toLowerCase() === prefs.city.toLowerCase()) prefs.start_area = a[1];
  }

  // 3) Decide what is missing. Ask only what blocks a good plan; assume the rest and say so.
  const questions = [];
  const assumptions = [];
  if (!prefs.city) questions.push({ id: 'city', q: 'Which city (and ideally which area) will you be in on Saturday?' });
  if (!prefs.interests.length && !prefs.mood)
    questions.push({ id: 'vibe', q: 'What sounds fun right now: food, music, a walk in a park, art, books, a movie, or something else?' });

  if (!prefs.budget) {
    prefs.budget = 1500;
    assumptions.push('No budget given, so I assumed ₹1,500 in total.');
  }
  if (!prefs.available_minutes) {
    prefs.available_minutes = 240;
    assumptions.push('No time window given, so I assumed about 4 hours.');
  }
  if (!prefs.start_time) {
    prefs.start_time = prefs.available_minutes > 360 ? '11:00' : '15:30';
    assumptions.push(`Start time assumed ${prefs.start_time} (pick your own in the form to change it).`);
  }
  if (!prefs.interests.length) {
    prefs.interests = prefs.energy === 'low' ? ['coffee', 'walks'] : ['food', 'walks'];
    assumptions.push(`No clear interests, so I leaned on ${prefs.interests.join(' + ')} to match your mood.`);
  }

  return { prefs, questions: questions.slice(0, 2), assumptions, used };
}
