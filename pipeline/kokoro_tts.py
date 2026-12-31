#!/usr/bin/env python3
"""
Topic-agnostic, human-sounding TTS powered by Kokoro-82M ONNX + FFmpeg studio mastering.

Used as the PRIMARY (and non-robotic) voice engine for BOTH Shorts and Long-form documentaries:
- Caches `kokoro-v1.0.onnx` and `voices-v1.0.bin` inside `models/kokoro` (or KOKORO_MODEL_DIR).
- Downloads model files ONLY if missing.
- Generates audio per FULL beat (NOT sentence-by-sentence) so intonation flows naturally across sentences.
- Trims ONLY leading and trailing silence with the exact FFmpeg silenceremove filter.
- Applies the studio vocal chain (highpass, warmth EQ, presence EQ, compression, loudnorm -16 LUFS).
- Logs selected voice, speed, and final audio duration per beat.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent

DEFAULT_KOKORO_VOICE = "am_michael"
KOKORO_DOCUMENTARY_VOICES: tuple[str, ...] = (
    "am_michael",  # Warm US male documentary narrator (primary default)
    "bm_george",   # Crisp UK male documentary narrator
    "af_heart",    # Warm natural US female narrator
    "am_fenrir",   # Deep resonant US male narrator
    "am_adam",     # Clear natural US male narrator
    "bm_lewis",    # Calm UK editorial narrator
)
KOKORO_FALLBACK_VOICES: tuple[str, ...] = KOKORO_DOCUMENTARY_VOICES

# Default natural documentary speaking speed (within requested 1.02 - 1.05 range)
DEFAULT_KOKORO_SPEED = 1.03
MIN_KOKORO_SPEED = 0.90
MAX_KOKORO_SPEED = 1.15

# Controlled tight beat pauses (seconds)
NORMAL_BEAT_PAUSE_SEC = 0.20   # 150-250 ms for normal transitions
REVEAL_BEAT_PAUSE_SEC = 0.35   # 300-400 ms before a major reveal

# Small tail padding around silence trimming so audio seams never clip final words/syllables
TTS_TAIL_PAD_SEC = 0.12        # padded before silenceremove so trailing phonemes stay intact
TTS_POST_TRIM_PAD_SEC = 0.06   # gentle cushion after trim before stitching next beat

# Exact requested leading/trailing silence trim filter (preserves natural mid-sentence breathing)
KOKORO_SILENCEREMOVE_FILTER = (
    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-40dB,"
    "areverse,"
    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-40dB,"
    "areverse"
)

# Exact requested studio vocal mastering filter chain
STUDIO_VOCAL_CHAIN_FILTER = (
    "highpass=f=80,"
    "equalizer=f=220:t=q:w=1:g=2,"
    "equalizer=f=3500:t=q:w=1:g=2,"
    "acompressor=threshold=-18dB:ratio=3:attack=5:release=50,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)

# Subtle background music target (-24 dB, squarely inside requested -22 dB to -26 dB)
DEFAULT_BGM_VOLUME_DB = -24.0
DEFAULT_BGM_VOLUME_LINEAR = round(10 ** (DEFAULT_BGM_VOLUME_DB / 20.0), 4)  # 0.0631

# Topic-agnostic pre-TTS pronunciation dictionary for tricky place names, species, people, and technical terms.
# Applied strictly to `tts_text` only — never modifies on-screen `caption_text`.
DEFAULT_PRONUNCIATION_DICT: dict[str, str] = {
    "Reykjavik": "RAY-kyah-vik",
    "Eyjafjallajokull": "ay-yah-fyaht-lah-YOH-kuhl",
    "Svalbard": "SVAHL-bard",
    "Kilauea": "kee-lah-WAY-ah",
    "Krakatoa": "krah-kah-TOH-ah",
    "Yucatan": "yoo-kah-TAHN",
    "Mariana": "mar-ee-AH-nah",
    "Chernobyl": "cher-NOH-bil",
    "Pompeii": "pahm-PAY",
    "Antikythera": "an-tih-kih-THEER-uh",
    "Fennoscandia": "fen-oh-SKAN-dee-uh",
    "Tardigrade": "TAR-dih-grayd",
    "Tardigrades": "TAR-dih-graydz",
    "Nautilus": "NAW-tuh-lus",
    "Coelacanth": "SEE-luh-kanth",
    "Axolotl": "AK-suh-lah-tul",
    "Cephalopod": "SEF-uh-loh-pahd",
    "Cephalopods": "SEF-uh-loh-pahdz",
    "Siphuncle": "SY-fun-kul",
    "Chromatophore": "kroh-MAT-uh-for",
    "Chromatophores": "kroh-MAT-uh-fors",
    "Transcriptomic": "tran-scrip-TOH-mik",
    "Epigenetic": "ep-ih-juh-NET-ik",
    "Cavitation": "kav-ih-TAY-shun",
    "Subglacial": "sub-GLAY-shul",
    "Chemosynthesis": "kee-moh-SIN-thuh-sis",
    "Bioluminescence": "by-oh-loo-muh-NES-uns",
    "Bioluminescent": "by-oh-loo-muh-NES-unt",
    "Bathyscaphe": "BATH-ih-skaf",
    "Piezophile": "pee-EH-zoh-fyl",
    "Extremophile": "ek-STREE-moh-fyl",
    "Extremophiles": "ek-STREE-moh-fylz",
    "Halocline": "HAL-oh-klyn",
    "Thermocline": "THUR-moh-klyn",
    "Pleistocene": "PLY-stoh-seen",
    "Miocene": "MY-oh-seen",
    "Cretaceous": "kruh-TAY-shus",
    "Mycelium": "my-SEE-lee-um",
    "Neuroplasticity": "noor-oh-plas-TIS-ih-tee",
    "Amygdala": "uh-MIG-duh-luh",
    "Hippocampus": "hip-oh-KAM-pus",
    "Dopaminergic": "doh-puh-muh-NUR-jik",
    "Circadian": "sur-KAY-dee-un",
    "Quetzalcoatlus": "ket-sal-koh-AHT-lus",
}

_NUMBER_WORDS_0_19: tuple[str, ...] = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
)
_TENS_WORDS: tuple[str, ...] = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def _spell_small_int(n: int) -> str:
    if 0 <= n < 20:
        return _NUMBER_WORDS_0_19[n]
    if 20 <= n < 100:
        t, r = divmod(n, 10)
        return _TENS_WORDS[t] if r == 0 else f"{_TENS_WORDS[t]} {_NUMBER_WORDS_0_19[r]}"
    return str(n)


def load_pronunciation_dict(extra_dict: dict[str, str] | None = None) -> dict[str, str]:
    """Load default dictionary merged with optional JSON override file and caller overrides."""
    merged = dict(DEFAULT_PRONUNCIATION_DICT)
    override_paths: list[Path] = []
    env_dict = os.getenv("KOKORO_PRONUNCIATION_DICT", "").strip()
    if env_dict:
        override_paths.append(Path(env_dict).expanduser())
    override_paths.append(ROOT_DIR / "config" / "pronunciation_dict.json")
    for p in override_paths:
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k, v in loaded.items():
                        ks, vs = str(k).strip(), str(v).strip()
                        if ks and vs:
                            merged[ks] = vs
            except Exception:
                pass
    if extra_dict:
        for k, v in extra_dict.items():
            ks, vs = str(k).strip(), str(v).strip()
            if ks and vs:
                merged[ks] = vs
    return merged


def apply_pronunciation_dict(text: str, extra_dict: dict[str, str] | None = None) -> str:
    """Apply pre-TTS phonetic respellings and normalize short alphanumeric codes (e.g., REP15 -> R-E-P fifteen).

    Always call ONLY on `tts_text` — never overwrite `caption_text`.
    """
    out = str(text or "")
    if not out:
        return out
    pdict = load_pronunciation_dict(extra_dict)
    # Longest terms first so plural/compound forms match cleanly before shorter stems
    for term in sorted(pdict.keys(), key=len, reverse=True):
        repl = pdict[term]
        if not term or not repl:
            continue
        out = re.sub(rf"\b{re.escape(term)}\b", repl, out, flags=re.IGNORECASE)

    # Common chemical formulas & alphanumeric science/code identifiers (e.g. CO2, H2O, REP15)
    out = re.sub(r"\bCO2\b", "C-O-two", out)
    out = re.sub(r"\bH2O\b", "H-two-O", out)

    def _code_repl(match: re.Match[str]) -> str:
        letters = match.group(1)
        num = int(match.group(2))
        if letters in {"WW", "AM", "PM", "BC", "AD"}:
            return match.group(0)
        return f"{'-'.join(letters)} {_spell_small_int(num)}"

    out = re.sub(r"\b([A-Z]{2,5})(\d{1,2})\b", _code_repl, out)
    return re.sub(r"\s+", " ", out).strip()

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
    """Return Kokoro model cache directory (`models/kokoro` by default for GitHub Actions caching)."""
    env_dir = os.getenv("KOKORO_MODEL_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return ROOT_DIR / "models" / "kokoro"


def resolve_kokoro_voice(voice: str = "") -> str:
    env_voice = os.getenv("KOKORO_VOICE", "").strip()
    cand = (env_voice or voice or DEFAULT_KOKORO_VOICE).strip()
    # Ignore legacy Edge-TTS voice identifiers if passed accidentally
    if "Neural" in cand or cand.startswith(("en-US-", "en-GB-")):
        return DEFAULT_KOKORO_VOICE
    return cand or DEFAULT_KOKORO_VOICE


def resolve_kokoro_speed(speed: float | None = None) -> float:
    raw = os.getenv("KOKORO_SPEED", "").strip()
    val = DEFAULT_KOKORO_SPEED
    if raw:
        try:
            val = float(raw)
        except ValueError:
            val = DEFAULT_KOKORO_SPEED
    elif speed is not None:
        try:
            val = float(speed)
        except (TypeError, ValueError):
            val = DEFAULT_KOKORO_SPEED
    return round(max(MIN_KOKORO_SPEED, min(MAX_KOKORO_SPEED, val)), 3)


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


def _download_file(urls: tuple[str, ...], dest: Path, min_bytes: int, timeout: int = 240) -> bool:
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
    """Ensure `kokoro-v1.0.onnx` and `voices-v1.0.bin` exist in `models/kokoro`, downloading ONLY if missing."""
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
        "kokoro-v1.0.onnx": 50 * 1024 * 1024,  # ~310-326 MB full precision ONNX
        "voices-v1.0.bin": 5 * 1024 * 1024,    # ~28 MB voice style vectors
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


def clean_text_for_kokoro(text: str, extra_pronunciations: dict[str, str] | None = None) -> str:
    """Clean spoken text, keep natural pause punctuation, and apply pre-TTS pronunciation dictionary."""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", " ", str(text or ""))
    s = re.sub(r"[*_`#]+", "", s)
    s = re.sub(r"\.{4,}", "...", s)
    s = re.sub(r"\s*—\s*", " — ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return apply_pronunciation_dict(s, extra_dict=extra_pronunciations)


def build_caption_cues_for_duration(
    caption_text: str,
    start_sec: float,
    duration_sec: float,
    max_words_per_line: int = 6,
) -> list[tuple[float, float, str]]:
    """Distribute exact on-screen `caption_text` lines across the measured post-trim beat duration."""
    words = str(caption_text or "").split()
    if not words or duration_sec <= 0.05:
        return []
    lines: list[str] = [
        " ".join(words[i : i + max_words_per_line])
        for i in range(0, len(words), max_words_per_line)
    ]
    total_chars = max(1, sum(len(ln) for ln in lines))
    cursor = float(start_sec)
    cap_end = float(start_sec) + float(duration_sec)
    cues: list[tuple[float, float, str]] = []
    for idx, ln in enumerate(lines):
        if idx == len(lines) - 1:
            end_s = cap_end
        else:
            share = max(0.22, (len(ln) / total_chars) * float(duration_sec))
            end_s = min(cap_end - 0.04, cursor + share)
        if end_s > cursor + 0.04:
            cues.append((cursor, end_s, ln))
            cursor = end_s
    return cues


def build_word_timings_for_duration(
    caption_text: str,
    duration_sec: float,
) -> list[dict[str, Any]]:
    """Generate smooth word-level timing weights aligned to exact `caption_text` over post-trim audio duration."""
    words = [w for w in str(caption_text or "").split() if w.strip()]
    if not words or duration_sec <= 0.05:
        return []
    # Give slightly more weight to longer words and words ending in punctuation for natural caption pacing
    weights: list[float] = []
    for w in words:
        core_len = max(2, len(re.sub(r"[^A-Za-z0-9]", "", w)))
        pause_bonus = 0.0
        if w.endswith(("...", "—")):
            pause_bonus = 3.2
        elif w.endswith((".", "!", "?")):
            pause_bonus = 2.4
        elif w.endswith((",", ";", ":")):
            pause_bonus = 1.2
        weights.append(float(core_len) + pause_bonus)
    total_w = max(1.0, sum(weights))
    cursor = 0.0
    out: list[dict[str, Any]] = []
    for idx, (word, wt) in enumerate(zip(words, weights)):
        end_s = float(duration_sec) if idx == len(words) - 1 else min(float(duration_sec), cursor + (wt / total_w) * float(duration_sec))
        if end_s <= cursor + 0.02:
            end_s = min(float(duration_sec), cursor + 0.03)
        out.append({"text": word, "startSec": round(cursor, 3), "endSec": round(end_s, 3)})
        cursor = end_s
    return out


def build_silenceremove_ffmpeg_cmd(
    raw_wav: Path,
    out_mp3: Path,
    leading_silence_sec: float = 0.0,
    apply_vocal_chain: bool = False,
    tail_pad_sec: float = TTS_TAIL_PAD_SEC,
    post_trim_pad_sec: float = TTS_POST_TRIM_PAD_SEC,
) -> list[str]:
    """Build FFmpeg command adding a small tail pad before silenceremove so final words never clip."""
    lead = max(0.0, float(leading_silence_sec))
    pre_pad = max(0.0, float(tail_pad_sec))
    post_pad = max(0.0, float(post_trim_pad_sec))
    af_parts: list[str] = []
    if pre_pad >= 0.01:
        af_parts.append(f"apad=pad_dur={pre_pad:.3f}")
    af_parts.append(KOKORO_SILENCEREMOVE_FILTER)
    if post_pad >= 0.01:
        af_parts.append(f"apad=pad_dur={post_pad:.3f}")
    if apply_vocal_chain:
        af_parts.append(STUDIO_VOCAL_CHAIN_FILTER)
    af_parts.extend([
        "aresample=48000:async=1:first_pts=0",
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
    ])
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


def compute_beat_pause_sec(is_reveal: bool = False, default_pause: float = NORMAL_BEAT_PAUSE_SEC) -> float:
    """Return 150-250 ms for normal transitions or 300-400 ms before a major reveal."""
    return REVEAL_BEAT_PAUSE_SEC if is_reveal else default_pause


def synthesize_kokoro_beat(
    tts_text: str,
    out_mp3: Path,
    caption_text: str = "",
    voice: str = DEFAULT_KOKORO_VOICE,
    speed: float = DEFAULT_KOKORO_SPEED,
    leading_silence_sec: float = 0.0,
    apply_vocal_chain: bool = False,
    allow_download: bool = True,
    log_fn: Any = None,
    beat_label: str = "",
) -> dict[str, Any]:
    """Synthesize ONE FULL beat (NOT sentence-by-sentence!) with Kokoro-ONNX + FFmpeg silenceremove.

    Returns dict with keys: `voice`, `speed`, `durationSec`, `spokenDurationSec`, `cues`, `words`.
    """
    import soundfile as sf

    spoken = clean_text_for_kokoro(tts_text or caption_text)
    display = str(caption_text or tts_text or "").strip()
    if not spoken:
        raise ValueError("Cannot synthesize empty beat narration with Kokoro-ONNX.")

    kokoro = get_kokoro_engine(allow_download=allow_download)
    req_voice = resolve_kokoro_voice(voice)
    req_speed = resolve_kokoro_speed(speed)

    voices_to_try: list[str] = [req_voice]
    for cand in KOKORO_FALLBACK_VOICES:
        if cand not in voices_to_try:
            voices_to_try.append(cand)

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    for cand_voice in voices_to_try:
        lang = _voice_lang(cand_voice)
        try:
            with tempfile.TemporaryDirectory(prefix="kokoro_beat_") as td:
                raw_wav = Path(td) / "beat_raw.wav"
                # Full-beat synthesis so intonation flows naturally across every sentence inside the beat
                with _KOKORO_LOCK:
                    samples, sr = kokoro.create(spoken, voice=cand_voice, speed=req_speed, lang=lang)
                if samples is None or len(samples) == 0:
                    raise RuntimeError(f"Kokoro returned empty samples for voice '{cand_voice}'.")
                sf.write(str(raw_wav), samples, int(sr))
                res = subprocess.run(
                    build_silenceremove_ffmpeg_cmd(
                        raw_wav=raw_wav,
                        out_mp3=out_mp3,
                        leading_silence_sec=leading_silence_sec,
                        apply_vocal_chain=apply_vocal_chain,
                    ),
                    capture_output=True,
                    text=True,
                )
                if res.returncode != 0 or not out_mp3.is_file() or out_mp3.stat().st_size < 512:
                    raise RuntimeError(f"FFmpeg silenceremove failed: {(res.stderr or '')[-300:]}")

            total_dur = _probe_duration(out_mp3)
            lead = max(0.0, float(leading_silence_sec))
            spoken_dur = max(0.05, total_dur - lead)
            cues = build_caption_cues_for_duration(display, start_sec=lead, duration_sec=spoken_dur)
            words = build_word_timings_for_duration(display, duration_sec=spoken_dur)
            if log_fn:
                tag = f" {beat_label}" if beat_label else ""
                log_fn(
                    f"  [Kokoro{tag}] voice={cand_voice} speed={req_speed:.2f} "
                    f"duration={total_dur:.2f}s (spoken={spoken_dur:.2f}s, lead_pause={lead*1000:.0f}ms)"
                )
            return {
                "voice": cand_voice,
                "speed": req_speed,
                "durationSec": total_dur,
                "spokenDurationSec": spoken_dur,
                "cues": cues,
                "words": words,
            }
        except Exception as exc:
            last_err = exc
            out_mp3.unlink(missing_ok=True)
            continue

    raise RuntimeError(f"All Kokoro-ONNX voices failed: {last_err}")


def synthesize_kokoro_voiceover(
    sentences: list[str] | str,
    out_mp3: Path,
    voice: str = DEFAULT_KOKORO_VOICE,
    speed: float = DEFAULT_KOKORO_SPEED,
    sentence_pause_sec: float = NORMAL_BEAT_PAUSE_SEC,
    leading_silence_sec: float = 0.0,
    caption_text: str = "",
    apply_vocal_chain: bool = False,
    allow_download: bool = True,
    log_fn: Any = None,
    beat_label: str = "",
) -> tuple[list[tuple[float, float, str]], str]:
    """Compatibility wrapper that joins lines into ONE full beat for natural flowing Kokoro prosody."""
    _ = sentence_pause_sec  # Full-beat synthesis handles natural intra-beat breathing directly
    joined_tts = " ".join(str(s).strip() for s in sentences if str(s).strip()) if isinstance(sentences, list) else str(sentences or "").strip()
    meta = synthesize_kokoro_beat(
        tts_text=joined_tts,
        out_mp3=out_mp3,
        caption_text=caption_text or joined_tts,
        voice=voice,
        speed=speed,
        leading_silence_sec=leading_silence_sec,
        apply_vocal_chain=apply_vocal_chain,
        allow_download=allow_download,
        log_fn=log_fn,
        beat_label=beat_label,
    )
    return meta["cues"], meta["voice"]
