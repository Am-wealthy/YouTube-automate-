#!/usr/bin/env python3
"""
Topic-agnostic high-retention YouTube script generator (8-12 minutes, 5-8s visual beats).

Uses the Gemini API (read strictly from GEMINI_API_KEY) to output strict JSON with:
- title (<= 65 chars)
- hook (10-15s cold open — never "Welcome back" or "Hey guys")
- chapters (numbered list with chapter_title and optional rank/label e.g. "#5")
- music_direction (Lyria-compatible mood, bpm 60-120, intensity 1/10-5/10, lyria_prompt, negative_prompt)
- scenes (flat 5-8s visual beats with chapter_label, narration, exact_query, broad_query)
"""

from __future__ import annotations

import argparse
import json
import os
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

PRIMARY_MODEL = "gemini-helium"
FALLBACK_MODEL = "gemini-3.5-flash-lite"
ALLOWED_MOTIONS = ["zoom_in", "zoom_out", "pan_left", "pan_right"]
ALLOWED_TRANSITIONS = ["fade", "dissolve", "wipeleft", "smoothup"]
LOCKED_NEGATIVE_PROMPT = "vocals, singing, lyrics, loud sudden drops, harsh drums, distorted bass"

SYSTEM_INSTRUCTION = """You are an elite YouTube documentary writer, retention strategist, and film composer producing monetization-safe, faceless long-form videos (8 to 12 minutes) on ANY topic (top-5 lists, travel, terrifying places, history, mysteries, science, culture).

STRICT RETENTION & PACING RULES:
1. TITLE: High-curiosity, clickable YouTube title, strictly 65 characters or fewer.
2. HOOK: Punchy 10-15 second cold open. NEVER start with "Welcome back", "Hey guys", "Hello everyone", or channel intros. Open immediately with a vivid visual mystery, paradox, or high-stakes fact.
3. LENGTH & FAST BEATS: Write 1,250 to 1,650 total narration words broken into 65 to 90 short scene beats (target 5 to 8 seconds of spoken narration per scene, roughly 13 to 22 words each) so the visuals constantly change and never feel static.
4. CHAPTERS: Organize into clear numbered chapters (e.g., "#5" down to "#1" for top-5 lists, or logical story chapters "CHAPTER 1", "CHAPTER 2", etc.) with concise `chapter_title` labels suitable for clean on-screen title cards.
5. SEARCHABLE VISUAL QUERIES (EVERY SCENE):
   - `exact_query`: specific real-world place, landmark, artifact, or concrete subject name (e.g., "Gyeongbokgung Palace Seoul", "Catacombs of Paris skulls", "Jeju Island waterfall").
   - `broad_query`: 2-3 word generic landscape visual fallback (e.g., "Korean temple", "dark foggy forest", "ancient stone ruin").
6. PLAIN ORAL STORYTELLING: Write 1-2 crisp, engaging, conversational sentences per scene. No dense jargon walls, no filler, strong curiosity transitions.
7. MUSIC DIRECTION (LYRIA RULES):
   - `mood`: 2-3 emotional adjectives (e.g., "mysterious, eerie, atmospheric" or "warm, serene, wondrous").
   - `bpm`: integer between 60 and 120 matching pacing.
   - `intensity`: rating from "1/10" (very quiet) to "5/10" (moderate climax).
   - `lyria_prompt`: single descriptive prompt matching:
     "[Mood] instrumental background score tailored to the topic. [Core instruments and playing style]. [Tempo in BPM and gentle rhythmic feel]. [Production feel: warm room reverb / spacious / soft dynamics]. Smooth, consistent background bed designed for spoken narration. Instrumental only, no vocals, no lyrics, no chanting."
   - `negative_prompt`: "vocals, singing, lyrics, loud sudden drops, harsh drums, distorted bass"

OUTPUT ONLY VALID JSON matching this exact structure (no markdown fences, no extra text):
{
  "title": "Clickable YouTube title (max 65 chars)",
  "hook": "10-15 second cold open sentence(s) matching the opening scenes",
  "youtube_description": "2-sentence curiosity-driven summary with relevant hashtags",
  "tags": ["documentary", "top 5", "travel", "history"],
  "chapters": [
    {
      "chapter_number": 1,
      "chapter_label": "#5",
      "chapter_title": "Concise Landmark or Chapter Name"
    }
  ],
  "music_direction": {
    "mood": "warm, nostalgic, mysterious",
    "bpm": 84,
    "intensity": "2/10",
    "lyria_prompt": "Warm, nostalgic, mysterious instrumental background score. Soft ambient pads, gentle plucked strings, light pulse. 84 BPM with a gentle steady feel. Warm room reverb, spacious mix, soft dynamics. Smooth, consistent background bed designed for spoken narration. Instrumental only, no vocals, no lyrics, no chanting.",
    "negative_prompt": "vocals, singing, lyrics, loud sudden drops, harsh drums, distorted bass"
  },
  "scenes": [
    {
      "scene_number": 1,
      "chapter_number": 1,
      "chapter_label": "#5",
      "chapter_title": "Concise Landmark or Chapter Name",
      "narration": "1-2 plain-language, engaging sentences for a 5-8 second beat.",
      "exact_query": "Gyeongbokgung Palace Seoul",
      "broad_query": "Korean temple"
    }
  ]
}"""


def strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def clean_query(raw: str, max_words: int = 6, fallback: str = "scenic landscape") -> str:
    tokens = re.findall(r"[A-Za-z0-9'-]+", str(raw or ""))
    tokens = [t.strip("'-") for t in tokens if t.strip("'-")]
    if not tokens:
        return fallback
    return " ".join(tokens[:max_words])


def strip_banned_intro(text: str) -> str:
    cleaned = str(text or "").strip()
    cleaned = re.sub(
        r"^(?:welcome back|hey guys|hello everyone|hi everyone|what's up guys)[^.!?]*[.!?]\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned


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


def normalize_script(raw: dict[str, Any], topic: str) -> dict[str, Any]:
    title = str(raw.get("title") or raw.get("video_title") or topic).strip()
    if len(title) > 65:
        title = title[:65].rsplit(" ", 1)[0].rstrip(" ,:-")
    if not title:
        title = topic[:65]

    scenes_raw: list[dict[str, Any]] = []
    if isinstance(raw.get("scenes"), list) and raw["scenes"]:
        scenes_raw = [s for s in raw["scenes"] if isinstance(s, dict)]
    elif isinstance(raw.get("chapters"), list):
        for ci, ch in enumerate(raw["chapters"], start=1):
            if not isinstance(ch, dict):
                continue
            ch_label = str(ch.get("chapter_label") or f"CH {ci}").strip()
            ch_title = str(ch.get("chapter_title") or f"Chapter {ci}").strip()
            for sc in ch.get("scenes") or []:
                if isinstance(sc, dict):
                    merged = dict(sc)
                    merged.setdefault("chapter_number", ch.get("chapter_number", ci))
                    merged.setdefault("chapter_label", ch_label)
                    merged.setdefault("chapter_title", ch_title)
                    scenes_raw.append(merged)

    if not scenes_raw:
        raise ValueError("Gemini output did not contain any valid scenes.")

    normalized_scenes: list[dict[str, Any]] = []
    chapter_map: dict[int, dict[str, Any]] = {}
    if isinstance(raw.get("chapters"), list):
        for idx, ch in enumerate(raw["chapters"], start=1):
            if not isinstance(ch, dict):
                continue
            ch_num = int(ch.get("chapter_number") or idx)
            chapter_map[ch_num] = {
                "chapter_number": ch_num,
                "chapter_label": str(ch.get("chapter_label") or f"CH {ch_num}").strip()[:18],
                "chapter_title": str(ch.get("chapter_title") or f"Chapter {ch_num}").strip()[:70],
            }

    for idx, sc in enumerate(scenes_raw, start=1):
        narration = str(sc.get("narration") or sc.get("narration_text") or "").strip()
        if idx == 1:
            narration = strip_banned_intro(narration)
        if not narration:
            continue

        ch_num = int(sc.get("chapter_number") or 1)
        ch_meta = chapter_map.get(ch_num, {})
        ch_label = str(sc.get("chapter_label") or ch_meta.get("chapter_label") or "").strip()[:18]
        ch_title = str(sc.get("chapter_title") or ch_meta.get("chapter_title") or "").strip()[:70]
        if ch_num not in chapter_map and (ch_label or ch_title):
            chapter_map[ch_num] = {
                "chapter_number": ch_num,
                "chapter_label": ch_label or f"CH {ch_num}",
                "chapter_title": ch_title or f"Chapter {ch_num}",
            }

        fallback_kw = clean_query(sc.get("visual_keyword") or topic, max_words=3, fallback="scenic landscape")
        exact_q = clean_query(sc.get("exact_query") or fallback_kw, max_words=6, fallback=fallback_kw)
        broad_q = clean_query(sc.get("broad_query") or exact_q, max_words=3, fallback="scenic landscape")

        normalized_scenes.append(
            {
                "scene_number": len(normalized_scenes) + 1,
                "chapter_number": ch_num,
                "chapter_label": ch_label,
                "chapter_title": ch_title,
                "narration": narration,
                "exact_query": exact_q,
                "broad_query": broad_q,
                "camera_motion": ALLOWED_MOTIONS[(idx - 1) % len(ALLOWED_MOTIONS)],
                "transition": ALLOWED_TRANSITIONS[(idx - 1) % len(ALLOWED_TRANSITIONS)],
            }
        )

    if len(normalized_scenes) < 5:
        raise ValueError(f"Expected at least 5 usable scenes, received {len(normalized_scenes)}.")

    hook = strip_banned_intro(str(raw.get("hook") or ""))
    if not hook:
        hook = " ".join(s["narration"] for s in normalized_scenes[:2]).strip()

    chapters = [chapter_map[k] for k in sorted(chapter_map.keys())]
    if not chapters:
        chapters = [{"chapter_number": 1, "chapter_label": "", "chapter_title": title}]

    music_direction = validate_music_direction(raw.get("music_direction"), topic)

    description = str(raw.get("youtube_description") or "").strip()
    if not description:
        description = f"{hook}\n\nExplore {title} in this visual journey."

    tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()][:20]

    return {
        "title": title,
        "video_title": title,  # backward compatibility
        "hook": hook,
        "youtube_description": description,
        "tags": tags,
        "chapters": chapters,
        "music_direction": music_direction,
        "scenes": normalized_scenes,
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


def generate_content_with_fallback(
    client: genai.Client,
    contents: str,
    primary_model: str,
    fallback_model: str = FALLBACK_MODEL,
) -> str:
    models: list[str] = []
    for m in (os.getenv("GEMINI_MODEL", "").strip(), primary_model, fallback_model):
        if m and m not in models:
            models.append(m)

    last_err: Exception | None = None
    for model in models:
        for attempt in range(1, 4):
            try:
                resp = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                    ),
                )
                text = (resp.text or "").strip()
                if text:
                    return text
            except Exception as exc:
                last_err = exc
                err_s = str(exc)
                if "404" in err_s or "NOT_FOUND" in err_s.upper():
                    print(f"Model '{model}' unavailable (404); trying next fallback...", file=sys.stderr)
                    break
                if ("429" in err_s or "503" in err_s or "RESOURCE_EXHAUSTED" in err_s.upper()) and attempt < 3:
                    wait_s = 5 * (2 ** (attempt - 1))
                    print(f"Gemini '{model}' transient error (attempt {attempt}); retrying in {wait_s}s...", file=sys.stderr)
                    time.sleep(wait_s)
                    continue
                print(f"Gemini '{model}' error ({err_s[:160]}); trying next fallback...", file=sys.stderr)
                break
    raise RuntimeError(f"All Gemini models failed: {last_err}")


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

    client = genai.Client(api_key=api_key)
    titles = past_titles or []
    past_titles_list = (
        "\n".join(f"{idx}. {t}" for idx, t in enumerate(titles[-30:], start=1))
        if titles
        else "None yet."
    )
    target_scenes = max(40, min(95, target_minutes * 8))
    target_words = max(900, min(1800, target_minutes * 145))

    prompt = (
        f"Topic / Niche: {topic_or_niche}\n"
        f"Target duration: {target_minutes} minutes (~{target_words} narration words across {target_scenes} short 5-8 second scene beats).\n"
        "If the input is a broad niche, invent a fresh, high-curiosity specific title (e.g., top-5 list, mystery, history, or travel guide). "
        "If the input is already a specific topic, write directly about that topic.\n"
        "Start immediately with a riveting cold-open hook (NO 'Welcome back' or 'Hey guys').\n"
        "Every scene must pair natural spoken narration with a specific `exact_query` (landmark/subject) and a 2-3 word `broad_query` fallback.\n"
        f"Do NOT repeat or overlap with these previously published titles:\n{past_titles_list}\n"
        "Return ONLY the valid JSON object."
    )

    raw_text = generate_content_with_fallback(client, prompt, primary_model=model)
    parsed = json.loads(strip_json_fences(raw_text))
    if not isinstance(parsed, dict):
        raise ValueError("Gemini script output must be a top-level JSON object.")
    return normalize_script(parsed, topic=topic_or_niche)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a topic-agnostic, high-retention 8-12 minute YouTube script JSON via Gemini API."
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
    save_past_title(history_path, script["title"])

    print(
        f"Saved script '{script['title']}' "
        f"({len(script['chapters'])} chapters, {len(script['scenes'])} fast beats, "
        f"mood='{script['music_direction']['mood']}', bpm={script['music_direction']['bpm']}) to {out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
