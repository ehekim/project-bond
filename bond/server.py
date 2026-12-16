"""BOND Unified Backend Server — Desktop UI, Phone WebRTC/WS Bridge, ESP-NOW & Photo Storage."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

log = logging.getLogger("bond.server")

from bond.controller import BondController
from bond.depth3d import generate_depth_and_3d
from bond.panorama import stitch_tour_panorama
from bond.paths import (
    APP_DIR,
    MODELS_DIR as DEFAULT_MODELS_DIR,
    PHOTOS_DIR as DEFAULT_PHOTOS_DIR,
    SOUNDS_DIR as DEFAULT_SOUNDS_DIR,
    UI_DIR,
    VIDEOS_DIR as DEFAULT_VIDEOS_DIR,
)

APK_VERSION_CODE = 8
APK_VERSION_NAME = "4.2.0"
ROBOT_FIRMWARE_VERSION = "2.0.0"
from bond.protocol import TourState
from bond.tunnel import TunnelManager, enable_tailscale_serve, save_permanent_url

PHOTOS_DIR = DEFAULT_PHOTOS_DIR
SOUNDS_DIR = DEFAULT_SOUNDS_DIR
VIDEOS_DIR = DEFAULT_VIDEOS_DIR
MODELS_DIR = DEFAULT_MODELS_DIR
ALLOWED_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".m4a", ".webm", ".aac"}


class BondServer:
    """Async aiohttp server connecting Desktop UI, Phone Mobile Client, and ESP-NOW Bridge."""

    def __init__(
        self,
        controller: BondController | None = None,
        port: int = 8765,
        enable_tunnel: bool = False,
    ) -> None:
        self.controller = controller or BondController()
        self.port = port
        self.enable_tunnel = enable_tunnel
        self.tunnel = TunnelManager(local_port=port, on_change=self._on_tunnel_change)

        self._loop: asyncio.AbstractEventLoop | None = None
        self._desktop_clients: set[web.WebSocketResponse] = set()
        self._phone_ws: web.WebSocketResponse | None = None

        self._phone_state: dict[str, Any] = {
            "connected": False,
            "stream_mode": "idle",  # "webrtc" | "ws_fallback" | "idle"
            "ping_ms": None,
            "network_type": "",
            "downlink_mbps": None,
            "battery_pct": None,
            "charging": False,
            "flash_supported": False,
            "flash_on": False,
            "mic_on": False,
            "talk_on": False,
            "ble_robot_connected": False,
            "last_seen": 0.0,
        }

        self._current_tour_folder: str | None = None
        self._last_tour_captured_idx: int = 0
        self._recent_photos: list[dict[str, Any]] = []
        self._latest_3d_scene: dict[str, Any] | None = None
        self._depth_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._started_at = time.monotonic()

        PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
        SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
        VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        self._load_existing_photos()
        self._latest_3d_scene = self._find_latest_3d_scene()
        self.controller.subscribe(self._on_espnow_event)

    # ------------------------------------------------------------------
    # App Construction & Resilience Middleware
    # ------------------------------------------------------------------
    @staticmethod
    @web.middleware
    async def _resilience_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
        try:
            resp = await handler(request)
        except web.HTTPException as exc:
            if request.path.startswith("/api/"):
                return web.json_response({"ok": False, "error": exc.reason or str(exc)}, status=exc.status)
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Unhandled error on %s %s", request.method, request.path)
            return web.json_response({"ok": False, "error": f"Sunucu hatası: {exc}"}, status=500)

        # Prevent stale cached HTML/API responses in Edge WebView2 & Android WebView
        if request.path in ("/", "/phone", "/vr") or request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp

    @staticmethod
    async def _safe_json(req: web.Request) -> dict[str, Any]:
        if not req.can_read_body:
            return {}
        try:
            data = await req.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def create_app(self) -> web.Application:
        app = web.Application(
            client_max_size=120 * 1024 * 1024,
            middlewares=[self._resilience_middleware],
        )
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/phone", self._handle_phone_page)
        app.router.add_get("/vr", self._handle_vr_page)
        app.router.add_get("/api/health", self._handle_health)
        app.router.add_get("/api/version", self._handle_version_manifest)
        app.router.add_get("/download/Bond.apk", self._handle_download_apk)
        app.router.add_get("/download/bond_robot.bin", self._handle_download_firmware)
        app.router.add_get("/api/state", self._handle_get_state)
        app.router.add_get("/api/ports", self._handle_get_ports)
        app.router.add_post("/api/connect", self._handle_connect)
        app.router.add_post("/api/disconnect", self._handle_disconnect)
        app.router.add_post("/api/tunnel/restart", self._handle_tunnel_restart)
        app.router.add_post("/api/tunnel/permanent", self._handle_set_permanent_url)
        app.router.add_post("/api/tunnel/tailscale", self._handle_enable_tailscale)
        app.router.add_post("/api/photo", self._handle_upload_photo)
        app.router.add_post("/api/photos/open", self._handle_open_photos_folder)
        app.router.add_post("/api/panorama/stitch", self._handle_stitch_panorama)
        app.router.add_get("/api/depth3d/latest", self._handle_depth3d_latest)
        app.router.add_post("/api/depth3d/run", self._handle_depth3d_run)
        app.router.add_post("/api/video", self._handle_upload_video)
        app.router.add_post("/api/videos/open", self._handle_open_videos_folder)
        app.router.add_get("/api/sounds", self._handle_list_sounds)
        app.router.add_post("/api/sounds/upload", self._handle_upload_sound)
        app.router.add_delete("/api/sounds/{name}", self._handle_delete_sound)
        app.router.add_get("/ws/desktop", self._handle_ws_desktop)
        app.router.add_get("/ws/phone", self._handle_ws_phone)
        app.router.add_static("/photos", PHOTOS_DIR, show_index=False)
        app.router.add_static("/sounds", SOUNDS_DIR, show_index=False)
        app.router.add_static("/videos", VIDEOS_DIR, show_index=False)
        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        return app

    async def _on_startup(self, _app: web.Application) -> None:
        self._loop = asyncio.get_running_loop()
        if self.enable_tunnel:
            self.tunnel.start()

    async def _on_cleanup(self, _app: web.Application) -> None:
        for task in list(self._bg_tasks):
            task.cancel()
        self._bg_tasks.clear()
        self.tunnel.stop()
        self.controller.disconnect()
        for ws in list(self._desktop_clients):
            await ws.close()
        if self._phone_ws and not self._phone_ws.closed:
            await self._phone_ws.close()

    # ------------------------------------------------------------------
    # State Snapshot & Broadcast Helpers
    # ------------------------------------------------------------------
    def build_full_state(self) -> dict[str, Any]:
        return {
            "esp": self.controller.get_snapshot(),
            "phone": dict(self._phone_state),
            "tunnel": self.tunnel.get_info(),
            "photos": list(self._recent_photos[:24]),
            "sounds": self._list_sounds(),
            "latest_3d": self._latest_3d_scene or self._find_latest_3d_scene(),
        }

    def _schedule_broadcast(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._broadcast_desktop(payload), loop)

    def _schedule_phone_send(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_to_phone(payload), loop)

    async def _broadcast_desktop(self, payload: dict[str, Any]) -> None:
        if not self._desktop_clients:
            return
        text = json.dumps(payload, ensure_ascii=False)
        dead: list[web.WebSocketResponse] = []
        for ws in list(self._desktop_clients):
            try:
                await ws.send_str(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._desktop_clients.discard(ws)

    async def _send_to_phone(self, payload: dict[str, Any]) -> bool:
        ws = self._phone_ws
        if ws is None or ws.closed:
            return False
        try:
            await ws.send_str(json.dumps(payload, ensure_ascii=False))
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Callbacks from ESP-NOW & Tunnel Threads
    # ------------------------------------------------------------------
    def _on_tunnel_change(self, info: dict[str, Any]) -> None:
        self._schedule_broadcast({"type": "tunnel_update", "tunnel": info})

    def _on_espnow_event(self, msg: dict[str, Any]) -> None:
        ev = msg.get("event", {})
        snap = msg.get("state", {})
        ev_name = ev.get("event", "")

        # Hybrid 360° Tour Sync: whenever Bond reaches a 30° stop & enters CAPTURING,
        # tell the connected phone over WebSocket/Internet to snap & upload a high-res photo!
        if ev_name == "tour_event":
            robot = snap.get("robot", {})
            tstate = int(robot.get("tour_state", 0))
            pidx = int(robot.get("photo_index", 0))
            angle = int(robot.get("angle_deg", 0))

            if tstate == int(TourState.CAPTURING) and pidx > 0 and pidx != self._last_tour_captured_idx:
                self._last_tour_captured_idx = pidx
                if not self._current_tour_folder:
                    self._current_tour_folder = f"tour_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
                self._schedule_phone_send(
                    {
                        "type": "capture_photo",
                        "folder": self._current_tour_folder,
                        "photo_index": pidx,
                        "angle_deg": angle,
                    }
                )
            elif tstate in (int(TourState.DONE), int(TourState.ABORTED), int(TourState.IDLE)):
                self._current_tour_folder = None
                self._last_tour_captured_idx = 0

        self._schedule_broadcast({"type": "esp_update", "event": ev, "esp": snap})

    # ------------------------------------------------------------------
    # HTTP Handlers
    # ------------------------------------------------------------------
    async def _handle_index(self, _req: web.Request) -> web.StreamResponse:
        return web.FileResponse(UI_DIR / "index.html")

    async def _handle_phone_page(self, _req: web.Request) -> web.StreamResponse:
        return web.FileResponse(UI_DIR / "phone.html")

    async def _handle_vr_page(self, _req: web.Request) -> web.StreamResponse:
        return web.FileResponse(UI_DIR / "vr.html")

    async def _handle_health(self, _req: web.Request) -> web.Response:
        t = self.tunnel.get_info()
        return web.json_response(
            {
                "ok": True,
                "uptime_s": round(time.monotonic() - self._started_at, 1),
                "tunnel_status": t.get("status"),
                "tunnel_provider": t.get("provider"),
                "phone_connected": bool(self._phone_state.get("connected")),
                "desktop_clients": len(self._desktop_clients),
            }
        )

    def _find_apk_file(self) -> Path | None:
        for cand in (
            APP_DIR / "Bond.apk",
            APP_DIR / "android" / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk",
        ):
            if cand.exists() and cand.is_file():
                return cand
        return None

    def _find_firmware_file(self) -> Path | None:
        for cand in (
            APP_DIR / "firmware" / "bond_robot.bin",
            APP_DIR / "firmware_bin" / "bond_robot.bin",
            APP_DIR / "firmware" / ".pio" / "build" / "robot_c3" / "firmware.bin",
        ):
            if cand.exists() and cand.is_file():
                return cand
        return None

    async def _handle_version_manifest(self, _req: web.Request) -> web.Response:
        apk = self._find_apk_file()
        fw = self._find_firmware_file()
        fw_sha = ""
        fw_size = 0
        if fw is not None:
            raw = fw.read_bytes()
            fw_size = len(raw)
            fw_sha = hashlib.sha256(raw).hexdigest()
        return web.json_response(
            {
                "apk_version_code": APK_VERSION_CODE,
                "apk_version_name": APK_VERSION_NAME,
                "apk_available": apk is not None,
                "apk_url": "/download/Bond.apk" if apk is not None else "",
                "apk_size": apk.stat().st_size if apk is not None else 0,
                "firmware_version": ROBOT_FIRMWARE_VERSION,
                "firmware_available": fw is not None,
                "firmware_url": "/download/bond_robot.bin" if fw is not None else "",
                "firmware_size": fw_size,
                "firmware_sha256": fw_sha,
                "notes": "Android 14/15 stabilite, otomatik tünel kurtarma, kablosuz BLE OTA & APK internet güncelleme.",
            }
        )

    async def _handle_download_apk(self, _req: web.Request) -> web.StreamResponse:
        apk = self._find_apk_file()
        if apk is None:
            return web.json_response({"ok": False, "error": "Bond.apk bulunamadi."}, status=404)
        return web.FileResponse(
            apk,
            headers={
                "Content-Type": "application/vnd.android.package-archive",
                "Content-Disposition": 'attachment; filename="Bond.apk"',
            },
        )

    async def _handle_download_firmware(self, _req: web.Request) -> web.StreamResponse:
        fw = self._find_firmware_file()
        if fw is None:
            return web.json_response({"ok": False, "error": "bond_robot.bin bulunamadi."}, status=404)
        return web.FileResponse(
            fw,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": 'attachment; filename="bond_robot.bin"',
            },
        )

    async def _handle_get_state(self, _req: web.Request) -> web.Response:
        return web.json_response(self.build_full_state())

    async def _handle_get_ports(self, _req: web.Request) -> web.Response:
        return web.json_response({"ports": self.controller.list_ports()})

    async def _handle_connect(self, req: web.Request) -> web.Response:
        body = await self._safe_json(req)
        port = body.get("port") or None
        try:
            snap = await asyncio.to_thread(self.controller.connect, port)
            return web.json_response({"ok": True, "esp": snap})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def _handle_disconnect(self, _req: web.Request) -> web.Response:
        await asyncio.to_thread(self.controller.disconnect)
        return web.json_response({"ok": True, "esp": self.controller.get_snapshot()})

    async def _handle_tunnel_restart(self, _req: web.Request) -> web.Response:
        await asyncio.to_thread(self.tunnel.restart)
        return web.json_response({"ok": True, "tunnel": self.tunnel.get_info()})

    async def _handle_set_permanent_url(self, req: web.Request) -> web.Response:
        data = await self._safe_json(req)
        url = str(data.get("url", "")).strip()
        saved = await asyncio.to_thread(save_permanent_url, url)
        info = self.tunnel.get_info()
        await self._broadcast_desktop({"type": "tunnel_update", "tunnel": info})
        return web.json_response({"ok": True, "permanent_url": saved, "tunnel": info})

    async def _handle_enable_tailscale(self, _req: web.Request) -> web.Response:
        ok, msg = await asyncio.to_thread(enable_tailscale_serve, self.port)
        if ok and msg.startswith("http"):
            await asyncio.to_thread(save_permanent_url, msg)
        info = self.tunnel.get_info()
        await self._broadcast_desktop({"type": "tunnel_update", "tunnel": info})
        return web.json_response({"ok": ok, "msg": msg, "tunnel": info})

    async def _handle_upload_photo(self, req: web.Request) -> web.Response:
        data = await self._safe_json(req)
        b64 = str(data.get("image_b64", ""))
        if "," in b64:
            b64 = b64.split(",", 1)[1]
        if not b64:
            return web.json_response({"ok": False, "error": "empty_image"}, status=400)

        try:
            raw = base64.b64decode(b64)
        except Exception:
            return web.json_response({"ok": False, "error": "invalid_base64"}, status=400)
        folder_name = str(data.get("folder") or "single").strip()
        # Sanitize folder name
        safe_folder = "".join(c for c in folder_name if c.isalnum() or c in ("_", "-")) or "single"
        target_dir = PHOTOS_DIR / safe_folder
        target_dir.mkdir(parents=True, exist_ok=True)

        pidx = int(data.get("photo_index", 0) or 0)
        angle = int(data.get("angle_deg", 0) or 0)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        if pidx > 0:
            filename = f"photo_{pidx:02d}_{angle:03d}deg_{ts}.jpg"
        else:
            filename = f"bond_{ts}.jpg"

        out_path = target_dir / filename
        out_path.write_bytes(raw)

        item = {
            "url": f"/photos/{safe_folder}/{filename}",
            "filename": filename,
            "folder": safe_folder,
            "photo_index": pidx,
            "angle_deg": angle,
            "size_kb": round(len(raw) / 1024, 1),
            "ts": datetime.now().strftime("%H:%M:%S"),
        }
        self._recent_photos.insert(0, item)
        self._recent_photos = self._recent_photos[:48]

        await self._broadcast_desktop({"type": "photo_saved", "photo": item})

        # Auto-stitch 360° panorama as soon as 12th photo of a tour arrives!
        if pidx >= 12 and safe_folder.startswith("tour_"):
            self._spawn_bg(self._auto_stitch_folder(target_dir, safe_folder))

        return web.json_response({"ok": True, "photo": item})

    def _spawn_bg(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def _auto_stitch_folder(self, folder_dir: Path, folder_name: str) -> None:
        try:
            imgs = sorted(
                [p for p in folder_dir.glob("*.jpg") if "panorama" not in p.name.lower()]
            )
            if len(imgs) < 2:
                return
            out_path = folder_dir / "panorama_360.jpg"
            await asyncio.to_thread(stitch_tour_panorama, imgs, out_path)
            pano_item = {
                "url": f"/photos/{folder_name}/{out_path.name}?t={int(time.time())}",
                "filename": out_path.name,
                "folder": folder_name,
                "photo_index": 0,
                "angle_deg": 360,
                "is_panorama": True,
                "size_kb": round(out_path.stat().st_size / 1024, 1),
                "ts": datetime.now().strftime("%H:%M:%S"),
            }
            self._recent_photos.insert(0, pano_item)
            self._recent_photos = self._recent_photos[:48]
            await self._broadcast_desktop({"type": "panorama_ready", "photo": pano_item})
            # Automatically run Depth Anything V2 -> 3D GLB + PLY + VR room!
            self._spawn_bg(self._auto_depth3d(out_path))
        except Exception as exc:
            await self._broadcast_desktop({"type": "toast", "msg": f"360° birleştirme hatası: {exc}"})

    def _build_3d_scene_payload(self, source_path: Path, depth_path: Path, glb_path: Path, ply_path: Path, is_panorama: bool) -> dict[str, Any]:
        ts_q = int(time.time())
        rel_src = source_path.relative_to(PHOTOS_DIR).as_posix()
        rel_dep = depth_path.relative_to(PHOTOS_DIR).as_posix()
        rel_glb = glb_path.relative_to(PHOTOS_DIR).as_posix()
        rel_ply = ply_path.relative_to(PHOTOS_DIR).as_posix()
        color_url = f"/photos/{rel_src}?t={ts_q}"
        depth_url = f"/photos/{rel_dep}?t={ts_q}"
        glb_url = f"/photos/{rel_glb}?t={ts_q}"
        ply_url = f"/photos/{rel_ply}?t={ts_q}"
        from urllib.parse import urlencode
        vr_query = urlencode({
            "color": color_url,
            "depth": depth_url,
            "glb": glb_url,
            "ply": ply_url,
            "pano": "1" if is_panorama else "0",
        })
        return {
            "folder": source_path.parent.name,
            "source_name": source_path.name,
            "is_panorama": bool(is_panorama),
            "color_url": color_url,
            "depth_url": depth_url,
            "glb_url": glb_url,
            "ply_url": ply_url,
            "vr_url": f"/vr?{vr_query}",
            "glb_filename": glb_path.name,
            "ply_filename": ply_path.name,
            "glb_size_kb": round(glb_path.stat().st_size / 1024, 1) if glb_path.exists() else 0.0,
            "ply_size_kb": round(ply_path.stat().st_size / 1024, 1) if ply_path.exists() else 0.0,
            "ts": datetime.fromtimestamp(depth_path.stat().st_mtime).strftime("%H:%M:%S"),
        }

    def _find_latest_3d_scene(self) -> dict[str, Any] | None:
        if not PHOTOS_DIR.exists():
            return None
        depth_files = sorted(PHOTOS_DIR.rglob("depth_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for dp in depth_files:
            stem = dp.stem[len("depth_"):]
            folder_dir = dp.parent
            glb_path = folder_dir / f"oda_3d_{stem}.glb"
            ply_path = folder_dir / f"oda_nokta_bulutu_{stem}.ply"
            if stem == "360":
                src = folder_dir / "panorama_360.jpg"
                is_pano = True
            else:
                src = folder_dir / f"{stem}.jpg"
                is_pano = "panorama" in stem.lower()
            if src.exists():
                return self._build_3d_scene_payload(src, dp, glb_path, ply_path, is_pano)
        return None

    def _resolve_depth_source(self, image_url: str = "", folder: str = "") -> Path | None:
        base_photos = PHOTOS_DIR.resolve()
        if image_url:
            clean = image_url.split("?", 1)[0].strip()
            if clean.startswith("/photos/"):
                rel = clean[len("/photos/"):]
                cand = (PHOTOS_DIR / rel).resolve()
                try:
                    cand.relative_to(base_photos)
                    if cand.exists() and cand.is_file():
                        return cand
                except ValueError:
                    pass
        if folder:
            safe = "".join(c for c in folder if c.isalnum() or c in ("_", "-"))
            fdir = PHOTOS_DIR / safe
            if (fdir / "panorama_360.jpg").exists():
                return fdir / "panorama_360.jpg"
            jpgs = sorted(fdir.glob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
            if jpgs:
                return jpgs[0]
        # Default: latest panorama_360.jpg if available, else latest photo
        panos = sorted(PHOTOS_DIR.rglob("panorama_360.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        if panos:
            return panos[0]
        all_jpgs = sorted(PHOTOS_DIR.rglob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        return all_jpgs[0] if all_jpgs else None

    async def _run_depth3d_pipeline(self, source_path: Path) -> dict[str, Any]:
        async with self._depth_lock:
            await self._broadcast_desktop({
                "type": "depth3d_status",
                "running": True,
                "msg": f"Depth Anything V2 3D/VR modeli hazırlanıyor ({source_path.name})...",
            })
            try:
                res = await asyncio.to_thread(generate_depth_and_3d, source_path)
                scene = self._build_3d_scene_payload(
                    source_path=source_path,
                    depth_path=Path(res["depth_path"]),
                    glb_path=Path(res["glb_path"]),
                    ply_path=Path(res["ply_path"]),
                    is_panorama=bool(res["is_panorama"]),
                )
                self._latest_3d_scene = scene
                await self._broadcast_desktop({"type": "depth3d_ready", "scene": scene})
                return scene
            finally:
                await self._broadcast_desktop({"type": "depth3d_status", "running": False})

    async def _auto_depth3d(self, source_path: Path) -> None:
        try:
            await self._run_depth3d_pipeline(source_path)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._broadcast_desktop({"type": "toast", "msg": f"Depth Anything 3D hatası: {exc}"})

    async def _handle_depth3d_latest(self, _req: web.Request) -> web.Response:
        scene = self._latest_3d_scene or self._find_latest_3d_scene()
        self._latest_3d_scene = scene
        return web.json_response({"ok": scene is not None, "scene": scene})

    async def _handle_depth3d_run(self, req: web.Request) -> web.Response:
        data = await self._safe_json(req)
        image_url = str(data.get("image_url", "")).strip()
        folder = str(data.get("folder", "")).strip()
        source = self._resolve_depth_source(image_url=image_url, folder=folder)
        if source is None:
            return web.json_response(
                {"ok": False, "error": "3D / VR oluşturmak için önce en az bir fotoğraf (R) veya 360° tur (T) çekmelisin."},
                status=400,
            )
        try:
            scene = await self._run_depth3d_pipeline(source)
            return web.json_response({"ok": True, "scene": scene})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def _handle_stitch_panorama(self, req: web.Request) -> web.Response:
        data = await self._safe_json(req)
        requested_folder = str(data.get("folder", "")).strip()

        target_dir: Path | None = None
        if requested_folder:
            safe = "".join(c for c in requested_folder if c.isalnum() or c in ("_", "-"))
            cand = PHOTOS_DIR / safe
            if cand.exists() and cand.is_dir():
                target_dir = cand

        # Pick most recent tour_* folder with >= 2 photos, or fallback to single/ with latest photos
        if target_dir is None:
            tours = sorted(
                [d for d in PHOTOS_DIR.glob("tour_*") if d.is_dir()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for td in tours:
                if len([p for p in td.glob("*.jpg") if "panorama" not in p.name.lower()]) >= 2:
                    target_dir = td
                    break
        if target_dir is None:
            single = PHOTOS_DIR / "single"
            if single.exists() and len([p for p in single.glob("*.jpg") if "panorama" not in p.name.lower()]) >= 2:
                target_dir = single

        if target_dir is None:
            return web.json_response(
                {"ok": False, "error": "360° panorama için en az 2 fotoğraf çekilmiş olmalı (T ile tur yap)."},
                status=400,
            )

        imgs = sorted([p for p in target_dir.glob("*.jpg") if "panorama" not in p.name.lower()])[-12:]
        out_path = target_dir / "panorama_360.jpg"
        try:
            await asyncio.to_thread(stitch_tour_panorama, imgs, out_path)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

        pano_item = {
            "url": f"/photos/{target_dir.name}/{out_path.name}?t={int(time.time())}",
            "filename": out_path.name,
            "folder": target_dir.name,
            "photo_index": 0,
            "angle_deg": 360,
            "is_panorama": True,
            "count": len(imgs),
            "size_kb": round(out_path.stat().st_size / 1024, 1),
            "ts": datetime.now().strftime("%H:%M:%S"),
        }
        self._recent_photos.insert(0, pano_item)
        self._recent_photos = self._recent_photos[:48]
        await self._broadcast_desktop({"type": "panorama_ready", "photo": pano_item})
        if data.get("auto_depth"):
            self._spawn_bg(self._auto_depth3d(out_path))
        return web.json_response({"ok": True, "photo": pano_item})

    async def _handle_upload_video(self, req: web.Request) -> web.Response:
        raw = await req.read()
        if not raw:
            return web.json_response({"ok": False, "error": "Boş video."}, status=400)
        VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        ext = ".mp4" if "mp4" in (req.headers.get("Content-Type") or "").lower() else ".webm"
        filename = f"bond_rec_{ts}{ext}"
        out_path = VIDEOS_DIR / filename
        out_path.write_bytes(raw)
        return web.json_response(
            {
                "ok": True,
                "video": {
                    "filename": filename,
                    "url": f"/videos/{filename}",
                    "size_mb": round(len(raw) / (1024 * 1024), 2),
                },
            }
        )

    async def _handle_open_videos_folder(self, _req: web.Request) -> web.Response:
        VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(VIDEOS_DIR))
            else:
                subprocess.Popen(["xdg-open", str(VIDEOS_DIR)])
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "path": str(VIDEOS_DIR)})

    async def _handle_open_photos_folder(self, _req: web.Request) -> web.Response:
        PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(PHOTOS_DIR))
            else:
                subprocess.Popen(["xdg-open", str(PHOTOS_DIR)])
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)
        return web.json_response({"ok": True, "path": str(PHOTOS_DIR)})

    def _list_sounds(self) -> list[dict[str, Any]]:
        if not SOUNDS_DIR.exists():
            return []
        items: list[dict[str, Any]] = []
        for f in sorted(SOUNDS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if f.is_file() and f.suffix.lower() in ALLOWED_AUDIO_EXTS:
                items.append(
                    {
                        "name": f.name,
                        "url": f"/sounds/{f.name}",
                        "size_kb": round(f.stat().st_size / 1024, 1),
                    }
                )
        return items

    async def _handle_list_sounds(self, _req: web.Request) -> web.Response:
        return web.json_response({"sounds": self._list_sounds()})

    async def _handle_upload_sound(self, req: web.Request) -> web.Response:
        data = await self._safe_json(req)
        raw_name = Path(str(data.get("filename", "ses.mp3"))).name
        ext = Path(raw_name).suffix.lower()
        if ext not in ALLOWED_AUDIO_EXTS:
            return web.json_response({"ok": False, "error": "Desteklenmeyen ses formati."}, status=400)
        b64 = str(data.get("audio_b64", ""))
        if "," in b64:
            b64 = b64.split(",", 1)[1]
        if not b64:
            return web.json_response({"ok": False, "error": "Bos ses dosyasi."}, status=400)

        stem = "".join(c for c in Path(raw_name).stem if c.isalnum() or c in ("_", "-", " ")).strip().replace(" ", "_")
        safe_name = f"{stem or 'ses'}{ext}"
        SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = SOUNDS_DIR / safe_name
        out_path.write_bytes(base64.b64decode(b64))

        sounds = self._list_sounds()
        await self._broadcast_desktop({"type": "sounds_update", "sounds": sounds})
        return web.json_response({"ok": True, "sound": {"name": safe_name, "url": f"/sounds/{safe_name}"}, "sounds": sounds})

    async def _handle_delete_sound(self, req: web.Request) -> web.Response:
        name = Path(req.match_info["name"]).name
        target = SOUNDS_DIR / name
        if target.exists() and target.is_file():
            target.unlink()
        sounds = self._list_sounds()
        await self._broadcast_desktop({"type": "sounds_update", "sounds": sounds})
        return web.json_response({"ok": True, "sounds": sounds})

    def _load_existing_photos(self) -> None:
        if not PHOTOS_DIR.exists():
            return
        files = sorted(PHOTOS_DIR.rglob("*.jpg"), key=lambda p: p.stat().st_mtime, reverse=True)
        for f in files[:24]:
            rel = f.relative_to(PHOTOS_DIR).as_posix()
            is_pano = "panorama" in f.name.lower()
            self._recent_photos.append(
                {
                    "url": f"/photos/{rel}",
                    "filename": f.name,
                    "folder": f.parent.name,
                    "photo_index": 0,
                    "angle_deg": 360 if is_pano else 0,
                    "is_panorama": is_pano,
                    "size_kb": round(f.stat().st_size / 1024, 1),
                    "ts": datetime.fromtimestamp(f.stat().st_mtime).strftime("%H:%M:%S"),
                }
            )

    # ------------------------------------------------------------------
    # WebSocket: Desktop UI
    # ------------------------------------------------------------------
    async def _handle_ws_desktop(self, req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20.0)
        await ws.prepare(req)
        self._desktop_clients.add(ws)

        await ws.send_str(json.dumps({"type": "init", "state": self.build_full_state()}, ensure_ascii=False))
        # If a phone is already connected, tell it to initiate/refresh WebRTC offer for the new desktop view
        if self._phone_ws and not self._phone_ws.closed:
            await self._send_to_phone({"type": "request_offer"})

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                await self._handle_desktop_message(data)
        finally:
            self._desktop_clients.discard(ws)
            # Safety: stop motors if desktop window closes
            if not self._desktop_clients:
                try:
                    self.controller.stop()
                except Exception:
                    pass
        return ws

    async def _handle_desktop_message(self, data: dict[str, Any]) -> None:
        mtype = data.get("type", "")

        if mtype == "wasd":
            self.controller.set_wasd(
                w=bool(data.get("w")),
                a=bool(data.get("a")),
                s=bool(data.get("s")),
                d=bool(data.get("d")),
            )

        elif mtype == "speed":
            spd = self.controller.set_speed(int(data.get("value", 200)))
            await self._broadcast_desktop({"type": "speed_update", "speed": spd})

        elif mtype == "stop":
            self.controller.stop()

        elif mtype == "tour":
            self._current_tour_folder = f"tour_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            self._last_tour_captured_idx = 0
            try:
                self.controller.start_photo_tour()
            except Exception as exc:
                await self._broadcast_desktop({"type": "toast", "msg": f"ESP32 bagli degil ({exc})"})

        elif mtype == "abort_tour":
            self._current_tour_folder = None
            self._last_tour_captured_idx = 0
            try:
                self.controller.abort_photo_tour()
            except Exception:
                pass

        elif mtype == "nudge":
            deg = int(data.get("deg", 30))
            try:
                self.controller.nudge_stepper(deg)
            except Exception as exc:
                await self._broadcast_desktop({"type": "toast", "msg": f"ESP32 bagli degil ({exc})"})

        elif mtype in ("photo", "capture_photo"):
            sent_phone = await self._send_to_phone(
                {
                    "type": "capture_photo",
                    "folder": str(data.get("folder") or "single"),
                    "photo_index": int(data.get("photo_index", 0) or 0),
                    "angle_deg": int(data.get("angle_deg", 0) or 0),
                }
            )
            if not sent_phone:
                await self._broadcast_desktop({"type": "toast", "msg": "Fotoğraf için telefon bağlı olmalı."})

        elif mtype in ("flash", "set_flash"):
            desired = data.get("on")
            new_val = (not self._phone_state["flash_on"]) if desired is None else bool(desired)
            self._phone_state["flash_on"] = new_val
            await self._send_to_phone({"type": "set_flash", "on": new_val})
            await self._broadcast_desktop({"type": "phone_update", "phone": dict(self._phone_state)})

        elif mtype in ("mic", "set_mic"):
            desired = data.get("on")
            new_val = (not self._phone_state["mic_on"]) if desired is None else bool(desired)
            self._phone_state["mic_on"] = new_val
            await self._send_to_phone({"type": "set_mic", "on": new_val})
            await self._broadcast_desktop({"type": "phone_update", "phone": dict(self._phone_state)})

        elif mtype in ("talk", "set_talk"):
            on = bool(data.get("on"))
            self._phone_state["talk_on"] = on
            await self._send_to_phone({"type": "set_talk", "on": on})
            await self._broadcast_desktop({"type": "phone_update", "phone": dict(self._phone_state)})

        elif mtype == "talk_pcm":
            await self._send_to_phone(
                {
                    "type": "talk_pcm",
                    "sr": int(data.get("sr", 16000)),
                    "pcm": data.get("pcm", ""),
                }
            )

        elif mtype == "play_sound":
            ok = await self._send_to_phone(
                {
                    "type": "play_sound",
                    "url": str(data.get("url", "")),
                    "volume": float(data.get("volume", 1.0)),
                }
            )
            if not ok:
                await self._broadcast_desktop({"type": "toast", "msg": "Ses calmak icin telefon bagli olmali."})

        elif mtype == "play_builtin":
            ok = await self._send_to_phone(
                {
                    "type": "play_builtin",
                    "preset": str(data.get("preset", "beep")),
                    "volume": float(data.get("volume", 1.0)),
                }
            )
            if not ok:
                await self._broadcast_desktop({"type": "toast", "msg": "Ses calmak icin telefon bagli olmali."})

        elif mtype == "stop_sound":
            await self._send_to_phone({"type": "stop_sound"})

        elif mtype == "ping_esp":
            try:
                await asyncio.to_thread(self.controller.ping, 1.2)
            except Exception:
                pass

        elif mtype == "ble_cmd":
            await self._send_to_phone({"type": "ble_cmd", "cmd": str(data.get("cmd", ""))})

        elif mtype == "webrtc_signal":
            await self._send_to_phone({"type": "webrtc_signal", "signal": data.get("signal")})

    # ------------------------------------------------------------------
    # WebSocket: Phone Spy Camera / Mic / Flash / Talkback Client
    # ------------------------------------------------------------------
    async def _handle_ws_phone(self, req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=15.0, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(req)

        # Replace any stale phone socket cleanly
        if self._phone_ws and not self._phone_ws.closed:
            await self._phone_ws.close()
        self._phone_ws = ws

        self._phone_state["connected"] = True
        self._phone_state["last_seen"] = time.time()
        await self._broadcast_desktop({"type": "phone_update", "phone": dict(self._phone_state)})

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                await self._handle_phone_message(ws, data)
        finally:
            if self._phone_ws is ws:
                self._phone_ws = None
                self._phone_state["connected"] = False
                self._phone_state["stream_mode"] = "idle"
                self._phone_state["flash_on"] = False
                self._phone_state["talk_on"] = False
                await self._broadcast_desktop({"type": "phone_update", "phone": dict(self._phone_state)})
        return ws

    async def _handle_phone_message(self, ws: web.WebSocketResponse, data: dict[str, Any]) -> None:
        mtype = data.get("type", "")
        self._phone_state["last_seen"] = time.time()

        if mtype == "phone_ping":
            await ws.send_str(json.dumps({"type": "phone_pong", "ts": data.get("ts", 0)}))

        elif mtype == "phone_telemetry":
            for key in (
                "stream_mode",
                "ping_ms",
                "network_type",
                "downlink_mbps",
                "battery_pct",
                "charging",
                "flash_supported",
                "flash_on",
                "mic_on",
                "ble_robot_connected",
            ):
                if key in data:
                    self._phone_state[key] = data[key]
            await self._broadcast_desktop({"type": "phone_update", "phone": dict(self._phone_state)})

        elif mtype == "ble_cmd":
            await self._send_to_phone({"type": "ble_cmd", "cmd": str(data.get("cmd", ""))})

        elif mtype == "webrtc_signal":
            await self._broadcast_desktop({"type": "webrtc_signal", "signal": data.get("signal")})

        elif mtype == "robot_telemetry":
            await self._broadcast_desktop({"type": "robot_telemetry", "robot": data.get("robot", {})})

        elif mtype == "ws_frame":
            # Automatic fallback stream if WebRTC fails on strict cellular NAT
            await self._broadcast_desktop({"type": "ws_frame", "jpg": data.get("jpg", "")})

        elif mtype == "phone_pcm":
            # Fallback phone microphone audio over WebSocket when WebRTC is unavailable
            await self._broadcast_desktop(
                {
                    "type": "phone_pcm",
                    "sr": int(data.get("sr", 16000)),
                    "pcm": data.get("pcm", ""),
                }
            )
