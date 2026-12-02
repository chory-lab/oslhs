"""
QInstruments BioShake 3000 elm over RS-232 (ADDED 2026-11-02).

Serial settings and commands from the QInstruments Integration Manual v010.7
(https://www.qinstruments.com/fileadmin/Article/MANUALS/Integration-manual-en.pdf, copy in Downloads/bioshake_docs):
9600 baud, 8N1, no handshake; D-sub 9 pins 2 = TX (shaker out), 3 = RX, 5 = GND (straight-through cable to a PC port).
Commands end with <CR>, replies with <CR><LF>; "e" = refused / device error (read the list with errors()),
"u -> ..." = unknown command. The device needs ~30 s to boot after power-on.

On this PC the two shakers are on the dual-channel FTDI cable (FT8BDCV4): COM5 = serial 0000010180 (answered
2026-11-02); COM4 = serial 0000010192 (answered 2026-11-03).

    with BioShake("COM5") as bs:
        print(bs.info())
        bs.shake(rpm=300, seconds=5, ramp_s=2)      # blocks until it has stopped at home
"""

import time

import serial


class BioShakeError(RuntimeError):
    pass


class BioShake:
    QUERY_WAIT_S = 0.15        # manual: at least 100 ms before a get reply can be read

    def __init__(self, port, timeout=1.0, simulating=False, lock_on_open=True):
        """lock_on_open (ADDED 2026-11-03, user: default on init is lock): open() closes the elm plate clamps, so a
        plate is held from the moment the shaker is opened. Pass False to leave the clamps as they are."""
        self.port, self.timeout, self.simulating, self.lock_on_open = port, timeout, simulating, lock_on_open
        self.ser = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *args):
        self.close()

    def open(self):
        if not self.simulating:
            self.ser = serial.Serial(self.port, 9600, bytesize=8, parity="N", stopbits=1, timeout=self.timeout,
                                     xonxoff=False, rtscts=False, dsrdtr=False)
        if self.lock_on_open:
            self.lock()

    def elm_state(self):
        """ELMLocked, ELMUnlocked, ELMLocking, ELMUnlocking, ..."""
        return self.command("getElmStateAsString")

    def close(self):
        if self.ser:
            self.ser.close()
            self.ser = None

    # ---------------------------------------------------------------- low level
    def command(self, cmd):
        """Send one command, return its reply line (without <CR><LF>). Raises on no reply, 'e' or unknown."""
        if self.simulating:
            return "ok"
        self.ser.reset_input_buffer()
        self.ser.write((cmd + "\r").encode())
        time.sleep(self.QUERY_WAIT_S)
        reply = self.ser.read_until(b"\r\n").decode(errors="replace").strip()
        if not reply:
            raise BioShakeError(f"{self.port}: no reply to {cmd!r} (powered, booted, cable straight-through?)")
        if reply == "e":
            raise BioShakeError(f"{self.port}: {cmd!r} refused (state conflict or device error): errors {self.errors()}")
        if reply.startswith("u"):
            raise BioShakeError(f"{self.port}: unknown command {cmd!r}")
        return reply

    def _set(self, cmd):
        if self.command(cmd) != "ok":
            raise BioShakeError(f"{self.port}: {cmd!r} did not return ok")

    # ---------------------------------------------------------------- status
    def info(self):
        return {"version": self.command("version"), "serial": self.command("getSerial"), "state": self.state(),
                "elm": self.command("getElmStateAsString"), "errors": self.errors()}

    def state(self):
        """RUN, STOP (stopped and locked at home), ESTOP, RAMP+, RAMP-, ..."""
        return self.command("getShakeStateAsString")

    def speed(self):
        """Actual speed, rpm."""
        return float(self.command("getShakeActualSpeed"))

    def errors(self):
        """Error / warning codes from the device's error list ([] = none)."""
        r = self.command("getErrorList").strip("{} ")
        return [int(x) for x in r.split(";") if x.strip()]

    # ---------------------------------------------------------------- shaking
    def start(self, rpm, ramp_s=2, seconds=None):
        """Start shaking at rpm (200-3000), ramping up / down over ramp_s seconds; with seconds, the device stops by
        itself after that run time. Returns immediately."""
        lo, hi = ((200.0, 3000.0) if self.simulating
                  else (float(self.command("getShakeMinRpm")), float(self.command("getShakeMaxRpm"))))
        if not lo <= rpm <= hi:
            raise ValueError(f"rpm {rpm} outside {lo:g}-{hi:g}")
        self._set(f"setShakeAcceleration{int(ramp_s)}")        # not kept over a restart: set every time
        self._set(f"setShakeTargetSpeed{int(rpm)}")             # reset to 0 by every stop: set every time
        self._set(f"shakeOnWithRuntime{int(seconds)}" if seconds else "shakeOn")

    def stop(self, wait=True, timeout=60):
        """Ramp down and stop at the home position."""
        self._set("shakeOff")
        if wait:
            self.wait_stopped(timeout)

    def emergency_stop(self):
        """Immediate stop (not at home; the device may need shakeGoHome / a reset afterwards)."""
        self._set("shakeEmergencyOff")

    def wait_stopped(self, timeout=60, poll_s=0.5):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.simulating or self.state() == "STOP":
                return
            time.sleep(poll_s)
        raise BioShakeError(f"{self.port}: not stopped after {timeout} s (state {self.state()})")

    def shake(self, rpm, seconds, ramp_s=2):
        """Shake for `seconds` at `rpm` and block until it has stopped at home. Stops the shaker on any error or
        Ctrl-C."""
        self.start(rpm, ramp_s, seconds)
        try:
            self.wait_stopped(timeout=seconds + 2 * ramp_s + 30)
        except BaseException:
            try:
                self.stop(wait=False)
            finally:
                raise

    # ---------------------------------------------------------------- plate clamp (elm)
    def lock(self):
        """Close the elm edge clamps on the plate. Already locked (or shaking, when the clamps are locked anyway):
        nothing is sent."""
        if self.simulating:
            return
        if self.elm_state() == "ELMLocked":
            return
        self._set("setElmLockPos")

    def unlock(self):
        """Open the elm edge clamps (only while stopped): a running shaker is stopped at home first."""
        # CHANGED 2026-11-03: the device refuses shakeOff ("e") when it is already stopped, so stop only when running,
        # and wait for the stop (the unlock is refused until it is at home)
        # self.stop(wait=False)  # ORIGINAL
        if not self.simulating and self.state() != "STOP":
            self.stop(wait=True)
        self._set("setElmUnlockPos")


if __name__ == "__main__":
    import sys
    with BioShake(sys.argv[1] if len(sys.argv) > 1 else "COM5") as bs:
        print(bs.info())
