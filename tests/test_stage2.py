"""Comprehensive tests for Stage 2: EWBTree, Catalog, SessionManager, SPICE bridge, SVG renderer."""

from __future__ import annotations

import pathlib

import pytest

from ewb_mcp.catalog import (
    ModelsCatalog,
    list_catalog,
    list_example_circuits,
    parse_eng_value,
    resolve_spec,
)
from ewb_mcp.codec import decode_ewb_file
from ewb_mcp.ewb_tree import parse_ewb_tree
from ewb_mcp.renderer import render_preview, render_svg
from ewb_mcp.session import SessionManager, load_session_from_ewb
from ewb_mcp.spice import export_spice, import_spice

EWB512_DIR = pathlib.Path("/home/vinio666/Projects/EWB512")


def test_parse_eng_value_and_catalog() -> None:
    assert parse_eng_value("4.7k") == pytest.approx(4700.0)
    assert parse_eng_value("10uF") == pytest.approx(10e-6)
    assert parse_eng_value("100mH") == pytest.approx(0.1)
    assert parse_eng_value("1.5Meg") == pytest.approx(1.5e6)
    assert parse_eng_value("50Hz") == pytest.approx(50.0)

    r_spec = resolve_spec("R")
    assert r_spec.type_id == "resistor" and r_spec.part_num == 1
    assert resolve_spec("scope").type_id == "oscilloscope"
    assert resolve_spec("555").ext_name == "ANALOG:555"
    assert resolve_spec("nand2").ext_name == "DIGITAL:Nand2"
    assert len(list_catalog()) >= 35


@pytest.mark.skipif(not EWB512_DIR.exists(), reason="EWB512 not present")
def test_ewb_tree_roundtrip_all_102_samples() -> None:
    files = sorted(list(EWB512_DIR.rglob("*.ewb")) + list(EWB512_DIR.rglob("*.EWB")))
    assert len(files) >= 100
    for path in files:
        body = decode_ewb_file(path, verify_crc=True).body
        tree = parse_ewb_tree(body)
        tree2 = parse_ewb_tree(tree.serialize())
        assert tree == tree2, f"AST round-trip mismatch in {path}"


@pytest.mark.skipif(not (EWB512_DIR / "MODELS").exists(), reason="EWB512 MODELS not present")
def test_models_catalog_and_circuits_index() -> None:
    mc = ModelsCatalog(EWB512_DIR)
    cats = mc.categories()
    assert "BJT_NPN" in cats and "DIODE" in cats and "OPAMP_5T" in cats

    bjt = mc.get_model("2n:2N2222A")
    assert bjt is not None
    assert ".MODEL" in bjt.definition.upper()

    hits = mc.search("1N400")
    assert len(hits) >= 1

    examples = list_example_circuits(EWB512_DIR, query="filter")
    assert len(examples) >= 1


def test_step_by_step_rc_filter_session_save_spice_svg(tmp_path: pathlib.Path) -> None:
    mgr = SessionManager()
    sess = mgr.create_session(name="rc_lowpass", description="1kHz RC low-pass filter")

    sess.add_component("ac_voltage", ref_id="V1", value="5V", freq="1kHz", x=900, y=700)
    sess.add_component("resistor", ref_id="R1", value="1.59k", x=1060, y=640)
    sess.add_component("capacitor", ref_id="C1", value="100nF", x=1180, y=700, rotation=1)
    sess.add_component("ground", ref_id="GND1", x=900, y=780)
    sess.add_instrument("oscilloscope", ref_id="Scope1", x=1260, y=540)
    sess.configure_instrument("Scope1", {"TimeBase": 0.0005, "ChAScale": 2.0})

    sess.connect_pins("V1", "+", "R1", "1")
    sess.connect_pins("R1", "2", "C1", "1")
    sess.connect_pins("C1", "2", "V1", "-")
    sess.connect_pins("V1", "-", "GND1", "gnd")
    sess.connect_pins("R1", "2", "Scope1", "A")
    sess.connect_pins("GND1", "gnd", "Scope1", "G")

    issues = sess.validate()
    errors = [i for i in issues if i.severity == "error"]
    assert errors == []

    # Save native .ewb (EncryptionType 2) and re-open cleanly
    out_ewb = tmp_path / "rc_lowpass.ewb"
    sess.save(out_ewb, encryption_type=2)
    reopened = load_session_from_ewb(out_ewb)
    assert len(reopened.elements) == 5
    assert len(reopened.wires) == 6
    assert reopened.get_element("R1").primary_si_value() == pytest.approx(1590.0)
    assert reopened.get_element("C1").primary_si_value() == pytest.approx(100e-9)

    # Export SPICE netlist
    sp = export_spice(sess)
    netlist = sp["netlist"]
    assert "R1 " in netlist
    assert "C1 " in netlist
    assert "SIN(" in netlist
    assert ".END" in netlist
    assert len(sp["probes"]) == 1 and sp["probes"][0]["kind"] == "oscilloscope"

    # Render SVG preview
    svg_path = render_preview(sess, tmp_path / "rc_lowpass.svg", show_nets=True)
    svg = svg_path.read_text(encoding="utf-8")
    assert "<svg" in svg and "R1" in svg and "C1" in svg and "Oscilloscope" in svg


def test_validation_catches_missing_ground_and_shorted_source() -> None:
    mgr = SessionManager()
    sess = mgr.create_session("broken")
    sess.add_component("dc_voltage", ref_id="V1", value="10V")
    sess.add_component("resistor", ref_id="R1", value="1k")
    sess.connect_pins("V1", "+", "V1", "-")

    codes = {i.code for i in sess.validate()}
    assert "MISSING_GROUND" in codes
    assert "SHORTED_VOLTAGE_SOURCE" in codes
    assert "DISCONNECTED_ELEMENT" in codes


def test_spice_import_and_digital_session_roundtrip(tmp_path: pathlib.Path) -> None:
    cir = """* Voltage Divider + BJT Switch
V1 in 0 DC 12
R1 in mid 10k
R2 mid 0 10k
D1 mid out 1N4148
R3 out 0 1k
.MODEL 1N4148 D (IS=2.52e-9 N=1.75)
.END
"""
    mgr = SessionManager()
    sess = import_spice(cir, manager=mgr, name="divider_diode")
    assert len(sess.elements) == 6  # V1, R1, R2, D1, R3, GND1
    assert not any(i.severity == "error" for i in sess.validate())

    exported = export_spice(sess)["netlist"]
    assert "1N4148" in exported
    assert "R1" in exported and "R2" in exported and "D1" in exported

    # Also test digital gate session -> .ewb + SVG
    dig = mgr.create_session("digital_nand")
    dig.add_component("vcc", ref_id="VCC1")
    dig.add_component("nand2", ref_id="U1")
    dig.add_component("probe", ref_id="X1")
    dig.connect_pins("VCC1", "vcc", "U1", "A")
    dig.connect_pins("VCC1", "vcc", "U1", "B")
    dig.connect_pins("U1", "Y", "X1", "in")
    dig.save(tmp_path / "digital_nand.ewb", encryption_type=2)
    svg = render_svg(dig)
    assert "U1" in svg and "X1" in svg


@pytest.mark.skipif(not (EWB512_DIR / "toe1.ewb").exists(), reason="toe1.ewb not present")
def test_open_real_toe1_ewb_edit_export_and_render(tmp_path: pathlib.Path) -> None:
    sess = load_session_from_ewb(EWB512_DIR / "toe1.ewb")
    assert len(sess.elements) >= 10
    assert len(sess.wires) >= 10

    # Modify a resistor value and verify update persists across save/reload
    r1 = sess.get_element("R1")
    sess.set_value("R1", "4.7k")
    assert r1.primary_si_value() == pytest.approx(4700.0)

    out_path = tmp_path / "toe1_modified.ewb"
    sess.save(out_path, encryption_type=2)
    reloaded = load_session_from_ewb(out_path)
    assert reloaded.get_element("R1").primary_si_value() == pytest.approx(4700.0)

    # Export SPICE & render SVG of real university TOE circuit
    sp = export_spice(sess)
    assert "R1" in sp["netlist"] and "V1" in sp["netlist"]
    svg = render_svg(sess)
    assert "<svg" in svg and "R1" in svg
