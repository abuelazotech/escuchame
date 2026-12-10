#!/usr/bin/env bash
set -Eeuo pipefail

RAIZ="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$RAIZ"

VERSION="$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')"
ARCH="amd64"
DIST="$RAIZ/dist"
CACHE="$RAIZ/.build-cache"
PKG="$RAIZ/paquete_control_voz"
VENDOR="$PKG/usr/lib/control-voz/vendor"
MODELOS="$PKG/usr/share/control-voz/modelos"

# Dependencias empaquetadas: Vosk y el modelo pequeño de español.
# Se descargan fijadas por versión y suma SHA-256 para que el .deb funcione
# sin pip y sin descargas adicionales.
VOSK_VERSION="0.3.45"
VOSK_WHEEL="vosk-${VOSK_VERSION}-py3-none-manylinux_2_12_x86_64.manylinux2010_x86_64.whl"
VOSK_SHA256="25e025093c4399d7278f543568ed8cc5460ac3a4bf48c23673ace1e25d26619f"
MODELO="vosk-model-small-es-0.42"
MODELO_ZIP="${MODELO}.zip"
MODELO_SHA256="09b239888f633ef2f0b4e09736e3d9936acfd810bc65d53fad45261762c6511f"
MODELO_URL="https://alphacephei.com/vosk/models/${MODELO_ZIP}"

descargar() {
    local url="$1" destino="$2" suma="$3"
    if [[ -f "$destino" ]] && echo "$suma  $destino" | sha256sum -c --status; then
        return 0
    fi
    mkdir -p "$(dirname "$destino")"
    echo "Descargando $(basename "$destino")..."
    curl -fL --retry 3 --connect-timeout 15 --progress-bar -o "${destino}.part" "$url"
    echo "$suma  ${destino}.part" | sha256sum -c --status
    mv "${destino}.part" "$destino"
}

rm -rf "${DIST:?}" "${PKG:?}/usr"
mkdir -p "$DIST" "$CACHE" "$PKG/DEBIAN" "$PKG/usr/bin" \
    "$PKG/usr/share/control-voz" "$PKG/usr/share/applications" \
    "$PKG/usr/share/icons/hicolor/scalable/apps" \
    "$PKG/usr/share/icons/hicolor/512x512/apps" \
    "$PKG/usr/share/doc/control-voz" "$PKG/usr/share/man/man1" \
    "$PKG/usr/share/metainfo" "$VENDOR" "$MODELOS"

descargar "https://files.pythonhosted.org/packages/fc/ca/83398cfcd557360a3d7b2d732aee1c5f6999f68618d1645f38d53e14c9ff/${VOSK_WHEEL}" \
    "$CACHE/$VOSK_WHEEL" "$VOSK_SHA256"
descargar "$MODELO_URL" "$CACHE/$MODELO_ZIP" "$MODELO_SHA256"

python3 -m zipfile -e "$CACHE/$VOSK_WHEEL" "$VENDOR"
rm -rf "$VENDOR"/vosk-*.dist-info "$VENDOR"/vosk/__pycache__
python3 -m zipfile -e "$CACHE/$MODELO_ZIP" "$MODELOS"
test -d "$MODELOS/$MODELO"

cp -r src/control_voz "$PKG/usr/share/control-voz/"
find "$PKG/usr/share/control-voz" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
find "$PKG/usr/share/control-voz" -name '*.pyc' -delete

cat > "$PKG/usr/bin/control-voz" <<'SH'
#!/usr/bin/env bash
export PYTHONPATH="/usr/lib/control-voz/vendor:/usr/share/control-voz${PYTHONPATH:+:$PYTHONPATH}"
exec /usr/bin/python3 -m control_voz.app "$@"
SH
chmod 0755 "$PKG/usr/bin/control-voz"

install -m 0644 assets/control-voz.desktop "$PKG/usr/share/applications/control-voz.desktop"
install -m 0644 assets/escuchame.svg "$PKG/usr/share/icons/hicolor/scalable/apps/escuchame.svg"
install -m 0644 assets/escuchame-512.png "$PKG/usr/share/icons/hicolor/512x512/apps/escuchame.png"
install -m 0644 assets/control-voz.svg "$PKG/usr/share/icons/hicolor/scalable/apps/control-voz.svg"
install -m 0644 assets/control-voz-off.svg "$PKG/usr/share/icons/hicolor/scalable/apps/control-voz-off.svg"
install -m 0644 assets/control-voz-command.svg "$PKG/usr/share/icons/hicolor/scalable/apps/control-voz-command.svg"
install -m 0644 assets/control-voz-dictation.svg "$PKG/usr/share/icons/hicolor/scalable/apps/control-voz-dictation.svg"
install -m 0644 LICENSE "$PKG/usr/share/doc/control-voz/copyright"
install -m 0644 THIRD-PARTY.md "$PKG/usr/share/doc/control-voz/THIRD-PARTY.md"
install -m 0644 LICENSES/Apache-2.0.txt "$PKG/usr/share/doc/control-voz/Apache-2.0.txt"
install -m 0644 README.md "$PKG/usr/share/doc/control-voz/README.md"
gzip -n -9 -c assets/control-voz.1 > "$PKG/usr/share/man/man1/control-voz.1.gz"
gzip -n -9 -c debian/changelog > "$PKG/usr/share/doc/control-voz/changelog.gz"
install -m 0644 assets/control-voz.appdata.xml "$PKG/usr/share/metainfo/com.elabuelazotech.controlvoz.metainfo.xml"

cat > "$PKG/DEBIAN/control" <<CTRL
Package: control-voz
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Depends: libc6, python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, gir1.2-xapp-1.0, gir1.2-keybinder-3.0, python3-cffi-backend, python3-requests, python3-tqdm, python3-srt, xdotool, xclip, pulseaudio-utils
Maintainer: Angelino Santana (El Abuelazo Tech) <elabuelazotech@gmail.com>
Homepage: https://github.com/abuelazotech/escuchame
Description: Escúchame: dictado y control por voz para Linux Mint Cinnamon
 Aplicación con indicador de panel para comandos de voz y dictado.
 Permite cambiar entre apagado, control y dictado, y configurar comandos.
 Incluye Vosk y el modelo pequeño de español, así que funciona sin conexión.
CTRL

find "$PKG/usr" -type d -exec chmod 0755 {} +
find "$PKG/usr" -type f -exec chmod 0644 {} +
chmod 0755 "$PKG/usr/bin/control-voz"

dpkg-deb --build --root-owner-group "$PKG" "$DIST/control-voz_${VERSION}_${ARCH}.deb"
printf 'Paquete: %s\n' "$DIST/control-voz_${VERSION}_${ARCH}.deb"
