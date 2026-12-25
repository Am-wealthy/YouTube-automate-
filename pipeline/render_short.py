#!/usr/bin/env python3
"""
Local animated explainer YouTube Shorts renderer (1080x1920, 30fps, yuv420p).

Zero external animation/video APIs:
1. Synthesizes per-beat voiceover reusing render_video.py (Edge-TTS -> gTTS fallback).
2. Maps each beat's motif_id to ./assets/motifs/ (SVG/PNG) or optional ./assets/loops/ (.mp4/.webm).
3. Writes ./output/beats.json and invokes Remotion:
     npx remotion render ShortMain ./output/short_visual.mp4 --props=./output/beats.json
4. Aligns ./assets/sfx/ one-shots to beat transitions, loops ./assets/music/ with sidechaincompress
   ducking, masters with loudnorm=-14 LUFS @ 48kHz stereo AAC, and writes ./output/credits.txt
   combining music + CC-BY motif/loop/model credits from ./assets/credits_manifest.json.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv() -> None:
        return None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from generate_short_script import (
    extract_scene_data,
    load_models_manifest,
    load_motif_manifest,
    normalize_camera_move,
    normalize_layout,
    normalize_prop_kind,
    normalize_sfx,
    normalize_transition,
    resolve_motif_id,
    validate_model_id,
)
from procedural_props import resolve_beat_3d_asset
from render_video import (
    ApiCache,
    _is_valid_audio_file,
    log,
    probe_duration,
    resolve_sfx_cue,
    run_ffmpeg,
    split_caption_lines,
    synthesize_voiceover_with_cues,
    upload_to_youtube_private,
    write_srt_file,
)

SHORT_WIDTH = 1080
SHORT_HEIGHT = 1920
SHORT_FPS = 30
SFX_VOLUME = 0.34

MATTE_EDITORIAL_PALETTE: dict[str, str] = {
    "bg_primary": "#17161C",
    "bg_secondary": "#22202A",
    "surface": "#2A2733",
    "stroke": "#0D0C10",
    "text_primary": "#F4EFE6",
    "text_muted": "#C7C0B4",
    "accent": "#E07A5F",
}
MATTE_EDITORIAL_ACCENTS: tuple[str, ...] = ("#E07A5F", "#F2CC8F", "#81B29A")


def _file_to_data_url(path: Path) -> str:
    mime, _ = mimetypes.guess_type(path.name)
    if path.suffix.lower() == ".svg":
        mime = "image/svg+xml"
    elif not mime:
        mime = "application/octet-stream"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _synthesize_fallback_sfx(sfx_tag: str, dest: Path) -> Path | None:
    """Create a subtle, clean FFmpeg SFX one-shot when no local/Freesound SFX file exists."""
    tag = sfx_tag.lower().strip()
    if tag not in ("whoosh", "pop", "impact", "tick", "chime"):
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and _is_valid_audio_file(dest, min_duration=0.04):
        return dest

    if tag == "pop":
        src = "sine=frequency=520:duration=0.11"
        af = "asetrate=48000*1.4,aresample=48000,afade=t=in:st=0:d=0.01,afade=t=out:st=0.04:d=0.07,volume=0.5"
    elif tag == "impact":
        src = "sine=frequency=95:duration=0.28"
        af = "lowpass=f=220,afade=t=in:st=0:d=0.005,afade=t=out:st=0.05:d=0.23,volume=0.8"
    elif tag == "tick":
        src = "sine=frequency=1600:duration=0.05"
        af = "highpass=f=700,afade=t=out:st=0.01:d=0.04,volume=0.45"
    elif tag == "chime":
        src = "sine=frequency=880:duration=0.45"
        af = "aecho=0.6:0.5:80:0.35,afade=t=in:st=0:d=0.01,afade=t=out:st=0.08:d=0.37,volume=0.4"
    else:  # whoosh
        src = "anoisesrc=color=pink:duration=0.28:amplitude=0.35"
        af = "bandpass=f=900:width_type=h:w=900,afade=t=in:st=0:d=0.08,afade=t=out:st=0.10:d=0.18,volume=0.6"

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", src,
        "-af", f"{af},aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
        "-c:a", "pcm_s16le",
        str(dest),
    ]
    try:
        run_ffmpeg(cmd, context=f"synth_sfx({tag})")
        return dest if _is_valid_audio_file(dest, min_duration=0.04) else None
    except Exception as exc:
        log(f"  [sfx] synth fallback failed for '{tag}': {exc}")
        return None


def _resolve_short_sfx(
    sfx_tag: str,
    sfx_dir: Path,
    work_dir: Path,
    freesound_key: str,
    cache: ApiCache,
) -> Path | None:
    found = resolve_sfx_cue(sfx_tag, sfx_dir, freesound_key, cache)
    if found and _is_valid_audio_file(found, min_duration=0.04):
        return found
    return _synthesize_fallback_sfx(sfx_tag, work_dir / f"sfx_{sfx_tag}.wav")


def _find_local_motif_asset(
    motif_id: str,
    manifest: dict[str, Any],
    motifs_dir: Path,
    loops_dir: Path,
    models_dir: Path,
) -> dict[str, Any]:
    motifs = [m for m in (manifest.get("motifs") or []) if isinstance(m, dict)]
    meta = next((m for m in motifs if str(m.get("id")) == motif_id), {})
    accent = str(meta.get("accent_color") or "#FACC15")
    filename = str(meta.get("file") or f"{motif_id}.svg")

    asset_file = motifs_dir / filename
    if not asset_file.is_file():
        for ext in (".svg", ".png", ".webp"):
            cand = motifs_dir / f"{motif_id}{ext}"
            if cand.is_file():
                asset_file = cand
                break

    loop_file: Path | None = None
    if loops_dir.is_dir():
        for ext in (".mp4", ".webm"):
            cand = loops_dir / f"{motif_id}{ext}"
            if cand.is_file() and cand.stat().st_size > 1024:
                loop_file = cand
                break

    model_file: Path | None = None
    if models_dir.is_dir():
        for ext in (".glb", ".gltf"):
            cand = models_dir / f"{motif_id}{ext}"
            if cand.is_file() and cand.stat().st_size > 0:
                model_file = cand
                break

    return {
        "motif_id": motif_id,
        "accent_color": accent,
        "asset_file": asset_file if asset_file.is_file() else None,
        "loop_file": loop_file,
        "model_file": model_file,
    }


def _is_safe_commercial_music_license(license_str: str) -> bool:
    """Allow strictly CC0, Public Domain, commercial-safe CC-BY, or YouTube Audio Library.
    Explicitly reject any NC (non-commercial) or ND licenses such as CC BY-NC-SA.
    """
    lic = re.sub(r"\s+", " ", str(license_str or "").strip().lower())
    if not lic:
        return False
    blocked_markers = (
        "by-nc",
        "nc-sa",
        "nc-nd",
        "by-nd",
        "non-commercial",
        "noncommercial",
        "-nc",
        "-nd",
        " nd",
        "noderivs",
        "no derivatives",
    )
    if any(b in lic for b in blocked_markers):
        return False
    allowed_markers = (
        "cc0",
        "public domain",
        "youtube audio library",
        "yt audio library",
        "cc-by",
        "cc by",
    )
    return any(a in lic for a in allowed_markers)


def _select_safe_short_music(
    music_dir: Path,
    credits_manifest: dict[str, Any],
    mood: str,
    work_dir: Path | None = None,
) -> tuple[Path | None, dict[str, str] | None, str | None]:
    """Pull ONLY verified CC0 / Public Domain / CC-BY / YouTube Audio Library tracks
    from ./assets/music/ logged in credits_manifest.json.
    Rejects CC BY-NC-SA, ND, and unlisted tracks. Never generates an FFmpeg synth pulse.
    """
    del work_dir  # retained for backwards-compatible call signature
    music_meta = credits_manifest.get("music") if isinstance(credits_manifest.get("music"), dict) else {}
    mood_tokens = set(re.findall(r"[a-z]+", mood.lower()))
    safe_candidates: list[tuple[int, str, Path, dict[str, Any]]] = []

    if music_dir.is_dir():
        for p in sorted(music_dir.iterdir()):
            if not (p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a", ".flac")):
                continue
            entry = music_meta.get(p.name)
            if not isinstance(entry, dict):
                log(f"  [music] Skipping unlisted track '{p.name}' (add license to assets/credits_manifest.json to use).")
                continue
            lic = str(entry.get("license") or "")
            if not _is_safe_commercial_music_license(lic):
                log(f"  [music] Blocked non-commercial/unsupported license for '{p.name}' ({lic}).")
                continue
            if not _is_valid_audio_file(p, min_duration=1.0):
                log(f"  [music] Skipping invalid audio file '{p.name}'.")
                continue
            name_tokens = set(re.findall(r"[a-z]+", f"{p.stem} {entry.get('mood', '')}".lower()))
            safe_candidates.append((len(mood_tokens & name_tokens), p.name, p, entry))

    if safe_candidates:
        safe_candidates.sort(key=lambda t: (-t[0], t[1]))
        _, fname, chosen, entry = safe_candidates[0]
        log(f"Selected verified safe Short music: {fname} ({entry.get('license')})")
        credit = {
            "title": str(entry.get("title") or fname),
            "author": str(entry.get("author") or "Verified Library"),
            "license": str(entry.get("license") or "CC0-1.0"),
            "source": str(entry.get("url") or "assets/music"),
        }
        return chosen, credit, fname

    log(
        "  [music] No verified CC0 / CC BY 4.0 / YouTube Audio Library track found in ./assets/music/; "
        "mastering clean voiceover + transition SFX only (no FFmpeg synth pulse)."
    )
    return None, None, None


def _load_credits_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"assets": {}, "music": {}, "loops": {}, "models": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"assets": {}, "music": {}, "loops": {}, "models": {}}
    except Exception:
        return {"assets": {}, "music": {}, "loops": {}, "models": {}}


def write_short_credits(
    credits_path: Path,
    title: str,
    hook: str,
    music_credit: dict[str, str] | None,
    music_filename: str | None,
    used_motifs: list[str],
    used_loops: list[str],
    used_models: list[str],
    manifest: dict[str, Any],
) -> None:
    lines = [
        f"TITLE: {title}",
        "FORMAT: YouTube Short (9:16, 1080x1920, 30fps, Local Remotion Renderer)",
        "",
        "HOOK:",
        hook,
        "",
        "MUSIC:",
    ]
    local_music_credits = manifest.get("music") if isinstance(manifest.get("music"), dict) else {}
    if music_filename and music_filename in local_music_credits:
        mc = local_music_credits[music_filename]
        lines.append(
            f"- {mc.get('title', music_filename)} — {mc.get('author', 'Unknown')} ({mc.get('license', 'CC')})"
        )
        if mc.get("url"):
            lines.append(f"  Source: {mc['url']}")
    elif music_credit:
        lines.append(
            f"- {music_credit.get('title', 'Background Track')} — "
            f"{music_credit.get('author', 'Unknown')} ({music_credit.get('license', 'Free/CC')})"
        )
        if music_credit.get("source"):
            lines.append(f"  Source: {music_credit['source']}")
    else:
        lines.append(
            "- None (clean voiceover + transition SFX only; add a CC0 / CC BY 4.0 / YouTube Audio Library track to ./assets/music/)"
        )

    assets_map = manifest.get("assets") if isinstance(manifest.get("assets"), dict) else {}
    loops_map = manifest.get("loops") if isinstance(manifest.get("loops"), dict) else {}
    models_map = manifest.get("models") if isinstance(manifest.get("models"), dict) else {}

    cc_by_lines: list[str] = []
    for mid in sorted(set(used_motifs)):
        info = assets_map.get(mid)
        if isinstance(info, dict):
            lic = str(info.get("license") or "CC0-1.0")
            if info.get("requires_attribution") or "cc-by" in lic.lower() or "by" in lic.lower():
                cc_by_lines.append(
                    f"- Motif '{mid}': {info.get('title', mid)} — {info.get('author', 'Unknown')} ({lic})"
                )
    for lid in sorted(set(used_loops)):
        info = loops_map.get(lid)
        if isinstance(info, dict):
            cc_by_lines.append(
                f"- Loop '{lid}': {info.get('title', lid)} — {info.get('author', 'Unknown')} ({info.get('license', 'CC')})"
            )
    used_procedural: list[str] = []
    for mdid in sorted(set(used_models)):
        if mdid.startswith("proc_"):
            used_procedural.append(mdid)
            continue
        info = models_map.get(mdid)
        if isinstance(info, dict):
            cc_by_lines.append(
                f"- 3D Model '{mdid}': {info.get('title', mdid)} — {info.get('author', 'Unknown')} ({info.get('license', 'CC')})"
            )
    if used_procedural:
        cc_by_lines.append(
            f"- Procedural 3D Props ({len(used_procedural)}): generated locally via deterministic glTF 2.0 builder (CC0-1.0, Original)"
        )

    lines.extend(["", "VISUAL ASSETS & CC-BY ATTRIBUTIONS:"])
    if cc_by_lines:
        lines.extend(cc_by_lines)
    else:
        lines.append(f"- Local CC0 vector motifs ({', '.join(sorted(set(used_motifs))) or 'default'})")

    credits_path.parent.mkdir(parents=True, exist_ok=True)
    credits_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


def _assemble_short_voice_and_sfx(
    beat_audio: list[dict[str, Any]],
    total_dur: float,
    out_wav: Path,
) -> None:
    """Concatenate per-beat voiceovers and overlay beat-aligned SFX cues onto one 48kHz stereo track."""
    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    inputs: list[str] = []
    parts: list[str] = []
    vo_labels: list[str] = []
    sfx_entries: list[tuple[int, int]] = []  # (input_idx, start_ms)

    for idx, item in enumerate(beat_audio):
        dur = float(item["duration_sec"])
        inputs.extend(["-i", str(item["vo_path"])])
        in_idx = len(inputs) // 2 - 1
        parts.append(
            f"[{in_idx}:a]{a_norm},highpass=f=75,apad=whole_dur={dur:.3f},atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[vo{idx}]"
        )
        vo_labels.append(f"[vo{idx}]")

        sfx_path = item.get("sfx_path")
        if sfx_path and Path(sfx_path).is_file() and _is_valid_audio_file(Path(sfx_path), min_duration=0.04):
            inputs.extend(["-i", str(sfx_path)])
            sfx_idx = len(inputs) // 2 - 1
            start_ms = max(0, int(round(float(item["start_sec"]) * 1000)))
            sfx_entries.append((sfx_idx, start_ms))

    parts.append(f"{''.join(vo_labels)}concat=n={len(vo_labels)}:v=0:a=1,{a_norm}[vo_all]")

    if sfx_entries:
        mix_inputs = ["[vo_all]"]
        for s_i, (in_idx, delay_ms) in enumerate(sfx_entries):
            parts.append(
                f"[{in_idx}:a]{a_norm},volume={SFX_VOLUME:.2f},atrim=0:3.0,"
                f"adelay={delay_ms}|{delay_ms},apad=whole_dur={total_dur:.3f},atrim=0:{total_dur:.3f}[sfx{s_i}]"
            )
            mix_inputs.append(f"[sfx{s_i}]")
        parts.append(
            f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=0:normalize=0,{a_norm}[mixout]"
        )
        final_label = "[mixout]"
    else:
        final_label = "[vo_all]"

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", ";".join(parts),
        "-map", final_label,
        "-t", f"{total_dur:.3f}",
        "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
        str(out_wav),
    ]
    run_ffmpeg(cmd, context="assemble_short_voice_sfx")


def _mux_short_final(
    visual_mp4: Path,
    voice_sfx_wav: Path,
    bgm_path: Path | None,
    bgm_volume: float,
    total_dur: float,
    out_mp4: Path,
) -> None:
    """Master Short video (1080x1920@30fps yuv420p) with sidechain-ducked BGM and loudnorm=-14 LUFS."""
    fade_out_start = max(0.4, total_dur - 2.0)
    v_norm = (
        f"scale={SHORT_WIDTH}:{SHORT_HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={SHORT_WIDTH}:{SHORT_HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={SHORT_FPS},format=yuv420p"
    )
    a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    post_loudnorm = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"

    if bgm_path is not None and _is_valid_audio_file(bgm_path):
        fc = (
            f"[0:v]{v_norm}[vout];"
            f"[1:a]{a_norm},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,asplit=2[vo_main][vo_sc];"
            f"[2:a]{a_norm},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={bgm_volume:.3f},afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_start:.2f}:d=2.0[bgm];"
            "[bgm][vo_sc]sidechaincompress=threshold=0.04:ratio=2.8:attack=100:release=500:makeup=1[bgm_duck];"
            f"[vo_main][bgm_duck]amix=inputs=2:duration=first:dropout_transition=1:normalize=0,{post_loudnorm}[aout]"
        )
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(visual_mp4),
            "-i", str(voice_sfx_wav),
            "-stream_loop", "-1", "-i", str(bgm_path),
            "-t", f"{total_dur:.3f}",
            "-filter_complex", fc,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(SHORT_FPS), "-video_track_timescale", "90000",
            "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ]
    else:
        fc = f"[0:v]{v_norm}[vout];[1:a]{a_norm},atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,{post_loudnorm}[aout]"
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(visual_mp4),
            "-i", str(voice_sfx_wav),
            "-t", f"{total_dur:.3f}",
            "-filter_complex", fc,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(SHORT_FPS), "-video_track_timescale", "90000",
            "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(out_mp4),
        ]
    run_ffmpeg(cmd, context="mux_short_final")


def invoke_remotion_render(
    remotion_dir: Path,
    beats_json: Path,
    visual_out_mp4: Path,
    use_swangle: bool = True,
    gl_mode: str = "",
) -> None:
    """Invoke Remotion CLI via subprocess to render 1080x1920@30fps visual video.
    Supports GPU backends (e.g. 'angle', 'egl' on Colab T4) and CPU-safe 'swangle'
    (GitHub Actions), gracefully falling back to webgl_enabled=false pure 2D templates.
    """
    if not remotion_dir.is_dir():
        raise RuntimeError(f"Remotion project directory missing: {remotion_dir}")
    npx_bin = shutil.which("npx")
    if not npx_bin:
        raise RuntimeError("npx (Node.js) is required to run Remotion Short rendering.")

    visual_out_mp4.parent.mkdir(parents=True, exist_ok=True)
    effective_gl = str(gl_mode or ("swangle" if use_swangle else "")).strip().lower()
    attempts: list[str] = []
    if effective_gl == "egl":
        attempts = ["egl", "angle", "swangle"]
    elif effective_gl == "angle":
        attempts = ["angle", "egl", "swangle"]
    elif effective_gl:
        attempts = [effective_gl]

    last_code = 1
    for mode in attempts:
        cmd = [
            npx_bin, "remotion", "render",
            "ShortMain",
            str(visual_out_mp4.resolve()),
            f"--props={beats_json.resolve()}",
            "--codec=h264",
            "--pixel-format=yuv420p",
            f"--gl={mode}",
        ]
        log(f"Running Remotion (gl={mode}): {' '.join(cmd)}")
        proc = subprocess.run(cmd, cwd=str(remotion_dir), text=True)
        last_code = proc.returncode
        if last_code == 0 and visual_out_mp4.is_file() and visual_out_mp4.stat().st_size >= 1024:
            return
        log(f"  [Remotion fallback] gl={mode} exited with code {last_code}; trying next backend...")

    log("  [Remotion fallback] WebGL render backends failed; retrying with pure 2D layered templates (webgl_enabled=false)...")
    try:
        payload = json.loads(beats_json.read_text(encoding="utf-8"))
        payload["webgl_enabled"] = False
        beats_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        log(f"  [Remotion fallback] Warning updating beats.json: {exc}")
    fallback_cmd = [
        npx_bin, "remotion", "render",
        "ShortMain",
        str(visual_out_mp4.resolve()),
        f"--props={beats_json.resolve()}",
        "--codec=h264",
        "--pixel-format=yuv420p",
    ]
    log(f"Running Remotion (2D fallback): {' '.join(fallback_cmd)}")
    proc = subprocess.run(fallback_cmd, cwd=str(remotion_dir), text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Remotion render failed with exit code {proc.returncode} (last GL exit={last_code}).")
    if not visual_out_mp4.is_file() or visual_out_mp4.stat().st_size < 1024:
        raise RuntimeError(f"Remotion finished without producing a valid output video: {visual_out_mp4}")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(line_buffering=True)
            except Exception:
                pass
    load_dotenv()

    parser = argparse.ArgumentParser(description="Render a 9:16 animated explainer YouTube Short locally via Remotion + FFmpeg.")
    parser.add_argument("--script", required=True, help="Path to Short script JSON")
    parser.add_argument("--output-dir", default="output/short_1", help="Per-run output directory")
    parser.add_argument("--root-output-dir", default="output", help="Shared output dir for beats.json, short_visual.mp4, credits.txt")
    parser.add_argument("--motifs-dir", default="assets/motifs", help="Local motif SVGs/PNGs + manifest.json")
    parser.add_argument("--loops-dir", default="assets/loops", help="Optional local pre-baked .mp4/.webm loops")
    parser.add_argument("--models-dir", default="assets/models", help="Optional local CC0/CC-BY 3D models")
    parser.add_argument("--rigs-dir", default="assets/rigs", help="Optional local rigged human/character .glb/.gltf templates")
    parser.add_argument("--generated-models-dir", default="", help="Optional cache dir for procedural .glb props (default: <models-dir>/generated)")
    parser.add_argument("--music-dir", default="assets/music", help="Local instrumental music beds")
    parser.add_argument("--sfx-dir", default="assets/sfx", help="Local transition SFX one-shots")
    parser.add_argument("--credits-manifest", default="assets/credits_manifest.json", help="Attribution manifest JSON")
    parser.add_argument("--remotion-dir", default="remotion_shorts", help="Path to Remotion project")
    parser.add_argument("--voice", default=os.getenv("EDGE_TTS_VOICE", "en-US-AndrewNeural"))
    parser.add_argument("--bgm-volume", type=float, default=float(os.getenv("BGM_VOLUME", "0.14")))
    parser.add_argument("--max-beats", type=int, default=0, help="Limit render to first N beats (0 = all)")
    parser.add_argument("--test-render", action="store_true", help="Render first 3 beats only")
    parser.add_argument("--gl-mode", default="", choices=["", "swangle", "angle", "egl"], help="Remotion WebGL backend (use angle/egl on Colab T4 GPU)")
    parser.add_argument("--no-procedural-props", action="store_true", help="Skip procedural primitive .glb fallback; use only real local .glb/.gltf models or full-frame 2D motion templates")
    parser.add_argument("--editorial-palette", action="store_true", help="Lock the entire Short to the unified matte editorial palette")
    parser.add_argument("--keep-temp", action="store_true", help="Keep intermediate temp files")
    parser.add_argument("--category-id", default=os.getenv("YOUTUBE_CATEGORY_ID", "27"))
    parser.add_argument("--privacy-status", default=os.getenv("YOUTUBE_PRIVACY_STATUS", "private"))
    parser.add_argument("--notify-subscribers", action="store_true")
    parser.add_argument("--upload", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.output_dir).resolve()
    root_out = Path(args.root_output_dir).resolve()
    motifs_dir = Path(args.motifs_dir).resolve()
    loops_dir = Path(args.loops_dir).resolve()
    models_dir = Path(args.models_dir).resolve()
    rigs_dir = Path(args.rigs_dir).resolve()
    generated_models_dir = (
        Path(args.generated_models_dir).resolve()
        if str(args.generated_models_dir).strip()
        else (models_dir / "generated")
    )
    music_dir = Path(args.music_dir).resolve()
    sfx_dir = Path(args.sfx_dir).resolve()
    remotion_dir = Path(args.remotion_dir).resolve()
    work_dir = out_dir / "work"
    assets_cache_dir = out_dir / "cache"
    out_dir.mkdir(parents=True, exist_ok=True)
    root_out.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    assets_cache_dir.mkdir(parents=True, exist_ok=True)

    script = json.loads(Path(args.script).resolve().read_text(encoding="utf-8"))
    motif_manifest = load_motif_manifest(motifs_dir / "manifest.json")
    credits_manifest = _load_credits_manifest(Path(args.credits_manifest).resolve())

    title = str(script.get("title") or "Explainer Short").strip()
    hook = str(script.get("hook") or "").strip()
    payoff = str(script.get("payoff_callback") or "").strip()
    music_mood = str(script.get("music_mood") or "upbeat minimal explainer").strip()
    raw_beats = [b for b in (script.get("beats") or []) if isinstance(b, dict)]
    if not raw_beats:
        raise ValueError("Short script JSON contains no beats.")

    limit = 3 if args.test_render else max(0, int(args.max_beats))
    if limit > 0:
        raw_beats = raw_beats[:limit]

    models_manifest = load_models_manifest(models_dir / "manifest.json")

    # Pre-resolve local motifs, 3D models (local -> rigs -> procedural prop builder -> 2D fallback)
    resolved_preview: list[dict[str, Any]] = []
    used_motifs: list[str] = []
    used_loops: list[str] = []
    used_models: list[str] = []
    asset_source_counts: dict[str, int] = {}
    procedural_cache_hits = 0
    prev_layout = ""
    for idx, b in enumerate(raw_beats):
        narration = str(b.get("narration") or "").strip()
        if not narration:
            continue
        label = str(b.get("onscreen_label") or "").strip()
        mid = resolve_motif_id(str(b.get("motif_id") or ""), narration, label, motif_manifest)
        validated_manifest_model = validate_model_id(str(b.get("model_id") or ""), models_manifest)
        raw_model_hint = validated_manifest_model or str(b.get("model_id") or "").strip()
        prop_kind_hint = normalize_prop_kind(b.get("prop_kind"))
        is_human_hint = bool(b.get("is_human") is True)
        layout = normalize_layout(b.get("layout"), narration, label, idx, prev_layout=prev_layout)
        prev_layout = layout
        camera_move = normalize_camera_move(b.get("camera_move"), layout, idx)
        scene_data = extract_scene_data(b.get("scene_data"), layout, narration, label)
        tr = normalize_transition(b.get("transition"), idx)
        sfx = normalize_sfx(b.get("sfx_tag"), tr)
        asset_info = _find_local_motif_asset(mid, motif_manifest, motifs_dir, loops_dir, models_dir)

        prop_spec = {
            "model_id": raw_model_hint,
            "motif_id": mid,
            "prop_kind": prop_kind_hint,
            "is_human": is_human_hint,
            "layout": layout,
            "narration": narration,
            "onscreen_label": label,
            "accent_color": asset_info["accent_color"],
        }
        if args.no_procedural_props:
            # Strict real-model mode (Colab): accept only verified real local .glb/.gltf files
            model_file = None
            resolved_model_id = ""
            asset_source = "motif_2d_fallback"
            mesh_stats = {}
            is_human_flag = False
            prop_kind_val = ""
            prop_hash_val = ""
            cache_hit_flag = False
            cand_names: list[str] = []
            if raw_model_hint:
                cand_names.append(raw_model_hint)
                if not raw_model_hint.lower().endswith((".glb", ".gltf")):
                    cand_names.extend([f"{raw_model_hint}.glb", f"{raw_model_hint}.gltf"])
            cand_names.extend([f"{mid}.glb", f"{mid}.gltf"])
            for search_dir, src_tag in ((models_dir, "local_model"), (rigs_dir, "local_rig")):
                if not search_dir.is_dir():
                    continue
                for cname in cand_names:
                    cand = search_dir / cname
                    if cand.is_file() and cand.stat().st_size > 0:
                        model_file = cand
                        resolved_model_id = cand.name
                        asset_source = src_tag
                        is_human_flag = src_tag == "local_rig" or is_human_hint
                        break
                if model_file is not None:
                    break
            if model_file is None and is_human_hint:
                asset_source = "rig_missing_silhouette_2d"
                is_human_flag = True
            res_3d = {
                "model_file": model_file,
                "model_id": resolved_model_id,
                "asset_source": asset_source,
                "is_human_beat": is_human_flag,
                "prop_kind": prop_kind_val,
                "prop_hash": prop_hash_val,
                "cache_hit": cache_hit_flag,
                "mesh_stats": mesh_stats,
                "reason": "no_procedural_props enabled; using full-frame layered motion template." if model_file is None else "",
            }
        else:
            res_3d = resolve_beat_3d_asset(
                spec=prop_spec,
                models_dir=models_dir,
                rigs_dir=rigs_dir,
                generated_cache_dir=generated_models_dir,
            )
        model_file: Path | None = res_3d.get("model_file")
        resolved_model_id = str(res_3d.get("model_id") or "")
        asset_source = str(res_3d.get("asset_source") or "motif_2d_fallback")
        asset_source_counts[asset_source] = asset_source_counts.get(asset_source, 0) + 1
        if asset_source == "procedural_glb" and res_3d.get("cache_hit"):
            procedural_cache_hits += 1

        mesh_stats = res_3d.get("mesh_stats") or {}
        if asset_source == "procedural_glb":
            log(
                f"  [prop #{idx + 1}] procedural_glb kind='{res_3d.get('prop_kind')}' "
                f"hash={res_3d.get('prop_hash')} cache_hit={res_3d.get('cache_hit')} "
                f"verts={mesh_stats.get('vertices')} tris={mesh_stats.get('triangles')} "
                f"bbox={mesh_stats.get('bbox_size')}"
            )
        elif asset_source == "local_model" or asset_source == "local_rig":
            log(
                f"  [prop #{idx + 1}] {asset_source}='{resolved_model_id}' "
                f"verts={mesh_stats.get('vertices')} tris={mesh_stats.get('triangles')}"
            )
        else:
            log(f"  [prop #{idx + 1}] {asset_source}: {res_3d.get('reason')}")

        used_motifs.append(mid)
        if asset_info["loop_file"]:
            used_loops.append(mid)
        if model_file is not None:
            used_models.append(resolved_model_id or model_file.name)
        resolved_preview.append({
            "beat_number": len(resolved_preview) + 1,
            "narration": narration,
            "model_id": resolved_model_id if model_file is not None else "",
            "model_file": model_file,
            "asset_source": asset_source,
            "is_human_beat": bool(res_3d.get("is_human_beat")),
            "prop_kind": res_3d.get("prop_kind") or "",
            "prop_hash": res_3d.get("prop_hash") or "",
            "cache_hit": bool(res_3d.get("cache_hit")),
            "mesh_stats": mesh_stats,
            "motif_id": mid,
            "layout": layout,
            "camera_move": camera_move,
            "scene_data": scene_data,
            "onscreen_label": label,
            "transition": tr,
            "sfx_tag": sfx,
            "accent_color": (
                MATTE_EDITORIAL_ACCENTS[idx % len(MATTE_EDITORIAL_ACCENTS)]
                if args.editorial_palette
                else asset_info["accent_color"]
            ),
            "asset_file": asset_info["asset_file"],
            "loop_file": asset_info["loop_file"],
            "is_payoff": idx == len(raw_beats) - 1,
        })

    if not resolved_preview:
        raise ValueError("Short script contains zero non-empty narration beats.")

    credits_path_run = out_dir / "credits.txt"
    credits_path_root = root_out / "credits.txt"
    beats_json_root = root_out / "beats.json"
    beats_json_run = out_dir / "beats.json"

    if args.dry_run:
        cursor_f = 0
        dry_beats: list[dict[str, Any]] = []
        for item in resolved_preview:
            est_sec = max(3.0, len(item["narration"].split()) / 2.6)
            est_frames = max(30, int(round(est_sec * SHORT_FPS)))
            dry_beats.append({
                "beat_number": item["beat_number"],
                "narration": item["narration"],
                "model_id": item["model_id"],
                "model_path": f"assets/models/{item['model_file'].name}" if item["model_file"] is not None else None,
                "asset_source": item["asset_source"],
                "is_human_beat": item["is_human_beat"],
                "prop_kind": item["prop_kind"] or None,
                "prop_hash": item["prop_hash"] or None,
                "cache_hit": item["cache_hit"],
                "mesh_stats": item["mesh_stats"],
                "motif_id": item["motif_id"],
                "layout": item["layout"],
                "camera_move": item["camera_move"],
                "scene_data": item["scene_data"],
                "asset_data_url": _file_to_data_url(item["asset_file"]) if item["asset_file"] else "",
                "accent_color": item["accent_color"],
                "onscreen_label": item["onscreen_label"],
                "transition": item["transition"],
                "sfx_tag": item["sfx_tag"],
                "start_frame": cursor_f,
                "duration_frames": est_frames,
                "duration_sec": round(est_frames / SHORT_FPS, 3),
                "is_payoff": item["is_payoff"],
            })
            cursor_f += est_frames

        payload = {
            "title": title,
            "hook": hook,
            "payoff_callback": payoff,
            "fps": SHORT_FPS,
            "width": SHORT_WIDTH,
            "height": SHORT_HEIGHT,
            "total_frames": cursor_f,
            "webgl_enabled": True,
            "palette": MATTE_EDITORIAL_PALETTE if args.editorial_palette else (motif_manifest.get("palette") or {}),
            "beats": dry_beats,
        }
        beats_json_root.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        beats_json_run.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        write_short_credits(
            credits_path_root, title, hook, None, None,
            used_motifs, used_loops, used_models, credits_manifest,
        )
        shutil.copyfile(credits_path_root, credits_path_run)
        report = {
            "mode": "dry-run",
            "format": "short",
            "title": title,
            "resolution": f"{SHORT_WIDTH}x{SHORT_HEIGHT}",
            "beatCount": len(dry_beats),
            "estimatedDurationSec": round(cursor_f / SHORT_FPS, 2),
            "usedMotifs": sorted(set(used_motifs)),
            "assetSources": asset_source_counts,
            "proceduralCacheHits": procedural_cache_hits,
            "remotionDirExists": remotion_dir.is_dir(),
            "npxAvailable": shutil.which("npx") is not None,
            "ffmpegAvailable": shutil.which("ffmpeg") is not None,
            "ffprobeAvailable": shutil.which("ffprobe") is not None,
            "beatsPath": str(beats_json_root),
            "creditsPath": str(credits_path_root),
        }
        print(json.dumps(report, indent=2), flush=True)
        shutil.rmtree(work_dir, ignore_errors=True)
        return 0

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg and ffprobe must be installed on PATH.")

    cache = ApiCache(assets_cache_dir / "sfx_music_cache.json")
    freesound_key = os.getenv("FREESOUND_API_KEY", "").strip()
    remotion_public_loops = remotion_dir / "public" / "assets" / "loops"
    remotion_public_models = remotion_dir / "public" / "assets" / "models"
    remotion_public_loops.mkdir(parents=True, exist_ok=True)
    remotion_public_models.mkdir(parents=True, exist_ok=True)

    remotion_beats: list[dict[str, Any]] = []
    beat_audio: list[dict[str, Any]] = []
    all_cues: list[tuple[float, float, str]] = []
    cursor_frame = 0
    total_beats = len(resolved_preview)

    try:
        for idx, item in enumerate(resolved_preview, start=1):
            vo_path = work_dir / f"short_vo_{idx:03d}.mp3"
            log(f"[Short {idx}/{total_beats}] Voiceover ({len(item['narration'].split())} words) motif='{item['motif_id']}'...")
            cues = asyncio.run(
                asyncio.wait_for(synthesize_voiceover_with_cues(item["narration"], args.voice, vo_path), timeout=180)
            )
            raw_dur = probe_duration(vo_path)
            # Slight breathing gap after each beat so transitions feel snappy
            beat_dur = max(1.8, raw_dur + 0.18)
            dur_frames = max(30, int(round(beat_dur * SHORT_FPS)))
            aligned_dur = dur_frames / SHORT_FPS
            start_sec = cursor_frame / SHORT_FPS

            if cues:
                for st, en, txt in cues:
                    all_cues.append((start_sec + st, start_sec + min(aligned_dur, en), txt))
            else:
                all_cues.extend(split_caption_lines(item["narration"], raw_dur, start_sec))

            sfx_path = _resolve_short_sfx(item["sfx_tag"], sfx_dir, work_dir, freesound_key, cache)
            loop_rel_path = ""
            if item["loop_file"]:
                dest_loop = remotion_public_loops / item["loop_file"].name
                shutil.copyfile(item["loop_file"], dest_loop)
                loop_rel_path = f"assets/loops/{item['loop_file'].name}"

            model_rel_path = ""
            if item["model_file"] is not None:
                dest_model = remotion_public_models / item["model_file"].name
                shutil.copyfile(item["model_file"], dest_model)
                model_rel_path = f"assets/models/{item['model_file'].name}"

            data_url = _file_to_data_url(item["asset_file"]) if (item["asset_file"] and not loop_rel_path) else ""

            remotion_beats.append({
                "beat_number": item["beat_number"],
                "narration": item["narration"],
                "model_id": item["model_id"],
                "model_path": model_rel_path or None,
                "asset_source": item["asset_source"],
                "is_human_beat": item["is_human_beat"],
                "prop_kind": item["prop_kind"] or None,
                "prop_hash": item["prop_hash"] or None,
                "cache_hit": item["cache_hit"],
                "mesh_stats": item["mesh_stats"],
                "motif_id": item["motif_id"],
                "layout": item["layout"],
                "camera_move": item["camera_move"],
                "scene_data": item["scene_data"],
                "asset_data_url": data_url,
                "loop_path": loop_rel_path or None,
                "accent_color": item["accent_color"],
                "onscreen_label": item["onscreen_label"],
                "transition": item["transition"],
                "sfx_tag": item["sfx_tag"],
                "start_frame": cursor_frame,
                "duration_frames": dur_frames,
                "duration_sec": round(aligned_dur, 3),
                "is_payoff": item["is_payoff"],
            })
            beat_audio.append({
                "vo_path": vo_path,
                "sfx_path": sfx_path,
                "start_sec": start_sec,
                "duration_sec": aligned_dur,
            })
            cursor_frame += dur_frames

        total_dur = max(1.0, cursor_frame / SHORT_FPS)
        payload = {
            "title": title,
            "hook": hook,
            "payoff_callback": payoff,
            "fps": SHORT_FPS,
            "width": SHORT_WIDTH,
            "height": SHORT_HEIGHT,
            "total_frames": cursor_frame,
            "webgl_enabled": True,
            "palette": MATTE_EDITORIAL_PALETTE if args.editorial_palette else (motif_manifest.get("palette") or {}),
            "beats": remotion_beats,
        }
        beats_json_root.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        beats_json_run.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        write_srt_file(all_cues, out_dir / "captions.srt")
        log(f"Wrote beats manifest ({total_beats} beats, {total_dur:.2f}s, {cursor_frame} frames) -> {beats_json_root}")

        visual_mp4 = root_out / "short_visual.mp4"
        invoke_remotion_render(remotion_dir, beats_json_root, visual_mp4, gl_mode=args.gl_mode)

        voice_sfx_wav = work_dir / "short_voice_sfx.wav"
        log("Mixing voiceover + beat-aligned SFX cues (48kHz stereo)...")
        _assemble_short_voice_and_sfx(beat_audio, total_dur, voice_sfx_wav)

        bgm_path, music_credit, music_filename = _select_safe_short_music(
            music_dir=music_dir,
            credits_manifest=credits_manifest,
            mood=music_mood,
            work_dir=work_dir,
        )

        final_video = out_dir / "video.mp4"
        log(f"Mastering Short ({SHORT_WIDTH}x{SHORT_HEIGHT}@{SHORT_FPS}fps, sidechain duck + loudnorm=-14) -> {final_video.name}...")
        _mux_short_final(
            visual_mp4=visual_mp4,
            voice_sfx_wav=voice_sfx_wav,
            bgm_path=bgm_path,
            bgm_volume=max(0.05, min(0.26, args.bgm_volume)),
            total_dur=total_dur,
            out_mp4=final_video,
        )

        write_short_credits(
            credits_path_root, title, hook, music_credit, music_filename,
            used_motifs, used_loops, used_models, credits_manifest,
        )
        shutil.copyfile(credits_path_root, credits_path_run)
    finally:
        if not args.keep_temp:
            shutil.rmtree(work_dir, ignore_errors=True)

    credits_text = credits_path_root.read_text(encoding="utf-8")
    desc_base = str(script.get("youtube_description") or f"{hook}\n\n#Shorts").strip()
    if "#short" not in desc_base.lower():
        desc_base = f"{desc_base}\n\n#Shorts"
    full_description = f"{desc_base}\n\n---\n{credits_text}".strip()[:4900]
    (out_dir / "description.txt").write_text(full_description + "\n", encoding="utf-8")

    result_payload: dict[str, Any] = {
        "mode": "render",
        "format": "short",
        "title": title,
        "videoPath": str(final_video),
        "visualPath": str(visual_mp4),
        "beatsPath": str(beats_json_root),
        "creditsPath": str(credits_path_root),
        "captionsPath": str(out_dir / "captions.srt"),
        "resolution": f"{SHORT_WIDTH}x{SHORT_HEIGHT}",
        "fps": SHORT_FPS,
        "durationSec": round(total_dur, 2),
        "beatCount": total_beats,
        "usedMotifs": sorted(set(used_motifs)),
        "assetSources": asset_source_counts,
        "proceduralCacheHits": procedural_cache_hits,
        "privacyStatus": args.privacy_status,
    }

    if args.upload:
        log(f"Uploading Short video.mp4 to YouTube Data API v3 (privacy='{args.privacy_status}')...")
        result_payload["upload"] = upload_to_youtube_private(
            video_path=final_video,
            title=title,
            description=full_description,
            tags=list(script.get("tags") or ["shorts"]),
            category_id=args.category_id,
            privacy_status=args.privacy_status,
            notify_subscribers=bool(args.notify_subscribers),
        )

    (out_dir / "result.json").write_text(json.dumps(result_payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result_payload, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
