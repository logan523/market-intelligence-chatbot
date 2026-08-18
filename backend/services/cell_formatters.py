from __future__ import annotations
import math
from typing import Any
MISSING_CELL = '—'

def _coerce_float(value: Any) -> float | None:
    if value is None:
        return None
    if not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
    f = float(value)
    if math.isnan(f) or math.isinf(f):
        return None
    return f

def markdown_str(value: Any) -> str:
    if value is None:
        return MISSING_CELL
    s = str(value)
    s = s.replace('\r\n', ' ').replace('\r', ' ').replace('\n', ' ')
    s = s.replace('|', '/').replace('\\', '/')
    s = ' '.join(s.split())
    if not s:
        return MISSING_CELL
    return s

def markdown_number(value: Any, *, decimals: int) -> str:
    f = _coerce_float(value)
    if f is None:
        return MISSING_CELL
    if decimals == 0:
        return f'{int(round(f)):,}'
    return f'{f:,.{decimals}f}'

def markdown_currency(value: Any) -> str:
    f = _coerce_float(value)
    if f is None:
        return MISSING_CELL
    return f'${int(round(f)):,}'

def markdown_pct(value: Any) -> str:
    f = _coerce_float(value)
    if f is None:
        return MISSING_CELL
    return f'{f:.1f}%'

def csv_str(value: Any) -> str:
    if value is None:
        return MISSING_CELL
    s = str(value).strip()
    return s if s else MISSING_CELL

def csv_number(value: Any, *, decimals: int) -> str:
    f = _coerce_float(value)
    if f is None:
        return MISSING_CELL
    if decimals == 0:
        return f'{int(round(f))}'
    return f'{f:.{decimals}f}'

def csv_currency(value: Any) -> str:
    f = _coerce_float(value)
    if f is None:
        return MISSING_CELL
    return f'{int(round(f))}'

def csv_pct(value: Any) -> str:
    f = _coerce_float(value)
    if f is None:
        return MISSING_CELL
    return f'{f:.1f}'
