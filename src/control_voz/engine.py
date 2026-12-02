from __future__ import annotations

import json
import queue
import re
import subprocess
import threading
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

    def set_state(self, state: str) -> None:
        if state not in {"off", "command", "dictation"}:
            return
        self.state = state
        self.on_event(EngineEvent("state", state))

    def _run(self) -> None:
        try:
            from vosk import KaldiRecognizer, Model, SetLogLevel  # type: ignore
        except Exception as e:
            self.on_event(EngineEvent("error", f"Vosk no disponible: {e}"))
            return

        model_path = self.config.get("model_path", "")
        try:
            SetLogLevel(-1)
            model = Model(model_path)
        except Exception as e:
            self.on_event(EngineEvent("error", f"No se pudo cargar el modelo Vosk. Configura la ruta en Configuración. Detalle: {e}"))
            return

        commands = [Command(**c) for c in self.config.get("commands", []) if c.get("enabled", True)]
        phrases = [c.phrase for c in commands]
        phrases.extend(["modo comando", "modo dictado", "apagar control", "activar control", "activar dictado"])
        phrases.extend(self.config.get("dictionary", []))
        phrases = sorted({p for p in phrases if p})

        grammar = json.dumps(phrases, ensure_ascii=False)
        rec_cmd = KaldiRecognizer(model, 16000, grammar)
        rec_dict = KaldiRecognizer(model, 16000)
        rec_wake = KaldiRecognizer(model, 16000) if self.wake_word_enabled else None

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
        while not self._stop.is_set():
            data = self._proc.stdout.read(4000)
            if not data:
                break
            if rec_wake is not None and rec_wake.AcceptWaveform(data):
                heard = json.loads(rec_wake.Result()).get("text", "").strip()
                kind = detect_wake(heard) if heard else None
                if kind:
                    rec_wake.Reset()
                    rec_cmd.Reset()
                    rec_dict.Reset()
                    self._handle_wake(kind)
                    continue
            if self.state == "off":
                continue
            if self.state == "command":
                if rec_cmd.AcceptWaveform(data):
                    text = json.loads(rec_cmd.Result()).get("text", "").strip()
                    if text:
                        self._handle_command(text, commands)
                rec_dict.Reset()
            elif self.state == "dictation":
                # control phrases still recognized
                if rec_cmd.AcceptWaveform(data):
                    text = json.loads(rec_cmd.Result()).get("text", "").strip()
                    if text and self._handle_mode_phrase(text):
                        rec_dict.Reset()
                        continue
                    if text and self._handle_command(text, commands):
                        rec_dict.Reset()
                        continue
                if rec_dict.AcceptWaveform(data):
                    text = json.loads(rec_dict.Result()).get("text", "").strip()
                    if text and detect_wake(text):
                        # El reconocedor de dictado puede finalizar la misma
                        # palabra antes que el de wake word; no la escribimos.
                        rec_dict.Reset()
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

        try:
            if self._proc:
                self._proc.terminate()
        except Exception:
            pass
        self._proc = None

    def _handle_mode_phrase(self, text: str) -> bool:
        mapping = {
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
        self.set_state("command" if kind == WAKE else "off")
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
        if score >= 0.78 and score - runner_up >= 0.08:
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
