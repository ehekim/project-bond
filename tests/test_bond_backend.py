"""Unit tests for the BOND PC backend (protocol, WASD mixer, serial bridge, controller)."""
from __future__ import annotations

import json
import queue
import time
from typing import Any

from bond.controller import BondController
from bond.protocol import TourState, estimate_distance_meters, mix_wasd_drive
from bond.serial_bridge import SerialBridge
from bond.server import BondServer


class FakeSerial:
    """In-memory mock of pyserial.Serial for deterministic backend testing."""

    def __init__(self, port: str, baudrate: int, timeout: float = 0.1) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.is_open = True
        self.written: list[str] = []
        self._rx: queue.Queue[bytes] = queue.Queue()

    def feed_json(self, obj: dict[str, Any]) -> None:
        self._rx.put((json.dumps(obj) + "\n").encode("utf-8"))

    def feed_raw(self, line: str) -> None:
        self._rx.put((line + "\n").encode("utf-8"))

    def write(self, data: bytes) -> int:
        self.written.append(data.decode("utf-8").strip())
        return len(data)

    def flush(self) -> None:
        pass

    def readline(self) -> bytes:
        try:
            return self._rx.get(timeout=0.05)
        except queue.Empty:
            return b""

    def close(self) -> None:
        self.is_open = False


def test_wasd_mixer_directions() -> None:
    assert mix_wasd_drive(True, False, False, False, speed=200) == (200, 200)
    assert mix_wasd_drive(False, False, True, False, speed=200) == (-200, -200)
    # In-place turn
    l_left, r_left = mix_wasd_drive(False, True, False, False, speed=200)
    assert l_left < 0 and r_left > 0 and l_left == -r_left
    l_right, r_right = mix_wasd_drive(False, False, False, True, speed=200)
    assert l_right > 0 and r_right < 0 and l_right == -r_right
    # Curved forward-right turn: left faster than right
    l_curv, r_curv = mix_wasd_drive(True, False, False, True, speed=200)
    assert l_curv == 200 and 0 < r_curv < 200
    # Conflicting keys cancel safely
    assert mix_wasd_drive(True, False, True, False, speed=200) == (0, 0)
    assert mix_wasd_drive(False, True, False, True, speed=200) == (0, 0)


def test_controller_ping_drive_and_tour_events() -> None:
    fake_holder: dict[str, FakeSerial] = {}

    def factory(port: str, baudrate: int, timeout: float = 0.1) -> FakeSerial:
        fs = FakeSerial(port, baudrate, timeout)
        fake_holder["ser"] = fs
        return fs

    bridge = SerialBridge(serial_factory=factory)
    ctrl = BondController(bridge=bridge)
    events: list[dict[str, Any]] = []
    ctrl.subscribe(events.append)

    ctrl.connect("COM99")
    fs = fake_holder["ser"]

    # Simulate bridge ready + ESP-NOW pong reply
    fs.feed_json({"event": "bridge_ready", "mac": "AA:BB:CC:DD:EE:01", "channel": 6})
    fs.feed_json(
        {
            "event": "pong",
            "robot_mac": "AA:BB:CC:DD:EE:02",
            "rtt_ms": 5,
            "bridge_rssi": -44,
            "robot_rssi": -46,
            "left": 0,
            "right": 0,
            "angle": 0,
            "tour_state": 0,
            "photo_index": 0,
            "photo_total": 12,
            "ble": True,
            "motors": False,
            "stepper": False,
            "tour_running": False,
            "watchdog": False,
        }
    )

    time.sleep(0.12)
    snap = ctrl.get_snapshot()
    assert snap["bridge"]["connected"] is True
    assert snap["bridge"]["bridge_mac"] == "AA:BB:CC:DD:EE:01"
    assert snap["bridge"]["paired"] is True
    assert snap["robot"]["online"] is True
    assert snap["robot"]["rtt_ms"] == 5
    assert snap["robot"]["ble_connected"] is True

    # Test WASD command & E 360° tour command
    ctrl.set_wasd(w=True)
    assert any(cmd == "DRIVE 200 200" for cmd in fs.written)

    ctrl.start_photo_tour()
    assert "TOUR" in fs.written

    # Simulate tour progress telemetry from Bond
    fs.feed_json(
        {
            "event": "tour_event",
            "robot_mac": "AA:BB:CC:DD:EE:02",
            "angle": 180,
            "tour_state": int(TourState.CAPTURING),
            "photo_index": 6,
            "photo_total": 12,
            "ble": True,
            "motors": False,
            "stepper": False,
            "tour_running": True,
            "watchdog": False,
        }
    )
    time.sleep(0.12)
    snap2 = ctrl.get_snapshot()
    assert snap2["robot"]["photo_index"] == 6
    assert snap2["robot"]["angle_deg"] == 180
    assert snap2["robot"]["tour_running"] is True
    assert snap2["robot"]["tour_state"] == int(TourState.CAPTURING)

    ctrl.stop()
    assert "STOP" in fs.written
    ctrl.disconnect()
    assert fs.is_open is False


def test_rssi_distance_estimation() -> None:
    near = estimate_distance_meters(-77)
    mid = estimate_distance_meters(-86)
    far = estimate_distance_meters(-98)
    assert near == 1.0
    assert mid is not None and far is not None
    assert near < mid < far
    assert estimate_distance_meters(-127) is None


def test_http_server_routes_and_photo_upload(tmp_path, monkeypatch) -> None:
    import asyncio
    import base64
    from aiohttp.test_utils import TestClient, TestServer
    import bond.server as srv_mod

    monkeypatch.setattr(srv_mod, "PHOTOS_DIR", tmp_path / "photos")
    monkeypatch.setattr(srv_mod, "SOUNDS_DIR", tmp_path / "sounds")
    monkeypatch.setattr(srv_mod, "VIDEOS_DIR", tmp_path / "videos")

    async def _run() -> None:
        bond_srv = BondServer(enable_tunnel=False)
        app = bond_srv.create_app()
        async with TestClient(TestServer(app)) as client:
            r_home = await client.get("/")
            assert r_home.status == 200
            body = await r_home.text()
            assert "KAMERA YAYINI" in body
            assert "TALIMAT KUTUCUGU" in body

            r_phone = await client.get("/phone")
            assert r_phone.status == 200
            pbody = await r_phone.text()
            assert "EKRANI KARART" in pbody
            assert "bond007-efe-9421" in pbody

            r_state = await client.get("/api/state")
            assert r_state.status == 200
            st = await r_state.json()
            assert "esp" in st and "phone" in st and "tunnel" in st

            fake_jpg = base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")
            r_up = await client.post(
                "/api/photo",
                json={
                    "image_b64": f"data:image/jpeg;base64,{fake_jpg}",
                    "folder": "tour_test",
                    "photo_index": 3,
                    "angle_deg": 90,
                },
            )
            assert r_up.status == 200
            up_data = await r_up.json()
            assert up_data["ok"] is True
            assert up_data["photo"]["photo_index"] == 3
            assert (tmp_path / "photos" / "tour_test" / up_data["photo"]["filename"]).exists()

            # Test custom soundboard upload + listing + delete
            fake_mp3 = base64.b64encode(b"ID3\x03\x00\x00\x00\x00\x00\x00").decode("ascii")
            r_snd = await client.post(
                "/api/sounds/upload",
                json={"filename": "bond_theme.mp3", "audio_b64": f"data:audio/mpeg;base64,{fake_mp3}"},
            )
            assert r_snd.status == 200
            snd_data = await r_snd.json()
            assert snd_data["ok"] is True
            assert snd_data["sound"]["name"] == "bond_theme.mp3"
            assert (tmp_path / "sounds" / "bond_theme.mp3").exists()

            r_del = await client.delete("/api/sounds/bond_theme.mp3")
            assert r_del.status == 200
            assert not (tmp_path / "sounds" / "bond_theme.mp3").exists()

            # Test mission video upload
            r_vid = await client.post(
                "/api/video",
                headers={"Content-Type": "video/webm"},
                data=b"\x1a\x45\xdf\xa3" + b"\x00" * 128,
            )
            assert r_vid.status == 200
            vdata = await r_vid.json()
            assert vdata["ok"] is True
            assert (tmp_path / "videos" / vdata["video"]["filename"]).exists()

            # Test real 360° panorama stitching via Pillow
            import io
            from PIL import Image

            tour_dir = tmp_path / "photos" / "tour_demo"
            tour_dir.mkdir(parents=True, exist_ok=True)
            for idx, col in enumerate([(180, 40, 40), (40, 180, 60), (40, 80, 200)], start=1):
                im = Image.new("RGB", (320, 180), col)
                im.save(tour_dir / f"photo_{idx:02d}_{idx*30:03d}deg.jpg", format="JPEG")

            r_pano = await client.post("/api/panorama/stitch", json={"folder": "tour_demo"})
            assert r_pano.status == 200
            pdata = await r_pano.json()
            assert pdata["ok"] is True
            assert pdata["photo"]["is_panorama"] is True
            pano_file = tour_dir / "panorama_360.jpg"
            assert pano_file.exists()
            with Image.open(pano_file) as stitched:
                assert stitched.width > 320 and stitched.height == 720

            # Test /vr page and Depth Anything V2 3D/VR + GLB + PLY generation
            r_vr = await client.get("/vr")
            assert r_vr.status == 200
            vr_html = await r_vr.text()
            assert "BOND 3D // VR" in vr_html

            r_3d = await client.post("/api/depth3d/run", json={"folder": "tour_demo"})
            assert r_3d.status == 200
            d3 = await r_3d.json()
            assert d3["ok"] is True
            scene = d3["scene"]
            assert scene["is_panorama"] is True
            glb_file = tour_dir / "oda_3d_360.glb"
            ply_file = tour_dir / "oda_nokta_bulutu_360.ply"
            depth_file = tour_dir / "depth_360.png"
            assert depth_file.exists()
            assert glb_file.exists() and glb_file.read_bytes()[:4] == b"glTF"
            assert ply_file.exists() and ply_file.read_bytes().startswith(b"ply\n")

            r_latest = await client.get("/api/depth3d/latest")
            assert r_latest.status == 200
            latest_data = await r_latest.json()
            assert latest_data["ok"] is True
            assert latest_data["scene"]["glb_filename"] == "oda_3d_360.glb"

            r_ver = await client.get("/api/version")
            assert r_ver.status == 200
            assert "no-store" in r_ver.headers.get("Cache-Control", "")
            vinfo = await r_ver.json()
            assert vinfo["apk_version_code"] >= 2
            assert vinfo["firmware_version"] == "2.0.0"

            # Test /api/health and malformed JSON resilience (never raw 500!)
            r_health = await client.get("/api/health")
            assert r_health.status == 200
            hdata = await r_health.json()
            assert hdata["ok"] is True

            r_bad = await client.post("/api/photo", data=b"{not-valid-json", headers={"Content-Type": "application/json"})
            assert r_bad.status == 400
            bdata = await r_bad.json()
            assert bdata["ok"] is False

            # Test real Desktop <-> Phone WebSocket relay
            async with client.ws_connect("/ws/desktop") as ws_d, client.ws_connect("/ws/phone") as ws_p:
                init_msg = await ws_d.receive_json()
                assert init_msg["type"] == "init"
                await ws_p.send_json({"type": "phone_ping", "ts": 12345})
                pong_msg = await ws_p.receive_json()
                assert pong_msg["type"] == "phone_pong" and pong_msg["ts"] == 12345

    asyncio.run(_run())


def test_tunnel_restart_no_race(monkeypatch) -> None:
    """Regression test: restart() must cleanly join old thread and never stay stuck in 'stopped'."""
    from bond.tunnel import TunnelManager

    tm = TunnelManager(local_port=8765)
    started_count = 0

    def fake_run() -> None:
        nonlocal started_count
        started_count += 1
        tm._set_state(status="connecting")
        tm._stop_ev.wait(5.0)

    monkeypatch.setattr(tm, "_run", fake_run)
    tm.start()
    time.sleep(0.08)
    assert started_count == 1
    assert tm.get_info()["status"] == "connecting"

    # Rapid restart() used to silently abort because old thread was still alive!
    tm.restart()
    time.sleep(0.08)
    assert started_count == 2
    assert tm.get_info()["status"] == "connecting"

    tm.stop()
    assert tm.get_info()["status"] == "stopped"

