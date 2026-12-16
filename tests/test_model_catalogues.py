import asyncio
import json
from datetime import date

import httpx
import openai
import pytest

from ai import claude_provider, github_copilot_provider, lmstudio_provider, model_registry, ollama_bootstrap, openai_provider
from ai.ollama_provider import OllamaProvider
from config import cfg


def test_openai_catalogue_filters_retired_and_non_chat_ids_without_inference(monkeypatch):
    check = model_registry._shutdown_date_has_passed
    monkeypatch.setattr(model_registry, "_shutdown_date_has_passed", lambda value: check(value, date(2026, 11, 13)))
    requests = []

    async def handler(request):
        requests.append(request)
        assert request.method == "GET"
        return httpx.Response(200, json={"data": [
            {"id": "gpt-6.1-sol"},
            {"id": "gpt-4o"},
            {"id": "gpt-5", "shutdown_date": "2026-11-01T00:00:00Z"},
            {"id": "gpt-5-mini", "shutdown_date": "2026-12-11T00:00:00Z"},
            {"id": "o3", "shutdown_date": "2026-12-11T00:00:00Z"},
            {"id": "gpt-5-2025-08-07", "shutdown_date": "2026-12-11T00:00:00Z"},
            {"id": "o3-mini"},
            {"id": "gpt-4-turbo"},
            {"id": "gpt-4.1-nano"},
            {"id": "gpt-4.5-preview"},
            {"id": "chatgpt-4o-latest"},
            {"id": "gpt-5.4-cyber"},
            {"id": "gpt-image-2"},
        ]})

    monkeypatch.setattr(cfg, "openai_api_key", "test-key")
    monkeypatch.setattr(cfg, "openai_base_url", "")
    client_type = httpx.AsyncClient
    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: client_type(transport=httpx.MockTransport(handler)))

    models = asyncio.run(model_registry._fetch_openai())

    assert {m["id"] for m in models} == {
        "gpt-6.1-sol", "gpt-4o", "gpt-5-mini", "o3", "gpt-5-2025-08-07",
    }
    assert all(m["availability"] == "listed" for m in models)
    assert len(requests) == 1


def test_offline_model_fallbacks_are_marked_unverified(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(cfg, "openai_api_key", "")

    try:
        asyncio.run(model_registry.refresh("openai"))
    except RuntimeError as exc:
        assert "API key is missing" in str(exc)
    else:
        raise AssertionError("a missing key must not look like a successful catalogue refresh")
    models = model_registry.cached_models("openai")

    assert models
    assert all(m["availability"] == "unverified" for m in models)


def test_old_catalogue_schema_is_stale_after_filter_change(monkeypatch, tmp_path):
    cache = tmp_path / "models_openai.json"
    cache.write_text(json.dumps({"schema": 2, "fetched_at": 9999999999, "models": [{"id": "o3-mini"}]}))
    monkeypatch.setattr(model_registry, "_cache_path", lambda _provider: cache)

    assert model_registry._read_cache("openai") is None
    assert model_registry.cache_is_stale("openai")


def test_empty_live_catalogue_is_cached_without_resurrecting_fallbacks(monkeypatch, tmp_path):
    async def handler(request):
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(cfg, "openai_api_key", "test-key")
    monkeypatch.setattr(cfg, "openai_base_url", "")
    cache = tmp_path / "models_openai.json"
    monkeypatch.setattr(model_registry, "_cache_path", lambda _provider: cache)
    client_type = httpx.AsyncClient
    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: client_type(transport=httpx.MockTransport(handler)))

    assert asyncio.run(model_registry.refresh("openai")) == []
    assert model_registry._read_cache("openai")["models"] == []
    assert model_registry.cached_models("openai") == []


def test_custom_openai_base_skips_upstream_catalogue_and_keeps_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "openai_api_key", "test-key")
    monkeypatch.setattr(cfg, "openai_base_url", "http://custom.example/v1")
    cache = tmp_path / "models_openai.json"
    original = {"schema": model_registry.SCHEMA_VERSION, "fetched_at": 1,
                "models": [{"id": "previous-upstream-entry", "vision": True}]}
    cache.write_text(json.dumps(original))
    monkeypatch.setattr(model_registry, "_cache_path", lambda _provider: cache)
    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: (_ for _ in ()).throw(AssertionError("custom base must not call OpenAI")))

    assert asyncio.run(model_registry.refresh("openai")) == []
    assert json.loads(cache.read_text()) == original
    assert model_registry.cached_models("openai") == []


def test_startup_refresh_touches_only_selected_cloud_provider(monkeypatch, tmp_path):
    async def handler(request):
        return httpx.Response(200, json={"data": [{"id": "gpt-6-sol"}]})

    monkeypatch.setattr(cfg, "llm_provider", lambda: "openai")
    monkeypatch.setattr(cfg, "openai_api_key", "openai-test")
    monkeypatch.setattr(cfg, "anthropic_api_key", "claude-test")
    monkeypatch.setattr(cfg, "google_api_key", "gemini-test")
    monkeypatch.setattr(cfg, "openai_base_url", "")
    monkeypatch.setattr(model_registry, "cache_is_stale", lambda _provider: True)
    monkeypatch.setattr(model_registry, "_cache_path", lambda provider: tmp_path / f"{provider}.json")
    requests = []
    client_type = httpx.AsyncClient

    async def track(request):
        requests.append((request.method, str(request.url)))
        return await handler(request)

    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: client_type(transport=httpx.MockTransport(track)))

    assert asyncio.run(model_registry.refresh_all_stale()) == {"openai": 1}
    assert requests == [("GET", "https://api.openai.com/v1/models")]


def test_startup_refresh_does_not_contact_cloud_when_ollama_is_active(monkeypatch):
    monkeypatch.setattr(cfg, "llm_provider", lambda: "ollama")
    monkeypatch.setattr(cfg, "openai_api_key", "openai-test")
    monkeypatch.setattr(cfg, "anthropic_api_key", "claude-test")
    monkeypatch.setattr(cfg, "google_api_key", "gemini-test")
    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: (_ for _ in ()).throw(AssertionError("startup must not issue a cloud request")))

    assert asyncio.run(model_registry.refresh_all_stale()) == {}


def test_claude_filter_includes_retired_ids_but_keeps_future_retirement(monkeypatch):
    async def handler(request):
        return httpx.Response(200, json={"data": [
            {"id": "claude-3-5-sonnet-20241022"},
            {"id": "claude-3-5-sonnet-20240620"},
            {"id": "claude-sonnet-4-5-20250929"},
            {"id": "claude-sonnet-5-5"},
        ]})

    monkeypatch.setattr(cfg, "anthropic_api_key", "test-key")
    client_type = httpx.AsyncClient
    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: client_type(transport=httpx.MockTransport(handler)))

    models = asyncio.run(model_registry._fetch_claude())

    assert {m["id"] for m in models} == {"claude-sonnet-4-5-20250929", "claude-sonnet-5-5"}


def test_claude_default_uses_current_catalogue_id():
    assert claude_provider.DEFAULT_MODEL == "claude-sonnet-5-5"
    assert {m["id"] for m in model_registry.cached_models("claude")} >= {
        "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5",
    }


def test_claude_effort_support_matches_documented_current_models():
    assert claude_provider._supports_effort("claude-haiku-5-5")
    assert claude_provider._supports_effort("claude-haiku-5-5-20261007")
    assert not claude_provider._supports_effort("claude-haiku-4-5-20251001")


def test_openai_stream_reports_friendly_model_rejection(monkeypatch):
    monkeypatch.setattr(cfg, "openai_api_key", "test-key")
    provider = openai_provider.OpenAIProvider()

    class Completions:
        async def create(self, **kwargs):
            response = httpx.Response(400, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
            raise openai.BadRequestError(
                "model gpt-6-sol not supported",
                response=response,
                body={"error": {"message": "model gpt-6-sol not supported"}},
            )

    provider._client.chat.completions = Completions()

    async def collect():
        return [part async for part in provider.stream_response("hello", [], [], "system", model="gpt-6-sol")]

    try:
        with pytest.raises(RuntimeError, match="OpenAI rejected model 'gpt-6-sol'"):
            asyncio.run(collect())
    finally:
        asyncio.run(provider._client.close())


def test_openai_shutdown_date_boundary_and_retired_aliases():
    today = date(2026, 11, 13)
    assert model_registry._shutdown_date_has_passed("2026-10-23", today)
    assert not model_registry._shutdown_date_has_passed("2026-12-11T00:00:00Z", today)
    assert all(not model_registry._is_openai_chat_model(model_id) for model_id in (
        "gpt-4-turbo", "gpt-4.1-nano", "gpt-4.5-preview", "o1", "o3-mini",
        "o1-preview", "o4-mini", "chatgpt-4o-latest", "gpt-4-vision-preview",
    ))
    assert all(model_registry._is_openai_chat_model(model_id) for model_id in (
        "gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-2025-08-07",
        "o3", "gpt-4o", "gpt-4.1", "gpt-4o-2024-08-06",
    ))
    assert not model_registry._is_openai_chat_model("gpt-4o-2024-05-13")


def test_openai_catalogue_metadata_is_used_when_explicit_but_unknown_stays_listed(monkeypatch):
    async def handler(request):
        return httpx.Response(200, json={"data": [
            {"id": "gpt-6-sol", "supported_endpoints": ["/v1/chat/completions"],
             "input_modalities": ["text", "image"]},
            {"id": "gpt-6-text", "supported_endpoints": ["/v1/chat/completions"],
             "input_modalities": ["text"]},
            {"id": "gpt-6-responses", "supported_endpoints": ["/v1/responses"]},
            {"id": "gpt-6-explicit-no-chat", "capabilities": {"chat": {"supported": False}}},
            {"id": "gpt-6-unknown"},
        ]})

    monkeypatch.setattr(cfg, "openai_api_key", "test-key")
    monkeypatch.setattr(cfg, "openai_base_url", "")
    client_type = httpx.AsyncClient
    monkeypatch.setattr(model_registry.httpx, "AsyncClient", lambda **_: client_type(transport=httpx.MockTransport(handler)))
    models = asyncio.run(model_registry._fetch_openai())

    assert {model["id"] for model in models} == {"gpt-6-sol", "gpt-6-text", "gpt-6-unknown"}
    assert next(model for model in models if model["id"] == "gpt-6-sol")["vision"] is True
    assert next(model for model in models if model["id"] == "gpt-6-text")["vision"] is False
    assert all(model["availability"] == "listed" for model in models)


def test_custom_openai_server_without_configured_model_fails_instead_of_using_public_default(monkeypatch):
    monkeypatch.setattr(cfg, "openai_api_key", "test-key")
    monkeypatch.setattr(cfg, "openai_base_url", "http://custom.example/v1")
    monkeypatch.setattr(cfg, "openai_default_model", "")
    provider = openai_provider.OpenAIProvider()

    async def collect():
        return [part async for part in provider.stream_response("hello", [], [], "system")]

    try:
        with pytest.raises(RuntimeError, match="Custom OpenAI-compatible server needs its model ID"):
            asyncio.run(collect())
    finally:
        asyncio.run(provider._client.close())


def test_missing_cloud_api_keys_fail_clearly(monkeypatch):
    monkeypatch.setattr(cfg, "openai_api_key", "")
    monkeypatch.setattr(cfg, "anthropic_api_key", "")
    for factory, provider_name in ((openai_provider.OpenAIProvider, "OpenAI"),
                                   (claude_provider.ClaudeProvider, "Anthropic")):
        try:
            factory()
        except RuntimeError as exc:
            assert provider_name in str(exc) and "API key is missing" in str(exc)
        else:
            raise AssertionError(f"{provider_name} provider must report a missing key")


def test_copilot_uses_catalogue_endpoint_and_policy_without_completion_probe():
    flat = [
        github_copilot_provider._normalise_model({
            "id": "gpt-6-sol", "capabilities": {"type": "chat"},
            "supported_endpoints": ["/chat/completions"],
        }),
        github_copilot_provider._normalise_model({
            "id": "gpt-6-audio", "capabilities": {"type": "chat"},
            "supported_endpoints": ["/audio/transcriptions"],
        }),
        github_copilot_provider._normalise_model({
            "id": "blocked-model", "capabilities": {"type": "chat"},
            "policy": {"state": "disabled"},
        }),
    ]

    assert [m["id"] for m in github_copilot_provider._usable_models(flat)] == ["gpt-6-sol"]
    assert not hasattr(github_copilot_provider, "_verify_models")
    assert not hasattr(github_copilot_provider, "_model_answers")


def test_copilot_has_no_default_when_account_catalogue_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert github_copilot_provider.cached_models() == []
    try:
        github_copilot_provider.pick_default_free_model()
    except RuntimeError as exc:
        assert "Sign in and refresh" in str(exc)
    else:
        raise AssertionError("must not invent an account-independent callable Copilot model")


def test_copilot_refresh_uses_only_live_catalogue(monkeypatch, tmp_path):
    async def fetch_catalogue():
        return [{"id": "live-model", "capabilities": {"type": "chat"},
                 "supported_endpoints": ["/chat/completions"]}]

    monkeypatch.setattr(github_copilot_provider, "fetch_models_live", fetch_catalogue)
    monkeypatch.setattr(github_copilot_provider, "_models_cache_path", lambda: tmp_path / "copilot.json")

    models = asyncio.run(github_copilot_provider.refresh_models_to_cache())

    assert [m["id"] for m in models] == ["live-model"]
    assert models[0]["availability"] == "listed"


def test_copilot_legacy_token_migrates_after_protected_write(monkeypatch, tmp_path):
    import storage

    legacy = tmp_path / "github_token.json"
    legacy.write_text(json.dumps({"access_token": "fixture-secret"}), encoding="utf-8")
    secure = {}
    monkeypatch.setattr(github_copilot_provider, "_token_path", lambda: legacy)
    monkeypatch.setattr(storage, "credentials", lambda: dict(secure))
    def save(name, value):
        secure[name] = value
    monkeypatch.setattr(storage, "set_credential", save)

    assert github_copilot_provider.load_github_token() == "fixture-secret"
    assert secure == {"GITHUB_COPILOT_TOKEN": "fixture-secret"}
    assert not legacy.exists()


def test_copilot_failed_token_protection_keeps_legacy_file(monkeypatch, tmp_path):
    import storage

    legacy = tmp_path / "github_token.json"
    legacy.write_text(json.dumps({"access_token": "fixture-secret"}), encoding="utf-8")
    monkeypatch.setattr(github_copilot_provider, "_token_path", lambda: legacy)
    monkeypatch.setattr(storage, "credentials", lambda: {})
    monkeypatch.setattr(storage, "set_credential", lambda *_args: (_ for _ in ()).throw(OSError("fixture")))

    try:
        github_copilot_provider.load_github_token()
    except RuntimeError as exc:
        assert "legacy file was retained" in str(exc)
        assert "fixture-secret" not in str(exc)
    else:
        raise AssertionError("a failed protected write must be visible")
    assert legacy.exists()


def test_copilot_logout_clears_protected_and_legacy_tokens(monkeypatch, tmp_path):
    import storage

    legacy = tmp_path / "github_token.json"
    cache = tmp_path / "models.json"
    legacy.write_text("legacy", encoding="utf-8")
    cache.write_text("{}", encoding="utf-8")
    writes = []
    monkeypatch.setattr(github_copilot_provider, "_token_path", lambda: legacy)
    monkeypatch.setattr(github_copilot_provider, "_models_cache_path", lambda: cache)
    monkeypatch.setattr(storage, "set_credential", lambda name, value: writes.append((name, value)))

    github_copilot_provider.logout()

    assert writes == [("GITHUB_COPILOT_TOKEN", "")]
    assert not legacy.exists() and not cache.exists()


def test_ollama_host_normalization_validation_and_remote_start_guard(monkeypatch):
    assert ollama_bootstrap.normalize_ollama_host("localhost:11434/") == "http://localhost:11434"
    assert ollama_bootstrap.normalize_ollama_host("https://ollama.example/v1/") == "https://ollama.example/v1"
    for bad_host in ("", "ftp://host", "http://", "http://user:secret@host"):
        try:
            ollama_bootstrap.normalize_ollama_host(bad_host)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid Ollama host accepted: {bad_host!r}")

    monkeypatch.setattr(cfg, "ollama_host", "https://ollama.example")
    monkeypatch.setattr(ollama_bootstrap, "is_ollama_running", lambda: False)
    monkeypatch.setattr(ollama_bootstrap, "is_ollama_installed", lambda: True)
    monkeypatch.setattr(ollama_bootstrap, "start_ollama_server", lambda: (_ for _ in ()).throw(AssertionError("must not start local server")))
    assert not ollama_bootstrap.ensure_ollama_running()


def test_ollama_provider_canonicalizes_bare_host_without_network(monkeypatch):
    monkeypatch.setattr(cfg, "ollama_host", "localhost:11434/")
    provider = OllamaProvider()
    assert provider._base == "http://localhost:11434"
    asyncio.run(provider.close())


def test_ollama_unavailable_shipped_default_falls_back_only_to_installed_model(monkeypatch):
    monkeypatch.setattr(cfg, "ollama_host", "http://localhost:11434")
    provider = OllamaProvider()

    async def installed():
        return ["qwen2.5vl:3b", "llama3.2:3b", "custom:local"]

    provider._installed = installed
    try:
        fallback = asyncio.run(provider._resolve_model("qwen2.5vl:7b", has_images=True))
        deliberate = asyncio.run(provider._resolve_model("custom:missing", has_images=False))
        assert fallback == "qwen2.5vl:3b"
        assert deliberate == "custom:missing"
    finally:
        asyncio.run(provider.close())


def test_lmstudio_auto_uses_first_reported_model_and_normalizes_host(monkeypatch):
    async def handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "loaded-model"}, {"name": "invalid"}]})
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "loaded-model"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
            'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            'data: [DONE]\n\n'
        ))

    monkeypatch.setattr(cfg, "lmstudio_host", "localhost:1234/")
    monkeypatch.setattr(cfg, "lmstudio_model", "")
    provider = lmstudio_provider.LMStudioProvider()
    client_type = httpx.AsyncClient
    asyncio.run(provider.close())
    provider._client = client_type(transport=httpx.MockTransport(handler))

    async def collect():
        return [part async for part in provider.stream_response(
            "hi", [], [], "system", model=None
        )]

    assert provider._base == "http://localhost:1234/v1"
    assert asyncio.run(collect()) == ["hello"]
    asyncio.run(provider.close())


def test_lmstudio_no_loaded_model_is_visible(monkeypatch):
    async def handler(request):
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(cfg, "lmstudio_host", "http://localhost:1234/v1")
    monkeypatch.setattr(cfg, "lmstudio_model", "")
    provider = lmstudio_provider.LMStudioProvider()
    client_type = httpx.AsyncClient
    asyncio.run(provider.close())
    provider._client = client_type(transport=httpx.MockTransport(handler))

    async def collect():
        return [part async for part in provider.stream_response("hi", [], [], "system")]

    try:
        asyncio.run(collect())
    except RuntimeError as exc:
        assert "no loaded model" in str(exc)
    else:
        raise AssertionError("an empty LM Studio model list must not send a placeholder ID")
    asyncio.run(provider.close())
