import asyncio
import json
import time

import pytest
from aiohttp import web

from ai import web_search
from config import cfg
from updates import VERSION

UA = f"Clicky-Windows/{VERSION}"
SEARCH = {"search_id": "s", "session_id": "x", "results": [
    {"url": "https://docs.python.org/3/library/asyncio.html", "title": "asyncio",
     "excerpts": ["asyncio is a library", "to write concurrent code"]},
    {"url": "https://elsewhere.example/post", "title": "Other", "excerpts": ["off site"]},
    {"url": "javascript:alert(1)", "title": "Bad", "excerpts": ["x"]},
    {"url": "https://python.org/about", "title": "About", "excerpts": []},
]}


def _event(payload):
    return f"event: message\ndata: {json.dumps(payload)}\n\n".encode()


class Server:
    """Local MCP endpoint recording every request the real client sends."""

    def __init__(self, behaviour=None):
        self.requests = []
        self.behaviour = behaviour or {}
        self.stream_closed = asyncio.Event()

    async def handle(self, request):
        body = json.loads(await request.read() or b"null")
        method = body.get("method") if isinstance(body, dict) else None
        self.requests.append({"http": request.method, "rpc": method, "body": body,
                              "headers": dict(request.headers)})
        if request.method == "DELETE":
            return web.Response(status=200)
        custom = self.behaviour.get(method)
        if custom:
            return await custom(request, body)
        if method == "notifications/initialized":
            return web.Response(status=202)
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "t", "version": "1"}}
            return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": result},
                                     headers={"Mcp-Session-Id": "session-1"})
        if method == "tools/list":
            tools = [{"name": "web_search", "inputSchema": {"type": "object"}}]
            return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": {"tools": tools}})
        return await self.sse_kept_open(request, body)

    async def sse_kept_open(self, request, body, result=None):
        result = result or {"content": [{"type": "text", "text": json.dumps(SEARCH)}], "structuredContent": SEARCH}
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(_event({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}))
        whole = _event({"jsonrpc": "2.0", "id": body["id"], "result": result})
        for part in (whole[:25], whole[25:80], whole[80:]):
            await response.write(part)
            await asyncio.sleep(0.02)
        for _ in range(600):
            if request.transport is None or request.transport.is_closing():
                self.stream_closed.set()
                break
            await asyncio.sleep(0.05)
        return response


def run(server, coroutine_factory):
    async def scenario():
        app = web.Application()
        app.router.add_route("*", "/mcp", server.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        web_search.PARALLEL_MCP_URL = f"http://127.0.0.1:{port}/mcp"
        try:
            return await coroutine_factory()
        finally:
            await runner.cleanup()
    return asyncio.run(scenario())


@pytest.fixture(autouse=True)
def parallel(monkeypatch):
    monkeypatch.setenv("CLICKY_SEARCH_PROVIDER", "parallel")
    monkeypatch.setattr(cfg, "tavily_api_key", None)
    monkeypatch.setattr(cfg, "keenable_api_key", None)
    monkeypatch.setattr(web_search, "PARALLEL_MCP_URL", web_search.PARALLEL_MCP_URL)
    monkeypatch.setattr(web_search, "_parallel_retry_at", 0.0)

    async def free(query, max_results):
        return "free path"
    monkeypatch.setattr(web_search, "_free_deep_search", free)


def _assert_identity(server):
    assert server.requests
    for row in server.requests:
        assert row["headers"].get("User-Agent") == UA
        assert "Authorization" not in row["headers"]


def test_search_returns_cited_excerpts_and_closes_session():
    server = Server()
    started = time.monotonic()
    out = run(server, lambda: web_search.search("site:docs.python.org how do I use asyncio timeouts"))
    assert time.monotonic() - started < 5
    assert out == "[1] asyncio — https://docs.python.org/3/library/asyncio.html\nasyncio is a library\nto write concurrent code"
    assert [(r["http"], r["rpc"]) for r in server.requests] == [
        ("POST", "initialize"), ("POST", "notifications/initialized"),
        ("POST", "tools/list"), ("POST", "tools/call"), ("DELETE", None)]
    assert server.stream_closed.is_set()
    call = server.requests[3]["body"]["params"]
    assert call == {"name": "web_search", "arguments": {
        "objective": "how do I use asyncio timeouts. Only use pages from docs.python.org.",
        "search_queries": ["site:docs.python.org use asyncio timeouts"]}}
    assert server.requests[-1]["headers"]["Mcp-Session-Id"] == "session-1"
    _assert_identity(server)


@pytest.mark.parametrize("behaviour", [
    lambda: {"tools/call": _plain(500)},
    lambda: {"tools/call": _rpc({"error": {"code": -32000, "message": "boom"}})},
    lambda: {"tools/call": _rpc({"result": {"isError": True, "content": [{"type": "text", "text": "no"}]}})},
    lambda: {"tools/call": _malformed},
])
def test_failures_fall_back_and_still_close_session(behaviour):
    server = Server(behaviour())
    assert run(server, lambda: web_search.search("tallest mountain in Africa")) == "free path"
    assert server.requests[-1]["http"] == "DELETE"
    _assert_identity(server)


def _plain(code, headers=None):
    async def handler(request, body):
        return web.Response(status=code, headers=headers or {})
    return handler


def _rpc(fields):
    async def handler(request, body):
        return web.json_response({"jsonrpc": "2.0", "id": body["id"], **fields})
    return handler


async def _malformed(request, body):
    return web.Response(text="data: {not json\n\n", content_type="text/event-stream")


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(status):
    server = Server({"initialize": _plain(status, {"Location": "https://other.example/mcp"})})
    assert run(server, lambda: web_search.search("tallest mountain in Africa")) == "free path"
    assert [r["rpc"] for r in server.requests] == ["initialize"]
    _assert_identity(server)


def test_rate_limit_honours_retry_after():
    server = Server({"tools/call": _plain(429, {"Retry-After": "120"})})

    async def twice():
        first = await web_search.search("tallest mountain in Africa")
        second = await web_search.search("longest river in Asia")
        return first, second
    assert run(server, twice) == ("free path", "free path")
    assert [r["rpc"] for r in server.requests].count("tools/call") == 1
    assert web_search._parallel_retry_at - time.monotonic() > 100
    _assert_identity(server)


def test_timeout_and_cancellation_close_the_session(monkeypatch):
    async def stall(request, body):
        for _ in range(600):
            if request.transport is None or request.transport.is_closing():
                break
            await asyncio.sleep(0.05)
        return web.Response(status=500)
    monkeypatch.setattr(web_search, "PARALLEL_TIMEOUT", 0.5)
    server = Server({"tools/call": stall})

    async def timed():
        started = time.monotonic()
        out = await web_search.search("tallest mountain in Africa")
        return out, time.monotonic() - started
    out, elapsed = run(server, timed)
    assert out == "free path" and elapsed < 2
    assert server.requests[-1]["http"] == "DELETE"

    cancelled = Server({"tools/call": stall})

    async def cancel():
        task = asyncio.create_task(web_search.search("tallest mountain in Africa"))
        while not any(r["rpc"] == "tools/call" for r in cancelled.requests):
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(cancelled, cancel)
    assert cancelled.requests[-1]["http"] == "DELETE"
    _assert_identity(server)
    _assert_identity(cancelled)


def test_unreachable_proxy_falls_back(monkeypatch):
    for name in ("ALL_PROXY", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    server = Server()
    assert run(server, lambda: web_search.search("tallest mountain in Africa")) == "free path"
    assert server.requests == []


@pytest.mark.parametrize("query", ["", "   ", "???", "!!! ..."])
def test_blank_and_punctuation_never_contact_parallel(query):
    server = Server()
    assert run(server, lambda: web_search.search(query)) == ""
    assert server.requests == []


@pytest.mark.parametrize("env,tavily,keenable,expected", [
    ("", None, None, "duckduckgo"),
    ("", "t", None, "tavily"),
    ("", None, "k", "keenable"),
    ("tavily", None, None, "duckduckgo"),
    ("parallel", "t", "k", "parallel"),
    (" Parallel ", None, None, "parallel"),
])
def test_parallel_is_only_used_when_chosen(monkeypatch, env, tavily, keenable, expected):
    monkeypatch.setenv("CLICKY_SEARCH_PROVIDER", env)
    monkeypatch.setattr(cfg, "tavily_api_key", tavily)
    monkeypatch.setattr(cfg, "keenable_api_key", keenable)
    assert cfg.search_provider() == expected


def test_default_search_never_contacts_parallel(monkeypatch):
    monkeypatch.delenv("CLICKY_SEARCH_PROVIDER")
    server = Server()
    assert run(server, lambda: web_search.search("tallest mountain in Africa")) == "free path"
    assert server.requests == []


@pytest.mark.parametrize("query,objective,queries,domain", [
    ("python", "Find general information about python.", ["python overview explained"], None),
    ("rust lifetimes", "Find general information about rust lifetimes.", ["rust lifetimes overview"], None),
    ("site:python.org", "Find pages on python.org.", ["site:python.org python overview"], "python.org"),
    ("site:docs.python.org/3/library", "Find pages on docs.python.org.", ["site:docs.python.org docs overview"], "docs.python.org"),
    ("What is the tallest mountain in Africa?", "What is the tallest mountain in Africa?", ["tallest mountain Africa"], None),
])
def test_queries_stay_neutral(query, objective, queries, domain):
    assert web_search._parallel_request(query) == (objective, queries, domain)


def test_long_restricted_query_is_split_into_focused_queries():
    objective, queries, domain = web_search._parallel_request(
        "site:docs.python.org how do I use asyncio timeout with context managers "
        "in python 3.11 and cancel tasks safely")
    assert domain == "docs.python.org"
    assert objective.endswith("cancel tasks safely. Only use pages from docs.python.org.")
    assert 1 <= len(queries) <= 3 and len(set(queries)) == len(queries)
    for text in queries:
        assert text.startswith("site:docs.python.org ") and 3 <= len(text.split()) <= 6
    assert not any(word in " ".join(queries).lower() for word in ("news", "latest", "2026"))


def test_user_connectors_keep_their_token_and_builtin_reads_none(monkeypatch):
    import connectors
    reads = []

    def creds():
        reads.append(1)
        return {"connector_abc": "secret"}
    monkeypatch.setattr(connectors, "credentials", creds)
    user = connectors.MCPConnection({"id": "abc", "url": "https://x.example/mcp"})
    assert user._headers()["Authorization"] == "Bearer secret"
    assert "User-Agent" not in user._headers()
    reads.clear()
    builtin = connectors.MCPConnection({"url": "https://x.example/mcp"}, headers={"User-Agent": UA})
    headers = builtin._headers()
    assert reads == [] and "Authorization" not in headers and headers["User-Agent"] == UA
