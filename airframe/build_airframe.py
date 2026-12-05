#!/usr/bin/env python3
"""
build_airframe.py -- print-ready CoconutQuadplane airframe (CadQuery).

    python build_airframe.py            # WSL venv: ~/venv-ardupilot (pip install cadquery)

Writes
  print/<part>.stl                  every printable part, one file each (mm)
  out/coconut_quadplane_build.step  full assembly incl. carbon tubes
  out/mass_properties.json          per-part mass, CG, inertia (two material configs)
  out/preview_*.png                 quick-look renders (iso / side / top)

Construction (see BUILD_NOTES.md):
  * wing: two detachable halves on one 12 mm carbon spar + 4 mm anti-rotation
    rod, printed in 4 segments per side + a PETG boom node at Y=+-300 that
    carries each VTOL boom straight into the spar
  * pod: 3 printed sections with sleeve joints + M3 screws, magnetic top hatch
    with a front tongue, contoured wing saddle with 2 M4 nylon wing bolts per
    side, battery tray (battery slides to set the CG)
  * tail: printed H-stab (centre keel over a 10 mm carbon tail boom + 2 tips
    on a 4 mm rod) and twin fins; pusher mount on the boom end
  * 4 motor pods (5 deg tangential yaw tilt) + 6 mm carbon landing legs
All dimensions come from params.py.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import cadquery as cq

import params as P

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
OUT_PRINT = HERE / "print"
OUT = HERE / "out"
V = cq.Vector


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------
def load_airfoil(name: str, step: int = 1) -> list[tuple[float, float]]:
    pts = []
    for line in (REPO / "aero" / "airfoils" / f"{name}.dat").read_text().splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            pts.append((float(parts[0]), float(parts[1])))
        except ValueError:
            continue
    out: list[tuple[float, float]] = []
    for p in pts[::step] + ([pts[-1]] if step > 1 else []):
        if not out or abs(p[0] - out[-1][0]) > 1e-6 or abs(p[1] - out[-1][1]) > 1e-6:
            out.append(p)
    # keep a closed TE (first == last point): section_pts opens it to P.TE_MIN
    return out


AF_WING = load_airfoil(P.AIRFOIL_WING)
AF_TAIL = load_airfoil(P.AIRFOIL_TAIL, step=3)


TE_BLEND_FROM = 0.5      # x/c where the TE opening starts (quadratic blend, 0 at 50% chord)


def section_pts(af, chord, x_le, y, z_ref, inc_deg, plane="XZ", pivot=0.25):
    """Airfoil points in 3D. plane XZ: horizontal surface at span station y.
    plane XY: vertical surface (fin) at height z = y-arg, thickness along Y
    around z_ref (used as the fin's Y position). Nose-up incidence."""
    c, s = math.cos(math.radians(inc_deg)), math.sin(math.radians(inc_deg))
    px = x_le + pivot * chord
    # open the trailing edge to at least P.TE_MIN mm (XFOIL-style TGAP, symmetric about
    # the camber line, quadratic blend from TE_BLEND_FROM so nothing moves ahead of 50%
    # chord): a 1-perimeter skin cannot print the last ~5 mm of a sharp TE
    i_le = min(range(len(af)), key=lambda i: af[i][0])
    add = max(0.0, P.TE_MIN / chord - (af[0][1] - af[-1][1]))
    u0 = TE_BLEND_FROM
    af = [(u, w + (0.5 if i <= i_le else -0.5) * add * (max(0.0, u - u0) / (1 - u0)) ** 2)
          for i, (u, w) in enumerate(af)]
    if abs(af[0][0] - af[-1][0]) < 1e-9 and abs(af[0][1] - af[-1][1]) < 1e-9:
        af = af[:-1]
    out = []
    for u, w in af:
        dx, dz = (x_le + u * chord) - px, w * chord
        xr, zr = px + dx * c + dz * s, dz * c - dx * s
        if plane == "XZ":
            out.append(V(xr, y, z_ref + zr))
        else:
            out.append(V(xr, z_ref + zr, y))
    return out


def poly_wire(pts):
    return cq.Wire.makePolygon(pts, close=True)


def loft(wires, ruled=True):
    return cq.Solid.makeLoft(wires, ruled)


def box(x0, x1, y0, y1, z0, z1):
    return cq.Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))


def cyl(r, p0, direction, length):
    return cq.Solid.makeCylinder(r, length, V(*p0), V(*direction))


def bounds_at(pts3d, x, axis_z=2):
    """Lower/upper Z of a closed section polygon at a given X (ray cast)."""
    zs = []
    n = len(pts3d)
    for i in range(n):
        a, b = pts3d[i], pts3d[(i + 1) % n]
        if (a.x - x) * (b.x - x) <= 0 and a.x != b.x:
            t = (x - a.x) / (b.x - a.x)
            zs.append([a.x, a.y, a.z][axis_z] + t * ([b.x, b.y, b.z][axis_z] - [a.x, a.y, a.z][axis_z]))
    return (min(zs), max(zs)) if len(zs) >= 2 else (None, None)


# --------------------------------------------------------------------------
# wing
# --------------------------------------------------------------------------
def w_chord(y):
    return P.C_ROOT + (P.C_TIP - P.C_ROOT) * abs(y) / (P.SPAN / 2)


def w_xle(y):
    return abs(y) * math.tan(math.radians(P.SWEEP_LE_DEG))


def w_pts(y):
    return section_pts(AF_WING, w_chord(y), w_xle(y), y, P.Z_WING, P.I_WING_DEG)


def w_wire(y):
    return poly_wire(w_pts(y))


def w_hinge_x(y):
    return w_xle(y) + (1 - P.ELEVON_CHORD_FRAC) * w_chord(y)


X_SPAR = P.X_LE_MAC + P.SPAR_X_FRAC * P.MAC
X_PIN = P.PIN_X_ROOT_FRAC * P.C_ROOT


def fit_rod_z(x, r, y_max):
    """Highest-clearance straight-rod Z at chordwise X over 0..y_max."""
    lo, hi = -1e9, 1e9
    for k in range(0, 11):
        y = y_max * k / 10
        zl, zu = bounds_at(w_pts(y), x)
        lo, hi = max(lo, zl + r), min(hi, zu - r)
    return (lo + hi) / 2, (hi - lo) / 2   # z, remaining margin (mm)


Z_SPAR, SPAR_MARGIN = fit_rod_z(X_SPAR, P.SPAR_OD / 2 + 0.8, P.SPAN / 2 - 5)
Z_PIN, PIN_MARGIN = fit_rod_z(X_PIN, P.PIN_OD / 2 + 0.8, P.PIN_HALF)


def y_cyl(r, x, z, y0, y1):
    return cyl(r, (x, min(y0, y1), z), (0, 1, 0), abs(y1 - y0))


def elevon_prism(y0, y1, offset):
    """Everything aft of (hinge + offset) between stations y0..y1."""
    def rect(y):
        h = w_hinge_x(y) + offset
        return poly_wire([V(h, y, -50), V(h + 400, y, -50), V(h + 400, y, 200), V(h, y, 200)])
    return loft([rect(y0), rect(y1)])


def wing_segment(y0, y1, side):
    ya, yb = side * y0, side * y1
    seg = loft([w_wire(ya), w_wire(yb)])
    seg = seg.cut(y_cyl(P.SPAR_OD / 2 + P.CLEAR, X_SPAR, Z_SPAR, ya - side, yb + side))
    if y0 < P.PIN_HALF:
        seg = seg.cut(y_cyl(P.PIN_OD / 2 + P.CLEAR, X_PIN, Z_PIN, ya - side, side * min(y1 + 1, P.PIN_HALF)))
    e0, e1 = max(y0, P.ELEVON_Y[0]), min(y1, P.ELEVON_Y[1])
    if e0 < e1:
        seg = seg.cut(elevon_prism(side * (e0 - 0.5), side * (e1 + 0.5), -0.5))
    if y0 == 0.0:      # wing bolts through the root segment
        for bx, by in P.WING_BOLTS:
            seg = seg.cut(cyl(2.15, (bx, side * by, -100), (0, 0, 1), 300))
    if y0 <= 330 < y1:  # elevon servo (MG90S) pocket, open at the bottom
        yc = side * 342
        x40 = w_xle(yc) + 0.40 * w_chord(yc)
        zl, zu = bounds_at(w_pts(yc), x40)
        seg = seg.cut(box(x40 - 6.5, x40 + 6.5, min(yc - side * 12, yc + side * 12),
                          max(yc - side * 12, yc + side * 12), zl - 5, zu - 1.2))
    return seg


def elevon_piece(y0, y1, side):
    ya, yb = side * (y0 + 0.5), side * (y1 - 0.5)
    piece = loft([w_wire(ya), w_wire(yb)]).intersect(elevon_prism(ya, yb, 0.5))
    # 2 mm joiner rod: ONE straight line per side, parallel to the swept hinge, 6 mm aft of it
    # (a Y-parallel bore at the piece's mid-span left the two bores 16 mm apart at the joint
    # and outside the hinge face at one end of each piece)
    ends = []
    for yy in P.ELEVON_Y:
        x = w_hinge_x(side * yy) + 6
        zl, zu = bounds_at(w_pts(side * yy), x)
        ends.append(V(x, side * yy, (zl + zu) / 2))
    d = (ends[1] - ends[0]).normalized()
    return piece.cut(cq.Solid.makeCylinder(1.1, (ends[1] - ends[0]).Length + 10, ends[0] - d * 5, d))


def boom_node(side):
    y0, y1 = side * P.NODE_Y[0], side * P.NODE_Y[1]
    rib = loft([w_wire(y0), w_wire(y1)])
    yb = side * P.BOOM_Y
    ring = cyl(P.BOOM_OD / 2 + 3.0, (X_SPAR - 30, yb, P.Z_BOOM), (1, 0, 0), 60)
    zl, _ = bounds_at(w_pts(yb), X_SPAR)
    web = box(X_SPAR - 25, X_SPAR + 25, min(y0, y1), max(y0, y1), P.Z_BOOM, zl + 4)
    node = rib.fuse(ring).fuse(web)
    node = node.cut(y_cyl(P.SPAR_OD / 2 + P.CLEAR, X_SPAR, Z_SPAR, y0 - side, y1 + side))
    node = node.cut(y_cyl(P.PIN_OD / 2 + P.CLEAR, X_PIN, Z_PIN, y0 - side, y1 + side))
    node = node.cut(cyl(P.BOOM_OD / 2 + P.CLEAR, (X_SPAR - 40, yb, P.Z_BOOM), (1, 0, 0), 80))
    return node


def boom_pylon(side):
    """Rear brace between the boom and the wing underside (glued)."""
    yb, xp = side * P.BOOM_Y, 200.0
    zl, _ = bounds_at(w_pts(yb), xp)
    pylon = box(xp - 10, xp + 10, yb - 8, yb + 8, P.Z_BOOM, zl + 0.5)
    pylon = pylon.fuse(cyl(P.BOOM_OD / 2 + 2.5, (xp - 12, yb, P.Z_BOOM), (1, 0, 0), 24))
    pylon = pylon.cut(loft([w_wire(yb - 20), w_wire(yb + 20)]))   # contour to the skin
    return pylon.cut(cyl(P.BOOM_OD / 2 + P.CLEAR, (xp - 20, yb, P.Z_BOOM), (1, 0, 0), 40))


# --------------------------------------------------------------------------
# fuselage pod
# --------------------------------------------------------------------------
POD_STATIONS = P.POD_STATIONS


def pod(off, x0=None, x1=None):
    """Pod loft offset inward by `off`, optionally clipped to x0..x1 by
    interpolating end stations (so each print section is its own clean loft)."""
    # Dense ruled loft through a smooth, overshoot-free outline: a spline loft
    # through a few clipped stations bulged differently inside and out and
    # turned the 0.8 mm wall into centimetres in places.
    # Every loft uses the same global station grid (+ the clip ends), so inner
    # and outer surfaces are faceted identically, and `off` is a true offset
    # normal to the skin (not radial): on the tapered nose/tail a radial 0.8 mm
    # was only 0.3-0.7 mm thick.
    a = POD_STATIONS[0][0] if x0 is None else max(x0, POD_STATIONS[0][0])
    b = POD_STATIONS[-1][0] if x1 is None else min(x1, POD_STATIONS[-1][0])
    wires = []
    for x in pod_grid(a, b):
        wires.append(cq.Wire.makeEllipse(_meridian_offset(x, off, 0), _meridian_offset(x, off, 1),
                                         V(x, 0, P.POD_ZC), V(1, 0, 0), V(0, 1, 0)))
    return cq.Solid.makeLoft(wires, True)


POD_STEP, POD_STEP_NOSE, POD_NOSE_FINE_END = 4.0, 0.5, -170.0


def pod_grid(a, b):
    g = {round(k * POD_STEP, 6) for k in range(math.ceil(a / POD_STEP), math.floor(b / POD_STEP) + 1)}
    x = POD_STATIONS[0][0]
    while x < POD_NOSE_FINE_END:          # blunt nose: steep, strongly curved profile
        g.add(round(x, 6))
        x += POD_STEP_NOSE
    return [a] + sorted(v for v in g if a + 0.3 < v < b - 0.3) + [b]


def _meridian_offset(x, off, j, h=0.05):
    """Semi-axis j (0 = half-width, 1 = half-height) at station x of the surface
    `off` mm inside the skin, measured normal to the skin (true offset of the
    side/top meridian profile; lower envelope where the offset folds over)."""
    r0 = pod_wh(x)[j] / 2
    if off == 0:
        return r0
    best, prev = None, None
    n = int((off + 0.5) / h)
    for i in range(-n, n + 1):
        xs = x + i * h
        r = pod_wh(xs)[j] / 2
        d = (pod_wh(xs + 0.01)[j] - pod_wh(xs - 0.01)[j]) / 0.04
        q = math.hypot(1.0, d)
        p = (xs + off * d / q, r - off / q)
        if prev is not None and (prev[0] - x) * (p[0] - x) <= 0 and prev[0] != p[0]:
            ri = prev[1] + (x - prev[0]) / (p[0] - prev[0]) * (p[1] - prev[1])
            best = ri if best is None else min(best, ri)
        prev = p
    return best if best is not None else r0 - off


def pod_wh(x):
    """Pod width/height at X: smoothstep between stations (C1, no overshoot)."""
    st = POD_STATIONS
    if x <= st[0][0]:
        return st[0][1:]
    for (x0, w0, h0), (x1, w1, h1) in zip(st, st[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / (x1 - x0)
            t = t * t * (3 - 2 * t)
            return w0 + t * (w1 - w0), h0 + t * (h1 - h0)
    return st[-1][1:]


def _prism_y(pts_xz, y0, y1):
    """Extrude a closed XZ polygon from y0 to y1 (planar faces: robust booleans)."""
    wire = cq.Wire.makePolygon([V(x, y0, z) for x, z in pts_xz], close=True)
    return cq.Solid.extrudeLinear(cq.Face.makeFromWires(wire), V(0, y1 - y0, 0))


def wing_root_solid():
    """The wing root over the pod as a prism of the root section (the real
    loft changes < 3 mm over these 164 mm; the prism is the larger of the two,
    so the saddle opening is conservative)."""
    return _prism_y([(p.x, p.z) for p in w_pts(0)], -82, 82)


def saddle_layer(t=2.5, half=60.0):
    """t-mm layer that follows the wing root's lower surface."""
    pts = [(p.x, p.z) for p in w_pts(0)]
    i_le = min(range(len(pts)), key=lambda i: pts[i][0])
    lower = pts[i_le:] + [pts[0]]                 # LE -> TE along the lower surface
    poly = lower + [(x, z - t) for x, z in reversed(lower)]
    return _prism_y(poly, -half, half)


def build_pod():
    """Each print section is lofted on its own and only then given its
    features: cutting one big fused pod into sections failed silently in
    OpenCASCADE (empty or untouched results)."""
    outer = pod(0)
    wroot = wing_root_solid()
    hx0, hx1 = P.HATCH_X
    nsec = len(P.POD_SECTIONS)

    add, cut = [], []
    # contoured saddle: a 2.5 mm layer under the wing root, inside the pod
    add.append(saddle_layer().intersect(outer))
    # wing-bolt bosses from the pod floor up to the wing (M4 heat-set insert, 5.6 mm)
    for bx, by in P.WING_BOLTS:
        w, h = pod_wh(bx)
        z0 = P.POD_ZC - h / 2
        # inner floor height under the bolt (the floor is curved: at |Y| = 22 it is higher than on the axis)
        zf = P.POD_ZC - (h / 2 - P.WALL) * math.sqrt(max(0.0, 1 - (by / (w / 2 - P.WALL)) ** 2))
        for s in (1, -1):
            # stops inside the wing, so after the saddle cut it ends exactly on the skin
            boss = cyl(5.5, (bx, s * by, z0), (0, 0, 1), P.Z_WING - z0).cut(wroot)
            # below the axis keep only what is inside the skin (it used to hang 5 mm out of the belly)
            boss = boss.cut(box(bx - 6, bx + 6, s * by - 6, s * by + 6, -200, P.POD_ZC).cut(pod(P.WALL * 0.5)))
            add.append(boss)
            cut.append(cyl(2.8, (bx, s * by, zf + 3), (0, 0, 1), 200))
    cut.append(wroot)                                   # open the saddle; the wing closes it
    # tail-boom socket
    add.append(cyl(P.TAILBOOM_OD / 2 + 3, (P.TAILBOOM_X[0], 0, P.Z_TAIL), (1, 0, 0),
                   P.POD_X[1] - P.TAILBOOM_X[0]).intersect(outer))
    cut.append(cyl(P.TAILBOOM_OD / 2 + P.CLEAR, (P.TAILBOOM_X[0] - 1, 0, P.Z_TAIL), (1, 0, 0), 80))
    # battery tray on 6 posts, strap slots
    tray = box(-160, 80, -28, 28, -47.2, -46)
    for px in (-150.0, -60.0, 30.0):
        for py in (-22.0, 22.0):
            tray = tray.fuse(cyl(2.0, (px, py, -80), (0, 0, 1), 34))
    tray = tray.intersect(pod(P.WALL * 0.5))
    for sx in (-120.0, 40.0):
        tray = tray.cut(box(sx - 2, sx + 2, -12, 12, -60, -40))
    add.append(tray)
    # nose sensors: ESP32-CAM window (60 deg below the horizon, forward: sees the
    # crown top AND the bunches under the fronds on a pass) and ToF port
    cut.append(cyl(4.5, (-185, 0, -12), (-math.cos(math.radians(60)), 0, -math.sin(math.radians(60))), 40))
    cut.append(cyl(3.5, (-150, 0, -40), (0, 0, -1), 40))
    # hatch ledges + magnet blocks (the flat tongue seat is gone: the tongue now follows the skin)
    add.append(pod(P.WALL * 0.5).cut(pod(P.WALL + 2.5)).intersect(box(hx0 + 2, hx1 - 2, -100, 100, 18, 22)))
    mags = []
    mx = hx1 - 5.5          # magnets aft of the nose->mid sleeve lip (X -20..-10 is the lip's)
    for s in (1, -1):
        w, h = pod_wh(mx)
        yi = (w / 2 - P.WALL) * math.sqrt(max(0.0, 1 - (22 / (h / 2 - P.WALL)) ** 2))
        blk = box(mx - 4, mx + 4, min(s * (yi - 9), s * (yi + 1)), max(s * (yi - 9), s * (yi + 1)), 18, 22)
        add.append(blk.intersect(pod(P.WALL * 0.5)))
        cut.append(cyl(2.6, (mx, s * (yi - 4.5), 19.8), (0, 0, 1), 2.4))
        mags.append((mx, s * (yi - 4.5)))
    cut.append(box(hx0 - 0.3, hx1 + 0.3, -100, 100, 22, 100))          # hatch opening
    for _, j in P.POD_SECTIONS[:-1]:
        cut.append(cyl(1.6, (j + 5, -100, 0), (0, 1, 0), 200))         # radial M3 joint screws

    LIP_T = 1.6
    lip_in = P.WALL + P.CLEAR + LIP_T
    sections = {}
    for k, (a, b) in enumerate(P.POD_SECTIONS):
        i0 = a + P.WALL if k == 0 else a - 1
        i1 = b - P.WALL if k == nsec - 1 else b + 1
        sec = pod(0, a, b).cut(pod(P.WALL, i0, i1))
        clip = box(a, b, -100, 100, -200, 200)
        # no internal feature inside the previous section's sleeve lip (X a..a+LIP+CLEAR):
        # the hatch ledge, magnet blocks and tray edge clashed with the nose lip there
        if k > 0:
            clip = box(a + P.JOINT_LIP + P.CLEAR, b, -100, 100, -200, 200)
        for i, f in enumerate(add):
            try:
                fc = f.intersect(clip)
                if fc.Solids() and fc.Volume() > 1.0:
                    sec = sec.fuse(fc)
            except ValueError:       # empty boolean result
                continue
        if k < nsec - 1:   # sleeve lip into the next section + a 3 mm collar bonding it to this wall
            sleeve = pod(P.WALL + P.CLEAR, b - 1, b + P.JOINT_LIP).fuse(pod(P.WALL * 0.5, b - 3.5, b - 0.5))
            sec = sec.fuse(sleeve.cut(pod(lip_in, b - 5, b + P.JOINT_LIP + 1)))
        for f in cut:
            sec = sec.cut(f)
        sections[f"pod_{['nose', 'mid', 'tail'][k]}"] = sec.clean()

    hatch = outer.cut(pod(P.WALL)).intersect(box(hx0, hx1, -100, 100, 22, 100))
    # front tongue: a 1.2 mm strip that follows the nose skin CLEAR under it (the old flat
    # tongue floated 0.34 mm below the hatch and its corners poked through the nose skin),
    # tied to the hatch skin by a web over X hx0..hx0+4
    t_in = P.WALL + P.CLEAR + 1.2
    tongue = pod(P.WALL + P.CLEAR, hx0 - 9, hx0 + 4).cut(pod(t_in, hx0 - 10, hx0 + 5)).intersect(
        box(hx0 - 9, hx0 + 4, -14, 14, 22, 100))
    web = pod(P.WALL * 0.5, hx0, hx0 + 4).cut(pod(t_in, hx0 - 1, hx0 + 5)).intersect(
        box(hx0, hx0 + 4, -14, 14, 22, 100))
    hatch = hatch.fuse(tongue).fuse(web)
    for mx, my in mags:
        hb = box(mx - 5, mx + 5, my - 4.5, my + 4.5, 22.2, 26).intersect(pod(P.WALL * 0.5))
        hatch = hatch.fuse(hb).cut(cyl(2.6, (mx, my, 22.0), (0, 0, 1), 2.4))
    return sections, hatch.clean()


# --------------------------------------------------------------------------
# tail
# --------------------------------------------------------------------------
def h_chord(y):
    return P.C_ROOT_H + (P.C_TIP_H - P.C_ROOT_H) * abs(y) / (P.B_H / 2)


def h_wire(y):
    return poly_wire(section_pts(AF_TAIL, h_chord(y), P.X_LE_H, y, P.Z_STAB, P.I_TAIL_DEG))


X_STAB_SPAR = P.X_LE_H + 0.3 * P.C_ROOT_H


def _mid_z(shape, x):
    """Mid-thickness z of a stab piece at station x (for the joiner bore)."""
    bb = shape.intersect(box(x - 0.5, x + 0.5, -300, 300, -50, 80)).BoundingBox()
    return (bb.zmin + bb.zmax) / 2


def stab_parts():
    """Fixed stab (centre + 2 tips) and the tail elevator (4 pieces: split at
    the tips and around the boom), cut along a straight hinge line."""
    centre = loft([h_wire(-100), h_wire(0), h_wire(100)])
    keel_end = P.ELEV_HINGE_X - 4          # the boom saddle stops ahead of the hinge
    keel = cyl(P.TAILBOOM_OD / 2 + 3, (P.X_LE_H + 4, 0, P.Z_TAIL), (1, 0, 0), keel_end - P.X_LE_H - 4)
    keel = keel.fuse(box(P.X_LE_H + 4, keel_end, -4, 4, P.Z_TAIL, P.Z_STAB))
    centre = centre.fuse(keel)
    centre = centre.cut(cyl(P.TAILBOOM_OD / 2 + P.CLEAR, (P.X_LE_H - 10, 0, P.Z_TAIL), (1, 0, 0), P.C_ROOT_H + 20))
    centre = centre.cut(y_cyl(P.STAB_SPAR_OD / 2 + P.CLEAR, X_STAB_SPAR, P.Z_STAB, -101, 101))
    tips = {}
    for s, nm in ((1, "R"), (-1, "L")):
        tip = loft([h_wire(s * 100), h_wire(s * 250)])
        tip = tip.cut(y_cyl(P.STAB_SPAR_OD / 2 + P.CLEAR, X_STAB_SPAR, P.Z_STAB, s * 99, s * 240))
        tips[nm] = tip

    xh, g = P.ELEV_HINGE_X, P.ELEV_GAP / 2
    aft = box(xh + g, P.X_LE_H + P.C_ROOT_H + 20, -300, 300, -60, 80)
    fwd = box(P.X_LE_H - 20, xh - g, -300, 300, -60, 80)
    x_j = xh + 4.0                                   # joiner rod station, in the elevator LE
    z_j = _mid_z(centre.intersect(aft), x_j)
    joiner = y_cyl(P.ELEV_JOINER_OD / 2 + P.CLEAR, x_j, z_j, -150, 150)
    slot = box(xh - 5, P.X_LE_H + P.C_ROOT_H + 20, -P.ELEV_BOOM_SLOT, P.ELEV_BOOM_SLOT, -60, 80)
    fixed, elev = {"stab_centre": centre.intersect(fwd)}, {}
    c_el = centre.intersect(aft).cut(slot).cut(joiner)
    for s, nm in ((1, "R"), (-1, "L")):
        half = c_el.intersect(box(xh, P.X_LE_H + P.C_ROOT_H + 20, 0 if s > 0 else -300,
                                  300 if s > 0 else 0, -60, 80))
        elev[f"elevator_centre_{nm}"] = half
        fixed[f"stab_tip_{nm}"] = tips[nm].intersect(fwd).cut(fin_keepout(s))
        # the elevator swings, the fin is fixed: end the elevator tip ELEV_GAP inboard of the
        # fin's inboard face at the hinge (the fin is thickest there over the elevator chord)
        y_lo, y_hi = bounds_at(fin_root_pts(s), xh, axis_z=1)
        y_end = (y_lo if s > 0 else -y_hi) - P.ELEV_GAP
        elev[f"elevator_tip_{nm}"] = tips[nm].intersect(aft).cut(joiner).intersect(
            box(xh, P.X_LE_H + P.C_ROOT_H + 20, -y_end if s < 0 else 0, y_end if s > 0 else 0, -60, 80))
    return fixed, elev


X_LE_FIN_ROOT = P.X_LE_H + P.C_TIP_H - P.C_ROOT_V + 10


def fin_root_pts(side):
    return section_pts(AF_TAIL, P.C_ROOT_V, X_LE_FIN_ROOT, P.Z_STAB - 2, side * (P.B_H / 2), 0.0, plane="XY")


def fin_keepout(side):
    """The fin root section grown by CLEAR (2D vertex-normal offset), extruded through the
    whole stab thickness: cut from the stab tip so the tip ends on the fin's inboard face
    (the fin sat 2300 mm3 inside the stab tip). The fin sections over the stab thickness
    lie inside the root section (LE swept aft, chord shorter), so this clears them too."""
    pts = fin_root_pts(side)
    n = len(pts)
    area = sum(pts[i].x * pts[(i + 1) % n].y - pts[(i + 1) % n].x * pts[i].y for i in range(n))
    sgn = 1.0 if area > 0 else -1.0                     # CCW: outward normal = (ty, -tx)
    poly = []
    for i in range(n):
        a, b = pts[i - 1], pts[(i + 1) % n]
        tx, ty = b.x - a.x, b.y - a.y
        tl = math.hypot(tx, ty)
        poly.append(V(pts[i].x + sgn * ty / tl * P.CLEAR, pts[i].y - sgn * tx / tl * P.CLEAR, -60.0))
    return cq.Solid.extrudeLinear(cq.Face.makeFromWires(cq.Wire.makePolygon(poly, close=True)), V(0, 0, 140))


def fin(side):
    y = side * (P.B_H / 2)

    def fw(z, chord, x_le):
        return poly_wire(section_pts(AF_TAIL, chord, x_le, z, y, 0.0, plane="XY"))
    return loft([fw(P.Z_STAB - 2, P.C_ROOT_V, X_LE_FIN_ROOT),
                 fw(P.Z_STAB + P.B_V, P.C_TIP_V, X_LE_FIN_ROOT + 30)])


# --------------------------------------------------------------------------
# motor pods, pusher mount, feet
# --------------------------------------------------------------------------
def tilt_normal(xm, ym, spin):
    """5 deg tangential tilt (FLU logic of gen_sdf.yaw_tilt_rpy) in the build frame."""
    x, y = P.X_CG_TARGET - xm, -ym               # FLU
    r = math.hypot(x, y)
    ux, uy = (y / r, -x / r) if spin > 0 else (-y / r, x / r)
    th = math.radians(P.MOTOR_YAW_TILT_DEG)
    return V(-ux * math.sin(th), -uy * math.sin(th), math.cos(th))


def motor_plate(center, normal, r=17.0, t=4.0, aft_facing=False):
    plate = cyl(r, (0, 0, 0), (0, 0, 1), t)
    plate = plate.cut(cyl(4.6, (0, 0, -1), (0, 0, 1), t + 2))
    for hx, hy in ((8, 0), (-8, 0), (0, 9.5), (0, -9.5)):
        plate = plate.cut(cyl(1.6, (hx, hy, -1), (0, 0, 1), t + 2))
    z = V(0, 0, 1)
    ax = z.cross(normal)
    ang = math.degrees(math.acos(max(-1, min(1, z.dot(normal)))))
    if ax.Length > 1e-9:
        plate = plate.rotate(V(0, 0, 0), ax, ang)
    return plate.translate(center)


def motor_pod(xm, side, spin):
    yb = side * P.BOOM_Y
    r_s = P.BOOM_OD / 2 + 2.5
    sleeve = cyl(r_s, (xm - 25, yb, P.Z_BOOM), (1, 0, 0), 50)
    n = tilt_normal(xm, yb, spin)
    top = P.Z_BOOM + r_s + 6
    ped = box(xm - 12, xm + 12, yb - 12, yb + 12, P.Z_BOOM, top)
    plate = motor_plate(V(xm, yb, top - 1), n)
    leg = cyl(P.LEG_OD / 2 + 2.5, (xm, yb, P.Z_BOOM - r_s - 22), (0, 0, 1), 22 + r_s)
    part = sleeve.fuse(ped).fuse(plate).fuse(leg)
    part = part.cut(cyl(P.BOOM_OD / 2 + P.CLEAR, (xm - 30, yb, P.Z_BOOM), (1, 0, 0), 60))
    part = part.cut(cyl(P.LEG_OD / 2 + P.CLEAR, (xm, yb, P.Z_BOOM - r_s - 23), (0, 0, 1), 21))
    part = part.cut(box(xm - 8, xm + 8, yb - 13, yb + 13, P.Z_BOOM + r_s + 1, P.Z_BOOM + r_s + 3.5))  # ESC tie slot
    return part


def pusher_mount():
    x_end = P.TAILBOOM_X[1]
    sleeve = cyl(P.TAILBOOM_OD / 2 + 2.5, (x_end - 30, 0, P.Z_TAIL), (1, 0, 0), 30)
    plate = motor_plate(V(x_end, 0, P.Z_TAIL), V(1, 0, 0))
    part = sleeve.fuse(plate)
    # bore runs to x_end, where the carbon boom ends: it used to stop 1 mm short, leaving a
    # 1.0 mm cap that the boom overlapped
    return part.cut(cyl(P.TAILBOOM_OD / 2 + P.CLEAR, (x_end - 31, 0, P.Z_TAIL), (1, 0, 0), 31))


def foot(xm, yb):
    f = cyl(7.0, (xm, yb, P.GROUND_Z), (0, 0, 1), 4).fuse(cyl(P.LEG_OD / 2 + 2, (xm, yb, P.GROUND_Z), (0, 0, 1), 18))
    return f.cut(cyl(P.LEG_OD / 2 + P.CLEAR, (xm, yb, P.GROUND_Z + 3), (0, 0, 1), 20))


# --------------------------------------------------------------------------
# assembly, checks, mass/CG
# --------------------------------------------------------------------------
# kind: "skin" (single-wall shell, print 1 perimeter / 0 top-bottom / 4% gyroid),
#       "shell" (already-thin solid, print as-is), "solid" (PETG, 3 walls 25%)
MATERIAL = {"skin": ("LW-PLA", "PLA"), "shell": ("PLA", "PLA"), "solid": ("PETG", "PETG")}


def build_parts():
    parts = {}

    def add(name, shape, kind, count=1):
        parts[name] = {"shape": shape, "kind": kind, "count": count}

    for s, nm in ((1, "R"), (-1, "L")):
        for k, (y0, y1) in enumerate(P.WING_SEGMENTS, start=1):
            seg = wing_segment(y0, y1, s)
            if w_chord(y0) > P.CHORD_SPLIT_ABOVE:
                front = box(-100, P.CHORD_SPLIT_X, -700, 700, -100, 200)
                add(f"wing_{nm}{k}a", seg.intersect(front), "skin")
                add(f"wing_{nm}{k}b", seg.cut(front), "skin")
            else:
                add(f"wing_{nm}{k}", seg, "skin")
        add(f"boom_node_{nm}", boom_node(s), "solid")
        add(f"boom_pylon_{nm}", boom_pylon(s), "solid")
        add(f"elevon_{nm}1", elevon_piece(P.ELEVON_Y[0], P.ELEVON_SPLIT, s), "skin")
        add(f"elevon_{nm}2", elevon_piece(P.ELEVON_SPLIT, P.ELEVON_Y[1], s), "skin")
        add(f"fin_{nm}", fin(s), "skin")
    sections, hatch = build_pod()
    for nm, sh in sections.items():
        add(nm, sh, "shell")
    add("hatch", hatch, "shell")
    fixed, elev = stab_parts()
    for nm, sh in {**fixed, **elev}.items():
        add(nm, sh, "skin")
    corners = [("FR", P.X_ROTOR_FRONT, 1, +1), ("RL", P.X_ROTOR_REAR, -1, +1),
               ("FL", P.X_ROTOR_FRONT, -1, -1), ("RR", P.X_ROTOR_REAR, 1, -1)]
    for nm, xm, s, spin in corners:
        add(f"motor_pod_{nm}", motor_pod(xm, s, spin), "solid")
        add(f"foot_{nm}", foot(xm, s * P.BOOM_Y), "solid")
    add("pusher_mount", pusher_mount(), "solid")
    return parts


def part_mass(info, cfg, name=""):
    sh, kind = info["shape"], info["kind"]
    mat = MATERIAL[kind][cfg]
    if cfg == 0 and name in P.POD_MATERIAL_LIGHT:
        mat = P.POD_MATERIAL_LIGHT[name]
    rho = P.RHO[mat] / 1000.0                       # g/mm^3
    vol, area = sh.Volume(), sh.Area()
    if kind == "skin":
        m = area * P.SKIN * rho + 0.04 * vol * rho
    elif kind == "shell":
        m = vol * rho
    else:
        m = vol * rho * 0.45
    return m, mat


def bed_fit(sh):
    bb = sh.BoundingBox()
    dims = sorted([bb.xlen, bb.ylen, bb.zlen])
    bed = sorted(P.BED)
    return all(d <= b for d, b in zip(dims, bed)), (round(bb.xlen), round(bb.ylen), round(bb.zlen))


def carbon_shapes():
    out = {}
    out["main_spar"] = y_cyl(P.SPAR_OD / 2, X_SPAR, Z_SPAR, -P.SPAR_LEN / 2, P.SPAR_LEN / 2)
    out["wing_pins"] = y_cyl(P.PIN_OD / 2, X_PIN, Z_PIN, -P.PIN_HALF, P.PIN_HALF)
    for s in (1, -1):
        out[f"boom_{'R' if s > 0 else 'L'}"] = cyl(P.BOOM_OD / 2, (P.BOOM_X[0], s * P.BOOM_Y, P.Z_BOOM), (1, 0, 0), P.BOOM_X[1] - P.BOOM_X[0])
        for xm in (P.X_ROTOR_FRONT, P.X_ROTOR_REAR):
            out[f"leg_{s}_{int(xm)}"] = cyl(P.LEG_OD / 2, (xm, s * P.BOOM_Y, P.GROUND_Z + 3), (0, 0, 1), P.LEG_LEN)
    out["tailboom"] = cyl(P.TAILBOOM_OD / 2, (P.TAILBOOM_X[0], 0, P.Z_TAIL), (1, 0, 0), P.TAILBOOM_X[1] - P.TAILBOOM_X[0])
    out["stab_spar"] = y_cyl(P.STAB_SPAR_OD / 2, X_STAB_SPAR, P.Z_STAB, -P.B_H / 2 + 10, P.B_H / 2 - 10)
    return out


def mass_properties(parts, cfg):
    rows, pts = [], []
    for name, info in parts.items():
        m, mat = part_mass(info, cfg, name)
        c = info["shape"].Center()
        rows.append({"part": name, "kind": info["kind"], "material": mat, "mass_g": round(m, 1),
                     "x": round(c.x, 1), "y": round(c.y, 1), "z": round(c.z, 1)})
        pts.append((m, c.x, c.y, c.z))
    for name, (od, idd, length, x, y, z, count) in P.CARBON.items():
        m = P.carbon_mass_g(od, idd, length, count)
        rows.append({"part": name, "kind": "carbon", "material": "CF", "mass_g": round(m, 1), "x": x, "y": y, "z": z})
        pts.append((m, x, y, z))
    bat_m = P.COTS["battery_3s_4000"][0]
    for name, (m, x, y, z) in P.COTS.items():
        if x is None:
            continue
        rows.append({"part": name, "kind": "cots", "material": "-", "mass_g": m, "x": x, "y": y, "z": z})
        pts.append((m, x, y, z))
    m0 = sum(p[0] for p in pts)
    mx0 = sum(p[0] * p[1] for p in pts)
    total = m0 + bat_m
    bat_x = (P.X_CG_TARGET * total - mx0) / bat_m
    bat_x_used = min(max(bat_x, P.BATTERY_X_RANGE[0]), P.BATTERY_X_RANGE[1])
    bz = P.COTS["battery_3s_4000"][3]
    pts.append((bat_m, bat_x_used, 0.0, bz))
    rows.append({"part": "battery_3s_4000", "kind": "cots", "material": "-", "mass_g": bat_m,
                 "x": round(bat_x_used, 1), "y": 0, "z": bz})
    cg = [sum(p[0] * p[i] for p in pts) / total for i in (1, 2, 3)]
    ixx = sum(p[0] * ((p[2] - cg[1]) ** 2 + (p[3] - cg[2]) ** 2) for p in pts) * 1e-9   # kg m^2
    iyy = sum(p[0] * ((p[1] - cg[0]) ** 2 + (p[3] - cg[2]) ** 2) for p in pts) * 1e-9
    izz = sum(p[0] * ((p[1] - cg[0]) ** 2 + (p[2] - cg[1]) ** 2) for p in pts) * 1e-9
    printed = sum(r["mass_g"] for r in rows if r["kind"] in ("skin", "shell", "solid"))
    return {
        "config": ["LW-PLA skins + PLA pod + PETG nodes", "all PLA (+PETG nodes)"][cfg],
        "total_g": round(total, 1), "printed_g": round(printed, 1),
        "carbon_g": round(sum(r["mass_g"] for r in rows if r["kind"] == "carbon"), 1),
        "cots_g": round(sum(r["mass_g"] for r in rows if r["kind"] == "cots"), 1),
        "battery_x_needed": round(bat_x, 1), "battery_x_used": round(bat_x_used, 1),
        "battery_in_range": P.BATTERY_X_RANGE[0] <= bat_x <= P.BATTERY_X_RANGE[1],
        "cg_build_mm": [round(v, 1) for v in cg],
        "cg_pct_mac": round(100 * (cg[0] - P.X_LE_MAC) / P.MAC, 1),
        "inertia_kgm2_flu": {"ixx": round(ixx, 4), "iyy": round(iyy, 4), "izz": round(izz, 4)},
        "parts": rows,
    }


def render(parts, carbon, path_prefix):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    except Exception as e:  # noqa: BLE001
        print(f"[render] skipped ({e})")
        return
    colours = {"skin": "#d9dde3", "shell": "#8fb3d9", "solid": "#e0a040", "carbon": "#333333"}
    tris_by = {k: [] for k in colours}
    for info in parts.values():
        v, t = info["shape"].tessellate(1.5, 0.5)
        tris_by[info["kind"]] += [[(v[a].x, v[a].y, v[a].z) for a in tri] for tri in t]
    for sh in carbon.values():
        v, t = sh.tessellate(1.5, 0.5)
        tris_by["carbon"] += [[(v[a].x, v[a].y, v[a].z) for a in tri] for tri in t]
    for view, (elev, azim) in {"iso": (22, -125), "side": (0, -90), "top": (90, -90), "front": (0, 180)}.items():
        fig = plt.figure(figsize=(11, 8))
        ax = fig.add_subplot(111, projection="3d")
        for k, tris in tris_by.items():
            if tris:
                ax.add_collection3d(Poly3DCollection(tris, facecolor=colours[k], edgecolor="none",
                                                     alpha=1.0 if k != "skin" else 0.85))
        ax.set_xlim(-250, 760); ax.set_ylim(-505, 505); ax.set_zlim(-505, 505)
        ax.set_box_aspect((1010, 1010, 1010))
        ax.view_init(elev=elev, azim=azim)
        ax.set_axis_off()
        ax.set_title(f"CoconutQuadplane build model -- {view}")
        fig.savefig(f"{path_prefix}_{view}.png", dpi=110, bbox_inches="tight")
        plt.close(fig)
    print(f"[render] {path_prefix}_*.png")


def main() -> None:
    OUT_PRINT.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT_PRINT.glob("*.stl"):          # parts may have been renamed/split
        old.unlink()
    print(f"[geom] spar  X={X_SPAR:.1f} Z={Z_SPAR:.1f}  min skin clearance {SPAR_MARGIN:.1f} mm")
    print(f"[geom] pin   X={X_PIN:.1f} Z={Z_PIN:.1f}  min skin clearance {PIN_MARGIN:.1f} mm")
    if SPAR_MARGIN < 0 or PIN_MARGIN < 0:
        print("[geom] ERROR: a straight rod leaves the wing skin")
        sys.exit(1)
    parts = build_parts()
    problems = []
    for name, info in parts.items():
        sh = info["shape"]
        if not sh.isValid():
            problems.append(f"{name}: invalid solid")
        ok, dims = bed_fit(sh)
        info["dims"] = dims
        if not ok:
            problems.append(f"{name}: {dims} mm does not fit the {P.BED} bed")
        # pod shells: a 0.1 mm chord error on a 0.8 mm wall shows as thin spots in the slicer
        cq.exporters.export(cq.Workplane().add(sh), str(OUT_PRINT / f"{name}.stl"),
                            tolerance=0.02 if info["kind"] == "shell" else 0.1, angularTolerance=0.2)
    carbon = carbon_shapes()
    comp = cq.Compound.makeCompound([i["shape"] for i in parts.values()] + list(carbon.values()))
    comp.exportStep(str(OUT / "coconut_quadplane_build.step"))
    report = {"bed_mm": P.BED, "problems": problems,
              "geometry": {"x_spar": round(X_SPAR, 1), "z_spar": round(Z_SPAR, 1),
                           "spar_margin_mm": round(SPAR_MARGIN, 1),
                           "x_pin": round(X_PIN, 1), "z_pin": round(Z_PIN, 1),
                           "pin_margin_mm": round(PIN_MARGIN, 1),
                           "x_cg_target": round(P.X_CG_TARGET, 1),
                           "x_cg_limits": [round(v, 1) for v in P.X_CG_LIMITS]},
              "part_dims_mm": {n: i["dims"] for n, i in parts.items()},
              "configs": [mass_properties(parts, 0), mass_properties(parts, 1)]}
    (OUT / "mass_properties.json").write_text(json.dumps(report, indent=1))
    for c in report["configs"]:
        print(f"[mass] {c['config']}: total {c['total_g']:.0f} g (printed {c['printed_g']:.0f}, "
              f"carbon {c['carbon_g']:.0f}, COTS {c['cots_g']:.0f}); battery X {c['battery_x_needed']:.0f} mm "
              f"({'ok' if c['battery_in_range'] else 'OUT OF TRAY RANGE'}); CG {c['cg_pct_mac']}% MAC")
    print(f"[parts] {len(parts)} printable parts -> {OUT_PRINT}")
    for p in problems:
        print(f"[CHECK] {p}")
    render(parts, carbon, str(OUT / "preview"))
    print("[done]" if not problems else f"[done with {len(problems)} problems]")


if __name__ == "__main__":
    main()
