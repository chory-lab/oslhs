"""
Deck viewer: a 3D (three.js) page of the PLR deck model's bounding boxes with the jogged waypoints overlaid
(ADDED 2026-11-02).

What it draws:
  - every resource setup_deck() (sandbox/turbidostat.py) puts on the FestoDeck, at its absolute location and size,
    plus the reader lid park (sandbox/byonoy_station.py);
  - every waypoint of a jog session (sandbox/local/jog_sessions/*.jsonl) at the tool tip, in world coordinates
    (pipettor or gripper, from the record's active tool); waypoints Claude derived from a jog log are drawn hollow;
  - the move guard's sub-enclosure border as the gripper's reach (~/.festo/move_guard.json, carriage X + 141) and
    the reader approach line;
  - a panel of checks: overlapping model boxes and model positions that disagree with the jog.

Nothing moves: setup_deck runs with simulating=True.

    python build_deck_viewer.py                    # newest jog session; writes out/deck_viewer.html
    python build_deck_viewer.py --open             # ... and opens it in the browser
    python build_deck_viewer.py --session PATH     # a specific jog session (.jsonl)

Output: out/deck_viewer.html (self-contained; three.js from cdnjs / jsdelivr) and out/deck_model.json (the data).
"""

import argparse
import asyncio
import glob
import json
import logging
import os
import sys
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs import config  # (oslhs)
SANDBOX = os.path.join(config.LEGACY, "sandbox")   # cwd for turbidostat's own log files
JOG_DIR = config.JOG_SESSIONS
GUARD = os.path.expanduser("~/.festo/move_guard.json")
GRIPPER_DX = 141.0            # gripper tool X offset (festo_backend.GripperTool), for the guard zones

KINDS = {"PlateHolder": "holder", "TipRackHolder": "holder", "TipRack": "tiprack", "Trough": "washer"}


def newest_session():
    files = [f for f in glob.glob(os.path.join(JOG_DIR, "*.jsonl"))
             if any('"waypoint"' in line for line in open(f, encoding="utf-8", errors="replace"))]
    if not files:
        sys.exit(f"no jog session with waypoints in {JOG_DIR}")
    return max(files, key=os.path.getmtime)


async def deck_boxes():
    os.chdir(SANDBOX)                      # turbidostat writes its log / db under local/
    from oslhs.turbidostat import turbidostat
    from oslhs.turbidostat import byonoy_station
    lh, _ = await turbidostat.setup_deck(simulating=True)
    boxes = []

    def add(res, kind, parent=None):
        a = res.get_absolute_location()
        boxes.append(dict(name=res.name, kind=kind, parent=parent, x=round(a.x, 2), y=round(a.y, 2),
                          z=round(a.z, 2), sx=round(res.get_size_x(), 2), sy=round(res.get_size_y(), 2),
                          sz=round(res.get_size_z(), 2)))

    for c in lh.deck.children:
        kind = KINDS.get(type(c).__name__, "other")
        if c.name.startswith("culture"):
            kind = "culture"
        elif c.name.startswith("media"):
            kind = "media"
        elif c.name == "byonoy":
            kind = "reader"
        add(c, kind)
        for k in c.children:
            if "lid" in k.name:
                add(k, "readerlid" if c.name == "byonoy" else "lid", c.name)
    p = byonoy_station.lid_park_location()
    boxes.append(dict(name="byonoy_lid (parked)", kind="park", parent=None, x=round(p.x, 2), y=round(p.y, 2),
                      z=round(p.z, 2), sx=byonoy_station.READER_SIZE.x, sy=byonoy_station.READER_SIZE.y, sz=41))
    zones = dict(approach_y=round(373.85 - byonoy_station.APPROACH_Y, 2), ceiling_z=145 - byonoy_station.ZG_CEILING,
                 border=None)
    try:
        for z in json.load(open(GUARD))["zones"]:
            if z["name"] == "sub-enclosure border":
                zones["border"] = [round(z["x_min"] + GRIPPER_DX, 2), round(z["x_max"] + GRIPPER_DX, 2)]
    except Exception as e:
        print(f"guard zones not drawn ({GUARD}: {e})")
    return boxes, zones


def waypoints(path):
    wps = {}
    for line in open(path, encoding="utf-8", errors="replace"):
        r = json.loads(line)
        if r.get("type") != "waypoint":
            continue
        label = (r.get("label") or "").encode("ascii", "ignore").decode()
        tool = r.get("active_tool")
        w = r["world_gripper"] if tool == "ZG" else r["world_pipettor"]
        wps[label] = dict(label=label, tool=tool, x=round(w["x"], 2), y=round(w["y"], 2), z=round(w["z"], 2),
                          m={k: round(v, 2) for k, v in r["machine"].items()}, derived=bool(r.get("note")),
                          ts=r["ts"])            # a label saved twice: the later one wins
    return list(wps.values())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="jog session .jsonl (default: the newest with waypoints)")
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    a = ap.parse_args()
    session = os.path.abspath(a.session) if a.session else newest_session()
    logging.disable(logging.CRITICAL)
    boxes, zones = asyncio.run(deck_boxes())
    data = dict(boxes=boxes, waypoints=waypoints(session), zones=zones)

    out = os.path.join(HERE, "out")
    os.makedirs(out, exist_ok=True)
    json.dump(data, open(os.path.join(out, "deck_model.json"), "w"), indent=1)
    page = open(os.path.join(HERE, "template.html"), encoding="utf-8").read()
    page = (page.replace("__DATA__", json.dumps(data))
                .replace("__SESSION__", os.path.splitext(os.path.basename(session))[0])
                .replace("__BUILT__", time.strftime("%Y-%m-%d %H:%M")))
    head = ('<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n')
    html_path = os.path.join(out, "deck_viewer.html")
    open(html_path, "w", encoding="utf-8").write(head + page)
    print(f"{len(boxes)} boxes, {len(data['waypoints'])} waypoints from {os.path.basename(session)} -> {html_path}")
    if a.open:
        webbrowser.open("file:///" + html_path.replace("\\", "/"))


if __name__ == "__main__":
    main()
