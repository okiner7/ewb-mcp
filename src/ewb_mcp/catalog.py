"""Component, virtual instrument, MODELS/ library, and CIRCUITS/ catalog for EWB 5.12.

Provides:
  - Complete definitions for built-in EWB `Comp` PartNums (0..39), virtual
    `Instrument` PartNums (2..8), and key `ExtComp` blocks (`DIGITAL:*`,
    `ANALOG:*`, `CHIP:*`).
  - Bidirectional engineering-value <-> EWB `(value, ModelUnits)` conversion
    (e.g. "4.7k" -> (4.7, 1) for resistors, "10uF" -> (10.0, 2) for capacitors).
  - Scanner for EWB 5.12's `MODELS/` SPICE `.LIB` libraries and `CIRCUITS/` examples.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
from typing import Literal

from ewb_mcp.codec import decode_ewb_file

ElementKind = Literal["Comp", "Instrument", "ExtComp"]
Category = Literal["basic", "source", "analog", "digital", "indicator", "instrument", "internal"]


@dataclasses.dataclass(frozen=True)
class PinSpec:
    """Pin index, human name, and local offset (in EWB canvas units, rotation=0)."""

    index: int
    name: str
    dx: int
    dy: int


@dataclasses.dataclass(frozen=True)
class UnitScale:
    """Maps EWB ModelUnits integer index -> (suffix, multiplier)."""

    entries: tuple[tuple[int, str, float], ...]

    def to_si(self, value: float, unit_idx: int) -> float:
        for idx, _suffix, mult in self.entries:
            if idx == unit_idx:
                return value * mult
        return value

    def from_si(self, si_value: float) -> tuple[float, int]:
        if si_value == 0.0:
            # Prefer base unit (mult == 1.0) if present, else first entry
            for idx, _s, mult in self.entries:
                if mult == 1.0:
                    return 0.0, idx
            return 0.0, self.entries[0][0]
        abs_v = abs(si_value)
        best = self.entries[0]
        for entry in self.entries:
            _idx, _suffix, mult = entry
            scaled = abs_v / mult
            if 0.999999 <= scaled < 1000.0:
                best = entry
                break
            if scaled >= 1.0:
                best = entry
        return si_value / best[2], best[0]

    def format_value(self, value: float, unit_idx: int, base_symbol: str = "") -> str:
        for idx, suffix, _mult in self.entries:
            if idx == unit_idx:
                return f"{value:g}{suffix}{base_symbol}"
        return f"{value:g}{base_symbol}"


# Verified directly against EWB 5.12 sample files (3sta_amp, 3stg_amp, choke, 60notch, 2M-OSCIL, 7805, toe1).
OHM_SCALE = UnitScale(((0, "", 1.0), (1, "k", 1e3), (2, "M", 1e6), (3, "m", 1e-3)))
VOLT_SCALE = UnitScale(((0, "u", 1e-6), (1, "m", 1e-3), (2, "", 1.0), (3, "k", 1e3)))
AMP_SCALE = UnitScale(((0, "u", 1e-6), (1, "m", 1e-3), (2, "", 1.0), (3, "k", 1e3)))
FREQ_SCALE = UnitScale(((0, "", 1.0), (1, "k", 1e3), (2, "M", 1e6), (3, "G", 1e9)))
FARAD_SCALE = UnitScale(((0, "p", 1e-12), (1, "n", 1e-9), (2, "u", 1e-6), (3, "m", 1e-3), (4, "", 1.0)))
HENRY_SCALE = UnitScale(((0, "u", 1e-6), (1, "m", 1e-3), (2, "", 1.0)))

_SI_PREFIXES: dict[str, float] = {
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "meg": 1e6,
    "Meg": 1e6,
    "MEG": 1e6,
    "M": 1e6,
    "g": 1e9,
    "G": 1e9,
    "t": 1e12,
    "T": 1e12,
}

_ENG_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(Meg|meg|MEG|[fpnuµμmkKMGT])?\s*(?:ohm|ohms|Ω|V|v|A|a|F|H|Hz|hz|W|w|s)?\s*$"
)


def parse_eng_value(raw: str | int | float) -> float:
    """Parse an engineering value string like '4.7k', '10uF', '100mH', '1Meg', or number."""
    if isinstance(raw, (int, float)):
        return float(raw)
    m = _ENG_RE.match(str(raw).strip())
    if not m:
        raise ValueError(f"Cannot parse engineering value: {raw!r}")
    num = float(m.group(1))
    prefix = m.group(2)
    return num * _SI_PREFIXES.get(prefix, 1.0) if prefix else num


def format_spice_number(val: float) -> str:
    """Format an SI float cleanly for SPICE3/ngspice netlists."""
    if val == 0.0:
        return "0"
    abs_v = abs(val)
    for mult, suffix in (
        (1e9, "G"),
        (1e6, "Meg"),
        (1e3, "k"),
        (1.0, ""),
        (1e-3, "m"),
        (1e-6, "u"),
        (1e-9, "n"),
        (1e-12, "p"),
        (1e-15, "f"),
    ):
        if abs_v >= mult * 0.999999:
            return f"{val / mult:g}{suffix}"
    return f"{val:g}"


@dataclasses.dataclass(frozen=True)
class ComponentSpec:
    """Catalog definition for an EWB component, ExtComp, or virtual instrument."""

    type_id: str
    display_name: str
    element_kind: ElementKind
    category: Category
    part_num: int | None = None
    ext_name: str | None = None
    ref_prefix: str = "U"
    pins: tuple[PinSpec, ...] = ()
    default_values: tuple[float, ...] = ()
    default_units: tuple[int, ...] = (0,)
    default_model: str = ""
    spice_prefix: str = ""
    unit_scale: UnitScale | None = None
    unit_symbol: str = ""
    aliases: tuple[str, ...] = ()
    width: int = 60
    height: int = 36


# ---------------------------------------------------------------------------
# Built-in EWB 5.12 Component, Instrument & ExtComp Registry
# ---------------------------------------------------------------------------

COMPONENT_SPECS: tuple[ComponentSpec, ...] = (
    # --- Sources ---
    ComponentSpec(
        type_id="ac_voltage",
        display_name="AC Voltage Source",
        element_kind="Comp",
        category="source",
        part_num=0,
        ref_prefix="V",
        pins=(PinSpec(0, "+", 0, -25), PinSpec(1, "-", 0, 25)),
        default_values=(12.0, 60.0, 0.0, 0.0, 0.0),
        default_units=(2, 0, 0, 0, 0),
        spice_prefix="V",
        unit_scale=VOLT_SCALE,
        unit_symbol="V",
        aliases=("vac", "ac_source", "v_ac", "sin_source"),
        width=40,
        height=50,
    ),
    ComponentSpec(
        type_id="dc_voltage",
        display_name="DC Voltage Source / Battery",
        element_kind="Comp",
        category="source",
        part_num=2,
        ref_prefix="V",
        pins=(PinSpec(0, "+", 0, -25), PinSpec(1, "-", 0, 25)),
        default_values=(12.0, 0.0, 1.0),
        default_units=(2, 0, 0),
        spice_prefix="V",
        unit_scale=VOLT_SCALE,
        unit_symbol="V",
        aliases=("vdc", "battery", "v_dc", "voltage", "v"),
        width=40,
        height=50,
    ),
    ComponentSpec(
        type_id="ac_current",
        display_name="AC Current Source",
        element_kind="Comp",
        category="source",
        part_num=7,
        ref_prefix="I",
        pins=(PinSpec(0, "+", 0, -25), PinSpec(1, "-", 0, 25)),
        default_values=(1.0, 60.0, 0.0, 0.0, 0.0),
        default_units=(2, 0, 0, 0, 0),
        spice_prefix="I",
        unit_scale=AMP_SCALE,
        unit_symbol="A",
        aliases=("iac", "i_ac"),
        width=40,
        height=50,
    ),
    ComponentSpec(
        type_id="dc_current",
        display_name="DC Current Source",
        element_kind="Comp",
        category="source",
        part_num=10,
        ref_prefix="I",
        pins=(PinSpec(0, "+", 0, -25), PinSpec(1, "-", 0, 25)),
        default_values=(1.0, 0.0, 0.0),
        default_units=(2, 0, 0),
        spice_prefix="I",
        unit_scale=AMP_SCALE,
        unit_symbol="A",
        aliases=("idc", "i_dc", "current", "i"),
        width=40,
        height=50,
    ),
    ComponentSpec(
        type_id="ground",
        display_name="Ground",
        element_kind="Comp",
        category="source",
        part_num=8,
        ref_prefix="GND",
        pins=(PinSpec(0, "gnd", 0, -15),),
        default_values=(0.0,),
        default_units=(0,),
        spice_prefix="0",
        aliases=("gnd", "0", "earth"),
        width=30,
        height=30,
    ),
    # --- Basic / Passive / TOE ---
    ComponentSpec(
        type_id="resistor",
        display_name="Resistor",
        element_kind="Comp",
        category="basic",
        part_num=1,
        ref_prefix="R",
        pins=(PinSpec(0, "1", -30, 0), PinSpec(1, "2", 30, 0)),
        default_values=(1.0, 0.0, 0.0, 0.0, 0.0),
        default_units=(1, 0, 0, 0, 0),
        spice_prefix="R",
        unit_scale=OHM_SCALE,
        unit_symbol="Ω",
        aliases=("r", "res"),
        width=60,
        height=24,
    ),
    ComponentSpec(
        type_id="capacitor",
        display_name="Capacitor",
        element_kind="Comp",
        category="basic",
        part_num=3,
        ref_prefix="C",
        pins=(PinSpec(0, "1", -25, 0), PinSpec(1, "2", 25, 0)),
        default_values=(1.0, 0.0, 0.0),
        default_units=(2, 0, 0),
        spice_prefix="C",
        unit_scale=FARAD_SCALE,
        unit_symbol="F",
        aliases=("c", "cap"),
        width=50,
        height=30,
    ),
    ComponentSpec(
        type_id="inductor",
        display_name="Inductor",
        element_kind="Comp",
        category="basic",
        part_num=6,
        ref_prefix="L",
        pins=(PinSpec(0, "1", -30, 0), PinSpec(1, "2", 30, 0)),
        default_values=(1.0, 0.0, 0.0),
        default_units=(1, 0, 0),
        spice_prefix="L",
        unit_scale=HENRY_SCALE,
        unit_symbol="H",
        aliases=("l", "ind", "coil"),
        width=60,
        height=26,
    ),
    ComponentSpec(
        type_id="connector",
        display_name="Junction Connector",
        element_kind="Comp",
        category="basic",
        part_num=9,
        ref_prefix="CONN",
        pins=(
            PinSpec(0, "left", -6, 0),
            PinSpec(1, "up", 0, -6),
            PinSpec(2, "right", 6, 0),
            PinSpec(3, "down", 0, 6),
        ),
        default_values=(0.0,),
        default_units=(0,),
        aliases=("junction", "node_dot", "conn"),
        width=12,
        height=12,
    ),
    ComponentSpec(
        type_id="transformer",
        display_name="Transformer",
        element_kind="Comp",
        category="basic",
        part_num=14,
        ref_prefix="T",
        pins=(
            PinSpec(0, "p1", -30, -18),
            PinSpec(1, "p2", -30, 18),
            PinSpec(2, "s1", 30, -18),
            PinSpec(3, "s2", 30, 18),
        ),
        default_model="ideal",
        spice_prefix="K",
        aliases=("xfmr", "trafo"),
        width=60,
        height=50,
    ),
    ComponentSpec(
        type_id="switch",
        display_name="SPST Switch",
        element_kind="Comp",
        category="basic",
        part_num=38,
        ref_prefix="S",
        pins=(PinSpec(0, "1", -25, 0), PinSpec(1, "2", 25, 0), PinSpec(2, "3", 25, 16)),
        default_values=(32.0,),
        default_units=(0,),
        spice_prefix="S",
        aliases=("sw", "spdt", "key_switch"),
        width=50,
        height=32,
    ),
    ComponentSpec(
        type_id="time_switch",
        display_name="Time-Delay Switch",
        element_kind="Comp",
        category="basic",
        part_num=21,
        ref_prefix="S",
        pins=(PinSpec(0, "1", -25, 0), PinSpec(1, "2", 25, 0)),
        default_values=(0.0, 1.0, 0.001, 0.0),
        default_units=(0,),
        spice_prefix="S",
        aliases=("td_switch",),
        width=50,
        height=28,
    ),
    ComponentSpec(
        type_id="relay",
        display_name="Relay",
        element_kind="Comp",
        category="basic",
        part_num=20,
        ref_prefix="K",
        pins=(
            PinSpec(0, "coil+", -25, -15),
            PinSpec(1, "coil-", -25, 15),
            PinSpec(2, "com", 25, -15),
            PinSpec(3, "no", 25, 15),
        ),
        default_values=(0.025, 0.05, 0.025, 1e-6),
        default_units=(0,),
        width=50,
        height=44,
    ),
    ComponentSpec(
        type_id="bulb",
        display_name="Light Bulb",
        element_kind="Comp",
        category="indicator",
        part_num=18,
        ref_prefix="LMP",
        pins=(PinSpec(0, "1", -25, 0), PinSpec(1, "2", 25, 0)),
        default_values=(10.0, 12.0),
        default_units=(0,),
        spice_prefix="R",
        aliases=("lamp",),
        width=44,
        height=44,
    ),
    ComponentSpec(
        type_id="fuse",
        display_name="Fuse",
        element_kind="Comp",
        category="basic",
        part_num=19,
        ref_prefix="F",
        pins=(PinSpec(0, "1", -25, 0), PinSpec(1, "2", 25, 0)),
        default_values=(1.0,),
        default_units=(0,),
        spice_prefix="R",
        width=50,
        height=20,
    ),
    ComponentSpec(
        type_id="ammeter",
        display_name="Ammeter",
        element_kind="Comp",
        category="indicator",
        part_num=12,
        ref_prefix="M",
        pins=(PinSpec(0, "+", -25, 0), PinSpec(1, "-", 25, 0)),
        default_values=(1.0, 0.0),
        default_units=(3, 0),
        spice_prefix="V",
        aliases=("ampmeter", "a_meter"),
        width=48,
        height=40,
    ),
    ComponentSpec(
        type_id="voltmeter",
        display_name="Voltmeter",
        element_kind="Comp",
        category="indicator",
        part_num=13,
        ref_prefix="M",
        pins=(PinSpec(0, "+", -25, 0), PinSpec(1, "-", 25, 0)),
        default_values=(1.0, 0.0),
        default_units=(2, 0),
        spice_prefix="R",
        aliases=("v_meter",),
        width=48,
        height=40,
    ),
    # --- Analog Semiconductors & Active ---
    ComponentSpec(
        type_id="diode",
        display_name="Diode",
        element_kind="Comp",
        category="analog",
        part_num=4,
        ref_prefix="D",
        pins=(PinSpec(0, "anode", -25, 0), PinSpec(1, "cathode", 25, 0)),
        default_model="ideal",
        spice_prefix="D",
        aliases=("d",),
        width=50,
        height=28,
    ),
    ComponentSpec(
        type_id="zener",
        display_name="Zener Diode",
        element_kind="Comp",
        category="analog",
        part_num=16,
        ref_prefix="D",
        pins=(PinSpec(0, "anode", -25, 0), PinSpec(1, "cathode", 25, 0)),
        default_model="ideal",
        spice_prefix="D",
        aliases=("zener_diode",),
        width=50,
        height=28,
    ),
    ComponentSpec(
        type_id="led",
        display_name="LED",
        element_kind="Comp",
        category="analog",
        part_num=17,
        ref_prefix="D",
        pins=(PinSpec(0, "anode", -25, 0), PinSpec(1, "cathode", 25, 0)),
        default_model="ideal",
        spice_prefix="D",
        width=50,
        height=28,
    ),
    ComponentSpec(
        type_id="bjt_npn",
        display_name="NPN BJT Transistor",
        element_kind="Comp",
        category="analog",
        part_num=5,
        ref_prefix="Q",
        pins=(PinSpec(0, "B", -25, 0), PinSpec(1, "C", 20, -25), PinSpec(2, "E", 20, 25)),
        default_model="ideal",
        spice_prefix="Q",
        aliases=("npn", "transistor_npn", "q_npn"),
        width=50,
        height=50,
    ),
    ComponentSpec(
        type_id="bjt_pnp",
        display_name="PNP BJT Transistor",
        element_kind="Comp",
        category="analog",
        part_num=11,
        ref_prefix="Q",
        pins=(PinSpec(0, "B", -25, 0), PinSpec(1, "C", 20, 25), PinSpec(2, "E", 20, -25)),
        default_model="ideal",
        spice_prefix="Q",
        aliases=("pnp", "transistor_pnp", "q_pnp"),
        width=50,
        height=50,
    ),
    ComponentSpec(
        type_id="jfet_n",
        display_name="N-Channel JFET",
        element_kind="Comp",
        category="analog",
        part_num=22,
        ref_prefix="J",
        pins=(PinSpec(0, "D", 20, -25), PinSpec(1, "G", -25, 0), PinSpec(2, "S", 20, 25)),
        default_model="ideal",
        spice_prefix="J",
        aliases=("njfet",),
        width=50,
        height=50,
    ),
    ComponentSpec(
        type_id="jfet_p",
        display_name="P-Channel JFET",
        element_kind="Comp",
        category="analog",
        part_num=23,
        ref_prefix="J",
        pins=(PinSpec(0, "D", 20, 25), PinSpec(1, "G", -25, 0), PinSpec(2, "S", 20, -25)),
        default_model="ideal",
        spice_prefix="J",
        aliases=("pjfet",),
        width=50,
        height=50,
    ),
    ComponentSpec(
        type_id="mosfet_n",
        display_name="N-Channel Enhancement MOSFET",
        element_kind="Comp",
        category="analog",
        part_num=28,
        ref_prefix="M",
        pins=(PinSpec(0, "D", 20, -25), PinSpec(1, "G", -25, 0), PinSpec(2, "S", 20, 25)),
        default_model="ideal",
        spice_prefix="M",
        aliases=("nmos", "mosfet", "nmos_3t"),
        width=50,
        height=50,
    ),
    ComponentSpec(
        type_id="mosfet_p",
        display_name="P-Channel Enhancement MOSFET",
        element_kind="Comp",
        category="analog",
        part_num=29,
        ref_prefix="M",
        pins=(PinSpec(0, "D", 20, 25), PinSpec(1, "G", -25, 0), PinSpec(2, "S", 20, -25)),
        default_model="ideal",
        spice_prefix="M",
        aliases=("pmos", "pmos_3t"),
        width=50,
        height=50,
    ),
    ComponentSpec(
        type_id="opamp",
        display_name="Op-Amp (3-Terminal Ideal/Model)",
        element_kind="Comp",
        category="analog",
        part_num=15,
        ref_prefix="AR",
        pins=(PinSpec(0, "+", -30, -14), PinSpec(1, "-", -30, 14), PinSpec(2, "out", 30, 0)),
        default_model="ideal",
        spice_prefix="X",
        aliases=("op_amp", "oa", "opamp_3t"),
        width=60,
        height=48,
    ),
    ComponentSpec(
        type_id="vcvs",
        display_name="Voltage-Controlled Voltage Source",
        element_kind="Comp",
        category="source",
        part_num=32,
        ref_prefix="E",
        pins=(
            PinSpec(0, "ctrl+", -25, -14),
            PinSpec(1, "ctrl-", -25, 14),
            PinSpec(2, "out+", 25, -14),
            PinSpec(3, "out-", 25, 14),
        ),
        default_values=(1.0,),
        default_units=(0,),
        spice_prefix="E",
        width=50,
        height=44,
    ),
    ComponentSpec(
        type_id="vccs",
        display_name="Voltage-Controlled Current Source",
        element_kind="Comp",
        category="source",
        part_num=33,
        ref_prefix="G",
        pins=(
            PinSpec(0, "ctrl+", -25, -14),
            PinSpec(1, "ctrl-", -25, 14),
            PinSpec(2, "out+", 25, -14),
            PinSpec(3, "out-", 25, 14),
        ),
        default_values=(1.0,),
        default_units=(0,),
        spice_prefix="G",
        width=50,
        height=44,
    ),
    ComponentSpec(
        type_id="cccs",
        display_name="Current-Controlled Current Source",
        element_kind="Comp",
        category="source",
        part_num=34,
        ref_prefix="F",
        pins=(
            PinSpec(0, "ctrl+", -25, -14),
            PinSpec(1, "ctrl-", -25, 14),
            PinSpec(2, "out+", 25, -14),
            PinSpec(3, "out-", 25, 14),
        ),
        default_values=(1.0,),
        default_units=(0,),
        spice_prefix="F",
        width=50,
        height=44,
    ),
    ComponentSpec(
        type_id="ccvs",
        display_name="Current-Controlled Voltage Source",
        element_kind="Comp",
        category="source",
        part_num=35,
        ref_prefix="H",
        pins=(
            PinSpec(0, "ctrl+", -25, -14),
            PinSpec(1, "ctrl-", -25, 14),
            PinSpec(2, "out+", 25, -14),
            PinSpec(3, "out-", 25, 14),
        ),
        default_values=(1.0,),
        default_units=(0,),
        spice_prefix="H",
        width=50,
        height=44,
    ),
    ComponentSpec(
        type_id="node_marker",
        display_name="Internal Net Node Marker",
        element_kind="Comp",
        category="internal",
        part_num=39,
        ref_prefix="N",
        pins=(),
        default_values=(0.0,),
        default_units=(0,),
        width=10,
        height=10,
    ),
    # --- Virtual Instruments (PartNum 2..8) ---
    ComponentSpec(
        type_id="function_generator",
        display_name="Function Generator",
        element_kind="Instrument",
        category="instrument",
        part_num=2,
        ref_prefix="FGen",
        pins=(PinSpec(0, "-", -20, 26), PinSpec(1, "COM", 0, 26), PinSpec(2, "+", 20, 26)),
        aliases=("fgen", "funcgen", "func_gen", "signal_generator"),
        width=84,
        height=52,
    ),
    ComponentSpec(
        type_id="multimeter",
        display_name="Multimeter",
        element_kind="Instrument",
        category="instrument",
        part_num=3,
        ref_prefix="Meter",
        pins=(PinSpec(0, "+", -18, 26), PinSpec(1, "-", 18, 26)),
        aliases=("meter", "dmm"),
        width=76,
        height=52,
    ),
    ComponentSpec(
        type_id="oscilloscope",
        display_name="Oscilloscope",
        element_kind="Instrument",
        category="instrument",
        part_num=4,
        ref_prefix="Scope",
        pins=(
            PinSpec(0, "A", -24, 28),
            PinSpec(1, "B", -8, 28),
            PinSpec(2, "T", 8, 28),
            PinSpec(3, "G", 24, 28),
        ),
        aliases=("scope", "osc"),
        width=92,
        height=56,
    ),
    ComponentSpec(
        type_id="bode_plotter",
        display_name="Bode Plotter",
        element_kind="Instrument",
        category="instrument",
        part_num=5,
        ref_prefix="Bode",
        pins=(
            PinSpec(0, "IN+", -24, 28),
            PinSpec(1, "IN-", -8, 28),
            PinSpec(2, "OUT+", 8, 28),
            PinSpec(3, "OUT-", 24, 28),
        ),
        aliases=("bode",),
        width=92,
        height=56,
    ),
    ComponentSpec(
        type_id="word_generator",
        display_name="Word Generator",
        element_kind="Instrument",
        category="instrument",
        part_num=6,
        ref_prefix="WGen",
        pins=tuple(PinSpec(i, f"D{i}", -48 + (i % 8) * 14, 30 if i < 8 else -30) for i in range(16)),
        aliases=("wgen",),
        width=120,
        height=60,
    ),
    ComponentSpec(
        type_id="logic_analyzer",
        display_name="Logic Analyzer",
        element_kind="Instrument",
        category="instrument",
        part_num=7,
        ref_prefix="Logic",
        pins=tuple(PinSpec(i, f"CH{i}", -48 + (i % 8) * 14, 30 if i < 8 else -30) for i in range(16)),
        aliases=("lanal", "logic_analyser"),
        width=120,
        height=60,
    ),
    ComponentSpec(
        type_id="logic_converter",
        display_name="Logic Converter",
        element_kind="Instrument",
        category="instrument",
        part_num=8,
        ref_prefix="LConv",
        pins=tuple(PinSpec(i, chr(65 + i), -42 + i * 12, 28) for i in range(8))
        + (PinSpec(8, "OUT", 52, 0),),
        aliases=("lconv",),
        width=110,
        height=56,
    ),
    # --- Analog ExtComps ---
    ComponentSpec(
        type_id="potentiometer",
        display_name="Potentiometer",
        element_kind="ExtComp",
        category="analog",
        ext_name="ANALOG:pot",
        ref_prefix="R",
        pins=(PinSpec(0, "1", -25, 0), PinSpec(1, "2", 25, 0), PinSpec(2, "wiper", 0, -22)),
        default_values=(10.0, 50.0),
        default_units=(1, 0),
        spice_prefix="R",
        unit_scale=OHM_SCALE,
        unit_symbol="Ω",
        aliases=("pot", "ANALOG:pot"),
        width=54,
        height=40,
    ),
    ComponentSpec(
        type_id="timer_555",
        display_name="555 Timer IC",
        element_kind="ExtComp",
        category="analog",
        ext_name="ANALOG:555",
        ref_prefix="U",
        pins=(
            PinSpec(0, "GND", 0, 34),
            PinSpec(1, "TRIG", -38, 12),
            PinSpec(2, "OUT", 38, 0),
            PinSpec(3, "RST", 0, -34),
            PinSpec(4, "CTRL", 38, 18),
            PinSpec(5, "THR", -38, -12),
            PinSpec(6, "DIS", -38, -24),
            PinSpec(7, "VCC", 16, -34),
        ),
        default_model="ideal",
        spice_prefix="X",
        aliases=("555", "ne555", "lm555", "ANALOG:555"),
        width=76,
        height=68,
    ),
    ComponentSpec(
        type_id="opamp_5t",
        display_name="Op-Amp (5-Terminal)",
        element_kind="ExtComp",
        category="analog",
        ext_name="ANALOG:opamp",
        ref_prefix="U",
        pins=(
            PinSpec(0, "+", -30, -14),
            PinSpec(1, "-", -30, 14),
            PinSpec(2, "out", 30, 0),
            PinSpec(3, "V+", 0, -26),
            PinSpec(4, "V-", 0, 26),
        ),
        default_model="ideal",
        spice_prefix="X",
        aliases=("ANALOG:opamp",),
        width=60,
        height=52,
    ),
    ComponentSpec(
        type_id="clock",
        display_name="Clock Source",
        element_kind="ExtComp",
        category="digital",
        ext_name="ANALOG:clock",
        ref_prefix="CLK",
        pins=(PinSpec(0, "out", 24, 0),),
        default_values=(1.0, 50.0, 5.0),
        default_units=(1, 0, 2),
        aliases=("ANALOG:clock", "clk"),
        width=48,
        height=36,
    ),
    # --- Digital Gates, Flip-Flops, Indicators & ICs ---
    ComponentSpec(
        type_id="and2",
        display_name="2-Input AND Gate",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:And2",
        ref_prefix="U",
        pins=(PinSpec(0, "A", -28, -10), PinSpec(1, "B", -28, 10), PinSpec(2, "Y", 28, 0)),
        default_model="ideal",
        aliases=("and", "DIGITAL:And2"),
        width=56,
        height=36,
    ),
    ComponentSpec(
        type_id="or2",
        display_name="2-Input OR Gate",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:Or2",
        ref_prefix="U",
        pins=(PinSpec(0, "A", -28, -10), PinSpec(1, "B", -28, 10), PinSpec(2, "Y", 28, 0)),
        default_model="ideal",
        aliases=("or", "DIGITAL:Or2"),
        width=56,
        height=36,
    ),
    ComponentSpec(
        type_id="not",
        display_name="NOT Inverter Gate",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:Not",
        ref_prefix="U",
        pins=(PinSpec(0, "A", -26, 0), PinSpec(1, "Y", 26, 0)),
        default_model="ideal",
        aliases=("inv", "inverter", "DIGITAL:Not"),
        width=52,
        height=32,
    ),
    ComponentSpec(
        type_id="nand2",
        display_name="2-Input NAND Gate",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:Nand2",
        ref_prefix="U",
        pins=(PinSpec(0, "A", -28, -10), PinSpec(1, "B", -28, 10), PinSpec(2, "Y", 28, 0)),
        default_model="ideal",
        aliases=("nand", "DIGITAL:Nand2"),
        width=56,
        height=36,
    ),
    ComponentSpec(
        type_id="nor2",
        display_name="2-Input NOR Gate",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:Nor2",
        ref_prefix="U",
        pins=(PinSpec(0, "A", -28, -10), PinSpec(1, "B", -28, 10), PinSpec(2, "Y", 28, 0)),
        default_model="ideal",
        aliases=("nor", "DIGITAL:Nor2"),
        width=56,
        height=36,
    ),
    ComponentSpec(
        type_id="xor2",
        display_name="2-Input XOR Gate",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:Xor2",
        ref_prefix="U",
        pins=(PinSpec(0, "A", -28, -10), PinSpec(1, "B", -28, 10), PinSpec(2, "Y", 28, 0)),
        default_model="ideal",
        aliases=("xor", "DIGITAL:Xor2"),
        width=56,
        height=36,
    ),
    ComponentSpec(
        type_id="jk_ff",
        display_name="JK Flip-Flop",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:JK3",
        ref_prefix="U",
        pins=(
            PinSpec(0, "J", -30, -16),
            PinSpec(1, "CLK", -30, 0),
            PinSpec(2, "K", -30, 16),
            PinSpec(3, "Q", 30, -12),
            PinSpec(4, "Q~", 30, 12),
            PinSpec(5, "SET", 0, -28),
            PinSpec(6, "CLR", 0, 28),
        ),
        default_model="ideal",
        aliases=("jk", "DIGITAL:JK3"),
        width=60,
        height=56,
    ),
    ComponentSpec(
        type_id="d_ff",
        display_name="D Flip-Flop",
        element_kind="ExtComp",
        category="digital",
        ext_name="DIGITAL:D",
        ref_prefix="U",
        pins=(
            PinSpec(0, "D", -30, -12),
            PinSpec(1, "CLK", -30, 12),
            PinSpec(2, "Q", 30, -12),
            PinSpec(3, "Q~", 30, 12),
        ),
        default_model="ideal",
        aliases=("dff", "DIGITAL:D"),
        width=60,
        height=50,
    ),
    ComponentSpec(
        type_id="probe",
        display_name="Digital Logic Probe (Red)",
        element_kind="ExtComp",
        category="indicator",
        ext_name="DIGITAL:ProbeR",
        ref_prefix="X",
        pins=(PinSpec(0, "in", 0, 18),),
        aliases=("logic_probe", "probe_red", "DIGITAL:ProbeR", "DIGITAL:Probe"),
        width=28,
        height=36,
    ),
    ComponentSpec(
        type_id="seg7",
        display_name="7-Segment Decoded Display",
        element_kind="ExtComp",
        category="indicator",
        ext_name="DIGITAL:Seg7D",
        ref_prefix="U",
        pins=(
            PinSpec(0, "A", -18, 28),
            PinSpec(1, "B", -6, 28),
            PinSpec(2, "C", 6, 28),
            PinSpec(3, "D", 18, 28),
        ),
        aliases=("7seg", "seven_segment", "DIGITAL:Seg7D"),
        width=54,
        height=56,
    ),
    ComponentSpec(
        type_id="vcc",
        display_name="Digital VCC Supply (+5V)",
        element_kind="ExtComp",
        category="source",
        ext_name="DIGITAL:Volt",
        ref_prefix="VCC",
        pins=(PinSpec(0, "vcc", 0, 18),),
        default_values=(5.0,),
        default_units=(2,),
        aliases=("vdd", "DIGITAL:Volt"),
        width=32,
        height=32,
    ),
    ComponentSpec(
        type_id="ic_7493",
        display_name="7493 4-Bit Binary Counter",
        element_kind="ExtComp",
        category="digital",
        ext_name="CHIP:7493",
        ref_prefix="U",
        pins=(
            PinSpec(0, "INA", -36, -18),
            PinSpec(1, "INB", -36, -6),
            PinSpec(2, "R01", -36, 6),
            PinSpec(3, "R02", -36, 18),
            PinSpec(4, "QA", 36, -18),
            PinSpec(5, "QB", 36, -6),
            PinSpec(6, "QC", 36, 6),
            PinSpec(7, "QD", 36, 18),
        ),
        default_model="ideal",
        aliases=("7493", "CHIP:7493"),
        width=72,
        height=60,
    ),
)

# Build fast lookup maps
_BY_ID: dict[str, ComponentSpec] = {}
_BY_COMP_PARTNUM: dict[int, ComponentSpec] = {}
_BY_INST_PARTNUM: dict[int, ComponentSpec] = {}
_BY_EXT_NAME: dict[str, ComponentSpec] = {}

for _spec in COMPONENT_SPECS:
    _BY_ID[_spec.type_id.lower()] = _spec
    for _alias in _spec.aliases:
        _BY_ID[_alias.lower()] = _spec
    if _spec.element_kind == "Comp" and _spec.part_num is not None:
        _BY_COMP_PARTNUM[_spec.part_num] = _spec
    elif _spec.element_kind == "Instrument" and _spec.part_num is not None:
        _BY_INST_PARTNUM[_spec.part_num] = _spec
    elif _spec.element_kind == "ExtComp" and _spec.ext_name:
        _BY_EXT_NAME[_spec.ext_name.lower()] = _spec


def resolve_spec(name_or_id: str) -> ComponentSpec:
    """Resolve a component/instrument type by id, alias, or ExtComp name."""
    key = name_or_id.strip().lower()
    if key in _BY_ID:
        return _BY_ID[key]
    if key in _BY_EXT_NAME:
        return _BY_EXT_NAME[key]
    raise KeyError(
        f"Unknown component/instrument type {name_or_id!r}. "
        f"Available types include: {', '.join(sorted(s.type_id for s in COMPONENT_SPECS if s.category != 'internal'))}"
    )


def lookup_by_ewb(element_kind: str, part_num: int | None = None, ext_name: str | None = None) -> ComponentSpec | None:
    """Look up a ComponentSpec from raw EWB element attributes."""
    if element_kind == "Comp" and part_num is not None:
        return _BY_COMP_PARTNUM.get(part_num)
    if element_kind == "Instrument" and part_num is not None:
        return _BY_INST_PARTNUM.get(part_num)
    if element_kind == "ExtComp" and ext_name:
        return _BY_EXT_NAME.get(ext_name.lower())
    return None


def list_catalog(category: Category | None = None) -> list[dict[str, object]]:
    """Return a JSON-serializable summary of all registered components & instruments."""
    out: list[dict[str, object]] = []
    for s in COMPONENT_SPECS:
        if s.category == "internal":
            continue
        if category and s.category != category:
            continue
        out.append(
            {
                "type_id": s.type_id,
                "display_name": s.display_name,
                "element_kind": s.element_kind,
                "category": s.category,
                "part_num": s.part_num,
                "ext_name": s.ext_name,
                "pins": [{"index": p.index, "name": p.name} for p in s.pins],
                "aliases": list(s.aliases),
            }
        )
    return out


# ---------------------------------------------------------------------------
# EWB512 MODELS/ SPICE Library & CIRCUITS/ Example Index
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class ModelEntry:
    name: str
    spice_kind: str  # "MODEL" or "SUBCKT"
    device_type: str  # e.g. "NPN", "D", "NMOS", or subckt pin list
    category: str    # subfolder name under MODELS/, e.g. "BJT_NPN"
    lib_file: str    # relative path under MODELS/
    definition: str  # full SPICE block text


_MODEL_HDR_RE = re.compile(r"^\s*\.MODEL\s+(\S+)\s+(\S+)", re.I)
_SUBCKT_HDR_RE = re.compile(r"^\s*\.SUBCKT\s+(\S+)\s*(.*)$", re.I)


class ModelsCatalog:
    """Indexes all plaintext SPICE `.LIB` model libraries under EWB512/MODELS/."""

    def __init__(self, ewb_dir: str | pathlib.Path | None = None) -> None:
        if ewb_dir is None:
            from ewb_mcp.wine_launcher import find_default_ewb_dir
            self.ewb_dir = find_default_ewb_dir()
        else:
            self.ewb_dir = pathlib.Path(ewb_dir).expanduser()
        self.models_dir = self.ewb_dir / "MODELS"
        self._entries: list[ModelEntry] | None = None

    def _load(self) -> list[ModelEntry]:
        if self._entries is not None:
            return self._entries
        entries: list[ModelEntry] = []
        if not self.models_dir.exists():
            self._entries = entries
            return entries

        lib_files = sorted(
            p for p in self.models_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".lib"
        )
        for lib_path in lib_files:
            rel = str(lib_path.relative_to(self.models_dir))
            category = lib_path.parent.name if lib_path.parent != self.models_dir else "ROOT"
            text = lib_path.read_text(encoding="latin1", errors="replace")
            lines = text.splitlines()
            i = 0
            n = len(lines)
            while i < n:
                line = lines[i]
                m_mod = _MODEL_HDR_RE.match(line)
                if m_mod:
                    block = [line]
                    i += 1
                    while i < n and lines[i].lstrip().startswith("+"):
                        block.append(lines[i])
                        i += 1
                    entries.append(
                        ModelEntry(
                            name=m_mod.group(1),
                            spice_kind="MODEL",
                            device_type=m_mod.group(2).rstrip("("),
                            category=category,
                            lib_file=rel,
                            definition="\n".join(block),
                        )
                    )
                    continue
                m_sub = _SUBCKT_HDR_RE.match(line)
                if m_sub:
                    block = [line]
                    i += 1
                    while i < n:
                        block.append(lines[i])
                        if lines[i].strip().upper().startswith(".ENDS"):
                            i += 1
                            break
                        i += 1
                    entries.append(
                        ModelEntry(
                            name=m_sub.group(1),
                            spice_kind="SUBCKT",
                            device_type=m_sub.group(2).strip(),
                            category=category,
                            lib_file=rel,
                            definition="\n".join(block),
                        )
                    )
                    continue
                i += 1
        self._entries = entries
        return entries

    def categories(self) -> list[str]:
        return sorted({e.category for e in self._load()})

    def search(
        self,
        query: str = "",
        category: str | None = None,
        limit: int = 50,
    ) -> list[ModelEntry]:
        q = query.strip().lower()
        cat = category.strip().upper() if category else None
        hits: list[ModelEntry] = []
        for entry in self._load():
            if cat and entry.category.upper() != cat:
                continue
            if q and q not in entry.name.lower() and q not in entry.lib_file.lower():
                continue
            hits.append(entry)
            if len(hits) >= limit:
                break
        return hits

    def get_model(self, name: str, category: str | None = None) -> ModelEntry | None:
        # Strip EWB library prefix like "2n:2N2222A" -> "2N2222A"
        clean = name.split(":", 1)[-1].strip().lower()
        cat = category.strip().upper() if category else None
        for entry in self._load():
            if cat and entry.category.upper() != cat:
                continue
            if entry.name.lower() == clean:
                return entry
        return None

    def get_ewb_model_record(
        self,
        name: str,
        part_num: int | None = None,
    ) -> tuple[str, int, list[float]] | None:
        """Resolve a named model into native EWB 5.12 `(qualified_name, part_num, params)` for `Circuit.Models`.

        Supports both native EWB `P "<Name>" <PartNum> <floats...>` library lines and `.MODEL` definitions
        for BJTs (41 params), Diodes/Zeners (15 params), and JFETs (14 params).
        """
        clean = name.split(":", 1)[-1].strip()
        if not clean or clean.lower() == "ideal":
            return None

        # 1. Check native EWB `P "<Name>" <PartNum> <floats...>` records across MODELS/*.LIB
        if self.models_dir.exists():
            p_re = re.compile(
                rf'^P\s+"{re.escape(clean)}"\s+(\d+)\s+(.+)$',
                re.IGNORECASE | re.MULTILINE,
            )
            for lib_path in sorted(self.models_dir.rglob("*.[lL][iI][bB]")):
                try:
                    raw = lib_path.read_text(encoding="latin-1", errors="replace")
                except OSError:
                    continue
                m = p_re.search(raw)
                if m:
                    p_num = int(m.group(1))
                    if part_num is not None and p_num != part_num:
                        continue
                    try:
                        vals = [float(tok) for tok in m.group(2).split()]
                    except ValueError:
                        continue
                    lib_stem = lib_path.stem.lower()
                    qual = name if ":" in name else f"{lib_stem}:{clean}"
                    return qual, p_num, vals

        # 2. Fallback: parse SPICE `.MODEL` entry into exact EWB 5.12 parameter vector
        entry = self.get_model(name)
        if entry is None or entry.spice_kind != "MODEL":
            return None

        pairs = {
            k.upper(): float(v)
            for k, v in re.findall(r"([A-Za-z0-9_]+)\s*=\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", entry.definition)
        }
        if "VAF" in pairs and "VA" not in pairs:
            pairs["VA"] = pairs["VAF"]

        lib_stem = pathlib.Path(entry.lib_file).stem.lower()
        qual = name if ":" in name else f"{lib_stem}:{entry.name}"
        dtype = entry.device_type.upper()

        if dtype in ("NPN", "PNP"):
            bjt_order: tuple[tuple[str, float], ...] = (
                ("IS", 1e-16), ("BF", 100.0), ("BR", 1.0), ("RB", 0.0), ("RE", 0.0), ("RC", 0.0),
                ("CJS", 0.0), ("CJE", 0.0), ("CJC", 0.0), ("VJE", 0.75), ("VJC", 0.75),
                ("TF", 0.0), ("TR", 0.0), ("MJE", 0.33), ("MJC", 0.33), ("VA", 1e30),
                ("ISE", 0.0), ("IKF", 1e30), ("NE", 1.5), ("NF", 1.0), ("NR", 1.0),
                ("VAR", 1e30), ("IKR", 1e30), ("ISC", 0.0), ("NC", 2.0), ("IRB", 1e30),
                ("RBM", 0.0), ("XTF", 0.0), ("VTF", 1e30), ("ITF", 0.0), ("PTF", 0.0),
                ("XCJC", 1.0), ("VJS", 0.75), ("MJS", 0.0), ("XTB", 0.0), ("EG", 1.11),
                ("XTI", 3.0), ("KF", 0.0), ("AF", 1.0), ("FC", 0.5), ("TNOM", 27.0),
            )
            p_num = part_num if part_num is not None else (5 if dtype == "NPN" else 11)
            return qual, p_num, [pairs.get(k, dflt) for k, dflt in bjt_order]

        if dtype == "D":
            diode_order: tuple[tuple[str, float], ...] = (
                ("IS", 1e-14), ("RS", 0.0), ("CJO", 0.0), ("VJ", 1.0), ("TT", 0.0),
                ("M", 0.5), ("BV", 1e30), ("N", 1.0), ("EG", 1.11), ("XTI", 3.0),
                ("KF", 0.0), ("AF", 1.0), ("FC", 0.5), ("IBV", 1e-3), ("TNOM", 27.0),
            )
            p_num = part_num if part_num is not None else (16 if "ZENER" in entry.category.upper() else 4)
            return qual, p_num, [pairs.get(k, dflt) for k, dflt in diode_order]

        if dtype in ("NJF", "PJF"):
            jfet_order: tuple[tuple[str, float], ...] = (
                ("VTO", -2.0), ("BETA", 1e-4), ("LAMBDA", 0.0), ("RD", 0.0), ("RS", 0.0),
                ("IS", 1e-14), ("CGS", 0.0), ("CGD", 0.0), ("PB", 1.0), ("FC", 0.5),
                ("KF", 0.0), ("AF", 1.0), ("B", 1.0), ("TNOM", 27.0),
            )
            p_num = part_num if part_num is not None else (22 if dtype == "NJF" else 23)
            return qual, p_num, [pairs.get(k, dflt) for k, dflt in jfet_order]

        return None


def list_example_circuits(
    ewb_dir: str | pathlib.Path | None = None,
    query: str = "",
) -> list[dict[str, object]]:
    """List sample .ewb circuits in EWB512/CIRCUITS and root folder with descriptions."""
    if ewb_dir is None:
        from ewb_mcp.wine_launcher import find_default_ewb_dir
        root = find_default_ewb_dir()
    else:
        root = pathlib.Path(ewb_dir).expanduser()
    if not root.exists():
        return []
    q = query.strip().lower()
    paths = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".ewb")
    results: list[dict[str, object]] = []
    for p in paths:
        rel = str(p.relative_to(root))
        try:
            ewb = decode_ewb_file(p, verify_crc=False)
            desc = ewb.header.description
            enc = ewb.header.encryption_type
        except Exception:
            desc = ""
            enc = -1
        if q and q not in rel.lower() and q not in desc.lower():
            continue
        results.append(
            {
                "path": str(p),
                "relative_path": rel,
                "encryption_type": enc,
                "description": desc,
            }
        )
    return results
