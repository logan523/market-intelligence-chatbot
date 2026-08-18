from __future__ import annotations
from pydantic import BaseModel, Field

class ContextParcel(BaseModel):
    apn: str | None = None
    address: str | None = None
    county: str | None = None
    state: str | None = None
    lat: float | None = None
    lon: float | None = None

class DrillDownRequest(BaseModel):
    fips: str | None = Field(default=None, max_length=10)
    county: str | None = Field(default=None, max_length=80)
    state: str | None = Field(default=None, max_length=30)
    source_query_id: str | None = Field(default=None, max_length=64)

class ChatRequest(BaseModel):
    message: str = Field(..., max_length=500)
    session_id: str = Field(..., min_length=1)
    context_parcel: ContextParcel | None = None
    chip_intent: str | None = None
    turn_id: str | None = Field(default=None, max_length=64)
    refine: dict | None = None
    drill_down: DrillDownRequest | None = None

class SSEEvent(BaseModel):
    type: str
    content: str = ''

class PresetQuery(BaseModel):
    label: str
    query: str

class PresetsResponse(BaseModel):
    presets: list[PresetQuery]
