"""Exact EWB 5.12 Cartesian pin geometry and obstacle-avoiding orthogonal wire router.

Coordinate conventions verified directly against WEWB32.EXE, 2M-OSCIL.EWB, and 1HP-FILT.EWB:
  - Canvas coordinates are Cartesian: +X is RIGHT, +Y is UP.
  - Element `Position` / `Pos` is the element's bottom-left anchor in EWB canvas pixels.
  - Wire segment direction codes:
        1 = RIGHT (+X)
        2 = UP    (+Y)
        4 = LEFT  (-X)
        8 = DOWN  (-Y)
"""

from __future__ import annotations

import heapq
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ewb_mcp.session import ElementInstance

DIR_RIGHT = 1  # +X
DIR_UP = 2     # +Y
DIR_LEFT = 4   # -X
DIR_DOWN = 8   # -Y

RouteStyle = Literal["auto", "hv", "vh", "left", "right", "top", "bottom"]

# Exact EWB 5.12 (dx, dy, exit_dir) per (type_id, rotation, pin_idx),
# mathematically derived from 2M-OSCIL.EWB, 1HP-FILT.EWB, and toe1.ewb.
# Format: type_id -> { rotation: { pin_idx: (dx, dy, exit_dir) } }
_EXACT_PINS: dict[str, dict[int, dict[int, tuple[int, int, int]]]] = {
    "connector": {
        0: {
            0: (0, 5, DIR_LEFT),
            1: (5, 10, DIR_UP),
            2: (10, 5, DIR_RIGHT),
            3: (5, 0, DIR_DOWN),
        },
    },
    "resistor": {
        0: {0: (0, 5, DIR_LEFT), 1: (60, 5, DIR_RIGHT)},
        2: {0: (60, 5, DIR_RIGHT), 1: (0, 5, DIR_LEFT)},
        # Vertical with pin 0 on BOTTOM, pin 1 on TOP
        1: {0: (10, -5, DIR_DOWN), 1: (10, 55, DIR_UP)},
        # Vertical with pin 0 on TOP, pin 1 on BOTTOM (verified in 2M-OSCIL.EWB R1 rot=7)
        7: {0: (10, 55, DIR_UP), 1: (10, -5, DIR_DOWN)},
        3: {0: (10, 55, DIR_UP), 1: (10, -5, DIR_DOWN)},
    },
    "capacitor": {
        0: {0: (0, 15, DIR_LEFT), 1: (30, 15, DIR_RIGHT)},
        2: {0: (30, 15, DIR_RIGHT), 1: (0, 15, DIR_LEFT)},
        # Verified in 2M-OSCIL.EWB: C0 (rot=1) has p0 bottom (20,-5), p1 top (20,25)
        1: {0: (20, -5, DIR_DOWN), 1: (20, 25, DIR_UP)},
        # Verified in 2M-OSCIL.EWB: C1 (rot=7) has p0 top (20,25), p1 bottom (20,-5)
        7: {0: (20, 25, DIR_UP), 1: (20, -5, DIR_DOWN)},
        3: {0: (20, 25, DIR_UP), 1: (20, -5, DIR_DOWN)},
    },
    "inductor": {
        # Verified in 2M-OSCIL.EWB: L0 (rot=0) has p0=(0,-5), p1=(60,-5)
        0: {0: (0, -5, DIR_LEFT), 1: (60, -5, DIR_RIGHT)},
        2: {0: (60, -5, DIR_RIGHT), 1: (0, -5, DIR_LEFT)},
        1: {0: (10, -5, DIR_DOWN), 1: (10, 55, DIR_UP)},
        7: {0: (10, 55, DIR_UP), 1: (10, -5, DIR_DOWN)},
        3: {0: (10, 55, DIR_UP), 1: (10, -5, DIR_DOWN)},
    },
    "dc_voltage": {
        # Verified in 2M-OSCIL.EWB: V0 (rot=0) has p0+=(20,45), p1-=(20,-5)
        0: {0: (20, 45, DIR_UP), 1: (20, -5, DIR_DOWN)},
        2: {0: (20, -5, DIR_DOWN), 1: (20, 45, DIR_UP)},
        1: {0: (0, 20, DIR_LEFT), 1: (50, 20, DIR_RIGHT)},
        7: {0: (50, 20, DIR_RIGHT), 1: (0, 20, DIR_LEFT)},
    },
    "ac_voltage": {
        0: {0: (20, 45, DIR_UP), 1: (20, -5, DIR_DOWN)},
        2: {0: (20, -5, DIR_DOWN), 1: (20, 45, DIR_UP)},
    },
    "dc_current": {
        0: {0: (20, 45, DIR_UP), 1: (20, -5, DIR_DOWN)},
    },
    "ac_current": {
        0: {0: (20, 45, DIR_UP), 1: (20, -5, DIR_DOWN)},
    },
    "ground": {
        # Verified in 2M-OSCIL.EWB: GND2 (rot=0) has p0=(20,35)
        0: {0: (20, 35, DIR_UP)},
    },
    "bjt_npn": {
        # Verified in 2M-OSCIL.EWB: Q0 (rot=0) has p0(B)=(0,25), p1(C)=(30,55), p2(E)=(30,-5)
        0: {
            0: (0, 25, DIR_LEFT),
            1: (30, 55, DIR_UP),
            2: (30, -5, DIR_DOWN),
        },
    },
    "bjt_pnp": {
        0: {
            0: (0, 25, DIR_LEFT),
            1: (30, -5, DIR_DOWN),
            2: (30, 55, DIR_UP),
        },
    },
    "diode": {
        0: {0: (0, 15, DIR_LEFT), 1: (50, 15, DIR_RIGHT)},
        7: {0: (15, 50, DIR_UP), 1: (15, 0, DIR_DOWN)},
    },
    "zener": {
        0: {0: (0, 15, DIR_LEFT), 1: (50, 15, DIR_RIGHT)},
        7: {0: (15, 50, DIR_UP), 1: (15, 0, DIR_DOWN)},
    },
    "led": {
        0: {0: (0, 15, DIR_LEFT), 1: (50, 15, DIR_RIGHT)},
        7: {0: (15, 50, DIR_UP), 1: (15, 0, DIR_DOWN)},
    },
    "opamp": {
        0: {
            0: (0, 10, DIR_LEFT),
            1: (0, 30, DIR_LEFT),
            2: (60, 20, DIR_RIGHT),
        },
    },
    "jfet_n": {
        0: {0: (30, 55, DIR_UP), 1: (0, 25, DIR_LEFT), 2: (30, -5, DIR_DOWN)},
    },
    "jfet_p": {
        0: {0: (30, -5, DIR_DOWN), 1: (0, 25, DIR_LEFT), 2: (30, 55, DIR_UP)},
    },
    "mosfet_n": {
        0: {0: (30, 55, DIR_UP), 1: (0, 25, DIR_LEFT), 2: (30, -5, DIR_DOWN)},
    },
    "mosfet_p": {
        0: {0: (30, -5, DIR_DOWN), 1: (0, 25, DIR_LEFT), 2: (30, 55, DIR_UP)},
    },
    "potentiometer": {
        # Verified directly from EWB512 samples (ANALOG:pot, rot=0)
        0: {0: (0, 5, DIR_LEFT), 1: (60, 5, DIR_RIGHT), 2: (40, 25, DIR_UP)},
    },
    "transformer": {
        # Verified directly from EWB512 samples (PartNum 14, rot=0)
        0: {0: (0, 35, DIR_LEFT), 1: (0, -5, DIR_LEFT), 2: (40, 35, DIR_RIGHT), 3: (40, -5, DIR_RIGHT)},
    },
    "switch": {
        # Verified directly from EWB512 samples (PartNum 38, rot=0)
        0: {0: (0, 15, DIR_LEFT), 1: (50, 5, DIR_RIGHT), 2: (50, 25, DIR_RIGHT)},
    },
    "voltmeter": {
        # Verified directly from EWB512 samples (PartNum 13, rot=0)
        0: {0: (60, -5, DIR_DOWN), 1: (60, 55, DIR_UP)},
    },
    "ammeter": {
        # Verified directly from EWB512 samples (PartNum 12, rot=0)
        0: {0: (140, 15, DIR_RIGHT), 1: (0, 15, DIR_LEFT)},
    },
    "and2": {
        0: {0: (0, 25, DIR_LEFT), 1: (0, 5, DIR_LEFT), 2: (60, 15, DIR_RIGHT)},
    },
    "nand2": {
        0: {0: (0, 25, DIR_LEFT), 1: (0, 5, DIR_LEFT), 2: (60, 15, DIR_RIGHT)},
    },
    "or2": {
        0: {0: (0, 25, DIR_LEFT), 1: (0, 5, DIR_LEFT), 2: (60, 15, DIR_RIGHT)},
    },
    "nor2": {
        0: {0: (0, 25, DIR_LEFT), 1: (0, 5, DIR_LEFT), 2: (60, 15, DIR_RIGHT)},
    },
    "xor2": {
        0: {0: (0, 25, DIR_LEFT), 1: (0, 5, DIR_LEFT), 2: (60, 15, DIR_RIGHT)},
    },
    "xnor2": {
        0: {0: (0, 25, DIR_LEFT), 1: (0, 5, DIR_LEFT), 2: (60, 15, DIR_RIGHT)},
    },
    "not": {
        0: {0: (0, 15, DIR_LEFT), 1: (40, 15, DIR_RIGHT)},
    },
    "timer_555": {
        # Verified directly from EWB512 samples (ANALOG:555, rot=0)
        0: {
            0: (0, 45, DIR_LEFT),
            1: (0, 35, DIR_LEFT),
            2: (0, 25, DIR_LEFT),
            3: (0, 15, DIR_LEFT),
            4: (90, 15, DIR_RIGHT),
            5: (90, 25, DIR_RIGHT),
            6: (90, 35, DIR_RIGHT),
            7: (90, 45, DIR_RIGHT),
        },
    },
    "function_generator": {
        # Verified visually at 100% zoom in EWB 5.12: p0(-)=(10,-4), p1(COM)=(28,-4), p2(+)=(46,-4)
        0: {
            0: (10, -4, DIR_DOWN),
            1: (28, -4, DIR_DOWN),
            2: (46, -4, DIR_DOWN),
        },
    },
    "multimeter": {
        0: {
            0: (10, -4, DIR_DOWN),
            1: (28, -4, DIR_DOWN),
        },
    },
    "oscilloscope": {
        # Verified in 1HP-FILT.EWB & 2M-OSCIL.EWB
        0: {
            0: (28, -4, DIR_DOWN),
            1: (34, -4, DIR_DOWN),
            2: (40, -4, DIR_DOWN),
            3: (40, 9, DIR_RIGHT),
        },
    },
    "bode_plotter": {
        # Verified in 1HP-FILT.EWB: IN+=(28,-4), IN-=(34,-4), OUT+=(46,-4), OUT-=(52,-4)
        0: {
            0: (28, -4, DIR_DOWN),
            1: (34, -4, DIR_DOWN),
            2: (46, -4, DIR_DOWN),
            3: (52, -4, DIR_DOWN),
        },
    },
}

# Approximate component body boxes (x0, y0, x1, y1) relative to element anchor (x, y)
# used as soft obstacles for A* wire routing.
_BODY_BOXES: dict[str, dict[int, tuple[int, int, int, int]]] = {
    "resistor": {0: (8, -4, 52, 14), 1: (2, 4, 18, 46), 7: (2, 4, 18, 46), 3: (2, 4, 18, 46)},
    "capacitor": {0: (6, 2, 24, 28), 1: (6, 2, 34, 18), 7: (6, 2, 34, 18), 3: (6, 2, 34, 18)},
    "inductor": {0: (8, -14, 52, 6), 1: (0, 4, 20, 46), 7: (0, 4, 20, 46)},
    "dc_voltage": {0: (4, 4, 36, 36)},
    "ac_voltage": {0: (4, 4, 36, 36)},
    "bjt_npn": {0: (4, 4, 42, 46)},
    "bjt_pnp": {0: (4, 4, 42, 46)},
    "jfet_n": {0: (4, 4, 42, 46)},
    "jfet_p": {0: (4, 4, 42, 46)},
    "mosfet_n": {0: (4, 4, 42, 46)},
    "mosfet_p": {0: (4, 4, 42, 46)},
    "potentiometer": {0: (8, -4, 52, 22)},
    "transformer": {0: (4, 0, 36, 36)},
    "switch": {0: (6, 2, 44, 28)},
    "voltmeter": {0: (10, 4, 110, 46)},
    "ammeter": {0: (10, 4, 130, 36)},
    "and2": {0: (6, 0, 54, 30)},
    "nand2": {0: (6, 0, 54, 30)},
    "or2": {0: (6, 0, 54, 30)},
    "nor2": {0: (6, 0, 54, 30)},
    "xor2": {0: (6, 0, 54, 30)},
    "xnor2": {0: (6, 0, 54, 30)},
    "not": {0: (6, 4, 34, 26)},
    "timer_555": {0: (6, 8, 84, 52)},
    "ground": {0: (6, 0, 34, 26)},
    "function_generator": {0: (-2, 0, 38, 28)},
    "bode_plotter": {0: (-2, 0, 62, 28)},
    "oscilloscope": {0: (-2, 0, 46, 28)},
    "multimeter": {0: (-2, 0, 40, 28)},
}


def ewb_pin_geometry(el: ElementInstance, pin_idx: int) -> tuple[int, int, int]:
    """Return exact EWB Cartesian pin `(x, y, exit_dir)` for an element pin."""
    rot_map = _EXACT_PINS.get(el.type_id)
    if rot_map:
        pins = rot_map.get(el.rotation) or rot_map.get(el.rotation & 3) or rot_map.get(0)
        if pins and pin_idx in pins:
            dx, dy, edir = pins[pin_idx]
            return el.x + dx, el.y + dy, edir

    # Fallback to catalog PinSpec (converting screen dy down -> Cartesian +Y up)
    ps = el.resolve_pin(pin_idx)
    dx, dy_cart = ps.dx, -ps.dy
    rot = el.rotation & 3
    if rot == 1:
        dx, dy_cart = -dy_cart, dx
    elif rot == 2:
        dx, dy_cart = -dx, -dy_cart
    elif rot == 3:
        dx, dy_cart = dy_cart, -dx
    if abs(dx) >= abs(dy_cart):
        edir = DIR_RIGHT if dx >= 0 else DIR_LEFT
    else:
        edir = DIR_UP if dy_cart >= 0 else DIR_DOWN
    return el.x + dx, el.y + dy_cart, edir


def ewb_element_bbox(el: ElementInstance) -> tuple[int, int, int, int]:
    """Return `(x_min, y_min, x_max, y_max)` body bounding box in EWB Cartesian coords."""
    bmap = _BODY_BOXES.get(el.type_id)
    if bmap:
        box = bmap.get(el.rotation) or bmap.get(0)
        if box:
            return el.x + box[0], el.y + box[1], el.x + box[2], el.y + box[3]
    if el.type_id == "connector":
        return el.x + 2, el.y + 2, el.x + 8, el.y + 8
    return el.x + 4, el.y + 4, el.x + 36, el.y + 36


def _points_to_segs(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Convert an orthogonal Cartesian polyline into merged EWB `(dir, length)` segments."""
    raw: list[tuple[int, int]] = []
    for i in range(len(points) - 1):
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        dx = x2 - x1
        dy = y2 - y1
        if dx != 0:
            raw.append((DIR_RIGHT if dx > 0 else DIR_LEFT, abs(dx)))
        if dy != 0:
            raw.append((DIR_UP if dy > 0 else DIR_DOWN, abs(dy)))

    # Merge consecutive collinear segments and drop zero-length ones
    merged: list[tuple[int, int]] = []
    for d, length in raw:
        if length <= 0:
            continue
        if merged and merged[-1][0] == d:
            merged[-1] = (d, merged[-1][1] + length)
        else:
            merged.append((d, length))
    return merged or [(DIR_RIGHT, 1)]


def _segment_hits_box(
    p1: tuple[int, int],
    p2: tuple[int, int],
    box: tuple[int, int, int, int],
) -> bool:
    x1, y1 = p1
    x2, y2 = p2
    bx0, by0, bx1, by1 = box
    if x1 == x2:
        if bx0 < x1 < bx1:
            lo, hi = (y1, y2) if y1 < y2 else (y2, y1)
            return hi > by0 and lo < by1
        return False
    if y1 == y2:
        if by0 < y1 < by1:
            lo, hi = (x1, x2) if x1 < x2 else (x2, x1)
            return hi > bx0 and lo < bx1
        return False
    return False


def _path_hits_any(points: list[tuple[int, int]], obstacles: list[tuple[int, int, int, int]]) -> int:
    hits = 0
    for i in range(len(points) - 1):
        for box in obstacles:
            if _segment_hits_box(points[i], points[i + 1], box):
                hits += 1
    return hits


def _step_from(pt: tuple[int, int], direction: int, dist: int) -> tuple[int, int]:
    x, y = pt
    if direction == DIR_RIGHT:
        return x + dist, y
    if direction == DIR_LEFT:
        return x - dist, y
    if direction == DIR_UP:
        return x, y + dist
    return x, y - dist


def _orthogonal_join(
    p1: tuple[int, int],
    p2: tuple[int, int],
    prefer_horizontal_first: bool,
) -> list[tuple[int, int]]:
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 or y1 == y2:
        return [p1, p2]
    mid = (x2, y1) if prefer_horizontal_first else (x1, y2)
    return [p1, mid, p2]


def _astar_orthogonal(
    start: tuple[int, int],
    goal: tuple[int, int],
    d1: int,
    d2: int,
    obstacles: list[tuple[int, int, int, int]],
    grid: int = 10,
) -> list[tuple[int, int]] | None:
    """Grid-based orthogonal A* router with bend penalty and obstacle avoidance."""
    # Snap interior search to 10px grid around start/goal and obstacles
    sx = round(start[0] / grid) * grid
    sy = round(start[1] / grid) * grid
    gx = round(goal[0] / grid) * grid
    gy = round(goal[1] / grid) * grid

    xs = [start[0], goal[0]] + [b[0] for b in obstacles] + [b[2] for b in obstacles]
    ys = [start[1], goal[1]] + [b[1] for b in obstacles] + [b[3] for b in obstacles]
    min_x = (min(xs) // grid - 4) * grid
    max_x = (max(xs) // grid + 4) * grid
    min_y = (min(ys) // grid - 4) * grid
    max_y = (max(ys) // grid + 4) * grid

    def blocked(x: int, y: int) -> bool:
        for bx0, by0, bx1, by1 in obstacles:
            if bx0 < x < bx1 and by0 < y < by1:
                return True
        return False

    # State: (x, y, last_dir)
    pq: list[tuple[int, int, int, int, int]] = []
    # (f_score, g_score, x, y, last_dir)
    heapq.heappush(pq, (abs(gx - sx) + abs(gy - sy), 0, sx, sy, d1))
    best_g: dict[tuple[int, int, int], int] = {(sx, sy, d1): 0}
    came_from: dict[tuple[int, int, int], tuple[int, int, int]] = {}

    expansions = 0
    max_expansions = 4000
    goal_state: tuple[int, int, int] | None = None

    while pq and expansions < max_expansions:
        _f, g, cx, cy, cdir = heapq.heappop(pq)
        expansions += 1
        if cx == gx and cy == gy:
            goal_state = (cx, cy, cdir)
            break
        if g > best_g.get((cx, cy, cdir), 10**9):
            continue

        for ndir, ddx, ddy in (
            (DIR_RIGHT, grid, 0),
            (DIR_LEFT, -grid, 0),
            (DIR_UP, 0, grid),
            (DIR_DOWN, 0, -grid),
        ):
            nx, ny = cx + ddx, cy + ddy
            if nx < min_x or nx > max_x or ny < min_y or ny > max_y:
                continue
            step_cost = grid + (18 if ndir != cdir else 0)
            if (nx != gx or ny != gy) and blocked(nx, ny):
                step_cost += 400  # strong soft penalty so we avoid bodies unless impossible
            ng = g + step_cost
            key = (nx, ny, ndir)
            if ng < best_g.get(key, 10**9):
                best_g[key] = ng
                came_from[key] = (cx, cy, cdir)
                h = abs(gx - nx) + abs(gy - ny)
                heapq.heappush(pq, (ng + h, ng, nx, ny, ndir))

    if goal_state is None:
        return None

    # Reconstruct polyline
    rev: list[tuple[int, int]] = []
    cur: tuple[int, int, int] | None = goal_state
    while cur is not None:
        rev.append((cur[0], cur[1]))
        cur = came_from.get(cur)
    rev.reverse()

    # Stitch exact off-grid start/goal smoothly
    full: list[tuple[int, int]] = [start]
    if rev:
        if start != rev[0]:
            full.extend(_orthogonal_join(start, rev[0], d1 in (DIR_LEFT, DIR_RIGHT))[1:])
        full.extend(rev[1:])
        if rev[-1] != goal:
            full.extend(_orthogonal_join(rev[-1], goal, d2 in (DIR_UP, DIR_DOWN))[1:])
    else:
        full.append(goal)
    return full


def route_wire(
    e1: ElementInstance,
    p1: int,
    e2: ElementInstance,
    p2: int,
    all_elements: list[ElementInstance],
    *,
    route: RouteStyle = "auto",
    waypoints: list[tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """Compute clean orthogonal EWB `(dir, length)` segments from `e1.p1` to `e2.p2`."""
    x1, y1, d1 = ewb_pin_geometry(e1, p1)
    x2, y2, d2 = ewb_pin_geometry(e2, p2)
    start = (x1, y1)
    goal = (x2, y2)

    if start == goal:
        return [(d1, 1)]

    # 1. Explicit waypoints: connect orthogonally point-to-point
    if waypoints:
        pts: list[tuple[int, int]] = [start]
        cur = start
        pref_h = d1 in (DIR_LEFT, DIR_RIGHT)
        for wp in waypoints:
            wpt = (int(wp[0]), int(wp[1]))
            seg = _orthogonal_join(cur, wpt, pref_h)
            pts.extend(seg[1:])
            if len(seg) >= 2:
                pref_h = seg[-1][0] == seg[-2][0]  # alternate axis naturally
            cur = wpt
        pts.extend(_orthogonal_join(cur, goal, d2 in (DIR_UP, DIR_DOWN))[1:])
        return _points_to_segs(pts)

    # Obstacles: all other non-connector elements
    obstacles = [
        ewb_element_bbox(el)
        for el in all_elements
        if el.ref_id not in (e1.ref_id, e2.ref_id) and el.type_id not in ("connector", "node_marker")
    ]

    # 2. Explicit directional styles
    if route == "hv":
        return _points_to_segs(_orthogonal_join(start, goal, True))
    if route == "vh":
        return _points_to_segs(_orthogonal_join(start, goal, False))

    if route in ("left", "right", "top", "bottom"):
        all_boxes = [ewb_element_bbox(el) for el in all_elements if el.type_id != "node_marker"]
        xs = [x1, x2] + [b[0] for b in all_boxes] + [b[2] for b in all_boxes]
        ys = [y1, y2] + [b[1] for b in all_boxes] + [b[3] for b in all_boxes]
        margin = 24
        if route == "left":
            rail_x = min(xs) - margin
            return _points_to_segs([start, (rail_x, y1), (rail_x, y2), goal])
        if route == "right":
            rail_x = max(xs) + margin
            return _points_to_segs([start, (rail_x, y1), (rail_x, y2), goal])
        if route == "top":
            rail_y = max(ys) + margin
            return _points_to_segs([start, (x1, rail_y), (x2, rail_y), goal])
        rail_y = min(ys) - margin
        return _points_to_segs([start, (x1, rail_y), (x2, rail_y), goal])

    # 3. Auto route: try direct straight line first
    if (x1 == x2 or y1 == y2) and _path_hits_any([start, goal], obstacles) == 0:
        # Ensure straight wire doesn't backtrack directly into own body
        dx, dy = x2 - x1, y2 - y1
        opp = {DIR_RIGHT: DIR_LEFT, DIR_LEFT: DIR_RIGHT, DIR_UP: DIR_DOWN, DIR_DOWN: DIR_UP}
        move_dir = (
            (DIR_RIGHT if dx > 0 else DIR_LEFT) if dx != 0 else (DIR_UP if dy > 0 else DIR_DOWN)
        )
        if move_dir != opp[d1] and move_dir != d2:
            return _points_to_segs([start, goal])

    # 4. Try clean 2-segment L-shapes & 3-segment Z-shapes aligned with pin exit directions
    candidates: list[list[tuple[int, int]]] = []
    if d1 in (DIR_LEFT, DIR_RIGHT):
        candidates.append(_orthogonal_join(start, goal, True))
        candidates.append(_orthogonal_join(start, goal, False))
    else:
        candidates.append(_orthogonal_join(start, goal, False))
        candidates.append(_orthogonal_join(start, goal, True))

    # Also try clean 3-segment Z-route stepping out from both pins
    stub = 14
    s_out = _step_from(start, d1, stub)
    g_out = _step_from(goal, d2, stub)
    candidates.append([start, s_out, *_orthogonal_join(s_out, g_out, d1 in (DIR_UP, DIR_DOWN))[1:], goal])
    candidates.append([start, s_out, *_orthogonal_join(s_out, g_out, d1 in (DIR_LEFT, DIR_RIGHT))[1:], goal])

    best_cand: list[tuple[int, int]] | None = None
    best_score = 10**9
    opp = {DIR_RIGHT: DIR_LEFT, DIR_LEFT: DIR_RIGHT, DIR_UP: DIR_DOWN, DIR_DOWN: DIR_UP}

    for cand in candidates:
        segs = _points_to_segs(cand)
        hits = _path_hits_any(cand, obstacles)
        backtrack_pen = 0
        if segs and segs[0][0] == opp[d1]:
            backtrack_pen += 500
        if segs and segs[-1][0] == d2:
            backtrack_pen += 500
        length = sum(l for _, l in segs)
        bends = max(0, len(segs) - 1)
        score = hits * 1000 + backtrack_pen + bends * 25 + length
        if score < best_score:
            best_score = score
            best_cand = cand

    if best_cand is not None and _path_hits_any(best_cand, obstacles) == 0 and best_score < 500:
        return _points_to_segs(best_cand)

    # 5. Obstacle-avoiding A* fallback
    routed = _astar_orthogonal(s_out, g_out, d1, d2, obstacles)
    if routed is not None:
        return _points_to_segs([start, *routed, goal])

    return _points_to_segs(best_cand or [start, goal])
