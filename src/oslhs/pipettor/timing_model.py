"""Valve timing model: the CURRENT model from log.db table timing_model (ADDED 2026-11-19, user: "this table should be
referenced by the code such that the aspirate and dispense methods use that model").

    from oslhs.pipettor import timing_model as TM
    ot = TM.times("aspirate", 100)          # [ms ch1..ch8], all 8 open, at the model's pressure
    p = TM.pressure("aspirate")             # mbar the model is for (-20)

OT_ms = slope_ms_per_ul * V_uL + intercept_ms per channel (rows booked by scale_cal/book_timing_model.py). Only the
model's own n_open (8 = all at once) is available: asking for another valve count raises, so single-channel times can
not silently come from an all-8 model. Retired models: timing_models.db (one table each, index retired_models).
"""
import os
import sqlite3

from oslhs.config import LOG_DB
HARD_MS = 1500


def load(kind):
    """{'model_name', 'pressure_mbar', 'n_open', 'slope': [8], 'intercept': [8], 'min_ul', 'max_ul'} for kind."""
    db = sqlite3.connect(f"file:{LOG_DB}?mode=ro", uri=True, timeout=30)
    rows = db.execute("SELECT model_name, pressure_mbar, n_open, channel, slope_ms_per_ul, intercept_ms, min_ul, max_ul "
                      "FROM timing_model WHERE kind = ? ORDER BY channel", (kind,)).fetchall()
    db.close()
    if len(rows) != 8 or len({(r[0], r[1], r[2]) for r in rows}) != 1:
        raise RuntimeError(f"log.db timing_model: expected one {kind} model with 8 channels, got {len(rows)} rows")
    return {"model_name": rows[0][0], "pressure_mbar": rows[0][1], "n_open": rows[0][2],
            "slope": [r[4] for r in rows], "intercept": [r[5] for r in rows],
            "min_ul": min(r[6] for r in rows if r[6] is not None), "max_ul": max(r[7] for r in rows if r[7] is not None)}


def pressure(kind):
    return load(kind)["pressure_mbar"]


def times(kind, ul, n_open=8, factors=None):
    """Valve times (ms, ch1..ch8) for ul per channel; factors = optional per-channel volume factors."""
    m = load(kind)
    if n_open != m["n_open"]:
        raise ValueError(f"{m['model_name']} is for {m['n_open']} valves open, not {n_open}")
    f = factors or [1.0] * 8
    ot = [max(1, int(round(s * ul * k + i))) for s, i, k in zip(m["slope"], m["intercept"], f)]
    if max(ot) > HARD_MS:
        raise ValueError(f"{kind} {ul} uL: valve time {max(ot)} ms over {HARD_MS} ms")
    return ot


def describe(kind):
    m = load(kind)
    return f"{m['model_name']} ({kind}, {m['pressure_mbar']:+g} mbar, {m['n_open']} open, log.db timing_model)"


if __name__ == "__main__":
    for k in ("aspirate", "dispense"):
        print(describe(k))
        for v in (20, 50, 100, 200):
            try:
                print(f"  {v:4d} uL -> {times(k, v)}")
            except ValueError as e:
                print(f"  {v:4d} uL -> {e}")
