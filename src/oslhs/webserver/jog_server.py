"""
Web-based jog server: drive the Festo gantry from a phone on the local network.

Run:
    python jog_server.py                  # real hardware
    JOG_SIMULATE=1 python jog_server.py   # SimulatedGantryClient, no hardware

Then open http://<this-machine's-lan-ip>:8420/ on any device on the same network.

Every action (jog step, tool toggle, grip, tip pickup/eject, home, waypoint,
recording start/stop) is appended as one JSON line to a per-session log under
local/jog_sessions/<timestamp>.jsonl, tagged with machine + world coordinates
and (if one is active) a recording id/label. That log is the raw material for
later reviewing a batch of waypoints and proposing deck layout corrections -
this server does not attempt to solve deck geometry itself.
"""

import asyncio
import json
import os
import socket
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from pylabrobot.liquid_handling import LiquidHandler
from pylabrobot.liquid_handling.backends.festo.festo_backend import (
    FestoLiquidHandler,
    GripperTool,
    PipettorTool,
)
from pylabrobot.resources.festo.festo_deck import FestoDeck

from oslhs.config import JOG_SESSIONS; SESSIONS_DIR = Path(JOG_SESSIONS)  # (oslhs) was: Path("local/jog_sessions") (cwd-relative)
STATIC_DIR = Path(__file__).parent / "static"
PORT = 8420

lh: Optional[LiquidHandler] = None
backend: Optional[FestoLiquidHandler] = None
state_lock = asyncio.Lock()
gripper_closed = False
tips_attached = False
recording: Optional[dict] = None
session_file: Optional[Path] = None


def _lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def _new_session_file() -> Path:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return SESSIONS_DIR / f"{datetime.now().strftime('%Y-%m-%dT%H-%M-%S')}.jsonl"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global lh, backend, session_file
    simulate = os.environ.get("JOG_SIMULATE") == "1"
    lh = LiquidHandler(backend=FestoLiquidHandler(simulating=simulate), deck=FestoDeck())
    backend = lh.backend
    await lh.setup()
    backend._init_jog_state()

    session_file = _new_session_file()
    _log_event("session_start")

    print(f"\nJog server ready - open http://{_lan_ip()}:{PORT}/ on your phone")
    print(f"Session log: {session_file}\n")
    yield


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ========== Status / logging ==========

_last_known_position: Optional[dict] = None


def _status_dict() -> dict:
    global _last_known_position
    backend._init_jog_state()
    try:
        response = backend.gantry.get_location()
        coords = [c.position for c in response.coordinates]
        machine = {"ZP": coords[0], "ZG": coords[1], "X": coords[2], "Y": coords[3]}
        world_pipe = backend.convert_machine_coords_to_world_coords(machine, PipettorTool)
        world_grip = backend.convert_machine_coords_to_world_coords(machine, GripperTool)
        position = {
            "machine": machine,
            "world_pipettor": {"x": world_pipe.x, "y": world_pipe.y, "z": world_pipe.z},
            "world_gripper": {"x": world_grip.x, "y": world_grip.y, "z": world_grip.z},
        }
        _last_known_position = position
        stale = False
    except Exception as e:
        # get_location() can fail while a fault is latched on the drive (e.g. an
        # e-stop trip). This is called on every /api/status poll (every 800ms from
        # the phone UI) and from _log_event() inside every action endpoint, so
        # letting it raise here would make even a successful fault-clear/recovery
        # action 500 while building its own log entry. Fall back to the last known
        # position instead of raising.
        print(f"[STATUS] get_location failed ({e}), reporting last known position")
        position = _last_known_position or {
            "machine": {"ZP": 0.0, "ZG": 0.0, "X": 0.0, "Y": 0.0},
            "world_pipettor": {"x": 0.0, "y": 0.0, "z": 0.0},
            "world_gripper": {"x": 0.0, "y": 0.0, "z": 0.0},
        }
        stale = True
    return {
        **position,
        "position_stale": stale,
        "step_size": backend.jog_step_size,
        "active_tool": backend._jog_z_axis,
        "gripper_closed": gripper_closed,
        "tips_attached": tips_attached,
    }


def _log_event(event_type: str, label: Optional[str] = None, **extra) -> dict:
    record = {"ts": datetime.now().isoformat(timespec="seconds"), "type": event_type}
    record.update(_status_dict())
    if label is not None:
        record["label"] = label
    record["recording_id"] = recording["id"] if recording else None
    record["recording_label"] = recording["label"] if recording else None
    record.update(extra)
    with open(session_file, "a") as f:
        f.write(json.dumps(record) + "\n")
    return record


async def _run_hardware(action: str, fn: Callable[[], None], **log_extra):
    """Run a hardware-triggering action, recovering once from a latched fault.

    An e-stop trip (e.g. opening the door) can leave the drive's powerstage
    disabled/faulted. If that happens mid-move, festo_gantry already clears it
    on the next attempt. But if it trips while idle - no command in flight -
    nothing clears it, and the *next* command sent after closing the door hits
    a stale fault. Previously that meant restarting this whole server. Instead,
    on failure, do one acknowledge-faults-and-re-enable cycle (backend.gantry.home()
    with force=False is a no-op re-reference if axes are still referenced, so this
    doesn't home/move anything) and retry once before giving up.

    fn (and the recovery home() call) run via asyncio.to_thread rather than being
    called directly: they're blocking gRPC/Modbus calls, and calling them inline on
    this coroutine would freeze the single asyncio event loop - and therefore every
    other endpoint on this server, including /api/status - for however long they take.
    FestoLiquidHandler.JOG_TIMEOUT now bounds jog moves specifically (they used to be
    able to block forever if an axis slammed into a limit switch mid-jog), but even a
    bounded few-second block would otherwise stall the whole server on every single
    jog, not just the rare stuck one.
    """
    try:
        await asyncio.to_thread(fn)
    except Exception as e:
        print(f"[ESTOP?] {action} failed ({e}), attempting fault clear + retry...")
        try:
            await asyncio.to_thread(backend.gantry.home)
        except Exception as home_err:
            raise HTTPException(503, f"{action} failed and recovery failed: {home_err}") from home_err
        try:
            await asyncio.to_thread(fn)
        except Exception as e2:
            raise HTTPException(
                503, f"{action} still failing after fault clear - is the door open / e-stop active? ({e2})"
            ) from e2
        _log_event("estop_recovered", label=action)
    return _log_event(action, **log_extra)


def _read_events(predicate: Callable[[dict], bool]) -> list:
    if not session_file or not session_file.exists():
        return []
    events = []
    with open(session_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            event = json.loads(line)
            if predicate(event):
                events.append(event)
    return events


# ========== Request models ==========


class JogRequest(BaseModel):
    axis: str  # "X" | "Y" | "Z" ("Z" resolves to whichever tool axis is active)
    direction: int


class StepRequest(BaseModel):
    delta: int


class WaypointRequest(BaseModel):
    label: str
    name: Optional[str] = None   # ADDED 2026-11-08: deck waypoint name from the dropdown (log.db layout), e.g. tips0.col0.seat


class RecordLabelRequest(BaseModel):
    label: str


# ========== Status ==========


@app.get("/api/diagnostics")
async def get_diagnostics():
    """Live per-axis fault/diagnostic snapshot, read from each drive over the
    connection this server already holds open (no new connection to the hardware).
    Useful after any jog/action reports failure -- e.g. did it actually fault, or
    just time out with the drive still reporting itself healthy (see JOG_TIMEOUT)."""
    try:
        response = await asyncio.to_thread(backend.gantry.get_status)
    except Exception as e:
        raise HTTPException(503, f"get_status failed: {e}") from e
    return [
        {
            "axis": a.axis,
            "fault_present": a.fault_present,
            "current_fault_code": a.current_fault_code,
            "current_fault_name": a.current_fault_name,
            "operation_enabled": a.operation_enabled,
            "referenced": a.referenced,
            "last_fault_buffer_code": a.last_fault_buffer_code,
            "last_fault_buffer_name": a.last_fault_buffer_name,
        }
        for a in response.axes
    ]


@app.get("/api/status")
async def get_status():
    async with state_lock:
        status = _status_dict()
    status["recording"] = recording
    status["session_file"] = session_file.name if session_file else None
    return status


# ========== Motion ==========


@app.post("/api/jog")
async def jog(req: JogRequest):
    axis = backend._jog_z_axis if req.axis == "Z" else req.axis
    if axis not in ("X", "Y", "ZP", "ZG"):
        raise HTTPException(400, f"unknown axis {req.axis}")
    if req.direction not in (1, -1):
        raise HTTPException(400, "direction must be 1 or -1")
    async with state_lock:
        return await _run_hardware(
            "jog", lambda: backend._jog_move(axis, req.direction), axis=axis, direction=req.direction
        )


@app.post("/api/step")
async def step(req: StepRequest):
    async with state_lock:
        backend._init_jog_state()
        new_index = backend._jog_step_index + req.delta
        backend._jog_step_index = max(0, min(len(backend.JOG_STEP_SIZES) - 1, new_index))
        return _log_event("step_change")


@app.post("/api/tool_toggle")
async def tool_toggle():
    async with state_lock:
        backend._jog_z_axis = "ZG" if backend._jog_z_axis == "ZP" else "ZP"
        return _log_event("tool_toggle")


@app.post("/api/home")
async def home():
    async with state_lock:
        # backend.gantry.home() is itself the fault-clear/re-enable primitive
        # (acknowledge_faults + enable_powerstage, no physical re-home if axes
        # are still referenced) - this is the manual "recover from e-stop"
        # button, so a failure here is surfaced directly rather than retried.
        # Offloaded via to_thread since it's a blocking gRPC/Modbus call - see
        # _run_hardware's docstring for why that matters.
        try:
            await asyncio.to_thread(backend.gantry.home)
        except Exception as e:
            raise HTTPException(503, f"home failed: {e}") from e
        for axis in backend.machine_position:
            backend.machine_position[axis] = 0.0
        return _log_event("home")


# ========== Gripper / tips ==========


@app.post("/api/grip")
async def grip():
    def _do():
        global gripper_closed
        backend.grip()
        gripper_closed = True

    async with state_lock:
        return await _run_hardware("grip", _do)


@app.post("/api/release")
async def release():
    def _do():
        global gripper_closed
        backend.release()
        gripper_closed = False

    async with state_lock:
        return await _run_hardware("release", _do)


@app.post("/api/tips/pickup")
async def tips_pickup():
    def _do():
        global tips_attached
        backend.pipettor.pickup_tips(8)
        tips_attached = True

    async with state_lock:
        return await _run_hardware("tips_pickup", _do)


@app.post("/api/tips/eject")
async def tips_eject():
    def _do():
        global tips_attached
        backend.pipettor.eject_tips()
        tips_attached = False

    async with state_lock:
        return await _run_hardware("tips_eject", _do)


# ========== Waypoints ==========


# ADDED 2026-11-08 (user): the jog server knows the deck layout (log.db waypoints, protocols/deck_db.py), offers its
# waypoints in a dropdown, logs each save under the waypoint's exact name, compares it with the layout's current value
# and, once both ends of a column line (<site>.col0.<f> / <site>.col11.<f>) are saved this session, checks the line.
# It never writes the layout: the session log stays the raw record (solve / save / verify / promote come after).
DECK_LAYOUT = os.environ.get("JOG_DECK_LAYOUT", "TB")
pass  # (oslhs) removed: sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocols"))
LINE_RULES = {          # site prefix -> nominal column pitch (mm, None = no pitch check)
    "tips": 8.95,       # TB tips1 8.951, tips0 after the 2026-11-06 fix 8.929 (user: not quite 9 mm)
    "deep": None,
}
PITCH_TOL_MM = 0.05     # pitch this far off nominal: wrong labware definition or a point jogged on the wrong column
TURN_TOL_MM = 0.10      # Y change col 0 -> 11 beyond this: labware turned (or a bad jog)
JUMP_TOL_MM = 0.30      # this far from the layout's current value: labware moved since it was saved (or a bad jog)


def _deck_points() -> dict:
    try:
        from oslhs.deck import deck_db
        return deck_db.load(DECK_LAYOUT)
    except Exception as e:
        print(f"[DECK] could not read layout {DECK_LAYOUT}: {e}")
        return {}


def _latest_named(name: str) -> Optional[dict]:
    evs = _read_events(lambda e: e["type"] == "waypoint" and e.get("waypoint") == name)
    return evs[-1] if evs else None


def _line_checks(name: str) -> list:
    """Flags for the column line `name` belongs to, once both of its ends are saved in this session."""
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
                      f"{nominal} -- wrong labware definition, or a point jogged on the wrong column?"})
    if abs(turn) > TURN_TOL_MM:
        flags.append({"level": "warn", "text": f"{site}: Y changes {turn:+.2f} mm from col 0 to col 11 (limit "
                      f"{TURN_TOL_MM}) -- check the labware is seated flat and square, then re-jog both ends"})
    return flags


@app.get("/api/deck_waypoints")
async def deck_waypoints():
    pts = _deck_points()
    return {"layout": DECK_LAYOUT,
            "waypoints": [{"name": k, "site": k.split(".")[0], **{c: p.get(c) for c in ("X", "Y", "ZP", "ZG", "status")},
                           "saved_this_session": _latest_named(k) is not None} for k, p in sorted(pts.items())]}


@app.post("/api/waypoint")
async def save_waypoint(req: WaypointRequest):
    async with state_lock:
        # return _log_event("waypoint", label=req.label)  # ORIGINAL
        if not req.name:
            return _log_event("waypoint", label=req.label)
        cur = _deck_points().get(req.name)
        m = _status_dict()["machine"]
        delta = ({ax: round(m[ax] - cur[ax], 3) for ax in ("X", "Y", "ZP", "ZG") if cur.get(ax) is not None}
                 if cur else None)
        flags = []
        if delta is None:
            flags.append({"level": "info", "text": f"{req.name} is not in layout {DECK_LAYOUT}: a new waypoint"})
        else:
            xy = (delta.get("X", 0) ** 2 + delta.get("Y", 0) ** 2) ** 0.5
            if xy > JUMP_TOL_MM:
                flags.append({"level": "warn", "text": f"{req.name}: {xy:.2f} mm from {DECK_LAYOUT}'s value (X "
                              f"{delta.get('X', 0):+.3f}, Y {delta.get('Y', 0):+.3f}) -- has the labware moved? check "
                              f"it is seated, or re-jog"})
        ev = _log_event("waypoint", label=req.label or req.name, waypoint=req.name, deck_layout=DECK_LAYOUT,
                        layout_value=cur and {ax: cur.get(ax) for ax in ("X", "Y", "ZP", "ZG")}, delta=delta)
        flags += _line_checks(req.name)
        ev["flags"] = flags
        _log_event("waypoint_checks", label=req.name, waypoint=req.name, flags=flags)
        return ev


@app.get("/api/waypoints")
async def list_waypoints():
    return _read_events(lambda e: e["type"] == "waypoint")


# ========== Multi-step recordings ==========
# A recording just tags every event between /record/start and /record/stop with
# a shared recording_id, so a whole sequence of jogs/waypoints/actions ("pick up
# tips from rack 0") can be reviewed as one bracketed group later.


@app.post("/api/record/start")
async def record_start(req: RecordLabelRequest):
    global recording
    async with state_lock:
        if recording is not None:
            raise HTTPException(400, "a recording is already active")
        recording = {"id": uuid.uuid4().hex[:8], "label": req.label}
        return _log_event("record_start", label=req.label)


@app.post("/api/record/stop")
async def record_stop():
    global recording
    async with state_lock:
        if recording is None:
            raise HTTPException(400, "no active recording")
        event = _log_event("record_stop", label=recording["label"])
        recording = None
        return event


@app.get("/api/recordings")
async def list_recordings():
    starts = _read_events(lambda e: e["type"] == "record_start")
    stops = {e["recording_id"]: e for e in _read_events(lambda e: e["type"] == "record_stop")}
    result = []
    for start in starts:
        rid = start["recording_id"]
        events = _read_events(lambda e, rid=rid: e.get("recording_id") == rid)
        stop = stops.get(rid)
        result.append({
            "id": rid,
            "label": start["label"],
            "started_at": start["ts"],
            "ended_at": stop["ts"] if stop else None,
            "active": stop is None,
            "event_count": len(events),
            "waypoints": [e for e in events if e["type"] == "waypoint"],
        })
    return result


@app.post("/api/session/new")
async def new_session():
    global session_file, recording
    async with state_lock:
        recording = None
        session_file = _new_session_file()
        return _log_event("session_start")


# ========== Frontend ==========


@app.get("/", response_class=HTMLResponse)
async def index():
    return (STATIC_DIR / "jog_mobile.html").read_text()


if __name__ == "__main__":
    import uvicorn

    if sys.platform == "win32":
        # ProactorEventLoop (Windows default) only checks for signals like Ctrl+C
        # when a proactor I/O op completes, so it can sit ignoring Ctrl+C for a
        # long time under light traffic. SelectorEventLoop polls with a timeout
        # and notices signals promptly. No subprocess/pipe support needed here.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    uvicorn.run(app, host="0.0.0.0", port=PORT)
