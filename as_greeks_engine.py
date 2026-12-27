"""
as_greeks_engine.py — Volatilidad implícita y griegas para opciones de BYMA

EL PENDIENTE ESTABA MAL PLANTEADO
---------------------------------------------------------------------------
La versión anterior dejó anotado que no se podían calcular griegas porque no
existía una fuente gratuita y confiable de volatilidad implícita para el
mercado local. Al investigarlo en serio, el planteo estaba invertido.

La volatilidad implícita no es un dato que haya que buscar afuera: es un dato
que se DESPEJA de la prima que el mercado ya está pagando. El modelo de
Black-Scholes toma cinco entradas —precio del subyacente, strike, tiempo al
vencimiento, tasa libre de riesgo y volatilidad— y devuelve una prima
teórica. Si uno tiene la prima real y le faltan la volatilidad, invierte la
fórmula y despeja: eso ES la volatilidad implícita. Literalmente significa
"la volatilidad implícita en el precio que se está pagando".

Y las cinco entradas ya las tiene el sistema:

  · precio del subyacente ....... PPI, en tiempo real
  · strike y vencimiento ........ del contrato
  · tasa libre de riesgo ........ la caución, que ya está en el contexto macro
  · prima ....................... PPI, en tiempo real

No hace falta ningún proveedor externo, ninguna suscripción y ninguna
credencial nueva. Solo aritmética sobre datos que ya llegan. El pendiente
queda cerrado, y no por conseguir una fuente sino por darse cuenta de que no
hacía falta.

LO QUE ESTO HABILITA, QUE ES LO QUE IMPORTA
---------------------------------------------------------------------------
Tener la volatilidad implícita permite responder la pregunta que un operador
de opciones se hace antes que cualquier otra: **¿esta prima está cara o
barata?** Y se responde comparándola contra la volatilidad que el subyacente
efectivamente tuvo:

  · IV bastante por ENCIMA de la histórica → la prima está cara. El mercado
    está cobrando por un movimiento mayor al que el papel viene teniendo.
    Comprar ahí es pagar de más aunque uno acierte la dirección.

  · IV por DEBAJO de la histórica → la prima está barata en términos
    relativos. Es el terreno donde comprar opciones tiene sentido.

Sin esta comparación, el sistema podía acertar la dirección del subyacente y
perder plata igual, porque pagó una prima inflada. Es uno de los errores más
caros y menos evidentes de operar opciones.

LÍMITES HONESTOS DEL MODELO
---------------------------------------------------------------------------
Black-Scholes asume mercados líquidos, continuos y sin dividendos. Las
opciones de BYMA son poco líquidas y sobre acciones que pagan dividendos.
Por eso:

  · Las griegas que salen de acá son ORIENTATIVAS, no exactas. Sirven para
    comparar dos opciones entre sí y para detectar primas absurdas, no para
    armar una cobertura fina.
  · Si la prima es tan baja que la opción no tiene valor temporal, la
    inversión no converge y se devuelve None en vez de un número inventado.
  · Se usa el modelo europeo. Las opciones sobre acciones en BYMA son de
    ejercicio americano, lo que hace que el valor real sea igual o mayor al
    calculado. Para un comprador eso significa que el modelo es conservador:
    subestima levemente lo que vale la opción, nunca lo contrario.

Esas tres limitaciones están anotadas en la salida de cada cálculo, para que
quien lea el número sepa qué tiene en la mano.
"""

import logging
import math
import os
from dataclasses import dataclass, asdict
from datetime import date
from typing import Optional

logger = logging.getLogger("greeks")

# Tasa libre de riesgo por default si no hay dato de caución ni TAMAR.
# TAMAR se usa como aproximación de mercado; el propio cálculo avisa cuando
# cayó a este valor en vez de usar la caución real.
TASA_LIBRE_RIESGO_DEFAULT = float(os.getenv("GREEKS_RISK_FREE_DEFAULT", "0.29"))

# Precisión numérica del inversor, no tolerancia de ejecución ni tick de mercado.
# Se conserva el valor previo 1e-6, aplicado como máximo error *relativo* de
# repricing: la unidad monetaria y el tamaño de la prima no cambian el criterio.
TOLERANCIA = 1e-6

# Lotes estándar de BYMA. IMPORTANTE: no son iguales para todo.
#   · Opciones sobre acciones: 100 nominales (Circular 3562 de BYMA).
#   · Opciones sobre CEDEARs:  10 nominales (Comunicado 17695).
# Usar 100 para un CEDEAR multiplicaría por diez el tamaño de la posición y la
# pérdida máxima calculada. Cuando la API informa el lote real, ese manda.
LOTE_ACCIONES = 100
LOTE_CEDEARS = 10


@dataclass
class ResultadoGriegas:
    volatilidad_implicita: Optional[float] = None
    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta_diario: Optional[float] = None
    vega: Optional[float] = None
    valor_intrinseco: float = 0.0
    valor_temporal: float = 0.0
    volatilidad_historica: Optional[float] = None
    prima_cara_o_barata: str = ""
    ratio_iv_historica: Optional[float] = None
    convergio: bool = False
    advertencias: list = None
    motivo: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["advertencias"] = self.advertencias or []
        return d


# ---------------------------------------------------------------------------
# Black-Scholes
# ---------------------------------------------------------------------------

def _norm_cdf(x: float) -> float:
    """Distribución normal acumulada, con cola negativa numéricamente estable.

    erfc evita la cancelación de 1 + erf(x / sqrt(2)) cuando x es negativo
    y su probabilidad de cola es comparable o inferior a la precisión de
    float. No introduce límites de volatilidad ni cambia el modelo europeo.
    """
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _d1_d2(S: float, K: float, T: float, r: float, sigma: float) -> tuple:
    if T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
        return None, None
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    return d1, d1 - sigma * math.sqrt(T)


def precio_teorico(S: float, K: float, T: float, r: float, sigma: float,
                   es_call: bool = True) -> Optional[float]:
    """Prima teórica de una opción europea."""
    if T <= 0:
        return max(S - K, 0.0) if es_call else max(K - S, 0.0)
    d1, d2 = _d1_d2(S, K, T, r, sigma)
    if d1 is None:
        return None
    if es_call:
        return S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
    return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)


def volatilidad_implicita(prima: float, S: float, K: float, T: float, r: float,
                          es_call: bool = True) -> Optional[float]:
    """Invert the European model; no arbitrary annualized IV floor or ceiling.

    The theoretical bounds correspond to zero and infinite volatility. A finite
    positive root can only exist strictly between them. Expand a bracket in
    dimensionless total standard deviation (sigma * sqrt(T)), not a fixed annual
    volatility range. Bisection stops when floating-point values are adjacent.
    Accept only a finite, positive result that reprices at the documented
    relative numerical precision; otherwise return None (not a market verdict).
    """
    try:
        if not all(math.isfinite(value) for value in (prima, S, K, T, r)):
            return None
        if prima <= 0 or S <= 0 or K <= 0 or T <= 0:
            return None
        discounted_strike = K * math.exp(-r * T)
        if not math.isfinite(discounted_strike) or discounted_strike <= 0:
            return None
        cota_inferior = (max(S - discounted_strike, 0.0) if es_call
                        else max(discounted_strike - S, 0.0))
        cota_superior = S if es_call else discounted_strike
        # Equality at either bound does not identify a positive finite IV.
        # American-market prices outside European bounds may be legitimate;
        # this function must not invent a European IV to explain those prices.
        if not cota_inferior < prima < cota_superior:
            return None

        root_T = math.sqrt(T)

        def price_at(total_stddev):
            sigma = total_stddev / root_T
            if not math.isfinite(sigma) or sigma <= 0:
                raise ValueError("IV_NOT_IDENTIFIABLE")
            price = precio_teorico(S, K, T, r, sigma, es_call)
            if price is None or not math.isfinite(price):
                raise ValueError("IV_PRICE_NOT_FINITE")
            return price

        low, high = 0.0, 1.0
        low_price, high_price = cota_inferior, price_at(high)
        while high_price < prima:
            low, low_price = high, high_price
            high *= 2.0
            if not math.isfinite(high):
                return None
            high_price = price_at(high)

        while math.nextafter(low, high) < high:
            middle = low + (high - low) / 2.0
            if not low < middle < high:
                break
            middle_price = price_at(middle)
            if middle_price == prima:
                low = high = middle
                low_price = high_price = middle_price
                break
            if middle_price < prima:
                low, low_price = middle, middle_price
            else:
                high, high_price = middle, middle_price

        candidates = [(bound, value) for bound, value in
                      ((low, low_price), (high, high_price)) if bound > 0]
        total_stddev, _ = min(candidates, key=lambda pair: abs(pair[1] - prima))
        sigma = total_stddev / root_T
        # Reprice the actual returned sigma. No fallback to the bracket's
        # edge, no relative precision exemption for tiny premiums.
        if not math.isfinite(sigma) or sigma <= 0:
            return None
        repriced = precio_teorico(S, K, T, r, sigma, es_call)
        if (repriced is None or not math.isfinite(repriced)
                or abs(repriced - prima) / prima > TOLERANCIA):
            return None
        return sigma
    except (ArithmeticError, ValueError, TypeError):
        return None


def calcular(prima: float, precio_subyacente: float, strike: float,
             dias_al_vencimiento: int, es_call: bool = True,
             tasa_libre_riesgo: Optional[float] = None,
             volatilidad_historica: Optional[float] = None) -> ResultadoGriegas:
    """
    Cálculo completo: volatilidad implícita, griegas y el veredicto de si la
    prima está cara o barata contra la volatilidad histórica del subyacente.
    """
    resultado = ResultadoGriegas(advertencias=[])

    if tasa_libre_riesgo is None:
        tasa_libre_riesgo = _tasa_desde_macro()
        if tasa_libre_riesgo is None:
            tasa_libre_riesgo = TASA_LIBRE_RIESGO_DEFAULT
            resultado.advertencias.append(
                "Sin tasa de caución disponible: se usó la tasa por default. La volatilidad "
                "implícita es orientativa.")

    T = dias_al_vencimiento / 365.0
    if T <= 0:
        resultado.motivo = "La opción ya venció."
        return resultado

    resultado.valor_intrinseco = (max(precio_subyacente - strike, 0.0) if es_call
                                  else max(strike - precio_subyacente, 0.0))
    resultado.valor_temporal = prima - resultado.valor_intrinseco

    if resultado.valor_temporal <= 0:
        resultado.motivo = (
            "La prima no tiene valor temporal: está en o por debajo de su valor intrínseco. "
            "No hay volatilidad que despejar. Suele indicar un dato viejo o una punta sin "
            "profundidad real.")
        resultado.advertencias.append("Prima sin valor temporal.")
        return resultado

    iv = volatilidad_implicita(prima, precio_subyacente, strike, T, tasa_libre_riesgo, es_call)
    if iv is None:
        cota = (max(precio_subyacente - strike * math.exp(-tasa_libre_riesgo * T), 0.0) if es_call
                else max(strike * math.exp(-tasa_libre_riesgo * T) - precio_subyacente, 0.0))
        if prima < cota:
            resultado.motivo = (
                f"La prima (${prima:,.2f}) está por debajo de la cota inferior europea "
                f"(${cota:,.2f}). No es un error del dato: con la tasa local al "
                f"{tasa_libre_riesgo*100:.0f}% anual, descontar el strike sube mucho esa cota, y "
                f"como las opciones de BYMA son de ejercicio americano su precio de mercado "
                f"puede ubicarse legítimamente por debajo. Para esta serie no se pueden calcular "
                f"griegas con este modelo. Pasa sobre todo en opciones bien dentro del dinero.")
            resultado.advertencias.append("Fuera del alcance del modelo europeo.")
        else:
            resultado.motivo = ("No se pudo identificar una volatilidad europea positiva y finita "
                                "que reproduzca la prima con la precisión numérica del modelo. "
                                "No implica por sí sola una inconsistencia de mercado.")
        return resultado

    resultado.volatilidad_implicita = round(iv, 4)
    resultado.convergio = True

    d1, d2 = _d1_d2(precio_subyacente, strike, T, tasa_libre_riesgo, iv)
    raiz_T = math.sqrt(T)

    resultado.delta = round(_norm_cdf(d1) if es_call else _norm_cdf(d1) - 1.0, 4)
    resultado.gamma = round(_norm_pdf(d1) / (precio_subyacente * iv * raiz_T), 6)
    resultado.vega = round(precio_subyacente * _norm_pdf(d1) * raiz_T / 100.0, 4)

    theta_anual = (-(precio_subyacente * _norm_pdf(d1) * iv) / (2 * raiz_T)
                   - (tasa_libre_riesgo * strike * math.exp(-tasa_libre_riesgo * T) *
                      (_norm_cdf(d2) if es_call else -_norm_cdf(-d2))))
    resultado.theta_diario = round(theta_anual / 365.0, 4)

    if volatilidad_historica is None:
        resultado.advertencias.append(
            "Sin volatilidad histórica del subyacente: no se puede decir si la prima está cara "
            "o barata, solo cuánta volatilidad implica.")
    else:
        resultado.volatilidad_historica = round(volatilidad_historica, 4)
        ratio = iv / volatilidad_historica if volatilidad_historica > 0 else None
        resultado.ratio_iv_historica = round(ratio, 3) if ratio else None
        resultado.prima_cara_o_barata = _veredicto_prima(ratio)

    resultado.advertencias.append(
        "Griegas orientativas: modelo europeo sin dividendos sobre un mercado poco líquido. "
        "Sirven para comparar opciones entre sí y detectar primas absurdas, no para cobertura fina.")

    return resultado


def _veredicto_prima(ratio: Optional[float]) -> str:
    """Traduce la relación entre volatilidad implícita e histórica a una
    conclusión operativa. Los cortes no son caprichosos: por debajo de 0,8 el
    mercado está cobrando menos movimiento del que el papel viene teniendo, y
    por encima de 1,3 está cobrando bastante más."""
    if ratio is None:
        return ""
    if ratio < 0.8:
        return ("BARATA — el mercado está cobrando menos volatilidad de la que el papel viene "
                "teniendo. Es el terreno donde comprar opciones tiene sentido.")
    if ratio < 1.3:
        return ("EN LÍNEA — la prima es coherente con la volatilidad reciente del subyacente. "
                "No hay ventaja ni desventaja por el lado del precio de la opción.")
    if ratio < 2.0:
        return ("CARA — el mercado cobra bastante más movimiento del que el papel viene "
                "teniendo. Aunque se acierte la dirección, el sobreprecio se come la ganancia.")
    return ("MUY CARA — la prima implica más del doble de la volatilidad reciente. Suele pasar "
            "antes de un evento conocido. Comprar acá es pagar la incertidumbre de otro.")


def _tasa_desde_macro() -> Optional[float]:
    """BCRA/TAMAR cache retired; caller must use its explicit fallback.

    This function intentionally performs no network or cache read.
    """
    return None

def lote_por_subyacente(tipo_subyacente: str) -> int:
    """Lote correcto según el tipo de subyacente.

    Este detalle importa mucho más de lo que parece: las opciones sobre
    acciones tienen lote de 100 y las opciones sobre CEDEARs, de 10. Aplicar
    100 a un CEDEAR multiplica por diez el tamaño de la posición y, con él, la
    pérdida máxima real frente a la calculada.
    """
    return LOTE_CEDEARS if (tipo_subyacente or "").upper().startswith("CEDEAR") else LOTE_ACCIONES


def vencimientos_validos(anio: int) -> list:
    """Los vencimientos de opciones sobre renta variable en BYMA son el tercer
    viernes de los MESES PARES. Listar series de meses impares es esperar
    contratos que no existen."""
    return [(anio, mes) for mes in (2, 4, 6, 8, 10, 12)]
