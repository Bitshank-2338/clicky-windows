import asyncio
import sys
import types
from types import SimpleNamespace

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


def _fake_web_router(monkeypatch, results=None, error=None):
    """Install a stand-in `web_router` module and record how it is called."""
    calls = {}

    class FakeRouter:
        def __init__(self, *args, **kwargs):
            calls["init"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def search(self, query, **kwargs):
            calls["search"] = (query, kwargs)
            if error:
                raise error
            return SimpleNamespace(results=results or [])

    module = types.ModuleType("web_router")
    module.WebRouter = FakeRouter
    monkeypatch.setitem(sys.modules, "web_router", module)
    return calls


def _hit(title, url, description):
    return SimpleNamespace(title=title, url=url, description=description)


def test_provider_choice(monkeypatch):
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", None)
    monkeypatch.setattr(cfg, "search_provider_choice", "")
    assert cfg.search_provider() == "duckduckgo"
    monkeypatch.setattr(cfg, "search_provider_choice", "webrouter")
    assert cfg.search_provider() == "webrouter"
    # The explicit choice wins over configured keys.
    monkeypatch.setattr(cfg, "keenable_api_key", "k")
    monkeypatch.setattr(cfg, "tavily_api_key", "t")
    assert cfg.search_provider() == "webrouter"
    # Unknown values keep the existing order.
    monkeypatch.setattr(cfg, "search_provider_choice", "something-else")
    assert cfg.search_provider() == "tavily"


def test_webrouter_search_fetches_pages_and_falls_back_to_snippet(monkeypatch):
    monkeypatch.setattr(cfg, "search_provider_choice", "webrouter")
    calls = _fake_web_router(monkeypatch, results=[
        _hit("One", "https://one.example/", "snippet one"),
        _hit("Two", "https://two.example/", "snippet two"),
        _hit("No url", "", "ignored"),
    ])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "one.example":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><body><main>page one text</main></body></html>")
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    out = asyncio.run(web_search.search("what is clicky", max_results=3))

    assert calls["init"] == {"use_environment": False}
    query, kwargs = calls["search"]
    assert query == "what is clicky"
    assert kwargs["max_results"] == 3
    assert kwargs["data_apis"] is False
    assert "[1] One — https://one.example/\npage one text" in out
    assert "[2] Two — https://two.example/\nsnippet two" in out
    assert "No url" not in out


def test_webrouter_cites_only_http_links(monkeypatch):
    monkeypatch.setattr(cfg, "search_provider_choice", "webrouter")
    _fake_web_router(monkeypatch, results=[
        _hit("Not http", "ftp://one.example/file", "ftp snippet"),
        _hit("Script", "javascript:alert(1)", "script snippet"),
        _hit("Web", "https://two.example/", "web snippet"),
    ])
    _patch_client(monkeypatch, lambda request: httpx.Response(404))
    out = asyncio.run(web_search.search("q", max_results=3))

    # Non-http(s) links are dropped, even though their snippet could stand in for the page.
    assert "ftp" not in out and "Script" not in out
    assert "[1] Web — https://two.example/\nweb snippet" in out


@pytest.mark.parametrize("results, error", [
    ([], None),                                  # empty result
    (None, RuntimeError("all providers failed")),  # provider failure
])
def test_webrouter_empty_or_failure_falls_back_to_free_path(monkeypatch, results, error):
    monkeypatch.setattr(cfg, "search_provider_choice", "webrouter")
    _fake_web_router(monkeypatch, results=results, error=error)

    async def free(query, max_results):
        return "free path"

    monkeypatch.setattr(web_search, "_free_deep_search", free)
    assert asyncio.run(web_search.search("q")) == "free path"


def test_webrouter_missing_falls_back_to_free_path(monkeypatch):
    monkeypatch.setattr(cfg, "search_provider_choice", "webrouter")
    monkeypatch.setitem(sys.modules, "web_router", None)  # import raises ImportError

    async def free(query, max_results):
        return "free path"

    monkeypatch.setattr(web_search, "_free_deep_search", free)
    assert asyncio.run(web_search.search("q")) == "free path"


def test_webrouter_ignores_provider_keys_in_environment(monkeypatch):
    """Keys in the environment must never reach a search provider.

    Uses the real library with every outgoing request captured, so nothing
    leaves the machine. Fails if use_environment=False is removed.
    """
    pytest.importorskip("web_router")
    fake = "clicky-test-fake-key-0000"
    for var in ("TAVILY_API_KEY", "EXA_API_KEY", "YDC_API_KEY", "YOU_API_KEY",
                "PARALLEL_API_KEY", "KEENABLE_API_KEY", "NIMBLE_API_KEY",
                "BRAVE_API_KEY", "SERPER_API_KEY", "SERPAPI_API_KEY"):
        monkeypatch.setenv(var, fake)

    sent = []

    def capture(self, request):
        sent.append(str(request.url) + str(request.headers) + request.read().decode("utf-8", "replace"))
        return httpx.Response(500, request=request)

    async def capture_async(self, request):
        return capture(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", capture)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture_async)

    try:
        web_search._webrouter_hits("clicky key isolation", 3)
    except Exception:
        pass  # every provider gets a 500; only what was sent matters

    assert sent, "expected the router to try at least one provider"
    assert not [s for s in sent if fake in s]
