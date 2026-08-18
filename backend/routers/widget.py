from __future__ import annotations
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends
from dependencies import verify_wp_session
from models.session import WPUser
from services.fips_lookup import fips_to_county_name, fips_resolves
from services.history import history_service
from services.snapshots import WELCOME_TOP_N_OUTLIERS, compute_outliers, touch_user_activity, user_market_diff
_MIN_LISTING_COUNT = 10
_MAX_DISPLAYED_PCT = 500.0

def _passes_quality_guards(row: dict) -> bool:
    pct = row.get('change_pct')
    if pct is not None and abs(pct) > _MAX_DISPLAYED_PCT:
        return False
    lc = row.get('listing_count')
    if lc is not None and lc < _MIN_LISTING_COUNT:
        return False
    fips = row.get('fips')
    if fips is None or not fips_resolves(fips):
        return False
    return True
_STATE_FIPS_RANGES = {'AL': (1000, 2000), 'AK': (2000, 3000), 'AZ': (4000, 5000), 'AR': (5000, 6000), 'CA': (6000, 7000), 'CO': (8000, 9000), 'CT': (9000, 10000), 'DE': (10000, 11000), 'DC': (11000, 12000), 'FL': (12000, 13000), 'GA': (13000, 14000), 'HI': (15000, 16000), 'ID': (16000, 17000), 'IL': (17000, 18000), 'IN': (18000, 19000), 'IA': (19000, 20000), 'KS': (20000, 21000), 'KY': (21000, 22000), 'LA': (22000, 23000), 'ME': (23000, 24000), 'MD': (24000, 25000), 'MA': (25000, 26000), 'MI': (26000, 27000), 'MN': (27000, 28000), 'MS': (28000, 29000), 'MO': (29000, 30000), 'MT': (30000, 31000), 'NE': (31000, 32000), 'NV': (32000, 33000), 'NH': (33000, 34000), 'NJ': (34000, 35000), 'NM': (35000, 36000), 'NY': (36000, 37000), 'NC': (37000, 38000), 'ND': (38000, 39000), 'OH': (39000, 40000), 'OK': (40000, 41000), 'OR': (41000, 42000), 'PA': (42000, 43000), 'RI': (44000, 45000), 'SC': (45000, 46000), 'SD': (46000, 47000), 'TN': (47000, 48000), 'TX': (48000, 49000), 'UT': (49000, 50000), 'VT': (50000, 51000), 'VA': (51000, 52000), 'WA': (53000, 54000), 'WV': (54000, 55000), 'WI': (55000, 56000), 'WY': (56000, 57000)}

def _fips_in_states(fips_raw, states: list[str]) -> bool:
    if not states:
        return True
    try:
        fips_int = int(float(fips_raw)) if fips_raw is not None else -1
    except (ValueError, TypeError):
        return False
    for state in states:
        rng = _STATE_FIPS_RANGES.get(state.upper())
        if rng and rng[0] <= fips_int < rng[1]:
            return True
    return False
logger = logging.getLogger(__name__)
router = APIRouter(prefix='/widget', tags=['widget'])
_METRIC_LABELS = {'dom_median': 'median days on market', 'str_ratio': 'sell-through rate', 'price_per_acre_median': 'median price per acre', 'listing_count': 'listing count'}

def _render_diff_row(row: dict) -> dict:
    return {'county': fips_to_county_name(row.get('fips')), 'metric': _METRIC_LABELS.get(row.get('metric'), row.get('metric') or ''), 'change_pct': row.get('change_pct'), 'direction': 'up' if (row.get('change_pct') or 0) >= 0 else 'down', 'prior': row.get('prior'), 'current': row.get('current'), 'snapshot_date': row.get('snapshot_date')}

def _greeting_for(last_seen: datetime | None, has_personal: bool) -> str:
    if last_seen is None and (not has_personal):
        return "Here's what's been moving in land markets lately."
    if has_personal:
        if last_seen is None:
            return "Markets you've explored recently:"
        return 'Since you were here last, changes in markets you care about:'
    return "Here's what's been moving in land markets lately."

@router.get('/welcome')
async def welcome(user: WPUser=Depends(verify_wp_session)):
    last_seen = await touch_user_activity(user.id)
    continuity_hint = await _compute_continuity_hint(user.id)
    focus_states: list[str] = []
    try:
        prefs = await history_service.get_preferences(user.id)
        focus_states = (prefs or {}).get('focus_states') or []
    except Exception as e:
        logger.warning('Phase 9.8 prefs load failed (non-fatal): %s', e)
        focus_states = []

    def _filter_and_render(rows: list[dict], scope_to_states: bool) -> list[dict]:
        out = []
        for r in rows:
            if not _passes_quality_guards(r):
                continue
            if scope_to_states and focus_states and (not _fips_in_states(r.get('fips'), focus_states)):
                continue
            out.append(_render_diff_row(r))
        return out
    personal = await user_market_diff(user.id)
    if personal:
        rendered = _filter_and_render(personal, scope_to_states=True)
        if rendered:
            return {'greeting': _greeting_for(last_seen, has_personal=True), 'personalized': True, 'recent_changes': rendered, 'continuity_hint': continuity_hint, 'snapshot_date': personal[0].get('snapshot_date')}
    outliers = await compute_outliers(limit=WELCOME_TOP_N_OUTLIERS * 5, focus_states=focus_states or None)
    if outliers:
        rendered = _filter_and_render(outliers, scope_to_states=True)[:WELCOME_TOP_N_OUTLIERS]
        if rendered:
            return {'greeting': _greeting_for(last_seen, has_personal=False), 'personalized': False, 'recent_changes': rendered, 'continuity_hint': continuity_hint, 'snapshot_date': outliers[0].get('snapshot_date')}
    return {'greeting': 'Welcome back. Ask me anything about land markets.', 'personalized': False, 'recent_changes': [], 'continuity_hint': continuity_hint, 'snapshot_date': None}

async def _compute_continuity_hint(user_id: int) -> str | None:
    try:
        from config import get_settings
        if not get_settings().dossier_enabled:
            return None
        if not user_id or user_id <= 0:
            return None
        from services.dossier import CONFIDENCE_INJECT_THRESHOLD, load_for_user
        row = await load_for_user(user_id)
        if row is None:
            return None
        if row.recent_takeaway:
            cleaned = row.recent_takeaway.strip()
            cleaned = ''.join((c for c in cleaned if c.isprintable() and c not in ('\n', '\r', '\t')))[:200]
            if cleaned:
                return f'Last time: {cleaned}'
        fragments: list[str] = []
        if row.goals and row.goals_confidence is not None and (row.goals_confidence >= CONFIDENCE_INJECT_THRESHOLD):
            goal_str = row.goals[0].replace('_', '-') if isinstance(row.goals, list) and row.goals else None
            if goal_str:
                fragments.append(goal_str)
        if row.markets_explored and isinstance(row.markets_explored, list):
            from services.fips_lookup import fips_to_county_name
            recent_names = [fips_to_county_name(f) for f in row.markets_explored[-3:]]
            if recent_names:
                fragments.append(f"looking at {', '.join(recent_names)}")
        if fragments and row.session_count and (row.session_count > 0):
            return f"Picking back up on {' — '.join(fragments)}?"
        return None
    except Exception as e:
        logger.debug('continuity_hint assembly skipped: %s', e)
        return None
