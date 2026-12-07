# Escúchame

![Escúchame](assets/escuchame-512.png)

Aplicación para Linux Mint Cinnamon que permite controlar el escritorio por voz y usar dictado, con indicador permanente en la bandeja del panel.

Repositorio: https://github.com/abuelazotech/escuchame

## Estados

- **Apagado** (gris): no ejecuta comandos ni dictado, pero el micrófono sigue abierto.
- **Control activo** (verde): escucha frases y ejecuta comandos configurados.
- **Dictado activo** (ámbar): escribe el texto reconocido en la aplicación activa.

El cambio de estado se hace desde el icono del panel, con la tecla rápida configurable (por defecto `Super+Alt+V`) o con frases de voz.

Palabras y frases de voz:

- «escúchame» activa **Control activo** desde Apagado. Si lo dices mientras dictas, se escribe como texto normal.
- «modo control» pasa a **Control activo** desde Dictado.
- «modo dictado» pasa a **Dictado activo**.
- «ensordece» vuelve a **Apagado** desde cualquier modo: deja de dictar y de ejecutar comandos, pero **no apaga el micrófono**.
- En **Dictado activo** el texto es texto: los comandos **no** se ejecutan. Para ejecutar uno, di «modo control» y dilo en **Control activo**.
- Con la opción «Oír «escúchame» y «ensordece» incluso en Apagado» marcada, en Apagado el micrófono sigue escuchando solo esas dos frases para poder reactivarse por voz.

## Indicador de panel

- Ubicación: bandeja del sistema del panel de Cinnamon (normalmente abajo a la derecha).
- Visible mientras la aplicación está en ejecución.
- Menú: Activar control, Activar dictado, Apagar, Configuración, Salir.

## Requisitos

- Linux Mint Cinnamon (X11)
- Python 3, GTK3, XApp
- `vosk`, `parec`/PulseAudio, `xdotool`
- Modelo Vosk en `~/.local/share/control-voz/modelos/...` o ruta configurada

## Uso

```bash
control-voz
```

## Configuración

La GUI permite:
- Añadir/editar comandos de voz (frase, acción, valor).
- Añadir palabras/frases al diccionario de reconocimiento.
- Corregir frases mal reconocidas desde la pestaña **Correcciones**.
- Cambiar el modelo de dictado, el modelo ligero (voz y comandos), el hotkey y el micrófono.

Archivo de configuración: `~/.config/control-voz/config.json`.
Correcciones: `~/.config/control-voz/correcciones.txt`.
Frases no reconocidas: `~/.config/control-voz/no-reconocido.txt`.

## Empaquetado

```bash
./build.sh
```

## Nota

El reconocimiento offline depende del modelo Vosk y del micrófono. El dictado se escribe en la ventana activa; evita usar dictado en campos sensibles.