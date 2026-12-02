"""Start a whole simulated rig: every device served on its loopback address, one shared trace."""

from __future__ import annotations

from pathlib import Path

from .cmmt import DriveQuirks
from .modbus import serve
from .profiles import UNIT_ID_DEVICES, duke, sim_ip
from .unit_id import serve as serve_unit_id
from .trace import Trace


class Rig:
    def __init__(self, trace_path: str | Path | None, quirks: DriveQuirks | None = None, meta: dict | None = None,
                 start: dict | None = None, prefix: str = "127.0.10."):
        self.prefix = prefix
        self.trace = Trace(trace_path, meta)
        self.devices, self.real_ips, self.pickup = duke(self.trace, quirks=quirks, start=start)
        self._extra_devices()
        self.servers = []
        self.address_map = {}  # real ip -> simulated ip

    def _extra_devices(self):
        """VAEM / PGVA / CPX-E simulators, when their modules are present."""
        from .profiles import extra_devices
        for real_ip, dev in extra_devices(self.trace, self.devices).items():
            self.devices[dev.name] = dev
            self.real_ips[real_ip] = dev.name

    def start(self):
        for real_ip, name in self.real_ips.items():
            ip = sim_ip(real_ip, self.prefix)
            srv = serve_unit_id if name in UNIT_ID_DEVICES else serve
            self.servers.append(srv(self.devices[name], ip, 502, self.trace))
            self.address_map[real_ip] = ip
        self.trace.meta({"address_map": self.address_map})
        return self

    def stop(self):
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()
        self.trace.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
