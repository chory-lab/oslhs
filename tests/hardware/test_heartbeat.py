"""
Test whether the heartbeat prevents USB drops during idle periods.

Initializes the Byonoy, then reads every 60 seconds for N cycles.
Run once with heartbeat enabled (default) and once with it disabled.

Usage:
    python test_heartbeat.py                  # with heartbeat (default)
    python test_heartbeat.py --no-heartbeat   # without heartbeat
    python test_heartbeat.py --cycles 5       # run 5 cycles (default: 10)
    python test_heartbeat.py --interval 60    # seconds between reads (default: 60)
"""

import asyncio
import sys
import time
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def main(heartbeat: bool, cycles: int, interval: int):
    reader = ByonoyAbsorbance96()

    if not heartbeat:
        # Patch out the heartbeat loop before setup
        async def _noop_heartbeat_loop(self):
            self._stop_heartbeat.wait()
        import types
        reader._heartbeat_loop = types.MethodType(_noop_heartbeat_loop, reader)

    print(f"Heartbeat: {'ON' if heartbeat else 'OFF'}")
    print(f"Cycles: {cycles}, Interval: {interval}s")
    print()

    print("Initializing...")
    await reader.setup()
    print(f"Ready. Wavelengths: {reader.available_wavelengths} nm\n")

    for i in range(cycles):
        print(f"--- Cycle {i+1}/{cycles} --- waiting {interval}s...")
        time.sleep(interval)

        t0 = time.time()
        try:
            result = await reader.read_absorbance(wavelength=600)
            elapsed = time.time() - t0
            flat = [v for row in result.data for v in row]
            avg = sum(flat) / len(flat)
            print(f"  OK ({elapsed:.1f}s) avg_abs={avg:.4f}")
        except Exception as e:
            elapsed = time.time() - t0
            print(f"  FAILED ({elapsed:.1f}s): {e}")

    await reader.stop()
    print("\nDone.")


if __name__ == "__main__":
    heartbeat = "--no-heartbeat" not in sys.argv
    cycles = 10
    interval = 60

    for i, arg in enumerate(sys.argv):
        if arg == "--cycles" and i + 1 < len(sys.argv):
            cycles = int(sys.argv[i + 1])
        if arg == "--interval" and i + 1 < len(sys.argv):
            interval = int(sys.argv[i + 1])

    asyncio.run(main(heartbeat=heartbeat, cycles=cycles, interval=interval))
