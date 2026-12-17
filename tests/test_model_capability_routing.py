import asyncio

import pytest

import companion_manager as manager
from config import cfg


def test_model_cache_and_legacy_auth_follow_the_isolated_data_directory(tmp_path, monkeypatch):
    from ai import model_registry, github_copilot_provider
    isolated = tmp_path / 'isolated-clicky'
    monkeypatch.setenv('CLICKY_DATA_DIR', str(isolated))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'other-user-data'))
    assert model_registry._data_dir() == isolated
    assert github_copilot_provider._token_path().parent == isolated
    assert github_copilot_provider._models_cache_path().parent == isolated


@pytest.mark.parametrize("provider", ["openai", "claude", "gemini"])
@pytest.mark.parametrize("drive_action", [False, True], ids=["normal-question", "drive-action"])
def test_catalogued_text_only_cloud_model_gets_no_images(monkeypatch, provider, drive_action):
    from ai import model_registry

    monkeypatch.setattr(model_registry, "cached_models", lambda _provider: [
        {"id": "text-model", "vision": False, "availability": "listed"},
    ])

    assert not manager._catalogue_model_supports_images(provider, "text-model")
    images, screen_sent = manager._prepare_model_images(
        ["screen-1", "screen-2"], ["attachment"], False,
        drive_action=drive_action,
    )
    assert images == []
    assert screen_sent is False


@pytest.mark.parametrize("drive_action", [False, True], ids=["normal-question", "drive-action"])
def test_catalogued_text_only_copilot_model_gets_no_images(monkeypatch, drive_action):
    from ai import github_copilot_provider

    monkeypatch.setattr(github_copilot_provider, "cached_models", lambda: [
        {"id": "copilot-text", "vision": False, "availability": "listed"},
    ])

    assert not manager._catalogue_model_supports_images("copilot", "copilot-text")
    images, screen_sent = manager._prepare_model_images(
        ["screen-1"], [], False, drive_action=drive_action,
    )
    assert images == []
    assert screen_sent is False


def test_unknown_model_capability_is_not_vision(monkeypatch):
    from ai import model_registry

    monkeypatch.setattr(model_registry, "cached_models", lambda _provider: [
        {"id": "unknown-model", "availability": "listed"},
    ])

    assert not manager._catalogue_model_supports_images("openai", "unknown-model")
    assert manager._prepare_model_images(["screen"], [], False) == ([], False)
    notice = manager._nonvision_image_notice().lower()
    assert "screenshot" in notice and "not sent" in notice
    assert "do not claim to see image pixels" in notice
    assert "ui automation/ocr context" in notice


def test_vision_drive_receives_only_the_current_monitor_image():
    images, screen_sent = manager._prepare_model_images(
        ["current-monitor", "other-monitor"], ["attachment"], True,
        drive_action=True,
    )
    assert images == ["current-monitor"]
    assert screen_sent is True


def test_coordinate_drive_is_rejected_without_the_matching_image_even_without_uia():
    with pytest.raises(ValueError, match="matching current screen image"):
        manager._require_screen_image_for_coordinates(True, False)


def test_ref_drive_does_not_require_an_image():
    manager._require_screen_image_for_coordinates(False, False)


def test_lmstudio_vision_requires_loaded_model_metadata(monkeypatch):
    import httpx
    from ai.lmstudio_provider import LMStudioProvider

    async def handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "loaded-vision"}]})
        assert request.url.path == "/api/v1/models"
        return httpx.Response(200, json={"models": [
            {"key": "vision-key", "capabilities": {"vision": True},
             "loaded_instances": [{"id": "loaded-vision"}]},
            {"key": "text-key", "capabilities": {"vision": False},
             "loaded_instances": [{"id": "loaded-text"}]},
            {"key": "not-loaded", "capabilities": {"vision": True},
             "loaded_instances": []},
        ]})

    monkeypatch.setattr(cfg, "lmstudio_host", "http://localhost:1234/v1")
    provider = LMStudioProvider()
    client_type = httpx.AsyncClient
    asyncio.run(provider.close())
    provider._client = client_type(transport=httpx.MockTransport(handler))
    try:
        assert provider._api_base == "http://localhost:1234"
        assert asyncio.run(provider.supports_images())
        assert asyncio.run(provider.supports_images("loaded-vision"))
        assert not asyncio.run(provider.supports_images("loaded-text"))
        assert not asyncio.run(provider.supports_images("not-loaded"))
        assert not asyncio.run(provider.supports_images("unknown"))
    finally:
        asyncio.run(provider.close())


def test_lmstudio_old_metadata_endpoint_fails_closed(monkeypatch):
    import httpx
    from ai.lmstudio_provider import LMStudioProvider

    async def handler(_request):
        return httpx.Response(404)

    monkeypatch.setattr(cfg, "lmstudio_host", "http://localhost:1234/v1")
    provider = LMStudioProvider()
    client_type = httpx.AsyncClient
    asyncio.run(provider.close())
    provider._client = client_type(transport=httpx.MockTransport(handler))
    try:
        assert not asyncio.run(provider.supports_images("loaded-vision"))
    finally:
        asyncio.run(provider.close())


def test_ollama_persist_failure_keeps_model_and_provider_instance(monkeypatch):
    messages = []
    previous_client = object()
    state = type("ManagerState", (), {})()
    state._llm = previous_client
    state._current_model = "old-vision-model"
    state._retire_llm = lambda: pytest.fail("failed persistence must not retire the provider")
    state.sig_error = type("Signal", (), {"emit": lambda _self, message: messages.append(message)})()
    monkeypatch.setattr(cfg, "llm_provider", lambda: "ollama")
    monkeypatch.setattr(cfg, "set_ollama_model", lambda *_args: (_ for _ in ()).throw(OSError("disk full")))

    manager.CompanionManager.set_ollama_model(state, "vision", "new-model")

    assert state._llm is previous_client
    assert state._current_model == "old-vision-model"
    assert len(messages) == 1 and "previous selection is still active" in messages[0]
