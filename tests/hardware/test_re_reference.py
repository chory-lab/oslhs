"""
Re-reference (re-home) all gantry drives via the gRPC gantry service.

Usage:
    python test_re_reference.py
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck


async def re_reference(simulating=False):
    lh, _ = await setup_deck(simulating=simulating)

    print("Re-referencing all axes...")
    lh.backend.gantry.home(force=True)
    print("Done.")

    print("Referenced status:")
    status = lh.backend.gantry.is_referenced()
    for axis, referenced in status.items():
        print(f"  {axis}: {referenced}")


if __name__ == "__main__":
    simulating = "--simulating" in sys.argv
    asyncio.run(re_reference(simulating=simulating))
