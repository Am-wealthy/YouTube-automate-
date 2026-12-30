#!/usr/bin/env python3
"""
Single deterministic YouTube Shorts pipeline generator, validator, and uploader
for the vertical BlokwiseShort Remotion composition (1080x1920, 30fps, <= 59s).

Outputs inside --out-dir (default: remotion/):
  - manifest.json                  (beat timeline, HUD labels, stamps, callouts, media paths)
  - flow_prompts.txt               (policy-safe, single-action prompts for Google Flow on mobile)
  - public/media/fallback_bg.png   (clean 1080x1920 Ken Burns fallback image, zero internet)
  - public/audio/voice.mp3         (edge-tts + gTTS fallback, strictly 30-58s)
  - public/audio/music.mp3         (local assets/music/ track or subtle FFmpeg drone bed)
  - public/sfx/*.wav               (whoosh, impact, pop, tick, chime)

Manual-assisted Google Flow clips:
  Drop clip_1.mp4 .. clip_N.mp4 (or .mov/.webm/.png/.jpg/.jpeg/.webp) into
  remotion/public/media/ and this script maps beats 1..N automatically without
  re-downloading duplicates. Missing clips fall back cleanly to fallback_bg.png.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from thumbnail_builder import (  # noqa: E402
    build_engaging_short_description,
    generate_cosmic_thumbnail,
    upload_thumbnail_safe,
)
from music_picker import build_short_music_bed  # noqa: E402
from style_variants import pick_short_style  # noqa: E402
from edge_tts_director import (  # noqa: E402
    CORE_RETENTION_RULES,
    DIRECTOR_CAMERA_MOTIONS,
    DIRECTOR_OVERLAYS,
    DEFAULT_MAX_AV_DRIFT_SEC,
    DEFAULT_TTS_PITCH,
    DEFAULT_TTS_RATE,
    HUMAN_PACING_RULES,
    MAX_SENTENCE_GUARD_WORDS,
    PRIMARY_VOICE,
    SHORT_SCRIPT_STRUCTURE_RULES,
    SHORT_VOICE as DIRECTOR_SHORT_VOICE,
    TARGET_LOUDNORM_FILTER,
    build_voice_candidate_chain,
    check_audio_health_gate,
    clamp_word_timings,
    clean_display_title,
    ensure_complete_payoff_ending,
    ensure_hook_calls_out_title,
    ensure_spoken_number_lead,
    ensure_subject_locked_query,
    format_human_tts_narration,
    format_structured_short_script,
    infer_item_label,
    infer_main_subject,
    is_vague_query,
    master_video_audio_loudnorm,
    split_short_sentences_guard,
    stitch_audio_48k_stereo,
    synthesize_director_sfx_pack,
    verify_final_audio_sync,
)
from short_topic_engine import (  # noqa: E402
    pick_unique_short_topic,
    record_short_topic,
)
from longform_qa import (  # noqa: E402
    CHANNEL_NICHES,
    build_niche_isolation_block,
    detect_primary_niche,
)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

MIN_TOTAL_SEC = 30.0
MAX_TOTAL_SEC = 58.0
MIN_BEATS = 5
MAX_BEATS = 8
DEFAULT_VOICE = PRIMARY_VOICE
SHORT_VOICE = DIRECTOR_SHORT_VOICE
BACKUP_VOICES = (
    "en-US-AndrewNeural",
    "en-US-BrianNeural",
    "en-US-ChristopherNeural",
    "en-GB-RyanNeural",
)
ALLOWED_SFX_TAGS = ("whoosh", "boom_impact", "roar_growl", "wind_ambience", "impact", "pop", "tick", "chime", "none")
VIDEO_EXTS = (".mp4", ".mov", ".webm")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
FALLBACK_MEDIA_REL = "public/media/fallback_bg.png"

FLOW_STYLE_SUFFIX = (
    "Vertical 9:16 photorealistic documentary shot, consistent bright daylight test-site lighting, "
    "clean uncluttered background, single steady camera move, one clear subject in frame."
)

# Policy-safe replacements so Google Flow prompts never trigger safety blocks
POLICY_SAFE_REPLACEMENTS = (
    (r"\bexplod(?:e|es|ed|ing)\b", "separate"),
    (r"\bexplosions?\b", "sudden pressure release"),
    (r"\bcrash(?:es|ed|ing)?\b", "come to a sudden stop"),
    (r"\bslam(?:s|med|ming)?\b", "settle heavily"),
    (r"\bsmash(?:es|ed|ing)?\b", "press firmly"),
    (r"\bdestroy(?:s|ed|ing)?\b", "wear down"),
    (r"\bdestruction\b", "structural strain"),
    (r"\bcollapse(?:s|d|ing)?\b", "tilt downward"),
    (r"\bviolent(?:ly)?\b", "abruptly"),
    (r"\bblast(?:s|ed|ing)?\b", "gust"),
    (r"\bburn(?:s|ed|ing)?\b", "warm up"),
    (r"\bfire\b", "glow"),
    (r"\bshatter(?:s|ed|ing)?\b", "split along a seam"),
    (r"\bwreck(?:s|ed|ing)?\b", "damaged model"),
    (r"\bcatastroph(?:e|ic)\b", "major test failure"),
    (r"\bkill(?:s|ed|ing)?\b", "stop"),
    (r"\bdead\b", "inactive"),
    (r"\bdeath\b", "shutdown"),
    (r"\bblood\b", "red dye"),
    (r"\bgore\b", "debris"),
    (r"\bweapons?\b", "device"),
    (r"\bguns?\b", "launcher"),
    (r"\bshoot(?:s|ing)?\b", "release"),
    (r"\bvictims?\b", "observers"),
)

DEFAULT_TOPICS = (
    "Why Octopuses Have Three Hearts And Can Disappear In One Second",
    "The Hidden Creature That Can Technically Live Forever In The Ocean",
    "How One Lost Roman Recipe Outlasts Modern Concrete Underwater",
    "Why Pompeii Froze An Entire City In A Single Afternoon",
    "How Army Ants Build Living Bridges Across Jungle Gaps",
    "What Scientists Actually Found At The Bottom Of The Mariana Trench",
    "Why Tardigrades Can Survive The Vacuum Of Outer Space",
    "How Whales Send Songs Thousands Of Miles Under The Ocean",
    "The Unsolved Mystery Of The Deepest Hole Ever Drilled On Earth",
    "Why Some Beaches Suddenly Glow Electric Blue At Night",
    "How Migrating Birds Read Earths Invisible Magnetic Field",
    "How Ancient Builders Moved Massive Stone Blocks Without Cranes",
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT_DIR / "remotion"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def run_cmd(cmd: list[str], label: str) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"{label} failed (exit {res.returncode}): {(res.stderr or '')[-800:]}")


def probe_duration(path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return 0.0
    try:
        val = float((res.stdout or "").strip())
        return val if val > 0 else 0.0
    except ValueError:
        return 0.0


def strip_json_fences(raw: str) -> str:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def clean_spoken_text(text: str) -> str:
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", " ", str(text or ""))
    s = re.sub(r"[*_`#]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def sanitize_flow_prompt(raw: str, stage_title: str) -> str:
    s = clean_spoken_text(raw or "")
    if not s:
        s = f"Slow close-up showing the {stage_title.lower()} under calm daylight testing."
    for pat, repl in POLICY_SAFE_REPLACEMENTS:
        s = re.sub(pat, repl, s, flags=re.IGNORECASE)
    # Keep to one primary action sentence before appending consistent environment framing
    first_sentence = re.split(r"(?<=[.!?])\s+", s)[0].strip()
    first_sentence = first_sentence.rstrip(".!?")
    return f"{first_sentence}. {FLOW_STYLE_SUFFIX}"


def _pick_default_topic(allow_ai: bool = True, persist: bool = True) -> tuple[str, str]:
    """Select a genuinely unique Short topic rotating across 12 distinct categories."""
    return pick_unique_short_topic(
        topic_override=os.getenv("TOPIC_OVERRIDE", "").strip(),
        allow_ai=allow_ai,
        persist=persist,
    )


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if num != num:
        return default
    return max(lo, min(hi, num))


def discover_flow_clips(media_dir: Path) -> dict[int, tuple[str, str]]:
    """Scan remotion/public/media/ for user-supplied clip_1.mp4 .. clip_N.mp4 (or images)."""
    found: dict[int, tuple[str, str]] = {}
    if not media_dir.is_dir():
        return found

    all_exts = VIDEO_EXTS + IMAGE_EXTS
    candidates = sorted(p for p in media_dir.iterdir() if p.is_file() and p.suffix.lower() in all_exts)
    for p in candidates:
        stem = p.stem.lower()
        if stem == "fallback_bg":
            continue
        m = re.match(r"^(?:clip|shot|beat)[_-]?(\d+)$", stem)
        if not m:
            continue
        idx = int(m.group(1))
        if idx in found:
            # Prefer video over still image when both clip_N.mp4 and clip_N.png exist
            if found[idx][0] == "video":
                continue
        media_type = "video" if p.suffix.lower() in VIDEO_EXTS else "image"
        found[idx] = (media_type, f"public/media/{p.name}")
    return found


def ensure_fallback_image(out_dir: Path) -> Path:
    """Create a deterministic, crisp 1080x1920 blueprint-grid fallback PNG via FFmpeg."""
    dest = out_dir / FALLBACK_MEDIA_REL
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 2048:
        return dest
    run_cmd(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi",
            "-i", "color=c=#0f172a:s=1080x1920:d=1",
            "-vf", (
                "drawgrid=w=90:h=90:t=2:c=#1e293b@0.9,"
                "drawgrid=w=360:h=360:t=3:c=#334155@0.85,"
                "vignette=angle=PI/3.5"
            ),
            "-frames:v", "1",
            str(dest),
        ],
        "generate_fallback_bg",
    )
    return dest


def normalize_plan(raw_data: dict[str, Any], topic: str, media_dir: Path) -> dict[str, Any]:
    raw_title = str(raw_data.get("title") or topic).strip()
    if "#shorts" not in raw_title.lower():
        raw_title = f"{raw_title[:88].rstrip()} #shorts"
    title = raw_title[:100]

    chosen_topic_str = clean_spoken_text(raw_data.get("chosen_topic") or raw_data.get("chosenTopic") or topic)[:140]
    raw_niche = str(raw_data.get("primary_niche") or raw_data.get("primaryNiche") or "").strip()
    primary_niche = raw_niche if raw_niche in CHANNEL_NICHES else detect_primary_niche(chosen_topic_str or topic)
    main_subject = clean_spoken_text(raw_data.get("main_subject") or raw_data.get("mainSubject") or "")[:60]
    if not main_subject:
        main_subject = infer_main_subject(chosen_topic_str, title)

    raw_beats = raw_data.get("beats") or []
    if not isinstance(raw_beats, list) or not raw_beats:
        raise ValueError("Script output contained no beats.")

    clip_map = discover_flow_clips(media_dir)
    beats: list[dict[str, Any]] = []

    # First pass: determine explicit/detected entry numbers and normalize them to strict ascending 1, 2, 3, ...
    detected_nums: list[int] = []
    has_explicit_flags: list[bool] = []
    for raw_b in raw_beats[:MAX_BEATS]:
        if not isinstance(raw_b, dict):
            continue
        narr_peek = format_human_tts_narration(clean_spoken_text(raw_b.get("narration") or ""))
        if not narr_peek:
            continue
        b_label_peek = clean_spoken_text(raw_b.get("badgeLabel") or raw_b.get("badge_label") or "").upper()[:18]
        has_exp = ("entryNumber" in raw_b) or ("entry_number" in raw_b)
        raw_en = raw_b.get("entryNumber") if "entryNumber" in raw_b else raw_b.get("entry_number")
        en_val = 0
        if raw_en not in (None, ""):
            try:
                en_val = max(0, min(20, int(raw_en)))
            except (TypeError, ValueError):
                en_val = 0
        is_bookend = any(k in b_label_peek for k in ("HOOK", "INTRO", "TAKEAWAY", "ENDING", "OUTRO", "LOOP", "CTA"))
        if not has_exp and en_val == 0 and not is_bookend:
            m_nb = re.search(
                r"(?:^|\b)(?:#|NUMBER\s+|NO\.?\s*|PLACE\s+|ITEM\s+|STOP\s+|WONDER\s+|TOP\s+|FACT\s+|CLUE\s+|SECRET\s+)(\d{1,2})\b",
                f"{b_label_peek} {narr_peek[:45].upper()}",
            )
            if m_nb:
                en_val = max(0, min(20, int(m_nb.group(1))))
        detected_nums.append(en_val)
        has_explicit_flags.append(has_exp)

    seq_nums: list[int] = []
    seq_counter = 0
    for en_val in detected_nums:
        if en_val >= 1:
            seq_counter += 1
            seq_nums.append(seq_counter)
        else:
            seq_nums.append(0)

    valid_idx = 0
    for idx, b in enumerate(raw_beats[:MAX_BEATS], start=1):
        if not isinstance(b, dict):
            continue
        narration = format_human_tts_narration(clean_spoken_text(b.get("narration") or ""))
        if not narration:
            continue

        entry_num = seq_nums[valid_idx]
        orig_entry_num = detected_nums[valid_idx]
        has_explicit_entry_num = has_explicit_flags[valid_idx]
        valid_idx += 1

        anchor = clean_spoken_text(b.get("anchorPhrase") or b.get("anchor_phrase") or "")
        if not anchor or anchor.lower() not in narration.lower():
            words = narration.split()
            anchor = " ".join(words[: min(3, len(words))])

        try:
            attempt_num = max(1, min(12, int(b.get("attemptNumber") or idx)))
        except (TypeError, ValueError):
            attempt_num = idx

        stage_title = clean_spoken_text(b.get("stageTitle") or f"MOMENT {idx}").upper()[:30]
        if not stage_title:
            stage_title = f"MOMENT {idx}"

        badge_label = clean_spoken_text(b.get("badgeLabel") or b.get("badge_label") or "").upper()[:18]
        if not badge_label:
            badge_label = f"NUMBER {entry_num}" if entry_num >= 1 else f"FACT {attempt_num}"
        elif entry_num >= 1 and entry_num != orig_entry_num and re.match(r"^(?:NUMBER|#)\s*\d+$", badge_label, flags=re.IGNORECASE):
            badge_label = f"NUMBER {entry_num}"

        stamp = clean_spoken_text(b.get("statusStamp") or "").upper()[:14]
        sfx_raw = str(b.get("sfx") or b.get("sfxTag") or "whoosh").strip().lower()
        sfx_tag = sfx_raw if sfx_raw in ALLOWED_SFX_TAGS else ("boom_impact" if idx == 1 else "whoosh")
        cam_raw = str(b.get("cameraMotion") or b.get("camera_motion") or "").strip().lower()
        camera_motion = cam_raw if cam_raw in DIRECTOR_CAMERA_MOTIONS else DIRECTOR_CAMERA_MOTIONS[(idx - 1) % 4]
        ov_raw = str(b.get("overlay") or "none").strip().lower()
        overlay = ov_raw if ov_raw in DIRECTOR_OVERLAYS else "none"

        callouts: list[dict[str, float]] = []
        raw_callouts = b.get("callouts")
        if isinstance(raw_callouts, list):
            for c in raw_callouts[:3]:
                if isinstance(c, dict):
                    callouts.append({
                        "x": round(_clamp_float(c.get("x"), 0.08, 0.92, 0.5), 3),
                        "y": round(_clamp_float(c.get("y"), 0.14, 0.82, 0.48), 3),
                        "radius": round(_clamp_float(c.get("radius"), 0.04, 0.22, 0.085), 3),
                    })

        if idx in clip_map:
            media_type, media_url = clip_map[idx]
            media_source = "manual"
        else:
            media_type, media_url = "image", FALLBACK_MEDIA_REL
            media_source = "pending"

        flow_prompt = sanitize_flow_prompt(str(b.get("flowPrompt") or b.get("aiPrompt") or b.get("image_prompt") or ""), stage_title)
        raw_sq = clean_spoken_text(b.get("searchQuery") or b.get("search_query") or b.get("visualQuery") or b.get("visual_query") or "")[:90]
        raw_fq = clean_spoken_text(b.get("fallbackQuery") or b.get("fallback_query") or "")[:70]
        action_hint = f"{stage_title} {narration}"
        search_query = ensure_subject_locked_query(raw_sq, main_subject, action_hint=action_hint)
        fallback_query = ensure_subject_locked_query(raw_fq or raw_sq, main_subject, action_hint=action_hint, fallback_mode=True)
        ai_prompt = clean_spoken_text(b.get("aiPrompt") or b.get("ai_prompt") or b.get("image_prompt") or b.get("flowPrompt") or "")[:240]
        if main_subject and main_subject.lower() not in ai_prompt.lower():
            ai_prompt = f"{main_subject} — {ai_prompt}"[:240]
        fallback_visual = clean_spoken_text(b.get("fallbackVisual") or b.get("fallback_visual") or "")[:220]
        if not fallback_visual:
            fallback_visual = (
                f"Reuse a clean verified daylight shot of {main_subject or stage_title} with subtle zoom, "
                f"or display a labeled diagram highlighting {stage_title.lower()}."
            )[:220]
        match_check = clean_spoken_text(b.get("matchCheck") or b.get("match_check") or "")[:180]
        if not match_check:
            match_check = f"Directly shows {main_subject or 'the exact subject'} performing or revealing {stage_title.lower()}."[:180]
        media_pref = str(b.get("mediaPreference") or b.get("media_preference") or "video").strip().lower()
        if media_pref not in ("video", "image", "ai"):
            media_pref = "video"

        clean_title_display = clean_display_title(title)
        if idx == 1 and entry_num == 0 and clean_title_display:
            narration = ensure_hook_calls_out_title(narration, title)

        if entry_num >= 1 and (idx == 1 or entry_num != (beats[-1].get("entryNumber") if beats else 0)):
            item_lbl = infer_item_label(topic)
            narration = ensure_spoken_number_lead(narration, entry_num, item_label=item_lbl)

        on_screen_visual = clean_spoken_text(b.get("onScreenVisual") or b.get("on_screen_visual") or "")[:280]
        if entry_num >= 1 and orig_entry_num != entry_num and on_screen_visual:
            on_screen_visual = re.sub(
                r"\bBOLD\s+NUMBER\s+\d+\b",
                f"BOLD NUMBER {entry_num}",
                on_screen_visual,
                flags=re.IGNORECASE,
            )
        if not on_screen_visual:
            vis_core = ai_prompt or search_query or flow_prompt or stage_title
            on_screen_visual = (
                f"BOLD NUMBER {entry_num} pops up alone on screen FIRST — then cut to: {vis_core}"
                if entry_num >= 1
                else vis_core
            )[:280]
        if idx == 1 and entry_num == 0 and clean_title_display:
            if clean_title_display.lower() not in on_screen_visual.lower() or "TITLE CARD" not in on_screen_visual.upper():
                vis_tail = re.sub(
                    r"^TITLE\s+CARD\b.*?then\s+cut\s+to:\s*",
                    "",
                    on_screen_visual,
                    flags=re.IGNORECASE,
                ).strip()
                on_screen_visual = (
                    f"TITLE CARD pasted boldly front-center: '{clean_title_display}' FIRST as voiceover calls it out — "
                    f"then cut to: {vis_tail}"
                )[:320]
        on_screen_text = clean_spoken_text(b.get("onScreenText") or b.get("on_screen_text") or "")[:40]
        if not on_screen_text:
            on_screen_text = stage_title
        music_cue = clean_spoken_text(b.get("musicCue") or b.get("music_cue") or "")[:90]

        entry: dict[str, Any] = {
            "id": idx,
            "durationSec": round(_clamp_float(b.get("durationSec"), 3.2, 10.5, 5.0), 2),
            "attemptNumber": attempt_num,
            "badgeLabel": badge_label,
            "stageTitle": stage_title,
            "anchorPhrase": anchor,
            "narration": narration,
            "onScreenVisual": on_screen_visual,
            "onScreenText": on_screen_text,
            "mediaType": media_type,
            "mediaUrl": media_url,
            "mediaSource": media_source,
            "searchQuery": search_query,
            "visualQuery": search_query,
            "fallbackQuery": fallback_query,
            "fallbackVisual": fallback_visual,
            "matchCheck": match_check,
            "aiPrompt": ai_prompt,
            "mediaPreference": media_pref,
            "flowPrompt": flow_prompt,
            "cameraMotion": camera_motion,
            "overlay": overlay,
            "sfxTag": sfx_tag,
            "sfxUrl": "" if sfx_tag == "none" else _resolve_preferred_sfx_url(sfx_tag),
        }
        if music_cue:
            entry["musicCue"] = music_cue
        if entry_num >= 1:
            entry["entryNumber"] = entry_num
        elif has_explicit_entry_num:
            entry["entryNumber"] = 0
        if stamp:
            entry["statusStamp"] = stamp
        if callouts:
            entry["callouts"] = callouts
        beats.append(entry)

    if len(beats) < MIN_BEATS:
        raise ValueError(f"Expected at least {MIN_BEATS} beats, got {len(beats)}.")

    raw_tags = raw_data.get("hashtags") or []
    hashtags: list[str] = []
    if isinstance(raw_tags, list):
        for tg in raw_tags:
            t = re.sub(r"[^A-Za-z0-9_]", "", str(tg or "").strip().lstrip("#"))
            if t and f"#{t}" not in hashtags:
                hashtags.append(f"#{t}")
            if len(hashtags) >= 5:
                break

    ending_takeaway = clean_spoken_text(raw_data.get("ending_takeaway") or raw_data.get("endingTakeaway") or "")[:180]
    beats[-1]["narration"] = ensure_complete_payoff_ending(
        beats[-1]["narration"],
        hook_narration=beats[0]["narration"],
        takeaway=ending_takeaway,
    )
    if beats[-1]["anchorPhrase"].lower() not in beats[-1]["narration"].lower():
        tail_words = beats[-1]["narration"].split()
        beats[-1]["anchorPhrase"] = " ".join(tail_words[: min(3, len(tail_words))])

    return {
        "primaryNiche": primary_niche,
        "mainSubject": main_subject,
        "title": title,
        "chosenTopic": chosen_topic_str,
        "thumbnailIdea": clean_spoken_text(raw_data.get("thumbnail_idea") or raw_data.get("thumbnailIdea") or "")[:180],
        "hookLine": clean_spoken_text(beats[0]["narration"] if beats else (raw_data.get("hook_line") or raw_data.get("hookLine") or ""))[:220],
        "endingTakeaway": ending_takeaway,
        "commentPrompt": clean_spoken_text(raw_data.get("comment_prompt") or raw_data.get("commentPrompt") or "")[:160],
        "loopBridge": "",
        "hashtags": hashtags,
        "beats": beats,
    }


def write_flow_prompts(path: Path, title: str, beats: list[dict[str, Any]]) -> None:
    lines = [
        f"TITLE: {title}",
        "Save generated clips into: remotion/public/media/clip_1.mp4 .. clip_N.mp4 (or .png/.jpg)",
        "Note: Prompts are pre-sanitized to be policy-safe with one clear action per shot.",
        "",
    ]
    for b in beats:
        lines.append(f"=== clip_{b['id']}.mp4 | ATTEMPT {b['attemptNumber']}: {b['stageTitle']} ({b['durationSec']:.1f}s) ===")
        lines.append(f"Narration: {b['narration']}")
        lines.append(f"Prompt: {b.get('flowPrompt', '')}")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def generate_script_with_gemini(
    topic: str,
    media_dir: Path,
    story_angle: dict[str, str] | None = None,
) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required in environment.")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    models: list[str] = []
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    if env_model and not env_model.startswith(("gemini-1.5", "gemini-2.0", "gemini-pro")):
        models.append(env_model)
    for m in ("gemini-helium", "gemini-3.5-flash-lite"):
        if m not in models:
            models.append(m)

    angle_block = ""
    if story_angle and story_angle.get("instruction"):
        angle_block = (
            f"\nSTORY STRUCTURE FOR THIS VIDEO ({story_angle.get('label', 'Unique Angle')}):\n"
            f"- {story_angle['instruction']}\n"
        )

    primary_niche = detect_primary_niche(topic)
    niche_lock = build_niche_isolation_block(primary_niche, topic)

    prompt = f"""You are an expert YouTube Shorts scriptwriter and automated video pipeline director writing strictly inside ONE locked niche: {primary_niche}.
Write ONE ultra-gripping, high-retention vertical Short about:
"{topic}"
{angle_block}
{niche_lock}

{HUMAN_PACING_RULES}

{CORE_RETENTION_RULES}

{SHORT_SCRIPT_STRUCTURE_RULES}

STRICT RULES:
1. Return ONLY valid JSON (no markdown fences, no commentary).
2. Produce EXACTLY 7 fast-paced beats (3 to 5 seconds each — change visual or camera action every 3–5 seconds!) strictly in this editing order:
   - Beat 1 (THE HOOK): Paste the Clickable Title boldly front-center from 0:00 while [VOICEOVER] calls out that Clickable Title FIRST, immediately followed by a compelling question or intriguing Curiosity Gap open loop (e.g., "Number four is the most surprising."). Set "entryNumber": 0, "badgeLabel": "THE HOOK".
   - Beats 2, 3, 4, 5, 6 (NUMBERED COUNTDOWN): Present 5 crisp, sequential points numbered 1, 2, 3, 4, 5 ("entryNumber": 1..5, "badgeLabel": "NUMBER 1".."NUMBER 5").
     * On EACH numbered beat, "onScreenVisual" MUST state the BOLD NUMBER pop-up FIRST followed by the exact image/video clip needed (e.g., "BOLD NUMBER 1 — Aerial drone shot of...").
     * On EACH numbered beat, "narration" ([VOICEOVER]) MUST be engaging, conversational, simple enough for a child, and explicitly announce the number transition (e.g., "Number one. The first...").
   - Beat 7 (ENDING & ENGAGEMENT QUESTION — COMPLETE PAYOFF): Deliver a 1-sentence takeaway ending on a COMPLETE, satisfying payoff line, plus 1 simple comment question. Do NOT repeat or append Beat 1's opening hook sentence, and NEVER cut off mid-sentence. Set "entryNumber": 0, "badgeLabel": "TAKEAWAY".
3. Lock onto the single chosen topic and ONE exact main subject from the first word to the last. Never drift, ramble, exaggerate beyond what is visible, or repeat points in circles. Every sentence adds NEW information directly tied to the topic.
4. Total spoken duration MUST be between 32 and 52 seconds (~85 to 125 spoken words total; ~11–18 words per beat using short 6–12 word sentences and "..." dramatic pauses).
5. "anchorPhrase" MUST be an exact 2-4 word substring copied from that beat's narration.
6. "stageTitle" MUST be 2-4 punchy uppercase words (e.g. "THREE BEATING HEARTS", "BURIED IN ASH").
7. "onScreenText" MUST be 2-4 bold uppercase highlight words to reinforce the spoken point.
8. SUBJECT-LOCKED "searchQuery": ALWAYS format as "[Exact Main Subject] + [Specific Action or Feature in This Beat]" (e.g. "octopus color change reef", "concrete dam spillway stepped cascade"). NEVER use vague single-word queries like "water", "fish", "nature", "city", or "people".
9. "fallbackQuery": Shorter 2-4 word backup query that STILL includes the exact main subject name (e.g. "octopus swimming reef", "concrete dam spillway"). NEVER single-word generic terms.
10. "fallbackVisual": Clean, subject-accurate backup description (verified shot of the main subject with zoom/pan, or labeled diagram) if stock footage is unavailable — NEVER random filler or abstract textures.
11. "matchCheck": One short sentence explaining how the chosen visual directly proves this beat's narration.
12. "mediaPreference" MUST be "video" for real-world animals/nature/places/science, "image" for specific historical photos/artifacts/NASA space shots, or "ai" ONLY for impossible/unseen scenes (ancient cities alive, deep-sea mysteries, microscopic views).
13. "aiPrompt" MUST describe ONE dynamic, action-oriented vertical 9:16 documentary scene naming the exact main subject (camera angle, bright clear lighting, mid-action motion, zero text).
14. "cameraMotion" MUST be one of: "zoom_in_slow", "zoom_out_slow", "pan_left", "pan_right", "shake_intense".
15. "overlay" MUST be one of: "embers_fire", "fog_mist", "dust_particles", "rain_storm", "light_rays", "none".
16. "flowPrompt": 1 short, policy-safe single-action visual prompt (never use crash, explode, slam, smash, destroy, collapse, violent, fire, burn, kill, blood).
17. "statusStamp" (optional, use on 2-4 beats): 1 short uppercase word (e.g. "SHOCKING", "RARE", "REAL", "HIDDEN", "PROVEN", "SOLVED", "CRACKS", "HOLDS").
18. "callouts" (optional, include on 0-2 beats): array with 1 object {{"x": 0.5, "y": 0.48, "radius": 0.085}} (normalized 0..1 coordinates).
19. "sfx" MUST be one of: "whoosh", "boom_impact", "roar_growl", "wind_ambience", "none".
20. "musicCue": subtle 3–6 word background music energy cue (e.g. "soft curious pulse underneath").
21. Include "chosen_topic", "main_subject" (exact 2–4 word subject name), "title", "thumbnail_idea" (simple high-contrast visual + 2–3 bold words for Long-Form companion), "hook_line", "ending_takeaway", "comment_prompt", and "hashtags" (3 to 5 specific hashtags matching the exact topic).

EXACT JSON SCHEMA:
{{
  "primary_niche": "{primary_niche}",
  "main_subject": "Giant Pacific Octopus",
  "chosen_topic": "Exact single topic in 1 line",
  "title": "Short clear clickable title with main keyword #shorts",
  "thumbnail_idea": "High-contrast visual concept + 2-3 BOLD WORDS",
  "hook_line": "Topic stated clearly + compelling curiosity-gap question matching Beat 1",
  "ending_takeaway": "1-sentence simple complete payoff takeaway",
  "comment_prompt": "1 easy question to spark comments",
  "hashtags": ["#Octopus", "#MarineLife", "#AnimalFacts", "#Shorts"],
  "beats": [
    {{
      "id": 1,
      "durationSec": 4.2,
      "attemptNumber": 1,
      "entryNumber": 0,
      "badgeLabel": "THE HOOK",
      "stageTitle": "WAIT FOR NUMBER FOUR",
      "anchorPhrase": "five bizarre secrets",
      "narration": "Five Bizarre Octopus Secrets. Number four breaks every ocean rule. Ready?",
      "onScreenVisual": "TITLE CARD pasted boldly front-center: 'Five Bizarre Octopus Secrets' FIRST as voiceover calls it out — then cut to: Extreme close-up vertical shot of a giant Pacific octopus shifting colors instantly over a sunlit coral reef.",
      "onScreenText": "5 BIZARRE SECRETS",
      "searchQuery": "giant pacific octopus color change reef",
      "fallbackQuery": "giant pacific octopus reef",
      "fallbackVisual": "Clean labeled close-up of a giant Pacific octopus highlighting skin pigment cells changing color.",
      "matchCheck": "Shows the exact octopus rapidly changing skin color, proving the hook's core claim.",
      "mediaPreference": "video",
      "aiPrompt": "Close-up vertical shot of a giant Pacific octopus shifting skin color over a sunlit coral reef, bright crisp detail, zero text.",
      "cameraMotion": "zoom_in_slow",
      "overlay": "light_rays",
      "statusStamp": "HIDDEN",
      "flowPrompt": "A giant Pacific octopus gliding across a sunlit coral reef while shifting skin color.",
      "sfx": "boom_impact",
      "musicCue": "soft curious pulse builds"
    }},
    {{
      "id": 2,
      "durationSec": 4.5,
      "attemptNumber": 1,
      "entryNumber": 1,
      "badgeLabel": "NUMBER 1",
      "stageTitle": "THREE BEATING HEARTS",
      "anchorPhrase": "three hearts",
      "narration": "Number one. The first secret is three hearts. Two pump blood to the gills... one feeds the body.",
      "onScreenVisual": "BOLD NUMBER 1 pops up alone on screen FIRST — then cut to close-up of a giant Pacific octopus pulsing its mantle while swimming.",
      "onScreenText": "3 BEATING HEARTS",
      "searchQuery": "giant pacific octopus swimming mantle pulse",
      "fallbackQuery": "giant pacific octopus swimming",
      "fallbackVisual": "Labeled anatomical diagram of a giant Pacific octopus pointing to its two gill hearts and one body heart.",
      "matchCheck": "Shows the octopus mantle pulsing directly where its three hearts pump blood.",
      "mediaPreference": "video",
      "aiPrompt": "Bright underwater close-up vertical shot of a giant Pacific octopus pulsing forward through clear sunlit water, zero text.",
      "cameraMotion": "pan_right",
      "overlay": "light_rays",
      "flowPrompt": "Close-up of a giant Pacific octopus swimming steadily through sunlit blue water.",
      "sfx": "whoosh",
      "musicCue": "steady low rhythm"
    }}
  ]
}}"""

    last_err: Exception | None = None
    for model_name in models:
        for attempt in range(1, 3):
            try:
                log(f"Calling Gemini ({model_name}, attempt {attempt}/2) for topic: '{topic}'...")
                cfg_kwargs: dict[str, Any] = {"response_mime_type": "application/json"}
                if not model_name.startswith(("gemini-helium", "gemini-4-")):
                    cfg_kwargs["temperature"] = 0.7
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
                raw = strip_json_fences(getattr(resp, "text", "") or "")
                parsed = json.loads(raw)
                return normalize_plan(parsed, topic, media_dir)
            except Exception as exc:
                last_err = exc
                log(f"  Gemini attempt failed ({model_name}): {str(exc)[:200]}")

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        try:
            import urllib.request

            groq_model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile"
            log(f"Falling back to Groq ({groq_model}) for Short script...")
            body = json.dumps({
                "model": groq_model,
                "messages": [
                    {"role": "system", "content": "Respond with valid JSON ONLY."},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.5,
                "max_tokens": 3072,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/chat/completions",
                data=body,
                headers={
                    "Authorization": f"Bearer {groq_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "YouTubeAutomateShorts/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = strip_json_fences((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
            parsed = json.loads(raw)
            return normalize_plan(parsed, topic, media_dir)
        except Exception as exc:
            last_err = exc
            log(f"  Groq fallback failed: {str(exc)[:200]}")

    raise RuntimeError(f"All Gemini (and Groq fallback) attempts failed: {last_err}")


def build_sample_plan(topic: str, media_dir: Path) -> dict[str, Any]:
    """Deterministic fixture strictly for --sample / offline smoke tests using Hook -> Number 1..5 -> Complete Payoff."""
    sample_topic = topic if (topic and "dam" in topic.lower()) else "5 Engineering Steps That Stop A River From Eroding A Concrete Dam"
    return normalize_plan(
        {
            "chosen_topic": sample_topic,
            "main_subject": "Concrete Dam Spillway",
            "title": "5 Ways Engineers Stop Rivers From Eroding Dams #shorts",
            "thumbnail_idea": "Huge turquoise river pouring over a glowing concrete dam — UNBREAKABLE DAM",
            "hook_line": "5 Ways Engineers Stop Rivers From Eroding Dams. Wait until you see step four!",
            "ending_takeaway": "Smart spillway shapes calm rushing water far better than thick concrete alone.",
            "comment_prompt": "Which engineering step surprised you the most?",
            "hashtags": ["#Engineering", "#DamScience", "#HowItWorks", "#Shorts"],
            "beats": [
                {
                    "id": 1,
                    "durationSec": 4.4,
                    "attemptNumber": 1,
                    "entryNumber": 0,
                    "badgeLabel": "THE HOOK",
                    "stageTitle": "WAIT FOR STEP FOUR",
                    "anchorPhrase": "chewing through solid stone",
                    "narration": "5 Ways Engineers Stop Rivers From Eroding Dams. How do they stop water from chewing through solid stone?",
                    "onScreenVisual": "TITLE CARD pasted boldly front-center: '5 Ways Engineers Stop Rivers From Eroding Dams' FIRST as voiceover calls it out — then cut to: Wide dramatic vertical shot of rushing river water dropping straight over a tall concrete dam spillway.",
                    "onScreenText": "5 DAM SECRETS",
                    "searchQuery": "concrete dam spillway rushing river discharge",
                    "fallbackQuery": "concrete dam spillway water",
                    "fallbackVisual": "Labeled wide cross-section of a tall concrete dam spillway showing falling river force.",
                    "matchCheck": "Shows rushing river water dropping over a concrete dam spillway, setting up the erosion question.",
                    "statusStamp": "REAL",
                    "flowPrompt": "Wide view of clear river water flowing steadily over a tall sunlit concrete dam spillway.",
                    "cameraMotion": "zoom_in_slow",
                    "overlay": "fog_mist",
                    "sfx": "boom_impact",
                    "musicCue": "soft tense pulse starts",
                },
                {
                    "id": 2,
                    "durationSec": 4.5,
                    "attemptNumber": 1,
                    "entryNumber": 1,
                    "badgeLabel": "NUMBER 1",
                    "stageTitle": "FLAT CONCRETE APRON",
                    "anchorPhrase": "carves away the base",
                    "narration": "Number one. The first design drops water onto flat concrete... and it carves away the base.",
                    "onScreenVisual": "BOLD NUMBER 1 pops up alone on screen FIRST — then cut to water pouring down a smooth concrete dam spillway onto a flat concrete apron.",
                    "onScreenText": "FLAT FLOOR FAILS",
                    "searchQuery": "concrete dam spillway flat apron erosion",
                    "fallbackQuery": "concrete dam spillway apron",
                    "fallbackVisual": "Labeled cutaway diagram of a concrete dam spillway showing fast flow carving under a flat apron.",
                    "matchCheck": "Shows high-speed water hitting a flat concrete apron where base erosion begins.",
                    "statusStamp": "LEAKS",
                    "callouts": [{"x": 0.52, "y": 0.54, "radius": 0.09}],
                    "flowPrompt": "Water flowing down a smooth concrete chute onto a flat stone apron with gentle ripples.",
                    "cameraMotion": "pan_right",
                    "sfx": "whoosh",
                    "musicCue": "steady curious rhythm",
                },
                {
                    "id": 3,
                    "durationSec": 4.5,
                    "attemptNumber": 2,
                    "entryNumber": 2,
                    "badgeLabel": "NUMBER 2",
                    "stageTitle": "THICKER SLAB FLOOR",
                    "anchorPhrase": "still slips underneath",
                    "narration": "Number two. The second design doubles floor thickness... yet fast water still slips underneath.",
                    "onScreenVisual": "BOLD NUMBER 2 pops up alone on screen FIRST — then cut to side cutaway view of a thick concrete dam spillway slab with water streaming along the seam.",
                    "onScreenText": "DOUBLE THICKNESS",
                    "searchQuery": "concrete dam spillway thick slab seam",
                    "fallbackQuery": "concrete dam spillway slab",
                    "fallbackVisual": "Labeled side diagram showing seepage slipping beneath a doubled concrete dam spillway slab.",
                    "matchCheck": "Shows the thick concrete spillway slab seam where pressurized water pushes underneath.",
                    "statusStamp": "CRACKS",
                    "callouts": [{"x": 0.48, "y": 0.58, "radius": 0.085}],
                    "flowPrompt": "Side view of a thick concrete slab model with clear water streaming steadily along the seam.",
                    "cameraMotion": "zoom_out_slow",
                    "sfx": "whoosh",
                    "musicCue": "steady curious rhythm",
                },
                {
                    "id": 4,
                    "durationSec": 4.5,
                    "attemptNumber": 3,
                    "entryNumber": 3,
                    "badgeLabel": "NUMBER 3",
                    "stageTitle": "DEEP ROCK PILES",
                    "anchorPhrase": "lifts the outer wall",
                    "narration": "Number three. The third design drives deep rock piles... but trapped pressure lifts the outer wall.",
                    "onScreenVisual": "BOLD NUMBER 3 pops up alone on screen FIRST — then cut to architectural cutaway showing vertical foundation piles under a concrete dam spillway wall.",
                    "onScreenText": "TRAPPED PRESSURE",
                    "searchQuery": "concrete dam spillway foundation rock piles",
                    "fallbackQuery": "concrete dam spillway foundation",
                    "fallbackVisual": "Labeled cutaway showing deep rock piles and upward water pressure beneath the outer spillway wall.",
                    "matchCheck": "Shows the foundation piles and trapped uplift pressure acting beneath the concrete wall.",
                    "statusStamp": "TILTS",
                    "flowPrompt": "Architectural cutaway model showing vertical foundation columns beneath a concrete wall with water passing.",
                    "cameraMotion": "pan_left",
                    "sfx": "whoosh",
                    "musicCue": "subtle riser tension",
                },
                {
                    "id": 5,
                    "durationSec": 4.6,
                    "attemptNumber": 4,
                    "entryNumber": 4,
                    "badgeLabel": "NUMBER 4",
                    "stageTitle": "STEPPED STONE CHANNEL",
                    "anchorPhrase": "cuts the speed down",
                    "narration": "Number four. The fourth design adds stone steps... and each step cuts the speed down.",
                    "onScreenVisual": "BOLD NUMBER 4 pops up alone on screen FIRST — then cut to water cascading calmly down a stepped concrete dam spillway channel.",
                    "onScreenText": "STEPS SLOW WATER",
                    "searchQuery": "concrete dam spillway stepped channel cascade",
                    "fallbackQuery": "concrete dam spillway stepped",
                    "fallbackVisual": "Reuse verified concrete dam spillway shot with slow zoom or show a labeled stepped-channel energy diagram.",
                    "matchCheck": "Shows water breaking speed down each spillway step exactly as narrated.",
                    "statusStamp": "SLOWS",
                    "flowPrompt": "Water cascading calmly down a stepped concrete staircase channel in bright daylight.",
                    "cameraMotion": "zoom_in_slow",
                    "overlay": "light_rays",
                    "sfx": "whoosh",
                    "musicCue": "warm lift underneath",
                },
                {
                    "id": 6,
                    "durationSec": 4.8,
                    "attemptNumber": 5,
                    "entryNumber": 5,
                    "badgeLabel": "NUMBER 5",
                    "stageTitle": "QUIET STILLING BASIN",
                    "anchorPhrase": "protects the whole dam",
                    "narration": "Number five. The fifth design pools water in a stilling basin... and protects the whole dam for decades.",
                    "onScreenVisual": "BOLD NUMBER 5 pops up alone on screen FIRST — then cut to calm turquoise water flowing gently out of a concrete dam spillway stilling basin in sunlight.",
                    "onScreenText": "STILLING BASIN WINS",
                    "searchQuery": "concrete dam spillway stilling basin outflow",
                    "fallbackQuery": "concrete dam spillway basin",
                    "fallbackVisual": "Labeled diagram of a concrete dam spillway stilling basin absorbing turbulence into calm river outflow.",
                    "matchCheck": "Shows the quiet stilling basin calming the river at the foot of the dam.",
                    "statusStamp": "HOLDS",
                    "callouts": [{"x": 0.5, "y": 0.5, "radius": 0.1}],
                    "flowPrompt": "Wide steady view of calm turquoise water flowing gently out of a concrete spillway basin in sunlight.",
                    "cameraMotion": "zoom_out_slow",
                    "overlay": "light_rays",
                    "sfx": "boom_impact",
                    "musicCue": "warm resolving chord",
                },
                {
                    "id": 7,
                    "durationSec": 4.6,
                    "attemptNumber": 6,
                    "entryNumber": 0,
                    "badgeLabel": "TAKEAWAY",
                    "stageTitle": "SMART SHAPES WIN",
                    "anchorPhrase": "smart spillway shapes",
                    "narration": "Smart spillway shapes calm rushing rivers far better than brute concrete thickness ever could. Which engineering step surprised you most?",
                    "onScreenVisual": "Slow pull-back shot of calm sunlit river flowing away from the sturdy concrete dam spillway.",
                    "onScreenText": "COMMENT BELOW",
                    "searchQuery": "concrete dam spillway calm river overview",
                    "fallbackQuery": "concrete dam spillway overview",
                    "fallbackVisual": "Reuse verified wide shot of the concrete dam spillway with gentle zoom-out motion.",
                    "matchCheck": "Shows the finished dam spillway calmly managing river flow, visually confirming the takeaway.",
                    "flowPrompt": "Calm sunlit aerial pullback view of a sturdy concrete dam holding a quiet turquoise river.",
                    "cameraMotion": "zoom_out_slow",
                    "sfx": "whoosh",
                    "musicCue": "soft warm resolve",
                },
            ],
        },
        sample_topic,
        media_dir,
    )


def _resolve_preferred_sfx_url(sfx_tag: str) -> str:
    """Prefer real user-supplied SFX in assets/sfx/ (.mp3/.wav/.ogg/.m4a) over synthesized WAVs."""
    user_sfx_dir = ROOT_DIR / "assets" / "sfx"
    if user_sfx_dir.is_dir():
        for ext in (".mp3", ".wav", ".ogg", ".m4a"):
            cand = user_sfx_dir / f"{sfx_tag}{ext}"
            if cand.is_file() and cand.stat().st_size > 1024:
                return f"public/sfx/{sfx_tag}{ext}"
    return f"public/sfx/{sfx_tag}.wav"


def synthesize_sfx_pack(sfx_dir: Path) -> None:
    """Copy any real user SFX from assets/sfx/ first, then synthesize missing fallback WAVs via FFmpeg."""
    sfx_dir.mkdir(parents=True, exist_ok=True)
    user_sfx_dir = ROOT_DIR / "assets" / "sfx"
    if user_sfx_dir.is_dir():
        for f in sorted(user_sfx_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a") and f.stat().st_size > 1024:
                dst = sfx_dir / f.name
                if not dst.is_file() or dst.stat().st_size != f.stat().st_size:
                    shutil.copy2(f, dst)

    specs = {
        "whoosh": (
            "anoisesrc=color=pink:duration=0.45:amplitude=0.55",
            "bandpass=f=650:width_type=h:w=900,afade=t=in:st=0:d=0.14,afade=t=out:st=0.22:d=0.23,volume=0.85",
        ),
        "impact": (
            "sine=frequency=68:duration=0.55",
            "lowpass=f=180,afade=t=in:st=0:d=0.008,afade=t=out:st=0.08:d=0.47,volume=0.95",
        ),
        "pop": (
            "sine=frequency=520:duration=0.12",
            "asetrate=48000*1.35,aresample=48000,afade=t=in:st=0:d=0.006,afade=t=out:st=0.03:d=0.09,volume=0.65",
        ),
        "tick": (
            "sine=frequency=1450:duration=0.06",
            "afade=t=in:st=0:d=0.002,afade=t=out:st=0.01:d=0.05,volume=0.5",
        ),
        "chime": (
            "sine=frequency=587.33:duration=0.95",
            "lowpass=f=2400,afade=t=in:st=0:d=0.015,afade=t=out:st=0.14:d=0.81,volume=0.55",
        ),
    }
    for name, (src, af) in specs.items():
        if any((sfx_dir / f"{name}{ext}").is_file() and (sfx_dir / f"{name}{ext}").stat().st_size > 1024 for ext in (".mp3", ".wav", ".ogg", ".m4a")):
            continue
        dest = sfx_dir / f"{name}.wav"
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", src,
                "-af", f"{af},aresample=48000,aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo",
                str(dest),
            ],
            f"synthesize_sfx_{name}",
        )
    synthesize_director_sfx_pack(sfx_dir)


def synthesize_ambient_music(music_mp3: Path, duration_sec: float = 64.0, topic: str = "") -> dict[str, Any] | None:
    """Build a topic-matched music bed randomly selecting or combining the 5 user tracks in assets/music/."""
    music_mp3.parent.mkdir(parents=True, exist_ok=True)
    local_dir = ROOT_DIR / "assets" / "music"
    mix = build_short_music_bed(
        topic=topic or "curiosity science nature",
        out_mp3=music_mp3,
        duration_sec=duration_sec,
        music_dir=local_dir,
    )
    if mix is not None:
        mode = "crossfaded pair" if mix.get("combined") else "single track"
        log(f"Selected Short music ({mode}, moods={','.join(mix['moods'])}): {' + '.join(mix['tracks'])}")
        return mix

    d = max(32.0, duration_sec)
    expr = (
        "0.26*sin(2*PI*73.42*t)+0.20*sin(2*PI*110.00*t)+0.15*sin(2*PI*174.61*t)"
        "+0.08*sin(2*PI*220.00*t)*(0.5+0.5*sin(2*PI*0.09*t))"
    )
    run_cmd(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"aevalsrc={expr}:s=48000:d={d:.1f}",
            "-af", f"lowpass=f=520,volume=0.55,afade=t=in:st=0:d=2.0,afade=t=out:st={d-2.5:.1f}:d=2.5,loudnorm=I=-16:TP=-2.0:LRA=9,aresample=48000",
            "-c:a", "libmp3lame", "-b:a", "128k", "-ac", "2", "-ar", "48000",
            str(music_mp3),
        ],
        "synthesize_ambient_music",
    )
    return None


async def _tts_edge(
    text: str,
    out_mp3: Path,
    voice: str,
    rate: str = DEFAULT_TTS_RATE,
    pitch: str = DEFAULT_TTS_PITCH,
) -> list[dict[str, Any]]:
    import inspect
    import edge_tts

    kwargs: dict[str, Any] = {"text": text, "voice": voice, "rate": rate, "pitch": pitch}
    try:
        if "boundary" in inspect.signature(edge_tts.Communicate.__init__).parameters:
            kwargs["boundary"] = "WordBoundary"
    except Exception:
        pass

    comm = edge_tts.Communicate(**kwargs)
    tmp = out_mp3.with_suffix(".part.mp3")
    words: list[dict[str, Any]] = []
    try:
        with tmp.open("wb") as fh:
            async for chunk in comm.stream():
                ctype = chunk.get("type")
                if ctype == "audio":
                    fh.write(chunk["data"])
                elif ctype == "WordBoundary":
                    w_text = str(chunk.get("text") or "").strip()
                    if not w_text:
                        continue
                    # edge-tts offsets/durations are in 100-nanosecond ticks (1e7 per second)
                    start_sec = float(chunk.get("offset") or 0) / 10_000_000.0
                    dur_sec = float(chunk.get("duration") or 0) / 10_000_000.0
                    words.append({
                        "text": w_text,
                        "startSec": round(max(0.0, start_sec), 3),
                        "endSec": round(max(start_sec + 0.05, start_sec + dur_sec), 3),
                    })
        if not tmp.is_file() or tmp.stat().st_size < 1024:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Edge-TTS produced empty audio for voice '{voice}'.")
        tmp.replace(out_mp3)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return words


def _tts_gtts(text: str, out_mp3: Path) -> bool:
    try:
        from gtts import gTTS
        raw_mp3 = out_mp3.with_suffix(".gtts_raw.mp3")
        tts = gTTS(text=text, lang="en", slow=False)
        tts.save(str(raw_mp3))
        if not raw_mp3.is_file() or raw_mp3.stat().st_size < 1024:
            raw_mp3.unlink(missing_ok=True)
            return False
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(raw_mp3),
                "-af", "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
                "-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2", "-ar", "48000",
                str(out_mp3),
            ],
            "gtts_48k_stereo",
        )
        raw_mp3.unlink(missing_ok=True)
        ok, _ = check_audio_health_gate(out_mp3, text)
        if not ok:
            out_mp3.unlink(missing_ok=True)
            return False
        return True
    except Exception:
        return False


def _synthesize_beat_edge_with_guard(
    narration: str,
    out_mp3: Path,
    voice: str,
    rate: str = DEFAULT_TTS_RATE,
    pitch: str = DEFAULT_TTS_PITCH,
    use_sentence_guard: bool = False,
) -> list[dict[str, Any]]:
    """Synthesize a beat with optional max-22-word Short Sentence Guard stitched at 48 kHz stereo."""
    if not use_sentence_guard:
        words = asyncio.run(
            asyncio.wait_for(_tts_edge(narration, out_mp3, voice, rate=rate, pitch=pitch), timeout=20)
        )
        ok, reason = check_audio_health_gate(out_mp3, narration)
        if not ok:
            out_mp3.unlink(missing_ok=True)
            raise RuntimeError(f"Audio gate rejected '{voice}': {reason}")
        verified_dur = probe_duration(out_mp3)
        return clamp_word_timings(words, verified_dur)

    chunks = split_short_sentences_guard(narration, max_words=MAX_SENTENCE_GUARD_WORDS)
    if len(chunks) <= 1:
        words = asyncio.run(
            asyncio.wait_for(_tts_edge(narration, out_mp3, voice, rate=rate, pitch=pitch), timeout=20)
        )
        ok, reason = check_audio_health_gate(out_mp3, narration)
        if not ok:
            out_mp3.unlink(missing_ok=True)
            raise RuntimeError(f"Audio gate rejected '{voice}': {reason}")
        verified_dur = probe_duration(out_mp3)
        return clamp_word_timings(words, verified_dur)

    with tempfile.TemporaryDirectory() as td:
        part_dir = Path(td)
        part_paths: list[Path] = []
        part_words: list[list[dict[str, Any]]] = []
        for idx, chunk_text in enumerate(chunks):
            p_mp3 = part_dir / f"c_{idx:02d}.mp3"
            cw = asyncio.run(
                asyncio.wait_for(_tts_edge(chunk_text, p_mp3, voice, rate=rate, pitch=pitch), timeout=18)
            )
            ok_c, reason_c = check_audio_health_gate(p_mp3, chunk_text)
            if not ok_c:
                p_mp3.unlink(missing_ok=True)
                raise RuntimeError(f"Chunk {idx + 1}/{len(chunks)} rejected for '{voice}': {reason_c}")
            part_paths.append(p_mp3)
            part_words.append(cw)

        offsets = stitch_audio_48k_stereo(part_paths, out_mp3, gap_sec=0.06, leading_silence_sec=0.0)
        ok_all, reason_all = check_audio_health_gate(out_mp3, narration)
        if not ok_all:
            out_mp3.unlink(missing_ok=True)
            raise RuntimeError(f"Stitched beat rejected for '{voice}': {reason_all}")
        merged: list[dict[str, Any]] = []
        for off, cw in zip(offsets, part_words):
            for w in cw:
                merged.append({
                    "text": w["text"],
                    "startSec": round(off + float(w["startSec"]), 3),
                    "endSec": round(off + float(w["endSec"]), 3),
                })
        verified_dur = probe_duration(out_mp3)
        return clamp_word_timings(merged, verified_dur)


def synthesize_beats_voiceover(
    beats: list[dict[str, Any]],
    voice_out: Path,
    voice: str = SHORT_VOICE,
    skip_tts: bool = False,
    rate: str = DEFAULT_TTS_RATE,
    pitch: str = DEFAULT_TTS_PITCH,
) -> list[dict[str, Any]]:
    """Synthesize per-beat narration at +0%/+0Hz with 3 retries/voice, max-22-word guard, -48 dB gate, and clamped captions."""
    voice_out.parent.mkdir(parents=True, exist_ok=True)
    if skip_tts:
        total = sum(float(b["durationSec"]) for b in beats)
        if total > MAX_TOTAL_SEC:
            scale = MAX_TOTAL_SEC / total
            for b in beats:
                b["durationSec"] = round(max(2.5, float(b["durationSec"]) * scale), 2)
        elif total < MIN_TOTAL_SEC:
            extra = (MIN_TOTAL_SEC + 0.6 - total) / max(1, len(beats))
            for b in beats:
                b["durationSec"] = round(float(b["durationSec"]) + extra, 2)
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={sum(b['durationSec'] for b in beats):.2f}",
                "-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2", "-ar", "48000", str(voice_out),
            ],
            "silent_voice_stub",
        )
        return beats

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        part_files: list[Path] = []
        raw_spoken_durs: list[float] = []
        raw_durs: list[float] = []
        beat_words: list[list[dict[str, Any]]] = []
        voice_chain = build_voice_candidate_chain(voice or SHORT_VOICE)
        active_voice = voice_chain[0]
        bad_voices: set[str] = set()
        inter_beat_pad = 0.08

        for b in beats:
            part_mp3 = tmp_dir / f"beat_{int(b['id']):02d}.mp3"
            synthesized = False
            words_for_beat: list[dict[str, Any]] = []
            cand_order = [active_voice, *[v for v in voice_chain if v != active_voice]]
            narr_words_count = len(re.findall(r"[A-Za-z0-9']+", str(b.get("narration") or "")))
            for cand_v in cand_order:
                if cand_v in bad_voices:
                    continue
                for attempt in range(1, 4):
                    use_guard = attempt >= 2 and narr_words_count > MAX_SENTENCE_GUARD_WORDS
                    try:
                        words_for_beat = _synthesize_beat_edge_with_guard(
                            b["narration"],
                            part_mp3,
                            cand_v,
                            rate=rate,
                            pitch=pitch,
                            use_sentence_guard=use_guard,
                        )
                        active_voice = cand_v
                        synthesized = True
                        break
                    except Exception as exc:
                        err_msg = str(exc)[:140]
                        log(f"  [TTS] '{cand_v}' attempt {attempt}/3{' (22w-guard)' if use_guard else ''} failed on beat {b['id']}: {err_msg}")
                        if "1006" in err_msg and attempt == 3:
                            bad_voices.add(cand_v)
                if synthesized:
                    break
            if not synthesized:
                log(f"  [TTS] Every Edge-TTS voice failed on beat {b['id']}; using last-resort gTTS fallback.")
                if _tts_gtts(b["narration"], part_mp3):
                    synthesized = True
            if not synthesized:
                raise RuntimeError(f"All TTS engines (5 Edge-TTS voices + gTTS) failed on beat {b['id']}.")

            spoken_dur = probe_duration(part_mp3)
            dur = max(1.8, spoken_dur + inter_beat_pad)
            part_files.append(part_mp3)
            raw_spoken_durs.append(spoken_dur)
            raw_durs.append(dur)
            beat_words.append(clamp_word_timings(words_for_beat, spoken_dur))

        concat_inputs: list[str] = []
        filter_parts: list[str] = []
        labels: list[str] = []
        for idx, (pf, d) in enumerate(zip(part_files, raw_durs)):
            concat_inputs.extend(["-i", str(pf)])
            filter_parts.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad=pad_dur={inter_beat_pad:.2f},atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a{idx}]"
            )
            labels.append(f"[a{idx}]")

        total_dur = sum(raw_durs)
        tempo_ratio = 1.0
        tempo_filter = ""
        if total_dur > MAX_TOTAL_SEC:
            tempo_ratio = min(1.38, total_dur / (MAX_TOTAL_SEC - 0.4))
            tempo_filter = f",atempo={tempo_ratio:.3f}"
            raw_durs = [round(d / tempo_ratio, 3) for d in raw_durs]
            raw_spoken_durs = [round(d / tempo_ratio, 3) for d in raw_spoken_durs]
            log(f"Total narration {total_dur:.1f}s exceeded {MAX_TOTAL_SEC:.0f}s; gently speeding up by {tempo_ratio:.2f}x.")
        elif total_dur < MIN_TOTAL_SEC:
            pad_extra = (MIN_TOTAL_SEC + 0.4 - total_dur) / max(1, len(raw_durs))
            raw_durs = [round(d + pad_extra, 3) for d in raw_durs]
            tempo_filter = f",apad=whole_dur={MIN_TOTAL_SEC + 0.4:.2f}"
            log(f"Total narration {total_dur:.1f}s was under {MIN_TOTAL_SEC:.0f}s; padding gently to {MIN_TOTAL_SEC + 0.4:.1f}s.")

        fc = (
            ";".join(filter_parts)
            + f";{''.join(labels)}concat=n={len(labels)}:v=0:a=1{tempo_filter},{TARGET_LOUDNORM_FILTER},"
            + "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[aout]"
        )
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                *concat_inputs,
                "-filter_complex", fc,
                "-map", "[aout]",
                "-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2", "-ar", "48000",
                str(voice_out),
            ],
            "concat_voiceover",
        )

        # Verify stitched master voiceover health and clamp every caption strictly to verified spoken length
        full_text = " ".join(str(b.get("narration") or "") for b in beats)
        master_ok, master_reason = check_audio_health_gate(voice_out, full_text)
        if not master_ok:
            raise RuntimeError(f"Master Short voiceover failed quality gate: {master_reason}")
        verified_master_dur = probe_duration(voice_out)

        remaining_master = verified_master_dur
        for b, d, sp_d, wlist in zip(beats, raw_durs, raw_spoken_durs, beat_words):
            beat_dur = round(d, 2)
            b["durationSec"] = beat_dur
            spoken_cap = max(0.0, min(sp_d, beat_dur, remaining_master))
            if wlist:
                scaled = [
                    {
                        "text": w["text"],
                        "startSec": round(w["startSec"] / tempo_ratio, 3),
                        "endSec": round(w["endSec"] / tempo_ratio, 3),
                    }
                    for w in wlist
                ]
                b["words"] = clamp_word_timings(scaled, spoken_cap)
            remaining_master = max(0.0, remaining_master - beat_dur)

        final_sum = sum(b["durationSec"] for b in beats)
        if final_sum > MAX_TOTAL_SEC:
            overflow = final_sum - MAX_TOTAL_SEC
            beats[-1]["durationSec"] = round(max(1.5, beats[-1]["durationSec"] - overflow), 2)
            if beats[-1].get("words"):
                beats[-1]["words"] = clamp_word_timings(beats[-1]["words"], beats[-1]["durationSec"])
        log(f"Master voiceover written -> {voice_out} ({verified_master_dur:.2f}s verified, 48kHz stereo, voice={active_voice}).")
        return beats


def validate_and_repair_manifest(out_dir: Path) -> dict[str, Any]:
    """Verify every asset referenced in manifest.json exists in remotion/public/; fall back cleanly instead of crashing."""
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    beats = manifest.get("beats")
    if not isinstance(beats, list) or not beats:
        raise ValueError("manifest.json must contain a non-empty 'beats' array.")

    ensure_fallback_image(out_dir)
    synthesize_sfx_pack(out_dir / "public" / "sfx")

    music_rel = str(manifest.get("musicUrl") or "public/audio/music.mp3").lstrip("./")
    music_file = out_dir / music_rel
    if not music_file.is_file() or music_file.stat().st_size < 1024:
        log(f"[VALIDATE] Missing music asset '{music_rel}'; building topic-matched music bed.")
        synthesize_ambient_music(music_file, duration_sec=64.0, topic=str(manifest.get("title") or ""))
        manifest["musicUrl"] = music_rel

    voice_rel = str(manifest.get("voiceUrl") or "public/audio/voice.mp3").lstrip("./")
    voice_file = out_dir / voice_rel
    if not voice_file.is_file() or voice_file.stat().st_size < 512:
        raise FileNotFoundError(f"Required voiceover missing or empty: {voice_file}")

    main_subject = str(manifest.get("mainSubject") or infer_main_subject(str(manifest.get("chosenTopic") or manifest.get("title") or ""))).strip()
    if main_subject:
        manifest["mainSubject"] = main_subject

    repaired = 0
    for idx, b in enumerate(beats, start=1):
        # Guard against vague single-word queries inside manifest.json
        sq = str(b.get("searchQuery") or b.get("visualQuery") or "").strip()
        if not sq or is_vague_query(sq):
            fixed_sq = ensure_subject_locked_query(sq, main_subject, action_hint=str(b.get("stageTitle") or b.get("narration") or ""))
            b["searchQuery"] = fixed_sq
            b["visualQuery"] = fixed_sq
        fq = str(b.get("fallbackQuery") or "").strip()
        if not fq or is_vague_query(fq):
            b["fallbackQuery"] = ensure_subject_locked_query(fq or sq, main_subject, action_hint=str(b.get("stageTitle") or ""), fallback_mode=True)

        media_rel = str(b.get("mediaUrl") or "").replace("\\", "/").lstrip("./")
        media_file = out_dir / media_rel if media_rel else None
        if not media_file or not media_file.is_file() or media_file.stat().st_size < 512:
            card_dest = out_dir / "public" / "media" / f"auto_beat_{idx:02d}_card.jpg"
            made_card = False
            if main_subject:
                try:
                    from short_media_fetcher import render_subject_labeled_card

                    made_card = render_subject_labeled_card(
                        card_dest,
                        main_subject=main_subject,
                        stage_title=str(b.get("stageTitle") or f"STEP {idx}"),
                        fallback_visual=str(b.get("fallbackVisual") or b.get("onScreenVisual") or ""),
                        match_check=str(b.get("matchCheck") or ""),
                    )
                except Exception:
                    made_card = False
            if made_card:
                log(f"[VALIDATE] Beat {idx}: missing mediaUrl '{media_rel or '(empty)'}' -> rendered labeled subject card.")
                b["mediaUrl"] = f"public/media/{card_dest.name}"
                b["mediaType"] = "image"
                b["mediaSource"] = "labeled_card"
            else:
                log(f"[VALIDATE] Beat {idx}: missing mediaUrl '{media_rel or '(empty)'}' -> falling back to {FALLBACK_MEDIA_REL}.")
                b["mediaUrl"] = FALLBACK_MEDIA_REL
                b["mediaType"] = "image"
            repaired += 1
        else:
            ext = media_file.suffix.lower()
            b["mediaType"] = "video" if ext in VIDEO_EXTS else "image"

        raw_sfx = str(b.get("sfxUrl") or "").strip()
        if not raw_sfx:
            b["sfxUrl"] = ""
        else:
            sfx_rel = raw_sfx.replace("\\", "/").lstrip("./")
            if not (out_dir / sfx_rel).is_file():
                stem = Path(sfx_rel).stem
                matched_sfx = next(
                    (
                        f"public/sfx/{stem}{ext}"
                        for ext in (".mp3", ".wav", ".ogg", ".m4a")
                        if (out_dir / "public" / "sfx" / f"{stem}{ext}").is_file()
                    ),
                    "",
                )
                if not matched_sfx:
                    matched_sfx = next(
                        (
                            f"public/sfx/whoosh{ext}"
                            for ext in (".mp3", ".wav", ".ogg", ".m4a")
                            if (out_dir / "public" / "sfx" / f"whoosh{ext}").is_file()
                        ),
                        "",
                    )
                b["sfxUrl"] = matched_sfx

    # Enforce complete payoff ending (no repeated opening hook / no mid-sentence cutoff)
    if len(beats) >= 2:
        beats[-1]["narration"] = ensure_complete_payoff_ending(
            str(beats[-1].get("narration") or ""),
            hook_narration=str(beats[0].get("narration") or ""),
            takeaway=str(manifest.get("endingTakeaway") or ""),
        )
    manifest["loopBridge"] = ""

    # Clamp total duration strictly <= 59s
    total_sec = sum(max(1.0, float(b.get("durationSec") or 4.5)) for b in beats)
    if total_sec > 59.0:
        scale = 58.8 / total_sec
        for b in beats:
            b["durationSec"] = round(max(1.5, float(b.get("durationSec") or 4.5) * scale), 2)
        total_sec = sum(float(b["durationSec"]) for b in beats)

    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"[VALIDATE] OK: {len(beats)} beats, {total_sec:.2f}s total, {repaired} missing media fallback(s) applied.")
    return manifest


def upload_short_to_youtube(
    video_path: Path,
    title: str,
    privacy: str = "private",
    description: str = "",
    thumbnail_path: Path | None = None,
) -> dict[str, Any]:
    from youtube_uploader import upload_video_to_youtube

    final_desc = (description or "").strip() or build_engaging_short_description(title)
    return upload_video_to_youtube(
        video_path=video_path,
        title=title,
        description=final_desc,
        video_type="short",
        privacy_status=privacy,
        publish_hour=os.getenv("PUBLISH_HOUR", ""),
        thumbnail_path=thumbnail_path,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Single deterministic BlokwiseShort generator, validator, and uploader.")
    parser.add_argument("--topic", default="", help="Optional topic override.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Remotion project directory (default: remotion).")
    parser.add_argument("--voice", default=os.getenv("SHORT_VOICE") or os.getenv("EDGE_TTS_VOICE") or SHORT_VOICE)
    parser.add_argument("--sample", action="store_true", help="Use deterministic sample plan instead of Gemini API.")
    parser.add_argument("--skip-tts", action="store_true", help="Use silent voice.mp3 stub for offline checks.")
    parser.add_argument("--no-auto-media", action="store_true", help="Skip fetching videos/images/AI visuals automatically.")
    parser.add_argument("--validate-only", action="store_true", help="Validate and repair manifest.json media paths without regenerating.")
    parser.add_argument("--master-and-verify", action="store_true", help="Master final MP4 audio with loudnorm=I=-16:TP=-1.5:LRA=11 and verify <=0.5s sync.")
    parser.add_argument("--check-sync", action="store_true", help="Verify final MP4 audio spans video length (<=0.5s drift).")
    parser.add_argument("--upload", action="store_true", help="Upload rendered out/short.mp4 to YouTube.")
    parser.add_argument("--video-path", default="", help="Path to rendered MP4 when using --upload.")
    parser.add_argument("--privacy", default="unlisted", choices=("unlisted", "private", "public"))
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    manifest_path = out_dir / "manifest.json"

    if args.master_and_verify:
        mp4 = Path(args.video_path or (out_dir / "out" / "short.mp4")).resolve()
        if not mp4.is_file():
            raise FileNotFoundError(f"Rendered Short not found: {mp4}")
        tmp_master = mp4.with_name(f".{mp4.stem}.mastered.mp4")
        try:
            master_video_audio_loudnorm(mp4, tmp_master, loudnorm_filter=TARGET_LOUDNORM_FILTER)
            tmp_master.replace(mp4)
        finally:
            tmp_master.unlink(missing_ok=True)
        ok_sync, sync_report = verify_final_audio_sync(mp4, max_drift_sec=DEFAULT_MAX_AV_DRIFT_SEC)
        log(f"[AUDIO MASTER & SYNC] {json.dumps(sync_report)}")
        if not ok_sync:
            raise RuntimeError(f"Final Short audio sync check failed: {sync_report['reason']}")
        return 0

    if args.check_sync:
        mp4 = Path(args.video_path or (out_dir / "out" / "short.mp4")).resolve()
        ok_sync, sync_report = verify_final_audio_sync(mp4, max_drift_sec=DEFAULT_MAX_AV_DRIFT_SEC)
        log(f"[AUDIO SYNC CHECK] {json.dumps(sync_report)}")
        return 0 if ok_sync else 1

    if args.upload:
        mp4 = Path(args.video_path or (out_dir / "out" / "short.mp4")).resolve()
        if not mp4.is_file():
            raise FileNotFoundError(f"Rendered Short not found: {mp4}")
        ok_sync, sync_report = verify_final_audio_sync(mp4, max_drift_sec=DEFAULT_MAX_AV_DRIFT_SEC)
        log(f"[PRE-UPLOAD SYNC CHECK] {json.dumps(sync_report)}")
        if not ok_sync:
            raise RuntimeError(f"Blocking Short upload — audio sync check failed: {sync_report['reason']}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        title = str(manifest.get("title") or "Short #shorts")
        thumb_path = out_dir / "out" / "thumbnail.jpg"
        if not thumb_path.is_file():
            try:
                fb_style = pick_short_style(title, persist=False)
                generate_cosmic_thumbnail(
                    title=title,
                    out_path=thumb_path,
                    width=1080,
                    height=1920,
                    kicker=fb_style["thumbnail"]["kicker"],
                    allow_network=True,
                    style_variant=fb_style["thumbnail"],
                )
            except Exception as exc:
                log(f"Warning: Short thumbnail generation skipped ({exc}).")
                thumb_path = None
        desc_path = out_dir / "description.txt"
        desc = (
            desc_path.read_text(encoding="utf-8")
            if desc_path.is_file()
            else build_engaging_short_description(
                title,
                manifest.get("beats"),
                comment_prompt=str(manifest.get("commentPrompt") or ""),
                hashtags=manifest.get("hashtags"),
                ending_takeaway=str(manifest.get("endingTakeaway") or ""),
            )
        )
        res = upload_short_to_youtube(mp4, title=title, privacy=args.privacy, description=desc, thumbnail_path=thumb_path)
        log(f"Uploaded Short -> {res}")
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write("## YouTube Short Upload\n")
                fh.write(f"- **Title:** {title}\n")
                fh.write(f"- **URL:** {res.get('watchUrl') or 'N/A'}\n")
                fh.write(f"- **Privacy Status:** `{res.get('privacyStatus')}`\n")
                fh.write(f"- **Scheduled Publish (WAT):** `{res.get('publishAt') or 'manual'}`\n")
                fh.write(f"- **Custom Thumbnail:** {'Uploaded' if res.get('thumbnailUploaded') else 'Skipped/Restricted'}\n")
        return 0

    if args.validate_only:
        validate_and_repair_manifest(out_dir)
        return 0

    media_dir = out_dir / "public" / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    ensure_fallback_image(out_dir)

    if args.topic.strip():
        topic, topic_category = args.topic.strip(), "custom"
        if not args.sample:
            record_short_topic(topic, category=topic_category)
    else:
        topic, topic_category = _pick_default_topic(allow_ai=not args.sample, persist=not args.sample)
    log(f"Selected unique Short topic [{topic_category}]: '{topic}'")
    style_bundle = pick_short_style(topic, persist=not args.sample)
    chosen_voice = str(args.voice or SHORT_VOICE).strip()
    chosen_rate = os.getenv("EDGE_TTS_RATE", DEFAULT_TTS_RATE).strip() or DEFAULT_TTS_RATE
    chosen_pitch = os.getenv("EDGE_TTS_PITCH", DEFAULT_TTS_PITCH).strip() or DEFAULT_TTS_PITCH
    log(
        f"Style variant selected: theme={style_bundle['visual']['id']}, "
        f"thumb={style_bundle['thumbnail']['id']} ({style_bundle['thumbnail']['kicker']}), "
        f"angle={style_bundle['storyAngle']['id']}, voice={chosen_voice} ({chosen_rate}/{chosen_pitch})"
    )
    plan = (
        build_sample_plan(topic, media_dir)
        if args.sample
        else generate_script_with_gemini(topic, media_dir, story_angle=style_bundle["storyAngle"])
    )
    if not args.sample:
        record_short_topic(topic, category=topic_category, title=plan["title"])

    log("Synthesizing SFX pack & topic-matched music bed...")
    synthesize_sfx_pack(out_dir / "public" / "sfx")
    synthesize_ambient_music(out_dir / "public" / "audio" / "music.mp3", duration_sec=64.0, topic=plan["title"])

    log(f"Synthesizing voiceover ({len(plan['beats'])} beats, voice={chosen_voice}, rate={chosen_rate})...")
    beats = synthesize_beats_voiceover(
        plan["beats"],
        out_dir / "public" / "audio" / "voice.mp3",
        voice=chosen_voice,
        skip_tts=args.skip_tts,
        rate=chosen_rate,
        pitch=chosen_pitch,
    )

    if not args.sample and not args.no_auto_media:
        from short_media_fetcher import ShortMediaContext, render_subject_labeled_card, resolve_beat_media

        # Remove stale auto-fetched files from earlier runs so new topics never reuse old visuals
        for old in media_dir.glob("auto_beat_*"):
            old.unlink(missing_ok=True)
        main_subject = str(plan.get("mainSubject") or "").strip()
        log(f"Fetching subject-locked videos & images for '{main_subject}' (Coverr, Pexels, Pixabay, Wikimedia, NASA, Cloudflare AI)...")
        media_ctx = ShortMediaContext(
            media_dir=media_dir,
            cache_dir=out_dir / ".media_cache",
            log_fn=log,
        )
        alt_motions = ("zoom_in_slow", "pan_right", "zoom_out_slow", "pan_left")
        matched_count = 0
        for b in beats:
            if b.get("mediaSource") == "manual":
                log(f"  [Beat {b['id']}] Using manual clip -> {b['mediaUrl']}")
                media_ctx.verified_subject_assets.append((b["mediaType"], b["mediaUrl"], "manual"))
                matched_count += 1
                continue
            hit = resolve_beat_media(
                media_ctx, b, int(b["id"]),
                topic=plan["title"],
                main_subject=main_subject,
            )
            if hit is not None:
                m_type, m_url, m_prov = hit
                b["mediaType"] = m_type
                b["mediaUrl"] = m_url
                b["mediaSource"] = m_prov
                if m_prov.startswith("reused_"):
                    # Apply a distinct subtle zoom/pan when reusing a clean verified subject shot
                    cur_m = str(b.get("cameraMotion") or "")
                    alt_m = alt_motions[(int(b["id"]) + 1) % len(alt_motions)]
                    if alt_m == cur_m:
                        alt_m = alt_motions[(int(b["id"]) + 2) % len(alt_motions)]
                    b["cameraMotion"] = alt_m
                matched_count += 1
            else:
                card_path = media_dir / f"auto_beat_{int(b['id']):02d}_card.jpg"
                accent = str((style_bundle.get("visual") or {}).get("accentColor") or "#facc15")
                if render_subject_labeled_card(
                    card_path,
                    main_subject=main_subject or plan["title"],
                    stage_title=str(b.get("stageTitle") or f"STEP {b['id']}"),
                    fallback_visual=str(b.get("fallbackVisual") or b.get("onScreenVisual") or ""),
                    match_check=str(b.get("matchCheck") or ""),
                    accent_hex=accent,
                ):
                    b["mediaType"] = "image"
                    b["mediaUrl"] = f"public/media/{card_path.name}"
                    b["mediaSource"] = "labeled_card"
                    matched_count += 1
                    log(f"  [Beat {b['id']}] No accurate clip found -> generated labeled subject diagram card -> {b['mediaUrl']}")
                else:
                    log(f"  [Beat {b['id']}] No accurate online asset found; keeping fallback image.")
        log(f"Auto-media complete: {matched_count}/{len(beats)} beats matched with verified visuals, subject reuse, or labeled cards.")

    manifest = {
        "primaryNiche": plan.get("primaryNiche", ""),
        "mainSubject": plan.get("mainSubject", ""),
        "title": plan["title"],
        "chosenTopic": plan.get("chosenTopic", ""),
        "thumbnailIdea": plan.get("thumbnailIdea", ""),
        "hookLine": plan.get("hookLine", ""),
        "endingTakeaway": plan.get("endingTakeaway", ""),
        "commentPrompt": plan.get("commentPrompt", ""),
        "loopBridge": "",
        "hashtags": plan.get("hashtags", []),
        "voiceUrl": "public/audio/voice.mp3",
        "musicUrl": "public/audio/music.mp3",
        "visualStyle": style_bundle["visual"],
        "styleId": style_bundle["id"],
        "beats": beats,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    short_script_path = out_dir / "short_script.txt"
    short_script_text = format_structured_short_script(manifest)
    short_script_path.write_text(short_script_text, encoding="utf-8")

    flow_prompts_path = out_dir / "flow_prompts.txt"
    write_flow_prompts(flow_prompts_path, manifest["title"], beats)

    desc_path = out_dir / "description.txt"
    desc_path.write_text(
        build_engaging_short_description(
            manifest["title"],
            beats,
            desc_seed=style_bundle["descVariantIndex"],
            comment_prompt=manifest.get("commentPrompt", ""),
            hashtags=manifest.get("hashtags", []),
            ending_takeaway=manifest.get("endingTakeaway", ""),
        )
        + "\n",
        encoding="utf-8",
    )

    thumb_path = out_dir / "out" / "thumbnail.jpg"
    try:
        generate_cosmic_thumbnail(
            title=manifest["title"],
            out_path=thumb_path,
            width=1080,
            height=1920,
            kicker=style_bundle["thumbnail"]["kicker"],
            allow_network=not args.sample,
            style_variant=style_bundle["thumbnail"],
        )
        log(f"Generated Short thumbnail ({style_bundle['thumbnail']['id']}) -> {thumb_path} ({thumb_path.stat().st_size} bytes)")
    except Exception as exc:
        log(f"Warning: Short thumbnail generation skipped ({exc}).")

    validate_and_repair_manifest(out_dir)
    log(f"Wrote {manifest_path}, {short_script_path}, {flow_prompts_path}, and {desc_path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
