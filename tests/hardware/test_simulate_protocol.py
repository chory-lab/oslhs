"""
Simulate a full turbidostat protocol with synthetic growth kinetics.

Creates an experiment folder under sandbox/experiments/ named:
    YYYY-MM-DD_001, YYYY-MM-DD_002, etc.

Writes a SQLite database (experiment.db) with a 'transfer' table —
one row per well per cycle:
    flowrates        - dilution as fraction of 150 uL well volume
    k_estimates      - inferred growth rate (1/hr)
    od_estimates     - OD reading for this well
    replacement_vols - volume actually dispensed (uL)
    plate_id         - e.g. "plate_0", "plate_1"
    well             - alphanumeric, column-major (A1, B1...H1, A2...)
    timestamp        - e.g. "2026-03-06 17:48:32.084663"

Usage:
    python test_simulate_protocol.py                  # 20 cycles, 3 plates
    python test_simulate_protocol.py --cycles 50
"""

import datetime
import os
import shutil
import sqlite3
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

PLOT_SCRIPT = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'plot_simulation.py'))

from oslhs.turbidostat.simulation_model import PlateSimulator
from oslhs.turbidostat.turbidostat import TurbController, well_index_to_name

NUM_PLATES = 2
CYCLE_INTERVAL_HOURS = 25 / 60   # ~25 min between cycles


# ---------------------------------------------------------------------------
# Experiment folder + DB setup
# ---------------------------------------------------------------------------

def make_experiment_dir() -> str:
    base = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'experiments'))
    os.makedirs(base, exist_ok=True)

    today = datetime.date.today().strftime("%Y-%m-%d")
    existing = [
        d for d in os.listdir(base)
        if d.startswith(today + "_") and os.path.isdir(os.path.join(base, d))
    ]
    folder_name = f"{today}_{len(existing) + 1:03d}"
    path = os.path.join(base, folder_name)
    os.makedirs(path)
    shutil.copy(PLOT_SCRIPT, os.path.join(path, 'plot_simulation.py'))
    return path


def init_db(exp_dir: str) -> sqlite3.Connection:
    db_path = os.path.join(exp_dir, "experiment.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE transfer (
            flowrates        REAL,
            k_estimates      REAL,
            od_estimates     REAL,
            replacement_vols REAL,
            plate_id         TEXT,
            well             TEXT,
            timestamp        TEXT
        )
    """)
    conn.commit()
    print(f"Database: {db_path}")
    return conn


def log_cycle(conn: sqlite3.Connection, plate_idx: int, step_results: list, sim_time: datetime.datetime):
    rows = [
        (
            r["flowrate"],
            r["k_estimate"],
            r["od_estimate"],
            r["replacement_vol"],
            f"plate_{plate_idx}",
            well_index_to_name(i),
            str(sim_time),
        )
        for i, r in enumerate(step_results)
    ]
    conn.executemany("INSERT INTO transfer VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()


# ---------------------------------------------------------------------------
# Simulation loop
# ---------------------------------------------------------------------------

def run_simulation(n_cycles: int = 20):
    exp_dir = make_experiment_dir()
    print(f"Experiment folder: {exp_dir}")

    conn = init_db(exp_dir)

    plate_sims = [PlateSimulator() for _ in range(NUM_PLATES)]
    controllers = [
        [TurbController(id=f"sim_{plate_idx}_{well_idx}", reset=True) for well_idx in range(96)]
        for plate_idx in range(NUM_PLATES)
    ]

    sim_time = datetime.datetime.now()

    print(f"\nRunning {n_cycles} cycles across {NUM_PLATES} plates "
          f"({96 * NUM_PLATES * n_cycles} total rows)...\n")
    print(f"{'Cycle':>6}  {'Plate':>7}  {'OD range':>14}  {'Vol range (uL)':>16}")
    print("-" * 52)

    for cycle_idx in range(n_cycles):
        sim_time += datetime.timedelta(hours=CYCLE_INTERVAL_HOURS)

        for plate_idx in range(NUM_PLATES):
            od_values = plate_sims[plate_idx].read_ods(CYCLE_INTERVAL_HOURS)
            step_results = [
                controllers[plate_idx][i].step(od_values[i], sim_time)
                for i in range(96)
            ]
            dilution_volumes = [r["replacement_vol"] for r in step_results]
            plate_sims[plate_idx].apply_dilutions(dilution_volumes)

            log_cycle(conn, plate_idx, step_results, sim_time)

            od_min  = min(r["od_estimate"]    for r in step_results)
            od_max  = max(r["od_estimate"]    for r in step_results)
            vol_min = min(r["replacement_vol"] for r in step_results)
            vol_max = max(r["replacement_vol"] for r in step_results)
            print(f"{cycle_idx+1:>6}  plate_{plate_idx}  "
                  f"{od_min:.3f}–{od_max:.3f}  {vol_min:>5.1f}–{vol_max:<5.1f} uL")

    conn.close()
    print(f"\nDone. Results saved to {exp_dir}")


if __name__ == "__main__":
    n_cycles = 20
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg == "--cycles" and i + 1 < len(args):
            n_cycles = int(args[i + 1])
        elif arg.startswith("--cycles="):
            n_cycles = int(arg.split("=", 1)[1])
    run_simulation(n_cycles)
