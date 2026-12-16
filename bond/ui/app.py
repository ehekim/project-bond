"""BOND — PyWebView (Edge WebView2) Native Desktop Application (Single-Instance & Crash-Proof)."""
from __future__ import annotations

import asyncio
import logging
from logging.handlers import RotatingFileHandler
import sys
import threading
import time
import urllib.request
import webbrowser

from aiohttp import web

from bond.paths import APP_DIR
from bond.server import BondServer


def _setup_logging() -> None:
    try:
        log_path = APP_DIR / "bond.log"
        handler = RotatingFileHandler(log_path, maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        handler.setFormatter(formatter)
        root = logging.getLogger("bond")
        root.setLevel(logging.INFO)
        if not root.handlers:
            root.addHandler(handler)
    except Exception:
        pass


def _is_bond_server_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.2) as resp:
            return resp.status == 200
    except Exception:
        return False


class _BackgroundServer:
    """Runs aiohttp BondServer cleanly inside a daemon thread with proper error propagation."""

    def __init__(self, port: int = 8765, enable_tunnel: bool = False) -> None:
        self.port = port
        self.server = BondServer(port=port, enable_tunnel=enable_tunnel)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._ready = threading.Event()
        self._start_err: BaseException | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="bond-http-server", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=8.0):
            raise RuntimeError("Bond sunucusu zamanında başlatılamadı.")
        if self._start_err is not None:
            raise RuntimeError(f"Bond sunucusu başlatılamadı: {self._start_err}") from self._start_err

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._start_async())
        except BaseException as exc:
            self._start_err = exc
            self._ready.set()
            self._loop.close()
            return
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            if self._runner is not None:
                try:
                    self._loop.run_until_complete(self._runner.cleanup())
                except Exception:
                    pass
            self._loop.close()

    async def _start_async(self) -> None:
        app = self.server.create_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", self.port, reuse_address=True)
        await site.start()

    def stop(self) -> None:
        try:
            self.server.tunnel.stop()
        except Exception:
            pass
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)


def launch_desktop(port: int = 8765, browser_only: bool = False, enable_tunnel: bool = False) -> int:
    _setup_logging()
    url = f"http://127.0.0.1:{port}/"

    # If a healthy Bond server is already listening on this port (e.g. double-click), reuse it cleanly!
    bg: _BackgroundServer | None = None
    if not _is_bond_server_alive(port):
        bg = _BackgroundServer(port=port, enable_tunnel=enable_tunnel)
        bg.start()

    if browser_only:
        print(f"BOND sunucusu açık: {url}")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            if bg is not None:
                bg.stop()
        return 0

    try:
        import webview

        webview.create_window(
            title="BOND // 007 RECON TERMINAL",
            url=url,
            width=1280,
            height=800,
            min_size=(1020, 660),
            background_color="#050506",
            resizable=True,
        )
        webview.start(gui="edgechromium", private_mode=False)
    finally:
        if bg is not None:
            bg.stop()
    return 0


def main() -> int:
    browser_only = "--browser" in sys.argv
    enable_tunnel = "--tunnel" in sys.argv
    return launch_desktop(port=8765, browser_only=browser_only, enable_tunnel=enable_tunnel)


if __name__ == "__main__":
    raise SystemExit(main())
