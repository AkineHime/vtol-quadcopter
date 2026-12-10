"""Shopping list for the parts that are bought, not printed, with a link to a seller.

Each item says what to buy, how many for one aircraft, what it is for, and which viewer
parts it covers (name prefixes, or the material for printed parts). export_viewer.py calls
attach() so parts.json carries the list and every covered part gets a "buy" key.

Run on its own to update an existing viewer/parts.json without rebuilding the CAD:
    python shopping.py
then python build_standalone.py for the offline HTML.

Links checked on robu.in on 2026-12-09. Prices and stock change: check the page before
ordering. Where the part in the model is a close stand-in (battery, receiver), the note says so.
"""
import json
from pathlib import Path

CHECKED = "2026-12-09"
R = "https://robu.in/product/"

# id, section, name, qty, use, store, url, note, covers (part-name prefixes or "material:X")
ITEMS = [
    # ---- motors, ESCs, props, servos
    ("motor", "Motors and props", "A2212 6T 2200KV brushless motor", "5",
     "4 lift motors + 1 pusher", "Robu.in", R + "a2212-10t-13t-2200kv-brushless-motor-with-soldered-connector/",
     "", ["motor_lift_", "motor_pusher"]),
    ("esc", "Motors and props", "SimonK 30A ESC with connectors", "5",
     "One per motor", "Robu.in", R + "30a-bldc-esc-electronic-speed-controller/",
     "", ["esc_lift_", "esc_pusher"]),
    ("props", "Motors and props", "1045 (10 x 4.5) propellers, 1 CW + 1 CCW pair", "3 pairs",
     "4 lift props (2 CW, 2 CCW) + pusher, one spare", "Robu.in",
     R + "orange-hd-propellers-104510x4-5-abs-1cw1ccw-1pair-orange/",
     "Out of stock when checked; the Holybro 1045 2-pair set is the alternative.", ["prop_"]),
    ("props_alt", "Motors and props", "Holybro 1045 propellers, 2 pairs CW + CCW (alternative)", "2 sets",
     "Same use as the pairs above", "Robu.in", R + "holybro-1045-propeller-2-pair-cwccw-black/",
     "Buy this or the pairs above, not both.", []),
    ("servo", "Motors and props", "TowerPro MG90S metal-gear digital servo, 180 deg", "3",
     "2 ailerons + elevator", "Robu.in", R + "towardpro-mg90s-mini-digital-servo-2-2kg-0-08sec-13g/",
     "Take the 180 deg version, not the 360 deg continuous one.", ["servo_"]),

    # ---- electronics
    ("battery", "Electronics", "3S 11.1 V 4200 mAh 35C LiPo (Pro-Range)", "1",
     "Flight battery", "Robu.in", R + "pro-range-4200mah-3s-35c-11-1-v-lithium-polymer-battery-pack-lipo/",
     "The model uses a 3S 4000 mAh, 138 x 46 x 30 mm, 320 g pack. Check this pack's size and weight "
     "against the nose shelf before buying.", ["battery_"]),
    ("fc", "Electronics", "Darkmatter Brahma F4 MK-III flight controller", "1",
     "Runs ArduPilot QuadPlane", "Robu.in",
     R + "darkmatters-brahma-f4-mk-ii-stm32f405-flight-controller-made-in-india/", "", ["flight_controller"]),
    ("pdb", "Electronics", "PDB-XT60 power board with 5 V and 12 V BEC", "1",
     "Splits battery power to the ESCs, powers the electronics", "Robu.in", R + "pdb-xt60-w-bec-5v-12v/",
     "", ["power_module_pdb"]),
    ("xt60", "Electronics", "Amass XT60 connector pair", "2",
     "Battery lead and spare", "Robu.in",
     R + "amass-xt60-gold-plated-bullet-battery-connector-pair-xt60-fgy-and-xt60-mgy/", "", []),
    ("radio", "Electronics", "FlySky FS-i6X transmitter + FS-iA10B receiver", "1",
     "Safety-pilot radio for test flights", "Robu.in",
     R + "flysky-fs-i6x-2-4ghz-10ch-afhds-2a-rc-transmitter-with-fs-ia10b-2-4ghz-10ch-receiver/",
     "Suggested set. The iA10B is bigger than the 30 x 20 mm receiver in the model; any receiver "
     "with SBUS or iBUS out works.", ["receiver"]),
    ("telem", "Electronics", "Holybro SiK telemetry radio V3, 100 mW, 433 MHz (pair)", "1",
     "Link to the ground-station laptop", "Robu.in", R + "holybro-sik-telemetry-radio-v3-100-mw-433-mhz/",
     "", ["telemetry_radio"]),
    ("wingconn", "Electronics", "8-pin MPM connector", "2",
     "Wing-root plug and socket, one per wing half", "Robu.in", R + "mpm-connecter-for-8-pin/",
     "Check the size against the 8-pin MPX-style window in pod_mid before buying several.", ["wing_conn_"]),

    # ---- sensors and companion computer
    ("gps", "Sensors and camera", "Holybro Micro M10 GPS with compass, with case", "1",
     "Position and heading, on the hatch", "Robu.in", R + "holybro-micro-m10-gps-with-case/", "", ["gps_"]),
    ("airspeed", "Sensors and camera", "MS4525DO airspeed sensor + pitot tube set", "1",
     "Airspeed for the fixed-wing phase", "Robu.in", R + "air-speed-sensor-and-pitot-tube-set-pixhawk/",
     "", ["airspeed_"]),
    ("tof", "Sensors and camera", "Waveshare VL53L1X ToF distance sensor (4 m)", "1",
     "Height above canopy / ground, looking down", "Robu.in",
     R + "waveshare-vl53l1x-tof-distance-ranging-sensor-ranging-up-to-4m/", "", ["tof_"]),
    ("pi", "Sensors and camera", "Raspberry Pi Zero 2 W with header", "1",
     "Companion computer: records the camera", "Robu.in", R + "raspberry-pi-zero-2-w-with-header/",
     "", ["companion_"]),
    ("cam", "Sensors and camera", "Raspberry Pi Camera Module 3", "1",
     "Downward camera for the detection footage", "Robu.in", R + "raspberry-pi-camera-module-3/",
     "", ["camera_"]),
    ("camcable", "Sensors and camera", "Official Raspberry Pi Zero camera cable", "1",
     "The Pi Zero needs this narrower cable for the camera", "Robu.in",
     R + "raspberry-pi-zero-v1-3-camera-cable/", "", []),

    # ---- carbon
    ("cf16", "Carbon tubes and rods", "Carbon tube 16 x 14 mm, 1000 mm (3K roll-wrapped)", "2",
     "VTOL booms, 674 mm each", "Robu.in",
     R + "3k-roll-wrapped-carbon-fibre-tube-hollow-16mmod-14mmid-1000mml/", "", ["boom_R", "boom_L"]),
    ("cf12", "Carbon tubes and rods", "Carbon tube 12 x 10 mm, 1000 mm (3K roll-wrapped)", "2",
     "Main wing spars, 617 mm each", "Robu.in",
     R + "3k-roll-wrapped-carbon-fibre-tube-hollow-12mmod10mmid1000mml/", "", ["main_spar_"]),
    ("cf10", "Carbon tubes and rods", "Carbon tube 10 x 8 mm, 1000 mm (3K roll-wrapped)", "1",
     "Tail boom, 474 mm", "Robu.in",
     R + "3k-roll-wrapped-carbon-fibre-tube-hollow-10mmod-8mmid-1000mml/", "", ["tailboom"]),
    ("rod10", "Carbon tubes and rods", "Solid carbon rod 10 mm, at least 180 mm", "1",
     "Spar joiner through the pod", "Robu.in search",
     "https://robu.in/?s=carbon+fiber+rod&post_type=product",
     "Robu.in had no 10 mm solid rod when checked. It must slide inside the 12 x 10 mm spar tube, so "
     "buy it from another seller.", ["spar_joiner"]),
    ("rod6", "Carbon tubes and rods", "Solid carbon rod 6 mm, 1000 mm (pack of 2)", "1",
     "4 landing legs, 230 mm each", "Robu.in", R + "pultruded-carbon-fiber-rod-solid-6mm-1000mm-pack-of-2/",
     "", ["leg_"]),
    ("rod4", "Carbon tubes and rods", "Solid carbon rod 4 mm, 1000 mm (pack of 2)", "1",
     "Wing pins (2 x 300 mm) and stab spar", "Robu.in", R + "pultruded-carbon-fiber-rod-solid-4mm-1000mm-pack-of-2/",
     "", ["wing_pin_", "stab_spar"]),
    ("rod15", "Carbon tubes and rods", "Solid carbon rod 1.5 mm, 1000 mm (pack of 2)", "1",
     "Elevator pushrod", "Robu.in", R + "pultruded-carbon-fibre-rod-solid-1-5mm-1000mm/", "", []),

    # ---- filament
    ("lwpla", "Filament", "Polymaker PolyLite LW-PLA, 1.75 mm", "1 kg",
     "Wing skins, pod nose and tail, hatch, tail surfaces (about 450 g)", "Polymaker",
     "https://shop.polymaker.com/products/polylite-lw-pla",
     "Robu.in lists eSUN PLA-LW but its product page showed a different item when checked; "
     "Polymaker's own store ships it.", ["material:LW-PLA"]),
    ("pla", "Filament", "eSUN PLA+ Green, 1.75 mm, 1 kg", "1 kg",
     "Pod centre section in India green (about 120 g)", "Robu.in",
     R + "esun-pla-1-75mm-3d-printing-filament-1kg-green/", "", ["material:PLA"]),
    ("petg_blue", "Filament", "Sunlu PETG Klein Blue, 1.75 mm, 1 kg", "1 kg",
     "Wing latches and landing feet in navy blue (about 6 g)", "Robu.in",
     R + "sunlu-petg-blue-1-75mm-1kg-roll-filament/",
     "Only a few grams are needed: any dark-blue PETG you already have will do.", ["wing_latch_", "foot_"]),
    ("petg", "Filament", "Sunlu PETG Sunny Orange, 1.75 mm, 1 kg", "1 kg",
     "Motor pods, boom nodes, pylons, pusher mount in saffron (about 117 g)", "Robu.in",
     R + "sunlu-petg-sunny-orange-1-75mm-1kg-roll-filament/", "", ["material:PETG"]),
]

# Filament colour of each printed part (Indian tricolour). Only the colour of the filament
# changes: material, wall, mass and geometry are exactly as built. First match wins.
COLOURS = [  # (part-name prefix or material:X, colour name, hex for the viewer)
    ("wing_latch_", "Navy blue PETG", "#1f2f8f"),
    ("foot_", "Navy blue PETG", "#1f2f8f"),
    ("material:PETG", "Saffron PETG", "#ff9933"),
    ("material:PLA", "India green PLA+", "#138808"),
    ("material:LW-PLA", "White LW-PLA", "#f6f5f0"),
]

KEYS = ("id", "section", "name", "qty", "use", "store", "url", "note", "covers")


def items() -> list:
    return [dict(zip(KEYS, it)) for it in ITEMS]


def buy_id(part: dict, its: list):
    for it in its:
        for c in it["covers"]:
            if c.startswith("material:"):
                if part.get("layer") == "airframe" and part.get("material") == c[9:]:
                    return it["id"]
            elif part["name"].startswith(c):
                return it["id"]
    return None


def colour_of(part: dict):
    for key, name, hexc in COLOURS:
        if key.startswith("material:"):
            if part.get("layer") == "airframe" and part.get("material") == key[9:]:
                return {"name": name, "hex": hexc}
        elif part["name"].startswith(key) and part.get("layer") == "airframe":
            return {"name": name, "hex": hexc}
    return None


def attach(doc: dict) -> dict:
    its = items()
    for p in doc["parts"]:
        c = colour_of(p)
        if c:
            p["colour"] = c
        else:
            p.pop("colour", None)
        b = buy_id(p, its)
        if b:
            p["buy"] = b
        else:
            p.pop("buy", None)
    doc["shopping"] = {"checked": CHECKED, "items": [{k: v for k, v in it.items() if k != "covers"} for it in its]}
    return doc


if __name__ == "__main__":
    path = Path(__file__).resolve().parent / "viewer" / "parts.json"
    doc = attach(json.loads(path.read_text(encoding="utf-8")))
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    covered = sum(1 for p in doc["parts"] if "buy" in p)
    unlinked = sorted({p["name"] for p in doc["parts"] if "buy" not in p and p["layer"] != "airframe"
                       and p["material"] not in ("power_pos", "power_neg", "signal", "motor_phase")})
    print(f"{path}: {len(doc['shopping']['items'])} items, {covered} parts linked; no link: {unlinked}")
