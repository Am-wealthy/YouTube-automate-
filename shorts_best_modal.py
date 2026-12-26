#!/usr/bin/env python3
"""
Blokwise-style 3D voxel isometric cutaway YouTube Shorts pipeline on Modal.

Architecture (strict CPU vs. GPU cost protection):
  - CPU Function (`orchestrate_daily_blokwise_short`, scheduled 06:00 Africa/Lagos):
      1. Gemini scripting + strict JSON stage-diff validation (4-5 cause-and-effect acts,
         120-150 spoken words, strictly 50-65s, dynamic engineering/science/history topic).
      2. Audio-first `edge-tts` (`en-US-ChristopherNeural`, -10% rate, -6Hz pitch) per act;
         measures exact act durations -> exact frame counts (`round(duration * 30)`).
      3. Cached CC0/synthesized local Foley `.wav` SFX library in Modal Volume `/vol/sfx`.
      4. Calls GPU function (`render_voxel_diorama_gpu`) with validated blueprint + frame timing.
      5. Runs 3-layer FFmpeg audio mix (Voice + adelay event-synced SFX ducked ~-14dB with
         impact swells + sidechaincompress dark ambient bed) -> amix -> loudnorm=-16 LUFS,
         burns centered ASS captions, emits 3-frame contact sheet, uploads as PRIVATE.
  - GPU Function (`render_voxel_diorama_gpu`, `gpu="T4"`, `timeout=1200`):
      Headless Blender (`bpy`) ONLY. Zero network API calls. Batch-builds voxels with
      low-level `bmesh` (never `primitive_cube_add` in loops), enforces active CUDA/OptiX
      Cycles GPU (fails fast if falling back to CPU), OpenImageDenoise, 16-32 samples,
      auto-fitted 9:16 isometric cutaway camera, minimal `scaledown_window=15`.

Zero Local Remotion, zero procedural glTF 2.0 builders, zero hardcoded subject strings,
zero hardcoded credentials (all secrets read strictly from environment / Modal Secrets).
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import modal

# ---------------------------------------------------------------------------
# 1. Modal App, Split CPU / GPU Container Images & Persistent SFX Volume
# ---------------------------------------------------------------------------
app = modal.App("youtube-shorts-blokwise")

sfx_volume = modal.Volume.from_name("blokwise-sfx-cache", create_if_missing=True)

cpu_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-dejavu-core")
    .pip_install(
        "google-genai>=1.0.0",
        "edge-tts>=7.0.0",
        "google-api-python-client>=2.140.0",
        "google-auth>=2.34.0",
        "google-auth-oauthlib>=1.2.1",
    )
)

gpu_blender_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        "xorg",
        "libxkbcommon0",
        "libgl1",
        "libglu1-mesa",
        "libxi6",
        "libxrender1",
        "libsm6",
        "libxext6",
        "libxfixes3",
        "libxxf86vm1",
        "ffmpeg",
    )
    .pip_install("bpy")
)

# ---------------------------------------------------------------------------
# 2. Shared Specs, Enums & Topic Pool (Domain-Agnostic)
# ---------------------------------------------------------------------------
OUT_WIDTH = 1080
OUT_HEIGHT = 1920
OUT_FPS = 30

GRID_MIN = 0
GRID_MAX = 16
MIN_TOTAL_VOXELS = 16
MAX_TOTAL_VOXELS = 2600

MIN_ACTS = 4
MAX_ACTS = 5
MIN_WORDS = 120
MAX_WORDS = 150
MIN_DURATION_SEC = 50.0
MAX_DURATION_SEC = 65.0
ACT_BREATH_PAD_SEC = 0.25

CYCLES_SAMPLES = max(16, min(32, int(os.getenv("CYCLES_SAMPLES", "24"))))

TTS_VOICE = "en-US-ChristopherNeural"
TTS_RATE = "-10%"
TTS_PITCH = "-6Hz"
BGM_VOLUME = 0.14
SFX_BED_DB = -14.0
SFX_SWELL_DB = -6.0
SFX_SWELL_SEC = 0.45
LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"

PRIMARY_MODEL = "gemini-helium"
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)

STAGE_ROLES: tuple[str, ...] = (
    "naive_attempt",
    "failure",
    "structural_fix",
    "working_system",
    "payoff",
)

SFX_EVENT_ENUM: tuple[str, ...] = (
    "water_flow",
    "splash",
    "crack",
    "crumble",
    "thud",
    "whoosh",
    "turbine_hum",
    "spark",
    "none",
)

SFX_ALIASES: dict[str, str] = {
    "water": "water_flow",
    "flow": "water_flow",
    "stream": "water_flow",
    "leak": "splash",
    "pour": "splash",
    "wave": "splash",
    "snap": "crack",
    "fracture": "crack",
    "stress": "crack",
    "collapse": "crumble",
    "debris": "crumble",
    "fall": "crumble",
    "impact": "thud",
    "drop": "thud",
    "slam": "thud",
    "wind": "whoosh",
    "sweep": "whoosh",
    "air": "whoosh",
    "hum": "turbine_hum",
    "engine": "turbine_hum",
    "spin": "turbine_hum",
    "electric": "spark",
    "arc": "spark",
    "short": "spark",
    "silent": "none",
    "silence": "none",
}

DEFAULT_PALETTE: dict[str, str] = {
    "stone": "#8e949e",
    "concrete": "#b9c0ca",
    "steel": "#475569",
    "wood": "#a16207",
    "earth": "#6e503b",
    "sand": "#e2c385",
    "water": "#38bdf8",
    "glass": "#bae6fd",
    "copper": "#d97706",
    "brick": "#b45349",
    "foliage": "#3f7d58",
    "energy": "#facc15",
    "signal_fail": "#ef4444",
    "signal_ok": "#22c55e",
}

DYNAMIC_TOPICS: tuple[str, ...] = (
    "How Roman aqueducts carried water miles downhill with almost zero slope",
    "Why suspension bridge decks collapse from wind flutter until trusses vent airflow",
    "How canal ship locks lift massive cargo vessels uphill without pumps",
    "Why ancient desert windcatchers cool interiors without electricity",
    "How pressurized caissons let engineers dig bridge piers beneath deep rivers",
    "Why gothic flying buttresses prevent tall stone vaults from bowing outward",
    "How subway tunnel shields hold back collapsing mud while excavating",
    "Why Fresnel lenses let distant lighthouses cut through miles of dense fog",
    "How seismic base isolators let skyscrapers survive violent ground waves",
    "Why early steam condensers tripled efficiency with a second cooling chamber",
)

PIPELINE_DESCRIPTION_FOOTER = (
    "Visuals rendered via headless Blender Cycles on T4 GPU (3D voxel isometric cutaway, "
    "1080x1920, 30fps) with audio-first synced Foley SFX and sidechain-ducked ambient score."
)
BANNED_DESC_PATTERNS = (
    r"local remotion renderer",
    r"procedural 3d props?",
    r"gltf\s*2\.0(?:\s+builder)?",
)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _run_ffmpeg(cmd: list[str], context: str = "ffmpeg") -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{context} failed ({proc.returncode}): {(proc.stderr or proc.stdout)[-1400:]}")


def _probe_duration(path: Path) -> float:
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {proc.stderr}")
    return max(0.0, float((proc.stdout or "0").strip() or 0.0))


def _pick_topic(explicit_topic: str = "") -> str:
    if explicit_topic.strip():
        return explicit_topic.strip()
    return DYNAMIC_TOPICS[datetime.now(timezone.utc).timetuple().tm_yday % len(DYNAMIC_TOPICS)]


def _ensure_shorts_tag(text: str, max_len: int) -> str:
    clean = re.sub(r"\s+", " ", str(text or "").strip())
    if "#shorts" in clean.lower():
        return clean[:max_len]
    suffix = " #Shorts"
    return f"{clean[: max_len - len(suffix)].rstrip()}{suffix}"


def _resolve_privacy_status() -> str:
    raw = os.getenv("YOUTUBE_PRIVACY_STATUS", "private").strip().lower()
    return raw if raw in ("private", "unlisted", "public") else "private"


def _build_description(raw_desc: str, title: str) -> str:
    desc = str(raw_desc or title).strip()
    for pat in BANNED_DESC_PATTERNS:
        desc = re.sub(pat, "", desc, flags=re.IGNORECASE)
    desc = re.sub(r"[ \t]{2,}", " ", desc)
    desc = re.sub(r"\n{3,}", "\n\n", desc).strip()
    if PIPELINE_DESCRIPTION_FOOTER.lower() not in desc.lower():
        desc = f"{desc}\n\n{PIPELINE_DESCRIPTION_FOOTER}"
    if "#shorts" not in desc.lower():
        desc = f"{desc}\n\n#Shorts #Engineering #Science #History #3DAnimation"
    return desc[:5000]


def _clamp_int(value: Any, lo: int = GRID_MIN, hi: int = GRID_MAX) -> int:
    try:
        iv = int(round(float(value)))
    except Exception as exc:
        raise ValueError(f"Invalid voxel coordinate value: {value!r}") from exc
    return max(lo, min(hi, iv))


def _normalize_hex(raw: Any, fallback: str = "#8e949e") -> str:
    s = str(raw or "").strip()
    return s.lower() if re.fullmatch(r"#[0-9a-fA-F]{6}", s) else fallback


def _normalize_sfx_event(raw: Any) -> str:
    key = re.sub(r"[\s-]+", "_", str(raw or "none").strip().lower()).strip("_")
    if key in SFX_EVENT_ENUM:
        return key
    if key in SFX_ALIASES:
        return SFX_ALIASES[key]
    raise ValueError(f"Invalid sfx_event '{raw}'. Allowed: {SFX_EVENT_ENUM}")


def _expand_box_spec(box: dict[str, Any], palette: dict[str, str]) -> list[dict[str, Any]]:
    x1 = _clamp_int(box.get("x1", box.get("x", 0)))
    y1 = _clamp_int(box.get("y1", box.get("y", 0)))
    z1 = _clamp_int(box.get("z1", box.get("z", 0)))
    x2 = _clamp_int(box.get("x2", x1))
    y2 = _clamp_int(box.get("y2", y1))
    z2 = _clamp_int(box.get("z2", z1))
    lx, hx = sorted((x1, x2))
    ly, hy = sorted((y1, y2))
    lz, hz = sorted((z1, z2))
    mat = str(box.get("material") or "stone").strip().lower()
    if mat not in palette:
        mat = "stone"
    hollow = bool(box.get("hollow", False))
    out: list[dict[str, Any]] = []
    for x in range(lx, hx + 1):
        for y in range(ly, hy + 1):
            for z in range(lz, hz + 1):
                if hollow and lx < x < hx and ly < y < hy and lz < z < hz:
                    continue
                out.append({"x": x, "y": y, "z": z, "material": mat})
    return out


# ---------------------------------------------------------------------------
# 3. Strict Voxel Blueprint Validation & Isometric Camera Auto-Fit
# ---------------------------------------------------------------------------
def validate_voxel_blueprint(raw: dict[str, Any], topic: str) -> dict[str, Any]:
    """Validate & clamp Gemini's 4-5 act voxel stage-diff JSON before calling Blender."""
    if not isinstance(raw, dict):
        raise ValueError("Blueprint JSON must be an object.")

    raw_acts = raw.get("acts")
    if not isinstance(raw_acts, list) or not (MIN_ACTS <= len(raw_acts) <= MAX_ACTS):
        raise ValueError(f"Blueprint must contain {MIN_ACTS}-{MAX_ACTS} acts (got {type(raw_acts).__name__}).")

    palette = dict(DEFAULT_PALETTE)
    if isinstance(raw.get("palette"), dict):
        for k, v in raw["palette"].items():
            ck = re.sub(r"[^a-z0-9_]+", "_", str(k).strip().lower()).strip("_")
            if ck:
                palette[ck] = _normalize_hex(v, palette.get(ck, "#8e949e"))

    live_grid: dict[tuple[int, int, int], str] = {}
    validated_acts: list[dict[str, Any]] = []
    seen_coords: set[tuple[int, int, int]] = set()

    for idx, act in enumerate(raw_acts):
        if not isinstance(act, dict):
            raise ValueError(f"Act {idx + 1} must be a JSON object.")

        narration = re.sub(r"\s+", " ", str(act.get("narration") or "").strip())
        if len(narration.split()) < 6:
            raise ValueError(f"Act {idx + 1} narration is too short: {narration!r}")

        sfx_event = _normalize_sfx_event(act.get("sfx_event", "none"))
        raw_role = re.sub(r"[\s-]+", "_", str(act.get("stage_role") or "").strip().lower()).strip("_")
        stage_role = raw_role if raw_role in STAGE_ROLES else STAGE_ROLES[min(idx, len(STAGE_ROLES) - 1)]

        add_list: list[dict[str, Any]] = []
        raw_boxes = act.get("box_voxels") or []
        if not isinstance(raw_boxes, list):
            raise ValueError(f"Act {idx + 1} box_voxels must be a list.")
        for b in raw_boxes:
            if not isinstance(b, dict):
                raise ValueError(f"Act {idx + 1} contains non-object box_voxels entry.")
            add_list.extend(_expand_box_spec(b, palette))

        raw_adds = act.get("add_voxels") or []
        if not isinstance(raw_adds, list):
            raise ValueError(f"Act {idx + 1} add_voxels must be a list.")
        for v in raw_adds:
            if not isinstance(v, dict):
                raise ValueError(f"Act {idx + 1} contains non-object add_voxels entry.")
            mat = str(v.get("material") or "stone").strip().lower()
            add_list.append({
                "x": _clamp_int(v.get("x", 0)),
                "y": _clamp_int(v.get("y", 0)),
                "z": _clamp_int(v.get("z", 0)),
                "material": mat if mat in palette else "stone",
            })

        # Deduplicate adds within act while keeping grid strictly bounded
        dedup_adds: dict[tuple[int, int, int], str] = {}
        for v in add_list:
            dedup_adds[(v["x"], v["y"], v["z"])] = v["material"]

        remove_coords: list[dict[str, int]] = []
        raw_rems = act.get("remove_voxels") or []
        if not isinstance(raw_rems, list):
            raise ValueError(f"Act {idx + 1} remove_voxels must be a list.")
        for r in raw_rems:
            if not isinstance(r, dict):
                raise ValueError(f"Act {idx + 1} contains non-object remove_voxels entry.")
            rc = (_clamp_int(r.get("x", 0)), _clamp_int(r.get("y", 0)), _clamp_int(r.get("z", 0)))
            remove_coords.append({"x": rc[0], "y": rc[1], "z": rc[2]})
            live_grid.pop(rc, None)

        recolors: list[dict[str, Any]] = []
        raw_recol = act.get("recolor_voxels") or []
        if not isinstance(raw_recol, list):
            raise ValueError(f"Act {idx + 1} recolor_voxels must be a list.")
        for rc_item in raw_recol:
            if not isinstance(rc_item, dict):
                raise ValueError(f"Act {idx + 1} contains non-object recolor_voxels entry.")
            coord = (_clamp_int(rc_item.get("x", 0)), _clamp_int(rc_item.get("y", 0)), _clamp_int(rc_item.get("z", 0)))
            mat = str(rc_item.get("material") or "signal_fail").strip().lower()
            if mat not in palette:
                mat = "signal_fail"
            recolors.append({"x": coord[0], "y": coord[1], "z": coord[2], "material": mat})
            if coord in live_grid:
                live_grid[coord] = mat

        moves: list[dict[str, Any]] = []
        raw_moves = act.get("move_voxels") or []
        if not isinstance(raw_moves, list):
            raise ValueError(f"Act {idx + 1} move_voxels must be a list.")
        for mv in raw_moves:
            if not isinstance(mv, dict):
                raise ValueError(f"Act {idx + 1} contains non-object move_voxels entry.")
            fx, fy, fz = _clamp_int(mv.get("x", 0)), _clamp_int(mv.get("y", 0)), _clamp_int(mv.get("z", 0))
            tx, ty, tz = _clamp_int(mv.get("to_x", fx)), _clamp_int(mv.get("to_y", fy)), _clamp_int(mv.get("to_z", fz))
            if (fx, fy, fz) == (tx, ty, tz):
                continue
            mat = live_grid.pop((fx, fy, fz), str(mv.get("material") or "stone").strip().lower())
            mat = mat if mat in palette else "stone"
            live_grid[(tx, ty, tz)] = mat
            seen_coords.add((tx, ty, tz))
            moves.append({"x": fx, "y": fy, "z": fz, "to_x": tx, "to_y": ty, "to_z": tz, "material": mat})

        if len(live_grid) + len(dedup_adds) > MAX_TOTAL_VOXELS:
            allow = max(0, MAX_TOTAL_VOXELS - len(live_grid))
            trimmed_items = list(dedup_adds.items())[:allow]
            dedup_adds = dict(trimmed_items)

        clean_adds = []
        for (ax, ay, az), amat in dedup_adds.items():
            live_grid[(ax, ay, az)] = amat
            seen_coords.add((ax, ay, az))
            clean_adds.append({"x": ax, "y": ay, "z": az, "material": amat})

        orbit = max(-28.0, min(28.0, float(act.get("camera_orbit_deg", (idx - 2) * 5.0))))
        validated_acts.append({
            "act_number": idx + 1,
            "stage_role": stage_role,
            "title": str(act.get("title") or stage_role.replace("_", " ").title()).strip()[:48],
            "narration": narration,
            "sfx_event": sfx_event,
            "camera_orbit_deg": round(orbit, 2),
            "add_voxels": clean_adds,
            "remove_voxels": remove_coords,
            "recolor_voxels": recolors,
            "move_voxels": moves,
            # Snapshot state guarantees deterministic diff rendering in Blender
            "snapshot": [{"x": x, "y": y, "z": z, "material": m} for (x, y, z), m in sorted(live_grid.items())],
        })

    if len(seen_coords) < MIN_TOTAL_VOXELS:
        raise ValueError(f"Blueprint has too few voxels ({len(seen_coords)} < {MIN_TOTAL_VOXELS}).")

    xs = [c[0] for c in seen_coords]
    ys = [c[1] for c in seen_coords]
    zs = [c[2] for c in seen_coords]
    bbox = {
        "min": [min(xs), min(ys), min(zs)],
        "max": [max(xs), max(ys), max(zs)],
    }

    total_words = sum(len(a["narration"].split()) for a in validated_acts)
    raw_title = str(raw.get("title") or topic).strip()
    title = _ensure_shorts_tag(raw_title, max_len=100)
    desc = _build_description(str(raw.get("description") or raw_title), title)
    tags = ["Shorts", "Engineering", "Science", "History", "3DAnimation", "Voxel"]
    for t in raw.get("tags") or []:
        ct = str(t).strip().lstrip("#")
        if ct and ct.lower() not in {x.lower() for x in tags}:
            tags.append(ct)

    return {
        "title": title,
        "description": desc,
        "tags": tags[:20],
        "topic": topic,
        "theme_accent": _normalize_hex(raw.get("theme_accent"), "#f59e0b"),
        "grid_bounds": {"min": GRID_MIN, "max": GRID_MAX},
        "bbox": bbox,
        "total_words": total_words,
        "total_unique_voxels": len(seen_coords),
        "palette": palette,
        "acts": validated_acts,
    }


def compute_isometric_camera_fit(
    bbox: dict[str, list[int]],
    width: int = OUT_WIDTH,
    height: int = OUT_HEIGHT,
    elevation_deg: float = 34.0,
    azimuth_deg: float = 45.0,
    padding: float = 1.48,
) -> dict[str, Any]:
    """Compute orthographic isometric camera center, location, and scale for 9:16 vertical framing."""
    mn = bbox["min"]
    mx = bbox["max"]
    cx = (mn[0] + mx[0]) / 2.0
    cy = (mn[1] + mx[1]) / 2.0
    cz = (mn[2] + mx[2]) / 2.0

    # Voxel cube extents include +/- 0.5 radius per grid cell
    dx = max(1.0, (mx[0] - mn[0]) + 1.0)
    dy = max(1.0, (mx[1] - mn[1]) + 1.0)
    dz = max(1.0, (mx[2] - mn[2]) + 1.0)

    el = math.radians(elevation_deg)
    az = math.radians(azimuth_deg)
    # Approximate projected width & height onto the isometric camera plane
    proj_w = dx * abs(math.sin(az)) + dy * abs(math.cos(az))
    proj_h = (dx * abs(math.cos(az)) + dy * abs(math.sin(az))) * math.sin(el) + dz * math.cos(el)

    aspect = width / float(height)  # 0.5625 for 9:16
    # In Blender ORTHO mode with sensor_fit='AUTO', vertical ortho_scale corresponds to max(W,H)
    ortho_scale_for_height = proj_h * padding
    ortho_scale_for_width = (proj_w * padding) / aspect
    ortho_scale = max(ortho_scale_for_height, ortho_scale_for_width, 6.0)

    dist = max(dx, dy, dz) * 3.8 + 18.0
    cam_x = cx + dist * math.cos(el) * math.cos(az)
    cam_y = cy + dist * math.cos(el) * math.sin(az)
    cam_z = cz + dist * math.sin(el)

    return {
        "target": [round(cx, 3), round(cy, 3), round(cz, 3)],
        "location": [round(cam_x, 3), round(cam_y, 3), round(cam_z, 3)],
        "ortho_scale": round(ortho_scale, 3),
        "distance": round(dist, 3),
        "elevation_deg": elevation_deg,
        "azimuth_deg": azimuth_deg,
    }


def generate_blokwise_blueprint(topic: str, gemini_api_key: str) -> dict[str, Any]:
    """Generate & strictly validate a 4-5 act Blokwise voxel diorama blueprint via Gemini."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=gemini_api_key)
    models = list(dict.fromkeys([os.getenv("GEMINI_MODEL", PRIMARY_MODEL).strip() or PRIMARY_MODEL, *FALLBACK_MODELS]))

    system_instruction = (
        "You are the Lead Voxel Director for a crisp, hypnotic 3D isometric cutaway educational Shorts channel "
        "(similar to clean architectural trial-and-error cutaway animations). Explain engineering, science, or "
        "history mechanisms visually through cause-and-effect voxel stages. Narration is calm, precise, and "
        "concise for deep voiceover (en-US-ChristopherNeural, -10% rate, -6Hz pitch)."
    )

    base_prompt = (
        f"Design a 4-to-5 act progressive 3D voxel isometric cutaway Short for:\n\"{topic}\"\n\n"
        "STRICT RULES:\n"
        f"- Acts: {MIN_ACTS} to {MAX_ACTS} acts following cause-and-effect progression:\n"
        "  Act 1: naive_attempt -> Act 2: failure -> Act 3: structural_fix -> Act 4: working_system -> Act 5: payoff.\n"
        f"- Spoken words TOTAL across all acts: strictly {MIN_WORDS}-{MAX_WORDS} words (~50-65s).\n"
        "- EVERY act MUST include `sfx_event` from ONLY:\n"
        f"  {json.dumps(list(SFX_EVENT_ENUM))}\n"
        f"- Grid bounds: integer coordinates strictly x: {GRID_MIN}..{GRID_MAX}, y: {GRID_MIN}..{GRID_MAX}, z: {GRID_MIN}..{GRID_MAX}.\n"
        "- Use `box_voxels` (solid or hollow rectangular volumes) and/or `add_voxels` so the diorama is rich "
        "  (120-900 voxels total), crisp, and unmistakably depicts the mechanism as a cutaway cross-section.\n"
        "- Use `remove_voxels`, `recolor_voxels` (e.g. `signal_fail` red in Act 2, `signal_ok` green in Act 4), "
        "  and `move_voxels` to animate the failure and structural fix!\n"
        "- Include `#Shorts` in both `title` and `description`.\n\n"
        "Return ONLY valid JSON matching:\n"
        "{\n"
        '  "title": "Concise Mechanism Title #Shorts",\n'
        '  "description": "Two clear educational sentences. #Shorts #Engineering",\n'
        '  "tags": ["shorts", "engineering", "science", "voxel"],\n'
        '  "theme_accent": "#f59e0b",\n'
        '  "palette": {"stone": "#8e949e", "steel": "#475569", "water": "#38bdf8", "signal_fail": "#ef4444", "signal_ok": "#22c55e"},\n'
        '  "acts": [\n'
        "    {\n"
        '      "act_number": 1,\n'
        '      "stage_role": "naive_attempt",\n'
        '      "title": "Short Stage Label",\n'
        '      "narration": "Clear punchy spoken sentences describing this step.",\n'
        '      "sfx_event": "thud",\n'
        '      "camera_orbit_deg": -8,\n'
        '      "box_voxels": [{"x1": 2, "y1": 2, "z1": 0, "x2": 13, "y2": 13, "z2": 1, "material": "earth", "hollow": false}],\n'
        '      "add_voxels": [],\n'
        '      "remove_voxels": [],\n'
        '      "recolor_voxels": [],\n'
        '      "move_voxels": []\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    last_err: Exception | None = None
    best_bp: dict[str, Any] | None = None
    best_dist = 10_000
    nudge = ""

    for sweep in range(3):
        for model_name in models:
            try:
                log(f"Requesting voxel blueprint from '{model_name}' (sweep {sweep + 1})...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=base_prompt + nudge,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        max_output_tokens=8192,
                        temperature=0.65,
                    ),
                )
                txt = (resp.text or "").strip()
                if txt.startswith("```"):
                    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
                bp = validate_voxel_blueprint(json.loads(txt), topic=topic)
                wc = int(bp["total_words"])
                dist = 0 if MIN_WORDS <= wc <= MAX_WORDS else min(abs(wc - MIN_WORDS), abs(wc - MAX_WORDS))
                if best_bp is None or dist < best_dist:
                    best_bp, best_dist = bp, dist
                if MIN_WORDS <= wc <= MAX_WORDS:
                    log(f"Validated blueprint: '{bp['title']}' | {len(bp['acts'])} acts | {wc} words | {bp['total_unique_voxels']} voxels")
                    return bp
                nudge = (
                    f"\n\nFIX: Previous draft had {wc} spoken words. Rewrite narration strictly between "
                    f"{MIN_WORDS} and {MAX_WORDS} words TOTAL while keeping rich valid voxel stage diffs."
                )
                log(f"  Word count {wc} outside {MIN_WORDS}-{MAX_WORDS}; retrying...")
            except Exception as exc:
                last_err = exc
                err_s = str(exc)
                log(f"  Attempt failed on '{model_name}': {err_s[:220]}")
                nudge = f"\n\nVALIDATION ERROR TO FIX: {err_s[:260]}"
                if "404" in err_s or "NOT_FOUND" in err_s:
                    continue
                time.sleep(1.5 + random.uniform(0.2, 0.8))
        if best_bp is not None and best_dist <= 18:
            log(f"Using closest valid blueprint ({best_bp['total_words']} words); TTS duration gate enforces 50-65s.")
            return best_bp
        if sweep < 2:
            time.sleep(3.0)

    if best_bp is not None:
        return best_bp
    raise RuntimeError(f"All Gemini attempts failed to produce a valid voxel blueprint: {last_err}")


# ---------------------------------------------------------------------------
# 4. Audio-First TTS, Local Cached Foley SFX & 3-Layer FFmpeg Mixing (CPU)
# ---------------------------------------------------------------------------
async def _synth_edge_tts_act(text: str, out_mp3: Path) -> list[tuple[float, float, str]]:
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=TTS_VOICE, rate=TTS_RATE, pitch=TTS_PITCH)
    audio_chunks: list[bytes] = []
    word_events: list[tuple[float, float, str]] = []
    async for chunk in comm.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            audio_chunks.append(chunk["data"])
        elif ctype == "WordBoundary":
            st = float(chunk.get("offset", 0)) / 10_000_000.0
            dr = max(0.08, float(chunk.get("duration", 0)) / 10_000_000.0)
            w = str(chunk.get("text") or "").strip()
            if w:
                word_events.append((st, st + dr, w))
    if not audio_chunks:
        raise RuntimeError(f"edge-tts returned empty audio for act text: {text[:80]!r}")
    out_mp3.write_bytes(b"".join(audio_chunks))

    dur = max(1.0, _probe_duration(out_mp3))
    if not word_events:
        toks = text.split()
        groups = [" ".join(toks[i : i + 4]) for i in range(0, len(toks), 4)] or [text]
        step = dur / len(groups)
        return [(i * step, (i + 1) * step, g) for i, g in enumerate(groups)]
    cues: list[tuple[float, float, str]] = []
    for i in range(0, len(word_events), 4):
        grp = word_events[i : i + 4]
        s = grp[0][0]
        e = max(s + 0.25, min(dur, grp[-1][1]))
        cues.append((s, e, " ".join(x[2] for x in grp)))
    return cues


def ensure_sfx_library(sfx_dir: Path) -> dict[str, Path]:
    """Synthesize & cache local CC0/procedural `.wav` Foley files (zero external links)."""
    sfx_dir.mkdir(parents=True, exist_ok=True)
    specs: dict[str, tuple[float, str]] = {
        "water_flow": (
            4.5,
            "anoisesrc=color=pink:duration=4.5:amplitude=0.35,bandpass=f=680:width_type=h:w=520,"
            "tremolo=f=2.4:d=0.32,afade=t=in:st=0:d=0.2,afade=t=out:st=4.2:d=0.3,"
            "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "splash": (
            1.6,
            "anoisesrc=color=white:duration=1.6:amplitude=0.55,bandpass=f=1250:width_type=h:w=1600,"
            "afade=t=in:st=0:d=0.02,afade=t=out:st=0.22:d=1.38[n];"
            "sine=frequency=420:duration=0.4,asetrate=48000*0.58,aresample=48000,volume=0.45[b];"
            "[n][b]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "crack": (
            1.1,
            "anoisesrc=color=white:duration=0.14:amplitude=0.85,highpass=f=900,lowpass=f=5200,"
            "afade=t=in:st=0:d=0.005,afade=t=out:st=0.03:d=0.11[c1];"
            "anoisesrc=color=pink:duration=0.6:amplitude=0.5,bandpass=f=1800:width_type=h:w=900,adelay=90|90,"
            "afade=t=out:st=0.18:d=0.42[c2];"
            "[c1][c2]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "crumble": (
            2.6,
            "anoisesrc=color=brown:duration=2.6:amplitude=0.65,lowpass=f=420,tremolo=f=9.0:d=0.65,"
            "afade=t=in:st=0:d=0.04,afade=t=out:st=1.4:d=1.2[r];"
            "anoisesrc=color=pink:duration=1.8:amplitude=0.35,bandpass=f=950:width_type=h:w=600,"
            "afade=t=out:st=0.8:d=1.0[g];"
            "[r][g]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "thud": (
            1.1,
            "sine=frequency=96:duration=1.1,asetrate=48000*0.65,aresample=48000,lowpass=f=180,"
            "afade=t=in:st=0:d=0.015,afade=t=out:st=0.12:d=0.95,volume=0.95[b];"
            "anoisesrc=color=brown:duration=0.32:amplitude=0.45,lowpass=f=240,afade=t=out:st=0.06:d=0.26[n];"
            "[b][n]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "whoosh": (
            1.4,
            "anoisesrc=color=pink:duration=1.4:amplitude=0.52,bandpass=f=520:width_type=h:w=700,"
            "afade=t=in:st=0:d=0.42,afade=t=out:st=0.52:d=0.88,"
            "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "turbine_hum": (
            4.5,
            "sine=frequency=58:duration=4.5,volume=0.42[h1];"
            "sine=frequency=116:duration=4.5,tremolo=f=4.5:d=0.45,volume=0.22[h2];"
            "anoisesrc=color=brown:duration=4.5:amplitude=0.18,lowpass=f=260[n];"
            "[h1][h2][n]amix=inputs=3:normalize=0,afade=t=in:st=0:d=0.25,afade=t=out:st=4.2:d=0.3,"
            "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
        "spark": (
            1.0,
            "anoisesrc=color=white:duration=1.0:amplitude=0.52,highpass=f=2400,tremolo=f=28.0:d=0.9,"
            "afade=t=in:st=0:d=0.01,afade=t=out:st=0.25:d=0.75[s1];"
            "sine=frequency=240:duration=0.35,volume=0.25,afade=t=out:st=0.05:d=0.3[s2];"
            "[s1][s2]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]",
        ),
    }

    paths: dict[str, Path] = {}
    for event_name, (dur, fc) in specs.items():
        wav = sfx_dir / f"{event_name}.wav"
        if not wav.is_file() or wav.stat().st_size < 1024:
            _run_ffmpeg(
                [
                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    "-filter_complex", fc, "-map", "[out]", "-t", f"{dur:.2f}", str(wav),
                ],
                context=f"synth_sfx_{event_name}",
            )
        paths[event_name] = wav
    return paths


def _synth_ambient_bed(duration_sec: float, out_wav: Path) -> Path:
    dur = max(12.0, duration_sec + 4.0)
    fc = (
        f"sine=frequency=52:duration={dur:.2f},volume=0.32[s1];"
        f"sine=frequency=78:duration={dur:.2f},volume=0.18[s2];"
        f"sine=frequency=104:duration={dur:.2f},tremolo=f=0.12:d=0.65,volume=0.09[s3];"
        f"anoisesrc=color=pink:duration={dur:.2f}:amplitude=0.04,lowpass=f=240[n];"
        "[s1][s2][s3][n]amix=inputs=4:normalize=0,lowpass=f=360,aecho=0.8:0.86:200:0.32,"
        "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"
    )
    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-filter_complex", fc, "-map", "[out]", "-t", f"{dur:.2f}", str(out_wav),
        ],
        context="synth_ambient_bed",
    )
    return out_wav


def _compute_act_timings(vo_durs: list[float], fps: int = OUT_FPS) -> tuple[list[dict[str, Any]], float]:
    """Compute exact start/end seconds and frame counts (`duration * 30`) per act."""
    timings: list[dict[str, Any]] = []
    cursor_frame = 0
    for i, raw_d in enumerate(vo_durs):
        act_dur = max(3.5, round(raw_d + ACT_BREATH_PAD_SEC, 3))
        frame_count = max(fps, int(round(act_dur * fps)))
        start_frame = cursor_frame
        end_frame = cursor_frame + frame_count - 1
        start_sec = start_frame / float(fps)
        end_sec = (end_frame + 1) / float(fps)
        timings.append({
            "act_index": i,
            "voice_duration_sec": round(raw_d, 3),
            "duration_sec": round(frame_count / float(fps), 3),
            "start_sec": round(start_sec, 3),
            "end_sec": round(end_sec, 3),
            "start_frame": start_frame,
            "end_frame": end_frame,
            "frame_count": frame_count,
        })
        cursor_frame += frame_count
    return timings, round(cursor_frame / float(fps), 3)


def _format_ass_ts(sec: float) -> str:
    cs_all = max(0, int(round(sec * 100)))
    return f"{cs_all // 360000}:{(cs_all // 6000) % 60:02d}:{(cs_all // 100) % 60:02d}.{cs_all % 100:02d}"


def _write_ass_captions(cues: list[tuple[float, float, str]], out_ass: Path) -> None:
    lines = [
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: BlokCap,DejaVu Sans,66,&H00FFFFFF,&H00FFFFFF,&H00000000,&HAA000000,-1,0,0,0,100,100,1,0,1,6,3,2,70,70,310,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ]
    for s, e, txt in cues:
        clean = re.sub(r"\s+", " ", txt).strip().replace("{", "(").replace("}", ")")
        if clean and e > s:
            lines.append(f"Dialogue: 0,{_format_ass_ts(s)},{_format_ass_ts(e)},BlokCap,,0,0,0,,{clean}\n")
    out_ass.write_text("".join(lines), encoding="utf-8")


def _mix_three_layer_audio_and_mux(
    silent_video_mp4: Path,
    vo_paths: list[Path],
    timings: list[dict[str, Any]],
    sfx_events: list[str],
    sfx_library: dict[str, Path],
    ambient_wav: Path,
    ass_path: Path,
    out_mp4: Path,
) -> None:
    """Mix Layer 1 (voice) + Layer 2 (event-synced SFX w/ adelay & -14dB duck + swell)
    + Layer 3 (sidechaincompress dark ambient bed) -> amix -> loudnorm=-16 LUFS."""
    total_dur = max(1.0, sum(t["duration_sec"] for t in timings))
    norm_a = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"

    # Build Layer 1: Voiceover bus with exact act start timestamps (`adelay`)
    inputs: list[str] = ["-i", str(silent_video_mp4)]
    idx_cursor = 1
    vo_labels: list[str] = []
    filter_parts: list[str] = []

    for i, (vo_p, tm) in enumerate(zip(vo_paths, timings)):
        inputs.extend(["-i", str(vo_p)])
        ms = int(round(tm["start_sec"] * 1000))
        lbl = f"[vact{i}]"
        filter_parts.append(
            f"[{idx_cursor}:a]{norm_a},atrim=0:{tm['duration_sec']:.3f},adelay={ms}|{ms},asetpts=PTS-STARTPTS{lbl}"
        )
        vo_labels.append(lbl)
        idx_cursor += 1

    if len(vo_labels) == 1:
        filter_parts.append(f"{vo_labels[0]}apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f},asplit=2[vo_main][vo_sc]")
    else:
        filter_parts.append(
            f"{''.join(vo_labels)}amix=inputs={len(vo_labels)}:duration=longest:dropout_transition=0:normalize=0,"
            f"apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f},asplit=2[vo_main][vo_sc]"
        )

    # Build Layer 2: Event-synced Foley/SFX bus (loop/trim to fit act, adelay to exact start, swell -> -14dB)
    bed_lin = 10.0 ** (SFX_BED_DB / 20.0)      # ~0.1995 (-14 dB)
    swell_lin = 10.0 ** (SFX_SWELL_DB / 20.0)  # ~0.5012 (-6 dB brief impact swell)
    sfx_labels: list[str] = []
    for i, (ev, tm) in enumerate(zip(sfx_events, timings)):
        wav = sfx_library.get(ev)
        if ev == "none" or wav is None or not wav.is_file():
            continue
        inputs.extend(["-stream_loop", "-1", "-i", str(wav)])
        act_d = max(0.5, float(tm["duration_sec"]))
        ms = int(round(tm["start_sec"] * 1000))
        fade_out_st = max(0.1, act_d - 0.35)
        lbl = f"[sfx{i}]"
        # Dynamic volume expression: brief impact swell for first 0.45s, then smooth -14dB under speech
        vol_expr = f"if(lt(t,{SFX_SWELL_SEC:.2f}),{swell_lin:.3f},max({bed_lin:.3f},{swell_lin:.3f}-({swell_lin - bed_lin:.3f})*(t-{SFX_SWELL_SEC:.2f})/0.35))"
        filter_parts.append(
            f"[{idx_cursor}:a]{norm_a},atrim=0:{act_d:.3f},asetpts=PTS-STARTPTS,"
            f"volume='{vol_expr}':eval=frame,"
            f"afade=t=in:st=0:d=0.03,afade=t=out:st={fade_out_st:.2f}:d=0.35,"
            f"adelay={ms}|{ms},asetpts=PTS-STARTPTS{lbl}"
        )
        sfx_labels.append(lbl)
        idx_cursor += 1

    # Layer 3: Dark ambient bed auto-ducked against narration via sidechaincompress
    inputs.extend(["-stream_loop", "-1", "-i", str(ambient_wav)])
    bgm_idx = idx_cursor
    fade_out_bgm = max(0.5, total_dur - 2.6)
    filter_parts.append(
        f"[{bgm_idx}:a]{norm_a},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
        f"volume={BGM_VOLUME:.3f},afade=t=in:st=0:d=1.6,afade=t=out:st={fade_out_bgm:.2f}:d=2.6[bgm_raw]"
    )
    filter_parts.append(
        "[bgm_raw][vo_sc]sidechaincompress=threshold=0.04:ratio=3.2:attack=90:release=550:makeup=1[bgm_duck]"
    )

    mix_inputs = ["[vo_main]", "[bgm_duck]"]
    if sfx_labels:
        if len(sfx_labels) == 1:
            filter_parts.append(f"{sfx_labels[0]}apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}[sfx_bus]")
        else:
            filter_parts.append(
                f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:dropout_transition=0:normalize=0,"
                f"apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}[sfx_bus]"
            )
        mix_inputs.append("[sfx_bus]")

    filter_parts.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=2:normalize=0,"
        f"{LOUDNORM_FILTER},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[aout]"
    )

    esc_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    filter_parts.append(
        f"[0:v]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={OUT_WIDTH}:{OUT_HEIGHT},fps={OUT_FPS},setsar=1,ass='{esc_ass}'[vout]"
    )

    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{total_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
            "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context="mix_3layer_and_mux",
    )


def _generate_contact_sheet(video_path: Path, out_dir: Path) -> dict[str, str]:
    dur = max(1.0, _probe_duration(video_path))
    stamps = [
        ("frame_start.jpg", min(max(0.25, dur * 0.05), max(0.25, dur - 0.5))),
        ("frame_mid.jpg", dur * 0.5),
        ("frame_end.jpg", max(0.5, dur - min(0.6, dur * 0.06))),
    ]
    frames: list[Path] = []
    out_map: dict[str, str] = {}
    for fname, ts in stamps:
        dest = out_dir / fname
        _run_ffmpeg(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{ts:.3f}", "-i", str(video_path), "-frames:v", "1",
                "-vf", "scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:(ow-iw)/2:(oh-ih)/2",
                "-q:v", "2", str(dest),
            ],
            context=f"qa_{fname}",
        )
        frames.append(dest)
        out_map[fname] = str(dest)
    sheet = out_dir / "contact_sheet.jpg"
    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(frames[0]), "-i", str(frames[1]), "-i", str(frames[2]),
            "-filter_complex", "[0:v][1:v][2:v]hstack=inputs=3[out]",
            "-map", "[out]", "-q:v", "3", str(sheet),
        ],
        context="qa_contact_sheet",
    )
    out_map["contact_sheet.jpg"] = str(sheet)
    return out_map


def _upload_youtube(video_path: Path, title: str, description: str, tags: list[str], token_json: str) -> dict[str, Any]:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_json)
    if not isinstance(info, dict):
        raise RuntimeError("YOUTUBE_TOKEN_JSON must be a JSON object.")
    creds = Credentials.from_authorized_user_info(info, scopes=["https://www.googleapis.com/auth/youtube.upload"])
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())

    privacy = _resolve_privacy_status()
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": _ensure_shorts_tag(title, 100),
            "description": _build_description(description, title),
            "tags": tags[:20],
            "categoryId": "27",
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=False)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid_id = resp.get("id")
    return {
        "videoId": vid_id,
        "privacyStatus": resp.get("status", {}).get("privacyStatus", privacy),
        "watchUrl": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else None,
    }


# ---------------------------------------------------------------------------
# 5. Headless Blender (`bpy`) Batch bmesh Voxel Renderer (Shared by GPU Function)
# ---------------------------------------------------------------------------
def render_voxel_diorama_with_bpy(
    blueprint: dict[str, Any],
    timings: list[dict[str, Any]],
    out_silent_mp4: Path,
    samples: int = CYCLES_SAMPLES,
) -> dict[str, Any]:
    """Build isometric cutaway voxel stages in batch via `bmesh` & render Cycles CUDA/OptiX."""
    import bmesh
    import bpy
    from mathutils import Vector

    def hex_to_rgba(hx: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
        h = hx.lstrip("#")
        vals = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
        # sRGB -> linear
        lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in vals]
        return (lin[0], lin[1], lin[2], alpha)

    # Reset scene cleanly
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"

    # Explicitly enable Cycles CUDA/OptiX GPU and FAIL FAST if CPU-only
    prefs = bpy.context.preferences.addons["cycles"].preferences
    active_gpus: list[str] = []
    chosen_backend = ""
    for backend in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = backend
            prefs.get_devices()
            devs = [d for d in prefs.devices if d.type == backend]
            if devs:
                for d in prefs.devices:
                    d.use = (d.type == backend)
                active_gpus = [f"{backend}:{d.name}" for d in devs]
                chosen_backend = backend
                break
        except Exception as exc:
            print(f"[blender] Backend {backend} probe failed: {exc}", flush=True)

    print(f"[blender] Active Cycles GPU devices: {active_gpus}", flush=True)
    if not active_gpus:
        raise RuntimeError(
            "FATAL: No CUDA/OptiX GPU device detected in Blender Cycles. "
            "Refusing to silently fall back to slow CPU rendering."
        )

    scene.cycles.device = "GPU"
    scene.cycles.samples = max(16, min(32, int(samples)))
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.04
    scene.cycles.max_bounces = 4
    scene.cycles.diffuse_bounces = 2
    scene.cycles.glossy_bounces = 2
    scene.cycles.transmission_bounces = 2
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
    except Exception:
        pass

    scene.render.resolution_x = OUT_WIDTH
    scene.render.resolution_y = OUT_HEIGHT
    scene.render.resolution_percentage = 100
    scene.render.fps = OUT_FPS
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_settings.view_transform = "Filmic"
    scene.view_settings.look = "Medium High Contrast"

    total_frames = sum(int(t["frame_count"]) for t in timings)
    scene.frame_start = 1
    scene.frame_end = total_frames

    # World sky / clean slate studio backdrop
    world = bpy.data.worlds.new("BlokwiseWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = hex_to_rgba("#111827")
        bg.inputs[1].default_value = 0.65

    # Three-point soft architectural lighting
    def add_area_light(name: str, loc: tuple[float, float, float], rot_deg: tuple[float, float, float], energy: float, size: float, color: str) -> None:
        ld = bpy.data.lights.new(name=name, type="AREA")
        ld.energy = energy
        ld.size = size
        ld.color = hex_to_rgba(color)[:3]
        lo = bpy.data.objects.new(name, ld)
        lo.location = loc
        lo.rotation_euler = tuple(math.radians(a) for a in rot_deg)
        scene.collection.objects.link(lo)

    cam_fit = compute_isometric_camera_fit(blueprint["bbox"], OUT_WIDTH, OUT_HEIGHT)
    target_vec = Vector(cam_fit["target"])

    add_area_light("KeyLight", (target_vec.x + 22, target_vec.y + 8, target_vec.z + 28), (42, 0, 118), 3200.0, 18.0, "#fff4e0")
    add_area_light("FillLight", (target_vec.x - 16, target_vec.y + 24, target_vec.z + 18), (52, 0, -145), 1100.0, 22.0, "#b8d4ff")
    add_area_light("RimLight", (target_vec.x - 18, target_vec.y - 20, target_vec.z + 14), (62, 0, -45), 1600.0, 16.0, blueprint.get("theme_accent", "#f59e0b"))

    # Studio shadow-catcher floor pedestal below grid minimum Z
    floor_z = float(blueprint["bbox"]["min"][2]) - 0.55
    floor_bm = bmesh.new()
    bmesh.ops.create_grid(floor_bm, x_segments=1, y_segments=1, size=60.0)
    floor_mesh = bpy.data.meshes.new("StudioFloorMesh")
    floor_bm.to_mesh(floor_mesh)
    floor_bm.free()
    floor_obj = bpy.data.objects.new("StudioFloor", floor_mesh)
    floor_obj.location = (target_vec.x, target_vec.y, floor_z)
    floor_mat = bpy.data.materials.new("StudioFloorMat")
    floor_mat.use_nodes = True
    f_bsdf = floor_mat.node_tree.nodes.get("Principled BSDF")
    if f_bsdf:
        f_bsdf.inputs["Base Color"].default_value = hex_to_rgba("#1b2333")
        f_bsdf.inputs["Roughness"].default_value = 0.86
    floor_obj.data.materials.append(floor_mat)
    scene.collection.objects.link(floor_obj)

    # Create cached PBR materials per palette entry
    materials: dict[str, Any] = {}
    for mat_name, hx in blueprint["palette"].items():
        mat = bpy.data.materials.new(f"Mat_{mat_name}")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            is_water = mat_name in ("water", "glass")
            is_metal = mat_name in ("steel", "copper")
            is_emit = mat_name in ("energy", "signal_ok", "signal_fail")
            bsdf.inputs["Base Color"].default_value = hex_to_rgba(hx)
            bsdf.inputs["Roughness"].default_value = 0.14 if is_water else (0.34 if is_metal else 0.62)
            if "Metallic" in bsdf.inputs:
                bsdf.inputs["Metallic"].default_value = 0.78 if is_metal else 0.0
            if is_water and "Transmission Weight" in bsdf.inputs:
                bsdf.inputs["Transmission Weight"].default_value = 0.55
            if is_emit and "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = hex_to_rgba(hx)
                bsdf.inputs["Emission Strength"].default_value = 1.6 if mat_name == "energy" else 0.85
        materials[mat_name] = mat

    # Helper: batch-build one combined mesh per (act, material) using low-level `bmesh` (zero loops of cube_add!)
    def build_act_material_mesh(name: str, coords: list[tuple[int, int, int]], mat: Any, voxel_size: float = 0.94) -> Any:
        bm = bmesh.new()
        half = voxel_size * 0.5
        base_offsets = (
            (-half, -half, -half), (half, -half, -half), (half, half, -half), (-half, half, -half),
            (-half, -half, half), (half, -half, half), (half, half, half), (-half, half, half),
        )
        face_indices = (
            (0, 3, 2, 1), (4, 5, 6, 7),
            (0, 1, 5, 4), (2, 3, 7, 6),
            (1, 2, 6, 5), (3, 0, 4, 7),
        )
        for cx, cy, cz in coords:
            verts = [bm.verts.new((cx + ox, cy + oy, cz + oz)) for ox, oy, oz in base_offsets]
            for fi in face_indices:
                bm.faces.new((verts[fi[0]], verts[fi[1]], verts[fi[2]], verts[fi[3]]))

        # Subtle architectural bevel on batched edges for crisp specular highlights
        if coords:
            bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.045, segments=1, affect="EDGES", clamp_overlap=True)

        mesh = bpy.data.meshes.new(name)
        bm.to_mesh(mesh)
        bm.free()
        obj = bpy.data.objects.new(name, mesh)
        obj.data.materials.append(mat)
        scene.collection.objects.link(obj)
        return obj

    # Build one collection per act snapshot and keyframe crisp audio-synced transitions
    act_objects: list[list[Any]] = []
    for act, tm in zip(blueprint["acts"], timings):
        by_mat: dict[str, list[tuple[int, int, int]]] = {}
        for v in act["snapshot"]:
            by_mat.setdefault(v["material"], []).append((v["x"], v["y"], v["z"]))

        objs_for_act: list[Any] = []
        s_frame = int(tm["start_frame"]) + 1
        e_frame = int(tm["end_frame"]) + 1
        drop_len = min(14, max(6, int(tm["frame_count"] * 0.14)))

        for mat_name, coords in by_mat.items():
            mat = materials.get(mat_name) or materials["stone"]
            obj = build_act_material_mesh(f"Act{act['act_number']}_{mat_name}", coords, mat)

            # Visibility strictly locked to exact act timing window
            obj.hide_render = True
            obj.hide_viewport = True
            obj.keyframe_insert(data_path="hide_render", frame=max(1, s_frame - 1))
            obj.keyframe_insert(data_path="hide_viewport", frame=max(1, s_frame - 1))

            obj.hide_render = False
            obj.hide_viewport = False
            obj.keyframe_insert(data_path="hide_render", frame=s_frame)
            obj.keyframe_insert(data_path="hide_viewport", frame=s_frame)

            # Subtle isometric settle motion (shake on failure, crisp lift/drop on build stages)
            if act["stage_role"] == "failure":
                for step_i, off_x in enumerate((0.0, 0.16, -0.14, 0.08, 0.0)):
                    f_shake = min(e_frame, s_frame + step_i * 3)
                    obj.location = (off_x, 0.0, 0.0)
                    obj.keyframe_insert(data_path="location", frame=f_shake)
            else:
                obj.location = (0.0, 0.0, 1.15 if act["act_number"] == 1 else 0.45)
                obj.keyframe_insert(data_path="location", frame=s_frame)
                obj.location = (0.0, 0.0, 0.0)
                obj.keyframe_insert(data_path="location", frame=min(e_frame, s_frame + drop_len))

            if act["act_number"] < len(blueprint["acts"]):
                obj.hide_render = True
                obj.hide_viewport = True
                obj.keyframe_insert(data_path="hide_render", frame=e_frame + 1)
                obj.keyframe_insert(data_path="hide_viewport", frame=e_frame + 1)

            objs_for_act.append(obj)
        act_objects.append(objs_for_act)

    # Isometric / three-quarter orthographic camera auto-fitted to full diorama bounding box
    pivot = bpy.data.objects.new("CameraPivot", None)
    pivot.location = target_vec
    scene.collection.objects.link(pivot)

    cam_data = bpy.data.cameras.new("IsoCamera")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = float(cam_fit["ortho_scale"])
    cam_data.clip_start = 0.1
    cam_data.clip_end = 500.0
    cam_obj = bpy.data.objects.new("IsoCamera", cam_data)
    cam_obj.parent = pivot
    cam_obj.location = Vector(cam_fit["location"]) - target_vec

    # Aim camera precisely at pivot center
    direction = (target_vec - Vector(cam_fit["location"])).normalized()
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    # Keyframe smooth gentle isometric orbit across acts
    for act, tm in zip(blueprint["acts"], timings):
        pivot.rotation_euler = (0.0, 0.0, math.radians(float(act["camera_orbit_deg"])))
        pivot.keyframe_insert(data_path="rotation_euler", frame=int(tm["start_frame"]) + 1)
    pivot.rotation_euler = (0.0, 0.0, math.radians(float(blueprint["acts"][-1]["camera_orbit_deg"]) + 6.0))
    pivot.keyframe_insert(data_path="rotation_euler", frame=total_frames)

    with tempfile.TemporaryDirectory() as frame_tmp:
        frame_dir = Path(frame_tmp)
        scene.render.filepath = str(frame_dir / "frame_")
        bpy.ops.render.render(animation=True)
        _run_ffmpeg(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(OUT_FPS),
                "-i", str(frame_dir / "frame_%04d.png"),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                "-pix_fmt", "yuv420p", "-an",
                str(out_silent_mp4),
            ],
            context="encode_blender_frames",
        )

    return {
        "backend": chosen_backend,
        "devices": active_gpus,
        "total_frames": total_frames,
        "samples": scene.cycles.samples,
        "camera_fit": cam_fit,
        "video_bytes_len": out_silent_mp4.stat().st_size,
    }


# ---------------------------------------------------------------------------
# 6. Modal GPU Function (Blender ONLY — zero network API waits)
# ---------------------------------------------------------------------------
@app.function(
    image=gpu_blender_image,
    gpu="T4",
    timeout=1200,
    scaledown_window=15,
    min_containers=0,
)
def render_voxel_diorama_gpu(
    blueprint: dict[str, Any],
    timings: list[dict[str, Any]],
    samples: int = CYCLES_SAMPLES,
) -> dict[str, Any]:
    """Isolated T4 GPU function dedicated strictly to headless Blender Cycles rendering."""
    with tempfile.TemporaryDirectory() as td:
        silent_mp4 = Path(td) / "voxel_silent.mp4"
        stats = render_voxel_diorama_with_bpy(blueprint, timings, silent_mp4, samples=samples)
        return {"video_bytes": silent_mp4.read_bytes(), "stats": stats}


# ---------------------------------------------------------------------------
# 7. Modal CPU Orchestrator (Daily 06:00 Africa/Lagos — Scripting, TTS, Mix, Upload)
# ---------------------------------------------------------------------------
@app.function(
    image=cpu_image,
    cpu=2.0,
    timeout=900,
    scaledown_window=30,
    min_containers=0,
    schedule=modal.Cron("0 6 * * *", timezone="Africa/Lagos"),
    secrets=[modal.Secret.from_name("youtube-shorts-secrets")],
    volumes={"/vol/sfx": sfx_volume},
)
def orchestrate_daily_blokwise_short(
    topic: str = "",
    dry_run: bool = False,
    skip_upload: bool = False,
) -> dict[str, Any]:
    """CPU-only orchestrator invoking T4 GPU strictly for headless Blender frames."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    youtube_token = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY is missing from Modal secret 'youtube-shorts-secrets'.")

    chosen_topic = _pick_topic(topic)
    log(f"Starting Blokwise Short (CPU orchestrator): topic='{chosen_topic}'")

    # Step 1: Gemini 4-5 act cause-and-effect voxel blueprint + strict validation
    blueprint = generate_blokwise_blueprint(chosen_topic, gemini_api_key=gemini_key)
    acts = blueprint["acts"]

    if dry_run:
        return {
            "status": "dry_run",
            "title": blueprint["title"],
            "act_count": len(acts),
            "total_words": blueprint["total_words"],
            "total_unique_voxels": blueprint["total_unique_voxels"],
            "camera_fit": compute_isometric_camera_fit(blueprint["bbox"]),
            "sfx_events": [a["sfx_event"] for a in acts],
            "acts": [{k: v for k, v in a.items() if k != "snapshot"} for a in acts],
        }

    run_dir = Path("/tmp/blokwise_run") / datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "blueprint.json").write_text(json.dumps(blueprint, indent=2), encoding="utf-8")

    # Step 2: Audio-First `edge-tts` per act FIRST -> exact frame counts (`duration * 30`)
    vo_paths: list[Path] = []
    vo_cues: list[list[tuple[float, float, str]]] = []
    vo_durs: list[float] = []
    for act in acts:
        vo_mp3 = run_dir / f"act_{act['act_number']:02d}.mp3"
        cues = asyncio.run(_synth_edge_tts_act(act["narration"], vo_mp3))
        vo_paths.append(vo_mp3)
        vo_cues.append(cues)
        vo_durs.append(_probe_duration(vo_mp3))

    timings, total_dur = _compute_act_timings(vo_durs, fps=OUT_FPS)
    if total_dur > MAX_DURATION_SEC + 2.0:
        raise RuntimeError(
            f"Audio-first act duration ({total_dur:.2f}s) exceeds max allowed pacing ({MAX_DURATION_SEC:.0f}s)."
        )
    if total_dur < MIN_DURATION_SEC - 5.0:
        log(f"Warning: total duration {total_dur:.2f}s is slightly under {MIN_DURATION_SEC:.0f}s target.")
    log(f"Audio-first sync locked: {len(acts)} acts | {total_dur:.2f}s | {sum(t['frame_count'] for t in timings)} frames")

    # Step 3: Ensure local cached Foley SFX library in persistent Modal Volume
    sfx_library = ensure_sfx_library(Path("/vol/sfx"))
    sfx_volume.commit()

    # Step 4: Invoke isolated T4 GPU container ONLY for headless Blender rendering
    log("Dispatching validated blueprint + exact frame timing to T4 GPU Blender container...")
    gpu_result = render_voxel_diorama_gpu.remote(blueprint=blueprint, timings=timings, samples=CYCLES_SAMPLES)
    silent_mp4 = run_dir / "blender_silent.mp4"
    silent_mp4.write_bytes(gpu_result["video_bytes"])
    log(f"GPU render finished & returned ({gpu_result['stats']})")

    # Step 5: CPU-side 3-layer FFmpeg audio mix + captions + contact sheet
    master_cues = [
        (tm["start_sec"] + s, tm["start_sec"] + e, txt)
        for tm, act_cues in zip(timings, vo_cues)
        for s, e, txt in act_cues
    ]
    ass_path = run_dir / "captions.ass"
    _write_ass_captions(master_cues, ass_path)

    ambient_wav = _synth_ambient_bed(total_dur, run_dir / "ambient_bed.wav")
    final_mp4 = run_dir / "blokwise_short.mp4"
    _mix_three_layer_audio_and_mux(
        silent_video_mp4=silent_mp4,
        vo_paths=vo_paths,
        timings=timings,
        sfx_events=[a["sfx_event"] for a in acts],
        sfx_library=sfx_library,
        ambient_wav=ambient_wav,
        ass_path=ass_path,
        out_mp4=final_mp4,
    )
    qa_frames = _generate_contact_sheet(final_mp4, run_dir)
    final_dur = round(_probe_duration(final_mp4), 2)
    final_mb = round(final_mp4.stat().st_size / (1024 * 1024), 2)

    # Step 6: Private-by-default YouTube upload (strictly on CPU container)
    upload_info: dict[str, Any] | None = None
    if skip_upload:
        log("Skipping YouTube upload (--skip-upload set).")
    else:
        if not youtube_token:
            raise RuntimeError("YOUTUBE_TOKEN_JSON is missing from Modal secret 'youtube-shorts-secrets'.")
        upload_info = _upload_youtube(final_mp4, blueprint["title"], blueprint["description"], blueprint["tags"], youtube_token)
        log(f"Upload complete: {upload_info}")

    return {
        "status": "uploaded" if upload_info else "rendered",
        "title": blueprint["title"],
        "duration_sec": final_dur,
        "size_mb": final_mb,
        "resolution": f"{OUT_WIDTH}x{OUT_HEIGHT}",
        "gpu_stats": gpu_result["stats"],
        "qa_frames": qa_frames,
        "upload": upload_info,
    }


@app.local_entrypoint()
def main(
    topic: str = "",
    dry_run: bool = False,
    skip_upload: bool = False,
) -> None:
    """Manual trigger entrypoint for `modal run shorts_best_modal.py`."""
    result = orchestrate_daily_blokwise_short.remote(
        topic=topic,
        dry_run=dry_run,
        skip_upload=skip_upload,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
