import os
import tempfile
import unittest
from unittest import mock

from control_voz.engine import VoiceEngine
from control_voz.wake import SLEEP, WAKE, detect_wake


class TestDetectWake(unittest.TestCase):
    def test_detect_wake_and_sleep(self):
        cases = [
            ("escúchame", WAKE),
            ("Escucha me, por favor", WAKE),
            ("buenos días escúchame", WAKE),
            ("ensordece", SLEEP),
            ("En sordece ya", SLEEP),
            ("buenos días", None),
            ("escucha", None),
            ("ensordecer", None),
            ("", None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(detect_wake(text), expected)


class TestEngineWake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.tmp.name})
        self.env.start()
        self.events = []

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def engine(self, **config):
        return VoiceEngine({"state": "off", "wake_word_enabled": True, **config}, self.events.append)

    def test_wake_activates_command_and_emits_popup_event(self):
        engine = self.engine()
        engine._handle_wake(WAKE)
        self.assertEqual(engine.state, "command")
        self.assertEqual([event.kind for event in self.events], ["state", "wake"])

    def test_sleep_works_from_dictation(self):
        engine = self.engine()
        engine.set_state("dictation")
        self.events.clear()
        engine._handle_wake(SLEEP)
        self.assertEqual(engine.state, "off")
        self.assertEqual([event.kind for event in self.events], ["state", "sleep"])

    def test_wake_word_enabled_can_be_disabled(self):
        self.assertFalse(self.engine(wake_word_enabled=False).wake_word_enabled)

    def test_modo_dictado_desde_apagado(self):
        engine = self.engine()
        self.assertTrue(engine._handle_mode_phrase("modo dictado"))
        self.assertEqual(engine.state, "dictation")
        self.assertEqual([event.kind for event in self.events], ["state"])

    def test_modo_control_desde_apagado(self):
        engine = self.engine()
        self.assertTrue(engine._handle_mode_phrase("Modo control."))
        self.assertEqual(engine.state, "command")

    def test_los_modos_cambian_entre_si(self):
        engine = self.engine()
        engine.set_state("command")
        self.assertTrue(engine._handle_mode_phrase("modo dictado"))
        self.assertEqual(engine.state, "dictation")
        self.assertTrue(engine._handle_mode_phrase("modo control"))
        self.assertEqual(engine.state, "command")

    def test_apagar_desde_cualquier_modo(self):
        for estado in ("off", "command", "dictation"):
            with self.subTest(estado=estado):
                engine = self.engine()
                engine.set_state(estado)
                self.assertTrue(engine._handle_mode_phrase("apagar"))
                self.assertEqual(engine.state, "off")

    def test_apagar_no_se_dispara_dentro_de_una_frase(self):
        engine = self.engine()
        self.assertFalse(engine._handle_mode_phrase("vamos a apagar la luz"))
        self.assertEqual(engine.state, "off")


if __name__ == "__main__":
    unittest.main()
