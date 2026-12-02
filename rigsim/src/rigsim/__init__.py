"""rigsim: Modbus TCP stand-ins for the OSLHS rig's devices.

Each simulated device listens on its own loopback address on the port the real device uses (edcon always
connects to port 502), so the unmodified control stacks talk to it exactly as they would to the hardware; only
the IP addresses in their configuration change. Every Modbus request and reply is written to a SQLite trace,
together with the decoded physical state (axis positions, power stage, valve open intervals, pressure).

Devices: `cmmt.CmmtDrive` (CMMT-ST drives, edcon), `vaem.Vaem` (VAEM 8-valve controller, festo-vaem 0.0.10 / 0.3.x),
`pgva.Pgva` (PGVA-1 pressure / vacuum generator, festo-pgva 0.1.22 / 0.2.x). Serve a device with `modbus.serve`, or
with `unit_id.serve` to also record the Modbus unit id of each request (the VAEM and PGVA simulators use it).
Unmeasured real-device behaviour is a `...Quirks` dataclass on each device; `scripts/serve_vaem_pgva.py` serves the
VAEM and PGVA for any stack, `scripts/check_old_drivers.py` drives them with flat-server's old drivers.
"""

__version__ = "0.1.0"
