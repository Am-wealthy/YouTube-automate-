#!/usr/bin/env python3
"""
Kaggle free T4 x2 GPU backup runner (`kaggle_backup/shorts_backup.py`)
for the Blokwise-style 3D voxel isometric cutaway YouTube Shorts pipeline.

Triggered automatically by `.github/workflows/daily_shorts_failover.yml` on `if: failure()`:
    kaggle kernels push -p ./kaggle_backup

Uses the EXACT same:
  - 4-5 act cause-and-effect JSON schema & strict voxel coordinate clamping (0..16)
  - Dynamic engineering/science/history topic pool (never hardcoded to one subject)
  - Audio-first `edge-tts` (`en-US-ChristopherNeural`, -10% rate, -6Hz pitch) -> `duration * 30` frames
  - Cached local `.wav` Foley SFX library mapped from `sfx_event` enum
  - Headless Blender (`bpy`) batch `bmesh` voxel builder with explicit Cycles CUDA/OptiX GPU check
  - 3-layer FFmpeg audio mix (Voice + adelay SFX ducked -14dB w/ swells + sidechaincompress ambient)
  - Bold centered ASS captions, 3-frame contact sheet, and `private`-default YouTube upload

Configure Kaggle Secrets (Add-ons -> Secrets):
  - GEMINI_API_KEY
  - YOUTUBE_TOKEN_JSON
Zero hardcoded credentials. Zero Remotion / glTF 2.0 / external SFX links.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REQUIRED_PIP = (
    ("google.genai", "google-genai>=1.0.0"),
    ("edge_tts", "edge-tts>=7.0.0"),
    ("bpy", "bpy"),
    ("googleapiclient", "google-api-python-client>=2.140.0"),
    ("google_auth_oauthlib", "google-auth-oauthlib>=1.2.1"),
)


def _ensure_dependencies() -> None:
    missing = [pkg for mod, pkg in REQUIRED_PIP if importlib.util.find_spec(mod) is None]
    if missing:
        print(f"Installing Kaggle dependencies: {missing}", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", *missing], check=True)
    need_sys_deps = shutil.which("ffmpeg") is None
    if not need_sys_deps:
        probe = subprocess.run([sys.executable, "-c", "import bpy"], capture_output=True, text=True)
        if probe.returncode != 0:
            print(f"bpy import probe failed ({(probe.stderr or probe.stdout).strip()}); installing system GL/X11 libraries...", flush=True)
            need_sys_deps = True
    if need_sys_deps:
        env = os.environ.copy()
        env["DEBIAN_FRONTEND"] = "noninteractive"
        subprocess.run(["apt-get", "update", "-qq"], check=True, env=env)
        subprocess.run(
            [
                "apt-get", "install", "-y", "-qq",
                "xorg", "libxkbcommon0", "libgl1", "libglu1-mesa", "libxi6",
                "libxrender1", "libsm6", "libxext6", "libxfixes3", "libxxf86vm1",
                "ffmpeg", "fonts-dejavu-core",
            ],
            check=True,
            env=env,
        )


def _get_secret(name: str) -> str:
    env_val = os.getenv(name, "").strip()
    if env_val:
        return env_val
    try:
        from kaggle_secrets import UserSecretsClient  # type: ignore

        return str(UserSecretsClient().get_secret(name) or "").strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Identical Schema, Specs & Topic Pool (Matches shorts_best_modal.py)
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

STAGE_ROLES: tuple[str, ...] = ("naive_attempt", "failure", "structural_fix", "working_system", "payoff")
SFX_EVENT_ENUM: tuple[str, ...] = (
    "water_flow", "splash", "crack", "crumble", "thud", "whoosh", "turbine_hum", "spark", "none"
)
SFX_ALIASES: dict[str, str] = {
    "water": "water_flow", "flow": "water_flow", "stream": "water_flow",
    "leak": "splash", "pour": "splash", "wave": "splash",
    "snap": "crack", "fracture": "crack", "stress": "crack",
    "collapse": "crumble", "debris": "crumble", "fall": "crumble",
    "impact": "thud", "drop": "thud", "slam": "thud",
    "wind": "whoosh", "sweep": "whoosh", "air": "whoosh",
    "hum": "turbine_hum", "engine": "turbine_hum", "spin": "turbine_hum",
    "electric": "spark", "arc": "spark", "short": "spark",
    "silent": "none", "silence": "none",
}
DEFAULT_PALETTE: dict[str, str] = {
    "stone": "#8e949e", "concrete": "#b9c0ca", "steel": "#475569", "wood": "#a16207",
    "earth": "#6e503b", "sand": "#e2c385", "water": "#38bdf8", "glass": "#bae6fd",
    "copper": "#d97706", "brick": "#b45349", "foliage": "#3f7d58", "energy": "#facc15",
    "signal_fail": "#ef4444", "signal_ok": "#22c55e",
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
    "Visuals rendered via headless Blender Cycles on Kaggle T4 x2 GPU backup (3D voxel isometric cutaway, "
    "1080x1920, 30fps) with audio-first synced Foley SFX and sidechain-ducked ambient score."
)
BANNED_DESC_PATTERNS = (
    r"local remotion renderer",
    r"procedural 3d props?",
    r"gltf\s*2\.0(?:\s+builder)?",
)


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}", flush=True)


def _run_ffmpeg(cmd: list[str], context: str = "ffmpeg") -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{context} failed ({proc.returncode}): {(proc.stderr or proc.stdout)[-1200:]}")


def _probe_duration(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {proc.stderr}")
    return max(0.0, float((proc.stdout or "0").strip() or 0.0))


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
    lx, hx = sorted((_clamp_int(box.get("x1", box.get("x", 0))), _clamp_int(box.get("x2", box.get("x", 0)))))
    ly, hy = sorted((_clamp_int(box.get("y1", box.get("y", 0))), _clamp_int(box.get("y2", box.get("y", 0)))))
    lz, hz = sorted((_clamp_int(box.get("z1", box.get("z", 0))), _clamp_int(box.get("z2", box.get("z", 0)))))
    mat = str(box.get("material") or "stone").strip().lower()
    mat = mat if mat in palette else "stone"
    hollow = bool(box.get("hollow", False))
    return [
        {"x": x, "y": y, "z": z, "material": mat}
        for x in range(lx, hx + 1)
        for y in range(ly, hy + 1)
        for z in range(lz, hz + 1)
        if not (hollow and lx < x < hx and ly < y < hy and lz < z < hz)
    ]


def validate_voxel_blueprint(raw: dict[str, Any], topic: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Blueprint JSON must be an object.")
    raw_acts = raw.get("acts")
    if not isinstance(raw_acts, list) or not (MIN_ACTS <= len(raw_acts) <= MAX_ACTS):
        raise ValueError(f"Blueprint must contain {MIN_ACTS}-{MAX_ACTS} acts.")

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
            raise ValueError(f"Act {idx + 1} must be an object.")
        narration = re.sub(r"\s+", " ", str(act.get("narration") or "").strip())
        if len(narration.split()) < 6:
            raise ValueError(f"Act {idx + 1} narration too short.")
        sfx_event = _normalize_sfx_event(act.get("sfx_event", "none"))
        raw_role = re.sub(r"[\s-]+", "_", str(act.get("stage_role") or "").strip().lower()).strip("_")
        stage_role = raw_role if raw_role in STAGE_ROLES else STAGE_ROLES[min(idx, len(STAGE_ROLES) - 1)]

        dedup_adds: dict[tuple[int, int, int], str] = {}
        for b in act.get("box_voxels") or []:
            if isinstance(b, dict):
                for v in _expand_box_spec(b, palette):
                    dedup_adds[(v["x"], v["y"], v["z"])] = v["material"]
        for v in act.get("add_voxels") or []:
            if isinstance(v, dict):
                mat = str(v.get("material") or "stone").strip().lower()
                dedup_adds[(_clamp_int(v.get("x", 0)), _clamp_int(v.get("y", 0)), _clamp_int(v.get("z", 0)))] = (
                    mat if mat in palette else "stone"
                )

        remove_coords: list[dict[str, int]] = []
        for r in act.get("remove_voxels") or []:
            if isinstance(r, dict):
                rc = (_clamp_int(r.get("x", 0)), _clamp_int(r.get("y", 0)), _clamp_int(r.get("z", 0)))
                remove_coords.append({"x": rc[0], "y": rc[1], "z": rc[2]})
                live_grid.pop(rc, None)

        recolors: list[dict[str, Any]] = []
        for rc_item in act.get("recolor_voxels") or []:
            if isinstance(rc_item, dict):
                c = (_clamp_int(rc_item.get("x", 0)), _clamp_int(rc_item.get("y", 0)), _clamp_int(rc_item.get("z", 0)))
                mat = str(rc_item.get("material") or "signal_fail").strip().lower()
                mat = mat if mat in palette else "signal_fail"
                recolors.append({"x": c[0], "y": c[1], "z": c[2], "material": mat})
                if c in live_grid:
                    live_grid[c] = mat

        moves: list[dict[str, Any]] = []
        for mv in act.get("move_voxels") or []:
            if isinstance(mv, dict):
                fx, fy, fz = _clamp_int(mv.get("x", 0)), _clamp_int(mv.get("y", 0)), _clamp_int(mv.get("z", 0))
                tx, ty, tz = _clamp_int(mv.get("to_x", fx)), _clamp_int(mv.get("to_y", fy)), _clamp_int(mv.get("to_z", fz))
                if (fx, fy, fz) != (tx, ty, tz):
                    mat = live_grid.pop((fx, fy, fz), str(mv.get("material") or "stone").strip().lower())
                    mat = mat if mat in palette else "stone"
                    live_grid[(tx, ty, tz)] = mat
                    seen_coords.add((tx, ty, tz))
                    moves.append({"x": fx, "y": fy, "z": fz, "to_x": tx, "to_y": ty, "to_z": tz, "material": mat})

        if len(live_grid) + len(dedup_adds) > MAX_TOTAL_VOXELS:
            dedup_adds = dict(list(dedup_adds.items())[: max(0, MAX_TOTAL_VOXELS - len(live_grid))])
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
            "snapshot": [{"x": x, "y": y, "z": z, "material": m} for (x, y, z), m in sorted(live_grid.items())],
        })

    if len(seen_coords) < MIN_TOTAL_VOXELS:
        raise ValueError(f"Blueprint has too few voxels ({len(seen_coords)} < {MIN_TOTAL_VOXELS}).")

    xs, ys, zs = [c[0] for c in seen_coords], [c[1] for c in seen_coords], [c[2] for c in seen_coords]
    title = _ensure_shorts_tag(str(raw.get("title") or topic).strip(), 100)
    desc = _build_description(str(raw.get("description") or title), title)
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
        "bbox": {"min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]},
        "total_words": sum(len(a["narration"].split()) for a in validated_acts),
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
    mn, mx = bbox["min"], bbox["max"]
    cx, cy, cz = (mn[0] + mx[0]) / 2.0, (mn[1] + mx[1]) / 2.0, (mn[2] + mx[2]) / 2.0
    dx, dy, dz = max(1.0, (mx[0] - mn[0]) + 1.0), max(1.0, (mx[1] - mn[1]) + 1.0), max(1.0, (mx[2] - mn[2]) + 1.0)
    el, az = math.radians(elevation_deg), math.radians(azimuth_deg)
    proj_w = dx * abs(math.sin(az)) + dy * abs(math.cos(az))
    proj_h = (dx * abs(math.cos(az)) + dy * abs(math.sin(az))) * math.sin(el) + dz * math.cos(el)
    ortho_scale = max(proj_h * padding, (proj_w * padding) / (width / float(height)), 6.0)
    dist = max(dx, dy, dz) * 3.8 + 18.0
    return {
        "target": [round(cx, 3), round(cy, 3), round(cz, 3)],
        "location": [
            round(cx + dist * math.cos(el) * math.cos(az), 3),
            round(cy + dist * math.cos(el) * math.sin(az), 3),
            round(cz + dist * math.sin(el), 3),
        ],
        "ortho_scale": round(ortho_scale, 3),
        "distance": round(dist, 3),
        "elevation_deg": elevation_deg,
        "azimuth_deg": azimuth_deg,
    }


def generate_blokwise_blueprint(topic: str, gemini_api_key: str) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=gemini_api_key)
    models = list(dict.fromkeys([os.getenv("GEMINI_MODEL", PRIMARY_MODEL).strip() or PRIMARY_MODEL, *FALLBACK_MODELS]))
    system_instruction = (
        "You are the Lead Voxel Director for a crisp 3D isometric cutaway educational Shorts channel. "
        "Explain engineering, science, or history mechanisms via cause-and-effect voxel stages. "
        "Calm, clear narration for en-US-ChristopherNeural (-10% rate, -6Hz pitch)."
    )
    prompt = (
        f"Design a {MIN_ACTS}-{MAX_ACTS} act progressive 3D voxel isometric cutaway Short for:\n\"{topic}\"\n"
        f"Acts: naive_attempt -> failure -> structural_fix -> working_system -> payoff.\n"
        f"Total spoken words: strictly {MIN_WORDS}-{MAX_WORDS} words (~50-65s).\n"
        f"Each act MUST include `sfx_event` from: {json.dumps(list(SFX_EVENT_ENUM))}.\n"
        f"Integer coordinates strictly {GRID_MIN}..{GRID_MAX}. Use `box_voxels` and/or `add_voxels` (120-900 voxels), "
        "plus `remove_voxels`, `recolor_voxels`, `move_voxels` for stage transitions. Include `#Shorts` in title & description. "
        "Return ONLY valid JSON."
    )
    last_err: Exception | None = None
    best_bp: dict[str, Any] | None = None
    best_dist = 10_000
    nudge = ""
    for sweep in range(3):
        for model_name in models:
            try:
                log(f"Calling Gemini '{model_name}' (sweep {sweep + 1})...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt + nudge,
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
                bp = validate_voxel_blueprint(json.loads(txt), topic)
                wc = int(bp["total_words"])
                dist = 0 if MIN_WORDS <= wc <= MAX_WORDS else min(abs(wc - MIN_WORDS), abs(wc - MAX_WORDS))
                if best_bp is None or dist < best_dist:
                    best_bp, best_dist = bp, dist
                if MIN_WORDS <= wc <= MAX_WORDS:
                    return bp
                nudge = f"\n\nFIX: Previous draft had {wc} words. Rewrite strictly within {MIN_WORDS}-{MAX_WORDS} words."
            except Exception as exc:
                last_err = exc
                nudge = f"\n\nVALIDATION ERROR: {str(exc)[:240]}"
                if "404" in str(exc) or "NOT_FOUND" in str(exc):
                    continue
                time.sleep(1.5 + random.uniform(0.2, 0.8))
        if best_bp is not None and best_dist <= 18:
            return best_bp
        if sweep < 2:
            time.sleep(3.0)
    if best_bp is not None:
        return best_bp
    raise RuntimeError(f"All Gemini models failed: {last_err}")


async def _synth_edge_tts_act(text: str, out_mp3: Path) -> list[tuple[float, float, str]]:
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=TTS_VOICE, rate=TTS_RATE, pitch=TTS_PITCH)
    audio_chunks: list[bytes] = []
    words: list[tuple[float, float, str]] = []
    async for chunk in comm.stream():
        if chunk.get("type") == "audio":
            audio_chunks.append(chunk["data"])
        elif chunk.get("type") == "WordBoundary":
            st = float(chunk.get("offset", 0)) / 10_000_000.0
            dr = max(0.08, float(chunk.get("duration", 0)) / 10_000_000.0)
            w = str(chunk.get("text") or "").strip()
            if w:
                words.append((st, st + dr, w))
    out_mp3.write_bytes(b"".join(audio_chunks))
    dur = max(1.0, _probe_duration(out_mp3))
    if not words:
        toks = text.split()
        groups = [" ".join(toks[i : i + 4]) for i in range(0, len(toks), 4)] or [text]
        step = dur / len(groups)
        return [(i * step, (i + 1) * step, g) for i, g in enumerate(groups)]
    return [(words[i][0], max(words[i][0] + 0.25, min(dur, words[min(i + 3, len(words) - 1)][1])), " ".join(x[2] for x in words[i : i + 4])) for i in range(0, len(words), 4)]


def ensure_sfx_library(sfx_dir: Path) -> dict[str, Path]:
    sfx_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "water_flow": (4.5, "anoisesrc=color=pink:duration=4.5:amplitude=0.35,bandpass=f=680:width_type=h:w=520,tremolo=f=2.4:d=0.32,afade=t=in:st=0:d=0.2,afade=t=out:st=4.2:d=0.3,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "splash": (1.6, "anoisesrc=color=white:duration=1.6:amplitude=0.55,bandpass=f=1250:width_type=h:w=1600,afade=t=in:st=0:d=0.02,afade=t=out:st=0.22:d=1.38[n];sine=frequency=420:duration=0.4,asetrate=48000*0.58,aresample=48000,volume=0.45[b];[n][b]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "crack": (1.1, "anoisesrc=color=white:duration=0.14:amplitude=0.85,highpass=f=900,lowpass=f=5200,afade=t=in:st=0:d=0.005,afade=t=out:st=0.03:d=0.11[c1];anoisesrc=color=pink:duration=0.6:amplitude=0.5,bandpass=f=1800:width_type=h:w=900,adelay=90|90,afade=t=out:st=0.18:d=0.42[c2];[c1][c2]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "crumble": (2.6, "anoisesrc=color=brown:duration=2.6:amplitude=0.65,lowpass=f=420,tremolo=f=9.0:d=0.65,afade=t=in:st=0:d=0.04,afade=t=out:st=1.4:d=1.2[r];anoisesrc=color=pink:duration=1.8:amplitude=0.35,bandpass=f=950:width_type=h:w=600,afade=t=out:st=0.8:d=1.0[g];[r][g]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "thud": (1.1, "sine=frequency=96:duration=1.1,asetrate=48000*0.65,aresample=48000,lowpass=f=180,afade=t=in:st=0:d=0.015,afade=t=out:st=0.12:d=0.95,volume=0.95[b];anoisesrc=color=brown:duration=0.32:amplitude=0.45,lowpass=f=240,afade=t=out:st=0.06:d=0.26[n];[b][n]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "whoosh": (1.4, "anoisesrc=color=pink:duration=1.4:amplitude=0.52,bandpass=f=520:width_type=h:w=700,afade=t=in:st=0:d=0.42,afade=t=out:st=0.52:d=0.88,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "turbine_hum": (4.5, "sine=frequency=58:duration=4.5,volume=0.42[h1];sine=frequency=116:duration=4.5,tremolo=f=4.5:d=0.45,volume=0.22[h2];anoisesrc=color=brown:duration=4.5:amplitude=0.18,lowpass=f=260[n];[h1][h2][n]amix=inputs=3:normalize=0,afade=t=in:st=0:d=0.25,afade=t=out:st=4.2:d=0.3,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
        "spark": (1.0, "anoisesrc=color=white:duration=1.0:amplitude=0.52,highpass=f=2400,tremolo=f=28.0:d=0.9,afade=t=in:st=0:d=0.01,afade=t=out:st=0.25:d=0.75[s1];sine=frequency=240:duration=0.35,volume=0.25,afade=t=out:st=0.05:d=0.3[s2];[s1][s2]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"),
    }
    paths: dict[str, Path] = {}
    for ev, (dur, fc) in specs.items():
        wav = sfx_dir / f"{ev}.wav"
        if not wav.is_file() or wav.stat().st_size < 1024:
            _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-filter_complex", fc, "-map", "[out]", "-t", f"{dur:.2f}", str(wav)], f"synth_sfx_{ev}")
        paths[ev] = wav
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
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-filter_complex", fc, "-map", "[out]", "-t", f"{dur:.2f}", str(out_wav)], "synth_ambient")
    return out_wav


def _compute_act_timings(vo_durs: list[float], fps: int = OUT_FPS) -> tuple[list[dict[str, Any]], float]:
    timings: list[dict[str, Any]] = []
    cursor_frame = 0
    for i, raw_d in enumerate(vo_durs):
        frame_count = max(fps, int(round(max(3.5, round(raw_d + ACT_BREATH_PAD_SEC, 3)) * fps)))
        timings.append({
            "act_index": i,
            "voice_duration_sec": round(raw_d, 3),
            "duration_sec": round(frame_count / float(fps), 3),
            "start_sec": round(cursor_frame / float(fps), 3),
            "end_sec": round((cursor_frame + frame_count) / float(fps), 3),
            "start_frame": cursor_frame,
            "end_frame": cursor_frame + frame_count - 1,
            "frame_count": frame_count,
        })
        cursor_frame += frame_count
    return timings, round(cursor_frame / float(fps), 3)


def _format_ass_ts(sec: float) -> str:
    cs = max(0, int(round(sec * 100)))
    return f"{cs // 360000}:{(cs // 6000) % 60:02d}:{(cs // 100) % 60:02d}.{cs % 100:02d}"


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
    total_dur = max(1.0, sum(t["duration_sec"] for t in timings))
    norm_a = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    inputs: list[str] = ["-i", str(silent_video_mp4)]
    idx_cursor = 1
    vo_labels, sfx_labels, filter_parts = [], [], []

    for i, (vo_p, tm) in enumerate(zip(vo_paths, timings)):
        inputs.extend(["-i", str(vo_p)])
        ms = int(round(tm["start_sec"] * 1000))
        filter_parts.append(f"[{idx_cursor}:a]{norm_a},atrim=0:{tm['duration_sec']:.3f},adelay={ms}|{ms},asetpts=PTS-STARTPTS[vact{i}]")
        vo_labels.append(f"[vact{i}]")
        idx_cursor += 1
    if len(vo_labels) == 1:
        filter_parts.append(f"{vo_labels[0]}apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f},asplit=2[vo_main][vo_sc]")
    else:
        filter_parts.append(f"{''.join(vo_labels)}amix=inputs={len(vo_labels)}:duration=longest:dropout_transition=0:normalize=0,apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f},asplit=2[vo_main][vo_sc]")

    bed_lin, swell_lin = 10.0 ** (SFX_BED_DB / 20.0), 10.0 ** (SFX_SWELL_DB / 20.0)
    for i, (ev, tm) in enumerate(zip(sfx_events, timings)):
        wav = sfx_library.get(ev)
        if ev == "none" or wav is None or not wav.is_file():
            continue
        inputs.extend(["-stream_loop", "-1", "-i", str(wav)])
        act_d = max(0.5, float(tm["duration_sec"]))
        ms = int(round(tm["start_sec"] * 1000))
        vol_expr = f"if(lt(t,{SFX_SWELL_SEC:.2f}),{swell_lin:.3f},max({bed_lin:.3f},{swell_lin:.3f}-({swell_lin - bed_lin:.3f})*(t-{SFX_SWELL_SEC:.2f})/0.35))"
        filter_parts.append(
            f"[{idx_cursor}:a]{norm_a},atrim=0:{act_d:.3f},asetpts=PTS-STARTPTS,volume='{vol_expr}':eval=frame,"
            f"afade=t=in:st=0:d=0.03,afade=t=out:st={max(0.1, act_d - 0.35):.2f}:d=0.35,adelay={ms}|{ms},asetpts=PTS-STARTPTS[sfx{i}]"
        )
        sfx_labels.append(f"[sfx{i}]")
        idx_cursor += 1

    inputs.extend(["-stream_loop", "-1", "-i", str(ambient_wav)])
    filter_parts.append(
        f"[{idx_cursor}:a]{norm_a},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,volume={BGM_VOLUME:.3f},"
        f"afade=t=in:st=0:d=1.6,afade=t=out:st={max(0.5, total_dur - 2.6):.2f}:d=2.6[bgm_raw]"
    )
    filter_parts.append("[bgm_raw][vo_sc]sidechaincompress=threshold=0.04:ratio=3.2:attack=90:release=550:makeup=1[bgm_duck]")

    mix_in = ["[vo_main]", "[bgm_duck]"]
    if sfx_labels:
        if len(sfx_labels) == 1:
            filter_parts.append(f"{sfx_labels[0]}apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}[sfx_bus]")
        else:
            filter_parts.append(f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:dropout_transition=0:normalize=0,apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}[sfx_bus]")
        mix_in.append("[sfx_bus]")

    filter_parts.append(
        f"{''.join(mix_in)}amix=inputs={len(mix_in)}:duration=first:dropout_transition=2:normalize=0,"
        f"{LOUDNORM_FILTER},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[aout]"
    )
    esc_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    filter_parts.append(f"[0:v]scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,crop={OUT_WIDTH}:{OUT_HEIGHT},fps={OUT_FPS},setsar=1,ass='{esc_ass}'[vout]")

    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", *inputs,
            "-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-map", "[aout]",
            "-t", f"{total_dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(OUT_FPS), "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", str(out_mp4),
        ],
        "mix_3layer_and_mux",
    )


def render_voxel_diorama_with_bpy(
    blueprint: dict[str, Any],
    timings: list[dict[str, Any]],
    out_silent_mp4: Path,
    samples: int = CYCLES_SAMPLES,
) -> dict[str, Any]:
    import bmesh
    import bpy
    from mathutils import Vector

    def hex_to_rgba(hx: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
        h = hx.lstrip("#")
        vals = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
        lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in vals]
        return (lin[0], lin[1], lin[2], alpha)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"

    prefs = bpy.context.preferences.addons["cycles"].preferences
    active_gpus, chosen_backend = [], ""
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
            log(f"Backend {backend} probe failed: {exc}")

    log(f"Active Cycles GPU devices (Kaggle): {active_gpus}")
    if not active_gpus:
        raise RuntimeError("FATAL: No CUDA/OptiX GPU active in Blender Cycles on Kaggle.")

    scene.cycles.device = "GPU"
    scene.cycles.samples = max(16, min(32, int(samples)))
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.04
    scene.cycles.max_bounces = 4
    scene.cycles.diffuse_bounces = 2
    scene.cycles.glossy_bounces = 2
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoiser = "OPENIMAGEDENOISE"
    except Exception:
        pass

    scene.render.resolution_x, scene.render.resolution_y, scene.render.fps = OUT_WIDTH, OUT_HEIGHT, OUT_FPS
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.view_settings.view_transform = "Filmic"
    scene.view_settings.look = "Medium High Contrast"
    total_frames = sum(int(t["frame_count"]) for t in timings)
    scene.frame_start, scene.frame_end = 1, total_frames

    world = bpy.data.worlds.new("BlokwiseWorld")
    scene.world = world
    world.use_nodes = True
    if bg := world.node_tree.nodes.get("Background"):
        bg.inputs[0].default_value = hex_to_rgba("#111827")
        bg.inputs[1].default_value = 0.65

    cam_fit = compute_isometric_camera_fit(blueprint["bbox"], OUT_WIDTH, OUT_HEIGHT)
    target_vec = Vector(cam_fit["target"])

    for name, loc, rot_deg, energy, size, color in (
        ("KeyLight", (target_vec.x + 22, target_vec.y + 8, target_vec.z + 28), (42, 0, 118), 3200.0, 18.0, "#fff4e0"),
        ("FillLight", (target_vec.x - 16, target_vec.y + 24, target_vec.z + 18), (52, 0, -145), 1100.0, 22.0, "#b8d4ff"),
        ("RimLight", (target_vec.x - 18, target_vec.y - 20, target_vec.z + 14), (62, 0, -45), 1600.0, 16.0, blueprint.get("theme_accent", "#f59e0b")),
    ):
        ld = bpy.data.lights.new(name=name, type="AREA")
        ld.energy, ld.size, ld.color = energy, size, hex_to_rgba(color)[:3]
        lo = bpy.data.objects.new(name, ld)
        lo.location, lo.rotation_euler = loc, tuple(math.radians(a) for a in rot_deg)
        scene.collection.objects.link(lo)

    floor_bm = bmesh.new()
    bmesh.ops.create_grid(floor_bm, x_segments=1, y_segments=1, size=60.0)
    floor_mesh = bpy.data.meshes.new("StudioFloorMesh")
    floor_bm.to_mesh(floor_mesh)
    floor_bm.free()
    floor_obj = bpy.data.objects.new("StudioFloor", floor_mesh)
    floor_obj.location = (target_vec.x, target_vec.y, float(blueprint["bbox"]["min"][2]) - 0.55)
    fmat = bpy.data.materials.new("StudioFloorMat")
    fmat.use_nodes = True
    if fbsdf := fmat.node_tree.nodes.get("Principled BSDF"):
        fbsdf.inputs["Base Color"].default_value = hex_to_rgba("#1b2333")
        fbsdf.inputs["Roughness"].default_value = 0.86
    floor_obj.data.materials.append(fmat)
    scene.collection.objects.link(floor_obj)

    materials = {}
    for mat_name, hx in blueprint["palette"].items():
        mat = bpy.data.materials.new(f"Mat_{mat_name}")
        mat.use_nodes = True
        if bsdf := mat.node_tree.nodes.get("Principled BSDF"):
            is_water, is_metal, is_emit = mat_name in ("water", "glass"), mat_name in ("steel", "copper"), mat_name in ("energy", "signal_ok", "signal_fail")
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

    half = 0.47
    offsets = ((-half,-half,-half),(half,-half,-half),(half,half,-half),(-half,half,-half),(-half,-half,half),(half,-half,half),(half,half,half),(-half,half,half))
    faces = ((0,3,2,1),(4,5,6,7),(0,1,5,4),(2,3,7,6),(1,2,6,5),(3,0,4,7))

    for act, tm in zip(blueprint["acts"], timings):
        by_mat: dict[str, list[tuple[int, int, int]]] = {}
        for v in act["snapshot"]:
            by_mat.setdefault(v["material"], []).append((v["x"], v["y"], v["z"]))
        s_frame, e_frame = int(tm["start_frame"]) + 1, int(tm["end_frame"]) + 1
        drop_len = min(14, max(6, int(tm["frame_count"] * 0.14)))
        for mat_name, coords in by_mat.items():
            bm = bmesh.new()
            for cx, cy, cz in coords:
                verts = [bm.verts.new((cx + ox, cy + oy, cz + oz)) for ox, oy, oz in offsets]
                for fi in faces:
                    bm.faces.new((verts[fi[0]], verts[fi[1]], verts[fi[2]], verts[fi[3]]))
            if coords:
                bmesh.ops.bevel(bm, geom=list(bm.edges), offset=0.045, segments=1, affect="EDGES", clamp_overlap=True)
            mesh = bpy.data.meshes.new(f"Act{act['act_number']}_{mat_name}")
            bm.to_mesh(mesh)
            bm.free()
            obj = bpy.data.objects.new(mesh.name, mesh)
            obj.data.materials.append(materials.get(mat_name) or materials["stone"])
            scene.collection.objects.link(obj)
            obj.hide_render = obj.hide_viewport = True
            obj.keyframe_insert("hide_render", frame=max(1, s_frame - 1))
            obj.keyframe_insert("hide_viewport", frame=max(1, s_frame - 1))
            obj.hide_render = obj.hide_viewport = False
            obj.keyframe_insert("hide_render", frame=s_frame)
            obj.keyframe_insert("hide_viewport", frame=s_frame)
            if act["stage_role"] == "failure":
                for step_i, ox in enumerate((0.0, 0.16, -0.14, 0.08, 0.0)):
                    obj.location = (ox, 0.0, 0.0)
                    obj.keyframe_insert("location", frame=min(e_frame, s_frame + step_i * 3))
            else:
                obj.location = (0.0, 0.0, 1.15 if act["act_number"] == 1 else 0.45)
                obj.keyframe_insert("location", frame=s_frame)
                obj.location = (0.0, 0.0, 0.0)
                obj.keyframe_insert("location", frame=min(e_frame, s_frame + drop_len))
            if act["act_number"] < len(blueprint["acts"]):
                obj.hide_render = obj.hide_viewport = True
                obj.keyframe_insert("hide_render", frame=e_frame + 1)
                obj.keyframe_insert("hide_viewport", frame=e_frame + 1)

    pivot = bpy.data.objects.new("CameraPivot", None)
    pivot.location = target_vec
    scene.collection.objects.link(pivot)
    cam_data = bpy.data.cameras.new("IsoCamera")
    cam_data.type, cam_data.ortho_scale, cam_data.clip_start, cam_data.clip_end = "ORTHO", float(cam_fit["ortho_scale"]), 0.1, 500.0
    cam_obj = bpy.data.objects.new("IsoCamera", cam_data)
    cam_obj.parent = pivot
    cam_obj.location = Vector(cam_fit["location"]) - target_vec
    cam_obj.rotation_euler = (target_vec - Vector(cam_fit["location"])).normalized().to_track_quat("-Z", "Y").to_euler()
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj
    for act, tm in zip(blueprint["acts"], timings):
        pivot.rotation_euler = (0.0, 0.0, math.radians(float(act["camera_orbit_deg"])))
        pivot.keyframe_insert("rotation_euler", frame=int(tm["start_frame"]) + 1)
    pivot.rotation_euler = (0.0, 0.0, math.radians(float(blueprint["acts"][-1]["camera_orbit_deg"]) + 6.0))
    pivot.keyframe_insert("rotation_euler", frame=total_frames)

    with tempfile.TemporaryDirectory() as frame_tmp:
        fdir = Path(frame_tmp)
        scene.render.filepath = str(fdir / "frame_")
        bpy.ops.render.render(animation=True)
        _run_ffmpeg(
            ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-framerate", str(OUT_FPS),
             "-i", str(fdir / "frame_%04d.png"), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
             "-pix_fmt", "yuv420p", "-an", str(out_silent_mp4)],
            "encode_blender_frames",
        )
    return {"backend": chosen_backend, "devices": active_gpus, "total_frames": total_frames, "samples": scene.cycles.samples}


def _upload_youtube(video_path: Path, title: str, description: str, tags: list[str], token_json: str) -> dict[str, Any]:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_json)
    creds = Credentials.from_authorized_user_info(info, scopes=["https://www.googleapis.com/auth/youtube.upload"])
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    privacy = _resolve_privacy_status()
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {"title": _ensure_shorts_tag(title, 100), "description": _build_description(description, title), "tags": tags[:20], "categoryId": "27"},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    req = yt.videos().insert(part="snippet,status", body=body, media_body=MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024), notifySubscribers=False)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid_id = resp.get("id")
    return {"videoId": vid_id, "privacyStatus": resp.get("status", {}).get("privacyStatus", privacy), "watchUrl": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else None}


def main() -> None:
    _ensure_dependencies()
    gemini_key = _get_secret("GEMINI_API_KEY")
    youtube_token = _get_secret("YOUTUBE_TOKEN_JSON")
    if not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY in Kaggle Secrets / env vars.")

    topic = os.getenv("TOPIC_OVERRIDE", "").strip() or DYNAMIC_TOPICS[datetime.now(timezone.utc).timetuple().tm_yday % len(DYNAMIC_TOPICS)]
    run_dir = Path("/kaggle/working/blokwise_backup") if Path("/kaggle/working").is_dir() else Path("output/kaggle_backup")
    sfx_dir = run_dir / "sfx"
    run_dir.mkdir(parents=True, exist_ok=True)

    log(f"Kaggle T4 x2 backup starting: topic='{topic}'")
    blueprint = generate_blokwise_blueprint(topic, gemini_key)
    (run_dir / "blueprint.json").write_text(json.dumps(blueprint, indent=2), encoding="utf-8")

    acts = blueprint["acts"]
    vo_paths, vo_cues, vo_durs = [], [], []
    for act in acts:
        vo_mp3 = run_dir / f"act_{act['act_number']:02d}.mp3"
        vo_cues.append(asyncio.run(_synth_edge_tts_act(act["narration"], vo_mp3)))
        vo_paths.append(vo_mp3)
        vo_durs.append(_probe_duration(vo_mp3))

    timings, total_dur = _compute_act_timings(vo_durs, fps=OUT_FPS)
    if total_dur > MAX_DURATION_SEC + 2.0:
        raise RuntimeError(f"Audio-first act duration ({total_dur:.2f}s) exceeds {MAX_DURATION_SEC:.0f}s cap.")

    sfx_library = ensure_sfx_library(sfx_dir)
    silent_mp4 = run_dir / "blender_silent.mp4"
    gpu_stats = render_voxel_diorama_with_bpy(blueprint, timings, silent_mp4, samples=CYCLES_SAMPLES)
    log(f"Kaggle Blender GPU render finished: {gpu_stats}")

    master_cues = [(tm["start_sec"] + s, tm["start_sec"] + e, t) for tm, cl in zip(timings, vo_cues) for s, e, t in cl]
    ass_path = run_dir / "captions.ass"
    _write_ass_captions(master_cues, ass_path)

    ambient_wav = _synth_ambient_bed(total_dur, run_dir / "ambient_bed.wav")
    final_mp4 = run_dir / "blokwise_short_backup.mp4"
    _mix_three_layer_audio_and_mux(silent_mp4, vo_paths, timings, [a["sfx_event"] for a in acts], sfx_library, ambient_wav, ass_path, final_mp4)

    for fname, ts in [("frame_start.jpg", min(0.5, total_dur * 0.05)), ("frame_mid.jpg", total_dur * 0.5), ("frame_end.jpg", max(0.5, total_dur - 0.6))]:
        _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{ts:.3f}", "-i", str(final_mp4), "-frames:v", "1", "-q:v", "2", str(run_dir / fname)], f"qa_{fname}")
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-i", str(run_dir / "frame_start.jpg"), "-i", str(run_dir / "frame_mid.jpg"), "-i", str(run_dir / "frame_end.jpg"), "-filter_complex", "[0:v][1:v][2:v]hstack=inputs=3[out]", "-map", "[out]", "-q:v", "3", str(run_dir / "contact_sheet.jpg")], "qa_sheet")

    if not youtube_token:
        log("YOUTUBE_TOKEN_JSON missing in Kaggle Secrets; saved video locally without uploading.")
        return
    res = _upload_youtube(final_mp4, blueprint["title"], blueprint["description"], blueprint["tags"], youtube_token)
    log(f"Kaggle backup upload complete: {res}")


if __name__ == "__main__":
    main()
