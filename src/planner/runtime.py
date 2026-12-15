"""The only module that touches Cloudflare Workers APIs (fetch, Cache API, Workers AI).

Every tool receives a runtime object with three methods: fetch_json, cache_get/cache_put and
llm_json. Tests pass a fake runtime, so the planning logic runs in plain CPython.
"""
import asyncio
import json
import time
from urllib.parse import urlparse

from js import Object, Request as JsRequest, Response as JsResponse, caches, fetch as js_fetch
from pyodide.ffi import to_js

from .llm import MODELS, extract_json

UA = "saturday-planner-demo/1.0 (assignment prototype)"


def _js(obj):
    return to_js(obj, dict_converter=Object.fromEntries)


def _plain(obj):
    """Workers AI returns JS-backed mappings; turn them into plain Python data."""
    if hasattr(obj, "to_py"):
        obj = obj.to_py()
    return json.loads(json.dumps(obj, default=str))


class HttpError(Exception):
    pass


class WorkersRuntime:
    def __init__(self, env):
        self.env = env

    # ---- Cache API (shared per data centre; keeps us polite to free public APIs) ----
    async def cache_get(self, key):
        try:
            hit = await caches.default.match(JsRequest.new(key))
            if hit:
                return json.loads(await hit.text())
        except Exception:
            pass
        return None

    async def cache_put(self, key, data, ttl):
        try:
            headers = {"Cache-Control": f"max-age={ttl}", "Content-Type": "application/json"}
            await caches.default.put(JsRequest.new(key), JsResponse.new(json.dumps(data), _js({"headers": headers})))
        except Exception:
            pass

    # ---- HTTP ----
    async def fetch_json(self, url, *, method="GET", body=None, headers=None, timeout=8.0, ttl=0, cache_key=None):
        key = cache_key or (url if method == "GET" else None)
        if ttl and key:
            hit = await self.cache_get(key)
            if hit is not None:
                return hit
        init = {"method": method, "headers": {"User-Agent": UA, **(headers or {})}}
        if body is not None:
            init["body"] = body
        host = urlparse(url).hostname

        async def go():
            res = await js_fetch(url, _js(init))
            if not res.ok:
                raise HttpError(f"{host} {res.status}")
            return await res.text()

        try:
            text = await asyncio.wait_for(go(), timeout)
        except asyncio.TimeoutError:
            raise HttpError(f"{host} timeout") from None
        try:
            data = json.loads(text)
        except ValueError:
            raise HttpError(f"{host} returned an error page") from None
        if ttl and key:
            await self.cache_put(key, data, ttl)
        return data

    # ---- Workers AI ----
    async def llm_json(self, *, system, user, schema=None, max_tokens=1400, temperature=0.3, timeout=30.0, models=None, accept=None):
        """Ask for JSON. Primary model first, smaller fallback model next; each with JSON-schema
        mode, then without (some models reject schemas). `accept(data)` can reject a well-formed but
        useless answer (e.g. a plan with no stops), which moves on to the next option.
        Returns (data, model) or raises."""
        if not getattr(self.env, "AI", None):
            raise RuntimeError("No AI binding configured")
        deadline = time.time() + timeout * 1.5
        last = None
        for model in models or MODELS:
            if time.time() > deadline:
                break
            for use_schema in ([True, False] if schema else [False]):
                req = {
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                }
                if use_schema:
                    req["response_format"] = {"type": "json_schema", "json_schema": schema}
                budget = max(2.0, min(timeout, deadline - time.time()))
                try:
                    res = await asyncio.wait_for(self._run(model, req), budget)
                    raw = res.get("response") if isinstance(res, dict) else res
                    data = extract_json(raw)
                    if isinstance(data, dict) and (accept is None or accept(data)):
                        return data, model
                    last = ValueError("Model returned no usable JSON")
                except asyncio.TimeoutError:
                    last = TimeoutError(f"LLM timed out after {budget:.0f} s")
                except Exception as e:  # noqa: BLE001 - any model error -> try the next option
                    last = e
        raise last or RuntimeError("LLM failed")

    async def _run(self, model, req):
        return _plain(await self.env.AI.run(model, _js(req)))
