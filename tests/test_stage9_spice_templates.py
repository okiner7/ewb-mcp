"""Tests for Stage 9: FuncGen SPICE/MNA waveforms, Bode/Scope auto-probing, exact router pins, and parameterized templates."""

from __future__ import annotations

import asyncio
import pathlib

import pytest

from ewb_mcp.router import ewb_pin_geometry
from ewb_mcp.server import create_server
from ewb_mcp.session import SessionManager
from ewb_mcp.simulator import ngspice_available, simulate_ac, simulate_dc_op, simulate_transient
from ewb_mcp.spice import export_spice
from ewb_mcp.templates import TEMPLATES, create_from_template, list_templates
from ewb_mcp.wine_launcher import WineConfig


def test_funcgen_instsettings_reflected_in_spice_and_mna() -> None:
    sm = SessionManager()
    s = sm.create_session(name="fg_test")
    s.add_instrument("function_generator", ref_id="FG1", x=900, y=900)
    s.add_component("resistor", ref_id="R1", value="1k", x=1020, y=850)
    s.add_component("resistor", ref_id="R2", value="1k", x=1020, y=790)
    s.add_component("ground", ref_id="GND1", x=900, y=750)
    s.connect_pins("FG1", "+", "R1", "1")
    s.connect_pins("R1", "2", "GND1", "gnd")
    s.connect_pins("FG1", "COM", "GND1", "gnd")
    s.connect_pins("FG1", "-", "R2", "1")
    s.connect_pins("R2", "2", "GND1", "gnd")

    # Configure square wave 2 kHz, 25% duty, 5 V amp, 1 V DC offset
    s.configure_funcgen(waveform="square", frequency="2kHz", duty_cycle=25, amplitude="5V", offset="1V")
    sp_sq = export_spice(s)
    assert "PULSE(" in sp_sq["netlist"]
    assert "VFG1_NEG" in sp_sq["netlist"]

    # DC OP in MNA should see +1 V on '+' output and -1 V on '-' output!
    dc = simulate_dc_op(s, engine="mna")
    nets = s.compute_nets()
    assert dc["node_voltages"][nets[("FG1", 2)]] == pytest.approx(1.0, abs=1e-4)
    assert dc["node_voltages"][nets[("FG1", 0)]] == pytest.approx(-1.0, abs=1e-4)

    # Triangle wave emits PULSE ramp
    s.configure_funcgen(waveform="triangle", frequency="500Hz", duty_cycle=50, amplitude="4V", offset="0V")
    sp_tri = export_spice(s)
    assert "PULSE(-4 4 0 0.001 0.001 0 0.002)" in sp_tri["netlist"]

    # Sine wave emits SIN(offset amp freq)
    s.configure_funcgen(waveform="sine", frequency="1kHz", amplitude="6V", offset="0.5V")
    sp_sin = export_spice(s)
    assert "SIN(0.5 6 1000)" in sp_sin["netlist"]


def test_bode_and_oscilloscope_auto_probe_detection() -> None:
    sm = SessionManager()
    s = create_from_template(sm, "rc_lowpass", params={"r": "1.5915k", "c": "100nF"})

    # Call simulate_ac WITHOUT output_node or input_node -> auto-detected from Bode1!
    ac = simulate_ac(s, start_hz=10, stop_hz=1e5, engine="mna")
    nets = s.compute_nets()
    assert ac["input_node"] == nets[("Bode1", 0)]
    assert ac["output_node"] == nets[("Bode1", 2)]
    assert ac["cutoff_3db_hz"][0] == pytest.approx(1000.0, rel=0.03)

    if ngspice_available():
        s2 = create_from_template(sm, "opamp_inverting", params={"rin": "1k", "rf": "5k", "vin": "1V", "freq": "1kHz"})
        tr = simulate_transient(s2, stop_time="2ms", step_time="20us")
        assert "oscilloscope_channels" in tr
        assert "A" in tr["oscilloscope_channels"]
        ch_a_net = tr["oscilloscope_channels"]["A"]
        assert f"V({ch_a_net})" in tr["traces"]


def test_all_six_templates_valid_clean_layout_and_custom_params() -> None:
    listed = list_templates()
    assert len(listed) == len(TEMPLATES) == 6

    sm = SessionManager()
    for tid in TEMPLATES:
        s = create_from_template(sm, tid, open_instrument_windows=True)
        issues = s.validate()
        errors = [i for i in issues if i.severity == "error"]
        layout_warns = [
            i for i in issues
            if i.code in ("ROTATION_1_VERTICAL_PASSIVE", "DUPLICATE_CONNECTOR_PIN", "OVERLAPPING_ELEMENTS")
        ]
        assert not errors, f"Template {tid} had electrical errors: {errors}"
        assert not layout_warns, f"Template {tid} had layout warnings: {layout_warns}"
        wins = s.get_instrument_windows()
        assert len(wins["open_windows"]) >= 1

    # Verify parameter override changes component values cleanly
    s_custom = create_from_template(sm, "rc_lowpass", params={"r": "3.183k", "c": "100nF"})
    ac_500 = simulate_ac(s_custom, start_hz=10, stop_hz=1e5, engine="mna")
    assert ac_500["cutoff_3db_hz"][0] == pytest.approx(500.0, rel=0.03)

    # Verify unknown parameter raises ValueError
    with pytest.raises(ValueError, match="Unknown parameter"):
        create_from_template(sm, "rc_lowpass", params={"bogus": "1k"})


def test_exact_router_pins_for_extended_components() -> None:
    sm = SessionManager()
    s = sm.create_session(name="ext_pins")
    pot = s.add_component("potentiometer", ref_id="P1", value="10k", x=1000, y=800)
    assert ewb_pin_geometry(pot, 0)[:2] == (1000, 805)
    assert ewb_pin_geometry(pot, 1)[:2] == (1060, 805)
    assert ewb_pin_geometry(pot, 2)[:2] == (1040, 825)

    g_and = s.add_component("and2", ref_id="U1", x=1100, y=800)
    assert ewb_pin_geometry(g_and, 0)[:2] == (1100, 825)
    assert ewb_pin_geometry(g_and, 1)[:2] == (1100, 805)
    assert ewb_pin_geometry(g_and, 2)[:2] == (1160, 815)

    ic555 = s.add_component("555", ref_id="U2", x=1200, y=800)
    assert ewb_pin_geometry(ic555, 0)[:2] == (1200, 845)
    assert ewb_pin_geometry(ic555, 7)[:2] == (1290, 845)


def test_mcp_template_tools_end_to_end(tmp_path: pathlib.Path) -> None:
    cfg = WineConfig(ewb_dir=tmp_path / "missing_ewb", wineprefix=tmp_path / "pfx")
    mcp, _rt = create_server(cfg)

    async def _run() -> None:
        r_list = await mcp.call_tool("list_templates", {})
        sc = getattr(r_list, "structured_content", None)
        items = sc.get("result", sc) if isinstance(sc, dict) else sc
        assert len(items) == 6

        r_create = await mcp.call_tool(
            "create_from_template",
            {"template_id": "rlc_bandpass", "params": {"r": "50", "l": "10mH", "c": "1uF"}},
        )
        sc2 = getattr(r_create, "structured_content", None)
        data = sc2.get("result", sc2) if isinstance(sc2, dict) and set(sc2.keys()) == {"result"} else sc2
        assert data["valid"] is True
        assert data["element_count"] == 9

    asyncio.run(_run())
