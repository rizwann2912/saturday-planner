"""Python Worker entry point.

Static UI: served by Workers Static Assets from ./public (the Worker only runs for /api/*).
POST /api/plan  -> first plan; streams the agent's trace as Server-Sent Events.
POST /api/chat  -> one chat turn about the current plan (change it, ask about it, or start over).
GET  /api/health
"""
import asyncio
import json
from urllib.parse import urlparse

from js import Object, Response as JsResponse, TextEncoder, TransformStream
from pyodide.ffi import to_js
from workers import Response, WorkerEntrypoint

from planner.agent import dumps, run_agent, run_refine
from planner.runtime import WorkersRuntime

MAX_TEXT = 1500
MAX_BODY = 300_000  # chat requests carry the plan context back; keep a sane ceiling


def _json(data, status=200):
    return Response(json.dumps(data), status=status, headers={"Content-Type": "application/json"})


def clean_plan_input(body):
    def s(v, n=120):
        if isinstance(v, str):
            return v[:n]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return str(v)
        return None

    def arr(v):
        items = v if isinstance(v, list) else v.split(",") if isinstance(v, str) else []
        return [str(x).strip()[:60] for x in items if str(x).strip()][:12]

    budget = body.get("budget")
    return {
        "city": s(body.get("city")),
        "start_area": s(body.get("start_area")),
        "budget": budget if isinstance(budget, (int, float)) and not isinstance(budget, bool) else s(budget, 30),
        "available_time": s(body.get("available_time"), 40),
        "start_time": s(body.get("start_time"), 20),
        "group_size": body.get("group_size"),
        "mood": s(body.get("mood"), 200),
        "interests": arr(body.get("interests")),
        "constraints": arr(body.get("constraints")),
        "text": s(body.get("text"), MAX_TEXT),
        "skip_clarify": bool(body.get("skip_clarify")),
    }


def clean_chat_input(body):
    history = [
        {"role": "user" if h.get("role") == "user" else "agent", "text": str(h.get("text") or "")[:500]}
        for h in (body.get("history") or [])[-8:]
        if isinstance(h, dict)
    ]
    return {
        "message": str(body.get("message") or "")[:500],
        "context": body.get("context") if isinstance(body.get("context"), dict) else {},
        "plan": body.get("plan") if isinstance(body.get("plan"), dict) else {},
        "history": history,
    }


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        path = urlparse(request.url).path
        if path == "/api/health":
            return _json({"ok": True, "runtime": "python", "ai": bool(getattr(self.env, "AI", None))})
        if path not in ("/api/plan", "/api/chat") or request.method != "POST":
            return _json({"error": "Not found"}, 404)

        raw = await request.text()
        if len(raw) > MAX_BODY:
            return _json({"error": "Request too large."}, 413)
        try:
            body = json.loads(raw)
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return _json({"error": "Send a JSON object."}, 400)

        rt = WorkersRuntime(self.env)
        if path == "/api/plan":
            # Accept the assignment's exact JSON shape, or free text in "text" (which may itself be JSON).
            text = body.get("text")
            if isinstance(text, str) and text.strip().startswith("{"):
                try:
                    body = {**json.loads(text), "skip_clarify": body.get("skip_clarify")}
                except ValueError:
                    pass
            inp = clean_plan_input(body)
            job = lambda emit: run_agent(rt, inp, emit)  # noqa: E731
        else:
            inp = clean_chat_input(body)
            job = lambda emit: run_refine(rt, inp, emit)  # noqa: E731
        return self._stream(job)

    def _stream(self, job):
        """Run the agent in the background and stream each event as SSE while it works."""
        ts = TransformStream.new()
        writer = ts.writable.getWriter()
        enc = TextEncoder.new()

        async def emit(ev):
            try:
                await writer.write(enc.encode(f"data: {dumps(ev)}\n\n"))
            except Exception:  # noqa: BLE001 - client went away
                pass

        async def work():
            try:
                await job(emit)
            except Exception as e:  # noqa: BLE001
                await emit({"type": "error", "code": "agent_failed", "message": f"Something went wrong while planning: {e}. Please try again."})
            finally:
                await emit({"type": "end"})
                try:
                    await writer.close()
                except Exception:  # noqa: BLE001
                    pass

        self.ctx.waitUntil(asyncio.ensure_future(work()))
        headers = {"Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        return JsResponse.new(ts.readable, to_js({"headers": headers}, dict_converter=Object.fromEntries))
