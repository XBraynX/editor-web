"""Central configuration, persisted settings, and extensible schemas for future phases."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

APP_TITLE = "Subtítulos SRT Studio · MVP"
BASE_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = BASE_DIR / "app_settings.json"
DEFAULT_FFMPEG_DIR = r"C:\ffmpeg\bin"

AVAILABLE_MODELS: tuple[str, ...] = ("tiny", "base", "small", "medium", "large-v3")
SUPPORTED_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("auto", "Auto-detectar"),
    ("es", "Español (es)"),
    ("en", "Inglés (en)"),
    ("pt", "Portugués (pt)"),
    ("fr", "Francés (fr)"),
    ("de", "Alemán (de)"),
    ("it", "Italiano (it)"),
)
VIDEO_EXTENSIONS: tuple[str, ...] = (
    ".mp4",
    ".mov",
    ".mkv",
    ".avi",
    ".webm",
    ".m4v",
    ".mp3",
    ".wav",
    ".m4a",
)


class PositionPreset(str, Enum):
    """Quick vertical placement presets inside the video frame."""

    TOP = "top"
    CENTER = "center"
    LOWER_THIRD = "lower_third"
    CUSTOM = "custom"


PRESET_COORDINATES: dict[PositionPreset, tuple[float, float]] = {
    PositionPreset.TOP: (0.50, 0.14),
    PositionPreset.CENTER: (0.50, 0.50),
    PositionPreset.LOWER_THIRD: (0.50, 0.84),
}


class AnimationGranularity(str, Enum):
    """Target unit for chained animations (Phase 2)."""

    CUE = "cue"
    WORD = "word"
    SYLLABLE = "syllable"


@dataclass
class FontConfig:
    """Typography configuration. MVP defaults to generic system sans-serif (Arial)."""

    family: str = "Arial"
    style: str = "Bold"
    size_px: int = 64
    scale_percent: float = 100.0
    custom_font_path: str | None = None  # Reserved for Phase 2 font picker


@dataclass
class AnimationStepConfig:
    """Single animation step in a two-step animation pipeline (Phase 2)."""

    enabled: bool = False
    effect_name: str = "none"  # e.g., "fade_pop", "slide_up", "highlight_word"
    granularity: str = AnimationGranularity.WORD.value
    duration_sec: float = 0.20
    easing: str = "ease_out"


@dataclass
class AnimationChainConfig:
    """Two sequential text animations (entry + follow-up/emphasis/exit) for Phase 2."""

    first_animation: AnimationStepConfig = field(default_factory=AnimationStepConfig)
    second_animation: AnimationStepConfig = field(default_factory=AnimationStepConfig)


@dataclass
class PositionConfig:
    """Subtitle position inside the frame (normalized 0..1 and pixel reference)."""

    preset: str = PositionPreset.LOWER_THIRD.value
    norm_x: float = 0.50
    norm_y: float = 0.84
    reference_width: int = 1920
    reference_height: int = 1080
    anchor: str = "center"

    def pixel_coordinates(
        self, width: int | None = None, height: int | None = None
    ) -> tuple[int, int]:
        """Convert normalized coordinates to integer pixels for a given resolution."""
        target_w = width or self.reference_width
        target_h = height or self.reference_height
        return (round(self.norm_x * target_w), round(self.norm_y * target_h))


@dataclass
class SubtitleSettings:
    """Parameters governing subtitle segmentation and formatting."""

    language: str = "auto"
    model_name: str = "small"
    backend: str = "auto"  # "auto" | "faster-whisper" | "stable-whisper"
    max_chars_per_line: int = 32
    max_lines: int = 2
    min_duration_sec: float = 0.45
    max_duration_sec: float = 4.50
    export_ae_json: bool = True
    export_ae_jsx: bool = False


@dataclass
class AppConfig:
    """Top-level persisted application configuration."""

    output_dir: str = ""  # Empty means next to each source video
    subtitles: SubtitleSettings = field(default_factory=SubtitleSettings)
    font: FontConfig = field(default_factory=FontConfig)
    position: PositionConfig = field(default_factory=PositionConfig)
    animations: AnimationChainConfig = field(default_factory=AnimationChainConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppConfig":
        sub_raw = raw.get("subtitles", {})
        font_raw = raw.get("font", {})
        pos_raw = raw.get("position", {})
        anim_raw = raw.get("animations", {})

        first_anim = AnimationStepConfig(**anim_raw.get("first_animation", {}))
        second_anim = AnimationStepConfig(**anim_raw.get("second_animation", {}))

        return cls(
            output_dir=str(raw.get("output_dir", "")),
            subtitles=SubtitleSettings(**sub_raw),
            font=FontConfig(**font_raw),
            position=PositionConfig(**pos_raw),
            animations=AnimationChainConfig(
                first_animation=first_anim,
                second_animation=second_anim,
            ),
        )


def load_config(path: Path = SETTINGS_FILE) -> AppConfig:
    """Load persisted app configuration, falling back to clean defaults."""
    if not path.is_file():
        return AppConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return AppConfig.from_dict(data)
    except (OSError, ValueError, TypeError):
        pass
    return AppConfig()


def save_config(config: AppConfig, path: Path = SETTINGS_FILE) -> None:
    """Persist application configuration to disk safely."""
    path.write_text(
        json.dumps(config.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def ensure_ffmpeg_in_path() -> tuple[str | None, str | None]:
    """Ensure FFmpeg & FFprobe are discoverable on PATH on Windows."""
    ffmpeg_exe = shutil.which("ffmpeg")
    ffprobe_exe = shutil.which("ffprobe")

    if (not ffmpeg_exe or not ffprobe_exe) and os.path.isdir(DEFAULT_FFMPEG_DIR):
        current_path = os.environ.get("PATH", "")
        if DEFAULT_FFMPEG_DIR.lower() not in current_path.lower():
            os.environ["PATH"] = (
                f"{current_path}{os.pathsep}{DEFAULT_FFMPEG_DIR}"
                if current_path
                else DEFAULT_FFMPEG_DIR
            )
        ffmpeg_exe = shutil.which("ffmpeg")
        ffprobe_exe = shutil.which("ffprobe")

    return ffmpeg_exe, ffprobe_exe
