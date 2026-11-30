# Escúchame

![Escúchame](assets/escuchame-512.png)

Aplicación para Linux Mint Cinnamon que permite controlar el escritorio por voz y usar dictado, con indicador permanente en la bandeja del panel.

Repositorio: https://github.com/abuelazotech/escuchame

## Estados

- **Apagado** (gris): no ejecuta comandos ni dictado, pero el micrófono sigue abierto.
- **Control activo** (verde): escucha frases y ejecuta comandos configurados.
- **Dictado activo** (ámbar): escribe el texto reconocido en la aplicación activa.

El cambio de estado se hace desde el icono del panel, con la tecla rápida configurable (por defecto `Super+Alt+V`) o diciendo «escúchame» y «ensordece».

Aclaraciones sobre las palabras de voz:

- «escúchame» activa el control. «ensordece» lo **silencia**: vuelve a Apagado y deja de dictar o ejecutar comandos, pero **no apaga el micrófono**.
- Con la opción «Oír «escúchame» y «ensordece» incluso en Apagado» marcada, en Apagado el micrófono sigue escuchando solo esas dos frases para poder reactivarse por voz. Para volver a activar, di «escúchame» o usa el icono/la tecla rápida.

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
- Cambiar modelo Vosk, hotkey y micrófono.

Archivo de configuración: `~/.config/control-voz/config.json`.
Correcciones: `~/.config/control-voz/correcciones.txt`.
Frases no reconocidas: `~/.config/control-voz/no-reconocido.txt`.

## Empaquetado

```bash
./build.sh
```

## Nota

El reconocimiento offline depende del modelo Vosk y del micrófono. El dictado se escribe en la ventana activa; evita usar dictado en campos sensibles.