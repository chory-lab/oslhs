r"""Run a demo end to end without hardware: simulated rig (rigsim) + Festo's gateway + the demo.

    uv run --extra gateway oslhs-demo-sim lid-tips [--rig examples/duke/rig.toml]
    uv run --extra gateway --extra webserver oslhs-demo-sim jog      # phone jog app on the simulated rig (Ctrl+C)
    uv run --extra gateway oslhs-demo-sim autocal --rack-offset 0.3,-0.2 [tips0.col0 ...]
                                     # tip-rack autocalibration; the simulated racks sit 0.3 / -0.2 mm off the waypoints

1. rigsim serves every device of the rig (4 CMMT-ST drives, CPX-E, VAEM, PGVA) on 127.0.10.x as Modbus TCP stand-ins
   and traces every packet to <run>/trace.sqlite. It is its own uv project (``rigsim/``) and is started with
   ``uv run --project rigsim``.
2. Festo's application gateway starts on a free loopback port with the rig's [sim] festo_config, i.e. the same
   config with every device at its simulated address (oslhs.demos.gateway_sim; loopback-only guard).
3. The demo runs against it, exactly as on the rig, with the rig's waypoints and settings.
4. Both servers stop. Everything lands in one folder: runs/<stamp>_sim_<demo>/.

Needs a source checkout of oslhs (rigsim/ and gateway/festo_configs/serve_duke_sim.py are not in the wheel).
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from oslhs.rig import RigConfigError, load_rig

ROOT = Path(__file__).resolve().parents[3]
RIGSIM = ROOT / "rigsim"
SERVE_SIM = ROOT / "gateway" / "festo_configs" / "serve_duke_sim.py"
EXAMPLE_RIG = ROOT / "examples" / "duke" / "rig.toml"
DEMOS = ("lid-tips", "jog", "autocal")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for(path: Path, words: tuple[str, ...], proc: subprocess.Popen, timeout: float) -> str | None:
    end = time.time() + timeout
    while time.time() < end:
        text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        for w in words:
            if w in text:
                return w
        if proc.poll() is not None:
            return None
        time.sleep(0.3)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("demo", choices=DEMOS)
    ap.add_argument("--rig", default=os.environ.get("OSLHS_RIG") or str(EXAMPLE_RIG))
    ap.add_argument("--out", type=Path, default=Path("runs"))
    ap.add_argument("corners", nargs="*", help="autocal: corners (default: [autocal] corners)")
    ap.add_argument("--rack-offset", default=None, metavar="DX,DY",
                    help="autocal: put the simulated tip racks DX,DY mm off their waypoints (the answer to find)")
    ap.add_argument("--jog-host", default="0.0.0.0", help="jog: listen address (0.0.0.0 = reachable from the LAN)")
    ap.add_argument("--jog-port", type=int, default=None, help="jog: port (default [jog] port, 8420)")
    a = ap.parse_args(argv)
    try:
        rig = load_rig(a.rig)
    except (RigConfigError, OSError) as e:
        print(f"rig config: {e}", file=sys.stderr)
        return 2
    sim_cfg = rig.section("sim").get("festo_config")
    if not sim_cfg:
        print(f"{rig.path}: [sim] festo_config is required (the config with simulated device addresses)",
              file=sys.stderr)
        return 2
    sim_cfg = (rig.path.parent / sim_cfg).resolve()
    for need in (RIGSIM / "pyproject.toml", SERVE_SIM):
        if not need.exists():
            print(f"missing {need}: oslhs-demo-sim needs a source checkout", file=sys.stderr)
            return 2

    run_dir = (a.out / f"{time.strftime('%Y%m%d_%H%M%S')}_sim_{a.demo}").resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    stop = run_dir / "STOP"
    port = _free_port()
    procs: list[subprocess.Popen] = []
    logs = []

    def _log(path: Path):
        f = path.open("w")   # closed in the finally below, after the process has stopped
        logs.append(f)
        return f

    try:
        sim_log = run_dir / "rigsim.log"
        procs.append(subprocess.Popen(
            ["uv", "run", "--project", str(RIGSIM), "python", str(SERVE_SIM), "--trace", str(run_dir / "trace.sqlite"),
             "--stop-file", str(stop)] + (["--rack-offset", a.rack_offset] if a.rack_offset else []),
            stdout=_log(sim_log), stderr=subprocess.STDOUT))
        if _wait_for(sim_log, ("trace:",), procs[-1], 180) is None:
            print(f"simulated rig did not start, see {sim_log}", file=sys.stderr)
            return 1
        print(f"simulated rig up ({sim_log})")

        gw_log = run_dir / "gateway_stdout.log"
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "oslhs.demos.gateway_sim", "--config", str(sim_cfg), "--port", str(port),
             "--run-dir", str(run_dir / "gateway"), "--stop-file", str(stop)],
            stdout=_log(gw_log), stderr=subprocess.STDOUT))
        if _wait_for(gw_log, ("STARTUP OK",), procs[-1], 180) != "STARTUP OK":
            print(f"gateway did not start, see {gw_log}", file=sys.stderr)
            return 1
        print(f"gateway up on 127.0.0.1:{port} ({gw_log})\n")

        rig.host, rig.port = "127.0.0.1", port
        if a.demo == "lid-tips":
            from oslhs.demos.lid_tips import run_demo
            return 0 if run_demo(rig, live=False, out=run_dir) else 1
        if a.demo == "autocal":
            from oslhs.autocal.gateway_autocal import run as run_autocal
            if a.rack_offset:
                print(f"simulated tip racks are {a.rack_offset} mm (X,Y) off their waypoints: expect centres there\n")
            return run_autocal(rig, live=False, out=run_dir, corners=a.corners or None)
        if a.demo == "jog":
            from oslhs.webserver.jog_app import serve
            serve(str(rig.path), host=a.jog_host, port=a.jog_port, gateway=("127.0.0.1", port),
                  sessions=run_dir / "jog_sessions")
        return 0
    finally:
        stop.touch()
        for p in procs:
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
        for f in logs:
            f.close()
        print(f"\nsimulator run folder: {run_dir}")


if __name__ == "__main__":
    sys.exit(main())
