# Porota RC6 #307: dependencias y oportunidad numérica (21-12-2026 ART)

## Evidencia del deploy y del lock

- Árbol exacto de candidato: `2fa2063cb50e7cb136d8e49cc9540fa6faea6943` (source SHA `6af4a539b8df53817db452694de5f6569f4e4c88`; checkout local equivalente `1d8ebb5` antes de la siguiente integración).
- `git diff 83012fb..1d8ebb5 -- requirements.txt requirements.lock.txt requirements-a3.txt Dockerfile` vacío. SHA256 de lock antes y después: `c536851e1ab329a038bf4830666694c6d2489bf22ffdaeec97ea08007478c251`. **Cero cambios de paquetes** en #307. Los pines son parte del artefacto build once; el recibo runtime #50716183673 acredita Python **3.11.16**, SQLite **3.46.1**, imagen `sha256:5b35c2f96408c7c2ded91da4c5ab2729f1f63c9d2363a383b89a3082e9332087`. No enumera importlib.metadata para cada paquete: no imputarle esa medición. Si se requiere inventario efectivo, leer versiones en contenedor disposable, --network none y emitir hash del lock, pip check y comparación exacta (sin instalar en operacional).
- Cambios numéricos reales #307: corregir RSI ascendente (sin pérdida -> 100, no 50); invertir IV sin límites econométricos injustificados 1%-600% y final reprice relativo validado. Integrados con regresiones, sin paquete nuevo. No atribuir a rechazos de gateway/paper sin evidencia.

## Investigación de opciones al 21/12/2026

| Tecnología | Actual / opción | Decisión y razón |
|---|---|---|
| NumPy | 2.4.6 / 2.5+ | Mantener: NumPy 2.5 elimina Python 3.11. Requiere migración de base/ABI, PPI y sidecar separados, no upgrade oportunista. |
| SciPy | 1.17.1 / 1.18 | Mantener: 1.18 requiere Python >=3.12. 1.17 ya ofrece optimize.milp, brentq, ndtr; MILP PoC aislada 13 pruebas, sin P&L ni autoridad PAPER. |
| pandas | 2.3.3 / 3.x | Mantener <3 explícito hasta compatibilidad: cambia strings por defecto y Copy-on-Write, elimina funciones obsoletas; activar modo de migración bajo fixtures y ejecutar warnings antes de considerar 3.x. |
| scikit-learn | 1.9.1 | Mantener release actual 1.9.1; AUC de SHADOW comparada con sklearn en diagnóstico; evitar comparar sin mismas cohortes. |
| ta | 0.11.0 | Última versión publicada (2023). No hay evidencia de dependencia de ese paquete en gates/motor productivo. No sustituir indicadores sin igualar períodos/initialization convención y verificar OOS. |
| QuantLib | no instalado / 1.44.1 al 17/12 | Candidato como oráculo independiente de tasa, precio/flujos, convexidad/duration y opciones con ejercicio americano. BSD-3; wheel CP39 ABI3 manylinux glibc 2.24+, 21.1 MB con provenance. No importar al runtime operativo sin comparar con contratos CER/deuda/ON, calendario y convenciones reales, y sin medir compatibilidad. No suple flujos o NAV faltantes. |
| vollib | no instalado / 1.0.11 | MIT, Python 3.9-3.13; oráculo europeo alternativo IV/Greeks. No confundir modelo europeo con americano. El nuevo test independiente SciPy ya ofrece referencia más que suficiente para RCA CDF; adicionar vollib no está justificado. |
| arch / statsmodels | no instalados | GARCH/EWMA/ETS para predicción de varianza/series y benchmark OOS. Sin evidencia causante del rechazo y sin series PIT suficientes no prometer P&L superior. Comparar contra estimador actual en evaluación offline rolling-origin, calibración neta de costos, pérdida y latencia. |

Fuentes oficiales:
- https://numpy.org/doc/stable/release/2.5.0-notes.html y https://numpy.org/devdocs/release/2.4.6-notes.html
- https://docs.scipy.org/doc/scipy/release/1.17.0-notes.html y https://docs.scipy.org/doc/scipy/release/1.18.0-notes.html; https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.milp.html
- https://pandas.pydata.org/pandas-docs/stable/whatsnew/v3.0.0.html
- https://scikit-learn.org/stable/whats_new/v1.9.html
- https://pypi.org/project/ta/
- https://www.quantlib.org/ y https://pypi.org/project/QuantLib/ (wheel x86-64 cp39-abi3 manylinux, SHA256 b3e36b9e55c28dde04e305a21267fb16943484fad52df56763af6c33e0a36e7d; **no descargado ni instalado**)
- https://pypi.org/project/vollib/
- https://bashtage.github.io/arch/univariate/univariate_volatility_forecasting.html; https://www.statsmodels.org/devel/examples/notebooks/generated/ets.html
- https://docs.python.org/3.11/library/math.html#math.erfc

## RCA adicional reproducible: normal CDF en IV europea legacy

Aunque #307 corrigió las cotas de IV, `0.5*(1+erf(x/sqrt(2)))` tiene cancelación catastrófica para x muy negativo y devuelve ceros o error relativo relevante. Sustituir por fórmula algebraicamente equivalente `0.5*erfc(-x/sqrt(2))` con stdlib. No cambia ventana, no añade límites ni dependencia o autoridad, no modifica el modelo europeo. SciPy se mantiene como referencia de tests. Caso específico S=100, K=140, T=30/365, r=0, sigma=0.2 CALL: prima teórica de prueba 2.4156032935454907e-9, #307 repricing con referencia independiente 1.1753665e-6 relativo, por encima de TOLERANCIA existente 1e-6. No es prima de mercado ni operación aceptada. La documentación Python de erfc recomienda su uso precisamente para evitar pérdida de significancia.

Benchmark `benchmark_iv.py` reproducible lee código #306 y #307 por git show, genera grid 480 pruebas (377 primas estrictamente dentro de cotas; 103 sin raíz identificable en input float), comparación precio independiente scipy.special.ndtr, no tick de mercado, no datos de rueda, no P&L. Host Python 3.12.16/NumPy 2.3.5/SciPy 1.17.0 **no lock exacto 3.11**. No repetir como cifra de latencia de droplet.

| Método | Errores residual/None de 377 | p95 local microsegundos | Error relativo máximo entre soluciones |
|---|---:|---:|---:|
| #306 antes del fix de bracket | 166 | 13.54 | 3.91e299 (primas minúsculas) |
| #307 | 37 | 36.29 | 1.18e-6 |
| #307 + erfc | 0 | 38.17 | 1.86e-9 |
| IEEE SciPy brentq + precio referencia ndtr | 0 | 72.01 | 2.03e-8 |

En subgrupo de 336 precios cuyo valor temporal/upper >= 1e-12 (clasificación descriptiva, **no** guard de admisión), errores 130/1/0/0. No inferir volatilidad financiera a partir de primas saturadas/degeneradas. El extremo x=-38 conserva CDF subnormal 2.88542835e-316 en runtime local; ndtr puede underflow ahí. Se prueba rango [0,1], monotonicidad hasta ±inf, prima mínima subnormal sin root -> None, valores finitos extremos que desbordan contrato -> None. No afirmar exhaustividad para todo float imaginable.

`iv_tail.patch`: diff sólo as_greeks_engine.py y tests/test_rc6_legacy_iv_normal_tail.py. SHA256 `5547d1692b827af23c8a81dc86439da164e317b7dff1f4bf51450394d34e75ae`. git apply --check PASS. RED 5 fallos / 8 pass; GREEN + test_v161, test_macro_bcra_v4, test_rc6_legacy_iv_bracket, test_rc6_bcra_active_retirement_20261002: **77/77 PASS**. Logs acompañan. Estado DESARROLLADO local, no integrado, enviado al dueño del candidato. No se instalaron paquetes, no se escribió remoto ni droplet.
