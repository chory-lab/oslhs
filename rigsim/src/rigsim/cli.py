"""rigsim serve: run the simulated rig until Ctrl+C, printing the address map."""

from __future__ import annotations

import argparse
import time
from datetime import datetime
from pathlib import Path

from .cmmt import DriveQuirks
from .rig import Rig


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rigsim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="serve the simulated Duke rig on 127.0.10.N:502")
    s.add_argument("--trace", type=Path, default=None, help="trace SQLite path (default runs/<stamp>/trace.sqlite)")
    s.add_argument("--no-trp-after-stop", action="store_true", help="drive never sets target_position_reached "
                                                                     "after a stop/jog (edcon 1.0.x hang case)")
    s.add_argument("--mailbox-delay", type=float, default=0.0, help="parameter mailbox busy time (s)")
    args = ap.parse_args(argv)
    if args.cmd == "serve":
        trace = args.trace or Path("runs") / datetime.now().strftime("%Y-%m-%d_%H%M%S") / "trace.sqlite"
        quirks = DriveQuirks(trp_after_stop=not args.no_trp_after_stop, mailbox_delay_s=args.mailbox_delay)
        with Rig(trace, quirks=quirks, meta={"cmd": "serve"}) as rig:
            for real, ip in rig.address_map.items():
                print(f"{rig.real_ips[real]:>4}  {real} -> {ip}:502")
            print(f"trace: {trace}  (Ctrl+C to stop)")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
