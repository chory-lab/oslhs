"""
Deck layout map: a 3D (three.js) page of one deck layout built from its waypoints in SQLite (ADDED 2026-11-06).

Unlike build_deck_viewer.py (which draws the PLR setup_deck() model), every box here is placed from the layout's
waypoints (protocols/deck_db.py, table deck_waypoints), so the map shows where things really are in the current frame:

  - tip racks from the tip seat waypoints (row A, col0 / col11), SBS footprint;
  - deep-well plates from the pipetting waypoints (row A, col0 / col11), lid on top;
  - shaker plates + lids from the shaker grip waypoints, the shaker body under them;
  - the Byonoy reader, its lid and the lid park from the reader waypoints;
  - the shaker -> reader carry path, the reader approach line and the sub-enclosure guard zones;
  - every waypoint as a sphere (cyan pipettor, orange gripper; hollow = derived, never jogged), and the
    interpolated columns (tip seats, pipetting row A).

Coordinates: world mm at the tool tip (X right, Y back, Z up), as build_deck_viewer.py:
    pipettor  x = X + 0.25        y = 399.6 - Y          z = 223 - ZP   (z = nozzle; tips hang below)
    gripper   x = X + GX          y = GY - Y             z = 145 - ZG
GX / GY are measured from the deck: the deep-well cover grip points sit at the centre of each plate's well grid.
The backend's GripperTool offset (141 / 373.85) is shown alongside for comparison.
Heights of labware are the PLR model's (media plate 44.1 + lid 8.9, culture plate 14.2, reader 33 + lid 41).

    python build_layout_map.py                 # layout TB -> out/deck_map_TB.html
    python build_layout_map.py --layout TB --open
"""

import argparse
import json
import os
import statistics
import sys
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "protocols"))
from deck_db import DeckLayout  # noqa: E402

GUARD = os.path.expanduser("~/.festo/move_guard.json")
BACKEND_GX, BACKEND_GY = 141.0, 373.85
SBS = (127.76, 85.48)          # plate footprint
A1 = (14.38, 11.24)            # A1 well centre from the plate's left / back edge
PITCH = 9.0
DEEP_H, LID_H = 44.1, 8.9      # PLR model: media deep-well plate and its lid
CULT_H = 14.2                  # PLR model: culture plate (the shaker plates)
READER = (155.0, 95.5, 33.0)   # ByonoyResource; lid 155 x 95.5 x 41
READER_LID_H = 41.0
TIPRACK_H = 60.0               # approximate (rack + tips below the nozzle seat)
SHAKER_BODY = (150.0, 110.0, 45.0)   # approximate BioShake footprint / height


def r(v):
    return round(v, 2)


def build(layout):
    d = DeckLayout(layout)
    pts = d.points

    def pip(p):
        return (p["X"] + 0.25, 399.6 - p["Y"], 223.0 - (p["ZP"] or 0.0))

    # gripper offset measured from the deep-well plates: cover grip = centre of the well grid
    dxs, dys = [], []
    for k in range(4):
        if f"deep{k}.cover.grip" in d and f"deep{k}.col0.pipette" in d:
            a, b, c = pts[f"deep{k}.col0.pipette"], pts[f"deep{k}.col11.pipette"], pts[f"deep{k}.cover.grip"]
            cx = (a["X"] + b["X"]) / 2 + 0.25
            cy = 399.6 - a["Y"] - 3.5 * PITCH
            dxs.append(cx - c["X"])
            dys.append(cy + c["Y"])
    GX = statistics.mean(dxs) if dxs else BACKEND_GX
    GY = statistics.mean(dys) if dys else BACKEND_GY

    def grp(p):
        return (p["X"] + GX, GY - p["Y"], 145.0 - (p["ZG"] or 0.0))

    def world(name):
        p = pts[name]
        return pip(p) if p["ZP"] is not None else grp(p)

    boxes, wps, paths, checks = [], [], [], []

    def box(name, kind, x0, y0, z0, sx, sy, sz, note="", derived=False):
        boxes.append(dict(name=name, kind=kind, x=r(x0), y=r(y0), z=r(z0), sx=r(sx), sy=r(sy), sz=r(sz),
                          note=note, derived=derived))

    # tip racks: row A is the back row (larger y); col0 -> col11 along +x
    for rack in range(4):
        k0 = f"tips{rack}.col0.seat"
        if k0 not in d:
            continue
        x, y, z = pip(pts[k0])
        box(f"tips{rack}", "tiprack", x - A1[0], y + A1[1] - SBS[1], z - TIPRACK_H, SBS[0], SBS[1], TIPRACK_H,
            "from TB tip seats (row A); height approximate")
        for col in range(1, 11):                        # col0 / col11 are stored waypoints (drawn below)
            X, Y, ZP = d.tip_column(rack, col)
            wx, wy, wz = pip({"X": X, "Y": Y, "ZP": ZP})
            wps.append(dict(label=f"tips{rack} col{col} seat", tool="ZP", x=r(wx), y=r(wy), z=r(wz),
                            m=dict(X=X, Y=Y, ZP=ZP, ZG=None), status="interp", small=True))

    # deep-well plates from the pipetting row A
    for p in range(8):
        k0 = f"deep{p}.col0.pipette"
        if k0 not in d:
            continue
        derived = pts[k0]["status"] == "derived"
        x, y, _ = pip(pts[k0])
        gz = grp(pts[f"deep{p}.cover.grip"])[2]          # lid gripped ~3 mm below its top (model: lid 109-118, grip 112)
        z0 = gz - 39.5
        box(f"deep{p}", "deep", x - A1[0], y + A1[1] - SBS[1], z0, SBS[0], SBS[1], DEEP_H,
            "placed from the pipetting row A" + (" (derived, never jogged)" if derived else ""), derived)
        box(f"deep{p} cover", "lid", x - A1[0], y + A1[1] - SBS[1], z0 + 36.5, SBS[0], SBS[1], LID_H,
            "lid on the plate", derived)
        for col in range(1, 11):
            X, Y, ZP = d.column(p, col)
            wx, wy, wz = pip({"X": X, "Y": Y, "ZP": ZP})
            wps.append(dict(label=f"deep{p} col{col} pipette (row A)", tool="ZP", x=r(wx), y=r(wy), z=r(wz),
                            m=dict(X=X, Y=Y, ZP=ZP, ZG=None), status="interp", small=True))
        a, b = pts[f"deep{p}.col0.pipette"]["ZP"], pts[f"deep{p}.col11.pipette"]["ZP"]
        if abs(a - b) > 2:
            checks.append(f"<b>deep{p} depth ramps {abs(a - b):.1f} mm</b> across the plate (col0 ZP {a}, col11 ZP "
                          f"{b}); the col11 jog is probably off.")

    # shaker plates, lids and bodies
    for s in range(4):
        kp, kc = f"shaker{s}.plate.grip", f"shaker{s}.cover.grip"
        if kp not in d and kc not in d:
            continue
        if kp in d:
            x, y, z = grp(pts[kp])
            der = pts[kp]["status"] == "derived"
            box(f"shaker{s} plate", "culture", x - SBS[0] / 2, y - SBS[1] / 2, z - CULT_H / 2, SBS[0], SBS[1], CULT_H,
                "centred on the plate grip" + (" (derived X/Y, ZG assumed)" if der else ""), der)
            box(f"shaker{s}", "shaker", x - SHAKER_BODY[0] / 2, y - SHAKER_BODY[1] / 2, z - CULT_H / 2 - SHAKER_BODY[2],
                SHAKER_BODY[0], SHAKER_BODY[1], SHAKER_BODY[2], "BioShake body; size approximate", der)
        if kc in d:
            x, y, z = grp(pts[kc])
            box(f"shaker{s} lid", "lid", x - SBS[0] / 2, y - SBS[1] / 2, z - LID_H / 2, SBS[0], SBS[1], LID_H,
                "centred on the cover grip (jogged 2026-11-06)")

    # reader, its lid and the park
    if "reader.plate.pick" in d:
        x, y, _ = grp(pts["reader.plate.pick"])
        box("Byonoy reader", "reader", x - READER[0] / 2, y - READER[1] / 2, 8.0, READER[0], READER[1], READER[2],
            "centred on the plate pick point; height from the PLR model")
    if "reader.lid.grip" in d:
        x, y, _ = grp(pts["reader.lid.grip"])
        box("Byonoy lid (on reader)", "readerlid", x - READER[0] / 2, y - READER[1] / 2, 41.0, READER[0], READER[1],
            READER_LID_H, "lid in place")
    if "reader.lid.park" in d:
        x, y, z = grp(pts["reader.lid.park"])
        box("Byonoy lid park", "park", x - READER[0] / 2, y - READER[1] / 2, 0.0, READER[0], READER[1], READER_LID_H,
            "where the lid is parked during a read")

    # every stored waypoint (jogged / shifted / derived)
    for name, p in pts.items():
        tool = "ZP" if p["ZP"] is not None else "ZG"
        x, y, z = world(name)
        wps.append(dict(label=name, tool=tool, x=r(x), y=r(y), z=r(z),
                        m=dict(X=p["X"], Y=p["Y"], ZP=p["ZP"], ZG=p["ZG"]), status=p["status"], small=False,
                        source=p["source"], id=p["id"]))

    # shaker -> reader carry path (gripper, at its ZG)
    chain = ["shaker1.plate.grip", "shaker1.plate.path2", "shaker1.plate.path1", "shaker1.plate.path0", "carry.back",
             "carry.forward", "reader.plate.carry_in", "reader.plate.release"]
    path = [world(n) for n in chain if n in d]
    if len(path) > 1:
        paths.append(dict(name="shaker1 -> reader plate carry", pts=[[r(v) for v in p] for p in path]))

    # zones (gripper reach of the move guard) and the reader approach line
    zones = dict(border=None, interior=None, approach_y=None, ceiling_z=None)
    try:
        for z in json.load(open(GUARD))["zones"]:
            if z["name"] == "sub-enclosure border":
                zones["border"] = [r(z["x_min"] + GX), r(z["x_max"] + GX)]
            elif z["name"] == "sub-enclosure interior":
                zones["interior"] = r(z["x_min"] + GX)
    except Exception as e:
        print(f"guard zones not drawn ({GUARD}: {e})")
    if "reader.approach" in d and "reader.lid.lift" in d:
        zones["approach_y"] = r(GY - pts["reader.approach"]["Y"])
        zones["ceiling_z"] = r(145.0 - pts["reader.lid.lift"]["ZG"])

    checks.insert(0, f"<b>Gripper offset measured from the deck:</b> X + {GX:.2f}, Y {GY:.2f} − Y (the backend's "
                     f"GripperTool uses X + {BACKEND_GX:.0f}, {BACKEND_GY} − Y: {BACKEND_GX - GX:+.1f} / "
                     f"{BACKEND_GY - GY:+.1f} mm). Every cover grip point sits that far from its plate's well grid "
                     f"centre, the same on all four plates, so the map uses the measured offset.")
    der = d.find(status="derived")
    if der:
        checks.append("<b>Never jogged (derived):</b> " + ", ".join(f"<code>{k}</code>" for k in der))
    return dict(layout=layout, source=d.describe(), gripper=dict(GX=r(GX), GY=r(GY), backend=[BACKEND_GX, BACKEND_GY]),
                boxes=boxes, waypoints=wps, paths=paths, zones=zones, checks=checks)


TRACE_COLORS = ["#e11d48", "#0284c7", "#65a30d", "#c026d3", "#ca8a04", "#0f766e", "#7c2d12", "#4338ca"]


def add_trace(data, path):
    """ADDED 2026-11-06: overlay a protocol trace (trace_turbidostat.py JSON) on the map. Each machine position is
    drawn at the tip of the tool last lowered (so a plate carried at ZG 0 stays on the gripper's track), with the
    map's transforms; every descent is matched to the TB box under it."""
    t = json.load(open(path))
    GX, GY = data["gripper"]["GX"], data["gripper"]["GY"]
    steps = list(dict.fromkeys(m["step"] for m in t["moves"]))
    tool, pts = "ZP", []
    for m in t["moves"]:
        p = m["pos"]
        if p["ZG"] > 0.5:
            tool = "ZG"
        elif p["ZP"] > 0.5:
            tool = "ZP"
        if tool == "ZG":
            x, y, z = p["X"] + GX, GY - p["Y"], 145.0 - p["ZG"]
        else:
            x, y, z = p["X"] + 0.25, 399.6 - p["Y"], 223.0 - p["ZP"]
        down = p["ZG"] > 0.5 if tool == "ZG" else p["ZP"] > 0.5
        pts.append(dict(i=m["i"], step=m["step"], phase=m["phase"], plate=m["plate"], caller=m["caller"], tool=tool,
                        down=down, x=r(x), y=r(y), z=r(z), m=p))
    segs, cur = [], None
    for q in pts:                                   # one polyline per contiguous run of a step
        if not cur or cur["step"] != q["step"]:
            cur = dict(step=q["step"], pts=[[prev["x"], prev["y"], prev["z"]]] if segs or cur else [])
            segs.append(cur)
        cur["pts"].append([q["x"], q["y"], q["z"]])
        prev = q
    # descents vs the layout's boxes (footprint only)
    tops = [b for b in data["boxes"] if b["kind"] not in ("lid", "readerlid")]
    hits, miss = {}, {}
    for q in pts:
        if not q["down"]:
            continue
        on = [b["name"] for b in tops if b["x"] <= q["x"] <= b["x"] + b["sx"] and b["y"] <= q["y"] <= b["y"] + b["sy"]]
        q["over"] = on[0] if on else None
        key = q["step"]
        if on:
            hits.setdefault(key, {}).setdefault(on[0], 0)
            hits[key][on[0]] += 1
        else:
            miss[key] = miss.get(key, 0) + 1
    lines = []
    for s in steps:
        h = ", ".join(f"{k} ×{v}" for k, v in hits.get(s, {}).items())
        lines.append(f"<code>{s}</code>: " + (h or "–") + (f"; <b>{miss[s]} on no TB labware</b>" if s in miss else ""))
    data["checks"].insert(0, f"<b>{os.path.basename(t['protocol'])} trace</b> ({len(pts)} moves, plate-cycles "
                             f"{t['diluted_cycles']}, simulated): where each descent lands on layout {data['layout']}"
                             "<br>" + "<br>".join(lines))
    data["trace"] = dict(name=os.path.basename(t["protocol"]), built=t["built"],
                         steps=[dict(step=s, color=TRACE_COLORS[i % len(TRACE_COLORS)]) for i, s in enumerate(steps)],
                         segs=segs, pts=pts)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--layout", default="TB", help="deck layout in deck_waypoints (default TB)")
    ap.add_argument("--trace", help="protocol trace JSON to overlay (trace_turbidostat.py output)")
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    a = ap.parse_args()
    data = build(a.layout)
    if a.trace:
        add_trace(data, a.trace)
    out = os.path.join(HERE, "out")
    os.makedirs(out, exist_ok=True)
    json.dump(data, open(os.path.join(out, f"deck_map_{a.layout}.json"), "w"), indent=1)
    page = open(os.path.join(HERE, "layout_template.html"), encoding="utf-8").read()
    page = (page.replace("__DATA__", json.dumps(data)).replace("__LAYOUT__", a.layout)
                .replace("__BUILT__", time.strftime("%Y-%m-%d %H:%M")))
    head = ('<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n')
    path = os.path.join(out, f"deck_map_{a.layout}.html")
    open(path, "w", encoding="utf-8").write(head + page)
    print(f"layout {a.layout}: {len(data['boxes'])} boxes, {len(data['waypoints'])} points, gripper offset "
          f"{data['gripper']} -> {path}")
    if a.open:
        webbrowser.open("file:///" + path.replace("\\", "/"))


if __name__ == "__main__":
    main()
