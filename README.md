# Editor Web de Subtítulos IA + SRT Studio

Herramientas locales en Python + Whisper + FFmpeg para transcribir videos/audios, editar subtítulos animados en el navegador y exportar a **`.mp4` / `.mov`** o **`.srt`**.

## Herramientas incluidas

1. **Editor Web de Video (`iniciar_editor_web.bat` / `editor_web.py`)**
   - Sube videos (`.mp4`, `.mov`, `.mkv`, `.webm`), genera subtítulos con IA (`stable-whisper` / `faster-whisper`) con timestamps por palabra.
   - Previsualiza en vivo a 60fps sobre el video, arrastra la posición del texto y ajusta fuente, colores, contorno, caja de fondo y animaciones (`word_highlight`, `word_by_word`, `fade_pop`, `slide_up`).
   - Exporta video renderizado en **MP4 (H.264)**, **MOV (H.264)** o **MOV ProRes 422**, o descarga `.srt`.

2. **App de Escritorio SRT Studio (`run.bat` / `main.py`)**
   - Procesamiento por lotes con selector de carpeta, control visual de posición en el frame (`ui/position_preview.py`) y exportación de `.srt`, `.ae.json` y `.jsx` inicial para Adobe After Effects.

3. **App Web SRT Simple (`iniciar_web.bat` / `web_app.py`)**
   - Conversión directa de audio/video a `.srt` en el navegador (incluye opción de etiquetas `[G]` / `[O]` basada en `transcribir.py`).

## Instalación en Windows

Requisitos: **Python 3.10+** y **FFmpeg / FFprobe** en `PATH` (o en `C:\ffmpeg\bin`).

```bat
python -m venv venv
venv\Scripts\pip install -r requirements.txt
```

## Uso rápido

- **Editor de Video Web:** doble clic en `iniciar_editor_web.bat` (`http://127.0.0.1:8080`).
- **App de Escritorio:** doble clic en `run.bat`.
- **Web SRT Simple:** doble clic en `iniciar_web.bat` (`http://127.0.0.1:8000`).
