"""
Test Byonoy plate reader USB connection.

Opens the HID device, prints device info and available wavelengths,
then optionally runs a full absorbance read at 600 nm.

Usage:
    python test_byonoy_connect.py           # connect + check wavelengths only
    python test_byonoy_connect.py --read    # also run a 600 nm measurement
"""

import asyncio
import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from oslhs.turbidostat.byonoy import ByonoyAbsorbance96


async def test_byonoy_connect(do_read: bool = False):
    reader = ByonoyAbsorbance96()

    print("Opening HID connection...")
    await reader.io.setup()

    info = reader.io.device_info
    print(f"\nConnected:")
    print(f"  Product:      {info['product_string']}")
    print(f"  Manufacturer: {info['manufacturer_string']}")
    print(f"  Serial:       {info['serial_number']}")
    print(f"  VID/PID:      0x{info['vendor_id']:04X} / 0x{info['product_id']:04X}")

    if do_read:
        print("\nRunning reference measurement (takes ~15s)...")
        await reader.setup(verbose=False)
        print(f"Available wavelengths: {reader.available_wavelengths} nm")

        print("\nReading plate at 600 nm...")
        result = await reader.read_absorbance(wavelength=600)

        print(f"\nMeasurement at {result.wavelength} nm:")
        print("    " + "  ".join(f"{c:>5}" for c in range(1, 13)))
        for row_idx, row in enumerate(result.data):
            row_letter = chr(ord('A') + row_idx)
            print(f"{row_letter}   " + " ".join(f"{v:5.3f}" for v in row))
    else:
        print("\nConnection OK. Run with --read to do a full measurement.")

    await reader.io.stop()
    print("\nDone.")


if __name__ == "__main__":
    do_read = "--read" in sys.argv
    asyncio.run(test_byonoy_connect(do_read=do_read))
