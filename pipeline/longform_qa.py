#!/usr/bin/env python3
"""
Guardrails & QA helpers for the long-form YouTube documentary pipeline (`format == "long"`).

Provides:
1. Pre-script listicle count extraction & structured entity-lock outline normalization.
2. Strict script validation gate (exact count N, real `proper_name` presence per section,
   generic placeholder rejection, minimum word budget per entry).
3. Grounded media relevance scorer + dynamic negative topic blocklist (blocks COVID/pill/
   medical graphics on wildlife/island/geography beats unless explicitly medical).
4. Pure-FFmpeg labeled map/coordinate fallback card renderer (with optional free OSM tile
   fetch fallback) — zero extra Python image dependencies required.
5. Sampled contact-sheet generator & pre-upload QA gate (`qa_report.json`).
"""

from __future__ import annotations

import math
import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

# Words mapped to integer listicle counts when used at the start of a title/topic
_WORD_NUMBERS: dict[str, int] = {
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}

# Generic placeholder phrases forbidden in long-form entity-locked narration
GENERIC_PLACEHOLDER_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\bthis\s+[a-z]+\s+rock\b", "this <adj> rock"),
    (r"\b(?:a|an|this|that)\s+(?:scottish|brazilian|italian|indian|japanese|korean|russian|remote|mysterious|forbidden|haunted|tiny|lonely|isolated|secret|abandoned|cursed|deadly|nearby)\s+island\b", "generic <adj> island placeholder"),
    (r"\bthe\s+island\b", "the island"),
    (r"\bthis\s+island\b", "this island"),
    (r"\bthat\s+island\b", "that island"),
    (r"\bthis\s+mysterious\s+place\b", "this mysterious place"),
    (r"\bthis\s+forbidden\s+place\b", "this forbidden place"),
    (r"\bthis\s+haunted\s+place\b", "this haunted place"),
    (r"\bthis\s+strange\s+place\b", "this strange place"),
    (r"\bthat\s+place\b", "that place"),
)

# Negative blocklist terms rejected on wildlife/island/geography/travel/mystery beats
OFF_TOPIC_MEDICAL_TERMS: frozenset[str] = frozenset({
    "covid",
    "covid19",
    "covid-19",
    "coronavirus",
    "sars-cov",
    "pandemic",
    "vaccine",
    "vaccination",
    "vaccinated",
    "syringe",
    "pills",
    "pill",
    "capsule",
    "capsules",
    "tablet",
    "tablets",
    "medication",
    "medicine",
    "medical",
    "pharmacy",
    "pharmaceutical",
    "prescription",
    "antibiotic",
    "doctor",
    "nurse",
    "hospital",
    "clinic",
    "stethoscope",
    "face mask",
    "surgical mask",
    "sanitizer",
    "lockdown",
    "pcr",
    "test kit",
    "injection",
    "iv drip",
    "ibuprofen",
    "paracetamol",
})

# Generic irrelevant corporate/lifestyle stock terms rejected for real-world entity beats
OFF_TOPIC_GENERIC_TERMS: frozenset[str] = frozenset({
    "smartphone",
    "laptop",
    "cryptocurrency",
    "bitcoin",
    "stock market",
    "office worker",
    "business meeting",
    "wedding",
    "fashion model",
    "makeup",
    "cosmetics",
    "christmas tree",
    "halloween costume",
    "birthday cake",
    "workout",
    "fitness gym",
    "yoga class",
    "baby smiling",
    "credit card",
    "ecommerce",
})

_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "under",
    "about", "after", "before", "where", "when", "what", "which", "while", "their",
    "there", "these", "those", "have", "been", "were", "will", "would", "could",
    "should", "just", "only", "more", "most", "very", "even", "than", "then",
    "also", "some", "many", "such", "each", "both", "here", "make", "made",
    "near", "off", "out", "its", "his", "her", "you", "your", "our", "are", "was",
    "not", "but", "can", "all", "one", "two", "island", "islands", "place", "places",
    "world", "country", "region", "coast", "aerial", "view", "photo", "landscape",
    "map", "historic", "history", "documentary", "real", "secret", "forbidden",
    "terrifying", "deadliest", "haunted", "abandoned",
})

_MEDICAL_INTENT_MARKERS: frozenset[str] = frozenset({
    "covid", "coronavirus", "pandemic", "vaccine", "pharmaceutical", "hospital",
    "surgery", "antibiotic", "chemotherapy", "clinical trial", "medicine",
})


def extract_listicle_count(topic: str) -> int | None:
    """Detect an explicit listicle count N in a title/topic (e.g., '5 Forbidden Islands' -> 5)."""
    text = str(topic or "").strip()
    if not text:
        return None
    m = re.match(r"^(?:top\s+|the\s+)?(\d{1,2})\b", text, flags=re.IGNORECASE)
    if m:
        n = int(m.group(1))
        if 2 <= n <= 20:
            return n
    m_inner = re.search(r"\b(?:top|the)\s+(\d{1,2})\s+[a-z]", text, flags=re.IGNORECASE)
    if m_inner:
        n = int(m_inner.group(1))
        if 2 <= n <= 20:
            return n
    m_word = re.match(
        r"^(?:top\s+|the\s+)?(three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b",
        text,
        flags=re.IGNORECASE,
    )
    if m_word:
        return _WORD_NUMBERS[m_word.group(1).lower()]
    return None


def _fold_ascii(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return nfkd.encode("ascii", "ignore").decode("ascii")


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", _fold_ascii(text).lower()) if len(t) >= 2]


def _distinctive_tokens(text: str) -> set[str]:
    return {t for t in _tokens(text) if t not in _STOPWORDS and len(t) >= 3}


def normalize_outline_entries(
    raw_outline: Any,
    expected_count: int | None = None,
) -> list[dict[str, Any]]:
    """Normalize Gemini's pre-script outline into strict entity-locked entries."""
    items = raw_outline if isinstance(raw_outline, list) else []
    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for idx, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            continue
        proper_name = re.sub(r"\s+", " ", str(raw.get("proper_name") or raw.get("name") or "").strip())
        country_or_region = re.sub(r"\s+", " ", str(raw.get("country_or_region") or raw.get("region") or "").strip())
        coords = re.sub(
            r"\s+", " ", str(raw.get("coordinates_or_context") or raw.get("coordinates") or "").strip()
        )
        raw_queries = raw.get("search_queries")
        queries: list[str] = []
        if isinstance(raw_queries, list):
            for q in raw_queries:
                qs = re.sub(r"\s+", " ", str(q or "").strip())
                if qs and qs.lower() not in {x.lower() for x in queries}:
                    queries.append(qs[:90])
        if proper_name and not queries:
            queries = [proper_name]
            if country_or_region:
                queries.append(f"{proper_name} {country_or_region}")
        elif proper_name and not any(proper_name.lower() in q.lower() for q in queries):
            queries.insert(0, f"{proper_name} {country_or_region}".strip())
        queries = queries[:3]

        try:
            target_words = int(round(float(raw.get("target_words") or 180)))
        except (TypeError, ValueError):
            target_words = 180
        target_words = max(160, min(240, target_words))

        chapter_label = str(raw.get("chapter_label") or "").strip()[:18]
        if not chapter_label:
            if expected_count:
                countdown = max(1, expected_count - len(normalized))
                chapter_label = f"#{countdown}"
            else:
                chapter_label = f"CH {len(normalized) + 1}"

        key = proper_name.lower()
        if not proper_name or key in seen_names:
            continue
        seen_names.add(key)

        normalized.append({
            "id": int(raw.get("id") or len(normalized) + 1),
            "proper_name": proper_name[:90],
            "country_or_region": country_or_region[:80] or "Unknown Region",
            "coordinates_or_context": coords[:120] or country_or_region[:120],
            "search_queries": queries,
            "target_words": target_words,
            "chapter_label": chapter_label,
            "chapter_title": re.sub(r"\s+", " ", str(raw.get("chapter_title") or proper_name).strip())[:70],
            "core_hazard_or_subject": re.sub(
                r"\s+", " ", str(raw.get("core_hazard_or_subject") or raw.get("subject") or "").strip()
            )[:120],
        })
    return normalized


def validate_outline(outline: list[dict[str, Any]], expected_count: int | None) -> list[str]:
    """Return a list of structural errors if the pre-script outline fails entity lock rules."""
    errors: list[str] = []
    if not outline:
        errors.append("Outline is empty.")
        return errors
    if expected_count is not None and len(outline) != expected_count:
        errors.append(f"Outline has {len(outline)} entries, expected exactly {expected_count}.")
    seen_names: set[str] = set()
    for entry in outline:
        name = str(entry.get("proper_name") or "").strip()
        if not name or len(name) < 3:
            errors.append(f"Outline entry id={entry.get('id')} is missing a real proper_name.")
            continue
        nl = name.lower()
        if nl in seen_names:
            errors.append(f"Duplicate proper_name in outline: '{name}'.")
        seen_names.add(nl)
        if re.match(r"^(?:the|a|an|this|that)\s+(?:island|place|city|rock|location)\b", nl):
            errors.append(f"Generic placeholder proper_name rejected: '{name}'.")
        if len(entry.get("search_queries") or []) < 2:
            errors.append(f"Outline entry '{name}' must have 2-3 concrete geographic search_queries.")
        if not str(entry.get("country_or_region") or "").strip():
            errors.append(f"Outline entry '{name}' is missing country_or_region.")
        if not str(entry.get("coordinates_or_context") or "").strip():
            errors.append(f"Outline entry '{name}' is missing coordinates_or_context.")
    return errors


def find_generic_placeholders(text: str) -> list[str]:
    """Return matched generic placeholder phrases found inside narration text."""
    hits: list[str] = []
    low = str(text or "").lower()
    for pattern, label in GENERIC_PLACEHOLDER_PATTERNS:
        for m in re.finditer(pattern, low, flags=re.IGNORECASE):
            snippet = m.group(0).strip()
            if snippet not in hits:
                hits.append(snippet)
    return hits


def validate_script_against_outline(
    script: dict[str, Any],
    outline: list[dict[str, Any]],
    expected_count: int | None = None,
    min_words_ratio: float = 0.62,
) -> dict[str, Any]:
    """Strict post-generation validation gate for long-form documentary scripts.

    Rejects the script if:
      - Chapter/entry count != N (when N is specified)
      - Generic placeholders appear anywhere in narration ("this Brazilian rock",
        "a Scottish island", "the island", etc.)
      - Any outline `proper_name` is missing from its own chapter's narration
      - Any section is truncated far below its `target_words` budget
    """
    violations: list[str] = []
    body_beats = [b for b in (script.get("beats") or []) if isinstance(b, dict)]
    hook_beats = [b for b in (script.get("hook_beats") or []) if isinstance(b, dict)]
    chapters = [c for c in (script.get("chapters") or []) if isinstance(c, dict)]

    # 1. Count check
    target_n = expected_count if expected_count is not None else len(outline)
    if target_n and len(outline) != target_n:
        violations.append(f"Outline item count ({len(outline)}) != required N ({target_n}).")
    if target_n and len(chapters) != target_n:
        violations.append(f"Chapter count ({len(chapters)}) != required N ({target_n}).")

    # Group narration per chapter_number
    chapter_narration: dict[int, list[str]] = {}
    for b in body_beats:
        ch_num = int(b.get("chapter_number") or 1)
        chapter_narration.setdefault(ch_num, []).append(str(b.get("narration") or ""))

    # 2. Generic placeholder check across hook + body narration
    all_placeholder_hits: list[str] = []
    for idx, b in enumerate([*hook_beats, *body_beats], start=1):
        hits = find_generic_placeholders(str(b.get("narration") or ""))
        if hits:
            all_placeholder_hits.extend(hits)
            violations.append(
                f"Beat {idx} contains forbidden generic placeholder(s): {', '.join(repr(h) for h in hits)}."
            )

    # 3. Entity presence + word budget per outline entry
    section_stats: list[dict[str, Any]] = []
    total_words = sum(len(str(b.get("narration") or "").split()) for b in [*hook_beats, *body_beats])
    for idx, entry in enumerate(outline, start=1):
        eid = int(entry.get("id") or idx)
        proper_name = str(entry.get("proper_name") or "").strip()
        target_words = int(entry.get("target_words") or 180)
        # Match chapter by id or sequential index
        texts = chapter_narration.get(eid) or chapter_narration.get(idx) or []
        joined = " ".join(texts).strip()
        word_count = len(joined.split())

        name_present = False
        if proper_name:
            name_low = proper_name.lower()
            joined_low = joined.lower()
            if name_low in joined_low:
                name_present = True
            else:
                # Fold diacritics and punctuation (e.g., "São" / "Queimada-Grande" vs "Sao" / "Queimada Grande")
                norm_name = re.sub(r"[^a-z0-9]+", " ", _fold_ascii(name_low)).strip()
                norm_joined = re.sub(r"[^a-z0-9]+", " ", _fold_ascii(joined_low)).strip()
                if norm_name and norm_name in norm_joined:
                    name_present = True

        if not texts:
            violations.append(f"Section {idx} ('{proper_name}') has ZERO narration beats.")
        elif not name_present:
            violations.append(
                f"Proper name '{proper_name}' is missing from its own chapter narration (chapter {eid})."
            )

        min_req_words = max(85, int(round(target_words * min_words_ratio)))
        if word_count < min_req_words:
            violations.append(
                f"Section {idx} ('{proper_name}') is truncated: {word_count} words < minimum {min_req_words} (target {target_words})."
            )

        section_stats.append({
            "id": eid,
            "proper_name": proper_name,
            "word_count": word_count,
            "target_words": target_words,
            "proper_name_present": name_present,
            "beat_count": len(texts),
        })

    return {
        "valid": len(violations) == 0,
        "violations": violations,
        "total_words": total_words,
        "expected_count": target_n,
        "chapter_count": len(chapters),
        "placeholder_hits": sorted(set(all_placeholder_hits)),
        "section_stats": section_stats,
    }


def sanitize_chapter_title(
    chapter_title: str,
    proper_name: str,
    section_text: str,
) -> str:
    """Ensure chapter title matches the actual entity/subject of that segment.
    Prevents stale/mismatched labels (e.g. 'radioactive' on an anthrax/sheep segment).
    """
    title = re.sub(r"\s+", " ", str(chapter_title or "").strip())
    pname = re.sub(r"\s+", " ", str(proper_name or "").strip())
    body_l = str(section_text or "").lower()
    title_l = title.lower()

    # Catch classic hazard mislabeling (e.g. radioactive/nuclear/quarantine mismatch)
    mismatch_terms = (
        ("radioactive", ("radioactive", "radiation", "nuclear", "reactor", "fallout", "chernobyl", "uranium")),
        ("nuclear", ("nuclear", "radiation", "reactor", "atomic", "bomb", "fallout")),
        ("volcanic", ("volcan", "lava", "magma", "eruption", "ash", "caldera")),
        ("haunted", ("haunt", "ghost", "asylum", "plague", "spirit", "curse", "mental")),
        ("anthrax", ("anthrax", "spore", "sheep", "bioweapon", "bacteria")),
    )
    for key, supported_words in mismatch_terms:
        if key in title_l and not any(w in body_l for w in supported_words):
            return pname[:70] if pname else re.sub(key, "", title, flags=re.IGNORECASE).strip(" —-:")[:70]

    if pname and pname.lower() not in title_l:
        if not title:
            return pname[:70]
        # Prefer entity name as anchor so YouTube chapter clearly identifies the place
        combined = f"{pname} — {title}"
        return combined[:70] if len(combined) <= 70 else pname[:70]
    return (title or pname or "Chapter")[:70]


# ---------------------------------------------------------------------------
# Grounded Media Relevance Scorer & Negative Topic Blocklist
# ---------------------------------------------------------------------------

def build_topic_blocklist(context_text: str) -> set[str]:
    """Build dynamic negative term blocklist for the current beat.
    Blocks COVID-19, vaccine, pill, and medical imagery on wildlife/island/geography beats.
    """
    low = str(context_text or "").lower()
    blocked: set[str] = set(OFF_TOPIC_GENERIC_TERMS)
    has_medical_intent = any(m in low for m in _MEDICAL_INTENT_MARKERS)
    if not has_medical_intent:
        blocked.update(OFF_TOPIC_MEDICAL_TERMS)
    return blocked


def _term_matches_normalized(term: str, cand_norm: str) -> bool:
    cleaned = re.sub(r"[^a-z0-9-]+", " ", _fold_ascii(str(term or "").lower())).strip()
    if not cleaned:
        return False
    if " " in cleaned or "-" in cleaned:
        return cleaned in cand_norm
    return bool(re.search(rf"\b{re.escape(cleaned)}\b", cand_norm))


def evaluate_media_candidate(
    candidate_text: str,
    proper_name: str = "",
    country_or_region: str = "",
    query: str = "",
    narration: str = "",
    source: str = "",
    min_score: float = 2.0,
    must_include_any: list[str] | None = None,
    reject_if_any: list[str] | None = None,
) -> dict[str, Any]:
    """Score a stock/Wikimedia candidate against entity + region + narration terms,
    dynamic negative blocklist, and optional per-beat `must_include_any` / `reject_if_any`.

    Returns:
      {
        "accepted": bool,
        "score": float,
        "reason": str,
        "matched_terms": list[str],
      }
    """
    cand_raw = str(candidate_text or "").strip()
    cand_low = cand_raw.lower()
    # Replace separators so filenames like "covid_19_pills-macro.jpg" tokenize cleanly
    cand_norm = re.sub(r"[^a-z0-9-]+", " ", _fold_ascii(cand_low))
    cand_tokens = set(_tokens(cand_norm))

    blocklist = build_topic_blocklist(f"{proper_name} {country_or_region} {query} {narration}")
    if isinstance(reject_if_any, list):
        for term in reject_if_any:
            t_clean = re.sub(r"\s+", " ", str(term or "").strip().lower())
            if t_clean and len(t_clean) >= 2:
                blocklist.add(t_clean)

    for bad in blocklist:
        if _term_matches_normalized(bad, cand_norm):
            return {
                "accepted": False,
                "score": -100.0,
                "reason": f"Blocked off-topic term '{bad}'",
                "matched_terms": [],
            }

    score = 0.0
    matched: list[str] = []

    pname_l = re.sub(r"\s+", " ", str(proper_name or "").strip().lower())
    pname_norm = re.sub(r"[^a-z0-9]+", " ", _fold_ascii(pname_l)).strip()
    exact_entity_match = False
    if pname_l:
        if pname_l in cand_low or (pname_norm and pname_norm in cand_norm):
            score += 10.0
            matched.append(proper_name)
            exact_entity_match = True
        else:
            p_tokens = _distinctive_tokens(pname_l)
            p_hits = sorted(p_tokens & cand_tokens)
            if p_hits:
                score += 3.5 * len(p_hits)
                matched.extend(p_hits)

    # Enforce per-beat literal visual guard (`must_include_any`), allowing verified exact entity matches through
    clean_must = [
        str(t).strip().lower()
        for t in (must_include_any or [])
        if str(t or "").strip() and len(str(t).strip()) >= 2
    ]
    if clean_must:
        must_hits = [t for t in clean_must if _term_matches_normalized(t, cand_norm)]
        if must_hits:
            score += min(4.0, 2.0 * len(must_hits))
            for mh in must_hits[:3]:
                if mh not in matched:
                    matched.append(mh)
        elif not exact_entity_match:
            return {
                "accepted": False,
                "score": 0.0,
                "reason": f"Missing required visual keyword (must_include_any: {clean_must[:5]})",
                "matched_terms": matched,
            }

    region_l = str(country_or_region or "").strip().lower()
    if region_l:
        r_tokens = _distinctive_tokens(region_l)
        r_hits = sorted(r_tokens & cand_tokens)
        if region_l in cand_norm:
            score += 4.0
            matched.append(country_or_region)
        elif r_hits:
            score += 2.5 * len(r_hits)
            matched.extend(r_hits)

    # Query & spoken narration concrete nouns
    q_tokens = _distinctive_tokens(query)
    q_hits = sorted(q_tokens & cand_tokens)
    for tok in q_hits:
        if tok not in matched:
            score += 2.0
            matched.append(tok)

    n_tokens = _distinctive_tokens(narration)
    n_hits = sorted((n_tokens & cand_tokens) - set(q_hits))
    for tok in n_hits[:4]:
        if tok not in matched:
            score += 1.0
            matched.append(tok)

    # Slight trust boost for Wikimedia verified file names matching entity tokens
    if source == "wikimedia" and score >= 3.5:
        score += 1.0

    # Strict grounding: when a beat names a real-world `proper_name`, require either
    # proper_name/region/concrete subject match instead of random unrelated stock clips.
    threshold = min_score
    if pname_l and source in ("pexels", "pixabay"):
        threshold = max(min_score, 3.0)

    if score < threshold:
        return {
            "accepted": False,
            "score": round(score, 2),
            "reason": f"Low relevance score ({score:.1f} < {threshold:.1f}) for '{proper_name or query}'",
            "matched_terms": matched,
        }

    return {
        "accepted": True,
        "score": round(score, 2),
        "reason": "ok",
        "matched_terms": matched[:8],
    }


def parse_lat_lon(coords_text: str) -> tuple[float, float] | None:
    """Parse decimal degree coordinates like '24.4858° S, 46.6750° W' or '-24.48, -46.67'."""
    text = str(coords_text or "").strip()
    if not text:
        return None
    m = re.search(
        r"(-?\d{1,2}(?:\.\d+)?)\s*°?\s*([NS])?\s*[,; ]+\s*(-?\d{1,3}(?:\.\d+)?)\s*°?\s*([EW])?",
        text,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    lat = float(m.group(1))
    lat_dir = (m.group(2) or "").upper()
    lon = float(m.group(3))
    lon_dir = (m.group(4) or "").upper()
    if lat_dir == "S":
        lat = -abs(lat)
    if lon_dir == "W":
        lon = -abs(lon)
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return (lat, lon)
    return None


def _safe_drawtext(text: str, max_len: int = 72) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()[:max_len]
    cleaned = cleaned.replace("'", "\u2019")
    for ch, repl in (("\\", "\\\\"), (":", "\\:"), (",", "\\,"), ("%", "\\%")):
        cleaned = cleaned.replace(ch, repl)
    return cleaned


def _escape_font_path(path: Path) -> str:
    s = path.resolve().as_posix()
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def render_map_coordinate_card(
    out_jpg: Path,
    proper_name: str,
    country_or_region: str,
    coordinates_or_context: str,
    sublabel: str = "",
    width: int = 1920,
    height: int = 1080,
    font_path: str | None = None,
) -> Path | None:
    """Render a clean labeled dark-cartographic coordinate card via pure FFmpeg.
    Used when no verified media candidate passes the relevance/negative blocklist gate.
    """
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    font_arg = f"fontfile='{_escape_font_path(Path(font_path))}':" if font_path else ""

    title_txt = _safe_drawtext(proper_name or "Verified Location", max_len=54).upper()
    region_txt = _safe_drawtext(country_or_region or "Geographic Archive", max_len=50)
    coords_txt = _safe_drawtext(coordinates_or_context or "Location Context", max_len=64)
    sub_txt = _safe_drawtext(sublabel or "VERIFIED LOCATION CARD", max_len=68)

    latlon = parse_lat_lon(coordinates_or_context)
    # Place subtle pulsing marker proportional to parsed lat/lon, else center
    if latlon:
        lat, lon = latlon
        mx = int(width * (0.28 + ((lon + 180.0) / 360.0) * 0.44))
        my = int(height * (0.24 + ((90.0 - lat) / 180.0) * 0.42))
    else:
        mx, my = width // 2, int(height * 0.44)

    vf = ",".join([
        # Cartographic grid lines
        "drawgrid=width=96:height=96:thickness=1:color=0x334155@0.55",
        "drawgrid=width=384:height=384:thickness=2:color=0x475569@0.65",
        # Crosshair lines intersecting location pin
        f"drawbox=x=0:y={my - 1}:w={width}:h=2:color=0xE07A5F@0.38:t=fill",
        f"drawbox=x={mx - 1}:y=0:w=2:h={height}:color=0xE07A5F@0.38:t=fill",
        # Outer radar target box + inner glowing dot
        f"drawbox=x={mx - 42}:y={my - 42}:w=84:h=84:color=0xF59E0B@0.75:t=3",
        f"drawbox=x={mx - 14}:y={my - 14}:w=28:h=28:color=0xE07A5F@0.95:t=fill",
        # Editorial dark matte information card panel
        f"drawbox=x=120:y={height - 340}:w={width - 240}:h=230:color=0x0F172A@0.86:t=fill",
        f"drawbox=x=120:y={height - 340}:w=10:h=230:color=0xE07A5F@1.0:t=fill",
        # Crisp top corner tag
        f"drawtext={font_arg}text='LOCATION ARCHIVE':fontsize=26:fontcolor=0xF2CC8F:x=120:y=84",
        # Proper name, region, coordinates, context line
        f"drawtext={font_arg}text='{title_txt}':fontsize=58:fontcolor=0xF4EFE6:x=168:y={height - 306}",
        f"drawtext={font_arg}text='{region_txt}':fontsize=34:fontcolor=0x81B29A:x=168:y={height - 232}",
        f"drawtext={font_arg}text='{coords_txt}':fontsize=28:fontcolor=0xF2CC8F:x=168:y={height - 180}",
        f"drawtext={font_arg}text='{sub_txt}':fontsize=22:fontcolor=0xCBD5E1:x=168:y={height - 138}",
        "vignette=PI/4",
    ])

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=#141A26:s={width}x{height}:d=1",
        "-vf", vf,
        "-frames:v", "1",
        "-q:v", "2",
        str(out_jpg),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 2048:
        return out_jpg
    return None


# ---------------------------------------------------------------------------
# Pre-Upload Contact Sheet & QA Gate
# ---------------------------------------------------------------------------

def generate_contact_sheet(
    video_path: Path,
    manifest_entries: list[dict[str, Any]],
    total_duration_sec: float,
    out_jpg: Path,
    font_path: str | None = None,
    max_tiles: int = 12,
) -> Path | None:
    """Sample rendered frames across beats from video.mp4 and tile them into a labeled contact sheet."""
    if not video_path.is_file() or total_duration_sec <= 0.5:
        return None
    out_jpg.parent.mkdir(parents=True, exist_ok=True)

    # Pick evenly spaced beats across the video (always including first & last)
    if manifest_entries:
        n = len(manifest_entries)
        if n <= max_tiles:
            picked = manifest_entries
        else:
            indices = sorted({round(i * (n - 1) / (max_tiles - 1)) for i in range(max_tiles)})
            picked = [manifest_entries[i] for i in indices]
    else:
        count = min(max_tiles, max(1, int(total_duration_sec // 10) + 1))
        picked = [
            {"beat_number": i + 1, "start_sec": (i + 0.5) * total_duration_sec / count, "proper_name": f"Sample {i + 1}"}
            for i in range(count)
        ]

    tmp_dir = out_jpg.parent / "_contact_tiles"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    font_arg = f"fontfile='{_escape_font_path(Path(font_path))}':" if font_path else ""

    tile_paths: list[Path] = []
    try:
        for t_idx, item in enumerate(picked):
            start_s = float(item.get("start_sec") or 0.0)
            dur_s = max(0.5, float(item.get("duration_sec") or 2.0))
            sample_t = min(max(0.1, total_duration_sec - 0.25), start_s + min(1.0, dur_s * 0.4))
            bnum = int(item.get("beat_number") or t_idx + 1)
            pname = str(item.get("proper_name") or item.get("chapter_title") or "")[:24]
            src_tag = str(item.get("source") or "media")[:14]
            mm, ss = divmod(int(round(sample_t)), 60)
            label = _safe_drawtext(f"B{bnum:02d} {mm:02d}:{ss:02d} {pname} [{src_tag}]", max_len=46)
            tile_file = tmp_dir / f"tile_{t_idx:02d}.jpg"
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{sample_t:.2f}",
                "-i", str(video_path),
                "-frames:v", "1",
                "-vf", (
                    "scale=480:270:force_original_aspect_ratio=decrease,"
                    "pad=480:270:(ow-iw)/2:(oh-ih)/2,"
                    f"drawbox=x=0:y=228:w=480:h=42:color=0x000000@0.78:t=fill,"
                    f"drawtext={font_arg}text='{label}':fontsize=16:fontcolor=white:x=10:y=240"
                ),
                "-q:v", "3",
                str(tile_file),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and tile_file.is_file() and tile_file.stat().st_size > 1024:
                tile_paths.append(tile_file)

        if not tile_paths:
            return None

        cols = min(4, len(tile_paths))
        rows = math.ceil(len(tile_paths) / cols)
        inputs: list[str] = []
        for tp in tile_paths:
            inputs.extend(["-i", str(tp)])
        concat_inputs = "".join(f"[{i}:v]" for i in range(len(tile_paths)))
        fc = f"{concat_inputs}concat=n={len(tile_paths)}:v=1:a=0,tile={cols}x{rows}:margin=6:padding=6:color=0x0F172A[out]"
        sheet_cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", fc,
            "-map", "[out]",
            "-frames:v", "1",
            "-q:v", "2",
            str(out_jpg),
        ]
        res = subprocess.run(sheet_cmd, capture_output=True, text=True)
        if res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size > 2048:
            return out_jpg
        return None
    finally:
        for f in tmp_dir.glob("*.jpg"):
            f.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass


def evaluate_pre_upload_qa(
    video_path: Path,
    total_duration_sec: float,
    min_duration_sec: float,
    chapter_timestamps: list[dict[str, Any]],
    manifest_entries: list[dict[str, Any]],
    expected_beat_count: int,
    contact_sheet_path: Path | None,
    is_partial_test: bool = False,
) -> dict[str, Any]:
    """Enforce pre-upload QA gate for long-form renders."""
    failures: list[str] = []
    warnings: list[str] = []

    if not video_path.is_file() or video_path.stat().st_size < 10_240:
        failures.append(f"Rendered video missing or invalid: {video_path}")

    if not is_partial_test and total_duration_sec < min_duration_sec:
        failures.append(
            f"Total duration {total_duration_sec:.1f}s is below minimum target {min_duration_sec:.1f}s "
            "(prevents shipping truncated listicles)."
        )

    if not manifest_entries:
        failures.append("Media manifest is empty — zero beats resolved.")
    else:
        failed_beats = [m.get("beat_number") for m in manifest_entries if m.get("resolution_status") == "failed"]
        if failed_beats:
            failures.append(f"Media resolution failed on beat(s): {failed_beats}")
        if not is_partial_test and len(manifest_entries) < max(1, int(expected_beat_count * 0.85)):
            failures.append(
                f"Only {len(manifest_entries)}/{expected_beat_count} beats rendered (< 85% coverage)."
            )
        card_count = sum(1 for m in manifest_entries if str(m.get("source") or "").startswith("map_card"))
        if card_count > 0:
            warnings.append(f"{card_count}/{len(manifest_entries)} beat(s) used labeled map/coordinate fallback cards.")

    # Chapter timestamp monotonicity check
    prev_sec = -1.0
    for ch in chapter_timestamps:
        ts_sec = float(ch.get("start_sec") if ch.get("start_sec") is not None else 0.0)
        if ts_sec < prev_sec:
            failures.append(f"Non-monotonic chapter timestamp at '{ch.get('chapter_title')}': {ts_sec}s < {prev_sec}s")
        prev_sec = ts_sec

    if contact_sheet_path is None or not contact_sheet_path.is_file() or contact_sheet_path.stat().st_size < 2048:
        failures.append("Contact sheet image could not be generated for visual inspection.")

    return {
        "passed": len(failures) == 0,
        "is_partial_test": is_partial_test,
        "total_duration_sec": round(total_duration_sec, 2),
        "min_duration_sec": round(min_duration_sec, 2),
        "chapter_count": len(chapter_timestamps),
        "manifest_beat_count": len(manifest_entries),
        "expected_beat_count": expected_beat_count,
        "contact_sheet": str(contact_sheet_path) if contact_sheet_path else None,
        "failures": failures,
        "warnings": warnings,
    }
