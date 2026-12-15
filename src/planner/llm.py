"""LLM helpers that do not depend on the runtime: JSON extraction from model output."""
import json
import re

MODELS = [
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "@cf/mistralai/mistral-small-3.1-24b-instruct",
]


def extract_json(text):
    """Return the first JSON object in a model reply (which may wrap it in prose or ``` fences)."""
    if text is None:
        return None
    if isinstance(text, dict):
        return text
    s = re.sub(r"```(?:json)?", "", str(text), flags=re.I)
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(s[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
