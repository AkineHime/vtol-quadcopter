"""Recorded flight for the viewer's flight replay: viewer/flight.json.

Source: flight_software/demo/runs/demo_hybrid4/track.json, the review-demo mission flown by
ArduPlane QuadPlane in SITL + Gazebo (2026-10, calm air). Nothing is invented: position,
attitude, the 4 lift throttles, the pusher throttle and the aileron servos come straight from
the log (resampled from 30 to 10 fps). Derived, and labelled as such in the viewer:
  * speed: from the position track, smoothed over 1 s (no wind in this run, so ~airspeed);
  * energy: the same power model as flight_software/analysis.py (rotor momentum theory +
    pusher drag x speed + 6 W avionics), against its 44.4 Wh battery.
The sim flew the earlier elevon layout (SERVO1/2 = elevon left/right). The build has ailerons
plus a tail elevator, so the replay splits the two logged elevon outputs into their roll part,
(right - left) / 2, shown on the ailerons, and their common part, (left + right) / 2, shown on
the elevator. The logged elevator channel itself was unused (constant) in this run.

    python export_flight.py
"""
import json
import math
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "flight_software" / "demo" / "runs" / "demo_hybrid4"
OUT = Path(__file__).resolve().parent / "viewer" / "flight.json"
FPS = 10

# analysis.py imports pymavlink for log reading only; the power model below doesn't need it
sys.modules.setdefault("pymavlink", types.SimpleNamespace(mavutil=None))
sys.path.insert(0, str(ROOT / "flight_software"))
import analysis  # noqa: E402

PHASES = (  # (message prefix, phase shown in the viewer)
    ("Mission: 1 VTOLTakeoff", "Vertical take-off"),
    ("Transition started", "Transition to wing-borne flight"),
    ("Transition done", "Survey: flying the rows"),
    ("Entered VTOL mode", "Back to hover"),
    ("VTOL position2 started", "Hover stop: imaging a target palm"),
    ("Loiter time complete", "Moving to the next target"),
    ("Mission: 28 VTOLLand", "Return to dock"),
    ("Land descend started", "Vertical landing"),
)


def main() -> None:
    tr = json.loads((RUN / "track.json").read_text())
    src = tr["frames"]
    step = round(tr["fps"] / FPS)
    fr = src[::step]

    # speed: centred difference over 1 s of the 30 fps track
    k = round(tr["fps"] / 2)
    spd = []
    for i in range(0, len(src), step):
        a, b = src[max(0, i - k)], src[min(len(src) - 1, i + k)]
        dt = b["t"] - a["t"]
        spd.append(math.hypot(b["n"] - a["n"], b["e"] - a["e"]) / dt if dt > 0 else 0.0)

    hov = sorted(sum(f["lift"]) / 4 for f in src if sum(f["lift"]) / 4 > 0.3)
    hover_thr = hov[len(hov) // 2]
    wh, acc = [], 0.0
    air = [f["t"] for f in src if f["up"] > 0.3]
    for i, f in enumerate(fr):
        if i:
            dt = f["t"] - fr[i - 1]["t"]
            if air[0] - 1 <= f["t"] <= air[-1] + 1:
                p = fr[i - 1]
                acc += (analysis.lift_power_w(p["lift"], hover_thr)
                        + analysis.pusher_power_w(p["pusher"], spd[i - 1]) + 6.0) * dt / 3600
        wh.append(acc)

    phases = []
    for p in tr["phases"]:
        for pre, label in PHASES:
            if p["msg"].startswith(pre):
                phases.append({"t": p["t"], "phase": label, "msg": p["msg"]})
                break

    r1, r2 = (lambda x: round(x, 1)), (lambda x: round(x, 2))
    out = {
        "source": "Review-demo mission, ArduPlane QuadPlane in SITL + Gazebo, calm air (run demo_hybrid4)",
        "fps": FPS, "batt_wh": analysis.BATT_WH, "hover_throttle": r2(hover_thr),
        "layout": tr["layout"], "targets": tr["targets"],
        "trees": [{"n": t["n"], "e": t["e"], "h": t["height"], "c": t["condition"][0]} for t in tr["trees"]],
        "phases": phases,
        "t": [r2(f["t"]) for f in fr],
        "n": [r2(f["n"]) for f in fr], "e": [r2(f["e"]) for f in fr], "up": [r2(f["up"]) for f in fr],
        "roll": [r1(f["roll"]) for f in fr], "pitch": [r1(f["pitch"]) for f in fr],
        "yaw": [r1(f["yaw"]) for f in fr],
        "lift": [[r2(x) for x in f["lift"]] for f in fr], "pusher": [r2(f["pusher"]) for f in fr],
        # -1..1 servo commands: roll share (+ = roll right) and pitch share of the elevon outputs
        "ail": [round((f["ail_r"] - f["ail_l"]) / 2, 3) for f in fr],
        "elev": [round((f["ail_l"] + f["ail_r"]) / 2, 3) for f in fr],
        "speed": [r1(s) for s in spd], "wh": [r2(w) for w in wh],
    }
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"{OUT}: {len(fr)} frames, {fr[-1]['t']:.0f} s, {acc:.1f} Wh, {OUT.stat().st_size / 1e3:.0f} kB")


if __name__ == "__main__":
    main()
