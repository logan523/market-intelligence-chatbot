from __future__ import annotations
import logging
from sqlalchemy import func, select
from models.database import SavedArtifact
from services.database import get_session
logger = logging.getLogger(__name__)
MAX_SAVED_ARTIFACTS_PER_USER = 100

class SavedCapReached(Exception):
    pass

async def create_saved_artifact(*, user_id: int, label: str, query_id: str, dsl: dict, table_kind: str, source_conversation_id: str | None=None) -> SavedArtifact:
    async with get_session() as session:
        live = await session.scalar(select(func.count()).select_from(SavedArtifact).where(SavedArtifact.user_id == user_id, SavedArtifact.is_deleted.is_(False)))
        if (live or 0) >= MAX_SAVED_ARTIFACTS_PER_USER:
            raise SavedCapReached(f'{MAX_SAVED_ARTIFACTS_PER_USER} saved items max — delete one first')
        art = SavedArtifact(user_id=user_id, label=(label or 'Saved view')[:140], query_id=query_id, dsl=dsl, table_kind=table_kind or 'aggregate', source_conversation_id=source_conversation_id)
        session.add(art)
        await session.commit()
        await session.refresh(art)
        logger.info('Saved artifact created: user=%s id=%s', user_id, art.id)
        return art

async def list_saved_artifacts(user_id: int) -> list[SavedArtifact]:
    async with get_session() as session:
        rows = await session.scalars(select(SavedArtifact).where(SavedArtifact.user_id == user_id, SavedArtifact.is_deleted.is_(False)).order_by(SavedArtifact.created_at.desc()))
        return list(rows)

async def get_saved_artifact(artifact_id: str, user_id: int) -> SavedArtifact | None:
    async with get_session() as session:
        return await session.scalar(select(SavedArtifact).where(SavedArtifact.id == artifact_id, SavedArtifact.user_id == user_id, SavedArtifact.is_deleted.is_(False)))

async def delete_saved_artifact(artifact_id: str, user_id: int) -> bool:
    async with get_session() as session:
        art = await session.scalar(select(SavedArtifact).where(SavedArtifact.id == artifact_id, SavedArtifact.user_id == user_id, SavedArtifact.is_deleted.is_(False)))
        if art is None:
            return False
        art.is_deleted = True
        await session.commit()
        return True

def artifact_summary(art: SavedArtifact) -> dict:
    return {'id': art.id, 'label': art.label, 'table_kind': art.table_kind, 'source_conversation_id': art.source_conversation_id, 'created_at': art.created_at.isoformat() if art.created_at else None}
