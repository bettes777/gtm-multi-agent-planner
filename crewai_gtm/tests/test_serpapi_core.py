import urllib.error

import pytest

from gtm_planner.tools import serpapi_core

PAYLOAD = {"organic_results": [
    {"title": "Procore Pricing", "link": "https://www.procore.com/pricing", "snippet": "Pricing based on volume", "source": "Procore"},
    {"title": "AGC survey", "link": "https://www.agc.org/survey", "snippet": "Survey"},
]}


@pytest.fixture(autouse=True)
def cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(serpapi_core, "CACHE_DIR", tmp_path)


def test_parse_and_cache():
    calls = []

    def fake_get(url):
        calls.append(url)
        assert "engine=google" in url and "api_key=k" in url
        return PAYLOAD

    r1 = serpapi_core.serpapi_search("procore pricing", api_key="k", http_get=fake_get)
    r2 = serpapi_core.serpapi_search("procore pricing", api_key="k", http_get=fake_get)
    assert [x["url"] for x in r1["results"]] == ["https://www.procore.com/pricing", "https://www.agc.org/survey"]
    assert r1["results"][1]["source"] == "www.agc.org"
    assert r1["from_cache"] is False and r2["from_cache"] is True and len(calls) == 1


def test_rate_limit_backoff_then_success():
    n, sleeps = [], []

    def flaky(url):
        n.append(1)
        if len(n) == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return PAYLOAD

    r = serpapi_core.serpapi_search("q", api_key="k", http_get=flaky, use_cache=False, sleep=sleeps.append)
    assert len(r["results"]) == 2 and sleeps == [2.0]


def test_api_error_and_missing_key(monkeypatch):
    with pytest.raises(RuntimeError, match="Invalid API key"):
        serpapi_core.serpapi_search("q", api_key="bad", http_get=lambda u: {"error": "Invalid API key"}, use_cache=False)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SERPAPI_API_KEY"):
        serpapi_core.serpapi_search("q")
