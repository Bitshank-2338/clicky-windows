import asyncio
import json

import httpx
import pytest

from config import cfg
from ai import web_search


def _patch_client(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(web_search.httpx, "AsyncClient", factory)


def test_provider_order(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", None)
    monkeypatch.setattr(cfg, "firecrawl_api_key", None)
    assert cfg.search_provider() == "duckduckgo"
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    assert cfg.search_provider() == "keenable"
    monkeypatch.setattr(cfg, "tavily_api_key", "t")
    assert cfg.search_provider() == "tavily"


def test_keenable_search_fetches_pages_and_falls_back_to_snippet(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    seen = {}
    page_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.keenable.ai":
            seen["key"] = request.headers.get("X-API-Key")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"results": [
                {"title": "One", "url": "https://one.example/", "snippet": "snippet one"},
                {"title": "Two", "url": "https://two.example/", "snippet": "snippet two"},
                {"title": "No url"},
            ]})
        page_requests.append(request)
        if request.url.host == "one.example":
            return httpx.Response(302, headers={"Location": "https://cdn.example/page"})
        if request.url.host == "cdn.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><body><main>page one text</main></body></html>")
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    out = asyncio.run(web_search.search("what is clicky", max_results=3))
    assert seen == {"key": "k", "body": {"query": "what is clicky", "max_results": 3}}
    assert "[1] One — https://one.example/\npage one text" in out
    assert "[2] Two — https://two.example/\nsnippet two" in out
    assert "No url" not in out
    assert {r.url.host for r in page_requests} == {"one.example", "two.example", "cdn.example"}
    assert all("X-API-Key" not in r.headers for r in page_requests)


@pytest.mark.parametrize("status", [401, 301, 302, 303, 307, 308])
def test_keenable_error_falls_back_without_following_api_redirects(monkeypatch, status):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", "bad")

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if len(requests) > 1:
            return httpx.Response(403)
        return httpx.Response(status, headers={"Location": "https://other.example/"})

    async def free(query, max_results):
        return "free path"

    _patch_client(monkeypatch, handler)
    monkeypatch.setattr(web_search, "_free_deep_search", free)
    assert asyncio.run(web_search.search("q")) == "free path"
    assert requests == [web_search.KEENABLE_SEARCH_URL]
