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


def _only_firecrawl(monkeypatch, key="fc-test"):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", None)
    monkeypatch.setattr(cfg, "firecrawl_api_key", key)


def test_firecrawl_is_used_only_when_no_other_search_key_is_set(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", None)
    monkeypatch.setattr(cfg, "firecrawl_api_key", None)
    assert cfg.search_provider() == "duckduckgo"
    monkeypatch.setattr(cfg, "firecrawl_api_key", "fc")
    assert cfg.search_provider() == "firecrawl"
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    assert cfg.search_provider() == "keenable"
    monkeypatch.setattr(cfg, "tavily_api_key", "t")
    assert cfg.search_provider() == "tavily"


def test_firecrawl_search_uses_markdown_then_description(monkeypatch):
    _only_firecrawl(monkeypatch)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"success": True, "data": {"web": [
            {"title": "One", "url": "https://one.example/", "description": "desc one",
             "markdown": "# Page one"},
            {"title": "Two", "url": "https://two.example/", "description": "desc two"},
            {"title": "No url", "description": "x"},
            {"title": "Empty", "url": "https://empty.example/"},
        ]}})

    _patch_client(monkeypatch, handler)
    out = asyncio.run(web_search.search("what is clicky", max_results=3))
    assert seen["url"] == web_search.FIRECRAWL_SEARCH_URL
    assert seen["auth"] == "Bearer fc-test"
    assert seen["body"] == {
        "query": "what is clicky",
        "limit": 3,
        "sources": ["web"],
        "scrapeOptions": {"formats": [{"type": "markdown"}]},
    }
    assert "[1] One — https://one.example/\n# Page one" in out
    assert "[2] Two — https://two.example/\ndesc two" in out
    assert "No url" not in out and "Empty" not in out


@pytest.mark.parametrize("status", [401, 402, 429, 500, 302])
def test_firecrawl_error_falls_back_to_free_path(monkeypatch, status):
    _only_firecrawl(monkeypatch, "bad")
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(status, headers={"Location": "https://other.example/"})

    async def free(query, max_results):
        return "free path"

    _patch_client(monkeypatch, handler)
    monkeypatch.setattr(web_search, "_free_deep_search", free)
    assert asyncio.run(web_search.search("q")) == "free path"
    assert requests == [web_search.FIRECRAWL_SEARCH_URL]


def test_firecrawl_empty_results_fall_back_to_free_path(monkeypatch):
    _only_firecrawl(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": {"web": []}})

    async def free(query, max_results):
        return "free path"

    _patch_client(monkeypatch, handler)
    monkeypatch.setattr(web_search, "_free_deep_search", free)
    assert asyncio.run(web_search.search("q")) == "free path"
