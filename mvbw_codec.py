#!/usr/bin/env python3
"""Mondrian Victory Boogie Woogie (MVW) aesthetic text encoder & photo parser.

Encodes short personal texts (birthdays, greetings, quotes, URLs) into a
45-degree Victory Boogie Woogie lozenge poster (SVG + PNG) and decodes them
back from clean PNGs or perspective-distorted camera photos.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
import shutil
import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from mvbw_rs import rs_decode, rs_encode

# --- Protocol & capacity presets ---
@dataclass(frozen=True)
class GridSpec:
    grid_n: int
    band_after: tuple[int, int, int]
    codeword_bytes: int
    rs_nsym: int

    @property
    def frame_bytes(self) -> int:
        return self.codeword_bytes - self.rs_nsym

    @property
    def compact_header(self) -> bool:
        return (self.frame_bytes - 3) <= 63

    @property
    def max_body_bytes(self) -> int:
        return self.frame_bytes - (3 if self.compact_header else 4)


GRID_SPECS: dict[int, GridSpec] = {
    38: GridSpec(grid_n=38, band_after=(9, 18, 28), codeword_bytes=93, rs_nsym=28),
    46: GridSpec(grid_n=46, band_after=(11, 22, 34), codeword_bytes=150, rs_nsym=44),
    54: GridSpec(grid_n=54, band_after=(13, 26, 40), codeword_bytes=210, rs_nsym=60),
}
PRESET_ORDER: tuple[int, ...] = (38, 46, 54)
DIAMOND_MARGIN_INNER = 0.018

# Palette matching Loe Feijs's Color.pde (clean canonical values for camera robustness)
PALETTE: dict[str, tuple[int, int, int]] = {
    "W": (244, 244, 240),  # WHITE
    "R": (225, 22, 16),    # RED
    "B": (28, 62, 152),    # BLUE
    "K": (18, 18, 20),     # BLACK
    "Y": (238, 178, 16),   # YELLOW
    "G": (162, 162, 162),  # GRIS
    "N": (16, 24, 88),     # NAVY
}

# 3-bit symbol -> 2-cell color pair (keeps ~44% White, 25% Red, 25% Blue, 6% Black)
SYMBOL_TO_PAIR: tuple[tuple[str, str], ...] = (
    ("W", "W"),
    ("W", "R"),
    ("R", "W"),
    ("W", "B"),
    ("B", "W"),
    ("W", "K"),
    ("R", "B"),
    ("B", "R"),
)
PAIR_TO_SYMBOL: dict[tuple[str, str], int] = {
    pair: idx for idx, pair in enumerate(SYMBOL_TO_PAIR)
}

# Tip orientation & calibration anchors: (name, cx, cy, size, color_key)
TIP_ANCHORS: tuple[tuple[str, float, float, float, str], ...] = (
    ("TOP", 0.50, 0.088, 0.062, "R"),
    ("RIGHT", 0.912, 0.50, 0.062, "B"),
    ("BOTTOM", 0.50, 0.912, 0.062, "Y"),
    ("LEFT", 0.088, 0.50, 0.062, "K"),
)
WHITE_PADS: tuple[tuple[float, float, float], ...] = (
    (0.50, 0.145, 0.044),
    (0.855, 0.50, 0.044),
    (0.50, 0.855, 0.044),
    (0.145, 0.50, 0.044),
)

TIP_ZONE_CENTERS = [(cx, cy) for _, cx, cy, _, _ in TIP_ANCHORS] + [
    (cx, cy) for cx, cy, _ in WHITE_PADS
]


@dataclass(frozen=True)
class CellRect:
    row: int
    col: int
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def cx(self) -> float:
        return 0.5 * (self.x0 + self.x1)

    @property
    def cy(self) -> float:
        return 0.5 * (self.y0 + self.y1)


@dataclass(frozen=True)
class MVWLayout:
    x_boxes: dict[int, tuple[float, float]]
    y_boxes: dict[int, tuple[float, float]]
    hbands: list[tuple[float, float]]
    vbands: list[tuple[float, float]]
    data_pairs: list[tuple[CellRect, CellRect]]
    extra_cells: list[CellRect]
    edge_cells: list[CellRect]


def in_diamond(x: float, y: float, margin: float = 0.0) -> bool:
    return abs(x - 0.5) + abs(y - 0.5) <= 0.5 - margin


def build_layout(spec: GridSpec) -> MVWLayout:
    """Build deterministic non-uniform Mondrian grid inside the 45-degree lozenge."""
    rng = random.Random(2019)
    grid_n = spec.grid_n
    band_after = spec.band_after

    def make_axis() -> tuple[dict[int, tuple[float, float]], list[tuple[float, float]]]:
        items: list[tuple[str, int, float]] = []
        for i in range(grid_n):
            items.append(("data", i, rng.uniform(0.80, 1.22)))
            if i in band_after:
                items.append(("band", band_after.index(i), 0.52))
        total = sum(w for _, _, w in items)
        pos = 0.0
        boxes: dict[int, tuple[float, float]] = {}
        bands: list[tuple[float, float]] = []
        for kind, idx, w in items:
            nw = w / total
            if kind == "data":
                boxes[idx] = (pos, pos + nw)
            else:
                bands.append((pos, pos + nw))
            pos += nw
        return boxes, bands

    x_boxes, vbands = make_axis()
    y_boxes, hbands = make_axis()

    data_cells: list[CellRect] = []
    edge_cells: list[CellRect] = []

    anchor_boxes = [
        (0.50 - 0.037, 0.088 - 0.037, 0.50 + 0.037, 0.145 + 0.028),
        (0.855 - 0.028, 0.50 - 0.037, 0.912 + 0.037, 0.50 + 0.037),
        (0.50 - 0.037, 0.855 - 0.028, 0.50 + 0.037, 0.912 + 0.037),
        (0.088 - 0.037, 0.50 - 0.037, 0.145 + 0.028, 0.50 + 0.037),
    ]

    def overlaps_anchor(cx0: float, cy0: float, cx1: float, cy1: float) -> bool:
        return any(
            cx0 < ax1 and cx1 > ax0 and cy0 < ay1 and cy1 > ay0
            for ax0, ay0, ax1, ay1 in anchor_boxes
        )

    for r in range(grid_n):
        y0, y1 = y_boxes[r]
        for c in range(grid_n):
            x0, x1 = x_boxes[c]
            rect = CellRect(r, c, x0, y0, x1, y1)
            corners_in = all(
                in_diamond(cx, cy, DIAMOND_MARGIN_INNER)
                for cx in (x0, x1)
                for cy in (y0, y1)
            )
            if not corners_in:
                if in_diamond(rect.cx, rect.cy, -0.025):
                    edge_cells.append(rect)
                continue
            if overlaps_anchor(x0, y0, x1, y1):
                edge_cells.append(rect)
                continue
            data_cells.append(rect)

    # Permute data cells deterministically so bursts spread across the diamond
    perm_rng = random.Random(0x56425734)
    shuffled = list(data_cells)
    perm_rng.shuffle(shuffled)

    num_pairs = len(shuffled) // 2
    needed_pairs = (spec.codeword_bytes * 8 + 2) // 3
    if num_pairs < needed_pairs:
        raise RuntimeError(f"Layout too small for G={grid_n}: {num_pairs} < {needed_pairs}")

    pairs = [(shuffled[2 * i], shuffled[2 * i + 1]) for i in range(needed_pairs)]
    extra = shuffled[2 * needed_pairs:]
    return MVWLayout(
        x_boxes=x_boxes,
        y_boxes=y_boxes,
        hbands=hbands,
        vbands=vbands,
        data_pairs=pairs,
        extra_cells=extra,
        edge_cells=edge_cells,
    )


LAYOUTS: dict[int, MVWLayout] = {g: build_layout(spec) for g, spec in GRID_SPECS.items()}


# --- Framing, CRC-16, Whitening & Reed-Solomon ---

def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def whitening_mask(length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(b"MVBW-V1-WHITEN-" + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


WHITEN_MASKS: dict[int, bytes] = {
    g: whitening_mask(spec.codeword_bytes) for g, spec in GRID_SPECS.items()
}


def _pack_ascii7(text: str) -> bytes | None:
    """Pack printable ASCII/whitespace into 7-bit stream (up to 70 chars in 62 bytes)."""
    vals: list[int] = []
    for ch in text:
        code = ord(ch)
        if code == 0 or code >= 128:
            return None
        vals.append(code)
    total_bits = len(vals) * 7
    nbytes = (total_bits + 7) // 8
    bit_acc = 0
    for v in vals:
        bit_acc = (bit_acc << 7) | v
    bit_acc <<= (nbytes * 8 - total_bits)
    return bit_acc.to_bytes(nbytes, "big")


def _unpack_ascii7(body: bytes) -> str:
    total_bits = len(body) * 8
    nchars = total_bits // 7
    bit_acc = int.from_bytes(body, "big") >> (total_bits - nchars * 7)
    chars: list[str] = []
    for _ in range(nchars):
        chars.append(chr(bit_acc & 0x7F))
        bit_acc >>= 7
    chars.reverse()
    # Strip trailing 0x00 padding (at most one 7-bit pad slot)
    while chars and chars[-1] == "\x00":
        chars.pop()
    return "".join(chars)


def _best_encoded_body(text: str) -> tuple[int, bytes, bytes]:
    """Return (mode_flag, compact_body, raw_utf8) for `text`."""
    raw = text.encode("utf-8")
    candidates: list[tuple[int, bytes]] = [(0x00, raw)]
    comp_obj = zlib.compressobj(level=9, wbits=-15)
    comp = comp_obj.compress(raw) + comp_obj.flush()
    candidates.append((0x80, comp))
    packed7 = _pack_ascii7(text)
    if packed7 is not None:
        candidates.append((0x40, packed7))
    mode_flag, body = min(candidates, key=lambda item: len(item[1]))
    return mode_flag, body, raw


def select_grid_for_text(text: str, grid: int | None = None) -> int:
    """Choose smallest preset grid that fits `text`, or validate explicit `grid`."""
    _, body, raw = _best_encoded_body(text)
    if grid is not None:
        if grid not in GRID_SPECS:
            raise ValueError(f"Unsupported grid {grid}. Choose from {PRESET_ORDER}.")
        spec = GRID_SPECS[grid]
        if len(body) > spec.max_body_bytes:
            raise ValueError(
                f"Text ({len(body)} packed bytes / {len(raw)} raw bytes) exceeds grid={grid} "
                f"limit ({spec.max_body_bytes} body bytes)."
            )
        return grid

    for g in PRESET_ORDER:
        if len(body) <= GRID_SPECS[g].max_body_bytes:
            return g

    max_spec = GRID_SPECS[PRESET_ORDER[-1]]
    raise ValueError(
        f"Text too long ({len(body)} packed bytes, max {max_spec.max_body_bytes} bytes on grid={max_spec.grid_n}). "
        "Supports up to ~166 ASCII chars (or ~200 compressible chars / 146 UTF-8 bytes)."
    )


def encode_text_to_symbols(text: str, grid: int = 38) -> list[int]:
    """Pack text -> compact frame -> CRC16 -> RS -> whitened 3-bit symbols."""
    spec = GRID_SPECS[grid]
    layout = LAYOUTS[grid]
    mode_flag, body, raw = _best_encoded_body(text)
    if len(body) > spec.max_body_bytes:
        raise ValueError(
            f"Text ({len(body)} bytes) exceeds grid={grid} limit ({spec.max_body_bytes} bytes)."
        )

    crc = crc16_ccitt(raw)
    if spec.compact_header:
        header = bytes([mode_flag | len(body)]) + struct.pack(">H", crc)
    else:
        header = bytes([mode_flag, len(body)]) + struct.pack(">H", crc)
    pad_len = spec.frame_bytes - len(header) - len(body)
    pad = bytearray()
    ctr = 0
    while len(pad) < pad_len:
        pad.extend(hashlib.sha256(b"MVBW-PAD-" + ctr.to_bytes(2, "big") + raw).digest())
        ctr += 1
    frame = header + body + bytes(pad[:pad_len])

    cw = rs_encode(frame, spec.rs_nsym)
    whitened = bytes(a ^ b for a, b in zip(cw, WHITEN_MASKS[grid]))

    bit_val = int.from_bytes(whitened, "big")
    total_bits = spec.codeword_bytes * 8
    symbols = []
    for idx in range(len(layout.data_pairs)):
        shift = total_bits - 3 * (idx + 1)
        symbols.append((bit_val >> shift) & 0x7)
    return symbols


def decode_symbols_to_text(
    symbols: list[int],
    grid: int = 38,
    erased_pairs: list[int] | None = None,
) -> str:
    """Invert 3-bit symbols -> whitened bytes -> RS decode -> CRC16 verify -> UTF-8 text."""
    spec = GRID_SPECS[grid]
    layout = LAYOUTS[grid]
    if len(symbols) != len(layout.data_pairs):
        raise ValueError("Incorrect symbol count")

    erase_bytes: set[int] = set()
    for p_idx in (erased_pairs or []):
        start_bit = 3 * p_idx
        for bit_pos in (start_bit, start_bit + 1, start_bit + 2):
            byte_idx = bit_pos // 8
            if byte_idx < spec.codeword_bytes:
                erase_bytes.add(byte_idx)

    bit_val = 0
    for s in symbols:
        bit_val = (bit_val << 3) | (s & 0x7)

    whitened = bit_val.to_bytes(spec.codeword_bytes, "big")
    cw = bytes(a ^ b for a, b in zip(whitened, WHITEN_MASKS[grid]))

    frame, _ = rs_decode(cw, spec.rs_nsym, erase_pos=sorted(erase_bytes))
    if spec.compact_header:
        flags_len = frame[0]
        mode = flags_len & 0xC0
        body_len = flags_len & 0x3F
        header_len = 3
    else:
        mode = frame[0]
        body_len = frame[1]
        header_len = 4

    if body_len > spec.max_body_bytes:
        raise ValueError("Decoded length exceeds frame capacity")

    expected_crc = struct.unpack(">H", frame[header_len - 2: header_len])[0]
    body = frame[header_len: header_len + body_len]
    if mode == 0x80:
        raw = zlib.decompress(body, wbits=-15)
    elif mode == 0x40:
        raw = _unpack_ascii7(body).encode("utf-8")
    elif mode == 0x00:
        raw = body
    else:
        raise ValueError("Unknown payload encoding mode")

    if crc16_ccitt(raw) != expected_crc:
        raise ValueError("CRC-16 mismatch after RS decode")

    return raw.decode("utf-8")


# --- Aesthetic Mondrian Painting Composition ---

@dataclass(frozen=True)
class DrawRect:
    x0: float
    y0: float
    x1: float
    y1: float
    color_key: str


def build_painting_rects(text: str, grid: int | None = None) -> tuple[int, list[DrawRect]]:
    """Generate all normalized [0,1]^2 rectangles inside the diamond for `text`."""
    chosen_grid = select_grid_for_text(text, grid)
    layout = LAYOUTS[chosen_grid]
    symbols = encode_text_to_symbols(text, chosen_grid)
    style_seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    rng = random.Random(style_seed)

    rects: list[DrawRect] = []
    # Base canvas ground inside diamond
    rects.append(DrawRect(0.0, 0.0, 1.0, 1.0, "W"))

    # 1. Decorative edge & leftover cells (Mondrian Minis: 2x2, G goose-eye, split, solid)
    for cell in layout.edge_cells + layout.extra_cells:
        w = cell.x1 - cell.x0
        h = cell.y1 - cell.y0
        mode = rng.random()
        base_c = rng.choices(["W", "R", "B", "Y", "G"], weights=[45, 20, 20, 10, 5])[0]
        rects.append(DrawRect(cell.x0, cell.y0, cell.x1, cell.y1, base_c))
        if mode < 0.28:
            # 2x2 checkerboard Mini
            other_c = rng.choice([c for c in ("W", "R", "B", "Y") if c != base_c])
            xm, ym = cell.cx, cell.cy
            rects.append(DrawRect(xm, cell.y0, cell.x1, ym, other_c))
            rects.append(DrawRect(cell.x0, ym, xm, cell.y1, other_c))
        elif mode < 0.56:
            # Goose-eye (G-Mini)
            eye_c = {"R": "G", "B": "Y", "Y": "B", "W": "R", "G": "R"}.get(base_c, "R")
            rects.append(
                DrawRect(
                    cell.x0 + 0.28 * w,
                    cell.y0 + 0.28 * h,
                    cell.x1 - 0.28 * w,
                    cell.y1 - 0.28 * h,
                    eye_c,
                )
            )

    # 2. Data-carrying cell pairs
    for sym, (cell_a, cell_b) in zip(symbols, layout.data_pairs):
        ca, cb = SYMBOL_TO_PAIR[sym]
        rects.append(DrawRect(cell_a.x0, cell_a.y0, cell_a.x1, cell_a.y1, ca))
        rects.append(DrawRect(cell_b.x0, cell_b.y0, cell_b.x1, cell_b.y1, cb))

    # 3. Broadway Yellow HLines and VLines with rhythmic Atom planes
    atom_choices = ["R", "B", "W", "G", "N", "K"]
    atom_weights = [28, 24, 24, 8, 10, 6]
    for y0, y1 in layout.hbands:
        rects.append(DrawRect(0.0, y0, 1.0, y1, "Y"))
        pos = 0.04
        while pos < 0.96:
            step = rng.uniform(0.012, 0.032)
            if rng.random() < 0.45:
                aw = rng.uniform(0.009, 0.022)
                c = rng.choices(atom_choices, weights=atom_weights)[0]
                rects.append(DrawRect(pos, y0, min(0.98, pos + aw), y1, c))
            pos += step

    for x0, x1 in layout.vbands:
        rects.append(DrawRect(x0, 0.0, x1, 1.0, "Y"))
        pos = 0.04
        while pos < 0.96:
            step = rng.uniform(0.012, 0.032)
            if rng.random() < 0.45:
                ah = rng.uniform(0.009, 0.022)
                c = rng.choices(atom_choices, weights=atom_weights)[0]
                rects.append(DrawRect(x0, pos, x1, min(0.98, pos + ah), c))
            pos += step

    # 4. Crisp Tip Orientation & Color Calibration Anchors + White Pads
    for _, cx, cy, sz, col in TIP_ANCHORS:
        hs = sz / 2.0
        rects.append(DrawRect(cx - hs, cy - hs, cx + hs, cy + hs, col))
    for cx, cy, sz in WHITE_PADS:
        hs = sz / 2.0
        rects.append(DrawRect(cx - hs, cy - hs, cx + hs, cy + hs, "W"))

    return chosen_grid, rects


# --- SVG & Pure-Python PNG Rendering ---

def render_svg(
    text: str,
    size: int = 1200,
    margin_ratio: float = 0.10,
    caption: str = "",
    grid: int | None = None,
) -> str:
    """Render an infinitely scalable print-ready SVG poster."""
    _, rects = build_painting_rects(text, grid=grid)
    m = size * margin_ratio
    dsize = size - 2 * m
    cx0, cy0 = m, m
    top = (cx0 + 0.5 * dsize, cy0)
    right = (cx0 + dsize, cy0 + 0.5 * dsize)
    bottom = (cx0 + 0.5 * dsize, cy0 + dsize)
    left = (cx0, cy0 + 0.5 * dsize)
    poly_pts = f"{top[0]:.2f},{top[1]:.2f} {right[0]:.2f},{right[1]:.2f} {bottom[0]:.2f},{bottom[1]:.2f} {left[0]:.2f},{left[1]:.2f}"
    border_w = max(2.5, dsize * 0.0055)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}">',
        f'  <rect width="{size}" height="{size}" fill="#ffffff"/>',
        '  <defs><clipPath id="lozenge">',
        f'    <polygon points="{poly_pts}"/>',
        '  </clipPath></defs>',
        '  <g clip-path="url(#lozenge)">',
    ]
    for r in rects:
        rx = cx0 + r.x0 * dsize
        ry = cy0 + r.y0 * dsize
        rw = (r.x1 - r.x0) * dsize
        rh = (r.y1 - r.y0) * dsize
        rgb = PALETTE[r.color_key]
        lines.append(
            f'    <rect x="{rx:.2f}" y="{ry:.2f}" width="{rw + 0.4:.2f}" height="{rh + 0.4:.2f}" '
            f'fill="rgb({rgb[0]},{rgb[1]},{rgb[2]})"/>'
        )
    lines.append("  </g>")
    lines.append(
        f'  <polygon points="{poly_pts}" fill="none" stroke="rgb(28,28,30)" stroke-width="{border_w:.2f}"/>'
    )
    if caption:
        esc = (
            caption.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        lines.append(
            f'  <text x="{size / 2:.1f}" y="{size - m * 0.38:.1f}" '
            f'font-family="sans-serif" font-size="{max(12, size * 0.018):.1f}" '
            f'text-anchor="middle" fill="#444444">{esc}</text>'
        )
    lines.append("</svg>")
    return "\n".join(lines)


def write_png_rgb(path: Path, width: int, height: int, rgb_bytes: bytes | bytearray) -> None:
    """Write an 8-bit RGB PNG using pure Python stdlib."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0
        start = y * stride
        raw.extend(rgb_bytes[start: start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(bytes(raw), level=6)
    png_data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", compressed)
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png_data)


def render_png(
    path: Path,
    text: str,
    size: int = 1200,
    margin_ratio: float = 0.10,
    grid: int | None = None,
) -> int:
    """Rasterize the MVW diamond poster directly to an 8-bit RGB PNG; returns grid used."""
    chosen_grid, rects = build_painting_rects(text, grid=grid)
    m = size * margin_ratio
    dsize = size - 2 * m
    buf = bytearray([255] * (size * size * 3))

    # Paint normalized rectangles onto internal diamond canvas buffer
    d_px = max(1, int(round(dsize)))
    ox = int(round(m))
    oy = int(round(m))
    dbuf = bytearray([255] * (d_px * d_px * 3))

    for r in rects:
        x0 = max(0, int(math.floor(r.x0 * d_px)))
        x1 = min(d_px, int(math.ceil(r.x1 * d_px)))
        y0 = max(0, int(math.floor(r.y0 * d_px)))
        y1 = min(d_px, int(math.ceil(r.y1 * d_px)))
        cr, cg, cb = PALETTE[r.color_key]
        row_bytes = bytes((cr, cg, cb)) * (x1 - x0)
        if not row_bytes:
            continue
        for y in range(y0, y1):
            idx = (y * d_px + x0) * 3
            dbuf[idx: idx + len(row_bytes)] = row_bytes

    # Clip to 45-degree diamond and add dark perimeter border
    half = d_px / 2.0
    border_px = max(2.5, d_px * 0.0055)
    for dy in range(d_px):
        dist_y = abs((dy + 0.5) - half)
        max_dx = half - dist_y
        if max_dx <= 0:
            continue
        x_start = max(0, int(math.floor(half - max_dx)))
        x_end = min(d_px, int(math.ceil(half + max_dx)))
        py = oy + dy
        if not (0 <= py < size):
            continue
        for dx in range(x_start, x_end):
            px = ox + dx
            if not (0 <= px < size):
                continue
            d_edge = half - (abs((dx + 0.5) - half) + dist_y)
            if d_edge < 0:
                continue
            out_idx = (py * size + px) * 3
            if d_edge <= border_px:
                buf[out_idx] = 28
                buf[out_idx + 1] = 28
                buf[out_idx + 2] = 30
            else:
                in_idx = (dy * d_px + dx) * 3
                buf[out_idx: out_idx + 3] = dbuf[in_idx: in_idx + 3]

    write_png_rgb(path, size, size, buf)
    return chosen_grid


# --- Image Loading (Pure-Python PNG/PPM + ImageMagick fallback for JPG/WebP/HEIC) ---

def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _read_png_pure(path: Path) -> tuple[int, int, bytearray]:
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Not a PNG file")
    pos = 8
    idat = bytearray()
    plte = b""
    width = height = bit_depth = color_type = interlace = 0
    while pos < len(data):
        length = struct.unpack(">I", data[pos: pos + 4])[0]
        ctype = data[pos + 4: pos + 8]
        chunk_data = data[pos + 8: pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
        elif ctype == b"PLTE":
            plte = chunk_data
        elif ctype == b"IDAT":
            idat.extend(chunk_data)
        elif ctype == b"IEND":
            break

    if bit_depth != 8 or interlace != 0:
        raise ValueError("Unsupported PNG bit depth or interlaced PNG without ImageMagick")

    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    bpp = bpp_map[color_type]
    raw = zlib.decompress(bytes(idat))
    stride = width * bpp
    recon = bytearray(height * stride)

    for y in range(height):
        row_start = y * (stride + 1)
        ftype = raw[row_start]
        src = raw[row_start + 1: row_start + 1 + stride]
        out_off = y * stride
        prev_off = (y - 1) * stride
        for i in range(stride):
            x = src[i]
            a = recon[out_off + i - bpp] if i >= bpp else 0
            b = recon[prev_off + i] if y > 0 else 0
            c = recon[prev_off + i - bpp] if (y > 0 and i >= bpp) else 0
            if ftype == 0:
                val = x
            elif ftype == 1:
                val = (x + a) & 0xFF
            elif ftype == 2:
                val = (x + b) & 0xFF
            elif ftype == 3:
                val = (x + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                val = (x + _paeth(a, b, c)) & 0xFF
            else:
                raise ValueError(f"Unknown PNG filter {ftype}")
            recon[out_off + i] = val

    rgb = bytearray(width * height * 3)
    if color_type == 2:
        return width, height, recon
    elif color_type == 6:
        for i in range(width * height):
            rgb[3 * i: 3 * i + 3] = recon[4 * i: 4 * i + 3]
    elif color_type == 0:
        for i in range(width * height):
            v = recon[i]
            rgb[3 * i] = rgb[3 * i + 1] = rgb[3 * i + 2] = v
    elif color_type == 4:
        for i in range(width * height):
            v = recon[2 * i]
            rgb[3 * i] = rgb[3 * i + 1] = rgb[3 * i + 2] = v
    elif color_type == 3:
        for i in range(width * height):
            idx = recon[i] * 3
            rgb[3 * i: 3 * i + 3] = plte[idx: idx + 3]
    return width, height, rgb


def _parse_ppm(blob: bytes) -> tuple[int, int, bytearray]:
    """Parse binary P6 PPM bytes."""
    i = 0
    tokens: list[bytes] = []
    n = len(blob)
    while len(tokens) < 4 and i < n:
        while i < n and blob[i] in b" \t\r\n":
            i += 1
        if i < n and blob[i] == ord("#"):
            while i < n and blob[i] != ord("\n"):
                i += 1
            continue
        start = i
        while i < n and blob[i] not in b" \t\r\n#":
            i += 1
        tokens.append(blob[start:i])
    if len(tokens) < 4 or tokens[0] != b"P6":
        raise ValueError("Invalid PPM header")
    w, h, maxv = int(tokens[1]), int(tokens[2]), int(tokens[3])
    if maxv != 255:
        raise ValueError(f"Unsupported PPM maxval {maxv}")
    pixel_start = i + 1
    return w, h, bytearray(blob[pixel_start: pixel_start + w * h * 3])


def load_image_rgb(path: Path, max_dim: int = 1200) -> tuple[int, int, bytearray]:
    """Load PNG/JPG/WebP/PPM into an RGB bytearray, using ImageMagick if available."""
    im_bin = shutil.which("magick") or shutil.which("convert")
    if im_bin is not None:
        cmd = [
            im_bin,
            str(path),
            "-auto-orient",
            "-background",
            "white",
            "-alpha",
            "remove",
            "-resize",
            f"{max_dim}x{max_dim}>",
            "-depth",
            "8",
            "-type",
            "TrueColor",
            "ppm:-",
        ]
        res = subprocess.run(cmd, capture_output=True, check=False)
        if res.returncode == 0 and res.stdout.startswith(b"P6"):
            return _parse_ppm(res.stdout)

    if path.suffix.lower() == ".ppm":
        return _parse_ppm(path.read_bytes())
    return _read_png_pure(path)


def _downsample_features(
    w: int, h: int, rgb: bytearray, target_max: int = 360
) -> tuple[int, int, list[float], list[int]]:
    """Downsample while preserving thin dark borders (min luma) and color edges (max chroma)."""
    scale = max(w, h) / float(target_max)
    if scale <= 1.0:
        nw, nh = w, h
        luma = [0.0] * (nw * nh)
        chroma = [0] * (nw * nh)
        for i in range(nw * nh):
            r, g, b = rgb[3 * i], rgb[3 * i + 1], rgb[3 * i + 2]
            luma[i] = 0.299 * r + 0.587 * g + 0.114 * b
            chroma[i] = max(r, g, b) - min(r, g, b)
        return nw, nh, luma, chroma

    nw = max(1, int(round(w / scale)))
    nh = max(1, int(round(h / scale)))
    luma = [255.0] * (nw * nh)
    chroma = [0] * (nw * nh)
    for y in range(nh):
        y0 = int(y * h / nh)
        y1 = max(y0 + 1, int((y + 1) * h / nh))
        for x in range(nw):
            x0 = int(x * w / nw)
            x1 = max(x0 + 1, int((x + 1) * w / nw))
            min_l = 255.0
            max_c = 0
            for sy in range(y0, y1):
                row_off = sy * w
                for sx in range(x0, x1):
                    idx = (row_off + sx) * 3
                    r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
                    lum = 0.299 * r + 0.587 * g + 0.114 * b
                    chr_v = max(r, g, b) - min(r, g, b)
                    if lum < min_l:
                        min_l = lum
                    if chr_v > max_c:
                        max_c = chr_v
            di = y * nw + x
            luma[di] = min_l
            chroma[di] = max_c
    return nw, nh, luma, chroma


# --- Geometry, Homography & Corner Detection ---

def _solve_linear(mat: list[list[float]], rhs: list[float]) -> list[float]:
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(mat)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[piv] = a[piv], a[col]
        if abs(a[col][col]) < 1e-12:
            raise ValueError("Singular matrix in homography solve")
        div = a[col][col]
        for j in range(col, n + 1):
            a[col][j] /= div
        for r in range(n):
            if r != col and a[r][col] != 0.0:
                fac = a[r][col]
                for j in range(col, n + 1):
                    a[r][j] -= fac * a[col][j]
    return [a[i][n] for i in range(n)]


def compute_homography(
    src_pts: list[tuple[float, float]], dst_pts: list[tuple[float, float]]
) -> list[float]:
    """Return 3x3 homography flattened (9 floats) mapping src -> dst."""
    mat: list[list[float]] = []
    rhs: list[float] = []
    for (x, y), (u, v) in zip(src_pts, dst_pts):
        mat.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        rhs.append(u)
        mat.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        rhs.append(v)
    h = _solve_linear(mat, rhs)
    return h + [1.0]


def apply_homography(h: list[float], x: float, y: float) -> tuple[float, float]:
    denom = h[6] * x + h[7] * y + h[8]
    if abs(denom) < 1e-9:
        return 0.0, 0.0
    return (h[0] * x + h[1] * y + h[2]) / denom, (h[3] * x + h[4] * y + h[5]) / denom


def _convex_hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts = sorted(set(points))
    if len(pts) <= 3:
        return pts

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _simplify_hull_to_quad(hull: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Reduce convex hull to 4 corners by iteratively dropping min-area-loss vertex."""
    pts = list(hull)
    if len(pts) < 4:
        raise ValueError("Hull has fewer than 4 points")
    while len(pts) > 4:
        n = len(pts)
        best_idx = 0
        best_area = float("inf")
        for i in range(n):
            p0 = pts[(i - 1) % n]
            p1 = pts[i]
            p2 = pts[(i + 1) % n]
            area = abs(
                (p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0])
            )
            if area < best_area:
                best_area = area
                best_idx = i
        pts.pop(best_idx)
    return pts


def _order_quad_cw(quad: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Order 4 vertices clockwise in image coordinates (y-down)."""
    cx = sum(p[0] for p in quad) / 4.0
    cy = sum(p[1] for p in quad) / 4.0
    return sorted(quad, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))


def _line_intersection(
    l1: tuple[float, float, float], l2: tuple[float, float, float]
) -> tuple[float, float] | None:
    a1, b1, c1 = l1
    a2, b2, c2 = l2
    det = a1 * b2 - a2 * b1
    if abs(det) < 1e-9:
        return None
    return (b1 * c2 - b2 * c1) / det, (c1 * a2 - c2 * a1) / det


def _fit_edge_line(pts: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Fit ax + by + c = 0 via 2D total least squares."""
    mx = sum(p[0] for p in pts) / len(pts)
    my = sum(p[1] for p in pts) / len(pts)
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    syy = sum((p[1] - my) ** 2 for p in pts)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
    theta = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
    # Normal vector perpendicular to principal axis
    a = -math.sin(theta)
    b = math.cos(theta)
    c = -(a * mx + b * my)
    return a, b, c


def _refine_quad_from_hull(
    quad: list[tuple[float, float]], hull: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Refine 4 corners by fitting lines to hull points along the middle span of each side."""
    ordered = _order_quad_cw(quad)
    side_pts: list[list[tuple[float, float]]] = [[] for _ in range(4)]
    for p in hull:
        best_s = 0
        best_d = float("inf")
        best_t = 0.5
        for s in range(4):
            a = ordered[s]
            b = ordered[(s + 1) % 4]
            vx, vy = b[0] - a[0], b[1] - a[1]
            elen2 = vx * vx + vy * vy
            if elen2 < 1e-6:
                continue
            elen = math.sqrt(elen2)
            t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / elen2
            d = abs((p[0] - a[0]) * vy - (p[1] - a[1]) * vx) / elen
            if d < best_d:
                best_d = d
                best_s = s
                best_t = t
        if 0.08 <= best_t <= 0.92:
            side_pts[best_s].append(p)

    if any(len(sp) < 2 for sp in side_pts):
        return ordered

    lines = [_fit_edge_line(sp) for sp in side_pts]
    refined: list[tuple[float, float]] = []
    for s in range(4):
        inter = _line_intersection(lines[(s - 1) % 4], lines[s])
        if inter is None:
            return ordered
        refined.append(inter)
    return _order_quad_cw(refined)


def _largest_component_points(
    w: int, h: int, mask: bytearray
) -> list[tuple[float, float]]:
    """Find largest 4-connected foreground component and return its boundary points."""
    visited = bytearray(w * h)
    best_comp: list[int] = []
    for start in range(w * h):
        if not mask[start] or visited[start]:
            continue
        stack = [start]
        visited[start] = 1
        comp: list[int] = []
        while stack:
            idx = stack.pop()
            comp.append(idx)
            y, x = divmod(idx, w)
            if x > 0 and mask[idx - 1] and not visited[idx - 1]:
                visited[idx - 1] = 1
                stack.append(idx - 1)
            if x + 1 < w and mask[idx + 1] and not visited[idx + 1]:
                visited[idx + 1] = 1
                stack.append(idx + 1)
            if y > 0 and mask[idx - w] and not visited[idx - w]:
                visited[idx - w] = 1
                stack.append(idx - w)
            if y + 1 < h and mask[idx + w] and not visited[idx + w]:
                visited[idx + w] = 1
                stack.append(idx + w)
        if len(comp) > len(best_comp):
            best_comp = comp

    comp_set = set(best_comp)
    pts: list[tuple[float, float]] = []
    for idx in best_comp:
        y, x = divmod(idx, w)
        if (
            x == 0
            or x == w - 1
            or y == 0
            or y == h - 1
            or (idx - 1) not in comp_set
            or (idx + 1) not in comp_set
            or (idx - w) not in comp_set
            or (idx + w) not in comp_set
        ):
            pts.append((float(x) + 0.5, float(y) + 0.5))
    return pts


def _dilate_mask(w: int, h: int, mask: bytearray, radius: int = 2) -> bytearray:
    out = bytearray(mask)
    for _ in range(radius):
        nxt = bytearray(out)
        for y in range(1, h - 1):
            row = y * w
            for x in range(1, w - 1):
                i = row + x
                if out[i] or out[i - 1] or out[i + 1] or out[i - w] or out[i + w]:
                    nxt[i] = 1
        out = nxt
    return out


def _erode_mask(w: int, h: int, mask: bytearray, radius: int = 2) -> bytearray:
    out = bytearray(mask)
    for _ in range(radius):
        nxt = bytearray(w * h)
        for y in range(1, h - 1):
            row = y * w
            for x in range(1, w - 1):
                i = row + x
                if out[i] and out[i - 1] and out[i + 1] and out[i - w] and out[i + w]:
                    nxt[i] = 1
        out = nxt
    return out


def _quad_is_diamond_like(quad: list[tuple[float, float]], w: int, h: int) -> bool:
    if len(quad) != 4:
        return False
    # Area check
    area = 0.5 * abs(
        sum(quad[i][0] * quad[(i + 1) % 4][1] - quad[(i + 1) % 4][0] * quad[i][1] for i in range(4))
    )
    if area < 0.04 * w * h:
        return False
    sides = [
        math.hypot(quad[(i + 1) % 4][0] - quad[i][0], quad[(i + 1) % 4][1] - quad[i][1])
        for i in range(4)
    ]
    if min(sides) < 0.20 * max(sides):
        return False
    return True


def _refine_quad_fullres(
    w: int, h: int, rgb: bytearray, quad: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Snap quad edges onto the crisp outer paper-to-diamond border in full resolution."""
    ordered = _order_quad_cw(quad)
    cx = sum(p[0] for p in ordered) / 4.0
    cy = sum(p[1] for p in ordered) / 4.0
    diag = math.hypot(ordered[2][0] - ordered[0][0], ordered[2][1] - ordered[0][1])
    search_r = max(14, int(round(0.045 * diag)))
    lines: list[tuple[float, float, float]] = []

    for s in range(4):
        a, b = ordered[s], ordered[(s + 1) % 4]
        vx, vy = b[0] - a[0], b[1] - a[1]
        elen = math.hypot(vx, vy)
        if elen < 1e-6:
            return ordered
        ux, uy = vx / elen, vy / elen
        nx, ny = uy, -ux
        mx, my = 0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])
        if nx * (mx - cx) + ny * (my - cy) < 0:
            nx, ny = -nx, -ny

        samples: list[tuple[float, float, float]] = []
        for k in range(29):
            t = 0.08 + 0.84 * (k / 28.0)
            bx = a[0] + t * vx
            by = a[1] + t * vy
            lumas: list[tuple[int, float]] = []
            for d in range(-search_r, search_r + 1):
                px = min(w - 1, max(0, int(round(bx + d * nx))))
                py = min(h - 1, max(0, int(round(by + d * ny))))
                idx = (py * w + px) * 3
                lumas.append((d, 0.299 * rgb[idx] + 0.587 * rgb[idx + 1] + 0.114 * rgb[idx + 2]))

            paper_lum = _median(lum for _, lum in lumas[-6:])
            min_lum = min(lum for _, lum in lumas)
            if paper_lum - min_lum < 25.0:
                continue
            thresh = paper_lum - 0.50 * (paper_lum - min_lum)
            for j in range(len(lumas) - 4, 0, -1):
                d1, l1 = lumas[j]
                d0, l0 = lumas[j - 1]
                if l1 >= thresh > l0:
                    frac = (l1 - thresh) / max(1e-6, l1 - l0)
                    cross_d = d1 - frac
                    samples.append((cross_d, bx + cross_d * nx, by + cross_d * ny))
                    break

        if len(samples) < 6:
            return ordered
        med_d = _median(p[0] for p in samples)
        inliers = [(x, y) for d, x, y in samples if abs(d - med_d) <= 2.5]
        if len(inliers) < 5:
            inliers = [(x, y) for _, x, y in samples]
        lines.append(_fit_edge_line(inliers))

    refined: list[tuple[float, float]] = []
    for s in range(4):
        inter = _line_intersection(lines[(s - 1) % 4], lines[s])
        if inter is None:
            return ordered
        refined.append(inter)
    return _order_quad_cw(refined)


def _find_candidate_quads(w: int, h: int, rgb: bytearray) -> list[list[tuple[float, float]]]:
    """Generate candidate 4-corner diamond quads scaled to full (w, h) coordinates."""
    dw, dh, luma, chroma = _downsample_features(w, h, rgb, target_max=360)
    sx = w / float(dw)
    sy = h / float(dh)

    candidates: list[list[tuple[float, float]]] = []

    # Strategy 1: Foreground non-white mask (covers digital PNGs and clean paper scans)
    for chroma_thr, luma_thr in ((28, 175), (20, 195), (36, 155)):
        fg = bytearray(
            1 if (chroma[i] > chroma_thr or luma[i] < luma_thr) else 0
            for i in range(dw * dh)
        )
        closed = _erode_mask(dw, dh, _dilate_mask(dw, dh, fg, radius=4), radius=4)
        pts = _largest_component_points(dw, dh, closed)
        if len(pts) < 12:
            continue
        hull = _convex_hull(pts)
        if len(hull) < 4:
            continue
        try:
            q = _refine_quad_from_hull(_simplify_hull_to_quad(hull), hull)
        except ValueError:
            continue
        if _quad_is_diamond_like(q, dw, dh):
            full_q = [(px * sx, py * sy) for px, py in q]
            candidates.append(_refine_quad_fullres(w, h, rgb, full_q))
            candidates.append(full_q)

    # Strategy 2: Poster photographed on a dark/colored background:
    # Find bright low-chroma paper region, then locate dark/colorful diamond inside it.
    paper = bytearray(1 if (luma[i] > 145 and chroma[i] < 48) else 0 for i in range(dw * dh))
    paper_pts = _largest_component_points(dw, dh, _dilate_mask(dw, dh, paper, radius=2))
    if len(paper_pts) >= 12:
        xs = [p[0] for p in paper_pts]
        ys = [p[1] for p in paper_pts]
        px0, px1 = min(xs), max(xs)
        py0, py1 = min(ys), max(ys)
        # Estimate paper white inside bounding box
        inner_lumas = sorted(
            luma[int(y) * dw + int(x)]
            for y in range(int(py0), int(py1))
            for x in range(int(px0), int(px1))
            if paper[int(y) * dw + int(x)]
        )
        if inner_lumas:
            white_l = inner_lumas[int(0.8 * len(inner_lumas))]
            fg2 = bytearray(dw * dh)
            for y in range(max(0, int(py0) + 2), min(dh, int(py1) - 2)):
                for x in range(max(0, int(px0) + 2), min(dw, int(px1) - 2)):
                    idx = y * dw + x
                    if chroma[idx] > 28 or luma[idx] < white_l * 0.68:
                        fg2[idx] = 1
            closed2 = _erode_mask(dw, dh, _dilate_mask(dw, dh, fg2, radius=4), radius=4)
            pts2 = _largest_component_points(dw, dh, closed2)
            if len(pts2) >= 12:
                hull2 = _convex_hull(pts2)
                if len(hull2) >= 4:
                    try:
                        q2 = _refine_quad_from_hull(_simplify_hull_to_quad(hull2), hull2)
                        if _quad_is_diamond_like(q2, dw, dh):
                            full_q2 = [(px * sx, py * sy) for px, py in q2]
                            candidates.append(_refine_quad_fullres(w, h, rgb, full_q2))
                            candidates.append(full_q2)
                    except ValueError:
                        pass

    return candidates


# --- Sampling & Color Classification ---

def _median(vals: Iterable[float]) -> float:
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return 0.0
    if n % 2 == 1:
        return float(s[n // 2])
    return 0.5 * (s[n // 2 - 1] + s[n // 2])


def _sample_patch_rgb(
    w: int,
    h: int,
    rgb: bytearray,
    homography: list[float],
    cx: float,
    cy: float,
    half_span: float,
    grid: int = 5,
) -> tuple[float, float, float]:
    """Sample a grid of points inside [cx-half_span, cx+half_span]^2 in diamond coords."""
    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    for iy in range(grid):
        u_y = cy + (-half_span + 2.0 * half_span * (iy + 0.5) / grid)
        for ix in range(grid):
            u_x = cx + (-half_span + 2.0 * half_span * (ix + 0.5) / grid)
            px, py = apply_homography(homography, u_x, u_y)
            ix_p = min(w - 1, max(0, int(round(px))))
            iy_p = min(h - 1, max(0, int(round(py))))
            idx = (iy_p * w + ix_p) * 3
            rs.append(rgb[idx])
            gs.append(rgb[idx + 1])
            bs.append(rgb[idx + 2])
    return _median(rs), _median(gs), _median(bs)


def _norm_rgb(
    sample: tuple[float, float, float], white_ref: tuple[float, float, float]
) -> tuple[float, float, float]:
    return (
        sample[0] / max(20.0, white_ref[0]),
        sample[1] / max(20.0, white_ref[1]),
        sample[2] / max(20.0, white_ref[2]),
    )


def _score_anchor_orientation(
    anchors: list[tuple[float, float, float]],
    whites: list[tuple[float, float, float]],
) -> float:
    """Score how well 4 ordered tips match (TOP=R, RIGHT=B, BOTTOM=Y, LEFT=K)."""
    w_ref = (
        _median(p[0] for p in whites),
        _median(p[1] for p in whites),
        _median(p[2] for p in whites),
    )
    if sum(w_ref) < 180.0:
        return -1e6
    r_n = _norm_rgb(anchors[0], w_ref)
    b_n = _norm_rgb(anchors[1], w_ref)
    y_n = _norm_rgb(anchors[2], w_ref)
    k_n = _norm_rgb(anchors[3], w_ref)

    score_r = (r_n[0] - r_n[1]) + (r_n[0] - r_n[2])
    score_b = (b_n[2] - b_n[0]) + (b_n[2] - b_n[1])
    score_y = (0.5 * (y_n[0] + y_n[1]) - y_n[2]) - 0.5 * abs(y_n[0] - y_n[1])
    score_k = 1.0 - (k_n[0] + k_n[1] + k_n[2]) / 3.0 - 0.5 * (max(k_n) - min(k_n))
    return score_r + score_b + score_y + score_k


def _to_opponent(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    r, g, b = rgb
    return (
        0.3333 * (r + g + b),
        0.7071 * (r - g),
        0.4082 * (r + g - 2.0 * b),
    )


def _color_distance(
    c1: tuple[float, float, float], c2: tuple[float, float, float]
) -> float:
    o1 = _to_opponent(c1)
    o2 = _to_opponent(c2)
    # Slightly emphasize chromatic axes (rg, yb) over brightness
    return (
        0.85 * (o1[0] - o2[0]) ** 2
        + 1.35 * (o1[1] - o2[1]) ** 2
        + 1.35 * (o1[2] - o2[2]) ** 2
    )


def _decode_with_homography(
    w: int,
    h: int,
    rgb: bytearray,
    quad: list[tuple[float, float]],
    grids: tuple[int, ...] = PRESET_ORDER,
) -> tuple[str, float]:
    """Try all 4 rotations (and mirrored fallback) on `quad` across `grids` and decode text."""
    dst_corners = [(0.5, 0.0), (1.0, 0.5), (0.5, 1.0), (0.0, 0.5)]

    # Evaluate all 4 cyclic rotations (and reversed if photo was horizontally flipped)
    orientations: list[tuple[float, list[tuple[float, float]]]] = []
    for base_q in (quad, list(reversed(quad))):
        for rot in range(4):
            q_rot = [base_q[(rot + i) % 4] for i in range(4)]
            h_mat = compute_homography(dst_corners, q_rot)
            anchors = [
                _sample_patch_rgb(w, h, rgb, h_mat, cx, cy, 0.015, grid=5)
                for _, cx, cy, _, _ in TIP_ANCHORS
            ]
            whites = [
                _sample_patch_rgb(w, h, rgb, h_mat, cx, cy, 0.011, grid=3)
                for cx, cy, _ in WHITE_PADS
            ]
            sc = _score_anchor_orientation(anchors, whites)
            orientations.append((sc, q_rot))

    orientations.sort(key=lambda item: item[0], reverse=True)
    last_err: Exception | None = None

    for anchor_score, q_rot in orientations[:2]:
        if anchor_score < 0.8:
            continue
        h_mat = compute_homography(dst_corners, q_rot)

        # Calibrate live palette prototypes from the photo's own anchor pads
        w_samples = [
            _sample_patch_rgb(w, h, rgb, h_mat, cx, cy, 0.011, grid=3)
            for cx, cy, _ in WHITE_PADS
        ]
        w_ref = (
            _median(p[0] for p in w_samples),
            _median(p[1] for p in w_samples),
            _median(p[2] for p in w_samples),
        )
        proto_raw = {
            "W": w_ref,
            "R": _sample_patch_rgb(w, h, rgb, h_mat, 0.50, 0.088, 0.016, grid=5),
            "B": _sample_patch_rgb(w, h, rgb, h_mat, 0.912, 0.50, 0.016, grid=5),
            "K": _sample_patch_rgb(w, h, rgb, h_mat, 0.088, 0.50, 0.016, grid=5),
        }
        protos = {k: _norm_rgb(v, w_ref) for k, v in proto_raw.items()}

        def classify_cell(cell: CellRect) -> tuple[str, str, float]:
            hs = 0.24 * min(cell.x1 - cell.x0, cell.y1 - cell.y0)
            samp = _norm_rgb(
                _sample_patch_rgb(w, h, rgb, h_mat, cell.cx, cell.cy, hs, grid=3),
                w_ref,
            )
            dists = sorted(
                ((_color_distance(samp, p_val), k) for k, p_val in protos.items()),
                key=lambda item: item[0],
            )
            best_d, best_k = dists[0]
            sec_d, sec_k = dists[1]
            return best_k, sec_k, sec_d - best_d

        for grid_n in grids:
            spec = GRID_SPECS[grid_n]
            layout = LAYOUTS[grid_n]
            symbols: list[int] = []
            erased_pairs: list[int] = []
            repaired_symbols: list[int] = []

            for idx, (ca, cb) in enumerate(layout.data_pairs):
                a1, a2, ma = classify_cell(ca)
                b1, b2, mb = classify_cell(cb)
                sym = PAIR_TO_SYMBOL.get((a1, b1))
                if sym is not None:
                    symbols.append(sym)
                    repaired_symbols.append(sym)
                else:
                    erased_pairs.append(idx)
                    symbols.append(0)
                    if ma <= mb and (a2, b1) in PAIR_TO_SYMBOL:
                        repaired_symbols.append(PAIR_TO_SYMBOL[(a2, b1)])
                    elif (a1, b2) in PAIR_TO_SYMBOL:
                        repaired_symbols.append(PAIR_TO_SYMBOL[(a1, b2)])
                    else:
                        repaired_symbols.append(0)

            # Attempt 1: RS decoding with exact detected erasures
            try:
                if len(erased_pairs) <= spec.rs_nsym // 2:
                    text = decode_symbols_to_text(symbols, grid=grid_n, erased_pairs=erased_pairs)
                    return text, anchor_score
            except Exception as exc:
                last_err = exc

            # Attempt 2: Try decoding soft-repaired pairs without marking erasures
            try:
                text = decode_symbols_to_text(repaired_symbols, grid=grid_n, erased_pairs=None)
                return text, anchor_score
            except Exception as exc:
                last_err = exc

            # Attempt 3: Pure RS error correction on raw symbols (no erasures)
            try:
                text = decode_symbols_to_text(symbols, grid=grid_n, erased_pairs=None)
                return text, anchor_score
            except Exception as exc:
                last_err = exc

    raise ValueError(f"Failed to decode MVW diamond ({last_err})")


def decode_image(path: Path, grid: int | None = None) -> str:
    """Decode encoded personal text from an MVW PNG or camera photo."""
    if grid is not None and grid not in GRID_SPECS:
        raise ValueError(f"Unsupported grid {grid}. Choose from {PRESET_ORDER}.")
    grids = (grid,) if grid is not None else PRESET_ORDER

    w, h, rgb = load_image_rgb(path, max_dim=1400)
    candidates = _find_candidate_quads(w, h, rgb)
    if not candidates:
        raise ValueError("Could not locate a Victory Boogie Woogie diamond in the image")

    errors: list[str] = []
    for quad in candidates:
        try:
            text, _ = _decode_with_homography(w, h, rgb, quad, grids=grids)
            return text
        except Exception as exc:
            errors.append(str(exc))

    raise ValueError(f"Diamond found, but decoding failed: {'; '.join(errors)}")


# --- CLI ---

def _parse_grid_arg(val: str) -> int | None:
    if val == "auto":
        return None
    g = int(val)
    if g not in GRID_SPECS:
        raise argparse.ArgumentTypeError(f"Grid must be 'auto' or one of {PRESET_ORDER}")
    return g


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Encode personal messages into Victory Boogie Woogie art or parse them from photos."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    enc = sub.add_parser("encode", help="Generate an MVW artwork (PNG and/or SVG) encoding text.")
    enc.add_argument("text", help="Personal message, birthday, or quote to encode (UTF-8).")
    enc.add_argument("-o", "--output", default="mvbw_poster.png", help="Output PNG path.")
    enc.add_argument(
        "--svg",
        nargs="?",
        const="__AUTO__",
        default=None,
        help="Optional SVG path for poster printing (pass --svg alone to derive from -o).",
    )
    enc.add_argument(
        "--grid",
        type=_parse_grid_arg,
        default=None,
        help="Grid density preset: auto (default), 38 (~70 chars), 46 (~116 chars), or 54 (~166 chars).",
    )
    enc.add_argument("--size", type=int, default=1200, help="Canvas size in pixels (default: 1200).")
    enc.add_argument("--caption", default="", help="Optional small text caption below the SVG diamond.")

    dec = sub.add_parser("decode", help="Parse and retrieve encoded text from an MVW image or photo.")
    dec.add_argument("image", help="Input image/photo file (PNG, JPG, WebP, PPM, ...).")
    dec.add_argument(
        "--grid",
        type=_parse_grid_arg,
        default=None,
        help="Optional grid preset override (auto-detected by default).",
    )

    args = parser.parse_args(argv)

    if args.cmd == "encode":
        out_png = Path(args.output)
        chosen_grid = render_png(out_png, args.text, size=args.size, grid=args.grid)
        print(f"Wrote PNG: {out_png} (grid={chosen_grid})")
        if args.svg is not None:
            out_svg = out_png.with_suffix(".svg") if args.svg == "__AUTO__" else Path(args.svg)
            out_svg.write_text(
                render_svg(args.text, size=args.size, caption=args.caption, grid=chosen_grid),
                encoding="utf-8",
            )
            print(f"Wrote SVG: {out_svg}")
        return 0

    if args.cmd == "decode":
        text = decode_image(Path(args.image), grid=args.grid)
        print(text)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
