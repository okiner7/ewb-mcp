"""Stateful step-by-step circuit workbench session builder, editor, and validator.

Supports:
  - Creating blank EWB 5.12 sessions or opening any existing `.ewb` file.
  - Step-by-step mutations: add/move/remove components & instruments, set values/models,
    connect/disconnect pins (by index or pin name), configure instruments.
  - Electrical net extraction (Union-Find) and static circuit validation (ground check,
    floating pins, short-circuited voltage sources, isolated subgraphs, bad values).
  - Native `.ewb` serialization via EWBTree + codec (preserving original headers/models).
"""

from __future__ import annotations

import copy
import dataclasses
import math
import pathlib
import uuid
from typing import Any

from ewb_mcp.catalog import (
    COMPONENT_SPECS,
    ComponentSpec,
    FREQ_SCALE,
    PinSpec,
    lookup_by_ewb,
    parse_eng_value,
    resolve_spec,
)
from ewb_mcp.codec import EWBHeader, EncryptionType, decode_ewb_file, encode_ewb_file
from ewb_mcp.ewb_tree import EWBBlock, EWBField, parse_ewb_tree
from ewb_mcp.instruments import (
    INST_EWB_NAME,
    InstrumentWindowState,
    apply_generic_instrument_settings,
    configure_bode_block,
    configure_funcgen_block,
    configure_multimeter_block,
    configure_oscilloscope_block,
    decode_all_inst_settings,
    normalize_instrument_type,
    read_inst_windows,
    write_inst_windows,
)
from ewb_mcp.router import (
    DIR_DOWN,
    DIR_LEFT,
    DIR_RIGHT,
    DIR_UP,
    RouteStyle,
    ewb_element_bbox,
    ewb_pin_geometry,
    route_wire,
)


@dataclasses.dataclass
class ElementInstance:
    """A component, ExtComp, or virtual instrument placed on the workbench canvas."""

    ref_id: str
    type_id: str
    element_kind: str          # "Comp", "Instrument", "ExtComp"
    x: int
    y: int
    rotation: int = 0          # EWB rotation code 0..7 (0=0°, 1=90°, 2=180°, 3=270°, 4..7=mirrored)
    part_num: int | None = None
    ext_name: str | None = None
    values: list[float] = dataclasses.field(default_factory=list)
    units: list[int] = dataclasses.field(default_factory=list)
    model_name: str = ""
    raw_block: EWBBlock | None = None  # Preserved when opened from an existing .ewb

    @property
    def spec(self) -> ComponentSpec | None:
        try:
            return resolve_spec(self.type_id)
        except KeyError:
            return lookup_by_ewb(self.element_kind, self.part_num, self.ext_name)

    def resolve_pin(self, pin: int | str) -> PinSpec:
        spec = self.spec
        if isinstance(pin, int):
            if spec and spec.pins:
                for p in spec.pins:
                    if p.index == pin:
                        return p
            return PinSpec(pin, str(pin), 0, 0)
        pin_s = str(pin).strip()
        if spec and spec.pins:
            for p in spec.pins:
                if p.name.lower() == pin_s.lower():
                    return p
            # Friendly pin aliases (e.g. 'A'/'K' -> 'anode'/'cathode', 'gnd' -> 'G')
            alias_map = {"a": "anode", "k": "cathode", "c": "cathode"}
            mapped = alias_map.get(pin_s.lower())
            if mapped:
                for p in spec.pins:
                    if p.name.lower() == mapped:
                        return p
        if pin_s.isdigit():
            return self.resolve_pin(int(pin_s))
        if spec and spec.pins:
            valid = ", ".join(f"{p.index}:{p.name}" for p in spec.pins)
            raise ValueError(f"Unknown pin {pin!r} on {self.ref_id} ({self.type_id}). Valid: {valid}")
        raise ValueError(f"Unknown pin {pin!r} on {self.ref_id} (no pin definitions)")

    def pin_position(self, pin: int | str) -> tuple[int, int]:
        """Return absolute (x, y) canvas position of a pin taking rotation into account."""
        ps = self.resolve_pin(pin)
        dx, dy = _rotate_offset(ps.dx, ps.dy, self.rotation)
        return self.x + dx, self.y + dy

    def primary_si_value(self) -> float | None:
        if not self.values:
            return None
        spec = self.spec
        unit_idx = self.units[0] if self.units else 0
        if spec and spec.unit_scale:
            return spec.unit_scale.to_si(self.values[0], unit_idx)
        return self.values[0]

    def display_value(self) -> str:
        spec = self.spec
        if self.type_id == "ac_voltage" and len(self.values) >= 2:
            v_str = spec.unit_scale.format_value(
                self.values[0], self.units[0] if self.units else 2, "V"
            ) if spec and spec.unit_scale else f"{self.values[0]:g}V"
            f_str = FREQ_SCALE.format_value(
                self.values[1], self.units[1] if len(self.units) > 1 else 0, "Hz"
            )
            return f"{v_str} {f_str}"
        if self.type_id == "ac_current" and len(self.values) >= 2:
            i_str = spec.unit_scale.format_value(
                self.values[0], self.units[0] if self.units else 2, "A"
            ) if spec and spec.unit_scale else f"{self.values[0]:g}A"
            f_str = FREQ_SCALE.format_value(
                self.values[1], self.units[1] if len(self.units) > 1 else 0, "Hz"
            )
            return f"{i_str} {f_str}"
        if self.values and spec and spec.unit_scale:
            return spec.unit_scale.format_value(
                self.values[0], self.units[0] if self.units else 0, spec.unit_symbol
            )
        if self.model_name:
            return self.model_name
        if self.values and self.type_id not in ("ground", "connector", "node_marker"):
            return f"{self.values[0]:g}"
        return ""

    def to_summary(self) -> dict[str, Any]:
        spec = self.spec
        pins_out: list[dict[str, Any]] = []
        for p in (spec.pins if spec else ()):
            px, py, _ = ewb_pin_geometry(self, p.index)
            pins_out.append({"index": p.index, "name": p.name, "x": px, "y": py})
        return {
            "ref_id": self.ref_id,
            "type_id": self.type_id,
            "element_kind": self.element_kind,
            "x": self.x,
            "y": self.y,
            "rotation": self.rotation,
            "value": self.display_value(),
            "model": self.model_name,
            "pins": pins_out,
        }


@dataclasses.dataclass
class WireConnection:
    """An electrical wire between two element pins."""

    from_ref: str
    from_pin: int
    to_ref: str
    to_pin: int
    color: int = 0
    net_name: str = ""
    segs: list[tuple[int, int]] = dataclasses.field(default_factory=list)
    route: RouteStyle = "auto"
    waypoints: list[tuple[int, int]] = dataclasses.field(default_factory=list)
    preserve_segs: bool = False

    def to_summary(self) -> dict[str, Any]:
        return {
            "from": f"{self.from_ref}.{self.from_pin}",
            "to": f"{self.to_ref}.{self.to_pin}",
            "net": self.net_name,
            "color": self.color,
            "route": self.route,
        }


@dataclasses.dataclass
class ValidationIssue:
    severity: str  # "error" or "warning"
    code: str
    message: str
    refs: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "refs": self.refs,
        }


def _rotate_offset(dx: int, dy: int, rotation: int) -> tuple[int, int]:
    rot = rotation & 3
    mirrored = bool(rotation & 4)
    if mirrored:
        dx = -dx
    if rot == 0:
        return dx, dy
    if rot == 1:
        return -dy, dx
    if rot == 2:
        return -dx, -dy
    return dy, -dx


def _compute_manhattan_segs(x1: int, y1: int, x2: int, y2: int) -> list[tuple[int, int]]:
    """Compute orthogonal EWB Cartesian wire segments (1=+X, 2=+Y/UP, 4=-X, 8=-Y/DOWN)."""
    segs: list[tuple[int, int]] = []
    dx = x2 - x1
    dy = y2 - y1
    if dx != 0:
        segs.append((DIR_RIGHT if dx > 0 else DIR_LEFT, abs(dx)))
    if dy != 0:
        segs.append((DIR_UP if dy > 0 else DIR_DOWN, abs(dy)))
    if not segs:
        segs.append((DIR_RIGHT, 1))
    return segs


def _default_project_tree(
    zoom: int = 100,
    show_values: bool = True,
    show_labels: bool = False,
    show_models: bool = True,
) -> EWBBlock:
    """Return a clean EWB 5.12 Project_5_1 skeleton matching DEFAULT.EWB."""
    # EWB 5.12 Preferences.Mode bits: 0x10 (16)=Values & Models, 0x20 (32)=RefIDs/Labels
    mode = (16 if (show_values or show_models) else 0) | (32 if show_labels else 0)
    skeleton = f"""Project_5_1 
{{ 
  CircuitHeader 
  {{ 
    InternalCircuitVersion i 511 
    ZoomFactor i {int(zoom)} 
    VersionSpecific 
    {{ 
      SerialNo R "EWB-MCP-512" 
      Version R "Version 5.12" 
    }}
    Library 
    {{ 
      Name R "$" 
    }}
    PrintSettings 
    {{ 
      Choices i:13 0 0 0 0 0 0 0 0 0 0 0 0 0 
      WkSpacePageBrk i 0 
      MacroPageBrk i 0 
      PrintZoom i 2000 
    }}
  }}
  Circuit 
  {{ 
    Preferences 
    {{ 
      Mode i {mode} 
      Info i:10 1 0 100 1 0 1 1 1 10485760 0 
      ShowNodes i 0 
      Fonts 
      {{ 
        Label 
        {{ 
          Name R "Arial" 
          Size i -15 
          Type i 0 
          Color i 16711680 
        }}
        Model 
        {{ 
          Name R "Arial" 
          Size i -15 
          Type i 0 
          Color i 16711680 
        }}
      }}
      Wiring 
      {{ 
        Manual i 0 
        Auto i 1 
        AutoModed i 0 
        Reroute i 0 
        Still i 0 
        AutoDelete i 1 
      }}
    }}
    Elements 
    {{ 
    }}
    Wires 
    {{ 
    }}
    InstSettings 
    {{ 
      MultiMeter 
      {{ 
        Mode i 2 
        InpType i 2 
        Value r:4 1 1 0.01 1 
        Scale i:4 1 3 0 2 
      }}
      FuncGen 
      {{ 
        Mode i 1 
        Wave r:4 1 50 10 0 
        Symmetry i -1 
        Units i:2 0 2 
      }}
      Oscilloscope 
      {{ 
        Pos i:6 0 29 1 4 0 1 
        Value i:6 17 0 3 17 0 3 
        Size i 0 
      }}
      Bode 
      {{ 
        Data i:15 -1 -1 0 30 0 10 0 30 1 1 1 10 0 10 4 
      }}
      WordGen 
      {{ 
        Pattern 
        {{ 
          Initial i 0 
          Final i 999 
        }}
        Data i:5 3 1 1 10 1 
      }}
      TruthTable 
      {{ 
        BoolExpr A "" 
        Mask i 0 
      }}
      LogicAnalyzer 
      {{ 
        Values i:5 1 21 0 2 2 
        ClockMode i 0 
        Pattern A "xxxxxxxxxxxxxxxx" 
        Pattern A "xxxxxxxxxxxxxxxx" 
        Pattern A "xxxxxxxxxxxxxxxx" 
        ClksPerDiv i 0 
      }}
    }}
  }}
}}
"""
    return parse_ewb_tree(skeleton)


class CircuitSession:
    """In-memory mutable workbench circuit session."""

    def __init__(
        self,
        session_id: str,
        name: str = "untitled",
        description: str = "",
        header: EWBHeader | None = None,
        template_tree: EWBBlock | None = None,
        source_path: pathlib.Path | None = None,
        zoom: int = 100,
        show_values: bool = True,
        show_labels: bool = False,
        show_models: bool = True,
    ) -> None:
        self.session_id = session_id
        self.name = name
        self.header = header or EWBHeader(description=description, encryption_type=2)
        self.template_tree = template_tree or _default_project_tree(
            zoom=zoom,
            show_values=show_values,
            show_labels=show_labels,
            show_models=show_models,
        )
        self.source_path = source_path
        self.elements: list[ElementInstance] = []
        self.wires: list[WireConnection] = []
        self.custom_spice_models: dict[str, str] = {}  # name -> raw .MODEL/.SUBCKT text
        self.instrument_settings: dict[str, dict[str, Any]] = {}
        self.instrument_windows: dict[str, InstrumentWindowState] = read_inst_windows(self.template_tree)
        self._inst_windows_dirty = False
        self._grid_col = 0
        self._grid_row = 0

    def set_display_options(
        self,
        *,
        zoom: int | None = None,
        show_values: bool | None = None,
        show_labels: bool | None = None,
        show_models: bool | None = None,
    ) -> dict[str, Any]:
        """Update EWB ZoomFactor and Preferences.Mode display flags."""
        hdr = self.template_tree.ensure_block("CircuitHeader")
        if zoom is not None:
            hdr.set_field("ZoomFactor", "i", int(zoom))
        prefs = self.template_tree.ensure_block("Circuit").ensure_block("Preferences")
        mode = int(prefs.get_value("Mode", 16) or 16)
        if show_values is not None or show_models is not None:
            on = bool(show_values) if show_values is not None else bool(show_models)
            mode = (mode | 16) if on else (mode & ~16)
        if show_labels is not None:
            mode = (mode | 32) if show_labels else (mode & ~32)
        prefs.set_field("Mode", "i", mode)
        return {
            "zoom": hdr.get_value("ZoomFactor", 100),
            "mode": mode,
            "show_values": bool(mode & 16),
            "show_labels": bool(mode & 32),
            "show_models": bool(mode & 16),
        }

    def get_element(self, ref_id: str) -> ElementInstance:
        for el in self.elements:
            if el.ref_id.lower() == ref_id.strip().lower():
                return el
        raise KeyError(f"Element {ref_id!r} not found in session {self.session_id!r}")

    def _next_ref_id(self, prefix: str) -> str:
        existing = {el.ref_id.upper() for el in self.elements}
        idx = 1
        while f"{prefix}{idx}".upper() in existing:
            idx += 1
        return f"{prefix}{idx}"

    def _next_auto_pos(self, is_instrument: bool = False) -> tuple[int, int]:
        if is_instrument:
            inst_count = sum(1 for e in self.elements if e.element_kind == "Instrument")
            return 1000 + inst_count * 160, 500
        x = 960 + self._grid_col * 160
        y = 660 + self._grid_row * 120
        self._grid_col += 1
        if self._grid_col >= 5:
            self._grid_col = 0
            self._grid_row += 1
        return x, y

    def add_component(
        self,
        component_type: str,
        ref_id: str | None = None,
        value: str | float | int | None = None,
        model: str | None = None,
        x: int | None = None,
        y: int | None = None,
        rotation: int = 0,
        freq: str | float | int | None = None,
        phase: float | None = None,
    ) -> ElementInstance:
        spec = resolve_spec(component_type)
        if spec.element_kind == "Instrument":
            return self.add_instrument(component_type, ref_id=ref_id, x=x, y=y)

        rid = ref_id.strip() if ref_id else self._next_ref_id(spec.ref_prefix)
        if any(e.ref_id.lower() == rid.lower() for e in self.elements):
            raise ValueError(f"Duplicate RefID {rid!r} already exists in session {self.session_id!r}")

        if x is None or y is None:
            ax, ay = self._next_auto_pos(is_instrument=False)
            x = ax if x is None else int(x)
            y = ay if y is None else int(y)

        vals = list(spec.default_values)
        units = list(spec.default_units)
        model_name = model if model is not None else spec.default_model

        el = ElementInstance(
            ref_id=rid,
            type_id=spec.type_id,
            element_kind=spec.element_kind,
            x=int(x),
            y=int(y),
            rotation=int(rotation),
            part_num=spec.part_num,
            ext_name=spec.ext_name,
            values=vals,
            units=units,
            model_name=model_name,
        )
        if value is not None or freq is not None or phase is not None:
            self._apply_value_update(el, value=value, freq=freq, phase=phase, model=model)
        self.elements.append(el)
        return el

    def add_instrument(
        self,
        instrument_type: str,
        ref_id: str | None = None,
        x: int | None = None,
        y: int | None = None,
    ) -> ElementInstance:
        spec = resolve_spec(instrument_type)
        if spec.element_kind != "Instrument":
            raise ValueError(f"{instrument_type!r} is a {spec.element_kind}, not an Instrument")

        rid = ref_id.strip() if ref_id else self._next_ref_id(spec.ref_prefix)
        if any(e.ref_id.lower() == rid.lower() for e in self.elements):
            raise ValueError(f"Duplicate RefID {rid!r} already exists in session {self.session_id!r}")

        if x is None or y is None:
            ax, ay = self._next_auto_pos(is_instrument=True)
            x = ax if x is None else int(x)
            y = ay if y is None else int(y)

        el = ElementInstance(
            ref_id=rid,
            type_id=spec.type_id,
            element_kind="Instrument",
            x=int(x),
            y=int(y),
            rotation=0,
            part_num=spec.part_num,
        )
        self.elements.append(el)
        return el

    def resolve_instrument_type(self, instrument: str) -> str:
        """Resolve an instrument identifier (either a session `ref_id` like 'Scope1' or type/alias like 'oscilloscope')."""
        for el in self.elements:
            if el.ref_id.lower() == instrument.strip().lower() and el.element_kind == "Instrument":
                return normalize_instrument_type(el.type_id)
        return normalize_instrument_type(instrument)

    def open_instrument_window(
        self,
        instrument: str,
        *,
        x: int | None = None,
        y: int | None = None,
        expanded: bool | None = None,
        placement: str | None = "right",
    ) -> dict[str, Any]:
        """Mark an instrument's floating window as open in `InstPos`, positioning it cleanly."""
        inst_type = self.resolve_instrument_type(instrument)
        st = self.instrument_windows.setdefault(inst_type, InstrumentWindowState(instrument_type=inst_type))
        st.visible = True
        if expanded is not None and inst_type == "oscilloscope":
            st.expanded = bool(expanded)
            osc_blk = self.template_tree.ensure_block("Circuit").ensure_block("InstSettings").ensure_block("Oscilloscope")
            osc_blk.set_field("Size", "i", 1 if st.expanded else 0)
        if x is not None or y is not None:
            if x is not None:
                st.x = max(0, int(x))
            if y is not None:
                st.y = max(0, int(y))
        elif placement in ("right", "bottom"):
            # Auto-place cleanly without overlapping existing open windows or the bottom scrollbar
            self._inst_windows_dirty = True
            self.arrange_instrument_windows(placement=placement)
            return st.to_dict()
        else:
            # Ensure default position sits inside clean canvas region (above bottom scrollbar)
            if st.y < 110:
                st.x = 640
                st.y = 360
        self._inst_windows_dirty = True
        write_inst_windows(self.template_tree, self.instrument_windows)
        return st.to_dict()

    def close_instrument_window(self, instrument: str) -> dict[str, Any]:
        """Mark an instrument's floating window as closed/hidden in `InstPos`."""
        inst_type = self.resolve_instrument_type(instrument)
        st = self.instrument_windows.setdefault(inst_type, InstrumentWindowState(instrument_type=inst_type))
        st.visible = False
        self._inst_windows_dirty = True
        write_inst_windows(self.template_tree, self.instrument_windows)
        return st.to_dict()

    def arrange_instrument_windows(
        self,
        placement: str = "right",
        gap: int = 16,
    ) -> list[dict[str, Any]]:
        """Tile all open floating instrument windows cleanly beside/below the schematic without overlap.

        Uses EWB's MDI Cartesian coords (`x` from left edge, `y` up from bottom of MDI client area
        in a 1280x960 Wine Virtual Desktop; `y >= 110` keeps dialogs cleanly above the bottom scrollbar).
        """
        open_wins = [st for st in self.instrument_windows.values() if st.visible]
        if not open_wins:
            return []

        if placement == "bottom":
            cur_x = 40
            cur_y = 110
            row_max_h = 0
            for st in open_wins:
                w, h = st.estimated_size()
                if cur_x + w > 1160 and cur_x > 40:
                    cur_x = 40
                    cur_y += row_max_h + gap
                    row_max_h = 0
                st.x = cur_x
                st.y = min(cur_y, max(110, 740 - h))
                cur_x += w + gap
                row_max_h = max(row_max_h, h)
        else:
            # "right": stack open instrument windows vertically along the right side of the canvas
            # Keep x <= 520 so EWB 5.12 never clamps the dialog back to x=0 on initial MDI load
            cur_top_y = 640
            for st in open_wins:
                w, h = st.estimated_size()
                st.x = max(40, min(520, 1140 - w))
                st.y = max(110, cur_top_y - h)
                cur_top_y = st.y - gap

        self._inst_windows_dirty = True
        write_inst_windows(self.template_tree, self.instrument_windows)
        return [st.to_dict() for st in open_wins]

    def get_instrument_windows(self) -> dict[str, Any]:
        """Return placed instruments, floating window states (`InstPos`), and decoded `InstSettings`."""
        placed = [
            {
                "ref_id": el.ref_id,
                "type_id": el.type_id,
                "x": el.x,
                "y": el.y,
            }
            for el in self.elements
            if el.element_kind == "Instrument"
        ]
        settings = decode_all_inst_settings(self.template_tree)
        return {
            "session_id": self.session_id,
            "placed_instruments": placed,
            "open_windows": [st.to_dict() for st in self.instrument_windows.values() if st.visible],
            "windows": {k: v.to_dict() for k, v in self.instrument_windows.items()},
            "settings": settings,
        }

    def configure_oscilloscope(
        self,
        *,
        timebase: str | float | int | None = None,
        x_pos: float | None = None,
        display_mode: str | None = None,
        trigger_source: str | None = None,
        trigger_level: float | None = None,
        trigger_edge: str | None = None,
        ch_a_scale: str | float | int | None = None,
        ch_a_y_pos: float | None = None,
        ch_a_coupling: str | None = None,
        ch_b_scale: str | float | int | None = None,
        ch_b_y_pos: float | None = None,
        ch_b_coupling: str | None = None,
        expanded: bool | None = None,
    ) -> dict[str, Any]:
        res = configure_oscilloscope_block(
            self.template_tree,
            timebase=timebase,
            x_pos=x_pos,
            display_mode=display_mode,
            trigger_source=trigger_source,
            trigger_level=trigger_level,
            trigger_edge=trigger_edge,
            ch_a_scale=ch_a_scale,
            ch_a_y_pos=ch_a_y_pos,
            ch_a_coupling=ch_a_coupling,
            ch_b_scale=ch_b_scale,
            ch_b_y_pos=ch_b_y_pos,
            ch_b_coupling=ch_b_coupling,
            expanded=expanded,
        )
        if expanded is not None:
            self.instrument_windows["oscilloscope"].expanded = bool(expanded)
            self._inst_windows_dirty = True
        return res

    def configure_bode_plotter(
        self,
        *,
        mode: str | None = None,
        vertical_scale: str | None = None,
        horizontal_scale: str | None = None,
        freq_start: str | float | int | None = None,
        freq_stop: str | float | int | None = None,
        db_min: float | None = None,
        db_max: float | None = None,
        phase_min: float | None = None,
        phase_max: float | None = None,
        gain_min: float | None = None,
        gain_max: float | None = None,
    ) -> dict[str, Any]:
        return configure_bode_block(
            self.template_tree,
            mode=mode,
            vertical_scale=vertical_scale,
            horizontal_scale=horizontal_scale,
            freq_start=freq_start,
            freq_stop=freq_stop,
            db_min=db_min,
            db_max=db_max,
            phase_min=phase_min,
            phase_max=phase_max,
            gain_min=gain_min,
            gain_max=gain_max,
        )

    def configure_multimeter(
        self,
        *,
        mode: str | None = None,
        input_type: str | None = None,
    ) -> dict[str, Any]:
        return configure_multimeter_block(
            self.template_tree,
            mode=mode,
            input_type=input_type,
        )

    def configure_funcgen(
        self,
        *,
        waveform: str | None = None,
        frequency: str | float | int | None = None,
        duty_cycle: float | None = None,
        amplitude: str | float | int | None = None,
        offset: str | float | int | None = None,
    ) -> dict[str, Any]:
        return configure_funcgen_block(
            self.template_tree,
            waveform=waveform,
            frequency=frequency,
            duty_cycle=duty_cycle,
            amplitude=amplitude,
            offset=offset,
        )

    def configure_instrument(self, ref_id: str, settings: dict[str, Any]) -> dict[str, Any]:
        inst_type = self.resolve_instrument_type(ref_id)
        updated = apply_generic_instrument_settings(self.template_tree, inst_type, settings)
        cur = self.instrument_settings.setdefault(inst_type, {})
        cur.update(settings)
        return updated

    def set_value(
        self,
        ref_id: str,
        value: str | float | int | None = None,
        model: str | None = None,
        freq: str | float | int | None = None,
        phase: float | None = None,
    ) -> ElementInstance:
        el = self.get_element(ref_id)
        self._apply_value_update(el, value=value, freq=freq, phase=phase, model=model)
        return el

    def _apply_value_update(
        self,
        el: ElementInstance,
        value: str | float | int | None = None,
        freq: str | float | int | None = None,
        phase: float | None = None,
        model: str | None = None,
    ) -> None:
        spec = el.spec
        if model is not None:
            el.model_name = model

        if value is not None:
            si_val = parse_eng_value(value)
            if not el.values:
                el.values = [0.0]
            if not el.units:
                el.units = [0]
            if spec and spec.unit_scale:
                scaled, unit_idx = spec.unit_scale.from_si(si_val)
                el.values[0] = scaled
                el.units[0] = unit_idx
            else:
                el.values[0] = si_val

        if freq is not None:
            si_freq = parse_eng_value(freq)
            while len(el.values) < 2:
                el.values.append(0.0)
            while len(el.units) < 2:
                el.units.append(0)
            scaled_f, f_unit = FREQ_SCALE.from_si(si_freq)
            el.values[1] = scaled_f
            el.units[1] = f_unit

        if phase is not None:
            while len(el.values) < 3:
                el.values.append(0.0)
            el.values[2] = float(phase)

    def move_component(
        self,
        ref_id: str,
        x: int,
        y: int,
        rotation: int | None = None,
    ) -> ElementInstance:
        el = self.get_element(ref_id)
        el.x = int(x)
        el.y = int(y)
        if rotation is not None:
            el.rotation = int(rotation)
        # Re-route attached wires using exact EWB pin geometry
        for w in self.wires:
            if w.from_ref == el.ref_id or w.to_ref == el.ref_id:
                w.preserve_segs = False
                w.segs = route_wire(
                    self.get_element(w.from_ref),
                    w.from_pin,
                    self.get_element(w.to_ref),
                    w.to_pin,
                    self.elements,
                    route=w.route,
                    waypoints=w.waypoints or None,
                )
        return el

    def align_pin(
        self,
        ref_id: str,
        pin: int | str,
        target_x: int,
        target_y: int,
        rotation: int | None = None,
    ) -> ElementInstance:
        """Position an element so its exact EWB pin sits at `(target_x, target_y)`."""
        el = self.get_element(ref_id)
        if rotation is not None:
            el.rotation = int(rotation)
        p = el.resolve_pin(pin)
        px, py, _ = ewb_pin_geometry(el, p.index)
        dx = target_x - px
        dy = target_y - py
        return self.move_component(ref_id, el.x + dx, el.y + dy, rotation=el.rotation)

    def remove_element(self, ref_id: str) -> bool:
        el = self.get_element(ref_id)
        self.elements = [e for e in self.elements if e.ref_id != el.ref_id]
        self.wires = [
            w for w in self.wires if w.from_ref != el.ref_id and w.to_ref != el.ref_id
        ]
        self._recompute_nets()
        return True

    def connect_pins(
        self,
        from_ref: str,
        from_pin: int | str,
        to_ref: str,
        to_pin: int | str,
        color: int = 0,
        route: RouteStyle = "auto",
        waypoints: list[tuple[int, int]] | list[list[int]] | None = None,
    ) -> WireConnection:
        e1 = self.get_element(from_ref)
        e2 = self.get_element(to_ref)
        p1 = e1.resolve_pin(from_pin)
        p2 = e2.resolve_pin(to_pin)

        if e1.ref_id == e2.ref_id and p1.index == p2.index:
            raise ValueError(f"Cannot connect pin {e1.ref_id}.{p1.name} to itself")

        wps = [(int(pt[0]), int(pt[1])) for pt in waypoints] if waypoints else []

        # Deduplicate identical connections (updating routing if re-specified)
        for existing in self.wires:
            a = (existing.from_ref, existing.from_pin, existing.to_ref, existing.to_pin)
            b = (e1.ref_id, p1.index, e2.ref_id, p2.index)
            if a == b or a == (b[2], b[3], b[0], b[1]):
                existing.route = route
                existing.waypoints = wps
                existing.color = color
                existing.preserve_segs = False
                existing.segs = route_wire(
                    self.get_element(existing.from_ref),
                    existing.from_pin,
                    self.get_element(existing.to_ref),
                    existing.to_pin,
                    self.elements,
                    route=route,
                    waypoints=wps or None,
                )
                return existing

        segs = route_wire(
            e1, p1.index, e2, p2.index, self.elements, route=route, waypoints=wps or None
        )
        wire = WireConnection(
            from_ref=e1.ref_id,
            from_pin=p1.index,
            to_ref=e2.ref_id,
            to_pin=p2.index,
            color=color,
            segs=segs,
            route=route,
            waypoints=wps,
            preserve_segs=False,
        )
        self.wires.append(wire)
        self._recompute_nets()
        return wire

    def reroute_wires(self) -> None:
        """Recompute clean orthogonal wire paths for all non-preserved wires."""
        for w in self.wires:
            if w.preserve_segs:
                continue
            try:
                e1 = self.get_element(w.from_ref)
                e2 = self.get_element(w.to_ref)
            except KeyError:
                continue
            w.segs = route_wire(
                e1,
                w.from_pin,
                e2,
                w.to_pin,
                self.elements,
                route=w.route,
                waypoints=w.waypoints or None,
            )

    def auto_center_to_viewport(self, target_x: int = 1120, target_y: int = 800) -> tuple[int, int]:
        """Translate circuit into EWB 5.12's default visible viewport if outside it."""
        if not self.elements:
            return 0, 0
        xs = [e.x for e in self.elements]
        ys = [e.y for e in self.elements]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        # EWB 5.12 default viewport comfortably shows x in [720..1580], y in [500..1080]
        if 720 <= min_x and max_x <= 1580 and 500 <= min_y and max_y <= 1080:
            return 0, 0
        dx = target_x - (min_x + max_x) // 2
        dy = target_y - (min_y + max_y) // 2
        for el in self.elements:
            el.x += dx
            el.y += dy
        for w in self.wires:
            if w.waypoints:
                w.waypoints = [(wx + dx, wy + dy) for wx, wy in w.waypoints]
        return dx, dy

    def disconnect_pins(
        self,
        from_ref: str,
        from_pin: int | str,
        to_ref: str,
        to_pin: int | str,
    ) -> int:
        e1 = self.get_element(from_ref)
        e2 = self.get_element(to_ref)
        p1 = e1.resolve_pin(from_pin).index
        p2 = e2.resolve_pin(to_pin).index
        before = len(self.wires)
        self.wires = [
            w
            for w in self.wires
            if not (
                (w.from_ref == e1.ref_id and w.from_pin == p1 and w.to_ref == e2.ref_id and w.to_pin == p2)
                or (w.from_ref == e2.ref_id and w.from_pin == p2 and w.to_ref == e1.ref_id and w.to_pin == p1)
            )
        ]
        removed = before - len(self.wires)
        if removed:
            self._recompute_nets()
        return removed

    def compute_nets(self) -> dict[tuple[str, int], str]:
        """Compute canonical electrical net name for every (ref_id, pin_idx).

        Ground elements (PartNum 8) force their entire connected net to name '0'.
        Connector junctions (PartNum 9) electrically tie all 4 of their pins together.
        """
        parent: dict[tuple[str, int], tuple[str, int]] = {}

        def find(k: tuple[str, int]) -> tuple[str, int]:
            parent.setdefault(k, k)
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        def union(a: tuple[str, int], b: tuple[str, int]) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        # Register all pins & short all pins inside Connector junctions (PartNum 9)
        ground_keys: list[tuple[str, int]] = []
        for el in self.elements:
            spec = el.spec
            pin_indices = [p.index for p in spec.pins] if spec and spec.pins else []
            for pi in pin_indices:
                find((el.ref_id, pi))
            if el.type_id == "ground":
                ground_keys.append((el.ref_id, 0))
            elif el.type_id == "connector" and len(pin_indices) >= 2:
                for pi in pin_indices[1:]:
                    union((el.ref_id, pin_indices[0]), (el.ref_id, pi))

        # Union wire endpoints
        for w in self.wires:
            union((w.from_ref, w.from_pin), (w.to_ref, w.to_pin))

        # All grounds share net "0"
        if len(ground_keys) >= 2:
            for gk in ground_keys[1:]:
                union(ground_keys[0], gk)

        ground_root = find(ground_keys[0]) if ground_keys else None

        # Assign deterministic net names: "0" for ground, "1", "2", ... for other nets
        root_to_name: dict[tuple[str, int], str] = {}
        if ground_root is not None:
            root_to_name[ground_root] = "0"

        next_net = 1
        pin_to_net: dict[tuple[str, int], str] = {}
        # Deterministic ordering by element list order and pin index
        ordered_keys: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()
        for el in self.elements:
            spec = el.spec
            for p in (spec.pins if spec else ()):
                k = (el.ref_id, p.index)
                if k not in seen:
                    ordered_keys.append(k)
                    seen.add(k)
        for k in parent:
            if k not in seen:
                ordered_keys.append(k)
                seen.add(k)

        for k in ordered_keys:
            r = find(k)
            if r not in root_to_name:
                root_to_name[r] = str(next_net)
                next_net += 1
            pin_to_net[k] = root_to_name[r]
        return pin_to_net

    def _recompute_nets(self) -> None:
        nets = self.compute_nets()
        for w in self.wires:
            w.net_name = nets.get((w.from_ref, w.from_pin), "1")

    def validate(self) -> list[ValidationIssue]:
        """Run static electrical and schematic sanity checks on the session."""
        issues: list[ValidationIssue] = []
        nets = self.compute_nets()

        if not self.elements:
            issues.append(ValidationIssue("warning", "EMPTY_CIRCUIT", "Circuit has no components yet."))
            return issues

        # 1. Ground check
        has_ground = any(e.type_id == "ground" for e in self.elements)
        if not has_ground:
            issues.append(
                ValidationIssue(
                    "error",
                    "MISSING_GROUND",
                    "No ground (GND) component present; SPICE and EWB require a reference node 0.",
                )
            )

        # 2. Track connected pins & per-pin wire counts
        connected_pins: set[tuple[str, int]] = set()
        pin_wire_counts: dict[tuple[str, int], int] = {}
        for w in self.wires:
            for key in ((w.from_ref, w.from_pin), (w.to_ref, w.to_pin)):
                connected_pins.add(key)
                pin_wire_counts[key] = pin_wire_counts.get(key, 0) + 1

        # 3. Element-level electrical & layout checks
        _vertical_passives = frozenset({"resistor", "capacitor", "inductor", "diode", "zener", "led"})
        for el in self.elements:
            spec = el.spec

            # Layout check: duplicate wires attached to the same directional pin of a connector (CONN)
            if el.type_id == "connector":
                used_pins = {p_idx for (r_id, p_idx), cnt in pin_wire_counts.items() if r_id == el.ref_id and cnt > 0}
                for p_idx in range(4):
                    cnt = pin_wire_counts.get((el.ref_id, p_idx), 0)
                    if cnt > 1 and len(used_pins) < 4:
                        pname = spec.pins[p_idx].name if spec and p_idx < len(spec.pins) else str(p_idx)
                        issues.append(
                            ValidationIssue(
                                "warning",
                                "DUPLICATE_CONNECTOR_PIN",
                                f"Connector {el.ref_id}.{pname} has {cnt} wires attached while another directional pin is free; split branches across left/up/right/down for straight wiring.",
                                [el.ref_id],
                            )
                        )
                continue

            if el.type_id == "node_marker":
                continue

            # Layout check: rotation=1 on vertical two-pin passives causes wire loops in EWB 5.12
            if el.type_id in _vertical_passives and el.rotation == 1:
                issues.append(
                    ValidationIssue(
                        "warning",
                        "ROTATION_1_VERTICAL_PASSIVE",
                        f"{el.ref_id} ({el.type_id}) uses rotation=1 (pin 1 on BOTTOM, pin 2 on TOP). Prefer rotation=7 (pin 1 TOP, pin 2 BOTTOM) to avoid wire loops.",
                        [el.ref_id],
                    )
                )

            # Value checks for passives
            if el.type_id in ("resistor", "capacitor", "inductor"):
                val = el.primary_si_value()
                if val is None or val <= 0:
                    issues.append(
                        ValidationIssue(
                            "error",
                            "INVALID_VALUE",
                            f"{el.ref_id} ({el.type_id}) must have a positive value (got {val}).",
                            [el.ref_id],
                        )
                    )

            # Short-circuited voltage source check
            if el.type_id in ("dc_voltage", "ac_voltage"):
                n0 = nets.get((el.ref_id, 0))
                n1 = nets.get((el.ref_id, 1))
                if n0 is not None and n0 == n1:
                    issues.append(
                        ValidationIssue(
                            "error",
                            "SHORTED_VOLTAGE_SOURCE",
                            f"Voltage source {el.ref_id} has both terminals shorted on net {n0}.",
                            [el.ref_id],
                        )
                    )

            # Floating pins check (instruments allow unused channels like Scope B/T)
            if spec and spec.pins and el.element_kind != "Instrument":
                unconnected = [
                    p.name for p in spec.pins if (el.ref_id, p.index) not in connected_pins
                ]
                if len(unconnected) == len(spec.pins):
                    issues.append(
                        ValidationIssue(
                            "warning",
                            "DISCONNECTED_ELEMENT",
                            f"{el.ref_id} ({el.type_id}) has no wired connections.",
                            [el.ref_id],
                        )
                    )
                elif unconnected:
                    issues.append(
                        ValidationIssue(
                            "warning",
                            "FLOATING_PIN",
                            f"{el.ref_id} ({el.type_id}) has unconnected pin(s): {', '.join(unconnected)}.",
                            [el.ref_id],
                        )
                    )

        # 4. Layout check: overlapping component bodies (ignoring connectors & node markers)
        body_els = [e for e in self.elements if e.type_id not in ("connector", "node_marker")]
        bboxes = [(e, ewb_element_bbox(e)) for e in body_els]
        for i in range(len(bboxes)):
            e1, (ax0, ay0, ax1, ay1) = bboxes[i]
            for j in range(i + 1, len(bboxes)):
                e2, (bx0, by0, bx1, by1) = bboxes[j]
                if ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0:
                    issues.append(
                        ValidationIssue(
                            "warning",
                            "OVERLAPPING_ELEMENTS",
                            f"Component bodies of {e1.ref_id} and {e2.ref_id} overlap on the schematic canvas.",
                            [e1.ref_id, e2.ref_id],
                        )
                    )

        return issues

    def build_batch(
        self,
        *,
        elements: list[dict[str, Any]] | None = None,
        aligns: list[dict[str, Any]] | None = None,
        wires: list[dict[str, Any]] | None = None,
        display_options: dict[str, Any] | None = None,
        instrument_configs: dict[str, dict[str, Any]] | None = None,
        open_windows: list[str | dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Assemble multiple components, instruments, pin alignments, wires, and display/window settings in one call."""
        if display_options:
            self.set_display_options(
                zoom=display_options.get("zoom"),
                show_values=display_options.get("show_values"),
                show_labels=display_options.get("show_labels"),
                show_models=display_options.get("show_models"),
            )

        added_elements: list[dict[str, Any]] = []
        for item in (elements or []):
            kind = str(item.get("kind", "")).strip().lower()
            comp_type = item.get("type") or item.get("component_type") or item.get("instrument_type")
            if not comp_type:
                raise ValueError(f"Element entry missing 'type': {item!r}")
            spec = resolve_spec(str(comp_type))
            if kind == "instrument" or spec.element_kind == "Instrument":
                el = self.add_instrument(
                    instrument_type=str(comp_type),
                    ref_id=item.get("ref_id"),
                    x=item.get("x"),
                    y=item.get("y"),
                )
            else:
                el = self.add_component(
                    component_type=str(comp_type),
                    ref_id=item.get("ref_id"),
                    value=item.get("value"),
                    model=item.get("model"),
                    x=item.get("x"),
                    y=item.get("y"),
                    rotation=int(item.get("rotation", 0)),
                    freq=item.get("freq"),
                    phase=item.get("phase"),
                )
            added_elements.append(el.to_summary())

        aligned_elements: list[dict[str, Any]] = []
        for al in (aligns or []):
            el = self.align_pin(
                ref_id=str(al["ref_id"]),
                pin=al["pin"],
                target_x=int(al["target_x"]),
                target_y=int(al["target_y"]),
                rotation=al.get("rotation"),
            )
            aligned_elements.append(el.to_summary())

        added_wires: list[dict[str, Any]] = []
        for w in (wires or []):
            wc = self.connect_pins(
                from_ref=str(w["from_ref"]),
                from_pin=w["from_pin"],
                to_ref=str(w["to_ref"]),
                to_pin=w["to_pin"],
                color=int(w.get("color", 0)),
                route=w.get("route", "auto"),
                waypoints=w.get("waypoints"),
            )
            added_wires.append(wc.to_summary())

        for inst_key, cfg_dict in (instrument_configs or {}).items():
            self.configure_instrument(inst_key, cfg_dict)

        for ow in (open_windows or []):
            if isinstance(ow, str):
                self.open_instrument_window(ow)
            else:
                self.open_instrument_window(
                    instrument=str(ow["instrument"]),
                    x=ow.get("x"),
                    y=ow.get("y"),
                    expanded=ow.get("expanded"),
                    placement=ow.get("placement", "right"),
                )

        summary = self.to_summary()
        summary["valid"] = bool(summary.get("validation", {}).get("valid", True))
        summary["batch_added_elements"] = len(added_elements)
        summary["batch_aligned"] = len(aligned_elements)
        summary["batch_added_wires"] = len(added_wires)
        return summary

    def to_ewb_tree(self, models_catalog: Any | None = None) -> EWBBlock:
        """Build a native EWB 5.12 Project_5_1 EWBBlock from the current session (auto-embedding `Circuit.Models`)."""
        self._recompute_nets()
        self.reroute_wires()
        tree = copy.deepcopy(self.template_tree)
        circ = tree.ensure_block("Circuit")

        # Auto-resolve and embed real SPICE model parameter vectors into Circuit.Models for WEWB32.EXE
        resolved_models: dict[tuple[str, int], list[float]] = {}
        qual_overrides: dict[str, str] = {}
        if models_catalog is not None:
            for el in self.elements:
                if el.element_kind == "Comp" and el.model_name and el.model_name.lower() != "ideal":
                    rec = models_catalog.get_ewb_model_record(el.model_name, el.part_num)
                    if rec is not None:
                        qual_name, p_num, params = rec
                        resolved_models[(qual_name, p_num)] = params
                        qual_overrides[el.ref_id] = qual_name

        # Rebuild Elements block cleanly
        elems_blk = circ.ensure_block("Elements")
        elems_blk.children = []
        ref_to_idx: dict[str, int] = {}

        for idx, el in enumerate(self.elements):
            ref_to_idx[el.ref_id] = idx
            blk = _element_to_ewb_block(el)
            if el.ref_id in qual_overrides:
                blk.set_field("ModelName", "R", qual_overrides[el.ref_id])
            elems_blk.children.append(blk)

        # Rebuild Wires block cleanly
        wires_blk = circ.ensure_block("Wires")
        wires_blk.children = []
        for wid, w in enumerate(self.wires):
            if w.from_ref not in ref_to_idx or w.to_ref not in ref_to_idx:
                continue
            e1_idx = ref_to_idx[w.from_ref]
            e2_idx = ref_to_idx[w.to_ref]
            flat_segs: list[int] = []
            for d, length in w.segs:
                flat_segs.extend([int(d), max(1, int(length))])
            if not flat_segs:
                flat_segs = [DIR_RIGHT, 10]
            wblk = EWBBlock(
                name="wire",
                children=[
                    EWBField("pos", "i", [e1_idx, w.from_pin, e2_idx, w.to_pin], is_array=True),
                    EWBField("segs", "i", flat_segs, is_array=True),
                    EWBField("colour", "i", w.color, is_array=False),
                    EWBField("wire_id", "i", wid, is_array=False),
                    EWBField("node_p", "A", w.net_name or "1", is_array=False),
                    EWBField("x_factor", "r", 1.0, is_array=False),
                    EWBField("y_factor", "r", 1.0, is_array=False),
                ],
            )
            wires_blk.children.append(wblk)

        # Emit Circuit.Models entries for any resolved real models (preserving any pre-existing ones)
        if resolved_models:
            models_blk = circ.get_block("Models")
            if models_blk is None:
                models_blk = EWBBlock("Models")
                # Insert Models right after Wires
                insert_at = len(circ.children)
                for idx_c, ch in enumerate(circ.children):
                    if isinstance(ch, EWBBlock) and ch.name == "Wires":
                        insert_at = idx_c + 1
                        break
                circ.children.insert(insert_at, models_blk)
            existing_keys = {
                (str(mb.get_value("Name", "")), int(mb.get_value("PartNum", -1) or -1))
                for mb in models_blk.blocks("Model")
            }
            for (qual_name, p_num), params in resolved_models.items():
                if (qual_name, p_num) in existing_keys:
                    continue
                models_blk.children.append(
                    EWBBlock(
                        name="Model",
                        children=[
                            EWBField("Name", "R", qual_name, is_array=False),
                            EWBField("PartNum", "i", p_num, is_array=False),
                            EWBField("Params", "r", params, is_array=True),
                        ],
                    )
                )

        # Persist floating instrument window positions/visibility (`InstPos`) when modified or present
        if self._inst_windows_dirty or circ.get_block("InstPos") is not None:
            write_inst_windows(tree, self.instrument_windows)

        return tree

    def save(
        self,
        output_path: str | pathlib.Path,
        encryption_type: EncryptionType = 2,
        auto_center: bool = True,
        models_catalog: Any | None = None,
    ) -> pathlib.Path:
        if auto_center:
            self.auto_center_to_viewport()
        tree = self.to_ewb_tree(models_catalog=models_catalog)
        body = tree.serialize(newline="\r\n")
        return encode_ewb_file(
            output_path,
            body=body,
            header=self.header,
            encryption_type=encryption_type,
        )

    def to_summary(self) -> dict[str, Any]:
        self._recompute_nets()
        issues = self.validate()
        return {
            "session_id": self.session_id,
            "name": self.name,
            "description": self.header.description,
            "source_path": str(self.source_path) if self.source_path else None,
            "element_count": len(self.elements),
            "wire_count": len(self.wires),
            "elements": [e.to_summary() for e in self.elements],
            "wires": [w.to_summary() for w in self.wires],
            "validation": {
                "valid": not any(i.severity == "error" for i in issues),
                "issues": [i.to_dict() for i in issues],
            },
        }


def _element_to_ewb_block(el: ElementInstance) -> EWBBlock:
    """Convert an ElementInstance back into an EWBBlock (Comp / Instrument / ExtComp)."""
    if el.raw_block is not None:
        blk = copy.deepcopy(el.raw_block)
        pos_key = "Pos" if el.element_kind == "Instrument" else "Position"
        blk.set_field(pos_key, "i", [el.rotation, el.x, el.y], is_array=True)
        if el.values:
            blk.set_field("Value", "r", list(el.values), is_array=True)
        if el.units:
            blk.set_field("ModelUnits", "i", list(el.units), is_array=True)
        if el.model_name:
            blk.set_field("ModelName", "R", el.model_name)
        common = blk.get_block("Common")
        if common is not None:
            common.set_field("RefID", "A", el.ref_id)
        elif blk.get_field("RefID") is not None:
            blk.set_field("RefID", "R", el.ref_id)
        return blk

    if el.element_kind == "Instrument":
        return EWBBlock(
            name="Instrument",
            children=[
                EWBField("PartNum", "i", el.part_num if el.part_num is not None else 3),
                EWBField("Pos", "i", [el.rotation, el.x, el.y], is_array=True),
            ],
        )

    if el.element_kind == "ExtComp":
        children: list[EWBBlock | EWBField] = [
            EWBField("Name", "R", el.ext_name or el.type_id),
            EWBField("Position", "i", [el.rotation, el.x, el.y], is_array=True),
        ]
        if el.values:
            children.append(EWBField("Value", "r", list(el.values), is_array=True))
        children.append(EWBField("ModelUnits", "i", list(el.units) or [0], is_array=True))
        children.append(EWBBlock("Common", [EWBField("RefID", "A", el.ref_id)]))
        if el.ext_name and el.ext_name.startswith("CHIP:"):
            children.append(EWBField("Data", "R", el.ext_name.split(":", 1)[1]))
        if el.model_name:
            children.append(EWBField("ModelName", "R", el.model_name))
        children.append(EWBField("Status", "i", 0))
        return EWBBlock(name="ExtComp", children=children)

    # Standard Comp
    children = [
        EWBField("PartNum", "i", el.part_num if el.part_num is not None else 1),
        EWBField("Position", "i", [el.rotation, el.x, el.y], is_array=True),
    ]
    if el.values:
        children.append(EWBField("Value", "r", list(el.values), is_array=True))
    children.append(EWBField("ModelUnits", "i", list(el.units) or [0], is_array=True))
    children.append(EWBBlock("Common", [EWBField("RefID", "A", el.ref_id)]))
    if el.type_id not in ("ground", "connector", "node_marker"):
        children.append(EWBField("ModelName", "R", el.model_name))
    children.append(EWBField("Status", "i", 0))
    if el.type_id in ("dc_voltage", "ac_voltage", "dc_current", "ac_current"):
        children.append(
            EWBBlock(
                name="IndependentSourceParameters",
                children=[
                    EWBField("ac", "i", 1 if el.type_id.startswith("ac_") else 0),
                    EWBField("acMag", "r", 1.0),
                    EWBField("acPhase", "r", 0.0),
                    EWBField("distoF1", "i", 0),
                    EWBField("f1Mag", "r", 1.0),
                    EWBField("f1Phase", "r", 0.0),
                    EWBField("distoF2", "i", 0),
                    EWBField("f2Mag", "r", 1.0),
                    EWBField("f2Phase", "r", 0.0),
                ],
            )
        )
    return EWBBlock(name="Comp", children=children)


def load_session_from_ewb(
    path: str | pathlib.Path,
    session_id: str | None = None,
) -> CircuitSession:
    """Decode and parse an existing .ewb file into an editable CircuitSession."""
    p = pathlib.Path(path)
    ewb = decode_ewb_file(p, verify_crc=True)
    tree = parse_ewb_tree(ewb.body)

    sid = session_id or uuid.uuid4().hex[:8]
    sess = CircuitSession(
        session_id=sid,
        name=p.stem,
        header=ewb.header,
        template_tree=tree,
        source_path=p,
    )

    circ = tree.get_block("Circuit")
    if circ is None:
        return sess

    elems_blk = circ.get_block("Elements")
    orig_idx_to_ref: dict[int, str] = {}
    used_refs: set[str] = set()

    if elems_blk is not None:
        for orig_idx, child in enumerate(elems_blk.children):
            if not isinstance(child, EWBBlock):
                continue
            kind = child.name
            if kind not in ("Comp", "Instrument", "ExtComp"):
                continue

            part_num = child.get_value("PartNum")
            ext_name = child.get_value("Name") if kind == "ExtComp" else None

            # Skip internal PartNum 39 net-label markers (recomputed automatically from Wires)
            if kind == "Comp" and part_num == 39:
                continue

            spec = lookup_by_ewb(kind, part_num=part_num, ext_name=ext_name)
            type_id = spec.type_id if spec else (
                ext_name if kind == "ExtComp" and ext_name else f"{kind.lower()}_{part_num}"
            )

            pos_arr = child.get_value("Pos" if kind == "Instrument" else "Position", [0, 1000, 700])
            rot = int(pos_arr[0]) if len(pos_arr) >= 1 else 0
            x = int(pos_arr[1]) if len(pos_arr) >= 2 else 1000
            y = int(pos_arr[2]) if len(pos_arr) >= 3 else 700

            common = child.get_block("Common")
            raw_ref = (
                common.get_value("RefID") if common is not None else child.get_value("RefID")
            )
            prefix = spec.ref_prefix if spec else ("Inst" if kind == "Instrument" else "U")
            if raw_ref and str(raw_ref).strip():
                cand = str(raw_ref).strip()
                # Ensure unique RefID (e.g. multiple grounds all have RefID "0" in EWB!)
                if cand.upper() in used_refs or (type_id == "ground" and cand == "0"):
                    cand = sess._next_ref_id("GND" if type_id == "ground" else prefix)
            else:
                cand = sess._next_ref_id(prefix)
            used_refs.add(cand.upper())

            raw_val = child.get_value("Value")
            vals = (
                [float(v) for v in raw_val]
                if isinstance(raw_val, list)
                else ([float(raw_val)] if raw_val is not None else [])
            )
            raw_units = child.get_value("ModelUnits")
            units = (
                [int(u) for u in raw_units]
                if isinstance(raw_units, list)
                else ([int(raw_units)] if raw_units is not None else [])
            )
            model_name = str(child.get_value("ModelName") or "")

            el = ElementInstance(
                ref_id=cand,
                type_id=type_id,
                element_kind=kind,
                x=x,
                y=y,
                rotation=rot,
                part_num=part_num,
                ext_name=ext_name,
                values=vals,
                units=units,
                model_name=model_name,
                raw_block=copy.deepcopy(child),
            )
            sess.elements.append(el)
            orig_idx_to_ref[orig_idx] = cand

    wires_blk = circ.get_block("Wires")
    if wires_blk is not None:
        for wb in wires_blk.blocks("wire"):
            pos = wb.get_value("pos")
            if not isinstance(pos, list) or len(pos) < 4:
                continue
            e1_idx, p1, e2_idx, p2 = int(pos[0]), int(pos[1]), int(pos[2]), int(pos[3])
            if e1_idx not in orig_idx_to_ref or e2_idx not in orig_idx_to_ref:
                continue
            raw_segs = wb.get_value("segs", [])
            segs = [
                (int(raw_segs[k]), int(raw_segs[k + 1]))
                for k in range(0, len(raw_segs) - 1, 2)
            ]
            sess.wires.append(
                WireConnection(
                    from_ref=orig_idx_to_ref[e1_idx],
                    from_pin=p1,
                    to_ref=orig_idx_to_ref[e2_idx],
                    to_pin=p2,
                    color=int(wb.get_value("colour", 0) or 0),
                    net_name=str(wb.get_value("node_p") or ""),
                    segs=segs,
                    preserve_segs=True,
                )
            )

    sess._recompute_nets()
    return sess


class SessionManager:
    """Manages multiple concurrent in-memory workbench sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, CircuitSession] = {}

    def create_session(
        self,
        name: str = "untitled",
        description: str = "",
        session_id: str | None = None,
        zoom: int = 100,
        show_values: bool = True,
        show_labels: bool = False,
        show_models: bool = True,
    ) -> CircuitSession:
        sid = session_id or uuid.uuid4().hex[:8]
        if sid in self._sessions:
            raise ValueError(f"Session {sid!r} already exists")
        sess = CircuitSession(
            session_id=sid,
            name=name,
            description=description,
            zoom=zoom,
            show_values=show_values,
            show_labels=show_labels,
            show_models=show_models,
        )
        self._sessions[sid] = sess
        return sess

    def open_circuit(
        self,
        path: str | pathlib.Path,
        session_id: str | None = None,
    ) -> CircuitSession:
        sess = load_session_from_ewb(path, session_id=session_id)
        self._sessions[sess.session_id] = sess
        return sess

    def get(self, session_id: str) -> CircuitSession:
        if session_id not in self._sessions:
            raise KeyError(f"Unknown session_id {session_id!r}. Active: {list(self._sessions)}")
        return self._sessions[session_id]

    def list_sessions(self) -> list[dict[str, Any]]:
        return [
            {
                "session_id": s.session_id,
                "name": s.name,
                "elements": len(s.elements),
                "wires": len(s.wires),
                "source_path": str(s.source_path) if s.source_path else None,
            }
            for s in self._sessions.values()
        ]

    def close_session(self, session_id: str) -> bool:
        return self._sessions.pop(session_id, None) is not None
