import asyncio

import httpx
import pytest

from config import cfg
from ai import web_search

GOTO = "https://www.google.com/goto?url=abc"


@pytest.fixture(autouse=True)
def only_searchapi_key(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", None)
    monkeypatch.setattr(cfg, "searchapi_api_key", "k")


def _run(monkeypatch, handler, query="q"):
    """Run search() with every HTTP request answered by handler."""
    requests = []
    real = httpx.AsyncClient

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(record)
        return real(*args, **kwargs)

    async def free(query, max_results):
        return "free path"

    monkeypatch.setattr(web_search.httpx, "AsyncClient", factory)
    monkeypatch.setattr(web_search, "_free_deep_search", free)
    return asyncio.run(web_search.search(query)), requests


def _answer(rows, status="Success", **extra):
    return httpx.Response(200, json={
        "search_metadata": {"status": status}, "organic_results": rows, **extra,
    })


def test_provider_order(monkeypatch):
    assert cfg.search_provider() == "searchapi"
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    assert cfg.search_provider() == "keenable"
    monkeypatch.setattr(cfg, "tavily_api_key", "t")
    assert cfg.search_provider() == "tavily"
    for name in ("tavily", "keenable", "searchapi"):
        monkeypatch.setattr(cfg, f"{name}_api_key", None)
    assert cfg.search_provider() == "duckduckgo"


def test_fetches_pages_and_falls_back_to_snippet(monkeypatch):
    def handler(request):
        if request.url.host == "www.searchapi.io":
            return _answer([
                {"title": "No link", "snippet": "dropped"},
                {"title": "Empty", "link": "https://empty.example/"},
                {"title": "One", "link": "https://one.example/", "snippet": "snippet one",
                 "domain": "one.example"},
                {"title": "Two", "link": "https://two.example/", "snippet": "snippet two"},
                {"title": "Over the limit", "link": "https://four.example/", "snippet": "x"},
            ])
        if request.url.host == "one.example":
            return httpx.Response(302, headers={"Location": "https://cdn.example/page"})
        if request.url.host == "cdn.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><body><main>page one text</main></body></html>")
        return httpx.Response(404)

    out, requests = _run(monkeypatch, handler, "what is clicky")
    api, *pages = requests
    assert str(api.url.copy_with(query=None)) == web_search.SEARCHAPI_SEARCH_URL
    assert dict(api.url.params) == {
        "engine": "google", "q": "what is clicky", "gl": "us", "hl": "en",
    }
    assert api.headers["Authorization"] == "Bearer k"
    assert out == (
        "[1] One — https://one.example/\npage one text\n\n"
        "[2] Two — https://two.example/\nsnippet two"
    )
    assert {r.url.host for r in pages} == {
        "empty.example", "one.example", "two.example", "cdn.example",
    }
    assert all("Authorization" not in r.headers for r in pages)


@pytest.mark.parametrize("site, title", [
    ({"domain": "www.python.org", "source": "Python"}, "Docs (python.org)"),
    ({"source": "Medium"}, "Docs (Medium)"),
    ({}, "Docs"),
])
def test_google_redirect_shows_site_and_is_not_fetched(monkeypatch, site, title):
    row = {"title": "Docs", "link": GOTO, "snippet": "about python", **site}
    out, requests = _run(monkeypatch, lambda request: _answer([row]))
    assert out == f"[1] {title} — {GOTO}\nabout python"
    assert len(requests) == 1


ROW = {"title": "One", "link": GOTO, "snippet": "s"}
OK = {"search_metadata": {"status": "Success"}, "organic_results": [ROW]}


@pytest.mark.parametrize("status", [401, 429, 500, 301, 302, 307])
def test_http_error_falls_back_without_following_api_redirects(monkeypatch, status):
    out, requests = _run(monkeypatch, lambda request: httpx.Response(
        status, headers={"Location": "https://other.example/"}, json=OK))
    assert out == "free path"
    assert len(requests) == 1


@pytest.mark.parametrize("answer", [
    _answer([ROW], status="Processing"),
    _answer([ROW], error="Something went wrong"),
    _answer([], error="Google didn't return any results."),
    _answer([]),
    _answer(None),
    httpx.Response(200, json={"organic_results": [ROW]}),
    httpx.Response(200, text="not json"),
])
def test_unusable_answer_falls_back_to_free_path(monkeypatch, answer):
    out, requests = _run(monkeypatch, lambda request: answer)
    assert out == "free path"
    assert len(requests) == 1
