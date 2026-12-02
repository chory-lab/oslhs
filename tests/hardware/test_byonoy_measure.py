"""
Initialize Byonoy and take a single measurement.
Place a plate in the reader when prompted.

Usage:
    python test_byonoy_measure.py
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def main():
    reader = ByonoyAbsorbance96()
    await reader.setup()

    input("\nPlace plate in reader and press Enter to measure...")

    result = await reader.read_absorbance(wavelength=600)

    print("\nAbsorbance at 600nm:")
    for i, row in enumerate(result.data):
        label = chr(ord('A') + i)
        print(f"  Row {label}: {[round(v, 4) for v in row]}")

    await reader.stop()


asyncio.run(main())
