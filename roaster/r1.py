"""Aillio Bullet R1 USB driver.

Protocol notes (community reverse-engineered; see Artisan's aillio_r1.py for the
reference implementation this is based on):

  * USB VID 0x0483, PID 0xa27e (rev3) or 0x5741 (older units).
  * Interface 1, bulk OUT endpoint 0x03, bulk IN endpoint 0x81.
  * Status is polled by sending [0x30,0x01] then reading 64 bytes, and
    [0x30,0x03] then reading another 64 bytes.
  * Heater (P0-P9) and fan (F1-F12) are *relative*: one command = one step.
  * Drum (D1-D9) is set absolutely.
  * PRS = the roaster's main button (preheat / charge / cool / off cycle).

The roaster's own firmware keeps all its safety logic. This driver only sends
the same commands as the front-panel buttons, and deliberately does NOT
implement anything to acknowledge the operator-presence check.
"""

from __future__ import annotations

import logging
import queue
import struct
import threading
import time
from dataclasses import asdict, dataclass, field

log = logging.getLogger(__name__)

VID = 0x0483
PIDS = (0xA27E, 0x5741)
EP_WRITE = 0x03
EP_READ = 0x81
INTERFACE = 1

CMD_INFO1 = [0x30, 0x02]
CMD_INFO2 = [0x89, 0x01]
CMD_STATUS1 = [0x30, 0x01]
CMD_STATUS2 = [0x30, 0x03]
CMD_PRS = [0x30, 0x01, 0x00, 0x00]
CMD_HEATER_UP = [0x34, 0x01, 0xAA, 0xAA]
CMD_HEATER_DOWN = [0x34, 0x02, 0xAA, 0xAA]
CMD_FAN_UP = [0x31, 0x01, 0xAA, 0xAA]
CMD_FAN_DOWN = [0x31, 0x02, 0xAA, 0xAA]


def cmd_drum(level: int) -> list[int]:
    return [0x32, 0x01, max(1, min(9, int(level))), 0x00]


STATES = {
    0x00: "off",
    0x02: "preheating",
    0x04: "charge",
    0x06: "roasting",
    0x08: "cooling",
    0x09: "shutdown",
}

# Commands older than this are dropped rather than sent late.
COMMAND_MAX_AGE_S = 2.0
POLL_INTERVAL_S = 0.1


@dataclass
class Status:
    connected: bool = False
    t: float = 0.0  # host wall-clock time of this reading
    bt: float | None = None  # bean probe temp, C
    bt_ror: float | None = None  # C/min as reported by the roaster
    dt: float | None = None  # drum (IBTS) temp, C
    exitt: float | None = None  # exhaust temp, C
    minutes: int | None = None
    seconds: int | None = None
    fan: int | None = None
    heater: int | None = None
    drum: int | None = None
    state_code: int | None = None
    state: str = "disconnected"
    irt: float | None = None
    pcbt: float | None = None
    fan_rpm: int | None = None
    voltage: int | None = None
    preheat_target: int | None = None
    serial: int | None = None
    firmware: int | None = None
    roast_count: int | None = None
    error: str | None = None
    raw1: str = ""  # hex of status frame 1, for reverse-engineering
    raw2: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _f32(b: bytes, off: int) -> float:
    return round(struct.unpack_from("<f", b, off)[0], 1)


def parse_status(s1: bytes, s2: bytes, prev: Status) -> Status:
    """Parse the two 64-byte status frames. Keeps previous values when frame 1
    is the alternate (non-data) frame the roaster sends periodically."""
    st = Status(**{**prev.to_dict()})
    st.connected = True
    st.t = time.time()
    st.raw1 = s1.hex()
    st.raw2 = s2.hex()
    st.error = None
    if len(s1) >= 64 and s1[41] == 10:
        st.bt = _f32(s1, 0)
        st.bt_ror = _f32(s1, 4)
        st.dt = _f32(s1, 8)
        st.exitt = _f32(s1, 16)
        if st.exitt < -40:  # exhaust sensor reads ~-65 when the roaster is off
            st.exitt = None
        st.minutes = s1[24]
        st.seconds = s1[25]
        st.fan = s1[26]
        st.heater = s1[27]
        st.drum = s1[28]
        st.state_code = s1[29]
        st.state = STATES.get(s1[29], f"unknown(0x{s1[29]:02x})")
        st.irt = _f32(s1, 32)
        st.pcbt = _f32(s1, 36)
        st.fan_rpm = struct.unpack_from("<h", s1, 44)[0]
        st.voltage = struct.unpack_from("<h", s1, 48)[0]
    if len(s2) >= 42:
        st.preheat_target = struct.unpack_from("<H", s2, 40)[0]
    return st


class BulletR1:
    """Owns the USB device on a background thread.

    Call start(); read .status; enqueue commands with send(). If the roaster is
    unplugged the thread keeps retrying, and queued commands are discarded.
    """

    def __init__(self, raw_log_path: str | None = None):
        self._status = Status()
        self._lock = threading.Lock()
        self._cmds: queue.Queue[tuple[float, str, list[int]]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dev = None
        self._raw_log_path = raw_log_path
        self._raw_log = None
        self.listeners: list = []  # callables(Status), called from USB thread

    # ---- public API ---------------------------------------------------

    @property
    def status(self) -> Status:
        with self._lock:
            return self._status

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="bullet-r1", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._close()

    def send(self, name: str, cmd: list[int]) -> bool:
        if not self.status.connected:
            return False
        self._cmds.put((time.monotonic(), name, cmd))
        return True

    def heater_up(self) -> bool:
        return self.send("heater_up", CMD_HEATER_UP)

    def heater_down(self) -> bool:
        return self.send("heater_down", CMD_HEATER_DOWN)

    def fan_up(self) -> bool:
        return self.send("fan_up", CMD_FAN_UP)

    def fan_down(self) -> bool:
        return self.send("fan_down", CMD_FAN_DOWN)

    def set_drum(self, level: int) -> bool:
        return self.send(f"drum={level}", cmd_drum(level))

    def prs(self) -> bool:
        return self.send("prs", CMD_PRS)

    # ---- internals ----------------------------------------------------

    def _open(self) -> None:
        import usb.core
        import usb.util

        dev = None
        for pid in PIDS:
            dev = usb.core.find(idVendor=VID, idProduct=pid)
            if dev is not None:
                break
        if dev is None:
            raise OSError("Bullet R1 not found on USB")
        try:
            if dev.is_kernel_driver_active(INTERFACE):
                dev.detach_kernel_driver(INTERFACE)
        except Exception as e:  # noqa: BLE001
            log.debug("detach_kernel_driver: %s", e)
        try:
            cfg = dev.get_active_configuration()
            if cfg is None or cfg.bConfigurationValue != 1:
                dev.set_configuration(1)
        except Exception:  # noqa: BLE001
            dev.set_configuration(1)
        usb.util.claim_interface(dev, INTERFACE)
        self._dev = dev

        self._write(CMD_INFO1)
        info1 = self._read(32)
        self._write(CMD_INFO2)
        info2 = self._read(36)
        with self._lock:
            st = Status(**self._status.to_dict())
            st.serial = struct.unpack_from("<h", info1, 0)[0]
            st.firmware = struct.unpack_from("<h", info1, 24)[0]
            st.roast_count = struct.unpack_from(">I", info2, 27)[0]
            st.connected = True
            st.state = "connected"
            st.error = None
            self._status = st
        log.info("Connected: serial=%s firmware=%s roasts=%s",
                 st.serial, st.firmware, st.roast_count)

    def _close(self) -> None:
        if self._dev is not None:
            try:
                import usb.util
                usb.util.release_interface(self._dev, INTERFACE)
                usb.util.dispose_resources(self._dev)
            except Exception:  # noqa: BLE001
                pass
            self._dev = None

    def _write(self, cmd: list[int]) -> None:
        self._dev.write(EP_WRITE, cmd, timeout=1000)

    def _read(self, n: int) -> bytes:
        return bytes(self._dev.read(EP_READ, n, timeout=1000))

    def _log_raw(self, st: Status) -> None:
        if not self._raw_log_path:
            return
        if self._raw_log is None:
            self._raw_log = open(self._raw_log_path, "a", buffering=1)
        self._raw_log.write(f"{st.t:.2f} {st.raw1} {st.raw2}\n")

    def _set_disconnected(self, err: str) -> None:
        with self._lock:
            st = Status(**self._status.to_dict())
            st.connected = False
            st.state = "disconnected"
            st.error = err
            st.t = time.time()
            self._status = st
        # Never send stale commands after a reconnect.
        while not self._cmds.empty():
            try:
                self._cmds.get_nowait()
            except queue.Empty:
                break
        self._notify(st)

    def _notify(self, st: Status) -> None:
        for fn in list(self.listeners):
            try:
                fn(st)
            except Exception:  # noqa: BLE001
                log.exception("status listener failed")

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._dev is None:
                try:
                    self._open()
                except Exception as e:  # noqa: BLE001
                    self._close()
                    self._set_disconnected(str(e))
                    self._stop.wait(2.0)
                    continue
            try:
                self._write(CMD_STATUS1)
                s1 = self._read(64)
                self._write(CMD_STATUS2)
                s2 = self._read(64)
                with self._lock:
                    st = parse_status(s1, s2, self._status)
                    self._status = st
                self._log_raw(st)
                self._notify(st)

                # At most one command per poll cycle, like the front panel.
                try:
                    queued_at, name, cmd = self._cmds.get_nowait()
                    age = time.monotonic() - queued_at
                    if age <= COMMAND_MAX_AGE_S:
                        log.info("send %s", name)
                        self._write(cmd)
                    else:
                        log.warning("dropping stale command %s (%.1fs old)", name, age)
                except queue.Empty:
                    pass
            except Exception as e:  # noqa: BLE001
                log.warning("USB error: %s", e)
                self._close()
                self._set_disconnected(str(e))
                self._stop.wait(1.0)
                continue
            self._stop.wait(POLL_INTERVAL_S)


class SimulatedR1(BulletR1):
    """Fake roaster for developing the UI without hardware."""

    def _open(self) -> None:
        self._dev = object()
        self._sim = {"bt": 25.0, "dt": 25.0, "heater": 0, "fan": 2, "drum": 6,
                     "state": 0x00, "t0": time.time()}
        with self._lock:
            self._status = Status(connected=True, state="off", serial=0,
                                  firmware=0, roast_count=0)

    def _close(self) -> None:
        self._dev = None

    def _write(self, cmd: list[int]) -> None:
        s = self._sim
        if cmd == CMD_HEATER_UP:
            s["heater"] = min(9, s["heater"] + 1)
        elif cmd == CMD_HEATER_DOWN:
            s["heater"] = max(0, s["heater"] - 1)
        elif cmd == CMD_FAN_UP:
            s["fan"] = min(12, s["fan"] + 1)
        elif cmd == CMD_FAN_DOWN:
            s["fan"] = max(1, s["fan"] - 1)
        elif cmd[:2] == [0x32, 0x01]:
            s["drum"] = cmd[2]
        elif cmd == CMD_PRS:
            nxt = {0x00: 0x02, 0x02: 0x04, 0x04: 0x06, 0x06: 0x08, 0x08: 0x00}
            s["state"] = nxt.get(s["state"], 0x00)
            s["t0"] = time.time()
            if s["state"] == 0x06:
                s["bt"] = 90.0  # beans just charged
        self._last_cmd = cmd

    def _read(self, n: int) -> bytes:
        s = self._sim
        if getattr(self, "_last_cmd", None) == CMD_STATUS1:
            target = {0x02: 230, 0x04: 230, 0x06: 140 + s["heater"] * 13,
                      0x08: 30}.get(s["state"], 25)
            s["dt"] += (target - s["dt"]) * 0.004
            s["bt"] += (s["dt"] - 15 - s["bt"]) * 0.003 if s["state"] == 0x06 else (s["dt"] - s["bt"]) * 0.01
            el = int(time.time() - s["t0"])
            b = bytearray(64)
            struct.pack_into("<f", b, 0, s["bt"])
            struct.pack_into("<f", b, 4, (s["dt"] - 15 - s["bt"]) * 0.003 * 600)
            struct.pack_into("<f", b, 8, s["dt"])
            struct.pack_into("<f", b, 16, s["dt"] - 40)
            b[24], b[25] = el // 60 % 256, el % 60
            b[26], b[27], b[28], b[29] = s["fan"], s["heater"], s["drum"], s["state"]
            b[41] = 10
            struct.pack_into("<h", b, 44, 1000 + s["fan"] * 150)
            struct.pack_into("<h", b, 48, 230)
            return bytes(b)
        b = bytearray(64)
        struct.pack_into("<H", b, 40, 230)
        return bytes(b)[:n]

    def _run(self) -> None:
        orig_write = self._write

        def write(cmd: list[int]) -> None:
            self._last_cmd = cmd
            if cmd not in (CMD_STATUS1, CMD_STATUS2):
                orig_write(cmd)
        self._write = write  # type: ignore[method-assign]
        super()._run()
