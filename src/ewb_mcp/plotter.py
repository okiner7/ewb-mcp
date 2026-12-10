"""Zero-dependency SVG (and optional PNG) waveform & Bode plot generator."""

from __future__ import annotations

import html
import math
import pathlib
import shutil
import subprocess
import sys
from typing import Any

_TRACE_COLORS = (
    "#2563eb",  # blue
    "#dc2626",  # red
    "#16a34a",  # green
    "#d97706",  # amber
    "#9333ea",  # purple
    "#0891b2",  # cyan
)


def _esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def _rasterize_if_png(svg: str, output_path: pathlib.Path) -> pathlib.Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.suffix.lower() != ".png":
        output_path.write_text(svg, encoding="utf-8")
        return output_path

    svg_tmp = output_path.with_suffix(".svg")
    svg_tmp.write_text(svg, encoding="utf-8")
    rsvg = shutil.which("rsvg-convert")
    magick = shutil.which("magick") or (None if sys.platform.startswith("win") else shutil.which("convert"))
    if rsvg:
        subprocess.run([rsvg, "-o", str(output_path), str(svg_tmp)], check=True)
        svg_tmp.unlink(missing_ok=True)
        return output_path
    if magick:
        subprocess.run([magick, str(svg_tmp), str(output_path)], check=True)
        svg_tmp.unlink(missing_ok=True)
        return output_path
    try:
        from ewb_mcp.svg_png import render_svg_to_png_pillow

        render_svg_to_png_pillow(svg, output_path)
        svg_tmp.unlink(missing_ok=True)
        return output_path
    except Exception as exc:
        raise RuntimeError(
            f"PNG export requires Pillow, `rsvg-convert`, or ImageMagick (SVG saved to {svg_tmp}): {exc}"
        ) from exc


def _fmt_freq(hz: float) -> str:
    if hz >= 1e9:
        return f"{hz / 1e9:g}G"
    if hz >= 1e6:
        return f"{hz / 1e6:g}M"
    if hz >= 1e3:
        return f"{hz / 1e3:g}k"
    return f"{hz:g}"


def render_bode_svg(ac_result: dict[str, Any], title: str = "Bode Plot") -> str:
    """Render a dual-pane Bode diagram (Magnitude dB + Phase deg vs log10 frequency)."""
    freqs: list[float] = ac_result["frequencies_hz"]
    mag_db: list[float] = ac_result["magnitude_db"]
    phase_deg: list[float] = ac_result["phase_deg"]
    cutoffs: list[float] = ac_result.get("cutoff_3db_hz", [])

    W, H = 780, 520
    left, right = 72, W - 30
    pw = right - left

    log_f = [math.log10(f) for f in freqs]
    f_min, f_max = min(log_f), max(log_f)
    if f_max == f_min:
        f_max = f_min + 1.0

    def map_x(lf: float) -> float:
        return left + (lf - f_min) / (f_max - f_min) * pw

    # Panel 1: Magnitude (dB)
    p1_top, p1_bot = 46, 246
    db_min = min(mag_db)
    db_max = max(mag_db)
    if db_max - db_min < 1.0:
        db_min -= 5.0
        db_max += 5.0
    else:
        pad = (db_max - db_min) * 0.08
        db_min -= pad
        db_max += pad

    def map_y1(v: float) -> float:
        return p1_bot - (v - db_min) / (db_max - db_min) * (p1_bot - p1_top)

    # Panel 2: Phase (deg)
    p2_top, p2_bot = 286, 466
    ph_min = min(-180.0, min(phase_deg))
    ph_max = max(180.0, max(phase_deg))
    if max(phase_deg) <= 95.0 and min(phase_deg) >= -95.0:
        ph_min, ph_max = -95.0, 95.0

    def map_y2(v: float) -> float:
        return p2_bot - (v - ph_min) / (ph_max - ph_min) * (p2_bot - p2_top)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'font-family="DejaVu Sans, Arial, sans-serif">',
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        f'<text x="{left}" y="26" font-size="14" font-weight="bold" fill="#0f172a">{_esc(title)} '
        f'(out=V({ac_result.get("output_node")}), engine={ac_result.get("engine")})</text>',
        f'<rect x="{left}" y="{p1_top}" width="{pw}" height="{p1_bot - p1_top}" fill="#f8fafc" stroke="#94a3b8"/>',
        f'<rect x="{left}" y="{p2_top}" width="{pw}" height="{p2_bot - p2_top}" fill="#f8fafc" stroke="#94a3b8"/>',
    ]

    # Decade vertical gridlines
    d_start = math.floor(f_min)
    d_end = math.ceil(f_max)
    for dec in range(d_start, d_end + 1):
        if f_min - 1e-9 <= dec <= f_max + 1e-9:
            gx = map_x(dec)
            parts.append(f'<line x1="{gx:.1f}" y1="{p1_top}" x2="{gx:.1f}" y2="{p1_bot}" stroke="#e2e8f0"/>')
            parts.append(f'<line x1="{gx:.1f}" y1="{p2_top}" x2="{gx:.1f}" y2="{p2_bot}" stroke="#e2e8f0"/>')
            parts.append(
                f'<text x="{gx:.1f}" y="{p2_bot + 18}" text-anchor="middle" font-size="10" fill="#475569">'
                f'{_fmt_freq(10.0 ** dec)}Hz</text>'
            )

    # Horizontal gridlines (5 ticks per panel)
    for i in range(5):
        v1 = db_min + i * (db_max - db_min) / 4.0
        y1 = map_y1(v1)
        parts.append(f'<line x1="{left}" y1="{y1:.1f}" x2="{right}" y2="{y1:.1f}" stroke="#e2e8f0"/>')
        parts.append(
            f'<text x="{left - 8}" y="{y1 + 4:.1f}" text-anchor="end" font-size="10" fill="#475569">{v1:.1f}</text>'
        )

        v2 = ph_min + i * (ph_max - ph_min) / 4.0
        y2 = map_y2(v2)
        parts.append(f'<line x1="{left}" y1="{y2:.1f}" x2="{right}" y2="{y2:.1f}" stroke="#e2e8f0"/>')
        parts.append(
            f'<text x="{left - 8}" y="{y2 + 4:.1f}" text-anchor="end" font-size="10" fill="#475569">{v2:.0f}°</text>'
        )

    # Axis titles
    parts.append(
        f'<text x="18" y="{(p1_top + p1_bot) / 2:.0f}" transform="rotate(-90 18 {(p1_top + p1_bot) / 2:.0f})" '
        f'text-anchor="middle" font-size="11" font-weight="bold" fill="#1e293b">Magnitude (dB)</text>'
    )
    parts.append(
        f'<text x="18" y="{(p2_top + p2_bot) / 2:.0f}" transform="rotate(-90 18 {(p2_top + p2_bot) / 2:.0f})" '
        f'text-anchor="middle" font-size="11" font-weight="bold" fill="#1e293b">Phase (deg)</text>'
    )
    parts.append(
        f'<text x="{(left + right) / 2:.0f}" y="{H - 12}" text-anchor="middle" font-size="11" '
        f'font-weight="bold" fill="#1e293b">Frequency (Hz, log scale)</text>'
    )

    # Cutoff -3dB vertical markers
    for fc in cutoffs[:3]:
        if fc > 0:
            cx = map_x(math.log10(fc))
            parts.append(
                f'<line x1="{cx:.1f}" y1="{p1_top}" x2="{cx:.1f}" y2="{p2_bot}" '
                f'stroke="#dc2626" stroke-dasharray="5,4" stroke-width="1.3"/>'
            )
            parts.append(
                f'<text x="{cx + 5:.1f}" y="{p1_top + 14}" font-size="10" font-weight="bold" fill="#dc2626">'
                f'fc={_fmt_freq(fc)}Hz</text>'
            )

    # Magnitude & phase polylines
    pts1 = " ".join(f"{map_x(lf):.1f},{map_y1(v):.1f}" for lf, v in zip(log_f, mag_db))
    pts2 = " ".join(f"{map_x(lf):.1f},{map_y2(v):.1f}" for lf, v in zip(log_f, phase_deg))
    parts.append(f'<polyline points="{pts1}" fill="none" stroke="#2563eb" stroke-width="2.2"/>')
    parts.append(f'<polyline points="{pts2}" fill="none" stroke="#16a34a" stroke-width="2.2"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def render_waveform_svg(
    sim_result: dict[str, Any],
    title: str = "Waveform Plot",
    y_label: str = "Voltage (V)",
) -> str:
    """Render DC-sweep or Transient multi-trace waveform plot as standalone SVG."""
    xs: list[float] = sim_result["x_values"]
    traces: dict[str, list[float]] = sim_result["traces"]
    x_label: str = sim_result.get("x_label", "X")

    W, H = 780, 420
    left, right, top, bot = 72, W - 30, 48, H - 54
    pw, ph = right - left, bot - top

    x_min, x_max = (min(xs), max(xs)) if xs else (0.0, 1.0)
    if x_max == x_min:
        x_max = x_min + 1.0

    all_y = [y for ys in traces.values() for y in ys]
    y_min, y_max = (min(all_y), max(all_y)) if all_y else (-1.0, 1.0)
    if y_max - y_min < 1e-9:
        y_min -= 1.0
        y_max += 1.0
    else:
        pad = (y_max - y_min) * 0.08
        y_min -= pad
        y_max += pad

    def map_x(v: float) -> float:
        return left + (v - x_min) / (x_max - x_min) * pw

    def map_y(v: float) -> float:
        return bot - (v - y_min) / (y_max - y_min) * ph

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'font-family="DejaVu Sans, Arial, sans-serif">',
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        f'<text x="{left}" y="26" font-size="14" font-weight="bold" fill="#0f172a">{_esc(title)}</text>',
        f'<rect x="{left}" y="{top}" width="{pw}" height="{ph}" fill="#f8fafc" stroke="#94a3b8"/>',
    ]

    for i in range(6):
        vx = x_min + i * (x_max - x_min) / 5.0
        gx = map_x(vx)
        parts.append(f'<line x1="{gx:.1f}" y1="{top}" x2="{gx:.1f}" y2="{bot}" stroke="#e2e8f0"/>')
        parts.append(
            f'<text x="{gx:.1f}" y="{bot + 18}" text-anchor="middle" font-size="10" fill="#475569">{vx:.4g}</text>'
        )

    for i in range(5):
        vy = y_min + i * (y_max - y_min) / 4.0
        gy = map_y(vy)
        parts.append(f'<line x1="{left}" y1="{gy:.1f}" x2="{right}" y2="{gy:.1f}" stroke="#e2e8f0"/>')
        parts.append(
            f'<text x="{left - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="10" fill="#475569">{vy:.4g}</text>'
        )

    # Zero line
    if y_min < 0.0 < y_max:
        y0 = map_y(0.0)
        parts.append(f'<line x1="{left}" y1="{y0:.1f}" x2="{right}" y2="{y0:.1f}" stroke="#94a3b8" stroke-dasharray="4,3"/>')

    # Traces + legend
    leg_x = left + 12
    for idx, (name, ys) in enumerate(traces.items()):
        color = _TRACE_COLORS[idx % len(_TRACE_COLORS)]
        pts = " ".join(f"{map_x(x):.1f},{map_y(y):.1f}" for x, y in zip(xs, ys))
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.1"/>')
        parts.append(f'<line x1="{leg_x}" y1="{top + 14}" x2="{leg_x + 16}" y2="{top + 14}" stroke="{color}" stroke-width="2.5"/>')
        parts.append(f'<text x="{leg_x + 20}" y="{top + 18}" font-size="11" font-weight="bold" fill="{color}">{_esc(name)}</text>')
        leg_x += 28 + len(name) * 7

    parts.append(
        f'<text x="{(left + right) / 2:.0f}" y="{H - 12}" text-anchor="middle" font-size="11" '
        f'font-weight="bold" fill="#1e293b">{_esc(x_label)}</text>'
    )
    parts.append(
        f'<text x="18" y="{(top + bot) / 2:.0f}" transform="rotate(-90 18 {(top + bot) / 2:.0f})" '
        f'text-anchor="middle" font-size="11" font-weight="bold" fill="#1e293b">{_esc(y_label)}</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def plot_bode(ac_result: dict[str, Any], output_path: str | pathlib.Path, title: str = "Bode Plot") -> pathlib.Path:
    svg = render_bode_svg(ac_result, title=title)
    return _rasterize_if_png(svg, pathlib.Path(output_path))


def plot_waveform(
    sim_result: dict[str, Any],
    output_path: str | pathlib.Path,
    title: str = "Waveform Plot",
    y_label: str = "Voltage (V)",
) -> pathlib.Path:
    svg = render_waveform_svg(sim_result, title=title, y_label=y_label)
    return _rasterize_if_png(svg, pathlib.Path(output_path))
