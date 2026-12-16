"""Depth Anything V2 (ONNX) + 3D GLB Mesh & PLY Point Cloud Generator for BOND."""
from __future__ import annotations

import io
import json
import math
import struct
import threading
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from bond.paths import MODELS_DIR as DEFAULT_MODELS_DIR

MODELS_DIR = DEFAULT_MODELS_DIR
MODEL_FILENAME = "depth_anything_v2_small.onnx"
MODEL_URL = "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx"

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 3, 1, 1)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 3, 1, 1)

_session_lock = threading.Lock()
_ort_session: Any | None = None
_input_name: str = "pixel_values"


def get_model_path() -> Path:
    return MODELS_DIR / MODEL_FILENAME


def ensure_depth_model() -> Path:
    """Download Depth Anything V2 Small ONNX (~98 MB) once into models/ if missing."""
    path = get_model_path()
    if path.exists() and path.stat().st_size > 10_000_000:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".onnx.tmp")
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "BondRobot/1.0"})
    with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as out:
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
    tmp.replace(path)
    return path


def _get_session() -> tuple[Any, str]:
    global _ort_session, _input_name
    with _session_lock:
        if _ort_session is not None:
            return _ort_session, _input_name
        import onnxruntime as ort

        model_path = ensure_depth_model()
        providers = [p for p in ("DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider") if p in ort.get_available_providers()]
        if not providers:
            providers = ["CPUExecutionProvider"]
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        _ort_session = ort.InferenceSession(str(model_path), sess_options=opts, providers=providers)
        _input_name = _ort_session.get_inputs()[0].name
        return _ort_session, _input_name


def _infer_single_tile(rgb_img: Image.Image, session: Any, input_name: str) -> np.ndarray:
    """Run Depth Anything V2 ONNX on a single PIL RGB image and return float32 depth (H, W)."""
    orig_w, orig_h = rgb_img.size
    # Depth Anything V2 ViT patch size is 14 -> 518 = 37 * 14
    in_size = 518
    resized = rgb_img.resize((in_size, in_size), Image.Resampling.BICUBIC)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    chw = np.transpose(arr, (2, 0, 1))[None, ...]
    inp = (chw - _IMAGENET_MEAN) / _IMAGENET_STD

    out = session.run(None, {input_name: inp})[0]
    depth = np.squeeze(out).astype(np.float32)
    # Resize smoothly back to original tile size
    d_min, d_max = float(depth.min()), float(depth.max())
    if d_max - d_min < 1e-6:
        norm = np.zeros_like(depth)
    else:
        norm = (depth - d_min) / (d_max - d_min)

    pil_d = Image.fromarray(norm.astype(np.float32))
    pil_d = pil_d.resize((orig_w, orig_h), Image.Resampling.BICUBIC)
    return np.clip(np.asarray(pil_d, dtype=np.float32), 0.0, 1.0)


def predict_depth_map(rgb_img: Image.Image) -> np.ndarray:
    """Predict normalized [0..1] depth map (1 = closest, 0 = farthest).

    Automatically uses horizontal overlapping tiles for wide 360° panoramas so indoor
    objects keep crisp detail across all 360 degrees.
    """
    session, input_name = _get_session()
    w, h = rgb_img.size
    aspect = w / max(1.0, float(h))

    if aspect < 2.2:
        return _infer_single_tile(rgb_img, session, input_name)

    # Wide 360° panorama: 3 overlapping horizontal tiles with cosine feather blending
    tile_w = int(round(w * 0.45))
    starts = [0, int(round((w - tile_w) * 0.5)), w - tile_w]
    accum = np.zeros((h, w), dtype=np.float32)
    weights = np.zeros((h, w), dtype=np.float32)

    # Smooth cosine horizontal weight curve for each tile
    x_lin = np.linspace(0.0, 1.0, tile_w, dtype=np.float32)
    w_curve = 0.05 + 0.95 * (0.5 - 0.5 * np.cos(2.0 * math.pi * x_lin))

    for sx in starts:
        ex = sx + tile_w
        tile_img = rgb_img.crop((sx, 0, ex, h))
        d_tile = _infer_single_tile(tile_img, session, input_name)
        accum[:, sx:ex] += d_tile * w_curve[None, :]
        weights[:, sx:ex] += w_curve[None, :]

    blended = accum / np.maximum(weights, 1e-5)
    lo, hi = float(np.percentile(blended, 2)), float(np.percentile(blended, 98))
    if hi - lo < 1e-6:
        return np.clip(blended, 0.0, 1.0)
    return np.clip((blended - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


def _pad4(data: bytes, pad_byte: bytes = b"\x00") -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + pad_byte * (4 - rem)


def export_glb_and_ply(
    rgb_img: Image.Image,
    depth_norm: np.ndarray,
    glb_path: Path,
    ply_path: Path,
    is_panorama: bool,
    r_min: float = 1.2,
    r_max: float = 5.2,
) -> tuple[Path, Path]:
    """Generate a textured 3D binary glTF (.glb) mesh AND colored binary .ply point cloud."""
    cols = 180 if is_panorama else 120
    rows = 72 if is_panorama else 80

    # Sample depth & RGB cleanly onto mesh grid
    d_grid = np.clip(
        np.asarray(
            Image.fromarray(np.clip(depth_norm, 0.0, 1.0).astype(np.float32)).resize(
                (cols, rows), Image.Resampling.BILINEAR
            ),
            dtype=np.float32,
        ),
        0.0,
        1.0,
    )

    rgb_grid = np.asarray(rgb_img.resize((cols, rows), Image.Resampling.BILINEAR), dtype=np.uint8)

    # Radial distance: high depth_norm (1.0) = close object (r_min), low depth_norm (0.0) = far wall (r_max)
    radius = r_min + (1.0 - d_grid) * (r_max - r_min)

    u_vals = np.linspace(0.0, 1.0, cols, dtype=np.float32)
    v_vals = np.linspace(0.0, 1.0, rows, dtype=np.float32)
    uu, vv = np.meshgrid(u_vals, v_vals)

    if is_panorama:
        # 360° cylindrical/spherical room surrounding the user at (0, 0, 0)
        az = uu * (2.0 * math.pi)
        vfov = math.radians(68.0)
        el = (0.5 - vv) * vfov
        horiz_r = radius * np.cos(el)
        xx = horiz_r * np.sin(az)
        yy = radius * np.sin(el)
        zz = -horiz_r * np.cos(az)
    else:
        # Curved 3D recon frustum in front of camera
        hfov = math.radians(66.0)
        vfov = math.radians(46.0)
        az = (uu - 0.5) * hfov
        el = (0.5 - vv) * vfov
        horiz_r = radius * np.cos(el)
        xx = horiz_r * np.sin(az)
        yy = radius * np.sin(el)
        zz = -horiz_r * np.cos(az)

    positions = np.stack([xx, yy, zz], axis=-1).reshape(-1, 3).astype(np.float32)
    uvs = np.stack([uu, vv], axis=-1).reshape(-1, 2).astype(np.float32)
    colors = rgb_grid.reshape(-1, 3).astype(np.uint8)

    # 1. Export Binary Little-Endian PLY Point Cloud
    ply_path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"element vertex {len(positions)}\n"
        "property float x\n"
        "property float y\n"
        "property float z\n"
        "property uchar red\n"
        "property uchar green\n"
        "property uchar blue\n"
        "end_header\n"
    ).encode("ascii")

    ply_dtype = np.dtype(
        [("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("r", "u1"), ("g", "u1"), ("b", "u1")]
    )
    ply_arr = np.empty(len(positions), dtype=ply_dtype)
    ply_arr["x"] = positions[:, 0]
    ply_arr["y"] = positions[:, 1]
    ply_arr["z"] = positions[:, 2]
    ply_arr["r"] = colors[:, 0]
    ply_arr["g"] = colors[:, 1]
    ply_arr["b"] = colors[:, 2]
    ply_path.write_bytes(header + ply_arr.tobytes())

    # 2. Build Triangle Indices (inward-facing for room viewing)
    r_idx = np.arange(rows - 1, dtype=np.uint32)
    c_idx = np.arange(cols - 1, dtype=np.uint32)
    rr, cc = np.meshgrid(r_idx, c_idx, indexing="ij")
    v0 = rr * cols + cc
    v1 = v0 + 1
    v2 = v0 + cols
    v3 = v2 + 1
    tri1 = np.stack([v0, v1, v2], axis=-1)
    tri2 = np.stack([v1, v3, v2], axis=-1)
    indices = np.concatenate([tri1.reshape(-1, 3), tri2.reshape(-1, 3)], axis=0).reshape(-1).astype(np.uint32)

    # 3. Embed crisp JPEG texture inside Binary glTF 2.0 (.glb)
    tex_buf = io.BytesIO()
    tex_img = rgb_img.copy()
    tex_img.thumbnail((2048, 1024), Image.Resampling.LANCZOS)
    tex_img.save(tex_buf, format="JPEG", quality=85)
    img_bytes = tex_buf.getvalue()

    pos_bytes = positions.tobytes()
    uv_bytes = uvs.tobytes()
    idx_bytes = indices.tobytes()

    b0 = _pad4(pos_bytes)
    b1 = _pad4(uv_bytes)
    b2 = _pad4(idx_bytes)
    b3 = _pad4(img_bytes)
    bin_blob = b0 + b1 + b2 + b3

    off_pos = 0
    off_uv = len(b0)
    off_idx = off_uv + len(b1)
    off_img = off_idx + len(b2)

    p_min = positions.min(axis=0).tolist()
    p_max = positions.max(axis=0).tolist()

    gltf = {
        "asset": {"version": "2.0", "generator": "BOND Depth-Anything-V2 3D Engine"},
        "extensionsUsed": ["KHR_materials_unlit"],
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "BondRoom3D"}],
        "materials": [
            {
                "name": "BondRoomMat",
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorTexture": {"index": 0},
                    "metallicFactor": 0.0,
                    "roughnessFactor": 1.0,
                },
                "extensions": {"KHR_materials_unlit": {}},
            }
        ],
        "textures": [{"sampler": 0, "source": 0}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 33071}],
        "images": [{"bufferView": 3, "mimeType": "image/jpeg"}],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "TEXCOORD_0": 1},
                        "indices": 2,
                        "material": 0,
                    }
                ]
            }
        ],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": off_pos, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": off_uv, "byteLength": len(uv_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": off_idx, "byteLength": len(idx_bytes), "target": 34963},
            {"buffer": 0, "byteOffset": off_img, "byteLength": len(img_bytes)},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(positions),
                "type": "VEC3",
                "min": p_min,
                "max": p_max,
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": len(uvs),
                "type": "VEC2",
            },
            {
                "bufferView": 2,
                "componentType": 5125,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
    }

    json_bytes = _pad4(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" ")
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    glb_header = struct.pack("<III", 0x46546C67, 2, total_len)
    json_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    bin_chunk = struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob

    glb_path.parent.mkdir(parents=True, exist_ok=True)
    glb_path.write_bytes(glb_header + json_chunk + bin_chunk)
    return glb_path, ply_path


def generate_depth_and_3d(
    source_image: Path,
    output_dir: Path | None = None,
    is_panorama: bool | None = None,
) -> dict[str, Path | bool]:
    """Run Depth Anything V2 on source_image and output depth_map.png, oda_3d.glb, oda_nokta_bulutu.ply."""
    if not source_image.exists():
        raise FileNotFoundError(f"Görüntü bulunamadı: {source_image}")

    out_dir = output_dir or source_image.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    rgb_img = Image.open(source_image).convert("RGB")
    if is_panorama is None:
        is_panorama = ("panorama" in source_image.name.lower()) or ((rgb_img.width / max(1, rgb_img.height)) >= 2.2)

    depth_norm = predict_depth_map(rgb_img)

    stem = "360" if is_panorama else source_image.stem
    depth_path = out_dir / f"depth_{stem}.png"
    glb_path = out_dir / f"oda_3d_{stem}.glb"
    ply_path = out_dir / f"oda_nokta_bulutu_{stem}.ply"

    depth_u8 = (np.clip(depth_norm, 0.0, 1.0) * 255.0).astype(np.uint8)
    Image.fromarray(depth_u8, mode="L").save(depth_path, format="PNG")

    export_glb_and_ply(rgb_img, depth_norm, glb_path, ply_path, is_panorama=is_panorama)
    return {
        "depth_path": depth_path,
        "glb_path": glb_path,
        "ply_path": ply_path,
        "is_panorama": is_panorama,
    }
