"""Dedicated Wine Virtual Desktop prefix manager and launcher for EWB 5.12 on Linux/Hyprland.

Why Virtual Desktop?
Electronics Workbench 5.12 (1998 Win32 MDI app) spawns floating toolbars, parts bins,
and virtual instrument windows (oscilloscope, multimeter, function generator, Bode plotter).
On tiling Wayland compositors like Hyprland, Wine exposes each child/tool window separately,
causing panels to scatter, tile, and lose focus. Running WEWB32.EXE inside an isolated Wine
Virtual Desktop (`wine explorer /desktop=EWB512,<WxH>`) keeps the entire EWB workspace
inside a single clean window while fixing Win98 compatibility, EWBFNT.FON, and DLL overrides.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from typing import Literal

def is_windows() -> bool:
    """Return True when running natively on Windows."""
    return sys.platform.startswith("win")


def find_default_ewb_dir() -> pathlib.Path:
    """Auto-detect Electronics Workbench 5.12 installation directory across Windows & Linux."""
    env_dir = os.environ.get("EWB_DIR")
    if env_dir:
        return pathlib.Path(env_dir).expanduser()

    home = pathlib.Path.home()
    if is_windows():
        candidates = [
            pathlib.Path("C:/EWB512"),
            pathlib.Path("C:/Program Files (x86)/EWB512"),
            pathlib.Path("C:/Program Files/EWB512"),
            home / "EWB512",
            home / "Projects" / "EWB512",
            home / "Desktop" / "EWB512",
        ]
    else:
        candidates = [
            home / "Projects" / "EWB512",
            home / "EWB512",
            pathlib.Path("/opt/EWB512"),
        ]
    for cand in candidates:
        if (cand / "WEWB32.EXE").exists() or (cand / "wewb32.exe").exists():
            return cand
    return candidates[0]


def find_ngspice() -> str | None:
    """Locate `ngspice` / `ngspice_con.exe` on PATH, `NGSPICE_BIN`, or standard Windows install paths."""
    env_bin = os.environ.get("NGSPICE_BIN")
    if env_bin and pathlib.Path(env_bin).expanduser().exists():
        return str(pathlib.Path(env_bin).expanduser())
    for name in ("ngspice_con", "ngspice"):
        found = shutil.which(name)
        if found:
            return found
    if is_windows():
        for cand in (
            pathlib.Path("C:/Program Files/ngspice/bin/ngspice_con.exe"),
            pathlib.Path("C:/Program Files/ngspice/bin/ngspice.exe"),
            pathlib.Path("C:/Spice64/bin/ngspice_con.exe"),
            pathlib.Path("C:/Spice64/bin/ngspice.exe"),
            pathlib.Path("C:/ngspice/bin/ngspice_con.exe"),
            pathlib.Path("C:/ngspice/bin/ngspice.exe"),
        ):
            if cand.exists():
                return str(cand)
    return None


DEFAULT_EWB_DIR = find_default_ewb_dir()
DEFAULT_PREFIX_DIR = pathlib.Path.home() / ".local" / "share" / "ewb-mcp" / "wineprefix"
DEFAULT_DESKTOP_NAME = "EWB512"
DEFAULT_RESOLUTION = "1280x960"
MARKER_FILE = ".ewb_mcp_prefix_v1"

WindowMode = Literal["visible", "headless"]


@dataclasses.dataclass
class WineConfig:
    ewb_dir: pathlib.Path = dataclasses.field(default_factory=find_default_ewb_dir)
    wineprefix: pathlib.Path = DEFAULT_PREFIX_DIR
    desktop_name: str = DEFAULT_DESKTOP_NAME
    resolution: str = DEFAULT_RESOLUTION
    win_version: str = "win98"

    @classmethod
    def from_env(cls) -> WineConfig:
        ewb_dir = find_default_ewb_dir()
        prefix = pathlib.Path(
            os.environ.get("EWB_WINEPREFIX", str(DEFAULT_PREFIX_DIR))
        ).expanduser()
        resolution = os.environ.get("EWB_RESOLUTION", DEFAULT_RESOLUTION)
        return cls(ewb_dir=ewb_dir, wineprefix=prefix, resolution=resolution)

    @property
    def wewb_exe(self) -> pathlib.Path:
        return self.ewb_dir / "WEWB32.EXE"

    @property
    def font_file(self) -> pathlib.Path:
        return self.ewb_dir / "EWBFNT.FON"

    @property
    def marker_path(self) -> pathlib.Path:
        return self.wineprefix / MARKER_FILE

    def base_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["WINEPREFIX"] = str(self.wineprefix)
        # Suppress noisy fixme logs by default unless user explicitly set WINEDEBUG.
        env.setdefault("WINEDEBUG", "-all")
        # Use bundled 1997 MFC42/MSVCRT shipped next to WEWB32.EXE when available.
        env["WINEDLLOVERRIDES"] = "mfc42,msvcrt=n,b;winemenubuilder.exe=d"
        # Ensure Wine runs under XWayland/X11 when DISPLAY is set (virtual desktop is
        # rock-solid under X11/XWayland and works identically under xvfb-run).
        if env.get("DISPLAY"):
            env.pop("WAYLAND_DISPLAY", None)
        return env


def _build_prefix_reg(cfg: WineConfig) -> str:
    """Build a .reg file applying Win98 compat, Virtual Desktop, and EWBFNT.FON."""
    return (
        "Windows Registry Editor Version 5.00\r\n"
        "\r\n"
        "[HKEY_CURRENT_USER\\Software\\Wine]\r\n"
        f'"Version"="{cfg.win_version}"\r\n'
        "\r\n"
        "[HKEY_CURRENT_USER\\Software\\Wine\\AppDefaults\\WEWB32.EXE]\r\n"
        f'"Version"="{cfg.win_version}"\r\n'
        "\r\n"
        "[HKEY_CURRENT_USER\\Software\\Wine\\Explorer]\r\n"
        f'"Desktop"="{cfg.desktop_name}"\r\n'
        "\r\n"
        "[HKEY_CURRENT_USER\\Software\\Wine\\Explorer\\Desktops]\r\n"
        f'"{cfg.desktop_name}"="{cfg.resolution}"\r\n'
        "\r\n"
        "[HKEY_CURRENT_USER\\Software\\Wine\\X11 Driver]\r\n"
        '"Managed"="Y"\r\n'
        '"Decorated"="Y"\r\n'
        '"GrabPointer"="N"\r\n'
        "\r\n"
        "[HKEY_LOCAL_MACHINE\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts]\r\n"
        '"Electronics Workbench Font"="EWBFNT.FON"\r\n'
    )


def ensure_prefix(cfg: WineConfig, force: bool = False) -> pathlib.Path:
    """Initialize and configure the dedicated Wine prefix for EWB 5.12."""
    wine = shutil.which("wine")
    if not wine:
        raise RuntimeError("`wine` binary not found in PATH. Install with: sudo pacman -S wine")

    if cfg.marker_path.exists() and not force:
        return cfg.wineprefix

    cfg.wineprefix.mkdir(parents=True, exist_ok=True)
    env = cfg.base_env()
    # Prevent wineboot from popping up GUI prompts during headless setup.
    env["DISPLAY"] = ""

    subprocess.run([wine, "wineboot", "--init"], env=env, check=True)

    # Install EWB's custom bitmap schematic font into the prefix.
    fonts_dir = cfg.wineprefix / "drive_c" / "windows" / "Fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    if cfg.font_file.exists():
        shutil.copy2(cfg.font_file, fonts_dir / "EWBFNT.FON")

    reg_content = _build_prefix_reg(cfg)
    with tempfile.NamedTemporaryFile("w", suffix=".reg", delete=False, encoding="ascii") as tf:
        tf.write(reg_content)
        reg_path = pathlib.Path(tf.name)
    try:
        subprocess.run([wine, "regedit", str(reg_path)], env=env, check=True)
    finally:
        reg_path.unlink(missing_ok=True)

    # Flush wineserver so registry writes hit disk cleanly before returning.
    wineserver = shutil.which("wineserver")
    if wineserver:
        subprocess.run([wineserver, "-w"], env=env, check=False)

    cfg.marker_path.write_text(
        f"ewb_dir={cfg.ewb_dir}\nresolution={cfg.resolution}\nwin_version={cfg.win_version}\n",
        encoding="utf-8",
    )
    return cfg.wineprefix


WINDOWS_FONTS_REG_PATH = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"
WINDOWS_APPCOMPAT_REG_PATH = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
WINDOWS_APPCOMPAT_FLAGS = "~ HIGHDPIAWARE"


def setup_windows(cfg: WineConfig, force: bool = False) -> dict[str, object]:
    """Configure EWB 5.12 on Windows 10/11 without administrator privileges.

    1. Installs `EWBFNT.FON` into `%LOCALAPPDATA%\\Microsoft\\Windows\\Fonts` and registers it in
       `HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts`.
    2. Sets `~ HIGHDPIAWARE` in `HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\AppCompatFlags\\Layers`
       for `WEWB32.EXE` so schematics and instruments render sharply on 125%/150%/200% displays.
    """
    import winreg  # type: ignore[import-not-found]

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        user_fonts_dir = pathlib.Path(local_app_data) / "Microsoft" / "Windows" / "Fonts"
    else:
        user_fonts_dir = pathlib.Path.home() / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts"

    font_installed = False
    dest_font: pathlib.Path | None = None
    if cfg.font_file.exists():
        user_fonts_dir.mkdir(parents=True, exist_ok=True)
        dest_font = user_fonts_dir / "EWBFNT.FON"
        if force or not dest_font.exists():
            shutil.copy2(cfg.font_file, dest_font)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WINDOWS_FONTS_REG_PATH) as key:
            winreg.SetValueEx(key, "Electronics Workbench Font", 0, winreg.REG_SZ, str(dest_font))
        try:
            import ctypes

            if hasattr(ctypes, "windll"):
                ctypes.windll.gdi32.AddFontResourceW(str(dest_font))
        except Exception:
            pass
        font_installed = True

    wewb_resolved = str(cfg.wewb_exe.expanduser().resolve())
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WINDOWS_APPCOMPAT_REG_PATH) as key:
        winreg.SetValueEx(key, wewb_resolved, 0, winreg.REG_SZ, WINDOWS_APPCOMPAT_FLAGS)

    return {
        "platform": "windows",
        "font_installed": font_installed,
        "font_path": str(dest_font) if dest_font else None,
        "appcompat_key": f"HKCU\\{WINDOWS_APPCOMPAT_REG_PATH}",
        "appcompat_value": WINDOWS_APPCOMPAT_FLAGS,
        "wewb_exe": wewb_resolved,
    }


def build_mcp_config(cfg: WineConfig, *, server_name: str = "ewb-mcp") -> dict[str, object]:
    """Generate a ready-to-paste `mcpServers` JSON snippet for Antigravity, Claude Desktop, or Cursor."""
    # Do NOT `.resolve()` sys.executable: inside a venv it symlinks to /usr/bin/python3,
    # whereas `.venv/bin/ewb-mcp` (or `.venv/Scripts/ewb-mcp.exe`) sits next to the venv symlink.
    exe_path = pathlib.Path(sys.executable)
    exe_dir = exe_path.parent
    candidate_names = ("ewb-mcp.exe", "ewb-mcp") if is_windows() else ("ewb-mcp",)

    command: str | None = None
    args: list[str] = []
    for name in candidate_names:
        cand = exe_dir / name
        if cand.exists():
            command = str(cand)
            break
    if command is None:
        found = shutil.which("ewb-mcp")
        if found:
            command = found
    if command is None:
        command = str(exe_path)
        args = ["-m", "ewb_mcp.server"]

    env: dict[str, str] = {
        "EWB_DIR": str(cfg.ewb_dir.expanduser().resolve()),
    }
    if not is_windows():
        env["EWB_WINEPREFIX"] = str(cfg.wineprefix.expanduser().resolve())
    ngspice = find_ngspice()
    if ngspice and shutil.which("ngspice") is None and shutil.which("ngspice_con") is None:
        env["NGSPICE_BIN"] = ngspice

    return {
        "mcpServers": {
            server_name: {
                "command": command,
                "args": args,
                "env": env,
            }
        }
    }


def linux_to_wine_path(path: pathlib.Path, cfg: WineConfig) -> str:
    """Convert an absolute Linux path to a Windows path inside the Wine prefix."""
    resolved = path.expanduser().resolve()
    winepath = shutil.which("winepath")
    if winepath and cfg.wineprefix.exists():
        env = cfg.base_env()
        env["DISPLAY"] = ""
        res = subprocess.run(
            [winepath, "-w", str(resolved)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    # Deterministic fallback: Wine always maps root '/' to Z:\
    return "Z:" + str(resolved).replace("/", "\\")


def build_launch_command(
    cfg: WineConfig,
    circuit_path: pathlib.Path | None = None,
    mode: WindowMode = "visible",
) -> list[str]:
    """Build the command vector to launch EWB 5.12 (native WEWB32.EXE on Windows, Wine Virtual Desktop on Linux)."""
    if is_windows():
        cmd = [str(cfg.wewb_exe)]
        if circuit_path is not None:
            cmd.append(str(circuit_path.expanduser().resolve()))
        return cmd

    wine = shutil.which("wine") or "wine"
    wewb_win = linux_to_wine_path(cfg.wewb_exe, cfg)
    cmd = [
        wine,
        "explorer",
        f"/desktop={cfg.desktop_name},{cfg.resolution}",
        wewb_win,
    ]
    if circuit_path is not None:
        cmd.append(linux_to_wine_path(circuit_path, cfg))

    if mode == "headless":
        xvfb = shutil.which("xvfb-run")
        if not xvfb:
            raise RuntimeError(
                "`xvfb-run` is required for headless/background EWB mode. "
                "Install it with: sudo pacman -S xorg-server-xvfb"
            )
        w, h = cfg.resolution.lower().split("x", 1)
        cmd = [xvfb, "-a", "-s", f"-screen 0 {w}x{h}x24", *cmd]

    return cmd


def launch_ewb(
    cfg: WineConfig,
    circuit_path: pathlib.Path | None = None,
    mode: WindowMode = "visible",
    wait: bool = False,
) -> subprocess.Popen[bytes]:
    """Launch EWB 5.12 (natively on Windows, or inside the dedicated Wine Virtual Desktop on Linux)."""
    if not cfg.wewb_exe.exists():
        raise FileNotFoundError(f"WEWB32.EXE not found at {cfg.wewb_exe}")
    if circuit_path is not None and not circuit_path.exists():
        raise FileNotFoundError(f"Circuit file not found: {circuit_path}")

    if is_windows():
        cmd = build_launch_command(cfg, circuit_path=circuit_path, mode=mode)
        proc = subprocess.Popen(cmd, cwd=str(cfg.ewb_dir))
    else:
        ensure_prefix(cfg)
        cmd = build_launch_command(cfg, circuit_path=circuit_path, mode=mode)
        env = cfg.base_env()
        proc = subprocess.Popen(cmd, cwd=str(cfg.ewb_dir), env=env)
    if wait:
        proc.wait()
    return proc


def run_doctor(cfg: WineConfig) -> dict[str, object]:
    """Inspect system environment and return OS-aware diagnostic status report."""
    checks: list[tuple[str, bool, str]] = []

    try:
        import PIL  # type: ignore[import-untyped]
        pil_ok = True
        pil_detail = f"Pillow {getattr(PIL, '__version__', 'installed')}"
    except ImportError:
        pil_ok = False
        pil_detail = "MISSING -> pip install pillow"

    wewb_ok = cfg.wewb_exe.exists()
    models_ok = (cfg.ewb_dir / "MODELS").is_dir()
    ngspice = find_ngspice()

    if is_windows():
        checks.append(
            ("EWB512 WEWB32.EXE", wewb_ok, str(cfg.wewb_exe) if wewb_ok else f"MISSING at {cfg.wewb_exe} (set EWB_DIR)")
        )
        checks.append(
            ("EWB512 MODELS/", models_ok, str(cfg.ewb_dir / "MODELS") if models_ok else "MISSING MODELS/ folder")
        )
        checks.append(("Pillow (screenshots & cropping)", pil_ok, pil_detail))
        try:
            import ctypes
            has_win32 = hasattr(ctypes, "windll")
        except Exception:
            has_win32 = False
        checks.append(
            ("Win32 GUI API (user32/gdi32)", has_win32, "Native Windows GUI control ready" if has_win32 else "Unavailable")
        )
        local_app_data = os.environ.get("LOCALAPPDATA")
        user_font = (
            pathlib.Path(local_app_data) / "Microsoft" / "Windows" / "Fonts" / "EWBFNT.FON"
            if local_app_data
            else pathlib.Path.home() / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts" / "EWBFNT.FON"
        )
        sys_font = pathlib.Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "EWBFNT.FON"
        font_installed = user_font.exists() or sys_font.exists()
        checks.append(
            (
                "EWBFNT.FON installed",
                font_installed,
                str(user_font if user_font.exists() else sys_font)
                if font_installed
                else "Not installed yet -> run `ewb-launch setup` (no admin required)",
            )
        )
        checks.append(
            (
                "ngspice (optional, nonlinear/transient)",
                bool(ngspice),
                ngspice or "Not installed -> download ngspice for Windows and add bin/ to PATH (or set NGSPICE_BIN)",
            )
        )
        return {
            "platform": sys.platform,
            "ewb_dir": str(cfg.ewb_dir),
            "wineprefix": None,
            "resolution": cfg.resolution,
            "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
        }

    wine = shutil.which("wine")
    checks.append(("wine", bool(wine), wine or "MISSING -> sudo pacman -S wine (or apt install wine)"))

    checks.append(
        ("EWB512 WEWB32.EXE", wewb_ok, str(cfg.wewb_exe) if wewb_ok else f"MISSING at {cfg.wewb_exe} (set EWB_DIR)")
    )

    font_ok = cfg.font_file.exists()
    checks.append(
        ("EWBFNT.FON", font_ok, str(cfg.font_file) if font_ok else f"MISSING at {cfg.font_file}")
    )

    prefix_ok = cfg.marker_path.exists()
    checks.append(
        (
            "Dedicated Wine prefix",
            prefix_ok,
            str(cfg.wineprefix) if prefix_ok else "Not initialized yet -> run `ewb-launch setup`",
        )
    )

    checks.append(("Pillow (screenshots & cropping)", pil_ok, pil_detail))

    checks.append(
        (
            "ngspice (optional, nonlinear/transient)",
            bool(ngspice),
            ngspice or "Not installed -> sudo pacman -S ngspice (or apt install ngspice)",
        )
    )

    xvfb = shutil.which("xvfb-run")
    checks.append(
        (
            "xvfb-run (optional, headless mode)",
            bool(xvfb),
            xvfb or "Not installed -> sudo pacman -S xorg-server-xvfb (or apt install xvfb)",
        )
    )

    hyprctl = shutil.which("hyprctl")
    grim = shutil.which("grim")
    checks.append(("hyprctl", bool(hyprctl), hyprctl or "Not detected (non-Hyprland session)"))
    checks.append(("grim", bool(grim), grim or "Not installed -> sudo pacman -S grim"))

    return {
        "platform": sys.platform,
        "ewb_dir": str(cfg.ewb_dir),
        "wineprefix": str(cfg.wineprefix),
        "resolution": cfg.resolution,
        "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
    }


def main(argv: list[str] | None = None) -> int:
    cfg = WineConfig.from_env()
    parser = argparse.ArgumentParser(
        prog="ewb-launch",
        description="Configure and launch Electronics Workbench 5.12 (native Windows 10/11 or Linux Wine Virtual Desktop).",
    )
    parser.add_argument("--ewb-dir", type=pathlib.Path, default=cfg.ewb_dir)
    parser.add_argument("--prefix", type=pathlib.Path, default=cfg.wineprefix)
    parser.add_argument("--resolution", default=cfg.resolution, help="Window/virtual desktop WxH (default 1280x960)")

    sub = parser.add_subparsers(dest="cmd")

    p_setup = sub.add_parser(
        "setup",
        help="Configure EWB 5.12 (Windows: install EWBFNT.FON + HIGHDPIAWARE no-admin; Linux: init Wine prefix)",
    )
    p_setup.add_argument("--force", action="store_true", help="Re-apply registry and font settings")

    p_open = sub.add_parser("open", help="Launch EWB 5.12 (optionally opening a .ewb circuit)")
    p_open.add_argument("circuit", nargs="?", type=pathlib.Path, help="Optional .ewb file to open")
    p_open.add_argument("--mode", choices=("visible", "headless"), default="visible")
    p_open.add_argument("--wait", action="store_true", help="Wait for EWB process to exit")

    sub.add_parser("doctor", help="Check EWB512, Pillow, ngspice, and platform GUI dependencies")

    p_cfg = sub.add_parser(
        "mcp-config",
        help="Print ready-to-paste MCP server JSON config for Antigravity, Claude Desktop, or Cursor",
    )
    p_cfg.add_argument("--name", default="ewb-mcp", help="MCP server key name (default: ewb-mcp)")

    args = parser.parse_args(argv)
    cfg = WineConfig(ewb_dir=args.ewb_dir, wineprefix=args.prefix, resolution=args.resolution)

    cmd = args.cmd or "open"
    if cmd == "setup":
        force = getattr(args, "force", False)
        if is_windows():
            res = setup_windows(cfg, force=force)
            font_msg = res["font_path"] if res["font_installed"] else "EWBFNT.FON not found in EWB_DIR"
            print(f"Windows EWB 5.12 setup complete (no admin required):")
            print(f"  Font:      {font_msg}")
            print(f"  High-DPI:  {res['wewb_exe']} -> {res['appcompat_value']}")
            return 0
        prefix = ensure_prefix(cfg, force=force)
        print(f"Wine Virtual Desktop prefix ready: {prefix} ({cfg.desktop_name}, {cfg.resolution}, {cfg.win_version})")
        return 0

    if cmd == "mcp-config":
        snippet = build_mcp_config(cfg, server_name=getattr(args, "name", "ewb-mcp"))
        print(json.dumps(snippet, indent=2))
        return 0

    if cmd == "doctor":
        report = run_doctor(cfg)
        print(f"PLATFORM:   {report['platform']}")
        print(f"EWB_DIR:    {report['ewb_dir']}")
        if report["wineprefix"]:
            print(f"WINEPREFIX: {report['wineprefix']}")
            print(f"DESKTOP:    {cfg.desktop_name} ({report['resolution']})")
        else:
            print(f"RESOLUTION: {report['resolution']}")
        print("-" * 64)
        for item in report["checks"]:  # type: ignore[union-attr]
            mark = "OK  " if item["ok"] else "WARN"
            print(f"[{mark}] {item['name']:36s} {item['detail']}")
        return 0

    if cmd == "open":
        circuit = getattr(args, "circuit", None)
        mode = getattr(args, "mode", "visible")
        wait = getattr(args, "wait", False)
        proc = launch_ewb(cfg, circuit_path=circuit, mode=mode, wait=wait)
        if not wait:
            print(f"Launched EWB 5.12 (pid={proc.pid}, mode={mode}, desktop={cfg.desktop_name} {cfg.resolution})")
        return proc.returncode if wait and proc.returncode is not None else 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
