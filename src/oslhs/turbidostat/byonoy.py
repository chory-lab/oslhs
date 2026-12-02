# VENDORED 2026-11-19 from chory-lab/byonoy @ eff780a (byonoy.py). Update by copying the repo file again.
"""
Standalone interface for Byonoy plate readers (Absorbance 96 and Luminescence 96).
Communicates via HID USB protocol.
"""

import abc
import asyncio
import enum
import struct
import time
import traceback
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import hid


# The vendor driver (libbyonoy.dll, Abs96TriggerMeasurement ctor) installs a
# 110 s data timeout on the measurement report 0x0500 via setDataTimeout, and
# treats the measurement as complete when the final page arrives (page index ==
# page count - 1), NOT on a short wall-clock deadline.
#
# We use 120 s rather than the vendor's 110 s: a disturbance-induced firmware
# re-setup has been observed to deliver data at ~111.5 s (the firmware appears to
# have its own internal give-up near ~110-111 s, emitting clamped/saturated 5.0
# values as a failure sentinel). The vendor's 110 s sits right on that boundary
# and can miss such a frame by ~1 s; 120 s receives it so we can see/flag it
# instead of timing out first. (Clamped all-5.0 frames should still be treated as
# invalid data, not a successful read.)
MEASUREMENT_DATA_TIMEOUT_S = 120


class ByonoyInitRequiredError(Exception):
    """Raised when the device needs a full reference re-initialization."""


class ByonoyPowerCycleRequiredError(Exception):
    """Raised when the device is in a latched I2C/GPIO-expander fault (the firmware
    'resetGPIOExpander: FAILED' / 'attempting recovery' loop). Reopening the USB
    handle does NOT clear this — only a physical USB power-cycle (VBUS drain) does,
    because the external expander chip holds its latched state until it loses power.
    This is distinct from a clean reboot, which is recovered over USB by reopening."""


class ByonoyDeviceType(enum.Enum):
    ABSORBANCE_96 = enum.auto()
    LUMINESCENCE_96 = enum.auto()


@dataclass
class MeasurementResult:
    """Result from a plate measurement."""
    time: float
    data: List[List[float]]  # 8x12 matrix
    wavelength: Optional[int] = None
    temperature: Optional[float] = None


def reshape_2d(flat_list: List[float], shape: Tuple[int, int]) -> List[List[float]]:
    """Reshape a flat list into a 2D matrix."""
    rows, cols = shape
    return [flat_list[i * cols:(i + 1) * cols] for i in range(rows)]


def log(msg: str) -> None:
    """Print timestamped debug message."""
    ts = time.strftime("%H:%M:%S", time.localtime())
    print(f"[{ts}] {msg}")


def log_hid(direction: str, data: bytes) -> None:
    """Print timestamped raw HID packet as hex."""
    ts = time.strftime("%H:%M:%S", time.localtime())
    hex_str = " ".join(f"{b:02X}" for b in data)
    print(f"[{ts}] [HID {direction}] {hex_str}")


def decode_status_message(chunk: bytes) -> str:
    """Decode ASCII status message from 0x0030 report."""
    try:
        return chunk[10:].rstrip(b'\x00').decode('ascii', errors='replace')
    except:
        return f"(raw: {chunk[10:40].hex()})"


class HIDDevice:
    """HID wrapper for Byonoy communication."""
    
    def __init__(self, vid: int, pid: int):
        self.vid = vid
        self.pid = pid
        self.device: Optional[hid.device] = None
        self.device_info: Dict = {}
    
    async def setup(self) -> None:
        """Open the HID device."""
        log(f"HID: Opening device VID=0x{self.vid:04X} PID=0x{self.pid:04X}")
        
        all_devices = hid.enumerate()
        matching = [d for d in all_devices if d['vendor_id'] == self.vid and d['product_id'] == self.pid]
        
        if not matching:
            log(f"HID: ERROR - No device found")
            raise RuntimeError(f"Device not found: VID=0x{self.vid:04X} PID=0x{self.pid:04X}")
        
        log(f"HID: Found {len(matching)} matching device(s)")
        
        self.device = hid.device()
        self.device.open(self.vid, self.pid)
        self.device.set_nonblocking(True)
        
        self.device_info = {
            "vendor_id": self.vid,
            "product_id": self.pid,
            "product_string": self.device.get_product_string(),
            "manufacturer_string": self.device.get_manufacturer_string(),
            "serial_number": self.device.get_serial_number_string(),
        }
        log(f"HID: Opened {self.device_info['product_string']} (SN: {self.device_info['serial_number']})")
    
    async def stop(self) -> None:
        """Close the HID device."""
        if self.device:
            self.device.close()
            self.device = None
        log("HID: Device closed")
    
    async def write(self, data: bytes) -> int:
        """Write data to the device with 0x00 report ID prefix."""
        if not self.device:
            raise RuntimeError("Device not opened")
        # CRITICAL: Prepend 0x00 for Windows HID
        data_with_prefix = b'\x00' + data
        log_hid("TX", data_with_prefix)
        result = self.device.write(list(data_with_prefix))
        return result
    
    async def read(self, size: int, timeout: float = 30) -> bytes:
        """Read data from the device with timeout."""
        if not self.device:
            raise RuntimeError("Device not opened")
        
        start = time.time()
        read_attempts = 0
        while time.time() - start < timeout:
            data = self.device.read(size)
            read_attempts += 1
            if data:
                received = bytes(data)
                log_hid("RX", received)
                return received
            if read_attempts % 500 == 0:
                elapsed = time.time() - start
                log(f"HID READ: Still waiting... {elapsed:.1f}s elapsed")
            await asyncio.sleep(0.01)
        
        return b""


class ByonoyBase(metaclass=abc.ABCMeta):
    """Base class for Byonoy plate readers using HID communication."""

    def __init__(self, pid: int, device_type: ByonoyDeviceType) -> None:
        self.io = HIDDevice(vid=0x16D0, pid=pid)
        self._device_type = device_type

    async def setup(self) -> None:
        """Initialize connection to the plate reader."""
        await self.io.setup()

    async def stop(self) -> None:
        """Close connection to the plate reader."""
        await self.io.stop()

    def _assemble_command(
        self, report_id: int, payload_fmt: str, payload: list, routing_info: bytes
    ) -> bytes:
        """Assemble a HID command packet (64 bytes)."""
        binary_payload = struct.pack(payload_fmt, *payload)
        header = struct.pack("<H", report_id)
        packet = header + binary_payload
        packet += b"\x00" * (62 - len(packet)) + routing_info
        return packet

    async def send_command(
        self,
        report_id: int,
        payload_fmt: str,
        payload: list,
        wait_for_response: bool = True,
        routing_info: bytes = b"\x00\x00",
    ) -> Optional[bytes]:
        """Send a command and optionally wait for response."""
        command = self._assemble_command(report_id, payload_fmt, payload, routing_info)
        await self.io.write(command)
        
        if not wait_for_response:
            return None

        t0 = time.time()
        while True:
            if time.time() - t0 > 120:
                raise TimeoutError("Command timed out after 2 minutes.")

            response = await self.io.read(64, timeout=30)
            if len(response) == 0:
                continue

            response_report_id = struct.unpack("<H", response[:2])[0]
            
            # Handle status messages
            if response_report_id == 0x0030:
                status = decode_status_message(response)
                log(f"Device status: '{status}'")
                continue
            
            if report_id == response_report_id:
                return response
        
        return None

    @abc.abstractmethod
    async def read_absorbance(self, wavelength: int, **kwargs) -> MeasurementResult:
        pass

    @abc.abstractmethod
    async def read_luminescence(self, integration_time: float, **kwargs) -> MeasurementResult:
        pass


class ByonoyAbsorbance96(ByonoyBase):
    """Interface for Byonoy Absorbance 96 plate reader."""
    
    def __init__(self) -> None:
        super().__init__(pid=0x1199, device_type=ByonoyDeviceType.ABSORBANCE_96)
        self.available_wavelengths: List[int] = []

    async def setup(self, verbose: bool = True) -> None:
        """
        Initialize the absorbance reader.
        Performs reference measurement and queries available wavelengths.
        """
        await super().setup()

        for setup_attempt in range(5):
            try:
                log("Running reference initialization...")
                await self._run_abs_measurement(signal_wl=600, reference_wl=0, is_reference=True)
                break
            except ByonoyInitRequiredError:
                if setup_attempt == 4:
                    raise
                log(f"USB error during reference init (attempt {setup_attempt+1}/5), reconnecting...")
                await self._reconnect()

        log("Getting available wavelengths...")
        self.available_wavelengths = await self._get_available_wavelengths()

        if verbose:
            print(
                f"\nConnected to Byonoy {self.io.device_info['product_string']}\n"
                f"Serial: {self.io.device_info['serial_number']}\n"
                f"Available wavelengths: {self.available_wavelengths} nm\n"
            )

    async def _get_available_wavelengths(self) -> List[int]:
        """Query available measurement wavelengths."""
        response = await self.send_command(
            report_id=0x0330,
            payload_fmt="<30h",
            payload=[0] * 30,
            wait_for_response=True,
            routing_info=b"\x80\x40",
        )
        if response is None:
            raise RuntimeError("Failed to get available wavelengths")
        
        wavelengths = list(struct.unpack("<30h", response[2:62]))
        return [w for w in wavelengths if w != 0]

    async def _drain_pending_messages(self) -> None:
        """Clear any pending messages from the device."""
        while True:
            chunk = await self.io.read(64, timeout=0.1)
            if len(chunk) == 0:
                break
            # Just discard the message

    async def _abort_measurement(self) -> None:
        """Abort an in-progress measurement (REP_ABORT_REPORT_OUT, 0x0060).

        Mirrors the vendor DLL's AbortReport::abort: report id 0x0060 with the
        uint16 report id being aborted (0x0320, the measurement trigger) as the
        payload, rest zeroed. This cancels a running measurement cleanly so the
        next trigger is accepted, instead of re-triggering into a device that
        replies "Measurement already running!" or tearing down the USB link.
        """
        try:
            await self.send_command(
                report_id=0x0060,
                payload_fmt="<H",
                payload=[0x0320],
                wait_for_response=False,
            )
            log("Sent measurement abort (0x0060)")
        except OSError as e:
            log(f"OSError sending abort: {e}")

    async def _reconnect(self) -> None:
        """Attempt to reconnect to the device after USB error."""
        log("Attempting USB reconnect...")
        try:
            await self.io.stop()
        except Exception as e:
            log(f"Error stopping device during reconnect: {e}\n{traceback.format_exc()}")
        await asyncio.sleep(2)

        for i in range(5):
            try:
                await self.io.setup()
                log("USB reconnect successful")
                return
            except RuntimeError:
                if i < 4:
                    log(f"Reconnect attempt {i+1}/5 failed, waiting 2s...\n{traceback.format_exc()}")
                    await asyncio.sleep(2)
                else:
                    raise

    # Firmware status substrings that mean the device is in the latched I2C /
    # GPIO-expander fault loop. Reopening the USB handle will NOT clear this —
    # only a physical power-cycle (VBUS drain) resets the external expander chip.
    _I2C_LATCH_MARKERS = ("resetgpioexpander", "attempting recovery", "i2c error")

    async def _classify_device_state(self, window_s: float = 2.5) -> str:
        """Briefly probe the device (after a reopen) and classify its state.

        Returns one of:
          'i2c_latch' — resetGPIOExpander / recovery loop, or reads still erroring:
                        needs a USB power-cycle, not reachable over USB.
          'rebooted'  — clean boot ('cleared on boot error'); lost its reference.
          'ok'        — responsive, nothing alarming observed.

        Mirrors the vendor's post-reconnect assessment: a reopen that lands on a
        healthy (just-rebooted) device is recoverable in software; a latched I2C
        fault is the narrow 'unrecoverable over USB' case.
        """
        booted = False
        # Elicit chatter with a harmless request (needs no head/plate).
        try:
            await self.send_command(
                report_id=0x0010, payload_fmt="<BB29H",
                payload=[0, 0, *([0] * 29)], wait_for_response=False,
            )
        except OSError:
            return "i2c_latch"
        t0 = time.time()
        while time.time() - t0 < window_s:
            try:
                chunk = await self.io.read(64, timeout=0.3)
            except OSError:
                return "i2c_latch"
            if len(chunk) == 0:
                continue
            if int.from_bytes(chunk[:2], "little") == 0x0030:
                s = decode_status_message(chunk).lower()
                if any(m in s for m in self._I2C_LATCH_MARKERS):
                    return "i2c_latch"
                if "cleared on boot" in s:
                    booted = True
        return "rebooted" if booted else "ok"

    async def _recover_link(self, is_reference: bool, reason: str) -> None:
        """Reopen the device after a USB drop/reboot and, for a real measurement,
        re-establish the on-device reference — then the caller retries the read.

        This mirrors the vendor DLL's reopenDevice / reconnectWithThread path:
        a brownout at the measurement current-spike reboots the MCU, which
        re-enumerates fine and merely lost its reference. Rather than giving up,
        we reopen, confirm the device is healthy, re-reference, and let the retry
        loop re-trigger the measurement — no power-cycle, no caller involvement.

        Raises:
          ByonoyPowerCycleRequiredError — the device is in the latched I2C/GPIO
            fault; reopening cannot help and a VBUS power-cycle is required.

        NOTE: the reference must be captured with the plate OUT. If a plate is
        present the firmware loops on plate-check; _run_abs_measurement_once_inner
        surfaces that distinctly rather than hanging to the data timeout.
        """
        await self._reconnect()
        state = await self._classify_device_state()
        if state == "i2c_latch":
            raise ByonoyPowerCycleRequiredError(
                f"Device is in a latched I2C/GPIO fault after {reason} "
                "(resetGPIOExpander loop); a USB power-cycle (VBUS drain) is "
                "required — reopening the handle does not recover it."
            )
        log(f"USB link reopened after {reason} (device state: {state}).")
        if not is_reference:
            # A reboot wipes the reference; without it the firmware answers
            # 'Please initialise before measuring!'. Re-establish it here so the
            # retried read succeeds, exactly as the vendor re-references on reconnect.
            log("Re-establishing reference after reboot...")
            await self._run_abs_measurement_once_inner(
                signal_wl=600, reference_wl=0, is_reference=True
            )

    async def _run_abs_measurement(
        self, signal_wl: int, reference_wl: int, is_reference: bool, max_retries: int = 10
    ) -> List[float]:
        """Execute an absorbance measurement with retry logic for flaky connections."""
        for attempt in range(max_retries):
            await asyncio.sleep(15)

            try:
                return await self._run_abs_measurement_once_inner(signal_wl, reference_wl, is_reference)

            except OSError as e:
                # Vendor behavior (DeviceHandlerPrivate::reopenDevice /
                # reconnectWithThread): recover a USB drop/reboot by REOPENING the
                # handle and RESUMING — not by giving up. A brownout at the
                # measurement current-spike reboots the MCU; it re-enumerates fine
                # and only lost its reference. _recover_link reopens + re-references
                # and we retry below. The one unrecoverable-over-USB case, a latched
                # I2C/GPIO fault, makes _recover_link raise
                # ByonoyPowerCycleRequiredError (the vendor's UNRECOVERABLE_ERROR),
                # which propagates to the caller.
                log(f"USB error (attempt {attempt + 1}/{max_retries}): {e}")
                if attempt >= max_retries - 1:
                    raise RuntimeError(f"USB connection failed after {max_retries} attempts: {e}")
                await self._recover_link(is_reference, reason="USB error")
                continue

            except RuntimeError as e:
                err = str(e).lower()
                # Device rebooted and lost its reference ('Please initialise before
                # measuring!'): reopen + re-reference + retry, same path as a USB drop.
                if "needs reinit" in err:
                    log(f"Device lost its reference (attempt {attempt + 1}/{max_retries}): {e}")
                    if attempt >= max_retries - 1:
                        raise ByonoyInitRequiredError("Device needs re-initialization")
                    await self._recover_link(is_reference, reason="reboot (reference lost)")
                    continue
                needs_init = "head removed" in err or "no measurement head" in err
                if needs_init or "timeout" in err:
                    log(f"Measurement failed (attempt {attempt + 1}/{max_retries}): {e}")
                    if attempt < max_retries - 1:
                        if "timeout" in err:
                            # Vendor behavior: abort the in-flight measurement
                            # (AbortReport, 0x0060) rather than re-triggering it,
                            # which the device rejects as "Measurement already
                            # running!", or tearing down USB.
                            await self._abort_measurement()
                        log("Retrying in 2s...")
                        await asyncio.sleep(2)
                        try:
                            await self._drain_pending_messages()
                        except OSError as drain_err:
                            log(f"OSError draining messages: {drain_err}\n{traceback.format_exc()}")
                            await self._reconnect()
                        continue
                    raise ByonoyInitRequiredError(f"Device needs re-initialization after {max_retries} failed attempts: {e}")
                raise

        raise ByonoyInitRequiredError(f"Device needs re-initialization after {max_retries} failed attempts")

    async def _run_abs_measurement_once_inner(
        self, signal_wl: int, reference_wl: int, is_reference: bool
    ) -> List[float]:
        # Clear any stale messages first
        await self._drain_pending_messages()
        
        # SUPPORTED_REPORTS_IN
        await self.send_command(
            report_id=0x0010,
            payload_fmt="<BB29H",
            payload=[0, 0, *([0] * 29)],
            wait_for_response=False,
        )

        # DEVICE_DATA_READ_IN
        await self.send_command(
            report_id=0x0200,
            payload_fmt="<HB52s",
            payload=[7, 0, b"\x00" * 52],
            wait_for_response=False,
        )

        # ABS_TRIGGER_MEASUREMENT_OUT
        await self.send_command(
            report_id=0x0320,
            payload_fmt="<hhBB",
            payload=[signal_wl, reference_wl, int(is_reference), 0],
            wait_for_response=False,
            routing_info=b"\x00\x40",
        )

        # Collect measurement pages. The vendor DLL waits up to 110 s for the
        # measurement data (setDataTimeout on 0x0500) and detects completion from
        # the page framing (page index == page count - 1), not a wall-clock
        # deadline. An absorbance read is normally ~1 s ("Measurement time:
        # 1000ms"), but can stretch much longer after the head is disturbed, so a
        # short timeout + re-trigger spuriously fails an otherwise-good read.
        rows: List[float] = []
        t0 = time.time()
        plate_check_hits = 0

        while True:
            if time.time() - t0 > MEASUREMENT_DATA_TIMEOUT_S:
                raise RuntimeError("Measurement data timeout - no data received")

            chunk = await self.io.read(64, timeout=5)
            if len(chunk) == 0:
                continue

            report_id = int.from_bytes(chunk[:2], "little")

            if report_id == 0x0500:
                unpacked = struct.unpack("<BBhhI12fBB", chunk[2:-2])
                seq, seq_len = unpacked[0], unpacked[1]
                row = unpacked[5:17]

                rows.extend(row)

                if seq == seq_len - 1:
                    break
            elif report_id == 0x0030:
                status = decode_status_message(chunk)
                log(f"Device status: '{status}'")
                low = status.lower()
                if "head removed" in low:
                    raise RuntimeError("head removed")
                if "no measurement head" in low:
                    raise RuntimeError("no measurement head")
                if "initialise before measuring" in low or "initialize before measuring" in low:
                    # Device rebooted and lost its reference. Surface distinctly so
                    # the retry loop reopens + re-references instead of re-triggering
                    # into a device that keeps refusing.
                    raise RuntimeError("needs reinit")
                if "plate check" in low:
                    # The firmware loops 'resetting error for plate check N' when the
                    # reference was captured with a plate present (no blank to compare
                    # against). Surface it fast rather than hanging to the data timeout.
                    plate_check_hits += 1
                    if plate_check_hits > 25:
                        raise RuntimeError(
                            "plate-check loop - reference was likely captured with a "
                            "plate present; re-initialize with the plate removed"
                        )
                # "Measurement already running!" means a measurement is still in
                # progress (e.g. a prior trigger) — keep waiting for its data
                # rather than failing or re-triggering.

        return rows

    async def read_absorbance(
        self,
        wavelength: int,
        num_replicates: int = 1,
        settle_time: float = 0,
    ) -> MeasurementResult:
        """
        Measure absorbance at specified wavelength.
        
        Args:
            wavelength: Signal wavelength in nanometers.
            num_replicates: Number of technical replicates to average.
            settle_time: Seconds to wait before first measurement (for head settling).
        
        Returns:
            MeasurementResult with 8x12 absorbance matrix.
        """
        if wavelength not in self.available_wavelengths:
            raise ValueError(
                f"Wavelength {wavelength} nm not available. "
                f"Options: {self.available_wavelengths}"
            )

        if settle_time > 0:
            log(f"Waiting {settle_time}s for head to settle...")
            await asyncio.sleep(settle_time)
            await self._drain_pending_messages()

        replicates = []
        for i in range(num_replicates):
            if num_replicates > 1:
                log(f"Replicate {i+1}/{num_replicates}")
            rows = await self._run_abs_measurement(
                signal_wl=wavelength, reference_wl=0, is_reference=False
            )
            replicates.append(rows)

        if num_replicates == 1:
            averaged = replicates[0]
        else:
            averaged = [
                sum(rep[i] for rep in replicates) / num_replicates 
                for i in range(96)
            ]

        return MeasurementResult(
            time=time.time(),
            data=reshape_2d(averaged, (8, 12)),
            wavelength=wavelength,
        )

    async def read_luminescence(self, integration_time: float, **kwargs) -> MeasurementResult:
        raise NotImplementedError("Absorbance reader does not support luminescence.")


async def main():
    reader = ByonoyAbsorbance96()
    try:
        await reader.setup()
        
        input("\nPress Enter to run measurement...")
        
        result = await reader.read_absorbance(wavelength=600)
        
        print(f"\nMeasurement at {result.wavelength} nm:")
        print("    " + "  ".join(f"{c:>2}" for c in range(1, 13)))
        for row_idx, row in enumerate(result.data):
            row_letter = chr(ord('A') + row_idx)
            print(f"{row_letter}  " + " ".join(f"{v:5.3f}" for v in row))
            
    finally:
        await reader.stop()


if __name__ == "__main__":
    asyncio.run(main())