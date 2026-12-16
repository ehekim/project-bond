"""Self-Healing Public HTTPS Tunnel Manager for BOND (Zero-Config, Live-Verified, Zero-Zombie)."""
from __future__ import annotations

import atexit
import ctypes
import io
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from typing import Any, Callable

import segno

from bond.paths import APP_DIR, CONFIG_FILE

log = logging.getLogger("bond.tunnel")
_URL_RE = re.compile(r"(https://[a-zA-Z0-9.-]+\.(?:trycloudflare\.com|lhr\.life))")
DISCOVERY_UDP_PORT = 48765


# ----------------------------------------------------------------------
# Windows Job Object: OS kernel kills child ssh/cloudflared automatically
# even if Bond.exe is force-terminated — ZERO orphan processes ever!
# ----------------------------------------------------------------------
_win_job_handle: int | None = None


def _attach_to_kill_on_close_job(pid: int) -> None:
    if os.name != "nt" or pid <= 0:
        return
    global _win_job_handle
    try:
        kernel32 = ctypes.windll.kernel32
        if _win_job_handle is None:
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [(f"f{i}", ctypes.c_uint64) for i in range(6)]

            class _BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class _EXTENDED_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = _EXTENDED_LIMIT()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            # JobObjectExtendedLimitInformation = 9
            kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            _win_job_handle = job

        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        hproc = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if hproc:
            try:
                kernel32.AssignProcessToJobObject(_win_job_handle, hproc)
            finally:
                kernel32.CloseHandle(hproc)
    except Exception:
        pass


def detect_tailscale_info(local_port: int = 8765) -> dict[str, Any]:
    """Detect whether Tailscale is installed & online and check MagicDNS permanent HTTPS address."""
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return {"installed": False, "online": False, "hostname": "", "permanent_url": ""}
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            [ts_bin, "status", "--json"],
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            creationflags=creation_flags,
        )
        data = json.loads(out.decode("utf-8", errors="ignore"))
        self_node = data.get("Self") or {}
        dns_name = str(self_node.get("DNSName") or "").rstrip(".")
        online = bool(self_node.get("Online", False))
        perm_url = f"https://{dns_name}/phone" if dns_name else ""
        return {
            "installed": True,
            "online": online,
            "hostname": dns_name,
            "permanent_url": perm_url,
        }
    except Exception:
        return {"installed": True, "online": False, "hostname": "", "permanent_url": ""}


def enable_tailscale_serve(local_port: int = 8765) -> tuple[bool, str]:
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return False, "Tailscale yüklü değil. Ücretsiz kurmak için: tailscale.com/download"
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        res = subprocess.run(
            [ts_bin, "serve", "--bg", str(local_port)],
            capture_output=True,
            text=True,
            timeout=10.0,
            creationflags=creation_flags,
        )
        info = detect_tailscale_info(local_port)
        if res.returncode == 0 and info["permanent_url"]:
            return True, info["permanent_url"]
        err = (res.stderr or res.stdout or "Tailscale Serve açılamadı.").strip()
        return False, err[:240]
    except Exception as exc:
        return False, f"Tailscale Serve başlatılamadı: {exc}"


def load_saved_permanent_url() -> str:
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return str(data.get("permanent_url", "")).strip()
    except Exception:
        pass
    return ""


def save_permanent_url(url: str) -> str:
    clean = url.strip()
    if clean and not clean.startswith(("http://", "https://")):
        clean = "https://" + clean
    if clean and not clean.endswith("/phone") and "/phone?" not in clean:
        clean = clean.rstrip("/") + "/phone"
    try:
        data: dict[str, Any] = {}
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        data["permanent_url"] = clean
        CONFIG_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return clean


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def make_qr_svg(url: str) -> str:
    if not url:
        return ""
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=5, border=3, dark="#050506", light="#FFFFFF")
    return buf.getvalue().decode("utf-8")


class TunnelManager:
    """Self-healing HTTPS tunnel manager:
    - Live-verifies HTTP 200 before exposing QR code (never serves dead links!)
    - Automatically switches localhost.run <-> cloudflared (HTTP/2) if blocked
    - Periodically health-checks active tunnel and auto-recovers on Wi-Fi switch or drop
    - Clean thread join on restart() and Windows Job Object cleanup on exit
    """

    def __init__(self, local_port: int = 8765, on_change: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._port = local_port
        self._on_change = on_change
        self._proc: subprocess.Popen[str] | None = None
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._op_lock = threading.Lock()
        self._state_lock = threading.Lock()

        self._provider = "none"
        self._status = "idle"
        self._public_url = ""
        self._phone_url = ""
        self._qr_svg = ""
        self._error = ""

        # Cache Tailscale probe briefly so get_info() never stalls HTTP responses
        self._ts_cache: dict[str, Any] = {"installed": False, "online": False, "hostname": "", "permanent_url": ""}
        self._ts_cache_ts: float = 0.0
        self._beacon_thread: threading.Thread | None = None

        atexit.register(self._atexit_cleanup)

    def _start_udp_beacon(self) -> None:
        if self._beacon_thread and self._beacon_thread.is_alive():
            return
        self._beacon_thread = threading.Thread(target=self._beacon_loop, name="bond-udp-beacon", daemon=True)
        self._beacon_thread.start()

    def _beacon_loop(self) -> None:
        """Broadcast live verified HTTPS URL every 1s over LAN/hotspot UDP so Bond.apk connects with ZERO QR!"""
        sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(0.5)
        except Exception:
            return
        try:
            while not self._stop_ev.is_set():
                with self._state_lock:
                    status = self._status
                    phone_url = self._phone_url
                if status == "online" and phone_url.startswith("https://"):
                    payload = json.dumps({"bond_url": phone_url}, ensure_ascii=False).encode("utf-8")
                    targets = {"255.255.255.255"}
                    lan_ip = get_lan_ip()
                    parts = lan_ip.split(".")
                    if len(parts) == 4 and lan_ip != "127.0.0.1":
                        prefix = ".".join(parts[:3])
                        targets.add(f"{prefix}.255")
                        targets.add(f"{prefix}.1")  # Android mobile hotspot gateway (the phone itself!)
                    for dst in targets:
                        try:
                            sock.sendto(payload, (dst, DISCOVERY_UDP_PORT))
                        except Exception:
                            pass
                self._stop_ev.wait(1.0)
        finally:
            try:
                sock.close()
            except Exception:
                pass

    def _atexit_cleanup(self) -> None:
        try:
            self._stop_ev.set()
            self._kill_proc(self._proc)
        except Exception:
            pass

    def _get_tailscale_cached(self) -> dict[str, Any]:
        now = time.monotonic()
        if now - self._ts_cache_ts > 15.0:
            self._ts_cache = detect_tailscale_info(self._port)
            self._ts_cache_ts = now
        return dict(self._ts_cache)

    def get_info(self) -> dict[str, Any]:
        ts = self._get_tailscale_cached()
        saved_perm = load_saved_permanent_url()
        perm_url = saved_perm or (ts["permanent_url"] if ts.get("online") else "")
        lan_ip = get_lan_ip()
        lan_phone_url = f"http://{lan_ip}:{self._port}/phone"

        with self._state_lock:
            status = "online" if perm_url else self._status
            provider = "permanent" if perm_url else self._provider
            public_url = self._public_url
            temp_url = self._phone_url
            error = self._error
            qr_svg = self._qr_svg

        if perm_url:
            active_url = perm_url
            qr_out = make_qr_svg(perm_url)
        elif temp_url and status == "online":
            active_url = temp_url
            qr_out = qr_svg or make_qr_svg(temp_url)
        elif status in ("starting", "connecting", "verifying"):
            active_url = ""
            qr_out = ""
        else:
            active_url = lan_phone_url
            qr_out = make_qr_svg(lan_phone_url)

        return {
            "provider": provider,
            "status": status,
            "public_url": public_url,
            "phone_url": active_url,
            "temp_phone_url": temp_url,
            "permanent_url": perm_url,
            "tailscale": ts,
            "lan_phone_url": lan_phone_url,
            "qr_svg": qr_out,
            "error": error,
        }

    def start(self) -> None:
        with self._op_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._set_state(
                status="starting",
                public_url="",
                phone_url="",
                qr_svg="",
                error="",
            )
            self._thread = threading.Thread(target=self._run, name="bond-tunnel", daemon=True)
            self._thread.start()
            self._start_udp_beacon()

    def stop(self) -> None:
        with self._op_lock:
            self._stop_ev.set()
            proc = self._proc
            self._proc = None
            self._kill_proc(proc)
            th = self._thread
            self._thread = None
        # Join outside lock so _run exits cleanly BEFORE any subsequent start()!
        if th is not None and th is not threading.current_thread():
            th.join(timeout=3.0)
        self._set_state(
            status="stopped",
            public_url="",
            phone_url="",
            qr_svg="",
            error="",
        )

    def restart(self) -> None:
        self.stop()
        self.start()

    def _set_state(self, **kwargs: Any) -> None:
        with self._state_lock:
            for k, v in kwargs.items():
                setattr(self, f"_{k}", v)
        if self._on_change:
            try:
                self._on_change(self.get_info())
            except Exception:
                pass

    def _build_candidates(self) -> list[tuple[str, list[str], float, float]]:
        candidates: list[tuple[str, list[str], float, float]] = []
        ssh = shutil.which("ssh")
        if ssh:
            candidates.append(
                (
                    "localhost.run",
                    [
                        ssh,
                        "-o",
                        "StrictHostKeyChecking=no",
                        "-o",
                        "UserKnownHostsFile=NUL" if os.name == "nt" else "/dev/null",
                        "-o",
                        "ConnectTimeout=6",
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "ServerAliveInterval=15",
                        "-o",
                        "ServerAliveCountMax=3",
                        "-o",
                        "ExitOnForwardFailure=yes",
                        "-T",
                        "-R",
                        f"80:127.0.0.1:{self._port}",
                        "nokey@localhost.run",
                    ],
                    10.0,
                    8.0,
                )
            )

        local_cf = APP_DIR / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
        cf = str(local_cf) if local_cf.exists() else shutil.which("cloudflared")
        if cf:
            candidates.append(
                (
                    "cloudflared",
                    [
                        cf,
                        "tunnel",
                        "--protocol",
                        "http2",
                        "--no-autoupdate",
                        "--url",
                        f"http://127.0.0.1:{self._port}",
                    ],
                    14.0,
                    22.0,
                )
            )
        return candidates

    def _probe_url_once(self, base_url: str, timeout_s: float = 4.5) -> bool:
        try:
            req = urllib.request.Request(
                f"{base_url}/api/version",
                headers={"User-Agent": "BondHealth/2.1", "Cache-Control": "no-cache"},
            )
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return 200 <= resp.status < 400
        except Exception:
            return False

    def _probe_url_live(self, base_url: str, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and not self._stop_ev.is_set():
            if self._probe_url_once(base_url, timeout_s=4.0):
                return True
            self._stop_ev.wait(1.0)
        return False

    def _kill_proc(self, proc: subprocess.Popen[str] | None) -> None:
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _run(self) -> None:
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        backoff = 2.0

        while not self._stop_ev.is_set():
            candidates = self._build_candidates()
            if not candidates:
                self._set_state(
                    provider="lan_only",
                    status="lan_only",
                    public_url="",
                    phone_url="",
                    qr_svg="",
                    error="cloudflared veya ssh bulunamadı (sadece yerel ağ aktif).",
                )
                return

            connected_this_round = False
            last_error = "İnternet tüneli kurulamadı, yeniden deneniyor..."

            for provider, cmd, url_timeout_s, verify_timeout_s in candidates:
                if self._stop_ev.is_set():
                    return

                self._set_state(
                    provider=provider,
                    status="connecting",
                    public_url="",
                    phone_url="",
                    qr_svg="",
                    error="",
                )
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="ignore",
                        bufsize=1,
                        creationflags=creation_flags,
                    )
                    _attach_to_kill_on_close_job(proc.pid)
                    self._proc = proc
                except Exception as exc:
                    last_error = str(exc)
                    log.warning("Tunnel spawn failed (%s): %s", provider, exc)
                    continue

                assert proc.stdout is not None
                url_holder: dict[str, str] = {"base_url": ""}
                url_ev = threading.Event()

                def _reader(p: subprocess.Popen[str]) -> None:
                    assert p.stdout is not None
                    try:
                        for raw_line in p.stdout:
                            if self._stop_ev.is_set():
                                break
                            line = raw_line.strip()
                            if not line:
                                continue
                            if not url_holder["base_url"]:
                                m = _URL_RE.search(line)
                                if m:
                                    url_holder["base_url"] = m.group(1).rstrip("/")
                                    url_ev.set()
                    except Exception:
                        pass

                threading.Thread(target=_reader, args=(proc,), daemon=True).start()

                got_url = url_ev.wait(timeout=url_timeout_s)
                base_url = url_holder["base_url"]
                if not got_url or not base_url or self._stop_ev.is_set():
                    last_error = f"{provider} yanıt vermedi."
                    self._kill_proc(proc)
                    if self._proc is proc:
                        self._proc = None
                    continue

                self._set_state(provider=provider, status="verifying", error="")
                if not self._probe_url_live(base_url, timeout_s=verify_timeout_s):
                    last_error = f"{provider} doğrulanamadı, yedek tünele geçiliyor..."
                    self._kill_proc(proc)
                    if self._proc is proc:
                        self._proc = None
                    continue

                # LIVE 200 OK VERIFIED!
                connected_this_round = True
                backoff = 2.0
                phone_url = f"{base_url}/phone"
                self._set_state(
                    provider=provider,
                    status="online",
                    public_url=base_url,
                    phone_url=phone_url,
                    qr_svg=make_qr_svg(phone_url),
                    error="",
                )
                log.info("Tunnel ONLINE (%s): %s", provider, phone_url)

                # Live health-monitor loop: detect silent drops or Wi-Fi/hotspot switches!
                last_check = time.monotonic()
                consecutive_fails = 0
                while not self._stop_ev.is_set() and proc.poll() is None:
                    self._stop_ev.wait(1.0)
                    if self._stop_ev.is_set():
                        break
                    now = time.monotonic()
                    if now - last_check >= 25.0:
                        last_check = now
                        if self._probe_url_once(base_url, timeout_s=5.0):
                            consecutive_fails = 0
                        else:
                            consecutive_fails += 1
                            log.warning("Tunnel health probe missed (%d/2) for %s", consecutive_fails, base_url)
                            if consecutive_fails >= 2:
                                break

                if self._stop_ev.is_set():
                    self._kill_proc(proc)
                    return

                # Tunnel died or failed health check -> clean up & self-heal automatically!
                self._kill_proc(proc)
                if self._proc is proc:
                    self._proc = None
                self._set_state(
                    status="connecting",
                    public_url="",
                    phone_url="",
                    qr_svg="",
                    error=f"{provider} yenileniyor...",
                )
                break  # Re-enter outer loop to restart cleanly from best provider!

            if not connected_this_round and not self._stop_ev.is_set():
                self._set_state(
                    status="error",
                    public_url="",
                    phone_url="",
                    qr_svg="",
                    error=last_error,
                )
                self._stop_ev.wait(backoff)
                backoff = min(12.0, backoff * 1.5)
