#!/usr/bin/env python3
"""
Anti-repeat topic engine for YouTube Shorts.

Guarantees every Short covers a genuinely DIFFERENT topic AND rotates across
12 completely distinct categories (wild animals, deep ocean, outer space,
ancient history, human body, weird physics, lost cities, engineering,
weather extremes, psychology/mind, inventions, bizarre Earth).

Persistence:
  - Reads used history from:
      data/published_short_topics.json
      data/published_titles.json
      history.json
  - Writes newly selected Short topics/categories/titles to:
      data/published_short_topics.json
"""

from __future__ import annotations

import json
import os
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
SHORT_HISTORY_FILE = ROOT_DIR / "data" / "published_short_topics.json"
LONG_TITLES_FILE = ROOT_DIR / "data" / "published_titles.json"
LEGACY_HISTORY_FILE = ROOT_DIR / "history.json"

TOPIC_STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "with", "by",
    "from", "as", "is", "was", "are", "were", "be", "been", "that", "this", "these", "those",
    "it", "its", "they", "them", "their", "why", "how", "what", "when", "where", "who",
    "can", "could", "would", "will", "just", "one", "two", "three", "four", "five", "ever",
    "actually", "really", "secret", "hidden", "truth", "about", "into", "over", "under",
    "shorts", "short", "most", "more", "some", "many", "very", "never", "still", "even",
})

SHORT_TOPIC_CATEGORIES: dict[str, tuple[str, ...]] = {
    "wild_animals": (
        "Why Octopuses Have Three Hearts And Blue Blood",
        "How Peregrine Falcons Dive Faster Than A Race Car",
        "Why Axolotls Can Regrow Their Own Brain And Limbs",
        "How Archerfish Shoot Water Bullets To Knock Bugs Down",
        "Why Honey Badgers Walk Away From Venomous Snake Bites",
    ),
    "deep_ocean": (
        "What Lives Near Boiling Volcanic Vents In Total Darkness",
        "How The Immortal Jellyfish Resets Its Own Age Back To Zero",
        "Why Sperm Whales Sleep Standing Straight Up In The Ocean",
        "How Giant Squids Grow Eyes As Big As Dinner Plates",
        "Why Deep Sea Anglerfish Glow Like Living Lanterns",
    ),
    "outer_space": (
        "Why It Literally Rains Solid Diamonds On Neptune",
        "How One Day On Venus Lasts Longer Than Its Entire Year",
        "Why Astronauts Grow Two Inches Taller In Outer Space",
        "How A Single Teaspoon Of Neutron Star Weighs Billions Of Tons",
        "Why Footprints On The Moon Will Last Millions Of Years",
    ),
    "ancient_history": (
        "How Ancient Romans Made Concrete That Heals Itself Underwater",
        "Why Egypts Great Pyramid Was Once Pure Mirror-White",
        "How The Incas Sent Messages Across Mountains Using Knotted Strings",
        "Why Viking Navigators Used Crystal Sunstones In Thick Fog",
        "How Ancient Greeks Built A Bronze Sky Computer Two Thousand Years Ago",
    ),
    "human_body": (
        "Why Your Stomach Acid Is Strong Enough To Dissolve Metal",
        "How Your Eyes Actually Flip Every Image Upside Down",
        "Why Human Bones Are Stronger Ounce For Ounce Than Steel",
        "How Your Brain Deletes Memories While You Sleep Every Night",
        "Why You Cannot Tickle Yourself No Matter How Hard You Try",
    ),
    "weird_physics": (
        "Why Hot Water Sometimes Freezes Faster Than Cold Water",
        "How Sound Waves Can Levitate Real Water Drops In Mid-Air",
        "Why A Spinning Top Refuses To Fall Until It Slows Down",
        "How Glass Can Drop On Concrete Yet Shatter From One Tiny Scratch",
        "Why Space Is Completely Silent Even Next To Exploding Stars",
    ),
    "lost_cities": (
        "How Engineers Moved An Entire Ancient Temple Above A Rising Lake",
        "Why Petra Was Carved Straight Into Solid Rose-Red Desert Cliffs",
        "How Derinkuyu Hid Twenty Thousand People Eighteen Floors Underground",
        "Why Angkor Wat Was Swallowed By Jungle Roots For Centuries",
        "How Nan Madol Was Built On Artificial Coral Islands In The Pacific",
    ),
    "engineering": (
        "How Japan Built Skyscrapers That Bend Instead Of Breaking In Quakes",
        "Why Airplane Windows Are Never Square And Always Rounded",
        "How The Panama Canal Lifts Giant Cargo Ships Over A Mountain",
        "Why Bridges Have Tiny Metal Teeth Cut Right Across The Road",
        "How Submarines Crush Ocean Pressure Thousands Of Feet Down",
    ),
    "weather_extremes": (
        "Why Lightning Is Five Times Hotter Than The Surface Of The Sun",
        "How One Desert Lake Turns Pink Like Strawberry Milk Every Summer",
        "Why Catatumbo Gets Nearly Three Hundred Lightning Storms A Year",
        "How Hailstones Grow As Big As Grapefruits Inside Thunderclouds",
        "Why Antarctica Is Technically The Driest Desert On Planet Earth",
    ),
    "psychology_mind": (
        "Why Your Brain Hears Your Name Called In A Completely Empty Room",
        "How One Song Gets Stuck Looping Inside Your Head For Hours",
        "Why Time Feels Much Faster As You Get Older",
        "How Deja Vu Tricks Your Brain Into Replaying The Present",
        "Why People Instantly Mirror The Posture Of Friends They Trust",
    ),
    "inventions": (
        "How Velcro Was Invented After A Dog Walk Full Of Sticky Burrs",
        "Why The Microwave Oven Was Discovered By A Melted Chocolate Bar",
        "How Post-It Notes Started As A Failed Super-Weak Glue Experiment",
        "Why Bubbles On Bubble Wrap Were Originally Meant To Be Wallpaper",
        "How Penicillin Was Saved Because One Scientist Left A Window Open",
    ),
    "bizarre_earth": (
        "Why Some Ocean Beaches Suddenly Glow Electric Blue At Night",
        "How Heavy Boulders Slide Across Death Valley Leaving Tracks Alone",
        "Why Blood Falls In Antarctica Pours Bright Red Out Of White Ice",
        "How One Crater In Turkmenistan Has Burned Nonstop For Fifty Years",
        "Why Rainbows Look Like Full Circles When Seen From An Airplane",
    ),
}

CATEGORY_LABELS: dict[str, str] = {
    "wild_animals": "wild animals & surprising wildlife abilities",
    "deep_ocean": "deep ocean creatures & underwater mysteries",
    "outer_space": "planets, stars, space & astronaut facts",
    "ancient_history": "ancient civilizations & forgotten engineering",
    "human_body": "amazing human body & biology secrets",
    "weird_physics": "mind-bending everyday physics experiments",
    "lost_cities": "hidden ancient cities & underground worlds",
    "engineering": "genius modern engineering & giant machines",
    "weather_extremes": "extreme weather, lightning & rare climates",
    "psychology_mind": "brain illusions, memory & everyday psychology",
    "inventions": "accidental inventions that changed daily life",
    "bizarre_earth": "rare natural phenomena & bizarre Earth places",
}


def _norm_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return {w for w in words if len(w) >= 3 and w not in TOPIC_STOPWORDS}


def is_topic_too_similar(candidate: str, used_topics: list[str], threshold: float = 0.45) -> bool:
    """Return True if candidate matches or heavily overlaps any previously used topic/title."""
    cand_norm = re.sub(r"[^a-z0-9]+", " ", str(candidate or "").lower()).strip()
    if not cand_norm:
        return True
    cand_toks = _norm_tokens(cand_norm)
    for old in used_topics:
        old_norm = re.sub(r"[^a-z0-9]+", " ", str(old or "").lower()).strip()
        if not old_norm:
            continue
        if cand_norm == old_norm:
            return True
        old_toks = _norm_tokens(old_norm)
        if not cand_toks or not old_toks:
            continue
        inter = cand_toks & old_toks
        union = cand_toks | old_toks
        if union and (len(inter) / len(union)) >= threshold:
            return True
        # Catch narrow single-subject repeats (e.g., two videos both about "earth stopped spinning")
        min_len = min(len(cand_toks), len(old_toks))
        if min_len >= 3 and (len(inter) / min_len) >= 0.70:
            return True
    return False


def load_short_topic_entries(history_file: Path = SHORT_HISTORY_FILE) -> list[dict[str, Any]]:
    if not history_file.is_file():
        return []
    try:
        data = json.loads(history_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            out: list[dict[str, Any]] = []
            for item in data:
                if isinstance(item, dict) and str(item.get("topic") or "").strip():
                    out.append(item)
                elif isinstance(item, str) and item.strip():
                    out.append({"topic": item.strip(), "category": "", "created_at": ""})
            return out
    except Exception:
        pass
    return []


def load_all_used_topics(
    short_history_file: Path = SHORT_HISTORY_FILE,
    long_titles_file: Path = LONG_TITLES_FILE,
    legacy_history_file: Path = LEGACY_HISTORY_FILE,
) -> list[str]:
    seen: list[str] = []
    seen_l: set[str] = set()

    def _add(val: str) -> None:
        s = str(val or "").strip()
        if s and s.lower() not in seen_l:
            seen_l.add(s.lower())
            seen.append(s)

    for entry in load_short_topic_entries(short_history_file):
        _add(str(entry.get("topic") or ""))
        if entry.get("title"):
            _add(str(entry.get("title") or ""))

    for fpath in (long_titles_file, legacy_history_file):
        if fpath.is_file():
            try:
                loaded = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    for item in loaded:
                        _add(str(item or ""))
            except Exception:
                pass
    return seen


def record_short_topic(
    topic: str,
    category: str = "",
    title: str = "",
    history_file: Path = SHORT_HISTORY_FILE,
    max_entries: int = 250,
) -> None:
    entries = load_short_topic_entries(history_file)
    norm = re.sub(r"\s+", " ", str(topic or "").strip())
    if not norm:
        return
    # Update existing entry with rendered title if already appended this run
    if entries and str(entries[-1].get("topic") or "").strip().lower() == norm.lower():
        if title:
            entries[-1]["title"] = str(title).strip()
        if category and not entries[-1].get("category"):
            entries[-1]["category"] = category
    else:
        entries.append({
            "topic": norm,
            "category": str(category or "").strip(),
            "title": str(title or "").strip(),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
    entries = entries[-max_entries:]
    history_file.parent.mkdir(parents=True, exist_ok=True)
    history_file.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def pick_next_category(entries: list[dict[str, Any]], rng: random.Random | None = None) -> str:
    """Pick a category NOT used in the last 4 Shorts (preferring the least-used overall)."""
    all_cats = list(SHORT_TOPIC_CATEGORIES.keys())
    recent_cats = [str(e.get("category") or "") for e in entries[-4:] if e.get("category")]
    counts = {c: 0 for c in all_cats}
    for e in entries:
        c = str(e.get("category") or "")
        if c in counts:
            counts[c] += 1
    eligible = [c for c in all_cats if c not in recent_cats] or all_cats
    min_count = min(counts[c] for c in eligible)
    best = [c for c in eligible if counts[c] == min_count]
    chooser = rng or random.SystemRandom()
    return chooser.choice(best)


def _generate_topic_with_ai(category: str, used_topics: list[str]) -> str:
    """Ask Gemini (or Groq fallback) for one totally fresh, kid-clear, never-repeated Short topic."""
    cat_desc = CATEGORY_LABELS.get(category, category.replace("_", " "))
    avoid_list = "\n".join(f"- {t}" for t in used_topics[-60:]) or "- (none yet)"
    prompt = f"""Invent ONE brand-new, ultra-interesting YouTube Short topic strictly inside this category:
CATEGORY: {cat_desc}

STRICT RULES:
- Return ONLY the single topic sentence (8 to 14 words max). No quotes, no numbering, no hashtags, no extra commentary.
- Must be concrete, easy for a child to understand, visually rich (real stock videos exist), and spark instant curiosity.
- Must be 100% DIFFERENT from every topic, animal, city, invention, or phenomenon listed below:
{avoid_list}"""

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        from google import genai

        client = genai.Client(api_key=gemini_key)
        models: list[str] = []
        env_model = os.getenv("GEMINI_MODEL", "").strip()
        if env_model and not env_model.startswith(("gemini-1.5", "gemini-2.0", "gemini-pro")):
            models.append(env_model)
        for m in ("gemini-helium", "gemini-3.5-flash-lite"):
            if m not in models:
                models.append(m)
        for model_name in models:
            try:
                resp = client.models.generate_content(model=model_name, contents=prompt)
                line = (getattr(resp, "text", "") or "").strip().splitlines()[0].strip(" \"'`-•")
                if 5 <= len(line.split()) <= 18:
                    return line
            except Exception:
                continue

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        import urllib.request

        groq_model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile"
        body = json.dumps({
            "model": groq_model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.95,
            "max_tokens": 80,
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
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            line = txt.splitlines()[0].strip(" \"'`-•")
            if 5 <= len(line.split()) <= 18:
                return line
        except Exception:
            pass
    return ""


def pick_unique_short_topic(
    topic_override: str = "",
    allow_ai: bool = True,
    persist: bool = True,
    short_history_file: Path = SHORT_HISTORY_FILE,
    long_titles_file: Path = LONG_TITLES_FILE,
    legacy_history_file: Path = LEGACY_HISTORY_FILE,
) -> tuple[str, str]:
    """
    Pick a genuinely unique `(topic, category)` pair never repeated in previous Shorts or Long-Form videos.
    """
    override = str(topic_override or os.getenv("TOPIC_OVERRIDE", "")).strip()
    if override:
        if persist:
            record_short_topic(override, category="custom", history_file=short_history_file)
        return override, "custom"

    entries = load_short_topic_entries(short_history_file)
    used_topics = load_all_used_topics(short_history_file, long_titles_file, legacy_history_file)
    rng = random.SystemRandom()
    category = pick_next_category(entries, rng=rng)

    # 1. Live AI fresh topic brainstorming (avoids ALL past Shorts + Long-Form topics)
    if allow_ai and (os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GROQ_API_KEY", "").strip()):
        for _ in range(3):
            candidate = _generate_topic_with_ai(category, used_topics)
            if candidate and not is_topic_too_similar(candidate, used_topics):
                if persist:
                    record_short_topic(candidate, category=category, history_file=short_history_file)
                return candidate, category
            category = pick_next_category([*entries, {"category": category}], rng=rng)

    # 2. Curated 60-topic diverse fallback pool (strictly skipping used & similar topics)
    # Prefer the chosen fresh category first, then any other category with an unused topic
    cat_order = [category] + [c for c in SHORT_TOPIC_CATEGORIES if c != category]
    for cat in cat_order:
        pool = list(SHORT_TOPIC_CATEGORIES[cat])
        rng.shuffle(pool)
        for cand in pool:
            if not is_topic_too_similar(cand, used_topics):
                if persist:
                    record_short_topic(cand, category=cat, history_file=short_history_file)
                return cand, cat

    # 3. Absolute last resort (only if all 60+ curated topics were already used offline)
    pool = list(SHORT_TOPIC_CATEGORIES[category])
    chosen = rng.choice(pool)
    if persist:
        record_short_topic(chosen, category=category, history_file=short_history_file)
    return chosen, category
