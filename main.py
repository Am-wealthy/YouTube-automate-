#!/usr/bin/env python3
"""Daily automated YouTube business/tech documentary generator and uploader."""

from __future__ import annotations

import asyncio
import inspect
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
from urllib.parse import quote

import edge_tts
import requests
from google import genai
from google.auth.transport.requests import Request
from google.genai import errors, types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from PIL import Image, ImageDraw, ImageFont, ImageStat

MODEL_NAME = "gemini-3.5-flash-lite"
FALLBACK_MODEL_NAME = "gemini-helium"
GEMINI_MAX_RETRIES = 4
GEMINI_MIN_WAIT_SEC = 10
GEMINI_MAX_WAIT_SEC = 45
DEFAULT_TTS_VOICE = "en-US-AndrewMultilingualNeural"
TTS_RATE = "-7%"
TTS_PITCH = "-3Hz"
TTS_MAX_RETRIES = 4
TTS_RETRY_DELAY = 2.0
TTS_MIN_WAIT_SEC = 3.0
TTS_MAX_WAIT_SEC = 9.0
TTS_SCENE_DELAY_SEC = 1.5
TTS_BACKUP_VOICES: tuple[str, ...] = (
    "en-US-AndrewMultilingualNeural",
    "en-GB-RyanNeural",
    "en-US-ChristopherNeural",
    "en-US-BrianNeural",
)
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
ALLOWED_PRIVACY = {"private", "unlisted", "public"}

ROOT_DIR = Path.cwd().resolve()
STORY_FILE = ROOT_DIR / "story.json"
HISTORY_FILE = ROOT_DIR / "history.json"
STATE_FILE = ROOT_DIR / "dashboard_state.json"
TOKEN_FILE = ROOT_DIR / "token.json"
ASSETS_DIR = ROOT_DIR / "assets"
MUSIC_DIR = ROOT_DIR / "music"
SFX_DIR = ROOT_DIR / "sfx"
BGM_FILE = ASSETS_DIR / "bg_music.mp3"
WORK_DIR = ROOT_DIR / "work"
CAPTIONS_FILE = ROOT_DIR / "captions.srt"
THUMBNAIL_FILE = ROOT_DIR / "thumbnail.jpg"
FINAL_VIDEO = ROOT_DIR / "final_video.mp4"

VIDEO_WIDTH = 1280
VIDEO_HEIGHT = 720
VIDEO_FPS = 30
XFADE_DURATION = 0.5
XFADE_BATCH_SIZE = 8
EXPECTED_CHAPTERS = 5
MIN_TOTAL_SCENES = 50
MAX_TOTAL_SCENES = 58
BGM_VOLUME = 0.15
SFX_VOLUME = 0.12
AUDIO_FADE_OUT_SEC = 3.0
STILL_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

DIVINE_REVERB_FILTER = "aecho=0.8:0.88:60:0.4"
FILM_LOOK_FILTER = "eq=contrast=1.08:saturation=1.12,vignette=PI/4"
ALLOWED_SPEAKERS = {"narrator", "god", "character"}
ALLOWED_SFX = {
    "thunder",
    "water",
    "battle",
    "war_drums",
    "wind",
    "heartbeat",
    "sword_clash",
    "whoosh",
    "none",
}
NICHE_STYLE_PRESETS: dict[str, str] = {
    "folktales": (
        "Shot on 35mm lens, ARRI Alexa, shallow depth of field, cinematic framing, "
        "golden hour sunlight, dappled forest shadows, warm firelight, volumetric fog, "
        "weathered skin texture, sweat, dust particles in the air, worn traditional woven fabrics, "
        "natural film grain, candid expression, filmed on location with real actors, no text, no watermarks"
    ),
    "african_history": (
        "Shot on 35mm lens, ARRI Alexa, shallow depth of field, cinematic framing, "
        "golden hour sunlight, authentic pre-colonial West and Central African royal regalia and architecture, "
        "weathered skin texture, dust particles in the air, worn woven bronze and indigo fabrics, "
        "natural film grain, candid expression, filmed on location with real actors, no text, no watermarks"
    ),
    "bible_stories": (
        "Shot on 50mm lens, ARRI Alexa, shallow depth of field, dramatic natural chiaroscuro lighting, "
        "ancient Near Eastern stone architecture, volumetric dust motes in sunbeams, warm firelight, "
        "weathered skin texture, coarse linen robes, natural film grain, filmed on location with real actors, "
        "no text, no watermarks"
    ),
    "dark_psychology": (
        "Shot on 35mm lens, ARRI Alexa, shallow depth of field, moody overcast sky, "
        "rain-slicked streets and shadowy practical-lit interiors, cool slate and warm tungsten light, "
        "natural skin pores, candid tense expression, natural film grain, filmed on location, "
        "no text, no watermarks"
    ),
    "how_things_work": (
        "Clean 3D isometric engineering cutaway diagram on a dark slate studio background, "
        "glowing cyan and orange mechanical highlights, precision metallic textures, "
        "exploded view components, studio lighting, no text, no labels"
    ),
}
FORBIDDEN_PROMPT_WORDS_PATTERN = re.compile(
    r"\b(?:photo[\s-]?realistic|hyper[\s-]?realistic|8k|masterpiece|digital\s+art|cgi|renders?|illustrations?|illustrated|paintings?|cartoons?|anime)\b",
    flags=re.IGNORECASE,
)
SPEAKER_PROFILES: dict[str, dict[str, Any]] = {
    "narrator": {
        "voice": "en-US-AndrewMultilingualNeural",
        "rate": "-7%",
        "pitch": "-3Hz",
        "reverb": False,
    },
    "god": {
        "voice": "en-GB-RyanNeural",
        "rate": "-10%",
        "pitch": "-8Hz",
        "reverb": True,
    },
    "character": {
        "voice": "en-US-BrianNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "reverb": False,
    },
}

BASE_IMAGE_SEED = 42
POLLINATIONS_IMAGE_BASE = "https://image.pollinations.ai/prompt/"
POLLINATIONS_MAX_RETRIES = 3
POLLINATIONS_MAX_PROMPT_CHARS = 1800
DEFAULT_STYLE_SUFFIX = (
    ", shot on 35mm lens, ARRI Alexa, shallow depth of field, natural film grain, "
    "cinematic framing, filmed on location with real actors, no text"
)
CAMERA_MOTION_CYCLE = ("zoom_in", "zoom_out", "pan_left", "pan_right")

DEFAULT_HF_I2V_MODEL = "Wan-AI/Wan2.2-I2V-A14B"
HF_I2V_TIMEOUT_SEC = 120.0
HF_I2V_MOTION_PROMPTS: dict[str, str] = {
    "zoom_in": "Slow dolly zoom in, wind gently blowing through trees and clothing, flickering ambient light, subtle head turn, 24fps",
    "zoom_out": "Slow dolly pull-back, subtle drifting dust particles and gentle breeze in fabric, calm natural motion, 24fps",
    "pan_left": "Slow stabilized pan left, dappled shadows shifting softly, wind moving through foliage and worn cloth, 24fps",
    "pan_right": "Slow stabilized pan right, warm firelight gently flickering, subtle breathing and natural atmospheric motion, 24fps",
}
_hf_token_cursor = 0
_hf_circuit_open = False

ROTATING_NARRATOR_VOICES: tuple[str, ...] = (
    "en-US-AndrewMultilingualNeural",
    "en-GB-RyanNeural",
    "en-US-BrianNeural",
)
COLD_OPEN_HOOK_STYLES: tuple[str, ...] = (
    "Drop directly into a tense turning point, warning, or mystery already unfolding on screen.",
    "Open with a sharp paradox or forbidden secret that hooks the viewer inside the first 5 seconds.",
    "Lead with one haunting atmospheric moment and unanswered question before stepping into the story.",
    "Start on an intimate close-up detail—trembling hands, smoke, footprints, or flickering firelight—before widening out.",
)

AFRICAN_STORY_THEMES: tuple[str, ...] = (
    "A powerful African village folktale of greed versus kindness with a shocking twist.",
    "A brave young African girl overcoming impossible odds to save her family or village.",
    "An ancient African kingdom on the brink of war, betrayal, and hard-won destiny.",
    "A deeply emotional village mystery where one broken rule changes everything by sunrise.",
)

DEFAULT_DASHBOARD_STATE: dict[str, Any] = {
    "videos_per_day": 1,
    "niche": "African Folktales & Epic Stories",
    "niche_preset": "folktales",
    "visual_style": NICHE_STYLE_PRESETS["folktales"],
    "voice": "rotate",
    "privacy_status": "private",
    "notify_subscribers": False,
    "paired_cutaway_mode": False,
    "enable_image_to_video": True,
    "topic_queue": [],
}

# Daily cron slot(s) (UTC) mapped to slot numbers 1..5
SCHEDULE_CRON_TO_SLOT: dict[str, int] = {
    "0 15 * * *": 1,
    "0 6 * * *": 1,
    "0 10 * * *": 2,
    "0 14 * * *": 3,
    "0 18 * * *": 4,
    "0 21 * * *": 5,
}

def resolve_video_narrator_voice(configured_voice: str, past_titles_count: int = 0) -> str:
    """Resolve narrator voice, rotating across natural Edge-TTS voices when set to 'rotate'."""
    clean = (configured_voice or "").strip()
    if not clean or clean.lower() == "rotate":
        return ROTATING_NARRATOR_VOICES[past_titles_count % len(ROTATING_NARRATOR_VOICES)]
    return clean


def build_master_prompt(
    niche: str,
    topic: str,
    visual_style: str,
    past_titles: list[str],
    paired_cutaway_mode: bool = True,
) -> str:
    past_titles_block = (
        "\n".join(f"- {title}" for title in past_titles) if past_titles else "None yet."
    )
    hook_style = COLD_OPEN_HOOK_STYLES[len(past_titles) % len(COLD_OPEN_HOOK_STYLES)]
    theme_hint = AFRICAN_STORY_THEMES[len(past_titles) % len(AFRICAN_STORY_THEMES)]
    cutaway_rule = (
        "- OPTIONAL PAIRED CUTAWAYS: Only if this is a mechanical/engineering explainer, include `exploded_prompt` "
        "from the exact same locked angle plus optional normalized `callout_points` (1-3 `[x, y]` floats between 0.15 and 0.85)."
        if paired_cutaway_mode
        else "- Every scene must look like a real big-budget African historical film shot on location with real actors."
    )
    return f"""ROLE:
You are an elite African Storyteller, Master Folktale Screenwriter, and Live-Action Cinema Director. Your job is to create deeply inspiring, captivating, and easy-to-follow 8 to 10-minute African stories—ranging from village folktales and young heroines to ancient kingdoms, epic wars, and life lessons—formatted for an automated live-action video pipeline.

PRODUCTION BRIEF:
- NICHE: {niche}
- TOPIC: {topic}
- THEME INSPIRATION: {theme_hint}
- LOCKED VISUAL STYLE: {visual_style}

PART 1: STORYTELLING STYLE (SIMPLE, CAPTIVATING & INSPIRING)
- Crystal-Clear & Relatable: Write in simple, vivid, everyday English that even a 3-year-old child can easily understand and picture, yet filled with deep wisdom, emotion, and suspense that keeps adults glued to the screen.
- Length: Write between 1,250 and 1,450 total narration words (8 to 10 minutes of calm narration, unlocking YouTube mid-roll ads).
- High-Retention Structure:
  * The Instant Hook (First 30 seconds): {hook_style} Never start with "Once upon a time", "Welcome back", or channel intros.
  * Clear Cause & Effect: Make every action and consequence unmistakable so the viewer feels the hero's pain, courage, and triumph.
  * Curiosity Loops: Every 2 minutes, plant a thrilling question or warning (e.g., "She thought the river was empty... until the water began to rise.").
  * Emotional Climax & Inspiring Moral: End with a breathtaking victory or lesson that leaves the viewer inspired.
- Voiceover Rhythm: Short, punchy sentences, natural emotional pauses (...), and clear transitions written for text-to-speech.

PART 2: AUTHENTIC AFRICAN VISUAL & CHARACTER CONSISTENCY
- Character Sheet: Define every main character in `character_sheet` with a Fixed Visual Tag (exact age, rich dark skin tones, natural African hairstyles like braids/locs/afro, traditional woven fabrics like Ankara, Kente, Aso-Oke, mud-cloth, or royal beads, and facial expressions).
- Strict Alignment: Paste each character's exact Fixed Visual Tag word-for-word into every `image_prompt` where they appear. Match the background (ancient mud-brick villages, lush tropical forests, savannas, royal palaces, or battlefields) to `narration_text` word-for-word.

PART 3: LIVE-ACTION REALISM RULES (LOOKS LIKE A REAL MOVIE)
{cutaway_rule}
- Always Include: Cinema camera specs ("shot on 35mm lens, ARRI Alexa, shallow depth of field"), natural African lighting ("warm golden hour sunlight, flickering village firelight, dusty sunbeams through trees, moody storm clouds"), and raw textures ("natural skin pores, sweat, dust on skin, woven fabric threads, red laterite earth, 35mm film grain").
- Strictly Forbidden Words: NEVER use "photorealistic", "hyperrealistic", "hyper-realistic", "8k", "masterpiece", "digital art", "CGI", "render", "illustration", "painting", "cartoon", or "anime".
- Zero Text in Images: Never ask for words, letters, labels, signs, or captions inside any image prompt.

PART 4: SMART TOKEN BUDGETING (55 TOTAL SCENES)
Break the story into 55 scenes (1 scene every 10-12 seconds) that align 100% with what the narrator is saying at that exact moment:
- 30 Scenes tagged `"media_type": "VIDEO"`: Choose the 30 most powerful, emotional, or action-filled moments (hook scenes, a young girl running or crying, warriors marching, fire crackling, elders speaking). Provide both `image_prompt` and a subtle, realistic 24fps `video_motion_prompt`.
- 25 Scenes tagged `"media_type": "IMAGE"`: Choose calmer storytelling moments for still photos (animated later with slow camera zooms/pans). Set `"video_motion_prompt": null`.
- Optionally tag `speaker` as "narrator", "god", or "character", and `sfx` as "thunder", "water", "battle", "war_drums", "wind", "heartbeat", "sword_clash", "whoosh", or "none".
- Do NOT repeat or overlap with any of these previously published titles:
{past_titles_block}

PART 5: IRRESISTIBLE YOUTUBE THUMBNAIL PROMPT
Generate one dedicated `thumbnail_prompt` designed to maximize clicks (CTR) on mobile screens:
- Visual Composition: Close-up or medium close-up of the main character's face (taking up ~50% of the frame, placed on the right or left half) showing raw, unmistakable emotion (tears, shock, fierce determination, or awe) paired with one dramatic background element (a burning village, a towering warrior, glowing ancestral spirit, or ancient kingdom gates).
- Color & Contrast: High-contrast complementary colors—warm glowing firelight, golden sunbeams, or rich amber skin tones against a deep dark night, stormy blue sky, or shadowed forest background.
- Simplicity (3-Second Rule): Maximum 2 focal points so a viewer scrolling on a phone immediately understands the conflict in under 1 second. Leave clean dark negative space on the left side for bold 2-4 word YouTube text.
- Live-Action Realism: Use the same 35mm cinema camera, ARRI Alexa, shallow depth of field, natural skin pores, sweat, and woven African attire rules. Never include text inside `thumbnail_prompt`, and never use forbidden AI buzzwords.
- Thumbnail Title Hook: Also provide `thumbnail_text_overlay` (strictly 2 to 4 bold, emotional words that complement—not repeat—the YouTube title, such as "SHE REFUSED TO KNEEL", "THE KING'S MISTAKE", or "NO ONE BELIEVED HER").

PART 6: STRICT JSON OUTPUT FORMAT
Return ONLY valid JSON matching this exact structure:
{{
  "youtube_title": "Emotional, curiosity-driven African story title under 60 characters",
  "youtube_description": "2-sentence captivating summary + African folktale hashtags",
  "youtube_tags": ["african folktales", "african stories", "storytelling", "ancient kingdom", "life lesson"],
  "thumbnail_text_overlay": "SHE REFUSED TO KNEEL",
  "thumbnail_prompt": "Close-up of main character's emotional face on the right side (50% of frame) with raw tears/determination, warm glowing firelight against deep stormy dark night, one dramatic background element, clean dark space on the left side, shot on 35mm lens, ARRI Alexa, shallow depth of field, natural skin pores and sweat, worn traditional African woven attire, natural film grain, no text",
  "character_sheet": {{
    "Main_Character": "Exact fixed age, appearance, skin texture, hair, and traditional African attire"
  }},
  "scenes": [
    {{
      "scene_number": 1,
      "chapter_title": "The Warning at Dusk",
      "media_type": "VIDEO",
      "speaker": "narrator",
      "sfx": "war_drums",
      "narration_text": "Exact voiceover lines for this 10-second moment...",
      "image_prompt": "Live-action 35mm cinema still matching the narration, using fixed character description, natural African setting, lighting, and raw textures, {visual_style}, no text",
      "video_motion_prompt": "Slow cinematic camera push-in, subtle realistic actor movement, wind blowing fabric and dust, 24fps film motion."
    }},
    {{
      "scene_number": 2,
      "chapter_title": "The Warning at Dusk",
      "media_type": "IMAGE",
      "speaker": "narrator",
      "sfx": "none",
      "narration_text": "Next voiceover lines...",
      "image_prompt": "Live-action 35mm cinema still matching the narration, {visual_style}, no text",
      "video_motion_prompt": null
    }}
  ]
}}"""


def ensure_confined(target: Path, base: Path) -> Path:
    resolved_target = target.resolve()
    resolved_base = base.resolve()
    if resolved_target != resolved_base and resolved_base not in resolved_target.parents:
        raise ValueError(f"Path escapes allowed directory: {resolved_target}")
    return resolved_target


def load_dashboard_state(state_path: Path) -> dict[str, Any]:
    state: dict[str, Any] = {
        "videos_per_day": DEFAULT_DASHBOARD_STATE["videos_per_day"],
        "niche": DEFAULT_DASHBOARD_STATE["niche"],
        "visual_style": DEFAULT_DASHBOARD_STATE["visual_style"],
        "voice": DEFAULT_DASHBOARD_STATE["voice"],
        "privacy_status": DEFAULT_DASHBOARD_STATE["privacy_status"],
        "notify_subscribers": DEFAULT_DASHBOARD_STATE["notify_subscribers"],
        "paired_cutaway_mode": DEFAULT_DASHBOARD_STATE["paired_cutaway_mode"],
        "enable_image_to_video": DEFAULT_DASHBOARD_STATE["enable_image_to_video"],
        "topic_queue": [],
    }
    if not state_path.exists():
        return state

    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return state
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: could not parse dashboard_state.json ({exc}); using defaults.")
        return state

    try:
        vpd = int(raw.get("videos_per_day", DEFAULT_DASHBOARD_STATE["videos_per_day"]))
        state["videos_per_day"] = max(1, min(5, vpd))
    except (TypeError, ValueError):
        state["videos_per_day"] = DEFAULT_DASHBOARD_STATE["videos_per_day"]

    niche = str(raw.get("niche") or "").strip()
    if niche:
        state["niche"] = niche

    niche_preset = str(raw.get("niche_preset") or "").strip().lower()
    if niche_preset in NICHE_STYLE_PRESETS:
        state["niche_preset"] = niche_preset
        if not str(raw.get("visual_style") or "").strip():
            state["visual_style"] = NICHE_STYLE_PRESETS[niche_preset]

    visual_style = str(raw.get("visual_style") or "").strip()
    if visual_style:
        state["visual_style"] = visual_style

    voice = str(raw.get("voice") or "").strip()
    if voice:
        state["voice"] = voice

    privacy = str(raw.get("privacy_status") or "private").strip().lower()
    if privacy in ALLOWED_PRIVACY:
        state["privacy_status"] = privacy

    if "notify_subscribers" in raw:
        state["notify_subscribers"] = bool(raw.get("notify_subscribers"))
    elif "notifySubscribers" in raw:
        state["notify_subscribers"] = bool(raw.get("notifySubscribers"))

    if "paired_cutaway_mode" in raw:
        state["paired_cutaway_mode"] = bool(raw.get("paired_cutaway_mode"))

    if "enable_image_to_video" in raw:
        state["enable_image_to_video"] = bool(raw.get("enable_image_to_video"))

    queue_raw = raw.get("topic_queue")
    if isinstance(queue_raw, list):
        state["topic_queue"] = [str(item).strip() for item in queue_raw if str(item).strip()]

    return state


def save_dashboard_state(state_path: Path, state: dict[str, Any]) -> None:
    payload: dict[str, Any] = {}
    if state_path.exists():
        try:
            existing = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                payload.update(existing)
        except (OSError, json.JSONDecodeError):
            pass
    payload.update(state)
    state_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def resolve_current_slot(schedule_cron: str = "", utc_hour: int | None = None) -> int:
    """Resolve daily UTC schedule slot (1 to 5) from cron expression or UTC hour."""
    clean_cron = schedule_cron.strip()
    if clean_cron in SCHEDULE_CRON_TO_SLOT:
        return SCHEDULE_CRON_TO_SLOT[clean_cron]

    hour = datetime.now(timezone.utc).hour if utc_hour is None else utc_hour
    if hour < 8:
        return 1
    if hour < 12:
        return 2
    if hour < 16:
        return 3
    if hour < 20:
        return 4
    return 5


def is_slot_active_for_schedule(
    videos_per_day: int,
    event_name: str | None = None,
    schedule_cron: str | None = None,
    utc_hour: int | None = None,
) -> tuple[bool, int]:
    """Return (should_run, current_slot). Always runs on manual workflow_dispatch."""
    evt = (os.getenv("GITHUB_EVENT_NAME", "") if event_name is None else event_name).strip().lower()
    cron = (os.getenv("GITHUB_SCHEDULE_CRON", "") if schedule_cron is None else schedule_cron).strip()
    current_slot = resolve_current_slot(schedule_cron=cron, utc_hour=utc_hour)

    if evt == "schedule":
        return current_slot <= videos_per_day, current_slot
    return True, current_slot


def read_history(history_path: Path) -> list[str]:
    if not history_path.exists():
        return []
    try:
        raw = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: could not parse {history_path.name} ({exc}); starting with empty list.")
        return []

    items = raw if isinstance(raw, list) else (raw.get("titles") if isinstance(raw, dict) else [])
    if not isinstance(items, list):
        return []
    return [" ".join(str(item).split()) for item in items if str(item).strip()]


def append_history(history_path: Path, title: str) -> None:
    existing = read_history(history_path)
    clean_title = " ".join(title.split())
    existing_lower = {t.lower() for t in existing}
    if clean_title and clean_title.lower() not in existing_lower:
        existing.append(clean_title)
        history_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def normalize_keyword(raw: str) -> str:
    words = re.findall(r"[a-zA-Z0-9]+", raw.lower())
    if len(words) >= 2:
        return f"{words[0]} {words[1]}"
    if len(words) == 1:
        return words[0]
    return "city skyline"


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    hours = total // 3600
    minutes = (total % 3600) // 60
    secs = total % 60
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours = total_ms // 3_600_000
    minutes = (total_ms % 3_600_000) // 60_000
    secs = (total_ms % 60_000) // 1000
    ms = total_ms % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def parse_srt_time(stamp: str) -> float:
    hh, mm, rest = stamp.strip().split(":")
    ss, ms = rest.split(",")
    return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(ms) / 1000.0


def shift_srt_cues(srt_text: str, offset_sec: float) -> list[tuple[float, float, str]]:
    cues: list[tuple[float, float, str]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", srt_text.strip())
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        time_idx = 1 if "-->" in lines[1] else (0 if "-->" in lines[0] else -1)
        if time_idx == -1:
            continue
        parts = lines[time_idx].split("-->")
        if len(parts) != 2:
            continue
        try:
            start = parse_srt_time(parts[0]) + offset_sec
            end = parse_srt_time(parts[1]) + offset_sec
        except ValueError:
            continue
        text = " ".join(lines[time_idx + 1 :]).strip()
        if text and end > start:
            cues.append((start, end, text))
    return cues


def write_srt_file(cues: list[tuple[float, float, str]], out_path: Path) -> None:
    blocks: list[str] = []
    for index, (start, end, text) in enumerate(cues, start=1):
        blocks.append(f"{index}\n{format_srt_time(start)} --> {format_srt_time(end)}\n{text}")
    out_path.write_text("\n\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")


def extract_character_bible(raw_characters: Any) -> dict[str, str]:
    """Normalize Gemini's character bible into a name -> fixed physical description dictionary."""
    bible: dict[str, str] = {}
    if isinstance(raw_characters, dict):
        for name, desc in raw_characters.items():
            clean_name = str(name or "").strip()
            clean_desc = " ".join(str(desc or "").split())
            if clean_name and clean_desc:
                bible[clean_name] = clean_desc
    elif isinstance(raw_characters, list):
        for entry in raw_characters:
            if not isinstance(entry, dict):
                continue
            clean_name = str(entry.get("name") or "").strip()
            clean_desc = " ".join(str(entry.get("description") or "").split())
            if clean_name and clean_desc:
                bible[clean_name] = clean_desc
    return bible


def strip_forbidden_prompt_words(text: str) -> str:
    """Remove buzzwords like photorealistic/8k/CGI/illustration that cause artificial plastic renders."""
    cleaned = FORBIDDEN_PROMPT_WORDS_PATTERN.sub("", text or "")
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned.strip(" ,;.")


def resolve_style_suffix(niche: str = "", visual_style: str = "") -> str:
    """Build a consistent live-action camera style suffix with forbidden buzzwords stripped."""
    custom = strip_forbidden_prompt_words(" ".join((visual_style or "").split()))
    if custom:
        return f", {custom}"
    clean_niche = " ".join((niche or "").split()).strip()
    if clean_niche:
        return (
            f", live-action {clean_niche} film frame, shot on 35mm lens, ARRI Alexa, "
            "shallow depth of field, natural film grain, cinematic framing, no text"
        )
    return DEFAULT_STYLE_SUFFIX


def enforce_character_lock(
    image_prompt: str,
    characters: dict[str, str],
    characters_in_scene: list[str],
    narration: str = "",
    style_suffix: str = DEFAULT_STYLE_SUFFIX,
) -> str:
    """Guarantee every present character's full fixed description, forbidden-word cleanup, and style suffix."""
    prompt = " ".join((image_prompt or "").split())
    suffix_stripped = style_suffix.lstrip(", ").strip()

    # Remove trailing duplicate style phrases so we append the canonical suffix cleanly once
    lower_prompt = prompt.lower()
    idx = lower_prompt.rfind(suffix_stripped.lower())
    if idx != -1:
        prompt = prompt[:idx].rstrip(" ,;.")

    # Identify all characters present via explicit list OR name mention in prompt/narration
    bible_lookup = {name.lower(): name for name in characters}
    present_names: list[str] = []
    for raw_name in characters_in_scene:
        key = str(raw_name or "").strip().lower()
        if key in bible_lookup and bible_lookup[key] not in present_names:
            present_names.append(bible_lookup[key])

    search_text = f"{prompt} {narration}"
    for name in characters:
        if name in present_names:
            continue
        if re.search(rf"\b{re.escape(name)}\b", search_text, flags=re.IGNORECASE):
            present_names.append(name)

    missing_descriptions: list[str] = []
    for name in present_names:
        fixed_desc = characters[name]
        if fixed_desc.lower() not in prompt.lower():
            missing_descriptions.append(f"{name}: {fixed_desc}")

    if missing_descriptions:
        prefix = "; ".join(missing_descriptions)
        prompt = f"{prefix}; {prompt}" if prompt else prefix

    prompt = strip_forbidden_prompt_words(prompt)
    if not prompt:
        prompt = "candid wide establishing shot filmed on location with natural atmospheric lighting"
    return f"{prompt}{style_suffix}"


def strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def normalize_speaker(raw_speaker: Any) -> str:
    speaker = str(raw_speaker or "narrator").strip().lower()
    return speaker if speaker in ALLOWED_SPEAKERS else "narrator"


def normalize_sfx(raw_sfx: Any) -> str:
    sfx = str(raw_sfx or "none").strip().lower()
    return sfx if sfx in ALLOWED_SFX else "none"


def resolve_speaker_profile(speaker: str, narrator_voice_override: str = "") -> dict[str, Any]:
    norm = normalize_speaker(speaker)
    profile = dict(SPEAKER_PROFILES[norm])
    if norm == "narrator" and narrator_voice_override.strip():
        profile["voice"] = narrator_voice_override.strip()
    return profile


def format_thumbnail_hook(raw_hook: Any, title: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9$%'-]+", str(raw_hook or ""))
    if len(tokens) >= 2:
        return " ".join(tokens[:4]).upper()
    if tokens:
        return " ".join(tokens).upper()
    fallback_tokens = pick_thumbnail_words(title).split()
    return " ".join(fallback_tokens[:3]).upper() or "UNTOLD STORY"


def normalize_callout_points(raw_points: Any) -> list[tuple[float, float]]:
    """Validate optional normalized [x, y] callout pointer coordinates (0.12..0.88)."""
    points: list[tuple[float, float]] = []
    if not isinstance(raw_points, list):
        return points
    for entry in raw_points[:3]:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            try:
                x = float(entry[0])
                y = float(entry[1])
            except (TypeError, ValueError):
                continue
            if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
                points.append((max(0.12, min(0.88, x)), max(0.12, min(0.88, y))))
    return points


def normalize_media_type(raw_media_type: Any, motion_prompt: str) -> str:
    """Normalize scene media_type to 'VIDEO' or 'IMAGE' (defaulting based on video_motion_prompt)."""
    cleaned = str(raw_media_type or "").strip().upper()
    if cleaned in {"VIDEO", "IMAGE"}:
        return cleaned
    return "VIDEO" if motion_prompt.strip() else "IMAGE"


def normalize_script(
    raw: dict[str, Any],
    style_suffix: str = DEFAULT_STYLE_SUFFIX,
) -> dict[str, Any]:
    title = str(
        raw.get("youtube_title") or raw.get("title") or raw.get("video_title") or ""
    ).strip()
    if not title:
        raise ValueError("Generated script is missing title.")
    title = title[:65].strip()

    characters = extract_character_bible(
        raw.get("character_sheet")
        or raw.get("character_bible")
        or raw.get("component_bible")
        or raw.get("characters")
    )

    # Accept flat `scenes` list (hybrid VIDEO/IMAGE schema) OR legacy `chapters` structure
    chapters: list[dict[str, Any]] = []
    global_idx = 0
    raw_scenes_flat = raw.get("scenes")
    if isinstance(raw_scenes_flat, list) and raw_scenes_flat:
        normalized_scenes: list[dict[str, Any]] = []
        for s_idx, sc in enumerate(raw_scenes_flat, start=1):
            if not isinstance(sc, dict):
                continue
            narration = str(sc.get("narration_text") or sc.get("narration") or "").strip()
            if not narration:
                continue
            motion = CAMERA_MOTION_CYCLE[global_idx % len(CAMERA_MOTION_CYCLE)]
            global_idx += 1
            chars_raw = sc.get("characters_in_scene") or []
            chars_in_scene = (
                [str(c).strip() for c in chars_raw if str(c).strip()]
                if isinstance(chars_raw, list)
                else []
            )
            locked_prompt = enforce_character_lock(
                image_prompt=str(sc.get("image_prompt") or ""),
                characters=characters,
                characters_in_scene=chars_in_scene,
                narration=narration,
                style_suffix=style_suffix,
            )
            raw_motion = strip_forbidden_prompt_words(str(sc.get("video_motion_prompt") or ""))
            media_type = normalize_media_type(sc.get("media_type"), raw_motion)
            video_motion_prompt: str | None = raw_motion or None if media_type == "VIDEO" else None
            exploded_raw = str(sc.get("exploded_prompt") or "").strip()
            locked_exploded = (
                enforce_character_lock(
                    image_prompt=exploded_raw,
                    characters=characters,
                    characters_in_scene=chars_in_scene,
                    narration=narration,
                    style_suffix=style_suffix,
                )
                if exploded_raw
                else ""
            )
            normalized_scenes.append(
                {
                    "scene_number": s_idx,
                    "chapter_title": str(sc.get("chapter_title") or "").strip(),
                    "scene_description": str(sc.get("scene_description") or "").strip(),
                    "media_type": media_type,
                    "speaker": normalize_speaker(sc.get("speaker")),
                    "sfx": normalize_sfx(sc.get("sfx_cue") or sc.get("sfx")),
                    "narration": narration,
                    "narration_text": narration,
                    "characters_in_scene": chars_in_scene,
                    "image_prompt": locked_prompt,
                    "video_motion_prompt": video_motion_prompt,
                    "exploded_prompt": locked_exploded,
                    "callout_points": normalize_callout_points(sc.get("callout_points")),
                    "visual_keyword": normalize_keyword(
                        str(sc.get("visual_keyword") or sc.get("image_prompt") or "")
                    ),
                    "camera_motion": motion,
                }
            )
        if not normalized_scenes:
            raise ValueError("Generated script contained no valid scenes.")
        # Partition flat scenes into up to 5 YouTube chapters, preserving Gemini chapter titles when provided
        group_size = max(1, (len(normalized_scenes) + EXPECTED_CHAPTERS - 1) // EXPECTED_CHAPTERS)
        for ch_idx, start in enumerate(range(0, len(normalized_scenes), group_size), start=1):
            group = normalized_scenes[start : start + group_size]
            ch_title = next((s["chapter_title"] for s in group if s.get("chapter_title")), "") or f"Part {ch_idx}"
            chapters.append(
                {
                    "chapter_number": ch_idx,
                    "chapter_title": ch_title,
                    "scenes": group,
                }
            )
    else:
        chapters_raw = raw.get("chapters") or []
        if not chapters_raw:
            raise ValueError("Generated script is missing scenes/chapters.")
        for c_idx, ch in enumerate(chapters_raw, start=1):
            scenes_raw = ch.get("scenes") or []
            if not scenes_raw:
                continue
            scenes: list[dict[str, Any]] = []
            for s_idx, sc in enumerate(scenes_raw, start=1):
                narration = str(sc.get("narration_text") or sc.get("narration") or "").strip()
                if not narration:
                    raise ValueError(f"Chapter {c_idx} scene {s_idx} has empty narration.")
                motion = CAMERA_MOTION_CYCLE[global_idx % len(CAMERA_MOTION_CYCLE)]
                global_idx += 1
                chars_raw = sc.get("characters_in_scene") or []
                chars_in_scene = (
                    [str(c).strip() for c in chars_raw if str(c).strip()]
                    if isinstance(chars_raw, list)
                    else []
                )
                locked_prompt = enforce_character_lock(
                    image_prompt=str(sc.get("image_prompt") or ""),
                    characters=characters,
                    characters_in_scene=chars_in_scene,
                    narration=narration,
                    style_suffix=style_suffix,
                )
                raw_motion = strip_forbidden_prompt_words(str(sc.get("video_motion_prompt") or ""))
                media_type = normalize_media_type(sc.get("media_type"), raw_motion)
                video_motion_prompt = raw_motion or None if media_type == "VIDEO" else None
                scenes.append(
                    {
                        "scene_number": s_idx,
                        "scene_description": str(sc.get("scene_description") or "").strip(),
                        "media_type": media_type,
                        "speaker": normalize_speaker(sc.get("speaker")),
                        "sfx": normalize_sfx(sc.get("sfx")),
                        "narration": narration,
                        "narration_text": narration,
                        "characters_in_scene": chars_in_scene,
                        "image_prompt": locked_prompt,
                        "video_motion_prompt": video_motion_prompt,
                        "visual_keyword": normalize_keyword(
                            str(sc.get("visual_keyword") or sc.get("image_prompt") or "")
                        ),
                        "camera_motion": motion,
                    }
                )
            chapters.append(
                {
                    "chapter_number": c_idx,
                    "chapter_title": str(ch.get("chapter_title") or f"Part {c_idx}").strip(),
                    "scenes": scenes,
                }
            )

    if global_idx < MIN_TOTAL_SCENES or global_idx > MAX_TOTAL_SCENES:
        print(
            f"Warning: generated {global_idx} scenes (target range {MIN_TOTAL_SCENES}-{MAX_TOTAL_SCENES}); "
            "continuing with generated scene count."
        )

    tags_raw = raw.get("youtube_tags") or raw.get("tags") or []
    tags = [str(t).strip() for t in tags_raw if str(t).strip()][:15]
    thumb_hook = format_thumbnail_hook(
        raw.get("thumbnail_text_overlay") or raw.get("thumbnail_hook"),
        title,
    )
    return {
        "video_title": title,
        "thumbnail_hook": thumb_hook,
        "thumbnail_text_overlay": thumb_hook,
        "thumbnail_prompt": strip_forbidden_prompt_words(str(raw.get("thumbnail_prompt") or "")),
        "youtube_description": str(
            raw.get("description") or raw.get("youtube_description") or ""
        ).strip(),
        "tags": tags,
        "characters": characters,
        "chapters": chapters,
    }


def load_story_from_file(
    story_path: Path = STORY_FILE,
    style_suffix: str = DEFAULT_STYLE_SUFFIX,
) -> dict[str, Any]:
    """Load and validate an optional manual story blueprint from local story.json."""
    if not story_path.exists():
        raise FileNotFoundError(
            f"{story_path.name} was not found in {story_path.parent}. "
            "Set GEMINI_API_KEY for automatic daily stories or place story.json next to main.py."
        )
    with open(story_path, "r", encoding="utf-8") as fh:
        raw_data = json.load(fh)
    if not isinstance(raw_data, dict):
        raise ValueError(f"{story_path.name} must contain a JSON object at the top level.")
    return normalize_script(raw_data, style_suffix=style_suffix)


def generate_content_with_retry(
    client: genai.Client,
    contents: str,
    config: types.GenerateContentConfig,
    primary_model: str = MODEL_NAME,
    fallback_model: str = FALLBACK_MODEL_NAME,
    max_retries: int = GEMINI_MAX_RETRIES,
) -> Any:
    """Call Gemini generate_content with retries on 5xx and automatic fallback on 404/429/5xx."""
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    candidates = [m for m in (env_model, primary_model, fallback_model) if m]
    models_to_try: list[str] = []
    for m in candidates:
        if m not in models_to_try:
            models_to_try.append(m)

    last_error: Exception | None = None
    for model_idx, model in enumerate(models_to_try):
        for retry_idx in range(max_retries + 1):
            try:
                return client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
            except errors.ClientError as exc:
                last_error = exc
                err_str = str(exc)
                if "404" in err_str or "NOT_FOUND" in err_str.upper():
                    print(f"Gemini model '{model}' returned 404/NOT_FOUND ({err_str[:160]}); switching model...")
                    break
                if ("429" in err_str or "RESOURCE_EXHAUSTED" in err_str.upper()) and retry_idx < max_retries:
                    wait_sec = min(GEMINI_MAX_WAIT_SEC, GEMINI_MIN_WAIT_SEC * (2**retry_idx))
                    print(f"Gemini rate limit on '{model}' (attempt {retry_idx + 1}); retrying in {wait_sec}s...")
                    time.sleep(wait_sec)
                    continue
                print(f"Gemini ClientError on '{model}' ({err_str[:180]}); switching model...")
                break
            except errors.ServerError as exc:
                last_error = exc
                if retry_idx < max_retries:
                    wait_sec = min(GEMINI_MAX_WAIT_SEC, GEMINI_MIN_WAIT_SEC * (2**retry_idx))
                    print(
                        f"Gemini ServerError on '{model}' "
                        f"(attempt {retry_idx + 1}/{max_retries + 1}): {exc}. Retrying in {wait_sec}s..."
                    )
                    time.sleep(wait_sec)
                else:
                    print(f"Gemini '{model}' remained unavailable after {max_retries} retries.")

        if model_idx + 1 < len(models_to_try):
            print(f"Falling back to Gemini model '{models_to_try[model_idx + 1]}'...")

    if last_error is not None:
        raise last_error
    raise RuntimeError("Gemini generate_content failed without returning a response.")


def generate_documentary_script(
    api_key: str,
    past_titles: list[str],
    queued_topic: str | None = None,
    niche: str = "African Folktales & Epic Stories",
    visual_style: str = "",
    paired_cutaway_mode: bool = False,
) -> dict[str, Any]:
    """Automatically generate a fresh 55-scene long-form story script via Gemini."""
    client = genai.Client(api_key=api_key)
    style_suffix = resolve_style_suffix(niche=niche, visual_style=visual_style)
    style_label = style_suffix.lstrip(", ").strip()
    topic = (
        queued_topic
        if queued_topic
        else f"Invent a fresh, deeply emotional, high-curiosity '{niche}' story with high stakes and an inspiring ending"
    )
    prompt = build_master_prompt(
        niche=niche,
        topic=topic,
        visual_style=style_label,
        past_titles=past_titles,
        paired_cutaway_mode=paired_cutaway_mode,
    )

    response = generate_content_with_retry(
        client=client,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
        ),
    )

    raw_text = strip_json_fences(response.text or "")
    if not raw_text:
        raise RuntimeError("Gemini returned an empty response.")
    return normalize_script(json.loads(raw_text), style_suffix=style_suffix)


def _get_tts_retryable_errors() -> tuple[type[BaseException], ...]:
    exc_mod = getattr(edge_tts, "exceptions", None)
    found: list[type[BaseException]] = []
    if exc_mod is not None:
        for name in ("ConnectionClosedBeforeAudio", "IncompleteAudio", "NoAudioReceived"):
            cls = getattr(exc_mod, name, None)
            if isinstance(cls, type) and issubclass(cls, BaseException):
                found.append(cls)
    return tuple(found) if found else (RuntimeError,)


def _build_tts_communicate(
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    max_retries: int,
    retry_delay: float,
) -> Any:
    kwargs: dict[str, Any] = {
        "text": text,
        "voice": voice,
        "rate": rate,
        "pitch": pitch,
    }
    try:
        params = inspect.signature(edge_tts.Communicate.__init__).parameters
        if "max_retries" in params:
            kwargs["max_retries"] = max_retries
        if "retry_delay" in params:
            kwargs["retry_delay"] = retry_delay
    except (TypeError, ValueError):
        pass
    return edge_tts.Communicate(**kwargs)


async def synthesize_audio_with_subtitles(
    text: str,
    voice: str,
    out_mp3: Path,
    rate: str = TTS_RATE,
    pitch: str = TTS_PITCH,
    max_retries: int = TTS_MAX_RETRIES,
    retry_delay: float = TTS_RETRY_DELAY,
) -> str:
    """Generate Edge-TTS MP3 + SRT cues with retries, backup voices, and 1.5s rate-limit delay."""
    retryable_errors = _get_tts_retryable_errors()
    voices_to_try: list[str] = [voice]
    for backup in TTS_BACKUP_VOICES:
        if backup not in voices_to_try:
            voices_to_try.append(backup)

    last_error: BaseException | None = None
    for voice_idx, candidate_voice in enumerate(voices_to_try):
        for attempt in range(1, max_retries + 1):
            try:
                communicator = _build_tts_communicate(
                    text=text,
                    voice=candidate_voice,
                    rate=rate,
                    pitch=pitch,
                    max_retries=max_retries,
                    retry_delay=retry_delay,
                )
                submaker = edge_tts.SubMaker()
                audio_bytes = 0

                with out_mp3.open("wb") as audio_fh:
                    async for chunk in communicator.stream():
                        chunk_type = chunk.get("type")
                        if chunk_type == "audio":
                            data = chunk.get("data") or b""
                            audio_fh.write(data)
                            audio_bytes += len(data)
                        elif chunk_type in ("WordBoundary", "SentenceBoundary"):
                            if hasattr(submaker, "feed"):
                                submaker.feed(chunk)
                            elif hasattr(submaker, "create_sub"):
                                submaker.create_sub(
                                    (chunk["offset"], chunk["duration"]), chunk["text"]
                                )

                if audio_bytes == 0 or not out_mp3.exists() or out_mp3.stat().st_size == 0:
                    raise retryable_errors[0](f"No audio bytes received for voice {candidate_voice}.")

                srt_text = ""
                if hasattr(submaker, "get_srt"):
                    srt_text = str(submaker.get_srt())
                elif hasattr(submaker, "generate_subs"):
                    srt_text = str(submaker.generate_subs())

                await asyncio.sleep(TTS_SCENE_DELAY_SEC)
                return srt_text
            except retryable_errors as exc:
                last_error = exc
                if out_mp3.exists():
                    out_mp3.unlink(missing_ok=True)
                if attempt < max_retries:
                    wait_sec = min(TTS_MAX_WAIT_SEC, max(TTS_MIN_WAIT_SEC, 1.0 + 2.0 * attempt))
                    print(
                        f"Edge-TTS error on {candidate_voice} "
                        f"(attempt {attempt}/{max_retries}): {exc}. Retrying in {wait_sec:.1f}s..."
                    )
                    await asyncio.sleep(wait_sec)
                else:
                    print(
                        f"Edge-TTS voice {candidate_voice} exhausted {max_retries} attempts ({exc})."
                    )

        if voice_idx + 1 < len(voices_to_try):
            print(f"Falling back to backup Edge-TTS voice: {voices_to_try[voice_idx + 1]}...")

    if last_error is not None:
        raise last_error
    raise RuntimeError("Edge-TTS failed to synthesize audio across all voices.")


def apply_divine_reverb(raw_mp3: Path, out_mp3: Path) -> Path:
    """Apply subtle divine reverb (aecho=0.8:0.88:60:0.4) to 'god' dialogue audio."""
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_mp3),
        "-af",
        DIVINE_REVERB_FILTER,
        "-c:a",
        "libmp3lame",
        "-q:a",
        "2",
        str(out_mp3),
    ]
    subprocess.run(cmd, check=True)
    return out_mp3


def resolve_sfx_path(sfx_tag: str, sfx_dir: Path) -> Path | None:
    """Locate a matching .mp3 sound effect in sfx/ for 'thunder', 'water', or 'battle'."""
    tag = normalize_sfx(sfx_tag)
    if tag == "none" or not sfx_dir.exists() or not sfx_dir.is_dir():
        return None
    direct = sfx_dir / f"{tag}.mp3"
    if direct.is_file() and direct.stat().st_size > 1024:
        return direct
    for candidate in sfx_dir.glob("*.mp3"):
        if candidate.stem.lower() == tag and candidate.is_file() and candidate.stat().st_size > 1024:
            return candidate
    return None


def probe_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return max(0.5, float(result.stdout.strip()))


def select_horizontal_pixabay_url(hits: list[dict[str, Any]], used_ids: set[int]) -> tuple[int, str] | None:
    for hit in hits:
        vid_id = int(hit.get("id", -1))
        if vid_id in used_ids:
            continue
        videos = hit.get("videos") or {}
        candidates = []
        for quality in ("medium", "large", "small"):
            info = videos.get(quality) or {}
            url = info.get("url")
            width = int(info.get("width") or 0)
            height = int(info.get("height") or 0)
            if url and width > height and width >= 640:
                candidates.append((abs(width - VIDEO_WIDTH), width, str(url)))
        if candidates:
            candidates.sort(key=lambda item: (item[0], -item[1]))
            return vid_id, candidates[0][2]
    return None


def is_valid_image_bytes(data: bytes) -> bool:
    if len(data) < 4096:
        return False
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def trim_prompt_preserving_suffix(
    prompt: str,
    max_chars: int = POLLINATIONS_MAX_PROMPT_CHARS,
    style_suffix: str = DEFAULT_STYLE_SUFFIX,
) -> str:
    if len(prompt) <= max_chars:
        return prompt
    if style_suffix and prompt.endswith(style_suffix):
        keep = max_chars - len(style_suffix)
        head = prompt[:keep].rsplit(" ", 1)[0].rstrip(" ,;.")
        return f"{head}{style_suffix}"
    return prompt[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;.")


def save_normalized_scene_image(raw_bytes: bytes, out_jpg: Path) -> Path:
    """Decode generated/fallback image bytes and save a clean 1280x720 RGB JPEG."""
    from io import BytesIO

    from PIL import ImageOps

    img = Image.open(BytesIO(raw_bytes)).convert("RGB")
    fitted = ImageOps.fit(img, (VIDEO_WIDTH, VIDEO_HEIGHT), method=Image.Resampling.LANCZOS)
    fitted.save(out_jpg, format="JPEG", quality=93)
    return out_jpg


def build_pollinations_url(
    prompt: str,
    seed: int = BASE_IMAGE_SEED,
    style_suffix: str = DEFAULT_STYLE_SUFFIX,
) -> str:
    trimmed = trim_prompt_preserving_suffix(prompt, style_suffix=style_suffix)
    encoded = quote(trimmed, safe="")
    return (
        f"{POLLINATIONS_IMAGE_BASE}{encoded}"
        f"?width={VIDEO_WIDTH}&height={VIDEO_HEIGHT}&nologo=true&seed={seed}"
    )


def download_pixabay_image_fallback(
    keyword: str,
    api_key: str,
    out_jpg: Path,
    used_ids: set[int],
) -> bool:
    """Fallback to Pixabay horizontal photo search if Pollinations.ai fails."""
    if not api_key:
        return False
    clean = normalize_keyword(keyword)
    queries = [clean]
    first_word = clean.split()[0]
    if first_word not in queries:
        queries.append(first_word)
    for fallback in ("dramatic landscape", "cinematic sky", "vintage architecture"):
        if fallback not in queries:
            queries.append(fallback)

    for query in queries:
        try:
            resp = requests.get(
                "https://pixabay.com/api/",
                params={
                    "key": api_key,
                    "q": query,
                    "image_type": "photo",
                    "orientation": "horizontal",
                    "min_width": VIDEO_WIDTH,
                    "per_page": 15,
                    "safesearch": "true",
                },
                timeout=25,
            )
            if resp.status_code != 200:
                continue
            hits = resp.json().get("hits") or []
            for hit in hits:
                img_id = int(hit.get("id", -1))
                if img_id in used_ids:
                    continue
                img_url = hit.get("largeImageURL") or hit.get("webformatURL")
                if not isinstance(img_url, str) or not img_url.startswith(("http://", "https://")):
                    continue
                img_resp = requests.get(img_url, timeout=45)
                if img_resp.status_code == 200 and is_valid_image_bytes(img_resp.content):
                    used_ids.add(img_id)
                    save_normalized_scene_image(img_resp.content, out_jpg)
                    return True
        except Exception as exc:
            print(f"Pixabay image fallback error for '{query}': {exc}")
    return False


def generate_scene_image(
    prompt: str,
    fallback_keyword: str,
    pixabay_key: str,
    out_jpg: Path,
    used_pixabay_ids: set[int],
    seed: int = BASE_IMAGE_SEED,
    style_suffix: str = DEFAULT_STYLE_SUFFIX,
) -> str:
    """Generate a 1280x720 scene image via Pollinations.ai (consistent seed) with Pixabay photo fallback."""
    url = build_pollinations_url(prompt, seed=seed, style_suffix=style_suffix)
    for attempt in range(1, POLLINATIONS_MAX_RETRIES + 1):
        try:
            resp = requests.get(url, timeout=90)
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if (
                resp.status_code == 200
                and ("image/" in content_type or is_valid_image_bytes(resp.content))
                and is_valid_image_bytes(resp.content)
            ):
                save_normalized_scene_image(resp.content, out_jpg)
                return "pollinations"
            print(
                f"Pollinations attempt {attempt}/{POLLINATIONS_MAX_RETRIES} returned "
                f"status={resp.status_code}, bytes={len(resp.content)}."
            )
        except Exception as exc:
            print(f"Pollinations attempt {attempt}/{POLLINATIONS_MAX_RETRIES} failed: {exc}")
        if attempt < POLLINATIONS_MAX_RETRIES:
            time.sleep(5 * attempt)

    print(f"Falling back to Pixabay image search for '{fallback_keyword}'...")
    if download_pixabay_image_fallback(fallback_keyword, pixabay_key, out_jpg, used_pixabay_ids):
        return "pixabay"

    raise RuntimeError(
        f"Failed to generate scene image via Pollinations.ai or Pixabay fallback ('{fallback_keyword}')."
    )


def load_hf_tokens() -> list[str]:
    """Load up to N Hugging Face tokens from HF_TOKENS and HF_TOKEN_1..5 without logging them."""
    raw_values: list[str] = []
    bulk = os.getenv("HF_TOKENS", "")
    if bulk:
        raw_values.extend(re.split(r"[,;\s]+", bulk))
    for var_name in ("HF_TOKEN", "HF_TOKEN_1", "HF_TOKEN_2", "HF_TOKEN_3", "HF_TOKEN_4", "HF_TOKEN_5"):
        val = os.getenv(var_name, "").strip()
        if val:
            raw_values.append(val)

    tokens: list[str] = []
    seen: set[str] = set()
    for item in raw_values:
        clean = item.strip().strip('"').strip("'")
        if not clean or clean.startswith("MY_") or clean.lower() in {"none", "null"}:
            continue
        if clean not in seen:
            seen.add(clean)
            tokens.append(clean)
    return tokens


def is_hf_i2v_enabled(state: dict[str, Any]) -> bool:
    """Return whether Hugging Face Image-to-Video is enabled via env override or dashboard state."""
    env_flag = os.getenv("HF_I2V_ENABLED", "").strip().lower()
    if env_flag in {"false", "0", "no", "off"}:
        return False
    if env_flag in {"true", "1", "yes", "on"}:
        return True
    return bool(state.get("enable_image_to_video", True))


def is_valid_mp4_bytes(data: bytes) -> bool:
    """Check minimum size and ISO BMFF ftyp box header for returned MP4 bytes."""
    return isinstance(data, (bytes, bytearray)) and len(data) >= 4096 and b"ftyp" in data[4:24]


def _redact_tokens(message: str, tokens: list[str]) -> str:
    redacted = message
    for tok in tokens:
        if tok and tok in redacted:
            redacted = redacted.replace(tok, "[REDACTED]")
    return redacted


def build_i2v_motion_prompt(
    scene_prompt: str,
    camera_motion: str,
    custom_motion_prompt: str = "",
) -> str:
    """Build a subtle live-action 24fps motion prompt, preferring Gemini's video_motion_prompt."""
    clean_custom = strip_forbidden_prompt_words(" ".join((custom_motion_prompt or "").split()))
    if clean_custom:
        if "fps" not in clean_custom.lower():
            clean_custom = f"{clean_custom}, 24fps"
        return clean_custom
    base_motion = HF_I2V_MOTION_PROMPTS.get(
        camera_motion,
        "Slow dolly zoom in, wind gently blowing through trees and clothing, subtle natural motion, 24fps",
    )
    compact_scene = strip_forbidden_prompt_words(" ".join((scene_prompt or "").split())[:200])
    if compact_scene:
        return f"{base_motion}. Preserve exact actors, woven textures, and natural lighting: {compact_scene}"
    return base_motion


def _extract_gradio_video_path(result: Any) -> Path | None:
    """Extract a local MP4 path from common Gradio ZeroGPU Space return shapes."""
    if isinstance(result, str) and result.lower().endswith((".mp4", ".webm", ".mov")):
        p = Path(result)
        return p if p.exists() else None
    if isinstance(result, dict):
        for key in ("video", "path", "url"):
            val = result.get(key)
            if isinstance(val, str):
                p = Path(val)
                if p.exists():
                    return p
    if isinstance(result, (list, tuple)):
        for item in result:
            found = _extract_gradio_video_path(item)
            if found is not None:
                return found
    return None


def animate_image_to_video_hf(
    image_path: Path,
    motion_prompt: str,
    out_mp4: Path,
    tokens: list[str],
    model_id: str = DEFAULT_HF_I2V_MODEL,
    timeout_sec: float = HF_I2V_TIMEOUT_SEC,
) -> bool:
    """Animate a scene image into an MP4 clip via optional ZeroGPU Space or HF InferenceClient."""
    global _hf_token_cursor, _hf_circuit_open
    if _hf_circuit_open or not tokens or not image_path.exists():
        return False

    space_id = os.getenv("HF_I2V_SPACE", "").strip()
    total_tokens = len(tokens)
    start_idx = _hf_token_cursor % total_tokens
    active_model = (model_id or DEFAULT_HF_I2V_MODEL).strip() or DEFAULT_HF_I2V_MODEL
    saw_payment_required = False
    fatal_auth_or_billing = 0

    for offset in range(total_tokens):
        idx = (start_idx + offset) % total_tokens
        token = tokens[idx]
        # Advance cursor so subsequent scenes spread load evenly across the token pool
        _hf_token_cursor = (idx + 1) % total_tokens
        token_label = f"token #{idx + 1}/{total_tokens}"

        if space_id:
            try:
                from gradio_client import Client, handle_file

                client = Client(space_id, hf_token=token)
                result = client.predict(
                    image=handle_file(str(image_path)),
                    prompt=motion_prompt,
                )
                src_video = _extract_gradio_video_path(result)
                if src_video is not None:
                    data = src_video.read_bytes()
                    if is_valid_mp4_bytes(data):
                        out_mp4.write_bytes(data)
                        print(f"HF ZeroGPU Space succeeded with {token_label} (space={space_id}).")
                        return True
                print(f"HF ZeroGPU Space {token_label} returned no valid MP4; rotating...")
                continue
            except ImportError:
                print("gradio_client not installed; skipping HF_I2V_SPACE.")
                space_id = ""
            except Exception as exc:
                safe_err = _redact_tokens(str(exc), tokens)
                lower_err = safe_err.lower()
                if any(k in lower_err for k in ("401", "403", "unauthorized", "invalid token")):
                    fatal_auth_or_billing += 1
                print(f"HF ZeroGPU Space {token_label} failed ({safe_err[:180]}); rotating...")
                continue

        try:
            from huggingface_hub import InferenceClient
        except ImportError:
            print("Hugging Face I2V skipped: huggingface_hub package not installed; using FFmpeg zoompan.")
            _hf_circuit_open = True
            return False

        try:
            client = InferenceClient(provider="auto", api_key=token, timeout=timeout_sec)
            video_bytes = client.image_to_video(
                image=str(image_path),
                model=active_model,
                prompt=motion_prompt,
            )
            if is_valid_mp4_bytes(video_bytes):
                out_mp4.write_bytes(bytes(video_bytes))
                print(f"HF I2V succeeded with {token_label} ({len(video_bytes)} bytes, model={active_model}).")
                return True
            print(
                f"HF I2V {token_label} returned invalid MP4 payload "
                f"({len(video_bytes) if isinstance(video_bytes, (bytes, bytearray)) else 0} bytes); rotating..."
            )
        except Exception as exc:
            safe_err = _redact_tokens(str(exc), tokens)
            lower_err = safe_err.lower()
            if "402" in lower_err or "payment required" in lower_err:
                saw_payment_required = True
                fatal_auth_or_billing += 1
            elif any(k in lower_err for k in ("401", "403", "unauthorized", "invalid token")):
                fatal_auth_or_billing += 1
            print(f"HF I2V {token_label} failed ({safe_err[:180]}); rotating...")

    if fatal_auth_or_billing >= total_tokens:
        _hf_circuit_open = True
        print(
            "HF I2V circuit breaker tripped: all tokens returned billing/auth errors (401/402/403). "
            "Skipping HF I2V for the rest of this run and using FFmpeg 30fps zoompan."
        )
    if saw_payment_required and not os.getenv("HF_I2V_SPACE", "").strip():
        print(
            "Note: Free HF accounts return 402 on serverless Inference API video models. "
            "Set repo variable HF_I2V_SPACE to a ZeroGPU Gradio Space ID or rely on FFmpeg 30fps zoompan."
        )
    print("All Hugging Face I2V tokens failed or hit quota; falling back to FFmpeg zoompan.")
    return False


def pick_local_music_track(music_dir: Path) -> Path | None:
    """Pick a valid MP3 track from the local music/ folder if available."""
    if not music_dir.exists() or not music_dir.is_dir():
        return None
    candidates = [
        p for p in music_dir.glob("*.mp3") if p.is_file() and p.stat().st_size > 1024
    ]
    if not candidates:
        return None
    return random.choice(candidates)


def ensure_bg_music(
    music_dir: Path,
    fallback_bgm_path: Path,
    pixabay_key: str,
) -> Path | None:
    """Pick an MP3 from music/, download an ambient Pixabay track if empty, or fall back gracefully."""
    local_track = pick_local_music_track(music_dir)
    if local_track is not None:
        print(f"Selected background music track: {local_track}")
        return local_track

    downloaded_path = music_dir / "ambient_bg.mp3"
    try:
        music_dir.mkdir(parents=True, exist_ok=True)
        resp = requests.get(
            "https://pixabay.com/api/audio/",
            params={"key": pixabay_key, "q": "ambient documentary", "per_page": 3},
            timeout=15,
        )
        if resp.status_code == 200:
            hits = resp.json().get("hits") or []
            for hit in hits:
                audio_url = hit.get("audio") or hit.get("url")
                if (
                    isinstance(audio_url, str)
                    and audio_url.startswith(("http://", "https://"))
                    and audio_url.lower().endswith(".mp3")
                ):
                    with requests.get(audio_url, stream=True, timeout=30) as dl:
                        if dl.status_code == 200:
                            with downloaded_path.open("wb") as fh:
                                for chunk in dl.iter_content(chunk_size=65536):
                                    if chunk:
                                        fh.write(chunk)
                            if downloaded_path.stat().st_size > 1024:
                                print(f"Downloaded ambient background track to {downloaded_path}")
                                return downloaded_path
    except Exception as exc:
        print(f"Background music download unavailable ({exc}); checking fallback.")

    if downloaded_path.exists() and downloaded_path.stat().st_size <= 1024:
        downloaded_path.unlink(missing_ok=True)

    if fallback_bgm_path.exists() and fallback_bgm_path.stat().st_size > 1024:
        print(f"Using fallback background music track: {fallback_bgm_path}")
        return fallback_bgm_path

    print("No MP3 found in music/ (or assets/bg_music.mp3) — skipping background music mix gracefully.")
    return None


def is_still_image(media_path: Path) -> bool:
    return media_path.suffix.lower() in STILL_IMAGE_EXTENSIONS


def build_zoompan_filter(
    camera_motion: str,
    duration_sec: float,
    is_image: bool = True,
) -> str:
    """Build a 30fps 1280x720 zoompan filter alternating zoom_in, zoom_out, pan_left, and pan_right."""
    total_frames = max(VIDEO_FPS, int(round(duration_sec * VIDEO_FPS)))
    d_val = total_frames if is_image else 1
    denom = max(1, total_frames - 1)

    if camera_motion == "zoom_out":
        zoom_expr = "if(eq(on,1),1.18,max(1.0,zoom-0.0009))"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif camera_motion == "pan_left":
        zoom_expr = "1.12"
        x_expr = f"(iw-iw/zoom)*(1-on/{denom})"
        y_expr = "ih/2-(ih/zoom/2)"
    elif camera_motion == "pan_right":
        zoom_expr = "1.12"
        x_expr = f"(iw-iw/zoom)*(on/{denom})"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        zoom_expr = "min(zoom+0.0009,1.18)"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"

    prefix = "" if is_image else f"fps={VIDEO_FPS},"
    return (
        f"{prefix}scale=2560:1440:force_original_aspect_ratio=increase,"
        f"crop=2560:1440,"
        f"zoompan=z='{zoom_expr}':"
        f"x='{x_expr}':y='{y_expr}':"
        f"d={d_val}:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps={VIDEO_FPS},"
        f"settb=AVTB,format=yuv420p"
    )


def find_bold_font_path() -> str | None:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    return None


def build_intro_title_filter(title_file: Path | None) -> str:
    """Build a clean 3-second fade-in/out drawtext filter for Scene 1's intro title card."""
    if title_file is None or not title_file.exists():
        return ""
    font_path = find_bold_font_path()
    if not font_path:
        return ""
    safe_font = font_path.replace("\\", "/").replace(":", "\\:")
    safe_textfile = str(title_file.name).replace("\\", "/").replace(":", "\\:")
    return (
        f",drawtext=fontfile='{safe_font}':textfile='{safe_textfile}':expansion=none:"
        "fontcolor=white:fontsize=54:shadowcolor=black@0.85:shadowx=3:shadowy=4:"
        "x=(w-text_w)/2:y=(h-text_h)/2:"
        "alpha='if(lt(t,0.6),t/0.6,if(lt(t,2.4),1,if(lt(t,3.0),(3.0-t)/0.6,0)))'"
    )


def apply_callout_pointers(
    image_path: Path,
    callout_points: list[tuple[float, float]],
) -> Path:
    """Draw clean glowing cyan/gold engineering callout rings and leader lines with zero messy text."""
    if not callout_points or not image_path.exists():
        return image_path
    base = Image.open(image_path).convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = base.size

    for idx, (nx, ny) in enumerate(callout_points[:3]):
        cx = int(round(nx * width))
        cy = int(round(ny * height))
        accent = (56, 189, 248, 255) if idx % 2 == 0 else (255, 215, 0, 255)
        glow = (56, 189, 248, 70) if idx % 2 == 0 else (255, 215, 0, 70)

        # Soft outer glow + crisp inner target ring
        draw.ellipse([cx - 24, cy - 24, cx + 24, cy + 24], outline=glow, width=6)
        draw.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], outline=accent, width=3)
        draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(255, 255, 255, 245))

        # Diagonal leader line pointing slightly away from frame edge
        dx = -70 if cx > width // 2 else 70
        dy = -42 if cy > height // 2 else 42
        mx, my = cx + dx, cy + dy
        ex = mx + (-45 if dx < 0 else 45)
        draw.line([(cx + (12 if dx > 0 else -12), cy), (mx, my), (ex, my)], fill=accent, width=2)
        draw.ellipse([ex - 4, my - 4, ex + 4, my + 4], fill=accent)

    Image.alpha_composite(base, overlay).convert("RGB").save(image_path, format="JPEG", quality=93)
    return image_path


def render_scene(
    raw_clip: Path,
    audio_file: Path,
    out_mp4: Path,
    duration_sec: float,
    camera_motion: str,
    tail_pad_sec: float = 0.0,
    sfx_path: Path | None = None,
    intro_title: str | None = None,
    secondary_image: Path | None = None,
) -> None:
    """Animate a scene (or paired assembled-to-exploded cutaway) at 1280x720 30fps with 35mm film look and optional SFX."""
    total_sec = duration_sec + max(0.0, tail_pad_sec)
    is_image = is_still_image(raw_clip)
    use_cutaway = bool(secondary_image is not None and secondary_image.exists() and is_image)

    title_file: Path | None = None
    cwd_arg: str | None = None
    title_filter = ""
    if intro_title and intro_title.strip():
        title_file = out_mp4.parent / "intro_title.txt"
        title_file.write_text(intro_title.strip()[:65], encoding="utf-8")
        title_filter = build_intro_title_filter(title_file)
        cwd_arg = str(out_mp4.parent)

    has_sfx = sfx_path is not None and sfx_path.exists()
    apad_part = f",apad=pad_dur={tail_pad_sec:.3f}" if tail_pad_sec > 0.0 else ""

    if use_cutaway and secondary_image is not None:
        dissolve = min(0.85, max(0.25, total_sec * 0.14))
        first_dur = (total_sec + dissolve) / 2.0
        second_dur = first_dur
        offset = max(0.1, first_dur - dissolve)
        vf_a = build_zoompan_filter(camera_motion, first_dur, is_image=True)
        vf_b = build_zoompan_filter(camera_motion, second_dur, is_image=True)
        video_chain = (
            f"[0:v]{vf_a}[va];"
            f"[1:v]{vf_b}[vb];"
            f"[va][vb]xfade=transition=fade:duration={dissolve:.3f}:offset={offset:.3f},"
            f"{FILM_LOOK_FILTER}{title_filter}[vout];"
        )
        if has_sfx and sfx_path is not None:
            filter_complex = (
                video_chain
                + f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo{apad_part}[vo];"
                + f"[3:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={SFX_VOLUME:.2f}[sfx];"
                + "[vo][sfx]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
            )
            extra_audio = ["-i", str(audio_file), "-i", str(sfx_path)]
        else:
            filter_complex = (
                video_chain
                + f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo{apad_part}[aout]"
            )
            extra_audio = ["-i", str(audio_file)]
        cmd = [
            "ffmpeg", "-y",
            "-i", str(raw_clip),
            "-i", str(secondary_image),
            *extra_audio,
            "-t", f"{total_sec:.3f}",
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "21",
            "-pix_fmt", "yuv420p", "-r", str(VIDEO_FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ]
        subprocess.run(cmd, cwd=cwd_arg, check=True)
        return

    vf = build_zoompan_filter(camera_motion, total_sec, is_image=is_image)
    vf = f"{vf},{FILM_LOOK_FILTER}{title_filter}"
    input_args = ["-i", str(raw_clip)] if is_image else ["-stream_loop", "-1", "-i", str(raw_clip)]

    if has_sfx and sfx_path is not None:
        filter_complex = (
            f"[0:v]{vf}[vout];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo{apad_part}[vo];"
            f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={SFX_VOLUME:.2f}[sfx];"
            "[vo][sfx]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            *input_args,
            "-i",
            str(audio_file),
            "-i",
            str(sfx_path),
            "-t",
            f"{total_sec:.3f}",
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(VIDEO_FPS),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_mp4),
        ]
    else:
        audio_args = (
            ["-af", f"apad=pad_dur={tail_pad_sec:.3f}"] if tail_pad_sec > 0.0 else []
        )
        cmd = [
            "ffmpeg",
            "-y",
            *input_args,
            "-i",
            str(audio_file),
            "-t",
            f"{total_sec:.3f}",
            "-vf",
            vf,
            *audio_args,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(VIDEO_FPS),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(out_mp4),
        ]

    subprocess.run(cmd, cwd=cwd_arg, check=True)


def _xfade_concat_group(
    scene_files: list[Path],
    out_mp4: Path,
    fade_duration: float = XFADE_DURATION,
) -> None:
    if len(scene_files) == 1:
        shutil.copyfile(scene_files[0], out_mp4)
        return

    durations = [probe_duration(path) for path in scene_files]
    cmd: list[str] = ["ffmpeg", "-y"]
    for path in scene_files:
        cmd.extend(["-i", str(path)])

    filter_parts: list[str] = []
    for idx in range(len(scene_files)):
        filter_parts.append(
            f"[{idx}:v]fps={VIDEO_FPS},settb=AVTB,format=yuv420p[v{idx}]"
        )
        filter_parts.append(
            f"[{idx}:a]aformat=sample_rates=48000:channel_layouts=stereo[a{idx}]"
        )

    prev_v = "v0"
    prev_a = "a0"
    running_duration = durations[0]
    for idx in range(1, len(scene_files)):
        local_fade = min(fade_duration, running_duration * 0.4, durations[idx] * 0.4)
        local_fade = max(0.05, local_fade)
        offset = max(0.0, running_duration - local_fade)
        next_v = f"xv{idx}"
        next_a = f"xa{idx}"
        filter_parts.append(
            f"[{prev_v}][v{idx}]xfade=transition=fade:duration={local_fade:.3f}:offset={offset:.3f}[{next_v}]"
        )
        filter_parts.append(
            f"[{prev_a}][a{idx}]acrossfade=d={local_fade:.3f}:c1=tri:c2=tri[{next_a}]"
        )
        running_duration = offset + durations[idx]
        prev_v = next_v
        prev_a = next_a

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            f"[{prev_v}]",
            "-map",
            f"[{prev_a}]",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(VIDEO_FPS),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )
    subprocess.run(cmd, check=True)


def stitch_scenes_with_xfade(
    scene_files: list[Path],
    out_mp4: Path,
    fade_duration: float = XFADE_DURATION,
    batch_size: int = XFADE_BATCH_SIZE,
) -> None:
    """Stitch 35-40 rendered scenes in memory-safe batches with smooth 0.5s xfade crossfades."""
    if not scene_files:
        raise ValueError("No scene files to stitch.")
    if len(scene_files) <= batch_size:
        _xfade_concat_group(scene_files, out_mp4, fade_duration=fade_duration)
        return

    current = list(scene_files)
    round_num = 0
    while len(current) > batch_size:
        round_num += 1
        next_batch: list[Path] = []
        for batch_idx, start in enumerate(range(0, len(current), batch_size), start=1):
            group = current[start : start + batch_size]
            if len(group) == 1:
                next_batch.append(group[0])
                continue
            batch_out = ensure_confined(
                out_mp4.parent / f"xfade_r{round_num}_b{batch_idx:02d}.mp4",
                out_mp4.parent,
            )
            _xfade_concat_group(group, batch_out, fade_duration=fade_duration)
            next_batch.append(batch_out)
        current = next_batch

    _xfade_concat_group(current, out_mp4, fade_duration=fade_duration)


def finalize_video_with_captions_and_bgm(
    stitched_mp4: Path,
    captions_srt: Path,
    bgm_path: Path | None,
    out_mp4: Path,
    total_duration: float | None = None,
) -> None:
    """Burn clean white/black-outline subtitles, duck looping BGM via sidechaincompress, and add 3s fade-out."""
    if total_duration is None:
        total_duration = probe_duration(stitched_mp4)
    fade_dur = min(AUDIO_FADE_OUT_SEC, max(0.5, total_duration))
    fade_start = max(0.0, total_duration - fade_dur)

    sub_style = (
        "FontSize=18,Alignment=2,MarginV=35,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
        "BorderStyle=1,Outline=2,Shadow=1"
    )
    # Use relative filename so FFmpeg subtitles filter avoids colon escaping across OSes
    sub_filter = f"subtitles={captions_srt.name}:force_style='{sub_style}'"

    if bgm_path and bgm_path.exists():
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(stitched_mp4),
            "-stream_loop",
            "-1",
            "-i",
            str(bgm_path),
            "-filter_complex",
            f"[0:v]{sub_filter}[vout];"
            f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[vo_main][vo_sc];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={BGM_VOLUME:.2f}[bgm_raw];"
            f"[bgm_raw][vo_sc]sidechaincompress=threshold=0.02:ratio=6:attack=25:release=350[bgm_ducked];"
            f"[vo_main][bgm_ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[a_mixed];"
            f"[a_mixed]afade=t=out:st={fade_start:.3f}:d={fade_dur:.3f}[aout]",
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(stitched_mp4),
            "-vf",
            sub_filter,
            "-af",
            f"afade=t=out:st={fade_start:.3f}:d={fade_dur:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]

    subprocess.run(cmd, cwd=str(ROOT_DIR), check=True)


def pick_thumbnail_words(title: str) -> str:
    """Pick 3-4 punchy bold headline words from the documentary title."""
    stop_words = {"the", "a", "an", "of", "in", "on", "to", "for", "and", "or", "with", "at"}
    tokens = re.findall(r"[A-Za-z0-9$%'-]+", title)
    chosen = [tok for tok in tokens if tok.lower() not in stop_words]
    if len(chosen) < 3:
        chosen = tokens
    picked = chosen[:4] if len(chosen) >= 4 else chosen[:3]
    return " ".join(picked).upper() or "UNTOLD STORY"


def load_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = find_bold_font_path()
    if font_path:
        return ImageFont.truetype(font_path, size=size)
    return ImageFont.load_default()


def select_highest_drama_image(candidates: list[tuple[Path, str, str]]) -> Path:
    """Pick the most dramatic 1280x720 scene image using contrast stddev + dialogue/SFX weight."""
    best_path = candidates[0][0]
    best_score = -1.0
    for img_path, speaker, sfx_tag in candidates:
        if not img_path.exists():
            continue
        try:
            with Image.open(img_path) as im:
                gray = im.convert("L")
                stddev = float(ImageStat.Stat(gray).stddev[0])
        except Exception:
            stddev = 0.0
        bonus = 0.0
        if speaker == "god":
            bonus += 12.0
        if sfx_tag != "none":
            bonus += 8.0
        score = stddev + bonus
        if score > best_score:
            best_score = score
            best_path = img_path
    return best_path


def generate_thumbnail_from_image(source_image: Path, hook_text: str, out_jpg: Path) -> Path:
    """Create a 1280x720 high-CTR thumbnail with dark left gradient and 3-word gold/white bold hook."""
    base = Image.open(source_image).convert("RGBA").resize((VIDEO_WIDTH, VIDEO_HEIGHT))
    overlay = Image.new("RGBA", (VIDEO_WIDTH, VIDEO_HEIGHT), (0, 0, 0, 0))
    grad_draw = ImageDraw.Draw(overlay)

    # Smooth dark left gradient covering ~74% width for punchy gold/white text contrast
    gradient_end = int(VIDEO_WIDTH * 0.74)
    for x in range(gradient_end):
        ratio = 1.0 - (x / gradient_end)
        alpha = int(235 * (ratio ** 1.3))
        grad_draw.line([(x, 0), (x, VIDEO_HEIGHT)], fill=(8, 10, 16, alpha))

    composed = Image.alpha_composite(base, overlay)
    draw = ImageDraw.Draw(composed)

    words = format_thumbnail_hook(hook_text, hook_text).split()
    if len(words) == 4:
        lines = [" ".join(words[:2]), " ".join(words[2:])]
    elif len(words) == 3:
        lines = [" ".join(words[:2]), words[2]]
    elif len(words) == 2:
        lines = [words[0], words[1]]
    else:
        lines = [" ".join(words)]
    line_colors = [(255, 215, 0, 255), (255, 255, 255, 255)]  # Gold then crisp white

    start_x = 68
    max_text_width = int(VIDEO_WIDTH * 0.68) - start_x
    font_size = 118
    font = load_bold_font(font_size)
    while font_size > 52:
        widest = max(draw.textbbox((0, 0), line, font=font)[2] for line in lines)
        if widest <= max_text_width:
            break
        font_size -= 6
        font = load_bold_font(font_size)

    line_height = int(round(font_size * 1.18))
    total_text_h = len(lines) * line_height
    start_y = (VIDEO_HEIGHT - total_text_h) // 2

    # Subtle gold accent bar above hook
    draw.rectangle([start_x, start_y - 34, start_x + 120, start_y - 22], fill=(255, 215, 0, 255))

    for i, line in enumerate(lines):
        y = start_y + i * line_height
        color = line_colors[i % len(line_colors)]
        draw.text((start_x + 5, y + 6), line, font=font, fill=(0, 0, 0, 225))
        draw.text((start_x, y), line, font=font, fill=color)

    composed.convert("RGB").save(out_jpg, format="JPEG", quality=93)
    return out_jpg


def build_description_with_chapters(
    base_description: str,
    chapter_timestamps: list[tuple[str, str]],
) -> str:
    chapter_lines = [f"{stamp} {title}" for stamp, title in chapter_timestamps]
    return f"{base_description.strip()}\n\nChapters:\n" + "\n".join(chapter_lines)


def _refresh_youtube_credentials(creds: Credentials) -> None:
    """Refresh YouTube OAuth credentials with clear diagnostics without exposing secrets."""
    client_prefix = (creds.client_id or "")[:10]
    if not creds.refresh_token:
        raise RuntimeError("YouTube credentials are invalid and missing refresh_token.")
    print(f"Refreshing YouTube OAuth token for client_id={client_prefix}...")
    try:
        creds.refresh(Request())
    except Exception as exc:
        if "invalid_client" in str(exc).lower():
            print(
                f"ERROR: Google rejected OAuth client_id={client_prefix}... as 'invalid_client' "
                "(not found or deleted). Check that: "
                "(1) GitHub Secret YOUTUBE_TOKEN_JSON matches your latest flat token.json, and "
                "(2) that Desktop app OAuth client is still active in Google Cloud Console "
                "(APIs & Services -> Credentials). If deleted, create a new Desktop app client, "
                "regenerate token.json once, and update YOUTUBE_TOKEN_JSON."
            )
        raise
    print("YouTube OAuth token refreshed successfully.")


def load_youtube_credentials() -> Credentials:
    """Load YouTube OAuth Credentials directly from YOUTUBE_TOKEN_JSON env var with no fallback overrides."""
    raw_token_json = os.environ.get("YOUTUBE_TOKEN_JSON", "").strip()
    if not raw_token_json:
        raise RuntimeError(
            "YOUTUBE_TOKEN_JSON environment variable is missing. "
            "Set YOUTUBE_TOKEN_JSON in GitHub Actions Secrets."
        )

    try:
        token_info = json.loads(raw_token_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"YOUTUBE_TOKEN_JSON is not valid JSON: {exc}") from exc

    if not isinstance(token_info, dict):
        raise ValueError("YOUTUBE_TOKEN_JSON must be a JSON object.")

    if "installed" in token_info or "web" in token_info:
        raise ValueError(
            "YOUTUBE_TOKEN_JSON contains a nested client_secret ('installed'/'web') file instead of "
            "a flat authorized-user token.json with refresh_token."
        )

    # Clean accidental leading/trailing whitespace copied from mobile without altering credentials
    for field in ("token", "refresh_token", "token_uri", "client_id", "client_secret"):
        if field in token_info and isinstance(token_info[field], str):
            token_info[field] = token_info[field].strip()

    required_fields = ("refresh_token", "token_uri", "client_id", "client_secret")
    missing = [field for field in required_fields if not token_info.get(field)]
    if missing:
        raise ValueError(
            f"YOUTUBE_TOKEN_JSON is missing required OAuth refresh field(s): {', '.join(missing)}"
        )

    creds = Credentials.from_authorized_user_info(token_info, scopes=YOUTUBE_SCOPES)
    client_prefix = (creds.client_id or "")[:10]
    print(
        f"YouTube OAuth loaded from YOUTUBE_TOKEN_JSON: "
        f"client_id={client_prefix}..., has_refresh_token={bool(creds.refresh_token)}, "
        f"valid={creds.valid}, expired={creds.expired}"
    )

    if not creds.valid:
        _refresh_youtube_credentials(creds)

    return creds


def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy_status: str,
    thumbnail_path: Path | None = None,
    notify_subscribers: bool = False,
    creds: Credentials | None = None,
) -> str:
    if creds is None:
        creds = load_youtube_credentials()
    elif not creds.valid:
        _refresh_youtube_credentials(creds)
    safe_privacy = privacy_status if privacy_status in ALLOWED_PRIVACY else "private"
    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:20],
            "categoryId": "27",
        },
        "status": {
            "privacyStatus": safe_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        resumable=True,
        chunksize=8 * 1024 * 1024,
    )
    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        notifySubscribers=bool(notify_subscribers),
        media_body=media,
    )
    response = None
    while response is None:
        _, response = request.next_chunk()

    video_id = str(response.get("id") or "")
    if not video_id:
        raise RuntimeError("YouTube upload did not return a video ID.")

    if thumbnail_path and thumbnail_path.exists():
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg"),
            ).execute()
            print(f"Uploaded custom thumbnail for video {video_id}.")
        except Exception as exc:
            print(f"Warning: thumbnail upload failed ({exc}); video upload succeeded.")

    return video_id


def main() -> int:
    state = load_dashboard_state(STATE_FILE)
    videos_per_day = state["videos_per_day"]
    niche = state["niche"]
    visual_style = str(state.get("visual_style") or "")
    style_suffix = resolve_style_suffix(niche=niche, visual_style=visual_style)
    configured_voice = state["voice"]
    privacy_status = state["privacy_status"]
    notify_subscribers = bool(state.get("notify_subscribers", False))
    paired_cutaway_mode = bool(state.get("paired_cutaway_mode", True))
    topic_queue: list[str] = list(state["topic_queue"])

    notify_override = os.getenv("NOTIFY_SUBSCRIBERS_OVERRIDE", "").strip().lower()
    if notify_override in ("true", "1", "yes"):
        notify_subscribers = True
    elif notify_override in ("false", "0", "no"):
        notify_subscribers = False

    should_run, current_slot = is_slot_active_for_schedule(videos_per_day)
    print(
        f"Dashboard state loaded: videos_per_day={videos_per_day}, current_slot={current_slot}, "
        f"niche='{niche}', voice={configured_voice}, privacy_status={privacy_status}, "
        f"notify_subscribers={notify_subscribers}, paired_cutaway={paired_cutaway_mode}, "
        f"queued_topics={len(topic_queue)}"
    )

    if not should_run:
        print(
            f"Skipping run cleanly: current_slot={current_slot} > videos_per_day={videos_per_day}."
        )
        return 0

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    hf_tokens = load_hf_tokens()
    hf_i2v_model = os.getenv("HF_I2V_MODEL", "").strip() or DEFAULT_HF_I2V_MODEL
    i2v_enabled = is_hf_i2v_enabled(state) and bool(hf_tokens)
    if not STORY_FILE.exists() and not gemini_key:
        raise RuntimeError(
            "GEMINI_API_KEY secret is required for automatic daily story generation "
            "(or provide an optional story.json file)."
        )
    if not pixabay_key:
        print("Warning: PIXABAY_API_KEY not set — Pixabay image fallback disabled.")
    if i2v_enabled:
        print(
            f"Hugging Face I2V enabled: {len(hf_tokens)} rotating token(s) loaded "
            f"(model={hf_i2v_model})."
        )
    else:
        reason = "disabled by config" if hf_tokens else "no HF tokens configured"
        print(f"Hugging Face I2V skipped ({reason}); using FFmpeg 30fps zoompan.")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe must be installed and available on PATH.")

    print("Preflight check: verifying YouTube OAuth credentials before rendering...")
    yt_creds = load_youtube_credentials()

    past_titles = read_history(HISTORY_FILE)
    voice = resolve_video_narrator_voice(configured_voice, len(past_titles))
    topic_override = os.getenv("TOPIC_OVERRIDE", "").strip()
    queued_topic = topic_override or (topic_queue[0] if topic_queue else None)
    consumed_from_queue = bool(not topic_override and topic_queue)
    print(
        f"Loaded {len(past_titles)} previous titles from {HISTORY_FILE.name}; "
        f"selected narrator voice={voice}"
    )
    if topic_override:
        print(f"Using manual workflow_dispatch topic override: {topic_override}")
    elif queued_topic:
        print(f"Using queued topic from dashboard_state.json: {queued_topic}")

    if STORY_FILE.exists():
        print(f"Found optional manual override {STORY_FILE.name}; loading story from file...")
        script = load_story_from_file(STORY_FILE, style_suffix=style_suffix)
    else:
        active_model = os.getenv("GEMINI_MODEL", "").strip() or MODEL_NAME
        print(
            f"Auto-generating fresh {MIN_TOTAL_SCENES}-{MAX_TOTAL_SCENES}-scene '{niche}' story "
            f"via {active_model} (fallback: {FALLBACK_MODEL_NAME})..."
        )
        script = generate_documentary_script(
            api_key=gemini_key,
            past_titles=past_titles,
            queued_topic=queued_topic,
            niche=niche,
            visual_style=visual_style,
            paired_cutaway_mode=paired_cutaway_mode,
        )
    title = script["video_title"]
    total_scenes = sum(len(ch["scenes"]) for ch in script["chapters"])
    video_scenes_count = sum(
        1 for ch in script["chapters"] for s in ch["scenes"] if s.get("media_type") == "VIDEO"
    )
    image_scenes_count = total_scenes - video_scenes_count
    print(
        f"Story ready: {title} ({total_scenes} scenes: "
        f"{video_scenes_count} VIDEO / {image_scenes_count} IMAGE, "
        f"{len(script['characters'])} locked character(s))"
    )

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    used_pixabay_ids: set[int] = set()
    scene_mp4_files: list[Path] = []
    drama_candidates: list[tuple[Path, str, str]] = []
    chapter_timestamps: list[tuple[str, str]] = []
    all_cues: list[tuple[float, float, str]] = []
    elapsed_sec = 0.0
    scene_counter = 0

    try:
        for chapter in script["chapters"]:
            chapter_timestamps.append((format_timestamp(elapsed_sec), chapter["chapter_title"]))
            for scene in chapter["scenes"]:
                scene_counter += 1
                raw_audio_path = ensure_confined(WORK_DIR / f"raw_vo_{scene_counter:02d}.mp3", WORK_DIR)
                audio_path = ensure_confined(WORK_DIR / f"scene_{scene_counter:02d}.mp3", WORK_DIR)
                image_path = ensure_confined(WORK_DIR / f"scene_{scene_counter:02d}.jpg", WORK_DIR)
                rendered_path = ensure_confined(WORK_DIR / f"norm_{scene_counter:02d}.mp4", WORK_DIR)

                speaker = scene.get("speaker", "narrator")
                sfx_tag = scene.get("sfx", "none")
                profile = resolve_speaker_profile(speaker, narrator_voice_override=voice)
                print(
                    f"[{scene_counter}/{total_scenes}] Voiceover speaker={speaker} "
                    f"({profile['voice']}, rate={profile['rate']}, pitch={profile['pitch']}"
                    f"{', reverb=on' if profile['reverb'] else ''})..."
                )
                scene_srt = asyncio.run(
                    synthesize_audio_with_subtitles(
                        scene["narration"],
                        profile["voice"],
                        raw_audio_path,
                        rate=profile["rate"],
                        pitch=profile["pitch"],
                    )
                )
                if profile["reverb"]:
                    apply_divine_reverb(raw_audio_path, audio_path)
                else:
                    shutil.copyfile(raw_audio_path, audio_path)

                duration = probe_duration(audio_path)

                shifted = shift_srt_cues(scene_srt, elapsed_sec)
                if shifted:
                    all_cues.extend(shifted)
                else:
                    all_cues.append((elapsed_sec, elapsed_sec + duration, scene["narration"]))

                scene_seed = BASE_IMAGE_SEED + scene_counter
                print(f"[{scene_counter}/{total_scenes}] Generating AI scene image (seed={scene_seed})...")
                source = generate_scene_image(
                    prompt=scene["image_prompt"],
                    fallback_keyword=scene["visual_keyword"],
                    pixabay_key=pixabay_key,
                    out_jpg=image_path,
                    used_pixabay_ids=used_pixabay_ids,
                    seed=scene_seed,
                    style_suffix=style_suffix,
                )
                print(f"[{scene_counter}/{total_scenes}] Image ready via {source}.")

                raw_clip_for_render: Path = image_path
                used_i2v = False
                media_type = str(scene.get("media_type") or "IMAGE").upper()
                if i2v_enabled and media_type == "VIDEO":
                    candidate_i2v = ensure_confined(
                        WORK_DIR / f"scene_{scene_counter:02d}_i2v.mp4",
                        WORK_DIR,
                    )
                    motion_prompt = build_i2v_motion_prompt(
                        scene["image_prompt"],
                        scene["camera_motion"],
                        custom_motion_prompt=str(scene.get("video_motion_prompt") or ""),
                    )
                    print(
                        f"[{scene_counter}/{total_scenes}] media_type=VIDEO — converting scene image "
                        f"to video via Hugging Face I2V ({len(hf_tokens)} rotating token(s))..."
                    )
                    if animate_image_to_video_hf(
                        image_path=image_path,
                        motion_prompt=motion_prompt,
                        out_mp4=candidate_i2v,
                        tokens=hf_tokens,
                        model_id=hf_i2v_model,
                    ):
                        raw_clip_for_render = candidate_i2v
                        used_i2v = True
                elif media_type == "IMAGE":
                    print(
                        f"[{scene_counter}/{total_scenes}] media_type=IMAGE — using FFmpeg 30fps "
                        f"{scene['camera_motion']} (saving HF I2V quota)."
                    )

                exploded_image_path: Path | None = None
                exploded_prompt = str(scene.get("exploded_prompt") or "").strip()
                if not used_i2v and paired_cutaway_mode and exploded_prompt:
                    candidate_exploded = ensure_confined(
                        WORK_DIR / f"scene_{scene_counter:02d}_exploded.jpg",
                        WORK_DIR,
                    )
                    try:
                        exp_source = generate_scene_image(
                            prompt=exploded_prompt,
                            fallback_keyword=scene["visual_keyword"],
                            pixabay_key=pixabay_key,
                            out_jpg=candidate_exploded,
                            used_pixabay_ids=used_pixabay_ids,
                            seed=scene_seed,
                            style_suffix=style_suffix,
                        )
                        callout_pts = scene.get("callout_points") or []
                        if callout_pts:
                            apply_callout_pointers(candidate_exploded, callout_pts)
                        exploded_image_path = candidate_exploded
                        print(
                            f"[{scene_counter}/{total_scenes}] Paired exploded cutaway ready "
                            f"via {exp_source} (locked seed={scene_seed})."
                        )
                    except Exception as exp_exc:
                        print(
                            f"[{scene_counter}/{total_scenes}] Exploded cutaway skipped "
                            f"({exp_exc}); continuing with assembled frame."
                        )

                drama_candidates.append((exploded_image_path or image_path, speaker, sfx_tag))

                sfx_path = resolve_sfx_path(sfx_tag, SFX_DIR)
                if sfx_tag != "none":
                    print(
                        f"[{scene_counter}/{total_scenes}] SFX '{sfx_tag}': "
                        f"{'mixing ' + sfx_path.name if sfx_path else 'file missing in sfx/, skipping'}."
                    )

                tail_pad = XFADE_DURATION if scene_counter < total_scenes else 0.0
                intro_title = title if scene_counter == 1 else None
                render_mode_label = (
                    " (HF image-to-video clip)"
                    if used_i2v
                    else (" (paired cutaway dissolve)" if exploded_image_path else "")
                )
                print(
                    f"[{scene_counter}/{total_scenes}] Animating {VIDEO_WIDTH}x{VIDEO_HEIGHT} "
                    f"{VIDEO_FPS}fps {scene['camera_motion']}"
                    f"{render_mode_label} ({duration:.1f}s)..."
                )
                render_scene(
                    raw_clip_for_render,
                    audio_path,
                    rendered_path,
                    duration,
                    scene["camera_motion"],
                    tail_pad_sec=tail_pad,
                    sfx_path=sfx_path,
                    intro_title=intro_title,
                    secondary_image=None if used_i2v else exploded_image_path,
                )

                scene_mp4_files.append(rendered_path)
                elapsed_sec += duration

        print(f"Writing synchronized auto-captions to {CAPTIONS_FILE.name}...")
        write_srt_file(all_cues, CAPTIONS_FILE)

        stitched_raw = ensure_confined(WORK_DIR / "stitched_raw.mp4", WORK_DIR)
        print(f"Stitching {len(scene_mp4_files)} scenes with {XFADE_DURATION:.1f}s xfade dissolve...")
        stitch_scenes_with_xfade(scene_mp4_files, stitched_raw, fade_duration=XFADE_DURATION)

        thumb_source = select_highest_drama_image(drama_candidates)
        dedicated_thumb_prompt = strip_forbidden_prompt_words(str(script.get("thumbnail_prompt") or ""))
        if dedicated_thumb_prompt:
            dedicated_thumb_path = ensure_confined(WORK_DIR / "thumbnail_raw.jpg", WORK_DIR)
            try:
                thumb_origin = generate_scene_image(
                    prompt=f"{dedicated_thumb_prompt}{style_suffix}" if style_suffix.lstrip(", ").strip().lower() not in dedicated_thumb_prompt.lower() else dedicated_thumb_prompt,
                    fallback_keyword=normalize_keyword(title),
                    pixabay_key=pixabay_key,
                    out_jpg=dedicated_thumb_path,
                    used_pixabay_ids=used_pixabay_ids,
                    seed=BASE_IMAGE_SEED + 999,
                    style_suffix=style_suffix,
                )
                thumb_source = dedicated_thumb_path
                print(f"Dedicated thumbnail frame ready via {thumb_origin}.")
            except Exception as thumb_exc:
                print(
                    f"Dedicated thumbnail generation failed ({thumb_exc}); "
                    f"using highest-drama scene frame ({thumb_source.name})."
                )
        thumb_hook = script.get("thumbnail_hook") or pick_thumbnail_words(title)
        print(f"Generating high-CTR thumbnail.jpg from {thumb_source.name} with hook '{thumb_hook}'...")
        generate_thumbnail_from_image(thumb_source, thumb_hook, THUMBNAIL_FILE)

        bgm_path = ensure_bg_music(MUSIC_DIR, BGM_FILE, pixabay_key)
        print(
            f"Burning subtitles, applying ducking + {AUDIO_FADE_OUT_SEC:.0f}s fade-out, "
            f"& finalizing {FINAL_VIDEO.name} (bgm={'enabled' if bgm_path else 'skipped'})..."
        )
        finalize_video_with_captions_and_bgm(stitched_raw, CAPTIONS_FILE, bgm_path, FINAL_VIDEO)

        description = build_description_with_chapters(
            script["youtube_description"],
            chapter_timestamps,
        )

        print(
            f"Uploading final_video.mp4 to YouTube Data API v3 "
            f"(privacyStatus='{privacy_status}', notifySubscribers={notify_subscribers})..."
        )
        video_id = upload_to_youtube(
            video_path=FINAL_VIDEO,
            title=title,
            description=description,
            tags=script["tags"],
            privacy_status=privacy_status,
            thumbnail_path=THUMBNAIL_FILE,
            notify_subscribers=notify_subscribers,
            creds=yt_creds,
        )
        print(f"Uploaded video ({privacy_status}): https://www.youtube.com/watch?v={video_id}")

        append_history(HISTORY_FILE, title)
        print(f"Appended '{title}' to {HISTORY_FILE.name}")

        if consumed_from_queue and STATE_FILE.exists():
            state["topic_queue"] = topic_queue[1:]
            save_dashboard_state(STATE_FILE, state)
            print("Removed consumed topic from dashboard_state.json.")

        return 0
    finally:
        if WORK_DIR.exists():
            shutil.rmtree(WORK_DIR, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
