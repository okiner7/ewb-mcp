"""Bidirectional SPICE3/ngspice (.cir) <-> EWB CircuitSession bridge."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from ewb_mcp.catalog import (
    FREQ_SCALE,
    ModelsCatalog,
    format_spice_number,
    parse_eng_value,
)
from ewb_mcp.instruments import decode_all_inst_settings
from ewb_mcp.session import CircuitSession, SessionManager


def _spice_ref(prefix: str, ref_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_]", "_", ref_id)
    if clean.upper().startswith(prefix.upper()):
        return clean
    return f"{prefix}{clean}"


def _sanitize_model_name(name: str, fallback: str) -> str:
    raw = name.split(":", 1)[-1].strip() if name else ""
    if not raw or raw.lower() == "ideal":
        return fallback
    return re.sub(r"[^A-Za-z0-9_]", "_", raw)


def export_spice(
    session: CircuitSession,
    models_catalog: ModelsCatalog | None = None,
    include_models: bool = True,
    title: str | None = None,
) -> dict[str, Any]:
    """Convert a CircuitSession into a SPICE3/ngspice netlist string + probe metadata."""
    nets = session.compute_nets()
    lines: list[str] = [f"* {title or session.name} (exported by ewb-mcp)"]
    if session.header.description:
        for dline in session.header.description.splitlines():
            lines.append(f"* {dline}")

    needed_models: dict[str, str] = {}  # model_name -> SPICE .MODEL/.SUBCKT text
    probes: list[dict[str, Any]] = []
    warnings: list[str] = []

    def pin_net(ref_id: str, pin_idx: int) -> str:
        return nets.get((ref_id, pin_idx), f"NC_{ref_id}_{pin_idx}")

    def ensure_model(raw_name: str, default_name: str, default_def: str, category: str | None = None) -> str:
        mname = _sanitize_model_name(raw_name, default_name)
        if mname in needed_models:
            return mname
        if mname in session.custom_spice_models:
            needed_models[mname] = session.custom_spice_models[mname]
            return mname
        if models_catalog is not None and raw_name and raw_name.lower() != "ideal":
            entry = models_catalog.get_model(raw_name, category=category)
            if entry is not None:
                needed_models[entry.name] = entry.definition
                return entry.name
        needed_models[default_name] = default_def
        return default_name

    for el in session.elements:
        t = el.type_id
        if t in ("ground", "connector", "node_marker"):
            continue

        if t == "resistor":
            val = el.primary_si_value() or 1000.0
            lines.append(
                f"{_spice_ref('R', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {format_spice_number(val)}"
            )
        elif t == "capacitor":
            val = el.primary_si_value() or 1e-6
            lines.append(
                f"{_spice_ref('C', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {format_spice_number(val)}"
            )
        elif t == "inductor":
            val = el.primary_si_value() or 1e-3
            lines.append(
                f"{_spice_ref('L', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {format_spice_number(val)}"
            )
        elif t == "dc_voltage":
            val = el.primary_si_value() if el.primary_si_value() is not None else 12.0
            lines.append(
                f"{_spice_ref('V', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} DC {format_spice_number(val)}"
            )
        elif t == "ac_voltage":
            vrms = el.primary_si_value() if el.primary_si_value() is not None else 12.0
            vpeak = vrms * math.sqrt(2.0)
            freq = FREQ_SCALE.to_si(
                el.values[1] if len(el.values) > 1 else 60.0,
                el.units[1] if len(el.units) > 1 else 0,
            )
            phase = el.values[2] if len(el.values) > 2 else 0.0
            lines.append(
                f"{_spice_ref('V', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} "
                f"SIN(0 {format_spice_number(vpeak)} {format_spice_number(freq)} 0 0 {phase:g}) "
                f"AC {format_spice_number(vrms)} {phase:g}"
            )
        elif t == "dc_current":
            val = el.primary_si_value() if el.primary_si_value() is not None else 1.0
            lines.append(
                f"{_spice_ref('I', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} DC {format_spice_number(val)}"
            )
        elif t == "ac_current":
            irms = el.primary_si_value() if el.primary_si_value() is not None else 1.0
            ipeak = irms * math.sqrt(2.0)
            freq = FREQ_SCALE.to_si(
                el.values[1] if len(el.values) > 1 else 60.0,
                el.units[1] if len(el.units) > 1 else 0,
            )
            phase = el.values[2] if len(el.values) > 2 else 0.0
            lines.append(
                f"{_spice_ref('I', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} "
                f"SIN(0 {format_spice_number(ipeak)} {format_spice_number(freq)} 0 0 {phase:g}) "
                f"AC {format_spice_number(irms)} {phase:g}"
            )
        elif t == "vcc":
            val = el.primary_si_value() if el.primary_si_value() is not None else 5.0
            lines.append(
                f"{_spice_ref('V', el.ref_id)} {pin_net(el.ref_id, 0)} 0 DC {format_spice_number(val)}"
            )
        elif t in ("diode", "zener", "led"):
            cat = {"diode": "DIODE", "zener": "ZENER", "led": "LED"}[t]
            default_def = (
                ".MODEL EWB_D_IDEAL D (IS=1e-14 N=1 RS=0.01)"
                if t != "zener"
                else ".MODEL EWB_ZENER_IDEAL D (IS=1e-14 N=1 BV=5.1 IBV=5m)"
            )
            dname = "EWB_ZENER_IDEAL" if t == "zener" else "EWB_D_IDEAL"
            mname = ensure_model(el.model_name, dname, default_def, category=cat)
            lines.append(
                f"{_spice_ref('D', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {mname}"
            )
        elif t in ("bjt_npn", "bjt_pnp"):
            is_npn = t == "bjt_npn"
            dname = "EWB_NPN_IDEAL" if is_npn else "EWB_PNP_IDEAL"
            default_def = f".MODEL {dname} {'NPN' if is_npn else 'PNP'} (IS=1e-16 BF=100 VAF=100)"
            mname = ensure_model(
                el.model_name, dname, default_def, category="BJT_NPN" if is_npn else "BJT_PNP"
            )
            # EWB BJT pinout: 0=B, 1=C, 2=E; SPICE Q expects: C B E
            lines.append(
                f"{_spice_ref('Q', el.ref_id)} {pin_net(el.ref_id, 1)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 2)} {mname}"
            )
        elif t in ("jfet_n", "jfet_p"):
            is_n = t == "jfet_n"
            dname = "EWB_NJF_IDEAL" if is_n else "EWB_PJF_IDEAL"
            default_def = f".MODEL {dname} {'NJF' if is_n else 'PJF'} (VTO=-2 BETA=1e-3)"
            mname = ensure_model(
                el.model_name, dname, default_def, category="JFET_N" if is_n else "JFET_P"
            )
            lines.append(
                f"{_spice_ref('J', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {pin_net(el.ref_id, 2)} {mname}"
            )
        elif t in ("mosfet_n", "mosfet_p"):
            is_n = t == "mosfet_n"
            dname = "EWB_NMOS_IDEAL" if is_n else "EWB_PMOS_IDEAL"
            default_def = f".MODEL {dname} {'NMOS' if is_n else 'PMOS'} (LEVEL=1 VTO={'1.5' if is_n else '-1.5'} KP=2e-3)"
            mname = ensure_model(
                el.model_name, dname, default_def, category="MOS_3TEN" if is_n else "MOS_3TEP"
            )
            ns = pin_net(el.ref_id, 2)
            lines.append(
                f"{_spice_ref('M', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {ns} {ns} {mname}"
            )
        elif t == "opamp":
            op_def = (
                ".SUBCKT EWB_IDEAL_OPAMP inp inm out\n"
                "RIN inp inm 10Meg\n"
                "EGAIN int 0 inp inm 1e6\n"
                "ROUT int out 10\n"
                ".ENDS EWB_IDEAL_OPAMP"
            )
            mname = ensure_model(el.model_name, "EWB_IDEAL_OPAMP", op_def, category="OPAMP_5T")
            lines.append(
                f"{_spice_ref('X', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {pin_net(el.ref_id, 2)} {mname}"
            )
        elif t == "ammeter":
            sname = _spice_ref("V", f"AM_{el.ref_id}")
            n0, n1 = pin_net(el.ref_id, 0), pin_net(el.ref_id, 1)
            lines.append(f"{sname} {n0} {n1} DC 0")
            probes.append({"kind": "ammeter", "ref_id": el.ref_id, "spice_source": sname, "nodes": [n0, n1]})
        elif t == "voltmeter":
            n0, n1 = pin_net(el.ref_id, 0), pin_net(el.ref_id, 1)
            lines.append(f"{_spice_ref('R', f'VM_{el.ref_id}')} {n0} {n1} 10Meg")
            probes.append({"kind": "voltmeter", "ref_id": el.ref_id, "nodes": [n0, n1]})
        elif t == "bulb":
            # Power P and rated voltage V -> R = V^2 / P
            p_w = el.values[0] if len(el.values) > 0 and el.values[0] > 0 else 10.0
            v_r = el.values[1] if len(el.values) > 1 and el.values[1] > 0 else 12.0
            r_eq = (v_r * v_r) / p_w
            lines.append(
                f"{_spice_ref('R', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} {format_spice_number(r_eq)}"
            )
        elif t == "fuse":
            lines.append(
                f"{_spice_ref('R', el.ref_id)} {pin_net(el.ref_id, 0)} {pin_net(el.ref_id, 1)} 0.01"
            )
        elif t == "potentiometer":
            total_r = el.primary_si_value() or 10000.0
            pct = max(0.01, min(0.99, (el.values[1] if len(el.values) > 1 else 50.0) / 100.0))
            n0, n1, nw = pin_net(el.ref_id, 0), pin_net(el.ref_id, 1), pin_net(el.ref_id, 2)
            lines.append(f"{_spice_ref('R', el.ref_id)}_A {n0} {nw} {format_spice_number(total_r * pct)}")
            lines.append(f"{_spice_ref('R', el.ref_id)}_B {nw} {n1} {format_spice_number(total_r * (1.0 - pct))}")
        elif t == "function_generator":
            fg_dec = decode_all_inst_settings(session.template_tree).get("function_generator", {})
            fg_legacy = session.instrument_settings.get("function_generator", {})
            waveform = str(fg_dec.get("waveform") or fg_legacy.get("waveform") or fg_legacy.get("Wave") or "sine").lower()
            amp = float(fg_dec.get("amplitude_v", fg_legacy.get("Amp", 10.0)))
            freq = max(1e-6, float(fg_dec.get("frequency_hz", fg_legacy.get("Freq", 1000.0))))
            offset = float(fg_dec.get("offset_v", fg_legacy.get("Offset", 0.0)))
            duty = max(1.0, min(99.0, float(fg_dec.get("duty_cycle_pct", 50.0))))
            period = 1.0 / freq

            def _fg_expr(sign: float) -> str:
                a = amp * sign
                o = offset * sign
                ac_mag = abs(amp) / math.sqrt(2.0)
                if waveform == "square":
                    tr = period * 1e-3
                    pw = max(tr, period * (duty / 100.0) - tr)
                    return f"PULSE({o - a:g} {o + a:g} 0 {tr:g} {tr:g} {pw:g} {period:g}) AC {ac_mag:g}"
                if waveform == "triangle":
                    tr = max(period * 1e-4, period * (duty / 100.0))
                    tf = max(period * 1e-4, period - tr)
                    return f"PULSE({o - a:g} {o + a:g} 0 {tr:g} {tf:g} 0 {period:g}) AC {ac_mag:g}"
                return f"SIN({o:g} {a:g} {freq:g}) AC {ac_mag:g}"

            # EWB Function Generator pinout: 0='-', 1='COM', 2='+'
            nneg = nets.get((el.ref_id, 0))
            ncom = pin_net(el.ref_id, 1)
            np_net = nets.get((el.ref_id, 2))
            if np_net is not None or nneg is None:
                lines.append(f"{_spice_ref('V', el.ref_id)} {np_net or pin_net(el.ref_id, 2)} {ncom} {_fg_expr(1.0)}")
            if nneg is not None and nneg != ncom:
                lines.append(f"{_spice_ref('V', el.ref_id)}_NEG {nneg} {ncom} {_fg_expr(-1.0)}")
        elif el.element_kind == "Instrument":
            spec = el.spec
            pin_map = {
                p.name: pin_net(el.ref_id, p.index)
                for p in (spec.pins if spec else ())
                if (el.ref_id, p.index) in nets
            }
            probes.append({"kind": t, "ref_id": el.ref_id, "pins": pin_map})
            lines.append(f"* Instrument {el.ref_id} ({t}): {pin_map}")
        else:
            warnings.append(f"Element {el.ref_id} ({t}) has no built-in SPICE analog card; emitted as comment.")
            lines.append(f"* Unmapped element {el.ref_id} ({t})")

    if include_models and needed_models:
        lines.append("")
        lines.append("* --- Device Models ---")
        for mdef in needed_models.values():
            lines.append(mdef)

    lines.append(".END")
    return {
        "netlist": "\n".join(lines) + "\n",
        "probes": probes,
        "warnings": warnings,
    }


def _preprocess_spice_lines(text: str) -> list[str]:
    """Join '+' continuation lines and strip blank/comment lines."""
    raw_lines = text.splitlines()
    joined: list[str] = []
    for i, line in enumerate(raw_lines):
        stripped = line.strip()
        if not stripped:
            continue
        if i == 0 and not stripped.startswith((".", "*")):
            # First line in SPICE is traditionally the title
            joined.append(f"* TITLE: {stripped}")
            continue
        if stripped.startswith("+") and joined:
            joined[-1] = joined[-1] + " " + stripped[1:].strip()
        else:
            joined.append(stripped)
    return joined


def import_spice(
    netlist_text: str,
    manager: SessionManager | None = None,
    name: str = "spice_import",
    session_id: str | None = None,
) -> CircuitSession:
    """Parse a SPICE3/ngspice netlist into a new stateful EWB CircuitSession."""
    sess = (
        manager.create_session(name=name, session_id=session_id)
        if manager is not None
        else CircuitSession(session_id=session_id or "spice", name=name)
    )

    lines = _preprocess_spice_lines(netlist_text)
    net_endpoints: dict[str, list[tuple[str, int]]] = defaultdict(list)

    in_subckt = False
    subckt_name = ""
    subckt_buf: list[str] = []

    for line in lines:
        upper = line.upper()
        if upper.startswith(".SUBCKT"):
            in_subckt = True
            parts = line.split()
            subckt_name = parts[1] if len(parts) > 1 else "SUB"
            subckt_buf = [line]
            continue
        if in_subckt:
            subckt_buf.append(line)
            if upper.startswith(".ENDS"):
                sess.custom_spice_models[subckt_name] = "\n".join(subckt_buf)
                in_subckt = False
            continue

        if line.startswith("*") or line.startswith(";"):
            if upper.startswith("* TITLE:") and not sess.header.description:
                sess.header.description = line.split(":", 1)[1].strip()
            continue

        if upper.startswith(".MODEL"):
            parts = line.split()
            if len(parts) >= 3:
                sess.custom_spice_models[parts[1]] = line
            continue

        if upper.startswith("."):
            continue

        # Strip inline ';' comments
        code = line.split(";", 1)[0].strip()
        tokens = code.split()
        if len(tokens) < 3:
            continue

        ref = tokens[0]
        kind = ref[0].upper()

        if kind == "R" and len(tokens) >= 4:
            el = sess.add_component("resistor", ref_id=ref, value=tokens[3])
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
        elif kind == "C" and len(tokens) >= 4:
            el = sess.add_component("capacitor", ref_id=ref, value=tokens[3])
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
        elif kind == "L" and len(tokens) >= 4:
            el = sess.add_component("inductor", ref_id=ref, value=tokens[3])
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
        elif kind in ("V", "I") and len(tokens) >= 4:
            rest = " ".join(tokens[3:])
            sin_m = re.search(r"SIN\s*\(\s*([^\s,)]+)\s+([^\s,)]+)\s+([^\s,)]+)", rest, re.I)
            ac_m = re.search(r"\bAC\s+([^\s]+)", rest, re.I)
            dc_m = re.search(r"\bDC\s+([^\s]+)", rest, re.I)
            if sin_m:
                vpeak = parse_eng_value(sin_m.group(2))
                freq = parse_eng_value(sin_m.group(3))
                vrms = vpeak / math.sqrt(2.0)
                ctype = "ac_voltage" if kind == "V" else "ac_current"
                el = sess.add_component(ctype, ref_id=ref, value=vrms, freq=freq)
            elif ac_m and not dc_m:
                vrms = parse_eng_value(ac_m.group(1))
                ctype = "ac_voltage" if kind == "V" else "ac_current"
                el = sess.add_component(ctype, ref_id=ref, value=vrms, freq=1000.0)
            else:
                val_tok = dc_m.group(1) if dc_m else tokens[3]
                ctype = "dc_voltage" if kind == "V" else "dc_current"
                el = sess.add_component(ctype, ref_id=ref, value=val_tok)
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
        elif kind == "D" and len(tokens) >= 4:
            el = sess.add_component("diode", ref_id=ref, model=tokens[3])
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
        elif kind == "Q" and len(tokens) >= 5:
            mod_name = tokens[4]
            mdef = sess.custom_spice_models.get(mod_name, "").upper()
            ctype = "bjt_pnp" if "PNP" in mdef else "bjt_npn"
            el = sess.add_component(ctype, ref_id=ref, model=mod_name)
            # SPICE Q tokens: C B E -> EWB pins: 1=C, 0=B, 2=E
            net_endpoints[tokens[1]].append((el.ref_id, 1))
            net_endpoints[tokens[2]].append((el.ref_id, 0))
            net_endpoints[tokens[3]].append((el.ref_id, 2))
        elif kind == "J" and len(tokens) >= 5:
            mod_name = tokens[4]
            mdef = sess.custom_spice_models.get(mod_name, "").upper()
            ctype = "jfet_p" if "PJF" in mdef else "jfet_n"
            el = sess.add_component(ctype, ref_id=ref, model=mod_name)
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
            net_endpoints[tokens[3]].append((el.ref_id, 2))
        elif kind == "M" and len(tokens) >= 6:
            mod_name = tokens[5]
            mdef = sess.custom_spice_models.get(mod_name, "").upper()
            ctype = "mosfet_p" if "PMOS" in mdef else "mosfet_n"
            el = sess.add_component(ctype, ref_id=ref, model=mod_name)
            net_endpoints[tokens[1]].append((el.ref_id, 0))
            net_endpoints[tokens[2]].append((el.ref_id, 1))
            net_endpoints[tokens[3]].append((el.ref_id, 2))
        elif kind == "X" and len(tokens) >= 5:
            # 3-terminal op-amp subcircuit heuristic (X1 inp inm out MODEL)
            el = sess.add_component("opamp", ref_id=ref, model=tokens[-1])
            for pidx, node in enumerate(tokens[1 : min(4, len(tokens) - 1)]):
                net_endpoints[node].append((el.ref_id, pidx))

    # Add ground element if net '0' or 'GND' is referenced
    gnd_key = next((k for k in net_endpoints if k.upper() in ("0", "GND")), None)
    if gnd_key is not None:
        gnd = sess.add_component("ground", ref_id="GND1")
        net_endpoints[gnd_key].append((gnd.ref_id, 0))

    # Daisy-chain all pins belonging to each electrical net
    for _net, endpoints in net_endpoints.items():
        if len(endpoints) < 2:
            continue
        for idx in range(len(endpoints) - 1):
            r1, p1 = endpoints[idx]
            r2, p2 = endpoints[idx + 1]
            sess.connect_pins(r1, p1, r2, p2)

    return sess
