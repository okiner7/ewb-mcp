# ewb-mcp

Cross-platform **MCP server**, native `.ewb` codec, SPICE/MNA circuit simulator, SVG/PNG schematic & Bode plotter, and live **Electronics Workbench 5.12** GUI controller for **Windows 10/11 (native Win32)** and **Linux (Wine Virtual Desktop / Hyprland / Xvfb)**.

> **Note:** Proprietary Electronics Workbench 5.12 binaries (`WEWB32.EXE`, DLLs, `MODELS/`) and Wine prefixes are **not** included in this repository. Point `EWB_DIR` to your local `EWB512` directory (or place it in a standard path like `C:\EWB512` on Windows or `~/Projects/EWB512` on Linux for auto-detection).

## Features

- **Native `.ewb` codec (`ewb_mcp.codec` / `ewb-codec`):** Full encode/decode for all three `WEWB32.EXE` modes (`EncryptionType: 0` plaintext, `1` reverse+XOR, `2` PKWARE DCL + 5+3-bit ASCII + XOR-CRC32), verified on 102/102 sample `.ewb` files.
- **Lossless AST, Component/Models Catalog & Exact Orthogonal Router (`ewb_tree.py`, `catalog.py`, `router.py`):** Lossless tree parser/serializer, 40 built-in `Comp` types (`PartNum 0..39`), all 7 virtual `Instrument` types (`PartNum 2..8`), `ExtComp` blocks (`DIGITAL:*`, `ANALOG:*`, `CHIP:*`), SI value parser (`4.7k`, `10uF`, `1.5Meg`), obstacle-avoiding A* wire routing + `align_pin` + `waypoints`, and indexers for `EWB512/MODELS/` (171 `.LIB` files) and `CIRCUITS/`.
- **Floating Instrument Windows (`instruments.py`):** Native `.ewb` `InstPos` & `InstSettings` control for all 7 virtual instruments (`Oscilloscope`, `Bode Plotter`, `MultiMeter`, `Function Generator`, `Word Generator`, `Logic Analyzer`, `Logic Converter`), auto-tiling beside/below the schematic, and pixel-exact `crop="instrument"` / `crop="circuit"` dialog cropping via `Pillow`.
- **SPICE Bridge & Dual Simulation Engine (`spice.py`, `simulator.py`, `plotter.py`):**
  - Bidirectional SPICE3 `.cir` export/import with automatic `MODELS/` resolution.
  - `ngspice -b` batch engine + built-in pure-Python **Modified Nodal Analysis (MNA)** linear solver fallback for DC OP (with automatic meter readings), DC Sweep, AC / Bode response (with −3 dB cutoff detection), and Transient analysis.
  - Zero-dependency SVG schematic previews, Bode plots, and waveform plots.
- **Cross-Platform Live EWB 5.12 GUI Controller (`gui_controller.py`, `win32_gui.py`, `wine_launcher.py`):**
  - **Windows 10/11 (native):** launches `WEWB32.EXE` directly, controls shortcuts/simulation via Win32 `ctypes` (`user32`/`gdi32`), and captures occluded or foreground windows via `PrintWindow` + `Pillow` (both `mode="headless"` and `mode="visible"` work seamlessly without Wine or Xvfb).
  - **Linux (Hyprland / X11 / Headless):** dedicated isolated Wine prefix (`~/.local/share/ewb-mcp/wineprefix`, `win98`, `EWBFNT.FON`, `mfc42`/`msvcrt` overrides, `explorer /desktop=EWB512,1280x960`) with `visible` (`hyprctl` + `grim`) and `headless` (`Xvfb` + built-in `libX11`/`libXtst` + `import`) modes.
- **MCP Server (`server.py` / `ewb-mcp`):** 49 MCP tools (including parameterized circuit templates `list_templates`/`create_from_template`, 1-call batch `build_circuit`, layout validation, auto-embedded `Circuit.Models`, optional inline `ImageContent`, and floating instrument window controls), 8 built-in AI-agent guide resources (`ewb://guide/...`), and 4 workflow prompts over `stdio` (default) or `--http` (Streamable HTTP).

---

## Dependencies Overview

| Dependency | Required? | Purpose | Windows 10/11 | Linux |
| :--- | :--- | :--- | :--- | :--- |
| **Python 3.10+** | Required | Core runtime | `winget install Python.Python.3.12` | System `python3` |
| **`mcp>=1.9.0`** | Required (pip) | MCP stdio & Streamable HTTP server | `pip install -e .` | `pip install -e .` |
| **`pillow>=10.0.0`** | Required (pip) | Cross-platform PNG capture & `circuit`/`instrument` cropping | `pip install -e .` | `pip install -e .` |
| **Electronics Workbench 5.12** | Required for live GUI & `MODELS/` | Local `EWB512` folder containing `WEWB32.EXE`, `MODELS/`, `EWBFNT.FON` | e.g. `C:\EWB512` | e.g. `~/Projects/EWB512` |
| **`ngspice`** | Optional (recommended) | Nonlinear (BJT/diode/MOSFET/op-amp) & transient SPICE simulation (linear DC/AC works without it via built-in MNA) | [ngspice Windows build](https://sourceforge.net/projects/ngspice/files/ng-spice-rework/) (`bin/` in `PATH` or `NGSPICE_BIN`) | `pacman -S ngspice` / `apt install ngspice` |
| **`wine`** | Linux only | Runs `WEWB32.EXE` in an isolated Virtual Desktop | Not needed (native Win32) | `pacman -S wine` / `apt install wine` |
| **`Xvfb` + ImageMagick (`import`)** | Linux headless only | Background EWB rendering & screenshots without touching active desktop | Not needed (`PrintWindow` used) | `pacman -S xorg-server-xvfb imagemagick` / `apt install xvfb imagemagick` |
| **`grim` + `hyprctl`** | Linux Hyprland visible mode | Visible-window screenshots & shortcuts on Hyprland | Not needed | `pacman -S grim` |
| **`librsvg` (`rsvg-convert`)** | Optional | Rasterizing SVG schematic/Bode previews to PNG | Optional (SVG works natively) | `pacman -S librsvg` / `apt install librsvg2-bin` |

---

## Installation

### Windows 10 / 11 (PowerShell)

1. **Install Python 3.10+** (if not already installed):
   ```powershell
   winget install -e --id Python.Python.3.12
   ```
2. **Clone and install `ewb-mcp`** (installs `mcp` and `pillow` automatically):
   ```powershell
   git clone https://github.com/okiner7/ewb-mcp.git
   cd ewb-mcp
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   # Or via requirements.txt:
   # pip install -r requirements.txt && pip install -e . --no-deps
   ```
3. **Point `EWB_DIR` to your Electronics Workbench 5.12 folder** (or place it at `C:\EWB512` for auto-detection):
   ```powershell
   $env:EWB_DIR = "C:\EWB512"
   ```
4. **Run one-shot Windows setup (no admin required)** — installs `EWBFNT.FON` into `%LOCALAPPDATA%\Microsoft\Windows\Fonts` and enables `~ HIGHDPIAWARE` for `WEWB32.EXE` so schematics & instruments stay crisp on 125%/150%/200% displays:
   ```powershell
   .\.venv\Scripts\ewb-launch.exe setup
   ```
5. **(Optional, recommended) Install `ngspice`** for nonlinear & transient simulations:
   - Download the latest `ngspice-*-64.zip` from SourceForge and extract to `C:\Spice64` (or `C:\Program Files\ngspice`).
   - `ewb-mcp` auto-detects `C:\Spice64\bin\ngspice_con.exe` and `C:\Program Files\ngspice\bin\ngspice_con.exe`, or you can add `bin\` to `PATH` / set `NGSPICE_BIN`.
6. **Verify setup & generate ready-to-paste MCP client JSON:**
   ```powershell
   .\.venv\Scripts\ewb-mcp.exe doctor
   .\.venv\Scripts\ewb-launch.exe mcp-config
   ```

### Arch Linux

```bash
# 1. System dependencies (Wine + headless Xvfb + screenshots + ngspice + SVG->PNG)
sudo pacman -S python wine ngspice xorg-server-xvfb imagemagick grim librsvg

# 2. Clone & install Python package + dependencies (mcp, pillow)
git clone https://github.com/okiner7/ewb-mcp.git
cd ewb-mcp
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 3. Point EWB_DIR to your EWB512 directory (default auto-detects ~/Projects/EWB512)
export EWB_DIR="$HOME/Projects/EWB512"

# 4. Initialize the isolated Wine Virtual Desktop prefix (never touches ~/.wine)
.venv/bin/ewb-launch setup

# 5. Verify environment
.venv/bin/ewb-mcp doctor
```

### Ubuntu / Debian

```bash
# 1. System dependencies
sudo apt update
sudo apt install -y python3 python3-venv wine ngspice xvfb imagemagick librsvg2-bin

# 2. Clone & install Python package
git clone https://github.com/okiner7/ewb-mcp.git
cd ewb-mcp
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 3. Initialize isolated Wine prefix & verify
export EWB_DIR="$HOME/Projects/EWB512"
.venv/bin/ewb-launch setup
.venv/bin/ewb-mcp doctor
```

---

## Connecting to MCP Clients

### Antigravity / Claude Desktop / Cursor — Windows (`mcp_config.json`)

```json
{
  "mcpServers": {
    "ewb-mcp": {
      "command": "C:\\Users\\<YOU>\\ewb-mcp\\.venv\\Scripts\\ewb-mcp.exe",
      "args": [],
      "env": {
        "EWB_DIR": "C:\\EWB512",
        "EWB_RESOLUTION": "1280x960"
      }
    }
  }
}
```

### Antigravity / Claude Desktop / Cursor — Linux (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "ewb-mcp": {
      "command": "/home/<YOU>/Projects/ewb-mcp/.venv/bin/ewb-mcp",
      "args": [],
      "env": {
        "EWB_DIR": "/home/<YOU>/Projects/EWB512",
        "EWB_WINEPREFIX": "/home/<YOU>/.local/share/ewb-mcp/wineprefix",
        "EWB_RESOLUTION": "1280x960"
      }
    }
  }
}
```

### Streamable HTTP Mode (Windows & Linux)

```bash
ewb-mcp --http --host 127.0.0.1 --port 8765
# Endpoint: http://127.0.0.1:8765/mcp
```

---

## CLI Utilities

```bash
# Check environment readiness on Windows or Linux
ewb-mcp doctor

# One-shot setup (Windows: per-user EWBFNT.FON + HIGHDPIAWARE; Linux: isolated Wine prefix)
ewb-launch setup

# Print ready-to-paste MCP config JSON for Antigravity / Claude Desktop / Cursor
ewb-launch mcp-config

# Launch EWB 5.12 directly (native on Windows, Wine Virtual Desktop on Linux)
ewb-launch open path/to/circuit.ewb

# Inspect, decode, or encode .ewb files directly
ewb-codec inspect path/to/toe1.ewb
ewb-codec decode path/to/toe1.ewb -o toe1.txt
ewb-codec encode toe1.txt -o toe1_rt.ewb -t 2
```

### Optional Hyprland Window Rule (Linux)

```ini
windowrulev2 = float, class:^(explorer\.exe)$, title:^(EWB512 - Wine desktop)$
windowrulev2 = center, class:^(explorer\.exe)$, title:^(EWB512 - Wine desktop)$
```

---

## MCP Tools, Resources & Prompts Reference

### Tools (49)

| Group | Tools |
| :--- | :--- |
| **Built-in AI Agent Guide** | `get_usage_guide` (`overview`, `layout`, `pinouts`, `simulation`, `gui`, `recipes`, `pitfalls`, `all`) |
| **Diagnostics & Catalog** | `doctor`, `list_components`, `search_models`, `get_model`, `list_example_circuits`, `inspect_ewb_file` |
| **Circuit Templates** | `list_templates`, `create_from_template` (`rc_lowpass`, `rlc_bandpass`, `ce_amplifier`, `colpitts_oscillator`, `opamp_inverting`, `bridge_rectifier`) |
| **Workbench Sessions** | `build_circuit` (1-call batch), `create_session`, `open_circuit`, `list_sessions`, `get_session_state`, `close_session`, `add_component`, `add_instrument`, `configure_instrument`, `set_value`, `move_component`, `align_pin`, `set_display_options`, `remove_element`, `connect_pins`, `disconnect_pins`, `validate_circuit`, `save_circuit`, `render_preview` |
| **Floating Instrument Windows** | `open_instrument_window`, `close_instrument_window`, `get_instrument_windows`, `arrange_instrument_windows`, `configure_oscilloscope`, `configure_bode_plotter`, `configure_multimeter`, `configure_funcgen`, `screenshot_instrument` |
| **SPICE & Simulation** | `export_spice`, `import_spice`, `simulate_dc_op`, `simulate_dc_sweep`, `simulate_ac_bode`, `simulate_transient` |
| **Live EWB GUI (Windows & Linux)** | `open_in_ewb`, `run_in_ewb`, `screenshot_ewb`, `send_ewb_shortcut`, `ewb_gui_status`, `stop_ewb` |

### Built-in Guide Resources (`ewb://guide/...`)

`ewb-mcp` ships concise handshake `instructions` plus full Markdown documentation exposed as both MCP Resources and the `get_usage_guide(topic)` tool:

- `ewb://guide/all` — complete combined guide
- `ewb://guide/overview` — tool lifecycle, sessions, preview vs live EWB
- `ewb://guide/layout` — Cartesian `+Y` UP coordinates, `rotation=7`, `align_pin`, `CONN` junctions, `route`/`waypoints`, display options
- `ewb://guide/pinouts` — verified pin names/indices/offsets for passives, semiconductors, virtual instruments, `ExtComp`, and `MODELS/`
- `ewb://guide/simulation` — `ngspice` vs pure-Python MNA solver, DC/AC Bode/Transient workflows
- `ewb://guide/gui` — Windows native Win32 & Linux Wine Virtual Desktop, `crop="circuit"|"instrument"|"canvas"|"full"`, floating windows
- `ewb://guide/recipes` — step-by-step recipes (recreating a circuit from a reference image, BJT amplifier, RC filter, editing `.ewb`)
- `ewb://guide/pitfalls` — common EWB 5.12 traps and fixes

### MCP Workflow Prompts (4)

- `build_circuit` — design, assemble, validate, simulate, and render a circuit from a specification
- `recreate_circuit_from_image` — recreate a reference schematic screenshot cleanly with straight orthogonal wires
- `analyze_ewb_file` — decode, inspect, simulate, and explain an existing `.ewb` file
- `debug_circuit_layout` — audit pin coordinates, fix rotations/junctions, and straighten wires in an active session
