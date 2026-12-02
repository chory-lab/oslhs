"""`serve()` that also tells the device which Modbus unit id (MBAP byte 6) each request carried.

`modbus.serve` reads the unit id but does not pass it on (the drives ignore it). The VAEM and PGVA simulators
record it, because the stacks differ: flat-server configures the VAEM with unit id 0, Festo's examples use 1, and
both PGVA drivers ignore their configured unit id and always send pymodbus' default (1). A device that defines
`on_unit_id(uid)` gets it before each request is dispatched; it may raise `ModbusError` to refuse the id.
"""

from __future__ import annotations

import socket
import struct
import threading

from .modbus import ModbusDevice, ModbusError, _Handler, _recv_exact, _Server
from .trace import Trace


class _UnitIdHandler(_Handler):
    def handle(self):
        dev: ModbusDevice = self.server.device
        trace: Trace = self.server.trace
        peer = f"{self.client_address[0]}:{self.client_address[1]}"
        sock: socket.socket = self.request
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        dev.on_connect(peer)
        trace.event(dev.name, "connect", {"peer": peer})
        hook = getattr(dev, "on_unit_id", None)
        try:
            while True:
                head = _recv_exact(sock, 7)
                if head is None:
                    break
                tid, pid, length, uid = struct.unpack(">HHHB", head)
                pdu = _recv_exact(sock, length - 1)
                if pdu is None:
                    break
                reply = None
                if hook is not None:
                    try:
                        with self.server.lock:
                            hook(uid)
                    except ModbusError as e:
                        trace.frame(dev.name, peer, pdu[0], None, None, {"unit_id": uid}, None, error=str(e))
                        reply = bytes([pdu[0] | 0x80, e.code])
                if reply is None:
                    reply = self._dispatch(dev, trace, peer, pdu)
                sock.sendall(struct.pack(">HHHB", tid, pid, len(reply) + 1, uid) + reply)
        except (ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            dev.on_disconnect(peer)
            trace.event(dev.name, "disconnect", {"peer": peer})


def serve(device: ModbusDevice, ip: str, port: int, trace: Trace) -> _Server:
    """Like `rigsim.modbus.serve`, plus `device.on_unit_id(uid)` before every request."""
    srv = _Server((ip, port), _UnitIdHandler)
    srv.device = device
    srv.trace = trace
    srv.lock = threading.Lock()
    threading.Thread(target=srv.serve_forever, name=f"modbus-{device.name}", daemon=True).start()
    return srv
