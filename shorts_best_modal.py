#!/usr/bin/env python3
"""
Standalone cinematic 3D-animated YouTube Shorts pipeline (`shorts_best_modal.py`)
for Modal (T4 GPU).

Zero procedural glTF prop builders. Zero stock footage sites. Every daily vertical Short
(9:16, 1080x1920, 30fps, 45-60s) is directed, rendered, scored, and privately uploaded
as a single cohesive short film in the style of Holy Stories / 1260 Days.

Quickstart:
    1. Create Modal secret once:
       modal secret create youtube-shorts-secrets \\
         GEMINI_API_KEY="your_gemini_key" \\
         YOUTUBE_TOKEN_JSON='{"token":"...","refresh_token":"...","client_id":"...","client_secret":"..."}'

    2. Dry-run script & visual director check (fast, no GPU rendering):
       modal run shorts_best_modal.py --dry-run

    3. Render full Short without uploading:
       modal run shorts_best_modal.py --skip-upload --topic "What happens if Earth stopped spinning for one second?"

    4. Deploy daily 06:00 Africa/Lagos schedule:
       modal deploy shorts_best_modal.py

All secrets are read strictly from environment variables. No credentials are hardcoded.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import random
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import modal

# ---------------------------------------------------------------------------
# 1. Modal App, Container Image & Schedule
# ---------------------------------------------------------------------------
app = modal.App("youtube-shorts-cinema")

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-dejavu-core")
    .pip_install(
        "google-genai>=1.0.0",
        "edge-tts>=7.0.0",
        "requests>=2.32.0",
        "torch",
        "diffusers",
        "transformers",
        "accelerate",
        "safetensors",
        "sentencepiece",
        "imageio",
        "imageio-ffmpeg",
        "google-api-python-client>=2.140.0",
        "google-auth>=2.34.0",
        "google-auth-oauthlib>=1.2.1",
        "Pillow>=10.0.0",
    )
    .add_local_dir("assets/music", remote_path="/app/assets/music")
)

# ---------------------------------------------------------------------------
# Locked Creative Direction & Production Specs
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

# Fast ungated open-source T4 models (override via env IMAGE_MODEL_ID / VIDEO_MODEL_ID if desired)
DEFAULT_IMAGE_MODEL_ID = "stabilityai/sdxl-turbo"
DEFAULT_VIDEO_MODEL_ID = "stabilityai/stable-video-diffusion-img2vid-xt"

# Final master video format (YouTube Shorts 9:16)
OUT_WIDTH = 1080
OUT_HEIGHT = 1920
OUT_FPS = 30

# T4-safe vertical diffusion dimensions (multiples of 64 for SDXL / SVD latents)
KEYFRAME_GEN_W = 704     # ~720p vertical, Lanczos-upscaled to 1080x1920
KEYFRAME_GEN_H = 1280
HERO_VIDEO_W = 512       # ~512p vertical, Lanczos-upscaled to 1080x1920
HERO_VIDEO_H = 896
HERO_VIDEO_FRAMES = 25   # ~3.5s @ 7fps smoothly retimed to narration length
HERO_VIDEO_FPS = 7
MAX_AI_VIDEO_SCENES = 2  # Scenes 1-2 hook/climax opening kept fast under Modal $30/mo free credit

# Motion & editing polish
KEN_BURNS_MAX_ZOOM = 1.09
XFADE_SEC = 0.35
BREATH_PAUSE_SEC = 0.35
COLOR_GRADE_FILTER = "eq=contrast=1.06:saturation=1.08,vignette=PI/6"

# Voiceover & audio mastering
TTS_VOICE = "en-US-ChristopherNeural"
TTS_RATE = "-10%"
TTS_PITCH = "-6Hz"
BGM_VOLUME = 0.14
BASS_HIT_VOLUME = 0.55
LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"

# Script & duration pacing constraints (strict 45-60s vertical Short; reject/trim >62s pre-mux)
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
    "Produced with the Modal T4 GPU 3D keyframe & motion pipeline "
    "(1080x1920, 30fps, edge-tts narration, sidechain-ducked dark ambient score)."
)
LEGACY_RENDERER_PATTERNS = (
    r"local remotion renderer",
    r"procedural 3d props?",
    r"gltf\s*2\.0(?:\s+builder)?",
    r"tense_disaster",
)

# Rotating cinematic mystery/physics story pool when no --topic is passed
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
        tail = (proc.stderr or proc.stdout or "")[-1400:]
        raise RuntimeError(f"{context} failed (exit {proc.returncode}): {tail}")


def _probe_duration(path: Path) -> float:
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {proc.stderr}")
    return max(0.0, float((proc.stdout or "0").strip() or 0.0))


def _pick_daily_topic(explicit_topic: str = "") -> str:
    if explicit_topic.strip():
        return explicit_topic.strip()
    day_idx = datetime.now(timezone.utc).timetuple().tm_yday
    return DAILY_TOPICS[day_idx % len(DAILY_TOPICS)]


def _ensure_shorts_tag(text: str, max_len: int) -> str:
    clean = re.sub(r"\s+", " ", str(text or "").strip())
    if "#shorts" in clean.lower():
        return clean[:max_len]
    suffix = " #Shorts"
    return f"{clean[: max_len - len(suffix)].rstrip()}{suffix}"


def _resolve_privacy_status() -> str:
    """Default strictly to 'private' during testing/verification."""
    raw = os.getenv("YOUTUBE_PRIVACY_STATUS", "private").strip().lower()
    return raw if raw in ("private", "unlisted", "public") else "private"


def _build_production_description(raw_desc: str, fallback_title: str) -> str:
    """Strip any legacy Remotion/glTF references and attach Modal T4 3D attribution."""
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
    """Ensure stitched Short duration stays strictly <= hard_max (62s) before FFmpeg muxing.

    Strategy:
      1. If > hard_max, tighten breath pause down to 0.12s (never clipping spoken words).
      2. If still > hard_max, trim middle scene(s) while preserving Scene 1 hook & final outro
         (minimum MIN_TRIMMED_SCENES kept).
      3. If still > hard_max, raise RuntimeError to reject the oversized output pre-mux.
      4. If < target_min (45s), add restrained breath padding (up to +0.80s/scene).
    """
    sc_list = [dict(s) for s in scenes]
    vp_list = list(vo_paths)
    vc_list = list(vo_cues)
    vd_list = list(vo_durs)

    def _compute_durs(cur_breath: float) -> list[float]:
        return [max(2.2, d + cur_breath + xfade_sec) for d in vd_list]

    cur_breath = breath_sec
    seg_durs = _compute_durs(cur_breath)
    proj = _estimate_stitched_duration(seg_durs, xfade_sec)

    if proj > hard_max:
        # Step 1: tighten inter-scene breath pause gently (speech never clipped)
        cur_breath = 0.12
        seg_durs = _compute_durs(cur_breath)
        proj = _estimate_stitched_duration(seg_durs, xfade_sec)
        if proj <= hard_max:
            log(f"Pacing tightened breath pause ({breath_sec:.2f}s -> {cur_breath:.2f}s): {proj:.2f}s")

    # Step 2: drop middle filler scene(s) while keeping hook (0) and climax/outro (-1)
    trimmed_count = 0
    while proj > hard_max and len(sc_list) > MIN_TRIMMED_SCENES:
        # Pick the interior scene (never index 0 or -1; prefer non-ai_video scene)
        candidates = [i for i in range(1, len(sc_list) - 1) if sc_list[i].get("motion_type") != "ai_video"]
        drop_idx = candidates[-1] if candidates else len(sc_list) - 2
        dropped = sc_list.pop(drop_idx)
        vp_list.pop(drop_idx)
        vc_list.pop(drop_idx)
        vd_list.pop(drop_idx)
        trimmed_count += 1
        seg_durs = _compute_durs(cur_breath)
        proj = _estimate_stitched_duration(seg_durs, xfade_sec)
        log(
            f"Pacing trim #{trimmed_count}: removed middle scene '{dropped.get('narration', '')[:44]}...' "
            f"-> projected {proj:.2f}s"
        )

    if proj > hard_max:
        raise RuntimeError(
            f"Projected Short duration ({proj:.2f}s) exceeds hard cap ({hard_max:.2f}s) even after trimming. "
            "Rejecting output before FFmpeg muxing."
        )

    # Step 3: if slightly under target_min, add gentle breathing room (capped per scene)
    if proj < target_min and sc_list:
        needed = target_min - proj
        extra_each = min(MAX_PAD_PER_SCENE_SEC, needed / len(sc_list))
        cur_breath += extra_each
        seg_durs = _compute_durs(cur_breath)
        proj = _estimate_stitched_duration(seg_durs, xfade_sec)
        if proj < target_min - 0.05:
            log(f"Warning: Short projected duration is {proj:.2f}s (below {target_min:.0f}s target).")
        else:
            log(f"Pacing padded +{extra_each:.2f}s/scene breath room -> projected {proj:.2f}s")

    # Renumber sequentially and guarantee ai_video strictly on scenes 1-2
    for idx, sc in enumerate(sc_list):
        sc["scene_number"] = idx + 1
        sc["motion_type"] = "ai_video" if idx < MAX_AI_VIDEO_SCENES else "ken_burns"

    if proj > target_max:
        log(f"Note: projected duration {proj:.2f}s is slightly over {target_max:.0f}s target (within {hard_max:.0f}s hard cap).")

    return sc_list, vp_list, vc_list, seg_durs, round(proj, 2)


def _build_locked_prompt(raw_prompt: str, character_profile: str, shot_framing: str) -> str:
    """Guarantee every visual prompt begins with the exact locked cinema style prefix
    and weaves in the locked character profile whenever a human appears."""
    body = re.sub(r"\s+", " ", str(raw_prompt or "").strip())
    if body.lower().startswith(LOCKED_STYLE_PREFIX.lower()):
        body = body[len(LOCKED_STYLE_PREFIX) :].lstrip(" ,.-:")

    low = body.lower()
    char_clean = re.sub(r"\s+", " ", str(character_profile or "").strip())
    mentions_human = shot_framing in ("medium_character", "close_reaction") or any(
        re.search(rf"\b{re.escape(w)}\b", low) for w in HUMAN_KEYWORDS
    )

    # Reinforce unified single-frame scale composition when Earth + character meet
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


# ---------------------------------------------------------------------------
# 2. Cohesive Visual Director (Gemini API, strict JSON)
# ---------------------------------------------------------------------------
def _normalize_script(raw: dict[str, Any], topic: str) -> dict[str, Any]:
    """Enforce 7-8 scenes, locked style prefix, consistent character, shot_framing & motion_type."""
    raw_scenes = raw.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("Gemini cinema script returned an empty 'scenes' list.")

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
        if raw_framing not in ALLOWED_SHOT_FRAMINGS:
            low_n = narration.lower()
            if any(w in low_n for w in ("earth", "planet", "horizon", "city", "ocean", "sky", "world")):
                shot_framing = "wide_scale"
            elif any(w in low_n for w in ("eyes", "face", "breath", "whisper", "hand", "moment", "stop")):
                shot_framing = "close_reaction"
            else:
                shot_framing = "medium_character"
        else:
            shot_framing = raw_framing

        visual_prompt = _build_locked_prompt(
            str(item.get("visual_prompt") or f"{narration}"),
            character_profile=character_profile,
            shot_framing=shot_framing,
        )
        # Strictly lock scenes 1-2 to "ai_video" and scenes 3-8 to "ken_burns"
        motion_type = "ai_video" if len(scenes) < MAX_AI_VIDEO_SCENES else "ken_burns"
        scenes.append(
            {
                "scene_number": len(scenes) + 1,
                "narration": narration,
                "shot_framing": shot_framing,
                "visual_prompt": visual_prompt,
                "motion_type": motion_type,
            }
        )

    if not scenes:
        raise ValueError("No valid scenes remained after script normalization.")

    raw_title = str(raw.get("title") or topic).strip()
    title = _ensure_shorts_tag(raw_title, max_len=100)
    desc = _build_production_description(str(raw.get("description") or raw_title), title)

    tags = ["Shorts", "3DAnimation", "ShortFilm", "Documentary", "Mystery"]
    if isinstance(raw.get("tags"), list):
        for t in raw["tags"]:
            clean_t = str(t).strip().lstrip("#")
            if clean_t and clean_t.lower() not in {x.lower() for x in tags}:
                tags.append(clean_t)

    total_words = sum(len(s["narration"].split()) for s in scenes)
    return {
        "title": title,
        "description": desc[:5000],
        "tags": tags[:20],
        "topic": topic,
        "character_profile": character_profile,
        "style_prefix": LOCKED_STYLE_PREFIX,
        "total_words": total_words,
        "scenes": scenes,
    }


def generate_cinema_script(topic: str, gemini_api_key: str) -> dict[str, Any]:
    """Direct a cohesive 45-60s animated short film script via Gemini API (strict JSON)."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=gemini_api_key)
    models = list(
        dict.fromkeys([os.getenv("GEMINI_MODEL", PRIMARY_MODEL).strip() or PRIMARY_MODEL, *FALLBACK_MODELS])
    )

    system_instruction = (
        "You are a cinematic 3D animated short-film director (Holy Stories / 1260 Days style). "
        "Tell calm, solemn, awe-inspiring, character-driven stories with dramatic volumetric lighting "
        "and unified visual continuity across every single frame. Written for slow, deep narration "
        "(en-US-ChristopherNeural at -10% rate, -6Hz pitch). Never hypey or clickbaity. Never include text in images."
    )

    prompt = (
        f"Direct a cohesive 45-60 second vertical 9:16 cinematic 3D animated Short about:\n\"{topic}\"\n\n"
        "STRICT REQUIREMENTS:\n"
        f"- Word count: {MIN_WORDS}-{MAX_WORDS} words TOTAL across all scenes.\n"
        f"- Scene count: {MIN_SCENES}-{MAX_SCENES} scenes (1 short, rhythmic spoken sentence per scene).\n"
        "- Define ONE `character_profile` (age, clothing, signature color, silhouette, hair/gear) and keep "
        "  that exact character consistent across every scene where a human appears.\n"
        "- For scale moments (e.g., Earth + human experiencing physics), write ONE unified wide-to-medium "
        "  cinematic composition showing BOTH the curved Earth/horizon/environment AND the foreground character "
        "  experiencing the force together.\n"
        f"- EVERY `visual_prompt` MUST begin verbatim with:\n  \"{LOCKED_STYLE_PREFIX}\"\n"
        "- `shot_framing` MUST be one of: \"wide_scale\", \"medium_character\", \"close_reaction\".\n"
        "- `motion_type` MUST be \"ai_video\" for scenes 1 and 2 ONLY, and \"ken_burns\" for scenes 3-8.\n"
        "- Include `#Shorts` in both `title` and `description`.\n\n"
        "Return ONLY valid JSON matching this schema:\n"
        "{\n"
        '  "title": "Atmospheric Short Film Title #Shorts",\n'
        '  "description": "Two solemn sentences summarizing the story. #Shorts #3DAnimation",\n'
        '  "tags": ["shorts", "3danimation", "shortfilm", "mystery"],\n'
        '  "character_profile": "one consistent detailed protagonist description reused across scenes",\n'
        '  "scenes": [\n'
        "    {\n"
        '      "scene_number": 1,\n'
        '      "narration": "One short punchy spoken sentence.",\n'
        '      "shot_framing": "wide_scale",\n'
        f'      "visual_prompt": "{LOCKED_STYLE_PREFIX}, ...",\n'
        '      "motion_type": "ai_video"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    last_err: Exception | None = None
    best_script: dict[str, Any] | None = None
    best_dist = 10_000
    target_mid = (MIN_WORDS + MAX_WORDS) / 2.0

    for sweep in range(2):
        for model_name in models:
            try:
                log(f"Directing script with Gemini '{model_name}' (sweep {sweep + 1})...")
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
                raw_text = (resp.text or "").strip()
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
                parsed = json.loads(raw_text)
                script = _normalize_script(parsed, topic=topic)
                wc = int(script["total_words"])
                dist = 0 if MIN_WORDS <= wc <= MAX_WORDS else min(abs(wc - MIN_WORDS), abs(wc - MAX_WORDS))
                if best_script is None or dist < best_dist or (dist == best_dist and abs(wc - target_mid) < abs(best_script["total_words"] - target_mid)):
                    best_script = script
                    best_dist = dist
                log(
                    f"Script draft: '{script['title']}' | {len(script['scenes'])} scenes | "
                    f"{wc} words (target {MIN_WORDS}-{MAX_WORDS}) | character='{script['character_profile'][:56]}...'"
                )
                if MIN_WORDS <= wc <= MAX_WORDS:
                    return script
                log(f"  Word count {wc} outside {MIN_WORDS}-{MAX_WORDS}; retrying for tighter 45-60s pacing...")
            except Exception as exc:
                last_err = exc
                err_s = str(exc)
                log(f"  Model '{model_name}' failed: {err_s[:220]}")
                if "404" in err_s or "NOT_FOUND" in err_s:
                    continue
                time.sleep(2.0 + random.uniform(0.3, 1.2))
        if best_script is not None and best_dist <= 15:
            log(f"Using closest script draft ({best_script['total_words']} words); TTS hard cap (62s) will verify exact duration.")
            return best_script
        if sweep == 0:
            time.sleep(6.0)

    if best_script is not None:
        log(f"Warning: proceeding with closest script ({best_script['total_words']} words); TTS hard cap ({HARD_MAX_DURATION_SEC:.0f}s) enforced pre-mux.")
        return best_script
    raise RuntimeError(f"All Gemini models failed during cinema script generation: {last_err}")


# ---------------------------------------------------------------------------
# 3. Cinema Keyframes & First-2 Hero Video Animation (T4 GPU)
# ---------------------------------------------------------------------------
def _free_gpu_memory() -> None:
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass


def render_keyframes_on_t4(
    scenes: list[dict[str, Any]],
    out_dir: Path,
    seed_base: int,
) -> list[Path]:
    """Generate cohesive 9:16 cinema keyframes on T4 GPU & save crisply at 1080x1920 PNG."""
    import torch
    from PIL import Image
    from diffusers import AutoPipelineForText2Image

    model_id = os.getenv("IMAGE_MODEL_ID", DEFAULT_IMAGE_MODEL_ID).strip() or DEFAULT_IMAGE_MODEL_ID
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    is_turbo = "turbo" in model_id.lower() or "schnell" in model_id.lower()

    log(f"Loading keyframe generator '{model_id}' on {device} ({dtype})...")
    load_kwargs: dict[str, Any] = {"torch_dtype": dtype}
    if dtype == torch.float16 and "sdxl" in model_id.lower():
        load_kwargs["variant"] = "fp16"
        load_kwargs["use_safetensors"] = True

    pipe = AutoPipelineForText2Image.from_pretrained(model_id, **load_kwargs).to(device)
    if hasattr(pipe, "enable_attention_slicing"):
        pipe.enable_attention_slicing()
    if hasattr(pipe, "enable_vae_slicing"):
        pipe.enable_vae_slicing()

    steps = 4 if is_turbo else 24
    guidance = 0.0 if is_turbo else 7.0

    keyframe_paths: list[Path] = []
    try:
        for sc in scenes:
            num = int(sc["scene_number"])
            # Related seed family helps keep lighting temperature, lens feel, and palette unified
            gen = torch.Generator(device=device).manual_seed(seed_base + num)
            log(f"  [keyframe {num}/{len(scenes)}] ({sc['shot_framing']}) {KEYFRAME_GEN_W}x{KEYFRAME_GEN_H} -> {OUT_WIDTH}x{OUT_HEIGHT}...")
            img = pipe(
                prompt=str(sc["visual_prompt"]),
                negative_prompt=None if is_turbo else NEGATIVE_PROMPT,
                width=KEYFRAME_GEN_W,
                height=KEYFRAME_GEN_H,
                num_inference_steps=steps,
                guidance_scale=guidance,
                generator=gen,
            ).images[0]
            upscaled = img.convert("RGB").resize((OUT_WIDTH, OUT_HEIGHT), Image.Resampling.LANCZOS)
            out_png = out_dir / f"keyframe_{num:02d}.png"
            upscaled.save(out_png)
            keyframe_paths.append(out_png)
    finally:
        # Fully unload keyframe model before SVD video generation so T4 16GB VRAM stays clean
        del pipe
        _free_gpu_memory()

    return keyframe_paths


def animate_hero_scenes_on_t4(
    hero_items: list[tuple[dict[str, Any], Path]],
    out_dir: Path,
) -> dict[int, Path]:
    """Animate scenes 1-2 (`ai_video`) via Stable Video Diffusion at ~512p vertical on T4 GPU.

    Gracefully falls back to Ken Burns zoompan if SVD encounters any GPU/runtime issue.
    """
    if not hero_items:
        return {}

    import torch
    from PIL import Image
    from diffusers import StableVideoDiffusionPipeline
    from diffusers.utils import export_to_video

    if not torch.cuda.is_available():
        log("CUDA GPU not detected; falling back to Ken Burns zoompan for scenes 1-2.")
        return {}

    video_model_id = os.getenv("VIDEO_MODEL_ID", DEFAULT_VIDEO_MODEL_ID).strip() or DEFAULT_VIDEO_MODEL_ID
    animated: dict[int, Path] = {}
    pipe = None
    try:
        log(f"Loading I2V model '{video_model_id}' for {len(hero_items)} hero scene(s) ({HERO_VIDEO_W}x{HERO_VIDEO_H})...")
        pipe = StableVideoDiffusionPipeline.from_pretrained(
            video_model_id,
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
                img = Image.open(img_path).convert("RGB").resize(
                    (HERO_VIDEO_W, HERO_VIDEO_H),
                    Image.Resampling.LANCZOS,
                )
                gen = torch.Generator(device="cuda").manual_seed(2026 + num)
                log(f"  [ai_video {num}] Generating {HERO_VIDEO_FRAMES} frames on T4...")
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
                raw_mp4 = out_dir / f"hero_raw_{num:02d}.mp4"
                export_to_video(frames, str(raw_mp4), fps=HERO_VIDEO_FPS)
                animated[num] = raw_mp4
            except Exception as exc:
                log(f"  [ai_video {num}] Failed ({exc}); falling back to silky Ken Burns zoompan.")
    except Exception as exc:
        log(f"Could not load SVD video pipeline ({exc}); falling back to Ken Burns zoompan.")
    finally:
        if pipe is not None:
            del pipe
        _free_gpu_memory()

    return animated


# ---------------------------------------------------------------------------
# 4. Solemn Audio, Captions, Ken Burns & FFmpeg Cinema Mastering
# ---------------------------------------------------------------------------
async def _synthesize_edge_tts(
    text: str,
    out_mp3: Path,
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
    pitch: str = TTS_PITCH,
) -> list[tuple[float, float, str]]:
    """Synthesize solemn narration via edge-tts and return 3-4 word caption chunks."""
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    audio_chunks: list[bytes] = []
    word_events: list[tuple[float, float, str]] = []

    async for chunk in comm.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            audio_chunks.append(chunk["data"])
        elif ctype == "WordBoundary":
            start = float(chunk.get("offset", 0)) / 10_000_000.0
            dur = max(0.08, float(chunk.get("duration", 0)) / 10_000_000.0)
            w = str(chunk.get("text") or "").strip()
            if w:
                word_events.append((start, start + dur, w))

    if not audio_chunks:
        raise RuntimeError(f"edge-tts produced empty audio for: {text[:80]!r}")
    out_mp3.write_bytes(b"".join(audio_chunks))

    total_dur = max(0.6, _probe_duration(out_mp3))
    if not word_events:
        # Proportional fallback split (3-4 words per chunk)
        words = text.split()
        groups = [" ".join(words[i : i + 4]) for i in range(0, len(words), 4)] or [text]
        step = total_dur / len(groups)
        return [(i * step, (i + 1) * step, g) for i, g in enumerate(groups)]

    cues: list[tuple[float, float, str]] = []
    chunk_size = 4
    for i in range(0, len(word_events), chunk_size):
        grp = word_events[i : i + chunk_size]
        s = grp[0][0]
        e = max(s + 0.25, min(total_dur, grp[-1][1]))
        cues.append((s, e, " ".join(g[2] for g in grp)))
    return cues


def _format_ass_ts(sec: float) -> str:
    cs_total = max(0, int(round(sec * 100)))
    cs = cs_total % 100
    s = (cs_total // 100) % 60
    m = (cs_total // 6000) % 60
    h = cs_total // 360000
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _write_centered_captions_ass(cues: list[tuple[float, float, str]], out_ass: Path) -> None:
    """Crisp, bold centered subtitles (white text, thick dark outline, 3-4 words/chunk)."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {OUT_WIDTH}\n"
        f"PlayResY: {OUT_HEIGHT}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        # Alignment=5 centers text cleanly in middle-lower band via MarginV=340 with Alignment=2
        "Style: CinemaCap,DejaVu Sans,68,&H00FFFFFF,&H00FFFFFF,&H00000000,&HAA000000,"
        "-1,0,0,0,100,100,1,0,1,6,3,2,70,70,340,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    rows = [header]
    for start, end, txt in cues:
        clean = re.sub(r"\s+", " ", txt).strip().replace("{", "(").replace("}", ")")
        if not clean or end <= start:
            continue
        rows.append(
            f"Dialogue: 0,{_format_ass_ts(start)},{_format_ass_ts(end)},CinemaCap,,0,0,0,,{clean}\n"
        )
    out_ass.write_text("".join(rows), encoding="utf-8")


def _resolve_dark_ambient_music(duration_sec: float, work_dir: Path) -> Path:
    """Load `./assets/music/dark_ambient.mp3` (never empty — synthesizes subtle sine/pinknoise drone if missing)."""
    for cand in (
        Path("/app/assets/music/dark_ambient.mp3"),
        Path("assets/music/dark_ambient.mp3"),
    ):
        if cand.is_file() and cand.stat().st_size > 4096:
            log(f"Using dark ambient track: {cand}")
            return cand

    out_wav = work_dir / "dark_ambient_fallback.wav"
    dur = max(12.0, duration_sec + 4.0)
    fc = (
        f"sine=frequency=52:duration={dur:.2f},volume=0.34[s1];"
        f"sine=frequency=78:duration={dur:.2f},volume=0.20[s2];"
        f"sine=frequency=104:duration={dur:.2f},tremolo=f=0.12:d=0.65,volume=0.10[s3];"
        f"anoisesrc=color=pink:duration={dur:.2f}:amplitude=0.045,lowpass=f=240[n];"
        "[s1][s2][s3][n]amix=inputs=4:normalize=0,"
        "lowpass=f=380,aecho=0.8:0.86:200:0.35,"
        "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"
    )
    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-filter_complex", fc,
            "-map", "[out]",
            "-t", f"{dur:.2f}",
            str(out_wav),
        ],
        context="synth_dark_ambient_drone",
    )
    log(f"Synthesized dark ambient sine/pinknoise fallback drone -> {out_wav.name}")
    return out_wav


def _synthesize_low_bass_hit(out_wav: Path) -> Path:
    """Synthesize a crisp 1.4s cinematic low bass hit SFX for Scene 1 and the climax."""
    fc = (
        "sine=frequency=82:duration=1.4,"
        "asetrate=48000*0.72,aresample=48000,"
        "afade=t=in:st=0:d=0.03,afade=t=out:st=0.25:d=1.15,"
        "lowpass=f=180,volume=0.95[boom];"
        "anoisesrc=color=pink:duration=0.45:amplitude=0.18,"
        "lowpass=f=320,afade=t=in:st=0:d=0.02,afade=t=out:st=0.08:d=0.37[sub];"
        "[boom][sub]amix=inputs=2:normalize=0,"
        "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[out]"
    )
    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-filter_complex", fc,
            "-map", "[out]",
            "-t", "1.40",
            str(out_wav),
        ],
        context="synth_low_bass_hit",
    )
    return out_wav


def _build_ken_burns_filter(motion: str, duration_sec: float) -> str:
    """Silky-smooth FFmpeg zoompan (1.0x -> 1.09x push-in or pan) at 1080x1920@30fps yuv420p."""
    frames = max(OUT_FPS, int(round(duration_sec * OUT_FPS)))
    denom = max(1, frames - 1)
    sw, sh = 1440, 2560  # 1.33x bicubic canvas prevents sub-pixel jitter
    delta = KEN_BURNS_MAX_ZOOM - 1.0  # 0.09
    p = f"(on/{denom})"
    ease = f"({p}*{p}*(3-2*{p}))"

    if motion == "zoom_out":
        zp = f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.2f}-{delta:.2f}*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"
    elif motion == "pan_left":
        zp = f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.2f}':x='(iw-iw/zoom)*(1-{ease})':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"
    elif motion == "pan_right":
        zp = f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.2f}':x='(iw-iw/zoom)*{ease}':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"
    else:
        zp = f"zoompan=z='1.0+{delta:.2f}*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"

    return (
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=bicubic,"
        f"crop={sw}:{sh},{zp},fps={OUT_FPS},setsar=1,format=yuv420p"
    )


def _render_scene_clip(
    scene_num: int,
    keyframe_png: Path,
    hero_video_mp4: Path | None,
    voice_mp3: Path,
    seg_dur: float,
    out_mp4: Path,
) -> None:
    """Normalize either an AI hero clip (Lanczos upscale) or Ken Burns keyframe + voiceover."""
    motion = ("zoom_in", "pan_right", "zoom_out", "pan_left")[(scene_num - 1) % 4]
    a_chain = (
        "[1:a]aresample=48000:async=1:first_pts=0,"
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"apad=whole_dur={seg_dur:.3f},atrim=0:{seg_dur:.3f}[aout]"
    )

    if hero_video_mp4 is not None and hero_video_mp4.is_file():
        raw_dur = max(0.5, _probe_duration(hero_video_mp4))
        pts_factor = min(2.2, max(1.0, seg_dur / raw_dur))
        vf = (
            f"[0:v]setpts={pts_factor:.4f}*PTS,"
            f"scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT},fps={OUT_FPS},setsar=1,format=yuv420p,"
            f"tpad=stop_mode=clone:stop_duration={seg_dur:.3f},trim=0:{seg_dur:.3f}[vout]"
        )
        in_args = ["-i", str(hero_video_mp4)]
    else:
        vf = f"[0:v]{_build_ken_burns_filter(motion, seg_dur)},trim=0:{seg_dur:.3f}[vout]"
        in_args = ["-loop", "1", "-t", f"{seg_dur:.3f}", "-i", str(keyframe_png)]

    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *in_args,
            "-i", str(voice_mp3),
            "-filter_complex", f"{vf};{a_chain}",
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{seg_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context=f"render_cinema_scene_{scene_num:02d}",
    )


def _stitch_scenes_xfade(
    clip_paths: list[Path],
    clip_durs: list[float],
    out_mp4: Path,
) -> list[float]:
    """Concatenate normalized clips with `xfade=transition=fade:duration=0.35`."""
    if len(clip_paths) == 1:
        _run_ffmpeg(
            ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-i", str(clip_paths[0]), "-c", "copy", str(out_mp4)],
            context="stitch_single",
        )
        return [0.0]

    inputs: list[str] = []
    for p in clip_paths:
        inputs.extend(["-i", str(p)])

    parts: list[str] = []
    for i in range(len(clip_paths)):
        parts.append(f"[{i}:v]fps={OUT_FPS},format=yuv420p,setsar=1,settb=AVTB[v{i}]")
        parts.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{i}]")

    offsets = [0.0]
    acc = clip_durs[0]
    pv, pa = "v0", "a0"
    for i in range(1, len(clip_paths)):
        off = max(0.05, acc - XFADE_SEC)
        offsets.append(off)
        ov, oa = f"xv{i}", f"xa{i}"
        parts.append(f"[{pv}][v{i}]xfade=transition=fade:duration={XFADE_SEC:.2f}:offset={off:.3f}[{ov}]")
        parts.append(f"[{pa}][a{i}]acrossfade=d={XFADE_SEC:.2f}:c1=tri:c2=tri[{oa}]")
        acc = off + clip_durs[i]
        pv, pa = ov, oa

    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(parts),
            "-map", f"[{pv}]", "-map", f"[{pa}]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context="stitch_cinema_xfade",
    )
    return offsets


def _escape_ass_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _finalize_cinema_master(
    stitched_mp4: Path,
    ass_path: Path,
    bgm_path: Path,
    bass_hit_wav: Path,
    bass_hit_times: list[float],
    out_mp4: Path,
) -> None:
    """Apply cinema color grade, centered captions, sidechain-ducked BGM, low bass hits & loudnorm=-16."""
    total_dur = max(1.0, _probe_duration(stitched_mp4))
    fade_out_start = max(0.5, total_dur - 2.6)
    esc_ass = _escape_ass_path(ass_path)
    norm_a = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"

    v_chain = f"[0:v]{COLOR_GRADE_FILTER},ass='{esc_ass}'[vout]"
    a_parts = [
        f"[0:a]{norm_a},asetpts=PTS-STARTPTS,asplit=2[vo_main][vo_sc]",
        (
            f"[1:a]{norm_a},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={BGM_VOLUME:.3f},afade=t=in:st=0:d=1.8,afade=t=out:st={fade_out_start:.2f}:d=2.6[bgm]"
        ),
        "[bgm][vo_sc]sidechaincompress=threshold=0.04:ratio=3.0:attack=100:release=550:makeup=1[bgm_duck]",
    ]
    mix_labels = ["[vo_main]", "[bgm_duck]"]

    # Subtle low bass hit SFX at Scene 1 (0.0s) and climax scene
    valid_hits = sorted({round(max(0.0, t), 3) for t in bass_hit_times if 0.0 <= t < total_dur - 0.3})[:3]
    if valid_hits:
        raw_labels = [f"[hit_raw{i}]" for i in range(len(valid_hits))]
        if len(valid_hits) == 1:
            a_parts.append(f"[2:a]{norm_a},volume={BASS_HIT_VOLUME:.2f}{raw_labels[0]}")
        else:
            a_parts.append(f"[2:a]{norm_a},volume={BASS_HIT_VOLUME:.2f},asplit={len(valid_hits)}{''.join(raw_labels)}")
        for i, ts in enumerate(valid_hits):
            ms = int(round(ts * 1000))
            lbl = f"[hit_cue{i}]"
            a_parts.append(f"{raw_labels[i]}adelay={ms}|{ms},asetpts=PTS-STARTPTS{lbl}")
            mix_labels.append(lbl)

    a_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2:normalize=0,"
        f"{LOUDNORM_FILTER},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[aout]"
    )

    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(stitched_mp4),
        "-stream_loop", "-1", "-i", str(bgm_path),
        "-i", str(bass_hit_wav),
        "-filter_complex", f"{v_chain};{';'.join(a_parts)}",
        "-map", "[vout]", "-map", "[aout]",
        "-t", f"{total_dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
        "-movflags", "+faststart",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        str(out_mp4),
    ]
    _run_ffmpeg(cmd, context="finalize_cinema_master")


# ---------------------------------------------------------------------------
# 5. Quality Gate (3-Frame Contact Sheet) & Safe Private Upload
# ---------------------------------------------------------------------------
def _generate_contact_sheet(video_path: Path, out_dir: Path) -> dict[str, str]:
    """Emit `frame_start.jpg`, `frame_mid.jpg`, `frame_end.jpg` + tiled `contact_sheet.jpg`."""
    dur = max(1.0, _probe_duration(video_path))
    stamps = [
        ("frame_start.jpg", min(max(0.25, dur * 0.05), max(0.25, dur - 0.5))),
        ("frame_mid.jpg", dur * 0.5),
        ("frame_end.jpg", max(0.5, dur - min(0.6, dur * 0.06))),
    ]
    frame_paths: list[Path] = []
    out_map: dict[str, str] = {}
    for fname, ts in stamps:
        dest = out_dir / fname
        _run_ffmpeg(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{ts:.3f}",
                "-i", str(video_path),
                "-frames:v", "1",
                "-vf", "scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:(ow-iw)/2:(oh-ih)/2",
                "-q:v", "2",
                str(dest),
            ],
            context=f"extract_{fname}",
        )
        frame_paths.append(dest)
        out_map[fname] = str(dest)

    sheet = out_dir / "contact_sheet.jpg"
    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(frame_paths[0]),
            "-i", str(frame_paths[1]),
            "-i", str(frame_paths[2]),
            "-filter_complex", "[0:v][1:v][2:v]hstack=inputs=3[out]",
            "-map", "[out]",
            "-q:v", "3",
            str(sheet),
        ],
        context="build_contact_sheet",
    )
    out_map["contact_sheet.jpg"] = str(sheet)
    return out_map


def _upload_youtube_private(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    token_json_str: str,
) -> dict[str, Any]:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_json_str)
    if not isinstance(info, dict):
        raise RuntimeError("YOUTUBE_TOKEN_JSON must be a JSON object.")

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = Credentials.from_authorized_user_info(info, scopes=scopes)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())

    youtube = build("youtube", "v3", credentials=creds)
    privacy_status = _resolve_privacy_status()
    body = {
        "snippet": {
            "title": _ensure_shorts_tag(title, max_len=100),
            "description": _build_production_description(description, title),
            "tags": tags[:20],
            "categoryId": "27",
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
        notifySubscribers=False,
    )
    response = None
    while response is None:
        _, response = request.next_chunk()
    vid_id = response.get("id")
    return {
        "videoId": vid_id,
        "privacyStatus": response.get("status", {}).get("privacyStatus", privacy_status),
        "watchUrl": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else None,
    }


# ---------------------------------------------------------------------------
# Scheduled Daily Modal Function (T4 GPU, 06:00 Africa/Lagos)
# ---------------------------------------------------------------------------
@app.function(
    image=image,
    gpu="T4",
    timeout=1200,
    schedule=modal.Cron("0 6 * * *", timezone="Africa/Lagos"),
    secrets=[modal.Secret.from_name("youtube-shorts-secrets")],
)
def run_daily_cinema_short(
    topic: str = "",
    dry_run: bool = False,
    skip_upload: bool = False,
) -> dict[str, Any]:
    """Generate, render, QA, and privately upload ONE cinematic 3D animated Short."""
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    youtube_token_json = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    if not gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is missing from Modal secret 'youtube-shorts-secrets'.")

    chosen_topic = _pick_daily_topic(topic)
    log(f"Starting daily cinema Short run: '{chosen_topic}'")

    # Step 1: Direct cohesive script with locked style prefix & character profile
    script = generate_cinema_script(chosen_topic, gemini_api_key=gemini_api_key)
    scenes = script["scenes"]

    if dry_run:
        return {
            "status": "dry_run",
            "title": script["title"],
            "character_profile": script["character_profile"],
            "style_prefix": LOCKED_STYLE_PREFIX,
            "scene_count": len(scenes),
            "total_words": script["total_words"],
            "ai_video_scenes": sum(1 for s in scenes if s["motion_type"] == "ai_video"),
            "ken_burns_scenes": sum(1 for s in scenes if s["motion_type"] == "ken_burns"),
            "scenes": scenes,
        }

    run_dir = Path("/tmp/shorts_cinema_run") / datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "script.json").write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")

    # Step 2: Voiceover narration (ChristopherNeural, -10%, -6Hz) + strict 45-60s (<=62s) pre-mux gate
    log(f"Synthesizing solemn narration ({TTS_VOICE}, rate={TTS_RATE}, pitch={TTS_PITCH})...")
    vo_paths: list[Path] = []
    vo_cues: list[list[tuple[float, float, str]]] = []
    vo_durs: list[float] = []
    for sc in scenes:
        vo_mp3 = run_dir / f"vo_{sc['scene_number']:02d}.mp3"
        cues = asyncio.run(_synthesize_edge_tts(sc["narration"], vo_mp3))
        raw_dur = _probe_duration(vo_mp3)
        vo_paths.append(vo_mp3)
        vo_cues.append(cues)
        vo_durs.append(raw_dur)

    scenes, vo_paths, vo_cues, seg_durs, projected_dur = _enforce_duration_pacing(
        scenes=scenes,
        vo_paths=vo_paths,
        vo_cues=vo_cues,
        vo_durs=vo_durs,
        xfade_sec=XFADE_SEC,
        breath_sec=BREATH_PAUSE_SEC,
    )
    script["scenes"] = scenes
    script["projected_duration_sec"] = projected_dur
    script["total_words"] = sum(len(s["narration"].split()) for s in scenes)
    (run_dir / "script.json").write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"Pacing gate passed: {len(scenes)} scenes | {script['total_words']} words | projected={projected_dur:.2f}s (cap={HARD_MAX_DURATION_SEC:.0f}s)")

    # Step 3: Cohesive 9:16 keyframes on T4 GPU
    seed_base = int(datetime.now(timezone.utc).strftime("%Y%m%d")) * 10
    keyframes = render_keyframes_on_t4(scenes, out_dir=run_dir, seed_base=seed_base)

    # Step 4: Animate ONLY scenes 1-2 (`ai_video`) on T4 GPU
    hero_items = [
        (sc, kf) for sc, kf in zip(scenes, keyframes) if sc["motion_type"] == "ai_video"
    ][:MAX_AI_VIDEO_SCENES]
    hero_clips = animate_hero_scenes_on_t4(hero_items, out_dir=run_dir)

    # Step 5: Render normalized 1080x1920@30fps clips (Lanczos upscale OR silky Ken Burns zoompan)
    clip_paths: list[Path] = []
    for sc, kf, vo_mp3, seg_dur in zip(scenes, keyframes, vo_paths, seg_durs):
        num = int(sc["scene_number"])
        out_clip = run_dir / f"scene_{num:02d}.mp4"
        _render_scene_clip(num, kf, hero_clips.get(num), vo_mp3, seg_dur, out_clip)
        clip_paths.append(out_clip)

    # Step 6: Stitch with 0.35s fade xfade + aligned centered captions
    stitched_mp4 = run_dir / "stitched.mp4"
    offsets = _stitch_scenes_xfade(clip_paths, seg_durs, stitched_mp4)

    master_cues: list[tuple[float, float, str]] = []
    for idx, cues in enumerate(vo_cues):
        base_t = offsets[idx] if idx < len(offsets) else 0.0
        for s, e, txt in cues:
            master_cues.append((base_t + s, base_t + e, txt))
    ass_path = run_dir / "captions.ass"
    _write_centered_captions_ass(master_cues, ass_path)

    # Step 7: Dark ambient BGM (never empty) + bass hit SFX at Scene 1 & climax + color grade + loudnorm=-16
    total_dur = _probe_duration(stitched_mp4)
    bgm_path = _resolve_dark_ambient_music(total_dur, work_dir=run_dir)
    bass_hit_wav = _synthesize_low_bass_hit(run_dir / "bass_hit.wav")
    climax_idx = min(len(offsets) - 1, max(1, len(offsets) - 2))
    bass_hit_times = [0.0, offsets[climax_idx]] if len(offsets) > 1 else [0.0]

    final_mp4 = run_dir / "cinema_short.mp4"
    log("Mastering final 1080x1920 cinema Short (grade + captions + ducked BGM + bass hits + loudnorm=-16 LUFS)...")
    _finalize_cinema_master(stitched_mp4, ass_path, bgm_path, bass_hit_wav, bass_hit_times, final_mp4)

    # Step 8: Quality Gate — emit frame_start.jpg, frame_mid.jpg, frame_end.jpg + contact_sheet.jpg
    qa_frames = _generate_contact_sheet(final_mp4, out_dir=run_dir)
    final_dur = round(_probe_duration(final_mp4), 2)
    if final_dur > HARD_MAX_DURATION_SEC:
        raise RuntimeError(
            f"Final rendered Short duration ({final_dur:.2f}s) exceeded {HARD_MAX_DURATION_SEC:.0f}s hard cap; aborting upload."
        )
    final_mb = round(final_mp4.stat().st_size / (1024 * 1024), 2)
    log(
        f"Cinema Short ready: {final_mp4.name} ({OUT_WIDTH}x{OUT_HEIGHT}, {final_dur}s, {final_mb} MB) | "
        f"ai_video={len(hero_clips)} ken_burns={len(scenes) - len(hero_clips)} | qa={list(qa_frames.keys())}"
    )

    # Step 9: Safe private-by-default YouTube upload
    upload_info: dict[str, Any] | None = None
    if skip_upload:
        log("Skipping YouTube upload (--skip-upload set).")
    else:
        if not youtube_token_json:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing from Modal secret 'youtube-shorts-secrets'. "
                "Add it or test with --skip-upload."
            )
        privacy = _resolve_privacy_status()
        log(f"Uploading '{script['title']}' to YouTube (privacyStatus='{privacy}')...")
        upload_info = _upload_youtube_private(
            video_path=final_mp4,
            title=script["title"],
            description=script["description"],
            tags=script["tags"],
            token_json_str=youtube_token_json,
        )
        log(f"Upload complete: {upload_info}")

    return {
        "status": "uploaded" if upload_info else "rendered",
        "title": script["title"],
        "duration_sec": final_dur,
        "size_mb": final_mb,
        "resolution": f"{OUT_WIDTH}x{OUT_HEIGHT}",
        "ai_video_count": len(hero_clips),
        "ken_burns_count": len(scenes) - len(hero_clips),
        "qa_frames": qa_frames,
        "upload": upload_info,
    }


# ---------------------------------------------------------------------------
# Local Manual Test Entrypoint (`modal run shorts_best_modal.py`)
# ---------------------------------------------------------------------------
@app.local_entrypoint()
def main(
    topic: str = "",
    dry_run: bool = False,
    skip_upload: bool = False,
) -> None:
    """Test manually on Modal before deploying the daily 06:00 Africa/Lagos schedule.

    Examples:
        modal run shorts_best_modal.py --dry-run
        modal run shorts_best_modal.py --skip-upload --topic "What happens if Earth stopped spinning"
        modal deploy shorts_best_modal.py
    """
    result = run_daily_cinema_short.remote(
        topic=topic,
        dry_run=dry_run,
        skip_upload=skip_upload,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
