"""Canonical JSON helpers backed by meteorjson (Trail of Bits' maintained fork of orjson)."""

from __future__ import annotations

import meteorjson

_SORT = meteorjson.OPT_SORT_KEYS


def dumps_canonical(value: object) -> bytes:
    """Serialize *value* to sorted-key JSON bytes for hashing and HMAC payloads."""
    return meteorjson.dumps(value, option=_SORT)


def loads(data: bytes | str) -> object:
    """Parse JSON bytes or text."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return meteorjson.loads(data)


def extract_json_object(raw: str) -> dict:
    """Parse the first JSON object in an LLM reply (code fences / prose tolerated)."""
    import json

    text = raw.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("LLM reply contains no JSON object")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("LLM reply is not a JSON object")
    return data
