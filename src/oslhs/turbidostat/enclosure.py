"""
Sub-enclosure top cover, tied to the gantry move guard.

The guard (pylabrobot festo backend, move_guard.py, zones in ~/.festo/move_guard.json) refuses
lowering a Z axis in the sub-enclosure border, and in the interior unless the cover is open.
These helpers cover the other direction: never close the cover onto the head.

    from enclosure_cover import EnclosureCover
    from oslhs.turbidostat.enclosure import attach_cover, close_cover

    cover = EnclosureCover(simulating=simulating)
    attach_cover(lh, cover)
    cover.open_cover()
    ...                       # gripper work inside the sub-enclosure
    close_cover(lh, cover)    # raises if the carriage is still over the sub-enclosure
"""

from enclosure_cover import CoverError

# Must match the zone name in ~/.festo/move_guard.json
INTERIOR_ZONE = "sub-enclosure interior"


def attach_cover(lh, cover):
    """In simulation, make the guard's interior zone follow the simulated cover.

    On hardware the guard reads the cover's state from the Pi itself, so nothing is needed.
    """
    guard = lh.backend.gantry
    if cover.simulating and hasattr(guard, "set_condition"):
        guard.set_condition(INTERIOR_ZONE, cover.is_open)


def close_cover(lh, cover):
    """Close the cover, refusing if the carriage is over the sub-enclosure border or interior."""
    guard = lh.backend.gantry
    if not hasattr(guard, "assert_clear"):
        raise CoverError("move guard not configured (~/.festo/move_guard.json missing): "
                         "cannot verify the carriage is clear of the cover")
    guard.assert_clear()
    return cover.close_cover()
