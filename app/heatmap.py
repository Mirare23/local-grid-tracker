"""Color-coded geo-grid heatmap PNG (Pillow, rendered fully in memory)."""
from __future__ import annotations

import io
from typing import Dict, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

# Same palette as the dashboard / HTML report.
GREEN, AMBER, ORANGE, RED, GRAY = "#16a34a", "#f59e0b", "#ea580c", "#dc2626", "#64748b"
BG, INK, MUTED, GRID_LINE = "#ffffff", "#0f172a", "#64748b", "#e2e8f0"

LEGEND = ((GREEN, "1-3"), (AMBER, "4-10"), (ORANGE, "11-20"), (RED, "20+"), (GRAY, "error"))


def cell_style(point: Dict) -> Tuple[str, str]:
    """(fill color, label) for one grid point."""
    if point.get("status") != "done":
        return GRAY, "–"
    rank = point.get("rank")
    if rank is None:
        return RED, "20+"
    if rank <= 3:
        return GREEN, str(rank)
    if rank <= 10:
        return AMBER, str(rank)
    return ORANGE, str(rank)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    names = (("Arial Bold.ttf", "DejaVuSans-Bold.ttf", "Helvetica-Bold.ttf") if bold
             else ("Arial.ttf", "DejaVuSans.ttf", "Helvetica.ttf"))
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)   # Pillow >= 10.1
    except TypeError:
        return ImageFont.load_default()


def _fit(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text + "…"


def render_heatmap(scan: Dict, metrics: Optional[Dict] = None) -> bytes:
    """Return PNG bytes of the N×N grid, row 0 = north, with the rank inside each cell."""
    prm = scan["params"]
    size = int(prm["grid_size"])
    cell = max(52, min(120, 600 // size))
    gap = max(4, cell // 16)
    pad = 28
    grid_w = size * cell + (size - 1) * gap
    width = max(grid_w + 2 * pad, 560)
    header_h, legend_h = 106, 56
    height = header_h + grid_w + legend_h + pad

    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)
    f_title, f_sub = _font(22, bold=True), _font(15)
    f_rank = _font(max(16, int(cell * 0.36)), bold=True)
    f_leg = _font(14)

    title = f'{prm["business"]} — “{prm["keyword"]}”'
    d.text((pad, 20), _fit(d, title, f_title, width - 2 * pad), font=f_title, fill=INK)
    sub = f'{size}×{size} grid · {prm["spacing_km"]} km spacing · center {prm["lat"]:.5f}, {prm["lng"]:.5f}'
    if metrics:
        fmt = lambda v, suf="": "–" if v is None else f"{v}{suf}"   # noqa: E731
        sub2 = (f'ARP {fmt(metrics.get("arp"))} · ATRP {fmt(metrics.get("atrp"))} · '
                f'SoLV {fmt(metrics.get("solv"), "%")}')
        d.text((pad, 50), _fit(d, sub, f_sub, width - 2 * pad), font=f_sub, fill=MUTED)
        d.text((pad, 70), sub2, font=f_sub, fill=INK)
    else:
        d.text((pad, 56), _fit(d, sub, f_sub, width - 2 * pad), font=f_sub, fill=MUTED)

    x0 = (width - grid_w) // 2
    y0 = header_h
    center = (size - 1) // 2
    radius = max(6, cell // 8)
    for p in scan["points"]:
        fill, label = cell_style(p)
        x = x0 + p["col"] * (cell + gap)
        y = y0 + p["row"] * (cell + gap)
        d.rounded_rectangle((x, y, x + cell, y + cell), radius=radius, fill=fill)
        if p["row"] == center and p["col"] == center:   # mark the business/center pin
            d.rounded_rectangle((x, y, x + cell, y + cell), radius=radius, outline=INK, width=3)
        d.text((x + cell / 2, y + cell / 2), label, font=f_rank, fill="#ffffff", anchor="mm")

    # Legend
    ly = y0 + grid_w + 22
    lx = pad
    for color, text in LEGEND:
        d.rounded_rectangle((lx, ly, lx + 16, ly + 16), radius=4, fill=color)
        d.text((lx + 22, ly + 8), text, font=f_leg, fill=INK, anchor="lm")
        lx += 22 + int(d.textlength(text, font=f_leg)) + 20
    d.text((width - pad, ly + 8), "N ↑", font=f_leg, fill=MUTED, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
