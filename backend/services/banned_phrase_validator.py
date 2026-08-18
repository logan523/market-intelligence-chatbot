from __future__ import annotations
import re
from dataclasses import dataclass
from typing import Final
_BANNED_PHRASES: Final[tuple[tuple[str, str], ...]] = (("sellers?\\s{1,3}can(?:'?t|\\s{0,3}not|\\s{0,3}'\\s{0,3}t)\\s{1,3}keep\\s{1,3}up", 'the market shows strong demand'), ('motivated-sellers?', 'higher-seller-activity'), ('motivated\\s{1,3}sellers?', 'there may be higher seller activity'), ('land\\s{1,3}moves\\s{1,3}quickly', 'faster land turnover than comparable counties'), ('moves\\s{1,3}quickly\\s{1,3}once\\s{1,3}you\\s{1,3}acquire', 'shorter resale timelines than comparable markets'), ('screaming\\s{1,3}opportunity', 'an opportunity worth a closer look'), ('aggressive\\s{1,3}buyer\\s{1,3}competition', 'stronger buyer interest than comparable markets'), ('fast\\s{1,3}capital\\s{1,3}turnover', 'shorter holding periods'), ('exceptional\\s{1,3}demand', 'demand exceeds typical levels'), ('\\bES\\s{1,3}results?\\b', 'underlying data'), ('\\bElasticsearch\\s{1,3}results?\\b', 'underlying data'), ('\\bfrom\\s{1,3}the\\s{1,3}ES\\s{1,3}(?:query|results?|data)\\b', 'from the underlying data'), ('\\b(?:the|each|an?|this)\\s{1,3}ES\\s{1,3}(?:query|response|payload)\\b', 'the data response'), ('\\bthe\\s{1,3}aggregation\\s{1,3}(?:returned|produced|yielded|failed|came\\s{1,3}back)\\b', 'the data returned'), ('\\bbucketing\\b', 'grouping'), ('\\bDSL\\s{1,3}query\\b', 'query'), ('\\bDSL\\b', 'query'), ('\\b(?:ES|Elasticsearch)\\s{1,3}indexing\\b', 'data processing'), ('(?:Verify|View)\\s{1,3}on\\s{1,3}Portal:?\\s{0,3}\\(SKIP_PORTAL_LINK\\)', ''), ('\\(SKIP_PORTAL_LINK\\)', ''), ('render\\s{1,3}truth\\s{1,3}set', 'underlying data'), ('truth\\s{1,3}set', 'underlying data'), ('pipeline\\s{1,3}notes', 'data checks'), ('pipeline\\s{1,3}note', 'data check'), ('\\bes_results\\b', 'the results'), ('\\bderived_metrics\\b', 'the computed metrics'), ('<<INSERT_TABLE>>', ''), ('[Vv]acant\\s{1,3}land\\s{1,3}dominates(?:\\s{1,3}the\\s{1,3}set)?', 'Most of these are raw land'), ('(?:[Aa]bout|[Rr]oughly|[Aa]round|[Nn]early)?\\s{0,3}\\d{1,3}%\\s{1,3}(?:of\\s{1,3}(?:these|them)\\s{1,3})?(?:are|is)\\s{1,3}vacant', 'many of these are raw land'), ('(?:mostly|mainly|largely|predominantly)\\s{1,3}vacant(?:\\s{1,3}land)?', 'mostly raw land'))

def _accept_hyphenated_compounds(pattern: str) -> str:
    return pattern.replace('\\s{1,3}', '[-\\s]{1,3}').replace('\\s{0,3}', '[-\\s]{0,3}')
_COMPILED: Final[tuple[tuple[re.Pattern, str], ...]] = tuple(((re.compile(_accept_hyphenated_compounds(pat), re.IGNORECASE), alt) for pat, alt in _BANNED_PHRASES))

@dataclass(frozen=True)
class BannedPhraseFinding:
    phrase: str
    span: tuple[int, int]
    suggested_alternative: str

def scan(response: str) -> list[BannedPhraseFinding]:
    if not response:
        return []
    findings: list[BannedPhraseFinding] = []
    for compiled, alternative in _COMPILED:
        for match in compiled.finditer(response):
            findings.append(BannedPhraseFinding(phrase=match.group(0), span=(match.start(), match.end()), suggested_alternative=alternative))
    return findings

def replace(response: str) -> str:
    if not response:
        return response
    result = response
    for compiled, alternative in _COMPILED:
        result = compiled.sub(alternative, result)
    return result
_STREAM_HOLDBACK: Final[int] = 48
_DYNAMIC_HOLDBACK_CEILING: Final[int] = 128
import logging
logger = logging.getLogger(__name__)

class StreamRedactor:
    __slots__ = ('_buf', '_hits', '_dynamic', '_holdback', '_dynamic_hits', '_rejected')

    def __init__(self) -> None:
        self._buf: str = ''
        self._hits: int = 0
        self._dynamic: tuple = ()
        self._holdback: int = _STREAM_HOLDBACK
        self._dynamic_hits: int = 0
        self._rejected: int = 0

    def arm(self, rules) -> None:
        try:
            from re import _parser as _sre
        except ImportError:
            import sre_parse as _sre
        accepted = []
        max_w = 0
        for r in rules or ():
            try:
                w = _sre.parse(r.pattern.pattern, r.pattern.flags).getwidth()[1]
            except Exception:
                w = _DYNAMIC_HOLDBACK_CEILING
            if w >= _DYNAMIC_HOLDBACK_CEILING:
                logger.warning('StreamRedactor.arm: rejected over-wide rule %s (width=%s)', getattr(r, 'source', '?'), w)
                self._rejected += 1
                continue
            accepted.append(r)
            max_w = max(max_w, w)
        self._dynamic = tuple(accepted)
        self._holdback = max(_STREAM_HOLDBACK, max_w + 1)

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ''
        self._buf += chunk
        if len(self._buf) <= self._holdback:
            return ''
        emit_boundary = len(self._buf) - self._holdback
        cut = emit_boundary
        for compiled, _alt in _COMPILED:
            for m in compiled.finditer(self._buf):
                if m.start() < emit_boundary < m.end():
                    cut = min(cut, m.start())
        for rule in self._dynamic:
            for m in rule.pattern.finditer(self._buf):
                if m.start() < emit_boundary < m.end():
                    cut = min(cut, m.start())
        head, self._buf = (self._buf[:cut], self._buf[cut:])
        return self._replace_and_count(head)

    def flush(self) -> str:
        head, self._buf = (self._buf, '')
        return self._replace_and_count(head)

    def _replace_and_count(self, text: str) -> str:
        if not text:
            return text
        result = text
        for compiled, alternative in _COMPILED:
            result, n = compiled.subn(alternative, result)
            self._hits += n
        for rule in self._dynamic:
            result, n = rule.pattern.subn(rule.replacement, result)
            self._dynamic_hits += n
        return result

    @property
    def hits(self) -> int:
        return self._hits

    @property
    def dynamic_hits(self) -> int:
        return self._dynamic_hits
