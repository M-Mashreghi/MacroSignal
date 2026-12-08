"""Dependency-free deterministic SVG line charts for research reports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from xml.sax.saxutils import escape

PALETTE = ("#1f5fa8", "#c2571a", "#2f8f5b", "#7b4fa3", "#8a6d1f", "#b03a5b")
W, H = 720, 320
ML, MR, MT, MB = 64, 150, 36, 40


def _fmt(v: float) -> str:
    return f"{v:.2f}"


def line_chart(
    title: str,
    series: Mapping[str, Sequence[tuple[str, float]]],
    *,
    y_label: str = "",
) -> str:
    """Render named ``(x_label, y)`` series sharing the x positions of their index."""
    pts = [y for s in series.values() for _, y in s]
    if not pts:
        raise ValueError("figure has no data")
    lo, hi = min(pts), max(pts)
    if hi == lo:
        hi, lo = hi + 1.0, lo - 1.0
    n = max(len(s) for s in series.values())
    pw, ph = W - ML - MR, H - MT - MB

    def x(i: int) -> float:
        return ML + (pw * i / (n - 1) if n > 1 else pw / 2)

    def y(v: float) -> float:
        return MT + ph * (1 - (v - lo) / (hi - lo))

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="sans-serif" font-size="11">',
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        f'<text x="{ML}" y="20" font-size="13" font-weight="bold">{escape(title)}</text>',
        f'<line x1="{ML}" y1="{MT + ph}" x2="{ML + pw}" y2="{MT + ph}" stroke="#888"/>',
        f'<line x1="{ML}" y1="{MT}" x2="{ML}" y2="{MT + ph}" stroke="#888"/>',
    ]
    for frac in (0.0, 0.5, 1.0):
        v = lo + (hi - lo) * frac
        out.append(
            f'<text x="{ML - 6}" y="{_fmt(y(v) + 4)}" text-anchor="end">{v:.4g}</text>'
            f'<line x1="{ML}" y1="{_fmt(y(v))}" x2="{ML + pw}" y2="{_fmt(y(v))}" '
            'stroke="#e5e5e5"/>'
        )
    if lo < 0 < hi:
        out.append(
            f'<line x1="{ML}" y1="{_fmt(y(0))}" x2="{ML + pw}" y2="{_fmt(y(0))}" stroke="#aaa" '
            'stroke-dasharray="3,3"/>'
        )
    first = next(iter(series.values()))
    if first:
        out.append(f'<text x="{ML}" y="{H - 12}">{escape(first[0][0])}</text>')
        out.append(
            f'<text x="{_fmt(x(len(first) - 1))}" y="{H - 12}" text-anchor="end">'
            f"{escape(first[-1][0])}</text>"
        )
    if y_label:
        out.append(
            f'<text x="14" y="{MT + ph / 2}" transform="rotate(-90 14 {MT + ph / 2})" '
            f'text-anchor="middle">{escape(y_label)}</text>'
        )
    for k, (name, s) in enumerate(series.items()):
        color = PALETTE[k % len(PALETTE)]
        path = " ".join(f"{_fmt(x(i))},{_fmt(y(v))}" for i, (_, v) in enumerate(s))
        out.append(f'<polyline fill="none" stroke="{color}" stroke-width="1.5" points="{path}"/>')
        ly = MT + 14 * k + 6
        out.append(
            f'<line x1="{W - MR + 12}" y1="{ly}" x2="{W - MR + 28}" y2="{ly}" stroke="{color}" '
            f'stroke-width="2"/><text x="{W - MR + 32}" y="{ly + 4}">{escape(name)}</text>'
        )
    out.append("</svg>")
    return "\n".join(out) + "\n"
