#!/usr/bin/env python3
"""
High-precision multi-source media resolver for vertical YouTube Shorts (1080x1920, 9:16).

Resolution order per beat (strictly deduplicated across the Short):
  - Respects beat["mediaPreference"] ("video" | "image" | "ai") while always prioritizing
    sharp, topic-matched visuals over generic fillers:
      * Video sources: Coverr (vertical first), Pexels Videos (portrait first), Pixabay Videos
      * Real photo sources: Wikimedia Commons (free), NASA Images API (free),
                            Pexels Photos, Pixabay Photos
      * AI image generation: Cloudflare Workers AI (FLUX 9:16), FluxNote, Pollinations.ai
                             (via pipeline/media_fetcher.py)

Every downloaded video is normalized to H.264 yuv420p 1080x1920 @ 30fps (muted, faststart)
so Remotion <OffthreadVideo> renders crisply with zero codec errors. Every still image is
center-cropped cleanly to 1080x1920 for smooth Ken Burns pan/zoom motion.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import requests

from media_fetcher import (
    MediaFallbackState,
    fetch_cloudflare_image,
    has_cloudflare_configured,
    resolve_ai_fallback,
)

import textwrap

from edge_tts_director import (
    VAGUE_QUERY_TERMS,
    default_forbidden_domains,
    ensure_subject_locked_query,
    expand_forbidden_keywords,
    infer_main_subject,
    infer_short_domain,
    is_vague_query,
)

SHORT_W = 1080
SHORT_H = 1920
SHORT_FPS = 30
MIN_VIDEO_BYTES = 25_000
MIN_IMAGE_BYTES = 12_000
MIN_MEAN_LUMA = 28.0
MIN_EDGE_ENERGY = 1.2
REQUEST_TIMEOUT = (10, 35)

STOP_WORDS = {
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or", "by", "with",
    "from", "into", "is", "are", "was", "were", "that", "this", "these", "those", "how",
    "why", "what", "when", "where", "who", "its", "it", "their", "they", "them", "you",
    "your", "one", "two", "very", "just", "most", "more", "than", "then", "also", "over",
    "under", "about", "after", "before", "through", "during", "even", "still", "only",
    "shot", "view", "video", "photo", "image", "scene", "clip", "footage", "vertical",
    "cinematic", "hd", "4k", "close", "closeup", "slow", "motion", "real",
}

ROOT_DIR = Path(__file__).resolve().parent.parent
USED_SHORT_MEDIA_FILE = ROOT_DIR / "data" / "used_short_media.json"
MAX_USED_SHORT_MEDIA_KEYS = 400

RELATIONSHIP_VISUAL_TERMS: tuple[str, ...] = (
    "couple", "love", "romance", "romantic", "lovers", "dating", "date", "partner",
    "man", "woman", "boyfriend", "girlfriend", "husband", "wife", "people", "person",
    "holding hands", "hold hands", "embrace", "hug", "hugging", "kiss", "kissing",
    "argue", "arguing", "argument", "fight", "fighting", "crying", "tears", "sad",
    "lonely", "alone", "heartbreak", "breakup", "phone", "smartphone", "text", "texting",
    "message", "cafe", "coffee", "dinner", "table", "bedroom", "window", "rain", "rainy",
    "night", "dusk", "sunset", "evening", "street", "walk", "walking", "sitting", "apart",
    "distance", "silence", "talking", "conversation", "smile", "smiling", "comfort",
    "trust", "wedding", "ring", "heart", "portrait", "eye contact", "looking",
)

RELATIONSHIP_DOMAINS: frozenset[str] = frozenset({
    "red_flags", "attraction", "scenarios", "love", "relationships", "dating", "breakup",
})

BAD_TITLE_WORDS = (
    "logo", "icon", "flag", "map", "chart", "diagram", "graph", "coat of arms",
    "seal of", "stamp", "signature", "cartoon", "vector", "infographic", "poster",
    "screenshot", "plaque", "signpost", "watermark", "greenscreen", "green screen",
    "template", "subscribe", "background loop", "abstract grid", "abstract",
    "texture", "bokeh", "gradient", "wallpaper", "overlay", "transition",
    "particles", "blurry", "screen saver", "screensaver", "placeholder",
    "neon grid", "stock loop", "vj loop", "visual effects", "pattern",
    "tunnel loop", "glowing dots", "lens flare",
    "costume", "cosplay", "mask", "unkeyed", "chroma key", "meme",
    "asteroid", "planet", "galaxy", "nebula", "rocket", "spaceship", "astronaut",
    "volcano", "lava", "glacier", "octopus", "shark", "dinosaur", "fossil",
    "recipe", "cooking", "bitcoin", "cryptocurrency", "stock market", "spreadsheet",
    "puppy", "kitten", "dog", "cat", "pets", "car race", "traffic jam",
)

HEADERS_UA = {
    "User-Agent": "YouTubeAutomateShortsMedia/2.0 (https://github.com/Am-weal/YouTube-automate-)"
}


def load_used_short_media_keys(history_file: Path = USED_SHORT_MEDIA_FILE) -> set[str]:
    if not history_file.is_file():
        return set()
    try:
        data = json.loads(history_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x).strip() for x in data if str(x).strip()}
    except Exception:
        pass
    return set()


def save_used_short_media_keys(
    keys: list[str] | set[str],
    history_file: Path = USED_SHORT_MEDIA_FILE,
    max_entries: int = MAX_USED_SHORT_MEDIA_KEYS,
) -> None:
    try:
        history_file.parent.mkdir(parents=True, exist_ok=True)
        existing: list[str] = []
        if history_file.is_file():
            try:
                loaded = json.loads(history_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    existing = [str(x).strip() for x in loaded if str(x).strip()]
            except Exception:
                existing = []
        seen = set(existing)
        for k in keys:
            ks = str(k).strip()
            if ks and ks not in seen:
                existing.append(ks)
                seen.add(ks)
        existing = existing[-max_entries:]
        history_file.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", str(text or "").lower())
    return {w for w in words if w not in STOP_WORDS}


def _has_bad_metadata(text: str) -> bool:
    low = str(text or "").lower()
    return any(bad in low for bad in BAD_TITLE_WORDS)


def _violates_forbidden_domains(
    candidate_text: str,
    forbidden_domains: list[str] | tuple[str, ...] = (),
) -> str:
    """Return the matched forbidden-domain keyword (word-boundary match) or empty string."""
    if not forbidden_domains or not candidate_text:
        return ""
    kws = expand_forbidden_keywords(forbidden_domains)
    if not kws:
        return ""
    low = str(candidate_text).lower()
    for kw in sorted(kws, key=len, reverse=True):
        if re.search(rf"\b{re.escape(kw)}\b", low):
            return kw
    return ""


def _relevance_score(
    query: str,
    narration: str,
    candidate_text: str,
    width: int = 0,
    height: int = 0,
    is_video: bool = False,
    main_subject: str = "",
    domain: str = "",
    forbidden_domains: list[str] | tuple[str, ...] = (),
    forbidden_terms: list[str] | tuple[str, ...] = (),
) -> float:
    """Compute a strict domain/relationship-locked relevance score rejecting off-domain filler and prioritizing authentic love/relationship footage."""
    dom_low = str(domain or "").strip().lower()
    is_rel_domain = (not dom_low) or (dom_low in RELATIONSHIP_DOMAINS) or any(w in dom_low for w in ("love", "relat", "date", "flag", "attract", "scenario"))
    if _violates_forbidden_domains(candidate_text, forbidden_domains):
        return -12.0
    if forbidden_terms and candidate_text:
        cand_low = str(candidate_text).lower()
        for ft in forbidden_terms:
            fts = str(ft or "").strip().lower()
            if fts and re.search(rf"\b{re.escape(fts)}\b", cand_low):
                return -12.0
    if _has_bad_metadata(candidate_text):
        return -10.0

    q_toks = _tokenize(query)
    n_toks = _tokenize(narration)
    c_toks = _tokenize(candidate_text)
    if not c_toks:
        return 0.0

    cand_low_full = str(candidate_text or "").lower()
    rel_hits = sum(1 for term in RELATIONSHIP_VISUAL_TERMS if term in cand_low_full)
    if is_rel_domain and rel_hits == 0:
        return -5.0

    # Strict subject lock ONLY when main_subject is a concrete visual entity (not an abstract relationship phrase)
    subj_toks = _tokenize(main_subject)
    abstract_markers = {"intermittent", "reinforcement", "attachment", "dissonance", "breadcrumbing", "stonewalling", "zeigarnik", "sunken", "cost", "distance", "hesitation", "signals", "mixed", "pause"}
    is_abstract_subj = bool(subj_toks) and all(t in abstract_markers for t in subj_toks)
    if subj_toks and not is_abstract_subj and not is_rel_domain:
        specific_subj = {t for t in subj_toks if t not in VAGUE_QUERY_TERMS}
        check_subj = specific_subj if specific_subj else subj_toks
        subj_hits = len(check_subj & c_toks)
        if subj_hits == 0:
            return -5.0
        subj_ratio = subj_hits / max(1, len(check_subj))
    else:
        subj_ratio = (len(subj_toks & c_toks) / max(1, len(subj_toks))) if subj_toks else 0.0

    q_hits = len(q_toks & c_toks)
    n_hits = len(n_toks & c_toks)
    q_ratio = q_hits / max(1, len(q_toks))

    # Require at least one concrete non-vague query word match when query has >= 2 words
    if len(q_toks) >= 2 and q_hits == 0:
        return -2.0
    non_vague_q = {t for t in q_toks if t not in VAGUE_QUERY_TERMS}
    if non_vague_q and len(non_vague_q & c_toks) == 0:
        return -2.5

    score = (q_ratio * 3.8) + (subj_ratio * 1.1) + (min(rel_hits, 4) * 0.45) + (min(n_hits, 4) * 0.35)

    # Prefer portrait / 9:16 assets so vertical Shorts avoid heavy side cropping
    if width > 0 and height > 0:
        if height > width:
            score += 0.85
        elif width == height:
            score += 0.25
        else:
            ratio = width / max(1, height)
            if ratio > 2.2:
                score -= 0.6

    if is_video:
        score += 0.4

    return score


def _probe_video_valid(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < MIN_VIDEO_BYTES:
        return False
    res = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,codec_name",
            "-of", "csv=p=0", str(path),
        ],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and bool((res.stdout or "").strip())


def _normalize_video_for_short(raw_mp4: Path, out_mp4: Path, max_dur_sec: float = 12.0) -> bool:
    """Normalize any stock clip cleanly to muted 1080x1920 H.264 yuv420p @ 30fps."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_mp4.with_suffix(".norm.mp4")
    vf = (
        f"scale={SHORT_W}:{SHORT_H}:force_original_aspect_ratio=increase,"
        f"crop={SHORT_W}:{SHORT_H},setsar=1,fps={SHORT_FPS},"
        "eq=contrast=1.06:saturation=1.08"
    )
    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(raw_mp4),
            "-t", f"{max(3.5, min(14.0, max_dur_sec)):.2f}",
            "-vf", vf,
            "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(tmp_out),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not _probe_video_valid(tmp_out):
        tmp_out.unlink(missing_ok=True)
        return False
    tmp_out.replace(out_mp4)
    return True


def _normalize_image_for_short(raw_bytes: bytes, out_jpg: Path) -> bool:
    """Center-crop and enhance still images cleanly to 1080x1920 JPEG for crisp Ken Burns."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    try:
        from io import BytesIO
        from PIL import Image, ImageEnhance, ImageOps

        img = Image.open(BytesIO(raw_bytes)).convert("RGB")
        if img.width < 320 or img.height < 320:
            return False
        fitted = ImageOps.fit(img, (SHORT_W, SHORT_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
        fitted = ImageEnhance.Contrast(fitted).enhance(1.06)
        fitted = ImageEnhance.Color(fitted).enhance(1.08)
        fitted = ImageEnhance.Sharpness(fitted).enhance(1.10)
        fitted.save(str(out_jpg), format="JPEG", quality=92, optimize=True)
        return out_jpg.is_file() and out_jpg.stat().st_size >= MIN_IMAGE_BYTES
    except ImportError:
        pass
    except Exception:
        return False

    # Pure FFmpeg fallback if Pillow is unavailable
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in_img"
        src.write_bytes(raw_bytes)
        res = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src),
                "-vf", f"scale={SHORT_W}:{SHORT_H}:force_original_aspect_ratio=increase,crop={SHORT_W}:{SHORT_H},setsar=1",
                "-frames:v", "1", "-q:v", "2", str(out_jpg),
            ],
            capture_output=True,
            text=True,
        )
        return res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size >= MIN_IMAGE_BYTES


def _measure_luma_and_edge_energy(media_path: Path, is_video: bool = False) -> tuple[float | None, float | None]:
    """Measure mean luminance (0..255) and simple edge energy (sharpness proxy) via FFmpeg."""
    if not media_path.is_file():
        return None, None
    ss_args = ["-ss", "0.5"] if is_video else []
    # 1. Mean luma via signalstats YAVG
    mean_luma: float | None = None
    try:
        r_luma = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                *ss_args, "-i", str(media_path),
                "-frames:v", "1",
                "-vf", "scale=320:-2,signalstats,metadata=print:file=-",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        m = re.search(r"lavfi\.signalstats\.YAVG=([0-9]+(?:\.[0-9]+)?)", r_luma.stdout or "")
        if m:
            mean_luma = float(m.group(1))
    except Exception:
        mean_luma = None

    # 2. Edge energy (sharpness proxy) via edgedetect + signalstats YAVG
    edge_energy: float | None = None
    try:
        r_edge = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                *ss_args, "-i", str(media_path),
                "-frames:v", "1",
                "-vf", "scale=320:-2,edgedetect=low=0.08:high=0.22:mode=wires,signalstats,metadata=print:file=-",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        m_e = re.search(r"lavfi\.signalstats\.YAVG=([0-9]+(?:\.[0-9]+)?)", r_edge.stdout or "")
        if m_e:
            edge_energy = float(m_e.group(1))
    except Exception:
        edge_energy = None

    return mean_luma, edge_energy


def _is_media_too_dark_or_blurry(media_path: Path, is_video: bool = False) -> tuple[bool, str]:
    """Reject overly dark or flat/blurry/abstract visuals before they enter a Short."""
    luma, edge = _measure_luma_and_edge_energy(media_path, is_video=is_video)
    if luma is not None and luma < MIN_MEAN_LUMA:
        return True, f"too dark (YAVG={luma:.1f} < {MIN_MEAN_LUMA:.1f})"
    if edge is not None and edge < MIN_EDGE_ENERGY:
        return True, f"too blurry or flat (edge={edge:.1f} < {MIN_EDGE_ENERGY:.1f})"
    return False, "ok"


def _find_editorial_font(bold: bool = True) -> str:
    """Locate a crisp sans-serif font on Linux/macOS/Windows for FFmpeg drawtext."""
    candidates = (
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        )
        if bold
        else (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        )
    )
    for fp in candidates:
        if Path(fp).is_file():
            return fp
    return ""


def _esc_drawtext(text: str) -> str:
    s = str(text or "").replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
    return s.replace("\r", " ").replace("\n", "\\n")


def render_subject_labeled_card(
    out_jpg: Path,
    main_subject: str,
    stage_title: str,
    fallback_visual: str,
    match_check: str = "",
    accent_hex: str = "#facc15",
) -> bool:
    """Render a clean 1080x1920 labeled visual/diagram card when no accurate stock clip or shot reuse exists."""
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    bold_font = _find_editorial_font(bold=True)
    reg_font = _find_editorial_font(bold=False) or bold_font
    font_b_arg = f":fontfile={bold_font}" if bold_font else ""
    font_r_arg = f":fontfile={reg_font}" if reg_font else ""

    subj_clean = re.sub(r"\s+", " ", str(main_subject or "KEY SUBJECT").strip()).upper()[:42]
    stage_clean = re.sub(r"\s+", " ", str(stage_title or "VISUAL DIAGRAM").strip()).upper()[:36]
    fb_wrapped = "\n".join(textwrap.wrap(str(fallback_visual or "").strip()[:190], width=30)[:5])
    chk_wrapped = "\n".join(textwrap.wrap(str(match_check or "").strip()[:150], width=36)[:3])

    filters = [
        "drawbox=x=56:y=380:w=968:h=1020:color=#111827@0.92:t=fill",
        f"drawbox=x=56:y=380:w=968:h=1020:color={accent_hex}@0.85:t=4",
        f"drawbox=x=110:y=460:w=140:h=8:color={accent_hex}@1.0:t=fill",
        f"drawtext=text='{_esc_drawtext(subj_clean)}'{font_b_arg}:fontsize=40:fontcolor={accent_hex}:x=110:y=495",
        f"drawtext=text='{_esc_drawtext(stage_clean)}'{font_b_arg}:fontsize=56:fontcolor=white:x=110:y=570",
        "drawbox=x=110:y=665:w=860:h=3:color=#334155@0.95:t=fill",
        "drawtext=text='LABELED VISUAL REFERENCE'" + font_b_arg + ":fontsize=26:fontcolor=#94a3b8:x=110:y=705",
    ]
    if fb_wrapped:
        filters.append(
            f"drawtext=text='{_esc_drawtext(fb_wrapped)}'{font_r_arg}:fontsize=42:fontcolor=#e2e8f0:line_spacing=18:x=110:y=770"
        )
    if chk_wrapped:
        filters.append("drawbox=x=110:y=1145:w=860:h=2:color=#334155@0.9:t=fill")
        filters.append(
            f"drawtext=text='{_esc_drawtext(chk_wrapped)}'{font_r_arg}:fontsize=30:fontcolor=#cbd5e1:line_spacing=12:x=110:y=1185"
        )
    filters.append("vignette=angle=PI/4")

    res = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=#0b1220:s=1080x1920:d=1",
            "-vf", ",".join(filters),
            "-frames:v", "1", "-q:v", "2",
            str(out_jpg),
        ],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and out_jpg.is_file() and out_jpg.stat().st_size >= 8_000


def _download_binary(url: str, max_bytes: int = 45_000_000, timeout: tuple[int, int] = REQUEST_TIMEOUT) -> bytes | None:
    if not url or not url.startswith(("https://", "http://")):
        return None
    try:
        with requests.get(url, headers=HEADERS_UA, timeout=timeout, stream=True) as resp:
            if resp.status_code != 200:
                return None
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_content(chunk_size=128 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            return b"".join(chunks) if chunks else None
    except Exception:
        return None


@dataclass
class ShortMediaContext:
    media_dir: Path
    cache_dir: Path
    used_keys: set[str] = field(default_factory=set)
    global_used_keys: set[str] = field(default_factory=set)
    newly_used_keys: list[str] = field(default_factory=list)
    used_media_history_file: Path = USED_SHORT_MEDIA_FILE
    persist_used_media: bool = True
    run_seed: str = ""
    verified_subject_assets: list[tuple[str, str, str]] = field(default_factory=list)
    ai_state: MediaFallbackState = field(init=False)
    coverr_key: str = field(default_factory=lambda: os.getenv("COVERR_API_KEY", "").strip())
    pexels_key: str = field(default_factory=lambda: os.getenv("PEXELS_API_KEY", "").strip())
    pixabay_key: str = field(default_factory=lambda: os.getenv("PIXABAY_API_KEY", "").strip())
    coverr_disabled: bool = False
    pexels_disabled: bool = False
    pixabay_disabled: bool = False
    log_fn: Callable[[str], None] = field(default=lambda msg: print(msg, flush=True))

    def __post_init__(self) -> None:
        self.media_dir = Path(self.media_dir)
        self.cache_dir = Path(self.cache_dir)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ai_state = MediaFallbackState(cache_dir=self.cache_dir, _log_fn=self.log_fn)
        if not self.global_used_keys and self.persist_used_media:
            self.global_used_keys = load_used_short_media_keys(self.used_media_history_file)

    def mark_key_used(self, key: str) -> None:
        ks = str(key or "").strip()
        if not ks:
            return
        self.used_keys.add(ks)
        self.global_used_keys.add(ks)
        self.newly_used_keys.append(ks)
        if self.persist_used_media:
            save_used_short_media_keys([ks], history_file=self.used_media_history_file)

    def log(self, msg: str) -> None:
        self.log_fn(msg)


def _search_coverr_videos(ctx: ShortMediaContext, query: str) -> list[dict[str, Any]]:
    if not ctx.coverr_key or ctx.coverr_disabled:
        return []
    out: list[dict[str, Any]] = []
    for orient_filter in ("is_vertical:true", "-is_vertical:true"):
        try:
            resp = requests.get(
                "https://api.coverr.co/videos",
                params={"query": query, "page_size": 10, "urls": "true", "filter": orient_filter},
                headers={"x-api-key": ctx.coverr_key, **HEADERS_UA},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code in (401, 403):
                ctx.log(f"  [coverr] HTTP {resp.status_code}; disabling Coverr for this run.")
                ctx.coverr_disabled = True
                return out
            if resp.status_code != 200:
                continue
            hits = (resp.json() or {}).get("hits") or []
            for h in hits:
                if not isinstance(h, dict):
                    continue
                vid_id = str(h.get("id") or "").strip()
                if not vid_id:
                    continue
                urls = h.get("urls") if isinstance(h.get("urls"), dict) else {}
                mp4_url = str(urls.get("mp4") or urls.get("mp4_download") or urls.get("mp4_preview") or "").strip()
                if not mp4_url.startswith("http"):
                    continue
                is_vert = orient_filter == "is_vertical:true" or bool(h.get("is_vertical"))
                tags = h.get("tags") if isinstance(h.get("tags"), list) else []
                text = f"{h.get('title', '')} {h.get('description', '')} {' '.join(str(t) for t in tags)}"
                out.append({
                    "key": f"coverr_v:{vid_id}",
                    "provider": "coverr",
                    "type": "video",
                    "url": mp4_url,
                    "text": text,
                    "width": 1080 if is_vert else 1920,
                    "height": 1920 if is_vert else 1080,
                })
        except Exception:
            continue
        if len(out) >= 6:
            break
    return out


def _search_pexels_videos(ctx: ShortMediaContext, query: str) -> list[dict[str, Any]]:
    if not ctx.pexels_key or ctx.pexels_disabled:
        return []
    out: list[dict[str, Any]] = []
    for orient in ("portrait", "landscape"):
        try:
            resp = requests.get(
                "https://api.pexels.com/videos/search",
                params={"query": query, "orientation": orient, "per_page": 10},
                headers={"Authorization": ctx.pexels_key, **HEADERS_UA},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code in (401, 403):
                ctx.log(f"  [pexels] HTTP {resp.status_code}; disabling Pexels for this run.")
                ctx.pexels_disabled = True
                return out
            if resp.status_code != 200:
                continue
            videos = (resp.json() or {}).get("videos") or []
            for v in videos:
                if not isinstance(v, dict):
                    continue
                vid_id = str(v.get("id") or "").strip()
                files = [f for f in (v.get("video_files") or []) if isinstance(f, dict) and f.get("file_type") == "video/mp4"]
                if not vid_id or not files:
                    continue
                # Pick crisp HD file around 720p-1080p (not giant 4K files that waste time/RAM)
                def _file_rank(f: dict[str, Any]) -> tuple[int, int]:
                    w = int(f.get("width") or 0)
                    h = int(f.get("height") or 0)
                    mx = max(w, h)
                    good_res = 0 if 720 <= mx <= 1920 else 1
                    return (good_res, abs(mx - 1280))
                files.sort(key=_file_rank)
                best = files[0]
                link = str(best.get("link") or "").strip()
                if not link.startswith("http"):
                    continue
                slug_txt = str(v.get("url") or "").replace("-", " ").replace("/", " ")
                tags_txt = f"{v.get('title', '')} {slug_txt}"
                out.append({
                    "key": f"pexels_v:{vid_id}",
                    "provider": "pexels",
                    "type": "video",
                    "url": link,
                    "text": tags_txt,
                    "width": int(best.get("width") or v.get("width") or 0),
                    "height": int(best.get("height") or v.get("height") or 0),
                })
        except Exception:
            continue
        if len(out) >= 6:
            break
    return out


def _search_pixabay_videos(ctx: ShortMediaContext, query: str) -> list[dict[str, Any]]:
    if not ctx.pixabay_key or ctx.pixabay_disabled:
        return []
    out: list[dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": ctx.pixabay_key, "q": query, "per_page": 10, "safesearch": "true"},
            headers=HEADERS_UA,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code in (401, 403):
            ctx.log(f"  [pixabay] HTTP {resp.status_code}; disabling Pixabay for this run.")
            ctx.pixabay_disabled = True
            return []
        if resp.status_code != 200:
            return []
        for h in ((resp.json() or {}).get("hits") or []):
            if not isinstance(h, dict):
                continue
            vid_id = str(h.get("id") or "").strip()
            vids = h.get("videos") if isinstance(h.get("videos"), dict) else {}
            chosen = vids.get("medium") or vids.get("large") or vids.get("small") or {}
            url = str(chosen.get("url") or "").strip()
            if not vid_id or not url.startswith("http"):
                continue
            out.append({
                "key": f"pixabay_v:{vid_id}",
                "provider": "pixabay",
                "type": "video",
                "url": url,
                "text": str(h.get("tags") or ""),
                "width": int(chosen.get("width") or 0),
                "height": int(chosen.get("height") or 0),
            })
    except Exception:
        return []
    return out


def _search_wikimedia_images(query: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrlimit": 12,
                "gsrsearch": f"{query} filetype:bitmap",
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": 1440,
            },
            headers=HEADERS_UA,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        pages = ((resp.json() or {}).get("query") or {}).get("pages") or {}
        for pg in pages.values():
            title = str(pg.get("title") or "").replace("File:", "")
            info = (pg.get("imageinfo") or [{}])[0]
            mime = str(info.get("mime") or "").lower()
            w = int(info.get("width") or 0)
            h = int(info.get("height") or 0)
            if ("jpeg" not in mime and "png" not in mime and "webp" not in mime) or w < 640 or h < 480:
                continue
            ext = info.get("extmetadata") or {}
            desc = re.sub(r"<[^>]+>", " ", str((ext.get("ImageDescription") or {}).get("value") or ""))
            url = str(info.get("thumburl") or info.get("url") or "").strip()
            if not url.startswith("http"):
                continue
            out.append({
                "key": f"wikimedia_i:{hashlib.sha1(url.encode()).hexdigest()[:14]}",
                "provider": "wikimedia",
                "type": "image",
                "url": url,
                "text": f"{title} {desc[:200]}",
                "width": w,
                "height": h,
            })
    except Exception:
        return []
    return out


def _search_nasa_images(query: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://images-api.nasa.gov/search",
            params={"q": query, "media_type": "image", "page_size": 10},
            headers=HEADERS_UA,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        items = ((resp.json() or {}).get("collection") or {}).get("items") or []
        for it in items:
            meta = (it.get("data") or [{}])[0]
            nasa_id = str(meta.get("nasa_id") or "").strip()
            title = str(meta.get("title") or "")
            desc = str(meta.get("description") or "")[:240]
            img_url = ""
            for lk in (it.get("links") or []):
                if lk.get("render") == "image" and str(lk.get("href") or "").startswith("http"):
                    img_url = str(lk["href"])
                    break
            if not nasa_id or not img_url:
                continue
            out.append({
                "key": f"nasa_i:{nasa_id}",
                "provider": "nasa",
                "type": "image",
                "url": img_url,
                "text": f"{title} {desc}",
                "width": 1280,
                "height": 720,
            })
    except Exception:
        return []
    return out


def _search_pexels_images(ctx: ShortMediaContext, query: str) -> list[dict[str, Any]]:
    if not ctx.pexels_key or ctx.pexels_disabled:
        return []
    out: list[dict[str, Any]] = []
    for orient in ("portrait", "landscape"):
        try:
            resp = requests.get(
                "https://api.pexels.com/v1/search",
                params={"query": query, "orientation": orient, "per_page": 10},
                headers={"Authorization": ctx.pexels_key, **HEADERS_UA},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                continue
            for p in ((resp.json() or {}).get("photos") or []):
                pid = str(p.get("id") or "").strip()
                src = p.get("src") or {}
                url = str(src.get("large2x") or src.get("large") or src.get("original") or "").strip()
                if not pid or not url.startswith("http"):
                    continue
                out.append({
                    "key": f"pexels_i:{pid}",
                    "provider": "pexels",
                    "type": "image",
                    "url": url,
                    "text": str(p.get("alt") or ""),
                    "width": int(p.get("width") or 0),
                    "height": int(p.get("height") or 0),
                })
        except Exception:
            continue
        if len(out) >= 6:
            break
    return out


def _search_pixabay_images(ctx: ShortMediaContext, query: str) -> list[dict[str, Any]]:
    if not ctx.pixabay_key or ctx.pixabay_disabled:
        return []
    out: list[dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://pixabay.com/api/",
            params={"key": ctx.pixabay_key, "q": query, "image_type": "photo", "safesearch": "true", "per_page": 10},
            headers=HEADERS_UA,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        for h in ((resp.json() or {}).get("hits") or []):
            hid = str(h.get("id") or "").strip()
            url = str(h.get("largeImageURL") or h.get("webformatURL") or "").strip()
            if not hid or not url.startswith("http"):
                continue
            out.append({
                "key": f"pixabay_i:{hid}",
                "provider": "pixabay",
                "type": "image",
                "url": url,
                "text": str(h.get("tags") or ""),
                "width": int(h.get("imageWidth") or 0),
                "height": int(h.get("imageHeight") or 0),
            })
    except Exception:
        return []
    return out


def _materialize_candidate(ctx: ShortMediaContext, cand: dict[str, Any], beat_idx: int, duration_sec: float) -> tuple[str, str, str] | None:
    """Download, verify brightness/sharpness, and normalize a chosen video or image into remotion/public/media/."""
    data = _download_binary(cand["url"])
    if not data:
        return None
    if cand["type"] == "video":
        if len(data) < MIN_VIDEO_BYTES:
            return None
        dest = ctx.media_dir / f"auto_beat_{beat_idx:02d}_{cand['provider']}.mp4"
        with tempfile.TemporaryDirectory() as td:
            raw_mp4 = Path(td) / "raw.mp4"
            raw_mp4.write_bytes(data)
            if not _normalize_video_for_short(raw_mp4, dest, max_dur_sec=duration_sec + 1.0):
                return None
        bad, reason = _is_media_too_dark_or_blurry(dest, is_video=True)
        if bad:
            ctx.log(f"  [Beat {beat_idx}] Rejected {cand['provider']} video ({reason}).")
            dest.unlink(missing_ok=True)
            return None
        return "video", f"public/media/{dest.name}", cand["provider"]

    if len(data) < MIN_IMAGE_BYTES:
        return None
    dest = ctx.media_dir / f"auto_beat_{beat_idx:02d}_{cand['provider']}.jpg"
    if not _normalize_image_for_short(data, dest):
        return None
    bad, reason = _is_media_too_dark_or_blurry(dest, is_video=False)
    if bad:
        ctx.log(f"  [Beat {beat_idx}] Rejected {cand['provider']} image ({reason}).")
        dest.unlink(missing_ok=True)
        return None
    return "image", f"public/media/{dest.name}", cand["provider"]


def _try_ai_image(ctx: ShortMediaContext, prompt: str, beat_idx: int, cloudflare_only: bool = False) -> tuple[str, str, str] | None:
    """Generate a tailored vertical 9:16 B-roll image via Cloudflare Workers AI (or FluxNote -> Pollinations)."""
    full_prompt = (
        f"Vertical 9:16 ultra-sharp photorealistic documentary photography: {prompt.strip()}. "
        "Bright clear natural lighting, rich depth of field, crystal-clear single subject, "
        "zero text, zero watermarks, zero logos."
    )
    hit = (
        fetch_cloudflare_image(prompt=full_prompt, aspect_ratio="9:16", state=ctx.ai_state)
        if cloudflare_only
        else resolve_ai_fallback(prompt=full_prompt, aspect_ratio="9:16", state=ctx.ai_state)
    )
    if not hit:
        return None
    src_path = Path(hit["path"])
    if not src_path.is_file():
        return None
    dest = ctx.media_dir / f"auto_beat_{beat_idx:02d}_{hit['source']}.jpg"
    if not _normalize_image_for_short(src_path.read_bytes(), dest):
        return None
    bad, reason = _is_media_too_dark_or_blurry(dest, is_video=False)
    if bad:
        ctx.log(f"  [Beat {beat_idx}] Rejected {hit['source']} AI image ({reason}).")
        dest.unlink(missing_ok=True)
        return None
    return "image", f"public/media/{dest.name}", str(hit["source"])


def _pick_best_from_candidates(
    ctx: ShortMediaContext,
    candidates: list[dict[str, Any]],
    query: str,
    narration: str,
    beat_idx: int,
    duration_sec: float,
    min_score: float = 1.85,
    main_subject: str = "",
    domain: str = "",
    forbidden_domains: list[str] | tuple[str, ...] = (),
    forbidden_terms: list[str] | tuple[str, ...] = (),
) -> tuple[str, str, str] | None:
    fresh_scored: list[tuple[float, dict[str, Any]]] = []
    reused_scored: list[tuple[float, dict[str, Any]]] = []
    rejected_forbidden = 0
    rejected_entity = 0
    for c in candidates:
        if c["key"] in ctx.used_keys:
            continue
        sc = _relevance_score(
            query=query,
            narration=narration,
            candidate_text=c["text"],
            width=int(c.get("width") or 0),
            height=int(c.get("height") or 0),
            is_video=c["type"] == "video",
            main_subject=main_subject,
            domain=domain,
            forbidden_domains=forbidden_domains,
            forbidden_terms=forbidden_terms,
        )
        if sc == -12.0:
            rejected_forbidden += 1
            continue
        if sc == -5.0:
            rejected_entity += 1
            continue
        if sc >= min_score:
            if c["key"] in ctx.global_used_keys:
                reused_scored.append((sc, c))
            else:
                fresh_scored.append((sc, c))
    if (rejected_forbidden or rejected_entity) and not fresh_scored and not reused_scored:
        ctx.log(
            f"  [Beat {beat_idx}] Discarded {rejected_forbidden} forbidden-domain and "
            f"{rejected_entity} non-relationship candidate(s) for '{main_subject or query}'."
        )
    # ALWAYS prefer fresh clips NEVER used in any previous Short!
    # Add mild random variation among the top 8 strong matches so every Short looks totally different.
    import random
    rng = random.Random(f"{ctx.run_seed}|{beat_idx}|{query}") if ctx.run_seed else random.SystemRandom()
    pool = fresh_scored if fresh_scored else reused_scored
    if not fresh_scored and reused_scored:
        ctx.log(f"  [Beat {beat_idx}] All matching clips were in cross-video history; using least-stale fallback.")
    pool.sort(key=lambda pair: pair[0], reverse=True)
    top_slice = pool[:8]
    rng.shuffle(top_slice)
    top_slice.sort(key=lambda pair: pair[0] + rng.uniform(-0.35, 0.35), reverse=True)
    for sc, cand in top_slice:
        res = _materialize_candidate(ctx, cand, beat_idx, duration_sec)
        if res is not None:
            ctx.mark_key_used(cand["key"])
            ctx.log(f"  [Beat {beat_idx}] Matched fresh {cand['provider']} {cand['type']} (score={sc:.2f}) -> {res[1]}")
            return res
    return None


def _simplify_video_query(query: str, main_subject: str = "") -> str:
    """Keep the exact main subject anchored with 1 concrete action/feature word — never vague single-word filler."""
    subj = str(main_subject or "").strip()
    if subj:
        return ensure_subject_locked_query(query, subj, fallback_mode=True)
    tokens = [w for w in re.findall(r"[a-zA-Z0-9]{3,}", query) if w.lower() not in STOP_WORDS]
    non_vague = [w for w in tokens if w.lower() not in VAGUE_QUERY_TERMS]
    if len(tokens) >= 2 and non_vague:
        return " ".join(tokens[:3])
    return ""


def _record_verified_asset(ctx: ShortMediaContext, res: tuple[str, str, str]) -> None:
    m_type, m_url, m_prov = res
    if m_prov.startswith(("reused_", "labeled_card")):
        return
    if not any(existing_url == m_url for _, existing_url, _ in ctx.verified_subject_assets):
        ctx.verified_subject_assets.append(res)


def resolve_beat_media(
    ctx: ShortMediaContext,
    beat: dict[str, Any],
    beat_idx: int,
    topic: str = "",
    main_subject: str = "",
    domain: str = "",
    forbidden_domains: list[str] | tuple[str, ...] | None = None,
) -> tuple[str, str, str] | None:
    """Resolve strictly domain- and entity-locked B-roll. Never inserts random filler footage:
    if no accurate clip/image/AI shot succeeds, reuses a clean verified shot of the main subject
    (or returns None so caller generates a labeled subject diagram card).
    """
    subject = str(main_subject or beat.get("required_entity") or beat.get("mainSubject") or infer_main_subject(topic)).strip()
    locked_domain = str(domain or beat.get("domain") or infer_short_domain(topic)).strip()
    if forbidden_domains is None:
        raw_fb_doms = beat.get("forbidden_domains")
        if isinstance(raw_fb_doms, (list, tuple)) and raw_fb_doms:
            locked_forbidden = [str(d).strip().lower() for d in raw_fb_doms if str(d).strip()]
        else:
            locked_forbidden = default_forbidden_domains(locked_domain)
    else:
        locked_forbidden = [str(d).strip().lower() for d in forbidden_domains if str(d).strip()]
    raw_fb_terms = beat.get("forbidden_terms") or beat.get("forbiddenTerms") or beat.get("reject_if_any") or ()
    beat_forbidden_terms = [str(t).strip().lower() for t in raw_fb_terms if str(t).strip()] if isinstance(raw_fb_terms, (list, tuple)) else []
    raw_query = str(beat.get("visual_query") or beat.get("searchQuery") or beat.get("visualQuery") or "").strip() or str(beat.get("stageTitle") or topic).strip()
    raw_fb = str(beat.get("fallbackQuery") or "").strip()
    query = ensure_subject_locked_query(raw_query, subject, action_hint=str(beat.get("stageTitle") or ""))
    fallback_query = ensure_subject_locked_query(raw_fb or raw_query, subject, action_hint=str(beat.get("stageTitle") or ""), fallback_mode=True)
    simple_query = _simplify_video_query(fallback_query or query, main_subject=subject)
    narration = str(beat.get("narration") or "").strip()
    ai_prompt = str(beat.get("aiPrompt") or beat.get("flowPrompt") or f"{subject}: {narration}").strip()
    if subject and subject.lower() not in ai_prompt.lower():
        ai_prompt = f"{subject}. {ai_prompt}"
    pref = str(beat.get("mediaPreference") or "video").strip().lower()
    duration_sec = float(beat.get("durationSec") or 9.0)

    queries: list[str] = []
    for q in (query, fallback_query, simple_query):
        if not q or is_vague_query(q):
            continue
        if q.lower() not in {x.lower() for x in queries}:
            queries.append(q)

    # 1. STRICT DOMAIN/ENTITY-LOCKED VIDEO-FIRST PASS (Coverr, Pexels Videos, Pixabay Videos)
    strict_video_min = 2.1 if pref == "ai" else 1.85
    video_cache: list[tuple[str, list[dict[str, Any]]]] = []
    for q in queries[:2]:
        v_cands: list[dict[str, Any]] = []
        v_cands.extend(_search_coverr_videos(ctx, q))
        v_cands.extend(_search_pexels_videos(ctx, q))
        v_cands.extend(_search_pixabay_videos(ctx, q))
        video_cache.append((q, v_cands))
        hit = _pick_best_from_candidates(
            ctx, v_cands, q, narration, beat_idx, duration_sec,
            min_score=strict_video_min, main_subject=subject,
            domain=locked_domain, forbidden_domains=locked_forbidden,
            forbidden_terms=beat_forbidden_terms,
        )
        if hit is not None:
            _record_verified_asset(ctx, hit)
            return hit

    # 2. SECOND DOMAIN/ENTITY-LOCKED VIDEO PASS (still requires required_entity + zero forbidden domains)
    if pref != "ai":
        for q, v_cands in video_cache:
            hit = _pick_best_from_candidates(
                ctx, v_cands, q, narration, beat_idx, duration_sec,
                min_score=1.65, main_subject=subject,
                domain=locked_domain, forbidden_domains=locked_forbidden,
                forbidden_terms=beat_forbidden_terms,
            )
            if hit is not None:
                _record_verified_asset(ctx, hit)
                return hit

    # 3. Cloudflare Workers AI exact custom 9:16 B-roll depicting the exact subject + beat action
    if has_cloudflare_configured() and not ctx.ai_state.cloudflare_disabled:
        cf_hit = _try_ai_image(ctx, ai_prompt, beat_idx, cloudflare_only=True)
        if cf_hit is not None:
            ctx.log(f"  [Beat {beat_idx}] No strict stock video match -> generated Cloudflare Workers AI B-roll -> {cf_hit[1]}")
            _record_verified_asset(ctx, cf_hit)
            return cf_hit

    # 4. Curated high-res photo sources strictly locked to love/relationship visuals (Pexels, Pixabay, Wikimedia; NO NASA for relationships!)
    dom_low = str(locked_domain or "").strip().lower()
    is_rel_dom = (not dom_low) or (dom_low in RELATIONSHIP_DOMAINS) or any(w in dom_low for w in ("love", "relat", "date", "flag", "attract", "scenario"))
    for q in queries[:2]:
        i_cands: list[dict[str, Any]] = []
        i_cands.extend(_search_pexels_images(ctx, q))
        i_cands.extend(_search_pixabay_images(ctx, q))
        i_cands.extend(_search_wikimedia_images(q))
        if not is_rel_dom:
            i_cands.extend(_search_nasa_images(q))
        hit = _pick_best_from_candidates(
            ctx, i_cands, q, narration, beat_idx, duration_sec,
            min_score=1.75, main_subject=subject,
            domain=locked_domain, forbidden_domains=locked_forbidden,
            forbidden_terms=beat_forbidden_terms,
        )
        if hit is not None:
            _record_verified_asset(ctx, hit)
            return hit

    # 5. Custom AI image tailored to this exact beat (Cloudflare Workers AI -> FluxNote -> Pollinations)
    ai_hit = _try_ai_image(ctx, ai_prompt, beat_idx)
    if ai_hit is not None:
        ctx.log(f"  [Beat {beat_idx}] Generated {ai_hit[2]} AI image -> {ai_hit[1]}")
        _record_verified_asset(ctx, ai_hit)
        return ai_hit

    # 6. Subject-accurate fallback: reuse a clean verified shot of the main subject (with alternate zoom/pan)
    # rather than inserting unrelated random filler footage.
    if ctx.verified_subject_assets:
        pick_idx = (beat_idx - 1) % len(ctx.verified_subject_assets)
        reused_type, reused_url, orig_prov = ctx.verified_subject_assets[pick_idx]
        ctx.log(f"  [Beat {beat_idx}] No new verified clip -> reusing clean '{orig_prov}' shot of '{subject}' -> {reused_url}")
        return reused_type, reused_url, f"reused_{orig_prov}"

    return None
