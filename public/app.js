const INTERESTS = ['food', 'coffee', 'music', 'walks', 'nature', 'art', 'history', 'books', 'shopping', 'movies', 'games', 'nightlife'];
const CONSTRAINTS = ['vegetarian', 'vegan', 'avoid crowded places', 'no alcohol', 'wheelchair access', 'kid-friendly', 'stay nearby'];

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function chips(el, items) {
  el.innerHTML = items.map((i) => `<button type="button" class="chip" data-v="${esc(i)}">${esc(i)}</button>`).join('');
  el.addEventListener('click', (e) => {
    const b = e.target.closest('.chip');
    if (b) b.classList.toggle('on');
  });
}
chips($('#interestChips'), INTERESTS);
chips($('#constraintChips'), CONSTRAINTS);

let mode = 'form';
$$('.tab').forEach((t) =>
  t.addEventListener('click', () => {
    mode = t.dataset.tab;
    $$('.tab').forEach((x) => x.classList.toggle('active', x === t));
    $$('.pane').forEach((p) => p.classList.toggle('hidden', p.dataset.pane !== mode));
    $('input[name=city]').required = mode === 'form';
  }),
);

const PRESETS = {
  sample: { city: 'Bangalore', budget: 2000, available_time: '4 hours', mood: 'tired but wants to do something fun', interests: ['food', 'music', 'walks'], constraints: ['vegetarian', 'avoid crowded places'] },
  delhi: { city: 'New Delhi', start_area: 'Khan Market', budget: 1500, available_time: '5 hours', start_time: '12:00', group_size: 2, mood: 'curious, slow day', interests: ['books', 'art', 'coffee'], constraints: ['vegetarian', 'no alcohol'] },
  vague: { text: 'I want to do something fun this Saturday, not sure what' },
  tiny: { city: 'Mumbai', budget: 200, available_time: '3 hours', mood: 'bored, want to get out', interests: ['walks', 'food'], constraints: [] },
  nowhere: { city: 'Atlantisville', budget: 1000, available_time: '3 hours', mood: 'happy', interests: ['food'], constraints: [] },
};

function setForm(p) {
  const f = $('#planForm');
  if (p.text) {
    $$('.tab')[1].click();
    f.text.value = p.text;
    return;
  }
  $$('.tab')[0].click();
  for (const k of ['city', 'start_area', 'budget', 'available_time', 'mood']) f[k].value = p[k] ?? '';
  f.start_time.value = p.start_time || '';
  f.group_size.value = p.group_size || 1;
  $$('#interestChips .chip').forEach((c) => c.classList.toggle('on', (p.interests || []).includes(c.dataset.v)));
  $$('#constraintChips .chip').forEach((c) => c.classList.toggle('on', (p.constraints || []).includes(c.dataset.v)));
  $('#interestExtra').value = '';
  $('#constraintExtra').value = '';
}
$$('[data-preset]').forEach((b) => b.addEventListener('click', () => setForm(PRESETS[b.dataset.preset])));
setForm(PRESETS.sample);

function collect() {
  const f = $('#planForm');
  if (mode === 'text') return { text: f.text.value.trim() };
  const extra = (id) => $(id).value.split(',').map((s) => s.trim()).filter(Boolean);
  const interests = [...$$('#interestChips .chip.on').map((c) => c.dataset.v), ...extra('#interestExtra')];
  const constraints = [...$$('#constraintChips .chip.on').map((c) => c.dataset.v), ...extra('#constraintExtra')];
  return {
    city: f.city.value.trim(),
    start_area: f.start_area.value.trim() || undefined,
    budget: f.budget.value ? Number(f.budget.value) : undefined,
    available_time: f.available_time.value.trim() || undefined,
    start_time: f.start_time.value || undefined,
    group_size: Number(f.group_size.value) || 1,
    mood: f.mood.value.trim() || undefined,
    interests,
    constraints,
  };
}

const ICON = { running: '<span class="spin"></span>', done: '✓', error: '✕' };
let rawLog = [];

function renderStep(ev) {
  const list = $('#trace');
  $('.empty', list)?.remove();
  let li = $(`li[data-id="${ev.id}"]`, list);
  if (!li) {
    li = document.createElement('li');
    li.dataset.id = ev.id;
    list.appendChild(li);
  }
  li.className = `step ${ev.status}`;
  li.innerHTML = `<span class="ico">${ICON[ev.status] || ''}</span>
    <div><div class="tool"><code>${esc(ev.tool)}</code>${ev.ms ? `<span class="ms">${ev.ms} ms</span>` : ''}</div>
    ${ev.detail ? `<div class="detail">${esc(ev.detail)}</div>` : ''}
    ${ev.result ? `<div class="res">${esc(ev.result)}</div>` : ''}</div>`;
  list.scrollTop = list.scrollHeight;
}

async function run(payload) {
  $('#trace').innerHTML = '';
  ['#clarify', '#error', '#result'].forEach((s) => $(s).classList.add('hidden'));
  rawLog = [];
  $('#raw').textContent = '';
  const btn = $('#goBtn');
  btn.disabled = true;
  btn.textContent = 'Planning…';
  const t0 = performance.now();
  try {
    const res = await fetch('/api/plan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    if (!res.ok || !res.body) throw new Error(`Server returned ${res.status}`);
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) !== -1) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        const line = chunk.split('\n').find((l) => l.startsWith('data: '));
        if (!line) continue;
        handle(JSON.parse(line.slice(6)), payload);
      }
    }
    const li = document.createElement('li');
    li.className = 'step total';
    li.innerHTML = `<span class="ico">⏱</span><div class="detail">Finished in ${((performance.now() - t0) / 1000).toFixed(1)} s</div>`;
    $('#trace').appendChild(li);
  } catch (e) {
    showError(`Could not reach the planner (${e.message}). Check your connection and try again.`);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Plan my Saturday';
  }
}

function handle(ev, payload) {
  rawLog.push(ev);
  $('#raw').textContent = rawLog.map((e) => JSON.stringify(e)).join('\n');
  if (ev.type === 'step') renderStep(ev);
  else if (ev.type === 'clarify') showClarify(ev, payload);
  else if (ev.type === 'error') showError(ev.message);
  else if (ev.type === 'plan') showPlan(ev.plan);
}

function showError(msg) {
  const el = $('#error');
  el.innerHTML = `<h3>Hmm, I couldn't plan that</h3><p>${esc(msg)}</p>`;
  el.classList.remove('hidden');
}

function showClarify(ev, payload) {
  const el = $('#clarify');
  el.innerHTML = `<h3>Quick question${ev.questions.length > 1 ? 's' : ''} before I plan</h3>
    <form id="clarifyForm">${ev.questions.map((q) => `<label>${esc(q.q)}<input name="${esc(q.id)}" required /></label>`).join('')}
    <div class="actions"><button class="go" type="submit">Continue</button>
    ${ev.partial?.city ? '<button type="button" class="ghost" id="skipQ">Skip, just plan it</button>' : ''}</div></form>`;
  el.classList.remove('hidden');
  $('#clarifyForm').addEventListener('submit', (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const next = { ...payload };
    const answers = [...fd.entries()].map(([k, v]) => `${k === 'city' ? 'City' : 'Interests'}: ${v}`).join('. ');
    if (fd.get('city') && mode === 'form') next.city = fd.get('city');
    next.text = [payload.text, answers].filter(Boolean).join('. ');
    if (fd.get('vibe') && mode === 'form') next.interests = [...(payload.interests || []), ...String(fd.get('vibe')).split(',')];
    run(next);
  });
  $('#skipQ')?.addEventListener('click', () => run({ ...payload, skip_clarify: true }));
}

const VEG = { veg_only: 'Pure veg', veg_options: 'Veg options', likely_veg_options: 'Likely veg options', unknown: 'Veg: check menu', non_veg_focused: 'Non-veg' };
let map;

function showPlan(p) {
  const el = $('#result');
  const cur = p.cost.currency;
  const pct = (a, b) => Math.min(100, Math.round((a / Math.max(1, b)) * 100));
  const used = p.check.used_minutes || 0;
  const issues = p.check.issues || [];
  el.innerHTML = `
  <div class="card plan">
    <div class="plan-head">
      <div><h2>${esc(p.title)}</h2><p class="summary">${esc(p.summary)}</p></div>
      <span class="badge ${p.check.ok ? 'ok' : 'warn'}">${p.check.ok ? 'Validated' : 'Best effort'}</span>
    </div>
    <div class="meta">
      ${p.weather ? `<span class="pill">🌤 ${esc(p.weather.summary)}, ${Math.round(p.weather.t_min)}–${Math.round(p.weather.t_max)}°C, ${p.weather.rain_chance}% rain</span>` : ''}
      <span class="pill">📍 ${esc(p.city)}${p.start.known ? ` · from ${esc(p.start.label)}` : ''}</span>
      <span class="pill">🗺 ${esc(p.data_source)}</span>
      <span class="pill">🧠 ${p.planner === 'llm' ? 'LLM planner' : p.planner === 'rules' ? 'Rule-based planner (LLM down)' : 'Fallback plan'}</span>
    </div>
    ${p.stops.length ? `<div class="bars">
      <div><div class="bar-label">Cost <b>${cur}${p.cost.total}</b> of ${cur}${p.cost.budget}</div><div class="bar"><i style="width:${pct(p.cost.total, p.cost.budget)}%" class="${p.cost.total > p.cost.budget ? 'over' : ''}"></i></div>
        <div class="tiny">places ${cur}${p.cost.places} · rides ${cur}${p.cost.travel} · buffer ${cur}${p.cost.buffer}</div></div>
      <div><div class="bar-label">Time <b>${Math.floor(used / 60)}h ${used % 60}m</b> of ${Math.floor(p.prefs.available_minutes / 60)}h ${p.prefs.available_minutes % 60}m</div><div class="bar"><i style="width:${pct(used, p.prefs.available_minutes)}%" class="${used > p.prefs.available_minutes ? 'over' : ''}"></i></div>
        <div class="tiny">${p.check.travel_minutes || 0} min of it travelling</div></div>
    </div>` : ''}
    <div class="plan-body">
      <ol class="timeline">
        ${p.stops.map((s, i) => `
          ${s.travel && s.travel.mode !== 'start' ? `<li class="leg">${s.travel.mode === 'walk' ? '🚶' : s.travel.mode.startsWith('bus') ? '🚌' : '🛺'} ${s.travel.min} min · ${s.travel.km} km${s.travel.cost ? ` · ~${cur}${s.travel.cost}` : ''} ${i === 0 ? `from ${esc(p.start.label)}` : ''}</li>` : ''}
          <li class="stop">
            <div class="time">${esc(s.start)}<span>${esc(s.end)}</span></div>
            <div class="stop-card">
              <div class="stop-top"><span class="num">${i + 1}</span><a href="${s.maps}" target="_blank" rel="noopener">${esc(s.name)}</a><span class="kind">${esc(s.label)}</span></div>
              <p class="what">${esc(s.what_to_do)}</p>
              <p class="why"><b>Why it fits:</b> ${esc(s.why_it_fits)}</p>
              <div class="tags">
                <span>${s.est_cost ? `~${cur}${s.est_cost}` : 'Free'}</span><span>${s.duration_min} min</span>
                ${s.veg ? `<span class="veg-${s.veg}">${VEG[s.veg] || ''}</span>` : ''}
                ${s.outdoor ? '<span>Outdoors</span>' : ''}${s.crowd_risk ? '<span class="warnt">Can be crowded</span>' : ''}
                ${s.opening_hours ? `<span title="${esc(s.opening_hours)}">Hours: ${esc(s.opening_hours.slice(0, 28))}</span>` : ''}
                ${s.osm ? `<a href="${s.osm}" target="_blank" rel="noopener">OSM</a>` : `<span>${esc(s.source)}</span>`}
              </div>
            </div>
          </li>`).join('')}
      </ol>
      ${p.fallback_steps ? `<ol class="fallback">${p.fallback_steps.map((x) => `<li>${esc(x)}</li>`).join('')}</ol>` : ''}
      ${p.stops.length ? '<div id="map" class="map"></div>' : ''}
    </div>
    <div class="cols">
      ${p.tradeoffs.length ? `<div><h4>Trade-offs</h4><ul>${p.tradeoffs.map((t) => `<li>${esc(t)}</li>`).join('')}</ul></div>` : ''}
      ${p.tips.length ? `<div><h4>Tips</h4><ul>${p.tips.map((t) => `<li>${esc(t)}</li>`).join('')}</ul></div>` : ''}
      ${issues.length ? `<div><h4>Checks</h4><ul>${issues.map((i) => `<li class="${i.severity}">${i.severity === 'error' ? '✕' : '!'} ${esc(i.msg)}</li>`).join('')}</ul></div>` : ''}
      ${p.assumptions?.length ? `<div><h4>Assumptions</h4><ul>${p.assumptions.map((a) => `<li>${esc(a)}</li>`).join('')}</ul></div>` : ''}
    </div>
    <p class="tiny muted">${esc(p.cost.note || '')}</p>
  </div>`;
  el.classList.remove('hidden');
  el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  if (p.stops.length && window.L) drawMap(p);
}

function drawMap(p) {
  if (map) map.remove();
  map = L.map('map', { scrollWheelZoom: false });
  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 18, attribution: '© OpenStreetMap contributors' }).addTo(map);
  const pts = [...(p.start.known ? [[p.start.lat, p.start.lon]] : []), ...p.stops.map((s) => [s.lat, s.lon])];
  if (p.start.known) L.circleMarker(pts[0], { radius: 7, color: '#334155', fillOpacity: 0.9 }).addTo(map).bindTooltip('Start: ' + p.start.label);
  p.stops.forEach((s, i) => L.marker([s.lat, s.lon], { icon: L.divIcon({ className: 'pin', html: `<span>${i + 1}</span>`, iconSize: [26, 26] }) }).addTo(map).bindPopup(`<b>${esc(s.name)}</b><br>${esc(s.start)}`));
  L.polyline(pts, { color: '#f97316', weight: 3, dashArray: '6 6' }).addTo(map);
  map.fitBounds(pts, { padding: [30, 30] });
}

$('#rawToggle').addEventListener('change', (e) => $('#raw').classList.toggle('hidden', !e.target.checked));
$('#planForm').addEventListener('submit', (e) => {
  e.preventDefault();
  run(collect());
});
