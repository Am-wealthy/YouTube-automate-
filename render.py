#!/usr/bin/env python3
"""
Automated daily YouTube Shorts renderer & uploader powered by Modal.

Wraps the existing Python documentary Shorts pipeline (`pipeline/generate_short_script.py`,
`pipeline/media_fetcher.py`, and `pipeline/render_video.py`) inside a scheduled Modal T4 GPU
container so a fresh 45-60s vertical (9:16, 1080x1920@30fps) Short is generated, mixed,
and uploaded to YouTube as PRIVATE every morning at 06:00 Africa/Lagos with zero browser triggers.

Quickstart:
    1. Create the Modal secret (once):
       modal secret create youtube-shorts-secrets \\
         GEMINI_API_KEY=... \\
         YOUTUBE_TOKEN_JSON='{"token":...,"refresh_token":...,"client_id":...,"client_secret":...}' \\
         PEXELS_API_KEY=... \\
         PIXABAY_API_KEY=... \\
         FLUXNOTE_API_KEY=...

    2. Run a manual smoke test (no upload):
       modal run render.py --skip-upload

    3. Run a full dry-run (validates env + script without rendering):
       modal run render.py --dry-run

    4. Deploy the daily 06:00 Africa/Lagos schedule:
       modal deploy render.py

All secrets are loaded exclusively from environment variables via Modal Secret
`youtube-shorts-secrets`. No API keys, OAuth tokens, or credentials are stored in this file.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import modal

# ---------------------------------------------------------------------------
# 1. Modal App & Container Image
# ---------------------------------------------------------------------------
APP_NAME = "youtube-shorts-automator"
REMOTE_APP_DIR = Path("/app")

app = modal.App(APP_NAME)

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-dejavu-core")
    .pip_install(
        "google-genai>=1.0.0",
        "edge-tts>=7.0.0",
        "gTTS>=2.5.3",
        "requests>=2.32.0",
        "google-api-python-client>=2.140.0",
        "google-auth>=2.34.0",
        "google-auth-oauthlib>=1.2.1",
        "python-dotenv>=1.0.1",
        "pillow>=10.0.0",
    )
    .add_local_dir("pipeline", remote_path="/app/pipeline")
    .add_local_dir("assets", remote_path="/app/assets")
    .add_local_dir("data", remote_path="/app/data")
)

# ---------------------------------------------------------------------------
# Shorts defaults & rotating documentary mystery topics
# ---------------------------------------------------------------------------
SHORT_WIDTH = 1080
SHORT_HEIGHT = 1920
SHORT_ASPECT_RATIO = "9:16"
SHORT_TARGET_MIN_SEC = 45.0
SHORT_TARGET_MAX_SEC = 60.0

DEFAULT_VOICE = "en-US-ChristopherNeural"
DEFAULT_RATE = "-10%"
DEFAULT_PITCH = "-6Hz"
DEFAULT_BGM_VOLUME = 0.14
DEFAULT_XFADE_SEC = 0.35
DEFAULT_CATEGORY_ID = "27"  # Education
DEFAULT_PRIVACY_STATUS = "private"  # Always upload private for manual review before publishing

MOTION_CYCLE = ("zoom_in", "pan_right", "zoom_out", "pan_left")

DEFAULT_SHORT_TOPICS = (
    "Why Lake Nyos in Cameroon silently released a deadly gas cloud in 1986",
    "The real story behind Blood Falls, Antarctica's crimson glacier",
    "Why the Darvaza Gas Crater in Turkmenistan has burned for over 50 years",
    "The unexplained silence of Point Nemo, the loneliest place on Earth",
    "Why nobody is allowed to step foot on Surtsey Island in Iceland",
    "The submerged Yonaguni Monument off Japan's coast",
    "How Lake Natron in Tanzania turns animals into stone-like statues",
    "The mysterious Boiling River deep inside the Peruvian Amazon",
    "Why scientists stopped drilling the Kola Superdeep Borehole",
    "The silent disappearance of the Franklin Expedition in the Arctic",
    "Why the Richat Structure in the Sahara looks like a giant bullseye from space",
    "The eerie singing sands of Kazakhstan's Altyn-Emel National Park",
)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _pick_daily_topic(explicit_topic: str = "", past_titles: list[str] | None = None) -> str:
    """Return an explicit topic or rotate deterministically through unused mystery topics."""
    if explicit_topic.strip():
        return explicit_topic.strip()
    seen = {t.lower() for t in (past_titles or [])}
    day_idx = datetime.now(timezone.utc).timetuple().tm_yday
    for offset in range(len(DEFAULT_SHORT_TOPICS)):
        candidate = DEFAULT_SHORT_TOPICS[(day_idx + offset) % len(DEFAULT_SHORT_TOPICS)]
        # Prefer topics whose core words haven't already appeared in recent titles
        keywords = [w for w in re.findall(r"[a-z]{5,}", candidate.lower()) if w not in {"their", "about", "there", "inside", "under"}]
        if not any(kw in t for t in seen for kw in keywords[:2]):
            return candidate
    return DEFAULT_SHORT_TOPICS[day_idx % len(DEFAULT_SHORT_TOPICS)]


def _env_status_report() -> dict[str, bool]:
    """Report which required/optional environment secrets are configured without printing values."""
    keys = (
        "GEMINI_API_KEY",
        "YOUTUBE_TOKEN_JSON",
        "COVERR_API_KEY",
        "PEXELS_API_KEY",
        "PIXABAY_API_KEY",
        "FLUXNOTE_API_KEY",
    )
    status = {k: bool(os.getenv(k, "").strip()) for k in keys}
    log(
        "Secrets present: "
        + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in status.items())
    )
    return status


def _check_t4_gpu_for_ai_video() -> bool:
    """Check whether a CUDA T4 GPU is attached (reserved strictly for optional ai_video hero shots)."""
    if shutil.which("nvidia-smi") is None:
        return False
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            log(f"GPU available for optional ai_video hero shots: {proc.stdout.strip().splitlines()[0]}")
            return True
    except Exception:
        pass
    return False


def _maybe_render_ai_video_hero_shot(
    prompt: str,
    duration_sec: float,
    out_mp4: Path,
    enable_ai_video: bool,
    gpu_ready: bool,
) -> Path | None:
    """Extension hook reserving the T4 GPU strictly for optional `ai_video` hero shots.

    Disabled by default (`ENABLE_AI_VIDEO != "true"`), keeping daily runs fast and $0 on
    stock-first + Ken Burns zoompan + FluxNote/Pollinations image fallback.
    """
    if not (enable_ai_video and gpu_ready and prompt.strip()):
        return None
    log(
        f"ai_video hero shot requested ({duration_sec:.1f}s) but no local video diffusion model "
        "is bundled in this image; falling back to FluxNote/Pollinations + FFmpeg zoompan."
    )
    return None


def _format_ass_timestamp(sec: float) -> str:
    total_cs = max(0, int(round(sec * 100)))
    cs = total_cs % 100
    s = (total_cs // 100) % 60
    m = (total_cs // 6000) % 60
    h = total_cs // 360000
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _write_vertical_ass_subtitles(
    cues: list[tuple[float, float, str]],
    out_ass: Path,
    width: int = SHORT_WIDTH,
    height: int = SHORT_HEIGHT,
) -> None:
    """Write crisp centered ASS captions positioned safely above YouTube Shorts bottom UI chrome."""
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        # White bold text with subtle dark translucent pill box, Alignment=2 (bottom-center), MarginV=290
        "Style: ShortCaption,DejaVu Sans,58,&H00FFFFFF,&H00FFFFFF,&H00000000,&H99000000,"
        "-1,0,0,0,100,100,0,0,3,3,0,2,80,80,290,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for start, end, text in cues:
        clean = re.sub(r"\s+", " ", str(text or "")).strip()
        if not clean or end <= start:
            continue
        # Escape ASS braces and break lines cleanly for narrow 9:16 screens (~28 chars/line)
        clean = clean.replace("{", "(").replace("}", ")")
        words = clean.split()
        wrapped: list[str] = []
        buf = ""
        for w in words:
            if buf and len(buf) + 1 + len(w) > 28:
                wrapped.append(buf)
                buf = w
            else:
                buf = f"{buf} {w}".strip()
        if buf:
            wrapped.append(buf)
        ass_text = r"\N".join(wrapped[:3])
        lines.append(
            f"Dialogue: 0,{_format_ass_timestamp(start)},{_format_ass_timestamp(end)},"
            f"ShortCaption,,0,0,0,,{ass_text}\n"
        )
    out_ass.write_text("".join(lines), encoding="utf-8")


def _extract_short_scenes(script: dict[str, Any]) -> list[dict[str, Any]]:
    """Accept either `beats` (from generate_short_script.py) or `scenes` (legacy/manual scripts)."""
    raw_items = script.get("beats") if isinstance(script.get("beats"), list) else script.get("scenes")
    if not isinstance(raw_items, list):
        return []
    scenes: list[dict[str, Any]] = []
    for i, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        narration = str(item.get("narration") or "").strip()
        if not narration:
            continue
        scenes.append({**item, "beat_number": int(item.get("beat_number") or i)})
    return scenes


def _build_short_description(script: dict[str, Any]) -> tuple[str, list[str]]:
    """Build YouTube Shorts description and tags ensuring `#Shorts` is present."""
    title = str(script.get("title") or "Unexplained Mystery Short").strip()
    raw_desc = str(script.get("description") or script.get("hook") or title).strip()
    if "#shorts" not in raw_desc.lower():
        raw_desc = f"{raw_desc}\n\n#Shorts #Documentary #Mystery"
    raw_tags = script.get("tags") if isinstance(script.get("tags"), list) else []
    tags: list[str] = ["Shorts", "Documentary", "Mystery"]
    for t in raw_tags:
        s = str(t).strip().lstrip("#")
        if s and s.lower() not in {x.lower() for x in tags}:
            tags.append(s)
    return raw_desc[:5000], tags[:20]


def _run_shorts_pipeline(
    topic: str = "",
    script_json: str = "",
    voice: str = DEFAULT_VOICE,
    dry_run: bool = False,
    skip_upload: bool = False,
) -> dict[str, Any]:
    """Core Shorts-only execution flow executed inside the Modal container."""
    # Ensure repo modules under /app and /app/pipeline are importable
    for p in (str(REMOTE_APP_DIR), str(REMOTE_APP_DIR / "pipeline")):
        if p not in sys.path:
            sys.path.insert(0, p)

    import generate_short_script as gss  # type: ignore
    import media_fetcher as mf  # type: ignore
    import render_video as rv  # type: ignore

    env_status = _env_status_report()
    enable_ai_video = os.getenv("ENABLE_AI_VIDEO", "").strip().lower() == "true"
    gpu_ready = _check_t4_gpu_for_ai_video() if enable_ai_video else False

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = Path("/tmp/youtube_shorts_run") / run_id
    work_dir = out_dir / "work"
    assets_dir = out_dir / "assets"
    for d in (out_dir, work_dir, assets_dir):
        d.mkdir(parents=True, exist_ok=True)

    music_dir = REMOTE_APP_DIR / "assets" / "music"
    sfx_dir = REMOTE_APP_DIR / "assets" / "sfx"
    manifest_path = REMOTE_APP_DIR / "assets" / "motifs" / "manifest.json"
    models_manifest_path = REMOTE_APP_DIR / "assets" / "models" / "manifest.json"
    past_titles_path = REMOTE_APP_DIR / "data" / "published_titles.json"

    # -----------------------------------------------------------------------
    # Step 1: Load or generate a single 45-60s vertical Short script
    # -----------------------------------------------------------------------
    if script_json.strip():
        script = json.loads(script_json)
        if not isinstance(script, dict):
            raise ValueError("Provided script JSON must be an object.")
        log(f"Loaded provided Short script: '{script.get('title', 'Untitled')}'")
    else:
        if not env_status["GEMINI_API_KEY"]:
            raise RuntimeError(
                "GEMINI_API_KEY is missing from Modal secret 'youtube-shorts-secrets'. "
                "Add GEMINI_API_KEY or pass --script-path."
            )
        past_titles = gss.load_past_titles(past_titles_path) if past_titles_path.is_file() else []
        chosen_topic = _pick_daily_topic(topic, past_titles)
        log(f"Step 1/5: Generating 45-60s Short script via Gemini for topic: '{chosen_topic}'")
        script = gss.generate_short_script(
            topic=chosen_topic,
            manifest_path=manifest_path,
            models_manifest_path=models_manifest_path if models_manifest_path.is_file() else None,
            past_titles=past_titles,
        )

    script_path = out_dir / "script.json"
    script_path.write_text(json.dumps(script, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    scenes = _extract_short_scenes(script)
    if not scenes:
        raise ValueError("Short script contains zero usable scenes/beats with narration.")

    mood = str(script.get("mood") or script.get("music_mood") or "mysterious").strip().lower()
    title = str(script.get("title") or "Unexplained Mystery").strip()
    total_words = sum(len(str(s.get("narration") or "").split()) for s in scenes)
    log(
        f"Script ready: '{title}' | {len(scenes)} beats | ~{total_words} words | "
        f"mood='{mood}' | resolution={SHORT_WIDTH}x{SHORT_HEIGHT}"
    )

    if dry_run:
        return {
            "status": "dry_run",
            "title": title,
            "mood": mood,
            "beat_count": len(scenes),
            "word_count": total_words,
            "resolution": f"{SHORT_WIDTH}x{SHORT_HEIGHT}",
            "voice": voice,
            "rate": DEFAULT_RATE,
            "pitch": DEFAULT_PITCH,
            "secrets_present": env_status,
            "privacy_status": DEFAULT_PRIVACY_STATUS,
        }

    coverr_key = os.getenv("COVERR_API_KEY", "").strip()
    pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
    pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
    fluxnote_key = os.getenv("FLUXNOTE_API_KEY", "").strip() or None
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()

    if not fluxnote_key:
        log("FLUXNOTE_API_KEY not set; AI fallback will route directly to Pollinations.ai (46s rate limit).")

    # Enforce strict FluxNote cap of 5 images max per Short (Tier 2 -> Tier 3 Pollinations.ai)
    ai_state = mf.MediaFallbackState(
        cache_dir=assets_dir / "ai_cache",
        fluxnote_max=min(5, mf.FLUXNOTE_MAX_PER_VIDEO),
        _log_fn=log,
    )
    cache = rv.ApiCache(assets_dir / "api_cache.json")
    font_path = rv.find_system_font()
    used_keys: set[str] = set()

    # -----------------------------------------------------------------------
    # Step 2: Voiceover synthesis (Edge-TTS ChristopherNeural, -10%, -6Hz)
    # -----------------------------------------------------------------------
    log(f"Step 2/5: Synthesizing narration via edge-tts ({voice}, rate={DEFAULT_RATE}, pitch={DEFAULT_PITCH})...")
    scene_voice_files: list[Path] = []
    scene_cues: list[list[tuple[float, float, str]]] = []
    scene_durations: list[float] = []

    for idx, sc in enumerate(scenes, start=1):
        vo_path = work_dir / f"vo_{idx:02d}.mp3"
        lead_pause = 0.0 if idx == 1 else 0.18
        cues = asyncio.run(
            rv.synthesize_voiceover_with_cues(
                text=str(sc["narration"]),
                voice=voice,
                out_mp3=vo_path,
                rate=DEFAULT_RATE,
                pitch=DEFAULT_PITCH,
                sentence_pause_sec=0.32,
                leading_silence_sec=lead_pause,
            )
        )
        dur = max(1.5, float(rv.probe_duration(vo_path)))
        scene_voice_files.append(vo_path)
        scene_cues.append(cues)
        scene_durations.append(dur)

    est_total_dur = sum(scene_durations)
    if est_total_dur < SHORT_TARGET_MIN_SEC or est_total_dur > SHORT_TARGET_MAX_SEC:
        log(
            f"Note: measured narration runtime is {est_total_dur:.1f}s "
            f"(target window: {SHORT_TARGET_MIN_SEC:.0f}-{SHORT_TARGET_MAX_SEC:.0f}s)."
        )
    else:
        log(f"Narration runtime is {est_total_dur:.1f}s (inside 45-60s Shorts window).")

    # -----------------------------------------------------------------------
    # Step 3: Fetch visuals (stock-first -> FluxNote max 5 -> Pollinations.ai)
    #         & render each vertical 1080x1920@30fps segment with zoompan
    # -----------------------------------------------------------------------
    log("Step 3/5: Fetching stock/AI visuals & rendering 9:16 segments with FFmpeg zoompan...")
    scene_mp4s: list[Path] = []
    transitions: list[str] = []
    transition_durations: list[float] = []
    source_stats: dict[str, int] = {}

    for idx, (sc, vo_path, dur) in enumerate(zip(scenes, scene_voice_files, scene_durations), start=1):
        visual_source = str(sc.get("visual_source") or "stock").strip().lower()
        ai_prompt = str(sc.get("ai_prompt") or sc.get("visual_prompt") or "").strip()
        stock_queries = [str(q).strip() for q in (sc.get("stock_queries") or []) if str(q).strip()]
        exact_q = stock_queries[0] if stock_queries else str(sc.get("exact_query") or sc.get("onscreen_label") or title).strip()
        broad_q = stock_queries[-1] if len(stock_queries) > 1 else exact_q
        must_include = [str(x).strip() for x in (sc.get("must_include_any") or []) if str(x).strip()]
        reject_any = [str(x).strip() for x in (sc.get("reject_if_any") or []) if str(x).strip()]

        # Optional T4 GPU hero video hook (disabled unless ENABLE_AI_VIDEO=true)
        hero_mp4 = None
        if visual_source == "ai_video":
            hero_mp4 = _maybe_render_ai_video_hero_shot(
                prompt=ai_prompt or str(sc["narration"]),
                duration_sec=dur,
                out_mp4=work_dir / f"hero_{idx:02d}.mp4",
                enable_ai_video=enable_ai_video,
                gpu_ready=gpu_ready,
            )

        if hero_mp4 is not None:
            media: dict[str, Any] = {
                "path": hero_mp4,
                "media_type": "video",
                "source": "ai_video",
                "provider": "ai_video",
                "relevance_score": 10.0,
            }
        else:
            effective_source = "ai" if visual_source == "ai" else "stock"
            fetched = rv.fetch_scene_media(
                exact_query=exact_q,
                broad_query=broad_q,
                pexels_key=pexels_key,
                pixabay_key=pixabay_key,
                coverr_key=coverr_key,
                cache=cache,
                assets_dir=assets_dir,
                used_keys=used_keys,
                target_width=SHORT_WIDTH,
                target_height=SHORT_HEIGHT,
                visual_mode="video_preferred",
                proper_name=str(sc.get("proper_name") or "").strip(),
                country_or_region=str(sc.get("country_or_region") or "").strip(),
                coordinates_or_context=str(sc.get("coordinates_or_context") or "").strip(),
                search_queries=stock_queries,
                stock_queries=stock_queries,
                must_include_any=must_include,
                reject_if_any=reject_any,
                narration=str(sc["narration"]),
                out_dir=out_dir,
                beat_number=idx,
                font_path=font_path,
                aspect_ratio=SHORT_ASPECT_RATIO,
                visual_prompt=ai_prompt,
                visual_source=effective_source,
                fallback_state=ai_state,
                fluxnote_api_key=fluxnote_key,
            )
            if not fetched:
                raise RuntimeError(f"Could not fetch or generate media for beat {idx}.")
            media = fetched

        src_tag = str(media.get("source") or "unknown")
        source_stats[src_tag] = source_stats.get(src_tag, 0) + 1
        log(f"  [{idx}/{len(scenes)}] {src_tag}:{media['media_type']} -> {Path(media['path']).name} ({dur:.1f}s)")

        # Avoid double-playing chapter_boom (handled precisely in master mix below)
        sfx_tag = str(sc.get("sfx_tag") or "none").strip()
        sfx_path = rv.resolve_sfx_cue(sfx_tag, sfx_dir, freesound_key, cache)

        motion = MOTION_CYCLE[(idx - 1) % len(MOTION_CYCLE)]
        seg_mp4 = work_dir / f"seg_{idx:02d}.mp4"
        tail_pad = 0.0 if idx == len(scenes) else DEFAULT_XFADE_SEC
        rv.render_scene_segment(
            media_path=Path(media["path"]),
            media_type=str(media["media_type"]),
            voice_mp3=vo_path,
            out_mp4=seg_mp4,
            duration_sec=dur,
            tail_pad_sec=tail_pad,
            motion=motion,
            width=SHORT_WIDTH,
            height=SHORT_HEIGHT,
            chapter_label="",
            chapter_title="",
            show_full_card=False,
            font_path=font_path,
            sfx_path=sfx_path,
            chapter_number=0,
            country_or_region="",
        )
        scene_mp4s.append(seg_mp4)
        if idx > 1:
            transitions.append(str(sc.get("transition") or "fade").strip().lower() or "fade")
            transition_durations.append(DEFAULT_XFADE_SEC)

    # -----------------------------------------------------------------------
    # Step 4: Stitch with xfade, duck dark ambient BGM (sidechaincompress),
    #         add transition whooshes, burn vertical captions & loudnorm=-16 LUFS
    # -----------------------------------------------------------------------
    log("Step 4/5: Stitching 9:16 Short & mastering audio (sidechaincompress + whooshes + loudnorm=-16 LUFS)...")
    stitched_mp4 = work_dir / "stitched.mp4"
    stitch_info = rv.stitch_all_scenes(
        scene_files=scene_mp4s,
        transitions=transitions,
        work_dir=work_dir,
        out_mp4=stitched_mp4,
        fade_sec=DEFAULT_XFADE_SEC,
        transition_durations=transition_durations,
    )
    offsets: list[float] = list(stitch_info.get("offsets") or [])

    # Build master caption cues aligned to actual stitched xfade offsets
    master_cues: list[tuple[float, float, str]] = []
    for idx, cues in enumerate(scene_cues):
        base_t = float(offsets[idx]) if idx < len(offsets) else sum(scene_durations[:idx])
        for start, end, text in cues:
            master_cues.append((base_t + start, base_t + end, text))

    ass_path = out_dir / "captions.ass"
    _write_vertical_ass_subtitles(master_cues, ass_path, width=SHORT_WIDTH, height=SHORT_HEIGHT)

    # Mood-matched local dark ambient music (`assets/music/{mood}.mp3` -> `dark_ambient.mp3` fallback)
    bgm_path = rv.resolve_local_mood_music(music_dir, mood)
    if bgm_path is None:
        bgm_path, _ = rv.select_background_music(
            music_dir=music_dir,
            music_hint=mood,
            title=title,
            work_dir=work_dir,
            assets_dir=assets_dir,
            cache=cache,
            freesound_key=freesound_key,
        )
    if bgm_path:
        log(f"  Using background music: {bgm_path.name} (mood='{mood}')")

    # Subtle transition whoosh/boom SFX placed on key beat transitions
    transition_sfx = rv.ensure_chapter_transition_sfx(sfx_dir, work_dir)
    whoosh_times = [float(offsets[i]) for i in range(1, len(offsets)) if i % 2 == 1][:6]

    final_mp4 = out_dir / "short.mp4"
    rv.finalize_with_subtitles_and_ducked_bgm(
        stitched_mp4=stitched_mp4,
        srt_path=ass_path,
        bgm_path=bgm_path,
        bgm_volume=DEFAULT_BGM_VOLUME,
        out_mp4=final_mp4,
        chapter_lower_thirds=[],
        chapter_transition_times=whoosh_times,
        transition_sfx_path=transition_sfx,
        font_path=font_path,
        apply_color_grade=True,
    )

    final_dur = round(float(rv.probe_duration(final_mp4)), 2)
    final_mb = round(final_mp4.stat().st_size / (1024 * 1024), 2)
    log(f"Finished Short: {final_mp4.name} ({SHORT_WIDTH}x{SHORT_HEIGHT}, {final_dur:.2f}s, {final_mb:.2f} MB) | sources={source_stats}")

    # -----------------------------------------------------------------------
    # Step 5: Upload finished .mp4 to YouTube with privacyStatus="private"
    # -----------------------------------------------------------------------
    upload_result: dict[str, Any] | None = None
    if skip_upload:
        log("Step 5/5: Skipping YouTube upload (--skip-upload enabled).")
    else:
        if not env_status["YOUTUBE_TOKEN_JSON"]:
            raise RuntimeError(
                "YOUTUBE_TOKEN_JSON is missing from Modal secret 'youtube-shorts-secrets'. "
                "Add it before uploading or run with --skip-upload."
            )
        description, tags = _build_short_description(script)
        log(f"Step 5/5: Uploading '{title}' to YouTube (privacyStatus='{DEFAULT_PRIVACY_STATUS}')...")
        upload_result = rv.upload_to_youtube_private(
            video_path=final_mp4,
            title=title,
            description=description,
            tags=tags,
            category_id=os.getenv("YOUTUBE_CATEGORY_ID", DEFAULT_CATEGORY_ID).strip() or DEFAULT_CATEGORY_ID,
            privacy_status=DEFAULT_PRIVACY_STATUS,
            notify_subscribers=False,
        )
        log(f"Upload complete: {upload_result}")

    return {
        "status": "uploaded" if upload_result else "rendered",
        "title": title,
        "mood": mood,
        "duration_sec": final_dur,
        "size_mb": final_mb,
        "resolution": f"{SHORT_WIDTH}x{SHORT_HEIGHT}",
        "sources": source_stats,
        "upload": upload_result,
    }


# ---------------------------------------------------------------------------
# 2. Automated Daily Schedule & GPU Runner (06:00 Africa/Lagos)
# ---------------------------------------------------------------------------
@app.function(
    image=image,
    gpu="T4",
    timeout=900,
    schedule=modal.Cron("0 6 * * *", timezone="Africa/Lagos"),
    secrets=[modal.Secret.from_name("youtube-shorts-secrets")],
)
def generate_and_upload_daily_short(
    topic: str = "",
    script_json: str = "",
    voice: str = DEFAULT_VOICE,
    dry_run: bool = False,
    skip_upload: bool = False,
) -> dict[str, Any]:
    """Scheduled Modal entrypoint: generates, renders (9:16), and privately uploads one Short."""
    return _run_shorts_pipeline(
        topic=topic,
        script_json=script_json,
        voice=voice,
        dry_run=dry_run,
        skip_upload=skip_upload,
    )


# ---------------------------------------------------------------------------
# 4. Local Manual Test Entrypoint (`modal run render.py`)
# ---------------------------------------------------------------------------
@app.local_entrypoint()
def main(
    topic: str = "",
    script_path: str = "",
    voice: str = DEFAULT_VOICE,
    dry_run: bool = False,
    skip_upload: bool = False,
) -> None:
    """Trigger a manual test run on Modal before deploying the daily cron schedule.

    Examples:
        modal run render.py --dry-run
        modal run render.py --skip-upload --topic "Why Blood Falls is bright red"
        modal run render.py --script-path output/short_1/script.json --skip-upload
        modal deploy render.py
    """
    loaded_script_json = ""
    if script_path.strip():
        loaded_script_json = Path(script_path).read_text(encoding="utf-8")

    result = generate_and_upload_daily_short.remote(
        topic=topic,
        script_json=loaded_script_json,
        voice=voice,
        dry_run=dry_run,
        skip_upload=skip_upload,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
