import unittest
from unittest import mock

from control_voz import engine
from control_voz.engine import VoiceEngine


class _Dummy:
    """Objeto mínimo para probar _paste_shortcut sin arrancar audio."""

    def __init__(self, config=None):
        self.config = config or {}

    _paste_shortcut = VoiceEngine._paste_shortcut


class TestClaseVentana(unittest.TestCase):
    def test_detecta_wave(self):
        salidas = {("xdotool", "getactivewindow"): "12345\n",
                   ("xprop", "-id", "12345", "WM_CLASS"): 'WM_CLASS(STRING) = "wave", "Wave"\n'}

        def falso(cmd, text=False, stderr=None):
            return salidas[tuple(cmd)]

        with mock.patch("subprocess.check_output", side_effect=falso):
            self.assertEqual(engine._active_window_class(), "wave wave")
            self.assertTrue(engine._is_terminal_window())

    def test_ventana_normal_no_es_terminal(self):
        salidas = {("xdotool", "getactivewindow"): "99\n",
                   ("xprop", "-id", "99", "WM_CLASS"): 'WM_CLASS(STRING) = "Navigator", "firefox"\n'}

        def falso(cmd, text=False, stderr=None):
            return salidas[tuple(cmd)]

        with mock.patch("subprocess.check_output", side_effect=falso):
            self.assertFalse(engine._is_terminal_window())

    def test_sin_xdotool_no_revienta(self):
        with mock.patch("subprocess.check_output", side_effect=FileNotFoundError):
            self.assertEqual(engine._active_window_class(), "")
            self.assertFalse(engine._is_terminal_window())


class TestAtajoPegar(unittest.TestCase):
    def test_en_terminal_usa_ctrl_shift_v(self):
        with mock.patch.object(engine, "_is_terminal_window", return_value=True):
            self.assertEqual(_Dummy()._paste_shortcut(), "ctrl+shift+v")

    def test_fuera_de_terminal_usa_ctrl_v(self):
        with mock.patch.object(engine, "_is_terminal_window", return_value=False):
            self.assertEqual(_Dummy()._paste_shortcut(), "ctrl+v")

    def test_config_fuerza_ctrl_v(self):
        dummy = _Dummy({"paste_shortcut": "ctrl+v"})
        with mock.patch.object(engine, "_is_terminal_window", return_value=True):
            self.assertEqual(dummy._paste_shortcut(), "ctrl+v")

    def test_config_fuerza_ctrl_shift_v(self):
        dummy = _Dummy({"paste_shortcut": "ctrl+shift+v"})
        with mock.patch.object(engine, "_is_terminal_window", return_value=False):
            self.assertEqual(dummy._paste_shortcut(), "ctrl+shift+v")


if __name__ == "__main__":
    unittest.main()
