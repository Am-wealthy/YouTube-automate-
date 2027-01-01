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
    CHANNEL_NICHES,
    GENERIC_PLACEHOLDER_PATTERNS,
    build_niche_isolation_block,
    canonicalize_niche,
    detect_primary_niche,
    extract_listicle_count,
    find_generic_placeholders,
    is_broad_multi_niche_prompt,
    is_listicle_topic,
    normalize_outline_entries,
    sanitize_chapter_title,
    validate_outline,
    validate_script_against_outline,
)
from edge_tts_director import (  # noqa: E402
    CORE_STYLE_RULES,
    DEFAULT_TTS_RATE,
    LONG_SCRIPT_STRUCTURE_RULES,
    PRIMARY_VOICE,
    RECENT_KNOWLEDGE_PROFESSIONAL_RULES,
    STORYTELLING_NO_FLUFF_RULES,
    UNBROKEN_ARC_STAGES,
    UNIVERSAL_FORBIDDEN_TERMS,
    WRITE_FOR_EAR_RULES,
    build_unbroken_arc_json_output,
    call_groq_chat_completion,
    clean_display_title,
    enforce_complete_sentence_no_seam_trap,
    ensure_hook_calls_out_title,
    ensure_spoken_number_lead,
    format_structured_long_script,
    infer_item_label,
    infer_subject_type,
    merge_forbidden_terms,
    normalize_short_stage,
    number_word,
    ordinal_word,
    strip_robotic_number_lead,
)
from kokoro_tts import apply_pronunciation_dict  # noqa: E402

LONG_CHAPTER_ROLES: tuple[str, ...] = ("scene_hook", "mechanism", "catch", "bridge")


def normalize_chapter_role(raw_role: str, beat_pos: int = 0, chapter_len: int = 4) -> str:
    """Normalize a long-form beat role into scene_hook | mechanism | catch | bridge."""
    low = re.sub(r"[^a-z_]+", "", str(raw_role or "").strip().lower())
    if low in LONG_CHAPTER_ROLES:
        return low
    if "hook" in low or "scene" in low or "open" in low:
        return "scene_hook"
    if "mech" in low or "how" in low or "cause" in low or "explain" in low:
        return "mechanism"
    if "catch" in low or "limit" in low or "trade" in low or "unknown" in low or "risk" in low:
        return "catch"
    if "bridge" in low or "trans" in low or "next" in low or "tease" in low:
        return "bridge"
    if chapter_len <= 1:
        return "scene_hook"
    ratio = beat_pos / max(1, chapter_len - 1)
    if ratio < 0.25:
        return "scene_hook"
    if ratio < 0.62:
        return "mechanism"
    if ratio < 0.86:
        return "catch"
    return "bridge"


def _map_long_beat_to_arc_stage(
    beat: dict[str, Any],
    pos: int,
    total: int,
    is_hook: bool = False,
) -> str:
    """Map a long-form documentary beat cleanly onto the 7-stage unbroken arc."""
    if is_hook:
        return "cold_open"
    raw_stage = str(beat.get("stage") or "").strip().lower()
    if raw_stage in UNBROKEN_ARC_STAGES:
        return raw_stage
    if pos == total - 1 and total >= 2:
        return "callback_close"
    if raw_stage:
        return normalize_short_stage(raw_stage, pos + 1, total)
    role = str(beat.get("role") or "").strip().lower()
    if role == "scene_hook" and pos == 0:
        return "cold_open"
    if total <= 1:
        return "cold_open"
    ratio = pos / max(1, total - 1)
    if ratio < 0.14:
        return "stakes"
    if ratio < 0.29:
        return "reframe"
    if ratio < 0.52:
        return "mechanism_1"
    if ratio < 0.74:
        return "mechanism_2"
    if ratio < 0.90:
        return "timing"
    return "callback_close"


def build_long_documentary_json_output(script: dict[str, Any]) -> dict[str, Any]:
    """Export the unified 7-stage unbroken-arc documentary JSON schema:
    {title, thesis, beats: [{stage, caption_text, tts_text, visual_query, subject_type, forbidden_terms}]}.
    """
    title = str(script.get("title") or "").strip()
    thesis = str(script.get("thesis") or script.get("central_thread") or script.get("hook") or "").strip()
    is_numbered = bool(script.get("is_numbered", False))

    hook_beats = [b for b in (script.get("hook_beats") or []) if isinstance(b, dict)]
    body_beats = [b for b in (script.get("beats") or []) if isinstance(b, dict)]
    tagged: list[tuple[dict[str, Any], bool]] = [(b, True) for b in hook_beats] + [(b, False) for b in body_beats]
    if not tagged:
        return build_unbroken_arc_json_output(title, thesis, [])

    total = len(tagged)
    coalesced: list[dict[str, Any]] = []
    for pos, (b, is_hk) in enumerate(tagged):
        stage = _map_long_beat_to_arc_stage(b, pos=pos, total=total, is_hook=is_hk)
        cap = str(b.get("caption_text") or b.get("narration") or "").strip()
        tts = str(b.get("tts_text") or apply_pronunciation_dict(cap)).strip()
        if not is_numbered and not is_hk:
            cap = strip_robotic_number_lead(cap) or cap
            tts = strip_robotic_number_lead(tts) or tts
        vq = str(b.get("visual_query") or b.get("exact_query") or b.get("broad_query") or "").strip()
        stype = str(
            b.get("subject_type")
            or infer_subject_type(vq, str(b.get("media_type") or "video"), str(b.get("on_screen_visual") or ""))
        ).strip()
        forb = merge_forbidden_terms(
            b.get("forbidden_terms"), b.get("reject_if_any"), UNIVERSAL_FORBIDDEN_TERMS, limit=20
        )

        if coalesced and coalesced[-1]["stage"] == stage:
            if cap and cap not in coalesced[-1]["caption_text"]:
                coalesced[-1]["caption_text"] = f"{coalesced[-1]['caption_text']} {cap}".strip()
            if tts and tts not in coalesced[-1]["tts_text"]:
                coalesced[-1]["tts_text"] = f"{coalesced[-1]['tts_text']} {tts}".strip()
            coalesced[-1]["forbidden_terms"] = merge_forbidden_terms(
                coalesced[-1]["forbidden_terms"], forb, limit=20
            )
            if not coalesced[-1]["visual_query"] and vq:
                coalesced[-1]["visual_query"] = vq
        else:
            coalesced.append({
                "stage": stage,
                "caption_text": cap,
                "tts_text": tts,
                "visual_query": vq,
                "subject_type": stype,
                "forbidden_terms": forb,
            })

    # Ensure every coalesced stage beat ends cleanly on a complete sentence (zero dangling seam traps).
    for item in coalesced:
        item["caption_text"] = enforce_complete_sentence_no_seam_trap(item["caption_text"])
        item["tts_text"] = enforce_complete_sentence_no_seam_trap(item["tts_text"])

    return build_unbroken_arc_json_output(title, thesis, coalesced)

PRIMARY_MODEL = "gemini-helium"
FALLBACK_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)
ALLOWED_MOTIONS = [
    "zoom_in_slow", "zoom_out_slow", "pan_left", "pan_right", "shake_intense",
    "zoom_in", "zoom_out", "drift_tl", "drift_tr",
]
ALLOWED_TRANSITIONS = ["fade", "dissolve", "fadegrays", "smoothup"]
BEAT_MIN_SEC = 2.0
BEAT_MAX_SEC = 4.5
TTS_WORDS_PER_SEC = 2.45  # edge-tts en-US-AndrewMultilingualNeural at +0% rate, +0Hz pitch (~6-12 words per 2-5s beat)
BEAT_MAX_WORDS = 12
DIAGRAM_ARCHIVE_KEYWORDS: tuple[str, ...] = (
    "map", "diagram", "chart", "graph", "blueprint", "cross-section", "cross section",
    "timeline", "archive", "archival", "document", "manuscript", "painting", "portrait",
    "artifact", "artefact", "coin", "tablet", "scroll", "newspaper", "letter", "sketch",
    "engraving", "treaty", "census", "historical photo", "vintage photo", "floor plan",
    "schematic", "plate", "illustration", "stamp", "poster", "specimen", "fossil",
)
ANCHOR_STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "as", "is", "was", "are", "were", "be", "been", "being", "that", "this",
    "these", "those", "it", "its", "they", "them", "their", "he", "him", "his", "she", "her",
    "we", "our", "you", "your", "not", "no", "into", "over", "under", "after", "before",
    "then", "than", "when", "where", "who", "what", "which", "while", "during", "only",
    "just", "very", "also", "even", "still", "more", "most", "some", "many", "much", "every",
    "each", "about", "there", "here", "one", "two", "three", "had", "has", "have", "would",
    "could", "should", "will", "did", "does", "do", "can", "may", "might", "never", "ever",
})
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
    "boom_impact",
    "roar_growl",
    "wind_ambience",
    "heartbeat",
    "riser",
    "ambient_wind",
    "water",
    "thunder",
    "stat_ping",
    "camera_click",
}
ALLOWED_OVERLAYS = {
    "embers_fire",
    "fog_mist",
    "dust_particles",
    "rain_storm",
    "light_rays",
    "none",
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

OUTLINE_SYSTEM_INSTRUCTION = """You are a senior relationship-psychology researcher and story architect.
Before ANY narration is written, lock a strict JSON outline of concrete romantic behaviors, psychological mechanisms, or relatable dating scenarios ALL strictly inside Love & Relationships using ONE locked angle (`primary_niche`).

RULES:
- LOVE & RELATIONSHIPS ANGLE LOCK (CRITICAL): Every single entry MUST belong 100% to the locked `primary_niche` from [Red Flags | Science of Attraction | Specific Scenarios].
  * Red Flags (Fear/Validation): subtle behaviors, pauses, texting shifts, or tactics signaling trouble.
  * Science of Attraction (Authority/Curiosity): biological or psychological mechanisms (dopamine loops, intermittent reinforcement, attachment theory, oxytocin, Zeigarnik effect).
  * Specific Scenarios (Relatability/Empathy): painful, common dating/breakup moments decoded through one scientific principle.
  * NEVER drift into general non-relationship psychology, Nature, Earth, Geology, Animals, Space, Ancient History, or Mysteries.
- CORE HOOK FORMULA: Every entry pairs ONE specific behavior or common pain point with ONE scientific principle framed as a hidden 'secret' or 'truth'. Reject weak generic topics like "Relationships are hard."
- Return exact count N entries when requested.
- Every entry MUST have:
  - `id`: integer 1..N
  - `proper_name`: exact concrete behavior, psychological principle, or scenario name (e.g., "Intermittent Reinforcement", "The 3-Second Hesitation", "Breadcrumbing")
  - `country_or_region`: scientific framework or relationship context (e.g., "Behavioral Neuroscience", "Attachment Theory", "Early Dating")
  - `coordinates_or_context`: concise psychological/biological mechanism anchor (e.g., "Variable reward dopamine spikes paired with cortisol relief")
  - `search_queries`: 2-3 concrete filmable visual search queries showing relatable couples, portraits, texting, or quiet emotional moments
  - `target_words`: integer between 160 and 220 (so each entry is genuinely developed for long-form documentary pacing)
  - `chapter_label`: bold sequential label "#1", "#2", "#3", ... "#N" (for countdowns) or "CH 1", "CH 2", ... (for single-story arcs)
  - `chapter_title`: concise accurate title that includes the proper_name and matches the locked angle
  - `core_hazard_or_subject`: 1-line factual anchor strictly inside Love & Relationships

Output valid JSON ONLY (no markdown fences, no commentary):
{
  "primary_niche": "Science of Attraction",
  "recent_knowledge": "1-sentence summary of the behavioral or attachment research framing this episode",
  "outline": [
    {
      "id": 1,
      "proper_name": "Intermittent Reinforcement",
      "country_or_region": "Behavioral Neuroscience",
      "coordinates_or_context": "Unpredictable warmth spikes dopamine harder than steady affection",
      "search_queries": ["couple emotional distance night", "woman waiting phone message", "lonely person window twilight"],
      "target_words": 185,
      "chapter_label": "CH 1",
      "chapter_title": "Intermittent Reinforcement — The Slot Machine Bond",
      "core_hazard_or_subject": "Unpredictable affection traps the reward system in craving rather than real love"
    }
  ]
}"""

SYSTEM_INSTRUCTION = """You are a fast-paced relationship-psychology documentary editor, Head Scriptwriter, and Visual Director for an automated Love & Relationships YouTube channel.

=== 1. CHANNEL IDENTITY & TONE ===
- Format: Atmospheric, cinematic relationship-psychology documentaries (8-10 min long-form episodes).
- SINGLE-ANGLE LOCK (CRITICAL): Every episode belongs 100% to Love & Relationships and picks EXACTLY ONE locked angle from [Red Flags | Science of Attraction | Specific Scenarios]:
  * Red Flags (Fear/Validation): identifying a specific, subtle behavior that signals trouble.
  * Science of Attraction (Authority/Curiosity): explaining a biological or psychological mechanism behind a common feeling.
  * Specific Scenarios (Relatability/Empathy): a story-based breakdown of a painfully common dating or breakup moment.
- CORE HOOK FORMULA: Pick ONE specific behavior or pain point and explain it using ONE scientific principle (attachment theory, intermittent reinforcement, dopamine loops, cognitive load, Gottman's Four Horsemen, oxytocin) framed as a 'secret' or hidden 'truth' the viewer didn't know before.
  * REJECT generic lines like "Relationships are hard."
  * DEMAND razor-sharp phrasing like "Here is exactly why your brain is addicted to someone who doesn't care about you, and how to break the cycle."
- Tone: Calm, razor-sharp, empathetic, and revelatory — like an intimate late-night psychological exposé. Never preachy, cringe, loud, or clickbaity.
- Voiceover target: Warm, human Kokoro-ONNX narration (`am_michael` US male, `bm_george` UK male, or `af_heart` female at `speed=1.02–1.05`). Write for the EAR: use natural contractions ("don't", "it's", "can't", "there's", "you'll"), mix short 3–6 word punchy lines with medium flowing sentences, and guide breathing/pauses with em-dashes ("—"), ellipses ("..."), and commas. Include BOTH `"caption_text"` (exact subtitle spelling) and `"tts_text"` (phonetic respelling for any tricky psychological terms). NO brackets, parentheses, asterisks, speaker tags, or stage cues.
- BANNED openers: "Hey guys", "Welcome back", "In this video", "Today we will", "Have you ever wondered", "Relationships are hard".
- BANNED filler words: "basically", "it is important to note", "delve", "nestled", "testament", "fascinating", "tapestry", "in today's world".

=== 2. CORE RETENTION & EDITING RULES (STRICT — 3 TO 5s VISUAL BEATS) ===
1. Lock onto the single chosen behavior/scenario from the first word to the last — NEVER drift off-context, ramble, or return to old niches (Nature, Earth, Animals, Space, History, Mysteries).
2. Explain every brain/attachment principle so clearly that anyone recognizes it instantly in their own texts, arguments, and dates.
3. Every single sentence must add NEW insight directly tied to the topic — delete all fluff, filler, and vague intros.
4. Change the visual or camera action every 3 to 5 seconds (roughly 6-12 spoken words per beat).
5. Tie every beat's visual query directly to the exact key word or phrase spoken during that beat and copy that exact spoken phrase into `"anchor_phrase"`.
6. Use the Curiosity Gap (Open Loops): tease a payoff early while staying 100% locked to the chosen relationship angle.
7. Prefer `"media_type": "video"` (Pixabay/Coverr video B-roll) for couples, portraits, texting, quiet rooms, walks, arguments, and emotional moments.
8. Use `"media_type": "image"` (Wikimedia Commons) ONLY for clean psychology diagrams, timelines, or archival frames (rendered with Ken Burns motion).
9. Set ONE consistent `"music_mood"` for the whole episode from ["mysterious", "solemn", "eerie_arctic", "tense_disaster"], and place subtle `"sfx"` hits (`"chapter_boom"`, `"whoosh"`, `"boom_impact"`, `"roar_growl"`, `"wind_ambience"`) ONLY on transitions or dramatic reveals (`"none"` everywhere else).
10. Write narration cleanly for TTS: natural spoken sentences ONLY — zero `[SFX]`, `(pause)`, `*sigh*`, or stage directions.

=== 2B. MANDATORY UNBROKEN-ARC STORYTELLING & SMART-NUMBERING STRUCTURE ===
""" + CORE_STYLE_RULES + """
1. CENTRAL THESIS (`"thesis"` / `"central_thread"`) & COLD OPEN (`hook_beats`, ALWAYS `chapter_number: 0`, NEVER `#1`!):
   - Establish ONE hidden truth (`"thesis"` and `"central_thread"`) in the cold open and weave every act back to it.
   - Paste the Clickable Title boldly front-center from 0:00 while `[VOICEOVER]` calls out that Clickable Title FIRST, then drop immediately into the core secret/truth with ZERO fluff. NEVER show any number card during the hook!
2. 7-STAGE UNBROKEN ARC (`"stage"`):
   - Map the documentary arc seamlessly across: `cold_open | stakes | reframe | mechanism_1 | mechanism_2 | timing | callback_close`.
   - Inside each chapter, also maintain the beat `"role"` progression (`scene_hook`, `mechanism`, `catch`, `bridge`) with smooth cause-and-effect bridges ("What you're feeling isn't...", "Here's the fascinating part...", "But there's even more to it...", "So no, it's not...").
3. RHYTHM, TTS SEPARATION & VISUAL GROUNDING:
   - Alternate vivid emotional stakes with short, punchy payoffs. Use natural contractions ("isn't", "don't", "it's", "aren't").
   - Every complete thought/stage MUST end in terminal punctuation (. ? !) — never end on a dangling word (often, of, them, which, and).
   - Output BOTH `"caption_text"` (exact spelling/casing for subtitles — never overwritten by ASR/STT) and `"tts_text"` (phonetic/normalized spoken form for Kokoro-ONNX).
   - On every beat include `"visual_query"`, `"subject_type"` (close_up, couple, portrait, diagram, text_message, lifestyle, archival), and `"forbidden_terms"` (blocking costumes, cosplay, masks, pets, unrelated food/objects, unkeyed green screens, cartoons, memes, volcano, space, planet).
4. SMART NUMBERING (`"is_numbered"` boolean):
   - Set `"is_numbered": true` ONLY for explicit list/ranking countdowns (e.g., "5 Red Flags He's Pulling Away").
   - Set `"is_numbered": false` for single-behavior or single-scenario deep dives — NO "First / Number 5 / Next" robotic resets!
5. CALLBACK ENDING & METADATA: Close by echoing the opening hook and reframing `"thesis"` / `"central_thread"` — NO tacked-on generic CTA. Include `thesis`, `central_thread`, `is_numbered`, `chosen_topic`, `thumbnail_idea`, `thumbnail_text`, `ending_takeaway`, `comment_prompt`, and `hashtags`.

=== 3. VISUAL QUERY & HYBRID FALLBACK ===
- FOR STOCK SCENES (`"visual_source": "stock"`):
  * Provide `stock_queries`: 3 literal 2-4 word search queries matching the beat's `anchor_phrase` using concrete filmable human/emotional nouns (e.g., "couple arguing window light", "woman checking phone night", "two silhouettes cafe dusk").
  * Provide `must_include_any` (core nouns expected in tags) and `reject_if_any` (e.g., ["fruit", "food", "pet", "dog", "cat", "volcano", "planet", "space", "cartoon", "green screen"]).
  * Leave `ai_prompt` as `""`.
- FOR AI FALLBACK SCENES (`"visual_source": "ai"`):
  Reserve strictly for 3-6 moments per video that stock/Wikimedia do NOT have (e.g., a clean dopamine-loop diagram or atmospheric symbolic couple frame).
  * Provide `ai_prompt`: photorealistic cinematic prompt with lighting, camera angle, and mood.
  * Leave `stock_queries`, `must_include_any`, and `reject_if_any` as `[]`.

=== 4. STRICT ENTITY LOCK & ACCURACY ===
- When a locked `outline` is provided, cover EVERY outline entry in exact order (count == N), meeting each `target_words` budget (160-220 words per item across 18-26 fast 2-4.5s beats).
- Name every behavior/principle accurately and consistently; NEVER use generic filler platitudes.
- Keep every `chapter_title` short, sharp, and clean for lower-thirds (e.g., "Intermittent Reinforcement — The Bond").
- Finish every chapter completely with a clean payoff line and transition bridge, and close the video with a crisp payoff tied to the opening hook.
- High-curiosity, emotionally resonant YouTube title strictly 65 characters or fewer.

Return ONLY valid JSON matching this schema (no markdown fences, no trailing commas, no commentary):
{
  "primary_niche": "Science of Attraction",
  "is_numbered": false,
  "recent_knowledge": "1-sentence summary of the behavioral or attachment research framing this episode",
  "chosen_topic": "Exact single relationship topic in 1 line",
  "title": "Why You Miss the Person Who Treated You Worst",
  "thumbnail_idea": "Woman staring at silent phone in dim twilight while silhouette walks away",
  "thumbnail_text": "IT ISN'T LOVE",
  "ending_takeaway": "1-sentence main takeaway tied to the opening hook",
  "comment_prompt": "1 relatable question to spark comments",
  "hashtags": ["#RelationshipPsychology", "#AttachmentTheory", "#DatingAdvice", "#LoveScience"],
  "music_mood": "solemn",
  "mood": "solemn",
  "youtube_description": "2-sentence curiosity-driven summary with relevant hashtags",
  "tags": ["relationships", "dating psychology", "attachment theory"],
  "hook_beats": [
    {
      "chapter_number": 0,
      "chapter_title": "Cold Open",
      "narration": "Why You Miss the Person Who Treated You Worst. What you're feeling isn't love.",
      "anchor_phrase": "treated you worst",
      "on_screen_visual": "Intimate close-up of a person staring at a quiet phone beside a rain-streaked window at dusk.",
      "on_screen_text": "IT ISN'T LOVE",
      "music_cue": "low solemn pulse builds",
      "media_type": "video",
      "visual_source": "stock",
      "stock_queries": ["woman checking phone night", "lonely person window twilight", "moody bedroom silence"],
      "must_include_any": ["phone", "window", "night", "woman", "person"],
      "reject_if_any": ["fruit", "food", "pet", "volcano", "planet", "space", "cartoon", "green screen"],
      "ai_prompt": "",
      "sfx_event": "none",
      "sfx_tag": "none",
      "mood": "solemn"
    }
  ],
  "chapters": [
    {
      "chapter_number": 1,
      "chapter_label": "CH 1",
      "chapter_title": "Intermittent Reinforcement — The Bond",
      "proper_name": "Intermittent Reinforcement",
      "open_loop_bridge": "Short teasing bridge line leading into the next chapter."
    }
  ],
  "beats": [
    {
      "chapter_number": 1,
      "chapter_title": "Intermittent Reinforcement — The Bond",
      "narration": "Your brain gets hooked on intermittent reinforcement — unpredictable warmth hits harder than steady care.",
      "anchor_phrase": "intermittent reinforcement",
      "on_screen_visual": "Two silhouettes standing apart in muted twilight light beside a quiet cafe window.",
      "on_screen_text": "SLOT MACHINE LOVE",
      "music_cue": "steady solemn bed",
      "media_type": "video",
      "visual_source": "stock",
      "stock_queries": ["couple standing apart dusk", "emotional distance cafe", "person waiting text night"],
      "must_include_any": ["couple", "person", "cafe", "dusk", "phone"],
      "reject_if_any": ["fruit", "food", "pet", "volcano", "planet", "space", "cartoon", "green screen"],
      "ai_prompt": "",
      "sfx_event": "chapter_boom",
      "sfx_tag": "chapter_boom",
      "mood": "solemn"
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


def clean_narration_for_tts(text: str) -> str:
    """Ensure narration reads cleanly in Edge TTS: remove stage cues, brackets, parenthetical directions, and speaker labels."""
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"\[[^\]]*\]", " ", cleaned)          # [SFX], [pause], [cut to close-up]
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)           # (solemnly), (beat), (whispered)
    cleaned = re.sub(r"<[^>]*>", " ", cleaned)             # stray SSML / HTML tags
    cleaned = re.sub(r"\*+([^*]*)\*+", " ", cleaned)       # *sigh*, *pause*
    cleaned = re.sub(r"^\s*(?:NARRATOR|VOICEOVER|VO|HOST)\s*:\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def scrub_banned_fillers(text: str) -> str:
    cleaned = clean_narration_for_tts(text)
    for pattern, repl in BANNED_FILLER_REPLACEMENTS:
        cleaned = re.sub(pattern, repl, cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def _extract_anchor_phrase(narration: str, candidate: str = "", fallback_query: str = "") -> str:
    """Return a concise 1-4 word spoken phrase from narration that anchors this beat's visual query."""
    clean_narr = re.sub(r"\s+", " ", str(narration or "").strip())
    low_narr = clean_narr.lower()
    cand = re.sub(r"\s+", " ", str(candidate or "").strip()).strip(".,;:!?\"'")
    if cand and 1 <= len(cand.split()) <= 5 and cand.lower() in low_narr:
        return cand

    # Try matching query tokens inside the narration words to keep anchor tied directly to spoken words
    tokens = re.findall(r"[A-Za-z0-9'-]+", clean_narr)
    q_words = {w.lower() for w in re.findall(r"[A-Za-z0-9'-]+", str(fallback_query or "")) if len(w) > 2}
    for i, tok in enumerate(tokens):
        if tok.lower() in q_words and tok.lower() not in ANCHOR_STOPWORDS:
            phrase_parts = [tok]
            if i + 1 < len(tokens) and tokens[i + 1].lower() not in ANCHOR_STOPWORDS:
                phrase_parts.append(tokens[i + 1])
            return " ".join(phrase_parts)

    # Otherwise extract the strongest 2-3 word non-stopword spoken phrase
    content_indices = [i for i, t in enumerate(tokens) if t.lower() not in ANCHOR_STOPWORDS and len(t) > 2]
    if content_indices:
        start = content_indices[0]
        picked: list[str] = [tokens[start]]
        for j in range(start + 1, min(len(tokens), start + 3)):
            if tokens[j].lower() in ANCHOR_STOPWORDS and len(picked) >= 2:
                break
            picked.append(tokens[j])
        return " ".join(picked[:3])
    return " ".join(tokens[:3]) if tokens else "scene"


def _infer_preferred_media_type(
    raw_media_type: Any,
    raw_mode: str,
    narration: str,
    exact_query: str,
    align_note: str,
) -> str:
    """Enforce Editing Rules 3 & 4:
    - 'image' (Wikimedia Commons + Ken Burns) for exact diagrams, maps, charts, documents, or historical objects.
    - 'video' (Pixabay video B-roll) preferred for action, scenes, weather, people, machines, and places.
    """
    mt = str(raw_media_type or "").strip().lower()
    if mt in ("video", "clip", "broll", "b-roll", "footage"):
        return "video"
    if mt in ("image", "photo", "diagram", "map", "chart", "still"):
        return "image"

    ctx = f"{exact_query} {align_note} {narration}".lower()
    if any(kw in ctx for kw in DIAGRAM_ARCHIVE_KEYWORDS):
        return "image"
    if "photo_motion" in raw_mode and any(w in ctx for w in ("historic", "century", "18", "19", "old", "portrait", "archive")):
        return "image"
    return "video"


def _split_text_into_beat_chunks(text: str, max_words: int = BEAT_MAX_WORDS) -> list[str]:
    """Break a paragraph or long sentence into fast-paced spoken beats (~5-10 words = 2-4.5s at Edge-TTS -10%)."""
    clean = clean_narration_for_tts(text)
    words = clean.split()
    if len(words) <= max_words:
        return [clean] if clean else []

    # 1) Split first on natural sentence boundaries
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    chunks: list[str] = []
    for sent in sentences:
        sw = sent.split()
        if len(sw) <= max_words:
            chunks.append(sent)
            continue
        # 2) Break long sentences on clause punctuation (comma, semicolon, colon, em-dash)
        clauses = [c.strip() for c in re.split(r"(?<=[,;:—–])\s+", sent) if c.strip()]
        buf: list[str] = []
        for cl in clauses:
            cl_w = cl.split()
            if buf and len(buf) + len(cl_w) > max_words:
                chunks.append(" ".join(buf))
                buf = []
            if len(cl_w) <= max_words:
                buf.extend(cl_w)
            else:
                # 3) Last-resort balanced split so no beat ever exceeds max_words
                if buf:
                    chunks.append(" ".join(buf))
                    buf = []
                n_parts = max(2, (len(cl_w) + max_words - 1) // max_words)
                base_sz = len(cl_w) // n_parts
                rem = len(cl_w) % n_parts
                pos = 0
                for p_i in range(n_parts):
                    take = base_sz + (1 if p_i < rem else 0)
                    part = " ".join(cl_w[pos : pos + take]).strip()
                    if part:
                        chunks.append(part)
                    pos += take
        if buf:
            chunks.append(" ".join(buf))

    # Merge tiny trailing fragments (< 4 words) back if it stays within 1.15x budget (~4.8s)
    merged: list[str] = []
    for ch in chunks:
        if merged and len(ch.split()) < 4 and len(merged[-1].split()) + len(ch.split()) <= max_words + 1:
            merged[-1] = f"{merged[-1]} {ch}".strip()
        elif not merged:
            merged.append(ch)
        else:
            merged.append(ch)
    return merged


def _split_long_beats_for_pacing(beats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enforce Editing Rule 1 deterministically: split any beat longer than ~4.5s (11 words) into short beats,
    keeping caption_text and tts_text strictly aligned with each sub-beat chunk so nothing is ever spoken twice."""
    paced: list[dict[str, Any]] = []
    for beat in beats:
        narration = clean_narration_for_tts(str(beat.get("caption_text") or beat.get("narration") or ""))
        if not narration:
            continue
        raw_tts = clean_narration_for_tts(str(beat.get("tts_text") or ""))
        chunks = _split_text_into_beat_chunks(narration, max_words=BEAT_MAX_WORDS)
        if len(chunks) <= 1:
            b = dict(beat)
            one = chunks[0] if chunks else narration
            b["narration"] = one
            b["caption_text"] = one
            b["tts_text"] = apply_pronunciation_dict(raw_tts) if raw_tts else apply_pronunciation_dict(one)
            w_cnt = len(b["narration"].split())
            b["target_duration_sec"] = round(max(BEAT_MIN_SEC, min(BEAT_MAX_SEC, w_cnt / TTS_WORDS_PER_SEC)), 2)
            paced.append(b)
            continue

        tts_chunks = _split_text_into_beat_chunks(raw_tts, max_words=BEAT_MAX_WORDS) if raw_tts else []
        pname = str(beat.get("proper_name") or "").strip()
        base_queries = list(beat.get("stock_queries") or [])
        for s_idx, chunk in enumerate(chunks):
            sub = dict(beat)
            sub["narration"] = chunk
            sub["caption_text"] = chunk
            if len(tts_chunks) == len(chunks):
                sub["tts_text"] = apply_pronunciation_dict(tts_chunks[s_idx])
            else:
                sub["tts_text"] = apply_pronunciation_dict(chunk)
            w_cnt = len(chunk.split())
            sub["target_duration_sec"] = round(max(BEAT_MIN_SEC, min(BEAT_MAX_SEC, w_cnt / TTS_WORDS_PER_SEC)), 2)
            sub["anchor_phrase"] = _extract_anchor_phrase(
                chunk,
                candidate=str(beat.get("anchor_phrase") or "") if s_idx == 0 else "",
                fallback_query=str(beat.get("exact_query") or pname),
            )
            # Keep SFX & chapter interrupts ONLY on the opening sub-beat to avoid SFX spam
            if s_idx > 0:
                sub["sfx_tag"] = "none"
                sub["sfx_event"] = "none"
                sub["pattern_interrupt"] = "none"
                # Vary query focus gently using this sub-beat's own anchor phrase
                anchor_q = clean_query(sub["anchor_phrase"], max_words=3, fallback=str(beat.get("broad_query") or "landscape aerial"))
                if pname and pname.lower() not in anchor_q.lower() and s_idx % 2 == 1:
                    sub["exact_query"] = clean_query(f"{pname} {anchor_q}", max_words=5, fallback=anchor_q)
                else:
                    sub["exact_query"] = anchor_q
                if base_queries:
                    sub["stock_queries"] = [base_queries[s_idx % len(base_queries)], *[q for q in base_queries if q != base_queries[s_idx % len(base_queries)]]][:3]
                sub["media_type"] = _infer_preferred_media_type("", "", chunk, sub["exact_query"], "")
                sub["visual_mode"] = "photo_motion" if sub["media_type"] == "image" else "video_preferred"
                # Alternate motion & crisp visual rhythm across split beats
                motion_idx = (len(paced) + s_idx) % len(ALLOWED_MOTIONS)
                sub["camera_motion"] = ALLOWED_MOTIONS[motion_idx]
                sub["transition"] = "cut" if s_idx == 1 and len(chunks) >= 3 else ALLOWED_TRANSITIONS[motion_idx % len(ALLOWED_TRANSITIONS)]
            paced.append(sub)
    return paced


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
    if "roar" in tag or "growl" in tag or "beast" in tag or "predator" in tag:
        return "roar_growl"
    if "boom_impact" in tag or ("impact" in tag and "boom" in tag):
        return "boom_impact"
    if "wind_ambience" in tag:
        return "wind_ambience"
    if "wind" in tag:
        return "wind_ambience"
    if "click" in tag or "shutter" in tag:
        return "camera_click"
    if "stat" in tag or "ping" in tag or "chime" in tag:
        return "stat_ping"
    if "boom" in tag or "hit" in tag or "impact" in tag:
        return "boom_impact"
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
    raw_caption_text = str(raw_beat.get("caption_text") or raw_beat.get("captionText") or "").strip()
    narration = str(raw_caption_text or raw_beat.get("narration") or raw_beat.get("narration_text") or "").strip()
    if is_opening:
        narration = strip_banned_intro(narration)
    narration = scrub_banned_fillers(narration)
    if not narration:
        return None
    caption_text = narration
    raw_tts_text = str(raw_beat.get("tts_text") or raw_beat.get("ttsText") or "").strip()
    if is_opening and raw_tts_text:
        raw_tts_text = strip_banned_intro(raw_tts_text)
    tts_base = scrub_banned_fillers(raw_tts_text) if raw_tts_text else caption_text
    # Apply pre-TTS pronunciation dictionary ONLY to tts_text — never alter caption_text!
    tts_text = apply_pronunciation_dict(tts_base) or caption_text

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
    sfx_tag = normalize_sfx_tag(raw_beat.get("sfx") or raw_beat.get("sfx_event") or raw_beat.get("sfx_tag"))

    raw_motion = str(raw_beat.get("camera_motion") or "").strip().lower()
    if raw_motion in ALLOWED_MOTIONS:
        camera_motion = raw_motion
    elif interrupt == "cut_to_close_up":
        camera_motion = "zoom_in_slow"
    else:
        camera_motion = ALLOWED_MOTIONS[(idx - 1) % len(ALLOWED_MOTIONS)]
    raw_overlay = str(raw_beat.get("overlay") or "none").strip().lower()
    overlay = raw_overlay if raw_overlay in ALLOWED_OVERLAYS else "none"
    transition = (
        "cut"
        if interrupt in ("cut_to_close_up", "hard_cut", "brief_silence_before_reveal")
        else ALLOWED_TRANSITIONS[(idx - 1) % len(ALLOWED_TRANSITIONS)]
    )

    raw_mode = str(raw_beat.get("visual_mode") or "").strip().lower()
    preferred_media_type = _infer_preferred_media_type(
        raw_beat.get("media_type"),
        raw_mode,
        narration,
        exact_q,
        align_note,
    )
    visual_mode = "photo_motion" if preferred_media_type == "image" else "video_preferred"
    anchor_phrase = _extract_anchor_phrase(
        narration,
        candidate=str(raw_beat.get("anchor_phrase") or ""),
        fallback_query=f"{exact_q} {proper_name}".strip(),
    )
    est_dur = round(max(BEAT_MIN_SEC, min(BEAT_MAX_SEC, len(narration.split()) / TTS_WORDS_PER_SEC)), 2)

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
    raw_reject = _clean_list(raw_beat.get("reject_if_any"), limit=12)
    raw_forbidden = _clean_list(raw_beat.get("forbidden_terms") or raw_beat.get("forbiddenTerms"), limit=14)
    forbidden_terms = merge_forbidden_terms(raw_forbidden, raw_reject, UNIVERSAL_FORBIDDEN_TERMS, limit=20)
    reject_if_any = list(forbidden_terms)

    if visual_source == "ai":
        stock_queries = []
        must_include_any = []
    else:
        ai_prompt = ""
        # Keep stock_queries & search_queries aligned so render_video uses literal filmable queries
        for sq in stock_queries:
            if sq.lower() not in {x.lower() for x in merged_queries}:
                merged_queries.append(sq)
        merged_queries = merged_queries[:6]

    scene_mood = normalize_mood(raw_beat.get("mood"), context_text=f"{narration} {ch_title} {proper_name}")
    on_screen_visual = clean_narration_for_tts(
        str(raw_beat.get("on_screen_visual") or raw_beat.get("onScreenVisual") or ai_prompt or align_note or exact_q)
    )[:280]
    on_screen_text = clean_narration_for_tts(
        str(raw_beat.get("on_screen_text") or raw_beat.get("onScreenText") or anchor_phrase)
    )[:48]
    music_cue = clean_narration_for_tts(
        str(raw_beat.get("music_cue") or raw_beat.get("musicCue") or "")
    )[:90]
    visual_query = str(raw_beat.get("visual_query") or raw_beat.get("visualQuery") or exact_q).strip() or exact_q
    raw_subject_type = re.sub(r"[^a-z_]+", "_", str(raw_beat.get("subject_type") or raw_beat.get("subjectType") or "").strip().lower()).strip("_")
    subject_type = raw_subject_type or infer_subject_type(visual_query, preferred_media_type, on_screen_visual)
    role_raw = str(raw_beat.get("role") or "").strip()
    role = normalize_chapter_role(role_raw) if role_raw else ""
    stage_raw = str(raw_beat.get("stage") or "").strip().lower()
    stage = "cold_open" if is_hook else (normalize_short_stage(stage_raw, idx, max(idx, 7)) if stage_raw else "")

    return {
        "beat_number": idx,
        "scene_number": idx,
        "chapter_number": ch_num,
        "chapter_label": ch_label,
        "chapter_title": ch_title,
        "stage": stage,
        "role": role,
        "proper_name": proper_name,
        "country_or_region": country_or_region,
        "coordinates_or_context": coordinates_or_context,
        "narration": narration,
        "caption_text": caption_text,
        "tts_text": tts_text,
        "anchor_phrase": anchor_phrase,
        "on_screen_visual": on_screen_visual,
        "on_screen_text": on_screen_text,
        "music_cue": music_cue,
        "media_type": preferred_media_type,
        "target_duration_sec": est_dur,
        "visual_source": visual_source,
        "visual_query": visual_query,
        "subject_type": subject_type,
        "forbidden_terms": forbidden_terms,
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
        "sfx_event": sfx_tag,
        "sfx": sfx_tag,
        "mood": scene_mood,
        "camera_motion": camera_motion,
        "overlay": overlay,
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
    primary_niche: str | None = None,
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

    # Ensure Beat 1 of the Hook calls out the clean Clickable Title FIRST (while the opening title card is pasted front-center)
    clean_title_display = clean_display_title(title)
    if hook_beats and clean_title_display:
        hook_beats[0]["narration"] = ensure_hook_calls_out_title(
            str(hook_beats[0].get("narration") or ""),
            title,
        )
        cur_hook_vis = str(hook_beats[0].get("on_screen_visual") or "").strip()
        if clean_title_display.lower() not in cur_hook_vis.lower() or "TITLE CARD" not in cur_hook_vis.upper():
            vis_tail = re.sub(
                r"^TITLE\s+CARD\b.*?then\s+cut\s+to:\s*",
                "",
                cur_hook_vis,
                flags=re.IGNORECASE,
            ).strip() or str(hook_beats[0].get("exact_query") or clean_title_display)
            hook_beats[0]["on_screen_visual"] = (
                f"TITLE CARD pasted boldly front-center: '{clean_title_display}' FIRST as voiceover calls it out — "
                f"then cut to: {vis_tail}"
            )[:320]

    # Deterministically split any paragraph/long sentence beat into snappy 2-4.5s visual beats (Rule 1)
    hook_beats = _split_long_beats_for_pacing(hook_beats)
    normalized_beats = _split_long_beats_for_pacing(normalized_beats)

    # Enforce strict hybrid guardrail + transition-only SFX hits (Rule 5)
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
            beat["sfx_event"] = "chapter_boom"
        elif beat.get("sfx_tag") == "chapter_boom":
            beat["sfx_tag"] = "none"
            beat["sfx_event"] = "none"
        else:
            ev = normalize_sfx_tag(beat.get("sfx_event") or beat.get("sfx_tag"))
            beat["sfx_tag"] = ev
            beat["sfx_event"] = ev

    # Smart conditional numbering: ONLY number listicle/countdown videos (e.g., "5 Most Beautiful Places...").
    # Single-subject stories & documentaries flow cleanly with NO "#1" cards and NO "Number one." voice prefixes.
    raw_is_num = raw.get("is_numbered")
    explicit_num_flag = raw_is_num if isinstance(raw_is_num, bool) else None
    is_numbered = bool(
        is_listicle_topic(title, expected_count=expected_count, explicit_flag=explicit_num_flag)
        or (explicit_num_flag is None and is_listicle_topic(topic, expected_count=expected_count))
    )

    item_lbl = infer_item_label(title or topic)
    seen_ch_lead: set[int] = set()
    ordered_ch_nums = sorted(k for k in chapter_map.keys() if k >= 1)
    ch_seq_map: dict[int, int] = {cn: i for i, cn in enumerate(ordered_ch_nums, start=1)}
    for ch_num, seq_n in ch_seq_map.items():
        if is_numbered:
            chapter_map[ch_num]["chapter_label"] = f"#{seq_n}"
        else:
            existing_lbl = str(chapter_map[ch_num].get("chapter_label") or "").strip()
            if re.match(r"^(?:#\s*\d+|CH(?:APTER)?\s*\d+)$", existing_lbl, flags=re.IGNORECASE):
                chapter_map[ch_num]["chapter_label"] = ""

    for beat in normalized_beats:
        ch_n = int(beat.get("chapter_number") or 0)
        beat["is_numbered"] = is_numbered
        if not is_numbered:
            # Ensure non-listicle stories NEVER accidentally show "#1" labels or robotic list transitions ("First", "Number 5", "Next").
            existing_lbl = str(beat.get("chapter_label") or "").strip()
            if re.match(r"^(?:#\s*\d+|CH(?:APTER)?\s*\d+)$", existing_lbl, flags=re.IGNORECASE):
                beat["chapter_label"] = ""
            if ch_n >= 1 and ch_n not in seen_ch_lead:
                seen_ch_lead.add(ch_n)
                cleaned_n = strip_robotic_number_lead(str(beat.get("narration") or ""))
                if cleaned_n and cleaned_n != beat.get("narration"):
                    beat["narration"] = cleaned_n
                    beat["caption_text"] = strip_robotic_number_lead(str(beat.get("caption_text") or cleaned_n)) or cleaned_n
                    beat["tts_text"] = strip_robotic_number_lead(str(beat.get("tts_text") or cleaned_n)) or cleaned_n
                cur_vis = str(beat.get("on_screen_visual") or "").strip()
                if cur_vis:
                    beat["on_screen_visual"] = re.sub(
                        r"^BOLD\s+NUMBER\s+\d+\s*(?:pops up alone on screen FIRST\s*[—-]\s*then cut to:\s*|[—-]\s*)",
                        "",
                        cur_vis,
                        flags=re.IGNORECASE,
                    ).strip()[:280]
                cur_txt = str(beat.get("on_screen_text") or "").strip()
                if re.match(r"^NUMBER\s+\d+\s*[:—–-]\s*", cur_txt, flags=re.IGNORECASE):
                    beat["on_screen_text"] = re.sub(r"^NUMBER\s+\d+\s*[:—–-]\s*", "", cur_txt, flags=re.IGNORECASE).strip()[:48]
            continue

        if ch_n >= 1 and ch_n not in seen_ch_lead:
            seen_ch_lead.add(ch_n)
            seq_n = ch_seq_map.get(ch_n, ch_n)
            beat["chapter_label"] = f"#{seq_n}"
            orig_n = str(beat.get("narration") or "")
            new_n = ensure_spoken_number_lead(orig_n, seq_n, item_label=item_lbl)
            if new_n != orig_n:
                beat["narration"] = new_n
                beat["caption_text"] = new_n
                beat["tts_text"] = apply_pronunciation_dict(new_n)
            cur_vis = str(beat.get("on_screen_visual") or beat.get("ai_prompt") or beat.get("exact_query") or beat.get("chapter_title") or "").strip()
            if cur_vis and not cur_vis.upper().startswith(f"BOLD NUMBER {seq_n}"):
                cur_vis = re.sub(r"^BOLD\s+NUMBER\s+\d+\s*(?:pops up alone on screen FIRST\s*[—-]\s*then cut to:\s*|[—-]\s*)", "", cur_vis, flags=re.IGNORECASE).strip()
                beat["on_screen_visual"] = f"BOLD NUMBER {seq_n} pops up alone on screen FIRST — then cut to: {cur_vis}"[:280]
            elif not cur_vis:
                beat["on_screen_visual"] = f"BOLD NUMBER {seq_n} pops up alone on screen FIRST"
            if not str(beat.get("on_screen_text") or "").strip():
                beat["on_screen_text"] = f"NUMBER {seq_n}"
        elif ch_n in ch_seq_map:
            beat["chapter_label"] = f"#{ch_seq_map[ch_n]}"

    # Ensure hook beats explicitly carry chapter_number=0 and is_numbered flag
    for hb in hook_beats:
        hb["chapter_number"] = 0
        hb["chapter_label"] = ""
        hb["is_numbered"] = is_numbered

    # Build combined render-ready sequence (`scenes`) starting with hook_beats then body beats
    topic_context = f"{title} {topic} {' '.join(str(b.get('narration') or '') for b in normalized_beats[:8])}"
    primary_mood = normalize_mood(raw.get("music_mood") or raw.get("mood"), context_text=topic_context)

    combined_scenes: list[dict[str, Any]] = []
    for seq_idx, beat in enumerate([*hook_beats, *normalized_beats], start=1):
        item = dict(beat)
        item["beat_number"] = seq_idx
        item["scene_number"] = seq_idx
        item["is_numbered"] = is_numbered
        # Keep a consistent episode-wide music_mood on every beat (Rule 5)
        item["music_mood"] = primary_mood
        item["mood"] = primary_mood
        if not item.get("music_cue"):
            item["music_cue"] = f"subtle {primary_mood} bed"
        combined_scenes.append(item)

    hook = " ".join(hb["narration"] for hb in hook_beats[:3]).strip()
    if not hook:
        hook = strip_banned_intro(scrub_banned_fillers(str(raw.get("hook") or "")))

    chapters = [chapter_map[k] for k in sorted(chapter_map.keys()) if k >= 1]
    if not chapters:
        chapters = [{"chapter_number": 1, "chapter_label": "#1", "chapter_title": title, "open_loop_bridge": ""}]

    description = scrub_banned_fillers(str(raw.get("youtube_description") or "").strip())
    if not description:
        description = f"{hook}\n\nWatch {title} until the final twist."

    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()][:20]
    raw_hashtags = raw.get("hashtags") or []
    hashtags: list[str] = []
    if isinstance(raw_hashtags, list):
        for tg in raw_hashtags:
            slug = re.sub(r"[^A-Za-z0-9_]", "", str(tg or "").strip().lstrip("#"))
            if slug and f"#{slug}".lower() not in {h.lower() for h in hashtags}:
                hashtags.append(f"#{slug}")
            if len(hashtags) >= 5:
                break

    chosen_topic = scrub_banned_fillers(str(raw.get("chosen_topic") or topic)).strip()[:140]
    thumbnail_idea = scrub_banned_fillers(str(raw.get("thumbnail_idea") or "")).strip()[:200]
    thumbnail_text = scrub_banned_fillers(str(raw.get("thumbnail_text") or "")).strip()[:40]
    ending_takeaway = scrub_banned_fillers(str(raw.get("ending_takeaway") or "")).strip()[:200]
    comment_prompt = scrub_banned_fillers(str(raw.get("comment_prompt") or "")).strip()[:180]

    locked_niche = canonicalize_niche(primary_niche) or canonicalize_niche(str(raw.get("primary_niche") or ""))
    if locked_niche not in CHANNEL_NICHES:
        locked_niche = detect_primary_niche(chosen_topic or title or topic)
    recent_knowledge = scrub_banned_fillers(
        str(raw.get("recent_knowledge") or raw.get("recent_knowledge_anchor") or "")
    ).strip()[:280]

    # Backfill 4-beat chapter story roles (`scene_hook | mechanism | catch | bridge`) per chapter when omitted
    ch_role_groups: dict[int, list[dict[str, Any]]] = {}
    for b in normalized_beats:
        ch_role_groups.setdefault(int(b.get("chapter_number") or 1), []).append(b)
    for _cn, ch_bs in ch_role_groups.items():
        ch_len = len(ch_bs)
        for pos, b in enumerate(ch_bs):
            if not str(b.get("role") or "").strip():
                b["role"] = normalize_chapter_role("", beat_pos=pos, chapter_len=ch_len)

    central_thread = scrub_banned_fillers(
        str(raw.get("central_thread") or raw.get("centralThread") or raw.get("thesis") or hook or ending_takeaway or title)
    ).strip()[:280]
    thesis = scrub_banned_fillers(
        str(raw.get("thesis") or central_thread)
    ).strip()[:280]

    return {
        "primary_niche": locked_niche,
        "is_numbered": is_numbered,
        "recent_knowledge": recent_knowledge,
        "thesis": thesis,
        "central_thread": central_thread,
        "chosen_topic": chosen_topic,
        "title": title,
        "video_title": title,  # backward compatibility
        "thumbnail_idea": thumbnail_idea,
        "thumbnail_text": thumbnail_text,
        "ending_takeaway": ending_takeaway,
        "comment_prompt": comment_prompt,
        "hashtags": hashtags,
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


def load_recent_niches(niche_history_path: Path) -> list[str]:
    if not niche_history_path.exists():
        return []
    try:
        data = json.loads(niche_history_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            out: list[str] = []
            for item in data:
                canon = canonicalize_niche(str(item))
                if canon:
                    out.append(canon)
            return out
    except Exception:
        return []
    return []


def save_recent_niche(niche_history_path: Path, niche: str, max_items: int = 20) -> None:
    canon = canonicalize_niche(niche)
    if not canon:
        return
    recent = load_recent_niches(niche_history_path)
    recent.append(canon)
    recent = recent[-max_items:]
    niche_history_path.parent.mkdir(parents=True, exist_ok=True)
    niche_history_path.write_text(json.dumps(recent, indent=2, ensure_ascii=False), encoding="utf-8")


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

    # Optional Groq (OpenAI-compatible) fallback when GEMINI fails/exhausts quota
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        try:
            groq_text = _generate_with_groq(
                contents=contents,
                system_instruction=system_instruction,
                max_output_tokens=min(8192, max_output_tokens),
                api_key=groq_key,
            )
            if groq_text:
                return groq_text
        except Exception as exc:
            last_err = exc
            print(f"Groq fallback failed ({str(exc)[:180]}).", file=sys.stderr, flush=True)

    raise RuntimeError(f"All Gemini (and Groq fallback) models failed: {last_err}")


def _generate_with_groq(
    contents: str,
    system_instruction: str,
    max_output_tokens: int = 8192,
    api_key: str = "",
) -> str:
    """OpenAI-compatible Groq JSON fallback with active model rotation and 404 recovery."""
    content, used_model = call_groq_chat_completion(
        messages=[
            {"role": "system", "content": system_instruction + "\n\nRespond with valid JSON ONLY."},
            {"role": "user", "content": contents},
        ],
        api_key=api_key,
        json_mode=True,
        temperature=0.4,
        max_tokens=max(512, min(8192, int(max_output_tokens))),
        timeout=120,
        user_agent="YouTubeAutomatePipeline/1.0",
        log_fn=lambda msg: print(msg, flush=True),
    )
    print(f"Groq fallback succeeded ({used_model}).", flush=True)
    return content


def generate_outline(
    client: genai.Client,
    topic_or_niche: str,
    expected_count: int | None,
    primary_model: str,
    past_titles_list: str,
    primary_niche: str | None = None,
) -> list[dict[str, Any]]:
    """Stage 1: Lock a strict single-niche entity outline JSON BEFORE writing any narration."""
    target_n = expected_count if expected_count is not None else 5
    locked_niche = primary_niche if (primary_niche in CHANNEL_NICHES) else detect_primary_niche(topic_or_niche)
    niche_lock = build_niche_isolation_block(locked_niche, topic_or_niche)
    broad_note = (
        f"IMPORTANT: The input '{topic_or_niche}' is broad — do NOT mix categories. "
        f"Choose ONE fresh, cohesive documentary premise strictly inside '{locked_niche}' ONLY.\n"
        if is_broad_multi_niche_prompt(topic_or_niche)
        else ""
    )
    from style_variants import pick_long_style
    story_angle = pick_long_style(f"{locked_niche} {topic_or_niche}", persist=False)["storyAngle"]
    angle_note = (
        f"Narrative Angle For This Film ({story_angle['label']}): {story_angle['instruction']}\n"
    )
    base_prompt = (
        f"Topic / Niche Input: {topic_or_niche}\n"
        f"{niche_lock}\n"
        f"{broad_note}"
        f"{angle_note}"
        f"Create a locked outline with EXACTLY {target_n} distinct, real-world named entries ALL 100% inside '{locked_niche}' "
        "(id, proper_name, country_or_region, coordinates_or_context, search_queries [2-3 concrete entity queries], "
        "target_words [160-220], chapter_label, chapter_title, core_hazard_or_subject).\n"
        "Every entry must be a real verifiable subject with exact proper name and coordinates/context.\n"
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
        errors = validate_outline(
            outline,
            expected_count=expected_count or target_n,
            primary_niche=locked_niche,
            topic=topic_or_niche,
        )
        if not errors:
            print(
                f"Stage 1 outline locked [niche='{locked_niche}'] ({len(outline)} entries): "
                + ", ".join(e["proper_name"] for e in outline),
                flush=True,
            )
            return outline
        last_errors = errors
        repair_note = "\n".join(f"- {err}" for err in errors)
        print(f"Stage 1 outline validation failed (attempt {attempt}/3): {errors}", file=sys.stderr)
    raise ValueError(f"Failed to produce a valid entity-locked outline after 3 attempts: {last_errors}")


CHAPTER_SYSTEM_INSTRUCTION = """You are an expert Love & Relationships documentary storyteller and automated video pipeline director writing ONE cohesive chapter JSON object for Kokoro-ONNX narration + FFmpeg documentary assembly. Every chapter must feel like part of ONE unbroken arc — never a dry list of facts or separate mini-essays stitched together.
CORE STYLE & UNBROKEN ARC RULES (WEAVE BACK TO `thesis` / `central_thread`):
- LOVE & RELATIONSHIPS ANGLE LOCK (CRITICAL): Stay 100% inside the single locked `primary_niche` from [Red Flags | Science of Attraction | Specific Scenarios].
- CORE HOOK & ANTI-GENERIC RULE: Pair concrete romantic behaviors/scenarios with ONE scientific principle framed as a hidden truth. NEVER use weak generic lines like "Relationships are hard."
- ONE UNBROKEN ARC: Never use bulleted list transitions ("First", "Number 5", "Next"). Connect thoughts with natural cause-and-effect bridges ("What you're feeling isn't...", "Here's the fascinating part...", "But there's even more to it...", "So no, it's not...").
- Tag every beat with `"stage"` from `cold_open | stakes | reframe | mechanism_1 | mechanism_2 | timing | callback_close` AND `"role"` (`scene_hook | mechanism | catch | bridge`).
- SPOKEN CADENCE & COMPLETE SENTENCES: Use natural contractions ("isn't", "don't", "it's", "aren't"). Alternate vivid emotional stakes with short, punchy payoffs. End every complete beat on terminal punctuation (. ? !) — NEVER on a dangling word (often, of, them, which, and).
- CALLBACK ENDING: Tie the final chapter back to the opening hook and reframe the hidden relationship truth — NO tacked-on generic CTA.
GLITCH-PROOF TTS & VISUAL GROUNDING:
- Output BOTH `"caption_text"` (exact spelling/casing for subtitles — never overwritten by ASR/STT) and `"tts_text"` (phonetic/normalized spoken form for tricky psychological terms).
- Every beat MUST include ONE subject-locked `"visual_query"`, `"subject_type"` (close_up, couple, portrait, diagram, text_message, lifestyle, archival), and `"forbidden_terms"` (blocking costumes, cosplay, masks, pets, unrelated food/objects, unkeyed green screens, cartoons, memes, volcano, space, planet).
- Also include `"anchor_phrase"`, `"on_screen_visual"`, `"on_screen_text"` (2–4 bold words), `"music_cue"`, `"camera_motion"` from ["zoom_in_slow", "zoom_out_slow", "pan_left", "pan_right", "shake_intense"], `"overlay"` from ["embers_fire", "fog_mist", "dust_particles", "rain_storm", "light_rays", "none"], and `"sfx"` from ["whoosh", "boom_impact", "roar_growl", "wind_ambience", "chapter_boom", "none"].
Output strictly valid JSON ONLY (no markdown fences, no trailing commas, no commentary):
{
  "open_loop_bridge": "Clean conversational transition line handing momentum to the next chapter.",
  "beats": [
    {
      "role": "scene_hook",
      "caption_text": "When affection turns unpredictable, your brain stops reacting to love and starts chasing relief. That shift happens quietly.",
      "tts_text": "When affection turns unpredictable, your brain stops reacting to love and starts chasing relief. That shift happens quietly.",
      "anchor_phrase": "chasing relief",
      "on_screen_visual": "Quiet close-up of a person waiting beside a dim glowing phone screen near a rainy window at dusk.",
      "on_screen_text": "CHASING RELIEF",
      "music_cue": "steady solemn bed",
      "media_type": "video",
      "visual_source": "stock",
      "visual_query": "person waiting phone message night window",
      "subject_type": "close_up",
      "forbidden_terms": ["pet", "dog", "cat", "food", "recipe", "green screen", "chroma key", "cartoon", "meme", "volcano", "space", "planet"],
      "stock_queries": ["person checking phone night", "rainy window twilight portrait", "couple silhouette apart"],
      "must_include_any": ["phone", "window", "person", "couple", "night"],
      "reject_if_any": ["fruit", "food", "pet", "volcano", "planet", "space", "cartoon", "green screen"],
      "ai_prompt": "",
      "camera_motion": "zoom_in_slow",
      "overlay": "fog_mist",
      "sfx": "chapter_boom",
      "sfx_event": "chapter_boom",
      "sfx_tag": "chapter_boom",
      "mood": "solemn"
    }
  ]
}"""

META_SYSTEM_INSTRUCTION = """You are an expert YouTube relationship-psychology scriptwriter and automated video pipeline director (Kokoro-ONNX warm human narration).
CORE RETENTION & LOVE & RELATIONSHIPS ANGLE LOCK RULES:
- ANGLE LOCK (CRITICAL): Stay 100% inside Love & Relationships and the single locked `primary_niche` from [Red Flags | Science of Attraction | Specific Scenarios]. NEVER blend or drift back into general non-relationship psychology, Nature, Earth, Animals, Space, History, or Mysteries.
- CORE HOOK FORMULA: Pick ONE specific behavior or painful moment. Explain it with ONE scientific principle (attachment theory, intermittent reinforcement, dopamine loops, cognitive load, oxytocin) framed as a 'secret' or hidden 'truth'. Reject weak generic lines like "Relationships are hard."
- Lock onto the single chosen behavior/scenario from first word to last (zero drift, fluff, or rambling).
- Every sentence adds new insight or emotional clarity.
- Write a punchy 5-SECOND HOOK: paste the Clickable Title boldly front-center at 0:00 as Beat 1's voiceover calls out that title FIRST, immediately followed by the razor-sharp hidden-truth tension.
- Use short 6-12 word sentences, natural contractions, ellipses "..." before big reveals, and clean terminal punctuation.
- Provide `thumbnail_idea` (high-contrast emotional visual concept), `thumbnail_text` (2-3 bold words), `ending_takeaway` (1-sentence main takeaway), `comment_prompt` (1 relatable question), and `hashtags` (3-5 exact relationship hashtags).
- Include `anchor_phrase`, `"media_type": "video"` (preferred) or `"image"`, `"camera_motion"` from ["zoom_in_slow", "zoom_out_slow", "pan_left", "pan_right", "shake_intense"], `"overlay"` from ["embers_fire", "fog_mist", "dust_particles", "rain_storm", "light_rays", "none"], `"sfx"` from ["whoosh", "boom_impact", "roar_growl", "wind_ambience", "none"], and ONE consistent `"music_mood"`.
Output strictly valid JSON ONLY (no markdown fences, no trailing commas, no commentary):
{
  "chosen_topic": "Exact single relationship topic in 1 line",
  "title": "Short clear curiosity-driven relationship title (max 65 chars)",
  "thumbnail_idea": "Simple high-contrast emotional couple/phone visual concept",
  "thumbnail_text": "2-3 BOLD WORDS",
  "ending_takeaway": "1-sentence simple takeaway tied to the hook",
  "comment_prompt": "1 relatable question to spark comments",
  "hashtags": ["#RelationshipPsychology", "#AttachmentTheory", "#DatingAdvice", "#RedFlags"],
  "recommended_voice": "en-US-AndrewMultilingualNeural",
  "tts_rate": "+0%",
  "music_mood": "solemn",
  "mood": "solemn",
  "youtube_description": "2-sentence curiosity-driven summary with relevant hashtags",
  "tags": ["relationships", "dating psychology", "red flags"],
  "hook_beats": [
    {
      "narration": "Here is why your brain craves someone who pulls away.",
      "anchor_phrase": "pulls away",
      "media_type": "video",
      "visual_source": "stock",
      "stock_queries": ["couple standing apart dusk", "woman checking phone night", "rainy window twilight"],
      "must_include_any": ["couple", "woman", "phone", "window", "night"],
      "reject_if_any": ["fruit", "food", "pet", "volcano", "planet", "space", "cartoon", "green screen"],
      "ai_prompt": "",
      "camera_motion": "zoom_in_slow",
      "overlay": "rain_storm",
      "sfx": "wind_ambience",
      "sfx_event": "wind_ambience",
      "sfx_tag": "wind_ambience",
      "mood": "solemn"
    }
  ]
}"""


def _generate_script_by_chapter(
    client: genai.Client,
    topic_or_niche: str,
    outline: list[dict[str, Any]],
    primary_model: str,
    past_titles_list: str,
    primary_niche: str | None = None,
) -> dict[str, Any]:
    """Resilient fallback: generate metadata + each chapter independently as small JSON payloads
    so Gemini never truncates mid-document even for long listicles."""
    locked_niche = primary_niche if (primary_niche in CHANNEL_NICHES) else detect_primary_niche(topic_or_niche)
    niche_lock = build_niche_isolation_block(locked_niche, topic_or_niche)
    print(f"Falling back to chapter-by-chapter JSON generation [niche='{locked_niche}'] to prevent truncation...", flush=True)
    meta_prompt = (
        f"Topic: {topic_or_niche}\n"
        f"{niche_lock}\n"
        f"Locked entries: {', '.join(e['proper_name'] for e in outline)}\n"
        "Generate ONLY the primary_niche, title (<=65 chars), youtube_description, tags, and 2-3 punchy hook_beats "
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
    is_numbered_run = is_listicle_topic(topic_or_niche)
    for idx, entry in enumerate(outline):
        eid = int(entry.get("id") or idx + 1)
        pname = entry["proper_name"]
        region = entry["country_or_region"]
        next_hint = outline[idx + 1]["proper_name"] if idx + 1 < len(outline) else "the final payoff"
        target_w = int(entry.get("target_words") or 180)
        min_w = max(125, int(round(target_w * 0.75)))
        ord_w = ordinal_word(eid)
        num_w = number_word(eid)
        numbering_rule = (
            f"NUMBERING RULE (LISTICLE): Beat 1 MUST open by clearly announcing this is entry number {num_w} / the {ord_w} item (e.g., 'Number {num_w}. Next, we move to {pname}.'). Finish the previous point completely before transitioning."
            if is_numbered_run
            else f"STORY FLOW RULE (NON-LISTICLE): Do NOT say 'Number {num_w}' or use `#1` / `#2` labels. Continue the single cohesive story straight into {pname} with a natural narrative transition."
        )
        ch_prompt = (
            f"Write Chapter {eid} ({entry['chapter_label']}) for documentary '{topic_or_niche}'.\n"
            f"{niche_lock}\n"
            f"{STORYTELLING_NO_FLUFF_RULES}\n"
            f"Entity: {pname} ({region}, {entry['coordinates_or_context']}).\n"
            f"Core factual subject: {entry.get('core_hazard_or_subject') or pname}.\n"
            f"{numbering_rule}\n"
            f"MANDATORY LENGTH: Write at least {min_w} spoken words (target {target_w} spoken words — DO NOT stop early around 75 words!) across 14-20 vivid visual beats (~10-14 spoken words per beat).\n"
            f"Include `caption_text` (and identical `narration` fallback), `tts_text`, `anchor_phrase` (exact spoken words), `media_type` ('video' for Pixabay B-roll, 'image' for Wikimedia maps/diagrams/history), and `sfx_event` ONLY on chapter start or dramatic reveal.\n"
            f"STRICT: Mention '{pname}' explicitly multiple times. Clean spoken narration only (no brackets or stage cues). "
            "NEVER write 'this Brazilian rock', 'a Scottish island', 'the island', 'this island', 'that island', or 'that place'.\n"
            f"Finish this point COMPLETELY on a crisp payoff line before ending with an open_loop_bridge teasing {next_hint}.\n"
            "Return valid JSON ONLY."
        )
        ch_obj: dict[str, Any] = {}
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        for ch_attempt in range(1, 4):
            compact_hint = (
                "\nKeep JSON compact: 14-18 beats, 2 short `stock_queries`, 3 `reject_if_any` words max."
                if ch_attempt >= 2
                else ""
            )
            prompt_use = ch_prompt + compact_hint
            raw_ch = ""
            if ch_attempt == 3 and groq_key:
                try:
                    raw_ch = _generate_with_groq(
                        contents=prompt_use,
                        system_instruction=CHAPTER_SYSTEM_INSTRUCTION,
                        max_output_tokens=6144,
                        api_key=groq_key,
                    )
                except Exception as exc:
                    print(f"  Chapter {eid} Groq fallback error: {exc}", file=sys.stderr)
            if not raw_ch:
                raw_ch = generate_content_with_fallback(
                    client,
                    prompt_use,
                    primary_model=primary_model,
                    system_instruction=CHAPTER_SYSTEM_INSTRUCTION,
                    max_output_tokens=8192,
                )
            try:
                parsed_ch = parse_json_lenient(raw_ch)
                if isinstance(parsed_ch, dict):
                    raw_list = parsed_ch.get("beats") or parsed_ch.get("scenes")
                    if isinstance(raw_list, list) and raw_list:
                        parsed_ch["beats"] = raw_list
                        ch_obj = parsed_ch
                        break
            except json.JSONDecodeError as exc:
                print(f"  Chapter {eid} JSON parse failed (attempt {ch_attempt}/3): {exc}", file=sys.stderr)
        if not ch_obj and groq_key:
            try:
                raw_ch = _generate_with_groq(
                    contents=ch_prompt + "\nOutput compact valid JSON ONLY with key `beats`.",
                    system_instruction=CHAPTER_SYSTEM_INSTRUCTION,
                    max_output_tokens=6144,
                    api_key=groq_key,
                )
                parsed_ch = parse_json_lenient(raw_ch)
                if isinstance(parsed_ch, dict):
                    raw_list = parsed_ch.get("beats") or parsed_ch.get("scenes")
                    if isinstance(raw_list, list) and raw_list:
                        parsed_ch["beats"] = raw_list
                        ch_obj = parsed_ch
            except Exception as exc:
                print(f"  Chapter {eid} final Groq fallback failed: {exc}", file=sys.stderr)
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
                if is_numbered_run:
                    item.setdefault("pattern_interrupt", "chapter_card")
                    item["narration"] = ensure_spoken_number_lead(
                        str(item.get("narration") or item.get("caption_text") or ""),
                        eid,
                        item_label="place" if any(k in topic_or_niche.lower() for k in ("place", "island", "city", "country", "destination", "wonder", "lake", "beach", "travel")) else "one",
                    )
                else:
                    cleaned_lead = strip_robotic_number_lead(str(item.get("narration") or item.get("caption_text") or ""))
                    if cleaned_lead:
                        item["narration"] = cleaned_lead
                        item["caption_text"] = cleaned_lead
            all_beats.append(item)

    hook_beats = meta.get("hook_beats") if isinstance(meta.get("hook_beats"), list) else []
    if not hook_beats and all_beats:
        hook_beats = [dict(all_beats[0], pattern_interrupt="cut_to_close_up", sfx_tag="boom")]

    return {
        "primary_niche": locked_niche,
        "chosen_topic": str(meta.get("chosen_topic") or topic_or_niche)[:140],
        "title": str(meta.get("title") or topic_or_niche)[:65],
        "thumbnail_idea": str(meta.get("thumbnail_idea") or "")[:200],
        "thumbnail_text": str(meta.get("thumbnail_text") or "")[:40],
        "ending_takeaway": str(meta.get("ending_takeaway") or "")[:200],
        "comment_prompt": str(meta.get("comment_prompt") or "")[:180],
        "hashtags": meta.get("hashtags") if isinstance(meta.get("hashtags"), list) else [],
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
2. Awkward phrases or typos so every sentence reads naturally out loud.
3. Strip ANY brackets, parentheses, asterisks, speaker labels, or stage cues (Edge TTS reads them aloud!).
4. Add phonetic spacing or hyphens ONLY if a foreign proper noun is commonly mispronounced by TTS.
5. Keep the exact same JSON structure, chapter count, beat count, and word count.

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

    locked_niche = str(script.get("primary_niche") or "").strip()
    niche_guard = (
        f"5. NICHE ISOLATION: Keep narration 100% locked inside '{locked_niche}'. Do NOT introduce facts, metaphors, or trivia from any other category.\n"
        if locked_niche
        else ""
    )
    prompt = (
        "You are a documentary copy editor preparing a script for text-to-speech (edge-tts).\n\n"
        "Review the JSON narration below and fix:\n"
        "1. Spelling and exact proper nouns (places, people, scientific terms). Never invent or swap words.\n"
        "2. Awkward phrases or typos so every sentence reads smoothly out loud.\n"
        "3. Add phonetic spacing or hyphens ONLY if a foreign proper noun is commonly mispronounced by TTS.\n"
        "4. Keep the exact same JSON structure, chapter count, and word count.\n"
        f"{niche_guard}\n"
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
        ed_nar = clean_narration_for_tts(str(ed.get("narration") or "")) if isinstance(ed, dict) else ""
        if ed_nar:
            item["narration"] = ed_nar
            item["anchor_phrase"] = _extract_anchor_phrase(
                ed_nar,
                candidate=str(item.get("anchor_phrase") or ""),
                fallback_query=str(item.get("exact_query") or ""),
            )
        new_hooks.append(item)

    new_chapters: list[dict[str, Any]] = []
    for orig, ed in zip(chapters, ed_chapters):
        item = dict(orig)
        if isinstance(ed, dict):
            ed_title = str(ed.get("chapter_title") or "").strip()
            ed_bridge = clean_narration_for_tts(str(ed.get("open_loop_bridge") or ""))
            if ed_title:
                item["chapter_title"] = ed_title[:70]
            if ed_bridge:
                item["open_loop_bridge"] = ed_bridge[:180]
        new_chapters.append(item)

    new_body: list[dict[str, Any]] = []
    for orig, ed in zip(body_beats, ed_beats):
        item = dict(orig)
        ed_nar = clean_narration_for_tts(str(ed.get("narration") or "")) if isinstance(ed, dict) else ""
        if ed_nar:
            item["narration"] = ed_nar
            item["anchor_phrase"] = _extract_anchor_phrase(
                ed_nar,
                candidate=str(item.get("anchor_phrase") or ""),
                fallback_query=str(item.get("exact_query") or ""),
            )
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
    recent_niches: list[str] | None = None,
    explicit_niche: str | None = None,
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

    locked_niche = detect_primary_niche(
        topic_or_niche,
        recent_niches=recent_niches,
        explicit_niche=explicit_niche,
    )
    niche_lock = build_niche_isolation_block(locked_niche, topic_or_niche)
    print(f"Primary niche LOCKED for this long video: '{locked_niche}' (100% single-niche isolation enforced).", flush=True)

    expected_count = extract_listicle_count(topic_or_niche)
    outline = generate_outline(
        client=client,
        topic_or_niche=topic_or_niche,
        expected_count=expected_count,
        primary_model=model,
        past_titles_list=past_titles_list,
        primary_niche=locked_niche,
    )
    outline_total_words = sum(int(e.get("target_words") or 180) for e in outline)
    target_words = max(outline_total_words + 60, max(850, min(1400, target_minutes * 130)))
    target_beats = max(len(outline) * 18, min(115, int(round(target_minutes * 18))))

    is_numbered_topic = is_listicle_topic(topic_or_niche, expected_count=expected_count)
    numbering_edit_rule = (
        f"- THIS IS A LISTICLE/COUNTDOWN (`is_numbered: true`): Output EXACTLY {len(outline)} entries in `chapters` matching outline ids 1..{len(outline)} with ascending `chapter_label` (`#1`, `#2`, ..., `#{len(outline)}`). Beat 1 of every chapter MUST explicitly announce the transition (e.g., 'Number one. First up is ...', 'Number two. Next, we move to ...') AND set `on_screen_visual` starting with 'BOLD NUMBER X pops up alone on screen FIRST — then cut to: ...'. Finish each previous point completely before transitioning to the next!\n"
        if is_numbered_topic
        else f"- THIS IS A SINGLE-STORY DOCUMENTARY (`is_numbered: false`): Do NOT force 'Number 1, Number 2' prefixes, `#1` labels, or bold solo number cards! Write {len(outline)} cohesive story acts that pull the viewer forward like an irresistible documentary film, finishing each thought cleanly before transitioning.\n"
    )
    outline_json_str = json.dumps(outline, indent=2, ensure_ascii=False)
    base_prompt = (
        f"Topic / Niche Input: {topic_or_niche}\n"
        f"{niche_lock}\n"
        f"{CORE_STYLE_RULES}\n"
        f"{RECENT_KNOWLEDGE_PROFESSIONAL_RULES}\n"
        f"{STORYTELLING_NO_FLUFF_RULES}\n"
        f"{WRITE_FOR_EAR_RULES}\n"
        f"LOCKED OUTLINE ({len(outline)} entries — MUST match count exactly and use every `proper_name` explicitly):\n"
        f"{outline_json_str}\n\n"
        f"Target duration: {target_minutes} minutes (~{target_words} spoken words across 3-4 `hook_beats` + ~{target_beats} fast 2-4.5 second `beats`, ~5-10 spoken words per beat).\n"
        f"{LONG_SCRIPT_STRUCTURE_RULES}\n"
        "CRITICAL EDITING & UNBROKEN-ARC RULES:\n"
        f"- Set `\"is_numbered\": {'true' if is_numbered_topic else 'false'}` and include both `\"thesis\"` and `\"central_thread\"` (ONE central mystery/claim established in the cold open and resolved in `callback_close`).\n"
        f"{numbering_edit_rule}"
        "- Map the narrative seamlessly across the 7-stage unbroken arc via `\"stage\"`: `cold_open | stakes | reframe | mechanism_1 | mechanism_2 | timing | callback_close` (keeping chapter `\"role\"`: `scene_hook | mechanism | catch | bridge`).\n"
        "- Never use bulleted list transitions (`First`, `Number 5`, `Next`). Use natural contractions (`isn't`, `don't`, `it's`, `aren't`) and complete grammatical sentences ending in `. ? !` with zero dangling words.\n"
        "- Output BOTH `\"caption_text\"` (exact spelling/casing) and `\"tts_text\"` (phonetic/normalized spoken form for tricky psychological terms) on EVERY beat.\n"
        "- Visual Grounding: include ONE subject-locked `\"visual_query\"`, `\"subject_type\"` (close_up, couple, portrait, diagram, text_message, lifestyle, archival), and `\"forbidden_terms\"` (blocking costumes, cosplay, masks, pets, unrelated food/objects, unkeyed green screens, cartoons, memes, volcano, space, planet) on every beat.\n"
        "- Beat 1 of `hook_beats` (`chapter_number: 0`, NEVER `1`!) MUST call out the Clickable Title FIRST before launching straight into the hidden-truth hook (reject weak generic lines like 'Relationships are hard.').\n"
        "- Never hold one visual for an entire paragraph: break every narration segment into short 2-4.5s visual beats (5-10 spoken words each; 18-24 beats per chapter).\n"
        "- Include `anchor_phrase`, `on_screen_visual`, `on_screen_text`, and `music_cue` on EVERY beat.\n"
        "- Prefer `\"media_type\": \"video\"` (Pixabay video B-roll) for couples, portraits, texting, quiet rooms, walks, arguments, and emotional moments; use `\"media_type\": \"image\"` (Wikimedia Commons + Ken Burns) ONLY for clean diagrams or historical/archival imagery.\n"
        "- Consistent episode-wide `music_mood` from [\"mysterious\", \"solemn\", \"eerie_arctic\", \"tense_disaster\"]; subtle `sfx_event` (`\"chapter_boom\"`, `\"whoosh\"`, `\"riser\"`, `\"boom\"`) ONLY on transitions or dramatic beats (`\"none\"` elsewhere).\n"
        "- Mention the exact `proper_name` (behavior/principle/scenario) inside its own chapter's narration. NEVER write generic placeholders or drift back into retired niches (Nature, Earth, Animals, Space, History, Mysteries).\n"
        "- Every chapter title MUST contain or match its `proper_name` and real relationship subject.\n"
        "- End with a `callback_close` echoing the opening hook and reframing `thesis` — NO tacked-on generic CTA. Include `ending_takeaway`, `comment_prompt`, and 3-5 exact relationship `hashtags`.\n"
        f"Do NOT repeat or overlap with these previously published titles:\n{past_titles_list}\n"
        "Return ONLY valid, complete JSON with NO markdown fences and NO trailing commas."
    )

    repair_note = ""
    last_validation: dict[str, Any] = {}
    json_parse_failures = 0
    truncation_failures = 0
    for attempt in range(1, 4):
        if json_parse_failures >= 2 or truncation_failures >= 1:
            if truncation_failures >= 1:
                print(
                    f"Switching to chapter-by-chapter generation (attempt {attempt}/3) to meet full per-chapter word budgets...",
                    flush=True,
                )
            parsed = _generate_script_by_chapter(
                client=client,
                topic_or_niche=topic_or_niche,
                outline=outline,
                primary_model=model,
                past_titles_list=past_titles_list,
                primary_niche=locked_niche,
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
            script = normalize_script(
                parsed,
                topic=topic_or_niche,
                outline=outline,
                expected_count=expected_count,
                primary_niche=locked_niche,
            )
        except Exception as exc:
            repair_note = f"- Structural parse error: {exc}"
            print(f"Stage 2 script normalization failed (attempt {attempt}/3): {exc}", file=sys.stderr)
            continue

        def _repair_generic_placeholders(target_script: dict[str, Any]) -> int:
            ol_names: dict[int, str] = {
                int(e.get("id") or i): str(e.get("proper_name") or "").strip()
                for i, e in enumerate(outline, start=1)
                if str(e.get("proper_name") or "").strip()
            }
            ch_names: dict[int, str] = {}
            for ch in (target_script.get("chapters") or []):
                if isinstance(ch, dict):
                    cn = int(ch.get("chapter_number") or 0)
                    pn = str(ch.get("proper_name") or ol_names.get(cn) or "").strip()
                    if cn >= 1 and pn:
                        ch_names[cn] = pn
            repaired_beats = 0
            fallback_name = next(iter(ol_names.values()), "")
            for b in [*(target_script.get("hook_beats") or []), *(target_script.get("beats") or [])]:
                if not isinstance(b, dict):
                    continue
                nar = str(b.get("narration") or "")
                if not nar or not find_generic_placeholders(nar):
                    continue
                cn = int(b.get("chapter_number") or 0)
                pname = str(b.get("proper_name") or ch_names.get(cn) or ol_names.get(cn) or "").strip()
                if not pname and cn == 0:
                    pname = fallback_name
                if not pname:
                    continue
                updated = nar
                for pat, _lbl in GENERIC_PLACEHOLDER_PATTERNS:
                    # Replace placeholder cleanly while keeping any trailing possessive `'s` intact
                    updated = re.sub(pat, pname, updated, flags=re.IGNORECASE)
                # Clean accidental doubled proper_name (e.g. "Poveglia Poveglia")
                dup_re = re.compile(rf"\b({re.escape(pname)})\s+\1\b", flags=re.IGNORECASE)
                updated = dup_re.sub(pname, updated)
                if updated != nar:
                    b["narration"] = updated
                    repaired_beats += 1
            if repaired_beats:
                print(
                    f"Auto-replaced generic placeholder(s) in {repaired_beats} beat(s) with locked proper_name.",
                    flush=True,
                )
            return repaired_beats

        _repair_generic_placeholders(script)
        validation = validate_script_against_outline(
            script,
            outline=outline,
            expected_count=expected_count,
            primary_niche=locked_niche,
            topic=topic_or_niche,
        )
        if not validation["valid"]:
            def _find_short_sections(val_obj: dict[str, Any]) -> list[dict[str, Any]]:
                out_short: list[dict[str, Any]] = []
                for st in (val_obj.get("section_stats") or []):
                    tgt_w = int(st.get("target_words") or 180)
                    min_req = max(85, int(round(tgt_w * 0.62)))
                    if int(st.get("word_count") or 0) < min_req:
                        out_short.append(st)
                return out_short

            short_sections = _find_short_sections(validation)
            expanded_any = False
            for exp_round in range(1, 3):
                if not short_sections:
                    break
                round_changed = False
                for st in short_sections:
                    ch_id = int(st.get("id") or 1)
                    pname = str(st.get("proper_name") or "").strip()
                    cur_words = int(st.get("word_count") or 0)
                    tgt_words = int(st.get("target_words") or 180)
                    min_req = max(85, int(round(tgt_words * 0.62)))
                    # Aim comfortably past target (or at least +45 words above min_req)
                    need_words = max(70, max(tgt_words - cur_words + 20, min_req - cur_words + 45))
                    extra_beats_n = max(6, min(12, int(round(need_words / 12))))
                    entry = next((e for e in outline if int(e.get("id") or 0) == ch_id), {})
                    existing_beats = [
                        b for b in (script.get("beats") or [])
                        if int(b.get("chapter_number") or 0) == ch_id
                    ]
                    existing_lines = " ".join(str(b.get("narration") or b.get("caption_text") or "") for b in existing_beats)
                    exp_prompt = (
                        f"Continue Chapter {ch_id} ('{pname}', {entry.get('country_or_region', '')}) "
                        f"with EXACTLY {extra_beats_n} additional documentary visual beats (~{need_words} spoken words total, "
                        "about 11-15 spoken words per beat).\n"
                        f"Current narration (do NOT repeat verbatim): {existing_lines[:1200]}\n"
                        f"STRICT: Mention '{pname}' explicitly at least twice. Clean spoken sentences only (no brackets or stage cues). "
                        "Output BOTH `caption_text` and `narration` (identical text) on every beat. "
                        "Keep `stock_queries` short (2-3 words) and `reject_if_any` brief (3-4 words) so JSON stays compact.\n"
                        "NEVER write generic placeholders like 'the island', 'this place', or 'that place'.\n"
                        "Return valid JSON ONLY with key `beats` (same schema as CHAPTER_SYSTEM_INSTRUCTION)."
                    )
                    try:
                        raw_exp = generate_content_with_fallback(
                            client,
                            exp_prompt,
                            primary_model=model,
                            system_instruction=CHAPTER_SYSTEM_INSTRUCTION,
                            max_output_tokens=6144,
                        )
                        exp_obj = parse_json_lenient(raw_exp) if raw_exp else {}
                        extra_list = None
                        if isinstance(exp_obj, dict):
                            extra_list = exp_obj.get("beats") or exp_obj.get("scenes")
                        elif isinstance(exp_obj, list):
                            extra_list = exp_obj
                        if isinstance(extra_list, list) and extra_list:
                            new_items = []
                            for eb in extra_list:
                                if not isinstance(eb, dict):
                                    continue
                                eb_text = str(
                                    eb.get("caption_text") or eb.get("narration") or eb.get("captionText") or ""
                                ).strip()
                                if not eb_text:
                                    continue
                                item = dict(eb)
                                item["caption_text"] = eb_text
                                item["narration"] = eb_text
                                if not str(item.get("tts_text") or "").strip():
                                    item["tts_text"] = eb_text
                                item["chapter_number"] = ch_id
                                item.setdefault("chapter_title", entry.get("chapter_title") or pname)
                                item.setdefault("chapter_label", entry.get("chapter_label") or f"CH {ch_id}")
                                item.setdefault("proper_name", pname)
                                new_items.append(item)
                            if new_items:
                                merged_beats = list(script.get("beats") or [])
                                insert_at = len(merged_beats)
                                for mi, mb in enumerate(merged_beats):
                                    if int(mb.get("chapter_number") or 0) == ch_id:
                                        insert_at = mi + 1
                                updated_raw = dict(script)
                                updated_raw["beats"] = merged_beats[:insert_at] + new_items + merged_beats[insert_at:]
                                updated_raw.pop("validation", None)
                                script = normalize_script(
                                    updated_raw,
                                    topic=topic_or_niche,
                                    outline=outline,
                                    expected_count=expected_count,
                                    primary_niche=locked_niche,
                                )
                                expanded_any = True
                                round_changed = True
                                added_words = sum(
                                    len(str(x.get("narration") or x.get("caption_text") or "").split())
                                    for x in new_items
                                )
                                print(
                                    f"Expanded truncated Section {ch_id} ('{pname}', round {exp_round}/2) with "
                                    f"{len(new_items)} extra beats (+~{added_words} words; was {cur_words}, min {min_req}, target {tgt_words}).",
                                    flush=True,
                                )
                    except Exception as exc:
                        print(f"Section {ch_id} expansion round {exp_round}/2 failed ({exc}).", file=sys.stderr)
                if not round_changed:
                    break
                _repair_generic_placeholders(script)
                validation = validate_script_against_outline(
                    script,
                    outline=outline,
                    expected_count=expected_count,
                    primary_niche=locked_niche,
                    topic=topic_or_niche,
                )
                if validation["valid"]:
                    break
                short_sections = _find_short_sections(validation)
            if expanded_any:
                _repair_generic_placeholders(script)
                validation = validate_script_against_outline(
                    script,
                    outline=outline,
                    expected_count=expected_count,
                    primary_niche=locked_niche,
                    topic=topic_or_niche,
                )

            if not validation["valid"] and _find_short_sections(validation):
                truncation_failures += 1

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
    niche_history_path = history_path.parent / "recent_niches.json"
    past_titles = load_past_titles(history_path)
    recent_niches = load_recent_niches(niche_history_path)
    script = generate_script(
        topic_or_niche=topic_or_niche,
        model=args.model,
        past_titles=past_titles,
        target_minutes=max(2, min(15, args.target_minutes)),
        recent_niches=recent_niches,
    )

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
    doc_json_path = out_path.parent / "documentary_script.json"
    doc_json_path.write_text(json.dumps(build_long_documentary_json_output(script), indent=2, ensure_ascii=False), encoding="utf-8")
    outline_path = out_path.parent / "outline.json"
    outline_path.write_text(json.dumps(script.get("outline") or [], indent=2, ensure_ascii=False), encoding="utf-8")
    long_script_path = out_path.parent / "long_script.txt"
    long_script_path.write_text(format_structured_long_script(script), encoding="utf-8")
    save_past_title(history_path, script["title"])
    save_recent_niche(niche_history_path, str(script.get("primary_niche") or ""))

    print(
        f"Saved script '{script['title']}' [niche='{script.get('primary_niche', '')}'] "
        f"({len(script['hook_beats'])} hook beats, {len(script['chapters'])} chapters, "
        f"{len(script['beats'])} body beats, music_mood='{script['music_mood']}') to {out_path} "
        f"(documentary JSON -> {doc_json_path}, outline -> {outline_path}, editing script -> {long_script_path})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
