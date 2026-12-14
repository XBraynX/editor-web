import os
import random
import stable_whisper

# Configuración de FFmpeg
ffmpeg_path = r'C:\ffmpeg\bin' 
os.environ["PATH"] += os.pathsep + ffmpeg_path

model = stable_whisper.load_model('small')
archivo = 'Ismath.mp4'

print(f"Procesando {archivo}...")
result = model.transcribe(archivo, language='en', fp16=False)
result.split_by_length(max_chars=20)

# --- DISTRIBUCIÓN MATEMÁTICA INYECTADA EN PALABRAS ---
for i, segment in enumerate(result.segments):
    posicion = i % 10
    
    # Verificamos que el segmento tenga palabras internas
    if segment.words:
        # Modificamos la primera palabra del segmento para engañar al exportador
        palabra_inicial = segment.words[0].word.strip()
        
        if posicion == 2:
            # 10% Verde [G]
            segment.words[0].word = f"[G]{palabra_inicial} "
        elif posicion == 6:
            # 10% Naranja [O]
            segment.words[0].word = f"[O]{palabra_inicial} "
        else:
            # 80% Blanco - Nos aseguramos de mantenerlo limpio
            segment.words[0].word = f"{palabra_inicial} "

# Exportar
result.to_srt_vtt('Ismath.srt', word_level=False)
print("¡Hecho! Ahora el SRT sí incluirá los prefijos [G] y [O].")