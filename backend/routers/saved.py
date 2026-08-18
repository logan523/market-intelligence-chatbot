from __future__ import annotations
import logging
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from config import get_settings
from dependencies import verify_wp_session
from models.session import WPUser
from services import saved as saved_service
from services.history import history_service
from services.saved import SavedCapReached
logger = logging.getLogger(__name__)
router = APIRouter()

def _require_enabled() -> None:
    if not get_settings().saved_items_enabled:
        raise HTTPException(status_code=404, detail='Not found')

def _uid(user: WPUser) -> int:
    return getattr(user, 'id', 0) or 0

class SaveChatRequest(BaseModel):
    conversation_id: str = Field(..., min_length=1, max_length=64)
    saved: bool = True

@router.post('/chat/save-chat')
async def save_chat(request: SaveChatRequest, user: WPUser=Depends(verify_wp_session)):
    _require_enabled()
    ok = await history_service.set_conversation_saved(request.conversation_id, _uid(user), request.saved)
    if not ok:
        raise HTTPException(status_code=404, detail='Conversation not found')
    return {'conversation_id': request.conversation_id, 'saved': request.saved}

class SaveArtifactRequest(BaseModel):
    query_id: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=140)
    source_conversation_id: str | None = Field(default=None, max_length=64)

@router.post('/chat/save-artifact')
async def save_artifact(request: SaveArtifactRequest, user: WPUser=Depends(verify_wp_session)):
    _require_enabled()
    from routers.csv import _resolve_cached_or_rerun
    resolved = await _resolve_cached_or_rerun(request.query_id, user)
    if resolved is None:
        raise HTTPException(status_code=404, detail="That result set has expired and can't be saved.")
    dsl, frozen_result = resolved
    from services.result_shape import detect_table_kind
    kind = 'cross_index' if frozen_result.get('_cross_index') else detect_table_kind(frozen_result, dsl) or 'aggregate'
    try:
        art = await saved_service.create_saved_artifact(user_id=_uid(user), label=request.label, query_id=request.query_id, dsl=dsl, table_kind=kind, source_conversation_id=request.source_conversation_id)
    except SavedCapReached as e:
        raise HTTPException(status_code=409, detail=str(e))
    return saved_service.artifact_summary(art)

@router.get('/chat/saved')
async def list_saved(user: WPUser=Depends(verify_wp_session)):
    _require_enabled()
    uid = _uid(user)
    chats = await history_service.get_conversations(uid, limit=100, saved_only=True)
    arts = await saved_service.list_saved_artifacts(uid)
    return {'chats': chats, 'artifacts': [saved_service.artifact_summary(a) for a in arts]}

@router.delete('/chat/saved-artifact/{artifact_id}')
async def delete_artifact(artifact_id: str, user: WPUser=Depends(verify_wp_session)):
    _require_enabled()
    ok = await saved_service.delete_saved_artifact(artifact_id, _uid(user))
    if not ok:
        raise HTTPException(status_code=404, detail='Saved item not found')
    return {'deleted': artifact_id}

@router.get('/chat/saved-artifact/{artifact_id}')
async def open_artifact(artifact_id: str, user: WPUser=Depends(verify_wp_session)):
    _require_enabled()
    art = await saved_service.get_saved_artifact(artifact_id, _uid(user))
    if art is None:
        raise HTTPException(status_code=404, detail='Saved item not found')
    from services.artifact_render import render_saved_artifact
    try:
        payload = await render_saved_artifact(art.dsl, label=art.label)
    except Exception as e:
        logger.warning('saved-artifact re-run failed id=%s: %s', artifact_id, e)
        raise HTTPException(status_code=502, detail="Couldn't refresh this saved view right now — try again.")
    payload['id'] = art.id
    payload['label'] = art.label
    payload['table_kind'] = art.table_kind
    payload['source_conversation_id'] = art.source_conversation_id
    return payload
