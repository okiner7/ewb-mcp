"""Live Wine EWB 5.12 GUI controller and window screenshot capture for Hyprland / Xvfb.

Controls EWB 5.12 running inside our isolated Wine Virtual Desktop (`EWB512`):
  - Visible mode (Hyprland): discovers window geometry via `hyprctl clients -j`,
    sends shortcuts directly via `hyprctl dispatch sendshortcut`, and captures
    exact window screenshots via `grim -g`.
  - Headless mode (Xvfb): runs EWB on a private virtual X display and captures
    screenshots via ImageMagick `import -window root`.
"""

from __future__ import annotations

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

CropMode = Literal["circuit", "canvas", "full"]


def crop_ewb_screenshot(
    png_path: pathlib.Path,
    *,
    crop: CropMode = "circuit",
    padding: int = 20,
    border: int = 1,
) -> pathlib.Path:
    """Strip EWB 5.12 UI chrome (menus, toolbars, scrollbars, status bar) and optionally tight-crop the circuit.

    Modes:
      - "full":    keep full EWB 5.12 window untouched (including UI & popup instrument windows).
      - "canvas":  strip menus, toolbars, blue title bar, scrollbars, and status bar.
      - "circuit": strip UI chrome, auto-trim white margins around the drawn schematic,
                   add clean white padding and optional 1px dark frame.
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

    # EWB 5.12 Win98 Virtual Desktop layout chrome margins (verified on 1280x960):
    #   top ~118px (menu + 2 toolbars + blue MDI circuit title bar)
    #   bottom ~84px (horizontal scrollbar + status bar + Wine taskbar)
    #   right ~84px (vertical scrollbar + dark gray MDI right border)
    #   left ~8px
    left_m = 8
    top_m = 118
    right_m = 84
    bot_m = 84
    cw = max(100, w - left_m - right_m)
    ch = max(100, h - top_m - bot_m)
    if w < 300 or h < 300:
        return png_path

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
            time.sleep(min(2.5, wait_ready_s))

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

        # Headless Xvfb fallback via xdotool if installed
        xdotool = shutil.which("xdotool")
        if xdotool and self._headless_display:
            combo = f"{mods.lower()}+{key}" if mods else key
            env = os.environ.copy()
            env["DISPLAY"] = self._headless_display
            subprocess.run([xdotool, "key", combo], env=env, check=True)
            return {"sent": True, "shortcut": combo, "display": self._headless_display}

        raise EWBGuiError(
            "Sending keys in headless Xvfb mode requires `xdotool` (`sudo pacman -S xdotool`)."
        )

    def toggle_simulation(self) -> dict[str, Any]:
        """Toggle EWB 5.12's Activate/Stop power switch (Ctrl+G)."""
        return self.send_shortcut("CTRL", "G")

    def pause_simulation(self) -> dict[str, Any]:
        """Pause or resume EWB 5.12 simulation (F9)."""
        return self.send_shortcut("", "F9")

    def screenshot_ewb(
        self,
        output_path: str | pathlib.Path,
        *,
        focus_if_hidden: bool = False,
        crop: CropMode = "circuit",
        padding: int = 20,
        border: int = 1,
    ) -> pathlib.Path:
        """Capture a PNG screenshot of EWB 5.12 (cropped to clean circuit by default)."""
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
            return crop_ewb_screenshot(out, crop=crop, padding=padding, border=border)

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
        return crop_ewb_screenshot(out, crop=crop, padding=padding, border=border)

    def run_in_ewb(
        self,
        circuit_path: str | pathlib.Path | None = None,
        *,
        mode: WindowMode = "visible",
        settle_s: float = 1.5,
        screenshot_path: str | pathlib.Path | None = None,
        crop: CropMode = "circuit",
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
            shot = self.screenshot_ewb(screenshot_path, crop=crop)
            result["screenshot_path"] = str(shot)
        return result
