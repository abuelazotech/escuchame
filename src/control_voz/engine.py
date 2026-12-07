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
from .wake import SLEEP, WAKE, detect_wake


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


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

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self.corrections = load_corrections()
            self.wake_word_enabled = bool(self.config.get("wake_word_enabled", True))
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
        phrases.extend(["modo control", "modo comando", "modo dictado", "apagar control", "activar control", "activar dictado"])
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
            if self.state == "dictation" and self._dict_rec is None:
                if not self._load_dictation():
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
                        corrected = apply_corrections_to_text(heard, self.corrections)
                        punctuated, has_sign = _punctuate_dictation(corrected)
                        if has_sign:
                            suffix = "" if punctuated.endswith((" ", "\n")) else " "
                            self._type_text(punctuated + suffix, backspace=True)
                        else:
                            self._type_text(corrected + " ")
                        continue
                    self._handle_wake(kind)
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
                if self._dict_rec is None:
                    continue
                # En dictado el texto es texto: solo se atienden las frases de
                # modo ("modo control", "apagar control") y las correcciones
                # explícitas ("corregir ..."). Los comandos NO se ejecutan aquí:
                # para eso hay que decir "modo control" y pasar a modo comando.
                if rec_cmd.AcceptWaveform(data):
                    text = json.loads(rec_cmd.Result()).get("text", "").strip()
                    if text:
                        if self._handle_mode_phrase(text) or self._handle_correction(text):
                            self._reset_dict()
                            continue
                if self._dict_rec.AcceptWaveform(data):
                    text = json.loads(self._dict_rec.Result()).get("text", "").strip()
                    if text and detect_wake(text) == SLEEP:
                        # "ensordece" apaga; no se escribe en dictado.
                        self.set_state("off")
                        self.on_event(EngineEvent("sleep"))
                        self._reset_dict()
                        continue
                    if text:
                        corrected = apply_corrections_to_text(text, self.corrections)
                        punctuated, has_sign = _punctuate_dictation(corrected)
                        if has_sign:
                            suffix = "" if punctuated.endswith((" ", "\n")) else " "
                            self._type_text(punctuated + suffix, backspace=True)
                        else:
                            self._type_text(corrected + " ")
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

    def _reset_dict(self) -> None:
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

    def _type_text(self, text: str, backspace: bool = False) -> None:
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
