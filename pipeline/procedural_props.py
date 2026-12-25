#!/usr/bin/env python3
"""
Deterministic, zero-dependency procedural 3D prop builder & glTF 2.0 (.glb) validator
for the automated YouTube Shorts pipeline (`format == "short"`).

Strict guardrails:
- Pure Python stdlib (json, struct, math, hashlib) — no Blender, numpy, or paid APIs.
- Supports ONLY non-human prop/diagram archetypes:
    globe | ring | gauge | cutaway | terrain | tower | diagram_cube
- NEVER attempts freeform procedural human/character anatomy generation.
  Human/character beats must either match a rigged file in `./assets/rigs/` or fall
  back cleanly to a layered 2D silhouette/motif scene.
- Caches generated .glb assets by canonical SHA-256 hash so retries reuse them.
- Validates vertex count, triangle count, finite coordinates, and bounding box
  dimensions on EVERY .glb (both user-provided and procedurally generated).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BUILDER_VERSION = "1.0.0"

GLB_MAGIC = 0x46546C67  # "glTF"
GLB_VERSION = 2
CHUNK_JSON = 0x4E4F534A  # "JSON"
CHUNK_BIN = 0x004E4942   # "BIN\0"

COMPONENT_UNSIGNED_SHORT = 5123
COMPONENT_UNSIGNED_INT = 5125
COMPONENT_FLOAT = 5126

TARGET_ARRAY_BUFFER = 34962
TARGET_ELEMENT_ARRAY_BUFFER = 34963

# CI safety guardrails (CPU-only SwiftShader WebGL)
MAX_VERTICES = 12_000
MAX_TRIANGLES = 20_000
MAX_BBOX_EXTENT = 12.0
MIN_BBOX_EXTENT = 0.05

PROCEDURAL_PROP_KINDS = (
    "globe",
    "ring",
    "gauge",
    "cutaway",
    "terrain",
    "tower",
    "diagram_cube",
)

HUMAN_KEYWORDS = frozenset({
    "human",
    "person",
    "people",
    "character",
    "man",
    "men",
    "woman",
    "women",
    "boy",
    "girl",
    "child",
    "kid",
    "baby",
    "face",
    "head",
    "skull",
    "skeleton",
    "hand",
    "hands",
    "finger",
    "arm",
    "arms",
    "leg",
    "legs",
    "foot",
    "feet",
    "torso",
    "body",
    "anatomy",
    "avatar",
    "silhouette",
    "doctor",
    "scientist",
    "astronaut",
    "soldier",
    "runner",
    "walker",
    "pilot",
    "worker",
    "crowd",
    "actor",
    "athlete",
    "driver",
    "hiker",
    "diver",
    "corpse",
    "rider",
    "player",
})

# Explicit motif/keyword -> safe non-human prop archetype mappings
PROP_KEYWORD_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("cutaway", ("cutaway", "cross section", "cross-section", "layers", "mantle", "core", "interior", "inside earth", "crust", "slice", "shell")),
    ("globe", ("globe", "earth", "planet", "world", "orbit", "sphere", "moon", "mars", "atmosphere", "equator", "spin", "rotation")),
    ("ring", ("ring", "torus", "halo", "portal", "loop", "saturn", "collider", "magnet", "accelerator", "cycle", "orbital")),
    ("gauge", ("gauge", "meter", "dial", "speedometer", "pressure", "clock", "timer", "rpm", "mph", "percent", "temperature", "radar", "measure")),
    ("terrain", ("terrain", "mountain", "valley", "canyon", "landscape", "ridge", "island", "crater", "wave", "ocean floor", "desert", "cliff", "peak", "ground")),
    ("tower", ("tower", "skyscraper", "building", "antenna", "rocket", "launch", "pillar", "beacon", "lighthouse", "bridge", "monument", "structure", "dam")),
    ("diagram_cube", ("cube", "diagram", "block", "module", "node", "stack", "system", "grid", "circuit", "chip", "matrix", "lock", "shield", "scale", "atom", "box")),
]


@dataclass
class MeshPart:
    name: str
    positions: list[tuple[float, float, float]]
    normals: list[tuple[float, float, float]]
    indices: list[int]
    color: tuple[float, float, float, float]
    metallic: float = 0.1
    roughness: float = 0.65


def _hex_to_rgba(hex_color: str, fallback: tuple[float, float, float, float] = (0.98, 0.80, 0.08, 1.0)) -> tuple[float, float, float, float]:
    raw = str(hex_color or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6:
        return fallback
    try:
        r = int(raw[0:2], 16) / 255.0
        g = int(raw[2:4], 16) / 255.0
        b = int(raw[4:6], 16) / 255.0
        # Convert sRGB hex -> linear approximation for glTF baseColorFactor
        def to_lin(c: float) -> float:
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        return (round(to_lin(r), 4), round(to_lin(g), 4), round(to_lin(b), 4), 1.0)
    except ValueError:
        return fallback


def _v_sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if ln < 1e-8:
        return (0.0, 1.0, 0.0)
    return (v[0] / ln, v[1] / ln, v[2] / ln)


def _transform_part(
    part: MeshPart,
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rot_x: float = 0.0,
    rot_y: float = 0.0,
    rot_z: float = 0.0,
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> MeshPart:
    cx, sx = math.cos(rot_x), math.sin(rot_x)
    cy, sy = math.cos(rot_y), math.sin(rot_y)
    cz, sz = math.cos(rot_z), math.sin(rot_z)

    def xform_vec(v: tuple[float, float, float], is_normal: bool = False) -> tuple[float, float, float]:
        x, y, z = v if is_normal else (v[0] * scale[0], v[1] * scale[1], v[2] * scale[2])
        # Rx
        y1 = y * cx - z * sx
        z1 = y * sx + z * cx
        x1 = x
        # Ry
        x2 = x1 * cy + z1 * sy
        z2 = -x1 * sy + z1 * cy
        y2 = y1
        # Rz
        x3 = x2 * cz - y2 * sz
        y3 = x2 * sz + y2 * cz
        z3 = z2
        if is_normal:
            return _v_norm((x3, y3, z3))
        return (x3 + offset[0], y3 + offset[1], z3 + offset[2])

    return MeshPart(
        name=part.name,
        positions=[xform_vec(p, False) for p in part.positions],
        normals=[xform_vec(n, True) for n in part.normals],
        indices=list(part.indices),
        color=part.color,
        metallic=part.metallic,
        roughness=part.roughness,
    )


# ---------------------------------------------------------------------------
# Pure-Python Primitive Builders (smooth normals, clean winding)
# ---------------------------------------------------------------------------

def _make_sphere(
    name: str,
    radius: float,
    color: tuple[float, float, float, float],
    lat_segs: int = 16,
    lon_segs: int = 24,
    phi_max: float = 2.0 * math.pi,
    metallic: float = 0.08,
    roughness: float = 0.65,
) -> MeshPart:
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[int] = []
    for i in range(lat_segs + 1):
        v = i / lat_segs
        theta = v * math.pi
        sin_t, cos_t = math.sin(theta), math.cos(theta)
        for j in range(lon_segs + 1):
            u = j / lon_segs
            phi = u * phi_max
            nx = sin_t * math.cos(phi)
            ny = cos_t
            nz = sin_t * math.sin(phi)
            positions.append((radius * nx, radius * ny, radius * nz))
            normals.append((nx, ny, nz))
    stride = lon_segs + 1
    for i in range(lat_segs):
        for j in range(lon_segs):
            a = i * stride + j
            b = a + stride
            c = b + 1
            d = a + 1
            if i != 0:
                indices.extend([a, d, b])
            if i != lat_segs - 1:
                indices.extend([d, c, b])
    return MeshPart(name, positions, normals, indices, color, metallic, roughness)


def _make_box(
    name: str,
    sx: float,
    sy: float,
    sz: float,
    color: tuple[float, float, float, float],
    metallic: float = 0.12,
    roughness: float = 0.62,
) -> MeshPart:
    hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
    faces = [
        ((0, 0, 1), [(-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]),
        ((0, 0, -1), [(hx, -hy, -hz), (-hx, -hy, -hz), (-hx, hy, -hz), (hx, hy, -hz)]),
        ((1, 0, 0), [(hx, -hy, hz), (hx, -hy, -hz), (hx, hy, -hz), (hx, hy, hz)]),
        ((-1, 0, 0), [(-hx, -hy, -hz), (-hx, -hy, hz), (-hx, hy, hz), (-hx, hy, -hz)]),
        ((0, 1, 0), [(-hx, hy, hz), (hx, hy, hz), (hx, hy, -hz), (-hx, hy, -hz)]),
        ((0, -1, 0), [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, -hy, hz), (-hx, -hy, hz)]),
    ]
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[int] = []
    for n, verts in faces:
        base = len(positions)
        positions.extend(verts)
        normals.extend([n] * 4)
        indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])
    return MeshPart(name, positions, normals, indices, color, metallic, roughness)


def _make_cylinder(
    name: str,
    r_top: float,
    r_bot: float,
    height: float,
    segs: int,
    color: tuple[float, float, float, float],
    metallic: float = 0.25,
    roughness: float = 0.45,
) -> MeshPart:
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[int] = []
    hy = height * 0.5
    slope = (r_bot - r_top) / max(height, 1e-5)

    # Side ring
    side_base = len(positions)
    for i in range(segs + 1):
        ang = (i / segs) * 2.0 * math.pi
        ca, sa = math.cos(ang), math.sin(ang)
        n = _v_norm((ca, slope, sa))
        positions.append((r_bot * ca, -hy, r_bot * sa))
        normals.append(n)
        positions.append((r_top * ca, hy, r_top * sa))
        normals.append(n)
    for i in range(segs):
        a = side_base + i * 2
        b = a + 1
        c = a + 3
        d = a + 2
        indices.extend([a, d, b, d, c, b])

    # Top cap
    if r_top > 1e-4:
        tc = len(positions)
        positions.append((0.0, hy, 0.0))
        normals.append((0.0, 1.0, 0.0))
        for i in range(segs + 1):
            ang = (i / segs) * 2.0 * math.pi
            positions.append((r_top * math.cos(ang), hy, r_top * math.sin(ang)))
            normals.append((0.0, 1.0, 0.0))
        for i in range(segs):
            indices.extend([tc, tc + i + 2, tc + i + 1])

    # Bottom cap
    if r_bot > 1e-4:
        bc = len(positions)
        positions.append((0.0, -hy, 0.0))
        normals.append((0.0, -1.0, 0.0))
        for i in range(segs + 1):
            ang = (i / segs) * 2.0 * math.pi
            positions.append((r_bot * math.cos(ang), -hy, r_bot * math.sin(ang)))
            normals.append((0.0, -1.0, 0.0))
        for i in range(segs):
            indices.extend([bc, bc + i + 1, bc + i + 2])

    return MeshPart(name, positions, normals, indices, color, metallic, roughness)


def _make_torus(
    name: str,
    major_r: float,
    minor_r: float,
    major_segs: int,
    minor_segs: int,
    color: tuple[float, float, float, float],
    arc_max: float = 2.0 * math.pi,
    metallic: float = 0.4,
    roughness: float = 0.35,
) -> MeshPart:
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[int] = []
    for i in range(major_segs + 1):
        u = (i / major_segs) * arc_max
        cu, su = math.cos(u), math.sin(u)
        for j in range(minor_segs + 1):
            v = (j / minor_segs) * 2.0 * math.pi
            cv, sv = math.cos(v), math.sin(v)
            x = (major_r + minor_r * cv) * cu
            y = minor_r * sv
            z = (major_r + minor_r * cv) * su
            nx = cv * cu
            ny = sv
            nz = cv * su
            positions.append((x, y, z))
            normals.append(_v_norm((nx, ny, nz)))
    stride = minor_segs + 1
    for i in range(major_segs):
        for j in range(minor_segs):
            a = i * stride + j
            b = a + stride
            c = b + 1
            d = a + 1
            indices.extend([a, b, d, b, c, d])
    return MeshPart(name, positions, normals, indices, color, metallic, roughness)


def _make_terrain_grid(
    name: str,
    size: float,
    segs: int,
    seed: int,
    color: tuple[float, float, float, float],
) -> MeshPart:
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    indices: list[int] = []
    half = size * 0.5
    phase = (seed % 97) * 0.37

    def h(x: float, z: float) -> float:
        r = math.sqrt(x * x + z * z) / max(half, 1e-4)
        ridge = 0.24 * math.sin(x * 3.1 + phase) * math.cos(z * 2.7 - phase * 0.5)
        peak = 0.38 * math.exp(-((x - 0.18) ** 2 + (z + 0.12) ** 2) * 3.6)
        peak2 = 0.26 * math.exp(-((x + 0.34) ** 2 + (z - 0.26) ** 2) * 5.0)
        falloff = max(0.0, 1.0 - max(0.0, r - 0.65) * 1.4)
        return (ridge + peak + peak2) * falloff

    grid_pts: list[list[tuple[float, float, float]]] = []
    for iz in range(segs + 1):
        row: list[tuple[float, float, float]] = []
        z = -half + (iz / segs) * size
        for ix in range(segs + 1):
            x = -half + (ix / segs) * size
            row.append((x, h(x, z), z))
        grid_pts.append(row)

    for iz in range(segs + 1):
        for ix in range(segs + 1):
            p = grid_pts[iz][ix]
            positions.append(p)
            eps = size / segs
            hl = h(p[0] - eps, p[2])
            hr = h(p[0] + eps, p[2])
            hd = h(p[0], p[2] - eps)
            hu = h(p[0], p[2] + eps)
            normals.append(_v_norm((hl - hr, 2.0 * eps, hd - hu)))

    stride = segs + 1
    for iz in range(segs):
        for ix in range(segs):
            a = iz * stride + ix
            b = a + 1
            c = a + stride
            d = c + 1
            indices.extend([a, c, b, b, c, d])
    return MeshPart(name, positions, normals, indices, color, metallic=0.05, roughness=0.88)


# ---------------------------------------------------------------------------
# Composite Multi-Part Prop Archetypes (3–12 distinct parts each)
# ---------------------------------------------------------------------------

def _build_archetype_parts(kind: str, accent_hex: str, seed: int) -> list[MeshPart]:
    accent = _hex_to_rgba(accent_hex, (0.98, 0.80, 0.08, 1.0))
    slate_dark = _hex_to_rgba("#1E293B")
    slate_mid = _hex_to_rgba("#475569")
    sky = _hex_to_rgba("#38BDF8")
    ocean = _hex_to_rgba("#0284C7")
    emerald = _hex_to_rgba("#22C55E")
    crimson = _hex_to_rgba("#EF4444")
    cream = _hex_to_rgba("#E2E8F0")
    warm_core = _hex_to_rgba("#F97316")

    if kind == "globe":
        parts = [
            _make_sphere("globe_core", 0.72, ocean, lat_segs=16, lon_segs=24, metallic=0.08, roughness=0.62),
            _transform_part(
                _make_torus("globe_equator", 0.92, 0.032, 28, 10, accent, metallic=0.55, roughness=0.28),
                rot_x=0.35,
                rot_z=0.2,
            ),
            _transform_part(
                _make_torus("globe_meridian", 0.85, 0.025, 24, 8, sky, metallic=0.45, roughness=0.32),
                rot_x=1.45,
                rot_y=0.6,
            ),
            _transform_part(
                _make_cylinder("globe_axis", 0.028, 0.028, 1.92, 10, cream, metallic=0.75, roughness=0.25),
                rot_z=0.38,
            ),
            _transform_part(
                _make_cylinder("globe_base", 0.34, 0.48, 0.14, 16, slate_dark, metallic=0.2, roughness=0.78),
                offset=(0.0, -0.98, 0.0),
            ),
            _transform_part(
                _make_sphere("globe_satellite", 0.10, accent, lat_segs=10, lon_segs=12, metallic=0.65, roughness=0.22),
                offset=(0.88, 0.25, 0.22),
            ),
        ]
        # Simple low-poly landmass caps around sphere surface
        for idx, (ox, oy, oz) in enumerate([(0.35, 0.26, 0.56), (-0.42, 0.18, 0.50), (0.14, -0.34, 0.60)]):
            parts.append(
                _transform_part(
                    _make_sphere(f"globe_land_{idx}", 0.22 - idx * 0.02, emerald, lat_segs=8, lon_segs=10, metallic=0.04, roughness=0.88),
                    offset=(ox, oy, oz),
                    scale=(1.2, 0.85, 0.45),
                )
            )
        return parts

    if kind == "ring":
        parts = [
            _make_torus("ring_outer", 0.78, 0.14, 30, 14, accent, metallic=0.65, roughness=0.26),
            _make_torus("ring_inner", 0.60, 0.05, 28, 10, sky, metallic=0.35, roughness=0.42),
            _transform_part(
                _make_cylinder("ring_hub", 0.18, 0.18, 0.22, 16, slate_dark, metallic=0.3, roughness=0.7),
                rot_x=math.pi * 0.5,
            ),
        ]
        for i in range(6):
            ang = (i / 6.0) * 2.0 * math.pi
            parts.append(
                _transform_part(
                    _make_box(f"ring_node_{i}", 0.16, 0.16, 0.24, cream if i % 2 == 0 else sky, metallic=0.55, roughness=0.3),
                    offset=(math.cos(ang) * 0.78, 0.0, math.sin(ang) * 0.78),
                    rot_y=-ang,
                )
            )
        return parts

    if kind == "gauge":
        parts = [
            _transform_part(
                _make_cylinder("gauge_housing", 0.82, 0.86, 0.22, 24, slate_dark, metallic=0.4, roughness=0.55),
                rot_x=math.pi * 0.5,
            ),
            _transform_part(
                _make_cylinder("gauge_face", 0.72, 0.72, 0.06, 24, cream, metallic=0.05, roughness=0.82),
                offset=(0.0, 0.0, 0.09),
                rot_x=math.pi * 0.5,
            ),
            _transform_part(
                _make_torus("gauge_arc_low", 0.56, 0.055, 10, 8, emerald, arc_max=1.35, metallic=0.1, roughness=0.55),
                offset=(0.0, 0.0, 0.13),
                rot_x=math.pi * 0.5,
                rot_y=0.0,
                rot_z=math.pi * 0.12,
            ),
            _transform_part(
                _make_torus("gauge_arc_mid", 0.56, 0.055, 10, 8, accent, arc_max=1.15, metallic=0.15, roughness=0.45),
                offset=(0.0, 0.0, 0.135),
                rot_x=math.pi * 0.5,
                rot_z=math.pi * 0.58,
            ),
            _transform_part(
                _make_torus("gauge_arc_high", 0.56, 0.055, 10, 8, crimson, arc_max=1.05, metallic=0.15, roughness=0.45),
                offset=(0.0, 0.0, 0.14),
                rot_x=math.pi * 0.5,
                rot_z=math.pi * 0.96,
            ),
            _transform_part(
                _make_box("gauge_needle", 0.065, 0.58, 0.04, crimson, metallic=0.35, roughness=0.3),
                offset=(0.14, 0.16, 0.18),
                rot_z=-0.72 + ((seed % 7) * 0.1),
            ),
            _transform_part(
                _make_cylinder("gauge_cap", 0.12, 0.13, 0.10, 14, slate_dark, metallic=0.75, roughness=0.25),
                offset=(0.0, 0.0, 0.17),
                rot_x=math.pi * 0.5,
            ),
            _transform_part(
                _make_box("gauge_stand", 0.96, 0.16, 0.42, slate_mid, metallic=0.25, roughness=0.75),
                offset=(0.0, -0.88, 0.0),
            ),
        ]
        return parts

    if kind == "cutaway":
        parts = [
            # Three-quarter outer crust shell showing interior layers
            _make_sphere("cutaway_outer", 0.85, ocean, lat_segs=16, lon_segs=20, phi_max=1.5 * math.pi, metallic=0.05, roughness=0.78),
            _make_sphere("cutaway_mantle", 0.64, warm_core, lat_segs=14, lon_segs=18, phi_max=1.65 * math.pi, metallic=0.08, roughness=0.62),
            _make_sphere("cutaway_core", 0.34, accent, lat_segs=14, lon_segs=16, metallic=0.55, roughness=0.24),
            _transform_part(
                _make_torus("cutaway_rim_ring", 0.84, 0.03, 24, 8, cream, metallic=0.3, roughness=0.5),
                rot_x=math.pi * 0.5,
            ),
            _transform_part(
                _make_cylinder("cutaway_pin", 0.025, 0.025, 1.15, 8, sky, metallic=0.7, roughness=0.22),
                offset=(0.45, 0.45, 0.0),
                rot_z=-0.78,
            ),
            _transform_part(
                _make_sphere("cutaway_pin_tip", 0.075, sky, lat_segs=8, lon_segs=10, metallic=0.6, roughness=0.25),
                offset=(0.86, 0.86, 0.0),
            ),
        ]
        return parts

    if kind == "terrain":
        parts = [
            _transform_part(
                _make_terrain_grid("terrain_surface", 1.72, 16, seed, emerald),
                offset=(0.0, -0.18, 0.0),
            ),
            _transform_part(
                _make_box("terrain_slab", 1.72, 0.28, 1.72, slate_dark, metallic=0.05, roughness=0.92),
                offset=(0.0, -0.34, 0.0),
            ),
            _transform_part(
                _make_cylinder("terrain_peak_main", 0.02, 0.34, 0.58, 7, slate_mid, metallic=0.04, roughness=0.9),
                offset=(0.18, 0.26, -0.12),
            ),
            _transform_part(
                _make_cylinder("terrain_peak_cap", 0.02, 0.14, 0.22, 7, cream, metallic=0.05, roughness=0.75),
                offset=(0.18, 0.46, -0.12),
            ),
            _transform_part(
                _make_cylinder("terrain_peak_side", 0.02, 0.24, 0.42, 6, warm_core, metallic=0.08, roughness=0.82),
                offset=(-0.36, 0.14, 0.28),
            ),
            _transform_part(
                _make_torus("terrain_scan_ring", 0.96, 0.022, 28, 8, accent, metallic=0.5, roughness=0.3),
                offset=(0.0, -0.12, 0.0),
            ),
        ]
        return parts

    if kind == "tower":
        parts = [
            _transform_part(
                _make_cylinder("tower_plinth", 0.58, 0.72, 0.18, 8, slate_dark, metallic=0.15, roughness=0.85),
                offset=(0.0, -0.86, 0.0),
            ),
            _transform_part(
                _make_cylinder("tower_shaft_lower", 0.26, 0.42, 0.78, 12, slate_mid, metallic=0.35, roughness=0.58),
                offset=(0.0, -0.38, 0.0),
            ),
            _transform_part(
                _make_cylinder("tower_deck_mid", 0.44, 0.38, 0.14, 12, sky, metallic=0.55, roughness=0.32),
                offset=(0.0, 0.08, 0.0),
            ),
            _transform_part(
                _make_cylinder("tower_shaft_upper", 0.16, 0.24, 0.62, 12, cream, metallic=0.35, roughness=0.45),
                offset=(0.0, 0.44, 0.0),
            ),
            _transform_part(
                _make_cylinder("tower_deck_top", 0.30, 0.22, 0.12, 12, accent, metallic=0.65, roughness=0.25),
                offset=(0.0, 0.72, 0.0),
            ),
            _transform_part(
                _make_cylinder("tower_spire", 0.015, 0.06, 0.48, 8, cream, metallic=0.85, roughness=0.2),
                offset=(0.0, 1.02, 0.0),
            ),
            _transform_part(
                _make_sphere("tower_beacon", 0.085, crimson, lat_segs=10, lon_segs=12, metallic=0.25, roughness=0.22),
                offset=(0.0, 1.28, 0.0),
            ),
        ]
        return parts

    # Default safe non-human prop: diagram_cube (layered modular system diagram)
    parts = [
        _transform_part(
            _make_box("diag_plate_bot", 1.18, 0.16, 1.18, slate_dark, metallic=0.2, roughness=0.78),
            offset=(0.0, -0.52, 0.0),
        ),
        _transform_part(
            _make_box("diag_plate_mid", 0.96, 0.16, 0.96, sky, metallic=0.35, roughness=0.42),
            offset=(0.0, 0.0, 0.0),
        ),
        _transform_part(
            _make_box("diag_plate_top", 0.72, 0.18, 0.72, accent, metallic=0.62, roughness=0.26),
            offset=(0.0, 0.50, 0.0),
        ),
    ]
    for idx, (cx, cz) in enumerate([(-0.42, -0.42), (0.42, -0.42), (-0.42, 0.42), (0.42, 0.42)]):
        parts.append(
            _transform_part(
                _make_cylinder(f"diag_pillar_{idx}", 0.045, 0.045, 1.05, 8, cream, metallic=0.72, roughness=0.28),
                offset=(cx, -0.02, cz),
            )
        )
    parts.append(
        _transform_part(
            _make_sphere("diag_core_node", 0.16, warm_core, lat_segs=10, lon_segs=12, metallic=0.45, roughness=0.3),
            offset=(0.0, 0.80, 0.0),
        )
    )
    return parts


# ---------------------------------------------------------------------------
# glTF 2.0 Binary (.glb) Packer & Strict CI Validator
# ---------------------------------------------------------------------------

def _pad4(data: bytes, fill: bytes = b"\x00") -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + fill * (4 - rem)


def write_glb_from_parts(parts: list[MeshPart], out_path: Path, prop_name: str) -> None:
    bin_blob = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []

    def append_bytes(raw: bytes, target: int) -> int:
        while len(bin_blob) % 4 != 0:
            bin_blob.append(0)
        offset = len(bin_blob)
        bin_blob.extend(raw)
        bv_idx = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": offset,
            "byteLength": len(raw),
            "target": target,
        })
        return bv_idx

    for idx, part in enumerate(parts):
        if not part.positions or not part.indices:
            continue
        pos_flat = struct.pack(f"<{len(part.positions) * 3}f", *[c for p in part.positions for c in p])
        norm_flat = struct.pack(f"<{len(part.normals) * 3}f", *[c for n in part.normals for c in n])
        use_u32 = max(part.indices) >= 65535
        if use_u32:
            idx_flat = struct.pack(f"<{len(part.indices)}I", *part.indices)
            idx_comp = COMPONENT_UNSIGNED_INT
        else:
            idx_flat = struct.pack(f"<{len(part.indices)}H", *part.indices)
            idx_comp = COMPONENT_UNSIGNED_SHORT

        xs = [p[0] for p in part.positions]
        ys = [p[1] for p in part.positions]
        zs = [p[2] for p in part.positions]
        pos_min = [round(min(xs), 6), round(min(ys), 6), round(min(zs), 6)]
        pos_max = [round(max(xs), 6), round(max(ys), 6), round(max(zs), 6)]

        bv_pos = append_bytes(pos_flat, TARGET_ARRAY_BUFFER)
        bv_norm = append_bytes(norm_flat, TARGET_ARRAY_BUFFER)
        bv_idx = append_bytes(idx_flat, TARGET_ELEMENT_ARRAY_BUFFER)

        acc_pos = len(accessors)
        accessors.append({
            "bufferView": bv_pos,
            "componentType": COMPONENT_FLOAT,
            "count": len(part.positions),
            "type": "VEC3",
            "min": pos_min,
            "max": pos_max,
        })
        acc_norm = len(accessors)
        accessors.append({
            "bufferView": bv_norm,
            "componentType": COMPONENT_FLOAT,
            "count": len(part.normals),
            "type": "VEC3",
        })
        acc_idx = len(accessors)
        accessors.append({
            "bufferView": bv_idx,
            "componentType": idx_comp,
            "count": len(part.indices),
            "type": "SCALAR",
        })

        mat_idx = len(materials)
        materials.append({
            "name": f"{part.name}_mat",
            "pbrMetallicRoughness": {
                "baseColorFactor": list(part.color),
                "metallicFactor": round(max(0.0, min(1.0, part.metallic)), 3),
                "roughnessFactor": round(max(0.0, min(1.0, part.roughness)), 3),
            },
            "doubleSided": True,
        })

        mesh_idx = len(meshes)
        meshes.append({
            "name": part.name,
            "primitives": [{
                "attributes": {
                    "POSITION": acc_pos,
                    "NORMAL": acc_norm,
                },
                "indices": acc_idx,
                "material": mat_idx,
            }],
        })
        nodes.append({"name": part.name, "mesh": mesh_idx})

    if not nodes:
        raise ValueError(f"Procedural prop '{prop_name}' produced zero mesh nodes.")

    # Root group node containing all parts
    root_idx = len(nodes)
    nodes.append({
        "name": prop_name,
        "children": list(range(root_idx)),
    })

    gltf = {
        "asset": {
            "version": "2.0",
            "generator": f"youtube-automate-procedural-props/{BUILDER_VERSION}",
        },
        "scene": 0,
        "scenes": [{"name": prop_name, "nodes": [root_idx]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_blob)}],
    }

    json_bytes = _pad4(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" ")
    bin_bytes = _pad4(bytes(bin_blob), b"\x00")
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = struct.pack("<III", GLB_MAGIC, GLB_VERSION, total_len)
    json_hdr = struct.pack("<II", len(json_bytes), CHUNK_JSON)
    bin_hdr = struct.pack("<II", len(bin_bytes), CHUNK_BIN)
    out_path.write_bytes(header + json_hdr + json_bytes + bin_hdr + bin_bytes)


def validate_glb_file(
    glb_path: Path,
    max_vertices: int = MAX_VERTICES,
    max_triangles: int = MAX_TRIANGLES,
    max_extent: float = MAX_BBOX_EXTENT,
    min_extent: float = MIN_BBOX_EXTENT,
) -> dict[str, Any]:
    """Validate glTF 2.0 binary structure, vertex/triangle budgets, finiteness, and bbox bounds."""
    if not glb_path.is_file():
        return {"valid": False, "reason": f"File missing: {glb_path}"}
    raw = glb_path.read_bytes()
    if len(raw) < 28:
        return {"valid": False, "reason": "GLB file too small (< 28 bytes)."}

    magic, version, declared_len = struct.unpack_from("<III", raw, 0)
    if magic != GLB_MAGIC or version != GLB_VERSION:
        return {"valid": False, "reason": f"Invalid GLB header (magic={hex(magic)}, version={version})."}
    if declared_len > len(raw):
        return {"valid": False, "reason": f"Truncated GLB (declared={declared_len}, actual={len(raw)})."}

    pos = 12
    gltf_json: dict[str, Any] | None = None
    bin_data = b""
    while pos + 8 <= declared_len:
        chunk_len, chunk_type = struct.unpack_from("<II", raw, pos)
        pos += 8
        chunk_payload = raw[pos:pos + chunk_len]
        pos += chunk_len
        if chunk_type == CHUNK_JSON:
            try:
                gltf_json = json.loads(chunk_payload.decode("utf-8").strip())
            except Exception as exc:
                return {"valid": False, "reason": f"Invalid JSON chunk: {exc}"}
        elif chunk_type == CHUNK_BIN:
            bin_data = chunk_payload

    if not isinstance(gltf_json, dict):
        return {"valid": False, "reason": "Missing glTF JSON chunk."}

    accessors = gltf_json.get("accessors") or []
    buffer_views = gltf_json.get("bufferViews") or []
    meshes = gltf_json.get("meshes") or []
    if not meshes:
        return {"valid": False, "reason": "GLB contains zero meshes."}

    total_vertices = 0
    total_triangles = 0
    bmin = [float("inf"), float("inf"), float("inf")]
    bmax = [float("-inf"), float("-inf"), float("-inf")]

    for mesh in meshes:
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            pos_idx = attrs.get("POSITION")
            if pos_idx is None or pos_idx >= len(accessors):
                return {"valid": False, "reason": "Mesh primitive missing valid POSITION accessor."}
            pos_acc = accessors[pos_idx]
            v_count = int(pos_acc.get("count") or 0)
            total_vertices += v_count

            # Inspect actual binary vertex coordinates for NaN/Inf and exact bounding box
            bv_idx = pos_acc.get("bufferView")
            if bv_idx is not None and bv_idx < len(buffer_views) and bin_data:
                bv = buffer_views[bv_idx]
                byte_off = int(bv.get("byteOffset") or 0) + int(pos_acc.get("byteOffset") or 0)
                byte_len = int(bv.get("byteLength") or 0)
                if byte_off + v_count * 12 <= len(bin_data) and byte_len >= v_count * 12:
                    floats = struct.unpack_from(f"<{v_count * 3}f", bin_data, byte_off)
                    for i in range(0, len(floats), 3):
                        x, y, z = floats[i], floats[i + 1], floats[i + 2]
                        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                            return {"valid": False, "reason": "Non-finite vertex coordinate (NaN/Inf) detected."}
                        if x < bmin[0]: bmin[0] = x
                        if y < bmin[1]: bmin[1] = y
                        if z < bmin[2]: bmin[2] = z
                        if x > bmax[0]: bmax[0] = x
                        if y > bmax[1]: bmax[1] = y
                        if z > bmax[2]: bmax[2] = z
            else:
                acc_min = pos_acc.get("min")
                acc_max = pos_acc.get("max")
                if isinstance(acc_min, list) and len(acc_min) == 3 and isinstance(acc_max, list) and len(acc_max) == 3:
                    for k in range(3):
                        bmin[k] = min(bmin[k], float(acc_min[k]))
                        bmax[k] = max(bmax[k], float(acc_max[k]))

            idx_acc_id = prim.get("indices")
            if idx_acc_id is not None and idx_acc_id < len(accessors):
                total_triangles += int(accessors[idx_acc_id].get("count") or 0) // 3
            else:
                total_triangles += v_count // 3

    if total_vertices <= 0 or total_triangles <= 0:
        return {"valid": False, "reason": f"Empty geometry (verts={total_vertices}, tris={total_triangles})."}
    if total_vertices > max_vertices:
        return {"valid": False, "reason": f"Vertex budget exceeded ({total_vertices} > {max_vertices})."}
    if total_triangles > max_triangles:
        return {"valid": False, "reason": f"Triangle budget exceeded ({total_triangles} > {max_triangles})."}
    if not all(math.isfinite(v) for v in (*bmin, *bmax)):
        return {"valid": False, "reason": "Invalid bounding box (could not compute finite bounds)."}

    size = [round(bmax[k] - bmin[k], 4) for k in range(3)]
    max_dim = max(size)
    if max_dim < min_extent:
        return {"valid": False, "reason": f"Bounding box degenerate (max_dim={max_dim:.4f} < {min_extent})."}
    if max_dim > max_extent:
        return {"valid": False, "reason": f"Bounding box too large (max_dim={max_dim:.4f} > {max_extent})."}

    return {
        "valid": True,
        "vertices": total_vertices,
        "triangles": total_triangles,
        "bbox_min": [round(v, 4) for v in bmin],
        "bbox_max": [round(v, 4) for v in bmax],
        "bbox_size": size,
        "bytes": len(raw),
    }


# ---------------------------------------------------------------------------
# Classification, Human Guardrail & Public Procedural Builder API
# ---------------------------------------------------------------------------

def is_human_character_beat(spec: dict[str, Any]) -> bool:
    """Return True if the beat requests a human/character/anatomy subject.
    Never run freeform procedural 3D generation on human beats.
    """
    explicit = spec.get("is_human")
    if explicit is True:
        return True
    text = " ".join([
        str(spec.get("model_id") or ""),
        str(spec.get("motif_id") or ""),
        str(spec.get("onscreen_label") or ""),
        str(spec.get("prop_kind") or ""),
        str(spec.get("narration") or ""),
    ]).lower()
    tokens = set(re.findall(r"[a-z]+", text))
    # Prioritize explicit model_id / motif_id / prop_kind checks so incidental words
    # like "your body feels heavy" don't suppress a globe if model_id is explicitly "globe".
    primary_text = " ".join([
        str(spec.get("model_id") or ""),
        str(spec.get("motif_id") or ""),
        str(spec.get("prop_kind") or ""),
    ]).lower()
    primary_tokens = set(re.findall(r"[a-z]+", primary_text))
    if primary_tokens & HUMAN_KEYWORDS:
        return True
    if primary_tokens & set(PROCEDURAL_PROP_KINDS):
        return False
    return bool(tokens & HUMAN_KEYWORDS)


def classify_procedural_kind(spec: dict[str, Any]) -> str | None:
    """Map a non-human beat spec to one of the deterministic procedural archetypes."""
    explicit = str(spec.get("prop_kind") or "").strip().lower()
    if explicit in PROCEDURAL_PROP_KINDS:
        return explicit

    if is_human_character_beat(spec):
        return None

    primary = " ".join([
        str(spec.get("model_id") or ""),
        str(spec.get("motif_id") or ""),
        str(spec.get("onscreen_label") or ""),
    ]).lower()
    full_text = f"{primary} {str(spec.get('narration') or '').lower()}"

    for kind, keywords in PROP_KEYWORD_RULES:
        for kw in keywords:
            if kw in primary:
                return kind
    for kind, keywords in PROP_KEYWORD_RULES:
        for kw in keywords:
            if kw in full_text:
                return kind

    # Safe fallback for non-human diagram layouts
    layout = str(spec.get("layout") or "").lower()
    if layout == "meter_stat":
        return "gauge"
    if layout == "diagram_callout":
        return "diagram_cube"
    return "diagram_cube"


def build_procedural_prop(
    spec: dict[str, Any],
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Deterministic procedural prop builder with hash-based caching and CI validation.

    Returns a dictionary:
      {
        "ok": bool,
        "kind": str | None,
        "path": Path | None,
        "hash": str,
        "cache_hit": bool,
        "stats": dict,       # vertex/triangle counts & bounding box
        "reason": str,       # populated when ok=False
      }
    """
    if is_human_character_beat(spec):
        return {
            "ok": False,
            "kind": None,
            "path": None,
            "hash": "",
            "cache_hit": False,
            "stats": {},
            "reason": "Human/character beat blocked from procedural 3D anatomy generation; use ./assets/rigs/ or 2D silhouette fallback.",
        }

    kind = classify_procedural_kind(spec)
    if not kind or kind not in PROCEDURAL_PROP_KINDS:
        return {
            "ok": False,
            "kind": None,
            "path": None,
            "hash": "",
            "cache_hit": False,
            "stats": {},
            "reason": "No safe non-human procedural archetype matched.",
        }

    accent_hex = str(spec.get("accent_color") or "#FACC15").strip().upper()
    seed_raw = str(spec.get("seed") or spec.get("model_id") or spec.get("motif_id") or kind)
    seed_int = int(hashlib.sha256(seed_raw.encode("utf-8")).hexdigest()[:8], 16)

    canonical_key = json.dumps(
        {
            "builder_version": BUILDER_VERSION,
            "kind": kind,
            "accent_color": accent_hex,
            "seed": seed_int,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    prop_hash = hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()[:12]

    out_dir = Path(cache_dir) if cache_dir is not None else Path("assets/models/generated")
    out_dir.mkdir(parents=True, exist_ok=True)
    glb_path = out_dir / f"proc_{kind}_{prop_hash}.glb"
    meta_path = out_dir / f"proc_{kind}_{prop_hash}.meta.json"

    if glb_path.is_file() and glb_path.stat().st_size > 0:
        stats = validate_glb_file(glb_path)
        if stats.get("valid"):
            return {
                "ok": True,
                "kind": kind,
                "path": glb_path,
                "hash": prop_hash,
                "cache_hit": True,
                "stats": stats,
                "reason": "",
            }

    parts = _build_archetype_parts(kind, accent_hex, seed_int)
    write_glb_from_parts(parts, glb_path, prop_name=f"proc_{kind}")
    stats = validate_glb_file(glb_path)
    if not stats.get("valid"):
        glb_path.unlink(missing_ok=True)
        return {
            "ok": False,
            "kind": kind,
            "path": None,
            "hash": prop_hash,
            "cache_hit": False,
            "stats": stats,
            "reason": f"Generated GLB failed CI validation: {stats.get('reason')}",
        }

    meta = {
        "builder_version": BUILDER_VERSION,
        "kind": kind,
        "hash": prop_hash,
        "accent_color": accent_hex,
        "seed": seed_int,
        "validation": stats,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "kind": kind,
        "path": glb_path,
        "hash": prop_hash,
        "cache_hit": False,
        "stats": stats,
        "reason": "",
    }


def resolve_beat_3d_asset(
    spec: dict[str, Any],
    models_dir: Path,
    rigs_dir: Path,
    generated_cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Enforce the exact Shorts asset resolution order:
      1. Check `./assets/models/<model_id>.glb` (or `.gltf`) first.
      2. If missing and beat is human/character -> check `./assets/rigs/<id>.glb|.gltf`;
         if missing, return clean 2D silhouette fallback (NO procedural anatomy).
      3. If missing and beat is non-human prop/diagram -> call `build_procedural_prop(spec)`.
      4. Validate vertex/triangle budgets & bbox before allowing render; otherwise fall back to 2D.
    """
    raw_model_id = str(spec.get("model_id") or "").strip()
    motif_id = str(spec.get("motif_id") or "").strip()
    candidates: list[str] = []
    if raw_model_id:
        candidates.append(raw_model_id)
        if not raw_model_id.lower().endswith((".glb", ".gltf")):
            candidates.append(f"{raw_model_id}.glb")
            candidates.append(f"{raw_model_id}.gltf")
    if motif_id:
        candidates.append(f"{motif_id}.glb")
        candidates.append(f"{motif_id}.gltf")

    # Step 1: Check ./assets/models/<model_id>.glb|.gltf first
    if models_dir.is_dir():
        for name in candidates:
            cand = models_dir / name
            if cand.is_file() and cand.stat().st_size > 0:
                if cand.suffix.lower() == ".glb":
                    stats = validate_glb_file(cand)
                    if not stats.get("valid"):
                        return {
                            "model_file": None,
                            "model_id": "",
                            "asset_source": "invalid_model_2d_fallback",
                            "is_human_beat": is_human_character_beat(spec),
                            "prop_kind": None,
                            "prop_hash": "",
                            "cache_hit": False,
                            "mesh_stats": stats,
                            "reason": f"Rejected local model '{cand.name}': {stats.get('reason')}",
                        }
                else:
                    stats = {"valid": True, "format": "gltf"}
                return {
                    "model_file": cand,
                    "model_id": cand.name,
                    "asset_source": "local_model",
                    "is_human_beat": is_human_character_beat(spec),
                    "prop_kind": None,
                    "prop_hash": "",
                    "cache_hit": True,
                    "mesh_stats": stats,
                    "reason": "",
                }

    # Step 2: Human/character beats require a rigged template in ./assets/rigs/
    if is_human_character_beat(spec):
        if rigs_dir.is_dir():
            for name in candidates:
                cand = rigs_dir / name
                if cand.is_file() and cand.stat().st_size > 0:
                    stats = validate_glb_file(cand) if cand.suffix.lower() == ".glb" else {"valid": True, "format": "gltf"}
                    if stats.get("valid"):
                        return {
                            "model_file": cand,
                            "model_id": cand.name,
                            "asset_source": "local_rig",
                            "is_human_beat": True,
                            "prop_kind": None,
                            "prop_hash": "",
                            "cache_hit": True,
                            "mesh_stats": stats,
                            "reason": "",
                        }
        return {
            "model_file": None,
            "model_id": "",
            "asset_source": "rig_missing_silhouette_2d",
            "is_human_beat": True,
            "prop_kind": None,
            "prop_hash": "",
            "cache_hit": False,
            "mesh_stats": {},
            "reason": "Human/character beat has no rigged template in ./assets/rigs/; using layered 2D silhouette motif scene.",
        }

    # Step 3: Guard against generic procedural glTF props on scale/orbital framing beats
    shot_framing = str(spec.get("shot_framing") or "").strip().lower()
    allow_gltf = spec.get("allow_procedural_gltf")
    if shot_framing in ("split_scale", "wide_earth") and allow_gltf is not True:
        return {
            "model_file": None,
            "model_id": "",
            "asset_source": "composited_layer_2d",
            "is_human_beat": is_human_character_beat(spec),
            "prop_kind": None,
            "prop_hash": "",
            "cache_hit": False,
            "mesh_stats": {},
            "reason": (
                f"shot_framing='{shot_framing}' suppresses generic procedural glTF props; "
                "using full-bleed composited backdrop/foreground layers."
            ),
        }

    # Step 4: Non-human prop/diagram -> deterministic cached procedural builder
    proc_dir = generated_cache_dir if generated_cache_dir is not None else (models_dir / "generated")
    built = build_procedural_prop(spec, cache_dir=proc_dir)
    if built.get("ok") and built.get("path") is not None:
        p: Path = built["path"]
        return {
            "model_file": p,
            "model_id": p.name,
            "asset_source": "procedural_glb",
            "is_human_beat": False,
            "prop_kind": built.get("kind"),
            "prop_hash": built.get("hash", ""),
            "cache_hit": bool(built.get("cache_hit")),
            "mesh_stats": built.get("stats", {}),
            "reason": "",
        }

    # Step 4: Clean 2D fallback if procedural builder declined or failed validation
    return {
        "model_file": None,
        "model_id": "",
        "asset_source": "motif_2d_fallback",
        "is_human_beat": False,
        "prop_kind": built.get("kind"),
        "prop_hash": built.get("hash", ""),
        "cache_hit": False,
        "mesh_stats": built.get("stats", {}),
        "reason": str(built.get("reason") or "Fell back to 2D SVG/CSS scene template."),
    }
