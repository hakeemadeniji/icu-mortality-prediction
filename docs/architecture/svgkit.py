"""
Tiny SVG drawing kit used by build_diagrams.py.

Hand-rolled on purpose: no graphics dependency, deterministic output, and every
coordinate is explicit so the diagrams stay aligned to a grid and are easy to
edit in review.
"""

from __future__ import annotations

from html import escape
from typing import Iterable, List, Sequence, Tuple

FONT = "Inter, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"

# Box styles: (fill, stroke, accent for the subtitle line)
STYLES = {
    "src": ("#f3f5f8", "#5b6b80", "#475569"),
    "core": ("#eef5ff", "#1d5fd1", "#1d4ed8"),
    "engine": ("#dbe8ff", "#1d5fd1", "#1d4ed8"),
    "module": ("#fff5e8", "#d46b08", "#b45309"),
    "ext": ("#f5f1ff", "#7c3aed", "#6d28d9"),
    "people": ("#ffffff", "#0f172a", "#0f172a"),
    "store": ("#f8fafc", "#64748b", "#475569"),
    "stage": ("#fffaf2", "#d46b08", "#b45309"),
}

INK = "#0f172a"
BODY = "#334155"
MUTED = "#64748b"
LINE = "#475569"


def char_w(size: float, bold: bool = False) -> float:
    # Conservative average glyph width for a humanist sans at this size.
    return size * (0.575 if bold else 0.525)


def wrap(text: str, width: float, size: float, bold: bool = False) -> List[str]:
    """Greedy word wrap to an approximate pixel width."""
    max_chars = max(8, int(width / char_w(size, bold)))
    out: List[str] = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            cand = f"{line} {word}".strip()
            if len(cand) <= max_chars:
                line = cand
            else:
                if line:
                    out.append(line)
                line = word
        out.append(line)
    return out


class Canvas:
    def __init__(self, w: int, h: int, label: str):
        self.w, self.h, self.aria = w, h, label
        self.parts: List[str] = []

    # -- primitives -----------------------------------------------------
    def add(self, s: str) -> None:
        self.parts.append(s)

    def text(self, x, y, s, size=13, weight=400, fill=BODY, anchor="start", italic=False):
        style = ' font-style="italic"' if italic else ""
        self.add(
            f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}"{style}>{escape(s)}</text>'
        )

    def lines(self, x, y, rows: Sequence[str], size=13, lh=None, weight=400, fill=BODY, anchor="start"):
        lh = lh or size * 1.32
        for i, r in enumerate(rows):
            self.text(x, y + i * lh, r, size=size, weight=weight, fill=fill, anchor=anchor)
        return y + len(rows) * lh

    def rect(self, x, y, w, h, fill="#fff", stroke=LINE, sw=2.0, rx=10, dash=None):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{sw}"{d}/>'
        )

    # -- composite shapes ----------------------------------------------
    def box(self, x, y, w, h, kind, title, sub=None, bullets: Iterable[str] = (),
            title_size=17, body_size=13, numbered=False, center=False, footer=None):
        """Titled box. Grows (and warns) rather than letting text spill out."""
        import sys
        fill, stroke, accent = STYLES[kind]
        sw = 2.8 if kind in ("module", "core", "engine", "people") else 2.0
        pad = 16
        ops = []  # (dy, text, size, weight, colour)
        ty = 28
        for t in wrap(title, w - 2 * pad, title_size, True):
            ops.append((ty, t, title_size, 700, INK)); ty += title_size * 1.25
        if sub:
            ty += 1
            for t in wrap(sub, w - 2 * pad, body_size, True):
                ops.append((ty, t, body_size, 700, accent)); ty += body_size * 1.32
        ty += 5
        for i, b in enumerate(bullets):
            lead = f"{i + 1}  " if numbered else ""
            for t in wrap(lead + b, w - 2 * pad, body_size):
                ops.append((ty, t, body_size, 400, BODY)); ty += body_size * 1.32
            ty += 3
        if footer:
            ty += 4
            for t in wrap(footer, w - 2 * pad, body_size - 0.5, True):
                ops.append((ty, t, body_size - 0.5, 700, accent)); ty += body_size * 1.3
        need = ty - body_size + 12 if (bullets or sub or footer) else ty - title_size * 1.25 + 14
        if h is None:
            h = need
        elif need > h + 1:
            print(f"  box '{title[:40]}' needs {need:.0f}px > {h}px; growing", file=sys.stderr)
            h = need
        self.rect(x, y, w, h, fill, stroke, sw)
        if center:
            off = (h - need) / 2
            for dy, t, size, wt, col in ops:
                self.text(x + w / 2, y + dy + off, t, size=size, weight=wt, fill=col, anchor="middle")
        else:
            for dy, t, size, wt, col in ops:
                self.text(x + pad, y + dy, t, size=size, weight=wt, fill=col)
        return y + h

    def text_bg(self, x, y, s, size=13.5, weight=400, fill=INK, anchor="middle"):
        """Text on a white plate (keeps labels legible over lifelines)."""
        tw = char_w(size, weight >= 700) * len(s) + 10
        x0 = x - tw / 2 if anchor == "middle" else x - 5
        self.add(f'<rect x="{x0:.1f}" y="{y - size:.1f}" width="{tw:.1f}" height="{size * 1.3:.1f}" '
                 f'fill="#ffffff"/>')
        self.text(x, y, s, size=size, weight=weight, fill=fill, anchor=anchor)

    def label(self, x, y, w, text, size=12.5, bold=False, fill=INK, align="start"):
        """A white tag holding an arrow's label (the standard used)."""
        rows = wrap(text, w - 16, size, bold)
        lh = size * 1.3
        h = len(rows) * lh + 11
        self.rect(x, y, w, h, "#ffffff", "#cbd5e1", 1.2, rx=5)
        tx = x + 8 if align == "start" else x + w / 2
        self.lines(tx, y + 6 + size, rows, size=size, lh=lh, weight=700 if bold else 400,
                   fill=fill, anchor="start" if align == "start" else "middle")
        return y + h

    def arrow(self, pts: Sequence[Tuple[float, float]], both=False, color=LINE,
              dash=None, sw=2.2):
        d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        mk = 'marker-end="url(#ah)"' + (' marker-start="url(#ah)"' if both else "")
        da = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(
            f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="{sw}" '
            f'stroke-linejoin="round"{da} {mk}/>'
        )

    def zone(self, x, y, w, h, caption, fill="#f8fafc"):
        self.rect(x, y, w, h, fill, "#cbd5e1", 1.6, rx=6, dash="9 7")
        self.text(x + 16, y + 26, caption, size=13, weight=700, fill=MUTED)

    # -- output ----------------------------------------------------------
    def svg(self) -> str:
        head = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}" role="img" aria-label="{escape(self.aria)}" '
            f'font-family="{escape(FONT)}">'
            f"<title>{escape(self.aria)}</title>"
            '<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
            'markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{LINE}"/></marker></defs>'
            f'<rect width="{self.w}" height="{self.h}" fill="#ffffff"/>'
        )
        return head + "".join(self.parts) + "</svg>"


def legend(c: Canvas, x: float, y: float, items: Sequence[Tuple[str, str]]):
    """Legend row: (style kind or 'arrow', label)."""
    cx = x
    for kind, text in items:
        if kind == "arrow":
            c.arrow([(cx, y + 9), (cx + 34, y + 9)])
            cx += 44
        else:
            fill, stroke, _ = STYLES[kind]
            c.rect(cx, y, 18, 18, fill, stroke, 2.0, rx=4)
            cx += 26
        c.text(cx, y + 14, text, size=13, fill=BODY)
        cx += char_w(13) * len(text) + 30
