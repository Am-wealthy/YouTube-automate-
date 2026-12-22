#!/usr/bin/env python3
"""
DocuStream Studio — Production Python/FFmpeg Long-Form Rendering Pipeline.

Consumes the exact documentary JSON schema:
  video_title, youtube_description, tags,
  chapters[].{ chapter_number, chapter_title,
    scenes[].{ scene_number, narration, visual_keyword, camera_motion, transition }
  }

Stages:
1. Edge-TTS natural voiceover synthesis per scene (+ exact duration probing via ffprobe).
2. Pexels Videos API download for matching 16:9 HD landscape clips (2-word visual_keyword).
3. FFmpeg per-scene normalization (1920x1080 @ 30fps) with alternating zoom_in/zoom_out motion.
4. FFmpeg xfade transition stitching (fade, dissolve, wipeleft, smoothup) + low-volume BGM mix.
5. Exact clickable YouTube chapter timestamp calculation (compensating for xfade overlaps).
6. Resumable YouTube Data API v3 upload with privacyStatus='private' for policy review.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv() -> None:
        return None

ALLOWED_MOTIONS = {"zoom_in", "zoom_out"}
ALLOWED_TRANSITIONS = {"fade", "dissolve", "wipeleft", "smoothup"}
FPS = 30
WIDTH = 1920
HEIGHT = 1080
WORDS_PER_SECOND = 3.0


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours = total // 3600
    minutes = (total % 3600) // 60
    secs = total % 60
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def estimate_duration_from_narration(narration: str) -> float:
    words = len(narration.strip().split()) if narration.strip() else 0
    if words == 0:
        return 8.0
    return float(max(6, min(20, round(words / WORDS_PER_SECOND))))


def build_chapter_timestamps(
    chapters: list[dict[str, Any]],
    scene_durations: list[list[float]],
    xfade_sec: float,
) -> list[dict[str, Any]]:
    """Compute exact YouTube clickable timestamps accounting for overlapping xfade durations."""
    cursor = 0.0
    timeline: list[dict[str, Any]] = []
    seen_first_scene = False

    for ch_idx, chapter in enumerate(chapters):
        timeline.append(
            {
                "chapter_number": chapter.get("chapter_number", ch_idx + 1),
                "chapter_title": str(chapter.get("chapter_title", f"Chapter {ch_idx + 1}")).strip(),
                "startSeconds": round(cursor, 2),
                "timestamp": format_timestamp(cursor),
            }
        )
        for dur in scene_durations[ch_idx]:
            safe_dur = max(1.0, float(dur))
            if seen_first_scene:
                cursor += max(0.5, safe_dur - xfade_sec)
            else:
                cursor += safe_dur
                seen_first_scene = True

    return timeline


def build_youtube_description(
    script: dict[str, Any],
    chapters_timeline: list[dict[str, Any]],
) -> str:
    base_desc = str(script.get("youtube_description", "")).strip()
    chapter_lines = [f"{item['timestamp']} {item['chapter_title']}" for item in chapters_timeline]
    chapters_block = "Chapters:\n" + "\n".join(chapter_lines)
    return f"{base_desc}\n\n{chapters_block}".strip()


def zoompan_filter_for(camera_motion: str, duration_sec: float) -> str:
    frames = max(FPS, int(round(duration_sec * FPS)))
    motion = camera_motion if camera_motion in ALLOWED_MOTIONS else "zoom_in"

    if motion == "zoom_in":
        return (
            f"scale=3840:2160:force_original_aspect_ratio=increase,"
            f"crop=3840:2160,"
            f"zoompan=z='min(zoom+0.0012,1.16)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS}"
        )
    return (
        f"scale=3840:2160:force_original_aspect_ratio=increase,"
        f"crop=3840:2160,"
        f"zoompan=z='if(eq(on,1),1.16,max(1.0,zoom-0.0012))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS}"
    )


def ensure_confined(target: Path, base: Path) -> Path:
    resolved_target = target.resolve()
    resolved_base = base.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(f"Path escapes allowed workspace directory: {resolved_target}") from exc
    return resolved_target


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
    return float(result.stdout.strip())


async def synthesize_voiceover(text: str, voice: str, out_mp3: Path) -> None:
    import edge_tts

    communicator = edge_tts.Communicate(text=text, voice=voice)
    await communicator.save(str(out_mp3))


def download_pexels_clip(keyword: str, pexels_api_key: str, out_mp4: Path, used_ids: set[int]) -> None:
    import requests

    safe_query = " ".join(re.findall(r"[a-zA-Z0-9]+", keyword.lower())[:2]) or "server room"
    headers = {"Authorization": pexels_api_key}
    params = {
        "query": safe_query,
        "orientation": "landscape",
        "size": "large",
        "per_page": 10,
    }
    resp = requests.get("https://api.pexels.com/videos/search", headers=headers, params=params, timeout=30)
    resp.raise_for_status()
    videos = resp.json().get("videos") or []

    chosen_url = ""
    chosen_id = -1
    for video in videos:
        vid_id = int(video.get("id", -1))
        if vid_id in used_ids:
            continue
        files = video.get("video_files") or []
        landscape_hd = [
            f
            for f in files
            if (f.get("width") or 0) >= 1280
            and (f.get("width") or 0) > (f.get("height") or 0)
            and str(f.get("file_type", "")).lower() == "video/mp4"
        ]
        landscape_hd.sort(key=lambda f: abs((f.get("width") or 0) - WIDTH))
        if landscape_hd and landscape_hd[0].get("link"):
            chosen_url = str(landscape_hd[0]["link"])
            chosen_id = vid_id
            break

    if not chosen_url:
        raise RuntimeError(f"No 16:9 HD Pexels clip found for visual_keyword '{safe_query}'.")

    used_ids.add(chosen_id)
    with requests.get(chosen_url, stream=True, timeout=60) as dl:
        dl.raise_for_status()
        with out_mp4.open("wb") as fh:
            for chunk in dl.iter_content(chunk_size=1024 * 256):
                if chunk:
                    fh.write(chunk)


def render_scene_clip(
    raw_video: Path,
    voice_audio: Path,
    out_scene_mp4: Path,
    duration_sec: float,
    camera_motion: str,
) -> None:
    vf = zoompan_filter_for(camera_motion, duration_sec)
    cmd = [
        "ffmpeg",
        "-y",
        "-stream_loop",
        "-1",
        "-i",
        str(raw_video),
        "-i",
        str(voice_audio),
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
        "20",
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
        str(out_scene_mp4),
    ]
    subprocess.run(cmd, check=True)


def stitch_with_xfade_and_bgm(
    scene_files: list[Path],
    scene_durations: list[float],
    transitions: list[str],
    xfade_sec: float,
    bgm_path: Path | None,
    bgm_volume: float,
    out_mp4: Path,
) -> None:
    inputs: list[str] = []
    for path in scene_files:
        inputs.extend(["-i", str(path)])

    filter_parts: list[str] = []
    current_v = "[0:v]"
    current_a = "[0:a]"
    cumulative = scene_durations[0]

    for idx in range(1, len(scene_files)):
        transition = transitions[idx] if transitions[idx] in ALLOWED_TRANSITIONS else "fade"
        offset = max(0.1, cumulative - xfade_sec)
        next_v = f"[v{idx}]"
        next_a = f"[a{idx}]"
        filter_parts.append(
            f"{current_v}[{idx}:v]xfade=transition={transition}:duration={xfade_sec:.2f}:offset={offset:.3f}{next_v}"
        )
        filter_parts.append(
            f"{current_a}[{idx}:a]acrossfade=d={xfade_sec:.2f}{next_a}"
        )
        current_v = next_v
        current_a = next_a
        cumulative += max(0.5, scene_durations[idx] - xfade_sec)

    final_audio = current_a
    if bgm_path and bgm_path.exists():
        bgm_index = len(scene_files)
        inputs.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
        fade_start = max(0.0, cumulative - 3.0)
        filter_parts.append(
            f"[{bgm_index}:a]volume={bgm_volume:.3f},afade=t=out:st={fade_start:.2f}:d=3[bgm]"
        )
        filter_parts.append(
            f"{current_a}[bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
        final_audio = "[aout]"

    filter_complex = ";".join(filter_parts) if filter_parts else ""
    cmd = ["ffmpeg", "-y", *inputs]
    if filter_complex:
        cmd.extend(["-filter_complex", filter_complex, "-map", current_v, "-map", final_audio])
    else:
        cmd.extend(["-map", "0:v:0", "-map", "0:a:0"])

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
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
    )
    subprocess.run(cmd, check=True)


def upload_to_youtube_private(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    category_id: str,
) -> dict[str, Any]:
    """Upload the finished MP4 to YouTube Data API v3 with privacyStatus strictly set to 'private'."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError(
            "YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, and YOUTUBE_REFRESH_TOKEN are required for upload."
        )

    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    credentials.refresh(Request())

    youtube = build("youtube", "v3", credentials=credentials)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:20],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()
    return {
        "videoId": response.get("id"),
        "privacyStatus": response.get("status", {}).get("privacyStatus", "private"),
        "watchUrl": f"https://www.youtube.com/watch?v={response.get('id')}" if response.get("id") else None,
    }


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="DocuStream Python/FFmpeg rendering & private YouTube upload pipeline.")
    parser.add_argument("--script", required=True, help="Path to 5-chapter script JSON")
    parser.add_argument("--output-dir", default="output", help="Output directory")
    parser.add_argument("--bgm", default="assets/bgm.mp3", help="Optional background music track path")
    parser.add_argument("--voice", default=os.getenv("EDGE_TTS_VOICE", "en-US-AndrewMultilingualNeural"))
    parser.add_argument("--bgm-volume", type=float, default=float(os.getenv("BGM_VOLUME", "0.08")))
    parser.add_argument("--xfade", type=float, default=float(os.getenv("XFADE_DURATION", "0.75")))
    parser.add_argument("--category-id", default=os.getenv("YOUTUBE_CATEGORY_ID", "27"))
    parser.add_argument("--upload", action="store_true", help="Upload finished MP4 to YouTube as private")
    parser.add_argument("--dry-run", action="store_true", help="Validate script, timestamps, and FFmpeg readiness")
    args = parser.parse_args()

    workspace_root = Path.cwd().resolve()
    script_path = Path(args.script).resolve()
    out_dir = Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = ensure_confined(out_dir / "work", workspace_root)
    work_dir.mkdir(parents=True, exist_ok=True)

    script = json.loads(script_path.read_text(encoding="utf-8"))
    chapters = script.get("chapters") or []
    if len(chapters) != 5:
        raise ValueError(f"Script must have exactly 5 chapters (found {len(chapters)}).")

    estimated_durations = [
        [estimate_duration_from_narration(scene.get("narration", "")) for scene in ch.get("scenes", [])]
        for ch in chapters
    ]
    total_scenes = sum(len(s) for s in estimated_durations)
    if total_scenes < 25:
        raise ValueError(f"Script must have at least 25 scenes (found {total_scenes}).")

    est_timeline = build_chapter_timestamps(chapters, estimated_durations, args.xfade)
    est_description = build_youtube_description(script, est_timeline)

    if args.dry_run:
        has_ffmpeg = shutil.which("ffmpeg") is not None
        has_ffprobe = shutil.which("ffprobe") is not None
        report = {
            "mode": "dry-run",
            "video_title": script.get("video_title"),
            "chapterCount": len(chapters),
            "sceneCount": total_scenes,
            "voice": args.voice,
            "xfadeSec": args.xfade,
            "bgmVolume": args.bgm_volume,
            "privacyStatus": "private",
            "ffmpegAvailable": has_ffmpeg,
            "ffprobeAvailable": has_ffprobe,
            "pexelsKeyConfigured": bool(os.getenv("PEXELS_API_KEY", "").strip()),
            "youtubeOAuthConfigured": all(
                bool(os.getenv(k, "").strip())
                for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
            ),
            "chapters": est_timeline,
        }
        (out_dir / "chapters.json").write_text(json.dumps(est_timeline, indent=2), encoding="utf-8")
        (out_dir / "description.txt").write_text(est_description, encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0

    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not pexels_key:
        raise RuntimeError("PEXELS_API_KEY environment variable is required for full rendering.")

    used_pexels_ids: set[int] = set()
    scene_mp4_files: list[Path] = []
    actual_durations_by_chapter: list[list[float]] = []
    flat_durations: list[float] = []
    flat_transitions: list[str] = []

    scene_counter = 0
    for ch_idx, chapter in enumerate(chapters):
        ch_durs: list[float] = []
        for scene in chapter.get("scenes", []):
            scene_counter += 1
            audio_path = ensure_confined(work_dir / f"scene_{scene_counter:02d}.mp3", out_dir)
            raw_clip_path = ensure_confined(work_dir / f"raw_{scene_counter:02d}.mp4", out_dir)
            rendered_scene_path = ensure_confined(work_dir / f"norm_{scene_counter:02d}.mp4", out_dir)

            print(f"[{scene_counter}/{total_scenes}] Synthesizing Edge-TTS voiceover...")
            asyncio.run(synthesize_voiceover(scene["narration"], args.voice, audio_path))
            duration = probe_duration(audio_path)

            print(f"[{scene_counter}/{total_scenes}] Downloading 16:9 HD Pexels clip for '{scene['visual_keyword']}'...")
            download_pexels_clip(scene["visual_keyword"], pexels_key, raw_clip_path, used_pexels_ids)

            print(f"[{scene_counter}/{total_scenes}] Rendering camera_motion={scene['camera_motion']} ({duration:.1f}s)...")
            render_scene_clip(raw_clip_path, audio_path, rendered_scene_path, duration, scene["camera_motion"])

            scene_mp4_files.append(rendered_scene_path)
            ch_durs.append(duration)
            flat_durations.append(duration)
            flat_transitions.append(str(scene.get("transition", "fade")))

        actual_durations_by_chapter.append(ch_durs)

    final_mp4 = ensure_confined(out_dir / "final_video.mp4", out_dir)
    bgm_file = Path(args.bgm).resolve() if args.bgm else None
    print(f"Stitching {len(scene_mp4_files)} scenes with xfade={args.xfade}s and BGM volume={args.bgm_volume}...")
    stitch_with_xfade_and_bgm(
        scene_files=scene_mp4_files,
        scene_durations=flat_durations,
        transitions=flat_transitions,
        xfade_sec=args.xfade,
        bgm_path=bgm_file if bgm_file and bgm_file.exists() else None,
        bgm_volume=args.bgm_volume,
        out_mp4=final_mp4,
    )

    final_timeline = build_chapter_timestamps(chapters, actual_durations_by_chapter, args.xfade)
    final_description = build_youtube_description(script, final_timeline)
    (out_dir / "chapters.json").write_text(json.dumps(final_timeline, indent=2), encoding="utf-8")
    (out_dir / "description.txt").write_text(final_description, encoding="utf-8")

    result_payload: dict[str, Any] = {
        "mode": "render",
        "videoPath": str(final_mp4),
        "descriptionPath": str(out_dir / "description.txt"),
        "chapters": final_timeline,
        "privacyStatus": "private",
    }

    if args.upload:
        print("Uploading finished MP4 to YouTube Data API v3 with privacyStatus='private'...")
        upload_info = upload_to_youtube_private(
            video_path=final_mp4,
            title=str(script.get("video_title", "Documentary")),
            description=final_description,
            tags=list(script.get("tags") or []),
            category_id=args.category_id,
        )
        result_payload["upload"] = upload_info

    (out_dir / "result.json").write_text(json.dumps(result_payload, indent=2), encoding="utf-8")
    print(json.dumps(result_payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
