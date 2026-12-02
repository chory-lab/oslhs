r"""Run Festo's application gateway against the simulated rig (loopback only). Used by ``oslhs-demo-sim``.

    uv run --extra gateway python -m oslhs.demos.gateway_sim --config examples/duke/festo-config.sim.json ^
        --port 50081 --run-dir runs/sim

Start the simulated rig first (rigsim). Safety: before anything is imported, Python socket connects are restricted to
loopback (127.x), and a config naming any 192.168.x address is refused, so nothing can reach real hardware.

Startup follows the gateway's own ``application_gateway.server.app.main`` (build_assembly, create_server, shutdown),
called directly so the run can end on --stop-file or after --hold seconds. The config store lives in --run-dir. The
component names are given with --gantry-name etc. (default gantry / pipettor / gripper; the gateway's own defaults
are gantry_2 / pipettor_1 / gripper_1).
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import socket
import sys
import time
from pathlib import Path


def _loopback_only() -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def check(addr):
        host = addr[0] if isinstance(addr, tuple) else addr
        try:
            ok = ipaddress.ip_address(host).is_loopback
        except ValueError:
            ok = host in ("localhost",)
        if not ok:
            raise ConnectionRefusedError(f"[sim guard] refused connect to non-loopback {addr!r}")

    def connect(self, addr):
        check(addr)
        return real_connect(self, addr)

    def connect_ex(self, addr):
        check(addr)
        return real_connect_ex(self, addr)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--port", type=int, default=50081)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--hold", type=float, default=3600.0, help="seconds to serve")
    ap.add_argument("--stop-file", type=Path, help="stop when this file appears")
    ap.add_argument("--gantry-name", default="gantry")
    ap.add_argument("--pipettor-name", default="pipettor")
    ap.add_argument("--gripper-name", default="gripper")
    args = ap.parse_args()
    if "192.168." in args.config.read_text(encoding="utf-8"):
        raise SystemExit("sim config only: this config names 192.168.x devices")
    _loopback_only()

    args.run_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(args.run_dir / "gateway.log"), logging.StreamHandler()])
    log = logging.getLogger("run_gateway_sim")

    import application_gateway
    import applied_motion
    import fluid_control
    from application_gateway.server import app

    for mod in (application_gateway, applied_motion, fluid_control):
        log.info("using %s from %s", mod.__name__, Path(mod.__file__).parent)

    store = app.ConfigStore(args.run_dir / "config_store")
    t0 = time.time()
    try:
        cfg = app.load_startup_config(args.config, store)
        assembly = app.build_assembly(cfg, args.gantry_name, args.pipettor_name, args.gripper_name)
    except (app.StartupError, OSError) as exc:
        log.error("STARTUP FAILED: %s", exc)
        return 1
    gates = app.Gates.create(app.MAX_WORKERS)
    server = app.create_server(assembly, store, gates, f"127.0.0.1:{args.port}", None)
    server.start()
    log.info("STARTUP OK in %.2f s, serving on 127.0.0.1:%d", time.time() - t0, args.port)
    try:
        end = time.time() + args.hold
        while time.time() < end and not (args.stop_file and args.stop_file.exists()):
            time.sleep(0.2)
    finally:
        app.shutdown(server, gates, assembly)
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
