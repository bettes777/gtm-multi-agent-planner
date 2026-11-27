"""SerpAPI Google search via the REST endpoint (https://serpapi.com/search.json).

Standard library only; results are cached on disk with a timestamp so reruns are
cheaper and reproducible (mitigates source volatility and API rate limits).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

SERPAPI_URL = "https://serpapi.com/search.json"
CACHE_DIR = Path(os.environ.get("GTM_OUTPUT_DIR", "outputs")) / "cache" / "serpapi"
CACHE_TTL_HOURS = float(os.environ.get("SERPAPI_CACHE_TTL_HOURS", "24"))


def _default_get(url: str, timeout: float = 20.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - fixed https host
        return json.loads(resp.read().decode())


def parse_results(payload: dict, num: int) -> list[dict]:
    if "error" in payload:
        raise RuntimeError(f"SerpAPI error: {payload['error']}")
    out = []
    for r in payload.get("organic_results", [])[:num]:
        out.append({
            "title": r.get("title", ""),
            "url": r.get("link", ""),
            "snippet": r.get("snippet", ""),
            "source": r.get("source") or urllib.parse.urlparse(r.get("link", "")).hostname or "",
            "date": r.get("date", ""),
        })
    return out


def serpapi_search(query: str, num: int = 8, api_key: str | None = None,
                   http_get: Callable[[str], dict] = _default_get, use_cache: bool = True,
                   attempts: int = 3, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Return {"query", "retrieved_at", "from_cache", "results": [...]}."""
    api_key = api_key or os.environ.get("SERPAPI_API_KEY")
    if not api_key:
        raise RuntimeError("SERPAPI_API_KEY is not set")
    params = {"engine": "google", "q": query, "num": num, "hl": "en", "gl": "us", "api_key": api_key}
    url = f"{SERPAPI_URL}?{urllib.parse.urlencode(params)}"

    key = hashlib.sha256(f"{query}|{num}".encode()).hexdigest()[:16]
    cache_file = CACHE_DIR / f"{key}.json"
    if use_cache and cache_file.exists():
        cached = json.loads(cache_file.read_text())
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(cached["retrieved_at"])).total_seconds() / 3600
        if age_h < CACHE_TTL_HOURS:
            return {**cached, "from_cache": True}

    last_exc: Exception | None = None
    for i in range(attempts):
        try:
            payload = http_get(url)
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500:
                raise
            last_exc = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
        if i < attempts - 1:
            sleep(2.0 * (2 ** i))  # 2s, 4s backoff
    else:
        raise RuntimeError(f"SerpAPI failed after {attempts} attempts: {last_exc}")

    result = {"query": query, "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "results": parse_results(payload, num)}
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(result, indent=2))
    return {**result, "from_cache": False}
