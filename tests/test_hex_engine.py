import struct
import unittest
import wave
from unittest import mock

from control_voz import engine, hex_engine
from control_voz.engine import VoiceEngine
from control_voz.hex_engine import HexSegmentBuffer


def pcm(amplitud: int, ms: int) -> bytes:
    """PCM s16 a 16 kHz constante (para pruebas de energía, sin voz real)."""
    muestras = int(16000 * ms / 1000)
    return struct.pack("<" + "h" * muestras, *([amplitud] * muestras))


class FakeTranscriber:
    def __init__(self, texto="hola mundo"):
        self.texto = texto
        self.llamadas = []

    def __call__(self, path):
        with wave.open(path, "rb") as wav:
            frames = wav.getnframes()
            rate = wav.getframerate()
        self.llamadas.append((path, frames, rate))
        return self.texto


class TestHexSegmentBuffer(unittest.TestCase):
    def test_silencio_sin_habla_no_transcribe(self):
        fake = FakeTranscriber()
        buf = HexSegmentBuffer(fake)
        self.assertEqual(buf.feed(pcm(0, 2000)), "")
        self.assertEqual(buf.flush(), "")
        self.assertEqual(fake.llamadas, [])

    def test_corta_tras_silencio_hablando(self):
        fake = FakeTranscriber()
        buf = HexSegmentBuffer(fake, silence_ms=800)
        self.assertEqual(buf.feed(pcm(6000, 400)), "")
        self.assertEqual(buf.feed(pcm(0, 400)), "")
        self.assertEqual(buf.feed(pcm(0, 500)), "hola mundo")
        self.assertEqual(len(fake.llamadas), 1)
        _, frames, rate = fake.llamadas[0]
        self.assertEqual(rate, 16000)
        self.assertGreater(frames, 0)
        # Tras el corte el buffer queda vacío.
        self.assertEqual(buf.flush(), "")

    def test_corte_por_longitud_maxima(self):
        fake = FakeTranscriber()
        buf = HexSegmentBuffer(fake, silence_ms=10000, max_segment_ms=400)
        texto = ""
        for _ in range(30):
            texto = buf.feed(pcm(6000, 20))
            if texto:
                break
        self.assertEqual(texto, "hola mundo")

    def test_clear_descarta_sin_transcribir(self):
        fake = FakeTranscriber()
        buf = HexSegmentBuffer(fake)
        buf.feed(pcm(6000, 500))
        buf.clear()
        self.assertEqual(buf.flush(), "")
        self.assertEqual(fake.llamadas, [])


class TestTranscribeHex(unittest.TestCase):
    def test_transcribe_devuelve_texto_limpio(self):
        fake = mock.Mock(returncode=0, stdout="  Hola, mundo. \n", stderr="")
        with mock.patch.object(hex_engine.subprocess, "run", return_value=fake):
            self.assertEqual(hex_engine.transcribe_wav_hex("/tmp/x.wav", "/usr/bin/hex"), "Hola, mundo.")

    def test_ruido_corto_se_descarta_sin_llamar(self):
        fake = FakeTranscriber()
        buf = HexSegmentBuffer(fake, silence_ms=800)
        buf.feed(pcm(6000, 100))
        self.assertEqual(buf.feed(pcm(0, 1000)), "")
        self.assertEqual(fake.llamadas, [])

    def test_sin_voz_devuelve_vacio_no_error(self):
        fake = mock.Mock(
            returncode=1, stdout="", stderr="hex: no speech was heard in the file; nothing to print"
        )
        with mock.patch.object(hex_engine.subprocess, "run", return_value=fake):
            self.assertEqual(hex_engine.transcribe_wav_hex("/tmp/x.wav", "/usr/bin/hex"), "")

    def test_transcribe_fallo_lanza_error(self):
        fake = mock.Mock(returncode=1, stdout="", stderr="sin modelo")
        with mock.patch.object(hex_engine.subprocess, "run", return_value=fake):
            with self.assertRaises(RuntimeError):
                hex_engine.transcribe_wav_hex("/tmp/x.wav", "/usr/bin/hex")

    def test_executable_configurado_manda(self):
        self.assertEqual(hex_engine.hex_executable("/opt/hex"), "/opt/hex")

    def test_executable_usa_path(self):
        with mock.patch.object(hex_engine.shutil, "which", return_value="/usr/bin/hex"):
            self.assertEqual(hex_engine.hex_executable(""), "/usr/bin/hex")


class TestEmitDictationText(unittest.TestCase):
    def _engine(self):
        events = []
        eng = VoiceEngine({}, events.append)
        eng.corrections = {"ming": "Linux Mint"}
        eng.typed = []
        eng._type_text = lambda text, backspace=False: eng.typed.append((text, backspace))
        return eng, events

    def test_aplica_correcciones(self):
        eng, _ = self._engine()
        self.assertFalse(eng._emit_dictation_text("hola ming"))
        self.assertEqual(eng.typed, [("hola Linux Mint ", False)])

    def test_palabra_dormir_apaga_y_no_escribe(self):
        eng, events = self._engine()
        eng.state = "dictation"
        self.assertTrue(eng._emit_dictation_text("ensordece"))
        self.assertEqual(eng.state, "off")
        self.assertEqual(eng.typed, [])
        self.assertIn("sleep", [e.kind for e in events])


class TestCorreccionEnVivo(unittest.TestCase):
    def _engine(self):
        events = []
        eng = VoiceEngine({}, events.append)
        eng.corrections = {}
        eng.typed = []
        eng.keys = []
        eng.selected = []
        eng._type_text = lambda text, backspace=False: eng.typed.append((text, backspace))
        eng._send_key = lambda key: eng.keys.append(key)
        eng._select_last_word = lambda: eng.selected.append(True)
        return eng, events

    def test_enmendar_selecciona_y_reemplazo_sustituye(self):
        eng, _ = self._engine()
        self.assertFalse(eng._emit_dictation_text("enmendar"))
        self.assertTrue(eng._correcting)
        self.assertEqual(eng.selected, [True])
        self.assertEqual(eng.typed, [])
        self.assertFalse(eng._emit_dictation_text("Abuelazo Tech"))
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.typed, [("Abuelazo Tech", False)])

    def test_continuar_cancela_sin_escribir(self):
        eng, _ = self._engine()
        eng._emit_dictation_text("corregir")
        self.assertTrue(eng._correcting)
        eng._emit_dictation_text("continuar")
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.typed, [])
        self.assertIn("Right", eng.keys)

    def test_disparador_tolerante_a_transcripcion(self):
        self.assertTrue(engine._is_correction_trigger("enmendar"))
        self.assertTrue(engine._is_correction_trigger("in mendara correh here"))
        self.assertFalse(engine._is_correction_trigger("mi canal es abuela sotec"))
        self.assertFalse(engine._is_correction_trigger("entender"))

    def test_anterior_mueve_la_seleccion(self):
        eng, _ = self._engine()
        eng._emit_dictation_text("enmendar")
        eng._emit_dictation_text("anterior")
        self.assertTrue(eng._correcting)
        self.assertEqual(eng.keys, ["Left", "ctrl+shift+Right"])
        self.assertEqual(eng.typed, [])
        eng._emit_dictation_text("ampliar")
        self.assertTrue(eng._correcting)
        self.assertEqual(eng.keys[-1], "ctrl+shift+Left")

    def test_ampliar_en_cirilico_tambien_cuenta(self):
        eng, _ = self._engine()
        eng._emit_dictation_text("enmendar")
        eng._emit_dictation_text("Амплиар.")
        self.assertTrue(eng._correcting)
        self.assertEqual(eng.keys, ["ctrl+shift+Left"])
        self.assertEqual(eng.typed, [])

    def test_seleccion_avanza_tras_el_punto_final(self):
        eng, _ = self._engine()
        eng._select_last_word = lambda: VoiceEngine._select_last_word(eng)
        resultados = [mock.Mock(stdout="."), mock.Mock(stdout="Zotec.")]
        with mock.patch.object(engine.subprocess, "run", side_effect=resultados):
            eng._select_last_word()
        self.assertEqual(eng.keys, ["ctrl+shift+Left", "ctrl+shift+Left"])


if __name__ == "__main__":
    unittest.main()
