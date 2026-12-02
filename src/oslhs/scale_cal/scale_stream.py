"""Background scale logger (ADDED 2026-11-18, user: "lets be polling the scale ... in a background thread so we can
correlate torque and zp profiles with measured aspirations"). Streams every reading of the scale (rig.ScaleLogger,
COM7) to data/scale_stream/<stamp>.csv (t = epoch s, grams) until killed, so it lines up with the flat-server motion
recorder (data/motion/<date>.sqlite, epoch t) and pipettor.log. Prints a heartbeat line every 60 s.
    py -3.11 -u scale_stream.py [--port COM7]"""
import os, sys, time
from oslhs import config  # (oslhs) paths
HERE = os.path.dirname(os.path.abspath(__file__))
pass  # (oslhs) removed: sys.path.insert(0, HERE)
from oslhs.scale_cal.rig import ScaleLogger

port = sys.argv[sys.argv.index("--port") + 1] if "--port" in sys.argv else config.SCALE_PORT
out_dir = os.path.join(config.RUNS_DIR, "scale_stream")
os.makedirs(out_dir, exist_ok=True)
path = os.path.join(out_dir, time.strftime("%Y-%m-%d_%H%M%S") + ".csv")
log = ScaleLogger(port, path)
log.start()
print(f"scale stream {port} -> {path}", flush=True)
try:
    while True:
        time.sleep(60)
        rs = log.since(time.time() - 60)
        last = rs[-1][1] if rs else None
        print(f"{time.strftime('%H:%M:%S')} {len(rs)} readings in the last 60 s, last {last} g", flush=True)
finally:
    log.stop()
