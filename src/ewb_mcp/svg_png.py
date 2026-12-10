"""Cross-platform Pillow fallback SVG-to-PNG rasterizer for `ewb-mcp` plots and schematic previews.

When `rsvg-convert` or ImageMagick is unavailable (for example on a fresh Windows 10/11 install),
this lightweight renderer draws the SVG primitives emitted by `ewb_mcp.plotter` and
`ewb_mcp.renderer` (`rect`, `line`, `polyline`, `polygon`, `circle`, `ellipse`, `path`, `text`,
and `<g transform="translate(...) rotate(...)">`) directly into a crisp PNG using Pillow.
"""

from __future__ import annotations

import math
import pathlib
import re
import xml.etree.ElementTree as ET
from typing import Any


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_float(val: str | None, default: float = 0.0) -> float:
    if not val:
        return default
    m = re.match(r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", val)
    return float(m.group(1)) if m else default


def _parse_color(val: str | None) -> tuple[int, int, int] | None:
    if not val:
        return None
    s = val.strip().lower()
    if s in ("none", "transparent"):
        return None
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(c * 2 for c in hx)
        if len(hx) >= 6:
            return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
    named = {
        "white": (255, 255, 255),
        "black": (0, 0, 0),
        "red": (220, 38, 38),
        "blue": (37, 99, 235),
        "green": (22, 163, 74),
        "gray": (128, 128, 128),
        "grey": (128, 128, 128),
    }
    return named.get(s)


def _apply_transform(
    x: float,
    y: float,
    transforms: list[tuple[str, tuple[float, ...]]],
) -> tuple[float, float]:
    # Apply transforms from innermost to outermost
    cx, cy = x, y
    for kind, args in reversed(transforms):
        if kind == "translate":
            cx += args[0]
            cy += args[1] if len(args) > 1 else 0.0
        elif kind == "rotate":
            ang = math.radians(args[0])
            ox = args[1] if len(args) >= 3 else 0.0
            oy = args[2] if len(args) >= 3 else 0.0
            dx, dy = cx - ox, cy - oy
            ca, sa = math.cos(ang), math.sin(ang)
            cx = ox + dx * ca - dy * sa
            cy = oy + dx * sa + dy * ca
        elif kind == "scale":
            sx = args[0]
            sy = args[1] if len(args) > 1 else sx
            cx *= sx
            cy *= sy
    return cx, cy


def _parse_transforms(attr: str | None) -> list[tuple[str, tuple[float, ...]]]:
    if not attr:
        return []
    out: list[tuple[str, tuple[float, ...]]] = []
    for name, arg_s in re.findall(r"(translate|rotate|scale)\s*\(([^)]*)\)", attr):
        nums = tuple(float(n) for n in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", arg_s))
        if nums:
            out.append((name, nums))
    return out


def _parse_points(attr: str | None) -> list[tuple[float, float]]:
    if not attr:
        return []
    nums = [float(n) for n in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", attr)]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _parse_path_polylines(d: str) -> list[list[tuple[float, float]]]:
    """Convert basic SVG path commands (M/L/H/V/Q/T/C/A/Z) into drawable polylines."""
    tokens = re.findall(r"[MLHVQTCASZmlhvqtcasz]|[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", d)
    polylines: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    last_qx, last_qy = 0.0, 0.0
    cmd = ""
    i = 0

    def has_n(n: int) -> bool:
        return i + n <= len(tokens)

    def next_f() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            if cmd in ("Z", "z"):
                if cur:
                    cur.append(cur[0])
                continue
        if cmd in ("M", "m") and has_n(2):
            if cur:
                polylines.append(cur)
                cur = []
            nx, ny = next_f(), next_f()
            cx, cy = (cx + nx, cy + ny) if cmd == "m" else (nx, ny)
            last_qx, last_qy = cx, cy
            cur.append((cx, cy))
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l") and has_n(2):
            nx, ny = next_f(), next_f()
            cx, cy = (cx + nx, cy + ny) if cmd == "l" else (nx, ny)
            last_qx, last_qy = cx, cy
            cur.append((cx, cy))
        elif cmd in ("H", "h") and has_n(1):
            nx = next_f()
            cx = cx + nx if cmd == "h" else nx
            last_qx, last_qy = cx, cy
            cur.append((cx, cy))
        elif cmd in ("V", "v") and has_n(1):
            ny = next_f()
            cy = cy + ny if cmd == "v" else ny
            last_qx, last_qy = cx, cy
            cur.append((cx, cy))
        elif cmd in ("Q", "q") and has_n(4):
            x1, y1, x2, y2 = next_f(), next_f(), next_f(), next_f()
            if cmd == "q":
                x1, y1, x2, y2 = cx + x1, cy + y1, cx + x2, cy + y2
            sx, sy = cx, cy
            for step in range(1, 9):
                t = step / 8.0
                mt = 1.0 - t
                cur.append((mt * mt * sx + 2 * mt * t * x1 + t * t * x2, mt * mt * sy + 2 * mt * t * y1 + t * t * y2))
            last_qx, last_qy = x1, y1
            cx, cy = x2, y2
        elif cmd in ("T", "t") and has_n(2):
            x2, y2 = next_f(), next_f()
            if cmd == "t":
                x2, y2 = cx + x2, cy + y2
            x1, y1 = 2 * cx - last_qx, 2 * cy - last_qy
            sx, sy = cx, cy
            for step in range(1, 9):
                t = step / 8.0
                mt = 1.0 - t
                cur.append((mt * mt * sx + 2 * mt * t * x1 + t * t * x2, mt * mt * sy + 2 * mt * t * y1 + t * t * y2))
            last_qx, last_qy = x1, y1
            cx, cy = x2, y2
        elif cmd in ("C", "c") and has_n(6):
            x1, y1, x2, y2, x3, y3 = next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
            if cmd == "c":
                x1, y1, x2, y2, x3, y3 = cx + x1, cy + y1, cx + x2, cy + y2, cx + x3, cy + y3
            sx, sy = cx, cy
            for step in range(1, 11):
                t = step / 10.0
                mt = 1.0 - t
                px = mt**3 * sx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3
                py = mt**3 * sy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3
                cur.append((px, py))
            last_qx, last_qy = x2, y2
            cx, cy = x3, y3
        elif cmd in ("A", "a") and has_n(7):
            rx, ry, _rot, _la, sweep, nx, ny = (
                next_f(), next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
            )
            if cmd == "a":
                nx, ny = cx + nx, cy + ny
            mx, my = (cx + nx) / 2.0, (cy + ny) / 2.0
            dx, dy = nx - cx, ny - cy
            dist = math.hypot(dx, dy) or 1.0
            bulge = min(abs(rx), abs(ry), dist * 0.6) * (1.0 if sweep > 0 else -1.0)
            nx_p, ny_p = -dy / dist, dx / dist
            ctrl_x, ctrl_y = mx + nx_p * bulge * 1.4, my + ny_p * bulge * 1.4
            sx, sy = cx, cy
            for step in range(1, 9):
                t = step / 8.0
                mt = 1.0 - t
                cur.append((mt * mt * sx + 2 * mt * t * ctrl_x + t * t * nx, mt * mt * sy + 2 * mt * t * ctrl_y + t * t * ny))
            last_qx, last_qy = ctrl_x, ctrl_y
            cx, cy = nx, ny
        else:
            i += 1
    if cur:
        polylines.append(cur)
    return polylines


def render_svg_to_png_pillow(svg_text: str, output_path: pathlib.Path) -> pathlib.Path:
    """Render an `ewb-mcp` SVG string directly to PNG using Pillow (zero external CLI tools)."""
    from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-untyped]

    root = ET.fromstring(svg_text)
    vb = root.attrib.get("viewBox", "")
    vb_nums = [float(n) for n in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)", vb)]
    if len(vb_nums) == 4:
        vx, vy, vw, vh = vb_nums
    else:
        vx, vy = 0.0, 0.0
        vw = _parse_float(root.attrib.get("width"), 900.0)
        vh = _parse_float(root.attrib.get("height"), 600.0)

    w_px = max(100, int(round(_parse_float(root.attrib.get("width"), vw))))
    h_px = max(100, int(round(_parse_float(root.attrib.get("height"), vh))))
    sx = w_px / max(vw, 1.0)
    sy = h_px / max(vh, 1.0)

    img = Image.new("RGB", (w_px, h_px), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    font_cache: dict[int, Any] = {}

    def get_font(sz: int) -> Any:
        sz_clamped = max(8, min(32, sz))
        if sz_clamped not in font_cache:
            try:
                font_cache[sz_clamped] = ImageFont.load_default(size=sz_clamped)
            except TypeError:
                font_cache[sz_clamped] = ImageFont.load_default()
        return font_cache[sz_clamped]

    def map_pt(x: float, y: float, tfs: list[tuple[str, tuple[float, ...]]]) -> tuple[float, float]:
        tx, ty = _apply_transform(x, y, tfs)
        return (tx - vx) * sx, (ty - vy) * sy

    def walk(node: ET.Element, parent_tfs: list[tuple[str, tuple[float, ...]]], inherited: dict[str, str]) -> None:
        tag = _strip_ns(node.tag)
        if tag in ("defs", "style", "title", "desc"):
            return
        tfs = parent_tfs + _parse_transforms(node.attrib.get("transform"))
        attrs = dict(inherited)
        for k in ("fill", "stroke", "stroke-width", "font-size", "text-anchor"):
            if k in node.attrib:
                attrs[k] = node.attrib[k]

        fill = _parse_color(attrs.get("fill"))
        stroke = _parse_color(attrs.get("stroke"))
        sw = max(1, int(round(_parse_float(attrs.get("stroke-width"), 1.0) * min(sx, sy))))

        if tag == "rect":
            x = _parse_float(node.attrib.get("x"))
            y = _parse_float(node.attrib.get("y"))
            rw = _parse_float(node.attrib.get("width"))
            rh = _parse_float(node.attrib.get("height"))
            p0 = map_pt(x, y, tfs)
            p1 = map_pt(x + rw, y + rh, tfs)
            box = [min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])]
            if fill is not None or stroke is not None:
                draw.rectangle(box, fill=fill, outline=stroke, width=sw if stroke else 0)
        elif tag == "line":
            p0 = map_pt(_parse_float(node.attrib.get("x1")), _parse_float(node.attrib.get("y1")), tfs)
            p1 = map_pt(_parse_float(node.attrib.get("x2")), _parse_float(node.attrib.get("y2")), tfs)
            if stroke is not None:
                draw.line([p0, p1], fill=stroke, width=sw)
        elif tag in ("polyline", "polygon"):
            pts = [map_pt(px, py, tfs) for px, py in _parse_points(node.attrib.get("points"))]
            if len(pts) >= 2:
                if tag == "polygon":
                    draw.polygon(pts, fill=fill, outline=stroke)
                elif stroke is not None:
                    draw.line(pts, fill=stroke, width=sw)
        elif tag == "circle":
            cx_v = _parse_float(node.attrib.get("cx"))
            cy_v = _parse_float(node.attrib.get("cy"))
            r = _parse_float(node.attrib.get("r"))
            p0 = map_pt(cx_v - r, cy_v - r, tfs)
            p1 = map_pt(cx_v + r, cy_v + r, tfs)
            box = [min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])]
            draw.ellipse(box, fill=fill, outline=stroke, width=sw if stroke else 0)
        elif tag == "ellipse":
            cx_v = _parse_float(node.attrib.get("cx"))
            cy_v = _parse_float(node.attrib.get("cy"))
            rx = _parse_float(node.attrib.get("rx"))
            ry = _parse_float(node.attrib.get("ry"))
            p0 = map_pt(cx_v - rx, cy_v - ry, tfs)
            p1 = map_pt(cx_v + rx, cy_v + ry, tfs)
            box = [min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])]
            draw.ellipse(box, fill=fill, outline=stroke, width=sw if stroke else 0)
        elif tag == "path":
            for poly in _parse_path_polylines(node.attrib.get("d", "")):
                pts = [map_pt(px, py, tfs) for px, py in poly]
                if len(pts) >= 2 and stroke is not None:
                    draw.line(pts, fill=stroke, width=sw)
        elif tag == "text":
            txt = "".join(node.itertext()).strip()
            if txt:
                px, py = map_pt(_parse_float(node.attrib.get("x")), _parse_float(node.attrib.get("y")), tfs)
                fsz = int(round(_parse_float(attrs.get("font-size"), 11.0) * min(sx, sy)))
                font = get_font(fsz)
                col = fill or (15, 23, 42)
                anchor = attrs.get("text-anchor", "start")
                tb = draw.textbbox((0, 0), txt, font=font)
                tw = tb[2] - tb[0]
                th = tb[3] - tb[1]
                dx = -tw / 2.0 if anchor == "middle" else (-tw if anchor == "end" else 0.0)
                draw.text((px + dx, py - th * 0.85), txt, fill=col, font=font)

        for child in node:
            walk(child, tfs, attrs)

    walk(root, [], {"fill": "#0f172a"})
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), format="PNG")
    return output_path
