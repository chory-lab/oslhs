"""Persistent deck state for the ad-hoc sandbox rig scripts (ADDED 2026-11-18, user: "yeah we should have that
somewhere I mean thats what PLR basically does but I think we dont really track that constitutively so well").

The sandbox scripts talk to the flat server directly (not through PLR), so nothing tracked which tips are on the head,
which rack columns are used, or what liquid is in the tips. This keeps that in sandbox/deck_state.json:

    head.tips       None, or {"rack": R, "col": C, "since": ts, "seat_zp": Z, "status": "on" | "uncertain"}
    head.liquid_ul  per-channel volume currently in the tips (approximate: what was commanded)
    racks.tipsR     {"C": "on_head" | "used"}; a column not listed is "fresh"
    history         last 300 events

Scripts call the require_* guards before moving and the on_* updates after a step succeeded. A guard failure exits
before any motion. --force-state on a script's command line skips the guards (the update still happens).
    py -3.11 deck_state.py                 show the state
    py -3.11 deck_state.py set-head R C    record tips from tips<R> col <C> on the head (manual correction)
    py -3.11 deck_state.py clear-head      record no tips on the head
    py -3.11 deck_state.py set-col R C S   set a rack column status (fresh / used / on_head / empty)
"""
import json
import os
import sys
import time

from oslhs.config import DECK_STATE as PATH  # (oslhs) was: sandbox/deck_state.json
FORCE = "--force-state" in sys.argv


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load():
    if not os.path.exists(PATH):
        return {"head": {"tips": None, "liquid_ul": 0.0, "liquid_src": None}, "racks": {"tips0": {}, "tips1": {}},
                "updated": None, "history": []}
    with open(PATH, encoding="utf-8") as f:
        return json.load(f)


def save(s, event):
    s["updated"] = _now()
    s["history"] = (s.get("history") or [])[-299:] + [{"t": s["updated"], "event": event}]
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, PATH)


def col_status(s, rack, col):
    return s["racks"].setdefault(f"tips{rack}", {}).get(str(col), "fresh")


def describe(s=None):
    s = s or load()
    h = s["head"]
    tips = "none" if not h["tips"] else (f"tips{h['tips']['rack']} col {h['tips']['col']} ({h['tips'].get('status', 'on')}"
                                         f", seat ZP {h['tips'].get('seat_zp')})")
    lines = [f"deck state ({PATH}, updated {s.get('updated')})", f"  head tips: {tips}",
             f"  liquid in tips: {h.get('liquid_ul', 0):g} uL/channel" + (f" from {h['liquid_src']}" if h.get("liquid_src") else "")]
    for r in ("tips0", "tips1"):
        cols = s["racks"].get(r, {})
        lines.append(f"  {r}: " + " ".join(f"c{c}:{cols.get(str(c), 'fresh')}" for c in range(12)))
    return "\n".join(lines)


def _refuse(msg):
    if FORCE:
        print(f"deck state WARNING (--force-state): {msg}", flush=True)
        return
    sys.exit(f"deck state: {msg} -- refusing (state: {PATH}; --force-state to override)")


# ---- guards (call before any motion) ----
def require_no_tips(s=None):
    s = s or load()
    if s["head"]["tips"]:
        _refuse(f"tips already on the head ({describe(s).splitlines()[1].strip()})")


def require_tips(s=None):
    s = s or load()
    if not s["head"]["tips"]:
        _refuse("no tips on the head")


def require_pickable(rack, col, s=None):
    s = s or load()
    require_no_tips(s)
    st = col_status(s, rack, col)
    if st in ("on_head", "empty"):
        _refuse(f"tips{rack} col {col} is '{st}'")
    if st == "used":
        print(f"deck state: note: tips{rack} col {col} holds used (returned) tips", flush=True)


def require_ejectable(rack, col, s=None):
    s = s or load()
    require_tips(s)
    t = s["head"]["tips"]
    if t and (t["rack"], t["col"]) != (rack, col):
        _refuse(f"head tips came from tips{t['rack']} col {t['col']}, not tips{rack} col {col}")
    if s["head"].get("liquid_ul", 0) > 0:
        _refuse(f"{s['head']['liquid_ul']:g} uL/channel still in the tips (dispense first)")


# ---- updates (call after a step succeeded) ----
def on_pickup(rack, col, seat_zp=None, status="on"):
    s = load()
    s["head"]["tips"] = {"rack": rack, "col": col, "since": _now(), "seat_zp": seat_zp, "status": status}
    s["head"]["liquid_ul"], s["head"]["liquid_src"] = 0.0, None
    s["racks"].setdefault(f"tips{rack}", {})[str(col)] = "on_head"
    save(s, f"pickup tips{rack} col {col} ({status}, seat ZP {seat_zp})")


def on_eject(rack, col):
    s = load()
    s["head"]["tips"] = None
    s["head"]["liquid_ul"], s["head"]["liquid_src"] = 0.0, None
    s["racks"].setdefault(f"tips{rack}", {})[str(col)] = "used"
    save(s, f"eject into tips{rack} col {col} (used)")


def on_aspirate(ul, src):
    s = load()
    s["head"]["liquid_ul"] = round(s["head"].get("liquid_ul", 0) + ul, 3)
    s["head"]["liquid_src"] = src
    save(s, f"aspirate {ul:g} uL/channel from {src}")


def on_dispense(ul, dst, emptied=False):
    s = load()
    s["head"]["liquid_ul"] = 0.0 if emptied else round(max(0.0, s["head"].get("liquid_ul", 0) - ul), 3)
    if s["head"]["liquid_ul"] == 0:
        s["head"]["liquid_src"] = None
    save(s, f"dispense {ul:g} uL/channel to {dst}" + (" + blowout (emptied)" if emptied else ""))


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    if a[:1] == ["set-head"]:
        on_pickup(int(a[1]), int(a[2]), status="on (set by hand)")
    elif a[:1] == ["clear-head"]:
        s = load(); s["head"] = {"tips": None, "liquid_ul": 0.0, "liquid_src": None}; save(s, "head cleared by hand")
    elif a[:1] == ["set-col"]:
        s = load(); s["racks"].setdefault(f"tips{a[1]}", {})[a[2]] = a[3]; save(s, f"tips{a[1]} col {a[2]} set to {a[3]} by hand")
    print(describe())
