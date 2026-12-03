"""Pure-Python Asteria Tracker vector logo rasterizer (PNG & ICO).

Renders the custom Asteria split-"A" monogram + cobalt 4-pointed star vector
mark on a clean transparent background at any icon resolution with supersampled
anti-aliasing and no Pillow dependency.

ICO files follow the official Windows specification: uncompressed 32-bit BGRA
DIB/BMP frames for sizes <= 128 px (ensuring full compatibility with Win32,
Windows Shell/Taskbar, and .NET System.Drawing.Icon) and PNG for 256 px.
"""

from __future__ import annotations

import functools
import math
import re
import struct
import zlib
from pathlib import Path

# Mathematically symmetric 512x512 vector geometry derived directly from the
# official Asteria Tracker brand emblem.
LOGO_MONOGRAM_PATHS: tuple[str, ...] = (
    # Left leg of the split "A" monogram
    "M 256 71.4 L 290.1 134.4 L 157.2 379.8 L 77.7 400.7 Z",
    # Right leg of the split "A" monogram
    "M 305.2 162.3 L 434.3 400.7 L 354.8 379.8 L 271.1 225.3 Z",
)

LOGO_STAR_PATHS: tuple[str, ...] = (
    # Cobalt 4-pointed star nestled at the base of the "A"
    (
        "M 256 319.1 L 277.7 358.1 L 316.7 379.8 L 277.7 401.5 "
        "L 256 440.5 L 234.3 401.5 L 195.3 379.8 L 234.3 358.1 Z"
    ),
)

LOGO_PATHS: tuple[str, ...] = LOGO_MONOGRAM_PATHS + LOGO_STAR_PATHS

DEFAULT_ICO_SIZES: tuple[int, ...] = (256, 128, 64, 48, 32, 24, 16)

_TOKEN_RE = re.compile(r"[MLCzmlcz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?")
# Matches the tight viewBox="56 56 400 400" used across asteria-mark.svg & UI
_LOGO_VIEWBOX_ORIGIN = 56.0
_LOGO_VIEWBOX_SIZE = 400.0


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = _clamp(t)
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _flatten_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    steps: int = 10,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for k in range(1, steps + 1):
        t = k / steps
        mt = 1.0 - t
        mt2 = mt * mt
        t2 = t * t
        x = (mt2 * mt) * p0[0] + 3.0 * mt2 * t * p1[0] + 3.0 * mt * t2 * p2[0] + (t2 * t) * p3[0]
        y = (mt2 * mt) * p0[1] + 3.0 * mt2 * t * p1[1] + 3.0 * mt * t2 * p2[1] + (t2 * t) * p3[1]
        pts.append((x, y))
    return pts


def _parse_svg_path_edges(d: str) -> list[tuple[float, float, float, float]]:
    tokens = _TOKEN_RE.findall(d)
    edges: list[tuple[float, float, float, float]] = []
    idx = 0
    cmd = ""
    cx = cy = 0.0
    sx = sy = 0.0
    subpath: list[tuple[float, float]] = []

    def flush_subpath() -> None:
        if len(subpath) < 2:
            return
        if subpath[-1] != subpath[0]:
            subpath.append(subpath[0])
        for a, b in zip(subpath, subpath[1:]):
            if a[1] != b[1]:
                edges.append((a[0], a[1], b[0], b[1]))

    while idx < len(tokens):
        tok = tokens[idx]
        if tok in ("M", "L", "C", "z", "Z"):
            cmd = tok
            idx += 1
            if cmd in ("z", "Z"):
                flush_subpath()
                subpath = []
                cx, cy = sx, sy
            continue

        if cmd == "M":
            cx, cy = float(tokens[idx]), float(tokens[idx + 1])
            idx += 2
            flush_subpath()
            sx, sy = cx, cy
            subpath = [(cx, cy)]
            cmd = "L"
        elif cmd == "L":
            cx, cy = float(tokens[idx]), float(tokens[idx + 1])
            idx += 2
            subpath.append((cx, cy))
        elif cmd == "C":
            p1 = (float(tokens[idx]), float(tokens[idx + 1]))
            p2 = (float(tokens[idx + 2]), float(tokens[idx + 3]))
            p3 = (float(tokens[idx + 4]), float(tokens[idx + 5]))
            idx += 6
            subpath.extend(_flatten_cubic((cx, cy), p1, p2, p3, steps=10))
            cx, cy = p3
        else:
            idx += 1

    flush_subpath()
    return edges


@functools.lru_cache(maxsize=4)
def _edges_for_paths(paths: tuple[str, ...]) -> tuple[tuple[float, float, float, float], ...]:
    all_edges: list[tuple[float, float, float, float]] = []
    for d in paths:
        all_edges.extend(_parse_svg_path_edges(d))
    return tuple(all_edges)


def _rasterize_paths_coverage(
    paths: tuple[str, ...],
    size: int,
    ss: int = 4,
) -> list[float]:
    """Supersampled even-odd scanline coverage for a group of SVG paths in the tight mark viewBox."""
    edges = _edges_for_paths(paths)
    sub_n = size * ss
    cov = [0] * (size * size)
    inv_vb = sub_n / _LOGO_VIEWBOX_SIZE

    for sy_i in range(sub_n):
        svg_y = _LOGO_VIEWBOX_ORIGIN + (sy_i + 0.5) / sub_n * _LOGO_VIEWBOX_SIZE
        py = sy_i // ss
        row_offset = py * size

        xs: list[float] = []
        for x0, y0, x1, y1 in edges:
            if (y0 <= svg_y < y1) or (y1 <= svg_y < y0):
                t = (svg_y - y0) / (y1 - y0)
                xs.append(x0 + t * (x1 - x0))
        if len(xs) < 2:
            continue
        xs.sort()

        for k in range(0, len(xs) - 1, 2):
            fx0 = (xs[k] - _LOGO_VIEWBOX_ORIGIN) * inv_vb
            fx1 = (xs[k + 1] - _LOGO_VIEWBOX_ORIGIN) * inv_vb
            i0 = max(0, math.ceil(fx0 - 0.5))
            i1 = min(sub_n, math.ceil(fx1 - 0.5))
            for sx_i in range(i0, i1):
                cov[row_offset + (sx_i // ss)] += 1

    inv_samples = 1.0 / (ss * ss)
    return [c * inv_samples for c in cov]


@functools.lru_cache(maxsize=16)
def render_asteria_rgba(size: int) -> bytes:
    """Render an RGBA bitmap of the bare Asteria mark on a transparent background."""
    buf = bytearray(size * size * 4)
    ss = 6 if size <= 64 else 4
    monogram_cov = _rasterize_paths_coverage(LOGO_MONOGRAM_PATHS, size, ss=ss)
    star_cov = _rasterize_paths_coverage(LOGO_STAR_PATHS, size, ss=ss)

    fg_top = (255, 255, 255)
    fg_bot = (242, 245, 252)
    star_top = (106, 151, 255)
    star_bot = (84, 132, 253)

    for y in range(size):
        ty = (y + 0.5) / size
        fc = _lerp_color(fg_top, fg_bot, ty)
        sc = _lerp_color(star_top, star_bot, _clamp((ty - 0.62) / 0.34))
        row_off = y * size
        for x in range(size):
            m_alpha = monogram_cov[row_off + x]
            s_alpha = star_cov[row_off + x]
            total = m_alpha + s_alpha
            if total <= 0.0:
                continue

            wm = m_alpha / total
            ws = s_alpha / total
            r = int(round(fc[0] * wm + sc[0] * ws))
            g = int(round(fc[1] * wm + sc[1] * ws))
            b = int(round(fc[2] * wm + sc[2] * ws))
            a = int(round(_clamp(total) * 255.0))

            idx = (row_off + x) * 4
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = a

    return bytes(buf)


def encode_png(rgba: bytes, width: int, height: int) -> bytes:
    """Encode an RGBA byte buffer into a valid PNG image."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    stride = width * 4
    raw = bytearray()
    for row in range(height):
        raw.append(0)
        start = row * stride
        raw.extend(rgba[start:start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _encode_ico_dib(rgba: bytes, size: int) -> bytes:
    """Encode an RGBA bitmap as a 32-bit BGRA BMP/DIB + 1-bit AND mask for Windows ICO."""
    and_stride = ((size + 31) // 32) * 4
    xor_size = size * size * 4
    and_size = and_stride * size

    header = struct.pack(
        "<IiiHHIIiiII",
        40,                   # biSize (BITMAPINFOHEADER)
        size,                 # biWidth
        size * 2,             # biHeight (XOR + AND masks combined)
        1,                    # biPlanes
        32,                   # biBitCount
        0,                    # biCompression (BI_RGB)
        xor_size + and_size,  # biSizeImage
        0,                    # biXPelsPerMeter
        0,                    # biYPelsPerMeter
        0,                    # biClrUsed
        0,                    # biClrImportant
    )

    xor_data = bytearray(xor_size)
    and_data = bytearray(and_size)

    for row in range(size):
        src_y = size - 1 - row  # BMP/DIB is stored bottom-up
        src_row = src_y * size
        xor_row = row * size
        and_row = row * and_stride
        for x in range(size):
            si = (src_row + x) * 4
            di = (xor_row + x) * 4
            a = rgba[si + 3]
            xor_data[di] = rgba[si + 2]      # B
            xor_data[di + 1] = rgba[si + 1]  # G
            xor_data[di + 2] = rgba[si]      # R
            xor_data[di + 3] = a             # A
            if a == 0:
                and_data[and_row + (x >> 3)] |= 0x80 >> (x & 7)

    return header + bytes(xor_data) + bytes(and_data)


def encode_ico(sizes: tuple[int, ...] = DEFAULT_ICO_SIZES) -> bytes:
    """Encode a multi-resolution Windows .ico (DIB/BMP for <=128px, PNG for 256px)."""
    frames: list[tuple[int, bytes]] = []
    for s in sizes:
        rgba = render_asteria_rgba(s)
        frame = encode_png(rgba, s, s) if s >= 256 else _encode_ico_dib(rgba, s)
        frames.append((s, frame))

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    payload = bytearray()
    for s, data in frames:
        w = 0 if s >= 256 else s
        entries.extend(struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset))
        payload.extend(data)
        offset += len(data)
    return header + bytes(entries) + bytes(payload)


def ensure_assets_icons(assets_dir: Path | str, force: bool = False) -> tuple[Path, Path]:
    """Generate asteria.ico and asteria-icon.png inside `assets_dir` if missing or forced."""
    target = Path(assets_dir)
    ico_path = target / "asteria.ico"
    png_path = target / "asteria-icon.png"

    if not force and ico_path.exists() and png_path.exists():
        return ico_path, png_path

    target.mkdir(parents=True, exist_ok=True)
    if force or not ico_path.exists():
        ico_path.write_bytes(encode_ico(DEFAULT_ICO_SIZES))
    if force or not png_path.exists():
        png_path.write_bytes(encode_png(render_asteria_rgba(256), 256, 256))
    return ico_path, png_path
