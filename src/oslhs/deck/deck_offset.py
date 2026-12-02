"""Machine-frame offset for every deck position jogged before the 2026-11-05 re-home.

ADDED 2026-11-05 (user: "after homing some cords and references may be off ... the new tip locs ... should serve as
references for the location of all other items on the deck"). The deck layout itself did not change.

Newest tip waypoints (jog session 2026-10-30T13-27-40.jsonl, 15:27:35-15:37:42) minus the previous set (13:06:56-13:11:36):

                 dX        dY       dZP
    tips0 col0   -93.270   -1.739   +0.100
    tips0 col11  -93.300   -0.749   -1.152
    tips1 col0   -93.270   -0.630   -0.091
    tips1 col11  -93.601   -0.629   -2.100

DX / DY are the medians. ZP is not shifted: the two col0 jogs agree within 0.1 mm; the col11 ones scatter 1-2 mm,
which is hand-jog depth, not a frame shift. ZG has no reference among the tips and is not shifted.

Every position jogged before the re-home is written as  <jogged value> + DX  (or + DY) in the scripts, so the
offset can be changed here in one place. Set both to 0.0 to go back to the pre-re-home frame.
"""

DX = -93.285
DY = -0.690
DZP = 0.0
