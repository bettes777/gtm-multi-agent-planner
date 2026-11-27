"""Plain-Python implementations of the research MCP tools.

Kept free of any MCP imports so the logic can be unit-tested directly and
reused by the CrewAI project. Only the Python standard library is used.

Tools
-----
fetch_page        Fetch a URL, extract readable text, save a timestamped snapshot
                  (cache + snapshot mitigate "source volatility").
check_url         Check that a link resolves (KPI: 0% broken links).
classify_source   Rate a URL's source tier (KPI: >=80% top-tier/primary).
register_evidence Store a fact with a server-assigned evidence ID (E1, E2...)
                  so every claim downstream can cite an ID (mitigates hallucination).
list_evidence     Return the evidence ledger for a run.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

DATA_DIR = Path(os.environ.get("RESEARCH_MCP_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
CACHE_TTL_HOURS = float(os.environ.get("RESEARCH_MCP_CACHE_TTL_HOURS", "24"))
USER_AGENT = "Mozilla/5.0 (compatible; GTM-Research-MCP/1.0; research bot)"
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- retries --
def with_backoff(fn: Callable[[], Any], attempts: int = 3, base_delay: float = 1.0,
                 retry_on: tuple = (urllib.error.URLError, TimeoutError, ConnectionError),
                 sleep: Callable[[float], None] = time.sleep) -> Any:
    """Run fn, retrying with exponential backoff (1s, 2s, 4s...).

    HTTP 429 and 5xx errors are retried; other HTTP errors (404 etc.) are not.
    """
    last_exc: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except urllib.error.HTTPError as exc:  # subclass of URLError
            if exc.code != 429 and exc.code < 500:
                raise
            last_exc = exc
        except retry_on as exc:
            last_exc = exc
        if i < attempts - 1:
            sleep(base_delay * (2 ** i))
    assert last_exc is not None
    raise last_exc


# ------------------------------------------------------------ html -> text --
class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form"}

    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self._in_title = False
        self._skip_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip_depth += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip_depth:
            text = data.strip()
            if text:
                self.parts.append(text)


def html_to_text(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(html)
    text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
    return parser.title.strip(), text


# ---------------------------------------------------------------- fetching --
def _http_get(url: str, timeout: float = 15.0) -> tuple[int, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (http/https only, checked)
        charset = resp.headers.get_content_charset() or "utf-8"
        body = resp.read(2_000_000).decode(charset, errors="replace")
        return resp.status, resp.geturl(), body


def _validate_url(url: str) -> None:
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError(f"Only http/https URLs are allowed, got: {url!r}")


def fetch_page(url: str, max_chars: int = 6000, use_cache: bool = True,
               http_get: Callable[[str], tuple[int, str, str]] = _http_get) -> dict:
    """Fetch a page, return extracted text, and store a timestamped snapshot."""
    _validate_url(url)
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    snap_dir = DATA_DIR / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / f"{key}.json"

    if use_cache and snap_path.exists():
        snap = json.loads(snap_path.read_text())
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(snap["fetched_at"])).total_seconds() / 3600
        if age_h < CACHE_TTL_HOURS:
            return {**_public(snap, max_chars), "from_cache": True}

    status, final_url, body = with_backoff(lambda: http_get(url))
    title, text = html_to_text(body)
    snap = {
        "snapshot_id": key,
        "url": url,
        "final_url": final_url,
        "status": status,
        "title": title,
        "text": text,
        "fetched_at": _now(),
        "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }
    snap_path.write_text(json.dumps(snap, indent=2))
    return {**_public(snap, max_chars), "from_cache": False}


def _public(snap: dict, max_chars: int) -> dict:
    return {k: (v[:max_chars] if k == "text" else v) for k, v in snap.items()}


def _http_head(url: str, timeout: float = 10.0) -> tuple[int, str]:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.status, resp.geturl()


def check_url(url: str, http_head: Callable[[str], tuple[int, str]] = _http_head,
              http_get: Callable[[str], tuple[int, str, str]] = _http_get) -> dict:
    """Return {ok, status, final_url}. Falls back to GET when HEAD is refused."""
    _validate_url(url)
    try:
        status, final = with_backoff(lambda: http_head(url), attempts=2)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 405, 501):  # many sites block HEAD
            try:
                status, final, _ = with_backoff(lambda: http_get(url), attempts=2)
            except urllib.error.HTTPError as exc2:
                return {"url": url, "ok": False, "status": exc2.code, "final_url": url, "checked_at": _now()}
            except Exception as exc2:  # noqa: BLE001
                return {"url": url, "ok": False, "status": None, "error": str(exc2), "final_url": url, "checked_at": _now()}
        else:
            return {"url": url, "ok": False, "status": exc.code, "final_url": url, "checked_at": _now()}
    except Exception as exc:  # noqa: BLE001
        return {"url": url, "ok": False, "status": None, "error": str(exc), "final_url": url, "checked_at": _now()}
    return {"url": url, "ok": 200 <= status < 400, "status": status, "final_url": final, "checked_at": _now()}


# ----------------------------------------------------------- source tiers --
# Edit source_tiers.json to tune for a different market. Domains are matched
# on the registered domain and any subdomain (e.g. "construction.autodesk.com").
_TIERS_FILE = Path(__file__).with_name("source_tiers.json")


def _load_tiers() -> dict[str, list[str]]:
    return json.loads(_TIERS_FILE.read_text())


def classify_source(url: str) -> dict:
    """Return the source tier for a URL: primary, top_tier, secondary or low."""
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    tiers = _load_tiers()
    for tier in ("primary", "top_tier", "low"):
        for domain in tiers.get(tier, []):
            if host == domain or host.endswith("." + domain):
                return {"url": url, "domain": host, "tier": tier, "counts_as_quality": tier in ("primary", "top_tier")}
    if host.endswith((".gov", ".edu", ".int", ".mil")):
        return {"url": url, "domain": host, "tier": "primary", "counts_as_quality": True}
    return {"url": url, "domain": host, "tier": "secondary", "counts_as_quality": False}


# --------------------------------------------------------- evidence store --
def _ledger_path(run_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", run_id)[:80] or "default"
    d = DATA_DIR / "evidence"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{safe}.json"


def register_evidence(run_id: str, question_id: str, claim: str, url: str,
                      source_title: str = "", snippet: str = "") -> dict:
    """Add a fact to the run's evidence ledger and return it with its ID."""
    _validate_url(url)
    if not claim.strip():
        raise ValueError("claim must not be empty")
    with _lock:
        path = _ledger_path(run_id)
        ledger = json.loads(path.read_text()) if path.exists() else []
        # De-duplicate identical claim+url pairs so reruns don't inflate counts
        for item in ledger:
            if item["claim"] == claim and item["url"] == url:
                return {**item, "duplicate": True}
        item = {
            "evidence_id": f"E{len(ledger) + 1}",
            "question_id": question_id,
            "claim": claim,
            "url": url,
            "source_title": source_title,
            "snippet": snippet[:500],
            "source_tier": classify_source(url)["tier"],
            "accessed_at": _now(),
        }
        ledger.append(item)
        path.write_text(json.dumps(ledger, indent=2))
        return item


def list_evidence(run_id: str) -> list[dict]:
    path = _ledger_path(run_id)
    return json.loads(path.read_text()) if path.exists() else []


# ------------------------------------------------------------ web search --
# SerpAPI is called here (not by the LLM agent) so search results reach the
# agent as one compact list. This keeps LLM token use low on rate-limited gateways.
SERPAPI_URL = "https://serpapi.com/search.json"


def _serpapi_get(url: str, timeout: float = 20.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - fixed https host
        return json.loads(resp.read().decode())


def web_search(query: str, num: int = 5, api_key: str | None = None,
               http_get: Callable[[str], dict] | None = None, use_cache: bool = True) -> dict:
    """Google search via SerpAPI. Returns compact results (title, url, snippet, tier), cached 24h."""
    api_key = api_key or os.environ.get("SERPAPI_API_KEY")
    if not api_key:
        raise RuntimeError("SERPAPI_API_KEY is not set on the MCP server")
    num = max(1, min(int(num), 10))
    key = hashlib.sha256(f"{query}|{num}".encode()).hexdigest()[:16]
    cache_dir = DATA_DIR / "search_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{key}.json"
    if use_cache and path.exists():
        cached = json.loads(path.read_text())
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(cached["retrieved_at"])).total_seconds() / 3600
        if age_h < CACHE_TTL_HOURS:
            return {**cached, "from_cache": True}
    params = urllib.parse.urlencode({"engine": "google", "q": query, "num": num, "hl": "en", "gl": "us", "api_key": api_key})
    getter = http_get or _serpapi_get
    payload = with_backoff(lambda: getter(f"{SERPAPI_URL}?{params}"))
    if "error" in payload:
        raise RuntimeError(f"SerpAPI error: {payload['error']}")
    results = []
    for r in payload.get("organic_results", [])[:num]:
        link = r.get("link", "")
        if not link.startswith(("http://", "https://")):
            continue
        results.append({"title": r.get("title", "")[:150], "url": link,
                        "snippet": (r.get("snippet") or "")[:300], "tier": classify_source(link)["tier"]})
    out = {"query": query, "retrieved_at": _now(), "results": results}
    path.write_text(json.dumps(out, indent=1))
    return {**out, "from_cache": False}


def search_batch(queries: list[dict], num: int = 5) -> dict:
    """Run one search per {id, query}. Errors are reported per query instead of failing the batch."""
    out = []
    for q in queries:
        try:
            res = web_search(q["query"], num=num)
            out.append({"id": q.get("id", ""), "query": q["query"], "results": res["results"], "from_cache": res["from_cache"]})
        except Exception as exc:  # noqa: BLE001
            out.append({"id": q.get("id", ""), "query": q.get("query", ""), "results": [], "error": str(exc)})
    return {"count": len(out), "searches": out}
