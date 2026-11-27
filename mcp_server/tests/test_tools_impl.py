"""Unit tests for the research MCP tools, with mocked network calls."""
import urllib.error

import pytest

from research_mcp import tools_impl as impl

HTML = """<html><head><title>AGC Survey</title><style>x{}</style></head>
<body><nav>menu</nav><h1>Construction outlook</h1><script>var a=1;</script>
<p>Contractors report  labour shortages.</p></body></html>"""


@pytest.fixture(autouse=True)
def tmp_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(impl, "DATA_DIR", tmp_path)


def test_html_to_text_strips_scripts_and_nav():
    title, text = impl.html_to_text(HTML)
    assert title == "AGC Survey"
    assert "Contractors report labour shortages." in text
    assert "var a" not in text and "menu" not in text


def test_fetch_page_saves_snapshot_and_uses_cache():
    calls = []

    def fake_get(url):
        calls.append(url)
        return 200, url, HTML

    first = impl.fetch_page("https://www.agc.org/x", http_get=fake_get)
    second = impl.fetch_page("https://www.agc.org/x", http_get=fake_get)
    assert first["from_cache"] is False and second["from_cache"] is True
    assert len(calls) == 1
    assert first["fetched_at"] and first["content_sha256"]


def test_fetch_page_rejects_non_http():
    with pytest.raises(ValueError):
        impl.fetch_page("file:///etc/passwd")


def test_backoff_retries_429_then_succeeds():
    attempts, sleeps = [], []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise urllib.error.HTTPError("u", 429, "rate limited", {}, None)
        return "ok"

    assert impl.with_backoff(flaky, attempts=3, sleep=sleeps.append) == "ok"
    assert sleeps == [1.0, 2.0]  # exponential


def test_backoff_does_not_retry_404():
    attempts = []

    def missing():
        attempts.append(1)
        raise urllib.error.HTTPError("u", 404, "nf", {}, None)

    with pytest.raises(urllib.error.HTTPError):
        impl.with_backoff(missing, sleep=lambda s: None)
    assert len(attempts) == 1


def test_check_url_broken_and_head_fallback():
    def head_404(url):
        raise urllib.error.HTTPError(url, 404, "nf", {}, None)

    assert impl.check_url("https://x.com/a", http_head=head_404)["ok"] is False

    def head_405(url):
        raise urllib.error.HTTPError(url, 405, "no head", {}, None)

    res = impl.check_url("https://x.com/b", http_head=head_405, http_get=lambda u: (200, u, ""))
    assert res["ok"] is True and res["status"] == 200


@pytest.mark.parametrize("url,tier", [
    ("https://www.procore.com/pricing", "primary"),
    ("https://construction.autodesk.com/", "primary"),
    ("https://www.census.gov/construction", "primary"),
    ("https://www.agc.org/research", "top_tier"),
    ("https://www.reddit.com/r/Construction", "low"),
    ("https://someblog.example.com/post", "secondary"),
])
def test_classify_source(url, tier):
    assert impl.classify_source(url)["tier"] == tier


def test_register_evidence_assigns_ids_and_dedupes():
    a = impl.register_evidence("run1", "Q1", "Claim A", "https://www.agc.org/a")
    b = impl.register_evidence("run1", "Q2", "Claim B", "https://www.enr.com/b")
    dup = impl.register_evidence("run1", "Q1", "Claim A", "https://www.agc.org/a")
    assert (a["evidence_id"], b["evidence_id"]) == ("E1", "E2")
    assert dup["duplicate"] is True
    assert len(impl.list_evidence("run1")) == 2
    assert b["source_tier"] == "top_tier"


SERP = {"organic_results": [
    {"title": "Procore Pricing", "link": "https://www.procore.com/pricing", "snippet": "Pricing based on annual construction volume. " * 20},
    {"title": "Forum thread", "link": "https://www.reddit.com/r/Construction/x", "snippet": "opinions"},
    {"title": "No link"},
]}


def test_web_search_compacts_tiers_and_caches(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        assert "api_key=k" in url and "engine=google" in url
        return SERP

    r1 = impl.web_search("procore pricing", num=5, api_key="k", http_get=fake)
    r2 = impl.web_search("procore pricing", num=5, api_key="k", http_get=fake)
    assert [x["tier"] for x in r1["results"]] == ["primary", "low"]  # result without link dropped
    assert len(r1["results"][0]["snippet"]) <= 300
    assert r2["from_cache"] is True and len(calls) == 1


def test_search_batch_reports_errors_per_query(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "k")
    monkeypatch.setattr(impl, "_serpapi_get", lambda url: {"error": "Invalid API key"} if "bad" in url else SERP)
    out = impl.search_batch([{"id": "Q1", "query": "good query"}, {"id": "Q2", "query": "bad query"}], num=3)
    assert out["count"] == 2
    assert len(out["searches"][0]["results"]) == 2
    assert out["searches"][1]["results"] == [] and "Invalid API key" in out["searches"][1]["error"]
