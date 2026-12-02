"""
Run 10 eject cycles directly on the PLR backend's pipettor.

After the last cycle the camera checks the head (camera_tipcheck.verify_eject, 2026-10-27): the head moves to the
check pose (ZP up first) and the script exits 1 unless no tips are left. --no-tip-check skips that.

Usage:
    python test_eject_cycles.py [--no-tip-check]
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck
from oslhs.motion import camera_tipcheck


async def main():
    lh, res = await setup_deck(simulating=False)

    for i in range(10):
        print(f"Eject {i+1}/10...")
        lh.backend.pipettor.eject_tips()
        print(f"  OK")

    if "--no-tip-check" not in sys.argv:
        try:
            camera_tipcheck.verify_eject("eject_cycles")
        except camera_tipcheck.EjectNotVerified as e:
            print(e)
            sys.exit(1)

    print("Done.")


asyncio.run(main())
