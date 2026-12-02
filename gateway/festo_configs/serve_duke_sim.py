"""Serve the whole simulated Duke rig (4 drives + CPX-E via rigsim.Rig, plus VAEM .27 and PGVA .23) on 127.0.10.N.

    cd C:\\Users\\ChoryLab\\oslhs\\rigsim
    uv run --no-sync python ..\\gateway\\festo_configs\\serve_duke_sim.py --trace <path>\\trace.sqlite

Why this exists: rigsim.profiles.extra_devices imports PgvaDevice / VaemDevice, which do not exist (the classes
are Pgva / Vaem), so Rig() alone serves no VAEM / PGVA yet. This script adds them on the same trace without
editing rigsim. Stops on Ctrl+C or when --stop-file appears.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from rigsim.pgva import Pgva
from rigsim.profiles import sim_ip
from rigsim.rig import Rig
from rigsim.unit_id import serve as serve_with_unit_id
from rigsim.vaem import Vaem


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", type=Path, required=True)
    ap.add_argument("--stop-file", type=Path, default=None)
    ap.add_argument("--rack-offset", default=None, metavar="DX,DY",
                    help="move the simulated tip racks by DX,DY mm from their waypoints (calibration tests)")
    args = ap.parse_args()

    rig = Rig(args.trace, meta={"cmd": "serve_duke_sim", "stack": "festo flat-server 418454b",
                                "rack_offset": args.rack_offset})
    if args.rack_offset:
        dx, dy = (float(v) for v in args.rack_offset.split(","))
        rig.pickup.offset_racks(dx, dy)
        print(f"tip racks offset by {dx:+.3f}/{dy:+.3f} mm from their waypoints", flush=True)
    have = set(rig.devices)
    extra = {}
    if "VAEM" not in have:
        extra["192.168.0.27"] = Vaem("VAEM", rig.trace)
    if "PGVA" not in have:
        extra["192.168.0.23"] = Pgva("PGVA", rig.trace, seed=0)
    rig.start()
    for real, dev in extra.items():
        ip = sim_ip(real)
        assert ip.startswith("127.0.10."), ip
        rig.servers.append(serve_with_unit_id(dev, ip, 502, rig.trace))
        rig.address_map[real] = ip
        rig.real_ips[real] = dev.name
        rig.devices[dev.name] = dev
    rig.trace.meta({"address_map": rig.address_map})
    for real, ip in rig.address_map.items():
        print(f"{rig.real_ips[real]:>6}  {real} -> {ip}:502", flush=True)
    print(f"trace: {args.trace}", flush=True)
    try:
        while not (args.stop_file and args.stop_file.exists()):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        rig.stop()
        print("sim stopped", flush=True)


if __name__ == "__main__":
    main()
