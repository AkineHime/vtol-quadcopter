#!/usr/bin/env python3
"""
export_viewer.py -- export the CoconutQuadplane CAD model for the web build viewer.

    python export_viewer.py [--out DIR]          # default DIR: airframe/viewer

Writes
  <DIR>/model.glb    one mesh node per part, named exactly the part name (mm, Z up,
                     X aft, Y right: the viewer converts to its own frame)
  <DIR>/parts.json   labels, groups, materials, masses, print settings, joints,
                     explode vectors, label anchors and the hatch/wing animations

Reads build_airframe.build_parts() and carbon_shapes(); optionally
build_systems.system_parts() (skipped if the module is missing) and
out/mass_properties.json for materials and masses. Does not modify the model.

View it: cd airframe/viewer && python -m http.server   (then open http://localhost:8000)
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import trimesh

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build_airframe as BA  # noqa: E402
import params as P  # noqa: E402
import shopping  # noqa: E402

TOL, ANG_TOL = 0.3, 0.3          # tessellation: linear (mm) / angular (rad)
SPREAD_MM = 25.0                  # per-part spread from its group centroid at 100% explode
GLB_LIMIT_MB = 12.0

# --------------------------------------------------------------------------
# groups (explode vectors in mm at 100%)
# --------------------------------------------------------------------------
GROUPS = [
    {"id": "wing_L", "label": "Left wing half", "explode": [0, -260, 0]},
    {"id": "wing_R", "label": "Right wing half", "explode": [0, 260, 0]},
    {"id": "pod", "label": "Fuselage pod", "explode": [0, 0, 0]},
    {"id": "hatch", "label": "Hatch", "explode": [0, 0, 140]},
    {"id": "tail", "label": "Tail", "explode": [220, 0, 0]},
]
# systems groups (build_systems.system_parts() "group") = viewer layers sys:<group>
SYSTEM_GROUPS = ["Electronics", "Sensors", "Motors", "Propellers", "Wiring"]
PART_EXTRA = {"pod_nose": [-150, 0, 0], "pod_tail": [130, 0, 0]}
# group label anchors, in order of preference (the viewer uses the first one in view). The
# wing labels point at an outboard spot on the upper skin (WING_LABEL_AT: semi-span fraction,
# chord fraction), which keeps their leaders short; the tail at the stab centre top, the pod
# at the side of the mid section.
GROUP_ANCHOR_PARTS = {"tail": ["stab_centre", "fin_R", "fin_L"], "pod": ["pod_mid", "pod_nose", "pod_tail"]}
WING_LABEL_AT = (0.675, 0.40)
BOOM_EXTRA = (60.0, -40.0)        # booms, pylons, motor pods, legs, feet: [0, +-60, -40]

SIDE = {"L": "left", "R": "right"}
CORNER = {"FR": "front right", "FL": "front left", "RR": "rear right", "RL": "rear left"}

PRINT = {
    "skin": "LW-PLA, 1 perimeter (0.45 mm), 0 top/bottom layers, ~3% gyroid, no supports. "
            "The spar and pin bores print as walls; the 0.9 mm alignment keys print solid.",
    "shell": "{mat}, printed as modelled (0.8 mm wall), shell STL at 0.01 mm tolerance. "
             "Print standing on one end.",
    "solid": "PETG, 3 perimeters, 25% infill.",
    "carbon": "Bought-in carbon, cut to length (not printed).",
    "systems": "Bought-in part (not printed).",
    "wire": "Wire run, cut to length (not printed).",
}

WING_KEYS = ("Within the half the pieces are keyed and glued (CA/epoxy): tube pegs (Ø4.8) on each "
             "outboard end face go into Ø5.3 sockets in the next piece, and the chordwise-split pieces "
             "join with a full-span tongue and groove.")


# --------------------------------------------------------------------------
# static part descriptions (from BUILD_NOTES.md), matched by name
# --------------------------------------------------------------------------
def describe(name: str) -> dict:
    """label / desc / joints / group (and optionally print) for a structure part name.
    Raises KeyError for unknown names, so no part ends up undescribed or ungrouped."""
    m = re.fullmatch(r"wing_([LR])(\d)([ab]?)", name)
    if m:
        s, k, ab = m.groups()
        y0, y1 = P.WING_SEGMENTS[int(k) - 1]
        pos = {"a": " (front)", "b": " (rear)", "": ""}[ab]
        where = {"1": "root", "2": "inboard", "3": "outboard", "4": "tip"}[k]
        desc = (f"LW-PLA skin segment {k} ({where}, Y {y0:.0f}–{y1:.0f} mm) of the {SIDE[s]} wing half, "
                f"SD7037 section.")
        if ab == "a":
            desc += (f" Front piece of the chordwise split at X {P.CHORD_SPLIT_X:.0f} mm: carries the 12 mm "
                     "spar-tube bore, the full-span tongue and the Ø8 wire conduit parallel to the spar.")
        elif ab == "b":
            desc += (" Rear piece of the chordwise split, with the groove for the front piece's tongue"
                     + (" and the 4 mm anti-rotation pin bore." if k in ("1", "2") else "."))
        else:
            desc += " One piece (the chord fits the bed); carries the spar-tube bore up to the tube end at Y 625."
        if k == "1":
            desc += " Its root is notched around the pod's three saddle blocks (spar, pin and connector block)."
            if ab == "a":
                desc += (" The root face has the pocket for the PETG wing latch's sleeve and the pocket for the "
                         "8-pin root-connector plug.")
        if k == "3" and ab == "a":
            desc += (" Holds the MG90S aileron servo, inverted (shaft down), its tabs glued in a 33 mm recess "
                     "2.9 mm into the lower skin.")
        joints = f"Slides onto the half's own 12 mm carbon spar tube"
        joints += " and 4 mm pin" if (ab == "b" and k in ("1", "2")) else ""
        joints += " and is glued. " + WING_KEYS
        if k == "1":
            joints += (" The whole half is removable: it slides onto the pod's 10 mm joiner and clicks on with "
                       "the PETG wing latch (no bolts).")
        return {"label": f"Wing segment {k}{pos} — {SIDE[s]}", "group": f"wing_{s}", "desc": desc,
                "joints": joints}
    m = re.fullmatch(r"elevon_([LR])(\d)", name)
    if m:
        s, k = m.groups()
        part = "inboard" if k == "1" else "outboard"
        y0, y1 = (P.ELEVON_Y[0], P.ELEVON_SPLIT) if k == "1" else (P.ELEVON_SPLIT, P.ELEVON_Y[1])
        return {"label": f"Aileron, {part} piece — {SIDE[s]}", "group": f"wing_{s}",
                "desc": f"25% chord aileron (roll only, Y {y0:.0f}–{y1:.0f} mm), two printed pieces per side. "
                        "Driven by the MG90S servo in wing segment 3a. Comes off with its wing half.",
                "joints": "Tape or CA hinges on the wing; the two pieces are joined by one straight 2 mm "
                          "carbon rod parallel to the hinge."}
    m = re.fullmatch(r"boom_node_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Boom node — {SIDE[s]}", "group": f"wing_{s}",
                "desc": "PETG airfoil rib at Y ±290–302 with a 60 mm clamp ring under it: the VTOL boom "
                        "loads go straight into the spar, not through the printed skin. The Ø8 wire conduit "
                        "runs through the rib and a vertical Ø8 bore drops the ESC wiring to the underside.",
                "joints": "Slides onto the half's spar tube and pin between segments 2 and 3, keyed by solid "
                          "PETG pegs into segment 3 and sockets for segment 2's pegs, glued. The 16 mm boom "
                          "is glued into its ring; the rear pylon's peg locates in its underside."}
    m = re.fullmatch(r"boom_pylon_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Rear boom pylon — {SIDE[s]}", "group": f"wing_{s}",
                "desc": "PETG brace between the VTOL boom and the wing near the trailing edge.",
                "joints": "A Ø4 × 3 mm peg on its top locates it in the node underside, glued; the boom is "
                          "glued through its collar."}
    m = re.fullmatch(r"wing_latch_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Wing latch — {SIDE[s]}", "group": f"wing_{s}",
                "desc": "PETG cantilever snap that holds the wing half on the pod: a 22 mm sleeve on the spar "
                        "tube's root end with a 14 mm arm (6 × 1.6 mm) whose barb (1.2 mm, 30° lead-in, 90° "
                        "retaining face, strain 1.47%) catches the inside of the pod_mid spar block's side wall. "
                        "To remove the half: press the barb down through the release slot in the block top "
                        "with a pen tip, then slide the half 80 mm outboard off the joiner. The other half "
                        "stays latched.",
                "joints": "Sleeve slides over the spar tube's root end into its pocket in segment 1a (arm up, "
                          "barb inboard), glued to both. The barb clicks through a 6.5 × 3.3 mm window in the "
                          "spar block; 7 × 10 mm release slot in the block top.",
                "print": "PETG, 3 perimeters, 25% infill. Print standing on the outboard end (sleeve "
                         "vertical), no supports; only the barb's 1.2 mm ledge overhangs. If an arm cracks, "
                         "print it on its side with support under the arm."}
    m = re.fullmatch(r"fin_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Fin — {SIDE[s]}", "group": "tail",
                "desc": "One of the twin fins (170 cm² each, NACA 0009) standing on the stab tip, with a "
                        "solid snap tab on its root.",
                "joints": "Clicks into the stab tip: the tab slides into a slot in the tip (CLEAR fit) until "
                          "a detent ridge (R 1 mm, 0.55 mm proud) clicks into a recess in the slot roof. "
                          "Glue optional.",
                "print": PRINT["skin"] + " Print root-down with a 100% infill height-range modifier for the "
                                         "first 3.5 mm, so the snap tab prints solid."}
    if name in ("pod_nose", "pod_mid", "pod_tail"):
        return {
            "pod_nose": {"label": "Pod nose section", "group": "pod",
                         "desc": "LW-PLA nose. Inside: the battery shelf high on the pod axis (1.2 mm, 2 "
                                 "velcro-strap slots; the pack slides on it to set the CG), 4 camera-module "
                                 "bosses (M2) around a Ø12 belly aperture (the camera looks straight down), "
                                 "4 Pi Zero 2 W bosses (M2.5) on the nose tray, a Ø6 ToF window through tray "
                                 "and belly, and a Ø4.5 pitot hole in the lower nose.",
                         "joints": "Clicks onto pod_mid's front 16 mm sleeve lip: 3 PLA snap hooks (right, "
                                   "left, bottom) catch in 8.5 × 3.4 mm windows in its wall. Release: press "
                                   "the 3 barbs in through their windows and pull apart. No screws, no glue."},
            "pod_mid": {"label": "Pod mid section", "group": "pod",
                        "desc": "PLA centre section. Carries both 16 mm sleeve lips with 3 snap hooks each; "
                                "the three hollow wing saddle blocks (spar block with the joiner bore, latch "
                                "window and release slot; pin block; connector block with the two "
                                "root-connector socket windows); the electronics tray on 8 posts with 4 FC "
                                "bosses (Ø7 × 6, M3 heat-set inserts, 30.5 mm pattern); the elevator-servo "
                                "rail plate in the aft bay; and antenna holes (Ø2.0 right, Ø3.3 left).",
                        "joints": "Nose and tail cone click onto its lips (3 PLA hooks per joint, cut free "
                                  "from the lip by 1 mm slots). The 10 mm carbon joiner is glued through its "
                                  "spar block; each wing half slides onto the joiner and its PETG latch "
                                  "clicks into the spar block.",
                        "print": "PLA, printed as modelled (0.8 mm wall), shell STL at 0.01 mm tolerance. "
                                 "Print standing on one end; the hook arms then bend across the layers "
                                 "(strain kept at 0.78%)."},
            "pod_tail": {"label": "Pod tail cone", "group": "pod",
                         "desc": "LW-PLA tail cone with the socket for the 10 mm carbon tail boom; the pusher "
                                 "motor leads enter the boom's open front end in the socket.",
                         "joints": "Clicks onto pod_mid's aft sleeve lip (3 PLA snap hooks into windows in "
                                   "its wall; press the barbs in to release). The tail boom plugs into its "
                                   "socket."},
        }[name]
    if name == "hatch":
        return {"label": "Top hatch", "group": "hatch",
                "desc": "LW-PLA hatch ahead of the wing (X −165…0 mm). Carries the GPS + compass on a printed "
                        "pad (29.5 mm square, flat top, 0.8 mm locating recess, Ø5 cable hole). Battery and "
                        "flight controller are reachable without removing the wing.",
                "joints": "A front tongue under the nose skin plus 2 magnets (5 × 2 mm) on ledge blocks at the "
                          "rear corners. Unplug the GPS cable at the FC to take the hatch off."}
    if name == "stab_centre":
        return {"label": "Stabiliser centre", "group": "tail",
                "desc": "H-stab centre with a keel that slides over the 10 mm tail boom; −1.79° design "
                        "incidence.",
                "joints": "Clamped on the boom with a shim to trim the incidence (about −1.5° to −3.5°), "
                          "then glued; the 4 mm stab rod carries the tips."}
    m = re.fullmatch(r"stab_tip_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Stabiliser tip — {SIDE[s]}", "group": "tail",
                "desc": "Outer stab panel on the 4 mm carbon rod. Carries the fin: a slot for the fin's tab "
                        "with a detent recess in its roof, 1.6 mm of skin left above and below.",
                "joints": "Slides on the 4 mm stab rod and is glued to the centre piece; the fin clicks "
                          "into its slot."}
    m = re.fullmatch(r"elevator_(centre|tip)_([LR])", name)
    if m:
        w, s = m.groups()
        return {"label": f"Elevator, {w} piece — {SIDE[s]}", "group": "tail",
                "desc": "Aft 30% of the stab, hinged 88 mm aft of the stab leading edge, in 4 pieces "
                        "split at the tips and around the boom." +
                        (" The tip piece ends 1 mm short of the fin." if w == "tip" else ""),
                "joints": "2 mm carbon joiner rod through all 4 pieces, tape or CA hinge; driven by the MG90S "
                          "servo in the pod's aft bay through a 1.5 mm carbon pushrod and a horn + clevis."}
    m = re.fullmatch(r"motor_pod_([FR][LR])", name)
    if m:
        c = m.group(1)
        spin = "CCW" if c in ("FR", "RL") else "CW"
        return {"label": f"Motor pod — {CORNER[c]}", "group": f"wing_{c[1]}",
                "desc": f"PETG sleeve on the boom end with the A2212 motor plate tilted 5° tangentially "
                        f"for yaw authority, a leg socket and an ESC tie slot. {spin} prop.",
                "joints": "Glued on the boom end (check the tilt against the part name first); the motor "
                          "is screwed on with 4 × M3; the 6 mm carbon leg plugs into its socket."}
    m = re.fullmatch(r"foot_([FR][LR])", name)
    if m:
        c = m.group(1)
        return {"label": f"Landing foot — {CORNER[c]}", "group": f"wing_{c[1]}",
                "desc": "Printed PETG foot on the end of the 6 mm carbon landing leg.",
                "joints": "Push fit on the leg end, glued."}
    if name == "pusher_mount":
        return {"label": "Pusher motor mount", "group": "tail",
                "desc": "PETG sleeve and motor plate on the aft end of the tail boom for the pusher motor; "
                        "the motor leads come out of the boom through the plate's centre hole.",
                "joints": "Glued on the tail-boom end (the bore runs through); motor on 4 × M3."}
    # carbon
    m = re.fullmatch(r"main_spar_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Spar tube — {SIDE[s]} (12 mm carbon)", "group": f"wing_{s}",
                "desc": f"12 × 10 mm carbon tube, {P.SPAR_HALF_LEN:.1f} mm, at 26% chord from the root face to "
                        f"Y {P.SPAR_TIP_Y:.0f}: the {SIDE[s]} half's own spar. Carries the wing bending and, "
                        "through the node, the VTOL boom loads. The pod's 10 mm joiner slides 80 mm into its "
                        "root end.",
                "joints": "Segments, node and latch sleeve are glued on; it ends flush with the root face. "
                          "Slides over the joiner when the half is fitted, so it comes off with its half."}
    m = re.fullmatch(r"wing_pin_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"Anti-rotation pin — {SIDE[s]} (4 mm carbon)", "group": f"wing_{s}",
                "desc": f"4 mm carbon rod, {P.PIN_LEN_EACH:.1f} mm, through segments 1b, 2b and the node. It "
                        "sticks out 6 mm from the root face into the pod's pin block (Ø4.5 bore), so the half "
                        "cannot rotate on the joiner.",
                "joints": "Glued in the half's pin bores; slides in and out of the pin block with the half."}
    if name == "spar_joiner":
        return {"label": "Spar joiner (10 mm carbon)", "group": "pod",
                "desc": f"Solid 10 mm carbon rod, {P.JOINER_LEN:.1f} mm, across the pod's spar block. It runs "
                        "80 mm into each half's spar tube and carries the wing bending across the pod (a "
                        "10 × 8 tube would save ~14 g).",
                "joints": "Glued at its centre in the spar block's 2 mm ring (epoxy). Sanded to a sliding fit "
                          "in the spar tubes, so either wing half slides off on its own."}
    m = re.fullmatch(r"boom_([LR])", name)
    if m:
        s = m.group(1)
        return {"label": f"VTOL boom — {SIDE[s]} (16 mm carbon)", "group": f"wing_{s}",
                "desc": f"{P.BOOM_X[1] - P.BOOM_X[0]:.0f} mm, 16/14 mm carbon tube carrying the front and rear "
                        "lift motors; the two lift ESCs are zip-tied on top of it.",
                "joints": "Glued in the boom-node ring and the rear pylon; motor pods glued on the ends."}
    m = re.fullmatch(r"leg_(-?1)_(-?\d+)", name)
    if m:
        s = "R" if m.group(1) == "1" else "L"
        fr = "front" if int(m.group(2)) < P.X_CG_TARGET else "rear"
        return {"label": f"Landing leg — {fr} {SIDE[s]} (6 mm carbon)", "group": f"wing_{s}",
                "desc": f"6 mm carbon rod, {P.LEG_LEN:.0f} mm nominal. Open item: only ~214.5 mm fits "
                        "between the motor pod socket and the ground; cut to length.",
                "joints": "Push fit into the motor pod's leg socket, glued; printed foot glued on the end."}
    if name == "tailboom":
        return {"label": "Tail boom (10 mm carbon)", "group": "tail",
                "desc": f"10/8 mm carbon tube, {P.TAILBOOM_X[1] - P.TAILBOOM_X[0]:.0f} mm, from the pod tail "
                        "cone to the pusher mount; carries the stab and fins. The pusher motor leads run "
                        "inside it.",
                "joints": "Plugs into the pod's tail socket, glued; stab centre and pusher mount slide on."}
    if name == "stab_spar":
        return {"label": "Stab rod (4 mm carbon)", "group": "tail",
                "desc": "4 mm rod at 30% stab chord joining the stab centre and tips.",
                "joints": "Through the stab centre and both tips, glued."}
    raise KeyError(f"export_viewer.describe: no description for part {name!r}")


# carbon shape name -> (mass_properties.json carbon row, divisor)
CARBON_MASS = {"main_spar_L": ("main_spar", 2), "main_spar_R": ("main_spar", 2),
               "wing_pin_L": ("wing_pins", 2), "wing_pin_R": ("wing_pins", 2),
               "spar_joiner": ("spar_joiner", 1),
               "boom_L": ("booms", 2), "boom_R": ("booms", 2), "tailboom": ("tailboom", 1),
               "stab_spar": ("stab_spar", 1)}
# carbon_shapes() compounds holding one solid per wing half: split them per side
CARBON_SPLIT = {"main_spar": "main_spar_{}", "wing_pins": "wing_pin_{}"}

# systems parts that sit in a wing half and detach with it (the pod halves of the wing trunks and
# signal leads, and the root-connector sockets, stay on the pod)
WING_SYSTEMS = [r"(?:esc_lift|motor_lift|prop)_[FR]([LR])", r"servo_aileron_([LR])", r"wing_conn_([LR])_plug",
                r"pwr_(?:pos|neg)_trunk_([LR])_wing", r"pwr_(?:pos|neg)_esc_[FR]([LR])",
                r"sig_esc_[FR]([LR])_(?:wing|boom)", r"sig_aileron_([LR])_wing", r"phase_[FR]([LR])"]


def wing_side_of_system(name: str):
    for pat in WING_SYSTEMS:
        m = re.fullmatch(pat, name)
        if m:
            return m.group(1)
    return None


def side_sign(name: str) -> int:
    m = re.search(r"_([LR])$|_[FR]([LR])$|^leg_(-?1)_", name)
    if not m:
        return 0
    v = next(g for g in m.groups() if g)
    return {"L": -1, "R": 1, "-1": -1, "1": 1}[v]


def is_boom_part(name: str) -> bool:
    return bool(re.match(r"(boom_[LR]$|boom_pylon_|motor_pod_|foot_|leg_)", name))


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------
def tessellate(shape) -> trimesh.Trimesh:
    verts, tris = shape.tessellate(TOL, ANG_TOL)
    v = np.array([(p.x, p.y, p.z) for p in verts], dtype=np.float64)
    f = np.array(tris, dtype=np.int64).reshape(-1, 3)
    # process=False: keep per-face vertices so normals stay sharp at CAD face edges
    return trimesh.Trimesh(vertices=v, faces=f, process=False)


def ray_first_hit(mesh: trimesh.Trimesh, origin, direction):
    """Moller-Trumbore against all triangles: (point, face normal) of the nearest hit or None."""
    tri = mesh.triangles
    o, d = np.asarray(origin, float), np.asarray(direction, float)
    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    h = np.cross(d, e2)
    a = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(a) > 1e-12
    inv = np.zeros_like(a)
    inv[ok] = 1.0 / a[ok]
    s = o - tri[:, 0]
    u = inv * np.einsum("ij,ij->i", s, h)
    q = np.cross(s, e1)
    v = inv * (q @ d)
    t = inv * np.einsum("ij,ij->i", e2, q)
    hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-6)
    if not hit.any():
        return None
    i = np.where(hit)[0][np.argmin(t[hit])]
    n = mesh.face_normals[i]
    if np.dot(n, d) > 0:
        n = -n
    return o + d * t[i], n


def anchor_for(mesh: trimesh.Trimesh, group: str, name: str):
    """A point on the part's outer surface near its visual centre, for label arrows:
    a ray from outside towards the bbox centre (direction depends on where the part is
    usually seen), else the vertex closest to the bbox centre."""
    lo, hi = mesh.bounds
    c = (lo + hi) / 2
    ext = hi - lo
    big = float(np.linalg.norm(ext)) + 50
    side = -1 if c[1] < -1 else 1
    # d = ray travel direction. The viewer's default camera looks from the front left and
    # above, so pod parts take their anchor on the left (-Y) side; fins/feet/legs on their
    # outboard face; everything else on top.
    if group == "pod" or name.startswith("pod_"):
        dirs = [(0, 1, 0), (0, 0, -1), (1, 0, 0)]
    elif name.startswith(("fin_", "foot_", "leg_")):
        dirs = [(0, -side, 0), (0, 0, -1), (1, 0, 0)]
    else:
        dirs = [(0, 0, -1), (0, -side, 0), (1, 0, 0), (0, 0, 1)]
    grid = np.linspace(-0.4, 0.4, 9)
    for d in dirs:
        d = np.array(d, float)
        ax = [i for i in range(3) if d[i] == 0]          # the two axes across the ray
        best = None
        # centre ray first, then a grid around it: keep the hit closest to the centre line
        offs = sorted(((a, b) for a in grid for b in grid), key=lambda t: t[0] ** 2 + t[1] ** 2)
        for a, b in offs:
            o = c - d * big
            o[ax[0]] += a * ext[ax[0]]
            o[ax[1]] += b * ext[ax[1]]
            r = ray_first_hit(mesh, o, d)
            if r is not None:
                best = r
                break
        if best is not None:
            p, n = best
            return [round(float(x), 2) for x in p + n * 0.5]
    i = int(np.argmin(np.linalg.norm(mesh.vertices - c, axis=1)))
    return [round(float(x), 2) for x in mesh.vertices[i]]


def r3(v):
    return [round(float(x), 1) for x in v]


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def load_systems() -> dict:
    try:
        import build_systems  # noqa: PLC0415
    except ModuleNotFoundError as e:
        if e.name != "build_systems":
            raise
        print("[systems] build_systems.py not found: skipping the systems layer")
        return {}
    parts = build_systems.system_parts()
    print(f"[systems] {len(parts)} parts from build_systems.system_parts()")
    return parts


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--out", type=Path, default=HERE / "viewer", help="output directory")
    args = ap.parse_args(argv)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    mp_path = HERE / "out" / "mass_properties.json"
    mp = json.loads(mp_path.read_text()) if mp_path.exists() else {"configs": [{}]}
    cfg = mp["configs"][0]
    rows = {r["part"]: r for r in cfg.get("parts", [])}

    print("[build] build_parts() ...", flush=True)
    airframe = BA.build_parts()
    carbon = BA.carbon_shapes()
    systems = load_systems()

    entries = []      # (name, layer, info-dict, mesh)
    for name, info in airframe.items():
        entries.append((name, "airframe", info, tessellate(info["shape"])))
    for name, sh in carbon.items():
        if name in CARBON_SPLIT:          # one solid per wing half -> one part per side
            for sol in sh.Solids():
                nm = CARBON_SPLIT[name].format("R" if sol.Center().y > 0 else "L")
                entries.append((nm, "carbon", {"shape": sol, "kind": "carbon"}, tessellate(sol)))
            continue
        entries.append((name, "carbon", {"shape": sh, "kind": "carbon"}, tessellate(sh)))
    for name, info in systems.items():
        entries.append((name, "systems", info, tessellate(info["shape"])))
    print(f"[mesh] {len(entries)} parts, {sum(len(e[3].faces) for e in entries):,} triangles")

    # ---- per-part records
    parts = []
    for name, layer, info, mesh in entries:
        if layer == "systems":            # build_systems.system_parts() carries its own text
            d = {"label": info.get("label"), "group": info.get("group"), "desc": info.get("desc"),
                 "joints": info.get("joints", "")}
            if d["group"] not in SYSTEM_GROUPS or not d["label"] or not d["desc"]:
                raise ValueError(f"systems part {name!r}: missing label/desc or unknown group {d['group']!r}")
        else:
            d = describe(name)
        kind = info.get("kind", "solid")
        if layer == "airframe":
            row = rows.get(name, {})
            mat = row.get("material") or BA.MATERIAL.get(kind, ("PLA",))[0]
            if name in P.POD_MATERIAL_LIGHT:
                mat = P.POD_MATERIAL_LIGHT[name]
            mass = row.get("mass_g")
            if mass is None:
                mass = round(BA.part_mass(info, 0, name)[0], 1)
            prn = d.get("print") or PRINT.get(kind, "").format(mat=mat)
        elif layer == "carbon":
            mat = "CF"
            if name in CARBON_MASS:
                key, div = CARBON_MASS[name]
                mass = round(rows.get(key, {}).get("mass_g", 0.0) / div, 1)
            elif name.startswith("leg_"):
                mass = round(rows.get("legs", {}).get("mass_g", 0.0) / 4, 1)
            else:
                mass = None
            prn = PRINT["carbon"]
        else:
            mat = info.get("material", "")
            mass = info.get("mass_g")
            prn = PRINT["wire" if kind == "wire" else "systems"]
        lo, hi = mesh.bounds
        parts.append({
            "name": name, "label": d["label"], "group": d["group"], "layer": layer, "kind": kind,
            "material": mat, "mass_g": None if mass is None else round(float(mass), 1),
            "dims_mm": r3(hi - lo), "print": prn, "joints": d["joints"], "desc": d["desc"],
            "_centre": (lo + hi) / 2,
        })

    # ---- groups
    groups = [dict(g) for g in GROUPS] + [{"id": g, "label": g, "explode": [0, 0, 0]} for g in SYSTEM_GROUPS]
    known = {g["id"] for g in groups}
    stray = sorted(p["name"] for p in parts if p["group"] not in known)
    if stray:
        raise ValueError(f"parts without a known group: {stray}")
    gvec = {g["id"]: np.array(g["explode"], float) for g in groups}

    # ---- explode vectors (airframe + carbon), then systems follow their nearest structure part
    structure = [p for p in parts if p["layer"] != "systems"]
    gcent = {}
    for gid in gvec:
        cs = [p["_centre"] for p in structure if p["group"] == gid]
        if cs:
            gcent[gid] = np.mean(cs, axis=0)
    for p in structure:
        v = gvec[p["group"]].copy()
        v += np.array(PART_EXTRA.get(p["name"], [0, 0, 0]), float)
        if is_boom_part(p["name"]):
            v += np.array([0, side_sign(p["name"]) * BOOM_EXTRA[0], BOOM_EXTRA[1]])
        off = p["_centre"] - gcent[p["group"]]
        n = np.linalg.norm(off)
        if n > 1e-6:
            v += off / n * SPREAD_MM
        p["explode"] = r3(v)
    carried = {}       # systems part -> structure part it rides with
    for gid in {p["group"] for p in parts if p["layer"] == "systems"} - set(gcent):
        gcent[gid] = np.mean([p["_centre"] for p in parts if p["group"] == gid], axis=0)
    for p in parts:
        if p["layer"] != "systems":
            continue
        # host: nearest structure part in the same wing half for parts that detach with a half,
        # else the nearest structure part outside the wing halves
        ws = wing_side_of_system(p["name"])
        pool = [s for s in structure
                if (s["group"] == f"wing_{ws}" if ws else s["group"] not in ("wing_L", "wing_R"))]
        best = min(pool, key=lambda s: np.linalg.norm(s["_centre"] - p["_centre"]))
        carried[p["name"]] = best
        v = np.array(best["explode"], float)
        if p["group"] in gcent:
            off = p["_centre"] - gcent[p["group"]]
            n = np.linalg.norm(off)
            if n > 1e-6:
                v += off / n * 10.0
        p["explode"] = r3(v)

    # ---- anchors
    mesh_by = {e[0]: e[3] for e in entries}
    for p in parts:
        p["anchor"] = anchor_for(mesh_by[p["name"]], p["group"], p["name"])

    # ---- animations
    hatch = mesh_by.get("hatch")
    anims = {}
    if hatch is not None:
        hx0 = P.HATCH_X[0]
        vv = hatch.vertices
        sel = vv[(vv[:, 0] >= hx0 - 0.5) & (vv[:, 0] <= hx0 + 4)]
        zp = float(sel[:, 2].max()) if len(sel) else float(vv[:, 2].max())
        anims["hatch"] = {"part": "hatch",
                          "parts": ["hatch"] + [n for n, s in carried.items() if s["name"] == "hatch"],
                          "pivot": [hx0, 0.0, round(zp, 1)], "axis": [0, 1, 0], "angle_deg": -100}
    for s, sgn in (("L", -1), ("R", 1)):
        gid = f"wing_{s}"
        names = [p["name"] for p in structure if p["group"] == gid]
        names += [p["name"] for p in parts if p["layer"] == "systems" and wing_side_of_system(p["name"]) == s]
        anims[gid] = {"parts": names, "translate": [0, sgn * 260, 0]}

    # ---- group label anchors: candidate parts in order of preference. The viewer labels the
    # first candidate whose anchor is not hidden behind other parts. Large parts (>= 50% of the
    # largest bbox volume) nearest the group centroid first, so a wing label points at mid-span
    # rather than at the root, then the rest by size.
    by_name = {p["name"]: p for p in parts}
    wing_first = {}
    for s, sgn in (("L", -1), ("R", 1)):
        y = sgn * WING_LABEL_AT[0] * P.SPAN / 2
        x = BA.w_xle(y) + WING_LABEL_AT[1] * BA.w_chord(y)
        best = None
        for p in parts:
            if p["group"] == f"wing_{s}" and re.fullmatch(rf"wing_{s}\d[ab]?", p["name"]):
                r = ray_first_hit(mesh_by[p["name"]], (x, y, 500.0), (0.0, 0.0, -1.0))
                if r is not None and (best is None or r[0][2] > best[1][0][2]):
                    best = (p, r)
        if best:
            p, (pt, n) = best
            p["anchor"] = [round(float(v), 2) for v in pt + n * 0.5]
            wing_first[f"wing_{s}"] = [p["name"]]
    for g in groups:
        members = [p for p in parts if p["group"] == g["id"]]
        if not members:
            continue
        vol = {p["name"]: float(np.prod(np.maximum(p["dims_mm"], 1.0))) for p in members}
        vmax = max(vol.values())
        cen = np.mean([p["_centre"] for p in members], axis=0)
        big = sorted((p for p in members if vol[p["name"]] >= 0.5 * vmax),
                     key=lambda p: np.linalg.norm(p["_centre"] - cen))
        rest = sorted((p for p in members if vol[p["name"]] < 0.5 * vmax), key=lambda p: -vol[p["name"]])
        auto = [p["name"] for p in big + rest]
        pref = [n for n in wing_first.get(g["id"], GROUP_ANCHOR_PARTS.get(g["id"], [])) if n in by_name]
        g["anchor_parts"] = (pref + [n for n in auto if n not in pref])[:4]

    for p in parts:
        del p["_centre"]

    meta = {"title": "CoconutQuadplane", "config": cfg.get("config", ""),
            "mass_g": cfg.get("total_g"), "cg_pct_mac": cfg.get("cg_pct_mac"),
            "printed_g": cfg.get("printed_g"), "carbon_g": cfg.get("carbon_g"),
            "cots_g": cfg.get("cots_g"), "cg_mm": cfg.get("cg_build_mm"),
            "units": "mm", "up": "z"}
    used = {p["group"] for p in parts}
    doc = {"meta": meta, "groups": [g for g in groups if g["id"] in used],
           "parts": parts, "animations": anims}
    shopping.attach(doc)                  # shopping list + per-part "buy" keys
    (out / "parts.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")

    # ---- GLB: one node per part, named exactly the part name
    scene = trimesh.Scene()
    for name, _, _, mesh in entries:
        scene.add_geometry(mesh, node_name=name, geom_name=name)
    glb = trimesh.exchange.gltf.export_glb(scene, include_normals=False)
    (out / "model.glb").write_bytes(glb)

    mb = len(glb) / 1e6
    layers = {}
    for p in parts:
        layers[p["layer"]] = layers.get(p["layer"], 0) + 1
    print(f"[parts] {len(parts)} parts ({', '.join(f'{k} {v}' for k, v in layers.items())}), "
          f"{len(doc['groups'])} groups")
    per_group = {}
    for p in parts:
        per_group[p["group"]] = per_group.get(p["group"], 0) + 1
    print("[groups] " + ", ".join(f"{g['id']} {per_group[g['id']]}" for g in doc["groups"]))
    for gid in ("wing_L", "wing_R"):
        print(f"[anim] {gid}: {len(anims[gid]['parts'])} parts detach")
    print(f"[meta] total {meta['mass_g']} g, printed {meta['printed_g']} g, CG {meta['cg_pct_mac']}% MAC")
    print(f"[glb] {out / 'model.glb'}: {mb:.2f} MB" + ("  WARNING: over the 12 MB budget" if mb > GLB_LIMIT_MB else ""))
    print(f"[json] {out / 'parts.json'}")


if __name__ == "__main__":
    main()
