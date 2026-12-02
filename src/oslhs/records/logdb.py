"""
log.db: the rig's log database (ADDED 2026-11-06), at the top of oslhs-protocol-testing.

Tables
    drive_log     one row per 10 ms tick while the gantry is moving: date, time, then every drive's (X, Y, ZP, ZG)
                  position, target, velocity, status and fault, the ZP torque and the client tag. Written live by
                  the flat server's motion recorder (festo_gantry/recorder.py, LogDbSink); no rows while the robot
                  is stationary, except one closing row when motion stops (the final position).
    calibration   pipetting calibration models for reference; holds the M2 refit (2026-10-13).
    waypoints     deck waypoints per deck layout (the deck_waypoints schema; read with protocols/deck_db.py).
    manifest      one row per robot script run: date, time, script path, why it was run (+ argv, pid, host).
    blackbox      one row per action (tip_pickup, tip_eject, aspirate, dispense, mix, grip, release, ...): date,
                  time, action, channels / volumes, result, duration, the script and its manifest_id. Written
                  automatically by the pipettor / gripper clients; scripts add their own with logdb.blackbox().
                  View v_blackbox adds the script's description and the head position at that moment.
    catalog_tables / catalog_columns   what every table and column means.

Logging a run in the manifest
    Automatic: the first gRPC channel a script opens to the robot (application_services.client.tagging) writes a
    manifest row with the script's path; the description comes from the RIG_WHY environment variable:
        $env:RIG_WHY = "cover test on deep0-3 after re-home"; python cover_gripper_test.py ...
    Explicit (before connecting; the automatic row is then skipped for this process):
        import logdb; logdb.manifest(__file__, "cover test on deep0-3 after re-home")
    By hand / for a script that does not talk to the robot:
        python logdb.py manifest <script path> "<why>"

Logging an action in the blackbox
    Automatic for every PipettorClient / GripperClient call (application_services.client.blackbox). Higher-level steps:
        import logdb; logdb.blackbox("lid_pickup", site="deep0", detail="cover lifted")
    Both use this process's manifest row (made on first use if the script has none yet).

    python logdb.py init        # create / upgrade the tables (safe to repeat)
    python logdb.py status      # row counts and the latest manifest rows
"""

import datetime as _dt
import json
import os
import socket
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
from oslhs.config import LOG_DB as DB  # (oslhs) was: os.environ.get("LOGDB_PATH", HERE/log.db)
AXES = ("X", "Y", "ZP", "ZG")
AXIS_FIELDS = (                      # per-drive columns of drive_log: (suffix, SQL type, unit, meaning)
    ("pos_mm", "REAL", "mm machine", "actual position (XIST_A)"),
    ("target_mm", "REAL", "mm machine", "commanded target (MDI_TARPOS)"),
    ("vel_raw", "INTEGER", "drive units", "actual velocity (NIST_B)"),
    ("moving", "INTEGER", "0/1", "drive moving or commanded in this tick (op active, position changed or velocity != 0)"),
    ("op_id", "INTEGER", "", "active move / home op (ops.op_id in the daily motion file), NULL if none"),
    ("status_word", "INTEGER", "", "ZSW1 status word"),
    ("pos_status_word", "INTEGER", "", "POS_ZSW1 positioning status word"),
    ("fault_code", "INTEGER", "", "drive fault code, 0 = none"),
    ("warn_code", "INTEGER", "", "drive warning code, 0 = none"),
)
DRIVE_LOG_COLUMNS = (["id", "date", "time", "t_unix"]
                     + [f"{a.lower()}_{f}" for a in AXES for f, *_ in AXIS_FIELDS]
                     + ["zp_torque_nm", "tag", "source"])

SCHEMA = """
CREATE TABLE IF NOT EXISTS drive_log (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,              -- local date YYYY-MM-DD
    time TEXT NOT NULL,              -- local time HH:MM:SS.mmm
    t_unix REAL NOT NULL,            -- unix time (s) of the tick
""" + "".join(f"    {a.lower()}_{f} {typ},\n" for a in AXES for f, typ, *_ in AXIS_FIELDS) + """\
    zp_torque_nm REAL,               -- latest ZP actual torque (Nm, parameter mailbox) at that moment
    tag TEXT,                        -- client tag (what the script was doing)
    source TEXT                      -- 'live' (recorder) or the daily motion file it was imported from
);
CREATE INDEX IF NOT EXISTS drive_log_date_time ON drive_log (date, time);
CREATE INDEX IF NOT EXISTS drive_log_t ON drive_log (t_unix);

CREATE TABLE IF NOT EXISTS calibration (
    id INTEGER PRIMARY KEY,
    date TEXT, time TEXT,            -- when the row was added
    name TEXT, model TEXT, version TEXT, equation TEXT,
    a1 REAL, a2 REAL, a3 REAL, a4 REAL, a5 REAL, a6 REAL, a7 REAL, a8 REAL,
    pc REAL, t0 REAL, b REAL,
    units TEXT, fitted_on TEXT, validated TEXT, params_json TEXT, metrics_json TEXT, source TEXT,
    current INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS waypoints (
    id INTEGER PRIMARY KEY, deck_layout TEXT NOT NULL, name TEXT NOT NULL, site TEXT, feature TEXT, action TEXT,
    x REAL, y REAL, zp REAL, zg REAL, status TEXT, source TEXT,
    valid_from TEXT NOT NULL, superseded_at TEXT, added_by TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS waypoints_current ON waypoints (deck_layout, name) WHERE superseded_at IS NULL;
CREATE INDEX IF NOT EXISTS waypoints_layout ON waypoints (deck_layout, superseded_at);

CREATE TABLE IF NOT EXISTS manifest (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL, time TEXT NOT NULL,
    script_path TEXT NOT NULL,
    description TEXT,
    argv TEXT, pid INTEGER, host TEXT, logged_by TEXT
);
CREATE INDEX IF NOT EXISTS manifest_date ON manifest (date, time);

CREATE TABLE IF NOT EXISTS blackbox (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL, time TEXT NOT NULL,      -- local, when the action started
    t_unix REAL NOT NULL,
    manifest_id INTEGER REFERENCES manifest(id), -- the script run it belongs to
    script_path TEXT,
    action TEXT NOT NULL,                        -- tip_pickup | tip_eject | aspirate | dispense | mix | raw_valve |
                                                 -- prime_aspirate | prime_dispense | grip | release | <script's own>
    device TEXT,                                 -- pipettor | gripper | script
    channels TEXT,                               -- JSON list of channels (0-7)
    volumes_ul TEXT,                             -- JSON {channel: uL}
    site TEXT,                                   -- deck location, when the caller gives it
    params TEXT,                                 -- JSON: other arguments (sensitivity, cycles, raw commands, ...)
    result TEXT,                                 -- ok | error | busy | exception
    message TEXT,                                -- status message / exception text
    duration_ms REAL,
    tag TEXT,                                    -- client tag at that moment
    detail TEXT
);
CREATE INDEX IF NOT EXISTS blackbox_manifest ON blackbox (manifest_id, t_unix);
CREATE INDEX IF NOT EXISTS blackbox_t ON blackbox (t_unix);
CREATE VIEW IF NOT EXISTS v_blackbox AS
    SELECT b.id, b.date, b.time, b.action, b.channels, b.volumes_ul, b.site, b.result, b.duration_ms,
           b.manifest_id, m.script_path, m.description AS why,
           d.x_pos_mm, d.y_pos_mm, d.zp_pos_mm, d.zg_pos_mm, b.tag, b.message
    FROM blackbox b
    LEFT JOIN manifest m ON m.id = b.manifest_id
    LEFT JOIN drive_log d ON d.id = (SELECT id FROM drive_log WHERE t_unix <= b.t_unix
                                     ORDER BY t_unix DESC LIMIT 1);

CREATE TABLE IF NOT EXISTS catalog_tables (table_name TEXT PRIMARY KEY, description TEXT);
CREATE TABLE IF NOT EXISTS catalog_columns (table_name TEXT, column_name TEXT, unit TEXT, description TEXT,
    PRIMARY KEY (table_name, column_name));
"""

CATALOG = {
    "drive_log": ("One row per 10 ms tick while the gantry moves (no rows while stationary, plus one closing row when "
                  "motion stops), all four drives side by side. Written live by the flat server's motion recorder; "
                  "older days imported from flat-server/data/motion/<date>.sqlite.", dict(
        [("id", ("", "row id, in time order")), ("date", ("local date", "YYYY-MM-DD")),
         ("time", ("local time", "HH:MM:SS.mmm")), ("t_unix", ("unix s", "time of the tick"))]
        + [(f"{a.lower()}_{f}", (u, f"{a}: {m}")) for a in AXES for f, _, u, m in AXIS_FIELDS]
        + [("zp_torque_nm", ("Nm", "latest ZP actual torque (PNU 11070) read before the tick")),
           ("tag", ("", "client tag at that moment")), ("source", ("", "'live' or the daily file it came from"))])),
    "calibration": ("Pipetting calibration models, for reference. M2 refit = hydrodynamic M2 refitted on the "
                    "2026-10-12 gradient run, validated 2026-10-13 at -20 / -50 mbar.", {
        "date": ("local date", "row added"), "time": ("local time", "row added"),
        "name": ("", "model name"), "model": ("", "model family (M2)"), "version": ("", "v1 / refit"),
        "equation": ("", "model equation"),
        **{f"a{c}": ("mbar ms/uL", f"channel {c} linear (viscous) loss coefficient") for c in range(1, 9)},
        "pc": ("mbar", "pressure offset Pc"), "t0": ("ms", "valve time offset t0"),
        "b": ("mbar ms^2/uL^2", "quadratic (orifice) loss coefficient"),
        "units": ("", "units of Q, P, t"), "fitted_on": ("", "data the model was fitted on"),
        "validated": ("", "validation runs / pressures"), "params_json": ("", "parameters as stored by the fit"),
        "metrics_json": ("", "cross-validation / validation metrics"), "source": ("", "where it came from"),
        "current": ("0/1", "1 = the model to use")}),
    "waypoints": ("Deck waypoints per deck layout, one row per version (current: superseded_at IS NULL). Load with "
                  "protocols/deck_db.py DeckLayout(<deck_layout>).", {
        "id": ("", "row key"), "deck_layout": ("", "Deck Layout (e.g. TB)"),
        "name": ("", "<site>.<feature>.<action>"), "site": ("", "deck item"), "feature": ("", "part of it"),
        "action": ("", "what the head does there"), "x": ("mm machine", "head X"), "y": ("mm machine", "head Y"),
        "zp": ("mm machine", "pipettor depth; NULL = travel"), "zg": ("mm machine", "gripper depth; NULL = travel"),
        "status": ("", "jogged / shifted / derived"), "source": ("", "where the number came from"),
        "valid_from": ("local time", "saved"), "superseded_at": ("local time", "replaced; NULL = current"),
        "added_by": ("", "who / what saved it")}),
    "manifest": ("One row per robot script run.", {
        "id": ("", "row key"), "date": ("local date", "run start"), "time": ("local time", "run start"),
        "script_path": ("", "absolute path of the script"), "description": ("", "why it was run"),
        "argv": ("", "command-line arguments (JSON)"), "pid": ("", "process id"), "host": ("", "computer"),
        "logged_by": ("", "auto (tagging.py, first robot connection) / logdb.manifest / cli")}),
    "blackbox": ("One row per action (tip pickup / eject, aspirate, dispense, mix, grip, release, script steps), "
                 "tagged with the script and its manifest row. View v_blackbox adds the reason and head position.", {
        "id": ("", "row key"), "date": ("local date", "action start"), "time": ("local time", "action start"),
        "t_unix": ("unix s", "action start (join to drive_log.t_unix)"),
        "manifest_id": ("", "manifest.id of the script run"), "script_path": ("", "script that did it"),
        "action": ("", "tip_pickup / tip_eject / aspirate / dispense / mix / raw_valve / prime_* / grip / release / ..."),
        "device": ("", "pipettor / gripper / script"), "channels": ("", "JSON list of channels 0-7"),
        "volumes_ul": ("uL", "JSON {channel: volume}"), "site": ("", "deck location if the caller gave one"),
        "params": ("", "JSON of other arguments"), "result": ("", "ok / error / busy / exception"),
        "message": ("", "status message or exception"), "duration_ms": ("ms", "call duration"),
        "tag": ("", "client tag at that moment"), "detail": ("", "free text")}),
}


def now_parts(t=None):
    d = _dt.datetime.fromtimestamp(t) if t is not None else _dt.datetime.now()
    return d.strftime("%Y-%m-%d"), d.strftime("%H:%M:%S.%f")[:-3]


def connect(db=DB):
    c = sqlite3.connect(db, timeout=30)
    c.execute("PRAGMA journal_mode=WAL")      # the flat server writes drive_log while scripts read / write
    c.execute("PRAGMA busy_timeout=30000")
    return c


def init(db=DB):
    c = connect(db)
    with c:
        c.executescript(SCHEMA)
        c.executemany("INSERT OR REPLACE INTO catalog_tables VALUES (?, ?)", [(t, d) for t, (d, _) in CATALOG.items()])
        c.executemany("INSERT OR REPLACE INTO catalog_columns VALUES (?, ?, ?, ?)",
                      [(t, k, u, m) for t, (_, cols) in CATALOG.items() for k, (u, m) in cols.items()])
    return c


def manifest(script_path, description, argv=None, logged_by="logdb.manifest", db=DB):
    """Log a robot script run; returns the manifest id. Marks this process so the automatic row is skipped."""
    date, time_ = now_parts()
    c = init(db)
    with c:
        cur = c.execute("INSERT INTO manifest (date, time, script_path, description, argv, pid, host, logged_by) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (date, time_, os.path.abspath(script_path) if os.path.exists(script_path) else script_path,
                         description,
                         json.dumps(sys.argv[1:] if argv is None else list(argv)), os.getpid(),
                         socket.gethostname(), logged_by))
    c.close()
    os.environ["LOGDB_MANIFEST_PID"] = str(os.getpid())
    os.environ["LOGDB_MANIFEST_ID"] = str(cur.lastrowid)
    return cur.lastrowid


def current_manifest_id(logged_by="auto (first blackbox action)", db=DB):
    """This process's manifest id; writes the manifest row (reason from RIG_WHY) if there is none yet."""
    if os.environ.get("LOGDB_MANIFEST_PID") == str(os.getpid()) and os.environ.get("LOGDB_MANIFEST_ID"):
        return int(os.environ["LOGDB_MANIFEST_ID"])
    script = sys.argv[0] if sys.argv and sys.argv[0] not in ("", "-c") else "<python -c>"
    return manifest(script, os.environ.get("RIG_WHY") or "(no RIG_WHY given)", logged_by=logged_by, db=db)


_bb = {"conn": None, "db": None}


def blackbox(action, device="script", channels=None, volumes_ul=None, site=None, params=None, result="ok",
             message=None, duration_ms=None, tag=None, detail=None, t=None, db=DB):
    """Log one action of this script run to the blackbox (linked to its manifest row); returns the row id."""
    import time as _time
    t = _time.time() if t is None else t
    mid = current_manifest_id(db=db)
    if _bb["conn"] is None or _bb["db"] != db:
        _bb["conn"], _bb["db"] = init(db), db
    if volumes_ul is not None and channels is None:
        channels = sorted(int(k) for k in volumes_ul)
    date, time_ = now_parts(t)
    c = _bb["conn"]
    with c:
        cur = c.execute(
            "INSERT INTO blackbox (date, time, t_unix, manifest_id, script_path, action, device, channels, volumes_ul,"
            " site, params, result, message, duration_ms, tag, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (date, time_, round(t, 4), mid,
             c.execute("SELECT script_path FROM manifest WHERE id=?", (mid,)).fetchone()[0], action, device,
             None if channels is None else json.dumps(list(channels)),
             None if volumes_ul is None else json.dumps({str(k): v for k, v in volumes_ul.items()}),
             site, None if params is None else json.dumps(params, default=str), result, message,
             None if duration_ms is None else round(duration_ms, 1), tag, detail))
    return cur.lastrowid


def add_calibration(row, db=DB):
    """Insert a calibration model row (dict of calibration columns); current=1 clears it on the others."""
    date, time_ = now_parts()
    row = dict(row, date=date, time=time_)
    c = init(db)
    with c:
        if row.get("current"):
            c.execute("UPDATE calibration SET current = 0")
        keys = list(row)
        c.execute(f"INSERT INTO calibration ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                  [row[k] for k in keys])
    c.close()


def status(db=DB):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    for t in ("drive_log", "calibration", "waypoints", "manifest", "blackbox"):
        n = c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        extra = ""
        if t == "drive_log" and n:
            extra = " ({} .. {})".format(*c.execute("SELECT min(date || ' ' || time), max(date || ' ' || time) "
                                                    "FROM drive_log").fetchone())
        print(f"{t:12s} {n:10d} rows{extra}")
    for r in c.execute("SELECT date, time, script_path, description FROM manifest ORDER BY id DESC LIMIT 5"):
        print("  ", *r)


def main():
    a = sys.argv[1:]
    if not a or a[0] == "init":
        init().close()
        print(f"initialised {DB}")
    elif a[0] == "manifest" and len(a) >= 3:
        print("manifest id", manifest(a[1], " ".join(a[2:]), argv=[], logged_by="cli"))
    elif a[0] == "status":
        status()
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
