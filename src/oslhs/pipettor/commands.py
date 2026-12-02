"""Shared settings for the raw pipettor commands (extracted 2026-11-19 from resazurin_photometric_run.py, which the
raw-command scripts imported only for these; values unchanged).

PL is the gantry/pipettor helper module (motion.pipette_locations_test): PL.pos(), PL._axis(), PL._precise(),
PL.pipettor.raw_command(...)."""
import json
import os
import sqlite3

from oslhs.config import LOG_DB, MODELS_DIR
from oslhs.motion import pipette_locations_test as PL  # noqa: F401  (re-exported)
from oslhs.motion.push import OPT_SPEED
from oslhs.motion.shakers import lock_shakers  # noqa: F401  (re-exported)

ASP_DOWN_SPEED = DISP_DOWN_SPEED = OPT_SPEED   # ZP mm/s into / out of the liquid (2026-11-11: the optimized speed)
ASP_PRESSURE, DISP_PRESSURE = -20, 20          # mbar
ASP_SETTLE_S, DRAIN_S = 0.5, 1.5               # s
M2_ORIGINAL_FILE = os.path.join(MODELS_DIR, "hydro_m2.json")
M2_ORIGINAL_ID = 603


def load_m2(which="refit"):
    """M2 hydrodynamic aspirate model: "refit" = log.db calibration (current = 1), "original" = models/hydro_m2.json."""
    if which == "original":
        with open(M2_ORIGINAL_FILE, encoding="utf-8") as f:
            return {"id": M2_ORIGINAL_ID, "name": f"M2 original ({os.path.basename(M2_ORIGINAL_FILE)})",
                    "params": json.load(f)["params"]}
    db = sqlite3.connect(f"file:{LOG_DB}?mode=ro", uri=True)
    row = db.execute("SELECT id, name, params_json FROM calibration WHERE current = 1 AND model = 'M2'").fetchone()
    db.close()
    return {"id": row[0], "name": row[1], "params": json.loads(row[2])}
