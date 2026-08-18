from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True)
class DeadEndAnalysis:
    pre_filter_count: int
    survived_count: int
    total_dropped: int
    binding_kind: str
    binding_count: int
    note: str
    relaxable_filter: str | None

    @property
    def is_empty(self) -> bool:
        return self.survived_count == 0

def _binding_filter_label(user_filters: dict) -> tuple[str, str | None]:
    mf = user_filters.get('market_filters')
    if isinstance(mf, dict):
        for key, label in (('ppa', 'price-per-acre'), ('dom', 'days-on-market'), ('mos', 'months-of-supply'), ('str', 'sell-through-rate'), ('ar', 'absorption-rate'), ('acreage', 'acreage')):
            if mf.get(key) is not None:
                return (label, key)
    if user_filters.get('population_filter'):
        return ('population', 'population_filter')
    return ('filter', None)

def analyze_dead_end(*, pre_filter_count: int, survived_count: int, n_dropped_missing_fields: int, n_dropped_unresolved: int, n_dropped_threshold: int, metrics_in_scope: list[str] | None, user_filters: dict | None) -> DeadEndAnalysis | None:
    drops = {'threshold': int(n_dropped_threshold or 0), 'missing_fields': int(n_dropped_missing_fields or 0), 'unresolved': int(n_dropped_unresolved or 0)}
    total_dropped = sum(drops.values())
    if total_dropped <= 0:
        return None
    user_filters = user_filters or {}
    metrics = sorted(metrics_in_scope or [])
    binding_kind = max(drops, key=lambda k: drops[k])
    binding_count = drops[binding_kind]
    relaxable_filter: str | None = None
    if binding_kind == 'threshold':
        flabel, fkey = _binding_filter_label(user_filters)
        relaxable_filter = fkey
        relax_hint = f'Loosening your {flabel} threshold would surface {binding_count} more counties — they have data but fall outside your current limit.'
        blocker = f'most were set aside for exceeding your {flabel} threshold'
    elif binding_kind == 'missing_fields':
        metric_txt = f" for {', '.join(metrics)}" if metrics else ''
        relax_hint = f"Some counties don't have data{metric_txt}; asking for a broader metric set, a wider area, or a longer time window would return more."
        blocker = f'most are missing the data needed{metric_txt}'
    else:
        relax_hint = "Some areas couldn't be matched to a named county in our data."
        blocker = "some areas couldn't be matched to a named county"
    if survived_count == 0:
        note = f"DEAD-END (zero survivors): none of the {pre_filter_count} candidate areas matched all the user's criteria — {blocker}. Tell the user plainly that no results matched, do NOT fabricate rows, and offer: {relax_hint}"
    else:
        note = f'{total_dropped} of {pre_filter_count} counties were set aside ({binding_count} because {blocker}). The {survived_count} shown all match. If the user wants more, offer: {relax_hint}'
    return DeadEndAnalysis(pre_filter_count=pre_filter_count, survived_count=survived_count, total_dropped=total_dropped, binding_kind=binding_kind, binding_count=binding_count, note=note, relaxable_filter=relaxable_filter)

def augment_note_with_probe(note: str, *, relaxable_label: str, verified_count: int) -> str:
    return f'{note} (Verified: loosening the {relaxable_label} constraint yields {verified_count} matching areas — offer that specific option.)'
