"""
Timing comparison: aspirate + dispense from media plate 4, column 0,
with pressure priming enabled vs disabled.

Picks up tips, runs one aspirate+dispense with priming ON, redoes with priming OFF,
then drops tips. Server logs will show how long _wait_output_pressure blocked each time.
"""

import asyncio
import sys
import time
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.turbidostat import setup_deck


async def run_aspirate_dispense(lh, media_plate, waste_washer, tip_rack, priming: bool):
    label = "WITH priming" if priming else "WITHOUT priming"
    lh.backend.priming_enabled = priming

    tips = tip_rack[0:8]
    print(f"\n--- {label} ---")
    print("Picking up tips...")
    await lh.pick_up_tips(tips)

    t0 = time.perf_counter()
    print("Aspirating from media_plate_3, column 0...")
    await lh.aspirate(media_plate[0:8], vols=[100] * 8, liquid_height=[1] * 8)
    aspirate_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    print("Dispensing to waste...")
    await lh.dispense([waste_washer] * 8, vols=[120] * 8, spread='tight', liquid_height=[10.5] * 8)
    dispense_ms = (time.perf_counter() - t1) * 1000

    print("Dropping tips...")
    await lh.drop_tips(tips)

    print(f"[{label}] aspirate wall time: {aspirate_ms:.0f} ms | dispense wall time: {dispense_ms:.0f} ms")
    return aspirate_ms, dispense_ms


async def test_aspirate_timing():
    lh, res = await setup_deck(simulating=False)

    media_plate = res["media_plates"][3]
    waste_washer = res["waste_washer"]
    tip_rack = res["tip_racks"][0]

    results = {}
    for priming in [True, False]:
        a_ms, d_ms = await run_aspirate_dispense(lh, media_plate, waste_washer, tip_rack, priming)
        results[priming] = (a_ms, d_ms)

    print("\n=== SUMMARY ===")
    for priming, (a_ms, d_ms) in results.items():
        label = "priming ON " if priming else "priming OFF"
        print(f"  {label}: aspirate {a_ms:.0f} ms, dispense {d_ms:.0f} ms")

    a_saved = results[False][0] - results[True][0]
    d_saved = results[False][1] - results[True][1]
    print(f"  Saved by priming: aspirate {a_saved:.0f} ms, dispense {d_saved:.0f} ms")


if __name__ == "__main__":
    asyncio.run(test_aspirate_timing())
