"""USB Serial transport to the Big ESP32 ESP-NOW Bridge."""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable

import serial
from serial.tools import list_ports

EventCallback = Callable[[dict[str, Any]], None]

# Common USB-UART bridge chips on ESP32 DevKits (CP210x, CH340/CH341, FTDI, Espressif native)
_ESP32_USB_HINTS = (
    "cp210",
    "silicon labs",
    "ch340",
    "ch341",
    "ch910",
    "ftdi",
    "usb-serial",
    "uart",
    "espressif",
    "jtag",
)
_BRIDGE_VIDS = {0x10C4, 0x1A86, 0x0403}  # CP210x, CH340, FTDI (Big ESP32 DevKit bridge)
_ESP32_VIDS = {0x10C4, 0x1A86, 0x0403, 0x303A}


def detect_esp32_ports() -> list[dict[str, Any]]:
    """Return all serial ports, sorted with Big ESP32 USB-UART bridges first."""
    results: list[dict[str, Any]] = []
    for p in list_ports.comports():
        desc = f"{p.description or ''} {p.manufacturer or ''}".lower()
        is_bridge = (p.vid in _BRIDGE_VIDS) or any(h in desc for h in ("cp210", "silicon labs", "ch340", "ftdi"))
        likely = is_bridge or (p.vid in _ESP32_VIDS) or any(h in desc for h in _ESP32_USB_HINTS)
        results.append(
            {
                "device": p.device,
                "description": p.description or "",
                "manufacturer": p.manufacturer or "",
                "vid": p.vid,
                "pid": p.pid,
                "likely_esp32": likely,
                "is_bridge": is_bridge,
            }
        )
    results.sort(key=lambda item: (not item["is_bridge"], not item["likely_esp32"], item["device"]))
    return results


class SerialBridge:
    """Line-oriented JSON serial link to the Big ESP32 bridge."""

    def __init__(self, baudrate: int = 115200, serial_factory: Callable[..., Any] | None = None) -> None:
        self._baudrate = baudrate
        self._serial_factory = serial_factory or serial.Serial
        self._ser: Any | None = None
        self._port: str = ""
        self._running = False
        self._reader_thread: threading.Thread | None = None
        self._write_lock = threading.Lock()
        self._callbacks: list[EventCallback] = []

    @property
    def port(self) -> str:
        return self._port

    @property
    def is_open(self) -> bool:
        return self._ser is not None and bool(getattr(self._ser, "is_open", False))

    def add_listener(self, cb: EventCallback) -> None:
        if cb not in self._callbacks:
            self._callbacks.append(cb)

    def remove_listener(self, cb: EventCallback) -> None:
        if cb in self._callbacks:
            self._callbacks.remove(cb)

    def open(self, port: str | None = None) -> str:
        """Open connection to the given COM port (or auto-select likely ESP32 port)."""
        self.close()

        target = port
        if not target:
            ports = detect_esp32_ports()
            if not ports:
                raise RuntimeError("Hicbir seri port (COM) bulunamadi. Buyuk ESP32 USB ile takili mi?")
            target = ports[0]["device"]

        self._ser = self._serial_factory(target, self._baudrate, timeout=0.15)
        self._port = target
        self._running = True
        self._reader_thread = threading.Thread(
            target=self._read_loop, name="bond-serial-reader", daemon=True
        )
        self._reader_thread.start()
        return target

    def close(self) -> None:
        self._running = False
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=0.5)
        self._reader_thread = None

        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
        self._ser = None
        self._port = ""

    def send_command(self, cmd: str) -> None:
        """Send a single newline-terminated ASCII command to the bridge ESP32."""
        if not self.is_open:
            raise RuntimeError("Bridge bagli degil.")
        payload = (cmd.strip() + "\n").encode("ascii", errors="ignore")
        with self._write_lock:
            self._ser.write(payload)
            if hasattr(self._ser, "flush"):
                self._ser.flush()

    def _emit(self, payload: dict[str, Any]) -> None:
        for cb in list(self._callbacks):
            try:
                cb(payload)
            except Exception:
                pass

    def _read_loop(self) -> None:
        while self._running and self._ser is not None:
            try:
                raw = self._ser.readline()
            except Exception as exc:
                if self._running:
                    self._emit({"event": "serial_disconnected", "error": str(exc)})
                break

            if not raw:
                continue

            try:
                text = raw.decode("utf-8", errors="ignore").strip()
            except Exception:
                continue

            if not text:
                continue

            if text.startswith("{") and text.endswith("}"):
                try:
                    data = json.loads(text)
                    if isinstance(data, dict):
                        self._emit(data)
                        continue
                except json.JSONDecodeError:
                    pass

            # Forward non-JSON boot logs cleanly without crashing
            self._emit({"event": "bridge_log", "line": text})
            time.sleep(0.001)
