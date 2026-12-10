"""Tests for Stage 8: 1-call build_circuit, layout validation, Circuit.Models embedding, Pillow PNG fallback, MCP ImageContent, and Wine Oscilloscope readout overlay."""

from __future__ import annotations

import asyncio
import pathlib
import shutil

import pytest
from PIL import Image, ImageDraw

from ewb_mcp import gui_controller, plotter, renderer
from ewb_mcp.catalog import ModelsCatalog
from ewb_mcp.codec import decode_ewb_file
from ewb_mcp.ewb_tree import parse_ewb_tree
from ewb_mcp.server import create_server
from ewb_mcp.session import SessionManager
from ewb_mcp.simulator import simulate_ac
from ewb_mcp.wine_launcher import WineConfig


EWB512_DIR = pathlib.Path("/home/vinio666/Projects/EWB512")


def test_layout_validation_catches_rot1_dup_conn_and_overlap() -> None:
    sm = SessionManager()
    s = sm.create_session(name="layout_bad")
    s.add_component("dc_voltage", ref_id="V1", value="5V", x=900, y=800)
    # Intentionally use rotation=1 on vertical resistor AND overlap R2 with R1
    s.add_component("resistor", ref_id="R1", value="1k", x=1000, y=800, rotation=1)
    s.add_component("resistor", ref_id="R2", value="2k", x=1005, y=802, rotation=7)
    s.add_component("connector", ref_id="J1", x=960, y=800)
    s.add_component("ground", ref_id="GND1", x=900, y=700)

    # Wire TWO branches into the SAME directional pin J1.up while left/right/down are free
    s.connect_pins("V1", "+", "J1", "up")
    s.connect_pins("R1", "1", "J1", "up")
    s.connect_pins("V1", "-", "GND1", "gnd")

    codes = {i.code for i in s.validate()}
    assert "ROTATION_1_VERTICAL_PASSIVE" in codes
    assert "DUPLICATE_CONNECTOR_PIN" in codes
    assert "OVERLAPPING_ELEMENTS" in codes


@pytest.mark.skipif(not (EWB512_DIR / "MODELS").is_dir(), reason="EWB512 MODELS/ not present")
def test_auto_embed_circuit_models_in_saved_ewb(tmp_path: pathlib.Path) -> None:
    models = ModelsCatalog(EWB512_DIR)
    rec = models.get_ewb_model_record("2N2222A", part_num=5)
    assert rec is not None
    qual, p_num, params = rec
    assert qual == "2n:2N2222A"
    assert p_num == 5
    assert len(params) == 41
    assert params[0] == pytest.approx(1.16e-14)
    assert params[1] == pytest.approx(200.0)

    sm = SessionManager()
    s = sm.create_session(name="bjt_embed")
    s.add_component("bjt_npn", ref_id="Q1", model="2N2222A", x=1050, y=800)
    s.add_component("diode", ref_id="D1", model="D1N4002", x=950, y=800)
    s.add_component("ground", ref_id="GND1", x=1050, y=700)

    out_ewb = tmp_path / "embedded_models.ewb"
    s.save(out_ewb, encryption_type=2, models_catalog=models)

    tree = parse_ewb_tree(decode_ewb_file(out_ewb, verify_crc=True).body)
    circ = tree.get_block("Circuit")
    assert circ is not None
    models_blk = circ.get_block("Models")
    assert models_blk is not None
    embedded_names = {str(mb.get_value("Name")) for mb in models_blk.blocks("Model")}
    assert "2n:2N2222A" in embedded_names
    assert any("D1N4002" in n for n in embedded_names)

    # Comp.ModelName must match the qualified embedded Model.Name
    elems = circ.get_block("Elements")
    assert elems is not None
    comp_models = [str(cb.get_value("ModelName")) for cb in elems.blocks("Comp")]
    assert "2n:2N2222A" in comp_models


def test_pillow_svg_to_png_fallback_without_rsvg_or_magick(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    sm = SessionManager()
    s = sm.create_session(name="pil_png")
    s.add_component("ac_voltage", ref_id="V1", value="1V", freq="1kHz", x=900, y=800)
    s.add_component("resistor", ref_id="R1", value="1.5915k", x=1020, y=820, rotation=0)
    s.add_component("capacitor", ref_id="C1", value="100nF", x=1120, y=760, rotation=7)
    s.add_component("ground", ref_id="GND1", x=1120, y=680)
    s.connect_pins("V1", "+", "R1", "1")
    s.connect_pins("R1", "2", "C1", "1")
    s.connect_pins("C1", "2", "GND1", "gnd")
    s.connect_pins("V1", "-", "GND1", "gnd")

    prev_png = tmp_path / "preview.png"
    renderer.render_preview(s, prev_png, show_nets=True)
    assert prev_png.exists() and prev_png.stat().st_size > 500
    with Image.open(prev_png) as im:
        assert im.format == "PNG" and im.width >= 100 and im.height >= 100

    ac = simulate_ac(s, start_hz=10, stop_hz=1e5, output_node="2", input_node="1", engine="mna")
    bode_png = tmp_path / "bode.png"
    plotter.plot_bode(ac, bode_png, title="Pillow Fallback Bode")
    assert bode_png.exists() and bode_png.stat().st_size > 1000
    with Image.open(bode_png) as im:
        assert im.format == "PNG" and im.width == 780 and im.height == 520


def test_build_circuit_one_call_and_inline_image_content(tmp_path: pathlib.Path) -> None:
    cfg = WineConfig(ewb_dir=EWB512_DIR, wineprefix=tmp_path / "pfx")
    mcp, _rt = create_server(cfg)

    async def _run() -> None:
        res = await mcp.call_tool(
            "build_circuit",
            {
                "name": "batch_rc",
                "display_options": {"zoom": 100, "show_values": True, "show_labels": False},
                "elements": [
                    {"type": "ac_voltage", "ref_id": "V1", "value": "1V", "freq": "1kHz", "x": 920, "y": 800},
                    {"type": "resistor", "ref_id": "R1", "value": "1k", "x": 1020, "y": 840, "rotation": 0},
                    {"type": "capacitor", "ref_id": "C1", "value": "100nF", "x": 1120, "y": 760, "rotation": 7},
                    {"type": "ground", "ref_id": "GND1", "x": 1120, "y": 680},
                    {"type": "oscilloscope", "ref_id": "Scope1", "x": 1220, "y": 900},
                ],
                "aligns": [
                    {"ref_id": "C1", "pin": "1", "target_x": 1120, "target_y": 845, "rotation": 7},
                ],
                "wires": [
                    {"from_ref": "V1", "from_pin": "+", "to_ref": "R1", "to_pin": "1"},
                    {"from_ref": "R1", "from_pin": "2", "to_ref": "C1", "to_pin": "1"},
                    {"from_ref": "C1", "from_pin": "2", "to_ref": "GND1", "to_pin": "gnd"},
                    {"from_ref": "V1", "from_pin": "-", "to_ref": "GND1", "to_pin": "gnd"},
                ],
                "instrument_configs": {
                    "oscilloscope": {"timebase": "200us", "ch_a_scale": "5V"},
                },
                "open_windows": ["oscilloscope"],
            },
        )
        sc = getattr(res, "structured_content", None)
        data = sc.get("result", sc) if isinstance(sc, dict) and set(sc.keys()) == {"result"} else sc
        assert data["element_count"] == 5
        assert data["wire_count"] == 4
        assert data["valid"] is True
        sid = data["session_id"]

        # return_image=False (default) -> text only
        r_no_img = await mcp.call_tool(
            "render_preview",
            {"session_id": sid, "output_path": str(tmp_path / "p1.png"), "format": "png"},
        )
        assert [c.type for c in r_no_img.content] == ["text"]

        # return_image=True -> text + inline MCP ImageContent
        r_with_img = await mcp.call_tool(
            "render_preview",
            {"session_id": sid, "output_path": str(tmp_path / "p2.png"), "format": "png", "return_image": True},
        )
        assert [c.type for c in r_with_img.content] == ["text", "image"]
        mime = getattr(r_with_img.content[1], "mime_type", getattr(r_with_img.content[1], "mimeType", None))
        assert mime == "image/png"
        assert len(r_with_img.content[1].data) > 100

    asyncio.run(_run())


def test_wine_oscilloscope_blank_textbox_overlay(tmp_path: pathlib.Path) -> None:
    # Synthesize a 490x187 compact Oscilloscope dialog inside a 1280x960 frame with blank white boxes
    img = Image.new("RGB", (1280, 960), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    bx0, by0 = 200, 300
    draw.rectangle([bx0, by0, bx0 + 489, by0 + 186], fill=(192, 192, 192))
    # Draw the 7 blank white spin-edit boxes
    for rx0, ry0, rx1, ry1 in (
        (240, 68, 337, 79),
        (290, 83, 337, 94),
        (404, 83, 451, 94),
        (240, 130, 337, 141),
        (290, 145, 337, 156),
        (364, 130, 461, 141),
        (414, 145, 461, 156),
    ):
        draw.rectangle([bx0 + rx0, by0 + ry0, bx0 + rx1, by0 + ry1], fill=(255, 255, 255))

    osc_settings = {
        "timebase": "200 us/div",
        "x_pos": 0.0,
        "trigger_level": 0.0,
        "ch_a_scale": "5 V/div",
        "ch_a_y_pos": 0.0,
        "ch_b_scale": "2 V/div",
        "ch_b_y_pos": 0.0,
    }
    gui_controller._fill_blank_wine_oscilloscope_textboxes(
        img, [(bx0, by0, bx0 + 489, by0 + 186)], osc_settings
    )

    # Verify dark text pixels were drawn inside Time base box (240..337, 68..79)
    px = img.load()
    dark = sum(
        1
        for yy in range(by0 + 69, by0 + 79)
        for xx in range(bx0 + 241, bx0 + 336)
        if px[xx, yy][0] < 100
    )
    assert dark > 20
