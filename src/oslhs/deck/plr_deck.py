r"""The Duke deck as standard PLR resources, placed from the calibrated waypoints in log.db.

    uv run --project C:\Users\ChoryLab\oslhs --extra plr python -c "from oslhs.deck.plr_deck import build_deck; print(build_deck('TB').deck.summary())"

olh-pylabrobot's FestoDeck hard-codes the calibration (holder positions, per-rack column pitch and Y skew, and a
deep-well plate definition with shifted dx / dy). Here the deck is a plain PLR ``Deck`` and every labware item is
its standard PLR definition, placed so that each column's row-A centre lands on the head's calibrated position:

- Each site has two waypoints in log.db (``deck_db.DeckLayout``): the head's machine X / Y over row A of column 0
  and of column 11 (``<site>.col0.<action>`` / ``<site>.col11.<action>``). Columns in between are interpolated,
  exactly as ``DeckLayout.column`` / ``tip_column`` do for the scripts.
- The resource is placed so that its A1 centre is at column 0's point (through ``frame.RigFrame``). Every item of
  column c is then shifted by the (dx, dy) that puts its row-A centre on column c's point. Row spacing and all
  sizes / heights stay the standard definition's.
- The measured pitch is shorter than nominal (tips0: 98.43 mm over 11 columns = 8.948 vs 9.0), so the shift grows
  to ~0.6 mm at column 11. ``Site.max_shift_mm`` reports it.

Z is not fitted: ZP / ZG heights stay in the waypoints, which the scripts use directly. Each site's world z is the
value FestoDeck used (``SITES``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pylabrobot.resources import (
    Brand_96_wellplate_2200ul_Vb,
    Coordinate,
    Cor_96_wellplate_360ul_Fb,
    Deck,
    ItemizedResource,
)
from pylabrobot.resources.festo.festo_tips import Festo1000uLTipRack

from oslhs.deck.frame import DUKE, RigFrame

N_COLS = 12

# site -> (waypoint action, PLR factory, world z of the resource origin). z: FestoDeck's tip holder 106.5, plate
# holder 72.5; not calibrated here.
SITES: dict[str, tuple[str, Callable[[str], ItemizedResource], float]] = {
    "tips0": ("seat", Festo1000uLTipRack, 106.5),
    "tips1": ("seat", Festo1000uLTipRack, 106.5),
    "deep0": ("pipette", Brand_96_wellplate_2200ul_Vb, 72.5),
    "deep1": ("pipette", Brand_96_wellplate_2200ul_Vb, 72.5),
    "deep2": ("pipette", Brand_96_wellplate_2200ul_Vb, 72.5),
    "deep3": ("pipette", Brand_96_wellplate_2200ul_Vb, 72.5),
    "shaker0": ("pipette", Cor_96_wellplate_360ul_Fb, 72.5),
    "shaker1": ("pipette", Cor_96_wellplate_360ul_Fb, 72.5),
}


@dataclass
class Site:
    name: str
    resource: ItemizedResource
    waypoint_ids: tuple[Any, Any]
    pitch_mm: float
    max_shift_mm: float


@dataclass
class DukeDeck:
    deck: Deck
    sites: dict[str, Site] = field(default_factory=dict)
    source: str = ""

    def __getitem__(self, site: str) -> ItemizedResource:
        return self.sites[site].resource


def row_a_centre(resource: ItemizedResource, col: int) -> Coordinate:
    """World centre (x, y; z at the item's bottom) of row A, column ``col``."""
    return resource.get_item((0, col)).get_absolute_location(x="c", y="c", z="b")


def place_site(deck: Deck, resource: ItemizedResource, col0: Mapping[str, float], col11: Mapping[str, float],
               z: float, frame: RigFrame = DUKE) -> tuple[float, float]:
    """Place ``resource`` on ``deck`` so each column's row-A centre is under the head's calibrated position.

    Args:
        col0, col11: machine {"X", "Y"} of the pipettor head over row A of columns 0 and 11.

    Returns:
        (pitch between columns in mm, the largest per-column shift applied in mm).
    """
    if resource.num_items_x != N_COLS:
        raise ValueError(f"expected {N_COLS} columns, {resource.name} has {resource.num_items_x}")
    deck.assign_child_resource(resource, location=Coordinate(0, 0, z))
    targets = []
    for c in range(N_COLS):
        f = c / (N_COLS - 1)
        machine = {"X": col0["X"] + f * (col11["X"] - col0["X"]), "Y": col0["Y"] + f * (col11["Y"] - col0["Y"])}
        x, y, _ = frame.to_world(machine)
        targets.append((x, y))
    a1 = row_a_centre(resource, 0)
    resource.location = resource.location + Coordinate(targets[0][0] - a1.x, targets[0][1] - a1.y, 0)
    max_shift = 0.0
    for c in range(1, N_COLS):
        now = row_a_centre(resource, c)
        d = Coordinate(targets[c][0] - now.x, targets[c][1] - now.y, 0)
        max_shift = max(max_shift, (d.x**2 + d.y**2) ** 0.5)
        for r in range(resource.num_items_y):
            item = resource.get_item((r, c))
            item.location = item.location + d
    span = ((targets[-1][0] - targets[0][0]) ** 2 + (targets[-1][1] - targets[0][1]) ** 2) ** 0.5
    return span / (N_COLS - 1), max_shift


def build_deck(layout: Any = "TB", frame: RigFrame = DUKE, sites: Mapping | None = None) -> DukeDeck:
    """Build the deck for a deck layout.

    Args:
        layout: a deck layout name in log.db (read through ``deck_db.DeckLayout``), or an object with ``points``
            (key -> {"X", "Y", "id", ...}) and optionally ``source``.
        frame: machine <-> world frame.
        sites: override of ``SITES``. Sites whose two waypoints are missing are skipped.
    """
    if isinstance(layout, str):
        from oslhs.deck.deck_db import DeckLayout

        layout = DeckLayout(layout)
    points = layout.points
    out = DukeDeck(Deck(size_x=600, size_y=600, size_z=150), source=str(getattr(layout, "source", "")))
    for name, (action, factory, z) in (sites or SITES).items():
        p0, p11 = points.get(f"{name}.col0.{action}"), points.get(f"{name}.col11.{action}")
        if not p0 or not p11:
            continue
        resource = factory(name)
        pitch, shift = place_site(out.deck, resource, p0, p11, z, frame)
        out.sites[name] = Site(name, resource, (p0.get("id"), p11.get("id")), pitch, shift)
    return out
