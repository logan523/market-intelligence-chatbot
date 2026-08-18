from __future__ import annotations
ACREAGE_MAX = 100000

def clean_acreage(v: object) -> float | None:
    if v is None:
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    if fv != fv:
        return None
    if fv == float('inf') or fv == float('-inf'):
        return None
    if fv < 0 or fv > ACREAGE_MAX:
        return None
    return fv
