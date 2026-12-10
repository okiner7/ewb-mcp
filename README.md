# ewb-mcp

Native `.ewb` file codec, Wine Virtual Desktop launcher (for Hyprland/Wayland), and upcoming MCP server for **Electronics Workbench 5.12**.

> **Note:** Proprietary Electronics Workbench 5.12 binaries (`WEWB32.EXE`, DLLs, models) and Wine prefixes are **not** included in this repository. Point `EWB_DIR` to your local `EWB512` folder.

## Stage 1 & Stage 2 Status (Completed)

- **Stage 1 — Native `.ewb` codec & Wine Virtual Desktop launcher:**
  - `ewb_mcp.codec` (`ewb-codec`): full encode/decode for `EncryptionType 0/1/2` (plaintext, rolling XOR, PKWARE DCL + XOR-CRC32), verified on all 102 EWB 5.12 sample files.
  - `ewb_mcp.wine_launcher` (`ewb-launch`): dedicated Wine prefix (`~/.local/share/ewb-mcp/wineprefix`) with `win98`, `EWBFNT.FON`, `mfc42`/`msvcrt` overrides, `visible` + `headless` (`xvfb-run`) modes, `doctor` diagnostics, and Wine Virtual Desktop (`EWB512`) so Hyprland keeps all floating toolbars & instruments inside one clean window.
- **Stage 2 — Circuit Tree, Catalog, Stateful Builder, SPICE Bridge & SVG Preview:**
  - `ewb_mcp.ewb_tree`: lossless parser & serializer for decoded `.ewb` AST trees (102/102 EWB512 round-trip verified).
  - `ewb_mcp.catalog`: built-in `Comp` (`PartNum 0..39`), virtual `Instrument` (`PartNum 2..8`), `ExtComp` (`DIGITAL:*`, `ANALOG:*`, `CHIP:*`), SI engineering value parser, plus `MODELS/` (171 `.LIB` files) and `CIRCUITS/` indexers.
  - `ewb_mcp.session`: stateful step-by-step workbench API (`create_session`, `open_circuit`, `add_component`, `add_instrument`, `configure_instrument`, `set_value`, `move_component`, `remove_element`, `connect_pins`, `disconnect_pins`, `validate`, `save`).
  - `ewb_mcp.spice`: bidirectional SPICE3/ngspice `.cir` export & import with automatic model lookup from `MODELS/`.
  - `ewb_mcp.renderer`: instant zero-dependency SVG schematic preview renderer (with optional PNG export).

## Quick Start

```bash
cd /home/vinio666/Projects/ewb-mcp
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Check environment
.venv/bin/ewb-launch doctor

# Initialize dedicated Wine Virtual Desktop prefix
.venv/bin/ewb-launch setup

# Launch EWB 5.12 cleanly in Hyprland (optionally with a .ewb file)
./scripts/ewb-launch.sh /home/vinio666/Projects/EWB512/toe1.ewb
```

### Codec CLI

```bash
# Inspect header, CRC-32, and element counts
.venv/bin/ewb-codec inspect /home/vinio666/Projects/EWB512/toe1.ewb

# Decode any .ewb (EncryptionType 0/1/2) to readable plaintext
.venv/bin/ewb-codec decode /home/vinio666/Projects/EWB512/toe1.ewb -o /tmp/toe1.txt

# Re-encode plaintext back to native .ewb (default EncryptionType 2, or -t 0 / -t 1)
.venv/bin/ewb-codec encode /tmp/toe1.txt -o /tmp/toe1_roundtrip.ewb -t 2
```

### Optional Hyprland Window Rule

Add to `~/.config/hypr/hyprland.conf` if you want the Wine Virtual Desktop window to float centered at its exact native resolution:

```ini
windowrulev2 = float, class:^(explorer\.exe)$, title:^(EWB512 - Wine desktop)$
windowrulev2 = center, class:^(explorer\.exe)$, title:^(EWB512 - Wine desktop)$
```

## Roadmap

- **Stage 1 (done):** `.ewb` format reverse-engineering & codec + Wine Virtual Desktop launcher.
- **Stage 2 (done):** `.ewb` AST parser/serializer, component/instrument/model catalog (`MODELS/`), stateful workbench sessions, SPICE `.cir` bridge, and SVG preview renderer.
- **Stage 3 (next):** `ngspice` DC/AC/Transient/Bode runner + live Wine EWB GUI controller & screenshots.
- **Stage 4:** FastMCP server (`stdio` + `--http`) and Antigravity / Claude Desktop / Cursor integration.
