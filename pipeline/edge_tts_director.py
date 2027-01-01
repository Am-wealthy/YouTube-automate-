#!/usr/bin/env python3
"""
Expert YouTube Scriptwriter & Automated Video Pipeline Director for Edge-TTS + FFmpeg.

Takes any topic and generates strictly valid JSON optimized for energetic, human-sounding
Edge-TTS voice generation (+0% rate, +0Hz pitch, short punchy sentences, dramatic "..." pauses)
and automated FFmpeg/Remotion assembly (camera_motion, atmospheric overlay, and SFX cues).

Output Schema:
{
  "recommended_voice": "en-US-AndrewMultilingualNeural",
  "tts_rate": "+0%",
  "scenes": [
    {
      "scene_id": 1,
      "narration": "Short punchy line... with natural pauses.",
      "image_prompt": "Dynamic mid-action cinematic shot, camera angle, lighting, no text.",
      "camera_motion": "zoom_in_slow" | "zoom_out_slow" | "pan_left" | "pan_right" | "shake_intense",
      "overlay": "embers_fire" | "fog_mist" | "dust_particles" | "rain_storm" | "light_rays" | "none",
      "sfx": "whoosh" | "boom_impact" | "roar_growl" | "wind_ambience" | "none"
    }
  ]
}
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PRIMARY_VOICE = "en-US-AndrewMultilingualNeural"
SHORT_VOICE = "en-US-ChristopherNeural"
VOICE_FALLBACK_CHAIN: tuple[str, ...] = (
    "en-US-AndrewMultilingualNeural",  # Primary default (Andrew, US Baritone)
    "en-US-AndrewNeural",              # 1st fallback
    "en-US-BrianNeural",               # 2nd fallback (Brian, US Clear)
    "en-US-ChristopherNeural",         # 3rd fallback (Christopher, US Deep; SHORT_VOICE)
    "en-GB-RyanNeural",                # 4th fallback (Ryan, UK Editorial)
)
RECOMMENDED_VOICES: tuple[str, ...] = VOICE_FALLBACK_CHAIN
DEFAULT_TTS_RATE = "+0%"
DEFAULT_TTS_PITCH = "+0Hz"
MAX_SENTENCE_GUARD_WORDS = 22
SILENT_MAX_VOLUME_DB = -48.0
DEFAULT_MAX_AV_DRIFT_SEC = 0.5
TARGET_LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"
SOURCE_VIDEO_AUDIO_VOLUME = 0.16
AMBIENT_BED_VOLUME = 0.063  # -24 dB subtle background music bed (within -22 dB to -26 dB)
SFX_MIX_VOLUME = 0.18

DIRECTOR_CAMERA_MOTIONS: tuple[str, ...] = (
    "zoom_in_slow",
    "zoom_out_slow",
    "pan_left",
    "pan_right",
    "shake_intense",
)
DIRECTOR_OVERLAYS: tuple[str, ...] = (
    "embers_fire",
    "fog_mist",
    "dust_particles",
    "rain_storm",
    "light_rays",
    "none",
)
DIRECTOR_SFX: tuple[str, ...] = (
    "whoosh",
    "boom_impact",
    "roar_growl",
    "wind_ambience",
    "none",
)

WRITE_FOR_EAR_RULES = """### WRITE FOR THE EAR & PREVENT TTS GLITCHES (REQUIRED FOR KOKORO-ONNX):
1. Use natural contractions everywhere: "don't", "it's", "can't", "there's", "you'll", "wasn't", "they've", "we're" — never stiff uncontracted textbook phrasing.
2. Vary sentence length: follow a longer explanation with a punchy 3–6 word line. Never write monotonous blocks with the same rhythm.
3. Avoid dense, multi-syllable academic jargon unless essential. Explain the idea in plain English first.
4. Use punctuation to guide natural breathing and dramatic pauses before key reveals: em-dashes ("—"), ellipses ("..."), and crisp commas.
5. Never end a beat on a weak trailing word like "them.", "it.", or "that." right before a cut — end each beat on a strong, complete thought so audio trimming never clips a syllable.
6. Output TWO fields separately whenever any proper noun, foreign name, or science/code term could be mispronounced:
   - "caption_text": exact, correctly spelled text for on-screen subtitles (e.g., "The transcriptomic shift activates REP15 within hours.").
   - "tts_text": phonetic respelling for Kokoro ONLY (e.g., "The tran-scrip-TOH-mik shift activates R-E-P fifteen within hours.").
   - When no phonetic respelling is needed, set "tts_text" identical to "caption_text" (and keep "narration" equal to "caption_text")."""

HUMAN_PACING_RULES = """### VOICE & PACING RULES (KOKORO-ONNX — WARM, NATURAL, HUMAN DELIVERY):
1. Primary Voice Engine: Kokoro-ONNX (default documentary voice: "am_michael" for US male, "bm_george" for UK male, or "af_heart" for female) at speed=1.02 to 1.05 (default 1.03).
2. Write natural spoken narration for a FULL beat at a time (never robotic choppy fragments) so Kokoro's intonation flows naturally across sentences.
3. Human Rhythm Tricks:
   - Use natural contractions ("don't", "it's", "can't", "there's", "you'll").
   - Follow longer explanations with a punchy 3–6 word line.
   - Use em-dashes ("—"), ellipses ("..."), and commas for authentic breathing and pauses before reveals.
   - Never end a beat on a weak trailing word ("them.", "it.", "that."); close on a strong, complete thought.
   - Provide "caption_text" (exact subtitle spelling) and "tts_text" (phonetic respelling for hard proper nouns, foreign names, or science/code terms)."""

CORE_RETENTION_RULES = """### CORE SCRIPTWRITING & RETENTION RULES (APPLY STRICTLY TO EVERY TOPIC):
1. Lock onto the single chosen topic from the first word to the last — NEVER drift off-context, ramble, or repeat the same point in circles.
2. Explain every idea so simply and clearly that even a child can understand it, while still delivering real, useful value.
3. Every single sentence must add NEW information directly tied to the topic — delete all fluff, filler, and vague intros.
4. Pair every spoken line with a specific visual / B-roll cue so the clips on screen always match the exact point being made.
5. Keep the pace fast by changing the visual or camera action every 3 to 5 seconds.
6. Use the Curiosity Gap (Open Loops): tease a payoff early while staying 100% on-topic.
7. Open immediately with the exact subject and core hook in the first 2 seconds — cut throat-clearing ("Today we're going to explore...", "Did you know that...").
8. For Short-Form: ensure the final spoken sentence ends on a COMPLETE, sharp payoff line. NEVER append or repeat the opening hook sentence at the end, and NEVER cut off mid-sentence.
9. Close cleanly: blend the final takeaway into one sharp closing line, or make any closing CTA a 1-line curiosity tease directly tied to the topic — NEVER a flat generic question like "What should we cover next?".
10. Include 3 to 5 specific hashtags matching the exact topic.
11. LOVE & RELATIONSHIPS ANGLE LOCK (CRITICAL): Every video belongs to Love & Relationships and picks EXACTLY ONE angle from [Red Flags | Science of Attraction | Specific Scenarios]. Focus strictly on ONE real-life everyday behavior, conversation, or moment people actually experience around them — ZERO brain-chemistry jargon (no dopamine, cortisol, oxytocin, serotonin, hormones, or neuroscience buzzwords), ZERO recycled points across videos, and NEVER drift into old niches (general psychology, Nature, Earth, Animals, Space, History, or Mysteries). End every Short with one memorable remark sentence people will remember."""

RECENT_KNOWLEDGE_PROFESSIONAL_RULES = """### RECENT KNOWLEDGE & PROFESSIONAL EXPLANATION RULES (REQUIRED FOR EVERY VIDEO):
1. Attach REAL recent knowledge to every topic: anchor the video in at least one newer scientific finding, contemporary study, modern measurement, updated field survey (e.g., satellite, LiDAR, deep-sea sonar, neuroimaging, DNA/isotope analysis), or current expert consensus — clearly contrast what people used to assume with what newer evidence shows.
2. NEVER fabricate fake study years, fake universities, fake author names, or invented statistics. When an exact date or citation is not verified, describe the modern research finding and method accurately without inventing specifics.
3. Explain professionally: use calm, clear, authoritative documentary language with precise cause -> effect logic (no hype, no slang, no exaggerated clickbait claims, no filler adjectives).
4. Clarify real boundaries: distinguish established evidence from what scientists or investigators still actively debate or cannot yet measure."""

STORYTELLING_NO_FLUFF_RULES = """### STORYTELLING, CAPTIVATION & ZERO-FLUFF RULES (APPLY TO EVERY SHORT & LONG SCRIPT):
1. Write like an irresistible, gripping story — NOT a textbook, encyclopedia dump, or rambling chat. Every beat must pull the viewer forward with momentum ("but then", "yet beneath the surface", "that mistake changed everything").
2. Go straight to the point from the very first sentence. Cut ALL unnecessary talk, throat-clearing, meta commentary, repeated phrasing, vague hype, and filler intros.
3. Unbreakable topic stability: stay 100% locked onto the single central topic from word one to the final period — ZERO side tangents, ZERO unrelated trivia, ZERO drifting away from the core promise.
4. Earn curiosity organically: open a real question or tension early, build clear cause -> effect stakes, and deliver a genuinely satisfying payoff so viewers feel compelled to finish watching.
5. Complete every thought cleanly: finish each point or beat with a decisive closing line before moving on — never trail off, overlap two subjects in the same breath, or cut a sentence short."""

CORE_STYLE_RULES = """### CORE STYLE RULES (STRICT — APPLIES TO BOTH SHORT & LONG VIDEOS):
1. ONE UNBROKEN ARC: Never use bulleted list transitions ("First", "Number 5", "Next", "Point two"). Connect every thought with natural cause-and-effect bridges ("What you're seeing isn't...", "Here's the fascinating part...", "But there's even more to it...", "So no, it's not...").
2. SPOKEN CADENCE & RHYTHM: Write for the ear, not a textbook. Use natural contractions ("isn't", "don't", "it's", "aren't", "can't", "there's"). Alternate between vivid stakes and short, punchy payoffs. Keep jargon minimal and immediately translated into plain English.
3. FACT & CONSTRAINT LOCK: Every claim must strictly match the topic's reality. Never pad with off-topic examples or exaggerated claims unless explicitly flagged as a myth or visual comparison.
4. COMPLETE SENTENCES & ZERO SEAM TRAPS: Every beat must be a complete, grammatical sentence ending in terminal punctuation (`.`, `?`, `!`). Never end a beat on a dangling word ("often", "of", "them", "which", "and", "or", "but").
5. DUAL TEXT OUTPUT: For every beat, output:
   - "caption_text": exact, properly spelled names/terms for subtitles (never overwritten by ASR/STT).
   - "tts_text": normalized/phonetic spoken version for TTS (keep word order 100% identical to caption_text).
6. CLEAN VISUAL DIRECTION: Each beat includes ONE subject-locked "visual_query", "subject_type" (map | diagram | archival | macro | close_up | specimen | habitat | landscape), and "forbidden_terms" to block off-domain stock clips, costumes, pets, food, and unkeyed green screens.
7. CALLBACK ENDING: Close by echoing the opening hook and reframing the central mystery — no tacked-on generic CTA."""

SHORT_SCRIPT_STRUCTURE_RULES = """### MANDATORY SHORT-FORM UNBROKEN ARC (45–58 SECONDS, 7 CONNECTED STAGES — REAL LIFE, ZERO CHEMISTRY):
1. EXACT ON-SCREEN TOPIC & STRAIGHT TO THE POINT (Stage 1 — "cold_open"):
   - The topic/title shown on screen MUST name the exact real-life relationship situation or behavior right away — NEVER vague teasers or generic quotes.
   - Beat 1's voiceover MUST speak that EXACT on-screen title word-for-word as it appears on screen, BEFORE any other detail or backstory.
   - Cut all textbook fluff, throat-clearing, and bloated intros ("Today we're going to explore...", "Did you know that...").
   - Set "entryNumber": 0 and "badgeLabel": "COLD OPEN".
2. REAL-LIFE SITUATIONS ONLY — NO CHEMISTRY & NEW INFO EVERY VIDEO:
   - Ground every single beat in real-life moments, everyday texts, silence, body language, plans, arguments, or actions people recognize around them.
   - STRICTLY FORBIDDEN: dopamine, cortisol, oxytocin, serotonin, hormones, brain chemistry, neurochemistry, biochemistry, "nervous system", "reward loop", "intermittent reinforcement", "Zeigarnik effect".
   - Every new Short MUST teach fresh, concrete details — never repeat the same advice or recycled points across videos.
3. ONE UNBROKEN 7-STAGE ARC (connected with cause-and-effect bridges — NEVER "First", "Number 5", or "Next"):
   - cold_open: Exact on-screen title + real-life situation + immediate curiosity hook
   - stakes: Why this moment actually hurts or matters in everyday life
   - reframe: Flip what people usually assume ("What you're seeing isn't...")
   - mechanism_1: Concrete everyday reason #1 shown through real human behavior ("Here's what's really happening...")
   - mechanism_2: Fresh deeper real-life detail #2 — brand new insight ("And notice what happens next...")
   - timing: The quiet clue, turning point, or everyday catch that exposes the pattern
   - callback_close: Echo the opening hook AND finish with ONE sharp, memorable remark sentence ("rema sentence") that lingers and makes the ending feel complete — NO generic CTA
4. COMPLETE SENTENCES & ZERO SEAM TRAPS:
   - Every beat MUST be complete grammatical sentences ending in `.`, `?`, or `!`.
   - NEVER end a beat on a dangling word ("often", "of", "them", "which", "and").
5. CLEAN FILMABLE VISUAL DIRECTION:
   - Declare top-level "domain", "required_entity", "forbidden_domains", and "thesis".
   - Every beat includes ONE concrete filmable love/relationship "visual_query" (e.g., "couple arguing living room", "woman checking phone night bed", "couple holding hands sunset walk"), "subject_type", and "forbidden_terms" blocking off-domain clips (space, volcano, food, pets, costumes, memes, office code, unkeyed green screens)."""

LONG_SCRIPT_STRUCTURE_RULES = """### MANDATORY LONG-FORM UNBROKEN-ARC DOCUMENTARY STRUCTURE:
1. THE COLD OPEN (`hook_beats`, `chapter_number: 0`, NEVER `#1`!):
   - Paste the Clickable Title (short, clear topic title naming the exact subject) boldly front-center FIRST from 0:00 while `[VOICEOVER]` speaks it word-for-word.
   - Establish ONE crisp `"thesis"` (the central mystery/spine of the entire film) and weave every beat and act back to it.
   - NEVER show any number card (`#1` / `1`) during the cold open!
2. UNBROKEN 7-STAGE STORY PROGRESSION (`cold_open | stakes | reframe | mechanism_1 | mechanism_2 | timing | callback_close`):
   - Connect every beat with natural cause-and-effect bridges ("What you're seeing isn't...", "Here's the fascinating part...", "But there's even more to it...", "So no, it's not...").
   - NEVER use bulleted list transitions ("First", "Number 5", "Next") unless `is_numbered` is explicitly `true` for a user-requested ranking/countdown listicle.
   - Even inside long-form chapters, finish every beat as a complete grammatical sentence ending in `.`, `?`, or `!` — ZERO dangling seam words ("often", "of", "them", "which", "and").
3. VISUAL GROUNDING & DUAL TEXT (on every beat):
   - Output BOTH `"caption_text"` (exact subtitle spelling — never overwritten by ASR/STT) and `"tts_text"` (phonetic/normalized spoken form for Kokoro-ONNX).
   - Include `"visual_query"`, `"subject_type"`, and `"forbidden_terms"` (blocking off-domain stock clips, costumes, pets, food, and unkeyed green screens).
4. CALLBACK ENDING & METADATA:
   - Close by echoing the opening hook and reframing the `"thesis"` — no tacked-on generic CTA.
   - Include `thesis`, `chosen_topic`, `title` (<= 65 chars), `thumbnail_idea`, `thumbnail_text` (2–3 bold words), `ending_takeaway`, `comment_prompt`, and `hashtags` (3–5 specific hashtags)."""

WIKIMEDIA_SFX_QUERIES: dict[str, tuple[str, ...]] = {
    "roar_growl": ("lion roar", "tiger roar", "growl", "roar"),
    "wind_ambience": ("wind", "howling wind", "blizzard wind", "storm wind"),
    "thunder": ("thunder", "thunderstorm", "thunderclap"),
    "water": ("ocean waves", "river flow", "waterfall"),
    "heartbeat": ("heartbeat", "heart beat"),
    "chime": ("bell chime", "bell"),
    "pop": ("pop", "cork pop", "bubble"),
    "tick": ("clock tick", "metronome"),
    "riser": ("sweep", "siren", "whoosh"),
    "whoosh": ("whoosh", "swish", "wind"),
    "boom_impact": ("boom", "cannon", "explosion"),
    "impact": ("impact", "thud", "slam"),
}


def choose_recommended_voice(topic: str) -> str:
    """Return the configured primary Edge-TTS voice (Andrew, US Baritone)."""
    _ = topic
    return PRIMARY_VOICE


def format_human_tts_narration(text: str, max_words_per_sentence: int = 26) -> str:
    """Clean narration while preserving natural commas, contractions, and ellipses for smooth Kokoro intonation."""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", " ", str(text or ""))
    s = re.sub(r"[*_`#]+", "", s)
    s = re.sub(r"\.{4,}", "...", s)
    s = re.sub(r"\s+\.\.\.", "...", s)
    s = re.sub(r"\.\.\.\s*", "... ", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Preserve natural commas inside normal sentences; only split genuinely runaway sentences (>26 words)
    parts: list[str] = []
    for raw_sent in re.split(r"(?<=[.!?])\s+", s):
        sent = raw_sent.strip()
        if not sent:
            continue
        if "..." in sent:
            parts.append(sent)
            continue
        words = sent.split()
        if len(words) > max_words_per_sentence and "," in sent:
            clauses = [c.strip().rstrip(",") for c in sent.split(",") if c.strip()]
            rebuilt: list[str] = []
            buf: list[str] = []
            for idx, cl in enumerate(clauses):
                cand = " ".join([*buf, cl]).strip() if buf else cl
                is_last = idx == len(clauses) - 1
                if buf and len(cand.split()) > max_words_per_sentence:
                    chunk = ", ".join(buf).strip()
                    if not chunk.endswith((".", "!", "?")):
                        chunk += "."
                    rebuilt.append(chunk[0].upper() + chunk[1:] if len(chunk) > 1 else chunk.upper())
                    buf = [cl]
                else:
                    buf.append(cl)
                if is_last and buf:
                    chunk = ", ".join(buf).strip()
                    if not chunk.endswith((".", "!", "?")):
                        chunk += "."
                    rebuilt.append(chunk[0].upper() + chunk[1:] if len(chunk) > 1 else chunk.upper())
                    buf = []
            parts.append(" ".join(rebuilt))
        else:
            parts.append(sent)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def _strip_fences(raw: str) -> str:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def normalize_director_plan(raw_data: dict[str, Any], topic: str) -> dict[str, Any]:
    """Validate and enforce exact director JSON schema for Edge-TTS + FFmpeg assembly."""
    voice = str(raw_data.get("recommended_voice") or "").strip()
    if voice not in RECOMMENDED_VOICES:
        voice = choose_recommended_voice(topic)

    raw_scenes = raw_data.get("scenes") or []
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("Director script JSON contained no scenes.")

    scenes: list[dict[str, Any]] = []
    for idx, sc in enumerate(raw_scenes, start=1):
        if not isinstance(sc, dict):
            continue
        narration = format_human_tts_narration(str(sc.get("narration") or ""))
        if not narration:
            continue
        img_prompt = str(sc.get("image_prompt") or "").strip()
        if not img_prompt:
            img_prompt = f"Dynamic cinematic shot capturing '{topic}', dramatic lighting, mid-action motion, zero text."
        elif "no text" not in img_prompt.lower() and "zero text" not in img_prompt.lower():
            img_prompt = img_prompt.rstrip(".") + ", zero text, no watermarks."

        motion = str(sc.get("camera_motion") or "").strip().lower()
        if motion not in DIRECTOR_CAMERA_MOTIONS:
            motion = DIRECTOR_CAMERA_MOTIONS[(idx - 1) % 4]

        overlay = str(sc.get("overlay") or "none").strip().lower()
        if overlay not in DIRECTOR_OVERLAYS:
            overlay = "none"

        sfx = str(sc.get("sfx") or "none").strip().lower()
        if sfx not in DIRECTOR_SFX:
            sfx = "whoosh" if idx == 1 else "none"

        try:
            scene_id = int(sc.get("scene_id") or idx)
        except (TypeError, ValueError):
            scene_id = idx

        scenes.append({
            "scene_id": scene_id,
            "narration": narration,
            "image_prompt": img_prompt,
            "camera_motion": motion,
            "overlay": overlay,
            "sfx": sfx,
        })

    if not scenes:
        raise ValueError("All scenes were empty after normalization.")

    return {
        "recommended_voice": voice,
        "tts_rate": DEFAULT_TTS_RATE,
        "scenes": scenes,
    }


def build_director_prompt(topic: str, scene_count: int = 8) -> str:
    return f"""You are an expert YouTube scriptwriter and automated video pipeline director.
Take the topic below and generate a high-retention script formatted specifically for Edge-TTS voice generation and FFmpeg video assembly.

TOPIC: "{topic}"

{HUMAN_PACING_RULES}

### OUTPUT FORMAT:
Return ONLY a valid JSON object (no markdown fences, no commentary) with:
- "recommended_voice": "en-US-AndrewMultilingualNeural" (primary) or one of the configured fallback voices
- "tts_rate": "+0%"
- "scenes": Array of {scene_count} scenes (4 to 6 seconds spoken each), where each object has:
  - "scene_id": integer starting at 1
  - "narration": Exact spoken text formatted with the human pacing rules above.
  - "image_prompt": Dynamic, action-oriented prompt describing camera angle, lighting, and mid-action motion, no text.
  - "camera_motion": One of ["zoom_in_slow", "zoom_out_slow", "pan_left", "pan_right", "shake_intense"].
  - "overlay": One of ["embers_fire", "fog_mist", "dust_particles", "rain_storm", "light_rays", "none"].
  - "sfx": One of ["whoosh", "boom_impact", "roar_growl", "wind_ambience", "none"]."""


DEPRECATED_GROQ_MODELS: frozenset[str] = frozenset({
    "llama-3.3-70b-versatile",
    "llama-3.1-70b-versatile",
    "llama3-70b-8192",
    "llama3-8b-8192",
    "mixtral-8x7b-32768",
})
DEFAULT_GROQ_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
)


def _discover_active_groq_models(api_key: str, timeout: int = 15) -> list[str]:
    """Query Groq /openai/v1/models dynamically when static model IDs return 404."""
    import urllib.request

    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/models",
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "YouTubeAutomatePipeline/1.0",
        },
        method="GET",
    )
    skip_tokens = ("whisper", "tts", "guard", "safeguard", "embed", "audio", "playai", "orpheus", "vision", "prompt-guard")
    found: list[str] = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        for item in payload.get("data") or []:
            mid = str(item.get("id") or "").strip()
            low = mid.lower()
            if not mid or mid in DEPRECATED_GROQ_MODELS:
                continue
            if item.get("active") is False:
                continue
            if any(tok in low for tok in skip_tokens):
                continue
            found.append(mid)
    except Exception:
        return []
    # Prefer gpt-oss-120b, then llama/qwen/gemma large chat models
    def _rank(m: str) -> tuple[int, str]:
        low = m.lower()
        if "gpt-oss-120b" in low:
            return (0, m)
        if "gpt-oss-20b" in low:
            return (1, m)
        if "llama" in low or "qwen" in low or "kimi" in low:
            return (2, m)
        return (3, m)
    found.sort(key=_rank)
    return found


def call_groq_chat_completion(
    messages: list[dict[str, str]],
    api_key: str = "",
    json_mode: bool = True,
    temperature: float = 0.5,
    max_tokens: int = 6144,
    timeout: int = 90,
    user_agent: str = "YouTubeAutomatePipeline/1.0",
    log_fn: Any = None,
) -> tuple[str, str]:
    """Call Groq chat completions with automatic fallback off retired models and dynamic 404 recovery.

    Returns (content_text, model_used).
    """
    import urllib.error
    import urllib.request

    key = (api_key or os.getenv("GROQ_API_KEY", "")).strip()
    if not key:
        raise RuntimeError("GROQ_API_KEY is not configured.")

    candidates: list[str] = []
    env_groq = os.getenv("GROQ_MODEL", "").strip()
    if env_groq and env_groq not in DEPRECATED_GROQ_MODELS:
        candidates.append(env_groq)
    elif env_groq in DEPRECATED_GROQ_MODELS and log_fn:
        log_fn(f"  Skipping deprecated GROQ_MODEL '{env_groq}'; using active replacement.")
    for m in DEFAULT_GROQ_MODELS:
        if m not in candidates:
            candidates.append(m)

    tried: set[str] = set()
    discovered = False
    last_err: Exception | None = None

    idx = 0
    while idx < len(candidates):
        model_id = candidates[idx]
        idx += 1
        if model_id in tried:
            continue
        tried.add(model_id)
        payload_dict: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max(64, min(8192, int(max_tokens))),
        }
        if json_mode:
            payload_dict["response_format"] = {"type": "json_object"}
        body = json.dumps(payload_dict).encode("utf-8")
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "User-Agent": user_agent,
            },
            method="POST",
        )
        if log_fn:
            log_fn(f"  Calling Groq ({model_id})...")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            content = str(((choices[0].get("message") or {}).get("content")) or "").strip() if choices else ""
            if content:
                return content, model_id
            last_err = RuntimeError(f"Groq ({model_id}) returned empty content.")
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="ignore")[:260]
            except Exception:
                pass
            last_err = RuntimeError(f"Groq ({model_id}) HTTP {exc.code}: {err_body or exc.reason}")
            # On 404 (model_not_found), discover active models dynamically once
            if exc.code == 404 and not discovered:
                discovered = True
                for dyn_m in _discover_active_groq_models(key):
                    if dyn_m not in tried and dyn_m not in candidates:
                        candidates.append(dyn_m)
        except Exception as exc:
            last_err = RuntimeError(f"Groq ({model_id}) failed: {exc}")

    raise RuntimeError(str(last_err or "All Groq fallback models failed."))


def generate_director_script(topic: str, scene_count: int = 8) -> dict[str, Any]:
    """Generate a director JSON script via Gemini (with resilient Groq fallback)."""
    prompt = build_director_prompt(topic, scene_count=scene_count)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_err: Exception | None = None
    groq_err: Exception | None = None

    if api_key:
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

        for model_name in models:
            try:
                cfg: dict[str, Any] = {"response_mime_type": "application/json"}
                if not model_name.startswith(("gemini-helium", "gemini-4-")):
                    cfg["temperature"] = 0.7
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg),
                )
                parsed = json.loads(_strip_fences(getattr(resp, "text", "") or ""))
                return normalize_director_plan(parsed, topic)
            except Exception as exc:
                gemini_err = exc

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        try:
            raw, _ = call_groq_chat_completion(
                messages=[
                    {"role": "system", "content": "Return strictly valid JSON ONLY."},
                    {"role": "user", "content": prompt},
                ],
                api_key=groq_key,
                json_mode=True,
                temperature=0.65,
                max_tokens=6144,
                timeout=90,
                user_agent="YouTubeAutomateDirector/1.0",
            )
            return normalize_director_plan(json.loads(_strip_fences(raw)), topic)
        except Exception as exc:
            groq_err = exc

    details = []
    if gemini_err:
        details.append(f"Gemini: {gemini_err}")
    if groq_err:
        details.append(f"Groq: {groq_err}")
    raise RuntimeError(f"All Gemini (and Groq fallback) attempts failed. {' | '.join(details) or 'No API keys configured.'}")


def build_ffmpeg_overlay_filter(overlay: str, width: int = 1920, height: int = 1080) -> str:
    """
    Return a fast, subtle FFmpeg atmospheric video filter matching the director `overlay` cue.
    Safe across FFmpeg 4.4+ without requiring external stock overlay files.
    """
    ov = str(overlay or "none").strip().lower()
    if ov == "embers_fire":
        return "colorbalance=rs=0.14:gs=0.02:bs=-0.10:rm=0.08:bm=-0.06,eq=contrast=1.06:saturation=1.16"
    if ov == "fog_mist":
        return "eq=contrast=0.92:brightness=0.04:saturation=0.78,vignette=angle=PI/3.6"
    if ov == "dust_particles":
        return "noise=alls=6:allf=t+u,eq=contrast=1.04:saturation=0.92"
    if ov == "rain_storm":
        return "colorbalance=bs=0.12:rs=-0.06:bm=0.08,eq=contrast=1.08:brightness=-0.04:saturation=0.82"
    if ov == "light_rays":
        return "eq=contrast=1.05:brightness=0.03:saturation=1.06,unsharp=5:5:0.35"
    return ""


def fetch_wikimedia_sfx(
    sfx_tag: str,
    sfx_dir: Path,
    max_duration_sec: float = 4.0,
    timeout_sec: int = 15,
) -> Path | None:
    """
    Search Wikimedia Commons for a clean public-domain/CC0 audio file matching `sfx_tag`,
    download it, trim to `max_duration_sec` with a smooth fade-out, and save as `{sfx_tag}.mp3`.
    Never overwrites an existing real SFX file in `sfx_dir`.
    """
    import tempfile
    import urllib.parse
    import urllib.request

    tag = re.sub(r"[^a-z0-9_]+", "_", str(sfx_tag or "").strip().lower()).strip("_")
    if not tag or tag == "none":
        return None
    sfx_dir.mkdir(parents=True, exist_ok=True)
    for ext in (".mp3", ".wav", ".ogg", ".m4a"):
        existing = sfx_dir / f"{tag}{ext}"
        if existing.is_file() and existing.stat().st_size > 1024:
            return existing

    queries = WIKIMEDIA_SFX_QUERIES.get(tag) or (f"{tag.replace('_', ' ')} sound",)
    reject_words = ("speech", "pronunciation", "en-us", "en-uk", "music", "song", "melody", "anthem", "interview", "podcast", "wiki")
    headers = {"User-Agent": "AutoDocVideoPipeline/1.0 (https://github.com/actions; educational-sfx-fetcher)"}

    for q in queries:
        api_url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": f"{q} filetype:audio",
            "gsrnamespace": "6",
            "gsrlimit": "8",
            "prop": "imageinfo",
            "iiprop": "url|mime|size|extmetadata",
        })
        try:
            req = urllib.request.Request(api_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue

        pages = list(((data.get("query") or {}).get("pages") or {}).values())
        for page in pages:
            title = str(page.get("title") or "").lower()
            if any(bad in title for bad in reject_words):
                continue
            ii_list = page.get("imageinfo") or []
            if not ii_list:
                continue
            ii = ii_list[0]
            mime = str(ii.get("mime") or "").lower()
            size = int(ii.get("size") or 0)
            audio_url = str(ii.get("url") or "").strip()
            if not audio_url or size <= 2048 or size > 8 * 1024 * 1024:
                continue
            if not any(m in mime for m in ("audio/", "ogg", "wav", "mpeg", "flac")):
                continue

            dest_mp3 = sfx_dir / f"{tag}.mp3"
            with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as tf:
                tmp_path = Path(tf.name)
            try:
                dl_req = urllib.request.Request(audio_url, headers=headers)
                with urllib.request.urlopen(dl_req, timeout=timeout_sec) as aresp:
                    raw = aresp.read(8 * 1024 * 1024 + 1)
                if len(raw) <= 2048 or len(raw) > 8 * 1024 * 1024:
                    continue
                tmp_path.write_bytes(raw)
                # Convert cleanly to trimmed 48kHz stereo MP3 with smooth fade-out
                fade_st = max(0.25, max_duration_sec - 0.35)
                res = subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(tmp_path),
                        "-t", f"{max_duration_sec:.2f}",
                        "-af", (
                            f"aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                            f"afade=t=in:st=0:d=0.02,afade=t=out:st={fade_st:.2f}:d=0.35,"
                            f"loudnorm=I=-16:TP=-1.5:LRA=8"
                        ),
                        "-c:a", "libmp3lame", "-b:a", "160k", "-ar", "48000", "-ac", "2",
                        str(dest_mp3),
                    ],
                    capture_output=True,
                    text=True,
                )
                if res.returncode == 0 and dest_mp3.is_file() and dest_mp3.stat().st_size > 2048:
                    return dest_mp3
                dest_mp3.unlink(missing_ok=True)
            except Exception:
                dest_mp3.unlink(missing_ok=True)
            finally:
                tmp_path.unlink(missing_ok=True)
    return None


def synthesize_director_sfx_pack(sfx_dir: Path, allow_network: bool = False) -> dict[str, Path]:
    """Resolve real SFX first (user files -> optional Wikimedia Commons fetch), then synthesize missing fallback WAVs."""
    sfx_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "whoosh": (
            "anoisesrc=color=pink:duration=0.45:amplitude=0.55",
            "bandpass=f=650:width_type=h:w=900,afade=t=in:st=0:d=0.14,afade=t=out:st=0.22:d=0.23,volume=0.85",
        ),
        "boom_impact": (
            "sine=frequency=58:duration=0.85",
            "lowpass=f=150,afade=t=in:st=0:d=0.006,afade=t=out:st=0.10:d=0.75,volume=0.95",
        ),
        "roar_growl": (
            "anoisesrc=color=brown:duration=1.15:amplitude=0.65",
            "bandpass=f=180:width_type=h:w=220,tremolo=f=14:d=0.65,afade=t=in:st=0:d=0.12,afade=t=out:st=0.60:d=0.55,volume=0.88",
        ),
        "wind_ambience": (
            "anoisesrc=color=pink:duration=2.40:amplitude=0.35",
            "bandpass=f=420:width_type=h:w=320,tremolo=f=0.7:d=0.55,afade=t=in:st=0:d=0.45,afade=t=out:st=1.70:d=0.70,volume=0.62",
        ),
    }
    paths: dict[str, Path] = {}
    for name, (src, af) in specs.items():
        real_match = next(
            (
                sfx_dir / f"{name}{ext}"
                for ext in (".mp3", ".wav", ".ogg", ".m4a")
                if (sfx_dir / f"{name}{ext}").is_file() and (sfx_dir / f"{name}{ext}").stat().st_size > 1024
            ),
            None,
        )
        if real_match is not None:
            paths[name] = real_match
            continue
        if allow_network:
            wiki_match = fetch_wikimedia_sfx(name, sfx_dir, max_duration_sec=3.2 if name == "wind_ambience" else 2.2)
            if wiki_match is not None:
                paths[name] = wiki_match
                continue
        dest = sfx_dir / f"{name}.wav"
        paths[name] = dest
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", src,
                "-af", f"{af},aresample=48000,aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo",
                str(dest),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to synthesize SFX '{name}': {(res.stderr or '')[-400:]}")
    return paths


def split_short_sentences_guard(text: str, max_words: int = MAX_SENTENCE_GUARD_WORDS) -> list[str]:
    """Split narration into short spoken chunks (<= max_words, default 22) without breaking abbreviations/decimals."""
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if not cleaned:
        return []
    limit = max(4, int(max_words))
    abbr_pattern = re.compile(
        r"\b(Mr|Mrs|Ms|Dr|Prof|St|Mt|Jr|Sr|vs|etc|e\.g|i\.e|U\.S|U\.K|No)\.",
        re.IGNORECASE,
    )
    placeholder = "\u2024"
    protected = abbr_pattern.sub(lambda m: m.group(0)[:-1] + placeholder, cleaned)
    protected = re.sub(r"(\d)\.(\d)", rf"\1{placeholder}\2", protected)
    raw_sents = [p.replace(placeholder, ".").strip() for p in re.split(r"(?<=[.!?])\s+", protected) if p.strip()]
    if not raw_sents:
        raw_sents = [cleaned]

    chunks: list[str] = []
    for sent in raw_sents:
        words = sent.split()
        if len(words) <= limit:
            chunks.append(sent)
            continue
        # Split long sentence on clause boundaries first
        clauses = [c.strip() for c in re.split(r"(?<=[,;:\u2014\u2013])\s+", sent) if c.strip()]
        buf: list[str] = []
        for cl in clauses:
            cl_words = cl.split()
            if len(cl_words) > limit:
                if buf:
                    chunks.append(" ".join(buf))
                    buf = []
                for start in range(0, len(cl_words), limit):
                    chunks.append(" ".join(cl_words[start : start + limit]))
            elif buf and len(" ".join(buf).split()) + len(cl_words) > limit:
                chunks.append(" ".join(buf))
                buf = cl_words
            else:
                buf.extend(cl_words)
        if buf:
            chunks.append(" ".join(buf))
    return [c for c in chunks if c.strip()]


def build_voice_candidate_chain(primary_voice: str = PRIMARY_VOICE) -> list[str]:
    """Return deduplicated Edge-TTS fallback chain starting with `primary_voice`."""
    chain: list[str] = []
    for cand in (primary_voice, *VOICE_FALLBACK_CHAIN):
        v = str(cand or "").strip()
        if v and v not in chain:
            chain.append(v)
    return chain


def probe_media_duration(media_path: Path) -> float:
    """Return media duration in seconds using ffprobe, raising on failure."""
    res = subprocess.run(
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
    val = float((res.stdout or "").strip())
    if val <= 0.0:
        raise ValueError(f"Non-positive media duration for {media_path}: {val}")
    return val


def check_audio_health_gate(
    audio_path: Path,
    spoken_text: str,
    leading_silence_sec: float = 0.0,
    min_bytes_override: int | None = None,
    silent_max_db: float = SILENT_MAX_VOLUME_DB,
) -> tuple[bool, str]:
    """Quality & truncation gate: reject missing, tiny, silent (max_volume <= -48 dB), or truncated audio."""
    if not audio_path.is_file():
        return False, "file missing"
    words = len(re.findall(r"[A-Za-z0-9']+", str(spoken_text or "")))
    min_bytes = min_bytes_override if min_bytes_override is not None else max(1024, min(16000, words * 280))
    size_bytes = audio_path.stat().st_size
    if size_bytes < min_bytes:
        return False, f"file too small ({size_bytes} < {min_bytes} bytes)"
    try:
        dur = probe_media_duration(audio_path)
    except Exception as exc:
        return False, f"unreadable audio ({exc})"
    expected_min = max(0.35, float(leading_silence_sec) + max(0.28, words * 0.16))
    if words >= 3 and dur < expected_min:
        return False, f"audio truncated ({dur:.2f}s < expected min {expected_min:.2f}s for {words} words)"
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-i", str(audio_path),
                "-af", "volumedetect", "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
        m_max = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", res.stderr or "")
        if m_max and float(m_max.group(1)) <= silent_max_db:
            return False, f"audio silent (max_volume={m_max.group(1)} dB <= {silent_max_db:.1f} dB)"
    except Exception:
        pass
    return True, "ok"


def stitch_audio_48k_stereo(
    part_files: list[Path],
    out_mp3: Path,
    gap_sec: float = 0.08,
    leading_silence_sec: float = 0.0,
) -> list[float]:
    """Stitch audio segments cleanly at 48 kHz stereo and return each part's start offset in seconds."""
    if not part_files:
        raise ValueError("stitch_audio_48k_stereo requires at least one part.")
    durations = [probe_media_duration(p) for p in part_files]
    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    cmd: list[str] = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    for p in part_files:
        cmd.extend(["-i", str(p)])
    parts: list[str] = []
    labels: list[str] = []
    offsets: list[float] = []
    cursor = 0.0
    lead = max(0.0, float(leading_silence_sec))
    gap = max(0.0, float(gap_sec))
    if lead >= 0.01:
        parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000:d={lead:.3f},{a_norm},asetpts=PTS-STARTPTS[sil_lead]")
        labels.append("[sil_lead]")
        cursor += lead
    for i, dur in enumerate(durations):
        offsets.append(cursor)
        parts.append(f"[{i}:a]{a_norm},asetpts=PTS-STARTPTS[sp{i}]")
        labels.append(f"[sp{i}]")
        cursor += dur
        if i < len(durations) - 1 and gap >= 0.01:
            parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000:d={gap:.3f},{a_norm},asetpts=PTS-STARTPTS[sil_{i}]")
            labels.append(f"[sil_{i}]")
            cursor += gap
    parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1,{a_norm}[aout]")
    cmd.extend([
        "-filter_complex", ";".join(parts),
        "-map", "[aout]",
        "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        str(out_mp3),
    ])
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg 48kHz stereo stitch failed: {(res.stderr or '')[-400:]}")
    return offsets


def clamp_word_timings(words: list[dict[str, Any]], max_audio_sec: float) -> list[dict[str, Any]]:
    """Clamp every WordBoundary timing strictly inside [0, max_audio_sec] so captions never outlive speech."""
    cap = max(0.0, float(max_audio_sec))
    if cap <= 0.0 or not words:
        return []
    out: list[dict[str, Any]] = []
    for w in words:
        txt = str(w.get("text") or "").strip()
        if not txt:
            continue
        st = max(0.0, float(w.get("startSec") or 0.0))
        if st >= cap:
            continue
        en = min(cap, max(st + 0.02, float(w.get("endSec") or (st + 0.05))))
        if en > st:
            out.append({"text": txt, "startSec": round(st, 3), "endSec": round(en, 3)})
    return out


def clamp_caption_cues(cues: list[tuple[float, float, str]], max_audio_sec: float) -> list[tuple[float, float, str]]:
    """Clamp every (start, end, text) caption cue strictly inside [0, max_audio_sec]."""
    cap = max(0.0, float(max_audio_sec))
    if cap <= 0.0 or not cues:
        return []
    out: list[tuple[float, float, str]] = []
    for st_raw, en_raw, txt_raw in cues:
        txt = str(txt_raw or "").strip()
        if not txt:
            continue
        st = max(0.0, float(st_raw))
        if st >= max(0.0, cap - 0.03):
            continue
        en = min(cap, max(st + 0.05, float(en_raw)))
        if en > st + 0.02:
            out.append((st, en, txt))
    return out


def verify_final_audio_sync(
    mp4_path: Path,
    max_drift_sec: float = DEFAULT_MAX_AV_DRIFT_SEC,
) -> tuple[bool, dict[str, Any]]:
    """Verify the final MP4 has an audio stream spanning the full video length (<= max_drift_sec drift)."""
    report: dict[str, Any] = {
        "path": str(mp4_path),
        "videoDurationSec": 0.0,
        "audioDurationSec": 0.0,
        "driftSec": None,
        "maxAllowedDriftSec": float(max_drift_sec),
        "hasAudio": False,
        "passed": False,
        "reason": "",
    }
    if not mp4_path.is_file():
        report["reason"] = f"MP4 file missing: {mp4_path}"
        return False, report
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_streams", "-show_format", str(mp4_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(res.stdout or "{}")
    except Exception as exc:
        report["reason"] = f"ffprobe failed: {exc}"
        return False, report

    fmt_dur_raw = (data.get("format") or {}).get("duration")
    fmt_dur = float(fmt_dur_raw) if fmt_dur_raw not in (None, "", "N/A") else 0.0
    v_dur: float | None = None
    a_dur: float | None = None
    for s in data.get("streams") or []:
        stype = s.get("codec_type")
        d_raw = s.get("duration")
        parsed_d = float(d_raw) if d_raw not in (None, "", "N/A") else None
        if stype == "video" and v_dur is None:
            v_dur = parsed_d if parsed_d is not None else fmt_dur
        elif stype == "audio" and a_dur is None:
            report["hasAudio"] = True
            a_dur = parsed_d if parsed_d is not None else fmt_dur

    if v_dur is None or v_dur <= 0.0:
        report["reason"] = "Missing or empty video stream."
        return False, report
    if not report["hasAudio"] or a_dur is None or a_dur <= 0.0:
        report["videoDurationSec"] = round(v_dur, 3)
        report["reason"] = "Final MP4 is missing an audio stream."
        return False, report

    drift = abs(v_dur - a_dur)
    report["videoDurationSec"] = round(v_dur, 3)
    report["audioDurationSec"] = round(a_dur, 3)
    report["driftSec"] = round(drift, 3)
    if drift > float(max_drift_sec):
        report["reason"] = f"Audio/video drift {drift:.3f}s exceeds limit {max_drift_sec:.2f}s (video={v_dur:.3f}s, audio={a_dur:.3f}s)."
        return False, report
    report["passed"] = True
    report["reason"] = "ok"
    return True, report


def master_video_audio_loudnorm(
    in_mp4: Path,
    out_mp4: Path,
    loudnorm_filter: str = TARGET_LOUDNORM_FILTER,
) -> None:
    """Remaster MP4 audio stream to 48 kHz stereo with loudnorm=I=-16:TP=-1.5:LRA=11 without re-encoding video."""
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(in_mp4),
            "-map", "0:v:0", "-map", "0:a:0",
            "-c:v", "copy",
            "-af", f"{loudnorm_filter},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            str(out_mp4),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Audio mastering failed for {in_mp4}: {(res.stderr or '')[-400:]}")


_NUMBER_WORDS: tuple[str, ...] = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
)
_ORDINAL_WORDS: tuple[str, ...] = (
    "zeroth", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
    "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth", "twentieth",
)


def number_word(n: int) -> str:
    idx = int(n)
    return _NUMBER_WORDS[idx] if 0 <= idx < len(_NUMBER_WORDS) else str(idx)


def ordinal_word(n: int) -> str:
    idx = int(n)
    if 0 <= idx < len(_ORDINAL_WORDS):
        return _ORDINAL_WORDS[idx]
    if 10 <= (idx % 100) <= 13:
        return f"{idx}th"
    return f"{idx}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(idx % 10, 'th') }"


def ensure_spoken_number_lead(narration: str, entry_num: int, item_label: str = "place") -> str:
    """Ensure the opening narration of a numbered entry explicitly announces its number/ordinal."""
    clean = str(narration or "").strip()
    n = int(entry_num)
    if n < 1 or not clean:
        return clean
    num_w = number_word(n)
    ord_w = ordinal_word(n)
    lower = clean[:90].lower()
    # Skip if the narration already opens with clear numbering/ordinal phrasing
    if re.search(rf"\b(?:number\s+(?:{n}|{re.escape(num_w)})|{re.escape(ord_w)}\s+{re.escape(item_label.lower())}|{re.escape(ord_w)}\s+(?:one|spot|entry|place|wonder|stop|destination|mystery|fact)|#\s*{n})\b", lower):
        return clean
    if n == 1:
        lead = f"Number one. The first {item_label}."
    else:
        lead = f"Number {num_w}. The {ord_w} {item_label}."
    return f"{lead} {clean}"


def clean_display_title(title: str) -> str:
    """Strip #shorts / hashtags and extra spaces so the opening title card reads cleanly."""
    s = re.sub(r"#\w+", "", str(title or ""))
    s = re.sub(r"\s+", " ", s).strip(" -|:—–")
    return s


def _norm_compare_tokens(text: str) -> str:
    norm = str(text or "").replace("\u2019", "'").replace("\u2018", "'").lower()
    return " ".join(re.findall(r"[a-z0-9']+", norm))


def ensure_hook_calls_out_title(hook_narration: str, title: str, exact_match: bool = True) -> str:
    """Ensure the opening voiceover speaks the exact on-screen title word-for-word FIRST before anything else.

    When `hook_narration` opens with a close paraphrase of the title instead of the exact title,
    replaces that opening sentence so the voiceover never repeats the title twice.
    """
    clean_hook = str(hook_narration or "").strip()
    clean_t = clean_display_title(title)
    if not clean_t:
        return clean_hook
    if not clean_hook:
        return f"{clean_t}." if not clean_t.endswith((".", "!", "?")) else clean_t

    lead = clean_t if clean_t.endswith((".", "!", "?")) else f"{clean_t}."
    norm_t = _norm_compare_tokens(clean_t)
    norm_h = _norm_compare_tokens(clean_hook)
    # Already begins with the exact on-screen title word-for-word
    if norm_t and norm_h.startswith(norm_t):
        return clean_hook

    stop_w = {
        "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or",
        "by", "with", "from", "into", "is", "are", "was", "were", "that", "this",
        "how", "why", "what", "when", "where", "your", "you", "no", "not",
    }
    title_words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", clean_t) if len(w) >= 3 and w.lower() not in stop_w]

    if not exact_match:
        opening_slice = " ".join(clean_hook.split()[:18]).lower()
        if clean_t.lower() in opening_slice:
            return clean_hook
        if title_words and sum(1 for w in title_words if w in opening_slice) >= max(1, int(round(len(title_words) * 0.65))):
            return clean_hook
        return f"{lead} {clean_hook}"

    # Check if the first sentence is a close paraphrase of the title -> replace it cleanly to avoid repeating it twice
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_hook) if s.strip()]
    if sents and len(sents) >= 2 and title_words:
        first_norm = _norm_compare_tokens(sents[0])
        hits = sum(1 for w in title_words if w in first_norm.split())
        if hits >= max(2, int(round(len(title_words) * 0.72))):
            rest = " ".join(sents[1:]).strip()
            if rest:
                return f"{lead} {rest}"
    return f"{lead} {clean_hook}"


def infer_item_label(topic: str) -> str:
    """Choose a natural singular label for spoken countdown transitions based on topic keywords."""
    low = str(topic or "").lower()
    mapping = (
        (("place", "city", "island", "country", "destination", "wonder", "lake", "beach", "travel", "spot"), "place"),
        (("animal", "creature", "beast", "predator", "species", "fish", "bird", "shark", "whale"), "animal"),
        (("secret", "mystery", "clue", "enigma", "anomaly"), "secret"),
        (("fact", "truth", "detail", "discovery"), "fact"),
        (("reason", "cause", "why"), "reason"),
        (("rule", "law", "sign", "warning", "habit"), "rule"),
        (("invention", "machine", "bridge", "tower", "building", "dam"), "design"),
    )
    for keywords, label in mapping:
        if any(kw in low for kw in keywords):
            return label
    return "one"


VAGUE_QUERY_TERMS: frozenset[str] = frozenset({
    "water", "fish", "nature", "city", "people", "ocean", "sea", "animal", "animals",
    "building", "buildings", "river", "forest", "sky", "space", "earth", "rock", "rocks",
    "mountain", "mountains", "food", "science", "history", "psychology", "background",
    "abstract", "texture", "video", "footage", "photo", "image", "clip", "scene", "view",
    "shot", "dark", "light", "blue", "red", "green", "white", "black", "tree", "trees",
    "bird", "birds", "plant", "plants", "fire", "ice", "wind", "rain", "cloud", "clouds",
    "landscape", "scenery", "world", "place", "places", "thing", "things", "stuff",
    "person", "man", "woman", "human", "humans", "crowd", "street", "room", "wall",
    "stone", "stones", "underwater", "wildlife", "wild", "earth", "planet",
})

_QUERY_STOP_WORDS: frozenset[str] = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or", "by", "with",
    "from", "into", "is", "are", "was", "were", "that", "this", "these", "those", "how",
    "why", "what", "when", "where", "who", "its", "it", "their", "they", "them", "you",
    "your", "one", "two", "three", "four", "five", "very", "just", "most", "more", "than",
    "then", "also", "over", "under", "about", "after", "before", "through", "during",
    "even", "still", "only", "real", "actually", "ever", "some", "stop", "stops",
    "ways", "steps", "secrets", "facts", "reasons", "things", "rules", "signs", "hidden",
    "bizarre", "strange", "crazy", "shocking", "amazing", "incredible", "unsolved",
    "mystery", "mysteries", "truth", "never", "always", "can", "could", "will", "would",
    "does", "did", "do", "shorts", "vertical", "cinematic", "hd", "4k", "close", "closeup",
})


def _meaningful_query_tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]{3,}", str(text or "").lower())
    return [w for w in words if w not in _QUERY_STOP_WORDS]


def is_vague_query(query: str) -> bool:
    """Return True if a stock-media query is empty, single-word, or made only of vague filler nouns."""
    toks = _meaningful_query_tokens(query)
    if len(toks) < 2:
        return True
    non_vague = [t for t in toks if t not in VAGUE_QUERY_TERMS]
    return len(non_vague) == 0


def infer_main_subject(topic: str, title: str = "") -> str:
    """Derive a concise 2-4 word concrete main subject name from topic/title."""
    src = clean_display_title(topic or title)
    src = re.sub(
        r"^(?:top\s+)?\d+\s+(?:ways|steps|secrets|facts|reasons|places|animals|things|rules|engineering\s+steps|hidden\s+facts)\s+(?:that\s+|to\s+|engineers\s+|scientists\s+)?",
        "",
        src,
        flags=re.IGNORECASE,
    )
    src = re.sub(
        r"^(?:why|how|what|when|where|the\s+hidden|the\s+unsolved|the\s+real|the\s+secret\s+of|what\s+scientists\s+actually\s+found\s+at)\s+",
        "",
        src,
        flags=re.IGNORECASE,
    )
    words = [w for w in re.findall(r"[A-Za-z0-9'-]+", src) if w.lower() not in _QUERY_STOP_WORDS]
    if not words:
        words = [w for w in re.findall(r"[A-Za-z0-9'-]+", clean_display_title(title or topic)) if len(w) >= 3]
    if not words:
        return ""
    picked = words[:3]
    return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in picked)


def ensure_subject_locked_query(
    query: str,
    main_subject: str,
    action_hint: str = "",
    fallback_mode: bool = False,
) -> str:
    """Enforce '[Exact Main Subject] + [Specific Action or Feature]' and never return vague single-word queries."""
    subj = re.sub(r"\s+", " ", str(main_subject or "").strip()).strip(" ,.-:")
    raw_q = re.sub(r"\s+", " ", str(query or "").strip()).strip(" ,.-:")
    hint = re.sub(r"\s+", " ", str(action_hint or "").strip()).strip(" ,.-:")

    # Keep concrete, filmable relationship scene queries intact instead of prepending abstract phrases
    # (e.g., avoid turning "couple arguing kitchen" into "Mixed Signals couple arguing kitchen").
    _filmable_rel_terms = (
        "couple", "lovers", "romance", "romantic", "woman", "man", "partner", "girlfriend", "boyfriend",
        "husband", "wife", "dating", "date", "holding hands", "hold hands", "hug", "embrace", "kiss",
        "argue", "arguing", "argument", "fight", "crying", "sad", "lonely", "heartbreak", "breakup",
        "phone", "text", "texting", "message", "smartphone", "cafe", "coffee", "dinner", "table",
        "bedroom", "window", "rain", "street", "walk", "walking", "sitting", "apart", "distance",
        "wedding", "ring", "heart", "smile", "smiling", "talking", "conversation", "looking", "portrait",
    )
    raw_low = raw_q.lower()
    if raw_q and len(_meaningful_query_tokens(raw_q)) >= 2 and any(t in raw_low for t in _filmable_rel_terms):
        if fallback_mode:
            fb_toks = [w for w in re.findall(r"[A-Za-z0-9-]+", raw_q) if len(w) >= 3 and w.lower() not in _QUERY_STOP_WORDS]
            return " ".join(fb_toks[:4])[:90]
        return raw_q[:90]

    subj_toks = _meaningful_query_tokens(subj)
    q_toks = _meaningful_query_tokens(raw_q)

    # Extract concise non-stopword action tokens that aren't already inside main_subject
    subj_set = set(subj_toks)
    action_words = [
        w for w in re.findall(r"[A-Za-z0-9-]+", raw_q)
        if len(w) >= 3 and w.lower() not in _QUERY_STOP_WORDS and w.lower() not in subj_set
    ]
    if not action_words or is_vague_query(f"{subj} {' '.join(action_words)}"):
        hint_words = [
            w for w in re.findall(r"[A-Za-z0-9-]+", hint)
            if len(w) >= 3 and w.lower() not in _QUERY_STOP_WORDS and w.lower() not in subj_set
        ]
        for hw in hint_words:
            if hw.lower() not in {aw.lower() for aw in action_words}:
                action_words.append(hw)

    if subj:
        max_act = 2 if fallback_mode else 4
        trimmed_act = [w.lower() for w in action_words[:max_act]]
        if not trimmed_act:
            trimmed_act = ["couple", "detail"] if fallback_mode else ["couple", "close"]
        locked = f"{subj} {' '.join(trimmed_act)}".strip()
        if is_vague_query(locked):
            locked = f"{subj} couple conversation".strip()
        return locked[:90]

    # No main_subject provided: avoid single-word vague query by merging hint
    if is_vague_query(raw_q):
        merged = " ".join(dict.fromkeys([*q_toks, *_meaningful_query_tokens(hint)]))
        if merged and not is_vague_query(merged):
            return merged[:90]
    return raw_q[:90]


def ensure_complete_payoff_ending(
    final_narration: str,
    hook_narration: str = "",
    takeaway: str = "",
) -> str:
    """Guarantee the final Short spoken line ends on a complete payoff (no hook repeat, no mid-sentence cutoff)."""
    raw = re.sub(r"\s+", " ", str(final_narration or "").strip())
    hook_clean = re.sub(r"\s+", " ", str(hook_narration or "").strip())
    takeaway_clean = re.sub(r"\s+", " ", str(takeaway or "").strip())

    # Split into sentences while keeping trailing '...' detectable
    raw_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\s+(?=(?:Because|And that is|And that's|Which is why)\b)", raw) if s.strip()]
    if not raw_sents:
        raw_sents = [raw] if raw else []

    _basic_stop = {
        "the", "and", "for", "that", "this", "with", "from", "into", "are", "was", "were",
        "have", "has", "had", "not", "but", "you", "your", "our", "their", "they", "them",
    }

    def _sent_toks(s: str) -> set[str]:
        return {w for w in re.findall(r"[a-z0-9]{3,}", str(s or "").lower()) if w not in _basic_stop}

    hook_toks_full = _sent_toks(hook_clean)
    hook_sents = [
        _sent_toks(hs)
        for hs in re.split(r"(?<=[.!?])\s+", hook_clean)
        if hs.strip()
    ]

    dangling_lead_re = re.compile(
        r"^(?:because|and that(?:'s| is) (?:the exact |the )?(?:reason|why)|which is why|that(?:'s| is) why|so when|and so|but when)\b",
        flags=re.IGNORECASE,
    )
    dangling_tail_re = re.compile(r"(?:\.\.\.|…|[,;:\u2014\u2013-]+)$")

    generic_cta_re = re.compile(
        r"^(?:"
        r"what\s+(?:should|do\s+you\s+want\s+(?:us|me)\s+to)\s+(?:we\s+)?(?:cover|break\s+down|explore|do|explain)\s+next\b|"
        r"which\s+[^?]{1,50}\s+should\s+(?:we|i)\s+(?:cover|break\s+down|explore|do|explain)\s+next\b|"
        r"let\s+(?:me|us)\s+know\s+(?:in\s+the\s+comments|below)\b|"
        r"comment\s+(?:below|your\s+thoughts)\b|"
        r"drop\s+a\s+comment\b|"
        r"subscribe\s+for\s+more\b"
        r")",
        flags=re.IGNORECASE,
    )

    kept: list[str] = []
    for idx, sent in enumerate(raw_sents):
        s_toks = _sent_toks(sent)
        is_trailing = idx == len(raw_sents) - 1
        # Drop flat generic tacked-on CTA questions (e.g., "What should we cover next?")
        if is_trailing and idx > 0 and generic_cta_re.search(sent):
            continue
        # Drop trailing ellipsis/incomplete loop fragments (e.g., "Because rushing rivers...")
        if dangling_tail_re.search(sent) and (
            is_trailing or dangling_lead_re.match(sent) or len(s_toks) <= 5
        ):
            continue
        if is_trailing and dangling_lead_re.match(sent) and not sent.endswith((".", "!", "?")):
            continue
        # Drop trailing sentence that repeats/appends the opening hook
        if idx > 0 and s_toks:
            repeats_hook = False
            for h_set in hook_sents:
                if h_set and len(h_set) >= 2 and len(s_toks & h_set) / max(1, len(h_set)) >= 0.72:
                    repeats_hook = True
                    break
            if not repeats_hook and hook_toks_full and len(hook_toks_full) >= 4:
                if len(s_toks & hook_toks_full) / len(hook_toks_full) >= 0.80:
                    repeats_hook = True
            if repeats_hook and (is_trailing or idx >= len(raw_sents) - 2):
                continue
        kept.append(sent)

    result = " ".join(kept).strip()
    # Strip any leftover trailing dangling conjunction/ellipsis even in single-sentence strings
    result = re.sub(r"\s*(?:\b(?:because|and that(?:'s| is) (?:the exact )?(?:reason|why)|which is why)\b[^.!?]*)(?:\.\.\.|…)\s*$", "", result, flags=re.IGNORECASE).strip()
    result = re.sub(r"(?:\.\.\.|…|[,;:\u2014\u2013-]+)$", "", result).strip()

    if not result:
        result = takeaway_clean or "That complete design solves the problem from start to finish."
    if not result.endswith((".", "!", "?")):
        result += "."
    return result


UNBROKEN_ARC_STAGES: tuple[str, ...] = (
    "cold_open",
    "stakes",
    "reframe",
    "mechanism_1",
    "mechanism_2",
    "timing",
    "callback_close",
)
SHORT_ARC_STAGES: tuple[str, ...] = UNBROKEN_ARC_STAGES
SHORT_STAGE_BADGES: dict[str, str] = {
    "cold_open": "COLD OPEN",
    "stakes": "STAKES",
    "reframe": "REFRAME",
    "mechanism_1": "MECHANISM",
    "mechanism_2": "DEEPER LOOK",
    "timing": "TIMING",
    "callback_close": "CALLBACK",
    # Legacy aliases kept for backward compatibility
    "hook": "COLD OPEN",
    "mechanism": "MECHANISM",
    "advantage": "DEEPER LOOK",
    "limits": "TIMING",
    "tradeoff": "TIMING",
    "payoff": "CALLBACK",
}
UNIVERSAL_FORBIDDEN_TERMS: tuple[str, ...] = (
    "pet", "dog", "cat", "puppy", "kitten", "costume", "cosplay", "mask",
    "food", "recipe", "cooking", "green screen", "chroma key", "unkeyed",
    "cartoon", "meme", "selfie",
)
DANGLING_TAIL_WORDS: frozenset[str] = frozenset({
    "often", "of", "them", "which", "and", "or", "but", "the", "a", "an",
    "to", "for", "with", "that", "from", "into", "while", "because", "if",
    "when", "so", "as", "by", "at", "in", "on", "their", "its", "this",
})


def infer_subject_type(query: str, media_type: str = "video", visual_desc: str = "") -> str:
    """Infer a concise visual grounding subject_type (map, diagram, archival, macro, habitat, landscape, specimen, close_up)."""
    txt = f"{query} {visual_desc}".lower()
    if any(k in txt for k in ("map", "atlas", "route", "chart", "globe", "coordinates")):
        return "map"
    if any(k in txt for k in ("diagram", "cross-section", "cutaway", "schematic", "infographic", "blueprint")):
        return "diagram"
    if any(k in txt for k in ("archive", "archival", "historic", "expedition photo", "document", "manuscript", "artifact")):
        return "archival"
    if any(k in txt for k in ("macro", "microscop", "cell", "crystal", "molecule", "texture close")):
        return "macro"
    if any(k in txt for k in ("close-up", "close up", "closeup", "portrait", "detail shot")):
        return "close_up"
    if any(k in txt for k in ("specimen", "fossil", "skull", "skeleton", "sample")):
        return "specimen"
    if any(k in txt for k in ("reef", "forest", "trench", "jungle", "habitat", "ecosystem", "underwater", "savanna")):
        return "habitat"
    return "archival" if media_type == "image" else "landscape"


def merge_forbidden_terms(*sources: Any, limit: int = 20) -> list[str]:
    """Merge caller-provided forbidden_terms with universal anti-slop/off-domain blockers."""
    out: list[str] = []
    for src in sources:
        if isinstance(src, (list, tuple, set)):
            for item in src:
                s = str(item or "").strip().lower()
                if s and s not in out:
                    out.append(s)
    for u in UNIVERSAL_FORBIDDEN_TERMS:
        if u not in out:
            out.append(u)
    return out[:limit]


def enforce_complete_sentence_no_seam_trap(text: str) -> str:
    """Ensure a beat ends as a complete grammatical sentence with terminal punctuation (. ? !) and no dangling word."""
    s = re.sub(r"\s+", " ", str(text or "").strip())
    if not s:
        return s
    # Convert trailing ellipsis / comma / semicolon / dash into clean end state before checking dangling tail
    s = re.sub(r"(?:\.\.\.|…|[,;:\u2014\u2013-]+)+$", "", s).strip()
    terminal = s[-1] if s and s[-1] in ".!?" else ""
    body = s[:-1].strip() if terminal else s

    # Strip repeated trailing dangling words (e.g. "...happens often." -> only strip trailing weak connectors/adverbs!)
    # Note: 'often' is explicitly flagged by user rule as a seam trap when left trailing at beat end.
    while body:
        words = body.split()
        if len(words) <= 3:
            break
        last_clean = re.sub(r"[^a-z']", "", words[-1].lower())
        if last_clean in DANGLING_TAIL_WORDS:
            body = " ".join(words[:-1]).rstrip(",;:\u2014\u2013- ")
            if not terminal:
                terminal = "."
            continue
        break

    result = body.strip()
    if not result:
        return s if s.endswith((".", "!", "?")) else (s + "." if s else "")
    if terminal in (".", "!", "?"):
        return result + terminal
    return result + "."

DOMAIN_FORBIDDEN_DEFAULTS: dict[str, tuple[str, ...]] = {
    "relationships": ("space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"),
    "dating": ("space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"),
    "red_flags": ("space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"),
    "attraction": ("space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"),
    "breakup": ("space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects", "paleontology"),
    "marine_biology": ("space", "planets", "land_mammals", "city"),
    "terrestrial_wildlife": ("space", "planets", "marine_biology", "city"),
    "astronomy": ("marine_biology", "land_mammals", "insects", "city", "food"),
    "geology": ("space", "planets", "land_mammals", "marine_biology"),
    "engineering": ("space", "planets", "land_mammals", "marine_biology"),
    "ancient_history": ("space", "planets", "modern_cars", "smartphones"),
    "psychology": ("space", "planets", "marine_biology", "volcanoes"),
    "physics": ("land_mammals", "marine_biology", "food", "fashion"),
    "botany": ("space", "planets", "marine_biology", "city"),
    "paleontology": ("modern_cars", "smartphones", "city", "space"),
    "meteorology": ("marine_biology", "land_mammals", "food", "fashion"),
    "microbiology": ("space", "planets", "land_mammals", "city"),
    "mysteries": ("food", "fashion", "smartphones", "modern_cars"),
    "nature": ("space", "planets", "city", "modern_cars"),
}

DOMAIN_FORBIDDEN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "space": ("galaxy", "nebula", "cosmos", "astronaut", "rocket", "satellite", "telescope", "orbit", "outer space", "milky way", "black hole", "supernova"),
    "planets": ("planet", "planets", "mars", "jupiter", "saturn", "venus", "mercury", "neptune", "uranus", "pluto", "moon", "lunar", "solar system", "exoplanet", "asteroid"),
    "astronomy": ("galaxy", "nebula", "planet", "planets", "mars", "jupiter", "saturn", "asteroid", "comet", "starfield", "astronaut", "telescope", "orbit"),
    "land_mammals": ("lion", "tiger", "elephant", "giraffe", "wolf", "bear", "deer", "horse", "dog", "cat", "zebra", "cheetah", "rhino", "hippo", "kangaroo", "monkey", "gorilla", "leopard", "cattle", "sheep"),
    "terrestrial_mammals": ("lion", "tiger", "elephant", "giraffe", "wolf", "bear", "deer", "horse", "dog", "cat", "zebra", "cheetah", "rhino", "hippo", "monkey", "gorilla"),
    "marine_biology": ("octopus", "squid", "whale", "dolphin", "shark", "coral reef", "jellyfish", "seahorse", "starfish", "tuna", "salmon", "clam", "crab", "lobster", "sea turtle"),
    "insects": ("ant", "ants", "bee", "bees", "beetle", "butterfly", "mosquito", "spider", "wasp", "grasshopper", "termite"),
    "paleontology": ("dinosaur", "fossil", "mammoth", "t-rex", "jurassic", "cretaceous"),
    "city": ("skyscraper", "traffic", "highway", "subway", "billboard", "shopping mall", "apartment", "office building", "downtown", "nightlife"),
    "modern_cars": ("sedan", "suv", "sports car", "highway traffic", "parking lot", "motorway"),
    "smartphones": ("smartphone", "iphone", "laptop", "tablet", "keyboard", "social media"),
    "food": ("pizza", "burger", "sushi", "pasta", "dessert", "cooking", "restaurant", "kitchen", "coffee shop"),
    "fashion": ("runway", "handbag", "lipstick", "sneakers", "high heels"),
    "volcanoes": ("lava", "magma", "eruption", "volcano", "pyroclastic"),
}


def infer_short_domain(topic: str, niche: str = "") -> str:
    """Infer a concise snake_case domain tag for strict anti-drift visual locking."""
    low = str(topic or "").lower()
    if any(k in low for k in ("red flag", "lies", "lying", "liar", "gaslight", "love bomb", "breadcrumb", "stonewall", "manipulat", "toxic", "cheat", "silent treatment", "deflect", "pause before she", "touches your neck")):
        return "red_flags"
    if any(k in low for k in ("attraction", "dopamine", "oxytocin", "attachment", "intermittent reinforcement", "limerence", "trauma bond", "zeigarnik", "sunken-cost", "chemistry", "intimacy", "obsess", "addicted to someone", "miss the person", "treated you worst")):
        return "attraction"
    if any(k in low for k in ("breakup", "broke up", "no contact", "ghost", "left on read", "first date", "call back", "text back", "need space", "brings up an ex", "an ex", "2 am text", "mixed signals", "situationship", "move on")):
        return "breakup"
    if any(k in low for k in ("relationship", "dating", "partner", "love", "boyfriend", "girlfriend", "husband", "wife", "couple", "romance", "romantic", "text", "argument", "apology", "closure", "heartbreak", "crush", "date")):
        return "relationships"
    if any(k in low for k in ("brain", "memory", "sleep", "dream", "fear", "bias", "habit", "psychology", "attention", "mind", "stress")):
        return "relationships"
    n_low = str(niche or "").lower()
    if "red flag" in n_low:
        return "red_flags"
    if "attraction" in n_low or "science" in n_low:
        return "attraction"
    if "scenario" in n_low or "dating" in n_low or "breakup" in n_low:
        return "breakup"
    if "love" in n_low or "relationship" in n_low:
        return "relationships"
    return "relationships"


def default_forbidden_domains(domain: str) -> list[str]:
    """Return sensible forbidden visual domains for a locked primary domain."""
    key = re.sub(r"[^a-z0-9_]+", "_", str(domain or "").strip().lower()).strip("_")
    items = DOMAIN_FORBIDDEN_DEFAULTS.get(key)
    if items:
        return list(items)
    if any(tok in key for tok in ("relation", "dating", "red_flag", "attract", "breakup", "love")):
        return list(DOMAIN_FORBIDDEN_DEFAULTS["relationships"])
    return ["space", "planets", "marine_biology", "volcanoes", "land_mammals", "insects"]


def expand_forbidden_keywords(forbidden_domains: list[str] | tuple[str, ...]) -> set[str]:
    """Expand forbidden domain labels into lowercase exact/phrase keywords for candidate rejection."""
    kws: set[str] = set()
    for raw_dom in forbidden_domains or ():
        dom = re.sub(r"[^a-z0-9_]+", "_", str(raw_dom or "").strip().lower()).strip("_")
        if not dom:
            continue
        if dom in DOMAIN_FORBIDDEN_KEYWORDS:
            kws.update(DOMAIN_FORBIDDEN_KEYWORDS[dom])
        # Also include readable label tokens (>= 4 chars) for custom forbidden domains
        readable = dom.replace("_", " ").strip()
        if len(readable) >= 4:
            kws.add(readable)
        for tok in readable.split():
            if len(tok) >= 4 and tok not in ("land", "wild", "life", "real", "type", "item", "form"):
                kws.add(tok)
    return kws


def normalize_short_stage(raw_stage: str, idx: int, total: int) -> str:
    """Normalize any Short or Long beat stage into the 7-stage unbroken arc:
    cold_open | stakes | reframe | mechanism_1 | mechanism_2 | timing | callback_close."""
    low = re.sub(r"[^a-z0-9_]+", "", str(raw_stage or "").strip().lower())
    if low in UNBROKEN_ARC_STAGES:
        return low
    alias_map = {
        "hook": "cold_open",
        "scenehook": "cold_open",
        "scene_hook": "cold_open",
        "coldopen": "cold_open",
        "intro": "cold_open",
        "misconception": "reframe",
        "reframe": "reframe",
        "flip": "reframe",
        "stake": "stakes",
        "stakes": "stakes",
        "mechanism": "mechanism_1",
        "mechanism1": "mechanism_1",
        "mechanism_1": "mechanism_1",
        "anatomy": "mechanism_1",
        "advantage": "mechanism_2",
        "mechanism2": "mechanism_2",
        "mechanism_2": "mechanism_2",
        "bridge": "mechanism_2",
        "timing": "timing",
        "limit": "timing",
        "limits": "timing",
        "tradeoff": "timing",
        "catch": "timing",
        "callback": "callback_close",
        "callbackclose": "callback_close",
        "callback_close": "callback_close",
        "payoff": "callback_close",
        "takeaway": "callback_close",
        "close": "callback_close",
        "outro": "callback_close",
    }
    if low in alias_map:
        return alias_map[low]
    if "cold" in low or "hook" in low or "scene" in low:
        return "cold_open"
    if "stake" in low:
        return "stakes"
    if "reframe" in low or "myth" in low:
        return "reframe"
    if "mech" in low and "2" in low:
        return "mechanism_2"
    if "mech" in low or "how" in low:
        return "mechanism_1"
    if "time" in low or "timing" in low or "limit" in low or "trade" in low or "catch" in low:
        return "timing"
    if "call" in low or "payoff" in low or "close" in low or "end" in low:
        return "callback_close"
    if idx == 1:
        return "cold_open"
    if idx == total:
        return "callback_close"
    if total == 5:
        return ("cold_open", "reframe", "mechanism_1", "timing", "callback_close")[min(idx - 1, 4)]
    if total == 4:
        return ("cold_open", "mechanism_1", "timing", "callback_close")[min(idx - 1, 3)]
    if total == 6:
        return ("cold_open", "stakes", "reframe", "mechanism_1", "timing", "callback_close")[min(idx - 1, 5)]
    return UNBROKEN_ARC_STAGES[min(idx - 1, len(UNBROKEN_ARC_STAGES) - 1)]


def strip_robotic_number_lead(narration: str) -> str:
    """Remove robotic listicle transition labels ('Number 5.', 'First,', 'Next,', 'Point two.') from unbroken-arc beats."""
    s = str(narration or "").strip()
    if not s:
        return s
    for _ in range(3):
        prev = s
        s = re.sub(
            r"^(?:(?:number|point|step|item|fact)\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)[.:\-—,]?\s*"
            r"(?:the\s+(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+[a-z]+[.:\-—]?\s*)?)",
            "",
            s,
            flags=re.IGNORECASE,
        ).strip()
        s = re.sub(
            r"^(?:first(?:ly)?|second(?:ly)?|third(?:ly)?|fourth(?:ly)?|fifth(?:ly)?|next|lastly)(?:[,:—-]\s+|\s+(?=(?:we|let's|let\s+us)\b))",
            "",
            s,
            flags=re.IGNORECASE,
        ).strip()
        s = re.sub(r"^#\s*\d+[.:\-—]?\s*", "", s).strip()
        if s == prev:
            break
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def build_unbroken_arc_json_output(
    title: str,
    thesis: str,
    beats: list[dict[str, Any]],
) -> dict[str, Any]:
    """Export the exact requested unbroken-arc JSON format for both Short and Long scripts:
    {title, thesis, beats: [{stage, caption_text, tts_text, visual_query, subject_type, forbidden_terms}]}."""
    total = len(beats)
    out_beats: list[dict[str, Any]] = []
    for idx, b in enumerate(beats, start=1):
        if not isinstance(b, dict):
            continue
        stage = normalize_short_stage(str(b.get("stage") or b.get("role") or b.get("badgeLabel") or ""), idx, total)
        caption_txt = enforce_complete_sentence_no_seam_trap(str(b.get("caption_text") or b.get("narration") or "").strip())
        tts_txt = enforce_complete_sentence_no_seam_trap(str(b.get("tts_text") or caption_txt).strip())
        vq = str(b.get("visual_query") or b.get("visualQuery") or b.get("exact_query") or b.get("searchQuery") or b.get("broad_query") or "").strip()
        stype = str(b.get("subject_type") or infer_subject_type(vq, str(b.get("media_type") or b.get("mediaType") or "video"), str(b.get("on_screen_visual") or b.get("onScreenVisual") or ""))).strip()
        forb = merge_forbidden_terms(b.get("forbidden_terms"), b.get("reject_if_any"))
        out_beats.append({
            "stage": stage,
            "caption_text": caption_txt,
            "tts_text": tts_txt,
            "visual_query": vq,
            "subject_type": stype,
            "forbidden_terms": forb,
        })
    return {
        "title": str(title or "").strip(),
        "thesis": str(thesis or "").strip(),
        "beats": out_beats,
    }


def build_short_json_output(plan: dict[str, Any]) -> dict[str, Any]:
    """Build the Short-form unbroken-arc JSON output matching the exact requested schema."""
    title = str(plan.get("title") or "").strip()
    thesis = str(plan.get("thesis") or plan.get("central_thread") or plan.get("endingTakeaway") or plan.get("chosenTopic") or "").strip()
    raw_beats = list(plan.get("beats") or [])
    return build_unbroken_arc_json_output(title=title, thesis=thesis, beats=raw_beats)


def format_structured_short_script(plan: dict[str, Any]) -> str:
    """Format a normalized Short documentary plan in editing-ready order.
    Uses the 4-5 beat narrative arc (hook | mechanism | advantage | tradeoff | payoff) with NO robotic Number 1/2/3 cards,
    and prints domain, required_entity, forbidden_domains, and per-beat Narration/Caption/Visual Query/Fallback Visual/Match Check.
    """
    chosen_topic = str(plan.get("chosenTopic") or plan.get("chosen_topic") or plan.get("title") or "").strip()
    title = str(plan.get("title") or chosen_topic).strip()
    primary_niche = str(plan.get("primaryNiche") or plan.get("primary_niche") or "").strip()
    main_subject = str(plan.get("required_entity") or plan.get("mainSubject") or plan.get("main_subject") or infer_main_subject(chosen_topic, title)).strip()
    domain = str(plan.get("domain") or infer_short_domain(chosen_topic or title, primary_niche)).strip()
    forbidden_domains = list(plan.get("forbidden_domains") or default_forbidden_domains(domain))
    thumb_idea = str(plan.get("thumbnailIdea") or plan.get("thumbnail_idea") or "").strip()
    takeaway = str(plan.get("endingTakeaway") or plan.get("ending_takeaway") or "").strip()
    comment_q = str(plan.get("commentPrompt") or plan.get("comment_prompt") or "").strip()
    raw_tags = plan.get("hashtags") or []
    hashtags = [str(t).strip() for t in raw_tags if str(t).strip()]
    beats = list(plan.get("beats") or [])

    lines: list[str] = [f"Chosen Topic: {chosen_topic}"]
    if primary_niche:
        lines.append(f"Primary Niche (LOCKED): {primary_niche}")
    lines.append(f"Domain (LOCKED): {domain}")
    if main_subject:
        lines.append(f"Required Entity (LOCKED): {main_subject}")
    if forbidden_domains:
        lines.append(f"Forbidden Domains: {', '.join(forbidden_domains)}")
    lines.append(f"Clickable Title: {title}")
    if thumb_idea:
        lines.append(f"Thumbnail Idea (for Long-Form): {thumb_idea}")
    lines.append("")

    display_t = clean_display_title(title)
    total = len(beats)
    for idx, b in enumerate(beats, start=1):
        stage = normalize_short_stage(str(b.get("stage") or b.get("badgeLabel") or ""), idx, total)
        badge = SHORT_STAGE_BADGES.get(stage, stage.upper())
        stage_title = str(b.get("stageTitle") or "").strip()
        heading = f"=== {badge}: {stage_title} ===" if stage_title else f"=== {badge} ==="
        lines.append(heading)

        raw_vis = str(b.get("onScreenVisual") or "").strip() or str(b.get("aiPrompt") or b.get("visual_query") or b.get("searchQuery") or "").strip()
        if idx == 1 and display_t and "TITLE CARD" not in raw_vis.upper():
            raw_vis = f"TITLE CARD pasted boldly front-center: '{display_t}' FIRST as voiceover calls it out — then cut to: {raw_vis}"
        cam = str(b.get("cameraMotion") or "").strip()
        ov = str(b.get("overlay") or "none").strip()
        sfx_raw = str(b.get("sfxTag") or Path(str(b.get("sfxUrl") or "")).stem or "none").strip()
        music_cue = str(b.get("musicCue") or "").strip()
        meta_bits: list[str] = []
        if cam:
            meta_bits.append(f"camera: {cam}")
        if ov and ov != "none":
            meta_bits.append(f"overlay: {ov}")
        if sfx_raw and sfx_raw != "none":
            meta_bits.append(f"SFX={sfx_raw}")
        if music_cue:
            meta_bits.append(f"Music={music_cue}")
        vis_line = f"{raw_vis} ({' | '.join(meta_bits)})" if meta_bits else raw_vis
        lines.append(f"[ON-SCREEN VISUAL]: {vis_line}")

        narr = str(b.get("narration") or "").strip()
        cap = str(b.get("on_screen_caption") or b.get("onScreenText") or stage_title).strip()
        vq = str(b.get("visual_query") or b.get("visualQuery") or b.get("searchQuery") or "").strip()
        if not vq:
            vq = ensure_subject_locked_query("", main_subject, action_hint=stage_title or narr)
        fb_vis = str(b.get("fallback_visual") or b.get("fallbackVisual") or "").strip()
        if not fb_vis:
            fb_vis = f"Clean verified shot or labeled diagram of {main_subject or title} showing {stage_title.lower() or stage}."
        match_chk = str(b.get("matchCheck") or "").strip()
        if not match_chk:
            match_chk = f"Shows {main_subject or 'the required entity'} inside {domain} with zero forbidden-domain drift."
        min_d = int(round(max(8, float(b.get("min_duration_sec") or b.get("durationSec") or 8))))

        lines.append(f"Stage: {stage} (min {min_d}s)")
        lines.append(f"Narration: {narr}")
        lines.append(f"On-Screen Caption: {cap}")
        lines.append(f"Visual Query: {vq}")
        lines.append(f"Fallback Visual: {fb_vis}")
        lines.append(f"Match Check: {match_chk}")
        lines.append("")

    if takeaway or comment_q:
        lines.append("=== TAKEAWAY & ENGAGEMENT ===")
        if takeaway:
            lines.append(f"Takeaway: {takeaway}")
        if comment_q:
            lines.append(f"Engagement Question: {comment_q}")
        lines.append("")

    if hashtags:
        lines.append(f"Hashtags: {' '.join(hashtags[:5])}")
    return "\n".join(lines).strip() + "\n"


def format_structured_long_script(script: dict[str, Any]) -> str:
    """Format a normalized Long-Form script JSON strictly in editing-ready order:
    Header -> THE HOOK -> NUMBERED COUNTDOWN (Number 1..N with [ON-SCREEN VISUAL] / [VOICEOVER]) -> ENDING & ENGAGEMENT QUESTION -> Hashtags.
    """
    chosen_topic = str(script.get("chosen_topic") or script.get("title") or "").strip()
    title = str(script.get("title") or chosen_topic).strip()
    thumb_idea = str(script.get("thumbnail_idea") or "").strip()
    thumb_text = str(script.get("thumbnail_text") or "").strip()
    takeaway = str(script.get("ending_takeaway") or "").strip()
    comment_q = str(script.get("comment_prompt") or "").strip()
    raw_tags = script.get("hashtags") or []
    hashtags = [str(t).strip() for t in raw_tags if str(t).strip()]
    hook_beats = list(script.get("hook_beats") or [])
    chapters = list(script.get("chapters") or [])
    body_beats = list(script.get("beats") or [])

    primary_niche = str(script.get("primary_niche") or script.get("primaryNiche") or "").strip()
    lines: list[str] = [
        f"Chosen Topic: {chosen_topic}",
    ]
    if primary_niche:
        lines.append(f"Primary Niche (LOCKED): {primary_niche}")
    lines.append(f"Clickable Title: {title}")
    if thumb_idea or thumb_text:
        thumb_line = f"{thumb_idea} | Bold Text: {thumb_text}".strip(" |") if (thumb_idea and thumb_text) else (thumb_idea or thumb_text)
        lines.append(f"Thumbnail Idea: {thumb_line}")
    lines.append("")

    def _beat_visual(beat: dict[str, Any], bold_num: int = 0) -> str:
        raw_vis = str(beat.get("on_screen_visual") or "").strip()
        if not raw_vis:
            raw_vis = str(
                beat.get("ai_prompt")
                or beat.get("visual_alignment_note")
                or beat.get("exact_query")
                or beat.get("broad_query")
                or beat.get("chapter_title")
                or ""
            ).strip()
        cam = str(beat.get("camera_motion") or "").strip()
        ov = str(beat.get("overlay") or "none").strip()
        on_txt = str(beat.get("on_screen_text") or beat.get("anchor_phrase") or "").strip()
        sfx_raw = str(beat.get("sfx_tag") or beat.get("sfx_event") or beat.get("sfx") or "none").strip()
        music_cue = str(beat.get("music_cue") or script.get("music_mood") or "").strip()

        parts: list[str] = []
        if bold_num >= 1:
            prefix = f"BOLD NUMBER {bold_num}"
            if raw_vis.upper().startswith(prefix):
                parts.append(raw_vis)
            else:
                parts.append(f"{prefix} pops up alone on screen FIRST — then cut to: {raw_vis}")
        else:
            parts.append(raw_vis)

        meta_bits: list[str] = []
        if cam:
            meta_bits.append(f"camera: {cam}")
        if ov and ov != "none":
            meta_bits.append(f"overlay: {ov}")
        if on_txt:
            meta_bits.append(f"[ON-SCREEN TEXT]: {on_txt}")
        sfx_music: list[str] = []
        if sfx_raw and sfx_raw != "none":
            sfx_music.append(f"SFX={sfx_raw}")
        if music_cue:
            sfx_music.append(f"Music={music_cue}")
        if sfx_music:
            meta_bits.append(f"[SFX / MUSIC]: {', '.join(sfx_music)}")
        if meta_bits:
            parts.append("(" + " | ".join(meta_bits) + ")")
        return " ".join(parts).strip()

    # 1. THE HOOK
    display_t = clean_display_title(title)
    lines.append("=== THE HOOK (0–15 SECONDS) ===")
    if hook_beats:
        for hb_idx, hb in enumerate(hook_beats):
            hb_vis = _beat_visual(hb, bold_num=0)
            if hb_idx == 0 and display_t and "TITLE CARD" not in hb_vis.upper():
                hb_vis = f"TITLE CARD pasted boldly front-center: '{display_t}' FIRST as voiceover calls it out — then cut to: {hb_vis}"
            lines.append(f"[ON-SCREEN VISUAL]: {hb_vis}")
            lines.append(f"[VOICEOVER]: {str(hb.get('narration') or '').strip()}")
    else:
        lines.append(f"[ON-SCREEN VISUAL]: TITLE CARD pasted boldly front-center: '{display_t}' FIRST as voiceover calls it out — then cut to strongest B-roll.")
        lines.append(f"[VOICEOVER]: {str(script.get('hook') or '').strip()}")
    lines.append("")

    # 2. NUMBERED COUNTDOWN
    lines.append("=== NUMBERED COUNTDOWN ===")
    ch_meta_map: dict[int, dict[str, Any]] = {
        int(c.get("chapter_number") or i): c for i, c in enumerate(chapters, start=1) if isinstance(c, dict)
    }
    grouped: dict[int, list[dict[str, Any]]] = {}
    for b in body_beats:
        cn = int(b.get("chapter_number") or 1)
        grouped.setdefault(cn, []).append(b)

    ordered_nums = sorted(set(ch_meta_map.keys()) | set(grouped.keys()))
    for seq_idx, ch_num in enumerate(ordered_nums, start=1):
        ch_meta = ch_meta_map.get(ch_num, {})
        ch_title = str(ch_meta.get("chapter_title") or ch_meta.get("proper_name") or f"Chapter {seq_idx}").strip()
        lines.append(f"Number {seq_idx}: {ch_title}")
        c_beats = grouped.get(ch_num, [])
        for b_idx, cb in enumerate(c_beats):
            lines.append(f"[ON-SCREEN VISUAL]: {_beat_visual(cb, bold_num=seq_idx if b_idx == 0 else 0)}")
            lines.append(f"[VOICEOVER]: {str(cb.get('narration') or '').strip()}")
        bridge = str(ch_meta.get("open_loop_bridge") or "").strip()
        if bridge:
            lines.append(f"[OPEN-LOOP BRIDGE]: {bridge}")
        lines.append("")

    # 3. ENDING & ENGAGEMENT QUESTION
    lines.append("=== ENDING & ENGAGEMENT QUESTION ===")
    if takeaway:
        lines.append(f"Takeaway: {takeaway}")
    if comment_q:
        lines.append(f"Engagement Question: {comment_q}")
    if not takeaway and not comment_q and body_beats:
        lines.append(f"Takeaway: {str(body_beats[-1].get('narration') or '').strip()}")
    lines.append("")

    if hashtags:
        lines.append(f"Hashtags: {' '.join(hashtags[:5])}")
    return "\n".join(lines).strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Edge-TTS + FFmpeg optimized YouTube director script JSON.")
    parser.add_argument("--topic", required=False, default="", help="Video topic.")
    parser.add_argument("--scenes", type=int, default=8, help="Target number of 4-6s scenes (default: 8).")
    parser.add_argument("--out", default="", help="Optional output JSON path.")
    parser.add_argument("--synth-sfx", default="", help="Optional directory to populate director SFX files.")
    parser.add_argument("--fetch-wikimedia", action="store_true", help="Fetch missing SFX from Wikimedia Commons.")
    args = parser.parse_args()

    if args.synth_sfx:
        sfx_map = synthesize_director_sfx_pack(Path(args.synth_sfx), allow_network=args.fetch_wikimedia)
        if not args.topic:
            print(json.dumps({k: str(v) for k, v in sfx_map.items()}, indent=2))
            return 0
    if not args.topic:
        parser.error("--topic is required unless using --synth-sfx only.")

    plan = generate_director_script(args.topic, scene_count=max(4, min(20, args.scenes)))
    formatted = json.dumps(plan, indent=2, ensure_ascii=False)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(formatted + "\n", encoding="utf-8")
        print(f"Wrote director script ({len(plan['scenes'])} scenes, voice={plan['recommended_voice']}, rate={plan['tts_rate']}) -> {out_path}")
    else:
        print(formatted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
