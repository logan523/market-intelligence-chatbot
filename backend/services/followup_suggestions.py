from __future__ import annotations
import logging
import re
from typing import Any, Optional
from services import region_scope
logger = logging.getLogger(__name__)

def _cls_get(cls: Any, key: str, default=None):
    if isinstance(cls, dict):
        return cls.get(key, default)
    return getattr(cls, key, default)

def _dsl_market_state(dsl: Any) -> Optional[str]:
    if not isinstance(dsl, dict):
        return None
    b = (dsl.get('query') or {}).get('bool') or {}
    for c in list(b.get('filter') or []) + list(b.get('must') or []):
        if isinstance(c, dict):
            for op in ('term', 'terms'):
                body = c.get(op)
                if isinstance(body, dict) and 'state' in body:
                    v = body['state']
                    if isinstance(v, str):
                        return v
                    if isinstance(v, list) and len(v) == 1 and isinstance(v[0], str):
                        return v[0]
    return None

def _state_of(cls: Any, dsl: Any) -> Optional[str]:
    anchor = _cls_get(cls, 'comp_anchor') or {}
    st = anchor.get('state') if isinstance(anchor, dict) else getattr(anchor, 'state', None)
    if not st:
        st = region_scope.dsl_situsstate(dsl if isinstance(dsl, dict) else {})
    if not st:
        st = _dsl_market_state(dsl)
    return st.upper() if isinstance(st, str) and len(st) == 2 else None

def _county_of(cls: Any) -> Optional[str]:
    anchor = _cls_get(cls, 'comp_anchor') or {}
    return (anchor.get('county') if isinstance(anchor, dict) else getattr(anchor, 'county', None)) or None

def _place(county: Optional[str], state: Optional[str]) -> Optional[str]:
    if county and state:
        c = county if county.lower().endswith('county') else f'{county} County'
        return f'{c}, {state}'
    if county:
        return county if county.lower().endswith('county') else f'{county} County'
    return region_scope.state_display_name(state) if state else None
_TABLE_ROW_RE = re.compile('^\\s*\\|(.+)\\|\\s*$')

def ordered_table_entities(markdown: Any) -> list[str]:
    if not isinstance(markdown, str) or '|' not in markdown:
        return []
    out: list[str] = []
    for line in markdown.split('\n'):
        m = _TABLE_ROW_RE.match(line.strip())
        if not m:
            continue
        cells = [c.strip() for c in m.group(1).split('|')]
        if not cells or not cells[0]:
            continue
        first = cells[0]
        if set(first) <= {'-', ':', ' '}:
            continue
        out.append(first)
    return out[1:] if len(out) > 1 else []
_PERIOD_RE = re.compile('^(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|jun(e)?|jul(y)?|aug(ust)?|sep(t(ember)?)?|oct(ober)?|nov(ember)?|dec(ember)?)(\\s+\\d{2,4})?$|^\\d{4}(-\\d{2})?$|^q[1-4](\\s|$)', re.I)

def _looks_like_period(s: Any) -> bool:
    return bool(_PERIOD_RE.match(str(s or '').strip()))
_STREET_SUFFIX_RE = re.compile('\\b(?:Rd|Road|Ln|Lane|Dr|Drive|Ave|Avenue|Blvd|Boulevard|Hwy|Highway|Trl|Trail|Cir|Circle|Ct|Court|Loop|Pkwy|Parkway|Ter|Terrace)\\b\\.?', re.IGNORECASE)
_HOUSE_NUMBER_RE = re.compile("\\b\\d{1,6}\\s+[A-Z][A-Za-z'\\-]")

def _mentions_street_address(text: Any) -> bool:
    s = str(text or '')
    if not s:
        return False
    return bool(_STREET_SUFFIX_RE.search(s)) or bool(_HOUSE_NUMBER_RE.search(s))

def _is_real_county(label: Any, state_hint: Optional[str]=None) -> bool:
    text = str(label or '').strip()
    if not text:
        return False
    try:
        from services.fips_lookup import string_to_fips
        from services.render_format import normalize_entity_label
    except Exception:
        return False
    bare = normalize_entity_label(text) or text
    hint = state_hint
    if ',' in text and (not hint):
        tail = text.rsplit(',', 1)[-1].strip()
        if len(tail) == 2:
            hint = tail.upper()
    try:
        return string_to_fips(bare, state_hint=hint) is not None
    except Exception:
        return False
_METRIC_TOKENS = {'dom': ('days on market', 'dom'), 'mos': ('months of supply', 'mos', 'supply'), 'ppa': ('price per acre', 'price/acre', 'ppa', '$/acre'), 'str_pct': ('sell-through', 'sell through', 'str'), 'ar_pct': ('absorption', 'ar'), 'price': ('median price', 'prices', 'price'), 'acreage': ('acreage', 'lot size')}
_METRIC_FAMILY = {'price': 'ppa'}

def _match_metric(text: str) -> Optional[str]:
    low = str(text or '').lower()
    for key, tokens in _METRIC_TOKENS.items():
        for t in tokens:
            if re.search('(?<![a-z0-9])' + re.escape(t) + '(?![a-z0-9])', low):
                return key
    return None

def _metrics_on_screen(response_text: Any) -> set[str]:
    if not isinstance(response_text, str):
        return set()
    header = None
    for line in response_text.split('\n'):
        if _TABLE_ROW_RE.match(line.strip()):
            header = line.lower()
            break
    if not header:
        return set()
    found = set()
    for cell in header.split('|'):
        m = _match_metric(cell)
        if m:
            found.add(m)
    return found

def _acre_band(market_filters: Any, dsl: Any) -> Optional[str]:
    mf = market_filters if isinstance(market_filters, dict) else {}
    acre = mf.get('acreage')
    lo = hi = None
    if isinstance(acre, dict):
        lo, hi = (acre.get('min'), acre.get('max'))
    if lo is None and hi is None and isinstance(dsl, dict):
        b = (dsl.get('query') or {}).get('bool') or {}
        for c in list(b.get('filter') or []):
            rng = (c or {}).get('range') if isinstance(c, dict) else None
            if isinstance(rng, dict) and 'mls_lotsizeacres' in rng:
                r = rng['mls_lotsizeacres']
                lo, hi = (r.get('gte', r.get('gt')), r.get('lte', r.get('lt')))
                break

    def _fmt(v):
        try:
            f = float(v)
            return str(int(f)) if f == int(f) else str(f)
        except (TypeError, ValueError):
            return None
    lo_s, hi_s = (_fmt(lo), _fmt(hi))
    if lo_s and hi_s:
        return f'{lo_s}–{hi_s} acre'
    if lo_s:
        return f'{lo_s}+ acre'
    if hi_s:
        return f'under {hi_s} acre'
    return None

def normalize_chip(text: Any) -> str:
    s = re.sub('\\s+', ' ', str(text or '').strip().lower())
    return s.rstrip('?.! ')
_PARCEL_FEATURE_PIVOTS = [('buildable', 'buildability_total_perc', 'Which of these are also 100% dry (no wetlands or flood zone)?'), ('dry', 'wetlands_cover_percentage', 'Which of these are more than 50% buildable?'), ('flood', 'flinsidesfha', 'Which of these are 100% dry (outside the flood zone)?')]

def _parcel_filtered_fields(dsl: Any) -> set[str]:
    if not isinstance(dsl, dict):
        return set()
    b = (dsl.get('query') or {}).get('bool') or {}
    clauses = list(b.get('filter') or []) + list(b.get('must') or [])
    fields: set[str] = set()
    for c in clauses:
        if isinstance(c, dict):
            for op in ('term', 'terms', 'range'):
                body = c.get(op)
                if isinstance(body, dict):
                    fields.update(body.keys())
    return fields

def _parcel_feature_in_dsl(dsl: Any) -> Optional[str]:
    fields = _parcel_filtered_fields(dsl)
    if 'buildability_total_perc' in fields:
        return 'buildable'
    if 'wetlands_cover_percentage' in fields or 'fema_cover_percentage' in fields:
        return 'dry'
    if 'flinsidesfha' in fields or 'flfemafloodzone' in fields:
        return 'flood'
    return None
_COMPLEMENTARY_AXES = [('the lowest price per acre', 'ppa'), ('the fastest sales (lowest days on market)', 'dom'), ('the strongest sell-through', 'str_pct'), ('the lowest months of supply', 'mos')]

def _complementary_axes(on_screen: set[str], n: int=2) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for label, key in _COMPLEMENTARY_AXES:
        fam = _METRIC_FAMILY.get(key, key)
        if key not in on_screen and fam not in on_screen:
            out.append((label, key))
        if len(out) >= n:
            break
    return out

def _dsl_single_county(dsl: Any) -> Optional[str]:
    if not isinstance(dsl, dict):
        return None
    b = (dsl.get('query') or {}).get('bool') or {}
    for c in list(b.get('filter') or []) + list(b.get('must') or []):
        if not isinstance(c, dict):
            continue
        for op in ('term', 'terms'):
            body = c.get(op)
            if isinstance(body, dict) and 'fips' in body:
                v = body['fips']
                fl = [v] if isinstance(v, (str, int)) else v if isinstance(v, list) else []
                if len(fl) == 1:
                    try:
                        from services import fips_lookup
                        f = str(fl[0])
                        entry = fips_lookup._BY_FIPS.get(f) or fips_lookup._BY_FIPS.get(f.zfill(5))
                        if entry:
                            return _place(entry[0], entry[1])
                    except Exception:
                        return None
    return None

def _ranking_chips(top: str, on_screen: set[str]) -> list[tuple[str, str]]:
    chips: list[tuple[str, str]] = []
    kinds = ['advance', 'act']
    for i, (label, _key) in enumerate(_complementary_axes(on_screen, 2)):
        chips.append((kinds[i], f'Which of these have {label}?'))
    chips.append(('deepen', f"How's the market in {top} right now?"))
    return chips

def _single_county_chips(place: str, on_screen: set[str]) -> list[tuple[str, str]]:
    return [('deepen', f'How has price per acre been trending in {place}?'), ('advance', f'How does {place} compare to nearby counties?'), ('act', f'How much land is for sale in {place} right now?')]

def _statewide_chips(state_name: str, metric_hint: Optional[str]) -> list[tuple[str, str]]:
    metric = metric_hint or 'price per acre'
    return [('deepen', f'Which {state_name} counties have the best {metric}?'), ('advance', f'How does {state_name} compare to neighboring states?')]

def _parcel_chips(dsl: Any, place: Optional[str]) -> list[tuple[str, str]]:
    chips: list[tuple[str, str]] = [('value', "What's the median price per acre in these counties?"), ('advance', 'How fast does land sell in these counties — days on market and sell-through?')]
    feature = _parcel_feature_in_dsl(dsl)
    filtered = _parcel_filtered_fields(dsl)
    for feat_key, target_field, prompt in _PARCEL_FEATURE_PIVOTS:
        if feat_key == feature and target_field not in filtered:
            chips.append(('act', prompt))
            break
    return chips

def _comp_chips(place: Optional[str]) -> list[tuple[str, str]]:
    if not place:
        return []
    return [('deepen', f'How fast do lots sell in {place}?'), ('advance', f'How has price per acre been trending in {place}?'), ('act', f'How does {place} compare to nearby counties?')]

def _property_report_chips(place: Optional[str]) -> list[tuple[str, str]]:
    chips: list[tuple[str, str]] = [('act', 'Pull comparable sales for this parcel')]
    if place:
        chips.append(('value', f"What's the median price per acre in {place}?"))
        chips.append(('advance', f'How does {place} compare to nearby counties?'))
    return chips

def _realtor_chips(place: Optional[str]) -> list[tuple[str, str]]:
    if not place:
        return []
    return [('value', f"What's land selling for in {place}?"), ('act', f'Show me active listings in {place}')]

def _educational_chips(state: Optional[str]) -> list[tuple[str, str]]:
    if state:
        name = region_scope.state_display_name(state) or state
        return [('act', f'Which {name} counties have the best sell-through rate?')]
    return [('act', 'Which counties have the best sell-through rate right now?')]

def suggest_followups(message: str, classification: Any, dsl: Any=None, index_ctx: Optional[str]=None, limit: int=3, *, metadata_event: Any=None, market_filters: Any=None, response_text: Any=None, exclude_metrics: Any=None, ledger: Any=None, prior_user_messages: Any=None) -> list[str]:
    if not isinstance(message, str) or not message.strip():
        return []
    cls = classification
    intent = _cls_get(cls, 'intent')
    parcel = bool(_cls_get(cls, 'parcel_inventory')) or index_ctx == 'main_data_index'
    meta = metadata_event if isinstance(metadata_event, dict) else {}
    table_kind = meta.get('table_kind')
    shown = meta.get('shown')
    total = meta.get('total')
    state = _state_of(cls, dsl)
    county = _county_of(cls)
    entities = [e for e in ordered_table_entities(response_text) if not _looks_like_period(e) and (not _match_metric(e)) and ('**' not in str(e))]
    top = entities[0] if entities else None
    on_screen = _metrics_on_screen(response_text)
    place = _place(county, state)
    if parcel:
        candidates = _parcel_chips(dsl, place)
    elif intent == 'comp_search':
        candidates = _comp_chips(place)
    elif intent == 'property_report':
        candidates = _property_report_chips(place)
    elif intent == 'realtor_search':
        candidates = _realtor_chips(place)
    elif intent == 'educational':
        candidates = _educational_chips(state)
    else:
        if total == 0:
            return []
        rows = shown if isinstance(shown, int) else len(entities) if entities else 0
        dsl_county = _dsl_single_county(dsl)
        if table_kind in ('aggregate', 'cross_index') and top and (rows >= 2):
            candidates = _ranking_chips(top, on_screen)
        elif dsl_county:
            candidates = _single_county_chips(dsl_county, on_screen)
        elif top and _is_real_county(top, state):
            candidates = _single_county_chips(top, on_screen)
        elif county and state:
            candidates = _single_county_chips(_place(county, state), on_screen)
        elif state:
            sname = region_scope.state_display_name(state) or state
            metrics = [m.lower() for m in _cls_get(cls, 'metrics_mentioned') or [] if isinstance(m, str)]
            hint = None
            for key in ('ppa', 'dom', 'mos'):
                if key in metrics:
                    hint = {'ppa': 'price per acre', 'dom': 'days on market', 'mos': 'months of supply'}[key]
                    break
            candidates = _statewide_chips(sname, hint)
        else:
            return []

    def _family(m: Optional[str]) -> Optional[str]:
        return _METRIC_FAMILY.get(m, m) if m else None
    active_metrics = {k for k, v in market_filters.items() if v} if isinstance(market_filters, dict) else set()
    banned_metrics = {_family(m) for m in on_screen | active_metrics | set(exclude_metrics or ())}
    seen_keys = {normalize_chip(k) for k in ledger or ()}
    prior_msgs = [normalize_chip(m) for m in prior_user_messages or ()]
    prior_msgs.append(normalize_chip(message))
    out: list[str] = []
    used_kinds: set[str] = set()
    used_metrics: set[str] = set()
    for kind, text in candidates:
        if len(out) >= max(0, int(limit)):
            break
        if kind in used_kinds:
            continue
        key = normalize_chip(text)
        if not key or key in seen_keys:
            continue
        if any((key == pm for pm in prior_msgs)):
            continue
        metric = _family(_match_metric(text))
        if metric:
            if metric in used_metrics:
                continue
            if kind == 'value' and metric in banned_metrics:
                continue
        out.append(text.strip())
        used_kinds.add(kind)
        if metric:
            used_metrics.add(metric)
        seen_keys.add(key)
    return out
_LLM_CHIP_MODEL = 'claude-haiku-4-5-20251001'
_LLM_CHIP_PROMPT = 'A user asked a US land-investing chatbot a question and got the answer below. Suggest exactly 2-3 SHORT follow-up questions the user would naturally tap next.\n\nRules:\n- Each is a self-contained question the chatbot can answer from AGGREGATE land-market data: counties/ZIPs, price per acre, days on market, sell-through, months of supply, sold comps, parcel counts, buildability, price trends, comparisons between areas.\n- Tailor to THIS answer — use the real place names AND any real numbers in it. NEVER just re-ask what the user already asked or restate what the answer already shows. (E.g. after a COMP/valuation, do NOT ask to see the comps again — ask about the market around it: the price trend, how fast that size sells, how it compares to nearby counties.)\n- If the answer RANKS or LISTS several counties/areas, work the WHOLE set — "Which of these counties have the lowest days on market?", "How do these counties compare on price per acre?" — or drill the SINGLE TOP result. Do NOT tunnel into one arbitrary non-top county.\n- The strongest next steps (prefer these): a TREND over time on the place/metric already shown ("How has X trended over the past 2 years?"); a COMPARISON to specific NAMED nearby areas or across the results shown; a DRILL into the top result of a ranking. These read as natural, not as a topic change.\n- You may add ONE genuinely useful new metric only when it obviously matters for a land buyer\'s decision (e.g. how fast it sells). Do NOT pile on unrelated metrics.\n- Do NOT invent a specific acreage band, price range, or numeric threshold the user did not mention and the answer does not already show — a guessed "under 5 acres" or "above 100%" reads as random. Only reuse a band/number that actually appears in the question or answer.\n- The bot has only MARKET data, not private facts about a specific person or listing. If the answer names land agents/realtors, suggest questions about the MARKET in that area (prices, trends, inventory, how fast land sells) — NEVER about an individual agent\'s stats, reviews, commissions, or listings. If the answer only explains a concept, give 2-3 natural ways to apply it to real markets (rank or compare counties by that metric, or see where it\'s strongest) — not an oddly-specific threshold.\n- Natural and concise (max ~10 words each). No yes/no questions. Never promise to alert, notify, watch, or track anything.\n- Always return 2-3 useful questions. Only return [] if the answer is an error or is itself asking the user a clarifying question.\n\nReturn ONLY a JSON array of strings.\n\nUSER ASKED: {question}\n\nANSWER:\n{answer}\n\nJSON:'
_llm_chip_client = None

def _llm_chip_client_get():
    global _llm_chip_client
    if _llm_chip_client is None:
        from anthropic import AsyncAnthropic
        from config import get_settings
        from services.anthropic_base import anthropic_base_url
        _llm_chip_client = AsyncAnthropic(api_key=get_settings().anthropic_api_key, base_url=anthropic_base_url())
    return _llm_chip_client

async def suggest_followups_llm(message: str, response_text: Any, classification: Any=None, *, limit: int=3, ledger: Any=None, prior_user_messages: Any=None) -> list[str]:
    if not isinstance(message, str) or not message.strip():
        return []
    if not isinstance(response_text, str) or len(response_text.strip()) < 10:
        return []
    try:
        import asyncio
        import json as _json
        client = _llm_chip_client_get()
        prompt = _LLM_CHIP_PROMPT.format(question=message.strip()[:400], answer=response_text.strip()[:1800])
        resp = await asyncio.wait_for(client.messages.create(model=_LLM_CHIP_MODEL, max_tokens=220, temperature=0.2, messages=[{'role': 'user', 'content': prompt}]), timeout=6.0)
        try:
            from services.claude import usage_from_response
            usage_from_response(resp.usage, _LLM_CHIP_MODEL, label='followup_chips')
        except Exception as _e:
            logger.debug('chip usage capture failed: %s', _e)
        txt = resp.content[0].text if resp.content else ''
        lo, hi = (txt.find('['), txt.rfind(']'))
        if lo < 0 or hi <= lo:
            return []
        raw = _json.loads(txt[lo:hi + 1])
    except Exception as e:
        logger.debug('LLM follow-up chips failed: %s', e)
        return []
    seen = {normalize_chip(k) for k in ledger or ()}
    banned = {normalize_chip(m) for m in prior_user_messages or ()}
    banned.add(normalize_chip(message))
    out: list[str] = []
    for c in raw:
        if not isinstance(c, str):
            continue
        c = c.strip().strip('"').strip()
        if not 5 <= len(c) <= 90:
            continue
        if '[' in c or ']' in c or '{' in c:
            continue
        k = normalize_chip(c)
        if not k or k in seen or k in banned:
            continue
        if _mentions_street_address(c):
            logger.debug('LLM chip dropped — references a street address: %r', c)
            continue
        out.append(c)
        seen.add(k)
        if len(out) >= max(0, int(limit)):
            break
    return out
