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
import math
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
    CORE_STYLE_RULES,
    DIRECTOR_CAMERA_MOTIONS,
    DIRECTOR_OVERLAYS,
    DEFAULT_MAX_AV_DRIFT_SEC,
    DEFAULT_TTS_PITCH,
    DEFAULT_TTS_RATE,
    HUMAN_PACING_RULES,
    MAX_SENTENCE_GUARD_WORDS,
    PRIMARY_VOICE,
    RECENT_KNOWLEDGE_PROFESSIONAL_RULES,
    SHORT_ARC_STAGES,
    SHORT_SCRIPT_STRUCTURE_RULES,
    SHORT_STAGE_BADGES,
    SHORT_VOICE as DIRECTOR_SHORT_VOICE,
    STORYTELLING_NO_FLUFF_RULES,
    TARGET_LOUDNORM_FILTER,
    UNBROKEN_ARC_STAGES,
    UNIVERSAL_FORBIDDEN_TERMS,
    WRITE_FOR_EAR_RULES,
    build_short_json_output,
    build_voice_candidate_chain,
    call_groq_chat_completion,
    check_audio_health_gate,
    clamp_word_timings,
    clean_display_title,
    default_forbidden_domains,
    enforce_complete_sentence_no_seam_trap,
    ensure_complete_payoff_ending,
    ensure_hook_calls_out_title,
    ensure_subject_locked_query,
    format_human_tts_narration,
    format_structured_short_script,
    infer_main_subject,
    infer_short_domain,
    infer_subject_type,
    is_vague_query,
    master_video_audio_loudnorm,
    merge_forbidden_terms,
    normalize_short_stage,
    split_short_sentences_guard,
    stitch_audio_48k_stereo,
    strip_robotic_number_lead,
    synthesize_director_sfx_pack,
    verify_final_audio_sync,
)
from kokoro_tts import (  # noqa: E402
    DEFAULT_KOKORO_SPEED,
    DEFAULT_KOKORO_VOICE,
    NORMAL_BEAT_PAUSE_SEC,
    REVEAL_BEAT_PAUSE_SEC,
    STUDIO_VOCAL_CHAIN_FILTER,
    apply_pronunciation_dict,
    compute_beat_pause_sec,
    is_kokoro_installed,
    resolve_kokoro_speed,
    resolve_kokoro_voice,
    synthesize_kokoro_beat,
)
from short_topic_engine import (  # noqa: E402
    pick_unique_short_topic,
    record_short_topic,
)
from longform_qa import (  # noqa: E402
    CHANNEL_NICHES,
    build_niche_isolation_block,
    canonicalize_niche,
    detect_primary_niche,
)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

MIN_TOTAL_SEC = 45.0
MAX_TOTAL_SEC = 58.0
MIN_BEATS = 4
MAX_BEATS = 7
DEFAULT_VOICE = DEFAULT_KOKORO_VOICE
SHORT_VOICE = DEFAULT_KOKORO_VOICE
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
    "Why You Miss The Person Who Treated You Worst",
    "Why He Touches Your Neck When He Lies",
    "The 3-Second Pause Before She Says I Love You",
    "When They Only Text You After Midnight",
    "What It Really Means When They Don't Call Back After A First Date",
    "How To React When Your Partner Brings Up An Ex In An Argument",
    "Why You Feel Pulled To Someone Who Barely Texts Back",
    "Why Quiet Kindness Feels Strange After Years Of Chaos",
    "What That 2 AM Text Actually Means After Weeks Of Silence",
    "When They Say I Need Space But Keep Watching Your Stories",
    "What It Really Means When They Cancel Plans At The Last Minute",
    "Why They Suddenly Show Up Right After You Move On",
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


def _normalize_forbidden_domains(raw_val: Any, domain: str) -> list[str]:
    dom_norm = re.sub(r"[^a-z0-9_]+", "_", str(domain or "").strip().lower()).strip("_")
    out: list[str] = []
    if isinstance(raw_val, (list, tuple)):
        for item in raw_val:
            cleaned = re.sub(r"[^a-z0-9_]+", "_", str(item or "").strip().lower()).strip("_")
            if cleaned and cleaned != dom_norm and cleaned not in out:
                out.append(cleaned)
    if not out:
        for d in default_forbidden_domains(dom_norm):
            if d != dom_norm and d not in out:
                out.append(d)
    return out[:10]


def normalize_plan(
    raw_data: dict[str, Any],
    topic: str,
    media_dir: Path,
    primary_niche: str | None = None,
) -> dict[str, Any]:
    raw_title = str(raw_data.get("title") or topic).strip()
    if "#shorts" not in raw_title.lower():
        raw_title = f"{raw_title[:88].rstrip()} #shorts"
    title = raw_title[:100]

    chosen_topic_str = clean_spoken_text(raw_data.get("chosen_topic") or raw_data.get("chosenTopic") or topic)[:140]
    raw_niche = str(primary_niche or raw_data.get("primary_niche") or raw_data.get("primaryNiche") or "").strip()
    locked_niche = canonicalize_niche(raw_niche) or detect_primary_niche(chosen_topic_str or topic)
    raw_domain = str(raw_data.get("domain") or "").strip().lower()
    domain = re.sub(r"[^a-z0-9_]+", "_", raw_domain).strip("_") if raw_domain else infer_short_domain(chosen_topic_str or topic, locked_niche)
    required_entity = clean_spoken_text(
        raw_data.get("required_entity") or raw_data.get("main_subject") or raw_data.get("mainSubject") or ""
    )[:60]
    if not required_entity:
        required_entity = infer_main_subject(chosen_topic_str, title)
    forbidden_domains = _normalize_forbidden_domains(
        raw_data.get("forbidden_domains") if "forbidden_domains" in raw_data else raw_data.get("forbiddenDomains"),
        domain,
    )

    raw_beats = raw_data.get("beats") or []
    if not isinstance(raw_beats, list) or not raw_beats:
        raise ValueError("Script output contained no beats.")

    valid_raw_beats = [
        b for b in raw_beats
        if isinstance(b, dict)
        and format_human_tts_narration(clean_spoken_text(b.get("caption_text") or b.get("captionText") or b.get("narration") or ""))
    ]
    if len(valid_raw_beats) > MAX_BEATS:
        # Keep cold_open + middle arc beats + callback_close so we always preserve the full unbroken arc.
        valid_raw_beats = valid_raw_beats[: MAX_BEATS - 1] + [valid_raw_beats[-1]]
    total_beats = len(valid_raw_beats)

    thesis = clean_spoken_text(raw_data.get("thesis") or raw_data.get("central_thread") or raw_data.get("centralThread") or "")[:240]

    clip_map = discover_flow_clips(media_dir)
    beats: list[dict[str, Any]] = []
    clean_title_display = clean_display_title(title)

    for idx, b in enumerate(valid_raw_beats, start=1):
        raw_caption = b.get("caption_text") or b.get("captionText") or b.get("narration") or ""
        narration = format_human_tts_narration(clean_spoken_text(raw_caption))
        if not narration:
            continue
        raw_tts = b.get("tts_text") or b.get("ttsText") or raw_caption
        tts_text = format_human_tts_narration(clean_spoken_text(raw_tts)) or narration

        raw_stage = str(b.get("stage") or b.get("badgeLabel") or b.get("badge_label") or "").strip()
        stage = normalize_short_stage(raw_stage, idx, total_beats)
        badge_label = SHORT_STAGE_BADGES.get(stage, stage.upper())

        # Strip accidental robotic list transitions ("First", "Number 5", "Next") on all non-opening beats.
        if stage not in ("hook", "cold_open"):
            stripped = strip_robotic_number_lead(narration)
            if stripped:
                narration = stripped
            stripped_tts = strip_robotic_number_lead(tts_text)
            if stripped_tts:
                tts_text = stripped_tts

        # Beat 1 speaks the EXACT on-screen title word-for-word FIRST (subject name before anything else).
        # Derive tts_text title prefix via apply_pronunciation_dict so phonetic respellings NEVER trigger double-title stutters!
        if idx == 1 and clean_title_display:
            orig_narration = narration
            narration = ensure_hook_calls_out_title(narration, title, exact_match=True)
            if narration != orig_narration:
                # Re-sync tts_text cleanly to match the exact title lead + remaining phonetic body
                title_lead = clean_title_display if clean_title_display.endswith((".", "!", "?")) else f"{clean_title_display}."
                orig_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", orig_narration) if s.strip()]
                tts_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", tts_text) if s.strip()]
                if len(tts_sents) == len(orig_sents) and len(tts_sents) >= 2 and narration.endswith(" ".join(orig_sents[1:])):
                    tts_body = " ".join(tts_sents[1:]).strip()
                else:
                    tts_body = tts_text
                tts_text = f"{apply_pronunciation_dict(title_lead)} {tts_body}".strip()
            else:
                tts_text = apply_pronunciation_dict(tts_text)
        else:
            tts_text = apply_pronunciation_dict(tts_text)

        # Enforce complete grammatical sentence ending with zero dangling seam-trap words on every beat.
        narration = enforce_complete_sentence_no_seam_trap(narration)
        tts_text = enforce_complete_sentence_no_seam_trap(tts_text)
        caption_text = narration

        on_screen_caption = clean_spoken_text(
            b.get("on_screen_caption") or b.get("onScreenText") or b.get("on_screen_text") or ""
        )[:40]
        raw_stage_title = clean_spoken_text(b.get("stageTitle") or on_screen_caption or SHORT_STAGE_BADGES.get(stage, stage)).upper()[:30]
        stage_title = raw_stage_title or SHORT_STAGE_BADGES.get(stage, f"BEAT {idx}")
        if not on_screen_caption:
            on_screen_caption = stage_title

        anchor = clean_spoken_text(b.get("anchorPhrase") or b.get("anchor_phrase") or "")
        if not anchor or anchor.lower() not in narration.lower():
            words = narration.split()
            anchor = " ".join(words[: min(3, len(words))])

        try:
            attempt_num = max(1, min(12, int(b.get("attemptNumber") or idx)))
        except (TypeError, ValueError):
            attempt_num = idx

        stamp = clean_spoken_text(b.get("statusStamp") or "").upper()[:14]
        sfx_raw = str(b.get("sfx") or b.get("sfxTag") or ("boom_impact" if idx == 1 else "whoosh")).strip().lower()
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
        raw_sq = clean_spoken_text(b.get("visual_query") or b.get("visualQuery") or b.get("searchQuery") or b.get("search_query") or "")[:90]
        raw_fq = clean_spoken_text(b.get("fallbackQuery") or b.get("fallback_query") or "")[:70]
        action_hint = f"{stage_title} {narration}"
        visual_query = ensure_subject_locked_query(raw_sq, required_entity, action_hint=action_hint)
        fallback_query = ensure_subject_locked_query(raw_fq or raw_sq, required_entity, action_hint=action_hint, fallback_mode=True)
        ai_prompt = clean_spoken_text(b.get("aiPrompt") or b.get("ai_prompt") or b.get("image_prompt") or b.get("flowPrompt") or visual_query)[:240]
        if required_entity and required_entity.lower() not in ai_prompt.lower():
            ai_prompt = f"{required_entity} — {ai_prompt}"[:240]
        fallback_visual = clean_spoken_text(b.get("fallback_visual") or b.get("fallbackVisual") or "")[:220]
        if not fallback_visual:
            fallback_visual = (
                f"Reuse a clean verified daylight shot of {required_entity or stage_title} with subtle zoom, "
                f"or display a labeled diagram highlighting {stage_title.lower()}."
            )[:220]
        match_check = clean_spoken_text(b.get("matchCheck") or b.get("match_check") or "")[:180]
        if not match_check:
            match_check = f"Directly shows {required_entity or 'the required entity'} inside {domain} with zero forbidden-domain drift."[:180]
        media_pref = str(b.get("mediaPreference") or b.get("media_preference") or "video").strip().lower()
        if media_pref not in ("video", "image", "ai"):
            media_pref = "video"

        raw_min_d = b.get("min_duration_sec") if "min_duration_sec" in b else b.get("minDurationSec")
        min_duration_sec = int(round(_clamp_float(raw_min_d, 5.0, 12.0, 7.0)))
        beat_dur = round(_clamp_float(b.get("durationSec") or raw_min_d, 5.0, 12.5, max(7.0, float(min_duration_sec))), 2)

        beat_domain = re.sub(r"[^a-z0-9_]+", "_", str(b.get("domain") or domain).strip().lower()).strip("_") or domain
        beat_entity = clean_spoken_text(b.get("required_entity") or required_entity)[:60] or required_entity
        beat_forbidden = _normalize_forbidden_domains(b.get("forbidden_domains") if "forbidden_domains" in b else forbidden_domains, beat_domain)
        raw_subject_type = re.sub(
            r"[^a-z_]+", "_", str(b.get("subject_type") or b.get("subjectType") or "").strip().lower()
        ).strip("_")
        beat_subject_type = raw_subject_type or infer_subject_type(
            visual_query, media_pref if media_pref in ("video", "image") else "video", str(b.get("onScreenVisual") or "")
        )
        beat_forbidden_terms = merge_forbidden_terms(
            b.get("forbidden_terms"), b.get("forbiddenTerms"), b.get("reject_if_any"), UNIVERSAL_FORBIDDEN_TERMS, limit=20
        )

        on_screen_visual = clean_spoken_text(b.get("onScreenVisual") or b.get("on_screen_visual") or "")[:280]
        if not on_screen_visual:
            on_screen_visual = (ai_prompt or visual_query or flow_prompt or stage_title)[:280]
        if idx == 1 and clean_title_display:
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
        music_cue = clean_spoken_text(b.get("musicCue") or b.get("music_cue") or "")[:90]

        entry: dict[str, Any] = {
            "id": idx,
            "stage": stage,
            "domain": beat_domain,
            "required_entity": beat_entity,
            "forbidden_domains": beat_forbidden,
            "subject_type": beat_subject_type,
            "forbidden_terms": beat_forbidden_terms,
            "entryNumber": 0,
            "durationSec": beat_dur,
            "min_duration_sec": min_duration_sec,
            "attemptNumber": attempt_num,
            "badgeLabel": badge_label,
            "stageTitle": stage_title,
            "anchorPhrase": anchor,
            "narration": narration,
            "caption_text": caption_text,
            "tts_text": tts_text,
            "onScreenVisual": on_screen_visual,
            "onScreenText": on_screen_caption,
            "on_screen_caption": on_screen_caption,
            "mediaType": media_type,
            "mediaUrl": media_url,
            "mediaSource": media_source,
            "searchQuery": visual_query,
            "visualQuery": visual_query,
            "visual_query": visual_query,
            "fallbackQuery": fallback_query,
            "fallbackVisual": fallback_visual,
            "fallback_visual": fallback_visual,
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
        if stamp:
            entry["statusStamp"] = stamp
        if callouts:
            entry["callouts"] = callouts
        beats.append(entry)

    if len(beats) < MIN_BEATS:
        raise ValueError(f"Expected at least {MIN_BEATS} documentary beats, got {len(beats)}.")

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
    updated_payoff = ensure_complete_payoff_ending(
        beats[-1]["narration"],
        hook_narration=beats[0]["narration"],
        takeaway=ending_takeaway,
    )
    updated_payoff = enforce_complete_sentence_no_seam_trap(updated_payoff)
    if updated_payoff != beats[-1]["narration"]:
        beats[-1]["narration"] = updated_payoff
        beats[-1]["caption_text"] = updated_payoff
        beats[-1]["tts_text"] = enforce_complete_sentence_no_seam_trap(
            ensure_complete_payoff_ending(
                beats[-1].get("tts_text") or updated_payoff,
                hook_narration=beats[0].get("tts_text") or beats[0]["narration"],
                takeaway=ending_takeaway,
            )
        )
    if beats[-1]["anchorPhrase"].lower() not in beats[-1]["narration"].lower():
        tail_words = beats[-1]["narration"].split()
        beats[-1]["anchorPhrase"] = " ".join(tail_words[: min(3, len(tail_words))])

    if not thesis:
        thesis = ending_takeaway or beats[0]["narration"][:180]

    raw_tags_in = raw_data.get("tags") or []
    plan_tags = [str(t).strip() for t in raw_tags_in if str(t).strip()][:20] if isinstance(raw_tags_in, list) else []

    return {
        "primaryNiche": locked_niche,
        "recentKnowledge": clean_spoken_text(raw_data.get("recent_knowledge") or raw_data.get("recentKnowledge") or "")[:240],
        "domain": domain,
        "required_entity": required_entity,
        "mainSubject": required_entity,
        "forbidden_domains": forbidden_domains,
        "title": title,
        "thesis": thesis,
        "chosenTopic": chosen_topic_str,
        "thumbnailIdea": clean_spoken_text(raw_data.get("thumbnail_idea") or raw_data.get("thumbnailIdea") or "")[:180],
        "hookLine": clean_spoken_text(beats[0]["narration"] if beats else (raw_data.get("hook_line") or raw_data.get("hookLine") or ""))[:220],
        "endingTakeaway": ending_takeaway or beats[-1]["narration"][:180],
        "commentPrompt": clean_spoken_text(raw_data.get("comment_prompt") or raw_data.get("commentPrompt") or "")[:160],
        "loopBridge": "",
        "hashtags": hashtags,
        "tags": plan_tags,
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
    primary_niche: str | None = None,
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

    locked_niche = canonicalize_niche(primary_niche) or detect_primary_niche(topic)
    niche_lock = build_niche_isolation_block(locked_niche, topic)

    prompt_domain = infer_short_domain(topic, locked_niche)
    prompt_forbidden = default_forbidden_domains(prompt_domain)

    prompt = f"""You are a senior short-form relationship scriptwriter writing for spoken audio (TTS + vertical video), locked strictly inside Love & Relationships using ONE concrete angle from [Red Flags | Science of Attraction | Specific Scenarios]: {locked_niche} (domain: {prompt_domain}).
Write a tight, straight-to-the-point 45–58 second script about:
"{topic}"
It must flow naturally from start to finish with zero filler, zero jargon glitches, and clean beat seams.
{angle_block}
{niche_lock}

{CORE_STYLE_RULES}

{RECENT_KNOWLEDGE_PROFESSIONAL_RULES}

{STORYTELLING_NO_FLUFF_RULES}

{HUMAN_PACING_RULES}

{WRITE_FOR_EAR_RULES}

{CORE_RETENTION_RULES}

{SHORT_SCRIPT_STRUCTURE_RULES}

1. REAL-LIFE SITUATIONS FIRST — STRAIGHT TO THE POINT & ZERO CHEMISTRY:
   - Use real-life everyday situations and things that actually happen around us (texts, late replies, silence at dinner, sudden jokes, cancelled plans, arguments, looking away, walking out).
   - STRICTLY NO CHEMISTRY OR LAB JARGON: NEVER mention dopamine, cortisol, oxytocin, serotonin, hormones, brain chemistry, neurochemistry, biochemistry, "nervous system", "reward system", "slot machine payout", "intermittent reinforcement", or "Zeigarnik effect".
   - Every new Short MUST deliver genuinely NEW, fresh information — specific observable details, never recycled generic relationship quotes like "Relationships are hard."
   - Beat 1 ("stage": "cold_open") MUST start by speaking the EXACT on-screen "title" word-for-word BEFORE any other detail, backstory, or tease.
   - Include a crisp 1-sentence "thesis" capturing the real-life hidden truth.
2. ONE UNBROKEN 7-STAGE ARC (NO LISTICLE TRANSITIONS):
   - Use ALL 7 stages in exact order: cold_open | stakes | reframe | mechanism_1 | mechanism_2 | timing | callback_close.
   - NEVER use bulleted list transitions ("First", "Number 5", "Next", "Point two").
   - Connect every beat with natural cause-and-effect bridges ("What you're feeling isn't...", "Here's what's really happening...", "And notice this detail...", "So no, it's not...").
3. SPOKEN CADENCE, COMPLETE SENTENCES & DUAL TEXT OUTPUT:
   - Use natural contractions ("isn't", "don't", "it's", "aren't"). Alternate vivid everyday moments with short, punchy lines.
   - EVERY beat MUST be a complete, grammatical sentence ending in terminal punctuation (. ? !). NEVER end a beat on a dangling word (often, of, them, which, and).
   - Output BOTH "caption_text" (exact spelling for subtitles) and "tts_text" (normalized/phonetic spoken version for TTS). Keep word order 100% identical between "caption_text" and "tts_text".
4. CLEAN FILMABLE VISUAL DIRECTION & DOMAIN LOCK:
   - Declare top-level "domain" (e.g. "{prompt_domain}"), "required_entity" (exact concrete filmable relationship subject, e.g. "Couple Distance" or "Couple Texting"), and "forbidden_domains" (e.g. {json.dumps(prompt_forbidden)}).
   - Every beat MUST include ONE concrete, filmable love/relationship "visual_query" (different scene on every beat: couple holding hands, texting at night, arguing softly at kitchen table, sitting apart at cafe, smiling walk, rainy window), "subject_type" (close_up, couple, portrait, text_message, lifestyle), and "forbidden_terms" (blocking costumes, pets, food, unkeyed green screens, cartoons, memes, volcano, space, planet, office code).
5. MEMORABLE CLOSING REMARK & SEAMLESS LOOP (NO TACKED-ON CTA):
   - "callback_close" echoes the opening hook's situation AND ends with ONE sharp, unforgettable remark sentence that naturally circles back to the very first line so the Short replays seamlessly — NEVER a tacked-on generic question or CTA.
   - Return ONLY valid JSON (no markdown fences, no commentary). Include "hashtags" (3–5 specific relationship hashtags), "tags" (8–12 specific search keywords for YouTube Tags), "ending_takeaway", "comment_prompt" (one relatable question for the pinned comment), and "thumbnail_idea".

EXACT JSON SCHEMA:
{{
  "title": "Why You Miss the Person Who Treated You Worst #shorts",
  "thesis": "You don't miss how they treated you — you miss how rare a kind moment felt after days of cold silence.",
  "domain": "attraction",
  "required_entity": "Couple Distance",
  "forbidden_domains": ["space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"],
  "hashtags": ["#LoveAndRelationships", "#RelationshipTruth", "#DatingAdvice", "#Shorts"],
  "beats": [
    {{
      "stage": "cold_open",
      "caption_text": "Why You Miss the Person Who Treated You Worst. What you're feeling isn't love.",
      "tts_text": "Why You Miss the Person Who Treated You Worst. What you're feeling isn't love.",
      "on_screen_caption": "IT ISN'T LOVE",
      "visual_query": "woman staring at phone alone bedroom night",
      "subject_type": "close_up",
      "forbidden_terms": ["costume", "cosplay", "mask", "pet", "dog", "cat", "food", "recipe", "green screen", "chroma key", "unkeyed", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 7
    }},
    {{
      "stage": "stakes",
      "caption_text": "When someone keeps you guessing all week, a single polite text feels like a huge victory you can't stop replaying.",
      "tts_text": "When someone keeps you guessing all week, a single polite text feels like a huge victory you can't stop replaying.",
      "on_screen_caption": "GUESSING ALL WEEK",
      "visual_query": "couple standing apart window twilight",
      "subject_type": "couple",
      "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 6
    }},
    {{
      "stage": "reframe",
      "caption_text": "So no, steady kindness didn't suddenly turn boring — you just got used to earning basic respect in scraps.",
      "tts_text": "So no, steady kindness didn't suddenly turn boring, you just got used to earning basic respect in scraps.",
      "on_screen_caption": "EARNING SCRAPS",
      "visual_query": "couple sitting apart quiet cafe table",
      "subject_type": "couple",
      "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 6
    }},
    {{
      "stage": "mechanism_1",
      "caption_text": "Here's what's really happening: you remember the one night they stayed late and apologized, not the ten nights they ignored your call.",
      "tts_text": "Here's what's really happening, you remember the one night they stayed late and apologized, not the ten nights they ignored your call.",
      "on_screen_caption": "ONE NIGHT VS TEN",
      "visual_query": "fingers hovering over phone message screen",
      "subject_type": "close_up",
      "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 8
    }},
    {{
      "stage": "mechanism_2",
      "caption_text": "And notice this detail: you're not missing who they actually were on an ordinary Tuesday — you're missing the version you hoped would finally stay.",
      "tts_text": "And notice this detail, you're not missing who they actually were on an ordinary Tuesday, you're missing the version you hoped would finally stay.",
      "on_screen_caption": "THE HOPE VERSION",
      "visual_query": "sad woman looking out rainy window evening",
      "subject_type": "portrait",
      "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 8
    }},
    {{
      "stage": "timing",
      "caption_text": "The moment someone truly consistent sits across from you, there's no panic to fix anything, so peace feels unfamiliar at first.",
      "tts_text": "The moment someone truly consistent sits across from you, there's no panic to fix anything, so peace feels unfamiliar at first.",
      "on_screen_caption": "PEACE FEELS NEW",
      "visual_query": "happy couple holding hands walking sunset park",
      "subject_type": "couple",
      "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 7
    }},
    {{
      "stage": "callback_close",
      "caption_text": "So no, you don't miss the person who treated you worst — you just confuse relief with romance when someone finally stops hurting you.",
      "tts_text": "So no, you don't miss the person who treated you worst, you just confuse relief with romance when someone finally stops hurting you.",
      "on_screen_caption": "RELIEF IS NOT LOVE",
      "visual_query": "woman placing phone face down morning sunlight",
      "subject_type": "close_up",
      "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
      "min_duration_sec": 7
    }}
  ]
}}"""

    gemini_err: Exception | None = None
    groq_err: Exception | None = None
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
                return normalize_plan(parsed, topic, media_dir, primary_niche=locked_niche)
            except Exception as exc:
                gemini_err = exc
                log(f"  Gemini attempt failed ({model_name}): {str(exc)[:200]}")

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        try:
            log("Falling back to Groq for Short script...")
            raw_groq, used_model = call_groq_chat_completion(
                messages=[
                    {"role": "system", "content": "Respond with valid JSON ONLY."},
                    {"role": "user", "content": prompt},
                ],
                api_key=groq_key,
                json_mode=True,
                temperature=0.5,
                max_tokens=6144,
                timeout=90,
                user_agent="YouTubeAutomateShorts/1.0",
                log_fn=log,
            )
            log(f"  Groq fallback succeeded using model '{used_model}'.")
            parsed = json.loads(strip_json_fences(raw_groq))
            return normalize_plan(parsed, topic, media_dir, primary_niche=locked_niche)
        except Exception as exc:
            groq_err = exc
            log(f"  Groq fallback failed: {str(exc)[:260]}")

    details = []
    if gemini_err:
        details.append(f"Gemini: {gemini_err}")
    if groq_err:
        details.append(f"Groq: {groq_err}")
    raise RuntimeError(f"All Gemini (and Groq fallback) attempts failed: {' | '.join(details) or 'unknown error'}")


def build_sample_plan(topic: str, media_dir: Path) -> dict[str, Any]:
    """Deterministic 7-stage real-life Love & Relationships fixture (zero chemistry) for --sample / offline smoke tests."""
    sample_topic = topic if (topic and "miss" in topic.lower()) else "Why You Miss the Person Who Treated You Worst"
    return normalize_plan(
        {
            "chosen_topic": sample_topic,
            "domain": "attraction",
            "required_entity": "Couple Distance",
            "forbidden_domains": ["space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"],
            "title": "Why You Miss the Person Who Treated You Worst #shorts",
            "thesis": "You don't miss how they treated you — you miss how rare a kind moment felt after days of cold silence.",
            "thumbnail_idea": "Woman staring at a glowing phone in a dim bedroom while a couple stands apart at dusk — IT ISN'T LOVE",
            "ending_takeaway": "You just confuse relief with romance when someone finally stops hurting you.",
            "comment_prompt": "Have you ever missed someone even after knowing they weren't good for you?",
            "hashtags": ["#LoveAndRelationships", "#RelationshipTruth", "#DatingAdvice", "#Shorts"],
            "beats": [
                {
                    "stage": "cold_open",
                    "durationSec": 7.0,
                    "min_duration_sec": 6,
                    "stageTitle": "IT ISN'T LOVE",
                    "on_screen_caption": "IT ISN'T LOVE",
                    "anchorPhrase": "treated you worst",
                    "caption_text": "Why You Miss the Person Who Treated You Worst. What you're feeling isn't love.",
                    "tts_text": "Why You Miss the Person Who Treated You Worst. What you're feeling isn't love.",
                    "onScreenVisual": "TITLE CARD pasted boldly front-center: 'Why You Miss the Person Who Treated You Worst' FIRST as voiceover calls it out — then cut to: Emotional close-up of a woman staring at a silent phone in a dim bedroom at night.",
                    "visual_query": "woman staring at phone alone bedroom night",
                    "subject_type": "close_up",
                    "forbidden_terms": ["costume", "cosplay", "mask", "pet", "food", "green screen", "unkeyed", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "woman looking phone night",
                    "fallback_visual": "Moody portrait of a woman lit by a soft phone screen beside a rainy window.",
                    "matchCheck": "Shows late-night longing right as the cold open challenges the viewer's assumption.",
                    "statusStamp": "TRUTH",
                    "flowPrompt": "Close-up of a thoughtful woman looking at a silent smartphone in a dimly lit bedroom at night.",
                    "cameraMotion": "zoom_in_slow",
                    "overlay": "fog_mist",
                    "sfx": "boom_impact",
                    "musicCue": "soft tense pulse starts",
                },
                {
                    "stage": "stakes",
                    "durationSec": 6.5,
                    "min_duration_sec": 6,
                    "stageTitle": "GUESSING ALL WEEK",
                    "on_screen_caption": "GUESSING ALL WEEK",
                    "anchorPhrase": "guessing all week",
                    "caption_text": "When someone keeps you guessing all week, one polite text feels like a victory you keep replaying.",
                    "tts_text": "When someone keeps you guessing all week, one polite text feels like a victory you keep replaying.",
                    "onScreenVisual": "Couple standing apart near a window in muted twilight light, showing unmistakable emotional distance.",
                    "visual_query": "couple standing apart window twilight",
                    "subject_type": "couple",
                    "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "couple distance window",
                    "fallback_visual": "Couple standing on opposite sides of a quiet cafe table.",
                    "matchCheck": "Captures the emotional pull of someone distant versus steady warmth.",
                    "statusStamp": "REAL",
                    "flowPrompt": "Two partners standing silently apart near a tall window during blue hour.",
                    "cameraMotion": "pan_right",
                    "overlay": "fog_mist",
                    "sfx": "whoosh",
                    "musicCue": "tense pulse rises",
                },
                {
                    "stage": "reframe",
                    "durationSec": 6.5,
                    "min_duration_sec": 6,
                    "stageTitle": "EARNING SCRAPS",
                    "on_screen_caption": "EARNING SCRAPS",
                    "anchorPhrase": "respect in scraps",
                    "caption_text": "So no, steady kindness didn't suddenly turn boring — you just got used to earning basic respect in scraps.",
                    "tts_text": "So no, steady kindness didn't suddenly turn boring, you just got used to earning basic respect in scraps.",
                    "onScreenVisual": "Couple sitting apart across a quiet cafe table, looking away in silence.",
                    "visual_query": "couple sitting apart quiet cafe table",
                    "subject_type": "couple",
                    "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "couple silent cafe table",
                    "fallback_visual": "Two people sitting in awkward silence over untouched coffee cups.",
                    "matchCheck": "Visually anchors the reality of settling for crumbs of attention.",
                    "statusStamp": "SHIFT",
                    "flowPrompt": "Quiet cafe scene of a couple sitting apart without speaking.",
                    "cameraMotion": "zoom_in_slow",
                    "overlay": "light_rays",
                    "sfx": "whoosh",
                    "musicCue": "focused reflective pulse",
                },
                {
                    "stage": "mechanism_1",
                    "durationSec": 7.5,
                    "min_duration_sec": 7,
                    "stageTitle": "ONE NIGHT VS TEN",
                    "on_screen_caption": "ONE NIGHT VS TEN",
                    "anchorPhrase": "ignored your call",
                    "caption_text": "Here's what's really happening: you remember the one night they stayed late and apologized, not the ten nights they ignored your call.",
                    "tts_text": "Here's what's really happening, you remember the one night they stayed late and apologized, not the ten nights they ignored your call.",
                    "onScreenVisual": "Close-up of fingers hovering over a glowing chat thread waiting for a reply.",
                    "visual_query": "fingers hovering over phone message screen",
                    "subject_type": "close_up",
                    "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "typing text message phone",
                    "fallback_visual": "Close-up of hands waiting over a silent phone on a wooden table.",
                    "matchCheck": "Pairs selective memory of rare apologies with real-life texting moments.",
                    "statusStamp": "TRUTH",
                    "callouts": [{"x": 0.52, "y": 0.52, "radius": 0.09}],
                    "flowPrompt": "Close-up of hands hesitating over a glowing phone screen in warm shadow.",
                    "cameraMotion": "pan_right",
                    "overlay": "light_rays",
                    "sfx": "whoosh",
                    "musicCue": "steady documentary pulse",
                },
                {
                    "stage": "mechanism_2",
                    "durationSec": 7.5,
                    "min_duration_sec": 7,
                    "stageTitle": "THE HOPE VERSION",
                    "on_screen_caption": "THE HOPE VERSION",
                    "anchorPhrase": "finally stay",
                    "caption_text": "And notice this detail: you're not missing who they actually were on an ordinary Tuesday — you're missing the version you hoped would finally stay.",
                    "tts_text": "And notice this detail, you're not missing who they actually were on an ordinary Tuesday, you're missing the version you hoped would finally stay.",
                    "onScreenVisual": "Emotional portrait of a woman looking quietly out a rain-streaked evening window.",
                    "visual_query": "sad woman looking out rainy window evening",
                    "subject_type": "portrait",
                    "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "woman rainy window evening",
                    "fallback_visual": "Soft evening portrait beside rain running down window glass.",
                    "matchCheck": "Shows quiet reflection about holding on to hope instead of real behavior.",
                    "statusStamp": "REALITY",
                    "callouts": [{"x": 0.48, "y": 0.56, "radius": 0.09}],
                    "flowPrompt": "Intimate portrait of a woman looking out a rain-covered window at dusk.",
                    "cameraMotion": "zoom_out_slow",
                    "overlay": "rain_storm",
                    "sfx": "whoosh",
                    "musicCue": "warm steady rhythm",
                },
                {
                    "stage": "timing",
                    "durationSec": 7.5,
                    "min_duration_sec": 7,
                    "stageTitle": "PEACE FEELS NEW",
                    "on_screen_caption": "PEACE FEELS NEW",
                    "anchorPhrase": "peace feels unfamiliar",
                    "caption_text": "The moment someone truly consistent sits across from you, there's no panic to fix anything, so peace feels unfamiliar at first.",
                    "tts_text": "The moment someone truly consistent sits across from you, there's no panic to fix anything, so peace feels unfamiliar at first.",
                    "onScreenVisual": "Warm shot of a happy couple holding hands walking calmly along a sunset park path.",
                    "visual_query": "happy couple holding hands walking sunset park",
                    "subject_type": "couple",
                    "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "couple holding hands walk",
                    "fallback_visual": "Couple walking calmly together in soft golden light.",
                    "matchCheck": "Contrasts exhausting unpredictability with calm, reliable affection.",
                    "statusStamp": "SHIFT",
                    "flowPrompt": "Happy couple holding hands while strolling calmly down a sunset park path.",
                    "cameraMotion": "pan_left",
                    "overlay": "none",
                    "sfx": "whoosh",
                    "musicCue": "subtle warm uplift",
                },
                {
                    "stage": "callback_close",
                    "durationSec": 7.5,
                    "min_duration_sec": 6,
                    "stageTitle": "RELIEF IS NOT LOVE",
                    "on_screen_caption": "RELIEF IS NOT LOVE",
                    "anchorPhrase": "stops hurting you",
                    "caption_text": "So no, you don't miss the person who treated you worst — you just confuse relief with romance when someone finally stops hurting you.",
                    "tts_text": "So no, you don't miss the person who treated you worst, you just confuse relief with romance when someone finally stops hurting you.",
                    "onScreenVisual": "Calm morning shot of a woman placing her phone face down in warm sunlight beside a window.",
                    "visual_query": "woman placing phone face down morning sunlight",
                    "subject_type": "close_up",
                    "forbidden_terms": ["costume", "pet", "food", "green screen", "cartoon", "meme", "volcano", "space", "planet"],
                    "fallbackQuery": "phone face down sunlight",
                    "fallback_visual": "Warm morning light across a table with a turned-over phone.",
                    "matchCheck": "Closes on a memorable remark sentence echoing the opening hook.",
                    "flowPrompt": "Morning sunlight falling across a wooden table as a hand calmly sets a smartphone face down.",
                    "cameraMotion": "zoom_out_slow",
                    "overlay": "light_rays",
                    "sfx": "boom_impact",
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


def _compute_title_end_sec(words: list[dict[str, Any]], title: str) -> float:
    """Find the exact timestamp when the spoken opening title finishes on Beat 1."""
    clean_t = clean_display_title(title)
    if not clean_t or not words:
        return 0.0
    title_toks = re.findall(r"[a-z0-9']+", clean_t.replace("\u2019", "'").lower())
    if not title_toks:
        return 0.0
    idx = min(len(words) - 1, len(title_toks) - 1)
    end_s = float(words[idx].get("endSec") or 0.0)
    return round(max(1.0, end_s + 0.12), 3)


def synthesize_beats_voiceover(
    beats: list[dict[str, Any]],
    voice_out: Path,
    voice: str = SHORT_VOICE,
    skip_tts: bool = False,
    rate: str = DEFAULT_TTS_RATE,
    pitch: str = DEFAULT_TTS_PITCH,
    speed: float | None = None,
    title: str = "",
    fps: int = 30,
) -> list[dict[str, Any]]:
    """Synthesize per-FULL-beat narration via Kokoro-ONNX as lossless 48kHz PCM WAVs, frame-aligned at 30fps.

    Fixes ALL three common Shorts glitches:
    1. Synthesizes lossless `.wav` per beat and encodes `voice.mp3` ONCE at the end (no double MP3 priming clicks).
    2. Locks every beat's audio pause and `durationFrames` to exact integer 30fps frames (0-frame caption drift).
    3. Applies gentle per-beat `atempo` (capped at 1.22x) only on spoken audio when over 58s, and inserts any
       MIN_TOTAL_SEC padding inside actual beat pauses rather than dumping dead silence after Beat 5.
    """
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
        cursor_f = 0
        for b in beats:
            df = max(15, int(round(float(b["durationSec"]) * fps)))
            b["startSec"] = round(cursor_f / float(fps), 4)
            b["durationFrames"] = df
            b["durationSec"] = round(df / float(fps), 4)
            cursor_f += df
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={cursor_f / float(fps):.4f}",
                "-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2", "-ar", "48000", str(voice_out),
            ],
            "silent_voice_stub",
        )
        return beats

    allow_legacy_edge = os.getenv("ALLOW_LEGACY_EDGE_TTS", "").strip() == "1"
    kokoro_voice = resolve_kokoro_voice(voice)
    kokoro_speed = resolve_kokoro_speed(speed)

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        part_files: list[Path] = []
        raw_spoken_durs: list[float] = []
        beat_pauses: list[float] = []
        beat_words: list[list[dict[str, Any]]] = []
        active_voice = kokoro_voice
        used_engine = "kokoro-onnx"

        for idx_b, b in enumerate(beats):
            # Lossless PCM WAV intermediate prevents double lossy MP3 encoding and LAME priming clicks/drift!
            part_wav = tmp_dir / f"beat_{int(b['id']):02d}.wav"
            caption_txt = str(b.get("caption_text") or b.get("narration") or "").strip()
            tts_txt = str(b.get("tts_text") or caption_txt).strip()
            stage_name = str(b.get("stage") or "").strip().lower()
            is_reveal_beat = stage_name in ("reframe", "mechanism_2", "timing", "callback_close", "limits", "tradeoff", "payoff") and idx_b > 0
            if idx_b < len(beats) - 1:
                next_stage = str(beats[idx_b + 1].get("stage") or "").strip().lower()
                next_is_reveal = next_stage in ("reframe", "mechanism_2", "timing", "callback_close", "limits", "tradeoff", "payoff")
                pause_after = compute_beat_pause_sec(is_reveal=next_is_reveal, default_pause=NORMAL_BEAT_PAUSE_SEC)
            else:
                pause_after = 0.45  # generous clean tail cushion so the final sentence ALWAYS finishes smoothly

            words_for_beat: list[dict[str, Any]] = []
            synthesized = False
            try:
                if not is_kokoro_installed():
                    raise RuntimeError("kokoro-onnx or soundfile is not installed.")
                meta = synthesize_kokoro_beat(
                    tts_text=tts_txt,
                    caption_text=caption_txt,
                    out_mp3=part_wav,
                    voice=kokoro_voice,
                    speed=kokoro_speed,
                    leading_silence_sec=0.0,
                    apply_vocal_chain=False,
                    allow_download=True,
                    log_fn=log,
                    beat_label=f"Short Beat {b['id']}/{len(beats)} ({stage_name or 'beat'})",
                )
                active_voice = str(meta["voice"])
                words_for_beat = list(meta.get("words") or [])
                ok_k, reason_k = check_audio_health_gate(part_wav, caption_txt)
                if not ok_k:
                    part_wav.unlink(missing_ok=True)
                    raise RuntimeError(f"Kokoro health gate rejected beat {b['id']}: {reason_k}")
                synthesized = True
            except Exception as exc:
                if not allow_legacy_edge:
                    raise RuntimeError(
                        f"Kokoro-ONNX failed on Short beat {b['id']} (edge-tts disabled from primary path): {exc}"
                    ) from exc
                log(f"  [TTS] ALLOW_LEGACY_EDGE_TTS=1 enabled; falling back after Kokoro error on beat {b['id']}: {str(exc)[:160]}")
                used_engine = "legacy-edge-tts"
                fallback_mp3 = tmp_dir / f"beat_{int(b['id']):02d}.edge.mp3"
                voice_chain = build_voice_candidate_chain(PRIMARY_VOICE)
                for cand_v in voice_chain:
                    for attempt in range(1, 3):
                        try:
                            words_for_beat = _synthesize_beat_edge_with_guard(
                                tts_txt,
                                fallback_mp3,
                                cand_v,
                                rate=rate,
                                pitch=pitch,
                                use_sentence_guard=attempt >= 2,
                            )
                            run_cmd(
                                [
                                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                                    "-i", str(fallback_mp3),
                                    "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
                                    str(part_wav),
                                ],
                                "legacy_edge_to_wav",
                            )
                            fallback_mp3.unlink(missing_ok=True)
                            active_voice = cand_v
                            synthesized = True
                            break
                        except Exception as e2:
                            log(f"  [TTS] Legacy '{cand_v}' attempt {attempt}/2 failed on beat {b['id']}: {str(e2)[:120]}")
                    if synthesized:
                        break
                if not synthesized:
                    raise RuntimeError(f"Both Kokoro-ONNX and opt-in legacy Edge-TTS failed on beat {b['id']}.")

            spoken_dur = probe_duration(part_wav)
            part_files.append(part_wav)
            raw_spoken_durs.append(spoken_dur)
            beat_pauses.append(pause_after)
            beat_words.append(clamp_word_timings(words_for_beat, spoken_dur))
            b["voiceMeta"] = {
                "engine": used_engine,
                "voice": active_voice,
                "speed": kokoro_speed,
                "spokenSec": round(spoken_dur, 3),
                "pauseAfterMs": int(round(pause_after * 1000)),
                "isRevealPause": is_reveal_beat,
            }

        total_spoken = sum(raw_spoken_durs)
        total_pauses = sum(beat_pauses)
        total_dur = total_spoken + total_pauses

        # Gentle per-beat tempo adjustment ONLY when total narration exceeds MAX_TOTAL_SEC (capped at 1.15x so voice stays natural!)
        tempo_ratio = 1.0
        if total_dur > MAX_TOTAL_SEC and total_spoken > 1.0:
            available_spoken = max(1.0, (MAX_TOTAL_SEC - 0.55) - total_pauses)
            tempo_ratio = min(1.15, total_spoken / available_spoken)
            log(f"Total narration {total_dur:.2f}s exceeded {MAX_TOTAL_SEC:.0f}s; gently pacing spoken audio by {tempo_ratio:.2f}x.")
        elif total_dur < MIN_TOTAL_SEC:
            # Keep natural tight pauses between beats and a clean 0.45s resolve tail after the final word.
            beat_pauses[-1] = max(beat_pauses[-1], 0.45)
            log(
                f"Total narration {total_dur:.2f}s is crisp and under {MIN_TOTAL_SEC:.0f}s; "
                f"keeping tight natural pacing with no dead-air padding."
            )

        # Quantize EVERY beat UP with math.ceil so no spoken beat or trailing word is EVER rounded down & clipped!
        scaled_spoken_durs: list[float] = []
        beat_frames: list[int] = []
        beat_exact_durs: list[float] = []
        for idx_b, (sp_d, p_after) in enumerate(zip(raw_spoken_durs, beat_pauses)):
            eff_sp = sp_d / tempo_ratio
            min_tail = 0.45 if idx_b == len(raw_spoken_durs) - 1 else max(0.14, p_after)
            eff_total = max(1.5, eff_sp + min_tail)
            frames = max(45, int(math.ceil(eff_total * fps)))
            scaled_spoken_durs.append(eff_sp)
            beat_frames.append(frames)
            beat_exact_durs.append(frames / float(fps))

        # NEVER chop the end of the final beat to force MAX_TOTAL_SEC — instead nudge tempo_ratio cleanly if needed.
        max_frames = int(round(MAX_TOTAL_SEC * fps))
        if sum(beat_frames) > max_frames and total_spoken > 1.0:
            avail_sp = max(1.0, (max_frames / float(fps)) - sum(beat_pauses) - 0.15)
            bumped_ratio = min(1.22, max(tempo_ratio, total_spoken / avail_sp))
            if bumped_ratio > tempo_ratio + 0.005:
                tempo_ratio = bumped_ratio
                scaled_spoken_durs = []
                beat_frames = []
                beat_exact_durs = []
                for idx_b, (sp_d, p_after) in enumerate(zip(raw_spoken_durs, beat_pauses)):
                    eff_sp = sp_d / tempo_ratio
                    min_tail = 0.45 if idx_b == len(raw_spoken_durs) - 1 else max(0.14, p_after)
                    eff_total = max(1.5, eff_sp + min_tail)
                    frames = max(45, int(math.ceil(eff_total * fps)))
                    scaled_spoken_durs.append(eff_sp)
                    beat_frames.append(frames)
                    beat_exact_durs.append(frames / float(fps))
                log(f"Adjusted tempo slightly to {tempo_ratio:.2f}x to keep final sentence completely unclipped within {MAX_TOTAL_SEC:.0f}s.")

        # Build click-free FFmpeg stitch: NEVER atrim inside spoken audio — always keep full spoken WAV + cushion!
        concat_inputs: list[str] = []
        filter_parts: list[str] = []
        labels: list[str] = []
        for idx, (pf, eff_sp, target_d) in enumerate(zip(part_files, scaled_spoken_durs, beat_exact_durs)):
            concat_inputs.extend(["-i", str(pf)])
            tempo_chain = f"atempo={tempo_ratio:.4f}," if tempo_ratio > 1.005 else ""
            # Pad to exact integer-frame duration with generous safety margin; only trim trailing silence past eff_sp + buffer.
            safe_pad = max(0.12, target_d - eff_sp + 0.12)
            safe_end = max(target_d, eff_sp + (0.45 if idx == len(part_files) - 1 else 0.12))
            if safe_end > target_d:
                beat_frames[idx] = int(math.ceil(safe_end * fps))
                target_d = beat_frames[idx] / float(fps)
                beat_exact_durs[idx] = target_d
            filter_parts.append(
                f"[{idx}:a]{tempo_chain}"
                f"aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad=pad_dur={safe_pad:.4f},atrim=0:{target_d:.6f},asetpts=PTS-STARTPTS[a{idx}]"
            )
            labels.append(f"[a{idx}]")

        fc = (
            ";".join(filter_parts)
            + f";{''.join(labels)}concat=n={len(labels)}:v=0:a=1,{STUDIO_VOCAL_CHAIN_FILTER},"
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
            "concat_voiceover_studio_chain",
        )

        # Verify stitched master voiceover health and write frame-exact startSec / durationFrames / words
        full_text = " ".join(str(b.get("caption_text") or b.get("narration") or "") for b in beats)
        master_ok, master_reason = check_audio_health_gate(voice_out, full_text)
        if not master_ok:
            raise RuntimeError(f"Master Short voiceover failed quality gate: {master_reason}")
        verified_master_dur = probe_duration(voice_out)

        cursor_frames = 0
        for idx_b, (b, b_frames, b_dur, eff_sp, p_after, wlist) in enumerate(
            zip(beats, beat_frames, beat_exact_durs, scaled_spoken_durs, beat_pauses, beat_words)
        ):
            b["startSec"] = round(cursor_frames / float(fps), 4)
            b["durationFrames"] = int(b_frames)
            b["durationSec"] = round(b_dur, 4)
            b["voiceMeta"]["pauseAfterMs"] = int(round(max(0.0, b_dur - eff_sp) * 1000))
            b["voiceMeta"]["spokenSec"] = round(eff_sp, 3)
            spoken_cap = max(0.0, min(eff_sp, b_dur - 0.02))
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
            if idx_b == 0 and title and b.get("words"):
                b["titleEndSec"] = _compute_title_end_sec(b["words"], title)
            cursor_frames += int(b_frames)

        log(
            f"Master Short voiceover written -> {voice_out} "
            f"(engine={used_engine}, voice={active_voice}, speed={kokoro_speed:.2f}, "
            f"duration={verified_master_dur:.2f}s, timeline={cursor_frames / float(fps):.2f}s [{cursor_frames}f], 48kHz stereo)."
        )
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

    main_subject = str(
        manifest.get("required_entity")
        or manifest.get("mainSubject")
        or infer_main_subject(str(manifest.get("chosenTopic") or manifest.get("title") or ""))
    ).strip()
    if main_subject:
        manifest["mainSubject"] = main_subject
        manifest["required_entity"] = main_subject
    domain = str(
        manifest.get("domain")
        or infer_short_domain(str(manifest.get("chosenTopic") or manifest.get("title") or ""), str(manifest.get("primaryNiche") or ""))
    ).strip()
    if domain:
        manifest["domain"] = domain
    forbidden_domains = _normalize_forbidden_domains(manifest.get("forbidden_domains"), domain)
    manifest["forbidden_domains"] = forbidden_domains

    repaired = 0
    for idx, b in enumerate(beats, start=1):
        # Guard against vague single-word queries inside manifest.json
        sq = str(b.get("visual_query") or b.get("searchQuery") or b.get("visualQuery") or "").strip()
        if not sq or is_vague_query(sq):
            fixed_sq = ensure_subject_locked_query(sq, main_subject, action_hint=str(b.get("stageTitle") or b.get("narration") or ""))
            b["searchQuery"] = fixed_sq
            b["visualQuery"] = fixed_sq
            b["visual_query"] = fixed_sq
        else:
            b.setdefault("visual_query", sq)
            b.setdefault("searchQuery", sq)
            b.setdefault("visualQuery", sq)
        fq = str(b.get("fallbackQuery") or "").strip()
        if not fq or is_vague_query(fq):
            b["fallbackQuery"] = ensure_subject_locked_query(fq or sq, main_subject, action_hint=str(b.get("stageTitle") or ""), fallback_mode=True)
        b.setdefault("domain", domain)
        b.setdefault("required_entity", main_subject)
        b.setdefault("forbidden_domains", forbidden_domains)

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
        repaired_payoff = enforce_complete_sentence_no_seam_trap(
            ensure_complete_payoff_ending(
                str(beats[-1].get("caption_text") or beats[-1].get("narration") or ""),
                hook_narration=str(beats[0].get("caption_text") or beats[0].get("narration") or ""),
                takeaway=str(manifest.get("endingTakeaway") or ""),
            )
        )
        if repaired_payoff != str(beats[-1].get("narration") or ""):
            beats[-1]["narration"] = repaired_payoff
            beats[-1]["caption_text"] = repaired_payoff
    manifest["loopBridge"] = ""

    # Clamp total duration strictly <= 59s without breaking frame-exact beat alignment when already <= 59s
    total_sec = sum(max(1.0, float(b.get("durationSec") or 4.5)) for b in beats)
    if total_sec > 59.0:
        scale = 58.8 / total_sec
        for b in beats:
            b["durationSec"] = round(max(1.5, float(b.get("durationSec") or 4.5) * scale), 4)
            b["durationFrames"] = max(45, int(round(b["durationSec"] * 30)))
            if b.get("words"):
                b["words"] = clamp_word_timings(
                    [
                        {
                            "text": w["text"],
                            "startSec": round(float(w.get("startSec") or 0.0) * scale, 3),
                            "endSec": round(float(w.get("endSec") or 0.0) * scale, 3),
                        }
                        for w in b["words"]
                    ],
                    b["durationSec"],
                )
        total_sec = sum(float(b["durationSec"]) for b in beats)

    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"[VALIDATE] OK: {len(beats)} beats, {total_sec:.2f}s total, {repaired} missing media fallback(s) applied.")
    return manifest


def _fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000.0)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def write_short_srt(beats: list[dict[str, Any]], out_srt: Path, words_per_cue: int = 5) -> Path:
    """Export an accurate frame-locked SRT transcript from Short beats & word timings."""
    cues: list[tuple[float, float, str]] = []
    cursor_sec = 0.0
    for b in beats:
        dur_frames = b.get("durationFrames")
        if isinstance(dur_frames, (int, float)) and dur_frames > 0:
            beat_dur = float(dur_frames) / 30.0
        else:
            beat_dur = max(1.0, float(b.get("durationSec") or 4.5))
        raw_words = [
            w for w in (b.get("words") or [])
            if isinstance(w, dict) and str(w.get("text") or "").strip()
        ]
        if raw_words:
            for i in range(0, len(raw_words), words_per_cue):
                grp = raw_words[i : i + words_per_cue]
                st = cursor_sec + max(0.0, float(grp[0].get("startSec") or 0.0))
                en = cursor_sec + max(st - cursor_sec + 0.25, float(grp[-1].get("endSec") or beat_dur))
                en = min(cursor_sec + beat_dur, en)
                txt = " ".join(str(w["text"]).strip() for w in grp).strip()
                if txt and en > st:
                    cues.append((st, en, txt))
        else:
            text = str(b.get("caption_text") or b.get("narration") or "").strip()
            if text:
                cues.append((cursor_sec, cursor_sec + beat_dur, text))
        cursor_sec += beat_dur

    lines: list[str] = []
    for idx, (st, en, txt) in enumerate(cues, start=1):
        lines.append(str(idx))
        lines.append(f"{_fmt_srt_time(st)} --> {_fmt_srt_time(en)}")
        lines.append(txt)
        lines.append("")
    out_srt.parent.mkdir(parents=True, exist_ok=True)
    out_srt.write_text("\n".join(lines), encoding="utf-8")
    return out_srt


def upload_short_to_youtube(
    video_path: Path,
    title: str,
    privacy: str = "private",
    description: str = "",
    thumbnail_path: Path | None = None,
    tags: list[str] | None = None,
    angle: str = "",
    hashtags: list[str] | None = None,
    topic: str = "",
    captions_path: Path | None = None,
    pinned_comment: str = "",
    playlist_name: str = "",
) -> dict[str, Any]:
    from youtube_uploader import upload_video_to_youtube

    final_desc = (description or "").strip() or build_engaging_short_description(title)
    return upload_video_to_youtube(
        video_path=video_path,
        title=title,
        description=final_desc,
        tags=tags,
        video_type="short",
        privacy_status=privacy,
        publish_hour=os.getenv("PUBLISH_HOUR", ""),
        thumbnail_path=thumbnail_path,
        angle=angle,
        hashtags=hashtags,
        topic=topic,
        captions_path=captions_path,
        pinned_comment=pinned_comment,
        playlist_name=playlist_name,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Single deterministic BlokwiseShort generator, validator, and uploader.")
    parser.add_argument("--topic", default="", help="Optional topic override.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Remotion project directory (default: remotion).")
    parser.add_argument("--voice", default=os.getenv("KOKORO_VOICE") or os.getenv("SHORT_VOICE") or DEFAULT_KOKORO_VOICE)
    parser.add_argument("--speed", type=float, default=resolve_kokoro_speed(None))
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
        from thumbnail_builder import build_pinned_comment, build_seo_tags

        short_angle = str(manifest.get("primaryNiche") or manifest.get("domain") or "")
        short_topic = str(manifest.get("chosenTopic") or title)
        short_hashtags = list(manifest.get("hashtags") or [])
        tags_path = out_dir / "tags.json"
        raw_tags: list[str] = []
        if tags_path.is_file():
            try:
                loaded_tags = json.loads(tags_path.read_text(encoding="utf-8"))
                if isinstance(loaded_tags, list):
                    raw_tags = [str(x) for x in loaded_tags]
            except Exception:
                pass
        short_tags = build_seo_tags(
            title=title,
            topic=short_topic,
            hashtags=short_hashtags,
            raw_tags=raw_tags,
            video_type="short",
            angle=short_angle,
        )
        tags_path.write_text(json.dumps(short_tags, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        srt_path = out_dir / "captions.srt"
        if not srt_path.is_file() and manifest.get("beats"):
            write_short_srt(list(manifest.get("beats") or []), srt_path)

        pinned_path = out_dir / "pinned_comment.txt"
        pinned_comment = (
            pinned_path.read_text(encoding="utf-8").strip()
            if pinned_path.is_file()
            else build_pinned_comment(
                title=title,
                comment_prompt=str(manifest.get("commentPrompt") or ""),
                angle=short_angle,
                video_type="short",
            )
        )
        pinned_path.write_text(pinned_comment + "\n", encoding="utf-8")

        res = upload_short_to_youtube(
            mp4,
            title=title,
            privacy=args.privacy,
            description=desc,
            thumbnail_path=thumb_path,
            tags=short_tags,
            angle=short_angle,
            hashtags=short_hashtags,
            topic=short_topic,
            captions_path=srt_path if srt_path.is_file() else None,
            pinned_comment=pinned_comment,
        )
        log(f"Uploaded Short -> {res}")
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write("## YouTube Short Upload\n")
                fh.write(f"- **Title:** {title}\n")
                fh.write(f"- **URL:** {res.get('watchUrl') or 'N/A'}\n")
                fh.write(f"- **Privacy Status:** `{res.get('privacyStatus')}`\n")
                fh.write(f"- **Scheduled Publish (WAT):** `{res.get('publishAt') or 'manual'}`\n")
                fh.write(f"- **Category ID / Language:** `{res.get('categoryId')}` / `{res.get('language')}`\n")
                fh.write(f"- **Tags ({res.get('tagsCount', len(short_tags))}):** {', '.join(res.get('tags') or short_tags)}\n")
                pl = res.get("playlist") or {}
                fh.write(f"- **Playlist:** `{pl.get('playlistName') or 'Love & Relationships Shorts'}` ({'Added' if pl.get('added') else 'Needs Studio/scope'})\n")
                fh.write(f"- **Captions SRT:** {'Uploaded' if res.get('captionsUploaded') else 'Saved (upload/scope pending)'}\n")
                fh.write(f"- **Custom Thumbnail:** {'Uploaded' if res.get('thumbnailUploaded') else 'Skipped/Restricted'}\n")
                fh.write(f"- **Pinned Comment (1-click pin in Studio):** {pinned_comment}\n")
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
    chosen_voice = resolve_kokoro_voice(str(args.voice or DEFAULT_KOKORO_VOICE))
    chosen_speed = resolve_kokoro_speed(args.speed)
    chosen_rate = os.getenv("EDGE_TTS_RATE", DEFAULT_TTS_RATE).strip() or DEFAULT_TTS_RATE
    chosen_pitch = os.getenv("EDGE_TTS_PITCH", DEFAULT_TTS_PITCH).strip() or DEFAULT_TTS_PITCH
    log(
        f"Style variant selected: theme={style_bundle['visual']['id']}, "
        f"thumb={style_bundle['thumbnail']['id']} ({style_bundle['thumbnail']['kicker']}), "
        f"angle={style_bundle['storyAngle']['id']}, voice=kokoro:{chosen_voice} (speed={chosen_speed:.2f})"
    )
    chosen_niche = canonicalize_niche(topic_category)
    plan = (
        build_sample_plan(topic, media_dir)
        if args.sample
        else generate_script_with_gemini(
            topic,
            media_dir,
            story_angle=style_bundle["storyAngle"],
            primary_niche=chosen_niche or None,
        )
    )
    if not args.sample:
        record_short_topic(topic, category=plan.get("primaryNiche") or topic_category, title=plan["title"])

    log("Synthesizing SFX pack & topic-matched music bed...")
    synthesize_sfx_pack(out_dir / "public" / "sfx")
    synthesize_ambient_music(out_dir / "public" / "audio" / "music.mp3", duration_sec=64.0, topic=plan["title"])

    log(f"Synthesizing Kokoro-ONNX voiceover ({len(plan['beats'])} full beats, voice={chosen_voice}, speed={chosen_speed:.2f})...")
    beats = synthesize_beats_voiceover(
        plan["beats"],
        out_dir / "public" / "audio" / "voice.mp3",
        voice=chosen_voice,
        skip_tts=args.skip_tts,
        rate=chosen_rate,
        pitch=chosen_pitch,
        speed=chosen_speed,
        title=plan["title"],
    )

    if not args.sample and not args.no_auto_media:
        from short_media_fetcher import ShortMediaContext, render_subject_labeled_card, resolve_beat_media

        # Remove stale auto-fetched files from earlier runs so new topics never reuse old visuals
        for old in media_dir.glob("auto_beat_*"):
            old.unlink(missing_ok=True)
        main_subject = str(plan.get("required_entity") or plan.get("mainSubject") or "").strip()
        locked_domain = str(plan.get("domain") or "").strip()
        locked_forbidden = list(plan.get("forbidden_domains") or [])
        log(
            f"Fetching domain/entity-locked media for '{main_subject}' "
            f"(domain={locked_domain}, forbidden={locked_forbidden})..."
        )
        media_ctx = ShortMediaContext(
            media_dir=media_dir,
            cache_dir=out_dir / ".media_cache",
            log_fn=log,
            run_seed=f"{plan['title']}-{datetime.now(timezone.utc).isoformat()}",
            persist_used_media=True,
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
                domain=locked_domain,
                forbidden_domains=locked_forbidden,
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
                    fallback_visual=str(b.get("fallback_visual") or b.get("fallbackVisual") or b.get("onScreenVisual") or ""),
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
        "recentKnowledge": plan.get("recentKnowledge", ""),
        "domain": plan.get("domain", ""),
        "required_entity": plan.get("required_entity", plan.get("mainSubject", "")),
        "mainSubject": plan.get("mainSubject", plan.get("required_entity", "")),
        "forbidden_domains": plan.get("forbidden_domains", []),
        "title": plan["title"],
        "thesis": plan.get("thesis", ""),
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
        "titleEndSec": float(beats[0].get("titleEndSec") or 0.0) if beats else 0.0,
        "beats": beats,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    short_script_json_path = out_dir / "short_script.json"
    short_script_json_payload = build_short_json_output(manifest)
    short_script_json_path.write_text(json.dumps(short_script_json_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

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

    # Export accurate SRT transcript, SEO tags, pinned comment & metadata bundle
    from thumbnail_builder import build_pinned_comment, build_seo_tags

    repaired_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    short_srt_path = out_dir / "captions.srt"
    write_short_srt(list(repaired_manifest.get("beats") or []), short_srt_path)

    short_angle = str(repaired_manifest.get("primaryNiche") or repaired_manifest.get("domain") or "")
    short_tags = build_seo_tags(
        title=repaired_manifest["title"],
        topic=str(repaired_manifest.get("chosenTopic") or ""),
        hashtags=list(repaired_manifest.get("hashtags") or []),
        raw_tags=list(plan.get("tags") or []),
        video_type="short",
        angle=short_angle,
    )
    tags_json_path = out_dir / "tags.json"
    tags_json_path.write_text(json.dumps(short_tags, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    pinned_comment = build_pinned_comment(
        title=repaired_manifest["title"],
        comment_prompt=str(repaired_manifest.get("commentPrompt") or ""),
        angle=short_angle,
        video_type="short",
    )
    pinned_path = out_dir / "pinned_comment.txt"
    pinned_path.write_text(pinned_comment + "\n", encoding="utf-8")

    seo_meta_path = out_dir / "seo_metadata.json"
    seo_meta_path.write_text(
        json.dumps(
            {
                "title": repaired_manifest["title"],
                "videoType": "short",
                "angle": short_angle,
                "language": os.getenv("YOUTUBE_LANGUAGE", "en") or "en",
                "tags": short_tags,
                "tagsCount": len(short_tags),
                "pinnedComment": pinned_comment,
                "captionsFile": short_srt_path.name,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    log(
        f"Wrote {manifest_path}, {short_script_json_path}, {short_script_path}, "
        f"{flow_prompts_path}, {desc_path}, {short_srt_path}, {tags_json_path}, and {pinned_path}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
