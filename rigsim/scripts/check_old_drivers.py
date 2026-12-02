"""Exercise the VAEM and PGVA simulators with the OLD drivers (festo-vaem 0.0.10, festo-pgva 0.1.22).

Run it with the OLD venv's python (the drivers are installed there, not in rigsim's env), against simulators served
by rigsim in another process:

    # terminal 1 (rigsim env): serve the simulators on 127.0.0.210 (VAEM) and 127.0.0.211 (PGVA)
    cd C:\\Users\\ChoryLab\\oslhs\\rigsim
    uv run python scripts/serve_vaem_pgva.py --vaem 127.0.0.210 --pgva 127.0.0.211 --trace old_drivers.sqlite
    # terminal 2: the old drivers, the way festo-pipettor (flat-server) calls them
    C:\\Users\\ChoryLab\\liquid-handling-application-service\\flat-server\\.venv\\Scripts\\python.exe ^
        scripts/check_old_drivers.py --vaem 127.0.0.210 --pgva 127.0.0.211

`uv run pytest -k old_drivers` does both steps and checks the simulators' record. This script only talks Modbus to
the given addresses (refuses anything that is not 127.x.x.x) and prints one JSON line with what the drivers saw.
"""

import argparse
import json
import sys
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vaem", required=True)
    ap.add_argument("--pgva", required=True)
    ap.add_argument("--vaem-unit-id", type=int, default=0, help="flat-server main.py configures 0")
    ap.add_argument("--times", default="20,35,50,65,80,95,110,125", help="opening time (ms) of valves 1..8")
    args = ap.parse_args()
    for ip in (args.vaem, args.pgva):
        if not ip.startswith("127."):
            sys.exit(f"refusing non-loopback address {ip}: this script is for the simulators only")

    import pgva as pgva_pkg
    import vaem as vaem_pkg
    from pgva.pgva import PGVA
    from pgva.pgva_config import PGVATCPConfig
    from vaem.vaem import VAEM
    from vaem.vaem_config import VAEMTCPConfig

    out = {"vaem_module": vaem_pkg.__file__, "pgva_module": pgva_pkg.__file__}
    times = [int(t) for t in args.times.split(",")]

    # PGVA: as Pipettor._wait_output_pressure (set, then poll until within 3 mbar)
    pg = PGVA(PGVATCPConfig(interface="tcp/ip", ip=args.pgva, port=502, unit_id=1))
    out["pgva_firmware"] = pg._backend.version
    t0 = time.perf_counter()
    pg.set_output_pressure(pressure=-20)
    while abs(pg.get_output_pressure() + 20) > 3:
        time.sleep(0.002)
    out["pgva_reach_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    out["pgva_status"] = pg.get_status_word()
    t0 = time.perf_counter()
    pg.trigger_actuation_valve(40)
    out["pgva_trigger_call_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    # VAEM: as Pipettor.__init__ / dispense / _open_and_wait
    va = VAEM(VAEMTCPConfig(interface="tcp/ip", ip=args.vaem, port=502, unit_id=args.vaem_unit_id))
    for v in range(1, 9):
        va.deselect_valve(valve_id=v)
    for v, ms in zip(range(1, 9), times):
        va.get_status()
        va.select_valve(valve_id=v)
        va.set_valve_switching_time(valve_id=v, opening_time=ms)
    out["switching_read_back_ms"] = [va.get_valve_switching_time(v) for v in range(1, 9)]
    loops = 0
    t_open = time.perf_counter()
    while True:
        loops += 1
        va.open_valve()
        if va.get_status()["Readiness"] == 0:
            break
    time.sleep(max(times) / 1000)
    while va.get_status()["Readiness"] != 1:
        time.sleep(0.001)
    out["vaem_ready_after_ms"] = round((time.perf_counter() - t_open) * 1000, 1)
    out["open_loops"] = loops
    for v in range(1, 9):
        va.deselect_valve(v)
    out["vaem_status_end"] = va.get_status()
    va.save_settings()
    pg.set_output_pressure(pressure=1)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
