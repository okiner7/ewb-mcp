"""End-to-end tests for Stage 4: MCP server tool registry, stateful workflows, and stdio JSON-RPC."""

from __future__ import annotations

import asyncio
import json
import pathlib
import subprocess
import sys

import pytest

from ewb_mcp.server import create_server
from ewb_mcp.wine_launcher import WineConfig


def _extract_json_result(res: object) -> object:
    """Extract JSON payload from mcp 2.x CallToolResult or mcp 1.x content list."""
    # mcp 2.x returns CallToolResult(content=[TextContent(text=...)], structured_content=...)
    sc = getattr(res, "structured_content", None)
    if sc is not None:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc.keys()) == {"result"} else sc
    content = getattr(res, "content", res)
    if isinstance(content, tuple) and len(content) == 2:
        # mcp 1.x sometimes returns (content_list, structured_dict)
        return content[1].get("result", content[1])
    if isinstance(content, list) and content:
        txt = getattr(content[0], "text", "")
        return json.loads(txt) if txt else {}
    return res


def test_mcp_server_tool_registration_and_full_workflow(tmp_path: pathlib.Path) -> None:
    cfg = WineConfig(ewb_dir=pathlib.Path("/home/vinio666/Projects/EWB512"), wineprefix=tmp_path / "pfx")
    mcp, _rt = create_server(cfg)

    async def _run() -> None:
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        expected = {
            "doctor",
            "list_components",
            "search_models",
            "get_model",
            "list_example_circuits",
            "inspect_ewb_file",
            "create_session",
            "open_circuit",
            "list_sessions",
            "get_session_state",
            "close_session",
            "add_component",
            "add_instrument",
            "configure_instrument",
            "set_value",
            "move_component",
            "remove_element",
            "connect_pins",
            "disconnect_pins",
            "validate_circuit",
            "save_circuit",
            "render_preview",
            "export_spice",
            "import_spice",
            "simulate_dc_op",
            "simulate_dc_sweep",
            "simulate_ac_bode",
            "simulate_transient",
            "open_in_ewb",
            "run_in_ewb",
            "screenshot_ewb",
            "send_ewb_shortcut",
            "ewb_gui_status",
            "stop_ewb",
        }
        assert expected.issubset(names)

        # Build an RC filter step-by-step via MCP tool calls
        created = _extract_json_result(
            await mcp.call_tool("create_session", {"name": "mcp_rc", "description": "MCP test filter"})
        )
        sid = created["session_id"]

        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "ac_voltage", "ref_id": "V1", "value": "1V", "freq": "1kHz"})
        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "resistor", "ref_id": "R1", "value": "1.5915k"})
        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "capacitor", "ref_id": "C1", "value": "100nF"})
        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "ground", "ref_id": "GND1"})
        await mcp.call_tool("add_instrument", {"session_id": sid, "instrument_type": "bode_plotter", "ref_id": "Bode1"})

        await mcp.call_tool("connect_pins", {"session_id": sid, "from_ref": "V1", "from_pin": "+", "to_ref": "R1", "to_pin": "1"})
        await mcp.call_tool("connect_pins", {"session_id": sid, "from_ref": "R1", "from_pin": "2", "to_ref": "C1", "to_pin": "1"})
        await mcp.call_tool("connect_pins", {"session_id": sid, "from_ref": "C1", "from_pin": "2", "to_ref": "V1", "to_pin": "-"})
        await mcp.call_tool("connect_pins", {"session_id": sid, "from_ref": "V1", "from_pin": "-", "to_ref": "GND1", "to_pin": "gnd"})

        val = _extract_json_result(await mcp.call_tool("validate_circuit", {"session_id": sid}))
        assert val["valid"] is True

        # Instant SVG preview
        prev = _extract_json_result(
            await mcp.call_tool(
                "render_preview",
                {"session_id": sid, "output_path": str(tmp_path / "preview.svg")},
            )
        )
        assert pathlib.Path(prev["path"]).exists()

        # AC Bode simulation + SVG plot
        bode_plot = tmp_path / "bode.svg"
        ac = _extract_json_result(
            await mcp.call_tool(
                "simulate_ac_bode",
                {
                    "session_id": sid,
                    "start_hz": 10,
                    "stop_hz": 100000,
                    "output_node": "2",
                    "input_node": "1",
                    "plot_path": str(bode_plot),
                    "engine": "mna",
                },
            )
        )
        assert bode_plot.exists()
        assert ac["cutoff_3db_hz"][0] == pytest.approx(1000.0, rel=0.03)

        # Save native .ewb & inspect via inspect_ewb_file
        ewb_out = tmp_path / "mcp_rc.ewb"
        saved = _extract_json_result(
            await mcp.call_tool(
                "save_circuit",
                {"session_id": sid, "output_path": str(ewb_out), "encryption_type": 2},
            )
        )
        assert ewb_out.exists() and saved["size_bytes"] > 100

        insp = _extract_json_result(await mcp.call_tool("inspect_ewb_file", {"path": str(ewb_out)}))
        assert insp["crc_valid"] is True
        assert insp["element_count"] == 5

        closed = _extract_json_result(await mcp.call_tool("close_session", {"session_id": sid}))
        assert closed["closed"] is True

    asyncio.run(_run())


def test_stdio_jsonrpc_handshake() -> None:
    """Spawn `ewb-mcp` over real stdio pipes and verify MCP initialize + tools/list + doctor call."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "ewb_mcp.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin and proc.stdout
    try:
        def send(msg: dict[str, object]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def recv() -> dict[str, object]:
            assert proc.stdout is not None
            line = proc.stdout.readline()
            assert line, "Unexpected EOF from ewb-mcp stdout"
            return json.loads(line)

        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
        )
        r1 = recv()
        assert r1["id"] == 1 and r1["result"]["serverInfo"]["name"] == "ewb-mcp"

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        r2 = recv()
        assert r2["id"] == 2 and len(r2["result"]["tools"]) >= 34

        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "doctor", "arguments": {}}})
        r3 = recv()
        assert r3["id"] == 3 and "result" in r3

        proc.stdin.close()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
