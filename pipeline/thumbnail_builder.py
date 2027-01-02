#!/usr/bin/env python3
"""
Shared high-CTR thumbnail and engaging YouTube description builder for BOTH
long-form documentaries (1280x720, 16:9) and YouTube Shorts (1080x1920, 9:16).

Visual theme:
  Dramatic Earth phenomena, space rocks/asteroids, solar storms, volcanoes,
  nebulae, black holes, and chaotic planets fetched from free public APIs
  (NASA Images API -> Wikimedia Commons -> Pexels/Pixabay if keys exist),
  with a deterministic dramatic FFmpeg space-planet fallback when offline.

Zero paid APIs required. Outputs JPEG strictly <= 2 MB (YouTube API limit).
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

MAX_THUMB_BYTES = 1_950_000

COSMIC_EARTH_QUERIES: tuple[str, ...] = (
    "couple silhouette twilight moody",
    "woman looking at phone night",
    "two people sitting apart cafe",
    "emotional couple argument window light",
    "lonely person rainy window night",
    "holding hands close up warm light",
    "man checking smartphone dark room",
    "couple walking away city street dusk",
    "thoughtful woman window evening light",
    "couple silent dinner table shadows",
    "phone glowing night bedroom pillow",
    "silhouette couple distance sunset",
)

STOP_WORDS = {
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "and", "or",
    "by", "with", "from", "into", "is", "are", "was", "were", "that", "this",
    "these", "those", "how", "why", "what", "when", "where", "until", "before",
    "after", "about", "its", "it", "their", "one", "your", "you", "no", "not",
    "there", "here", "very", "just", "really", "than", "then", "will", "would",
}

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSans-Bold.ttf",
)


def _find_bold_font() -> str | None:
    for p in FONT_CANDIDATES:
        if Path(p).is_file():
            return p
    return None


def _pick_cosmic_queries(title: str, count: int = 4) -> list[str]:
    seed = int(hashlib.sha256(title.encode("utf-8", errors="ignore")).hexdigest()[:8], 16)
    total = len(COSMIC_EARTH_QUERIES)
    start = seed % total
    return [COSMIC_EARTH_QUERIES[(start + i * 3) % total] for i in range(min(count, total))]


def _extract_hook_words(title: str, max_words: int = 3) -> str:
    """Turn a video title into a punchy 2-3 word uppercase thumbnail hook without dangling words."""
    clean = re.sub(r"#\w+", "", str(title or "")).strip()
    clean = re.sub(r"[:|—–\-]+", " ", clean)
    clean = re.sub(r"[^\w\s'!?]", "", clean)
    tokens = [t for t in clean.split() if t]
    if not tokens:
        return "LOVE TRUTH"
    strong = [t for t in tokens if t.lower() not in STOP_WORDS]
    picked = strong[:max_words] if len(strong) >= 2 else tokens[:max_words]
    # Keep whole words only so nothing ever gets sliced mid-letter
    out_words: list[str] = []
    for w in picked:
        cand = " ".join([*out_words, w]).upper()
        if out_words and len(cand) > 22:
            break
        out_words.append(w.upper())
    return " ".join(out_words).strip() or "LOVE TRUTH"


def _download_image_bytes(url: str, timeout: int = 18) -> bytes | None:
    if not url:
        return None
    try:
        import requests
        headers = {
            "User-Agent": "YouTubeAutomateThumbBuilder/1.0 (https://github.com/boboike/YouTube-automate-)",
            "Accept": "image/jpeg,image/png,image/webp,image/*,*/*;q=0.8",
        }
        resp = requests.get(url, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return None
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "image" not in ctype and not url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            return None
        if len(resp.content) < 12_000:
            return None
        return resp.content
    except Exception:
        return None


def _fetch_nasa_cosmic_image(query: str, seed_idx: int) -> bytes | None:
    try:
        import requests
        resp = requests.get(
            "https://images-api.nasa.gov/search",
            params={"q": query, "media_type": "image", "page_size": 12},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        items = ((resp.json() or {}).get("collection") or {}).get("items") or []
        urls: list[str] = []
        for it in items:
            meta = (it.get("data") or [{}])[0]
            txt = f"{meta.get('title', '')} {meta.get('description', '')}".lower()
            if any(bad in txt for bad in ("diagram", "chart", "logo", "patch", "badge", "text", "portrait", "press", "meeting")):
                continue
            links = it.get("links") or []
            for lk in links:
                href = str(lk.get("href") or "")
                if href and lk.get("render") == "image":
                    urls.append(href)
                    break
        if not urls:
            return None
        for offset in range(min(4, len(urls))):
            data = _download_image_bytes(urls[(seed_idx + offset) % len(urls)])
            if data:
                return data
    except Exception:
        return None
    return None


def _fetch_wikimedia_cosmic_image(query: str, seed_idx: int) -> bytes | None:
    try:
        import requests
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrlimit": 10,
                "gsrsearch": f"{query} filetype:bitmap",
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "iiurlwidth": 1600,
            },
            headers={"User-Agent": "YouTubeAutomateThumbBuilder/1.0 (documentary thumbnail)"},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        pages = ((resp.json() or {}).get("query") or {}).get("pages") or {}
        urls: list[str] = []
        for pg in pages.values():
            title_l = str(pg.get("title") or "").lower()
            if any(bad in title_l for bad in ("map", "diagram", "chart", "logo", "flag", "stamp", "svg", "icon")):
                continue
            info = (pg.get("imageinfo") or [{}])[0]
            mime = str(info.get("mime") or "").lower()
            w = int(info.get("width") or 0)
            h = int(info.get("height") or 0)
            if "jpeg" not in mime and "png" not in mime:
                continue
            if w < 640 or h < 480:
                continue
            u = str(info.get("thumburl") or info.get("url") or "")
            if u:
                urls.append(u)
        if not urls:
            return None
        for offset in range(min(4, len(urls))):
            data = _download_image_bytes(urls[(seed_idx + offset) % len(urls)])
            if data:
                return data
    except Exception:
        return None
    return None


def _fetch_pexels_cosmic_image(query: str, seed_idx: int) -> bytes | None:
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        import requests
        resp = requests.get(
            "https://api.pexels.com/v1/search",
            params={"query": query, "per_page": 10},
            headers={"Authorization": api_key},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        photos = (resp.json() or {}).get("photos") or []
        if not photos:
            return None
        for offset in range(min(4, len(photos))):
            src = (photos[(seed_idx + offset) % len(photos)].get("src") or {})
            u = str(src.get("large2x") or src.get("large") or src.get("original") or "")
            data = _download_image_bytes(u)
            if data:
                return data
    except Exception:
        return None
    return None


def _fetch_pixabay_cosmic_image(query: str, seed_idx: int) -> bytes | None:
    api_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        import requests
        resp = requests.get(
            "https://pixabay.com/api/",
            params={"key": api_key, "q": query, "image_type": "photo", "safesearch": "true", "per_page": 10},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        hits = (resp.json() or {}).get("hits") or []
        if not hits:
            return None
        for offset in range(min(4, len(hits))):
            u = str(hits[(seed_idx + offset) % len(hits)].get("largeImageURL") or "")
            data = _download_image_bytes(u)
            if data:
                return data
    except Exception:
        return None
    return None


def _fetch_cloudflare_cosmic_image(title: str, width: int = 1280, height: int = 720) -> bytes | None:
    """Generate a dramatic chaotic Earth/space-rock/planet image via Cloudflare Workers AI (env vars only)."""
    import base64

    account_id = (os.getenv("CF_ACCOUNT_ID") or os.getenv("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    api_token = (os.getenv("CF_API_TOKEN") or os.getenv("CLOUDFLARE_API_TOKEN") or "").strip()
    if not account_id or not api_token:
        return None
    if not re.match(r"^[a-f0-9]{16,64}$", account_id, flags=re.IGNORECASE):
        return None

    clean_title = re.sub(r"#\w+", "", str(title or "")).strip()
    orient = "vertical 9:16" if height > width else "widescreen 16:9"
    prompt = (
        f"Ultra-dramatic photorealistic cinematic {orient} emotional relationship scene inspired by '{clean_title}': "
        "moody twilight window light, subtle emotional distance between two silhouettes, soft rim lighting, "
        "intimate shallow depth of field, muted warm amber and deep slate blue tones, "
        "editorial film photography aesthetic, zero text, zero watermarks, zero logos."
    )
    try:
        import requests

        headers = {"Authorization": f"Bearer {api_token}"}
        for model_id in ("@cf/black-forest-labs/flux-1-schnell", "@cf/black-forest-labs/flux-2-dev"):
            url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model_id}"
            try:
                if model_id.endswith("flux-2-dev"):
                    resp = requests.post(
                        url,
                        headers=headers,
                        files={
                            "prompt": (None, prompt),
                            "width": (None, str(min(1280, max(512, (width // 32) * 32)))),
                            "height": (None, str(min(1280, max(512, (height // 32) * 32)))),
                            "steps": (None, "16"),
                        },
                        timeout=75,
                    )
                else:
                    resp = requests.post(
                        url,
                        headers={**headers, "Content-Type": "application/json"},
                        json={"prompt": prompt, "num_steps": 6},
                        timeout=60,
                    )
                if resp.status_code != 200:
                    continue
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if ctype.startswith("image/") and len(resp.content) > 12_000:
                    return resp.content
                data = resp.json() or {}
                raw_b64 = ((data.get("result") or {}).get("image")) or data.get("image") or ""
                if isinstance(raw_b64, str) and raw_b64:
                    if raw_b64.startswith("data:") and "," in raw_b64:
                        raw_b64 = raw_b64.split(",", 1)[1]
                    decoded = base64.b64decode(raw_b64)
                    if len(decoded) > 12_000:
                        return decoded
            except Exception:
                continue
    except Exception:
        return None
    return None


def fetch_dramatic_space_background(title: str, width: int = 1280, height: int = 720) -> bytes | None:
    """Try Cloudflare Workers AI first (if configured), then free Pexels/Pixabay/Wikimedia stock APIs."""
    cf_img = _fetch_cloudflare_cosmic_image(title, width=width, height=height)
    if cf_img:
        return cf_img

    seed_idx = int(hashlib.sha256(title.encode("utf-8", errors="ignore")).hexdigest()[:6], 16)
    queries = _pick_cosmic_queries(title, count=4)
    for q in queries:
        for fn in (
            _fetch_pexels_cosmic_image,
            _fetch_pixabay_cosmic_image,
            _fetch_wikimedia_cosmic_image,
        ):
            data = fn(q, seed_idx)
            if data:
                return data
    return None


def _render_procedural_space_bg(out_path: Path, width: int, height: int) -> None:
    """Offline FFmpeg fallback: dramatic glowing planet limb + fiery solar-storm horizon + deep space."""
    cx = width * 0.62 if width >= height else width * 0.50
    cy = height * 1.18 if width >= height else height * 0.96
    r = min(width, height) * (0.95 if width >= height else 0.78)
    vf = (
        f"geq="
        f"r='clip(10 + 18*pow(max(0\\,1-abs(hypot(X-{cx:.0f}\\,Y-{cy:.0f})-{r:.0f})/260)\\,2.2)"
        f" + 225*exp(-pow((hypot(X-{cx:.0f}\\,Y-{cy:.0f})-{r:.0f})/75\\,2))"
        f" + if(lt(hypot(X-{cx:.0f}\\,Y-{cy:.0f})\\,{r:.0f})\\,18*sin(X/55)*cos(Y/48)+26\\,0)"
        f" + if(gt(random(1)\\,0.9975)\\,230\\,0)\\,0\\,255)':"
        f"g='clip(8 + 90*exp(-pow((hypot(X-{cx:.0f}\\,Y-{cy:.0f})-{r:.0f})/52\\,2))"
        f" + if(lt(hypot(X-{cx:.0f}\\,Y-{cy:.0f})\\,{r:.0f})\\,10*sin(X/42)+12\\,0)"
        f" + if(gt(random(2)\\,0.9975)\\,215\\,0)\\,0\\,255)':"
        f"b='clip(22 + 38*exp(-pow((hypot(X-{cx:.0f}\\,Y-{cy:.0f})-{r:.0f})/150\\,2))"
        f" + if(lt(hypot(X-{cx:.0f}\\,Y-{cy:.0f})\\,{r:.0f})\\,24+16*cos(Y/60)\\,0)"
        f" + if(gt(random(3)\\,0.9975)\\,255\\,0)\\,0\\,255)',"
        "vignette=angle=PI/3.2"
    )
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=#05070e:s={width}x{height}:d=1",
            "-vf", vf,
            "-frames:v", "1", "-q:v", "2", str(out_path),
        ],
        check=True,
    )


def _wrap_hook_lines(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        cand = " ".join([*cur, w])
        if cur and len(cand) > max_chars:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines[:3]


def _compose_with_pillow(
    raw_bytes: bytes | None,
    out_path: Path,
    hook_text: str,
    width: int,
    height: int,
    kicker: str,
    style_variant: dict[str, Any] | None = None,
) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
    except ImportError:
        return False

    sv = style_variant or {}
    badge_bg = tuple(sv.get("badgeBg") or (220, 38, 38, 245))
    badge_fg = tuple(sv.get("badgeFg") or (255, 255, 255, 255))
    line_primary = tuple(sv.get("linePrimary") or (255, 255, 255, 255))
    line_accent = tuple(sv.get("lineAccent") or (250, 204, 21, 255))
    show_accent_bar = bool(sv.get("accentBar", False))
    is_vertical = height > width
    layout = str(sv.get("layoutShort") if is_vertical else sv.get("layoutLong") or ("bottom_band" if is_vertical else "left_scrim"))

    if raw_bytes:
        try:
            base = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        except Exception:
            base = None
    else:
        base = None

    if base is None:
        with tempfile.TemporaryDirectory() as td:
            fb = Path(td) / "fb.jpg"
            _render_procedural_space_bg(fb, width, height)
            base = Image.open(fb).convert("RGB")

    # Vary crop centering slightly per layout so focal subject sits opposite the text
    centering = (0.35, 0.45) if layout == "right_scrim" else ((0.65, 0.45) if layout == "left_scrim" else (0.5, 0.42))
    canvas = ImageOps.fit(base, (width, height), method=Image.Resampling.LANCZOS, centering=centering)

    canvas = ImageEnhance.Contrast(canvas).enhance(1.30)
    canvas = ImageEnhance.Color(canvas).enhance(1.28)
    canvas = ImageEnhance.Sharpness(canvas).enhance(1.22)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    if is_vertical:
        if layout == "top_hero":
            for y in range(height):
                t = y / max(1, height - 1)
                if t < 0.48:
                    alpha = int(205 * (1 - t / 0.48) ** 1.2)
                    od.line([(0, y), (width, y)], fill=(4, 6, 14, alpha))
                elif t > 0.84:
                    alpha = int(120 * ((t - 0.84) / 0.16) ** 1.4)
                    od.line([(0, y), (width, y)], fill=(4, 6, 14, alpha))
        elif layout == "center_punch":
            for y in range(height):
                t = y / max(1, height - 1)
                dist = abs(t - 0.50)
                if dist < 0.34:
                    alpha = int(175 * (1 - dist / 0.34) ** 1.3)
                    od.line([(0, y), (width, y)], fill=(4, 6, 14, alpha))
        else:
            for y in range(height):
                t = y / max(1, height - 1)
                if t < 0.16:
                    alpha = int(120 * (1 - t / 0.16) ** 1.4)
                elif t > 0.48:
                    alpha = int(210 * ((t - 0.48) / 0.52) ** 1.25)
                else:
                    alpha = 0
                if alpha > 0:
                    od.line([(0, y), (width, y)], fill=(4, 6, 14, alpha))
    else:
        if layout == "right_scrim":
            for x in range(width):
                t = x / max(1, width - 1)
                if t > 0.38:
                    alpha = int(185 * ((t - 0.38) / 0.62) ** 1.3)
                    od.line([(x, 0), (x, height)], fill=(4, 6, 14, alpha))
        elif layout == "bottom_cinematic":
            for y in range(height):
                t = y / max(1, height - 1)
                if t > 0.36:
                    alpha = int(215 * ((t - 0.36) / 0.64) ** 1.2)
                    od.line([(0, y), (width, y)], fill=(4, 6, 14, alpha))
        else:
            for x in range(width):
                t = x / max(1, width - 1)
                if t < 0.62:
                    alpha = int(180 * (1 - t / 0.62) ** 1.35)
                    od.line([(x, 0), (x, height)], fill=(4, 6, 14, alpha))
            for y in range(int(height * 0.55), height):
                t = (y - height * 0.55) / max(1, height * 0.45)
                alpha = int(140 * (t ** 1.4))
                od.line([(0, y), (width, y)], fill=(4, 6, 14, alpha))

    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay)

    font_path = _find_bold_font()
    title_size = int(round((width if is_vertical else height) * (0.115 if is_vertical else 0.15)))
    kicker_size = max(24, int(round(title_size * 0.30)))
    if font_path:
        title_font = ImageFont.truetype(font_path, title_size)
        kicker_font = ImageFont.truetype(font_path, kicker_size)
    else:
        title_font = ImageFont.load_default()
        kicker_font = ImageFont.load_default()

    max_chars = 12 if is_vertical else (18 if layout == "bottom_cinematic" else 13)
    lines = _wrap_hook_lines(hook_text, max_chars=max_chars)
    pad_x = int(round(width * 0.065))
    line_gap = int(round(title_size * 1.12))
    block_h = len(lines) * line_gap
    if is_vertical:
        if layout == "top_hero":
            start_y = int(round(height * 0.25)) - block_h // 2
        elif layout == "center_punch":
            start_y = int(round(height * 0.50)) - block_h // 2
        else:
            start_y = int(round(height * 0.67)) - block_h // 2
    else:
        start_y = (int(round(height * 0.72)) if layout == "bottom_cinematic" else int(round(height * 0.54))) - block_h // 2

    stroke_w = max(5, int(round(title_size * 0.085)))
    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    measure = ImageDraw.Draw(canvas)

    badge_text = kicker.upper()[:22]
    bb = measure.textbbox((0, 0), badge_text, font=kicker_font)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    if is_vertical or layout == "bottom_cinematic":
        bx = (width - bw) // 2 - 22
    elif layout == "right_scrim":
        bx = width - pad_x - bw - 44
    else:
        bx = pad_x
    by = max(44, start_y - bh - 46)

    positioned_lines: list[tuple[int, int, str, tuple[int, int, int, int]]] = []
    for idx, line in enumerate(lines):
        lb = measure.textbbox((0, 0), line, font=title_font, stroke_width=stroke_w)
        lw = lb[2] - lb[0]
        if is_vertical or layout == "bottom_cinematic":
            tx = (width - lw) // 2
        elif layout == "right_scrim":
            tx = width - pad_x - lw
        else:
            tx = pad_x
        ty = start_y + idx * line_gap
        fill_color = line_accent if (len(lines) >= 2 and idx == len(lines) - 1) else line_primary
        sd.text((tx + 6, ty + 8), line, font=title_font, fill=(0, 0, 0, 220))
        positioned_lines.append((tx, ty, line, fill_color))

    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=8))
    final_img = Image.alpha_composite(canvas, shadow_layer)
    fd = ImageDraw.Draw(final_img)
    if show_accent_bar:
        if layout == "right_scrim" and not is_vertical:
            fd.rectangle([width - 14, 0, width, height], fill=badge_bg)
        elif layout == "bottom_cinematic" and not is_vertical:
            fd.rectangle([0, height - 14, width, height], fill=badge_bg)
        elif is_vertical:
            fd.rectangle([0, 0, width, 16], fill=badge_bg)
        else:
            fd.rectangle([0, 0, 14, height], fill=badge_bg)
    fd.rounded_rectangle([bx, by, bx + bw + 44, by + bh + 22], radius=8 if show_accent_bar else 18, fill=badge_bg)
    fd.text((bx + 22, by + 9 - bb[1]), badge_text, font=kicker_font, fill=badge_fg)
    for tx, ty, line, fill_color in positioned_lines:
        fd.text(
            (tx, ty),
            line,
            font=title_font,
            fill=fill_color,
            stroke_width=stroke_w,
            stroke_fill=(5, 7, 14, 255),
        )

    out_rgb = final_img.convert("RGB")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for quality in (92, 86, 78, 70):
        out_rgb.save(str(out_path), format="JPEG", quality=quality, optimize=True)
        if out_path.stat().st_size <= MAX_THUMB_BYTES:
            return True
    return out_path.is_file()


def _compose_with_ffmpeg(
    raw_bytes: bytes | None,
    out_path: Path,
    hook_text: str,
    width: int,
    height: int,
    kicker: str,
    style_variant: dict[str, Any] | None = None,
) -> bool:
    """Pure FFmpeg fallback composite when Pillow is not installed."""
    sv = style_variant or {}
    badge_hex = str(sv.get("badgeHex") or "#dc2626")
    accent_hex = str(sv.get("accentHex") or "#facc15")
    is_vertical = height > width
    layout = str(sv.get("layoutShort") if is_vertical else sv.get("layoutLong") or ("bottom_band" if is_vertical else "left_scrim"))
    show_bar = bool(sv.get("accentBar", False))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        bg_path = Path(td) / "bg.jpg"
        if raw_bytes:
            bg_path.write_bytes(raw_bytes)
        else:
            _render_procedural_space_bg(bg_path, width, height)

        font_path = _find_bold_font()
        title_size = int(round((width if is_vertical else height) * (0.10 if is_vertical else 0.135)))
        kicker_size = max(22, int(round(title_size * 0.34)))
        lines = _wrap_hook_lines(hook_text, max_chars=12 if is_vertical else (18 if layout == "bottom_cinematic" else 14))

        vf_parts = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            "eq=contrast=1.22:saturation=1.26:brightness=-0.03",
            "vignette=angle=PI/3.4",
        ]
        if show_bar:
            if layout == "right_scrim" and not is_vertical:
                vf_parts.append(f"drawbox=x={width - 14}:y=0:w=14:h={height}:color={badge_hex}@0.95:t=fill")
            elif layout == "bottom_cinematic" and not is_vertical:
                vf_parts.append(f"drawbox=x=0:y={height - 14}:w={width}:h=14:color={badge_hex}@0.95:t=fill")
            elif is_vertical:
                vf_parts.append(f"drawbox=x=0:y=0:w={width}:h=16:color={badge_hex}@0.95:t=fill")
            else:
                vf_parts.append(f"drawbox=x=0:y=0:w=14:h={height}:color={badge_hex}@0.95:t=fill")

        def _esc_txt(s: str) -> str:
            return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")

        font_arg = f":fontfile='{font_path}'" if font_path else ""
        pad_x = int(width * 0.065)
        line_gap = int(title_size * 1.15)
        if is_vertical:
            start_y = int(height * (0.24 if layout == "top_hero" else (0.48 if layout == "center_punch" else 0.65)))
            tx_expr = "(w-text_w)/2"
        elif layout == "right_scrim":
            start_y = int(height * 0.38)
            tx_expr = f"w-text_w-{pad_x}"
        elif layout == "bottom_cinematic":
            start_y = int(height * 0.60)
            tx_expr = "(w-text_w)/2"
        else:
            start_y = int(height * 0.38)
            tx_expr = str(pad_x)

        vf_parts.append(
            f"drawtext=text='{_esc_txt(kicker.upper()[:22])}'{font_arg}"
            f":fontsize={kicker_size}:fontcolor=white"
            f":box=1:boxcolor={badge_hex}@0.95:boxborderw=14"
            f":x={tx_expr}:y={max(36, start_y - kicker_size - 48)}"
        )

        for idx, ln in enumerate(lines):
            color = accent_hex if (len(lines) >= 2 and idx == len(lines) - 1) else "white"
            vf_parts.append(
                f"drawtext=text='{_esc_txt(ln)}'{font_arg}"
                f":fontsize={title_size}:fontcolor={color}"
                f":borderw=6:bordercolor=black@0.96:shadowcolor=black@0.8:shadowx=5:shadowy=6"
                f":x={tx_expr}:y={start_y + idx * line_gap}"
            )

        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(bg_path),
                "-vf", ",".join(vf_parts),
                "-frames:v", "1", "-q:v", "2", str(out_path),
            ],
            check=True,
        )
    return out_path.is_file() and out_path.stat().st_size > 2000


def generate_cosmic_thumbnail(
    title: str,
    out_path: Path,
    width: int = 1280,
    height: int = 720,
    kicker: str = "",
    allow_network: bool = True,
    style_variant: dict[str, Any] | None = None,
) -> Path:
    """Create a distinct high-CTR JPEG thumbnail strictly <= 2 MB using rotating layouts and palettes."""
    sv = dict(style_variant or {})
    seed_i = int(hashlib.sha256(str(title).encode("utf-8", errors="ignore")).hexdigest()[:8], 16)
    resolved_kicker = str(kicker or sv.get("kicker") or "HIDDEN TRUTH").strip()
    if not sv:
        from style_variants import THUMB_VARIANTS
        sv = dict(THUMB_VARIANTS[seed_i % len(THUMB_VARIANTS)])
    hook_text = _extract_hook_words(title, max_words=3)
    raw_bytes = fetch_dramatic_space_background(title, width=width, height=height) if allow_network else None
    ok = _compose_with_pillow(raw_bytes, out_path, hook_text, width, height, resolved_kicker, style_variant=sv)
    if not ok:
        _compose_with_ffmpeg(raw_bytes, out_path, hook_text, width, height, resolved_kicker, style_variant=sv)
    if not out_path.is_file():
        raise RuntimeError(f"Thumbnail generation failed for: {out_path}")
    return out_path


def upload_thumbnail_safe(youtube_client: Any, video_id: str, thumbnail_path: Path) -> bool:
    """Upload custom JPEG thumbnail to YouTube Data API v3, logging exact reason if rejected."""
    if not video_id or not thumbnail_path or not thumbnail_path.is_file():
        print(f"[thumbnail] Skipped upload: missing video_id or file ({thumbnail_path}).", flush=True)
        return False
    size_bytes = thumbnail_path.stat().st_size
    if size_bytes <= 0 or size_bytes > 2_097_152:
        print(f"[thumbnail] Skipped upload: invalid file size {size_bytes} bytes (YouTube max 2 MB).", flush=True)
        return False
    try:
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg", resumable=False)
        youtube_client.thumbnails().set(videoId=video_id, media_body=media).execute()
        print(f"[thumbnail] Uploaded {thumbnail_path.name} ({size_bytes} bytes) for video {video_id}.", flush=True)
        return True
    except Exception as exc:
        msg = str(exc)
        hint = ""
        if "403" in msg or "permission" in msg.lower() or "forbidden" in msg.lower():
            hint = " (Check that your YouTube channel is phone-verified for custom thumbnails in YouTube Studio -> Settings -> Channel -> Feature eligibility.)"
        print(f"[thumbnail] Upload failed for {video_id}: {msg}{hint}", flush=True)
        return False


_LONG_INTROS = (
    "In this deep-dive breakdown, we uncover the hidden psychology driving the romantic patterns most people ignore.",
    "Behind every confusing text, cold silence, and painful cycle is one clear psychological mechanism. Watch closely.",
    "Every detail here explains why your feelings react the way they do — and how to spot the pattern before it hurts you again.",
    "We decoded the subtle behaviors, brain chemistry, and attachment dynamics behind modern love.",
    "Once you recognize this pattern in your own relationships, you'll never unsee it.",
)
_LONG_CTAS = (
    "Have you noticed this pattern in your own relationship or dating life? Share your story below.",
    "Which sign or moment hit closest to home for you? Let us know in the comments.",
    "Do you think people recognize this before it's too late? Tell us what you think below.",
    "Drop a comment with the moment that finally made things click for you.",
)
_SHORT_CTAS = (
    "Have you experienced this before? Share it below.",
    "Which second made it click for you? Comment below.",
    "Did you notice this sign early or way too late? Tell us below.",
    "Save this so you spot it instantly next time.",
    "Rewatch the opening knowing the real psychology behind it.",
)


def build_engaging_long_description(
    title: str,
    hook: str,
    chapter_timestamps: list[dict[str, Any]],
    asset_credits: list[dict[str, Any]] | None = None,
    tags: list[str] | None = None,
    desc_seed: int | None = None,
    ending_takeaway: str = "",
    comment_prompt: str = "",
    hashtags: list[str] | None = None,
) -> str:
    """Create a varied, curiosity-driven long-form relationship YouTube description with chapters, CTA & credits."""
    clean_hook = str(hook or "").strip() or "Behind every painful dating pattern is one hidden psychological truth."
    clean_title = re.sub(r"#\w+", "", str(title or "")).strip()
    seed = desc_seed if desc_seed is not None else int(hashlib.sha256(clean_title.encode("utf-8", errors="ignore")).hexdigest()[:8], 16)
    intro_line = str(ending_takeaway or "").strip() or _LONG_INTROS[seed % len(_LONG_INTROS)]
    cta_line = str(comment_prompt or "").strip() or _LONG_CTAS[(seed // 3) % len(_LONG_CTAS)]

    lines: list[str] = [
        clean_title or "The hidden psychology behind modern love and relationships.",
        "",
        clean_hook,
        "",
        intro_line,
        "",
        cta_line,
    ]

    normalized_chapters = normalize_youtube_chapters(chapter_timestamps or [])
    if len(normalized_chapters) >= 3:
        lines.extend(["", "CHAPTERS:"])
        lines.extend(f"{c['timestamp']} {c['chapter_title']}" for c in normalized_chapters)

    if asset_credits:
        lines.extend(["", "Media Credits:"])
        seen_c: set[str] = set()
        for item in asset_credits:
            src_lbl = str(item.get("source") or "media")
            prov_lbl = str(item.get("provider") or "")
            credit_tag = f"{src_lbl}/{prov_lbl}" if (prov_lbl and prov_lbl != src_lbl) else src_lbl
            ck = f"{credit_tag}:{item.get('title','')}"
            if ck in seen_c:
                continue
            seen_c.add(ck)
            lines.append(f"[{credit_tag}] {item.get('title','')} — {item.get('author','')} ({item.get('license','')})")
            if len(seen_c) >= 25:
                break

    hash_tags: list[str] = []
    for ht in (hashtags or []):
        slug = re.sub(r"[^a-zA-Z0-9_]", "", str(ht or "").strip().lstrip("#"))
        if slug and f"#{slug}".lower() not in {x.lower() for x in hash_tags} and len(hash_tags) < 5:
            hash_tags.append(f"#{slug}")
    if not hash_tags:
        hash_tags = ["#relationships"]
        for t in (tags or []):
            slug = re.sub(r"[^a-zA-Z0-9]", "", str(t or "")).lower()
            if slug and f"#{slug}" not in hash_tags and len(hash_tags) < 5:
                hash_tags.append(f"#{slug}")
        for extra in ("#datingpsychology", "#redflags", "#attachmenttheory", "#loveadvice"):
            if extra not in hash_tags and len(hash_tags) < 5:
                hash_tags.append(extra)
    lines.extend(["", " ".join(hash_tags[:5])])
    return "\n".join(lines).strip()[:5000]


def build_engaging_short_description(
    title: str,
    beats: list[dict[str, Any]] | None = None,
    desc_seed: int | None = None,
    comment_prompt: str = "",
    hashtags: list[str] | None = None,
    ending_takeaway: str = "",
) -> str:
    """Create a varied, high-retention YouTube Shorts description matching the specific video topic."""
    clean_title = re.sub(r"#\w+", "", str(title or "")).strip()
    seed = desc_seed if desc_seed is not None else int(hashlib.sha256(clean_title.encode("utf-8", errors="ignore")).hexdigest()[:8], 16)
    teaser = ""
    if beats:
        first_line = str(beats[0].get("narration") or "").strip()
        if first_line:
            teaser = first_line
    cta_line = str(comment_prompt or "").strip() or _SHORT_CTAS[seed % len(_SHORT_CTAS)]
    takeaway_line = str(ending_takeaway or "").strip()

    # Prefer the exact 3-5 topic-specific hashtags generated with the script
    tags: list[str] = []
    if hashtags:
        for raw_t in hashtags:
            slug = re.sub(r"[^a-zA-Z0-9_]", "", str(raw_t or "").strip().lstrip("#"))
            if slug:
                tag = f"#{slug}"
                if tag.lower() not in {t.lower() for t in tags}:
                    tags.append(tag)
            if len(tags) >= 5:
                break
    if not any(t.lower() == "#shorts" for t in tags):
        tags.insert(0, "#shorts")
    if len(tags) < 4:
        topic_words = [
            re.sub(r"[^a-zA-Z0-9]", "", w).lower()
            for w in clean_title.split()
            if len(w) >= 4 and w.lower() not in STOP_WORDS
        ]
        for w in topic_words:
            tag = f"#{w}"
            if tag.lower() not in {t.lower() for t in tags} and len(tags) < 5:
                tags.append(tag)
        for fallback_tag in ("#relationships", "#datingpsychology", "#redflags", "#loveadvice"):
            if fallback_tag.lower() not in {t.lower() for t in tags} and len(tags) < 5:
                tags.append(fallback_tag)

    lines = [
        clean_title or "Wait until the final second...",
        "",
        teaser or "Watch closely as the story unfolds to a surprising reveal.",
    ]
    if takeaway_line:
        lines.extend(["", takeaway_line])
    lines.extend([
        "",
        cta_line,
        "",
        " ".join(tags[:5]),
    ])
    return "\n".join(lines).strip()[:5000]


# ---------------------------------------------------------------------------
# YouTube SEO Tags, Pinned Comment, Chapters & End-Screen Helpers
# ---------------------------------------------------------------------------

_RETIRED_TAG_TERMS = frozenset({
    "space", "earth", "science", "engineering", "mystery", "volcano", "volcanoes",
    "asteroid", "nebula", "cosmos", "planet", "planets", "geology", "paleontology",
    "dinosaur", "dinosaurs", "deep sea", "ocean", "marine biology", "ancient history",
    "wildlife", "animal", "animals",
})

_RELATIONSHIP_CORE_TAGS: dict[str, tuple[str, ...]] = {
    "short": (
        "shorts",
        "love and relationships",
        "relationship advice",
        "dating advice",
        "relationship truth",
        "red flags",
        "dating tips",
        "modern dating",
        "relationship signs",
        "human attraction",
        "healthy relationships",
        "emotional intelligence",
    ),
    "long": (
        "love and relationships",
        "relationship advice",
        "dating advice",
        "relationship psychology",
        "red flags in relationships",
        "signs of attraction",
        "dating mistakes",
        "relationship truth",
        "attachment styles",
        "modern dating",
        "emotional intelligence",
        "healthy relationships",
    ),
}

_ANGLE_SPECIFIC_TAGS: dict[str, tuple[str, ...]] = {
    "red flags": (
        "red flags",
        "toxic relationship signs",
        "dating red flags",
        "warning signs in love",
        "signs he is lying",
        "signs she is losing interest",
    ),
    "science of attraction": (
        "attraction",
        "why you miss your ex",
        "why people pull away",
        "psychology of love",
        "mixed signals",
        "chasing unavailable people",
    ),
    "specific scenarios": (
        "dating scenarios",
        "texting advice",
        "first date advice",
        "why they didn't text back",
        "argument advice",
        "relationship situations",
    ),
}


def _clean_tag_token(raw: str) -> str:
    s = str(raw or "").strip().lstrip("#")
    s = re.sub(r"[<>\"`\[\]{}|\\]+", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.;:!?-")
    # Split CamelCase hashtags into natural searchable phrases (e.g. RedFlags -> red flags, RelationshipTruth -> relationship truth)
    if " " not in s and len(s) >= 6 and any(c.isupper() for c in s[1:]):
        s = re.sub(r"(?<!^)(?=[A-Z])", " ", s)
    return s.lower()[:100].strip()


def _tag_budget_cost(existing: list[str], candidate: str) -> int:
    """Conservative YouTube tags total-length calculation (spaces add implicit quote overhead)."""
    cand_cost = len(candidate) + (2 if " " in candidate else 0)
    sep = 1 if existing else 0
    return sep + cand_cost


def build_seo_tags(
    title: str,
    topic: str = "",
    hashtags: list[str] | None = None,
    raw_tags: list[str] | None = None,
    video_type: str = "long",
    angle: str = "",
    max_tags: int = 25,
    max_total_chars: int = 480,
) -> list[str]:
    """
    Build clean, deduplicated YouTube Studio `snippet.tags` strictly inside YouTube's
    500-char limit and Love & Relationships niche (blocks all retired niche tags).
    """
    vtype = "short" if str(video_type or "").strip().lower() == "short" else "long"
    angle_key = str(angle or "").strip().lower()

    candidates: list[str] = []
    # 1. Explicit tags from script / CLI
    for t in (raw_tags or []):
        candidates.append(str(t))
    # 2. Topic hashtags (without '#')
    for ht in (hashtags or []):
        candidates.append(str(ht))
    # 3. Clean title & topic keyphrase + meaningful bigrams
    clean_title = re.sub(r"#\w+", "", str(title or "")).strip()
    clean_topic = re.sub(r"#\w+", "", str(topic or "")).strip()
    for src in (clean_topic, clean_title):
        if not src:
            continue
        short_phrase = re.sub(r"[^\w\s']", " ", src).strip()
        short_phrase = re.sub(r"\s+", " ", short_phrase)
        if 2 <= len(short_phrase.split()) <= 6 and len(short_phrase) <= 60:
            candidates.append(short_phrase)
        meaningful = [
            re.sub(r"[^a-zA-Z0-9']", "", w).lower()
            for w in short_phrase.split()
            if len(w) >= 4 and w.lower() not in STOP_WORDS
        ]
        # Prefer 2-word search phrases from the title before single words
        for i in range(len(meaningful) - 1):
            candidates.append(f"{meaningful[i]} {meaningful[i + 1]}")
        for w in meaningful[:6]:
            candidates.append(w)
    # 4. Angle-specific Love & Relationships tags
    for key, vals in _ANGLE_SPECIFIC_TAGS.items():
        if key in angle_key:
            candidates.extend(vals)
    # 5. Core channel tags
    candidates.extend(_RELATIONSHIP_CORE_TAGS[vtype])

    out: list[str] = []
    seen: set[str] = set()
    used_chars = 0
    for raw_c in candidates:
        tag = _clean_tag_token(raw_c)
        if not tag or len(tag) < 2:
            continue
        if tag in seen or tag in _RETIRED_TAG_TERMS:
            continue
        if any(bad == tag or f" {bad} " in f" {tag} " for bad in ("volcano", "volcanoes", "asteroid", "nebula", "dinosaur", "paleontology")):
            continue
        cost = _tag_budget_cost(out, tag)
        if used_chars + cost > max_total_chars:
            continue
        out.append(tag)
        seen.add(tag)
        used_chars += cost
        if len(out) >= max_tags:
            break
    return out


def build_pinned_comment(
    title: str,
    comment_prompt: str = "",
    angle: str = "",
    video_type: str = "long",
) -> str:
    """Return a sharp, relatable question/prompt ready for the pinned top comment."""
    custom = str(comment_prompt or "").strip()
    if len(custom) >= 12 and "?" in custom:
        return custom[:350]
    clean_title = re.sub(r"#\w+", "", str(title or "")).strip(" ?!.-—–")
    low_angle = str(angle or "").lower()
    if custom and len(custom) >= 12:
        if not custom.endswith((".", "!", "?")):
            custom = custom + "?"
        return custom[:350]
    if "red flag" in low_angle:
        return f"Be honest — have you ever spotted this red flag in '{clean_title}' early, or did you brush it off at first? Drop your story below." if clean_title else "Which subtle red flag did you ignore the longest? Share it below."
    if "scenario" in low_angle:
        return f"If this happened to you tomorrow — '{clean_title}' — how would you respond? Let's talk about it below." if clean_title else "What's the moment that made you finally walk away? Tell us below."
    if str(video_type or "").lower() == "short":
        return "Have you experienced this exact moment in real life? Be honest in the comments."
    return f"Which part of '{clean_title}' hit closest to home for you? Share your experience below — I read every comment." if clean_title else "Which relationship truth hit closest to home for you? Share it below."


def _fmt_mm_ss(sec: float) -> str:
    total = max(0, int(round(sec)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def normalize_youtube_chapters(
    chapter_timestamps: list[dict[str, Any]],
    total_duration_sec: float = 0.0,
    min_gap_sec: float = 10.0,
) -> list[dict[str, Any]]:
    """
    Ensure chapters satisfy YouTube's official rules:
      - Start at 00:00 (0.0s)
      - Strictly ascending, >= 10 seconds apart
      - Formatted cleanly as MM:SS or H:MM:SS
    """
    if not chapter_timestamps:
        return []
    ordered = sorted(
        [dict(c) for c in chapter_timestamps if isinstance(c, dict)],
        key=lambda x: float(x.get("start_sec") or 0.0),
    )
    out: list[dict[str, Any]] = []
    for idx, ch in enumerate(ordered):
        start_s = 0.0 if idx == 0 else max(0.0, float(ch.get("start_sec") or 0.0))
        if total_duration_sec > 0 and start_s >= total_duration_sec - 2.0:
            continue
        if out and (start_s - float(out[-1]["start_sec"])) < min_gap_sec:
            continue
        clean_title = re.sub(r"\s+", " ", str(ch.get("chapter_title") or ch.get("proper_name") or f"Part {idx + 1}")).strip()
        if not clean_title:
            clean_title = "Intro" if idx == 0 else f"Part {idx + 1}"
        ch["start_sec"] = round(start_s, 2)
        ch["timestamp"] = _fmt_mm_ss(start_s)
        ch["chapter_title"] = clean_title[:90]
        out.append(ch)
    if out and float(out[0]["start_sec"]) != 0.0:
        out[0]["start_sec"] = 0.0
        out[0]["timestamp"] = "00:00"
    return out


def build_end_screen_plan(
    title: str,
    total_duration_sec: float,
    chapter_timestamps: list[dict[str, Any]] | None = None,
    playlist_name: str = "Love & Relationships Deep Dives",
) -> dict[str, Any]:
    """
    Generate exact YouTube Studio end-screen & info-card placement cues.
    (YouTube Data API v3 does not expose endpoints to attach end screens/cards programmatically.)
    """
    dur = max(25.0, float(total_duration_sec or 0.0))
    end_len = min(20.0, max(10.0, dur * 0.06))
    end_start = max(0.0, round(dur - end_len, 1))
    end_finish = round(dur, 1)

    norm_ch = normalize_youtube_chapters(chapter_timestamps or [], total_duration_sec=dur)
    cards: list[dict[str, Any]] = []
    if len(norm_ch) >= 3:
        # Place up to 3 info cards at natural chapter transitions away from first 30s and final 25s
        candidates = [c for c in norm_ch[1:] if 30.0 <= float(c["start_sec"]) <= max(35.0, end_start - 15.0)]
        step = max(1, len(candidates) // 3)
        for ch in candidates[::step][:3]:
            t = round(float(ch["start_sec"]), 1)
            cards.append({
                "timestamp": _fmt_mm_ss(t),
                "startSec": t,
                "type": "playlist" if len(cards) == 1 else "video",
                "target": playlist_name if len(cards) == 1 else "Best for viewer / related top performer",
                "teaserText": f"Watch next: {str(ch.get('chapter_title') or 'Related truth')[:40]}",
            })
    if not cards and dur >= 75.0:
        mid = round(dur * 0.45, 1)
        cards.append({
            "timestamp": _fmt_mm_ss(mid),
            "startSec": mid,
            "type": "playlist",
            "target": playlist_name,
            "teaserText": "More relationship truths in this playlist",
        })

    return {
        "title": str(title or ""),
        "durationSec": round(dur, 2),
        "studioNote": "YouTube Data API v3 cannot create end screens or info cards directly; apply these cues in YouTube Studio -> Editor.",
        "endScreen": {
            "startSec": end_start,
            "endSec": end_finish,
            "startTimestamp": _fmt_mm_ss(end_start),
            "endTimestamp": _fmt_mm_ss(end_finish),
            "elements": [
                {"type": "video", "choice": "Best for viewer", "position": "top-left"},
                {"type": "playlist", "choice": playlist_name, "position": "top-right"},
                {"type": "subscribe", "choice": "Channel avatar", "position": "bottom-center-right"},
            ],
        },
        "infoCards": cards,
    }
