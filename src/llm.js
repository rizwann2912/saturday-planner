// Thin wrapper around Workers AI that always returns parsed JSON (or throws).
// Primary model first, a smaller model as fallback, then a retry without JSON mode.

const MODELS = [
  '@cf/meta/llama-3.3-70b-instruct-fp8-fast',
  '@cf/mistralai/mistral-small-3.1-24b-instruct',
];

export function extractJSON(text) {
  if (text == null) return null;
  if (typeof text === 'object') return text;
  const s = String(text).replace(/```(?:json)?/gi, '');
  const start = s.indexOf('{');
  const end = s.lastIndexOf('}');
  if (start === -1 || end <= start) return null;
  try {
    return JSON.parse(s.slice(start, end + 1));
  } catch {
    return null;
  }
}

function withTimeout(promise, ms) {
  return Promise.race([
    promise,
    new Promise((_, rej) => setTimeout(() => rej(new Error(`LLM timed out after ${ms} ms`)), ms)),
  ]);
}

export async function llmJSON(env, { system, user, schema, maxTokens = 1400, temperature = 0.3, timeoutMs = 30000, models = MODELS }) {
  if (!env.AI) throw new Error('No AI binding configured');
  let lastErr;
  const deadline = Date.now() + timeoutMs * 1.5;
  for (const model of models) {
    if (Date.now() > deadline) break;
    for (const useSchema of schema ? [true, false] : [false]) {
      try {
        const req = {
          messages: [
            { role: 'system', content: system },
            { role: 'user', content: user },
          ],
          max_tokens: maxTokens,
          temperature,
        };
        if (useSchema) req.response_format = { type: 'json_schema', json_schema: schema };
        const res = await withTimeout(env.AI.run(model, req), Math.max(2000, Math.min(timeoutMs, deadline - Date.now())));
        const raw = res?.response ?? res?.result?.response ?? res;
        const data = extractJSON(raw);
        if (data && typeof data === 'object') return { data, model };
        lastErr = new Error('Model returned no parseable JSON');
      } catch (e) {
        lastErr = e;
      }
    }
  }
  throw lastErr || new Error('LLM failed');
}
