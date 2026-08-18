from __future__ import annotations
from typing import Optional, Union
PLATFORM_PRECISION: dict[str, int] = {'mos': 1, 'str': 1, 'ar': 1, 'dom': 0, 'acres': 2, 'price': 0, 'ppa': 0, 'density': 1, 'growth': 1, 'growth_10yr': 1, 'growth_1yr': 1, 'population': 0, 'listings': 0, 'sample_size': 0}

def round_metric(metric: str, value: Optional[Union[int, float]]) -> Optional[Union[int, float]]:
    if value is None:
        return None
    decimals = PLATFORM_PRECISION.get(metric)
    if decimals is None:
        return value
    try:
        f = float(value)
    except (TypeError, ValueError):
        return value
    if decimals == 0:
        return int(round(f))
    return round(f, decimals)

def precision_for(metric: str) -> int:
    return PLATFORM_PRECISION.get(metric, 0)
_SMART_ACRES_TOLERANCE = 0.01
_SMART_ACRES_CAP = 4

def smart_acres_decimals(acres: Optional[float], price: Optional[float], ppa: Optional[float]) -> int:
    default = PLATFORM_PRECISION.get('acres', 2)
    if acres is None or price is None or ppa is None:
        return default
    try:
        a, p, pa = (float(acres), float(price), float(ppa))
    except (TypeError, ValueError):
        return default
    if a <= 0 or p <= 0 or pa <= 0:
        return default
    for d in range(default, _SMART_ACRES_CAP + 1):
        rounded = round(a, d)
        if rounded <= 0:
            continue
        derived_ppa = p / rounded
        if abs(derived_ppa - pa) / pa <= _SMART_ACRES_TOLERANCE:
            return d
    return _SMART_ACRES_CAP
