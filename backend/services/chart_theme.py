from __future__ import annotations
TOPO_COLORS = ['#1e3320', '#3a7a3a', '#4a9e5c', '#c4a35a']
'Solid border colors for bar/polar charts. 4-color gradient earth tones.'
TOPO_FADED = ['rgba(30,51,32,0.6)', 'rgba(58,122,58,0.5)', 'rgba(74,158,92,0.4)', 'rgba(196,163,90,0.3)']
'Background fill colors with alpha. Matches TOPO_COLORS index-for-index.'
TOPO_GOLD = '#c4a35a'
'Primary accent color. Used for tick labels, single-color borders, point markers.'
TOPO_GREEN = '#4a9e5c'
'Secondary accent. Used for healthy / positive-trend indicators.'
TOPO_DARK_GREEN = '#2d6b3a'
'Deep background green. Mostly used for chart fills.'
TOPO_BG = '#0a110a'
'Chart background — near-black with green tint.'
TOPO_GRID = 'rgba(196,163,90,0.12)'
'Grid line color — very faint gold.'

def topo_gradient(n: int) -> list[str]:
    if n == 1:
        return [TOPO_GREEN]
    if n <= 0:
        return []
    r0, g0, b0 = (30, 51, 32)
    r1, g1, b1 = (196, 163, 90)
    colors = []
    for i in range(n):
        t = i / (n - 1)
        r = int(r0 + (r1 - r0) * t)
        g = int(g0 + (g1 - g0) * t)
        b = int(b0 + (b1 - b0) * t)
        colors.append(f'rgba({r},{g},{b},0.75)')
    return colors

def topo_gradient_ranked(values: list[float], higher_is_better: bool=True) -> list[str]:
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [TOPO_GOLD]
    order = sorted(range(n), key=lambda i: values[i], reverse=higher_is_better)
    r0, g0, b0 = (196, 163, 90)
    r1, g1, b1 = (30, 51, 32)
    colors = [''] * n
    for rank, idx in enumerate(order):
        t = rank / (n - 1)
        r = int(r0 + (r1 - r0) * t)
        g = int(g0 + (g1 - g0) * t)
        b = int(b0 + (b1 - b0) * t)
        colors[idx] = f'rgba({r},{g},{b},0.85)'
    return colors
