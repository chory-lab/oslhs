# Deck viewer

A 3D page (three.js) of the OSLHS deck model's bounding boxes, with the jogged waypoints overlaid, to check that the
PLR deck model matches the real deck.

```powershell
.\deck_viewer.ps1                          # build from the newest jog session and open it
python build_deck_viewer.py --session ..\sandbox\local\jog_sessions\2026-10-30T13-27-40.jsonl --open
```

The build runs `setup_deck(simulating=True)` from `sandbox/turbidostat.py`, so nothing moves. It writes:

- `out/deck_viewer.html`: the page, with its data built in; open it directly. three.js loads from cdnjs / jsdelivr,
  so the browser needs internet access.
- `out/deck_model.json`: the same data (boxes, waypoints, guard zones).

## What is on the page

| Layer | Source |
|---|---|
| Boxes (holders, plates, lids, tip racks, washers, reader) | `FestoDeck` + `setup_deck()` resources, absolute location and size |
| Reader lid park | `byonoy_station.lid_park_location()` |
| Spheres | jog session waypoints at the tool tip (cyan pipettor, orange gripper; hollow = derived by Claude) |
| Red slab | gripper reach while the carriage is in the move guard's sub-enclosure border (`~/.festo/move_guard.json`, X + 141) |
| Dashed line | reader approach line; past it the gripper stays at or below the lid-lift height |

The side panel lists overlapping model boxes and model positions that disagree with the jog (tip racks, culture
plates on the jogged tip positions).

Axes: PLR world mm, X right, Y back, Z up. Rebuild after changing the deck model or saving new waypoints.

## Deck layout map (from the SQLite waypoints)

ADDED 2026-11-06. `build_layout_map.py` draws one deck layout from its waypoints in `calibration.sqlite`
(`deck_waypoints`, loaded with `protocols/deck_db.py`), not from the PLR model, so it shows the deck as jogged in the
current frame: tip racks from the tip seats, deep-well plates from the pipetting row A, shaker plates and lids, the
reader, lid and lid park, the shaker -> reader carry path, the guard zones and every waypoint (hover for machine
X / Y / ZP / ZG, status, source and row id).

```powershell
python build_layout_map.py --layout TB --open     # -> out/deck_map_TB.html (+ deck_map_TB.json)
```

The gripper's tool offset is measured from the deck (each deep-well cover grip point = the centre of that plate's
well grid): X + 120.45, 370.11 - Y on TB, against the backend's X + 141, 373.85 - Y. Rebuild after saving waypoints.

### Protocol trace overlay

`trace_turbidostat.py` runs `sandbox/turbidostat.py` in simulation (scratch folder, nothing moves, real history
untouched) until each culture plate has had one real dilution, and records every gantry move with its protocol step.
`build_layout_map.py --trace out/trace_turbidostat.json` draws it on the map (one layer per step) and lists, per step,
which TB labware each descent lands on.

```powershell
python trace_turbidostat.py
python build_layout_map.py --layout TB --trace out/trace_turbidostat.json --open
```
