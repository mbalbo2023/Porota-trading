"""Provider-independent redaction; historical c_ppi_client guarantees preserved."""
import os
import re
from typing import Optional

# ============================================================================
# NUEVO EN v12.0 — Ofuscación de secretos en logs/notificaciones
# ============================================================================
# CORRECCIÓN v12.0 (Instrucción 7 / Auditoría v10.5, hallazgo "Gestión de
# Secretos en Memoria" + Auditoría v11, hallazgo CRÍTICO "Gestión de Secretos
# y Rotación de Tokens JWT"): cualquier texto que se vuelque a logs o a
# notificaciones (Telegram/WhatsApp) puede terminar incluyendo, sin querer,
# el JWT completo si algún error de la librería oficial imprime el objeto
# response entero (headers incluidos) en su mensaje de excepción. Esta
# función se aplica en el borde de salida (logger y notifier), nunca en el
# borde de entrada, así el resto del código sigue trabajando con el valor
# real sin fricción.
_JWT_PATTERN = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")

# BUG REAL CORREGIDO EN v15.0 (hallazgo propio, no reportado por ninguna
# auditoría externa — la auditoría de v14 apuntó al archivo equivocado)
# ---------------------------------------------------------------------------
# En v12/v13/v14 esta constante existía, con este mismo nombre, y NUNCA se
# usaba: la única sustitución que hacía obfuscate_secret() era la de
# _JWT_PATTERN. Consecuencia concreta: un JWT de PPI salía ofuscado, pero
# el API Secret de PPI, la GEMINI_API_KEY (formato AIza..., que NO tiene
# la estructura de tres partes de un JWT) y el token de Telegram (formato
# 123456789:AAxxxx) salían EN TEXTO PLANO por cualquier camino que pasara
# por logger/notifier — que es exactamente cómo terminaron transcriptas en
# el informe de auditoría de la v13. El código "tenía" la protección
# escrita pero no conectada.
#
# La corrección tiene tres capas, de la más precisa a la más general:
#   1) Patrones específicos de cada credencial que este proyecto maneja.
#   2) Enmascarado por VALOR: cualquier texto que coincida exactamente con
#      el valor de una variable de entorno sensible se reemplaza, sin
#      importar su forma. Es la capa que realmente cierra el agujero,
#      porque no depende de adivinar el formato del secreto.
#   3) El patrón genérico de string largo tipo base64, como último recurso.
# ---------------------------------------------------------------------------
_GEMINI_KEY_PATTERN = re.compile(r"AIza[A-Za-z0-9_\-]{30,}")
_TELEGRAM_TOKEN_PATTERN = re.compile(r"\b\d{8,12}:[A-Za-z0-9_\-]{30,}\b")
_BEARER_PATTERN = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-]{20,})")
_APIKEY_PATTERN = re.compile(r"\b[A-Za-z0-9+/=]{32,}\b")

# Nombres de variables de entorno cuyo VALOR nunca debe aparecer en un log.
_SENSITIVE_ENV_HINTS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASS", "CREDENTIAL", "AUTH")

MASK_LABEL = "[OFUSCADO]"


def _mask_token(token: str) -> str:
    if len(token) <= 12:
        return "***" + MASK_LABEL
    return f"{token[:6]}…{token[-4:]}{MASK_LABEL}"


def _sensitive_env_values() -> list:
    """Valores concretos de las variables sensibles del entorno, ordenados de
    más largo a más corto (para que un secreto que contiene a otro se
    reemplace primero y no queden fragmentos sueltos)."""
    valores = []
    for k, v in os.environ.items():
        if not v or len(v) < 8:
            continue
        if any(h in k.upper() for h in _SENSITIVE_ENV_HINTS):
            valores.append(v)
    return sorted(set(valores), key=len, reverse=True)


def obfuscate_secret(text: Optional[str]) -> str:
    """Reemplaza JWTs, API keys, tokens y cualquier valor de variable de
    entorno sensible por una versión truncada (primeros 6 + últimos 4
    caracteres) antes de loguear o notificar. No modifica el valor real
    usado para autenticar — solo lo que se imprime."""
    if not text:
        return ""
    s = str(text)

    def _mask(match: "re.Match") -> str:
        return _mask_token(match.group(0))

    # Capa 1 — formatos conocidos.
    s = _JWT_PATTERN.sub(_mask, s)
    s = _GEMINI_KEY_PATTERN.sub(_mask, s)
    s = _TELEGRAM_TOKEN_PATTERN.sub(_mask, s)
    s = _BEARER_PATTERN.sub(lambda m: m.group(1) + _mask_token(m.group(2)), s)

    # Capa 2 — enmascarado por valor exacto (la que cierra el agujero real).
    for valor in _sensitive_env_values():
        if valor in s:
            s = s.replace(valor, _mask_token(valor))

    # Capa 3 — red de arrastre para strings largos tipo base64 que no
    # matchearon nada de lo anterior. Se aplica último y con un umbral alto
    # (32 caracteres) para no destrozar hashes, IDs de orden o tracebacks
    # legítimos, que es el motivo por el que este patrón estaba desactivado.
    s = _APIKEY_PATTERN.sub(_mask, s)
    return s


def sanitize_env_dump(env_dict: dict) -> dict:
    """Sanitiza un diccionario ENTERO por nombre de clave. Es la función que
    proponía la auditoría de v14 para aa_env_guard.py, implementada acá (en
    el módulo que ya era dueño de la ofuscación) y exportada para que la usen
    m_introspection_engine.py, aa_env_guard.py y el panel web. Enmascara por
    nombre de clave Y por valor, así que cubre tanto {'GEMINI_API_KEY': ...}
    como {'headers': {'Authorization': 'Bearer ...'}} anidado en un repr."""
    limpio = {}
    for k, v in (env_dict or {}).items():
        if any(h in str(k).upper() for h in _SENSITIVE_ENV_HINTS):
            limpio[k] = "***MASKED***"
        else:
            limpio[k] = obfuscate_secret(str(v)) if v is not None else None
    return limpio

def redact_diagnostic_text(value: str) -> str:
    """Export boundary: remove whole matches rather than preserving fragments."""
    s = str(value)
    # Historical exact-value protection, applied FIRST and also to short
    # explicitly configured values; this export never needs credential fragments.
    values = {v for k, v in os.environ.items() if v and
              any(h in k.upper() for h in _SENSITIVE_ENV_HINTS)}
    if values:
        # One nonrecursive substitution; a short secret cannot repeatedly
        # expand a marker created by a previous replacement.
        exact = re.compile("|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)))
        s = exact.sub(MASK_LABEL, s)
    for pattern in (_JWT_PATTERN, _GEMINI_KEY_PATTERN, _TELEGRAM_TOKEN_PATTERN, _APIKEY_PATTERN):
        s = pattern.sub(MASK_LABEL, s)
    return _BEARER_PATTERN.sub(lambda m: m.group(1) + MASK_LABEL, s)
