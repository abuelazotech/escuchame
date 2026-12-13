from __future__ import annotations

import ctypes
import fcntl
import gc
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable

from .actions import Command, run_command
from .corrections import (
    add_correction,
    apply_corrections,
    apply_corrections_to_text,
    load_corrections,
    log_unknown,
    normalize_text as _normalize_text,
    parse_correction,
)
from .hex_engine import HexSegmentBuffer, hex_executable, hex_ready, transcribe_wav_hex
from .wake import SLEEP, WAKE, detect_wake


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


# El modelo multilingüe a veces transcribe una palabra suelta en cirílico
# (p. ej. «ampliar» -> «Амплиар»). Transliteramos esos glifos a latín para
# reconocer los comandos cortos de corrección («continuar», «anterior»...).
_CYRILLIC_TO_LATIN = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def _command_key(text: str) -> str:
    """Normaliza un segmento corto para comparar comandos de corrección."""
    latin = text.lower().translate(_CYRILLIC_TO_LATIN)
    return _normalize_text(latin)


def _clean_word(text: str) -> str:
    """Quita espacios y puntuación de los extremos (p. ej. «sotec.» -> «sotec»)."""
    return re.sub(r"^[^\w]+|[^\w]+$", "", (text or "").strip(), flags=re.UNICODE)


# El modelo a veces transcribe en cirílico (y alguna palabra sale en otro
# idioma): para dictar en español esos glifos se transliteran a latín antes
# de escribirlos, igual que ya se hacía para reconocer los comandos cortos.
_CYRILLIC_PAIRS = {}
for _ord, _lat in _CYRILLIC_TO_LATIN.items():  # maketrans: claves ordinales
    _ch = chr(_ord)
    _CYRILLIC_PAIRS[_ch] = _lat
    _CYRILLIC_PAIRS[_ch.upper()] = _lat.capitalize()
_CYRILLIC_LATIN_FULL = str.maketrans(_CYRILLIC_PAIRS)


def _correction_log(msg: str) -> None:
    """Registro de depuración del flujo de corrección (solo con env activada).

    Lo pone el lanzador (CONTROL_VOZ_DEBUG=1) para diagnosticar en vivo qué
    decisión tomó cada paso; sin la variable no escribe nada.
    """
    if not os.environ.get("CONTROL_VOZ_DEBUG"):
        return
    try:
        from datetime import datetime

        from .config import config_dir

        path = config_dir() / "correccion-debug.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%H:%M:%S} {msg}\n")
    except Exception:
        pass


def _latinize(text: str) -> str:
    """Si el segmento trae cirílico, lo pasa a alfabeto latino (legible)."""
    if not any("\u0400" <= ch <= "\u04FF" for ch in text):
        return text
    return text.translate(_CYRILLIC_LATIN_FULL)


# Una corrección en espera caduca a los 45 s sin actividad: si no se usa
# (reemplazo, ENTER o «continuar»), se cancela sola soltando la selección,
# para que el dictado siguiente vuelva a ser texto normal y no «corrección»
# de algo olvidado. Escribir a mano renueva el plazo (touch_correction), así
# que teclear la palabra buena con calma no caduca a media escritura.
CORRECTION_TIMEOUT_SECONDS = 45.0

# Tiempo que se espera tras el clic físico antes del doble clic sintético.
# El umbral de doble clic de Cinnamon es 400 ms: si el clic sintético llega
# antes, el sistema lo une al clic físico y la aplicación recibe un TRIPLE
# clic (selecciona la línea/el párrafo entero en vez de la palabra).
DOUBLE_CLICK_WAIT_SECONDS = 0.45

# Una corrección es una palabra (o dos como «Abuelazo Tech»). Un segmento
# más largo es una frase dictada normal: no debe sustituir ni aprenderse.
MAX_CORRECTION_WORDS = 2
MAX_CORRECTION_CHARS = 40


def _is_corr_command(clave: str, *words: str) -> bool:
    """True si el segmento (ya en clave) es ese comando de corrección.

    Tolerante a la transcripción: «confirmare» vale por «confirmar» si una
    palabra del segmento se parece mucho (similitud ≥ 0,85). Segmentos de
    dictado normal con una palabra parecida a un comando son rarísimos en
    este contexto (solo se mira estando ya en modo corrección).
    """
    tokens = [t for t in clave.split() if t]
    if not tokens or len(tokens) > 2:
        return False
    return any(
        len(tok) >= 4 and max(_similarity(tok, w) for w in words) >= 0.85
        for tok in tokens
    )


def _is_correction_trigger(text: str) -> bool:
    """True si el segmento es el disparador de corrección («enmendar»/«corregir»).

    Tolerante a la transcripción: basta una palabra del segmento muy parecida
    a alguna de las dos (p. ej. «mendara» cuando el reconocedor oye mal el
    disparador). Segmentos largos de dictado normal no disparan nunca.
    """
    tokens = [t for t in _normalize_text(text).split() if t]
    if not tokens or len(tokens) > 6:
        return False
    if any(t in {"enmendar", "corregir"} for t in tokens):
        return True
    return any(
        len(t) >= 5
        and max(_similarity(t, "enmendar"), _similarity(t, "corregir")) >= 0.8
        for t in tokens
    )


# Acciones destructivas: exigen coincidencia casi exacta para no cerrar nada por error.
STRICT_COMMAND_PHRASES = {
    _normalize_text(p) for p in ("cerrar ventana", "cerrar terminal", "cerrar ghostty")
}


# Ventanas que necesitan Ctrl+Shift+V para pegar (Ctrl+V no pega en terminales).
TERMINAL_WM_CLASSES = (
    "wave",
    "ghostty",
    "gnome-terminal",
    "konsole",
    "xterm",
    "alacritty",
    "kitty",
    "wezterm",
    "tilix",
    "terminator",
    "mate-terminal",
    "xfce4-terminal",
    "lxterminal",
    "urxvt",
    "terminology",
)


def _active_window_class() -> str:
    """Devuelve el WM_CLASS de la ventana activa en minúsculas ('' si falla)."""
    try:
        wid = subprocess.check_output(
            ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        if not wid:
            return ""
        salida = subprocess.check_output(
            ["xprop", "-id", wid, "WM_CLASS"], text=True, stderr=subprocess.DEVNULL
        )
    except Exception:
        return ""
    if "=" not in salida:
        return ""
    resto = salida.split("=", 1)[1]
    nombres = re.findall(r'"([^"]+)"', resto)
    if nombres:
        return " ".join(nombres).lower()
    return resto.strip().strip('"').lower()


def _is_terminal_window() -> bool:
    clase = _active_window_class()
    return any(nombre in clase for nombre in TERMINAL_WM_CLASSES)


PUNCTUATION_SIGNS = {
    "coma": ",",
    "punto seguido": ".",
    "punto y aparte": ".\n\n",
    "dos puntos": ":",
    "punto y coma": ";",
    "signo de exclamacion": "!",
    "signo de interrogacion": "?",
    "puntos suspensivos": "...",
}


def _punctuate_dictation(text: str) -> tuple[str, bool]:
    """Sustituye frases de puntuación por su signo. Devuelve texto y si hubo cambio."""
    tokens = list(re.finditer(r"[^\W_]+", text, flags=re.UNICODE))
    if not tokens:
        return text, False
    folded = [_normalize_text(match.group(0)) for match in tokens]
    keys = sorted(PUNCTUATION_SIGNS, key=lambda key: (-len(key.split()), -len(key)))
    parts: list[str] = []
    cursor = 0
    index = 0
    changed = False
    while index < len(tokens):
        hit = None
        for key in keys:
            words = key.split()
            if folded[index:index + len(words)] == words:
                hit = (key, len(words))
                break
        if hit:
            key, count = hit
            parts.append(text[cursor:tokens[index].start()].rstrip())
            parts.append(PUNCTUATION_SIGNS[key])
            cursor = tokens[index + count - 1].end()
            index += count
            changed = True
        else:
            index += 1
    parts.append(text[cursor:])
    return "".join(parts), changed


@dataclass
class EngineEvent:
    kind: str
    text: str = ""


class VoiceEngine:
    def __init__(self, config: dict, on_event: Callable[[EngineEvent], None]):
        self.config = config
        self.on_event = on_event
        self.corrections = load_corrections()
        self.wake_word_enabled = bool(config.get("wake_word_enabled", True))
        self.state = config.get("state", "off")
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        # Modelo ligero (siempre cargado: wake word y comandos) y modelo de
        # dictado (grande, cargado solo mientras se dicta).
        self._light_model = None
        self._heavy_model = None
        self._dict_rec = None
        self._light_path = ""
        self._heavy_path = ""
        self._unload_at: float | None = None
        self._model_cls = None
        self._recognizer_cls = None
        # Backend de dictado opcional con Hex (config "dictation_engine":
        # "vosk" por defecto, "hex" para usar Hex/Parakeet). Si Hex no está
        # disponible se cae a Vosk sin romper el dictado.
        self._dictation_engine = str(config.get("dictation_engine", "vosk") or "vosk").strip().lower()
        self._hex_exe = hex_executable(str(config.get("hex_path", "") or ""))
        self._hex_checked = False
        self._hex_ok = False
        self._hex_buffer: HexSegmentBuffer | None = None
        # Corrección en vivo: True entre decir "enmendar" (o hacer Alt+clic
        # sobre una palabra) y la palabra de reemplazo o "continuar"
        # (ver _emit_dictation_text y manual_word_at).
        self._correcting = False
        self._correcting_wrong = ""
        self._correcting_since = 0.0
        # True si se teclearon caracteres desde que empezó la corrección
        # (el selector lo avisa): distingue «escribí la buena» de «no toqué
        # nada» aunque la selección primaria de X11 quede rancia tras
        # escribir encima en apps Qt (Kdenlive), que no la refrescan.
        self._correcting_typed = False
        # Texto tecleado durante la corrección, capturado por el selector
        # X11 (keycodes). Se prefiere a leer la selección de la aplicación:
        # en terminales/TUI (Wave/OpenCode) Shift+Left no selecciona nada y
        # la lectura por portapapeles devolvía '' («no se aprendió nada»).
        self._typed_buffer = ""
        # De dónde salió la corrección: el ratón selecciona una palabra que
        # Escúchame no escribió (hay que fiarse de la selección de la app);
        # por voz, en cambio, sabemos qué palabra escribimos nosotros.
        self._correction_from_mouse = False
        # Últimos caracteres escritos por el motor (dictado/reemplazo), para
        # poder volver a seleccionar la última palabra con flechas sin
        # depender de Ctrl+Shift+flechas, que las terminales no soportan.
        self._written_tail = ""
        # Lo pone la interfaz cuando el selector manual está activo:
        # True agarra ENTER/ESC (confirmar/cancelar la corrección sin que
        # lleguen a la aplicación); False los suelta. Sin selector, no-op.
        self._correction_key_grab: Callable[[bool], None] = lambda _on: None
        # Nombre del gesto para los carteles («Super+Alt+clic» por defecto);
        # lo ajusta la interfaz según la combinación configurada.
        self._manual_gesture_label = "Super+Alt+clic"

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self.corrections = load_corrections()
            self.wake_word_enabled = bool(self.config.get("wake_word_enabled", True))
            self._dictation_engine = str(self.config.get("dictation_engine", "vosk") or "vosk").strip().lower()
            self._hex_exe = hex_executable(str(self.config.get("hex_path", "") or ""))
            self._hex_checked = False
            self._hex_ok = False
            self._hex_buffer = None
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc:
            try:
                proc.terminate()
            except Exception:
                pass
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=10)
        self._thread = None
        self._proc = None
        self._end_correction()
        self._hex_buffer = None
        self._dict_rec = None
        self._heavy_model = None
        self._light_model = None
        self._unload_at = None
        gc.collect()

    def set_state(self, state: str) -> None:
        if state not in {"off", "command", "dictation"}:
            return
        self.state = state
        self.on_event(EngineEvent("state", state))

    def _model_paths(self) -> tuple[str, str]:
        """Devuelve (modelo ligero, modelo de dictado).

        El ligero se usa para wake word y comandos; si no existe se cae al de
        dictado para no romper instalaciones antiguas.
        """
        heavy = str(self.config.get("model_path", "") or "").strip()
        light = str(self.config.get("light_model_path", "") or "").strip()
        if not light or not os.path.isdir(light):
            light = heavy
        return light, heavy

    def _run(self) -> None:
        try:
            from vosk import KaldiRecognizer, Model, SetLogLevel  # type: ignore
        except Exception as e:
            self.on_event(EngineEvent("error", f"Vosk no disponible: {e}"))
            return

        SetLogLevel(-1)
        self._model_cls = Model
        self._recognizer_cls = KaldiRecognizer

        light_path, heavy_path = self._model_paths()
        self._light_path, self._heavy_path = light_path, heavy_path
        try:
            self._light_model = Model(light_path)
        except Exception as e:
            self.on_event(EngineEvent("error", f"No se pudo cargar el modelo Vosk. Configura la ruta en Configuración. Detalle: {e}"))
            return

        commands = [Command(**c) for c in self.config.get("commands", []) if c.get("enabled", True)]
        phrases = [c.phrase for c in commands]
        phrases.extend(["modo control", "modo comando", "modo dictado", "apagar", "apagar control", "activar control", "activar dictado"])
        phrases.extend(self.config.get("dictionary", []))
        phrases = sorted({p for p in phrases if p})

        grammar = json.dumps(phrases, ensure_ascii=False)
        rec_cmd = KaldiRecognizer(self._light_model, 16000, grammar)
        rec_wake = KaldiRecognizer(self._light_model, 16000) if self.wake_word_enabled else None
        if light_path == heavy_path:
            # Un solo modelo: el dictado reutiliza el que ya está cargado.
            self._dict_rec = KaldiRecognizer(self._light_model, 16000)

        source = self.config.get("microphone_source") or _default_source()
        cmd = [
            "parec",
            "--raw",
            "--format=s16le",
            "--rate=16000",
            "--channels=1",
        ]
        if source:
            cmd.insert(1, f"--device={source}")

        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except Exception as e:
            self.on_event(EngineEvent("error", f"No se pudo iniciar audio: {e}"))
            return

        self.on_event(EngineEvent("state", self.state))
        assert self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        while not self._stop.is_set():
            if self.state == "dictation" and self._dict_rec is None and not self._use_hex():
                if self._dictation_engine == "hex" and not self._hex_checked:
                    self._ensure_hex()
                if not self._use_hex() and not self._load_dictation():
                    self.set_state("off")
                    continue
            try:
                data = os.read(fd, 4000)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                break
            if not data:
                break
            if rec_wake is not None and rec_wake.AcceptWaveform(data):
                heard = json.loads(rec_wake.Result()).get("text", "").strip()
                kind = detect_wake(heard) if heard else None
                if kind:
                    rec_wake.Reset()
                    rec_cmd.Reset()
                    self._reset_dict()
                    # En dictado, "escúchame" es texto normal: no debe activar ni bloquearse.
                    if self.state == "dictation" and kind == WAKE:
                        corrected = _latinize(apply_corrections_to_text(heard, self.corrections))
                        punctuated, has_sign = _punctuate_dictation(corrected)
                        if has_sign:
                            suffix = "" if punctuated.endswith((" ", "\n")) else " "
                            self._type_text(punctuated + suffix, backspace=True)
                        else:
                            self._type_text(corrected + " ")
                        continue
                    self._handle_wake(kind)
                    continue
                # En Apagado nadie más escucha: estas frases permiten pasar
                # directamente a dictado o control sin decir «escúchame».
                if heard and self._handle_mode_phrase(heard):
                    rec_wake.Reset()
                    rec_cmd.Reset()
                    self._reset_dict()
                    continue
            if self.state == "off":
                self._maybe_unload_dictation()
                continue
            if self.state == "command":
                if rec_cmd.AcceptWaveform(data):
                    text = json.loads(rec_cmd.Result()).get("text", "").strip()
                    if text:
                        self._handle_command(text, commands)
                self._reset_dict()
            elif self.state == "dictation":
                # En dictado el texto es texto: solo se atienden las frases de
                # modo ("modo control", "apagar control") y las correcciones
                # explícitas ("corregir ..."). Los comandos NO se ejecutan aquí:
                # para eso hay que decir "modo control" y pasar a modo comando.
                if rec_cmd.AcceptWaveform(data):
                    text = json.loads(rec_cmd.Result()).get("text", "").strip()
                    if text:
                        if self._handle_mode_phrase(text) or self._handle_correction(text):
                            # Lo hablado antes de la frase de modo se escribe primero.
                            self._flush_hex(check_sleep=False)
                            self._reset_dict()
                            continue
                if self._use_hex():
                    if self._hex_buffer is not None:
                        try:
                            segment = self._hex_buffer.feed(data)
                        except Exception as e:
                            # Un fallo de Hex nunca debe tumbar el hilo de voz.
                            self.on_event(EngineEvent("error", f"Hex al dictar: {e}"))
                            self._hex_buffer.clear()
                            segment = ""
                        if segment:
                            self._emit_dictation_text(segment)
                elif self._dict_rec is not None:
                    if self._dict_rec.AcceptWaveform(data):
                        text = json.loads(self._dict_rec.Result()).get("text", "").strip()
                        if text and self._emit_dictation_text(text):
                            continue
                # if no final dictation, ignore partials
            self._maybe_unload_dictation()

        try:
            if self._proc:
                self._proc.terminate()
        except Exception:
            pass
        self._proc = None

    def _load_dictation(self) -> bool:
        """Carga el modelo grande solo cuando hace falta dictar."""
        recognizer = self._recognizer_cls
        if recognizer is None or self._light_model is None:
            return False
        if self._heavy_path == self._light_path:
            self._dict_rec = recognizer(self._light_model, 16000)
            return True
        self.on_event(EngineEvent("info", "Cargando modelo de dictado, un momento..."))
        try:
            model = self._model_cls(self._heavy_path)
        except Exception as e:
            self.on_event(EngineEvent("error", f"No se pudo cargar el modelo de dictado: {e}"))
            return False
        self._heavy_model = model
        self._dict_rec = recognizer(model, 16000)
        # Lo que se haya dicho mientras cargaba ya no sirve: se descarta.
        self._drain_audio()
        self.on_event(EngineEvent("info", "Modelo de dictado listo"))
        if self.state != "dictation":
            self._free_dictation()
        return True

    def _free_dictation(self) -> None:
        if self._light_path == self._heavy_path:
            return
        if self._dict_rec is None and self._heavy_model is None:
            return
        self._dict_rec = None
        self._heavy_model = None
        self._unload_at = None
        gc.collect()
        # Devolver al sistema la memoria del modelo grande, no solo al allocator.
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass

    def _maybe_unload_dictation(self) -> None:
        """Libera el modelo grande tras un rato fuera del dictado."""
        if self._dict_rec is None or self._light_path == self._heavy_path:
            return
        if self.state == "dictation":
            self._unload_at = None
            return
        ahora = time.monotonic()
        if self._unload_at is None:
            espera = int(self.config.get("dictation_unload_seconds", 90) or 0)
            self._unload_at = ahora + max(0, espera)
        elif ahora >= self._unload_at:
            self._free_dictation()

    def _use_hex(self) -> bool:
        return self._dictation_engine == "hex" and self._hex_ok and self._hex_buffer is not None

    def _ensure_hex(self) -> None:
        """Comprueba (una vez) que Hex puede dictar; si no, se sigue con Vosk."""
        self._hex_checked = True
        exe = self._hex_exe
        if not hex_ready(exe):
            self._hex_ok = False
            self._hex_buffer = None
            self.on_event(
                EngineEvent(
                    "error",
                    "Hex no disponible para dictar; se usa Vosk. "
                    "Instala Hex o vuelve a poner dictation_engine en vosk.",
                )
            )
            return
        self._hex_ok = True
        self._hex_buffer = HexSegmentBuffer(
            lambda path: transcribe_wav_hex(path, exe)
        )
        self.on_event(EngineEvent("info", "Dictado con Hex listo"))

    def _emit_dictation_text(self, text: str, check_sleep: bool = True) -> bool:
        """Escribe un segmento dictado ya transcrito. True si era la orden de dormir."""
        if not text:
            return False
        self.expire_correction_if_stale()
        clave = _command_key(text)
        if self._correcting:
            _correction_log(f"voz en correccion clave={clave!r} typed={self._correcting_typed}")
            if clave == "continuar" or _is_corr_command(clave, "continuar"):
                self._send_key("Right")
                self._end_correction()
                self.on_event(EngineEvent("info", "Dictado continúa"))
                return False
            if clave == "anterior":
                self.touch_correction()
                self._send_key("Left")
                self._send_key("ctrl+shift+Right")
                return False
            if clave == "siguiente":
                self.touch_correction()
                self._send_key("Right")
                self._send_key("ctrl+shift+Right")
                return False
            if clave == "ampliar":
                self.touch_correction()
                # Extiende la selección una palabra más hacia atrás (errores de dos palabras).
                self._send_key("ctrl+shift+Left")
                wrong = _clean_word(self._read_primary_selection())
                if wrong:
                    self._correcting_wrong = wrong
                return False
            if _is_corr_command(clave, "cancelar", "anular"):
                # Salir de la corrección sin cambiar nada (equivale a ESC):
                # colapsa la selección a su derecha y desactiva el modo.
                _correction_log("voz cancelar en correccion")
                self._send_key("Right")
                self._end_correction()
                self._beep()
                self.on_event(EngineEvent("notice", "Corrección cancelada"))
                return False
            if _is_corr_command(clave, "confirmar", "aceptar"):
                # Equivale a ENTER tras escribir la palabra buena a mano:
                # aprende la corrección (o borra el fragmento si no se
                # escribió nada). Vía de confirmación sin depender del
                # agarre de teclado de la tecla ENTER.
                self.confirm_correction_manual()
                return False
            if _is_corr_command(clave, "borrar", "eliminar"):
                # Borra el fragmento aún seleccionado, sin aprender nada.
                self._send_key("BackSpace")
                wrong = self._correcting_wrong
                self._end_correction()
                self._beep()
                if wrong:
                    self.on_event(EngineEvent("notice", f"Borrada: {wrong}"))
                return False
            # Cualquier otro segmento es la palabra correcta: sustituye a la
            # selección. Pero durante una corrección NO se acepta una frase
            # entera: antes se aprendían oraciones como «palabra buena» y
            # ensuciaban el diccionario.
            tokens = [t for t in text.split() if t]
            if (
                len(tokens) > MAX_CORRECTION_WORDS
                or len(_clean_word(text)) > MAX_CORRECTION_CHARS
            ):
                self.touch_correction()
                _correction_log(f"reemplazo rechazado (frase): {text!r}")
                self.on_event(
                    EngineEvent(
                        "notice",
                        "Solo la palabra correcta (máx. 2): repítela o escríbela y pulsa ENTER",
                    )
                )
                return False
            wrong = self._correcting_wrong
            # Si la selección del ratón ya no está donde la dejamos, no
            # escribas la corrección en otro sitio.
            if self._correction_from_mouse and wrong:
                actual = _clean_word(self._read_primary_selection())
                if actual and _normalize_text(actual) != _normalize_text(wrong):
                    self._end_correction()
                    self.on_event(
                        EngineEvent(
                            "notice",
                            "La selección cambió: vuelve a marcar la palabra",
                        )
                    )
                    return False
            self._end_correction()
            corrected = _latinize(apply_corrections_to_text(text, self.corrections))
            punctuated, has_sign = _punctuate_dictation(corrected)
            self._type_text(punctuated)
            self._learn_correction(wrong, punctuated)
            return False
        if _is_correction_trigger(clave):
            wrong = self._select_last_word()
            self._begin_correction(wrong)
            self.on_event(
                EngineEvent(
                    "info",
                    "Corrección: di la palabra correcta o escribe «continuar» para seguir",
                )
            )
            return False
        if check_sleep and detect_wake(text) == SLEEP:
            # La palabra de dormir apaga; no se escribe en dictado.
            self.set_state("off")
            self.on_event(EngineEvent("sleep"))
            self._reset_dict()
            return True
        corrected = _latinize(apply_corrections_to_text(text, self.corrections))
        punctuated, has_sign = _punctuate_dictation(corrected)
        if has_sign:
            suffix = "" if punctuated.endswith((" ", "\n")) else " "
            self._type_text(punctuated + suffix, backspace=True)
        else:
            self._type_text(corrected + " ")
        return False

    def _flush_hex(self, check_sleep: bool = True) -> None:
        """Transcribe y escribe lo que quede en el buffer de Hex, si hay algo."""
        if not self._use_hex() or self._hex_buffer is None:
            return
        try:
            text = self._hex_buffer.flush()
        except Exception as e:
            self.on_event(EngineEvent("error", f"Hex no pudo transcribir el dictado: {e}"))
            return
        if text:
            self._emit_dictation_text(text, check_sleep=check_sleep)

    def _reset_dict(self) -> None:
        # Antes de resetear, lo hablado en Hex se transcribe y se escribe.
        self._flush_hex(check_sleep=False)
        self._end_correction()
        if self._hex_buffer is not None:
            self._hex_buffer.clear()
        if self._dict_rec is not None:
            self._dict_rec.Reset()

    def _drain_audio(self) -> None:
        """Vacía el audio acumulado en la tubería de parec."""
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        fd = proc.stdout.fileno()
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        try:
            while True:
                try:
                    if not os.read(fd, 65536):
                        break
                except BlockingIOError:
                    break
        finally:
            fcntl.fcntl(fd, fcntl.F_SETFL, flags)

    def _handle_mode_phrase(self, text: str) -> bool:
        mapping = {
            "modo control": "command",
            "modo comando": "command",
            "activar control": "command",
            "modo dictado": "dictation",
            "activar dictado": "dictation",
            "apagar": "off",
            "apagar control": "off",
        }
        key = _normalize_text(text)
        for phrase, state in mapping.items():
            if key == _normalize_text(phrase):
                self.set_state(state)
                return True
        return False

    def _handle_wake(self, kind: str) -> None:
        if kind == WAKE:
            # "escúchame" solo activa; si ya está activo, no cambia de modo.
            if self.state == "off":
                self.set_state("command")
                self.on_event(EngineEvent(kind))
            return
        self.set_state("off")
        self.on_event(EngineEvent(kind))

    def _handle_correction(self, text: str) -> bool:
        parsed = parse_correction(text)
        if parsed is None:
            return False
        wrong, right = parsed
        self.corrections = add_correction(wrong, right)
        self.on_event(EngineEvent("correction", f"{wrong} => {right}"))
        return True

    def _handle_command(self, text: str, commands: list[Command]) -> bool:
        if self._handle_mode_phrase(text) or self._handle_correction(text):
            return True
        target = apply_corrections(_normalize_text(text), self.corrections)
        scored = sorted(
            ((_similarity(_normalize_text(cmd.phrase), target), cmd) for cmd in commands),
            key=lambda item: item[0],
            reverse=True,
        )
        if not scored:
            return False
        score, best = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else 0.0
        threshold = 0.95 if _normalize_text(best.phrase) in STRICT_COMMAND_PHRASES else 0.78
        if score >= threshold and score - runner_up >= 0.08:
            result = run_command(best)
            if best.action == "mode" and result in {"off", "command", "dictation"}:
                self.set_state(result)
            self.on_event(EngineEvent("command", text))
            return True
        log_unknown(text)
        return False

    def _paste_shortcut(self) -> str:
        """Atajo para pegar: en terminales Ctrl+Shift+V, en el resto Ctrl+V.

        Se puede forzar con la clave ``paste_shortcut`` del config
        ("ctrl+v" o "ctrl+shift+v").
        """
        modo = str(self.config.get("paste_shortcut", "auto")).strip().lower()
        if modo in {"ctrl+v", "ctrl+shift+v"}:
            return modo
        return "ctrl+shift+v" if _is_terminal_window() else "ctrl+v"

    def _send_key(self, key: str) -> None:
        try:
            subprocess.run(["xdotool", "key", key], check=False)
        except Exception:
            pass

    def _read_primary_selection(self) -> str:
        """Lee la selección primaria de X11 ('' si no hay o si falla xclip)."""
        try:
            r = subprocess.run(
                ["xclip", "-selection", "primary", "-o"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return r.stdout or ""
        except Exception:
            return ""

    def _read_clipboard(self) -> str:
        try:
            r = subprocess.run(
                ["xclip", "-selection", "clipboard", "-o"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return r.stdout or ""
        except Exception:
            return ""

    def _write_clipboard(self, text: str) -> bool:
        try:
            subprocess.run(
                ["xclip", "-selection", "clipboard"],
                input=text.encode("utf-8"),
                check=False,
                timeout=2,
            )
            return True
        except Exception:
            return False

    def _copy_shortcut(self) -> str:
        """Atajo para copiar: en terminales Ctrl+Shift+C, en el resto Ctrl+C."""
        modo = str(self.config.get("copy_shortcut", "auto")).strip().lower()
        if modo in {"ctrl+c", "ctrl+shift+c"}:
            return modo
        return "ctrl+shift+c" if _is_terminal_window() else "ctrl+c"

    def _read_selection_via_copy(self) -> str:
        """Copia la selección actual y la lee del portapapeles.

        Sirve para leer lo que se escribió a mano: en Qt/Electron/terminales
        la selección PRIMARY no se actualiza al teclear, pero Ctrl+C /
        Ctrl+Shift+C sí copia lo seleccionado. Se guarda y restaura el
        portapapeles del usuario; una marca distingue «no copió nada» de una
        lectura válida.
        """
        previo = self._read_clipboard()
        marca = f"control-voz-{time.monotonic_ns()}"
        self._write_clipboard(marca)
        self._send_key(self._copy_shortcut())
        # Sondeo corto en vez de un único sleep fijo: en apps lentas (Qt,
        # Electron) el Ctrl+C puede tardar más de 150 ms en publicar el
        # portapapeles y antes se perdía la lectura.
        copiado = ""
        for _ in range(8):
            time.sleep(0.12)
            copiado = self._read_clipboard()
            if copiado and copiado != marca:
                break
        if previo:
            self._write_clipboard(previo)
        elif copiado == marca:
            self._write_clipboard("")
        if copiado and copiado != marca:
            return copiado
        return ""

    def _send_key_repeat(self, key: str, count: int, delay_ms: int = 6) -> None:
        """Pulsa `key` varias veces de una sola vez (xdotool --repeat)."""
        try:
            subprocess.run(
                ["xdotool", "key", "--repeat", str(max(1, int(count))),
                 "--delay", str(max(1, int(delay_ms))), key],
                check=False,
                timeout=5,
            )
        except Exception:
            pass

    @staticmethod
    def _word_from_selection(raw: str) -> str:
        """Devuelve la palabra si la selección es UNA sola; si no, ''."""
        tokens = [t for t in (raw or "").split() if t]
        if len(tokens) != 1:
            return ""
        palabra = _clean_word(tokens[0])
        return palabra if any(ch.isalnum() for ch in palabra) else ""

    def _remember_written(self, text: str, backspace: bool = False) -> None:
        """Recuerda los últimos caracteres que escribió el motor."""
        cola = self._written_tail
        if backspace and cola:
            cola = cola[:-1]
        self._written_tail = (cola + (text or ""))[-120:]

    def _tracked_last_word(self) -> tuple[str, int]:
        """(última palabra escrita, caracteres tras ella hasta el cursor).

        Con eso se selecciona la palabra con flechas (Left × tras, luego
        Shift+Left × largo), que entienden todas las aplicaciones; en cambio
        Ctrl+Shift+flechas no selecciona palabras en terminales.
        """
        cola = self._written_tail
        match = re.search(r"\w+$", cola, flags=re.UNICODE)
        if match:
            return match.group(0), 0
        match = re.search(r"(\w+)([^\w]*)$", cola, flags=re.UNICODE)
        if not match:
            return "", 0
        return match.group(1), len(match.group(2))

    def _read_typed_word(self) -> str:
        """Lee por portapapeles la última palabra escrita antes del cursor.

        Selecciona hacia atrás un tramo acotado con Shift+Left y copia con
        Ctrl+C / Ctrl+Shift+C, restaurando el portapapeles. Devuelve '' si la
        aplicación no deja seleccionar/copiar por teclado (p. ej. algunas
        terminales), en cuyo caso no se aprende nada en vez de aprender basura.
        """
        self._send_key_repeat("shift+Left", 32, delay_ms=4)
        time.sleep(0.12)
        copiado = self._read_selection_via_copy()
        fuente = "portapapeles"
        if not copiado:
            # Respaldo: en apps GTK/Qt la selección con Shift+Left sí se
            # publica como PRIMARY aunque Ctrl+C no llegue a copiar.
            copiado = self._read_primary_selection()
            fuente = "PRIMARY"
        self._send_key("Right")  # colapsa la selección, cursor al final
        tokens = [t for t in copiado.split() if t]
        if not tokens:
            _correction_log(
                "confirm tecleada sin lectura "
                "(la app no deja seleccionar/copiar por teclado)"
            )
            return ""
        palabra = _clean_word(tokens[-1])
        _correction_log(
            f"confirm tecleada lectura={palabra!r} "
            f"({fuente}, copiado={copiado[-40:]!r})"
        )
        if palabra and any(ch.isalnum() for ch in palabra):
            return palabra
        return ""

    def _select_last_word(self) -> str:
        """Selecciona la última palabra escrita y devuelve lo seleccionado.

        Primero usa lo que el propio motor recuerda haber escrito (flechas:
        funciona también en terminales). Si no hay seguimiento (texto previo
        al arranque), cae al método clásico Ctrl+Shift+Left.
        """
        word, after = self._tracked_last_word()
        if word:
            if after:
                self._send_key_repeat("Left", after)
            self._send_key_repeat("shift+Left", len(word))
            time.sleep(0.12)
            seleccion = _clean_word(self._read_primary_selection())
            if seleccion and any(ch.isalnum() for ch in seleccion):
                return seleccion
            # La app no publica PRIMARY (terminales/Qt): nos fiamos de lo
            # que acabamos de escribir nosotros.
            _correction_log(f"select_last_word sin PRIMARY: uso seguimiento {word!r}")
            return word
        seleccion = ""
        for _ in range(3):
            self._send_key("ctrl+shift+Left")
            time.sleep(0.08)
            seleccion = self._read_primary_selection()
            if any(ch.isalnum() for ch in seleccion):
                break
        return seleccion

    def _begin_correction(self, wrong: str = "", from_mouse: bool = False) -> None:
        """Entra en modo corrección recordando la palabra mala seleccionada.

        Con el selector manual activo, agarra ENTER/ESC para que confirmen o
        cancelen sin llegar a la aplicación (ENTER no escribe salto de línea).
        """
        self._correcting = True
        self._correcting_wrong = _clean_word(wrong)
        self._correcting_since = time.monotonic()
        self._correcting_typed = False
        self._typed_buffer = ""
        self._correction_from_mouse = bool(from_mouse)
        _correction_log(
            f"begin wrong={self._correcting_wrong!r} raton={self._correction_from_mouse}"
        )
        self._correction_key_grab(True)

    def _end_correction(self) -> None:
        self._correcting = False
        self._correcting_wrong = ""
        self._correcting_since = 0.0
        self._correcting_typed = False
        self._typed_buffer = ""
        self._correction_from_mouse = False
        try:
            self._correction_key_grab(False)
        except Exception:
            pass

    def touch_correction(self, typed: bool = False, typed_text: str | None = None) -> None:
        """Renueva el plazo de la corrección en curso (hay actividad).

        `typed=True` cuando se pulsaron teclas de escritura: la confirmación
        lo usa para no confundir «reemplazo escrito» con «sin tocar nada».
        `typed_text` es el texto completo capturado por el selector X11; se
        prefiere a leer la selección de la app (terminales/TUI no la publican).
        """
        if self._correcting:
            self._correcting_since = time.monotonic()
            if typed_text is not None:
                self._typed_buffer = typed_text
            if typed and not self._correcting_typed:
                self._correcting_typed = True
                _correction_log("typed=True (tecleo detectado)")

    def expire_correction_if_stale(self) -> bool:
        """Cancela una corrección olvidada (sin usar durante 45 s).

        La llama el dictado al llegar un segmento y el selector manual en
        cada vuelta de su bucle (para soltar ENTER/ESC a tiempo). Al expirar
        se colapsa la selección (Right) para que el siguiente dictado sea
        texto normal y no caiga dentro de una corrección vieja. True si
        expiró algo.
        """
        if not self._correcting or not self._correcting_since:
            return False
        if time.monotonic() - self._correcting_since < CORRECTION_TIMEOUT_SECONDS:
            return False
        _correction_log("expire: correccion sin usar caducada")
        self._send_key("Right")
        self._end_correction()
        self.on_event(EngineEvent("notice", "Corrección cancelada (quedó sin usar)"))
        return True

    def _beep(self) -> None:
        """Pitido corto de confirmación (selección/aprendizaje/borrado).

        El resaltado puede no verse en campos pequeños; el sonido sí se oye.
        Se genera el tono en el momento (sin depender de archivos de sonido
        del sistema, que pueden no estar) y se manda a `paplay` por stdin.
        Si `paplay` no está, no pasa nada (falla en silencio).
        """
        try:
            import math
            import struct

            rate = 8000
            frames = int(rate * 0.12)
            pcm = b"".join(
                struct.pack("<h", int(6000 * math.sin(2 * math.pi * 880 * i / rate)))
                for i in range(frames)
            )
            subprocess.Popen(
                ["paplay", "--raw", "--format=s16le", f"--rate={rate}"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).communicate(input=pcm, timeout=2)
        except Exception:
            pass

    def _learn_correction(self, wrong: str, right: str) -> None:
        """Guarda mala => buena en correcciones.txt (se aplica al dictar)."""
        wrong = _clean_word(wrong)
        right = _clean_word(right)
        if not wrong or not right:
            return
        # Nunca aprender una frase como «palabra buena»: en vivo se colaron
        # oraciones enteras («cadenlive => Un último intento...») porque
        # cualquier segmento dictado valía como reemplazo.
        if (
            len(wrong.split()) > 4
            or len(right.split()) > MAX_CORRECTION_WORDS
            or len(wrong) > MAX_CORRECTION_CHARS
            or len(right) > MAX_CORRECTION_CHARS
        ):
            _correction_log(f"learn rechazado (frase): {wrong!r} -> {right!r}")
            self.on_event(
                EngineEvent(
                    "notice",
                    "No se aprendió: la corrección debe ser una palabra (o dos)",
                )
            )
            return
        if _normalize_text(wrong) == _normalize_text(right):
            _correction_log(f"learn omitido (iguales): {wrong!r} -> {right!r}")
            return
        _correction_log(f"learn {wrong!r} -> {right!r}")
        self.corrections = add_correction(wrong, right)
        self._beep()
        self.on_event(EngineEvent("notice", f"Aprendido: {wrong} → {right}"))

    def manual_word_at(self, x: int, y: int) -> None:
        """Super+Alt+clic: deja una palabra seleccionada «en bloque» para editarla.

        El clic físico ya ocurrió; aquí se completa con un doble clic
        sintético para que la aplicación seleccione la palabra. Se espera más
        que el umbral de doble clic del sistema (400 ms) para que el clic
        físico y el primer clic sintético no se unan en un TRIPLE clic (que
        seleccionaba la línea o el párrafo entero). Solo se acepta una
        palabra: si la app selecciona varias o nada, se reintenta una vez y,
        si sigue igual, se avisa sin entrar en corrección. No se envían
        Ctrl+Shift+flechas: en terminales no seleccionan palabras y dejaban
        fragmentos («com», «denli»).
        """
        try:
            subprocess.run(
                ["xdotool", "keyup", "Control_L", "Control_R",
                 "Alt_L", "Alt_R", "Super_L", "Super_R"],
                check=False,
                timeout=5,
            )
        except Exception:
            pass
        # Deja vencer la ventana de doble clic del clic físico.
        time.sleep(DOUBLE_CLICK_WAIT_SECONDS)
        palabra = ""
        seleccion = ""
        for intento in range(2):
            try:
                subprocess.run(
                    ["xdotool", "mousemove", str(int(x)), str(int(y)),
                     "click", "--repeat", "2", "--delay", "60", "1"],
                    check=False,
                    timeout=5,
                )
            except Exception:
                pass
            time.sleep(0.28)
            seleccion = self._read_primary_selection()
            palabra = self._word_from_selection(seleccion)
            _correction_log(
                f"manual_word_at({x},{y}) intento={intento + 1} "
                f"seleccion={seleccion!r} palabra={palabra!r}"
            )
            if palabra:
                break
            # Limpia una selección rancia (línea entera o varias palabras)
            # antes de reintentar el doble clic.
            self._send_key("Right")
            time.sleep(0.15)
        if palabra:
            self._begin_correction(palabra, from_mouse=True)
            self._beep()
            self.on_event(
                EngineEvent(
                    "notice",
                    f"«{palabra}» seleccionada: di la correcta o escríbela y pulsa ENTER",
                )
            )
        else:
            self.on_event(
                EngineEvent(
                    "notice",
                    f"{self._manual_gesture_label}: no se seleccionó una sola palabra",
                )
            )

    def confirm_correction_manual(self) -> None:
        """ENTER durante una corrección (lo llama el selector manual).

        - Sin escribir nada: si la selección sigue siendo la palabra mala, se
          borra ese fragmento; si cambió o desapareció, solo se colapsa la
          selección (nunca se borra a ciegas).
        - Si se escribió: ENTER NUNCA borra. Se usa el texto capturado por el
          selector X11 mientras se tecleaba; solo si no capturó nada se lee
          la selección por portapapeles (Ctrl+C / Ctrl+Shift+C). Si es
          válida, se aprende.
        ENTER nunca llega a la aplicación: no deja un salto de línea.
        """
        if not self._correcting:
            return
        wrong = self._correcting_wrong
        typed = self._correcting_typed
        seleccion = self._read_primary_selection()
        _correction_log(
            f"confirm wrong={wrong!r} typed={typed} seleccion={seleccion!r}"
        )
        if not typed:
            if (
                wrong
                and _normalize_text(_clean_word(seleccion)) == _normalize_text(wrong)
            ):
                _correction_log("confirm -> rama BORRAR (BackSpace)")
                self._send_key("BackSpace")
                self._end_correction()
                self._beep()
                self.on_event(EngineEvent("notice", f"Borrada: {wrong}"))
                return
            _correction_log("confirm -> sin tecleo y selección distinta: cerrar")
            self._send_key("Right")
            self._end_correction()
            self.on_event(EngineEvent("notice", "Corrección cerrada sin cambios"))
            return
        # Hubo tecleo: usar la palabra escrita y no borrar nunca. Se prefiere
        # lo capturado por el selector X11: funciona también en terminales y
        # TUI, donde la selección por teclado no se puede copiar.
        escrita = _clean_word(self._typed_buffer)
        if escrita:
            _correction_log(f"confirm tecleada (capturada)={escrita!r}")
        else:
            escrita = self._read_typed_word()
        self._end_correction()
        if escrita:
            self._learn_correction(wrong, escrita)
        else:
            self.on_event(
                EngineEvent(
                    "notice",
                    "No pude leer la palabra escrita; no se aprendió nada",
                )
            )

    def cancel_correction_manual(self) -> None:
        """ESC durante una corrección: sale sin cambiar lo seleccionado."""
        if not self._correcting:
            return
        _correction_log("cancel (ESC) en correccion")
        self._send_key("Right")
        self._end_correction()
        self._beep()
        self.on_event(EngineEvent("notice", "Corrección cancelada"))

    def _type_text(self, text: str, backspace: bool = False) -> None:
        self._remember_written(text, backspace)
        try:
            if backspace:
                subprocess.run(["xdotool", "key", "BackSpace"], check=False)
            try:
                subprocess.run(
                    ["xclip", "-selection", "clipboard"],
                    input=text.encode("utf-8"),
                    check=False,
                )
                subprocess.Popen(
                    ["xdotool", "key", "--clearmodifiers", self._paste_shortcut()]
                )
            except FileNotFoundError:
                subprocess.Popen(["xdotool", "type", "--clearmodifiers", "--delay", "1", text])
            self.on_event(EngineEvent("dictation", text.strip()))
        except Exception:
            pass


def _default_source() -> str:
    try:
        return subprocess.check_output(["pactl", "get-default-source"], text=True).strip()
    except Exception:
        return ""
