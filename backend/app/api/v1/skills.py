"""
Skills: prompts a user saved to run again. Private: every query is limited to the owner.
A prompt may contain {{input}}, which the user fills in when running the skill.
"""
import datetime
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import require_auth
from app.database.session import db_all, db_get, db_run

router = APIRouter(prefix="/skills", tags=["skills"])

MAX_PROMPT = 8000


class SkillIn(BaseModel):
    name: str
    prompt: str
    description: Optional[str] = ""
    internet: Optional[bool] = False


class SkillPatch(BaseModel):
    name: Optional[str] = None
    prompt: Optional[str] = None
    description: Optional[str] = None
    internet: Optional[bool] = None
    used: Optional[bool] = None       # true: the skill was just run (sorts it first)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _out(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": row["id"], "name": row["name"], "description": row["description"] or "",
            "prompt": row["prompt"], "internet": bool(row["internet"]), "createdAt": row["created_at"],
            "updatedAt": row["updated_at"], "lastUsedAt": row.get("last_used_at")}


def _clean(name: Optional[str], prompt: Optional[str]) -> None:
    if name is not None and not name.strip():
        raise HTTPException(status_code=400, detail="Give the skill a name.")
    if prompt is not None and not prompt.strip():
        raise HTTPException(status_code=400, detail="The skill needs a prompt.")
    if prompt is not None and len(prompt) > MAX_PROMPT:
        raise HTTPException(status_code=400, detail=f"The prompt is longer than {MAX_PROMPT} characters.")


def _own(skill_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    row = db_get("SELECT * FROM chat_skills WHERE id = ? AND user_id = ?", (skill_id, user["id"]))
    if not row:
        raise HTTPException(status_code=404, detail="Skill not found")
    return row


@router.get("")
async def list_skills(user: Dict[str, Any] = Depends(require_auth)):
    rows = db_all("SELECT * FROM chat_skills WHERE user_id = ? "
                  "ORDER BY COALESCE(last_used_at, updated_at) DESC", (user["id"],))
    return {"skills": [_out(r) for r in rows]}


@router.post("")
async def create_skill(req: SkillIn, user: Dict[str, Any] = Depends(require_auth)):
    _clean(req.name, req.prompt)
    now = _now()
    sid = str(uuid.uuid4())
    db_run("INSERT INTO chat_skills (id, user_id, name, description, prompt, internet, created_at, updated_at) "
           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
           (sid, user["id"], req.name.strip()[:80], (req.description or "").strip()[:300], req.prompt.strip(),
            1 if req.internet else 0, now, now))
    return {"skill": _out(_own(sid, user))}


@router.patch("/{skill_id}")
async def update_skill(skill_id: str, req: SkillPatch, user: Dict[str, Any] = Depends(require_auth)):
    row = _own(skill_id, user)
    _clean(req.name, req.prompt)
    now = _now()
    db_run("UPDATE chat_skills SET name = ?, description = ?, prompt = ?, internet = ?, updated_at = ?, "
           "last_used_at = ? WHERE id = ? AND user_id = ?",
           ((req.name or row["name"]).strip()[:80],
            (row["description"] if req.description is None else req.description).strip()[:300],
            (req.prompt or row["prompt"]).strip(),
            row["internet"] if req.internet is None else (1 if req.internet else 0),
            now if req.used is None else row["updated_at"],
            now if req.used else row.get("last_used_at"),
            skill_id, user["id"]))
    return {"skill": _out(_own(skill_id, user))}


@router.delete("/{skill_id}")
async def delete_skill(skill_id: str, user: Dict[str, Any] = Depends(require_auth)):
    _own(skill_id, user)
    db_run("DELETE FROM chat_skills WHERE id = ? AND user_id = ?", (skill_id, user["id"]))
    return {"success": True, "deleted": skill_id}
