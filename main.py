"""Entry point for Subtítulos SRT Studio desktop application."""

from __future__ import annotations

import ctypes
import sys

from config import ensure_ffmpeg_in_path
from ui.app import SubtitleStudioApp


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def main() -> None:
    _enable_windows_dpi_awareness()
    ensure_ffmpeg_in_path()
    app = SubtitleStudioApp()
    app.mainloop()


if __name__ == "__main__":
    main()
