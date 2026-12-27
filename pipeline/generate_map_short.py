#!/usr/bin/env python3
"""
GeoNovels-style Vertical Map-Zoom YouTube Shorts Generator (1080x1920, 30fps, 30-58s).

1. Uses Gemini API (GEMINI_API_KEY from env) to create 6-10 fast-paced beats with real
   (lon, lat, zoom, pitch, bearing) coordinates, anchorPhrase highlights, optional labels,
   and optional side-by-side numeric comparisons.
2. Synthesizes narration with edge-tts (gTTS fallback) into public/audio/voice.mp3,
   probes exact per-beat durations with ffprobe, and clamps total duration to 30-58s.
3. Synthesizes subtle looped ambient music (public/audio/music.mp3) and transition SFX
   (public/sfx/*.wav) using FFmpeg (no paid audio APIs).
4. Writes remotion_shorts/manifest.json matching the exact MapShort schema.
5. Optional --upload uploads out/short.mp4 to YouTube as Unlisted using YOUTUBE_TOKEN_JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

MIN_TOTAL_SEC = 30.0
MAX_TOTAL_SEC = 58.0
MIN_BEATS = 6
MAX_BEATS = 10
DEFAULT_VOICE = "en-US-ChristopherNeural"
BACKUP_VOICES = ("en-GB-RyanNeural", "en-US-AndrewNeural", "en-US-BrianNeural")
ALLOWED_SFX_TAGS = ("whoosh", "impact", "pop", "tick", "chime")

DEFAULT_TOPICS = (
    "Why Bir Tawil Is Claimed By No Country On Earth",
    "Why Planes Never Fly Directly Over Tibet",
    "The Strait That Controls 20 Percent Of Global Oil",
    "Why Russia Sold Alaska For Only 2 Cents An Acre",
    "How A Single Canal Changed Every Shipping Route",
    "Why Point Nemo Is Closer To Space Than Land",
    "The Island Where Two Days Touch Each Other",
    "Why Nobody Builds A Bridge Across The Darien Gap",
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT_DIR / "remotion_shorts"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def run_cmd(cmd: list[str], label: str) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"{label} failed (exit {res.returncode}): {(res.stderr or '')[-800:]}")


def probe_duration(path: Path) -> float:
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


def strip_json_fences(raw: str) -> str:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def clean_spoken_text(text: str) -> str:
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", " ", str(text or ""))
    s = re.sub(r"[*_`#]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _pick_default_topic() -> str:
    override = os.getenv("TOPIC_OVERRIDE", "").strip()
    if override:
        return override
    day_idx = datetime.now(timezone.utc).timetuple().tm_yday
    return DEFAULT_TOPICS[day_idx % len(DEFAULT_TOPICS)]


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN check
        return default
    return max(lo, min(hi, num))


def normalize_plan(raw_data: dict[str, Any], topic: str) -> dict[str, Any]:
    raw_title = str(raw_data.get("title") or topic).strip()
    if "#shorts" not in raw_title.lower():
        raw_title = f"{raw_title[:88].rstrip()} #shorts"
    title = raw_title[:100]

    raw_beats = raw_data.get("beats") or []
    if not isinstance(raw_beats, list) or len(raw_beats) == 0:
        raise ValueError("Gemini output contained no beats.")

    beats: list[dict[str, Any]] = []
    for idx, b in enumerate(raw_beats[:MAX_BEATS], start=1):
        if not isinstance(b, dict):
            continue
        narration = clean_spoken_text(b.get("narration") or "")
        if not narration:
            continue

        anchor = clean_spoken_text(b.get("anchorPhrase") or b.get("anchor_phrase") or "")
        if not anchor or anchor.lower() not in narration.lower():
            words = narration.split()
            anchor = " ".join(words[: min(3, len(words))])

        cam_raw = b.get("camera") if isinstance(b.get("camera"), dict) else {}
        camera = {
            "lon": round(_clamp_float(cam_raw.get("lon"), -180.0, 180.0, 0.0), 4),
            "lat": round(_clamp_float(cam_raw.get("lat"), -80.0, 80.0, 20.0), 4),
            "zoom": round(_clamp_float(cam_raw.get("zoom"), 1.2, 13.5, 4.5), 2),
            "pitch": round(_clamp_float(cam_raw.get("pitch"), 0.0, 62.0, 40.0), 1),
            "bearing": round(_clamp_float(cam_raw.get("bearing"), -180.0, 180.0, 0.0), 1),
        }

        label = clean_spoken_text(b.get("label") or "")[:34]
        sfx_raw = str(b.get("sfx") or b.get("sfxTag") or "whoosh").strip().lower()
        sfx_tag = sfx_raw if sfx_raw in ALLOWED_SFX_TAGS else ("impact" if idx == 1 else "whoosh")

        entry: dict[str, Any] = {
            "id": idx,
            "durationSec": round(_clamp_float(b.get("durationSec"), 2.8, 7.5, 4.8), 2),
            "anchorPhrase": anchor,
            "narration": narration,
            "camera": camera,
            "sfxUrl": f"public/sfx/{sfx_tag}.wav",
        }
        if label:
            entry["label"] = label

        comp_raw = b.get("comparison")
        if isinstance(comp_raw, dict):
            left_label = clean_spoken_text(comp_raw.get("leftLabel") or "")[:18]
            right_label = clean_spoken_text(comp_raw.get("rightLabel") or "")[:18]
            unit = clean_spoken_text(comp_raw.get("unit") or "")[:8]
            try:
                left_val = float(comp_raw.get("leftValue"))
                right_val = float(comp_raw.get("rightValue"))
                if left_label and right_label and (left_val > 0 or right_val > 0):
                    entry["comparison"] = {
                        "leftLabel": left_label,
                        "leftValue": round(left_val, 2) if left_val % 1 else int(left_val),
                        "rightLabel": right_label,
                        "rightValue": round(right_val, 2) if right_val % 1 else int(right_val),
                        "unit": unit,
                    }
            except (TypeError, ValueError):
                pass

        beats.append(entry)

    if len(beats) < MIN_BEATS:
        raise ValueError(f"Expected at least {MIN_BEATS} beats, got {len(beats)}.")

    return {"title": title, "beats": beats}


def generate_script_with_gemini(topic: str) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required in environment.")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    models = []
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    if env_model and not env_model.startswith(("gemini-1.5", "gemini-2.0", "gemini-pro")):
        models.append(env_model)
    for m in ("gemini-helium", "gemini-3.5-flash-lite"):
        if m not in models:
            models.append(m)

    prompt = f"""You are a viral GeoNovels-style geography & history YouTube Shorts director.
Write ONE ultra-tight, high-retention vertical map-zoom documentary explainer Short about:
"{topic}"

STRICT RULES:
1. Return ONLY valid JSON (no markdown fences, no commentary).
2. Total spoken duration MUST be between 34 and 52 seconds (~95 to 135 total spoken words).
3. Produce 7 to 9 fast-paced beats (10-16 spoken words per beat, natural spoken sentences, NO brackets or stage directions).
4. Beat 1 MUST hook immediately with a surprising geographic/historical fact.
5. Final beat MUST deliver a crisp payoff tying back to Beat 1.
6. Every beat MUST have accurate real-world GPS coordinates (lon, lat) and dynamic 3D map camera values:
   - lon: -180 to 180
   - lat: -75 to 75
   - zoom: 2.0 (continental) to 11.5 (city/strait/landmark close-up)
   - pitch: 0 to 58 (tilt for dramatic 3D map swoops)
   - bearing: -60 to 60 (vary between beats for smooth cinematic rotation)
7. anchorPhrase MUST be an exact 2-4 word substring copied from that beat's narration.
8. Include a short "label" (2-4 words) on most beats.
9. Include a "comparison" object on 1 or 2 beats where real numeric scale strengthens the point (e.g. distance, height, area, cost, population).
10. "sfx" MUST be one of: "whoosh", "impact", "pop", "tick", "chime".

EXACT JSON SCHEMA:
{{
  "title": "Punchy curiosity title under 70 chars #shorts",
  "beats": [
    {{
      "id": 1,
      "durationSec": 4.8,
      "anchorPhrase": "exact 2-4 words",
      "narration": "Short punchy spoken line.",
      "camera": {{ "lon": 33.75, "lat": 21.87, "zoom": 5.2, "pitch": 45, "bearing": -18 }},
      "label": "BIR TAWIL",
      "comparison": {{ "leftLabel": "EGYPT", "leftValue": 2060, "rightLabel": "CLAIMED", "rightValue": 0, "unit": "km²" }},
      "sfx": "impact"
    }}
  ]
}}"""

    last_err: Exception | None = None
    for model_name in models:
        for attempt in range(1, 3):
            try:
                log(f"Calling Gemini ({model_name}, attempt {attempt}/2) for topic: '{topic}'...")
                cfg_kwargs: dict[str, Any] = {"response_mime_type": "application/json"}
                if not model_name.startswith(("gemini-helium", "gemini-4-")):
                    cfg_kwargs["temperature"] = 0.7
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
                raw = strip_json_fences(getattr(resp, "text", "") or "")
                parsed = json.loads(raw)
                return normalize_plan(parsed, topic)
            except Exception as exc:
                last_err = exc
                log(f"  Gemini attempt failed ({model_name}): {str(exc)[:200]}")
    raise RuntimeError(f"All Gemini attempts failed: {last_err}")


def build_sample_plan(topic: str) -> dict[str, Any]:
    """Deterministic fallback fixture strictly for --sample / offline smoke tests."""
    sample_title = topic if "bir tawil" in topic.lower() else "Why Bir Tawil Is Claimed By No Country On Earth"
    return normalize_plan(
        {
            "title": f"{sample_title[:62]} #shorts",
            "beats": [
                {
                    "id": 1,
                    "durationSec": 5.2,
                    "anchorPhrase": "zero countries claim",
                    "narration": "Right between Egypt and Sudan sits a desert triangle that zero countries claim.",
                    "camera": {"lon": 33.75, "lat": 21.87, "zoom": 5.0, "pitch": 46, "bearing": -14},
                    "label": "BIR TAWIL",
                    "sfx": "impact",
                },
                {
                    "id": 2,
                    "durationSec": 5.4,
                    "anchorPhrase": "two different borders",
                    "narration": "In eighteen ninety-nine and nineteen oh-two, Britain drew two different borders here.",
                    "camera": {"lon": 34.4, "lat": 22.15, "zoom": 6.4, "pitch": 50, "bearing": 16},
                    "label": "1899 VS 1902",
                    "sfx": "whoosh",
                },
                {
                    "id": 3,
                    "durationSec": 5.8,
                    "anchorPhrase": "tiny barren patch",
                    "narration": "Claiming this tiny barren patch forces a country to give up something huge.",
                    "camera": {"lon": 35.8, "lat": 22.35, "zoom": 6.8, "pitch": 48, "bearing": -22},
                    "label": "THE CATCH",
                    "comparison": {"leftLabel": "HALAIB", "leftValue": 20580, "rightLabel": "BIR TAWIL", "rightValue": 2060, "unit": "km²"},
                    "sfx": "tick",
                },
                {
                    "id": 4,
                    "durationSec": 5.6,
                    "anchorPhrase": "ten times larger",
                    "narration": "The neighboring Halaib Triangle is ten times larger and hugs the Red Sea.",
                    "camera": {"lon": 36.2, "lat": 22.5, "zoom": 6.2, "pitch": 52, "bearing": 18},
                    "label": "HALAIB TRIANGLE",
                    "sfx": "pop",
                },
                {
                    "id": 5,
                    "durationSec": 5.4,
                    "anchorPhrase": "empty sand and rock",
                    "narration": "So both nations insist the empty sand and rock belongs to the other.",
                    "camera": {"lon": 33.75, "lat": 21.87, "zoom": 8.4, "pitch": 54, "bearing": -10},
                    "label": "NO MAN'S LAND",
                    "sfx": "whoosh",
                },
                {
                    "id": 6,
                    "durationSec": 5.6,
                    "anchorPhrase": "nobody even wants",
                    "narration": "In geopolitics, the rarest territory is the border nobody even wants.",
                    "camera": {"lon": 34.5, "lat": 22.1, "zoom": 4.6, "pitch": 36, "bearing": 0},
                    "label": "EDGE OF THE MAP",
                    "sfx": "chime",
                },
            ],
        },
        topic,
    )


def synthesize_sfx_pack(sfx_dir: Path) -> None:
    """Create crisp documentary transition SFX WAV files using FFmpeg (free, deterministic)."""
    sfx_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "whoosh": (
            "anoisesrc=color=pink:duration=0.45:amplitude=0.55",
            "bandpass=f=650:width_type=h:w=900,afade=t=in:st=0:d=0.14,afade=t=out:st=0.22:d=0.23,volume=0.85",
        ),
        "impact": (
            "sine=frequency=68:duration=0.55",
            "lowpass=f=180,afade=t=in:st=0:d=0.008,afade=t=out:st=0.08:d=0.47,volume=0.95",
        ),
        "pop": (
            "sine=frequency=520:duration=0.12",
            "asetrate=48000*1.35,aresample=48000,afade=t=in:st=0:d=0.006,afade=t=out:st=0.03:d=0.09,volume=0.65",
        ),
        "tick": (
            "sine=frequency=1450:duration=0.06",
            "afade=t=in:st=0:d=0.002,afade=t=out:st=0.01:d=0.05,volume=0.5",
        ),
        "chime": (
            "sine=frequency=587.33:duration=0.95",
            "lowpass=f=2400,afade=t=in:st=0:d=0.015,afade=t=out:st=0.14:d=0.81,volume=0.55",
        ),
    }
    for name, (src, af) in specs.items():
        dest = sfx_dir / f"{name}.wav"
        if dest.is_file() and dest.stat().st_size > 1024:
            continue
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", src,
                "-af", f"{af},aresample=48000,aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo",
                str(dest),
            ],
            f"synthesize_sfx_{name}",
        )


def synthesize_ambient_music(music_mp3: Path, duration_sec: float = 64.0) -> None:
    """Copy a local track from assets/music/ if present, otherwise synthesize a deep solemn D-minor drone bed."""
    music_mp3.parent.mkdir(parents=True, exist_ok=True)
    local_dir = ROOT_DIR / "assets" / "music"
    if local_dir.is_dir():
        tracks = sorted(p for p in local_dir.iterdir() if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".ogg"))
        if tracks:
            run_cmd(
                [
                    "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(tracks[0]),
                    "-af", "loudnorm=I=-16:TP=-2.0:LRA=9,aresample=48000",
                    "-c:a", "libmp3lame", "-b:a", "128k", "-ac", "2", "-ar", "48000",
                    str(music_mp3),
                ],
                "prepare_local_music",
            )
            return

    d = max(32.0, duration_sec)
    expr = (
        "0.26*sin(2*PI*73.42*t)+0.20*sin(2*PI*110.00*t)+0.15*sin(2*PI*174.61*t)"
        "+0.08*sin(2*PI*220.00*t)*(0.5+0.5*sin(2*PI*0.09*t))"
    )
    run_cmd(
        [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"aevalsrc={expr}:s=48000:d={d:.1f}",
            "-af", f"lowpass=f=520,volume=0.55,afade=t=in:st=0:d=2.0,afade=t=out:st={d-2.5:.1f}:d=2.5,loudnorm=I=-16:TP=-2.0:LRA=9,aresample=48000",
            "-c:a", "libmp3lame", "-b:a", "128k", "-ac", "2", "-ar", "48000",
            str(music_mp3),
        ],
        "synthesize_ambient_music",
    )


async def _tts_edge(text: str, out_mp3: Path, voice: str, rate: str = "+4%", pitch: str = "-3Hz") -> None:
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    tmp = out_mp3.with_suffix(".part.mp3")
    with tmp.open("wb") as fh:
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                fh.write(chunk["data"])
    if tmp.stat().st_size < 512:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Edge-TTS produced empty audio for voice '{voice}'.")
    tmp.replace(out_mp3)


def _tts_gtts(text: str, out_mp3: Path) -> bool:
    try:
        from gtts import gTTS
        tts = gTTS(text=text, lang="en", slow=False)
        tts.save(str(out_mp3))
        return out_mp3.is_file() and out_mp3.stat().st_size > 512
    except Exception:
        return False


def synthesize_beats_voiceover(
    beats: list[dict[str, Any]],
    voice_out: Path,
    voice: str = DEFAULT_VOICE,
    skip_tts: bool = False,
) -> list[dict[str, Any]]:
    """Synthesize per-beat audio, probe exact durations, concatenate to voice.mp3, and keep total in 30-58s."""
    voice_out.parent.mkdir(parents=True, exist_ok=True)
    if skip_tts:
        total = sum(float(b["durationSec"]) for b in beats)
        if total > MAX_TOTAL_SEC:
            scale = MAX_TOTAL_SEC / total
            for b in beats:
                b["durationSec"] = round(max(2.5, float(b["durationSec"]) * scale), 2)
        elif total < MIN_TOTAL_SEC:
            extra = (MIN_TOTAL_SEC + 0.5 - total) / max(1, len(beats))
            for b in beats:
                b["durationSec"] = round(float(b["durationSec"]) + extra, 2)
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={sum(b['durationSec'] for b in beats):.2f}",
                "-c:a", "libmp3lame", "-b:a", "128k", str(voice_out),
            ],
            "silent_voice_stub",
        )
        return beats

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        part_files: list[Path] = []
        raw_durs: list[float] = []
        active_voice = voice
        bad_voices: set[str] = set()

        for b in beats:
            part_mp3 = tmp_dir / f"beat_{int(b['id']):02d}.mp3"
            synthesized = False
            for cand_v in [active_voice, *BACKUP_VOICES]:
                if cand_v in bad_voices:
                    continue
                for attempt in range(1, 3):
                    try:
                        asyncio.run(asyncio.wait_for(_tts_edge(b["narration"], part_mp3, cand_v), timeout=18))
                        active_voice = cand_v
                        synthesized = True
                        break
                    except Exception as exc:
                        log(f"  [TTS] '{cand_v}' attempt {attempt}/2 failed on beat {b['id']}: {str(exc)[:120]}")
                        if "1006" in str(exc) and attempt == 2:
                            bad_voices.add(cand_v)
                if synthesized:
                    break
            if not synthesized and _tts_gtts(b["narration"], part_mp3):
                synthesized = True
            if not synthesized:
                raise RuntimeError(f"All TTS engines failed on beat {b['id']}.")

            dur = max(2.2, probe_duration(part_mp3) + 0.16)
            part_files.append(part_mp3)
            raw_durs.append(dur)

        # Concatenate beats with crisp 0.16s breathing gaps into one master voice.mp3
        concat_inputs: list[str] = []
        filter_parts: list[str] = []
        labels: list[str] = []
        for idx, (pf, d) in enumerate(zip(part_files, raw_durs)):
            concat_inputs.extend(["-i", str(pf)])
            filter_parts.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad=pad_dur=0.16,atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a{idx}]"
            )
            labels.append(f"[a{idx}]")

        total_dur = sum(raw_durs)
        tempo_filter = ""
        if total_dur > MAX_TOTAL_SEC:
            ratio = min(1.38, total_dur / (MAX_TOTAL_SEC - 0.4))
            tempo_filter = f",atempo={ratio:.3f}"
            raw_durs = [round(d / ratio, 3) for d in raw_durs]
            log(f"Total narration {total_dur:.1f}s exceeded {MAX_TOTAL_SEC:.0f}s; gently speeding up by {ratio:.2f}x.")
        elif total_dur < MIN_TOTAL_SEC:
            pad_extra = (MIN_TOTAL_SEC + 0.4 - total_dur) / max(1, len(raw_durs))
            raw_durs = [round(d + pad_extra, 3) for d in raw_durs]
            tempo_filter = f",apad=whole_dur={MIN_TOTAL_SEC + 0.4:.2f}"
            log(f"Total narration {total_dur:.1f}s was under {MIN_TOTAL_SEC:.0f}s; padding gently to {MIN_TOTAL_SEC + 0.4:.1f}s.")

        fc = ";".join(filter_parts) + f";{''.join(labels)}concat=n={len(labels)}:v=0:a=1{tempo_filter},loudnorm=I=-15:TP=-1.5:LRA=7,aresample=48000[aout]"
        run_cmd(
            [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                *concat_inputs,
                "-filter_complex", fc,
                "-map", "[aout]",
                "-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2", "-ar", "48000",
                str(voice_out),
            ],
            "concat_voiceover",
        )

        # Update each beat's exact durationSec so Remotion stays locked to voice.mp3
        for b, d in zip(beats, raw_durs):
            b["durationSec"] = round(d, 2)

        final_sum = sum(b["durationSec"] for b in beats)
        if final_sum > MAX_TOTAL_SEC:
            overflow = final_sum - MAX_TOTAL_SEC
            beats[-1]["durationSec"] = round(max(1.5, beats[-1]["durationSec"] - overflow), 2)
        log(f"Master voiceover written -> {voice_out} ({sum(b['durationSec'] for b in beats):.2f}s across {len(beats)} beats).")
        return beats


def upload_short_to_youtube(video_path: Path, title: str, privacy: str = "unlisted") -> dict[str, Any]:
    token_raw = os.getenv("YOUTUBE_TOKEN_JSON", "").strip()
    if not token_raw:
        raise RuntimeError("YOUTUBE_TOKEN_JSON secret is required for YouTube upload.")

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = json.loads(token_raw)
    scopes = info.get("scopes") or ["https://www.googleapis.com/auth/youtube.upload"]
    creds = Credentials(
        token=info.get("token"),
        refresh_token=info.get("refresh_token"),
        token_uri=info.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=info.get("client_id"),
        client_secret=info.get("client_secret"),
        scopes=scopes,
    )
    creds.refresh(Request())

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:100],
            "description": f"{title}\n\n#shorts #geography #history #maps",
            "tags": ["shorts", "geography", "history", "maps", "explainer"],
            "categoryId": "27",
        },
        "status": {
            "privacyStatus": privacy if privacy in ("unlisted", "private", "public") else "unlisted",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024)
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid_id = resp.get("id")
    return {
        "videoId": vid_id,
        "privacyStatus": resp.get("status", {}).get("privacyStatus", privacy),
        "watchUrl": f"https://www.youtube.com/shorts/{vid_id}" if vid_id else "",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate GeoNovels vertical map-zoom Short manifest + audio assets.")
    parser.add_argument("--topic", default="", help="Optional topic override.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Remotion project directory (default: remotion_shorts).")
    parser.add_argument("--voice", default=os.getenv("EDGE_TTS_VOICE", DEFAULT_VOICE))
    parser.add_argument("--sample", action="store_true", help="Use deterministic sample script instead of Gemini API.")
    parser.add_argument("--skip-tts", action="store_true", help="Create silent stub voice.mp3 for fast offline checks.")
    parser.add_argument("--upload", action="store_true", help="Upload rendered out/short.mp4 to YouTube.")
    parser.add_argument("--video-path", default="", help="Path to rendered MP4 when using --upload.")
    parser.add_argument("--privacy", default="unlisted", choices=("unlisted", "private", "public"))
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    manifest_path = out_dir / "manifest.json"

    if args.upload:
        mp4 = Path(args.video_path or (out_dir / "out" / "short.mp4")).resolve()
        if not mp4.is_file():
            raise FileNotFoundError(f"Rendered Short not found: {mp4}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        title = str(manifest.get("title") or "Map Explainer #shorts")
        res = upload_short_to_youtube(mp4, title=title, privacy=args.privacy)
        log(f"Uploaded Short -> {res}")
        return 0

    topic = args.topic.strip() or _pick_default_topic()
    plan = build_sample_plan(topic) if args.sample else generate_script_with_gemini(topic)

    public_dir = out_dir / "public"
    voice_mp3 = public_dir / "audio" / "voice.mp3"
    music_mp3 = public_dir / "audio" / "music.mp3"
    sfx_dir = public_dir / "sfx"

    log("Synthesizing SFX pack & ambient music bed...")
    synthesize_sfx_pack(sfx_dir)
    synthesize_ambient_music(music_mp3, duration_sec=64.0)

    log(f"Synthesizing voiceover ({len(plan['beats'])} beats, voice={args.voice})...")
    beats = synthesize_beats_voiceover(plan["beats"], voice_mp3, voice=args.voice, skip_tts=args.skip_tts)

    manifest = {
        "title": plan["title"],
        "voiceUrl": "public/audio/voice.mp3",
        "musicUrl": "public/audio/music.mp3",
        "beats": beats,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    total_s = sum(float(b["durationSec"]) for b in beats)
    log(f"Wrote {manifest_path} ('{manifest['title']}', {len(beats)} beats, {total_s:.2f}s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
