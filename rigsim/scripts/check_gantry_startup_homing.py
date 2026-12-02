r"""Does building the gantry from a config home the axes? (Festo's application gateway builds it this way.)

    uv run --project C:\Users\ChoryLab\am-wt-base --with-editable C:\Users\ChoryLab\oslhs\rigsim ^
        python C:\Users\ChoryLab\oslhs\rigsim\scripts\check_gantry_startup_homing.py ^
        C:\Users\ChoryLab\oslhs\gateway\festo_configs\duke-config.sim.json [--strip-run-referencing]

Serves the four simulated Duke drives on 127.0.10.N (the sim config's addresses), builds
`Gantry(config=<loaded config>, name="gantry")` exactly as festo-dev-application-gateway's build_assembly does
(no run_referencing option), closes it, and prints how many homing starts each drive saw. With
--strip-run-referencing the per-axis "run_referencing" keys are removed first (the config as it was before
2026-12-01). Loopback only; refuses a config with 192.168 addresses.
"""

import argparse
import json
import os
import sqlite3
import tempfile

from applied_motion import Gantry

from rigsim.profiles import duke
from rigsim.modbus import serve
from rigsim.trace import Trace


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("config")
    ap.add_argument("--strip-run-referencing", action="store_true")
    a = ap.parse_args()
    text = open(a.config, encoding="utf-8").read()
    assert "192.168." not in text, "sim config only"
    cfg = json.loads(text)
    gantry_cfg = cfg["component_config"]["components"]["gantry"]
    gantry_cfg.pop("_comment", None)
    if a.strip_run_referencing:
        for ax in gantry_cfg["axes"].values():
            ax.pop("run_referencing", None)

    db = os.path.join(tempfile.mkdtemp(), "trace.sqlite")
    trace = Trace(db, {"label": "startup-homing"})
    devices, ip_to_name, _ = duke(trace, None, None, referenced=True)
    servers = [serve(devices[name], ip.replace("192.168.0.", "127.0.10."), 502, trace) for ip, name in ip_to_name.items()]
    try:
        gantry = Gantry(config=cfg, name="gantry")
        gantry.close()
    finally:
        for s in servers:
            s.shutdown()
            s.server_close()
        trace.close()
    c = sqlite3.connect(db)
    kinds = [r[0] for r in c.execute("SELECT DISTINCT kind FROM events ORDER BY kind")]
    homing = dict(c.execute("SELECT device, count(*) FROM events WHERE kind = 'homing_start' GROUP BY device"))
    print(json.dumps({"config": a.config, "stripped": a.strip_run_referencing, "homing_starts": homing,
                      "event_kinds": kinds}))


if __name__ == "__main__":
    main()
