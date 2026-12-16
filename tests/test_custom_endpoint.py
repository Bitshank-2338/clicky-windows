from types import SimpleNamespace

import pytest

from config import Config


def config():
    return Config(openai_api_key="official-secret", openai_base_url="", openai_default_model="", openai_custom_api_key=None)


@pytest.mark.parametrize("url", ["ftp://example.com", "https://user:pass@example.com/v1", "https://example.com?key=secret", "http://", "http://example.com:abc", "https://example.com/#x"])
def test_invalid_endpoint(url):
    with pytest.raises(ValueError):
        Config.validate_openai_endpoint(url, "model")


def test_custom_available_without_key_and_clear(monkeypatch):
    c = config()
    c.openai_api_key = None
    settings, secrets = {}, {}
    monkeypatch.setattr("config.set_setting", lambda k, v: settings.update({k: v}))
    monkeypatch.setattr("config.set_credential", lambda k, v: secrets.update({k: v}))
    c.set_openai_endpoint("http://localhost:1234/v1/", "local-model")
    assert c.openai_available()
    assert settings["OPENAI_BASE_URL"] == "http://localhost:1234/v1"
    assert "OPENAI_CUSTOM_API_KEY" not in settings
    c.set_openai_endpoint("", "", "ignored")
    assert c.openai_base_url == c.openai_default_model == ""
    assert c.openai_custom_api_key is None
    assert not c.openai_available()


def test_keyless_chat_request_has_no_authorization(monkeypatch):
    import asyncio
    import json
    import httpx
    import openai
    from ai import openai_provider

    c = config()
    c.openai_base_url, c.openai_default_model = "http://localhost:1234/v1", "local"
    monkeypatch.setattr(openai_provider, "cfg", c)
    monkeypatch.setenv("OPENAI_API_KEY", "environment-secret")
    seen = []

    def respond(request):
        seen.append(request)
        chunk = json.dumps({"choices": [{"index": 0, "delta": {"content": "hi"}}]})
        return httpx.Response(200, text=f"data: {chunk}\n\ndata: [DONE]\n\n", headers={"content-type": "text/event-stream"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(openai_provider, "AsyncOpenAI", lambda **kw: openai.AsyncOpenAI(http_client=client, **kw))
            provider = openai_provider.OpenAIProvider()
            assert [part async for part in provider.stream_response("hello", [], [], "system")] == ["hi"]

    asyncio.run(run())
    assert len(seen) == 1
    assert "authorization" not in seen[0].headers
    assert json.loads(seen[0].content)["messages"][-1]["content"] == "hello"


def test_provider_credentials_are_separate(monkeypatch):
    from ai import openai_provider
    c = config()
    seen = []
    monkeypatch.setattr(openai_provider, "cfg", c)
    monkeypatch.setattr(openai_provider, "AsyncOpenAI", lambda **kw: seen.append(kw) or SimpleNamespace())
    openai_provider.OpenAIProvider()
    assert seen[-1] == {"api_key": "official-secret", "base_url": "https://api.openai.com/v1"}
    c.openai_base_url, c.openai_default_model = "http://localhost:1234/v1", "local"
    openai_provider.OpenAIProvider()
    assert seen[-1]["api_key"] == "clicky-no-key"
    c.openai_custom_api_key = "custom-secret"
    openai_provider.OpenAIProvider()
    assert seen[-1]["api_key"] == "custom-secret"


def test_url_change_clears_old_key_before_writing(monkeypatch):
    c = config()
    c.openai_base_url, c.openai_default_model, c.openai_custom_api_key = "http://old/v1", "old", "old-secret"
    events = []
    monkeypatch.setattr("config.set_credential", lambda k, v: events.append((k, v)))
    monkeypatch.setattr("config.set_setting", lambda k, v: events.append((k, v)))
    c.set_openai_endpoint("http://new/v1", "new")
    assert events[0] == ("OPENAI_CUSTOM_API_KEY", "")
    assert c.openai_custom_api_key is None


def test_dialog_validation_and_key_reset(qt_app, monkeypatch):
    from ui import api_keys_dialog
    c = config()
    monkeypatch.setattr(api_keys_dialog, "cfg", c)
    dialog = api_keys_dialog.ApiKeysDialog()
    dialog._custom_key.setText("old-secret")
    dialog._custom_url.setText("http://new/v1")
    assert dialog._custom_key.text() == ""
    dialog._on_save()
    assert "model ID" in dialog._status.text()
    assert c.openai_base_url == ""
    dialog.deleteLater()
