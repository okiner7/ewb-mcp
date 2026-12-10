"""Tests for Stage 3: Simulator (MNA + ngspice), Plotter (SVG/PNG), and GUI Controller."""

from __future__ import annotations

import json
import math
import pathlib
import shutil
import subprocess

import pytest

from ewb_mcp.gui_controller import EWBGuiController, EWBGuiError, find_hyprland_ewb_window
from ewb_mcp.plotter import plot_bode, plot_waveform
from ewb_mcp.session import SessionManager, load_session_from_ewb
from ewb_mcp.simulator import (
    SimulationError,
    simulate_ac,
    simulate_dc_op,
    simulate_dc_sweep,
    simulate_transient,
)
from ewb_mcp.wine_launcher import WineConfig

EWB512_DIR = pathlib.Path("/home/vinio666/Projects/EWB512")


def _build_divider_session() -> tuple[SessionManager, str]:
    mgr = SessionManager()
    s = mgr.create_session("divider")
    s.add_component("dc_voltage", ref_id="V1", value="12V")
    s.add_component("resistor", ref_id="R1", value="10k")
    s.add_component("resistor", ref_id="R2", value="10k")
    s.add_component("voltmeter", ref_id="VM1")
    s.add_component("ammeter", ref_id="AM1")
    s.add_component("ground", ref_id="GND1")

    # V1+ -> AM1 -> R1 -> mid -> R2 -> GND1; VM1 across R2
    s.connect_pins("V1", "+", "AM1", "+")
    s.connect_pins("AM1", "-", "R1", "1")
    s.connect_pins("R1", "2", "R2", "1")
    s.connect_pins("R2", "2", "V1", "-")
    s.connect_pins("V1", "-", "GND1", "gnd")
    s.connect_pins("R1", "2", "VM1", "+")
    s.connect_pins("GND1", "gnd", "VM1", "-")
    return mgr, s.session_id


def test_dc_op_divider_and_meters_mna() -> None:
    mgr, sid = _build_divider_session()
    s = mgr.get(sid)
    res = simulate_dc_op(s, engine="mna")
    assert res["engine"] == "builtin_mna"
    # Voltmeter across R2 (10k || 10Meg ≈ 9.99k -> ~5.997V)
    vm_v = res["meters"]["VM1"]["voltage_V"]
    assert vm_v == pytest.approx(6.0, abs=0.01)
    # Ammeter current ≈ 12V / 20kΩ = 0.6 mA (magnitude)
    am_i = abs(res["meters"]["AM1"]["current_A"])
    assert am_i == pytest.approx(0.0006, abs=1e-5)


def test_dc_sweep_and_waveform_plots(tmp_path: pathlib.Path) -> None:
    mgr, sid = _build_divider_session()
    s = mgr.get(sid)
    nets = s.compute_nets()
    mid_net = nets[("R1", 1)]

    res = simulate_dc_sweep(s, "V1", 0, 10, 2, nodes=[mid_net], engine="mna")
    assert res["x_values"] == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
    ys = res["traces"][f"V({mid_net})"]
    assert ys[-1] == pytest.approx(5.0, abs=0.01)

    svg_out = plot_waveform(res, tmp_path / "sweep.svg", title="Divider Sweep")
    assert "<svg" in svg_out.read_text(encoding="utf-8")

    if shutil.which("rsvg-convert") or shutil.which("magick"):
        png_out = plot_waveform(res, tmp_path / "sweep.png", title="Divider Sweep")
        assert png_out.read_bytes().startswith(b"\x89PNG")


def test_ac_bode_rc_lowpass_exact_cutoff_and_plot(tmp_path: pathlib.Path) -> None:
    mgr = SessionManager()
    s = mgr.create_session("rc_1khz")
    # R = 1 / (2*pi*1000*100nF) = 1591.5494 Ohm -> exact f_c = 1000 Hz
    s.add_component("ac_voltage", ref_id="V1", value="1V", freq="1kHz")
    s.add_component("resistor", ref_id="R1", value=1591.5494)
    s.add_component("capacitor", ref_id="C1", value="100nF")
    s.add_component("ground", ref_id="GND1")

    s.connect_pins("V1", "+", "R1", "1")
    s.connect_pins("R1", "2", "C1", "1")
    s.connect_pins("C1", "2", "V1", "-")
    s.connect_pins("V1", "-", "GND1", "gnd")

    nets = s.compute_nets()
    out_node = nets[("R1", 1)]
    in_node = nets[("V1", 0)]

    ac = simulate_ac(
        s,
        start_hz=10.0,
        stop_hz=1e5,
        points_per_decade=25,
        output_node=out_node,
        input_node=in_node,
        engine="mna",
    )
    assert ac["peak_db"] == pytest.approx(0.0, abs=0.05)
    assert len(ac["cutoff_3db_hz"]) == 1
    assert ac["cutoff_3db_hz"][0] == pytest.approx(1000.0, rel=0.02)

    bode_svg = plot_bode(ac, tmp_path / "bode.svg", title="1kHz RC Low-Pass")
    svg_txt = bode_svg.read_text(encoding="utf-8")
    assert "Magnitude (dB)" in svg_txt and "Phase (deg)" in svg_txt and "fc=" in svg_txt

    if shutil.which("rsvg-convert") or shutil.which("magick"):
        bode_png = plot_bode(ac, tmp_path / "bode.png", title="1kHz RC Low-Pass")
        assert bode_png.read_bytes().startswith(b"\x89PNG")


def test_inverting_opamp_gain_mna() -> None:
    mgr = SessionManager()
    s = mgr.create_session("inv_amp")
    s.add_component("dc_voltage", ref_id="V1", value="1V")
    s.add_component("resistor", ref_id="Rin", value="1k")
    s.add_component("resistor", ref_id="Rf", value="10k")
    s.add_component("opamp", ref_id="AR1")
    s.add_component("ground", ref_id="GND1")

    s.connect_pins("V1", "+", "Rin", "1")
    s.connect_pins("V1", "-", "GND1", "gnd")
    s.connect_pins("AR1", "+", "GND1", "gnd")
    s.connect_pins("Rin", "2", "AR1", "-")
    s.connect_pins("AR1", "-", "Rf", "1")
    s.connect_pins("Rf", "2", "AR1", "out")

    res = simulate_dc_op(s, engine="mna")
    out_net = s.compute_nets()[("AR1", 2)]
    assert res["node_voltages"][out_net] == pytest.approx(-10.0, abs=0.01)


@pytest.mark.skipif(not (EWB512_DIR / "toe1.ewb").exists(), reason="toe1.ewb not present")
def test_simulate_real_toe1_ewb_multimeter() -> None:
    sess = load_session_from_ewb(EWB512_DIR / "toe1.ewb")
    res = simulate_dc_op(sess, engine="mna")
    assert "Meter1" in res["meters"]
    v_meter = res["meters"]["Meter1"]["voltage_V"]
    assert math.isfinite(v_meter) and abs(v_meter) > 0.1


def test_transient_graceful_error_without_ngspice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ewb_mcp.simulator.find_ngspice", lambda: None)
    mgr, sid = _build_divider_session()
    with pytest.raises(SimulationError, match="ngspice"):
        simulate_transient(mgr.get(sid), stop_time="10ms")


def test_gui_controller_hyprland_window_and_screenshot_mock(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ewb_mcp.gui_controller.is_windows", lambda: False)
    fake_clients = [
        {
            "address": "0x55aa1234",
            "title": "EWB512 - Wine desktop",
            "class": "explorer.exe",
            "at": [100, 50],
            "size": [1280, 960],
            "workspace": {"id": 2},
        }
    ]
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "clients" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(fake_clients), stderr="")
        if "activeworkspace" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"id": 2}), stderr="")
        if cmd[0].endswith("grim"):
            pathlib.Path(cmd[-1]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("subprocess.run", fake_run)

    win = find_hyprland_ewb_window("EWB512")
    assert win is not None and win["address"] == "0x55aa1234"

    ctrl = EWBGuiController(WineConfig(ewb_dir=tmp_path, wineprefix=tmp_path / "pfx"))
    sc = ctrl.toggle_simulation()
    assert sc["sent"] is True
    assert any("sendshortcut" in c and "CTRL,G,address:0x55aa1234" in c for c in calls)

    shot = ctrl.screenshot_ewb(tmp_path / "ewb.png")
    assert shot.exists()
    assert any(c[0].endswith("grim") and "100,50 1280x960" in c for c in calls)

    # Also verify headless error without Xvfb
    monkeypatch.setattr("shutil.which", lambda name: None if name == "Xvfb" else f"/usr/bin/{name}")
    (tmp_path / "WEWB32.EXE").write_bytes(b"MZ")
    (tmp_path / "pfx").mkdir(exist_ok=True)
    (tmp_path / "pfx" / ".ewb_mcp_prefix_v1").write_text("ok")
    with pytest.raises(EWBGuiError, match="xorg-server-xvfb"):
        ctrl.open_in_ewb(mode="headless", restart=False)
