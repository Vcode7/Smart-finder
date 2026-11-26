"""
Models load on demand and are unloaded after the idle timeout (app/search/model_memory.py,
_LazyModel in app/search/model_pipeline.py), with admin endpoints under /api/models.
"""
import threading
import time

import pytest

import app.search.model_pipeline as mp
from app.search import model_memory


@pytest.fixture
def registry(monkeypatch):
    """An empty model registry and no GPU, so tests only see the fake models they make."""
    models = []
    monkeypatch.setattr(mp, "_all_models", models)
    monkeypatch.setattr(mp.torch.cuda, "is_available", lambda: False)
    return models


def fake_model(name="Fake", **kwargs):
    loads = []

    def loader():
        loads.append(time.time())
        return {"weights": name}

    return mp._LazyModel(name, loader, purpose="Testing", **kwargs), loads


def test_get_loads_once_and_records_use(registry):
    m, loads = fake_model()
    assert m.idle_seconds() is None
    assert m.get() == {"weights": "Fake"}
    first_use = m.last_used
    time.sleep(0.01)
    assert m.get() is not None
    assert len(loads) == 1
    assert m.last_used > first_use
    assert registry == [m]


def test_only_models_unused_past_the_timeout_are_unloaded(registry):
    recent, _ = fake_model("Recent")
    stale, stale_loads = fake_model("Stale")
    never, _ = fake_model("Never loaded")
    recent.get()
    stale.get()
    stale.last_used = time.time() - 3700

    assert mp.unload_idle_models(3600) == ["Stale"]
    assert recent.is_loaded() and not stale.is_loaded() and not never.is_loaded()

    # Whatever needs it again loads it again
    assert stale.get() is not None
    assert len(stale_loads) == 2


def test_a_running_model_is_never_unloaded(registry):
    m, _ = fake_model()
    m.get()
    m.last_used = time.time() - 10_000
    with m.infer_lock:
        assert mp.unload_idle_models(0) == []
    assert mp.unload_idle_models(0) == ["Fake"]


def test_unload_hook_runs_and_parked_flag_resets(registry):
    released = []
    m, _ = fake_model(unload_fn=released.append, starts_parked=lambda: True)
    m.get()
    assert m.parked
    assert m.unload()
    assert released == [{"weights": "Fake"}]
    assert not m.parked


def test_status_lists_where_each_model_is(registry):
    loaded, _ = fake_model("Loaded")
    fake_model("Idle")
    loaded.get()
    status = mp.models_status()
    assert status["gpu"] is None
    by_name = {m["name"]: m for m in status["models"]}
    assert by_name["Loaded"]["state"] == "ram"          # no GPU: everything is in system RAM
    assert by_name["Loaded"]["idle_seconds"] == 0
    assert by_name["Loaded"]["purpose"] == "Testing"
    assert by_name["Idle"] == {"name": "Idle", "purpose": "Testing", "state": "unloaded", "idle_seconds": None}


def test_settings_default_to_env_and_persist(tmp_db, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "MODEL_IDLE_UNLOAD_MINUTES", 45)
    monkeypatch.setattr(settings, "MODEL_PRELOAD_ON_START", False)
    model_memory.reset_cache()
    assert model_memory.idle_minutes() == 45
    assert model_memory.preload_on_start() is False

    model_memory.update(idle=90, preload=True)
    model_memory.reset_cache()
    assert model_memory.idle_minutes() == 90
    assert model_memory.preload_on_start() is True


def test_zero_minutes_keeps_models_loaded(tmp_db, registry):
    m, _ = fake_model()
    m.get()
    m.last_used = time.time() - 10_000
    model_memory.update(idle=0)
    assert model_memory.check_idle() == []
    model_memory.update(idle=60)
    assert model_memory.check_idle() == ["Fake"]


def test_warm_up_runs_one_load_at_a_time(monkeypatch):
    release = threading.Event()
    calls = []

    def slow_warmup():
        calls.append(1)
        release.wait(5)

    monkeypatch.setattr(mp, "warmup_query_models", slow_warmup)
    monkeypatch.setattr(mp, "query_models_ready", lambda: False)
    assert model_memory.warm_up() == "loading"
    assert model_memory.warm_up() == "loading"
    release.set()
    deadline = time.time() + 5
    while model_memory.is_warming() and time.time() < deadline:
        time.sleep(0.01)
    assert calls == [1]
    assert not model_memory.is_warming()


def test_models_api(admin_client, monkeypatch):
    monkeypatch.setattr(mp.torch.cuda, "is_available", lambda: False)
    res = admin_client.get("/api/models")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["idle_minutes"] == 60 and body["preload_on_start"] is False
    assert {m["name"] for m in body["models"]} >= {"Qwen3-Embedding-0.6B", "Qwen3-VL-Embedding-2B", "faster-whisper"}

    res = admin_client.post("/api/models/settings", json={"idle_minutes": 15, "preload_on_start": True})
    assert res.status_code == 200, res.text
    assert res.json()["idle_minutes"] == 15 and res.json()["preload_on_start"] is True
    assert admin_client.post("/api/models/settings", json={"idle_minutes": -1}).status_code == 422

    res = admin_client.post("/api/models/unload")
    assert res.status_code == 200 and res.json()["unloaded"] == []
    assert admin_client.post("/api/models/warmup").json() == {"status": "ready"}


def test_models_api_needs_sign_in(client):
    assert client.get("/api/models").status_code == 401
    assert client.post("/api/models/warmup").status_code == 401
    assert client.post("/api/models/unload").status_code == 401
