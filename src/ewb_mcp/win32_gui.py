"""Native Windows 10/11 Win32 GUI driver for Electronics Workbench 5.12 (`WEWB32.EXE`).

Uses only Python standard library `ctypes` (`user32.dll`, `gdi32.dll`, `dwmapi.dll`) + `Pillow`
(zero `pywin32` dependency).

Features:
  - Per-Monitor V2 DPI awareness (`SetProcessDpiAwarenessContext(-4)`) for sharp captures at
    100%/125%/150%/200% Windows scaling.
  - Finding the live EWB 5.12 main window AND floating instrument windows (`Oscilloscope`,
    `Bode Plotter`, `Multimeter`, `Function Generator`, `Word Generator`, `Logic Analyzer`,
    `Logic Converter`) by PID + title/class via `EnumWindows` & `EnumChildWindows`.
  - Non-intrusive window capture via `PrintWindow(PW_RENDERFULLCONTENT)` with exact
    `ClientToScreen`/`GetClientRect` cropping (strips Win10/11 titlebar + menu bar + DWM
    invisible borders) and `DWMWA_EXTENDED_FRAME_BOUNDS` shadow trimming for floating dialogs.
  - True background simulation control verified against `WEWB32.EXE`:
      * `"SimSwitch"` child HWND (`WM_LBUTTONDOWN`) / `WM_COMMAND` `523` (`Activate`) / `524` (`Stop`)
      * `WM_COMMAND` `525` (`Pause` / `Resume`) — zero focus theft, zero keyboard/mouse interference.
  - Automatic dismissal of `#32770` modal dialogs (`"Save changes?"`) during clean shutdown.
"""

from __future__ import annotations

import ctypes
import pathlib
import subprocess
import time
from typing import Any

# Win32 window/message constants
SW_RESTORE = 9
SW_SHOWNOACTIVATE = 4
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_COMMAND = 0x0111
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001
PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
DWMWA_EXTENDED_FRAME_BOUNDS = 9

# Standard Win32 dialog button IDs (#32770 MessageBox)
IDOK = 1
IDCANCEL = 2
IDYES = 6
IDNO = 7

# Exact EWB 5.12 WM_COMMAND IDs verified from WEWB32.EXE (0x47146f / 0x471511 / 0x4714d5)
EWB_CMD_ACTIVATE = 523  # 0x020B: Analysis -> Activate (Ctrl+G)
EWB_CMD_STOP = 524      # 0x020C: Analysis -> Stop
EWB_CMD_PAUSE = 525     # 0x020D: Analysis -> Pause / Resume (F9)

# Floating instrument dialog window titles (case-insensitive substring match)
INSTRUMENT_WIN_TITLES: dict[str, tuple[str, ...]] = {
    "oscilloscope": ("oscilloscope",),
    "bode_plotter": ("bode plotter",),
    "multimeter": ("multimeter",),
    "function_generator": ("function generator",),
    "word_generator": ("word generator",),
    "logic_analyzer": ("logic analyzer",),
    "logic_converter": ("logic converter",),
}

VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "space": 0x20,
    "return": 0x0D,
    "enter": 0x0D,
    "escape": 0x1B,
    "esc": 0x1B,
    "tab": 0x09,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}

_DPI_AWARENESS_INITIALIZED = False


def enable_dpi_awareness() -> bool:
    """Enable Per-Monitor V2 DPI awareness on Windows so Win32 rects & PrintWindow match physical pixels."""
    global _DPI_AWARENESS_INITIALIZED
    if _DPI_AWARENESS_INITIALIZED:
        return True
    if not hasattr(ctypes, "windll"):
        return False

    try:
        # Windows 10 1703+: DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)-4
        user32 = ctypes.windll.user32
        fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_bool
            if fn(ctypes.c_void_p(-4)):
                _DPI_AWARENESS_INITIALIZED = True
                return True
    except Exception:
        pass

    try:
        # Windows 8.1+: PROCESS_PER_MONITOR_DPI_AWARE = 2
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:
            _DPI_AWARENESS_INITIALIZED = True
            return True
    except Exception:
        pass

    try:
        # Windows Vista+: system DPI aware fallback
        if ctypes.windll.user32.SetProcessDPIAware():
            _DPI_AWARENESS_INITIALIZED = True
            return True
    except Exception:
        pass

    _DPI_AWARENESS_INITIALIZED = True
    return False


def key_to_vk(key: str) -> int:
    """Convert a key name (e.g. 'G', 'F9', 'space') to its Win32 virtual-key code."""
    k = key.strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1 and ("a" <= k <= "z" or "0" <= k <= "9"):
        return ord(k.upper())
    raise ValueError(f"Unsupported Win32 key name: {key!r}")


def _get_win32_libs() -> tuple[Any, Any]:
    if not hasattr(ctypes, "windll"):
        raise RuntimeError("Win32 GUI backend requires Windows (`ctypes.windll` unavailable).")
    enable_dpi_awareness()
    return ctypes.windll.user32, ctypes.windll.gdi32


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 3),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("union", _INPUT_UNION),
    ]


def _get_window_title(user32: Any, hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _get_window_class(user32: Any, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    n = user32.GetClassNameW(hwnd, buf, 256)
    return buf.value[:n] if n > 0 else ""


def _get_window_pid(user32: Any, hwnd: int) -> int:
    win_pid = ctypes.c_uint32(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
    return int(win_pid.value)


def _get_dwm_extended_bounds(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return Windows 10/11 visible DWM bounds `(left, top, right, bottom)` excluding invisible drop shadows."""
    try:
        dwmapi = ctypes.windll.dwmapi
        rect = _RECT()
        hr = dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        pass
    return None


def find_ewb_window(pid: int | None = None) -> dict[str, Any] | None:
    """Locate the live Electronics Workbench 5.12 main window on Windows via `EnumWindows`."""
    user32, _ = _get_win32_libs()
    found: list[dict[str, Any]] = []

    enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = _get_window_class(user32, hwnd)
        if cls == "#32770":
            return True
        title = _get_window_title(user32, hwnd)
        win_pid = _get_window_pid(user32, hwnd)

        tl = title.lower()
        pid_match = pid is not None and win_pid == int(pid)
        title_match = "electronics workbench" in tl or "wewb32" in tl
        # Exclude floating instrument tool windows when looking for the main EWB frame
        is_instrument_title = any(
            kw in tl for aliases in INSTRUMENT_WIN_TITLES.values() for kw in aliases
        )
        if (pid_match and not is_instrument_title) or title_match:
            rect = _RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w = max(0, rect.right - rect.left)
            h = max(0, rect.bottom - rect.top)
            if w >= 300 and h >= 250:
                found.append(
                    {
                        "hwnd": int(hwnd),
                        "title": title,
                        "pid": win_pid,
                        "at": [int(rect.left), int(rect.top)],
                        "size": [int(w), int(h)],
                    }
                )
        return True

    user32.EnumWindows(enum_proc_t(_cb), 0)
    if not found:
        return None
    if pid is not None:
        pid_matches = [item for item in found if item["pid"] == int(pid)]
        if pid_matches:
            return max(pid_matches, key=lambda x: x["size"][0] * x["size"][1])
    return max(found, key=lambda x: x["size"][0] * x["size"][1])


def find_child_window_by_class(parent_hwnd: int, class_name: str) -> int | None:
    """Find the first child HWND inside `parent_hwnd` matching `class_name` (e.g. `'SimSwitch'`)."""
    user32, _ = _get_win32_libs()
    target = class_name.strip().lower()
    matched: list[int] = []

    enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if _get_window_class(user32, hwnd).lower() == target:
            matched.append(int(hwnd))
            return False
        return True

    user32.EnumChildWindows(parent_hwnd, enum_proc_t(_cb), 0)
    return matched[0] if matched else None


def find_instrument_window(
    parent_hwnd: int,
    pid: int | None = None,
    instrument_type: str | None = None,
) -> dict[str, Any] | None:
    """Locate an open floating EWB 5.12 instrument window (top-level owned or MDI child) via Win32."""
    user32, _ = _get_win32_libs()
    target_pid = pid if pid is not None else _get_window_pid(user32, parent_hwnd)

    if instrument_type:
        norm = instrument_type.strip().lower().replace(" ", "_")
        wanted = INSTRUMENT_WIN_TITLES.get(norm, (instrument_type.strip().lower(),))
    else:
        wanted = tuple(kw for aliases in INSTRUMENT_WIN_TITLES.values() for kw in aliases)

    found: list[dict[str, Any]] = []
    seen_hwnds: set[int] = set()
    enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _inspect(hwnd: int) -> None:
        h_int = int(hwnd)
        if h_int == int(parent_hwnd) or h_int in seen_hwnds:
            return
        if not user32.IsWindowVisible(hwnd):
            return
        title = _get_window_title(user32, hwnd)
        if not title:
            return
        tl = title.lower()
        if not any(kw in tl for kw in wanted):
            return
        rect = _RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        w = max(0, int(rect.right - rect.left))
        h = max(0, int(rect.bottom - rect.top))
        if w < 120 or h < 80:
            return
        seen_hwnds.add(h_int)
        found.append(
            {
                "hwnd": h_int,
                "title": title,
                "pid": _get_window_pid(user32, hwnd),
                "at": [int(rect.left), int(rect.top)],
                "size": [w, h],
            }
        )

    def _cb_top(hwnd: int, _lparam: int) -> bool:
        if target_pid and _get_window_pid(user32, hwnd) != int(target_pid):
            return True
        _inspect(hwnd)
        return True

    def _cb_child(hwnd: int, _lparam: int) -> bool:
        _inspect(hwnd)
        return True

    user32.EnumWindows(enum_proc_t(_cb_top), 0)
    user32.EnumChildWindows(parent_hwnd, enum_proc_t(_cb_child), 0)
    if not found:
        return None
    return max(found, key=lambda x: x["size"][0] * x["size"][1])


def resize_window(hwnd: int, width: int, height: int, *, activate: bool = True) -> None:
    """Restore and size the EWB window cleanly to `(width, height)`."""
    user32, _ = _get_win32_libs()
    user32.ShowWindow(hwnd, SW_RESTORE if activate else SW_SHOWNOACTIVATE)
    rect = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    x = max(0, int(rect.left))
    y = max(0, int(rect.top))
    user32.MoveWindow(hwnd, x, y, int(width), int(height), True)
    if activate:
        user32.SetForegroundWindow(hwnd)


def capture_window_png(
    hwnd: int,
    out_path: pathlib.Path,
    *,
    client_only: bool = False,
    trim_dwm: bool = False,
) -> pathlib.Path:
    """Capture a Win32 window bitmap via `PrintWindow` (works even when occluded) and save as PNG.

    - `client_only=True`: crops precisely to `GetClientRect` via `ClientToScreen` offsets, stripping
      Windows 10/11 titlebar, Win32 menu bar, and DWM drop-shadow borders cleanly at any DPI.
    - `trim_dwm=True`: trims only Windows 10/11's invisible DWM shadow margins while preserving the
      window's visible titlebar and frame (ideal for floating instrument dialogs).
    """
    from PIL import Image  # type: ignore[import-untyped]

    user32, gdi32 = _get_win32_libs()
    rect = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError(f"GetWindowRect failed for HWND {hwnd}")
    w = max(1, int(rect.right - rect.left))
    h = max(1, int(rect.bottom - rect.top))

    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old_bmp = gdi32.SelectObject(mem_dc, bmp)
    try:
        # Try PW_RENDERFULLCONTENT (Win8.1+) first, fallback to 0, then BitBlt
        ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            gdi32.BitBlt(mem_dc, 0, 0, w, h, hwnd_dc, 0, 0, SRCCOPY)

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if not lines:
            raise RuntimeError("Win32 GetDIBits failed while capturing EWB window.")

        img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1).copy()

        if client_only:
            crect = _RECT()
            pt = _POINT(0, 0)
            if user32.GetClientRect(hwnd, ctypes.byref(crect)) and user32.ClientToScreen(hwnd, ctypes.byref(pt)):
                dx = max(0, int(pt.x - rect.left))
                dy = max(0, int(pt.y - rect.top))
                cw = int(crect.right - crect.left)
                ch = int(crect.bottom - crect.top)
                x1 = min(w, dx + cw)
                y1 = min(h, dy + ch)
                if x1 - dx >= 100 and y1 - dy >= 100:
                    img = img.crop((dx, dy, x1, y1))
        elif trim_dwm:
            dwm = _get_dwm_extended_bounds(hwnd)
            if dwm is not None:
                dl, dt, dr, db = dwm
                x0 = max(0, dl - int(rect.left))
                y0 = max(0, dt - int(rect.top))
                x1 = min(w, dr - int(rect.left))
                y1 = min(h, db - int(rect.top))
                if x1 - x0 >= 80 and y1 - y0 >= 60:
                    img = img.crop((x0, y0, x1, y1))

        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(out_path), format="PNG")
        return out_path
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def capture_instrument_png(
    parent_hwnd: int,
    pid: int | None,
    out_path: pathlib.Path,
    *,
    instrument_type: str | None = None,
    padding: int = 6,
    border: int = 1,
) -> pathlib.Path | None:
    """Directly capture a floating EWB 5.12 instrument window via its native Win32 HWND.

    Returns `out_path` if an open instrument HWND was found and captured, or `None` so callers
    can fall back to full-window image-based dialog detection.
    """
    inst = find_instrument_window(parent_hwnd, pid=pid, instrument_type=instrument_type)
    if inst is None:
        return None

    capture_window_png(inst["hwnd"], out_path, client_only=False, trim_dwm=True)
    if padding > 0 or border > 0:
        from PIL import Image, ImageOps  # type: ignore[import-untyped]

        with Image.open(out_path) as im_raw:
            img = im_raw.convert("RGB")
        if padding > 0:
            img = ImageOps.expand(img, border=int(padding), fill=(255, 255, 255))
        if border > 0:
            img = ImageOps.expand(img, border=int(border), fill=(17, 17, 17))
        img.save(str(out_path), format="PNG")
    return out_path


def post_command(hwnd: int, cmd_id: int) -> dict[str, Any]:
    """Post a Win32 `WM_COMMAND` directly to `hwnd` without stealing OS keyboard focus."""
    user32, _ = _get_win32_libs()
    user32.PostMessageW(hwnd, WM_COMMAND, int(cmd_id), 0)
    return {"sent": True, "wm_command": int(cmd_id), "hwnd": int(hwnd), "backend": "win32-wm_command"}


def toggle_simulation_window(hwnd: int) -> dict[str, Any]:
    """Silently toggle EWB 5.12's Power Switch in the background (zero focus theft).

    Prefers posting `WM_LBUTTONDOWN` directly to EWB's `"SimSwitch"` child HWND (verified in
    `WEWB32.EXE` at `0x460e5e`), with fallback to `WM_COMMAND` `EWB_CMD_ACTIVATE` (`523`).
    """
    sim_hwnd = find_child_window_by_class(hwnd, "SimSwitch")
    if sim_hwnd is not None:
        res = click_client(sim_hwnd, 4, 4)
        res["action"] = "sim_switch_toggle"
        res["backend"] = "win32-simswitch"
        return res
    res = post_command(hwnd, EWB_CMD_ACTIVATE)
    res["action"] = "activate_command"
    return res


def pause_simulation_window(hwnd: int) -> dict[str, Any]:
    """Silently pause or resume EWB 5.12 simulation via `WM_COMMAND` `EWB_CMD_PAUSE` (`525`)."""
    res = post_command(hwnd, EWB_CMD_PAUSE)
    res["action"] = "pause_command"
    return res


def send_shortcut(hwnd: int, mods: str, key: str, *, foreground: bool = True) -> dict[str, Any]:
    """Send a keyboard shortcut to EWB on Windows.

    When `foreground=False` (background/headless mode), known simulation commands (`CTRL+G`, `F9`)
    use focus-free `WM_COMMAND`/`SimSwitch`, and plain keys use `PostMessageW(WM_KEYDOWN/WM_KEYUP)`
    so `SendInput` never types into the user's active window.
    """
    user32, _ = _get_win32_libs()
    norm_mods = " ".join(mods.replace("+", " ").replace(",", " ").lower().split())
    norm_key = key.strip().lower()

    if not foreground:
        if norm_mods in ("ctrl", "control") and norm_key == "g":
            return toggle_simulation_window(hwnd)
        if not norm_mods and norm_key == "f9":
            return pause_simulation_window(hwnd)
        if not norm_mods:
            main_vk = key_to_vk(key)
            user32.PostMessageW(hwnd, WM_KEYDOWN, main_vk, 0)
            time.sleep(0.03)
            user32.PostMessageW(hwnd, WM_KEYUP, main_vk, 0)
            return {"sent": True, "shortcut": key, "hwnd": int(hwnd), "backend": "win32-postmessage"}

    if foreground:
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.08)

    mod_vks = [
        key_to_vk(tok)
        for tok in mods.replace("+", " ").replace(",", " ").split()
        if tok.strip()
    ]
    main_vk = key_to_vk(key)

    events: list[_INPUT] = []
    for vk in mod_vks:
        inp = _INPUT(type=INPUT_KEYBOARD)
        inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
        events.append(inp)
    inp_down = _INPUT(type=INPUT_KEYBOARD)
    inp_down.union.ki = _KEYBDINPUT(wVk=main_vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
    events.append(inp_down)
    inp_up = _INPUT(type=INPUT_KEYBOARD)
    inp_up.union.ki = _KEYBDINPUT(wVk=main_vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    events.append(inp_up)
    for vk in reversed(mod_vks):
        inp = _INPUT(type=INPUT_KEYBOARD)
        inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        events.append(inp)

    arr = (_INPUT * len(events))(*events)
    user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    return {"sent": True, "shortcut": f"{mods}+{key}" if mods else key, "hwnd": int(hwnd), "backend": "win32"}


def click_client(hwnd: int, x: int, y: int) -> dict[str, Any]:
    """Post a left-click to client coordinates `(x, y)` inside `hwnd` without moving the user's cursor."""
    user32, _ = _get_win32_libs()
    lparam = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)
    user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam)
    time.sleep(0.04)
    user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
    return {"clicked": True, "x": int(x), "y": int(y), "hwnd": int(hwnd), "backend": "win32"}


def dismiss_modal_dialogs(pid: int | None = None) -> int:
    """Auto-dismiss `#32770` modal dialogs (e.g. `'Save changes?'`) owned by EWB's PID.

    Answers `IDNO` (`7`) first so unsaved scratch simulations don't block `stop_ewb()`, with
    `IDCANCEL` / `WM_CLOSE` fallback. Returns the number of dialogs dismissed.
    """
    user32, _ = _get_win32_libs()
    dialogs: list[int] = []
    enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if _get_window_class(user32, hwnd) != "#32770":
            return True
        win_pid = _get_window_pid(user32, hwnd)
        if pid is not None:
            if win_pid != int(pid):
                return True
        else:
            tl = _get_window_title(user32, hwnd).lower()
            if "electronics workbench" not in tl and "ewb" not in tl:
                return True
        dialogs.append(int(hwnd))
        return True

    user32.EnumWindows(enum_proc_t(_cb), 0)
    for dlg_hwnd in dialogs:
        user32.PostMessageW(dlg_hwnd, WM_COMMAND, IDNO, 0)
        time.sleep(0.05)
        if user32.IsWindowVisible(dlg_hwnd):
            user32.PostMessageW(dlg_hwnd, WM_COMMAND, IDCANCEL, 0)
            time.sleep(0.04)
        if user32.IsWindowVisible(dlg_hwnd):
            user32.PostMessageW(dlg_hwnd, WM_CLOSE, 0, 0)
    return len(dialogs)


def close_window(
    hwnd: int | None,
    proc: subprocess.Popen[bytes] | None,
    *,
    pid: int | None = None,
) -> None:
    """Gracefully close the EWB window, auto-dismissing `'Save changes?'` dialogs, then terminate if needed."""
    target_pid = pid
    if target_pid is None and proc is not None:
        target_pid = proc.pid

    if hwnd is not None:
        try:
            user32, _ = _get_win32_libs()
            if target_pid is None:
                target_pid = _get_window_pid(user32, hwnd)
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    if proc is not None and proc.poll() is None:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return
            try:
                dismiss_modal_dialogs(target_pid)
            except Exception:
                pass
            time.sleep(0.15)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
    elif target_pid is not None:
        try:
            time.sleep(0.15)
            dismiss_modal_dialogs(target_pid)
        except Exception:
            pass
