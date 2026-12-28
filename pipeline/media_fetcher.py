#!/usr/bin/env python3
"""
3-Tier "Stock-First, AI-Fallback" Media Resolver for YouTube Automation.

Resolution order per scene:
  1. Primary (`source: "stock"`): Existing Pixabay / Pexels / Wikimedia search + relevance filter.
  2. Fallback 1 (`source: "fluxnote"`): FluxNote API (`https://api.fluxnote.io/v1`) when
     `FLUXNOTE_API_KEY` is set, capped at 5 images per video. Any 401/403/429/error logs a
     warning and silently falls back to Tier 3 without crashing.
  3. Fallback 2 (`source: "pollinations"`): Free no-key Pollinations.ai image endpoint with
     a strict `time.sleep(46)` rate-limit spacing between calls (respects 1 image / 45s).

Every generated fallback image is cached locally under a SHA-256 hash of `(aspect_ratio, prompt)`
so re-runs reuse the cached file without spending credits or hitting rate limits.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import requests

FLUXNOTE_API_BASE = "https://api.fluxnote.io/v1"
FLUXNOTE_MAX_PER_VIDEO = 5
CLOUDFLARE_MODELS: tuple[str, ...] = (
    "@cf/black-forest-labs/flux-1-schnell",
    "@cf/black-forest-labs/flux-2-dev",
    "@cf/stabilityai/stable-diffusion-xl-base-1.0",
)
CLOUDFLARE_ACCOUNT_ID_RE = re.compile(r"^[a-f0-9]{16,64}$", re.IGNORECASE)
POLLINATIONS_BASE_URL = "https://image.pollinations.ai/prompt"
POLLINATIONS_RATE_LIMIT_SEC = 46.0
DEFAULT_REQUEST_TIMEOUT: tuple[int, int] = (10, 45)
MIN_IMAGE_BYTES = 2048

ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
}

# Accepted magic headers to reject HTML/JSON error pages disguised as image files
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF_MAGIC = (b"GIF87a", b"GIF89a")


def _default_log(msg: str) -> None:
    print(msg, flush=True)


def normalize_aspect_ratio(aspect_ratio: str | None = None, width: int = 1920, height: int = 1080) -> str:
    """Return canonical '16:9' (long-form) or '9:16' (Shorts)."""
    raw = str(aspect_ratio or "").strip()
    if raw in ASPECT_DIMENSIONS:
        return raw
    return "9:16" if height > width else "16:9"


def prompt_cache_key(prompt: str, aspect_ratio: str) -> str:
    """Deterministic SHA-256 hash key for caching fallback images by prompt + aspect ratio."""
    norm_prompt = re.sub(r"\s+", " ", str(prompt or "").strip().lower())
    norm_ar = normalize_aspect_ratio(aspect_ratio)
    digest = hashlib.sha256(f"{norm_ar}|{norm_prompt}".encode("utf-8")).hexdigest()
    return digest[:20]


def _detect_image_extension(data: bytes) -> str | None:
    """Return file extension if bytes start with a valid raster image signature, else None."""
    if not data or len(data) < MIN_IMAGE_BYTES:
        return None
    if data.startswith(_JPEG_MAGIC):
        return ".jpg"
    if data.startswith(_PNG_MAGIC):
        return ".png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(_GIF_MAGIC):
        return ".gif"
    return None


def _ensure_confined(target: Path, base: Path) -> Path:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    if resolved_target != resolved_base and resolved_base not in resolved_target.parents:
        raise ValueError(f"Refusing to write outside cache directory: {resolved_target}")
    return resolved_target


def _save_image_atomic(dest: Path, data: bytes, cache_dir: Path) -> Path:
    """Atomically write validated image bytes to disk inside `cache_dir`."""
    safe_dest = _ensure_confined(dest, cache_dir)
    safe_dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = safe_dest.with_suffix(f"{safe_dest.suffix}.part")
    tmp_path.write_bytes(data)
    tmp_path.replace(safe_dest)
    return safe_dest


def _sanitize_error_snippet(text: str, api_key: str = "") -> str:
    snippet = re.sub(r"\s+", " ", str(text or "")).strip()[:200]
    if api_key:
        snippet = snippet.replace(api_key, "[REDACTED]")
    return snippet


def build_scene_visual_prompt(
    exact_query: str,
    narration: str = "",
    proper_name: str = "",
    country_or_region: str = "",
    style_hint: str = "documentary photography, natural editorial lighting, sharp focus, no text, no watermark",
) -> str:
    """Build a concrete, filmable visual prompt for AI fallback image generation."""
    parts: list[str] = []
    if proper_name:
        loc = f"{proper_name}, {country_or_region}".strip(", ")
        parts.append(loc)
    q = str(exact_query or "").strip()
    if q and q.lower() not in " ".join(parts).lower():
        parts.append(q)
    nar = re.sub(r"\s+", " ", str(narration or "").strip())
    if nar:
        parts.append(nar[:180])
    if style_hint:
        parts.append(style_hint)
    return ", ".join(p for p in parts if p) or "cinematic documentary landscape, natural lighting, no text"


def tag_stock_asset(asset: dict[str, Any]) -> dict[str, Any]:
    """Tag an accepted stock result with canonical `source: 'stock'` while keeping provider attribution."""
    tagged = dict(asset)
    orig_provider = str(tagged.get("provider") or tagged.get("source") or "stock").strip().lower()
    if orig_provider == "stock":
        orig_provider = str(tagged.get("provider") or "stock").strip().lower()
    tagged["provider"] = orig_provider
    tagged["source"] = "stock"
    credit = dict(tagged.get("credit") or {})
    if credit:
        credit["provider"] = str(credit.get("provider") or credit.get("source") or orig_provider)
        credit["source"] = "stock"
        tagged["credit"] = credit
    return tagged


@dataclass
class MediaFallbackState:
    """Per-video state controlling FluxNote credit cap, circuit breaker, and Pollinations rate limiting."""

    cache_dir: Path
    fluxnote_max: int = FLUXNOTE_MAX_PER_VIDEO
    fluxnote_used: int = 0
    fluxnote_disabled: bool = False
    cloudflare_used: int = 0
    cloudflare_disabled: bool = False
    cloudflare_account_id: str = ""
    pollinations_used: int = 0
    last_pollinations_ts: float | None = None
    _log_fn: Callable[[str], None] = field(default=_default_log, repr=False)

    def __post_init__(self) -> None:
        self.cache_dir = Path(self.cache_dir)
        # Hard ceiling of 5 FluxNote images per video to protect monthly credits
        self.fluxnote_max = max(0, min(FLUXNOTE_MAX_PER_VIDEO, int(self.fluxnote_max)))

    def log(self, msg: str) -> None:
        self._log_fn(msg)

    def find_cached(self, provider: str, cache_key: str) -> Path | None:
        if not self.cache_dir.is_dir():
            return None
        for ext in (".jpg", ".png", ".webp", ".gif"):
            cand = self.cache_dir / f"{provider}_{cache_key}{ext}"
            if cand.is_file() and cand.stat().st_size >= MIN_IMAGE_BYTES:
                return cand
        return None

    def find_any_cached(self, cache_key: str) -> tuple[str, Path] | None:
        for provider in ("cloudflare", "fluxnote", "pollinations"):
            hit = self.find_cached(provider, cache_key)
            if hit is not None:
                return provider, hit
        return None

    def wait_for_pollinations_slot(
        self,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> float:
        """Enforce a strict 46s gap between Pollinations HTTP calls (respects 1 image / 45s limit)."""
        if self.last_pollinations_ts is None:
            return 0.0
        elapsed = clock_fn() - self.last_pollinations_ts
        wait_sec = POLLINATIONS_RATE_LIMIT_SEC - elapsed
        if wait_sec > 0:
            self.log(f"  [pollinations] Respecting rate limit — sleeping {wait_sec:.1f}s before next request...")
            sleep_fn(wait_sec)
            return wait_sec
        return 0.0

    def record_pollinations_call(self, clock_fn: Callable[[], float] = time.monotonic) -> None:
        self.last_pollinations_ts = clock_fn()


def _make_ai_asset_dict(
    provider: str,
    image_path: Path,
    prompt: str,
    aspect_ratio: str,
    source_url: str = "",
    cached: bool = False,
) -> dict[str, Any]:
    labels = {
        "cloudflare": ("Cloudflare Workers AI", "AI Generated (Cloudflare Workers AI)"),
        "fluxnote": ("FluxNote AI", "AI Generated (FluxNote API)"),
        "pollinations": ("Pollinations.ai", "AI Generated (Pollinations.ai)"),
    }
    label, license_str = labels.get(provider, ("Pollinations.ai", "AI Generated (Pollinations.ai)"))
    title = f"{label}: {prompt[:64].strip()}"
    return {
        "path": image_path,
        "media_type": "photo",
        "source": provider,  # "fluxnote" | "pollinations"
        "provider": provider,
        "query": prompt[:140],
        "title": title,
        "author": label,
        "license": license_str,
        "source_url": source_url,
        "aspect_ratio": aspect_ratio,
        "cached": cached,
        "relevance_score": 1.0,
        "verified": True,
        "credit": {
            "source": provider,
            "provider": provider,
            "title": title,
            "author": label,
            "license": license_str,
            "url": source_url or f"local-cache:{image_path.name}",
        },
    }


def _extract_fluxnote_image_bytes(
    response: requests.Response,
    http_client: requests.Session | Any,
    timeout: tuple[int, int],
) -> tuple[bytes | None, str]:
    """Decode FluxNote response whether it returns raw image bytes, a base64 payload, or an image URL."""
    content_type = str(response.headers.get("Content-Type") or "").lower()
    if content_type.startswith("image/") or _detect_image_extension(response.content) is not None:
        return response.content, ""

    try:
        payload = response.json()
    except ValueError:
        return None, ""

    if not isinstance(payload, dict):
        return None, ""

    # Common JSON layouts: {"url": "..."}, {"image_url": "..."}, {"data": [{"url": "...", "b64_json": "..."}]}
    candidate_url = ""
    candidate_b64 = ""
    for key in ("url", "image_url", "output_url"):
        val = payload.get(key)
        if isinstance(val, str) and val.startswith(("https://", "http://")):
            candidate_url = val
            break
    for key in ("b64_json", "image_base64", "image", "base64"):
        val = payload.get(key)
        if isinstance(val, str) and len(val) > 200:
            candidate_b64 = val
            break
    data_list = payload.get("data")
    if isinstance(data_list, list) and data_list and isinstance(data_list[0], dict):
        first = data_list[0]
        if not candidate_url and isinstance(first.get("url"), str) and first["url"].startswith(("https://", "http://")):
            candidate_url = first["url"]
        if not candidate_b64 and isinstance(first.get("b64_json"), str):
            candidate_b64 = first["b64_json"]

    if candidate_b64:
        if "," in candidate_b64 and candidate_b64.lstrip().startswith("data:image/"):
            candidate_b64 = candidate_b64.split(",", 1)[1]
        try:
            return base64.b64decode(candidate_b64), candidate_url
        except Exception:
            return None, ""

    if candidate_url:
        img_resp = http_client.get(candidate_url, timeout=timeout)
        img_resp.raise_for_status()
        return img_resp.content, candidate_url

    return None, ""


def fetch_fluxnote_image(
    prompt: str,
    aspect_ratio: str,
    state: MediaFallbackState,
    api_key: str | None = None,
    api_base: str | None = None,
    timeout: tuple[int, int] = DEFAULT_REQUEST_TIMEOUT,
    session: requests.Session | Any | None = None,
) -> dict[str, Any] | None:
    """Tier 2 Fallback: Generate an image via FluxNote API (capped at 5/video, silent fallback on error)."""
    norm_ar = normalize_aspect_ratio(aspect_ratio)
    cache_key = prompt_cache_key(prompt, norm_ar)
    cached = state.find_cached("fluxnote", cache_key)
    if cached is not None:
        state.log(f"  [fluxnote] Cache hit -> {cached.name}")
        return _make_ai_asset_dict("fluxnote", cached, prompt, norm_ar, cached=True)

    token = (api_key if api_key is not None else os.getenv("FLUXNOTE_API_KEY", "")).strip()
    if not token:
        return None
    if state.fluxnote_disabled:
        return None
    if state.fluxnote_used >= state.fluxnote_max:
        state.log(
            f"  [fluxnote] Per-video cap reached ({state.fluxnote_used}/{state.fluxnote_max}); falling back to Pollinations.ai."
        )
        return None

    base = (api_base or os.getenv("FLUXNOTE_API_URL", FLUXNOTE_API_BASE)).strip().rstrip("/")
    endpoint = base if base.endswith("/images/generations") else f"{base}/images/generations"
    width, height = ASPECT_DIMENSIONS[norm_ar]
    http_client = session if session is not None else requests

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, image/*",
    }
    body = {
        "prompt": prompt,
        "aspect_ratio": norm_ar,
        "width": width,
        "height": height,
    }

    try:
        resp = http_client.post(endpoint, headers=headers, json=body, timeout=timeout)
    except requests.RequestException as exc:
        state.log(
            f"  [fluxnote] Warning: request failed ({_sanitize_error_snippet(str(exc), token)}); "
            "falling back to Pollinations.ai."
        )
        return None

    status = int(getattr(resp, "status_code", 0) or 0)
    if status in (401, 403, 429) or status >= 400 or status == 0:
        err_body = _sanitize_error_snippet(getattr(resp, "text", ""), token)
        state.log(
            f"  [fluxnote] Warning: HTTP {status} ({err_body or 'error'}); "
            "silently falling back to Pollinations.ai."
        )
        if status in (401, 403):
            # Free-tier gating / invalid key / revoked access — skip further calls for this video
            state.fluxnote_disabled = True
        return None

    try:
        img_bytes, img_url = _extract_fluxnote_image_bytes(resp, http_client, timeout)
    except requests.RequestException as exc:
        state.log(
            f"  [fluxnote] Warning: failed downloading generated image ({_sanitize_error_snippet(str(exc), token)}); "
            "falling back to Pollinations.ai."
        )
        return None

    ext = _detect_image_extension(img_bytes or b"")
    if not img_bytes or not ext:
        state.log("  [fluxnote] Warning: response did not contain valid image bytes; falling back to Pollinations.ai.")
        return None

    dest = state.cache_dir / f"fluxnote_{cache_key}{ext}"
    saved = _save_image_atomic(dest, img_bytes, state.cache_dir)
    state.fluxnote_used += 1
    state.log(f"  [fluxnote] Generated ({state.fluxnote_used}/{state.fluxnote_max}, {norm_ar}) -> {saved.name}")
    return _make_ai_asset_dict("fluxnote", saved, prompt, norm_ar, source_url=img_url, cached=False)


def fetch_pollinations_image(
    prompt: str,
    aspect_ratio: str,
    state: MediaFallbackState,
    timeout: tuple[int, int] = DEFAULT_REQUEST_TIMEOUT,
    session: requests.Session | Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any] | None:
    """Tier 3 Fallback: Free no-key Pollinations.ai image generation with 46s rate-limit spacing."""
    norm_ar = normalize_aspect_ratio(aspect_ratio)
    cache_key = prompt_cache_key(prompt, norm_ar)
    cached = state.find_cached("pollinations", cache_key)
    if cached is not None:
        state.log(f"  [pollinations] Cache hit -> {cached.name}")
        return _make_ai_asset_dict("pollinations", cached, prompt, norm_ar, cached=True)

    width, height = ASPECT_DIMENSIONS[norm_ar]
    seed = int(cache_key[:8], 16) % 1_000_000
    encoded_prompt = quote(prompt.strip(), safe="")
    url = f"{POLLINATIONS_BASE_URL}/{encoded_prompt}?width={width}&height={height}&nologo=true&seed={seed}"

    # Enforce 46s sleep between outbound Pollinations calls (1 image / 45s limit)
    state.wait_for_pollinations_slot(sleep_fn=sleep_fn, clock_fn=clock_fn)

    http_client = session if session is not None else requests
    try:
        resp = http_client.get(
            url,
            headers={"User-Agent": "AutoDocVideoPipeline/1.0"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        state.record_pollinations_call(clock_fn=clock_fn)
        state.log(f"  [pollinations] Warning: request failed ({_sanitize_error_snippet(str(exc))}).")
        return None

    state.record_pollinations_call(clock_fn=clock_fn)

    status = int(getattr(resp, "status_code", 0) or 0)
    if status >= 400 or status == 0:
        state.log(f"  [pollinations] Warning: HTTP {status} ({_sanitize_error_snippet(getattr(resp, 'text', ''))}).")
        return None

    img_bytes = getattr(resp, "content", b"") or b""
    ext = _detect_image_extension(img_bytes)
    if not ext:
        state.log("  [pollinations] Warning: response did not contain valid image bytes.")
        return None

    dest = state.cache_dir / f"pollinations_{cache_key}{ext}"
    saved = _save_image_atomic(dest, img_bytes, state.cache_dir)
    state.pollinations_used += 1
    state.log(f"  [pollinations] Generated (#{state.pollinations_used}, {norm_ar}) -> {saved.name}")
    return _make_ai_asset_dict("pollinations", saved, prompt, norm_ar, source_url=url, cached=False)


def has_cloudflare_configured(api_token: str | None = None) -> bool:
    """Return True when a Cloudflare API token is present (account ID can be env-supplied or auto-discovered)."""
    token = (
        api_token
        if api_token is not None
        else (os.getenv("CF_API_TOKEN") or os.getenv("CLOUDFLARE_API_TOKEN") or "")
    ).strip()
    return bool(token)


def _resolve_cloudflare_account_id(
    token: str,
    account_id: str | None,
    state: MediaFallbackState,
    http_client: requests.Session | Any,
    timeout: tuple[int, int],
) -> str:
    """Use configured CF_ACCOUNT_ID or auto-discover the first accessible account via Cloudflare API."""
    if state.cloudflare_account_id and CLOUDFLARE_ACCOUNT_ID_RE.match(state.cloudflare_account_id):
        return state.cloudflare_account_id

    env_acct = (
        account_id
        if account_id is not None
        else (os.getenv("CF_ACCOUNT_ID") or os.getenv("CLOUDFLARE_ACCOUNT_ID") or "")
    ).strip()
    if env_acct:
        if CLOUDFLARE_ACCOUNT_ID_RE.match(env_acct):
            state.cloudflare_account_id = env_acct
            return env_acct
        state.log("  [cloudflare] Warning: invalid CF_ACCOUNT_ID format; skipping Cloudflare fallback.")
        state.cloudflare_disabled = True
        return ""

    # Auto-discover account ID from token when CF_ACCOUNT_ID secret was not explicitly provided
    try:
        resp = http_client.get(
            "https://api.cloudflare.com/client/v4/accounts",
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        )
        if int(getattr(resp, "status_code", 0) or 0) == 200:
            payload = resp.json() or {}
            accounts = payload.get("result") or []
            if isinstance(accounts, list):
                for item in accounts:
                    cand = str((item or {}).get("id") or "").strip()
                    if CLOUDFLARE_ACCOUNT_ID_RE.match(cand):
                        state.cloudflare_account_id = cand
                        state.log(f"  [cloudflare] Auto-discovered CF account ID ({cand[:6]}...{cand[-4:]}).")
                        return cand
    except Exception as exc:
        state.log(
            f"  [cloudflare] Warning: could not auto-discover CF_ACCOUNT_ID ({_sanitize_error_snippet(str(exc), token)})."
        )

    state.log("  [cloudflare] Warning: set CF_ACCOUNT_ID in GitHub Secrets alongside CF_API_TOKEN to enable B-roll generation.")
    state.cloudflare_disabled = True
    return ""


def fetch_cloudflare_image(
    prompt: str,
    aspect_ratio: str,
    state: MediaFallbackState,
    account_id: str | None = None,
    api_token: str | None = None,
    timeout: tuple[int, int] = DEFAULT_REQUEST_TIMEOUT,
    session: requests.Session | Any | None = None,
) -> dict[str, Any] | None:
    """Generate a B-roll image via Cloudflare Workers AI using CF_API_TOKEN (and CF_ACCOUNT_ID or auto-discovery)."""
    norm_ar = normalize_aspect_ratio(aspect_ratio)
    cache_key = prompt_cache_key(prompt, norm_ar)
    cached = state.find_cached("cloudflare", cache_key)
    if cached is not None:
        state.log(f"  [cloudflare] Cache hit -> {cached.name}")
        return _make_ai_asset_dict("cloudflare", cached, prompt, norm_ar, cached=True)

    token = (
        api_token
        if api_token is not None
        else (os.getenv("CF_API_TOKEN") or os.getenv("CLOUDFLARE_API_TOKEN") or "")
    ).strip()
    if not token or state.cloudflare_disabled:
        return None

    http_client = session if session is not None else requests
    acct = _resolve_cloudflare_account_id(token, account_id, state, http_client, timeout)
    if not acct:
        return None

    # Exact aspect dimensions for models supporting width/height (multiples of 32)
    cf_w, cf_h = (576, 1024) if norm_ar == "9:16" else (1024, 576)

    for model_id in CLOUDFLARE_MODELS:
        endpoint = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{model_id}"
        try:
            if model_id.endswith("flux-2-dev"):
                resp = http_client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}"},
                    files={
                        "prompt": (None, prompt),
                        "width": (None, str(cf_w)),
                        "height": (None, str(cf_h)),
                        "steps": (None, "16"),
                    },
                    timeout=timeout,
                )
            elif "stable-diffusion-xl" in model_id:
                resp = http_client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json={"prompt": prompt, "width": cf_w, "height": cf_h, "num_steps": 20},
                    timeout=timeout,
                )
            else:
                resp = http_client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json={"prompt": prompt, "num_steps": 6},
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            state.log(
                f"  [cloudflare] Warning: {model_id} request failed ({_sanitize_error_snippet(str(exc), token)})."
            )
            continue

        status = int(getattr(resp, "status_code", 0) or 0)
        if status in (401, 403):
            err_body = _sanitize_error_snippet(getattr(resp, "text", ""), token)
            state.log(f"  [cloudflare] Warning: HTTP {status} ({err_body or 'unauthorized'}); disabling for this run.")
            state.cloudflare_disabled = True
            return None
        if status != 200:
            err_body = _sanitize_error_snippet(getattr(resp, "text", ""), token)
            state.log(f"  [cloudflare] Warning: {model_id} HTTP {status} ({err_body or 'error'}).")
            continue

        img_bytes: bytes | None = None
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        raw_content = getattr(resp, "content", b"") or b""
        if ctype.startswith("image/") or _detect_image_extension(raw_content) is not None:
            img_bytes = raw_content
        else:
            try:
                payload = resp.json() or {}
            except ValueError:
                payload = {}
            raw_b64 = ((payload.get("result") or {}).get("image")) or payload.get("image") or ""
            if isinstance(raw_b64, str) and raw_b64:
                if raw_b64.startswith("data:") and "," in raw_b64:
                    raw_b64 = raw_b64.split(",", 1)[1]
                try:
                    img_bytes = base64.b64decode(raw_b64)
                except Exception:
                    img_bytes = None

        ext = _detect_image_extension(img_bytes or b"")
        if not img_bytes or not ext:
            continue

        dest = state.cache_dir / f"cloudflare_{cache_key}{ext}"
        saved = _save_image_atomic(dest, img_bytes, state.cache_dir)
        state.cloudflare_used += 1
        state.log(f"  [cloudflare] Generated (#{state.cloudflare_used}, {model_id}, {norm_ar}) -> {saved.name}")
        return _make_ai_asset_dict("cloudflare", saved, prompt, norm_ar, cached=False)

    return None


def resolve_ai_fallback(
    prompt: str,
    aspect_ratio: str,
    state: MediaFallbackState,
    fluxnote_api_key: str | None = None,
    timeout: tuple[int, int] = DEFAULT_REQUEST_TIMEOUT,
    session: requests.Session | Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any] | None:
    """Resolve Cloudflare Workers AI -> FluxNote -> Pollinations.ai with prompt-hash local caching."""
    norm_ar = normalize_aspect_ratio(aspect_ratio)
    cache_key = prompt_cache_key(prompt, norm_ar)

    # Reuse any previously generated cached fallback image for this exact prompt + aspect ratio
    cached_hit = state.find_any_cached(cache_key)
    if cached_hit is not None:
        provider, path = cached_hit
        state.log(f"  [{provider}] Reusing cached fallback image -> {path.name}")
        return _make_ai_asset_dict(provider, path, prompt, norm_ar, cached=True)

    cf_hit = fetch_cloudflare_image(
        prompt=prompt,
        aspect_ratio=norm_ar,
        state=state,
        timeout=timeout,
        session=session,
    )
    if cf_hit is not None:
        return cf_hit

    fn_hit = fetch_fluxnote_image(
        prompt=prompt,
        aspect_ratio=norm_ar,
        state=state,
        api_key=fluxnote_api_key,
        timeout=timeout,
        session=session,
    )
    if fn_hit is not None:
        return fn_hit

    return fetch_pollinations_image(
        prompt=prompt,
        aspect_ratio=norm_ar,
        state=state,
        timeout=timeout,
        session=session,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )


def fetch_scene_asset_three_tier(
    stock_search_fn: Callable[[], dict[str, Any] | None],
    visual_prompt: str,
    aspect_ratio: str,
    state: MediaFallbackState,
    fluxnote_api_key: str | None = None,
    timeout: tuple[int, int] = DEFAULT_REQUEST_TIMEOUT,
    session: requests.Session | Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any] | None:
    """
    Standalone drop-in 3-tier orchestrator:
      1. `stock_search_fn()` (Pixabay/Pexels/Wikimedia + relevance filter) -> `source: "stock"`
      2. FluxNote API (`FLUXNOTE_API_KEY`, max 5/video, silent fallback) -> `source: "fluxnote"`
      3. Pollinations.ai (free no-key, `time.sleep(46)` rate limit) -> `source: "pollinations"`
    """
    stock_hit = stock_search_fn()
    if stock_hit is not None:
        return tag_stock_asset(stock_hit)
    return resolve_ai_fallback(
        prompt=visual_prompt,
        aspect_ratio=aspect_ratio,
        state=state,
        fluxnote_api_key=fluxnote_api_key,
        timeout=timeout,
        session=session,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )
