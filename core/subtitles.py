"""Subtitle segmentation, timing normalization, and clean SRT export."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from config import SubtitleSettings


@dataclass(frozen=True)
class WordTimestamp:
    """Single transcribed word with precise start/end seconds."""

    word: str
    start: float
    end: float
    probability: float = 1.0


@dataclass(frozen=True)
class SyllableTimestamp:
    """Syllable-level timing unit reserved for Phase 2 animations."""

    syllable: str
    start: float
    end: float
    word_index: int


@dataclass
class SubtitleCue:
    """Single formatted SRT cue backed by word-level timestamps."""

    index: int
    start: float
    end: float
    text: str
    words: list[WordTimestamp] = field(default_factory=list)


def format_srt_timestamp(seconds: float) -> str:
    """Convert non-negative seconds to standard SRT format HH:MM:SS,mmm."""
    clamped = max(0.0, seconds)
    total_ms = round(clamped * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _wrap_cue_text(text: str, max_chars_per_line: int, max_lines: int) -> str:
    """Wrap cue text cleanly into balanced lines."""
    clean = " ".join(text.split())
    if not clean:
        return ""
    if max_chars_per_line <= 0:
        return clean

    wrapped = textwrap.wrap(
        clean,
        width=max_chars_per_line,
        break_long_words=False,
        break_on_hyphens=False,
    )
    if max_lines > 0 and len(wrapped) > max_lines:
        kept = wrapped[: max_lines - 1]
        remainder = " ".join(wrapped[max_lines - 1 :])
        kept.append(remainder)
        return "\n".join(kept)
    return "\n".join(wrapped)


def build_subtitle_cues(
    words: list[WordTimestamp],
    settings: SubtitleSettings,
    pause_threshold_sec: float = 0.70,
) -> list[SubtitleCue]:
    """Group word timestamps into readable, AE-ready subtitle cues."""
    valid_words = [w for w in words if w.word.strip()]
    if not valid_words:
        return []

    max_chars_per_line = max(8, settings.max_chars_per_line)
    max_lines = max(1, settings.max_lines)
    max_cue_chars = max_chars_per_line * max_lines
    max_dur = max(0.5, settings.max_duration_sec)
    min_dur = max(0.1, min(settings.min_duration_sec, max_dur))

    groups: list[list[WordTimestamp]] = []
    current: list[WordTimestamp] = []
    current_chars = 0

    for word in valid_words:
        token = word.word.strip()
        if not current:
            current = [word]
            current_chars = len(token)
            continue

        prev_word = current[-1]
        gap = word.start - prev_word.end
        projected_chars = current_chars + 1 + len(token)
        projected_dur = word.end - current[0].start

        should_split = (
            gap >= pause_threshold_sec
            or projected_chars > max_cue_chars
            or projected_dur > max_dur
        )
        if should_split:
            groups.append(current)
            current = [word]
            current_chars = len(token)
        else:
            current.append(word)
            current_chars = projected_chars

    if current:
        groups.append(current)

    cues: list[SubtitleCue] = []
    for idx, group in enumerate(groups, start=1):
        start = max(0.0, group[0].start)
        end = max(start + 0.05, group[-1].end)

        # Enforce minimum duration without overlapping the next cue
        if end - start < min_dur:
            desired_end = start + min_dur
            if idx < len(groups):
                next_start = max(start + 0.05, groups[idx][0].start - 0.02)
                end = min(desired_end, next_start)
            else:
                end = desired_end

        raw_text = " ".join(w.word.strip() for w in group)
        formatted_text = _wrap_cue_text(raw_text, max_chars_per_line, max_lines)
        cues.append(
            SubtitleCue(
                index=idx,
                start=round(start, 3),
                end=round(end, 3),
                text=formatted_text,
                words=group,
            )
        )

    return cues


def estimate_word_syllables(word: WordTimestamp, word_index: int) -> list[SyllableTimestamp]:
    """Basic vowel-cluster syllable timing splitter prepared for Phase 2 animations."""
    text = word.word.strip()
    if not text:
        return []

    vowels = set("aeiouáéíóúüAEIOUÁÉÍÓÚÜ")
    chunks: list[str] = []
    buf = ""
    seen_vowel = False

    for ch in text:
        buf += ch
        if ch in vowels:
            seen_vowel = True
        elif seen_vowel and len(buf) >= 2:
            chunks.append(buf)
            buf = ""
            seen_vowel = False

    if buf:
        if chunks and not any(c in vowels for c in buf):
            chunks[-1] += buf
        else:
            chunks.append(buf)

    if not chunks:
        chunks = [text]

    total_chars = max(1, sum(len(c) for c in chunks))
    duration = max(0.04, word.end - word.start)
    cursor = word.start
    result: list[SyllableTimestamp] = []

    for i, syl in enumerate(chunks):
        part_dur = duration * (len(syl) / total_chars)
        syl_end = word.end if i == len(chunks) - 1 else min(word.end, cursor + part_dur)
        result.append(
            SyllableTimestamp(
                syllable=syl,
                start=round(cursor, 3),
                end=round(max(cursor + 0.01, syl_end), 3),
                word_index=word_index,
            )
        )
        cursor = syl_end

    return result


def render_srt(cues: list[SubtitleCue]) -> str:
    """Render subtitle cues into a clean UTF-8 SRT string."""
    blocks: list[str] = []
    for i, cue in enumerate(cues, start=1):
        start_ts = format_srt_timestamp(cue.start)
        end_ts = format_srt_timestamp(cue.end)
        blocks.append(f"{i}\n{start_ts} --> {end_ts}\n{cue.text}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt(cues: list[SubtitleCue], output_path: Path) -> Path:
    """Write formatted SRT cues to disk using UTF-8 encoding."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_srt(cues), encoding="utf-8")
    return output_path
