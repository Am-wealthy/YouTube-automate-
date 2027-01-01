#!/usr/bin/env python3
"""
Shared topic-aware background music selector and crossfade mixer for BOTH
YouTube Shorts (9:16) and Long-form Documentaries (16:9).

Uses the 5 user-supplied instrumental tracks stored in `assets/music/`:
  - curiosity_ambient_nastelbom.mp3     (science, engineering, facts, curiosity)
  - solemn_piano_arpmedia.mp3           (history, tragedy, ruins, reflective mystery)
  - cosmic_atmosphere_alexmorgan.mp3    (space, planets, deep ocean, cosmos, awe)
  - nature_acoustic_andriig.mp3         (animals, wildlife, nature, earth, travel)
  - mystery_pulse_subclair.mp3          (unsolved mysteries, tech, discoveries, fast pace)

Features:
  - Matches track mood pool to the video's topic/title/hint.
  - Randomly picks 1 track OR randomly crossfades 2-3 mood-matched tracks so videos
    sound fresh and dynamic without repeating the exact same background loop.
  - Normalizes output cleanly to -16 LUFS, 48kHz stereo so background music stays
    consistently subordinate to the narrator (never overpowering the voice).
"""

from __future__ import annotations

import random
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MUSIC_DIR = ROOT_DIR / "assets" / "music"
AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".m4a")

# Catalog of the 5 curated user-supplied tracks with mood tags and artist metadata
TRACK_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "filename": "curiosity_ambient_nastelbom.mp3",
        "title": "Curiosity Ambient (Nastelbom)",
        "author": "Nastelbom",
        "moods": ("science", "engineering", "curiosity", "nature", "facts", "animals", "discovery"),
    },
    {
        "filename": "solemn_piano_arpmedia.mp3",
        "title": "Solemn Piano (Arpmedia)",
        "author": "Arpmedia",
        "moods": ("history", "tragedy", "solemn", "mystery", "ruins", "war", "ancient", "somber", "dramatic"),
    },
    {
        "filename": "cosmic_atmosphere_alexmorgan.mp3",
        "title": "Cosmic Atmosphere (Alex Morgan)",
        "author": "Alex Morgan",
        "moods": ("space", "cosmos", "planet", "ocean", "deep", "mystery", "earth", "atmospheric", "awe"),
    },
    {
        "filename": "nature_acoustic_andriig.mp3",
        "title": "Nature Acoustic (Andriig)",
        "author": "Andriig",
        "moods": ("animals", "wildlife", "nature", "earth", "travel", "life", "forest", "calm", "curiosity"),
    },
    {
        "filename": "mystery_pulse_subclair.mp3",
        "title": "Mystery Pulse (Sub Clair)",
        "author": "Sub Clair",
        "moods": ("mystery", "science", "tech", "discovery", "space", "engineering", "unsolved", "fast", "tense"),
    },
)

MOOD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "history": (
        "history", "historical", "ancient", "rome", "roman", "egypt", "pompeii", "war",
        "battle", "empire", "dynasty", "medieval", "century", "lost city", "ruins", "pyramid",
        "chernobyl", "pripyat", "titanic", "disaster", "tragedy", "ghost", "abandoned", "island",
    ),
    "space": (
        "space", "planet", "earth", "mars", "jupiter", "saturn", "sun", "solar", "asteroid",
        "comet", "meteor", "nebula", "galaxy", "black hole", "star", "moon", "nasa", "cosmos",
        "universe", "orbit", "cosmic", "tardigrade", "vacuum", "eclipse",
    ),
    "ocean": (
        "ocean", "sea", "trench", "mariana", "deep sea", "whale", "shark", "octopus", "coral",
        "underwater", "beach", "wave", "river", "lake", "abyss", "jellyfish", "reef",
    ),
    "animals": (
        "animal", "wildlife", "bird", "ant", "lion", "tiger", "bear", "wolf", "whale", "octopus",
        "insect", "predator", "species", "creature", "migration", "forest", "jungle", "savanna",
        "nature", "life", "survive", "evolution", "mammal", "reptile", "fish",
    ),
    "engineering": (
        "engineer", "bridge", "dam", "tunnel", "tower", "building", "concrete", "steel",
        "machine", "design", "spillway", "architecture", "construct", "Mega", "ship", "aircraft",
        "rocket", "drill", "hole", "sub", "submarine",
    ),
    "science": (
        "science", "scientist", "physics", "chemistry", "biology", "magnetic", "field", "quantum",
        "energy", "experiment", "research", "lab", "microscopic", "dna", "brain", "heart", "dopamine",
        "oxytocin", "cortisol", "hormone", "psychology", "neuroscience",
    ),
    "history": (
        "relationship", "relationships", "love", "heartbreak", "breakup", "dating", "attachment",
        "intimacy", "lonely", "loneliness", "miss", "missing", "ex", "silence", "argument", "trust",
        "apology", "closure", "sad", "pain", "hurt", "ghost", "ghosted", "emotional", "memories",
        "solemn", "history", "tragedy", "abandon", "abandoned",
    ),
    "mystery": (
        "red flag", "red flags", "lies", "lying", "liar", "secret", "hidden", "truth", "toxic",
        "gaslight", "manipulat", "breadcrumb", "stonewall", "pause", "hesitation", "signal",
        "dopamine", "intermittent", "reinforcement", "attraction", "obsess", "addict", "trap",
        "mystery", "unsolved", "clue", "shocking",
    ),
}


def _probe_duration(path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return 0.0
    try:
        val = float((res.stdout or "").strip())
        return val if val > 0 else 0.0
    except ValueError:
        return 0.0


def infer_topic_moods(topic: str, hint: str = "") -> set[str]:
    """Infer matching mood categories from video title, topic, and optional script mood hint."""
    blob = f"{topic} {hint}".lower()
    matched: set[str] = set()
    for mood, words in MOOD_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(w)}", blob) for w in words):
            matched.add(mood)
    if not matched:
        matched.update(("curiosity", "mystery", "nature"))
    return matched


def discover_available_tracks(music_dir: Path | None = None) -> list[tuple[Path, dict[str, Any]]]:
    """Return available (path, metadata) pairs from `assets/music/` prioritizing the 5 user-supplied tracks."""
    directory = Path(music_dir or DEFAULT_MUSIC_DIR)
    if not directory.is_dir():
        return []

    catalog_by_name = {entry["filename"].lower(): entry for entry in TRACK_CATALOG}
    curated: list[tuple[Path, dict[str, Any]]] = []
    extra: list[tuple[Path, dict[str, Any]]] = []

    for p in sorted(directory.iterdir()):
        if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS or p.stat().st_size < 4096:
            continue
        meta = catalog_by_name.get(p.name.lower())
        if meta is not None:
            curated.append((p, meta))
        else:
            extra.append((p, {
                "filename": p.name,
                "title": p.stem.replace("_", " ").title(),
                "author": "User-supplied",
                "moods": ("curiosity", "mystery", "nature", "science", "history"),
            }))
    # Always prefer the 5 user-supplied tracks when present; include extras only if none found
    return curated if curated else extra


def choose_tracks_for_topic(
    topic: str,
    hint: str = "",
    music_dir: Path | None = None,
    count: int = 2,
    rng: random.Random | None = None,
    avoid_names: set[str] | None = None,
) -> tuple[list[tuple[Path, dict[str, Any]]], set[str]]:
    """
    Score available tracks against topic moods and randomly pick `count` distinct tracks,
    favoring the top mood-matching pool while avoiding exact repeats from `avoid_names`.
    """
    chooser = rng or random.SystemRandom()
    moods = infer_topic_moods(topic, hint)
    available = discover_available_tracks(music_dir)
    if not available:
        return [], moods

    avoid = {n.lower() for n in (avoid_names or set())}
    scored: list[tuple[int, float, Path, dict[str, Any]]] = []
    for path, meta in available:
        track_moods = set(meta.get("moods") or ())
        overlap = len(moods & track_moods)
        penalty = -1 if path.name.lower() in avoid else 0
        # Add small random jitter inside tied scores so runs feel fresh and natural
        scored.append((overlap + penalty, chooser.random(), path, meta))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    # Build weighted pool: top matching tracks get higher probability, still allow natural variety
    target_n = max(1, min(count, len(scored)))
    pool = scored[: max(target_n + 1, min(4, len(scored)))]
    chooser.shuffle(pool)

    # Sort chosen subset gently so best mood match opens the video
    chosen_raw = pool[:target_n]
    chosen_raw.sort(key=lambda item: item[0], reverse=True)
    return [(p, m) for _, _, p, m in chosen_raw], moods


def _render_crossfaded_mix(
    segment_specs: list[tuple[Path, float, float]],
    out_mp3: Path,
    crossfade_sec: float = 3.5,
    fade_in_sec: float = 1.5,
    fade_out_sec: float = 2.5,
) -> bool:
    """
    Render one or more `(track_path, start_offset_sec, seg_duration_sec)` slices
    joined by smooth equal-power FFmpeg `acrossfade` transitions and normalized to -16 LUFS.
    """
    if not segment_specs:
        return False
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_mp3.with_suffix(".mix_tmp.mp3")

    cmd: list[str] = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    filter_parts: list[str] = []
    a_norm = "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"

    for i, (path, offset, dur) in enumerate(segment_specs):
        cmd.extend(["-stream_loop", "-1", "-ss", f"{max(0.0, offset):.2f}", "-t", f"{max(4.0, dur):.2f}", "-i", str(path)])
        filter_parts.append(f"[{i}:a]{a_norm},asetpts=PTS-STARTPTS[s{i}]")

    if len(segment_specs) == 1:
        total_est = segment_specs[0][2]
        fo_start = max(0.5, total_est - fade_out_sec)
        filter_parts.append(
            f"[s0]afade=t=in:st=0:d={fade_in_sec:.2f},"
            f"afade=t=out:st={fo_start:.2f}:d={fade_out_sec:.2f},"
            "loudnorm=I=-16:TP=-2.0:LRA=8,aresample=48000[aout]"
        )
    else:
        prev = "[s0]"
        total_est = segment_specs[0][2]
        for i in range(1, len(segment_specs)):
            cf = max(1.0, min(crossfade_sec, segment_specs[i - 1][2] * 0.25, segment_specs[i][2] * 0.25))
            nxt_lbl = f"[m{i}]"
            filter_parts.append(f"{prev}[s{i}]acrossfade=d={cf:.2f}:c1=tri:c2=tri{nxt_lbl}")
            prev = nxt_lbl
            total_est += segment_specs[i][2] - cf
        fo_start = max(0.5, total_est - fade_out_sec)
        filter_parts.append(
            f"{prev}afade=t=in:st=0:d={fade_in_sec:.2f},"
            f"afade=t=out:st={fo_start:.2f}:d={fade_out_sec:.2f},"
            "loudnorm=I=-16:TP=-2.0:LRA=8,aresample=48000[aout]"
        )

    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[aout]",
        "-c:a", "libmp3lame", "-b:a", "128k", "-ac", "2", "-ar", "48000",
        str(tmp_out),
    ])
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 4096:
        tmp_out.unlink(missing_ok=True)
        return False
    tmp_out.replace(out_mp3)
    return True


def build_short_music_bed(
    topic: str,
    out_mp3: Path,
    duration_sec: float = 60.0,
    music_dir: Path | None = None,
    hint: str = "",
    avoid_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """
    Create a fresh Shorts music bed (default 60s):
      - ~55% of the time: 1 full mood-matched track starting from a clean musical offset.
      - ~45% of the time: smoothly crossfade 2 mood-matched tracks midway through the Short.
    """
    rng = random.SystemRandom()
    combine_two = rng.random() < 0.45
    chosen, moods = choose_tracks_for_topic(
        topic=topic,
        hint=hint,
        music_dir=music_dir,
        count=2 if combine_two else 1,
        rng=rng,
        avoid_names=avoid_names,
    )
    if not chosen:
        return None

    target_dur = max(30.0, float(duration_sec))
    specs: list[tuple[Path, float, float]] = []
    if len(chosen) >= 2:
        cf = 3.5
        seg1_dur = round(target_dur * rng.uniform(0.46, 0.56) + cf / 2, 2)
        seg2_dur = round(target_dur - seg1_dur + cf, 2)
        for p, _ in chosen[:2]:
            d = _probe_duration(p)
            max_off = max(0.0, d - max(seg1_dur, seg2_dur) - 2.0)
            off = round(rng.uniform(0.0, min(18.0, max_off)), 2) if max_off > 4.0 else 0.0
            specs.append((p, off, seg1_dur if not specs else seg2_dur))
        ok = _render_crossfaded_mix(specs, out_mp3, crossfade_sec=cf, fade_in_sec=1.0, fade_out_sec=2.0)
    else:
        p, _ = chosen[0]
        d = _probe_duration(p)
        max_off = max(0.0, d - target_dur - 2.0)
        off = round(rng.uniform(0.0, min(24.0, max_off)), 2) if max_off > 4.0 else 0.0
        ok = _render_crossfaded_mix([(p, off, target_dur)], out_mp3, fade_in_sec=1.0, fade_out_sec=2.0)

    if not ok:
        return None

    titles = " + ".join(m["title"] for _, m in chosen)
    return {
        "path": out_mp3,
        "tracks": [p.name for p, _ in chosen],
        "moods": sorted(moods),
        "combined": len(chosen) > 1,
        "credit": {
            "title": titles,
            "author": " / ".join(dict.fromkeys(m["author"] for _, m in chosen)),
            "license": "User-supplied",
            "url": "",
            "source": "assets/music",
        },
    }


def build_long_music_bed(
    topic: str,
    out_mp3: Path,
    target_duration_sec: float = 360.0,
    music_dir: Path | None = None,
    hint: str = "",
    avoid_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """
    Create a varied, seamless multi-track documentary music bed (default ~6 min,
    smoothly looping cleanly for longer videos) by crossfading 2-3 mood-matched
    user-supplied tracks randomly based on the video topic.
    """
    rng = random.SystemRandom()
    want_tracks = 3 if target_duration_sec >= 240.0 else 2
    chosen, moods = choose_tracks_for_topic(
        topic=topic,
        hint=hint,
        music_dir=music_dir,
        count=want_tracks,
        rng=rng,
        avoid_names=avoid_names,
    )
    if not chosen:
        return None

    cf = 5.0
    # Build segments spanning up to target_duration_sec (capped at 480s so FFmpeg stays fast & light)
    cap_dur = max(90.0, min(480.0, float(target_duration_sec)))
    specs: list[tuple[Path, float, float]] = []
    per_seg = (cap_dur + cf * max(0, len(chosen) - 1)) / max(1, len(chosen))
    for p, _ in chosen:
        d = _probe_duration(p)
        seg_dur = round(min(per_seg, max(50.0, d - 2.0)) if d > 20.0 else per_seg, 2)
        off = round(rng.uniform(0.0, min(14.0, max(0.0, d - seg_dur - 2.0))), 2) if d > seg_dur + 4.0 else 0.0
        specs.append((p, off, seg_dur))

    # If the cap is longer than the combined slices, repeat the shuffled sequence smoothly (never jarring)
    total_raw = sum(s[2] for s in specs) - cf * max(0, len(specs) - 1)
    if total_raw < cap_dur * 0.75 and len(chosen) >= 2:
        extra_order = list(reversed(chosen))
        for p, _ in extra_order[:2]:
            d = _probe_duration(p)
            seg_dur = round(min(110.0, max(50.0, d - 2.0)) if d > 20.0 else 90.0, 2)
            specs.append((p, 0.0, seg_dur))

    ok = _render_crossfaded_mix(specs, out_mp3, crossfade_sec=cf, fade_in_sec=2.0, fade_out_sec=3.0)
    if not ok:
        return None

    titles = " + ".join(m["title"] for _, m in chosen)
    return {
        "path": out_mp3,
        "tracks": [p.name for p, _ in chosen],
        "moods": sorted(moods),
        "combined": len(chosen) > 1,
        "credit": {
            "title": titles,
            "author": " / ".join(dict.fromkeys(m["author"] for _, m in chosen)),
            "license": "User-supplied",
            "url": "",
            "source": "assets/music",
        },
    }
