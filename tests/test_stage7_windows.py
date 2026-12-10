"""Tests for Stage 7: Cross-platform Windows 10/11 Win32 backend, Pillow cropper, and Wine grid cleanup."""

from __future__ import annotations

import pathlib
from unittest import mock

import pytest
from PIL import Image, ImageDraw

from ewb_mcp import gui_controller, win32_gui, wine_launcher


def test_win32_key_to_vk() -> None:
    assert win32_gui.key_to_vk("G") == ord("G")
    assert win32_gui.key_to_vk("g") == ord("G")
    assert win32_gui.key_to_vk("CTRL") == 0x11
    assert win32_gui.key_to_vk("F9") == 0x78
    assert win32_gui.key_to_vk("space") == 0x20
    with pytest.raises(ValueError):
        win32_gui.key_to_vk("NON_EXISTENT_KEY")


def test_windows_launch_command_and_doctor(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ewb_dir = tmp_path / "EWB512"
    (ewb_dir / "MODELS").mkdir(parents=True)
    (ewb_dir / "WEWB32.EXE").write_bytes(b"MZ")
    cir = tmp_path / "demo.ewb"
    cir.write_bytes(b"ewb")

    monkeypatch.setattr(wine_launcher, "is_windows", lambda: True)
    cfg = wine_launcher.WineConfig(ewb_dir=ewb_dir)

    cmd = wine_launcher.build_launch_command(cfg, circuit_path=cir, mode="headless")
    assert cmd == [str(ewb_dir / "WEWB32.EXE"), str(cir.resolve())]

    rep = wine_launcher.run_doctor(cfg)
    assert rep["wineprefix"] is None
    check_names = {c["name"] for c in rep["checks"]}  # type: ignore[index]
    assert "EWB512 WEWB32.EXE" in check_names
    assert "Pillow (screenshots & cropping)" in check_names
    assert "Win32 GUI API (user32/gdi32)" in check_names
    assert "wine" not in check_names


def test_windows_gui_controller_lifecycle_mocked(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ewb_dir = tmp_path / "EWB512"
    ewb_dir.mkdir()
    (ewb_dir / "WEWB32.EXE").write_bytes(b"MZ")
    cir = tmp_path / "test.ewb"
    cir.write_bytes(b"ewb")

    monkeypatch.setattr(gui_controller, "is_windows", lambda: True)
    monkeypatch.setattr(wine_launcher, "is_windows", lambda: True)

    fake_win = {"hwnd": 123456, "title": "Electronics Workbench", "pid": 4321, "at": [0, 0], "size": [1280, 960]}

    class _FakeProc:
        pid = 4321
        returncode = None

        def poll(self) -> None:
            return None

    def _fake_capture(hwnd: int, out_path: pathlib.Path) -> pathlib.Path:
        assert hwnd == 123456
        im = Image.new("RGB", (1280, 960), (255, 255, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle([100, 200, 420, 420], outline=(0, 0, 0), width=2)
        im.save(str(out_path), format="PNG")
        return out_path

    with (
        mock.patch("subprocess.Popen", return_value=_FakeProc()) as popen_mock,
        mock.patch.object(win32_gui, "find_ewb_window", return_value=fake_win),
        mock.patch.object(win32_gui, "resize_window") as resize_mock,
        mock.patch.object(win32_gui, "capture_window_png", side_effect=_fake_capture),
        mock.patch.object(win32_gui, "send_shortcut", return_value={"sent": True, "shortcut": "CTRL+G", "hwnd": 123456, "backend": "win32"}) as key_mock,
        mock.patch.object(win32_gui, "close_window") as close_mock,
    ):
        ctrl = gui_controller.EWBGuiController(wine_launcher.WineConfig(ewb_dir=ewb_dir))
        st = ctrl.open_in_ewb(cir, mode="headless", restart=False)
        assert st["platform"] == "windows"
        assert st["running"] is True
        popen_mock.assert_called_once()
        resize_mock.assert_called_once_with(123456, 1280, 960, activate=False)

        t = ctrl.toggle_simulation()
        assert t["sent"] is True and t["backend"] == "win32"
        key_mock.assert_called_once()

        out_png = tmp_path / "win_shot.png"
        shot = ctrl.screenshot_ewb(out_png, crop="circuit")
        assert shot.exists()
        with Image.open(shot) as cropped:
            # Should be tightly cropped around the 320x220 drawn rectangle + padding + border
            assert 340 <= cropped.width <= 380
            assert 240 <= cropped.height <= 280

        stopped = ctrl.stop_ewb()
        assert stopped["stopped"] is True and stopped["platform"] == "windows"
        close_mock.assert_called_once()


def test_pillow_erases_leaked_wine_logic_analyzer_grid(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gui_controller, "is_windows", lambda: False)

    # Create a 1280x960 EWB frame with a circuit on the left AND a leaked 16-row dotted grid in top-right
    img = Image.new("RGB", (1280, 960), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Top chrome
    draw.rectangle([0, 0, 1279, 117], fill=(192, 192, 192))
    # Actual circuit on the left (x=80..360, y=300..520)
    draw.rectangle([80, 300, 360, 520], outline=(0, 0, 0), width=2)
    # Leaked 16-row dotted LogicAnalyzer grid in far top-right (x=840..1180, y=130..370)
    for row in range(16):
        yy = 135 + row * 14
        for xx in range(840, 1180, 4):
            draw.point((xx, yy), fill=(20, 20, 20))
    draw.line([(840, 362), (1180, 362)], fill=(0, 0, 0))

    out_png = tmp_path / "leaked_grid.png"
    img.save(str(out_png), format="PNG")

    gui_controller.crop_ewb_screenshot(out_png, crop="circuit", padding=16, border=1)
    with Image.open(out_png) as cleaned:
        # If the top-right grid had NOT been erased, width would be ~1100px; cleaned width should be ~315px!
        assert 290 <= cleaned.width <= 360
        assert 230 <= cleaned.height <= 290


def test_find_ngspice_respects_env_var(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ng = tmp_path / "ngspice_con.exe"
    fake_ng.write_bytes(b"")
    monkeypatch.setenv("NGSPICE_BIN", str(fake_ng))
    assert wine_launcher.find_ngspice() == str(fake_ng)
