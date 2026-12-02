"""Lid + tips demo: move a plate lid onto another plate and back, then pick up a column of tips and eject them.

Runs through Festo's application gateway (festo-dev-application-gateway) and reads everything machine-specific from
rig.toml (oslhs.rig). Try it in the simulator first:

    uv run --extra gateway oslhs-demo-sim lid-tips                      # simulated rig + gateway + this demo
    uv run --extra gateway oslhs-demo-lid-tips --rig <rig.toml> --live  # real rig, gateway already running

Sequence (sites from [demo.lid_tips]): lid <lid_from> -> <lid_to> (stacked) -> back; <tip_site> column 0 pickup;
eject. Every step's encoder read-back is checked; the first failed check stops the demo with nothing else moved.

Records (rule: every run writes a folder and SQLite): <out>/<stamp>_lid_tips/ with blackbox.md (every step, in time
order), manifest.md (plan + one line per step) and demo.sqlite (demo_runs / demo_steps / demo_samples).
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
from typing import Any

from oslhs.rig import Rig, RigConfigError, load_rig

DEFAULTS = {
    "lid_from": "deep0", "lid_to": "deep1", "tip_site": "tips0", "travel_zp": 1.0, "travel_zg": 0.0, "z_speed": 60.0,
    "xy_speed": 150.0, "eject_z_speed": 30.0, "approach_max_zp": 91.5, "seated_zp": 96.5, "eject_x_offset": -1.5,
    "eject_zp": 43.5, "pickup_duration_s": 1.0, "readback_tol": 0.1, "grip_settle_s": 0.5, "release_settle_s": 1.0,
}


class Stop(Exception):
    pass


class Run:
    """Run folder + SQLite. A record that cannot be written is printed and never stops the robot."""

    def __init__(self, out: Path, rig: Rig, live: bool, settings: dict[str, Any]):
        self.dir = out / f"{time.strftime('%Y%m%d_%H%M%S')}_lid_tips"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.bb_path, self.mf_path = self.dir / "blackbox.md", self.dir / "manifest.md"
        self.n = 0
        self.pos = dict
        self.db = None
        try:
            self.db = sqlite3.connect(self.dir / "demo.sqlite", check_same_thread=False)
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS demo_runs (run_id INTEGER PRIMARY KEY, started TEXT, ended TEXT, rig TEXT,
                live INTEGER, gateway TEXT, why TEXT, settings TEXT, waypoints TEXT, outcome TEXT);
            CREATE TABLE IF NOT EXISTS demo_steps (run_id INTEGER, n INTEGER, name TEXT, kind TEXT, target TEXT,
                t_start REAL, t_end REAL, duration_s REAL, response TEXT, readback TEXT, ok INTEGER, detail TEXT);
            CREATE TABLE IF NOT EXISTS demo_samples (run_id INTEGER, step INTEGER, t REAL, zp REAL, zg REAL,
                x REAL, y REAL);""")
        except sqlite3.Error as e:
            print(f"[db] open failed: {e}")
        self.run_id = self._db(
            "INSERT INTO demo_runs (started, rig, live, gateway, why, settings, waypoints) VALUES (?,?,?,?,?,?,?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"), str(rig.path), int(live), rig.target,
             os.environ.get("RIG_WHY", "(no RIG_WHY given)"), json.dumps(settings), json.dumps(rig.waypoints)))

    def _db(self, sql: str, params: tuple) -> int | None:
        if self.db is None:
            return None
        try:
            cur = self.db.execute(sql, params)
            self.db.commit()
            return cur.lastrowid
        except sqlite3.Error as e:
            print(f"[db] write failed: {e}")
            return None

    def _append(self, path: Path, text: str) -> None:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            print(f"[{path.name}] {e}")

    def bb(self, text: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {text}"
        print(line, flush=True)
        self._append(self.bb_path, line)

    def mf(self, text: str) -> None:
        self._append(self.mf_path, text)

    def step(self, name, kind, target, fn, check=None):
        self.n += 1
        t0 = time.time()
        self.bb(f"[{self.n:02d}] {name} {kind} target={target}")
        detail, ok, resp, rb = {}, True, None, None
        try:
            resp = fn()
        except Exception as e:  # noqa: BLE001 - any failure stops the demo
            ok, detail["error"] = False, f"{type(e).__name__}: {e}"
        t1 = time.time()
        if ok:
            rb = self.pos()
            err = check(rb, resp) if check else None
            if err:
                ok, detail["error"] = False, err
        resp_s = str(resp).replace("\n", " ").strip() if resp is not None else ""
        self.bb(f"     {'OK' if ok else 'FAIL'} {t1 - t0:.2f} s response=[{resp_s}] readback={rb} {detail or ''}")
        self.mf(f"| {self.n} | {name} | {time.strftime('%H:%M:%S', time.localtime(t0))} | "
                f"{time.strftime('%H:%M:%S', time.localtime(t1))} | {t1 - t0:.2f} | {'ok' if ok else 'FAIL'} | "
                f"{detail.get('error', '')} |")
        self._db("INSERT INTO demo_steps VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (self.run_id, self.n, name, kind, json.dumps(target), t0, t1, t1 - t0, resp_s, json.dumps(rb),
                  int(ok), json.dumps(detail)))
        if not ok:
            raise Stop(f"step {self.n} {name}: {detail.get('error')}")
        return resp

    def finish(self, outcome: str) -> None:
        self.bb(f"END {outcome}")
        self.mf(f"\nOutcome: {outcome}")
        self._db("UPDATE demo_runs SET ended = ?, outcome = ? WHERE run_id = ?",
                 (time.strftime("%Y-%m-%d %H:%M:%S"), outcome, self.run_id))


def run_demo(rig: Rig, live: bool, out: Path, only: str | None = None, confirm: bool = False) -> bool:
    """Run the demo against the gateway at ``rig.target``. Returns True when every step passed."""
    from application_gateway.client.gantry_client import GantryClient
    from application_gateway.client.gripper_client import GripperClient
    from application_gateway.client.pipettor_client import PipettorClient

    s = {**DEFAULTS, **rig.section("demo.lid_tips")}
    src, dst, tips = s["lid_from"], s["lid_to"], s["tip_site"]
    need = [f"{src}.cover.grip", f"{dst}.cover.release", f"{dst}.cover.grip_stacked", f"{src}.cover.release",
            f"{tips}.col0.seat"]
    rig.require(*need)
    wp = rig.waypoints
    tol = float(s["readback_tol"])

    g, grip, pip = GantryClient(rig.target), GripperClient(rig.target), PipettorClient(rig.target)
    run = Run(out, rig, live, s)

    def pos() -> dict[str, float]:
        return {c.axis_name: round(c.position, 3) for c in g.get_location().coordinates}
    run.pos = pos

    def at(targets):
        def chk(rb, _resp):
            bad = {k: round(rb[k] - v, 3) for k, v in targets.items() if abs(rb[k] - v) > tol}
            return f"read-back off by {bad}" if bad else None
        return chk

    def ok_status(_rb, resp):
        code = getattr(resp, "code", None)
        return None if code in (None, 0) else f"status {resp}"

    def mv(name, targets, speed):
        moves = [{ax: {"position": round(t, 3), "velocity": speed, "position_type": "absolute"}}
                 for ax, t in targets.items()]
        run.step(name, "move", targets, lambda: g.move_to(moves), check=at(targets))

    def raise_all():
        p = pos()
        for ax, up in (("ZP", s["travel_zp"]), ("ZG", s["travel_zg"])):
            if abs(p[ax] - up) > tol:
                mv(f"raise_{ax}", {ax: up}, s["z_speed"])

    def ask(what):
        if confirm and input(f"{what}: Enter = go, q = stop > ").strip().lower() == "q":
            raise Stop(f"stopped by the user before {what}")

    run.mf(f"# lid + tips demo ({'LIVE' if live else 'simulator'})\n\nrig: {rig.path}  \nwaypoints: "
           f"{rig.waypoints_source}  \ngateway: {rig.target}  \nwhy: {os.environ.get('RIG_WHY', '(no RIG_WHY given)')}"
           f"\n\nplan: lid {src} -> {dst} (stacked) -> {src}; {tips} col0 pickup -> eject\n\n"
           "| # | step | start | end | s | result | error |\n|---|---|---|---|---|---|---|")
    run.bb(f"settings {json.dumps(s)}")
    try:
        st = {a.axis_name: (a.is_homed, a.ready_for_motion, a.error) for a in g.get_status().axes}
        run.bb(f"start position {pos()}; drive status {st}")
        if not all(r for _, r, _ in st.values()):
            # After an e-stop the drives keep their reference: Home(force=False) only re-enables them. An axis that
            # has lost its reference would be homed, which the operator must start on purpose.
            if not all(h for h, _, _ in st.values()):
                raise Stop(f"an axis is not referenced ({st}); home the gantry first")
            p0 = pos()

            def no_motion(rb, _resp):
                moved = {k: round(rb[k] - p0[k], 3) for k in p0 if abs(rb[k] - p0[k]) > 0.3}
                return f"unexpected motion during enable {moved}" if moved else None
            run.step("enable_drives", "home(force=False)", None, lambda: g.home(force=False), check=no_motion)

        if only in (None, "lid"):
            for a, b, pick_name in ((src, dst, f"{src}.cover.grip"), (dst, src, f"{dst}.cover.grip_stacked")):
                pick, rel = wp[pick_name], wp[f"{b}.cover.release"]
                run.bb(f"## lid {a} -> {b} (pick ZG {pick['ZG']}, release ZG {rel['ZG']})")
                raise_all()
                run.step(f"lid_{a}_open", "gripper", None, grip.release, check=ok_status)
                mv(f"lid_{a}_xy", {"X": pick["X"], "Y": pick["Y"]}, s["xy_speed"])
                mv(f"lid_{a}_lower", {"ZG": pick["ZG"]}, s["z_speed"])
                ask(f"grip the lid on {a}")
                run.step(f"lid_{a}_grip", "gripper", None, grip.grip, check=ok_status)
                time.sleep(s["grip_settle_s"])
                mv(f"lid_{a}_lift", {"ZG": s["travel_zg"]}, s["z_speed"])
                mv(f"lid_to_{b}_xy", {"X": rel["X"], "Y": rel["Y"]}, s["xy_speed"])
                mv(f"lid_on_{b}_lower", {"ZG": rel["ZG"]}, s["z_speed"])
                run.step(f"lid_on_{b}_release", "gripper", None, grip.release, check=ok_status)
                time.sleep(s["release_settle_s"])
                mv(f"lid_on_{b}_raise", {"ZG": s["travel_zg"]}, s["z_speed"])

        if only in (None, "tips"):
            seat = wp[f"{tips}.col0.seat"]
            approach = round(min(seat["ZP"], s["approach_max_zp"]), 3)
            run.bb(f"## {tips} col0: X {seat['X']} Y {seat['Y']} seat ZP {seat['ZP']}, approach {approach}")
            raise_all()
            mv("tips_xy", {"X": seat["X"], "Y": seat["Y"]}, s["xy_speed"])
            mv("tips_approach", {"ZP": approach}, s["z_speed"])
            ask("the tip pickup")
            samples: list[tuple[float, dict[str, float]]] = []
            missed = [0]   # position reads that failed during the pickup
            stop = threading.Event()

            def sampler():
                while not stop.is_set():
                    try:
                        samples.append((time.time(), pos()))
                    except Exception:  # noqa: BLE001 - sampling must never stop the pickup
                        missed[0] += 1
                    time.sleep(0.02)
            th = threading.Thread(target=sampler, daemon=True)
            th.start()
            step_n = run.n + 1
            try:
                run.step("tips_pickup", "pipettor", s["pickup_duration_s"],
                         lambda: pip.pickup_tips(s["pickup_duration_s"]), check=ok_status)
            finally:
                stop.set()
                th.join(1)
                for t, p in samples:
                    run._db("INSERT INTO demo_samples VALUES (?,?,?,?,?,?,?)",
                            (run.run_id, step_n, t, p.get("ZP"), p.get("ZG"), p.get("X"), p.get("Y")))
            deepest = max((p["ZP"] for _, p in samples), default=None)
            drift = max((max(abs(p["X"] - seat["X"]), abs(p["Y"] - seat["Y"])) for _, p in samples), default=None)
            run.bb(f"     pickup samples: {len(samples)} ({missed[0]} failed reads), deepest ZP {deepest}, "
                   f"max X/Y drift {drift}")
            if deepest is None or deepest < s["seated_zp"]:
                raise Stop(f"not seated: deepest ZP {deepest} < {s['seated_zp']}")
            mv("tips_raise", {"ZP": s["travel_zp"]}, s["z_speed"])
            raise_all()
            mv("eject_xy", {"X": round(seat["X"] + s["eject_x_offset"], 3), "Y": seat["Y"]}, s["xy_speed"])
            mv("eject_lower", {"ZP": s["eject_zp"]}, s["eject_z_speed"])
            run.step("eject", "pipettor", None, pip.eject_tips, check=ok_status)
            mv("eject_raise", {"ZP": s["travel_zp"]}, s["eject_z_speed"])
        run.finish("complete")
        print(f"\nrun folder: {run.dir}")
        return True
    except Stop as e:
        run.finish(f"STOPPED: {e}")
        print(f"\nSTOPPED, nothing else moved: {e}\nrun folder: {run.dir}")
        return False
    except KeyboardInterrupt:
        run.finish("STOPPED: Ctrl+C")
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rig", help="rig.toml (default: $OSLHS_RIG)")
    ap.add_argument("--live", action="store_true", help="real hardware: needs calibrated = true and RIG_WHY")
    ap.add_argument("--host", help="override [gateway] host")
    ap.add_argument("--port", type=int, help="override [gateway] port")
    ap.add_argument("--only", choices=("lid", "tips"))
    ap.add_argument("--confirm", action="store_true", help="ask before the lid grip and before the pickup")
    ap.add_argument("--out", type=Path, default=Path("runs"), help="folder for run folders (default ./runs)")
    a = ap.parse_args(argv)
    try:
        rig = load_rig(a.rig)
    except (RigConfigError, OSError) as e:
        print(f"rig config: {e}", file=sys.stderr)
        return 2
    if a.host:
        rig.host = a.host
    if a.port:
        rig.port = a.port
    if a.live:
        if not rig.calibrated:
            print(f"{rig.path}: calibrated = false. Measure this machine's tool offsets and waypoints first "
                  "(README, Calibration), then set calibrated = true.", file=sys.stderr)
            return 2
        if not os.environ.get("RIG_WHY"):
            print("set RIG_WHY first: why this run is being made (it is recorded with the run)", file=sys.stderr)
            return 2
    try:
        return 0 if run_demo(rig, a.live, a.out, a.only, a.confirm) else 1
    except RigConfigError as e:
        print(f"rig config: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
