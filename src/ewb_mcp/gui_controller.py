"""Live Wine EWB 5.12 GUI controller and window screenshot capture for Hyprland / Xvfb.

Controls EWB 5.12 running inside our isolated Wine Virtual Desktop (`EWB512`):
  - Visible mode (Hyprland): discovers window geometry via `hyprctl clients -j`,
    sends shortcuts directly via `hyprctl dispatch sendshortcut`, and captures
    exact window screenshots via `grim -g`.
  - Headless mode (Xvfb): runs EWB on a private virtual X display and captures
    screenshots via ImageMagick `import -window root`.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import pathlib
import shutil
import subprocess
import time
from typing import Any, Literal

from ewb_mcp.wine_launcher import (
    WineConfig,
    WindowMode,
    ensure_prefix,
    linux_to_wine_path,
)

CropMode = Literal["circuit", "canvas", "instrument", "full"]


def _is_titlebar_pixel(r: int, g: int, b: int) -> bool:
    """Match Win98 / Wine floating dialog titlebar fill colors (inactive gray or active blue)."""
    # Inactive Win98 titlebar: exact (128, 128, 128)
    if r == 128 and g == 128 and b == 128:
        return True
    # Active Win98/Wine blue titlebar variants (classic #000080, #0a246a, #3a6ea5, #1084d0)
    if b >= 100 and b - r >= 60 and b - g >= 30 and r <= 80:
        return True
    return False


def detect_floating_instrument_boxes(
    png_path: pathlib.Path,
) -> list[tuple[int, int, int, int]]:
    """Detect Win98 floating instrument dialog bounding boxes `(x0, y0, x1, y1)` in a full EWB screenshot."""
    magick = shutil.which("magick") or shutil.which("convert")
    if not magick:
        return []

    id_cmd = (
        [magick, "identify", "-format", "%w %h", str(png_path)]
        if magick.endswith("magick")
        else ["identify", "-format", "%w %h", str(png_path)]
    )
    proc = subprocess.run(id_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or len(proc.stdout.strip().split()) != 2:
        return []
    w, h = map(int, proc.stdout.strip().split())
    if w < 300 or h < 300:
        return []

    raw_proc = subprocess.run(
        [magick, str(png_path), "-depth", "8", "rgb:-"],
        capture_output=True,
        check=False,
    )
    if raw_proc.returncode != 0 or len(raw_proc.stdout) < w * h * 3:
        return []
    buf = raw_proc.stdout

    def px(x: int, y: int) -> tuple[int, int, int]:
        i = (y * w + x) * 3
        return buf[i], buf[i + 1], buf[i + 2]

    # Step 1: Scan for the exact top row of Win98 floating dialog titlebars:
    # A solid unbroken run of titlebar color (width 150..750px) directly below the 3px Win98 top bevel
    # (light pixels >= 210 on y-3..y-1) and NOT preceded by titlebar color at y-1.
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
                    # Confirm light Win98 top bevel directly above (y-3..y-1)
                    bevel_ok = all(
                        px(mid_x, y - d)[0] >= 200 and px(mid_x, y - d)[1] >= 200 and px(mid_x, y - d)[2] >= 200
                        for d in (1, 2, 3)
                    )
                    if not bevel_ok:
                        continue
                    # Confirm titlebar extends ~20-28px tall (measure bottom row of titlebar at mid_x,
                    # skipping small text letters by checking 3 horizontal probe points)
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

                    # Trace down to exact outer bottom border (dark 3D shadow (106,106,106)/(64,64,64))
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

    # Deduplicate nearly identical boxes
    dedup: list[tuple[int, int, int, int]] = []
    for box in boxes:
        if not any(
            abs(box[0] - o[0]) < 12 and abs(box[1] - o[1]) < 12 for o in dedup
        ):
            dedup.append(box)
    return dedup


def crop_ewb_screenshot(
    png_path: pathlib.Path,
    *,
    crop: CropMode = "circuit",
    padding: int = 20,
    border: int = 1,
    instrument_hint_xy: tuple[int, int] | None = None,
) -> pathlib.Path:
    """Strip EWB 5.12 UI chrome (menus, toolbars, scrollbars, status bar) and crop cleanly.

    Modes:
      - "full":       keep full EWB 5.12 window untouched (including UI & popup instrument windows).
      - "canvas":     strip menus, toolbars, blue title bar, scrollbars, and status bar.
      - "circuit":    strip UI chrome, auto-trim white margins around the drawn schematic (and any
                      open floating instrument windows placed inside the canvas), add padding + border.
      - "instrument": detect and tightly crop ONLY a floating Win98 instrument dialog (e.g.
                      Oscilloscope, Bode Plotter, Multimeter, Function Generator).
    """
    if crop == "full":
        return png_path

    magick = shutil.which("magick") or shutil.which("convert")
    if not magick:
        return png_path

    # Query pixel dimensions W H
    id_cmd = [magick, "identify", "-format", "%w %h", str(png_path)] if magick.endswith("magick") else ["identify", "-format", "%w %h", str(png_path)]
    proc = subprocess.run(id_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or len(proc.stdout.strip().split()) != 2:
        return png_path
    w, h = map(int, proc.stdout.strip().split())
    if w < 300 or h < 300:
        return png_path

    if crop == "instrument":
        boxes = detect_floating_instrument_boxes(png_path)
        if not boxes:
            # Fallback to canvas crop if no floating dialog was detected
            return crop_ewb_screenshot(png_path, crop="canvas", padding=padding, border=border)
        if instrument_hint_xy is not None:
            hx, hy = instrument_hint_xy
            target_screen_y_bot = (h - 23) - hy
            chosen = min(
                boxes,
                key=lambda b: abs(b[0] - hx) + abs(b[3] - target_screen_y_bot),
            )
        else:
            # Pick the largest detected floating dialog
            chosen = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        x0, y0, x1, y1 = chosen
        bw = max(50, x1 - x0 + 1)
        bh = max(50, y1 - y0 + 1)
        tmp_inst = png_path.with_suffix(".inst.png")
        try:
            cmd = [
                magick,
                str(png_path),
                "-crop",
                f"{bw}x{bh}+{x0}+{y0}",
                "+repage",
            ]
            if padding > 0:
                cmd.extend(["-bordercolor", "white", "-border", f"{int(padding)}x{int(padding)}"])
            if border > 0:
                cmd.extend(["-bordercolor", "#111111", "-border", f"{int(border)}x{int(border)}"])
            cmd.append(str(tmp_inst))
            subprocess.run(cmd, check=True, capture_output=True)
            tmp_inst.replace(png_path)
        finally:
            tmp_inst.unlink(missing_ok=True)
        return png_path

    # EWB 5.12 Win98 Virtual Desktop layout chrome margins (verified on 1280x960):
    #   top ~118px (menu + 2 toolbars + blue MDI circuit title bar)
    #   bottom ~84px (horizontal scrollbar + status bar + Wine taskbar)
    #   right ~84px (vertical scrollbar + dark gray MDI right border)
    #   left ~8px
    left_m = 8
    top_m = 118
    right_m = 84
    bot_m = 84
    # If a floating instrument dialog extends closer to the bottom/right edge, preserve it
    boxes = detect_floating_instrument_boxes(png_path)
    if boxes:
        max_y1 = max(b[3] for b in boxes)
        max_x1 = max(b[2] for b in boxes)
        if max_y1 > h - bot_m:
            bot_m = max(22, h - max_y1 - 2)
        if max_x1 > w - right_m:
            right_m = max(20, w - max_x1 - 2)
    cw = max(100, w - left_m - right_m)
    ch = max(100, h - top_m - bot_m)

    tmp_canvas = png_path.with_suffix(".canvas.png")
    try:
        subprocess.run(
            [magick, str(png_path), "-crop", f"{cw}x{ch}+{left_m}+{top_m}", "+repage", str(tmp_canvas)],
            check=True,
            capture_output=True,
        )
        if crop == "canvas":
            tmp_canvas.replace(png_path)
            return png_path

        # crop == "circuit": tight-trim white margins around drawn circuit, then pad & frame
        cmd = [
            magick,
            str(tmp_canvas),
            "-fuzz",
            "5%",
            "-trim",
            "+repage",
        ]
        if padding > 0:
            cmd.extend(["-bordercolor", "white", "-border", f"{int(padding)}x{int(padding)}"])
        if border > 0:
            cmd.extend(["-bordercolor", "#111111", "-border", f"{int(border)}x{int(border)}"])
        cmd.append(str(png_path))
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            # Blank white canvas fallback: keep clean canvas
            tmp_canvas.replace(png_path)
    finally:
        tmp_canvas.unlink(missing_ok=True)

    return png_path


def _click_xtest(display_name: str, x: int, y: int) -> bool:
    """Click at `(x, y)` on an Xvfb display via `libX11` + `libXtst` (no external tools required)."""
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
    """Send an X11 keyboard shortcut to an Xvfb display via `libX11` + `libXtst` (zero external deps)."""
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
        # XStringToKeysym expects lowercase single letters (e.g. 'g' not 'G' when paired with Ctrl)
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
    """Return True once the Xvfb capture has actual painted EWB UI pixels (not solid black)."""
    magick = shutil.which("magick") or shutil.which("convert")
    if not magick or not png_path.exists():
        return True
    cmd = (
        [magick, "identify", "-format", "%[fx:mean]", str(png_path)]
        if magick.endswith("magick")
        else ["identify", "-format", "%[fx:mean]", str(png_path)]
    )
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    try:
        return float(proc.stdout.strip()) > 0.05
    except ValueError:
        return True


class EWBGuiError(RuntimeError):
    """Raised when live EWB GUI control or screenshot capture fails."""


def find_hyprland_ewb_window(desktop_name: str = "EWB512") -> dict[str, Any] | None:
    """Locate the EWB Wine Virtual Desktop window via `hyprctl clients -j`."""
    hyprctl = shutil.which("hyprctl")
    if not hyprctl:
        return None
    proc = subprocess.run(
        [hyprctl, "clients", "-j"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        clients = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None

    target_lower = desktop_name.lower()
    # Prefer exact Virtual Desktop title match first
    for c in clients:
        title = str(c.get("title", "")).lower()
        cls = str(c.get("class", "")).lower()
        if target_lower in title and ("wine" in title or "explorer" in cls):
            return c
    # Fallback: WEWB32 window directly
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
    proc = subprocess.run(
        [hyprctl, "activeworkspace", "-j"],
        capture_output=True,
        text=True,
        check=False,
    )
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
    """Manages lifecycle, shortcuts, and screenshots of live EWB 5.12 under Wine."""

    def __init__(self, cfg: WineConfig | None = None) -> None:
        self.cfg = cfg or WineConfig.from_env()
        self._ewb_proc: subprocess.Popen[bytes] | None = None
        self._xvfb_proc: subprocess.Popen[bytes] | None = None
        self._headless_display: str | None = None
        self._mode: WindowMode = "visible"
        self._current_circuit: pathlib.Path | None = None

    def is_running(self) -> bool:
        if self._ewb_proc is not None and self._ewb_proc.poll() is None:
            return True
        if self._mode == "visible" and find_hyprland_ewb_window(self.cfg.desktop_name) is not None:
            return True
        return False

    def status(self) -> dict[str, Any]:
        win = find_hyprland_ewb_window(self.cfg.desktop_name) if self._mode == "visible" else None
        return {
            "running": self.is_running(),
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
        """Stop EWB inside our isolated Wine prefix (never touches ~/.wine)."""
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

        # Clean up EWB single-instance lock file if left behind
        loc_file = self.cfg.ewb_dir / "ewb1.loc"
        if loc_file.exists():
            loc_file.unlink(missing_ok=True)

        return {"stopped": True}

    def open_in_ewb(
        self,
        circuit_path: str | pathlib.Path | None = None,
        *,
        mode: WindowMode = "visible",
        restart: bool = True,
        wait_ready_s: float = 8.0,
    ) -> dict[str, Any]:
        """Launch EWB 5.12 in Wine Virtual Desktop, optionally opening a `.ewb` file."""
        if not self.cfg.wewb_exe.exists():
            raise EWBGuiError(f"WEWB32.EXE not found at {self.cfg.wewb_exe}")

        cpath: pathlib.Path | None = None
        if circuit_path is not None:
            cpath = pathlib.Path(circuit_path).expanduser().resolve()
            if not cpath.exists():
                raise EWBGuiError(f"Circuit file not found: {cpath}")

        if restart and self.is_running():
            self.stop_ewb()
            time.sleep(0.3)

        ensure_prefix(self.cfg)
        wine = shutil.which("wine")
        if not wine:
            raise EWBGuiError("`wine` not found in PATH.")

        env = self.cfg.base_env()
        self._mode = mode
        self._current_circuit = cpath

        if mode == "headless":
            xvfb_bin = shutil.which("Xvfb")
            if not xvfb_bin:
                raise EWBGuiError(
                    "`Xvfb` is required for headless/background EWB mode. "
                    "Install with: sudo pacman -S xorg-server-xvfb"
                )
            disp_num = _pick_free_x_display()
            disp = f":{disp_num}"
            w, h = self.cfg.resolution.lower().split("x", 1)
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

        # Wait for window readiness
        deadline = time.monotonic() + wait_ready_s
        if mode == "visible":
            while time.monotonic() < deadline:
                if find_hyprland_ewb_window(self.cfg.desktop_name) is not None:
                    # Give EWB a short beat to finish drawing the loaded circuit
                    time.sleep(0.8)
                    break
                if self._ewb_proc.poll() is not None:
                    raise EWBGuiError(f"EWB exited prematurely with code {self._ewb_proc.returncode}")
                time.sleep(0.25)
        else:
            # Poll Xvfb until Wine Virtual Desktop actually paints EWB (avoids black frames on cold start)
            imp = shutil.which("import")
            probe = pathlib.Path(f"/tmp/ewb_probe_{os.getpid()}.png")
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
        """Send a keyboard shortcut directly to the running EWB window.

        Examples:
          - send_shortcut("CTRL", "G")  -> toggle EWB simulation power switch
          - send_shortcut("", "F9")     -> pause/resume simulation
          - send_shortcut("", "space")  -> toggle Space-bound switches
        """
        if self._mode == "visible":
            hyprctl = shutil.which("hyprctl")
            if not hyprctl:
                raise EWBGuiError("`hyprctl` is required to send shortcuts in Hyprland visible mode.")
            win = find_hyprland_ewb_window(self.cfg.desktop_name)
            if not win:
                raise EWBGuiError("EWB Wine Virtual Desktop window not found in Hyprland.")
            addr = win["address"]
            spec = f"{mods},{key},address:{addr}"
            proc = subprocess.run(
                [hyprctl, "dispatch", "sendshortcut", spec],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise EWBGuiError(f"hyprctl sendshortcut failed: {proc.stderr or proc.stdout}")
            return {"sent": True, "shortcut": f"{mods}+{key}" if mods else key, "address": addr}

        # Headless Xvfb: try xdotool first, then built-in libX11 + libXtst XTestFakeKeyEvent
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

    def _resolution_wh(self) -> tuple[int, int]:
        try:
            w_s, h_s = self.cfg.resolution.lower().split("x", 1)
            return int(w_s), int(h_s)
        except ValueError:
            return 1280, 960

    def click_headless(self, x: int, y: int) -> dict[str, Any]:
        """Click at `(x, y)` inside the headless Xvfb EWB desktop."""
        if not self._headless_display:
            raise EWBGuiError("Headless EWB is not running.")
        if not _click_xtest(self._headless_display, x, y):
            raise EWBGuiError("`libX11` / `libXtst` unavailable for headless mouse click.")
        return {"clicked": True, "x": int(x), "y": int(y), "display": self._headless_display}

    def toggle_simulation(self) -> dict[str, Any]:
        """Toggle EWB 5.12's Activate/Stop power switch (toolbar click in headless Xvfb, Ctrl+G on Hyprland)."""
        if self._mode == "headless" and self._headless_display:
            w, _h = self._resolution_wh()
            # EWB 5.12 top-right Power Switch [0|1] sits at (w - 30, 36); clicking focuses Wine & flips it reliably
            if _click_xtest(self._headless_display, w - 30, 36):
                return {"sent": True, "action": "power_switch_click", "x": w - 30, "y": 36, "display": self._headless_display, "backend": "xtest"}
        return self.send_shortcut("CTRL", "G")

    def pause_simulation(self) -> dict[str, Any]:
        """Pause or resume EWB 5.12 simulation (Pause button in headless Xvfb, F9 on Hyprland)."""
        if self._mode == "headless" and self._headless_display:
            w, _h = self._resolution_wh()
            if _click_xtest(self._headless_display, w - 32, 74):
                return {"sent": True, "action": "pause_button_click", "x": w - 32, "y": 74, "display": self._headless_display, "backend": "xtest"}
        return self.send_shortcut("", "F9")

    def screenshot_ewb(
        self,
        output_path: str | pathlib.Path,
        *,
        focus_if_hidden: bool = False,
        crop: CropMode = "circuit",
        padding: int = 20,
        border: int = 1,
        instrument_hint_xy: tuple[int, int] | None = None,
    ) -> pathlib.Path:
        """Capture a PNG screenshot of EWB 5.12 (crop: 'circuit', 'canvas', 'instrument', or 'full')."""
        out = pathlib.Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)

        if self._mode == "headless":
            if not self._headless_display:
                raise EWBGuiError("Headless EWB is not running.")
            imp = shutil.which("import")
            if not imp:
                raise EWBGuiError("ImageMagick `import` not found. Install: sudo pacman -S imagemagick")
            env = os.environ.copy()
            env["DISPLAY"] = self._headless_display
            subprocess.run([imp, "-window", "root", str(out)], env=env, check=True)
            return crop_ewb_screenshot(
                out,
                crop=crop,
                padding=padding,
                border=border,
                instrument_hint_xy=instrument_hint_xy,
            )

        # Visible Hyprland mode using `grim -g`
        grim = shutil.which("grim")
        if not grim:
            raise EWBGuiError("`grim` is required for Hyprland screenshots (`sudo pacman -S grim`).")

        win = find_hyprland_ewb_window(self.cfg.desktop_name)
        if not win:
            raise EWBGuiError(
                "EWB Wine Virtual Desktop window not found. Launch EWB first via `open_in_ewb`."
            )

        win_ws = (win.get("workspace") or {}).get("id")
        active_ws = _active_hyprland_workspace_id()
        if win_ws is not None and active_ws is not None and win_ws != active_ws:
            if focus_if_hidden:
                hyprctl = shutil.which("hyprctl")
                if hyprctl:
                    subprocess.run(
                        [hyprctl, "dispatch", "workspace", str(win_ws)],
                        check=False,
                    )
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
        """Open a circuit in live EWB, start simulation (Ctrl+G), and optionally take a screenshot."""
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
