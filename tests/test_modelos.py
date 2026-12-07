import tempfile
import unittest

from control_voz.engine import VoiceEngine


class TestRutasModelos(unittest.TestCase):
    def _motor(self, config):
        return VoiceEngine(config, lambda evento: None)

    def test_modelo_ligero_inexistente_cae_al_de_dictado(self):
        motor = self._motor({"model_path": "/tmp/modelo-que-no-existe"})
        ligero, dictado = motor._model_paths()
        self.assertEqual(dictado, "/tmp/modelo-que-no-existe")
        self.assertEqual(ligero, dictado)

    def test_modelo_ligero_valido_se_usa(self):
        with tempfile.TemporaryDirectory() as carpeta:
            motor = self._motor({"model_path": "/modelo/dictado", "light_model_path": carpeta})
            self.assertEqual(motor._model_paths(), (carpeta, "/modelo/dictado"))

    def test_sin_modelo_ligero_configurado_usa_el_de_dictado(self):
        motor = self._motor({"model_path": "/modelo/dictado"})
        self.assertEqual(motor._model_paths(), ("/modelo/dictado", "/modelo/dictado"))


if __name__ == "__main__":
    unittest.main()
