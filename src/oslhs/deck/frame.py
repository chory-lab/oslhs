"""The Duke rig's machine frame <-> PLR deck ("world") frame.

Machine coordinates are the drives' positions in mm (X, Y, ZP, ZG). PLR places resources in a right-handed deck frame
with y towards the back and z up; on this rig machine Y grows towards the front and both Z axes grow downwards:

    world x = X + tool.x
    world y = y_flip - Y + tool.y
    world z = z_flip - Z(tool axis) + tool.z

The constants are the ones olh-pylabrobot's FestoLiquidHandler has hard-coded so far
(festo_backend.py convert_world_coords_to_machine_coords, PipettorTool / GripperTool offsets, 2026-12-01). They are
rig calibration, so they live here; the backend is to take a RigFrame instead of its constants.

NOT PORTABLE: the tool offsets (the spacing between the pipettor and gripper on the Festo head, and their offset
from the gantry reference) differ between machines. Every rig must measure its own and load them from its local
deck configuration; the defaults below are the Duke rig's. A machine's own values come from its rig.toml
([frame], loaded by oslhs.rig; README, "Calibration").
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Tool:
    """A tool on the head: the Z axis that carries it and its offset from the gantry X / Y / Z reference (mm)."""

    axis: str
    x: float
    y: float
    z: float


@dataclass(frozen=True)
class RigFrame:
    y_flip: float = 402.1
    z_flip: float = 223.0
    tools: dict[str, Tool] = field(default_factory=lambda: {
        "pipettor": Tool("ZP", 0.25, -2.5, 0.0),
        "gripper": Tool("ZG", 141.0, -28.25, -78.0),
    })

    def to_world(self, machine: dict[str, float], tool: str = "pipettor") -> tuple[float, float, float | None]:
        """Machine {X, Y, ZP/ZG} -> world (x, y, z); z is None when the tool's axis is not given."""
        t = self.tools[tool]
        z = machine.get(t.axis)
        return (machine["X"] + t.x, self.y_flip - machine["Y"] + t.y, None if z is None else self.z_flip - z + t.z)

    def to_machine(self, x: float, y: float, z: float | None = None, tool: str = "pipettor") -> dict[str, float]:
        """World (x, y[, z]) -> machine {X, Y[, tool axis]}."""
        t = self.tools[tool]
        out = {"X": x - t.x, "Y": self.y_flip - (y - t.y)}
        if z is not None:
            out[t.axis] = self.z_flip - (z - t.z)
        return out


DUKE = RigFrame()
