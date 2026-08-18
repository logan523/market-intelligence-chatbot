from __future__ import annotations
from typing import NamedTuple, Optional

class MarketRatios(NamedTuple):
    str_pct: Optional[float]
    ar_pct: Optional[float]
    mos: Optional[float]
    active_effective: Optional[int]
    fallback_applied: bool
_RATIO_SAMPLE_FLOOR = 3

def derive_market_ratios(count: Optional[int], sold: Optional[int], active: Optional[int], *, period_days: int=365) -> MarketRatios:
    fallback_applied = False
    active_eff = active
    if isinstance(active, int) and active == 0 and isinstance(sold, int) and isinstance(count, int) and (count > sold):
        active_eff = count - sold
        fallback_applied = True
    str_pct: Optional[float] = None
    ar_pct: Optional[float] = None
    mos: Optional[float] = None
    if isinstance(sold, int) and isinstance(active_eff, int) and (not 0 < sold < _RATIO_SAMPLE_FLOOR):
        sold_monthly = sold * 30.0 / period_days
        mos = months_of_supply(active_eff, sold_monthly)
        str_pct = sell_through_rate(active_eff, sold)
        ar_pct = absorption_rate(active_eff, sold)
    return MarketRatios(str_pct, ar_pct, mos, active_eff, fallback_applied)

def months_of_supply(active: int | float, sold_last_period: float) -> Optional[float]:
    if sold_last_period <= 0 or active <= 0:
        return None
    return active / sold_last_period

def sell_through_rate(active: int | float, sold: int | float) -> Optional[float]:
    if active <= 0:
        return None
    return sold / active * 100.0

def absorption_rate(active: int | float, sold: int | float) -> Optional[float]:
    total = sold + active
    if total <= 0:
        return None
    return sold / total * 100.0
