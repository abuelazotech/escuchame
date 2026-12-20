from __future__ import annotations

import argparse
import fcntl
import os
import signal
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # type: ignore

try:
    from .ui import ControlVozApp
except ImportError:  # ejecución directa
    from control_voz.ui import ControlVozApp


_LOCK_HANDLE = None


def _acquire_single_instance() -> bool:
    global _LOCK_HANDLE
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    path = Path(runtime) / "control-voz.lock"
    # "a+" no trunca el archivo: una segunda instancia que pierde el bloqueo
    # no debe borrar el PID de la instancia en marcha (lo lee el applet).
    handle = path.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    handle.seek(0)
    handle.truncate(0)
    handle.write(str(os.getpid()))
    handle.flush()
    os.fsync(handle.fileno())
    _LOCK_HANDLE = handle
    return True


def main():
    parser = argparse.ArgumentParser(description="Escúchame: control por voz para Linux Mint Cinnamon")
    parser.add_argument("--version", action="store_true", help="Mostrar versión")
    args = parser.parse_args()
    if args.version:
        from . import __version__
        print(f"control-voz {__version__}")
        return 0

    if not _acquire_single_instance():
        print("Escúchame ya está en ejecución.")
        return 0

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = ControlVozApp()
    # Otros programas (p. ej. el applet del panel) pueden pedir la ventana de
    # configuración con SIGUSR1 en vez de lanzar una segunda instancia.
    signal.signal(signal.SIGUSR1, lambda *_: GLib.idle_add(app.open_settings))
    # SIGUSR2 cicla el modo (apagado -> control -> dictado), como la tecla rápida.
    signal.signal(signal.SIGUSR2, lambda *_: GLib.idle_add(app.toggle_state))
    try:
        Gtk.main()
    except KeyboardInterrupt:
        app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
