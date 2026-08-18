from __future__ import annotations
import logging
import math
import re
from dataclasses import dataclass, field
from typing import Optional
from services.geo_resolve import GeoResolveError, ResolvedAnchor
logger = logging.getLogger(__name__)

class GeoSearchError(Exception):
    pass

class GeoDistanceQueryError(GeoSearchError):
    pass

class NoCompsFoundError(GeoSearchError):
    pass
_RADIUS_TIERS = (5.0, 10.0, 25.0, 50.0)
'Ascending radius (mi) used by smart-radius default + auto-expansion.\n\nPhase 14.7c.D.1 (5/8) — a reviewer: "We\'d probably only expand toward 50mi\nif the initial query returns too few comps." Added 50mi as the final\nauto-expand step (was 5/10/25). Triggers only when 25mi yields empty;\ncovers rural counties with sparse sold inventory.'

def smart_radius_default(density_per_sqmi: Optional[float]) -> float:
    if density_per_sqmi is None:
        return 10.0
    try:
        d = float(density_per_sqmi)
    except (TypeError, ValueError):
        return 10.0
    if d >= 500:
        return 5.0
    if d >= 100:
        return 10.0
    return 25.0

def next_radius_tier(current: float) -> Optional[float]:
    for tier in _RADIUS_TIERS:
        if tier > current + 1e-06:
            return tier
    return None

@dataclass(frozen=True)
class CompResult:
    fips: Optional[str]
    propertyid: Optional[str]
    mls_propertyid: Optional[str]
    address: Optional[str]
    county_name: Optional[str]
    distance_mi: float
    sale_date: Optional[str]
    acres: Optional[float]
    price: Optional[float]
    ppa: Optional[float]
    similarity_score: float
    source: dict

def _comp_id_key(comp):
    mls = comp.get('mls_propertyid') if isinstance(comp, dict) else getattr(comp, 'mls_propertyid', None)
    return ('id', str(mls).strip()) if mls not in (None, '') else None

def _comp_addr_key(comp):
    if isinstance(comp, dict):
        return ('addr', comp.get('address') or '(unknown)')
    return ('addr', comp.address or comp.propertyid or '(unknown)')

def _comp_identity(comp) -> tuple:
    return _comp_id_key(comp) or _comp_addr_key(comp)

def _comp_is_excluded(comp, keys: set) -> bool:
    idk = _comp_id_key(comp)
    if idk is not None and idk in keys:
        return True
    return _comp_addr_key(comp) in keys

def _sort_for_display(comps: list) -> list:
    return sorted(comps, key=lambda c: (getattr(c, 'distance_mi', None) is None, getattr(c, 'distance_mi', None) or 0.0))
_UNIT_PLACEHOLDER_RE = re.compile('(?:unit\\s*[-_]?|#)\\s*$', re.IGNORECASE)
_UNIT_TOKEN_RE = re.compile('(?:\\bunit\\b|#)', re.IGNORECASE)
_LEADING_HOUSE_NUMBER_RE = re.compile('^\\s*\\d')

def _has_house_number(address: Optional[str]) -> bool:
    return bool(address) and bool(_LEADING_HOUSE_NUMBER_RE.match(address))

def _address_display_rank(address: Optional[str]) -> int:
    a = (address or '').strip()
    if not a:
        return 4
    if _UNIT_PLACEHOLDER_RE.search(a):
        return 3
    if _UNIT_TOKEN_RE.search(a):
        return 1
    if not _has_house_number(a):
        return 2
    return 0

def _norm_addr(a) -> 'str | None':
    if not isinstance(a, str) or not a.strip():
        return None
    return ' '.join(a.split()).lower()
_LOT_PREFIX_RE = re.compile('^lot\\s*#?\\s*([0-9]+[a-z]?)\\b\\s*', re.I)
_UNIT_TAIL_RE = re.compile('\\s+(?:unit|apt|apartment|ste|suite|lot|#)\\s*[-–—]?\\s*[\\w/-]*\\s*$', re.I)

def _addr_core(a) -> 'tuple[str | None, str] | None':
    s = _norm_addr(a)
    if not s:
        return None
    s = _UNIT_TAIL_RE.sub('', s).strip()
    m = _LOT_PREFIX_RE.match(s)
    if m:
        s = f"{m.group(1)} {_LOT_PREFIX_RE.sub('', s, count=1)}".strip()
    parts = s.split()
    if parts and re.fullmatch('[0-9]+[a-z]?', parts[0]):
        return (parts[0], ' '.join(parts[1:]).strip())
    return (None, s)

def _acres_close_relative(a1, a2, *, pct: float=0.01, floor: float=0.02) -> bool:
    try:
        f1, f2 = (float(a1), float(a2))
    except (TypeError, ValueError):
        return False
    if f1 <= 0 or f2 <= 0:
        return False
    return abs(f1 - f2) <= max(floor, pct * max(f1, f2))

def _same_street_sale(a, b) -> bool:
    ca, cb = (_addr_core(a), _addr_core(b))
    if not ca or not cb:
        return False
    na, sa = ca
    nb, sb = cb
    if not sa or not sb:
        return False
    if not (na and nb):
        return False
    if not (sa == sb or sa.startswith(sb) or sb.startswith(sa)):
        return False
    return na == nb

def _dates_within_days(d1, d2, *, max_days: float) -> bool:
    p1, p2 = (_parse_sale_date(d1), _parse_sale_date(d2))
    if p1 is None or p2 is None:
        return False
    return abs((p1 - p2).total_seconds()) <= max_days * 86400

def _acres_close(a1, a2, *, tol: float=0.01) -> bool:
    if a1 is None or a2 is None:
        return False
    try:
        return abs(float(a1) - float(a2)) <= tol
    except (TypeError, ValueError):
        return False

def _dedupe_exact_comps(comps: list) -> list:
    out: list = []
    seen: dict = {}
    seen_addr: dict = {}
    seen_by_pid_price: dict = {}
    seen_by_price: dict = {}
    _DUP_DATE_WINDOW_DAYS = 1
    for c in comps:
        pid = getattr(c, 'propertyid', None)
        mls = getattr(c, 'mls_propertyid', None)
        sale_date = getattr(c, 'sale_date', None)
        price = getattr(c, 'price', None)
        acres = getattr(c, 'acres', None)
        pkey = (pid, sale_date, price) if pid is not None and sale_date is not None and (price is not None) else None
        na = _norm_addr(getattr(c, 'address', None))
        akey = (na, sale_date, price, acres) if na is not None and sale_date is not None and (price is not None) else None
        idx = None
        if pkey is not None:
            idx = seen.get(pkey)
        elif akey is not None:
            idx = seen_addr.get(akey)
        if idx is None and pid is not None and (price is not None):
            for _cand_idx in seen_by_pid_price.get((pid, price), []):
                _cand = out[_cand_idx]
                if _dates_within_days(sale_date, _cand.sale_date, max_days=_DUP_DATE_WINDOW_DAYS) and _acres_close(acres, _cand.acres):
                    idx = _cand_idx
                    break
        if idx is None and price is not None and (sale_date is not None):
            for _cand_idx in seen_by_price.get(price, []):
                _cand = out[_cand_idx]
                if _acres_close_relative(acres, _cand.acres) and _dates_within_days(sale_date, _cand.sale_date, max_days=_DUP_DATE_WINDOW_DAYS) and _same_street_sale(getattr(c, 'address', None), getattr(_cand, 'address', None)):
                    idx = _cand_idx
                    break
        if idx is None:
            i = len(out)
            out.append(c)
            if pkey is not None:
                seen[pkey] = i
            if akey is not None:
                seen_addr[akey] = i
            if pid is not None and price is not None:
                seen_by_pid_price.setdefault((pid, price), []).append(i)
            if price is not None:
                seen_by_price.setdefault(price, []).append(i)
        elif _address_display_rank(c.address) < _address_display_rank(out[idx].address):
            out[idx] = c
    return out

@dataclass
class CompSet:
    anchor: ResolvedAnchor
    comps: list[CompResult]
    radius_initial: float
    radius_used: float
    radius_expanded: bool
    filters: dict = field(default_factory=dict)
    time_window_days: Optional[int] = None
    status: str = 'sold'
    'B1 (CEO review 6/8) — the comp status this set was searched with\n    ("sold" default, or "active" for-sale). SINGLE SOURCE OF TRUTH for all\n    downstream consumers (prose framing AND the "Show on map" deep-link), so an\n    active comp set can never silently open a SOLD map. Set by find_comps from\n    its `status` arg.'
    anchor_acres: Optional[float] = None
    "M2 (the stakeholder #2, 7/1) — the anchor acreage the band + valuation actually used\n    (incl. M1's lat/lon recovery). SINGLE SOURCE for the deterministic like-kind\n    disclosure: the formatter reads this, NOT a re-derive off `anchor.source`\n    (which is None for a coordinate anchor even after recovery). Populated even\n    when the valuation set is too thin to produce an FMV, so the disclosure is\n    correct regardless."
    anchor_acres_approx: bool = False
    'M1 (the stakeholder #2, 7/1) — True when the anchor\'s acreage was NOT on the resolved\n    parcel (a coordinate-only lat/lon anchor) and was instead recovered from the\n    nearest sold Land parcel so the like-kind band could still apply. The\n    disclosure says "sized to the nearest parcel (~Nac)" rather than implying the\n    subject\'s exact size. False for APN/address anchors (acreage is the subject\'s\n    own).'
    inverse_comp: Optional[dict] = None
    'Phase 14.5 D7 — when the anchor itself has a price + acres,\n    we compute its position in the comp distribution (e.g. "anchor\n    is at the 65th percentile of $/acre"). Set by the formatter\n    pipeline, not in this module — left as a slot for caller\n    convenience.'
    comp_analysis: Optional[dict] = None
    'Phase B (5/30) — comping-quality layer. Set by find_comps via\n    compute_comp_analysis(). Carries the precomputed fair-market-value\n    range (PB1/PB3 — similarity-weighted $/acre × subject acres, NEVER\n    derived by the LLM), the confidence tier (PB5 — high/med/low from\n    quality-comp count + dispersion), and any flagged outlier comps\n    (PB6 — MAD, suppressed below n=8). Prose AND the B5 backtest read\n    the SAME numbers from here.'
    valuation_radius: Optional[float] = None
    display_limit: Optional[int] = None
    total_matched: Optional[int] = None
    total_relation: str = 'eq'
    county_fips: Optional[str] = None
    'The zero-padded county FIPS the comp container was scoped to. Doubles\n    as the MODE MARKER: non-None ⇒ this CompSet came from the county engine\n    (consumers branch on this, never on radius fields).'
    window_used_days: Optional[int] = None
    'The months-ladder rung the final comp set was selected at (365/730/1095),\n    or the user\'s explicit window. Distinct from `time_window_days` (the\n    REQUESTED window): prose discloses when these differ ("expanded to 24\n    months"). None on the legacy engine.'
    ladder_rungs: list = field(default_factory=list)
    'Audit trail of ladder rungs tried, e.g. ["12mo", "24mo", "36mo",\n    "36mo+wide-band"]. Feeds the confidence reasons + the observability log\n    line. Empty on the legacy engine.'
    comp_engine: Optional[str] = None
    'Gap 1 (7/5) — new-engine marker: "county" (fips container) or "radius"\n    (an explicit user radius, scored with the SAME the stakeholder ±50% band + numeric\n    confidence). None ⇒ legacy radius engine. Consumers that need the ±50% band\n    TEXT / method framing read THIS — county_fips only marks the county\n    container, which the radius path deliberately leaves None.'
    anchor_acres_stated_override: Optional[tuple] = None
    'WS-A — (stated, record) when the user explicitly stated a subject acreage\n    that MATERIALLY differed from the resolved parcel\'s own acreage and we\n    re-anchored the ±50% band to the user\'s size (Q1: trust the user). Drives the\n    disclosure "sized to your stated ~Nac (the record shows Mac)". None when the\n    resolved size was used as-is.'
    comp_acre_constraint: Optional[dict] = None
    'WS-B — the explicit user acreage constraint honored on this search\n    ({"min": x} / {"max": y} / {"min": x, "max": y}), e.g. "only show comps 20\n    acres and up". None when the band came purely from the ±50% like-kind rule.'
    applied_acre_band: Optional[tuple] = None
    'WS-B — the (lo, hi) band the engine ACTUALLY applied to the kept set after\n    folding any explicit constraint into the ±50% band (hi may be float(\'inf\')\n    for an open "N+" floor). The disclosure reads THIS, not a re-derived ±50%, so\n    the printed band always matches the comps shown. None when no band applied.'

    @property
    def total_matched_label(self) -> Optional[str]:
        if self.total_matched is None:
            return None
        suffix = '+' if self.total_relation == 'gte' else ''
        return f'{self.total_matched:,}{suffix}'

    @property
    def valuation_comps(self) -> list:
        if self.valuation_radius is None:
            return self.comps
        return [c for c in self.comps if c.distance_mi is not None and c.distance_mi <= self.valuation_radius + 1e-09]

    @property
    def displayed_comps(self) -> list:
        limit = self.display_limit if self.display_limit and self.display_limit > 0 else _DEFAULT_DISPLAY_LIMIT
        return _sort_for_display(self.comps[:limit])

    def displayed_comps_for(self, include_outliers: bool) -> list:
        if include_outliers:
            return self.displayed_comps
        kept = self.valid_comps()
        if kept is self.comps:
            return self.displayed_comps
        limit = self.display_limit if self.display_limit and self.display_limit > 0 else _DEFAULT_DISPLAY_LIMIT
        return _sort_for_display(kept[:limit])

    def excluded_comp_keys(self) -> set:
        analysis = self.comp_analysis or {}
        keys = set()
        for bucket in ('flagged', 'cut'):
            for f in analysis.get(bucket) or []:
                if not isinstance(f, dict):
                    continue
                keys.add(_comp_id_key(f) or _comp_addr_key(f))
        keys.discard(('addr', None))
        keys.discard(('addr', '(unknown)'))
        return keys

    def valid_comps(self) -> list:
        keys = self.excluded_comp_keys()
        if not keys:
            return self.comps
        return [c for c in self.comps if not _comp_is_excluded(c, keys)]
_EARTH_RADIUS_MI = 3958.8

def _extract_total_hits(result: Any) -> tuple[Optional[int], str]:
    try:
        body = result if isinstance(result, dict) else None
        total = ((body or {}).get('hits') or {}).get('total')
        if isinstance(total, dict):
            value = total.get('value')
            relation = total.get('relation') or 'eq'
            if isinstance(value, (int, float)):
                return (int(value), 'gte' if relation == 'gte' else 'eq')
            return (None, 'eq')
        if isinstance(total, (int, float)):
            return (int(total), 'eq')
    except Exception:
        pass
    return (None, 'eq')

def haversine_mi(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1r, lon1r = (math.radians(lat1), math.radians(lon1))
    lat2r, lon2r = (math.radians(lat2), math.radians(lon2))
    dlat = lat2r - lat1r
    dlon = lon2r - lon1r
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1r) * math.cos(lat2r) * math.sin(dlon / 2) ** 2
    c = 2 * math.asin(math.sqrt(a))
    return _EARTH_RADIUS_MI * c
_WANTS_ALL_COMPS_RE = re.compile('(?:\\b(?:all|every)\\b[^.?!]{0,24}?\\bcomps?\\b|\\bcomps?\\b[^.?!]{0,14}?\\ball of them\\b|\\b(?:include|show|with|see|keep)\\b[^.?!]{0,16}?\\boutliers?\\b)', re.IGNORECASE)

def wants_all_comps(message: Optional[str]) -> bool:
    if not message:
        return False
    return bool(_WANTS_ALL_COMPS_RE.search(message))

def _recency_score(sale_date: Optional[str], now: Optional['datetime']=None) -> float:
    if not sale_date or not isinstance(sale_date, str):
        return 0.5
    from datetime import datetime, timezone
    try:
        parsed = datetime.fromisoformat(sale_date[:10])
    except ValueError:
        return 0.5
    ref = now or datetime.now(timezone.utc)
    age_days = (ref.date() - parsed.date()).days
    if age_days < 0:
        return 1.0
    return max(0.0, 1.0 - age_days / 365.0)

def _similarity(distance_mi: float, radius_mi: float, comp_acres: Optional[float], anchor_acres: Optional[float], sale_date: Optional[str]=None, now: Optional['datetime']=None) -> float:
    if radius_mi <= 0:
        distance_score = 0.0
    else:
        distance_score = max(0.0, 1.0 - distance_mi / radius_mi)
    recency = _recency_score(sale_date, now)
    if anchor_acres is None or comp_acres is None or anchor_acres <= 0 or (comp_acres <= 0):
        return 0.8 * distance_score + 0.2 * recency
    ratio = comp_acres / anchor_acres
    if ratio < 1.0:
        ratio = 1.0 / ratio
    if ratio >= 10.0:
        acreage_score = 0.0
    else:
        acreage_score = max(0.0, 1.0 - (ratio - 1.0) / 9.0)
    return 0.4 * distance_score + 0.4 * acreage_score + 0.2 * recency
_QUALITY_MAX_MILES = 15.0
_QUALITY_MAX_ACRE_RATIO = 3.0
_COMP_ACRE_BAND_RATIO = 3.0
_MIN_COMPS_FOR_OUTLIER_FLAG = 5
_GROSS_RATIO_OUTLIER = 3.0
_FMV_BAND_LO_PCT = 0.3
_FMV_BAND_HI_PCT = 0.7
_FMV_MIN_SPREAD_THIN = 0.2
_FMV_MIN_SPREAD_SMALL = 0.12
_FMV_MAX_SPREAD_FRAC = 0.3
_VALUATION_FLOOR = 4
_DEFAULT_DISPLAY_LIMIT = 20

def _is_quality_comp(comp: 'CompResult', anchor_acres: Optional[float]) -> bool:
    if comp.distance_mi is None or comp.distance_mi > _QUALITY_MAX_MILES:
        return False
    if anchor_acres and comp.acres and (anchor_acres > 0) and (comp.acres > 0):
        ratio = comp.acres / anchor_acres
        if ratio < 1.0:
            ratio = 1.0 / ratio
        if ratio > _QUALITY_MAX_ACRE_RATIO:
            return False
    return True

def _percentile(sorted_vals: list, q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = q * (len(sorted_vals) - 1)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = idx - lo
    return float(sorted_vals[lo]) * (1 - frac) + float(sorted_vals[hi]) * frac

def _classify_ppa_outliers(weighted: list) -> tuple:
    if not weighted:
        return ([], [])
    all_ppas = sorted((p for p, _, _ in weighted))
    med = _percentile(all_ppas, 0.5)
    mad = _percentile(sorted((abs(p - med) for p in all_ppas)), 0.5)
    small_sample = len(weighted) < _MIN_COMPS_FOR_OUTLIER_FLAG
    survivors: list = []
    flagged: list[dict] = []
    for item in weighted:
        p, _wt, c = item
        is_out = not small_sample and mad > 0 and (abs(0.6745 * (p - med) / mad) > 3.5)
        if not is_out and med > 0:
            is_out = p >= _GROSS_RATIO_OUTLIER * med or p <= med / _GROSS_RATIO_OUTLIER
        if is_out:
            mult = p / med if med > 0 else 0.0
            flagged.append({'ppa': round(p, 0), 'address': c.address or c.propertyid or '(unknown)', 'mls_propertyid': getattr(c, 'mls_propertyid', None), 'reason': f"${int(round(p)):,}/acre, ~{mult:.1f}x the median — possible non-arm's-length / family sale"})
        else:
            survivors.append(item)
    if not survivors:
        return (list(weighted), [])
    return (survivors, flagged)

def _apply_thin_sample_band_floor(ppa_low, ppa_high, weighted_ppa, n_valued):
    if not weighted_ppa or weighted_ppa <= 0:
        return (ppa_low, ppa_high)
    if not isinstance(n_valued, int) or n_valued <= 0:
        return (ppa_low, ppa_high)
    if n_valued <= 2:
        min_hw = _FMV_MIN_SPREAD_THIN
    elif n_valued <= 4:
        min_hw = _FMV_MIN_SPREAD_SMALL
    else:
        return (ppa_low, ppa_high)
    lo = min(ppa_low, weighted_ppa * (1.0 - min_hw))
    hi = max(ppa_high, weighted_ppa * (1.0 + min_hw))
    lo = max(lo, weighted_ppa * (1.0 - _FMV_MAX_SPREAD_FRAC))
    hi = min(hi, weighted_ppa * (1.0 + _FMV_MAX_SPREAD_FRAC))
    return (lo, hi)

def _confidence_tier(quality_n: int, total_n: int, radius_expanded: bool, status: str='sold') -> dict:
    _active = str(status).lower() == 'active'
    _comps_word = 'for-sale listings' if _active else 'sold comps'
    _sales_word = 'listings' if _active else 'sales'
    if quality_n >= 5:
        tier, reason = ('high', f'{quality_n} nearby like-size {_comps_word}')
    elif quality_n >= 3:
        tier, reason = ('medium', f'{quality_n} nearby like-size {_comps_word} ({total_n} total)')
    elif total_n == 0:
        tier, reason = ('low', f'no comparable {_sales_word} found')
    else:
        tier = 'low'
        reason = f'only {quality_n} of {total_n} nearby like-size {_comps_word} — the rest are farther out or different in size'
    return {'tier': tier, 'quality_comps': quality_n, 'total_comps': total_n, 'radius_expanded': bool(radius_expanded), 'reason': reason}

def compute_comp_analysis(comp_set: 'CompSet', anchor_acres: Optional[float]) -> Optional[dict]:
    comps = comp_set.valuation_comps if comp_set else []
    if not comps:
        return None
    quality_n = sum((1 for c in comps if _is_quality_comp(c, anchor_acres)))
    weighted = [(float(c.ppa), max(float(c.similarity_score or 0.0), 0.0), c) for c in comps if isinstance(c.ppa, (int, float)) and c.ppa > 0]
    if not weighted:
        return {'fmv': None, 'confidence': _confidence_tier(quality_n, len(comps), comp_set.radius_expanded, getattr(comp_set, 'status', 'sold')), 'flagged': [], 'small_sample': True}
    small_sample = len(weighted) < _MIN_COMPS_FOR_OUTLIER_FLAG
    survivor_items, flagged = _classify_ppa_outliers(weighted)
    val = [(p, wt) for p, wt, _ in survivor_items]
    val_ppas = sorted((p for p, _ in val))
    wsum = sum((wt for _, wt in val))
    weighted_ppa = sum((p * wt for p, wt in val)) / wsum if wsum > 0 else sum(val_ppas) / len(val_ppas)
    ppa_low_raw = _percentile(val_ppas, _FMV_BAND_LO_PCT)
    ppa_high_raw = _percentile(val_ppas, _FMV_BAND_HI_PCT)
    _lo_cap = weighted_ppa * (1.0 - _FMV_MAX_SPREAD_FRAC)
    _hi_cap = weighted_ppa * (1.0 + _FMV_MAX_SPREAD_FRAC)
    ppa_low = min(max(ppa_low_raw, _lo_cap), weighted_ppa)
    ppa_high = max(min(ppa_high_raw, _hi_cap), weighted_ppa)
    ppa_low, ppa_high = _apply_thin_sample_band_floor(ppa_low, ppa_high, weighted_ppa, len(val))
    if anchor_acres and anchor_acres > 0:
        fmv = {'mid': round(weighted_ppa * anchor_acres, 0), 'low': round(ppa_low * anchor_acres, 0), 'high': round(ppa_high * anchor_acres, 0), 'unit': 'total', 'weighted_ppa': round(weighted_ppa, 0), 'anchor_acres': round(float(anchor_acres), 2)}
    else:
        fmv = {'mid': round(weighted_ppa, 0), 'low': round(ppa_low, 0), 'high': round(ppa_high, 0), 'unit': 'per_acre', 'weighted_ppa': round(weighted_ppa, 0), 'anchor_acres': None}
    return {'fmv': fmv, 'confidence': _confidence_tier(quality_n, len(comps), comp_set.radius_expanded, getattr(comp_set, 'status', 'sold')), 'flagged': flagged, 'small_sample': small_sample, 'n_valued': len(val), 'n_excluded': len(flagged)}
_COUNTY_BAND = (0.5, 1.5)
_COUNTY_BAND_WIDENED = (0.35, 2.0)
_COUNTY_LADDER_DAYS: 'tuple[int, ...]' = (365, 730, 1095)
_COUNTY_FETCH_SIZE = 500
_NONARMS_PRICE_FLOOR = 1000
_MIN_RATIO_CUT_N = 3
_FIPS_PROBE_SIZE = 5
_FIPS_PROBE_RADIUS_MI = 25.0
_W_DIST_SCALE_MI = 25.0
_W_DIST_FLOOR = 0.1
_W_RECENCY_FLOOR = 0.3

def _county_acre_band(anchor_acres: float, widened: bool=False) -> 'tuple[float, float]':
    lo_x, hi_x = _COUNTY_BAND_WIDENED if widened else _COUNTY_BAND
    a = float(anchor_acres)
    return (round(a * lo_x, 4), round(a * hi_x, 4))

def _county_weight(comp: 'CompResult', anchor_acres: 'Optional[float]', window_days: int, now) -> float:
    if anchor_acres and comp.acres and (anchor_acres > 0) and (comp.acres > 0):
        ratio = comp.acres / anchor_acres
        if ratio < 1.0:
            ratio = 1.0 / ratio
        w_size = max(0.0, 1.0 - (ratio - 1.0) / 2.0)
    else:
        w_size = 0.5
    if comp.distance_mi is not None:
        w_dist = max(_W_DIST_FLOOR, 1.0 - float(comp.distance_mi) / _W_DIST_SCALE_MI)
    else:
        w_dist = _W_DIST_FLOOR
    w_rec = 0.5
    d = _parse_sale_date(comp.sale_date)
    if d is not None:
        age_days = max(0.0, (now - d).total_seconds() / 86400.0)
        w_rec = max(_W_RECENCY_FLOOR, 1.0 - age_days / max(float(window_days), 1.0))
    return round(w_size * w_dist * w_rec, 4)

def _classify_cut_outliers(comps: list) -> 'tuple[list, list[dict]]':
    if not comps:
        return ([], [])
    ppas = sorted((float(c.ppa) for c in comps if isinstance(c.ppa, (int, float)) and c.ppa > 0))
    med = _percentile(ppas, 0.5) if ppas else 0.0
    ratio_ok_n = len(ppas) >= _MIN_RATIO_CUT_N
    kept: list = []
    cut: list[dict] = []
    for c in comps:
        price = c.price if isinstance(c.price, (int, float)) else None
        ppa = float(c.ppa) if isinstance(c.ppa, (int, float)) and c.ppa > 0 else None
        reason = None
        if price is not None and price <= _NONARMS_PRICE_FLOOR:
            reason = f"${int(price):,} sale price — likely a family transfer / non-market deed, not an arm's-length sale"
        elif ratio_ok_n and ppa is not None and (med > 0) and (ppa >= _GROSS_RATIO_OUTLIER * med or ppa <= med / _GROSS_RATIO_OUTLIER):
            mult = ppa / med
            reason = f"${int(round(ppa)):,}/acre, ~{mult:.1f}x the county median — priced far off market (often family / non-arm's-length)"
        if reason:
            cut.append({'ppa': round(ppa, 0) if ppa is not None else None, 'address': c.address or c.propertyid or '(unknown)', 'mls_propertyid': getattr(c, 'mls_propertyid', None), 'reason': reason})
        else:
            kept.append(c)
    if not kept:
        return (list(comps), [])
    return (kept, cut)

def exclude_nonarms_priced_listing_hits(results, floor: float=_NONARMS_PRICE_FLOOR) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list) or not hits:
        return 0
    survivors: list = []
    excluded_values: list[float] = []
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        price = src.get('mls_price') if isinstance(src, dict) else None
        try:
            price_val = float(price) if price is not None else None
        except (TypeError, ValueError):
            price_val = None
        if price_val is not None and price_val <= floor:
            excluded_values.append(price_val)
            continue
        survivors.append(hit)
    if excluded_values:
        hits_block['hits'] = survivors
        results['_nonarms_price_floor_excluded'] = len(excluded_values)
        logger.warning('Non-arms-length price floor: excluded %d listing hit(s) with mls_price <= $%s. Values: %s', len(excluded_values), f'{floor:,.0f}', [f'${v:,.0f}' for v in excluded_values])
    exclude_ppa_area_mismatch_listing_hits(results)
    return len(excluded_values)
_PPA_AREA_MISMATCH_TOLERANCE = 0.25

def _resolved_listing_acres(source: dict) -> Optional[float]:
    if not isinstance(source, dict):
        return None
    for key in ('lotsizeacres', 'calc_acres', 'mls_lotsizeacres'):
        v = source.get(key)
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f > 0:
            return f
    return None

def exclude_ppa_area_mismatch_listing_hits(results) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list) or not hits:
        return 0
    survivors: list = []
    excluded_count = 0
    excluded_examples: list[str] = []
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        if not isinstance(src, dict):
            survivors.append(hit)
            continue
        stored_ppa = src.get('mls_priceperacre')
        try:
            stored_ppa_val = float(stored_ppa) if stored_ppa is not None else None
        except (TypeError, ValueError):
            stored_ppa_val = None
        if stored_ppa_val is None or stored_ppa_val <= 0:
            survivors.append(hit)
            continue
        price = src.get('mls_price')
        try:
            price_val = float(price) if price is not None else None
        except (TypeError, ValueError):
            price_val = None
        acres_val = _resolved_listing_acres(src)
        if price_val is None or price_val <= 0 or (not acres_val):
            survivors.append(hit)
            continue
        recomputed_ppa = price_val / acres_val
        if recomputed_ppa <= 0:
            survivors.append(hit)
            continue
        disagreement = abs(stored_ppa_val - recomputed_ppa) / recomputed_ppa
        if disagreement > _PPA_AREA_MISMATCH_TOLERANCE:
            excluded_count += 1
            if len(excluded_examples) < 5:
                excluded_examples.append(f"{src.get('address') or '(no address)'}: stored=${stored_ppa_val:,.2f}/ac vs recomputed=${recomputed_ppa:,.2f}/ac ({disagreement * 100:.0f}% disagreement, resolved_acres={acres_val})")
            continue
        survivors.append(hit)
    if not excluded_count:
        return 0
    hits_block['hits'] = survivors
    results['_ppa_area_mismatch_excluded'] = excluded_count
    logger.warning('PPA/area mismatch: excluded %d listing hit(s) whose stored mls_priceperacre disagreed with price/resolved-acres by >%d%%. Examples: %s', excluded_count, int(_PPA_AREA_MISMATCH_TOLERANCE * 100), excluded_examples)
    return excluded_count

def ppa_range_from_dsl(dsl) -> Optional[dict]:
    if not isinstance(dsl, dict):
        return None
    found: dict = {}

    def _walk(node, negated: bool):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == 'must_not':
                    _walk(v, True)
                    continue
                if k == 'range' and isinstance(v, dict) and (not negated):
                    for field in ('mls_priceperacre', 'mls_priceperacre.keyword'):
                        bounds = v.get(field)
                        if isinstance(bounds, dict):
                            for op in ('lt', 'lte', 'gt', 'gte'):
                                if isinstance(bounds.get(op), (int, float)):
                                    found[op] = float(bounds[op])
                _walk(v, negated)
        elif isinstance(node, list):
            for it in node:
                _walk(it, negated)
    _walk(dsl.get('query'), False)
    return found or None

def _violates_ppa_range(value: float, bounds: dict) -> bool:
    if 'lt' in bounds and (not value < bounds['lt']):
        return True
    if 'lte' in bounds and (not value <= bounds['lte']):
        return True
    if 'gt' in bounds and (not value > bounds['gt']):
        return True
    if 'gte' in bounds and (not value >= bounds['gte']):
        return True
    return False

def exclude_ppa_range_violating_listing_hits(results, dsl) -> int:
    bounds = ppa_range_from_dsl(dsl)
    if not bounds or not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list) or not hits:
        return 0
    survivors: list = []
    excluded_count = 0
    examples: list[str] = []
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        if not isinstance(src, dict):
            survivors.append(hit)
            continue
        price = src.get('mls_price')
        try:
            price_val = float(price) if price is not None else None
        except (TypeError, ValueError):
            price_val = None
        acres_val = _resolved_listing_acres(src)
        if not price_val or price_val <= 0 or (not acres_val) or (acres_val <= 0):
            survivors.append(hit)
            continue
        shown = price_val / acres_val
        if _violates_ppa_range(shown, bounds):
            excluded_count += 1
            if len(examples) < 5:
                examples.append(f"{src.get('address') or '(no address)'}: shown ${shown:,.0f}/ac vs asked {bounds}")
            continue
        survivors.append(hit)
    if not excluded_count:
        return 0
    hits_block['hits'] = survivors
    results['_ppa_range_violation_excluded'] = excluded_count
    results['_ppa_range_violation_bounds'] = dict(bounds)
    logger.warning("PPA range violation: excluded %d listing hit(s) whose DISPLAYED $/acre broke the user's stated bounds %s (ES filtered the stored mls_priceperacre; the table shows price/resolved-acres). Examples: %s", excluded_count, bounds, examples)
    return excluded_count
_INACTIVE_SUBSTATUS_VALUES = frozenset({'listing removed', 'delisted', 'sold (mls)', 'sold (public records)', 'rental removed', 'listed for rent'})

def exclude_inactive_substatus_listing_hits(results) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list) or not hits:
        return 0
    survivors: list = []
    excluded_examples: list[str] = []
    excluded_count = 0
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        if not isinstance(src, dict):
            survivors.append(hit)
            continue
        status = str(src.get('mls_status') or '').strip().lower()
        sub = str(src.get('mls_status_sub') or '').strip().lower()
        if status == 'active' and sub in _INACTIVE_SUBSTATUS_VALUES:
            excluded_count += 1
            if len(excluded_examples) < 5:
                excluded_examples.append(f"{src.get('address') or '(no address)'}: mls_status_sub={src.get('mls_status_sub')!r}")
            continue
        survivors.append(hit)
    if not excluded_count:
        return 0
    hits_block['hits'] = survivors
    results['_inactive_substatus_excluded'] = excluded_count
    logger.warning('Inactive-substatus filter: excluded %d listing hit(s) tagged mls_status=active but mls_status_sub indicates otherwise. Examples: %s', excluded_count, excluded_examples)
    return excluded_count
_LEASE_ONLY_ADDRESS_RE = re.compile('\\(\\s*[^)]*\\blease\\b[^)]*\\)|-\\s*lease\\b', re.IGNORECASE)

def exclude_lease_only_listing_hits(results) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list) or not hits:
        return 0
    survivors: list = []
    excluded_examples: list[str] = []
    excluded_count = 0
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        address = src.get('address') if isinstance(src, dict) else None
        if isinstance(address, str) and _LEASE_ONLY_ADDRESS_RE.search(address):
            excluded_count += 1
            if len(excluded_examples) < 5:
                excluded_examples.append(address)
            continue
        survivors.append(hit)
    if not excluded_count:
        return 0
    hits_block['hits'] = survivors
    results['_lease_only_excluded'] = excluded_count
    logger.warning('Lease-only address filter: excluded %d listing hit(s) whose address is annotated as a lease, not a sale. Examples: %s', excluded_count, excluded_examples)
    return excluded_count
_MATCH_WEAK_BEST = 0.3
from services.render_format import street_address_label as _street_address_label

def _strip_placeholder_house_number(addr):
    return _street_address_label(addr)

def _best_similarity(comps: list) -> 'Optional[float]':
    vals = [float(getattr(c, 'similarity_score', 0) or 0) for c in comps or []]
    vals = [v for v in vals if v > 0]
    return max(vals) if vals else None

def _confidence_score(n_kept: int, *, window_used_days: 'Optional[int]', band_widened: bool, dispersion_cv: 'Optional[float]', anchor_approx: bool, truncated: bool, status: str='sold', window_explicit: bool=False, scope_phrase: str='in the county', best_similarity: 'Optional[float]'=None) -> 'tuple[int, str, list[str]]':
    _active = str(status).lower() == 'active'
    _noun = 'like-size for-sale listings' if _active else 'like-size sold comps'
    if n_kept >= 8:
        score = 90
    elif n_kept >= 5:
        score = 80
    elif n_kept == 4:
        score = 70
    elif n_kept == 3:
        score = 55
    else:
        score = 40
    reasons: list[str] = [f'{n_kept} {_noun} {scope_phrase}']
    if window_used_days and window_used_days > 365:
        months = round(window_used_days / 30.4)
        if window_explicit:
            reasons.append(f'using your requested {months}-month window')
        else:
            pen = 8 if window_used_days <= 730 else 15
            score -= pen
            reasons.append(f'window extended to {months} months to find enough comps')
    if band_widened:
        score -= 10
        reasons.append('size band widened beyond ±50% — closest available sizes')
    if dispersion_cv is not None:
        if dispersion_cv > 0.6:
            score -= 20
            reasons.append('sale prices vary widely across the set')
        elif dispersion_cv > 0.35:
            score -= 10
            reasons.append('moderate price spread across the set')
    if anchor_approx:
        score -= 10
        reasons.append('subject size approximated from the nearest parcel (map pin)')
    if truncated:
        score -= 10
        reasons.append('large market — comp pool sampled to the closest 500')
    if isinstance(best_similarity, (int, float)) and 0 < best_similarity < _MATCH_WEAK_BEST:
        score -= 20
        reasons.append(f'no closely-comparable parcels — the best match is only {round(best_similarity * 100)}%')
    score = max(10, min(95, score))
    tier = 'high' if score >= 75 else 'medium' if score >= 50 else 'low'
    return (score, tier, reasons)

def _build_county_comps_dsl(anchor: 'ResolvedAnchor', *, fips: 'Optional[str]'=None, radius_mi: 'Optional[float]'=None, filters: dict, time_window_days: 'Optional[int]', size: int, status: str, anchor_acres: 'Optional[float]', comp_acre_min: 'Optional[float]'=None, comp_acre_max: 'Optional[float]'=None) -> dict:
    from services.fips_lookup import pad_fips
    _status = 'active' if str(status).lower() == 'active' else 'sold'
    if radius_mi is not None:
        _container = {'geo_distance': {'distance': f'{radius_mi}mi', 'location': {'lat': anchor.lat, 'lon': anchor.lon}}}
    else:
        _container = {'term': {'fips': pad_fips(fips)}}
    filter_clauses: list[dict] = [{'term': {'mls_status': _status}}, {'term': {'mls_hometype.keyword': 'Land'}}, _container, {'exists': {'field': 'location'}}, {'exists': {'field': 'mls_price'}}]
    if _status == 'sold' and time_window_days is not None and (time_window_days > 0):
        filter_clauses.append({'range': {'mls_lastsolddate': {'gte': f'now-{time_window_days}d/d'}}})
    if anchor_acres is not None and anchor_acres > 0:
        _lo, _hi = (anchor_acres / 3.0, anchor_acres * 3.0)
        if comp_acre_min is not None:
            _lo = min(_lo, comp_acre_min)
        if comp_acre_max is not None:
            _hi = max(_hi, comp_acre_max)
        filter_clauses.append({'bool': {'minimum_should_match': 1, 'should': [{'range': {_f: {'gte': round(_lo, 4), 'lte': round(_hi, 4)}}} for _f in ('mls_lotsizeacres', 'lotsizeacres', 'calc_acres')]}})
    elif comp_acre_min is not None or comp_acre_max is not None:
        _rng: dict = {}
        if comp_acre_min is not None:
            _rng['gte'] = round(comp_acre_min, 4)
        if comp_acre_max is not None:
            _rng['lte'] = round(comp_acre_max, 4)
        filter_clauses.append({'bool': {'minimum_should_match': 1, 'should': [{'range': {_f: _rng}} for _f in ('mls_lotsizeacres', 'lotsizeacres', 'calc_acres')]}})
    if isinstance(filters, dict):
        for key, val in filters.items():
            if isinstance(val, dict):
                filter_clauses.append({key: val})
            elif isinstance(val, list):
                filter_clauses.append({'terms': {key: val}})
            elif val is not None:
                filter_clauses.append({'term': {key: val}})
    must_not_clauses: list[dict] = []
    anchor_source = anchor.source or {}
    anchor_pid = anchor_source.get('propertyid')
    if anchor_pid is not None:
        must_not_clauses.append({'term': {'propertyid': anchor_pid}})
    bool_query: dict = {'filter': filter_clauses}
    if must_not_clauses:
        bool_query['must_not'] = must_not_clauses
    dsl: dict = {'size': size, 'track_total_hits': True, 'query': {'bool': bool_query}, '_source': True}
    if anchor.lat is not None and anchor.lon is not None:
        dsl['sort'] = [{'_geo_distance': {'location': {'lat': anchor.lat, 'lon': anchor.lon}, 'order': 'asc', 'unit': 'mi', 'distance_type': 'arc'}}]
    return dsl

async def _resolve_county_context(anchor: 'ResolvedAnchor', es_service) -> 'tuple[Optional[str], Optional[float]]':
    from services.fips_lookup import pad_fips
    src = anchor.source if isinstance(anchor.source, dict) else {}
    own = src.get('fips')
    if own is not None and str(own).strip():
        return (str(pad_fips(own)), None)
    if anchor.lat is None or anchor.lon is None:
        return (None, None)
    dsl = {'size': _FIPS_PROBE_SIZE, '_source': ['mls_lotsizeacres', 'lotsizeacres', 'calc_acres', 'fips'], 'query': {'bool': {'filter': [{'term': {'mls_status': 'sold'}}, {'term': {'mls_hometype.keyword': 'Land'}}, {'exists': {'field': 'fips'}}, {'geo_distance': {'distance': f'{_FIPS_PROBE_RADIUS_MI}mi', 'location': {'lat': anchor.lat, 'lon': anchor.lon}}}]}}, 'sort': [{'_geo_distance': {'location': {'lat': anchor.lat, 'lon': anchor.lon}, 'order': 'asc', 'unit': 'mi', 'distance_type': 'arc'}}]}
    try:
        result = await es_service.execute_query(dsl, timeout=10)
    except Exception as e:
        logger.warning('county-engine fips probe failed: %s', e)
        return (None, None)
    hits = (result.get('hits') or {}).get('hits') or []
    votes: dict = {}
    probe_acres = None
    for h in hits:
        s = h.get('_source') or {}
        f = s.get('fips')
        if f is not None and str(f).strip():
            k = str(pad_fips(f))
            votes[k] = votes.get(k, 0) + 1
        if probe_acres is None:
            probe_acres = _extract_acres(s)
    if not votes:
        return (None, probe_acres)
    fips = max(votes.items(), key=lambda kv: kv[1])[0]
    return (fips, probe_acres)

def _parse_sale_date(sd):
    from datetime import datetime, timezone
    if sd is None:
        return None
    if isinstance(sd, (int, float)):
        ts = float(sd)
        if ts <= 0:
            return None
        if ts > 100000000000.0:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(sd).strip()[:10]
    if not s:
        return None
    try:
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None

def _window_cutoff(window_days: int, now):
    from datetime import timedelta
    return now - timedelta(days=window_days)

def _in_window(comp: 'CompResult', cutoff) -> bool:
    if cutoff is None:
        return True
    d = _parse_sale_date(comp.sale_date)
    return d is not None and d >= cutoff

def _compute_comp_analysis_county(kept: list, cut: 'list[dict]', *, anchor_acres: 'Optional[float]', anchor_approx: bool, window_used_days: 'Optional[int]', band_widened: bool, truncated: bool, status: str, window_explicit: bool=False, scope_phrase: str='in the county') -> 'Optional[dict]':
    if not kept and (not cut):
        return None
    weighted = [(float(c.ppa), max(float(c.similarity_score or 0.0), 0.0), c) for c in kept if isinstance(c.ppa, (int, float)) and c.ppa > 0]
    n_kept = len(kept)
    if not weighted:
        score, tier, reasons = _confidence_score(0, window_used_days=window_used_days, band_widened=band_widened, dispersion_cv=None, anchor_approx=anchor_approx, truncated=truncated, status=status, window_explicit=window_explicit, scope_phrase=scope_phrase, best_similarity=_best_similarity(kept))
        return {'fmv': None, 'confidence': {'tier': tier, 'score': score, 'reasons': reasons, 'quality_comps': 0, 'total_comps': n_kept, 'radius_expanded': False, 'reason': '; '.join(reasons)}, 'flagged': [], 'cut': cut, 'small_sample': True, 'n_valued': 0, 'n_excluded': len(cut), 'window_used_days': window_used_days, 'band_widened': band_widened}
    small_sample = len(weighted) < _MIN_COMPS_FOR_OUTLIER_FLAG
    survivor_items, flagged = _classify_ppa_outliers(weighted)
    val = [(p, wt) for p, wt, _ in survivor_items]
    val_ppas = sorted((p for p, _ in val))
    wsum = sum((wt for _, wt in val))
    weighted_ppa = sum((p * wt for p, wt in val)) / wsum if wsum > 0 else sum(val_ppas) / len(val_ppas)
    ppa_low_raw = _percentile(val_ppas, _FMV_BAND_LO_PCT)
    ppa_high_raw = _percentile(val_ppas, _FMV_BAND_HI_PCT)
    _lo_cap = weighted_ppa * (1.0 - _FMV_MAX_SPREAD_FRAC)
    _hi_cap = weighted_ppa * (1.0 + _FMV_MAX_SPREAD_FRAC)
    ppa_low = min(max(ppa_low_raw, _lo_cap), weighted_ppa)
    ppa_high = max(min(ppa_high_raw, _hi_cap), weighted_ppa)
    ppa_low, ppa_high = _apply_thin_sample_band_floor(ppa_low, ppa_high, weighted_ppa, len(val))
    if anchor_acres and anchor_acres > 0:
        fmv = {'mid': round(weighted_ppa * anchor_acres, 0), 'low': round(ppa_low * anchor_acres, 0), 'high': round(ppa_high * anchor_acres, 0), 'unit': 'total', 'weighted_ppa': round(weighted_ppa, 0), 'anchor_acres': round(float(anchor_acres), 2)}
    else:
        fmv = {'mid': round(weighted_ppa, 0), 'low': round(ppa_low, 0), 'high': round(ppa_high, 0), 'unit': 'per_acre', 'weighted_ppa': round(weighted_ppa, 0), 'anchor_acres': None}
    med = _percentile(val_ppas, 0.5)
    mad = _percentile(sorted((abs(p - med) for p in val_ppas)), 0.5)
    cv = mad / med if med > 0 else None
    n_valued = len(val)
    score, tier, reasons = _confidence_score(n_valued, window_used_days=window_used_days, band_widened=band_widened, dispersion_cv=cv, anchor_approx=anchor_approx, truncated=truncated, status=status, window_explicit=window_explicit, scope_phrase=scope_phrase, best_similarity=_best_similarity(kept))
    return {'fmv': fmv, 'confidence': {'tier': tier, 'score': score, 'reasons': reasons, 'quality_comps': n_valued, 'total_comps': n_kept, 'radius_expanded': False, 'reason': '; '.join(reasons)}, 'flagged': flagged, 'cut': cut, 'small_sample': small_sample, 'n_valued': n_valued, 'n_excluded': len(flagged) + len(cut), 'window_used_days': window_used_days, 'band_widened': band_widened}

async def _find_comps_county(anchor: 'ResolvedAnchor', *, fips: 'Optional[str]'=None, radius_mi: 'Optional[float]'=None, filters: 'Optional[dict]', time_window_days: 'Optional[int]', window_explicit: bool, min_comps: int, max_comps: 'Optional[int]', valuation_floor: int, es_service, status: str, anchor_acres: 'Optional[float]', anchor_acres_approx: bool, comp_acre_min: 'Optional[float]'=None, comp_acre_max: 'Optional[float]'=None) -> 'Optional[CompSet]':
    from datetime import datetime, timezone
    _status = 'active' if str(status).lower() == 'active' else 'sold'
    is_active = _status == 'active'
    _radius_mode = radius_mi is not None
    _scope_phrase = f'within {float(radius_mi):g} miles' if _radius_mode else 'in the county'
    if is_active:
        fetch_window = None
    elif window_explicit:
        fetch_window = time_window_days
    else:
        fetch_window = max(_COUNTY_LADDER_DAYS)
    dsl = _build_county_comps_dsl(anchor, fips=fips, radius_mi=radius_mi, filters=filters or {}, time_window_days=fetch_window, size=_COUNTY_FETCH_SIZE, status=_status, anchor_acres=anchor_acres, comp_acre_min=comp_acre_min, comp_acre_max=comp_acre_max)
    try:
        result = await es_service.execute_query(dsl, timeout=15)
    except Exception as e:
        _scope_log = f'radius={radius_mi}mi' if _radius_mode else f'fips={fips}'
        logger.warning('scored-engine fetch failed for %s: %s', _scope_log, e)
        raise GeoDistanceQueryError(f'ES comps query failed for {_scope_log}: {e}') from e
    hits = (result.get('hits') or {}).get('hits') or []
    total_matched, total_relation = _extract_total_hits(result)
    if not is_active and (not window_explicit) and (total_matched is not None) and (total_matched > len(hits)) and (fetch_window != _COUNTY_LADDER_DAYS[0]):
        _narrow = _build_county_comps_dsl(anchor, fips=fips, radius_mi=radius_mi, filters=filters or {}, time_window_days=_COUNTY_LADDER_DAYS[0], size=_COUNTY_FETCH_SIZE, status=_status, anchor_acres=anchor_acres, comp_acre_min=comp_acre_min, comp_acre_max=comp_acre_max)
        try:
            _n_result = await es_service.execute_query(_narrow, timeout=15)
            _n_hits = (_n_result.get('hits') or {}).get('hits') or []
            _n_total, _n_relation = _extract_total_hits(_n_result)
            if _n_hits and _n_total is not None and (_n_total <= len(_n_hits)):
                logger.info('county comps: wide %dd fetch truncated (%s of %s) — re-fetched at the %dd rung and got a COMPLETE pool of %d; the 12-month rung is now exact instead of a nearest-%d sample', fetch_window, len(hits), total_matched, _COUNTY_LADDER_DAYS[0], _n_total, _COUNTY_FETCH_SIZE)
                result, hits = (_n_result, _n_hits)
                total_matched, total_relation = (_n_total, _n_relation)
                fetch_window = _COUNTY_LADDER_DAYS[0]
            else:
                logger.warning('county comps: %dd rung ALSO truncated (%s of %s) — keeping the wide fetch; counts are lower bounds and confidence is docked', _COUNTY_LADDER_DAYS[0], len(_n_hits), _n_total)
        except Exception as e:
            logger.warning('county comps narrow re-fetch failed (%s) — keeping wide', e)
    if not hits:
        if _radius_mode:
            return CompSet(anchor=anchor, comps=[], radius_initial=float(radius_mi), radius_used=float(radius_mi), radius_expanded=False, filters=dict(filters or {}), time_window_days=time_window_days, status=_status, valuation_radius=None, display_limit=max_comps if max_comps and max_comps > 0 else None, total_matched=0, total_relation='eq', anchor_acres=anchor_acres, anchor_acres_approx=anchor_acres_approx, comp_engine='radius', comp_acre_constraint={k: v for k, v in (('min', comp_acre_min), ('max', comp_acre_max)) if v is not None} or None)
        return None
    comps_all = _hits_to_comps(hits, anchor=anchor, radius_mi=_W_DIST_SCALE_MI, anchor_acres=anchor_acres, status=_status)
    comps_all = _dedupe_exact_comps(comps_all)
    truncated = bool(total_matched is not None and total_matched > len(hits))
    from dataclasses import replace as _dc_replace
    _now = datetime.now(timezone.utc)
    _recency_window = time_window_days if window_explicit and time_window_days else 365
    comps_all = [_dc_replace(c, similarity_score=_county_weight(c, anchor_acres, _recency_window, _now)) for c in comps_all]
    target = max(valuation_floor, min_comps)
    month_rungs: 'list[Optional[int]]' = [fetch_window] if is_active or window_explicit else [d for d in _COUNTY_LADDER_DAYS]
    _has_band = bool(anchor_acres and anchor_acres > 0)
    rung_plan: 'list[tuple[Optional[int], Optional[bool]]]' = [(w, False if _has_band else None) for w in month_rungs]
    if _has_band:
        rung_plan.append((month_rungs[-1], True))
    chosen = None
    rungs_tried: list[str] = []
    for w, widened in rung_plan:
        cutoff = None if w is None or is_active else _window_cutoff(w, _now)
        subset = [c for c in comps_all if _in_window(c, cutoff)]
        if widened is None:
            _lo_band, _hi_band = (None, None)
        else:
            _lo_band, _hi_band = _county_acre_band(anchor_acres, widened=widened)
        if comp_acre_min is not None or comp_acre_max is not None:
            if comp_acre_min is not None and comp_acre_max is not None:
                _lo_band, _hi_band = (comp_acre_min, comp_acre_max)
            elif _lo_band is None:
                _lo_band = comp_acre_min if comp_acre_min is not None else 0.0
                _hi_band = comp_acre_max if comp_acre_max is not None else float('inf')
            else:
                _lo2 = max(_lo_band, comp_acre_min) if comp_acre_min is not None else _lo_band
                _hi2 = min(_hi_band, comp_acre_max) if comp_acre_max is not None else _hi_band
                if _lo2 <= _hi2:
                    _lo_band, _hi_band = (_lo2, _hi2)
                else:
                    _lo_band = comp_acre_min if comp_acre_min is not None else 0.0
                    _hi_band = comp_acre_max if comp_acre_max is not None else float('inf')
        if _lo_band is None:
            in_band = subset
            _applied_band = None
        else:
            in_band = [c for c in subset if c.acres is not None and _lo_band <= float(c.acres) <= _hi_band]
            _applied_band = (_lo_band, _hi_band)
        if is_active:
            kept, cut = (in_band, [])
        else:
            kept, cut = _classify_cut_outliers(in_band)
        label = ('all-time' if w is None else f'{round(w / 30.4)}mo') + ('+wide-band' if widened else '')
        rungs_tried.append(label)
        chosen = (kept, cut, w, bool(widened), list(rungs_tried), _applied_band)
        if len(kept) >= target:
            break
    kept, cut, window_used, band_widened, rungs, applied_band = chosen
    logger.info('county-engine fips=%s status=%s: %d fetched (%s%s total), %d kept / %d cut at rung=%s target=%d%s', fips, _status, len(comps_all), total_matched if total_matched is not None else '?', '+' if truncated else '', len(kept), len(cut), rungs[-1] if rungs else '-', target, ' TRUNCATED' if truncated else '')
    kept_ranked = sorted(kept, key=lambda c: c.similarity_score or 0.0, reverse=True)
    cut_keys = {_comp_id_key(d) or _comp_addr_key(d) for d in cut if isinstance(d, dict)}
    cut_keys.discard(('addr', None))
    cut_keys.discard(('addr', '(unknown)'))
    _kept_ids = {id(c) for c in kept_ranked}
    cut_comps = [c for c in comps_all if id(c) not in _kept_ids and _comp_is_excluded(c, cut_keys)]
    comps = kept_ranked + cut_comps
    kept_total = len(kept)
    relation = 'gte' if truncated else 'eq'
    cs = CompSet(anchor=anchor, comps=comps, radius_initial=float(radius_mi) if _radius_mode else 0.0, radius_used=float(radius_mi) if _radius_mode else 0.0, radius_expanded=False, filters=dict(filters or {}), time_window_days=time_window_days, status=_status, valuation_radius=None, display_limit=max_comps if max_comps and max_comps > 0 else None, total_matched=kept_total, total_relation=relation, anchor_acres=anchor_acres, anchor_acres_approx=anchor_acres_approx, county_fips=None if _radius_mode else fips, window_used_days=window_used, ladder_rungs=rungs, comp_engine='radius' if _radius_mode else 'county', applied_acre_band=applied_band, comp_acre_constraint={k: v for k, v in (('min', comp_acre_min), ('max', comp_acre_max)) if v is not None} or None)
    cs.inverse_comp = compute_inverse_comp(cs)
    cs.comp_analysis = _compute_comp_analysis_county(kept_ranked, cut, anchor_acres=anchor_acres, anchor_approx=anchor_acres_approx, window_used_days=window_used, band_widened=band_widened, truncated=truncated, status=_status, window_explicit=window_explicit, scope_phrase=_scope_phrase)
    return cs

def build_comp_export_payload(comp_set: 'CompSet') -> dict:
    from services.table_renderer import render_comp_table
    _CSV_CAP = 100
    export_comps = _sort_for_display(((comp_set.comps if comp_set else []) or [])[:_CSV_CAP])
    anchor = comp_set.anchor if comp_set else None
    anchor_source = getattr(anchor, 'source', None) or {} if anchor else {}
    state_hint = anchor_source.get('state')
    spec = render_comp_table(export_comps, start_index=0, end_index=len(export_comps), state_hint=state_hint)
    analysis = comp_set.comp_analysis or {}
    flagged_keys = set()
    for _bucket in ('flagged', 'cut'):
        for _f in analysis.get(_bucket) or []:
            if isinstance(_f, dict):
                flagged_keys.add(_comp_id_key(_f) or _comp_addr_key(_f))
    flagged_keys.discard(('addr', None))
    flagged_keys.discard(('addr', '(unknown)'))
    flagged = [_comp_is_excluded(c, flagged_keys) for c in export_comps]
    fmv = analysis.get('fmv') or {}
    confidence = analysis.get('confidence') or {}
    _county_fips = getattr(comp_set, 'county_fips', None) if comp_set else None
    _window_used = getattr(comp_set, 'window_used_days', None) if comp_set else None
    fmv_summary = {'low': fmv.get('low'), 'mid': fmv.get('mid'), 'high': fmv.get('high'), 'unit': fmv.get('unit'), 'weighted_ppa': fmv.get('weighted_ppa'), 'anchor_acres': fmv.get('anchor_acres'), 'acreage_banded': fmv.get('anchor_acres') is not None, 'n_valued': analysis.get('n_valued'), 'n_excluded': analysis.get('n_excluded'), 'valuation_radius': comp_set.valuation_radius if comp_set else None, 'confidence': confidence.get('tier'), 'confidence_score': confidence.get('score'), 'comp_scope_county': _county_fips, 'window_months': round(_window_used / 30.4) if _window_used else None}
    return {'_comp_set': True, 'fmv_summary': fmv_summary, 'headers': list(spec.headers), 'rows': [list(r) for r in spec.rows], 'flagged': flagged, 'anchor_apn': anchor_source.get('apn')}

def _comp_acre_band(anchor_acres: float) -> 'tuple[float, float]':
    a = anchor_acres
    if a < 5:
        ratio = _COMP_ACRE_BAND_RATIO
    elif a < 20:
        ratio = 2.5
    else:
        ratio = 2.0
    return (round(a / ratio, 4), round(a * ratio, 4))
_RESIDENTIAL_LOT_MAX_ACRES = 0.5
_RESIDENTIAL_PPA_ALERT = 150000.0

def _residential_lot_caveat(anchor_acres: Optional[float], comp_set: 'Optional[CompSet]'=None) -> str:
    tiny = anchor_acres is not None and anchor_acres > 0 and (anchor_acres < _RESIDENTIAL_LOT_MAX_ACRES)
    ppa = None
    if comp_set is not None and getattr(comp_set, 'comp_analysis', None):
        ppa = ((comp_set.comp_analysis or {}).get('fmv') or {}).get('weighted_ppa')
    pricey = isinstance(ppa, (int, float)) and ppa > _RESIDENTIAL_PPA_ALERT
    if not (tiny or pricey):
        return ''
    if tiny:
        return f' **Heads up:** at ~{anchor_acres:g} acres this is a residential-size lot, not raw land — the comps reflect lot value, so read the estimate as a lot price, not a $/acre land value.'
    return ' **Heads up:** the comps run at an unusually high $/acre for land — double-check the subject is raw land, not an improved or in-town parcel.'

def comp_disclosure_line(anchor_acres: Optional[float], *, banded: bool, approx: bool, comp_set: 'Optional[CompSet]'=None) -> str:
    _engine = getattr(comp_set, 'comp_engine', None) if comp_set is not None else None
    if _engine is None and comp_set is not None and getattr(comp_set, 'county_fips', None):
        _engine = 'county'
    _new = _engine in ('county', 'radius')
    if banded and anchor_acres and (anchor_acres > 0):
        _res_caveat = _residential_lot_caveat(anchor_acres, comp_set)
        if _new:
            _widened = bool((comp_set.comp_analysis or {}).get('band_widened')) if comp_set.comp_analysis else False
            _applied = getattr(comp_set, 'applied_acre_band', None) if comp_set is not None else None
            if _applied is not None:
                lo, hi = _applied
            else:
                lo, hi = _county_acre_band(float(anchor_acres), widened=_widened)
            lo = round(lo, 1)
            hi = hi if hi == float('inf') else round(hi, 1)
            _subj = round(float(anchor_acres), 1)
        else:
            lo, hi = _comp_acre_band(float(anchor_acres))
            _subj = float(anchor_acres)
        _override = getattr(comp_set, 'anchor_acres_stated_override', None) if comp_set is not None else None
        if _override and (not approx):
            basis = f'sized to your stated ~{_subj:g} acres (the record for this APN shows {_override[1]:g} ac)'
        elif approx:
            basis = f'sized to the nearest parcel (~{_subj:g} acres, this is a map pin)'
        else:
            basis = f'sized to your ~{_subj:g}-acre subject'
        if _new:
            _w = getattr(comp_set, 'window_used_days', None)
            _req = getattr(comp_set, 'time_window_days', None)
            _win = ''
            if _w:
                months = round(_w / 30.4)
                _win = f', sold in the last {months} months'
                if _req and _w > _req:
                    _win += ' (window extended to find enough like-size sales)'
            _wide_note = ' (band widened to the closest available sizes)' if _widened else ''
            _noun = 'for-sale listings' if str(getattr(comp_set, 'status', 'sold')).lower() == 'active' else 'sold parcels'
            if _engine == 'radius':
                _r = getattr(comp_set, 'radius_used', 0) or 0
                _scope = f'{_noun} within {round(float(_r))} miles'
            else:
                _scope = f'same-county {_noun}'
            if hi == float('inf'):
                _band_txt = f'{lo:g}+ acres'
            elif lo <= 0:
                _band_txt = f'under {hi:g} acres'
            else:
                _band_txt = f'{lo:g}–{hi:g} acres'
            return f'**Why these comps:** {_scope}, {_band_txt}{_wide_note}, {basis}{_win}. Closer and more like-size sales weigh more.{_res_caveat}'
        return f'**Why these comps:** like-kind sold parcels, {lo:g}–{hi:g} acres, {basis}.{_res_caveat}'
    return "**Note:** I couldn't confirm this property's acreage, so these comps aren't size-matched and may differ in lot size — weigh the per-acre ($/acre) figures more than the totals."

def _build_geo_distance_dsl(*, anchor: ResolvedAnchor, radius_mi: float, filters: dict, time_window_days: Optional[int], size: int, status: str='sold', anchor_acres: Optional[float]=None) -> dict:
    distance_str = f'{radius_mi}mi'
    _status = 'active' if str(status).lower() == 'active' else 'sold'
    filter_clauses: list[dict] = [{'term': {'mls_status': _status}}, {'term': {'mls_hometype.keyword': 'Land'}}, {'exists': {'field': 'location'}}, {'exists': {'field': 'mls_price'}}, {'geo_distance': {'distance': distance_str, 'location': {'lat': anchor.lat, 'lon': anchor.lon}}}]
    if _status == 'sold' and time_window_days is not None and (time_window_days > 0):
        filter_clauses.append({'range': {'mls_lastsolddate': {'gte': f'now-{time_window_days}d/d'}}})
    if anchor_acres is not None and anchor_acres > 0:
        _band_lo, _band_hi = _comp_acre_band(anchor_acres)
        filter_clauses.append({'bool': {'minimum_should_match': 1, 'should': [{'range': {_f: {'gte': _band_lo, 'lte': _band_hi}}} for _f in ('mls_lotsizeacres', 'lotsizeacres', 'calc_acres')]}})
    if isinstance(filters, dict):
        for key, val in filters.items():
            if isinstance(val, dict):
                filter_clauses.append({key: val})
            elif isinstance(val, list):
                filter_clauses.append({'terms': {key: val}})
            elif val is not None:
                filter_clauses.append({'term': {key: val}})
    must_not_clauses: list[dict] = []
    anchor_source = anchor.source or {}
    anchor_pid = anchor_source.get('propertyid')
    if anchor_pid is not None:
        must_not_clauses.append({'term': {'propertyid': anchor_pid}})
    bool_query: dict = {'filter': filter_clauses}
    if must_not_clauses:
        bool_query['must_not'] = must_not_clauses
    return {'size': size, 'track_total_hits': True, 'query': {'bool': bool_query}, '_source': True, 'sort': [{'_geo_distance': {'location': {'lat': anchor.lat, 'lon': anchor.lon}, 'order': 'asc', 'unit': 'mi', 'distance_type': 'arc'}}]}

def _extract_acres(source: dict) -> Optional[float]:
    for k in ('lotsizeacres', 'calc_acres', 'mls_lotsizeacres'):
        v = source.get(k)
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                continue
    return None
_ANCHOR_ACRES_PROBE_RADIUS_MI = 5.0
_SELF_EXCLUDE_MI = 0.005

async def _recover_anchor_acres(anchor: 'ResolvedAnchor', es_service) -> Optional[float]:
    if anchor is None or anchor.lat is None or anchor.lon is None:
        return None
    _loc = {'lat': anchor.lat, 'lon': anchor.lon}
    probe = {'size': 1, 'track_total_hits': False, '_source': ['mls_lotsizeacres', 'lotsizeacres', 'calc_acres'], 'query': {'bool': {'filter': [{'term': {'mls_hometype.keyword': 'Land'}}, {'exists': {'field': 'location'}}, {'bool': {'minimum_should_match': 1, 'should': [{'exists': {'field': _f}} for _f in ('mls_lotsizeacres', 'lotsizeacres', 'calc_acres')]}}, {'geo_distance': {'distance': f'{_ANCHOR_ACRES_PROBE_RADIUS_MI}mi', 'location': _loc}}]}}, 'sort': [{'_geo_distance': {'location': _loc, 'order': 'asc', 'unit': 'mi'}}]}
    try:
        result = await es_service.execute_query(probe, timeout=10)
    except Exception as e:
        logger.warning('M1 anchor-acres recovery failed: %s', e)
        return None
    hits = (result.get('hits') or {}).get('hits') or []
    if not hits or not isinstance(hits[0], dict):
        return None
    acres = _extract_acres(hits[0].get('_source') or {})
    return acres if acres and acres > 0 else None

def _hits_to_comps(hits: list[dict], *, anchor: ResolvedAnchor, radius_mi: float, anchor_acres: Optional[float], status: str='sold') -> list[CompResult]:
    from datetime import datetime, timezone
    _now = datetime.now(timezone.utc)
    _active = str(status).lower() == 'active'
    _drop_self = getattr(anchor, 'source', None) is None
    out: list[CompResult] = []
    _self: list[CompResult] = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        source = h.get('_source') or {}
        if not isinstance(source, dict):
            continue
        loc = source.get('location')
        if not isinstance(loc, dict):
            continue
        lat = loc.get('lat')
        lon = loc.get('lon')
        try:
            lat_f = float(lat)
            lon_f = float(lon)
        except (TypeError, ValueError):
            continue
        distance = haversine_mi(anchor.lat, anchor.lon, lat_f, lon_f)
        _is_self = _drop_self and distance < _SELF_EXCLUDE_MI
        comp_acres = _extract_acres(source)
        _sale_date = None if _active else source.get('mls_lastsolddate')
        score = _similarity(distance, radius_mi, comp_acres, anchor_acres, sale_date=_sale_date, now=_now)
        _cname = source.get('county_name')
        _cstate = source.get('state')
        if isinstance(_cname, str) and _cname and (',' not in _cname) and isinstance(_cstate, str) and (len(_cstate) == 2):
            _cname = f'{_cname}, {_cstate.upper()}'
        _addr = _street_address_label(source.get('address'))
        _acres_for_ppa = comp_acres
        _price = source.get('mls_price')
        _ppa = None
        if isinstance(_price, (int, float)) and _price > 0 and isinstance(_acres_for_ppa, (int, float)) and (_acres_for_ppa > 0):
            _ppa = _price / _acres_for_ppa
        if _ppa is None:
            _stored = source.get('mls_priceperacre')
            if isinstance(_stored, (int, float)) and _stored > 0:
                _ppa = _stored
        (_self if _is_self else out).append(CompResult(fips=source.get('fips'), propertyid=source.get('propertyid'), mls_propertyid=source.get('mls_propertyid'), address=_addr, county_name=_cname, distance_mi=round(distance, 2), sale_date=_sale_date, acres=_acres_for_ppa, price=_price, ppa=_ppa, similarity_score=round(score, 3), source=source))
    if not out and _self:
        out = _self
    out.sort(key=lambda c: c.similarity_score, reverse=True)
    return out

async def find_comps(anchor: ResolvedAnchor, *, radius_mi: Optional[float]=None, filters: Optional[dict]=None, time_window_days: Optional[int]=365, window_explicit: bool=False, auto_expand: bool=True, min_comps: int=4, max_comps: Optional[int]=None, valuation_floor: int=_VALUATION_FLOOR, es_service=None, max_results: int=50, status: str='sold', anchor_acres_stated: Optional[float]=None, anchor_acres_carried: Optional[float]=None, comp_acre_min: Optional[float]=None, comp_acre_max: Optional[float]=None) -> CompSet:
    if es_service is None:
        from services.elasticsearch import es_service as _es
        es_service = _es
    anchor_density = None
    if anchor.source:
        computed = anchor.source.get('_computed') if isinstance(anchor.source, dict) else None
        if isinstance(computed, dict):
            anchor_density = computed.get('density_2024')
    initial_radius = float(radius_mi) if radius_mi is not None else smart_radius_default(anchor_density)
    anchor_acres = _extract_acres(anchor.source) if anchor.source else None
    anchor_acres_approx = False
    stated_override = None
    if anchor_acres is None and anchor_acres_stated and (anchor_acres_stated > 0):
        anchor_acres = float(anchor_acres_stated)
    elif anchor_acres is None and anchor_acres_carried and (anchor_acres_carried > 0):
        anchor_acres = float(anchor_acres_carried)
    elif anchor_acres_stated and anchor_acres_stated > 0 and (anchor_acres is not None) and (anchor_acres > 0) and (not _COUNTY_BAND[0] <= anchor_acres_stated / anchor_acres <= _COUNTY_BAND[1]):
        stated_override = (float(anchor_acres_stated), float(anchor_acres))
        anchor_acres = float(anchor_acres_stated)
    _flag_on = True
    try:
        from config import get_settings
        _flag_on = bool(get_settings().comp_engine_county_mode)
    except Exception:
        _flag_on = True
    if _flag_on and radius_mi is not None:
        _a, _approx = (anchor_acres, anchor_acres_approx)
        if _a is None and anchor.lat is not None and (anchor.lon is not None):
            _rec = await _recover_anchor_acres(anchor, es_service)
            if _rec:
                _a, _approx = (_rec, True)
        _cs = await _find_comps_county(anchor, fips=None, radius_mi=float(radius_mi), filters=filters, time_window_days=time_window_days, window_explicit=window_explicit, min_comps=min_comps, max_comps=max_comps, valuation_floor=valuation_floor, es_service=es_service, status=status, anchor_acres=_a, anchor_acres_approx=_approx, comp_acre_min=comp_acre_min, comp_acre_max=comp_acre_max)
        if _cs is not None:
            _cs.anchor_acres_stated_override = stated_override
        return _cs
    if _flag_on:
        _cty_fips, _probe_acres = await _resolve_county_context(anchor, es_service)
        if _cty_fips:
            _a, _approx = (anchor_acres, False)
            if _a is None and _probe_acres:
                _a, _approx = (_probe_acres, True)
            _cs = await _find_comps_county(anchor, fips=_cty_fips, filters=filters, time_window_days=time_window_days, window_explicit=window_explicit, min_comps=min_comps, max_comps=max_comps, valuation_floor=valuation_floor, es_service=es_service, status=status, anchor_acres=_a, anchor_acres_approx=_approx, comp_acre_min=comp_acre_min, comp_acre_max=comp_acre_max)
            if _cs is not None:
                _cs.anchor_acres_stated_override = stated_override
                return _cs
            logger.warning('county-engine: ZERO candidates for fips=%s — suspect fips or empty county; falling back to legacy radius engine (#81 sanity)', _cty_fips)
        else:
            logger.info('county-engine: county unresolvable for anchor (no fips, probe empty) — using legacy radius engine')
    if anchor_acres is None and anchor is not None and (anchor.lat is not None) and (anchor.lon is not None):
        _recovered = await _recover_anchor_acres(anchor, es_service)
        if _recovered:
            anchor_acres = _recovered
            anchor_acres_approx = True
    current_radius = initial_radius
    expanded = False
    comps: list[CompResult] = []
    valuation_radius: Optional[float] = None
    expand_target = max(valuation_floor, min_comps)
    while True:
        dsl = _build_geo_distance_dsl(anchor=anchor, radius_mi=current_radius, filters=filters or {}, time_window_days=time_window_days, size=max_results, status=status, anchor_acres=anchor_acres)
        try:
            result = await es_service.execute_query(dsl, timeout=15)
        except Exception as e:
            logger.warning('Phase 14.3 find_comps ES query failed at %.1fmi: %s', current_radius, e)
            raise GeoDistanceQueryError(f'ES geo_distance query failed at {current_radius}mi: {e}') from e
        hits = (result.get('hits') or {}).get('hits') or []
        total_matched, total_relation = _extract_total_hits(result)
        comps = _hits_to_comps(hits, anchor=anchor, radius_mi=current_radius, anchor_acres=anchor_acres, status=status)
        comps = _dedupe_exact_comps(comps)
        quality_n = sum((1 for c in comps if _is_quality_comp(c, anchor_acres)))
        logger.info('Phase B find_comps tier=%.1fmi: %d comps (%d quality), need >=%d', current_radius, len(comps), quality_n, min_comps)
        if valuation_radius is None and len(comps) >= valuation_floor:
            valuation_radius = current_radius
        if len(comps) >= expand_target:
            break
        if not auto_expand:
            break
        next_tier = next_radius_tier(current_radius)
        if next_tier is None:
            break
        logger.info('Phase B find_comps: %d comps at %.1fmi (<%d), expanding to %.1fmi', len(comps), current_radius, min_comps, next_tier)
        current_radius = next_tier
        expanded = True
    if valuation_radius is None:
        valuation_radius = current_radius
    display_limit = max_comps if max_comps is not None and max_comps > 0 else None
    if total_matched is not None and total_relation == 'eq' and (total_matched <= len(hits)):
        total_matched = len(comps)
    cs = CompSet(anchor=anchor, comps=comps, radius_initial=initial_radius, radius_used=current_radius, radius_expanded=expanded, filters=dict(filters or {}), time_window_days=time_window_days, status='active' if str(status).lower() == 'active' else 'sold', valuation_radius=valuation_radius, display_limit=display_limit, total_matched=total_matched, total_relation=total_relation, anchor_acres=anchor_acres, anchor_acres_approx=anchor_acres_approx)
    cs.inverse_comp = compute_inverse_comp(cs)
    cs.comp_analysis = compute_comp_analysis(cs, anchor_acres)
    return cs

def compute_all_comps_median(comps: list) -> Optional[dict]:
    if not comps:
        return None

    def _median(vals: list):
        if not vals:
            return None
        sv = sorted(vals)
        n = len(sv)
        mid = n // 2
        if n % 2 == 1:
            return float(sv[mid])
        return (float(sv[mid - 1]) + float(sv[mid])) / 2.0
    prices = [c.price for c in comps if isinstance(c.price, (int, float)) and c.price > 0]
    ppas = [c.ppa for c in comps if isinstance(c.ppa, (int, float)) and c.ppa > 0]
    mp = _median(prices)
    mpa = _median(ppas)
    if mp is None and mpa is None:
        return None
    return {'median_price': round(mp, 0) if mp is not None else None, 'median_ppa': round(mpa, 0) if mpa is not None else None, 'n_price': len(prices), 'n_ppa': len(ppas)}

def compute_comp_distribution(comps: list) -> Optional[dict]:
    if not comps:
        return None
    _ppa_weighted = [(c.ppa, 1.0, c) for c in comps if isinstance(c.ppa, (int, float)) and c.ppa > 0]
    if _ppa_weighted:
        _survivor_items, _ = _classify_ppa_outliers(_ppa_weighted)
        _survivor_ids = {id(c) for _, _, c in _survivor_items}
        _flagged_ids = {id(c) for _p, _w, c in _ppa_weighted if id(c) not in _survivor_ids}
        ppas = [p for p, _w, _c in _survivor_items]
        prices = [c.price for c in comps if isinstance(c.price, (int, float)) and c.price > 0 and (id(c) not in _flagged_ids)]
    else:
        ppas = []
        prices = [c.price for c in comps if isinstance(c.price, (int, float)) and c.price > 0]
    if not ppas and (not prices):
        return None

    def _stats(values: list) -> dict:
        if not values:
            return {'median': None, 'avg': None, 'min': None, 'max': None}
        sorted_v = sorted(values)
        n = len(sorted_v)
        mid = n // 2
        if n % 2 == 1:
            median = float(sorted_v[mid])
        else:
            median = (float(sorted_v[mid - 1]) + float(sorted_v[mid])) / 2.0
        return {'median': round(median, 0), 'avg': round(sum(values) / n, 0), 'min': round(min(values), 0), 'max': round(max(values), 0)}
    ppa_stats = _stats(ppas)
    price_stats = _stats(prices)
    return {'median_ppa': ppa_stats['median'], 'avg_ppa': ppa_stats['avg'], 'min_ppa': ppa_stats['min'], 'max_ppa': ppa_stats['max'], 'median_price': price_stats['median'], 'avg_price': price_stats['avg'], 'min_price': price_stats['min'], 'max_price': price_stats['max'], 'n_comps_with_ppa': len(ppas), 'n_comps_with_price': len(prices)}

def compute_anchor_position(anchor_ppa: Optional[float], distribution: Optional[dict]) -> Optional[dict]:
    if anchor_ppa is None or anchor_ppa <= 0:
        return None
    if not distribution:
        return None
    median_ppa = distribution.get('median_ppa')
    if median_ppa is None or median_ppa <= 0:
        return None
    delta_pct = round((anchor_ppa - median_ppa) / median_ppa * 100, 1)
    return {'anchor_ppa': round(float(anchor_ppa), 0), 'median_ppa': median_ppa, 'above_median': anchor_ppa > median_ppa, 'delta_pct': delta_pct}

def compute_inverse_comp(comp_set: CompSet) -> Optional[dict]:
    distribution = compute_comp_distribution(comp_set.valuation_comps)
    if distribution is None:
        return None
    anchor_ppa: Optional[float] = None
    if comp_set.anchor and comp_set.anchor.source:
        source = comp_set.anchor.source
        anchor_price = source.get('mls_price')
        anchor_acres = _extract_acres(source)
        if isinstance(anchor_price, (int, float)) and anchor_price > 0 and anchor_acres and (anchor_acres > 0):
            anchor_ppa = anchor_price / anchor_acres
    anchor_position = compute_anchor_position(anchor_ppa, distribution)
    return {'distribution': distribution, 'anchor_position': anchor_position}
