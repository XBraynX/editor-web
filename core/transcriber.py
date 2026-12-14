"""Media probing, FFmpeg audio extraction, and local Whisper transcription."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from config import AVAILABLE_MODELS, ensure_ffmpeg_in_path
from core.subtitles import WordTimestamp


class TranscriptionCancelledError(RuntimeError):
    """Raised when the user cancels an active transcription job."""


@dataclass(frozen=True)
class VideoMetadata:
    """Technical metadata probed from a media file via FFprobe."""

    width: int = 1920
    height: int = 1080
    duration_sec: float = 0.0
    fps: float = 30.0
    has_audio: bool = True


@dataclass
class RawTranscription:
    """Normalized transcription output decoupled from specific Whisper backends."""

    words: list[WordTimestamp]
    detected_language: str
    backend_used: str
    device_used: str
    elapsed_sec: float
    metadata: VideoMetadata


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or "/" not in rate_str:
        return 30.0
    try:
        num, den = rate_str.split("/", 1)
        den_f = float(den)
        return round(float(num) / den_f, 3) if den_f > 0 else 30.0
    except ValueError:
        return 30.0


def probe_media(media_path: Path) -> VideoMetadata:
    """Probe resolution, fps, and duration using FFprobe (with safe defaults)."""
    _, ffprobe_exe = ensure_ffmpeg_in_path()
    if not ffprobe_exe:
        return VideoMetadata()

    cmd = [
        ffprobe_exe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(media_path),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=creationflags,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return VideoMetadata()

        data = json.loads(proc.stdout)
        streams = data.get("streams", [])
        fmt = data.get("format", {})
        duration = float(fmt.get("duration") or 0.0)

        width, height, fps = 1920, 1080, 30.0
        has_audio = False
        for stream in streams:
            codec_type = stream.get("codec_type")
            if codec_type == "video" and stream.get("width") and stream.get("height"):
                width = int(stream["width"])
                height = int(stream["height"])
                fps = _parse_fps(stream.get("avg_frame_rate") or stream.get("r_frame_rate"))
            elif codec_type == "audio":
                has_audio = True

        return VideoMetadata(
            width=width,
            height=height,
            duration_sec=duration,
            fps=fps,
            has_audio=has_audio,
        )
    except Exception:  # noqa: BLE001
        return VideoMetadata()


def extract_audio_wav(
    media_path: Path,
    wav_path: Path,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Extract mono 16kHz PCM WAV from video/audio using FFmpeg."""
    if cancel_event and cancel_event.is_set():
        raise TranscriptionCancelledError("Proceso cancelado por el usuario.")

    ffmpeg_exe, _ = ensure_ffmpeg_in_path()
    if not ffmpeg_exe:
        raise RuntimeError(
            "No se encontró FFmpeg en PATH ni en C:\\ffmpeg\\bin."
        )

    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(wav_path),
    ]
    err_log = wav_path.with_suffix(".ffmpeg.log")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with err_log.open("w+", encoding="utf-8", errors="replace") as err_fh:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=err_fh,
                text=True,
                creationflags=creationflags,
            )
            while proc.poll() is None:
                if cancel_event and cancel_event.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise TranscriptionCancelledError("Proceso cancelado durante extracción de audio.")
                time.sleep(0.1)

            if proc.returncode != 0:
                err_fh.seek(0)
                err_tail = err_fh.read().strip()[-300:]
                raise RuntimeError(f"FFmpeg no pudo extraer el audio: {err_tail or 'error desconocido'}")
    finally:
        try:
            if err_log.exists():
                err_log.unlink()
        except OSError:
            pass

    return wav_path


def detect_compute_device() -> tuple[str, str]:
    """Detect CUDA GPU vs CPU and select optimal compute precision."""
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda", "float16"
    except Exception:  # noqa: BLE001
        pass
    return "cpu", "int8"


def available_backends() -> list[str]:
    """Return installed Whisper transcription backends in priority order."""
    backends: list[str] = []
    if importlib.util.find_spec("faster_whisper") is not None:
        backends.append("faster-whisper")
    if importlib.util.find_spec("stable_whisper") is not None:
        backends.append("stable-whisper")
    elif importlib.util.find_spec("whisper") is not None:
        backends.append("openai-whisper")
    return backends


def resolve_backend(preferred: str = "auto") -> str:
    """Resolve requested backend or pick the fastest available local engine."""
    installed = available_backends()
    if not installed:
        raise RuntimeError(
            "No hay motor de transcripción instalado (faster-whisper o stable-ts/openai-whisper)."
        )
    if preferred != "auto" and preferred in installed:
        return preferred
    return installed[0]


class MediaTranscriber:
    """Thread-safe transcription orchestrator with model caching and cancellation."""

    def __init__(self) -> None:
        self._model_cache: dict[tuple[str, str, str], Any] = {}
        self._model_lock = threading.Lock()

    def _get_model(self, backend: str, model_name: str, device: str, compute_type: str) -> Any:
        if model_name not in AVAILABLE_MODELS:
            raise ValueError(f"Modelo no soportado: {model_name}")

        key = (backend, model_name, device)
        with self._model_lock:
            if key in self._model_cache:
                return self._model_cache[key]

            if backend == "faster-whisper":
                from faster_whisper import WhisperModel

                model = WhisperModel(model_name, device=device, compute_type=compute_type)
            elif backend == "stable-whisper":
                import stable_whisper

                model = stable_whisper.load_model(model_name, device=device)
            elif backend == "openai-whisper":
                import whisper

                model = whisper.load_model(model_name, device=device)
            else:
                raise ValueError(f"Backend desconocido: {backend}")

            self._model_cache[key] = model
            return model

    def transcribe_file(
        self,
        media_path: Path,
        model_name: str = "small",
        language: str = "auto",
        backend: str = "auto",
        on_progress: Callable[[float, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RawTranscription:
        """Probe video, extract audio, and transcribe into word-level timestamps."""
        started = time.monotonic()

        def report(pct: float, msg: str) -> None:
            if on_progress:
                on_progress(max(0.0, min(1.0, pct)), msg)

        if cancel_event and cancel_event.is_set():
            raise TranscriptionCancelledError("Proceso cancelado por el usuario.")

        report(0.05, f"Analizando archivo: {media_path.name}")
        metadata = probe_media(media_path)
        if not metadata.has_audio:
            raise RuntimeError(f"El archivo '{media_path.name}' no contiene pista de audio.")

        resolved_backend = resolve_backend(backend)
        device, compute_type = detect_compute_device()
        lang_arg = None if not language or language == "auto" else language

        report(0.12, f"Cargando modelo '{model_name}' ({resolved_backend} / {device.upper()})...")
        model = self._get_model(resolved_backend, model_name, device, compute_type)

        if cancel_event and cancel_event.is_set():
            raise TranscriptionCancelledError("Proceso cancelado por el usuario.")

        fd, temp_wav_str = tempfile.mkstemp(prefix="ae_srt_", suffix=".wav")
        os.close(fd)
        temp_wav = Path(temp_wav_str)

        try:
            report(0.20, "Extrayendo audio con FFmpeg...")
            extract_audio_wav(media_path, temp_wav, cancel_event=cancel_event)

            report(0.28, "Transcribiendo audio y alineando palabras...")
            words: list[WordTimestamp] = []
            detected_lang = lang_arg or "auto"

            if resolved_backend == "faster-whisper":
                segments, info = model.transcribe(
                    str(temp_wav),
                    language=lang_arg,
                    word_timestamps=True,
                    vad_filter=True,
                )
                detected_lang = getattr(info, "language", detected_lang) or detected_lang
                total_dur = metadata.duration_sec or getattr(info, "duration", 0.0) or 1.0

                for seg in segments:
                    if cancel_event and cancel_event.is_set():
                        raise TranscriptionCancelledError("Proceso cancelado por el usuario.")
                    if seg.words:
                        for w in seg.words:
                            words.append(
                                WordTimestamp(
                                    word=w.word,
                                    start=float(w.start),
                                    end=float(w.end),
                                    probability=float(getattr(w, "probability", 1.0)),
                                )
                            )
                    elif seg.text.strip():
                        words.append(
                            WordTimestamp(
                                word=seg.text.strip(),
                                start=float(seg.start),
                                end=float(seg.end),
                            )
                        )
                    pct = 0.28 + 0.66 * min(1.0, float(seg.end) / total_dur)
                    report(pct, f"Transcribiendo... {min(100, int(100 * seg.end / total_dur))}%")

            elif resolved_backend == "stable-whisper":
                result = model.transcribe(
                    str(temp_wav),
                    language=lang_arg,
                    fp16=(device == "cuda"),
                    verbose=None,
                )
                if cancel_event and cancel_event.is_set():
                    raise TranscriptionCancelledError("Proceso cancelado por el usuario.")
                detected_lang = getattr(result, "language", None) or detected_lang
                for seg in result.segments:
                    if seg.words:
                        for w in seg.words:
                            words.append(
                                WordTimestamp(
                                    word=w.word,
                                    start=float(w.start),
                                    end=float(w.end),
                                    probability=float(getattr(w, "probability", 1.0)),
                                )
                            )
                    elif seg.text.strip():
                        words.append(
                            WordTimestamp(
                                word=seg.text.strip(),
                                start=float(seg.start),
                                end=float(seg.end),
                            )
                        )

            else:  # openai-whisper
                result = model.transcribe(
                    str(temp_wav),
                    language=lang_arg,
                    fp16=(device == "cuda"),
                    word_timestamps=True,
                    verbose=False,
                )
                if cancel_event and cancel_event.is_set():
                    raise TranscriptionCancelledError("Proceso cancelado por el usuario.")
                detected_lang = result.get("language") or detected_lang
                for seg in result.get("segments", []):
                    seg_words = seg.get("words") or []
                    if seg_words:
                        for w in seg_words:
                            words.append(
                                WordTimestamp(
                                    word=str(w["word"]),
                                    start=float(w["start"]),
                                    end=float(w["end"]),
                                    probability=float(w.get("probability", 1.0)),
                                )
                            )
                    elif str(seg.get("text", "")).strip():
                        words.append(
                            WordTimestamp(
                                word=str(seg["text"]).strip(),
                                start=float(seg["start"]),
                                end=float(seg["end"]),
                            )
                        )

            report(0.95, "Generando subtítulos y metadatos...")
            elapsed = round(time.monotonic() - started, 2)
            return RawTranscription(
                words=words,
                detected_language=str(detected_lang),
                backend_used=resolved_backend,
                device_used=device,
                elapsed_sec=elapsed,
                metadata=metadata,
            )
        finally:
            try:
                if temp_wav.exists():
                    temp_wav.unlink()
            except OSError:
                pass
