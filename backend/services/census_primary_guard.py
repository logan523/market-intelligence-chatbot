from __future__ import annotations
import json
import re
from typing import Any, Final, Iterable, Optional
_DENSITY_TOKENS: Final[re.Pattern] = re.compile('\\bdensity\\b|pop\\s*/\\s*sq\\s*mi|per\\s+sq(?:uare)?\\s*\\.?\\s*mi(?:le)?|\\bsparsely\\s+populated\\b|\\brural\\b', re.IGNORECASE)
_EXPLICIT_THRESHOLD: Final[re.Pattern] = re.compile('(?:under|below|less\\s+than|fewer\\s+than|<\\s*=?|at\\s+most|no\\s+more\\s+than|over|above|greater\\s+than|more\\s+than|>\\s*=?|at\\s+least)\\s*[\\$]?\\s*\\d[\\d,\\.]*', re.IGNORECASE)
MARKET_METRIC_TOKENS: Final[frozenset[str]] = frozenset({'dom', 'str', 'absorption_rate', 'mos', 'ppa', 'median_price', 'listing_volume', 'sold_count', 'active_count', 'inventory', 'out_of_state_owner', 'vacant_rate', 'price_growth', 'velocity', 'affordability', 'flipping', 'buy_and_hold'})
_MARKET_METRICS = MARKET_METRIC_TOKENS
_CENSUS_FIELDS: Final[tuple[str, ...]] = ('sqmi', 'y2024', 'y2023', 'y2013', 'y2014', 'zip_id', 'density')

def _mentions_density(message: Optional[str]) -> bool:
    if not message:
        return False
    return bool(_DENSITY_TOKENS.search(message)) and bool(_EXPLICIT_THRESHOLD.search(message))

def _mentions_market_metric(metrics_mentioned: Optional[Iterable[str]]) -> bool:
    if not metrics_mentioned:
        return False
    return any((str(m).strip().lower() in _MARKET_METRICS for m in metrics_mentioned))

def dsl_has_census_side(dsl: Any) -> bool:
    if not dsl:
        return False
    blob = json.dumps(dsl).lower()
    return any((f in blob for f in _CENSUS_FIELDS))

def needs_census_primary_retry(message: Optional[str], metrics_mentioned: Optional[Iterable[str]], dsl: Any) -> bool:
    if not _mentions_density(message):
        return False
    if not _mentions_market_metric(metrics_mentioned):
        return False
    return not dsl_has_census_side(dsl)
CENSUS_PRIMARY_DIRECTIVE: Final[str] = 'The previous DSL dropped the population/density constraint the user asked for, which is the single failure mode the CENSUS-PRIMARY RULE exists to prevent: the answer would list counties that do NOT satisfy the user\'s density filter. Re-emit a POPULATION-ONLY (census-primary) DSL against census_population: filter to the requested geography AND the density/population constraint, and aggregate by fips. Do NOT encode the market metrics — the pipeline joins those in from market_research using the FIPS list your query returns.\n\nA prose restatement of the rule was not enough on its own, so here is the EXACT SHAPE to emit (this is a real, working census-primary DSL for Georgia with a density ceiling; change the fips range, the threshold and the comparison operator to match the user\'s request):\n{\n  "query": {"bool": {"filter": [\n    {"range": {"fips": {"gte": 13000, "lt": 14000}}},\n    {"term": {"zip_id": 0}}\n  ]}},\n  "size": 0,\n  "aggs": {"by_county": {\n    "terms": {"field": "fips", "size": 200},\n    "aggs": {\n      "y2024_val": {"avg": {"field": "y2024"}},\n      "sqmi_val": {"avg": {"field": "sqmi"}},\n      "density_calc": {"bucket_script": {\n        "buckets_path": {"pop": "y2024_val", "area": "sqmi_val"},\n        "script": "(params.area == null || params.pop == null) ? null : (params.pop / params.area)"}},\n      "density_gate": {"bucket_selector": {\n        "buckets_path": {"d": "density_calc"},\n        "script": "params.d != null && params.d < 150"}}\n    }\n  }}\n}\nEmit ONLY the census-primary DSL. Do not add mls_* fields, price aggregations or property-type filters — those belong to the market half, which the pipeline adds after your query returns its FIPS list.'
