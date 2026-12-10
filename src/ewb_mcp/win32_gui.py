"""Native Windows 10/11 Win32 GUI driver for Electronics Workbench 5.12 (`WEWB32.EXE`).

Uses only Python standard library `ctypes` (`user32.dll`, `gdi32.dll`) + `Pillow` (zero pywin32).
Supports:
  - Finding the live EWB 5.12 top-level window by PID or title (`Electronics Workbench` / `WEWB32`).
  - Positioning/resizing to a clean target resolution (default `1280x960`).
  - Non-intrusive window screenshot capture via `PrintWindow(PW_RENDERFULLCONTENT)` with `BitBlt`
    fallback — works even when EWB is occluded by other windows (`mode="headless"` on Windows!).
  - Keyboard shortcuts (`Ctrl+G`, `F9`, `space`, ...) via `SendInput` / `PostMessageW`.
  - Toolbar/client clicks (`WM_LBUTTONDOWN` / `WM_LBUTTONUP`) without moving the user's cursor.
"""

from __future__ import annotations

import ctypes
import pathlib
import subprocess
import time
from typing import Any

# Win32 constants
SW_RESTORE = 9
SW_SHOWNOACTIVATE = 4
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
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
    return ctypes.windll.user32, ctypes.windll.gdi32


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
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


def find_ewb_window(pid: int | None = None) -> dict[str, Any] | None:
    """Locate the live Electronics Workbench 5.12 window on Windows via `EnumWindows`."""
    user32, _ = _get_win32_libs()
    found: list[dict[str, Any]] = []

    enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        win_pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))

        tl = title.lower()
        pid_match = pid is not None and int(win_pid.value) == int(pid)
        title_match = "electronics workbench" in tl or "wewb32" in tl
        if pid_match or title_match:
            rect = _RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w = max(0, rect.right - rect.left)
            h = max(0, rect.bottom - rect.top)
            if w >= 200 and h >= 200:
                found.append(
                    {
                        "hwnd": int(hwnd),
                        "title": title,
                        "pid": int(win_pid.value),
                        "at": [int(rect.left), int(rect.top)],
                        "size": [int(w), int(h)],
                    }
                )
        return True

    user32.EnumWindows(enum_proc_t(_cb), 0)
    if not found:
        return None
    # Prefer exact PID match, then largest window
    if pid is not None:
        for item in found:
            if item["pid"] == int(pid):
                return item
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


def capture_window_png(hwnd: int, out_path: pathlib.Path) -> pathlib.Path:
    """Capture a Win32 window bitmap via `PrintWindow` (works even when occluded) and save as PNG."""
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

        img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(out_path), format="PNG")
        return out_path
    finally:
        gdi32.SelectObject(mem_dc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def send_shortcut(hwnd: int, mods: str, key: str, *, foreground: bool = True) -> dict[str, Any]:
    """Send a keyboard shortcut to EWB on Windows via `SendInput`."""
    user32, _ = _get_win32_libs()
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


def close_window(hwnd: int | None, proc: subprocess.Popen[bytes] | None) -> None:
    """Gracefully close the EWB window and ensure its process terminates."""
    if hwnd is not None:
        try:
            user32, _ = _get_win32_libs()
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass
    if proc is not None and proc.poll() is None:
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
