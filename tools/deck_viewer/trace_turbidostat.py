"""
Trace the machine moves of the turbidostat protocol in simulation (ADDED 2026-11-06), for the deck layout map.

Runs sandbox/turbidostat.py's turbidostat(simulating=True) until every culture plate has had one real dilution
(the simulated cultures start below the setpoint, so the first cycles only read), and keeps, per plate, that first
cycle with a dilution: read in the Byonoy, then dilute (tips, media, culture, waste, wash). It records every move the backend sends to the (simulated) gantry: the machine position after each move
and the protocol function that asked for it. Nothing in the protocol or the backend is changed; the simulated
gantry's move_to is wrapped from here. Nothing moves on the rig.

The protocol computes its moves from the PLR deck model (setup_deck), not from the jogged waypoints, so drawing the
trace on the layout map shows where the protocol would really send the head.

The run happens in a scratch folder (its own local/wells/*.json and experiment.db), so the real turbidostat
history in sandbox/local is not touched. The move guard is bypassed in this process only (it would ask the
sub-enclosure cover's status over the network).

    python trace_turbidostat.py                  # -> out/trace_turbidostat.json
    python build_layout_map.py --trace out/trace_turbidostat.json --open
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
SANDBOX = os.path.join(os.path.dirname(os.path.dirname(HERE)), "src", "oslhs", "turbidostat")   # (oslhs)
PROTOCOL_FILES = ("turbidostat.py", "byonoy_station.py")
MAX_CYCLES = 400              # plate-cycles to simulate at most while waiting for every plate's first dilution


def main():
    work = tempfile.mkdtemp(prefix="turbidostat_trace_")
    os.makedirs(os.path.join(work, "local", "wells"))
    os.chdir(work)
    logging.disable(logging.CRITICAL)

    import pylabrobot.liquid_handling.backends.festo.festo_backend as fb
    fb.guard_gantry = lambda g: g                   # this process only: no cover-status lookups in simulation
    fb.sleep = lambda s: None                       # grip / release settle waits

    async def _no_wait(*a, **k):                     # simulation: skip settle waits and the 10 min minimum cycle
        return None
    asyncio.sleep = _no_wait
    moves, t0 = [], time.time()
    state = {"cycle": -1, "plate": None}

    orig = fb.SimulatedGantryClient.move_to

    def traced(self, movements, **kw):
        res = orig(self, movements, **kw)
        stack = traceback.extract_stack()[:-1]
        proto = [fr for fr in stack if os.path.basename(fr.filename) in PROTOCOL_FILES]
        caller = f"{proto[-1].name}:{proto[-1].lineno}" if proto else "?"
        names = [fr.name for fr in proto]
        below = names[names.index("turbidostat") + 1:] if "turbidostat" in names else names
        phase = below[0] if below else "setup"           # e.g. prepare_byonoy_read, dilute_plate
        step = below[1] if len(below) > 1 else phase     # e.g. lid_to_park, wash_tips
        ops = [fr.name for fr in stack if os.path.basename(fr.filename) == "festo_backend.py"]
        pos = {k: round(v, 3) for k, v in self.position.items()}
        moves.append(dict(i=len(moves), cycle=state["cycle"], plate=state["plate"], phase=phase, step=step,
                          caller=caller, op=ops[0] if ops else "", pos=pos))
        return res

    fb.SimulatedGantryClient.move_to = traced

    from oslhs.turbidostat import turbidostat

    class Done(Exception):
        pass

    diluted = {}                                    # plate name -> plate-cycle of its first real dilution
    orig_prep, orig_dilute = turbidostat.prepare_byonoy_read, turbidostat.dilute_plate

    async def prep(lh, byonoy, plate):              # a plate-cycle starts with its read
        state["cycle"] += 1
        state["plate"] = plate.name
        return await orig_prep(lh, byonoy, plate)

    async def dilute(lh, plates, *a, **k):
        n0 = len(moves)
        r = await orig_dilute(lh, plates, *a, **k)
        if len(moves) > n0 and state["plate"] not in diluted:
            diluted[state["plate"]] = state["cycle"]
        if len(diluted) == len(plates):
            raise Done()
        return r

    turbidostat.prepare_byonoy_read, turbidostat.dilute_plate = prep, dilute
    try:
        asyncio.run(turbidostat.turbidostat(simulating=True, new=True, n_cycles=MAX_CYCLES, run_dir=work))
        stop = f"no dilution for every plate within {MAX_CYCLES} plate-cycles"
    except Done:
        stop = "completed"
    except BaseException as e:                      # keep whatever was traced
        stop = f"stopped: {type(e).__name__}: {e}"
    keep = set(diluted.values())
    all_moves = len(moves)
    moves = [m for m in moves if m["cycle"] in keep or m["cycle"] < 0]
    out = os.path.join(HERE, "out", "trace_turbidostat.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(dict(protocol="sandbox/turbidostat.py", diluted_cycles=diluted, simulated_moves=all_moves, built=time.strftime("%Y-%m-%d %H:%M"), stop=stop,
                   scratch=work, moves=moves), open(out, "w"), indent=1)
    by = {}
    for m in moves:
        by[m["step"]] = by.get(m["step"], 0) + 1
    print(f"kept {len(moves)} of {all_moves} moves, cycles {diluted} ({stop}) in {time.time() - t0:.0f} s -> {out}\n  by function: {by}")


if __name__ == "__main__":
    main()
