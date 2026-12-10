"""Parameterized, cleanly routed classic EWB 5.12 circuit templates.

Every template uses verified EWB 5.12 Cartesian coordinates (`+Y` UP), `rotation=7` for vertical
passives, clean `connector` (`CONN`) junctions (no duplicate directional pins), and passes
`validate_circuit()` with zero errors and zero layout warnings.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable

from ewb_mcp.session import CircuitSession, SessionManager


@dataclasses.dataclass(frozen=True)
class TemplateSpec:
    template_id: str
    title: str
    category: str
    description: str
    default_params: dict[str, str]
    builder: Callable[[CircuitSession, dict[str, str], bool], None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "title": self.title,
            "category": self.category,
            "description": self.description,
            "default_params": dict(self.default_params),
        }


def _build_rc_lowpass(s: CircuitSession, p: dict[str, str], open_windows: bool) -> None:
    s.add_component("ac_voltage", ref_id="V1", value=p["vin"], freq=p["freq"], x=900, y=795)
    s.add_component("connector", ref_id="J_in", x=965, y=855)
    s.add_component("resistor", ref_id="R1", value=p["r"], x=1010, y=855, rotation=0)
    s.add_component("connector", ref_id="J_out", x=1115, y=855)
    s.add_component("capacitor", ref_id="C1", value=p["c"], x=1100, y=790, rotation=7)
    s.add_component("connector", ref_id="J_gnd", x=1115, y=725)
    s.add_component("ground", ref_id="GND1", x=1100, y=675)
    s.add_instrument("bode_plotter", ref_id="Bode1", x=1210, y=930)

    s.align_pin("R1", "1", 1015, 860, rotation=0)
    s.align_pin("J_out", "left", 1115, 860)
    s.align_pin("C1", "1", 1120, 825, rotation=7)
    s.align_pin("J_gnd", "up", 1120, 735)
    s.align_pin("GND1", "gnd", 1120, 710)

    s.connect_pins("V1", "+", "J_in", "left", route="vh")
    s.connect_pins("J_in", "right", "R1", "1", route="hv")
    s.connect_pins("R1", "2", "J_out", "left", route="hv")
    s.connect_pins("J_out", "down", "C1", "1", route="vh")
    s.connect_pins("C1", "2", "J_gnd", "up", route="vh")
    s.connect_pins("J_gnd", "down", "GND1", "gnd", route="vh")
    s.connect_pins("V1", "-", "J_gnd", "left", waypoints=[[920, 730]])
    s.connect_pins("J_in", "up", "Bode1", "IN+", waypoints=[[970, 908], [1238, 908]])
    s.connect_pins("J_out", "up", "Bode1", "OUT+", waypoints=[[1120, 892], [1256, 892]])
    s.connect_pins("Bode1", "IN-", "Bode1", "OUT-", waypoints=[[1244, 916], [1262, 916]])
    s.connect_pins("Bode1", "OUT-", "J_gnd", "right", waypoints=[[1262, 730]])

    s.configure_bode_plotter(mode="magnitude", freq_start="10Hz", freq_stop="1MHz", db_min=-40, db_max=10)
    if open_windows:
        s.open_instrument_window("Bode1", placement="right")


def _build_rlc_bandpass(s: CircuitSession, p: dict[str, str], open_windows: bool) -> None:
    s.add_component("ac_voltage", ref_id="V1", value=p["vin"], freq=p["freq"], x=900, y=795)
    s.add_component("connector", ref_id="J_in", x=965, y=855)
    s.add_component("inductor", ref_id="L1", value=p["l"], x=1005, y=865, rotation=0)
    s.add_component("capacitor", ref_id="C1", value=p["c"], x=1100, y=845, rotation=0)
    s.add_component("connector", ref_id="J_out", x=1175, y=855)
    s.add_component("resistor", ref_id="R1", value=p["r"], x=1170, y=760, rotation=7)
    s.add_component("connector", ref_id="J_gnd", x=1175, y=710)
    s.add_component("ground", ref_id="GND1", x=1160, y=660)
    s.add_instrument("bode_plotter", ref_id="Bode1", x=1260, y=930)

    s.align_pin("L1", "1", 1005, 860, rotation=0)
    s.align_pin("C1", "1", 1095, 860, rotation=0)
    s.align_pin("J_out", "left", 1175, 860)
    s.align_pin("R1", "1", 1180, 825, rotation=7)
    s.align_pin("J_gnd", "up", 1180, 725)
    s.align_pin("GND1", "gnd", 1180, 700)

    s.connect_pins("V1", "+", "J_in", "left", route="vh")
    s.connect_pins("J_in", "right", "L1", "1", route="hv")
    s.connect_pins("L1", "2", "C1", "1", route="hv")
    s.connect_pins("C1", "2", "J_out", "left", route="hv")
    s.connect_pins("J_out", "down", "R1", "1", route="vh")
    s.connect_pins("R1", "2", "J_gnd", "up", route="vh")
    s.connect_pins("J_gnd", "down", "GND1", "gnd", route="vh")
    s.connect_pins("V1", "-", "J_gnd", "left", waypoints=[[920, 720]])
    s.connect_pins("J_in", "up", "Bode1", "IN+", waypoints=[[970, 910], [1288, 910]])
    s.connect_pins("J_out", "up", "Bode1", "OUT+", waypoints=[[1180, 895], [1306, 895]])
    s.connect_pins("Bode1", "IN-", "Bode1", "OUT-", waypoints=[[1294, 918], [1312, 918]])
    s.connect_pins("Bode1", "OUT-", "J_gnd", "right", waypoints=[[1312, 720]])

    s.configure_bode_plotter(mode="magnitude", freq_start="10Hz", freq_stop="100kHz", db_min=-40, db_max=10)
    if open_windows:
        s.open_instrument_window("Bode1", placement="right")


def _build_ce_amplifier(s: CircuitSession, p: dict[str, str], open_windows: bool) -> None:
    # Voltage-divider biased common-emitter BJT amplifier with AC coupling & emitter bypass
    s.add_component("ac_voltage", ref_id="Vin", value=p["vin"], freq=p["freq"], x=880, y=785)
    s.add_component("capacitor", ref_id="Cin", value=p["cin"], x=965, y=825, rotation=0)
    s.add_component("connector", ref_id="J_b", x=1040, y=835)
    s.add_component("resistor", ref_id="R1", value=p["r1"], x=1035, y=880, rotation=7)
    s.add_component("resistor", ref_id="R2", value=p["r2"], x=1035, y=730, rotation=7)
    s.add_component("connector", ref_id="J_vcc1", x=1040, y=960)
    s.add_component("bjt_npn", ref_id="Q1", model=p["model"], x=1120, y=815)
    s.add_component("connector", ref_id="J_c", x=1145, y=890)
    s.add_component("resistor", ref_id="Rc", value=p["rc"], x=1140, y=905, rotation=7)
    s.add_component("connector", ref_id="J_vcc2", x=1145, y=960)
    s.add_component("resistor", ref_id="Re", value=p["re"], x=1140, y=730, rotation=7)
    s.add_component("capacitor", ref_id="Cout", value=p["cout"], x=1215, y=880, rotation=0)
    s.add_component("connector", ref_id="J_out", x=1280, y=890)
    s.add_component("resistor", ref_id="RL", value=p["rl"], x=1275, y=760, rotation=7)
    s.add_component("dc_voltage", ref_id="Vcc", value=p["vcc"], x=1350, y=810)
    s.add_component("connector", ref_id="J_g1", x=1040, y=680)
    s.add_component("connector", ref_id="J_g2", x=1145, y=680)
    s.add_component("connector", ref_id="J_g3", x=1280, y=680)
    s.add_component("ground", ref_id="GND1", x=1130, y=625)
    s.add_instrument("oscilloscope", ref_id="Scope1", x=1255, y=985)

    # Align rails cleanly
    s.align_pin("Cin", "2", 1015, 840, rotation=0)
    s.align_pin("J_b", "left", 1040, 840)
    s.align_pin("R1", "2", 1045, 875, rotation=7)
    s.align_pin("J_vcc1", "down", 1045, 960)
    s.align_pin("R2", "1", 1045, 805, rotation=7)
    s.align_pin("J_g1", "up", 1045, 690)
    s.align_pin("Q1", "B", 1120, 840)
    s.align_pin("J_c", "down", 1150, 895)
    s.align_pin("Rc", "2", 1150, 905, rotation=7)
    s.align_pin("J_vcc2", "down", 1150, 960)
    s.align_pin("Re", "1", 1150, 790, rotation=7)
    s.align_pin("J_g2", "up", 1150, 690)
    s.align_pin("GND1", "gnd", 1150, 665)
    s.align_pin("Cout", "1", 1210, 895, rotation=0)
    s.align_pin("J_out", "left", 1280, 895)
    s.align_pin("RL", "1", 1285, 835, rotation=7)
    s.align_pin("J_g3", "up", 1285, 690)

    # Wires
    s.connect_pins("Vin", "+", "Cin", "1", route="vh")
    s.connect_pins("Cin", "2", "J_b", "left", route="hv")
    s.connect_pins("J_b", "up", "R1", "2", route="vh")
    s.connect_pins("R1", "1", "J_vcc1", "down", route="vh")
    s.connect_pins("J_b", "down", "R2", "1", route="vh")
    s.connect_pins("R2", "2", "J_g1", "up", route="vh")
    s.connect_pins("J_b", "right", "Q1", "B", route="hv")
    s.connect_pins("Q1", "C", "J_c", "down", route="vh")
    s.connect_pins("J_c", "up", "Rc", "2", route="vh")
    s.connect_pins("Rc", "1", "J_vcc2", "down", route="vh")
    s.connect_pins("J_vcc1", "right", "J_vcc2", "left", route="hv")
    s.connect_pins("J_vcc2", "right", "Vcc", "+", route="hv")
    s.connect_pins("Q1", "E", "Re", "1", route="vh")
    s.connect_pins("Re", "2", "J_g2", "up", route="vh")
    s.connect_pins("J_c", "right", "Cout", "1", route="hv")
    s.connect_pins("Cout", "2", "J_out", "left", route="hv")
    s.connect_pins("J_out", "down", "RL", "1", route="vh")
    s.connect_pins("RL", "2", "J_g3", "up", route="vh")
    s.connect_pins("Vin", "-", "J_g1", "left", waypoints=[[900, 685]])
    s.connect_pins("J_g1", "right", "J_g2", "left", route="hv")
    s.connect_pins("J_g2", "down", "GND1", "gnd", route="vh")
    s.connect_pins("J_g2", "right", "J_g3", "left", route="hv")
    s.connect_pins("Vcc", "-", "J_g3", "right", waypoints=[[1370, 685]])
    s.connect_pins("J_out", "up", "Scope1", "A", route="vh")

    s.configure_oscilloscope(timebase="200us", ch_a_scale="1V", ch_a_coupling="AC", ch_b_scale="1V", ch_b_coupling="AC")
    if open_windows:
        s.open_instrument_window("Scope1", placement="right")


def _build_colpitts_oscillator(s: CircuitSession, p: dict[str, str], open_windows: bool) -> None:
    # Classic LC Colpitts oscillator matching EWB 5.12 2M-OSCIL topology
    s.add_component("connector", ref_id="J_l", x=920, y=840)
    s.add_component("inductor", ref_id="L1", value=p["l"], x=960, y=850, rotation=0)
    s.add_component("connector", ref_id="J_b", x=1045, y=840)
    s.add_component("capacitor", ref_id="C1", value=p["c1"], x=905, y=770, rotation=7)
    s.add_component("capacitor", ref_id="C2", value=p["c2"], x=1030, y=770, rotation=7)
    s.add_component("resistor", ref_id="Rb", value=p["rb"], x=1010, y=915, rotation=0)
    s.add_component("bjt_npn", ref_id="Q1", model=p["model"], x=1120, y=820)
    s.add_component("connector", ref_id="J_c", x=1145, y=915)
    s.add_component("connector", ref_id="J_e", x=1145, y=735)
    s.add_component("connector", ref_id="J_c2", x=1045, y=735)
    s.add_component("resistor", ref_id="Re", value=p["re"], x=1140, y=655, rotation=7)
    s.add_component("connector", ref_id="J_g", x=1145, y=615)
    s.add_component("ground", ref_id="GND1", x=1130, y=565)
    s.add_component("dc_voltage", ref_id="Vcc", value=p["vcc"], x=1250, y=740)
    s.add_instrument("oscilloscope", ref_id="Scope1", x=1230, y=945)

    s.align_pin("L1", "1", 960, 845, rotation=0)
    s.align_pin("J_b", "left", 1045, 845)
    s.align_pin("C1", "1", 925, 810, rotation=7)
    s.align_pin("C2", "1", 1050, 810, rotation=7)
    s.align_pin("Q1", "B", 1120, 845)
    s.align_pin("J_c", "down", 1150, 915)
    s.align_pin("Rb", "2", 1110, 920, rotation=0)
    s.align_pin("J_e", "up", 1150, 745)
    s.align_pin("J_c2", "up", 1050, 745)
    s.align_pin("Re", "1", 1150, 715, rotation=7)
    s.align_pin("J_g", "up", 1150, 625)
    s.align_pin("GND1", "gnd", 1150, 600)

    s.connect_pins("J_l", "right", "L1", "1", route="hv")
    s.connect_pins("L1", "2", "J_b", "left", route="hv")
    s.connect_pins("J_b", "right", "Q1", "B", route="hv")
    s.connect_pins("J_l", "up", "Rb", "1", route="vh")
    s.connect_pins("Rb", "2", "J_c", "left", route="hv")
    s.connect_pins("Q1", "C", "J_c", "down", route="vh")
    s.connect_pins("J_c", "right", "Vcc", "+", route="hv")
    s.connect_pins("J_l", "down", "C1", "1", route="vh")
    s.connect_pins("C1", "2", "J_c2", "left", route="vh")
    s.connect_pins("J_b", "down", "C2", "1", route="vh")
    s.connect_pins("C2", "2", "J_c2", "up", route="vh")
    s.connect_pins("J_c2", "right", "J_e", "left", route="hv")
    s.connect_pins("Q1", "E", "J_e", "up", route="vh")
    s.connect_pins("J_e", "down", "Re", "1", route="vh")
    s.connect_pins("Re", "2", "J_g", "up", route="vh")
    s.connect_pins("J_g", "down", "GND1", "gnd", route="vh")
    s.connect_pins("Vcc", "-", "J_g", "right", waypoints=[[1270, 620]])
    s.connect_pins("J_e", "right", "Scope1", "A", waypoints=[[1205, 740], [1205, 920], [1258, 920]])

    s.configure_oscilloscope(timebase="200ns", ch_a_scale="2V", ch_a_coupling="DC", trigger_source="Auto")
    if open_windows:
        s.open_instrument_window("Scope1", placement="right")


def _build_opamp_inverting(s: CircuitSession, p: dict[str, str], open_windows: bool) -> None:
    s.add_component("ac_voltage", ref_id="Vin", value=p["vin"], freq=p["freq"], x=880, y=750)
    s.add_component("resistor", ref_id="Rin", value=p["rin"], x=960, y=805, rotation=0)
    s.add_component("connector", ref_id="J_inv", x=1050, y=805)
    s.add_component("resistor", ref_id="Rf", value=p["rf"], x=1085, y=885, rotation=0)
    s.add_component("opamp", ref_id="U1", x=1095, y=800)
    s.add_component("connector", ref_id="J_out", x=1195, y=815)
    s.add_component("connector", ref_id="J_gnd", x=1050, y=715)
    s.add_component("ground", ref_id="GND1", x=1035, y=660)
    s.add_instrument("oscilloscope", ref_id="Scope1", x=1225, y=935)

    s.align_pin("Rin", "2", 1030, 810, rotation=0)
    s.align_pin("J_inv", "left", 1050, 810)
    s.align_pin("U1", "-", 1095, 810)
    s.align_pin("J_out", "left", 1195, 820)
    s.align_pin("Rf", "1", 1085, 890, rotation=0)
    s.align_pin("J_gnd", "up", 1055, 725)
    s.align_pin("GND1", "gnd", 1055, 700)

    s.connect_pins("Vin", "+", "Rin", "1", route="vh")
    s.connect_pins("Rin", "2", "J_inv", "left", route="hv")
    s.connect_pins("J_inv", "right", "U1", "-", route="hv")
    s.connect_pins("J_inv", "up", "Rf", "1", route="vh")
    s.connect_pins("Rf", "2", "J_out", "up", route="hv")
    s.connect_pins("U1", "OUT", "J_out", "left", route="hv")
    s.connect_pins("U1", "+", "J_gnd", "right", waypoints=[[1075, 830], [1075, 720]])
    s.connect_pins("Vin", "-", "J_gnd", "left", waypoints=[[900, 720]])
    s.connect_pins("J_gnd", "down", "GND1", "gnd", route="vh")
    s.connect_pins("J_out", "right", "Scope1", "A", waypoints=[[1253, 820]])

    s.configure_oscilloscope(timebase="200us", ch_a_scale="5V", ch_a_coupling="DC")
    if open_windows:
        s.open_instrument_window("Scope1", placement="right")


def _build_bridge_rectifier(s: CircuitSession, p: dict[str, str], open_windows: bool) -> None:
    # Full-wave diode bridge + smoothing capacitor + load resistor
    s.add_component("ac_voltage", ref_id="Vac", value=p["vin"], freq=p["freq"], x=880, y=790)
    s.add_component("connector", ref_id="J_ac1", x=960, y=855)
    s.add_component("connector", ref_id="J_ac2", x=960, y=735)
    s.add_component("diode", ref_id="D1", model=p["diode_model"], x=1010, y=870, rotation=0)
    s.add_component("diode", ref_id="D2", model=p["diode_model"], x=1010, y=810, rotation=0)
    s.add_component("diode", ref_id="D3", model=p["diode_model"], x=1010, y=750, rotation=0)
    s.add_component("diode", ref_id="D4", model=p["diode_model"], x=1010, y=690, rotation=0)
    s.add_component("connector", ref_id="J_dc_p", x=1110, y=855)
    s.add_component("connector", ref_id="J_dc_n", x=1110, y=705)
    s.add_component("capacitor", ref_id="Cf", value=p["c_filt"], x=1155, y=760, rotation=7)
    s.add_component("connector", ref_id="J_out", x=1170, y=855)
    s.add_component("connector", ref_id="J_out_g", x=1170, y=705)
    s.add_component("resistor", ref_id="RL", value=p["rl"], x=1235, y=760, rotation=7)
    s.add_component("ground", ref_id="GND1", x=1155, y=650)
    s.add_instrument("oscilloscope", ref_id="Scope1", x=1225, y=935)

    s.align_pin("Cf", "1", 1175, 815, rotation=7)
    s.align_pin("J_out", "down", 1175, 855)
    s.align_pin("J_out_g", "up", 1175, 715)
    s.align_pin("GND1", "gnd", 1175, 690)
    s.align_pin("RL", "1", 1255, 815, rotation=7)

    s.connect_pins("Vac", "+", "J_ac1", "left", route="vh")
    s.connect_pins("Vac", "-", "J_ac2", "left", route="vh")
    # Positive half-cycle: D1 (ac1 -> dc_p), D4 (dc_n -> ac2)
    s.connect_pins("J_ac1", "up", "D1", "A", route="vh")
    s.connect_pins("D1", "K", "J_dc_p", "up", route="hv")
    s.connect_pins("J_dc_n", "down", "D4", "A", route="vh")
    s.connect_pins("D4", "K", "J_ac2", "down", route="hv")
    # Negative half-cycle: D2 (ac2 -> dc_p), D3 (dc_n -> ac1)
    s.connect_pins("J_ac2", "right", "D2", "A", route="hv")
    s.connect_pins("D2", "K", "J_dc_p", "left", route="hv")
    s.connect_pins("J_dc_n", "left", "D3", "A", route="hv")
    s.connect_pins("D3", "K", "J_ac1", "right", route="hv")
    # Smoothing cap & load
    s.connect_pins("J_dc_p", "right", "J_out", "left", route="hv")
    s.connect_pins("J_out", "down", "Cf", "1", route="vh")
    s.connect_pins("Cf", "2", "J_out_g", "up", route="vh")
    s.connect_pins("J_dc_n", "right", "J_out_g", "left", route="hv")
    s.connect_pins("J_out_g", "down", "GND1", "gnd", route="vh")
    s.connect_pins("J_out", "right", "RL", "1", route="hv")
    s.connect_pins("RL", "2", "J_out_g", "right", route="vh")
    s.connect_pins("J_out", "up", "Scope1", "A", waypoints=[[1175, 912], [1253, 912]])

    s.configure_oscilloscope(timebase="5ms", ch_a_scale="5V", ch_a_coupling="DC")
    if open_windows:
        s.open_instrument_window("Scope1", placement="right")


TEMPLATES: dict[str, TemplateSpec] = {
    "rc_lowpass": TemplateSpec(
        template_id="rc_lowpass",
        title="1st-Order RC Low-Pass Filter",
        category="filters",
        description="Clean RC low-pass filter with Bode Plotter (default f_c ≈ 1 kHz).",
        default_params={"r": "1.5915k", "c": "100nF", "vin": "1V", "freq": "1kHz"},
        builder=_build_rc_lowpass,
    ),
    "rlc_bandpass": TemplateSpec(
        template_id="rlc_bandpass",
        title="Series RLC Bandpass Filter",
        category="filters",
        description="Series RLC resonant bandpass filter with Bode Plotter (default f_0 ≈ 1.59 kHz).",
        default_params={"r": "100", "l": "10mH", "c": "1uF", "vin": "1V", "freq": "1.59kHz"},
        builder=_build_rlc_bandpass,
    ),
    "ce_amplifier": TemplateSpec(
        template_id="ce_amplifier",
        title="Common-Emitter BJT Amplifier",
        category="amplifiers",
        description="Voltage-divider biased 2N2222A common-emitter amplifier with AC coupling and Oscilloscope.",
        default_params={
            "vcc": "12V", "vin": "10mV", "freq": "1kHz",
            "r1": "47k", "r2": "10k", "rc": "2.2k", "re": "470",
            "cin": "10uF", "cout": "10uF", "rl": "10k", "model": "2N2222A",
        },
        builder=_build_ce_amplifier,
    ),
    "colpitts_oscillator": TemplateSpec(
        template_id="colpitts_oscillator",
        title="Colpitts LC RF Oscillator",
        category="oscillators",
        description="2N2222A Colpitts LC oscillator (default ≈ 2 MHz) with Oscilloscope.",
        default_params={"vcc": "9V", "l": "120uH", "c1": "82pF", "c2": "82pF", "rb": "10k", "re": "1k", "model": "2N2222A"},
        builder=_build_colpitts_oscillator,
    ),
    "opamp_inverting": TemplateSpec(
        template_id="opamp_inverting",
        title="Inverting Op-Amp Amplifier",
        category="amplifiers",
        description="Classic inverting op-amp stage (default gain = -Rf/Rin = -10) with Oscilloscope.",
        default_params={"rin": "1k", "rf": "10k", "vin": "1V", "freq": "1kHz"},
        builder=_build_opamp_inverting,
    ),
    "bridge_rectifier": TemplateSpec(
        template_id="bridge_rectifier",
        title="Full-Wave Bridge Rectifier + Filter",
        category="power",
        description="4-diode bridge rectifier with smoothing capacitor, resistive load, and Oscilloscope.",
        default_params={"vin": "12V", "freq": "60Hz", "c_filt": "470uF", "rl": "1k", "diode_model": "D1N4002"},
        builder=_build_bridge_rectifier,
    ),
}


def list_templates() -> list[dict[str, Any]]:
    """Return metadata and parameter defaults for all built-in circuit templates."""
    return [t.to_dict() for t in TEMPLATES.values()]


def create_from_template(
    manager: SessionManager,
    template_id: str,
    *,
    params: dict[str, Any] | None = None,
    name: str | None = None,
    session_id: str | None = None,
    open_instrument_windows: bool = False,
    show_labels: bool = False,
) -> CircuitSession:
    """Instantiate a parameterized circuit template into a new editable `CircuitSession`."""
    key = template_id.strip().lower()
    if key not in TEMPLATES:
        raise ValueError(f"Unknown template {template_id!r}. Available: {', '.join(TEMPLATES.keys())}")
    spec = TEMPLATES[key]
    merged = dict(spec.default_params)
    for k, v in (params or {}).items():
        if k not in merged:
            raise ValueError(
                f"Unknown parameter {k!r} for template {key!r}. Valid parameters: {', '.join(merged.keys())}"
            )
        merged[k] = str(v)

    sess = manager.create_session(
        name=name or spec.template_id,
        description=spec.description,
        session_id=session_id,
        show_values=True,
        show_labels=show_labels,
        show_models=True,
    )
    spec.builder(sess, merged, open_instrument_windows)
    return sess
