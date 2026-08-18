from __future__ import annotations
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Callable
logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class AssertionResult:
    ok: bool
    detail: str = ''

@dataclass(frozen=True)
class StartupAssertion:
    name: str
    check: Callable[[], AssertionResult]
    severity: str = 'critical'

@dataclass
class AssertionReport:
    all_ok: bool
    failures: list[tuple[str, str]] = field(default_factory=list)
    results: dict[str, bool] = field(default_factory=dict)

def run_startup_assertions(assertions: list[StartupAssertion]) -> AssertionReport:
    results: dict[str, bool] = {}
    failures: list[tuple[str, str]] = []
    for a in assertions:
        try:
            r = a.check()
        except Exception as e:
            results[a.name] = False
            failures.append((a.name, f'check raised: {type(e).__name__}: {e}'))
            logger.exception('Startup assertion %r raised an exception', a.name)
            continue
        results[a.name] = r.ok
        if not r.ok:
            failures.append((a.name, r.detail))
            logger.error('Startup assertion FAILED: name=%s detail=%s', a.name, r.detail)
    return AssertionReport(all_ok=not failures, failures=failures, results=results)

def _canonical_counties_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(here)
    return os.path.join(backend_dir, 'data', 'canonical_counties.json')

def _load_canonical_counties() -> list[dict]:
    path = _canonical_counties_path()
    with open(path, encoding='utf-8') as fh:
        payload = json.load(fh)
    counties = payload.get('counties')
    if not isinstance(counties, list):
        raise ValueError(f"canonical_counties.json malformed: 'counties' is not a list (path={path})")
    return counties

def _assert_canonical_counties_resolve() -> AssertionResult:
    try:
        counties = _load_canonical_counties()
    except Exception as e:
        return AssertionResult(ok=False, detail=f'could not load canonical_counties.json ({type(e).__name__}: {e}). Either the file is missing from the Docker image (stale layer cache?) or malformed. Cannot verify FIPS lookup is healthy without this file.')
    if not counties:
        return AssertionResult(ok=False, detail='canonical_counties.json has zero entries. At least one canonical FIPS code must be defined to verify FIPS lookup.')
    from services.fips_lookup import fips_to_county_name
    misses: list[str] = []
    for entry in counties:
        fips = entry.get('fips')
        expected_name = entry.get('expected_name')
        if not fips or not expected_name:
            return AssertionResult(ok=False, detail=f'canonical_counties.json entry missing fips or expected_name: {entry!r}')
        resolved = fips_to_county_name(fips)
        if not isinstance(resolved, str):
            misses.append(f'{fips}: lookup returned non-string {resolved!r}')
            continue
        if resolved.startswith('FIPS '):
            misses.append(f'{fips}: missed (got fallback {resolved!r})')
            continue
        if expected_name not in resolved:
            misses.append(f'{fips}: resolved to {resolved!r} but expected name {expected_name!r} not found')
    if misses:
        return AssertionResult(ok=False, detail=f'{len(misses)} of {len(counties)} canonical counties did not resolve correctly: ' + '; '.join(misses[:5]) + ('...' if len(misses) > 5 else ''))
    return AssertionResult(ok=True, detail='')
_MIN_FIPS_DICT_SIZE = 3000

def _assert_fips_dict_loaded() -> AssertionResult:
    from services.fips_lookup import _BY_FIPS
    size = len(_BY_FIPS)
    if size < _MIN_FIPS_DICT_SIZE:
        return AssertionResult(ok=False, detail=f'_BY_FIPS has {size} entries; expected >= {_MIN_FIPS_DICT_SIZE}. CSV is missing, truncated, or failed to load. Phase 21.B Step 2 origin: prod ran with size=0 because Docker layer cache lost us_counties.csv.')
    return AssertionResult(ok=True, detail='')
_MIN_KB_BYTES = 500

def _assert_knowledge_base_loaded() -> AssertionResult:
    here = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(here)
    kb_path = os.path.join(backend_dir, 'prompts', 'knowledge_base.md')
    if not os.path.isfile(kb_path):
        return AssertionResult(ok=False, detail=f"knowledge_base.md not found at {kb_path}. Either the file is missing from the Docker image (stale layer cache?) or deployment didn't include backend/data/. The bot will silently degrade to generic real-estate answers without it.")
    try:
        size = os.path.getsize(kb_path)
    except OSError as e:
        return AssertionResult(ok=False, detail=f'could not stat knowledge_base.md: {type(e).__name__}: {e}')
    if size < _MIN_KB_BYTES:
        return AssertionResult(ok=False, detail=f'knowledge_base.md is only {size} bytes (threshold {_MIN_KB_BYTES}). File likely truncated or stubbed. Healthy size is ~6 KB.')
    try:
        from prompts.system import _KNOWLEDGE_BASE
    except Exception as e:
        return AssertionResult(ok=False, detail=f'prompts.system failed to import: {type(e).__name__}: {e}. This usually means the knowledge_base.md load raised at module init.')
    if 'knowledge base file missing' in _KNOWLEDGE_BASE:
        return AssertionResult(ok=False, detail='prompts.system._KNOWLEDGE_BASE contains the fallback marker, meaning the file read failed at module import time even though the file exists on disk now. Check file permissions.')
    return AssertionResult(ok=True, detail='')

def _assert_anthropic_api_reachable() -> AssertionResult:
    import os
    try:
        from config import get_settings
        settings = get_settings()
        api_key = settings.anthropic_api_key
        if not api_key:
            from dotenv import dotenv_values
            vals = dotenv_values()
            api_key = vals.get('ANTHROPIC_API_KEY', '')
        if not api_key:
            return AssertionResult(ok=False, detail='ANTHROPIC_API_KEY not found in settings or .env')
        from services.anthropic_base import anthropic_base_url
        base_url = anthropic_base_url()
        import anthropic
        client = anthropic.Anthropic(api_key=api_key, base_url=base_url, timeout=15.0, max_retries=1)
        response = client.messages.create(model='claude-haiku-4-5-20251001', max_tokens=50, temperature=0.0, thinking={'type': 'disabled'}, messages=[{'role': 'user', 'content': 'Reply with exactly: OK'}])
        if not response.content:
            return AssertionResult(ok=False, detail='Anthropic API returned empty content')
        from anthropic.types import TextBlock
        text_blocks = [b for b in response.content if isinstance(b, TextBlock)]
        if not text_blocks:
            return AssertionResult(ok=False, detail=f'Anthropic API response contained no TextBlock. Content types: {[type(b).__name__ for b in response.content]}. The endpoint ({base_url}) may be routing through a proxy that returns thinking-only blocks.')
        result_text = text_blocks[0].text.strip()
        if 'OK' not in result_text:
            return AssertionResult(ok=False, detail=f"Anthropic API returned unexpected text: {result_text!r}. Expected 'OK'. The endpoint ({base_url}) may be routing to an incompatible model.")
        logger.info('Anthropic API reachable: base_url=%s model=%s tokens_used=%d', base_url, 'claude-haiku-4-5-20251001', response.usage.output_tokens)
        return AssertionResult(ok=True, detail='')
    except Exception as e:
        return AssertionResult(ok=False, detail=f'Anthropic API unreachable: {type(e).__name__}: {e}. Check ANTHROPIC_API_KEY, network, and base_url.')
PRODUCTION_ASSERTIONS: list[StartupAssertion] = [StartupAssertion(name='fips_canonical_counties', check=_assert_canonical_counties_resolve, severity='critical'), StartupAssertion(name='fips_dict_size', check=_assert_fips_dict_loaded, severity='critical'), StartupAssertion(name='knowledge_base_loaded', check=_assert_knowledge_base_loaded, severity='critical'), StartupAssertion(name='anthropic_api_reachable', check=_assert_anthropic_api_reachable, severity='critical')]
