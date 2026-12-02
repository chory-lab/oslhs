"""
Robot dashboard: live web view of the gantry, pipettor runs and the XIAO camera.

    python dashboard/robot_dashboard.py [--port 8090] [--host 127.0.0.1]     then open http://localhost:8090
    python dashboard/robot_dashboard.py --host 0.0.0.0                        also from the tailnet: http://<tailscale ip>:8090
      (requests from anything but this PC and tailnet addresses get 403; Windows Firewall must allow TCP 8090 on the
      Private profile, which the Tailscale adapter uses)

Read-only on the rig, like scale_cal/tracker.py: it never commands motion and never opens a Modbus connection.
  * axes, moves, ZP torque: the flat server's motion recorder (flat-server/data/motion/<date>.sqlite), opened read-only
  * runs: the newest scale_cal/data/*_serverpickuptest folder (pickups.csv, ejects.csv, tipcheck/ frames)
  * tip queue (scale_cal/tip_queue.json), action log (scale_cal/blackbox.md), server errors (flat-server/pipettor.log)
  * camera: the XIAO camera service (http://localhost:8000): video, status, latest tip check
The only call to the gRPC server is the pipettor status read behind the "Read pipettor status" button.
ADDED 2026-10-27.
"""

import argparse
import csv
import glob
import json
import os
import socket
import sqlite3
import time
import urllib.request

import ipaddress

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response

HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs import config  # (oslhs) paths
SCALE_CAL = os.path.join(config.LEGACY, "sandbox", "tests", "scale_cal")   # tip_queue.json (legacy)
DATA = config.RUNS_DIR
FLAT = os.path.dirname(os.path.dirname(config.MOTION_DIR))
MOTION = config.MOTION_DIR
SERVER_LOG = os.path.join(FLAT, "pipettor.log")
CAMERA = os.environ.get("XIAOCAM_SERVICE", "http://localhost:8000")
AXES = ["X", "Y", "ZP", "ZG"]

# ZSW1 (PROFIdrive position mode) bits, as edcon.profidrive.words.ZSW1_PM
ZSW1 = {"enabled": 2, "fault": 3, "warning": 7, "target_reached": 10, "referenced": 11, "stopped": 13}

app = FastAPI(title="Robot dashboard")

# Who may open the dashboard when it listens on every interface (--host 0.0.0.0): this PC and the tailnet only, not
# the Wi-Fi it shares with the rest of the building (there is no login).
ALLOWED_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]


@app.middleware("http")
async def only_local_and_tailnet(request: Request, call_next):
    try:
        ip = ipaddress.ip_address(request.client.host)
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        allowed = any(ip in n for n in ALLOWED_NETS)
    except (ValueError, AttributeError):
        allowed = False
    if not allowed:
        return PlainTextResponse("forbidden: this dashboard is for this PC and the tailnet only", status_code=403)
    return await call_next(request)


def _motion_db():
    files = sorted(glob.glob(os.path.join(MOTION, "*.sqlite")))
    if not files:
        raise HTTPException(503, f"no motion recorder database in {MOTION}")
    return sqlite3.connect(f"file:{files[-1]}?mode=ro", uri=True, timeout=2), os.path.basename(files[-1])


def _port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


@app.get("/api/axes")
def axes():
    """Latest recorder sample per axis, decoded, plus each axis's latest move."""
    db, name = _motion_db()
    now = time.time()
    out = {"db": name, "server_up": _port_open("127.0.0.1", 50051), "axes": {}}
    with db:
        for ax in AXES:
            row = db.execute("SELECT t, pos_mm, target_mm, vel_raw, zsw1, fault_code, warn_code, tag FROM samples "
                             "WHERE axis = ? ORDER BY t DESC LIMIT 1", (ax,)).fetchone()
            if not row:
                continue
            t, pos, target, vel, zsw1, fault, warn, tag = row
            bits = {k: bool(zsw1 & (1 << b)) for k, b in ZSW1.items()} if zsw1 is not None else {}
            op = db.execute("SELECT kind, target_mm, velocity, t_start, t_end, result, error FROM ops WHERE axis = ? "
                            "ORDER BY op_id DESC LIMIT 1", (ax,)).fetchone()
            out["axes"][ax] = {
                "pos": pos, "target": target, "vel_raw": vel, "fault_code": fault, "warn_code": warn, "tag": tag,
                "age_s": round(now - t, 2), **bits,
                "last_op": dict(zip(["kind", "target", "velocity", "t_start", "t_end", "result", "error"], op))
                if op else None,
            }
    return out


@app.get("/api/series")
def series(window: float = 60.0):
    """ZP torque and axis positions over the last `window` seconds (downsampled to <= 600 points per line)."""
    db, _ = _motion_db()
    t0 = time.time() - window
    res = {"t_now": time.time(), "window": window}
    with db:
        tq = db.execute("SELECT t, torque_nm FROM torque WHERE axis = 'ZP' AND t > ? ORDER BY t", (t0,)).fetchall()
        res["torque"] = tq[:: max(1, len(tq) // 600)]
        res["pos"] = {}
        for ax in AXES:
            rows = db.execute("SELECT t, pos_mm FROM samples WHERE axis = ? AND t > ? ORDER BY t", (ax, t0)).fetchall()
            if not rows:      # idle axis: carry its last known position across the window
                last = db.execute("SELECT t, pos_mm FROM samples WHERE axis = ? ORDER BY t DESC LIMIT 1",
                                  (ax,)).fetchone()
                rows = [(t0, last[1]), (time.time(), last[1])] if last else []
            res["pos"][ax] = rows[:: max(1, len(rows) // 600)]
    return res


@app.get("/api/ops")
def ops(n: int = 15):
    db, _ = _motion_db()
    with db:
        rows = db.execute("SELECT axis, kind, target_mm, velocity, t_start, t_end, result, error, tag FROM ops "
                          "ORDER BY op_id DESC LIMIT ?", (n,)).fetchall()
    keys = ["axis", "kind", "target", "velocity", "t_start", "t_end", "result", "error", "tag"]
    return [dict(zip(keys, r)) for r in rows]


def _read_csv(path):
    try:
        with open(path, newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


@app.get("/api/run")
def run():
    """The newest pickup-test run: summary, recent pickups and ejects, its tip check frames."""
    dirs = sorted(glob.glob(os.path.join(DATA, "*_serverpickuptest")))
    if not dirs:
        return {"run": None}
    d = dirs[-1]
    pickups, ejects = _read_csv(os.path.join(d, "pickups.csv")), _read_csv(os.path.join(d, "ejects.csv"))
    seated = sum(1 for p in pickups if p.get("seated") == "True")
    keep = ["n", "time", "rack", "col", "seated", "deepest_zp", "push_s", "push_peak_nm", "fault", "server_message"]
    checks = sorted(glob.glob(os.path.join(d, "tipcheck", "*.jpg")))
    return {"run": os.path.basename(d), "pickups_n": len(pickups), "seated": seated,
            "pickups": [{k: p.get(k, "") for k in keep} for p in pickups[-12:]][::-1],
            "ejects": ejects[-12:][::-1],
            "tipchecks": [os.path.basename(c) for c in checks[-8:]][::-1]}


@app.get("/run-file/{run}/tipcheck/{name}")
def run_file(run: str, name: str):
    path = os.path.realpath(os.path.join(DATA, run, "tipcheck", name))
    if not path.startswith(os.path.realpath(DATA) + os.sep) or not os.path.isfile(path):
        raise HTTPException(404)
    return FileResponse(path)


@app.get("/api/tipqueue")
def tipqueue():
    try:
        with open(os.path.join(SCALE_CAL, "tip_queue.json")) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        return {"error": str(e)}


def _tail(path, n, max_bytes=400_000):
    """Last n lines of a (possibly huge) text file."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - max_bytes))
            return f.read().decode(errors="replace").splitlines()[-n:]
    except OSError:
        return []


@app.get("/api/log")
def log(n: int = 25):
    """blackbox.md action log, and the flat server's recent ERROR/WARNING lines."""
    actions = [l[2:] for l in _tail(config.BLACKBOX, n * 3) if l.startswith("- ")][-n:]
    errors = [l for l in _tail(SERVER_LOG, 4000) if "| ERROR" in l or "| WARNING" in l][-10:]
    return {"actions": actions[::-1], "server_errors": errors[::-1]}


def _camera(path, timeout=4):
    with urllib.request.urlopen(CAMERA + path, timeout=timeout) as r:
        return json.loads(r.read())


@app.get("/api/camera")
def camera():
    """Camera service status, tip-check settings and the latest tip check (proxied, so the page needs no CORS)."""
    try:
        status = _camera("/api/status")
    except Exception as e:
        return {"up": False, "error": f"{type(e).__name__}: {e}"}
    out = {"up": True, "status": status}
    try:
        out["tips"] = _camera("/api/settings").get("tips")
        out["last_check"] = _camera("/api/tips/last")
    except Exception:
        out["last_check"] = None
    return out


@app.get("/camera/tips-last.jpg")
def camera_tips_last():
    try:
        with urllib.request.urlopen(CAMERA + "/api/tips/last.jpg", timeout=4) as r:
            return Response(r.read(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except Exception:
        raise HTTPException(404, "no tip check yet")


@app.post("/api/pipettor/status")
def pipettor_status():
    """On demand only: PGVA / VAEM status through the pipettor service (a Modbus read on the server side)."""
    try:
        from application_services.client.pipettor_client import PipettorClient
        r = PipettorClient("localhost", "50051").get_status()
        return {"ok": True, "status": str(r)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "index.html"), headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to reach it from other machines")
    ap.add_argument("--port", type=int, default=8090)
    a = ap.parse_args()
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
