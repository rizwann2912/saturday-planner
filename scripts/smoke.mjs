// Usage: node scripts/smoke.mjs [baseUrl]  - runs a few scenarios and prints the trace + plan summary.
const BASE = process.argv[2] || 'https://saturday-planner.mdrizwn12.workers.dev';
const CASES = {
  sample: { city: 'Bangalore', budget: 2000, available_time: '4 hours', mood: 'tired but wants to do something fun', interests: ['food', 'music', 'walks'], constraints: ['vegetarian', 'avoid crowded places'] },
  freetext: { text: "I'm in Gurgaon with about 3 hours and 1500 rupees. Feeling lazy but want to get out. Love books and coffee, vegetarian, hate crowds." },
  vague: { text: 'something fun this saturday?' },
  tiny_budget: { city: 'Mumbai', budget: 200, available_time: '3 hours', mood: 'bored', interests: ['walks', 'food'] },
  unknown_city: { city: 'Atlantisville', budget: 1000, available_time: '3 hours', interests: ['food'] },
};
const only = process.argv[3];
for (const [name, body] of Object.entries(CASES)) {
  if (only && name !== only) continue;
  const t0 = Date.now();
  const res = await fetch(`${BASE}/api/plan`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const text = await res.text();
  const events = text.split('\n\n').filter((l) => l.startsWith('data: ')).map((l) => JSON.parse(l.slice(6)));
  console.log(`\n=== ${name} (${((Date.now() - t0) / 1000).toFixed(1)}s)`);
  for (const e of events) {
    if (e.type === 'step' && e.status !== 'running') console.log(`  [${e.status}] ${e.tool}: ${e.result} (${e.ms}ms)`);
    if (e.type === 'clarify') console.log('  CLARIFY:', e.questions.map((q) => q.q).join(' | '));
    if (e.type === 'error') console.log('  ERROR:', e.message);
    if (e.type === 'plan') {
      const p = e.plan;
      console.log(`  PLAN: ${p.title} | ${p.planner} | ${p.cost.currency}${p.cost.total}/${p.cost.budget} | ok=${p.check.ok}`);
      for (const s of p.stops) console.log(`    ${s.start}-${s.end} ${s.name} [${s.label}${s.veg ? ', ' + s.veg : ''}] ${s.est_cost} +ride ${s.travel.min}m/${s.travel.cost} :: ${s.why_it_fits.slice(0, 110)}`);
      for (const i of p.check.issues) console.log(`    ${i.severity}: ${i.msg}`);
      if (p.tradeoffs.length) console.log('    tradeoffs:', p.tradeoffs.join(' / ').slice(0, 300));
    }
  }
}
