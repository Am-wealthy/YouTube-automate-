#!/usr/bin/env python3
"""
Topic-agnostic high-retention YouTube documentary script generator.

Uses the Gemini API (read strictly from GEMINI_API_KEY) to output strict JSON with:
- title (<= 65 chars)
- hook_beats (0:00-0:15 cold-open beats confirming the title promise immediately)
- chapters (numbered list with chapter_label, chapter_title, and open_loop_bridge)
- beats (4-7s visual beats containing: narration, exact_query, broad_query,
  visual_alignment_note, pattern_interrupt, sfx_tag)
- Plus backward-compatible keys: hook, music_direction, youtube_description, tags, scenes
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv() -> None:
        return None

from google import genai
from google.genai import types

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from longform_qa import (  # noqa: E402
    extract_listicle_count,
    normalize_outline_entries,
    sanitize_chapter_title,
    validate_outline,
    validate_script_against_outline,
)

PRIMARY_MODEL = "gemini-helium"
FALLBACK_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)
ALLOWED_MOTIONS = ["zoom_in", "zoom_out", "pan_left", "pan_right"]
ALLOWED_TRANSITIONS = ["fade", "dissolve", "wipeleft", "smoothup"]
ALLOWED_PATTERN_INTERRUPTS = {
    "none",
    "cut_to_close_up",
    "brief_silence_before_reveal",
    "onscreen_stat_callout",
    "chapter_card",
    "hard_cut",
}
ALLOWED_SFX_TAGS = {
    "none",
    "chapter_boom",
    "whoosh",
    "boom",
    "heartbeat",
    "riser",
    "ambient_wind",
    "water",
    "thunder",
    "stat_ping",
    "camera_click",
}
ALLOWED_MOODS: tuple[str, ...] = ("mysterious", "solemn", "eerie_arctic", "tense_disaster")
MAX_AI_SCENES_PER_VIDEO = 6
DEFAULT_REJECT_IF_ANY: tuple[str, ...] = (
    "fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay", "cartoon",
)
LOCKED_NEGATIVE_PROMPT = "vocals, singing, lyrics, loud sudden drops, harsh drums, distorted bass"

BANNED_OPENER_PATTERNS = (
    r"^\s*(?:hey guys|welcome back|in this video|today we will|today we're going to|"
    r"have you ever wondered|hello everyone|hi everyone|what's up guys)[^.!?]*[.!?]\s*",
)

BANNED_FILLER_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"\bit is important to note that\s*", ""),
    (r"\bit's important to note that\s*", ""),
    (r"\bin today's world,?\s*", ""),
    (r"\bbasically,?\s*", ""),
    (r"\bdelve into\b", "examine"),
    (r"\bdelve\b", "dig"),
    (r"\bnestled in\b", "built in"),
    (r"\bnestled\b", "hidden"),
    (r"\ba testament to\b", "proof of"),
    (r"\btestament\b", "proof"),
    (r"\bfascinating\b", "unsettling"),
    (r"\btapestry\b", "mix"),
)

OUTLINE_SYSTEM_INSTRUCTION = """You are a senior documentary fact-checker and story architect.
Before ANY narration is written, lock a strict JSON outline of REAL, distinct, named world locations or subjects.

RULES:
- Return exact count N entries when requested.
- Every entry MUST have:
  - `id`: integer 1..N
  - `proper_name`: exact real-world official place/entity name (NEVER generic phrases like "a Scottish island" or "this Brazilian rock")
  - `country_or_region`: real country or region
  - `coordinates_or_context`: exact latitude/longitude coordinates (e.g. "24.4858° S, 46.6750° W") or concise real historical/geographic anchor
  - `search_queries`: 2-3 concrete geographic/entity search queries containing the proper_name (for Wikimedia Commons & stock media lookup)
  - `target_words`: integer between 160 and 220 (so each entry is genuinely developed for long-form documentary pacing)
  - `chapter_label`: countdown label like "#5", "#4", ... "#1"
  - `chapter_title`: concise accurate title that includes the proper_name and matches the real hazard/subject (never call an anthrax site "radioactive")
  - `core_hazard_or_subject`: 1-line factual anchor of why this place/subject matters

Output valid JSON ONLY (no markdown fences, no commentary):
{
  "outline": [
    {
      "id": 1,
      "proper_name": "Ilha da Queimada Grande",
      "country_or_region": "São Paulo, Brazil",
      "coordinates_or_context": "24.4858° S, 46.6750° W",
      "search_queries": ["Ilha da Queimada Grande", "Ilha da Queimada Grande Brazil aerial", "Snake Island Brazil golden lancehead"],
      "target_words": 185,
      "chapter_label": "#5",
      "chapter_title": "Ilha da Queimada Grande — Snake Island",
      "core_hazard_or_subject": "Brazilian Navy bans landings due to thousands of golden lancehead vipers"
    }
  ]
}"""

SYSTEM_INSTRUCTION = """You are the Head Scriptwriter and Visual Director for my automated documentary YouTube channel.

=== 1. CHANNEL IDENTITY & TONE ===
- Format: Atmospheric, cinematic documentary videos (8-10 min long-form episodes).
- Niches: Unexplained places, extreme Earth anomalies, ancient mysteries, quiet disasters, and deep science/history facts.
- Tone: Solemn, curious, calm, and suspenseful—like a late-night BBC/National Geographic mystery documentary. Never loud, hypey, or clickbaity.
- Voiceover target: Deep, slow narration (edge-tts `en-US-ChristopherNeural` at -10% rate, -6Hz pitch). Write short, punchy spoken sentences (8-15 words each) with natural rhythm and breathing room.
- BANNED openers: "Hey guys", "Welcome back", "In this video", "Today we will", "Have you ever wondered".
- BANNED filler words: "basically", "it is important to note", "delve", "nestled", "testament", "fascinating", "tapestry", "in today's world".

=== 2. VISUAL-FIRST SCRIPTING RULE (CRITICAL — 70% STOCK / 30% AI HYBRID) ===
- FOR STOCK SCENES (`"visual_source": "stock"`):
  Write scenes that fit BROAD, atmospheric, filmable footage available on Pexels/Pixabay (aerial glaciers, dark ocean waves, misty mountains, volcanic smoke, starry night sky, abandoned snowfields, deep-sea water, desert dunes).
  * Provide `stock_queries`: 3 literal 2-4 word search queries using ONLY concrete, filmable nouns (never metaphors or ambiguous words like "blood", "fall", "red", "apple", "fruit", "cells").
  * Provide `must_include_any` (core nouns that must appear in tags) and `reject_if_any` (e.g., ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay", "cartoon"]).
  * Leave `ai_prompt` as `""`.
- FOR AI FALLBACK SCENES (`"visual_source": "ai"`):
  Reserve strictly for 3-6 key moments per video that stock sites do NOT have (e.g., a 1959 tent slashed in Ural snow, a cross-section of a subglacial brine pocket, ancient DNA bones in Himalayan ice).
  * Provide `ai_prompt`: a crisp, photorealistic documentary prompt specifying lighting, camera angle, and mood.
  * Leave `stock_queries`, `must_include_any`, and `reject_if_any` as `[]`.

=== 3. AUDIO & MOOD DIRECTION ===
- Tag the video and every scene with a primary `mood` from: ["mysterious", "solemn", "eerie_arctic", "tense_disaster"].
- Insert `"sfx_tag": "chapter_boom"` at the start of every new chapter and `"sfx_tag": "none"` on regular scenes unless a specific subtle cue adds tension.
- Mark chapter transitions clearly so FFmpeg applies a `fadeblack` dip between chapters and a soft `fade` crossfade between scenes.

=== 4. STRICT ENTITY LOCK, ACCURACY & TTS GUARDRAILS ===
- When a locked `outline` is provided, cover EVERY outline entry in exact order (count == N), meeting each `target_words` budget (160-220 words per item across 11-15 short beats).
- Spell every proper noun (places, scientists, historical dates) accurately and consistently; NEVER use generic placeholders ("this Brazilian rock", "a Scottish island", "the island", "this island", "that place").
- Add phonetic spacing/hyphens ONLY when a foreign name is notoriously mispronounced by TTS.
- Keep every `chapter_title` short, factual, and clean for lower-thirds (e.g., "01. Blood Falls — Antarctica").
- End every chapter with an open-loop bridge and close the video with a crisp payoff tied to the opening hook.
- High-curiosity, calm YouTube title strictly 65 characters or fewer.

Return ONLY valid JSON matching this schema (no markdown fences, no trailing commas, no commentary):
{
  "title": "Clickable calm documentary title (max 65 chars)",
  "mood": "mysterious",
  "youtube_description": "2-sentence curiosity-driven summary with relevant hashtags",
  "tags": ["documentary", "mystery", "history"],
  "hook_beats": [
    {
      "chapter_number": 0,
      "chapter_title": "Cold Open",
      "narration": "Eight-to-fifteen word solemn opening line confirming the title promise.",
      "visual_source": "stock",
      "stock_queries": ["antarctica glacier ice", "frozen valley mist", "polar cliff aerial"],
      "must_include_any": ["glacier", "ice", "antarctica", "snow"],
      "reject_if_any": ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay", "cartoon"],
      "ai_prompt": "",
      "sfx_tag": "none",
      "mood": "eerie_arctic"
    }
  ],
  "chapters": [
    {
      "chapter_number": 1,
      "chapter_label": "#5",
      "chapter_title": "01. Blood Falls — Antarctica",
      "proper_name": "Blood Falls",
      "open_loop_bridge": "Short teasing bridge line leading into the next chapter."
    }
  ],
  "beats": [
    {
      "chapter_number": 1,
      "chapter_title": "01. Blood Falls — Antarctica",
      "narration": "Short punchy spoken line (1-2 sentences) naming the exact proper_name.",
      "visual_source": "stock",
      "stock_queries": ["antarctica glacier ice", "frozen waterfall cliff", "polar ice shelf"],
      "must_include_any": ["glacier", "ice", "antarctica"],
      "reject_if_any": ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay", "cartoon"],
      "ai_prompt": "",
      "sfx_tag": "chapter_boom",
      "mood": "eerie_arctic"
    }
  ]
}"""


def strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _extract_outer_json(text: str) -> str:
    """Slice from the first '{' to the matching last '}' (or '['..']') to ignore stray prose."""
    obj_start = text.find("{")
    obj_end = text.rfind("}")
    if obj_start != -1 and obj_end != -1 and obj_end > obj_start:
        return text[obj_start : obj_end + 1]
    arr_start = text.find("[")
    arr_end = text.rfind("]")
    if arr_start != -1 and arr_end != -1 and arr_end > arr_start:
        return text[arr_start : arr_end + 1]
    return text


def _remove_trailing_commas(text: str) -> str:
    """Strip trailing commas before '}' or ']' outside string literals."""
    out: list[str] = []
    in_str = False
    escape = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_json_lenient(raw_text: str) -> Any:
    """Parse Gemini JSON output tolerantly (strips fences, stray prose, and trailing commas)."""
    cleaned = strip_json_fences(raw_text)
    attempts: list[str] = [cleaned]
    extracted = _extract_outer_json(cleaned)
    if extracted != cleaned:
        attempts.append(extracted)
    no_trailing = _remove_trailing_commas(extracted)
    if no_trailing not in attempts:
        attempts.append(no_trailing)

    last_err: json.JSONDecodeError | None = None
    for cand in attempts:
        try:
            return json.loads(cand)
        except json.JSONDecodeError as exc:
            last_err = exc
    assert last_err is not None
    # Surface concise context around the error column for debugging
    pos = max(0, last_err.pos)
    snippet = cleaned[max(0, pos - 80) : pos + 80].replace("\n", "\\n")
    raise json.JSONDecodeError(
        f"{last_err.msg} (near: '{snippet}')",
        last_err.doc,
        last_err.pos,
    )


def clean_query(raw: str, max_words: int = 6, fallback: str = "scenic landscape") -> str:
    tokens = re.findall(r"[A-Za-z0-9'-]+", str(raw or ""))
    tokens = [t.strip("'-") for t in tokens if t.strip("'-")]
    if not tokens:
        return fallback
    return " ".join(tokens[:max_words])


def strip_banned_intro(text: str) -> str:
    cleaned = str(text or "").strip()
    for pattern in BANNED_OPENER_PATTERNS:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned


def scrub_banned_fillers(text: str) -> str:
    cleaned = str(text or "").strip()
    for pattern, repl in BANNED_FILLER_REPLACEMENTS:
        cleaned = re.sub(pattern, repl, cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def normalize_pattern_interrupt(raw_cue: Any) -> str:
    cue = re.sub(r"[\s-]+", "_", str(raw_cue or "none").strip().lower())
    if cue in ALLOWED_PATTERN_INTERRUPTS:
        return cue
    if "close" in cue:
        return "cut_to_close_up"
    if "silence" in cue or "pause" in cue:
        return "brief_silence_before_reveal"
    if "stat" in cue or "number" in cue or "callout" in cue:
        return "onscreen_stat_callout"
    if "chapter" in cue or "card" in cue:
        return "chapter_card"
    if "cut" in cue:
        return "hard_cut"
    return "none"


def normalize_sfx_tag(raw_sfx: Any) -> str:
    tag = re.sub(r"[\s-]+", "_", str(raw_sfx or "none").strip().lower())
    if tag in ALLOWED_SFX_TAGS:
        return tag
    if "chapter" in tag and "boom" in tag:
        return "chapter_boom"
    if "wind" in tag:
        return "ambient_wind"
    if "click" in tag or "shutter" in tag:
        return "camera_click"
    if "stat" in tag or "ping" in tag or "chime" in tag:
        return "stat_ping"
    if "boom" in tag or "hit" in tag or "impact" in tag:
        return "boom"
    if "whoosh" in tag or "swoosh" in tag:
        return "whoosh"
    return "none"


def normalize_mood(raw_mood: Any, context_text: str = "") -> str:
    """Return a canonical documentary mood strictly from ALLOWED_MOODS."""
    slug = re.sub(r"[\s-]+", "_", str(raw_mood or "").strip().lower()).strip("_")
    if slug in ALLOWED_MOODS:
        return slug
    combined = f"{slug} {context_text}".lower()
    if any(w in combined for w in ("arctic", "antarctica", "glacier", "ice", "polar", "snow", "frozen", "tundra", "himalaya")):
        return "eerie_arctic"
    if any(w in combined for w in ("disaster", "eruption", "collapse", "quake", "toxic", "deadly", "plague", "radiation", "tense", "danger", "explosion")):
        return "tense_disaster"
    if any(w in combined for w in ("solemn", "somber", "tragedy", "memorial", "lost", "ancient", "ruin", "grave", "quiet", "history", "forgotten")):
        return "solemn"
    return "mysterious"


def validate_music_direction(raw: Any, topic: str) -> dict[str, Any]:
    topic_l = topic.lower()
    if any(w in topic_l for w in ("terrif", "scary", "haunt", "dark", "horror", "ghost", "creepy", "mystery", "curse")):
        def_mood, def_bpm, def_int = "mysterious, eerie, suspenseful", 76, "3/10"
        def_inst = "Low bowed strings, soft dark ambient pad, distant muted pulse"
    elif any(w in topic_l for w in ("beauty", "beautiful", "korea", "japan", "nature", "island", "paradise", "travel")):
        def_mood, def_bpm, def_int = "warm, serene, wondrous", 86, "2/10"
        def_inst = "Warm acoustic guitar, gentle plucked strings, soft airy pad, delicate chimes"
    elif any(w in topic_l for w in ("history", "ancient", "empire", "civilization", "war", "king", "queen")):
        def_mood, def_bpm, def_int = "cinematic, reflective, noble", 82, "3/10"
        def_inst = "Warm cellos, subtle hand percussion, airy orchestral strings"
    else:
        def_mood, def_bpm, def_int = "curious, adventurous, atmospheric", 90, "3/10"
        def_inst = "Soft marimba, gentle acoustic guitar, warm ambient pad, light rhythmic pulse"

    fallback_prompt = (
        f"{def_mood.capitalize()} instrumental background score tailored to {topic}. "
        f"{def_inst}. {def_bpm} BPM with a gentle steady rhythmic feel. "
        "Warm room reverb, spacious mix, soft dynamics. "
        "Smooth, consistent background bed designed for spoken narration. "
        "Instrumental only, no vocals, no lyrics, no chanting."
    )

    if not isinstance(raw, dict):
        return {
            "mood": def_mood,
            "bpm": def_bpm,
            "intensity": def_int,
            "lyria_prompt": fallback_prompt,
            "negative_prompt": LOCKED_NEGATIVE_PROMPT,
        }

    mood = re.sub(r"\s+", " ", str(raw.get("mood") or def_mood)).strip()[:80] or def_mood
    try:
        bpm = int(round(float(raw.get("bpm", def_bpm))))
    except (TypeError, ValueError):
        bpm = def_bpm
    bpm = max(60, min(120, bpm))

    int_match = re.search(r"(\d+)", str(raw.get("intensity") or def_int))
    int_val = max(1, min(5, int(int_match.group(1)) if int_match else 2))
    intensity = f"{int_val}/10"

    prompt = re.sub(r"\s+", " ", str(raw.get("lyria_prompt") or "")).strip() or fallback_prompt
    mandatory_tail = (
        "Smooth, consistent background bed designed for spoken narration. "
        "Instrumental only, no vocals, no lyrics, no chanting."
    )
    if "no vocals" not in prompt.lower():
        prompt = f"{prompt.rstrip('. ')}. {mandatory_tail}"

    return {
        "mood": mood,
        "bpm": bpm,
        "intensity": intensity,
        "lyria_prompt": prompt[:900],
        "negative_prompt": LOCKED_NEGATIVE_PROMPT,
    }


def _normalize_single_beat(
    raw_beat: dict[str, Any],
    idx: int,
    topic: str,
    chapter_map: dict[int, dict[str, Any]],
    outline_map: dict[int, dict[str, Any]] | None = None,
    is_opening: bool = False,
    is_hook: bool = False,
) -> dict[str, Any] | None:
    narration = str(raw_beat.get("narration") or raw_beat.get("narration_text") or "").strip()
    if is_opening:
        narration = strip_banned_intro(narration)
    narration = scrub_banned_fillers(narration)
    if not narration:
        return None

    ch_num = 0 if is_hook else int(raw_beat.get("chapter_number") or 1)
    ch_meta = chapter_map.get(ch_num, {})
    ol_meta = (outline_map or {}).get(ch_num, {}) if not is_hook else {}
    ch_label = "" if is_hook else str(raw_beat.get("chapter_label") or ch_meta.get("chapter_label") or ol_meta.get("chapter_label") or "").strip()[:18]
    ch_title = (
        "Cold Open"
        if is_hook
        else str(raw_beat.get("chapter_title") or ch_meta.get("chapter_title") or ol_meta.get("chapter_title") or "").strip()[:70]
    )

    proper_name = str(
        raw_beat.get("proper_name")
        or ch_meta.get("proper_name")
        or ol_meta.get("proper_name")
        or ""
    ).strip()[:90]
    country_or_region = str(
        raw_beat.get("country_or_region")
        or ch_meta.get("country_or_region")
        or ol_meta.get("country_or_region")
        or ""
    ).strip()[:80]
    coordinates_or_context = str(
        raw_beat.get("coordinates_or_context")
        or ch_meta.get("coordinates_or_context")
        or ol_meta.get("coordinates_or_context")
        or ""
    ).strip()[:120]

    if not is_hook and ch_num not in chapter_map and (ch_label or ch_title):
        chapter_map[ch_num] = {
            "chapter_number": ch_num,
            "chapter_label": ch_label or f"CH {ch_num}",
            "chapter_title": ch_title or proper_name or f"Chapter {ch_num}",
            "proper_name": proper_name,
            "country_or_region": country_or_region,
            "coordinates_or_context": coordinates_or_context,
            "open_loop_bridge": "",
        }

    # Combine concrete geographic search queries from beat + locked outline
    merged_queries: list[str] = []
    for candidate_list in (raw_beat.get("search_queries"), ol_meta.get("search_queries")):
        if isinstance(candidate_list, list):
            for q_item in candidate_list:
                qs = re.sub(r"\s+", " ", str(q_item or "").strip())[:90]
                if qs and qs.lower() not in {x.lower() for x in merged_queries}:
                    merged_queries.append(qs)

    fallback_kw = clean_query(
        raw_beat.get("visual_keyword") or proper_name or topic,
        max_words=5,
        fallback="scenic landscape",
    )
    exact_q = clean_query(
        raw_beat.get("exact_query") or (merged_queries[0] if merged_queries else fallback_kw),
        max_words=7,
        fallback=fallback_kw,
    )
    broad_q = clean_query(
        raw_beat.get("broad_query") or (f"{proper_name} {country_or_region}".strip() if proper_name else exact_q),
        max_words=5,
        fallback=fallback_kw,
    )
    if exact_q and exact_q.lower() not in {x.lower() for x in merged_queries}:
        merged_queries.insert(0, exact_q)
    if proper_name and not any(proper_name.lower() in x.lower() for x in merged_queries):
        merged_queries.insert(0, f"{proper_name} {country_or_region}".strip())
    merged_queries = merged_queries[:4]

    align_note = scrub_banned_fillers(
        str(raw_beat.get("visual_alignment_note") or f"Visual directly matches spoken subject: {exact_q}.")
    )[:180]
    interrupt = normalize_pattern_interrupt(raw_beat.get("pattern_interrupt"))
    sfx_tag = normalize_sfx_tag(raw_beat.get("sfx_tag"))

    camera_motion = "zoom_in" if interrupt == "cut_to_close_up" else ALLOWED_MOTIONS[(idx - 1) % len(ALLOWED_MOTIONS)]
    transition = (
        "cut"
        if interrupt in ("cut_to_close_up", "hard_cut", "brief_silence_before_reveal")
        else ALLOWED_TRANSITIONS[(idx - 1) % len(ALLOWED_TRANSITIONS)]
    )

    raw_mode = str(raw_beat.get("visual_mode") or "").strip().lower()
    if raw_mode in ("video_preferred", "photo_motion"):
        visual_mode = raw_mode
    elif "photo" in raw_mode or "still" in raw_mode or "landmark" in align_note.lower() or proper_name:
        visual_mode = "photo_motion"
    else:
        visual_mode = "photo_motion" if idx % 4 == 0 else "video_preferred"

    raw_visual_source = str(raw_beat.get("visual_source") or "stock").strip().lower()
    ai_prompt = scrub_banned_fillers(str(raw_beat.get("ai_prompt") or raw_beat.get("visual_prompt") or "").strip())[:420]
    visual_source = "ai" if (raw_visual_source == "ai" and ai_prompt) else "stock"

    def _clean_list(val: Any, limit: int = 12) -> list[str]:
        out: list[str] = []
        if isinstance(val, list):
            for x in val:
                xs = re.sub(r"\s+", " ", str(x or "").strip().lower())
                if xs and xs not in out:
                    out.append(xs[:40])
        return out[:limit]

    raw_stock_qs = raw_beat.get("stock_queries") if isinstance(raw_beat.get("stock_queries"), list) else []
    stock_queries: list[str] = []
    for q in raw_stock_qs:
        words = [w for w in re.findall(r"[A-Za-z0-9'-]+", str(q or "")) if w.lower() not in FORBIDDEN_QUERY_WORDS]
        cleaned = " ".join(words[:4]).strip()
        if cleaned and cleaned.lower() not in {x.lower() for x in stock_queries}:
            stock_queries.append(cleaned)
    stock_queries = stock_queries[:3]

    must_include_any = _clean_list(raw_beat.get("must_include_any"), limit=8)
    reject_if_any = _clean_list(raw_beat.get("reject_if_any"), limit=12)

    if visual_source == "ai":
        stock_queries = []
        must_include_any = []
        reject_if_any = []
    else:
        ai_prompt = ""
        if not reject_if_any:
            reject_if_any = list(DEFAULT_REJECT_IF_ANY)
        # Keep stock_queries & search_queries aligned so render_video uses literal filmable queries
        for sq in stock_queries:
            if sq.lower() not in {x.lower() for x in merged_queries}:
                merged_queries.append(sq)
        merged_queries = merged_queries[:6]

    scene_mood = normalize_mood(raw_beat.get("mood"), context_text=f"{narration} {ch_title} {proper_name}")

    return {
        "beat_number": idx,
        "scene_number": idx,
        "chapter_number": ch_num,
        "chapter_label": ch_label,
        "chapter_title": ch_title,
        "proper_name": proper_name,
        "country_or_region": country_or_region,
        "coordinates_or_context": coordinates_or_context,
        "narration": narration,
        "visual_source": visual_source,
        "stock_queries": stock_queries,
        "must_include_any": must_include_any,
        "reject_if_any": reject_if_any,
        "ai_prompt": ai_prompt,
        "visual_prompt": ai_prompt,
        "exact_query": exact_q,
        "broad_query": broad_q,
        "search_queries": merged_queries,
        "visual_mode": visual_mode,
        "visual_alignment_note": align_note,
        "pattern_interrupt": interrupt,
        "sfx_tag": sfx_tag,
        "mood": scene_mood,
        "camera_motion": camera_motion,
        "transition": transition,
    }


def _enforce_interrupt_cadence(beats: list[dict[str, Any]]) -> None:
    """Guarantee a pattern_interrupt cue at least every 4 beats for retention pacing."""
    since_last = 0
    fallback_cycle = ("cut_to_close_up", "onscreen_stat_callout", "brief_silence_before_reveal")
    cycle_idx = 0
    for idx, beat in enumerate(beats):
        if beat["pattern_interrupt"] != "none":
            since_last = 0
            continue
        since_last += 1
        if since_last >= 4:
            cue = fallback_cycle[cycle_idx % len(fallback_cycle)]
            cycle_idx += 1
            beat["pattern_interrupt"] = cue
            if cue == "cut_to_close_up":
                beat["camera_motion"] = "zoom_in"
                beat["transition"] = "cut"
            elif cue == "brief_silence_before_reveal":
                beat["transition"] = "cut"
            since_last = 0


def normalize_script(
    raw: dict[str, Any],
    topic: str,
    outline: list[dict[str, Any]] | None = None,
    expected_count: int | None = None,
) -> dict[str, Any]:
    title = scrub_banned_fillers(str(raw.get("title") or raw.get("video_title") or topic).strip())
    if len(title) > 65:
        title = title[:65].rsplit(" ", 1)[0].rstrip(" ,:-")
    if not title:
        title = topic[:65]

    outline_list = outline if isinstance(outline, list) else []
    outline_map: dict[int, dict[str, Any]] = {
        int(entry.get("id") or idx): entry for idx, entry in enumerate(outline_list, start=1)
    }

    chapter_map: dict[int, dict[str, Any]] = {}
    if isinstance(raw.get("chapters"), list):
        for idx, ch in enumerate(raw["chapters"], start=1):
            if not isinstance(ch, dict):
                continue
            ch_num = int(ch.get("chapter_number") or idx)
            ol_meta = outline_map.get(ch_num, {})
            chapter_map[ch_num] = {
                "chapter_number": ch_num,
                "chapter_label": str(ch.get("chapter_label") or ol_meta.get("chapter_label") or f"CH {ch_num}").strip()[:18],
                "chapter_title": scrub_banned_fillers(
                    str(ch.get("chapter_title") or ol_meta.get("chapter_title") or ol_meta.get("proper_name") or f"Chapter {ch_num}").strip()
                )[:70],
                "proper_name": str(ch.get("proper_name") or ol_meta.get("proper_name") or "").strip()[:90],
                "country_or_region": str(ch.get("country_or_region") or ol_meta.get("country_or_region") or "").strip()[:80],
                "coordinates_or_context": str(
                    ch.get("coordinates_or_context") or ol_meta.get("coordinates_or_context") or ""
                ).strip()[:120],
                "open_loop_bridge": scrub_banned_fillers(str(ch.get("open_loop_bridge") or "").strip())[:180],
            }

    # Parse hook_beats (new schema) or synthesize from `hook`
    raw_hook_beats = [b for b in (raw.get("hook_beats") or []) if isinstance(b, dict)]
    hook_beats: list[dict[str, Any]] = []
    for hb_idx, hb in enumerate(raw_hook_beats, start=1):
        norm = _normalize_single_beat(
            hb,
            idx=hb_idx,
            topic=topic,
            chapter_map=chapter_map,
            outline_map=outline_map,
            is_opening=(hb_idx == 1),
            is_hook=True,
        )
        if norm:
            hook_beats.append(norm)

    # Parse body beats (`beats`, fallback to `scenes`, or legacy `chapters[].scenes[]`)
    raw_body: list[dict[str, Any]] = []
    if isinstance(raw.get("beats"), list) and raw["beats"]:
        raw_body = [b for b in raw["beats"] if isinstance(b, dict)]
    elif isinstance(raw.get("scenes"), list) and raw["scenes"]:
        raw_body = [s for s in raw["scenes"] if isinstance(s, dict)]
    elif isinstance(raw.get("chapters"), list):
        for ci, ch in enumerate(raw["chapters"], start=1):
            if not isinstance(ch, dict):
                continue
            ch_label = str(ch.get("chapter_label") or f"CH {ci}").strip()
            ch_title = str(ch.get("chapter_title") or f"Chapter {ci}").strip()
            for sc in ch.get("beats") or ch.get("scenes") or []:
                if isinstance(sc, dict):
                    merged = dict(sc)
                    merged.setdefault("chapter_number", ch.get("chapter_number", ci))
                    merged.setdefault("chapter_label", ch_label)
                    merged.setdefault("chapter_title", ch_title)
                    raw_body.append(merged)

    if not raw_body and not hook_beats:
        raise ValueError("Gemini output did not contain any valid beats or scenes.")

    normalized_beats: list[dict[str, Any]] = []
    for idx, rb in enumerate(raw_body, start=1):
        norm = _normalize_single_beat(
            rb,
            idx=len(normalized_beats) + 1,
            topic=topic,
            chapter_map=chapter_map,
            outline_map=outline_map,
            is_opening=(not hook_beats and idx == 1),
            is_hook=False,
        )
        if norm:
            normalized_beats.append(norm)

    if not hook_beats and normalized_beats:
        hook_beats = [dict(normalized_beats[0], chapter_number=0, chapter_label="", chapter_title="Cold Open")]
    elif hook_beats:
        first_body_text = normalized_beats[0]["narration"].lower() if normalized_beats else ""
        first_hook_text = hook_beats[0]["narration"].lower()
        if first_body_text and first_body_text == first_hook_text:
            hook_texts = {b["narration"].lower() for b in hook_beats}
            normalized_beats = [b for b in normalized_beats if b["narration"].lower() not in hook_texts]

    _enforce_interrupt_cadence(normalized_beats)

    total_count = len(hook_beats) + len(normalized_beats)
    if total_count < 5:
        raise ValueError(f"Expected at least 5 usable beats, received {total_count}.")

    # Sanitize every chapter title against its actual section narration & proper_name
    ch_texts: dict[int, list[str]] = {}
    for b in normalized_beats:
        ch_texts.setdefault(int(b.get("chapter_number") or 1), []).append(str(b.get("narration") or ""))
    for ch_num, ch_obj in chapter_map.items():
        if ch_num < 1:
            continue
        sanitized = sanitize_chapter_title(
            ch_obj.get("chapter_title") or "",
            ch_obj.get("proper_name") or "",
            " ".join(ch_texts.get(ch_num, [])),
        )
        ch_obj["chapter_title"] = sanitized
    for b in normalized_beats:
        ch_num = int(b.get("chapter_number") or 1)
        if ch_num in chapter_map:
            b["chapter_title"] = chapter_map[ch_num]["chapter_title"]

    # Enforce strict hybrid 70/30 guardrail: max 6 "ai" scenes per video; set chapter_boom on chapter openings
    ai_seen = 0
    seen_ch_sfx: set[int] = set()
    for beat in [*hook_beats, *normalized_beats]:
        if beat.get("visual_source") == "ai":
            if ai_seen >= MAX_AI_SCENES_PER_VIDEO:
                beat["visual_source"] = "stock"
                beat["ai_prompt"] = ""
                beat["visual_prompt"] = ""
                if not beat.get("stock_queries"):
                    fb_q = clean_query(beat.get("exact_query") or beat.get("broad_query") or "landscape aerial", max_words=4, fallback="landscape aerial")
                    beat["stock_queries"] = [fb_q]
                if not beat.get("reject_if_any"):
                    beat["reject_if_any"] = list(DEFAULT_REJECT_IF_ANY)
            else:
                ai_seen += 1
        ch_n = int(beat.get("chapter_number") or 0)
        if ch_n >= 1 and ch_n not in seen_ch_sfx:
            seen_ch_sfx.add(ch_n)
            beat["sfx_tag"] = "chapter_boom"
        elif beat.get("sfx_tag") == "chapter_boom":
            beat["sfx_tag"] = "none"

    # Build combined render-ready sequence (`scenes`) starting with hook_beats then body beats
    combined_scenes: list[dict[str, Any]] = []
    for seq_idx, beat in enumerate([*hook_beats, *normalized_beats], start=1):
        item = dict(beat)
        item["beat_number"] = seq_idx
        item["scene_number"] = seq_idx
        combined_scenes.append(item)

    hook = " ".join(hb["narration"] for hb in hook_beats[:3]).strip()
    if not hook:
        hook = strip_banned_intro(scrub_banned_fillers(str(raw.get("hook") or "")))

    chapters = [chapter_map[k] for k in sorted(chapter_map.keys()) if k >= 1]
    if not chapters:
        chapters = [{"chapter_number": 1, "chapter_label": "", "chapter_title": title, "open_loop_bridge": ""}]

    topic_context = f"{title} {topic} {' '.join(str(b.get('narration') or '') for b in normalized_beats[:8])}"
    primary_mood = normalize_mood(raw.get("mood") or raw.get("music_mood"), context_text=topic_context)
    for beat in combined_scenes:
        if not beat.get("mood"):
            beat["mood"] = primary_mood

    description = scrub_banned_fillers(str(raw.get("youtube_description") or "").strip())
    if not description:
        description = f"{hook}\n\nWatch {title} until the final twist."

    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()][:20]

    return {
        "title": title,
        "video_title": title,  # backward compatibility
        "mood": primary_mood,
        "music_mood": primary_mood,  # backward compatibility
        "expected_count": expected_count,
        "outline": outline_list,
        "hook": hook,
        "hook_beats": hook_beats,
        "youtube_description": description,
        "tags": tags,
        "chapters": chapters,
        "beats": normalized_beats,
        "scenes": combined_scenes,  # render_video.py backward compatibility (hook_beats + beats)
    }


def load_past_titles(history_path: Path) -> list[str]:
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(item).strip() for item in data if str(item).strip()]
    except Exception:
        return []
    return []


def save_past_title(history_path: Path, title: str) -> None:
    titles = load_past_titles(history_path)
    if title not in titles:
        titles.append(title)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text(json.dumps(titles, indent=2, ensure_ascii=False), encoding="utf-8")


def _is_transient_gemini_error(err_s: str) -> bool:
    upper = err_s.upper()
    return (
        "503" in err_s
        or "429" in err_s
        or "500" in err_s
        or "UNAVAILABLE" in upper
        or "RESOURCE_EXHAUSTED" in upper
        or "OVERLOADED" in upper
        or "DEADLINE_EXCEEDED" in upper
        or "TIMEOUT" in upper
    )


def generate_content_with_fallback(
    client: genai.Client,
    contents: str,
    primary_model: str,
    fallback_model: str = FALLBACK_MODEL,
    system_instruction: str = SYSTEM_INSTRUCTION,
    max_output_tokens: int = 16384,
) -> str:
    env_fallbacks = [
        m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()
    ]
    models: list[str] = []
    for m in (
        os.getenv("GEMINI_MODEL", "").strip(),
        primary_model,
        fallback_model,
        *env_fallbacks,
        *FALLBACK_MODELS,
    ):
        if m and m not in models:
            models.append(m)

    unavailable_models: set[str] = set()
    last_err: Exception | None = None
    saw_transient = False

    # Up to 2 full sweeps across all candidate models so brief 503 demand spikes recover cleanly
    for round_idx in range(1, 3):
        if round_idx > 1:
            if not saw_transient:
                break
            cooldown_s = 25 + random.uniform(0.0, 10.0)
            print(
                f"All Gemini models transiently busy (503/429); cooling down {cooldown_s:.0f}s before round {round_idx}/2...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(cooldown_s)
            saw_transient = False

        for model in models:
            if model in unavailable_models:
                continue
            for attempt in range(1, 4):
                try:
                    resp = client.models.generate_content(
                        model=model,
                        contents=contents,
                        config=types.GenerateContentConfig(
                            system_instruction=system_instruction,
                            response_mime_type="application/json",
                            max_output_tokens=max_output_tokens,
                        ),
                    )
                    candidates = getattr(resp, "candidates", None) or []
                    if candidates:
                        finish_reason = str(getattr(candidates[0], "finish_reason", "") or "")
                        if "MAX_TOKENS" in finish_reason.upper():
                            print(
                                f"Warning: Gemini '{model}' hit MAX_TOKENS (attempt {attempt}); output may be truncated.",
                                file=sys.stderr,
                            )
                    text = (resp.text or "").strip()
                    if text:
                        return text
                except Exception as exc:
                    last_err = exc
                    err_s = str(exc)
                    if "404" in err_s or "NOT_FOUND" in err_s.upper():
                        print(f"Model '{model}' unavailable (404); skipping for rest of call...", file=sys.stderr)
                        unavailable_models.add(model)
                        break
                    if _is_transient_gemini_error(err_s):
                        saw_transient = True
                        if attempt < 3:
                            wait_s = (6 * (2 ** (attempt - 1))) + random.uniform(0.5, 3.0)
                            print(
                                f"Gemini '{model}' transient error (round {round_idx}, attempt {attempt}/3); "
                                f"retrying in {wait_s:.1f}s...",
                                file=sys.stderr,
                                flush=True,
                            )
                            time.sleep(wait_s)
                            continue
                        print(
                            f"Gemini '{model}' still busy after 3 attempts; trying next fallback model...",
                            file=sys.stderr,
                            flush=True,
                        )
                        break
                    print(f"Gemini '{model}' error ({err_s[:160]}); trying next fallback...", file=sys.stderr)
                    break

    raise RuntimeError(f"All Gemini models failed: {last_err}")


def generate_outline(
    client: genai.Client,
    topic_or_niche: str,
    expected_count: int | None,
    primary_model: str,
    past_titles_list: str,
) -> list[dict[str, Any]]:
    """Stage 1: Lock a strict entity outline JSON BEFORE writing any narration."""
    target_n = expected_count if expected_count is not None else 5
    base_prompt = (
        f"Topic / Niche: {topic_or_niche}\n"
        f"Create a locked outline with EXACTLY {target_n} distinct, real-world named entries "
        "(id, proper_name, country_or_region, coordinates_or_context, search_queries [2-3 concrete geographic queries], "
        "target_words [160-220], chapter_label, chapter_title, core_hazard_or_subject).\n"
        "Every entry must be a real verifiable place/entity with exact proper name and coordinates.\n"
        f"Do NOT repeat topics overlapping these past titles:\n{past_titles_list}\n"
        "Return ONLY the valid JSON object."
    )
    repair_note = ""
    last_errors: list[str] = []
    for attempt in range(1, 4):
        prompt = base_prompt if not repair_note else f"{base_prompt}\n\nFIX THESE PREVIOUS OUTLINE ERRORS:\n{repair_note}"
        raw_text = generate_content_with_fallback(
            client,
            prompt,
            primary_model=primary_model,
            system_instruction=OUTLINE_SYSTEM_INSTRUCTION,
            max_output_tokens=8192,
        )
        try:
            parsed = parse_json_lenient(raw_text)
        except json.JSONDecodeError as exc:
            last_errors = [f"JSON parse error: {exc}"]
            repair_note = "- Return strictly valid, complete JSON with double-quoted strings and NO trailing commas."
            print(f"Stage 1 outline JSON parse failed (attempt {attempt}/3): {exc}", file=sys.stderr)
            continue
        raw_items = parsed.get("outline") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        outline = normalize_outline_entries(raw_items, expected_count=expected_count or target_n)
        errors = validate_outline(outline, expected_count=expected_count or target_n)
        if not errors:
            print(
                f"Stage 1 outline locked ({len(outline)} entries): "
                + ", ".join(e["proper_name"] for e in outline),
                flush=True,
            )
            return outline
        last_errors = errors
        repair_note = "\n".join(f"- {err}" for err in errors)
        print(f"Stage 1 outline validation failed (attempt {attempt}/3): {errors}", file=sys.stderr)
    raise ValueError(f"Failed to produce a valid entity-locked outline after 3 attempts: {last_errors}")


CHAPTER_SYSTEM_INSTRUCTION = """You are the Head Scriptwriter and Visual Director writing ONE compact documentary chapter JSON object (solemn late-night BBC/NatGeo mystery tone).
Output strictly valid JSON ONLY (no markdown fences, no trailing commas, no commentary):
{
  "open_loop_bridge": "Short teasing transition line to the next chapter.",
  "beats": [
    {
      "narration": "Short punchy spoken line (1-2 sentences) naming the exact proper_name explicitly.",
      "visual_source": "stock",
      "stock_queries": ["antarctica glacier ice", "frozen valley mist", "polar cliff aerial"],
      "must_include_any": ["glacier", "ice", "antarctica"],
      "reject_if_any": ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay", "cartoon"],
      "ai_prompt": "",
      "sfx_tag": "chapter_boom",
      "mood": "mysterious"
    }
  ]
}"""

META_SYSTEM_INSTRUCTION = """You are the Head Scriptwriter and Visual Director for a solemn mystery documentary channel.
Output strictly valid JSON ONLY (no markdown fences, no trailing commas, no commentary):
{
  "title": "Calm curiosity-driven documentary title (max 65 chars)",
  "mood": "mysterious",
  "youtube_description": "2-sentence curiosity-driven summary with relevant hashtags",
  "tags": ["documentary", "mystery", "history"],
  "hook_beats": [
    {
      "narration": "Short punchy cold-open sentence confirming the title promise.",
      "visual_source": "stock",
      "stock_queries": ["dark ocean waves", "misty coastline aerial", "foggy cliff night"],
      "must_include_any": ["ocean", "waves", "coast", "fog"],
      "reject_if_any": ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay", "cartoon"],
      "ai_prompt": "",
      "sfx_tag": "none",
      "mood": "mysterious"
    }
  ]
}"""


def _generate_script_by_chapter(
    client: genai.Client,
    topic_or_niche: str,
    outline: list[dict[str, Any]],
    primary_model: str,
    past_titles_list: str,
) -> dict[str, Any]:
    """Resilient fallback: generate metadata + each chapter independently as small JSON payloads
    so Gemini never truncates mid-document even for long listicles."""
    print("Falling back to chapter-by-chapter JSON generation to prevent truncation...", flush=True)
    meta_prompt = (
        f"Topic: {topic_or_niche}\n"
        f"Locked entries: {', '.join(e['proper_name'] for e in outline)}\n"
        "Generate ONLY the title (<=65 chars), youtube_description, tags, and 2-3 punchy hook_beats "
        "(each with narration, exact_query, broad_query, pattern_interrupt, sfx_tag). "
        "NEVER use 'this Brazilian rock', 'a Scottish island', 'the island', 'this island', or 'that place'.\n"
        f"Do NOT repeat past titles:\n{past_titles_list}\n"
        "Return valid JSON ONLY."
    )
    meta_raw = generate_content_with_fallback(
        client,
        meta_prompt,
        primary_model=primary_model,
        system_instruction=META_SYSTEM_INSTRUCTION,
        max_output_tokens=4096,
    )
    try:
        meta = parse_json_lenient(meta_raw) if meta_raw else {}
    except json.JSONDecodeError as exc:
        print(f"  Metadata JSON parse failed ({exc}); using safe defaults.", file=sys.stderr)
        meta = {}
    if not isinstance(meta, dict):
        meta = {}

    chapters: list[dict[str, Any]] = []
    all_beats: list[dict[str, Any]] = []
    for idx, entry in enumerate(outline):
        eid = int(entry.get("id") or idx + 1)
        pname = entry["proper_name"]
        region = entry["country_or_region"]
        next_hint = outline[idx + 1]["proper_name"] if idx + 1 < len(outline) else "the final payoff"
        target_w = int(entry.get("target_words") or 180)
        ch_prompt = (
            f"Write Chapter {eid} ({entry['chapter_label']}) for documentary '{topic_or_niche}'.\n"
            f"Entity: {pname} ({region}, {entry['coordinates_or_context']}).\n"
            f"Core factual subject: {entry.get('core_hazard_or_subject') or pname}.\n"
            f"Target: {target_w} spoken words across 12-15 short punchy beats (8-15 words each).\n"
            f"STRICT: Mention '{pname}' explicitly multiple times. "
            "NEVER write 'this Brazilian rock', 'a Scottish island', 'the island', 'this island', 'that island', or 'that place'.\n"
            f"End with an open_loop_bridge teasing {next_hint}.\n"
            "Return valid JSON ONLY."
        )
        ch_obj: dict[str, Any] = {}
        for ch_attempt in range(1, 3):
            raw_ch = generate_content_with_fallback(
                client,
                ch_prompt,
                primary_model=primary_model,
                system_instruction=CHAPTER_SYSTEM_INSTRUCTION,
                max_output_tokens=4096,
            )
            try:
                parsed_ch = parse_json_lenient(raw_ch)
                if isinstance(parsed_ch, dict) and isinstance(parsed_ch.get("beats"), list) and parsed_ch["beats"]:
                    ch_obj = parsed_ch
                    break
            except json.JSONDecodeError as exc:
                print(f"  Chapter {eid} JSON parse failed (attempt {ch_attempt}/2): {exc}", file=sys.stderr)
        if not ch_obj:
            raise ValueError(f"Failed to generate valid JSON for chapter {eid} ('{pname}').")

        chapters.append({
            "chapter_number": eid,
            "chapter_label": entry["chapter_label"],
            "chapter_title": entry["chapter_title"],
            "proper_name": pname,
            "country_or_region": region,
            "coordinates_or_context": entry["coordinates_or_context"],
            "open_loop_bridge": str(ch_obj.get("open_loop_bridge") or ""),
        })
        for b_idx, beat in enumerate(ch_obj["beats"]):
            if not isinstance(beat, dict):
                continue
            item = dict(beat)
            item["chapter_number"] = eid
            if b_idx == 0:
                item.setdefault("pattern_interrupt", "chapter_card")
            all_beats.append(item)

    hook_beats = meta.get("hook_beats") if isinstance(meta.get("hook_beats"), list) else []
    if not hook_beats and all_beats:
        hook_beats = [dict(all_beats[0], pattern_interrupt="cut_to_close_up", sfx_tag="boom")]

    return {
        "title": str(meta.get("title") or topic_or_niche)[:65],
        "youtube_description": str(meta.get("youtube_description") or f"Exploring {topic_or_niche}."),
        "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else ["documentary", "mystery", "history"],
        "hook_beats": hook_beats,
        "chapters": chapters,
        "beats": all_beats,
    }


# ---------------------------------------------------------------------------
# Stage 3: Documentary Copy Editor Pass (for edge-tts)
# ---------------------------------------------------------------------------

COPY_EDITOR_SYSTEM_INSTRUCTION = """You are a documentary copy editor preparing a script for text-to-speech (edge-tts).

Review the JSON narration below and fix:
1. Spelling and exact proper nouns (places, people, scientific terms). Never invent or swap words.
2. Awkward phrases or typos so every sentence reads smoothly out loud.
3. Add phonetic spacing or hyphens ONLY if a foreign proper noun is commonly mispronounced by TTS.
4. Keep the exact same JSON structure, chapter count, and word count.

Return ONLY valid JSON. No markdown fences, no commentary."""


def _count_words(items: list[dict[str, Any]]) -> int:
    return sum(len(str(b.get("narration") or "").split()) for b in items)


def copy_edit_script_for_tts(
    client: genai.Client,
    script: dict[str, Any],
    primary_model: str,
) -> dict[str, Any]:
    """Stage 3: Polish narration for edge-tts pronunciation & flow while preserving structure and word count."""
    hook_beats = list(script.get("hook_beats") or [])
    chapters = list(script.get("chapters") or [])
    body_beats = list(script.get("beats") or [])
    if not body_beats and not hook_beats:
        return script

    compact_payload = {
        "title": script.get("title") or "",
        "hook_beats": [
            {"beat_number": i + 1, "narration": str(b.get("narration") or "")}
            for i, b in enumerate(hook_beats)
        ],
        "chapters": [
            {
                "chapter_number": int(c.get("chapter_number") or i + 1),
                "chapter_title": str(c.get("chapter_title") or ""),
                "open_loop_bridge": str(c.get("open_loop_bridge") or ""),
            }
            for i, c in enumerate(chapters)
        ],
        "beats": [
            {
                "beat_number": i + 1,
                "chapter_number": int(b.get("chapter_number") or 1),
                "narration": str(b.get("narration") or ""),
            }
            for i, b in enumerate(body_beats)
        ],
    }

    prompt = (
        "You are a documentary copy editor preparing a script for text-to-speech (edge-tts).\n\n"
        "Review the JSON narration below and fix:\n"
        "1. Spelling and exact proper nouns (places, people, scientific terms). Never invent or swap words.\n"
        "2. Awkward phrases or typos so every sentence reads smoothly out loud.\n"
        "3. Add phonetic spacing or hyphens ONLY if a foreign proper noun is commonly mispronounced by TTS.\n"
        "4. Keep the exact same JSON structure, chapter count, and word count.\n\n"
        "Return ONLY valid JSON. No markdown fences, no commentary.\n\n"
        f"Input JSON:\n{json.dumps(compact_payload, indent=2, ensure_ascii=False)}"
    )

    try:
        raw_text = generate_content_with_fallback(
            client,
            prompt,
            primary_model=primary_model,
            system_instruction=COPY_EDITOR_SYSTEM_INSTRUCTION,
            max_output_tokens=16384,
        )
        edited = parse_json_lenient(raw_text)
    except Exception as exc:
        print(f"Stage 3 copy-editor skipped due to error ({exc}); keeping Stage 2 script.", file=sys.stderr, flush=True)
        return script

    if not isinstance(edited, dict):
        print("Stage 3 copy-editor returned non-object JSON; keeping Stage 2 script.", file=sys.stderr, flush=True)
        return script

    ed_hooks = edited.get("hook_beats")
    ed_chapters = edited.get("chapters")
    ed_beats = edited.get("beats")
    if (
        not isinstance(ed_hooks, list)
        or not isinstance(ed_chapters, list)
        or not isinstance(ed_beats, list)
        or len(ed_hooks) != len(hook_beats)
        or len(ed_chapters) != len(chapters)
        or len(ed_beats) != len(body_beats)
    ):
        print(
            "Stage 3 copy-editor changed structure/counts; keeping Stage 2 script to preserve entity lock.",
            file=sys.stderr,
            flush=True,
        )
        return script

    orig_words = _count_words(hook_beats) + _count_words(body_beats)
    new_words = _count_words(ed_hooks) + _count_words(ed_beats)
    if orig_words > 0 and not (0.80 <= (new_words / orig_words) <= 1.20):
        print(
            f"Stage 3 copy-editor drifted word count ({orig_words} -> {new_words}); keeping Stage 2 script.",
            file=sys.stderr,
            flush=True,
        )
        return script

    updated = dict(script)
    new_hooks: list[dict[str, Any]] = []
    for orig, ed in zip(hook_beats, ed_hooks):
        item = dict(orig)
        ed_nar = str(ed.get("narration") or "").strip() if isinstance(ed, dict) else ""
        if ed_nar:
            item["narration"] = ed_nar
        new_hooks.append(item)

    new_chapters: list[dict[str, Any]] = []
    for orig, ed in zip(chapters, ed_chapters):
        item = dict(orig)
        if isinstance(ed, dict):
            ed_title = str(ed.get("chapter_title") or "").strip()
            ed_bridge = str(ed.get("open_loop_bridge") or "").strip()
            if ed_title:
                item["chapter_title"] = ed_title[:70]
            if ed_bridge:
                item["open_loop_bridge"] = ed_bridge[:180]
        new_chapters.append(item)

    new_body: list[dict[str, Any]] = []
    for orig, ed in zip(body_beats, ed_beats):
        item = dict(orig)
        ed_nar = str(ed.get("narration") or "").strip() if isinstance(ed, dict) else ""
        if ed_nar:
            item["narration"] = ed_nar
        new_body.append(item)

    # Re-build combined render timeline (`scenes`) keeping exact numbering
    new_scenes: list[dict[str, Any]] = []
    for seq_idx, beat in enumerate([*new_hooks, *new_body], start=1):
        item = dict(beat)
        item["beat_number"] = seq_idx
        item["scene_number"] = seq_idx
        new_scenes.append(item)

    updated["hook_beats"] = new_hooks
    updated["chapters"] = new_chapters
    updated["beats"] = new_body
    updated["scenes"] = new_scenes
    updated["hook"] = " ".join(hb["narration"] for hb in new_hooks[:3]).strip() or script.get("hook", "")
    updated["tts_copy_edited"] = True
    print(f"Stage 3 TTS copy-edit passed ({orig_words} -> {new_words} words, {len(new_chapters)} chapters).", flush=True)
    return updated


# ---------------------------------------------------------------------------
# Stage 4: Literal Stock Footage Query Planner (Pixabay / Pexels guards)
# ---------------------------------------------------------------------------

STOCK_QUERY_SYSTEM_INSTRUCTION = """You are a video editor choosing stock footage queries for documentary scenes.
Rules:
- For every scene narration, generate 3 short, literal search queries (2-4 words each) for Pixabay/Pexels.
- Use ONLY concrete, filmable nouns (e.g., "antarctica glacier ice", "deep ocean waves", "volcanic crater lake").
- NEVER use abstract metaphors or words that trigger wrong stock (avoid "blood", "fall", "red", "apple", "fruit", "cells").
- Include `must_include_any` (literal concrete visual keywords expected in matching clips/photos) and `reject_if_any` (negative keywords that catch wrong stock, e.g. ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay"]).
Return ONLY valid JSON with no markdown fences and no commentary."""

FORBIDDEN_QUERY_WORDS: frozenset[str] = frozenset({"blood", "fall", "red", "apple", "fruit", "cells"})
STOCK_QUERY_BATCH_SIZE = 12


def _normalize_query_plan(raw_plan: Any, fallback_exact: str = "", fallback_broad: str = "") -> dict[str, Any]:
    plan = raw_plan if isinstance(raw_plan, dict) else {}
    queries: list[str] = []
    for q in (plan.get("queries") if isinstance(plan.get("queries"), list) else []):
        words = re.findall(r"[A-Za-z0-9'-]+", str(q or ""))
        filtered = [w for w in words if w.lower() not in FORBIDDEN_QUERY_WORDS]
        if not filtered:
            continue
        cleaned = " ".join(filtered[:4]).strip()
        if cleaned and cleaned.lower() not in {x.lower() for x in queries}:
            queries.append(cleaned)
    for fb in (fallback_exact, fallback_broad):
        if len(queries) >= 3:
            break
        words = [w for w in re.findall(r"[A-Za-z0-9'-]+", str(fb or "")) if w.lower() not in FORBIDDEN_QUERY_WORDS]
        cleaned = " ".join(words[:4]).strip()
        if cleaned and cleaned.lower() not in {x.lower() for x in queries}:
            queries.append(cleaned)

    def _clean_terms(val: Any, limit: int = 10) -> list[str]:
        out: list[str] = []
        if isinstance(val, list):
            for t in val:
                ts = re.sub(r"\s+", " ", str(t or "").strip().lower())
                if ts and len(ts) >= 2 and ts not in out:
                    out.append(ts[:40])
        return out[:limit]

    must_any = _clean_terms(plan.get("must_include_any"), limit=8)
    reject_any = _clean_terms(plan.get("reject_if_any"), limit=12)
    return {
        "queries": queries[:3],
        "must_include_any": must_any,
        "reject_if_any": reject_any,
    }


def plan_scene_stock_queries(
    client: genai.Client,
    narration: str,
    primary_model: str = PRIMARY_MODEL,
) -> dict[str, Any]:
    """Single-scene literal stock footage query planner using exact documentary video editor rules."""
    prompt = (
        "You are a video editor choosing stock footage queries for a documentary scene.\n"
        f'Scene narration: "{narration}"\n'
        "Rules:\n"
        "- Generate 3 short, literal search queries (2-4 words each) for Pixabay/Pexels.\n"
        '- Use ONLY concrete, filmable nouns (e.g., "antarctica glacier ice", "deep ocean waves", "volcanic crater lake").\n'
        '- NEVER use abstract metaphors or words that trigger wrong stock (avoid "blood", "fall", "red", "apple", "fruit", "cells").\n'
        "- Return a JSON object with:\n"
        '  {"queries": ["query 1", "query 2", "query 3"], '
        '"must_include_any": ["glacier", "ice", "antarctica", "snow"], '
        '"reject_if_any": ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay"]}\n'
        "Return ONLY valid JSON."
    )
    raw_text = generate_content_with_fallback(
        client,
        prompt,
        primary_model=primary_model,
        system_instruction=STOCK_QUERY_SYSTEM_INSTRUCTION,
        max_output_tokens=1024,
    )
    return _normalize_query_plan(parse_json_lenient(raw_text))


def plan_stock_queries_for_script(
    client: genai.Client,
    script: dict[str, Any],
    primary_model: str = PRIMARY_MODEL,
) -> dict[str, Any]:
    """Stage 4: Attach literal filmable queries + must_include_any + reject_if_any to every scene.
    Batches 12 scenes per Gemini call to stay fast and quota-safe inside GitHub Actions.
    """
    scenes = [dict(s) for s in (script.get("scenes") or []) if isinstance(s, dict)]
    if not scenes:
        return script

    # Skip scenes explicitly marked as visual_source="ai" (they use ai_prompt directly, never stock search)
    stock_candidates = [
        s for s in scenes
        if str(s.get("visual_source") or "stock").lower() != "ai"
    ]
    if not stock_candidates:
        return script

    planned_by_idx: dict[int, dict[str, Any]] = {}
    for start in range(0, len(stock_candidates), STOCK_QUERY_BATCH_SIZE):
        batch = stock_candidates[start : start + STOCK_QUERY_BATCH_SIZE]
        items_json = json.dumps(
            [
                {
                    "beat_number": int(s.get("beat_number") or start + i + 1),
                    "narration": str(s.get("narration") or ""),
                }
                for i, s in enumerate(batch)
            ],
            indent=2,
            ensure_ascii=False,
        )
        prompt = (
            "For EACH scene below, choose literal stock footage queries and keyword guards for Pixabay/Pexels.\n"
            "Rules:\n"
            "- Generate 3 short, literal search queries (2-4 words each) per scene.\n"
            '- Use ONLY concrete, filmable nouns (e.g., "antarctica glacier ice", "deep ocean waves", "volcanic crater lake").\n'
            '- NEVER use abstract metaphors or words that trigger wrong stock (avoid "blood", "fall", "red", "apple", "fruit", "cells").\n'
            "- Return a JSON object ONLY:\n"
            '  {"plans": [{"beat_number": 1, "queries": ["q1", "q2", "q3"], '
            '"must_include_any": ["keyword1", "keyword2"], '
            '"reject_if_any": ["fruit", "food", "leaf", "autumn", "blood cell", "medical", "flat-lay"]}]}\n\n'
            f"Scenes:\n{items_json}"
        )
        try:
            raw_text = generate_content_with_fallback(
                client,
                prompt,
                primary_model=primary_model,
                system_instruction=STOCK_QUERY_SYSTEM_INSTRUCTION,
                max_output_tokens=8192,
            )
            parsed = parse_json_lenient(raw_text)
            plans = parsed.get("plans") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            if isinstance(plans, list):
                for p in plans:
                    if not isinstance(p, dict):
                        continue
                    bnum = int(p.get("beat_number") or 0)
                    if bnum > 0:
                        planned_by_idx[bnum] = p
        except Exception as exc:
            print(
                f"Stage 4 batch query planning failed for beats {start + 1}-{start + len(batch)} ({exc}); falling back to existing queries.",
                file=sys.stderr,
                flush=True,
            )

    def _apply_plan(beat: dict[str, Any], seq_num: int) -> dict[str, Any]:
        updated_b = dict(beat)
        raw_p = planned_by_idx.get(seq_num)
        if not raw_p:
            return updated_b
        norm_p = _normalize_query_plan(
            raw_p,
            fallback_exact=str(beat.get("exact_query") or ""),
            fallback_broad=str(beat.get("broad_query") or ""),
        )
        if norm_p["queries"]:
            updated_b["stock_queries"] = norm_p["queries"]
            existing_sq = list(beat.get("search_queries") or []) if isinstance(beat.get("search_queries"), list) else []
            merged_sq: list[str] = []
            # Keep exact entity queries first, then add literal filmable queries for stock search
            for q in [*existing_sq, *norm_p["queries"]]:
                qs = str(q or "").strip()
                if qs and qs.lower() not in {x.lower() for x in merged_sq}:
                    merged_sq.append(qs)
            updated_b["search_queries"] = merged_sq[:6]
            updated_b["exact_query"] = norm_p["queries"][0]
            if len(norm_p["queries"]) > 1:
                updated_b["broad_query"] = norm_p["queries"][1]
        if norm_p["must_include_any"]:
            updated_b["must_include_any"] = norm_p["must_include_any"]
        if norm_p["reject_if_any"]:
            updated_b["reject_if_any"] = norm_p["reject_if_any"]
        return updated_b

    new_scenes = [_apply_plan(s, int(s.get("beat_number") or i + 1)) for i, s in enumerate(scenes)]
    hook_count = len(script.get("hook_beats") or [])
    updated = dict(script)
    updated["scenes"] = new_scenes
    updated["hook_beats"] = new_scenes[:hook_count]
    updated["beats"] = new_scenes[hook_count:]
    applied = sum(1 for b in new_scenes if b.get("stock_queries"))
    print(f"Stage 4 stock query planner enriched {applied}/{len(new_scenes)} beats.", flush=True)
    return updated


def generate_script(
    topic_or_niche: str,
    model: str = PRIMARY_MODEL,
    past_titles: list[str] | None = None,
    target_minutes: int = 10,
) -> dict[str, Any]:
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required.")

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=180_000),
        )
    except Exception:
        client = genai.Client(api_key=api_key)

    titles = past_titles or []
    past_titles_list = (
        "\n".join(f"{idx}. {t}" for idx, t in enumerate(titles[-30:], start=1))
        if titles
        else "None yet."
    )

    expected_count = extract_listicle_count(topic_or_niche)
    outline = generate_outline(
        client=client,
        topic_or_niche=topic_or_niche,
        expected_count=expected_count,
        primary_model=model,
        past_titles_list=past_titles_list,
    )
    outline_total_words = sum(int(e.get("target_words") or 180) for e in outline)
    target_words = max(outline_total_words + 60, max(850, min(1400, target_minutes * 130)))
    target_beats = max(len(outline) * 11, min(75, target_minutes * 9))

    outline_json_str = json.dumps(outline, indent=2, ensure_ascii=False)
    base_prompt = (
        f"Topic / Niche: {topic_or_niche}\n"
        f"LOCKED OUTLINE ({len(outline)} entries — MUST match count exactly and use every `proper_name` explicitly):\n"
        f"{outline_json_str}\n\n"
        f"Target duration: {target_minutes} minutes (~{target_words} spoken words across 2-3 `hook_beats` + ~{target_beats} short 4-7 second `beats`).\n"
        "STRICT RULES:\n"
        f"- Output EXACTLY {len(outline)} entries in `chapters` matching outline ids 1..{len(outline)}.\n"
        "- Each chapter MUST cover its locked `proper_name` with 160-220 spoken words (11-15 punchy beats) — DO NOT truncate or summarize.\n"
        "- Mention the exact `proper_name` inside its own chapter's narration. NEVER write generic placeholders like 'this Brazilian rock', 'a Scottish island', 'the island', 'this island', or 'that place'.\n"
        "- Every chapter title MUST contain or match its `proper_name` and real factual subject (never call an anthrax/sheep site 'radioactive').\n"
        "- Hybrid 70% stock / 30% AI visual scripting: use `visual_source: \"stock\"` for broad filmable scenes (3 literal `stock_queries`, `must_include_any`, `reject_if_any`, empty `ai_prompt`) and reserve `visual_source: \"ai\"` strictly for 3-6 unfilmable key moments (`ai_prompt` with lighting/camera/mood, empty stock arrays).\n"
        "- Audio & mood: pick primary `mood` from [\"mysterious\", \"solemn\", \"eerie_arctic\", \"tense_disaster\"]; set `sfx_tag: \"chapter_boom\"` on the first beat of each new chapter and `\"none\"` elsewhere.\n"
        "- Every chapter must end with a natural open-loop bridge into the next chapter, closing on a calm payoff tied to the hook.\n"
        f"Do NOT repeat or overlap with these previously published titles:\n{past_titles_list}\n"
        "Return ONLY valid, complete JSON with NO markdown fences and NO trailing commas."
    )

    repair_note = ""
    last_validation: dict[str, Any] = {}
    json_parse_failures = 0
    for attempt in range(1, 4):
        if json_parse_failures >= 2:
            parsed = _generate_script_by_chapter(
                client=client,
                topic_or_niche=topic_or_niche,
                outline=outline,
                primary_model=model,
                past_titles_list=past_titles_list,
            )
        else:
            prompt = (
                base_prompt
                if not repair_note
                else f"{base_prompt}\n\nCRITICAL — FIX ALL VALIDATION VIOLATIONS FROM PREVIOUS ATTEMPT:\n{repair_note}"
            )
            raw_text = generate_content_with_fallback(
                client,
                prompt,
                primary_model=model,
                max_output_tokens=16384,
            )
            try:
                parsed = parse_json_lenient(raw_text)
            except json.JSONDecodeError as exc:
                json_parse_failures += 1
                repair_note = (
                    f"- Previous output was invalid/truncated JSON ({exc.msg}). "
                    "Keep every beat compact with only chapter_number, narration, exact_query, broad_query, visual_mode, pattern_interrupt, sfx_tag."
                )
                print(
                    f"Stage 2 JSON parse failed (attempt {attempt}/3, failures={json_parse_failures}): {exc}",
                    file=sys.stderr,
                )
                continue

        if not isinstance(parsed, dict):
            repair_note = "- Top-level JSON must be an object."
            continue
        try:
            script = normalize_script(parsed, topic=topic_or_niche, outline=outline, expected_count=expected_count)
        except Exception as exc:
            repair_note = f"- Structural parse error: {exc}"
            print(f"Stage 2 script normalization failed (attempt {attempt}/3): {exc}", file=sys.stderr)
            continue

        validation = validate_script_against_outline(script, outline=outline, expected_count=expected_count)
        script["validation"] = validation
        last_validation = validation
        if validation["valid"]:
            print(
                f"Stage 2 validation passed (attempt {attempt}/3): "
                f"{validation['total_words']} total words, {validation['chapter_count']} chapters, 0 violations.",
                flush=True,
            )
            # Stage 3: TTS documentary copy-editor pass (edge-tts flow, spelling & foreign noun pronunciation)
            script = copy_edit_script_for_tts(client, script, primary_model=model)
            # Stage 4: Literal filmable stock query planner + must_include_any / reject_if_any guards
            script = plan_stock_queries_for_script(client, script, primary_model=model)
            return script

        violations = validation["violations"]
        repair_note = "\n".join(f"- {v}" for v in violations[:25])
        print(
            f"Stage 2 script validation REJECTED (attempt {attempt}/3, {len(violations)} violation(s)): "
            + " | ".join(violations[:6]),
            file=sys.stderr,
        )

    raise ValueError(
        "Script failed strict entity-lock validation after 3 attempts: "
        + "; ".join(last_validation.get("violations") or ["unknown validation failure"])
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a high-retention YouTube documentary script JSON via Gemini API."
    )
    parser.add_argument("--topic", default="", help="Specific video topic (e.g. '5 Terrifying Places in the World')")
    parser.add_argument("--config", default="config/channel_config.json", help="Optional path to channel_config.json")
    parser.add_argument("--niche", default="", help="Fallback niche if --topic is omitted")
    parser.add_argument("--target-minutes", type=int, default=10, help="Target runtime in minutes (default: 10)")
    parser.add_argument("--out", default="output/latest_script.json", help="Output JSON path")
    parser.add_argument("--past-titles-file", default="data/published_titles.json", help="Published titles history file")
    parser.add_argument("--model", default=PRIMARY_MODEL, help=f"Gemini model name (default: {PRIMARY_MODEL})")
    args = parser.parse_args()

    topic_or_niche = args.topic.strip() or args.niche.strip()
    if not topic_or_niche and Path(args.config).exists():
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        topic_or_niche = str(cfg.get("niche", "")).strip()
    if not topic_or_niche:
        print("Error: Provide --topic, --niche, or set 'niche' in config/channel_config.json", file=sys.stderr)
        return 1

    history_path = Path(args.past_titles_file)
    past_titles = load_past_titles(history_path)
    script = generate_script(
        topic_or_niche=topic_or_niche,
        model=args.model,
        past_titles=past_titles,
        target_minutes=max(2, min(15, args.target_minutes)),
    )

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
    outline_path = out_path.parent / "outline.json"
    outline_path.write_text(json.dumps(script.get("outline") or [], indent=2, ensure_ascii=False), encoding="utf-8")
    save_past_title(history_path, script["title"])

    print(
        f"Saved script '{script['title']}' "
        f"({len(script['hook_beats'])} hook beats, {len(script['chapters'])} chapters, "
        f"{len(script['beats'])} body beats, music_mood='{script['music_mood']}') to {out_path} "
        f"(outline -> {outline_path})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
