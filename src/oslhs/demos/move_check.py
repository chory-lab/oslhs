"""Live movement check through Festo's gateway: one small step per call, for a person watching the robot.

    uv run oslhs-move-check --rig <rig.toml> --run-dir runs/<name> status
    uv run oslhs-move-check --rig <rig.toml> --run-dir runs/<name> x            # X +20 mm and back
    steps: status, raise, x, y, xy, nudge, profile, enable

Every step moves at most 50 mm per move, X / Y only (Z only in "raise", upwards to the travel height), towards the
middle of the axis's travel. Each move is timed and its encoder read-back compared with the target. Records go to
--run-dir: blackbox.md (every call and read-back), manifest.md (one line per step), move_check.sqlite (moves,
torque samples). What each step checks (applied-motion / gateway changes):

    status   positions, drive state, GetTorque on every axis (gateway GetTorque, applied-motion read_torque)
    raise    ZP / ZG up to the travel height if they are not there (nothing else moves)
    x, y     +-20 mm and back at 50 mm/s: time per move, landing error (AM-1 no 0.5 s fault-text wait, AM-3 no
             power-stage drop, AM-4 target window: error within 0.05 mm)
    xy       X and Y together (concurrent grouping), diagonal 20 mm and back
    nudge    0.3 mm X correction and back: it must actually move (AM-4: the drive's default +-0.6 mm window ignored it)
    profile  30 mm X move at 100 % and at 25 % acc / dec, torque sampled: gentler start / stop (AM-8)
    enable   Home(force=False) with every axis referenced: re-enables, nothing moves (AM-5 / gateway home-force)
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

from oslhs.rig import RigConfigError, load_rig

STEPS = ("status", "raise", "x", "y", "xy", "nudge", "profile", "enable")
XY_LIMITS = {"X": (10.0, 480.0), "Y": (10.0, 380.0)}   # stay well inside the travel
TOL = 0.05


class Check:
    def __init__(self, rig, run_dir: Path):
        from application_gateway.client.gantry_client import GantryClient

        self.g = GantryClient(rig.target)
        self.dir = run_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.dir / "move_check.sqlite", check_same_thread=False)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS moves (t REAL, step TEXT, axis_targets TEXT, speed REAL, profile TEXT,
            duration_s REAL, status TEXT, readback TEXT, error_mm TEXT, ok INTEGER);
        CREATE TABLE IF NOT EXISTS samples (t REAL, step TEXT, x REAL, y REAL, zp REAL, zg REAL, tq_x REAL,
            tq_y REAL, tq_zp REAL, tq_zg REAL);""")
        self.travel = {"ZP": float(rig.section("demo.lid_tips").get("travel_zp", 1.0)),
                       "ZG": float(rig.section("demo.lid_tips").get("travel_zg", 0.0))}

    def bb(self, text: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {text}"
        print(line, flush=True)
        with open(self.dir / "blackbox.md", "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def mf(self, text: str) -> None:
        path = self.dir / "manifest.md"
        if not path.exists():
            path.write_text("# live movement check\n\n| time | step | result | detail |\n|---|---|---|---|\n",
                            encoding="utf-8")
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def pos(self) -> dict[str, float]:
        return {c.axis_name: round(c.position, 4) for c in self.g.get_location().coordinates}

    def torque(self) -> dict[str, float | None]:
        return {a.axis_name: (round(a.torque_nm, 4) if a.HasField("torque_nm") else None)
                for a in self.g.get_torque().axes}

    def status(self) -> dict:
        st = self.g.get_status()
        return {a.axis_name: {"homed": a.is_homed, "ready": a.ready_for_motion, "stopped": a.is_stopped,
                              "error": a.error} for a in st.axes}

    def move(self, step: str, targets: dict[str, float], speed: float, profile: dict | None = None) -> dict:
        for ax, v in targets.items():
            lo, hi = XY_LIMITS.get(ax, (-1e9, 1e9))
            if not lo <= v <= hi:
                raise SystemExit(f"refused: {ax} target {v} outside {lo}..{hi}")
        before = self.pos()
        for ax, v in targets.items():
            if ax in ("X", "Y") and abs(v - before[ax]) > 50.0:
                raise SystemExit(f"refused: {ax} move of {v - before[ax]:+.1f} mm is more than 50 mm")
        moves = [{ax: {"position": round(v, 4), "velocity": speed, "position_type": "absolute",
                       **({"profile": profile} if profile else {})}} for ax, v in targets.items()]
        t0 = time.time()
        resp = self.g.move_to(moves)
        dt = time.time() - t0
        early = self.pos()
        p = self.settled(early)
        if any(abs(p[ax] - early[ax]) > 0.005 for ax in targets):
            self.bb(f"   (read-back at 'done' {early}, still settling)")
        err = {ax: round(p[ax] - v, 4) for ax, v in targets.items()}
        ok = getattr(resp, "code", 0) == 0 and all(abs(e) <= TOL for e in err.values())
        status = str(resp).replace("\n", " ").strip() or "OK"
        self.db.execute("INSERT INTO moves VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (t0, step, json.dumps(targets), speed, json.dumps(profile), dt, status, json.dumps(p),
                         json.dumps(err), int(ok)))
        self.db.commit()
        self.bb(f"   move {targets} @ {speed} mm/s{' profile ' + json.dumps(profile) if profile else ''}: "
                f"{dt:.3f} s, status [{status}], read-back {p}, error {err} -> {'OK' if ok else 'CHECK'}")
        return {"dt": dt, "err": err, "ok": ok}

    def settled(self, p: dict[str, float], timeout_s: float = 0.5) -> dict[str, float]:
        """Read until two reads 30 ms apart agree within 5 um (the drive says 'done' inside its target window)."""
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            time.sleep(0.03)
            q = self.pos()
            if all(abs(q[k] - p[k]) <= 0.005 for k in p):
                return q
            p = q
        return p

    def sample(self, step: str, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                p, q = self.pos(), self.torque()
                self.db.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (time.time(), step, p.get("X"), p.get("Y"), p.get("ZP"), p.get("ZG"), q.get("X"),
                                 q.get("Y"), q.get("ZP"), q.get("ZG")))
            except Exception:  # noqa: BLE001, S110 - sampling never stops a move
                pass
            time.sleep(0.02)

    @staticmethod
    def away(v: float, d: float, ax: str) -> float:
        lo, hi = XY_LIMITS[ax]
        return v + d if v < (lo + hi) / 2 else v - d     # towards the middle of the travel


def run_step(c: Check, step: str) -> str:
    p = c.pos()
    if step == "status":
        st, tq = c.status(), c.torque()
        c.bb(f"position {p}\n   drives {st}\n   torque (N m) {tq}")
        bad = {k: v for k, v in st.items() if not (v["homed"] and v["ready"]) or v["error"]}
        return f"drives not all referenced + ready: {bad}" if bad else "all referenced and ready"
    if step == "raise":
        todo = {ax: up for ax, up in c.travel.items() if p[ax] > up + 0.1}   # only Z deeper than travel moves (up)
        for ax, up in todo.items():
            c.move(step, {ax: up}, 20.0)
        return f"raised {todo}" if todo else "already at travel height"
    if p["ZP"] > c.travel["ZP"] + 0.5 or p["ZG"] > c.travel["ZG"] + 0.5:   # Z grows downwards
        raise SystemExit(f"Z not at travel height ({p}): run the 'raise' step first")
    if step in ("x", "y"):
        ax = step.upper()
        start, tgt = p[ax], round(c.away(p[ax], 20.0, ax), 3)
        a = c.move(step, {ax: tgt}, 50.0)
        b = c.move(step, {ax: start}, 50.0)
        return f"{ax} {start} -> {tgt} -> {start}: {a['dt']:.2f} s / {b['dt']:.2f} s, errors {a['err']} {b['err']}"
    if step == "xy":
        tx, ty = round(c.away(p["X"], 20.0, "X"), 3), round(c.away(p["Y"], 20.0, "Y"), 3)
        a = c.move(step, {"X": tx, "Y": ty}, 50.0)
        b = c.move(step, {"X": p["X"], "Y": p["Y"]}, 50.0)
        return f"diagonal and back: {a['dt']:.2f} s / {b['dt']:.2f} s, errors {a['err']} {b['err']}"
    if step == "nudge":
        tgt = round(p["X"] + 0.3, 4)
        a = c.move(step, {"X": tgt}, 10.0)
        b = c.move(step, {"X": p["X"]}, 10.0)
        moved = abs(a["err"]["X"]) <= TOL   # landed on the 0.3 mm target (settled read-back)
        return f"0.3 mm X nudge {'moved' if moved else 'DID NOT MOVE'}: errors {a['err']} {b['err']}"
    if step == "profile":
        start, tgt = p["X"], round(c.away(p["X"], 30.0, "X"), 3)
        out = []
        for prof in (None, {"acc_pct": 25, "dec_pct": 25}):
            stop = threading.Event()
            th = threading.Thread(target=c.sample, args=(f"profile_{'25' if prof else '100'}", stop), daemon=True)
            th.start()
            a = c.move(step, {"X": tgt}, 100.0, prof)
            time.sleep(0.3)
            stop.set()
            th.join(1)
            c.move(step, {"X": start}, 100.0)
            out.append(f"{'25 %' if prof else '100 %'}: {a['dt']:.2f} s, error {a['err']['X']:+.4f}")
        return "; ".join(out) + " (torque / position samples in move_check.sqlite)"
    if step == "enable":
        st = c.status()
        if not all(v["homed"] for v in st.values()):
            raise SystemExit(f"refused: not every axis is referenced, Home would run a reference move: {st}")
        resp = c.g.home(force=False)
        q = c.pos()
        moved = {k: round(q[k] - p[k], 3) for k in p if abs(q[k] - p[k]) > 0.05}
        c.bb(f"   home(force=False): [{str(resp).strip() or 'OK'}], moved {moved or 'nothing'}, drives {c.status()}")
        return "nothing moved" if not moved else f"MOVED {moved}"
    raise SystemExit(f"unknown step {step}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("steps", nargs="+", choices=STEPS)
    ap.add_argument("--rig", help="rig.toml (default: $OSLHS_RIG)")
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--port", type=int)
    a = ap.parse_args(argv)
    if not os.environ.get("RIG_WHY"):
        print("set RIG_WHY first", file=sys.stderr)
        return 2
    try:
        rig = load_rig(a.rig)
    except (RigConfigError, OSError) as e:
        print(f"rig config: {e}", file=sys.stderr)
        return 2
    if a.port:
        rig.port = a.port
    c = Check(rig, a.run_dir)
    for step in a.steps:
        c.bb(f"## {step} (why: {os.environ['RIG_WHY']})")
        try:
            result = run_step(c, step)
        except SystemExit as e:
            result = f"STOPPED: {e}"
            c.bb(result)
            c.mf(f"| {time.strftime('%H:%M:%S')} | {step} | stopped | {e} |")
            return 1
        c.bb(f"RESULT {step}: {result}")
        c.mf(f"| {time.strftime('%H:%M:%S')} | {step} | done | {result} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
