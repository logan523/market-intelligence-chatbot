from __future__ import annotations
import logging
from dataclasses import dataclass, field
from typing import Optional
from services.land_use_codes import decode_land_use
logger = logging.getLogger(__name__)

def _risk_band(pct) -> str:
    if pct is None:
        return 'Unknown'
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return 'Unknown'
    if p != p:
        return 'Unknown'
    if p < 0 or p > 100:
        return 'Unknown'
    if p >= 10:
        return 'HIGH'
    if p >= 1:
        return 'MODERATE'
    return 'LOW'

def format_recording_date(value) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if len(s) != 8 or not s.isdigit():
        return None
    y, m, d = (s[:4], s[4:6], s[6:8])
    if not ('01' <= m <= '12' and '01' <= d <= '31'):
        return None
    return f'{y}-{m}-{d}'

@dataclass
class PropertyReport:
    apn: Optional[str] = None
    address: Optional[str] = None
    county: Optional[str] = None
    state: Optional[str] = None
    zip_code: Optional[str] = None
    city: Optional[str] = None
    fips: Optional[str] = None
    propertyid: Optional[int] = None
    mls_propertyid: Optional[int] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    calc_acres: Optional[float] = None
    lotsizeacres: Optional[float] = None
    mls_lotsizeacres: Optional[float] = None
    mls_lotsizesqft: Optional[float] = None
    mls_status: Optional[str] = None
    mls_status_sub: Optional[str] = None
    mls_price: Optional[float] = None
    mls_priceperacre: Optional[float] = None
    mls_dom: Optional[int] = None
    mls_lastsolddate: Optional[str] = None
    mls_hometype: Optional[str] = None
    mls_history: Optional[list] = field(default_factory=list)
    wetlands_cover_pct: Optional[float] = None
    fema_cover_pct: Optional[float] = None
    wetlands_band: str = 'Unknown'
    fema_band: str = 'Unknown'
    land_locked: Optional[bool] = None
    road_frontage: Optional[str] = None
    vacant: Optional[bool] = None
    owner_name: Optional[str] = None
    out_of_state: Optional[bool] = None
    tax_amount: Optional[float] = None
    assessed_total_value: Optional[int] = None
    assessed_land_value: Optional[int] = None
    assessed_improvement_value: Optional[int] = None
    subdivision: Optional[str] = None
    school_district: Optional[str] = None
    last_sale_recording_date: Optional[int] = None
    land_use: Optional[str] = None
    zoning: Optional[str] = None
    source_index: str = 'unknown'
    mls_listing_count: int = 0

    @property
    def has_mls_data(self) -> bool:
        return self.mls_status is not None or self.mls_price is not None

    @property
    def acres(self) -> Optional[float]:
        mls = self.mls_lotsizeacres
        alt = self.lotsizeacres or self.calc_acres
        if mls and alt and (alt > 0) and (mls / alt > 4 or alt / mls > 4):
            return alt
        return mls or self.calc_acres or self.lotsizeacres

def _coerce_es(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if raw is not None:
        logger.warning('property_report MLS lookup: ES response is not a dict (type=%s) — boundary contract violation, NOT a true miss', type(raw).__name__)
    return {}

async def _fetch_mls_doc_by_apn(apn: str, *, state: Optional[str]=None, es_service=None) -> tuple[Optional[dict], int]:
    from services.geo_resolve import normalize_apn_candidates
    if es_service is None:
        from services.elasticsearch import es_service as _es
        es_service = _es
    candidates = normalize_apn_candidates(apn)
    if not candidates:
        return (None, 0)
    for candidate in candidates:
        filter_clauses: list[dict] = [{'term': {'apn': candidate}}]
        if state:
            filter_clauses.append({'term': {'state': state}})
        dsl = {'size': 10, 'query': {'bool': {'filter': filter_clauses}}, 'sort': [{'mls_lastsolddate': {'order': 'desc', 'missing': '_last'}}], '_source': True}
        try:
            raw = await es_service.execute_query(dsl, timeout=10)
        except Exception as e:
            logger.warning('property_report MLS lookup failed for APN %r: %s', candidate, e)
            continue
        result = _coerce_es(raw)
        hits = (result.get('hits') or {}).get('hits') or []
        if not hits:
            continue
        count = len(hits)
        logger.info('property_report MLS lookup APN=%r HIT (count=%d)', candidate, count)
        return (hits[0].get('_source') or {}, count)
    logger.info('property_report MLS lookup APN=%r MISS (no market_research listing)', apn)
    return (None, 0)

def _extract_report(main_doc: dict, mls_doc: Optional[dict]=None, *, mls_listing_count: int=0) -> PropertyReport:
    main = main_doc or {}
    mls = mls_doc or {}
    if not mls_doc and (main.get('mls_price') is not None or main.get('mls_status')):
        mls = main
    loc = main.get('location') or {}
    lat = loc.get('lat') if isinstance(loc, dict) else None
    lon = loc.get('lon') if isinstance(loc, dict) else None
    history = mls.get('mls_history')
    if not isinstance(history, list):
        history = []
    wet = main.get('wetlands_cover_percentage')
    fema = main.get('fema_cover_percentage')
    _assessed_total = main.get('assdtotalvalue') or mls.get('assdtotalvalue')
    _tax_amount = main.get('taxamt') or mls.get('taxamt')
    if _tax_amount and _assessed_total and (_assessed_total > 0) and (_tax_amount > 0.5 * _assessed_total):
        _tax_amount = None
    return PropertyReport(apn=main.get('apn') or mls.get('apn'), address=main.get('address'), county=main.get('county_name'), state=main.get('state'), zip_code=str(main.get('zip', '') or mls.get('zip', '')) or None, city=main.get('city') or mls.get('city'), lat=lat, lon=lon, calc_acres=main.get('calc_acres'), lotsizeacres=main.get('lotsizeacres'), mls_lotsizeacres=mls.get('mls_lotsizeacres'), mls_lotsizesqft=mls.get('mls_lotsizesqft'), mls_status=mls.get('mls_status'), mls_status_sub=mls.get('mls_status_sub'), mls_price=mls.get('mls_price'), mls_priceperacre=mls.get('mls_priceperacre'), mls_dom=mls.get('mls_dom'), mls_lastsolddate=mls.get('mls_lastsolddate'), mls_hometype=mls.get('mls_hometype'), mls_history=history[:10], wetlands_cover_pct=wet, fema_cover_pct=fema, wetlands_band=_risk_band(wet), fema_band=_risk_band(fema), land_locked=main.get('land_locked'), road_frontage=main.get('road_frontage'), vacant=main.get('vacant'), owner_name=main.get('ownername1full'), out_of_state=main.get('out_of_state'), tax_amount=_tax_amount, assessed_total_value=_assessed_total, assessed_land_value=main.get('assdlandvalue') or mls.get('assdlandvalue'), assessed_improvement_value=main.get('assdimprovementvalue') or mls.get('assdimprovementvalue'), subdivision=main.get('subdivisionname') or mls.get('subdivisionname'), school_district=main.get('schooldistrictname') or mls.get('schooldistrictname'), last_sale_recording_date=main.get('currentsalerecordingdate') or mls.get('currentsalerecordingdate'), land_use=decode_land_use(main.get('landusecode') or mls.get('landusecode'), main.get('propertyclassid') or mls.get('propertyclassid')), zoning=main.get('zoning') or mls.get('zoning'), fips=main.get('fips') or mls.get('fips'), propertyid=main.get('propertyid') or mls.get('propertyid'), mls_propertyid=mls.get('mls_propertyid') or main.get('mls_propertyid'), source_index='combined' if mls_doc else 'main_only', mls_listing_count=mls_listing_count)

async def fetch_property_report(apn: Optional[str]=None, address: Optional[str]=None, lat: Optional[float]=None, lon: Optional[float]=None, zip_code: Optional[str]=None, state: Optional[str]=None, county: Optional[str]=None) -> 'tuple[Optional[PropertyReport], Optional[object]]':
    from services.geo_resolve import AddressNotFoundError, AmbiguousAnchorError, AmbiguousAPNError, APNNotFoundError, GeoResolveError, resolve as resolve_anchor
    try:
        anchor = await resolve_anchor(lat=lat, lon=lon, apn=apn, address=address, zip_code=zip_code, state=state, county=county)
    except (APNNotFoundError, AddressNotFoundError):
        return (None, None)
    except (AmbiguousAnchorError, AmbiguousAPNError):
        raise
    except GeoResolveError:
        return (None, None)
    if not anchor.source:
        return (PropertyReport(lat=anchor.lat, lon=anchor.lon, source_index='lat_lon_only'), anchor)
    main_doc = anchor.source
    apn_for_mls = main_doc.get('apn') or (apn.strip() if isinstance(apn, str) and apn.strip() else None) or anchor.raw_apn
    mls_doc: Optional[dict] = None
    mls_count = 0
    if apn_for_mls:
        mls_doc, mls_count = await _fetch_mls_doc_by_apn(apn_for_mls, state=state)
    report = _extract_report(main_doc, mls_doc, mls_listing_count=mls_count)
    if report.lat is None:
        report.lat = anchor.lat
    if report.lon is None:
        report.lon = anchor.lon
    return (report, anchor)

def format_estimated_value_block(comp_set) -> 'Optional[str]':
    if comp_set is None:
        return None
    analysis = getattr(comp_set, 'comp_analysis', None) or {}
    fmv = analysis.get('fmv') or {}
    if not fmv or fmv.get('low') is None or fmv.get('high') is None:
        return None
    conf = analysis.get('confidence') or {}
    score = conf.get('score')
    reasons = conf.get('reasons') or []
    reason_str = '; '.join(reasons) if reasons else conf.get('reason') or ''
    conf_str = f'confidence {score}% ({reason_str})' if score is not None else f"confidence: {conf.get('tier', 'medium')} ({reason_str})"
    approx = bool(getattr(comp_set, 'anchor_acres_approx', False))
    if fmv.get('unit') == 'total' and (not approx):
        head = f"**Estimated fair market value: ${int(fmv['low']):,}–${int(fmv['high']):,}** (weighted ${int(fmv['weighted_ppa']):,}/acre × {fmv['anchor_acres']:g} acres)"
    else:
        _low = fmv.get('weighted_ppa') if fmv.get('unit') == 'total' else fmv.get('low')
        _high = fmv.get('weighted_ppa') if fmv.get('unit') == 'total' else fmv.get('high')
        if fmv.get('unit') == 'total':
            _acres = fmv.get('anchor_acres') or 1
            _low = round(fmv['low'] / _acres)
            _high = round(fmv['high'] / _acres)
        head = f'**Estimated fair market value: ${int(_low):,}–${int(_high):,} per acre** (exact parcel size unconfirmed, so no total is given)'
    return f"{head} — {conf_str}. Based on {analysis.get('n_valued', 0)} comparable sale(s)."
