"""Lightweight web server for audio/video-to-SRT transcription."""

from __future__ import annotations

import argparse
import json
import os
import socket
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from srt_engine import (
    AVAILABLE_MODELS,
    TranscriptionOptions,
    ensure_ffmpeg,
    get_model_catalog,
    transcribe_media_to_srt,
)

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "web" / "index.html"
ALLOWED_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".ogg",
    ".flac",
    ".opus",
    ".wma",
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
}
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB
MAX_JOBS_KEPT = 25

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


def _prune_old_jobs() -> None:
    """Keep the in-memory job store bounded by evicting oldest completed jobs."""
    if len(_JOBS) <= MAX_JOBS_KEPT:
        return
    finished = [
        (jid, job["created_at"])
        for jid, job in _JOBS.items()
        if job["status"] in ("done", "error")
    ]
    finished.sort(key=lambda item: item[1])
    for jid, _ in finished[: max(0, len(_JOBS) - MAX_JOBS_KEPT)]:
        _JOBS.pop(jid, None)


def _update_job(job_id: str, **updates: Any) -> None:
    with _JOBS_LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(updates)


def _run_job(job_id: str, temp_media_path: str, options: TranscriptionOptions) -> None:
    """Execute transcription in a background thread and clean up temp upload."""
    try:
        def on_stage(stage: str, message: str) -> None:
            _update_job(job_id, status=stage, message=message)

        res = transcribe_media_to_srt(temp_media_path, options, on_stage=on_stage)
        _update_job(
            job_id,
            status="done",
            message="Subtítulos listos para descargar.",
            srt_text=res.srt_text,
            segment_count=res.segment_count,
            detected_language=res.detected_language,
            duration_seconds=res.duration_seconds,
            finished_at=time.time(),
        )
    except Exception as exc:  # noqa: BLE001
        _update_job(
            job_id,
            status="error",
            message="Ocurrió un error al transcribir el archivo.",
            error=str(exc),
            finished_at=time.time(),
        )
    finally:
        try:
            if os.path.exists(temp_media_path):
                os.remove(temp_media_path)
        except OSError:
            pass


def _safe_stem(filename: str) -> str:
    stem = Path(filename).stem.strip()
    cleaned = "".join(ch for ch in stem if ch not in '<>:"/\\|?*').strip(". ")
    return cleaned or "subtitulos"


class SubtitleWebHandler(BaseHTTPRequestHandler):
    """HTTP request handler serving the UI and transcription JSON API."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Concise server logs
        print(f"[{self.log_date_time_string()}] {format % args}")

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            if not INDEX_FILE.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Falta web/index.html"})
                return
            html_bytes = INDEX_FILE.read_bytes()
            self._send_bytes(HTTPStatus.OK, html_bytes, "text/html; charset=utf-8")
            return

        if path == "/api/config":
            ffmpeg_path = ensure_ffmpeg()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ffmpeg_available": bool(ffmpeg_path),
                    "ffmpeg_path": ffmpeg_path,
                    "models": get_model_catalog(),
                    "default_model": "small",
                    "default_language": "en",
                    "default_max_chars": 20,
                    "default_color_tags": True,
                },
            )
            return

        if path.startswith("/api/jobs/"):
            suffix = path[len("/api/jobs/") :]
            parts = [p for p in suffix.split("/") if p]
            if not parts:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Trabajo no encontrado"})
                return

            job_id = parts[0]
            with _JOBS_LOCK:
                job = dict(_JOBS.get(job_id, {}))

            if not job:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Trabajo no encontrado"})
                return

            if len(parts) == 2 and parts[1] == "download":
                if job["status"] != "done":
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {"error": "El archivo SRT aún no está listo."},
                    )
                    return
                srt_bytes = job["srt_text"].encode("utf-8")
                download_name = job["srt_filename"]
                encoded_name = urllib.parse.quote(download_name)
                self._send_bytes(
                    HTTPStatus.OK,
                    srt_bytes,
                    "application/x-subrip; charset=utf-8",
                    {
                        "Content-Disposition": (
                            f'attachment; filename="{download_name}"; '
                            f"filename*=UTF-8''{encoded_name}"
                        )
                    },
                )
                return

            if len(parts) == 1:
                elapsed = round(
                    (job.get("finished_at") or time.time()) - job["created_at"], 1
                )
                payload = {
                    "job_id": job_id,
                    "status": job["status"],
                    "message": job["message"],
                    "elapsed_seconds": elapsed,
                    "original_filename": job["original_filename"],
                    "srt_filename": job["srt_filename"],
                    "segment_count": job.get("segment_count"),
                    "detected_language": job.get("detected_language"),
                    "duration_seconds": job.get("duration_seconds"),
                    "srt_text": job.get("srt_text"),
                    "error": job.get("error"),
                }
                self._send_json(HTTPStatus.OK, payload)
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/transcribe":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada"})
            return

        content_length_raw = self.headers.get("Content-Length")
        if not content_length_raw or not content_length_raw.isdigit():
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Falta el encabezado Content-Length válido."},
            )
            return

        content_length = int(content_length_raw)
        if content_length <= 0:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"error": "El archivo enviado está vacío."}
            )
            return
        if content_length > MAX_UPLOAD_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "El archivo supera el límite máximo permitido (2 GB)."},
            )
            return

        raw_name = self.headers.get("X-File-Name", "audio.mp3")
        original_filename = urllib.parse.unquote(raw_name)
        ext = Path(original_filename).suffix.lower() or ".mp3"
        if ext not in ALLOWED_EXTENSIONS:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "error": (
                        f"Formato no soportado ({ext}). Usa MP3, WAV, M4A, MP4, MOV, MKV, OGG o FLAC."
                    )
                },
            )
            return

        query = urllib.parse.parse_qs(parsed.query)
        model_name = query.get("model", ["small"])[0]
        if model_name not in AVAILABLE_MODELS:
            model_name = "small"

        language = query.get("language", ["en"])[0].strip() or "en"
        try:
            max_chars = max(0, min(120, int(query.get("max_chars", ["20"])[0])))
        except ValueError:
            max_chars = 20

        color_tags = query.get("color_tags", ["true"])[0].lower() in (
            "1",
            "true",
            "yes",
            "on",
        )

        # Stream request body straight to disk in 1 MB chunks to handle large videos cleanly
        temp_fd, temp_path = tempfile.mkstemp(prefix="srt_upload_", suffix=ext)
        remaining = content_length
        try:
            with os.fdopen(temp_fd, "wb") as out_file:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise IOError("Conexión interrumpida durante la subida del archivo.")
                    out_file.write(chunk)
                    remaining -= len(chunk)
        except Exception as exc:  # noqa: BLE001
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"No se pudo recibir el archivo: {exc}"},
            )
            return

        job_id = uuid.uuid4().hex[:12]
        srt_filename = f"{_safe_stem(original_filename)}.srt"
        options = TranscriptionOptions(
            model_name=model_name,
            language=language,
            max_chars=max_chars,
            apply_color_tags=color_tags,
        )

        with _JOBS_LOCK:
            _prune_old_jobs()
            _JOBS[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "message": "En cola para transcribir...",
                "created_at": time.time(),
                "finished_at": None,
                "original_filename": Path(original_filename).name,
                "srt_filename": srt_filename,
                "segment_count": None,
                "detected_language": None,
                "duration_seconds": None,
                "srt_text": None,
                "error": None,
            }

        worker = threading.Thread(
            target=_run_job,
            args=(job_id, temp_path, options),
            daemon=True,
        )
        worker.start()

        self._send_json(
            HTTPStatus.ACCEPTED,
            {
                "job_id": job_id,
                "status": "queued",
                "srt_filename": srt_filename,
            },
        )


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ReusableIPv6ThreadingHTTPServer(ReusableThreadingHTTPServer):
    address_family = socket.AF_INET6


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Interfaz web sencilla para convertir audio/video en subtítulos .SRT"
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host de escucha")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8000")),
        help="Puerto HTTP (por defecto 8000)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Abrir automáticamente en el navegador predeterminado",
    )
    args = parser.parse_args()

    ffmpeg_path = ensure_ffmpeg()
    if ffmpeg_path:
        print(f"FFmpeg detectado: {ffmpeg_path}")
    else:
        print("AVISO: FFmpeg no detectado en PATH ni en C:\\ffmpeg\\bin")

    servers: list[ThreadingHTTPServer] = []
    primary_host = "127.0.0.1" if args.host == "localhost" else args.host
    server_v4 = ReusableThreadingHTTPServer((primary_host, args.port), SubtitleWebHandler)
    servers.append(server_v4)

    # Also bind IPv6 ::1 on Windows so http://localhost:PORT works reliably alongside 127.0.0.1
    if primary_host == "127.0.0.1" and socket.has_ipv6:
        try:
            server_v6 = ReusableIPv6ThreadingHTTPServer(
                ("::1", args.port), SubtitleWebHandler
            )
            servers.append(server_v6)
            threading.Thread(target=server_v6.serve_forever, daemon=True).start()
        except OSError:
            pass

    url = f"http://{primary_host}:{args.port}"
    print(f"Servidor SRT iniciado en {url}")
    print("Manten esta ventana abierta mientras uses la app. Presiona Ctrl+C para detener.")

    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server_v4.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando servidor...")
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    main()
