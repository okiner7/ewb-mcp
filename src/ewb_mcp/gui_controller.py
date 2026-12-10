"""Cross-platform live EWB 5.12 GUI controller & screenshot cropper (Windows Win32 + Linux Wine/Hyprland/Xvfb).

Backends:
  - Windows 10/11 (native): launches `WEWB32.EXE` directly, controls window via Win32 `ctypes`
    (`user32`/`gdi32`), captures screenshots via `PrintWindow` (works even in `mode="headless"`
    when occluded by other windows), and crops via `Pillow`.
  - Linux visible mode (Hyprland): runs `WEWB32.EXE` inside our isolated Wine Virtual Desktop
    (`EWB512`), controls via `hyprctl dispatch sendshortcut`, and captures via `grim -g`.
  - Linux headless mode (Xvfb): runs EWB on a private virtual X11 display, injects clicks/keys
    via built-in `libX11` + `libXtst` (`XTest`), and captures via ImageMagick `import`.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
from typing import Any, Literal

from ewb_mcp.wine_launcher import (
    WineConfig,
    WindowMode,
    ensure_prefix,
    is_windows,
    linux_to_wine_path,
)

CropMode = Literal["circuit", "canvas", "instrument", "full"]


def _is_titlebar_pixel(r: int, g: int, b: int) -> bool:
    """Match Win98 / Wine / Windows floating dialog titlebar fill colors (inactive gray or active blue)."""
    # Inactive Win98 titlebar: exact (128, 128, 128)
    if r == 128 and g == 128 and b == 128:
        return True
    # Active Win98/Wine/Windows blue titlebar variants (#000080, #0a246a, #3a6ea5, #1084d0, #0078d7)
    if b >= 100 and b - r >= 60 and b - g >= 30 and r <= 80:
        return True
    return False


def _load_rgb_bytes(png_path: pathlib.Path) -> tuple[int, int, bytes] | None:
    """Load `(width, height, rgb_bytes)` via Pillow (cross-platform), with ImageMagick fallback."""
    try:
        from PIL import Image  # type: ignore[import-untyped]

        with Image.open(png_path) as im:
            rgb = im.convert("RGB")
            return rgb.width, rgb.height, rgb.tobytes()
    except Exception:
        pass

    magick = shutil.which("magick") or (None if is_windows() else shutil.which("convert"))
    if not magick:
        return None
    id_cmd = (
        [magick, "identify", "-format", "%w %h", str(png_path)]
        if magick.endswith("magick")
        else ["identify", "-format", "%w %h", str(png_path)]
    )
    proc = subprocess.run(id_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or len(proc.stdout.strip().split()) != 2:
        return None
    w, h = map(int, proc.stdout.strip().split())
    raw_proc = subprocess.run([magick, str(png_path), "-depth", "8", "rgb:-"], capture_output=True, check=False)
    if raw_proc.returncode != 0 or len(raw_proc.stdout) < w * h * 3:
        return None
    return w, h, raw_proc.stdout


def detect_floating_instrument_boxes(
    png_path: pathlib.Path,
) -> list[tuple[int, int, int, int]]:
    """Detect floating instrument dialog bounding boxes `(x0, y0, x1, y1)` in a full EWB screenshot."""
    loaded = _load_rgb_bytes(png_path)
    if not loaded:
        return []
    w, h, buf = loaded
    if w < 300 or h < 300:
        return []

    def px(x: int, y: int) -> tuple[int, int, int]:
        i = (y * w + x) * 3
        return buf[i], buf[i + 1], buf[i + 2]

    y_min = 122
    y_max = h - 60
    x_min = 4
    x_max = w - 20

    boxes: list[tuple[int, int, int, int]] = []
    y = y_min
    while y < y_max:
        x = x_min
        found_on_row = False
        while x < x_max:
            if _is_titlebar_pixel(*px(x, y)) and not _is_titlebar_pixel(*px(x, y - 1)):
                run_start = x
                while x < x_max and _is_titlebar_pixel(*px(x, y)):
                    x += 1
                run_end = x - 1
                run_w = run_end - run_start + 1
                if 150 <= run_w <= 750:
                    mid_x = (run_start + run_end) // 2
                    bevel_ok = all(
                        px(mid_x, y - d)[0] >= 200 and px(mid_x, y - d)[1] >= 200 and px(mid_x, y - d)[2] >= 200
                        for d in (1, 2, 3)
                    )
                    if not bevel_ok:
                        continue
                    probes = [run_start + int(run_w * f) for f in (0.35, 0.55, 0.75)]
                    t_bot = y
                    for yy in range(y + 1, min(h - 30, y + 32)):
                        if sum(1 for sx in probes if _is_titlebar_pixel(*px(sx, yy))) >= 2:
                            t_bot = yy
                        elif yy - y >= 16:
                            break
                    tb_h = t_bot - y + 1
                    if not (18 <= tb_h <= 30):
                        continue

                    top_edge = max(0, y - 3)
                    left_edge = max(0, run_start - 3)
                    right_edge = min(w - 1, run_end + 3)

                    span_w = right_edge - left_edge
                    sample_xs = [left_edge + int(span_w * f) for f in (0.12, 0.25, 0.4, 0.55, 0.7, 0.85)]
                    bot_edge = min(h - 22, t_bot + 165)
                    for yy in range(t_bot + 80, min(h - 18, t_bot + 520)):
                        dark_hits = sum(
                            1 for sx in sample_xs if px(sx, yy) in ((106, 106, 106), (64, 64, 64))
                        )
                        if dark_hits >= 5:
                            above_hits = sum(
                                1
                                for sx in sample_xs
                                if px(sx, yy - 1) in ((166, 166, 166), (128, 128, 128), (192, 192, 192), (245, 245, 245))
                            )
                            if above_hits >= 4:
                                bot_edge = yy
                                break

                    boxes.append((left_edge, top_edge, right_edge, bot_edge))
                    found_on_row = True
            else:
                x += 1
        y += 2 if found_on_row else 1

    dedup: list[tuple[int, int, int, int]] = []
    for box in boxes:
        if not any(abs(box[0] - o[0]) < 12 and abs(box[1] - o[1]) < 12 for o in dedup):
            dedup.append(box)
    return dedup


def _erase_wine_leaked_logic_grid(img: Any, dialog_boxes: list[tuple[int, int, int, int]]) -> None:
    """Erase Wine 11.23's leaked hidden LogicAnalyzer 16-row dotted grid ghost if painted in top-right.

    When hidden `LogicAnalyzer` is parked at `(2500, 2500, 1)`, Wine clamps its leaked GDI dotted grid
    into the far top-right corner of the MDI canvas (`x >= w - 460, y <= 380`) with no floating dialog
    frame around it. If no real floating dialog overlaps that corner, detect periodic dotted rows and
    clean them to white so `crop="circuit"` trims tightly to the actual schematic + open instruments.
    """
    from PIL import ImageDraw  # type: ignore[import-untyped]

    cw, ch = img.size
    if cw < 600 or ch < 350:
        return

    # Only inspect the parked top-right corner of the cropped canvas
    rx0 = max(0, cw - 450)
    ry0 = 0
    rx1 = cw
    ry1 = min(ch, 340)

    # Do NOT touch if a real floating dialog overlaps this top-right region
    for bx0, by0, bx1, by1 in dialog_boxes:
        if bx1 > rx0 and by0 < ry1:
            return

    pixels = img.load()
    dotted_rows: list[tuple[int, int, int]] = []  # (y, first_x, last_x)
    for y in range(ry0, ry1):
        dark_xs = [x for x in range(rx0, rx1) if pixels[x, y][0] < 120 and pixels[x, y][1] < 120 and pixels[x, y][2] < 120]
        if len(dark_xs) >= 40:
            span = dark_xs[-1] - dark_xs[0]
            # Periodic dotted line: 40..200 dark pixels distributed across 200..420px width
            if 200 <= span <= 430 and len(dark_xs) <= int(span * 0.65):
                dotted_rows.append((y, dark_xs[0], dark_xs[-1]))

    if len(dotted_rows) >= 10:
        gy0 = max(0, dotted_rows[0][0] - 4)
        gy1 = min(ch - 1, dotted_rows[-1][0] + 18)
        gx0 = max(0, min(r[1] for r in dotted_rows) - 4)
        gx1 = min(cw - 1, max(r[2] for r in dotted_rows) + 4)
        draw = ImageDraw.Draw(img)
        draw.rectangle([gx0, gy0, gx1, gy1], fill=(255, 255, 255))


def _fill_blank_wine_oscilloscope_textboxes(
    img: Any,
    dialog_boxes: list[tuple[int, int, int, int]],
    osc_settings: dict[str, Any] | None,
) -> None:
    """Fill Wine's blank MFC42 Oscilloscope spin-edit boxes with exact decoded `InstSettings.Oscilloscope` values.

    Only draws inside a box if >= 98% of its interior pixels are solid white (so native Windows
    rendering or already-painted text is never overwritten).
    """
    if not osc_settings or not dialog_boxes:
        return
    from PIL import ImageDraw, ImageFont  # type: ignore[import-untyped]

    w, h = img.size
    pixels = img.load()
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=10)
    except TypeError:
        font = ImageFont.load_default()

    # Exact pixel rects relative to the compact 490x187 Oscilloscope dialog frame (verified empirically)
    field_specs: tuple[tuple[tuple[int, int, int, int], str], ...] = (
        ((240, 68, 337, 79), str(osc_settings.get("timebase", ""))),
        ((290, 83, 337, 94), f"{float(osc_settings.get('x_pos', 0.0)):.2f}"),
        ((404, 83, 451, 94), f"{float(osc_settings.get('trigger_level', 0.0)):.2f}"),
        ((240, 130, 337, 141), str(osc_settings.get("ch_a_scale", ""))),
        ((290, 145, 337, 156), f"{float(osc_settings.get('ch_a_y_pos', 0.0)):.2f}"),
        ((364, 130, 461, 141), str(osc_settings.get("ch_b_scale", ""))),
        ((414, 145, 461, 156), f"{float(osc_settings.get('ch_b_y_pos', 0.0)):.2f}"),
    )

    for bx0, by0, bx1, by1 in dialog_boxes:
        bw = bx1 - bx0 + 1
        bh = by1 - by0 + 1
        # Match compact EWB 5.12 Oscilloscope dialog dimensions (~490x187)
        if not (480 <= bw <= 502 and 180 <= bh <= 198):
            continue
        # Confirm Oscilloscope dark-gray/white screen frame exists on the left half
        for (rx0, ry0, rx1, ry1), label in field_specs:
            if not label:
                continue
            ax0, ay0, ax1, ay1 = bx0 + rx0, by0 + ry0, bx0 + rx1, by0 + ry1
            if ax1 >= w or ay1 >= h:
                continue
            total = 0
            white = 0
            for yy in range(ay0 + 1, ay1):
                for xx in range(ax0 + 2, ax1 - 1):
                    total += 1
                    r, g, b = pixels[xx, yy]
                    if r >= 250 and g >= 250 and b >= 250:
                        white += 1
            if total > 0 and (white / total) >= 0.98:
                tb = draw.textbbox((0, 0), label, font=font)
                tw = tb[2] - tb[0]
                th = tb[3] - tb[1]
                tx = max(ax0 + 3, ax1 - tw - 4)
                ty = ay0 + max(0, (ay1 - ay0 - th) // 2) - tb[1]
                draw.text((tx, ty), label, fill=(15, 15, 15), font=font)


def _crop_with_pillow(
    png_path: pathlib.Path,
    *,
    crop: CropMode,
    padding: int,
    border: int,
    instrument_hint_xy: tuple[int, int] | None,
    osc_settings: dict[str, Any] | None = None,
    client_area: bool = False,
) -> pathlib.Path:
    from PIL import Image, ImageChops, ImageOps  # type: ignore[import-untyped]

    try:
        with Image.open(png_path) as im_raw:
            img = im_raw.convert("RGB")
    except Exception:
        return png_path

    w, h = img.size
    if w < 300 or h < 300:
        return png_path

    boxes = detect_floating_instrument_boxes(png_path)
    if not is_windows() and osc_settings and boxes:
        _fill_blank_wine_oscilloscope_textboxes(img, boxes, osc_settings)

    if crop == "instrument":
        if not boxes:
            return _crop_with_pillow(
                png_path, crop="canvas", padding=padding, border=border, instrument_hint_xy=None
            )
        if instrument_hint_xy is not None:
            hx, hy = instrument_hint_xy
            target_screen_y_bot = (h - 23) - hy
            chosen = min(boxes, key=lambda b: abs(b[0] - hx) + abs(b[3] - target_screen_y_bot))
        else:
            chosen = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        x0, y0, x1, y1 = chosen
        cropped = img.crop((x0, y0, min(w, x1 + 1), min(h, y1 + 1)))
        if padding > 0:
            cropped = ImageOps.expand(cropped, border=int(padding), fill=(255, 255, 255))
        if border > 0:
            cropped = ImageOps.expand(cropped, border=int(border), fill=(17, 17, 17))
        cropped.save(str(png_path), format="PNG")
        return png_path

    # Strip EWB 5.12 UI chrome (menus, 2 toolbars, blue MDI titlebar, scrollbars, status bar).
    # When `client_area=True` (Windows PrintWindow cropped to GetClientRect), Win10/11's titlebar,
    # Win32 menu bar, and 7px DWM drop-shadow borders are already stripped cleanly at any DPI.
    if client_area:
        left_m = 4
        top_m = 78
        right_m = 78
        bot_m = 74
    else:
        left_m = 8
        top_m = 118
        right_m = 84
        bot_m = 84
    if boxes:
        max_y1 = max(b[3] for b in boxes)
        max_x1 = max(b[2] for b in boxes)
        if max_y1 > h - bot_m:
            bot_m = max(22, h - max_y1 - 2)
        if max_x1 > w - right_m:
            right_m = max(20, w - max_x1 - 2)

    x_end = max(left_m + 100, w - right_m)
    y_end = max(top_m + 100, h - bot_m)
    canvas = img.crop((left_m, top_m, x_end, y_end))

    # Translate dialog boxes into canvas coordinates and clean any leaked Wine LogicAnalyzer ghost
    shifted_boxes = [(b[0] - left_m, b[1] - top_m, b[2] - left_m, b[3] - top_m) for b in boxes]
    if not is_windows():
        _erase_wine_leaked_logic_grid(canvas, shifted_boxes)

    if crop == "canvas":
        canvas.save(str(png_path), format="PNG")
        return png_path

    # crop == "circuit": tight-trim near-white margins around drawn schematic (+ open dialogs)
    bg = Image.new("RGB", canvas.size, (255, 255, 255))
    diff = ImageChops.difference(canvas, bg).convert("L")
    # Threshold fuzz (~5% = 13/255)
    mask = diff.point(lambda v: 255 if v > 13 else 0)
    bbox = mask.getbbox()
    out_img = canvas.crop(bbox) if bbox else canvas
    if padding > 0:
        out_img = ImageOps.expand(out_img, border=int(padding), fill=(255, 255, 255))
    if border > 0:
        out_img = ImageOps.expand(out_img, border=int(border), fill=(17, 17, 17))
    out_img.save(str(png_path), format="PNG")
    return png_path


def crop_ewb_screenshot(
    png_path: pathlib.Path,
    *,
    crop: CropMode = "circuit",
    padding: int = 20,
    border: int = 1,
    instrument_hint_xy: tuple[int, int] | None = None,
    osc_settings: dict[str, Any] | None = None,
    client_area: bool = False,
) -> pathlib.Path:
    """Strip EWB 5.12 UI chrome (menus, toolbars, scrollbars, status bar) and crop cleanly.

    Modes:
      - "full":       keep full EWB 5.12 window untouched (including UI & popup instrument windows).
      - "canvas":     strip menus, toolbars, blue title bar, scrollbars, and status bar.
      - "circuit":    strip UI chrome, auto-trim white margins around the drawn schematic (and any
                      open floating instrument windows placed inside the canvas), add padding + border.
      - "instrument": detect and tightly crop ONLY a floating instrument dialog (Oscilloscope,
                      Bode Plotter, Multimeter, Function Generator, etc.).
    """
    if crop == "full":
        return png_path

    try:
        import PIL  # noqa: F401  # type: ignore[import-untyped]
        return _crop_with_pillow(
            png_path,
            crop=crop,
            padding=padding,
            border=border,
            instrument_hint_xy=instrument_hint_xy,
            osc_settings=osc_settings,
            client_area=client_area,
        )
    except ImportError:
        pass

    # Fallback: ImageMagick CLI if Pillow is somehow absent
    magick = shutil.which("magick") or (None if is_windows() else shutil.which("convert"))
    if not magick:
        return png_path
    id_cmd = [magick, "identify", "-format", "%w %h", str(png_path)] if magick.endswith("magick") else ["identify", "-format", "%w %h", str(png_path)]
    proc = subprocess.run(id_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or len(proc.stdout.strip().split()) != 2:
        return png_path
    w, h = map(int, proc.stdout.strip().split())
    if w < 300 or h < 300:
        return png_path
    tmp_canvas = png_path.with_suffix(".canvas.png")
    try:
        subprocess.run(
            [magick, str(png_path), "-crop", f"{w - 92}x{h - 202}+8+118", "+repage", str(tmp_canvas)],
            check=True,
            capture_output=True,
        )
        if crop == "canvas":
            tmp_canvas.replace(png_path)
            return png_path
        cmd = [magick, str(tmp_canvas), "-fuzz", "5%", "-trim", "+repage"]
        if padding > 0:
            cmd.extend(["-bordercolor", "white", "-border", f"{int(padding)}x{int(padding)}"])
        if border > 0:
            cmd.extend(["-bordercolor", "#111111", "-border", f"{int(border)}x{int(border)}"])
        cmd.append(str(png_path))
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            tmp_canvas.replace(png_path)
    finally:
        tmp_canvas.unlink(missing_ok=True)
    return png_path


def _click_xtest(display_name: str, x: int, y: int) -> bool:
    """Click at `(x, y)` on a Linux Xvfb display via `libX11` + `libXtst`."""
    x11_name = ctypes.util.find_library("X11")
    xtst_name = ctypes.util.find_library("Xtst")
    if not x11_name or not xtst_name:
        return False

    x11 = ctypes.CDLL(x11_name)
    xtst = ctypes.CDLL(xtst_name)

    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

    dpy = x11.XOpenDisplay(display_name.encode("ascii"))
    if not dpy:
        return False
    try:
        xtst.XTestFakeMotionEvent(dpy, -1, int(x), int(y), 0)
        xtst.XTestFakeButtonEvent(dpy, 1, 1, 0)
        x11.XFlush(dpy)
        time.sleep(0.05)
        xtst.XTestFakeButtonEvent(dpy, 1, 0, 0)
        x11.XFlush(dpy)
        return True
    finally:
        x11.XCloseDisplay(dpy)


def _send_xtest_shortcut(display_name: str, mods: str, key: str) -> bool:
    """Send an X11 keyboard shortcut to an Xvfb display via `libX11` + `libXtst`."""
    x11_name = ctypes.util.find_library("X11")
    xtst_name = ctypes.util.find_library("Xtst")
    if not x11_name or not xtst_name:
        return False

    x11 = ctypes.CDLL(x11_name)
    xtst = ctypes.CDLL(xtst_name)

    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
    x11.XStringToKeysym.restype = ctypes.c_ulong
    x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XKeysymToKeycode.restype = ctypes.c_uint
    xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

    dpy = x11.XOpenDisplay(display_name.encode("ascii"))
    if not dpy:
        return False

    try:
        mod_map = {
            "ctrl": "Control_L",
            "control": "Control_L",
            "alt": "Alt_L",
            "shift": "Shift_L",
            "super": "Super_L",
        }
        mod_codes: list[int] = []
        for token in [t.strip().lower() for t in mods.replace("+", " ").replace(",", " ").split() if t.strip()]:
            ks_name = mod_map.get(token)
            if ks_name:
                ks = x11.XStringToKeysym(ks_name.encode("ascii"))
                kc = x11.XKeysymToKeycode(dpy, ks)
                if kc:
                    mod_codes.append(kc)

        key_norm = key.strip()
        if len(key_norm) == 1 and key_norm.isalpha():
            key_norm = key_norm.lower()
        ks = x11.XStringToKeysym(key_norm.encode("ascii"))
        if not ks:
            ks = x11.XStringToKeysym(key.strip().encode("ascii"))
        kc = x11.XKeysymToKeycode(dpy, ks) if ks else 0
        if not kc:
            return False

        for mc in mod_codes:
            xtst.XTestFakeKeyEvent(dpy, mc, 1, 0)
        xtst.XTestFakeKeyEvent(dpy, kc, 1, 0)
        x11.XFlush(dpy)
        time.sleep(0.05)
        xtst.XTestFakeKeyEvent(dpy, kc, 0, 0)
        for mc in reversed(mod_codes):
            xtst.XTestFakeKeyEvent(dpy, mc, 0, 0)
        x11.XFlush(dpy)
        return True
    finally:
        x11.XCloseDisplay(dpy)


def _image_is_non_black(png_path: pathlib.Path) -> bool:
    """Return True once the capture has actual painted EWB UI pixels (not solid black)."""
    if not png_path.exists():
        return True
    try:
        from PIL import Image, ImageStat  # type: ignore[import-untyped]

        with Image.open(png_path) as im:
            stat = ImageStat.Stat(im.convert("L"))
            return stat.mean[0] > 12.0
    except Exception:
        return True


class EWBGuiError(RuntimeError):
    """Raised when live EWB GUI control or screenshot capture fails."""


def find_hyprland_ewb_window(desktop_name: str = "EWB512") -> dict[str, Any] | None:
    """Locate the EWB Wine Virtual Desktop window via `hyprctl clients -j`."""
    hyprctl = shutil.which("hyprctl")
    if not hyprctl:
        return None
    proc = subprocess.run([hyprctl, "clients", "-j"], capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        clients = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None

    target_lower = desktop_name.lower()
    for c in clients:
        title = str(c.get("title", "")).lower()
        cls = str(c.get("class", "")).lower()
        if target_lower in title and ("wine" in title or "explorer" in cls):
            return c
    for c in clients:
        title = str(c.get("title", "")).lower()
        cls = str(c.get("class", "")).lower()
        if "electronics workbench" in title or "wewb32" in cls:
            return c
    return None


def _active_hyprland_workspace_id() -> int | None:
    hyprctl = shutil.which("hyprctl")
    if not hyprctl:
        return None
    proc = subprocess.run([hyprctl, "activeworkspace", "-j"], capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return int(json.loads(proc.stdout).get("id"))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _pick_free_x_display(start: int = 99) -> int:
    for d in range(start, start + 50):
        if not pathlib.Path(f"/tmp/.X{d}-lock").exists():
            return d
    return start


class EWBGuiController:
    """Manages lifecycle, shortcuts, and screenshots of live EWB 5.12 (Windows Win32 + Linux Wine)."""

    def __init__(self, cfg: WineConfig | None = None) -> None:
        self.cfg = cfg or WineConfig.from_env()
        self._ewb_proc: subprocess.Popen[bytes] | None = None
        self._xvfb_proc: subprocess.Popen[bytes] | None = None
        self._headless_display: str | None = None
        self._mode: WindowMode = "visible"
        self._current_circuit: pathlib.Path | None = None

    def _resolution_wh(self) -> tuple[int, int]:
        try:
            w_s, h_s = self.cfg.resolution.lower().split("x", 1)
            return int(w_s), int(h_s)
        except ValueError:
            return 1280, 960

    def _win32_window(self) -> dict[str, Any] | None:
        from ewb_mcp import win32_gui

        pid = self._ewb_proc.pid if self._ewb_proc and self._ewb_proc.poll() is None else None
        return win32_gui.find_ewb_window(pid=pid)

    def is_running(self) -> bool:
        if self._ewb_proc is not None and self._ewb_proc.poll() is None:
            return True
        if is_windows():
            try:
                return self._win32_window() is not None
            except Exception:
                return False
        if self._mode == "visible" and find_hyprland_ewb_window(self.cfg.desktop_name) is not None:
            return True
        return False

    def status(self) -> dict[str, Any]:
        if is_windows():
            win = None
            try:
                win = self._win32_window()
            except Exception:
                win = None
            return {
                "running": self.is_running(),
                "platform": "windows",
                "mode": self._mode,
                "pid": self._ewb_proc.pid if self._ewb_proc and self._ewb_proc.poll() is None else (win["pid"] if win else None),
                "circuit_path": str(self._current_circuit) if self._current_circuit else None,
                "window": win,
            }

        win = find_hyprland_ewb_window(self.cfg.desktop_name) if self._mode == "visible" else None
        return {
            "running": self.is_running(),
            "platform": "linux-wine",
            "mode": self._mode,
            "pid": self._ewb_proc.pid if self._ewb_proc and self._ewb_proc.poll() is None else None,
            "circuit_path": str(self._current_circuit) if self._current_circuit else None,
            "headless_display": self._headless_display,
            "window": (
                {
                    "address": win.get("address"),
                    "title": win.get("title"),
                    "at": win.get("at"),
                    "size": win.get("size"),
                    "workspace": (win.get("workspace") or {}).get("id"),
                }
                if win
                else None
            ),
        }

    def stop_ewb(self) -> dict[str, Any]:
        """Stop the live EWB 5.12 instance cleanly (native process on Windows, isolated Wine prefix on Linux)."""
        if is_windows():
            from ewb_mcp import win32_gui

            win = None
            try:
                win = self._win32_window()
            except Exception:
                pass
            pid = win["pid"] if win else (self._ewb_proc.pid if self._ewb_proc is not None else None)
            win32_gui.close_window(win["hwnd"] if win else None, self._ewb_proc, pid=pid)
            self._ewb_proc = None
            loc_file = self.cfg.ewb_dir / "ewb1.loc"
            if loc_file.exists():
                loc_file.unlink(missing_ok=True)
            return {"stopped": True, "platform": "windows"}

        wineserver = shutil.which("wineserver")
        if wineserver and self.cfg.wineprefix.exists():
            env = self.cfg.base_env()
            env["DISPLAY"] = ""
            subprocess.run([wineserver, "-k"], env=env, check=False)

        if self._ewb_proc is not None and self._ewb_proc.poll() is None:
            self._ewb_proc.terminate()
            try:
                self._ewb_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._ewb_proc.kill()
        self._ewb_proc = None

        if self._xvfb_proc is not None and self._xvfb_proc.poll() is None:
            self._xvfb_proc.terminate()
            try:
                self._xvfb_proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self._xvfb_proc.kill()
        self._xvfb_proc = None
        self._headless_display = None

        loc_file = self.cfg.ewb_dir / "ewb1.loc"
        if loc_file.exists():
            loc_file.unlink(missing_ok=True)

        return {"stopped": True, "platform": "linux-wine"}

    def open_in_ewb(
        self,
        circuit_path: str | pathlib.Path | None = None,
        *,
        mode: WindowMode = "visible",
        restart: bool = True,
        wait_ready_s: float = 8.0,
    ) -> dict[str, Any]:
        """Launch EWB 5.12 (native on Windows, Wine Virtual Desktop on Linux), optionally opening a `.ewb` file."""
        if not self.cfg.wewb_exe.exists():
            raise EWBGuiError(f"WEWB32.EXE not found at {self.cfg.wewb_exe} (set EWB_DIR)")

        cpath: pathlib.Path | None = None
        if circuit_path is not None:
            cpath = pathlib.Path(circuit_path).expanduser().resolve()
            if not cpath.exists():
                raise EWBGuiError(f"Circuit file not found: {cpath}")

        if restart and self.is_running():
            self.stop_ewb()
            time.sleep(0.3)

        self._mode = mode
        self._current_circuit = cpath

        # Native Windows 10/11 path
        if is_windows():
            from ewb_mcp import win32_gui

            cmd = [str(self.cfg.wewb_exe)]
            if cpath is not None:
                cmd.append(str(cpath))
            self._ewb_proc = subprocess.Popen(cmd, cwd=str(self.cfg.ewb_dir))
            deadline = time.monotonic() + wait_ready_s
            win = None
            while time.monotonic() < deadline:
                win = self._win32_window()
                if win is not None:
                    break
                if self._ewb_proc.poll() is not None:
                    raise EWBGuiError(f"WEWB32.EXE exited prematurely with code {self._ewb_proc.returncode}")
                time.sleep(0.2)
            if win is not None:
                w, h = self._resolution_wh()
                win32_gui.resize_window(win["hwnd"], w, h, activate=(mode == "visible"))
                time.sleep(0.6)
            return self.status()

        # Linux Wine Virtual Desktop path
        ensure_prefix(self.cfg)
        wine = shutil.which("wine")
        if not wine:
            raise EWBGuiError("`wine` not found in PATH.")

        env = self.cfg.base_env()

        if mode == "headless":
            xvfb_bin = shutil.which("Xvfb")
            if not xvfb_bin:
                raise EWBGuiError(
                    "`Xvfb` is required for headless/background EWB mode on Linux. "
                    "Install with: sudo pacman -S xorg-server-xvfb (or sudo apt install xvfb)"
                )
            disp_num = _pick_free_x_display()
            disp = f":{disp_num}"
            w, h = self._resolution_wh()
            self._xvfb_proc = subprocess.Popen(
                [xvfb_bin, disp, "-screen", "0", f"{w}x{h}x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._headless_display = disp
            env["DISPLAY"] = disp
            env.pop("WAYLAND_DISPLAY", None)
            time.sleep(0.5)

        wewb_win = linux_to_wine_path(self.cfg.wewb_exe, self.cfg)
        cmd = [
            wine,
            "explorer",
            f"/desktop={self.cfg.desktop_name},{self.cfg.resolution}",
            wewb_win,
        ]
        if cpath is not None:
            cmd.append(linux_to_wine_path(cpath, self.cfg))

        self._ewb_proc = subprocess.Popen(
            cmd,
            cwd=str(self.cfg.ewb_dir),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        deadline = time.monotonic() + wait_ready_s
        if mode == "visible":
            while time.monotonic() < deadline:
                if find_hyprland_ewb_window(self.cfg.desktop_name) is not None:
                    time.sleep(0.8)
                    break
                if self._ewb_proc.poll() is not None:
                    raise EWBGuiError(f"EWB exited prematurely with code {self._ewb_proc.returncode}")
                time.sleep(0.25)
        else:
            imp = shutil.which("import")
            probe = pathlib.Path(tempfile.gettempdir()) / f"ewb_probe_{os.getpid()}.png"
            try:
                time.sleep(1.5)
                while time.monotonic() < deadline:
                    if self._ewb_proc.poll() is not None:
                        raise EWBGuiError(f"EWB exited prematurely with code {self._ewb_proc.returncode}")
                    if imp and self._headless_display:
                        env_probe = os.environ.copy()
                        env_probe["DISPLAY"] = self._headless_display
                        subprocess.run([imp, "-window", "root", str(probe)], env=env_probe, check=False, capture_output=True)
                        if _image_is_non_black(probe):
                            time.sleep(1.0)
                            break
                    time.sleep(0.4)
            finally:
                probe.unlink(missing_ok=True)

        return self.status()

    def send_shortcut(self, mods: str, key: str) -> dict[str, Any]:
        """Send a keyboard shortcut directly to the running EWB window."""
        if is_windows():
            from ewb_mcp import win32_gui

            win = self._win32_window()
            if not win:
                raise EWBGuiError("EWB 5.12 window not found on Windows. Launch EWB first via `open_in_ewb`.")
            return win32_gui.send_shortcut(win["hwnd"], mods=mods, key=key, foreground=(self._mode == "visible"))

        if self._mode == "visible":
            hyprctl = shutil.which("hyprctl")
            if not hyprctl:
                raise EWBGuiError("`hyprctl` is required to send shortcuts in Hyprland visible mode.")
            win = find_hyprland_ewb_window(self.cfg.desktop_name)
            if not win:
                raise EWBGuiError("EWB Wine Virtual Desktop window not found in Hyprland.")
            addr = win["address"]
            spec = f"{mods},{key},address:{addr}"
            proc = subprocess.run([hyprctl, "dispatch", "sendshortcut", spec], capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                raise EWBGuiError(f"hyprctl sendshortcut failed: {proc.stderr or proc.stdout}")
            return {"sent": True, "shortcut": f"{mods}+{key}" if mods else key, "address": addr}

        if self._headless_display:
            xdotool = shutil.which("xdotool")
            if xdotool:
                combo = f"{mods.lower()}+{key}" if mods else key
                env = os.environ.copy()
                env["DISPLAY"] = self._headless_display
                subprocess.run([xdotool, "key", combo], env=env, check=True)
                return {"sent": True, "shortcut": combo, "display": self._headless_display, "backend": "xdotool"}
            if _send_xtest_shortcut(self._headless_display, mods, key):
                combo = f"{mods}+{key}" if mods else key
                return {"sent": True, "shortcut": combo, "display": self._headless_display, "backend": "xtest"}

        raise EWBGuiError(
            "Sending keys in headless Xvfb mode failed (neither `xdotool` nor `libXtst` available)."
        )

    def click_headless(self, x: int, y: int) -> dict[str, Any]:
        """Click at `(x, y)` inside the running EWB window (Win32 client click on Windows, XTest on Linux Xvfb)."""
        if is_windows():
            from ewb_mcp import win32_gui

            win = self._win32_window()
            if not win:
                raise EWBGuiError("EWB 5.12 window not found on Windows.")
            return win32_gui.click_client(win["hwnd"], x, y)
        if not self._headless_display:
            raise EWBGuiError("Headless EWB is not running.")
        if not _click_xtest(self._headless_display, x, y):
            raise EWBGuiError("`libX11` / `libXtst` unavailable for headless mouse click.")
        return {"clicked": True, "x": int(x), "y": int(y), "display": self._headless_display}

    def toggle_simulation(self) -> dict[str, Any]:
        """Toggle EWB 5.12's Activate/Stop power switch (focus-free Win32 SimSwitch/WM_COMMAND on Windows, XTest on Xvfb, Ctrl+G on Hyprland)."""
        if is_windows():
            from ewb_mcp import win32_gui

            win = self._win32_window()
            if not win:
                raise EWBGuiError("EWB 5.12 window not found on Windows. Launch EWB first via `open_in_ewb`.")
            return win32_gui.toggle_simulation_window(win["hwnd"])
        if self._mode == "headless" and self._headless_display:
            w, _h = self._resolution_wh()
            if _click_xtest(self._headless_display, w - 30, 36):
                return {"sent": True, "action": "power_switch_click", "x": w - 30, "y": 36, "display": self._headless_display, "backend": "xtest"}
        return self.send_shortcut("CTRL", "G")

    def pause_simulation(self) -> dict[str, Any]:
        """Pause or resume EWB 5.12 simulation (focus-free WM_COMMAND 525 on Windows, Pause click on Xvfb, F9 on Hyprland)."""
        if is_windows():
            from ewb_mcp import win32_gui

            win = self._win32_window()
            if not win:
                raise EWBGuiError("EWB 5.12 window not found on Windows. Launch EWB first via `open_in_ewb`.")
            return win32_gui.pause_simulation_window(win["hwnd"])
        if self._mode == "headless" and self._headless_display:
            w, _h = self._resolution_wh()
            if _click_xtest(self._headless_display, w - 32, 74):
                return {"sent": True, "action": "pause_button_click", "x": w - 32, "y": 74, "display": self._headless_display, "backend": "xtest"}
        return self.send_shortcut("", "F9")

    def _current_osc_settings(self) -> dict[str, Any] | None:
        if self._current_circuit is None or not self._current_circuit.exists():
            return None
        try:
            from ewb_mcp.codec import decode_ewb_file
            from ewb_mcp.ewb_tree import parse_ewb_tree
            from ewb_mcp.instruments import decode_all_inst_settings

            ewb = decode_ewb_file(self._current_circuit, verify_crc=False)
            tree = parse_ewb_tree(ewb.body)
            return decode_all_inst_settings(tree).get("oscilloscope")
        except Exception:
            return None

    def screenshot_ewb(
        self,
        output_path: str | pathlib.Path,
        *,
        focus_if_hidden: bool = False,
        crop: CropMode = "circuit",
        padding: int = 20,
        border: int = 1,
        instrument_hint_xy: tuple[int, int] | None = None,
        instrument_name: str | None = None,
        osc_settings: dict[str, Any] | None = None,
    ) -> pathlib.Path:
        """Capture a PNG screenshot of EWB 5.12 (crop: 'circuit', 'canvas', 'instrument', or 'full')."""
        out = pathlib.Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        resolved_osc = osc_settings if osc_settings is not None else (None if is_windows() else self._current_osc_settings())

        if is_windows():
            from ewb_mcp import win32_gui

            win = self._win32_window()
            if not win:
                raise EWBGuiError("EWB 5.12 window not found on Windows. Launch EWB first via `open_in_ewb`.")

            if crop == "instrument":
                direct = win32_gui.capture_instrument_png(
                    win["hwnd"],
                    win.get("pid"),
                    out,
                    instrument_type=instrument_name,
                    padding=padding,
                    border=border,
                )
                if direct is not None:
                    return direct
                # Fallback: capture full EWB frame and run Pillow dialog detector
                win32_gui.capture_window_png(win["hwnd"], out, client_only=False)
                return crop_ewb_screenshot(
                    out,
                    crop="instrument",
                    padding=padding,
                    border=border,
                    instrument_hint_xy=instrument_hint_xy,
                    osc_settings=resolved_osc,
                )

            if crop == "full":
                return win32_gui.capture_window_png(win["hwnd"], out, client_only=False, trim_dwm=True)

            # crop == "circuit" or "canvas": strip Win10/11 titlebar + menu bar + DWM borders via GetClientRect
            win32_gui.capture_window_png(win["hwnd"], out, client_only=True)
            return crop_ewb_screenshot(
                out,
                crop=crop,
                padding=padding,
                border=border,
                instrument_hint_xy=instrument_hint_xy,
                osc_settings=resolved_osc,
                client_area=True,
            )

        if self._mode == "headless":
            if not self._headless_display:
                raise EWBGuiError("Headless EWB is not running.")
            imp = shutil.which("import")
            if not imp:
                raise EWBGuiError("ImageMagick `import` not found. Install: sudo pacman -S imagemagick (or apt install imagemagick)")
            env = os.environ.copy()
            env["DISPLAY"] = self._headless_display
            subprocess.run([imp, "-window", "root", str(out)], env=env, check=True)
            return crop_ewb_screenshot(
                out,
                crop=crop,
                padding=padding,
                border=border,
                instrument_hint_xy=instrument_hint_xy,
                osc_settings=resolved_osc,
            )

        grim = shutil.which("grim")
        if not grim:
            raise EWBGuiError("`grim` is required for Hyprland screenshots (`sudo pacman -S grim`).")

        win = find_hyprland_ewb_window(self.cfg.desktop_name)
        if not win:
            raise EWBGuiError("EWB Wine Virtual Desktop window not found. Launch EWB first via `open_in_ewb`.")

        win_ws = (win.get("workspace") or {}).get("id")
        active_ws = _active_hyprland_workspace_id()
        if win_ws is not None and active_ws is not None and win_ws != active_ws:
            if focus_if_hidden:
                hyprctl = shutil.which("hyprctl")
                if hyprctl:
                    subprocess.run([hyprctl, "dispatch", "workspace", str(win_ws)], check=False)
                    time.sleep(0.3)
                    win = find_hyprland_ewb_window(self.cfg.desktop_name) or win
            else:
                raise EWBGuiError(
                    f"EWB window is on Hyprland workspace {win_ws}, while active workspace is {active_ws}. "
                    "Pass focus_if_hidden=True or switch to that workspace to capture it with grim."
                )

        at = win.get("at") or [0, 0]
        size = win.get("size") or [1280, 960]
        geom = f"{int(at[0])},{int(at[1])} {int(size[0])}x{int(size[1])}"
        proc = subprocess.run([grim, "-g", geom, str(out)], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise EWBGuiError(f"`grim` failed ({geom}): {proc.stderr.strip()}")
        return crop_ewb_screenshot(
            out,
            crop=crop,
            padding=padding,
            border=border,
            instrument_hint_xy=instrument_hint_xy,
            osc_settings=resolved_osc,
        )

    def run_in_ewb(
        self,
        circuit_path: str | pathlib.Path | None = None,
        *,
        mode: WindowMode = "visible",
        settle_s: float = 1.5,
        screenshot_path: str | pathlib.Path | None = None,
        crop: CropMode = "circuit",
        instrument_hint_xy: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        """Open a circuit in live EWB, start simulation, and optionally take a cropped screenshot."""
        if circuit_path is not None or not self.is_running():
            self.open_in_ewb(circuit_path, mode=mode, restart=True)

        shortcut_res = self.toggle_simulation()
        time.sleep(max(0.1, settle_s))

        result: dict[str, Any] = {
            "status": self.status(),
            "simulation_toggled": shortcut_res,
        }
        if screenshot_path is not None:
            shot = self.screenshot_ewb(
                screenshot_path,
                crop=crop,
                instrument_hint_xy=instrument_hint_xy,
            )
            result["screenshot_path"] = str(shot)
        return result
