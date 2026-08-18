from __future__ import annotations
from typing import Any
from services.chart_builder import _read_trend_month_buckets, _trend_county_from_dsl, _trend_series_label, _trend_state_from_dsl

def _fmt_usd(v: float) -> str:
    return f'${v:,.0f}'

def _pct_change(last: float, first: float) -> str:
    if not first:
        return 'n/a'
    p = (last - first) / first * 100.0
    return f"{('+' if p >= 0 else '')}{p:.0f}%"

def _populated(by_month_agg: dict) -> 'list[tuple[str, float]]':
    return [(lbl, val) for lbl, val, _n, _mm in _read_trend_month_buckets(by_month_agg or {}) if val is not None]

def price_trend_summary(es_results: Any, dsl: 'dict | None'=None) -> 'str | None':
    if not isinstance(es_results, dict):
        return None
    aggs = es_results.get('aggregations')
    if not isinstance(aggs, dict):
        return None
    ty = aggs.get('ppa_trend_ty')
    if isinstance(ty, dict):
        return _single_county_summary(ty.get('by_month') or {}, dsl)
    multi = aggs.get('ppa_trend_by_county')
    if isinstance(multi, dict):
        return _multi_county_summary(multi.get('buckets') or [], dsl if isinstance(dsl, dict) else None)
    return None

def _single_county_summary(by_month_agg: dict, dsl: 'dict | None') -> 'str | None':
    pts = _populated(by_month_agg)
    if len(pts) < 2:
        return None
    county = _trend_county_from_dsl(dsl)
    if county and ',' in county:
        where = f' — {county}'
    else:
        where = f' — {county} County' if county else ''
    lines = [f'**Median $/acre trend{where} (sold land, last 12 months)**', '', '| Month | Median $/acre |', '| --- | --- |']
    lines += [f'| {lbl} | {_fmt_usd(val)} |' for lbl, val in pts]
    first_lbl, first_val = pts[0]
    last_lbl, last_val = pts[-1]
    lines += ['', f'Direction: {_fmt_usd(first_val)} ({first_lbl}) → {_fmt_usd(last_val)} ({last_lbl}), {_pct_change(last_val, first_val)} across the window.']
    return '\n'.join(lines)

def _multi_county_summary(buckets: list, dsl: 'dict | None'=None) -> 'str | None':
    rows: list[tuple[str, float, str]] = []
    _state = _trend_state_from_dsl(dsl)
    for cb in buckets[:4]:
        name = _trend_series_label(cb, _state)
        pts = _populated((cb.get('ppa_trend') or {}).get('by_month') or {})
        if len(pts) < 2:
            continue
        rows.append((name, pts[-1][1], _pct_change(pts[-1][1], pts[0][1])))
    if len(rows) < 2:
        return None
    rows.sort(key=lambda r: r[1], reverse=True)
    lines = ['**Median $/acre trend by county (sold land, last 12 months)**', '', '| County | Latest $/acre | 12-mo change |', '| --- | --- | --- |']
    lines += [f'| {name} | {_fmt_usd(last)} | {chg} |' for name, last, chg in rows]
    return '\n'.join(lines)

def price_trend_prose(es_results: Any, dsl: 'dict | None'=None) -> 'str | None':
    if not isinstance(es_results, dict):
        return None
    aggs = es_results.get('aggregations')
    if not isinstance(aggs, dict):
        return None
    ty = aggs.get('ppa_trend_ty')
    if isinstance(ty, dict):
        return _single_county_prose(ty.get('by_month') or {}, dsl)
    multi = aggs.get('ppa_trend_by_county')
    if isinstance(multi, dict):
        return _multi_county_prose(multi.get('buckets') or [], dsl if isinstance(dsl, dict) else None)
    return None

def _single_county_prose(by_month_agg: dict, dsl: 'dict | None') -> 'str | None':
    pts = _populated(by_month_agg)
    if len(pts) < 2:
        return None
    county = _trend_county_from_dsl(dsl)
    if county and ',' in county:
        where = f' — {county}'
    else:
        where = f' — {county} County' if county else ''
    first_lbl, first_val = pts[0]
    last_lbl, last_val = pts[-1]
    return f'**Median $/acre trend{where} (sold land, last 12 months)**\n\nDirection: {_fmt_usd(first_val)} ({first_lbl}) → {_fmt_usd(last_val)} ({last_lbl}), {_pct_change(last_val, first_val)} across the window.'

def _multi_county_prose(buckets: list, dsl: 'dict | None'=None) -> 'str | None':
    rows: list[tuple[str, float, str]] = []
    _state = _trend_state_from_dsl(dsl)
    for cb in buckets[:4]:
        name = _trend_series_label(cb, _state)
        pts = _populated((cb.get('ppa_trend') or {}).get('by_month') or {})
        if len(pts) < 2:
            continue
        rows.append((name, pts[-1][1], _pct_change(pts[-1][1], pts[0][1])))
    if len(rows) < 2:
        return None
    rows.sort(key=lambda r: r[1], reverse=True)
    lines = ['**Median $/acre trend by county (sold land, last 12 months)**', '']
    lines += [f'- {name}: {_fmt_usd(last)} latest, {chg} over the 12-month window' for name, last, chg in rows]
    return '\n'.join(lines)
