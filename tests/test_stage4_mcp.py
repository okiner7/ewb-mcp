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
            "get_usage_guide",
            "doctor",
            "list_components",
            "search_models",
            "get_model",
            "list_example_circuits",
            "inspect_ewb_file",
            "create_session",
            "list_templates",
            "create_from_template",
            "build_circuit",
            "open_circuit",
            "list_sessions",
            "get_session_state",
            "close_session",
            "add_component",
            "add_instrument",
            "configure_instrument",
            "open_instrument_window",
            "close_instrument_window",
            "get_instrument_windows",
            "arrange_instrument_windows",
            "configure_oscilloscope",
            "configure_bode_plotter",
            "configure_multimeter",
            "configure_funcgen",
            "screenshot_instrument",
            "set_value",
            "move_component",
            "align_pin",
            "set_display_options",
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

        # Verify built-in AI guide tool
        guide_layout = _extract_json_result(
            await mcp.call_tool("get_usage_guide", {"topic": "layout"})
        )
        assert guide_layout["topic"] == "layout"
        assert "rotation=7" in guide_layout["content"]
        assert len(guide_layout["available_topics"]) == 7

        guide_all = _extract_json_result(
            await mcp.call_tool("get_usage_guide", {"topic": "all"})
        )
        assert guide_all["topic"] == "all"
        assert "Common EWB 5.12 Pitfalls" in guide_all["content"]
        assert "Recipe 1" in guide_all["content"]

        # Verify MCP Resources (ewb://guide/...)
        resources = await mcp.list_resources()
        res_uris = {str(r.uri) for r in resources}
        for uri in (
            "ewb://guide/all",
            "ewb://guide/overview",
            "ewb://guide/layout",
            "ewb://guide/pinouts",
            "ewb://guide/simulation",
            "ewb://guide/gui",
            "ewb://guide/recipes",
            "ewb://guide/pitfalls",
        ):
            assert uri in res_uris

        read_pinouts = await mcp.read_resource("ewb://guide/pinouts")
        pinouts_text = "\n".join(
            getattr(item, "content", getattr(item, "text", str(item)))
            for item in read_pinouts
        )
        assert "oscilloscope" in pinouts_text
        assert "function_generator" in pinouts_text

        # Verify MCP Prompts
        prompts = await mcp.list_prompts()
        prompt_names = {p.name for p in prompts}
        assert {
            "build_circuit",
            "recreate_circuit_from_image",
            "analyze_ewb_file",
            "debug_circuit_layout",
        }.issubset(prompt_names)

        p_res = await mcp.get_prompt(
            "recreate_circuit_from_image",
            {"description": "Colpitts oscillator", "show_labels": True},
        )
        p_text = p_res.messages[0].content.text
        assert "rotation=7" in p_text
        assert "Colpitts oscillator" in p_text
        assert "show_labels=True" in p_text

        # Build an RC filter step-by-step via MCP tool calls
        created = _extract_json_result(
            await mcp.call_tool("create_session", {"name": "mcp_rc", "description": "MCP test filter"})
        )
        sid = created["session_id"]

        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "ac_voltage", "ref_id": "V1", "value": "1V", "freq": "1kHz"})
        r1 = _extract_json_result(
            await mcp.call_tool("add_component", {"session_id": sid, "component_type": "resistor", "ref_id": "R1", "value": "1.5915k"})
        )
        # Verify exact pin coordinates are returned on elements
        assert all("x" in p and "y" in p for p in r1["pins"])

        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "capacitor", "ref_id": "C1", "value": "100nF", "rotation": 7})
        c1_aligned = _extract_json_result(
            await mcp.call_tool(
                "align_pin",
                {"session_id": sid, "ref_id": "C1", "pin": "1", "target_x": 1120, "target_y": 820, "rotation": 7},
            )
        )
        assert c1_aligned["pins"][0] == {"index": 0, "name": "1", "x": 1120, "y": 820}

        disp = _extract_json_result(
            await mcp.call_tool(
                "set_display_options",
                {"session_id": sid, "zoom": 100, "show_values": True, "show_labels": True},
            )
        )
        assert disp["zoom"] == 100 and disp["show_labels"] is True and disp["show_values"] is True

        await mcp.call_tool("add_component", {"session_id": sid, "component_type": "ground", "ref_id": "GND1"})
        await mcp.call_tool("add_instrument", {"session_id": sid, "instrument_type": "bode_plotter", "ref_id": "Bode1"})
        osc = _extract_json_result(
            await mcp.call_tool("add_instrument", {"session_id": sid, "instrument_type": "oscilloscope", "ref_id": "Scope1", "x": 1200, "y": 900})
        )
        assert [p["name"] for p in osc["pins"]] == ["A", "B", "T", "G"]
        assert osc["pins"][3]["x"] == 1240 and osc["pins"][3]["y"] == 909

        # Test typed floating instrument controls via MCP
        osc_cfg = _extract_json_result(
            await mcp.call_tool(
                "configure_oscilloscope",
                {"session_id": sid, "timebase": "100us", "ch_a_scale": "2V", "ch_a_coupling": "AC", "expanded": True},
            )
        )
        assert osc_cfg["timebase_s_per_div"] == pytest.approx(1e-4)
        assert osc_cfg["expanded"] is True

        win_open = _extract_json_result(
            await mcp.call_tool("open_instrument_window", {"session_id": sid, "instrument": "Scope1", "placement": "right"})
        )
        assert win_open["visible"] is True

        wins_state = _extract_json_result(await mcp.call_tool("get_instrument_windows", {"session_id": sid}))
        assert wins_state["windows"]["oscilloscope"]["visible"] is True

        win_closed = _extract_json_result(
            await mcp.call_tool("close_instrument_window", {"session_id": sid, "instrument": "oscilloscope"})
        )
        assert win_closed["visible"] is False

        await mcp.call_tool("remove_element", {"session_id": sid, "ref_id": "Scope1"})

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
        assert "rotation=7" in r1["result"]["instructions"]
        assert "get_usage_guide" in r1["result"]["instructions"]

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        r2 = recv()
        assert r2["id"] == 2 and len(r2["result"]["tools"]) >= 49

        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "doctor", "arguments": {}}})
        r3 = recv()
        assert r3["id"] == 3 and "result" in r3

        send({"jsonrpc": "2.0", "id": 4, "method": "resources/list", "params": {}})
        r4 = recv()
        assert r4["id"] == 4 and len(r4["result"]["resources"]) >= 8

        send({"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "ewb://guide/layout"}})
        r5 = recv()
        assert r5["id"] == 5 and "rotation=7" in r5["result"]["contents"][0]["text"]

        send({"jsonrpc": "2.0", "id": 6, "method": "prompts/list", "params": {}})
        r6 = recv()
        assert r6["id"] == 6 and len(r6["result"]["prompts"]) >= 4

        send({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "prompts/get",
            "params": {"name": "build_circuit", "arguments": {"specification": "1 kHz RC filter"}},
        })
        r7 = recv()
        assert r7["id"] == 7 and "1 kHz RC filter" in r7["result"]["messages"][0]["content"]["text"]

        proc.stdin.close()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
