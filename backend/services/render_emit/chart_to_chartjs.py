from __future__ import annotations
from typing import Any
from services.chart_theme import TOPO_COLORS, TOPO_FADED, TOPO_GOLD, TOPO_GRID, topo_gradient
from services.render_context import ChartSpec

def chart_to_chartjs(spec: ChartSpec) -> dict:
    if spec.chart_type == 'bar':
        return _bar_to_chartjs(spec)
    if spec.chart_type == 'polar':
        return _polar_to_chartjs(spec)
    if spec.chart_type == 'line':
        return _line_to_chartjs(spec)
    if spec.chart_type == 'doughnut':
        return _doughnut_to_chartjs(spec)
    return {'type': 'bar', 'data': {'labels': [], 'datasets': []}, 'options': {}}

def _bar_to_chartjs(spec: ChartSpec) -> dict:
    values = list(spec.displayed_values) if spec.displayed_values is not None and len(spec.displayed_values) > 0 else list(spec.values)
    labels = list(spec.labels)
    horizontal = getattr(spec, 'orientation', 'vertical') == 'horizontal'
    is_ranking = bool(getattr(spec, 'use_value_ranked_colors', False))
    if is_ranking:
        from services.chart_theme import topo_gradient_ranked
        bar_colors = topo_gradient_ranked(values, higher_is_better=True)
    else:
        bar_colors = topo_gradient(len(values))
    value_scale: dict = {'display': True, 'ticks': {'display': False}, 'grid': {'display': False}, 'border': {'display': False}}
    if spec.y_cap is not None:
        value_scale['max'] = spec.y_cap
        value_scale['beginAtZero'] = True
    category_ticks: dict = {'color': TOPO_GOLD, 'font': {'size': 9}}
    if is_ranking:
        category_ticks['autoSkip'] = False
    category_scale = {'grid': {'display': False}, 'border': {'display': False}, 'ticks': category_ticks}
    options = _default_bar_options()
    if horizontal:
        options['indexAxis'] = 'y'
        options['scales']['x'] = value_scale
        options['scales']['y'] = category_scale
    else:
        options['scales']['y'] = value_scale
        if is_ranking:
            options['scales']['x'] = category_scale
    rank_labels = list(getattr(spec, 'rank_labels', []) or [])
    if rank_labels:
        options['plugins']['tooltip'] = {'enabled': True}
    return {'type': 'bar', 'title': spec.title, 'data': {'labels': labels, 'datasets': [{'data': values, 'backgroundColor': bar_colors, 'borderColor': [TOPO_GOLD] * len(values), 'borderWidth': 1, 'borderRadius': 3, 'barPercentage': 0.7}]}, 'options': options, 'valueLabels': _value_labels_for_metric_label(values, spec.metric_label), 'orientation': 'horizontal' if horizontal else 'vertical', 'rankLabels': rank_labels, 'subtitle': getattr(spec, 'subtitle', None), 'referenceLine': getattr(spec, 'reference_line', None), 'barDeltas': list(getattr(spec, 'bar_deltas', []) or []), 'legend': bool(getattr(spec, 'legend', False)), 'caption': spec.caption}

def _polar_to_chartjs(spec: ChartSpec) -> dict:
    values = list(spec.displayed_values) if spec.displayed_values is not None and len(spec.displayed_values) > 0 else list(spec.values)
    labels = list(spec.labels)
    return {'type': 'polarArea', 'title': spec.title, 'data': {'labels': labels, 'datasets': [{'data': values, 'backgroundColor': (TOPO_FADED * 2)[:len(values)], 'borderColor': (TOPO_COLORS * 2)[:len(values)], 'borderWidth': 1}]}, 'options': _default_polar_options(), 'caption': spec.caption}

def _doughnut_to_chartjs(spec: ChartSpec) -> dict:
    values = list(spec.displayed_values) if spec.displayed_values is not None and len(spec.displayed_values) > 0 else list(spec.values)
    labels = list(spec.labels)
    return {'type': 'doughnut', 'title': spec.title, 'subtitle': getattr(spec, 'subtitle', None), 'data': {'labels': labels, 'datasets': [{'data': values, 'backgroundColor': topo_gradient(len(values)), 'borderColor': 'rgba(10,17,10,0.9)', 'borderWidth': 2}]}, 'options': _default_doughnut_options(), 'legend': True, 'centerTotal': getattr(spec, 'center_total', None), 'caption': spec.caption}

def _datasets_from_series(series: list[dict]) -> list[dict]:
    from services.chart_theme import TOPO_GOLD, topo_gradient
    county_colors = list(reversed(topo_gradient(max(len(series), 2))))
    datasets: list[dict] = []
    for i, s in enumerate(series):
        style = s.get('style', 'solid')
        vals = list(s.get('values', []))
        label = s.get('label', f'Series {i + 1}')
        if style == 'dashed-faint':
            ds = {'label': label, 'data': vals, 'borderColor': 'rgba(168,194,170,0.55)', 'borderWidth': 1.5, 'borderDash': [5, 4], 'pointRadius': 0, 'fill': False, 'backgroundColor': 'transparent', 'tension': 0.35, 'spanGaps': True}
        elif style == 'county':
            color = county_colors[i] if i < len(county_colors) else TOPO_GOLD
            ds = {'label': label, 'data': vals, 'borderColor': color, 'borderWidth': 2, 'pointRadius': 2, 'pointBackgroundColor': color, 'fill': False, 'backgroundColor': 'transparent', 'tension': 0.35, 'spanGaps': True}
        else:
            ds = {'label': label, 'data': vals, 'borderColor': TOPO_GOLD, 'borderWidth': 2, 'pointRadius': 3, 'pointBackgroundColor': TOPO_GOLD, 'fill': True, 'backgroundColor': 'rgba(196,163,90,0.12)', 'tension': 0.35, 'spanGaps': True}
        datasets.append(ds)
    return datasets

def _line_to_chartjs(spec: ChartSpec) -> dict:
    from services.chart_theme import TOPO_DARK_GREEN, TOPO_GREEN
    labels = list(spec.labels)
    series = list(getattr(spec, 'series', []) or [])
    if series:
        return {'type': 'line', 'title': spec.title, 'subtitle': getattr(spec, 'subtitle', None), 'data': {'labels': labels, 'datasets': _datasets_from_series(series)}, 'options': _default_line_options(legend=True), 'legend': True, 'annotations': list(getattr(spec, 'annotations', []) or []), 'caption': spec.caption}
    values = list(spec.displayed_values) if spec.displayed_values is not None and len(spec.displayed_values) > 0 else list(spec.values)
    datasets = [{'data': values, 'borderColor': TOPO_GOLD, 'borderWidth': 2, 'pointRadius': 3, 'pointBackgroundColor': TOPO_GOLD, 'fill': True, 'backgroundColor': 'rgba(196,163,90,0.15)', 'tension': 0.4}, {'data': [v * 0.92 if v else 0 for v in values], 'borderColor': TOPO_GREEN, 'borderWidth': 1.5, 'pointRadius': 0, 'fill': True, 'backgroundColor': 'rgba(74,158,92,0.1)', 'tension': 0.4}, {'data': [v * 0.82 if v else 0 for v in values], 'borderColor': TOPO_DARK_GREEN, 'borderWidth': 1, 'pointRadius': 0, 'fill': True, 'backgroundColor': 'rgba(45,107,58,0.08)', 'tension': 0.4}]
    return {'type': 'line', 'title': spec.title, 'data': {'labels': labels, 'datasets': datasets}, 'options': _default_line_options(), 'caption': spec.caption}

def _value_labels_for(values: list[float], metric_kind: str) -> list[str]:
    out: list[str] = []
    for v in values:
        if metric_kind == 'percentage':
            out.append(f'{v:.1f}%')
        elif metric_kind == 'currency':
            out.append(f'${int(round(v)):,}')
        elif metric_kind == 'duration':
            out.append(f'{int(round(v))}')
        else:
            out.append(f'{int(round(v)):,}')
    return out

def _value_labels_for_metric_label(values: list[float], metric_label: str) -> list[str]:
    from services.precision_contract import precision_for
    label_lower = (metric_label or '').lower()
    out: list[str] = []
    for v in values:
        if 'price' in label_lower or 'ppa' in label_lower:
            if v >= 1000000:
                out.append(f'${v / 1000000:.1f}M')
            elif v >= 1000:
                out.append(f'${v / 1000:.1f}K')
            else:
                out.append(f"${v:,.{precision_for('price')}f}")
        elif 'acre' in label_lower:
            out.append(f"{v:,.{precision_for('acres')}f} ac")
        elif 'day' in label_lower:
            out.append(f"{v:.{precision_for('dom')}f}d")
        elif v >= 1000000:
            out.append(f'{v / 1000000:.1f}M')
        elif v >= 1000:
            out.append(f'{v / 1000:.1f}K')
        else:
            out.append(f'{v:,.0f}')
    return out

def _default_bar_options() -> dict:
    return {'responsive': True, 'maintainAspectRatio': True, 'plugins': {'legend': {'display': False}, 'tooltip': {'enabled': False}}, 'scales': {'x': {'grid': {'display': False}, 'border': {'display': False}, 'ticks': {'color': TOPO_GOLD, 'font': {'size': 9}}}, 'y': {'display': True, 'ticks': {'display': False}, 'grid': {'display': False}, 'border': {'display': False}}}, 'animation': False}

def _default_polar_options() -> dict:
    return {'responsive': True, 'maintainAspectRatio': True, 'plugins': {'legend': {'position': 'right', 'labels': {'color': TOPO_GOLD, 'font': {'size': 9}, 'boxWidth': 8, 'padding': 4}}}, 'scales': {'r': {'grid': {'color': TOPO_GRID}, 'ticks': {'display': False}}}}

def _default_doughnut_options() -> dict:
    return {'responsive': True, 'maintainAspectRatio': True, 'cutout': '62%', 'plugins': {'legend': {'position': 'right', 'labels': {'color': TOPO_GOLD, 'font': {'size': 9}, 'boxWidth': 8, 'padding': 6}}, 'tooltip': {'enabled': True}}}

def _default_line_options(legend: bool=False) -> dict:
    return {'responsive': True, 'maintainAspectRatio': True, 'plugins': {'legend': {'display': True, 'position': 'top', 'labels': {'color': TOPO_GOLD, 'font': {'size': 9}, 'boxWidth': 10, 'padding': 8, 'usePointStyle': True}} if legend else {'display': False}, 'tooltip': {'enabled': bool(legend)}}, 'scales': {'x': {'grid': {'display': False}, 'border': {'display': False}, 'ticks': {'color': TOPO_GOLD, 'font': {'size': 9}}}, 'y': {'display': False}}, 'animation': False}
