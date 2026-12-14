"""After Effects manifest (.ae.json) and ExtendScript (.jsx) preparation layer.

Designed for MVP subtitle placement + generic font metadata today, while keeping
clean extension hooks for Phase 2 custom fonts and two chained word/syllable animations.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from config import AppConfig
from core.subtitles import SubtitleCue, estimate_word_syllables
from core.transcriber import VideoMetadata


def build_after_effects_manifest(
    source_video: Path,
    cues: list[SubtitleCue],
    metadata: VideoMetadata,
    config: AppConfig,
    detected_language: str,
    include_syllables: bool = False,
) -> dict[str, Any]:
    """Build a structured JSON payload ready for After Effects import/automation."""
    px_x, px_y = config.position.pixel_coordinates(metadata.width, metadata.height)

    serialized_cues: list[dict[str, Any]] = []
    for cue in cues:
        words_payload: list[dict[str, Any]] = []
        for w_idx, w in enumerate(cue.words):
            word_entry: dict[str, Any] = {
                "word": w.word.strip(),
                "start": round(w.start, 3),
                "end": round(w.end, 3),
            }
            if include_syllables:
                word_entry["syllables"] = [
                    asdict(s) for s in estimate_word_syllables(w, w_idx)
                ]
            words_payload.append(word_entry)

        serialized_cues.append(
            {
                "index": cue.index,
                "start": cue.start,
                "end": cue.end,
                "duration": round(max(0.0, cue.end - cue.start), 3),
                "text": cue.text,
                "words": words_payload,
            }
        )

    return {
        "schema_version": "1.0",
        "generator": "subtitles-ae-prep",
        "video": {
            "source_file": str(source_video),
            "filename": source_video.name,
            "width": metadata.width,
            "height": metadata.height,
            "fps": metadata.fps,
            "duration_sec": round(metadata.duration_sec, 3),
            "language": detected_language,
        },
        "placement": {
            "preset": config.position.preset,
            "anchor": config.position.anchor,
            "normalized": {
                "x": round(config.position.norm_x, 4),
                "y": round(config.position.norm_y, 4),
            },
            "pixels": {
                "x": px_x,
                "y": px_y,
            },
        },
        "typography": {
            "family": config.font.family,
            "style": config.font.style,
            "size_px": config.font.size_px,
            "scale_percent": config.font.scale_percent,
            "custom_font_path": config.font.custom_font_path,
        },
        "animation_chain": asdict(config.animations),
        "cues": serialized_cues,
    }


def write_after_effects_manifest(
    manifest: dict[str, Any],
    output_path: Path,
) -> Path:
    """Persist the .ae.json manifest using UTF-8 encoding."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return output_path


def build_after_effects_jsx(manifest: dict[str, Any]) -> str:
    """Generate a clean ExtendScript (.jsx) starter to create a positioned AE text layer.

    In Phase 2, this builder will read `manifest["animation_chain"]` to attach
    two sequential word/syllable animators (TextAnimator + Range Selector).
    """
    payload_json = json.dumps(manifest, ensure_ascii=False)
    return f"""// Generado automaticamente por Subtítulos SRT Studio (MVP)
// Ejecutar en Adobe After Effects: File > Scripts > Run Script File...
(function () {{
    var data = {payload_json};

    app.beginUndoGroup("Importar Subtitulos SRT Studio");
    try {{
        var comp = app.project.activeItem;
        if (!(comp instanceof CompItem)) {{
            comp = app.project.items.addComp(
                data.video.filename + "_Subtitles",
                data.video.width || 1920,
                data.video.height || 1080,
                1.0,
                Math.max(10, data.video.duration_sec || 60),
                data.video.fps || 30
            );
        }}

        var textLayer = comp.layers.addText("Subtitulos");
        textLayer.name = "Subtitulos (" + data.typography.family + ")";

        var textProp = textLayer.property("Source Text");
        var baseDoc = textProp.value;
        baseDoc.font = data.typography.family || "Arial";
        baseDoc.fontSize = data.typography.size_px || 64;
        baseDoc.justification = ParagraphJustification.CENTER_JUSTIFY;
        textProp.setValue(baseDoc);

        var posX = data.placement.pixels.x;
        var posY = data.placement.pixels.y;
        textLayer.property("Transform").property("Position").setValue([posX, posY]);

        var cues = data.cues || [];
        for (var i = 0; i < cues.length; i++) {{
            var cue = cues[i];
            var doc = textProp.valueAtTime(cue.start, false);
            doc.text = cue.text;
            textProp.setValueAtTime(cue.start, doc);

            // Limpia el texto al finalizar si hay pausa antes del siguiente bloque
            var nextStart = (i + 1 < cues.length) ? cues[i + 1].start : (cue.end + 0.5);
            if (nextStart - cue.end > 0.08) {{
                var emptyDoc = textProp.valueAtTime(cue.end, false);
                emptyDoc.text = "";
                textProp.setValueAtTime(cue.end, emptyDoc);
            }}
        }}

        alert("Capa de subtitulos creada (" + cues.length + " bloques).");
    }} finally {{
        app.endUndoGroup();
    }}
}})();
"""


def write_after_effects_jsx(manifest: dict[str, Any], output_path: Path) -> Path:
    """Write the starter ExtendScript (.jsx) file alongside the SRT."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(build_after_effects_jsx(manifest), encoding="utf-8")
    return output_path
