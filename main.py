#!/usr/bin/env python3
"""
Unified entry point for the automated YouTube pipeline supporting two formats:

1. format == "long" (default):
   - pipeline/generate_script.py  (Gemini API: documentary script, chapters, visual queries)
   - pipeline/render_video.py     (Coverr, NASA, Pixabay, Pexels, Wikimedia Commons best-match,
                                   Edge-TTS/gTTS voiceover, FFmpeg 1920x1080@30fps)
2. format == "short":
   - pipeline/generate_short.py  (Gemini API: 6 beats, 30-58s, edge-tts, SFX, flow_prompts.txt, media validation)
   - remotion/                   (Remotion BlokwiseShort composition, 1080x1920@30fps)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path.cwd().resolve()
REMOTION_DIR = ROOT_DIR / "remotion"
STATE_FILE = ROOT_DIR / "dashboard_state.json"
CONFIG_FILE = ROOT_DIR / "config" / "channel_config.json"
HISTORY_FILE = ROOT_DIR / "history.json"
PUBLISHED_TITLES_FILE = ROOT_DIR / "data" / "published_titles.json"
DEFAULT_LONG_NICHE = "Red Flags, Science of Attraction, Specific Scenarios"
DEFAULT_SHORT_TOPIC = "Why You Miss the Person Who Treated You Worst"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw == "true"


def load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        log(f"Warning: could not parse {path.name} ({exc}); using defaults.")
        return {}


def resolve_voice(configured: str) -> str:
    raw = str(configured or "").strip()
    if raw and raw.lower() != "rotate":
        return raw
    return os.getenv("EDGE_TTS_VOICE", "en-US-AndrewMultilingualNeural").strip()


def append_history_title(title: str) -> None:
    titles: list[str] = []
    if HISTORY_FILE.is_file():
        try:
            loaded = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                titles = [str(x).strip() for x in loaded if str(x).strip()]
        except Exception:
            titles = []
    if title and title not in titles:
        titles.append(title)
        HISTORY_FILE.write_text(json.dumps(titles, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(line_buffering=True)
            except Exception:
                pass

    state = load_json(STATE_FILE)
    config = load_json(CONFIG_FILE)

    fmt = os.getenv("FORMAT", "long").strip().lower()
    if fmt not in ("long", "short"):
        log(f"Warning: unknown FORMAT='{fmt}'; defaulting to 'long'.")
        fmt = "long"

    topic_override = os.getenv("TOPIC_OVERRIDE", "").strip()
    raw_queue = state.get("topic_queue") if isinstance(state.get("topic_queue"), list) else []
    topic_queue = [str(item).strip() for item in raw_queue if str(item).strip()]
    consumed_from_queue = False

    if topic_override:
        topic = topic_override
    elif topic_queue:
        topic = topic_queue[0]
        consumed_from_queue = True
    elif fmt == "short":
        topic = ""
    else:
        topic = str(state.get("niche") or config.get("niche") or DEFAULT_LONG_NICHE).strip()
        topic_low = topic.lower()
        if any(
            legacy in topic_low
            for legacy in (
                "african folktale",
                "world travel",
                "hidden history",
                "nature, psychology",
                "earth, animals, mysteries",
            )
        ):
            topic = DEFAULT_LONG_NICHE

    voice = resolve_voice(str(state.get("voice") or config.get("voice") or ""))
    privacy = str(os.getenv("YOUTUBE_PRIVACY_STATUS") or state.get("privacy_status") or config.get("privacyStatus") or "private").strip().lower()
    if privacy not in ("private", "unlisted", "public"):
        privacy = "private"

    notify_subscribers = bool(state.get("notify_subscribers", False))
    notify_raw = os.getenv("NOTIFY_SUBSCRIBERS_OVERRIDE", "").strip().lower()
    if notify_raw == "true":
        notify_subscribers = True
    elif notify_raw == "false":
        notify_subscribers = False

    test_render = parse_bool_env("TEST_RENDER", False)
    dry_run = parse_bool_env("DRY_RUN", False)
    bgm_volume = str(os.getenv("BGM_VOLUME") or config.get("bgmVolume") or "0.02")
    xfade_sec = str(os.getenv("XFADE_DURATION") or config.get("xfadeDurationSec") or "0.45")

    root_out = ROOT_DIR / "output"
    root_out.mkdir(parents=True, exist_ok=True)

    if fmt == "short":
        manifest_path = REMOTION_DIR / "manifest.json"
        short_privacy = os.getenv("SHORT_PRIVACY_STATUS", "unlisted").strip().lower()
        if short_privacy not in ("unlisted", "private", "public"):
            short_privacy = "unlisted"
        upload_short = parse_bool_env("UPLOAD_TO_YOUTUBE", False) and not dry_run and not test_render

        short_voice = os.getenv("SHORT_VOICE", "").strip() or os.getenv("EDGE_TTS_VOICE", "").strip() or "en-US-ChristopherNeural"
        gen_cmd = [
            sys.executable, "-u", str(ROOT_DIR / "pipeline" / "generate_short.py"),
            "--out-dir", str(REMOTION_DIR),
            "--voice", short_voice,
        ]
        if topic:
            gen_cmd.extend(["--topic", topic])
        if dry_run:
            gen_cmd.extend(["--sample", "--skip-tts"])

        log(f"Shorts BlokwiseShort pipeline active: topic='{topic or 'auto-unique'}', voice='{short_voice}', dry_run={dry_run}, test_render={test_render}")
        log("Step 1/2: Generating manifest.json, flow_prompts.txt, voiceover, music, and SFX...")
        gen_proc = subprocess.run(gen_cmd)
        if gen_proc.returncode != 0:
            log(f"Short generation failed with exit code {gen_proc.returncode}.")
            return gen_proc.returncode

        val_proc = subprocess.run([
            sys.executable, "-u", str(ROOT_DIR / "pipeline" / "generate_short.py"),
            "--out-dir", str(REMOTION_DIR),
            "--validate-only",
        ])
        if val_proc.returncode != 0:
            log(f"Manifest validation failed with exit code {val_proc.returncode}.")
            return val_proc.returncode

        if dry_run:
            log("dry_run=true: skipping Remotion render and YouTube upload.")
            return 0

        render_cmd = [
            "npx", "remotion", "render",
            "src/index.ts", "BlokwiseShort", "out/short.mp4",
            "--props=./manifest.json",
            "--gl=angle",
            "--concurrency=1",
        ]
        log("Step 2/2: Rendering vertical BlokwiseShort (1080x1920, 30fps) via Remotion...")
        render_proc = subprocess.run(render_cmd, cwd=str(REMOTION_DIR))
        if render_proc.returncode != 0:
            log(f"BlokwiseShort render failed with exit code {render_proc.returncode}.")
            return render_proc.returncode

        sync_proc = subprocess.run([
            sys.executable, "-u", str(ROOT_DIR / "pipeline" / "generate_short.py"),
            "--master-and-verify",
            "--video-path", str(REMOTION_DIR / "out" / "short.mp4"),
        ])
        if sync_proc.returncode != 0:
            log(f"Short audio mastering / sync verification failed with exit code {sync_proc.returncode}.")
            return sync_proc.returncode

        if upload_short:
            up_cmd = [
                sys.executable, "-u", str(ROOT_DIR / "pipeline" / "generate_short.py"),
                "--upload",
                "--out-dir", str(REMOTION_DIR),
                "--video-path", str(REMOTION_DIR / "out" / "short.mp4"),
                "--privacy", short_privacy,
            ]
            log(f"Uploading rendered Short to YouTube (privacy='{short_privacy}')...")
            up_proc = subprocess.run(up_cmd)
            if up_proc.returncode != 0:
                log(f"Short upload failed with exit code {up_proc.returncode}.")
                return up_proc.returncode

        script_path = manifest_path
    else:
        out_dir = root_out / "video_1"
        out_dir.mkdir(parents=True, exist_ok=True)
        script_path = out_dir / "script.json"

        log(
            f"Documentary pipeline active: topic='{topic}', "
            f"media='Coverr + NASA + Pixabay + Pexels + Wikimedia Commons (best-match)', voice='{voice}', "
            f"privacy='{privacy}', test_render={test_render}, dry_run={dry_run}"
        )

        script_cmd = [
            sys.executable, "-u", str(ROOT_DIR / "pipeline" / "generate_script.py"),
            "--topic", topic,
            "--past-titles-file", str(PUBLISHED_TITLES_FILE),
            "--out", str(script_path),
        ]
        log("Step 1/2: Generating high-retention documentary script via Gemini...")
        script_proc = subprocess.run(script_cmd)
        if script_proc.returncode != 0:
            log(f"Script generation failed with exit code {script_proc.returncode}.")
            return script_proc.returncode

        render_cmd = [
            sys.executable, "-u", str(ROOT_DIR / "pipeline" / "render_video.py"),
            "--script", str(script_path),
            "--output-dir", str(out_dir),
            "--assets-dir", str(ROOT_DIR / "build_assets"),
            "--music-dir", str(ROOT_DIR / "assets" / "music"),
            "--sfx-dir", str(ROOT_DIR / "assets" / "sfx"),
            "--voice", voice,
            "--bgm-volume", bgm_volume,
            "--xfade", xfade_sec,
            "--resolution", "1920x1080",
            "--privacy-status", privacy,
        ]
        if notify_subscribers:
            render_cmd.append("--notify-subscribers")
        if test_render:
            render_cmd.append("--test-render")
        if dry_run:
            render_cmd.append("--dry-run")
        elif not test_render:
            render_cmd.append("--upload")
        else:
            log("test_render=true: skipping live YouTube upload so you can inspect the 3-scene render first.")

        log("Step 2/2: Scoring best-match media across Coverr, NASA, Pixabay, Pexels & Wikimedia Commons & rendering 1080p@30fps video...")
        render_proc = subprocess.run(render_cmd)
        # Always mirror long-form inspection/manifest/credit artifacts to ./output/ even if QA fails
        for artifact_name in (
            "thumbnail.jpg",
            "description.txt",
            "result.json",
            "credits.txt",
            "media_manifest.json",
            "contact_sheet.jpg",
            "qa_report.json",
            "chapters.json",
            "outline.json",
            "captions.srt",
            "tags.json",
            "pinned_comment.txt",
            "end_screen_plan.json",
            "seo_metadata.json",
        ):
            src_art = out_dir / artifact_name
            if src_art.is_file():
                shutil.copyfile(src_art, root_out / artifact_name)
        if render_proc.returncode != 0:
            log(f"Video rendering/upload failed with exit code {render_proc.returncode}.")
            return render_proc.returncode

    if not dry_run and not test_render:
        try:
            script_data = json.loads(script_path.read_text(encoding="utf-8"))
            title = str(script_data.get("title") or "").strip()
            if title:
                append_history_title(title)
        except Exception:
            pass

        if consumed_from_queue and STATE_FILE.is_file():
            state["topic_queue"] = topic_queue[1:]
            STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            log("Removed consumed topic from dashboard_state.json.")

    log(f"Pipeline ({fmt}) finished cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
