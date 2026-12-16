"""High-level BOND Robot Controller — ready to power the future Canva-PDF UI."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from bond.protocol import BridgeInfo, RobotState, TourState, estimate_distance_meters, mix_wasd_drive
from bond.serial_bridge import SerialBridge, detect_esp32_ports

StateListener = Callable[[dict[str, Any]], None]


class BondController:
    """Thread-safe controller managing ESP-NOW bridge link, WASD drive loop, and 360° tours."""

    ONLINE_TIMEOUT_S = 5.0
    DRIVE_HEARTBEAT_S = 0.10  # 10 Hz keepalive while moving (robot watchdog is 600 ms)

    def __init__(self, bridge: SerialBridge | None = None) -> None:
        self._bridge = bridge or SerialBridge()
        self._bridge.add_listener(self._on_bridge_event)

        self._lock = threading.RLock()
        self._bridge_info = BridgeInfo()
        self._robot = RobotState()
        self._listeners: list[StateListener] = []

        self._speed = 200
        self._keys = {"w": False, "a": False, "s": False, "d": False}
        self._active_drive: tuple[int, int] = (0, 0)

        self._pong_event = threading.Event()
        self._last_pong: dict[str, Any] | None = None

        self._stop_hb = threading.Event()
        self._hb_thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # Discovery & Connection
    # ------------------------------------------------------------------
    @staticmethod
    def list_ports() -> list[dict[str, Any]]:
        return detect_esp32_ports()

    def connect(self, port: str | None = None) -> dict[str, Any]:
        opened = self._bridge.open(port)
        with self._lock:
            self._bridge_info.port = opened
            self._bridge_info.connected = True

        self._start_heartbeat_thread()
        # Give ESP32 a brief moment if opening serial toggled DTR reset
        time.sleep(0.25)
        try:
            self._bridge.send_command("INFO")
            self._bridge.send_command("PING")
        except Exception:
            pass
        return self.get_snapshot()

    def disconnect(self) -> None:
        self._stop_heartbeat_thread()
        try:
            if self._bridge.is_open:
                self._bridge.send_command("STOP")
        except Exception:
            pass
        self._bridge.close()
        with self._lock:
            self._bridge_info.connected = False
            self._robot.online = False
            self._active_drive = (0, 0)
            self._keys = {"w": False, "a": False, "s": False, "d": False}
        self._notify_listeners({"event": "disconnected"})

    # ------------------------------------------------------------------
    # Driving (WASD) & Speed Control
    # ------------------------------------------------------------------
    def set_speed(self, speed: int) -> int:
        with self._lock:
            self._speed = max(60, min(255, int(speed)))
            spd = self._speed
            keys = dict(self._keys)
        if any(keys.values()):
            self.set_wasd(**keys)
        return spd

    def set_wasd(self, w: bool = False, a: bool = False, s: bool = False, d: bool = False) -> tuple[int, int]:
        with self._lock:
            self._keys = {"w": bool(w), "a": bool(a), "s": bool(s), "d": bool(d)}
            left, right = mix_wasd_drive(w, a, s, d, speed=self._speed)
            self._active_drive = (left, right)

        if self._bridge.is_open:
            self._bridge.send_command(f"DRIVE {left} {right}")
        return (left, right)

    def drive_raw(self, left: int, right: int) -> None:
        left_c = max(-255, min(255, int(left)))
        right_c = max(-255, min(255, int(right)))
        with self._lock:
            self._active_drive = (left_c, right_c)
        self._bridge.send_command(f"DRIVE {left_c} {right_c}")

    def stop(self) -> None:
        with self._lock:
            self._keys = {"w": False, "a": False, "s": False, "d": False}
            self._active_drive = (0, 0)
        if self._bridge.is_open:
            self._bridge.send_command("STOP")

    # ------------------------------------------------------------------
    # 360° Photo Tour (E key) & Turret Calibration
    # ------------------------------------------------------------------
    def start_photo_tour(self) -> None:
        """Trigger the 12 x 30-degree 360° panorama photo tour (E key)."""
        with self._lock:
            self._keys = {"w": False, "a": False, "s": False, "d": False}
            self._active_drive = (0, 0)
        self._bridge.send_command("TOUR")

    def abort_photo_tour(self) -> None:
        self._bridge.send_command("ABORT")

    def take_single_photo(self) -> None:
        self._bridge.send_command("PHOTO")

    def nudge_stepper(self, degrees: int) -> None:
        deg = max(-360, min(360, int(degrees)))
        self._bridge.send_command(f"NUDGE {deg}")

    # ------------------------------------------------------------------
    # Link Diagnostics & Telemetry
    # ------------------------------------------------------------------
    def request_info(self) -> None:
        self._bridge.send_command("INFO")

    def request_status(self) -> None:
        self._bridge.send_command("STATUS")

    def ping(self, timeout: float = 1.5) -> dict[str, Any] | None:
        """Send an ESP-NOW ping and wait for Bond's pong reply."""
        self._pong_event.clear()
        self._last_pong = None
        self._bridge.send_command("PING")
        if self._pong_event.wait(timeout=timeout):
            return self._last_pong
        return None

    def subscribe(self, callback: StateListener) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback: StateListener) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            self._robot.online = (
                self._bridge_info.connected
                and self._robot.last_update_ts > 0
                and (now - self._robot.last_update_ts) < self.ONLINE_TIMEOUT_S
            )
            return {
                "bridge": self._bridge_info.to_dict(),
                "robot": self._robot.to_dict(),
                "speed": self._speed,
                "keys": dict(self._keys),
            }

    # ------------------------------------------------------------------
    # Internal Event Handling & Keepalive Loop
    # ------------------------------------------------------------------
    def _on_bridge_event(self, data: dict[str, Any]) -> None:
        ev = data.get("event", "")
        with self._lock:
            if ev == "bridge_ready":
                self._bridge_info.bridge_mac = str(data.get("mac", ""))
                self._bridge_info.channel = int(data.get("channel", 6))

            elif ev == "info":
                self._bridge_info.bridge_mac = str(data.get("mac", ""))
                self._bridge_info.channel = int(data.get("channel", 6))
                self._bridge_info.paired = bool(data.get("paired", False))
                self._bridge_info.robot_mac = str(data.get("robot_mac", ""))
                self._bridge_info.tx_ok = int(data.get("tx_ok", 0))
                self._bridge_info.tx_fail = int(data.get("tx_fail", 0))
                self._bridge_info.rx_count = int(data.get("rx_count", 0))

            elif ev == "paired":
                self._bridge_info.paired = True
                self._bridge_info.robot_mac = str(data.get("robot_mac", ""))

            elif ev == "unpaired":
                self._bridge_info.paired = False
                self._bridge_info.robot_mac = ""

            elif ev == "serial_disconnected":
                self._bridge_info.connected = False
                self._robot.online = False

            elif ev in ("pong", "status", "tour_event"):
                self._apply_robot_telemetry(data)
                if ev == "pong":
                    self._last_pong = dict(data)
                    self._pong_event.set()

        self._notify_listeners(data)

    def _apply_robot_telemetry(self, data: dict[str, Any]) -> None:
        self._robot.online = True
        self._robot.last_update_ts = time.time()
        if "robot_mac" in data:
            self._robot.robot_mac = str(data["robot_mac"])
            self._bridge_info.paired = True
            self._bridge_info.robot_mac = self._robot.robot_mac

        rtt = data.get("rtt_ms", -1)
        if isinstance(rtt, (int, float)) and rtt >= 0:
            self._robot.rtt_ms = int(rtt)

        if "bridge_rssi" in data:
            self._robot.bridge_rssi = int(data["bridge_rssi"])
        if "robot_rssi" in data:
            self._robot.robot_rssi = int(data["robot_rssi"])

        # Smooth RSSI-based indoor distance estimate (average of both link directions if valid)
        valid_rssi = [
            v for v in (self._robot.bridge_rssi, self._robot.robot_rssi)
            if v is not None and -115 < v < 0
        ]
        if valid_rssi:
            avg_rssi = sum(valid_rssi) / len(valid_rssi)
            est = estimate_distance_meters(avg_rssi)
            if est is not None:
                if self._robot.distance_m is None:
                    self._robot.distance_m = est
                else:
                    self._robot.distance_m = round(0.70 * self._robot.distance_m + 0.30 * est, 1)

        self._robot.left_speed = int(data.get("left", self._robot.left_speed))
        self._robot.right_speed = int(data.get("right", self._robot.right_speed))
        self._robot.angle_deg = int(data.get("angle", self._robot.angle_deg))

        raw_ts = int(data.get("tour_state", int(self._robot.tour_state)))
        try:
            self._robot.tour_state = TourState(raw_ts)
        except ValueError:
            self._robot.tour_state = TourState.IDLE

        self._robot.photo_index = int(data.get("photo_index", self._robot.photo_index))
        self._robot.photo_total = int(data.get("photo_total", self._robot.photo_total))
        self._robot.ble_connected = bool(data.get("ble", self._robot.ble_connected))
        self._robot.motors_active = bool(data.get("motors", self._robot.motors_active))
        self._robot.stepper_busy = bool(data.get("stepper", self._robot.stepper_busy))
        self._robot.tour_running = bool(data.get("tour_running", self._robot.tour_running))
        self._robot.watchdog_tripped = bool(data.get("watchdog", self._robot.watchdog_tripped))

    def _notify_listeners(self, event: dict[str, Any]) -> None:
        payload = {"event": event, "state": self.get_snapshot()}
        for cb in list(self._listeners):
            try:
                cb(payload)
            except Exception:
                pass

    def _start_heartbeat_thread(self) -> None:
        self._stop_heartbeat_thread()
        self._stop_hb.clear()
        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop, name="bond-drive-heartbeat", daemon=True
        )
        self._hb_thread.start()

    def _stop_heartbeat_thread(self) -> None:
        self._stop_hb.set()
        if self._hb_thread and self._hb_thread.is_alive():
            self._hb_thread.join(timeout=0.5)
        self._hb_thread = None

    def _heartbeat_loop(self) -> None:
        while not self._stop_hb.wait(self.DRIVE_HEARTBEAT_S):
            if not self._bridge.is_open:
                continue
            with self._lock:
                left, right = self._active_drive
            if left != 0 or right != 0:
                try:
                    self._bridge.send_command(f"DRIVE {left} {right}")
                except Exception:
                    pass
