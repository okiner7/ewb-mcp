"""FastMCP server for Electronics Workbench 5.12 (stdio + Streamable HTTP).

Exposes stateful step-by-step circuit assembly, native `.ewb` reading/writing,
MODELS/ & CIRCUITS/ browsing, SPICE import/export, DC/AC/Bode/Transient
simulation with SVG/PNG plots, instant SVG/PNG schematic previews, and live
Wine Virtual Desktop EWB GUI control + screenshots.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import sys
import tempfile
from typing import Any, Literal

from mcp.types import ImageContent, TextContent

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
    _IS_MCP_V2 = True
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]
    _IS_MCP_V2 = False

from ewb_mcp.catalog import (
    Category,
    ModelsCatalog,
    list_catalog,
    list_example_circuits as _list_example_circuits,
)
from ewb_mcp.codec import EncryptionType, decode_ewb_file
from ewb_mcp.guide import (
    GUIDE_SECTIONS,
    GuideTopic,
    SERVER_INSTRUCTIONS,
    VALID_TOPICS,
    get_guide_markdown,
    get_guide_payload,
    prompt_analyze_ewb_file,
    prompt_build_circuit,
    prompt_debug_layout,
    prompt_recreate_from_image,
)
from ewb_mcp.gui_controller import CropMode, EWBGuiController
from ewb_mcp.plotter import plot_bode, plot_waveform
from ewb_mcp.renderer import render_preview as _render_preview
from ewb_mcp.router import RouteStyle
from ewb_mcp.session import SessionManager, load_session_from_ewb
from ewb_mcp.simulator import (
    EngineChoice,
    simulate_ac as _simulate_ac,
    simulate_dc_op as _simulate_dc_op,
    simulate_dc_sweep as _simulate_dc_sweep,
    simulate_transient as _simulate_transient,
)
from ewb_mcp.spice import (
    export_spice as _export_spice,
    import_spice as _import_spice,
)
from ewb_mcp.templates import (
    create_from_template as _create_from_template,
    list_templates as _list_templates,
)
from ewb_mcp.wine_launcher import WineConfig, WindowMode, run_doctor


class _WorkbenchRuntime:
    """Shared stateful runtime behind the MCP tool handlers."""

    def __init__(self, cfg: WineConfig | None = None) -> None:
        self.cfg = cfg or WineConfig.from_env()
        self.sessions = SessionManager()
        self.models = ModelsCatalog(self.cfg.ewb_dir)
        self.gui = EWBGuiController(self.cfg)
        self.artifacts_dir = pathlib.Path(
            os.environ.get("EWB_ARTIFACTS_DIR", str(pathlib.Path(tempfile.gettempdir()) / "ewb-mcp"))
        ).expanduser()
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    def default_artifact(self, stem: str, ext: str) -> pathlib.Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)
        return self.artifacts_dir / f"{safe}.{ext.lstrip('.')}"


def create_server(cfg: WineConfig | None = None) -> tuple[_MCPServer, _WorkbenchRuntime]:
    """Instantiate and register all EWB 5.12 tools on an MCPServer."""
    rt = _WorkbenchRuntime(cfg)
    mcp = _MCPServer(
        name="ewb-mcp",
        instructions=SERVER_INSTRUCTIONS,
    )

    def _maybe_attach_image(
        payload: dict[str, Any],
        image_path: pathlib.Path,
        return_image: bool,
    ) -> dict[str, Any] | list[TextContent | ImageContent]:
        if not return_image or not image_path.exists():
            return payload
        ext = image_path.suffix.lower()
        mime = "image/png" if ext == ".png" else ("image/svg+xml" if ext == ".svg" else None)
        if not mime:
            return payload
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        return [
            TextContent(type="text", text=json.dumps(payload)),
            ImageContent(type="image", data=b64, mimeType=mime),
        ]

    # ------------------------------------------------------------------
    # 0. AI Agent Guide (Tool, MCP Resources, and MCP Prompts)
    # ------------------------------------------------------------------

    @mcp.tool()
    def get_usage_guide(topic: GuideTopic = "overview") -> dict[str, Any]:
        """Return the built-in ewb-mcp AI agent guide for a topic ('overview', 'layout', 'pinouts', 'simulation', 'gui', 'recipes', 'pitfalls', or 'all')."""
        return get_guide_payload(topic=topic)

    @mcp.resource(
        "ewb://guide/all",
        name="ewb_guide_all",
        description="Complete ewb-mcp AI agent guide (all sections combined).",
        mime_type="text/markdown",
    )
    def resource_guide_all() -> str:
        return get_guide_markdown("all")

    def _register_guide_resource(topic_key: str) -> None:
        sec = GUIDE_SECTIONS[topic_key]

        @mcp.resource(
            sec.uri,
            name=f"ewb_guide_{sec.topic}",
            description=f"{sec.title}: {sec.summary}",
            mime_type="text/markdown",
        )
        def _read_section() -> str:
            return get_guide_markdown(topic_key)

    for _topic_key in VALID_TOPICS:
        _register_guide_resource(_topic_key)

    @mcp.prompt(
        name="build_circuit",
        description="Design, build, validate, simulate, and render an EWB 5.12 circuit from a specification.",
    )
    def prompt_build_circuit_handler(
        specification: str,
        include_simulation: bool = True,
        render_live_ewb: bool = True,
    ) -> str:
        return prompt_build_circuit(
            specification=specification,
            include_simulation=include_simulation,
            render_live_ewb=render_live_ewb,
        )

    @mcp.prompt(
        name="recreate_circuit_from_image",
        description="Recreate a reference schematic image cleanly in EWB 5.12 with straight orthogonal wires and cropped screenshot verification.",
    )
    def prompt_recreate_from_image_handler(
        description: str = "",
        show_labels: bool = False,
    ) -> str:
        return prompt_recreate_from_image(
            description=description,
            show_labels=show_labels,
        )

    @mcp.prompt(
        name="analyze_ewb_file",
        description="Decode, inspect, simulate, and explain an existing `.ewb` circuit file.",
    )
    def prompt_analyze_ewb_file_handler(
        file_path: str,
        analysis_goal: str = "full DC operating point, AC/Bode response, and circuit explanation",
    ) -> str:
        return prompt_analyze_ewb_file(
            file_path=file_path,
            analysis_goal=analysis_goal,
        )

    @mcp.prompt(
        name="debug_circuit_layout",
        description="Audit pin coordinates, fix rotations/junctions, and straighten wires in an active ewb-mcp session.",
    )
    def prompt_debug_layout_handler(session_id: str) -> str:
        return prompt_debug_layout(session_id=session_id)

    # ------------------------------------------------------------------
    # 1. Diagnostics & Catalog
    # ------------------------------------------------------------------

    @mcp.tool()
    def doctor() -> dict[str, Any]:
        """Check Wine, EWB512 binaries, dedicated prefix, ngspice, Xvfb, Hyprland, and grim."""
        return run_doctor(rt.cfg)

    @mcp.tool()
    def list_components(category: Category | None = None) -> list[dict[str, Any]]:
        """List supported EWB components, ExtComps, and virtual instruments with pin names/indices."""
        return list_catalog(category=category)

    @mcp.tool()
    def search_models(
        query: str = "",
        category: str | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        """Search EWB512's MODELS/ SPICE .LIB library (BJT, diodes, zeners, MOSFETs, op-amps, subckts)."""
        hits = rt.models.search(query=query, category=category, limit=max(1, min(limit, 100)))
        return {
            "categories": rt.models.categories(),
            "count": len(hits),
            "models": [
                {
                    "name": m.name,
                    "spice_kind": m.spice_kind,
                    "device_type": m.device_type,
                    "category": m.category,
                    "lib_file": m.lib_file,
                }
                for m in hits
            ],
        }

    @mcp.tool()
    def get_model(name: str, category: str | None = None) -> dict[str, Any]:
        """Fetch full SPICE .MODEL or .SUBCKT definition from EWB512/MODELS/."""
        entry = rt.models.get_model(name, category=category)
        if entry is None:
            return {"found": False, "name": name}
        return {
            "found": True,
            "name": entry.name,
            "spice_kind": entry.spice_kind,
            "device_type": entry.device_type,
            "category": entry.category,
            "lib_file": entry.lib_file,
            "definition": entry.definition,
        }

    @mcp.tool()
    def list_example_circuits(query: str = "") -> list[dict[str, Any]]:
        """List built-in EWB512 sample .ewb circuits and their descriptions."""
        return _list_example_circuits(rt.cfg.ewb_dir, query=query)

    @mcp.tool()
    def inspect_ewb_file(path: str) -> dict[str, Any]:
        """Decode and inspect an existing .ewb file (header, CRC-32, elements, wires) without opening a session."""
        p = pathlib.Path(path).expanduser()
        ewb = decode_ewb_file(p, verify_crc=False)
        sess = load_session_from_ewb(p, session_id="_inspect")
        return {
            "path": str(p),
            "version": ewb.header.version,
            "charset": ewb.header.charset,
            "encryption_type": ewb.header.encryption_type,
            "description": ewb.header.description,
            "crc_valid": ewb.crc_valid,
            "file_crc": f"{ewb.file_crc:08x}" if ewb.file_crc is not None else None,
            "element_count": len(sess.elements),
            "wire_count": len(sess.wires),
            "elements": [e.to_summary() for e in sess.elements],
            "wires": [w.to_summary() for w in sess.wires],
        }

    # ------------------------------------------------------------------
    # 2. Stateful Step-by-Step Workbench Sessions
    # ------------------------------------------------------------------

    @mcp.tool()
    def create_session(
        name: str = "untitled",
        description: str = "",
        session_id: str | None = None,
        zoom: int = 100,
        show_values: bool = True,
        show_labels: bool = False,
        show_models: bool = True,
    ) -> dict[str, Any]:
        """Create a new blank in-memory EWB circuit workbench session (default: 100% zoom, values & models shown)."""
        sess = rt.sessions.create_session(
            name=name,
            description=description,
            session_id=session_id,
            zoom=zoom,
            show_values=show_values,
            show_labels=show_labels,
            show_models=show_models,
        )
        return sess.to_summary()

    @mcp.tool()
    def open_circuit(path: str, session_id: str | None = None) -> dict[str, Any]:
        """Open an existing .ewb file into an editable in-memory session."""
        sess = rt.sessions.open_circuit(pathlib.Path(path).expanduser(), session_id=session_id)
        return sess.to_summary()

    @mcp.tool()
    def list_sessions() -> list[dict[str, Any]]:
        """List all active in-memory circuit sessions."""
        return rt.sessions.list_sessions()

    @mcp.tool()
    def get_session_state(session_id: str) -> dict[str, Any]:
        """Return full elements, wires, net assignments, and validation status of a session."""
        return rt.sessions.get(session_id).to_summary()

    @mcp.tool()
    def close_session(session_id: str) -> dict[str, Any]:
        """Close and discard an in-memory session."""
        return {"closed": rt.sessions.close_session(session_id), "session_id": session_id}

    @mcp.tool()
    def add_component(
        session_id: str,
        component_type: str,
        ref_id: str | None = None,
        value: str | float | int | None = None,
        model: str | None = None,
        x: int | None = None,
        y: int | None = None,
        rotation: int = 0,
        freq: str | float | int | None = None,
        phase: float | None = None,
    ) -> dict[str, Any]:
        """Add a component (resistor, capacitor, inductor, connector, dc_voltage, ac_voltage, ground, diode, bjt_npn, opamp, nand2, 555, ...). Uses Cartesian +Y UP; use rotation=7 for vertical passives (pin 1 TOP, pin 2 BOTTOM). Returns exact pin (x, y) coords."""
        el = rt.sessions.get(session_id).add_component(
            component_type=component_type,
            ref_id=ref_id,
            value=value,
            model=model,
            x=x,
            y=y,
            rotation=rotation,
            freq=freq,
            phase=phase,
        )
        return el.to_summary()

    @mcp.tool()
    def add_instrument(
        session_id: str,
        instrument_type: str,
        ref_id: str | None = None,
        x: int | None = None,
        y: int | None = None,
    ) -> dict[str, Any]:
        """Add a virtual EWB instrument (multimeter, oscilloscope, function_generator, bode_plotter, word_generator, logic_analyzer, logic_converter). Returns exact pin (x, y) coords."""
        el = rt.sessions.get(session_id).add_instrument(
            instrument_type=instrument_type,
            ref_id=ref_id,
            x=x,
            y=y,
        )
        return el.to_summary()

    @mcp.tool()
    def configure_instrument(
        session_id: str,
        ref_id: str,
        settings: dict[str, Any],
    ) -> dict[str, Any]:
        """Configure settings on an instrument (accepts ref_id or instrument type; for typed knobs prefer configure_oscilloscope / configure_bode_plotter / configure_multimeter / configure_funcgen)."""
        updated = rt.sessions.get(session_id).configure_instrument(ref_id=ref_id, settings=settings)
        return {"ref_id": ref_id, "settings": updated}

    @mcp.tool()
    def open_instrument_window(
        session_id: str,
        instrument: str,
        x: int | None = None,
        y: int | None = None,
        expanded: bool | None = None,
        placement: Literal["right", "bottom", "manual"] = "right",
    ) -> dict[str, Any]:
        """Open a floating EWB instrument window (oscilloscope, bode_plotter, multimeter, function_generator, word_generator, logic_analyzer, logic_converter, or ref_id) via native InstPos, positioned cleanly inside the canvas."""
        return rt.sessions.get(session_id).open_instrument_window(
            instrument=instrument,
            x=x,
            y=y,
            expanded=expanded,
            placement=None if placement == "manual" else placement,
        )

    @mcp.tool()
    def close_instrument_window(
        session_id: str,
        instrument: str,
    ) -> dict[str, Any]:
        """Close/hide a floating EWB instrument window in InstPos."""
        return rt.sessions.get(session_id).close_instrument_window(instrument=instrument)

    @mcp.tool()
    def get_instrument_windows(session_id: str) -> dict[str, Any]:
        """List placed instruments, open/closed floating window positions (`InstPos`), and decoded `InstSettings`."""
        return rt.sessions.get(session_id).get_instrument_windows()

    @mcp.tool()
    def arrange_instrument_windows(
        session_id: str,
        placement: Literal["right", "bottom"] = "right",
        gap: int = 16,
    ) -> dict[str, Any]:
        """Auto-tile all open floating instrument windows cleanly along the right or bottom of the schematic without overlap."""
        arranged = rt.sessions.get(session_id).arrange_instrument_windows(placement=placement, gap=gap)
        return {"placement": placement, "count": len(arranged), "open_windows": arranged}

    @mcp.tool()
    def configure_oscilloscope(
        session_id: str,
        timebase: str | float | int | None = None,
        x_pos: float | None = None,
        display_mode: Literal["Y/T", "B/A", "A/B"] | None = None,
        trigger_source: Literal["Auto", "A", "B", "Ext"] | None = None,
        trigger_level: float | None = None,
        trigger_edge: Literal["rising", "falling"] | None = None,
        ch_a_scale: str | float | int | None = None,
        ch_a_y_pos: float | None = None,
        ch_a_coupling: Literal["AC", "0", "GND", "DC"] | None = None,
        ch_b_scale: str | float | int | None = None,
        ch_b_y_pos: float | None = None,
        ch_b_coupling: Literal["AC", "0", "GND", "DC"] | None = None,
        expanded: bool | None = None,
    ) -> dict[str, Any]:
        """Configure native EWB 5.12 Oscilloscope knobs (e.g. timebase='200us', ch_a_scale='5V', ch_a_coupling='AC', trigger_source='A', expanded=True)."""
        return rt.sessions.get(session_id).configure_oscilloscope(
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

    @mcp.tool()
    def configure_bode_plotter(
        session_id: str,
        mode: Literal["magnitude", "phase"] | None = None,
        vertical_scale: Literal["log", "lin"] | None = None,
        horizontal_scale: Literal["log", "lin"] | None = None,
        freq_start: str | float | int | None = None,
        freq_stop: str | float | int | None = None,
        db_min: float | None = None,
        db_max: float | None = None,
        phase_min: float | None = None,
        phase_max: float | None = None,
        gain_min: float | None = None,
        gain_max: float | None = None,
    ) -> dict[str, Any]:
        """Configure native EWB 5.12 Bode Plotter axes and mode (e.g. mode='magnitude', freq_start='10Hz', freq_stop='1MHz', db_min=-40, db_max=20)."""
        return rt.sessions.get(session_id).configure_bode_plotter(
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

    @mcp.tool()
    def configure_multimeter(
        session_id: str,
        mode: Literal["A", "V", "Ohm", "dB"] | None = None,
        input_type: Literal["AC", "DC"] | None = None,
    ) -> dict[str, Any]:
        """Configure native EWB 5.12 Multimeter mode ('A', 'V', 'Ohm', 'dB') and input coupling ('AC', 'DC')."""
        return rt.sessions.get(session_id).configure_multimeter(mode=mode, input_type=input_type)

    @mcp.tool()
    def configure_funcgen(
        session_id: str,
        waveform: Literal["sine", "triangle", "square"] | None = None,
        frequency: str | float | int | None = None,
        duty_cycle: float | None = None,
        amplitude: str | float | int | None = None,
        offset: str | float | int | None = None,
    ) -> dict[str, Any]:
        """Configure native EWB 5.12 Function Generator (waveform, frequency like '1kHz', duty_cycle 1..99%, amplitude like '5V', offset like '0V')."""
        return rt.sessions.get(session_id).configure_funcgen(
            waveform=waveform,
            frequency=frequency,
            duty_cycle=duty_cycle,
            amplitude=amplitude,
            offset=offset,
        )

    @mcp.tool()
    def set_value(
        session_id: str,
        ref_id: str,
        value: str | float | int | None = None,
        model: str | None = None,
        freq: str | float | int | None = None,
        phase: float | None = None,
    ) -> dict[str, Any]:
        """Update value, frequency, phase, or SPICE model of an existing component."""
        el = rt.sessions.get(session_id).set_value(
            ref_id=ref_id,
            value=value,
            model=model,
            freq=freq,
            phase=phase,
        )
        return el.to_summary()

    @mcp.tool()
    def move_component(
        session_id: str,
        ref_id: str,
        x: int,
        y: int,
        rotation: int | None = None,
    ) -> dict[str, Any]:
        """Move and/or rotate an element on the schematic canvas and reroute attached wires. Returns updated exact pin (x, y) coords."""
        el = rt.sessions.get(session_id).move_component(ref_id=ref_id, x=x, y=y, rotation=rotation)
        return el.to_summary()

    @mcp.tool()
    def align_pin(
        session_id: str,
        ref_id: str,
        pin: int | str,
        target_x: int,
        target_y: int,
        rotation: int | None = None,
    ) -> dict[str, Any]:
        """Position (and optionally rotate) an element so its specified pin sits at exact EWB Cartesian `(target_x, target_y)` and reroute attached wires."""
        el = rt.sessions.get(session_id).align_pin(
            ref_id=ref_id,
            pin=pin,
            target_x=target_x,
            target_y=target_y,
            rotation=rotation,
        )
        return el.to_summary()

    @mcp.tool()
    def set_display_options(
        session_id: str,
        zoom: int | None = None,
        show_values: bool | None = None,
        show_labels: bool | None = None,
        show_models: bool | None = None,
    ) -> dict[str, Any]:
        """Update EWB ZoomFactor (e.g. 100) and Preferences.Mode flags (show_values, show_labels/RefIDs, show_models)."""
        return rt.sessions.get(session_id).set_display_options(
            zoom=zoom,
            show_values=show_values,
            show_labels=show_labels,
            show_models=show_models,
        )

    @mcp.tool()
    def remove_element(session_id: str, ref_id: str) -> dict[str, Any]:
        """Remove a component or instrument and all wires connected to it."""
        ok = rt.sessions.get(session_id).remove_element(ref_id)
        return {"removed": ok, "ref_id": ref_id}

    @mcp.tool()
    def connect_pins(
        session_id: str,
        from_ref: str,
        from_pin: int | str,
        to_ref: str,
        to_pin: int | str,
        color: int = 0,
        route: RouteStyle = "auto",
        waypoints: list[list[int]] | None = None,
    ) -> dict[str, Any]:
        """Connect two pins by pin name or index with smart orthogonal routing ('auto','hv','vh','left','right','top','bottom') or explicit waypoints."""
        w = rt.sessions.get(session_id).connect_pins(
            from_ref=from_ref,
            from_pin=from_pin,
            to_ref=to_ref,
            to_pin=to_pin,
            color=color,
            route=route,
            waypoints=waypoints,
        )
        return w.to_summary()

    @mcp.tool()
    def disconnect_pins(
        session_id: str,
        from_ref: str,
        from_pin: int | str,
        to_ref: str,
        to_pin: int | str,
    ) -> dict[str, Any]:
        """Remove the wire between two specified pins."""
        n = rt.sessions.get(session_id).disconnect_pins(from_ref, from_pin, to_ref, to_pin)
        return {"removed_wires": n}

    @mcp.tool()
    def list_templates() -> list[dict[str, Any]]:
        """List built-in parameterized, cleanly routed circuit templates (rc_lowpass, rlc_bandpass, ce_amplifier, colpitts_oscillator, opamp_inverting, bridge_rectifier)."""
        return _list_templates()

    @mcp.tool()
    def create_from_template(
        template_id: str,
        params: dict[str, Any] | None = None,
        name: str | None = None,
        session_id: str | None = None,
        open_instrument_windows: bool = False,
        show_labels: bool = False,
    ) -> dict[str, Any]:
        """Instantiate a parameterized classic circuit template into a new editable session (override defaults via `params`, e.g. {'r': '2.2k', 'c': '47nF'})."""
        sess = _create_from_template(
            rt.sessions,
            template_id=template_id,
            params=params,
            name=name,
            session_id=session_id,
            open_instrument_windows=open_instrument_windows,
            show_labels=show_labels,
        )
        summary = sess.to_summary()
        summary["valid"] = bool(summary.get("validation", {}).get("valid", True))
        return summary

    @mcp.tool()
    def build_circuit(
        elements: list[dict[str, Any]],
        wires: list[dict[str, Any]] | None = None,
        aligns: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
        name: str = "untitled",
        description: str = "",
        display_options: dict[str, Any] | None = None,
        instrument_configs: dict[str, dict[str, Any]] | None = None,
        open_windows: list[str | dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Assemble an entire circuit in ONE call: creates a session (if session_id omitted), adds components/instruments, aligns pins, connects wires, configures display/instruments/windows, and returns full state + electrical & layout validation."""
        if session_id:
            sess = rt.sessions.get(session_id)
        else:
            disp = display_options or {}
            sess = rt.sessions.create_session(
                name=name,
                description=description,
                zoom=int(disp.get("zoom", 100)),
                show_values=bool(disp.get("show_values", True)),
                show_labels=bool(disp.get("show_labels", False)),
                show_models=bool(disp.get("show_models", True)),
            )
            display_options = None
        return sess.build_batch(
            elements=elements,
            aligns=aligns,
            wires=wires,
            display_options=display_options,
            instrument_configs=instrument_configs,
            open_windows=open_windows,
        )

    @mcp.tool()
    def validate_circuit(session_id: str) -> dict[str, Any]:
        """Validate electrical integrity (missing ground, shorted sources, floating pins, invalid values) AND schematic layout quality (rotation=1 vertical passive loops, duplicate CONN pins, overlapping bodies)."""
        issues = rt.sessions.get(session_id).validate()
        return {
            "valid": not any(i.severity == "error" for i in issues),
            "error_count": sum(1 for i in issues if i.severity == "error"),
            "warning_count": sum(1 for i in issues if i.severity == "warning"),
            "issues": [i.to_dict() for i in issues],
        }

    @mcp.tool()
    def save_circuit(
        session_id: str,
        output_path: str,
        encryption_type: EncryptionType = 2,
        auto_center: bool = True,
    ) -> dict[str, Any]:
        """Save the current session to a native EWB 5.12 `.ewb` file (EncryptionType 0=plain, 1=XOR, 2=PKWARE DCL), auto-embedding resolved SPICE `Circuit.Models` from EWB512/MODELS/."""
        out = rt.sessions.get(session_id).save(
            pathlib.Path(output_path).expanduser(),
            encryption_type=encryption_type,
            auto_center=auto_center,
            models_catalog=rt.models,
        )
        return {
            "path": str(out),
            "size_bytes": out.stat().st_size,
            "encryption_type": encryption_type,
        }

    @mcp.tool()
    def render_preview(
        session_id: str,
        output_path: str | None = None,
        format: Literal["svg", "png"] = "svg",
        show_nets: bool = True,
        return_image: bool = False,
    ) -> dict[str, Any] | list[TextContent | ImageContent]:
        """Render an instant schematic preview (SVG or PNG, using Pillow fallback on Windows) without launching EWB. Set return_image=True to include inline MCP ImageContent."""
        sess = rt.sessions.get(session_id)
        target = (
            pathlib.Path(output_path).expanduser()
            if output_path
            else rt.default_artifact(f"preview_{sess.name}_{sess.session_id}", format)
        )
        written = _render_preview(sess, target, show_nets=show_nets)
        payload = {
            "path": str(written),
            "format": written.suffix.lstrip("."),
            "size_bytes": written.stat().st_size,
        }
        return _maybe_attach_image(payload, written, return_image)

    # ------------------------------------------------------------------
    # 3. SPICE Netlist & Simulation
    # ------------------------------------------------------------------

    @mcp.tool()
    def export_spice(session_id: str, include_models: bool = True) -> dict[str, Any]:
        """Export the session as a SPICE3/ngspice `.cir` netlist with auto-resolved EWB MODELS/."""
        return _export_spice(
            rt.sessions.get(session_id),
            models_catalog=rt.models,
            include_models=include_models,
        )

    @mcp.tool()
    def import_spice(
        netlist: str,
        name: str = "spice_import",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Import a SPICE3 `.cir` netlist into a new editable EWB workbench session."""
        sess = _import_spice(netlist, manager=rt.sessions, name=name, session_id=session_id)
        return sess.to_summary()

    @mcp.tool()
    def simulate_dc_op(
        session_id: str,
        engine: EngineChoice = "auto",
    ) -> dict[str, Any]:
        """Run DC operating point analysis (node voltages, branch currents, voltmeter/ammeter/multimeter readings)."""
        return _simulate_dc_op(
            rt.sessions.get(session_id),
            engine=engine,
            models_catalog=rt.models,
        )

    @mcp.tool()
    def simulate_dc_sweep(
        session_id: str,
        source_ref: str,
        start: float | str,
        stop: float | str,
        step: float | str,
        nodes: list[str] | None = None,
        plot_path: str | None = None,
        engine: EngineChoice = "auto",
    ) -> dict[str, Any]:
        """Run a DC sweep of a source and optionally save a waveform plot (SVG or PNG)."""
        sess = rt.sessions.get(session_id)
        res = _simulate_dc_sweep(
            sess,
            source_ref=source_ref,
            start=start,
            stop=stop,
            step=step,
            nodes=nodes,
            engine=engine,
            models_catalog=rt.models,
        )
        if plot_path:
            written = plot_waveform(
                res,
                pathlib.Path(plot_path).expanduser(),
                title=f"{sess.name}: DC Sweep ({source_ref})",
            )
            res["plot_path"] = str(written)
        return res

    @mcp.tool()
    def simulate_ac_bode(
        session_id: str,
        start_hz: float | str = 10.0,
        stop_hz: float | str = 1e6,
        points_per_decade: int = 20,
        output_node: str | None = None,
        input_node: str | None = None,
        plot_path: str | None = None,
        engine: EngineChoice = "auto",
    ) -> dict[str, Any]:
        """Run AC frequency sweep / Bode analysis (magnitude dB, phase deg, -3dB cutoffs) with optional SVG/PNG Bode plot."""
        sess = rt.sessions.get(session_id)
        res = _simulate_ac(
            sess,
            start_hz=start_hz,
            stop_hz=stop_hz,
            points_per_decade=points_per_decade,
            output_node=output_node,
            input_node=input_node,
            engine=engine,
            models_catalog=rt.models,
        )
        if plot_path:
            written = plot_bode(
                res,
                pathlib.Path(plot_path).expanduser(),
                title=f"{sess.name}: Bode Plot",
            )
            res["plot_path"] = str(written)
        return res

    @mcp.tool()
    def simulate_transient(
        session_id: str,
        stop_time: float | str,
        step_time: float | str | None = None,
        nodes: list[str] | None = None,
        plot_path: str | None = None,
    ) -> dict[str, Any]:
        """Run time-domain transient simulation via ngspice with min/max/Vpp/RMS stats and optional SVG/PNG plot."""
        sess = rt.sessions.get(session_id)
        res = _simulate_transient(
            sess,
            stop_time=stop_time,
            step_time=step_time,
            nodes=nodes,
            models_catalog=rt.models,
        )
        if plot_path:
            written = plot_waveform(
                res,
                pathlib.Path(plot_path).expanduser(),
                title=f"{sess.name}: Transient",
            )
            res["plot_path"] = str(written)
        return res

    # ------------------------------------------------------------------
    # 4. Live Wine EWB 5.12 GUI Control & Screenshots
    # ------------------------------------------------------------------

    def _resolve_circuit_for_gui(
        circuit_path: str | None,
        session_id: str | None,
    ) -> pathlib.Path | None:
        if circuit_path:
            return pathlib.Path(circuit_path).expanduser()
        if session_id:
            sess = rt.sessions.get(session_id)
            tmp_ewb = rt.default_artifact(f"live_{sess.name}_{sess.session_id}", "ewb")
            return sess.save(tmp_ewb, encryption_type=2, models_catalog=rt.models)
        return None

    @mcp.tool()
    def open_in_ewb(
        circuit_path: str | None = None,
        session_id: str | None = None,
        mode: WindowMode = "visible",
        restart: bool = True,
    ) -> dict[str, Any]:
        """Open a `.ewb` file or active session inside EWB 5.12 (Wine Virtual Desktop, visible or headless)."""
        target = _resolve_circuit_for_gui(circuit_path, session_id)
        return rt.gui.open_in_ewb(target, mode=mode, restart=restart)

    @mcp.tool()
    def run_in_ewb(
        circuit_path: str | None = None,
        session_id: str | None = None,
        mode: WindowMode = "visible",
        settle_s: float = 1.5,
        screenshot_path: str | None = None,
        crop: CropMode = "circuit",
    ) -> dict[str, Any]:
        """Open a circuit in live EWB 5.12, toggle simulation (Ctrl+G), and optionally capture a cropped screenshot."""
        target = _resolve_circuit_for_gui(circuit_path, session_id)
        shot = pathlib.Path(screenshot_path).expanduser() if screenshot_path else None
        return rt.gui.run_in_ewb(target, mode=mode, settle_s=settle_s, screenshot_path=shot, crop=crop)

    @mcp.tool()
    def screenshot_ewb(
        output_path: str | None = None,
        focus_if_hidden: bool = False,
        crop: CropMode = "circuit",
        padding: int = 20,
        border: int = 1,
        return_image: bool = False,
    ) -> dict[str, Any] | list[TextContent | ImageContent]:
        """Capture a PNG screenshot of live EWB 5.12 (crop='circuit'|'instrument'|'canvas'|'full'). Pass return_image=True to also return inline MCP ImageContent."""
        target = (
            pathlib.Path(output_path).expanduser()
            if output_path
            else rt.default_artifact("ewb_screenshot", "png")
        )
        written = rt.gui.screenshot_ewb(
            target,
            focus_if_hidden=focus_if_hidden,
            crop=crop,
            padding=padding,
            border=border,
        )
        payload = {"path": str(written), "size_bytes": written.stat().st_size, "crop": crop}
        return _maybe_attach_image(payload, written, return_image)

    @mcp.tool()
    def screenshot_instrument(
        instrument: str | None = None,
        session_id: str | None = None,
        circuit_path: str | None = None,
        run_simulation: bool = True,
        settle_s: float = 2.0,
        output_path: str | None = None,
        mode: WindowMode = "headless",
        crop: CropMode = "instrument",
        expanded: bool | None = None,
        padding: int = 6,
        border: int = 1,
        stop_after: bool = True,
        return_image: bool = False,
    ) -> dict[str, Any] | list[TextContent | ImageContent]:
        """Open a circuit with a floating instrument window (e.g. 'oscilloscope', 'bode_plotter', 'multimeter', 'function_generator'), optionally run live EWB simulation, and capture a tightly cropped PNG (crop='instrument' or 'circuit'). Pass return_image=True for inline MCP ImageContent."""
        hint_xy: tuple[int, int] | None = None
        target_ewb: pathlib.Path | None = None
        resolved_inst_name: str | None = instrument

        if session_id:
            sess = rt.sessions.get(session_id)
            if instrument:
                win_info = sess.open_instrument_window(instrument, expanded=expanded)
                hint_xy = (int(win_info["x"]), int(win_info["y"]))
                resolved_inst_name = str(win_info.get("instrument", instrument))
            else:
                open_wins = [st for st in sess.instrument_windows.values() if st.visible]
                if open_wins:
                    hint_xy = (int(open_wins[0].x), int(open_wins[0].y))
                    resolved_inst_name = open_wins[0].instrument_type
            tmp_ewb = rt.default_artifact(f"inst_{sess.name}_{sess.session_id}", "ewb")
            target_ewb = sess.save(tmp_ewb, encryption_type=2, models_catalog=rt.models)
        elif circuit_path:
            target_ewb = pathlib.Path(circuit_path).expanduser()

        out_png = (
            pathlib.Path(output_path).expanduser()
            if output_path
            else rt.default_artifact(f"instrument_{instrument or 'panel'}", "png")
        )

        try:
            if target_ewb is not None or not rt.gui.is_running():
                rt.gui.open_in_ewb(target_ewb, mode=mode, restart=True)
            sim_res: dict[str, Any] | None = None
            if run_simulation:
                sim_res = rt.gui.toggle_simulation()
                import time as _time
                _time.sleep(max(0.2, float(settle_s)))
                rt.gui.pause_simulation()
                _time.sleep(0.3)
            written = rt.gui.screenshot_ewb(
                out_png,
                crop=crop,
                padding=padding,
                border=border,
                instrument_hint_xy=hint_xy,
                instrument_name=resolved_inst_name,
            )
            payload = {
                "path": str(written),
                "size_bytes": written.stat().st_size,
                "crop": crop,
                "instrument": instrument,
                "simulation_toggled": sim_res,
                "hint_xy": list(hint_xy) if hint_xy else None,
            }
            return _maybe_attach_image(payload, written, return_image)
        finally:
            if stop_after:
                rt.gui.stop_ewb()

    @mcp.tool()
    def send_ewb_shortcut(mods: str, key: str) -> dict[str, Any]:
        """Send a keyboard shortcut to the running EWB 5.12 window (e.g. mods='CTRL', key='G' to run/stop; mods='', key='space' to flip switches)."""
        return rt.gui.send_shortcut(mods=mods, key=key)

    @mcp.tool()
    def ewb_gui_status() -> dict[str, Any]:
        """Return status, PID, mode, and Hyprland window geometry of the live EWB 5.12 instance."""
        return rt.gui.status()

    @mcp.tool()
    def stop_ewb() -> dict[str, Any]:
        """Stop the live EWB 5.12 instance cleanly (dismissing Win32 modal dialogs on Windows, or stopping the Wine prefix on Linux)."""
        return rt.gui.stop_ewb()

    return mcp, rt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ewb-mcp",
        description="Electronics Workbench 5.12 MCP Server (stdio or Streamable HTTP).",
    )
    parser.add_argument(
        "subcommand",
        nargs="?",
        choices=("serve", "doctor"),
        default="serve",
        help="Run MCP server (default) or environment diagnostics (`doctor`).",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Run using Streamable HTTP transport instead of stdio.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host for --http mode (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port for --http mode (default: 8765)")
    parser.add_argument("--ewb-dir", type=pathlib.Path, default=None, help="Override EWB512 directory")
    parser.add_argument("--prefix", type=pathlib.Path, default=None, help="Override dedicated Wine prefix")

    args = parser.parse_args(argv)
    cfg = WineConfig.from_env()
    if args.ewb_dir is not None:
        cfg.ewb_dir = args.ewb_dir
    if args.prefix is not None:
        cfg.wineprefix = args.prefix

    if args.subcommand == "doctor":
        report = run_doctor(cfg)
        print(f"EWB_DIR:    {report['ewb_dir']}")
        print(f"WINEPREFIX: {report['wineprefix']}")
        print(f"DESKTOP:    {cfg.desktop_name} ({report['resolution']})")
        print("-" * 64)
        for item in report["checks"]:  # type: ignore[union-attr]
            mark = "OK  " if item["ok"] else "WARN"
            print(f"[{mark}] {item['name']:36s} {item['detail']}")
        return 0

    mcp, _rt = create_server(cfg)
    if args.http:
        print(
            f"Starting ewb-mcp (Streamable HTTP) on http://{args.host}:{args.port}/mcp",
            file=sys.stderr,
        )
        if _IS_MCP_V2:
            mcp.run(transport="streamable-http", host=args.host, port=args.port)
        else:  # pragma: no cover
            mcp.settings.host = args.host
            mcp.settings.port = args.port
            mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
