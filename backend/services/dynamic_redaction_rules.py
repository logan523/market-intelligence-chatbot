from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Final, Optional
_STALE_VALUE_RULE_CEILING: Final[int] = 8
_ATTRIBUTION_NOUNS = '(?:target|threshold|budget|limit|cap|ceiling|floor|cutoff|goal|max(?:imum)?|min(?:imum)?|benchmark|requirement|price\\s{1,3}point|number|figure|mark|criteri(?:on|a))'
_HIST_DOLLAR = re.compile('\\$\\s{0,1}(\\d{1,3}(?:,\\d{3}){0,6})(?:\\.\\d{1,2})?(?![\\d])')
_HIST_PERCENT = re.compile('(\\d{1,3}(?:\\.\\d{1,3})?)\\s{0,1}%')

@dataclass(frozen=True)
class DynamicRule:
    pattern: 're.Pattern[str]'
    replacement: str
    source: str

@dataclass
class TurnRedactionParams:
    stale_dollar_values: list[str] = field(default_factory=list)
    stale_percent_values: list[str] = field(default_factory=list)
    user_message_has_digits: bool = True
    status_hint: Optional[str] = None
    statuses_present: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {'stale_dollar_values': self.stale_dollar_values, 'stale_percent_values': self.stale_percent_values, 'user_message_has_digits': self.user_message_has_digits, 'status_hint': self.status_hint, 'statuses_present': self.statuses_present}

    @classmethod
    def from_dict(cls, d: dict) -> 'TurnRedactionParams':
        if not isinstance(d, dict):
            return cls()
        return cls(stale_dollar_values=[str(v) for v in d.get('stale_dollar_values') or []], stale_percent_values=[str(v) for v in d.get('stale_percent_values') or []], user_message_has_digits=bool(d.get('user_message_has_digits', True)), status_hint=d.get('status_hint'), statuses_present=[str(v).lower() for v in d.get('statuses_present') or []])

def _fmt_thousands(value: float) -> str:
    return format(int(round(value)), ',d')
_METRIC_TOKEN = '(?:STR|AR|MoS|DOM|PPA|price[\\s-]{1,3}per[\\s-]{1,3}acre)'

def stale_dollar_rule(formatted: str) -> DynamicRule:
    pat = '\\byour(\\s{1,3}\\$\\s{0,2}' + re.escape(formatted) + '(?:\\.\\d{1,2})?(?![,.\\d])\\s{0,3}(?:(?:per[\\s-]{1,3}|/\\s{0,2})acre)?\\s{1,3}(?:' + _METRIC_TOKEN + '\\s{1,3})?)' + _ATTRIBUTION_NOUNS + '\\b'
    return DynamicRule(re.compile(pat, re.IGNORECASE), 'the\\1figure', f'stale_threshold:${formatted}')

def stale_percent_rule(formatted: str) -> DynamicRule:
    pat = '\\byour(\\s{1,3}' + re.escape(formatted) + '(?:\\.\\d{1,2})?\\s{0,2}%\\s{1,3}(?:' + _METRIC_TOKEN + '\\s{1,3})?)' + _ATTRIBUTION_NOUNS + '\\b'
    return DynamicRule(re.compile(pat, re.IGNORECASE), 'the\\1figure', f'stale_threshold:{formatted}%')
_YOU_SPECIFIED_BEFORE = DynamicRule(re.compile('(\\b[\\d][\\d,]{0,9}(?:\\.\\d{1,2})?\\s{0,2}%?\\s{1,3}(?:threshold|filter|cutoff|criteri(?:on|a)|limit|floor|minimum|target)\\s{1,3})you\\s{1,3}specified\\b', re.IGNORECASE), '\\1I used', 'you_specified:before')
_YOU_SPECIFIED_AFTER = DynamicRule(re.compile('\\byou\\s{1,3}specified(\\s{1,3}(?:an?\\s{1,3})?[\\d][\\d,]{0,9}(?:\\.\\d{1,2})?\\s{0,2}%?)(?![\\d])', re.IGNORECASE), 'I used\\1', 'you_specified:after')
_DAY_SPAN = '(\\d{1,4}(?:\\s{0,3}[\\u2013\\u2014-]\\s{0,3}\\d{1,4})?\\s{1,3}days?)'
_SOLD_VERB = '(?:sold|closed)\\s{1,3}(?:in|within|after)\\s{1,3}(?:just\\s{1,3})?'
_SOLD_PLURAL = DynamicRule(re.compile('\\b(?:sales|sold\\s{1,3}(?:properties|parcels|listings)|properties|parcels|listings)\\s{1,3}(?:that\\s{1,3})?' + _SOLD_VERB + _DAY_SPAN, re.IGNORECASE), 'listings have been on the market for \\1', 'sold_noun_verb_on_unsold_set')
_SOLD_IN_N = DynamicRule(re.compile('\\b' + _SOLD_VERB + _DAY_SPAN, re.IGNORECASE), 'has been on the market for \\1', 'sold_verb_on_unsold_set')
_STATUS_CLAIM_WORDS: Final[tuple] = ('foreclosure', 'auction')

def status_absent_rule(word: str) -> DynamicRule:
    return DynamicRule(re.compile('\\b' + word.replace(' ', '\\s{1,3}') + '\\s{1,3}(propert(?:y|ies)|listings?|parcels?|sales?|deals?)\\b', re.IGNORECASE), '\\1', f'status_absent:{word}')

def compute_turn_redaction_params(message: str, conversation_history: Optional[list], status_hint: Optional[str], current_allowed_dollars: set, current_allowed_percents: set, statuses_present: Optional[list]=None) -> TurnRedactionParams:
    stale_d: list[str] = []
    stale_p: list[str] = []
    for turn in reversed(conversation_history or []):
        content = turn.get('content') if isinstance(turn, dict) else None
        if not isinstance(content, str):
            continue
        for m in _HIST_DOLLAR.finditer(content):
            v = float(m.group(1).replace(',', ''))
            f = _fmt_thousands(v)
            if v not in current_allowed_dollars and f not in stale_d:
                stale_d.append(f)
        for m in _HIST_PERCENT.finditer(content):
            v = float(m.group(1))
            f = m.group(1)
            if v not in current_allowed_percents and f not in stale_p:
                stale_p.append(f)
    return TurnRedactionParams(stale_dollar_values=stale_d[:_STALE_VALUE_RULE_CEILING], stale_percent_values=stale_p[:_STALE_VALUE_RULE_CEILING], user_message_has_digits=bool(re.search('\\d', message or '')), status_hint=status_hint, statuses_present=[str(v).lower() for v in statuses_present or []])

def build_dynamic_rules(params: TurnRedactionParams) -> list[DynamicRule]:
    rules: list[DynamicRule] = []
    for f in params.stale_dollar_values[:_STALE_VALUE_RULE_CEILING]:
        rules.append(stale_dollar_rule(f))
    for f in params.stale_percent_values[:_STALE_VALUE_RULE_CEILING]:
        rules.append(stale_percent_rule(f))
    if not params.user_message_has_digits:
        rules.append(_YOU_SPECIFIED_BEFORE)
        rules.append(_YOU_SPECIFIED_AFTER)
    _sold_in_data = any((st in ('sold', 'closed') for st in params.statuses_present or ()))
    if params.statuses_present and (not _sold_in_data):
        rules.append(_SOLD_PLURAL)
        rules.append(_SOLD_IN_N)
    for word in _STATUS_CLAIM_WORDS:
        if params.statuses_present and (not any((word in st for st in params.statuses_present))):
            rules.append(status_absent_rule(word))
    return rules

def apply_rules(text: str, rules: list[DynamicRule]) -> str:
    out = text
    for r in rules:
        out = r.pattern.sub(r.replacement, out)
    return out
