# Componentes de terceros

Escúchame distribuye los siguientes componentes dentro del paquete `.deb`.
El código propio de Escúchame está bajo licencia MIT (ver `LICENSE`).

## Vosk

- Proyecto: https://github.com/alphacep/vosk-api
- Versión empaquetada: 0.3.45
- Licencia: Apache License 2.0 (texto completo en `LICENSES/Apache-2.0.txt`)
- Titular: Alpha Cephei Inc.

Se incluye el wheel oficial `manylinux_2_12_x86_64` para que la aplicación
funcione sin instalar nada con `pip`.

## Modelo de voz en español

- Modelo: `vosk-model-small-es-0.42`
- Origen: https://alphacephei.com/vosk/models
- Licencia: Apache License 2.0 (texto completo en `LICENSES/Apache-2.0.txt`)
- Titular: Alpha Cephei Inc.

Se incluye el modelo pequeño para que el dictado funcione nada más instalar.
El modelo grande `vosk-model-es-0.42` es opcional y se descarga aparte.
