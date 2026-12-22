#!/usr/bin/env python3
"""Daily automated YouTube business/tech documentary generator and private uploader."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import edge_tts
import requests
from google import genai
from google.auth.transport.requests import Request
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

MODEL_NAME = "gemini-3.5-flash-lite"
TTS_VOICE = "en-US-ChristopherNeural"
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

ROOT_DIR = Path.cwd().resolve()
HISTORY_FILE = ROOT_DIR / "history.txt"
TOKEN_FILE = ROOT_DIR / "token.json"
WORK_DIR = ROOT_DIR / "work"
FINAL_VIDEO = ROOT_DIR / "final_video.mp4"

VIDEO_WIDTH = 1280
VIDEO_HEIGHT = 720
VIDEO_FPS = 30
EXPECTED_CHAPTERS = 5
SCENES_PER_CHAPTER = 4
EXPECTED_TOTAL_SCENES = EXPECTED_CHAPTERS * SCENES_PER_CHAPTER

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


def generate_documentary_script(api_key: str, past_titles: list[str]) -> dict[str, Any]:
    client = genai.Client(api_key=api_key)
    past_titles_block = (
        "\n".join(f"- {title}" for title in past_titles) if past_titles else "None yet."
    )
    prompt = (
        "Invent a fresh, high-curiosity business and technology documentary topic and generate "
        "the complete 5-chapter JSON script with EXACTLY 20 scenes (4 scenes per chapter, "
        "25-35 words per scene narration, concrete 2-word visual_keyword, alternating "
        "zoom_in/zoom_out camera_motion).\n\n"
        "IMPORTANT: Do NOT repeat or overlap with any of these previously published video titles:\n"
        f"{past_titles_block}"
    )

    response = client.models.generate_content(
        model=MODEL_NAME,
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


async def synthesize_audio(text: str, out_mp3: Path) -> None:
    communicator = edge_tts.Communicate(text=text, voice=TTS_VOICE)
    await communicator.save(str(out_mp3))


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


def build_description_with_chapters(
    base_description: str,
    chapter_timestamps: list[tuple[str, str]],
) -> str:
    chapter_lines = [f"{stamp} {title}" for stamp, title in chapter_timestamps]
    return f"{base_description.strip()}\n\nChapters:\n" + "\n".join(chapter_lines)


def upload_to_youtube_private(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
) -> str:
    if not TOKEN_FILE.exists():
        raise FileNotFoundError("token.json is missing. Provide YOUTUBE_TOKEN_JSON secret.")

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), scopes=YOUTUBE_SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            raise RuntimeError("YouTube credentials in token.json are invalid or expired.")

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:20],
            "categoryId": "27",
        },
        "status": {
            "privacyStatus": "private",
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
    return video_id


def main() -> int:
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required.")
    if not pixabay_key:
        raise RuntimeError("PIXABAY_API_KEY environment variable is required.")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe must be installed and available on PATH.")

    past_titles = read_history(HISTORY_FILE)
    print(f"Loaded {len(past_titles)} previous titles from history.txt")

    print(f"Generating 5-chapter (20-scene) documentary script via {MODEL_NAME}...")
    script = generate_documentary_script(api_key=gemini_key, past_titles=past_titles)
    title = script["video_title"]
    print(f"Generated title: {title}")

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    used_pixabay_ids: set[int] = set()
    scene_mp4_files: list[Path] = []
    chapter_timestamps: list[tuple[str, str]] = []
    elapsed_sec = 0.0
    scene_counter = 0

    try:
        for chapter in script["chapters"]:
            chapter_timestamps.append((format_timestamp(elapsed_sec), chapter["chapter_title"]))
            for scene in chapter["scenes"]:
                scene_counter += 1
                audio_path = ensure_confined(WORK_DIR / f"scene_{scene_counter:02d}.mp3", WORK_DIR)
                raw_clip_path = ensure_confined(WORK_DIR / f"raw_{scene_counter:02d}.mp4", WORK_DIR)
                rendered_path = ensure_confined(WORK_DIR / f"norm_{scene_counter:02d}.mp4", WORK_DIR)

                print(f"[{scene_counter}/{EXPECTED_TOTAL_SCENES}] Generating voiceover ({TTS_VOICE})...")
                asyncio.run(synthesize_audio(scene["narration"], audio_path))
                duration = probe_duration(audio_path)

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

        print(f"Stitching {len(scene_mp4_files)} scenes into {FINAL_VIDEO.name}...")
        stitch_scenes(scene_mp4_files, FINAL_VIDEO, WORK_DIR)

        description = build_description_with_chapters(
            script["youtube_description"],
            chapter_timestamps,
        )

        print("Uploading final_video.mp4 to YouTube Data API v3 (privacyStatus='private')...")
        video_id = upload_to_youtube_private(
            video_path=FINAL_VIDEO,
            title=title,
            description=description,
            tags=script["tags"],
        )
        print(f"Uploaded private video: https://www.youtube.com/watch?v={video_id}")

        append_history(HISTORY_FILE, title)
        print(f"Appended '{title}' to history.txt")
        return 0
    finally:
        if WORK_DIR.exists():
            shutil.rmtree(WORK_DIR, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
