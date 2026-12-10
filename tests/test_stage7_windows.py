"""Tests for Stage 7: Cross-platform Windows 10/11 Win32 backend, Pillow cropper, setup, and Wine grid cleanup."""

from __future__ import annotations

import json
import pathlib
import sys
import types
from unittest import mock

import pytest
from PIL import Image, ImageDraw

from ewb_mcp import gui_controller, win32_gui, wine_launcher


def test_win32_key_to_vk_and_command_ids() -> None:
    assert win32_gui.key_to_vk("G") == ord("G")
    assert win32_gui.key_to_vk("g") == ord("G")
    assert win32_gui.key_to_vk("CTRL") == 0x11
    assert win32_gui.key_to_vk("F9") == 0x78
    assert win32_gui.key_to_vk("space") == 0x20
    with pytest.raises(ValueError):
        win32_gui.key_to_vk("NON_EXISTENT_KEY")

    # Verified directly from WEWB32.EXE command table (0x47146f / 0x471511 / 0x4714d5)
    assert win32_gui.EWB_CMD_ACTIVATE == 523
    assert win32_gui.EWB_CMD_STOP == 524
    assert win32_gui.EWB_CMD_PAUSE == 525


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
    assert "EWBFNT.FON installed" in check_names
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

    capture_calls: list[dict[str, object]] = []

    def _fake_capture(
        hwnd: int,
        out_path: pathlib.Path,
        *,
        client_only: bool = False,
        trim_dwm: bool = False,
    ) -> pathlib.Path:
        assert hwnd == 123456
        capture_calls.append({"client_only": client_only, "trim_dwm": trim_dwm})
        im = Image.new("RGB", (1280, 900), (255, 255, 255))
        draw = ImageDraw.Draw(im)
        draw.rectangle([100, 160, 420, 380], outline=(0, 0, 0), width=2)
        im.save(str(out_path), format="PNG")
        return out_path

    def _fake_inst_capture(
        parent_hwnd: int,
        pid: int | None,
        out_path: pathlib.Path,
        *,
        instrument_type: str | None = None,
        padding: int = 6,
        border: int = 1,
    ) -> pathlib.Path:
        assert parent_hwnd == 123456
        assert pid == 4321
        assert instrument_type == "oscilloscope"
        im = Image.new("RGB", (504, 201), (220, 220, 220))
        im.save(str(out_path), format="PNG")
        return out_path

    with (
        mock.patch("subprocess.Popen", return_value=_FakeProc()) as popen_mock,
        mock.patch.object(win32_gui, "find_ewb_window", return_value=fake_win),
        mock.patch.object(win32_gui, "resize_window") as resize_mock,
        mock.patch.object(win32_gui, "capture_window_png", side_effect=_fake_capture),
        mock.patch.object(win32_gui, "capture_instrument_png", side_effect=_fake_inst_capture) as inst_mock,
        mock.patch.object(
            win32_gui,
            "toggle_simulation_window",
            return_value={"clicked": True, "action": "sim_switch_toggle", "hwnd": 777, "backend": "win32-simswitch"},
        ) as toggle_mock,
        mock.patch.object(
            win32_gui,
            "pause_simulation_window",
            return_value={"sent": True, "wm_command": 525, "action": "pause_command", "hwnd": 123456, "backend": "win32-wm_command"},
        ) as pause_mock,
        mock.patch.object(win32_gui, "close_window") as close_mock,
    ):
        ctrl = gui_controller.EWBGuiController(wine_launcher.WineConfig(ewb_dir=ewb_dir))
        st = ctrl.open_in_ewb(cir, mode="headless", restart=False)
        assert st["platform"] == "windows"
        assert st["running"] is True
        popen_mock.assert_called_once()
        resize_mock.assert_called_once_with(123456, 1280, 960, activate=False)

        # Focus-free background toggle & pause via SimSwitch / WM_COMMAND
        t = ctrl.toggle_simulation()
        assert t["backend"] == "win32-simswitch"
        toggle_mock.assert_called_once_with(123456)

        p = ctrl.pause_simulation()
        assert p["wm_command"] == 525
        pause_mock.assert_called_once_with(123456)

        # Circuit crop uses client_only=True to strip Win10/11 titlebar & DWM shadows
        out_png = tmp_path / "win_shot.png"
        shot = ctrl.screenshot_ewb(out_png, crop="circuit")
        assert shot.exists()
        assert capture_calls[-1] == {"client_only": True, "trim_dwm": False}
        with Image.open(shot) as cropped:
            assert 340 <= cropped.width <= 380
            assert 240 <= cropped.height <= 280

        # Instrument crop dispatches directly to native HWND capture_instrument_png
        inst_png = tmp_path / "win_osc.png"
        inst_shot = ctrl.screenshot_ewb(inst_png, crop="instrument", instrument_name="oscilloscope")
        assert inst_shot.exists()
        inst_mock.assert_called_once()
        with Image.open(inst_shot) as im_osc:
            assert im_osc.size == (504, 201)

        # Clean stop passes PID so #32770 Save-changes dialogs can be auto-dismissed
        stopped = ctrl.stop_ewb()
        assert stopped["stopped"] is True and stopped["platform"] == "windows"
        close_mock.assert_called_once()
        assert close_mock.call_args.kwargs.get("pid") == 4321


def test_windows_close_window_dismisses_modal_dialogs() -> None:
    class _StubProc:
        pid = 9999
        def __init__(self) -> None:
            self.calls = 0
            self.terminated = False

        def poll(self) -> int | None:
            self.calls += 1
            return 0 if self.calls >= 3 else None

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float = 2.0) -> int:
            return 0

    proc = _StubProc()
    fake_user32 = mock.MagicMock()
    with (
        mock.patch.object(win32_gui, "_get_win32_libs", return_value=(fake_user32, mock.MagicMock())),
        mock.patch.object(win32_gui, "dismiss_modal_dialogs", return_value=1) as dismiss_mock,
    ):
        win32_gui.close_window(555, proc, pid=9999)  # type: ignore[arg-type]
        fake_user32.PostMessageW.assert_called_once_with(555, win32_gui.WM_CLOSE, 0, 0)
        assert dismiss_mock.call_count >= 1
        dismiss_mock.assert_called_with(9999)
        assert proc.terminated is False


def test_setup_windows_no_admin_mocked(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ewb_dir = tmp_path / "EWB512"
    ewb_dir.mkdir()
    (ewb_dir / "WEWB32.EXE").write_bytes(b"MZ")
    (ewb_dir / "EWBFNT.FON").write_bytes(b"FONT_DATA")

    local_app_data = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))

    reg_writes: list[tuple[str, str, str]] = []

    class _FakeKey:
        def __init__(self, subkey: str) -> None:
            self.subkey = subkey

        def __enter__(self) -> _FakeKey:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=0x80000001,
        REG_SZ=1,
        CreateKey=lambda root, subkey: _FakeKey(subkey),
        SetValueEx=lambda key, name, reserved, rtype, value: reg_writes.append((key.subkey, name, value)),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    cfg = wine_launcher.WineConfig(ewb_dir=ewb_dir)
    res = wine_launcher.setup_windows(cfg, force=True)

    dest_font = local_app_data / "Microsoft" / "Windows" / "Fonts" / "EWBFNT.FON"
    assert res["font_installed"] is True
    assert dest_font.exists()
    assert dest_font.read_bytes() == b"FONT_DATA"
    assert any(
        sub == wine_launcher.WINDOWS_FONTS_REG_PATH and name == "Electronics Workbench Font" and val == str(dest_font)
        for sub, name, val in reg_writes
    )
    assert any(
        sub == wine_launcher.WINDOWS_APPCOMPAT_REG_PATH
        and name == str((ewb_dir / "WEWB32.EXE").resolve())
        and val == "~ HIGHDPIAWARE"
        for sub, name, val in reg_writes
    )


def test_build_mcp_config_windows_and_linux(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ewb_dir = tmp_path / "EWB512"
    ewb_dir.mkdir()
    cfg = wine_launcher.WineConfig(ewb_dir=ewb_dir, wineprefix=tmp_path / "pfx")

    monkeypatch.setattr(wine_launcher, "is_windows", lambda: True)
    win_cfg = wine_launcher.build_mcp_config(cfg, server_name="ewb-win")
    srv_win = win_cfg["mcpServers"]["ewb-win"]  # type: ignore[index]
    assert srv_win["env"]["EWB_DIR"] == str(ewb_dir.resolve())
    assert "EWB_WINEPREFIX" not in srv_win["env"]

    monkeypatch.setattr(wine_launcher, "is_windows", lambda: False)
    rc = wine_launcher.main(["--ewb-dir", str(ewb_dir), "--prefix", str(tmp_path / "pfx"), "mcp-config"])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    srv_lin = parsed["mcpServers"]["ewb-mcp"]
    assert srv_lin["env"]["EWB_DIR"] == str(ewb_dir.resolve())
    assert srv_lin["env"]["EWB_WINEPREFIX"] == str((tmp_path / "pfx").resolve())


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
