"""Circuit simulation engine: ngspice batch runner + built-in MNA linear DC/AC fallback.

Supported analyses:
  - simulate_dc_op:      DC operating point (node voltages, branch currents, meter readings).
  - simulate_dc_sweep:   DC transfer curve sweeping a voltage/current source.
  - simulate_ac:         AC frequency sweep & Bode response (magnitude, dB, phase, -3dB f_c).
  - simulate_transient:  Time-domain transient waveforms (via ngspice).

When `ngspice` is installed on PATH, all nonlinear/analog SPICE circuits run on ngspice.
When `ngspice` is not yet installed, linear circuits (R, L, C, DC/AC sources, ideal op-amps,
controlled sources, voltmeters, ammeters, potentiometers) automatically run on the built-in
Modified Nodal Analysis (MNA) solver with zero external dependencies.
"""

from __future__ import annotations

import cmath
import math
import pathlib
import re
import shutil
import subprocess
import tempfile
from typing import Any, Literal

from ewb_mcp.catalog import FREQ_SCALE, ModelsCatalog, format_spice_number, parse_eng_value
from ewb_mcp.instruments import decode_all_inst_settings
from ewb_mcp.session import CircuitSession
from ewb_mcp.spice import export_spice
from ewb_mcp.wine_launcher import find_ngspice, is_windows

EngineChoice = Literal["auto", "ngspice", "mna"]

_NONLINEAR_TYPES = frozenset(
    {"diode", "zener", "led", "bjt_npn", "bjt_pnp", "jfet_n", "jfet_p", "mosfet_n", "mosfet_p"}
)


class SimulationError(RuntimeError):
    """Raised when circuit simulation cannot complete."""


def _ngspice_install_hint() -> str:
    if is_windows():
        return "Install ngspice for Windows and add its bin/ folder to PATH (or set NGSPICE_BIN)."
    return "Install with: sudo pacman -S ngspice (Arch) or sudo apt install ngspice (Debian/Ubuntu)."


def ngspice_available() -> bool:
    return find_ngspice() is not None


def _has_nonlinear(session: CircuitSession) -> bool:
    return any(el.type_id in _NONLINEAR_TYPES for el in session.elements)


def _select_engine(session: CircuitSession, engine: EngineChoice, require_ngspice: bool = False) -> str:
    has_ng = ngspice_available()
    hint = _ngspice_install_hint()
    if engine == "ngspice":
        if not has_ng:
            raise SimulationError(
                f"`ngspice` is not installed. {hint} (Or pass engine='mna' for linear DC/AC circuits.)"
            )
        return "ngspice"
    if engine == "mna":
        if require_ngspice:
            raise SimulationError(f"Transient simulation requires `ngspice`. {hint}")
        return "mna"
    # engine == "auto"
    if has_ng:
        return "ngspice"
    if require_ngspice:
        raise SimulationError(f"Transient simulation requires `ngspice` (not currently installed). {hint}")
    if _has_nonlinear(session):
        raise SimulationError(
            f"Circuit contains nonlinear semiconductors (diode/BJT/FET) which require `ngspice`. {hint}"
        )
    return "mna"


# ---------------------------------------------------------------------------
# Pure-Python Gaussian Elimination (float & complex) for MNA solver
# ---------------------------------------------------------------------------

def _solve_linear_system(A: list[list[complex]], b: list[complex]) -> list[complex]:
    """Solve A*x = b via Gaussian elimination with partial pivoting."""
    n = len(b)
    if n == 0:
        return []
    M = [row[:] + [b[i]] for i, row in enumerate(A)]

    for col in range(n):
        # Partial pivoting
        pivot_row = max(range(col, n), key=lambda r: abs(M[r][col]))
        pivot_val = M[pivot_row][col]
        if abs(pivot_val) < 1e-18:
            raise SimulationError(
                f"Singular circuit matrix at equation {col} (floating node or shorted voltage source loop)."
            )
        if pivot_row != col:
            M[col], M[pivot_row] = M[pivot_row], M[col]

        inv_p = 1.0 / M[col][col]
        row_c = M[col]
        for j in range(col, n + 1):
            row_c[j] *= inv_p

        for r in range(n):
            if r == col:
                continue
            factor = M[r][col]
            if factor == 0:
                continue
            row_r = M[r]
            for j in range(col, n + 1):
                row_r[j] -= factor * row_c[j]

    return [M[i][n] for i in range(n)]


def _mna_solve(
    session: CircuitSession,
    *,
    mode: Literal["dc", "ac"],
    freq_hz: float = 0.0,
    source_overrides: dict[str, float] | None = None,
) -> tuple[dict[str, complex], dict[str, complex], list[str]]:
    """Assemble and solve linear Modified Nodal Analysis equations for DC or AC."""
    nets = session.compute_nets()
    warnings: list[str] = []
    overrides = source_overrides or {}

    all_nets = sorted(set(nets.values()), key=lambda s: (0 if s == "0" else 1, int(s) if s.isdigit() else 9999, s))
    if not all_nets:
        raise SimulationError("Circuit has no electrical nodes.")

    ref_net = "0"
    if "0" not in all_nets:
        # Gracefully pick the first net as virtual reference (0V) so differential
        # instrument readings (like toe1.ewb multimeter) still compute accurately.
        ref_net = all_nets[0]
        warnings.append(
            f"No GND component found; temporarily referencing net '{ref_net}' as 0V "
            "(differential voltages remain exact)."
        )

    non_ref = [n for n in all_nets if n != ref_net]
    node_idx = {n: i for i, n in enumerate(non_ref)}
    n_nodes = len(non_ref)

    # Identify elements that require extra current branch unknowns in MNA
    # (voltage sources, DC inductors, ammeters, VCVS, op-amps, function generators).
    v_branches: list[tuple[str, str, str, complex, tuple[str, str, float] | None]] = []
    # tuple: (branch_name, n_plus, n_minus, rhs_val, optional_vcvs(ctrl+, ctrl-, gain))

    omega = 2.0 * math.pi * freq_hz

    def pnet(ref_id: str, pin_idx: int) -> str:
        return nets.get((ref_id, pin_idx), ref_net)

    # First collect voltage branches so we know total matrix dimension
    for el in session.elements:
        t = el.type_id
        if t == "dc_voltage":
            val = overrides.get(el.ref_id, el.primary_si_value() or 0.0)
            rhs = complex(val, 0.0) if mode == "dc" else complex(0.0, 0.0)
            v_branches.append((el.ref_id, pnet(el.ref_id, 0), pnet(el.ref_id, 1), rhs, None))
        elif t == "ac_voltage":
            vrms = overrides.get(el.ref_id, el.primary_si_value() or 1.0)
            phase_deg = el.values[2] if len(el.values) > 2 else 0.0
            rhs = (
                complex(0.0, 0.0)
                if mode == "dc"
                else cmath.rect(vrms, math.radians(phase_deg))
            )
            v_branches.append((el.ref_id, pnet(el.ref_id, 0), pnet(el.ref_id, 1), rhs, None))
        elif t == "vcc":
            val = overrides.get(el.ref_id, el.primary_si_value() or 5.0)
            rhs = complex(val, 0.0) if mode == "dc" else complex(0.0, 0.0)
            v_branches.append((el.ref_id, pnet(el.ref_id, 0), ref_net, rhs, None))
        elif t == "function_generator":
            fg_dec = decode_all_inst_settings(session.template_tree).get("function_generator", {})
            fg_legacy = session.instrument_settings.get("function_generator", {})
            amp = float(fg_dec.get("amplitude_v", fg_legacy.get("Amp", 10.0)))
            offset = float(fg_dec.get("offset_v", fg_legacy.get("Offset", 0.0)))
            rhs = complex(offset, 0.0) if mode == "dc" else complex(amp / math.sqrt(2.0), 0.0)
            nneg = nets.get((el.ref_id, 0))
            ncom = pnet(el.ref_id, 1)
            npos = nets.get((el.ref_id, 2))
            if npos is not None or nneg is None:
                v_branches.append((el.ref_id, npos or pnet(el.ref_id, 2), ncom, rhs, None))
            if nneg is not None and nneg != ncom:
                v_branches.append((f"{el.ref_id}_NEG", nneg, ncom, -rhs, None))
        elif t == "ammeter":
            v_branches.append((el.ref_id, pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(0.0, 0.0), None))
        elif t == "inductor" and mode == "dc":
            # Ideal inductor is a 0V short at DC
            v_branches.append((el.ref_id, pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(0.0, 0.0), None))
        elif t == "vcvs":
            gain = el.values[0] if el.values else 1.0
            v_branches.append(
                (el.ref_id, pnet(el.ref_id, 2), pnet(el.ref_id, 3), complex(0.0, 0.0), (pnet(el.ref_id, 0), pnet(el.ref_id, 1), gain))
            )
        elif t == "opamp":
            # Ideal op-amp: V(out) - 0 = 1e6 * (V(+) - V(-))
            v_branches.append(
                (el.ref_id, pnet(el.ref_id, 2), ref_net, complex(0.0, 0.0), (pnet(el.ref_id, 0), pnet(el.ref_id, 1), 1e6))
            )

    dim = n_nodes + len(v_branches)
    A: list[list[complex]] = [[complex(0.0) for _ in range(dim)] for _ in range(dim)]
    b: list[complex] = [complex(0.0) for _ in range(dim)]

    def stamp_admittance(n1: str, n2: str, y: complex) -> None:
        i1 = node_idx.get(n1)
        i2 = node_idx.get(n2)
        if i1 is not None:
            A[i1][i1] += y
        if i2 is not None:
            A[i2][i2] += y
        if i1 is not None and i2 is not None:
            A[i1][i2] -= y
            A[i2][i1] -= y

    def stamp_current(n_plus: str, n_minus: str, curr: complex) -> None:
        # Current enters n_minus and leaves n_plus? Standard SPICE: current flows from n_plus to n_minus!
        ip = node_idx.get(n_plus)
        im = node_idx.get(n_minus)
        if ip is not None:
            b[ip] -= curr
        if im is not None:
            b[im] += curr

    # Tiny GMIN to ground to prevent singular matrices on disconnected islands
    for i in range(n_nodes):
        A[i][i] += complex(1e-12, 0.0)

    for el in session.elements:
        t = el.type_id
        if t == "resistor":
            r = el.primary_si_value()
            if not r or r <= 0:
                raise SimulationError(f"Invalid resistance on {el.ref_id}: {r}")
            stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(1.0 / r, 0.0))
        elif t == "capacitor":
            c = el.primary_si_value() or 0.0
            if mode == "ac" and omega > 0:
                stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(0.0, omega * c))
        elif t == "inductor" and mode == "ac":
            l_val = el.primary_si_value() or 1e-3
            if omega > 0 and l_val > 0:
                stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(0.0, -1.0 / (omega * l_val)))
        elif t == "dc_current":
            val = overrides.get(el.ref_id, el.primary_si_value() or 0.0)
            if mode == "dc":
                stamp_current(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(val, 0.0))
        elif t == "ac_current":
            irms = overrides.get(el.ref_id, el.primary_si_value() or 1.0)
            phase_deg = el.values[2] if len(el.values) > 2 else 0.0
            if mode == "ac":
                stamp_current(
                    pnet(el.ref_id, 0),
                    pnet(el.ref_id, 1),
                    cmath.rect(irms, math.radians(phase_deg)),
                )
        elif t == "voltmeter":
            stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(1e-7, 0.0))
        elif t == "bulb":
            p_w = el.values[0] if len(el.values) > 0 and el.values[0] > 0 else 10.0
            v_r = el.values[1] if len(el.values) > 1 and el.values[1] > 0 else 12.0
            stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(p_w / (v_r * v_r), 0.0))
        elif t == "fuse":
            stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(100.0, 0.0))
        elif t == "potentiometer":
            total_r = el.primary_si_value() or 10000.0
            pct = max(0.01, min(0.99, (el.values[1] if len(el.values) > 1 else 50.0) / 100.0))
            nw = pnet(el.ref_id, 2)
            stamp_admittance(pnet(el.ref_id, 0), nw, complex(1.0 / (total_r * pct), 0.0))
            stamp_admittance(nw, pnet(el.ref_id, 1), complex(1.0 / (total_r * (1.0 - pct)), 0.0))
        elif t == "vccs":
            gm = complex(el.values[0] if el.values else 1.0, 0.0)
            cp, cm = node_idx.get(pnet(el.ref_id, 0)), node_idx.get(pnet(el.ref_id, 1))
            op, om = node_idx.get(pnet(el.ref_id, 2)), node_idx.get(pnet(el.ref_id, 3))
            if op is not None and cp is not None:
                A[op][cp] += gm
            if op is not None and cm is not None:
                A[op][cm] -= gm
            if om is not None and cp is not None:
                A[om][cp] -= gm
            if om is not None and cm is not None:
                A[om][cm] += gm
        elif t == "opamp":
            stamp_admittance(pnet(el.ref_id, 0), pnet(el.ref_id, 1), complex(1e-7, 0.0))

    # Stamp voltage-source branches
    for k, (_bname, np_net, nm_net, rhs, vcvs) in enumerate(v_branches):
        row = n_nodes + k
        ip = node_idx.get(np_net)
        im = node_idx.get(nm_net)
        if ip is not None:
            A[ip][row] += 1.0
            A[row][ip] += 1.0
        if im is not None:
            A[im][row] -= 1.0
            A[row][im] -= 1.0
        if vcvs is not None:
            cp, cm, gain = vcvs
            icp = node_idx.get(cp)
            icm = node_idx.get(cm)
            if icp is not None:
                A[row][icp] -= gain
            if icm is not None:
                A[row][icm] += gain
        b[row] = rhs

    sol = _solve_linear_system(A, b)
    node_voltages: dict[str, complex] = {ref_net: complex(0.0, 0.0)}
    for net, idx in node_idx.items():
        node_voltages[net] = sol[idx]
    branch_currents: dict[str, complex] = {}
    for k, (bname, _np, _nm, _rhs, _vcvs) in enumerate(v_branches):
        branch_currents[bname] = sol[n_nodes + k]

    return node_voltages, branch_currents, warnings


def _compute_meter_readings(
    session: CircuitSession,
    node_voltages: dict[str, float],
    branch_currents: dict[str, float],
) -> dict[str, dict[str, Any]]:
    """Extract human-friendly readings for voltmeters, ammeters, and multimeters."""
    nets = session.compute_nets()
    readings: dict[str, dict[str, Any]] = {}
    for el in session.elements:
        if el.type_id in ("voltmeter", "multimeter"):
            n0 = nets.get((el.ref_id, 0))
            n1 = nets.get((el.ref_id, 1))
            if n0 in node_voltages and n1 in node_voltages:
                diff = node_voltages[n0] - node_voltages[n1]
                readings[el.ref_id] = {
                    "type": el.type_id,
                    "voltage_V": round(diff, 9),
                    "nodes": [n0, n1],
                }
        elif el.type_id == "ammeter":
            if el.ref_id in branch_currents:
                readings[el.ref_id] = {
                    "type": "ammeter",
                    "current_A": round(branch_currents[el.ref_id], 9),
                }
    return readings


# ---------------------------------------------------------------------------
# ngspice Batch Execution Helpers
# ---------------------------------------------------------------------------

def _strip_spice_end(netlist: str) -> str:
    """Strip only standalone `.END` lines without corrupting `.ENDS` subcircuit terminators."""
    return re.sub(r"(?im)^\s*\.end\s*$", "", netlist).rstrip()


def _run_ngspice_deck(deck: str, timeout_s: float = 20.0) -> tuple[str, str]:
    ng = find_ngspice()
    if not ng:
        raise SimulationError(f"`ngspice` not found in PATH. {_ngspice_install_hint()}")
    with tempfile.TemporaryDirectory(prefix="ewb_ngspice_") as tmpdir:
        cir_path = pathlib.Path(tmpdir) / "circuit.cir"
        cir_path.write_text(deck, encoding="utf-8")
        proc = subprocess.run(
            [ng, "-b", str(cir_path)],
            cwd=tmpdir,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode != 0 and "Error" in (proc.stderr + proc.stdout):
            raise SimulationError(
                f"ngspice exited with code {proc.returncode}:\n{proc.stderr.strip() or proc.stdout.strip()}"
            )
        return proc.stdout, proc.stderr


def _parse_ngspice_wrdata(path: pathlib.Path, col_names: list[str]) -> tuple[list[float], dict[str, list[float]]]:
    """Parse ngspice `wrdata` file (pairs of x, y columns per requested vector)."""
    xs: list[float] = []
    series: dict[str, list[float]] = {name: [] for name in col_names}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        vals = [float(p) for p in parts]
        xs.append(vals[0])
        for i, name in enumerate(col_names):
            # wrdata outputs (x, y) pair per vector -> index 2*i + 1
            y_idx = 2 * i + 1
            if y_idx < len(vals):
                series[name].append(vals[y_idx])
    return xs, series


# ---------------------------------------------------------------------------
# Public Simulation API
# ---------------------------------------------------------------------------

def simulate_dc_op(
    session: CircuitSession,
    *,
    engine: EngineChoice = "auto",
    models_catalog: ModelsCatalog | None = None,
) -> dict[str, Any]:
    """Compute DC operating point (node voltages, branch currents, meter readings)."""
    chosen = _select_engine(session, engine, require_ngspice=False)

    if chosen == "mna":
        nv_c, bc_c, warnings = _mna_solve(session, mode="dc")
        nv = {k: round(v.real, 9) for k, v in nv_c.items()}
        bc = {k: round(v.real, 9) for k, v in bc_c.items()}
        return {
            "analysis": "dc_op",
            "engine": "builtin_mna",
            "node_voltages": nv,
            "branch_currents": bc,
            "meters": _compute_meter_readings(session, nv, bc),
            "warnings": warnings,
        }

    # ngspice path
    sp = export_spice(session, models_catalog=models_catalog)
    base_deck = _strip_spice_end(sp["netlist"])
    deck = base_deck + "\n.op\n.control\nrun\nprint all\nquit\n.endc\n.END\n"
    stdout, _stderr = _run_ngspice_deck(deck)

    nv: dict[str, float] = {"0": 0.0}
    bc: dict[str, float] = {}
    for line in stdout.splitlines():
        m_v = re.match(r"^\s*(?:v\()?([a-zA-Z0-9_]+)\)?\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", line)
        if not m_v:
            continue
        name, val = m_v.group(1), float(m_v.group(2))
        if line.strip().lower().startswith("v(") or name.isdigit():
            nv[name] = round(val, 9)
        elif "#branch" in line.lower():
            bc[name.split("#")[0].upper()] = round(val, 9)

    return {
        "analysis": "dc_op",
        "engine": "ngspice",
        "node_voltages": nv,
        "branch_currents": bc,
        "meters": _compute_meter_readings(session, nv, bc),
        "warnings": sp["warnings"],
    }


def simulate_dc_sweep(
    session: CircuitSession,
    source_ref: str,
    start: float | str,
    stop: float | str,
    step: float | str,
    *,
    nodes: list[str] | None = None,
    engine: EngineChoice = "auto",
    models_catalog: ModelsCatalog | None = None,
) -> dict[str, Any]:
    """Run a DC sweep of `source_ref` from `start` to `stop` with increment `step`."""
    chosen = _select_engine(session, engine, require_ngspice=False)
    v_start = parse_eng_value(start)
    v_stop = parse_eng_value(stop)
    v_step = abs(parse_eng_value(step))
    if v_step <= 0:
        raise SimulationError("DC sweep step must be positive.")

    src = session.get_element(source_ref)
    nets = session.compute_nets()
    target_nodes = nodes or sorted({n for n in nets.values() if n != "0"})

    if chosen == "mna":
        xs: list[float] = []
        traces: dict[str, list[float]] = {f"V({n})": [] for n in target_nodes}
        warnings: list[str] = []
        n_pts = int(round(abs(v_stop - v_start) / v_step)) + 1
        direction = 1.0 if v_stop >= v_start else -1.0
        for idx in range(max(1, n_pts)):
            val = v_start + direction * idx * v_step
            if (direction > 0 and val > v_stop + 1e-12) or (direction < 0 and val < v_stop - 1e-12):
                break
            nv_c, _bc, w = _mna_solve(session, mode="dc", source_overrides={src.ref_id: val})
            if idx == 0:
                warnings = w
            xs.append(val)
            for n in target_nodes:
                traces[f"V({n})"].append(round(nv_c.get(n, 0.0).real, 9))
        return {
            "analysis": "dc_sweep",
            "engine": "builtin_mna",
            "source": src.ref_id,
            "x_label": f"{src.ref_id} (V)",
            "x_values": xs,
            "traces": traces,
            "warnings": warnings,
        }

    # ngspice path
    sp = export_spice(session, models_catalog=models_catalog)
    base_deck = _strip_spice_end(sp["netlist"])
    vec_exprs = [f"v({n})" for n in target_nodes]
    with tempfile.TemporaryDirectory(prefix="ewb_dc_") as tmpdir:
        out_dat = pathlib.Path(tmpdir) / "sweep.dat"
        deck = (
            f"{base_deck}\n"
            f".dc {src.ref_id} {v_start:g} {v_stop:g} {v_step:g}\n"
            f".control\nrun\nwrdata {out_dat} {' '.join(vec_exprs)}\nquit\n.endc\n.END\n"
        )
        _run_ngspice_deck(deck)
        xs, traces = _parse_ngspice_wrdata(out_dat, [f"V({n})" for n in target_nodes])

    return {
        "analysis": "dc_sweep",
        "engine": "ngspice",
        "source": src.ref_id,
        "x_label": f"{src.ref_id} (V)",
        "x_values": xs,
        "traces": traces,
        "warnings": sp["warnings"],
    }


def simulate_ac(
    session: CircuitSession,
    *,
    start_hz: float | str = 10.0,
    stop_hz: float | str = 1e6,
    points_per_decade: int = 20,
    output_node: str | None = None,
    input_node: str | None = None,
    engine: EngineChoice = "auto",
    models_catalog: ModelsCatalog | None = None,
) -> dict[str, Any]:
    """Run AC small-signal / Bode frequency response analysis."""
    chosen = _select_engine(session, engine, require_ngspice=False)
    f_start = parse_eng_value(start_hz)
    f_stop = parse_eng_value(stop_hz)
    if f_start <= 0 or f_stop <= f_start:
        raise SimulationError(f"Invalid AC frequency range: {f_start} .. {f_stop} Hz")

    nets = session.compute_nets()
    wired_pins = {(w.from_ref, w.from_pin) for w in session.wires} | {(w.to_ref, w.to_pin) for w in session.wires}
    non_zero = sorted(
        {nets[p] for p in wired_pins if p in nets and nets[p] != "0"},
        key=lambda s: (int(s) if s.isdigit() else 999, s),
    )

    # Auto-detect output/input nodes from a placed Bode Plotter first (OUT+=pin 2, IN+=pin 0)
    bode_in: str | None = None
    bode_out: str | None = None
    for el in session.elements:
        if el.type_id == "bode_plotter":
            bi = nets.get((el.ref_id, 0)) if (el.ref_id, 0) in wired_pins else None
            bo = nets.get((el.ref_id, 2)) if (el.ref_id, 2) in wired_pins else None
            if bi and bi != "0":
                bode_in = bi
            if bo and bo != "0":
                bode_out = bo
            if bode_in or bode_out:
                break

    out_n = output_node or bode_out or (non_zero[-1] if non_zero else "1")

    # Auto-detect input node from Bode Plotter IN+, AC voltage source (+=0), or Function Generator (+=2, -=0)
    in_n = input_node or bode_in
    if in_n is None:
        for el in session.elements:
            if el.type_id == "ac_voltage":
                cand = nets.get((el.ref_id, 0))
                if cand and cand != "0":
                    in_n = cand
                    break
            elif el.type_id == "function_generator":
                cand = nets.get((el.ref_id, 2)) or nets.get((el.ref_id, 0))
                if cand and cand != "0":
                    in_n = cand
                    break

    if chosen == "mna":
        decades = math.log10(f_stop / f_start)
        total_pts = max(2, int(round(decades * points_per_decade)) + 1)
        freqs = [
            f_start * (10.0 ** (decades * i / (total_pts - 1)))
            for i in range(total_pts)
        ]
        mags: list[float] = []
        mag_db: list[float] = []
        phase_deg: list[float] = []
        warnings: list[str] = []

        for idx, f in enumerate(freqs):
            nv_c, _bc, w = _mna_solve(session, mode="ac", freq_hz=f)
            if idx == 0:
                warnings = w
            v_out = nv_c.get(out_n, complex(0.0, 0.0))
            if in_n and in_n in nv_c and abs(nv_c[in_n]) > 1e-18:
                h = v_out / nv_c[in_n]
            else:
                h = v_out
            m = abs(h)
            mags.append(m)
            mag_db.append(20.0 * math.log10(max(m, 1e-15)))
            phase_deg.append(math.degrees(cmath.phase(h)))

        cutoff_hz = _estimate_3db_cutoffs(freqs, mag_db)
        return {
            "analysis": "ac",
            "engine": "builtin_mna",
            "output_node": out_n,
            "input_node": in_n,
            "frequencies_hz": freqs,
            "magnitude": mags,
            "magnitude_db": mag_db,
            "phase_deg": phase_deg,
            "peak_db": max(mag_db),
            "cutoff_3db_hz": cutoff_hz,
            "warnings": warnings,
        }

    # ngspice path
    sp = export_spice(session, models_catalog=models_catalog)
    base_deck = _strip_spice_end(sp["netlist"])
    expr = f"v({out_n})/v({in_n})" if in_n else f"v({out_n})"
    with tempfile.TemporaryDirectory(prefix="ewb_ac_") as tmpdir:
        out_dat = pathlib.Path(tmpdir) / "ac.dat"
        deck = (
            f"{base_deck}\n"
            f".ac dec {points_per_decade} {f_start:g} {f_stop:g}\n"
            f".control\nrun\n"
            f"let h_mag = mag({expr})\n"
            f"let h_db = db({expr})\n"
            f"let h_ph = ph({expr}) * 180 / pi\n"
            f"wrdata {out_dat} h_mag h_db h_ph\nquit\n.endc\n.END\n"
        )
        _run_ngspice_deck(deck)
        freqs, cols = _parse_ngspice_wrdata(out_dat, ["mag", "db", "ph"])

    cutoff_hz = _estimate_3db_cutoffs(freqs, cols["db"])
    return {
        "analysis": "ac",
        "engine": "ngspice",
        "output_node": out_n,
        "input_node": in_n,
        "frequencies_hz": freqs,
        "magnitude": cols["mag"],
        "magnitude_db": cols["db"],
        "phase_deg": cols["ph"],
        "peak_db": max(cols["db"]) if cols["db"] else 0.0,
        "cutoff_3db_hz": cutoff_hz,
        "warnings": sp["warnings"],
    }


def _estimate_3db_cutoffs(freqs: list[float], mag_db: list[float]) -> list[float]:
    """Find -3 dB crossings relative to passband peak via log-linear interpolation."""
    if len(freqs) < 2:
        return []
    target = max(mag_db) - 3.0
    crossings: list[float] = []
    for i in range(len(freqs) - 1):
        y0, y1 = mag_db[i] - target, mag_db[i + 1] - target
        if (y0 <= 0 <= y1) or (y0 >= 0 >= y1):
            if y1 == y0:
                continue
            t = -y0 / (y1 - y0)
            f_cross = 10.0 ** (
                math.log10(freqs[i]) + t * (math.log10(freqs[i + 1]) - math.log10(freqs[i]))
            )
            crossings.append(round(f_cross, 4))
    return crossings


def simulate_transient(
    session: CircuitSession,
    stop_time: float | str,
    step_time: float | str | None = None,
    *,
    nodes: list[str] | None = None,
    models_catalog: ModelsCatalog | None = None,
) -> dict[str, Any]:
    """Run time-domain transient simulation via ngspice and compute trace statistics."""
    _select_engine(session, "ngspice", require_ngspice=True)
    t_stop = parse_eng_value(stop_time)
    t_step = parse_eng_value(step_time) if step_time is not None else t_stop / 400.0
    if t_stop <= 0 or t_step <= 0:
        raise SimulationError("stop_time and step_time must be positive.")

    nets = session.compute_nets()
    wired_pins = {(w.from_ref, w.from_pin) for w in session.wires} | {(w.to_ref, w.to_pin) for w in session.wires}
    scope_channels: dict[str, str] = {}
    for el in session.elements:
        if el.type_id == "oscilloscope":
            na = nets.get((el.ref_id, 0)) if (el.ref_id, 0) in wired_pins else None
            nb = nets.get((el.ref_id, 1)) if (el.ref_id, 1) in wired_pins else None
            if na and na != "0":
                scope_channels["A"] = na
            if nb and nb != "0":
                scope_channels["B"] = nb
            if scope_channels:
                break

    if nodes:
        target_nodes = nodes
    elif scope_channels:
        target_nodes = list(dict.fromkeys(scope_channels.values()))
    else:
        target_nodes = sorted({nets[p] for p in wired_pins if p in nets and nets[p] != "0"})
    vec_exprs = [f"v({n})" for n in target_nodes]

    sp = export_spice(session, models_catalog=models_catalog)
    base_deck = _strip_spice_end(sp["netlist"])

    with tempfile.TemporaryDirectory(prefix="ewb_tran_") as tmpdir:
        out_dat = pathlib.Path(tmpdir) / "tran.dat"
        deck = (
            f"{base_deck}\n"
            f".tran {t_step:g} {t_stop:g}\n"
            f".control\nrun\nwrdata {out_dat} {' '.join(vec_exprs)}\nquit\n.endc\n.END\n"
        )
        _run_ngspice_deck(deck)
        times, traces = _parse_ngspice_wrdata(out_dat, [f"V({n})" for n in target_nodes])

    stats: dict[str, dict[str, float]] = {}
    for name, ys in traces.items():
        if not ys:
            continue
        vmin, vmax = min(ys), max(ys)
        mean = sum(ys) / len(ys)
        rms = math.sqrt(sum(y * y for y in ys) / len(ys))
        stats[name] = {
            "min": round(vmin, 6),
            "max": round(vmax, 6),
            "vpp": round(vmax - vmin, 6),
            "mean": round(mean, 6),
            "rms": round(rms, 6),
        }

    res_out: dict[str, Any] = {
        "analysis": "transient",
        "engine": "ngspice",
        "x_label": "Time (s)",
        "x_values": times,
        "traces": traces,
        "stats": stats,
        "warnings": sp["warnings"],
    }
    if scope_channels:
        res_out["oscilloscope_channels"] = scope_channels
    return res_out
