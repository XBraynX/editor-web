"""ASS subtitle animation generator and FFmpeg MP4/MOV video renderer."""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from config import ensure_ffmpeg_in_path
from core.transcriber import TranscriptionCancelledError

CURATED_WINDOWS_FONTS: tuple[str, ...] = (
    "Arial",
    "Arial Black",
    "Bahnschrift",
    "Calibri",
    "Consolas",
    "Georgia",
    "Impact",
    "Segoe UI",
    "Tahoma",
    "Times New Roman",
    "Trebuchet MS",
    "Verdana",
)


@dataclass
class SubtitleRenderStyle:
    """Visual and animation settings shared between browser preview and ASS export."""

    font_family: str = "Arial"
    font_size: int = 64
    bold: bool = True
    uppercase: bool = False
    primary_color: str = "#FFFFFF"
    highlight_color: str = "#FACC15"
    outline_color: str = "#000000"
    outline_width: float = 4.0
    box_enabled: bool = False
    box_color: str = "#000000"
    box_opacity: float = 0.65
    norm_x: float = 0.50
    norm_y: float = 0.82
    animation_in: str = "fade_pop"  # none | fade_pop | slide_up | word_highlight | word_by_word
    animation_out: str = "fade_out"  # none | fade_out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SubtitleRenderStyle":
        return cls(
            font_family=str(raw.get("font_family") or "Arial"),
            font_size=max(16, min(200, int(raw.get("font_size", 64)))),
            bold=bool(raw.get("bold", True)),
            uppercase=bool(raw.get("uppercase", False)),
            primary_color=str(raw.get("primary_color") or "#FFFFFF"),
            highlight_color=str(raw.get("highlight_color") or "#FACC15"),
            outline_color=str(raw.get("outline_color") or "#000000"),
            outline_width=max(0.0, min(14.0, float(raw.get("outline_width", 4.0)))),
            box_enabled=bool(raw.get("box_enabled", False)),
            box_color=str(raw.get("box_color") or "#000000"),
            box_opacity=max(0.0, min(1.0, float(raw.get("box_opacity", 0.65)))),
            norm_x=max(0.05, min(0.95, float(raw.get("norm_x", 0.50)))),
            norm_y=max(0.06, min(0.94, float(raw.get("norm_y", 0.82)))),
            animation_in=str(raw.get("animation_in") or "fade_pop"),
            animation_out=str(raw.get("animation_out") or "fade_out"),
        )


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        return (255, 255, 255)
    try:
        return (
            int(cleaned[0:2], 16),
            int(cleaned[2:4], 16),
            int(cleaned[4:6], 16),
        )
    except ValueError:
        return (255, 255, 255)


def _hex_to_ass_color(hex_color: str, opacity: float = 1.0) -> str:
    """Convert #RRGGBB + opacity (0..1) into ASS &HAABBGGRR format."""
    r, g, b = _parse_hex_rgb(hex_color)
    alpha = round((1.0 - max(0.0, min(1.0, opacity))) * 255)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def _hex_to_ass_bgr_tag(hex_color: str) -> str:
    """Convert #RRGGBB into inline ASS &HBBGGRR& color tag."""
    r, g, b = _parse_hex_rgb(hex_color)
    return f"&H{b:02X}{g:02X}{r:02X}&"


def _format_ass_time(seconds: float) -> str:
    """Format seconds as H:MM:SS.cc (centiseconds) for ASS Dialogue lines."""
    clamped = max(0.0, seconds)
    total_cs = round(clamped * 100)
    hours, rem = divmod(total_cs, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\r\n", "\n")
        .replace("\n", r"\N")
    )


def _apply_case(text: str, uppercase: bool) -> str:
    return text.upper() if uppercase else text


def build_ass_document(
    cues: list[dict[str, Any]],
    width: int,
    height: int,
    style: SubtitleRenderStyle,
) -> str:
    """Generate a complete ASS subtitle document matching browser preview styling & animations."""
    play_w = max(16, int(width))
    play_h = max(16, int(height))
    px = round(style.norm_x * play_w)
    py = round(style.norm_y * play_h)

    primary_ass = _hex_to_ass_color(style.primary_color, 1.0)
    secondary_ass = _hex_to_ass_color(style.highlight_color, 1.0)
    outline_ass = _hex_to_ass_color(style.outline_color, 1.0)
    if style.box_enabled:
        back_ass = _hex_to_ass_color(style.box_color, style.box_opacity)
        border_style = 3
        outline_val = max(6.0, style.outline_width * 2.0)
        shadow_val = 0
    else:
        back_ass = "&H80000000"
        border_style = 1
        outline_val = style.outline_width
        shadow_val = 1.5 if style.outline_width > 0 else 0

    bold_flag = -1 if style.bold else 0
    fade_out_ms = 120 if style.animation_out == "fade_out" else 0
    highlight_bgr = _hex_to_ass_bgr_tag(style.highlight_color)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_w}
PlayResY: {play_h}
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{style.font_family},{style.font_size},{primary_ass},{secondary_ass},{outline_ass},{back_ass},{bold_flag},0,0,0,100,100,0,0,{border_style},{outline_val},{shadow_val},5,24,24,24,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events: list[str] = []

    for cue in cues:
        start = float(cue.get("start", 0.0))
        end = max(start + 0.05, float(cue.get("end", start + 1.0)))
        raw_text = str(cue.get("text", "")).strip()
        if not raw_text:
            continue

        words = cue.get("words") or []
        anim = style.animation_in

        if anim == "word_by_word" and words:
            for w_idx, w in enumerate(words):
                w_text = _apply_case(str(w.get("word", "")).strip(), style.uppercase)
                if not w_text:
                    continue
                w_start = max(start, float(w.get("start", start)))
                w_end = max(w_start + 0.05, float(w.get("end", w_start + 0.25)))
                if w_idx + 1 < len(words):
                    next_start = float(words[w_idx + 1].get("start", w_end))
                    w_end = max(w_end, min(next_start, end))
                tag = (
                    rf"{{\an5\pos({px},{py})\fscx84\fscy84"
                    rf"\t(0,85,\fscx106\fscy106)\t(85,170,\fscx100\fscy100)"
                    rf"\fad(40,{min(80, fade_out_ms)})}}"
                )
                events.append(
                    f"Dialogue: 0,{_format_ass_time(w_start)},{_format_ass_time(w_end)},"
                    f"Default,,0,0,0,,{tag}{_escape_ass_text(w_text)}"
                )
            continue

        if anim == "word_highlight" and words:
            # Build inline word highlight transitions across exact word timestamps
            # Preserve manual line breaks from cue["text"] by mapping words sequentially
            line_texts = raw_text.splitlines() or [raw_text]
            word_cursor = 0
            rendered_lines: list[str] = []

            for line in line_texts:
                tokens = line.split()
                line_parts: list[str] = []
                for tok in tokens:
                    tok_clean = _escape_ass_text(_apply_case(tok, style.uppercase))
                    if word_cursor < len(words):
                        w = words[word_cursor]
                        t_ms = max(0, round((float(w.get("start", start)) - start) * 1000))
                        word_cursor += 1
                        line_parts.append(
                            rf"{{\t({t_ms},{t_ms + 30},\1c{highlight_bgr})}}{tok_clean}"
                        )
                    else:
                        line_parts.append(tok_clean)
                rendered_lines.append(" ".join(line_parts))

            body = r"\N".join(rendered_lines)
            base_tag = rf"{{\an5\pos({px},{py})\fad(90,{fade_out_ms})}}"
            events.append(
                f"Dialogue: 0,{_format_ass_time(start)},{_format_ass_time(end)},"
                f"Default,,0,0,0,,{base_tag}{body}"
            )
            continue

        # Cue-level animations: none | fade_pop | slide_up
        escaped_text = _escape_ass_text(_apply_case(raw_text, style.uppercase))
        if anim == "fade_pop":
            tag = (
                rf"{{\an5\pos({px},{py})\fscx84\fscy84"
                rf"\t(0,150,\fscx100\fscy100)\fad(110,{fade_out_ms})}}"
            )
        elif anim == "slide_up":
            offset_y = round(max(18, play_h * 0.025))
            tag = rf"{{\an5\move({px},{py + offset_y},{px},{py},0,200)\fad(130,{fade_out_ms})}}"
        else:
            tag = rf"{{\an5\pos({px},{py})\fad(0,{fade_out_ms})}}" if fade_out_ms else rf"{{\an5\pos({px},{py})}}"

        events.append(
            f"Dialogue: 0,{_format_ass_time(start)},{_format_ass_time(end)},"
            f"Default,,0,0,0,,{tag}{escaped_text}"
        )

    return header + "\n".join(events) + "\n"


def export_video_with_subtitles(
    source_video: Path,
    output_video: Path,
    cues: list[dict[str, Any]],
    width: int,
    height: int,
    duration_sec: float,
    style: SubtitleRenderStyle,
    export_format: str = "mp4",
    on_progress: Callable[[float, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Render video with burned animated ASS subtitles into .mp4 or .mov."""
    ffmpeg_exe, _ = ensure_ffmpeg_in_path()
    if not ffmpeg_exe:
        raise RuntimeError("No se encontró FFmpeg en PATH ni en C:\\ffmpeg\\bin.")

    work_dir = output_video.parent
    work_dir.mkdir(parents=True, exist_ok=True)
    ass_filename = "subtitles_render.ass"
    ass_path = work_dir / ass_filename
    ass_path.write_text(
        build_ass_document(cues, width=width, height=height, style=style),
        encoding="utf-8",
    )

    if export_format == "mov_prores":
        codec_args = [
            "-c:v", "prores_ks",
            "-profile:v", "2",
            "-pix_fmt", "yuv422p10le",
            "-c:a", "pcm_s16le",
        ]
    elif export_format == "mov":
        codec_args = [
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "19",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
        ]
    else:  # mp4 default
        codec_args = [
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
        ]

    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(source_video),
        "-vf",
        f"ass={ass_filename}",
        *codec_args,
        "-progress",
        "pipe:1",
        "-nostats",
        str(output_video),
    ]

    err_log_path = work_dir / f"ffmpeg_err_{threading.get_ident()}.log"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with err_log_path.open("w+", encoding="utf-8", errors="replace") as err_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=str(work_dir),
                stdout=subprocess.PIPE,
                stderr=err_fh,
                text=True,
                creationflags=creationflags,
            )

            total_us = max(1.0, (duration_sec or 1.0) * 1_000_000.0)
            if on_progress:
                on_progress(0.05, "Renderizando video con subtítulos animados...")

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if cancel_event and cancel_event.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise TranscriptionCancelledError("Exportación cancelada.")

                line = raw_line.strip()
                if line.startswith("out_time_us="):
                    try:
                        out_us = int(line.split("=", 1)[1])
                        pct = min(0.98, max(0.05, out_us / total_us))
                        if on_progress:
                            on_progress(pct, f"Renderizando video... {int(pct * 100)}%")
                    except ValueError:
                        pass
                elif line == "progress=end":
                    break

            ret = proc.wait(timeout=30)
            if ret != 0:
                err_fh.seek(0)
                err_tail = err_fh.read().strip()[-400:]
                raise RuntimeError(f"FFmpeg falló al exportar: {err_tail or 'error desconocido'}")

            if on_progress:
                on_progress(1.0, "Video exportado y listo para descargar.")
            return output_video
    finally:
        for tmp in (ass_path, err_log_path):
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        time.sleep(0.02)


def transcode_browser_preview(source_video: Path, preview_mp4: Path) -> Path:
    """Create a fast browser-playable H.264 MP4 proxy when needed (e.g., HEVC/ProRes .MOV)."""
    ffmpeg_exe, _ = ensure_ffmpeg_in_path()
    if not ffmpeg_exe:
        raise RuntimeError("No se encontró FFmpeg.")

    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(source_video),
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "26",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(preview_mp4),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, capture_output=True, text=True, creationflags=creationflags)
    if proc.returncode != 0:
        raise RuntimeError(f"No se pudo generar vista previa: {proc.stderr[-250:]}")
    return preview_mp4
