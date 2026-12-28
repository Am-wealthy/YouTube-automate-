#!/usr/bin/env python3
"""
Shared anti-template creative variety engine for BOTH YouTube Shorts (9:16)
and Long-Form Documentaries (16:9).

Ensures no two uploaded videos share an identical visual template, thumbnail layout,
voice, script hook structure, color grade, transition style, or description copy.

Works seamlessly in both stateful runs (persisting recent picks to `data/recent_styles.json`)
and stateless CI runners (rotating deterministically by UTC date + upload slot + title hash).
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
RECENT_STYLES_FILE = ROOT_DIR / "data" / "recent_styles.json"
MAX_HISTORY = 6
WAT_TZ = timezone(timedelta(hours=1), name="WAT")

# ---------------------------------------------------------------------------
# Voice rotation pools (Edge-TTS multilingual storytelling & fast-fact voices)
# ---------------------------------------------------------------------------
DEFAULT_TTS_RATE = "+12%"

SHORT_VOICES: tuple[tuple[str, str, str], ...] = (
    ("en-US-AndrewMultilingualNeural", "+12%", "0Hz"),
    ("en-US-BrianMultilingualNeural", "+12%", "-1Hz"),
    ("en-US-ChristopherNeural", "+12%", "-2Hz"),
    ("en-GB-RyanNeural", "+12%", "-1Hz"),
    ("en-US-AndrewNeural", "+12%", "0Hz"),
    ("en-US-BrianNeural", "+12%", "-1Hz"),
)

LONG_VOICES: tuple[tuple[str, str, str], ...] = (
    ("en-US-AndrewMultilingualNeural", "+12%", "-1Hz"),
    ("en-US-BrianMultilingualNeural", "+12%", "-2Hz"),
    ("en-US-ChristopherNeural", "+12%", "-3Hz"),
    ("en-GB-RyanNeural", "+12%", "-2Hz"),
    ("en-US-AndrewNeural", "+12%", "-1Hz"),
    ("en-US-BrianNeural", "+12%", "-2Hz"),
)

# ---------------------------------------------------------------------------
# 6 Distinct Narrative Hook / Story Structures (injected into Gemini prompts)
# ---------------------------------------------------------------------------
SHORT_STORY_ANGLES: tuple[dict[str, str], ...] = (
    {
        "id": "mystery_first",
        "label": "Mystery-First Question",
        "instruction": "Open Beat 1 with a sharp, impossible-sounding question about the anomaly, then uncover clues step by step until Beat 6 answers it with a twist.",
    },
    {
        "id": "paradox_hook",
        "label": "Counter-Intuitive Paradox",
        "instruction": "Open Beat 1 by stating a shocking contradiction that breaks common sense, then prove how nature/science/history actually makes it happen.",
    },
    {
        "id": "in_the_moment",
        "label": "In-The-Moment Scene",
        "instruction": "Open Beat 1 right inside the most dramatic second of the event (present tense, sensory detail), then pull back to explain why it happened.",
    },
    {
        "id": "hidden_scale",
        "label": "Extreme Scale Comparison",
        "instruction": "Open Beat 1 with a mind-bending size, speed, depth, or time comparison to something familiar, escalating bigger each beat.",
    },
    {
        "id": "myth_vs_fact",
        "label": "Common Myth Flip",
        "instruction": "Open Beat 1 by calling out what almost everyone gets wrong about this topic, then systematically reveal the stranger real truth.",
    },
    {
        "id": "countdown_twist",
        "label": "Three-Layer Escalation",
        "instruction": "Structure the beats like peeling back layers — surface detail first, weirder hidden layer in the middle, and the jaw-dropping final layer at Beat 6.",
    },
)

LONG_STORY_ANGLES: tuple[dict[str, str], ...] = (
    {
        "id": "expedition_arc",
        "label": "Expedition & Discovery Arc",
        "instruction": "Frame the documentary like an escalating expedition: move from reachable outer phenomena toward the most remote, extreme, least-understood entry last.",
    },
    {
        "id": "forensic_mystery",
        "label": "Forensic Mystery Arc",
        "instruction": "Frame each entry as a real scientific or historical case file: open with the puzzle/evidence, walk through competing theories, and close with what remains unexplained.",
    },
    {
        "id": "human_limit",
        "label": "Edge of Survival Arc",
        "instruction": "Contrast extreme natural forces against human ingenuity or endurance, highlighting the exact physical threshold that makes each place or event astonishing.",
    },
    {
        "id": "deep_time",
        "label": "Deep-Time Transformation Arc",
        "instruction": "Emphasize how ancient geological, cosmic, or historical events created what we see today — weaving brief 'before vs now' turns into every chapter.",
    },
    {
        "id": "signal_anomaly",
        "label": "Unexpected Signal Arc",
        "instruction": "Lead each chapter with a strange measurement, eyewitness report, or anomaly scientists initially couldn't explain before unpacking the real mechanism.",
    },
)

# ---------------------------------------------------------------------------
# 6 Distinct Short Visual Themes (consumed by remotion/src/BlokwiseShort.tsx)
# ---------------------------------------------------------------------------
SHORT_VISUAL_THEMES: tuple[dict[str, Any], ...] = (
    {
        "id": "amber_pulse",
        "accentColor": "#facc15",
        "accentTextColor": "#0f172a",
        "surfaceColor": "rgba(15, 23, 42, 0.88)",
        "bgColor": "#0b1220",
        "hudLayout": "dual_pill",
        "progressStyle": "segmented",
        "captionStyle": "karaoke_pop",
        "captionBottom": 360,
        "captionFontSize": 66,
        "captionUppercase": True,
        "stampAngleDeg": -9,
        "stampSide": "right",
        "scrimTint": "0, 0, 0",
        "calloutColor": "#ef4444",
        "motionMode": "zoom_alt",
    },
    {
        "id": "cyan_atlas",
        "accentColor": "#22d3ee",
        "accentTextColor": "#06202b",
        "surfaceColor": "rgba(6, 24, 34, 0.86)",
        "bgColor": "#04121b",
        "hudLayout": "editorial_bar",
        "progressStyle": "thin_line",
        "captionStyle": "boxed_active",
        "captionBottom": 420,
        "captionFontSize": 62,
        "captionUppercase": True,
        "stampAngleDeg": 6,
        "stampSide": "right",
        "scrimTint": "2, 12, 20",
        "calloutColor": "#38bdf8",
        "motionMode": "pan_drift",
    },
    {
        "id": "coral_kinetic",
        "accentColor": "#fb7185",
        "accentTextColor": "#1f0810",
        "surfaceColor": "rgba(28, 12, 18, 0.86)",
        "bgColor": "#14080d",
        "hudLayout": "underline_header",
        "progressStyle": "dots",
        "captionStyle": "clean_glow",
        "captionBottom": 500,
        "captionFontSize": 64,
        "captionUppercase": False,
        "stampAngleDeg": -5,
        "stampSide": "left",
        "scrimTint": "16, 4, 8",
        "calloutColor": "#fb7185",
        "motionMode": "zoom_push",
    },
    {
        "id": "emerald_wild",
        "accentColor": "#34d399",
        "accentTextColor": "#042116",
        "surfaceColor": "rgba(6, 28, 20, 0.86)",
        "bgColor": "#04140e",
        "hudLayout": "minimal_tag",
        "progressStyle": "segmented",
        "captionStyle": "pill_highlight",
        "captionBottom": 385,
        "captionFontSize": 62,
        "captionUppercase": True,
        "stampAngleDeg": 8,
        "stampSide": "left",
        "scrimTint": "2, 14, 10",
        "calloutColor": "#facc15",
        "motionMode": "pan_drift",
    },
    {
        "id": "violet_cosmos",
        "accentColor": "#a78bfa",
        "accentTextColor": "#140a2e",
        "surfaceColor": "rgba(18, 12, 36, 0.88)",
        "bgColor": "#090616",
        "hudLayout": "corner_badge",
        "progressStyle": "thin_line",
        "captionStyle": "karaoke_pop",
        "captionBottom": 345,
        "captionFontSize": 64,
        "captionUppercase": True,
        "stampAngleDeg": -11,
        "stampSide": "right",
        "scrimTint": "8, 5, 22",
        "calloutColor": "#c084fc",
        "motionMode": "zoom_alt",
    },
    {
        "id": "crimson_dossier",
        "accentColor": "#f97316",
        "accentTextColor": "#1c0a02",
        "surfaceColor": "rgba(24, 14, 10, 0.88)",
        "bgColor": "#100805",
        "hudLayout": "bracket_header",
        "progressStyle": "dots",
        "captionStyle": "boxed_active",
        "captionBottom": 455,
        "captionFontSize": 60,
        "captionUppercase": False,
        "stampAngleDeg": 4,
        "stampSide": "right",
        "scrimTint": "14, 6, 4",
        "calloutColor": "#f97316",
        "motionMode": "zoom_push",
    },
)

# ---------------------------------------------------------------------------
# 5 Distinct Long-Form Visual Styles (FFmpeg color grade, transitions, HUD)
# ---------------------------------------------------------------------------
LONG_VISUAL_THEMES: tuple[dict[str, Any], ...] = (
    {
        "id": "classic_cinema",
        "accentHex": "0xD4AF37",
        "panelBgHex": "0x080D18",
        "lowerThirdAlign": "bottom_left",
        "intraXfade": "fade",
        "intraXfadeSec": 0.45,
        "chapterXfade": "fadeblack",
        "chapterXfadeSec": 0.80,
        "colorGradeFilter": (
            "curves=r='0/0.02 0.25/0.20 0.50/0.50 0.78/0.82 1/0.97':"
            "g='0/0.025 0.25/0.215 0.50/0.50 0.78/0.81 1/0.965':"
            "b='0/0.04 0.25/0.24 0.50/0.50 0.78/0.78 1/0.94',"
            "eq=contrast=1.02:gamma=0.985:saturation=0.86"
        ),
        "enableHalation": True,
        "enableProgressBar": True,
    },
    {
        "id": "nordic_slate",
        "accentHex": "0x38BDF8",
        "panelBgHex": "0x06131F",
        "lowerThirdAlign": "top_left",
        "intraXfade": "dissolve",
        "intraXfadeSec": 0.42,
        "chapterXfade": "fadeblack",
        "chapterXfadeSec": 0.72,
        "colorGradeFilter": (
            "curves=r='0/0.015 0.25/0.20 0.50/0.49 0.78/0.78 1/0.95':"
            "g='0/0.02 0.25/0.22 0.50/0.51 0.78/0.80 1/0.97':"
            "b='0/0.045 0.25/0.26 0.50/0.53 0.78/0.83 1/0.99',"
            "eq=contrast=1.04:gamma=0.99:saturation=0.90"
        ),
        "enableHalation": False,
        "enableProgressBar": True,
    },
    {
        "id": "vivid_natgeo",
        "accentHex": "0x34D399",
        "panelBgHex": "0x051912",
        "lowerThirdAlign": "bottom_center",
        "intraXfade": "smoothleft",
        "intraXfadeSec": 0.40,
        "chapterXfade": "fade",
        "chapterXfadeSec": 0.70,
        "colorGradeFilter": "eq=contrast=1.06:gamma=1.00:saturation=1.08:brightness=0.01",
        "enableHalation": False,
        "enableProgressBar": True,
    },
    {
        "id": "warm_archive",
        "accentHex": "0xFB923C",
        "panelBgHex": "0x180E08",
        "lowerThirdAlign": "bottom_left",
        "intraXfade": "fade",
        "intraXfadeSec": 0.48,
        "chapterXfade": "fadeblack",
        "chapterXfadeSec": 0.85,
        "colorGradeFilter": (
            "curves=r='0/0.025 0.25/0.23 0.50/0.52 0.78/0.84 1/0.98':"
            "g='0/0.02 0.25/0.21 0.50/0.50 0.78/0.81 1/0.96':"
            "b='0/0.02 0.25/0.19 0.50/0.46 0.78/0.75 1/0.92',"
            "eq=contrast=1.03:gamma=0.98:saturation=0.94"
        ),
        "enableHalation": True,
        "enableProgressBar": False,
    },
    {
        "id": "deep_cosmos",
        "accentHex": "0xA78BFA",
        "panelBgHex": "0x0B081B",
        "lowerThirdAlign": "top_left",
        "intraXfade": "wipeleft",
        "intraXfadeSec": 0.38,
        "chapterXfade": "dissolve",
        "chapterXfadeSec": 0.75,
        "colorGradeFilter": (
            "curves=r='0/0.015 0.25/0.21 0.50/0.50 0.78/0.80 1/0.97':"
            "g='0/0.015 0.25/0.20 0.50/0.49 0.78/0.79 1/0.96':"
            "b='0/0.04 0.25/0.25 0.50/0.52 0.78/0.84 1/1.00',"
            "eq=contrast=1.07:gamma=0.975:saturation=1.02"
        ),
        "enableHalation": True,
        "enableProgressBar": True,
    },
)

# ---------------------------------------------------------------------------
# 6 Distinct Thumbnail Layouts & Color Palettes
# ---------------------------------------------------------------------------
THUMB_VARIANTS: tuple[dict[str, Any], ...] = (
    {
        "id": "crimson_gold",
        "badgeBg": (220, 38, 38, 245),
        "badgeFg": (255, 255, 255, 255),
        "badgeHex": "#dc2626",
        "linePrimary": (255, 255, 255, 255),
        "lineAccent": (250, 204, 21, 255),
        "accentHex": "#facc15",
        "layoutLong": "left_scrim",
        "layoutShort": "bottom_band",
        "accentBar": True,
    },
    {
        "id": "cyan_ice",
        "badgeBg": (8, 145, 178, 245),
        "badgeFg": (255, 255, 255, 255),
        "badgeHex": "#0891b2",
        "linePrimary": (255, 255, 255, 255),
        "lineAccent": (103, 232, 249, 255),
        "accentHex": "#67e8f9",
        "layoutLong": "right_scrim",
        "layoutShort": "top_hero",
        "accentBar": True,
    },
    {
        "id": "emerald_amber",
        "badgeBg": (5, 150, 105, 245),
        "badgeFg": (255, 255, 255, 255),
        "badgeHex": "#059669",
        "linePrimary": (248, 250, 252, 255),
        "lineAccent": (251, 191, 36, 255),
        "accentHex": "#fbbf24",
        "layoutLong": "bottom_cinematic",
        "layoutShort": "center_punch",
        "accentBar": False,
    },
    {
        "id": "orange_bold",
        "badgeBg": (234, 88, 12, 245),
        "badgeFg": (255, 255, 255, 255),
        "badgeHex": "#ea580c",
        "linePrimary": (255, 247, 237, 255),
        "lineAccent": (253, 224, 71, 255),
        "accentHex": "#fde047",
        "layoutLong": "left_scrim",
        "layoutShort": "top_hero",
        "accentBar": True,
    },
    {
        "id": "violet_pulse",
        "badgeBg": (124, 58, 237, 245),
        "badgeFg": (255, 255, 255, 255),
        "badgeHex": "#7c3aed",
        "linePrimary": (255, 255, 255, 255),
        "lineAccent": (196, 181, 253, 255),
        "accentHex": "#c4b5fd",
        "layoutLong": "right_scrim",
        "layoutShort": "bottom_band",
        "accentBar": False,
    },
    {
        "id": "gold_obsidian",
        "badgeBg": (250, 204, 21, 248),
        "badgeFg": (15, 23, 42, 255),
        "badgeHex": "#facc15",
        "linePrimary": (255, 255, 255, 255),
        "lineAccent": (251, 113, 133, 255),
        "accentHex": "#fb7185",
        "layoutLong": "bottom_cinematic",
        "layoutShort": "center_punch",
        "accentBar": True,
    },
)

TOPIC_KICKER_MAP: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("animal", "wildlife", "octopus", "whale", "shark", "bird", "ant", "creature", "predator", "species", "tardigrade", "insect"),
     ("WILD NATURE", "NATURE SECRET", "LIVING WORLD", "ANIMAL FACT")),
    (("history", "ancient", "roman", "rome", "egypt", "pompeii", "empire", "ruins", "lost", "pyramid", "medieval", "war", "chernobyl"),
     ("LOST HISTORY", "ARCHIVE FILE", "UNTOLD PAST", "HIDDEN HISTORY")),
    (("ocean", "sea", "trench", "mariana", "deep", "underwater", "river", "lake", "reef", "wave", "beach"),
     ("DEEP EARTH", "OCEAN MYSTERY", "BELOW SURFACE", "UNCHARTED")),
    (("space", "planet", "earth", "mars", "jupiter", "saturn", "sun", "solar", "asteroid", "comet", "galaxy", "black hole", "star", "moon", "cosmos"),
     ("DEEP SPACE", "COSMIC FILE", "EARTH & SPACE", "BEYOND EARTH")),
    (("engineer", "dam", "bridge", "tunnel", "concrete", "drill", "tower", "machine", "build", "stone"),
     ("HOW IT WORKS", "MEGA BUILD", "REAL SCIENCE", "GENIUS DESIGN")),
    (("mystery", "unsolved", "secret", "strange", "weird", "bizarre", "vanish", "anomaly", "glow"),
     ("UNSOLVED", "TRUE MYSTERY", "CASE FILE", "HIDDEN TRUTH")),
)


def _slot_index_wat(now_utc: datetime | None = None) -> int:
    now_wat = (now_utc or datetime.now(timezone.utc)).astimezone(WAT_TZ)
    day_idx = now_wat.timetuple().tm_yday
    # 5 distinct windows across the day (covers 05, 06, 11, 13, 14 WAT cleanly)
    if now_wat.hour < 6:
        slot = 0
    elif now_wat.hour < 9:
        slot = 1
    elif now_wat.hour < 12:
        slot = 2
    elif now_wat.hour < 14:
        slot = 3
    else:
        slot = 4
    return day_idx * 5 + slot


def _load_recent(kind: str) -> list[str]:
    if not RECENT_STYLES_FILE.is_file():
        return []
    try:
        data = json.loads(RECENT_STYLES_FILE.read_text(encoding="utf-8"))
        items = data.get(kind) if isinstance(data, dict) else []
        return [str(x) for x in items if x][-MAX_HISTORY:] if isinstance(items, list) else []
    except Exception:
        return []


def _record_recent(kind: str, key: str) -> None:
    try:
        data: dict[str, list[str]] = {}
        if RECENT_STYLES_FILE.is_file():
            loaded = json.loads(RECENT_STYLES_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = {k: [str(x) for x in v][-MAX_HISTORY:] for k, v in loaded.items() if isinstance(v, list)}
        arr = data.get(kind, [])
        arr.append(key)
        data[kind] = arr[-MAX_HISTORY:]
        RECENT_STYLES_FILE.parent.mkdir(parents=True, exist_ok=True)
        RECENT_STYLES_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _pick_non_repeating(items: tuple[Any, ...], seed_int: int, recent_ids: list[str], id_fn) -> Any:
    if len(items) == 1:
        return items[0]
    n = len(items)
    # Try rotating from seed_int until finding one not in recent history
    avoid_set = set(recent_ids[-min(len(recent_ids), n - 1):])
    for offset in range(n):
        cand = items[(seed_int + offset) % n]
        if id_fn(cand) not in avoid_set:
            return cand
    return items[seed_int % n]


def pick_topic_kicker(title: str, seed_int: int, default_kicker: str = "HIDDEN TRUTH") -> str:
    lower = str(title or "").lower()
    for keywords, kickers in TOPIC_KICKER_MAP:
        if any(kw in lower for kw in keywords):
            return kickers[seed_int % len(kickers)]
    fallback_pool = ("HIDDEN TRUTH", "REAL SCIENCE", "UNTOLD STORY", "DEEP MYSTERY", "EARTH FILES", "WHAT HAPPENED")
    return fallback_pool[seed_int % len(fallback_pool)] or default_kicker


def _seed_from(title: str, kind: str, now_utc: datetime | None = None) -> int:
    slot = _slot_index_wat(now_utc)
    override = os.getenv("STYLE_SEED", "").strip()
    raw = f"{kind}|{slot}|{title}|{override}"
    h = int(hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:8], 16)
    return slot * 7 + h


def pick_short_style(title: str, now_utc: datetime | None = None, persist: bool = True) -> dict[str, Any]:
    """Select a cohesive, non-repeating creative style bundle for a YouTube Short."""
    seed = _seed_from(title, "short", now_utc)
    recent_theme = _load_recent("short_theme")
    recent_voice = _load_recent("short_voice")
    recent_angle = _load_recent("short_angle")
    recent_thumb = _load_recent("short_thumb")

    visual = _pick_non_repeating(SHORT_VISUAL_THEMES, seed, recent_theme, lambda x: x["id"])
    voice_tuple = _pick_non_repeating(SHORT_VOICES, seed + 3, recent_voice, lambda x: x[0])
    angle = _pick_non_repeating(SHORT_STORY_ANGLES, seed + 5, recent_angle, lambda x: x["id"])
    thumb = _pick_non_repeating(THUMB_VARIANTS, seed + 11, recent_thumb, lambda x: x["id"])
    kicker = pick_topic_kicker(title, seed + 13)

    if persist:
        _record_recent("short_theme", visual["id"])
        _record_recent("short_voice", voice_tuple[0])
        _record_recent("short_angle", angle["id"])
        _record_recent("short_thumb", thumb["id"])

    return {
        "id": f"{visual['id']}__{thumb['id']}__{angle['id']}",
        "visual": dict(visual),
        "voice": {"name": voice_tuple[0], "rate": voice_tuple[1], "pitch": voice_tuple[2]},
        "storyAngle": dict(angle),
        "thumbnail": {**thumb, "kicker": kicker},
        "descVariantIndex": seed,
    }


def pick_long_style(title: str, now_utc: datetime | None = None, persist: bool = True) -> dict[str, Any]:
    """Select a cohesive, non-repeating creative style bundle for a Long-Form documentary."""
    seed = _seed_from(title, "long", now_utc)
    recent_theme = _load_recent("long_theme")
    recent_voice = _load_recent("long_voice")
    recent_angle = _load_recent("long_angle")
    recent_thumb = _load_recent("long_thumb")

    visual = _pick_non_repeating(LONG_VISUAL_THEMES, seed, recent_theme, lambda x: x["id"])
    voice_tuple = _pick_non_repeating(LONG_VOICES, seed + 2, recent_voice, lambda x: x[0])
    angle = _pick_non_repeating(LONG_STORY_ANGLES, seed + 4, recent_angle, lambda x: x["id"])
    thumb = _pick_non_repeating(THUMB_VARIANTS, seed + 9, recent_thumb, lambda x: x["id"])
    kicker = pick_topic_kicker(title, seed + 7)

    if persist:
        _record_recent("long_theme", visual["id"])
        _record_recent("long_voice", voice_tuple[0])
        _record_recent("long_angle", angle["id"])
        _record_recent("long_thumb", thumb["id"])

    return {
        "id": f"{visual['id']}__{thumb['id']}__{angle['id']}",
        "visual": dict(visual),
        "voice": {"name": voice_tuple[0], "rate": voice_tuple[1], "pitch": voice_tuple[2]},
        "storyAngle": dict(angle),
        "thumbnail": {**thumb, "kicker": kicker},
        "descVariantIndex": seed,
    }
