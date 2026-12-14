"""Modern, clean Tkinter desktop interface for Subtítulos SRT Studio."""

from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from config import (
    APP_TITLE,
    AVAILABLE_MODELS,
    PRESET_COORDINATES,
    SUPPORTED_LANGUAGES,
    VIDEO_EXTENSIONS,
    AppConfig,
    PositionPreset,
    ensure_ffmpeg_in_path,
    load_config,
    save_config,
)
from core.after_effects_prep import (
    build_after_effects_jsx,
    build_after_effects_manifest,
    write_after_effects_jsx,
    write_after_effects_manifest,
)
from core.subtitles import build_subtitle_cues, write_srt
from core.transcriber import (
    MediaTranscriber,
    TranscriptionCancelledError,
    available_backends,
    detect_compute_device,
    probe_media,
)
from ui.position_preview import PositionPreviewCanvas

# Dark studio palette
BG_MAIN = "#0f1117"
BG_CARD = "#171b24"
BG_INPUT = "#1f2430"
BORDER = "#2c3344"
FG_TEXT = "#f3f4f6"
FG_MUTED = "#9ca3af"
ACCENT = "#f59e0b"
ACCENT_HOVER = "#fbbf24"
GREEN = "#22c55e"
RED = "#ef4444"


def _format_mmss(seconds: float) -> str:
    sec = max(0, int(seconds))
    mm, ss = divmod(sec, 60)
    return f"{mm:02d}:{ss:02d}"


class SubtitleStudioApp(tk.Tk):
    """Main desktop window coordinating batch video-to-SRT & AE preparation."""

    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1120x740")
        self.minsize(980, 660)
        self.configure(bg=BG_MAIN)

        self.config_data: AppConfig = load_config()
        self.transcriber = MediaTranscriber()
        self.selected_files: list[Path] = []
        self._event_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._cancel_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._is_running = False
        self._run_started_at = 0.0
        self._current_progress = 0.0
        self._syncing_pos = False

        self._configure_styles()
        self._init_vars()
        self._build_layout()
        self._refresh_environment_badge()
        self._apply_config_to_ui()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self._poll_events)
        self.after(500, self._tick_clock)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure(".", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 9))
        style.configure("Main.TFrame", background=BG_MAIN)
        style.configure("Card.TFrame", background=BG_CARD, relief="flat")
        style.configure("CardTitle.TLabel", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 10, "bold"))
        style.configure("Muted.TLabel", background=BG_CARD, foreground=FG_MUTED, font=("Segoe UI", 9))
        style.configure("Header.TLabel", background=BG_MAIN, foreground=FG_TEXT, font=("Segoe UI", 14, "bold"))
        style.configure("SubHeader.TLabel", background=BG_MAIN, foreground=FG_MUTED, font=("Segoe UI", 9))

        style.configure(
            "TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=FG_TEXT,
            bordercolor=BORDER,
            arrowcolor=FG_TEXT,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", BG_INPUT)],
            selectbackground=[("readonly", BG_INPUT)],
            selectforeground=[("readonly", FG_TEXT)],
        )
        style.configure(
            "TEntry",
            fieldbackground=BG_INPUT,
            foreground=FG_TEXT,
            bordercolor=BORDER,
            insertcolor=FG_TEXT,
        )
        style.configure(
            "TSpinbox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=FG_TEXT,
            bordercolor=BORDER,
            arrowcolor=FG_TEXT,
        )
        style.configure(
            "TCheckbutton",
            background=BG_CARD,
            foreground=FG_TEXT,
            font=("Segoe UI", 9),
        )
        style.map("TCheckbutton", background=[("active", BG_CARD)])

        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=ACCENT,
            bordercolor=BORDER,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            thickness=10,
        )

    def _init_vars(self) -> None:
        sub = self.config_data.subtitles
        pos = self.config_data.position
        font = self.config_data.font

        self.var_output_dir = tk.StringVar(value=self.config_data.output_dir)
        self.var_language_label = tk.StringVar()
        self.var_model = tk.StringVar(value=sub.model_name)
        self.var_max_chars = tk.IntVar(value=sub.max_chars_per_line)
        self.var_max_lines = tk.IntVar(value=sub.max_lines)
        self.var_min_dur = tk.DoubleVar(value=sub.min_duration_sec)
        self.var_max_dur = tk.DoubleVar(value=sub.max_duration_sec)
        self.var_font_size = tk.IntVar(value=font.size_px)
        self.var_export_ae_json = tk.BooleanVar(value=sub.export_ae_json)
        self.var_export_ae_jsx = tk.BooleanVar(value=sub.export_ae_jsx)

        self.var_pos_preset = tk.StringVar(value=pos.preset)
        self.var_norm_x = tk.DoubleVar(value=round(pos.norm_x, 3))
        self.var_norm_y = tk.DoubleVar(value=round(pos.norm_y, 3))
        self.var_res_w = tk.IntVar(value=pos.reference_width)
        self.var_res_h = tk.IntVar(value=pos.reference_height)
        self.var_pixel_info = tk.StringVar(value="")

        self.var_status_text = tk.StringVar(value="Listo para procesar.")
        self.var_time_text = tk.StringVar(value="Transcurrido: 00:00  |  Restante: --:--")

        self._lang_label_to_code = {label: code for code, label in SUPPORTED_LANGUAGES}
        self._lang_code_to_label = {code: label for code, label in SUPPORTED_LANGUAGES}
        self.var_language_label.set(
            self._lang_code_to_label.get(sub.language, "Auto-detectar")
        )

    def _make_btn(
        self,
        parent: tk.Misc,
        text: str,
        command,
        primary: bool = False,
        danger: bool = False,
        padx: int = 12,
        pady: int = 6,
    ) -> tk.Button:
        if primary:
            bg, fg, active_bg = ACCENT, "#111827", ACCENT_HOVER
        elif danger:
            bg, fg, active_bg = "#3b1c22", "#fca5a5", "#52252e"
        else:
            bg, fg, active_bg = BG_INPUT, FG_TEXT, "#2b3242"

        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=active_bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=padx,
            pady=pady,
            cursor="hand2",
            font=("Segoe UI", 9, "bold" if primary else "normal"),
        )

    def _build_layout(self) -> None:
        root = ttk.Frame(self, style="Main.TFrame", padding=16)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=5)
        root.columnconfigure(1, weight=4)
        root.rowconfigure(1, weight=1)

        # Header
        header = ttk.Frame(root, style="Main.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        header.columnconfigure(0, weight=1)

        left_h = ttk.Frame(header, style="Main.TFrame")
        left_h.grid(row=0, column=0, sticky="w")
        ttk.Label(left_h, text="Subtítulos SRT Studio", style="Header.TLabel").pack(anchor="w")
        ttk.Label(
            left_h,
            text="Video → .SRT limpio + datos base para Adobe After Effects (fuente genérica: Arial)",
            style="SubHeader.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        self.env_badge = tk.Label(
            header,
            text="Detectando entorno...",
            bg=BG_CARD,
            fg=FG_MUTED,
            padx=12,
            pady=6,
            font=("Segoe UI", 9, "bold"),
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.env_badge.grid(row=0, column=1, sticky="e")

        # Left column: Files + Progress/Log
        left_col = ttk.Frame(root, style="Main.TFrame")
        left_col.grid(row=1, column=0, sticky="nsew", padx=(0, 10))
        left_col.rowconfigure(0, weight=3)
        left_col.rowconfigure(1, weight=3)
        left_col.columnconfigure(0, weight=1)

        self._build_files_card(left_col).grid(row=0, column=0, sticky="nsew", pady=(0, 10))
        self._build_progress_card(left_col).grid(row=1, column=0, sticky="nsew")

        # Right column: Subtitle options + Position Preview
        right_col = ttk.Frame(root, style="Main.TFrame")
        right_col.grid(row=1, column=1, sticky="nsew")
        right_col.rowconfigure(1, weight=1)
        right_col.columnconfigure(0, weight=1)

        self._build_settings_card(right_col).grid(row=0, column=0, sticky="new", pady=(0, 10))
        self._build_position_card(right_col).grid(row=1, column=0, sticky="nsew")

    def _build_files_card(self, parent: tk.Misc) -> ttk.Frame:
        card = tk.Frame(
            parent, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=14, pady=12
        )
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)

        top = ttk.Frame(card, style="Card.TFrame")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="1. Videos / Audios a procesar", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )

        btns = ttk.Frame(top, style="Card.TFrame")
        btns.grid(row=0, column=1, sticky="e")
        self.btn_add_files = self._make_btn(btns, "+ Videos", self._add_files)
        self.btn_add_files.pack(side="left", padx=(0, 6))
        self.btn_add_folder = self._make_btn(btns, "+ Carpeta", self._add_folder)
        self.btn_add_folder.pack(side="left", padx=(0, 6))
        self.btn_remove = self._make_btn(btns, "Quitar", self._remove_selected)
        self.btn_remove.pack(side="left", padx=(0, 6))
        self.btn_clear = self._make_btn(btns, "Limpiar", self._clear_files)
        self.btn_clear.pack(side="left")

        list_frame = tk.Frame(card, bg="#0b0d12", highlightthickness=1, highlightbackground=BORDER)
        list_frame.grid(row=1, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        self.file_listbox = tk.Listbox(
            list_frame,
            bg="#0b0d12",
            fg=FG_TEXT,
            selectbackground="#293245",
            selectforeground=ACCENT,
            borderwidth=0,
            highlightthickness=0,
            activestyle="none",
            selectmode="extended",
            font=("Segoe UI", 9),
        )
        self.file_listbox.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        self.file_listbox.bind("<Delete>", lambda _e: self._remove_selected())

        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.file_listbox.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.file_listbox.configure(yscrollcommand=sb.set)

        out_row = ttk.Frame(card, style="Card.TFrame")
        out_row.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        out_row.columnconfigure(1, weight=1)

        ttk.Label(out_row, text="Salida:", style="Muted.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self.entry_output = ttk.Entry(out_row, textvariable=self.var_output_dir)
        self.entry_output.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        self._make_btn(out_row, "Elegir...", self._choose_output_dir, padx=10, pady=4).grid(
            row=0, column=2, padx=(0, 4)
        )
        self._make_btn(out_row, "Misma carpeta", self._reset_output_dir, padx=10, pady=4).grid(
            row=0, column=3, padx=(0, 4)
        )
        self._make_btn(out_row, "Abrir", self._open_output_dir, padx=10, pady=4).grid(
            row=0, column=4
        )

        ttk.Label(
            card,
            text="Si dejas Salida vacío, el .srt se guardará junto a cada video original.",
            style="Muted.TLabel",
        ).grid(row=3, column=0, sticky="w", pady=(4, 0))

        return card

    def _build_progress_card(self, parent: tk.Misc) -> ttk.Frame:
        card = tk.Frame(
            parent, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=14, pady=12
        )
        card.columnconfigure(0, weight=1)
        card.rowconfigure(3, weight=1)

        top = ttk.Frame(card, style="Card.TFrame")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Estado y ejecución", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(top, textvariable=self.var_time_text, style="Muted.TLabel").grid(
            row=0, column=1, sticky="e"
        )

        self.progress_bar = ttk.Progressbar(
            card,
            style="Accent.Horizontal.TProgressbar",
            orient="horizontal",
            mode="determinate",
            maximum=100,
        )
        self.progress_bar.grid(row=1, column=0, sticky="ew", pady=(10, 6))

        ttk.Label(card, textvariable=self.var_status_text, style="Muted.TLabel").grid(
            row=2, column=0, sticky="w", pady=(0, 8)
        )

        log_box = tk.Frame(card, bg="#0b0d12", highlightthickness=1, highlightbackground=BORDER)
        log_box.grid(row=3, column=0, sticky="nsew")
        log_box.columnconfigure(0, weight=1)
        log_box.rowconfigure(0, weight=1)

        self.log_text = tk.Text(
            log_box,
            bg="#0b0d12",
            fg="#d1d5db",
            borderwidth=0,
            highlightthickness=0,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            height=8,
        )
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=8, pady=6)
        self.log_text.tag_configure("ok", foreground=GREEN)
        self.log_text.tag_configure("warn", foreground=ACCENT)
        self.log_text.tag_configure("err", foreground=RED)

        log_sb = ttk.Scrollbar(log_box, orient="vertical", command=self.log_text.yview)
        log_sb.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_sb.set)

        actions = ttk.Frame(card, style="Card.TFrame")
        actions.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        actions.columnconfigure(0, weight=1)

        self.btn_process = self._make_btn(
            actions, "Procesar videos → .SRT", self._start_processing, primary=True, pady=9
        )
        self.btn_process.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.btn_cancel = self._make_btn(
            actions, "Cancelar", self._cancel_processing, danger=True, padx=16, pady=9
        )
        self.btn_cancel.grid(row=0, column=1, sticky="e")
        self.btn_cancel.configure(state="disabled")

        return card

    def _build_settings_card(self, parent: tk.Misc) -> ttk.Frame:
        card = tk.Frame(
            parent, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=14, pady=12
        )
        card.columnconfigure((0, 1), weight=1)

        ttk.Label(card, text="2. Parámetros de subtítulo", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )

        # Row 1: Idioma & Modelo
        ttk.Label(card, text="Idioma del audio", style="Muted.TLabel").grid(
            row=1, column=0, sticky="w"
        )
        ttk.Label(card, text="Modelo Whisper", style="Muted.TLabel").grid(
            row=1, column=1, sticky="w", padx=(10, 0)
        )

        self.combo_lang = ttk.Combobox(
            card,
            textvariable=self.var_language_label,
            values=[label for _, label in SUPPORTED_LANGUAGES],
            state="readonly",
        )
        self.combo_lang.grid(row=2, column=0, sticky="ew", pady=(2, 8))

        self.combo_model = ttk.Combobox(
            card,
            textvariable=self.var_model,
            values=list(AVAILABLE_MODELS),
            state="readonly",
        )
        self.combo_model.grid(row=2, column=1, sticky="ew", padx=(10, 0), pady=(2, 8))

        # Row 2: Max chars & Max lines
        ttk.Label(card, text="Máx. caracteres / línea", style="Muted.TLabel").grid(
            row=3, column=0, sticky="w"
        )
        ttk.Label(card, text="Máx. líneas por bloque", style="Muted.TLabel").grid(
            row=3, column=1, sticky="w", padx=(10, 0)
        )

        ttk.Spinbox(card, from_=10, to=80, textvariable=self.var_max_chars).grid(
            row=4, column=0, sticky="ew", pady=(2, 8)
        )
        ttk.Spinbox(card, from_=1, to=3, textvariable=self.var_max_lines).grid(
            row=4, column=1, sticky="ew", padx=(10, 0), pady=(2, 8)
        )

        # Row 3: Min/Max duration & Font scale
        ttk.Label(card, text="Duración mín / máx (seg)", style="Muted.TLabel").grid(
            row=5, column=0, sticky="w"
        )
        ttk.Label(card, text="Tamaño base AE (px · Arial)", style="Muted.TLabel").grid(
            row=5, column=1, sticky="w", padx=(10, 0)
        )

        dur_row = ttk.Frame(card, style="Card.TFrame")
        dur_row.grid(row=6, column=0, sticky="ew", pady=(2, 8))
        dur_row.columnconfigure((0, 1), weight=1)
        ttk.Spinbox(dur_row, from_=0.2, to=3.0, increment=0.1, textvariable=self.var_min_dur).grid(
            row=0, column=0, sticky="ew", padx=(0, 4)
        )
        ttk.Spinbox(dur_row, from_=1.0, to=10.0, increment=0.5, textvariable=self.var_max_dur).grid(
            row=0, column=1, sticky="ew", padx=(4, 0)
        )

        spin_font = ttk.Spinbox(
            card,
            from_=24,
            to=140,
            increment=2,
            textvariable=self.var_font_size,
            command=self._on_font_size_changed,
        )
        spin_font.grid(row=6, column=1, sticky="ew", padx=(10, 0), pady=(2, 8))
        spin_font.bind("<FocusOut>", lambda _e: self._on_font_size_changed())
        spin_font.bind("<Return>", lambda _e: self._on_font_size_changed())

        # Row 4: After Effects options
        ttk.Checkbutton(
            card,
            text="Exportar .ae.json (timestamps por palabra + posición para After Effects)",
            variable=self.var_export_ae_json,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(2, 2))

        ttk.Checkbutton(
            card,
            text="Generar script .jsx inicial para importar directo en After Effects",
            variable=self.var_export_ae_jsx,
        ).grid(row=8, column=0, columnspan=2, sticky="w")

        return card

    def _build_position_card(self, parent: tk.Misc) -> ttk.Frame:
        card = tk.Frame(
            parent, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER, padx=14, pady=12
        )
        card.columnconfigure(0, weight=1)
        card.rowconfigure(2, weight=1)

        top = ttk.Frame(card, style="Card.TFrame")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="3. Posición del texto en el frame", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )

        aspect_bar = ttk.Frame(top, style="Card.TFrame")
        aspect_bar.grid(row=0, column=1, sticky="e")
        self._make_btn(
            aspect_bar, "16:9", lambda: self._set_reference_res(1920, 1080), padx=8, pady=3
        ).pack(side="left", padx=(0, 4))
        self._make_btn(
            aspect_bar, "9:16", lambda: self._set_reference_res(1080, 1920), padx=8, pady=3
        ).pack(side="left", padx=(0, 4))
        self._make_btn(
            aspect_bar, "1:1", lambda: self._set_reference_res(1080, 1080), padx=8, pady=3
        ).pack(side="left")

        presets_row = ttk.Frame(card, style="Card.TFrame")
        presets_row.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self._make_btn(
            presets_row,
            "Arriba",
            lambda: self._apply_preset(PositionPreset.TOP),
            padx=12,
            pady=4,
        ).pack(side="left", padx=(0, 6))
        self._make_btn(
            presets_row,
            "Centro",
            lambda: self._apply_preset(PositionPreset.CENTER),
            padx=12,
            pady=4,
        ).pack(side="left", padx=(0, 6))
        self._make_btn(
            presets_row,
            "Inferior (Lower Third)",
            lambda: self._apply_preset(PositionPreset.LOWER_THIRD),
            padx=12,
            pady=4,
        ).pack(side="left")

        self.preview_canvas = PositionPreviewCanvas(
            card,
            on_change=self._on_canvas_position_changed,
            width=360,
            height=205,
        )
        self.preview_canvas.grid(row=2, column=0, sticky="nsew")

        coords_row = ttk.Frame(card, style="Card.TFrame")
        coords_row.grid(row=3, column=0, sticky="ew", pady=(8, 2))
        coords_row.columnconfigure((1, 3), weight=1)

        ttk.Label(coords_row, text="X (0-1):", style="Muted.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 4)
        )
        spin_x = ttk.Spinbox(
            coords_row,
            from_=0.05,
            to=0.95,
            increment=0.02,
            textvariable=self.var_norm_x,
            command=self._on_manual_coords_changed,
            width=7,
        )
        spin_x.grid(row=0, column=1, sticky="ew", padx=(0, 10))
        spin_x.bind("<Return>", lambda _e: self._on_manual_coords_changed())
        spin_x.bind("<FocusOut>", lambda _e: self._on_manual_coords_changed())

        ttk.Label(coords_row, text="Y (0-1):", style="Muted.TLabel").grid(
            row=0, column=2, sticky="w", padx=(0, 4)
        )
        spin_y = ttk.Spinbox(
            coords_row,
            from_=0.06,
            to=0.94,
            increment=0.02,
            textvariable=self.var_norm_y,
            command=self._on_manual_coords_changed,
            width=7,
        )
        spin_y.grid(row=0, column=3, sticky="ew")
        spin_y.bind("<Return>", lambda _e: self._on_manual_coords_changed())
        spin_y.bind("<FocusOut>", lambda _e: self._on_manual_coords_changed())

        ttk.Label(card, textvariable=self.var_pixel_info, style="Muted.TLabel").grid(
            row=4, column=0, sticky="w", pady=(2, 0)
        )
        return card

    def _refresh_environment_badge(self) -> None:
        ffmpeg_exe, _ = ensure_ffmpeg_in_path()
        backends = available_backends()
        device, _ = detect_compute_device()
        backend_label = backends[0] if backends else "sin motor"
        ff_label = "FFmpeg OK" if ffmpeg_exe else "Falta FFmpeg"
        self.env_badge.configure(
            text=f"Motor: {backend_label} ({device.upper()})  ·  {ff_label}",
            fg=GREEN if (ffmpeg_exe and backends) else ACCENT,
        )

    def _apply_config_to_ui(self) -> None:
        pos = self.config_data.position
        self.preview_canvas.set_video_resolution(pos.reference_width, pos.reference_height)
        self.preview_canvas.set_font_preview(self.config_data.font.family, self.config_data.font.size_px)
        self.preview_canvas.set_normalized_position(pos.norm_x, pos.norm_y, notify=False)
        self._update_pixel_readout()

    def _update_pixel_readout(self) -> None:
        w = max(16, int(self.var_res_w.get() or 1920))
        h = max(16, int(self.var_res_h.get() or 1080))
        nx = max(0.05, min(0.95, float(self.var_norm_x.get() or 0.5)))
        ny = max(0.06, min(0.94, float(self.var_norm_y.get() or 0.84)))
        px_x, px_y = round(nx * w), round(ny * h)
        preset = self.var_pos_preset.get()
        self.var_pixel_info.set(
            f"Preset: {preset}  ·  Coordenadas AE: ({px_x}, {px_y}) px en {w}×{h}  (arrastra en el recuadro)"
        )

    def _on_canvas_position_changed(self, nx: float, ny: float, preset_name: str) -> None:
        self._syncing_pos = True
        try:
            self.var_norm_x.set(round(nx, 3))
            self.var_norm_y.set(round(ny, 3))
            self.var_pos_preset.set(preset_name)
            self._update_pixel_readout()
        finally:
            self._syncing_pos = False

    def _on_manual_coords_changed(self) -> None:
        if self._syncing_pos:
            return
        try:
            nx = max(0.05, min(0.95, float(self.var_norm_x.get())))
            ny = max(0.06, min(0.94, float(self.var_norm_y.get())))
        except (ValueError, tk.TclError):
            return
        self.var_pos_preset.set(PositionPreset.CUSTOM.value)
        self.preview_canvas.set_normalized_position(nx, ny, notify=False)
        self._update_pixel_readout()

    def _apply_preset(self, preset: PositionPreset) -> None:
        nx, ny = PRESET_COORDINATES[preset]
        self._syncing_pos = True
        try:
            self.var_pos_preset.set(preset.value)
            self.var_norm_x.set(nx)
            self.var_norm_y.set(ny)
            self.preview_canvas.apply_preset(preset)
            self._update_pixel_readout()
        finally:
            self._syncing_pos = False

    def _set_reference_res(self, w: int, h: int) -> None:
        self.var_res_w.set(w)
        self.var_res_h.set(h)
        self.preview_canvas.set_video_resolution(w, h)
        self._update_pixel_readout()

    def _on_font_size_changed(self) -> None:
        try:
            size = int(self.var_font_size.get())
        except (ValueError, tk.TclError):
            return
        self.preview_canvas.set_font_preview(self.config_data.font.family, size)

    def _add_files(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in VIDEO_EXTENSIONS)
        paths = filedialog.askopenfilenames(
            title="Seleccionar videos o audios",
            filetypes=[("Videos y Audios", patterns), ("Todos los archivos", "*.*")],
        )
        self._append_media_paths([Path(p) for p in paths])

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory(title="Seleccionar carpeta con videos")
        if not folder:
            return
        found = sorted(
            p for p in Path(folder).iterdir()
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
        )
        if not found:
            messagebox.showinfo(APP_TITLE, "No se encontraron videos ni audios compatibles en esa carpeta.")
            return
        self._append_media_paths(found)

    def _append_media_paths(self, paths: list[Path]) -> None:
        existing = set(self.selected_files)
        added: list[Path] = []
        for p in paths:
            if p.is_file() and p not in existing:
                self.selected_files.append(p)
                self.file_listbox.insert("end", f"{p.name}   —   {p.parent}")
                existing.add(p)
                added.append(p)

        if added and len(self.selected_files) == len(added):
            # Probe first video in background to auto-match preview aspect ratio
            threading.Thread(target=self._probe_first_video, args=(added[0],), daemon=True).start()

    def _probe_first_video(self, path: Path) -> None:
        meta = probe_media(path)
        self._event_queue.put(("probe_res", (meta.width, meta.height)))

    def _remove_selected(self) -> None:
        indices = list(self.file_listbox.curselection())
        for idx in reversed(indices):
            self.file_listbox.delete(idx)
            del self.selected_files[idx]

    def _clear_files(self) -> None:
        self.file_listbox.delete(0, "end")
        self.selected_files.clear()

    def _choose_output_dir(self) -> None:
        folder = filedialog.askdirectory(title="Carpeta de salida para .SRT")
        if folder:
            self.var_output_dir.set(folder)

    def _reset_output_dir(self) -> None:
        self.var_output_dir.set("")

    def _open_output_dir(self) -> None:
        target = self.var_output_dir.get().strip()
        if target and Path(target).is_dir():
            os.startfile(target)  # type: ignore[attr-defined]
        elif self.selected_files:
            os.startfile(str(self.selected_files[0].parent))  # type: ignore[attr-defined]
        else:
            os.startfile(os.getcwd())  # type: ignore[attr-defined]

    def _collect_config(self) -> AppConfig:
        lang_code = self._lang_label_to_code.get(self.var_language_label.get(), "auto")
        cfg = self.config_data
        cfg.output_dir = self.var_output_dir.get().strip()
        cfg.subtitles.language = lang_code
        cfg.subtitles.model_name = self.var_model.get() or "small"
        cfg.subtitles.max_chars_per_line = max(10, int(self.var_max_chars.get() or 32))
        cfg.subtitles.max_lines = max(1, int(self.var_max_lines.get() or 2))
        cfg.subtitles.min_duration_sec = max(0.1, float(self.var_min_dur.get() or 0.45))
        cfg.subtitles.max_duration_sec = max(0.5, float(self.var_max_dur.get() or 4.5))
        cfg.subtitles.export_ae_json = bool(self.var_export_ae_json.get())
        cfg.subtitles.export_ae_jsx = bool(self.var_export_ae_jsx.get())

        cfg.font.size_px = max(16, int(self.var_font_size.get() or 64))
        cfg.position.preset = self.var_pos_preset.get() or PositionPreset.LOWER_THIRD.value
        cfg.position.norm_x = max(0.05, min(0.95, float(self.var_norm_x.get() or 0.5)))
        cfg.position.norm_y = max(0.06, min(0.94, float(self.var_norm_y.get() or 0.84)))
        cfg.position.reference_width = max(16, int(self.var_res_w.get() or 1920))
        cfg.position.reference_height = max(16, int(self.var_res_h.get() or 1080))
        return cfg

    def _append_log(self, message: str, tag: str = "") -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {message}\n", tag or ())
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_running_state(self, running: bool) -> None:
        self._is_running = running
        state_idle = "disabled" if running else "normal"
        self.btn_process.configure(state=state_idle)
        self.btn_add_files.configure(state=state_idle)
        self.btn_add_folder.configure(state=state_idle)
        self.btn_remove.configure(state=state_idle)
        self.btn_clear.configure(state=state_idle)
        self.btn_cancel.configure(state="normal" if running else "disabled")

    def _start_processing(self) -> None:
        if self._is_running:
            return
        if not self.selected_files:
            messagebox.showwarning(APP_TITLE, "Agrega al menos un video o audio antes de procesar.")
            return

        cfg = self._collect_config()
        save_config(cfg)

        files_copy = list(self.selected_files)
        self._cancel_event.clear()
        self._run_started_at = time.monotonic()
        self._current_progress = 0.0
        self.progress_bar["value"] = 0
        self._set_running_state(True)
        self._append_log(f"Iniciando lote de {len(files_copy)} archivo(s)...", "warn")

        self._worker_thread = threading.Thread(
            target=self._process_batch_worker,
            args=(files_copy, cfg),
            daemon=True,
        )
        self._worker_thread.start()

    def _cancel_processing(self) -> None:
        if self._is_running:
            self._cancel_event.set()
            self.var_status_text.set("Cancelando proceso...")
            self._append_log("Solicitud de cancelación enviada...", "warn")

    def _process_batch_worker(self, files: list[Path], cfg: AppConfig) -> None:
        total = len(files)
        completed = 0

        try:
            for idx, video_path in enumerate(files):
                if self._cancel_event.is_set():
                    raise TranscriptionCancelledError("Lote cancelado por el usuario.")

                def on_file_progress(pct: float, msg: str, base_idx: int = idx) -> None:
                    overall = (base_idx + pct) / total
                    self._event_queue.put(("progress", (overall, f"[{base_idx + 1}/{total}] {msg}")))

                raw = self.transcriber.transcribe_file(
                    media_path=video_path,
                    model_name=cfg.subtitles.model_name,
                    language=cfg.subtitles.language,
                    backend=cfg.subtitles.backend,
                    on_progress=on_file_progress,
                    cancel_event=self._cancel_event,
                )

                cues = build_subtitle_cues(raw.words, cfg.subtitles)
                out_dir = Path(cfg.output_dir) if cfg.output_dir else video_path.parent
                srt_path = out_dir / f"{video_path.stem}.srt"
                write_srt(cues, srt_path)

                extra_msg = ""
                if cfg.subtitles.export_ae_json or cfg.subtitles.export_ae_jsx:
                    manifest = build_after_effects_manifest(
                        source_video=video_path,
                        cues=cues,
                        metadata=raw.metadata,
                        config=cfg,
                        detected_language=raw.detected_language,
                    )
                    if cfg.subtitles.export_ae_json:
                        ae_json_path = out_dir / f"{video_path.stem}.ae.json"
                        write_after_effects_manifest(manifest, ae_json_path)
                        extra_msg += f" + {ae_json_path.name}"
                    if cfg.subtitles.export_ae_jsx:
                        ae_jsx_path = out_dir / f"{video_path.stem}.jsx"
                        write_after_effects_jsx(manifest, ae_jsx_path)
                        extra_msg += f" + {ae_jsx_path.name}"

                completed += 1
                self._event_queue.put(
                    (
                        "log_ok",
                        (
                            f"Listo ({raw.elapsed_sec}s, {len(cues)} bloques, "
                            f"{raw.metadata.width}×{raw.metadata.height}, {raw.detected_language}): "
                            f"{srt_path.name}{extra_msg}"
                        ),
                    )
                )

            self._event_queue.put(("done", f"Lote completado ({completed}/{total} archivo(s))."))
        except TranscriptionCancelledError as exc:
            self._event_queue.put(("cancelled", str(exc)))
        except Exception as exc:  # noqa: BLE001
            self._event_queue.put(("error", str(exc)))

    def _poll_events(self) -> None:
        while True:
            try:
                kind, payload = self._event_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "probe_res":
                w, h = payload  # type: ignore[misc]
                self._set_reference_res(w, h)
            elif kind == "progress":
                overall, msg = payload  # type: ignore[misc]
                self._current_progress = float(overall)
                self.progress_bar["value"] = round(self._current_progress * 100, 1)
                self.var_status_text.set(str(msg))
            elif kind == "log_ok":
                self._append_log(str(payload), "ok")
            elif kind == "done":
                self._current_progress = 1.0
                self.progress_bar["value"] = 100
                self.var_status_text.set(str(payload))
                self._append_log(str(payload), "ok")
                self._set_running_state(False)
            elif kind == "cancelled":
                self.var_status_text.set("Proceso cancelado.")
                self._append_log(str(payload), "warn")
                self._set_running_state(False)
            elif kind == "error":
                self.var_status_text.set("Error durante la transcripción.")
                self._append_log(f"ERROR: {payload}", "err")
                self._set_running_state(False)
                messagebox.showerror(APP_TITLE, f"Ocurrió un error:\n{payload}")

        self.after(80, self._poll_events)

    def _tick_clock(self) -> None:
        if self._is_running:
            elapsed = time.monotonic() - self._run_started_at
            if self._current_progress > 0.05:
                est_total = elapsed / self._current_progress
                rem_str = f"~{_format_mmss(max(0.0, est_total - elapsed))}"
            else:
                rem_str = "--:--"
            self.var_time_text.set(f"Transcurrido: {_format_mmss(elapsed)}  |  Restante: {rem_str}")
        self.after(500, self._tick_clock)

    def _on_close(self) -> None:
        try:
            save_config(self._collect_config())
        except Exception:  # noqa: BLE001
            pass
        if self._is_running:
            self._cancel_event.set()
        self.destroy()
