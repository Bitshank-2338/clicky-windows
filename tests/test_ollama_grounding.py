import asyncio
import json

import httpx

from ai.ollama_provider import OllamaProvider


def provider_with_capabilities(capabilities_by_model):
    calls = []

    async def handle(request):
        payload = json.loads(request.content)
        calls.append(payload["model"])
        return httpx.Response(200, json={"capabilities": capabilities_by_model[payload["model"]]})

    provider = OllamaProvider()
    provider._base = "http://ollama.test"
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return provider, calls


def test_supports_images_uses_and_caches_ollama_capabilities():
    async def scenario():
        provider, calls = provider_with_capabilities({
            "text-model": ["completion"],
            "vision-model": ["completion", "vision"],
        })
        provider._pick_model = lambda has_images: "vision-model" if has_images else "text-model"
        try:
            assert not await provider.supports_images()
            assert not await provider.supports_images()
            assert await provider.supports_images("vision-model")
            assert await provider.supports_images("vision-model")
            assert calls == ["text-model", "vision-model"]
        finally:
            await provider.close()

    asyncio.run(scenario())


def test_explicit_model_is_checked_without_silent_model_resolution():
    async def scenario():
        provider, calls = provider_with_capabilities({"my-explicit-model": ["completion", "vision"]})
        provider._pick_model = lambda _has_images: "configured-text-model"
        async def no_switch(*_args, **_kwargs):
            raise AssertionError("capability lookup must not resolve or replace the chosen model")
        provider._resolve_model = no_switch
        try:
            assert await provider.supports_images("my-explicit-model")
            assert calls == ["my-explicit-model"]
        finally:
            await provider.close()

    asyncio.run(scenario())
