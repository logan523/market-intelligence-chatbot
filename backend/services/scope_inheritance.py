from __future__ import annotations
import logging
import re
from typing import Optional
logger = logging.getLogger(__name__)
_TERSE_AFFIRMATION_TOKENS = frozenset({'yes', 'yep', 'yeah', 'yup', 'ok', 'okay', 'k', 'sure', 'please', 'do', 'it', 'go', 'ahead', 'absolutely', 'yes!', 'ok!', 'sure!', '.', ',', '!'})

def detect_terse_affirmation(user_input: str) -> bool:
    if not isinstance(user_input, str):
        return False
    s = user_input.strip().lower()
    if not s:
        return False
    if len(s) > 30:
        return False
    cleaned = re.sub('[^\\w\\s]', ' ', s)
    tokens = cleaned.split()
    if not tokens:
        return False
    return all((tok in _TERSE_AFFIRMATION_TOKENS for tok in tokens))
_PROPOSAL_QUESTION_RE = re.compile('(?:want\\s+(?:me\\s+)?to|should\\s+i|do\\s+you\\s+want|let\\s+me\\s+know\\s+if)[\\s\\S]{1,300}\\?', re.IGNORECASE)

def extract_proposal_entities(prior_text: str) -> list[str]:
    if not isinstance(prior_text, str) or not prior_text.strip():
        return []
    matches = list(_PROPOSAL_QUESTION_RE.finditer(prior_text))
    if not matches:
        return []
    from services.refinement import extract_prior_entities
    return extract_prior_entities(prior_text)
_STATE_CODE_RE = re.compile('\\b(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC|PR|VI|GU|MP|AS)\\b')
_STATE_NAME_TO_CODE = {'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR', 'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE', 'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID', 'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS', 'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD', 'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS', 'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV', 'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY', 'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK', 'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC', 'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT', 'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV', 'wisconsin': 'WI', 'wyoming': 'WY'}

def extract_state(prior_text: str) -> Optional[str]:
    if not isinstance(prior_text, str):
        return None
    counts: dict[str, int] = {}
    for m in _STATE_CODE_RE.findall(prior_text):
        counts[m] = counts.get(m, 0) + 1
    lower = prior_text.lower()
    for name, code in _STATE_NAME_TO_CODE.items():
        if name in lower:
            counts[code] = counts.get(code, 0) + lower.count(name)
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0]
    from services.fips_lookup import _BY_NAME, _normalize_name
    from services.refinement import extract_prior_entities
    counties = extract_prior_entities(prior_text)
    if not counties:
        return None
    state_votes: dict[str, int] = {}
    for cand in counties:
        norm = _normalize_name(cand)
        for lookup_name, lookup_state in _BY_NAME.keys():
            if lookup_name == norm:
                state_votes[lookup_state] = state_votes.get(lookup_state, 0) + 1
    if not state_votes:
        return None
    top_state, top_votes = max(state_votes.items(), key=lambda kv: kv[1])
    if top_votes >= max(2, len(counties) // 2):
        return top_state
    return None
_PLACE_TO_STATE: dict[str, str] = {'austin': 'TX', 'houston': 'TX', 'san antonio': 'TX', 'fort worth': 'TX', 'dallas-fort worth': 'TX', 'dallas/fort worth': 'TX', 'dfw': 'TX', 'el paso': 'TX', 'corpus christi': 'TX', 'lubbock': 'TX', 'galveston': 'TX', 'waco': 'TX', 'amarillo': 'TX', 'miami': 'FL', 'orlando': 'FL', 'tampa': 'FL', 'jacksonville': 'FL', 'fort lauderdale': 'FL', 'fort myers': 'FL', 'naples': 'FL', 'sarasota': 'FL', 'tallahassee': 'FL', 'ocala': 'FL', 'atlanta': 'GA', 'savannah': 'GA', 'charlotte': 'NC', 'raleigh': 'NC', 'durham': 'NC', 'greensboro': 'NC', 'asheville': 'NC', 'nashville': 'TN', 'memphis': 'TN', 'knoxville': 'TN', 'chattanooga': 'TN', 'phoenix': 'AZ', 'tucson': 'AZ', 'scottsdale': 'AZ', 'mesa': 'AZ', 'tempe': 'AZ', 'denver': 'CO', 'boulder': 'CO', 'colorado springs': 'CO', 'aspen': 'CO', 'las vegas': 'NV', 'reno': 'NV', 'henderson': 'NV', 'seattle': 'WA', 'tacoma': 'WA', 'spokane': 'WA', 'los angeles': 'CA', 'san francisco': 'CA', 'san diego': 'CA', 'sacramento': 'CA', 'san jose': 'CA', 'oakland': 'CA', 'fresno': 'CA', 'salt lake city': 'UT', 'albuquerque': 'NM', 'santa fe': 'NM', 'oklahoma city': 'OK', 'tulsa': 'OK', 'new orleans': 'LA', 'baton rouge': 'LA', 'chicago': 'IL', 'philadelphia': 'PA', 'pittsburgh': 'PA', 'detroit': 'MI', 'minneapolis': 'MN', 'milwaukee': 'WI', 'indianapolis': 'IN', 'st. louis': 'MO', 'boston': 'MA', 'new york city': 'NY', 'nyc': 'NY', 'brooklyn': 'NY', 'manhattan': 'NY'}

def infer_state_from_place_anchors(text: str) -> Optional[str]:
    if not isinstance(text, str) or not text:
        return None
    low = text.lower()
    found: set[str] = set()
    for place, state in _PLACE_TO_STATE.items():
        if re.search('(?<![a-z])' + re.escape(place) + '(?![a-z])', low):
            found.add(state)
    return next(iter(found)) if len(found) == 1 else None

def augment_with_inherited_scope(user_input: str, conversation_history: list[dict]) -> str:
    if detect_terse_affirmation(user_input):
        return _augment_terse_affirmation(user_input, conversation_history)
    if detect_bare_state_name(user_input):
        return _augment_bare_state_with_filters(user_input, conversation_history)
    return user_input

def _augment_terse_affirmation(user_input: str, conversation_history: list[dict]) -> str:
    prior_text = None
    for turn in reversed(conversation_history):
        if turn.get('role') == 'assistant':
            prior_text = turn.get('content') or ''
            break
    if not prior_text:
        return user_input
    counties = extract_proposal_entities(prior_text)
    state = extract_state(prior_text)
    if not counties and (not state):
        return user_input
    parts = ['[Inherited scope from prior assistant turn:']
    if state:
        parts.append(f'state={state}')
    if counties:
        parts.append('counties=' + ', '.join(counties[:25]))
    parts.append('The user is accepting the proposal in the prior turn. The DSL MUST scope to these counties and this state. Do not introduce a different state or expand the county list beyond what was in the prior proposal.]')
    augmented = user_input + '\n\n' + ' '.join(parts)
    logger.info("Phase 7O scope inheritance: augmented terse '%s' with state=%s, %d counties", user_input.strip()[:50], state, len(counties))
    return augmented
_BARE_STATE_NAME_RE = re.compile('\n    ^\\s*\n    (?:\n        let\'?s\\s+do\\s+|       # "let\'s do NC"\n        how\\s+about\\s+|        # "how about NC"\n        what\\s+about\\s+|       # "what about TX"\n        show\\s+me\\s+|          # "show me TX"\n        try\\s+|                # "try TX"\n    )?\n    (\n        # Full state names — pulled from _STATE_NAME_TO_CODE keys\n        alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|\n        florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|\n        louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|\n        missouri|montana|nebraska|nevada|new\\s+hampshire|new\\s+jersey|\n        new\\s+mexico|new\\s+york|north\\s+carolina|north\\s+dakota|ohio|oklahoma|\n        oregon|pennsylvania|rhode\\s+island|south\\s+carolina|south\\s+dakota|\n        tennessee|texas|utah|vermont|virginia|washington|west\\s+virginia|\n        wisconsin|wyoming\n        |\n        # 2-letter codes — must be uppercase to avoid matching common words\n        AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|\n        MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|\n        VT|VA|WA|WV|WI|WY\n    )\n    \\s*\n    (?:please|pls|now|maybe)?    # optional polite trailer\n    [.!?]?\n    \\s*$\n    ', re.IGNORECASE | re.VERBOSE)

def detect_bare_state_name(user_input: str) -> bool:
    if not isinstance(user_input, str):
        return False
    s = user_input.strip()
    if not s or len(s) > 35:
        return False
    return bool(_BARE_STATE_NAME_RE.match(s))
_METRIC_FILTER_PATTERNS: list[tuple[str, re.Pattern]] = [('PPA', re.compile('(?:ppa|price[\\s-]per[\\s-]acre|\\$/\\s*acre|price[\\s-]a[\\s-]acre)\\s*(?:of\\s+)?(under|over|above|below|less\\s+than|more\\s+than|<=?|>=?|=)?\\s*\\$?\\s*([\\d,]+(?:\\.\\d+)?)\\s*k?', re.IGNORECASE)), ('PPA', re.compile('(under|over|above|below|less\\s+than|more\\s+than)\\s+\\$\\s*([\\d,]+(?:\\.\\d+)?)\\s*k?\\s*(?:/\\s*acre|per\\s+acre)', re.IGNORECASE)), ('DOM', re.compile('(?:dom|days[\\s-]on[\\s-]market|days[\\s-]to[\\s-]sell)\\s*(?:of\\s+)?(under|over|above|below|less\\s+than|more\\s+than|<=?|>=?|=)?\\s*(\\d+)\\s*(?:days?)?', re.IGNORECASE)), ('density', re.compile('(?:density|pop[/\\s]*sqmi|pop\\s+per\\s+sq\\s*mi)\\s*(?:of\\s+)?(under|over|above|below|less\\s+than|more\\s+than|<=?|>=?|=)?\\s*(\\d+(?:\\.\\d+)?)', re.IGNORECASE)), ('STR', re.compile('(?:str|sell[\\s-]through(?:\\s+rate)?)\\s*(?:of\\s+)?(under|over|above|below|less\\s+than|more\\s+than|<=?|>=?|=)?\\s*(\\d+(?:\\.\\d+)?)\\s*%?', re.IGNORECASE)), ('MoS', re.compile('(?:mos|months[\\s-]of[\\s-]supply|months[\\s-]supply)\\s*(?:of\\s+)?(under|over|above|below|less\\s+than|more\\s+than|<=?|>=?|=)?\\s*(\\d+(?:\\.\\d+)?)\\s*(?:months?)?', re.IGNORECASE)), ('AR', re.compile('(?:ar|absorption(?:\\s+rate)?)\\s*(?:of\\s+)?(under|over|above|below|less\\s+than|more\\s+than|<=?|>=?|=)?\\s*(\\d+(?:\\.\\d+)?)\\s*%?', re.IGNORECASE))]
_COLLOQUIAL_DENSITY: list[tuple[re.Pattern, str, float]] = [(re.compile('\\b(?:very\\s+rural|remote|sparsely\\s+populated|sparse)\\b', re.IGNORECASE), 'under', 50.0), (re.compile('\\b(?:low[\\s-]density|uncrowded)\\b', re.IGNORECASE), 'under', 150.0), (re.compile('\\b(?:rural|fairly\\s+rural)\\b', re.IGNORECASE), 'under', 100.0), (re.compile('\\b(?:urban|metro|densely\\s+populated|high[\\s-]density)\\b', re.IGNORECASE), 'over', 500.0)]

def extract_prior_metric_filters(text: str) -> list[dict]:
    if not isinstance(text, str) or not text.strip():
        return []
    hits: list[dict] = []
    seen_metrics: set[str] = set()
    for metric, pattern in _METRIC_FILTER_PATTERNS:
        if metric in seen_metrics:
            continue
        m = pattern.search(text)
        if not m:
            continue
        operator = (m.group(1) or '').strip().lower()
        raw_value = (m.group(2) or '').strip()
        value_str = raw_value.replace(',', '')
        is_kilo = text[m.start():m.end()].lower().endswith('k')
        try:
            value = float(value_str)
            if is_kilo:
                value *= 1000
        except ValueError:
            continue
        hits.append({'metric': metric, 'operator': operator or '(implied)', 'value': value, 'raw': m.group(0).strip()})
        seen_metrics.add(metric)
    if 'density' not in seen_metrics:
        for pat, op, val in _COLLOQUIAL_DENSITY:
            m = pat.search(text)
            if m:
                hits.append({'metric': 'density', 'operator': op, 'value': val, 'raw': m.group(0).strip()})
                break
    return hits
_COUNTY_PHRASE_RE = re.compile("([A-Za-z][A-Za-z.'\\-]*(?:\\s+[A-Za-z][A-Za-z.'\\-]*){0,2})\\s+count(?:y|ies)\\b", re.IGNORECASE)
_COUNTY_PHRASE_STOPWORDS = frozenset({'for', 'the', 'same', 'do', 'in', 'a', 'an', 'to', 'that', 'this', 'of', 'and', 'now', 'me', 'show', 'pull', 'get', 'give', 'on', 'with', 'about', 'thing', 'one', 'next', 'also', 'then', 'over', 'run', 'it', 'what', 'which', 'any', 'near', 'nearby', 'around', 'some', 'are', 'there'})
_CODE_TO_STATE_NAME = {code: name.title() for name, code in _STATE_NAME_TO_CODE.items()}

def _extract_county_phrase(text: str) -> Optional[str]:
    if not isinstance(text, str) or not text:
        return None
    m = _COUNTY_PHRASE_RE.search(text)
    if not m:
        return None
    words = m.group(1).split()
    while words and words[0].lower() in _COUNTY_PHRASE_STOPWORDS:
        words.pop(0)
    phrase = ' '.join(words).strip()
    return phrase or None

def resolve_inherited_county(county_phrase: str, state: str) -> Optional[str]:
    from services.fips_lookup import string_to_fips, suggest_counties_in_state
    if not county_phrase or not state:
        return None
    words = county_phrase.split()
    for start in range(len(words)):
        cand = ' '.join(words[start:])
        if string_to_fips(cand, state):
            return cand.strip().title()
        close = suggest_counties_in_state(cand, state, n=3, cutoff=0.8)
        if len(close) == 1:
            return close[0]
    return None

def build_inheritance_directive(prior_dsl: 'dict | None', raw_message: str | None) -> Optional[str]:
    from services.conversation_state import extract_dsl_state, _distinct_states_in_message
    state = extract_dsl_state(prior_dsl)
    if not state:
        return None
    if _distinct_states_in_message(raw_message):
        return None
    phrase = _extract_county_phrase(raw_message or '')
    if not phrase:
        return None
    state = state.upper()
    state_name = _CODE_TO_STATE_NAME.get(state, state)
    resolved = resolve_inherited_county(phrase, state)
    head = f'SCOPE CONTINUATION (the user did NOT name a new state this turn): the previous turn was scoped to {state_name} ({state}); this turn continues in {state}. Do NOT switch to a different state.'
    if resolved:
        from services.fips_lookup import string_to_fips
        fips = string_to_fips(resolved, state)
        fips_note = f' (FIPS {fips})' if fips else ''
        body = f' The county named ("{phrase}") resolves to {resolved} County, {state}{fips_note} — scope the query to that county in {state}. Treat any spelling difference as a typo for {resolved} County, {state}.'
    else:
        body = f' Resolve any county name in this turn — including a misspelling — to a county in {state}; never resolve it to a county in another state.'
    logger.info('V1 state inheritance: phrase=%r prior_state=%s resolved=%r', phrase, state, resolved)
    return head + body

def augment_with_substate_region(user_input: str, directive_only: bool=False) -> str:
    if not isinstance(user_input, str) or not user_input.strip():
        return None if directive_only else user_input
    from services.fips_lookup import detect_substate_region, get_fips_by_region
    detected = detect_substate_region(user_input)
    if detected is None:
        return None if directive_only else user_input
    state, region = detected
    fips_list = get_fips_by_region(state, region)
    if not fips_list:
        return None if directive_only else user_input
    fips_preview = fips_list[:100]
    fips_str = ', '.join(fips_preview)
    _names = []
    try:
        from services.fips_lookup import fips_to_county_name_strict
        for _f in fips_preview:
            _n = fips_to_county_name_strict(_f)
            if _n:
                _names.append(_n.split(',')[0].strip())
    except Exception:
        _names = []
    if _names and len(_names) == len(fips_preview):
        directive = f"""[Sub-state region detected: {region} ({state}). Scope the DSL to ONLY these {len(fips_preview)} counties, and no other {state} counties. On census_population use `terms: {{"fips": [...]}}` with: {fips_str}. On market_research_index use `terms: {{"county_name": [...]}}` with: {', '.join(_names)} — NEVER filter market_research_index by fips.]"""
    else:
        directive = f'[Sub-state region detected: {region} ({state}). Scope the DSL to ONLY these {len(fips_preview)} counties (FIPS: {fips_str}) and no other {state} counties. Use `terms: {{"fips": [...]}}` on census_population; on market_research_index filter by county_name instead.]'
    logger.info("Phase 9.25 substate region: '%s' → %s %s, %d FIPS scoped", user_input.strip()[:50], state, region, len(fips_preview))
    if directive_only:
        return directive
    augmented = user_input + '\n\n' + directive
    return augmented

def build_region_directive(user_input: str):
    if not isinstance(user_input, str) or not user_input.strip():
        return None
    out = augment_with_substate_region(user_input, directive_only=True)
    return out if out and out != user_input else None

def _augment_bare_state_with_filters(user_input: str, conversation_history: list[dict]) -> str:
    prior_user_text = ''
    prior_assistant_text = ''
    for turn in reversed(conversation_history):
        role = turn.get('role')
        content = turn.get('content') or ''
        if role == 'user' and (not prior_user_text):
            prior_user_text = content
        elif role == 'assistant' and (not prior_assistant_text):
            prior_assistant_text = content
        if prior_user_text and prior_assistant_text:
            break
    filters = extract_prior_metric_filters(prior_user_text)
    if not filters:
        filters = extract_prior_metric_filters(prior_assistant_text)
    if not filters:
        return user_input
    filter_strs = []
    for f in filters:
        op = f['operator']
        val = f['value']
        if f['metric'] == 'PPA':
            val_str = f'${val:,.0f}'
        elif f['metric'] in ('STR', 'AR'):
            val_str = f'{val:.0f}%'
        else:
            val_str = f'{val:.0f}'
        filter_strs.append(f"{f['metric']} {op} {val_str}")
    directive = f"[Inherited metric filters from prior turn: {', '.join(filter_strs)}. The DSL MUST apply these filters to the new state-scoped query. The user is refining the prior turn's question by changing the state; the metric thresholds carry over.]"
    augmented = user_input + '\n\n' + directive
    logger.info("Phase 9.24 metric inheritance: augmented bare-state '%s' with %d filters: %s", user_input.strip()[:30], len(filters), filter_strs)
    return augmented
