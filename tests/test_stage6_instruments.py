"""Tests for Stage 6: Floating instrument windows (`InstPos`), `InstSettings` codecs, and dialog cropping."""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

from ewb_mcp.codec import decode_ewb_file
from ewb_mcp.ewb_tree import parse_ewb_tree
from ewb_mcp.gui_controller import crop_ewb_screenshot, detect_floating_instrument_boxes
from ewb_mcp.instruments import (
    decode_all_inst_settings,
    read_inst_windows,
)
from ewb_mcp.session import SessionManager, load_session_from_ewb


EWB512_DIR = pathlib.Path("/home/vinio666/Projects/EWB512")


def test_real_60notch_instpos_and_settings_decoding() -> None:
    p = next(EWB512_DIR.rglob("60notch.ewb"), None)
    if p is None:
        pytest.skip("60notch.ewb not present")
    tree = parse_ewb_tree(decode_ewb_file(p, verify_crc=False).body)
    wins = read_inst_windows(tree)
    assert wins["bode_plotter"].visible is True
    assert (wins["bode_plotter"].x, wins["bode_plotter"].y) == (29, 25)
    assert wins["oscilloscope"].visible is True
    assert (wins["oscilloscope"].x, wins["oscilloscope"].y) == (152, 0)
    assert wins["multimeter"].visible is False

    settings = decode_all_inst_settings(tree)
    assert settings["bode_plotter"]["mode"] == "magnitude"
    assert settings["bode_plotter"]["freq_start_hz"] == pytest.approx(10.0)
    assert settings["bode_plotter"]["freq_stop_hz"] == pytest.approx(50e3)
    assert settings["bode_plotter"]["db_min"] == -40
    assert settings["bode_plotter"]["db_max"] == 0
    assert settings["oscilloscope"]["timebase_s_per_div"] == pytest.approx(0.02)
    assert settings["oscilloscope"]["ch_a_scale_v_per_div"] == pytest.approx(0.1)


def test_configure_all_four_core_instruments_and_ewb_roundtrip(tmp_path: pathlib.Path) -> None:
    sm = SessionManager()
    s = sm.create_session(name="inst_rt")
    s.add_instrument("oscilloscope", ref_id="Scope1")
    s.add_instrument("bode_plotter", ref_id="Bode1")
    s.add_instrument("multimeter", ref_id="MM1")
    s.add_instrument("function_generator", ref_id="FG1")

    osc = s.configure_oscilloscope(
        timebase="200us/div",
        x_pos=0.5,
        display_mode="Y/T",
        trigger_source="A",
        trigger_level=1.25,
        trigger_edge="falling",
        ch_a_scale="2V/div",
        ch_a_y_pos=-1.0,
        ch_a_coupling="AC",
        ch_b_scale="500mV",
        ch_b_y_pos=1.5,
        ch_b_coupling="DC",
        expanded=True,
    )
    assert osc["timebase_s_per_div"] == pytest.approx(2e-4)
    assert osc["trigger_source"] == "A"
    assert osc["trigger_edge"] == "falling"
    assert osc["ch_a_scale_v_per_div"] == pytest.approx(2.0)
    assert osc["ch_a_coupling"] == "AC"
    assert osc["ch_b_scale_v_per_div"] == pytest.approx(0.5)
    assert osc["expanded"] is True

    bode = s.configure_bode_plotter(
        mode="phase",
        vertical_scale="lin",
        horizontal_scale="log",
        freq_start="20Hz",
        freq_stop="100kHz",
        db_min=-60,
        db_max=20,
        phase_min=-180,
        phase_max=180,
    )
    assert bode["mode"] == "phase"
    assert bode["vertical_scale"] == "lin"
    assert bode["freq_start_hz"] == pytest.approx(20.0)
    assert bode["freq_stop_hz"] == pytest.approx(100e3)
    assert bode["db_min"] == -60 and bode["db_max"] == 20
    assert bode["phase_min_deg"] == -180 and bode["phase_max_deg"] == 180

    mm = s.configure_multimeter(mode="A", input_type="AC")
    assert mm["mode"] == "A" and mm["input_type"] == "AC"

    fg = s.configure_funcgen(
        waveform="square",
        frequency="2.5kHz",
        duty_cycle=30,
        amplitude="500mV",
        offset="100mV",
    )
    assert fg["waveform"] == "square"
    assert fg["frequency_hz"] == pytest.approx(2500.0)
    assert fg["duty_cycle_pct"] == pytest.approx(30.0)
    assert fg["amplitude_v"] == pytest.approx(0.5)
    assert fg["offset_v"] == pytest.approx(0.1)

    # Open floating windows, arrange cleanly, save .ewb, and reload
    s.open_instrument_window("Scope1", placement="right")
    s.open_instrument_window("MM1", placement="right")
    arranged = s.arrange_instrument_windows(placement="bottom", gap=16)
    assert len(arranged) == 2
    assert all(w["visible"] is True and w["y"] >= 110 for w in arranged)

    out_ewb = tmp_path / "inst_rt.ewb"
    s.save(out_ewb, encryption_type=2)

    reloaded = load_session_from_ewb(out_ewb, session_id="reloaded")
    info = reloaded.get_instrument_windows()
    assert info["windows"]["oscilloscope"]["visible"] is True
    assert info["windows"]["oscilloscope"]["expanded"] is True
    assert info["windows"]["multimeter"]["visible"] is True
    assert info["windows"]["bode_plotter"]["visible"] is False
    assert info["settings"]["oscilloscope"]["timebase_s_per_div"] == pytest.approx(2e-4)
    assert info["settings"]["bode_plotter"]["mode"] == "phase"
    assert info["settings"]["multimeter"]["mode"] == "A"
    assert info["settings"]["function_generator"]["waveform"] == "square"

    # Closing window persists hidden=1
    reloaded.close_instrument_window("oscilloscope")
    out_ewb2 = tmp_path / "inst_rt2.ewb"
    reloaded.save(out_ewb2, encryption_type=2)
    reloaded2 = load_session_from_ewb(out_ewb2, session_id="reloaded2")
    assert reloaded2.get_instrument_windows()["windows"]["oscilloscope"]["visible"] is False


def test_detect_and_crop_floating_instrument_dialog(tmp_path: pathlib.Path) -> None:
    magick = shutil.which("magick") or shutil.which("convert")
    if not magick:
        pytest.skip("ImageMagick not installed")

    # Synthesize a 1280x960 EWB frame containing a realistic Win98 floating dialog at (200, 300)..(689, 486)
    img = tmp_path / "ewb_with_dialog.png"
    subprocess.run(
        [
            magick,
            "-size", "1280x960", "xc:white",
            # Top EWB chrome bar
            "-fill", "#0078d7", "-draw", "rectangle 0,90 1279,116",
            # Floating Win98 dialog outer 3D bevel + shadow
            "-fill", "rgb(227,227,227)", "-draw", "rectangle 200,300 689,486",
            "-fill", "rgb(255,255,255)", "-draw", "rectangle 201,301 688,485",
            "-fill", "rgb(245,245,245)", "-draw", "rectangle 202,302 687,484",
            # Dialog body
            "-fill", "rgb(192,192,192)", "-draw", "rectangle 203,328 686,483",
            # Inactive Win98 titlebar (25px tall: y=303..327)
            "-fill", "rgb(128,128,128)", "-draw", "rectangle 203,303 686,327",
            # Bottom outer shadow line (y=485 bevel + y=486 dark shadow)
            "-fill", "rgb(166,166,166)", "-draw", "line 200,485 689,485",
            "-fill", "rgb(106,106,106)", "-draw", "line 200,486 689,486",
            str(img),
        ],
        check=True,
    )

    boxes = detect_floating_instrument_boxes(img)
    assert len(boxes) == 1
    x0, y0, x1, y1 = boxes[0]
    assert abs(x0 - 200) <= 2
    assert abs(y0 - 300) <= 2
    assert abs(x1 - 689) <= 2
    assert abs(y1 - 486) <= 2

    cropped = tmp_path / "inst_cropped.png"
    shutil.copy2(img, cropped)
    crop_ewb_screenshot(cropped, crop="instrument", padding=4, border=1)

    id_cmd = [magick, "identify", "-format", "%w %h", str(cropped)] if magick.endswith("magick") else ["identify", "-format", "%w %h", str(cropped)]
    w, h = map(int, subprocess.check_output(id_cmd, text=True).strip().split())
    # Expected ~490 + 10 = 500 wide, ~187 + 10 = 197 tall
    assert 485 <= w <= 515
    assert 185 <= h <= 210
