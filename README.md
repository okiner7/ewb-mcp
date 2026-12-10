# ewb-mcp

Native `.ewb` file codec, Wine Virtual Desktop launcher (for Hyprland/Wayland), and upcoming MCP server for **Electronics Workbench 5.12**.

> **Note:** Proprietary Electronics Workbench 5.12 binaries (`WEWB32.EXE`, DLLs, models) and Wine prefixes are **not** included in this repository. Point `EWB_DIR` to your local `EWB512` folder.

## Stage 1 Status (Completed)

- **Native `.ewb` codec (`ewb_mcp.codec` / `ewb-codec`)**:
  - Full encode & decode for all three `WEWB32.EXE` encryption modes:
    - `EncryptionType: 0` — raw uncompressed plaintext
    - `EncryptionType: 1` — 32-byte block reverse + rolling 32-bit XOR cipher (`A`..`P` nibbles)
    - `EncryptionType: 2` — 1024-byte chunks compressed with PKWARE DCL (`implode`/`explode`), 5+3-bit ASCII packing, `$` chunk delimiters, `!` EOF, and XOR-aggregated CRC-32 footer
  - Verified against all 102 sample `.ewb` files shipped with EWB 5.12 (100% CRC match).
- **Hyprland-friendly Wine Virtual Desktop launcher (`ewb_mcp.wine_launcher` / `ewb-launch`)**:
  - Dedicated isolated Wine prefix (`~/.local/share/ewb-mcp/wineprefix`) with `win98` compatibility, `EWBFNT.FON` installed, `mfc42`/`msvcrt` DLL overrides, and Wine Virtual Desktop (`EWB512`, `1280x960`) so Hyprland stops tiling/scattering EWB's floating toolbars and instrument windows.
  - Supports `visible` and `headless` (`xvfb-run`) modes + `doctor` diagnostics.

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
- **Stage 2 (next):** `.ewb` AST/circuit builder, component/instrument/model registry (`MODELS/`), SPICE `.cir` bridge, stateful workbench sessions, SVG/PNG preview renderer.
- **Stage 3:** `ngspice` DC/AC/Transient/Bode runner + live Wine EWB GUI controller & screenshots.
- **Stage 4:** FastMCP server (`stdio` + `--http`) and Antigravity / Claude Desktop / Cursor integration.
