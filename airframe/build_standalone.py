"""Bundle the viewer into one HTML file that works offline by double-click.

Embeds into a copy of viewer/index.html:
  * viewer/parts.json, viewer/flight.json (replay) and viewer/model.glb (base64);
  * the three.js modules from viewer/vendor/three/ as data: URLs in the importmap.
Only the web font still comes from the internet; offline it falls back to the
system font. Run after export_viewer.py:  python build_standalone.py
"""
import base64
import json
from pathlib import Path

V = Path(__file__).resolve().parent / "viewer"
VENDOR = V / "vendor" / "three"
OUT = V / "quadplane_viewer.html"


def data_url(text: str) -> str:
    return "data:text/javascript;base64," + base64.b64encode(text.encode("utf-8")).decode("ascii")


def module(rel: str) -> str:
    return (VENDOR / rel).read_text(encoding="utf-8")


# data: modules cannot resolve relative imports, so point GLTFLoader at the importmap entry
gltf = module("addons/loaders/GLTFLoader.js")
rel_import = "from '../utils/BufferGeometryUtils.js'"
assert gltf.count(rel_import) == 1, "GLTFLoader imports changed, update build_standalone.py"
gltf = gltf.replace(rel_import, "from 'three/addons/utils/BufferGeometryUtils.js'")

importmap = {"imports": {
    "three": data_url(module("three.module.js")),
    "three/addons/controls/OrbitControls.js": data_url(module("addons/controls/OrbitControls.js")),
    "three/addons/loaders/GLTFLoader.js": data_url(gltf),
    "three/addons/utils/BufferGeometryUtils.js": data_url(module("addons/utils/BufferGeometryUtils.js")),
}}

html = (V / "index.html").read_text(encoding="utf-8")
parts = (V / "parts.json").read_text(encoding="utf-8").replace("</", "<\\/")
flight = ((V / "flight.json").read_text(encoding="utf-8").replace("</", "<\\/")
          if (V / "flight.json").exists() else "null")
glb = base64.b64encode((V / "model.glb").read_bytes()).decode("ascii")

old_map = """<script type="importmap">
{ "imports": {
  "three": "./vendor/three/three.module.js",
  "three/addons/": "./vendor/three/addons/"
} }
</script>"""
new_map = (f'<script type="application/json" id="embedded-parts">{parts}</script>\n'
           f'<script type="application/json" id="embedded-flight">{flight}</script>\n'
           f'<script type="text/plain" id="embedded-glb">{glb}</script>\n'
           f'<script type="importmap">{json.dumps(importmap)}</script>')

old_json = "fetch('./parts.json').then((r) => { if (!r.ok) throw new Error(`parts.json: HTTP ${r.status}`); return r.json(); }),"
new_json = "Promise.resolve(JSON.parse(document.getElementById('embedded-parts').textContent)),"
old_glb = "fetchWithProgress('./model.glb', (got, total) => {"
# decode with atob rather than fetch(data:), which strict content-security policies block
new_glb = ("((onProgress) => new Promise((ok) => setTimeout(() => { "
           "const b = atob(document.getElementById('embedded-glb').textContent.trim()); "
           "const u = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) u[i] = b.charCodeAt(i); "
           "ok(u.buffer); })))"
           "((got, total) => {")
old_flight = "await fetch('./flight.json').then((r) => (r.ok ? r.json() : null)).catch(() => null);"
new_flight = "JSON.parse(document.getElementById('embedded-flight').textContent);"
old_err = " Serve this folder over HTTP, e.g. python -m http.server."
new_err = ""

for old, new in ((old_map, new_map), (old_json, new_json), (old_glb, new_glb), (old_flight, new_flight),
                 (old_err, new_err)):
    assert html.count(old) == 1, f"viewer changed, update build_standalone.py: {old[:60]!r}"
    html = html.replace(old, new)

OUT.write_text(html, encoding="utf-8")
print(f"{OUT}  {OUT.stat().st_size / 1e6:.1f} MB")

# --share DIR: same page, but three.js stays as separate files (for hosts whose security
# policy blocks data: scripts); copies vendor/ next to it
import shutil
import sys
if len(sys.argv) > 2 and sys.argv[1] == "--share":
    dst = Path(sys.argv[2]); dst.mkdir(parents=True, exist_ok=True)
    page = OUT.read_text(encoding="utf-8")
    start = page.index('<script type="importmap">'); end = page.index("</script>", start) + len("</script>")
    page = page[:start] + old_map + page[end:]
    (dst / "index.html").write_text(page, encoding="utf-8")
    shutil.copytree(VENDOR, dst / "vendor" / "three", dirs_exist_ok=True)
    print(f"{dst / 'index.html'}  {(dst / 'index.html').stat().st_size / 1e6:.1f} MB (+ vendor/three)")
