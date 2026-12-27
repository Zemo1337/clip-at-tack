"""Local web UI for ClipAtTack.

    python ui_server.py [--port 8766] [--no-browser]

Serves ui/ and a small JSON API on 127.0.0.1 only.
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np
import trimesh
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

import clipgen as cg

ROOT = Path(__file__).resolve().parent
UI, CONFIGS, MODELS, OUT = ROOT / "ui", ROOT / "configs", ROOT / "models", ROOT / "out"
NAME_RE = re.compile(r"[A-Za-z0-9_\-]{1,64}")
MAX_UPLOAD = 100 * 1024 * 1024
LOCK = threading.Lock()
CODE = (Path(__file__).resolve(), Path(cg.__file__).resolve())
LOADED = [p.stat().st_mtime for p in CODE]


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def check_name(name):
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ApiError("name may only contain letters, digits, '-' and '_'")
    return name


def open_folder(path):
    if sys.platform.startswith("win"):
        os.startfile(path)
        return
    try:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    except FileNotFoundError:
        raise ApiError(f"cannot open folders here; the files are in {path}", 501)


def listing():
    return {"configs": sorted(p.stem for p in CONFIGS.glob("*.yaml")),
            "models": sorted(p.name for p in MODELS.iterdir() if p.suffix.lower() == ".stl") if MODELS.is_dir() else []}


# ---------------------------------------------------------------- payload

def mesh_json(mesh):
    lo, hi = mesh.bounds
    return {"p": np.round(mesh.vertices, 3).ravel().tolist(), "i": mesh.faces.ravel().tolist(),
            "size": np.round(hi - lo, 1).tolist()}


def object_mesh(cfg, d):
    """The held object as a curved slab in clip axes, for display only."""
    obj = cfg["object"]
    half = d.width / 2 + 12
    radius = obj["radius"]
    if radius:
        half = min(half, radius * 0.8)
        if obj["side"] == "inside":
            half = min(half, obj["contact_width"] / 2)      # beyond that it would run into the part
    z = np.linspace(-half, half, 25)
    t = obj["thickness"]
    if radius:
        r, sign = radius, 1 if obj["side"] == "outside" else -1
        angle = np.arcsin(z / r)
        # outside: the object's outer surface touches the host, so it curves away from it
        far = r - sign * t
        near_y = sign * (r - r * np.cos(angle))
        far_y = sign * r - sign * far * np.cos(angle)
        near_z, far_z = r * np.sin(angle), far * np.sin(angle)
        if sign < 0:
            lift = cg.sag(r, obj["contact_width"])
            near_y, far_y = near_y + lift, far_y + lift
    else:
        near_y, far_y, near_z, far_z = np.zeros_like(z), np.full_like(z, t), z, z
    x0, x1 = d.root, d.root + obj["width"]
    ring = np.array([[(x, y, w) for x, y, w in ((x0, near_y[k], near_z[k]), (x1, near_y[k], near_z[k]),
                                                 (x1, far_y[k], far_z[k]), (x0, far_y[k], far_z[k]))]
                     for k in range(len(z))])
    faces = [[0, 1, 2], [0, 2, 3]]
    last = 4 * (len(z) - 1)
    faces += [[last + 2, last + 1, last], [last + 3, last + 2, last]]
    for k in range(len(z) - 1):
        for a in range(4):
            b = (a + 1) % 4
            p, q = 4 * k, 4 * (k + 1)
            faces += [[p + a, q + a, q + b], [p + a, q + b, p + b]]
    return trimesh.Trimesh(ring.reshape(-1, 3), np.array(faces)[:, ::-1], process=False)


def payload(res, ms):
    s, d, cfg, host = res.sizing, res.sizing.dims, res.cfg, res.cfg["host"]
    parts = [{"key": "clip", **mesh_json(res.clip if host is not None else cg.to_mesh(res.solid))}]
    if host is not None:
        parts.append({"key": "host", **mesh_json(res.host)})
    if cfg["object"] is not None:
        held = object_mesh(cfg, d)
        if host is not None:
            held.apply_transform(cg.placement(host))
        parts.append({"key": "object", **mesh_json(held)})
    volume = res.solid.volume / 1000
    return {
        "name": res.name, "ms": ms, "parts": parts, "error": res.error, "warnings": s.warnings,
        "keepout": [{"name": b["name"], "min": b["min"].tolist(), "max": b["max"].tolist()}
                    for b in (host["keepout"] if host is not None else [])],
        "up": host["print_up"].tolist() if host is not None else [0, 0, 1],
        "dims": {"length": d.length, "thickness": d.thickness, "gap": d.gap, "root": d.root, "lip": d.lip,
                 "curve": round(d.radius, 1) if d.radius else "flat"},
        "opening_free": round(d.gap - d.lip, 2),
        "depth": round(d.length - d.root, 1),
        "grip": None if s.grip is None else round(s.grip, 1),
        "wanted": cfg["grip"],
        "opening": None if s.opening is None else round(s.opening, 2),
        "strain": None if s.strain is None else round(s.strain * 100, 2),
        "limit": round(s.strain_limit * 100, 2),
        "max_opening": round(s.max_opening, 1),
        "hooked": s.hooked,
        "material": cfg["material"]["name"],
        "cm3": round(volume, 2),
        "report": res.report,
    }


# ---------------------------------------------------------------- saving, keeps comments

def to_node(value, inner=False):
    if isinstance(value, dict):
        node = CommentedMap()
        for k, v in value.items():
            node[k] = to_node(v, inner)
        if inner:
            node.fa.set_flow_style()
        return node
    if isinstance(value, list):
        node = CommentedSeq(to_node(v, True) for v in value)
        if inner or not any(isinstance(v, dict) for v in value):
            node.fa.set_flow_style()
        return node
    return value


def sync(target, values):
    for key in [k for k in target if k not in values]:
        del target[key]
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), CommentedMap):
            sync(target[key], value)
        elif key not in target or target[key] != value:
            target[key] = to_node(value)


def save_config(name, values):
    rt = YAML()
    rt.indent(mapping=2, sequence=4, offset=2)
    rt.width = 120
    path = CONFIGS / f"{name}.yaml"
    doc = rt.load(path.read_text(encoding="utf-8")) if path.exists() else None
    if doc:
        sync(doc, values)
    else:
        doc = to_node(values)
        doc.yaml_set_start_comment("Created with the ClipAtTack UI")
    buf = io.StringIO()
    rt.dump(doc, buf)
    path.write_text(buf.getvalue(), encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- server

class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI), **kwargs)

    def log_message(self, fmt, *args):
        if "/api/" in (self.path or ""):
            super().log_message(fmt, *args)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def reply(self, body, ctype="application/json", status=200, download=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD:
            self.close_connection = True
            raise ApiError("file is too large (limit 100 MB)", 413)
        return self.rfile.read(length)

    def local(self):
        """Only this page may use the API, not other websites open in the browser."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or urlparse(origin).netloc in hosts)

    def handle_request(self, method):
        url = urlparse(self.path)
        try:
            if not self.local():
                raise ApiError("only available from this computer", 403)
            if method == "GET" and url.path.startswith("/out/"):
                return self.serve_out(url.path)
            if not url.path.startswith("/api/"):
                if method == "GET":
                    return super().do_GET()
                raise ApiError("unknown endpoint", 404)
            return self.api(method, url.path[5:], parse_qs(url.query))
        except ApiError as e:
            return self.reply({"error": str(e)}, status=e.status)
        except cg.ConfigError as e:
            return self.reply({"error": str(e)}, status=422)
        except Exception as e:
            traceback.print_exc()
            return self.reply({"error": f"{type(e).__name__}: {e}"}, status=500)

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def api(self, method, route, query):
        if method == "GET" and route == "init":
            return self.reply({**listing(), "current": LOADED == [p.stat().st_mtime for p in CODE], "defaults": {**cg.DEFAULTS, "object": cg.OBJECT, "host": cg.HOST},
                               "materials": list(cg.MATERIALS), "grips": cg.GRIP})
        if method == "GET" and route == "config":
            path = CONFIGS / f"{check_name(query.get('name', [''])[0])}.yaml"
            if not path.is_file():
                raise ApiError(f"config {path.stem} not found", 404)
            return self.reply({"name": path.stem, "values": cg.read_yaml(path)})
        if method == "GET" and route == "zip":
            name = check_name(query.get("name", [""])[0])
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in self.exported(name):
                    zf.write(p, p.name)
            return self.reply(buf.getvalue(), "application/zip", download=f"{name}.zip")
        if method == "POST" and route == "upload":
            stem = re.sub(r"[^A-Za-z0-9_\-]+", "_", Path(query.get("name", [""])[0]).stem).strip("_")[:60] or "model"
            data = self.body()
            try:
                mesh = trimesh.load(io.BytesIO(data), file_type="stl", force="mesh")
                empty = mesh.is_empty
            except Exception:
                empty = True
            if empty:
                raise ApiError("this is not a readable STL file")
            MODELS.mkdir(exist_ok=True)
            target, n = MODELS / f"{stem}.stl", 2
            while target.exists() and target.read_bytes() != data:
                target, n = MODELS / f"{stem}_{n}.stl", n + 1
            target.write_bytes(data)
            lo, hi = mesh.bounds
            # start in the middle of the +Y side, the user then clicks the right spot
            return self.reply({"model": target.name, "closed": bool(mesh.is_watertight),
                               "point": np.round([(lo[0] + hi[0]) / 2, hi[1], (lo[2] + hi[2]) / 2], 2).tolist(),
                               **listing()})
        if method == "POST":
            req = json.loads(self.body() or b"{}")
            values, name = req.get("values") or {}, check_name(req.get("name") or "untitled")
            if route == "build":
                with LOCK:
                    start = time.perf_counter()
                    res = cg.generate(values, name, CONFIGS)
                    return self.reply(payload(res, round((time.perf_counter() - start) * 1000)))
            if route == "center":
                mode = req.get("mode")
                if mode not in ("across", "along", "both"):
                    raise ApiError("mode must be across, along or both")
                with LOCK:
                    point = cg.centred_point(cg.check_config(values, CONFIGS), mode != "along", mode != "across")
                return self.reply({"point": np.round(point, 2).tolist()})
            if route == "save":
                if (CONFIGS / f"{name}.yaml").exists() and not req.get("overwrite"):
                    raise ApiError(f"config {name} already exists", 409)
                CONFIGS.mkdir(exist_ok=True)
                save_config(name, values)
                return self.reply({"name": name, **listing()})
            if route == "export":
                with LOCK:
                    cg.export(cg.generate(values, name, CONFIGS), OUT)
                return self.reply({"name": name, "files": [p.name for p in self.exported(name)]})
            if route == "open":
                self.exported(name)
                open_folder(OUT / name)
                return self.reply({})
        raise ApiError("unknown endpoint", 404)

    @staticmethod
    def exported(name):
        folder = OUT / name
        if not folder.is_dir():
            raise ApiError("nothing exported yet", 404)
        return sorted(p for p in folder.iterdir() if p.is_file())

    def serve_out(self, path):
        parts = unquote(path).split("/")
        if len(parts) != 4:
            raise ApiError("not found", 404)
        match = [p for p in self.exported(check_name(parts[2])) if p.name == parts[3]]
        if not match:
            raise ApiError("not found", 404)
        ctype = {".png": "image/png", ".txt": "text/plain; charset=utf-8"}.get(match[0].suffix)
        return self.reply(match[0].read_bytes(), ctype or "application/octet-stream",
                          download=None if ctype else match[0].name)


class Server(ThreadingHTTPServer):
    # on Windows, address reuse would let a second server silently share the port
    allow_reuse_address = not sys.platform.startswith("win")
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError as e:
        sys.exit(f"Cannot use port {args.port} ({e.strerror or e}). Is the UI already running? "
                 "Use --port to pick another one.")
    url = f"http://127.0.0.1:{args.port}/"
    print(f"ClipAtTack UI on {url} (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
