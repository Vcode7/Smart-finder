"""
backend/tests/test_llm_router.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and Integration Tests for Unified LLM Endpoint Routing & Fallback.

Tests:
  1. Ollama status & model discovery.
  2. Persistent model selection via SQLite app_settings.
  3. Provider readiness validation (installed model matching).
  4. Groq first; automatic transparent fallback to Ollama when Groq is not set up or fails.
  5. Structured request JSON handling.
  6. Settings REST API endpoints (/api/settings/ollama, /refresh, /test).
"""
import pytest
from unittest.mock import patch, MagicMock

from app.core.config import settings
from app.ai.llm_router import LLMRouter, get_llm_router, ChatCompletionWrapper
from app.database.session import get_app_setting, set_app_setting


@pytest.fixture
def router(tmp_db):
    # tmp_db: model selection is persisted to app_settings — never in the live database
    r = LLMRouter()
    r.clear_cache()
    return r


def test_app_settings_persistence(tmp_db):
    """Verify get_app_setting and set_app_setting persist across queries."""
    set_app_setting("test_key_endpoint", "http://127.0.0.1:11434")
    assert get_app_setting("test_key_endpoint") == "http://127.0.0.1:11434"

    set_app_setting("test_key_endpoint", "http://192.168.1.50:11434")
    assert get_app_setting("test_key_endpoint") == "http://192.168.1.50:11434"


def test_ollama_status_discovery_mocked(router):
    """Test model tag parsing from Ollama /api/tags."""
    mock_tags_response = {
        "models": [
            {
                "name": "qwen2.5:7b",
                "model": "qwen2.5:7b",
                "size": 4700000000,
                "details": {
                    "family": "qwen2",
                    "parameter_size": "7B",
                    "quantization_level": "Q4_0",
                },
                "modified_at": "2026-09-01T12:00:00Z",
            },
            {
                "name": "gemma2:9b",
                "model": "gemma2:9b",
                "size": 5500000000,
                "details": {
                    "family": "gemma2",
                    "parameter_size": "9B",
                    "quantization_level": "Q4_K_M",
                },
                "modified_at": "2026-09-02T12:00:00Z",
            },
        ]
    }

    with patch("httpx.Client.get") as mock_get:
        mock_get.return_value = MagicMock(status_code=200, json=lambda: mock_tags_response)
        status = router.get_ollama_status(force_refresh=True)

        assert status["connected"] is True
        assert len(status["models"]) == 2
        assert status["models"][0]["name"] == "qwen2.5:7b"
        assert status["models"][0]["family"] == "qwen2"
        assert status["models"][1]["name"] == "gemma2:9b"
        assert status["models"][1]["family"] == "gemma2"


def test_ollama_status_when_offline(router):
    """Test graceful handling when Ollama endpoint is down."""
    with patch("httpx.Client.get", side_effect=Exception("Connection refused")):
        status = router.get_ollama_status(force_refresh=True)
        assert status["connected"] is False
        assert status["models"] == []
        assert "Connection refused" in status["error"]


def test_is_ollama_ready_logic(router):
    """Verify is_ollama_ready checks both connectivity and model presence."""
    # Scenario 1: Ollama offline -> fallback to Groq
    with patch.object(router, "get_ollama_status", return_value={"connected": False, "models": []}):
        ready, provider, model = router.is_ollama_ready()
        assert ready is False
        assert provider == "groq"
        assert model == settings.GROQ_MODEL

    # Scenario 2: Ollama online but selected model not in installed models -> fallback to Groq
    with patch.object(router, "get_ollama_status", return_value={
        "connected": True,
        "models": [{"name": "installed-model:latest"}],
    }):
        router.set_selected_model("missing-model:latest")
        ready, provider, model = router.is_ollama_ready()
        assert ready is False
        assert provider == "groq"

    # Scenario 3: Ollama online and selected model is installed -> Ollama ready
    with patch.object(router, "get_ollama_status", return_value={
        "connected": True,
        "models": [{"name": "installed-model:latest"}],
    }):
        router.set_selected_model("installed-model:latest")
        ready, provider, model = router.is_ollama_ready()
        assert ready is True
        assert provider == "ollama"
        assert model == "installed-model:latest"


def _groq_reply(text):
    fake_choice = MagicMock()
    fake_choice.message.content = text
    fake_resp = MagicMock()
    fake_resp.choices = [fake_choice]
    return fake_resp


def test_chat_completion_routes_to_groq_first(router):
    """With a Groq key set, Groq answers and Ollama is not even probed."""
    with patch.object(router, "groq_configured", return_value=True),             patch.object(router, "is_ollama_ready") as probe,             patch.object(router, "_call_groq_sync", return_value=_groq_reply("Groq Cloud Reply")) as mock_groq,             patch.object(router, "_call_ollama_sync") as mock_ollama:
        resp = router.execute_chat_completion(messages=[{"role": "user", "content": "hello"}], max_tokens=100)
    assert mock_groq.called and not mock_ollama.called and not probe.called
    assert resp.choices[0].message.content == "Groq Cloud Reply"


def test_chat_completion_falls_back_to_ollama_when_groq_fails(router):
    """When every Groq key fails, the selected Ollama model answers."""
    with patch.object(router, "groq_configured", return_value=True),             patch.object(router, "_call_groq_sync", side_effect=RuntimeError("Groq down")),             patch.object(router, "is_ollama_ready", return_value=(True, "ollama", "my-local-model")),             patch.object(router, "_call_ollama_sync") as mock_ollama:
        mock_ollama.return_value = ChatCompletionWrapper("Local Ollama Reply", "my-local-model", "ollama")
        resp = router.execute_chat_completion(messages=[{"role": "user", "content": "hello"}])
    assert resp.choices[0].message.content == "Local Ollama Reply"
    assert resp.provider == "ollama"


def test_chat_completion_uses_ollama_without_groq_key(router):
    with patch.object(router, "groq_configured", return_value=False),             patch.object(router, "_call_groq_sync") as mock_groq,             patch.object(router, "is_ollama_ready", return_value=(True, "ollama", "my-local-model")),             patch.object(router, "_call_ollama_sync") as mock_ollama:
        mock_ollama.return_value = ChatCompletionWrapper("Local Ollama Reply", "my-local-model", "ollama")
        resp = router.execute_chat_completion(messages=[{"role": "user", "content": "hello"}])
    assert not mock_groq.called
    assert resp.choices[0].message.content == "Local Ollama Reply"


def test_groq_error_surfaces_when_ollama_cannot_take_over(router):
    """A rate limit must reach the caller (it retries after a pause) when Ollama is not ready."""
    err = RuntimeError("rate limit")
    with patch.object(router, "groq_configured", return_value=True),             patch.object(router, "_call_groq_sync", side_effect=err),             patch.object(router, "is_ollama_ready", return_value=(False, "groq", settings.GROQ_MODEL)):
        with pytest.raises(RuntimeError) as info:
            router.execute_chat_completion(messages=[{"role": "user", "content": "hello"}])
    assert info.value is err


def test_no_provider_says_why(router):
    with patch.object(router, "groq_configured", return_value=False),             patch.object(router, "is_ollama_ready", return_value=(False, "groq", settings.GROQ_MODEL)),             patch.object(router, "get_ollama_status", return_value={"connected": False, "error": "refused"}):
        with pytest.raises(RuntimeError, match="No GROQ_API_KEY"):
            router.execute_chat_completion(messages=[{"role": "user", "content": "hello"}])


@pytest.mark.asyncio
async def test_async_completion_falls_back_to_ollama(router):
    async def groq_fails(_kwargs):
        raise RuntimeError("Groq down")

    async def ollama_ok(*_a, **_k):
        return ChatCompletionWrapper("Local", "m", "ollama")

    with patch.object(router, "groq_configured", return_value=True),             patch.object(router, "_call_groq_async", side_effect=groq_fails),             patch.object(router, "is_ollama_ready", return_value=(True, "ollama", "m")),             patch.object(router, "_call_ollama_async", side_effect=ollama_ok):
        resp = await router.execute_async_chat_completion(messages=[{"role": "user", "content": "hi"}])
    assert resp.choices[0].message.content == "Local"


def test_ollama_reasoning_is_kept_apart(router):
    """Thinking goes to message.reasoning; a reasoning-only reply still fills content for JSON callers."""
    both = router._ollama_completion({"choices": [{"message": {"content": "<think>hmm</think>Answer", "reasoning": "plan"}}]}, "m")
    msg = both.choices[0].message
    assert msg.content == "Answer"
    assert "plan" in msg.reasoning and "hmm" in msg.reasoning

    only = router._ollama_completion({"choices": [{"message": {"content": "", "reasoning": "Thinking Process: ..."}}]}, "m")
    assert only.choices[0].message.content == "Thinking Process: ..."
    assert only.choices[0].message.reasoning == "Thinking Process: ..."


def test_gpt_oss_gets_reasoning_room(router, monkeypatch):
    monkeypatch.setattr(settings, "GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "LLM_MAX_OUTPUT_TOKENS", 850)
    monkeypatch.setattr(settings, "GROQ_REASONING_TOKENS", 600)
    monkeypatch.setattr(settings, "GROQ_REASONING_EFFORT", "low")
    call_kwargs, _est = router._groq_kwargs({"messages": [{"role": "user", "content": "hi"}], "max_tokens": 5000})
    assert call_kwargs["model"] == "openai/gpt-oss-120b"
    assert call_kwargs["max_tokens"] == 850 + 600
    assert call_kwargs["reasoning_effort"] == "low"
    assert "extra_body" not in call_kwargs


def test_settings_api_get_ollama(admin_client):
    """Test GET /api/settings/ollama returns status structure."""
    res = admin_client.get("/api/settings/ollama")
    assert res.status_code == 200
    data = res.json()
    assert "endpoint" in data
    assert "connected" in data
    assert "models" in data
    assert "active_provider" in data
    assert data["primary_provider"] == "groq"
    assert data["fallback_provider"] == "ollama"
    assert "fallback_model" in data


def test_settings_api_update_model(admin_client):
    """Test POST /api/settings/ollama updates selected model."""
    res = admin_client.post("/api/settings/ollama", json={"selected_model": "test-model:latest"})
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert data["selected_model"] == "test-model:latest"


def test_settings_api_refresh_models(admin_client):
    """Test POST /api/settings/ollama/refresh returns status."""
    res = admin_client.post("/api/settings/ollama/refresh")
    assert res.status_code == 200
    data = res.json()
    assert "connected" in data
    assert "models" in data


def test_groq_keeps_caller_timeout(router):
    """The caller's timeout must reach Groq."""
    with patch.object(router, "groq_configured", return_value=True),             patch.object(router, "_call_groq_sync") as mock_groq:
        router.execute_chat_completion(messages=[{"role": "user", "content": "hi"}], timeout=7.5)
        assert mock_groq.call_args[0][0]["timeout"] == 7.5
