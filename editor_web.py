"""Web server for the browser-based AI Subtitle Video Editor (.mp4 / .mov export)."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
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

from config import (
    AVAILABLE_MODELS,
    SUPPORTED_LANGUAGES,
    SubtitleSettings,
    ensure_ffmpeg_in_path,
)
from core.subtitles import WordTimestamp, build_subtitle_cues
from core.transcriber import (
    MediaTranscriber,
    VideoMetadata,
    available_backends,
    detect_compute_device,
    probe_media,
)
from core.video_exporter import (
    CURATED_WINDOWS_FONTS,
    SubtitleRenderStyle,
    export_video_with_subtitles,
    transcode_browser_preview,
)

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "web_editor" / "index.html"
SESSION_ROOT = Path(tempfile.gettempdir()) / "srt_video_editor_sessions"
ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
MAX_UPLOAD_BYTES = 3 * 1024 * 1024 * 1024  # 3 GB
MAX_SESSIONS_KEPT = 6
MAX_JOBS_KEPT = 40

_TRANSCRIBER = MediaTranscriber()
_SESSIONS: dict[str, dict[str, Any]] = {}
_JOBS: dict[str, dict[str, Any]] = {}
_STATE_LOCK = threading.Lock()


def _get_cached_models() -> set[str]:
    cache_dir = Path.home() / ".cache" / "whisper"
    if not cache_dir.is_dir():
        return set()
    return {p.stem for p in cache_dir.glob("*.pt")}


def _safe_stem(filename: str) -> str:
    stem = Path(filename).stem.strip()
    cleaned = "".join(ch for ch in stem if ch not in '<>:"/\\|?*').strip(". ")
    return cleaned or "video_subtitulado"


def _prune_old_state() -> None:
    if len(_SESSIONS) > MAX_SESSIONS_KEPT:
        ordered = sorted(_SESSIONS.items(), key=lambda item: item[1]["created_at"])
        for sid, sess in ordered[: len(_SESSIONS) - MAX_SESSIONS_KEPT]:
            _SESSIONS.pop(sid, None)
            shutil.rmtree(sess["dir"], ignore_errors=True)

    if len(_JOBS) > MAX_JOBS_KEPT:
        finished = [
            (jid, job["created_at"])
            for jid, job in _JOBS.items()
            if job["status"] in ("done", "error")
        ]
        finished.sort(key=lambda item: item[1])
        for jid, _ in finished[: max(0, len(_JOBS) - MAX_JOBS_KEPT)]:
            _JOBS.pop(jid, None)


def _update_job(job_id: str, **updates: Any) -> None:
    with _STATE_LOCK:
        if job_id in _JOBS:
            _JOBS[job_id].update(updates)


def _run_transcribe_job(
    job_id: str,
    source_video: Path,
    model_name: str,
    language: str,
    sub_settings: SubtitleSettings,
) -> None:
    try:
        def on_progress(pct: float, msg: str) -> None:
            _update_job(job_id, status="running", progress=round(pct, 3), message=msg)

        raw = _TRANSCRIBER.transcribe_file(
            media_path=source_video,
            model_name=model_name,
            language=language,
            backend="auto",
            on_progress=on_progress,
        )
        cues = build_subtitle_cues(raw.words, sub_settings)
        serialized_cues = [
            {
                "index": c.index,
                "start": c.start,
                "end": c.end,
                "text": c.text,
                "words": [
                    {
                        "word": w.word.strip(),
                        "start": round(w.start, 3),
                        "end": round(w.end, 3),
                    }
                    for w in c.words
                    if w.word.strip()
                ],
            }
            for c in cues
        ]
        _update_job(
            job_id,
            status="done",
            progress=1.0,
            message=f"Transcripción lista: {len(serialized_cues)} bloques.",
            cues=serialized_cues,
            detected_language=raw.detected_language,
            elapsed_sec=raw.elapsed_sec,
            finished_at=time.time(),
        )
    except Exception as exc:  # noqa: BLE001
        _update_job(
            job_id,
            status="error",
            message="Error al transcribir el video.",
            error=str(exc),
            finished_at=time.time(),
        )


def _run_export_job(
    job_id: str,
    session_id: str,
    source_video: Path,
    output_video: Path,
    cues: list[dict[str, Any]],
    metadata: VideoMetadata,
    style: SubtitleRenderStyle,
    export_format: str,
) -> None:
    try:
        def on_progress(pct: float, msg: str) -> None:
            _update_job(job_id, status="running", progress=round(pct, 3), message=msg)

        export_video_with_subtitles(
            source_video=source_video,
            output_video=output_video,
            cues=cues,
            width=metadata.width,
            height=metadata.height,
            duration_sec=metadata.duration_sec,
            style=style,
            export_format=export_format,
            on_progress=on_progress,
        )
        size_bytes = output_video.stat().st_size if output_video.exists() else 0
        encoded_file = urllib.parse.quote(output_video.name)
        _update_job(
            job_id,
            status="done",
            progress=1.0,
            message="Video renderizado y listo para descargar.",
            export_filename=output_video.name,
            size_bytes=size_bytes,
            download_url=f"/api/sessions/{session_id}/download/{encoded_file}",
            finished_at=time.time(),
        )
    except Exception as exc:  # noqa: BLE001
        _update_job(
            job_id,
            status="error",
            message="Error al exportar el video.",
            error=str(exc),
            finished_at=time.time(),
        )


class VideoEditorHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the web video editor UI, video Range streams, and AI/FFmpeg APIs."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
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
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        self._send_bytes(
            status,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _stream_file(
        self,
        file_path: Path,
        content_type: str,
        download_name: str | None = None,
    ) -> None:
        if not file_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Archivo no encontrado."})
            return

        file_size = file_path.stat().st_size
        range_header = self.headers.get("Range")
        start = 0
        end = file_size - 1
        status = HTTPStatus.OK

        if range_header and file_size > 0:
            match = re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
            if match:
                start = int(match.group(1))
                if match.group(2):
                    end = min(file_size - 1, int(match.group(2)))
                if start >= file_size or start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = HTTPStatus.PARTIAL_CONTENT

        length = max(0, end - start + 1)
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            if download_name:
                encoded = urllib.parse.quote(download_name)
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{download_name}"; filename*=UTF-8\'\'{encoded}',
                )
            self.end_headers()

            with file_path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0")
        length = int(raw_len) if raw_len.isdigit() else 0
        if length <= 0 or length > 20 * 1024 * 1024:
            return {}
        data = self.rfile.read(length)
        return json.loads(data.decode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            if not INDEX_FILE.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Falta web_editor/index.html"})
                return
            self._send_bytes(
                HTTPStatus.OK,
                INDEX_FILE.read_bytes(),
                "text/html; charset=utf-8",
            )
            return

        if path == "/api/config":
            ffmpeg_exe, ffprobe_exe = ensure_ffmpeg_in_path()
            cached = _get_cached_models()
            device, _ = detect_compute_device()
            backends = available_backends()
            self._send_json(
                HTTPStatus.OK,
                {
                    "ffmpeg_available": bool(ffmpeg_exe and ffprobe_exe),
                    "backend": backends[0] if backends else None,
                    "device": device.upper(),
                    "models": [
                        {"id": m, "cached": m in cached} for m in AVAILABLE_MODELS
                    ],
                    "languages": [
                        {"id": code, "label": label} for code, label in SUPPORTED_LANGUAGES
                    ],
                    "fonts": list(CURATED_WINDOWS_FONTS),
                },
            )
            return

        if path.startswith("/api/jobs/"):
            job_id = path[len("/api/jobs/") :].strip("/")
            with _STATE_LOCK:
                job = dict(_JOBS.get(job_id, {}))
            if not job:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Trabajo no encontrado."})
                return
            elapsed = round((job.get("finished_at") or time.time()) - job["created_at"], 1)
            job["elapsed_seconds"] = elapsed
            self._send_json(HTTPStatus.OK, job)
            return

        if path.startswith("/api/sessions/"):
            parts = [p for p in path[len("/api/sessions/") :].split("/") if p]
            if len(parts) >= 2:
                sid = parts[0]
                with _STATE_LOCK:
                    sess = _SESSIONS.get(sid)
                if not sess:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Sesión expirada o inexistente."})
                    return

                if parts[1] == "video":
                    qs = urllib.parse.parse_qs(parsed.query)
                    use_proxy = qs.get("proxy", ["0"])[0] == "1"
                    target: Path = sess["source_path"]
                    if use_proxy:
                        proxy_path: Path = sess["dir"] / "preview_proxy.mp4"
                        with sess["proxy_lock"]:
                            if not proxy_path.is_file():
                                transcode_browser_preview(sess["source_path"], proxy_path)
                        target = proxy_path
                    mime = mimetypes.guess_type(target.name)[0] or "video/mp4"
                    self._stream_file(target, mime)
                    return

                if parts[1] == "download" and len(parts) == 3:
                    fname = Path(urllib.parse.unquote(parts[2])).name
                    target = sess["dir"] / fname
                    mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
                    self._stream_file(target, mime, download_name=fname)
                    return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada."})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/upload":
            self._handle_upload()
            return

        if path.startswith("/api/sessions/"):
            parts = [p for p in path[len("/api/sessions/") :].split("/") if p]
            if len(parts) == 2:
                sid, action = parts
                with _STATE_LOCK:
                    sess = _SESSIONS.get(sid)
                if not sess:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Sesión no encontrada."})
                    return
                if action == "transcribe":
                    self._handle_transcribe(sid, sess)
                    return
                if action == "export":
                    self._handle_export(sid, sess)
                    return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Ruta no encontrada."})

    def _handle_upload(self) -> None:
        raw_len = self.headers.get("Content-Length")
        if not raw_len or not raw_len.isdigit():
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Falta Content-Length válido."})
            return
        total_len = int(raw_len)
        if total_len <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "El video está vacío."})
            return
        if total_len > MAX_UPLOAD_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Video demasiado grande."})
            return

        original_name = urllib.parse.unquote(self.headers.get("X-File-Name", "video.mp4"))
        ext = Path(original_name).suffix.lower() or ".mp4"
        if ext not in ALLOWED_VIDEO_EXTS:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Formato no soportado ({ext}). Usa MP4, MOV, MKV, WEBM o AVI."},
            )
            return

        sid = uuid.uuid4().hex[:12]
        sess_dir = SESSION_ROOT / sid
        sess_dir.mkdir(parents=True, exist_ok=True)
        source_path = sess_dir / f"source{ext}"

        remaining = total_len
        try:
            with source_path.open("wb") as out:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise IOError("Conexión interrumpida al subir el video.")
                    out.write(chunk)
                    remaining -= len(chunk)
        except Exception as exc:  # noqa: BLE001
            shutil.rmtree(sess_dir, ignore_errors=True)
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Error al recibir video: {exc}"})
            return

        meta = probe_media(source_path)
        with _STATE_LOCK:
            _prune_old_state()
            _SESSIONS[sid] = {
                "session_id": sid,
                "created_at": time.time(),
                "dir": sess_dir,
                "source_path": source_path,
                "original_name": Path(original_name).name,
                "metadata": meta,
                "proxy_lock": threading.Lock(),
            }

        self._send_json(
            HTTPStatus.CREATED,
            {
                "session_id": sid,
                "filename": Path(original_name).name,
                "width": meta.width,
                "height": meta.height,
                "duration_sec": round(meta.duration_sec, 3),
                "fps": meta.fps,
                "has_audio": meta.has_audio,
                "video_url": f"/api/sessions/{sid}/video",
            },
        )

    def _handle_transcribe(self, sid: str, sess: dict[str, Any]) -> None:
        try:
            body = self._read_json_body()
        except Exception:  # noqa: BLE001
            body = {}

        model_name = str(body.get("model") or "small")
        if model_name not in AVAILABLE_MODELS:
            model_name = "small"
        language = str(body.get("language") or "auto")

        sub_settings = SubtitleSettings(
            language=language,
            model_name=model_name,
            max_chars_per_line=max(10, min(80, int(body.get("max_chars", 28)))),
            max_lines=max(1, min(3, int(body.get("max_lines", 2)))),
            min_duration_sec=max(0.2, float(body.get("min_dur", 0.45))),
            max_duration_sec=max(0.8, float(body.get("max_dur", 4.0))),
        )

        job_id = uuid.uuid4().hex[:12]
        with _STATE_LOCK:
            _prune_old_state()
            _JOBS[job_id] = {
                "job_id": job_id,
                "kind": "transcribe",
                "status": "queued",
                "progress": 0.0,
                "message": "Iniciando transcripción con IA...",
                "created_at": time.time(),
                "finished_at": None,
            }

        threading.Thread(
            target=_run_transcribe_job,
            args=(job_id, sess["source_path"], model_name, language, sub_settings),
            daemon=True,
        ).start()

        self._send_json(HTTPStatus.ACCEPTED, {"job_id": job_id})

    def _handle_export(self, sid: str, sess: dict[str, Any]) -> None:
        try:
            body = self._read_json_body()
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"JSON inválido: {exc}"})
            return

        cues = body.get("cues")
        if not isinstance(cues, list) or not cues:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "No hay subtítulos para exportar. Genera o agrega al menos un bloque."},
            )
            return

        export_format = str(body.get("format") or "mp4")
        if export_format not in ("mp4", "mov", "mov_prores"):
            export_format = "mp4"

        ext = ".mov" if export_format.startswith("mov") else ".mp4"
        stem = _safe_stem(sess["original_name"])
        out_name = f"{stem}_subtitulado{ext}"
        output_video = sess["dir"] / out_name
        style = SubtitleRenderStyle.from_dict(body.get("style") or {})
        meta: VideoMetadata = sess["metadata"]

        job_id = uuid.uuid4().hex[:12]
        with _STATE_LOCK:
            _prune_old_state()
            _JOBS[job_id] = {
                "job_id": job_id,
                "kind": "export",
                "status": "queued",
                "progress": 0.0,
                "message": f"Preparando exportación {ext.upper()}...",
                "created_at": time.time(),
                "finished_at": None,
            }

        threading.Thread(
            target=_run_export_job,
            args=(job_id, sid, sess["source_path"], output_video, cues, meta, style, export_format),
            daemon=True,
        ).start()

        self._send_json(HTTPStatus.ACCEPTED, {"job_id": job_id})


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class ReusableIPv6ThreadingHTTPServer(ReusableThreadingHTTPServer):
    address_family = socket.AF_INET6


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Editor web de video con subtítulos IA y exportación MP4/MOV"
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host de escucha")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8080")),
        help="Puerto HTTP (por defecto 8080)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Abrir automáticamente en el navegador",
    )
    args = parser.parse_args()

    ffmpeg_exe, _ = ensure_ffmpeg_in_path()
    print(f"FFmpeg: {ffmpeg_exe or 'NO ENCONTRADO'}")

    servers: list[ThreadingHTTPServer] = []
    primary_host = "127.0.0.1" if args.host == "localhost" else args.host
    server_v4 = ReusableThreadingHTTPServer((primary_host, args.port), VideoEditorHandler)
    servers.append(server_v4)

    if primary_host == "127.0.0.1" and socket.has_ipv6:
        try:
            server_v6 = ReusableIPv6ThreadingHTTPServer(
                ("::1", args.port), VideoEditorHandler
            )
            servers.append(server_v6)
            threading.Thread(target=server_v6.serve_forever, daemon=True).start()
        except OSError:
            pass

    url = f"http://{primary_host}:{args.port}"
    print(f"Editor Web iniciado en {url}")
    print("Manten esta ventana abierta mientras editas. Ctrl+C para salir.")

    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server_v4.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando editor web...")
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    main()
