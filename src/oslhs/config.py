"""Paths, ports and devices for the rig, in one place.

Data lives outside the package. Every path below can be overridden by an environment variable of the same name; with
OSLHS_DATA set, all data paths default to files/folders inside that directory instead of the legacy locations.

Legacy defaults (2026-11-19): the data stays where oslhs-protocol-testing put it, so the old scripts and this package
read and write the same log.db / calibration.sqlite / deck_state.json while the new repo is being verified. To move
the data: stop the rig, move the files into one folder, set OSLHS_DATA to it.
"""
import os

LEGACY = os.environ.get("OSLHS_LEGACY", r"C:\Users\ChoryLab\oslhs-protocol-testing")
_DATA = os.environ.get("OSLHS_DATA")


def _p(name, legacy_rel, data_rel):
    if name in os.environ:
        return os.environ[name]
    return os.path.join(_DATA, data_rel) if _DATA else os.path.join(LEGACY, legacy_rel)


# databases
LOG_DB = _p("LOGDB_PATH", "log.db", "log.db")                                   # waypoints, drive_log, manifest, calibration
CAL_DB = _p("CAL_DB", r"sandbox\tests\scale_cal\calibration.sqlite", "calibration.sqlite")   # grid_probe_*, pickup_*, transfer_*
# state + run output
DECK_STATE = _p("DECK_STATE", r"sandbox\deck_state.json", "deck_state.json")    # tips on the head / used columns
RUNS_DIR = _p("RUNS_DIR", r"sandbox\tests\scale_cal\data", "runs")             # <stamp>_<kind>/ run folders
BLACKBOX = _p("BLACKBOX", r"sandbox\tests\scale_cal\blackbox.md", "blackbox.md")
BACKUPS_DIR = _p("BACKUPS_DIR", r"sandbox\local\backups", "backups")           # log.db snapshots before booking
JOG_SESSIONS = _p("JOG_SESSIONS", r"sandbox\local\jog_sessions", "jog_sessions")
PLOTS_DIR = _p("PLOTS_DIR", r"sandbox\tests\scale_cal\plots", "plots")
# package data (fitted models ship with the code)
MODELS_DIR = os.environ.get("MODELS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "scale_cal", "models"))
# flat server (liquid-handling-application-service) motion recorder: one sqlite per day
MOTION_DIR = os.environ.get("MOTION_DIR", os.path.expanduser(r"~\liquid-handling-application-service\flat-server\data\motion"))
# LogDbSink (flat-server festo_gantry) used by records.logdb_import_motion
GANTRY_SRC = os.environ.get("GANTRY_SRC", os.path.expanduser(r"~\liquid-handling-application-service\festo-gantry\src"))
# external drivers that are not packages yet
DIGITAL_SCALE_DIR = os.environ.get("DIGITAL_SCALE_DIR", os.path.expanduser(r"~\digital_scale"))
XIAO_OBJ_DIR = os.environ.get("XIAO_OBJ_DIR", os.path.expanduser(r"~\xiao-obj"))

# devices / services
SCALE_PORT = os.environ.get("SCALE_PORT", "COM7")
SHAKER_PORTS = tuple(os.environ.get("SHAKER_PORTS", "COM4,COM5").split(","))
FLAT_SERVER = os.environ.get("FLAT_SERVER", "localhost:50051")
JOG_SERVER_PORT = int(os.environ.get("JOG_SERVER_PORT", "8420"))
DASHBOARD_PORT = int(os.environ.get("DASHBOARD_PORT", "8090"))
CAMERA_URL = os.environ.get("CAMERA_URL", "http://localhost:8000")
NTFY_URL = os.environ.get("NTFY_URL", "http://localhost:8080")


def motion_db(date=None):
    """Path of the flat server's motion recorder file for a date (YYYY-MM-DD, default today)."""
    import time
    return os.path.join(MOTION_DIR, (date or time.strftime("%Y-%m-%d")) + ".sqlite")


def new_run_dir(kind):
    """Create and return RUNS_DIR/<YYYY-mm-dd_HHMMSS>_<kind>."""
    import time
    d = os.path.join(RUNS_DIR, time.strftime("%Y-%m-%d_%H%M%S") + "_" + kind)
    os.makedirs(d, exist_ok=True)
    return d
