"""
app/search/model_memory.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
When the AI models hold GPU memory.

Models load when something needs them: a search, an indexing pass, or a warm-up sent when
someone opens the search page (so the first search does not wait for the load). A
watcher unloads each model nobody has used for the idle timeout, so a server nobody is
using leaves the GPU free. Admins set the timeout and whether the search models load at
startup in Settings; the values live in app_settings, with .env as the default.
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.database.session import get_app_setting, set_app_setting

IDLE_KEY = "model_idle_unload_minutes"
PRELOAD_KEY = "model_preload_on_start"
CHECK_INTERVAL_S = 30.0
MAX_IDLE_MINUTES = 7 * 24 * 60

_idle_minutes: Optional[int] = None
_preload: Optional[bool] = None
_stop: Optional[threading.Event] = None
_warm_lock = threading.Lock()
_warming = False


# ── settings ──────────────────────────────────────────────────────────────────
def idle_minutes() -> int:
    """Minutes without use after which a model is unloaded; 0 = never."""
    global _idle_minutes
    if _idle_minutes is None:
        stored = get_app_setting(IDLE_KEY)
        try:
            value = int(stored) if stored is not None else int(settings.MODEL_IDLE_UNLOAD_MINUTES)
        except ValueError:
            value = int(settings.MODEL_IDLE_UNLOAD_MINUTES)
        _idle_minutes = max(0, min(MAX_IDLE_MINUTES, value))
    return _idle_minutes


def preload_on_start() -> bool:
    global _preload
    if _preload is None:
        stored = get_app_setting(PRELOAD_KEY)
        _preload = settings.MODEL_PRELOAD_ON_START if stored is None else stored == "1"
    return _preload


def update(idle: Optional[int] = None, preload: Optional[bool] = None) -> None:
    global _idle_minutes, _preload
    if idle is not None:
        idle = max(0, min(MAX_IDLE_MINUTES, int(idle)))
        set_app_setting(IDLE_KEY, str(idle))
        _idle_minutes = idle
    if preload is not None:
        set_app_setting(PRELOAD_KEY, "1" if preload else "0")
        _preload = bool(preload)


def reset_cache() -> None:
    """Forget the cached settings (tests switch databases)."""
    global _idle_minutes, _preload
    _idle_minutes = _preload = None


# ── idle watcher ──────────────────────────────────────────────────────────────
def check_idle() -> List[str]:
    """Unload the models unused for longer than the timeout. Returns their names."""
    minutes = idle_minutes()
    if minutes <= 0:
        return []
    from app.search import model_pipeline as mp
    unloaded = mp.unload_idle_models(minutes * 60.0)
    if unloaded:
        print(f"[Models] Unused for {minutes} min, unloaded: {', '.join(unloaded)}")
    return unloaded


def _watch(stop: threading.Event) -> None:
    while not stop.wait(CHECK_INTERVAL_S):
        try:
            check_idle()
        except Exception as e:
            print(f"[Models] Idle check notice: {e}")


def start_idle_watcher() -> None:
    global _stop
    if _stop is not None:
        return
    _stop = threading.Event()
    threading.Thread(target=_watch, args=(_stop,), name="model-idle-watcher", daemon=True).start()


def stop_idle_watcher() -> None:
    global _stop
    if _stop is not None:
        _stop.set()
        _stop = None


# ── loading on demand ─────────────────────────────────────────────────────────
def _warm() -> None:
    global _warming
    try:
        from app.search.model_pipeline import warmup_query_models
        warmup_query_models()
    except Exception as e:
        print(f"[Models] Warm-up notice: {e}")
    finally:
        with _warm_lock:
            _warming = False


def warm_up() -> str:
    """
    Load the search models in the background (and restart their idle clock when they are
    loaded already). Returns "ready" when they were all loaded, else "loading".
    """
    global _warming
    from app.search.model_pipeline import query_models_ready
    ready = query_models_ready()
    with _warm_lock:
        if _warming:
            return "loading"
        _warming = True
    threading.Thread(target=_warm, name="model-warmup", daemon=True).start()
    return "ready" if ready else "loading"


def is_warming() -> bool:
    return _warming


def status() -> Dict[str, Any]:
    from app.search.model_pipeline import models_status
    return {
        "idle_minutes": idle_minutes(),
        "preload_on_start": preload_on_start(),
        "loading": _warming,
        **models_status(),
    }
