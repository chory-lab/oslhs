"""Minimal Modbus TCP server: one listening socket per simulated device, one thread per client connection.

Written by hand (not pymodbus' server) so every frame can be traced exactly as it arrived and answered, and so
the simulator has no dependency on the pymodbus version the stack under test pins.

Function codes: 3 read holding, 4 read input, 6 write single, 16 write multiple, 23 read/write multiple,
43/14 read device identification. A device implements the `ModbusDevice` methods below; an exception raised by
a device becomes Modbus exception 2 (illegal data address) unless it is a `ModbusError` with its own code.
"""

from __future__ import annotations

import socket
import socketserver
import struct
import threading

from .trace import Trace


class ModbusError(Exception):
    def __init__(self, code: int = 2, message: str = ""):
        super().__init__(message or f"modbus exception {code}")
        self.code = code


class ModbusDevice:
    """Interface a simulated device implements. Addresses are 0-based register numbers."""

    name = "device"

    def read_holding(self, address: int, count: int) -> list[int]:
        raise ModbusError(1)

    def read_input(self, address: int, count: int) -> list[int]:
        raise ModbusError(1)

    def write_registers(self, address: int, values: list[int]) -> None:
        raise ModbusError(1)

    def device_identification(self) -> dict[int, bytes]:
        """Object id -> value (0 vendor, 1 product code, 2 revision, 3 vendor url, 4 product name, 5 model)."""
        return {0: b"Festo", 1: b"SIM", 2: b"0"}

    def on_connect(self, peer: str) -> None:
        pass

    def on_disconnect(self, peer: str) -> None:
        pass


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        dev: ModbusDevice = self.server.device
        trace: Trace = self.server.trace
        peer = f"{self.client_address[0]}:{self.client_address[1]}"
        sock: socket.socket = self.request
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        dev.on_connect(peer)
        trace.event(dev.name, "connect", {"peer": peer})
        try:
            while True:
                head = _recv_exact(sock, 7)
                if head is None:
                    break
                tid, pid, length, uid = struct.unpack(">HHHB", head)
                pdu = _recv_exact(sock, length - 1)
                if pdu is None:
                    break
                reply = self._dispatch(dev, trace, peer, pdu)
                sock.sendall(struct.pack(">HHHB", tid, pid, len(reply) + 1, uid) + reply)
        except (ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            dev.on_disconnect(peer)
            trace.event(dev.name, "disconnect", {"peer": peer})

    def _dispatch(self, dev, trace, peer, pdu: bytes) -> bytes:
        fc = pdu[0]
        address = count = None
        req = resp = None
        try:
            with self.server.lock:  # one request at a time per device, like a real slave
                if fc in (3, 4):
                    address, count = struct.unpack(">HH", pdu[1:5])
                    values = (dev.read_holding if fc == 3 else dev.read_input)(address, count)
                    resp = values
                    reply = bytes([fc, 2 * count]) + struct.pack(f">{count}H", *[v & 0xFFFF for v in values])
                elif fc == 6:
                    address, value = struct.unpack(">HH", pdu[1:5])
                    count, req = 1, [value]
                    dev.write_registers(address, [value])
                    reply = pdu[:5]
                elif fc == 16:
                    address, count, nbytes = struct.unpack(">HHB", pdu[1:6])
                    req = list(struct.unpack(f">{count}H", pdu[6 : 6 + nbytes]))
                    dev.write_registers(address, req)
                    reply = pdu[:5]
                elif fc == 23:
                    raddr, rcount, waddr, wcount, nbytes = struct.unpack(">HHHHB", pdu[1:10])
                    req = {"write_address": waddr, "write": list(struct.unpack(f">{wcount}H", pdu[10 : 10 + nbytes]))}
                    dev.write_registers(waddr, req["write"])  # the spec writes before it reads
                    values = dev.read_holding(raddr, rcount)
                    address, count, resp = raddr, rcount, values
                    reply = bytes([fc, 2 * rcount]) + struct.pack(f">{rcount}H", *[v & 0xFFFF for v in values])
                elif fc == 43 and pdu[1] == 14:
                    read_code, object_id = pdu[2], pdu[3]
                    objects = dev.device_identification()
                    wanted = {1: (0, 1, 2), 2: (0, 1, 2, 3, 4, 5, 6), 3: tuple(sorted(objects)), 4: (object_id,)}
                    ids = [i for i in wanted.get(read_code, (0, 1, 2)) if i in objects]
                    body = b"".join(bytes([i, len(objects[i])]) + objects[i] for i in ids)
                    reply = bytes([43, 14, read_code, 0x01 if read_code == 1 else 0x02, 0, 0, len(ids)]) + body
                    req = {"read_code": read_code}
                    resp = {i: objects[i].decode(errors="replace") for i in ids}
                else:
                    raise ModbusError(1, f"function code {fc} not supported")
            trace.frame(dev.name, peer, fc, address, count, req, resp)
            return reply
        except ModbusError as e:
            trace.frame(dev.name, peer, fc, address, count, req, None, error=str(e))
            return bytes([fc | 0x80, e.code])
        except Exception as e:  # a device bug: answer like a slave would, and record it
            trace.frame(dev.name, peer, fc, address, count, req, None, error=f"{type(e).__name__}: {e}")
            return bytes([fc | 0x80, 4])


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True


def serve(device: ModbusDevice, ip: str, port: int, trace: Trace) -> _Server:
    """Start serving `device` on ip:port in a background thread; returns the server (call .shutdown())."""
    srv = _Server((ip, port), _Handler)
    srv.device = device
    srv.trace = trace
    srv.lock = threading.Lock()
    threading.Thread(target=srv.serve_forever, name=f"modbus-{device.name}", daemon=True).start()
    return srv
