import asyncio
import json

import httpx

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
    assert cfg.search_provider() == "duckduckgo"
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    assert cfg.search_provider() == "keenable"
    monkeypatch.setattr(cfg, "tavily_api_key", "t")
    assert cfg.search_provider() == "tavily"


def test_keenable_search_fetches_pages_and_falls_back_to_snippet(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.keenable.ai":
            seen["key"] = request.headers.get("X-API-Key")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"results": [
                {"title": "One", "url": "https://one.example/", "snippet": "snippet one"},
                {"title": "Two", "url": "https://two.example/", "snippet": "snippet two"},
                {"title": "No url"},
            ]})
        if request.url.host == "one.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><body><main>page one text</main></body></html>")
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    out = asyncio.run(web_search.search("what is clicky", max_results=3))
    assert seen == {"key": "k", "body": {"query": "what is clicky", "max_results": 3}}
    assert "[1] One — https://one.example/\npage one text" in out
    assert "[2] Two — https://two.example/\nsnippet two" in out
    assert "No url" not in out


def test_keenable_error_falls_back_to_free_path(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", "bad")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "bad key"})

    async def free(query, max_results):
        return "free path"

    _patch_client(monkeypatch, handler)
    monkeypatch.setattr(web_search, "_free_deep_search", free)
    assert asyncio.run(web_search.search("q")) == "free path"
