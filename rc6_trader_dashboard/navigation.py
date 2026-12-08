"""Eight destinations and explicit, deep-linkable subviews."""
from dataclasses import dataclass

from bs_instrument_contracts import CASH_CURRENCIES


@dataclass(frozen=True)
class Destination:
    key: str
    label: str
    path: str
    icon: str
    question: str
    tabs: tuple[tuple[str, str], ...]
    hidden_tabs: frozenset[str] = frozenset()

    @property
    def visible_tabs(self):
        return tuple((key, label) for key, label in self.tabs if key not in self.hidden_tabs)


DESTINATIONS = (
    Destination("inicio", "Inicio", "/", "◈", "¿Cómo estoy y qué exige atención ahora?",
                (("resumen", "Estado & atención"),)),
    Destination("en-vivo", "En Vivo", "/en-vivo", "◉", "¿Qué está haciendo POROTA en esta rueda y por qué?", (
        ("resumen", "Resumen"), ("oportunidades", "Oportunidades"), ("decisiones", "Decisiones"),
        ("posiciones", "Posiciones"), ("cierres", "Cierres"), ("capacidad", "Capacidad & Coverage"),
        ("workers", "Riesgo & Workers"), ("fuentes", "Fuentes"))),
    Destination("trading", "Trading", "/trading", "⇄", "¿Qué estrategias están activas y cómo opera cada familia?", (
        ("resumen", "Resumen"), ("equity-spot", "Equity Spot"), ("scalping", "Scalping"),
        ("renta-fija", "Renta Fija"), ("derivados", "Derivados"),
        ("cauciones", "Cauciones"), ("tesoreria", "Tesorería / FCI"))),
    Destination("universo", "Universo", "/universo", "◇", "¿Qué parte del mercado ve, prioriza o excluye POROTA?", (
        ("resumen", "Resumen"), ("discovery", "Discovery"), ("tradeability", "Tradeability"),
        ("coverage", "Coverage"), ("excluidos", "Excluidos"), ("familias", "Familias"))),
    Destination("instrumentos", "Instrumentos", "/instrumentos", "⌕", "¿Qué sé exactamente de esta especie?", (
        ("buscador", "Buscador"), ("ficha", "Ficha"), ("contrato", "Contrato"),
        ("mercado", "Mercado & Liquidez"), ("evidencia", "Evidencia"))),
    Destination("riesgo", "Riesgo", "/riesgo", "△", "¿Cuánto puedo perder y qué puede quedar sin salida?", (
        ("resumen", "Resumen"), ("exposicion", "Exposición"), ("limites", "Límites"),
        ("posiciones", "Posiciones"), ("liquidez", "Liquidez & Salidas"),
        ("pnl", "P&L / Drawdown"), ("event-risk", "Event Risk"))),
    Destination("analitica", "Analítica", "/analitica", "▥", "¿El sistema tiene edge y qué está aprendiendo?", (
        ("performance", "Performance"), ("senales", "Señales"), ("salidas", "Salidas"),
        ("historico", "Histórico"), ("anual", "Análisis anual"), ("experimentos", "Experimentos"), ("contrafactuales", "Aprendizaje"),
        ("cierre-diario", "Cierre diario"), ("reportes", "Reportes")), frozenset({"anual"})),
    Destination("sistema", "Sistema", "/sistema", "⚙", "¿La plataforma técnica está sana?", (
        ("resumen", "Resumen"), ("salud", "Salud"), ("workers", "Workers"),
        ("integraciones", "Integraciones"), ("scheduler", "Scheduler"), ("evidencia", "Evidencia"),
        ("backups", "Backups"), ("logs", "Logs"), ("configuracion", "Configuración"),
        ("validacion", "Validación"))),
)
BY_KEY = {item.key: item for item in DESTINATIONS}

# Bookmarks retain their URL and render the corresponding canonical subview.
LEGACY = {
    "/inicio": ("inicio", "resumen"), "/vivo": ("en-vivo", "resumen"),
    "/universo-operativo": ("universo", "resumen"), "/scalping": ("trading", "scalping"),
    "/motor-trading": ("trading", "resumen"),
    "/historicos": ("analitica", "historico"), "/analisis": ("analitica", "anual"),
    "/aprendizaje": ("analitica", "contrafactuales"), "/reportes": ("analitica", "reportes"),
    "/postcierre": ("analitica", "cierre-diario"), "/salud": ("sistema", "salud"),
    "/sre": ("sistema", "salud"), "/infra": ("sistema", "resumen"),
    "/validacion": ("sistema", "validacion"), "/scheduler": ("sistema", "scheduler"), "/dashboard/logs": ("sistema", "logs"),
    "/config": ("sistema", "configuracion"), "/testing": ("sistema", "evidencia"),
    "/observacion": ("universo", "discovery"), "/telegram": ("sistema", "workers"),
    "/informacion-financiera": ("instrumentos", "evidencia"),
    "/ai-decisions": ("en-vivo", "decisiones"),
}
TAB_ALIASES = {"acciones": "equity-spot", "equity": "equity-spot", "cedears": "equity-spot",
               "bonos": "renta-fija", "opciones": "derivados", "futuros": "derivados",
               "fci": "tesoreria", "introspeccion": "resumen",
               "scraping": "integraciones", "config": "configuracion"}


def view_path(destination, tab):
    return destination.path if tab == destination.tabs[0][0] else destination.path + "/" + tab


def resolve(path, query=None):
    query = query or {}
    if path in LEGACY:
        key, tab = LEGACY[path]
        return BY_KEY[key], tab
    for item in DESTINATIONS:
        if path == item.path or (item.path != "/" and path.startswith(item.path + "/")):
            tab = path[len(item.path):].strip("/") or query.get("view") or query.get("section") or item.tabs[0][0]
            tab = TAB_ALIASES.get(tab, tab)
            return item, tab if tab in dict(item.tabs) else None
    return None, None


CANONICAL_PATHS = {view_path(item, tab): (item.key, tab) for item in DESTINATIONS for tab, _ in item.tabs}

# These desks render their full strategy or risk scope. Old query bookmarks must
# not select a hidden subset after the special search controls were retired.
UNFILTERED_DESKS = frozenset({
    "/trading/equity-spot", "/trading/scalping", "/trading/renta-fija", "/trading/derivados", "/trading/tesoreria",
    "/riesgo/exposicion", "/riesgo/posiciones", "/riesgo/liquidez",
})
RETIRED_SEARCH_FIELDS = frozenset({"q", "family", "market", "currency", "settlement", "strategy", "state"})


def desk_query(path, params):
    if path not in UNFILTERED_DESKS:
        return params
    scoped = {k: v for k, v in params.items() if k not in RETIRED_SEARCH_FIELDS}
    if path == "/riesgo/exposicion":
        currency = str(params.get("currency", "")).strip().upper()
        if currency in CASH_CURRENCIES:
            scoped["currency"] = currency
    return scoped
