"""Phone jog / waypoint app on Festo's application gateway: drive the gantry from a phone on the local network.

    uv run --extra gateway --extra webserver oslhs-jog --rig <rig.toml>        # gateway already running
    uv run --extra gateway --extra webserver oslhs-demo-sim jog                # try it on the simulated rig

Then open http://<this-machine's-lan-ip>:8420/ on a phone on the same network.

Same HTTP API and page (static/jog_mobile.html) as the original jog_server.py, which drives the rig through the PLR
fork and the old flat server; this one talks to Festo's gateway and takes everything machine-specific from rig.toml:
tool offsets for the world coordinates ([frame]), the deck waypoints offered in the dropdown ([deck]) and the jog
settings ([jog]).

Every action (jog step, tool toggle, grip, tip pickup / eject, home, waypoint, recording start / stop) is appended as
one JSON line to a per-session log (<sessions>/<timestamp>.jsonl) and to <sessions>/jog.sqlite (table jog_events),
with machine and world coordinates and the active recording. Saving a waypoint never changes the rig's waypoints:
the session log is the record; copy the values you accept into the waypoints file (README, Calibration).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sqlite3
import sys
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from oslhs.rig import Rig, load_rig

STATIC_DIR = Path(__file__).parent / "static"
JOG_DEFAULTS = {"port": 8420, "speed": 100.0, "timeout_s": 5, "step_sizes": [0.25, 1, 5, 10, 25, 50], "step_index": 2,
                "pickup_duration_s": 1.0, "sessions": "jog_sessions"}
LINE_RULES = {"tips": 8.95, "deep": None}   # site prefix -> nominal column pitch (mm) checked when both ends are saved
PITCH_TOL_MM, TURN_TOL_MM, JUMP_TOL_MM = 0.05, 0.10, 0.30
AXES = ("X", "Y", "ZP", "ZG")


class JogState:
    def __init__(self, rig: Rig):
        from application_gateway.client.gantry_client import GantryClient
        from application_gateway.client.gripper_client import GripperClient
        from application_gateway.client.pipettor_client import PipettorClient

        self.rig = rig
        self.cfg = {**JOG_DEFAULTS, **rig.section("jog")}
        self.gantry = GantryClient(rig.target)
        self.gripper = GripperClient(rig.target)
        self.pipettor = PipettorClient(rig.target)
        self.step_index = int(self.cfg["step_index"])
        self.z_axis = "ZP"
        self.gripper_closed = False
        self.tips_attached = False
        self.recording: dict | None = None
        self.last_position: dict | None = None
        self.sessions = Path(self.cfg["sessions"])
        if not self.sessions.is_absolute():
            self.sessions = rig.path.parent / self.sessions
        self.sessions.mkdir(parents=True, exist_ok=True)
        self.session_file = self._new_session_file()
        self.db = None
        try:
            self.db = sqlite3.connect(self.sessions / "jog.sqlite", check_same_thread=False)
            self.db.execute("CREATE TABLE IF NOT EXISTS jog_events (id INTEGER PRIMARY KEY, session TEXT, ts TEXT, "
                            "type TEXT, label TEXT, waypoint TEXT, x REAL, y REAL, zp REAL, zg REAL, "
                            "recording_id TEXT, record TEXT)")
            self.db.commit()
        except sqlite3.Error as e:
            print(f"[db] open failed: {e}")
        self.lock = asyncio.Lock()

    @property
    def step_sizes(self) -> list[float]:
        return [float(v) for v in self.cfg["step_sizes"]]

    @property
    def step_size(self) -> float:
        return self.step_sizes[self.step_index]

    def _new_session_file(self) -> Path:
        return self.sessions / f"{datetime.now().strftime('%Y-%m-%dT%H-%M-%S')}.jsonl"

    def machine(self) -> dict[str, float]:
        return {c.axis_name: c.position for c in self.gantry.get_location().coordinates}

    def status(self) -> dict:
        try:
            m = self.machine()
            world = {}
            for tool in ("pipettor", "gripper"):
                if tool in self.rig.frame.tools:
                    x, y, z = self.rig.frame.to_world(m, tool)
                    world[f"world_{tool}"] = {"x": x, "y": y, "z": z}
            self.last_position = {"machine": m, **world}
            stale = False
        except Exception as e:  # noqa: BLE001 - a latched fault must not break every status poll
            print(f"[STATUS] get_location failed ({e}), reporting last known position")
            zero = {"x": 0.0, "y": 0.0, "z": 0.0}
            self.last_position = self.last_position or {"machine": dict.fromkeys(AXES, 0.0),
                                                        "world_pipettor": zero, "world_gripper": zero}
            stale = True
        return {**self.last_position, "position_stale": stale, "step_size": self.step_size,
                "active_tool": self.z_axis, "gripper_closed": self.gripper_closed,
                "tips_attached": self.tips_attached}

    def log(self, event_type: str, label: str | None = None, **extra) -> dict:
        record = {"ts": datetime.now().isoformat(timespec="seconds"), "type": event_type, **self.status()}
        if label is not None:
            record["label"] = label
        record["recording_id"] = self.recording["id"] if self.recording else None
        record["recording_label"] = self.recording["label"] if self.recording else None
        record.update(extra)
        try:
            with open(self.session_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except OSError as e:
            print(f"[session] {e}")
        if self.db is not None:
            m = record.get("machine", {})
            try:
                self.db.execute("INSERT INTO jog_events (session, ts, type, label, waypoint, x, y, zp, zg, "
                                "recording_id, record) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                (self.session_file.name, record["ts"], event_type, record.get("label"),
                                 record.get("waypoint"), m.get("X"), m.get("Y"), m.get("ZP"), m.get("ZG"),
                                 record["recording_id"], json.dumps(record)))
                self.db.commit()
            except sqlite3.Error as e:
                print(f"[db] write failed: {e}")
        return record

    def read_events(self, predicate: Callable[[dict], bool]) -> list:
        if not self.session_file.exists():
            return []
        with open(self.session_file, encoding="utf-8") as f:
            return [e for e in (json.loads(line) for line in f if line.strip()) if predicate(e)]

    def jog_move(self, axis: str, direction: int) -> None:
        # "+" on the page is towards +x / the back (-Y) / up (-Z): machine Y and both Z axes grow towards the front
        # and downwards (oslhs.deck.frame).
        step = self.step_size * direction * (-1 if axis in ("Y", "ZP", "ZG") else 1)
        target = round(self.machine()[axis] + step, 3)
        resp = self.gantry.move_to([{axis: {"position": target, "velocity": float(self.cfg["speed"]),
                                            "position_type": "absolute"}}], timeout=int(self.cfg["timeout_s"]))
        if getattr(resp, "code", 0) != 0:
            raise RuntimeError(f"move {axis} -> {target}: {resp}")


state: JogState | None = None
RIG_PATH: str | None = None
PORT: int | None = None   # the port serve() listens on (the --port option, else [jog] port)
GATEWAY: tuple[str, int] | None = None   # (host, port) overriding [gateway], set by oslhs-demo-sim jog
SESSIONS: Path | None = None             # overrides [jog] sessions, set by oslhs-demo-sim jog


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global state
    rig = load_rig(RIG_PATH)
    if GATEWAY:
        rig.host, rig.port = GATEWAY
    if SESSIONS:
        rig.raw.setdefault("jog", {})["sessions"] = str(SESSIONS)
    state = JogState(rig)
    state.log("session_start", rig=str(state.rig.path), gateway=state.rig.target)
    print(f"\nJog app ready - open http://{_lan_ip()}:{PORT or state.cfg['port']}/ on your phone")
    print(f"Gateway {state.rig.target}; session log {state.session_file}\n")
    yield


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))   # UDP: no packet is sent, only picks the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


async def _run_hardware(action: str, fn: Callable[[], None], **log_extra):
    """Run a blocking gateway call off the event loop; after a failure, re-enable once (Home(force=False): no reference
    run for referenced axes) and retry, e.g. after the door's e-stop tripped while idle."""
    try:
        await asyncio.to_thread(fn)
    except Exception as e:  # noqa: BLE001
        print(f"[ESTOP?] {action} failed ({e}), re-enabling and retrying once...")
        try:
            await asyncio.to_thread(state.gantry.home, False)
        except Exception as home_err:
            raise HTTPException(503, f"{action} failed and recovery failed: {home_err}") from home_err
        try:
            await asyncio.to_thread(fn)
        except Exception as e2:
            raise HTTPException(503, f"{action} still failing after re-enable - is the door open / e-stop "
                                     f"active? ({e2})") from e2
        state.log("estop_recovered", label=action)
    return state.log(action, **log_extra)


class JogRequest(BaseModel):
    axis: str
    direction: int


class StepRequest(BaseModel):
    delta: int


class WaypointRequest(BaseModel):
    label: str
    name: str | None = None


class RecordLabelRequest(BaseModel):
    label: str


@app.get("/api/diagnostics")
async def diagnostics():
    try:
        st = await asyncio.to_thread(state.gantry.get_status)
    except Exception as e:
        raise HTTPException(503, f"get_status failed: {e}") from e
    return [{"axis": a.axis_name, "fault_present": bool(a.error), "current_fault_name": a.error,
             "operation_enabled": a.ready_for_motion, "referenced": a.is_homed, "stopped": a.is_stopped}
            for a in st.axes]


@app.get("/api/status")
async def get_status():
    async with state.lock:
        status = await asyncio.to_thread(state.status)
    return {**status, "recording": state.recording, "session_file": state.session_file.name}


@app.post("/api/jog")
async def jog(req: JogRequest):
    axis = state.z_axis if req.axis == "Z" else req.axis
    if axis not in AXES:
        raise HTTPException(400, f"unknown axis {req.axis}")
    if req.direction not in (1, -1):
        raise HTTPException(400, "direction must be 1 or -1")
    async with state.lock:
        return await _run_hardware("jog", lambda: state.jog_move(axis, req.direction), axis=axis,
                                   direction=req.direction)


@app.post("/api/step")
async def step(req: StepRequest):
    async with state.lock:
        state.step_index = max(0, min(len(state.step_sizes) - 1, state.step_index + req.delta))
        return state.log("step_change")


@app.post("/api/tool_toggle")
async def tool_toggle():
    async with state.lock:
        state.z_axis = "ZG" if state.z_axis == "ZP" else "ZP"
        return state.log("tool_toggle")


@app.post("/api/home")
async def home():
    """The recovery button: acknowledge faults and enable; referenced axes do not move (Home(force=False))."""
    async with state.lock:
        try:
            await asyncio.to_thread(state.gantry.home, False)
        except Exception as e:
            raise HTTPException(503, f"home failed: {e}") from e
        return state.log("home")


def _checked(call: Callable[[], object], on_ok: Callable[[], None] | None = None) -> Callable[[], None]:
    """Raise on a non-OK gateway status; on success run ``on_ok`` (state update) before the event is logged."""
    def run():
        resp = call()
        if getattr(resp, "code", 0) != 0:
            raise RuntimeError(str(resp))
        if on_ok:
            on_ok()
    return run


@app.post("/api/grip")
async def grip():
    async with state.lock:
        return await _run_hardware("grip", _checked(state.gripper.grip, lambda: setattr(state, "gripper_closed", True)))


@app.post("/api/release")
async def release():
    async with state.lock:
        return await _run_hardware("release", _checked(state.gripper.release, lambda: setattr(state, "gripper_closed", False)))


@app.post("/api/tips/pickup")
async def tips_pickup():
    async with state.lock:
        d = float(state.cfg["pickup_duration_s"])
        return await _run_hardware("tips_pickup", _checked(lambda: state.pipettor.pickup_tips(d),
                                                            lambda: setattr(state, "tips_attached", True)))


@app.post("/api/tips/eject")
async def tips_eject():
    async with state.lock:
        return await _run_hardware("tips_eject", _checked(state.pipettor.eject_tips, lambda: setattr(state, "tips_attached", False)))


def _latest_named(name: str) -> dict | None:
    evs = state.read_events(lambda e: e["type"] == "waypoint" and e.get("waypoint") == name)
    return evs[-1] if evs else None


def _line_checks(name: str) -> list:
    """Pitch / squareness of a column line once both of its ends (<site>.col0.<f>, <site>.col11.<f>) are saved."""
    parts = name.split(".")
    if len(parts) != 3 or parts[1] not in ("col0", "col11"):
        return []
    site, feature = parts[0], parts[2]
    a, b = _latest_named(f"{site}.col0.{feature}"), _latest_named(f"{site}.col11.{feature}")
    if not (a and b):
        return []
    (x0, y0), (x1, y1) = (a["machine"]["X"], a["machine"]["Y"]), (b["machine"]["X"], b["machine"]["Y"])
    pitch, turn = (x1 - x0) / 11, y1 - y0
    flags = [{"level": "info", "text": f"{site} line: pitch {pitch:.4f} mm, Y change col 0 -> 11 {turn:+.3f} mm"}]
    nominal = next((v for k, v in LINE_RULES.items() if site.startswith(k)), None)
    if nominal is not None and abs(pitch - nominal) > PITCH_TOL_MM:
        flags.append({"level": "warn", "text": f"{site}: pitch {pitch:.4f} mm is {pitch - nominal:+.3f} from nominal "
                      f"{nominal}: wrong labware definition, or a point jogged on the wrong column?"})
    if abs(turn) > TURN_TOL_MM:
        flags.append({"level": "warn", "text": f"{site}: Y changes {turn:+.2f} mm from col 0 to col 11 (limit "
                      f"{TURN_TOL_MM}): check the labware is seated flat and square, then re-jog both ends"})
    return flags


@app.get("/api/deck_waypoints")
async def deck_waypoints():
    pts = state.rig.waypoints
    return {"layout": state.rig.waypoints_source,
            "waypoints": [{"name": k, "site": k.split(".")[0], **{c: p.get(c) for c in (*AXES, "status")},
                           "saved_this_session": _latest_named(k) is not None} for k, p in sorted(pts.items())]}


@app.post("/api/waypoint")
async def save_waypoint(req: WaypointRequest):
    async with state.lock:
        if not req.name:
            return state.log("waypoint", label=req.label)
        cur = state.rig.waypoints.get(req.name)
        m = (await asyncio.to_thread(state.status))["machine"]
        delta = {ax: round(m[ax] - cur[ax], 3) for ax in AXES if cur.get(ax) is not None} if cur else None
        flags = []
        if delta is None:
            flags.append({"level": "info", "text": f"{req.name} is not in the rig's waypoints: a new waypoint"})
        else:
            xy = (delta.get("X", 0) ** 2 + delta.get("Y", 0) ** 2) ** 0.5
            if xy > JUMP_TOL_MM:
                flags.append({"level": "warn", "text": f"{req.name}: {xy:.2f} mm from the saved value (X "
                              f"{delta.get('X', 0):+.3f}, Y {delta.get('Y', 0):+.3f}): has the labware moved? check "
                              f"it is seated, or re-jog"})
        ev = state.log("waypoint", label=req.label or req.name, waypoint=req.name,
                       layout_value=cur and {ax: cur.get(ax) for ax in AXES}, delta=delta)
        flags += _line_checks(req.name)
        ev["flags"] = flags
        state.log("waypoint_checks", label=req.name, waypoint=req.name, flags=flags)
        return ev


@app.get("/api/waypoints")
async def list_waypoints():
    return state.read_events(lambda e: e["type"] == "waypoint")


@app.post("/api/record/start")
async def record_start(req: RecordLabelRequest):
    async with state.lock:
        if state.recording is not None:
            raise HTTPException(400, "a recording is already active")
        state.recording = {"id": uuid.uuid4().hex[:8], "label": req.label}
        return state.log("record_start", label=req.label)


@app.post("/api/record/stop")
async def record_stop():
    async with state.lock:
        if state.recording is None:
            raise HTTPException(400, "no active recording")
        ev = state.log("record_stop", label=state.recording["label"])
        state.recording = None
        return ev


@app.get("/api/recordings")
async def list_recordings():
    starts = state.read_events(lambda e: e["type"] == "record_start")
    stops = {e["recording_id"]: e for e in state.read_events(lambda e: e["type"] == "record_stop")}
    out = []
    for start in starts:
        rid = start["recording_id"]
        events = state.read_events(lambda e, rid=rid: e.get("recording_id") == rid)
        stop = stops.get(rid)
        out.append({"id": rid, "label": start["label"], "started_at": start["ts"],
                    "ended_at": stop["ts"] if stop else None, "active": stop is None, "event_count": len(events),
                    "waypoints": [e for e in events if e["type"] == "waypoint"]})
    return out


@app.post("/api/session/new")
async def new_session():
    async with state.lock:
        state.recording = None
        state.session_file = state._new_session_file()
        return state.log("session_start")


@app.get("/", response_class=HTMLResponse)
async def index():
    return (STATIC_DIR / "jog_mobile.html").read_text(encoding="utf-8")


def serve(rig_path: str | None, host: str = "0.0.0.0", port: int | None = None,
          gateway: tuple[str, int] | None = None, sessions: Path | None = None) -> None:
    import uvicorn

    global RIG_PATH, GATEWAY, SESSIONS, PORT
    RIG_PATH, GATEWAY, SESSIONS, PORT = rig_path, gateway, sessions, port
    rig = load_rig(rig_path)   # fail fast on a bad config, before the server starts
    if sys.platform == "win32":
        # SelectorEventLoop notices Ctrl+C promptly; the default ProactorEventLoop can ignore it under light traffic
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    uvicorn.run(app, host=host, port=port or int(rig.section("jog").get("port", JOG_DEFAULTS["port"])))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rig", default=os.environ.get("OSLHS_RIG"), help="rig.toml (default: $OSLHS_RIG)")
    ap.add_argument("--host", default="0.0.0.0", help="listen address (0.0.0.0 = reachable from the LAN)")
    ap.add_argument("--port", type=int)
    a = ap.parse_args(argv)
    serve(a.rig, a.host, a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
