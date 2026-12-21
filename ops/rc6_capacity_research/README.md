# PoC RC6 / cupos elásticos — sólo datos sintéticos y ejecución offline

**Estado:** DESARROLLADO y probado en entorno local de diagnóstico. No es código del motor, no es una simulación de las ruedas 16–18, no es una medición de rendimiento financiero ni un cambio en GitHub o en el droplet.

## Hipótesis y comparación

Dados exactamente los mismos candidatos elegibles conocidos al principio de un snapshot de decisión, comparar first-come (orden causal de llegada, selección máxima factible) con `scipy.optimize.milp` (entero/binario; elige la combinación con mayor suma de scores **hipotéticos** por lote).

Se impone el mismo límite de caja por moneda (incluye costos y margen reservado), riesgo normalizado, exposición por clase/moneda, mínimos y máximos de lotes y capacidad de posiciones. Las posiciones/caja/riesgo ya comprometidos reducen el presupuesto. No cruza monedas, no reabre cupos mediante tolerancias y no aumenta capacidad externa. El score está expresamente definido en unidades sintéticas comunes; no es ganancia esperada ni dinero. No propone un valor de cupo operativo. Las cifras son deliberadamente de ejemplo.

Identidad: `(symbol, asset_class, market, currency, settlement)` cruda, datos completos, no deduplicar por ticker; la fuente y admisión contractual son responsabilidad de un preprocesador productivo externo a esta PoC. `sequence` ordena dentro del snapshot ya conocido; **no** es permiso para incorporar oportunidades futuras. No modifica PPI/IOL, Watch, ledger, trading, GitHub ni runtime. Sin IO de red y sin cliente de órdenes.

## Resultados del ejemplo

Entorno disponible: Python 3.12.16, SciPy 1.17.0, NumPy 2.3.5. **No** prueba compatibilidad del lock productivo exacto Python 3.11 / SciPy 1.17.1 / NumPy 2.4.6.

| Capacidad libre adicional (sintética) | Score first-come | Score MILP | Selección MILP |
|---:|---:|---:|---|
| 1 | 80 | 220 | ACCIONES |
| 2 | 115 | 400 | ACCIONES + BONOS_CER |
| 3 | 225 | 460 | ACCIONES + BONOS_CER + BONOS USD |

Con dos cupos libres, first-come asigna tres lotes entre dos CEDEAR y consume ARS 7.060, riesgo 42; MILP elige dos lotes ACCIONES y dos BONOS_CER, ARS 10.670, riesgo 64. Ambos tienen ARS 11.000, USD 80, riesgo 90 y dos posiciones adicionales libres. La exposición y el máximo por candidato también se comprueban. Los scores fueron construidos para mostrar la hipótesis de saturación de primeras llegadas; **no representan P&L, win rate, rentabilidad, ni causa demostrada en RC6**.

## Blindaje del modelo

- Rechazo de datos faltantes/impropios/no finitos, clave duplicada, presupuesto/encodings inválidos; saldo previo que supera capacidad = INFEASIBLE.
- Decimal para todos los valores; filas convertidas a enteros escalados exactamente representables, limitadas por capacidad numérica IEEE-754, no por una constante económica.
- Integridad estricta: `x_i` entero de lotes, `y_i` binario de posición activa. No redondear soluciones del solver. Recalcular TODAS las restricciones en Decimal, sin tolerancia; trampa de precisión/rounding. Rechazar aunque el solver diga success si la validación exacta falla.
- Time limit parametrizado y gap objetivo cero; no usar incumbent parcial de timeout o someter una decisión con estado distinto de óptimo solver-reportado; excepción → error cerrado. Sin fallback que autorice operaciones.
- Revalidar bajo lock transaccional inmediatamente antes de cualquier uso eventual. Esta PoC no tiene persistencia, unicidad transaccional ni revalidación contra market/risk live.
- Exhaustividad del óptimo comprobada por enumeración de todas las combinaciones **de este fixture**, para 0–3 cupos. En general el óptimo es el reportado por HiGHS; comprobación Decimal garantiza factibilidad, no demuestra óptimo exacto general.

## Reproducción

```bash
cd allocation_poc
python -m unittest -v
python demo.py
```

13 pruebas locales: límites exactos (incluso 0,000001 sobre presupuesto), caja y comisiones/margen por moneda, exposición, riesgo, lotes mínimos/máximos, errores del solver, timeout/infeasible con incumbent descartado, no finitos, claves ambiguas y encoding numérico inseguro. `tests.log` y `results.jsonl` son las salidas.

## Próxima validación si se decide promover la investigación

Primero ejecutar con lock exacto productivo, fuera de rueda, sin red ni órdenes, sobre snapshots/replays causales verificables de las ruedas 16/17/18. Separar ventanas de decisión temporal (sin lookahead), riesgo/caja/margen por moneda y horizonte de liquidación, posiciones existentes y reserva EXIT. Revalidar contrato económico por familia; excluir contratos sin evidencia, readiness, identidad, plazo, saldo o costo. Definir scores calibrados y comparables ex ante sin usar P&L futuro para seleccionar. Confrontar con política de capacidad actual, rechazos y desperdicio de cupos, p95 tiempo/CPU/memoria, exactitud del ledger y régimen fuera de muestra. Realizar validación adversarial del lock y atomicidad bajo concurrencia; no modificar el circuito de órdenes reales. Los umbrales operativos y la ventana del solver se deben derivar de límites documentados y condiciones de mercado, no de este ejemplo. La prueba no resuelve discovery, escaneo, latencias de fuente, cierres, retención, expiración de señales, reservas de órdenes, admisión o cambios del libro.
