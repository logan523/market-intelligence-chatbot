from __future__ import annotations
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from models.session import WPUser
from dependencies import verify_wp_session
from services.history import history_service
from services.cache import cache_service
from services.coerce import clean_acreage
router = APIRouter(prefix='/history', tags=['history'])

class FeedbackBody(BaseModel):
    rating: int
    comment: str | None = None

class MessageFeedbackBody(BaseModel):
    is_positive: bool
_INVESTMENT_STYLES = {'flipping', 'buy-and-hold', 'development', 'recreational', 'unspecified'}
_TIME_PERIODS = {'last_30d', 'last_90d', 'last_6m', 'last_12m', 'last_24m', 'last_36m', 'last_5y', 'last_year', 'all_time', 'unspecified'}
_VALID_PROPERTY_TYPES = {'Land', 'House', 'Lots', 'Farm', 'MultiFamily', 'Condo', 'Mobile', 'Townhouse', 'Other', 'Co-op'}

class PreferencesFields(BaseModel):
    focus_states: list[str] = Field(default_factory=list, max_length=15)
    default_property_type: str | None = Field(default=None, max_length=20)
    budget_min: int | None = Field(default=None, ge=0, le=100000000)
    budget_max: int | None = Field(default=None, ge=0, le=100000000)
    acreage_min: float | None = Field(default=None)
    acreage_max: float | None = Field(default=None)
    investment_style: str | None = Field(default=None, max_length=20)
    default_time_period: str | None = Field(default=None, max_length=20)

    @field_validator('focus_states')
    @classmethod
    def _validate_states(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        for s in v:
            if not isinstance(s, str):
                continue
            s = s.strip().upper()
            if len(s) == 2 and s.isalpha():
                cleaned.append(s)
        return cleaned

    @field_validator('default_property_type')
    @classmethod
    def _validate_property_type(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if v in _VALID_PROPERTY_TYPES:
            return v
        return None

    @field_validator('investment_style')
    @classmethod
    def _validate_style(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v_lower = v.lower().strip()
        return v_lower if v_lower in _INVESTMENT_STYLES else None

    @field_validator('default_time_period')
    @classmethod
    def _validate_time_period(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return v if v in _TIME_PERIODS else None

    @field_validator('acreage_min', 'acreage_max', mode='before')
    @classmethod
    def _coerce_acreage(cls, v: float | int | None) -> float | None:
        return clean_acreage(v)

    def model_post_init(self, __context) -> None:
        if self.acreage_min is not None and self.acreage_max is not None:
            if self.acreage_min > self.acreage_max:
                self.acreage_min, self.acreage_max = (self.acreage_max, self.acreage_min)
        if self.budget_min is not None and self.budget_max is not None:
            if self.budget_min > self.budget_max:
                self.budget_min, self.budget_max = (self.budget_max, self.budget_min)

class PreferencesBody(BaseModel):
    preferences: dict

    def sanitized_preferences(self) -> dict:
        try:
            typed = PreferencesFields(**self.preferences)
        except Exception:
            return {}
        return typed.model_dump(exclude_none=False)

@router.get('/conversations')
async def list_conversations(limit: int=Query(20, ge=1, le=500), offset: int=Query(0, ge=0), user: WPUser=Depends(verify_wp_session)):
    return await history_service.get_conversations(user_id=user.id, limit=limit, offset=offset)

@router.get('/conversations/{conversation_id}')
async def get_conversation(conversation_id: str, user: WPUser=Depends(verify_wp_session)):
    result = await history_service.get_conversation(conversation_id, user_id=user.id)
    if result is None:
        raise HTTPException(status_code=404, detail='Conversation not found')
    return result

@router.delete('/conversations/{conversation_id}')
async def delete_conversation(conversation_id: str, user: WPUser=Depends(verify_wp_session)):
    success = await history_service.soft_delete_conversation(conversation_id, user_id=user.id)
    if not success:
        raise HTTPException(status_code=404, detail='Conversation not found')
    return {'status': 'deleted'}

@router.post('/conversations/new')
async def new_conversation(user: WPUser=Depends(verify_wp_session)):
    import uuid
    new_session_id = str(uuid.uuid4())
    return {'session_id': new_session_id}

@router.get('/sessions/{session_id}/conversation-id')
async def resolve_session_conversation(session_id: str, user: WPUser=Depends(verify_wp_session)):
    conv_id = await history_service.get_conversation_id_for_session(session_id=session_id, user_id=user.id)
    if not conv_id:
        raise HTTPException(status_code=404, detail='No conversation for session')
    return {'session_id': session_id, 'conversation_id': conv_id}

@router.delete('/dossier/me')
async def reset_own_dossier(user: WPUser=Depends(verify_wp_session)):
    from services.dossier import reset_for_user
    had_row = await reset_for_user(user.id)
    return {'status': 'reset', 'had_row': had_row}

@router.post('/conversations/{conversation_id}/summarize')
async def summarize_conversation(conversation_id: str, user: WPUser=Depends(verify_wp_session)):
    summary = await history_service.generate_session_summary(conversation_id=conversation_id, user_id=user.id)
    if summary is None:
        raise HTTPException(status_code=404, detail='Summary unavailable')
    return {'conversation_id': conversation_id, 'summary': summary}

@router.post('/conversations/{conversation_id}/feedback')
async def conversation_feedback(conversation_id: str, body: FeedbackBody, user: WPUser=Depends(verify_wp_session)):
    if body.rating < 1 or body.rating > 10:
        raise HTTPException(status_code=400, detail='Rating must be 1-10')
    await history_service.save_conversation_feedback(conversation_id=conversation_id, user_id=user.id, rating=body.rating, comment=body.comment, user_name=user.name)
    return {'status': 'saved'}

@router.post('/messages/{message_id}/feedback')
async def message_feedback(message_id: str, body: MessageFeedbackBody, user: WPUser=Depends(verify_wp_session)):
    await history_service.save_message_feedback(message_id=message_id, user_id=user.id, is_positive=body.is_positive, user_name=user.name)
    return {'status': 'saved'}

@router.get('/preferences')
async def get_preferences(user: WPUser=Depends(verify_wp_session)):
    prefs = await history_service.get_preferences(user.id)
    return {'preferences': prefs or {}}

@router.put('/preferences')
async def update_preferences(body: PreferencesBody, user: WPUser=Depends(verify_wp_session)):
    sanitized = body.sanitized_preferences()
    await history_service.save_preferences(user.id, sanitized)
    await cache_service.mark_prefs_dirty(user.id)
    return {'status': 'saved', 'preferences': sanitized}

@router.delete('/preferences')
async def delete_preferences(user: WPUser=Depends(verify_wp_session)):
    success = await history_service.delete_preferences(user.id)
    if not success:
        raise HTTPException(status_code=404, detail='No preferences found')
    await cache_service.mark_prefs_dirty(user.id)
    return {'status': 'deleted'}
