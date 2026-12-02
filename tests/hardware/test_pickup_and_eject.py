"""
Pick up tips from column 0 of tip_rack_0, then eject them.

After every eject the camera checks the head (camera_tipcheck.verify_eject, 2026-10-27) and the run stops if the tips
are not verified off. --no-tip-check skips that.

Usage:
    python test_pickup_and_eject.py [--no-tip-check]
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck
from oslhs.motion import camera_tipcheck


async def main(tip_check=True):
    lh, res = await setup_deck(simulating=False)
    tip_rack = res["tip_racks"][0]

    for col, label in [(col, f"column {col}") for col in range(12)]:
        tips = tip_rack[col*8:(col+1)*8]
        print(f"tip_rack_0 {label}: picking up...")
        await lh.pick_up_tips(tips)
        print(f"tip_rack_0 {label}: ejecting...")
        await lh.drop_tips(tips)
        if tip_check:
            camera_tipcheck.verify_eject(f"r0c{col}")
        print(f"tip_rack_0 {label}: done.")

    print("All columns complete.")


asyncio.run(main(tip_check="--no-tip-check" not in sys.argv))
