"""
AI model memory: which models are loaded, loading and unloading them, and the idle
timeout after which an unused model gives its GPU memory back (see app/search/model_memory).
"""
import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import require_admin, require_auth
from app.core.config import settings
from app.search import model_memory

router = APIRouter(prefix="/models", tags=["models"])


class ModelSettingsUpdate(BaseModel):
    idle_minutes: Optional[int] = Field(None, ge=0, le=model_memory.MAX_IDLE_MINUTES)
    preload_on_start: Optional[bool] = None


@router.get("")
async def get_models(user: Dict[str, Any] = Depends(require_admin)):
    return await asyncio.to_thread(model_memory.status)


@router.post("/settings")
async def update_model_settings(req: ModelSettingsUpdate, user: Dict[str, Any] = Depends(require_admin)):
    await asyncio.to_thread(model_memory.update, req.idle_minutes, req.preload_on_start)
    return await asyncio.to_thread(model_memory.status)


@router.post("/warmup")
async def warm_up(user: Dict[str, Any] = Depends(require_auth)):
    """Sent when someone opens a search page: the search models load while they type."""
    if settings.ENVIRONMENT == "test":
        return {"status": "ready"}
    return {"status": model_memory.warm_up()}


@router.post("/load")
async def load_models(user: Dict[str, Any] = Depends(require_admin)):
    model_memory.warm_up()
    return await asyncio.to_thread(model_memory.status)


@router.post("/unload")
async def unload_models(user: Dict[str, Any] = Depends(require_admin)):
    """Unload every model that is not running right now. Indexing loads what it needs again."""
    from app.search.model_pipeline import unload_idle_models
    unloaded = await asyncio.to_thread(unload_idle_models, 0.0)
    return {"unloaded": unloaded, **(await asyncio.to_thread(model_memory.status))}
