"""
Action log for blackbox.md: one timestamped line per robot action, written the moment it happens.

    from oslhs.records.bbox import act
    act("ASPIRATE", "-20 mbar, OT ms [..], planned uL [..], measured 812.3 uL")

Used by rig.py (aspirate / dispense / clear / blank), swap_tips_rack1.py (pickup / eject), holdtest.transit and
lowvol.lower_into_reservoir (moves). blackbox.py adds stage / health / incident entries to the same file.
Never raises: logging must not stop the robot.
"""

import datetime as dt
import os

from oslhs.config import BLACKBOX as BB  # (oslhs) was: next to this file
# ADDED 2026-10-29 (AGENTS.md "Every run: blackbox.md + manifest.md"): a run sets this to its own folder's
# blackbox.md; every act() line then goes there too, next to the run's verbose entries (see write()).
RUN_BB = None


def write(text):
    """Append raw markdown to the run's blackbox.md (RUN_BB); never raises."""
    if not RUN_BB:
        return
    try:
        with open(RUN_BB, "a", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") else text + "\n")
    except Exception:
        pass


# 2026-10-16: these entries are also sent to the phone through ntfy (notify.py): run / campaign start and end, incidents
NOTIFY_ACTIONS = {"STAGE": (3, None), "INCIDENT": (4, "warning")}       # action -> (ntfy priority, tags)


def act(action, text, title=None, priority=None, tags=None):
    """title / priority / tags (2026-10-16): override the ntfy notification of a STAGE / INCIDENT entry."""
    try:
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        with open(BB, "a", encoding="utf-8") as f:
            f.write(f"- `{ts}` **{action}** — {text}\n")
            f.flush()
    except Exception:
        pass
    write(f"- `{ts}` **{action}** — {text}")       # ADDED 2026-10-29: the run's own blackbox.md
    if action in NOTIFY_ACTIONS:
        try:
            from oslhs.records.notify import notify
            p, t = NOTIFY_ACTIONS[action]
            notify(text, title=title or action.title(), priority=priority or p, tags=tags or t)
        except Exception:
            pass


def fmt_list(vals, nd=1):
    return "[" + ", ".join("-" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else str(v)) for v in vals) + "]"
