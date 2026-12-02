"""Read a plate on the Byonoy Absorbance 96 and print the results."""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def read_plate(wavelength: int = 600):
    reader = ByonoyAbsorbance96()

    input("Remove the plate from the Byonoy before initialization (press Enter to continue)...")
    await reader.setup()

    input("Place the plate in the Byonoy now (press Enter to read)...")
    result = await reader.read_absorbance(wavelength=wavelength)

    print(f"\nAbsorbance at {wavelength} nm:\n")
    header = "     " + "  ".join(f"{col+1:>6}" for col in range(12))
    print(header)
    for row_idx, row in enumerate(result.data):
        row_label = chr(ord("A") + row_idx)
        values = "  ".join(f"{v:6.3f}" for v in row)
        print(f"  {row_label}  {values}")

    await reader.stop()


if __name__ == "__main__":
    wl = 600
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        wl = int(sys.argv[1])
    asyncio.run(read_plate(wavelength=wl))
