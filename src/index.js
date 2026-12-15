// Worker entry: static UI is served from /public; the agent runs at POST /api/plan and
// streams its trace as Server-Sent Events so the UI can show "what the agent is doing" live.
import { runAgent } from './agent.js';

const MAX_TEXT = 1500;

function clean(body) {
  const str = (v, n = 120) => (typeof v === 'string' ? v.slice(0, n) : typeof v === 'number' ? String(v) : undefined);
  const arr = (v) => (Array.isArray(v) ? v : typeof v === 'string' ? v.split(',') : []).map((x) => String(x).trim().slice(0, 60)).filter(Boolean).slice(0, 12);
  return {
    city: str(body.city),
    start_area: str(body.start_area),
    budget: typeof body.budget === 'number' ? body.budget : str(body.budget, 30),
    available_time: str(body.available_time, 40),
    start_time: str(body.start_time, 20),
    group_size: body.group_size,
    mood: str(body.mood, 200),
    interests: arr(body.interests),
    constraints: arr(body.constraints),
    text: str(body.text, MAX_TEXT),
    skip_clarify: !!body.skip_clarify,
  };
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    if (url.pathname === '/api/health') return Response.json({ ok: true, ai: !!env.AI });

    if (url.pathname === '/api/plan' && request.method === 'POST') {
      let body;
      try {
        body = await request.json();
      } catch {
        return Response.json({ error: 'Send a JSON body.' }, { status: 400 });
      }
      // Accept the assignment's exact JSON shape, or free text in "text" (which may itself be JSON).
      if (typeof body.text === 'string' && body.text.trim().startsWith('{')) {
        try { body = { ...JSON.parse(body.text), skip_clarify: body.skip_clarify }; } catch { /* treat as plain text */ }
      }
      const input = clean(body);

      const { readable, writable } = new TransformStream();
      const writer = writable.getWriter();
      const enc = new TextEncoder();
      const emit = (ev) => writer.write(enc.encode(`data: ${JSON.stringify(ev)}\n\n`)).catch(() => {});

      ctx.waitUntil(
        (async () => {
          try {
            await runAgent(env, input, emit);
          } catch (e) {
            await emit({ type: 'error', code: 'agent_failed', message: `Something went wrong while planning: ${e.message || e}. Please try again.` });
          } finally {
            await emit({ type: 'end' });
            await writer.close().catch(() => {});
          }
        })(),
      );

      return new Response(readable, {
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no' },
      });
    }

    if (url.pathname.startsWith('/api/')) return Response.json({ error: 'Not found' }, { status: 404 });
    return env.ASSETS ? env.ASSETS.fetch(request) : new Response('Not found', { status: 404 });
  },
};
