import time
import unittest
from unittest import mock

from control_voz import engine
from control_voz.engine import VoiceEngine
from control_voz.manual_select import (
    BUTTON1_MASK,
    CONTROL_MASK,
    GRAB_ASYNC,
    GRAB_SYNC,
    MOD1_MASK,
    MOD4_MASK,
    AltClickDetector,
    TypedTextBuffer,
    keysym_char,
    newly_typed,
)


def _keymap(*keycodes):
    buf = bytearray(32)
    for kc in keycodes:
        buf[kc // 8] |= 1 << (kc % 8)
    return bytes(buf)


class TestNewlyTyped(unittest.TestCase):
    def test_letra_nueva_cuenta_como_tecleo(self):
        self.assertTrue(newly_typed(_keymap(), _keymap(38)))  # 'a' = 38

    def test_tecla_mantenida_no_repite(self):
        self.assertFalse(newly_typed(_keymap(38), _keymap(38)))

    def test_modificadores_y_enter_no_cuentan(self):
        for kc in (37, 50, 64, 36, 9):  # Ctrl, Shift, Alt, ENTER, ESC
            self.assertFalse(newly_typed(_keymap(), _keymap(kc)), kc)

    def test_flechas_y_borrado_no_cuentan_como_tecleo(self):
        # En vivo, una flecha marcó «typed=True» y ENTER borró lo escrito.
        for kc in (113, 114, 111, 116, 22, 23, 110, 115):  # flechas, BackSpace, Tab, Inicio, Fin
            self.assertFalse(newly_typed(_keymap(), _keymap(kc)), kc)

    def test_letra_con_shift_cuenta(self):
        # Shift solo no cuenta; la letra nueva sí (aunque venga con mayúscula).
        self.assertFalse(newly_typed(_keymap(), _keymap(50)))  # Shift
        self.assertTrue(newly_typed(_keymap(50), _keymap(50, 38)))


class TestTextoCapturado(unittest.TestCase):
    """El selector reconstruye lo tecleado aunque la app no deje copiar."""

    # Simulación del mapa de teclado español: keycode -> keysym por nivel.
    MAPA = {
        (38, 0): ord("a"), (38, 1): ord("A"),     # 'a'
        (39, 0): ord("b"),                        # 'b'
        (55, 0): ord("v"),                        # 'v'
        (21, 0): 0xFE51,                          # tecla muerta ´
        (49, 0): ord("n"),                        # 'n'
        (65, 0): ord(" "),                        # espacio
    }

    def _keysym(self, keycode, level):
        return self.MAPA.get((keycode, level), 0)

    def _buffer(self):
        return TypedTextBuffer()

    def test_letras_y_espacio_se_acumulan(self):
        buf = self._buffer()
        for kc in (38, 39, 65):
            self.assertTrue(buf.feed({kc}, self._keysym))
            buf.feed(set(), self._keysym)
        self.assertEqual(buf.text, "ab ")

    def test_shift_produce_mayuscula(self):
        buf = self._buffer()
        buf.feed({50}, self._keysym)  # Shift solo no escribe
        self.assertTrue(buf.feed({50, 38}, self._keysym))
        self.assertEqual(buf.text, "A")

    def test_tecla_muerta_y_vocal_dan_acento(self):
        buf = self._buffer()
        buf.feed({21}, self._keysym)  # ´ (no escribe todavía)
        self.assertEqual(buf.text, "")
        buf.feed(set(), self._keysym)
        self.assertTrue(buf.feed({38}, self._keysym))
        self.assertEqual(buf.text, "á")

    def test_backspace_borra_lo_ultimo(self):
        buf = self._buffer()
        buf.feed({38}, self._keysym)
        buf.feed(set(), self._keysym)
        self.assertTrue(buf.feed({22}, self._keysym))
        self.assertEqual(buf.text, "")

    def test_ctrl_no_escribe_la_letra(self):
        # Ctrl+V es un pegado: no debe añadir una «v» a la corrección.
        buf = self._buffer()
        buf.feed({37}, self._keysym)
        self.assertFalse(buf.feed({37, 55}, self._keysym))
        self.assertEqual(buf.text, "")

    def test_reset_empieza_vacio(self):
        buf = self._buffer()
        buf.feed({38}, self._keysym)
        buf.reset()
        self.assertEqual(buf.text, "")

    def test_keysym_a_texto(self):
        self.assertEqual(keysym_char(ord("a")), "a")
        self.assertEqual(keysym_char(0x010000F1), "ñ")  # keysym Unicode
        self.assertEqual(keysym_char(0xFFB1), "1")      # teclado numérico
        self.assertEqual(keysym_char(0xFF0D), "")       # ENTER no es texto


class TestConstantesDeAgarre(unittest.TestCase):
    def test_async_es_1_y_sync_es_0(self):
        # Regresión 2026-12-12: con Sync (0) el servidor X congela el teclado
        # al agarrar ENTER y hubo que reiniciar el equipo. Nunca invertir.
        self.assertEqual((GRAB_SYNC, GRAB_ASYNC), (0, 1))

    def test_buffer_xevent_del_tamano_de_la_union_x11(self):
        # XNextEvent escribe la unión XEvent completa (192 bytes); un búfer
        # menor desborda y corrompe memoria trabajando sobre el escritorio.
        import ctypes

        from control_voz.manual_select import _XEvent

        self.assertGreaterEqual(ctypes.sizeof(_XEvent), 192)


class TestAltClickDetector(unittest.TestCase):
    def _det(self):
        return AltClickDetector(required_mask=MOD1_MASK)

    def test_alt_y_boton_izquierdo_devuelve_coordenadas(self):
        det = self._det()
        self.assertEqual(det.feed(MOD1_MASK | BUTTON1_MASK, 120, 40), (120, 40))

    def test_sin_alt_no_dispara(self):
        det = self._det()
        self.assertIsNone(det.feed(BUTTON1_MASK, 120, 40))

    def test_mantener_el_boton_no_repite(self):
        det = self._det()
        self.assertEqual(det.feed(MOD1_MASK | BUTTON1_MASK, 120, 40), (120, 40))
        self.assertIsNone(det.feed(MOD1_MASK | BUTTON1_MASK, 120, 40))
        # Soltar y volver a pulsar sí dispara otra vez.
        self.assertIsNone(det.feed(MOD1_MASK, 120, 40))
        self.assertEqual(det.feed(MOD1_MASK | BUTTON1_MASK, 200, 90), (200, 90))

    def test_pulsar_primero_y_alt_despues_no_dispara(self):
        det = self._det()
        self.assertIsNone(det.feed(BUTTON1_MASK, 10, 10))
        self.assertIsNone(det.feed(MOD1_MASK | BUTTON1_MASK, 10, 10))

    def test_el_aviso_salta_al_soltar_en_el_sitio(self):
        det = self._det()
        det.feed(MOD1_MASK | BUTTON1_MASK, 120, 40)
        # Botón mantenido: todavía no.
        self.assertIsNone(det.poll_release(MOD1_MASK | BUTTON1_MASK, 120, 40))
        # Botón soltado pero Alt aún mantenida: se espera (el doble clic
        # sintético llegará sin modificadores, limpio para la aplicación).
        self.assertIsNone(det.poll_release(MOD1_MASK, 121, 41))
        # Al soltar también Alt: ahora sí.
        self.assertEqual(det.poll_release(0, 121, 41), (120, 40))
        # Solo una vez.
        self.assertIsNone(det.poll_release(0, 121, 41))

    def test_si_no_sueltas_las_teclas_dispara_por_espera(self):
        det = AltClickDetector()  # Super+Alt por defecto
        det.feed(MOD4_MASK | MOD1_MASK | BUTTON1_MASK, 120, 40)
        self.assertIsNone(
            det.poll_release(MOD4_MASK | MOD1_MASK, 120, 40, now=100.0)
        )
        # Aún no: con los modificadores mantenidos el clic saldría contaminado.
        self.assertIsNone(
            det.poll_release(MOD4_MASK | MOD1_MASK, 120, 40, now=102.0)
        )
        # Pasada la espera máxima (5 s) dispara igualmente.
        self.assertEqual(
            det.poll_release(MOD4_MASK | MOD1_MASK, 120, 40, now=106.0),
            (120, 40),
        )

    def test_arrastrar_la_ventana_no_selecciona(self):
        det = self._det()
        det.feed(MOD1_MASK | BUTTON1_MASK, 120, 40)
        self.assertIsNone(det.poll_release(MOD1_MASK, 400, 300))
        # Y queda limpio: soltar otra vez no dispara nada.
        self.assertIsNone(det.poll_release(MOD1_MASK, 120, 40))

    def test_soltar_sin_alt_no_deja_pendiente(self):
        det = self._det()
        self.assertIsNone(det.feed(BUTTON1_MASK, 120, 40))
        self.assertIsNone(det.poll_release(0, 120, 40))

    def test_por_defecto_exige_super_mas_alt(self):
        det = AltClickDetector()  # Super+Alt: el gesto por defecto
        self.assertIsNone(det.feed(MOD1_MASK | BUTTON1_MASK, 120, 40))
        self.assertIsNone(det.feed(MOD1_MASK, 120, 40))  # soltar el botón
        self.assertEqual(
            det.feed(MOD4_MASK | MOD1_MASK | BUTTON1_MASK, 120, 40), (120, 40)
        )


class TestPickerHiloVivo(unittest.TestCase):
    def test_el_hilo_arranca_y_da_vueltas(self):
        # Regresión 2026-12-12: sin target=self._run el hilo moría al instante
        # y el selector nunca vivió (Ctrl+Alt+clic/ENTER nunca funcionaron).
        import os
        import time as _time

        from control_voz.manual_select import ManualWordPicker

        if not os.environ.get("DISPLAY"):
            self.skipTest("sin DISPLAY no hay X11 que probar")
        ticks = []
        p = ManualWordPicker(
            on_alt_click=lambda x, y: None,
            on_confirm=lambda: None,
            on_cancel=lambda: None,
            on_tick=lambda: ticks.append(1),
        )
        p.start()
        try:
            self.assertTrue(p.is_alive())
            self.assertTrue(p._ready.is_set())
            _time.sleep(0.4)
            self.assertGreater(len(ticks), 0)
        finally:
            p.stop()
        self.assertFalse(p.is_alive())


class TestCorreccionManual(unittest.TestCase):
    def _engine(self):
        events = []
        eng = VoiceEngine({}, events.append)
        eng.corrections = {}
        eng.typed = []
        eng.keys = []
        eng.grabs = []
        eng._type_text = lambda text, backspace=False: eng.typed.append((text, backspace))
        eng._send_key = lambda key: eng.keys.append(key)
        eng._correction_key_grab = lambda on: eng.grabs.append(on)
        eng._beep = lambda: None  # sin sonido en pruebas
        return eng, events

    def test_enmendar_por_voz_aprende_la_correccion(self):
        eng, events = self._engine()
        eng._select_last_word = lambda: "sotec"
        with mock.patch.object(engine, "add_correction", return_value={"sotec": "Abuelazo Tech"}) as learn:
            eng._emit_dictation_text("enmendar")
            self.assertTrue(eng._correcting)
            self.assertEqual(eng._correcting_wrong, "sotec")
            self.assertEqual(eng.grabs, [True])
            eng._emit_dictation_text("Abuelazo Tech")
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [True, False])
        self.assertEqual(eng.typed, [("Abuelazo Tech", False)])
        learn.assert_called_once_with("sotec", "Abuelazo Tech")
        self.assertTrue(any(e.kind == "notice" and "Aprendido" in e.text for e in events))

    def test_altclic_selecciona_la_palabra_y_entra_en_correccion(self):
        eng, events = self._engine()
        eng._read_primary_selection = lambda: "cadenlai"
        with mock.patch.object(engine.time, "sleep"), \
             mock.patch.object(engine.subprocess, "run") as run:
            eng.manual_word_at(120, 40)
        args = run.call_args[0][0]
        self.assertIn("xdotool", args[0])
        self.assertIn("mousemove", args)
        self.assertIn("120", args)
        # Sin verificación por Ctrl+Shift+flechas: en terminales no selecciona
        # palabras. Solo se usa el doble clic de la aplicación.
        self.assertEqual(eng.keys, [])
        self.assertTrue(eng._correcting)
        self.assertEqual(eng._correcting_wrong, "cadenlai")
        self.assertTrue(eng._correction_from_mouse)
        self.assertEqual(eng.grabs, [True])
        self.assertTrue(any("cadenlai" in e.text for e in events if e.kind == "notice"))

    def test_altclic_sin_palabra_no_entra_en_correccion(self):
        eng, _ = self._engine()
        eng._read_primary_selection = lambda: ""
        with mock.patch.object(engine.time, "sleep"), \
             mock.patch.object(engine.subprocess, "run"):
            eng.manual_word_at(5, 5)
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [])

    def test_altclic_con_dos_palabras_no_entra_en_correccion(self):
        # Regresión: triple clic seleccionaba «cadenlive comidda» (línea
        # entera en terminal) y se aprendía como clave del diccionario.
        eng, events = self._engine()
        eng._read_primary_selection = lambda: "cadenlive comidda"
        with mock.patch.object(engine.time, "sleep"), \
             mock.patch.object(engine.subprocess, "run"):
            eng.manual_word_at(5, 5)
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [])
        self.assertTrue(
            any("una sola palabra" in e.text for e in events if e.kind == "notice")
        )

    def test_enter_tras_escribir_aprende_y_no_deja_salto(self):
        eng, _ = self._engine()
        eng._begin_correction("cadenlai")
        eng.touch_correction(typed=True)
        eng._read_typed_word = lambda: "kdenlive"
        with mock.patch.object(engine, "add_correction", return_value={}) as learn:
            eng.confirm_correction_manual()
        learn.assert_called_once_with("cadenlai", "kdenlive")
        self.assertEqual(eng.keys, [])  # sin BackSpace: nunca borra si hubo tecleo
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [True, False])

    def test_enter_usa_el_texto_capturado_por_el_selector(self):
        # En Wave/OpenCode (TUI) Shift+Left no crea selección copiable: el
        # selector captura las teclas y ENTER debe aprender con eso, sin
        # intentar leer la aplicación.
        eng, _ = self._engine()
        eng._begin_correction("cadenlai")
        eng.touch_correction(True, "Kdenlive")
        eng._read_typed_word = lambda: (_ for _ in ()).throw(AssertionError)
        with mock.patch.object(engine, "add_correction", return_value={}) as learn:
            eng.confirm_correction_manual()
        learn.assert_called_once_with("cadenlai", "Kdenlive")
        self.assertEqual(eng.keys, [])  # nunca borra si hubo tecleo
        self.assertEqual(eng._typed_buffer, "")
        self.assertFalse(eng._correcting)

    def test_buffer_tecleado_se_limpia_al_empezar_otra_correccion(self):
        eng, _ = self._engine()
        eng._begin_correction("uno")
        eng.touch_correction(True, "algo")
        eng._begin_correction("dos")
        self.assertEqual(eng._typed_buffer, "")

    def test_backspace_en_el_buffer_actualiza_lo_capturado(self):
        eng, _ = self._engine()
        eng._begin_correction("cadena")
        eng.touch_correction(True, "Kdenliv")
        eng.touch_correction(False, "Kdenlive")
        eng._read_typed_word = lambda: ""
        with mock.patch.object(engine, "add_correction", return_value={}) as learn:
            eng.confirm_correction_manual()
        learn.assert_called_once_with("cadena", "Kdenlive")

    def test_primaria_rancia_qt_no_borra_la_letra_final(self):
        # Kdenlive (Qt): tras escribir «Kdenlive» encima, la primaria sigue
        # guardando «cadena». Sin la marca de tecleo, confirmar borraba la
        # «e» final creyendo que no se había escrito nada.
        eng, _ = self._engine()
        eng._read_primary_selection = lambda: "cadena"  # primaria rancia
        eng._begin_correction("cadena")
        eng.touch_correction(typed=True)  # el selector vio el tecleo
        eng._read_typed_word = lambda: "Kdenlive"
        with mock.patch.object(engine, "add_correction", return_value={}) as learn:
            eng.confirm_correction_manual()
        learn.assert_called_once_with("cadena", "Kdenlive")
        self.assertEqual(eng.keys, [])  # sin BackSpace

    def test_enter_sin_escribir_borra_el_fragmento(self):
        eng, events = self._engine()
        eng._read_primary_selection = lambda: "sotec"
        eng._begin_correction("sotec")
        with mock.patch.object(engine, "add_correction") as learn:
            eng.confirm_correction_manual()
        learn.assert_not_called()
        self.assertEqual(eng.keys, ["BackSpace"])
        self.assertFalse(eng._correcting)
        self.assertTrue(any(e.kind == "notice" and "Borrada" in e.text for e in events))

    def test_confirmare_transcrito_cuenta_como_confirmar(self):
        # En vivo llegó «confirmare» (con e final) y se escribió como texto
        # aprendiendo basura («cadenlive ⇒ Confirmare»). Debe casar igual.
        eng, _ = self._engine()
        eng._begin_correction("cadenlive")
        eng.touch_correction(typed=True)
        eng._read_typed_word = lambda: "Kdenlive"
        with mock.patch.object(engine, "add_correction", return_value={}) as learn:
            eng._emit_dictation_text("Confirmare")
        learn.assert_called_once_with("cadenlive", "Kdenlive")
        self.assertEqual(eng.typed, [])  # nada escrito como dictado

    def test_confirmar_por_voz_aprende_tras_escribir(self):
        eng, _ = self._engine()
        eng._begin_correction("cadenlai")
        eng.touch_correction(typed=True)
        eng._read_typed_word = lambda: "kdenlive"
        with mock.patch.object(engine, "add_correction", return_value={}) as learn:
            eng._emit_dictation_text("confirmar")
        learn.assert_called_once_with("cadenlai", "kdenlive")
        self.assertFalse(eng._correcting)

    def test_cancelar_por_voz_sale_sin_cambiar(self):
        eng, events = self._engine()
        eng._begin_correction("sotec")
        with mock.patch.object(engine, "add_correction") as learn:
            eng._emit_dictation_text("cancelar")
        learn.assert_not_called()
        self.assertEqual(eng.keys, ["Right"])  # colapsa, no borra
        self.assertEqual(eng.typed, [])
        self.assertFalse(eng._correcting)
        self.assertTrue(any("cancelada" in e.text.lower() for e in events if e.kind == "notice"))

    def test_borrar_por_voz_elimina_el_fragmento(self):
        eng, events = self._engine()
        eng._begin_correction("sotec")
        with mock.patch.object(engine, "add_correction") as learn:
            eng._emit_dictation_text("borrar")
        learn.assert_not_called()
        self.assertEqual(eng.keys, ["BackSpace"])
        self.assertFalse(eng._correcting)
        self.assertTrue(any(e.kind == "notice" and "Borrada" in e.text for e in events))

    def test_escape_cancela_sin_aprender(self):
        eng, _ = self._engine()
        eng._begin_correction("sotec")
        with mock.patch.object(engine, "add_correction") as learn:
            eng.cancel_correction_manual()
        learn.assert_not_called()
        self.assertEqual(eng.keys, ["Right"])
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [True, False])

    def test_continuar_suelta_enter_escape(self):
        eng, _ = self._engine()
        eng._select_last_word = lambda: "sotec"
        eng._emit_dictation_text("enmendar")
        eng._emit_dictation_text("continuar")
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [True, False])

    def test_cirilico_se_escribe_en_latino(self):
        eng, _ = self._engine()
        eng._emit_dictation_text("Амплиар")  # «ampliar» oído en cirílico
        self.assertEqual(eng.typed, [("Ampliar ", False)])
        self.assertFalse(any("\u0400" <= ch <= "\u04FF" for ch, _ in eng.typed for ch in ch))

    def test_escribir_a_mano_renueva_el_plazo(self):
        eng, _ = self._engine()
        eng._begin_correction("cadena")
        eng._correcting_since = time.monotonic() - 1000  # plazo ya vencido...
        eng.touch_correction()  # ...pero hay actividad de teclado: se renueva
        self.assertFalse(eng.expire_correction_if_stale())
        self.assertTrue(eng._correcting)

    def test_correccion_olvidada_caduca_y_el_dictado_sigue_normal(self):
        eng, events = self._engine()
        eng._begin_correction("bien")
        eng._correcting_since = time.monotonic() - 1000  # como si llevara parada
        eng._emit_dictation_text("hola mundo")
        # Primero colapsa la selección vieja (Right) y luego dicta normal:
        # nada de comerse el segmento como «corrección» de «bien».
        self.assertEqual(eng.keys[0], "Right")
        self.assertEqual(eng.typed, [("hola mundo ", False)])
        self.assertFalse(eng._correcting)
        self.assertEqual(eng.grabs, [True, False])
        self.assertTrue(any("sin usar" in e.text for e in events if e.kind == "notice"))

    def test_frase_larga_no_reemplaza_ni_aprende(self):
        # Regresión: una explicación dicha durante la corrección se guardaba
        # como «palabra buena» (cadenlive => «Un último intento...»).
        eng, events = self._engine()
        eng._begin_correction("cadenlive")
        frase = "Un último intento si no quedará para mañana porque ya es tarde"
        with mock.patch.object(engine, "add_correction") as learn:
            eng._emit_dictation_text(frase)
        learn.assert_not_called()
        self.assertTrue(eng._correcting)  # la corrección sigue esperando
        self.assertEqual(eng.typed, [])
        self.assertTrue(
            any("palabra correcta" in e.text for e in events if e.kind == "notice")
        )

    def test_learn_rechaza_frases(self):
        eng, events = self._engine()
        with mock.patch.object(engine, "add_correction") as learn:
            eng._learn_correction("palabra", "Un último intento, si no quedará para mañana")
        learn.assert_not_called()
        self.assertTrue(
            any("No se aprendió" in e.text for e in events if e.kind == "notice")
        )

    def test_confirm_sin_tecleo_y_seleccion_cambiada_no_borra(self):
        eng, events = self._engine()
        eng._read_primary_selection = lambda: "otra"
        eng._begin_correction("cadena")
        eng.confirm_correction_manual()
        self.assertEqual(eng.keys, ["Right"])  # nunca BackSpace
        self.assertFalse(eng._correcting)
        self.assertTrue(
            any("sin cambios" in e.text for e in events if e.kind == "notice")
        )

    def test_confirm_tecleado_sin_lectura_no_borra_ni_aprende(self):
        eng, events = self._engine()
        eng._read_primary_selection = lambda: "cadena"
        eng._begin_correction("cadena")
        eng.touch_correction(typed=True)
        eng._read_typed_word = lambda: ""
        with mock.patch.object(engine, "add_correction") as learn:
            eng.confirm_correction_manual()
        learn.assert_not_called()
        self.assertEqual(eng.keys, [])
        self.assertFalse(eng._correcting)
        self.assertTrue(
            any("No pude leer" in e.text for e in events if e.kind == "notice")
        )

    def test_leer_palabra_tecleada_usa_el_portapapeles(self):
        eng, _ = self._engine()
        eng._copy_shortcut = lambda: "ctrl+c"
        eng._send_key_repeat = lambda *a, **k: None
        eng._write_clipboard = lambda text: True
        eng._read_clipboard = lambda: "texto previo Kdenlive"
        with mock.patch.object(engine.time, "sleep"):
            self.assertEqual(eng._read_typed_word(), "Kdenlive")
        self.assertIn("ctrl+c", eng.keys)
        self.assertEqual(eng.keys[-1], "Right")  # colapsa la selección

    def test_una_sola_palabra_en_la_seleccion(self):
        self.assertEqual(VoiceEngine._word_from_selection("Kdenlive. "), "Kdenlive")
        self.assertEqual(VoiceEngine._word_from_selection("Kdenlive comidda"), "")
        self.assertEqual(VoiceEngine._word_from_selection("   "), "")

    def test_seguimiento_de_la_ultima_palabra_escrita(self):
        eng, _ = self._engine()
        eng._remember_written("Hola mundo ")
        self.assertEqual(eng._tracked_last_word(), ("mundo", 1))
        eng._remember_written("Kdenlive", backspace=True)
        # El BackSpace quita el espacio final: ahora la palabra acaba el texto.
        self.assertEqual(eng._tracked_last_word(), ("mundoKdenlive", 0))
        eng._remember_written(" ")
        self.assertEqual(eng._tracked_last_word(), ("mundoKdenlive", 1))


if __name__ == "__main__":
    unittest.main()
