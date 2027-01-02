"""Regression: dashboard authentication is total over Unicode text, fail-closed."""

import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch


class DashboardAuthUnicodeTests(unittest.TestCase):
    def setUp(self):
        self.token = "T" * 40
        self.password = "sandbox-password"
        settings = {
            "DASHBOARD_USER": "porota",
            "DASHBOARD_PASSWORD_HASH": "",
            "DASHBOARD_PASSWORD": self.password,
            "DASHBOARD_ACCESS_TOKEN": self.token,
            "ENVIRONMENT": "SANDBOX",
            "DASHBOARD_SESSION_HOURS": "1",
            "DASHBOARD_MAX_LOGIN_ATTEMPTS": "2",
            "DASHBOARD_LOCKOUT_MINUTES": "15",
            "DASHBOARD_SESSION_STORE": "",
        }
        # Load fresh isolated module, leaving the ordinary dashboard module,
        # process environment, secrets and on-disk sessions untouched.
        source = Path(__file__).resolve().parents[1] / "ay_dashboard_auth.py"
        spec = importlib.util.spec_from_file_location("_dashboard_auth_unicode_test", source)
        self.auth = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, settings):
            spec.loader.exec_module(self.auth)

    def test_mismatched_unicode_token_denied_at_both_active_gates(self):
        # The dispatcher checks token_valido before its route exception
        # handling; _check_auth then calls autorizado to gate protected data.
        for supplied in ("inválido", "🔒", "\ufffd"):
            with self.subTest(supplied=supplied):
                self.assertFalse(self.auth.token_valido(supplied))
                self.assertIsNone(self.auth.crear_sesion_desde_token(supplied))
                self.assertFalse(self.auth.autorizado(parametro=supplied))
                self.assertFalse(self.auth.autorizado(encabezado="Bearer " + supplied))
        self.assertEqual(self.auth._sesiones, {})

    def test_wrong_unicode_user_with_hash_counts_failures_and_locks(self):
        self.auth.PASSWORD_HASH = self.auth.hashear(self.password)
        self.auth.PASSWORD_PLANA = ""
        with patch.object(self.auth, "verificar_hash", wraps=self.auth.verificar_hash) as verify:
            self.assertIsNone(self.auth.login("intrúso", self.password, origen="unit"))
            self.assertIsNone(self.auth.login("intrúso", self.password, origen="unit"))
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(len(self.auth._intentos["unit"]), 2)
            self.assertIsNone(self.auth.login("porota", self.password, origen="unit"))
            self.assertEqual(verify.call_count, 2)
        self.assertEqual(self.auth._sesiones, {})

    def test_wrong_unicode_plaintext_password_also_counts_failures(self):
        self.assertIsNone(self.auth.login("porota", "incorrectá", origen="unit"))
        self.assertEqual(len(self.auth._intentos["unit"]), 1)
        self.assertEqual(self.auth._sesiones, {})

    def test_exact_unicode_sandbox_credentials_without_normalization(self):
        self.auth.USUARIO = "porotá"
        self.auth.PASSWORD_PLANA = "contraseña ñ"
        self.assertIsNone(self.auth.login("porota\u0301", self.auth.PASSWORD_PLANA, origen="unit"))
        self.assertIsNone(self.auth.login("porotá", "contrasen\u0303a ñ", origen="other"))
        # Preserve existing username trim and successful login behavior.
        session = self.auth.login(" porotá ", self.auth.PASSWORD_PLANA, origen="ok")
        self.assertTrue(self.auth.sesion_valida(session))
        self.assertTrue(self.auth.autorizado(cookie=session))

    def test_exact_configured_unicode_token_uses_existing_trim_semantics(self):
        self.auth.TOKEN_BEARER = "token-ñ-" + self.token
        self.assertFalse(self.auth.token_valido("token-n\u0303-" + self.token))
        self.assertTrue(self.auth.token_valido(" " + self.auth.TOKEN_BEARER + " "))
        self.assertTrue(self.auth.autorizado(parametro=self.auth.TOKEN_BEARER))
        self.assertTrue(self.auth.autorizado(encabezado="bearer " + self.auth.TOKEN_BEARER))

    def test_ascii_paths_and_password_whitespace_unchanged(self):
        self.assertFalse(self.auth.token_valido(None))
        self.assertFalse(self.auth.token_valido(""))
        self.assertFalse(self.auth.autorizado(encabezado="Basic " + self.token))
        self.assertFalse(self.auth.autorizado(parametro=self.token + "x"))
        self.assertTrue(self.auth.autorizado(encabezado="Bearer " + self.token))
        self.assertIsNone(self.auth.login("porota", self.password + " ", origen="unit"))
        session = self.auth.login(" porota ", self.password, origen="unit")
        self.assertTrue(self.auth.sesion_valida(session))
        self.assertNotIn("unit", self.auth._intentos)
        self.auth.cerrar_sesion(session)
        self.assertFalse(self.auth.sesion_valida(session))

    def test_non_utf8_surrogate_rejected_without_raising(self):
        # Internal callers may construct a str not representable as UTF-8.
        self.assertFalse(self.auth.token_valido("\ud800"))
        self.assertFalse(self.auth.autorizado(parametro="\ud800"))
        self.assertIsNone(self.auth.login("\ud800", self.password, origen="unit"))
        self.assertEqual(len(self.auth._intentos["unit"]), 1)
        self.assertEqual(self.auth._sesiones, {})


if __name__ == "__main__":
    unittest.main()
