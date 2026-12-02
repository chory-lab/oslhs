r"""oslhs.deck.plr_deck: standard PLR labware placed from calibrated row-A waypoints.

    uv run --project C:\Users\ChoryLab\oslhs --extra plr --with pytest pytest tests/test_plr_deck.py
"""

import os
from types import SimpleNamespace

import pytest

pytest.importorskip("pylabrobot")

from oslhs.deck.frame import DUKE, RigFrame  # noqa: E402
from oslhs.deck.plr_deck import N_COLS, build_deck, row_a_centre  # noqa: E402

POINTS = {  # current TB values (log.db ids 336/337, 249/250)
    "tips0.col0.seat": {"X": 105.093, "Y": 10.078, "id": 336},
    "tips0.col11.seat": {"X": 203.526, "Y": 9.679, "id": 337},
    "deep0.col0.pipette": {"X": 104.14, "Y": 128.42, "id": 249},
    "deep0.col11.pipette": {"X": 202.99, "Y": 128.42, "id": 250},
}


def _machine_at(site, col):
    p0, p11 = POINTS[f"{site}.col0.{'seat' if site.startswith('tips') else 'pipette'}"], \
        POINTS[f"{site}.col11.{'seat' if site.startswith('tips') else 'pipette'}"]
    f = col / (N_COLS - 1)
    return p0["X"] + f * (p11["X"] - p0["X"]), p0["Y"] + f * (p11["Y"] - p0["Y"])


def test_frame_round_trip():
    for tool in ("pipettor", "gripper"):
        axis = DUKE.tools[tool].axis
        m = {"X": 123.4, "Y": 56.7, axis: 42.0}
        assert DUKE.to_machine(*DUKE.to_world(m, tool), tool=tool) == pytest.approx(m)


@pytest.mark.parametrize("site", ["tips0", "deep0"])
@pytest.mark.parametrize("col", [0, 1, 5, 11])
def test_every_column_row_a_is_under_its_waypoint(site, col):
    d = build_deck(SimpleNamespace(points=POINTS))
    c = row_a_centre(d[site], col)
    m = DUKE.to_machine(c.x, c.y)
    assert (m["X"], m["Y"]) == pytest.approx(_machine_at(site, col), abs=1e-4)  # PLR Coordinate keeps 0.1 um


def test_rows_keep_the_standard_spacing():
    d = build_deck(SimpleNamespace(points=POINTS))
    for col in (0, 11):
        a = d["deep0"].get_item((0, col)).get_absolute_location(x="c", y="c")
        h = d["deep0"].get_item((7, col)).get_absolute_location(x="c", y="c")
        assert (a.y - h.y, a.x - h.x) == pytest.approx((63.0, 0.0))


def test_pitch_and_shift_are_reported():
    s = build_deck(SimpleNamespace(points=POINTS)).sites["tips0"]
    assert s.pitch_mm == pytest.approx(8.9485, abs=1e-3)
    # the fork's Festo1000uLTipRack already defaults to an 8.951 mm pitch (a rig value; nominal 9.0), so the
    # largest shift here is mostly col 11's Y skew (-0.399 mm)
    assert 0.35 < s.max_shift_mm < 0.45
    assert s.waypoint_ids == (336, 337)


def test_sites_without_waypoints_are_skipped():
    assert set(build_deck(SimpleNamespace(points=POINTS)).sites) == {"tips0", "deep0"}


def test_other_frame_moves_everything():
    d = build_deck(SimpleNamespace(points=POINTS), frame=RigFrame(y_flip=500.0))
    c = row_a_centre(d["tips0"], 0)
    assert RigFrame(y_flip=500.0).to_machine(c.x, c.y)["Y"] == pytest.approx(10.078)


@pytest.mark.skipif(not os.path.exists(r"C:\Users\ChoryLab\oslhs-protocol-testing\log.db"), reason="no log.db")
def test_builds_from_log_db_read_only():
    d = build_deck("TB")
    assert {"tips0", "tips1", "deep0", "shaker0"} <= set(d.sites)
    assert all(abs(s.pitch_mm - 9.0) < 0.1 for s in d.sites.values())
