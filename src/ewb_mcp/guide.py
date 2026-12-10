"""Built-in AI/agent usage guide, MCP resources, and workflow prompts for `ewb-mcp`.

This module is the single source of truth for:
  - Concise MCP server `instructions` delivered during the initialize handshake.
  - Modular topic guides served both by `get_usage_guide(topic)` tool and `ewb://guide/...` resources.
  - Reusable MCP Prompt templates for common circuit engineering workflows.
"""

from __future__ import annotations

import dataclasses
from typing import Literal

GuideTopic = Literal[
    "all",
    "overview",
    "layout",
    "pinouts",
    "simulation",
    "gui",
    "recipes",
    "pitfalls",
]

VALID_TOPICS: tuple[str, ...] = (
    "overview",
    "layout",
    "pinouts",
    "simulation",
    "gui",
    "recipes",
    "pitfalls",
)

SERVER_INSTRUCTIONS = """\
Electronics Workbench 5.12 (EWB) MCP Server.

Standard workflow:
  - Instant classic templates: list_templates() -> create_from_template("rc_lowpass"|"rlc_bandpass"|"ce_amplifier"|"colpitts_oscillator"|"opamp_inverting"|"bridge_rectifier", params={...})
  - Fast 1-call build: build_circuit(name=..., elements=[...], aligns=[...], wires=[...], instrument_configs=..., open_windows=...)
  - Or step-by-step: create_session() -> add_component() / add_instrument() -> align_pin() -> connect_pins() -> validate_circuit()
  - Verify & save: render_preview() / simulate_*() / save_circuit() (auto-embeds real `Circuit.Models` for WEWB32.EXE!)
  - Live EWB 5.12 (Windows native Win32 or Linux Wine): open_in_ewb(mode="headless") -> screenshot_ewb(crop="circuit", return_image=True?) -> stop_ewb()
  - Floating instrument windows (Oscilloscope, Bode Plotter, Multimeter, FuncGen):
    configure_oscilloscope / configure_bode_plotter / configure_multimeter / configure_funcgen ->
    open_instrument_window() / arrange_instrument_windows() -> screenshot_instrument(crop="instrument"|"circuit", return_image=True?)

Critical EWB 5.12 rules (read `get_usage_guide` or `ewb://guide/...` for details):
  - Coordinates are Cartesian: +X is RIGHT, +Y is UP (higher Y = higher on screen; ground belongs at lower Y).
  - Vertical passives (resistor, capacitor, inductor, diode) with pin 1 on TOP and pin 2 on BOTTOM MUST use `rotation=7` (NOT `rotation=1`, which puts pin 1 on bottom and causes wire loops).
  - Place `connector` (`CONN`) junction dots at every 3-way/4-way T-junction and align adjacent pins with `align_pin` for razor-straight wires.
  - Oscilloscope pins: 0=A, 1=B, 2=T (Trigger, bottom), 3=G (Ground, right). Function Generator pins (bottom, L->R): 0='-', 1='COM', 2='+'.
  - Use `search_models()` for real SPICE parts (e.g. 2N2222A, 1N4148, LM741).
  - Use `mode="headless"` + `screenshot_ewb(crop="circuit")` for clean UI-free circuit PNGs without affecting the user's workspace.

Need full conventions, pinout tables, or step-by-step recipes? Call `get_usage_guide(topic)` \
(topics: overview, layout, pinouts, simulation, gui, recipes, pitfalls, all) or read `ewb://guide/<topic>`.\
"""


@dataclasses.dataclass(frozen=True)
class GuideSection:
    topic: str
    title: str
    summary: str
    uri: str
    content: str


_OVERVIEW_MD = """\
# ewb-mcp Overview & Tool Lifecycle

`ewb-mcp` drives **Electronics Workbench 5.12** end-to-end: native `.ewb` codec (all 3 encryption modes), stateful schematic assembly, SPICE3/MNA simulation, SVG/PNG rendering, and live Wine Virtual Desktop automation.

## 1. Environment & Discovery (Read-Only)
- `doctor()` — verify Wine, `EWB512` binaries, dedicated prefix, `ngspice`, `xvfb-run`, Hyprland, and `grim`.
- `list_components(category?)` — list supported `Comp`, `Instrument`, and `ExtComp` types with pin names/indices. Categories: `sources`, `basic`, `diodes`, `transistors`, `analog`, `digital`, `indicators`, `instruments`, `misc`.
- `search_models(query, category?, limit?)` / `get_model(name, category?)` — browse the 171 `.LIB` SPICE model libraries in `EWB512/MODELS/` (BJTs, diodes, zeners, MOSFETs, op-amps, subcircuits).
- `list_example_circuits(query?)` — search built-in EWB 5.12 sample `.ewb` circuits.
- `inspect_ewb_file(path)` — decode and inspect an `.ewb` file (header, CRC-32, elements, exact pin coordinates, wires) without opening a mutable session.

## 2. Stateful Circuit Workbench (Fast 1-Call Batch or Step-by-Step)
- **Fast 1-call assembly (recommended to save turns/tokens):**
  `build_circuit(elements=[...], aligns=[...], wires=[...], name=..., display_options=..., instrument_configs=..., open_windows=...)`
  Creates a session (if `session_id` omitted), places all elements/instruments, runs `align_pin`, connects wires, applies display/instrument settings, and returns the full session summary + electrical & layout validation in ONE call.
- **Step-by-step assembly:**
  1. `create_session(name, description?, zoom=100, show_values=True, show_labels=False, show_models=True)` or `open_circuit(path)`.
  2. `add_component(...)` / `add_instrument(...)` — both return exact EWB Cartesian `pins: [{index, name, x, y}]`.
  3. `align_pin(...)` / `move_component(...)` — snap components into clean orthogonal alignment.
  4. `connect_pins(..., route="auto", waypoints?)` — wire pins by name or index.
  5. `validate_circuit(session_id)` — checks BOTH electrical integrity (`MISSING_GROUND`, `SHORTED_VOLTAGE_SOURCE`, `FLOATING_PIN`) AND layout quality (`ROTATION_1_VERTICAL_PASSIVE`, `DUPLICATE_CONNECTOR_PIN`, `OVERLAPPING_ELEMENTS`).
  6. `save_circuit(session_id, output_path, encryption_type=2, auto_center=True)` — writes native `.ewb` and auto-embeds resolved SPICE `Circuit.Models` (e.g. `2n:2N2222A`, `1n:1N4002`) so live `WEWB32.EXE` simulates the real device model.
  7. `close_session(session_id)` — discard when finished.

## 3. Preview, Inline Images (`return_image=True`) & Live EWB 5.12
- **Fast schematic check (no EWB GUI):** `render_preview(session_id, output_path?, format="svg"|"png", show_nets=True, return_image=False)`. PNG rendering works natively via `Pillow` even without `rsvg-convert` or ImageMagick.
- **Inline MCP `ImageContent`:** pass `return_image=True` to `screenshot_ewb`, `screenshot_instrument`, or `render_preview` to receive the PNG directly inside the MCP tool result (default `False` to save tokens when only saving files).
- **Authentic EWB 5.12 rendering:** `open_in_ewb(session_id=..., mode="headless")` -> `screenshot_ewb(output_path=..., crop="circuit")` -> `stop_ewb()`. On Linux Wine, blank Oscilloscope spin-edit boxes are automatically populated with exact decoded `InstSettings.Oscilloscope` values.

## 4. SPICE & Simulation
- `export_spice(session_id)` / `import_spice(netlist)` — bidirectional SPICE3 `.cir` conversion.
- `simulate_dc_op`, `simulate_dc_sweep`, `simulate_ac_bode`, `simulate_transient` — numeric measurements + optional SVG/PNG plots.
"""


_LAYOUT_MD = """\
# EWB 5.12 Coordinate System, Rotations & Clean Orthogonal Wiring

Getting clean, publication-grade EWB 5.12 schematics depends on respecting WEWB32.EXE's exact geometry.

## 1. Coordinate System (Cartesian: +Y is UP!)
- `+X` points **RIGHT**, **`+Y` points UP** (standard Cartesian math coordinates — the opposite of SVG/screen coordinates).
- Top of schematic = larger `y` (e.g. `y = 960..1020`).
- Bottom / ground rail = smaller `y` (e.g. `y = 600..650`).
- Default EWB 5.12 visible viewport at 100% zoom is roughly `x ∈ [850..1500]`, `y ∈ [550..1050]`.
- `save_circuit(..., auto_center=True)` automatically shifts out-of-viewport circuits into the visible region while preserving relative geometry.

## 2. Rotation Codes (Verified against WEWB32.EXE)
| Element Group | `rotation=0` (Default) | `rotation=7` (Recommended Vertical) | `rotation=1` (Avoid for top-down!) | `rotation=2` |
| :--- | :--- | :--- | :--- | :--- |
| `resistor`, `capacitor`, `inductor` | Horizontal: pin `0` (`1`) LEFT, pin `1` (`2`) RIGHT | **Vertical: pin `0` (`1`) TOP, pin `1` (`2`) BOTTOM** | Vertical: pin `0` (`1`) BOTTOM, pin `1` (`2`) TOP | Horizontal reversed: pin `0` RIGHT, pin `1` LEFT |
| `diode`, `zener`, `led` | Horizontal: `A` LEFT, `K` RIGHT | **Vertical: `A` TOP, `K` BOTTOM** | Vertical reversed | Horizontal reversed |
| `dc_voltage`, `ac_voltage`, `dc_current`, `ac_current` | Vertical: `+` TOP, `-` BOTTOM | Horizontal: `+` RIGHT, `-` LEFT | Horizontal: `+` LEFT, `-` RIGHT | Vertical inverted: `+` BOTTOM, `-` TOP |
| `bjt_npn` | `B` LEFT, `C` TOP, `E` BOTTOM | — | — | — |
| `bjt_pnp` | `B` LEFT, `C` BOTTOM, `E` TOP | — | — | — |
| `ground` | Pin `0` (`gnd`) TOP at `(x+20, y+35)` | — | — | — |
| All Instruments | Horizontal panel, pins on bottom edge (except `oscilloscope` pin `G` on right) | Do not rotate | Do not rotate | Do not rotate |

> **Rule of thumb:** Whenever a two-pin passive runs vertically from an upper node to a lower node, ALWAYS use `rotation=7` and wire pin `1` (index `0`) to the upper node and pin `2` (index `1`) to the lower node.

## 3. Exact Pin Alignment Workflow (`align_pin` + `connector`)
Every call to `add_component`, `add_instrument`, `move_component`, `align_pin`, or `get_session_state` returns:
```json
"pins": [
  {"index": 0, "name": "1", "x": 1020, "y": 860},
  {"index": 1, "name": "2", "x": 1020, "y": 800}
]
```
Use these exact coordinates instead of guessing offsets:
1. **Place anchor elements first** (e.g. transistor `Q1`, supply `V1`, top instruments). Read their exact pin `(x, y)` from the tool response.
2. **Place `connector` (`CONN`) junction dots** at every 3-way or 4-way split (`x`, `y` of a `CONN` is bottom-left of a 10×10 dot; pins are `left=(x, y+5)`, `up=(x+5, y+10)`, `right=(x+10, y+5)`, `down=(x+5, y)`).
3. **Align components directly to rails/junctions** using `align_pin(session_id, ref_id, pin, target_x, target_y, rotation?)`:
   - Example: to hang vertical resistor `R1` directly below `CONN1`'s `down` pin `(1105, 760)` with a 30 px lead, call `align_pin(sid, "R1", "1", target_x=1105, target_y=730, rotation=7)`. Now `R1.1` and `CONN1.down` share `x=1105` — the wire is a single perfectly straight vertical line!
4. **Never stack multiple wires onto the same `CONN` pin** if another directional pin (`left`/`up`/`right`/`down`) on that `CONN` is free.

## 4. Wire Routing Modes (`connect_pins`)
- `route="auto"` (default): obstacle-avoiding orthogonal A* router (avoids cutting through component bodies).
- `route="hv"`: go horizontal first, then vertical (ideal for leaving a horizontal pin to meet a vertical pin).
- `route="vh"`: go vertical first, then horizontal (ideal for dropping down from an instrument pin to a horizontal bus).
- `route="left" | "right" | "top" | "bottom"`: route around obstacles along that outer perimeter side.
- `waypoints=[[x1, y1], [x2, y2], ...]`: explicit orthogonal corner points in EWB Cartesian coordinates for 100% deterministic outer rails (e.g. ground return rails, feedback loops, Bode Plotter / Oscilloscope probe leads).

## 5. Display Options (Zoom, Values, Labels, Models)
- `create_session(..., zoom=100, show_values=True, show_labels=False, show_models=True)`
- Update anytime via `set_display_options(session_id, zoom?, show_values?, show_labels?, show_models?)`.
- `show_labels=False` renders clean EWB textbook style (blue values like `4 k Ohm`, `82 pF`, `2N2222A`, without `R1`/`C1` clutter). Set `show_labels=True` when you want RefIDs shown alongside values.
- `ewb-mcp` automatically sets `Wiring.Reroute = 0` so WEWB32.EXE preserves your routed segments on load.
"""


_PINOUTS_MD = """\
# Exact Component Pinouts, Units & SPICE Models

Pin arguments to `connect_pins` and `align_pin` accept **either pin name** (recommended, e.g. `"+"`, `"C"`, `"IN+"`, `"down"`) **or integer index** (`0`, `1`, `2`, ...).

## 1. Basic & Source Components
| `component_type` | Pins (`index: name`) | Notes |
| :--- | :--- | :--- |
| `resistor` | `0: "1"`, `1: "2"` | Values: `"1k"`, `"4.7k"`, `"100"`, `"1.5Meg"` |
| `capacitor` | `0: "1"`, `1: "2"` | Values: `"23pF"`, `"100nF"`, `"10uF"` |
| `inductor` | `0: "1"`, `1: "2"` | Native EWB scale is `uH`, `mH`, `H` (e.g. `"120uH"`, `"1mH"`) |
| `potentiometer` | `0: "1"`, `1: "2"`, `2: "wiper"` | Value = total resistance (`0` left, `1` right, `2` top wiper) |
| `dc_voltage` | `0: "+"`, `1: "-"` | Upright (`rot=0`): `+` top, `-` bottom. Values: `"9V"`, `"12V"` |
| `ac_voltage` | `0: "+"`, `1: "-"` | Pass `value="1V"`, `freq="1kHz"`, optional `phase=0` |
| `dc_current` / `ac_current` | `0: "+"`, `1: "-"` | Values: `"1mA"`, `"10uA"` |
| `ground` | `0: "gnd"` | Required for SPICE & MNA simulation |
| `connector` (`CONN`) | `0: "left"`, `1: "up"`, `2: "right"`, `3: "down"` | 10×10 junction dot for clean T/cross branches |
| `switch` | `0: "1"`, `1: "2"` | Toggle in live EWB with `send_ewb_shortcut("", "space")` |
| `voltmeter` / `ammeter` | `0: "+"`, `1: "-"` | Readings auto-reported by `simulate_dc_op` |

## 2. Semiconductors & Analog
| `component_type` | Pins (`index: name`) | Default Geometry (`rot=0`) |
| :--- | :--- | :--- |
| `bjt_npn` | `0: "B"`, `1: "C"`, `2: "E"` | `B` left `(0,25)`, `C` top `(30,55)`, `E` bottom `(30,-5)` |
| `bjt_pnp` | `0: "B"`, `1: "C"`, `2: "E"` | `B` left `(0,25)`, `C` bottom `(30,-5)`, `E` top `(30,55)` |
| `diode`, `zener`, `led` | `0: "anode"` (alias `"A"`), `1: "cathode"` (alias `"K"`) | `anode` left `(0,15)`, `cathode` right `(50,15)` |
| `mosfet_n`, `mosfet_p` | `0: "G"`, `1: "D"`, `2: "S"` | Gate, Drain, Source |
| `opamp` | `0: "-"`, `1: "+"`, `2: "OUT"` | `-` left-bottom `(0,10)`, `+` left-top `(0,30)`, `OUT` right `(60,20)` |

## 3. Virtual Instruments (Verified against EWB 5.12)
| `instrument_type` | Pins (`index: name`) | Exact Pin Offsets (`rot=0`) |
| :--- | :--- | :--- |
| `function_generator` | `0: "-"`, `1: "COM"`, `2: "+"` | Bottom edge L→R: `(-)` at `(10,-4)`, `(COM)` at `(28,-4)`, `(+)` at `(46,-4)` |
| `bode_plotter` | `0: "IN+"`, `1: "IN-"`, `2: "OUT+"`, `3: "OUT-"` | Bottom edge L→R: `(28,-4)`, `(34,-4)`, `(46,-4)`, `(52,-4)` |
| `oscilloscope` | `0: "A"`, `1: "B"`, `2: "T"`, `3: "G"` | Bottom: `A=(28,-4)`, `B=(34,-4)`, `T=(40,-4)`; **Right edge: `G=(40,9)`** |
| `multimeter` | `0: "+"`, `1: "-"` | Bottom edge: `(+)` at `(10,-4)`, `(-)` at `(28,-4)` |
| `word_generator` | `0..15: "D0".."D15"`, `16: "CLK"`, `17: "TRIG"` | Digital stimulus |
| `logic_analyzer` | `0..15: "D0".."D15"`, `16: "CLK"`, `17: "TRIG"` | 16-channel digital probe |
| `logic_converter` | `0..7: "A".."H"`, `8: "OUT"` | Combinational truth table / Boolean simplifier |

## 4. Digital & Mixed-Signal (`ExtComp`)
Call `list_components(category="digital")` or `list_components(category="analog")` for full names:
- Gates: `and2`, `or2`, `not`, `nand2`, `nor2`, `xor2`, `xnor2`
- Flip-flops & timers: `jk_ff`, `d_ff`, `555`

## 5. Using Real SPICE Models from `EWB512/MODELS/`
1. Call `search_models(query="2N2222")` (or `"1N4148"`, `"LM741"`, `"IRF"`, etc.).
2. Optional: call `get_model(name="2N2222A")` to inspect the `.MODEL` / `.SUBCKT` definition.
3. Pass `model="2N2222A"` directly to `add_component(...)` or `set_value(...)`.
   - `export_spice` and `simulate_*` automatically resolve and embed the `.MODEL` / `.SUBCKT` from `EWB512/MODELS/`.
   - For EWB 5.12 schematic display, the model name renders right next to the part when `show_models=True`.
"""


_SIMULATION_MD = """\
# Simulation & SPICE Workflow

`ewb-mcp` includes a dual simulation engine so you can verify circuits numerically without clicking through Wine menus.

## 1. Engine Selection (`engine="auto" | "ngspice" | "mna"`)
- `engine="auto"` (default): uses `ngspice -b` when installed (required for nonlinear components: BJTs, diodes, zeners, MOSFETs, op-amps, and all transient simulations), and automatically falls back to the built-in pure-Python **MNA** (Modified Nodal Analysis) solver for linear RLC + source circuits.
- `engine="mna"`: ultra-fast pure-Python exact linear DC & AC/Bode solver (zero external process overhead; works on any OS).
- `engine="ngspice"`: forces `ngspice` (best for nonlinear bias, clipping, oscillation startup, and time-domain waveforms).

## 2. Always Validate & Check Net Names First
1. Call `validate_circuit(session_id)` — fix any `error` (such as `MISSING_GROUND` or `SHORTED_SOURCE`) before simulating.
2. Call `get_session_state(session_id)` to see the assigned `nets` (e.g. `"0"` for ground, `"1"`, `"2"`, ...) so you pass the exact `output_node` / `input_node` / `nodes` names to simulation calls.

## 3. Analysis Tools
- **`simulate_dc_op(session_id, engine="auto")`**
  Returns DC operating point: `node_voltages`, `branch_currents`, and `meters` (automatic readings for placed `voltmeter`, `ammeter`, and `multimeter` elements).
- **`simulate_dc_sweep(session_id, source_ref, start, stop, step, nodes?, plot_path?, engine="auto")`**
  Sweeps a DC source (e.g. `source_ref="V1"`, `start=0`, `stop=12`, `step=0.5`). Pass `plot_path="/path/sweep.png"` (or `.svg`) to render a waveform chart.
- **`simulate_ac_bode(session_id, start_hz=10, stop_hz=1e6, points_per_decade=20, output_node?, input_node?, plot_path?, engine="auto")`**
  Sweeps frequency logarithmically and returns `frequencies_hz`, `magnitude_db`, `phase_deg`, `peak_gain_db`, `cutoff_3db_hz`.
  - **Auto-probe detection:** if a `bode_plotter` is wired (`IN+`, `OUT+`), `input_node` and `output_node` are detected automatically; `function_generator` (`configure_funcgen`) or `ac_voltage` both provide AC excitation!
  - Pass `plot_path="/path/bode.png"` (or `.svg`) for a dual-pane Magnitude (dB) + Phase (deg) plot.
- **`simulate_transient(session_id, stop_time, step_time?, nodes?, plot_path?)`**
  Runs time-domain simulation in `ngspice` (e.g. `stop_time="5ms"`, `step_time="10us"`). Automatically probes `Oscilloscope` channels `A`/`B` when wired and supports `configure_funcgen` `sine`, `square` (exact duty cycle), and `triangle` waveforms! Returns per-node statistics (`min`, `max`, `vpp`, `rms`, `mean`) plus optional SVG/PNG waveform plot.

## 4. Debugging with SPICE
- Call `export_spice(session_id, include_models=True)` to inspect the exact generated `.cir` netlist and verify pin ordering and model bindings.
- Call `import_spice(netlist, name?)` to convert an existing SPICE3 `.cir` snippet straight into an editable EWB session.
"""


_GUI_MD = """\
# Live EWB 5.12 GUI Control & Clean Cropped Screenshots (Windows + Linux)

`ewb-mcp` drives real `WEWB32.EXE` natively on **Windows 10/11** (Win32 `user32`/`gdi32` + `Pillow`, zero Wine needed) AND on **Linux** inside an isolated Wine Virtual Desktop (`~/.local/share/ewb-mcp/wineprefix`, `1280x960`).

## 1. `mode="headless"` vs `mode="visible"`
- **`mode="headless"` (Recommended for automation & screenshots):**
  - **Windows:** launches `WEWB32.EXE` without stealing focus and captures via Win32 `PrintWindow` (works even if occluded by other windows, no Xvfb required).
  - **Linux:** launches EWB inside `Xvfb` (virtual X11 display), controls simulation via built-in `libX11`+`libXtst`, and captures via `import`. Works regardless of active Hyprland workspace.
- **`mode="visible"`:**
  - **Windows:** restores and brings `WEWB32.EXE` to the foreground at `1280x960`.
  - **Linux:** opens the `EWB512 - Wine desktop` window on Hyprland (`hyprctl dispatch sendshortcut` + `grim -g`).

## 2. Clean Cropped Screenshots (`screenshot_ewb`, `run_in_ewb`, `screenshot_instrument`)
All live screenshot tools support `crop`:
- `crop="circuit"` **(default for `screenshot_ewb`)**: strips EWB's titlebar, menu bar, component toolbar, bottom status bar, and scrollbars, then tightly trims whitespace around the circuit (and any open floating instrument windows placed inside the canvas!) with `padding=20` and a clean `border=1` black frame.
- `crop="instrument"` **(default for `screenshot_instrument`)**: detects the Win98 floating instrument dialog (Oscilloscope, Bode Plotter, Multimeter, Function Generator, etc.) and crops tightly around ONLY that instrument panel!
- `crop="canvas"`: strips EWB UI chrome while preserving the full white schematic canvas area.
- `crop="full"`: keeps the full `1280x960` EWB desktop.

## 3. Floating Instrument Windows (`InstPos` + `InstSettings`)
EWB 5.12 persists open/closed floating instrument panels and their knobs natively in `.ewb` (`Circuit.InstPos` + `Circuit.InstSettings`):
- **Open / close / arrange:**
  - `open_instrument_window(session_id, instrument, x?, y?, expanded?, placement="right"|"bottom"|"manual")` — opens any of the 7 instruments (`oscilloscope`, `bode_plotter`, `multimeter`, `function_generator`, `word_generator`, `logic_analyzer`, `logic_converter`, or a `ref_id` like `"Scope1"`). Auto-places cleanly inside the canvas (`y >= 110`) without overlapping the circuit or bottom scrollbar.
  - `close_instrument_window(session_id, instrument)` — hides the floating panel.
  - `arrange_instrument_windows(session_id, placement="right"|"bottom", gap=16)` — tiles all open floating panels neatly beside or below the schematic without overlap.
  - `get_instrument_windows(session_id)` — inspects open/closed states, positions, and decoded `InstSettings`.
- **Configure real EWB 5.12 knobs (persisted into `.ewb`):**
  - `configure_oscilloscope(session_id, timebase?, x_pos?, display_mode?, trigger_source?, trigger_level?, trigger_edge?, ch_a_scale?, ch_a_y_pos?, ch_a_coupling?, ch_b_scale?, ch_b_y_pos?, ch_b_coupling?, expanded?)`
  - `configure_bode_plotter(session_id, mode?, vertical_scale?, horizontal_scale?, freq_start?, freq_stop?, db_min?, db_max?, phase_min?, phase_max?, gain_min?, gain_max?)`
  - `configure_multimeter(session_id, mode?, input_type?)`
  - `configure_funcgen(session_id, waveform?, frequency?, duty_cycle?, amplitude?, offset?)`
- **One-shot live capture of a floating instrument:**
  ```text
  screenshot_instrument(
      instrument="oscilloscope",
      session_id=sid,
      run_simulation=True,
      settle_s=2.0,
      output_path="/path/scope.png",
      mode="headless",
      crop="instrument",   # or "circuit" for schematic + oscilloscope side-by-side!
  )
  ```
  Headless `Ctrl+G` simulation toggling works automatically via built-in `libX11`+`libXtst` (no `xdotool` required).

## 4. Recommended Live Screenshot Flow
```text
1. save_circuit(sid, "/path/to/circuit.ewb")
2. open_in_ewb(circuit_path="/path/to/circuit.ewb", mode="headless", restart=True)
   (or open_in_ewb(session_id=sid, mode="headless", restart=True))
3. screenshot_ewb(output_path="/path/to/shot.png", crop="circuit")
4. stop_ewb()   # clean up Xvfb + Wine when done
```
To run EWB's own internal simulator and grab a screenshot after settling:
```text
run_in_ewb(session_id=sid, mode="headless", settle_s=1.5,
           screenshot_path="/path/to/running.png", crop="circuit")
```

## 5. Keyboard Shortcuts (`send_ewb_shortcut`)
- Toggle simulation ON/OFF: `send_ewb_shortcut(mods="CTRL", key="G")`
- Pause / resume: `send_ewb_shortcut(mods="", key="F9")`
- Toggle switches (space-keyed): `send_ewb_shortcut(mods="", key="space")`
- Check status anytime with `ewb_gui_status()`.
"""


_RECIPES_MD = """\
# Step-by-Step Recipes for AI Agents

## Recipe 1: Recreating a Circuit Cleanly from a Reference Image
1. **Inventory first:** list every component, value/model, instrument, and every 3-way/4-way junction dot (`CONN`).
2. **Plan a clean Cartesian grid (`+Y` UP):**
   - Put top instruments / power rails at `y ≈ 940..1000`.
   - Put main active stage in the middle `y ≈ 720..880`.
   - Put bottom ground rail at `y ≈ 600..650`.
   - Keep horizontal columns spaced by `80..140` px in `x ∈ [900..1450]`.
3. **Create session:** `create_session(name="...", zoom=100, show_values=True, show_labels=False, show_models=True)` (set `show_labels=True` if RefIDs appear in the reference image).
4. **Place anchor elements & read exact pin coords:**
   - Add transistors (`bjt_npn`), batteries (`dc_voltage`), and top instruments (`function_generator`, `bode_plotter`, `oscilloscope`).
   - Record their returned `pins` `(x, y)` coordinates.
5. **Snap passives & junctions with `align_pin`:**
   - Place `connector` (`CONN`) dots at exact intersections.
   - Use `rotation=7` for every vertical `resistor`/`capacitor`/`inductor`/`diode` (pin `"1"` TOP, pin `"2"` BOTTOM).
   - Call `align_pin(sid, "R2", "1", target_x=conn_x, target_y=conn_y - 30, rotation=7)` so vertical branches share the exact same `x` coordinate.
6. **Wire segment-by-segment:**
   - Connect adjacent inline pins with `route="hv"` or `route="vh"`.
   - For perimeter leads (e.g. ground return from `FGen.COM` to `GND`, or `Bode` probe leads across the top/right), pass explicit `waypoints=[[x1, y1], [x2, y2]]` so lines stay dead-straight and never cross component bodies.
7. **Verify visually & iterate:**
   - `validate_circuit(sid)` -> `save_circuit(sid, out_ewb)`.
   - `open_in_ewb(circuit_path=out_ewb, mode="headless")` -> `screenshot_ewb(output_path=out_png, crop="circuit")`.
   - Inspect the PNG! If any wire jogs or clips a label, adjust coordinates with `align_pin`/`move_component` or re-wire with `disconnect_pins` + `connect_pins(..., waypoints=...)`, re-save, re-capture, then `stop_ewb()`.

## Recipe 2: Common-Emitter BJT Amplifier (Build + DC + Bode + Transient)
1. `search_models(query="2N2222A")` to confirm model availability.
2. `create_session(name="ce_amp", show_labels=True, show_values=True)`.
3. Add `dc_voltage` (`V1="12V"`), `ac_voltage` (`Vin="10mV"`, `freq="1kHz"`), `bjt_npn` (`Q1`, `model="2N2222A"`), bias resistors (`R1="47k"`, `R2="10k"`, `Rc="2.2k"`, `Re="470"`), coupling/bypass caps (`Cin="10uF"`, `Cout="10uF"`, `Ce="100uF"`), load (`RL="10k"`), `ground`, and `connector` junctions.
4. Wire all nodes cleanly -> `validate_circuit(sid)`.
5. Run analyses:
   - `simulate_dc_op(sid)` -> check `V_B`, `V_C`, `V_E` active-region bias (`V_CE ≈ 5–7 V`).
   - `simulate_ac_bode(sid, start_hz=10, stop_hz=1e7, output_node=<out_net>, input_node=<in_net>, plot_path="bode.png")`.
   - `simulate_transient(sid, stop_time="3ms", step_time="5us", nodes=[<in_net>, <out_net>], plot_path="wave.png")`.
6. Save `.ewb` and capture cropped EWB screenshot.

## Recipe 3: Passive RC Low-Pass Filter + Bode Plot
1. `create_session(name="rc_lpf")`.
2. Add `ac_voltage` (`V1="1V"`, `freq="1kHz"`), `resistor` (`R1="1.5915k"`, `rot=0`), `capacitor` (`C1="100nF"`, `rot=7`), `ground` (`GND1`), `bode_plotter` (`Bode1`).
3. Align `C1.1` horizontally with `R1.2` and `GND1.gnd` directly below `C1.2`; connect pins (`V1.+ -> R1.1`, `R1.2 -> C1.1`, `C1.2 -> GND1.gnd`, `V1.- -> GND1.gnd`, plus `Bode1` IN/OUT probes).
4. `validate_circuit(sid)` -> `simulate_ac_bode(sid, start_hz=10, stop_hz=1e5, output_node="2", input_node="1", plot_path="rc_bode.png", engine="mna")` (expect `cutoff_3db_hz ≈ 1000 Hz`).

## Recipe 4: Inspect & Modify an Existing `.ewb` File
1. `inspect_ewb_file("/path/to/existing.ewb")` — quick read-only summary (CRC, elements, wires).
2. `open_circuit("/path/to/existing.ewb")` -> returns `session_id` + full state.
3. Modify values with `set_value(sid, "R1", value="10k")` or add meters/probes.
4. `validate_circuit(sid)` -> `simulate_dc_op(sid)` -> `save_circuit(sid, "/path/to/modified.ewb")`.
"""


_PITFALLS_MD = """\
# Common EWB 5.12 Pitfalls & How to Avoid Them

1. **Using `rotation=1` for vertical passives causes ugly wire loops**
   - In EWB 5.12, `rotation=1` puts pin `0` (`"1"`) at the **bottom** and pin `1` (`"2"`) at the **top**.
   - **Fix:** Always use **`rotation=7`** for vertical `resistor`, `capacitor`, `inductor`, and `diode` (pin `"1"` TOP, pin `"2"` BOTTOM).

2. **Treating Y as screen-down instead of Cartesian `+Y` UP**
   - Placing `GND` at a larger `y` than `V1` puts ground *above* the power supply!
   - **Fix:** Higher `y` = higher on canvas. Put instruments/VCC near `y=950`, ground near `y=620`.

3. **Skipping `connector` (`CONN`) dots at 3-way / 4-way junctions**
   - Wiring 3+ pins straight to one component leg works in SPICE, but EWB draws overlapping stub wires without a neat black junction dot.
   - **Fix:** Add a `connector` (`CONN`) at every T-junction and connect each branch to its dedicated `left`/`up`/`right`/`down` pin.

4. **Swapping `oscilloscope` `T` and `G` pins**
   - On real EWB 5.12 `Oscilloscope`, pin `2` is `T` (Trigger, bottom edge) and pin `3` is `G` (Ground, right edge). Always reference pins by name (`"A"`, `"B"`, `"T"`, `"G"`).

5. **Miswiring `function_generator` pins**
   - Left-to-right across the bottom edge: `0="-"`, `1="COM"` (center!), `2="+"`. Always wire by name (`"-"`, `"COM"`, `"+"`).

6. **Running `simulate_ac_bode` without an AC source**
   - A `bode_plotter` alone does not inject an AC stimulus in SPICE/MNA. Add an `ac_voltage` source (e.g. `value="1V"`, `freq="1kHz"`) or inspect `export_spice` to confirm an `AC` source is present.

7. **Captures failing or showing the wrong desktop in `mode="visible"` on Hyprland**
   - `grim` captures the visible compositor output, so switching workspaces hides EWB.
   - **Fix:** Use `open_in_ewb(..., mode="headless")` + `screenshot_ewb(crop="circuit")` for background screenshots, and call `stop_ewb()` afterwards.

8. **Capturing floating instrument windows cleanly**
   - To open an Oscilloscope/Bode/Multimeter window automatically on EWB launch, call `open_instrument_window(sid, "oscilloscope")` (and `configure_oscilloscope(...)` for exact timebase/V-div/coupling).
   - Use `screenshot_instrument(..., crop="instrument")` to crop ONLY the floating instrument panel, or `crop="circuit"` (after `arrange_instrument_windows`) to capture the schematic and floating panel cleanly side-by-side without UI chrome.

9. **Cross-platform note (Windows 10/11 & Linux)**
   - Every tool works on both **Windows 10/11** and **Linux**: `.ewb` codec, session builder, routing, SPICE/MNA simulation, Pillow screenshot cropping, AND live EWB 5.12 GUI control (`open_in_ewb`, `run_in_ewb`, `screenshot_ewb`, `screenshot_instrument`, `send_ewb_shortcut`, `ewb_gui_status`, `stop_ewb`).
   - Run `doctor()` first to verify `WEWB32.EXE`, `Pillow`, and optional `ngspice` on the current OS.
"""


GUIDE_SECTIONS: dict[str, GuideSection] = {
    "overview": GuideSection(
        topic="overview",
        title="Overview & Tool Lifecycle",
        summary="End-to-end tool groups, session workflow, preview vs live EWB, and SPICE overview.",
        uri="ewb://guide/overview",
        content=_OVERVIEW_MD,
    ),
    "layout": GuideSection(
        topic="layout",
        title="Coordinates, Rotations & Clean Orthogonal Wiring",
        summary="Cartesian +Y UP coords, rotation=7 rule, align_pin, CONN junctions, route/waypoints, and display flags.",
        uri="ewb://guide/layout",
        content=_LAYOUT_MD,
    ),
    "pinouts": GuideSection(
        topic="pinouts",
        title="Exact Component Pinouts, Units & SPICE Models",
        summary="Verified pin names/indices/offsets for passives, semiconductors, instruments, ExtComps, and MODELS/.",
        uri="ewb://guide/pinouts",
        content=_PINOUTS_MD,
    ),
    "simulation": GuideSection(
        topic="simulation",
        title="SPICE & Dual-Engine Simulation",
        summary="ngspice vs MNA solver, validation, DC OP/Sweep, AC Bode, Transient waveforms, and SPICE import/export.",
        uri="ewb://guide/simulation",
        content=_SIMULATION_MD,
    ),
    "gui": GuideSection(
        topic="gui",
        title="Live Wine EWB 5.12 GUI & Cropped Screenshots",
        summary="Headless Xvfb vs visible Hyprland mode, crop='circuit'|'canvas'|'full', shortcuts, and cleanup.",
        uri="ewb://guide/gui",
        content=_GUI_MD,
    ),
    "recipes": GuideSection(
        topic="recipes",
        title="Step-by-Step Circuit Recipes",
        summary="Concrete workflows for recreating a schematic from an image, BJT amplifier, RC filter, and editing .ewb files.",
        uri="ewb://guide/recipes",
        content=_RECIPES_MD,
    ),
    "pitfalls": GuideSection(
        topic="pitfalls",
        title="Common EWB 5.12 Pitfalls",
        summary="Top traps (rotation=1 loops, +Y direction, missing CONN dots, scope G/T, FGen COM, Hyprland visible capture).",
        uri="ewb://guide/pitfalls",
        content=_PITFALLS_MD,
    ),
}


def get_guide_markdown(topic: str = "overview") -> str:
    """Return rendered Markdown for a single topic or `'all'`."""
    key = topic.strip().lower()
    if key == "all":
        parts = [GUIDE_SECTIONS[t].content.strip() for t in VALID_TOPICS]
        return "\n\n---\n\n".join(parts) + "\n"
    if key not in GUIDE_SECTIONS:
        valid = ", ".join(["all", *VALID_TOPICS])
        raise ValueError(f"Unknown guide topic {topic!r}. Valid topics: {valid}")
    return GUIDE_SECTIONS[key].content


def get_guide_payload(topic: str = "overview") -> dict[str, object]:
    """Return structured dict for the `get_usage_guide` MCP tool."""
    key = topic.strip().lower()
    content = get_guide_markdown(key)
    return {
        "topic": key,
        "title": "Complete ewb-mcp AI Agent Guide" if key == "all" else GUIDE_SECTIONS[key].title,
        "available_topics": [
            {
                "topic": s.topic,
                "title": s.title,
                "uri": s.uri,
                "summary": s.summary,
            }
            for s in (GUIDE_SECTIONS[t] for t in VALID_TOPICS)
        ],
        "content": content,
    }


def prompt_build_circuit(
    specification: str,
    include_simulation: bool = True,
    render_live_ewb: bool = True,
) -> str:
    """Build a structured workflow prompt for designing & verifying a circuit from scratch."""
    sim_step = (
        "5. Run appropriate simulations (`simulate_dc_op`, `simulate_ac_bode`, and/or `simulate_transient` "
        "with SVG/PNG plots) and summarize key electrical metrics.\n"
        if include_simulation
        else "5. Skip numerical simulation unless needed to verify sanity.\n"
    )
    gui_step = (
        "6. Save the `.ewb` file (`save_circuit`), open it in `open_in_ewb(mode='headless')`, capture a clean "
        "UI-free image with `screenshot_ewb(crop='circuit')`, inspect for clean orthogonal wiring, and call `stop_ewb()`.\n"
        if render_live_ewb
        else "6. Save the `.ewb` file (`save_circuit`) and generate a quick preview with `render_preview()`.\n"
    )
    return (
        f"Design and assemble the following Electronics Workbench 5.12 circuit using `ewb-mcp`:\n\n"
        f"**Specification:** {specification}\n\n"
        "Follow these steps:\n"
        "1. If unsure about pinouts or layout conventions, read `get_usage_guide('layout')` and `get_usage_guide('pinouts')`.\n"
        "2. Look up real SPICE models via `search_models(...)` when active parts (BJT, diode, op-amp, MOSFET) are needed.\n"
        "3. Create a session (`create_session`), place anchor components in Cartesian coords (+Y UP, x≈900..1450, y≈600..1000), "
        "use `rotation=7` for vertical passives (pin 1 TOP, pin 2 BOTTOM), place `connector` (`CONN`) dots at 3+/4-way junctions, "
        "and align pins with `align_pin`.\n"
        "4. Connect all nets with `connect_pins` (using `route` or explicit `waypoints` for outer rails) and run `validate_circuit`.\n"
        f"{sim_step}"
        f"{gui_step}"
        "7. Report final component values, net connectivity, simulation results, and output file paths."
    )


def prompt_recreate_from_image(
    description: str = "",
    show_labels: bool = False,
) -> str:
    """Build a structured workflow prompt for recreating a schematic from a reference screenshot."""
    desc_block = f"\n**Additional notes:** {description}\n" if description.strip() else ""
    return (
        "Recreate the user's reference circuit diagram in Electronics Workbench 5.12 using `ewb-mcp` so the "
        "topology, component values, and clean straight orthogonal wiring match the reference image.\n"
        f"{desc_block}\n"
        "Mandatory visual-accuracy checklist:\n"
        "1. Read `get_usage_guide('layout')` and `get_usage_guide('pinouts')` before placing parts.\n"
        "2. Inventory every component, value/model, virtual instrument, and every T/cross junction (`connector` dot).\n"
        f"3. Call `create_session(..., zoom=100, show_values=True, show_labels={str(show_labels)}, show_models=True)`.\n"
        "4. Remember Cartesian **+Y is UP** (top instruments/rails have larger `y`, ground has smaller `y`).\n"
        "5. Use `rotation=7` for EVERY vertical passive (resistor, capacitor, inductor, diode) so pin `'1'` is TOP and `'2'` is BOTTOM.\n"
        "6. Read the exact `pins: [{x, y}]` returned by `add_component`/`add_instrument`, then call `align_pin` so every "
        "vertical/horizontal branch aligns to exact shared X or Y coordinates.\n"
        "7. Wire segment-by-segment through `CONN` dots (`left`/`up`/`right`/`down`), using `route='hv'|'vh'` or explicit "
        "`waypoints` for clean rectangular outer rails.\n"
        "8. Validate with `validate_circuit`, save `.ewb`, capture `open_in_ewb(mode='headless')` -> "
        "`screenshot_ewb(crop='circuit')`, visually compare against the reference image, fix any crooked/crossed wires, "
        "and finish with `stop_ewb()`."
    )


def prompt_analyze_ewb_file(
    file_path: str,
    analysis_goal: str = "full DC operating point, AC/Bode response, and circuit explanation",
) -> str:
    """Build a workflow prompt for inspecting, simulating, and explaining an existing `.ewb` file."""
    return (
        f"Analyze the Electronics Workbench 5.12 circuit at `{file_path}` using `ewb-mcp`.\n\n"
        f"**Goal:** {analysis_goal}\n\n"
        "Steps:\n"
        f"1. Call `inspect_ewb_file(path={file_path!r})` to check header metadata, CRC validity, elements, and wires.\n"
        f"2. Call `open_circuit(path={file_path!r})` to load it into an editable session, then check `validate_circuit` and `export_spice`.\n"
        "3. Run the relevant analyses (`simulate_dc_op`, `simulate_ac_bode`, `simulate_dc_sweep`, `simulate_transient`) and "
        "generate SVG/PNG plots where helpful.\n"
        "4. Optionally render a schematic preview (`render_preview`) or live cropped EWB screenshot (`open_in_ewb(mode='headless')` "
        "-> `screenshot_ewb(crop='circuit')` -> `stop_ewb()`).\n"
        "5. Summarize the circuit topology, key calculated values/measurements, and any anomalies or warnings."
    )


def prompt_debug_layout(session_id: str) -> str:
    """Build a workflow prompt for straightening wires and cleaning up layout in an active session."""
    return (
        f"Inspect and clean up the schematic layout of active `ewb-mcp` session `{session_id}`.\n\n"
        "Steps:\n"
        f"1. Call `get_session_state(session_id={session_id!r})` and inspect every element's `rotation` and exact pin `(x, y)` coordinates.\n"
        "2. Check for vertical passives mistakenly using `rotation=1` instead of `rotation=7` (causes wire loops around bodies).\n"
        "3. Check for 3+/4-way connections missing a `connector` (`CONN`) dot, and pins that are off by a few pixels from their bus X or Y line.\n"
        "4. Use `align_pin` to snap misaligned pins onto shared orthogonal rails, and re-route messy outer wires with "
        "`disconnect_pins` + `connect_pins(..., route=..., waypoints=...)`.\n"
        "5. Re-validate (`validate_circuit`), capture a cropped headless EWB screenshot (`open_in_ewb(mode='headless')` -> "
        "`screenshot_ewb(crop='circuit')` -> `stop_ewb()`), and verify all wires are straight and legible."
    )
