"""
ZP force (actual torque) of server-side tip pickups, from the flat server's motion recorder
(liquid-handling-application-service/flat-server/data/motion/<date>.sqlite). Shared by server_pickup_test.py (live)
and plot_pickup_forces.py (backfill of older runs).
"""

import os

from oslhs.config import MOTION_DIR as DB_DIR  # (oslhs)
FORCE_FIELDS = ["n", "rack", "col", "seated", "phase", "t", "t_rel", "torque_nm", "pos_mm", "step"]
ZP_TORQUE_LIMIT_NM = 0.118      # where a push saturates (drive current limit)
CONTACT_NM = 0.06               # torque that marks the tips' first contact during the push


def push_stats(db, t0):
    """Deepest ZP, end ZP, duration, result and max fault code of the ZP blind drive started after t0."""
    op = db.execute("SELECT op_id, t_start, t_end, result FROM ops WHERE axis='ZP' AND kind='position_task' "
                    "AND round(target_mm, 1) = 12.0 AND t_start >= ? ORDER BY t_start LIMIT 1", (t0,)).fetchone()
    if op is None or op[2] is None:
        return None
    deepest, fault = db.execute("SELECT max(pos_mm), max(fault_code) FROM samples WHERE axis='ZP' AND t BETWEEN ? AND ?",
                                (op[1], op[2] + 0.5)).fetchone()
    end = db.execute("SELECT pos_mm FROM samples WHERE axis='ZP' AND t <= ? ORDER BY t DESC LIMIT 1",
                     (op[2] + 0.3,)).fetchone()[0]
    return {"deepest_zp": round(deepest, 3), "end_zp": round(end, 3), "push_s": round(op[2] - op[1], 2),
            "push_result": op[3], "fault": fault, "push_t0": op[1], "push_t1": op[2]}


def window_stats(db, t0, t1, result=""):
    """push_stats() for a push that is not one server blind drive (e.g. the client ramp of several ZP moves):
    deepest / end ZP and max fault code of ZP between t0 and t1."""
    deepest, fault = db.execute("SELECT max(pos_mm), max(fault_code) FROM samples WHERE axis='ZP' AND t BETWEEN ? AND ?",
                                (t0, t1 + 0.2)).fetchone()
    if deepest is None:
        return None
    end = db.execute("SELECT pos_mm FROM samples WHERE axis='ZP' AND t <= ? ORDER BY t DESC LIMIT 1",
                     (t1,)).fetchone()[0]
    return {"deepest_zp": round(deepest, 3), "end_zp": round(end, 3), "push_s": round(t1 - t0, 2),
            "push_result": result, "fault": fault, "push_t0": t0, "push_t1": t1}


def xy_stats(db, tag, tx, ty, push_step):
    """ADDED 2026-10-28: head X/Y vs the target (tx, ty) from the motion recorder's X/Y samples tagged <tag>/descent
    and <tag>/<push_step>: descent_end_*, push_end_* (last sample), push_mean_*, push_max_* (largest |error|, signed),
    in mm."""
    out = {}
    for name, step in (("descent", "descent"), ("push", push_step)):
        for axis, target in (("X", tx), ("Y", ty)):
            ps = [p for (p,) in db.execute("SELECT pos_mm FROM samples WHERE axis = ? AND tag = ? AND pos_mm IS NOT "
                                           "NULL ORDER BY t", (axis, f"{tag}/{step}"))]
            if not ps:
                continue
            d = [p - target for p in ps]
            k = "d" + axis.lower()
            out[f"{name}_end_{k}"] = round(d[-1], 4)
            if name == "push":
                out[f"push_mean_{k}"] = round(sum(d) / len(d), 4)
                out[f"push_max_{k}"] = round(max(d, key=abs), 4)
    return out


def force_samples(db, tag, ps):
    """ZP torque samples tagged under this pickup (descent .. end of the server call), with their phase relative to
    the blind drive, and the push force features."""
    rows = db.execute("SELECT t, torque_nm, pos_mm, tag FROM torque WHERE axis='ZP' AND tag LIKE ? "
                      "AND torque_nm IS NOT NULL ORDER BY t", (tag + "/%",)).fetchall()
    p0, p1 = ps.get("push_t0"), ps.get("push_t1")
    out = []
    for t, nm, z, tg in rows:
        phase = "pre" if p0 is None or t < p0 else "push" if t <= p1 else "post"
        out.append({"phase": phase, "t": round(t, 3), "t_rel": round(t - p0, 3) if p0 else None,
                    "torque_nm": nm, "pos_mm": z, "step": tg.rsplit("/", 1)[-1]})
    push = [s for s in out if s["phase"] == "push"]
    feats = {"n_torque": len(out)}
    if len(push) > 1:
        nm = [s["torque_nm"] for s in push]
        hold = sorted(s["torque_nm"] for s in push if s["t"] >= p1 - 1.0)
        contact = next((s["pos_mm"] for s in push if s["torque_nm"] >= CONTACT_NM), None)
        dts = [b["t"] - a["t"] for a, b in zip(push, push[1:])]
        feats.update(contact_zp=round(contact, 3) if contact is not None else None,
                     push_peak_nm=round(max(nm), 4), push_mean_nm=round(sum(nm) / len(nm), 4),
                     push_hold_nm=round(hold[len(hold) // 2], 4) if hold else None,
                     t_at_limit_s=round(sum(dt for dt, s in zip(dts, push)
                                            if s["torque_nm"] >= 0.9 * ZP_TORQUE_LIMIT_NM), 2),
                     push_impulse_nms=round(sum(dt * s["torque_nm"] for dt, s in zip(dts, push)), 4))
    return out, feats

