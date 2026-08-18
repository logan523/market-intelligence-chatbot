from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable, Literal
from pydantic import BaseModel, Field
from models.llm_schemas import ClassificationResult

@dataclass(frozen=True)
class SortInstruction:
    key: str
    direction: Literal['asc', 'desc']
TableFormat = Literal['narrow', 'wide', 'property', 'comp', 'multi_band']

class TableSpec(BaseModel):
    headers: list[str] = Field(..., description="Display column names, in display order (e.g. ['County', 'Density', 'STR', 'DOM', 'Listings']).")
    rows: list[list[str]] = Field(..., description="Per-row cell display strings, post-formatting (e.g. ['Cass, TX', '39.1', '50%', '92 days', '1,798']).")
    raw_rows: list[dict] = Field(default_factory=list, description='Per-row raw source data so invariants can compare against typed values rather than parsing display strings. Phase 45k.B.1: MANDATORY per eng-review B1 finding — `len(raw_rows) == len(rows)` enforced by test_table_spec_raw_rows_populated at B.2. The legacy shim leaves this empty; the typed renderer (B.2+) populates it.')
    sort_key: str | None = Field(default=None, description='Column name (one of headers) that the rows are sorted by. None if no sort was applied.')
    sort_dir: Literal['asc', 'desc'] | None = Field(default=None, description='Sort direction. None when sort_key is None.')
    format: TableFormat = Field(default='narrow', description="Layout discriminator. Drives table_to_markdown branching: 'narrow' = 7/8-col aggregate, 'wide' = 10-col market-driven, 'property' = property listings, 'comp' = comp/comparable rows, 'multi_band' = per-band sub-columns. Defaults to 'narrow' for backward compat with pre-cathedral shim-produced specs.")
    hide_null_applied: bool = Field(default=False, description="Phase 45k.B.2 — set True when the renderer pre-applied the _hide_universally_null_columns pass before emitting the spec. table_to_markdown's `hide_null=True` arg becomes a no-op when this is True, preventing the double-hide that breaks Phase 16d 'full-set column visibility' behavior on truth-set-filtered renders. Only render_aggregate_rows_from_truth currently sets this flag (others let table_to_markdown apply hide_null at emit-time per A3 eng-review lock).")

class ChartSpec(BaseModel):
    chart_type: Literal['bar', 'polar', 'line', 'doughnut']
    title: str
    metric_label: str = Field(..., description="Human-readable label for the metric (e.g. 'STR (%)', 'Median PPA ($)', 'DOM (days)').")
    metric_kind: Literal['count', 'percentage', 'currency', 'duration']
    labels: list[str] = Field(..., description='X-axis labels (county names, state names, etc.) in display order.')
    values: list[float] = Field(..., description='Bar heights (pre-clip). Same length as labels.')
    displayed_values: list[float] = Field(..., description='Post-clip-and-format values actually shown to user. Differs from values when outlier-clipping kicks in.')
    source_attributions: list[str] = Field(default_factory=list, description='Per-bar pointer back to ES bucket key for invariant cross-checks.')
    caption: str | None = Field(default=None, description="Human-readable summary under the chart (e.g. 'Top 3 counties account for 41% of total'). None means no caption.")
    y_cap: float | None = Field(default=None, description='Phase 26.H outlier-cap for bar y_scale.max. None means no cap. When set, chart_to_chartjs applies y_scale.max=y_cap + beginAtZero so the dominant bar clips visually while shorter bars remain visible. Mirrors chart_builder._compute_outlier_cap behavior.')
    orientation: Literal['vertical', 'horizontal'] = Field(default='vertical', description="Bar orientation. 'horizontal' (indexAxis:y) for geo rankings with >5 entries so long county names fit. Vertical is the default for everything else.")
    use_value_ranked_colors: bool = Field(default=False, description='When True, bars are colored by VALUE rank (gold #1 → green last) rather than position, so color reinforces the ranking. Gated to geo rankings.')
    rank_labels: list[str] = Field(default_factory=list, description="Per-bar rank/share text for tooltips (e.g. '#1 · 14% of total'), in the same order as labels. Empty = no rank tooltip.")
    subtitle: str | None = Field(default=None, description="One-line context under the title (e.g. 'Active land listings · lower = faster-moving market'). None = no subtitle.")
    reference_line: dict | None = Field(default=None, description="Benchmark line {'value': float, 'label': str} e.g. {'value': 150, 'label': 'GA median · 150d'}, drawn across the value axis. SINGLE SOURCE: bar_deltas MUST be computed against this exact value so the line and labels cannot drift. None = no line.")
    bar_deltas: list[str] = Field(default_factory=list, description="Per-bar signed-% vs reference_line.value (e.g. '+31%', '-19%'), same order as labels. Empty = no deltas.")
    legend: bool = Field(default=False, description='Show the Chart.js legend (multi-series lines + enriched bars). Default off preserves the minimal topographic look.')
    center_total: str | None = Field(default=None, description="Doughnut center label, explicitly scoped (e.g. '12,400 parcels in view') so the denominator is never mistaken for market size. Only read for chart_type='doughnut'. None = no center label.")
    series: list[dict] = Field(default_factory=list, description="Multi-series line data. Each item {'label': str, 'values': list[float], 'style': 'solid'|'dashed-faint'|'county'}. Empty = single-series (use `values`). Set only for the time-series trend charts (5-6).")
    annotations: list[dict] = Field(default_factory=list, description="Chart callouts, e.g. [{'text': '+36% YTD', 'anchor': 'top-right'}]. Suppressed on thin data. Empty = none.")

class ValidationResult(BaseModel):
    invariant_name: str
    passed: bool
    severity: Literal['block', 'mutate', 'log']
    message: str = Field(default='', description="Human-readable detail. For PASS: usually empty. For FAIL: explains what's wrong.")
    mutation_applied: bool = Field(default=False, description="True when severity=='mutate' AND validate() returned FAIL AND mutate() ran successfully.")

class RenderContext(BaseModel):
    classification: ClassificationResult
    dsl: dict = Field(default_factory=dict)
    es_response: dict = Field(default_factory=dict)
    truth_set: Any = Field(default=None, description='RenderTruthSet | None — typed as Any to avoid forward-ref cycle with services/render_truth_set.py')
    table_spec: TableSpec | None = None
    chart_specs: list[ChartSpec] = Field(default_factory=list)
    prose: str = ''
    prose_pre_mutation: str = ''
    primary_metric: str | None = Field(default=None, description="The user's filter metric, derived from classification.metrics_mentioned[0] if present. Used by sort-parity and column-presence invariants.")
    source_attributions: dict[str, str] = Field(default_factory=dict, description="Map from prose substring (or substring hash) to source data path (e.g. 'chart[0].labels[2]' for the 3rd bar of the 1st chart). Populated by Fix 4 prose-chart parity mutator.")
    validation_results: list[ValidationResult] = Field(default_factory=list)

    class Config:
        arbitrary_types_allowed = True
_RANKABLE_MARKET_METRICS = frozenset({'dom', 'str_pct', 'ar_pct', 'mos', 'ppa', 'price'})

def _first_rankable_market_metric(metrics_mentioned) -> str | None:
    if not metrics_mentioned:
        return None
    try:
        from services.narrow_table_header import normalize_metric_token
    except Exception:
        return None
    for tok in metrics_mentioned:
        try:
            canon = normalize_metric_token(tok)
        except Exception:
            continue
        if canon in _RANKABLE_MARKET_METRICS:
            return canon
    return None

def derive_primary_metric(classification: ClassificationResult) -> str | None:
    if isinstance(classification, dict):
        try:
            classification = ClassificationResult.model_validate(classification)
        except Exception:
            return None
    market_filters = classification.market_filters
    if market_filters is not None:
        for field_name in ('str_pct', 'ar_pct', 'mos', 'dom', 'ppa'):
            threshold = getattr(market_filters, field_name, None)
            if threshold is None:
                continue
            op = getattr(threshold, 'operator', None)
            val = getattr(threshold, 'value', None)
            min_v = getattr(threshold, 'min', None)
            max_v = getattr(threshold, 'max', None)
            if op is not None and val is not None:
                return field_name
            if min_v is not None or max_v is not None:
                return field_name
    pop_filter = classification.population_filter
    if pop_filter is not None and pop_filter.field:
        first_market = _first_rankable_market_metric(classification.metrics_mentioned)
        if first_market:
            return first_market
        return pop_filter.field
    metrics = classification.metrics_mentioned or []
    return metrics[0] if metrics else None

def empty_context(classification: ClassificationResult) -> RenderContext:
    return RenderContext(classification=classification, primary_metric=derive_primary_metric(classification))
