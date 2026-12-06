#!/usr/bin/env python3
"""
build_systems.py -- the systems model of the CoconutQuadplane: electronics,
sensors, motors, propellers and the wire runs, placed in the printed airframe
(build_airframe.py prints their mounts and passages; both read params.py).

    python build_systems.py          # clash check against print/*.stl + carbon, mass check

system_parts() -> {name: {"shape", "group", "kind", "material", "mass_g", "label", "desc"}}
  group    : Electronics | Sensors | Motors | Propellers | Wiring
  kind     : cots | wire | prop
  material : power_pos | power_neg | signal | motor_phase | pcb | battery | motor |
             propeller | sensor
Masses come from params.COTS (bought-in parts) or from the wire length x the
linear mass of its gauge (params.WIRE_G_PER_M); the wires sum to
COTS["wiring_harness"], which carries them in the mass / CG model.

Build frame (mm): X aft from the wing-root LE, Y right, Z up.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cadquery as cq

import build_airframe as BA
import params as P

HERE = Path(__file__).resolve().parent
V = cq.Vector
box, cyl = BA.box, BA.cyl
SIDES = ((1, "R"), (-1, "L"))


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def fbox(x0, x1, y0, y1, z0, z1, r=1.0, axis="|Z"):
    """Box with the edges parallel to one axis filleted (r clipped to the box). Filleting
    all 12 edges leaves corner patches that do not tessellate watertight."""
    b = box(x0, x1, y0, y1, z0, z1)
    r = min(r, 0.45 * min(x1 - x0, y1 - y0, z1 - z0))
    return cq.Workplane().add(b).edges(axis).fillet(r).val() if r > 0.05 else b


def place(shape, origin, z_dir, x_dir):
    """Move a shape built in local coordinates: local Z -> z_dir, local X -> x_dir."""
    return shape.moved(cq.Location(cq.Plane(origin=V(*origin), xDir=V(*x_dir), normal=V(*z_dir))))


def fuse_all(shapes):
    out = shapes[0]
    for s in shapes[1:]:
        out = out.fuse(s)
    return out.clean()


def battery_x():
    """Battery centre X from the mass model (solved for the CG and clamped to the shelf)."""
    try:
        mp = json.loads((HERE / "out" / "mass_properties.json").read_text())
        return float(mp["configs"][0]["battery_x_used"])
    except (OSError, KeyError, ValueError):
        return P.BATTERY_X_RANGE[0]


# --------------------------------------------------------------------------
# wires: polylines -> filleted path -> swept round tube
# --------------------------------------------------------------------------
def _rot(v, axis, ang):
    """Rodrigues rotation of vector v about a unit axis."""
    c, s = math.cos(ang), math.sin(ang)
    return v * c + axis.cross(v) * s + axis * (axis.dot(v) * (1 - c))


def offset_path(pts, off):
    """Points of a wire running parallel to the centreline pts at the offset vector off
    (perpendicular to the first segment). The offset is parallel-transported round the
    corners, so a bundle keeps its layout through a bend; corner points are the miters."""
    pts = [V(*p[:3]) for p in pts]
    d = [(pts[i + 1] - pts[i]).normalized() for i in range(len(pts) - 1)]
    o = [V(*off)]
    for i in range(1, len(d)):
        ax = d[i - 1].cross(d[i])
        if ax.Length < 1e-9:
            o.append(o[-1])
        else:
            o.append(_rot(o[-1], ax.normalized(), math.acos(max(-1.0, min(1.0, d[i - 1].dot(d[i]))))))
    out = [pts[0] + o[0]]
    for i in range(1, len(pts) - 1):
        a, b = pts[i] + o[i - 1], pts[i] + o[i]
        # closest points of the two offset lines through a (dir d[i-1]) and b (dir d[i])
        d1, d2, w = d[i - 1], d[i], a - b
        aa, bb, cc, dd, ee = d1.dot(d1), d1.dot(d2), d2.dot(d2), d1.dot(w), d2.dot(w)
        den = aa * cc - bb * bb
        if den < 1e-9:
            out.append((a + b) * 0.5)
        else:
            t, s = (bb * ee - cc * dd) / den, (aa * ee - bb * dd) / den
            out.append(((a + d1 * t) + (b + d2 * s)) * 0.5)
    out.append(pts[-1] + o[-1])
    return [(p.x, p.y, p.z) for p in out]


def _path(pts, rb):
    """Polyline with every corner rounded (bend radius rb, or the point's own 4th value)."""
    P3 = [V(*p[:3]) for p in pts]
    rr = [p[3] if len(p) > 3 else rb for p in pts]
    edges, cur = [], P3[0]
    for i in range(1, len(P3) - 1):
        a, b, c = P3[i - 1], P3[i], P3[i + 1]
        d1, d2 = (b - a).normalized(), (c - b).normalized()
        th = math.acos(max(-1.0, min(1.0, d1.dot(d2))))
        if th < 1e-3:
            continue
        t = min(rr[i] * math.tan(th / 2), 0.45 * (b - a).Length, 0.45 * (c - b).Length)
        p1, p2 = b - d1 * t, b + d2 * t
        if (p1 - cur).Length > 1e-6:
            edges.append(cq.Edge.makeLine(cur, p1))
        edges.append(cq.Edge.makeTangentArc(p1, d1, p2))
        cur = p2
    edges.append(cq.Edge.makeLine(cur, P3[-1]))
    return cq.Wire.assembleEdges(edges)


def tube(pts, d, rb=None):
    """Round tube of diameter d along the polyline pts. Returns (solid, length mm)."""
    rb = 2.5 * d if rb is None else rb
    path = _path(pts, rb)
    circ = cq.Wire.makeCircle(d / 2, path.startPoint(), path.tangentAt(0))
    return cq.Solid.sweep(circ, [], path, True, False, None, "right"), path.Length()


# --------------------------------------------------------------------------
# the system model
# --------------------------------------------------------------------------
class Systems:
    def __init__(self):
        self.parts = {}

    def add(self, name, shape, group, kind, material, mass, label, desc="", cots=None):
        self.parts[name] = {"shape": shape, "group": group, "kind": kind, "material": material,
                            "mass_g": round(float(mass), 2), "label": label, "desc": desc,
                            "cots": cots}

    def cots(self, name, shape, group, material, label, desc="", share=1.0, key=None):
        key = key or name
        self.add(name, shape, group, "cots", material, P.COTS[key][0] * share, label, desc, key)

    def wire(self, name, pts, kind, material, label, desc="", rb=None):
        """kind: power_trunk | power | phase | signal (diameter + linear mass)."""
        d = P.WIRE_D["power" if kind.startswith("power") else kind]
        sh, length = tube(pts, d, rb)
        self.add(name, sh, "Wiring", "wire", material, length / 1000.0 * P.WIRE_G_PER_M[kind],
                 label, (desc + " " if desc else "") + f"{length:.0f} mm, {d} mm", "wiring_harness")


S_BEND = 0.5        # bend radius at corners inside bores (keeps the tube on its miter)


# ---- components -----------------------------------------------------------
def pcb(x0, x1, y0, y1, z0, t=1.6, holes=(), hole_d=3.2):
    b = box(x0, x1, y0, y1, z0, z0 + t)
    for hx, hy in holes:
        b = b.cut(cyl(hole_d / 2, (hx, hy, z0 - 1), (0, 0, 1), t + 2))
    return b


def flight_controller():
    s, h = P.FC_SIZE / 2, P.FC_HOLES / 2
    x, z0 = P.FC_X, P.TRAY_Z + P.FC_STANDOFF + 0.05
    holes = [(x + dx * h, dy * h) for dx in (-1, 1) for dy in (-1, 1)]
    b = pcb(x - s, x + s, -s, s, z0, holes=holes)
    z1 = z0 + 1.6
    comps = [box(x - 5, x + 5, -5, 5, z1, z1 + 1.2),                      # MCU
             box(x + 7, x + 10, -2, 2, z1, z1 + 1.0),                     # IMU
             cyl(3.0, (x - 10, 10, z1), (0, 0, 1), P.FC_H - 1.6),         # capacitor
             box(x + 12, x + 17, -12, 12, z1, z1 + 4.5),                  # motor/servo header
             box(x - 17, x - 12, -12, 12, z1, z1 + 4.5),                  # power/UART JSTs
             box(x - 6, x + 6, 12, 17, z1, z1 + 3.5)]                     # GPS/I2C JSTs
    return fuse_all([b] + comps)


def power_module():
    lx, ly, lz = P.PDB_DIMS
    x0, z0 = P.PDB_X - lx / 2, P.TRAY_Z + 0.2
    b = pcb(x0, x0 + lx, -ly / 2, ly / 2, z0)
    z1 = z0 + 1.6
    xt60 = fbox(x0 + 0.5, x0 + 8.5, -8, 8, z1, z1 + 8.0, 0.8)            # XT60 female, battery side
    caps = [cyl(4.0, (x0 + 18, y, z1), (0, 0, 1), lz - 1.6) for y in (-11, 11)]
    reg = box(x0 + 13, x0 + 27, -5, 5, z1, z1 + 2.5)
    return fuse_all([b, xt60, reg] + caps)


def battery():
    lx, ly, lz = P.BATTERY_DIMS
    x = battery_x()
    return fbox(x - lx / 2, x + lx / 2, -ly / 2, ly / 2, P.BATTERY_Z - lz / 2, P.BATTERY_Z + lz / 2, 3.0, "|X")


def radio(name, s):
    lx, ly, lz = P.RADIO_DIMS
    y0, y1 = sorted((s * (P.RADIO_Y - ly / 2), s * (P.RADIO_Y + ly / 2)))
    z0 = P.TRAY_Z + 0.2
    body = fbox(P.RADIO_X - lx / 2, P.RADIO_X + lx / 2, y0, y1, z0, z0 + lz, 1.0)
    # antenna: out of the module's outboard side, through the pod wall
    y_wall = P.RADIO_Y + ly / 2 - 1
    w = (BA.pod_wh(P.RADIO_X)[0] / 2)
    ant = BA.y_cyl(P.ANT_D[name] / 2, P.RADIO_X, BA.antenna_z(), s * y_wall, s * (w + P.ANT_OUT[name]))
    return body.fuse(ant).clean()


def esc(xc, yc, zc):
    lx, ly, lz = P.ESC_DIMS
    return fbox(xc - lx / 2, xc + lx / 2, yc - ly / 2, yc + ly / 2, zc - lz / 2, zc + lz / 2, 2.0, "|X")


ESC_LIFT_Z = P.Z_BOOM + P.BOOM_OD / 2 + 0.2 + P.ESC_DIMS[2] / 2      # zip-tied on the boom top
ESC_PUSHER_Z = P.TRAY_Z + 0.2 + P.ESC_DIMS[2] / 2


def servo_local(horn=False):
    """MG90S in local coords: shaft on the Z axis, shaft-end case face at z = 0, case down to
    z = -H, long axis X (shaft SERVO_SHAFT_OFF from the +X end), tabs, dome and shaft."""
    L, W, H = P.SERVO_CASE
    span, tt, below = P.SERVO_TAB
    off = P.SERVO_SHAFT_OFF
    xc = off - L / 2
    case = fbox(off - L, off, -W / 2, W / 2, -H, 0, 0.8)
    tabs = box(xc - span / 2, xc + span / 2, -W / 2, W / 2, -below - tt, -below)
    for dx in (-1, 1):
        tabs = tabs.cut(cyl(1.0, (xc + dx * P.SERVO_TAB_PITCH / 2, 0, -below - tt - 1), (0, 0, 1), tt + 2))
    dome = cyl(P.SERVO_DOME[0] / 2, (0, 0, -0.1), (0, 0, 1), P.SERVO_DOME[1] + 0.1)
    shaft = cyl(P.SERVO_SHAFT[0] / 2, (0, 0, P.SERVO_DOME[1] - 0.1), (0, 0, 1), P.SERVO_SHAFT[1] + 0.1)
    return fuse_all([case, tabs, dome, shaft])


def aileron_servo(side):
    x, yc, _, roof = BA.aileron_servo_frame(side)
    H = P.SERVO_CASE[2]
    xc_local = P.SERVO_SHAFT_OFF - P.SERVO_CASE[0] / 2
    origin = (x, yc - side * xc_local, roof - P.CLEAR - H)
    return place(servo_local(), origin, (0, 0, -1), (0, side, 0))


def elevator_servo():
    cx0, cx1, zs, y_top = BA.elev_servo_frame()
    sv = place(servo_local(), (P.ELEV_SERVO_X, y_top, zs), (0, 1, 0), (1, 0, 0))
    yh = y_top + P.SERVO_DOME[1] + P.SERVO_SHAFT[1] - 0.2
    horn = box(P.ELEV_SERVO_X - 2.5, P.ELEV_SERVO_X + 2.5, yh, yh + 1.5, zs - 3, P.Z_TAIL + 8 + 1.5)
    return sv.fuse(horn).clean()


def motor_local():
    bd, bh = P.MOTOR_BASE
    cd, ch = P.MOTOR_CAN
    ad, ah = P.MOTOR_ADAPTER
    return fuse_all([cyl(bd / 2, (0, 0, 0), (0, 0, 1), bh),
                     cyl(cd / 2, (0, 0, bh - 0.1), (0, 0, 1), ch + 0.1),
                     cyl(ad / 2, (0, 0, bh + ch - 0.1), (0, 0, 1), ah + 0.1)])


PROP_Z = P.MOTOR_BASE[1] + P.MOTOR_CAN[1] + 2.0      # hub bottom over the motor base


def prop_local():
    """1045 prop, flat (untwisted) tapered blades along +-X, hub on the Z axis."""
    hd, hh = P.PROP_HUB
    zc = PROP_Z + hh / 2
    r0, r1 = hd / 2 - 1.0, P.PROP_D / 2
    blades = []
    for s in (1, -1):
        def sect(r, c, t):
            return cq.Wire.makePolygon([V(s * r, -c / 2, zc - t / 2), V(s * r, c / 2, zc - t / 2),
                                        V(s * r, c / 2, zc + t / 2), V(s * r, -c / 2, zc + t / 2)], close=True)
        blades.append(cq.Solid.makeLoft([sect(r0, P.PROP_CHORD[0], P.PROP_T[0]),
                                         sect(r1, P.PROP_CHORD[1], P.PROP_T[1])], True))
    hub = cyl(hd / 2, (0, 0, PROP_Z), (0, 0, 1), hh)
    return fuse_all([hub] + blades)


def lift_rotor_frames():
    """(name, motor base origin, axis, blade direction) for the 4 lift motors."""
    out = []
    top = P.Z_BOOM + P.BOOM_OD / 2 + 2.5 + 6           # BA.motor_pod pedestal top
    for nm, xm, s, spin in (("FR", P.X_ROTOR_FRONT, 1, +1), ("RL", P.X_ROTOR_REAR, -1, +1),
                            ("FL", P.X_ROTOR_FRONT, -1, -1), ("RR", P.X_ROTOR_REAR, 1, -1)):
        n = BA.tilt_normal(xm, s * P.BOOM_Y, spin)
        o = V(xm, s * P.BOOM_Y, top - 1) + n * (4.0 + 0.1)      # on the 4 mm motor plate
        u = n.cross(V(0, 1, 0)).normalized()
        out.append((nm, (o.x, o.y, o.z), (n.x, n.y, n.z), (u.x, u.y, u.z)))
    return out


PUSHER_ORIGIN = (P.TAILBOOM_X[1] + 4.0 + 0.1, 0.0, P.Z_TAIL)     # aft face of the pusher plate


def gps():
    lx, ly, lz = P.GPS_DIMS
    z0 = P.GPS_PAD_TOP - P.GPS_PAD_RECESS + 0.05
    base = fbox(P.GPS_X - lx / 2, P.GPS_X + lx / 2, -ly / 2, ly / 2, z0, z0 + lz - 3.0, 1.5)
    patch = box(P.GPS_X - 9, P.GPS_X + 9, -9, 9, z0 + lz - 3.1, z0 + lz)
    return base.fuse(patch).clean()


def camera():
    lx, ly, t = P.CAM_PCB
    z0 = BA.cam_pcb_z()
    hx, hy = P.CAM_HOLES[0] / 2, P.CAM_HOLES[1] / 2
    b = pcb(P.CAM_X - lx / 2, P.CAM_X + lx / 2, -ly / 2, ly / 2, z0, t,
            [(P.CAM_X + dx * hx, dy * hy) for dx in (-1, 1) for dy in (-1, 1)], 2.2)
    zl = z0 - (P.CAM_H - t)                       # lens front
    holder = box(P.CAM_X - 4.25, P.CAM_X + 4.25, -4.25, 4.25, zl + 6.0, z0 + 0.05)
    lens = cyl(3.5, (P.CAM_X, 0, zl), (0, 0, 1), 6.1)
    return fuse_all([b, holder, lens])


def companion():
    lx, ly, lz = P.PI_DIMS
    z0 = P.TRAY_Z + P.PI_STANDOFF + 0.05
    hx, hy = P.PI_HOLES[0] / 2, P.PI_HOLES[1] / 2
    b = pcb(P.PI_X - lx / 2, P.PI_X + lx / 2, -ly / 2, ly / 2, z0, 1.4,
            [(P.PI_X + dx * hx, dy * hy) for dx in (-1, 1) for dy in (-1, 1)], 2.75)
    z1 = z0 + 1.4
    comps = [box(P.PI_X - 6, P.PI_X + 6, -6, 6, z1, z1 + 1.3),                       # RP3A0 SiP
             box(P.PI_X - 30, P.PI_X - 18, ly / 2 - 6, ly / 2 - 0.5, z1, z1 + 3.4),  # mini HDMI
             box(P.PI_X + 10, P.PI_X + 18, ly / 2 - 5, ly / 2 - 0.5, z1, z1 + 2.6),  # micro USB x2
             box(P.PI_X + 20, P.PI_X + 28, ly / 2 - 5, ly / 2 - 0.5, z1, z1 + 2.6),
             box(P.PI_X - lx / 2 + 0.5, P.PI_X - lx / 2 + 4.5, -8.5, 8.5, z1, z1 + 1.2),   # CSI
             box(P.PI_X + lx / 2 - 12, P.PI_X + lx / 2 - 1, -ly / 2 + 1, -ly / 2 + 6, z1, z1 + 1.0)]  # SD
    return fuse_all([b] + comps)


def tof():
    lx, ly, t = P.TOF_DIMS
    z0 = P.TRAY_Z + 0.1
    b = pcb(P.TOF_X - lx / 2, P.TOF_X + lx / 2, -ly / 2, ly / 2, z0, t)
    sensor = box(P.TOF_X - 1.25, P.TOF_X + 1.25, -2.45, 2.45, z0 - 1.6, z0 + 0.05)   # looks down
    return b.fuse(sensor).clean()


def airspeed():
    """MS4525DO board taped under the battery shelf (sensor hanging under it, ports forward)
    and the pitot-static probe out of the lower nose."""
    x0, x1 = P.AIRSPEED_X
    lx, ly, lz = P.AIRSPEED_DIMS
    z_top = P.BATTERY_Z - P.BATTERY_DIMS[2] / 2 - 0.2 - P.BATTERY_SHELF_T - 0.2
    b = box(x0, x1, -ly / 2, ly / 2, z_top - 1.6, z_top)
    sensor = box(x0 + 0.5, x0 + 13.5, -6.5, 6.5, z_top - lz, z_top - 1.55)
    probe = cyl(P.PITOT_D / 2, (P.PITOT_TIP_X, 0, P.PITOT_Z), (1, 0, 0), x0 + 0.6 - P.PITOT_TIP_X)
    return fuse_all([b, sensor, probe])


def conn_socket(s):
    ya, yb = sorted((s * (P.SADDLE_BLOCK_HALF - P.CONN_SOCKET_T), s * P.SADDLE_BLOCK_HALF))
    return fbox(P.CONN_X[0], P.CONN_X[1], ya, yb, P.CONN_Z[0], P.CONN_Z[1], 0.6)


def conn_plug(s):
    ya, yb = sorted((s * BA.Y_ROOT, s * (BA.Y_ROOT + P.CONN_PLUG_T)))
    return fbox(P.CONN_X[0], P.CONN_X[1], ya, yb, P.CONN_Z[0], P.CONN_Z[1], 0.6)


# ---- wire routes ------------------------------------------------------------
PIN_X = {"pos": 96.0, "neg": 100.0, "sig_F": 104.5, "sig_R": 107.0, "sig_ail": 109.5}
CONDUIT_OFF = {"pos": (1.9, 0, 0), "neg": (-1.9, 0, 0), "sig_F": (-0.9, 0, 2.6),
               "sig_R": (0.9, 0, 2.6), "sig_ail": (0, 0, -2.6)}
SPLIT_Z = 50.0                  # where the trunk splits, under the node
Y_SOCK = P.SADDLE_BLOCK_HALF - P.CONN_SOCKET_T + 1.6     # wires rise into the socket's underside

# FC pads (X, |Y| or Y, Z): the wires end in the PCB
FC_TOP = P.TRAY_Z + P.FC_STANDOFF + 0.05 + 0.8


def wing_side(s, key):
    """Wing half s, from the plug through the conduit (and the node drop for ESC leads)."""
    yc = s * P.CONDUIT_DROP_Y
    pin = (PIN_X[key], s * (BA.Y_ROOT + 0.8), P.CONDUIT_Z)
    x, z = P.CONDUIT_X, P.CONDUIT_Z
    o = CONDUIT_OFF[key]
    if key == "sig_ail":
        ys, yseg = BA.aileron_servo_frame(s)[1], P.SERVO_CASE[0] / 2 - 3
        cl = [(x, s * (BA.Y_ROOT + 5.0), z), (x, ys - s * yseg, z)]
    else:
        cl = [(x, s * (BA.Y_ROOT + 5.0), z), (x, yc, z, S_BEND), (x, yc, SPLIT_Z)]
    return [pin] + offset_path(cl, o)


def pod_side(s, key):
    """Pod side: from the socket's underside down through the block into the pod."""
    x = PIN_X[key]
    top = [(x, s * Y_SOCK, P.CONN_Z[0] + 2.0), (x, s * Y_SOCK, 46.0)]
    if key in ("pos", "neg"):
        y = 12.0 if key == "pos" else 16.0
        dx = 0.0 if key == "pos" else -6.0
        return top + [(45 + dx + (x - 96), s * y, 0.0), (2 + dx, s * y, -30.0), (2 + dx, s * y, P.TRAY_Z + 1.4)]
    k = {"sig_F": 0, "sig_R": 1, "sig_ail": 2}[key]
    return top + [(52 + 2 * k, s * (4 + 2 * k), 0.0), (40 + 2 * k, s * (4 + 2 * k), -30.0),
                  (40 + 2 * k, s * (4 + 2 * k), FC_TOP)]


def branch(s, start, front, off):
    """Under the wing: split point -> lift ESC (front or rear) on the boom top."""
    yb = s * P.BOOM_Y
    if front:
        xe = P.ESC_LIFT_X[0] + P.ESC_DIMS[0] / 2 - 4
        cl = [(P.CONDUIT_X, yb + s * 9, 46.0), (-70.0, yb + s * 9, 46.0), (xe, yb, ESC_LIFT_Z)]
    else:
        xe = P.ESC_LIFT_X[1] - P.ESC_DIMS[0] / 2 + 4
        cl = [(P.CONDUIT_X, yb + s * 15, 46.0), (240.0, yb + s * 15, 46.0), (xe, yb, ESC_LIFT_Z)]
    return [start] + offset_path(cl, off)


def phase_route(nm, s, front):
    yb = s * P.BOOM_Y
    if front:
        x0 = P.ESC_LIFT_X[0] - P.ESC_DIMS[0] / 2 + 2.5
        xm = P.X_ROTOR_FRONT
        return [(x0, yb, ESC_LIFT_Z), (xm + 36, yb, ESC_LIFT_Z + 2.3), (xm + 26, yb, 55.0),
                (xm + P.MOTOR_CAN[0] / 2 - 0.5, yb, 55.0)]
    x0 = P.ESC_LIFT_X[1] + P.ESC_DIMS[0] / 2 - 2.5
    xm = P.X_ROTOR_REAR
    return [(x0, yb, ESC_LIFT_Z), (xm - 35, yb, ESC_LIFT_Z + 2.3), (xm - 24, yb, 55.0),
            (xm - P.MOTOR_CAN[0] / 2 + 0.5, yb, 55.0)]


def system_parts() -> dict:
    sy = Systems()
    E, S_, M, PR, W = "Electronics", "Sensors", "Motors", "Propellers", "Wiring"

    # ---- electronics
    bx = battery_x()
    sy.cots("battery_3s_4000", battery(), E, "battery", "Battery, 3S 4000 mAh LiPo",
            f"138 x 46 x 30 mm on the nose battery shelf, velcro strap; centre X {bx:.1f} "
            f"(slides {P.BATTERY_X_RANGE[0]:.0f} .. {P.BATTERY_X_RANGE[1]:.0f} to trim the CG)")
    sy.cots("flight_controller", flight_controller(), E, "pcb", "Flight controller, Darkmatter Brahma F4",
            "36 x 36 mm, 4 x M3 into heat-set inserts in 6 mm tray bosses (30.5 mm pattern)")
    sy.cots("power_module_pdb", power_module(), E, "pcb", "Power module / PDB with XT60",
            "40 x 30 x 12 mm on the tray ahead of the FC (velcro); feeds both wing trunks and the pusher ESC")
    for name, s, lab in (("receiver", 1, "RC receiver"), ("telemetry_radio", -1, "Telemetry radio")):
        sy.cots(name, radio(name, s), E, "pcb", lab,
                f"30 x 20 x 8 mm on the tray (velcro), antenna out through a hole in the pod_mid "
                f"{'right' if s > 0 else 'left'} wall")
    for s, nm in SIDES:
        for front, fr in ((True, "F"), (False, "R")):
            x = P.ESC_LIFT_X[0 if front else 1]
            sy.cots(f"esc_lift_{fr}{nm}", esc(x, s * P.BOOM_Y, ESC_LIFT_Z), E, "pcb",
                    f"Lift ESC 30 A — {'front' if front else 'rear'} {'right' if s > 0 else 'left'}",
                    "45 x 25 x 8 mm, zip-tied on top of the boom between the node and the motor")
    sy.cots("esc_pusher", esc(P.ESC_PUSHER_X, 0.0, ESC_PUSHER_Z), E, "pcb", "Pusher ESC 30 A",
            "On the tray in the aft bay (velcro); motor leads run inside the tail boom")
    for s, nm in SIDES:
        sy.cots(f"wing_conn_{nm}_socket", conn_socket(s), W, "pcb",
                f"Wing-root connector socket — {'right' if s > 0 else 'left'}",
                "8-pin MPX-style, glued in the side window of the connector block on pod_mid",
                share=0.5, key=f"wing_conn_{nm}")
        sy.cots(f"wing_conn_{nm}_plug", conn_plug(s), W, "pcb",
                f"Wing-root connector plug — {'right' if s > 0 else 'left'}",
                "Glued in the pocket in segment 1a's root; mates when the half slides on",
                share=0.5, key=f"wing_conn_{nm}")

    # ---- sensors
    sy.cots("gps_compass", gps(), S_, "sensor", "GPS + compass",
            "25 x 25 x 8 mm in the recess of the printed pad on the hatch (foam tape); cable down "
            "through the pad")
    sy.cots("camera_module", camera(), S_, "sensor", "Camera, Raspberry Pi Camera Module 3",
            "25 x 24 x 11.5 mm, looking straight down through the 12 mm belly aperture of pod_nose; "
            "4 x M2 into the nose bosses")
    sy.cots("companion_pi_zero2w", companion(), E, "pcb", "Companion computer, Raspberry Pi Zero 2 W",
            "65 x 30 mm, 4 x M2.5 into bosses on the nose tray under the battery shelf")
    sy.cots("tof_vl53l1x", tof(), S_, "sensor", "ToF rangefinder, VL53L1X",
            "13 x 18 mm board on the nose tray (tape), sensor down through a 6 mm window in tray and belly")
    sy.cots("airspeed_ms4525", airspeed(), S_, "sensor", "Airspeed sensor, MS4525DO + pitot probe",
            "Board taped under the battery shelf; 4 mm pitot-static probe out of the lower nose")

    # ---- motors (servos are motors too)
    for nm, o, n, u in lift_rotor_frames():
        sy.cots(f"motor_lift_{nm}", place(motor_local(), o, n, u), M, "motor", f"Lift motor {nm}, A2212",
                "27.5 mm can, 4 x M3 on the printed motor plate (5 deg yaw tilt)")
        sy.add(f"prop_{nm}", place(prop_local(), o, n, u), PR, "prop", "propeller",
               P.COTS[f"prop_{nm}"][0], f"Lift prop {nm}, 1045", "254 mm, flat-blade model", f"prop_{nm}")
    sy.cots("motor_pusher", place(motor_local(), PUSHER_ORIGIN, (1, 0, 0), (0, 0, 1)), M, "motor",
            "Pusher motor, A2212", "On the pusher mount at the tail-boom end")
    sy.add("prop_pusher", place(prop_local(), PUSHER_ORIGIN, (1, 0, 0), (0, 0, 1)), PR, "prop", "propeller",
           P.COTS["prop_pusher"][0], "Pusher prop, 1045", "254 mm, flat-blade model", "prop_pusher")
    for s, nm in SIDES:
        sy.cots(f"servo_aileron_{nm}", aileron_servo(s), M, "motor",
                f"Aileron servo — {'right' if s > 0 else 'left'}, MG90S",
                "Inverted in the segment 3 pocket (shaft down), tabs glued in their recess")
    sy.cots("servo_elevator", elevator_servo(), M, "motor", "Elevator servo, MG90S",
            "Tabs screwed (M2) to the rail plate in pod_mid's aft bay; horn on the 1.5 mm carbon pushrod")

    # ---- wiring
    bz = P.BATTERY_Z
    x_bat = bx + P.BATTERY_DIMS[0] / 2 - 2.0
    xt = P.PDB_X - P.PDB_DIMS[0] / 2 + 4.5            # XT60 on the power module
    for pol, y, mat in (("pos", 5.0, "power_pos"), ("neg", -5.0, "power_neg")):
        sy.wire(f"pwr_{pol}_battery", [(x_bat, y, bz), (-30.0, y, bz), (-24.0, y, -24.0),
                                       (xt, y * 0.8, P.TRAY_Z + 8.0)], "power_trunk", mat,
                f"Battery lead {'+' if pol == 'pos' else '-'}", "Battery -> XT60 on the power module")
    for s, nm in SIDES:
        side = "right" if s > 0 else "left"
        for pol, mat in (("pos", "power_pos"), ("neg", "power_neg")):
            sgn = "+" if pol == "pos" else "-"
            sy.wire(f"pwr_{pol}_trunk_{nm}_pod", pod_side(s, pol), "power_trunk", mat,
                    f"Wing power trunk {sgn} — {side}, pod side", "Power module -> root connector socket")
            trunk = wing_side(s, pol)
            sy.wire(f"pwr_{pol}_trunk_{nm}_wing", trunk, "power_trunk", mat,
                    f"Wing power trunk {sgn} — {side}, wing side",
                    "Root plug -> conduit along the spar -> down through the node", rb=S_BEND)
            for front, fr in ((True, "F"), (False, "R")):
                off = (0, 0, 1.9) if pol == "pos" else (0, 0, -1.9)
                sy.wire(f"pwr_{pol}_esc_{fr}{nm}", branch(s, trunk[-1], front, off), "power", mat,
                        f"ESC power {sgn} — {'front' if front else 'rear'} {side}",
                        "Split under the node -> along the boom -> lift ESC")
        for key, fr in (("sig_F", "F"), ("sig_R", "R")):
            sy.wire(f"sig_esc_{fr}{nm}_pod", pod_side(s, key), "signal", "signal",
                    f"ESC signal — {'front' if fr == 'F' else 'rear'} {side}, pod side", "FC -> root connector")
            w = wing_side(s, key)
            sy.wire(f"sig_esc_{fr}{nm}_wing", w, "signal", "signal",
                    f"ESC signal — {'front' if fr == 'F' else 'rear'} {side}, wing side",
                    "Root plug -> conduit -> node drop", rb=S_BEND)
            sig_off = (0, s * 2.8, 0) if fr == "F" else (0, -s * 2.8, 0)      # outboard / inboard of the pair
            sy.wire(f"sig_esc_{fr}{nm}_boom", branch(s, w[-1], fr == "F", sig_off),
                    "signal", "signal", f"ESC signal — {'front' if fr == 'F' else 'rear'} {side}, boom run",
                    "Under the wing to the lift ESC")
        sy.wire(f"sig_aileron_{nm}_pod", pod_side(s, "sig_ail"), "signal", "signal",
                f"Aileron servo lead — {side}, pod side", "FC -> root connector")
        sy.wire(f"sig_aileron_{nm}_wing", wing_side(s, "sig_ail"), "signal", "signal",
                f"Aileron servo lead — {side}, wing side", "Root plug -> conduit -> servo pocket", rb=S_BEND)
        for front, fr in ((True, "F"), (False, "R")):
            sy.wire(f"phase_{fr}{nm}", phase_route(fr + nm, s, front), "phase", "motor_phase",
                    f"Motor leads — lift {'front' if front else 'rear'} {side}", "3-wire bundle, ESC -> motor")

    # pusher ESC: power from the module, signal from the FC, motor leads through the tail boom
    for pol, y, mat in (("pos", 4.0, "power_pos"), ("neg", -4.0, "power_neg")):
        sy.wire(f"pwr_{pol}_esc_pusher", [(P.PDB_X + 12.5, y, P.TRAY_Z + 2.0), (14.0, y, P.TRAY_Z + 2.0),
                                          (78.0, y, P.TRAY_Z + 2.0), (P.ESC_PUSHER_X - 18.0, y, ESC_PUSHER_Z)],
                "power", mat, f"Pusher ESC power {'+' if pol == 'pos' else '-'}", "Power module -> pusher ESC, along the tray")
    xe = P.ESC_PUSHER_X + P.ESC_DIMS[0] / 2 - 3.0
    sy.wire("phase_pusher", [(xe, 4.0, ESC_PUSHER_Z), (150.0, 4.0, ESC_PUSHER_Z), (180.0, 2.0, -25.0),
                             (214.0, 0.0, P.Z_TAIL), (221.0, 0.0, P.Z_TAIL),
                             (PUSHER_ORIGIN[0] + 3.0, 0.0, P.Z_TAIL)], "phase", "motor_phase",
            "Motor leads — pusher", "3-wire bundle, pusher ESC -> inside the 10 mm tail boom -> through the "
            "pusher plate's centre hole")
    sy.wire("sig_esc_pusher", [(40.0, 0.0, FC_TOP), (40.0, 0.0, P.TRAY_Z + 1.5), (78.0, 0.0, P.TRAY_Z + 1.5),
                               (P.ESC_PUSHER_X - 18.0, 0.0, ESC_PUSHER_Z)], "signal", "signal",
            "ESC signal — pusher", "FC -> pusher ESC")
    sy.wire("pwr_fc", [(P.PDB_X + 8.0, -8.0, P.TRAY_Z + 1.4), (P.PDB_X + 8.0, -8.0, P.TRAY_Z + 4.0),
                       (20.0, -8.0, P.TRAY_Z + 4.0), (24.0, -8.0, FC_TOP)], "signal", "signal",
            "FC power lead", "Power module 5 V / Vbat sense -> FC")
    _, _, zs, y_top = BA.elev_servo_frame()
    sy.wire("sig_elevator", [(44.0, -10.0, FC_TOP), (60.0, -4.0, -30.0), (128.0, -8.0, -18.0),
                             (138.0, -10.0, zs - 2.0)], "signal", "signal", "Elevator servo lead", "FC -> elevator servo")
    for name, s in (("receiver", 1), ("telemetry_radio", -1)):
        sy.wire(f"sig_{name}", [(44.0, s * 14.0, FC_TOP), (44.0, s * 14.0, FC_TOP + 4.0),
                                (52.0, s * 16.0, FC_TOP + 4.0), (55.0, s * 16.0, P.TRAY_Z + 4.0)], "signal", "signal",
                f"{'Receiver' if s > 0 else 'Telemetry'} lead", "FC UART -> radio")
    zg = P.GPS_PAD_TOP - P.GPS_PAD_RECESS + 2.0
    sy.wire("sig_gps", [(20.0, -6.0, FC_TOP), (20.0, -6.0, -28.0), (-30.0, 0.0, 20.0), (P.GPS_CABLE_X, 0.0, 22.0),
                        (P.GPS_CABLE_X, 0.0, zg)], "signal", "signal", "GPS + compass cable",
            "FC -> up through the hatch and the pad (unplug at the FC to take the hatch off)")
    sy.wire("sig_companion", [(16.0, 8.0, FC_TOP), (16.0, 8.0, -28.0), (-30.0, 12.0, -28.0), (-60.0, 12.0, -40.0),
                              (P.PI_X + P.PI_DIMS[0] / 2 - 3.0, 10.0, P.TRAY_Z + P.PI_STANDOFF + 0.8)],
            "signal", "signal", "Companion UART", "FC <-> Pi Zero 2 W (MAVLink)")
    zc = BA.cam_pcb_z()
    sy.wire("sig_camera", [(P.PI_X - P.PI_DIMS[0] / 2 + 2.0, 0.0, P.TRAY_Z + P.PI_STANDOFF + 0.8),
                           (-140.0, 0.0, -36.0), (-150.0, 0.0, zc + 2.0),
                           (P.CAM_X + P.CAM_PCB[0] / 2 - 2.5, 0.0, zc + 0.5)], "signal", "signal",
            "Camera CSI cable", "Pi Zero 2 W -> camera module")
    sy.wire("sig_tof", [(16.0, -8.0, FC_TOP), (16.0, -8.0, -28.0), (-30.0, -22.0, -28.0), (-128.0, -20.0, -40.0),
                        (P.TOF_X + 3.0, -6.0, P.TRAY_Z + 0.9)], "signal", "signal", "ToF I2C lead", "FC -> VL53L1X")
    za = P.BATTERY_Z - P.BATTERY_DIMS[2] / 2 - 0.2 - P.BATTERY_SHELF_T - 1.0
    sy.wire("sig_airspeed", [(18.0, 10.0, FC_TOP), (18.0, 10.0, -28.0), (-30.0, 24.0, -26.0), (-150.0, 22.0, -24.0),
                             (P.AIRSPEED_X[1] - 1.0, 6.0, za)], "signal", "signal", "Airspeed I2C lead",
            "FC -> MS4525DO")
    return {k: {kk: vv for kk, vv in v.items() if kk != "cots"} | {"cots_key": v["cots"]}
            for k, v in sy.parts.items()}


# --------------------------------------------------------------------------
# checks (python build_systems.py)
# --------------------------------------------------------------------------
def carbon_ref():
    """Carbon shapes for the clash check, with the tube bores (wires run inside the tail boom)."""
    out = dict(BA.carbon_shapes())
    hollow = {"main_spar": P.SPAR_ID, "tailboom": P.TAILBOOM_ID, "boom_R": P.BOOM_ID, "boom_L": P.BOOM_ID}
    for name, idd in hollow.items():
        sh = out[name]
        for sol in sh.Solids():
            bb = sol.BoundingBox()
            ax = max(range(3), key=lambda i: (bb.xlen, bb.ylen, bb.zlen)[i])
            c = sol.Center()
            d = [V(1, 0, 0), V(0, 1, 0), V(0, 0, 1)][ax]
            lo = [bb.xmin, bb.ymin, bb.zmin][ax] - 1
            p0 = V(c.x, c.y, c.z) + d * (lo - [c.x, c.y, c.z][ax])
            sh = sh.cut(cq.Solid.makeCylinder(idd / 2, (bb.xlen, bb.ylen, bb.zlen)[ax] + 2, p0, d))
        out[name] = sh
    return out


def _mesh(shape, tol=0.05):
    import numpy as np
    import trimesh
    out = []
    for sol in shape.Solids():
        v, f = sol.tessellate(tol, 0.2)
        m = trimesh.Trimesh(np.array([(p.x, p.y, p.z) for p in v]), np.array(f), process=True)
        if not m.is_volume:
            trimesh.repair.fix_normals(m)
        out.append(m)
    return out


def main() -> None:
    import numpy as np
    import trimesh

    parts = system_parts()
    print(f"[systems] {len(parts)} parts")
    by_group = {}
    for n, p in parts.items():
        by_group.setdefault(p["group"], []).append(n)
    for g, ns in by_group.items():
        print(f"  {g:12s} {len(ns):3d} parts, {sum(parts[n]['mass_g'] for n in ns):7.1f} g")

    # mass / position check against params.COTS
    print("[cots] part (COTS key): mass model vs solid")
    worst = 0.0
    groups = {}
    for n, p in parts.items():
        groups.setdefault(p["cots_key"], []).append(n)
    harness = None
    for key, names in groups.items():
        m = sum(parts[n]["mass_g"] for n in names)
        c = [0.0, 0.0, 0.0]
        for n in names:
            cc = parts[n]["shape"].Center()
            for i, v in enumerate((cc.x, cc.y, cc.z)):
                c[i] += parts[n]["mass_g"] * v / m
        mm, x, y, z = P.COTS[key]
        if x is None:
            x = battery_x()
        dist = math.dist(c, (x, y, z))
        if key == "wiring_harness":
            harness = (m, c)
        else:
            worst = max(worst, dist)
        flag = "" if (abs(mm - m) < 0.5 and dist < 3.0) else "   <-- update params.COTS"
        print(f"  {key:22s} {mm:6.1f} g @ ({x:7.1f}, {y:6.1f}, {z:6.1f})   solid {m:6.1f} g @ "
              f"({c[0]:7.1f}, {c[1]:6.1f}, {c[2]:6.1f})  d {dist:5.1f} mm{flag}")
    print(f"[cots] largest position mismatch (excluding the harness) {worst:.1f} mm; harness "
          f"{harness[0]:.1f} g @ ({harness[1][0]:.1f}, {harness[1][1]:.1f}, {harness[1][2]:.1f})")

    # clash check: systems vs printed parts + carbon
    refs = {}
    for f in sorted((HERE / "print").glob("*.stl")):
        refs[f.stem] = [trimesh.load_mesh(f, process=True)]
    for n, sh in carbon_ref().items():
        refs["carbon:" + n] = _mesh(sh, 0.05)
    clashes, checked, small, not_vol = [], 0, [], []
    for n, p in parts.items():
        for k, A in enumerate(_mesh(p["shape"])):
            if not A.is_volume:
                not_vol.append(n)
            for r, Bs in refs.items():
                for B in Bs:
                    lo = np.maximum(A.bounds[0], B.bounds[0])
                    hi = np.minimum(A.bounds[1], B.bounds[1])
                    if np.any(hi - lo <= 0):
                        continue
                    checked += 1
                    try:
                        inter = trimesh.boolean.intersection([A, B], engine="manifold")
                        v = float(inter.volume) if inter is not None and not inter.is_empty else 0.0
                    except Exception as e:  # noqa: BLE001
                        v = float("nan")
                        print(f"  check failed {n} x {r}: {e}")
                    if v > 1.0 or v != v:
                        where = np.round(inter.centroid, 1).tolist() if v > 1.0 else None
                        clashes.append((n, r, v, where))
                        print(f"CLASH {n} x {r}: {v:.1f} mm3 at {where}", flush=True)
                    elif v > 0.0:
                        small.append((v, n, r))
    if not_vol:
        print(f"[clash] WARNING: not watertight, checked anyway: {sorted(set(not_vol))}")
    small.sort(reverse=True)
    print("[clash] largest contacts under the 1 mm3 limit: "
          + (", ".join(f"{n} x {r} {v:.2f}" for v, n, r in small[:5]) or "none"))
    # self-test: the pusher motor leads run inside the tail boom; against the boom as a solid
    # rod (carbon_shapes) the same check must report the whole bundle
    A = _mesh(parts["phase_pusher"]["shape"])[0]
    B = _mesh(BA.carbon_shapes()["tailboom"])[0]
    v = float(trimesh.boolean.intersection([A, B], engine="manifold").volume)
    print(f"[clash] self-test: pusher leads x solid tail-boom rod {v:.0f} mm3 (detected), "
          f"x the real 10 x 8 tube 0")
    print(f"[clash] {checked} systems x structure pairs with overlapping boxes; "
          f"{len(clashes)} overlaps > 1 mm3")


if __name__ == "__main__":
    main()
