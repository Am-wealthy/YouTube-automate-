#!/usr/bin/env python3
"""
Kaggle free T4 GPU automatic backup runner (`kaggle_backup/shorts_backup.py`)
for the daily cinematic 3D-animated YouTube Shorts pipeline.

Triggered automatically by `.github/workflows/daily_shorts_failover.yml` via:
    kaggle kernels push -p ./kaggle_backup

Mirrors `shorts_best_modal.py` exactly:
  - Locked Pixar-meets-Unreal-Engine-5 style prefix + consistent character profile
  - SDXL-Turbo 9:16 keyframes upscaled to 1080x1920 PNG
  - Stable Video Diffusion (img2vid-xt) hero clips for scenes 1-2 only (Ken Burns fallback)
  - Smooth FFmpeg Ken Burns zoompan (1.0x -> 1.09x) for scenes 3-8
  - Edge-TTS (`en-US-ChristopherNeural`, rate -10%, pitch -6Hz, 0.35s breath pause)
  - Dark ambient sine/pinknoise bed + sidechaincompress auto-ducking + low bass hits
  - xfade (0.35s), bold centered 3-4 word captions, cinema color grade, loudnorm=-16 LUFS
  - 3-frame contact sheet (`frame_start.jpg`, `frame_mid.jpg`, `frame_end.jpg`, `contact_sheet.jpg`)
  - Private YouTube upload (`privacyStatus: "private"`) with `#Shorts` in title/description

Configure these two Kaggle Secrets inside the kernel (Add-ons -> Secrets):
  - GEMINI_API_KEY
  - YOUTUBE_TOKEN_JSON
Never hardcode credentials in this file.
"""

from __future__ import annotations

import asyncio
import gc
import importlib.util
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Bootstrap runtime dependencies cleanly on Kaggle GPU image
# ---------------------------------------------------------------------------
REQUIRED_PIP_PACKAGES = (
    ("google.genai", "google-genai>=1.0.0"),
    ("edge_tts", "edge-tts>=7.0.0"),
    ("diffusers", "diffusers"),
    ("transformers", "transformers"),
    ("accelerate", "accelerate"),
    ("googleapiclient", "google-api-python-client>=2.140.0"),
    ("google_auth_oauthlib", "google-auth-oauthlib>=1.2.1"),
    ("imageio", "imageio"),
    ("imageio_ffmpeg", "imageio-ffmpeg"),
)


def _ensure_dependencies() -> None:
    missing = [pkg for mod, pkg in REQUIRED_PIP_PACKAGES if importlib.util.find_spec(mod) is None]
    if missing:
        print(f"Installing missing Kaggle dependencies: {missing}", flush=True)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", *missing],
            check=True,
        )
    if shutil.which("ffmpeg") is None:
        print("Installing ffmpeg via apt-get...", flush=True)
        subprocess.run(["apt-get", "update", "-qq"], check=True)
        subprocess.run(["apt-get", "install", "-y", "-qq", "ffmpeg", "fonts-dejavu-core"], check=True)


def _get_secret(name: str) -> str:
    """Read secret from Kaggle UserSecretsClient first, then environment variable."""
    env_val = os.getenv(name, "").strip()
    if env_val:
        return env_val
    try:
        from kaggle_secrets import UserSecretsClient  # type: ignore

        val = UserSecretsClient().get_secret(name)
        return str(val or "").strip()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Locked Creative Direction & Production Specs (matches shorts_best_modal.py)
# ---------------------------------------------------------------------------
LOCKED_STYLE_PREFIX = (
    "cinematic 3D animated short film still, ultra-detailed Pixar-meets-Unreal-Engine-5 realism, "
    "dramatic volumetric rim lighting, shallow depth of field, rich high-contrast shadows, "
    "vertical 9:16 composition, no text, no watermarks"
)
NEGATIVE_PROMPT = (
    "text, watermark, logo, subtitles, caption, frame border, blurry, low resolution, "
    "deformed face, extra fingers, extra limbs, flat 2d cartoon, plastic toy, low poly"
)

ALLOWED_SHOT_FRAMINGS = ("wide_scale", "medium_character", "close_reaction")
PRIMARY_MODEL = "gemini-helium"
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)

DEFAULT_IMAGE_MODEL_ID = "stabilityai/sdxl-turbo"
DEFAULT_VIDEO_MODEL_ID = "stabilityai/stable-video-diffusion-img2vid-xt"

OUT_WIDTH = 1080
OUT_HEIGHT = 1920
OUT_FPS = 30
KEYFRAME_GEN_W = 704
KEYFRAME_GEN_H = 1280
HERO_VIDEO_W = 512
HERO_VIDEO_H = 896
HERO_VIDEO_FRAMES = 25
HERO_VIDEO_FPS = 7
MAX_AI_VIDEO_SCENES = 2

KEN_BURNS_MAX_ZOOM = 1.09
XFADE_SEC = 0.35
BREATH_PAUSE_SEC = 0.35
COLOR_GRADE_FILTER = "eq=contrast=1.06:saturation=1.08,vignette=PI/6"

TTS_VOICE = "en-US-ChristopherNeural"
TTS_RATE = "-10%"
TTS_PITCH = "-6Hz"
BGM_VOLUME = 0.14
BASS_HIT_VOLUME = 0.55
LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"

MIN_SCENES = 7
MAX_SCENES = 8
MIN_WORDS = 115
MAX_WORDS = 145
TARGET_MIN_DURATION_SEC = 45.0
TARGET_MAX_DURATION_SEC = 60.0
HARD_MAX_DURATION_SEC = 62.0
MIN_TRIMMED_SCENES = 5
MAX_PAD_PER_SCENE_SEC = 0.80

PIPELINE_DESCRIPTION_FOOTER = (
    "Produced with the Modal/Kaggle T4 GPU 3D keyframe & motion pipeline "
    "(1080x1920, 30fps, edge-tts narration, sidechain-ducked dark ambient score)."
)
LEGACY_RENDERER_PATTERNS = (
    r"local remotion renderer",
    r"procedural 3d props?",
    r"gltf\s*2\.0(?:\s+builder)?",
    r"tense_disaster",
)

DAILY_TOPICS: tuple[str, ...] = (
    "What happens to you the exact second Earth stops spinning",
    "The night Lake Nyos in Cameroon released a silent invisible wave",
    "Why Antarctica's Blood Falls bleeds deep crimson beneath ancient ice",
    "The lone lighthouse keeper who vanished without leaving a footprint",
    "What a human would feel sinking past the deepest sunlit ocean trench",
    "How one quiet spark opened the 50-year burning crater of Darvaza",
    "Why nobody has ever been allowed back onto Surtsey Island",
    "What happens when you float alone at Point Nemo far from every shore",
    "The boiling river hidden beneath the silent Peruvian Amazon canopy",
    "Why drilling seven miles down into Earth suddenly had to stop",
)

HUMAN_KEYWORDS = (
    "he", "him", "his", "she", "her", "you", "your", "man", "woman", "boy", "girl",
    "child", "person", "people", "human", "explorer", "scientist", "astronaut",
    "traveler", "keeper", "pilot", "hiker", "character", "silhouette", "figure",
)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _run_ffmpeg(cmd: list[str], context: str = "ffmpeg") -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{context} failed (exit {proc.returncode}): {(proc.stderr or proc.stdout)[-1200:]}")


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


def _build_production_description(raw_desc: str, fallback_title: str) -> str:
    desc = str(raw_desc or fallback_title).strip()
    for pat in LEGACY_RENDERER_PATTERNS:
        desc = re.sub(pat, "", desc, flags=re.IGNORECASE)
    desc = re.sub(r"[ \t]{2,}", " ", desc)
    desc = re.sub(r"\n{3,}", "\n\n", desc).strip()
    if PIPELINE_DESCRIPTION_FOOTER.lower() not in desc.lower():
        desc = f"{desc}\n\n{PIPELINE_DESCRIPTION_FOOTER}"
    if "#shorts" not in desc.lower():
        desc = f"{desc}\n\n#Shorts #3DAnimation #ShortFilm #Documentary"
    return desc[:5000]


def _estimate_stitched_duration(seg_durs: list[float], xfade_sec: float = XFADE_SEC) -> float:
    if not seg_durs:
        return 0.0
    return max(0.0, sum(seg_durs) - xfade_sec * max(0, len(seg_durs) - 1))


def _enforce_duration_pacing(
    scenes: list[dict[str, Any]],
    vo_paths: list[Path],
    vo_cues: list[list[tuple[float, float, str]]],
    vo_durs: list[float],
    xfade_sec: float = XFADE_SEC,
    breath_sec: float = BREATH_PAUSE_SEC,
    target_min: float = TARGET_MIN_DURATION_SEC,
    target_max: float = TARGET_MAX_DURATION_SEC,
    hard_max: float = HARD_MAX_DURATION_SEC,
) -> tuple[list[dict[str, Any]], list[Path], list[list[tuple[float, float, str]]], list[float], float]:
    sc_list = [dict(s) for s in scenes]
    vp_list, vc_list, vd_list = list(vo_paths), list(vo_cues), list(vo_durs)

    def _compute_durs(cur_breath: float) -> list[float]:
        return [max(2.2, d + cur_breath + xfade_sec) for d in vd_list]

    cur_breath = breath_sec
    seg_durs = _compute_durs(cur_breath)
    proj = _estimate_stitched_duration(seg_durs, xfade_sec)

    if proj > hard_max:
        cur_breath = 0.12
        seg_durs = _compute_durs(cur_breath)
        proj = _estimate_stitched_duration(seg_durs, xfade_sec)

    while proj > hard_max and len(sc_list) > MIN_TRIMMED_SCENES:
        candidates = [i for i in range(1, len(sc_list) - 1) if sc_list[i].get("motion_type") != "ai_video"]
        drop_idx = candidates[-1] if candidates else len(sc_list) - 2
        sc_list.pop(drop_idx)
        vp_list.pop(drop_idx)
        vc_list.pop(drop_idx)
        vd_list.pop(drop_idx)
        seg_durs = _compute_durs(cur_breath)
        proj = _estimate_stitched_duration(seg_durs, xfade_sec)

    if proj > hard_max:
        raise RuntimeError(
            f"Projected Short duration ({proj:.2f}s) exceeds hard cap ({hard_max:.2f}s) even after trimming."
        )

    if proj < target_min and sc_list:
        cur_breath += min(MAX_PAD_PER_SCENE_SEC, (target_min - proj) / len(sc_list))
        seg_durs = _compute_durs(cur_breath)
        proj = _estimate_stitched_duration(seg_durs, xfade_sec)

    for idx, sc in enumerate(sc_list):
        sc["scene_number"] = idx + 1
        sc["motion_type"] = "ai_video" if idx < MAX_AI_VIDEO_SCENES else "ken_burns"

    if proj > target_max:
        log(f"Note: projected duration {proj:.2f}s is slightly over {target_max:.0f}s target (within {hard_max:.0f}s cap).")
    return sc_list, vp_list, vc_list, seg_durs, round(proj, 2)


def _build_locked_prompt(raw_prompt: str, character_profile: str, shot_framing: str) -> str:
    body = re.sub(r"\s+", " ", str(raw_prompt or "").strip())
    if body.lower().startswith(LOCKED_STYLE_PREFIX.lower()):
        body = body[len(LOCKED_STYLE_PREFIX) :].lstrip(" ,.-:")

    low = body.lower()
    char_clean = re.sub(r"\s+", " ", str(character_profile or "").strip())
    mentions_human = shot_framing in ("medium_character", "close_reaction") or any(
        re.search(rf"\b{re.escape(w)}\b", low) for w in HUMAN_KEYWORDS
    )
    if shot_framing == "wide_scale" and "foreground" not in low:
        char_clause = (
            f"the foreground character ({char_clean})"
            if char_clean and char_clean[:28].lower() not in low
            else "the foreground character"
        )
        body = (
            f"single unified wide-to-medium cinematic composition showing both the curved Earth horizon "
            f"in the background and {char_clause} experiencing the physical force, {body}"
        )
    elif char_clean and mentions_human and char_clean[:28].lower() not in low:
        body = f"{char_clean}, {body}" if body else char_clean
    return f"{LOCKED_STYLE_PREFIX}, {body}" if body else LOCKED_STYLE_PREFIX


def _normalize_script(raw: dict[str, Any], topic: str) -> dict[str, Any]:
    raw_scenes = raw.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("Gemini script JSON returned an empty 'scenes' list.")

    character_profile = re.sub(
        r"\s+",
        " ",
        str(
            raw.get("character_profile")
            or "a young traveler wearing a weathered navy expedition parka, warm amber scarf, dark boots, expressive eyes"
        ).strip(),
    )

    scenes: list[dict[str, Any]] = []
    for item in raw_scenes[:MAX_SCENES]:
        if not isinstance(item, dict):
            continue
        narration = re.sub(r"\s+", " ", str(item.get("narration") or "").strip())
        if not narration:
            continue
        raw_framing = re.sub(r"[\s-]+", "_", str(item.get("shot_framing") or "").strip().lower()).strip("_")
        shot_framing = raw_framing if raw_framing in ALLOWED_SHOT_FRAMINGS else "medium_character"
        scenes.append(
            {
                "scene_number": len(scenes) + 1,
                "narration": narration,
                "shot_framing": shot_framing,
                "visual_prompt": _build_locked_prompt(str(item.get("visual_prompt") or narration), character_profile, shot_framing),
                "motion_type": "ai_video" if len(scenes) < MAX_AI_VIDEO_SCENES else "ken_burns",
            }
        )
    if not scenes:
        raise ValueError("No valid scenes after normalization.")

    raw_title = str(raw.get("title") or topic).strip()
    title = _ensure_shorts_tag(raw_title, 100)
    desc = _build_production_description(str(raw.get("description") or raw_title), title)
    tags = ["Shorts", "3DAnimation", "ShortFilm", "Documentary", "Mystery"]
    for t in raw.get("tags") or []:
        c = str(t).strip().lstrip("#")
        if c and c.lower() not in {x.lower() for x in tags}:
            tags.append(c)
    return {
        "title": title,
        "description": desc,
        "tags": tags[:20],
        "character_profile": character_profile,
        "total_words": sum(len(s["narration"].split()) for s in scenes),
        "scenes": scenes,
    }


def generate_cinema_script(topic: str, gemini_api_key: str) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=gemini_api_key)
    models = list(dict.fromkeys([os.getenv("GEMINI_MODEL", PRIMARY_MODEL).strip() or PRIMARY_MODEL, *FALLBACK_MODELS]))
    system_instruction = (
        "You are a cinematic 3D animated short-film director (Holy Stories / 1260 Days style). "
        "Calm, solemn, awe-inspiring narration for edge-tts en-US-ChristopherNeural (-10% rate, -6Hz pitch). "
        "No text or watermarks inside visuals."
    )
    prompt = (
        f"Direct a 45-60s vertical 9:16 Short about: \"{topic}\".\n"
        f"Word count: {MIN_WORDS}-{MAX_WORDS} words across {MIN_SCENES}-{MAX_SCENES} scenes (1 short sentence/scene).\n"
        f"EVERY visual_prompt must start verbatim with:\n\"{LOCKED_STYLE_PREFIX}\"\n"
        "Include one consistent character_profile, shot_framing (wide_scale | medium_character | close_reaction), "
        "and motion_type (ai_video for scenes 1-2 ONLY, ken_burns for scenes 3-8). Include #Shorts in title/description.\n"
        "Return valid JSON only."
    )
    last_err: Exception | None = None
    best_script: dict[str, Any] | None = None
    best_dist = 10_000
    target_mid = (MIN_WORDS + MAX_WORDS) / 2.0

    for sweep in range(2):
        for model_name in models:
            try:
                log(f"Calling Gemini '{model_name}' (sweep {sweep + 1})...")
                nudge = ""
                if best_script is not None and sweep > 0:
                    nudge = (
                        f"\n\nIMPORTANT: Your previous draft had {best_script['total_words']} words. "
                        f"Adjust tightly to {MIN_WORDS}-{MAX_WORDS} words TOTAL so narration lands strictly between 45 and 60 seconds."
                    )
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt + nudge,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        max_output_tokens=8192,
                        temperature=0.72,
                    ),
                )
                txt = (resp.text or "").strip()
                if txt.startswith("```"):
                    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
                script = _normalize_script(json.loads(txt), topic)
                wc = int(script["total_words"])
                dist = 0 if MIN_WORDS <= wc <= MAX_WORDS else min(abs(wc - MIN_WORDS), abs(wc - MAX_WORDS))
                if best_script is None or dist < best_dist or (dist == best_dist and abs(wc - target_mid) < abs(best_script["total_words"] - target_mid)):
                    best_script, best_dist = script, dist
                if MIN_WORDS <= wc <= MAX_WORDS:
                    return script
                log(f"  Word count {wc} outside {MIN_WORDS}-{MAX_WORDS}; retrying for tighter 45-60s pacing...")
            except Exception as exc:
                last_err = exc
                log(f"  Model '{model_name}' failed: {str(exc)[:200]}")
                if "404" in str(exc) or "NOT_FOUND" in str(exc):
                    continue
                time.sleep(2.0 + random.uniform(0.3, 1.2))
        if best_script is not None and best_dist <= 15:
            return best_script
        if sweep == 0:
            time.sleep(6.0)
    if best_script is not None:
        return best_script
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def _free_gpu() -> None:
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def render_keyframes(scenes: list[dict[str, Any]], out_dir: Path, seed_base: int) -> list[Path]:
    import torch
    from PIL import Image
    from diffusers import AutoPipelineForText2Image

    model_id = os.getenv("IMAGE_MODEL_ID", DEFAULT_IMAGE_MODEL_ID).strip() or DEFAULT_IMAGE_MODEL_ID
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    is_turbo = "turbo" in model_id.lower() or "schnell" in model_id.lower()

    pipe = AutoPipelineForText2Image.from_pretrained(
        model_id,
        torch_dtype=dtype,
        variant="fp16" if dtype == torch.float16 and "sdxl" in model_id.lower() else None,
        use_safetensors=True,
    ).to(device)
    if hasattr(pipe, "enable_attention_slicing"):
        pipe.enable_attention_slicing()
    if hasattr(pipe, "enable_vae_slicing"):
        pipe.enable_vae_slicing()

    out_paths: list[Path] = []
    try:
        for sc in scenes:
            num = int(sc["scene_number"])
            gen = torch.Generator(device=device).manual_seed(seed_base + num)
            log(f"  [keyframe {num}/{len(scenes)}] ({sc['shot_framing']})")
            img = pipe(
                prompt=sc["visual_prompt"],
                negative_prompt=None if is_turbo else NEGATIVE_PROMPT,
                width=KEYFRAME_GEN_W,
                height=KEYFRAME_GEN_H,
                num_inference_steps=4 if is_turbo else 24,
                guidance_scale=0.0 if is_turbo else 7.0,
                generator=gen,
            ).images[0]
            dest = out_dir / f"keyframe_{num:02d}.png"
            img.convert("RGB").resize((OUT_WIDTH, OUT_HEIGHT), Image.Resampling.LANCZOS).save(dest)
            out_paths.append(dest)
    finally:
        del pipe
        _free_gpu()
    return out_paths


def animate_hero_scenes(hero_items: list[tuple[dict[str, Any], Path]], out_dir: Path) -> dict[int, Path]:
    import torch
    from PIL import Image
    from diffusers import StableVideoDiffusionPipeline
    from diffusers.utils import export_to_video

    if not hero_items or not torch.cuda.is_available():
        return {}

    animated: dict[int, Path] = {}
    pipe = None
    try:
        pipe = StableVideoDiffusionPipeline.from_pretrained(
            os.getenv("VIDEO_MODEL_ID", DEFAULT_VIDEO_MODEL_ID).strip() or DEFAULT_VIDEO_MODEL_ID,
            torch_dtype=torch.float16,
            variant="fp16",
        )
        pipe.enable_model_cpu_offload()
        if hasattr(pipe, "unet") and hasattr(pipe.unet, "enable_forward_chunking"):
            pipe.unet.enable_forward_chunking(chunk_size=1, dim=1)
        if hasattr(pipe, "enable_vae_slicing"):
            pipe.enable_vae_slicing()

        for sc, img_path in hero_items[:MAX_AI_VIDEO_SCENES]:
            num = int(sc["scene_number"])
            try:
                img = Image.open(img_path).convert("RGB").resize((HERO_VIDEO_W, HERO_VIDEO_H), Image.Resampling.LANCZOS)
                gen = torch.Generator(device="cuda").manual_seed(2026 + num)
                log(f"  [ai_video {num}] Animating {HERO_VIDEO_FRAMES} frames on Kaggle T4...")
                frames = pipe(
                    img,
                    width=HERO_VIDEO_W,
                    height=HERO_VIDEO_H,
                    num_frames=HERO_VIDEO_FRAMES,
                    decode_chunk_size=4,
                    motion_bucket_id=88,
                    noise_aug_strength=0.04,
                    num_inference_steps=18,
                    generator=gen,
                ).frames[0]
                dest = out_dir / f"hero_raw_{num:02d}.mp4"
                export_to_video(frames, str(dest), fps=HERO_VIDEO_FPS)
                animated[num] = dest
            except Exception as exc:
                log(f"  [ai_video {num}] Failed ({exc}); falling back to Ken Burns.")
    except Exception as exc:
        log(f"SVD load failed ({exc}); falling back to Ken Burns.")
    finally:
        if pipe is not None:
            del pipe
        _free_gpu()
    return animated


async def _synth_edge_tts(text: str, out_mp3: Path) -> list[tuple[float, float, str]]:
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
    dur = max(0.6, _probe_duration(out_mp3))
    if not words:
        toks = text.split()
        groups = [" ".join(toks[i : i + 4]) for i in range(0, len(toks), 4)] or [text]
        step = dur / len(groups)
        return [(i * step, (i + 1) * step, g) for i, g in enumerate(groups)]
    return [(words[i][0], max(words[i][0] + 0.25, min(dur, words[min(i + 3, len(words) - 1)][1])), " ".join(x[2] for x in words[i : i + 4])) for i in range(0, len(words), 4)]


def _fmt_ass_ts(sec: float) -> str:
    cs_all = max(0, int(round(sec * 100)))
    return f"{cs_all // 360000}:{(cs_all // 6000) % 60:02d}:{(cs_all // 100) % 60:02d}.{cs_all % 100:02d}"


def _write_ass(cues: list[tuple[float, float, str]], out_ass: Path) -> None:
    lines = [
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: CinemaCap,DejaVu Sans,68,&H00FFFFFF,&H00FFFFFF,&H00000000,&HAA000000,-1,0,0,0,100,100,1,0,1,6,3,2,70,70,340,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ]
    for s, e, txt in cues:
        clean = re.sub(r"\s+", " ", txt).strip().replace("{", "(").replace("}", ")")
        if clean and e > s:
            lines.append(f"Dialogue: 0,{_fmt_ass_ts(s)},{_fmt_ass_ts(e)},CinemaCap,,0,0,0,,{clean}\n")
    out_ass.write_text("".join(lines), encoding="utf-8")


def _synth_dark_ambient(duration_sec: float, out_wav: Path) -> Path:
    dur = max(12.0, duration_sec + 4.0)
    fc = (
        f"sine=frequency=52:duration={dur:.2f},volume=0.34[s1];"
        f"sine=frequency=78:duration={dur:.2f},volume=0.20[s2];"
        f"sine=frequency=104:duration={dur:.2f},tremolo=f=0.12:d=0.65,volume=0.10[s3];"
        f"anoisesrc=color=pink:duration={dur:.2f}:amplitude=0.045,lowpass=f=240[n];"
        "[s1][s2][s3][n]amix=inputs=4:normalize=0,lowpass=f=380,aecho=0.8:0.86:200:0.35,"
        "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"
    )
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-filter_complex", fc, "-map", "[out]", "-t", f"{dur:.2f}", str(out_wav)], "synth_dark_ambient")
    return out_wav


def _synth_bass_hit(out_wav: Path) -> Path:
    fc = (
        "sine=frequency=82:duration=1.4,asetrate=48000*0.72,aresample=48000,"
        "afade=t=in:st=0:d=0.03,afade=t=out:st=0.25:d=1.15,lowpass=f=180,volume=0.95[b];"
        "anoisesrc=color=pink:duration=0.45:amplitude=0.18,lowpass=f=320,afade=t=in:st=0:d=0.02,afade=t=out:st=0.08:d=0.37[n];"
        "[b][n]amix=inputs=2:normalize=0,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"
    )
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-filter_complex", fc, "-map", "[out]", "-t", "1.40", str(out_wav)], "synth_bass_hit")
    return out_wav


def _render_clip(num: int, kf: Path, hero_mp4: Path | None, vo: Path, seg_dur: float, out_mp4: Path) -> None:
    frames = max(OUT_FPS, int(round(seg_dur * OUT_FPS)))
    p = f"(on/{max(1, frames - 1)})"
    ease = f"({p}*{p}*(3-2*{p}))"
    delta = KEN_BURNS_MAX_ZOOM - 1.0
    motion = ("zoom_in", "pan_right", "zoom_out", "pan_left")[(num - 1) % 4]
    a_chain = f"[1:a]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,apad=whole_dur={seg_dur:.3f},atrim=0:{seg_dur:.3f}[aout]"

    if hero_mp4 is not None and hero_mp4.is_file():
        pts = min(2.2, max(1.0, seg_dur / max(0.5, _probe_duration(hero_mp4))))
        vf = f"[0:v]setpts={pts:.4f}*PTS,scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,crop=1080:1920,fps=30,setsar=1,format=yuv420p,tpad=stop_mode=clone:stop_duration={seg_dur:.3f},trim=0:{seg_dur:.3f}[vout]"
        in_args = ["-i", str(hero_mp4)]
    else:
        if motion == "zoom_out":
            zp = f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.2f}-{delta:.2f}*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30"
        elif motion == "pan_left":
            zp = f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.2f}':x='(iw-iw/zoom)*(1-{ease})':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30"
        elif motion == "pan_right":
            zp = f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.2f}':x='(iw-iw/zoom)*{ease}':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30"
        else:
            zp = f"zoompan=z='1.0+{delta:.2f}*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30"
        vf = f"[0:v]scale=1440:2560:force_original_aspect_ratio=increase:flags=bicubic,crop=1440:2560,{zp},fps=30,setsar=1,format=yuv420p,trim=0:{seg_dur:.3f}[vout]"
        in_args = ["-loop", "1", "-t", f"{seg_dur:.3f}", "-i", str(kf)]

    _run_ffmpeg(
        ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", *in_args, "-i", str(vo),
         "-filter_complex", f"{vf};{a_chain}", "-map", "[vout]", "-map", "[aout]", "-t", f"{seg_dur:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", str(out_mp4)],
        f"render_clip_{num:02d}",
    )


def _upload_youtube_private(video_path: Path, title: str, description: str, tags: list[str], token_json: str) -> dict[str, Any]:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_json)
    creds = Credentials.from_authorized_user_info(info, scopes=["https://www.googleapis.com/auth/youtube.upload"])
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    yt = build("youtube", "v3", credentials=creds)
    privacy_status = _resolve_privacy_status()
    body = {
        "snippet": {"title": _ensure_shorts_tag(title, 100), "description": _build_production_description(description, title), "tags": tags[:20], "categoryId": "27"},
        "status": {"privacyStatus": privacy_status, "selfDeclaredMadeForKids": False},
    }
    req = yt.videos().insert(part="snippet,status", body=body, media_body=MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024), notifySubscribers=False)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp.get("id")
    return {"videoId": vid, "privacyStatus": resp.get("status", {}).get("privacyStatus", privacy_status), "watchUrl": f"https://www.youtube.com/watch?v={vid}" if vid else None}


def main() -> None:
    _ensure_dependencies()
    gemini_key = _get_secret("GEMINI_API_KEY")
    youtube_token = _get_secret("YOUTUBE_TOKEN_JSON")
    if not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY in Kaggle Secrets / env vars.")

    topic = os.getenv("TOPIC_OVERRIDE", "").strip() or DAILY_TOPICS[datetime.now(timezone.utc).timetuple().tm_yday % len(DAILY_TOPICS)]
    run_dir = Path("/kaggle/working/shorts_backup") if Path("/kaggle/working").is_dir() else Path("output/kaggle_backup")
    run_dir.mkdir(parents=True, exist_ok=True)
    log(f"Kaggle GPU backup running for topic: '{topic}'")

    script = generate_cinema_script(topic, gemini_key)
    scenes = script["scenes"]
    (run_dir / "script.json").write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")

    vo_paths, vo_cues, vo_durs = [], [], []
    for sc in scenes:
        vo_mp3 = run_dir / f"vo_{sc['scene_number']:02d}.mp3"
        cues = asyncio.run(_synth_edge_tts(sc["narration"], vo_mp3))
        vo_paths.append(vo_mp3)
        vo_cues.append(cues)
        vo_durs.append(_probe_duration(vo_mp3))

    scenes, vo_paths, vo_cues, seg_durs, proj_dur = _enforce_duration_pacing(
        scenes=scenes,
        vo_paths=vo_paths,
        vo_cues=vo_cues,
        vo_durs=vo_durs,
        xfade_sec=XFADE_SEC,
        breath_sec=BREATH_PAUSE_SEC,
    )
    script["scenes"] = scenes
    script["projected_duration_sec"] = proj_dur
    script["total_words"] = sum(len(s["narration"].split()) for s in scenes)
    (run_dir / "script.json").write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"Pacing gate passed: {len(scenes)} scenes | {script['total_words']} words | projected={proj_dur:.2f}s (cap={HARD_MAX_DURATION_SEC:.0f}s)")

    keyframes = render_keyframes(scenes, run_dir, seed_base=int(datetime.now(timezone.utc).strftime("%Y%m%d")) * 10)
    hero_items = [(sc, kf) for sc, kf in zip(scenes, keyframes) if sc["motion_type"] == "ai_video"][:MAX_AI_VIDEO_SCENES]
    hero_clips = animate_hero_scenes(hero_items, run_dir)

    clips: list[Path] = []
    for sc, kf, vo, dur in zip(scenes, keyframes, vo_paths, seg_durs):
        out_c = run_dir / f"scene_{sc['scene_number']:02d}.mp4"
        _render_clip(sc["scene_number"], kf, hero_clips.get(sc["scene_number"]), vo, dur, out_c)
        clips.append(out_c)

    # Stitch with 0.35s xfade
    stitched = run_dir / "stitched.mp4"
    inputs, parts = [], []
    for i, p in enumerate(clips):
        inputs.extend(["-i", str(p)])
        parts.append(f"[{i}:v]fps=30,format=yuv420p,setsar=1,settb=AVTB[v{i}]")
        parts.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{i}]")
    offsets, acc, pv, pa = [0.0], seg_durs[0], "v0", "a0"
    for i in range(1, len(clips)):
        off = max(0.05, acc - XFADE_SEC)
        offsets.append(off)
        parts.append(f"[{pv}][v{i}]xfade=transition=fade:duration={XFADE_SEC:.2f}:offset={off:.3f}[xv{i}]")
        parts.append(f"[{pa}][a{i}]acrossfade=d={XFADE_SEC:.2f}:c1=tri:c2=tri[xa{i}]")
        acc, pv, pa = off + seg_durs[i], f"xv{i}", f"xa{i}"
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", ";".join(parts), "-map", f"[{pv}]", "-map", f"[{pa}]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", str(stitched)], "stitch_xfade")

    master_cues = [(offsets[i] + s, offsets[i] + e, t) for i, cl in enumerate(vo_cues) for s, e, t in cl]
    ass_path = run_dir / "captions.ass"
    _write_ass(master_cues, ass_path)

    total_dur = max(1.0, _probe_duration(stitched))
    bgm = _synth_dark_ambient(total_dur, run_dir / "dark_ambient.wav")
    hit = _synth_bass_hit(run_dir / "bass_hit.wav")
    esc_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    climax_t = offsets[min(len(offsets) - 1, max(1, len(offsets) - 2))] if len(offsets) > 1 else 0.0
    norm_a = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    fc = (
        f"[0:v]{COLOR_GRADE_FILTER},ass='{esc_ass}'[vout];"
        f"[0:a]{norm_a},asetpts=PTS-STARTPTS,asplit=2[vo][vosc];"
        f"[1:a]{norm_a},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,volume={BGM_VOLUME:.3f},afade=t=in:st=0:d=1.8,afade=t=out:st={max(0.5, total_dur - 2.6):.2f}:d=2.6[bgm];"
        "[bgm][vosc]sidechaincompress=threshold=0.04:ratio=3.0:attack=100:release=550:makeup=1[bgmd];"
        f"[2:a]{norm_a},volume={BASS_HIT_VOLUME:.2f},asplit=2[h0][h1];"
        f"[h0]adelay=0|0,asetpts=PTS-STARTPTS[hc0];[h1]adelay={int(round(climax_t * 1000))}|{int(round(climax_t * 1000))},asetpts=PTS-STARTPTS[hc1];"
        f"[vo][bgmd][hc0][hc1]amix=inputs=4:duration=first:dropout_transition=2:normalize=0,{LOUDNORM_FILTER},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[aout]"
    )
    final_mp4 = run_dir / "cinema_short_backup.mp4"
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-i", str(stitched), "-stream_loop", "-1", "-i", str(bgm), "-i", str(hit), "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-t", f"{total_dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", str(final_mp4)], "finalize_master")

    # 3-frame contact sheet before upload
    for fname, ts in [("frame_start.jpg", min(0.5, total_dur * 0.05)), ("frame_mid.jpg", total_dur * 0.5), ("frame_end.jpg", max(0.5, total_dur - 0.6))]:
        _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{ts:.3f}", "-i", str(final_mp4), "-frames:v", "1", "-q:v", "2", str(run_dir / fname)], f"qa_{fname}")
    _run_ffmpeg(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-i", str(run_dir / "frame_start.jpg"), "-i", str(run_dir / "frame_mid.jpg"), "-i", str(run_dir / "frame_end.jpg"), "-filter_complex", "[0:v][1:v][2:v]hstack=inputs=3[out]", "-map", "[out]", "-q:v", "3", str(run_dir / "contact_sheet.jpg")], "qa_sheet")

    final_dur = round(_probe_duration(final_mp4), 2)
    if final_dur > HARD_MAX_DURATION_SEC:
        raise RuntimeError(
            f"Final rendered Short duration ({final_dur:.2f}s) exceeded {HARD_MAX_DURATION_SEC:.0f}s hard cap; aborting upload."
        )
    if not youtube_token:
        log("YOUTUBE_TOKEN_JSON missing in Kaggle Secrets; saved video locally without uploading.")
        return

    res = _upload_youtube_private(final_mp4, script["title"], script["description"], script["tags"], youtube_token)
    log(f"Kaggle backup upload complete: {res}")


if __name__ == "__main__":
    main()
