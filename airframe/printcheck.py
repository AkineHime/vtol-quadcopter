"""Printability checks for airframe/print/*.stl (assembly coordinates, mm).

per part : watertight / winding / one body / positive volume, bed fit,
           local wall thickness (inward ray from sampled surface points)
pairs    : overlapping volume between parts (clashes), via manifold booleans
usage: python printcheck.py [out.json]   (run after build_airframe.py; needs trimesh + manifold3d)"""
import itertools
import json
import sys
from pathlib import Path

import numpy as np
import trimesh

AF = Path(__file__).resolve().parent          # the airframe folder (print/, out/)
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None
BED = sorted((220.0, 220.0, 250.0))
# minimum printable thickness by build style (see BUILD_NOTES.md "Print settings")
MIN_T = {"skin": 0.45,     # one 0.45 mm perimeter: anything thinner is dropped by the slicer
         "shell": 0.76,    # modelled 0.8 mm shell = 2 perimeters at 0.4 (5% tolerance)
         "solid": 1.2}     # PETG, 3 perimeters
N_SAMPLES = 6000
rng = np.random.default_rng(1)

kinds = {}
mp = json.loads((AF / "out" / "mass_properties.json").read_text())
for row in mp["configs"][0]["parts"]:
    kinds[row["part"]] = row["kind"]


def thickness(m: trimesh.Trimesh):
    pts, fi = trimesh.sample.sample_surface(m, N_SAMPLES, seed=1)
    n = m.face_normals[fi]
    origins = pts - n * 1e-4
    loc, ray_i, _ = m.ray.intersects_location(origins, -n, multiple_hits=False)
    t = np.full(len(pts), np.nan)
    t[ray_i] = np.linalg.norm(loc - origins[ray_i], axis=1)
    return pts, t


def bed_fit(m):
    ext = sorted(m.extents)
    if all(a <= b for a, b in zip(ext, BED)):
        return True, [round(v) for v in m.extents], "as modelled"
    obb = sorted(m.bounding_box_oriented.primitive.extents)
    return all(a <= b for a, b in zip(obb, BED)), [round(v) for v in obb], "rotated to its tightest box"


report, meshes = {}, {}
for f in sorted((AF / "print").glob("*.stl")):
    name = f.stem
    m = trimesh.load_mesh(f, process=True)
    meshes[name] = m
    kind = kinds.get(name, "?")
    bodies = m.split(only_watertight=False)
    pts, t = thickness(m)
    ok_t = t[~np.isnan(t)]
    lim = MIN_T.get(kind, 0.8)
    thin = ok_t < lim
    fit, dims, how = bed_fit(m)
    worst = pts[~np.isnan(t)][thin]
    report[name] = {
        "kind": kind,
        "watertight": bool(m.is_watertight), "winding_ok": bool(m.is_winding_consistent),
        "bodies": len(bodies), "volume_cm3": round(m.volume / 1000, 1),
        "bed_fit": fit, "dims_mm": dims, "fit_how": how,
        "t_min": round(float(ok_t.min()), 2) if len(ok_t) else None,
        "t_p01": round(float(np.percentile(ok_t, 1)), 2) if len(ok_t) else None,
        "t_med": round(float(np.median(ok_t)), 2) if len(ok_t) else None,
        "limit": lim,
        "thin_area_pct": round(100 * float(thin.mean()), 2) if len(ok_t) else None,
        "thin_where": np.round(worst.mean(axis=0), 1).tolist() if len(worst) else None,
    }
    r = report[name]
    flags = []
    if not (r["watertight"] and r["winding_ok"]):
        flags.append("NOT WATERTIGHT")
    if r["bodies"] > 1:
        flags.append(f"{r['bodies']} bodies")
    if not fit:
        flags.append("does not fit bed")
    if r["thin_area_pct"] and r["thin_area_pct"] > 0.5:
        flags.append(f"{r['thin_area_pct']}% below {lim} mm")
    r["flags"] = flags
    print(f"{name:18s} {kind:5s} tmin {r['t_min']:>5} p01 {r['t_p01']:>5} med {r['t_med']:>6}  "
          f"{'OK' if not flags else '; '.join(flags)}", flush=True)

# clashes: intersecting volume between parts whose boxes overlap
clashes = []
names = list(meshes)
for a, b in itertools.combinations(names, 2):
    A, B = meshes[a], meshes[b]
    lo = np.maximum(A.bounds[0], B.bounds[0]); hi = np.minimum(A.bounds[1], B.bounds[1])
    if np.any(hi - lo <= 0):
        continue
    try:
        inter = trimesh.boolean.intersection([A, B], engine="manifold")
        v = float(inter.volume) if inter is not None and not inter.is_empty else 0.0
    except Exception as e:  # noqa: BLE001
        v = float("nan")
        print(f"  clash check failed {a} x {b}: {e}")
    if v > 1.0 or v != v:
        clashes.append({"a": a, "b": b, "overlap_mm3": round(v, 1),
                        "where": np.round(inter.centroid, 1).tolist() if v > 1.0 else None})
        print(f"CLASH {a} x {b}: {v:.1f} mm3 at {clashes[-1]['where']}", flush=True)
print(f"{len(clashes)} clashes")
if OUT:
    OUT.write_text(json.dumps({"parts": report, "clashes": clashes}, indent=1))
