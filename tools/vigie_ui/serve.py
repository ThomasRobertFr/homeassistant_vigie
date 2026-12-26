# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6"]
# ///
"""Vigie's panel without Home Assistant, for working on it: the real page (custom_components/vigie_alarm/www/), a fake
Home Assistant around it (web/fake_ha.js) answering from a generated week of the demo house (generate.py).

    uv run tools/vigie_ui/serve.py                 # http://127.0.0.1:4014 (?moment=alarm: the break-in)
    uv run tools/vigie_ui/serve.py --out site/     # the same as static files (a hosted demo)

The page is assembled again at each load: edit www/ and reload. The data is generated again when Vigie's core,
this folder's scripts or the house changed since: reload.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
VIGIE = HERE.parents[1] / "custom_components" / "vigie_alarm"
WEB, HOUSE = HERE / "web", HERE / "house"
sys.path.insert(0, str(VIGIE / "core"))
from page import assemble_page  # noqa: E402  (core/page.py: no Home Assistant import)

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".json": "application/json",
         ".jpg": "image/jpeg", ".css": "text/css", ".m3u8": "application/vnd.apple.mpegurl", ".ts": "video/mp2t",
         ".mp4": "video/mp4"}


def panel_html() -> str:
    """The panel page, with the demo clock before any of its own scripts."""
    clock = (WEB / "clock.js").read_text()
    return assemble_page(VIGIE / "www").replace("<head>", f"<head>\n<script>\n{clock}</script>", 1)


def sources_mtime() -> float:
    """The newest change among what the data comes from."""
    files = [*(VIGIE / "core").glob("*.py"), *HERE.glob("*.py"), *HOUSE.glob("*.yaml")]
    return max(f.stat().st_mtime for f in files)


def generate() -> dict[str, dict]:
    """{moment: data}, generated in a fresh process (so it runs the code as it is now on disk)."""
    code = "import json, generate; print(json.dumps(generate.generate(), ensure_ascii=False))"
    out = subprocess.run([sys.executable, "-c", code], cwd=HERE, check=True, capture_output=True, text=True).stdout
    return json.loads(out)


class Data:
    """The generated data, made again when its sources change."""

    def __init__(self) -> None:
        self.lock, self.made, self.demos = threading.Lock(), 0.0, {}

    def get(self) -> dict[str, dict]:
        with self.lock:
            m = sources_mtime()
            if m > self.made:
                self.demos, self.made = generate(), m
                print(f"data generated: {', '.join(repr(k) for k in self.demos)}", flush=True)
            return self.demos


def data_file(name: str) -> str:
    return f"data-{name}.json" if name else "data.json"


def moments(demos: dict) -> list[dict]:
    """The demo page's moment picker: [{name, label, file}]."""
    return [{"name": k, "label": d.get("label", k), "file": data_file(k)} for k, d in demos.items()]


def serve(port: int) -> None:
    data = Data()
    data.get()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body: bytes, kind: str, code: int = 200) -> None:
            part = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
            if kind == TYPES[".mp4"] and part and int(part[1]) < len(body):  # a browser seeks in a video by ranges, as Home Assistant serves them
                a, b, size = int(part[1]), min(int(part[2] or len(body)), len(body) - 1), len(body)
                body, code = body[a:b + 1], 206
            self.send_response(code)
            if code == 206:
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            if kind == TYPES[".mp4"]:
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            try:
                if path in ("/", "/index.html"):
                    return self.send((WEB / "index.html").read_bytes(), TYPES[".html"])
                if path == "/panel.html":
                    return self.send(panel_html().encode(), TYPES[".html"])
                if path == "/cards.html":  # the dashboard cards, for the docs' screenshot
                    return self.send((WEB / "cards.html").read_bytes(), TYPES[".html"])
                if path in ("/vigie-alarm-cards.js", "/vigie_panel_cards.js"):  # beside the page too: its keypad (panel.py CardsScript)
                    return self.send((VIGIE / "cards" / "vigie-alarm-cards.js").read_bytes(), TYPES[".js"])
                if path in ("/clock.js", "/fake_ha.js"):
                    return self.send((WEB / path[1:]).read_bytes(), TYPES[".js"])
                if path == "/moments.json":
                    return self.send(json.dumps(moments(data.get())).encode(), TYPES[".json"])
                demos = {data_file(k): v for k, v in data.get().items()} if path.endswith(".json") else {}
                if path[1:] in demos:
                    return self.send(json.dumps(demos[path[1:]], ensure_ascii=False).encode(), TYPES[".json"])
                if path == "/vigie_panel_hls.js":  # hls.js, beside the page as in Home Assistant (panel.py HlsScript)
                    return self.send((VIGIE / "www" / "vendor" / "hls.light.min.js").read_bytes(), TYPES[".js"])
                if path.startswith("/media/footage/"):  # the fake Frigate footage (house/footage/<room>/: HLS)
                    f = (HOUSE / "footage" / path[len("/media/footage/"):]).resolve()
                    if f.is_relative_to(HOUSE / "footage") and f.is_file():
                        return self.send(f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))
                if path.startswith("/media/demo/"):
                    f = (HOUSE / "pictures" / path[len("/media/demo/"):]).resolve()
                    if f.is_relative_to(HOUSE / "pictures") and f.is_file():
                        return self.send(f.read_bytes(), TYPES[".jpg"])
                self.send(b"not found", "text/plain", 404)
            except subprocess.CalledProcessError as err:  # the generator failed: its error, on the page
                self.send(f"the data generator failed:\n\n{err.stderr}".encode(), "text/plain", 500)

    print(f"Vigie UI: http://127.0.0.1:{port}  (?moment=alarm: the break-in; ?view=tools: Vigie tools)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def export(out: Path) -> None:
    """The demo as static files in `out` (emptied first)."""
    demos = generate()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / "panel.html").write_text(panel_html())
    for f in ("index.html", "clock.js", "fake_ha.js"):
        shutil.copy(WEB / f, out / f)
    for name, d in demos.items():
        (out / data_file(name)).write_text(json.dumps(d, ensure_ascii=False))
    (out / "moments.json").write_text(json.dumps(moments(demos)))
    shutil.copytree(HOUSE / "pictures", out / "media" / "demo")
    shutil.copytree(HOUSE / "footage", out / "media" / "footage")
    shutil.copy(VIGIE / "www" / "vendor" / "hls.light.min.js", out / "vigie_panel_hls.js")
    shutil.copy(VIGIE / "cards" / "vigie-alarm-cards.js", out / "vigie_panel_cards.js")
    print(f"{out}: " + " · ".join(f"{f.name} {f.stat().st_size / 1e6:.1f} MB" for f in sorted(out.glob("data*.json"))))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=4014)
    ap.add_argument("--out", type=Path, help="write the demo as static files there instead of serving it")
    a = ap.parse_args()
    if a.out:
        export(a.out)
    else:
        serve(a.port)


if __name__ == "__main__":
    main()
