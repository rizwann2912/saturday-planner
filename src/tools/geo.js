// Tools 2 + 3: geocodeCity and getWeather (both free, no API key).
// Open-Meteo geocoding first, Nominatim (OpenStreetMap) as fallback and for "start area" lookups.

const UA = { 'User-Agent': 'saturday-planner-demo/1.0 (assignment prototype)' };

async function getJSON(url, { timeout = 8000, headers = {} } = {}) {
  const cache = caches.default;
  const key = new Request(url);
  const hit = await cache.match(key);
  if (hit) return hit.json();
  const res = await fetch(url, { headers: { ...UA, ...headers }, signal: AbortSignal.timeout(timeout) });
  if (!res.ok) throw new Error(`${new URL(url).host} returned ${res.status}`);
  const data = await res.json();
  // Cache successful lookups for a day; be polite to free public APIs.
  await cache.put(key, new Response(JSON.stringify(data), { headers: { 'Cache-Control': 'max-age=86400', 'Content-Type': 'application/json' } }));
  return data;
}

export async function geocodeCity(city, startArea) {
  let place = null;
  let source = null;
  // Nominatim first: it knows alternate names (Bangalore -> Bengaluru, Gurgaon -> Gurugram).
  try {
    const nm = await getJSON(`https://nominatim.openstreetmap.org/search?q=${encodeURIComponent(city)}&format=jsonv2&limit=5&addressdetails=1&accept-language=en`);
    const r = (nm || []).filter((x) => ['city', 'town', 'village', 'municipality', 'county', 'state_district', 'suburb'].includes(x.addresstype) || x.category === 'place' || x.type === 'administrative')
      .sort((a, b) => (b.importance || 0) - (a.importance || 0))[0];
    if (r) {
      const a = r.address || {};
      place = { name: a.city || a.town || a.village || r.name || city, admin: a.state, country: a.country, country_code: (a.country_code || '').toUpperCase(), lat: +r.lat, lon: +r.lon };
      source = 'nominatim';
    }
  } catch { /* fall through */ }

  if (!place) {
    const om = await getJSON(`https://geocoding-api.open-meteo.com/v1/search?name=${encodeURIComponent(city)}&count=10&language=en&format=json`);
    const r = (om?.results || []).sort((a, b) => (b.population || 0) - (a.population || 0))[0];
    if (!r) return null;
    place = { name: r.name, admin: r.admin1, country: r.country, country_code: (r.country_code || '').toUpperCase(), lat: r.latitude, lon: r.longitude };
    source = 'open-meteo geocoding';
  }

  // Optional neighbourhood, so distances are measured from where the user actually starts.
  let start = { lat: place.lat, lon: place.lon, label: `${place.name} centre`, known: false };
  if (startArea) {
    try {
      const nm = await getJSON(`https://nominatim.openstreetmap.org/search?q=${encodeURIComponent(`${startArea}, ${place.name}`)}&format=jsonv2&limit=1&accept-language=en`);
      const r = nm?.[0];
      if (r && haversineKm(place.lat, place.lon, +r.lat, +r.lon) < 60) start = { lat: +r.lat, lon: +r.lon, label: startArea, known: true };
    } catch { /* keep city centre */ }
  }
  return { ...place, start, source };
}

// Weather for the coming Saturday (or today, if today is Saturday).
export async function getWeather(lat, lon) {
  const d = await getJSON(
    `https://api.open-meteo.com/v1/forecast?latitude=${lat.toFixed(3)}&longitude=${lon.toFixed(3)}&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=auto&forecast_days=7`,
    { timeout: 6000 },
  );
  const days = d?.daily?.time || [];
  const idx = days.findIndex((t) => new Date(`${t}T12:00:00Z`).getUTCDay() === 6);
  if (idx === -1) return null;
  const code = d.daily.weather_code[idx];
  const rain = d.daily.precipitation_probability_max[idx] ?? 0;
  const tmax = d.daily.temperature_2m_max[idx];
  const tmin = d.daily.temperature_2m_min[idx];
  return {
    date: days[idx],
    summary: describeCode(code),
    rain_chance: rain,
    t_max: tmax,
    t_min: tmin,
    outdoor_ok: rain < 55 && tmax < 38,
    note: rain >= 55 ? 'Rain likely: indoor options preferred.' : tmax >= 38 ? 'Very hot: keep outdoor parts short or near sunset.' : 'Good weather for being outside.',
  };
}

function describeCode(c) {
  if (c === 0) return 'Clear sky';
  if (c <= 3) return 'Partly cloudy';
  if (c <= 48) return 'Fog / haze';
  if (c <= 67) return 'Rain';
  if (c <= 77) return 'Snow';
  if (c <= 82) return 'Rain showers';
  return 'Thunderstorms';
}

export function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const toRad = (x) => (x * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(a));
}
