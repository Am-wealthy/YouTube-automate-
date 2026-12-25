#!/usr/bin/env python3
"""
Standalone daily 3D-animated YouTube Shorts pipeline for Modal (T4 GPU).

Generates and privately uploads ONE cinematic vertical 9:16 YouTube Short (45-60s)
every morning at 06:00 Africa/Lagos using:
  - Gemini API (`google-genai`) for strict JSON script & visual prompt generation
  - Local open-source SDXL-Turbo on T4 GPU for consistent 9:16 keyframes (zero stock sites)
  - Local Stable Video Diffusion (img2vid-xt) on T4 GPU for ONLY the first 2 hero scenes
    (480-544p vertical -> Lanczos upscale to 1080x1920) to keep runtime fast & under $30/mo
  - FFmpeg Ken Burns zoompan (1.0x -> 1.08x) at 1080x1920@30fps for remaining scenes
  - Edge-TTS (`en-US-ChristopherNeural`, rate -10%, pitch -6Hz) with synced centered captions
  - Synthesized dark ambient bed + sidechaincompress auto-ducking + xfade (0.35s) +
    loudnorm=I=-16:TP=-1.5:LRA=11
  - YouTube Data API v3 upload with privacyStatus="private" and #Shorts in title/description

Quickstart:
    1. Create the Modal secret once:
       modal secret create youtube-shorts-secrets \\
         GEMINI_API_KEY="your_gemini_key" \\
         YOUTUBE_TOKEN_JSON='{"token":"...","refresh_token":"...","client_id":"...","client_secret":"..."}'

    2. Run a manual smoke test (no upload):
       modal run shorts_modal.py --skip-upload

    3. Dry-run script & config check (fast, no GPU image gen):
       modal run shorts_modal.py --dry-run

    4. Deploy the daily 06:00 Africa/Lagos schedule:
       modal deploy shorts_modal.py

No API keys, tokens, or credentials are hardcoded anywhere in this file.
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
# 1. Modal App & Container Image
# ---------------------------------------------------------------------------
app = modal.App("shorts-3d-automator")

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
        "pillow",
        "imageio",
        "imageio-ffmpeg",
        "google-api-python-client>=2.140.0",
        "google-auth>=2.34.0",
        "google-auth-oauthlib>=1.2.1",
    )
)

# ---------------------------------------------------------------------------
# Locked Creative Style & Production Constants
# ---------------------------------------------------------------------------
LOCKED_STYLE_PREFIX = (
    "cinematic 3D animated storytelling style, dramatic softbox lighting, "
    "high contrast, ultra-detailed textures, vertical 9:16 composition, "
    "no text, no watermarks"
)
NEGATIVE_PROMPT = (
    "text, watermark, logo, subtitles, caption, speech bubble, blurry, low quality, "
    "distorted face, extra limbs, flat 2d cartoon, stock photo frame, borders"
)

PRIMARY_MODEL = "gemini-helium"
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)

# Keyframe image model (fast ungated SDXL-Turbo: ~2-3s per 9:16 frame on T4 GPU)
DEFAULT_IMAGE_MODEL_ID = "stabilityai/sdxl-turbo"
# Hero video animation model (ungated SVD-XT for first 2 hero/hook scenes only)
DEFAULT_VIDEO_MODEL_ID = "stabilityai/stable-video-diffusion-img2vid-xt"

# Output video specs (YouTube Shorts 9:16)
OUT_WIDTH = 1080
OUT_HEIGHT = 1920
OUT_FPS = 30
XFADE_SEC = 0.35

# Modest T4-safe vertical resolutions (divisible by 64 for SDXL/SVD latent grids)
KEYFRAME_WIDTH = 576
KEYFRAME_HEIGHT = 1024
HERO_VIDEO_WIDTH = 512   # ~512p vertical, cleanly upscaled to 1080x1920 via Lanczos
HERO_VIDEO_HEIGHT = 896
HERO_VIDEO_FRAMES = 25   # ~3.5s at 7fps before smooth retiming/loop-free stretch to narration
HERO_VIDEO_FPS = 7
MAX_AI_VIDEO_SCENES = 2  # Strictly cap at first 2 hero/hook scenes

# Voiceover & audio mastering
TTS_VOICE = "en-US-ChristopherNeural"
TTS_RATE = "-10%"
TTS_PITCH = "-6Hz"
BGM_VOLUME = 0.14
LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"

# Script pacing constraints
MIN_SCENES = 6
MAX_SCENES = 8
MIN_TOTAL_WORDS = 110
MAX_TOTAL_WORDS = 140

# Rotating story topics when no explicit --topic is supplied
DAILY_TOPICS: tuple[str, ...] = (
    "The day a single silent gas cloud swept out of Lake Nyos in Cameroon",
    "Why Antarctica's Blood Falls pours crimson brine from beneath ancient ice",
    "How one tiny spark created the 50-year burning crater of Darvaza",
    "What it feels like to float alone at Point Nemo, farthest from any shore",
    "The island of Surtsey that rose from the ocean and was sealed off forever",
    "Why engineers halted the Kola Superdeep Borehole seven miles underground",
    "The mystery of the frozen stone-like birds at Tanzania's Lake Natron",
    "The boiling river hidden deep inside the Peruvian Amazon rainforest",
    "What ancient sailors discovered inside the underwater Yonaguni structure",
    "The quiet final winter of the lost Franklin Expedition in the Arctic ice",
)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _run_ffmpeg(cmd: list[str], context: str = "ffmpeg") -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-1200:]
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


def _ensure_shorts_hashtag(text: str, max_len: int) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if "#shorts" in cleaned.lower():
        return cleaned[:max_len]
    suffix = " #Shorts"
    return f"{cleaned[: max_len - len(suffix)].rstrip()}{suffix}"


def _enforce_style_prefix(visual_prompt: str) -> str:
    """Guarantee every visual prompt begins with the exact locked 3D style prefix."""
    p = re.sub(r"\s+", " ", str(visual_prompt or "").strip())
    if p.lower().startswith(LOCKED_STYLE_PREFIX.lower()):
        return p
    # Strip partial style echoes before prepending cleanly
    if p:
        return f"{LOCKED_STYLE_PREFIX}, {p}"
    return LOCKED_STYLE_PREFIX


# ---------------------------------------------------------------------------
# 2. Script & Visual Prompt Generation (Gemini API, strict JSON)
# ---------------------------------------------------------------------------
def _normalize_script(raw: dict[str, Any], topic: str) -> dict[str, Any]:
    """Validate and enforce scene count (6-8), style prefix, and motion_type rules."""
    raw_scenes = raw.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("Gemini script JSON is missing a non-empty 'scenes' array.")

    scenes: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_scenes[:MAX_SCENES], start=1):
        if not isinstance(item, dict):
            continue
        narration = re.sub(r"\s+", " ", str(item.get("narration") or "").strip())
        if not narration:
            continue
        visual_prompt = _enforce_style_prefix(str(item.get("visual_prompt") or topic))
        # Strictly lock first 2 hero/hook scenes to "ai_video" and remaining scenes to "zoompan"
        motion_type = "ai_video" if len(scenes) < MAX_AI_VIDEO_SCENES else "zoompan"
        scenes.append(
            {
                "scene_number": len(scenes) + 1,
                "narration": narration,
                "visual_prompt": visual_prompt,
                "motion_type": motion_type,
            }
        )

    if not scenes:
        raise ValueError("Gemini script produced zero usable scenes after normalization.")

    raw_title = str(raw.get("title") or topic).strip()
    title = _ensure_shorts_hashtag(raw_title, max_len=100)
    raw_desc = str(raw.get("description") or raw_title).strip()
    if "#shorts" not in raw_desc.lower():
        raw_desc = f"{raw_desc}\n\n#Shorts #3DAnimation #Mystery #Documentary"

    tags = ["Shorts", "3DAnimation", "Documentary", "Mystery", "Storytelling"]
    if isinstance(raw.get("tags"), list):
        for t in raw["tags"]:
            s = str(t).strip().lstrip("#")
            if s and s.lower() not in {x.lower() for x in tags}:
                tags.append(s)

    total_words = sum(len(s["narration"].split()) for s in scenes)
    return {
        "title": title,
        "description": raw_desc[:5000],
        "tags": tags[:20],
        "topic": topic,
        "total_words": total_words,
        "style_prefix": LOCKED_STYLE_PREFIX,
        "scenes": scenes,
    }


def generate_short_script(topic: str, gemini_api_key: str) -> dict[str, Any]:
    """Generate a punchy 45-60s cinematic 3D storytelling Short script via Gemini API."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=gemini_api_key)
    models = [
        os.getenv("GEMINI_MODEL", PRIMARY_MODEL).strip() or PRIMARY_MODEL,
        *FALLBACK_MODELS,
    ]
    # Deduplicate preserving order
    model_chain = list(dict.fromkeys(models))

    system_instruction = (
        "You are a master documentary Shorts director known for solemn, hypnotic, "
        "cinematic 3D animated storytelling (like 1260 Days). Write calm, suspenseful, "
        "curious narration tailored for a deep slow voiceover (-10% rate, -6Hz pitch). "
        "Never sound hypey or clickbaity. Never include text, labels, or watermarks inside visuals."
    )

    prompt = (
        f"Create a 45-60 second vertical YouTube Short script about:\n\"{topic}\"\n\n"
        "STRICT REQUIREMENTS:\n"
        f"- Total narration length: {MIN_TOTAL_WORDS}-{MAX_TOTAL_WORDS} words across all scenes.\n"
        f"- Scene count: {MIN_SCENES}-{MAX_SCENES} scenes (1 short punchy spoken sentence per scene).\n"
        "- Open Scene 1 with an unforgettable hook image and sentence.\n"
        "- Keep facts grounded and concise; maintain continuous moody visual world-building.\n"
        f"- EVERY `visual_prompt` MUST begin verbatim with:\n  \"{LOCKED_STYLE_PREFIX}\"\n"
        "  followed by specific concrete 3D scene composition, character/object action, camera angle, "
        "  atmosphere, and lighting.\n"
        "- Set `motion_type` to \"ai_video\" for scenes 1 and 2 ONLY, and \"zoompan\" for scenes 3+.\n"
        "- Include `#Shorts` in both `title` and `description`.\n\n"
        "Return ONLY valid JSON matching this exact schema:\n"
        "{\n"
        '  "title": "Compelling mystery title #Shorts",\n'
        '  "description": "Two concise documentary sentences. #Shorts #3DAnimation",\n'
        '  "tags": ["mystery", "history", "science", "3d"],\n'
        '  "scenes": [\n'
        "    {\n"
        '      "scene_number": 1,\n'
        '      "narration": "One short punchy spoken sentence.",\n'
        f'      "visual_prompt": "{LOCKED_STYLE_PREFIX}, ...",\n'
        '      "motion_type": "ai_video"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    last_err: Exception | None = None
    for sweep in range(2):
        for model_name in model_chain:
            try:
                log(f"Requesting Short script from Gemini model '{model_name}' (sweep {sweep + 1})...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        max_output_tokens=8192,
                        temperature=0.7,
                    ),
                )
                raw_text = (resp.text or "").strip()
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
                parsed = json.loads(raw_text)
                script = _normalize_script(parsed, topic=topic)
                log(
                    f"Script ready: '{script['title']}' | {len(script['scenes'])} scenes | "
                    f"{script['total_words']} words"
                )
                return script
            except Exception as exc:
                last_err = exc
                err_s = str(exc)
                log(f"  Model '{model_name}' failed: {err_s[:220]}")
                if "404" in err_s or "NOT_FOUND" in err_s:
                    continue
                time.sleep(2.0 + random.uniform(0.3, 1.2))
        if sweep == 0:
            time.sleep(6.0)

    raise RuntimeError(f"All Gemini models failed during Short script generation: {last_err}")


# ---------------------------------------------------------------------------
# 3. Scene Keyframes & First-2 Hero Video Animation (T4 GPU)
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


def generate_keyframes_on_gpu(
    scenes: list[dict[str, Any]],
    out_dir: Path,
    seed_base: int = 42,
) -> list[Path]:
    """Generate all 9:16 keyframe PNGs on T4 GPU using one consistent SDXL-Turbo pipeline."""
    import torch
    from diffusers import AutoPipelineForText2Image

    image_model_id = os.getenv("IMAGE_MODEL_ID", DEFAULT_IMAGE_MODEL_ID).strip() or DEFAULT_IMAGE_MODEL_ID
    device = "cuda" if torch.cuda.is_available() else "cpu"
    dtype = torch.float16 if device == "cuda" else torch.float32
    is_turbo = "turbo" in image_model_id.lower()

    log(f"Loading keyframe model '{image_model_id}' on {device} ({dtype})...")
    pipe = AutoPipelineForText2Image.from_pretrained(
        image_model_id,
        torch_dtype=dtype,
        variant="fp16" if dtype == torch.float16 else None,
        use_safetensors=True,
    )
    pipe = pipe.to(device)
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
            prompt = str(sc["visual_prompt"])
            # Deterministic family of seeds per video helps keep 3D lighting & palette cohesive
            gen = torch.Generator(device=device).manual_seed(seed_base + num)
            log(f"  [keyframe {num}/{len(scenes)}] Generating {KEYFRAME_WIDTH}x{KEYFRAME_HEIGHT}...")
            result = pipe(
                prompt=prompt,
                negative_prompt=None if is_turbo else NEGATIVE_PROMPT,
                width=KEYFRAME_WIDTH,
                height=KEYFRAME_HEIGHT,
                num_inference_steps=steps,
                guidance_scale=guidance,
                generator=gen,
            )
            out_png = out_dir / f"keyframe_{num:02d}.png"
            result.images[0].save(out_png)
            keyframe_paths.append(out_png)
    finally:
        # Unload image model completely so SVD has clean headroom in 16GB T4 VRAM
        del pipe
        _free_gpu_memory()

    return keyframe_paths


def animate_hero_scenes_on_gpu(
    hero_items: list[tuple[dict[str, Any], Path]],
    out_dir: Path,
) -> dict[int, Path]:
    """Animate ONLY the first 2 `"ai_video"` scenes via Stable Video Diffusion (img2vid-xt).

    Renders at modest vertical resolution (512x896) on T4 GPU, then FFmpeg cleanly upscales to
    1080x1920@30fps. Falls back gracefully to Ken Burns zoompan if SVD hits any runtime error.
    """
    if not hero_items:
        return {}

    import torch
    from PIL import Image
    from diffusers import StableVideoDiffusionPipeline
    from diffusers.utils import export_to_video

    video_model_id = os.getenv("VIDEO_MODEL_ID", DEFAULT_VIDEO_MODEL_ID).strip() or DEFAULT_VIDEO_MODEL_ID
    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device != "cuda":
        log("No CUDA GPU detected; falling back to FFmpeg zoompan for hero scenes.")
        return {}

    animated: dict[int, Path] = {}
    pipe = None
    try:
        log(
            f"Loading hero video model '{video_model_id}' for {len(hero_items)} hero scene(s) "
            f"at {HERO_VIDEO_WIDTH}x{HERO_VIDEO_HEIGHT}..."
        )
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
                    (HERO_VIDEO_WIDTH, HERO_VIDEO_HEIGHT),
                    Image.Resampling.LANCZOS,
                )
                gen = torch.Generator(device="cuda").manual_seed(1000 + num)
                log(f"  [ai_video {num}] Animating {HERO_VIDEO_FRAMES} frames on T4...")
                frames = pipe(
                    img,
                    width=HERO_VIDEO_WIDTH,
                    height=HERO_VIDEO_HEIGHT,
                    num_frames=HERO_VIDEO_FRAMES,
                    decode_chunk_size=4,
                    motion_bucket_id=85,
                    noise_aug_strength=0.04,
                    num_inference_steps=18,
                    generator=gen,
                ).frames[0]
                raw_mp4 = out_dir / f"hero_raw_{num:02d}.mp4"
                export_to_video(frames, str(raw_mp4), fps=HERO_VIDEO_FPS)
                animated[num] = raw_mp4
            except Exception as exc:
                log(f"  [ai_video {num}] Failed ({exc}); will use smooth FFmpeg zoompan fallback.")
    except Exception as exc:
        log(f"Could not initialize SVD video model ({exc}); falling back to FFmpeg zoompan.")
    finally:
        if pipe is not None:
            del pipe
        _free_gpu_memory()

    return animated


# ---------------------------------------------------------------------------
# 4. Audio (Edge-TTS, Synthesized Dark Ambient BGM, Captions) & FFmpeg Assembly
# ---------------------------------------------------------------------------
async def _synthesize_edge_tts(
    text: str,
    out_mp3: Path,
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
    pitch: str = TTS_PITCH,
) -> list[tuple[float, float, str]]:
    """Synthesize spoken narration via edge-tts and return sentence/phrase caption cues."""
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    word_events: list[tuple[float, float, str]] = []
    audio_chunks: list[bytes] = []

    async for chunk in communicate.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            audio_chunks.append(chunk["data"])
        elif ctype == "WordBoundary":
            offset_sec = float(chunk.get("offset", 0)) / 10_000_000.0
            dur_sec = max(0.08, float(chunk.get("duration", 0)) / 10_000_000.0)
            word = str(chunk.get("text") or "").strip()
            if word:
                word_events.append((offset_sec, offset_sec + dur_sec, word))

    if not audio_chunks:
        raise RuntimeError(f"edge-tts returned empty audio for text: {text[:80]!r}")
    out_mp3.write_bytes(b"".join(audio_chunks))

    dur = max(0.5, _probe_duration(out_mp3))
    if not word_events:
        return [(0.0, dur, text)]

    # Group words into crisp 4-word caption chunks for punchy centered Shorts readability
    cues: list[tuple[float, float, str]] = []
    chunk_size = 4
    for i in range(0, len(word_events), chunk_size):
        grp = word_events[i : i + chunk_size]
        start = grp[0][0]
        end = max(start + 0.25, grp[-1][1])
        cues.append((start, min(dur, end), " ".join(g[2] for g in grp)))
    return cues


def _format_ass_ts(sec: float) -> str:
    cs_total = max(0, int(round(sec * 100)))
    cs = cs_total % 100
    s = (cs_total // 100) % 60
    m = (cs_total // 6000) % 60
    h = cs_total // 360000
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _write_centered_ass_captions(cues: list[tuple[float, float, str]], out_ass: Path) -> None:
    """Write crisp centered ASS captions styled cleanly for 1080x1920 YouTube Shorts."""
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
        # Alignment=2 (bottom-center), MarginV=340 clears Shorts title/buttons cleanly
        "Style: ShortCenter,DejaVu Sans,64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H88000000,"
        "-1,0,0,0,100,100,1,0,1,5,2,2,80,80,340,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for start, end, text in cues:
        clean = re.sub(r"\s+", " ", text).strip().replace("{", "(").replace("}", ")")
        if not clean or end <= start:
            continue
        lines.append(
            f"Dialogue: 0,{_format_ass_ts(start)},{_format_ass_ts(end)},"
            f"ShortCenter,,0,0,0,,{clean}\n"
        )
    out_ass.write_text("".join(lines), encoding="utf-8")


def _synthesize_dark_ambient_bgm(duration_sec: float, out_wav: Path) -> Path:
    """Generate a subtle, royalty-free solemn dark ambient drone directly with FFmpeg."""
    dur = max(10.0, duration_sec + 4.0)
    fc = (
        f"sine=frequency=55:duration={dur:.2f},volume=0.35[s1];"
        f"sine=frequency=82.41:duration={dur:.2f},volume=0.22[s2];"
        f"sine=frequency=110:duration={dur:.2f},tremolo=f=0.14:d=0.65,volume=0.12[s3];"
        f"anoisesrc=color=brown:duration={dur:.2f}:amplitude=0.06,lowpass=f=220[n];"
        "[s1][s2][s3][n]amix=inputs=4:normalize=0,"
        "lowpass=f=420,aecho=0.8:0.85:180:0.35,"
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
        context="synth_dark_ambient_bgm",
    )
    return out_wav


def _build_zoompan_filter(motion: str, duration_sec: float) -> str:
    """Smooth portrait Ken Burns filter (1.0x -> 1.08x) with anti-jitter 1.33x canvas."""
    frames = max(OUT_FPS, int(round(duration_sec * OUT_FPS)))
    denom = max(1, frames - 1)
    sw = 1440  # exact 1.33x of 1080
    sh = 2560  # exact 1.33x of 1920
    p = f"(on/{denom})"
    ease = f"({p}*{p}*(3-2*{p}))"

    if motion == "zoom_out":
        zp = f"zoompan=z='1.08-0.08*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"
    elif motion == "pan_left":
        zp = f"zoompan=z='1.08':x='(iw-iw/zoom)*(1-{ease})':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"
    elif motion == "pan_right":
        zp = f"zoompan=z='1.08':x='(iw-iw/zoom)*{ease}':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"
    else:
        zp = f"zoompan=z='1.0+0.08*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={OUT_WIDTH}x{OUT_HEIGHT}:fps={OUT_FPS}"

    return (
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=bicubic,"
        f"crop={sw}:{sh},{zp},fps={OUT_FPS},setsar=1,format=yuv420p"
    )


def _render_scene_clip(
    scene_num: int,
    image_path: Path,
    hero_video_path: Path | None,
    voice_mp3: Path,
    seg_dur: float,
    out_mp4: Path,
) -> None:
    """Normalize either an animated hero video or zoompan keyframe + voiceover to 1080x1920@30fps."""
    motion = ("zoom_in", "pan_right", "zoom_out", "pan_left")[(scene_num - 1) % 4]
    a_chain = (
        f"[1:a]aresample=48000:async=1:first_pts=0,"
        f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"apad=whole_dur={seg_dur:.3f},atrim=0:{seg_dur:.3f}[aout]"
    )

    if hero_video_path is not None and hero_video_path.is_file():
        # Stretch modest 3.5s SVD clip smoothly across narration duration & upscale cleanly to 1080x1920
        raw_dur = max(0.5, _probe_duration(hero_video_path))
        pts_factor = min(2.2, max(1.0, seg_dur / raw_dur))
        vf = (
            f"[0:v]setpts={pts_factor:.4f}*PTS,"
            f"scale={OUT_WIDTH}:{OUT_HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={OUT_WIDTH}:{OUT_HEIGHT},fps={OUT_FPS},setsar=1,format=yuv420p,"
            f"tpad=stop_mode=clone:stop_duration={seg_dur:.3f},trim=0:{seg_dur:.3f}[vout]"
        )
        in_args = ["-i", str(hero_video_path)]
    else:
        vf = f"[0:v]{_build_zoompan_filter(motion, seg_dur)},trim=0:{seg_dur:.3f}[vout]"
        in_args = ["-loop", "1", "-t", f"{seg_dur:.3f}", "-i", str(image_path)]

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
        context=f"render_scene_{scene_num:02d}",
    )


def _stitch_with_xfade(
    clip_paths: list[Path],
    clip_durations: list[float],
    out_mp4: Path,
) -> list[float]:
    """Concatenate normalized 1080x1920@30fps clips with smooth 0.35s xfade transitions."""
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

    offsets: list[float] = [0.0]
    acc_dur = clip_durations[0]
    prev_v = "v0"
    prev_a = "a0"
    for i in range(1, len(clip_paths)):
        offset = max(0.05, acc_dur - XFADE_SEC)
        offsets.append(offset)
        out_v = f"xv{i}"
        out_a = f"xa{i}"
        parts.append(f"[{prev_v}][v{i}]xfade=transition=fade:duration={XFADE_SEC:.2f}:offset={offset:.3f}[{out_v}]")
        parts.append(f"[{prev_a}][a{i}]acrossfade=d={XFADE_SEC:.2f}:c1=tri:c2=tri[{out_a}]")
        acc_dur = offset + clip_durations[i]
        prev_v = out_v
        prev_a = out_a

    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(parts),
            "-map", f"[{prev_v}]", "-map", f"[{prev_a}]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context="stitch_xfade",
    )
    return offsets


def _escape_ass_path(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _finalize_master(
    stitched_mp4: Path,
    ass_path: Path,
    bgm_wav: Path,
    out_mp4: Path,
) -> None:
    """Apply subtle grade, burn centered ASS captions, auto-duck BGM, and loudnorm=-16 LUFS."""
    total_dur = max(1.0, _probe_duration(stitched_mp4))
    fade_out_start = max(0.5, total_dur - 2.5)
    escaped_ass = _escape_ass_path(ass_path)

    fc = (
        f"[0:v]eq=contrast=1.06:saturation=1.08,vignette=PI/5,ass='{escaped_ass}'[vout];"
        "[0:a]aresample=48000:async=1:first_pts=0,"
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,asplit=2[vo_main][vo_sc];"
        f"[1:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
        f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
        f"volume={BGM_VOLUME:.3f},afade=t=in:st=0:d=1.8,afade=t=out:st={fade_out_start:.2f}:d=2.5[bgm];"
        "[bgm][vo_sc]sidechaincompress=threshold=0.04:ratio=3.0:attack=100:release=550:makeup=1[bgm_duck];"
        "[vo_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
        f"{LOUDNORM_FILTER},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[aout]"
    )

    _run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(stitched_mp4),
            "-stream_loop", "-1", "-i", str(bgm_wav),
            "-filter_complex", fc,
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{total_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(OUT_FPS),
            "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context="finalize_master",
    )


# ---------------------------------------------------------------------------
# 5. Safe Private YouTube Upload
# ---------------------------------------------------------------------------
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
        raise RuntimeError("YOUTUBE_TOKEN_JSON must be a valid JSON object.")

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = Credentials.from_authorized_user_info(info, scopes=scopes)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": _ensure_shorts_hashtag(title, max_len=100),
            "description": description[:5000],
            "tags": tags[:20],
            "categoryId": "27",  # Education
        },
        "status": {
            "privacyStatus": "private",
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
        "privacyStatus": response.get("status", {}).get("privacyStatus", "private"),
        "watchUrl": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else None,
    }


# ---------------------------------------------------------------------------
# Scheduled Daily Modal Function (T4 GPU, 06:00 Africa/Lagos)
# ---------------------------------------------------------------------------
@app.function(
    image=image,
    gpu="T4",
    timeout=900,
    schedule=modal.Cron("0 6 * * *", timezone="Africa/Lagos"),
    secrets=[modal.Secret.from_name("youtube-shorts-secrets")],
)
def generate_and_upload_3d_short(
    topic: str = "",
    dry_run: bool = False,
    skip_upload: bool = False,
) -> dict[str, Any]:
    """Daily automated 3D-animated vertical YouTube Short pipeline."""
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    youtube_token_json = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()

    if not gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is missing from Modal secret 'youtube-shorts-secrets'.")

    chosen_topic = _pick_daily_topic(topic)
    log(f"Starting daily 3D Short run for topic: '{chosen_topic}'")

    # Step 1: Script & locked visual prompts via Gemini API
    script = generate_short_script(chosen_topic, gemini_api_key=gemini_api_key)
    scenes = script["scenes"]

    if dry_run:
        return {
            "status": "dry_run",
            "title": script["title"],
            "scene_count": len(scenes),
            "total_words": script["total_words"],
            "ai_video_scenes": sum(1 for s in scenes if s["motion_type"] == "ai_video"),
            "zoompan_scenes": sum(1 for s in scenes if s["motion_type"] == "zoompan"),
            "style_prefix": LOCKED_STYLE_PREFIX,
            "scenes": scenes,
        }

    run_dir = Path("/tmp/shorts_3d_run") / datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "script.json").write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")

    # Step 2: Voiceover narration (edge-tts ChristopherNeural, -10%, -6Hz)
    log(f"Synthesizing narration with {TTS_VOICE} (rate={TTS_RATE}, pitch={TTS_PITCH})...")
    vo_paths: list[Path] = []
    vo_cues: list[list[tuple[float, float, str]]] = []
    seg_durs: list[float] = []
    for sc in scenes:
        vo_mp3 = run_dir / f"vo_{sc['scene_number']:02d}.mp3"
        cues = asyncio.run(_synthesize_edge_tts(sc["narration"], vo_mp3))
        raw_dur = _probe_duration(vo_mp3)
        # Pad by xfade overlap + tiny breath so narration never cuts during transitions
        seg_dur = max(2.2, raw_dur + XFADE_SEC + 0.15)
        vo_paths.append(vo_mp3)
        vo_cues.append(cues)
        seg_durs.append(seg_dur)

    # Step 3: Consistent 9:16 keyframe generation on T4 GPU (SDXL-Turbo)
    seed_base = int(datetime.now(timezone.utc).strftime("%Y%m%d"))
    keyframe_paths = generate_keyframes_on_gpu(scenes, out_dir=run_dir, seed_base=seed_base)

    # Step 4: Animate ONLY first 2 "ai_video" hero scenes on T4 GPU (SVD-XT)
    hero_items = [
        (sc, kf)
        for sc, kf in zip(scenes, keyframe_paths)
        if sc["motion_type"] == "ai_video"
    ][:MAX_AI_VIDEO_SCENES]
    hero_clips = animate_hero_scenes_on_gpu(hero_items, out_dir=run_dir)

    # Step 5: Render each scene clip (SVD upscale OR smooth FFmpeg zoompan @ 1080x1920@30fps)
    log("Rendering normalized 1080x1920@30fps scene clips...")
    clip_paths: list[Path] = []
    for sc, kf, vo_mp3, seg_dur in zip(scenes, keyframe_paths, vo_paths, seg_durs):
        num = int(sc["scene_number"])
        clip_mp4 = run_dir / f"scene_{num:02d}.mp4"
        _render_scene_clip(
            scene_num=num,
            image_path=kf,
            hero_video_path=hero_clips.get(num),
            voice_mp3=vo_mp3,
            seg_dur=seg_dur,
            out_mp4=clip_mp4,
        )
        clip_paths.append(clip_mp4)

    # Step 6: Stitch with 0.35s xfade transitions + aligned centered captions
    stitched_mp4 = run_dir / "stitched.mp4"
    offsets = _stitch_with_xfade(clip_paths, seg_durs, stitched_mp4)

    master_cues: list[tuple[float, float, str]] = []
    for idx, cues in enumerate(vo_cues):
        base_t = offsets[idx] if idx < len(offsets) else 0.0
        for s, e, txt in cues:
            master_cues.append((base_t + s, base_t + e, txt))
    ass_path = run_dir / "captions.ass"
    _write_centered_ass_captions(master_cues, ass_path)

    # Step 7: Synthesize dark ambient bed + sidechaincompress auto-ducking + loudnorm=-16 LUFS
    total_dur = _probe_duration(stitched_mp4)
    bgm_wav = _synthesize_dark_ambient_bgm(total_dur, run_dir / "dark_ambient.wav")
    final_mp4 = run_dir / "short_3d.mp4"
    log("Mastering final 1080x1920 Short (captions + sidechaincompress BGM + loudnorm=-16 LUFS)...")
    _finalize_master(stitched_mp4, ass_path, bgm_wav, final_mp4)

    final_dur = round(_probe_duration(final_mp4), 2)
    final_mb = round(final_mp4.stat().st_size / (1024 * 1024), 2)
    log(
        f"Final Short ready: {final_mp4.name} ({OUT_WIDTH}x{OUT_HEIGHT}, {final_dur}s, {final_mb} MB) | "
        f"ai_video={len(hero_clips)} zoompan={len(scenes) - len(hero_clips)}"
    )

    # Step 8: Upload finished .mp4 privately to YouTube
    upload_info: dict[str, Any] | None = None
    if skip_upload:
        log("Skipping YouTube upload (--skip-upload set).")
    else:
        if not youtube_token_json:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing from Modal secret 'youtube-shorts-secrets'. "
                "Add it or test with --skip-upload."
            )
        log(f"Uploading '{script['title']}' to YouTube (privacyStatus='private')...")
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
        "zoompan_count": len(scenes) - len(hero_clips),
        "upload": upload_info,
    }


# ---------------------------------------------------------------------------
# Local Manual Test Entrypoint (`modal run shorts_modal.py`)
# ---------------------------------------------------------------------------
@app.local_entrypoint()
def main(
    topic: str = "",
    dry_run: bool = False,
    skip_upload: bool = False,
) -> None:
    """Test manually on Modal before deploying the daily 06:00 Africa/Lagos schedule.

    Examples:
        modal run shorts_modal.py --dry-run
        modal run shorts_modal.py --skip-upload --topic "Why Blood Falls pours crimson ice"
        modal deploy shorts_modal.py
    """
    result = generate_and_upload_3d_short.remote(
        topic=topic,
        dry_run=dry_run,
        skip_upload=skip_upload,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
