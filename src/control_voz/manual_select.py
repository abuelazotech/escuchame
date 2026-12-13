from __future__ import annotations

import ctypes
import os
import threading
import time
import unicodedata
from typing import Callable

# Valores del protocolo X11 (estables desde X11R6): máscaras de estado del
# puntero que devuelve XQueryPointer y teclado agarrado con XGrabKey.
CONTROL_MASK = 0x04  # Ctrl
MOD1_MASK = 0x08  # Alt
MOD4_MASK = 0x40  # Super
BUTTON1_MASK = 0x0100  # Botón izquierdo
KEY_PRESS = 2  # Tipo de evento X KeyPress
XK_RETURN = 0xFF0D
XK_ESCAPE = 0xFF1B
ANY_MODIFIER = 0x8000
# OJO: GrabModeSync=0 y GrabModeAsync=1. Con Sync, el servidor CONGELA el
# teclado al activarse el agarre hasta que el cliente agarra o suelta: fue la
# causa de un bloqueo real de teclado (2026-12-12). Siempre Async aquí.
GRAB_SYNC = 0
GRAB_ASYNC = 1

# Combinaciones de teclado+clic para seleccionar la palabra a mano:
# nombre de config -> (máscara exigida en el puntero, etiqueta para el usuario).
# Super+Alt por defecto: Cinnamon no lo usa ni para mover ventanas ni para
# otra cosa, así que el clic llega limpio a la aplicación.
MODIFIER_COMBOS = {
    "alt": (MOD1_MASK, "Alt+clic"),
    "ctrl+alt": (CONTROL_MASK | MOD1_MASK, "Ctrl+Alt+clic"),
    "super": (MOD4_MASK, "Super+clic"),
    "super+alt": (MOD1_MASK | MOD4_MASK, "Super+Alt+clic"),
}


class AltClickDetector:
    """Detecta la combinación+clic: aviso al soltar todo, no al pulsar.

    Se alimenta con el estado del puntero (mask, x, y) de XQueryPointer.
    `feed` recuerda el flanco de subida con la combinación mantenida;
    `poll_release` devuelve las coordenadas cuando botón **y** teclas se
    han soltado (o tras 1,5 s si las teclas siguen mantenidas). La máscara
    exigida es configurable (por defecto Super+Alt, libre en Cinnamon); la
    clase histórica se llama AltClick por ser el primer gesto usado.

    Al soltar a propósito: con Alt solo, Cinnamon agarra el clic para mover
    la ventana y un clic sintético mientras ese agarre dura nunca llega a la
    aplicación. Y un doble clic sintético con **Ctrl todavía pulsado** lo
    interpreta distinto la ventana del chat de OpenCode (Electron trata
    Ctrl+clic como extender selección, no como doble clic de palabra), así
    que se espera también a soltar Super+Alt: el doble clic llega limpio.
    Si hubo arrastre (mover ventana), no hay selección.
    """

    TOLERANCE_PX = 12
    # Si las teclas siguen mantenidas tras soltar el botón, se espera hasta
    # este plazo antes de disparar igualmente (el motor además suelta los
    # modificadores con xdotool antes del clic sintético): un clic sintético
    # con Ctrl aún activo no selecciona palabra en Qt/Electron.
    MODIFIER_WAIT_SECONDS = 5.0

    def __init__(self, required_mask: int = MOD4_MASK | MOD1_MASK) -> None:
        self._required_mask = required_mask
        self._prev_mask = 0
        self._pending: tuple[int, int] | None = None
        self._ready: tuple[int, int] | None = None
        self._ready_since = 0.0

    def feed(self, mask: int, x: int, y: int) -> tuple[int, int] | None:
        was_down = bool(self._prev_mask & BUTTON1_MASK)
        self._prev_mask = mask
        is_down = bool(mask & BUTTON1_MASK)
        if is_down and not was_down and (mask & self._required_mask) == self._required_mask:
            self._pending = (int(x), int(y))
            return self._pending
        return None

    def poll_release(
        self, mask: int, x: int, y: int, now: float | None = None
    ) -> tuple[int, int] | None:
        """Coordenadas a seleccionar al soltar botón y teclas (o None)."""
        if self._pending is not None and not (mask & BUTTON1_MASK):
            px, py = self._pending
            self._pending = None
            if abs(int(x) - px) <= self.TOLERANCE_PX and abs(int(y) - py) <= self.TOLERANCE_PX:
                self._ready = (px, py)
                self._ready_since = time.monotonic() if now is None else now
        if self._ready is None:
            return None
        if not (mask & self._required_mask):
            hit, self._ready = self._ready, None
            return hit
        ahora = time.monotonic() if now is None else now
        if ahora - self._ready_since >= self.MODIFIER_WAIT_SECONDS:
            hit, self._ready = self._ready, None
            return hit
        return None

    def reset(self) -> None:
        self._prev_mask = 0
        self._pending = None
        self._ready = None


# Keycodes X11 que NO cuentan como «escribir»: modificadores, teclas de
# comando (ENTER=36, ESC=9), navegación, borrado, tabulación y funciones.
# Es importante que las flechas y BackSpace queden fuera: moverse por el
# texto o borrar no es «escribir la palabra buena», y antes marcaban la
# corrección como tecleada (provocaba que ENTER borrara lo recién escrito).
_NON_TYPING_KEYCODES = frozenset({
    # modificadores y bloqueo
    37, 50, 62, 64, 66, 77, 105, 133, 134,
    # ENTER, KP_ENTER, ESC, TAB, BackSpace
    9, 36, 108, 22, 23,
    # flechas, Inicio/Fin, RePág/AvPág, Insert, Supr
    110, 111, 112, 113, 114, 115, 116, 117, 118, 119,
    # función, ImprPant, Pausa, Menú, BloqDespl
    67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 95, 96, 107, 127, 135, 78,
})


def _picker_log(msg: str) -> None:
    """Mismo diario que el motor (correccion-debug.log), solo con env activada."""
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


def newly_typed(prev_keys: bytes, cur_keys: bytes) -> bool:
    """True si aparece pulsada alguna tecla de escritura nueva (keymap X11).

    Formato XQueryKeymap: 32 bytes, bit `keycode % 8` del byte `keycode // 8`.
    """
    for keycode in range(256):
        byte = keycode // 8
        bit = 1 << (keycode % 8)
        if byte >= len(cur_keys):
            break
        now_down = cur_keys[byte] & bit
        was_down = prev_keys[byte] & bit if byte < len(prev_keys) else 0
        if now_down and not was_down and keycode not in _NON_TYPING_KEYCODES:
            return True
    return False


# Teclas muertas del teclado español: X11 las entrega como keysyms propios y
# el carácter real sale de combinarlas con la vocal siguiente (´ + a = á).
_DEAD_KEYSYMS = {
    0xFE50: "\u0300",  # dead_grave
    0xFE51: "\u0301",  # dead_acute
    0xFE52: "\u0302",  # dead_circumflex
    0xFE53: "\u0303",  # dead_tilde
    0xFE54: "\u0308",  # dead_diaeresis
}
_CTRL_KEYCODES = (37, 105)
_ALT_KEYCODE = 64
_SUPER_KEYCODES = (133, 134)
_SHIFT_KEYCODES = (50, 62)
_ALTGR_KEYCODE = 108
_BACKSPACE_KEYCODE = 22


def keysym_char(keysym: int) -> str:
    """Carácter que escribe un keysym X11 ('' si no es texto imprimible)."""
    if not keysym:
        return ""
    # ASCII imprimible y Latin-1 (letras acentuadas incluidas).
    if 0x20 <= keysym <= 0x7E or 0xA0 <= keysym <= 0xFF:
        return chr(keysym)
    # Keysyms Unicode: 0x01000000 + punto de código.
    if keysym >= 0x01000000:
        code = keysym & 0x1FFFFF
        if code >= 0x20 and code != 0x7F:
            return chr(code)
    # Teclado numérico (KP_0..KP_9).
    if 0xFFB0 <= keysym <= 0xFFB9:
        return str(keysym - 0xFFB0)
    return ""


class TypedTextBuffer:
    """Acumula el texto tecleado durante una corrección leyendo X11.

    El selector ya sondea XQueryKeymap cada 15 ms; con los keycodes nuevos y
    XkbKeycodeToKeysym se reconstruye lo escrito sin pedirle nada a la
    aplicación. Es lo único fiable en terminales/TUI (Wave, OpenCode): allí
    Shift+Left no crea una selección que se pueda copiar y ENTER terminaba
    avisando «no pude leer la palabra escrita».
    """

    def __init__(self) -> None:
        self.text = ""
        self._down: frozenset[int] = frozenset()
        self._dead = ""

    def reset(self) -> None:
        self.text = ""
        self._down = frozenset()
        self._dead = ""

    def feed(self, down: set[int], keysym_for: Callable[[int, int], int]) -> bool:
        """Procesa el estado del teclado. True si cambió el texto.

        `keysym_for(keycode, nivel)` devuelve el keysym X11 del keycode en el
        nivel 0/1/2 (normal/Shift/AltGr).
        """
        changed = False
        for keycode in sorted(set(down) - set(self._down)):
            if self._press(keycode, down, keysym_for):
                changed = True
        self._down = frozenset(down)
        return changed

    def _press(
        self, keycode: int, down: set[int], keysym_for: Callable[[int, int], int]
    ) -> bool:
        if keycode == _BACKSPACE_KEYCODE:
            self._dead = ""  # borrar también cancela una tecla muerta pendiente
            if self.text:
                self.text = self.text[:-1]
                return True
            return False
        if keycode in _NON_TYPING_KEYCODES:
            return False
        # Con Ctrl, Alt o Super las letras son atajos, no texto (p. ej. un
        # pegado con Ctrl+V no debe añadir una «v»).
        if any(kc in down for kc in _CTRL_KEYCODES + _SUPER_KEYCODES + (_ALT_KEYCODE,)):
            return False
        shifted = any(kc in down for kc in _SHIFT_KEYCODES)
        if _ALTGR_KEYCODE in down:
            level = 3 if shifted else 2
        elif shifted:
            level = 1
        else:
            level = 0
        keysym = int(keysym_for(keycode, level) or 0)
        dead = _DEAD_KEYSYMS.get(keysym)
        if dead:
            self._dead = dead
            return False
        char = keysym_char(keysym)
        if not char:
            return False
        if self._dead:
            # La marca va DESPUÉS de la letra para que NFC componga (´+a=á).
            char = unicodedata.normalize("NFC", char + self._dead)
            self._dead = ""
        self.text += char
        return True


class _XKeyEvent(ctypes.Structure):
    # Campos iniciales de XKeyEvent (Xlib): suficientes para type y keycode.
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class _XEvent(ctypes.Union):
    # XNextEvent escribe la unión XEvent completa (192 bytes en 64 bits).
    # Usar solo _XKeyEvent (96 bytes) desbordaría el búfer y corrompería
    # memoria del proceso — con la unión el tamaño es el correcto.
    _fields_ = [("key", _XKeyEvent), ("pad", ctypes.c_char * 192)]


# Xlib, por defecto, imprime el error y TERMINA el proceso ante un
# BadAccess/BadValue. XGrabKey puede fallar si otra aplicación ya tiene
# agarrada ENTER (BadAccess): sin esto, una corrección podía tumbar
# Escúchame entero. El manejador debe seguir vivo en memoria durante toda
# la sesión, por eso se guarda en una constante de módulo.
_X_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _ignore_x_error(_display, _event):
    return 0


_X_ERROR_HANDLER_CB = _X_ERROR_HANDLER(_ignore_x_error)


class ManualWordPicker(threading.Thread):
    """Vigila la combinación+clic y, durante una corrección, agarra ENTER/ESC.

    Solo X11 y sin librerías nuevas: usa libX11 por ctypes. No roba los clics
    a las aplicaciones (consulta el estado del puntero cada pocos ms). Por
    defecto exige Super+Alt+clic (libre en Cinnamon); con Alt solo también
    funciona esperando a la soltura, como explica AltClickDetector.
    Mientras hay corrección en marcha agarra ENTER y ESC con XGrabKey en
    modo Async (nunca Sync: congelaría el teclado): esas teclas llegan aquí
    (confirmar/cancelar) y no a la aplicación, por lo que ENTER no escribe
    un salto de línea en el texto.
    """

    def __init__(
        self,
        on_alt_click: Callable[[int, int], None],
        on_confirm: Callable[[], None],
        on_cancel: Callable[[], None],
        poll_seconds: float = 0.015,
        modifier: str = "super+alt",
        on_tick: Callable[[], None] | None = None,
        on_activity: Callable[[bool, str], None] | None = None,
    ) -> None:
        # OJO: pasar target=self._run. Sin él, Thread.run() no hace nada y
        # el hilo muere al instante en silencio (bug real del 2026-12-12:
        # el selector nunca llegó a vivir en la sesión de Angelino).
        super().__init__(name="manual-word-picker", daemon=True, target=self._run)
        self._on_alt_click = on_alt_click
        self._on_confirm = on_confirm
        self._on_cancel = on_cancel
        self._on_tick = on_tick
        self._on_activity = on_activity
        self._poll = poll_seconds
        mask, label = MODIFIER_COMBOS.get(modifier, MODIFIER_COMBOS["super+alt"])
        self.gesture_label = label
        self._detector = AltClickDetector(required_mask=mask)
        # OJO: no llamar a este atributo `_stop`. threading.Thread tiene un
        # método privado `_stop()` que join() invoca internamente; al
        # sobrescribirlo con un Event, cerrar Escúchame lanzaba
        # «TypeError: 'Event' object is not callable» y no se soltaba nada.
        self._stop_event = threading.Event()
        self._ready = threading.Event()
        self._want_grab = False
        self._grabbed = False
        # Texto tecleado desde que se agarró ENTER/ESC (ver TypedTextBuffer):
        # el motor lo usa como palabra de reemplazo al confirmar.
        self._typed = TypedTextBuffer()
        self._activity_error_logged = False
        self.error = ""

    # -- API pública ------------------------------------------------------
    def start(self, timeout: float = 3.0) -> None:
        super().start()
        if not self._ready.wait(timeout):
            raise RuntimeError("el selector manual no arrancó a tiempo")
        if self.error:
            raise RuntimeError(self.error)

    def stop(self) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=2.0)

    def set_key_grab(self, on: bool) -> None:
        """Pide agarrar (True) o soltar (False) ENTER/ESC. Seguro entre hilos."""
        if on:
            # Cada corrección empieza con el buffer vacío aunque el agarre ya
            # estuviera activo (p. ej. Alt+clic sobre otra palabra).
            self._typed.reset()
        self._want_grab = bool(on)

    # -- Preparación de X11 (en este hilo) --------------------------------
    def _setup(self):
        if not os.environ.get("DISPLAY"):
            raise RuntimeError("sin DISPLAY (la sesión no parece X11)")
        try:
            lib = ctypes.CDLL("libX11.so.6")
        except OSError as exc:
            raise RuntimeError(f"libX11 no disponible: {exc}") from exc

        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XRootWindow.restype = ctypes.c_ulong
        lib.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XKeysymToKeycode.restype = ctypes.c_uint
        lib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        lib.XPending.restype = ctypes.c_int
        lib.XPending.argtypes = [ctypes.c_void_p]
        lib.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.XGrabKey.restype = ctypes.c_int
        lib.XGrabKey.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ]
        lib.XUngrabKey.restype = ctypes.c_int
        lib.XUngrabKey.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
        ]
        lib.XFlush.argtypes = [ctypes.c_void_p]
        # Ignorar errores X (p. ej. BadAccess si ENTER ya está agarrada):
        # sin esto, Xlib termina el proceso entero.
        lib.XSetErrorHandler.restype = ctypes.c_void_p
        lib.XSetErrorHandler.argtypes = [_X_ERROR_HANDLER]
        lib.XSetErrorHandler(_X_ERROR_HANDLER_CB)
        lib.XQueryKeymap.restype = ctypes.c_int
        lib.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        # Keycode -> keysym del mapa de teclado activo (grupo 0, nivel 0/1/2:
        # normal/Shift/AltGr), para reconstruir lo tecleado.
        lib.XkbKeycodeToKeysym.restype = ctypes.c_ulong
        lib.XkbKeycodeToKeysym.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
        ]
        lib.XQueryPointer.restype = ctypes.c_int
        lib.XQueryPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]

        dpy = lib.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("no se pudo abrir el servidor X11")
        root = lib.XRootWindow(dpy, 0)
        return_kc = lib.XKeysymToKeycode(dpy, XK_RETURN)
        escape_kc = lib.XKeysymToKeycode(dpy, XK_ESCAPE)
        if not return_kc or not escape_kc:
            lib.XCloseDisplay(dpy)
            raise RuntimeError("no se localizaron las teclas ENTER/ESC en X11")
        return lib, dpy, root, int(return_kc), int(escape_kc)

    def _grab_keys(self, lib, dpy, root, return_kc, escape_kc) -> None:
        for keycode in (return_kc, escape_kc):
            lib.XGrabKey(
                dpy, keycode, ANY_MODIFIER, root, 0, GRAB_ASYNC, GRAB_ASYNC
            )
        lib.XFlush(dpy)

    def _ungrab_keys(self, lib, dpy, root, return_kc, escape_kc) -> None:
        for keycode in (return_kc, escape_kc):
            lib.XUngrabKey(dpy, keycode, ANY_MODIFIER, root)
        lib.XFlush(dpy)

    # -- Bucle principal ----------------------------------------------------
    def _run(self) -> None:
        try:
            lib, dpy, root, return_kc, escape_kc = self._setup()
        except Exception as exc:  # sin X11 el resto de Escúchame sigue igual
            self.error = str(exc)
            _picker_log(f"picker NO arranco: {exc}")
            self._ready.set()
            return
        self._ready.set()
        _picker_log("picker arrancado (X11 OK)")

        event = _XEvent()
        root_ret = ctypes.c_ulong()
        child_ret = ctypes.c_ulong()
        rx = ctypes.c_int()
        ry = ctypes.c_int()
        wx = ctypes.c_int()
        wy = ctypes.c_int()
        mask = ctypes.c_uint()
        keys = ctypes.create_string_buffer(32)
        prev_keys = bytes(32)
        try:
            while not self._stop_event.is_set():
                if self._on_tick is not None:
                    try:
                        self._on_tick()
                    except Exception:
                        pass
                if self._want_grab and not self._grabbed:
                    self._grab_keys(lib, dpy, root, return_kc, escape_kc)
                    self._grabbed = True
                    self._typed.reset()
                    prev_keys = bytes(32)
                elif not self._want_grab and self._grabbed:
                    self._ungrab_keys(lib, dpy, root, return_kc, escape_kc)
                    self._grabbed = False

                # Solo el tecleo real (letras/números) cuenta como actividad:
                # así las flechas, BackSpace o mantener un modificador no
                # renuevan el plazo ni marcan «hubo tecleo». Además se
                # reconstruye el texto tecleado (funciona también en TUI):
                # el motor lo usará como palabra de reemplazo al confirmar.
                if self._grabbed and self._on_activity is not None:
                    try:
                        if lib.XQueryKeymap(dpy, keys):
                            cur_keys = keys.raw
                            typed = newly_typed(prev_keys, cur_keys)
                            prev_keys = cur_keys
                            down = {
                                kc for kc in range(256)
                                if cur_keys[kc // 8] & (1 << (kc % 8))
                            }
                            changed = self._typed.feed(
                                down,
                                lambda kc, level: lib.XkbKeycodeToKeysym(
                                    dpy, kc, 0, level
                                ),
                            )
                            if typed or changed:
                                self._on_activity(typed, self._typed.text)
                    except Exception as exc:
                        if not self._activity_error_logged:
                            self._activity_error_logged = True
                            _picker_log(f"picker actividad fallo: {exc!r}")

                # ENTER/ESC agarrados llegan como KeyPress a esta conexión.
                try:
                    while lib.XPending(dpy) > 0:
                        lib.XNextEvent(dpy, ctypes.byref(event))
                        if event.key.type != KEY_PRESS:
                            continue
                        try:
                            if event.key.keycode == return_kc:
                                self._on_confirm()
                            elif event.key.keycode == escape_kc:
                                self._on_cancel()
                        except Exception:
                            pass
                        finally:
                            self._want_grab = False
                except Exception:
                    time.sleep(0.05)

                if lib.XQueryPointer(
                    dpy, root,
                    ctypes.byref(root_ret), ctypes.byref(child_ret),
                    ctypes.byref(rx), ctypes.byref(ry),
                    ctypes.byref(wx), ctypes.byref(wy),
                    ctypes.byref(mask),
                ):
                    # Primero el flanco de subida, luego la soltura (misma
                    # foto del puntero): el aviso salta al soltar el botón,
                    # cuando el gestor de ventanas ya liberó su agarre.
                    self._detector.feed(mask.value, rx.value, ry.value)
                    hit = self._detector.poll_release(mask.value, rx.value, ry.value)
                    if hit is not None:
                        try:
                            self._on_alt_click(hit[0], hit[1])
                        except Exception:
                            pass
                time.sleep(self._poll)
        finally:
            try:
                if self._grabbed:
                    self._ungrab_keys(lib, dpy, root, return_kc, escape_kc)
            except Exception:
                pass
            try:
                lib.XCloseDisplay(dpy)
            except Exception:
                pass
