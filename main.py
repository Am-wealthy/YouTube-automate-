#!/usr/bin/env python3
"""Daily automated YouTube business/tech documentary generator and uploader."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import edge_tts
import requests
from google import genai
from google.auth.transport.requests import Request
from google.genai import errors, types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from PIL import Image, ImageDraw, ImageFont

MODEL_NAME = "gemini-3.5-flash-lite"
FALLBACK_MODEL_NAME = "gemini-2.5-flash"
GEMINI_MAX_RETRIES = 5
GEMINI_MIN_WAIT_SEC = 15
GEMINI_MAX_WAIT_SEC = 60
DEFAULT_TTS_VOICE = "en-US-ChristopherNeural"
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
ALLOWED_PRIVACY = {"private", "unlisted", "public"}

ROOT_DIR = Path.cwd().resolve()
HISTORY_FILE = ROOT_DIR / "history.txt"
STATE_FILE = ROOT_DIR / "dashboard_state.json"
TOKEN_FILE = ROOT_DIR / "token.json"
ASSETS_DIR = ROOT_DIR / "assets"
BGM_FILE = ASSETS_DIR / "bg_music.mp3"
WORK_DIR = ROOT_DIR / "work"
CAPTIONS_FILE = ROOT_DIR / "captions.srt"
THUMBNAIL_FILE = ROOT_DIR / "thumbnail.jpg"
FINAL_VIDEO = ROOT_DIR / "final_video.mp4"

VIDEO_WIDTH = 1280
VIDEO_HEIGHT = 720
VIDEO_FPS = 30
EXPECTED_CHAPTERS = 5
SCENES_PER_CHAPTER = 4
EXPECTED_TOTAL_SCENES = EXPECTED_CHAPTERS * SCENES_PER_CHAPTER
BGM_VOLUME = 0.08

DEFAULT_DASHBOARD_STATE: dict[str, Any] = {
    "videos_per_day": 1,
    "voice": DEFAULT_TTS_VOICE,
    "privacy_status": "private",
    "topic_queue": [],
}

# Active cron slots per videos_per_day setting
ACTIVE_CRON_SLOTS: dict[int, set[str]] = {
    1: {"0 13 * * *"},
    2: {"0 7 * * *", "0 19 * * *"},
    3: {"0 7 * * *", "0 13 * * *", "0 19 * * *"},
}

ACTIVE_UTC_HOURS: dict[int, set[int]] = {
    1: {13},
    2: {7, 19},
    3: {7, 13, 19},
}

SYSTEM_INSTRUCTION = """You are an elite YouTube documentary director specializing in engaging business and technology documentaries.
Create a compelling, deeply human, factually grounded 5-chapter documentary script with EXACTLY 20 scenes total (4 scenes per chapter).

Rules:
1. Open immediately with a high-stakes turning point, paradox, or mystery (never "Hello guys" or "Welcome back").
2. Use natural, conversational investigative narration — exactly 25 to 35 words per scene.
3. For every scene, provide a concrete 2-word horizontal landscape stock video search term in `visual_keyword` (for example: "server room", "stock market", "cargo ship", "city skyline"). Avoid abstract words.
4. Alternate `camera_motion` strictly between "zoom_in" and "zoom_out" across consecutive scenes.
5. Keep `video_title` compelling, high-curiosity, and under 65 characters.
6. Write a concise 2-sentence `youtube_description` with relevant business and technology keywords.
7. Output ONLY valid JSON matching the schema."""

SCRIPT_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": ["video_title", "youtube_description", "tags", "chapters"],
    "properties": {
        "video_title": {"type": "STRING"},
        "youtube_description": {"type": "STRING"},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "chapters": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "required": ["chapter_number", "chapter_title", "scenes"],
                "properties": {
                    "chapter_number": {"type": "INTEGER"},
                    "chapter_title": {"type": "STRING"},
                    "scenes": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "required": [
                                "scene_number",
                                "narration",
                                "visual_keyword",
                                "camera_motion",
                            ],
                            "properties": {
                                "scene_number": {"type": "INTEGER"},
                                "narration": {"type": "STRING"},
                                "visual_keyword": {"type": "STRING"},
                                "camera_motion": {
                                    "type": "STRING",
                                    "enum": ["zoom_in", "zoom_out"],
                                },
                            },
                        },
                    },
                },
            },
        },
    },
}


def ensure_confined(target: Path, base: Path) -> Path:
    resolved_target = target.resolve()
    resolved_base = base.resolve()
    if resolved_target != resolved_base and resolved_base not in resolved_target.parents:
        raise ValueError(f"Path escapes allowed directory: {resolved_target}")
    return resolved_target


def load_dashboard_state(state_path: Path) -> dict[str, Any]:
    state = {
        "videos_per_day": DEFAULT_DASHBOARD_STATE["videos_per_day"],
        "voice": DEFAULT_DASHBOARD_STATE["voice"],
        "privacy_status": DEFAULT_DASHBOARD_STATE["privacy_status"],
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
        vpd = int(raw.get("videos_per_day", 1))
        state["videos_per_day"] = max(1, min(3, vpd))
    except (TypeError, ValueError):
        state["videos_per_day"] = 1

    voice = str(raw.get("voice") or "").strip()
    if voice:
        state["voice"] = voice

    privacy = str(raw.get("privacy_status") or "private").strip().lower()
    if privacy in ALLOWED_PRIVACY:
        state["privacy_status"] = privacy

    queue_raw = raw.get("topic_queue")
    if isinstance(queue_raw, list):
        state["topic_queue"] = [str(item).strip() for item in queue_raw if str(item).strip()]

    return state


def save_dashboard_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def is_slot_active_for_schedule(videos_per_day: int) -> bool:
    event_name = os.getenv("GITHUB_EVENT_NAME", "").strip().lower()
    if event_name != "schedule":
        return True

    schedule_cron = os.getenv("GITHUB_SCHEDULE_CRON", "").strip()
    if schedule_cron:
        return schedule_cron in ACTIVE_CRON_SLOTS.get(videos_per_day, {"0 13 * * *"})

    utc_hour = datetime.now(timezone.utc).hour
    return utc_hour in ACTIVE_UTC_HOURS.get(videos_per_day, {13})


def read_history(history_path: Path) -> list[str]:
    if not history_path.exists():
        return []
    lines = history_path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip()]


def append_history(history_path: Path, title: str) -> None:
    existing = read_history(history_path)
    clean_title = " ".join(title.split())
    if clean_title and clean_title not in existing:
        existing.append(clean_title)
        history_path.write_text("\n".join(existing) + "\n", encoding="utf-8")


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


def normalize_script(raw: dict[str, Any]) -> dict[str, Any]:
    title = str(raw.get("video_title") or "").strip()
    if not title:
        raise ValueError("Generated script is missing video_title.")
    title = title[:65].strip()

    chapters_raw = raw.get("chapters") or []
    if len(chapters_raw) != EXPECTED_CHAPTERS:
        raise ValueError(f"Expected {EXPECTED_CHAPTERS} chapters, got {len(chapters_raw)}.")

    global_idx = 0
    chapters: list[dict[str, Any]] = []
    for c_idx, ch in enumerate(chapters_raw, start=1):
        scenes_raw = ch.get("scenes") or []
        if len(scenes_raw) != SCENES_PER_CHAPTER:
            raise ValueError(
                f"Chapter {c_idx} must have exactly {SCENES_PER_CHAPTER} scenes, got {len(scenes_raw)}."
            )
        scenes: list[dict[str, Any]] = []
        for s_idx, sc in enumerate(scenes_raw, start=1):
            narration = str(sc.get("narration") or "").strip()
            if not narration:
                raise ValueError(f"Chapter {c_idx} scene {s_idx} has empty narration.")
            motion = "zoom_in" if global_idx % 2 == 0 else "zoom_out"
            global_idx += 1
            scenes.append(
                {
                    "scene_number": s_idx,
                    "narration": narration,
                    "visual_keyword": normalize_keyword(str(sc.get("visual_keyword") or "")),
                    "camera_motion": motion,
                }
            )
        chapters.append(
            {
                "chapter_number": c_idx,
                "chapter_title": str(ch.get("chapter_title") or f"Chapter {c_idx}").strip(),
                "scenes": scenes,
            }
        )

    if global_idx != EXPECTED_TOTAL_SCENES:
        raise ValueError(f"Expected {EXPECTED_TOTAL_SCENES} scenes total, got {global_idx}.")

    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()][:15]
    return {
        "video_title": title,
        "youtube_description": str(raw.get("youtube_description") or "").strip(),
        "tags": tags,
        "chapters": chapters,
    }


def generate_content_with_retry(
    client: genai.Client,
    contents: str,
    config: types.GenerateContentConfig,
    primary_model: str = MODEL_NAME,
    fallback_model: str = FALLBACK_MODEL_NAME,
    max_retries: int = GEMINI_MAX_RETRIES,
) -> Any:
    """Call Gemini generate_content with retries on ServerError and automatic model fallback."""
    models_to_try = [primary_model]
    if fallback_model and fallback_model != primary_model:
        models_to_try.append(fallback_model)

    last_error: Exception | None = None
    for model_idx, model in enumerate(models_to_try):
        for retry_idx in range(max_retries + 1):
            try:
                return client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
            except errors.ServerError as exc:
                last_error = exc
                if retry_idx < max_retries:
                    wait_sec = min(
                        GEMINI_MAX_WAIT_SEC,
                        max(GEMINI_MIN_WAIT_SEC, GEMINI_MIN_WAIT_SEC * (2**retry_idx)),
                    )
                    print(
                        f"Gemini ServerError on {model} "
                        f"(attempt {retry_idx + 1}/{max_retries + 1}): {exc}. "
                        f"Retrying in {wait_sec}s..."
                    )
                    time.sleep(wait_sec)
                else:
                    print(
                        f"Gemini {model} remained overloaded after {max_retries} retries "
                        f"({exc})."
                    )

        if model_idx + 1 < len(models_to_try):
            print(f"Falling back to {models_to_try[model_idx + 1]}...")

    if last_error is not None:
        raise last_error
    raise RuntimeError("Gemini generate_content failed without returning a response.")


def generate_documentary_script(
    api_key: str,
    past_titles: list[str],
    queued_topic: str | None = None,
) -> dict[str, Any]:
    client = genai.Client(api_key=api_key)
    past_titles_block = (
        "\n".join(f"- {title}" for title in past_titles) if past_titles else "None yet."
    )
    topic_instruction = (
        f"Build today's documentary around this queued topic: '{queued_topic}'."
        if queued_topic
        else "Invent a fresh, high-curiosity business and technology documentary topic."
    )
    prompt = (
        f"{topic_instruction} Generate the complete 5-chapter JSON script with EXACTLY 20 scenes "
        "(4 scenes per chapter, 25-35 words per scene narration, concrete 2-word visual_keyword, "
        "alternating zoom_in/zoom_out camera_motion).\n\n"
        "IMPORTANT: Do NOT repeat or overlap with any of these previously published video titles:\n"
        f"{past_titles_block}"
    )

    response = generate_content_with_retry(
        client=client,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=SCRIPT_SCHEMA,
        ),
    )

    raw_text = (response.text or "").strip()
    if not raw_text:
        raise RuntimeError("Gemini returned an empty response.")
    return normalize_script(json.loads(raw_text))


async def synthesize_audio_with_subtitles(text: str, voice: str, out_mp3: Path) -> str:
    """Generate Edge-TTS MP3 audio and capture SRT cues via edge_tts.SubMaker()."""
    communicator = edge_tts.Communicate(text=text, voice=voice)
    submaker = edge_tts.SubMaker()

    with out_mp3.open("wb") as audio_fh:
        async for chunk in communicator.stream():
            chunk_type = chunk.get("type")
            if chunk_type == "audio":
                audio_fh.write(chunk["data"])
            elif chunk_type in ("WordBoundary", "SentenceBoundary"):
                if hasattr(submaker, "feed"):
                    submaker.feed(chunk)
                elif hasattr(submaker, "create_sub"):
                    submaker.create_sub((chunk["offset"], chunk["duration"]), chunk["text"])

    if hasattr(submaker, "get_srt"):
        return str(submaker.get_srt())
    if hasattr(submaker, "generate_subs"):
        return str(submaker.generate_subs())
    return ""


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


def download_pixabay_clip(keyword: str, api_key: str, out_mp4: Path, used_ids: set[int]) -> None:
    clean = normalize_keyword(keyword)
    queries = [clean]
    first_word = clean.split()[0]
    if first_word not in queries:
        queries.append(first_word)
    for fallback in ("city skyline", "technology"):
        if fallback not in queries:
            queries.append(fallback)

    chosen: tuple[int, str] | None = None
    for query in queries:
        params = {
            "key": api_key,
            "q": query,
            "video_type": "film",
            "per_page": 15,
            "safesearch": "true",
        }
        resp = requests.get("https://pixabay.com/api/videos/", params=params, timeout=30)
        resp.raise_for_status()
        hits = resp.json().get("hits") or []
        chosen = select_horizontal_pixabay_url(hits, used_ids)
        if chosen is not None:
            break

    if chosen is None:
        raise RuntimeError(f"No horizontal Pixabay clip found for keyword '{keyword}'.")

    vid_id, download_url = chosen
    used_ids.add(vid_id)
    with requests.get(download_url, stream=True, timeout=60) as dl:
        dl.raise_for_status()
        with out_mp4.open("wb") as fh:
            for chunk in dl.iter_content(chunk_size=1024 * 256):
                if chunk:
                    fh.write(chunk)


def ensure_bg_music(bgm_path: Path, pixabay_key: str) -> Path | None:
    """Use assets/bg_music.mp3 if present; attempt a safe Pixabay fetch, or skip gracefully."""
    if bgm_path.exists() and bgm_path.stat().st_size > 1024:
        return bgm_path

    try:
        bgm_path.parent.mkdir(parents=True, exist_ok=True)
        resp = requests.get(
            "https://pixabay.com/api/audio/",
            params={"key": pixabay_key, "q": "ambient documentary", "per_page": 3},
            timeout=15,
        )
        if resp.status_code == 200:
            hits = resp.json().get("hits") or []
            for hit in hits:
                audio_url = hit.get("audio") or hit.get("url")
                if isinstance(audio_url, str) and audio_url.startswith(("http://", "https://")) and audio_url.lower().endswith(".mp3"):
                    with requests.get(audio_url, stream=True, timeout=30) as dl:
                        if dl.status_code == 200:
                            with bgm_path.open("wb") as fh:
                                for chunk in dl.iter_content(chunk_size=65536):
                                    if chunk:
                                        fh.write(chunk)
                            if bgm_path.stat().st_size > 1024:
                                print(f"Downloaded ambient background track to {bgm_path}")
                                return bgm_path
    except Exception as exc:
        print(f"Background music unavailable ({exc}); continuing with narration only.")

    if bgm_path.exists() and bgm_path.stat().st_size <= 1024:
        bgm_path.unlink(missing_ok=True)
    print("No assets/bg_music.mp3 found — skipping background music mix gracefully.")
    return None


def build_zoompan_filter(camera_motion: str, duration_sec: float) -> str:
    frames = max(VIDEO_FPS, int(round(duration_sec * VIDEO_FPS)))
    if camera_motion == "zoom_out":
        return (
            f"scale=2560:1440:force_original_aspect_ratio=increase,"
            f"crop=2560:1440,"
            f"zoompan=z='if(eq(on,1),1.16,max(1.0,zoom-0.0012))':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps={VIDEO_FPS}"
        )
    return (
        f"scale=2560:1440:force_original_aspect_ratio=increase,"
        f"crop=2560:1440,"
        f"zoompan=z='min(zoom+0.0012,1.16)':"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={frames}:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps={VIDEO_FPS}"
    )


def render_scene(
    raw_clip: Path,
    audio_file: Path,
    out_mp4: Path,
    duration_sec: float,
    camera_motion: str,
) -> None:
    vf = build_zoompan_filter(camera_motion, duration_sec)
    cmd = [
        "ffmpeg",
        "-y",
        "-stream_loop",
        "-1",
        "-i",
        str(raw_clip),
        "-i",
        str(audio_file),
        "-t",
        f"{duration_sec:.3f}",
        "-vf",
        vf,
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
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def stitch_scenes(scene_files: list[Path], out_mp4: Path, work_dir: Path) -> None:
    concat_file = ensure_confined(work_dir / "concat_list.txt", work_dir)
    lines = []
    for path in scene_files:
        safe_path = str(path.resolve()).replace("'", "'\\''")
        lines.append(f"file '{safe_path}'")
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_file),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def finalize_video_with_captions_and_bgm(
    stitched_mp4: Path,
    captions_srt: Path,
    bgm_path: Path | None,
    out_mp4: Path,
) -> None:
    """Burn clean white/black-outline subtitles and optionally mix looping ambient BGM."""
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
            f"[1:a]volume={BGM_VOLUME:.2f}[bgm];"
            f"[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]",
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
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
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
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def generate_thumbnail(scene1_mp4: Path, scene1_duration: float, title: str, out_jpg: Path) -> Path:
    """Extract a clean 1280x720 frame from Scene 1, apply dark left gradient and bold title words."""
    frame_path = ensure_confined(WORK_DIR / "thumb_frame.jpg", WORK_DIR)
    seek_time = min(1.5, max(0.2, scene1_duration / 2.0))
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{seek_time:.2f}",
        "-i",
        str(scene1_mp4),
        "-frames:v",
        "1",
        "-vf",
        f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT}",
        "-q:v",
        "2",
        str(frame_path),
    ]
    subprocess.run(cmd, check=True)

    base = Image.open(frame_path).convert("RGBA").resize((VIDEO_WIDTH, VIDEO_HEIGHT))
    overlay = Image.new("RGBA", (VIDEO_WIDTH, VIDEO_HEIGHT), (0, 0, 0, 0))
    grad_draw = ImageDraw.Draw(overlay)

    # Smooth dark left gradient covering ~72% width for crisp thumbnail legibility
    gradient_end = int(VIDEO_WIDTH * 0.72)
    for x in range(gradient_end):
        ratio = 1.0 - (x / gradient_end)
        alpha = int(225 * (ratio ** 1.35))
        grad_draw.line([(x, 0), (x, VIDEO_HEIGHT)], fill=(8, 12, 20, alpha))

    composed = Image.alpha_composite(base, overlay)
    draw = ImageDraw.Draw(composed)

    words = pick_thumbnail_words(title).split()
    lines: list[str] = []
    if len(words) <= 2:
        lines = [" ".join(words)]
    elif len(words) == 3:
        lines = [" ".join(words[:2]), words[2]]
    else:
        lines = [" ".join(words[:2]), " ".join(words[2:4])]

    start_x = 68
    max_text_width = int(VIDEO_WIDTH * 0.68) - start_x
    font_size = 104
    font = load_bold_font(font_size)
    while font_size > 48:
        widest = max(draw.textbbox((0, 0), line, font=font)[2] for line in lines)
        if widest <= max_text_width:
            break
        font_size -= 6
        font = load_bold_font(font_size)

    line_height = int(round(font_size * 1.18))
    total_text_h = len(lines) * line_height
    start_y = (VIDEO_HEIGHT - total_text_h) // 2

    # Subtle accent bar above headline
    draw.rectangle([start_x, start_y - 34, start_x + 112, start_y - 22], fill=(220, 38, 38, 255))

    for i, line in enumerate(lines):
        y = start_y + i * line_height
        # Drop shadow + crisp white bold headline
        draw.text((start_x + 4, y + 5), line, font=font, fill=(0, 0, 0, 210))
        draw.text((start_x, y), line, font=font, fill=(255, 255, 255, 255))

    composed.convert("RGB").save(out_jpg, format="JPEG", quality=92)
    return out_jpg


def build_description_with_chapters(
    base_description: str,
    chapter_timestamps: list[tuple[str, str]],
) -> str:
    chapter_lines = [f"{stamp} {title}" for stamp, title in chapter_timestamps]
    return f"{base_description.strip()}\n\nChapters:\n" + "\n".join(chapter_lines)


def upload_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy_status: str,
    thumbnail_path: Path | None = None,
) -> str:
    if not TOKEN_FILE.exists():
        raise FileNotFoundError("token.json is missing. Provide YOUTUBE_TOKEN_JSON secret.")

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), scopes=YOUTUBE_SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            raise RuntimeError("YouTube credentials in token.json are invalid or expired.")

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
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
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
    voice = state["voice"]
    privacy_status = state["privacy_status"]
    topic_queue: list[str] = list(state["topic_queue"])

    print(
        f"Dashboard state loaded: videos_per_day={videos_per_day}, voice={voice}, "
        f"privacy_status={privacy_status}, queued_topics={len(topic_queue)}"
    )

    if not is_slot_active_for_schedule(videos_per_day):
        print(
            f"Skipping run: current scheduled slot is inactive for videos_per_day={videos_per_day}."
        )
        return 0

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required.")
    if not pixabay_key:
        raise RuntimeError("PIXABAY_API_KEY environment variable is required.")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe must be installed and available on PATH.")

    past_titles = read_history(HISTORY_FILE)
    queued_topic = topic_queue[0] if topic_queue else None
    print(f"Loaded {len(past_titles)} previous titles from history.txt")
    if queued_topic:
        print(f"Using queued topic from dashboard_state.json: {queued_topic}")

    print(f"Generating 5-chapter (20-scene) documentary script via {MODEL_NAME}...")
    script = generate_documentary_script(
        api_key=gemini_key,
        past_titles=past_titles,
        queued_topic=queued_topic,
    )
    title = script["video_title"]
    print(f"Generated title: {title}")

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    used_pixabay_ids: set[int] = set()
    scene_mp4_files: list[Path] = []
    chapter_timestamps: list[tuple[str, str]] = []
    all_cues: list[tuple[float, float, str]] = []
    elapsed_sec = 0.0
    scene1_duration = 5.0
    scene_counter = 0

    try:
        for chapter in script["chapters"]:
            chapter_timestamps.append((format_timestamp(elapsed_sec), chapter["chapter_title"]))
            for scene in chapter["scenes"]:
                scene_counter += 1
                audio_path = ensure_confined(WORK_DIR / f"scene_{scene_counter:02d}.mp3", WORK_DIR)
                raw_clip_path = ensure_confined(WORK_DIR / f"raw_{scene_counter:02d}.mp4", WORK_DIR)
                rendered_path = ensure_confined(WORK_DIR / f"norm_{scene_counter:02d}.mp4", WORK_DIR)

                print(f"[{scene_counter}/{EXPECTED_TOTAL_SCENES}] Generating voiceover + cues ({voice})...")
                scene_srt = asyncio.run(
                    synthesize_audio_with_subtitles(scene["narration"], voice, audio_path)
                )
                duration = probe_duration(audio_path)
                if scene_counter == 1:
                    scene1_duration = duration

                shifted = shift_srt_cues(scene_srt, elapsed_sec)
                if shifted:
                    all_cues.extend(shifted)
                else:
                    all_cues.append((elapsed_sec, elapsed_sec + duration, scene["narration"]))

                print(
                    f"[{scene_counter}/{EXPECTED_TOTAL_SCENES}] Downloading Pixabay clip "
                    f"for '{scene['visual_keyword']}'..."
                )
                download_pixabay_clip(scene["visual_keyword"], pixabay_key, raw_clip_path, used_pixabay_ids)

                print(
                    f"[{scene_counter}/{EXPECTED_TOTAL_SCENES}] Rendering {VIDEO_WIDTH}x{VIDEO_HEIGHT} "
                    f"{scene['camera_motion']} ({duration:.1f}s)..."
                )
                render_scene(raw_clip_path, audio_path, rendered_path, duration, scene["camera_motion"])

                scene_mp4_files.append(rendered_path)
                elapsed_sec += duration

        print(f"Writing synchronized auto-captions to {CAPTIONS_FILE.name}...")
        write_srt_file(all_cues, CAPTIONS_FILE)

        stitched_raw = ensure_confined(WORK_DIR / "stitched_raw.mp4", WORK_DIR)
        print(f"Stitching {len(scene_mp4_files)} scenes...")
        stitch_scenes(scene_mp4_files, stitched_raw, WORK_DIR)

        print("Generating automated thumbnail.jpg from Scene 1...")
        generate_thumbnail(scene_mp4_files[0], scene1_duration, title, THUMBNAIL_FILE)

        bgm_path = ensure_bg_music(BGM_FILE, pixabay_key)
        print(f"Burning subtitles & finalizing {FINAL_VIDEO.name} (bgm={'enabled' if bgm_path else 'skipped'})...")
        finalize_video_with_captions_and_bgm(stitched_raw, CAPTIONS_FILE, bgm_path, FINAL_VIDEO)

        description = build_description_with_chapters(
            script["youtube_description"],
            chapter_timestamps,
        )

        print(f"Uploading final_video.mp4 to YouTube Data API v3 (privacyStatus='{privacy_status}')...")
        video_id = upload_to_youtube(
            video_path=FINAL_VIDEO,
            title=title,
            description=description,
            tags=script["tags"],
            privacy_status=privacy_status,
            thumbnail_path=THUMBNAIL_FILE,
        )
        print(f"Uploaded video ({privacy_status}): https://www.youtube.com/watch?v={video_id}")

        append_history(HISTORY_FILE, title)
        print(f"Appended '{title}' to history.txt")

        if queued_topic and STATE_FILE.exists():
            state["topic_queue"] = topic_queue[1:]
            save_dashboard_state(STATE_FILE, state)
            print("Removed consumed topic from dashboard_state.json.")

        return 0
    finally:
        if WORK_DIR.exists():
            shutil.rmtree(WORK_DIR, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
