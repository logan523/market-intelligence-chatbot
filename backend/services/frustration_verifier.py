from __future__ import annotations
import re
_FILTER_NAME_PATTERNS: list[tuple[str, re.Pattern, re.Pattern]] = [('DOM', re.compile('\\b(dom|days[\\s-]on[\\s-]market|days[\\s-]to[\\s-]sell|days[\\s-]selling)\\b', re.IGNORECASE), re.compile('\\b(dom|days[\\s-]on[\\s-]market)\\b[^.]{0,40}[<>=≤≥]\\s*\\d+|\\b(dom|days[\\s-]on[\\s-]market)\\b\\s+(under|over|above|below|less\\s+than|more\\s+than)\\s+\\d+|under\\s+\\d+\\s+days|less\\s+than\\s+\\d+\\s+days', re.IGNORECASE)), ('density', re.compile('\\b(density|pop[/\\s]+per[/\\s]+sq[\\s\\.]*mi|pop[/]sqmi|population\\s+density|pop\\s+density|sq\\s+mi|sqmi)\\b', re.IGNORECASE), re.compile('\\b(density|pop[/\\s]*sqmi|pop\\s+per\\s+sq\\s*mi)\\b[^.]{0,40}[<>=≤≥]\\s*\\d+|under\\s+\\d+\\s*(pop[/\\s]*sqmi|density|/\\s*sqmi)|less\\s+than\\s+\\d+\\s*(pop[/\\s]*sqmi|density)', re.IGNORECASE)), ('PPA', re.compile('\\b(ppa|price[\\s-]per[\\s-]acre|price[/]acre|\\$/\\s*acre|price\\s+a\\s+acre)\\b', re.IGNORECASE), re.compile('\\b(ppa|price[\\s-]per[\\s-]acre|\\$/\\s*acre)\\b[^.]{0,40}[<>=≤≥]\\s*\\$?\\s*\\d|under\\s+\\$\\s*[\\d,]+\\s*(/\\s*acre|per\\s+acre|ppa)', re.IGNORECASE)), ('STR', re.compile('\\b(str|sell[\\s-]through(\\s+rate)?)\\b', re.IGNORECASE), re.compile('\\b(str|sell[\\s-]through)\\b[^.]{0,40}[<>=≤≥]\\s*\\d|(above|over|under|below)\\s+\\d+\\s*%?\\s*(str|sell[\\s-]through)', re.IGNORECASE)), ('MoS', re.compile('\\b(mos|months\\s+of\\s+supply|months[\\s-]supply)\\b', re.IGNORECASE), re.compile('\\b(mos|months\\s+of\\s+supply)\\b[^.]{0,40}[<>=≤≥]\\s*\\d|under\\s+\\d+\\s+months', re.IGNORECASE)), ('AR', re.compile('\\b(absorption[\\s-]rate|absorption)\\b', re.IGNORECASE), re.compile('\\b(absorption[\\s-]rate|absorption)\\b[^.]{0,40}[<>=≤≥]\\s*\\d', re.IGNORECASE)), ('growth', re.compile('\\b(population\\s+growth|growth\\s+rate|growing|grew)\\b', re.IGNORECASE), re.compile('\\b(growth|growing)\\b[^.]{0,40}[<>=≤≥]\\s*\\d|grew\\s+(by\\s+)?\\d+%?|fastest[\\s-]growing|growth\\s+(over|above|under)\\s+\\d', re.IGNORECASE)), ('price', re.compile('\\b(price\\s+filter|price\\s+cap|price\\s+ceiling|under\\s+\\$|price\\s+limit)\\b', re.IGNORECASE), re.compile('\\bunder\\s+\\$\\s*[\\d,]+\\b(?!\\s*(/\\s*acre|per\\s+acre))|\\bprice\\b[^.]{0,40}[<>=≤≥]\\s*\\$?\\s*\\d', re.IGNORECASE)), ('acreage', re.compile('\\b(acreage|acres|lot[\\s-]size|parcel\\s+size)\\b', re.IGNORECASE), re.compile('\\b\\d+\\s*(\\+|-\\s*\\d+)?\\s*acres?\\b|(over|above|under|below|less\\s+than|more\\s+than)\\s+\\d+\\s+acres?\\b|\\bacreage\\b[^.]{0,40}[<>=≤≥]\\s*\\d', re.IGNORECASE))]
_FRUSTRATION_PATTERNS: tuple[re.Pattern, ...] = (re.compile("\\byou\\s+(didn'?t|did\\s+not)\\s+(include|apply|use|address|filter)\\b", re.IGNORECASE), re.compile('\\byou\\s+(dropped|missed|ignored|skipped|forgot)\\b', re.IGNORECASE), re.compile('\\bplease\\s+actually\\s+(answer|filter|include)\\b', re.IGNORECASE), re.compile("\\bthat'?s\\s+not\\s+what\\s+i\\s+asked\\b", re.IGNORECASE), re.compile("\\bwhere'?s?\\s+the\\s+\\w+\\s+filter\\b", re.IGNORECASE), re.compile('\\bi\\s+(told|said|asked)\\s+you\\b.*\\b(under|less|fewer|more|above|below)\\b', re.IGNORECASE))

def is_frustration_message(message: str | None) -> bool:
    if not message:
        return False
    return any((p.search(message) for p in _FRUSTRATION_PATTERNS))

def extract_complained_filter_names(complaint: str | None) -> list[str]:
    if not complaint or not complaint.strip():
        return []
    found: list[str] = []
    seen: set[str] = set()
    for canonical, complaint_pattern, _applied in _FILTER_NAME_PATTERNS:
        if canonical in seen:
            continue
        if complaint_pattern.search(complaint):
            found.append(canonical)
            seen.add(canonical)
    return found
_RENDER_VISIBILITY_PATTERNS: dict[str, re.Pattern] = {'DOM': re.compile('\\b(dom|days[\\s-]on[\\s-]market|days[\\s-]to[\\s-]sell)\\b|\\b\\d+\\s*days?\\b|\\|\\s*\\*?\\s*dom\\b', re.IGNORECASE), 'density': re.compile('\\b\\d+(?:\\.\\d+)?\\s*(?:pop[/\\s]*sqmi|/\\s*sqmi)\\b|\\bpop[/\\s]*sqmi\\b\\s*\\d|\\b\\d+(?:\\.\\d+)?\\s*per\\s+sq\\s*mi\\b|\\|\\s*\\*?\\s*(density|pop[/\\s]*sqmi)\\b', re.IGNORECASE), 'PPA': re.compile('\\$\\s*[\\d,]+(?:\\.\\d+)?\\s*(?:/\\s*acre|per\\s+acre|/acre)|\\bppa\\b\\s*[\\$\\d]|\\|\\s*\\*?\\s*(ppa|price[\\s-]per[\\s-]acre|\\$/\\s*acre)\\b', re.IGNORECASE), 'STR': re.compile('\\b(str|sell[\\s-]through)\\b\\s*[:=]?\\s*\\d|\\b\\d+(?:\\.\\d+)?\\s*%\\s*(str|sell[\\s-]through)|\\b(str|sell[\\s-]through)\\b[^.]{0,80}\\d+(?:\\.\\d+)?\\s*%|\\|\\s*\\*?\\s*(str|sell[\\s-]through)\\b', re.IGNORECASE), 'MoS': re.compile('\\b(mos|months[\\s-]of[\\s-]supply|months[\\s-]supply)\\b\\s*[:=]?\\s*\\d|\\b\\d+(?:\\.\\d+)?\\s*months?\\b|\\|\\s*\\*?\\s*(mos|months\\s+of\\s+supply)\\b', re.IGNORECASE), 'AR': re.compile('\\b(ar|absorption(?:\\s+rate)?)\\b\\s*[:=]?\\s*\\d|\\b\\d+(?:\\.\\d+)?\\s*%\\s*(ar|absorption)|\\|\\s*\\*?\\s*(ar|absorption)\\b', re.IGNORECASE), 'growth': re.compile('\\b(growth|growing)\\b[^.]{0,30}\\d+(?:\\.\\d+)?\\s*%|\\b\\d+(?:\\.\\d+)?\\s*%\\s*growth\\b|\\bgrew\\s+(by\\s+)?\\d|\\|\\s*\\*?\\s*growth\\s*(rate)?\\s*(\\d+\\s*yr)?\\b', re.IGNORECASE), 'price': re.compile('\\$\\s*[\\d,]+(?!\\s*/\\s*acre|\\s*per\\s+acre)|\\|\\s*\\*?\\s*(price|list\\s+price|median\\s+price)\\b', re.IGNORECASE), 'acreage': re.compile('\\b\\d+\\s*(?:\\+|-\\s*\\d+)?\\s*acres?\\b|\\|\\s*\\*?\\s*(acres?|lot\\s+size)\\b', re.IGNORECASE)}

def check_filter_rendered_in_prose(filter_name: str, prior_assistant_msg: str | None) -> bool:
    if not prior_assistant_msg or not prior_assistant_msg.strip():
        return False
    pattern = _RENDER_VISIBILITY_PATTERNS.get(filter_name)
    if pattern is None:
        return True
    return bool(pattern.search(prior_assistant_msg))

def verify_filter_applied_in_prior_turn(filter_names: list[str], prior_assistant_msg: str | None, prior_dsl: dict | None=None) -> dict[str, bool]:
    if not filter_names:
        return {}
    dsl_applied: set[str] = set()
    if prior_dsl is not None and isinstance(prior_dsl, dict):
        dsl_applied = extract_applied_filters_from_dsl(prior_dsl)
    result: dict[str, bool] = {}
    if not prior_assistant_msg or not prior_assistant_msg.strip():
        for name in filter_names:
            result[name] = name in dsl_applied
        return result
    by_name = {name: applied for name, _complaint, applied in _FILTER_NAME_PATTERNS}
    for name in filter_names:
        if name in dsl_applied:
            result[name] = True
            continue
        applied = by_name.get(name)
        if applied is None:
            result[name] = False
            continue
        result[name] = bool(applied.search(prior_assistant_msg))
    return result

def build_frustration_verdict(user_message: str | None, prior_assistant_msg: str | None, prior_dsl: dict | None=None) -> dict | None:
    if not is_frustration_message(user_message):
        return None
    filters = extract_complained_filter_names(user_message)
    if not filters:
        return None
    verdict = verify_filter_applied_in_prior_turn(filters, prior_assistant_msg, prior_dsl=prior_dsl)
    if prior_dsl is not None and prior_assistant_msg:
        source = 'both'
    elif prior_dsl is not None:
        source = 'dsl'
    else:
        source = 'prose'
    dsl_filters: set[str] = set()
    if prior_dsl is not None and isinstance(prior_dsl, dict):
        dsl_filters = extract_applied_filters_from_dsl(prior_dsl)
    verdict_status: dict[str, str] = {}
    for name in filters:
        in_dsl = name in dsl_filters
        rendered = check_filter_rendered_in_prose(name, prior_assistant_msg)
        if in_dsl and rendered:
            verdict_status[name] = 'applied'
        elif in_dsl and (not rendered):
            verdict_status[name] = 'applied_but_not_rendered'
        else:
            verdict_status[name] = 'missing'
    if prior_dsl is not None:
        verdict = {name: verdict_status[name] == 'applied' for name in filters}
    any_unrendered = any((v == 'applied_but_not_rendered' for v in verdict_status.values()))
    return {'filters': filters, 'verdict': verdict, 'verdict_status': verdict_status, 'any_present': any(verdict.values()), 'any_missing': any((not v for v in verdict.values())), 'any_unrendered': any_unrendered, 'source': source}
_DSL_FIELD_TO_FILTER: dict[str, str] = {'days_on_market': 'DOM', 'dom_median': 'DOM', 'price_per_acre': 'PPA', 'ppa_median': 'PPA', 'list_price': 'price', 'price_median': 'price', 'acres': 'acreage', 'lot_size_acres': 'acreage', 'absorption_rate': 'AR', 'ar_value': 'AR', 'str_value': 'STR', 'sell_through_rate': 'STR', 'mos_value': 'MoS', 'months_supply': 'MoS'}
_DSL_SCRIPT_SIGNALS: list[tuple[str, str]] = [('y2024_val', 'density'), ('y2013_val', 'growth')]

def _walk_dsl_collect_fields(node, filters_out: set[str], scripts_out: list[str]) -> None:
    if isinstance(node, dict):
        for clause_key in ('range', 'term', 'terms'):
            sub = node.get(clause_key)
            if isinstance(sub, dict):
                for field_name in sub.keys():
                    canonical = _DSL_FIELD_TO_FILTER.get(field_name)
                    if canonical:
                        filters_out.add(canonical)
        for agg_key in ('bucket_selector', 'bucket_script'):
            sub = node.get(agg_key)
            if isinstance(sub, dict):
                script = sub.get('script')
                if isinstance(script, dict):
                    src = script.get('source') or script.get('inline')
                    if isinstance(src, str):
                        scripts_out.append(src)
                elif isinstance(script, str):
                    scripts_out.append(script)
                bp = sub.get('buckets_path')
                if isinstance(bp, dict):
                    scripts_out.extend((str(v) for v in bp.values()))
        for v in node.values():
            _walk_dsl_collect_fields(v, filters_out, scripts_out)
    elif isinstance(node, list):
        for item in node:
            _walk_dsl_collect_fields(item, filters_out, scripts_out)

def extract_applied_filters_from_dsl(dsl: dict | None) -> set[str]:
    if not isinstance(dsl, dict):
        return set()
    filters_out: set[str] = set()
    scripts_out: list[str] = []
    _walk_dsl_collect_fields(dsl, filters_out, scripts_out)
    combined = ' '.join(scripts_out)
    if 'y2024_val' in combined and 'sqmi_val' in combined:
        filters_out.add('density')
    if 'y2024_val' in combined and 'y2013_val' in combined:
        filters_out.add('growth')
    return filters_out
