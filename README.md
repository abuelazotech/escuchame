# Escúchame

![Escúchame](assets/social-preview.png)

**Dictado y control del escritorio por voz para Linux Mint Cinnamon.** Funciona
sin conexión: el audio no sale de tu ordenador.

Escúchame vive en la bandeja del panel. Con una tecla o una frase pasa entre
Apagado, Control activo y Dictado activo. En Dictado escribe lo que dices en la
ventana que tengas delante; en Control ejecuta los comandos que tú configures.

- Repositorio: https://github.com/abuelazotech/escuchame
- Descargas: https://github.com/abuelazotech/escuchame/releases
- Licencia: MIT
- Hecho por [El Abuelazo Tech](https://www.youtube.com/@ElAbuelazoTech)

## Estados

| Estado | Color | Qué hace |
| --- | --- | --- |
| Apagado | Gris | No dicta ni ejecuta comandos. Si la opción está marcada, sigue oyendo «escúchame», los cambios de modo y «ensordece»/«apagar». |
| Control activo | Verde | Escucha las frases de la lista de comandos y las ejecuta. |
| Dictado activo | Ámbar | Escribe el texto reconocido en la ventana activa. Los comandos no se ejecutan. |

Cambia de estado desde el icono del panel, con la tecla rápida (por defecto
`Super+Alt+V`) o con la voz:

- «escúchame» activa **Control activo** desde Apagado. Si lo dices mientras
  dictas, se escribe como texto normal.
- «modo control» activa **Control activo** (también desde Apagado).
- «modo dictado» activa **Dictado activo** (también desde Apagado).
- «ensordece» o «apagar» vuelven a **Apagado** desde cualquier modo: dejan de
  dictar y de ejecutar comandos, pero **no apagan el micrófono**.
- En **Dictado activo** el texto es texto: los comandos **no** se ejecutan.
  Para ejecutar uno, di «modo control» y dilo en **Control activo**.

## Instalación

Requisitos: **Linux Mint 22 o superior, Cinnamon con X11** (probado en
Mint 22.x y en Mint 27 «Adrien»). Wayland no está soportado
porque la aplicación necesita controlar la ventana activa.

### Desde el paquete .deb (recomendado)

1. Entra en [Releases](https://github.com/abuelazotech/escuchame/releases) y
   descarga `control-voz_0.1.7_amd64.deb`.
2. Instálalo desde una terminal:

   ```bash
   sudo apt install ./control-voz_0.1.7_amd64.deb
   ```

3. Abre **Escúchame** desde el menú. Aparecerá el icono en la bandeja del panel.
4. Haz clic en el icono, entra en **Configuración** y marca **Iniciar con la
   sesión** si quieres que arranque solo.
5. Elige el micrófono con **Detectar** y pulsa **Guardar**.

El paquete incluye **Vosk** y el **modelo pequeño de español**
(`vosk-model-small-es-0.42`), así que funciona nada más instalar, sin `pip` y
sin descargar modelos. Es un paquete para **amd64** (PC de 64 bits).

### Modelo grande opcional (mejor dictado)

El modelo pequeño reconoce bien, pero el grande
(`vosk-model-es-0.42`, unos 2,3 GB) comete menos errores. Es opcional:

```bash
mkdir -p ~/.local/share/control-voz/modelos
cd ~/.local/share/control-voz/modelos
curl -LO https://alphacephei.com/vosk/models/vosk-model-es-0.42.zip
unzip vosk-model-es-0.42.zip
```

Después, en **Configuración → General**:

- **Modelo de dictado:** elige la carpeta
  `~/.local/share/control-voz/modelos/vosk-model-es-0.42`.
- **Modelo ligero (voz y comandos):** déjalo en el modelo pequeño que ya viene
  instalado. Así los comandos responden rápido y el modelo grande solo se carga
  al dictar.

El modelo grande se libera solo a los 90 segundos de dejar el dictado, para no
mantener 2,3 GB de memoria ocupados.

### Instalación desde el código

Para probar cambios o si prefieres no usar el `.deb`:

```bash
sudo apt install python3 python3-gi gir1.2-gtk-3.0 gir1.2-xapp-1.0 \
  gir1.2-keybinder-3.0 python3-cffi-backend python3-requests python3-tqdm \
  python3-srt xdotool xclip pulseaudio-utils
python3 -m pip install --user --break-system-packages vosk==0.3.45

git clone https://github.com/abuelazotech/escuchame.git
cd escuchame
# Descarga el modelo pequeño y descomprímelo en la ruta que prefieras.
PYTHONPATH=src python3 -m control_voz.app
```

La aplicación avisa al arrancar si falta Vosk, el modelo, `parec` o `xdotool`,
y enlaza a esta sección.

## Uso

1. Abre Escúchame y espera a que aparezca el icono en la bandeja.
2. Pulsa `Super+Alt+V` o di «escúchame» para activar **Control activo**.
3. Pulsa otra vez para pasar a **Dictado activo** y habla despacio en la ventana
   donde quieras escribir.
4. Di «modo control» para volver a los comandos, o «ensordece»/«apagar» para apagarlo.

En Dictado activo, «enmendar» selecciona la última palabra para corregirla
hablando («ampliar», «anterior», «siguiente», «continuar»). También puedes
mantener **Super+Alt** y hacer clic izquierdo sobre una palabra mal escrita
para dejarla seleccionada «en bloque» (resaltada), lista para reemplazarla: di
la palabra buena (se aprende sola), o escríbela y pulsa **ENTER** para
aprenderla; ENTER sin escribir borra ese fragmento, y **ESC** cancela. La
palabra buena puede tener una o dos palabras; una frase larga no se aprende.
Así se limpian errores partidos en dos o tres palabras, fragmento a fragmento,
y cada corrección pasa a `correcciones.txt`. El color del resaltado depende de
la aplicación; Escúchame deja selección amarilla clara en GTK, Qt/KDE y en el
tema `Claro (selección amarilla)` de Wave.

Consejos:

- Habla en frases cortas y separa bien las palabras.
- Si un comando no salta, revisa su frase en la pestaña **Comandos**.
- Si una palabra se reconoce mal, corrígela una vez en **Correcciones** y se
  aplicará también al dictado.

## Configuración

La ventana de configuración permite:

- Añadir, editar y activar comandos de voz (frase, acción y valor).
- Añadir palabras al diccionario de reconocimiento.
- Corregir frases mal reconocidas.
- Elegir el modelo de dictado, el modelo ligero, la tecla rápida y el micrófono.
- Mostrar notificaciones, iniciar con la sesión y arrancar en Apagado.

Archivos:

- Configuración: `~/.config/control-voz/config.json`
- Correcciones: `~/.config/control-voz/correcciones.txt`
- Frases no reconocidas: `~/.config/control-voz/no-reconocido.txt`

### Motor de dictado Hex (opcional)

Por defecto el dictado usa Vosk. Si tienes instalado **Hex**, puedes usar su motor (Parakeet) para el dictado en su lugar, conservando la activación por voz, los comandos y las correcciones de Escúchame:

- En `config.json`: `"dictation_engine": "hex"` (`"hex_path"`: vacío = buscar `hex` en el PATH o `/usr/bin/hex`).
- Requiere el paquete `hex` con su modelo descargado (`hex status` debe responder). Si Hex no está disponible, Escúchame avisa y **usa Vosk** como antes.
- El audio se transcribe por segmentos (corta al detectar silencio tras hablar) con `hex transcribe`; el texto pasa por el mismo sistema de correcciones y puntuación hablada antes de escribirse.
- Para volver: `"dictation_engine": "vosk"`.

## Indicador del panel

- Vive en la bandeja del sistema del panel de Cinnamon.
- Menú: **Activar control**, **Activar dictado**, **Apagar**, **Configuración**
  y **Salir**.
- El color y el icono cambian según el estado: gris, verde o ámbar.

## Solución de problemas

**No aparece el icono.** Comprueba que la aplicación está abierta y que la
bandeja del panel está visible. En Cinnamon: clic derecho en el panel →
**Añadir applets** → **Bandeja del sistema**.

**No reacciona a la voz.** Revisa en **Configuración → General** que el
micrófono elegido es el correcto, que el modelo está en su ruta y que estás en
X11. Prueba el micrófono con otra aplicación.

**No escribe al dictar.** El dictado pega el texto en la ventana activa. Si la
aplicación usa otra combinación, cambia `paste_shortcut` en la configuración a
`ctrl+v` o `ctrl+shift+v`. En terminales (Wave, Ghostty, Aider) se usa
`Ctrl+Shift+V` automáticamente.

**Se come palabras o inventa frases.** Usa el modelo grande, acerca el
micrófono y habla en frases cortas. Revisa también **Correcciones**.

**«ensordece» no apaga el micrófono.** Es intencionado: deja de dictar y de
ejecutar comandos, pero sigue escuchando «escúchame» (y «modo dictado»/«modo
control») para reactivarse. Puedes desactivarlo en **Configuración → General**.

## Privacidad

El reconocimiento se hace en tu ordenador con Vosk. Escúchame no envía audio,
texto ni estadísticas a ningún servidor. Solo se conecta a internet si tú
descaragas un modelo o actualizas el paquete.

## Desinstalar

```bash
sudo apt remove control-voz
rm -rf ~/.config/control-voz
```

El segundo comando borra la configuración, los comandos y las correcciones.
Si quieres conservarlos, no lo ejecutes.

## Compilar el paquete

```bash
sudo apt install dpkg-dev curl python3
./build.sh
```

El script descarga Vosk y el modelo pequeño con versiones y sumas SHA-256
fijadas, y genera `dist/control-voz_<versión>_amd64.deb`. La primera vez
necesita internet; después reutiliza la caché `.build-cache/`.

Pruebas:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

## Licencia

El código de Escúchame es MIT. Vosk y el modelo de voz son Apache 2.0; consulta
[`THIRD-PARTY.md`](THIRD-PARTY.md) y [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt).
