"""Serve a simulated VAEM and PGVA on loopback addresses until Ctrl+C (port 502, unit ids 0 and 1).

    uv run python scripts/serve_vaem_pgva.py --vaem 127.0.0.210 --pgva 127.0.0.211 --trace vaem_pgva.sqlite

Then point any stack (or scripts/check_old_drivers.py) at those addresses. The trace gets every frame and the
valve_open / valve_close / pressure_setpoint / actuation_* events.
"""

import argparse
import time

from rigsim.pgva import Pgva
from rigsim.trace import Trace
from rigsim.unit_id import serve
from rigsim.vaem import Vaem


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vaem", default="127.0.0.210")
    ap.add_argument("--pgva", default="127.0.0.211")
    ap.add_argument("--trace", default=None, help="SQLite trace file (none: not recorded)")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    for ip in (args.vaem, args.pgva):
        if not ip.startswith("127."):
            raise SystemExit(f"refusing to serve on non-loopback address {ip}")
    trace = Trace(args.trace, {"scenario": "serve_vaem_pgva"})
    servers = [serve(Vaem("VAEM", trace), args.vaem, 502, trace),
               serve(Pgva("PGVA", trace, seed=args.seed), args.pgva, 502, trace)]
    print(f"VAEM on {args.vaem}:502, PGVA on {args.pgva}:502; Ctrl+C to stop", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.shutdown()
            s.server_close()
        trace.close()


if __name__ == "__main__":
    main()
