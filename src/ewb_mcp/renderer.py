"""Instant zero-dependency SVG schematic preview renderer for EWB CircuitSessions."""

from __future__ import annotations

import html
import pathlib
import shutil
import subprocess
import sys
from collections import Counter

from ewb_mcp.session import (
    CircuitSession,
    DIR_DOWN,
    DIR_LEFT,
    DIR_RIGHT,
    DIR_UP,
    ElementInstance,
)

# EWB wire palette (index -> CSS hex)
_WIRE_COLORS = (
    "#1e293b",  # 0: dark slate (default black)
    "#dc2626",  # 1: red
    "#16a34a",  # 2: green
    "#2563eb",  # 3: blue
    "#d97706",  # 4: amber
    "#9333ea",  # 5: purple
    "#0891b2",  # 6: cyan
    "#db2777",  # 7: pink
)


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _wire_polyline(sess: CircuitSession, w_idx: int) -> list[tuple[int, int]]:
    w = sess.wires[w_idx]
    try:
        e1 = sess.get_element(w.from_ref)
        e2 = sess.get_element(w.to_ref)
    except KeyError:
        return []
    x1, y1 = e1.pin_position(w.from_pin)
    x2, y2 = e2.pin_position(w.to_pin)
    pts: list[tuple[int, int]] = [(x1, y1)]
    if w.segs:
        cx, cy = x1, y1
        for d, length in w.segs:
            if d == DIR_RIGHT:
                cx += length
            elif d == DIR_LEFT:
                cx -= length
            elif d == DIR_DOWN:
                cy += length
            elif d == DIR_UP:
                cy -= length
            pts.append((cx, cy))
        # Ensure final vertex lands cleanly on target pin
        if pts[-1] != (x2, y2):
            if pts[-1][0] != x2 and pts[-1][1] != y2:
                pts.append((x2, pts[-1][1]))
            pts.append((x2, y2))
    else:
        if x1 != x2 and y1 != y2:
            pts.append((x2, y1))
        pts.append((x2, y2))
    return pts


def _rotation_transform(el: ElementInstance) -> str:
    rot = el.rotation & 3
    mirrored = bool(el.rotation & 4)
    parts = [f"translate({el.x},{el.y})"]
    if rot:
        parts.append(f"rotate({rot * 90})")
    if mirrored:
        parts.append("scale(-1,1)")
    return " ".join(parts)


def _render_symbol(el: ElementInstance) -> str:
    """Return SVG primitives for a component/instrument centered at local (0, 0)."""
    t = el.type_id
    stroke = "#0f172a"

    if t == "resistor":
        return (
            f'<line x1="-30" y1="0" x2="-18" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<polyline points="-18,0 -15,-7 -9,7 -3,-7 3,7 9,-7 15,7 18,0" '
            f'fill="none" stroke="{stroke}" stroke-width="2" stroke-linejoin="round"/>'
            f'<line x1="18" y1="0" x2="30" y2="0" stroke="{stroke}" stroke-width="2"/>'
        )
    if t == "capacitor":
        return (
            f'<line x1="-25" y1="0" x2="-4" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-4" y1="-13" x2="-4" y2="13" stroke="{stroke}" stroke-width="2.5"/>'
            f'<line x1="4" y1="-13" x2="4" y2="13" stroke="{stroke}" stroke-width="2.5"/>'
            f'<line x1="4" y1="0" x2="25" y2="0" stroke="{stroke}" stroke-width="2"/>'
        )
    if t == "inductor":
        return (
            f'<line x1="-30" y1="0" x2="-20" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<path d="M -20 0 A 5 7 0 0 1 -10 0 A 5 7 0 0 1 0 0 A 5 7 0 0 1 10 0 A 5 7 0 0 1 20 0" '
            f'fill="none" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="20" y1="0" x2="30" y2="0" stroke="{stroke}" stroke-width="2"/>'
        )
    if t == "ground":
        return (
            f'<line x1="0" y1="-15" x2="0" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-14" y1="0" x2="14" y2="0" stroke="{stroke}" stroke-width="2.2"/>'
            f'<line x1="-9" y1="5" x2="9" y2="5" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-4" y1="10" x2="4" y2="10" stroke="{stroke}" stroke-width="1.8"/>'
        )
    if t == "connector":
        return f'<circle cx="0" cy="0" r="4" fill="{stroke}"/>'
    if t == "dc_voltage":
        return (
            f'<line x1="0" y1="-25" x2="0" y2="-6" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-14" y1="-6" x2="14" y2="-6" stroke="{stroke}" stroke-width="2.2"/>'
            f'<line x1="-8" y1="0" x2="8" y2="0" stroke="{stroke}" stroke-width="3"/>'
            f'<line x1="-14" y1="6" x2="14" y2="6" stroke="{stroke}" stroke-width="2.2"/>'
            f'<line x1="-8" y1="12" x2="8" y2="12" stroke="{stroke}" stroke-width="3"/>'
            f'<line x1="0" y1="12" x2="0" y2="25" stroke="{stroke}" stroke-width="2"/>'
            f'<text x="12" y="-12" font-size="11" fill="#dc2626" font-weight="bold">+</text>'
        )
    if t == "ac_voltage":
        return (
            f'<line x1="0" y1="-25" x2="0" y2="-16" stroke="{stroke}" stroke-width="2"/>'
            f'<circle cx="0" cy="0" r="16" fill="#ffffff" stroke="{stroke}" stroke-width="2"/>'
            f'<path d="M -9 0 Q -4.5 -10 0 0 T 9 0" fill="none" stroke="#2563eb" stroke-width="2"/>'
            f'<line x1="0" y1="16" x2="0" y2="25" stroke="{stroke}" stroke-width="2"/>'
        )
    if t in ("dc_current", "ac_current"):
        return (
            f'<line x1="0" y1="-25" x2="0" y2="-16" stroke="{stroke}" stroke-width="2"/>'
            f'<circle cx="0" cy="0" r="16" fill="#ffffff" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="0" y1="9" x2="0" y2="-9" stroke="{stroke}" stroke-width="2"/>'
            f'<polygon points="0,-11 -4,-4 4,-4" fill="{stroke}"/>'
            f'<line x1="0" y1="16" x2="0" y2="25" stroke="{stroke}" stroke-width="2"/>'
        )
    if t in ("diode", "zener", "led"):
        extra = ""
        if t == "zener":
            extra = (
                f'<line x1="8" y1="-10" x2="13" y2="-13" stroke="{stroke}" stroke-width="2"/>'
                f'<line x1="8" y1="10" x2="3" y2="13" stroke="{stroke}" stroke-width="2"/>'
            )
        elif t == "led":
            extra = (
                '<line x1="2" y1="-13" x2="10" y2="-21" stroke="#dc2626" stroke-width="1.6"/>'
                '<line x1="8" y1="-10" x2="16" y2="-18" stroke="#dc2626" stroke-width="1.6"/>'
            )
        return (
            f'<line x1="-25" y1="0" x2="-8" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<polygon points="-8,-10 -8,10 8,0" fill="#ffffff" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="8" y1="-10" x2="8" y2="10" stroke="{stroke}" stroke-width="2.4"/>'
            f'<line x1="8" y1="0" x2="25" y2="0" stroke="{stroke}" stroke-width="2"/>'
            + extra
        )
    if t in ("bjt_npn", "bjt_pnp"):
        return (
            f'<circle cx="4" cy="0" r="18" fill="#ffffff" stroke="{stroke}" stroke-width="1.8"/>'
            f'<line x1="-25" y1="0" x2="-4" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-4" y1="-11" x2="-4" y2="11" stroke="{stroke}" stroke-width="3"/>'
            f'<line x1="-4" y1="-5" x2="14" y2="-16" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="14" y1="-16" x2="20" y2="-25" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-4" y1="5" x2="14" y2="16" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="14" y1="16" x2="20" y2="25" stroke="{stroke}" stroke-width="2"/>'
        )
    if t in ("opamp", "opamp_5t"):
        return (
            f'<polygon points="-24,-22 -24,22 24,0" fill="#fefce8" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-30" y1="-14" x2="-24" y2="-14" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="-30" y1="14" x2="-24" y2="14" stroke="{stroke}" stroke-width="2"/>'
            f'<line x1="24" y1="0" x2="30" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<text x="-20" y="-10" font-size="11" font-weight="bold" fill="{stroke}">+</text>'
            f'<text x="-20" y="18" font-size="12" font-weight="bold" fill="{stroke}">−</text>'
        )
    if t in ("voltmeter", "ammeter"):
        sym = "V" if t == "voltmeter" else "A"
        return (
            f'<line x1="-25" y1="0" x2="-16" y2="0" stroke="{stroke}" stroke-width="2"/>'
            f'<circle cx="0" cy="0" r="16" fill="#eff6ff" stroke="#1d4ed8" stroke-width="2"/>'
            f'<text x="0" y="5" text-anchor="middle" font-size="14" font-weight="bold" fill="#1d4ed8">{sym}</text>'
            f'<line x1="16" y1="0" x2="25" y2="0" stroke="{stroke}" stroke-width="2"/>'
        )
    if el.element_kind == "Instrument":
        spec = el.spec
        w = spec.width if spec else 84
        h = spec.height if spec else 52
        hw, hh = w // 2, h // 2
        label = (spec.display_name if spec else el.type_id)[:14]
        pin_lines = []
        for p in (spec.pins if spec else ()):
            pin_lines.append(
                f'<circle cx="{p.dx}" cy="{p.dy}" r="3" fill="#0f766e"/>'
                f'<text x="{p.dx}" y="{p.dy - 6}" text-anchor="middle" font-size="8" fill="#e2e8f0">{_esc(p.name)}</text>'
            )
        return (
            f'<rect x="{-hw}" y="{-hh}" width="{w}" height="{h}" rx="6" fill="#134e4a" stroke="#0f172a" stroke-width="2"/>'
            f'<rect x="{-hw + 6}" y="{-hh + 6}" width="{w - 12}" height="{h // 2 - 4}" rx="3" fill="#042f2e" stroke="#2dd4bf" stroke-width="1"/>'
            f'<text x="0" y="{-hh + 19}" text-anchor="middle" font-size="9" font-weight="bold" fill="#5eead4">{_esc(label)}</text>'
            + "".join(pin_lines)
        )

    # Generic IC / digital gate / ExtComp box with pin stubs
    spec = el.spec
    w = (spec.width if spec else 60) - 12
    h = (spec.height if spec else 40) - 8
    hw, hh = w // 2, h // 2
    tag = el.type_id.upper()[:8]
    fill = "#f0fdf4" if spec and spec.category == "digital" else "#f8fafc"
    parts = [
        f'<rect x="{-hw}" y="{-hh}" width="{w}" height="{h}" rx="4" fill="{fill}" stroke="{stroke}" stroke-width="2"/>',
        f'<text x="0" y="4" text-anchor="middle" font-size="10" font-weight="bold" fill="{stroke}">{_esc(tag)}</text>',
    ]
    for p in (spec.pins if spec else ()):
        bx = max(-hw, min(hw, p.dx))
        by = max(-hh, min(hh, p.dy))
        parts.append(f'<line x1="{bx}" y1="{by}" x2="{p.dx}" y2="{p.dy}" stroke="{stroke}" stroke-width="1.8"/>')
    return "".join(parts)


def render_svg(
    session: CircuitSession,
    show_grid: bool = True,
    show_nets: bool = False,
    padding: int = 80,
) -> str:
    """Render a CircuitSession into a standalone SVG schematic preview string."""
    session._recompute_nets()

    # Collect all coordinates to compute tight viewBox
    xs: list[int] = []
    ys: list[int] = []
    for el in session.elements:
        spec = el.spec
        hw = (spec.width // 2) if spec else 35
        hh = (spec.height // 2) if spec else 35
        xs.extend([el.x - hw, el.x + hw])
        ys.extend([el.y - hh, el.y + hh])

    polylines: list[tuple[list[tuple[int, int]], int, str]] = []
    endpoint_counts: Counter[tuple[int, int]] = Counter()
    for idx, w in enumerate(session.wires):
        pts = _wire_polyline(session, idx)
        if not pts:
            continue
        polylines.append((pts, w.color, w.net_name))
        for px, py in pts:
            xs.append(px)
            ys.append(py)
        endpoint_counts[pts[0]] += 1
        endpoint_counts[pts[-1]] += 1

    if not xs or not ys:
        min_x, min_y, max_x, max_y = 0, 0, 400, 300
    else:
        min_x, max_x = min(xs) - padding, max(xs) + padding
        min_y, max_y = min(ys) - padding, max(ys) + padding

    vb_w = max(320, max_x - min_x)
    vb_h = max(240, max_y - min_y)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{min_x} {min_y} {vb_w} {vb_h}" '
        f'width="{vb_w}" height="{vb_h}" font-family="DejaVu Sans, Arial, sans-serif">',
        f'<defs>'
        f'<pattern id="ewb-grid" width="20" height="20" patternUnits="userSpaceOnUse">'
        f'<circle cx="1" cy="1" r="0.9" fill="#cbd5e1"/>'
        f'</pattern>'
        f'</defs>',
        f'<rect x="{min_x}" y="{min_y}" width="{vb_w}" height="{vb_h}" fill="#f8fafc"/>',
    ]
    if show_grid:
        parts.append(f'<rect x="{min_x}" y="{min_y}" width="{vb_w}" height="{vb_h}" fill="url(#ewb-grid)"/>')

    # Title banner
    parts.append(
        f'<text x="{min_x + 14}" y="{min_y + 22}" font-size="13" font-weight="bold" fill="#334155">'
        f'{_esc(session.name)} ({len(session.elements)} elements, {len(session.wires)} wires)</text>'
    )

    # Wires layer
    parts.append('<g id="wires">')
    for pts, color_idx, net_name in polylines:
        stroke = _WIRE_COLORS[color_idx % len(_WIRE_COLORS)]
        pts_str = " ".join(f"{x},{y}" for x, y in pts)
        parts.append(
            f'<polyline points="{pts_str}" fill="none" stroke="{stroke}" '
            f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        )
        if show_nets and net_name and len(pts) >= 2:
            mx = (pts[0][0] + pts[-1][0]) // 2
            my = (pts[0][1] + pts[-1][1]) // 2 - 4
            parts.append(
                f'<text x="{mx}" y="{my}" font-size="9" fill="#64748b" text-anchor="middle">{_esc(net_name)}</text>'
            )
    # Junction dots where 3+ wires meet
    for (jx, jy), cnt in endpoint_counts.items():
        if cnt >= 3:
            parts.append(f'<circle cx="{jx}" cy="{jy}" r="3.5" fill="#0f172a"/>')
    parts.append("</g>")

    # Elements layer
    parts.append('<g id="elements">')
    for el in session.elements:
        if el.type_id == "node_marker":
            continue
        xform = _rotation_transform(el)
        parts.append(f'<g transform="{xform}">{_render_symbol(el)}</g>')
        # Unrotated crisp labels
        if el.type_id not in ("connector", "ground"):
            spec = el.spec
            label_y = el.y - ((spec.height // 2) + 8 if spec else 26)
            val_str = el.display_value()
            parts.append(
                f'<text x="{el.x}" y="{label_y}" text-anchor="middle" font-size="11" '
                f'font-weight="bold" fill="#1e40af">{_esc(el.ref_id)}</text>'
            )
            if val_str:
                val_y = el.y + ((spec.height // 2) + 14 if spec else 28)
                parts.append(
                    f'<text x="{el.x}" y="{val_y}" text-anchor="middle" font-size="10" '
                    f'fill="#475569">{_esc(val_str)}</text>'
                )
    parts.append("</g>")
    parts.append("</svg>")
    return "\n".join(parts)


def render_preview(
    session: CircuitSession,
    output_path: str | pathlib.Path,
    show_grid: bool = True,
    show_nets: bool = False,
) -> pathlib.Path:
    """Write schematic preview to `.svg` (or `.png` if ImageMagick/rsvg-convert is installed)."""
    out = pathlib.Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    svg = render_svg(session, show_grid=show_grid, show_nets=show_nets)

    if out.suffix.lower() == ".svg":
        out.write_text(svg, encoding="utf-8")
        return out

    if out.suffix.lower() == ".png":
        svg_tmp = out.with_suffix(".svg")
        svg_tmp.write_text(svg, encoding="utf-8")
        rsvg = shutil.which("rsvg-convert")
        magick = shutil.which("magick") or (None if sys.platform.startswith("win") else shutil.which("convert"))
        if rsvg:
            subprocess.run([rsvg, "-o", str(out), str(svg_tmp)], check=True)
            svg_tmp.unlink(missing_ok=True)
            return out
        if magick:
            subprocess.run([magick, str(svg_tmp), str(out)], check=True)
            svg_tmp.unlink(missing_ok=True)
            return out
        try:
            from ewb_mcp.svg_png import render_svg_to_png_pillow

            render_svg_to_png_pillow(svg, out)
            svg_tmp.unlink(missing_ok=True)
            return out
        except Exception as exc:
            raise RuntimeError(
                f"PNG rasterization requires Pillow, `rsvg-convert`, or ImageMagick (SVG written to {svg_tmp}): {exc}"
            ) from exc

    out.write_text(svg, encoding="utf-8")
    return out
