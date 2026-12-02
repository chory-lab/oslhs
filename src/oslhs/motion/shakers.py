"""Lock both BioShake clamps before any head motion (rule 2026-11-12: "shakers lock as the first step when the run
starts"). Unifies the two old copies (gradient_scale1.lock_shakers raised; resazurin_photometric_run.lock_shakers
returned an "error" key). Default here: raise, so nothing moves with an unlocked clamp."""
import time

from oslhs.config import SHAKER_PORTS


def lock_shakers(ports=SHAKER_PORTS, raise_on_fail=True):
    from oslhs.motion.bioshake import BioShake
    d = {}
    for port in ports:
        with BioShake(port, lock_on_open=False) as bs:
            bs.lock()
            s = bs.elm_state()
            for _ in range(20):
                if s == "ELMLocked":
                    break
                time.sleep(0.25)
                s = bs.elm_state()
            d[port] = s
    if any(v != "ELMLocked" for v in d.values()):
        if raise_on_fail:
            raise SystemExit(f"shaker clamps not locked: {d}")
        d["error"] = f"clamps not locked: {d}"
    return d
