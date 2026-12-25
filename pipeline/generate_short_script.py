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
ALLOWED_LAYOUTS = ("hero_motion", "split_compare", "meter_stat", "diagram_callout")
ALLOWED_CAMERA_MOVES = ("dolly_in", "pan", "shake", "float")
ALLOWED_SFX = ("whoosh", "pop", "impact", "tick", "chime")
ALLOWED_PROP_KINDS = ("globe", "ring", "gauge", "cutaway", "terrain", "tower", "diagram_cube")
ALLOWED_SHOT_FRAMINGS = ("split_scale", "wide_earth", "medium_subject")
ALLOWED_HUD_OVERLAYS = ("", "globe_inset", "meter_gauge", "diagram_callout", "ring_pulse")
ALLOWED_EXPLICIT_HUD_PROPS = frozenset({"gauge", "cutaway", "diagram_cube", "ring"})

_EARTH_SCALE_TERMS = (
    "earth", "planet", "globe", "world", "atmosphere", "orbit", "orbital",
    "equator", "hemisphere", "rotation", "spin", "spinning", "crust", "mantle",
    "horizon", "continents", "ocean", "space", "solar", "gravity", "magnetic field",
)
_HUMAN_EXPERIENCE_TERMS = (
    "you", "your", "people", "person", "human", "humans", "room", "rooms",
    "house", "homes", "city", "cities", "street", "streets", "building", "buildings",
    "floor", "wall", "walls", "window", "coffee", "chair", "bed", "car", "cars",
    "train", "sky", "feet", "ground", "body", "feel", "feels", "flung", "thrown",
    "step", "stand", "standing", "walk", "everyone", "everybody", "anyone", "we",
)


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


def load_models_manifest(manifest_path: Path) -> list[dict[str, Any]]:
    if not manifest_path.is_file():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        models = data.get("models") if isinstance(data, dict) else []
        return [m for m in (models or []) if isinstance(m, dict) and (m.get("file") or m.get("id"))]
    except Exception:
        return []


def validate_model_id(raw_model: str, models_manifest: list[dict[str, Any]]) -> str:
    """Strictly allow only .glb/.gltf filenames listed in assets/models/manifest.json."""
    if not models_manifest:
        return ""
    candidate = str(raw_model or "").strip()
    if not candidate:
        return ""
    cand_l = candidate.lower()
    for m in models_manifest:
        mid = str(m.get("id") or m.get("file") or "").strip()
        mfile = str(m.get("file") or mid).strip()
        if cand_l in (mid.lower(), mfile.lower(), Path(mfile).stem.lower()):
            return mfile
    return ""


def normalize_camera_move(raw: Any, layout: str, index: int) -> str:
    cleaned = re.sub(r"[\s-]+", "_", str(raw or "").strip().lower())
    if cleaned in ALLOWED_CAMERA_MOVES:
        return cleaned
    if "dolly" in cleaned or "zoom" in cleaned or "push" in cleaned:
        return "dolly_in"
    if "pan" in cleaned or "slide" in cleaned:
        return "pan"
    if "shake" in cleaned or "impact" in cleaned:
        return "shake"
    if "float" in cleaned or "drift" in cleaned:
        return "float"
    if layout == "hero_motion":
        return "dolly_in"
    if layout == "split_compare":
        return "pan"
    return ALLOWED_CAMERA_MOVES[index % len(ALLOWED_CAMERA_MOVES)]


def normalize_prop_kind(raw: Any) -> str:
    cleaned = re.sub(r"[\s-]+", "_", str(raw or "").strip().lower()).strip("_")
    if cleaned in ALLOWED_PROP_KINDS:
        return cleaned
    return ""


def infer_shot_framing(
    raw_framing: Any,
    narration: str,
    onscreen_label: str = "",
    is_human: bool = False,
) -> str:
    """Resolve every beat to `split_scale`, `wide_earth`, or `medium_subject`.

    - `split_scale`: narration mentions planetary scale (Earth/globe/horizon) AND
      human-scale experience (people/rooms/cities/streets/you).
    - `wide_earth`: planetary/orbital establishing beat with no close human subject.
    - `medium_subject`: tight character/object reaction shot.
    """
    cleaned = re.sub(r"[\s-]+", "_", str(raw_framing or "").strip().lower()).strip("_")
    text = f"{onscreen_label} {narration}".lower()
    has_earth = any(re.search(rf"\b{re.escape(term)}\b", text) for term in _EARTH_SCALE_TERMS)
    has_human = is_human or any(re.search(rf"\b{re.escape(term)}\b", text) for term in _HUMAN_EXPERIENCE_TERMS)

    if cleaned in ALLOWED_SHOT_FRAMINGS:
        # Enforce dual-layer scale rule when a planetary beat also describes human impact
        if cleaned == "wide_earth" and has_human:
            return "split_scale"
        if cleaned == "medium_subject" and has_earth and has_human:
            return "split_scale"
        return cleaned

    if has_earth and has_human:
        return "split_scale"
    if has_earth:
        return "wide_earth"
    return "medium_subject"


def build_visual_layer_spec(
    shot_framing: str,
    narration: str,
    layout: str,
    camera_move: str,
    prop_kind: str = "",
    raw_hud_overlay: Any = "",
    raw_backdrop: Any = "",
    raw_foreground: Any = "",
) -> dict[str, Any]:
    """Lock each beat's narration + shot_framing to explicit compositor layers.

    Procedural glTF props are strictly disallowed on `split_scale` and `wide_earth`
    beats unless the beat explicitly requests a named HUD/diagram overlay.
    """
    text = narration.lower()
    hud_clean = re.sub(r"[\s-]+", "_", str(raw_hud_overlay or "").strip().lower()).strip("_")
    if hud_clean not in ALLOWED_HUD_OVERLAYS:
        if layout == "meter_stat":
            hud_clean = "meter_gauge"
        elif layout == "diagram_callout":
            hud_clean = "diagram_callout"
        elif shot_framing == "split_scale" and any(w in text for w in ("orbit", "spin", "rotation", "equator", "mph", "km/h")):
            hud_clean = "globe_inset"
        else:
            hud_clean = ""

    explicit_hud_gltf = bool(
        hud_clean in ("meter_gauge", "diagram_callout", "ring_pulse")
        and prop_kind in ALLOWED_EXPLICIT_HUD_PROPS
    )

    if shot_framing == "split_scale":
        backdrop = str(raw_backdrop or "").strip() or "curved_earth_horizon"
        if any(w in text for w in ("city", "cities", "street", "building", "tower", "bridge", "car")):
            fg_default = "city_silhouette_experiencing_force"
        elif any(w in text for w in ("room", "house", "home", "wall", "window", "coffee", "chair", "bed")):
            fg_default = "room_interior_experiencing_force"
        else:
            fg_default = "human_silhouette_experiencing_force"
        foreground = str(raw_foreground or "").strip() or fg_default
        locked_cam = camera_move if camera_move in ("shake", "dolly_in", "pan") else "shake"
        allow_gltf = explicit_hud_gltf
    elif shot_framing == "wide_earth":
        backdrop = str(raw_backdrop or "").strip() or "orbital_earth_backdrop"
        foreground = str(raw_foreground or "").strip() or "none"
        locked_cam = "float" if camera_move not in ("dolly_in", "pan") else camera_move
        allow_gltf = explicit_hud_gltf
    else:
        backdrop = str(raw_backdrop or "").strip() or "mood_gradient_stage"
        foreground = str(raw_foreground or "").strip() or "subject_reaction_card"
        locked_cam = camera_move
        allow_gltf = True if (prop_kind and hud_clean in ("", "meter_gauge", "diagram_callout", "ring_pulse")) else False

    return {
        "shot_framing": shot_framing,
        "backdrop_layer": backdrop,
        "foreground_layer": foreground,
        "camera_move": locked_cam,
        "hud_overlay": hud_clean,
        "allow_procedural_gltf": allow_gltf,
    }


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


def normalize_layout(
    raw: Any,
    narration: str,
    onscreen_label: str,
    index: int,
    prev_layout: str = "",
) -> str:
    cleaned = re.sub(r"[\s-]+", "_", str(raw or "").strip().lower())
    if cleaned in ALLOWED_LAYOUTS:
        return cleaned
    if any(k in cleaned for k in ("split", "compare", "vs", "before")):
        return "split_compare"
    if any(k in cleaned for k in ("meter", "stat", "gauge", "count", "bar", "number")):
        return "meter_stat"
    if any(k in cleaned for k in ("diagram", "callout", "arrow", "ring", "explain")):
        return "diagram_callout"
    if any(k in cleaned for k in ("hero", "motion", "zoom", "action")):
        return "hero_motion"

    text = f"{onscreen_label} {narration}".lower()
    if re.search(r"\b\d[\d,]*(?:\.\d+)?\s*(?:%|mph|km/h|km|mi|sec|seconds?|ms|x|yrs?|years?|hrs?|hours?|min)?", text):
        candidate = "meter_stat"
    elif any(w in text for w in (" vs ", "versus", "before", "after", "instead", "while ", "difference", "faster than", "slower than")):
        candidate = "split_compare"
    elif any(w in text for w in ("because", "causes", "triggers", "forces", "inside", "mechanism", "pulls", "pushes", "turns into")):
        candidate = "diagram_callout"
    else:
        candidate = ALLOWED_LAYOUTS[index % len(ALLOWED_LAYOUTS)]

    if candidate == prev_layout:
        candidate = ALLOWED_LAYOUTS[(ALLOWED_LAYOUTS.index(candidate) + 1) % len(ALLOWED_LAYOUTS)]
    return candidate


def extract_scene_data(
    raw_data: Any,
    layout: str,
    narration: str,
    onscreen_label: str,
) -> dict[str, Any]:
    data: dict[str, Any] = dict(raw_data) if isinstance(raw_data, dict) else {}
    if layout == "meter_stat":
        if not isinstance(data.get("stat_value"), (int, float)):
            m = re.search(
                r"([$€£]?)(\d[\d,]*(?:\.\d+)?)\s*(%|mph|km/h|km|mi|m|s|sec|seconds?|ms|x|yrs?|years?|hrs?|hours?|min|k|b)?",
                f"{onscreen_label} {narration}",
                flags=re.IGNORECASE,
            )
            if m:
                try:
                    val = float(m.group(2).replace(",", ""))
                    data["stat_value"] = int(val) if val.is_integer() else round(val, 2)
                    if m.group(1):
                        data.setdefault("stat_prefix", m.group(1))
                    if m.group(3):
                        data.setdefault("stat_unit", m.group(3).upper())
                except ValueError:
                    pass
    elif layout == "split_compare":
        data.setdefault("compare_left_label", "BEFORE")
        data.setdefault("compare_left_value", "NORMAL")
        data.setdefault("compare_right_label", "AFTER")
        data.setdefault("compare_right_value", onscreen_label or "SHIFT")
    elif layout == "diagram_callout":
        data.setdefault("callout_subtext", "CAUSE → EFFECT")
    return data


def clean_onscreen_label(raw: Any) -> str:
    text = re.sub(r"\s+", " ", str(raw or "").strip())
    if not text:
        return ""
    words = text.split()
    return " ".join(words[:4]).upper()


ALLOWED_MOODS: tuple[str, ...] = ("mysterious", "solemn", "eerie_arctic", "tense_disaster")


def infer_music_mood(topic: str, title: str, raw_mood: str = "") -> str:
    slug = re.sub(r"[\s-]+", "_", str(raw_mood or "").strip().lower()).strip("_")
    if slug in ALLOWED_MOODS:
        return slug
    text = f"{slug} {topic} {title}".lower()
    if any(w in text for w in ("arctic", "antarctica", "glacier", "ice", "polar", "snow", "frozen", "himalaya")):
        return "eerie_arctic"
    if any(w in text for w in ("danger", "dead", "collapse", "disaster", "eruption", "toxic", "warning", "tense")):
        return "tense_disaster"
    if any(w in text for w in ("history", "ancient", "lost", "quiet", "solemn", "ruin", "tragedy", "forgotten")):
        return "solemn"
    return "mysterious"


def build_system_instruction(motif_ids: list[str], model_ids: list[str] | None = None) -> str:
    motif_list = ", ".join(motif_ids)
    model_line = (
        f"   - Optional `model_id` strictly from local 3D manifest: [{', '.join(model_ids)}] (or empty string \"\" if none fits)."
        if model_ids
        else '   - Leave `model_id` as "" (no local .glb models registered yet; 2D layered scene templates render cleanly).'
    )
    return f"""You are the Head Scriptwriter and Visual Director for an atmospheric mystery documentary channel writing a tight 45-60 second vertical Short.

STRICT RULES:
1. Tone & Voiceover:
   - Solemn, curious, calm, and suspenseful—like a late-night BBC/National Geographic mystery documentary. Never loud, hypey, or clickbaity.
   - Written for deep, slow narration (edge-tts `en-US-ChristopherNeural` at -10% rate, -6Hz pitch): short, punchy spoken sentences with natural rhythm.
   - Open immediately with an atmospheric cold-open hook ("If you...", concrete anomaly, or quiet disaster stakes).
   - BANNED openers: "Hey guys", "Welcome back", "In this video", "Today we will", "Have you ever wondered".
2. Conversational, Anti-AI Voice:
   - Write short, punchy spoken lines: 8-15 words per beat (3-6 seconds each).
   - Use concrete numbers, physical mechanisms, and crisp cause->effect escalation.
   - BANNED filler words: "basically", "delve", "fascinating", "tapestry", "nestled", "testament", "it is important to note".
3. Tight Structure (14-20 beats, 60-90 seconds total):
   - Every beat escalates the thought experiment or reveals the next domino.
   - End with a crisp `payoff_callback` beat that ties straight back to the opening hook's image or question.
4. Visual Mapping (NO stock video queries, NO external video APIs):
   - Choose `motif_id` strictly from this local library: [{motif_list}]
{model_line}
   - Keep `onscreen_label` optional, 2-4 crisp words (stats, numbers, key terms) — leave empty on roughly half the beats so visuals breathe.
   - `layout` must be one of: "hero_motion", "split_compare", "meter_stat", "diagram_callout" (vary across consecutive beats).
   - `shot_framing` (REQUIRED on every beat) must be one of:
     * "split_scale": Dual-layer composition showing the curved Earth/horizon/globe in the background or inset AND a foreground subject/room/city silhouette experiencing the physical force (MANDATORY whenever narration mentions Earth/planet + people/rooms/cities/you).
     * "wide_earth": Planetary/orbital establishing shot (curated/generated backdrop + subtle camera drift; NO random procedural 3D props).
     * "medium_subject": Tight character/object reaction shot with consistent lighting and mood.
   - Explicit layer fields (locked to `shot_framing`):
     * `backdrop_layer`: "curved_earth_horizon" | "orbital_earth_backdrop" | "mood_gradient_stage"
     * `foreground_layer`: "human_silhouette_experiencing_force" | "room_interior_experiencing_force" | "city_silhouette_experiencing_force" | "none" | "subject_reaction_card"
     * `hud_overlay`: "" | "globe_inset" | "meter_gauge" | "diagram_callout" | "ring_pulse"
   - `camera_move` must be one of: "dolly_in", "pan", "shake", "float".
   - Optional `prop_kind` for explicitly named HUD/diagram overlays ONLY: one of ["globe", "ring", "gauge", "cutaway", "terrain", "tower", "diagram_cube"] or "" (NEVER assign generic glTF props on "split_scale" or "wide_earth" beats, and NEVER ask for procedural human anatomy).
   - Optional `is_human`: true if the beat's main subject is a human/character (pipeline checks ./assets/rigs/ or falls back to a clean 2D silhouette scene); otherwise false.
   - Provide optional `scene_data`:
     - For `meter_stat`: {{"stat_value": 1000, "stat_unit": "MPH"}}
     - For `split_compare`: {{"compare_left_label": "BEFORE", "compare_left_value": "STILL", "compare_right_label": "AFTER", "compare_right_value": "1,000 MPH"}}
     - For `diagram_callout`: {{"callout_subtext": "CAUSE -> EFFECT"}}
   - `transition` must be one of: "pop_in", "zoom_in", "slide_up", "morph", "hard_cut".
   - Tag the Short and every beat with `mood` from: ["mysterious", "solemn", "eerie_arctic", "tense_disaster"].
   - Set `visual_source` to `"stock"` (include 3 literal `stock_queries`, `must_include_any`, `reject_if_any`, empty `ai_prompt`) or `"ai"` (max 3-5 unfilmable moments per Short, with photorealistic `ai_prompt`).
   - `sfx_tag` must be one of: "chapter_boom", "whoosh", "pop", "impact", "tick", "chime", "none".
5. Title Constraint:
   - Calm, high-curiosity YouTube Shorts title, 60 characters or fewer (no hashtags inside title).

Output valid JSON ONLY (no markdown fences, no commentary) with this exact structure:
{{
  "title": "Short Calm Mystery Title",
  "mood": "mysterious",
  "hook": "Opening first-sentence hook verbatim.",
  "payoff_callback": "Final punchy sentence tying straight back to the hook.",
  "youtube_description": "1-2 sentence curiosity summary with #Shorts and 2 topic hashtags.",
  "tags": ["shorts", "mystery", "documentary"],
  "beats": [
    {{
      "narration": "If Earth stopped spinning for one second, you would fly sideways across the room.",
      "shot_framing": "split_scale",
      "backdrop_layer": "curved_earth_horizon",
      "foreground_layer": "room_interior_experiencing_force",
      "hud_overlay": "globe_inset",
      "visual_source": "ai",
      "stock_queries": [],
      "must_include_any": [],
      "reject_if_any": [],
      "ai_prompt": "Curved sunlit Earth horizon seen through dark window behind a room jolting sideways, dramatic cinematic lighting, vertical 9:16, no text",
      "model_id": "",
      "prop_kind": "",
      "is_human": true,
      "motif_id": "earth",
      "layout": "hero_motion",
      "camera_move": "shake",
      "onscreen_label": "1,000 MPH",
      "scene_data": {{}},
      "transition": "zoom_in",
      "sfx_tag": "chapter_boom",
      "mood": "tense_disaster"
    }}
  ]
}}"""


def normalize_short_script(
    raw: dict[str, Any],
    topic: str,
    manifest: dict[str, Any],
    models_manifest: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    title = scrub_banned_fillers(str(raw.get("title") or topic or "Explainer Short").strip())
    title = re.sub(r"\s*#\S+", "", title).strip()[:65] or "Explainer Short"
    m_list = models_manifest if models_manifest is not None else []

    raw_beats = [b for b in (raw.get("beats") or []) if isinstance(b, dict)]
    beats: list[dict[str, Any]] = []
    prev_layout = ""
    for idx, b in enumerate(raw_beats):
        narration = scrub_banned_fillers(str(b.get("narration") or "").strip())
        if idx == 0:
            narration = strip_banned_intro(narration)
        if not narration:
            continue
        label = clean_onscreen_label(b.get("onscreen_label"))
        motif_id = resolve_motif_id(str(b.get("motif_id") or ""), narration, label, manifest)
        model_id = validate_model_id(str(b.get("model_id") or ""), m_list)
        prop_kind = normalize_prop_kind(b.get("prop_kind"))
        is_human = bool(b.get("is_human") is True)
        layout = normalize_layout(b.get("layout"), narration, label, idx, prev_layout=prev_layout)
        prev_layout = layout
        raw_camera_move = normalize_camera_move(b.get("camera_move"), layout, idx)
        shot_framing = infer_shot_framing(b.get("shot_framing"), narration, onscreen_label=label, is_human=is_human)
        layer_spec = build_visual_layer_spec(
            shot_framing=shot_framing,
            narration=narration,
            layout=layout,
            camera_move=raw_camera_move,
            prop_kind=prop_kind,
            raw_hud_overlay=b.get("hud_overlay"),
            raw_backdrop=b.get("backdrop_layer"),
            raw_foreground=b.get("foreground_layer"),
        )
        camera_move = layer_spec["camera_move"]
        # Suppress non-HUD procedural prop hints on scale/orbital framing beats
        effective_prop_kind = prop_kind if layer_spec["allow_procedural_gltf"] else ""
        scene_data = extract_scene_data(b.get("scene_data"), layout, narration, label)
        transition = normalize_transition(b.get("transition"), idx)
        sfx_tag = "chapter_boom" if str(b.get("sfx_tag") or "").strip().lower() == "chapter_boom" else normalize_sfx(b.get("sfx_tag"), transition)
        raw_vs = str(b.get("visual_source") or "stock").strip().lower()
        ai_prompt = scrub_banned_fillers(str(b.get("ai_prompt") or "").strip())[:420]
        visual_source = "ai" if (raw_vs == "ai" and ai_prompt) else "stock"
        stock_qs = [str(x).strip() for x in (b.get("stock_queries") or []) if str(x).strip()][:3] if visual_source == "stock" else []
        must_any = [str(x).strip().lower() for x in (b.get("must_include_any") or []) if str(x).strip()][:8] if visual_source == "stock" else []
        reject_any = [str(x).strip().lower() for x in (b.get("reject_if_any") or []) if str(x).strip()][:12] if visual_source == "stock" else []
        beat_mood = infer_music_mood(topic, narration, str(b.get("mood") or raw.get("mood") or ""))
        beats.append({
            "beat_number": len(beats) + 1,
            "narration": narration,
            "shot_framing": layer_spec["shot_framing"],
            "backdrop_layer": layer_spec["backdrop_layer"],
            "foreground_layer": layer_spec["foreground_layer"],
            "hud_overlay": layer_spec["hud_overlay"],
            "allow_procedural_gltf": layer_spec["allow_procedural_gltf"],
            "visual_source": visual_source,
            "stock_queries": stock_qs,
            "must_include_any": must_any,
            "reject_if_any": reject_any,
            "ai_prompt": ai_prompt if visual_source == "ai" else "",
            "mood": beat_mood,
            "model_id": model_id,
            "prop_kind": effective_prop_kind,
            "is_human": is_human,
            "motif_id": motif_id,
            "layout": layout,
            "camera_move": camera_move,
            "scene_data": scene_data,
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

    primary_mood = infer_music_mood(topic, title, str(raw.get("mood") or raw.get("music_mood") or ""))
    return {
        "format": "short",
        "title": title,
        "mood": primary_mood,
        "hook": hook,
        "payoff_callback": payoff,
        "music_mood": primary_mood,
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
    models_manifest_path: Path | None = None,
    model: str = PRIMARY_MODEL,
    past_titles: list[str] | None = None,
) -> dict[str, Any]:
    load_dotenv()
    manifest = load_motif_manifest(manifest_path)
    models_manifest = load_models_manifest(models_manifest_path) if models_manifest_path else []
    motif_ids = [str(m["id"]) for m in (manifest.get("motifs") or []) if isinstance(m, dict) and m.get("id")]
    model_ids = [str(m.get("file") or m.get("id")) for m in models_manifest]
    system_instruction = build_system_instruction(motif_ids, model_ids=model_ids)
    titles = past_titles or []
    past_list = "\n".join(f"{i}. {t}" for i, t in enumerate(titles[-30:], start=1)) if titles else "None yet."

    prompt = (
        f"Topic / Thought Experiment: {topic}\n"
        "Target duration: 65-85 seconds (15-18 crisp beats, ~170-210 spoken words total).\n"
        "Open with an immediate second-person thought experiment or cause-and-effect hook.\n"
        "Every beat is 8-15 punchy spoken words mapped to layout, camera_move, motif_id, and optional manifest model_id.\n"
        "Include a payoff_callback beat at the end that loops straight back to the opening hook.\n"
        f"Avoid overlapping these published titles:\n{past_list}\n"
        "Return ONLY the valid JSON object."
    )
    raw_text = _call_gemini_short(prompt, system_instruction, primary_model=model)
    parsed = json.loads(strip_json_fences(raw_text))
    if not isinstance(parsed, dict):
        raise ValueError("Gemini Short script output must be a JSON object.")
    return normalize_short_script(parsed, topic=topic, manifest=manifest, models_manifest=models_manifest)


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
    parser.add_argument("--models-manifest", default="assets/models/manifest.json", help="Path to local 3D models manifest JSON")
    parser.add_argument("--past-titles-file", default="data/published_titles.json", help="Published titles history JSON")
    parser.add_argument("--out", default="output/short_1/script.json", help="Output script JSON path")
    parser.add_argument("--model", default=PRIMARY_MODEL, help=f"Gemini model (default: {PRIMARY_MODEL})")
    args = parser.parse_args()

    history_path = Path(args.past_titles_file)
    past_titles = load_past_titles(history_path)
    script = generate_short_script(
        topic=args.topic.strip(),
        manifest_path=Path(args.manifest),
        models_manifest_path=Path(args.models_manifest),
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
