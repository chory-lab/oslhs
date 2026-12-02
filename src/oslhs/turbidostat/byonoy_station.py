"""
Byonoy plate reader station inside the sub-enclosure (ADDED 2026-11-01).

Jogged 2026-11-01 20:00-20:12 with the gripper (local/jog_sessions/2026-10-30T13-27-40.jsonl, waypoints
TB[reader, *], TB[lidpark, lid1], TB[plateA, grip0]). The deck model of the reader (setup_deck) and every
gripper move at the reader come from the constants below, in machine coordinates as jogged (ZG counts up going
DOWN; world gripper = X + 141, 373.85 - Y, 145 - ZG).

Rules (user, 2026-11-01):
  - Past the approach line (Y > APPROACH_Y) and whenever the reader lid is held (it is big), ZG never goes above
    ZG_CEILING (39, the height the lid was lifted to). The lid never leaves the sub-enclosure.
  - Absolute X can be shifted between sessions; the X delta from the plate pickup to the reader drop is the
    trusted number (PLATE_X_FROM_SOURCE). Shift the whole station with X_SHIFT.
  - No plate-lid lift and no push-down on the reader lid anymore.

PLR's pick_up_resource / drop_resource are not used here: they move X/Y at the current ZG and retract ZG to 0
after every grip (which would lift the lid above the ceiling). These helpers move one stage at a time instead,
X/Y and Z never together, and keep the resource tree up to date themselves. All moves go through the gantry's
move guard (~/.festo/move_guard.json): lowering in the sub-enclosure interior needs the top cover open.
"""

import asyncio
import logging

from pylabrobot.resources.coordinate import Coordinate

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- jogged positions (machine, gripper tool)
X_SHIFT = 0.0                 # mm added to every station X if the X frame has moved (see the docstring)
import os as _os, sys as _sys  # ADDED 2026-11-05: re-home offset, applied to every jogged X / Y below
pass  # (oslhs) removed: _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
from oslhs.deck.deck_offset import DX, DY  # noqa: E402

SOURCE_PLATE_GRIP_X = 166.109 + DX   # CHANGED 2026-11-05: + DX; TB[plateA, grip0]: calibration-only pick used to place the reader (Y 250.649,
                                 # ZG 70); not a plate holder the protocol uses
PLATE_X_FROM_SOURCE = 318.600    # trusted X delta: source plate grip -> reader plate release
PLATE_X = SOURCE_PLATE_GRIP_X + PLATE_X_FROM_SOURCE   # 484.709, TB[reader, plate1]
PLATE_Y = 339.929 + DY  # CHANGED 2026-11-05: + re-home offset (deck_offset.py)
PLATE_RELEASE_ZG = 101.0      # plate let go here and drops into the reader well
PLATE_PICK_ZG = 102.0         # plate gripped in the reader (seated ~1 mm lower than released; old model)
PLATE_CARRY_IN_ZG = 64.0      # held plate lowered to this at the approach line before moving in (and back out)
PLATE_EXIT_ZG = 77.0          # open fingers raised to this before backing out (an exit at 87 snagged)

# The reader is turned 180 deg vs the old deck (user, 2026-11-01, for space), so the plate sits on the other side of
# the lid's grip point than in the old model: the lid grip is 8.85 mm left (-X) of the plate release, as jogged.
# LID_X = 475.859             # ORIGINAL: TB[reader, lid0]
# LID_Y = 339.569             # ORIGINAL
# CHANGED 2026-11-03 (user: the lid pickup position was off, the jogged one is right): the lid was gripped at
# X 485.009 Y 340.68 ZG 59 in jog session 2026-10-30T13-27-40.jsonl, 14:34:10-14:35:01 (X +9.15 at ZG 40, then
# ZG to 50, Y +4 / back to 340.68, ZG to 59, grip). The plate was put in the reader at X 493.979 Y 341.459 ZG 102
# in the same session (14:41), also ~+9.3 in X from PLATE_X: the whole station may have shifted in X (X_SHIFT).
LID_X = 485.009 + DX  # CHANGED 2026-11-05: + re-home offset (deck_offset.py)
LID_Y = 340.680 + DY  # CHANGED 2026-11-05: + re-home offset (deck_offset.py)
LID_GRIP_ZG = 59.0
# LID_RELEASE_DZ = 3.0        # ORIGINAL: lid put back 3 mm below its grip depth so it seats (old model)
LID_RELEASE_DZ = 1.0          # CHANGED 2026-11-03 15:41 (user jogged the held lid down onto the reader): released at
                              # ZG 60 = LID_GRIP_ZG + 1 at X 485.009 Y 340.679 (read from the drives); waypoint
                              # TB[reader, lidrelease], calibration.sqlite transfer_events kind 'waypoint'

LID_PARK_X = LID_X            # TB[lidpark, lid1]
# LID_PARK_Y = 235.620        # ORIGINAL (jogged 2026-11-01 with the lid at X 475.859)
# LID_PARK_Y = 240.570        # CHANGED 2026-11-03 (user: "as jogged", jog session 14:36:00); replaced below
LID_PARK_Y = 225.570 + DY     # CHANGED 2026-11-05: + DY; CHANGED 2026-11-03 15:32 (user: "this is where the lid should be parked"): the lid at
                              # 240.57 caught the gripper on the plate drop into the reader (stall at ZG 95); jogged
                              # 15 mm toward the front and released at X 485.009 ZG 100 (jog session 15:32:48)
LID_PARK_ZG = 100.0           # lid released / gripped here

# APPROACH_Y = 313.83         # ORIGINAL: TB[reader, approach]
# CHANGED 2026-11-03 (user, stepwise transfer test): moved +20 mm in Y at X 485.009, ZG 0 and set as the approach
# line ("set this as the approach line and continue"). ZG is lowered here before moving +Y in; the lid and the plate
# (carry-in at PLATE_CARRY_IN_ZG, exit / back-out) all use it.
APPROACH_Y = 333.84 + DY      # CHANGED 2026-11-05: + DY; the approach line; ZG is lowered here before moving +Y in
ZG_CEILING = 39.0             # TB[reader, lidlift]: highest ZG past the approach line and while holding the lid
TRAVEL_ZG = 0.0               # ZG for travel on the open deck (and across the sub-enclosure border)

XY_SPEED = 120
Z_SPEED = 80
SETTLE_S = 1.0                # after a release, as in drop_resource

# ---------------------------------------------------------------- deck model (world), from the same numbers
READER_SIZE = Coordinate(155, 95.5, 33)    # ByonoyResource; lid 155 x 95.5 x 41 at z 33
LID_GRIP_ABOVE_BASE = 24.5                 # gripper z above the lid's centre (old model: pick offset +24.5)
PLATE_IN_READER_Z = 27.0                   # plate base above the reader origin (size_z - 6, old model)


def _world(x, y, zg):
    return Coordinate(x + 141.0, 373.85 - y, 145.0 - zg)


def reader_location() -> Coordinate:
    """Reader origin (front-left-bottom) in world coordinates: the lid is gripped at its centre."""
    g = _world(LID_X + X_SHIFT, LID_Y, LID_GRIP_ZG)
    return Coordinate(g.x - READER_SIZE.x / 2, g.y - READER_SIZE.y / 2,
                      g.z - LID_GRIP_ABOVE_BASE - 41 / 2 - READER_SIZE.z)


def lid_park_location() -> Coordinate:
    g = _world(LID_PARK_X + X_SHIFT, LID_PARK_Y, LID_PARK_ZG)
    return Coordinate(g.x - READER_SIZE.x / 2, g.y - READER_SIZE.y / 2, g.z - LID_GRIP_ABOVE_BASE - 41 / 2)


def plate_in_reader_location(plate) -> Coordinate:
    """Plate origin relative to the reader origin (plate gripped at its centre)."""
    g, r = _world(PLATE_X + X_SHIFT, PLATE_Y, PLATE_RELEASE_ZG), reader_location()
    return Coordinate(g.x - plate.get_size_x() / 2 - r.x, g.y - plate.get_size_y() / 2 - r.y, PLATE_IN_READER_Z)


# ---------------------------------------------------------------- moves
class StationError(RuntimeError):
    pass


def _pos(lh):
    b = lh.backend
    c = b.gantry.get_location().coordinates
    return {"ZP": c[0].position, "ZG": c[1].position, "X": c[2].position, "Y": c[3].position}


def _move(lh, speed, **axes):
    """One stage: X/Y together, or one Z axis. Raises on a refused or failed move."""
    b = lh.backend
    b._update_state(b.gantry.move_to(b._parse_movements(axes, velocity=speed)))


def _xy(lh, x=None, y=None):
    axes = {}
    if x is not None:
        axes["X"] = x + X_SHIFT
    if y is not None:
        axes["Y"] = y
    _move(lh, XY_SPEED, **axes)


def _zg(lh, zg):
    _move(lh, Z_SPEED, ZG=zg)


def _check_start(lh, what):
    """Every sequence starts and ends outside the approach line with ZG at travel height."""
    if getattr(lh.backend, "simulating", False):
        return
    p = _pos(lh)
    if p["Y"] > APPROACH_Y + 0.5 or p["ZG"] > TRAVEL_ZG + 3.0 or p["ZP"] > 3.0:
        raise StationError(f"{what}: not starting from travel height outside the reader "
                           f"(Y {p['Y']:.2f}, ZG {p['ZG']:.2f}, ZP {p['ZP']:.2f}); move the head out first")


def _grip(lh):
    lh.backend.grip()


def _release(lh):
    lh.backend.release()


async def lid_to_park(lh, byonoy):
    """Reader lid: off the reader -> park. Holding the lid, ZG stays at or below the ceiling."""
    _check_start(lh, "lid_to_park")
    lid = lh.deck.get_resource(byonoy.name + "_lid")
    logger.info("Byonoy lid: reader -> park")
    _xy(lh, LID_X, APPROACH_Y)
    _release(lh)
    _zg(lh, ZG_CEILING)
    _xy(lh, y=LID_Y)
    _zg(lh, LID_GRIP_ZG)
    _grip(lh)
    _zg(lh, ZG_CEILING)
    _xy(lh, LID_PARK_X, LID_PARK_Y)
    _zg(lh, LID_PARK_ZG)
    _release(lh)
    await asyncio.sleep(SETTLE_S)
    _zg(lh, TRAVEL_ZG)                  # outside the approach line and empty-handed
    lid.unassign()
    lh.deck.assign_child_resource(lid, location=lid_park_location())


async def lid_to_reader(lh, byonoy):
    """Reader lid: park -> back on the reader, released LID_RELEASE_DZ below its grip depth."""
    _check_start(lh, "lid_to_reader")
    lid = lh.deck.get_resource(byonoy.name + "_lid")
    logger.info("Byonoy lid: park -> reader")
    _xy(lh, LID_PARK_X, LID_PARK_Y)
    _release(lh)
    _zg(lh, LID_PARK_ZG)
    _grip(lh)
    _zg(lh, ZG_CEILING)
    _xy(lh, LID_X, LID_Y)
    _zg(lh, LID_GRIP_ZG + LID_RELEASE_DZ)
    _release(lh)
    await asyncio.sleep(SETTLE_S)
    _zg(lh, ZG_CEILING)
    _xy(lh, y=APPROACH_Y)
    _zg(lh, TRAVEL_ZG)
    lid.unassign()
    byonoy.assign_child_resource(lid, location=Coordinate(0, 0, READER_SIZE.z))


def _holder_grip(lh, plate_or_location, plate, dz):
    """Machine X, Y, ZG of the gripper on a plate at a deck location (plate centre + dz)."""
    from pylabrobot.liquid_handling.backends.festo.festo_backend import GripperTool
    loc = (plate_or_location if isinstance(plate_or_location, Coordinate)
           else plate_or_location.get_absolute_location())
    c = loc + plate.get_anchor(x="c", y="c", z="c") + Coordinate(0, 0, dz)
    m = lh.backend.convert_world_coords_to_machine_coords(c, GripperTool)
    return m["X"], m["Y"], m["ZG"]


PLATE_PICK_DZ = -6.0      # plate gripped 6 mm below its centre at the holder (old prepare_byonoy_read)


async def plate_to_reader(lh, byonoy, plate):
    """Plate: its deck holder -> the reader (lid must already be parked)."""
    _check_start(lh, "plate_to_reader")
    logger.info(f"{plate.name}: holder -> reader")
    hx, hy, hzg = _holder_grip(lh, plate, plate, PLATE_PICK_DZ)
    _move(lh, XY_SPEED, X=hx, Y=hy)
    _release(lh)
    _zg(lh, hzg)
    _grip(lh)
    _zg(lh, TRAVEL_ZG)
    _xy(lh, PLATE_X, APPROACH_Y)
    _zg(lh, PLATE_CARRY_IN_ZG)
    _xy(lh, y=PLATE_Y)
    _zg(lh, PLATE_RELEASE_ZG)
    _release(lh)
    await asyncio.sleep(SETTLE_S)
    _zg(lh, PLATE_EXIT_ZG)
    _xy(lh, y=APPROACH_Y)
    _zg(lh, TRAVEL_ZG)
    plate.unassign()
    byonoy.assign_child_resource(plate, location=plate_in_reader_location(plate))


async def plate_to_holder(lh, byonoy, plate, holder: Coordinate):
    """Plate: the reader -> a deck holder (released at the plate centre, 6 mm above where it is gripped)."""
    _check_start(lh, "plate_to_holder")
    logger.info(f"{plate.name}: reader -> holder")
    _xy(lh, PLATE_X, APPROACH_Y)
    _release(lh)
    _zg(lh, PLATE_EXIT_ZG)
    _xy(lh, y=PLATE_Y)
    _zg(lh, PLATE_PICK_ZG)
    _grip(lh)
    _zg(lh, PLATE_CARRY_IN_ZG)
    _xy(lh, y=APPROACH_Y)
    _zg(lh, TRAVEL_ZG)
    hx, hy, hzg = _holder_grip(lh, holder, plate, 0.0)
    _move(lh, XY_SPEED, X=hx, Y=hy)
    _zg(lh, hzg)
    _release(lh)
    await asyncio.sleep(SETTLE_S)
    _zg(lh, TRAVEL_ZG)
    plate.unassign()
    lh.deck.assign_child_resource(plate, location=holder)
