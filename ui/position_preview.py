"""Interactive frame preview widget for subtitle X/Y positioning."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from config import PRESET_COORDINATES, PositionPreset


class PositionPreviewCanvas(tk.Canvas):
    """Visual 2D frame canvas showing title-safe guides and draggable subtitle text."""

    def __init__(
        self,
        master: tk.Misc,
        on_change: Callable[[float, float, str], None] | None = None,
        width: int = 340,
        height: int = 210,
        **kwargs,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=height,
            bg="#0b0d12",
            highlightthickness=1,
            highlightbackground="#2b3245",
            cursor="crosshair",
            **kwargs,
        )
        self._on_change = on_change
        self._video_w = 1920
        self._video_h = 1080
        self._norm_x = 0.50
        self._norm_y = 0.84
        self._font_family = "Arial"
        self._font_size_px = 64
        self._frame_rect = (10, 10, width - 10, height - 10)
        self._dragging = False

        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<ButtonPress-1>", self._handle_press)
        self.bind("<B1-Motion>", self._handle_drag)
        self.bind("<ButtonRelease-1>", self._handle_release)

    def set_video_resolution(self, width: int, height: int) -> None:
        self._video_w = max(16, int(width))
        self._video_h = max(16, int(height))
        self.redraw()

    def set_font_preview(self, family: str, size_px: int) -> None:
        self._font_family = family or "Arial"
        self._font_size_px = max(12, int(size_px))
        self.redraw()

    def set_normalized_position(
        self, norm_x: float, norm_y: float, notify: bool = False
    ) -> None:
        self._norm_x = max(0.05, min(0.95, float(norm_x)))
        self._norm_y = max(0.06, min(0.94, float(norm_y)))
        self.redraw()
        if notify and self._on_change:
            self._on_change(self._norm_x, self._norm_y, PositionPreset.CUSTOM.value)

    def apply_preset(self, preset: PositionPreset) -> None:
        if preset in PRESET_COORDINATES:
            nx, ny = PRESET_COORDINATES[preset]
            self._norm_x = nx
            self._norm_y = ny
            self.redraw()
            if self._on_change:
                self._on_change(self._norm_x, self._norm_y, preset.value)

    def _compute_frame_box(self) -> tuple[float, float, float, float]:
        cw = max(120, self.winfo_width() or int(self["width"]))
        ch = max(100, self.winfo_height() or int(self["height"]))
        pad = 14
        avail_w = max(40, cw - pad * 2)
        avail_h = max(40, ch - pad * 2)

        aspect = self._video_w / self._video_h
        if avail_w / avail_h > aspect:
            frame_h = avail_h
            frame_w = frame_h * aspect
        else:
            frame_w = avail_w
            frame_h = frame_w / aspect

        x0 = (cw - frame_w) / 2
        y0 = (ch - frame_h) / 2
        return (x0, y0, x0 + frame_w, y0 + frame_h)

    def _event_to_norm(self, event_x: float, event_y: float) -> tuple[float, float]:
        x0, y0, x1, y1 = self._frame_rect
        fw = max(1.0, x1 - x0)
        fh = max(1.0, y1 - y0)
        nx = max(0.05, min(0.95, (event_x - x0) / fw))
        ny = max(0.06, min(0.94, (event_y - y0) / fh))
        return round(nx, 3), round(ny, 3)

    def _handle_press(self, event: tk.Event) -> None:
        self._dragging = True
        nx, ny = self._event_to_norm(event.x, event.y)
        self.set_normalized_position(nx, ny, notify=True)

    def _handle_drag(self, event: tk.Event) -> None:
        if not self._dragging:
            return
        nx, ny = self._event_to_norm(event.x, event.y)
        self.set_normalized_position(nx, ny, notify=True)

    def _handle_release(self, _event: tk.Event) -> None:
        self._dragging = False

    def redraw(self) -> None:
        self.delete("all")
        x0, y0, x1, y1 = self._compute_frame_box()
        self._frame_rect = (x0, y0, x1, y1)
        fw = x1 - x0
        fh = y1 - y0

        # Video frame background
        self.create_rectangle(
            x0, y0, x1, y1,
            fill="#141925",
            outline="#4b5568",
            width=1.5,
        )

        # Title-safe inner guide (10% inset)
        inset_x = fw * 0.08
        inset_y = fh * 0.08
        self.create_rectangle(
            x0 + inset_x,
            y0 + inset_y,
            x1 - inset_x,
            y1 - inset_y,
            outline="#2b3448",
            dash=(4, 4),
            width=1,
        )

        # Center crosshairs (subtle)
        cx = x0 + fw * 0.5
        cy = y0 + fh * 0.5
        self.create_line(cx, y0 + 6, cx, y1 - 6, fill="#222938", dash=(2, 4))
        self.create_line(x0 + 6, cy, x1 - 6, cy, fill="#222938", dash=(2, 4))

        # Resolution label at top-left of frame
        self.create_text(
            x0 + 6,
            y0 + 6,
            anchor="nw",
            text=f"{self._video_w}×{self._video_h}",
            fill="#6b7280",
            font=("Segoe UI", 8),
        )

        # Subtitle anchor coordinates inside frame
        sx = x0 + fw * self._norm_x
        sy = y0 + fh * self._norm_y
        scaled_font_pt = max(8, min(20, round(self._font_size_px * (fh / self._video_h) * 0.85)))

        sample_text = "Subtítulo de ejemplo"
        text_id = self.create_text(
            sx,
            sy,
            text=sample_text,
            fill="#ffffff",
            font=(self._font_family, scaled_font_pt, "bold"),
            anchor="center",
        )
        bbox = self.bbox(text_id)
        if bbox:
            bx0, by0, bx1, by1 = bbox
            bg_id = self.create_rectangle(
                bx0 - 8,
                by0 - 4,
                bx1 + 8,
                by1 + 4,
                fill="#0b0d12",
                outline="#f59e0b",
                width=1.5,
            )
            self.tag_lower(bg_id, text_id)

        # Anchor dot
        self.create_oval(
            sx - 3, sy - 3, sx + 3, sy + 3,
            fill="#f59e0b",
            outline="",
        )
