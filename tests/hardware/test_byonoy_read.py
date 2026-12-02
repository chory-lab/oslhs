"""
Initialize Byonoy reader (runs reference scan), then wait for user to place
a plate before taking a measurement.

Usage:
    python test_byonoy_read.py
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def test_byonoy_read():
    reader = ByonoyAbsorbance96()

    print("Initializing reader (running reference scan, ~15s)...")
    await reader.setup()

    input("\nPlace plate in reader, then press Enter to measure...")

    print("Reading plate at 600 nm...")
    result = await reader.read_absorbance(wavelength=600)

    print(f"\nMeasurement at {result.wavelength} nm:")
    print("    " + "  ".join(f"{c:>5}" for c in range(1, 13)))
    for row_idx, row in enumerate(result.data):
        row_letter = chr(ord('A') + row_idx)
        print(f"{row_letter}   " + " ".join(f"{v:5.3f}" for v in row))

    flat = [result.data[row][col] for col in range(12) for row in range(8)]
    print(f"\nFlat array (column-major, 96 values):")
    print([round(v, 4) for v in flat])

    await reader.stop()


if __name__ == "__main__":
    asyncio.run(test_byonoy_read())
