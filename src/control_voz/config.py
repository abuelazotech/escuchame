from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

APP_ID = "control-voz"
APP_NAME = "Escúchame"
DEFAULT_HOTKEY = "<Super><Alt>v"
PACKAGED_MODEL = "/usr/share/control-voz/modelos/vosk-model-small-es-0.42"
USER_MODEL = str(Path.home() / ".local/share/control-voz/modelos/vosk-model-small-es-0.42")


def default_model_path() -> str:
    """Prefiere el modelo incluido en el .deb; si no, el del usuario."""
    if os.path.isdir(PACKAGED_MODEL):
        return PACKAGED_MODEL
    return USER_MODEL


DEFAULT_MODEL = default_model_path()

DEFAULT_CONFIG: dict[str, Any] = {
    "model_path": DEFAULT_MODEL,
    # Modelo pequeño para wake word y comandos: se mantiene cargado siempre.
    # El de dictado (model_path) se carga solo al dictar y se libera después.
    "light_model_path": DEFAULT_MODEL,
    "dictation_unload_seconds": 90,
    # Motor de dictado: "vosk" (por defecto) o "hex" (backend Hex/Parakeet,
    # requiere el paquete hex instalado; si no está disponible se usa Vosk).
    "dictation_engine": "vosk",
    "hex_path": "",  # vacío = buscar "hex" en el PATH (o /usr/bin/hex)
    "hotkey": DEFAULT_HOTKEY,
    "state": "off",  # off | command | dictation
    "start_off": True,
    "wake_word_enabled": True,
    # Combinación+clic izquierdo selecciona la palabra bajo el puntero para
    # corregirla a mano (solo X11; en Wayland el selector se desactiva solo).
    # "super+alt" por defecto: libre en Cinnamon (Alt solo lo usa el gestor de
    # ventanas para mover ventanas, y Super solo abriría el menú de Cinnamon
    # al soltar). Otras opciones: "alt", "ctrl+alt", "super".
    "manual_word_select": True,
    "manual_word_select_modifier": "super+alt",
    # Icono en la bandeja del panel. Apágalo si otro indicador (p. ej. el
    # applet de modos) ya muestra el estado: el motor sigue funcionando igual.
    "show_tray_icon": True,
    "autostart": False,
    "show_notifications": True,
    "microphone_source": "",
    "paste_shortcut": "auto",  # auto | ctrl+v | ctrl+shift+v
    "dictionary": [
        "linux mint",
        "control por voz",
        "abrir terminal",
        "cerrar ventana",
    ],
    "commands": [
        {"phrase": "abrir terminal", "action": "run", "value": "gnome-terminal", "enabled": True},
        {"phrase": "cerrar terminal", "action": "close_class", "value": "gnome-terminal", "enabled": True},
        {"phrase": "abrir navegador", "action": "run", "value": "xdg-open https://", "enabled": True},
        {"phrase": "cerrar ventana", "action": "key", "value": "alt+F4", "enabled": True},
        {"phrase": "minimizar ventana", "action": "key", "value": "super+Down", "enabled": True},
        {"phrase": "maximizar ventana", "action": "key", "value": "super+Up", "enabled": True},
        {"phrase": "siguiente ventana", "action": "key", "value": "alt+Tab", "enabled": True},
        {"phrase": "modo dictado", "action": "mode", "value": "dictation", "enabled": True},
        {"phrase": "modo control", "action": "mode", "value": "command", "enabled": True},
        {"phrase": "apagar control", "action": "mode", "value": "off", "enabled": True},
    ],
}


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(base) / APP_ID


def config_path() -> Path:
    return config_dir() / "config.json"


def ensure_config() -> dict[str, Any]:
    path = config_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            merged = dict(DEFAULT_CONFIG)
            merged.update(data if isinstance(data, dict) else {})
            merged["commands"] = _normalize_commands(merged.get("commands", []))
            merged["dictionary"] = _normalize_dictionary(merged.get("dictionary", []))
            return merged
        except Exception:
            pass
    cfg = dict(DEFAULT_CONFIG)
    save_config(cfg)
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _normalize_commands(commands: Any) -> list[dict[str, Any]]:
    result = []
    if not isinstance(commands, list):
        return list(DEFAULT_CONFIG["commands"])
    for item in commands:
        if not isinstance(item, dict):
            continue
        phrase = str(item.get("phrase", "")).strip()
        action = str(item.get("action", "run")).strip()
        value = str(item.get("value", "")).strip()
        enabled = bool(item.get("enabled", True))
        if not phrase or not value:
            continue
        if action not in {"run", "key", "close_class", "mode"}:
            continue
        result.append({"phrase": phrase, "action": action, "value": value, "enabled": enabled})
    return result or list(DEFAULT_CONFIG["commands"])


def _normalize_dictionary(words: Any) -> list[str]:
    if not isinstance(words, list):
        return list(DEFAULT_CONFIG["dictionary"])
    out = []
    seen = set()
    for w in words:
        word = str(w).strip()
        key = word.lower()
        if not word or key in seen:
            continue
        seen.add(key)
        out.append(word)
    return out or list(DEFAULT_CONFIG["dictionary"])
