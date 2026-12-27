"""Read-only, bounded analytics receipt of the downstream SHADOW follower.

No PAPER scheduler-chain, private learner journal, operational selection or
provider is read here. The producer's captured prefix is not coverage.
"""
from datetime import date
import json
import os
from pathlib import Path
import re
import stat

from co_market_sessions_hf6 import byma_paper_spot_phase, TZ
from rc6_dynamic_universe.common import digest, stamp

from .components import definition_list, e, fields

FILE = "deferred-learning-status.json"
SCHEMA = "rc6.shadow-deferred-learning-status.v1"
LIMIT = 8192
STATES = frozenset(("DEFERRED_" + x) for x in (
    "OPEN_INCUMBENT_OR_UNAVAILABLE", "STATUS_UNAVAILABLE", "BACKLOG", "PREFIX_REPLAYED",
    "CAPTURE_UNRESOLVED", "CUT_GAP", "CLOSE_BRIDGED", "CLOSE_BACKLOG", "CLOSE_INCOMPLETE",
    "CLOSE_SEAL_UNVERIFIED", "CLOSE_UNVERIFIED", "POSTCLOSE_GUARD", "PRIOR_RELEASE_EPOCH_UNRESOLVED",
    "PRIOR_EPOCH_UNRESOLVED", "HANDOFF_READY", "EPOCH_OWNER_UNVERIFIED", "CLOSE_CHECKPOINT_OWNER_UNVERIFIED",
    "EPOCH_RETENTION_LIMIT", "CLOSE_EVALUATOR_CONFIG_CHANGED", "INCUMBENT_HANDOFF_REQUIRED", "NOT_ACTIVE"))
STATUS_TEXT = {
    "DEFERRED_BACKLOG": "Hay cortes capturados pendientes de procesamiento.",
    "DEFERRED_PREFIX_REPLAYED": "Se procesó el prefijo capturado; no prueba que todos los cortes planificados existan.",
    "DEFERRED_CAPTURE_UNRESOLVED": "Quedó una captura sin resolver; no se salta la secuencia.",
    "DEFERRED_CUT_GAP": "Existe un hueco en las secuencias capturadas.",
    "DEFERRED_CLOSE_BRIDGED": "El productor acredita una conciliación al cierre del prefijo y conserva su reloj efectivo.",
    "DEFERRED_CLOSE_INCOMPLETE": "El cierre no acredita todo el prefijo planificado.",
    "DEFERRED_CLOSE_BACKLOG": "La conciliación al cierre espera capturas pendientes o no resueltas.",
    "DEFERRED_CLOSE_SEAL_UNVERIFIED": "No se acredita el sello de cierre requerido para conciliar.",
    "DEFERRED_INCUMBENT_HANDOFF_REQUIRED": "Hace falta el traspaso del estado del aprendizaje anterior.",
    "DEFERRED_HANDOFF_READY": "Está preparado el traspaso; no acredita captura o procesamiento.",
    "DEFERRED_EPOCH_RETENTION_LIMIT": "Se alcanzó el límite de épocas retenidas; hace falta custodia archivística.",
    "DEFERRED_PRIOR_RELEASE_EPOCH_UNRESOLVED": "Una época de otro release sigue sin conciliar.",
    "DEFERRED_POSTCLOSE_GUARD": "La seguridad de poscierre impide continuar la conciliación en este momento.",
}
COUNT_FIELDS = ("captured", "processed", "backlog", "bytes", "expanded_bytes", "payload_limit_bytes",
                "free_bytes", "free_floor_bytes", "planned_base", "last_planned_sequence",
                "unresolved_sequence", "processed_this_drain", "retained_epochs", "retained_epoch_limit",
                "retained_physical_bytes")
CLOCKS = ("selector_as_of", "oldest_unprocessed_at", "effective_as_of")


def _unknown(reason, **observed):
    return {"state": "NO_VERIFICADO", "reason": reason, **observed}


def _unique(items):
    result={}
    for key,value in items:
        if key in result:
            raise ValueError("DEFERRED_STATUS_DUPLICATE_FIELD")
        result[key]=value
    return result


def _read(root):
    # Same immutable envelope as EvidenceFiles, but open the fixed file with
    # O_NONBLOCK/O_NOFOLLOW to keep a malformed FIFO or alias from hanging HTTP.
    root=Path(root).absolute()
    if any(p.is_symlink() for p in (root,*root.parents)):
        raise ValueError("DEFERRED_STATUS_DIRECTORY_INVALID")
    directory=os.open(root,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd=os.open(FILE,os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=directory)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not 0<info.st_size<=LIMIT:
                raise ValueError("DEFERRED_STATUS_FILE_INVALID")
            raw=stream.read(LIMIT+1)
        if len(raw)>LIMIT:
            raise ValueError("DEFERRED_STATUS_FILE_INVALID")
        receipt=json.loads(raw,object_pairs_hook=_unique)
        if (not isinstance(receipt,dict) or set(receipt)!={"payload","digest"}
                or not isinstance(receipt["payload"],dict) or digest(receipt["payload"])!=receipt["digest"]):
            raise ValueError("DEFERRED_STATUS_DIGEST_MISMATCH")
        return receipt["payload"]
    finally:
        os.close(directory)


def read_deferred_status(root, *, as_of, expected_source_identity):
    try:
        now=stamp(as_of)
        receipt=_read(root)
        release,tree=os.getenv("POROTA_BUILD_SHA",""),os.getenv("POROTA_CANDIDATE_TREE_SHA","")
        if (receipt.get("schema")!=SCHEMA or not re.fullmatch(r"[0-9a-f]{40}",release)
                or not re.fullmatch(r"[0-9a-f]{40}",tree) or receipt.get("source_sha")!=release
                or receipt.get("source_tree")!=tree):
            return _unknown("El recibo SHADOW no corresponde al release instalado.")
        if (receipt.get("mode")!="SHADOW" or receipt.get("entry_authority") is not False
                or receipt.get("decision_effect")!="NONE"
                or type(receipt.get("real_orders_sent")) is not int or receipt["real_orders_sent"]!=0
                or type(receipt.get("provider_requests")) is not int or receipt["provider_requests"]!=0
                or receipt.get("scope")!="PLANNED_CAPTURED_PREFIX_NOT_COMPLETE_UNIVERSE"):
            return _unknown("El recibo no acredita su alcance SHADOW sin autoridad de entrada.")
        status=receipt.get("status")
        phase=receipt.get("phase")
        at=stamp(receipt["as_of"])
        if status not in STATES or phase not in ("OPEN","CLOSED") or at>now:
            return _unknown("El estado o reloj del recibo SHADOW no es verificable.")
        observed={"producer_status":status,"producer_explanation":STATUS_TEXT.get(status, "Consultar el motivo y el reloj declarados por el productor."),
                  "phase":phase,"as_of":at.isoformat()}
        identity=receipt.get("source_identity")
        session=receipt.get("session")
        if (not isinstance(expected_source_identity,str) or not re.fullmatch(r"[0-9a-f]{64}",expected_source_identity)
                or identity!=expected_source_identity or not isinstance(session,str)):
            return _unknown("El recibo del productor no acredita correspondencia con esta base PAPER.",
                            **observed)
        day=date.fromisoformat(session)
        now_day=now.astimezone(TZ).date()
        if (day.isoformat()!=session or day>now_day or day>at.astimezone(TZ).date()
                or (phase=="OPEN" and day!=at.astimezone(TZ).date())):
            return _unknown("La sesión del recibo SHADOW no es verificable.", **observed)
        counts={}
        for name in COUNT_FIELDS:
            value=receipt.get(name)
            if value is not None and (type(value) is not int or not 0<=value<2**63):
                return _unknown("Los contadores del recibo SHADOW no son verificables.", **observed)
            counts[name]=value
        captured,processed,backlog=(counts[k] for k in ("captured","processed","backlog"))
        if any(v is not None for v in (captured,processed,backlog)):
            if any(v is None for v in (captured,processed,backlog)) or processed>captured or backlog!=captured-processed:
                return _unknown("Los contadores de captura y procesamiento no concilian.", **observed)
        base,last=counts["planned_base"],counts["last_planned_sequence"]
        if base is not None and last is not None and captured is not None and last!=base+captured:
            return _unknown("Los contadores del prefijo planificado no concilian.", **observed)
        clocks={}
        for name in CLOCKS:
            if receipt.get(name) is not None:
                value=stamp(receipt[name])
                if value>at:
                    return _unknown("Un reloj de aprendizaje es posterior al recibo.", **observed)
                clocks[name]=value.isoformat()
        unresolved=counts["unresolved_sequence"]
        if (status=="DEFERRED_CLOSE_BRIDGED" and
                (phase!="CLOSED" or backlog!=0 or unresolved is not None or "effective_as_of" not in clocks)
                or status=="DEFERRED_PREFIX_REPLAYED" and (backlog!=0 or unresolved is not None)
                or status=="DEFERRED_BACKLOG" and (backlog is None or backlog<=0)
                or status=="DEFERRED_CAPTURE_UNRESOLVED" and unresolved is None):
            return _unknown("El estado declarado no concilia con sus propios contadores o relojes.", **observed)
        reason=receipt.get("unresolved_reason")
        if reason is not None and (not isinstance(reason,str) or re.fullmatch(r"DEFERRED_[A-Z_]{1,70}",reason) is None):
            return _unknown("El motivo del intento no es verificable.", **observed)
        custody=receipt.get("archive_custody_required")
        if custody is not None and type(custody) is not bool:
            return _unknown("El estado de custodia no es verificable.", **observed)
        current=phase=="OPEN" and byma_paper_spot_phase(now)=="OPEN" and day==now_day and (now-at).total_seconds()<=120
        # A CLOSED receipt is always historical, even if published seconds ago.
        return {"state":"CURRENT_RECEIPT" if current else "HISTORICAL_RECEIPT",
                **observed,"session":session,**counts,**clocks,"unresolved_reason":reason,
                "archive_custody_required":custody,"current_receipt":current}
    except FileNotFoundError:
        return _unknown("El aprendizaje diferido todavía no publicó un recibo verificable.")
    except (OSError,ValueError,TypeError,AttributeError,KeyError,OverflowError,RecursionError):
        return _unknown("No se acredita el recibo limitado de aprendizaje diferido.")


def render_deferred_status(p):
    if p.market_provider!="IOL_REST":
        return ""
    report=read_deferred_status(p.shadow_root,as_of=p.now,expected_source_identity=p.paper_selection_source_identity)
    if report["state"]=="NO_VERIFICADO":
        scope="Sin evidencia verificable para estos contadores. No se infiere avance ni atraso."
    elif report["state"]=="HISTORICAL_RECEIPT":
        scope="Recibo histórico del productor SHADOW; no es un latido vigente. El reloj efectivo del aprendizaje no se renueva."
    else:
        scope="Último recibo de aprendizaje SHADOW en rueda. No acredita ejecución ni cobertura de instrumentos."
    columns=fields("state|Alcance del recibo|status;producer_status|Estado declarado por SHADOW;producer_explanation|Interpretación;reason|Motivo;"
        "session|Sesión ART;phase|Fase observada;as_of|Hora de publicación|datetime;"
        "selector_as_of|Corte PAPER observado|datetime;effective_as_of|Fecha efectiva del aprendizaje|datetime;"
        "captured|Cortes del prefijo capturados|count;processed|Cortes del prefijo procesados|count;"
        "backlog|Cortes capturados pendientes|count;oldest_unprocessed_at|Corte pendiente más antiguo|datetime;"
        "unresolved_sequence|Secuencia no resuelta|count;unresolved_reason|Motivo no resuelto;"
        "retained_epochs|Épocas retenidas|count;retained_epoch_limit|Límite de épocas|count;"
        "archive_custody_required|Requiere custodia archivística")
    actual=tuple(f for f in columns if f.key=="state" or report.get(f.key) is not None)
    return ("<section class='panel' id='deferred-shadow-status'><h2>Aprendizaje diferido SHADOW</h2><p>"+e(scope)+
            "</p><p>Prefijo capturado de cortes PAPER planificados; no universo completo, señal de entrada ni fill.</p>"+
            definition_list(report,actual)+"</section>")
