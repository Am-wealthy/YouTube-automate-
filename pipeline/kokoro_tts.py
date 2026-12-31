#!/usr/bin/env python3
"""
Human-sounding Long-Form documentary TTS powered by kokoro-onnx + FFmpeg silenceremove.

Downloads and caches `kokoro-v1.0.onnx` and `voices-v1.0.bin` automatically inside
KOKORO_MODEL_DIR (default: ~/.cache/kokoro-onnx), synthesizes expressive Kokoro-82M speech,
trims dead silence via FFmpeg `silenceremove` while preserving natural breath pauses, and
outputs clean 48 kHz stereo MP3 aligned for documentary captions and mastering.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_KOKORO_VOICE = "am_michael"
KOKORO_FALLBACK_VOICES: tuple[str, ...] = (
    "am_michael",  # Warm American male documentary narrator (primary)
    "bm_george",   # Crisp British male BBC-style documentary narrator
    "am_fenrir",   # Deep resonant American male narrator
    "am_adam",     # Clear natural American male narrator
    "bm_lewis",    # Calm British editorial narrator
)
DEFAULT_KOKORO_SPEED = 1.0
DEFAULT_KOKORO_SENTENCE_PAUSE_SEC = 0.22

# FFmpeg 4.4+-safe silenceremove chain: trims dead leading/trailing silence and squeezes
# unnaturally long internal pauses (>0.38s) without clipping consonants or natural cadence.
KOKORO_SILENCEREMOVE_FILTER = (
    "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-45dB:"
    "stop_periods=-1:stop_duration=0.38:stop_threshold=-45dB,"
    "areverse,"
    "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-45dB,"
    "areverse"
)

_MODEL_URLS: dict[str, tuple[str, ...]] = {
    "kokoro-v1.0.onnx": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx",
    ),
    "voices-v1.0.bin": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin",
    ),
}

_KOKORO_LOCK = threading.Lock()
_KOKORO_INSTANCE: Any = None
_KOKORO_PATHS: tuple[str, str] | None = None
_KOKORO_INIT_ERROR: str = ""


def default_model_dir() -> Path:
    env_dir = os.getenv("KOKORO_MODEL_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".cache" / "kokoro-onnx"


def is_kokoro_installed() -> bool:
    """Return True when both `kokoro_onnx` and `soundfile` are importable."""
    try:
        import kokoro_onnx  # noqa: F401
        import soundfile  # noqa: F401
        return True
    except Exception:
        return False


def _voice_lang(voice: str) -> str:
    env_lang = os.getenv("KOKORO_LANG", "").strip().lower()
    if env_lang:
        return env_lang
    v = str(voice or DEFAULT_KOKORO_VOICE).strip().lower()
    return "en-gb" if v.startswith("b") else "en-us"


def _download_file(urls: tuple[str, ...], dest: Path, min_bytes: int, timeout: int = 180) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size >= min_bytes:
        return True
    tmp = dest.with_suffix(dest.suffix + ".part")
    for url in urls:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "YouTubeAutomatePipeline/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:
                shutil.copyfileobj(resp, fh, length=1024 * 1024)
            if tmp.is_file() and tmp.stat().st_size >= min_bytes:
                tmp.replace(dest)
                return True
        except Exception:
            pass
        finally:
            if tmp.exists() and (not dest.is_file() or dest.stat().st_size < min_bytes):
                tmp.unlink(missing_ok=True)
    return False


def ensure_kokoro_models(model_dir: Path | None = None, allow_download: bool = True) -> tuple[Path, Path]:
    """Ensure `kokoro-v1.0.onnx` and `voices-v1.0.bin` exist on disk and return their paths."""
    target_dir = Path(model_dir) if model_dir is not None else default_model_dir()
    model_path = target_dir / "kokoro-v1.0.onnx"
    voices_path = target_dir / "voices-v1.0.bin"

    env_model = os.getenv("KOKORO_MODEL_PATH", "").strip()
    env_voices = os.getenv("KOKORO_VOICES_PATH", "").strip()
    if env_model:
        model_path = Path(env_model).expanduser()
    if env_voices:
        voices_path = Path(env_voices).expanduser()

    min_sizes = {
        "kokoro-v1.0.onnx": 50 * 1024 * 1024,  # ~310-326 MB full precision
        "voices-v1.0.bin": 5 * 1024 * 1024,    # ~28 MB voice embeddings
    }
    if not (model_path.is_file() and model_path.stat().st_size >= min_sizes["kokoro-v1.0.onnx"]):
        if not allow_download:
            raise FileNotFoundError(f"Kokoro model missing: {model_path}")
        ok = _download_file(_MODEL_URLS["kokoro-v1.0.onnx"], model_path, min_sizes["kokoro-v1.0.onnx"])
        if not ok:
            raise RuntimeError(f"Failed to download kokoro-v1.0.onnx to {model_path}")

    if not (voices_path.is_file() and voices_path.stat().st_size >= min_sizes["voices-v1.0.bin"]):
        if not allow_download:
            raise FileNotFoundError(f"Kokoro voices file missing: {voices_path}")
        ok = _download_file(_MODEL_URLS["voices-v1.0.bin"], voices_path, min_sizes["voices-v1.0.bin"])
        if not ok:
            raise RuntimeError(f"Failed to download voices-v1.0.bin to {voices_path}")

    return model_path, voices_path


def get_kokoro_engine(model_dir: Path | None = None, allow_download: bool = True) -> Any:
    """Thread-safe singleton loader for Kokoro-ONNX."""
    global _KOKORO_INSTANCE, _KOKORO_PATHS, _KOKORO_INIT_ERROR
    with _KOKORO_LOCK:
        if _KOKORO_INSTANCE is not None:
            return _KOKORO_INSTANCE
        if _KOKORO_INIT_ERROR:
            raise RuntimeError(_KOKORO_INIT_ERROR)
        if not is_kokoro_installed():
            _KOKORO_INIT_ERROR = "kokoro-onnx or soundfile is not installed."
            raise RuntimeError(_KOKORO_INIT_ERROR)
        try:
            from kokoro_onnx import Kokoro

            m_path, v_path = ensure_kokoro_models(model_dir=model_dir, allow_download=allow_download)
            _KOKORO_INSTANCE = Kokoro(str(m_path), str(v_path))
            _KOKORO_PATHS = (str(m_path), str(v_path))
            return _KOKORO_INSTANCE
        except Exception as exc:
            _KOKORO_INIT_ERROR = f"Kokoro-ONNX init failed: {exc}"
            raise RuntimeError(_KOKORO_INIT_ERROR) from exc


def reset_kokoro_cache() -> None:
    """Reset singleton cache (useful in tests)."""
    global _KOKORO_INSTANCE, _KOKORO_PATHS, _KOKORO_INIT_ERROR
    with _KOKORO_LOCK:
        _KOKORO_INSTANCE = None
        _KOKORO_PATHS = None
        _KOKORO_INIT_ERROR = ""


def _probe_duration(media_path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return max(0.05, float((res.stdout or "0").strip()))


def _clean_text_for_kokoro(text: str) -> str:
    """Normalize text for warm, natural Kokoro-82M prosody without stage tags or double symbols."""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", " ", str(text or ""))
    s = re.sub(r"[*_`#]+", "", s)
    s = s.replace("—", ", ").replace("–", ", ")
    s = re.sub(r"\.{4,}", "...", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _build_chunk_cues(chunk_text: str, start_sec: float, duration_sec: float) -> list[tuple[float, float, str]]:
    """Produce crisp caption cues scaled to the actual post-silenceremove spoken duration."""
    words = chunk_text.split()
    if not words or duration_sec <= 0.05:
        return []
    # Break into readable 4-7 word lines so captions stay crisp on 16:9 documentary frames
    max_words = 6
    lines: list[str] = []
    for i in range(0, len(words), max_words):
        lines.append(" ".join(words[i : i + max_words]))
    total_chars = max(1, sum(len(ln) for ln in lines))
    cursor = float(start_sec)
    cues: list[tuple[float, float, str]] = []
    for idx, ln in enumerate(lines):
        if idx == len(lines) - 1:
            end_s = float(start_sec) + float(duration_sec)
        else:
            share = max(0.22, (len(ln) / total_chars) * float(duration_sec))
            end_s = min(float(start_sec) + float(duration_sec) - 0.05, cursor + share)
        if end_s > cursor + 0.05:
            cues.append((cursor, end_s, ln))
            cursor = end_s
    return cues


def build_silenceremove_ffmpeg_cmd(
    raw_wav: Path,
    out_mp3: Path,
    leading_silence_sec: float = 0.0,
) -> list[str]:
    """Build FFmpeg command applying silenceremove + gentle warm EQ + optional lead pause."""
    lead = max(0.0, float(leading_silence_sec))
    af_parts = [
        "highpass=f=70",
        "lowpass=f=12000",
        KOKORO_SILENCEREMOVE_FILTER,
        "aresample=48000:async=1:first_pts=0",
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
    ]
    if lead >= 0.01:
        lead_ms = int(round(lead * 1000))
        af_parts.append(f"adelay={lead_ms}|{lead_ms}")
    return [
        "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(raw_wav),
        "-af", ",".join(af_parts),
        "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        str(out_mp3),
    ]


def synthesize_kokoro_voiceover(
    sentences: list[str],
    out_mp3: Path,
    voice: str = DEFAULT_KOKORO_VOICE,
    speed: float = DEFAULT_KOKORO_SPEED,
    sentence_pause_sec: float = DEFAULT_KOKORO_SENTENCE_PAUSE_SEC,
    leading_silence_sec: float = 0.0,
    allow_download: bool = True,
) -> tuple[list[tuple[float, float, str]], str]:
    """Synthesize sentences with Kokoro-ONNX and apply FFmpeg silenceremove.

    Returns (caption_cues, voice_used).
    """
    import soundfile as sf

    clean_sents = [_clean_text_for_kokoro(s) for s in (sentences or []) if _clean_text_for_kokoro(s)]
    if not clean_sents:
        raise ValueError("Cannot synthesize empty narration with Kokoro-ONNX.")

    kokoro = get_kokoro_engine(allow_download=allow_download)
    req_voice = str(os.getenv("KOKORO_VOICE", "").strip() or voice or DEFAULT_KOKORO_VOICE)
    try:
        req_speed = float(os.getenv("KOKORO_SPEED", "").strip() or speed or DEFAULT_KOKORO_SPEED)
    except ValueError:
        req_speed = DEFAULT_KOKORO_SPEED
    req_speed = max(0.80, min(1.25, req_speed))

    voices_to_try: list[str] = []
    for cand in (req_voice, *KOKORO_FALLBACK_VOICES):
        c = str(cand or "").strip()
        if c and c not in voices_to_try:
            voices_to_try.append(c)

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    for cand_voice in voices_to_try:
        lang = _voice_lang(cand_voice)
        part_mp3s: list[Path] = []
        part_durs: list[float] = []
        try:
            with tempfile.TemporaryDirectory(prefix="kokoro_tts_") as td:
                td_path = Path(td)
                for idx, sent in enumerate(clean_sents):
                    with _KOKORO_LOCK:
                        samples, sr = kokoro.create(sent, voice=cand_voice, speed=req_speed, lang=lang)
                    if samples is None or len(samples) == 0:
                        raise RuntimeError(f"Kokoro returned empty audio for chunk {idx + 1}.")
                    raw_wav = td_path / f"raw_{idx:02d}.wav"
                    clean_mp3 = td_path / f"clean_{idx:02d}.mp3"
                    sf.write(str(raw_wav), samples, int(sr))
                    # Apply silenceremove per sentence so dead air before/after/inside is trimmed cleanly
                    res = subprocess.run(
                        build_silenceremove_ffmpeg_cmd(raw_wav, clean_mp3, leading_silence_sec=0.0),
                        capture_output=True,
                        text=True,
                    )
                    if res.returncode != 0 or not clean_mp3.is_file() or clean_mp3.stat().st_size < 512:
                        # Fallback to simple conversion if a very quiet/short word got trimmed too aggressively
                        fb_res = subprocess.run(
                            [
                                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                                "-i", str(raw_wav),
                                "-af", "highpass=f=70,lowpass=f=12000,aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
                                "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                                str(clean_mp3),
                            ],
                            capture_output=True,
                            text=True,
                        )
                        if fb_res.returncode != 0 or not clean_mp3.is_file():
                            raise RuntimeError(f"FFmpeg Kokoro encode failed: {(res.stderr or fb_res.stderr or '')[-300:]}")
                    part_mp3s.append(clean_mp3)
                    part_durs.append(_probe_duration(clean_mp3))

                lead = max(0.0, float(leading_silence_sec))
                gap = max(0.0, float(sentence_pause_sec))
                a_norm = "aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
                if len(part_mp3s) == 1 and lead < 0.01:
                    shutil.copyfile(part_mp3s[0], out_mp3)
                    offsets = [0.0]
                else:
                    cmd: list[str] = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
                    for p in part_mp3s:
                        cmd.extend(["-i", str(p)])
                    f_parts: list[str] = []
                    labels: list[str] = []
                    offsets = []
                    cursor = 0.0
                    if lead >= 0.01:
                        f_parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000:d={lead:.3f},{a_norm},asetpts=PTS-STARTPTS[sil_lead]")
                        labels.append("[sil_lead]")
                        cursor += lead
                    for i, dur in enumerate(part_durs):
                        offsets.append(cursor)
                        f_parts.append(f"[{i}:a]{a_norm},asetpts=PTS-STARTPTS[sp{i}]")
                        labels.append(f"[sp{i}]")
                        cursor += dur
                        if i < len(part_mp3s) - 1 and gap >= 0.01:
                            f_parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000:d={gap:.3f},{a_norm},asetpts=PTS-STARTPTS[sil_{i}]")
                            labels.append(f"[sil_{i}]")
                            cursor += gap
                    f_parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1,{a_norm}[aout]")
                    cmd.extend([
                        "-filter_complex", ";".join(f_parts),
                        "-map", "[aout]",
                        "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        str(out_mp3),
                    ])
                    res_join = subprocess.run(cmd, capture_output=True, text=True)
                    if res_join.returncode != 0:
                        raise RuntimeError(f"FFmpeg Kokoro join failed: {(res_join.stderr or '')[-300:]}")

                cues: list[tuple[float, float, str]] = []
                for sent, off, dur in zip(clean_sents, offsets, part_durs):
                    cues.extend(_build_chunk_cues(sent, off, dur))
                return cues, cand_voice
        except Exception as exc:
            last_err = exc
            out_mp3.unlink(missing_ok=True)
            continue

    raise RuntimeError(f"All Kokoro-ONNX voices failed: {last_err}")
