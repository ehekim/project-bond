"""Runtime path resolution — works identically in dev Python and standalone PyInstaller Bond.exe."""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """Read-only bundled assets directory (bond/ui/index.html, phone.html, bond.ico)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def get_app_dir() -> Path:
    """Writable user data directory next to Bond.exe (photos/, sounds/)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


BUNDLE_DIR = get_bundle_dir()
APP_DIR = get_app_dir()
UI_DIR = BUNDLE_DIR / "bond" / "ui"
PHOTOS_DIR = APP_DIR / "photos"
SOUNDS_DIR = APP_DIR / "sounds"
VIDEOS_DIR = APP_DIR / "videos"
MODELS_DIR = APP_DIR / "models"
CONFIG_FILE = APP_DIR / "bond_config.json"
