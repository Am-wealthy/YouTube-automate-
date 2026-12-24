#!/usr/bin/env python3
"""
Unified entry point for the automated faceless long-form YouTube documentary pipeline.

Always runs:
1. pipeline/generate_script.py  (Gemini API: documentary script, hook_beats, chapters, visual queries ONLY)
2. pipeline/render_video.py     (3-tier copyright-safe stock media: Pexels -> Pixabay -> Wikimedia Commons,
                                 free music search: local -> Freesound -> Wikimedia Audio -> Internet Archive,
                                 Edge-TTS voiceover, local/Freesound SFX, FFmpeg 1080p@30fps)

Uses Gemini strictly for scripting — never for images or music.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path.cwd().resolve()
STATE_FILE = ROOT_DIR / "dashboard_state.json"
CONFIG_FILE = ROOT_DIR / "config" / "channel_config.json"
HISTORY_FILE = ROOT_DIR / "history.json"
PUBLISHED_TITLES_FILE = ROOT_DIR / "data" / "published_titles.json"
DEFAULT_NICHE = "World Travel, Hidden History & Mysteries"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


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

    topic_override = os.getenv("TOPIC_OVERRIDE", "").strip()
    raw_queue = state.get("topic_queue") if isinstance(state.get("topic_queue"), list) else []
    topic_queue = [str(item).strip() for item in raw_queue if str(item).strip()]
    consumed_from_queue = False

    if topic_override:
        topic = topic_override
    elif topic_queue:
        topic = topic_queue[0]
        consumed_from_queue = True
    else:
        topic = str(state.get("niche") or config.get("niche") or DEFAULT_NICHE).strip()
        if "african folktale" in topic.lower():
            topic = DEFAULT_NICHE

    voice = resolve_voice(str(state.get("voice") or config.get("voice") or ""))
    privacy = str(state.get("privacy_status") or config.get("privacyStatus") or "private").strip().lower()
    if privacy not in ("private", "unlisted", "public"):
        privacy = "private"

    notify_subscribers = bool(state.get("notify_subscribers", False))
    notify_override = os.getenv("NOTIFY_SUBSCRIBERS_OVERRIDE", "").strip().lower()
    if notify_override in ("true", "1", "yes"):
        notify_subscribers = True
    elif notify_override in ("false", "0", "no"):
        notify_subscribers = False

    test_render = os.getenv("TEST_RENDER", "").strip().lower() in ("true", "1", "yes")
    dry_run = os.getenv("DRY_RUN", "").strip().lower() in ("true", "1", "yes")
    bgm_volume = str(os.getenv("BGM_VOLUME") or config.get("bgmVolume") or "0.17")
    xfade_sec = str(os.getenv("XFADE_DURATION") or config.get("xfadeDurationSec") or "0.45")

    out_dir = ROOT_DIR / "output" / "video_1"
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = out_dir / "script.json"

    log(
        f"Documentary pipeline active: topic='{topic}', "
        f"media='Pexels -> Pixabay -> Wikimedia Commons', voice='{voice}', "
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
    else:
        render_cmd.append("--upload")

    log("Step 2/2: Fetching stock media (Pexels -> Pixabay -> Wikimedia) & rendering 1080p@30fps video...")
    render_proc = subprocess.run(render_cmd)
    if render_proc.returncode != 0:
        log(f"Video rendering/upload failed with exit code {render_proc.returncode}.")
        return render_proc.returncode

    if not dry_run:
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

    log("Documentary pipeline finished cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
