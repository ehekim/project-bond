"""Protocol models, telemetry state, and WASD differential drive mixing for BOND."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import IntEnum
from typing import Any


class TourState(IntEnum):
    IDLE = 0
    ROTATING = 1
    SETTLING = 2
    CAPTURING = 3
    DONE = 4
    ABORTED = 5

    @property
    def label_tr(self) -> str:
        return {
            TourState.IDLE: "Hazir",
            TourState.ROTATING: "30° Donuyor",
            TourState.SETTLING: "Sabitleniyor",
            TourState.CAPTURING: "Fotograf Cekiliyor",
            TourState.DONE: "360° Tur Tamamlandi",
            TourState.ABORTED: "Iptal Edildi",
        }[self]


@dataclass
class BridgeInfo:
    port: str = ""
    connected: bool = False
    bridge_mac: str = ""
    channel: int = 6
    paired: bool = False
    robot_mac: str = ""
    tx_ok: int = 0
    tx_fail: int = 0
    rx_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RobotState:
    online: bool = False
    robot_mac: str = ""
    rtt_ms: int | None = None
    bridge_rssi: int | None = None
    robot_rssi: int | None = None
    distance_m: float | None = None
    left_speed: int = 0
    right_speed: int = 0
    angle_deg: int = 0
    tour_state: TourState = TourState.IDLE
    photo_index: int = 0
    photo_total: int = 12
    ble_connected: bool = False
    motors_active: bool = False
    stepper_busy: bool = False
    tour_running: bool = False
    watchdog_tripped: bool = False
    last_update_ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["tour_state"] = int(self.tour_state)
        d["tour_state_name"] = self.tour_state.name
        d["tour_state_label"] = self.tour_state.label_tr
        return d


def estimate_distance_meters(
    rssi_dbm: int | float | None,
    tx_power_1m: float = -77.0,
    path_loss_n: float = 2.4,
) -> float | None:
    """Estimate indoor distance (meters) between Bridge ESP32 and Bond ESP32-C3 from RSSI."""
    if rssi_dbm is None or rssi_dbm <= -120 or rssi_dbm >= 0:
        return None
    exponent = (tx_power_1m - float(rssi_dbm)) / (10.0 * path_loss_n)
    meters = 10.0 ** exponent
    return round(max(0.3, min(80.0, meters)), 1)


def clamp_pwm(value: float) -> int:
    return max(-255, min(255, int(round(value))))


def mix_wasd_drive(
    w: bool,
    a: bool,
    s: bool,
    d: bool,
    speed: int = 200,
    turn_ratio: float = 0.78,
) -> tuple[int, int]:
    """Convert WASD key states into differential (left, right) motor speeds (-255..+255).

    - W / S: forward / reverse
    - A / D alone: smooth in-place spin left / right (scaled by turn_ratio)
    - W+A / W+D (or S+A / S+D): smooth curved turn
    - Conflicting W+S or A+D cancel each other out safely.
    """
    spd = max(0, min(255, int(speed)))
    throttle = (1 if w else 0) - (1 if s else 0)
    steer = (1 if d else 0) - (1 if a else 0)

    if throttle == 0 and steer == 0:
        return (0, 0)

    if throttle == 0:
        # Spin in place
        turn_spd = clamp_pwm(spd * turn_ratio)
        return (turn_spd, -turn_spd) if steer > 0 else (-turn_spd, turn_spd)

    if steer == 0:
        val = spd * throttle
        return (val, val)

    # Diagonal curved driving: outer wheel full speed, inner wheel slowed to 35%
    outer = spd * throttle
    inner = clamp_pwm(spd * 0.35 * throttle)
    if steer > 0:
        # Turning right -> left wheel is outer, right wheel is inner
        return (outer, inner)
    return (inner, outer)
