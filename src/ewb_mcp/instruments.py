"""Native EWB 5.12 floating instrument window (`InstPos`) and settings (`InstSettings`) codecs.

All enum values, 1-2-5 scale tables, and `InstPos` Cartesian coordinates were verified directly
against `WEWB32.EXE` and EWB 5.12 sample `.ewb` circuits (`60notch.ewb`, `2M-OSCIL.EWB`,
`1HP-FILT.EWB`, `MIC_PRES.EWB`, `audioamp.ewb`).
"""

from __future__ import annotations

import dataclasses
import math
import re
from typing import Any, Literal

from ewb_mcp.catalog import parse_eng_value
from ewb_mcp.ewb_tree import EWBBlock, EWBField

InstrumentType = Literal[
    "multimeter",
    "function_generator",
    "oscilloscope",
    "bode_plotter",
    "word_generator",
    "logic_converter",
    "logic_analyzer",
]

# Canonical instrument_type -> EWB `.ewb` block/field name in InstPos & InstSettings
INST_EWB_NAME: dict[str, str] = {
    "multimeter": "MultiMeter",
    "function_generator": "FuncGen",
    "oscilloscope": "Oscilloscope",
    "bode_plotter": "Bode",
    "word_generator": "WordGen",
    "logic_converter": "TruthTable",
    "logic_analyzer": "LogicAnalyzer",
}

EWB_NAME_TO_INST: dict[str, str] = {v: k for k, v in INST_EWB_NAME.items()}

INST_ALIASES: dict[str, str] = {
    "multimeter": "multimeter",
    "mm": "multimeter",
    "dmm": "multimeter",
    "meter": "multimeter",
    "function_generator": "function_generator",
    "funcgen": "function_generator",
    "fgen": "function_generator",
    "fg": "function_generator",
    "oscilloscope": "oscilloscope",
    "scope": "oscilloscope",
    "osc": "oscilloscope",
    "bode_plotter": "bode_plotter",
    "bode": "bode_plotter",
    "word_generator": "word_generator",
    "wordgen": "word_generator",
    "wgen": "word_generator",
    "logic_converter": "logic_converter",
    "truthtable": "logic_converter",
    "lc": "logic_converter",
    "logic_analyzer": "logic_analyzer",
    "logicanalyzer": "logic_analyzer",
    "la": "logic_analyzer",
}

# Approximate Win98 floating dialog pixel dimensions (width, height) in 1280x960 Wine Virtual Desktop
INST_WINDOW_SIZES: dict[str, tuple[int, int]] = {
    "multimeter": (270, 190),
    "function_generator": (320, 210),
    "oscilloscope": (490, 188),
    "bode_plotter": (486, 188),
    "word_generator": (480, 260),
    "logic_converter": (370, 260),
    "logic_analyzer": (500, 260),
}
OSC_EXPANDED_SIZE = (590, 420)

# Exact WEWB32.EXE 31-entry Oscilloscope Timebase table (index 0..30, seconds/div)
OSC_TIMEBASE_S: tuple[float, ...] = (
    1e-10, 2e-10, 5e-10,
    1e-9,  2e-9,  5e-9,
    1e-8,  2e-8,  5e-8,
    1e-7,  2e-7,  5e-7,
    1e-6,  2e-6,  5e-6,
    1e-5,  2e-5,  5e-5,
    1e-4,  2e-4,  5e-4,
    1e-3,  2e-3,  5e-3,
    1e-2,  2e-2,  5e-2,
    1e-1,  2e-1,  5e-1,
    1.0,
)

# Exact WEWB32.EXE 27-entry Oscilloscope Channel V/div table (index 0..26, volts/div)
OSC_VDIV_V: tuple[float, ...] = (
    1e-5,  2e-5,  5e-5,
    1e-4,  2e-4,  5e-4,
    1e-3,  2e-3,  5e-3,
    1e-2,  2e-2,  5e-2,
    1e-1,  2e-1,  5e-1,
    1.0,   2.0,   5.0,
    10.0,  20.0,  50.0,
    100.0, 200.0, 500.0,
    1e3,   2e3,   5e3,
)

# Exact WEWB32.EXE 31-entry Bode Plotter dB, Linear Gain, and Phase (deg) axis tables
BODE_DB_TABLE: tuple[int, ...] = (
    -200, -180, -160, -140, -120, -100, -80, -60, -40, -20, 0,
    10, 20, 30, 40, 50, 60, 70, 80, 90, 100,
    110, 120, 130, 140, 150, 160, 170, 180, 190, 200,
)

BODE_LIN_TABLE: tuple[float, ...] = (
    0.0, 5e-5, 1e-4, 5e-4, 1e-3, 5e-3, 0.01, 0.05, 0.1, 0.5,
    1.0, 5.0, 10.0, 50.0, 100.0, 500.0, 1e3, 5e3, 1e4, 5e4,
    1e5, 5e5, 1e6, 5e6, 1e7, 5e7, 1e8, 5e8, 1e9, 5e9, 1e10,
)

BODE_PHASE_TABLE: tuple[int, ...] = (
    -720, -630, -585, -540, -495, -450, -405, -360, -315, -270, -225,
    -180, -135, -90, -45, 0, 45, 90, 135, 180, 225,
    270, 315, 360, 405, 450, 495, 540, 585, 630, 720,
)

BODE_FREQ_UNITS: tuple[tuple[str, float], ...] = (
    ("mHz", 1e-3),
    ("Hz", 1.0),
    ("kHz", 1e3),
    ("MHz", 1e6),
    ("GHz", 1e9),
)

FUNCGEN_FREQ_UNITS: tuple[tuple[str, float], ...] = (
    ("Hz", 1.0),
    ("kHz", 1e3),
    ("MHz", 1e6),
    ("GHz", 1e9),
)

FUNCGEN_AMP_UNITS: tuple[tuple[str, float], ...] = (
    ("uV", 1e-6),
    ("mV", 1e-3),
    ("V", 1.0),
    ("kV", 1e3),
)


def normalize_instrument_type(name: str) -> str:
    """Resolve canonical instrument type from alias or EWB block name."""
    key = name.strip().lower().replace("-", "_").replace(" ", "_")
    if key in INST_ALIASES:
        return INST_ALIASES[key]
    if name in EWB_NAME_TO_INST:
        return EWB_NAME_TO_INST[name]
    raise ValueError(
        f"Unknown instrument {name!r}. Valid instruments: {', '.join(INST_EWB_NAME.keys())}"
    )


def _strip_div_suffix(val: str | float | int) -> str | float | int:
    if isinstance(val, str):
        return re.sub(r"/\s*div\b", "", val.strip(), flags=re.IGNORECASE).strip()
    return val


def _nearest_log_index(table: tuple[float, ...], target: float) -> int:
    if target <= table[0]:
        return 0
    if target >= table[-1]:
        return len(table) - 1
    log_t = math.log10(max(target, 1e-30))
    return min(range(len(table)), key=lambda i: abs(math.log10(max(table[i], 1e-30)) - log_t))


def _nearest_linear_index(table: tuple[int | float, ...], target: float) -> int:
    return min(range(len(table)), key=lambda i: abs(float(table[i]) - target))


def _format_si(value: float, unit: str) -> str:
    for scale, prefix in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n")):
        if abs(value) >= scale * 0.999 or scale == 1e-9:
            return f"{value / scale:g} {prefix}{unit}"
    return f"{value:g} {unit}"


def _encode_scaled_int(value_hz: float, unit_table: tuple[tuple[str, float], ...]) -> tuple[int, int]:
    """Encode a positive frequency into EWB integer `(val, unit_idx)`."""
    if value_hz <= 0:
        return 1, 1
    best = (max(1, round(value_hz)), 1)
    for idx, (_lbl, mult) in enumerate(unit_table):
        scaled = value_hz / mult
        if 1.0 <= scaled <= 9999.0:
            best = (max(1, round(scaled)), idx)
            if scaled >= 1.0 and scaled < 1000.0:
                return best
    if value_hz < unit_table[0][1]:
        return 1, 0
    if value_hz > unit_table[-1][1]:
        return max(1, round(value_hz / unit_table[-1][1])), len(unit_table) - 1
    return best


def _encode_scaled_float(value: float, unit_table: tuple[tuple[str, float], ...]) -> tuple[float, int]:
    """Encode a float magnitude into EWB `(val, unit_idx)` (used by FuncGen)."""
    av = abs(value)
    if av == 0:
        return 0.0, 2 if len(unit_table) > 2 else 0
    for idx in range(len(unit_table) - 1, -1, -1):
        mult = unit_table[idx][1]
        if av >= mult * 0.999:
            return round(value / mult, 6), idx
    return round(value / unit_table[0][1], 6), 0


@dataclasses.dataclass
class InstrumentWindowState:
    """Floating window visibility and MDI bottom-left Cartesian `(x, y)` position."""

    instrument_type: str
    visible: bool = False
    x: int = 0
    y: int = 22
    expanded: bool | None = None

    def estimated_size(self) -> tuple[int, int]:
        if self.instrument_type == "oscilloscope" and self.expanded:
            return OSC_EXPANDED_SIZE
        return INST_WINDOW_SIZES.get(self.instrument_type, (420, 200))

    def to_dict(self) -> dict[str, Any]:
        w, h = self.estimated_size()
        out: dict[str, Any] = {
            "instrument_type": self.instrument_type,
            "ewb_name": INST_EWB_NAME[self.instrument_type],
            "visible": self.visible,
            "x": self.x,
            "y": self.y,
            "estimated_size": {"width": w, "height": h},
        }
        if self.instrument_type == "oscilloscope":
            out["expanded"] = bool(self.expanded)
        return out


# Default InstPos order matching WEWB32.EXE (note EWB's two Oscilloscope entries:
# the first is a legacy/inactive slot, the last is the active floating window).
_DEFAULT_INSTPOS_ORDER: tuple[str, ...] = (
    "Oscilloscope",
    "WordGen",
    "LogicAnalyzer",
    "TruthTable",
    "MultiMeter",
    "Bode",
    "FuncGen",
    "Oscilloscope",
)


def read_inst_windows(tree: EWBBlock) -> dict[str, InstrumentWindowState]:
    """Read floating instrument window states from `Circuit.InstPos` + `InstSettings.Oscilloscope.Size`."""
    circuit = tree.get_block("Circuit")
    states: dict[str, InstrumentWindowState] = {
        inst_type: InstrumentWindowState(instrument_type=inst_type)
        for inst_type in INST_EWB_NAME
    }
    if circuit is not None:
        inst_pos = circuit.get_block("InstPos")
        if inst_pos is not None:
            for ch in inst_pos.children:
                if isinstance(ch, EWBField) and ch.name in EWB_NAME_TO_INST:
                    inst_type = EWB_NAME_TO_INST[ch.name]
                    vals = ch.value if isinstance(ch.value, list) else []
                    if len(vals) >= 3:
                        # Last occurrence wins (matches WEWB32.EXE's active second Oscilloscope entry)
                        states[inst_type] = InstrumentWindowState(
                            instrument_type=inst_type,
                            x=int(vals[0]),
                            y=int(vals[1]),
                            visible=(int(vals[2]) == 0),
                        )
        iset = circuit.get_block("InstSettings")
        if iset is not None:
            osc = iset.get_block("Oscilloscope")
            if osc is not None:
                states["oscilloscope"].expanded = bool(int(osc.get_value("Size", 0) or 0))
    return states


def write_inst_windows(tree: EWBBlock, states: dict[str, InstrumentWindowState]) -> None:
    """Write floating instrument window states to `Circuit.InstPos` (and `Oscilloscope.Size`)."""
    circuit = tree.ensure_block("Circuit")
    inst_pos = circuit.get_block("InstPos")
    if inst_pos is None:
        inst_pos = EWBBlock("InstPos")
        # Insert InstPos right after InstSettings if present, else append
        insert_at = len(circuit.children)
        for idx, ch in enumerate(circuit.children):
            if isinstance(ch, EWBBlock) and ch.name == "InstSettings":
                insert_at = idx + 1
                break
        circuit.children.insert(insert_at, inst_pos)

    # Rebuild fields cleanly in EWB's native order
    inst_pos.children.clear()
    seen_osc = 0
    for ewb_name in _DEFAULT_INSTPOS_ORDER:
        inst_type = EWB_NAME_TO_INST[ewb_name]
        st = states.get(inst_type) or InstrumentWindowState(instrument_type=inst_type)
        if ewb_name == "Oscilloscope" and seen_osc == 0:
            # First Oscilloscope slot stays as legacy hidden slot matching real EWB 5.12 files
            seen_osc += 1
            inst_pos.children.append(EWBField("Oscilloscope", "i", [0, 22, 1], is_array=True))
            continue
        hidden = 0 if st.visible else 1
        wx, wy = int(st.x), int(st.y)
        # Workaround for Wine GDI bug: hidden LogicAnalyzer at (0, 22) leaks its 16-row dotted grid
        # onto the bottom-left of the MDI canvas during simulation. Park hidden LogicAnalyzer far top-right.
        if hidden == 1 and ewb_name == "LogicAnalyzer" and wx < 200 and wy < 200:
            wx, wy = 2500, 2500
        inst_pos.children.append(EWBField(ewb_name, "i", [wx, wy, hidden], is_array=True))

    # Sync Oscilloscope expanded state into InstSettings.Oscilloscope.Size
    osc_state = states.get("oscilloscope")
    if osc_state is not None and osc_state.expanded is not None:
        osc_blk = circuit.ensure_block("InstSettings").ensure_block("Oscilloscope")
        osc_blk.set_field("Size", "i", 1 if osc_state.expanded else 0)


# ---------------------------------------------------------------------------
# Structured `InstSettings` encoders & decoders for the 4 core instruments
# ---------------------------------------------------------------------------


def configure_oscilloscope_block(
    tree: EWBBlock,
    *,
    timebase: str | float | int | None = None,
    x_pos: float | None = None,
    display_mode: Literal["Y/T", "B/A", "A/B"] | str | None = None,
    trigger_source: Literal["Auto", "A", "B", "Ext"] | str | None = None,
    trigger_level: float | None = None,
    trigger_edge: Literal["rising", "falling"] | str | None = None,
    ch_a_scale: str | float | int | None = None,
    ch_a_y_pos: float | None = None,
    ch_a_coupling: Literal["AC", "0", "GND", "DC"] | str | None = None,
    ch_b_scale: str | float | int | None = None,
    ch_b_y_pos: float | None = None,
    ch_b_coupling: Literal["AC", "0", "GND", "DC"] | str | None = None,
    expanded: bool | None = None,
) -> dict[str, Any]:
    """Update `Circuit.InstSettings.Oscilloscope` with validated EWB 5.12 indices."""
    osc = tree.ensure_block("Circuit").ensure_block("InstSettings").ensure_block("Oscilloscope")
    pos = list(osc.get_value("Pos") or [0, 29, 1, 4, 0, 1])
    while len(pos) < 6:
        pos.append(0)
    val = list(osc.get_value("Value") or [17, 0, 3, 17, 0, 3])
    while len(val) < 6:
        val.append(0)
    size = int(osc.get_value("Size", 0) or 0)

    if x_pos is not None:
        pos[0] = int(round(float(x_pos) * 100))
    if timebase is not None:
        tb_s = parse_eng_value(_strip_div_suffix(timebase))
        pos[1] = _nearest_log_index(OSC_TIMEBASE_S, tb_s)
    if display_mode is not None:
        m = display_mode.strip().lower().replace(" ", "")
        mode_map = {"y/t": 1, "yt": 1, "b/a": 2, "ba": 2, "a/b": 3, "ab": 3}
        if m not in mode_map:
            raise ValueError(f"Invalid oscilloscope display_mode {display_mode!r} (use Y/T, B/A, or A/B)")
        pos[2] = mode_map[m]
    if trigger_source is not None:
        ts = trigger_source.strip().lower()
        ts_map = {"a": 1, "b": 2, "ext": 3, "auto": 4}
        if ts not in ts_map:
            raise ValueError(f"Invalid trigger_source {trigger_source!r} (use Auto, A, B, or Ext)")
        pos[3] = ts_map[ts]
    if trigger_level is not None:
        pos[4] = int(round(float(trigger_level) * 100))
    if trigger_edge is not None:
        te = trigger_edge.strip().lower()
        te_map = {"rising": 1, "pos": 1, "+": 1, "falling": 2, "neg": 2, "-": 2}
        if te not in te_map:
            raise ValueError(f"Invalid trigger_edge {trigger_edge!r} (use rising or falling)")
        pos[5] = te_map[te]

    coup_map = {"ac": 1, "0": 2, "gnd": 2, "dc": 3}
    if ch_a_scale is not None:
        val[0] = _nearest_log_index(OSC_VDIV_V, parse_eng_value(_strip_div_suffix(ch_a_scale)))
    if ch_a_y_pos is not None:
        val[1] = int(round(float(ch_a_y_pos) * 100))
    if ch_a_coupling is not None:
        ck = ch_a_coupling.strip().lower()
        if ck not in coup_map:
            raise ValueError(f"Invalid ch_a_coupling {ch_a_coupling!r} (use AC, 0/GND, or DC)")
        val[2] = coup_map[ck]

    if ch_b_scale is not None:
        val[3] = _nearest_log_index(OSC_VDIV_V, parse_eng_value(_strip_div_suffix(ch_b_scale)))
    if ch_b_y_pos is not None:
        val[4] = int(round(float(ch_b_y_pos) * 100))
    if ch_b_coupling is not None:
        ck = ch_b_coupling.strip().lower()
        if ck not in coup_map:
            raise ValueError(f"Invalid ch_b_coupling {ch_b_coupling!r} (use AC, 0/GND, or DC)")
        val[5] = coup_map[ck]

    if expanded is not None:
        size = 1 if expanded else 0

    osc.set_field("Pos", "i", [int(v) for v in pos[:6]], is_array=True)
    osc.set_field("Value", "i", [int(v) for v in val[:6]], is_array=True)
    osc.set_field("Size", "i", size)
    return decode_oscilloscope_block(osc)


def decode_oscilloscope_block(osc: EWBBlock) -> dict[str, Any]:
    pos = list(osc.get_value("Pos") or [0, 29, 1, 4, 0, 1])
    val = list(osc.get_value("Value") or [17, 0, 3, 17, 0, 3])
    size = int(osc.get_value("Size", 0) or 0)
    tb_idx = max(0, min(len(OSC_TIMEBASE_S) - 1, int(pos[1])))
    va_idx = max(0, min(len(OSC_VDIV_V) - 1, int(val[0])))
    vb_idx = max(0, min(len(OSC_VDIV_V) - 1, int(val[3])))
    mode_rev = {1: "Y/T", 2: "B/A", 3: "A/B"}
    trig_rev = {1: "A", 2: "B", 3: "Ext", 4: "Auto"}
    edge_rev = {1: "rising", 2: "falling"}
    coup_rev = {1: "AC", 2: "0", 3: "DC"}
    return {
        "timebase_s_per_div": OSC_TIMEBASE_S[tb_idx],
        "timebase": _format_si(OSC_TIMEBASE_S[tb_idx], "s/div"),
        "x_pos": round(int(pos[0]) / 100.0, 2),
        "display_mode": mode_rev.get(int(pos[2]), "Y/T"),
        "trigger_source": trig_rev.get(int(pos[3]), "Auto"),
        "trigger_level": round(int(pos[4]) / 100.0, 2),
        "trigger_edge": edge_rev.get(int(pos[5]), "rising"),
        "ch_a_scale_v_per_div": OSC_VDIV_V[va_idx],
        "ch_a_scale": _format_si(OSC_VDIV_V[va_idx], "V/div"),
        "ch_a_y_pos": round(int(val[1]) / 100.0, 2),
        "ch_a_coupling": coup_rev.get(int(val[2]), "DC"),
        "ch_b_scale_v_per_div": OSC_VDIV_V[vb_idx],
        "ch_b_scale": _format_si(OSC_VDIV_V[vb_idx], "V/div"),
        "ch_b_y_pos": round(int(val[4]) / 100.0, 2),
        "ch_b_coupling": coup_rev.get(int(val[5]), "DC"),
        "expanded": bool(size),
        "raw": {"Pos": pos[:6], "Value": val[:6], "Size": size},
    }


def configure_bode_block(
    tree: EWBBlock,
    *,
    mode: Literal["magnitude", "phase"] | str | None = None,
    vertical_scale: Literal["log", "lin"] | str | None = None,
    horizontal_scale: Literal["log", "lin"] | str | None = None,
    freq_start: str | float | int | None = None,
    freq_stop: str | float | int | None = None,
    db_min: float | None = None,
    db_max: float | None = None,
    phase_min: float | None = None,
    phase_max: float | None = None,
    gain_min: float | None = None,
    gain_max: float | None = None,
) -> dict[str, Any]:
    """Update `Circuit.InstSettings.Bode.Data` (15-integer EWB 5.12 array)."""
    bode = tree.ensure_block("Circuit").ensure_block("InstSettings").ensure_block("Bode")
    data = list(bode.get_value("Data") or [-1, -1, 0, 30, 0, 10, 0, 30, 1, 1, 1, 10, 1, 10, 4])
    while len(data) < 15:
        data.append(0)
    data[0], data[1] = -1, -1

    if gain_min is not None:
        data[2] = _nearest_linear_index(BODE_LIN_TABLE, float(gain_min))
    if gain_max is not None:
        data[3] = _nearest_linear_index(BODE_LIN_TABLE, float(gain_max))
    if db_min is not None:
        data[4] = _nearest_linear_index(BODE_DB_TABLE, float(db_min))
    if db_max is not None:
        data[5] = _nearest_linear_index(BODE_DB_TABLE, float(db_max))
    if phase_min is not None:
        data[6] = _nearest_linear_index(BODE_PHASE_TABLE, float(phase_min))
    if phase_max is not None:
        data[7] = _nearest_linear_index(BODE_PHASE_TABLE, float(phase_max))

    if mode is not None:
        mk = mode.strip().lower()
        if mk in ("mag", "magnitude"):
            data[8] = 1
        elif mk in ("ph", "phase"):
            data[8] = 2
        else:
            raise ValueError(f"Invalid Bode mode {mode!r} (use 'magnitude' or 'phase')")

    scale_map = {"log": 1, "lin": 2, "linear": 2}
    if vertical_scale is not None:
        vk = vertical_scale.strip().lower()
        if vk not in scale_map:
            raise ValueError(f"Invalid vertical_scale {vertical_scale!r} (use 'log' or 'lin')")
        data[9] = scale_map[vk]
    if horizontal_scale is not None:
        hk = horizontal_scale.strip().lower()
        if hk not in scale_map:
            raise ValueError(f"Invalid horizontal_scale {horizontal_scale!r} (use 'log' or 'lin')")
        data[10] = scale_map[hk]

    if freq_start is not None:
        f_val, f_unit = _encode_scaled_int(parse_eng_value(freq_start), BODE_FREQ_UNITS)
        data[11], data[12] = f_val, f_unit
    if freq_stop is not None:
        f_val, f_unit = _encode_scaled_int(parse_eng_value(freq_stop), BODE_FREQ_UNITS)
        data[13], data[14] = f_val, f_unit

    bode.set_field("Data", "i", [int(v) for v in data[:15]], is_array=True)
    return decode_bode_block(bode)


def decode_bode_block(bode: EWBBlock) -> dict[str, Any]:
    data = list(bode.get_value("Data") or [-1, -1, 0, 30, 0, 10, 0, 30, 1, 1, 1, 10, 1, 10, 4])
    while len(data) < 15:
        data.append(0)
    clamp = lambda idx, tbl: max(0, min(len(tbl) - 1, int(idx)))
    f_start_unit = BODE_FREQ_UNITS[clamp(data[12], BODE_FREQ_UNITS)]
    f_stop_unit = BODE_FREQ_UNITS[clamp(data[14], BODE_FREQ_UNITS)]
    return {
        "mode": "phase" if int(data[8]) == 2 else "magnitude",
        "vertical_scale": "lin" if int(data[9]) == 2 else "log",
        "horizontal_scale": "lin" if int(data[10]) == 2 else "log",
        "freq_start_hz": float(data[11]) * f_start_unit[1],
        "freq_start": f"{int(data[11])} {f_start_unit[0]}",
        "freq_stop_hz": float(data[13]) * f_stop_unit[1],
        "freq_stop": f"{int(data[13])} {f_stop_unit[0]}",
        "db_min": BODE_DB_TABLE[clamp(data[4], BODE_DB_TABLE)],
        "db_max": BODE_DB_TABLE[clamp(data[5], BODE_DB_TABLE)],
        "phase_min_deg": BODE_PHASE_TABLE[clamp(data[6], BODE_PHASE_TABLE)],
        "phase_max_deg": BODE_PHASE_TABLE[clamp(data[7], BODE_PHASE_TABLE)],
        "gain_min": BODE_LIN_TABLE[clamp(data[2], BODE_LIN_TABLE)],
        "gain_max": BODE_LIN_TABLE[clamp(data[3], BODE_LIN_TABLE)],
        "raw": {"Data": data[:15]},
    }


def configure_multimeter_block(
    tree: EWBBlock,
    *,
    mode: Literal["A", "V", "Ohm", "dB"] | str | None = None,
    input_type: Literal["AC", "DC"] | str | None = None,
) -> dict[str, Any]:
    """Update `Circuit.InstSettings.MultiMeter`."""
    mm = tree.ensure_block("Circuit").ensure_block("InstSettings").ensure_block("MultiMeter")
    cur_mode = int(mm.get_value("Mode", 2) or 2)
    cur_inp = int(mm.get_value("InpType", 2) or 2)

    if mode is not None:
        mk = mode.strip().lower()
        mm_map = {
            "a": 1, "amp": 1, "amps": 1, "current": 1,
            "v": 2, "volt": 2, "volts": 2, "voltage": 2,
            "ohm": 3, "ohms": 3, "r": 3, "resistance": 3,
            "db": 4,
        }
        if mk not in mm_map:
            raise ValueError(f"Invalid multimeter mode {mode!r} (use A, V, Ohm, or dB)")
        cur_mode = mm_map[mk]

    if input_type is not None:
        ik = input_type.strip().lower()
        inp_map = {"ac": 1, "~": 1, "dc": 2, "-": 2}
        if ik not in inp_map:
            raise ValueError(f"Invalid multimeter input_type {input_type!r} (use AC or DC)")
        cur_inp = inp_map[ik]

    mm.set_field("Mode", "i", cur_mode)
    mm.set_field("InpType", "i", cur_inp)
    if mm.get_field("Value") is None:
        mm.set_field("Value", "r", [1.0, 1.0, 0.01, 1.0], is_array=True)
    if mm.get_field("Scale") is None:
        mm.set_field("Scale", "i", [1, 3, 0, 2], is_array=True)
    return decode_multimeter_block(mm)


def decode_multimeter_block(mm: EWBBlock) -> dict[str, Any]:
    mode_rev = {1: "A", 2: "V", 3: "Ohm", 4: "dB"}
    inp_rev = {1: "AC", 2: "DC"}
    cur_mode = int(mm.get_value("Mode", 2) or 2)
    cur_inp = int(mm.get_value("InpType", 2) or 2)
    return {
        "mode": mode_rev.get(cur_mode, "V"),
        "input_type": inp_rev.get(cur_inp, "DC"),
        "raw": {
            "Mode": cur_mode,
            "InpType": cur_inp,
            "Value": mm.get_value("Value"),
            "Scale": mm.get_value("Scale"),
        },
    }


def configure_funcgen_block(
    tree: EWBBlock,
    *,
    waveform: Literal["sine", "triangle", "square"] | str | None = None,
    frequency: str | float | int | None = None,
    duty_cycle: float | None = None,
    amplitude: str | float | int | None = None,
    offset: str | float | int | None = None,
) -> dict[str, Any]:
    """Update `Circuit.InstSettings.FuncGen`."""
    fg = tree.ensure_block("Circuit").ensure_block("InstSettings").ensure_block("FuncGen")
    cur_mode = int(fg.get_value("Mode", 1) or 1)
    wave = [float(x) for x in (fg.get_value("Wave") or [1.0, 50.0, 10.0, 0.0])]
    while len(wave) < 4:
        wave.append(0.0)
    units = [int(x) for x in (fg.get_value("Units") or [0, 2])]
    while len(units) < 2:
        units.append(2)

    if waveform is not None:
        wk = waveform.strip().lower()
        wmap = {"sine": 1, "sin": 1, "triangle": 2, "tri": 2, "square": 3, "sq": 3}
        if wk not in wmap:
            raise ValueError(f"Invalid waveform {waveform!r} (use sine, triangle, or square)")
        cur_mode = wmap[wk]

    if frequency is not None:
        f_hz = parse_eng_value(frequency)
        f_scaled, f_unit = _encode_scaled_float(f_hz, FUNCGEN_FREQ_UNITS)
        wave[0] = f_scaled
        units[0] = f_unit

    if duty_cycle is not None:
        wave[1] = max(1.0, min(99.0, float(duty_cycle)))

    # Amplitude and DC offset share Units[1] in EWB 5.12
    cur_amp_mult = FUNCGEN_AMP_UNITS[max(0, min(len(FUNCGEN_AMP_UNITS) - 1, units[1]))][1]
    amp_v = parse_eng_value(amplitude) if amplitude is not None else wave[2] * cur_amp_mult
    off_v = parse_eng_value(offset) if offset is not None else wave[3] * cur_amp_mult
    if amplitude is not None or offset is not None:
        ref_v = max(abs(amp_v), abs(off_v))
        _, a_unit = _encode_scaled_float(ref_v if ref_v > 0 else 1.0, FUNCGEN_AMP_UNITS)
        new_mult = FUNCGEN_AMP_UNITS[a_unit][1]
        wave[2] = round(amp_v / new_mult, 6)
        wave[3] = round(off_v / new_mult, 6)
        units[1] = a_unit

    fg.set_field("Mode", "i", cur_mode)
    fg.set_field("Wave", "r", wave[:4], is_array=True)
    if fg.get_field("Symmetry") is None:
        fg.set_field("Symmetry", "i", -1)
    fg.set_field("Units", "i", units[:2], is_array=True)
    return decode_funcgen_block(fg)


def decode_funcgen_block(fg: EWBBlock) -> dict[str, Any]:
    wrev = {1: "sine", 2: "triangle", 3: "square"}
    cur_mode = int(fg.get_value("Mode", 1) or 1)
    wave = [float(x) for x in (fg.get_value("Wave") or [1.0, 50.0, 10.0, 0.0])]
    while len(wave) < 4:
        wave.append(0.0)
    units = [int(x) for x in (fg.get_value("Units") or [0, 2])]
    while len(units) < 2:
        units.append(2)
    fu = FUNCGEN_FREQ_UNITS[max(0, min(len(FUNCGEN_FREQ_UNITS) - 1, units[0]))]
    au = FUNCGEN_AMP_UNITS[max(0, min(len(FUNCGEN_AMP_UNITS) - 1, units[1]))]
    return {
        "waveform": wrev.get(cur_mode, "sine"),
        "frequency_hz": wave[0] * fu[1],
        "frequency": f"{wave[0]:g} {fu[0]}",
        "duty_cycle_pct": wave[1],
        "amplitude_v": wave[2] * au[1],
        "amplitude": f"{wave[2]:g} {au[0]}",
        "offset_v": wave[3] * au[1],
        "offset": f"{wave[3]:g} {au[0]}",
        "raw": {"Mode": cur_mode, "Wave": wave[:4], "Units": units[:2]},
    }


def decode_all_inst_settings(tree: EWBBlock) -> dict[str, dict[str, Any]]:
    """Decode all `Circuit.InstSettings` blocks into a clean dict keyed by canonical instrument_type."""
    iset = tree.ensure_block("Circuit").get_block("InstSettings")
    if iset is None:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for inst_type, ewb_name in INST_EWB_NAME.items():
        blk = iset.get_block(ewb_name)
        if blk is None:
            continue
        if inst_type == "oscilloscope":
            out[inst_type] = decode_oscilloscope_block(blk)
        elif inst_type == "bode_plotter":
            out[inst_type] = decode_bode_block(blk)
        elif inst_type == "multimeter":
            out[inst_type] = decode_multimeter_block(blk)
        elif inst_type == "function_generator":
            out[inst_type] = decode_funcgen_block(blk)
        else:
            out[inst_type] = {
                ch.name: ch.value for ch in blk.children if isinstance(ch, EWBField)
            }
    return out


def apply_generic_instrument_settings(
    tree: EWBBlock,
    inst_type: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Apply friendly or raw settings dict to `Circuit.InstSettings.<Name>`."""
    norm = normalize_instrument_type(inst_type)
    if norm == "oscilloscope":
        known = {
            "timebase", "x_pos", "display_mode", "trigger_source", "trigger_level",
            "trigger_edge", "ch_a_scale", "ch_a_y_pos", "ch_a_coupling",
            "ch_b_scale", "ch_b_y_pos", "ch_b_coupling", "expanded",
        }
        kw = {k: v for k, v in settings.items() if k in known}
        if kw:
            return configure_oscilloscope_block(tree, **kw)
    elif norm == "bode_plotter":
        known = {
            "mode", "vertical_scale", "horizontal_scale", "freq_start", "freq_stop",
            "db_min", "db_max", "phase_min", "phase_max", "gain_min", "gain_max",
        }
        kw = {k: v for k, v in settings.items() if k in known}
        if kw:
            return configure_bode_block(tree, **kw)
    elif norm == "multimeter":
        known = {"mode", "input_type"}
        kw = {k: v for k, v in settings.items() if k in known}
        if kw:
            return configure_multimeter_block(tree, **kw)
    elif norm == "function_generator":
        known = {"waveform", "frequency", "duty_cycle", "amplitude", "offset"}
        kw = {k: v for k, v in settings.items() if k in known}
        if kw:
            return configure_funcgen_block(tree, **kw)

    # Fallback: write raw fields directly into the EWB InstSettings sub-block
    blk = tree.ensure_block("Circuit").ensure_block("InstSettings").ensure_block(INST_EWB_NAME[norm])
    for k, v in settings.items():
        existing = blk.get_field(k)
        if existing is not None:
            existing.value = v
        elif isinstance(v, list):
            if v and all(isinstance(x, int) for x in v):
                blk.set_field(k, "i", v, is_array=True)
            else:
                blk.set_field(k, "r", [float(x) for x in v], is_array=True)
        elif isinstance(v, int):
            blk.set_field(k, "i", v)
        elif isinstance(v, float):
            blk.set_field(k, "r", v)
        else:
            blk.set_field(k, "A", str(v))
    return decode_all_inst_settings(tree).get(norm, {})
