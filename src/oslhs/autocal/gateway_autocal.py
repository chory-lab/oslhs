"""Tip-rack autocalibration through Festo's application gateway: find each tip-rack corner column's true centre by
shallow torque probes, and suggest (or apply) corrected waypoints.

    uv run oslhs-demo-sim autocal --rack-offset 0.3,-0.2                 # simulated rig, racks moved by a known amount
    uv run oslhs-autocal --rig <rig.toml> --live --confirm               # real rig: head EMPTY (no tips), gateway up
    uv run oslhs-autocal --rig <rig.toml> --live --apply tips0.col0      # one corner, then write it to waypoints.json

Method (the rig's grid_probe.py "flood" search, unchanged; README of docs/tip_autocal.md):
  - A probe: X / Y to the point at hover_zp (89.5), ZP down to probe_zp (91.5) at 2 mm/s, hold dwell_s, back up.
    The nozzles never reach the tip collars (rim jam 92.6+, collar ~93.3), so no tip is picked up and nothing jams.
  - Score = mean ZP torque over ZP score_lo..score_hi (the last 0.3 mm and the hold). Off-centre nozzles ride the
    rims (0.02-0.055 N m); centred ones pass clear (< clear_nm, 0.015).
  - Walk downhill on a 0.25 mm lattice from the waypoint (X / Y side torque as a direction hint) to a clear point,
    flood-fill the clear window, bisect its four edges twice (0.0625 mm), centre = middle of the edges.
Torque comes from the gateway's GetTorque (applied-motion EdconAxis.read_torque, PNU 11070), polled with
GetLocation by a background sampler while the probe runs.

Corners: <site>.col0.<action> and <site>.col11.<action> of each tip rack ([autocal] corners, default tips0 / tips1,
action "seat"). Columns 1-10 are interpolated from the two corners by whatever reads the waypoints, so calibrating
the corners calibrates every column. Waypoints are never changed without --apply (JSON waypoints only; a backup is
written first); every run writes waypoints_suggested.json either way.

Records: runs/<stamp>_autocal/ with blackbox.md, manifest.md, autocal.sqlite (autocal_runs, autocal_points,
autocal_samples) and waypoints_suggested.json.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

from oslhs.rig import Rig, RigConfigError, load_rig

DEFAULTS: dict[str, Any] = {
    "corners": ["tips0.col0", "tips0.col11", "tips1.col0", "tips1.col11"],
    "action": "seat",
    "travel_zp": 1.0, "approach_zp": 80.0, "hover_zp": 89.5, "probe_zp": 91.5,
    "probe_speed": 2.0, "probe_timeout_s": 3, "dwell_s": 0.4, "score_lo": 91.2, "score_hi": 91.55,
    "clear_nm": 0.015, "step": 0.25, "max_r": 2.0, "max_probes": 80, "descent_probes": 40, "n_bisect": 2,
    "side_min": 0.015, "side_bonus": 0.005, "xy_speed": 150.0, "xy_tol": 0.08, "xy_tries": 3,
    "xy_max_correction": 1.0, "sample_hz": 40.0, "lock_shakers": False,
}
NOT_DEEPER_THAN = 92.0   # hard guard: no probe target below this ZP (rim jam 92.6+, collar ~93.3)


class Stop(Exception):
    pass


def _mean(v: list[float]) -> float:
    return sum(v) / len(v) if v else float("nan")


class Records:
    """Run folder (blackbox.md, manifest.md) + autocal.sqlite. A failed write is printed and never stops the robot."""

    def __init__(self, out: Path, rig: Rig, live: bool, s: dict[str, Any]):
        self.dir = out / f"{time.strftime('%Y%m%d_%H%M%S')}_autocal"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = None
        try:
            self.db = sqlite3.connect(self.dir / "autocal.sqlite", check_same_thread=False)
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS autocal_runs (run_id INTEGER PRIMARY KEY, started TEXT, ended TEXT, rig TEXT,
                live INTEGER, why TEXT, settings TEXT, outcome TEXT);
            CREATE TABLE IF NOT EXISTS autocal_corners (run_id INTEGER, corner TEXT, waypoint TEXT, wp_x REAL,
                wp_y REAL, center_dx REAL, center_dy REAL, suggested_x REAL, suggested_y REAL, width_x REAL,
                width_y REAL, n_clear INTEGER, n_probes INTEGER, result TEXT);
            CREATE TABLE IF NOT EXISTS autocal_points (run_id INTEGER, corner TEXT, k INTEGER, phase TEXT, t REAL,
                off_dx REAL, off_dy REAL, land_dx REAL, land_dy REAL, deepest_zp REAL, score REAL,
                n_readings INTEGER, max_nm REAL, side_x REAL, side_y REAL);
            CREATE TABLE IF NOT EXISTS autocal_samples (run_id INTEGER, t REAL, x REAL, y REAL, zp REAL, zg REAL,
                tq_zp REAL, tq_x REAL, tq_y REAL);""")
        except sqlite3.Error as e:
            print(f"[db] open failed: {e}")
        self.run_id = self.sql("INSERT INTO autocal_runs (started, rig, live, why, settings) VALUES (?,?,?,?,?)",
                               (time.strftime("%Y-%m-%d %H:%M:%S"), str(rig.path), int(live),
                                os.environ.get("RIG_WHY", "(no RIG_WHY given)"), json.dumps(s)))

    def sql(self, q: str, params: tuple, many: bool = False) -> int | None:
        if self.db is None:
            return None
        try:
            cur = self.db.executemany(q, params) if many else self.db.execute(q, params)
            self.db.commit()
            return cur.lastrowid
        except sqlite3.Error as e:
            print(f"[db] write failed: {e}")
            return None

    def _append(self, name: str, text: str) -> None:
        try:
            with open(self.dir / name, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            print(f"[{name}] {e}")

    def bb(self, text: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {text}"
        print(line, flush=True)
        self._append("blackbox.md", line)

    def mf(self, text: str) -> None:
        self._append("manifest.md", text)


class Sampler:
    """Polls GetLocation + GetTorque in the background; samples(t0, t1) returns those in a time window."""

    def __init__(self, gantry, hz: float, rec: Records):
        self.g, self.period, self.rec = gantry, 1.0 / hz, rec
        self.rows: list[tuple[float, dict[str, float], dict[str, float | None]]] = []
        self.failed = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stop.is_set():
            t0 = time.time()
            try:
                pos = {c.axis_name: c.position for c in self.g.get_location().coordinates}
                tq = {a.axis_name: (a.torque_nm if a.HasField("torque_nm") else None)
                      for a in self.g.get_torque(["ZP", "X", "Y"]).axes}
                t = time.time()
                with self.lock:
                    self.rows.append((t, pos, tq))
            except Exception:  # noqa: BLE001 - sampling must never stop a probe; counted and reported
                self.failed += 1
            self.stop.wait(max(0.0, self.period - (time.time() - t0)))

    def start(self) -> None:
        self.th.start()

    def close(self) -> None:
        self.stop.set()
        self.th.join(2)
        with self.lock:
            rows = list(self.rows)
        self.rec.sql("INSERT INTO autocal_samples VALUES (?,?,?,?,?,?,?,?,?)",
                     [(self.rec.run_id, t, p.get("X"), p.get("Y"), p.get("ZP"), p.get("ZG"), q.get("ZP"), q.get("X"),
                       q.get("Y")) for t, p, q in rows], many=True)

    def window(self, t0: float, t1: float):
        with self.lock:
            return [r for r in self.rows if t0 <= r[0] <= t1]


class Autocal:
    def __init__(self, rig: Rig, s: dict[str, Any], rec: Records):
        from application_gateway.client.gantry_client import GantryClient

        if s["probe_zp"] > NOT_DEEPER_THAN or s["hover_zp"] >= s["probe_zp"]:
            raise RigConfigError(f"[autocal] probe_zp {s['probe_zp']} must be above (smaller than) {NOT_DEEPER_THAN} "
                                 f"and below hover_zp {s['hover_zp']}")
        self.rig, self.s, self.rec = rig, s, rec
        self.g = GantryClient(rig.target)
        self.sampler = Sampler(self.g, float(s["sample_hz"]), rec)
        self.k = 0

    # --- motion ----------------------------------------------------------------------------------------------
    def pos(self) -> dict[str, float]:
        return {c.axis_name: c.position for c in self.g.get_location().coordinates}

    def move(self, targets: dict[str, float], speed: float, timeout: int | None = None, check: bool = True) -> None:
        if "ZP" in targets and targets["ZP"] > NOT_DEEPER_THAN:
            raise Stop(f"refused: ZP target {targets['ZP']} is deeper than {NOT_DEEPER_THAN}")
        moves = [{ax: {"position": round(v, 4), "velocity": speed, "position_type": "absolute"}}
                 for ax, v in targets.items()]
        resp = self.g.move_to(moves, timeout=timeout)
        if getattr(resp, "code", 0) != 0 and check:
            raise Stop(f"move {targets} failed: {resp}")
        if check:
            p = self.pos()
            off = {ax: round(p[ax] - v, 3) for ax, v in targets.items() if abs(p[ax] - v) > 0.1}
            if off:
                raise Stop(f"move {targets}: read-back off by {off}")

    def settled(self, timeout_s: float = 0.5) -> dict[str, float]:
        """Position once it stops changing: the drive reports 'done' on entering its target window, then settles."""
        p, t0 = self.pos(), time.time()
        while time.time() - t0 < timeout_s:
            time.sleep(0.03)
            q = self.pos()
            if all(abs(q[k] - p[k]) <= 0.005 for k in ("X", "Y")):
                return q
            p = q
        return p

    def land_xy(self, x: float, y: float) -> dict[str, float]:
        """Bring X / Y to (x, y) within xy_tol, re-aiming by the landing error (it repeats) up to xy_tries times."""
        cx, cy = x, y
        p = self.pos()
        for _ in range(int(self.s["xy_tries"])):
            self.move({"X": cx, "Y": cy}, float(self.s["xy_speed"]), check=False)
            p = self.settled()
            dx, dy = p["X"] - x, p["Y"] - y
            if max(abs(dx), abs(dy)) > float(self.s["xy_max_correction"]):
                raise Stop(f"X/Y landed {dx:+.3f}/{dy:+.3f} mm off ({x:.3f}, {y:.3f}): the move did not run")
            if abs(dx) <= self.s["xy_tol"] and abs(dy) <= self.s["xy_tol"]:
                break
            cx, cy = cx - dx, cy - dy
        return p

    # --- one probe -------------------------------------------------------------------------------------------
    def probe(self, corner: str, wx: float, wy: float, phase: str, dx: float, dy: float) -> dict[str, Any]:
        s = self.s
        self.k += 1
        if abs(self.pos()["ZP"] - s["hover_zp"]) > 0.2:
            self.move({"ZP": s["hover_zp"]}, 10.0)
        land = self.land_xy(wx + dx, wy + dy)
        t0 = time.time()
        self.move({"ZP": s["probe_zp"]}, float(s["probe_speed"]), timeout=int(s["probe_timeout_s"]), check=False)
        time.sleep(float(s["dwell_s"]))
        t1 = time.time()
        deep = self.pos()["ZP"]
        self.move({"ZP": s["hover_zp"]}, 10.0)
        time.sleep(0.1)
        win = self.sampler.window(t0, t1 + 0.05)
        band = [q["ZP"] for _, p, q in win if q.get("ZP") is not None and s["score_lo"] <= p["ZP"] <= s["score_hi"]]
        before = self.sampler.window(t0 - 0.6, t0)
        end = self.sampler.window(t1 - 0.3, t1 + 0.05)

        def side(ax: str) -> float:
            return round(_mean([q[ax] for _, _, q in end if q.get(ax) is not None])
                         - _mean([q[ax] for _, _, q in before if q.get(ax) is not None]), 4)
        row = {"k": self.k, "phase": phase, "t": t0, "off_dx": round(dx, 4), "off_dy": round(dy, 4),
               "land_dx": round(land["X"] - wx, 4), "land_dy": round(land["Y"] - wy, 4), "deepest_zp": deep,
               "score": round(_mean(band), 4) if band else float("nan"), "n_readings": len(band),
               "max_nm": round(max((q["ZP"] for _, _, q in win if q.get("ZP") is not None), default=float("nan")), 4),
               "side_x": side("X"), "side_y": side("Y")}
        self.rec.sql("INSERT INTO autocal_points VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (self.rec.run_id, corner, *row.values()))
        self.rec.bb(f"   {corner} k{self.k} {phase} {dx:+.3f}/{dy:+.3f} (landed {row['land_dx']:+.3f}/"
                    f"{row['land_dy']:+.3f}): score {row['score']:.4f} N m ({len(band)} readings), max "
                    f"{row['max_nm']:.4f}, deepest {deep:.2f}, side X {row['side_x']:+.4f} Y {row['side_y']:+.4f}")
        if len(band) < 3:
            self.rec.bb(f"   WARNING: only {len(band)} torque readings in the score band (sampler failures "
                        f"{self.sampler.failed})")
        return row

    # --- flood search (grid_probe.py flood, same rules) -------------------------------------------------------
    def corner(self, corner: str) -> dict[str, Any]:
        s = self.s
        name = f"{corner}.{s['action']}"
        self.rig.require(name)
        wp = self.rig.waypoints[name]
        wx, wy = float(wp["X"]), float(wp["Y"])
        step, max_r, clear_nm = float(s["step"]), float(s["max_r"]), float(s["clear_nm"])
        self.rec.bb(f"## {corner}: waypoint {name} X {wx} Y {wy}")
        self.move({"ZP": s["travel_zp"]}, 30.0)
        self.land_xy(wx, wy)
        self.move({"ZP": s["approach_zp"]}, 30.0)
        self.move({"ZP": s["hover_zp"]}, 5.0)

        known: dict[tuple[int, int], dict | None] = {}
        new = [0]

        def at(i: int, j: int) -> dict | None:
            if (i, j) in known:
                return known[(i, j)]
            if new[0] >= s["max_probes"]:
                raise Stop(f"{corner}: max_probes ({s['max_probes']}) reached")
            dx, dy = round(i * step, 4), round(j * step, 4)
            if abs(dx) > max_r or abs(dy) > max_r:
                return None
            new[0] += 1
            known[(i, j)] = self.probe(corner, wx, wy, "search", dx, dy)
            return known[(i, j)]

        def clear(r: dict | None) -> bool:
            return r is not None and not math.isnan(r["score"]) and r["score"] < clear_nm

        def hint(r: dict) -> tuple[int, int]:
            sx = (1 if r["side_x"] > 0 else -1) if not math.isnan(r["side_x"]) and abs(r["side_x"]) >= s["side_min"] else 0
            sy = (1 if r["side_y"] > 0 else -1) if not math.isnan(r["side_y"]) and abs(r["side_y"]) >= s["side_min"] else 0
            return sx, sy

        def ring(c: tuple[int, int], rad: int) -> list[tuple[int, int]]:
            return [(c[0] + di, c[1] + dj) for di in range(-rad, rad + 1) for dj in range(-rad, rad + 1)
                    if max(abs(di), abs(dj)) == rad]

        cur, stood = (0, 0), set()
        r = at(*cur)
        while not clear(r):
            if new[0] >= s["descent_probes"]:
                raise Stop(f"{corner}: no clear point within {s['descent_probes']} probes")
            stood.add(cur)
            hx, hy = hint(r)
            scored = [(at(*n), n) for n in ring(cur, 1) if n not in stood]
            scored = [(rr, n) for rr, n in scored if rr is not None and not math.isnan(rr["score"])]
            hit = [n for rr, n in scored if clear(rr)]
            if hit:
                cur = min(hit, key=lambda n: known[n]["score"])
                break

            def adj(rr: dict, n: tuple[int, int], hx: int = hx, hy: int = hy, c: tuple[int, int] = cur) -> float:
                return rr["score"] - s["side_bonus"] * (hx * (n[0] - c[0]) + hy * (n[1] - c[1]))
            best = min(scored, key=lambda t: adj(*t)) if scored else None
            if best is None or best[0]["score"] >= r["score"]:
                far = [(at(*n), n) for n in ring(cur, 2) if n not in stood]
                far = [(rr, n) for rr, n in far if rr is not None and not math.isnan(rr["score"])]
                hit = [n for rr, n in far if clear(rr)]
                if hit:
                    cur = min(hit, key=lambda n: known[n]["score"])
                    break
                lower = [(rr, n) for rr, n in far if rr["score"] < r["score"]]
                if not lower:
                    raise Stop(f"{corner}: local minimum {r['score']:.4f} N m at {cur[0] * step:+.2f}/"
                               f"{cur[1] * step:+.2f}, nothing lower within 0.5 mm")
                best = min(lower, key=lambda t: adj(*t))
            self.rec.bb(f"   walk {cur[0] * step:+.2f}/{cur[1] * step:+.2f} ({r['score']:.4f}) -> "
                        f"{best[1][0] * step:+.2f}/{best[1][1] * step:+.2f} ({best[0]['score']:.4f})")
            cur, r = best[1], best[0]

        queue, seen = [k for k, v in known.items() if clear(v)] or [cur], set()
        while queue:
            k = queue.pop(0)
            if k in seen:
                continue
            seen.add(k)
            for n in ((k[0] + 1, k[1]), (k[0] - 1, k[1]), (k[0], k[1] + 1), (k[0], k[1] - 1)):
                if clear(at(*n)) and n not in seen:
                    queue.append(n)
        cl = [k for k, v in known.items() if clear(v)]
        ci = sorted(i for i, _ in cl)[len(cl) // 2]
        cj = sorted(j for _, j in cl)[len(cl) // 2]
        edges = {}
        for edge, axis, sign in (("+X", 0, 1), ("-X", 0, -1), ("+Y", 1, 1), ("-Y", 1, -1)):
            line = [k for k in cl if (k[1] == cj if axis == 0 else k[0] == ci)]
            last = max(line, key=lambda k: sign * k[axis])
            lo, hi = last[axis] * step, (last[axis] + sign) * step
            for _ in range(int(s["n_bisect"])):
                mid = (lo + hi) / 2
                dx, dy = (mid, cj * step) if axis == 0 else (ci * step, mid)
                new[0] += 1
                rr = self.probe(corner, wx, wy, f"edge{edge}", dx, dy)
                lo, hi = (mid, hi) if clear(rr) else (lo, mid)
            edges[edge] = (lo + hi) / 2
        cx, cy = (edges["+X"] + edges["-X"]) / 2, (edges["+Y"] + edges["-Y"]) / 2
        out = {"corner": corner, "waypoint": name, "wp_x": wx, "wp_y": wy, "center_dx": round(cx, 4),
               "center_dy": round(cy, 4), "suggested_x": round(wx + cx, 3), "suggested_y": round(wy + cy, 3),
               "width_x": round(edges["+X"] - edges["-X"], 4), "width_y": round(edges["+Y"] - edges["-Y"], 4),
               "n_clear": len(cl), "n_probes": new[0], "result": "ok"}
        self.move({"ZP": s["travel_zp"]}, 30.0)
        self.rec.bb(f"RESULT {corner}: centre {cx:+.3f}/{cy:+.3f} mm from the waypoint -> X {out['suggested_x']} "
                    f"Y {out['suggested_y']}; clear window {out['width_x']:.3f} x {out['width_y']:.3f} mm, "
                    f"{len(cl)} clear lattice points, {new[0]} probes")
        return out


def run(rig: Rig, live: bool, out: Path, corners: list[str] | None = None, apply: list[str] | None = None,
        confirm: bool = False) -> int:
    s = {**DEFAULTS, **rig.section("autocal")}
    corners = corners or list(s["corners"])
    rec = Records(out, rig, live, s)
    rec.mf(f"# tip-rack autocalibration ({'LIVE' if live else 'simulator'})\n\nrig: {rig.path}  \nwaypoints: "
           f"{rig.waypoints_source}  \ngateway: {rig.target}  \nwhy: {os.environ.get('RIG_WHY', '(no RIG_WHY given)')}"
           f"\n\nplan: {', '.join(corners)}; flood search, probe ZP {s['hover_zp']} -> {s['probe_zp']} at "
           f"{s['probe_speed']} mm/s\n\n| corner | centre dX | centre dY | suggested X | suggested Y | window X x Y | "
           f"probes | result |\n|---|---|---|---|---|---|---|---|")
    rec.bb(f"settings {json.dumps(s)}")
    for c in corners:
        rig.require(f"{c}.{s['action']}")
    if live and s.get("lock_shakers"):
        from oslhs.motion.shakers import lock_shakers
        rec.bb(f"shakers {lock_shakers()}")
    if confirm and input("Head EMPTY (no tips), deck clear around the tip racks? Enter = go, q = stop > ").strip() == "q":
        rec.bb("stopped by the user before the first move")
        return 1
    ac = Autocal(rig, s, rec)
    ac.sampler.start()
    results, outcome = [], "complete"
    try:
        rec.bb(f"start position {ac.pos()}")
        for c in corners:
            try:
                res = ac.corner(c)
            except Stop as e:
                res = {"corner": c, "waypoint": f"{c}.{s['action']}", "result": f"FAILED: {e}"}
                rec.bb(f"RESULT {c}: FAILED: {e}")
                outcome = "incomplete"
                try:
                    ac.move({"ZP": s["travel_zp"]}, 20.0)
                except Exception as e2:  # noqa: BLE001
                    rec.bb(f"could not raise ZP after the failure: {e2}; stopping")
                    results.append(res)
                    outcome = f"STOPPED: {e2}"
                    break
            results.append(res)
            rec.mf(f"| {c} | {res.get('center_dx', '')} | {res.get('center_dy', '')} | {res.get('suggested_x', '')} | "
                   f"{res.get('suggested_y', '')} | {res.get('width_x', '')} x {res.get('width_y', '')} | "
                   f"{res.get('n_probes', '')} | {res['result']} |")
            rec.sql("INSERT INTO autocal_corners VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rec.run_id, c, res.get("waypoint"), res.get("wp_x"), res.get("wp_y"), res.get("center_dx"),
                     res.get("center_dy"), res.get("suggested_x"), res.get("suggested_y"), res.get("width_x"),
                     res.get("width_y"), res.get("n_clear"), res.get("n_probes"), res["result"]))
    except KeyboardInterrupt:
        outcome = "STOPPED: Ctrl+C"
        raise
    finally:
        ac.sampler.close()
        rec.bb(f"END {outcome} (sampler: {len(ac.sampler.rows)} samples, {ac.sampler.failed} failed)")
        rec.mf(f"\nOutcome: {outcome}")
        rec.sql("UPDATE autocal_runs SET ended = ?, outcome = ? WHERE run_id = ?",
                (time.strftime("%Y-%m-%d %H:%M:%S"), outcome, rec.run_id))
    ok = [r for r in results if r["result"] == "ok"]
    suggested = {k: dict(v) for k, v in rig.waypoints.items()}
    for r in ok:
        suggested[r["waypoint"]].update(X=r["suggested_x"], Y=r["suggested_y"])
    (rec.dir / "waypoints_suggested.json").write_text(json.dumps(
        {"_about": f"autocal {rec.dir.name}: corners {[r['corner'] for r in ok]} re-centred", "waypoints": suggested},
        indent=1), encoding="utf-8")
    if apply:
        _apply(rig, rec, [r for r in ok if r["corner"] in apply or "all" in apply])
    print(f"\nrun folder: {rec.dir}")
    return 0 if outcome == "complete" else 1


def _apply(rig: Rig, rec: Records, results: list[dict]) -> None:
    src = rig.raw.get("deck", {}).get("waypoints")
    if not src:
        rec.bb("--apply: this rig's waypoints are not a JSON file ([deck] waypoints); nothing written")
        return
    if not results:
        rec.bb("--apply: no successful corner to write")
        return
    path = (rig.path.parent / src).resolve()
    backup = path.with_name(f"{path.stem}.before_{rec.dir.name}{path.suffix}")
    shutil.copy2(path, backup)
    data = json.loads(path.read_text(encoding="utf-8"))
    table = data.get("waypoints", data)
    for r in results:
        old = dict(table[r["waypoint"]])
        table[r["waypoint"]].update(X=r["suggested_x"], Y=r["suggested_y"])
        rec.bb(f"applied {r['waypoint']}: X {old.get('X')} -> {r['suggested_x']}, Y {old.get('Y')} -> {r['suggested_y']}")
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    rec.bb(f"wrote {path} (backup {backup.name})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("corners", nargs="*", help="e.g. tips0.col0 tips1.col11 (default: [autocal] corners)")
    ap.add_argument("--rig", help="rig.toml (default: $OSLHS_RIG)")
    ap.add_argument("--live", action="store_true", help="real hardware: needs RIG_WHY and an empty head")
    ap.add_argument("--apply", nargs="+", metavar="CORNER", help="write these corners' results (or 'all') to the "
                                                                 "waypoints file (a backup is written first)")
    ap.add_argument("--confirm", action="store_true", help="ask before the first move")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--out", type=Path, default=Path("runs"))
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
    if a.live and not os.environ.get("RIG_WHY"):
        print("set RIG_WHY first: why this run is being made (it is recorded with the run)", file=sys.stderr)
        return 2
    try:
        return run(rig, a.live, a.out, a.corners or None, a.apply, a.confirm)
    except RigConfigError as e:
        print(f"rig config: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
