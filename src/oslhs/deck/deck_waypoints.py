"""Deck waypoints for protocols: every position the rig uses, in the CURRENT machine frame.

Generated 2026-11-06 from the constants the sandbox tests ran with on 2026-11-05/06 (cover test 8/8 on deep0-3,
pipetting locations deep0-3, tip pickup tips0 col11, eject), plus the shaker cover waypoints jogged 2026-11-06.

Frame: machine coordinates (mm) after the 2026-11-05 14:30 re-home. Positions jogged before that home are
<jogged> + deck_offset (DX -93.285, DY -0.69, ZP / ZG unshifted; sandbox/deck_offset.py). If the rig is re-homed and the
frame moves again, re-jog the four tip waypoints and shift everything else by the same median delta.

Keys are "<site>.<feature>.<action>". Each record:
    X, Y    head X / Y (mm, machine frame)
    ZP      pipettor depth where the pipettor goes down (None: ZP stays at travel, 0)
    ZG      gripper depth where the gripper goes down (None: ZG stays at travel, 0)
    status  "jogged"  = read from the drives at a user waypoint in this frame
            "shifted" = jogged in the old frame + deck_offset
            "derived" = computed from other points, never jogged (confirm before relying on it)
    source  where the number came from

Larger ZP / ZG = lower (deeper). Travel height is ZP 0 / ZG 0. Never lower a Z axis inside the sub-enclosure
(X >= ZONES["subenclosure_interior_x_min"]) unless its cover is open (~/.festo/move_guard.json enforces this).
"""

FRAME = {"homed": "2026-11-05T14:30:46", "DX_from_previous": -93.285, "DY_from_previous": -0.69, "DZP": 0.0}

ZONES = {'subenclosure_border_x_min': 265.544, 'subenclosure_interior_x_min': 337.995}

DECK = {   'tips0.col0.seat': {   'X': 13.319,
                           'Y': 9.84,
                           'ZP': 94.104,
                           'ZG': None,
                           'status': 'jogged',
                           'source': 'TB[tips0, col0] 2026-11-05 15:27:35, jog session 2026-10-30T13-27-40'},
    'tips0.col11.seat': {   'X': 111.719,
                            'Y': 10.83,
                            'ZP': 92.86,
                            'ZG': None,
                            'status': 'jogged',
                            'source': 'TB[tips0, col11] 2026-11-05 15:29:40, jog session 2026-10-30T13-27-40'},
    'tips1.col0.seat': {   'X': 163.289,
                           'Y': 10.08,
                           'ZP': 93.724,
                           'ZG': None,
                           'status': 'jogged',
                           'source': 'TB[tips1, col0] 2026-11-05 15:37:42, jog session 2026-10-30T13-27-40'},
    'tips1.col11.seat': {   'X': 261.749,
                            'Y': 10.08,
                            'ZP': 92.716,
                            'ZG': None,
                            'status': 'jogged',
                            'source': 'TB[tips1, col11] 2026-11-05 15:36:45, jog session 2026-10-30T13-27-40'},
    'deep0.cover.grip': {   'X': -60.015,
                            'Y': 130.739,
                            'ZP': None,
                            'ZG': 33.0,
                            'status': 'shifted',
                            'source': 'TB[deepC0, grip0] + deck_offset; ZG = single-cover pick'},
    'deep0.cover.grip_stacked': {   'X': -60.015,
                                    'Y': 130.739,
                                    'ZP': None,
                                    'ZG': 25.0,
                                    'status': 'shifted',
                                    'source': 'TB[deepC0, grip0] + deck_offset; ZG = top cover of a stack of two'},
    'deep0.cover.release': {   'X': -60.015,
                               'Y': 130.739,
                               'ZP': None,
                               'ZG': 24.0,
                               'status': 'shifted',
                               'source': 'TB[deepC0, grip0] + deck_offset; ZG = release (single or onto a stack)'},
    'deep0.col0.pipette': {   'X': 10.994,
                              'Y': 128.729,
                              'ZP': 49.995,
                              'ZG': None,
                              'status': 'shifted',
                              'source': 'deep0 col0 jogged (tips on) + deck_offset'},
    'deep0.col11.pipette': {   'X': 109.845,
                               'Y': 128.729,
                               'ZP': 49.995,
                               'ZG': None,
                               'status': 'shifted',
                               'source': 'deep0 col11 jogged (tips on) + deck_offset'},
    'deep1.cover.grip': {   'X': 89.894,
                            'Y': 130.74,
                            'ZP': None,
                            'ZG': 33.0,
                            'status': 'shifted',
                            'source': 'TB[deepC1, grip0] + deck_offset; ZG = single-cover pick'},
    'deep1.cover.grip_stacked': {   'X': 89.894,
                                    'Y': 130.74,
                                    'ZP': None,
                                    'ZG': 25.0,
                                    'status': 'shifted',
                                    'source': 'TB[deepC1, grip0] + deck_offset; ZG = top cover of a stack of two'},
    'deep1.cover.release': {   'X': 89.894,
                               'Y': 130.74,
                               'ZP': None,
                               'ZG': 24.0,
                               'status': 'shifted',
                               'source': 'TB[deepC1, grip0] + deck_offset; ZG = release (single or onto a stack)'},
    'deep1.col0.pipette': {   'X': 159.854,
                              'Y': 128.729,
                              'ZP': 49.995,
                              'ZG': None,
                              'status': 'shifted',
                              'source': 'deep1 col0 jogged (tips on) + deck_offset'},
    'deep1.col11.pipette': {   'X': 259.874,
                               'Y': 128.729,
                               'ZP': 44.996,
                               'ZG': None,
                               'status': 'shifted',
                               'source': 'deep1 col11 jogged (tips on) + deck_offset; ZP 44.996 suspect (5 mm '
                                         'shallower than col0, likely a jog error)'},
    'deep2.cover.grip': {   'X': -60.016,
                            'Y': 251.04,
                            'ZP': None,
                            'ZG': 33.0,
                            'status': 'shifted',
                            'source': 'head jogged over deep2 2026-11-03 16:30 + deck_offset; ZG = single-cover pick'},
    'deep2.cover.grip_stacked': {   'X': -60.016,
                                    'Y': 251.04,
                                    'ZP': None,
                                    'ZG': 25.0,
                                    'status': 'shifted',
                                    'source': 'head jogged over deep2 2026-11-03 16:30 + deck_offset; ZG = top cover '
                                              'of a stack of two'},
    'deep2.cover.release': {   'X': -60.016,
                               'Y': 251.04,
                               'ZP': None,
                               'ZG': 24.0,
                               'status': 'shifted',
                               'source': 'head jogged over deep2 2026-11-03 16:30 + deck_offset; ZG = release (single '
                                         'or onto a stack)'},
    'deep2.col0.pipette': {   'X': 10.993,
                              'Y': 249.03,
                              'ZP': 49.995,
                              'ZG': None,
                              'status': 'derived',
                              'source': 'deep0 col0 + (deep2 cover - deep0 cover) X/Y; not jogged'},
    'deep2.col11.pipette': {   'X': 109.844,
                               'Y': 249.03,
                               'ZP': 49.995,
                               'ZG': None,
                               'status': 'derived',
                               'source': 'deep0 col11 + (deep2 cover - deep0 cover) X/Y; not jogged'},
    'deep3.cover.grip': {   'X': 89.894,
                            'Y': 251.04,
                            'ZP': None,
                            'ZG': 33.0,
                            'status': 'derived',
                            'source': 'deep2 + deep0->deep1 X step (149.909) + deck_offset; ZG = single-cover pick'},
    'deep3.cover.grip_stacked': {   'X': 89.894,
                                    'Y': 251.04,
                                    'ZP': None,
                                    'ZG': 25.0,
                                    'status': 'derived',
                                    'source': 'deep2 + deep0->deep1 X step (149.909) + deck_offset; ZG = top cover of '
                                              'a stack of two'},
    'deep3.cover.release': {   'X': 89.894,
                               'Y': 251.04,
                               'ZP': None,
                               'ZG': 24.0,
                               'status': 'derived',
                               'source': 'deep2 + deep0->deep1 X step (149.909) + deck_offset; ZG = release (single or '
                                         'onto a stack)'},
    'deep3.col0.pipette': {   'X': 159.854,
                              'Y': 249.029,
                              'ZP': 49.995,
                              'ZG': None,
                              'status': 'derived',
                              'source': 'deep1 col0 + (deep3 cover - deep1 cover) X/Y; not jogged'},
    'deep3.col11.pipette': {   'X': 259.874,
                               'Y': 249.029,
                               'ZP': 44.996,
                               'ZG': None,
                               'status': 'derived',
                               'source': 'deep1 col11 + (deep3 cover - deep1 cover) X/Y; not jogged; ZP 44.996 suspect '
                                         '(5 mm shallower than col0, likely a jog error)'},
    'shaker1.plate.grip': {   'X': 84.494,
                              'Y': 370.02,
                              'ZP': None,
                              'ZG': 70.0,
                              'status': 'shifted',
                              'source': "'plate from shaker pickup x, y, zg' 2026-11-04 17:24:40 + deck_offset"},
    'shaker1.plate.path0': {   'X': 84.494,
                               'Y': 345.029,
                               'ZP': None,
                               'ZG': 15.0,
                               'status': 'shifted',
                               'source': 'plate lift-off stair-step (Y, then ZG), test_byonoy_lid_remove.SHAKER_PATH + '
                                         'deck_offset'},
    'shaker1.plate.path1': {   'X': 84.494,
                               'Y': 365.039,
                               'ZP': None,
                               'ZG': 35.0,
                               'status': 'shifted',
                               'source': 'plate lift-off stair-step (Y, then ZG), test_byonoy_lid_remove.SHAKER_PATH + '
                                         'deck_offset'},
    'shaker1.plate.path2': {   'X': 84.494,
                               'Y': 365.039,
                               'ZP': None,
                               'ZG': 45.0,
                               'status': 'shifted',
                               'source': 'plate lift-off stair-step (Y, then ZG), test_byonoy_lid_remove.SHAKER_PATH + '
                                         'deck_offset'},
    'shaker1.cover.grip': {   'X': 80.369,
                              'Y': 369.99,
                              'ZP': None,
                              'ZG': 62.0,
                              'status': 'jogged',
                              'source': 'TB[shaker1, cover] 2026-11-06 10:16:47 (gripped and lifted to ZG 47 by hand)'},
    'shaker0.cover.grip': {   'X': -69.36,
                              'Y': 369.99,
                              'ZP': None,
                              'ZG': 62.0,
                              'status': 'jogged',
                              'source': 'TB[shaker0, cover] 2026-11-06 10:17:47; ZG = shaker0 plate ZG (70.0, assumed '
                                        '= shaker1) + shaker1 cover-plate delta (-8.0); matches the hand grip at 62'},
    'shaker0.plate.grip': {   'X': -65.235,
                              'Y': 370.02,
                              'ZP': None,
                              'ZG': 70.0,
                              'status': 'derived',
                              'source': 'shaker1 plate + (shaker0 cover - shaker1 cover) X/Y; ZG assumed = shaker1; '
                                        'not jogged'},
    'carry.back': {   'X': 326.894,
                      'Y': 368.85,
                      'ZP': None,
                      'ZG': 0.0,
                      'status': 'shifted',
                      'source': 'along the back at travel, jogged 2026-11-04 14:39:06 + deck_offset'},
    'carry.forward': {   'X': 326.894,
                         'Y': 328.62,
                         'ZP': None,
                         'ZG': 0.0,
                         'status': 'shifted',
                         'source': 'forward, jogged 2026-11-04 14:39:15 + deck_offset'},
    'reader.plate.release': {   'X': 392.714,
                                'Y': 340.769,
                                'ZP': None,
                                'ZG': 103.0,
                                'status': 'shifted',
                                'source': 'plate let go into the reader (test_byonoy_lid_remove), jogged 2026-11-04 + '
                                          'deck_offset'},
    'reader.plate.release_station': {   'X': 391.424,
                                        'Y': 339.239,
                                        'ZP': None,
                                        'ZG': 101.0,
                                        'status': 'shifted',
                                        'source': 'byonoy_station.PLATE_X/Y (TB[reader, plate1]); older than '
                                                  'reader.plate.release'},
    'reader.plate.pick': {   'X': 391.424,
                             'Y': 339.239,
                             'ZP': None,
                             'ZG': 102.0,
                             'status': 'shifted',
                             'source': 'byonoy_station.PLATE_PICK_ZG (plate seated ~1 mm below where released)'},
    'reader.plate.carry_in': {   'X': 391.424,
                                 'Y': 333.15,
                                 'ZP': None,
                                 'ZG': 64.0,
                                 'status': 'shifted',
                                 'source': 'held plate lowered here on the approach line before moving +Y in'},
    'reader.plate.exit': {   'X': 391.424,
                             'Y': 339.239,
                             'ZP': None,
                             'ZG': 77.0,
                             'status': 'shifted',
                             'source': 'open fingers raised here before backing out (87 snagged)'},
    'reader.lid.grip': {   'X': 391.724,
                           'Y': 339.99,
                           'ZP': None,
                           'ZG': 59.0,
                           'status': 'shifted',
                           'source': 'TB[reader, lid0] + deck_offset'},
    'reader.lid.release': {   'X': 391.724,
                              'Y': 339.99,
                              'ZP': None,
                              'ZG': 60.0,
                              'status': 'shifted',
                              'source': 'TB[reader, lidrelease] 2026-11-03 15:41 + deck_offset'},
    'reader.lid.lift': {   'X': 391.724,
                           'Y': 339.99,
                           'ZP': None,
                           'ZG': 39.0,
                           'status': 'shifted',
                           'source': 'TB[reader, lidlift]: highest ZG inside the reader / while holding the lid (never '
                                     'higher)'},
    'reader.lid.park': {   'X': 391.724,
                           'Y': 224.88,
                           'ZP': None,
                           'ZG': 100.0,
                           'status': 'shifted',
                           'source': 'lid park 2026-11-03 15:32 + deck_offset'},
    'reader.approach': {   'X': 391.724,
                           'Y': 333.15,
                           'ZP': None,
                           'ZG': None,
                           'status': 'shifted',
                           'source': 'approach line (Y only); ZG lowered here before moving +Y in'},
    'plateA.grip': {   'X': 72.824,
                       'Y': 249.959,
                       'ZP': None,
                       'ZG': 70.0,
                       'status': 'shifted',
                       'source': 'TB[plateA, grip0] (calibration-only source plate used to place the reader) + '
                                 'deck_offset'}}


def get(name):
    """One waypoint record by key, e.g. get("deep0.cover.grip")."""
    return DECK[name]


def xy(name):
    p = DECK[name]
    return p["X"], p["Y"]


def _line(a, b, col):
    f = col / 11.0
    return tuple(round(a[k] + (b[k] - a[k]) * f, 3) for k in ("X", "Y", "ZP"))


def column(plate, col):
    """Row A pipetting X / Y / ZP for deep<plate> column 0..11 (linear between the col0 and col11 points)."""
    return _line(DECK[f"deep{plate}.col0.pipette"], DECK[f"deep{plate}.col11.pipette"], col)


def tip_column(rack, col):
    """Row A tip seat X / Y / ZP for tips<rack> column 0..11 (linear between the col0 and col11 points)."""
    return _line(DECK[f"tips{rack}.col0.seat"], DECK[f"tips{rack}.col11.seat"], col)


def find(prefix="", status=None):
    """Keys starting with prefix (and with that status, if given), e.g. find("shaker"), find(status="derived")."""
    return [k for k, v in DECK.items() if k.startswith(prefix) and (status is None or v["status"] == status)]
