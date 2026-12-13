"""Backend de dictado con Hex (opcional).

Hex ya trae su propio reconocimiento (Parakeet, en GPU si está disponible).
Este módulo solo adapta ese motor al flujo de Escúchame: acumula el audio
del dictado por segmentos (corta al detectar silencio tras habla) y
transcribe cada segmento llamando a ``hex transcribe``. El texto vuelve al
motor principal, que le aplica las correcciones de siempre antes de escribirlo.

Si Hex no está instalado o no arranca, el motor principal usa Vosk como
antes: este backend es opt-in (``dictation_engine: "hex"`` en el config).
"""

from __future__ import annotations

import array
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable

SAMPLE_RATE = 16000
SILENCE_MS_DEFAULT = 800
MAX_SEGMENT_MS_DEFAULT = 15000
RMS_THRESHOLD = 300


def hex_executable(configured: str = "") -> str:
    """Localiza el binario de Hex: el del config, el PATH o /usr/bin/hex."""
    configured = (configured or "").strip()
    if configured:
        return configured
    found = shutil.which("hex")
    if found:
        return found
    return "/usr/bin/hex" if Path("/usr/bin/hex").exists() else ""


def hex_ready(executable: str) -> bool:
    """True si Hex responde; si no está en marcha, intenta arrancarlo una vez."""
    if not executable:
        return False
    try:
        r = subprocess.run(
            [executable, "status"], capture_output=True, text=True, timeout=10
        )
        if r.returncode == 0 and "Listener" in r.stdout:
            return True
        subprocess.run(
            [executable, "start"], capture_output=True, text=True, timeout=60
        )
        r = subprocess.run(
            [executable, "status"], capture_output=True, text=True, timeout=10
        )
        return r.returncode == 0 and "Listener" in r.stdout
    except Exception:
        return False


def transcribe_wav_hex(wav_path, executable: str = "hex", timeout: int = 180) -> str:
    """Transcribe un WAV con el modelo de Hex. Devuelve el texto ('' si no hay voz)."""
    r = subprocess.run(
        [executable, "transcribe", str(wav_path)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if r.returncode != 0:
        # Un segmento sin voz (ruido, pausa) no es un error: es texto vacío.
        salida = f"{r.stderr or ''} {r.stdout or ''}".lower()
        if "no speech was heard" in salida:
            return ""
        detalle = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(detalle[-1] if detalle else f"hex transcribe salió {r.returncode}")
    return r.stdout.strip()


def _rms(data: bytes) -> float:
    if len(data) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(data[: len(data) - (len(data) % 2)])
    if not samples:
        return 0.0
    return (sum(int(x) * int(x) for x in samples) / len(samples)) ** 0.5


class HexSegmentBuffer:
    """Acumula PCM s16 a 16 kHz y corta el segmento al detectar silencio tras habla.

    ``transcriber`` recibe la ruta de un WAV temporal y devuelve el texto.
    """

    def __init__(
        self,
        transcriber: Callable[[str], str],
        silence_ms: int = SILENCE_MS_DEFAULT,
        max_segment_ms: int = MAX_SEGMENT_MS_DEFAULT,
        threshold: float = RMS_THRESHOLD,
        min_speech_ms: int = 300,
    ):
        self.transcriber = transcriber
        self.silence_ms = silence_ms
        self.max_segment_ms = max_segment_ms
        self.threshold = threshold
        self.min_speech_ms = min_speech_ms
        self._buf = bytearray()
        self._speech_ms = 0
        self._silence_ms = 0
        self._total_ms = 0

    def _reset(self) -> None:
        self._buf.clear()
        self._speech_ms = 0
        self._silence_ms = 0
        self._total_ms = 0

    def clear(self) -> None:
        """Descarta lo acumulado sin transcribir."""
        self._reset()

    def feed(self, data: bytes) -> str:
        """Añade un trozo de audio; devuelve texto si se cerró un segmento."""
        if not data:
            return ""
        self._buf.extend(data)
        chunk_ms = (len(data) // 2) * 1000 // SAMPLE_RATE
        self._total_ms += chunk_ms
        if _rms(data) > self.threshold:
            self._speech_ms += chunk_ms
            self._silence_ms = 0
        elif self._speech_ms:
            self._silence_ms += chunk_ms
        if self._speech_ms and self._silence_ms >= self.silence_ms:
            if self._speech_ms < self.min_speech_ms:
                # Ruido corto al entrar en dictado: se descarta sin llamar a Hex.
                self._reset()
                return ""
            return self.flush()
        if self._total_ms >= self.max_segment_ms:
            if self._speech_ms >= self.min_speech_ms:
                return self.flush()
            if self._total_ms >= self.max_segment_ms:
                self._reset()
        return ""

    def flush(self) -> str:
        """Transcribe lo acumulado (si hubo habla) y vacía el buffer."""
        if not self._buf or self._speech_ms < self.min_speech_ms:
            self._reset()
            return ""
        pcm = bytes(self._buf)
        self._reset()
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        try:
            with wave.open(tmp, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(SAMPLE_RATE)
                wav.writeframes(pcm)
            tmp.close()
            return (self.transcriber(tmp.name) or "").strip()
        finally:
            try:
                tmp.close()
            except Exception:
                pass
            Path(tmp.name).unlink(missing_ok=True)
