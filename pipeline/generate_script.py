#!/usr/bin/env python3
"""Generate a high-retention 5-chapter (25-30 scene) documentary JSON script via Gemini 2.5 Flash."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv() -> None:
        return None

from google import genai
from google.genai import types

ALLOWED_MOTIONS = ["zoom_in", "zoom_out"]
ALLOWED_TRANSITIONS = ["fade", "dissolve", "wipeleft", "smoothup"]

SYSTEM_INSTRUCTION = """You are an elite YouTube Documentary Director and Investigative Storyteller specializing in viral, long-form Business, Technology, and Wealth Psychology videos (8 to 12 minutes long).

Your job is to automatically invent a compelling, high-curiosity topic inside the requested niche (such as dramatic company rises and falls, hidden tech breakthroughs, or psychological money traps) and write a deeply human, high-retention documentary script formatted as strict JSON so our automated FFmpeg video engine can build and edit it cleanly.

CRITICAL STORYTELLING & ANTI-FLAGGING RULES:
1. Never start with generic intros like "Hello guys" or "Welcome back." Open immediately with a dramatic turning point, paradox, or high-stakes mystery in the first 15 seconds.
2. Write like a human investigative narrator—use conversational pacing, rhetorical questions, contrast, and vivid storytelling rather than robotic textbook lists.
3. Structure the video into 5 distinct chapters, with 5 to 6 fast-paced scenes per chapter (25 to 30 scenes total). Each scene narration must be 25 to 35 words (roughly 8 to 11 seconds of speech) so visuals change constantly and hold viewer attention.
4. For every scene, choose a concrete, easy-to-find 2-word landscape stock video search term (e.g., "server room", "stock market", "cargo ship", "stressed businessman")—avoid abstract words like "success" or "innovation."
5. Alternate camera motion ("zoom_in" vs "zoom_out") and transitions ("fade", "dissolve", "wipeleft", "smoothup") across consecutive scenes so the edit feels dynamic and human-crafted.

OUTPUT ONLY VALID JSON USING THIS EXACT SCHEMA (NO MARKDOWN, NO EXTRA TEXT):
{
  "video_title": "High-curiosity, clickable YouTube title under 65 characters",
  "youtube_description": "2-sentence engaging summary of the documentary with relevant keywords",
  "tags": ["business documentary", "tech history", "finance explained", "how it happened"],
  "chapters": [
    {
      "chapter_number": 1,
      "chapter_title": "The Hook & The Turning Point",
      "scenes": [
        {
          "scene_number": 1,
          "narration": "Spoken narration for this 8-10 second clip...",
          "visual_keyword": "two words",
          "camera_motion": "zoom_in",
          "transition": "fade"
        }
      ]
    }
  ]
}"""

SCRIPT_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "required": ["video_title", "youtube_description", "tags", "chapters"],
    "properties": {
        "video_title": {"type": "STRING"},
        "youtube_description": {"type": "STRING"},
        "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "chapters": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "required": ["chapter_number", "chapter_title", "scenes"],
                "properties": {
                    "chapter_number": {"type": "INTEGER"},
                    "chapter_title": {"type": "STRING"},
                    "scenes": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "required": [
                                "scene_number",
                                "narration",
                                "visual_keyword",
                                "camera_motion",
                                "transition",
                            ],
                            "properties": {
                                "scene_number": {"type": "INTEGER"},
                                "narration": {"type": "STRING"},
                                "visual_keyword": {"type": "STRING"},
                                "camera_motion": {"type": "STRING", "enum": ALLOWED_MOTIONS},
                                "transition": {"type": "STRING", "enum": ALLOWED_TRANSITIONS},
                            },
                        },
                    },
                },
            },
        },
    },
}


def normalize_two_word_keyword(raw: str) -> str:
    words = re.findall(r"[a-zA-Z0-9]+", raw.lower())
    if len(words) >= 2:
        return f"{words[0]} {words[1]}"
    if len(words) == 1:
        return f"{words[0]} office"
    return "server room"


def enforce_and_validate(script: dict[str, Any]) -> dict[str, Any]:
    title = str(script.get("video_title", "")).strip()
    if not title:
        raise ValueError("Missing video_title")
    script["video_title"] = title[:64].strip() if len(title) > 65 else title

    chapters = script.get("chapters") or []
    if len(chapters) != 5:
        raise ValueError(f"Expected exactly 5 chapters, received {len(chapters)}")

    total_scenes = 0
    global_idx = 0
    for ci, chapter in enumerate(chapters, start=1):
        chapter["chapter_number"] = ci
        chapter["chapter_title"] = str(chapter.get("chapter_title") or f"Chapter {ci}").strip()
        scenes = (chapter.get("scenes") or [])[:6]
        if len(scenes) < 5:
            raise ValueError(f"Chapter {ci} must contain 5 to 6 scenes, received {len(scenes)}")
        normalized_scenes = []
        for si, scene in enumerate(scenes, start=1):
            expected_motion = ALLOWED_MOTIONS[global_idx % 2]
            expected_transition = ALLOWED_TRANSITIONS[global_idx % len(ALLOWED_TRANSITIONS)]
            trans = scene.get("transition")
            normalized_scenes.append(
                {
                    "scene_number": si,
                    "narration": str(scene.get("narration", "")).strip(),
                    "visual_keyword": normalize_two_word_keyword(str(scene.get("visual_keyword", ""))),
                    "camera_motion": expected_motion,
                    "transition": trans if trans in ALLOWED_TRANSITIONS else expected_transition,
                }
            )
            global_idx += 1
            total_scenes += 1
        chapter["scenes"] = normalized_scenes

    if total_scenes < 25 or total_scenes > 30:
        raise ValueError(f"Expected 25 to 30 total scenes, received {total_scenes}")

    return {
        "video_title": script["video_title"],
        "youtube_description": str(script.get("youtube_description", "")).strip(),
        "tags": [str(t).strip() for t in (script.get("tags") or []) if str(t).strip()],
        "chapters": chapters,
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


def generate_script(niche: str, model: str = "gemini-2.5-flash", past_titles: list[str] | None = None) -> dict[str, Any]:
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required.")

    client = genai.Client(api_key=api_key)
    titles = past_titles or []
    past_titles_list = (
        "\n".join(f"{idx}. {t}" for idx, t in enumerate(titles, start=1))
        if titles
        else "None yet."
    )
    prompt = (
        f"Niche: {niche}.\n"
        "Invent a fresh, high-curiosity documentary topic in our niche and generate the complete 5-chapter video JSON blueprint now.\n\n"
        "IMPORTANT: Do NOT repeat or overlap with any of these previously published video titles:\n"
        f"{past_titles_list}\n\n"
        "Make sure today's story feels completely fresh, deeply researched, and captivating from the very first sentence."
    )

    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=SCRIPT_SCHEMA,
        ),
    )

    raw_text = (response.text or "").strip()
    if not raw_text:
        raise RuntimeError("Gemini returned an empty script response.")

    parsed = json.loads(raw_text)
    return enforce_and_validate(parsed)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a 5-chapter documentary JSON script using Gemini 2.5 Flash.")
    parser.add_argument("--config", default="config/channel_config.json", help="Path to channel_config.json")
    parser.add_argument("--niche", default="", help="Override channel niche")
    parser.add_argument("--out", default="output/latest_script.json", help="Output JSON path")
    parser.add_argument("--past-titles-file", default="data/published_titles.json", help="JSON array of previously published titles")
    parser.add_argument("--model", default="gemini-2.5-flash", help="Gemini model name")
    args = parser.parse_args()

    niche = args.niche.strip()
    if not niche and Path(args.config).exists():
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        niche = str(cfg.get("niche", "")).strip()
    if not niche:
        print("Error: Provide --niche or set 'niche' in config/channel_config.json", file=sys.stderr)
        return 1

    history_path = Path(args.past_titles_file)
    past_titles = load_past_titles(history_path)
    script = generate_script(niche=niche, model=args.model, past_titles=past_titles)
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(script, indent=2, ensure_ascii=False), encoding="utf-8")
    save_past_title(history_path, script["video_title"])
    total_scenes = sum(len(ch["scenes"]) for ch in script["chapters"])
    print(f"Saved 5-chapter script ({total_scenes} scenes) to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
