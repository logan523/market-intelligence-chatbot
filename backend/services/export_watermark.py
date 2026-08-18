from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, Union

def build_watermark(user_id: Optional[Union[int, str]]=None, *, now: Optional[datetime]=None) -> str:
    ts = now or datetime.now(timezone.utc)
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc)
    stamp = ts.replace(microsecond=0).strftime('%Y%m%dT%H%M%S')
    if user_id is None or (isinstance(user_id, str) and (not user_id.strip())):
        uid = 'anon'
    else:
        uid = str(user_id)
    return f'MI-u{uid}-{stamp}Z'
