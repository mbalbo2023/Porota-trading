"""Read-only compatibility for historical SRE proposals.
    
RC6 permits deployments only through protected GitHub Actions Deploy V2.
This legacy module cannot apply patches, execute proposal code, create
rollback backups, transmit confirmation tokens, or write proposal files.
Existing JSON proposals remain readable; new work belongs in branch/PR.
"""
from __future__ import annotations

import json
import logging
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger("sre_deploy")
PROPOSALS_DIR = os.getenv("PROPOSALS_DIR", "./data/proposals")
BACKUP_DIR = os.getenv("SRE_BACKUP_DIR", "./data/sre_backups")
CRITICIDADES = ("BAJA", "MEDIA", "ALTA", "CRITICA")
_REASON = "LEGACY_SRE_DEPLOY_DISABLED_USE_GITHUB_DEPLOY_V2"
_MESSAGE = "Propuestas históricas de solo lectura. Los cambios requieren branch, PR y Deploy V2; sin rollback."


@dataclass
class Propuesta:
    id: str
    titulo: str
    descripcion: str
    archivos_afectados: List[str]
    criticidad: str = "MEDIA"
    requiere_reinicio: bool = True
    origen: str = "motor_sre"
    creada: str = ""
    # Lo que completa la evaluación con IA:
    factible: Optional[bool] = None
    impacto: str = ""
    riesgos: str = ""
    confianza: float = 0.0
    evaluada: str = ""
    # Lo que completa el ciclo de aplicación:
    estado: str = "PENDIENTE"   # PENDIENTE | EVALUADA | ENCOLADA | APLICADA | REVERTIDA | RECHAZADA
    resultado_autotest: str = ""
    motivo_falla: str = ""
    backup_id: str = ""


def condiciones_de_aplicacion(ahora: Optional[datetime] = None) -> dict:
    ahora = ahora or datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))
    return {"puede_aplicar": False, "bloqueos": [_MESSAGE],
            "reason": _REASON, "verificado": ahora.isoformat(timespec="seconds")}


def _blocked():
    return {"ok": False, "reason": _REASON, "motivo": _MESSAGE,
            "detalle": _MESSAGE, "etapa": "autoridad"}


def evaluar_con_ia(propuesta: Propuesta, gemini_engine, contenido_parche: str = "") -> Propuesta:
    # No model call or file write in the retired control plane.
    propuesta.factible = False
    propuesta.confianza = 0.0
    propuesta.impacto = _MESSAGE
    propuesta.riesgos = _REASON
    return propuesta


def autotest(propuesta: Propuesta, raiz: str = ".") -> dict:
    return {**_blocked(), "pasos": []}


def _aplicar_parche(propuesta: Propuesta, raiz: str) -> bool:
    return False


def crear_respaldo(propuesta: Propuesta, raiz: str = ".") -> str:
    raise RuntimeError(_REASON)


def revertir(backup_id: str, raiz: str = ".") -> dict:
    return _blocked()


def aplicar(propuesta: Propuesta, notifier=None, raiz: str = ".") -> dict:
    return _blocked()


def encolar_para_confirmacion(propuesta: Propuesta, notifier=None) -> dict:
    return {**_blocked(), "condiciones": condiciones_de_aplicacion()}


def validar_confirmacion(codigo: str) -> Optional[str]:
    return None


def guardar(propuesta: Propuesta) -> None:
    raise RuntimeError(_REASON)


def listar() -> List[dict]:
    """Read historical proposals only; do not follow directory/file symlinks."""
    if not os.path.isdir(PROPOSALS_DIR) or os.path.islink(PROPOSALS_DIR):
        return []
    propuestas = []
    for nombre in os.listdir(PROPOSALS_DIR):
        folder = os.path.join(PROPOSALS_DIR, nombre)
        ruta = os.path.join(folder, "propuesta.json")
        if os.path.islink(folder) or os.path.islink(ruta) or not os.path.isfile(ruta):
            continue
        try:
            fd = os.open(ruta, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "r", encoding="utf-8") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    continue
                row = json.load(f)
            if isinstance(row, dict):
                propuestas.append(row)
        except (OSError, ValueError, UnicodeError) as exc:
            logger.warning("Propuesta histórica ilegible: %s", type(exc).__name__)
    return sorted(propuestas, key=lambda p: str(p.get("creada", "")), reverse=True)
