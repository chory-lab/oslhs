"""
Eject tips directly via the Festo pipettor, without setting up the deck.

Then the camera checks the head (camera_tipcheck.verify_eject, 2026-10-27): the head moves to the check pose (ZP up
first) and the script exits 1 unless the tips are verified off. --no-tip-check skips that.

Usage:
    python test_eject_tips.py [--no-tip-check]
"""

import sys
pass  # (oslhs) removed: sys.path.insert(0, '..')

from pylabrobot.liquid_handling import LiquidHandler
from pylabrobot.liquid_handling.backends.festo.festo_backend import FestoLiquidHandler
from pylabrobot.resources.festo.festo_deck import FestoDeck
from oslhs.motion import camera_tipcheck


lh = LiquidHandler(backend=FestoLiquidHandler(simulating=False, home_on_setup=False), deck=FestoDeck())

print("Ejecting tips...")
response = lh.backend.pipettor.eject_tips()
print(f"Response: {response}")

if "--no-tip-check" not in sys.argv:
    try:
        camera_tipcheck.verify_eject("eject_tips")
    except camera_tipcheck.EjectNotVerified as e:
        print(e)
        sys.exit(1)
