"""
Are there tips still on the head? Asks the XIAO camera service (~/xiao-obj, Docker, http://localhost:8000).

ADDED 2026-10-27: the server's "Tips ejected successfully" never checks the tips (outer-channel eject failures,
2026-10-15/16 and again 2026-10-27). verify_eject() moves the head to POSE, where the service's tip region (8 channel
strips, calibrated with tips on / tips off) sees the hanging tips, and raises EjectNotVerified unless every channel
is confidently empty. The service only uses frames captured after the call. Every check's annotated frame and result
JSON are saved (default scale_cal/data/<date>_tipcheck/).

Calibrated 2026-10-27 at POSE, 1280x1024 (keep the camera resolution and mount fixed; the region is fixed in the image).
CHANGED 2026-10-28 (camera moved, region redrawn): every check and reference is taken at the sensor's highest
resolution (SNAPSHOT_FRAMESIZE, QXGA 2048x1536 on the OV3660), whatever the stream is set to: the stream runs lower
for thermals, so high_res() switches the camera up for the check and back to the stream's framesize after. The tip
references are recorded at that resolution. The region is in image fractions: the 4:3 frame sizes (SVGA, XGA, UXGA,
QXGA) show the same field of view (SVGA vs QXGA checked 2026-10-28: 0.1 px shift), so it can be drawn on a 4:3 stream;
not on HD / SXGA, which crop the sensor differently.
A single whole-region score misses two stuck outer tips (replay of the 14:53 frame: "empty 88 %"); the 8 channel strips
flag them, so a check counts as "tips" when any channel has one.

    python camera_tipcheck.py                one check where the head is now (exit 1 if tips are present)
    python camera_tipcheck.py --verify       move to POSE first, check, ZP up (exit 1 unless verified empty)
    python camera_tipcheck.py --ref tips     record the "tips on" reference (head at POSE, tips on)
    python camera_tipcheck.py --ref empty    record the "tips off" reference
    python camera_tipcheck.py --status       service / camera status and the current tip settings
"""

import argparse
import contextlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

SERVICE = os.environ.get("XIAOCAM_SERVICE", "http://localhost:8000")
# POSE = {"X": 105.959, "Y": 131.19, "ZP": 0.0}   # ORIGINAL: machine coordinates: above tip rack 0 col 0, tips in front of the wall
# CHANGED 2026-11-18 (user: "tip check location should near tips0 col0 ... make it so that the camera location is -10mm
# from tips0col0 in that direction"): tips0 columns step in X, so POSE = log.db TB tips0.col0.seat (id 297,
# X 106.849 Y 10.097) with X - 10 mm, ZP 0
POSE = {"X": 96.849, "Y": 10.097, "ZP": 0.0}
MIN_CONFIDENCE = 0.9          # below this a verdict is "unsure" rather than tips / empty
SNAPSHOT_FRAMESIZE = 17       # esp32-camera framesize_t QXGA: the OV3660's largest (OV2640 would be 13, UXGA)
SNAPSHOT_SIZE = (2048, 1536)
SETTLE_FRAMES = 3             # frames to skip after the switch (exposure settles; ~1.5 s at 2 fps)
SWITCH_TIMEOUT_S = 20
from oslhs.config import RUNS_DIR as SAVE_ROOT  # (oslhs)


class TipCheckError(RuntimeError):
    """The service could not run the check (not running, camera not streaming, no tip region set, ...)."""


class EjectNotVerified(RuntimeError):
    """The camera saw tips after an eject, or could not tell."""


def _request(path, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(SERVICE + path, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:      # 400: no tip region; 503: camera not streaming
        raise TipCheckError(f"{path}: HTTP {e.code} {e.read().decode(errors='replace')[:200]}") from None
    except (urllib.error.URLError, OSError) as e:
        raise TipCheckError(f"{path}: camera service not reachable at {SERVICE} ({e})") from None


def _call(path, body=None, timeout=30):
    return json.loads(_request(path, body, timeout))


STREAM_FRAMESIZE = 9          # SVGA 800x600: the camera's framesize whenever no image is being taken (2026-10-28, user)
RESEND_S = 5                  # re-send the switch if the camera is not at the size after this long
# ADDED 2026-10-28 14:10: held while the camera is switched up (high_res, and the campaign's full-res time-lapse), so a
# time-lapse capture never sets the stream back to SVGA in the middle of a tip check (or the other way round).
CAMERA_LOCK = threading.RLock()


@contextlib.contextmanager
def high_res():
    with CAMERA_LOCK:
        with _high_res():
            yield


@contextlib.contextmanager
def _high_res():
    """Camera at SNAPSHOT_FRAMESIZE inside the block (waits for SETTLE_FRAMES frames at that size), then always back
    to STREAM_FRAMESIZE. CHANGED 2026-10-28: judged by the frames' size (the board's reported framesize said QXGA
    while the stream had stalled, 13:11), the switch re-sent every RESEND_S, and never left at QXGA (QXGA held for the
    time-lapse froze the stream after ~10 min)."""
    # prev = _call("/api/camera").get("values", {}).get("framesize")  # ORIGINAL: restored to the previous framesize
    _call("/api/camera", {"framesize": SNAPSHOT_FRAMESIZE})
    try:
        t0, t_sent, first = time.time(), time.time(), None
        while True:
            st = _call("/api/status")
            if (st.get("width"), st.get("height")) == SNAPSHOT_SIZE and st.get("fps", 1) > 0:
                first = st["frame_id"] if first is None else first
                if st["frame_id"] - first >= SETTLE_FRAMES:
                    break
            elif time.time() - t_sent > RESEND_S:
                _call("/api/camera", {"framesize": SNAPSHOT_FRAMESIZE})
                t_sent = time.time()
            if time.time() - t0 > SWITCH_TIMEOUT_S:
                raise TipCheckError(f"camera not at {SNAPSHOT_SIZE[0]}x{SNAPSHOT_SIZE[1]} after {SWITCH_TIMEOUT_S} s "
                                    f"(status {st.get('width')}x{st.get('height')}, fps {st.get('fps')}, "
                                    f"error {st.get('error')})")
            time.sleep(0.2)
        yield
    finally:
        try:
            _call("/api/camera", {"framesize": STREAM_FRAMESIZE})
        except TipCheckError as e:
            print(f"camera framesize not set back to {STREAM_FRAMESIZE}: {e}", flush=True)


def default_save_dir():
    return os.path.join(SAVE_ROOT, time.strftime("%Y-%m-%d") + "_tipcheck")


def check(frames=None, save_dir=None, label=""):
    """One tip check. Returns the service's result plus 'verdict' ('tips', 'empty' or 'unsure'), 'stuck' (channels
    1-8 that show a tip) and 'saved' (path of the annotated frame). 'tips' when the region or any channel shows a tip
    with confidence >= MIN_CONFIDENCE; 'unsure' when uncalibrated or not confident either way."""
    with high_res():
        r = _call("/api/tips/check", {"frames": frames} if frames else {})
        _classify(r)
        r["label"] = label
        r["saved"] = _save(r, save_dir or default_save_dir(), label)    # raw frame at full resolution too
    return r


# ADDED 2026-11-09 (user: "fix the channel rule"): channels whose strip does not tell tips from empty and so must not
# decide the verdict on their own. Calibration 2026-11-09_145133 (refs at r0c0, head confirmed empty by the user):
# channel 7 scored 1.00 ("tip", confidence 0.98) on the EMPTY head at 5 of 7 spots (r0c5, r0c11, r1c0, r1c5, r1c11;
# 0.05 only at the reference spot), and those 5 checks read "tips" from ch7 alone while the region said empty (score
# 0.05-0.22, confidence 0.90-0.97). With ch7 ignored, those 14 calibrated checks: 13 right, r1c11-tips "unsure" (never a false "empty").
# Its reading is still returned (r["ignored_stuck"]). Channels 1, 2 and 8 never showed the tips either (all 8 were on),
# so they cannot cause a false "tips" but also cannot catch a stuck tip: the region score is the only check there.
IGNORE_CHANNELS = {7}


def _classify(r):
    # stuck = [c["channel"] for c in r.get("channels", []) if c["present"]]  # ORIGINAL (before 2026-11-09)
    # sure_stuck = [c["channel"] for c in r.get("channels", []) if c["present"] and c["confidence"] >= MIN_CONFIDENCE]  # ORIGINAL
    chans = [c for c in r.get("channels", []) if c["channel"] not in IGNORE_CHANNELS]          # CHANGED 2026-11-09
    stuck = [c["channel"] for c in chans if c["present"]]
    sure_stuck = [c["channel"] for c in chans if c["present"] and c["confidence"] >= MIN_CONFIDENCE]
    r["ignored_stuck"] = [c["channel"] for c in r.get("channels", [])                          # ADDED 2026-11-09
                          if c["channel"] in IGNORE_CHANNELS and c["present"]]
    if not r.get("calibrated"):
        r["verdict"] = "unsure"
    elif (r["present"] and r["confidence"] >= MIN_CONFIDENCE) or sure_stuck:
        r["verdict"] = "tips"
    # elif not r["present"] and r["confidence"] >= MIN_CONFIDENCE and not stuck and sure_empty:  # ORIGINAL
    # CHANGED 2026-10-28 ('masked' detector): the region decides "empty"; a channel that is confidently stuck still
    # makes it "tips" (above), but channels that are merely not sure no longer block "empty" (the strip behind the
    # ejector bracket sat at ~0.6 on every empty head: 11/20 labelled frames right with the old rule, 18/20 with this)
    elif not r["present"] and r["confidence"] >= MIN_CONFIDENCE:
        r["verdict"] = "empty"
    else:
        r["verdict"] = "unsure"
    r["stuck"] = stuck


def _save(result, save_dir, label):
    """Annotated frame + result JSON as <HHMMSS>_<label>_<verdict>.jpg/.json; never raises (saving must not stop a run)."""
    try:
        os.makedirs(save_dir, exist_ok=True)
        name = "_".join(p for p in (time.strftime("%H%M%S"), label.replace(" ", "-").replace("/", "-"),
                                    result["verdict"]) if p)
        path = os.path.join(save_dir, name + ".jpg")
        with open(path, "wb") as f:
            f.write(_request("/api/tips/last.jpg"))
        raw_path = os.path.join(save_dir, name + "_raw.jpg")
        with open(raw_path, "wb") as f:   # the overlays hide the tips themselves
            f.write(_request("/snapshot.jpg?raw=1"))
        _reannotate(result, raw_path, path)
        with open(os.path.join(save_dir, name + ".json"), "w") as f:
            json.dump({k: v for k, v in result.items() if k != "saved"}, f, indent=1)
        return path
    except Exception as e:
        print(f"tip check image not saved: {type(e).__name__}: {e}", flush=True)
        return None


def _reannotate(result, raw_path, path):
    """ADDED 2026-10-29: redraw the service's annotated frame with the local detector's annotate() (~/xiao-obj
    xiaocam.tips: the DFT mask in magenta, the Sobel edges kept inside it in orange, the band line, candidates,
    channels, verdict), so POSE checks show the same overlays as in-place checks with the current mask opacity. The
    service image (in Docker) stays as it was. Keeps the service's frame if anything fails."""
    try:
        import cv2
        tips = _tips_module()
        cfg = _call("/api/settings")["tips"]
        img = cv2.imread(raw_path)
        m = tips.measure(img, cfg["roi"], int(cfg["channels"]))
        r = dict(result)
        r.setdefault("candidates", [])
        cv2.imwrite(path, tips.annotate(img, m, r))
    except Exception as e:
        print(f"   (annotated frame left as the service drew it: {type(e).__name__}: {e})", flush=True)


def describe(r):
    chans = "".join("T" if c["present"] else "-" for c in r.get("channels", []))
    return (f"{r['verdict'].upper()} (present={r['present']}, confidence {r['confidence']:.2f}, score {r['score']}"
            + (f", channels {chans}" if chans else "") + (f", stuck {r['stuck']}" if r.get("stuck") else "")
            + ("" if r["calibrated"] else ", UNCALIBRATED") + ")")


def move_to_pose():
    """ZP up, X/Y to POSE, ZP to POSE (pickup_tip_rack1's gantry helpers; refuses to home unreferenced axes)."""
    pass  # (oslhs) removed: sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scale_cal"))
    from oslhs.motion.pickup_tip_rack1 import ensure_drives, move
    ensure_drives()
    move({"ZP": 0.0}, 20.0)
    move({"X": POSE["X"], "Y": POSE["Y"]}, 100.0)
    return move({"ZP": POSE["ZP"]}, 30.0)


def verify_eject(label="", save_dir=None, raise_on_fail=True):
    """After an eject: move to POSE, check, ZP up. Returns the check result; raises EjectNotVerified (or returns, if
    raise_on_fail is False) unless the verdict is 'empty'. A service error counts as not verified."""
    move_to_pose()
    try:
        r = check(save_dir=save_dir, label=label)
    except TipCheckError as e:
        r = {"verdict": f"error: {e}", "stuck": [], "saved": None}
        print(f"tip check failed: {e}", flush=True)
    else:
        print(f"tip check{' ' + label if label else ''}: {describe(r)} -> {r['saved']}", flush=True)
    if raise_on_fail and r["verdict"] != "empty":
        raise EjectNotVerified(f"eject not verified{' (' + label + ')' if label else ''}: {r['verdict']}"
                               + (f", tips on channel(s) {r['stuck']}" if r["stuck"] else "")
                               + (f"; image {r['saved']}" if r.get("saved") else ""))
    return r


# ADDED 2026-10-28: check where the head is (ZP 0 over the column it just ejected into / picked up from) instead of
# driving to POSE. The camera looks along +X: moving the head in X moves it away from / towards the camera, so the
# region is the service's (drawn at POSE) scaled about the vanishing point by the head's apparent scale at that X.
# Scale measured 2026-10-28 by SIFT-matching the head (ZP 0, Y 131.19) at each X against POSE (QXGA frames; the
# fixed point of every fit was ~(948, 612) px). Interpolated linearly in 1/scale, clamped at the ends. Measured with
# the camera mount of 2026-10-28: redo it (tests/pickup_campaign.py --scale-sweep) if the camera moves.
SCALE_CENTER_PX = (948.0, 612.0)    # at SNAPSHOT_SIZE
SCALE_BY_X = [(20, 1.2224), (45, 1.1502), (70, 1.0856), (105.959, 1.0), (140, 0.9249), (175, 0.7868),
              (210, 0.7091), (230, 0.6674), (250, 0.6361), (270, 0.6087)]
IN_PLACE_FRAMES = 3


def scale_at(x):
    xs = [p[0] for p in SCALE_BY_X]
    inv = [1 / p[1] for p in SCALE_BY_X]
    x = min(max(x, xs[0]), xs[-1])
    for (x0, i0), (x1, i1) in zip(zip(xs, inv), zip(xs[1:], inv[1:])):
        if x <= x1:
            return 1 / (i0 + (i1 - i0) * (x - x0) / (x1 - x0))
    return 1 / inv[-1]


def roi_at(x, roi):
    """The service's region (fractions, drawn at POSE) for the head at machine X = x."""
    s = scale_at(x)
    cx, cy = SCALE_CENTER_PX[0] / SNAPSHOT_SIZE[0], SCALE_CENTER_PX[1] / SNAPSHOT_SIZE[1]
    return [cx + s * (roi[0] - cx), cy + s * (roi[1] - cy), cx + s * (roi[2] - cx), cy + s * (roi[3] - cy)]


def _tips_module():
    from oslhs.config import XIAO_OBJ_DIR; sys.path.insert(0, XIAO_OBJ_DIR)  # (oslhs)
    from xiaocam import tips
    return tips


def raw_frames(n):
    """n new raw frames (BGR) from the service, each captured after the previous one (call inside high_res())."""
    import cv2
    import numpy as np
    out, last = [], _call("/api/status")["frame_id"]
    t0 = time.time()
    while len(out) < n:
        fid = _call("/api/status")["frame_id"]
        if fid > last:
            img = cv2.imdecode(np.frombuffer(_request("/snapshot.jpg?raw=1"), np.uint8), cv2.IMREAD_COLOR)
            if img is not None and (img.shape[1], img.shape[0]) == SNAPSHOT_SIZE:
                out.append(img)
            last = fid
        # elif time.time() - t0 > SWITCH_TIMEOUT_S:  # ORIGINAL: only timed out when no new frame came, so frames
        #     raise TipCheckError(...)              # arriving at the wrong size looped forever (run 79 hung 2 h, 11-06)
        if time.time() - t0 > SWITCH_TIMEOUT_S:   # CHANGED 2026-11-09 (user): overall deadline for the n frames
            raise TipCheckError(f"{len(out)}/{n} camera frames at {SNAPSHOT_SIZE[0]}x{SNAPSHOT_SIZE[1]} "
                                f"after {SWITCH_TIMEOUT_S} s (frame id {fid})")
        time.sleep(0.1)
    return out


def pattern_arrays(img, roi_px, channels=8, size=64, profile_len=128):
    """DFT / Sobel arrays of the tip region, for characterising the head's pattern with and without tips:
    dft      log10 power spectrum of the region (windowed as tips.fft_ratio), fftshifted, resized to size x size
    dft_ch   the same per channel strip (channels x size x size)
    sobel_col  share of strong near-vertical gradients per pixel column across the region, resampled to profile_len
               (a tip shows as a peak per channel)
    sobel_row  the same per row (how far down the tips hang)"""
    import cv2
    import numpy as np
    tips = _tips_module()
    x1, y1, x2, y2 = roi_px
    gray = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype(np.float32)

    def spectrum(g):
        g = (g - g.mean()) * np.outer(np.hanning(g.shape[0]), np.hanning(g.shape[1]))
        p = np.fft.fftshift(np.log10(np.abs(np.fft.fft2(g)) ** 2 + 1e-6))
        return cv2.resize(p, (size, size), interpolation=cv2.INTER_AREA).astype(np.float16)

    gb = cv2.GaussianBlur(gray, (3, 3), 0)
    gx, gy = cv2.Sobel(gb, cv2.CV_32F, 1, 0), cv2.Sobel(gb, cv2.CV_32F, 0, 1)
    mag = np.hypot(gx, gy)
    strong = mag >= max(np.percentile(mag, 90), 1e-3)
    vertical = (strong & (np.degrees(np.arctan2(np.abs(gy), np.abs(gx))) <= tips.MAX_ANGLE)).astype(np.float32)
    rw = gray.shape[1]
    resample = lambda v: np.interp(np.linspace(0, len(v) - 1, profile_len), np.arange(len(v)), v).astype(np.float32)
    return {"dft": spectrum(gray),
            "dft_ch": np.stack([spectrum(gray[:, rw * i // channels:rw * (i + 1) // channels])
                                for i in range(channels)]),
            "sobel_col": resample(vertical.mean(axis=0)), "sobel_row": resample(vertical.mean(axis=1))}


def check_in_place(x, label="", save_dir=None, scale=True):
    """Tip check with the head where it is (ZP 0 at machine X = x), the region scaled for that X (roi_at) and the
    service's references (recorded at POSE). Measured here with the service's detector (xiaocam.tips) on
    IN_PLACE_FRAMES raw frames, so the service's settings are not touched. Returns check()'s fields plus 'roi',
    'scale', 'measure' (the representative frame's measurement) and 'arrays' (pattern_arrays).
    scale=False (ADDED 2026-11-06, user): the service's region exactly as annotated, not scaled for x."""
    tips = _tips_module()
    cfg = _call("/api/settings")["tips"]
    if not cfg.get("roi"):
        raise TipCheckError("the service has no tip region")
    # roi = roi_at(x, cfg["roi"])  # ORIGINAL
    roi = roi_at(x, cfg["roi"]) if scale else list(cfg["roi"])   # CHANGED 2026-11-06: scale=False -> as annotated
    with high_res():
        imgs = raw_frames(IN_PLACE_FRAMES)
    ms = [tips.measure(img, roi, int(cfg["channels"])) for img in imgs]
    r = tips.check(ms, cfg.get("references"), int(cfg["channels"]))
    _classify(r)
    k = min(range(len(ms)), key=lambda i: abs(ms[i]["features"][tips.REPRESENTATIVE] - r["features"][tips.REPRESENTATIVE]["value"]))
    r.update(label=label, roi=[round(v, 5) for v in roi], scale=round(scale_at(x), 4) if scale else 1.0, head_x=x, measure=ms[k],
             arrays=pattern_arrays(imgs[k], ms[k]["roi_px"], int(cfg["channels"])))
    r["saved"] = _save_local(r, imgs[k], tips.annotate(imgs[k], ms[k], r), save_dir or default_save_dir(), label)
    return r


def _save_local(result, raw, annotated, save_dir, label):
    """As _save, for a check measured here: <HHMMSS>_<label>_<verdict>.jpg / _raw.jpg / .json."""
    import cv2
    try:
        os.makedirs(save_dir, exist_ok=True)
        name = "_".join(p for p in (time.strftime("%H%M%S"), label.replace(" ", "-").replace("/", "-"),
                                    result["verdict"]) if p)
        path = os.path.join(save_dir, name + ".jpg")
        cv2.imwrite(path, annotated)
        cv2.imwrite(os.path.join(save_dir, name + "_raw.jpg"), raw)
        with open(os.path.join(save_dir, name + ".json"), "w") as f:
            json.dump({k: v for k, v in result.items() if k not in ("saved", "measure", "arrays")}, f, indent=1,
                      default=str)
        return path
    except Exception as e:
        print(f"tip check image not saved: {type(e).__name__}: {e}", flush=True)
        return None


def measure_saved(raw_path, roi=None):
    """(measurement, pattern_arrays) of a saved raw frame with the service's region (or roi): for POSE checks, whose
    measurement happened in the service."""
    import cv2
    tips = _tips_module()
    cfg = _call("/api/settings")["tips"]
    img = cv2.imread(raw_path)
    m = tips.measure(img, roi or cfg["roi"], int(cfg["channels"]))
    return m, pattern_arrays(img, m["roi_px"], int(cfg["channels"]))


def record_reference(state):
    """state 'tips' (tips on the head) or 'empty' (after ejecting), head at POSE."""
    with high_res():
        return _call("/api/tips/reference", {"state": state})


def record_reference_local(state, frames=5):
    """ADDED 2026-11-10 (user: "ensure that the detector is also not cropping part of the image, use the entire user
    defined tip region"): record the 'tips' / 'empty' reference with the head where it is, measured HERE with
    ~/xiao-obj/xiaocam/tips.py (SKIP_TOP 0 since 2026-11-09: the whole region) on `frames` QXGA raw frames in the
    service's region exactly as drawn (no scaling), then stored in the service's settings. record_reference() lets the
    service measure, with the tips.py copied into its Docker image at build time (possibly still the 35 % top crop),
    so its references would not match check_in_place's full-region measurements."""
    if state not in ("tips", "empty"):
        raise ValueError("state must be 'tips' or 'empty'")
    tips = _tips_module()
    cfg = _call("/api/settings")["tips"]
    if not cfg.get("roi"):
        raise TipCheckError("the service has no tip region")
    roi, channels = list(cfg["roi"]), int(cfg["channels"])
    with high_res():
        imgs = raw_frames(frames)
    ms = [tips.measure(img, roi, channels) for img in imgs]
    ref = {**tips.make_reference(ms, channels), "recorded_at": time.time(),
           "measured": f"locally (camera_tipcheck.record_reference_local), full region {roi}, SKIP_TOP {tips.SKIP_TOP}, "
                       f"{frames} frames"}
    _call("/api/settings", {"tips": {"references": {state: ref}}})
    got = _call("/api/settings")["tips"]["references"].get(state) or {}
    if got.get("recorded_at") != ref["recorded_at"]:
        raise TipCheckError(f"{state} reference not stored by the service")
    return {"state": state, "reference": ref, "roi": roi, "skip_top": tips.SKIP_TOP,
            "warning": tips.reference_warning(_call("/api/settings")["tips"]["references"])}


def status():
    return {"status": _call("/api/status"), "tips": _call("/api/settings").get("tips")}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", choices=["tips", "empty"], help="record a reference instead of checking")
    ap.add_argument("--verify", action="store_true", help="move to POSE first, check, ZP up (exit 1 unless empty)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--hold-high-res", action="store_true",
                    help=f"switch the camera to framesize {SNAPSHOT_FRAMESIZE} and leave it (to draw the tip region)")
    ap.add_argument("--framesize", type=int, help="set the camera's framesize (e.g. back to the stream's)")
    ap.add_argument("--frames", type=int, default=None)
    ap.add_argument("--label", default="manual")
    a = ap.parse_args()
    try:
        if a.status:
            print(json.dumps(status(), indent=2))
        elif a.hold_high_res or a.framesize is not None:
            print(_call("/api/camera", {"framesize": SNAPSHOT_FRAMESIZE if a.hold_high_res else a.framesize}))
        elif a.ref:
            print(json.dumps(record_reference(a.ref), indent=2))
        elif a.verify:
            verify_eject(a.label)
        else:
            r = check(a.frames, label=a.label)
            print(describe(r), "->", r["saved"])
            sys.exit(1 if r["verdict"] == "tips" else 0)
    except EjectNotVerified as e:
        print(e)
        sys.exit(1)
    except TipCheckError as e:
        print(f"tip check failed: {e}")
        sys.exit(2)
