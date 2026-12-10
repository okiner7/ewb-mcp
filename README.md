# ewb-mcp

Full-cycle **MCP server**, native `.ewb` codec, SPICE/MNA circuit simulator, SVG/PNG schematic & Bode plotter, and Hyprland-friendly **Wine Virtual Desktop** controller for **Electronics Workbench 5.12**.

> **Note:** Proprietary Electronics Workbench 5.12 binaries (`WEWB32.EXE`, DLLs, `MODELS/`) and Wine prefixes are **not** included in this repository. Point `EWB_DIR` to your local `EWB512` folder.

## Features

- **Native `.ewb` codec (`ewb_mcp.codec` / `ewb-codec`):** Full encode/decode for all three `WEWB32.EXE` modes (`EncryptionType: 0` plaintext, `1` reverse+XOR, `2` PKWARE DCL + 5+3-bit ASCII + XOR-CRC32), verified on 102/102 sample `.ewb` files.
- **Lossless AST & Component/Models Catalog (`ewb_tree.py`, `catalog.py`):** Lossless tree parser/serializer, 40 built-in `Comp` types (`PartNum 0..39`), all 7 virtual `Instrument` types (`PartNum 2..8`), `ExtComp` blocks (`DIGITAL:*`, `ANALOG:*`, `CHIP:*`), engineering value parser (`4.7k`, `10uF`, `1.5Meg`), plus indexers for `EWB512/MODELS/` (171 `.LIB` files) and `CIRCUITS/`.
- **Stateful Step-by-Step Workbench (`session.py`):** `create_session` / `open_circuit` → `add_component` / `add_instrument` → `connect_pins` → `set_value` / `move_component` → `validate_circuit` → `render_preview` → `save_circuit`.
- **SPICE Bridge & Dual Simulation Engine (`spice.py`, `simulator.py`, `plotter.py`):**
  - Bidirectional SPICE3 `.cir` export/import with automatic `MODELS/` lookup.
  - `ngspice -b` batch engine + built-in pure-Python **Modified Nodal Analysis (MNA)** linear solver fallback for DC OP (with automatic voltmeter/ammeter/multimeter readings), DC Sweep, AC / Bode response (with −3 dB cutoff detection), and Transient analysis.
  - Zero-dependency SVG schematic previews, Bode plots, and waveform plots (+ PNG rasterization via `rsvg-convert` / `magick`).
- **Live Wine Virtual Desktop Controller for Hyprland (`wine_launcher.py`, `gui_controller.py`):**
  - Dedicated isolated Wine prefix (`~/.local/share/ewb-mcp/wineprefix`, `win98`, `EWBFNT.FON`, `mfc42`/`msvcrt` overrides, `explorer /desktop=EWB512,1280x960`) so Hyprland stops tiling/scattering EWB's floating toolbars and instruments.
  - Supports `visible` (Hyprland `hyprctl dispatch sendshortcut` + `grim -g` window screenshots) and `headless` (`Xvfb` + `import`) modes.
- **MCP Server (`server.py` / `ewb-mcp`):** 46 MCP tools (including dedicated floating instrument window controls & cropped instrument screenshots), 8 built-in AI-agent guide resources (`ewb://guide/...`), and 4 workflow prompts over `stdio` (default) or `--http` (Streamable HTTP).

## Installation & Setup

```bash
cd /home/vinio666/Projects/ewb-mcp
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Verify environment (Wine, EWB512, prefix, optional ngspice/xvfb-run, Hyprland)
.venv/bin/ewb-mcp doctor

# Initialize dedicated Wine Virtual Desktop prefix for EWB 5.12
.venv/bin/ewb-launch setup

# Optional system packages on Arch Linux (for nonlinear/transient SPICE & headless Wine mode)
sudo pacman -S ngspice xorg-server-xvfb
```

## Connecting to MCP Clients

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "ewb-mcp": {
      "command": "/home/vinio666/Projects/ewb-mcp/.venv/bin/ewb-mcp",
      "args": [],
      "env": {
        "EWB_DIR": "/home/vinio666/Projects/EWB512",
        "EWB_WINEPREFIX": "/home/vinio666/.local/share/ewb-mcp/wineprefix",
        "EWB_RESOLUTION": "1280x960"
      }
    }
  }
}
```

### Claude Desktop (`~/.config/Claude/claude_desktop_config.json`) & Cursor (`.cursor/mcp.json`)

Use the exact same `"mcpServers"` block above (Stdio transport), or run Streamable HTTP mode:

```bash
.venv/bin/ewb-mcp --http --host 127.0.0.1 --port 8765
# Endpoint: http://127.0.0.1:8765/mcp
```

## CLI Utilities

```bash
# Launch EWB 5.12 cleanly in Wine Virtual Desktop on Hyprland
./scripts/ewb-launch.sh /home/vinio666/Projects/EWB512/toe1.ewb

# Inspect, decode, or encode .ewb files directly
.venv/bin/ewb-codec inspect /home/vinio666/Projects/EWB512/toe1.ewb
.venv/bin/ewb-codec decode /home/vinio666/Projects/EWB512/toe1.ewb -o /tmp/toe1.txt
.venv/bin/ewb-codec encode /tmp/toe1.txt -o /tmp/toe1_rt.ewb -t 2
```

### Optional Hyprland Window Rule

```ini
windowrulev2 = float, class:^(explorer\.exe)$, title:^(EWB512 - Wine desktop)$
windowrulev2 = center, class:^(explorer\.exe)$, title:^(EWB512 - Wine desktop)$
```

## MCP Tools, Resources & Prompts Reference

### Tools (46)

| Group | Tools |
| :--- | :--- |
| **Built-in AI Agent Guide** | `get_usage_guide` (`overview`, `layout`, `pinouts`, `simulation`, `gui`, `recipes`, `pitfalls`, `all`) |
| **Diagnostics & Catalog** | `doctor`, `list_components`, `search_models`, `get_model`, `list_example_circuits`, `inspect_ewb_file` |
| **Workbench Sessions** | `create_session`, `open_circuit`, `list_sessions`, `get_session_state`, `close_session`, `add_component`, `add_instrument`, `configure_instrument`, `set_value`, `move_component`, `align_pin`, `set_display_options`, `remove_element`, `connect_pins`, `disconnect_pins`, `validate_circuit`, `save_circuit`, `render_preview` |
| **Floating Instrument Windows** | `open_instrument_window`, `close_instrument_window`, `get_instrument_windows`, `arrange_instrument_windows`, `configure_oscilloscope`, `configure_bode_plotter`, `configure_multimeter`, `configure_funcgen`, `screenshot_instrument` |
| **SPICE & Simulation** | `export_spice`, `import_spice`, `simulate_dc_op`, `simulate_dc_sweep`, `simulate_ac_bode`, `simulate_transient` |
| **Live EWB GUI (Wine)** | `open_in_ewb`, `run_in_ewb`, `screenshot_ewb`, `send_ewb_shortcut`, `ewb_gui_status`, `stop_ewb` |

### Built-in Guide Resources (`ewb://guide/...`)

`ewb-mcp` ships concise handshake `instructions` plus full Markdown documentation exposed as both MCP Resources and the `get_usage_guide(topic)` tool:

- `ewb://guide/all` — complete combined guide
- `ewb://guide/overview` — tool lifecycle, sessions, preview vs live EWB
- `ewb://guide/layout` — Cartesian `+Y` UP coordinates, `rotation=7`, `align_pin`, `CONN` junctions, `route`/`waypoints`, display options
- `ewb://guide/pinouts` — verified pin names/indices/offsets for passives, semiconductors, virtual instruments, `ExtComp`, and `MODELS/`
- `ewb://guide/simulation` — `ngspice` vs pure-Python MNA solver, DC/AC Bode/Transient workflows
- `ewb://guide/gui` — Wine Virtual Desktop (`headless` vs `visible`), `crop="circuit"|"canvas"|"full"`, shortcuts
- `ewb://guide/recipes` — step-by-step recipes (recreating a circuit from a reference image, BJT amplifier, RC filter, editing `.ewb`)
- `ewb://guide/pitfalls` — common EWB 5.12 traps and fixes

### MCP Workflow Prompts (4)

- `build_circuit` — design, assemble, validate, simulate, and render a circuit from a specification
- `recreate_circuit_from_image` — recreate a reference schematic screenshot cleanly with straight orthogonal wires
- `analyze_ewb_file` — decode, inspect, simulate, and explain an existing `.ewb` file
- `debug_circuit_layout` — audit pin coordinates, fix rotations/junctions, and straighten wires in an active session
