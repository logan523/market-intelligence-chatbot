from __future__ import annotations
from pydantic import BaseModel

class WPUser(BaseModel):
    id: int
    name: str
    plan: str | None = None
    daily_limit: int | None = None

class ConversationTurn(BaseModel):
    role: str
    content: str

class Session(BaseModel):
    session_id: str
    user: WPUser
    history: list[ConversationTurn] = []
    max_history: int = 10

    def add_turn(self, role: str, content: str):
        self.history.append(ConversationTurn(role=role, content=content))
        if len(self.history) > self.max_history:
            self.history = self.history[-self.max_history:]
