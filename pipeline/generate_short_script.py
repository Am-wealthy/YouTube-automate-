#!/usr/bin/env python3
"""
High-retention vertical animated explainer Shorts script generator (60-90s).

Uses the Gemini API (GEMINI_API_KEY from env only — never for images or music)
to produce strict JSON with:
- title (<= 65 chars)
- hook (immediate second-person thought experiment or cause-and-effect opener)
- payoff_callback (ties the ending straight back to the opening hook)
- beats (3-6s beats, 8-15 spoken words each):
  - narration, motif_id (validated against ./assets/motifs/manifest.json with
    closest universal fallback), onscreen_label (optional 2-4 words),
    transition ("pop_in" | "zoom_in" | "slide_up" | "morph" | "hard_cut"),
    sfx_tag ("whoosh" | "pop" | "impact" | "tick" | "chime")
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv() -> None:
        return None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from generate_script import (
        FALLBACK_MODEL,
        PRIMARY_MODEL,
        load_past_titles,
        save_past_title,
        scrub_banned_fillers,
        strip_banned_intro,
        strip_json_fences,
    )
except ImportError:  # pragma: no cover
    PRIMARY_MODEL = "gemini-helium"
    FALLBACK_MODEL = "gemini-3.5-flash-lite"

    def strip_json_fences(raw_text: str) -> str:
        text = raw_text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()

    def strip_banned_intro(text: str) -> str:
        return re.sub(
            r"^\s*(?:hey guys|welcome back|in this video|today we will|have you ever wondered)[^.!?]*[.!?]\s*",
            "",
            str(text or "").strip(),
            flags=re.IGNORECASE,
        ).strip()

    def scrub_banned_fillers(text: str) -> str:
        return re.sub(r"\b(?:basically|delve|fascinating|tapestry|nestled|testament)\b,?\s*", "", str(text or ""), flags=re.IGNORECASE).strip()

    def load_past_titles(history_path: Path) -> list[str]:
        return []

    def save_past_title(history_path: Path, title: str) -> None:
        return None

ALLOWED_TRANSITIONS = ("pop_in", "zoom_in", "slide_up", "morph", "hard_cut")
ALLOWED_SFX = ("whoosh", "pop", "impact", "tick", "chime")


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def load_motif_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {
            "default_motif": "lightbulb",
            "motifs": [
                {"id": "lightbulb", "label": "Idea & Insight", "file": "lightbulb.svg", "keywords": ["idea", "answer", "why"]},
                {"id": "earth", "label": "Planet & World", "file": "earth.svg", "keywords": ["earth", "world", "planet"]},
                {"id": "brain", "label": "Mind & Psychology", "file": "brain.svg", "keywords": ["brain", "mind", "think"]},
                {"id": "clock", "label": "Time & Speed", "file": "clock.svg", "keywords": ["time", "clock", "second"]},
                {"id": "lightning", "label": "Energy & Shock", "file": "lightning.svg", "keywords": ["energy", "power", "speed"]},
            ],
        }
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def resolve_motif_id(
    raw_motif: str,
    narration: str,
    onscreen_label: str,
    manifest: dict[str, Any],
) -> str:
    """Map motif_id strictly to a local manifest motif; fall back to closest universal match."""
    motifs = [m for m in (manifest.get("motifs") or []) if isinstance(m, dict) and m.get("id")]
    default_id = str(manifest.get("default_motif") or (motifs[0]["id"] if motifs else "lightbulb"))
    by_id = {str(m["id"]).strip().lower(): str(m["id"]).strip() for m in motifs}

    cleaned = re.sub(r"[^a-z0-9_]+", "_", str(raw_motif or "").strip().lower()).strip("_")
    if cleaned in by_id:
        return by_id[cleaned]

    # Exact substring or keyword scoring against raw_motif + label + narration
    query_text = f"{cleaned.replace('_', ' ')} {onscreen_label} {narration}".lower()
    query_tokens = set(re.findall(r"[a-z0-9]+", query_text))
    best_id = default_id
    best_score = 0
    for m in motifs:
        mid = str(m["id"]).strip()
        kws = [str(k).lower() for k in (m.get("keywords") or [])]
        cat = str(m.get("category") or "").lower()
        score = 0
        if mid.lower() in cleaned or cleaned in mid.lower():
            score += 4
        if cat and cat in query_tokens:
            score += 2
        for kw in kws:
            if kw in query_tokens:
                score += 3
            elif len(kw) >= 4 and kw in query_text:
                score += 2
        if score > best_score:
            best_score = score
            best_id = mid
    return best_id


def normalize_transition(raw: Any, index: int) -> str:
    t = re.sub(r"[\s-]+", "_", str(raw or "").strip().lower())
    if t in ALLOWED_TRANSITIONS:
        return t
    if "zoom" in t:
        return "zoom_in"
    if "slide" in t or "up" in t:
        return "slide_up"
    if "morph" in t or "fade" in t:
        return "morph"
    if "cut" in t:
        return "hard_cut"
    if "pop" in t:
        return "pop_in"
    return ALLOWED_TRANSITIONS[index % len(ALLOWED_TRANSITIONS)]


def normalize_sfx(raw: Any, transition: str) -> str:
    s = re.sub(r"[\s-]+", "_", str(raw or "").strip().lower())
    if s in ALLOWED_SFX:
        return s
    if "boom" in s or "hit" in s or "punch" in s:
        return "impact"
    if "ping" in s or "bell" in s or "ding" in s:
        return "chime"
    if "clock" in s or "click" in s or "count" in s:
        return "tick"
    if "swoosh" in s or "slide" in s:
        return "whoosh"
    if "pop" in s or "bubble" in s:
        return "pop"
    fallback_map = {
        "pop_in": "pop",
        "zoom_in": "whoosh",
        "slide_up": "whoosh",
        "morph": "chime",
        "hard_cut": "impact",
    }
    return fallback_map.get(transition, "pop")


def clean_onscreen_label(raw: Any) -> str:
    text = re.sub(r"\s+", " ", str(raw or "").strip())
    if not text:
        return ""
    words = text.split()
    return " ".join(words[:4]).upper()


def infer_music_mood(topic: str, title: str) -> str:
    text = f"{topic} {title}".lower()
    if any(w in text for w in ("danger", "dead", "collapse", "trap", "terrifying", "mystery", "secret", "warning", "stop")):
        return "tense minimal pulse"
    if any(w in text for w in ("space", "quantum", "atom", "physics", "brain", "science", "time", "gravity")):
        return "curious science ambient"
    return "upbeat minimal explainer"


def build_system_instruction(motif_ids: list[str]) -> str:
    motif_list = ", ".join(motif_ids)
    return f"""You are an elite YouTube Shorts explainer writer specializing in tight 60-90 second animated thought experiments and cause-and-effect science stories.

STRICT RULES:
1. Cold Open Hook (first sentence):
   - Open immediately with a vivid second-person thought experiment ("If you...", "Imagine your...") OR a startling cause-and-effect fact.
   - BANNED openers: "Hey guys", "Welcome back", "In this video", "Today we will", "Have you ever wondered".
2. Conversational, Anti-AI Voice:
   - Write short, punchy spoken lines: 8-15 words per beat (3-6 seconds each).
   - Use concrete numbers, physical mechanisms, and crisp cause->effect escalation.
   - BANNED filler words: "basically", "delve", "fascinating", "tapestry", "nestled", "testament", "it is important to note".
3. Tight Structure (14-20 beats, 60-90 seconds total):
   - Every beat escalates the thought experiment or reveals the next domino.
   - End with a crisp `payoff_callback` beat that ties straight back to the opening hook's image or question.
4. Motif Mapping (NO stock video queries):
   - Choose `motif_id` strictly from this local library: [{motif_list}]
   - Keep `onscreen_label` optional, 2-4 crisp words (stats, numbers, key terms) — leave empty on roughly half the beats so visuals breathe.
   - `transition` must be one of: "pop_in", "zoom_in", "slide_up", "morph", "hard_cut".
   - `sfx_tag` must be one of: "whoosh", "pop", "impact", "tick", "chime".
5. Title Constraint:
   - High-curiosity YouTube Shorts title, 60 characters or fewer (no hashtags inside title).

Output valid JSON ONLY (no markdown fences, no commentary) with this exact structure:
{{
  "title": "Short Punchy Curiosity Title",
  "hook": "Opening first-sentence hook verbatim.",
  "payoff_callback": "Final punchy sentence tying straight back to the hook.",
  "youtube_description": "1-2 sentence curiosity summary with #Shorts and 2 topic hashtags.",
  "tags": ["shorts", "science", "explainer"],
  "beats": [
    {{
      "narration": "If you froze time for one second, air would turn solid.",
      "motif_id": "clock",
      "onscreen_label": "1 SECOND",
      "transition": "zoom_in",
      "sfx_tag": "impact"
    }}
  ]
}}"""


def normalize_short_script(raw: dict[str, Any], topic: str, manifest: dict[str, Any]) -> dict[str, Any]:
    title = scrub_banned_fillers(str(raw.get("title") or topic or "Explainer Short").strip())
    title = re.sub(r"\s*#\S+", "", title).strip()[:65] or "Explainer Short"

    raw_beats = [b for b in (raw.get("beats") or []) if isinstance(b, dict)]
    beats: list[dict[str, Any]] = []
    for idx, b in enumerate(raw_beats):
        narration = scrub_banned_fillers(str(b.get("narration") or "").strip())
        if idx == 0:
            narration = strip_banned_intro(narration)
        if not narration:
            continue
        label = clean_onscreen_label(b.get("onscreen_label"))
        motif_id = resolve_motif_id(str(b.get("motif_id") or ""), narration, label, manifest)
        transition = normalize_transition(b.get("transition"), idx)
        sfx_tag = normalize_sfx(b.get("sfx_tag"), transition)
        beats.append({
            "beat_number": len(beats) + 1,
            "narration": narration,
            "motif_id": motif_id,
            "onscreen_label": label,
            "transition": transition,
            "sfx_tag": sfx_tag,
        })

    if not beats:
        raise ValueError("Gemini short script returned zero usable beats.")

    hook = strip_banned_intro(scrub_banned_fillers(str(raw.get("hook") or beats[0]["narration"]).strip()))
    if not hook:
        hook = beats[0]["narration"]

    payoff = scrub_banned_fillers(str(raw.get("payoff_callback") or beats[-1]["narration"]).strip())
    if not payoff:
        payoff = beats[-1]["narration"]

    desc = scrub_banned_fillers(str(raw.get("youtube_description") or f"{hook} #Shorts").strip())
    if "#short" not in desc.lower():
        desc = f"{desc}\n\n#Shorts"

    raw_tags = [str(t).strip().lstrip("#") for t in (raw.get("tags") or []) if str(t).strip()]
    if "shorts" not in [t.lower() for t in raw_tags]:
        raw_tags.insert(0, "shorts")

    return {
        "format": "short",
        "title": title,
        "hook": hook,
        "payoff_callback": payoff,
        "music_mood": infer_music_mood(topic, title),
        "youtube_description": desc,
        "tags": raw_tags[:15],
        "beats": beats,
    }


def _call_gemini_short(prompt: str, system_instruction: str, primary_model: str) -> str:
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required.")

    try:
        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=90_000))
    except Exception:
        client = genai.Client(api_key=api_key)

    models: list[str] = []
    for m in (os.getenv("GEMINI_MODEL", "").strip(), primary_model, FALLBACK_MODEL):
        if m and m not in models:
            models.append(m)

    last_err: Exception | None = None
    for model in models:
        for attempt in range(1, 4):
            try:
                log(f"Calling Gemini model='{model}' (attempt {attempt}) for Short script...")
                resp = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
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
                    log(f"Model '{model}' unavailable (404); trying next fallback...")
                    break
                if ("429" in err_s or "503" in err_s or "RESOURCE_EXHAUSTED" in err_s.upper()) and attempt < 3:
                    wait_s = 5 * (2 ** (attempt - 1))
                    log(f"Gemini transient error ({err_s[:120]}); retrying in {wait_s}s...")
                    time.sleep(wait_s)
                    continue
                log(f"Gemini '{model}' error ({err_s[:160]}); trying next fallback...")
                break
    raise RuntimeError(f"All Gemini models failed for Short script: {last_err}")


def generate_short_script(
    topic: str,
    manifest_path: Path,
    model: str = PRIMARY_MODEL,
    past_titles: list[str] | None = None,
) -> dict[str, Any]:
    load_dotenv()
    manifest = load_motif_manifest(manifest_path)
    motif_ids = [str(m["id"]) for m in (manifest.get("motifs") or []) if isinstance(m, dict) and m.get("id")]
    system_instruction = build_system_instruction(motif_ids)
    titles = past_titles or []
    past_list = "\n".join(f"{i}. {t}" for i, t in enumerate(titles[-30:], start=1)) if titles else "None yet."

    prompt = (
        f"Topic / Thought Experiment: {topic}\n"
        "Target duration: 65-85 seconds (15-18 crisp beats, ~170-210 spoken words total).\n"
        "Open with an immediate second-person thought experiment or cause-and-effect hook.\n"
        "Every beat is 8-15 punchy spoken words mapped to one exact motif_id from the local manifest.\n"
        "Include a payoff_callback beat at the end that loops straight back to the opening hook.\n"
        f"Avoid overlapping these published titles:\n{past_list}\n"
        "Return ONLY the valid JSON object."
    )
    raw_text = _call_gemini_short(prompt, system_instruction, primary_model=model)
    parsed = json.loads(strip_json_fences(raw_text))
    if not isinstance(parsed, dict):
        raise ValueError("Gemini Short script output must be a JSON object.")
    return normalize_short_script(parsed, topic=topic, manifest=manifest)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(line_buffering=True)
            except Exception:
                pass
    parser = argparse.ArgumentParser(description="Generate a 60-90s animated explainer YouTube Short script JSON.")
    parser.add_argument("--topic", required=True, help="Short topic or thought experiment")
    parser.add_argument("--manifest", default="assets/motifs/manifest.json", help="Path to local motifs manifest JSON")
    parser.add_argument("--past-titles-file", default="data/published_titles.json", help="Published titles history JSON")
    parser.add_argument("--out", default="output/short_1/script.json", help="Output script JSON path")
    parser.add_argument("--model", default=PRIMARY_MODEL, help=f"Gemini model (default: {PRIMARY_MODEL})")
    args = parser.parse_args()

    history_path = Path(args.past_titles_file)
    past_titles = load_past_titles(history_path)
    script = generate_short_script(
        topic=args.topic.strip(),
        manifest_path=Path(args.manifest),
        model=args.model,
        past_titles=past_titles,
    )

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(script, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    save_past_title(history_path, script["title"])

    log(f"Saved Short script '{script['title']}' ({len(script['beats'])} beats, mood='{script['music_mood']}') -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
