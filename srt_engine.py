"""Core SRT transcription engine based on transcribir.py."""

from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

DEFAULT_FFMPEG_DIR = r"C:\ffmpeg\bin"
AVAILABLE_MODELS = ("tiny", "base", "small", "medium", "large-v3")

_MODEL_CACHE: dict[str, Any] = {}
_MODEL_LOCK = threading.Lock()
_TRANSCRIBE_LOCK = threading.Lock()


def ensure_ffmpeg() -> str | None:
    """Ensure FFmpeg is discoverable on PATH and return its executable path."""
    ffmpeg_exe = shutil.which("ffmpeg")
    if ffmpeg_exe:
        return ffmpeg_exe

    if os.path.isdir(DEFAULT_FFMPEG_DIR):
        current_path = os.environ.get("PATH", "")
        if DEFAULT_FFMPEG_DIR.lower() not in current_path.lower():
            os.environ["PATH"] = f"{current_path}{os.pathsep}{DEFAULT_FFMPEG_DIR}" if current_path else DEFAULT_FFMPEG_DIR
        return shutil.which("ffmpeg")

    return None


def get_cached_models() -> set[str]:
    """Return Whisper model names already cached locally in ~/.cache/whisper."""
    cache_dir = Path.home() / ".cache" / "whisper"
    if not cache_dir.is_dir():
        return set()
    return {p.stem for p in cache_dir.glob("*.pt")}


def get_model_catalog() -> list[dict[str, Any]]:
    """Describe available Whisper models and whether each is cached locally."""
    cached = get_cached_models()
    labels = {
        "tiny": "Tiny (muy rápido, menor precisión)",
        "base": "Base (rápido, uso ligero)",
        "small": "Small (equilibrado, recomendado)",
        "medium": "Medium (alta precisión, más lento)",
        "large-v3": "Large v3 (máxima precisión, pesado)",
    }
    return [
        {
            "id": name,
            "label": labels.get(name, name),
            "cached": name in cached,
        }
        for name in AVAILABLE_MODELS
    ]


def load_whisper_model(model_name: str):
    """Load and cache a stable_whisper model in a thread-safe way."""
    if model_name not in AVAILABLE_MODELS:
        raise ValueError(f"Modelo no soportado: {model_name}")

    with _MODEL_LOCK:
        if model_name not in _MODEL_CACHE:
            import stable_whisper

            _MODEL_CACHE[model_name] = stable_whisper.load_model(model_name)
        return _MODEL_CACHE[model_name]


@dataclass
class TranscriptionOptions:
    """Parameters controlling audio/video-to-SRT transcription."""

    model_name: str = "small"
    language: str | None = "en"
    max_chars: int = 20
    apply_color_tags: bool = True


@dataclass
class TranscriptionResult:
    """Output produced from a transcription run."""

    srt_text: str
    segment_count: int
    detected_language: str | None
    duration_seconds: float
    meta: dict[str, Any] = field(default_factory=dict)


def _inject_color_tags(result: Any) -> None:
    """Apply the [G] (10%) and [O] (10%) prefix distribution from transcribir.py."""
    for i, segment in enumerate(result.segments):
        posicion = i % 10
        if not segment.words:
            continue

        palabra_inicial = segment.words[0].word.strip()
        if posicion == 2:
            segment.words[0].word = f"[G]{palabra_inicial} "
        elif posicion == 6:
            segment.words[0].word = f"[O]{palabra_inicial} "
        else:
            segment.words[0].word = f"{palabra_inicial} "


def transcribe_media_to_srt(
    media_path: str,
    options: TranscriptionOptions,
    on_stage: Callable[[str, str], None] | None = None,
) -> TranscriptionResult:
    """Transcribe an audio or video file into SRT text."""
    started_at = time.monotonic()

    if not ensure_ffmpeg():
        raise RuntimeError(
            "No se encontró FFmpeg en el sistema ni en C:\\ffmpeg\\bin."
        )

    def notify(stage: str, message: str) -> None:
        if on_stage:
            on_stage(stage, message)

    with _TRANSCRIBE_LOCK:
        notify("loading_model", f"Cargando modelo '{options.model_name}'...")
        model = load_whisper_model(options.model_name)

        notify("transcribing", "Transcribiendo audio y alineando tiempos...")
        lang = None if not options.language or options.language == "auto" else options.language
        result = model.transcribe(media_path, language=lang, fp16=False)

        notify("formatting", "Formateando segmentos y generando SRT...")
        if options.max_chars and options.max_chars > 0:
            result.split_by_length(max_chars=options.max_chars)

        if options.apply_color_tags:
            _inject_color_tags(result)

        srt_text = result.to_srt_vtt(filepath=None, word_level=False, vtt=False)
        elapsed = round(time.monotonic() - started_at, 2)

        return TranscriptionResult(
            srt_text=srt_text,
            segment_count=len(result.segments),
            detected_language=getattr(result, "language", lang),
            duration_seconds=elapsed,
        )
