#!/usr/bin/env python3
"""
Monetization-Safe Faceless Long-Form Video Assembly Pipeline (Any Topic, 8-12 min).

Features:
1. 3-Tier Free Copyright-Safe Media Chain (prefers moving VIDEO over static PHOTO, caches API responses,
   downloads all media locally into ./build_assets/ — never hotlinks CDN URLs):
   - Tier 1: Pexels API (PEXELS_API_KEY) — landscape HD video (>=1280px) -> landscape photo
   - Tier 2: Pixabay API (PIXABAY_API_KEY) — safesearch HD video -> horizontal photo
   - Tier 3: Wikimedia Commons API (no key) — landscape JPG/PNG (>=1000px) + auto-attribution in ./output/credits.txt
   Resilient: logs HTTP status/body on errors, falls back to broad_query, reuses a valid establishing clip instead of crashing.
2. Audio Mixing & Voiceover:
   - Edge-TTS narration generated FIRST with exact probed duration (ffprobe) & synced SRT cues per scene
   - Loads mood-matched instrumental loop from ./assets/music/ (or synthesizes gentle mood bed if empty)
   - Loads mood-matched instrumental loop from ./assets/music/ (or synthesizes gentle mood bed if empty)
   - Loops music to full length with sidechain compression ducking below narrator + chapter transition whoosh/riser SFX
   - Finishes with loudnorm=I=-16:TP=-1.5:LRA=11 resampled to 48kHz stereo
3. Anti-Static Documentary Video Assembly (FFmpeg, 1280x720 or 1920x1080 @ 30fps, yuv420p):
   - VIDEO clips: normalized scale/crop to fill 16:9 @ 30fps yuv420p, muted original audio
   - PHOTO / AI fallback assets: smooth Ken Burns zoompan (1.0x -> 1.08x gentle zoom or pan)
   - Smooth xfade transitions (fade 0.4s intra-chapter, fadeblack 0.6s on new chapters) with exact offset math
   - Chapter lower-thirds (3.5s fade-in/out with dark translucent box) & unified documentary grade (eq + vignette)
   - Outputs ./output/video.mp4 and ./output/credits.txt (plus captions.srt, chapters.json, result.json)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv() -> None:
        return None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from longform_qa import (  # noqa: E402
    evaluate_media_candidate,
    evaluate_pre_upload_qa,
    generate_contact_sheet,
    is_listicle_topic,
    render_map_coordinate_card,
    sanitize_chapter_title,
)
from media_fetcher import (  # noqa: E402
    FLUXNOTE_MAX_PER_VIDEO,
    MediaFallbackState,
    build_scene_visual_prompt,
    fetch_cloudflare_image,
    has_cloudflare_configured,
    normalize_aspect_ratio,
    resolve_ai_fallback,
    tag_stock_asset,
)
from thumbnail_builder import (  # noqa: E402
    build_end_screen_plan,
    build_engaging_long_description,
    build_pinned_comment,
    build_seo_tags,
    generate_cosmic_thumbnail,
    normalize_youtube_chapters,
    upload_thumbnail_safe,
)
from style_variants import pick_long_style  # noqa: E402
from music_picker import build_long_music_bed  # noqa: E402
from edge_tts_director import (  # noqa: E402
    AMBIENT_BED_VOLUME,
    DEFAULT_MAX_AV_DRIFT_SEC,
    DEFAULT_TTS_PITCH,
    DEFAULT_TTS_RATE,
    MAX_SENTENCE_GUARD_WORDS,
    PRIMARY_VOICE,
    SFX_MIX_VOLUME,
    SILENT_MAX_VOLUME_DB,
    SOURCE_VIDEO_AUDIO_VOLUME as DIRECTOR_SOURCE_VIDEO_AUDIO_VOLUME,
    TARGET_LOUDNORM_FILTER as DIRECTOR_TARGET_LOUDNORM_FILTER,
    VOICE_FALLBACK_CHAIN,
    build_ffmpeg_overlay_filter,
    check_audio_health_gate,
    clamp_caption_cues,
    fetch_wikimedia_sfx,
    split_short_sentences_guard,
    synthesize_director_sfx_pack,
    verify_final_audio_sync,
)
from kokoro_tts import (  # noqa: E402
    DEFAULT_BGM_VOLUME_LINEAR,
    DEFAULT_KOKORO_SPEED,
    DEFAULT_KOKORO_VOICE,
    NORMAL_BEAT_PAUSE_SEC,
    REVEAL_BEAT_PAUSE_SEC,
    STUDIO_VOCAL_CHAIN_FILTER,
    compute_beat_pause_sec,
    is_kokoro_installed,
    resolve_kokoro_speed,
    resolve_kokoro_voice,
    synthesize_kokoro_beat,
    synthesize_kokoro_voiceover,
)

ALLOWED_MOTIONS = (
    "zoom_in", "zoom_out", "pan_left", "pan_right", "drift_tl", "drift_tr",
    "zoom_in_slow", "zoom_out_slow", "shake_intense",
)
ALLOWED_TRANSITIONS = ("fade", "fadeblack", "fadegrays", "dissolve", "smoothleft", "smoothup", "cut")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg"}
WIKIMEDIA_USER_AGENT = "AutoDocVideoPipeline/1.0 (educational-youtube-automation; contact=local)"
HTTP_TIMEOUT: tuple[int, int] = (10, 30)
FPS = 30
XFADE_BATCH_SIZE = 6
SFX_VOLUME = SFX_MIX_VOLUME
TRANSITION_SFX_VOLUME = SFX_MIX_VOLUME
SOURCE_VIDEO_AUDIO_VOLUME = DIRECTOR_SOURCE_VIDEO_AUDIO_VOLUME
INTRA_CHAPTER_XFADE = "fade"
INTRA_CHAPTER_XFADE_SEC = 0.50
CHAPTER_XFADE = "fadeblack"
CHAPTER_XFADE_SEC = 0.85
CHAPTER_LOWER_THIRD_SEC = 4.2
CHAPTER_NUMBER_CARD_SEC = 1.45
KEN_BURNS_MAX_ZOOM = 1.10
# 35mm documentary color science: single RGB split-tone filmic print S-curve (lifted blacks,
# cool-teal shadows, warm-gold highlights) + eq contrast/saturation. ~2.5x faster than curves+colorbalance
# while keeping identical cinema color separation; -aq-mode 3 on x264 prevents dark gradient banding.
DOC_COLOR_GRADE_FILTER = (
    "curves=r='0/0.02 0.25/0.20 0.50/0.50 0.78/0.82 1/0.97':"
    "g='0/0.025 0.25/0.215 0.50/0.50 0.78/0.81 1/0.965':"
    "b='0/0.04 0.25/0.24 0.50/0.50 0.78/0.78 1/0.94',"
    "eq=contrast=1.02:gamma=0.985:saturation=0.86"
)
# Optical vignette is baked into the single-frame scrim overlay for zero per-frame vignette CPU cost.
# Luma-only subtle temporal grain (skips chroma planes U/V) cuts CPU cost ~60% while keeping 35mm film feel.
DOC_FILM_FINISH_FILTER = "noise=c0s=1.6:c0f=t:c1s=0:c2s=0"
BT709_COLOR_TAGS: tuple[str, ...] = (
    "-colorspace", "bt709",
    "-color_primaries", "bt709",
    "-color_trc", "bt709",
)
TARGET_LOUDNORM_FILTER = DIRECTOR_TARGET_LOUDNORM_FILTER
BGM_DEFAULT_VOLUME = DEFAULT_BGM_VOLUME_LINEAR  # -24 dB (0.0631), inside requested -22 dB to -26 dB
BGM_HISTORY_FILE = Path(__file__).resolve().parent.parent / "data" / "used_music.json"
BGM_HISTORY_MAX = 25

# Natural documentary voice & audio mastering defaults (Kokoro-ONNX primary)
DEFAULT_DOC_VOICE = DEFAULT_KOKORO_VOICE
DOC_VOICE_OPTIONS: tuple[str, ...] = VOICE_FALLBACK_CHAIN
EDGE_TTS_RATE = DEFAULT_TTS_RATE
EDGE_TTS_PITCH = DEFAULT_TTS_PITCH
SENTENCE_PAUSE_SEC = NORMAL_BEAT_PAUSE_SEC   # 200 ms normal beat transition
CHAPTER_PAUSE_SEC = REVEAL_BEAT_PAUSE_SEC    # 350 ms before a major reveal / new chapter
BGM_FADE_IN_SEC = 2.5
BGM_FADE_OUT_SEC = 3.5
DEFAULT_BGM_FALLBACK_FILE = "dark_ambient.mp3"
CHAPTER_BOOM_SFX_FILE = "chapter_boom.mp3"

# Strict solemn music filter: blocks upbeat, rhythmic, vintage 78rpm/dance-band, vocal, or distracting SFX tracks
NON_SOLEMN_MUSIC_TERMS: tuple[str, ...] = (
    "upbeat", "happy", "cheerful", "uplifting", "funky", "funk", "pop", "rock",
    "hip hop", "hiphop", "rap", "edm", "dance", "party", "techno", "house",
    "trance", "dubstep", "metal", "punk", "jazz", "swing", "comedy", "funny",
    "trap", "reggae", "disco", "sfx", "sound effect", "speech", "podcast",
    "interview", "vocal", "singing", "lyric", "lecture", "alarm", "siren",
    "ringtone", "jingle", "applause", "crowd", "drum loop", "drums", "percussion",
    "beat", "trailer hit", "explosion", "scream", "laugh", "cartoon", "arcade",
    "retro game", "8bit", "8-bit", "chiptune", "energetic", "workout", "corporate",
    # Vintage 78rpm / dance-band / compilation recordings that often sneak into Archive.org searches
    "78rpm", "78 rpm", "georgeblood", "budget label", "columbia", "victor",
    "brunswick", "okeh", "edison", "fox trot", "foxtrot", "waltz", "ragtime",
    "charleston", "big band", "dance band", "dance orchestra", "vaudeville",
    "novelty", "blues", "boogie", "polka", "tango", "two step", "two-step",
    "ben selvin", "compilation", "greatest hits", "best of", "variety",
    "tin pan", "showtune", "broadway", "operetta", "recordings 19",
    "1900", "1910", "1920", "1925", "1930", "1935", "1940", "1945",
)
SOLEMN_POSITIVE_TERMS: tuple[str, ...] = (
    "solemn", "somber", "sombre", "melanchol", "elegy", "requiem",
    "lament", "dirge", "funeral", "adagio", "grave", "mournful",
    "nocturne", "dark ambient", "ambient", "drone", "atmospheric",
    "ominous", "eerie", "tragic", "sorrow", "grief", "haunting",
    "mysterious", "suspense", "underscore", "documentary", "cello",
    "minimal piano", "contemplative", "reflective", "pensive",
    "slow strings", "cathedral",
)
_VINTAGE_YEAR_RE = re.compile(r"\b19[0-5]\d\s*[-–/]\s*19?[0-6]\d\b|\b19[0-4]\d\b")
_BLOCKED_IA_COLLECTIONS: tuple[str, ...] = (
    "78rpm", "georgeblood", "oldtimeradio", "librivox", "audio_bookspoetry",
)
SOLEMN_SEARCH_QUERIES: tuple[str, ...] = (
    "solemn cello piano ambient",
    "somber dark orchestral underscore",
    "melancholic strings drone instrumental",
    "reflective minimal piano ambient",
    "solemn atmospheric pad documentary",
    "slow tragic cello ambient",
    "mysterious deep strings underscore",
)
# Five distinct 64-second solemn minor harmonic progressions for offline fallback (no harsh repeating beeps)
SOLEMN_SCORE_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "id": "d_minor_requiem",
        "label": "Solemn D-minor cathedral cello requiem",
        "chords": ((73.42, 110.00, 174.61), (65.41, 98.00, 146.83), (58.27, 87.31, 130.81), (55.00, 82.41, 110.00)),
        "lpf": 620,
    },
    {
        "id": "c_minor_lament",
        "label": "Solemn C-minor contrabass lament",
        "chords": ((65.41, 98.00, 155.56), (51.91, 77.78, 130.81), (58.27, 87.31, 146.83), (49.00, 73.42, 116.54)),
        "lpf": 560,
    },
    {
        "id": "a_minor_elegy",
        "label": "Solemn A-minor minimal strings elegy",
        "chords": ((55.00, 82.41, 130.81), (43.65, 65.41, 110.00), (65.41, 98.00, 130.81), (49.00, 73.42, 123.47)),
        "lpf": 680,
    },
    {
        "id": "e_minor_cathedral",
        "label": "Solemn E-minor stone-hall organ pad",
        "chords": ((82.41, 123.47, 196.00), (65.41, 98.00, 164.81), (73.42, 110.00, 146.83), (61.74, 92.50, 146.83)),
        "lpf": 590,
    },
    {
        "id": "f_minor_nocturne",
        "label": "Solemn F-minor midnight documentary underscore",
        "chords": ((87.31, 130.81, 207.65), (69.30, 103.83, 174.61), (77.78, 116.54, 155.56), (65.41, 98.00, 155.56)),
        "lpf": 540,
    },
)
MOOD_MUSIC_MAP: dict[str, str] = {
    "mysterious": "mysterious.mp3",
    "mystery": "mysterious.mp3",
    "eerie": "mysterious.mp3",
    "uncanny": "mysterious.mp3",
    "eerie_arctic": "eerie_arctic.mp3",
    "arctic": "eerie_arctic.mp3",
    "solemn": "solemn.mp3",
    "somber": "solemn.mp3",
    "melancholic": "solemn.mp3",
    "serious": "solemn.mp3",
    "tense": "tense.mp3",
    "tense_disaster": "tense_disaster.mp3",
    "disaster": "tense_disaster.mp3",
    "suspense": "tense.mp3",
    "suspenseful": "tense.mp3",
    "ominous": "tense.mp3",
    "dark": "dark_ambient.mp3",
    "dark_ambient": "dark_ambient.mp3",
}

_coverr_circuit_open = False
_pexels_circuit_open = False
_pixabay_circuit_open = False
_freesound_circuit_open = False
_edge_tts_circuit_open = False
_edge_tts_consecutive_failures = 0
_edge_tts_bad_voices: set[str] = set()
_edge_tts_voice_failures: dict[str, int] = {}
_edge_tts_working_voice: str = ""

EDGE_TTS_BACKUP_VOICES: tuple[str, ...] = (
    "en-US-AndrewNeural",
    "en-US-BrianNeural",
    "en-US-ChristopherNeural",
    "en-GB-RyanNeural",
)
TTS_CONCURRENCY = 4


def log(msg: str) -> None:
    """Emit an unbuffered UTC-timestamped progress line."""
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Security & filesystem helpers
# ---------------------------------------------------------------------------

def ensure_confined(target: Path, base: Path) -> Path:
    resolved_target = target.resolve()
    resolved_base = base.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(f"Path escapes allowed directory: {resolved_target}") from exc
    return resolved_target


def is_safe_https_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "169.254.169.254"):
        return False
    if host.startswith(("10.", "192.168.", "172.16.", "172.17.", "172.18.", "172.19.")):
        return False
    return True


def sanitize_slug(text: str, max_len: int = 36) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "")).strip("_").lower()
    return (slug[:max_len] or "clip").strip("_")


def strip_html_tags(raw: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", str(raw or ""))).strip()


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def escape_drawtext(text: str) -> str:
    cleaned = re.sub(r"[\r\n]+", " ", str(text or "")).strip()
    # Replace ASCII apostrophes with typographic right quote so FFmpeg's single-quoted
    # drawtext values can never invert quote state and expose downstream commas (e.g. between(t,0.15,...)).
    cleaned = cleaned.replace("'", "\u2019")
    return (
        cleaned.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("%", "\\%")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def escape_subtitles_path(sub_path: Path) -> str:
    return (
        str(sub_path.resolve())
        .replace("\\", "/")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def run_ffmpeg(
    cmd: list[str],
    context: str = "ffmpeg",
    timeout_sec: float | None = None,
    log_progress: bool = False,
    total_duration_sec: float | None = None,
) -> None:
    """Execute FFmpeg with optional timeout guard, live progress heartbeats, and detailed stderr on failure."""
    if not log_progress:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"FFmpeg timed out during {context} after {timeout_sec:.0f}s."
            ) from exc
        if result.returncode != 0:
            stderr_raw = (result.stderr or "").strip()
            if len(stderr_raw) > 2500:
                stderr_msg = f"{stderr_raw[:1200]}\n... [truncated] ...\n{stderr_raw[-1200:]}"
            else:
                stderr_msg = stderr_raw
            full_cmd = " ".join(str(part) for part in cmd)
            filter_notes: list[str] = []
            for idx, part in enumerate(cmd):
                if part in ("-vf", "-af", "-filter_complex") and idx + 1 < len(cmd):
                    filter_notes.append(f"{part}: {cmd[idx + 1]}")
            filter_block = ("\nFilters:\n" + "\n".join(filter_notes)) if filter_notes else ""
            print(
                f"[FFmpeg ERROR in {context}] exit={result.returncode}\n"
                f"Command: {full_cmd}"
                f"{filter_block}\n"
                f"Stderr:\n{stderr_msg}",
                file=sys.stderr,
                flush=True,
            )
            filter_summary = f" | Filters: {' ; '.join(filter_notes)[:500]}" if filter_notes else ""
            raise RuntimeError(
                f"FFmpeg failed during {context} (exit {result.returncode}): {stderr_msg[:700]}{filter_summary}"
            )
        return

    import time as _time

    # Inject machine-readable progress stream on stdout without flooding stderr
    prog_cmd = list(cmd)
    insert_at = 1 if prog_cmd and prog_cmd[0].endswith("ffmpeg") else 0
    prog_cmd[insert_at:insert_at] = ["-nostats", "-progress", "pipe:1"]

    proc = subprocess.Popen(
        prog_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    stderr_lines: list[str] = []
    start_t = _time.monotonic()
    last_log_t = start_t
    state: dict[str, str] = {}

    import threading

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        for line in proc.stderr:
            stderr_lines.append(line)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            now = _time.monotonic()
            if timeout_sec is not None and (now - start_t) > timeout_sec:
                proc.kill()
                proc.wait(timeout=10)
                raise RuntimeError(f"FFmpeg timed out during {context} after {timeout_sec:.0f}s.")
            line = raw_line.strip()
            if "=" in line:
                k, v = line.split("=", 1)
                state[k.strip()] = v.strip()
            if line == "progress=continue" and (now - last_log_t) >= 15.0:
                last_log_t = now
                elapsed = now - start_t
                out_us_raw = state.get("out_time_us") or state.get("out_time_ms") or "0"
                try:
                    out_sec = max(0.0, float(out_us_raw) / 1_000_000.0)
                except ValueError:
                    out_sec = 0.0
                pct_part = ""
                if total_duration_sec and total_duration_sec > 0:
                    pct_part = f" ({min(100.0, (out_sec / total_duration_sec) * 100.0):.1f}%)"
                log(
                    f"  [{context}] frame={state.get('frame', '?')} "
                    f"time={out_sec:.1f}s{pct_part} speed={state.get('speed', '?')} "
                    f"elapsed={elapsed:.0f}s"
                )
        rc = proc.wait(timeout=max(5.0, (timeout_sec - (_time.monotonic() - start_t))) if timeout_sec else None)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.wait(timeout=10)
        raise RuntimeError(f"FFmpeg timed out during {context} after {timeout_sec:.0f}s.") from exc
    finally:
        stderr_thread.join(timeout=5)

    if rc != 0:
        stderr_raw = "".join(stderr_lines).strip()
        if len(stderr_raw) > 2500:
            stderr_msg = f"{stderr_raw[:1200]}\n... [truncated] ...\n{stderr_raw[-1200:]}"
        else:
            stderr_msg = stderr_raw
        full_cmd = " ".join(str(part) for part in cmd)
        filter_notes = []
        for idx, part in enumerate(cmd):
            if part in ("-vf", "-af", "-filter_complex") and idx + 1 < len(cmd):
                filter_notes.append(f"{part}: {cmd[idx + 1]}")
        filter_block = ("\nFilters:\n" + "\n".join(filter_notes)) if filter_notes else ""
        print(
            f"[FFmpeg ERROR in {context}] exit={rc}\n"
            f"Command: {full_cmd}"
            f"{filter_block}\n"
            f"Stderr:\n{stderr_msg}",
            file=sys.stderr,
            flush=True,
        )
        filter_summary = f" | Filters: {' ; '.join(filter_notes)[:500]}" if filter_notes else ""
        raise RuntimeError(
            f"FFmpeg failed during {context} (exit {rc}): {stderr_msg[:700]}{filter_summary}"
        )


def find_system_font() -> str | None:
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


_DOC_FONTS_CACHE: dict[str, str] | None = None


def _detect_doc_fonts() -> dict[str, str]:
    """Detect the best installed editorial documentary font pairing via fontconfig with clean fallbacks."""
    global _DOC_FONTS_CACHE
    if _DOC_FONTS_CACHE is not None:
        return dict(_DOC_FONTS_CACHE)

    installed: set[str] = set()
    try:
        res = subprocess.run(
            ["fc-list", ":lang=en", "family"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        for line in (res.stdout or "").splitlines():
            for fam in line.split(","):
                f = fam.strip()
                if f:
                    installed.add(f.lower())
    except Exception:
        pass

    def _pick(prefs: tuple[str, ...], fallback: str) -> str:
        for name in prefs:
            if name.lower() in installed:
                return name
        return fallback

    _DOC_FONTS_CACHE = {
        "caption": _pick(("Noto Sans", "Liberation Sans", "DejaVu Sans"), "DejaVu Sans"),
        "serif": _pick(("Liberation Serif", "DejaVu Serif"), "DejaVu Serif"),
        "mono": _pick(("Liberation Mono", "DejaVu Sans Mono", "JetBrains Mono"), "DejaVu Sans Mono"),
    }
    return dict(_DOC_FONTS_CACHE)


def is_valid_media_file(path: Path, media_type: str) -> bool:
    if not path.is_file():
        return False
    size = path.stat().st_size
    if media_type == "video":
        return size > 20_000
    try:
        header = path.read_bytes()[:12]
    except OSError:
        return False
    if size < 4096:
        return False
    return (
        header[:3] == b"\xff\xd8\xff"
        or header[:8] == b"\x89PNG\r\n\x1a\n"
        or (header[:4] == b"RIFF" and header[8:12] == b"WEBP")
    )


# ---------------------------------------------------------------------------
# API response caching
# ---------------------------------------------------------------------------

class ApiCache:
    def __init__(self, cache_file: Path) -> None:
        self.cache_file = cache_file
        self.data: dict[str, Any] = {}
        if cache_file.exists():
            try:
                loaded = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except Exception:
                self.data = {}

    def get(self, key: str) -> Any | None:
        return self.data.get(key)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 3-Tier Copyright-Safe Media Chain (Pexels -> Pixabay -> Wikimedia Commons)
# ---------------------------------------------------------------------------

def download_to_local(url: str, dest: Path, headers: dict[str, str] | None = None, media_type: str = "image") -> bool:
    import requests

    if not is_safe_https_url(url):
        log(f"  [skip] Unsafe non-HTTPS or disallowed URL: {url[:100]}")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".part")
    try:
        with requests.get(url, headers=headers or {}, stream=True, timeout=HTTP_TIMEOUT) as resp:
            if resp.status_code != 200:
                log(f"  [download HTTP {resp.status_code}] {url[:90]} ({resp.text[:120]})")
                return False
            with tmp_path.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        fh.write(chunk)
        if media_type == "audio":
            if not (tmp_path.is_file() and tmp_path.stat().st_size > 2048):
                tmp_path.unlink(missing_ok=True)
                log(f"  [download invalid audio] {url[:90]}")
                return False
        elif not is_valid_media_file(tmp_path, media_type):
            tmp_path.unlink(missing_ok=True)
            log(f"  [download invalid {media_type}] {url[:90]}")
            return False
        tmp_path.replace(dest)
        return True
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        log(f"  [download error] {url[:90]}: {exc}")
        return False


def _cached_get_json(
    cache: ApiCache,
    cache_key: str,
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    provider: str = "",
) -> dict[str, Any] | None:
    import requests

    global _coverr_circuit_open, _pexels_circuit_open, _pixabay_circuit_open, _freesound_circuit_open

    hit = cache.get(cache_key)
    if isinstance(hit, dict):
        return hit
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=HTTP_TIMEOUT)
        if resp.status_code in (401, 403):
            log(f"  [{provider or 'API'} HTTP {resp.status_code}] Auth rejected — skipping {provider or url} for rest of run.")
            if provider == "coverr":
                _coverr_circuit_open = True
            elif provider == "pexels":
                _pexels_circuit_open = True
            elif provider == "pixabay":
                _pixabay_circuit_open = True
            elif provider == "freesound":
                _freesound_circuit_open = True
            return None
        if resp.status_code != 200:
            log(f"  [API HTTP {resp.status_code}] {url}: {resp.text[:180]}")
            return None
        payload = resp.json()
        if isinstance(payload, dict):
            cache.set(cache_key, payload)
            return payload
    except Exception as exc:
        log(f"  [API error] {url}: {exc}")
    return None


def _search_coverr_hits(
    query: str,
    api_key: str,
    cache: ApiCache,
    is_vertical: bool = False,
) -> list[dict[str, Any]]:
    if not api_key or _coverr_circuit_open:
        return []
    orient_filter = "is_vertical:true" if is_vertical else "-is_vertical:true"
    ck = f"coverr:{orient_filter}:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://api.coverr.co/videos",
        params={
            "query": query,
            "page_size": 12,
            "urls": "true",
            "filter": orient_filter,
        },
        headers={"x-api-key": api_key},
        provider="coverr",
    )
    if not data:
        return []
    hits = data.get("hits")
    return hits if isinstance(hits, list) else []


def _try_coverr_video(
    query: str,
    api_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    target_width: int,
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
    target_height: int = 1080,
) -> dict[str, Any] | None:
    if not api_key or _coverr_circuit_open:
        return None
    is_vertical = target_height > target_width
    hits = _search_coverr_hits(query, api_key, cache, is_vertical=is_vertical)
    if not hits:
        return None

    scored: list[tuple[float, str, str, str, str, str]] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        vid_id = str(hit.get("id") or "").strip()
        media_key = f"coverr_v:{vid_id}"
        if not vid_id or media_key in used_keys:
            continue
        urls = hit.get("urls") if isinstance(hit.get("urls"), dict) else {}
        chosen = str(urls.get("mp4") or urls.get("mp4_download") or urls.get("mp4_preview") or "").strip()
        if not chosen.startswith("http"):
            continue
        title = str(hit.get("title") or f"Coverr Video {vid_id}").strip()[:120]
        desc = str(hit.get("description") or "").strip()
        tags = hit.get("tags")
        tag_str = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")
        page_url = f"https://coverr.co/videos/{vid_id}"
        ev = evaluate_media_candidate(
            candidate_text=f"{title} {desc} {tag_str} {page_url}",
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="coverr",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected coverr video {vid_id} ({title[:40]}): {ev['reason']}")
            continue
        scored.append((ev["score"], chosen, vid_id, media_key, page_url, title))

    scored.sort(key=lambda item: item[0], reverse=True)
    for score, chosen, vid_id, media_key, page_url, title in scored:
        dest = ensure_confined(assets_dir / f"coverr_v_{vid_id}.mp4", assets_dir)
        if is_valid_media_file(dest, "video") or download_to_local(chosen, dest, media_type="video"):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "video",
                "source": "coverr",
                "provider": "coverr",
                "query": query,
                "title": title,
                "author": "Coverr",
                "license": "Coverr Free License",
                "source_url": page_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "coverr",
                    "title": title,
                    "author": "Coverr",
                    "license": "Coverr Free License",
                    "url": page_url,
                },
            }
    return None


def _try_coverr_photo(
    query: str,
    api_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
    target_width: int = 1920,
    target_height: int = 1080,
) -> dict[str, Any] | None:
    """Use Coverr's high-resolution poster frame CDN URLs as still images when no video is requested."""
    if not api_key or _coverr_circuit_open:
        return None
    is_vertical = target_height > target_width
    hits = _search_coverr_hits(query, api_key, cache, is_vertical=is_vertical)
    if not hits:
        return None

    scored: list[tuple[float, str, str, str, str, str]] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        vid_id = str(hit.get("id") or "").strip()
        media_key = f"coverr_i:{vid_id}"
        if not vid_id or media_key in used_keys:
            continue
        poster = str(hit.get("poster") or hit.get("thumbnail") or "").strip()
        if not poster.startswith("http"):
            continue
        title = str(hit.get("title") or f"Coverr Frame {vid_id}").strip()[:120]
        desc = str(hit.get("description") or "").strip()
        tags = hit.get("tags")
        tag_str = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")
        page_url = f"https://coverr.co/videos/{vid_id}"
        ev = evaluate_media_candidate(
            candidate_text=f"{title} {desc} {tag_str} {page_url}",
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="coverr",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected coverr image {vid_id} ({title[:40]}): {ev['reason']}")
            continue
        scored.append((ev["score"], poster, vid_id, media_key, page_url, title))

    scored.sort(key=lambda item: item[0], reverse=True)
    for score, poster, vid_id, media_key, page_url, title in scored:
        dest = ensure_confined(assets_dir / f"coverr_i_{vid_id}.jpg", assets_dir)
        if is_valid_media_file(dest, "image") or download_to_local(poster, dest, media_type="image"):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "photo",
                "source": "coverr",
                "provider": "coverr",
                "query": query,
                "title": title,
                "author": "Coverr",
                "license": "Coverr Free License",
                "source_url": page_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "coverr",
                    "title": title,
                    "author": "Coverr",
                    "license": "Coverr Free License",
                    "url": page_url,
                },
            }
    return None


def _try_pexels_video(
    query: str,
    api_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    target_width: int,
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
) -> dict[str, Any] | None:
    if not api_key or _pexels_circuit_open:
        return None
    ck = f"pexels_vid:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://api.pexels.com/videos/search",
        params={"query": query, "orientation": "landscape", "per_page": 8},
        headers={"Authorization": api_key},
        provider="pexels",
    )
    if not data:
        return None
    scored: list[tuple[float, dict[str, Any], str, str, str, str, str]] = []
    for video in data.get("videos") or []:
        vid_id = str(video.get("id") or "")
        media_key = f"pexels_v:{vid_id}"
        if not vid_id or media_key in used_keys:
            continue
        files = video.get("video_files") or []
        hd = [
            f
            for f in files
            if int(f.get("width") or 0) >= 1280
            and int(f.get("width") or 0) > int(f.get("height") or 0)
            and str(f.get("file_type") or "").lower() == "video/mp4"
            and f.get("link")
        ]
        hd.sort(key=lambda f: abs(int(f.get("width") or 0) - target_width))
        if not hd:
            continue
        page_url = str(video.get("url") or f"https://www.pexels.com/video/{vid_id}/")
        user_obj = video.get("user") or {}
        author = str(user_obj.get("name") or "Pexels Creator").strip()[:100]
        tags_list = video.get("tags") if isinstance(video.get("tags"), list) else []
        cand_text = " ".join([page_url, " ".join(str(t) for t in tags_list), str(hd[0].get("link") or "")])
        ev = evaluate_media_candidate(
            candidate_text=cand_text,
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="pexels",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected pexels video {vid_id}: {ev['reason']}")
            continue
        scored.append((ev["score"], hd[0], vid_id, media_key, page_url, author, f"Pexels Video {vid_id}"))
    scored.sort(key=lambda item: item[0], reverse=True)
    for score, chosen_file, vid_id, media_key, page_url, author, title in scored:
        dest = ensure_confined(assets_dir / f"pexels_v_{vid_id}.mp4", assets_dir)
        if is_valid_media_file(dest, "video") or download_to_local(str(chosen_file["link"]), dest, media_type="video"):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "video",
                "source": "pexels",
                "query": query,
                "title": title,
                "author": author,
                "license": "Pexels License",
                "source_url": page_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "pexels",
                    "title": title,
                    "author": author,
                    "license": "Pexels License",
                    "url": page_url,
                },
            }
    return None


def _try_pexels_photo(
    query: str,
    api_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
) -> dict[str, Any] | None:
    if not api_key or _pexels_circuit_open:
        return None
    ck = f"pexels_img:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://api.pexels.com/v1/search",
        params={"query": query, "orientation": "landscape", "per_page": 8},
        headers={"Authorization": api_key},
        provider="pexels",
    )
    if not data:
        return None
    scored: list[tuple[float, str, str, str, str, str, str]] = []
    for photo in data.get("photos") or []:
        pid = str(photo.get("id") or "")
        media_key = f"pexels_p:{pid}"
        if not pid or media_key in used_keys:
            continue
        w, h = int(photo.get("width") or 0), int(photo.get("height") or 0)
        if w < 1000 or w <= h:
            continue
        src = photo.get("src") or {}
        url = str(src.get("large2x") or src.get("large") or src.get("original") or "")
        if not url:
            continue
        alt_text = str(photo.get("alt") or "").strip()
        page_url = str(photo.get("url") or f"https://www.pexels.com/photo/{pid}/")
        author = str(photo.get("photographer") or "Pexels Photographer").strip()[:100]
        ev = evaluate_media_candidate(
            candidate_text=f"{alt_text} {page_url}",
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="pexels",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected pexels photo {pid}: {ev['reason']}")
            continue
        scored.append((ev["score"], url, pid, media_key, page_url, author, alt_text or f"Pexels Photo {pid}"))
    scored.sort(key=lambda item: item[0], reverse=True)
    for score, url, pid, media_key, page_url, author, title in scored:
        dest = ensure_confined(assets_dir / f"pexels_p_{pid}.jpg", assets_dir)
        if is_valid_media_file(dest, "image") or download_to_local(url, dest, media_type="image"):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "photo",
                "source": "pexels",
                "query": query,
                "title": title[:120],
                "author": author,
                "license": "Pexels License",
                "source_url": page_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "pexels",
                    "title": title[:120],
                    "author": author,
                    "license": "Pexels License",
                    "url": page_url,
                },
            }
    return None


def _try_pixabay_video(
    query: str,
    api_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
) -> dict[str, Any] | None:
    if not api_key or _pixabay_circuit_open:
        return None
    ck = f"pixabay_vid:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://pixabay.com/api/videos/",
        params={"key": api_key, "q": query, "per_page": 8, "safesearch": "true"},
        provider="pixabay",
    )
    if not data:
        return None
    scored: list[tuple[float, str, str, str, str, str, str]] = []
    for hit in data.get("hits") or []:
        vid_id = str(hit.get("id") or "")
        media_key = f"pixabay_v:{vid_id}"
        if not vid_id or media_key in used_keys:
            continue
        videos = hit.get("videos") or {}
        chosen = None
        for tier in ("large", "medium"):
            cand = videos.get(tier)
            if isinstance(cand, dict) and cand.get("url"):
                w, h = int(cand.get("width") or 0), int(cand.get("height") or 0)
                if w >= 1000 and w > h:
                    chosen = str(cand["url"])
                    break
        if not chosen:
            continue
        tags = str(hit.get("tags") or "")
        page_url = str(hit.get("pageURL") or f"https://pixabay.com/videos/id-{vid_id}/")
        author = str(hit.get("user") or "Pixabay Creator").strip()[:100]
        ev = evaluate_media_candidate(
            candidate_text=f"{tags} {page_url}",
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="pixabay",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected pixabay video {vid_id} ({tags[:40]}): {ev['reason']}")
            continue
        scored.append((ev["score"], chosen, vid_id, media_key, page_url, author, tags or f"Pixabay Video {vid_id}"))
    scored.sort(key=lambda item: item[0], reverse=True)
    for score, chosen, vid_id, media_key, page_url, author, title in scored:
        dest = ensure_confined(assets_dir / f"pixabay_v_{vid_id}.mp4", assets_dir)
        if is_valid_media_file(dest, "video") or download_to_local(chosen, dest, media_type="video"):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "video",
                "source": "pixabay",
                "query": query,
                "title": title[:120],
                "author": author,
                "license": "Pixabay Content License",
                "source_url": page_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "pixabay",
                    "title": title[:120],
                    "author": author,
                    "license": "Pixabay Content License",
                    "url": page_url,
                },
            }
    return None


def _try_pixabay_photo(
    query: str,
    api_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
) -> dict[str, Any] | None:
    if not api_key or _pixabay_circuit_open:
        return None
    ck = f"pixabay_img:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://pixabay.com/api/",
        params={
            "key": api_key,
            "q": query,
            "image_type": "photo",
            "orientation": "horizontal",
            "per_page": 8,
            "safesearch": "true",
        },
        provider="pixabay",
    )
    if not data:
        return None
    scored: list[tuple[float, str, str, str, str, str, str]] = []
    for hit in data.get("hits") or []:
        pid = str(hit.get("id") or "")
        media_key = f"pixabay_p:{pid}"
        if not pid or media_key in used_keys:
            continue
        w, h = int(hit.get("imageWidth") or 0), int(hit.get("imageHeight") or 0)
        if w < 1000 or w <= h:
            continue
        url = str(hit.get("largeImageURL") or "")
        if not url:
            continue
        tags = str(hit.get("tags") or "")
        page_url = str(hit.get("pageURL") or f"https://pixabay.com/photos/id-{pid}/")
        author = str(hit.get("user") or "Pixabay Creator").strip()[:100]
        ev = evaluate_media_candidate(
            candidate_text=f"{tags} {page_url}",
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="pixabay",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected pixabay photo {pid} ({tags[:40]}): {ev['reason']}")
            continue
        scored.append((ev["score"], url, pid, media_key, page_url, author, tags or f"Pixabay Photo {pid}"))
    scored.sort(key=lambda item: item[0], reverse=True)
    for score, url, pid, media_key, page_url, author, title in scored:
        dest = ensure_confined(assets_dir / f"pixabay_p_{pid}.jpg", assets_dir)
        if is_valid_media_file(dest, "image") or download_to_local(url, dest, media_type="image"):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "photo",
                "source": "pixabay",
                "query": query,
                "title": title[:120],
                "author": author,
                "license": "Pixabay Content License",
                "source_url": page_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "pixabay",
                    "title": title[:120],
                    "author": author,
                    "license": "Pixabay Content License",
                    "url": page_url,
                },
            }
    return None


def _try_wikimedia_photo(
    query: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    proper_name: str = "",
    country_or_region: str = "",
    narration: str = "",
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
) -> dict[str, Any] | None:
    ck = f"wikimedia:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://commons.wikimedia.org/w/api.php",
        params={
            "action": "query",
            "generator": "search",
            "gsrnamespace": "6",
            "gsrsearch": query,
            "gsrlimit": "8",
            "prop": "imageinfo",
            "iiprop": "url|size|extmetadata",
            "iiurlwidth": "1280",
            "format": "json",
        },
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
    )
    if not data:
        return None
    pages = (data.get("query") or {}).get("pages") or {}
    if not isinstance(pages, dict):
        return None

    scored: list[tuple[float, str, str, str, str, str, str, str]] = []
    for page in pages.values():
        if not isinstance(page, dict):
            continue
        title = str(page.get("title") or "").strip()
        media_key = f"wiki:{title}"
        if not title or media_key in used_keys:
            continue
        infos = page.get("imageinfo") or []
        if not infos or not isinstance(infos[0], dict):
            continue
        info = infos[0]
        w, h = int(info.get("width") or 0), int(info.get("height") or 0)
        if w < 1000 or w <= h:
            continue
        dl_url = str(info.get("thumburl") or info.get("url") or "")
        ext = Path(urlparse(dl_url).path).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png"):
            continue

        extmeta = info.get("extmetadata") or {}
        img_desc = strip_html_tags((extmeta.get("ImageDescription") or {}).get("value") or "")
        cats = strip_html_tags((extmeta.get("Categories") or {}).get("value") or "")
        author = strip_html_tags((extmeta.get("Artist") or {}).get("value") or "Unknown author")
        license_name = strip_html_tags(
            (extmeta.get("LicenseShortName") or {}).get("value")
            or (extmeta.get("UsageTerms") or {}).get("value")
            or "CC / Public Domain"
        )
        desc_url = str(info.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}")

        ev = evaluate_media_candidate(
            candidate_text=f"{title} {img_desc} {cats} {desc_url}",
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="wikimedia",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            log(f"  [filter] Rejected wikimedia '{title[:48]}': {ev['reason']}")
            continue
        scored.append((ev["score"], title, media_key, dl_url, ext, author, license_name, desc_url))

    scored.sort(key=lambda item: item[0], reverse=True)
    for score, title, media_key, dl_url, ext, author, license_name, desc_url in scored:
        digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:12]
        dest = ensure_confined(assets_dir / f"wiki_{digest}{ext}", assets_dir)
        if is_valid_media_file(dest, "image") or download_to_local(
            dl_url, dest, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, media_type="image"
        ):
            used_keys.add(media_key)
            return {
                "path": dest,
                "media_type": "photo",
                "source": "wikimedia",
                "query": query,
                "title": title,
                "author": author[:120],
                "license": license_name[:80],
                "source_url": desc_url,
                "relevance_score": score,
                "verified": True,
                "credit": {
                    "source": "wikimedia",
                    "title": title,
                    "author": author[:120],
                    "license": license_name[:80],
                    "url": desc_url,
                },
            }
    return None


NASA_TOPIC_TERMS: tuple[str, ...] = (
    "space", "nasa", "planet", "earth from", "orbit", "orbital", "satellite",
    "galaxy", "nebula", "astronaut", "rocket", "launch", "mars", "moon",
    "lunar", "solar", "eclipse", "comet", "asteroid", "hurricane", "cyclone",
    "typhoon", "atmosphere", "aurora", "telescope", "observatory", "iss",
    "spacecraft", "space station", "cosmic", "radar", "apollo", "voyager",
    "hubble", "webb", "cosmos",
)

DIAGRAM_ARCHIVE_TERMS: tuple[str, ...] = (
    "map", "diagram", "chart", "graph", "blueprint", "cross-section",
    "manuscript", "document", "artifact", "coin", "treaty", "engraving",
    "newspaper", "scroll", "historical photo", "archival",
)


RELATIONSHIP_MEDIA_TERMS: tuple[str, ...] = (
    "couple", "love", "romance", "romantic", "lovers", "dating", "date", "partner",
    "boyfriend", "girlfriend", "husband", "wife", "marriage", "wedding", "ring",
    "holding hands", "hold hands", "embrace", "hug", "hugging", "kiss", "kissing",
    "argue", "arguing", "argument", "fight", "fighting", "heartbreak", "breakup",
    "crying", "tears", "sad", "lonely", "alone", "phone", "smartphone", "text",
    "texting", "message", "cafe", "coffee", "conversation", "talking", "comfort",
    "together", "apart", "distance", "smile", "smiling", "affection", "trust",
)

RELATIONSHIP_FALLBACK_QUERIES: tuple[str, ...] = (
    "couple talking night",
    "couple holding hands sunset",
    "woman checking phone bed night",
    "couple arguing living room",
    "couple sitting apart cafe",
    "romantic couple walking park",
    "sad woman rainy window",
    "couple hugging comfort",
)


def _score_candidate_bonus(
    source: str,
    media_kind: str,
    preferred_media_type: str,
    candidate_text: str,
    anchor_phrase: str,
    is_nasa_topic: bool,
    is_diagram_or_archive: bool,
) -> float:
    """Compute contextual fit bonuses on top of evaluate_media_candidate() base score."""
    bonus = 0.0
    cand_low = str(candidate_text or "").lower()
    anchor_low = re.sub(r"\s+", " ", str(anchor_phrase or "").strip().lower())
    if anchor_low and len(anchor_low) >= 3 and anchor_low in cand_low:
        bonus += 2.0
    if not is_nasa_topic and not is_diagram_or_archive:
        rel_hits = sum(1 for term in RELATIONSHIP_MEDIA_TERMS if term in cand_low)
        if rel_hits:
            bonus += min(3.5, 1.5 * rel_hits)
        else:
            bonus -= 1.5
    if not is_diagram_or_archive and media_kind == "video":
        bonus += 3.0
    elif preferred_media_type == "image" and media_kind == "photo":
        bonus += 1.8
    if is_nasa_topic and source == "nasa":
        bonus += 2.5
    if is_diagram_or_archive and source == "wikimedia":
        bonus += 2.5
    if not is_nasa_topic and not is_diagram_or_archive and source == "coverr" and media_kind == "video":
        bonus += 1.2
    return round(bonus, 2)


def _pick_best_nasa_mp4(items: list[Any]) -> str:
    """Select the most suitable MP4 stream URL from a NASA collection.json items list."""
    mp4s = [str(u).strip() for u in items if isinstance(u, str) and u.lower().endswith(".mp4") and is_safe_https_url(u)]
    if not mp4s:
        return ""
    for suffix in ("~large.mp4", "~medium.mp4", "~mobile.mp4", "~small.mp4", "~orig.mp4"):
        for u in mp4s:
            if suffix in u.lower():
                return u
    return mp4s[0]


def _pick_best_nasa_image(items: list[Any]) -> str:
    """Select a high-res JPG/PNG URL from a NASA collection.json items list."""
    imgs = [
        str(u).strip() for u in items
        if isinstance(u, str)
        and u.lower().endswith((".jpg", ".jpeg", ".png"))
        and is_safe_https_url(u)
    ]
    if not imgs:
        return ""
    for suffix in ("~large.jpg", "~medium.jpg", "~orig.jpg", "~orig.png", "~small.jpg"):
        for u in imgs:
            if suffix in u.lower():
                return u
    return imgs[0]


def _collect_nasa_candidates(
    query: str,
    media_kind: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    proper_name: str,
    country_or_region: str,
    narration: str,
    must_include_any: list[str] | None,
    reject_if_any: list[str] | None,
) -> list[dict[str, Any]]:
    """Search NASA Image and Video Library (free, no API key, public domain) and return scored lazy candidates."""
    nasa_mt = "video" if media_kind == "video" else "image"
    ck = f"nasa_{nasa_mt}:{query.lower()}"
    data = _cached_get_json(
        cache,
        ck,
        "https://images-api.nasa.gov/search",
        params={"q": query, "media_type": nasa_mt, "page_size": 10},
        provider="nasa",
    )
    if not data:
        return []
    raw_items = ((data.get("collection") or {}).get("items")) or []
    out: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        meta_list = item.get("data") or []
        if not (meta_list and isinstance(meta_list[0], dict)):
            continue
        meta = meta_list[0]
        nasa_id = str(meta.get("nasa_id") or "").strip()
        if not nasa_id:
            continue
        prefix = "nasa_v" if nasa_mt == "video" else "nasa_i"
        media_key = f"{prefix}:{nasa_id}"
        if media_key in used_keys:
            continue
        title = str(meta.get("title") or f"NASA {nasa_id}").strip()[:120]
        desc = str(meta.get("description") or "").strip()[:360]
        keywords = meta.get("keywords")
        kw_str = " ".join(str(k) for k in keywords) if isinstance(keywords, list) else str(keywords or "")
        manifest_url = str(item.get("href") or "").strip()
        links = item.get("links") or []
        preview_url = ""
        for lnk in links:
            if isinstance(lnk, dict) and str(lnk.get("rel") or "") == "preview" and lnk.get("href"):
                preview_url = str(lnk["href"]).strip()
                break
        if nasa_mt == "video" and not manifest_url.startswith("http"):
            continue
        if nasa_mt == "image" and not (preview_url.startswith("http") or manifest_url.startswith("http")):
            continue

        cand_text = f"{title} {desc} {kw_str}"
        ev = evaluate_media_candidate(
            candidate_text=cand_text,
            proper_name=proper_name,
            country_or_region=country_or_region,
            query=query,
            narration=narration,
            source="nasa",
            must_include_any=must_include_any,
            reject_if_any=reject_if_any,
        )
        if not ev["accepted"]:
            continue

        page_url = f"https://images.nasa.gov/details/{nasa_id}"
        safe_id = sanitize_slug(nasa_id, max_len=36)

        def _make_materializer(
            _mk=media_key,
            _mt=nasa_mt,
            _prefix=prefix,
            _sid=safe_id,
            _man=manifest_url,
            _prev=preview_url,
            _title=title,
            _page=page_url,
            _score=ev["score"],
            _q=query,
        ):
            def _materialize() -> dict[str, Any] | None:
                dl_url = ""
                if _man and is_safe_https_url(_man):
                    man_ck = f"nasa_manifest:{_mk}"
                    man_data = cache.get(man_ck)
                    if not isinstance(man_data, list):
                        try:
                            import requests
                            r = requests.get(_man, timeout=HTTP_TIMEOUT)
                            if r.status_code == 200:
                                parsed = r.json()
                                if isinstance(parsed, list):
                                    man_data = parsed
                                elif isinstance(parsed, dict):
                                    man_data = (parsed.get("collection") or {}).get("items") or []
                                if isinstance(man_data, list):
                                    cache.set(man_ck, man_data)
                        except Exception:
                            man_data = None
                    if isinstance(man_data, list):
                        dl_url = _pick_best_nasa_mp4(man_data) if _mt == "video" else _pick_best_nasa_image(man_data)
                if not dl_url and _mt == "image" and _prev and is_safe_https_url(_prev):
                    dl_url = _prev
                if not dl_url:
                    return None
                ext = ".mp4" if _mt == "video" else (Path(urlparse(dl_url).path).suffix.lower() or ".jpg")
                if _mt == "image" and ext not in (".jpg", ".jpeg", ".png"):
                    ext = ".jpg"
                dest = ensure_confined(assets_dir / f"{_prefix}_{_sid}{ext}", assets_dir)
                dl_kind = "video" if _mt == "video" else "image"
                if is_valid_media_file(dest, dl_kind) or download_to_local(dl_url, dest, media_type=dl_kind):
                    used_keys.add(_mk)
                    return {
                        "path": dest,
                        "media_type": "video" if _mt == "video" else "photo",
                        "source": "nasa",
                        "provider": "nasa",
                        "query": _q,
                        "title": _title,
                        "author": "NASA",
                        "license": "Public Domain (NASA)",
                        "source_url": _page,
                        "relevance_score": _score,
                        "verified": True,
                        "credit": {
                            "source": "nasa",
                            "title": _title,
                            "author": "NASA",
                            "license": "Public Domain (NASA)",
                            "url": _page,
                        },
                    }
                return None
            return _materialize

        out.append({
            "media_key": media_key,
            "source": "nasa",
            "media_kind": "video" if nasa_mt == "video" else "photo",
            "base_score": ev["score"],
            "candidate_text": cand_text,
            "title": title,
            "query": query,
            "materialize": _make_materializer(),
        })
    return out


def _gather_all_source_candidates(
    query: str,
    coverr_key: str,
    pexels_key: str,
    pixabay_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    target_width: int,
    target_height: int,
    proper_name: str,
    country_or_region: str,
    narration: str,
    must_include_any: list[str] | None,
    reject_if_any: list[str] | None,
    preferred_media_type: str,
    is_nasa_topic: bool,
    is_diagram_or_archive: bool,
) -> list[dict[str, Any]]:
    """Collect metadata-only scored candidates from ALL enabled sources without downloading any losing files."""
    candidates: list[dict[str, Any]] = []
    is_vertical = target_height > target_width

    # 1) Coverr (video + poster image)
    if coverr_key and not _coverr_circuit_open:
        cov_hits = _search_coverr_hits(query, coverr_key, cache, is_vertical=is_vertical)
        cov_accepted = 0
        for hit in cov_hits:
            if not isinstance(hit, dict):
                continue
            vid_id = str(hit.get("id") or "").strip()
            if not vid_id:
                continue
            title = str(hit.get("title") or f"Coverr {vid_id}").strip()[:120]
            desc = str(hit.get("description") or "").strip()
            tags = hit.get("tags")
            tag_str = " ".join(str(t) for t in tags) if isinstance(tags, list) else str(tags or "")
            page_url = f"https://coverr.co/videos/{vid_id}"
            cand_text = f"{title} {desc} {tag_str} {page_url}"
            ev = evaluate_media_candidate(
                candidate_text=cand_text,
                proper_name=proper_name,
                country_or_region=country_or_region,
                query=query,
                narration=narration,
                source="coverr",
                must_include_any=must_include_any,
                reject_if_any=reject_if_any,
            )
            if not ev["accepted"]:
                continue
            cov_accepted += 1
            urls = hit.get("urls") if isinstance(hit.get("urls"), dict) else {}
            vid_url = str(urls.get("mp4") or urls.get("mp4_download") or urls.get("mp4_preview") or "").strip()
            poster_url = str(hit.get("poster") or hit.get("thumbnail") or "").strip()
            if vid_url.startswith("http") and f"coverr_v:{vid_id}" not in used_keys:
                mk = f"coverr_v:{vid_id}"
                def _cov_v(_u=vid_url, _id=vid_id, _mk=mk, _t=title, _p=page_url, _s=ev["score"], _q=query):
                    dest = ensure_confined(assets_dir / f"coverr_v_{_id}.mp4", assets_dir)
                    if is_valid_media_file(dest, "video") or download_to_local(_u, dest, media_type="video"):
                        used_keys.add(_mk)
                        return {"path": dest, "media_type": "video", "source": "coverr", "provider": "coverr", "query": _q, "title": _t, "author": "Coverr", "license": "Coverr Free License", "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "coverr", "title": _t, "author": "Coverr", "license": "Coverr Free License", "url": _p}}
                    return None
                candidates.append({"media_key": mk, "source": "coverr", "media_kind": "video", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _cov_v})
            if preferred_media_type == "image" and poster_url.startswith("http") and f"coverr_i:{vid_id}" not in used_keys:
                mk = f"coverr_i:{vid_id}"
                def _cov_i(_u=poster_url, _id=vid_id, _mk=mk, _t=title, _p=page_url, _s=ev["score"], _q=query):
                    dest = ensure_confined(assets_dir / f"coverr_i_{_id}.jpg", assets_dir)
                    if is_valid_media_file(dest, "image") or download_to_local(_u, dest, media_type="image"):
                        used_keys.add(_mk)
                        return {"path": dest, "media_type": "photo", "source": "coverr", "provider": "coverr", "query": _q, "title": _t, "author": "Coverr", "license": "Coverr Free License", "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "coverr", "title": _t, "author": "Coverr", "license": "Coverr Free License", "url": _p}}
                    return None
                candidates.append({"media_key": mk, "source": "coverr", "media_kind": "photo", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _cov_i})
        if cov_hits and cov_accepted == 0:
            log(f"  [coverr] Returned {len(cov_hits)} hit(s) for '{query[:48]}', but 0 passed relevance filter.")

    # 2) NASA Image & Video Library — ONLY for explicit space/astronomy topics (NEVER pollute relationship videos!)
    if is_nasa_topic:
        nasa_kinds = ("photo",) if is_diagram_or_archive else ("video", "photo")
        for nk in nasa_kinds:
            candidates.extend(
                _collect_nasa_candidates(
                    query, nk, cache, assets_dir, used_keys,
                    proper_name, country_or_region, narration, must_include_any, reject_if_any,
                )
            )

    # 3) Pixabay (ALWAYS query videos first unless diagram/archive; also collect photos as backup)
    if pixabay_key and not _pixabay_circuit_open:
        if not is_diagram_or_archive:
            pb_v = _cached_get_json(cache, f"pixabay_vid:{query.lower()}", "https://pixabay.com/api/videos/", params={"key": pixabay_key, "q": query, "per_page": 8, "safesearch": "true"}, provider="pixabay")
            for hit in (pb_v or {}).get("hits") or []:
                vid_id = str(hit.get("id") or "")
                mk = f"pixabay_v:{vid_id}"
                if not vid_id or mk in used_keys:
                    continue
                videos = hit.get("videos") or {}
                chosen = ""
                for tier in ("large", "medium"):
                    cand = videos.get(tier)
                    if isinstance(cand, dict) and cand.get("url") and int(cand.get("width") or 0) >= 1000 and int(cand.get("width") or 0) > int(cand.get("height") or 0):
                        chosen = str(cand["url"])
                        break
                if not chosen:
                    continue
                tags = str(hit.get("tags") or "")
                page_url = str(hit.get("pageURL") or f"https://pixabay.com/videos/id-{vid_id}/")
                author = str(hit.get("user") or "Pixabay Creator").strip()[:100]
                cand_text = f"{tags} {page_url}"
                ev = evaluate_media_candidate(cand_text, proper_name, country_or_region, query, narration, source="pixabay", must_include_any=must_include_any, reject_if_any=reject_if_any)
                if not ev["accepted"]:
                    continue
                title = (tags or f"Pixabay Video {vid_id}")[:120]
                def _pb_v(_u=chosen, _id=vid_id, _mk=mk, _t=title, _a=author, _p=page_url, _s=ev["score"], _q=query):
                    dest = ensure_confined(assets_dir / f"pixabay_v_{_id}.mp4", assets_dir)
                    if is_valid_media_file(dest, "video") or download_to_local(_u, dest, media_type="video"):
                        used_keys.add(_mk)
                        return {"path": dest, "media_type": "video", "source": "pixabay", "provider": "pixabay", "query": _q, "title": _t, "author": _a, "license": "Pixabay Content License", "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "pixabay", "title": _t, "author": _a, "license": "Pixabay Content License", "url": _p}}
                    return None
                candidates.append({"media_key": mk, "source": "pixabay", "media_kind": "video", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _pb_v})
        if preferred_media_type == "image" or is_diagram_or_archive or not any(c["media_kind"] == "video" for c in candidates):
            pb_i = _cached_get_json(cache, f"pixabay_img:{query.lower()}", "https://pixabay.com/api/", params={"key": pixabay_key, "q": query, "image_type": "photo", "orientation": "horizontal", "per_page": 8, "safesearch": "true"}, provider="pixabay")
            for hit in (pb_i or {}).get("hits") or []:
                pid = str(hit.get("id") or "")
                mk = f"pixabay_p:{pid}"
                if not pid or mk in used_keys or int(hit.get("imageWidth") or 0) < 1000 or int(hit.get("imageWidth") or 0) <= int(hit.get("imageHeight") or 0):
                    continue
                url = str(hit.get("largeImageURL") or "")
                if not url:
                    continue
                tags = str(hit.get("tags") or "")
                page_url = str(hit.get("pageURL") or f"https://pixabay.com/photos/id-{pid}/")
                author = str(hit.get("user") or "Pixabay Creator").strip()[:100]
                cand_text = f"{tags} {page_url}"
                ev = evaluate_media_candidate(cand_text, proper_name, country_or_region, query, narration, source="pixabay", must_include_any=must_include_any, reject_if_any=reject_if_any)
                if not ev["accepted"]:
                    continue
                title = (tags or f"Pixabay Photo {pid}")[:120]
                def _pb_i(_u=url, _id=pid, _mk=mk, _t=title, _a=author, _p=page_url, _s=ev["score"], _q=query):
                    dest = ensure_confined(assets_dir / f"pixabay_p_{_id}.jpg", assets_dir)
                    if is_valid_media_file(dest, "image") or download_to_local(_u, dest, media_type="image"):
                        used_keys.add(_mk)
                        return {"path": dest, "media_type": "photo", "source": "pixabay", "provider": "pixabay", "query": _q, "title": _t, "author": _a, "license": "Pixabay Content License", "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "pixabay", "title": _t, "author": _a, "license": "Pixabay Content License", "url": _p}}
                    return None
                candidates.append({"media_key": mk, "source": "pixabay", "media_kind": "photo", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _pb_i})

    # 4) Pexels (ALWAYS query videos first unless diagram/archive; also collect photos as backup)
    if pexels_key and not _pexels_circuit_open:
        if not is_diagram_or_archive:
            px_v = _cached_get_json(cache, f"pexels_vid:{query.lower()}", "https://api.pexels.com/videos/search", params={"query": query, "orientation": "landscape", "per_page": 8}, headers={"Authorization": pexels_key}, provider="pexels")
            for video in (px_v or {}).get("videos") or []:
                vid_id = str(video.get("id") or "")
                mk = f"pexels_v:{vid_id}"
                if not vid_id or mk in used_keys:
                    continue
                hd = [f for f in (video.get("video_files") or []) if int(f.get("width") or 0) >= 1280 and int(f.get("width") or 0) > int(f.get("height") or 0) and str(f.get("file_type") or "").lower() == "video/mp4" and f.get("link")]
                hd.sort(key=lambda f: abs(int(f.get("width") or 0) - target_width))
                if not hd:
                    continue
                page_url = str(video.get("url") or f"https://www.pexels.com/video/{vid_id}/")
                author = str((video.get("user") or {}).get("name") or "Pexels Creator").strip()[:100]
                tags_list = video.get("tags") if isinstance(video.get("tags"), list) else []
                cand_text = " ".join([page_url, " ".join(str(t) for t in tags_list), str(hd[0].get("link") or "")])
                ev = evaluate_media_candidate(cand_text, proper_name, country_or_region, query, narration, source="pexels", must_include_any=must_include_any, reject_if_any=reject_if_any)
                if not ev["accepted"]:
                    continue
                title = f"Pexels Video {vid_id}"
                def _px_v(_u=str(hd[0]["link"]), _id=vid_id, _mk=mk, _t=title, _a=author, _p=page_url, _s=ev["score"], _q=query):
                    dest = ensure_confined(assets_dir / f"pexels_v_{_id}.mp4", assets_dir)
                    if is_valid_media_file(dest, "video") or download_to_local(_u, dest, media_type="video"):
                        used_keys.add(_mk)
                        return {"path": dest, "media_type": "video", "source": "pexels", "provider": "pexels", "query": _q, "title": _t, "author": _a, "license": "Pexels License", "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "pexels", "title": _t, "author": _a, "license": "Pexels License", "url": _p}}
                    return None
                candidates.append({"media_key": mk, "source": "pexels", "media_kind": "video", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _px_v})
        if preferred_media_type == "image" or is_diagram_or_archive or not any(c["media_kind"] == "video" for c in candidates):
            px_i = _cached_get_json(cache, f"pexels_img:{query.lower()}", "https://api.pexels.com/v1/search", params={"query": query, "orientation": "landscape", "per_page": 8}, headers={"Authorization": pexels_key}, provider="pexels")
            for photo in (px_i or {}).get("photos") or []:
                pid = str(photo.get("id") or "")
                mk = f"pexels_p:{pid}"
                if not pid or mk in used_keys or int(photo.get("width") or 0) < 1000 or int(photo.get("width") or 0) <= int(photo.get("height") or 0):
                    continue
                src = photo.get("src") or {}
                url = str(src.get("large2x") or src.get("large") or src.get("original") or "")
                if not url:
                    continue
                alt_text = str(photo.get("alt") or "").strip()
                page_url = str(photo.get("url") or f"https://www.pexels.com/photo/{pid}/")
                author = str(photo.get("photographer") or "Pexels Photographer").strip()[:100]
                cand_text = f"{alt_text} {page_url}"
                ev = evaluate_media_candidate(cand_text, proper_name, country_or_region, query, narration, source="pexels", must_include_any=must_include_any, reject_if_any=reject_if_any)
                if not ev["accepted"]:
                    continue
                title = (alt_text or f"Pexels Photo {pid}")[:120]
                def _px_i(_u=url, _id=pid, _mk=mk, _t=title, _a=author, _p=page_url, _s=ev["score"], _q=query):
                    dest = ensure_confined(assets_dir / f"pexels_p_{_id}.jpg", assets_dir)
                    if is_valid_media_file(dest, "image") or download_to_local(_u, dest, media_type="image"):
                        used_keys.add(_mk)
                        return {"path": dest, "media_type": "photo", "source": "pexels", "provider": "pexels", "query": _q, "title": _t, "author": _a, "license": "Pexels License", "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "pexels", "title": _t, "author": _a, "license": "Pexels License", "url": _p}}
                    return None
                candidates.append({"media_key": mk, "source": "pexels", "media_kind": "photo", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _px_i})

    # 5) Wikimedia Commons (always active for archival photos, maps, diagrams, landmarks)
    wk_data = _cached_get_json(
        cache,
        f"wikimedia:{query.lower()}",
        "https://commons.wikimedia.org/w/api.php",
        params={"action": "query", "generator": "search", "gsrnamespace": "6", "gsrsearch": query, "gsrlimit": "8", "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": "1920", "format": "json"},
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
        provider="wikimedia",
    )
    pages = ((wk_data or {}).get("query") or {}).get("pages") or {}
    if isinstance(pages, dict):
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            title = str(page.get("title") or "").strip()
            mk = f"wiki:{title}"
            if not title or mk in used_keys:
                continue
            infos = page.get("imageinfo") or []
            if not infos or not isinstance(infos[0], dict):
                continue
            info = infos[0]
            w, h = int(info.get("width") or 0), int(info.get("height") or 0)
            if w < 1000 or w <= h:
                continue
            dl_url = str(info.get("thumburl") or info.get("url") or "")
            ext = Path(urlparse(dl_url).path).suffix.lower()
            if ext not in (".jpg", ".jpeg", ".png"):
                continue
            extmeta = info.get("extmetadata") or {}
            img_desc = strip_html_tags((extmeta.get("ImageDescription") or {}).get("value") or "")
            cats = strip_html_tags((extmeta.get("Categories") or {}).get("value") or "")
            author = strip_html_tags((extmeta.get("Artist") or {}).get("value") or "Unknown author")
            license_name = strip_html_tags((extmeta.get("LicenseShortName") or {}).get("value") or (extmeta.get("UsageTerms") or {}).get("value") or "CC / Public Domain")
            desc_url = str(info.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}")
            cand_text = f"{title} {img_desc} {cats} {desc_url}"
            ev = evaluate_media_candidate(cand_text, proper_name, country_or_region, query, narration, source="wikimedia", must_include_any=must_include_any, reject_if_any=reject_if_any)
            if not ev["accepted"]:
                continue
            def _wk_i(_u=dl_url, _ext=ext, _t=title, _mk=mk, _a=author[:120], _l=license_name[:80], _p=desc_url, _s=ev["score"], _q=query):
                digest = hashlib.sha1(_t.encode("utf-8")).hexdigest()[:12]
                dest = ensure_confined(assets_dir / f"wiki_{digest}{_ext}", assets_dir)
                if is_valid_media_file(dest, "image") or download_to_local(_u, dest, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, media_type="image"):
                    used_keys.add(_mk)
                    return {"path": dest, "media_type": "photo", "source": "wikimedia", "provider": "wikimedia", "query": _q, "title": _t, "author": _a, "license": _l, "source_url": _p, "relevance_score": _s, "verified": True, "credit": {"source": "wikimedia", "title": _t, "author": _a, "license": _l, "url": _p}}
                return None
            candidates.append({"media_key": mk, "source": "wikimedia", "media_kind": "photo", "base_score": ev["score"], "candidate_text": cand_text, "title": title, "query": query, "materialize": _wk_i})

    return candidates


def fetch_scene_media(
    exact_query: str,
    broad_query: str,
    pexels_key: str,
    pixabay_key: str,
    cache: ApiCache,
    assets_dir: Path,
    used_keys: set[str],
    target_width: int,
    establishing_fallback: dict[str, Any] | None = None,
    visual_mode: str = "video_preferred",
    proper_name: str = "",
    country_or_region: str = "",
    coordinates_or_context: str = "",
    search_queries: list[str] | None = None,
    narration: str = "",
    out_dir: Path | None = None,
    beat_number: int = 1,
    target_height: int = 1080,
    font_path: str | None = None,
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
    stock_queries: list[str] | None = None,
    aspect_ratio: str | None = None,
    visual_prompt: str = "",
    visual_source: str = "stock",
    fallback_state: MediaFallbackState | None = None,
    fluxnote_api_key: str | None = None,
    preferred_media_type: str = "",
    anchor_phrase: str = "",
    coverr_key: str = "",
) -> dict[str, Any] | None:
    """
    Smart multi-source best-match media resolver with AI fallback:
      1. Primary (`source: "stock"`): Scores candidates across ALL enabled sources side-by-side:
         Coverr (videos/posters), NASA Image & Video Library (public domain, no key),
         Pixabay, Pexels, and Wikimedia Commons — picking the single clip/image that best
         matches what is being spoken (`anchor_phrase`, `proper_name`, narration nouns,
         media-type match, and topic fit) before downloading.
      2. Fallback 1 (`source: "fluxnote"`): FluxNote API when `FLUXNOTE_API_KEY` is set.
      3. Fallback 2 (`source: "pollinations"`): Free no-key Pollinations.ai backstop.
      - Final safety net: clean labeled map/coordinate card (`source: "map_card"`).
    """
    effective_coverr_key = (coverr_key or os.getenv("COVERR_API_KEY", "")).strip()
    topic_probe = f"{exact_query} {anchor_phrase} {proper_name} {narration}".lower()
    is_nasa_topic = any(kw in topic_probe for kw in NASA_TOPIC_TERMS)
    is_diagram_or_archive = any(kw in f"{exact_query} {anchor_phrase}".lower() for kw in DIAGRAM_ARCHIVE_TERMS)

    queries: list[str] = []
    candidate_qs: list[str] = []
    clean_anchor = re.sub(r"\s+", " ", str(anchor_phrase or "").strip())
    if isinstance(stock_queries, list):
        candidate_qs.extend(str(x).strip() for x in stock_queries if str(x).strip())
    candidate_qs.extend([exact_query.strip(), broad_query.strip()])
    if clean_anchor and len(clean_anchor.split()) <= 5 and any(t in clean_anchor.lower() for t in RELATIONSHIP_MEDIA_TERMS):
        candidate_qs.append(clean_anchor)
    # Only inject proper_name directly into stock search when it names a concrete filmable subject (NOT abstract psychology jargon like "Zeigarnik Effect" or "Intermittent Reinforcement").
    if proper_name and (is_nasa_topic or is_diagram_or_archive or any(t in proper_name.lower() for t in RELATIONSHIP_MEDIA_TERMS)):
        if country_or_region:
            candidate_qs.append(f"{proper_name} {country_or_region}".strip())
        candidate_qs.append(proper_name.strip())
    if isinstance(search_queries, list):
        candidate_qs.extend(str(x).strip() for x in search_queries if str(x).strip())
    if not is_nasa_topic and not is_diagram_or_archive:
        rel_fb = RELATIONSHIP_FALLBACK_QUERIES[(max(1, int(beat_number)) - 1) % len(RELATIONSHIP_FALLBACK_QUERIES)]
        candidate_qs.append(rel_fb)
    for q in candidate_qs:
        if q and q.lower() not in {x.lower() for x in queries}:
            queries.append(q)
    queries = queries[:6]

    mode = str(visual_mode or "video_preferred").strip().lower()
    pref_mt = str(preferred_media_type or "").strip().lower()
    if pref_mt not in ("video", "image"):
        pref_mt = "image" if mode == "photo_motion" else "video"

    force_ai = str(visual_source or "stock").strip().lower() == "ai"
    if not force_ai:
        best_by_key: dict[str, dict[str, Any]] = {}
        # Pass 1: score across ALL available sources on top 3 focused queries
        # Pass 2 (only if nothing accepted in Pass 1): check remaining fallback queries
        query_batches = (queries[:3], queries[3:])
        for batch in query_batches:
            if not batch:
                continue
            for q in batch:
                gathered = _gather_all_source_candidates(
                    query=q,
                    coverr_key=effective_coverr_key,
                    pexels_key=pexels_key,
                    pixabay_key=pixabay_key,
                    cache=cache,
                    assets_dir=assets_dir,
                    used_keys=used_keys,
                    target_width=target_width,
                    target_height=target_height,
                    proper_name=proper_name,
                    country_or_region=country_or_region,
                    narration=narration,
                    must_include_any=must_include_any,
                    reject_if_any=reject_if_any,
                    preferred_media_type=pref_mt,
                    is_nasa_topic=is_nasa_topic,
                    is_diagram_or_archive=is_diagram_or_archive,
                )
                for cand in gathered:
                    bonus = _score_candidate_bonus(
                        source=cand["source"],
                        media_kind=cand["media_kind"],
                        preferred_media_type=pref_mt,
                        candidate_text=cand["candidate_text"],
                        anchor_phrase=anchor_phrase,
                        is_nasa_topic=is_nasa_topic,
                        is_diagram_or_archive=is_diagram_or_archive,
                    )
                    final_score = round(float(cand["base_score"]) + bonus, 2)
                    cand["final_score"] = final_score
                    existing = best_by_key.get(cand["media_key"])
                    if existing is None or final_score > existing["final_score"]:
                        best_by_key[cand["media_key"]] = cand
                # Early stop once we already have a strong VIDEO match (or strong archival photo match)
                if best_by_key:
                    strong_v = [c["final_score"] for c in best_by_key.values() if c["media_kind"] == "video"]
                    if (not is_diagram_or_archive and strong_v and max(strong_v) >= 9.0) or (
                        is_diagram_or_archive and max(c["final_score"] for c in best_by_key.values()) >= 9.0
                    ):
                        break
            if best_by_key:
                has_video = any(c["media_kind"] == "video" for c in best_by_key.values())
                if is_diagram_or_archive or has_video:
                    break

        if best_by_key:
            ranked = sorted(
                best_by_key.values(),
                key=lambda c: (0 if (not is_diagram_or_archive and c["media_kind"] == "video") else 1, -c["final_score"]),
            )
            counts: dict[str, int] = {}
            for c in ranked:
                counts[c["source"]] = counts.get(c["source"], 0) + 1
            count_summary = ", ".join(f"{src}({cnt})" for src, cnt in sorted(counts.items()))

            has_stock_video = any(c["media_kind"] == "video" for c in ranked)
            top_score = float(ranked[0]["final_score"]) if ranked else 0.0
            # When Pixabay / stock video APIs have NO matching video (and it's not a diagram/archive photo),
            # prefer generating custom Cloudflare Workers AI B-roll instead of settling for a weak/generic still photo.
            if (
                not is_diagram_or_archive
                and not has_stock_video
                and top_score < 6.0
                and has_cloudflare_configured()
            ):
                ai_state_cf = fallback_state or MediaFallbackState(
                    cache_dir=assets_dir / "ai_cache",
                    fluxnote_max=FLUXNOTE_MAX_PER_VIDEO,
                    _log_fn=log,
                )
                resolved_ar_cf = normalize_aspect_ratio(aspect_ratio, width=target_width, height=target_height)
                resolved_prompt_cf = (visual_prompt or "").strip() or build_scene_visual_prompt(
                    exact_query=exact_query,
                    narration=narration,
                    proper_name=proper_name,
                    country_or_region=country_or_region,
                )
                cf_hit = fetch_cloudflare_image(
                    prompt=resolved_prompt_cf,
                    aspect_ratio=resolved_ar_cf,
                    state=ai_state_cf,
                )
                if cf_hit is not None:
                    log(
                        f"  [cloudflare b-roll] No stock video matched '{exact_query[:44]}' "
                        f"(top photo score={top_score:.1f}); using Cloudflare Workers AI image."
                    )
                    return cf_hit

            for winner in ranked[:12]:
                hit = winner["materialize"]()
                if hit:
                    hit["relevance_score"] = winner["final_score"]
                    log(
                        f"  [media rank] Checked {len(ranked)} candidates across {count_summary} "
                        f"-> winner: {winner['source']}:{winner['media_kind']} "
                        f"(score={winner['final_score']:.1f}, base={winner['base_score']:.1f}) '{winner['title'][:52]}'"
                    )
                    return tag_stock_asset(hit)

    # Tiers 2 & 3: Cloudflare Workers AI -> FluxNote API (max 5/video) -> Pollinations.ai
    ai_state = fallback_state or MediaFallbackState(
        cache_dir=assets_dir / "ai_cache",
        fluxnote_max=FLUXNOTE_MAX_PER_VIDEO,
        _log_fn=log,
    )
    resolved_ar = normalize_aspect_ratio(aspect_ratio, width=target_width, height=target_height)
    resolved_prompt = (visual_prompt or "").strip() or build_scene_visual_prompt(
        exact_query=exact_query,
        narration=narration,
        proper_name=proper_name,
        country_or_region=country_or_region,
    )
    ai_hit = resolve_ai_fallback(
        prompt=resolved_prompt,
        aspect_ratio=resolved_ar,
        state=ai_state,
        fluxnote_api_key=fluxnote_api_key,
    )
    if ai_hit is not None:
        return ai_hit

    # Clean labeled map/coordinate fallback card (never random off-topic stock!)
    card_dir = (out_dir / "work" / "map_cards") if out_dir else (assets_dir / "map_cards")
    card_jpg = card_dir / f"map_card_b{beat_number:03d}.jpg"
    card_label = proper_name or exact_query or "Verified Location"
    card_region = country_or_region or "Geographic Archive"
    card_coords = coordinates_or_context or card_region
    rendered = render_map_coordinate_card(
        out_jpg=card_jpg,
        proper_name=card_label,
        country_or_region=card_region,
        coordinates_or_context=card_coords,
        sublabel=f"Beat {beat_number} — Grounded Location Fallback",
        width=target_width,
        height=target_height,
        font_path=font_path,
    )
    if rendered is not None:
        log(f"  [map_card] No verified stock match passed filter for '{card_label}' — generated labeled coordinate card.")
        return {
            "path": rendered,
            "media_type": "photo",
            "source": "map_card",
            "query": exact_query,
            "title": f"Location Card: {card_label}",
            "author": "Generated Cartographic Card (FFmpeg)",
            "license": "Original / Generated",
            "source_url": "",
            "relevance_score": 0.0,
            "verified": False,
            "credit": {
                "source": "map_card",
                "title": f"Location Card: {card_label}",
                "author": "Generated Cartographic Card (FFmpeg)",
                "license": "Original / Generated",
                "url": "local",
            },
        }
    return None


def resolve_sfx_cue(
    sfx_tag: str,
    sfx_dir: Path,
    freesound_key: str,
    cache: ApiCache,
) -> Path | None:
    """Resolve an SFX cue from local ./assets/sfx/ or optional Freesound APIv2 fallback."""
    tag = re.sub(r"[^a-z0-9_]+", "_", str(sfx_tag or "none").strip().lower()).strip("_")
    # chapter_boom is placed precisely at chapter transition timestamps inside
    # finalize_with_subtitles_and_ducked_bgm(); skip per-scene mixing to avoid double-play.
    if not tag or tag in ("none", "chapter_boom"):
        return None
    if sfx_dir.is_dir():
        for ext in (".mp3", ".wav", ".ogg", ".m4a"):
            cand = sfx_dir / f"{tag}{ext}"
            if cand.is_file() and cand.stat().st_size > 1024:
                return cand
    # Try Wikimedia Commons public-domain/CC0 audio before Freesound
    try:
        wiki_sfx = fetch_wikimedia_sfx(tag, sfx_dir, max_duration_sec=3.5)
        if wiki_sfx is not None and wiki_sfx.is_file():
            log(f"  [sfx] Cached Wikimedia Commons cue '{tag}' -> {wiki_sfx.name}")
            return wiki_sfx
    except Exception:
        pass
    if not freesound_key or _freesound_circuit_open:
        return None

    search_q = tag.replace("_", " ")
    data = _cached_get_json(
        cache,
        f"freesound:{search_q}",
        "https://freesound.org/apiv2/search/text/",
        params={
            "query": search_q,
            "fields": "id,name,previews,duration",
            "filter": "duration:[0.2 TO 4.0]",
            "page_size": 3,
            "token": freesound_key,
        },
        provider="freesound",
    )
    if not data:
        return None
    for item in data.get("results") or []:
        previews = item.get("previews") or {}
        preview_url = str(previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or "")
        if not preview_url:
            continue
        dest = ensure_confined(sfx_dir / f"{tag}.mp3", sfx_dir)
        if download_to_local(preview_url, dest, media_type="audio"):
            log(f"  [sfx] Cached Freesound cue '{tag}' -> {dest.name}")
            return dest
    return None


# ---------------------------------------------------------------------------
# Voiceover, subtitles, and mood-matched background music
# ---------------------------------------------------------------------------

def probe_duration(media_path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return max(0.5, float(result.stdout.strip()))


def split_narration_sentences(text: str) -> list[str]:
    """Split documentary narration into short spoken sentences (max 22 words) without breaking abbreviations/decimals."""
    return split_short_sentences_guard(text, max_words=MAX_SENTENCE_GUARD_WORDS)


def concat_audio_with_silence(
    part_files: list[Path],
    out_mp3: Path,
    sentence_pause_sec: float = SENTENCE_PAUSE_SEC,
    leading_silence_sec: float = 0.0,
) -> list[float]:
    """Join voiceover parts with exact FFmpeg silence gaps (0.4s between sentences, 1.0s before chapters).

    Returns the exact start offset (seconds) of each voiceover part inside `out_mp3`.
    """
    if not part_files:
        raise ValueError("concat_audio_with_silence requires at least one audio part.")

    durations = [probe_duration(p) for p in part_files]
    lead = max(0.0, float(leading_silence_sec))
    gap = max(0.0, float(sentence_pause_sec))

    # Fast path: single sentence with no leading chapter pause
    if len(part_files) == 1 and lead < 0.01:
        if part_files[0].resolve() != out_mp3.resolve():
            shutil.copyfile(part_files[0], out_mp3)
        return [0.0]

    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    cmd: list[str] = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    for p in part_files:
        cmd.extend(["-i", str(p)])

    filter_parts: list[str] = []
    concat_labels: list[str] = []
    cursor = 0.0
    part_offsets: list[float] = []

    if lead >= 0.01:
        filter_parts.append(
            f"anullsrc=channel_layout=stereo:sample_rate=48000:d={lead:.3f},{a_norm},asetpts=PTS-STARTPTS[sil_lead]"
        )
        concat_labels.append("[sil_lead]")
        cursor += lead

    for i, (dur) in enumerate(durations):
        part_offsets.append(cursor)
        filter_parts.append(f"[{i}:a]{a_norm},asetpts=PTS-STARTPTS[sp{i}]")
        concat_labels.append(f"[sp{i}]")
        cursor += dur
        if i < len(durations) - 1 and gap >= 0.01:
            filter_parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate=48000:d={gap:.3f},{a_norm},asetpts=PTS-STARTPTS[sil_{i}]"
            )
            concat_labels.append(f"[sil_{i}]")
            cursor += gap

    filter_parts.append(f"{''.join(concat_labels)}concat=n={len(concat_labels)}:v=0:a=1,{a_norm}[aout]")
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[aout]",
        "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        str(out_mp3),
    ])
    run_ffmpeg(cmd, context=f"concat_vo({out_mp3.name})")
    return part_offsets


def _build_edge_tts_communicate(
    edge_tts_mod: Any,
    text: str,
    voice: str,
    rate: str = EDGE_TTS_RATE,
    pitch: str = EDGE_TTS_PITCH,
) -> Any:
    import inspect

    kwargs: dict[str, Any] = {"text": text, "voice": voice}
    try:
        params = inspect.signature(edge_tts_mod.Communicate.__init__).parameters
        if "rate" in params and rate:
            kwargs["rate"] = rate
        if "pitch" in params and pitch:
            kwargs["pitch"] = pitch
        if "boundary" in params:
            kwargs["boundary"] = "WordBoundary"
        if "max_retries" in params:
            kwargs["max_retries"] = 2
        if "retry_delay" in params:
            kwargs["retry_delay"] = 2.0
    except Exception:
        pass
    return edge_tts_mod.Communicate(**kwargs)


def _synthesize_gtts_fallback(text: str, out_mp3: Path) -> bool:
    """Free HTTPS TTS fallback (zero API key) when Edge-TTS WebSockets are blocked/rate-limited."""
    try:
        from gtts import gTTS

        raw_mp3 = out_mp3.with_suffix(".gtts_raw.mp3")
        tts = gTTS(text=text, lang="en", tld="com", slow=False)
        tts.save(str(raw_mp3))
        if not (raw_mp3.is_file() and raw_mp3.stat().st_size > 1024):
            raw_mp3.unlink(missing_ok=True)
            return False
        # Clean slightly faster natural documentary cadence & normalize to 48kHz stereo MP3
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(raw_mp3),
                "-af", "atempo=1.08,highpass=f=80",
                "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                str(out_mp3),
            ],
            check=True,
        )
        raw_mp3.unlink(missing_ok=True)
        return out_mp3.is_file() and out_mp3.stat().st_size > 1024
    except Exception as exc:
        log(f"  [TTS fallback error] gTTS failed: {exc}")
        return False


def _check_voice_audio_health(audio_path: Path, spoken_text: str, leading_silence_sec: float = 0.0) -> tuple[bool, str]:
    """Quality & truncation gate: reject missing, tiny, silent (max_volume <= -48 dB), or truncated audio."""
    return check_audio_health_gate(
        audio_path,
        spoken_text,
        leading_silence_sec=leading_silence_sec,
        silent_max_db=SILENT_MAX_VOLUME_DB,
    )


def _detect_long_silences(media_path: Path, noise_db: float = -48.0, min_dur_sec: float = 3.2) -> list[tuple[float, float]]:
    """Detect unexpectedly long dead-silence gaps in the stitched voiceover track."""
    gaps: list[tuple[float, float]] = []
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-i", str(media_path),
                "-af", f"silencedetect=noise={noise_db}dB:d={min_dur_sec:.2f}",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        start_t: float | None = None
        for line in (res.stderr or "").splitlines():
            ms = re.search(r"silence_start:\s*(-?\d+(?:\.\d+)?)", line)
            me = re.search(r"silence_end:\s*(-?\d+(?:\.\d+)?)", line)
            if ms:
                start_t = float(ms.group(1))
            elif me and start_t is not None:
                gaps.append((start_t, float(me.group(1))))
                start_t = None
    except Exception:
        pass
    return gaps


def _realign_cues_to_stitched_timeline(
    beat_cues: list[list[tuple[float, float, str]]],
    stitch_offsets: list[dict[str, Any]],
    fallback_starts: list[float],
    stitched_total_dur: float,
) -> list[tuple[float, float, str]]:
    """
    Shift every beat's caption cues onto the REAL post-xfade stitched timeline
    and clamp strictly <= `stitched_total_dur` so captions NEVER drift past or outlive the voiceover.
    """
    offset_map = {int(o["index"]): float(o["offset"]) for o in (stitch_offsets or [])}
    out: list[tuple[float, float, str]] = []
    for i, cues in enumerate(beat_cues):
        if i == 0:
            beat_start = 0.0
        elif i in offset_map:
            beat_start = offset_map[i]
        elif i < len(fallback_starts):
            beat_start = fallback_starts[i]
        else:
            beat_start = 0.0
        # Never allow beat captions to extend past the start of the next stitched beat
        next_start = offset_map.get(i + 1)
        beat_cap = min(stitched_total_dur, next_start) if next_start is not None else stitched_total_dur
        for rel_st, rel_en, txt in cues:
            st = max(0.0, beat_start + float(rel_st))
            en = max(st + 0.15, beat_start + float(rel_en))
            if st >= max(0.0, beat_cap - 0.08):
                continue
            en = min(en, beat_cap)
            if en > st + 0.05 and str(txt).strip():
                out.append((st, en, str(txt)))
    return out


async def _try_edge_tts_single(
    edge_tts_mod: Any,
    text: str,
    voice: str,
    out_mp3: Path,
    rate: str = EDGE_TTS_RATE,
    pitch: str = EDGE_TTS_PITCH,
) -> list[tuple[float, float, str]]:
    communicator = _build_edge_tts_communicate(edge_tts_mod, text, voice, rate=rate, pitch=pitch)
    submaker = edge_tts_mod.SubMaker()
    cues: list[tuple[float, float, str]] = []
    tmp_mp3 = out_mp3.with_suffix(".edge.part")
    bytes_written = 0
    min_bytes = max(1536, len(re.findall(r"[A-Za-z0-9']+", text)) * 350)
    try:
        with tmp_mp3.open("wb") as audio_fh:
            async for chunk in communicator.stream():
                if chunk.get("type") == "audio":
                    data = chunk["data"]
                    audio_fh.write(data)
                    bytes_written += len(data)
                elif chunk.get("type") in ("WordBoundary", "SentenceBoundary"):
                    try:
                        submaker.feed(chunk)
                    except Exception:
                        pass
        if bytes_written < min_bytes:
            tmp_mp3.unlink(missing_ok=True)
            raise RuntimeError(f"Edge-TTS voice '{voice}' returned truncated audio ({bytes_written} < {min_bytes} bytes).")
        tmp_mp3.replace(out_mp3)
    except Exception:
        tmp_mp3.unlink(missing_ok=True)
        raise

    try:
        srt_text = submaker.get_srt() if hasattr(submaker, "get_srt") else submaker.generate_subs()
        for block in re.split(r"\n\s*\n", srt_text.strip()):
            lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
            if len(lines) < 3 or "-->" not in lines[1]:
                continue
            start_s, end_s = [p.strip() for p in lines[1].split("-->", 1)]
            def _to_sec(ts: str) -> float:
                h, m, rest = ts.replace(",", ".").split(":")
                return int(h) * 3600 + int(m) * 60 + float(rest)
            txt = " ".join(lines[2:])
            if txt:
                cues.append((_to_sec(start_s), _to_sec(end_s), txt))
    except Exception:
        cues = []
    return cues


_kokoro_disabled_for_run = False
_kokoro_active_voice = ""


def _scene_chapter_number(scene: dict[str, Any], default: int = 1) -> int:
    """Parse chapter_number WITHOUT turning explicit hook beat `0` into `1`."""
    raw = scene.get("chapter_number")
    if raw is None or str(raw).strip() == "":
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(default)


def _apply_silenceremove_in_place(audio_mp3: Path, leading_silence_sec: float = 0.0) -> None:
    """Trim dead air from fallback Edge-TTS/gTTS audio so Long-form cadence stays tight & human."""
    from kokoro_tts import KOKORO_SILENCEREMOVE_FILTER

    if not audio_mp3.is_file() or audio_mp3.stat().st_size < 1024:
        return
    tmp_out = audio_mp3.with_name(f"{audio_mp3.stem}.trim.mp3")
    lead = max(0.0, float(leading_silence_sec))
    af = [KOKORO_SILENCEREMOVE_FILTER, "aresample=48000:async=1:first_pts=0", "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"]
    if lead >= 0.01:
        lead_ms = int(round(lead * 1000))
        af.append(f"adelay={lead_ms}|{lead_ms}")
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(audio_mp3),
                "-af", ",".join(af),
                "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                str(tmp_out),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 1024:
            tmp_out.replace(audio_mp3)
        else:
            tmp_out.unlink(missing_ok=True)
    except Exception:
        tmp_out.unlink(missing_ok=True)


async def synthesize_voiceover_with_cues(
    text: str,
    voice: str,
    out_mp3: Path,
    rate: str = EDGE_TTS_RATE,
    pitch: str = EDGE_TTS_PITCH,
    sentence_pause_sec: float = SENTENCE_PAUSE_SEC,
    leading_silence_sec: float = 0.0,
    caption_text: str = "",
    beat_label: str = "",
) -> list[tuple[float, float, str]]:
    """Generate human-sounding Long-form voiceover per FULL beat via Kokoro-ONNX + FFmpeg silenceremove.

    `edge-tts` is removed from the primary path so the pipeline never silently falls back to flat robotic
    output. Legacy Edge-TTS/gTTS fallback is only used when `ALLOW_LEGACY_EDGE_TTS=1` is explicitly set.
    """
    global _edge_tts_circuit_open, _edge_tts_consecutive_failures, _edge_tts_working_voice
    global _kokoro_disabled_for_run, _kokoro_active_voice

    spoken_text = str(text or "").strip()
    display_text = str(caption_text or spoken_text).strip()
    if not spoken_text:
        raise ValueError("Cannot synthesize empty narration text.")

    allow_legacy_edge = os.getenv("ALLOW_LEGACY_EDGE_TTS", "").strip() == "1"
    tts_engine = os.getenv("LONG_TTS_ENGINE", "kokoro").strip().lower()
    if tts_engine not in ("legacy-edge", "edge-tts") and not _kokoro_disabled_for_run:
        kokoro_voice = resolve_kokoro_voice(voice)
        kokoro_speed = resolve_kokoro_speed(None)
        if is_kokoro_installed():
            try:
                loop = asyncio.get_running_loop()
                meta = await loop.run_in_executor(
                    None,
                    lambda: synthesize_kokoro_beat(
                        tts_text=spoken_text,
                        caption_text=display_text,
                        out_mp3=out_mp3,
                        voice=kokoro_voice,
                        speed=kokoro_speed,
                        leading_silence_sec=leading_silence_sec,
                        apply_vocal_chain=False,
                        allow_download=True,
                        log_fn=log,
                        beat_label=beat_label,
                    ),
                )
                healthy_k, reason_k = _check_voice_audio_health(out_mp3, display_text, leading_silence_sec=leading_silence_sec)
                if healthy_k:
                    _kokoro_active_voice = f"kokoro:{meta['voice']}@{meta['speed']:.2f}"
                    verified_dur = probe_duration(out_mp3)
                    return clamp_caption_cues(meta["cues"], verified_dur)
                out_mp3.unlink(missing_ok=True)
                raise RuntimeError(f"Kokoro-ONNX health check failed: {reason_k}")
            except Exception as exc:
                if not allow_legacy_edge:
                    raise RuntimeError(
                        f"Kokoro-ONNX synthesis failed (edge-tts disabled from primary path): {exc}"
                    ) from exc
                _kokoro_disabled_for_run = True
                log(f"  [TTS] ALLOW_LEGACY_EDGE_TTS=1 enabled; falling back after Kokoro error ({str(exc)[:180]})...")
        else:
            if not allow_legacy_edge:
                raise RuntimeError(
                    "kokoro-onnx or soundfile is not installed (edge-tts disabled from primary path). "
                    "Install pipeline/requirements.txt or set ALLOW_LEGACY_EDGE_TTS=1 explicitly."
                )
            _kokoro_disabled_for_run = True
            log("  [TTS] ALLOW_LEGACY_EDGE_TTS=1 enabled; kokoro-onnx missing, falling back to legacy Edge-TTS...")
    elif not allow_legacy_edge:
        raise RuntimeError(
            "Kokoro-ONNX is required (edge-tts disabled from primary path). Set ALLOW_LEGACY_EDGE_TTS=1 to opt into legacy fallback."
        )

    sentences = split_narration_sentences(spoken_text)
    if not sentences:
        raise ValueError("Cannot synthesize empty narration text.")

    last_err: Exception | None = None
    if not _edge_tts_circuit_open:
        try:
            import edge_tts

            voices_to_try: list[str] = []
            ordered_cands = (
                (_edge_tts_working_voice, voice, *EDGE_TTS_BACKUP_VOICES)
                if _edge_tts_working_voice
                else (voice, *EDGE_TTS_BACKUP_VOICES)
            )
            for cand in ordered_cands:
                c = str(cand or "").strip()
                if c and c not in _edge_tts_bad_voices and c not in voices_to_try:
                    voices_to_try.append(c)
            if not voices_to_try:
                voices_to_try = [c for c in EDGE_TTS_BACKUP_VOICES if c]

            # Try ALL 5 configured Edge-TTS voices in exact fallback order (up to 3 attempts each)
            for candidate_voice in voices_to_try:
                for attempt in range(1, 4):
                    part_files: list[Path] = []
                    try:
                        # On retry after a full-line stall/drop, enforce <=22-word Short Sentence Guard at 48kHz stereo
                        active_sentences = (
                            split_short_sentences_guard(text, max_words=MAX_SENTENCE_GUARD_WORDS)
                            if attempt >= 2
                            else sentences
                        )
                        if len(active_sentences) == 1 and leading_silence_sec < 0.01:
                            cues = await asyncio.wait_for(
                                _try_edge_tts_single(
                                    edge_tts, active_sentences[0], candidate_voice, out_mp3, rate=rate, pitch=pitch
                                ),
                                timeout=20,
                            )
                            healthy, reason = _check_voice_audio_health(out_mp3, active_sentences[0], leading_silence_sec=0.0)
                            if not healthy:
                                out_mp3.unlink(missing_ok=True)
                                raise RuntimeError(f"Edge-TTS voice '{candidate_voice}' health check failed: {reason}")
                            verified_dur = probe_duration(out_mp3)
                            _edge_tts_consecutive_failures = 0
                            _edge_tts_voice_failures[candidate_voice] = 0
                            _edge_tts_working_voice = candidate_voice
                            await asyncio.sleep(0.08)
                            return clamp_caption_cues(cues, verified_dur)

                        per_sentence_cues: list[list[tuple[float, float, str]]] = []
                        for s_idx, sent in enumerate(active_sentences):
                            part_path = out_mp3.with_name(f"{out_mp3.stem}_s{s_idx:02d}.mp3")
                            part_files.append(part_path)
                            sc = await asyncio.wait_for(
                                _try_edge_tts_single(
                                    edge_tts, sent, candidate_voice, part_path, rate=rate, pitch=pitch
                                ),
                                timeout=18,
                            )
                            healthy_p, reason_p = _check_voice_audio_health(part_path, sent, leading_silence_sec=0.0)
                            if not healthy_p:
                                part_path.unlink(missing_ok=True)
                                raise RuntimeError(f"Edge-TTS part {s_idx+1} health check failed: {reason_p}")
                            per_sentence_cues.append(sc)

                        offsets = concat_audio_with_silence(
                            part_files=part_files,
                            out_mp3=out_mp3,
                            sentence_pause_sec=sentence_pause_sec,
                            leading_silence_sec=leading_silence_sec,
                        )
                        healthy_all, reason_all = _check_voice_audio_health(out_mp3, text, leading_silence_sec=leading_silence_sec)
                        if not healthy_all:
                            out_mp3.unlink(missing_ok=True)
                            raise RuntimeError(f"Concatenated voiceover health check failed: {reason_all}")
                        verified_dur = probe_duration(out_mp3)
                        merged_cues: list[tuple[float, float, str]] = []
                        for off, sc in zip(offsets, per_sentence_cues):
                            for st, en, txt in sc:
                                merged_cues.append((off + st, off + en, txt))

                        _edge_tts_consecutive_failures = 0
                        _edge_tts_voice_failures[candidate_voice] = 0
                        _edge_tts_working_voice = candidate_voice
                        await asyncio.sleep(0.08)
                        return clamp_caption_cues(merged_cues, verified_dur)
                    except Exception as exc:
                        last_err = exc
                        err_short = str(exc).replace("\n", " ")[:160]
                        vf = _edge_tts_voice_failures.get(candidate_voice, 0) + 1
                        _edge_tts_voice_failures[candidate_voice] = vf
                        if attempt < 3:
                            log(f"  [TTS] Edge-TTS '{candidate_voice}' attempt {attempt}/3 failed ({err_short}); retrying in 0.7s...")
                            await asyncio.sleep(0.7)
                        else:
                            log(f"  [TTS] Edge-TTS '{candidate_voice}' failed after 3 attempts ({err_short}); moving to next fallback voice...")
                            if ("1006" in err_short) or ("closed the connection" in err_short.lower()):
                                _edge_tts_bad_voices.add(candidate_voice)
                                if _edge_tts_working_voice == candidate_voice:
                                    _edge_tts_working_voice = ""
                    finally:
                        for pf in part_files:
                            pf.unlink(missing_ok=True)
        except Exception as exc:
            last_err = exc

        _edge_tts_consecutive_failures += 1
        if _edge_tts_consecutive_failures >= 5:
            _edge_tts_circuit_open = True
            log("  [TTS] All Edge-TTS voices appear blocked/rate-limited on this runner IP — switching to last-resort gTTS for rest of run.")

    log("  [TTS] Using free gTTS HTTPS fallback for narration...")
    raw_fallback = out_mp3.with_name(f"{out_mp3.stem}_gtts_raw_joined.mp3")
    if _synthesize_gtts_fallback(text, raw_fallback):
        try:
            concat_audio_with_silence(
                [raw_fallback],
                out_mp3,
                sentence_pause_sec=0.0,
                leading_silence_sec=leading_silence_sec,
            )
            _apply_silenceremove_in_place(out_mp3, leading_silence_sec=leading_silence_sec)
            ok_g, reason_g = _check_voice_audio_health(out_mp3, text, leading_silence_sec=leading_silence_sec)
            if not ok_g:
                out_mp3.unlink(missing_ok=True)
                raise RuntimeError(f"gTTS audio failed health check: {reason_g}")
            return []
        finally:
            raw_fallback.unlink(missing_ok=True)

    raise RuntimeError(f"All free TTS providers (Edge-TTS & gTTS) failed. Last Edge-TTS error: {last_err}")


def _wrap_balanced_caption(text: str, max_chars_per_line: int = 36) -> str:
    """Wrap caption text cleanly into 1 or 2 balanced lines with no awkward 1-word orphans."""
    clean = re.sub(r"\s+", " ", str(text or "").strip())
    if len(clean) <= max_chars_per_line:
        return clean
    words = clean.split()
    if len(words) <= 2:
        return clean
    mid = len(clean) / 2.0
    best_idx = max(1, len(words) // 2)
    best_score = float("inf")
    running = 0
    for i in range(1, len(words)):
        running += len(words[i - 1]) + (1 if i > 1 else 0)
        left_len = running
        right_len = len(clean) - running - 1
        # Prefer balanced lines and natural punctuation breaks
        punct_bonus = -10.0 if words[i - 1].endswith((",", ";", ":", "—", "–", ".")) else 0.0
        overflow_pen = 50.0 if max(left_len, right_len) > max_chars_per_line else 0.0
        score = abs(left_len - mid) + abs(left_len - right_len) * 0.5 + punct_bonus + overflow_pen
        if score < best_score:
            best_score = score
            best_idx = i
    left = " ".join(words[:best_idx]).strip()
    right = " ".join(words[best_idx:]).strip()
    if not right:
        return left
    return f"{left}\n{right}"


def split_caption_lines(narration: str, duration_sec: float, start_offset: float) -> list[tuple[float, float, str]]:
    """Split narration on natural clause/word boundaries for calm, readable documentary captions."""
    clean = re.sub(r"\s+", " ", str(narration or "").strip())
    if not clean:
        return []
    words = clean.split()
    total_words = len(words)
    # Build phrases of ~5–9 words targeting <= 68 chars per cue so larger captions stay 1–2 crisp lines
    chunks: list[str] = []
    cur: list[str] = []
    for w in words:
        cand = " ".join([*cur, w])
        if cur and (len(cur) >= 9 or len(cand) > 66):
            chunks.append(" ".join(cur))
            cur = [w]
            continue
        cur.append(w)
        if len(cur) >= 5 and w.endswith((".", "!", "?", ";", ":", "—")):
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        # Avoid leaving a tiny 1–2 word orphan cue at the end of a sentence
        if chunks and len(cur) <= 2 and len(chunks[-1]) + 1 + len(" ".join(cur)) <= 72:
            chunks[-1] = f"{chunks[-1]} {' '.join(cur)}"
        else:
            chunks.append(" ".join(cur))

    cursor = start_offset
    end_cap = start_offset + duration_sec
    out: list[tuple[float, float, str]] = []
    for idx, chunk in enumerate(chunks):
        frac = len(chunk.split()) / max(1, total_words)
        span = max(0.95, duration_sec * frac)
        cue_end = end_cap if idx == len(chunks) - 1 else min(end_cap, cursor + span)
        if cue_end <= cursor + 0.25:
            cue_end = min(end_cap, cursor + 0.3)
        out.append((cursor, max(cursor + 0.25, cue_end), _wrap_balanced_caption(chunk, max_chars_per_line=36)))
        cursor = cue_end
    return out


def format_ass_time(seconds: float) -> str:
    s = max(0.0, float(seconds))
    hrs = int(s // 3600)
    mins = int((s % 3600) // 60)
    secs = int(s % 60)
    cs = int(round((s - int(s)) * 100))
    if cs >= 100:
        secs += 1
        cs -= 100
    if secs >= 60:
        mins += 1
        secs -= 60
    if mins >= 60:
        hrs += 1
        mins -= 60
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def write_srt_file(cues: list[tuple[float, float, str]], out_srt: Path) -> None:
    lines: list[str] = []
    for idx, (st, en, text) in enumerate(cues, start=1):
        lines.append(str(idx))
        lines.append(f"{format_srt_time(st)} --> {format_srt_time(max(st + 0.05, en))}")
        lines.append(text.strip())
        lines.append("")
    out_srt.write_text("\n".join(lines), encoding="utf-8")


def write_ass_file(cues: list[tuple[float, float, str]], out_ass: Path, width: int = 1920, height: int = 1080) -> None:
    """Write cinema-grade documentary ASS subtitles with bold legible sizing, balanced wrapping, and crisp outlines."""
    fonts = _detect_doc_fonts()
    cap_font = fonts["caption"]
    font_size = max(62, int(round(height * 0.088)))   # ~95px @ 1080p, ~63px @ 720p — big, bold, ultra-legible
    margin_v = max(64, int(round(height * 0.075)))    # ~81px @ 1080p — clean clearance above bottom edge
    margin_lr = max(72, int(round(width * 0.06)))
    outline_w = round(max(4.0, height * 0.0046), 2)
    shadow_d = round(max(2.8, height * 0.0032), 2)
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: DocCaption,{cap_font},{font_size},&H00F4F7FA,&H00F4F7FA,&HD004060C,&H99020306,"
        f"-1,0,0,0,100,100,0.4,0,1,{outline_w},{shadow_d},2,{margin_lr},{margin_lr},{margin_v},1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    rows: list[str] = []
    for st, en, text in cues:
        end_t = max(st + 0.05, en)
        raw = str(text or "").strip()
        if not raw:
            continue
        if "\n" not in raw and len(raw) > 28:
            raw = _wrap_balanced_caption(raw, max_chars_per_line=28)
        clean = raw.replace("{", "(").replace("}", ")").replace("\n", "\\N")
        rows.append(
            f"Dialogue: 0,{format_ass_time(st)},{format_ass_time(end_t)},DocCaption,,0,0,0,,"
            f"{{\\fad(120,140)\\blur0.4}}{clean}"
        )
    out_ass.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")


def _build_bottom_scrim_png(out_png: Path, width: int, height: int) -> bool:
    """Generate a single static overlay PNG with velvety cosine-eased bottom gradient scrim,
    whisper-light top edge shade, and subtle radial 35mm optical vignette (zero per-frame CPU cost)."""
    w = max(2, int(width) - (int(width) % 2))
    h = max(2, int(height) - (int(height) % 2))
    # Bottom scrim (62%..100% -> max alpha 152/255) + top framing shade (0..14% -> max alpha 56/255)
    # + gentle radial corner vignette (outside 52% radius -> max alpha 108/255), combined cleanly via max()
    cx = w / 2.0
    cy = h / 2.0
    rx = max(1.0, cx)
    ry = max(1.0, cy)
    r_expr = f"sqrt(pow((X-{cx:.1f})/{rx:.1f}\\,2)+pow((Y-{cy:.1f})/{ry:.1f}\\,2))"
    vig_expr = f"if(gt({r_expr}\\,0.52)\\,min(108\\,108*pow(({r_expr}-0.52)/0.90\\,1.85))\\,0)"
    band_expr = (
        f"if(gt(Y\\,{h}*0.62)\\,152*pow((Y-{h}*0.62)/({h}*0.38)\\,1.65)\\,"
        f"if(lt(Y\\,{h}*0.14)\\,56*pow(1-Y/({h}*0.14)\\,1.8)\\,0))"
    )
    alpha_expr = f"min(210\\,max({band_expr}\\,{vig_expr}))"
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=0x05080F:s={w}x{h}:d=1,format=yuva420p",
        "-vf", f"geq=r=5:g=8:b=15:a='{alpha_expr}'",
        "-frames:v", "1", "-update", "1",
        str(out_png),
    ]
    try:
        run_ffmpeg(cmd, context="build_bottom_scrim_png")
        return out_png.is_file() and out_png.stat().st_size > 200
    except Exception as exc:
        log(f"Warning: bottom scrim generation skipped ({str(exc)[:140]}).")
        return False


def _ass_escape_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).replace("{", "(").replace("}", ")")


def _hex_to_ass_bgr(hex_str: str, fallback: str = "37AFD4") -> str:
    s = str(hex_str or "").strip().lstrip("#")
    if s.lower().startswith("0x"):
        s = s[2:]
    if len(s) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return fallback
    r, g, b = s[0:2], s[2:4], s[4:6]
    return f"{b}{g}{r}".upper()


def write_solo_number_cards_ass(
    out_ass: Path,
    width: int,
    height: int,
    lower_thirds: list[dict[str, Any]] | None,
    accent_hex: str = "0xD4AF37",
    total_dur: float = 0.0,
    is_numbered: bool = True,
    min_start_sec: float = 3.95,
) -> bool:
    """Render a dedicated full-screen bold number reveal card ALONE on screen before each numbered chapter.

    NEVER renders on non-listicle narrative videos (`is_numbered=False`) and NEVER renders before the opening
    topic title card finishes (`start_s >= min_start_sec`).
    """
    if not is_numbered:
        return False
    items = [it for it in (lower_thirds or []) if int(it.get("chapter_number") or 0) >= 1]
    if not items:
        return False
    fonts = _detect_doc_fonts()
    num_font = fonts["caption"]
    num_fs = max(180, int(round(height * 0.44)))  # Giant ~475px bold centered number @ 1080p
    accent_bgr = _hex_to_ass_bgr(accent_hex)
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: NumBg,{num_font},20,&H000D0705,&H000D0705,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n"
        f"Style: SoloNum,{num_font},{num_fs},&H00{accent_bgr}&,&H00{accent_bgr}&,&H4005070D,&H80000000,"
        "-1,0,0,0,100,100,4.0,0,1,3.5,8.0,5,40,40,40,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    rows: list[str] = []
    cx, cy = width // 2, height // 2
    for item in items:
        ch_n = int(item.get("chapter_number") or 0)
        if ch_n < 1:
            continue
        start_s = max(float(min_start_sec), float(item.get("num_card_start_sec") if item.get("num_card_start_sec") is not None else item.get("start_sec") or 0.0))
        dur_s = max(0.9, float(item.get("num_card_dur_sec") or CHAPTER_NUMBER_CARD_SEC))
        end_s = start_s + dur_s
        if total_dur > 0 and end_s > total_dur - 0.15:
            end_s = max(start_s + 0.6, total_dur - 0.15)
        if end_s <= start_s + 0.35:
            continue
        st_s = format_ass_time(start_s)
        en_s = format_ass_time(end_s)
        # Solid opaque dark backdrop covering the ENTIRE screen (zero clutter, zero captions behind it)
        rows.append(
            f"Dialogue: 20,{st_s},{en_s},NumBg,,0,0,0,,"
            f"{{\\pos(0,0)\\1c&H0D0705&\\1a&H00&\\fad(100,240)"
            f"\\p1}}m 0 0 l {width} 0 l {width} {height} l 0 {height}{{\\p0}}"
        )
        # ONLY the giant bold number centered on screen with smooth pop-in settle
        rows.append(
            f"Dialogue: 21,{st_s},{en_s},SoloNum,,0,0,0,,"
            f"{{\\pos({cx},{cy})\\fscx126\\fscy126\\t(0,300,\\fscx100\\fscy100)\\fad(90,220)}}{ch_n}"
        )
    if not rows:
        return False
    out_ass.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return True


def write_graphics_ass_file(
    out_ass: Path,
    width: int,
    height: int,
    lower_thirds: list[dict[str, Any]] | None = None,
    doc_title: str = "",
    opening_eyebrow: str = "DOCUMENTARY",
    total_dur: float = 0.0,
    accent_hex: str = "0xD4AF37",
) -> bool:
    """Render native libass vector motion graphics: animated opening title card & two-tier serif chapter lower-thirds.

    Uses smooth \\move, \\fad, and animated \\clip wipes — zero stiff pop-in drawboxes.
    """
    lts = list(lower_thirds or [])
    stripped_title = re.sub(r"\s+", " ", re.sub(r"#\w+", "", str(doc_title or ""))).strip(" -|:—–")
    clean_title = _ass_escape_text(stripped_title)
    show_opening = bool(clean_title) and (total_dur <= 0.0 or total_dur >= 4.0)
    if not lts and not show_opening:
        return False

    fonts = _detect_doc_fonts()
    sans = fonts["caption"]
    serif = fonts["serif"]
    mono = fonts["mono"]
    accent_bgr = _hex_to_ass_bgr(accent_hex, "37AFD4")

    title_fs = max(46, int(round(height * 0.072)))       # ~78px @ 1080p, ~52px @ 720p
    eye_open_fs = max(18, int(round(height * 0.024)))    # ~26px @ 1080p, ~17px @ 720p
    lt_eye_fs = max(14, int(round(height * 0.0165)))     # ~18px @ 1080p
    lt_head_fs = max(26, int(round(height * 0.035)))     # ~38px @ 1080p

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Shape,{sans},20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n"
        f"Style: OpenEye,{mono},{eye_open_fs},&H00{accent_bgr},&H00{accent_bgr},&HAA04060A,&H99020408,"
        "-1,0,0,0,100,100,5.5,0,1,1.4,2.4,5,80,80,40,1\n"
        f"Style: OpenTitle,{sans},{title_fs},&H00FFFFFF,&H00FFFFFF,&HCC05070D,&HBB020408,"
        "-1,0,0,0,100,100,0.4,0,1,3.2,5.0,5,110,110,40,1\n"
        f"Style: LtEye,{mono},{lt_eye_fs},&H00{accent_bgr},&H00{accent_bgr},&H00000000,&H00000000,"
        "-1,0,0,0,100,100,3.2,0,1,0,1.0,7,0,0,0,1\n"
        f"Style: LtHead,{serif},{lt_head_fs},&H00EFF4F6,&H00EFF4F6,&H9904060A,&H88020408,"
        "-1,0,0,0,100,100,0.3,0,1,0.8,1.8,7,0,0,0,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    rows: list[str] = []

    # 1) Bold front-center opening title card at 0:00 while voiceover calls out the Clickable Title
    if show_opening:
        t_start = 0.0
        t_end = min(3.8, max(2.2, total_dur - 1.5)) if total_dur > 0 else 3.8
        cx = width // 2
        cy = int(round(height * 0.52))
        wrapped_title = _wrap_balanced_caption(clean_title, max_chars_per_line=26).replace("\n", "\\N")
        num_lines = wrapped_title.count("\\N") + 1
        line_h = int(round(title_fs * 1.18))
        title_block_half = int(round(num_lines * line_h * 0.5))
        rule_half = min(int(round(width * 0.14)), max(90, int(round(width * 0.09))))
        rule_h = max(4, int(round(height * 0.0055)))
        rule_y = cy - title_block_half - int(round(height * 0.036))
        eye_y = rule_y - int(round(eye_open_fs * 1.45))

        st_s = format_ass_time(t_start)
        en_s = format_ass_time(t_end)
        # High-contrast full-screen dark backdrop so the topic stands out sharply at 0:00
        rows.append(
            f"Dialogue: 0,{st_s},{en_s},Shape,,0,0,0,,"
            f"{{\\pos(0,0)\\1c&H0D0705&\\1a&H1E&\\fad(60,460)"
            f"\\p1}}m 0 0 l {width} 0 l {width} {height} l 0 {height}{{\\p0}}"
        )
        # Topic eyebrow above bold accent rule
        rows.append(
            f"Dialogue: 2,{st_s},{en_s},OpenEye,,0,0,0,,"
            f"{{\\pos({cx},{eye_y})\\fad(80,440)}}{_ass_escape_text(opening_eyebrow).upper()}"
        )
        # Crisp expanding accent divider bar
        rows.append(
            f"Dialogue: 2,{st_s},{en_s},Shape,,0,0,0,,"
            f"{{\\pos({cx - rule_half},{rule_y})\\1c&H{accent_bgr}&\\1a&H00&\\fad(60,440)"
            f"\\clip({cx - 4},{rule_y - 2},{cx + 4},{rule_y + rule_h + 2})"
            f"\\t(0,380,\\clip({cx - rule_half},{rule_y - 2},{cx + rule_half},{rule_y + rule_h + 2}))"
            f"\\p1}}m 0 0 l {rule_half * 2} 0 l {rule_half * 2} {rule_h} l 0 {rule_h}{{\\p0}}"
        )
        # Giant bold centered Clickable Title pasted right in front of the screen
        rows.append(
            f"Dialogue: 3,{st_s},{en_s},OpenTitle,,0,0,0,,"
            f"{{\\move({cx},{cy + 10},{cx},{cy},0,260)\\fad(60,460)}}{wrapped_title}"
        )

    # 2) Animated two-tier serif chapter lower-thirds (slides + fades + animated gold wipes)
    for item in lts:
        raw_text = str(item.get("text") or "").strip()
        if not raw_text:
            continue
        start_s = max(0.0, float(item.get("start_sec") or 0.0))
        disp_s = max(1.2, min(CHAPTER_LOWER_THIRD_SEC, float(item.get("duration_sec") or CHAPTER_LOWER_THIRD_SEC)))
        end_s = start_s + disp_s
        if total_dur > 0 and end_s > total_dur - 0.5:
            end_s = max(start_s + 1.0, total_dur - 0.5)
        if end_s <= start_s + 0.4:
            continue

        m_ch = re.match(r"^(\d{1,2})\.\s*(.+)$", raw_text)
        eyebrow = f"#{int(m_ch.group(1)):02d}" if m_ch else "NEXT CHAPTER"
        rest = m_ch.group(2).strip() if m_ch else raw_text
        if " — " in rest:
            headline, region = [p.strip() for p in rest.split(" — ", 1)]
            if region:
                eyebrow = f"{eyebrow}   •   {region.upper()}" if m_ch else region.upper()
        else:
            headline = rest

        # Keep headline crisp and well-proportioned on 1080p lower-third card
        headline_disp = _ass_escape_text(headline[:58])
        eyebrow_disp = _ass_escape_text(eyebrow[:56])

        x0 = max(54, int(round(width * 0.044)))
        slide_dx = max(20, int(round(width * 0.014)))
        bar_w = max(5, int(round(height * 0.0046)))
        pad_x = max(20, int(round(height * 0.022)))
        pad_y = max(13, int(round(height * 0.015)))

        est_head_w = len(headline_disp) * lt_head_fs * 0.60
        est_eye_w = len(eyebrow_disp) * lt_eye_fs * 0.78
        panel_w = int(round(max(360, min(width * 0.66, max(est_head_w, est_eye_w) + bar_w + pad_x * 2 + 18))))
        panel_h = int(round(lt_eye_fs + lt_head_fs + pad_y * 2 + 18))
        y0 = height - max(208, int(round(height * 0.258)))

        st_s = format_ass_time(start_s)
        en_s = format_ass_time(end_s)
        tx = x0 + bar_w + pad_x
        eye_y = y0 + pad_y
        rule_y = eye_y + lt_eye_fs + 7
        head_y = rule_y + 7

        # Layer 1: Obsidian glass panel sliding gently right + fading
        rows.append(
            f"Dialogue: 1,{st_s},{en_s},Shape,,0,0,0,,"
            f"{{\\move({x0 - slide_dx},{y0},{x0},{y0},0,420)\\1c&H140C07&\\1a&H34&\\fad(300,460)"
            f"\\p1}}m 0 0 l {panel_w} 0 l {panel_w} {panel_h} l 0 {panel_h}{{\\p0}}"
        )
        # Layer 2: Subtle translucent bottom trim hairline on panel
        rows.append(
            f"Dialogue: 2,{st_s},{en_s},Shape,,0,0,0,,"
            f"{{\\move({x0 - slide_dx},{y0 + panel_h - 1},{x0},{y0 + panel_h - 1},0,420)"
            f"\\1c&H37AFD4&\\1a&H98&\\fad(320,460)"
            f"\\p1}}m 0 0 l {panel_w} 0 l {panel_w} 1 l 0 1{{\\p0}}"
        )
        # Layer 3: Animated vertical antique-gold accent bar wiping downward
        rows.append(
            f"Dialogue: 3,{st_s},{en_s},Shape,,0,0,0,,"
            f"{{\\pos({x0},{y0})\\1c&H37AFD4&\\1a&H0A&\\fad(180,460)"
            f"\\clip({x0},{y0},{x0 + bar_w + 2},{y0 + 2})"
            f"\\t(0,380,\\clip({x0},{y0},{x0 + bar_w + 2},{y0 + panel_h}))"
            f"\\p1}}m 0 0 l {bar_w} 0 l {bar_w} {panel_h} l 0 {panel_h}{{\\p0}}"
        )
        # Layer 4: Animated horizontal hairline gold rule between eyebrow & serif headline
        rule_w = max(80, panel_w - bar_w - pad_x * 2)
        rows.append(
            f"Dialogue: 3,{st_s},{en_s},Shape,,0,0,0,,"
            f"{{\\pos({tx},{rule_y})\\1c&H37AFD4&\\1a&H78&\\fad(260,440)"
            f"\\clip({tx},{rule_y - 2},{tx + 2},{rule_y + 4})"
            f"\\t(140,560,\\clip({tx},{rule_y - 2},{tx + rule_w},{rule_y + 4}))"
            f"\\p1}}m 0 0 l {rule_w} 0 l {rule_w} 1 l 0 1{{\\p0}}"
        )
        # Layer 5: Tracked uppercase gold eyebrow + location metadata
        rows.append(
            f"Dialogue: 4,{st_s},{en_s},LtEye,,0,0,0,,"
            f"{{\\move({tx - int(slide_dx * 0.7)},{eye_y},{tx},{eye_y},40,460)\\fad(320,440)\\blur0.3}}{eyebrow_disp}"
        )
        # Layer 6: Warm ivory serif headline
        rows.append(
            f"Dialogue: 4,{st_s},{en_s},LtHead,,0,0,0,,"
            f"{{\\move({tx - int(slide_dx * 0.85)},{head_y},{tx},{head_y},80,500)\\fad(360,460)\\blur0.5}}{headline_disp}"
        )

    out_ass.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return True


def _load_used_music_keys(history_file: Path = BGM_HISTORY_FILE) -> list[str]:
    if not history_file.is_file():
        return []
    try:
        raw = json.loads(history_file.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
    except Exception:
        pass
    return []


def _record_used_music_key(key: str, history_file: Path = BGM_HISTORY_FILE) -> None:
    clean = str(key or "").strip()
    if not clean:
        return
    try:
        used = [k for k in _load_used_music_keys(history_file) if k != clean]
        used.append(clean)
        history_file.parent.mkdir(parents=True, exist_ok=True)
        history_file.write_text(json.dumps(used[-BGM_HISTORY_MAX:], indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        log(f"  [music] Could not save used music history ({exc}).")


def _is_solemn_music_candidate(text: str, require_positive: bool = False) -> bool:
    """Return True only when track metadata sounds solemn/ambient and contains zero upbeat/vintage/distracting terms."""
    low = f" {str(text or '').lower()} "
    if any(bad in low for bad in NON_SOLEMN_MUSIC_TERMS):
        return False
    if require_positive:
        if _VINTAGE_YEAR_RE.search(low):
            return False
        if not any(good in low for good in SOLEMN_POSITIVE_TERMS):
            return False
    return True


def _pick_rotated_candidate(items: list[Any], key_fn, title_seed: str, used_keys: set[str]) -> Any | None:
    """Select deterministically by title seed while strictly avoiding recently used music tracks."""
    if not items:
        return None
    fresh = [it for it in items if key_fn(it) not in used_keys]
    pool = fresh if fresh else items
    digest = int(hashlib.sha1((title_seed or "doc").encode("utf-8")).hexdigest()[:8], 16)
    return pool[digest % len(pool)]


def _infer_music_mood(music_hint: str, title: str) -> str:
    combined = f"{music_hint} {title}".lower()
    if any(w in combined for w in ("terrif", "scary", "haunt", "dark", "horror", "eerie", "tense", "ominous", "mystery", "suspense", "ghost", "creepy")):
        return "solemn dark ambient suspense"
    if any(w in combined for w in ("traged", "loss", "disaster", "fallen", "extinction", "famine", "war", "siege", "funeral", "memorial")):
        return "somber tragic cello elegy"
    if any(w in combined for w in ("history", "ancient", "empire", "civilization", "king", "queen", "cinematic", "monument", "ruin")):
        return "solemn orchestral strings ambient"
    return "solemn reflective ambient underscore"


def _is_valid_audio_file(path: Path, min_duration: float = 0.5) -> bool:
    if not (path.is_file() and path.stat().st_size > 1024):
        return False
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type,sample_rate",
                "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0:
            return False
        info = json.loads(res.stdout or "{}")
        streams = info.get("streams") or []
        dur = float((info.get("format") or {}).get("duration") or 0.0)
        return len(streams) > 0 and dur >= min_duration
    except Exception:
        return False


def _download_music_if_valid(url: str, dest: Path, headers: dict[str, str] | None = None) -> bool:
    if _is_valid_audio_file(dest):
        return True
    if dest.exists():
        dest.unlink(missing_ok=True)
    if not download_to_local(url, dest, headers=headers, media_type="audio"):
        return False
    if not _is_valid_audio_file(dest):
        log(f"  [music] Downloaded file failed ffprobe audio check; discarding {dest.name}")
        dest.unlink(missing_ok=True)
        return False
    return True


def _solemn_queries_for_title(mood: str, title: str) -> list[str]:
    seed = int(hashlib.sha1(f"{mood}:{title}".encode("utf-8")).hexdigest()[:8], 16)
    rotated = [
        SOLEMN_SEARCH_QUERIES[(seed + i) % len(SOLEMN_SEARCH_QUERIES)]
        for i in range(3)
    ]
    return list(dict.fromkeys([*rotated, f"{mood} instrumental"]))


def _try_freesound_music(
    mood: str,
    title: str,
    freesound_key: str,
    cache: ApiCache,
    music_cache_dir: Path,
    used_keys: set[str],
) -> tuple[Path, dict[str, str], str] | None:
    if not freesound_key or _freesound_circuit_open:
        return None
    for query in _solemn_queries_for_title(mood, title):
        data = _cached_get_json(
            cache,
            f"freesound_music:{query.lower()}",
            "https://freesound.org/apiv2/search/text/",
            params={
                "query": query,
                "fields": "id,name,username,license,url,previews,duration,tags",
                "filter": "duration:[45 TO 480]",
                "sort": "rating_desc",
                "page_size": 15,
                "token": freesound_key,
            },
            provider="freesound",
        )
        if not data:
            continue
        candidates: list[dict[str, Any]] = []
        for item in data.get("results") or []:
            fid = str(item.get("id") or "")
            lic_l = str(item.get("license") or "").lower()
            if any(bad in lic_l for bad in ("by-nc", "nc-sa", "nc-nd", "by-nd", "noncommercial", "non-commercial", "noderivs")):
                continue
            tags_txt = " ".join(str(t) for t in (item.get("tags") or []))
            if not _is_solemn_music_candidate(f"{item.get('name') or ''} {tags_txt}", require_positive=True):
                continue
            previews = item.get("previews") or {}
            url = str(previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or "")
            if fid and url:
                candidates.append(item)
        while candidates:
            item = _pick_rotated_candidate(
                candidates,
                lambda it: f"freesound:{it.get('id')}",
                title,
                used_keys,
            )
            if item is None:
                break
            candidates.remove(item)
            fid = str(item.get("id") or "")
            previews = item.get("previews") or {}
            url = str(previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3") or "")
            dest = ensure_confined(music_cache_dir / f"freesound_bgm_{fid}.mp3", music_cache_dir)
            if _download_music_if_valid(url, dest):
                credit = {
                    "title": str(item.get("name") or f"Freesound track {fid}").strip()[:100],
                    "author": str(item.get("username") or "Freesound artist").strip()[:80],
                    "license": str(item.get("license") or "Creative Commons").strip()[:80],
                    "url": str(item.get("url") or f"https://freesound.org/s/{fid}/"),
                    "source": "Freesound",
                }
                log(f"Fetched solemn background music from Freesound: {dest.name} ({credit['title']})")
                return dest, credit, f"freesound:{fid}"
    return None


def _try_wikimedia_music(
    mood: str,
    title: str,
    cache: ApiCache,
    music_cache_dir: Path,
    used_keys: set[str],
) -> tuple[Path, dict[str, str], str] | None:
    search_terms = _solemn_queries_for_title(mood, title)
    for query in search_terms:
        data = _cached_get_json(
            cache,
            f"wikimedia_music:{query.lower()}",
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrnamespace": "6",
                "gsrsearch": f"{query} filetype:audio",
                "gsrlimit": "15",
                "prop": "imageinfo",
                "iiprop": "url|size|extmetadata|mime",
                "format": "json",
            },
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            provider="wikimedia",
        )
        if not data:
            continue
        pages = (data.get("query") or {}).get("pages") or {}
        if not isinstance(pages, dict):
            continue
        candidates: list[dict[str, Any]] = []
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            pg_title = str(page.get("title") or "").strip()
            infos = page.get("imageinfo") or []
            if not pg_title or not infos or not isinstance(infos[0], dict):
                continue
            if not _is_solemn_music_candidate(pg_title, require_positive=True):
                continue
            info = infos[0]
            url = str(info.get("url") or "")
            ext = Path(urlparse(url).path).suffix.lower()
            size = int(info.get("size") or 0)
            if ext not in (".mp3", ".ogg", ".wav") or size < 250_000 or size > 25_000_000:
                continue
            candidates.append({"page": page, "info": info, "title": pg_title, "url": url, "ext": ext})
        while candidates:
            entry = _pick_rotated_candidate(
                candidates,
                lambda e: f"wikimedia:{hashlib.sha1(e['title'].encode('utf-8')).hexdigest()[:12]}",
                title,
                used_keys,
            )
            if entry is None:
                break
            candidates.remove(entry)
            pg_title = entry["title"]
            info = entry["info"]
            digest = hashlib.sha1(pg_title.encode("utf-8")).hexdigest()[:12]
            dest = ensure_confined(music_cache_dir / f"wiki_bgm_{digest}{entry['ext']}", music_cache_dir)
            if _download_music_if_valid(entry["url"], dest, headers={"User-Agent": WIKIMEDIA_USER_AGENT}):
                extmeta = info.get("extmetadata") or {}
                author = strip_html_tags((extmeta.get("Artist") or {}).get("value") or "Wikimedia Commons")
                lic = strip_html_tags(
                    (extmeta.get("LicenseShortName") or {}).get("value")
                    or (extmeta.get("UsageTerms") or {}).get("value")
                    or "CC / Public Domain"
                )
                desc_url = str(info.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/{pg_title.replace(' ', '_')}")
                credit = {
                    "title": pg_title[:100],
                    "author": author[:80],
                    "license": lic[:80],
                    "url": desc_url,
                    "source": "Wikimedia Commons",
                }
                log(f"Fetched solemn background music from Wikimedia Commons: {dest.name} ({lic})")
                return dest, credit, f"wikimedia:{digest}"
    return None


def _try_internet_archive_music(
    mood: str,
    title: str,
    cache: ApiCache,
    music_cache_dir: Path,
    used_keys: set[str],
) -> tuple[Path, dict[str, str], str] | None:
    search_q = (
        '(solemn OR somber OR melancholic OR "dark ambient" OR elegy OR requiem OR lament OR nocturne) '
        'AND (ambient OR drone OR cello OR strings OR "minimal piano" OR underscore) '
        "AND instrumental AND mediatype:audio "
        "AND NOT collection:78rpm AND NOT collection:georgeblood "
        "AND NOT collection:oldtimeradio AND NOT collection:librivoxaudio "
        'AND NOT (jazz OR swing OR "fox trot" OR foxtrot OR dance OR "big band" OR ragtime OR "budget label" OR columbia OR victor) '
        "AND (licenseurl:*publicdomain* OR licenseurl:*creativecommons*)"
    )
    data = _cached_get_json(
        cache,
        f"archive_music:solemn:{mood.lower()}",
        "https://archive.org/advancedsearch.php",
        params={
            "q": search_q,
            "fl[]": ["identifier", "title", "creator", "subject", "description", "collection", "licenseurl"],
            "rows": "20",
            "page": "1",
            "output": "json",
            "sort[]": "downloads desc",
        },
        provider="internet_archive",
    )
    if not data:
        return None
    docs: list[dict[str, Any]] = []
    for d in (((data.get("response") or {}).get("docs")) or []):
        if not (isinstance(d, dict) and d.get("identifier")):
            continue
        col_raw = d.get("collection")
        col_txt = " ".join(str(c) for c in col_raw).lower() if isinstance(col_raw, list) else str(col_raw or "").lower()
        if any(bc in col_txt for bc in _BLOCKED_IA_COLLECTIONS):
            continue
        title_txt = str(d.get("title") or "")
        subj_raw = d.get("subject")
        subj_txt = " ".join(str(s) for s in subj_raw) if isinstance(subj_raw, list) else str(subj_raw or "")
        desc_raw = d.get("description")
        desc_txt = " ".join(str(s) for s in desc_raw) if isinstance(desc_raw, list) else str(desc_raw or "")
        creator_raw = d.get("creator")
        creator_txt = ", ".join(str(c) for c in creator_raw) if isinstance(creator_raw, list) else str(creator_raw or "")
        if _VINTAGE_YEAR_RE.search(title_txt):
            continue
        if not _is_solemn_music_candidate(f"{title_txt} {creator_txt}", require_positive=False):
            continue
        if not _is_solemn_music_candidate(f"{title_txt} {subj_txt} {desc_txt[:300]}", require_positive=True):
            continue
        docs.append(d)
    while docs:
        doc = _pick_rotated_candidate(
            docs,
            lambda d: f"ia:{d.get('identifier')}",
            title,
            used_keys,
        )
        if doc is None:
            break
        docs.remove(doc)
        ident = str(doc.get("identifier") or "").strip()
        lic_raw = str(doc.get("licenseurl") or "").lower()
        if any(bad in lic_raw for bad in ("by-nc", "nc-sa", "nc-nd", "by-nd", "noncommercial", "non-commercial", "noderivs")):
            continue
        meta = _cached_get_json(
            cache,
            f"archive_meta:{ident}",
            f"https://archive.org/metadata/{ident}",
            provider="internet_archive",
        )
        if not meta:
            continue
        mp3_files = []
        for fobj in meta.get("files") or []:
            if not isinstance(fobj, dict):
                continue
            fname = str(fobj.get("name") or "")
            if (
                not fname.lower().endswith(".mp3")
                or _VINTAGE_YEAR_RE.search(fname)
                or not _is_solemn_music_candidate(fname, require_positive=False)
            ):
                continue
            try:
                fsize = int(fobj.get("size") or 0)
            except (TypeError, ValueError):
                fsize = 0
            if 450_000 <= fsize <= 25_000_000:
                mp3_files.append(fname)
        fname = _pick_rotated_candidate(mp3_files, lambda fn: f"ia:{ident}/{fn}", title, used_keys)
        if not fname:
            continue
        dl_url = f"https://archive.org/download/{ident}/{fname.replace(' ', '%20')}"
        digest = hashlib.sha1(f"{ident}/{fname}".encode("utf-8")).hexdigest()[:12]
        dest = ensure_confined(music_cache_dir / f"ia_bgm_{digest}.mp3", music_cache_dir)
        if _download_music_if_valid(dl_url, dest):
            creator_raw = doc.get("creator")
            author = ", ".join(creator_raw) if isinstance(creator_raw, list) else str(creator_raw or "Internet Archive")
            lic = str(doc.get("licenseurl") or "Public Domain / Creative Commons")
            credit = {
                "title": str(doc.get("title") or ident).strip()[:100],
                "author": author.strip()[:80],
                "license": lic.strip()[:80],
                "url": f"https://archive.org/details/{ident}",
                "source": "Internet Archive",
            }
            log(f"Fetched solemn background music from Internet Archive: {dest.name} ({credit['title']})")
            return dest, credit, f"ia:{ident}"
    return None


def resolve_local_mood_music(music_dir: Path, mood_tag: str, used_keys: set[str] | None = None, title_seed: str = "") -> Path | None:
    """Resolve mood-matched track in `assets/music/` while rotating away from recently used files."""
    if not (music_dir.exists() and music_dir.is_dir()):
        return None
    used = used_keys or set()
    tracks = [
        p for p in sorted(music_dir.iterdir())
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS and p.stat().st_size > 4096
        and _is_solemn_music_candidate(p.stem)
    ]
    if not tracks:
        return None
    slug = re.sub(r"[^a-z0-9_]+", "_", str(mood_tag or "").strip().lower()).strip("_")
    preferred: list[Path] = []
    if slug:
        if slug in MOOD_MUSIC_MAP:
            cand = music_dir / MOOD_MUSIC_MAP[slug]
            if cand in tracks:
                preferred.append(cand)
        exact = music_dir / f"{slug}.mp3"
        if exact in tracks and exact not in preferred:
            preferred.append(exact)
        for tok in slug.split("_"):
            if tok in MOOD_MUSIC_MAP:
                cand = music_dir / MOOD_MUSIC_MAP[tok]
                if cand in tracks and cand not in preferred:
                    preferred.append(cand)
    # Prefer unused solemn tracks first so consecutive videos never repeat the exact same bed
    unused_preferred = [p for p in preferred if f"local:{p.name}" not in used]
    if unused_preferred:
        return unused_preferred[0]
    unused_all = [p for p in tracks if f"local:{p.name}" not in used]
    if unused_all:
        return _pick_rotated_candidate(unused_all, lambda p: f"local:{p.name}", title_seed, used)
    return _pick_rotated_candidate(tracks, lambda p: f"local:{p.name}", title_seed, set())


def _synthesize_solemn_score_bed(profile: dict[str, Any], out_mp3: Path) -> bool:
    """Synthesize a rich, deeply solemn 64-second minor cello/organ score with warm harmonics audible on phone & desktop speakers."""
    chords = profile["chords"]
    lpf = min(1250, int(profile["lpf"]) + 480)
    chord_parts = []
    for idx, (f0, f1, f2) in enumerate(chords):
        st = idx * 16.0
        # Smooth 16s overlapping bow swell per minor chord triad + warm octave/fifth cello overtones
        expr = (
            f"0.22*sin(2*PI*{f0:.2f}*t)+0.13*sin(2*PI*{f0 * 1.003:.2f}*t)+0.15*sin(2*PI*{f0 * 2.0:.2f}*t)+0.06*sin(2*PI*{f0 * 3.0:.2f}*t)"
            f"+0.18*sin(2*PI*{f1:.2f}*t)+0.11*sin(2*PI*{f1 * 2.0:.2f}*t)"
            f"+0.16*sin(2*PI*{f2:.2f}*t)+0.09*sin(2*PI*{f2 * 2.0:.2f}*t)"
            f"+0.06*sin(2*PI*{f0 * 0.5:.2f}*t)"
        )
        chord_parts.append((st, expr))

    inputs: list[str] = []
    filters: list[str] = []
    mix_labels: list[str] = []
    for i, (st, expr) in enumerate(chord_parts):
        inputs.extend(["-f", "lavfi", "-i", f"aevalsrc=exprs='{expr}':s=48000:d=19"])
        delay_ms = int(round(st * 1000))
        filters.append(
            f"[{i}:a]lowpass=f={lpf},highpass=f=48,"
            "afade=t=in:st=0:d=4.0:curve=qsin,afade=t=out:st=14.0:d=5.0:curve=qsin,"
            f"adelay={delay_ms}|{delay_ms},volume=0.58[ch{i}]"
        )
        mix_labels.append(f"[ch{i}]")

    air_idx = len(chord_parts)
    inputs.extend(["-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.018:seed=19:s=48000:d=64"])
    filters.append(f"[{air_idx}:a]bandpass=f=280:width_type=q:w=1.4,lowpass=f=680,volume=0.26[air]")
    mix_labels.append("[air]")
    filters.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:normalize=0,"
        "atrim=0:64,asetpts=PTS-STARTPTS,"
        "aecho=0.82:0.78:190|370|620:0.24|0.17|0.10,"
        "afade=t=in:st=0:d=2.2,afade=t=out:st=60.5:d=3.5,"
        "loudnorm=I=-16:TP=-2.0:LRA=8[out]"
    )
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(filters),
        "-map", "[out]", "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        str(out_mp3),
    ]
    subprocess.run(cmd, check=True)
    return out_mp3.is_file() and out_mp3.stat().st_size > 10_000


def select_background_music(
    music_dir: Path,
    music_hint: str,
    title: str,
    work_dir: Path,
    assets_dir: Path | None = None,
    cache: ApiCache | None = None,
    freesound_key: str = "",
) -> tuple[Path | None, dict[str, str] | None]:
    """
    Unique, solemn-only documentary music selector with rotation history (`data/used_music.json`):
      1. Unused solemn local track in `assets/music/`
      2. Freesound APIv2 solemn orchestral/cello/piano search (rotated)
      3. Wikimedia Commons solemn audio search (rotated, CC/Public Domain)
      4. Internet Archive solemn audio search (rotated, CC/Public Domain)
      5. One of 5 distinct 64-second solemn minor chord drone scores (rotated via used_music.json)
    """
    used_keys = set(_load_used_music_keys())
    mood = _infer_music_mood(music_hint, title)

    # 1. Primary: randomly select & crossfade the 5 user-supplied tracks in assets/music/ by topic mood
    try:
        avoid_local = {k.split("local:", 1)[1] for k in used_keys if k.startswith("local:")}
        mixed_mp3 = ensure_confined(work_dir / "topic_mixed_bgm.mp3", work_dir)
        mixed = build_long_music_bed(
            topic=title,
            hint=music_hint or mood,
            out_mp3=mixed_mp3,
            target_duration_sec=360.0,
            music_dir=music_dir,
            avoid_names=avoid_local,
        )
        if mixed is not None:
            for tr in mixed["tracks"]:
                _record_used_music_key(f"local:{tr}")
            log(
                f"Selected topic-matched mixed music bed (moods={','.join(mixed['moods'])}, "
                f"combined={mixed['combined']}): {' + '.join(mixed['tracks'])}"
            )
            return mixed["path"], mixed["credit"]
    except Exception as exc:
        log(f"Warning: topic music mixer fallback triggered ({exc}).")

    local_hit = resolve_local_mood_music(music_dir, music_hint or mood, used_keys=used_keys, title_seed=title)
    if local_hit is not None:
        _record_used_music_key(f"local:{local_hit.name}")
        log(f"Selected rotated solemn local music track (mood='{mood}'): {local_hit.name}")
        return local_hit, {
            "title": local_hit.name,
            "author": "Local library",
            "license": "User-supplied",
            "url": "",
            "source": "assets/music",
        }

    if assets_dir is not None and cache is not None:
        music_cache_dir = ensure_confined(assets_dir / "music", assets_dir)
        music_cache_dir.mkdir(parents=True, exist_ok=True)
        for finder in (
            lambda: _try_freesound_music(mood, title, freesound_key, cache, music_cache_dir, used_keys),
            lambda: _try_wikimedia_music(mood, title, cache, music_cache_dir, used_keys),
            lambda: _try_internet_archive_music(mood, title, cache, music_cache_dir, used_keys),
        ):
            hit = finder()
            if hit is not None:
                dest, credit, used_key = hit
                _record_used_music_key(used_key)
                return dest, credit

    # Offline fallback: rotate through 5 rich, distinct 64-second solemn minor chord scores
    chosen_profile = _pick_rotated_candidate(
        list(SOLEMN_SCORE_PROFILES),
        lambda p: f"synth:{p['id']}",
        title,
        used_keys,
    ) or SOLEMN_SCORE_PROFILES[0]
    out_mp3 = ensure_confined(work_dir / f"solemn_{chosen_profile['id']}.mp3", work_dir)
    try:
        if _synthesize_solemn_score_bed(chosen_profile, out_mp3):
            _record_used_music_key(f"synth:{chosen_profile['id']}")
            log(f"Synthesized solemn documentary score ({chosen_profile['label']}): {out_mp3.name}")
            return out_mp3, {
                "title": str(chosen_profile["label"]),
                "author": "Built-in FFmpeg solemn score",
                "license": "CC0 / Original",
                "url": "",
                "source": "ffmpeg",
            }
    except Exception as exc:
        log(f"Warning: solemn score synthesis failed ({exc}).")
    return None, None


# ---------------------------------------------------------------------------
# Anti-static FFmpeg scene rendering & assembly
# ---------------------------------------------------------------------------

def build_photo_zoompan_filter(motion: str, duration_sec: float, width: int, height: int) -> str:
    """Cinema-smooth supersampled Ken Burns motion (1.0x <-> 1.10x) with cosine ease-in-out and Lanczos scaling.

    Uses a 1.5x supersampled canvas to eliminate micro-shimmer on fine architecture, maps, and archival prints
    while keeping CPU render times fast on cloud runners.
    """
    frames = max(FPS, int(round(duration_sec * FPS)))
    denom = max(1, frames - 1)
    zoom_delta = KEN_BURNS_MAX_ZOOM - 1.0  # 0.10
    if height > width:
        sw = min(1920, max(1440, int(round(width * 1.50 / 2)) * 2))
        sh = min(3420, max(2560, int(round(height * 1.50 / 2)) * 2))
    else:
        sw = min(3420, max(2560, int(round(width * 1.50 / 2)) * 2))
        sh = min(1920, max(1440, int(round(height * 1.50 / 2)) * 2))
    # Smooth cosine ease-in-out for organic motorized-slider feel: 0.5 - 0.5*cos(PI*on/denom)
    ease = f"(0.5-0.5*cos(PI*on/{denom}))"

    if motion in ("zoom_out", "zoom_out_slow"):
        zd = zoom_delta * (0.72 if motion == "zoom_out_slow" else 1.0)
        zp = (
            f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.3f}-{zd:.3f}*{ease}':"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    elif motion == "pan_left":
        zp = (
            f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.3f}':"
            f"x='(iw-iw/zoom)*(1-{ease})':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    elif motion == "pan_right":
        zp = (
            f"zoompan=z='{KEN_BURNS_MAX_ZOOM:.3f}':"
            f"x='(iw-iw/zoom)*{ease}':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    elif motion == "shake_intense":
        zp = (
            f"zoompan=z='1.08+0.025*abs(sin(on/2.4))':"
            "x='iw/2-(iw/zoom/2)+18*sin(on*1.9)':"
            "y='ih/2-(ih/zoom/2)+12*cos(on*2.3)':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    elif motion == "drift_tl":
        zp = (
            f"zoompan=z='1.02+{(zoom_delta - 0.02):.3f}*{ease}':"
            f"x='(iw-iw/zoom)*(0.82-0.55*{ease})':y='(ih-ih/zoom)*(0.75-0.45*{ease})':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    elif motion == "drift_tr":
        zp = (
            f"zoompan=z='1.02+{(zoom_delta - 0.02):.3f}*{ease}':"
            f"x='(iw-iw/zoom)*(0.18+0.55*{ease})':y='(ih-ih/zoom)*(0.72-0.42*{ease})':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    elif motion == "zoom_in_slow":
        zp = (
            f"zoompan=z='1.0+{(zoom_delta * 0.72):.3f}*{ease}':"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    else:  # zoom_in (smooth documentary push)
        zp = (
            f"zoompan=z='1.0+{zoom_delta:.3f}*{ease}':"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={FPS}"
        )
    return (
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={sw}:{sh},{zp},fps={FPS},setsar=1,format=yuv420p"
    )


def _needs_archival_pillarbox(media_path: Path, target_w: int, target_h: int) -> bool:
    """Return True when a still image would be heavily cropped on a landscape canvas (e.g. portrait/square archival photo)."""
    if target_w <= target_h:
        return False
    meta = _probe_stream_info(media_path)
    src_w = max(1, int(meta.get("width") or 1))
    src_h = max(1, int(meta.get("height") or 1))
    src_ar = src_w / src_h
    dst_ar = target_w / max(1, target_h)
    return (src_ar / dst_ar) < 0.72


def format_chapter_lower_third(
    chapter_number: int,
    chapter_title: str,
    country_or_region: str = "",
    proper_name: str = "",
    is_numbered: bool = True,
) -> str:
    """Format a clean uppercase documentary chapter lower-third.

    Prefixes '02. ' ONLY for numbered listicles (`is_numbered=True`).
    Non-listicle stories omit numeric prefixes for clean cinematic chapter headers.
    """
    base = str(chapter_title or proper_name or f"Chapter {chapter_number}").strip()
    # Strip any leading "02." / "CH 02" prefix so we never duplicate chapter numbering
    base = re.sub(r"^(?:CH(?:APTER)?\s*)?\d+\s*[.:—–-]\s*", "", base, flags=re.IGNORECASE).strip()
    region = str(country_or_region or "").strip()
    if region and region.lower() not in base.lower():
        text = f"{base} — {region}"
    else:
        text = base
    if is_numbered and chapter_number >= 1:
        text = f"{chapter_number:02d}. {text}"
    return text.upper()[:72]


def _build_timed_lower_third_drawtext(
    title_text: str,
    start_sec: float,
    display_sec: float,
    font_path: str | None,
    height: int = 1080,
    accent_hex: str = "0xD4AF37",
    panel_bg_hex: str = "0x080D18",
    align: str = "bottom_left",
) -> str:
    """Return a refined two-tier documentary lower-third with rotating accent bar, color, and position."""
    clean = str(title_text or "").strip()
    if not clean or display_sec <= 0.4:
        return ""
    safe_font = escape_subtitles_path(Path(font_path)) if font_path else ""
    font_arg = f"fontfile='{safe_font}':" if safe_font else ""

    m_ch = re.match(r"^(\d{1,2})\.\s*(.+)$", clean)
    eyebrow = f"CHAPTER {int(m_ch.group(1)):02d}" if m_ch else "DOCUMENTARY CHAPTER"
    headline = m_ch.group(2).strip() if m_ch else clean

    st = max(0.0, float(start_sec))
    dur = max(0.5, float(display_sec))
    end = st + dur
    fade_in = min(0.45, dur * 0.22)
    fade_out = min(0.55, dur * 0.24)
    fade_out_start = end - fade_out

    alpha_expr = (
        f"if(lt(t\\,{st + fade_in:.2f})\\,(t-{st:.2f})/{fade_in:.2f}\\,"
        f"if(lt(t\\,{fade_out_start:.2f})\\,1\\,"
        f"max(0\\,({end:.2f}-t)/{fade_out:.2f})))"
    )
    enable_expr = f"between(t\\,{st:.2f}\\,{end:.2f})"

    bar_w = max(4, int(round(height * 0.0055)))
    eyebrow_fs = max(14, int(round(height * 0.0175)))
    title_fs = max(24, int(round(height * 0.032)))
    pad_x = max(14, int(round(height * 0.018)))
    pad_y = max(10, int(round(height * 0.013)))
    panel_w = max(320, min(int(round(height * 0.92)), int(round(len(headline) * title_fs * 0.64 + pad_x * 2 + 24))))
    panel_h = eyebrow_fs + title_fs + pad_y * 2 + 8

    if align == "top_left":
        x_bar = max(44, int(round(height * 0.056)))
        y_top = max(42, int(round(height * 0.068)))
    elif align == "bottom_center":
        width_est = int(round(height * 16 / 9))
        x_bar = max(44, (width_est - panel_w) // 2)
        y_top = height - max(196, int(round(height * 0.255)))
    else:
        x_bar = max(44, int(round(height * 0.056)))
        y_top = height - max(196, int(round(height * 0.255)))

    esc_eye = escape_drawtext(eyebrow)
    esc_head = escape_drawtext(headline)

    bg_box = (
        f"drawbox=x={x_bar}:y={y_top}:w={panel_w}:h={panel_h}:"
        f"color={panel_bg_hex}@0.80:t=fill:enable='{enable_expr}'"
    )
    accent_bar = (
        f"drawbox=x={x_bar}:y={y_top}:w={bar_w}:h={panel_h}:"
        f"color={accent_hex}@0.95:t=fill:enable='{enable_expr}'"
    )
    eye_txt = (
        f"drawtext={font_arg}text='{esc_eye}':fontsize={eyebrow_fs}:fontcolor={accent_hex}:"
        f"x={x_bar + bar_w + pad_x}:y={y_top + pad_y}:alpha='{alpha_expr}':enable='{enable_expr}'"
    )
    head_txt = (
        f"drawtext={font_arg}text='{esc_head}':fontsize={title_fs}:fontcolor=0xF4F6FA:"
        f"x={x_bar + bar_w + pad_x}:y={y_top + pad_y + eyebrow_fs + 6}:alpha='{alpha_expr}':enable='{enable_expr}'"
    )
    return f"{bg_box},{accent_bar},{eye_txt},{head_txt}"


def build_chapter_card_filter(
    chapter_label: str,
    chapter_title: str,
    duration_sec: float,
    show_full_card: bool,
    font_path: str | None,
    chapter_number: int = 0,
    country_or_region: str = "",
    height: int = 1080,
) -> str:
    """Build a 3.5s faded documentary lower-third drawtext filter for a single scene segment."""
    if not show_full_card or not (chapter_title or chapter_label):
        return ""
    if chapter_number >= 1:
        display_text = format_chapter_lower_third(chapter_number, chapter_title or chapter_label, country_or_region)
    else:
        lbl = str(chapter_label or "").strip()
        ttl = str(chapter_title or "").strip()
        display_text = f"{lbl} — {ttl}".strip(" —") if (lbl and ttl and lbl.lower() not in ttl.lower()) else (ttl or lbl)
        display_text = display_text.upper()[:72]
    card_dur = min(CHAPTER_LOWER_THIRD_SEC, max(1.0, duration_sec - 0.1))
    return _build_timed_lower_third_drawtext(display_text, 0.0, card_dur, font_path, height=height)


def build_chapter_lower_thirds_chain(
    lower_thirds: list[dict[str, Any]] | None,
    font_path: str | None,
    height: int = 1080,
    accent_hex: str = "0xD4AF37",
    panel_bg_hex: str = "0x080D18",
    align: str = "bottom_left",
) -> str:
    """Build chained drawtext filters for every chapter start timestamp on the final master timeline."""
    if not lower_thirds:
        return ""
    parts: list[str] = []
    for item in lower_thirds:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        start_s = max(0.0, float(item.get("start_sec") or 0.0))
        disp_s = max(1.0, min(CHAPTER_LOWER_THIRD_SEC, float(item.get("duration_sec") or CHAPTER_LOWER_THIRD_SEC)))
        flt = _build_timed_lower_third_drawtext(
            text, start_s, disp_s, font_path, height=height,
            accent_hex=accent_hex, panel_bg_hex=panel_bg_hex, align=align,
        )
        if flt:
            parts.append(flt)
    return ",".join(parts)


def ensure_chapter_transition_sfx(sfx_dir: Path, work_dir: Path) -> Path | None:
    """Return `assets/sfx/chapter_boom.mp3` (or local boom/riser/whoosh) if present,
    or deterministically synthesize a subtle low bass boom / dark riser via FFmpeg.
    """
    if sfx_dir.is_dir():
        exact_boom = sfx_dir / CHAPTER_BOOM_SFX_FILE
        if exact_boom.is_file() and exact_boom.stat().st_size > 1024 and _is_valid_audio_file(exact_boom, min_duration=0.2):
            return exact_boom
        for name in ("chapter_boom", "boom", "dark_riser", "riser", "whoosh", "transition", "swoosh"):
            for ext in (".mp3", ".wav", ".ogg", ".m4a"):
                cand = sfx_dir / f"{name}{ext}"
                if cand.is_file() and cand.stat().st_size > 1024 and _is_valid_audio_file(cand, min_duration=0.2):
                    return cand

    work_dir.mkdir(parents=True, exist_ok=True)
    out_wav = ensure_confined(work_dir / "chapter_boom.wav", work_dir)
    if out_wav.is_file() and _is_valid_audio_file(out_wav, min_duration=0.2):
        return out_wav

    # Deterministic, $0 offline documentary low bass boom + dark low-passed riser (1.6s, 48kHz stereo)
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "sine=frequency=48:duration=1.60:sample_rate=48000",
        "-f", "lavfi", "-i", "sine=frequency=72:duration=1.60:sample_rate=48000",
        "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.45:duration=1.60:seed=7:sample_rate=48000",
        "-filter_complex",
        (
            "[0:a]lowpass=f=110,afade=t=in:st=0.25:d=0.20:curve=esin,"
            "afade=t=out:st=0.45:d=1.15:curve=qsin,volume=0.70[sub];"
            "[1:a]lowpass=f=140,afade=t=in:st=0.20:d=0.18:curve=esin,"
            "afade=t=out:st=0.38:d=0.80:curve=qsin,volume=0.30[punch];"
            "[2:a]lowpass=f=320,highpass=f=45,"
            "afade=t=in:st=0.0:d=0.48:curve=esin,afade=t=out:st=0.48:d=1.05:curve=qsin,volume=0.38[riser];"
            "[sub][punch][riser]amix=inputs=3:duration=first:normalize=0,"
            "aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo[out]"
        ),
        "-map", "[out]",
        str(out_wav),
    ]
    try:
        run_ffmpeg(cmd, context="synth_chapter_boom")
        return out_wav if _is_valid_audio_file(out_wav, min_duration=0.2) else None
    except Exception as exc:
        log(f"  [sfx] Failed to synthesize chapter bass boom ({str(exc)[:140]}); continuing without transition SFX.")
        return None


def compute_xfade_offsets(
    durations: list[float],
    transitions: list[str],
    transition_durations: list[float] | None = None,
    default_fade_sec: float = INTRA_CHAPTER_XFADE_SEC,
) -> tuple[list[dict[str, Any]], float]:
    """Compute exact, deterministic FFmpeg xfade offsets and final cumulative timeline duration.

    `transitions[i]` and `transition_durations[i]` describe the transition *entering* clip `i` (i >= 1).
    """
    if not durations:
        return [], 0.0
    if len(durations) == 1:
        return [], max(0.1, float(durations[0]))

    cumulative = max(0.1, float(durations[0]))
    steps: list[dict[str, Any]] = []
    for idx in range(1, len(durations)):
        clip_dur = max(0.1, float(durations[idx]))
        trans = str(transitions[idx] if idx < len(transitions) else INTRA_CHAPTER_XFADE).lower()
        req_fade = (
            float(transition_durations[idx])
            if transition_durations and idx < len(transition_durations)
            else (CHAPTER_XFADE_SEC if trans == CHAPTER_XFADE else default_fade_sec)
        )
        # Never let an xfade exceed 35% of either adjacent stream to guarantee valid FFmpeg offsets
        safe_fade = min(max(0.0, req_fade), max(0.0, min(cumulative, clip_dur) * 0.35))
        if trans == "cut" or safe_fade < 0.08:
            steps.append({
                "index": idx,
                "transition": "cut",
                "duration": 0.0,
                "offset": round(cumulative, 3),
                "cumulative_after": round(cumulative + clip_dur, 3),
            })
            cumulative += clip_dur
        else:
            raw_trans = "dissolve" if trans == "wipeleft" else trans
            xf = (
                raw_trans
                if raw_trans in ("fade", "fadeblack", "fadegrays", "dissolve", "smoothleft", "smoothup")
                else INTRA_CHAPTER_XFADE
            )
            offset = max(0.05, cumulative - safe_fade)
            new_cum = cumulative + clip_dur - safe_fade
            steps.append({
                "index": idx,
                "transition": xf,
                "duration": round(safe_fade, 3),
                "offset": round(offset, 3),
                "cumulative_after": round(new_cum, 3),
            })
            cumulative = max(0.1, new_cum)
    return steps, round(cumulative, 3)


def render_scene_segment(
    media_path: Path,
    media_type: str,
    voice_mp3: Path,
    out_mp4: Path,
    duration_sec: float,
    tail_pad_sec: float,
    motion: str,
    width: int,
    height: int,
    chapter_label: str,
    chapter_title: str,
    show_full_card: bool,
    font_path: str | None,
    sfx_path: Path | None = None,
    chapter_number: int = 0,
    country_or_region: str = "",
    overlay: str = "none",
) -> None:
    """Normalize every scene to exact H.264/yuv420p/30fps/widthxheight + 48kHz stereo AAC before stitching."""
    total_dur = max(0.8, duration_sec + tail_pad_sec)
    card_vf = build_chapter_card_filter(
        chapter_label=chapter_label,
        chapter_title=chapter_title,
        duration_sec=total_dur,
        show_full_card=show_full_card,
        font_path=font_path,
        chapter_number=chapter_number,
        country_or_region=country_or_region,
        height=height,
    )

    ov_vf = build_ffmpeg_overlay_filter(overlay, width=width, height=height)
    is_archival_frame = False
    if media_type == "video":
        base_vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},fps={FPS},setsar=1,format=yuv420p"
        )
        if ov_vf:
            base_vf = f"{base_vf},{ov_vf},format=yuv420p"
        input_args = ["-stream_loop", "-1", "-i", str(media_path)]
    elif _needs_archival_pillarbox(media_path, width, height):
        # Museum documentary framing: blurred dark backdrop + delicate bordered full-height archival photo + gentle push
        is_archival_frame = True
        input_args = ["-loop", "1", "-framerate", str(FPS), "-i", str(media_path)]
        frames = max(FPS, int(round(total_dur * FPS)))
        denom = max(1, frames - 1)
        ease = f"(0.5-0.5*cos(PI*on/{denom}))"
        fg_h = int(round(height * 0.90))
        fg_w = int(round(width * 0.88))
        base_vf = (
            f"split=2[bg_in][fg_in];"
            f"[bg_in]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width}:{height},gblur=sigma=34,eq=brightness=-0.20:saturation=0.45[bg_blur];"
            f"[fg_in]scale={fg_w}:{fg_h}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad=iw+6:ih+6:3:3:color=0xD8D2C2@0.65[fg_framed];"
            f"[bg_blur][fg_framed]overlay=(W-w)/2:(H-h)/2:format=auto,"
            f"zoompan=z='1.0+0.065*{ease}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={FPS},fps={FPS},setsar=1,format=yuv420p"
        )
        if ov_vf:
            base_vf = f"{base_vf},{ov_vf},format=yuv420p"
    else:
        base_vf = build_photo_zoompan_filter(motion, total_dur, width, height)
        if ov_vf:
            base_vf = f"{base_vf},{ov_vf},format=yuv420p"
        input_args = ["-loop", "1", "-framerate", str(FPS), "-i", str(media_path)]

    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    has_sfx = sfx_path is not None and _is_valid_audio_file(sfx_path)
    has_source_audio = (media_type == "video") and bool(_probe_stream_info(media_path).get("has_audio"))

    mix_inputs: list[str] = []
    audio_filters: list[str] = [
        f"[1:a]{a_norm},highpass=f=75,apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[vo]"
    ]
    mix_inputs.append("[vo]")
    extra_inputs: list[str] = ["-i", str(voice_mp3)]
    next_in_idx = 2

    if has_source_audio:
        audio_filters.append(
            f"[0:a]{a_norm},volume={SOURCE_VIDEO_AUDIO_VOLUME:.2f},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[src_a]"
        )
        mix_inputs.append("[src_a]")

    if has_sfx and sfx_path is not None:
        audio_filters.append(
            f"[{next_in_idx}:a]{a_norm},lowpass=f=3800,volume={SFX_VOLUME:.2f},atrim=0:{min(total_dur, 4.0):.3f},asetpts=PTS-STARTPTS[sfx]"
        )
        mix_inputs.append("[sfx]")
        extra_inputs.extend(["-i", str(sfx_path)])
        next_in_idx += 1

    if len(mix_inputs) == 1:
        audio_filters.append(f"[vo]{a_norm}[aout]")
    else:
        audio_filters.append(
            f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=1:normalize=0,{a_norm}[aout]"
        )

    if is_archival_frame:
        v_fc = f"[0:v]{base_vf}{',' + card_vf if card_vf else ''}[vout]"
    else:
        vf = f"{base_vf},{card_vf}" if card_vf else base_vf
        v_fc = f"[0:v]{vf}[vout]"

    fc = ";".join([v_fc, *audio_filters])
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        *input_args,
        *extra_inputs,
        "-t", f"{total_dur:.3f}",
        "-filter_complex", fc,
        "-map", "[vout]",
        "-map", "[aout]",
        "-c:v", "libx264", "-preset", "superfast", "-crf", "17", "-threads", "0",
        *BT709_COLOR_TAGS,
        "-pix_fmt", "yuv420p", "-r", str(FPS), "-video_track_timescale", "90000",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        str(out_mp4),
    ]
    run_ffmpeg(cmd, context=f"render_scene({out_mp4.name})")


def _probe_stream_info(media_path: Path) -> dict[str, Any]:
    """Return video dimensions (rounded even), audio presence, and duration."""
    info: dict[str, Any] = {"width": 1920, "height": 1080, "has_audio": False, "duration": 0.5}
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_streams", "-show_format", str(media_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(result.stdout or "{}")
        streams = data.get("streams") or []
        for s in streams:
            stype = s.get("codec_type")
            if stype == "video":
                w = int(s.get("width") or 1920)
                h = int(s.get("height") or 1080)
                info["width"] = max(2, w - (w % 2))
                info["height"] = max(2, h - (h % 2))
            elif stype == "audio":
                info["has_audio"] = True
        fmt_dur = (data.get("format") or {}).get("duration")
        if fmt_dur is not None:
            info["duration"] = max(0.5, float(fmt_dur))
    except Exception:
        info["duration"] = probe_duration(media_path)
    return info


def _concat_demuxer_copy(files: list[Path], out_mp4: Path, work_dir: Path) -> None:
    """Lossless fallback stitcher for already-normalized 1080p@30fps/48kHz-stereo segments."""
    concat_txt = ensure_confined(work_dir / f"{out_mp4.stem}_concat.txt", work_dir)
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in files),
        encoding="utf-8",
    )
    run_ffmpeg(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c", "copy", str(out_mp4),
        ],
        context=f"concat_copy({out_mp4.name})",
    )


def _concat_hard_cut_normalized(files: list[Path], out_mp4: Path, target_w: int, target_h: int) -> None:
    """Normalized hard-cut concat fallback guaranteeing even dims, yuv420p@30fps, and 48kHz stereo audio."""
    if len(files) == 1:
        shutil.copyfile(files[0], out_mp4)
        return
    even_w = max(2, target_w - (target_w % 2))
    even_h = max(2, target_h - (target_h % 2))
    infos = [_probe_stream_info(p) for p in files]
    inputs: list[str] = []
    for p in files:
        inputs.extend(["-i", str(p)])

    v_norm = (
        f"scale={even_w}:{even_h}:force_original_aspect_ratio=decrease,"
        f"pad={even_w}:{even_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},format=yuv420p,settb=AVTB"
    )
    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    parts: list[str] = []
    concat_inputs: list[str] = []
    for i, meta in enumerate(infos):
        dur = float(meta["duration"])
        parts.append(f"[{i}:v]{v_norm},setpts=PTS-STARTPTS[cv{i}]")
        if meta["has_audio"]:
            parts.append(f"[{i}:a]{a_norm},atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[ca{i}]")
        else:
            parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate=48000:d={dur:.3f},"
                f"{a_norm},asetpts=PTS-STARTPTS[ca{i}]"
            )
        concat_inputs.append(f"[cv{i}][ca{i}]")

    parts.append(f"{''.join(concat_inputs)}concat=n={len(files)}:v=1:a=1[outv][outa]")
    run_ffmpeg(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(parts),
            "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-video_track_timescale", "90000",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context=f"concat_hard_cut({out_mp4.name})",
    )


def stitch_batch_xfade(
    scene_files: list[Path],
    transitions: list[str],
    out_mp4: Path,
    fade_sec: float,
    transition_durations: list[float] | None = None,
    dip_in_black: bool = False,
    dip_out_black: bool = False,
) -> dict[str, Any]:
    """Join normalized scenes using timebase-locked xfade transitions (fade / fadeblack) or hard concat cuts."""
    if len(scene_files) == 1 and not (dip_in_black or dip_out_black):
        shutil.copyfile(scene_files[0], out_mp4)
        dur0 = _probe_stream_info(scene_files[0])["duration"]
        return {"offsets": [], "total_duration": round(float(dur0), 3)}

    infos = [_probe_stream_info(p) for p in scene_files]
    durs = [float(meta["duration"]) for meta in infos]
    target_w = max(2, int(infos[0]["width"]) - (int(infos[0]["width"]) % 2))
    target_h = max(2, int(infos[0]["height"]) - (int(infos[0]["height"]) % 2))
    inputs: list[str] = []
    for p in scene_files:
        inputs.extend(["-i", str(p)])

    # Normalize dimensions (even), SAR, fps, pix_fmt, timebase, and 48kHz stereo audio
    # (with anullsrc fallback for silent clips) on EVERY input and AFTER every concat/xfade.
    v_in_norm = (
        f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
        f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},format=yuv420p,settb=AVTB"
    )
    v_norm = f"fps={FPS},format=yuv420p,setsar=1,settb=AVTB"
    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    parts: list[str] = []
    for i, meta in enumerate(infos):
        parts.append(f"[{i}:v]{v_in_norm},setpts=PTS-STARTPTS[in_v{i}]")
        if meta["has_audio"]:
            parts.append(f"[{i}:a]{a_norm},asetpts=PTS-STARTPTS[in_a{i}]")
        else:
            parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate=48000:d={durs[i]:.3f},"
                f"{a_norm},asetpts=PTS-STARTPTS[in_a{i}]"
            )

    steps, total_est = compute_xfade_offsets(
        durations=durs,
        transitions=transitions,
        transition_durations=transition_durations,
        default_fade_sec=fade_sec,
    )

    cur_v = "[in_v0]"
    cur_a = "[in_a0]"
    for step in steps:
        idx = int(step["index"])
        nv = f"[v{idx}]"
        na = f"[a{idx}]"
        xf = str(step["transition"])
        safe_fade = float(step["duration"])
        offset = float(step["offset"])
        if xf == "cut" or safe_fade < 0.08:
            parts.append(f"{cur_v}[in_v{idx}]concat=n=2:v=1:a=0,{v_norm}{nv}")
            parts.append(f"{cur_a}[in_a{idx}]concat=n=2:v=0:a=1,{a_norm},asetpts=PTS-STARTPTS{na}")
        else:
            parts.append(
                f"{cur_v}[in_v{idx}]xfade=transition={xf}:duration={safe_fade:.3f}:offset={offset:.3f},{v_norm}{nv}"
            )
            parts.append(f"{cur_a}[in_a{idx}]acrossfade=d={safe_fade:.3f},{a_norm},asetpts=PTS-STARTPTS{na}")
        cur_v, cur_a = nv, na

    # Optional dip-to-black at chunk edges when a chunk split lands on a chapter boundary
    edge_fades: list[str] = []
    if dip_in_black and total_est > 0.6:
        edge_fades.append("fade=t=in:st=0:d=0.30")
    if dip_out_black and total_est > 0.6:
        edge_fades.append(f"fade=t=out:st={max(0.05, total_est - 0.30):.3f}:d=0.30")
    if edge_fades:
        parts.append(f"{cur_v}{','.join(edge_fades)},{v_norm}[vfinal]")
        cur_v = "[vfinal]"

    run_ffmpeg(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(parts),
            "-map", cur_v, "-map", cur_a,
            "-c:v", "libx264", "-preset", "superfast", "-crf", "17", "-threads", "0",
            *BT709_COLOR_TAGS,
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-video_track_timescale", "90000",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ],
        context=f"stitch_batch({out_mp4.name})",
    )
    return {"offsets": steps, "total_duration": round(float(probe_duration(out_mp4)), 3)}


def _fallback_hard_cut_stitch(batch: list[Path], out_mp4: Path, work_dir: Path) -> None:
    """Try normalized hard-cut concat first (safe for mixed/silent clips); fall back to stream-copy concat."""
    meta = _probe_stream_info(batch[0])
    try:
        _concat_hard_cut_normalized(batch, out_mp4, int(meta["width"]), int(meta["height"]))
    except Exception as exc:
        log(f"  [stitch fallback] normalized hard-cut concat failed ({str(exc)[:180]}); trying stream-copy concat...")
        _concat_demuxer_copy(batch, out_mp4, work_dir)


def _plan_xfade_chunks(
    total_scenes: int,
    transitions: list[str],
    max_batch: int = XFADE_BATCH_SIZE,
) -> list[tuple[int, int]]:
    """Split scenes into chunks of <= max_batch, preferring not to break right on a fadeblack chapter boundary."""
    chunks: list[tuple[int, int]] = []
    start = 0
    while start < total_scenes:
        end = min(total_scenes, start + max_batch)
        if end < total_scenes and end - start > 2:
            if str(transitions[end] if end < len(transitions) else "").lower() == CHAPTER_XFADE:
                end -= 1
        chunks.append((start, end))
        start = end
    return chunks


def stitch_all_scenes(
    scene_files: list[Path],
    transitions: list[str],
    work_dir: Path,
    out_mp4: Path,
    fade_sec: float = INTRA_CHAPTER_XFADE_SEC,
    transition_durations: list[float] | None = None,
) -> dict[str, Any]:
    """Stitch all scenes with chunked xfade math and return exact measured transition offsets on the master timeline."""
    n = len(scene_files)
    t_durs = transition_durations or [
        CHAPTER_XFADE_SEC if str(t).lower() == CHAPTER_XFADE else fade_sec
        for t in transitions
    ]

    if n <= XFADE_BATCH_SIZE:
        try:
            meta = stitch_batch_xfade(scene_files, transitions, out_mp4, fade_sec, transition_durations=t_durs)
            return {"total_duration": meta["total_duration"], "offsets": meta["offsets"]}
        except Exception as exc:
            log(f"  [stitch fallback] xfade batch failed ({str(exc)[:220]}); falling back to hard-cut concat pass...")
            _fallback_hard_cut_stitch(scene_files, out_mp4, work_dir)
            durs = [float(_probe_stream_info(p)["duration"]) for p in scene_files]
            fb_steps, total_fb = compute_xfade_offsets(durs, ["cut"] * n, [0.0] * n, 0.0)
            return {"total_duration": total_fb, "offsets": fb_steps}

    chunk_ranges = _plan_xfade_chunks(n, transitions, XFADE_BATCH_SIZE)
    chunks: list[Path] = []
    all_offsets: list[dict[str, Any]] = []
    base_offset = 0.0

    for c_idx, (s_idx, e_idx) in enumerate(chunk_ranges):
        batch = scene_files[s_idx:e_idx]
        batch_tr = transitions[s_idx:e_idx]
        batch_td = t_durs[s_idx:e_idx]
        chunk_out = ensure_confined(work_dir / f"chunk_{c_idx:02d}.mp4", work_dir)
        dip_in = c_idx > 0 and str(transitions[s_idx] if s_idx < n else "").lower() == CHAPTER_XFADE
        dip_out = e_idx < n and str(transitions[e_idx] if e_idx < n else "").lower() == CHAPTER_XFADE

        if c_idx > 0:
            all_offsets.append({
                "index": s_idx,
                "transition": str(transitions[s_idx] if s_idx < n else "cut").lower(),
                "duration": 0.6 if dip_in else 0.0,
                "offset": round(max(0.0, base_offset - (0.3 if dip_in else 0.0)), 3),
                "cumulative_after": round(base_offset, 3),
            })

        try:
            meta = stitch_batch_xfade(
                batch,
                batch_tr,
                chunk_out,
                fade_sec,
                transition_durations=batch_td,
                dip_in_black=dip_in,
                dip_out_black=dip_out,
            )
            for st in meta["offsets"]:
                all_offsets.append({
                    "index": s_idx + int(st["index"]),
                    "transition": st["transition"],
                    "duration": st["duration"],
                    "offset": round(base_offset + float(st["offset"]), 3),
                    "cumulative_after": round(base_offset + float(st["cumulative_after"]), 3),
                })
            base_offset += float(meta["total_duration"])
        except Exception as exc:
            log(f"  [stitch fallback] {chunk_out.name} xfade failed ({str(exc)[:220]}); falling back to hard-cut concat...")
            _fallback_hard_cut_stitch(batch, chunk_out, work_dir)
            durs = [float(_probe_stream_info(p)["duration"]) for p in batch]
            fb_steps, fb_dur = compute_xfade_offsets(durs, ["cut"] * len(batch), [0.0] * len(batch), 0.0)
            for st in fb_steps:
                all_offsets.append({
                    "index": s_idx + int(st["index"]),
                    "transition": st["transition"],
                    "duration": st["duration"],
                    "offset": round(base_offset + float(st["offset"]), 3),
                    "cumulative_after": round(base_offset + float(st["cumulative_after"]), 3),
                })
            base_offset += fb_dur
        chunks.append(chunk_out)

    concat_txt = ensure_confined(work_dir / "concat_list.txt", work_dir)
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in chunks),
        encoding="utf-8",
    )
    run_ffmpeg(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c", "copy", str(out_mp4),
        ],
        context="concat_chunks",
    )
    return {"total_duration": round(float(probe_duration(out_mp4)), 3), "offsets": all_offsets}


def build_subtitle_filter(sub_path: Path | None) -> str:
    """Support both .ass and .srt subtitles cleanly; skip safely if missing or empty."""
    if sub_path is None or not sub_path.is_file() or sub_path.stat().st_size == 0:
        return ""
    escaped = escape_subtitles_path(sub_path)
    if sub_path.suffix.lower() == ".ass":
        return f"ass='{escaped}'"
    return (
        f"subtitles='{escaped}':"
        "force_style='FontName=DejaVu Sans,FontSize=32,Bold=1,"
        "PrimaryColour=&H00F4F7FA,OutlineColour=&HD004060C,BackColour=&H99000000,"
        "BorderStyle=1,Outline=3,Shadow=1.5,Alignment=2,MarginV=40'"
    )


def finalize_with_subtitles_and_ducked_bgm(
    stitched_mp4: Path,
    srt_path: Path | None,
    bgm_path: Path | None,
    bgm_volume: float,
    out_mp4: Path,
    chapter_lower_thirds: list[dict[str, Any]] | None = None,
    chapter_transition_times: list[float] | None = None,
    transition_sfx_path: Path | None = None,
    font_path: str | None = None,
    apply_color_grade: bool = True,
    doc_title: str = "",
    opening_eyebrow: str = "DOCUMENTARY",
    enable_halation: bool = True,
    enable_progress_bar: bool = True,
    color_grade_filter: str | None = None,
    accent_hex: str = "0xD4AF37",
    panel_bg_hex: str = "0x080D18",
    lower_third_align: str = "bottom_left",
    is_numbered: bool = True,
) -> None:
    """Apply cinema 35mm color grade + optical halation + organic grain, velvety bottom scrim,
    animated ASS opening title & two-tier serif chapter lower-thirds, burned-in captions,
    bottom timeline hairline, sidechain-ducked BGM, transition SFX, and loudnorm=-15 LUFS (BT.709 H.264).
    """
    stream_meta = _probe_stream_info(stitched_mp4)
    total_dur = max(0.5, float(stream_meta["duration"]))
    width = max(2, int(stream_meta["width"]))
    height = max(2, int(stream_meta["height"]))
    fade_out_start = max(0.5, total_dur - 3.0)
    v_fade_in = min(1.05, total_dur * 0.14)
    v_fade_out = min(2.0, total_dur * 0.20)
    v_fade_out_st = max(0.1, total_dur - v_fade_out)

    # Create temporary helper graphic assets alongside output
    gfx_dir = out_mp4.parent
    scrim_png = gfx_dir / f".{out_mp4.stem}_scrim.png"
    gfx_ass = gfx_dir / f".{out_mp4.stem}_graphics.ass"
    num_ass = gfx_dir / f".{out_mp4.stem}_solo_numbers.ass"
    temp_gfx_files: list[Path] = []

    use_scrim = _build_bottom_scrim_png(scrim_png, width, height)
    if use_scrim:
        temp_gfx_files.append(scrim_png)

    use_gfx_ass = write_graphics_ass_file(
        out_ass=gfx_ass,
        width=width,
        height=height,
        lower_thirds=chapter_lower_thirds,
        doc_title=doc_title,
        opening_eyebrow=opening_eyebrow,
        total_dur=total_dur,
        accent_hex=accent_hex,
    )
    if use_gfx_ass:
        temp_gfx_files.append(gfx_ass)

    use_num_ass = write_solo_number_cards_ass(
        out_ass=num_ass,
        width=width,
        height=height,
        lower_thirds=chapter_lower_thirds,
        accent_hex=accent_hex,
        total_dur=total_dur,
        is_numbered=is_numbered,
        min_start_sec=3.95,
    )
    if use_num_ass:
        temp_gfx_files.append(num_ass)

    try:
        # Always normalize sample rate/format/layout before sidechaincompress/amix and AFTER loudnorm (loudnorm outputs 192kHz!)
        a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        post_loudnorm = f"{TARGET_LOUDNORM_FILTER},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        # Single-pass vocal EQ + compression WITHOUT a duplicate inner loudnorm (final loudnorm runs ONCE at [aout]).
        vocal_eq_comp = (
            "highpass=f=80,"
            "equalizer=f=220:t=q:w=1:g=2,"
            "equalizer=f=3500:t=q:w=1:g=2,"
            "acompressor=threshold=-18dB:ratio=3:attack=5:release=50"
        )

        # ------------------------------------------------------------------
        # PASS 1: Fast standalone audio master (eliminates A/V graph stalls
        # and redundant triple 192kHz loudnorm passes).
        # ------------------------------------------------------------------
        master_audio_m4a = gfx_dir / f".{out_mp4.stem}_master_audio.m4a"
        temp_gfx_files.append(master_audio_m4a)

        use_bgm = bgm_path is not None and _is_valid_audio_file(bgm_path)
        valid_trans_times = sorted(
            {
                round(max(0.0, float(t)), 3)
                for t in (chapter_transition_times or [])
                if 0.0 <= float(t) < max(0.0, total_dur - 0.15)
            }
        )[:25]
        use_sfx = (
            transition_sfx_path is not None
            and _is_valid_audio_file(transition_sfx_path, min_duration=0.15)
            and bool(valid_trans_times)
        )

        a_cmd: list[str] = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
        has_voice_audio = bool(stream_meta.get("has_audio", True))
        if has_voice_audio:
            a_cmd.extend(["-i", str(stitched_mp4)])
        else:
            a_cmd.extend(["-f", "lavfi", "-t", f"{total_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
        a_next_idx = 1

        bgm_idx: int | None = None
        if use_bgm and bgm_path is not None:
            bgm_idx = a_next_idx
            # Bound -stream_loop at the demuxer level so FFmpeg can NEVER read an unbounded loop.
            a_cmd.extend(["-stream_loop", "-1", "-t", f"{total_dur + 1.0:.3f}", "-i", str(bgm_path)])
            a_next_idx += 1

        sfx_idx: int | None = None
        if use_sfx and transition_sfx_path is not None:
            sfx_idx = a_next_idx
            a_cmd.extend(["-i", str(transition_sfx_path)])
            a_next_idx += 1

        a_parts: list[str] = []
        mix_labels: list[str] = []

        if use_bgm and bgm_idx is not None:
            vo_chain = (
                f"[0:a]{a_norm},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                f"{vocal_eq_comp},"
                "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                "volume=1.0,"
                "asplit=2[vo_main][vo_sc]"
            )
            safe_bgm_vol = max(0.0, min(0.50, float(bgm_volume)))
            bgm_chain = (
                f"[{bgm_idx}:a]{a_norm},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                "dynaudnorm=f=250:g=15:p=0.90:m=6,"
                "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                "highpass=f=50,"
                "equalizer=f=2200:width_type=o:w=1.6:g=-4.0,"
                "lowpass=f=4800,"
                f"volume={safe_bgm_vol:.3f},"
                f"afade=t=in:st=0:d={BGM_FADE_IN_SEC:.1f},afade=t=out:st={fade_out_start:.2f}:d={BGM_FADE_OUT_SEC:.1f}[bgm]"
            )
            duck_chain = (
                "[bgm][vo_sc]sidechaincompress=threshold=0.04:ratio=2.2:attack=35:release=600:knee=4:makeup=1[bgm_duck]"
            )
            a_parts.extend([vo_chain, bgm_chain, duck_chain])
            mix_labels.extend(["[vo_main]", "[bgm_duck]"])
        else:
            a_parts.append(
                f"[0:a]{a_norm},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                f"{vocal_eq_comp},"
                "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                "volume=1.0[vo_main]"
            )
            mix_labels.append("[vo_main]")

        if use_sfx and sfx_idx is not None:
            n_cues = len(valid_trans_times)
            if n_cues == 1:
                split_labels = ["[sfx_raw0]"]
                a_parts.append(f"[{sfx_idx}:a]{a_norm},lowpass=f=2400,volume={TRANSITION_SFX_VOLUME:.2f}[sfx_raw0]")
            else:
                split_labels = [f"[sfx_raw{i}]" for i in range(n_cues)]
                a_parts.append(
                    f"[{sfx_idx}:a]{a_norm},lowpass=f=2400,volume={TRANSITION_SFX_VOLUME:.2f},asplit={n_cues}{''.join(split_labels)}"
                )
            for i, ts in enumerate(valid_trans_times):
                delay_ms = max(0, int(round(max(0.0, ts - 0.15) * 1000)))
                lbl = f"[sfx_cue{i}]"
                a_parts.append(f"{split_labels[i]}adelay={delay_ms}|{delay_ms},asetpts=PTS-STARTPTS{lbl}")
                mix_labels.append(lbl)

        if len(mix_labels) == 1:
            a_parts.append(f"{mix_labels[0]}alimiter=limit=0.92:attack=5:release=50,{post_loudnorm}[aout]")
        else:
            a_parts.append(
                f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2:normalize=0,"
                f"alimiter=limit=0.92:attack=5:release=50,{post_loudnorm}[aout]"
            )

        a_cmd.extend([
            "-t", f"{total_dur:.3f}",
            "-vn",
            "-filter_complex", ";".join(a_parts),
            "-map", "[aout]",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(master_audio_m4a),
        ])
        t_aud = datetime.now(timezone.utc)
        run_ffmpeg(a_cmd, context="finalize_master_audio", timeout_sec=600)
        aud_elapsed = (datetime.now(timezone.utc) - t_aud).total_seconds()
        log(f"  Audio master ready in {aud_elapsed:.1f}s (loudnorm=-16 LUFS, 48kHz stereo AAC).")

        # ------------------------------------------------------------------
        # PASS 2: Fast cinema video grade + graphics + stream-copied audio
        # ------------------------------------------------------------------
        v_cmd: list[str] = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(stitched_mp4),
            "-i", str(master_audio_m4a),
        ]
        v_next_idx = 2

        scrim_idx: int | None = None
        if use_scrim:
            scrim_idx = v_next_idx
            # Single-frame input repeated by overlay(repeatlast=1:shortest=1) decodes the 1080p PNG ONCE
            v_cmd.extend(["-i", str(scrim_png)])
            v_next_idx += 1

        bar_idx: int | None = None
        use_bar = bool(enable_progress_bar) and total_dur >= 2.0
        if use_bar:
            bar_h = max(2, int(round(height * 0.0028)))
            bar_idx = v_next_idx
            v_cmd.extend(["-f", "lavfi", "-i", f"color=c={accent_hex}@0.82:s={width}x{bar_h}:r={FPS}:d=0.1,format=yuva420p"])
            v_next_idx += 1

        # Build cinema video filtergraph
        v_parts: list[str] = []
        if apply_color_grade:
            active_grade = color_grade_filter or DOC_COLOR_GRADE_FILTER
            v_parts.append(f"[0:v]{active_grade}[v_graded]")
            if enable_halation:
                # Ultra-fast 1/8-res optical highlight halation: silky cinema bloom with minimal CPU overhead
                hw = max(2, (width // 8) - ((width // 8) % 2))
                hh = max(2, (height // 8) - ((height // 8) % 2))
                v_parts.append("[v_graded]split=2[v_base][v_hi]")
                v_parts.append(
                    f"[v_hi]scale={hw}:{hh}:flags=fast_bilinear,"
                    "lutyuv=y='if(gt(val\\,185)\\,(val-185)*3.0\\,0)':u=128:v=128,"
                    f"boxblur=2:1,scale={width}:{height}:flags=fast_bilinear,format=yuv420p[v_glow]"
                )
                v_parts.append(
                    "[v_base][v_glow]blend=all_mode=screen:all_opacity=0.14:shortest=1,"
                    f"{DOC_FILM_FINISH_FILTER}[v_film]"
                )
            else:
                v_parts.append(f"[v_graded]{DOC_FILM_FINISH_FILTER}[v_film]")
            cur_v = "[v_film]"
        else:
            cur_v = "[0:v]"

        # Smooth cinema opening & closing fades on the film plate
        v_parts.append(
            f"{cur_v}fade=t=in:st=0:d={v_fade_in:.2f}:color=0x04060A,"
            f"fade=t=out:st={v_fade_out_st:.3f}:d={v_fade_out:.2f}:color=0x04060A[v_faded]"
        )
        cur_v = "[v_faded]"

        # Baked radial vignette + velvety bottom gradient scrim (decoded once via repeatlast=1)
        if use_scrim and scrim_idx is not None:
            v_parts.append(f"{cur_v}[{scrim_idx}:v]overlay=0:0:repeatlast=1:format=yuv420[v_scrim]")
            cur_v = "[v_scrim]"

        # Animated vector graphics overlay (opening title + serif lower-thirds) & burned-in captions
        overlay_text_filters: list[str] = []
        if use_gfx_ass:
            overlay_text_filters.append(f"ass='{escape_subtitles_path(gfx_ass)}'")
        elif chapter_lower_thirds:
            lt_fallback = build_chapter_lower_thirds_chain(
                chapter_lower_thirds,
                font_path=font_path,
                height=height,
                accent_hex=accent_hex,
                panel_bg_hex=panel_bg_hex,
                align=lower_third_align,
            )
            if lt_fallback:
                overlay_text_filters.append(lt_fallback)
        sub_filter = build_subtitle_filter(srt_path)
        if sub_filter:
            overlay_text_filters.append(sub_filter)

        if overlay_text_filters:
            v_parts.append(f"{cur_v}{','.join(overlay_text_filters)}[v_titled]")
            cur_v = "[v_titled]"

        # Ultra-thin antique-gold timeline progress hairline along bottom edge (single frame repeated)
        if use_bar and bar_idx is not None:
            v_parts.append(
                f"{cur_v}[{bar_idx}:v]overlay=x='-w+w*min(1\\,t/{total_dur:.3f})':y=H-h:repeatlast=1:format=yuv420[v_bar]"
            )
            cur_v = "[v_bar]"

        # Dedicated full-screen SOLO bold number cards rendered LAST (on top of everything)
        if use_num_ass:
            v_parts.append(f"{cur_v}ass='{escape_subtitles_path(num_ass)}',format=yuv420p[vout]")
        else:
            v_parts.append(f"{cur_v}format=yuv420p[vout]")

        master_preset = os.getenv("DOC_MASTER_PRESET", "superfast").strip() or "superfast"
        master_crf = os.getenv("DOC_MASTER_CRF", "20").strip() or "20"

        v_cmd.extend([
            "-t", f"{total_dur:.3f}",
            "-filter_complex", ";".join(v_parts),
            "-map", "[vout]", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", master_preset, "-crf", master_crf,
            "-profile:v", "high", "-level", "4.1", "-bf", "2", "-g", str(FPS * 2),
            *BT709_COLOR_TAGS,
            "-threads", "0",
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-video_track_timescale", "90000",
            "-movflags", "+faststart",
            "-c:a", "copy",
            str(out_mp4),
        ])

        t0 = datetime.now(timezone.utc)
        run_ffmpeg(
            v_cmd,
            context="finalize_master_video",
            timeout_sec=1800,
            log_progress=True,
            total_duration_sec=total_dur,
        )
        elapsed_fin = (datetime.now(timezone.utc) - t0).total_seconds()
        log(
            f"Final master rendered in {aud_elapsed + elapsed_fin:.1f}s "
            f"(audio={aud_elapsed:.1f}s, video={elapsed_fin:.1f}s, preset={master_preset}, crf={master_crf}, "
            f"duration={total_dur:.1f}s, grade={apply_color_grade}, halation={enable_halation}, "
            f"scrim={use_scrim}, gfx_ass={use_gfx_ass}, progress_bar={use_bar}, "
            f"bgm={bgm_path.name if (use_bgm and bgm_path is not None) else 'none'}, "
            f"bgm_vol={max(0.0, min(0.50, float(bgm_volume))):.3f}, "
            f"lower_thirds={len(chapter_lower_thirds or [])}, trans_sfx={len(valid_trans_times) if use_sfx else 0}, "
            f"loudnorm=-16 LUFS (TP=-1.5, LRA=11), BT.709)."
        )
    finally:
        for tf in temp_gfx_files:
            tf.unlink(missing_ok=True)


def cleanup_temp_files(work_dir: Path, assets_dir: Path) -> None:
    """Remove intermediate work directory and any stray .part downloads."""
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    if assets_dir.exists():
        for part_file in assets_dir.glob("*.part"):
            part_file.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Credits file & script normalization
# ---------------------------------------------------------------------------

def flatten_script_scenes(script: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    chapters = [c for c in (script.get("chapters") or []) if isinstance(c, dict)]
    if isinstance(script.get("scenes"), list) and script["scenes"]:
        scenes = [s for s in script["scenes"] if isinstance(s, dict)]
        return chapters, scenes
    hook_beats = [b for b in (script.get("hook_beats") or []) if isinstance(b, dict)]
    body_beats = [b for b in (script.get("beats") or []) if isinstance(b, dict)]
    if hook_beats or body_beats:
        combined: list[dict[str, Any]] = []
        for idx, b in enumerate([*hook_beats, *body_beats], start=1):
            item = dict(b)
            item.setdefault("scene_number", idx)
            item.setdefault("chapter_number", 0 if idx <= len(hook_beats) else 1)
            combined.append(item)
        return chapters, combined
    # Legacy chapters[].scenes[] support
    flat: list[dict[str, Any]] = []
    ch_headers: list[dict[str, Any]] = []
    for ci, ch in enumerate(chapters, start=1):
        ch_label = str(ch.get("chapter_label") or f"CH {ci}").strip()
        ch_title = str(ch.get("chapter_title") or f"Chapter {ci}").strip()
        ch_headers.append({"chapter_number": ci, "chapter_label": ch_label, "chapter_title": ch_title})
        for sc in ch.get("scenes") or []:
            if not isinstance(sc, dict):
                continue
            kw = str(sc.get("exact_query") or sc.get("visual_keyword") or "couple talking romantic").strip()
            flat.append(
                {
                    "scene_number": len(flat) + 1,
                    "chapter_number": ci,
                    "chapter_label": str(sc.get("chapter_label") or ch_label),
                    "chapter_title": str(sc.get("chapter_title") or ch_title),
                    "narration": str(sc.get("narration") or "").strip(),
                    "exact_query": kw,
                    "broad_query": str(sc.get("broad_query") or " ".join(kw.split()[:3]) or "couple emotional moment").strip(),
                    "camera_motion": str(sc.get("camera_motion") or ALLOWED_MOTIONS[len(flat) % len(ALLOWED_MOTIONS)]),
                }
            )
    return ch_headers, flat


def write_credits_file(
    credits_path: Path,
    title: str,
    hook: str,
    music_credit: dict[str, str] | None,
    chapter_timestamps: list[dict[str, Any]],
    asset_credits: list[dict[str, str]],
) -> None:
    lines: list[str] = [
        f"TITLE: {title}",
        "",
        "HOOK SUMMARY:",
        hook,
        "",
        "CHAPTER TIMESTAMPS (derived from measured TTS/beat durations):",
    ]
    for ch in chapter_timestamps:
        lbl = f"{ch['chapter_label']} - " if ch.get("chapter_label") else ""
        lines.append(f"{ch['timestamp']} {lbl}{ch['chapter_title']}")

    lines.extend(["", "BACKGROUND MUSIC CREDIT:"])
    if music_credit:
        url_part = f" — {music_credit['url']}" if music_credit.get("url") else ""
        lines.append(
            f"- {music_credit.get('title', 'Background track')} by {music_credit.get('author', 'Unknown')} "
            f"({music_credit.get('license', 'Free / CC')}) [{music_credit.get('source', 'free')}]{url_part}"
        )
    else:
        lines.append("- None used.")

    lines.extend(["", "MEDIA ASSET ATTRIBUTIONS (stock / fluxnote / pollinations / map_card):"])
    if asset_credits:
        seen: set[str] = set()
        for item in asset_credits:
            key = f"{item.get('source', '')}:{item.get('provider', '')}:{item.get('url', '')}:{item.get('title', '')}"
            if key in seen:
                continue
            seen.add(key)
            src = item.get("source") or "media"
            prov = item.get("provider") or ""
            tag = f"{src}:{prov}" if (prov and prov != src) else src
            lines.append(
                f"- [{tag}] {item.get('title', 'Asset')} by {item.get('author', 'Unknown')} "
                f"({item.get('license', 'Free / CC')}) — {item.get('url', '')}"
            )
    else:
        lines.append("- No external media assets recorded.")

    credits_path.parent.mkdir(parents=True, exist_ok=True)
    credits_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Optional private YouTube upload (OAuth via env vars only)
# ---------------------------------------------------------------------------

def _load_youtube_credentials():
    from youtube_uploader import load_youtube_credentials

    return load_youtube_credentials()


def upload_to_youtube_private(
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    category_id: str,
    privacy_status: str = "private",
    notify_subscribers: bool = False,
    thumbnail_path: Path | None = None,
    angle: str = "",
    hashtags: list[str] | None = None,
    topic: str = "",
    captions_path: Path | None = None,
    pinned_comment: str = "",
    playlist_name: str = "",
) -> dict[str, Any]:
    from youtube_uploader import upload_video_to_youtube

    return upload_video_to_youtube(
        video_path=video_path,
        title=title,
        description=description,
        tags=tags,
        category_id=category_id,
        video_type="long",
        privacy_status=privacy_status,
        publish_hour=os.getenv("PUBLISH_HOUR", ""),
        notify_subscribers=bool(notify_subscribers),
        thumbnail_path=thumbnail_path,
        angle=angle,
        hashtags=hashtags,
        topic=topic,
        captions_path=captions_path,
        pinned_comment=pinned_comment,
        playlist_name=playlist_name,
    )


def parse_resolution(res_str: str) -> tuple[int, int]:
    cleaned = res_str.strip().lower()
    if cleaned in ("1080x1920", "9:16", "short", "shorts", "vertical"):
        return 1080, 1920
    if cleaned in ("720x1280", "short_720", "vertical_720"):
        return 720, 1280
    if cleaned in ("1280x720", "720p"):
        return 1280, 720
    return 1920, 1080


def main() -> int:
    global _coverr_circuit_open, _pexels_circuit_open, _pixabay_circuit_open
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(line_buffering=True)
            except Exception:
                pass
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Render a monetization-safe faceless long-form YouTube video with 3-tier stock media."
    )
    parser.add_argument("--script", required=True, help="Path to Gemini-generated script JSON")
    parser.add_argument("--output-dir", default="output", help="Output directory (default: output)")
    parser.add_argument("--assets-dir", default="build_assets", help="Local media cache directory (default: build_assets)")
    parser.add_argument("--music-dir", default="assets/music", help="Folder containing instrumental loops")
    parser.add_argument("--sfx-dir", default="assets/sfx", help="Folder containing local SFX cues (optional Freesound APIv2 fallback)")
    parser.add_argument("--subtitles", default="", help="Optional external .srt or .ass subtitle file override")
    parser.add_argument(
        "--voice",
        default=os.getenv("EDGE_TTS_VOICE", DEFAULT_DOC_VOICE),
        help=f"Edge-TTS documentary voice (default: {DEFAULT_DOC_VOICE}; fallbacks: {', '.join(EDGE_TTS_BACKUP_VOICES)})",
    )
    parser.add_argument("--rate", default=os.getenv("EDGE_TTS_RATE", EDGE_TTS_RATE), help="Edge-TTS speaking rate (default: +0%%)")
    parser.add_argument("--pitch", default=os.getenv("EDGE_TTS_PITCH", EDGE_TTS_PITCH), help="Edge-TTS pitch shift (default: +0Hz)")
    parser.add_argument("--bgm-volume", type=float, default=float(os.getenv("BGM_VOLUME", str(BGM_DEFAULT_VOLUME))))
    parser.add_argument("--xfade", type=float, default=float(os.getenv("XFADE_DURATION", str(INTRA_CHAPTER_XFADE_SEC))))
    parser.add_argument("--chapter-xfade", type=float, default=float(os.getenv("CHAPTER_XFADE_DURATION", str(CHAPTER_XFADE_SEC))))
    parser.add_argument("--resolution", default="1920x1080", help="Output resolution: 1920x1080 (default) or 1280x720")
    parser.add_argument("--max-scenes", type=int, default=0, help="Limit render to first N scenes (0 = all)")
    parser.add_argument("--test-render", action="store_true", help="Fast smoke-test render on first 3 scenes")
    parser.add_argument("--keep-temp", action="store_true", help="Keep intermediate output/work temp files for debugging")
    parser.add_argument("--category-id", default=os.getenv("YOUTUBE_CATEGORY_ID", "27"))
    parser.add_argument("--privacy-status", default=os.getenv("YOUTUBE_PRIVACY_STATUS", "private"))
    parser.add_argument("--notify-subscribers", action="store_true", help="Notify subscribers on YouTube upload")
    parser.add_argument("--upload", action="store_true", help="Upload output video.mp4 to YouTube")
    parser.add_argument("--dry-run", action="store_true", help="Validate script & environment without rendering")
    args = parser.parse_args()

    width, height = parse_resolution(args.resolution)
    out_dir = Path(args.output_dir).resolve()
    assets_dir = Path(args.assets_dir).resolve()
    music_dir = Path(args.music_dir).resolve()
    sfx_dir = Path(args.sfx_dir).resolve()
    work_dir = out_dir / "work"
    out_dir.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        sfx_dir.mkdir(parents=True, exist_ok=True)
        synthesize_director_sfx_pack(sfx_dir)
    except Exception as exc:
        print(f"WARN: director SFX synthesis skipped: {exc}", flush=True)

    script = json.loads(Path(args.script).resolve().read_text(encoding="utf-8"))
    title = str(script.get("title") or script.get("video_title") or "Documentary").strip()
    hook = str(script.get("hook") or "").strip()
    music_hint = str(script.get("mood") or script.get("music_mood") or "").strip()
    if not music_hint and isinstance(script.get("music_direction"), dict):
        music_hint = str(script["music_direction"].get("mood") or "").strip()
    chapters, scenes = flatten_script_scenes(script)
    if not scenes:
        raise ValueError("Script JSON contains no scenes.")

    scene_limit = 3 if args.test_render else max(0, int(args.max_scenes))
    if scene_limit > 0:
        scenes = scenes[:scene_limit]

    coverr_key = os.getenv("COVERR_API_KEY", "").strip()
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()
    if not coverr_key:
        _coverr_circuit_open = True
        log("COVERR_API_KEY not set — skipping Coverr tier cleanly.")
    else:
        log("COVERR_API_KEY detected — Coverr enabled in cross-source best-match ranking.")
    log("NASA Image & Video Library active (free, public domain, no key) + Wikimedia Commons active.")
    if not pexels_key:
        _pexels_circuit_open = True
        log("PEXELS_API_KEY not set — skipping Pexels tier cleanly.")
    if not pixabay_key:
        _pixabay_circuit_open = True
        log("PIXABAY_API_KEY not set — skipping Pixabay tier cleanly.")
    font_path = find_system_font()

    if args.dry_run:
        est_chapters: list[dict[str, Any]] = []
        seen_ch: set[int] = set()
        cursor = 0.0
        for sc in scenes:
            ch_num = _scene_chapter_number(sc, default=1)
            if ch_num not in seen_ch:
                seen_ch.add(ch_num)
                est_chapters.append({
                    "chapter_number": ch_num,
                    "chapter_label": str(sc.get("chapter_label") or ""),
                    "chapter_title": str(sc.get("chapter_title") or sc.get("proper_name") or f"Chapter {ch_num}"),
                    "start_sec": round(cursor, 2),
                    "timestamp": format_timestamp(cursor),
                })
            words = len(str(sc.get("narration") or "").split())
            cursor += max(4.0, words / 2.6)
        write_credits_file(out_dir / "credits.txt", title, hook, None, est_chapters, [])
        (out_dir / "chapters.json").write_text(json.dumps(est_chapters, indent=2), encoding="utf-8")
        (out_dir / "media_manifest.json").write_text(json.dumps([], indent=2), encoding="utf-8")
        report = {
            "mode": "dry-run",
            "title": title,
            "resolution": f"{width}x{height}",
            "chapterCount": len(chapters),
            "sceneCount": len(scenes),
            "coverrKeyConfigured": bool(coverr_key),
            "pexelsKeyConfigured": bool(pexels_key),
            "pixabayKeyConfigured": bool(pixabay_key),
            "wikimediaAvailable": True,
            "ffmpegAvailable": shutil.which("ffmpeg") is not None,
            "ffprobeAvailable": shutil.which("ffprobe") is not None,
            "fontDetected": font_path,
            "creditsPath": str(out_dir / "credits.txt"),
            "manifestPath": str(out_dir / "media_manifest.json"),
        }
        print(json.dumps(report, indent=2))
        cleanup_temp_files(work_dir, assets_dir)
        return 0

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe must be installed on PATH.")

    style_bundle = pick_long_style(title, persist=not bool(args.dry_run))
    long_vis = style_bundle["visual"]
    if os.getenv("EDGE_TTS_VOICE", "").strip():
        args.voice = os.getenv("EDGE_TTS_VOICE", "").strip()
    elif not str(args.voice or "").strip():
        args.voice = DEFAULT_DOC_VOICE
    if os.getenv("EDGE_TTS_RATE", "").strip():
        args.rate = os.getenv("EDGE_TTS_RATE", "").strip()
    else:
        args.rate = EDGE_TTS_RATE
    if os.getenv("EDGE_TTS_PITCH", "").strip():
        args.pitch = os.getenv("EDGE_TTS_PITCH", "").strip()
    else:
        args.pitch = EDGE_TTS_PITCH
    active_intra_xfade = str(long_vis.get("intraXfade") or INTRA_CHAPTER_XFADE)
    active_chapter_xfade = str(long_vis.get("chapterXfade") or CHAPTER_XFADE)
    active_xfade_sec = float(long_vis.get("intraXfadeSec") or args.xfade)
    active_ch_xfade_sec = float(long_vis.get("chapterXfadeSec") or args.chapter_xfade)
    log(
        f"Long style variant: theme={long_vis['id']}, thumb={style_bundle['thumbnail']['id']} "
        f"({style_bundle['thumbnail']['kicker']}), transitions={active_intra_xfade}/{active_chapter_xfade}, "
        f"voice={args.voice} ({args.rate}/{args.pitch})"
    )

    cache = ApiCache(assets_dir / "api_cache.json")
    fluxnote_api_key = os.getenv("FLUXNOTE_API_KEY", "").strip()
    aspect_ratio = normalize_aspect_ratio(width=width, height=height)
    fallback_state = MediaFallbackState(
        cache_dir=assets_dir / "ai_cache",
        fluxnote_max=FLUXNOTE_MAX_PER_VIDEO,
        _log_fn=log,
    )
    used_keys: set[str] = set()
    asset_credits: list[dict[str, str]] = []
    media_manifest: list[dict[str, Any]] = []
    beat_timing_log: list[dict[str, Any]] = []
    rendered_files: list[Path] = []
    rendered_transitions: list[str] = []
    rendered_transition_durs: list[float] = []
    all_cues: list[tuple[float, float, str]] = []
    beat_rel_cues: list[list[tuple[float, float, str]]] = []
    seen_chapters: set[int] = set()
    elapsed_sec = 0.0
    total = len(scenes)
    source_stats: dict[str, int] = {}

    is_partial_test = bool(args.test_render or args.max_scenes > 0)
    expected_count = script.get("expected_count")
    try:
        expected_n_int = int(expected_count) if expected_count is not None else len(chapters)
    except (TypeError, ValueError):
        expected_n_int = len(chapters)
    # Require genuinely long-form runtime for full listicles (e.g. >= 225s for 5 items, >= 180s default)
    min_duration_sec = max(180.0, expected_n_int * 45.0) if expected_n_int >= 3 else 180.0

    # Determine smart numbering strictly once for the entire Long-form render
    raw_script_num = script.get("is_numbered")
    is_numbered_video = is_listicle_topic(
        title,
        expected_count=expected_count if isinstance(expected_count, int) else None,
        explicit_flag=raw_script_num if isinstance(raw_script_num, bool) else None,
    )
    log(
        f"Chapter numbering mode: {'NUMBERED LISTICLE (#1..#N after topic hook)' if is_numbered_video else 'STORY DOCUMENTARY (unnumbered smooth flow)'}"
    )

    try:
        # Pre-synthesize all full-beat narration voiceovers concurrently (Kokoro-ONNX + silenceremove)
        tts_jobs: list[tuple[int, str, str, float, Path]] = []
        _pre_seen_ch: set[int] = set()
        for idx, sc in enumerate(scenes, start=1):
            caption_txt = str(sc.get("caption_text") or sc.get("narration") or "").strip()
            tts_txt = str(sc.get("tts_text") or caption_txt).strip()
            if not caption_txt:
                continue
            ch_n = _scene_chapter_number(sc, default=0 if idx == 1 else 1)
            is_new_ch = ch_n not in _pre_seen_ch
            _pre_seen_ch.add(ch_n)
            is_reveal = (is_new_ch and ch_n >= 1) or (str(sc.get("pattern_interrupt") or "").strip() == "brief_silence_before_reveal")
            lead_p = compute_beat_pause_sec(is_reveal=is_reveal, default_pause=NORMAL_BEAT_PAUSE_SEC) if len(tts_jobs) > 0 else 0.0
            tts_jobs.append((idx, tts_txt, caption_txt, lead_p, ensure_confined(work_dir / f"vo_{idx:03d}.mp3", out_dir)))

        pre_cues: dict[int, list[tuple[float, float, str]]] = {}
        if tts_jobs:
            k_voice_cfg = resolve_kokoro_voice(args.voice)
            k_speed_cfg = resolve_kokoro_speed(None)
            log(
                f"Pre-synthesizing {len(tts_jobs)} full-beat voiceovers concurrently "
                f"(engine=kokoro-onnx, voice={k_voice_cfg}, speed={k_speed_cfg:.2f}, concurrency={TTS_CONCURRENCY})..."
            )
            t_tts0 = datetime.now(timezone.utc)

            async def _batch_tts() -> dict[int, list[tuple[float, float, str]]]:
                sem = asyncio.Semaphore(TTS_CONCURRENCY)
                results: dict[int, list[tuple[float, float, str]]] = {}

                async def _one(b_idx: int, b_tts: str, b_caption: str, b_lead: float, b_path: Path) -> None:
                    async with sem:
                        cues_out = await asyncio.wait_for(
                            synthesize_voiceover_with_cues(
                                b_tts,
                                args.voice,
                                b_path,
                                rate=args.rate,
                                pitch=args.pitch,
                                sentence_pause_sec=SENTENCE_PAUSE_SEC,
                                leading_silence_sec=b_lead,
                                caption_text=b_caption,
                                beat_label=f"Long Beat {b_idx}/{total}",
                            ),
                            timeout=120,
                        )
                        results[b_idx] = cues_out

                await asyncio.gather(*[_one(*job) for job in tts_jobs])
                return results

            pre_cues = asyncio.run(_batch_tts())
            tts_elapsed = (datetime.now(timezone.utc) - t_tts0).total_seconds()
            log(f"Voiceover batch finished in {tts_elapsed:.1f}s ({len(pre_cues)}/{len(tts_jobs)} beats ready, voice={_kokoro_active_voice or k_voice_cfg}).")

        for idx, sc in enumerate(scenes, start=1):
            narration = str(sc.get("caption_text") or sc.get("narration") or "").strip()
            tts_text = str(sc.get("tts_text") or narration).strip()
            if not narration:
                continue
            exact_q = str(sc.get("exact_query") or sc.get("broad_query") or title).strip()
            broad_q = str(sc.get("broad_query") or exact_q).strip()
            ch_num = _scene_chapter_number(sc, default=0 if idx == 1 else 1)
            ch_label = str(sc.get("chapter_label") or "").strip()
            ch_title = str(sc.get("chapter_title") or "").strip()
            proper_name = str(sc.get("proper_name") or "").strip()
            country_or_region = str(sc.get("country_or_region") or "").strip()
            coordinates_or_context = str(sc.get("coordinates_or_context") or "").strip()
            search_queries = sc.get("search_queries") if isinstance(sc.get("search_queries"), list) else []
            is_new_chapter = ch_num not in seen_chapters
            seen_chapters.add(ch_num)

            vo_path = ensure_confined(work_dir / f"vo_{idx:03d}.mp3", out_dir)
            seg_path = ensure_confined(work_dir / f"seg_{idx:03d}.mp4", out_dir)

            is_reveal_sc = (is_new_chapter and ch_num >= 1) or (str(sc.get("pattern_interrupt") or "").strip() == "brief_silence_before_reveal")
            leading_chapter_pause = compute_beat_pause_sec(is_reveal=is_reveal_sc, default_pause=NORMAL_BEAT_PAUSE_SEC) if len(rendered_files) > 0 else 0.0
            if idx in pre_cues and vo_path.is_file() and vo_path.stat().st_size > 256:
                scene_cues = pre_cues[idx]
            else:
                k_v = resolve_kokoro_voice(args.voice)
                k_s = resolve_kokoro_speed(None)
                log(
                    f"[{idx}/{total}] Voiceover ({len(narration.split())} words, voice=kokoro:{k_v}, "
                    f"speed={k_s:.2f}, lead_pause={leading_chapter_pause*1000:.0f}ms)..."
                )
                scene_cues = asyncio.run(
                    asyncio.wait_for(
                        synthesize_voiceover_with_cues(
                            tts_text,
                            args.voice,
                            vo_path,
                            rate=args.rate,
                            pitch=args.pitch,
                            sentence_pause_sec=SENTENCE_PAUSE_SEC,
                            leading_silence_sec=leading_chapter_pause,
                            caption_text=narration,
                            beat_label=f"Long Beat {idx}/{total}",
                        ),
                        timeout=90,
                    )
                )
            dur = probe_duration(vo_path)
            vo_ok, vo_reason = _check_voice_audio_health(vo_path, narration, leading_silence_sec=leading_chapter_pause)
            if not vo_ok:
                log(f"[{idx}/{total}] Voiceover health warning ({vo_reason}); re-synthesizing beat...")
                vo_path.unlink(missing_ok=True)
                scene_cues = asyncio.run(
                    asyncio.wait_for(
                        synthesize_voiceover_with_cues(
                            tts_text,
                            args.voice,
                            vo_path,
                            rate=args.rate,
                            pitch=args.pitch,
                            sentence_pause_sec=SENTENCE_PAUSE_SEC,
                            leading_silence_sec=leading_chapter_pause,
                            caption_text=narration,
                            beat_label=f"Long Beat {idx}/{total} (retry)",
                        ),
                        timeout=90,
                    )
                )
                dur = probe_duration(vo_path)

            if scene_cues:
                rel_cues = clamp_caption_cues([(float(st), float(en), str(txt)) for st, en, txt in scene_cues], dur)
            else:
                spoken_dur = max(0.3, dur - leading_chapter_pause)
                rel_cues = clamp_caption_cues(split_caption_lines(narration, spoken_dur, leading_chapter_pause), dur)
            beat_rel_cues.append(rel_cues)
            for st, en, txt in rel_cues:
                all_cues.append((elapsed_sec + st, elapsed_sec + en, txt))

            preferred_media_type = str(sc.get("media_type") or "").strip().lower()
            if preferred_media_type not in ("video", "image"):
                preferred_media_type = "image" if str(sc.get("visual_mode") or "").strip().lower() == "photo_motion" else "video"
            visual_mode = "photo_motion" if preferred_media_type == "image" else "video_preferred"
            anchor_phrase = str(sc.get("anchor_phrase") or "").strip()
            log(
                f"[{idx}/{total}] Grounded media lookup ({preferred_media_type}/{visual_mode}) "
                f"anchor='{anchor_phrase or '-'}' entity='{proper_name or '-'}' exact='{exact_q}'..."
            )
            must_include_any = sc.get("must_include_any") if isinstance(sc.get("must_include_any"), list) else None
            base_reject = [str(t).strip() for t in (sc.get("reject_if_any") or []) if str(t).strip()] if isinstance(sc.get("reject_if_any"), list) else []
            for ft in (sc.get("forbidden_terms") if isinstance(sc.get("forbidden_terms"), list) else []):
                fts = str(ft).strip()
                if fts and fts.lower() not in {r.lower() for r in base_reject}:
                    base_reject.append(fts)
            for u_block in (
                "costume", "cosplay", "mask", "unkeyed", "green screen", "chroma key",
                "pet", "dog", "cat", "puppy", "kitten", "meme", "cartoon",
                "volcano", "lava", "asteroid", "planet", "galaxy", "rocket",
                "shark", "dinosaur", "recipe", "cooking", "bitcoin", "spreadsheet",
            ):
                if u_block not in {r.lower() for r in base_reject}:
                    base_reject.append(u_block)
            reject_if_any = base_reject or None
            subject_type = str(sc.get("subject_type") or "").strip().lower()
            if subject_type and subject_type not in ("generic", "scene", "video", "image"):
                if subject_type not in exact_q.lower() and subject_type in ("map", "diagram", "archival", "macro"):
                    exact_q = f"{exact_q} {subject_type}".strip()
                    preferred_media_type = "image" if subject_type in ("map", "diagram") else preferred_media_type
                    visual_mode = "photo_motion" if preferred_media_type == "image" else visual_mode
            stock_queries = sc.get("stock_queries") if isinstance(sc.get("stock_queries"), list) else None
            scene_visual_prompt = str(sc.get("ai_prompt") or sc.get("visual_prompt") or "").strip()
            scene_visual_source = str(sc.get("visual_source") or "stock").strip().lower()
            if scene_visual_source == "ai" and not scene_visual_prompt:
                scene_visual_source = "stock"
            media = fetch_scene_media(
                exact_query=exact_q,
                broad_query=broad_q,
                pexels_key=pexels_key,
                pixabay_key=pixabay_key,
                cache=cache,
                assets_dir=assets_dir,
                used_keys=used_keys,
                target_width=width,
                establishing_fallback=None,
                visual_mode=visual_mode,
                proper_name=proper_name,
                country_or_region=country_or_region,
                coordinates_or_context=coordinates_or_context,
                search_queries=search_queries,
                narration=narration,
                out_dir=out_dir,
                beat_number=idx,
                target_height=height,
                font_path=font_path,
                must_include_any=must_include_any,
                reject_if_any=reject_if_any,
                stock_queries=stock_queries,
                aspect_ratio=aspect_ratio,
                visual_prompt=scene_visual_prompt,
                visual_source=scene_visual_source,
                fallback_state=fallback_state,
                fluxnote_api_key=fluxnote_api_key,
                preferred_media_type=preferred_media_type,
                anchor_phrase=anchor_phrase,
                coverr_key=coverr_key,
            )
            if media is None:
                media_manifest.append({
                    "beat_number": idx,
                    "chapter_number": ch_num,
                    "proper_name": proper_name,
                    "country_or_region": country_or_region,
                    "coordinates_or_context": coordinates_or_context,
                    "start_sec": round(elapsed_sec, 2),
                    "duration_sec": round(dur, 2),
                    "source": "none",
                    "media_type": "none",
                    "source_url": "",
                    "license": "",
                    "author": "",
                    "title": "",
                    "query": exact_q,
                    "relevance_score": 0.0,
                    "verified": False,
                    "resolution_status": "failed",
                    "local_file": "",
                })
                log(f"  [ERROR] Media resolution failed on beat {idx} ('{proper_name or exact_q}'); recorded failure.")
                continue

            if media.get("credit"):
                asset_credits.append(media["credit"])

            prov = str(media.get("provider") or media["source"])
            src_key = (
                f"{media['source']}:{prov}:{media['media_type']}"
                if prov != media["source"]
                else f"{media['source']}:{media['media_type']}"
            )
            source_stats[src_key] = source_stats.get(src_key, 0) + 1
            log(f"[{idx}/{total}] Using {src_key} (score={media.get('relevance_score', 0)}) -> {media['path'].name} ({dur:.1f}s)")

            sfx_tag = str(sc.get("sfx_event") or sc.get("sfx_tag") or sc.get("sfx") or "none").strip()
            sfx_path = resolve_sfx_cue(sfx_tag, sfx_dir, freesound_key, cache)
            if sfx_path:
                log(f"[{idx}/{total}] Mixing SFX hit '{sfx_tag}' -> {sfx_path.name}")

            pattern_interrupt = str(sc.get("pattern_interrupt") or "none").strip().lower()
            next_is_new_chapter = (
                idx < total
                and _scene_chapter_number(scenes[idx], default=1) != ch_num
                and _scene_chapter_number(scenes[idx], default=1) >= 1
            )
            next_trans = (
                active_chapter_xfade
                if next_is_new_chapter
                else (str(scenes[idx].get("transition") or active_intra_xfade).lower() if idx < total else "cut")
            )
            silence_pad = 0.35 if pattern_interrupt == "brief_silence_before_reveal" else 0.0
            tail_pad = (
                0.0
                if next_trans == "cut"
                else (active_ch_xfade_sec if next_is_new_chapter else active_xfade_sec)
            ) + silence_pad
            motion = (
                "zoom_in"
                if pattern_interrupt == "cut_to_close_up"
                else str(sc.get("camera_motion") or ALLOWED_MOTIONS[(idx - 1) % len(ALLOWED_MOTIONS)])
            )
            # Lower-thirds are applied once on the master timeline after color grading so text stays crisp
            render_scene_segment(
                media_path=media["path"],
                media_type=media["media_type"],
                voice_mp3=vo_path,
                out_mp4=seg_path,
                duration_sec=dur,
                tail_pad_sec=tail_pad,
                motion=motion,
                width=width,
                height=height,
                chapter_label=ch_label,
                chapter_title=ch_title,
                show_full_card=False,
                font_path=font_path,
                sfx_path=sfx_path,
                chapter_number=ch_num,
                country_or_region=country_or_region,
                overlay=str(sc.get("overlay") or "none"),
            )
            rendered_files.append(seg_path)
            if is_new_chapter and ch_num >= 1 and len(rendered_files) > 1:
                seg_trans = active_chapter_xfade
                seg_fade_dur = active_ch_xfade_sec
            elif pattern_interrupt in ("cut_to_close_up", "hard_cut", "brief_silence_before_reveal"):
                seg_trans = "cut"
                seg_fade_dur = 0.0
            else:
                raw_t = str(sc.get("transition") or active_intra_xfade).lower()
                seg_trans = (
                    active_intra_xfade
                    if raw_t not in ("cut", "fade", "fadeblack", "fadegrays", "dissolve", "smoothleft", "smoothup", "wipeleft")
                    else raw_t
                )
                seg_fade_dur = 0.0 if seg_trans == "cut" else active_xfade_sec
            rendered_transitions.append(seg_trans)
            rendered_transition_durs.append(seg_fade_dur)
            actual_seg_dur = probe_duration(seg_path)
            effective_dur = max(0.1, actual_seg_dur - tail_pad)

            beat_timing_log.append({
                "beat_number": idx,
                "chapter_number": ch_num,
                "chapter_label": ch_label,
                "chapter_title": ch_title,
                "country_or_region": country_or_region,
                "proper_name": proper_name,
                "narration": narration,
                "is_chapter_start": bool(is_new_chapter and ch_num >= 1),
                "start_sec": elapsed_sec,
                "duration_sec": effective_dur,
            })
            media_manifest.append({
                "beat_number": idx,
                "chapter_number": ch_num,
                "proper_name": proper_name,
                "country_or_region": country_or_region,
                "coordinates_or_context": coordinates_or_context,
                "start_sec": round(elapsed_sec, 2),
                "duration_sec": round(effective_dur, 2),
                "source": media["source"],
                "provider": str(media.get("provider") or media["source"]),
                "media_type": media["media_type"],
                "source_url": str(media.get("source_url") or ""),
                "license": str(media.get("license") or ""),
                "author": str(media.get("author") or ""),
                "title": str(media.get("title") or media["path"].name),
                "query": str(media.get("query") or exact_q),
                "anchor_phrase": anchor_phrase,
                "preferred_media_type": preferred_media_type,
                "relevance_score": float(media.get("relevance_score") or 0.0),
                "verified": bool(media.get("verified", False)),
                "resolution_status": "resolved" if media.get("verified") else "map_card_fallback",
                "local_file": media["path"].name,
            })
            elapsed_sec += effective_dur

        if not rendered_files:
            raise RuntimeError("No scenes could be rendered (media resolution returned 0 usable scenes).")

        # Derive YouTube chapters STRICTLY from measured post-TTS beat durations
        chapter_groups: dict[int, list[dict[str, Any]]] = {}
        for item in beat_timing_log:
            chapter_groups.setdefault(int(item["chapter_number"]), []).append(item)

        chapter_timestamps: list[dict[str, Any]] = []
        for ch_num in sorted(chapter_groups.keys()):
            group = chapter_groups[ch_num]
            first = group[0]
            start_s = float(first["start_sec"])
            combined_text = " ".join(str(x["narration"]) for x in group)
            raw_ch_title = str(first["chapter_title"] or first["proper_name"] or f"Chapter {ch_num}")
            verified_title = (
                "Cold Open"
                if ch_num == 0
                else sanitize_chapter_title(raw_ch_title, str(first.get("proper_name") or ""), combined_text)
            )
            chapter_timestamps.append({
                "chapter_number": ch_num,
                "chapter_label": str(first["chapter_label"] or ""),
                "chapter_title": verified_title,
                "proper_name": str(first.get("proper_name") or ""),
                "start_sec": round(start_s, 2),
                "timestamp": format_timestamp(start_s),
            })

        stitched_path = ensure_confined(work_dir / "stitched.mp4", out_dir)
        print(
            f"Stitching {len(rendered_files)} normalized scenes ({width}x{height}@{FPS}fps, "
            f"fade={args.xfade:.2f}s / chapter fadeblack={args.chapter_xfade:.2f}s)..."
        )
        stitch_meta = stitch_all_scenes(
            rendered_files,
            rendered_transitions,
            work_dir,
            stitched_path,
            fade_sec=args.xfade,
            transition_durations=rendered_transition_durs,
        )
        stitched_dur = float(stitch_meta.get("total_duration") or probe_duration(stitched_path))
        silent_gaps = _detect_long_silences(stitched_path, noise_db=-48.0, min_dur_sec=3.2)
        if silent_gaps:
            log(f"  [AUDIO HEALTH WARNING] Detected {len(silent_gaps)} silent gap(s) > 3.2s in stitched voiceover: {silent_gaps[:5]}")
        else:
            log(f"  [AUDIO HEALTH] Continuous voiceover verified across entire {stitched_dur:.1f}s stitched timeline (0 silent gaps > 3.2s).")

        # Re-align EVERY caption cue onto the REAL post-xfade stitched timeline so captions NEVER drift or outlive voiceover!
        if len(beat_rel_cues) == len(rendered_files):
            fallback_starts = [float(b["start_sec"]) for b in beat_timing_log]
            aligned_cues = _realign_cues_to_stitched_timeline(
                beat_cues=beat_rel_cues,
                stitch_offsets=stitch_meta.get("offsets") or [],
                fallback_starts=fallback_starts,
                stitched_total_dur=stitched_dur,
            )
            if aligned_cues:
                all_cues = aligned_cues
                log(f"  [CAPTIONS] Locked {len(all_cues)} cues precisely to post-xfade stitched timeline (end <= {stitched_dur:.2f}s, zero drift).")

        external_sub = Path(args.subtitles).resolve() if args.subtitles.strip() else None
        if external_sub is not None and external_sub.is_file() and external_sub.stat().st_size > 0:
            sub_to_burn = external_sub
        else:
            srt_path = ensure_confined(out_dir / "captions.srt", out_dir)
            ass_path = ensure_confined(out_dir / "captions.ass", out_dir)
            write_srt_file(all_cues, srt_path)
            write_ass_file(all_cues, ass_path, width=width, height=height)
            sub_to_burn = ass_path

        # Build exact master-timeline timestamps for chapter transition SFX & 3.5s lower-thirds
        offset_by_idx = {int(o["index"]): o for o in stitch_meta.get("offsets") or []}
        chapter_transition_times: list[float] = []
        chapter_lower_thirds: list[dict[str, Any]] = []
        for seg_idx, item in enumerate(beat_timing_log):
            if not item.get("is_chapter_start"):
                continue
            ch_n = int(item["chapter_number"])
            if seg_idx > 0 and seg_idx in offset_by_idx:
                off_entry = offset_by_idx[seg_idx]
                trans_t = float(off_entry["offset"])
                chapter_transition_times.append(trans_t)
                num_card_start = max(3.95, trans_t)
            else:
                num_card_start = max(3.95, float(item["start_sec"]))
            # Only offset lower-third for the solo bold number reveal card when this IS a numbered listicle!
            lt_start = (
                num_card_start + CHAPTER_NUMBER_CARD_SEC + 0.08
                if is_numbered_video
                else max(4.0, num_card_start + 0.15)
            )
            lt_text = format_chapter_lower_third(
                chapter_number=ch_n,
                chapter_title=str(item.get("chapter_title") or ""),
                country_or_region=str(item.get("country_or_region") or ""),
                proper_name=str(item.get("proper_name") or ""),
                is_numbered=is_numbered_video,
            )
            chapter_lower_thirds.append({
                "chapter_number": ch_n,
                "text": lt_text,
                "num_card_start_sec": round(num_card_start, 3),
                "num_card_dur_sec": CHAPTER_NUMBER_CARD_SEC if is_numbered_video else 0.0,
                "start_sec": round(lt_start, 3),
                "duration_sec": CHAPTER_LOWER_THIRD_SEC,
            })

        transition_sfx_path = (
            ensure_chapter_transition_sfx(sfx_dir, work_dir)
            if chapter_transition_times
            else None
        )

        bgm_path, music_credit = select_background_music(
            music_dir=music_dir,
            music_hint=music_hint,
            title=title,
            work_dir=work_dir,
            assets_dir=assets_dir,
            cache=cache,
            freesound_key=freesound_key,
        )
        final_video = ensure_confined(out_dir / "video.mp4", out_dir)
        log(
            f"Finalizing master: color grade, {len(chapter_lower_thirds)} chapter lower-thirds, "
            f"subtitles ({sub_to_burn.name}), sidechain BGM ({args.bgm_volume:.2f}), {len(chapter_transition_times)} transition SFX ({TRANSITION_SFX_VOLUME:.2f}), "
            f"source_audio={SOURCE_VIDEO_AUDIO_VOLUME:.2f}, {TARGET_LOUDNORM_FILTER} -> {final_video.name}..."
        )
        finalize_with_subtitles_and_ducked_bgm(
            stitched_mp4=stitched_path,
            srt_path=sub_to_burn,
            bgm_path=bgm_path,
            bgm_volume=max(0.0, min(0.50, args.bgm_volume)),
            out_mp4=final_video,
            chapter_lower_thirds=chapter_lower_thirds,
            chapter_transition_times=chapter_transition_times,
            transition_sfx_path=transition_sfx_path,
            font_path=font_path,
            apply_color_grade=True,
            doc_title=title,
            opening_eyebrow=style_bundle["thumbnail"]["kicker"],
            enable_halation=bool(long_vis.get("enableHalation", True)),
            enable_progress_bar=bool(long_vis.get("enableProgressBar", True)),
            color_grade_filter=str(long_vis.get("colorGradeFilter") or DOC_COLOR_GRADE_FILTER),
            accent_hex=str(long_vis.get("accentHex") or "0xD4AF37"),
            panel_bg_hex=str(long_vis.get("panelBgHex") or "0x080D18"),
            lower_third_align=str(long_vis.get("lowerThirdAlign") or "bottom_left"),
            is_numbered=is_numbered_video,
        )

        final_duration_sec = probe_duration(final_video)
        chapter_timestamps = normalize_youtube_chapters(
            chapter_timestamps,
            total_duration_sec=final_duration_sec,
            min_gap_sec=10.0,
        )
        credits_path = ensure_confined(out_dir / "credits.txt", out_dir)
        manifest_path = ensure_confined(out_dir / "media_manifest.json", out_dir)
        write_credits_file(credits_path, title, hook, music_credit, chapter_timestamps, asset_credits)
        (out_dir / "chapters.json").write_text(json.dumps(chapter_timestamps, indent=2, ensure_ascii=False), encoding="utf-8")
        manifest_path.write_text(json.dumps(media_manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        contact_sheet_path = ensure_confined(out_dir / "contact_sheet.jpg", out_dir)
        log(f"Generating pre-upload contact sheet -> {contact_sheet_path.name}...")
        sheet_result = generate_contact_sheet(
            video_path=final_video,
            manifest_entries=media_manifest,
            total_duration_sec=final_duration_sec,
            out_jpg=contact_sheet_path,
            font_path=font_path,
            max_tiles=12,
        )

        qa_report = evaluate_pre_upload_qa(
            video_path=final_video,
            total_duration_sec=final_duration_sec,
            min_duration_sec=min_duration_sec,
            chapter_timestamps=chapter_timestamps,
            manifest_entries=media_manifest,
            expected_beat_count=total,
            contact_sheet_path=sheet_result,
            is_partial_test=is_partial_test,
        )
        sync_ok, sync_report = verify_final_audio_sync(final_video, max_drift_sec=DEFAULT_MAX_AV_DRIFT_SEC)
        qa_report["audioSync"] = sync_report
        if not sync_ok:
            qa_report["passed"] = False
            qa_report.setdefault("failures", []).append(f"Final MP4 audio sync check failed: {sync_report['reason']}")
        else:
            log(f"  [AUDIO SYNC] Verified final MP4 audio spans full video length (drift={sync_report['driftSec']:.3f}s <= {DEFAULT_MAX_AV_DRIFT_SEC:.2f}s).")
        qa_path = ensure_confined(out_dir / "qa_report.json", out_dir)
        qa_path.write_text(json.dumps(qa_report, indent=2, ensure_ascii=False), encoding="utf-8")
    finally:
        if not args.keep_temp:
            cleanup_temp_files(work_dir, assets_dir)

    # Generate distinct high-CTR thumbnail (1280x720 JPEG <= 2 MB)
    thumbnail_path: Path | None = None
    try:
        thumbnail_path = ensure_confined(out_dir / "thumbnail.jpg", out_dir)
        generate_cosmic_thumbnail(
            title=title,
            out_path=thumbnail_path,
            width=1280,
            height=720,
            kicker=style_bundle["thumbnail"]["kicker"],
            allow_network=True,
            style_variant=style_bundle["thumbnail"],
        )
        log(f"Generated thumbnail ({style_bundle['thumbnail']['id']}) -> {thumbnail_path} ({thumbnail_path.stat().st_size} bytes)")
    except Exception as exc:
        log(f"Warning: thumbnail generation failed ({exc}).")
        thumbnail_path = None

    # Build SEO tags, pinned comment, playlist name, end-screen plan & description
    long_angle = str(script.get("primary_niche") or script.get("niche") or script.get("angle") or "")
    long_hashtags = list(script.get("hashtags") or [])
    long_topic = str(script.get("topic") or title)
    long_tags = build_seo_tags(
        title=title,
        topic=long_topic,
        hashtags=long_hashtags,
        raw_tags=list(script.get("tags") or []),
        video_type="long",
        angle=long_angle,
    )
    (out_dir / "tags.json").write_text(json.dumps(long_tags, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    pinned_comment = build_pinned_comment(
        title=title,
        comment_prompt=str(script.get("comment_prompt") or ""),
        angle=long_angle,
        video_type="long",
    )
    (out_dir / "pinned_comment.txt").write_text(pinned_comment + "\n", encoding="utf-8")

    from youtube_uploader import resolve_category_id, resolve_playlist_name, resolve_video_language

    resolved_playlist = resolve_playlist_name(video_type="long", angle=long_angle)
    resolved_language = resolve_video_language()
    resolved_category = resolve_category_id(args.category_id, angle=long_angle)

    end_screen_plan = build_end_screen_plan(
        title=title,
        total_duration_sec=final_duration_sec,
        chapter_timestamps=chapter_timestamps,
        playlist_name=resolved_playlist,
    )
    (out_dir / "end_screen_plan.json").write_text(json.dumps(end_screen_plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Build varied, curiosity-driven YouTube description with chapters, CTA & attributions
    full_description = build_engaging_long_description(
        title=title,
        hook=str(script.get("youtube_description") or hook).strip(),
        chapter_timestamps=chapter_timestamps,
        asset_credits=asset_credits,
        tags=long_tags,
        desc_seed=style_bundle["descVariantIndex"],
        ending_takeaway=str(script.get("ending_takeaway") or ""),
        comment_prompt=pinned_comment,
        hashtags=long_hashtags,
    )
    (out_dir / "description.txt").write_text(full_description + "\n", encoding="utf-8")

    seo_meta = {
        "title": title,
        "videoType": "long",
        "angle": long_angle,
        "categoryId": resolved_category,
        "language": resolved_language,
        "playlistName": resolved_playlist,
        "tags": long_tags,
        "tagsCount": len(long_tags),
        "chaptersCount": len(chapter_timestamps),
        "pinnedComment": pinned_comment,
        "endScreenWindow": f"{end_screen_plan['endScreen']['startTimestamp']} - {end_screen_plan['endScreen']['endTimestamp']}",
        "infoCardCount": len(end_screen_plan.get("infoCards") or []),
    }
    (out_dir / "seo_metadata.json").write_text(json.dumps(seo_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    upload_srt_path = ensure_confined(out_dir / "captions.srt", out_dir)
    if not upload_srt_path.is_file():
        upload_srt_path = sub_to_burn if str(sub_to_burn).lower().endswith(".srt") else upload_srt_path

    result_payload: dict[str, Any] = {
        "mode": "render",
        "title": title,
        "videoPath": str(final_video),
        "thumbnailPath": str(thumbnail_path) if thumbnail_path else None,
        "creditsPath": str(credits_path),
        "manifestPath": str(manifest_path),
        "contactSheetPath": str(contact_sheet_path) if sheet_result else None,
        "qaReportPath": str(qa_path),
        "qaPassed": bool(qa_report["passed"]),
        "captionsPath": str(upload_srt_path if upload_srt_path.is_file() else sub_to_burn),
        "tagsPath": str(out_dir / "tags.json"),
        "tagsCount": len(long_tags),
        "playlistName": resolved_playlist,
        "categoryId": resolved_category,
        "language": resolved_language,
        "chaptersCount": len(chapter_timestamps),
        "pinnedComment": pinned_comment,
        "endScreenPlanPath": str(out_dir / "end_screen_plan.json"),
        "endScreenWindow": seo_meta["endScreenWindow"],
        "resolution": f"{width}x{height}",
        "durationSec": round(final_duration_sec, 2),
        "sceneCount": len(rendered_files),
        "sourceStats": source_stats,
        "assetCreditsCount": len(asset_credits),
        "privacyStatus": args.privacy_status,
    }

    if not qa_report["passed"]:
        log(f"[PRE-UPLOAD QA FAILED] Blocking upload; saved inspection artifacts in {out_dir}")
        for fail_msg in qa_report["failures"]:
            log(f"  - QA FAILURE: {fail_msg}")
        (out_dir / "result.json").write_text(json.dumps(result_payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(result_payload, indent=2))
        return 1

    if args.upload:
        log(
            f"Pre-upload QA passed! Uploading video.mp4 to YouTube Data API v3 "
            f"(privacy='{args.privacy_status}', cat={resolved_category}, lang={resolved_language}, "
            f"tags={len(long_tags)}, playlist='{resolved_playlist}')..."
        )
        upload_res = upload_to_youtube_private(
            video_path=final_video,
            title=title,
            description=full_description,
            tags=long_tags,
            category_id=resolved_category,
            privacy_status=args.privacy_status,
            notify_subscribers=bool(args.notify_subscribers),
            thumbnail_path=thumbnail_path,
            angle=long_angle,
            hashtags=long_hashtags,
            topic=long_topic,
            captions_path=upload_srt_path if upload_srt_path.is_file() else None,
            pinned_comment=pinned_comment,
            playlist_name=resolved_playlist,
        )
        result_payload["upload"] = upload_res
        result_payload["thumbnailUploaded"] = bool(upload_res.get("thumbnailUploaded"))

    (out_dir / "result.json").write_text(json.dumps(result_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result_payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
