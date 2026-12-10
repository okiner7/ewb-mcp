"""FastMCP server for Electronics Workbench 5.12 (stdio + Streamable HTTP).

Exposes stateful step-by-step circuit assembly, native `.ewb` reading/writing,
MODELS/ & CIRCUITS/ browsing, SPICE import/export, DC/AC/Bode/Transient
simulation with SVG/PNG plots, instant SVG/PNG schematic previews, and live
Wine Virtual Desktop EWB GUI control + screenshots.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
import tempfile
from typing import Any, Literal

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
        """Configure settings on a placed instrument (e.g. FuncGen Freq/Amp/Wave, Oscilloscope TimeBase/ChAScale, MultiMeter Mode/DC)."""
        updated = rt.sessions.get(session_id).configure_instrument(ref_id=ref_id, settings=settings)
        return {"ref_id": ref_id, "settings": updated}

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
    def validate_circuit(session_id: str) -> dict[str, Any]:
        """Validate electrical integrity (missing ground, shorted sources, floating pins, invalid values)."""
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
        """Save the current session to a native EWB 5.12 `.ewb` file (EncryptionType 0=plain, 1=XOR, 2=PKWARE DCL)."""
        out = rt.sessions.get(session_id).save(
            pathlib.Path(output_path).expanduser(),
            encryption_type=encryption_type,
            auto_center=auto_center,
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
    ) -> dict[str, Any]:
        """Render an instant schematic preview (SVG or PNG) of the current session without launching Wine."""
        sess = rt.sessions.get(session_id)
        target = (
            pathlib.Path(output_path).expanduser()
            if output_path
            else rt.default_artifact(f"preview_{sess.name}_{sess.session_id}", format)
        )
        written = _render_preview(sess, target, show_nets=show_nets)
        return {
            "path": str(written),
            "format": written.suffix.lstrip("."),
            "size_bytes": written.stat().st_size,
        }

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
            return sess.save(tmp_ewb, encryption_type=2)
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
    ) -> dict[str, Any]:
        """Capture a PNG screenshot of live EWB 5.12 (crop='circuit' strips UI & trims cleanly; 'canvas' or 'full' also supported)."""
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
        return {"path": str(written), "size_bytes": written.stat().st_size, "crop": crop}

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
        """Stop the live EWB 5.12 Wine instance inside the isolated prefix."""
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
