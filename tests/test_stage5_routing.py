"""Tests for exact EWB 5.12 pin geometry, orthogonal wire routing, display modes, and screenshot cropping."""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

from ewb_mcp.catalog import HENRY_SCALE
from ewb_mcp.gui_controller import crop_ewb_screenshot
from ewb_mcp.router import DIR_DOWN, DIR_LEFT, DIR_RIGHT, DIR_UP, ewb_pin_geometry
from ewb_mcp.session import SessionManager, load_session_from_ewb


def test_henry_scale_matches_ewb512() -> None:
    # Verified against EWB 5.12 live display & 2M-OSCIL.EWB / choke.ewb
    val, unit = HENRY_SCALE.from_si(120e-6)
    assert val == pytest.approx(120.0) and unit == 0  # uH
    val, unit = HENRY_SCALE.from_si(10e-3)
    assert val == pytest.approx(10.0) and unit == 1   # mH
    val, unit = HENRY_SCALE.from_si(5.0)
    assert val == pytest.approx(5.0) and unit == 2    # H


def test_router_align_pin_straight_wires_and_display_defaults(tmp_path: pathlib.Path) -> None:
    mgr = SessionManager()
    s = mgr.create_session("clean_layout")
    # Default: zoom 100%, values+models on (Mode=16), RefIDs off
    tree0 = s.to_ewb_tree()
    assert tree0.get_block("CircuitHeader").get_value("ZoomFactor") == 100
    assert tree0.get_block("Circuit").get_block("Preferences").get_value("Mode") == 16
    assert tree0.get_block("Circuit").get_block("Preferences").get_block("Wiring").get_value("Reroute") == 0

    c1 = s.add_component("connector", ref_id="C_TOP", x=1000, y=900)
    r1 = s.add_component("resistor", ref_id="R1", value="4k", x=0, y=0, rotation=7)
    cx, cy, _ = ewb_pin_geometry(c1, 3)  # bottom pin of connector
    s.align_pin("R1", "1", cx, cy - 30)  # top pin of R1 directly 30px below C_TOP bottom

    w = s.connect_pins("C_TOP", "down", "R1", "1")
    # Must be a single straight vertical segment DOWN (dir=8, len=30) with zero loops!
    assert w.segs == [(DIR_DOWN, 30)]

    # Verify save preserves ModelName R "" on R1 so EWB displays "4 kOhm"
    out = s.save(tmp_path / "aligned.ewb", auto_center=False)
    reopened = load_session_from_ewb(out)
    r_blk = reopened.get_element("R1").raw_block
    assert r_blk is not None and r_blk.get_field("ModelName") is not None


def test_router_waypoints_and_perimeter_routes() -> None:
    mgr = SessionManager()
    s = mgr.create_session("routes")
    s.add_component("resistor", ref_id="R1", value="1k", x=1000, y=900, rotation=0)
    s.add_component("resistor", ref_id="R2", value="2k", x=1000, y=800, rotation=0)
    w_left = s.connect_pins("R1", "1", "R2", "1", route="left")
    dirs = [d for d, _ in w_left.segs]
    assert dirs[0] == DIR_LEFT and DIR_DOWN in dirs and dirs[-1] == DIR_RIGHT

    w_wp = s.connect_pins("R1", "2", "R2", "2", waypoints=[(1120, 905), (1120, 805)])
    assert sum(l for d, l in w_wp.segs if d == DIR_RIGHT) >= 50
    assert any(d == DIR_DOWN for d, _ in w_wp.segs)


@pytest.mark.skipif(not (shutil.which("magick") or shutil.which("convert")), reason="ImageMagick not installed")
def test_crop_ewb_screenshot_removes_ui_chrome(tmp_path: pathlib.Path) -> None:
    magick = shutil.which("magick") or shutil.which("convert")
    assert magick
    img = tmp_path / "fake_ewb.png"
    # Synthetic 1280x960 EWB window: gray top toolbar, gray bottom bar, white canvas, small black circuit rect
    subprocess.run(
        [
            magick,
            "-size",
            "1280x960",
            "xc:white",
            "-fill",
            "#808080",
            "-draw",
            "rectangle 0,0 1280,115",
            "-draw",
            "rectangle 0,880 1280,960",
            "-fill",
            "black",
            "-draw",
            "rectangle 300,300 500,450",
            str(img),
        ],
        check=True,
    )
    crop_ewb_screenshot(img, crop="circuit", padding=20, border=1)
    id_cmd = [magick, "identify", "-format", "%w %h", str(img)] if magick.endswith("magick") else ["identify", "-format", "%w %h", str(img)]
    w, h = map(int, subprocess.check_output(id_cmd, text=True).strip().split())
    # Original black box is 201x151 + 2*20 padding + 2*1 border -> ~243x193 (way smaller than 1280x960!)
    assert 220 <= w <= 260 and 170 <= h <= 210
