#!/usr/bin/env python3
"""
Anti-repeat topic engine for YouTube Shorts.

Guarantees every Short covers a genuinely DIFFERENT Love & Relationships topic AND
rotates across the 3 core angles — ONE angle per video:
Red Flags, Science of Attraction, Specific Scenarios.
Every topic pairs one concrete behavior or painful moment with one scientific principle
framed as a hidden secret or truth.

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

LEGACY_CATEGORY_TO_NICHE: dict[str, str] = {
    "red flag": "Red Flags",
    "red flags": "Red Flags",
    "red_flags": "Red Flags",
    "toxic signs": "Red Flags",
    "warning signs": "Red Flags",
    "science of attraction": "Science of Attraction",
    "science_of_attraction": "Science of Attraction",
    "attraction": "Science of Attraction",
    "attachment": "Science of Attraction",
    "dopamine": "Science of Attraction",
    "love": "Science of Attraction",
    "relationships": "Science of Attraction",
    "psychology_mind": "Science of Attraction",
    "specific scenario": "Specific Scenarios",
    "specific scenarios": "Specific Scenarios",
    "specific_scenarios": "Specific Scenarios",
    "scenario": "Specific Scenarios",
    "scenarios": "Specific Scenarios",
    "dating": "Specific Scenarios",
    "breakup": "Specific Scenarios",
}

SHORT_TOPIC_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Red Flags": (
        "Why He Touches Your Neck When He Lies",
        "The 3-Second Pause Before She Says I Love You",
        "When They Only Text You After Midnight",
        "Why They Pick A Fight Right Before Your Special Plans",
        "The Sudden Joke They Make To Dodge A Serious Question",
        "Why They Keep Their Phone Face Down Every Time You Walk In",
        "When Someone Says You Are Too Sensitive After Hurting You",
        "Why They Remember Every Flaw You Have But Forget Your Wins",
    ),
    "Science of Attraction": (
        "Why You Miss The Person Who Treated You Worst",
        "Why You Feel Pulled To Someone Who Barely Texts Back",
        "Why Quiet Kindness Feels Strange After Years Of Chaos",
        "The Real Reason You Replay Old Arguments In The Shower",
        "Why Leaving A Message Unanswered Holds All The Power",
        "Why You Ignore Ten Good Signs For One Exciting Moment",
        "Why We Keep Waiting For Someone To Change Back To Day One",
        "Why The Person Who Leaves First Gets Thought About Longest",
    ),
    "Specific Scenarios": (
        "What It Really Means When They Don't Call Back After A First Date",
        "How To React When Your Partner Brings Up An Ex In An Argument",
        "What That 2 AM Text Actually Means After Weeks Of Silence",
        "When They Say I Need Space But Keep Watching Your Stories",
        "What It Really Means When They Cancel Plans At The Last Minute",
        "When You Apologize Just To End A Fight You Didn't Start",
        "Why They Suddenly Show Up Right After You Move On",
        "What To Notice When They Take Two Days To Reply To A Simple Question",
    ),
}

CATEGORY_LABELS: dict[str, str] = {
    "Red Flags": "The Red Flag Angle (Fear/Validation): one specific real-life behavior people notice in everyday dating or relationships that signals trouble — zero chemistry jargon",
    "Science of Attraction": "The Human Attraction Angle (Relatability/Curiosity): one honest everyday truth about why people stay, pull away, or chase someone — told through real-life moments with zero brain-chemistry terms",
    "Specific Scenarios": "The Specific Scenario Angle (Relatability/Empathy): one painfully common real-life dating, texting, or breakup moment decoded in plain everyday English",
}


def _canonical_short_niche(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    for niche in SHORT_TOPIC_CATEGORIES:
        if niche.lower() == low:
            return niche
    return LEGACY_CATEGORY_TO_NICHE.get(low, "")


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
    """Randomly pick ONE Love & Relationships angle from [Red Flags, Science of Attraction, Specific Scenarios],
    avoiding the last used angle so consecutive Shorts stay varied."""
    all_cats = list(SHORT_TOPIC_CATEGORIES.keys())
    recent_cats: list[str] = []
    for e in reversed(entries):
        canon = _canonical_short_niche(str(e.get("category") or ""))
        if canon and canon not in recent_cats:
            recent_cats.append(canon)
        if len(recent_cats) >= max(1, len(all_cats) - 1):
            break
    eligible = [c for c in all_cats if c not in recent_cats] or all_cats
    chooser = rng or random.SystemRandom()
    return chooser.choice(eligible)


def _generate_topic_with_ai(category: str, used_topics: list[str]) -> str:
    """Ask Gemini (or Groq fallback) for ONE fresh, razor-sharp Love & Relationships topic
    using the locked angle and the behavior + scientific principle 'secret/truth' formula."""
    canon = _canonical_short_niche(category) or "Science of Attraction"
    cat_desc = CATEGORY_LABELS.get(canon, canon)
    avoid_list = "\n".join(f"- {t}" for t in used_topics[-60:]) or "- (none yet)"
    winner_block = ""
    try:
        from youtube_analytics import load_winning_theme_hints

        hints = load_winning_theme_hints(limit=3)
        if hints:
            winner_lines = "\n".join(f"- {h}" for h in hints)
            winner_block = (
                "\nPROVEN HIGH-RETENTION DIRECTIONS TO ITERATE ON (fresh angle only — NEVER repeat old titles):\n"
                f"{winner_lines}\n"
            )
    except Exception:
        winner_block = ""
    prompt = f"""Invent ONE brand-new, high-retention Love & Relationships YouTube Short topic locked 100% inside this angle:
ANGLE (LOCKED): {canon} — {cat_desc}
{winner_block}
STRICT RULES:
- Return ONLY the single topic title (7 to 14 words max). No quotes, no numbering, no hashtags, no extra commentary.
- Ground the topic strictly in a REAL-LIFE everyday situation, habit, conversation, text, or behavior people actually experience around them.
- NO CHEMISTRY OR LAB JARGON: NEVER use words like dopamine, oxytocin, cortisol, serotonin, chemistry, hormones, brain chemical, neuroscience, intermittent reinforcement, Zeigarnik effect, or nervous system.
- Every new topic MUST deliver genuinely fresh information — never recycle generic lines like "Relationships are hard" or "Communication matters."
- Model the sharpness of: "Why He Touches Your Neck When He Lies", "Why They Only Text You After Midnight", or "What It Really Means When They Don't Call Back After A First Date".
- NEVER drift into retired niches (Nature, Earth, Geology, Animals, Space, Ancient History, or Mysteries).
- Must be 100% DIFFERENT from every topic listed below:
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
        try:
            from edge_tts_director import call_groq_chat_completion

            txt, _ = call_groq_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                api_key=groq_key,
                json_mode=False,
                temperature=0.95,
                max_tokens=256,
                timeout=30,
                user_agent="YouTubeAutomateShorts/1.0",
            )
            line = txt.strip().splitlines()[0].strip(" \"'`-•") if txt.strip() else ""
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
