# RC6 #313 – auditoría trader, propiedad PAPER y planificación de recursos

Fecha de corte: 2026-12-21 ART. Fuente exacta instalada `6c263a3120b958101cebf12ae6925ed6e1adbe08`; árbol `a41a1b5d0b354a46dec015420d567a0014755863`; avance productivo `18a86961b29a9918a012789b88f42b8c7dd13545`.
PAPER/SHADOW ONLY. real_orders_sent=0. Sin ampliación de servidor, sin rollback y sin segundo despliegue de #313.

## Evidencia física conservada

- [Predeploy #1631](https://github.com/mbalbo2023/Porota-trading/actions/runs/50933725801): 13.607 tests activos aprobados (496 retirados por política preexistente); replay 1.092, paridad decisiones 186, migración Python 3.12.16 / NumPy 2.5.5 / SciPy 1.18.1 / scikit-learn 1.10.0. Artefacto 17495832347, SHA256 `31ad711a5a64401af37ab96dd8b38127663a9d2d92f0c5194550a2eae4c41bfd`.
- [Deploy V2 #313](https://github.com/mbalbo2023/Porota-trading/actions/runs/50937859294): fuente/árbol/image/attempt exactos, recibo físico 17498740612 SHA256 `ca283db7aca72e0727e8fafa698fc11175f3a16c4c4c90c2a2bd421758ce231d`, 6 gates de runtime PASS, 53 rutas navegador autenticado, 0 órdenes reales. Image `sha256:9b1a09079dd323f7cc93c831e69f5d883cafe3b74d6eb76673d3f5b8781c3a1b`. No extrapolar al candidato siguiente.
- [Auditoría integral independiente](https://github.com/mbalbo2023/Porota-trading/actions/runs/50941071607): recibo 17498132404 SHA256 `58d9105ca75c06dafe0859a56d9a5ae938a03b151e31e8d7828117621e1929e8`. Única etapa fallida: import del verificador PAPER, NO_VERIFICADO; RCA: funciones estaban dentro del programa embebido de sonda, no exportadas. Además el verificador exigía resultado OPEN en CLOSED.
- [Reparación puntual auditor-only](https://github.com/mbalbo2023/Porota-trading/actions/runs/50943027615): 12/12 pruebas, artifact 17498097711 SHA256 `bbba1c9f4869827b5a10e3b023bb44fc9fde2bccc6ecce1f2070b6add1e53cf0`. Owner PAPER confirmado VERIFIED_NOT_DUE, selector current worker bound, phase CLOSED, release/dataset/digest válidos, guard real=0 y ausencia de tráfico provider generado. El aprendizaje diferido SHADOW requiere recibo futuro de OPEN; falta de recibo CLOSED no prueba falla, no se fabrica evidencia.

## Visual y lógica de negocio

81 superficies (66 menús/submenús más 15 familias); 585 detalles por resolución desktop/tablet; 0 JS/errores de navegación; 22 cotejos SQL (11 por resolución) y 2 SHADOW. 67/81 superficies sólo VISIBLE_TEXT_PARITY_ONLY. Estas últimas cuentan 468 detalles, 115 disclosures, 8.315 campos, 367 filas y 611 relojes por resolución; no se atribuye verificación independiente de cifras financieras. Numéricos 316 desktop, 260 tablet sólo nueve superficies (58 no tienen comparación numérica). No se afirma que valores vacíos prueben integridad.

| Dominio | Superficies textuales | Detalles | Disclosures | Cotejos numéricos desktop |
|---|---:|---:|---:|---:|
| En Vivo | 4 | 21 | 10 | 0 |
| Trading | 6 | 62 | 0 | 0 |
| Universo | 4 | 4 | 20 | 0 |
| Instrumentos | 5 | 45 | 0 | 0 |
| Riesgo | 7 | 25 | 0 | 212 |
| Analítica (no Aprendizaje) | 4 | 37 | 1 | 0 |
| Aprendizaje | 8 | 97 | 3 | 0 |
| Sistema/alias/variantes | 12 | 132 | 0 | 0 |
| Cartera | 2 | 0 | 76 | 0 |
| Motores SHADOW | 5 | 45 | 5 | 104 |
| Fuentes | 10 | 0 | 0 | 0 |

| RCA | Fix-forward local y guard |
|---|---|
| Riesgo posiciones/liquidez idénticos | Separar prueba de salida (bid, edad, depth, supervisor/reserva), preservar rutas; sin garantía de liquidez inventada. |
| Trading/Universo familias idénticos | Universo aptitud y cobertura; Trading operación. Enlace contextual exacto, alias histórico preservado. |
| P&L decía Drawdown sin mostrarlo | P&L realizado separado del propietario de rendimiento patrimonial, monedas no sumadas. |
| FCI 772 filas/78 páginas mezclaban tres generaciones | Cursor de snapshot por corte, índice y filtro. Si cambia, reinicio visible y auditoría de prefijo coherente, sin unir generaciones. |
| Auditor adjudicaba cuatro rutas de selección PAPER a SHADOW | Corrección audit-only en `f97109b1c270b17a30327c88c2e224ee4873da46`, no redespiega #313 ni reescribe artifacts previos. |
| Instrumentos contrato/evidencia idénticos | Contrato condiciones de operación; evidencia fuente/conciliación/autoridad y reloj, con enlaces exactos. |
| Carteras prometía motores de familia cuando compartía mesa | Etiquetas explícitas de mesas compartidas, sin modificar filtros ni estrategia. |
| Letras sin CTA SHADOW desde Renta Fija | Enlace a fuente real. |
| Histórico no distinguía mercado/plazo del mismo ticker | Mostrar ambos en fila/diálogo y enlazar la identidad exacta. |
| Contadores inconsistencia potencial | Guard preventivo fresh>selected: invalida ambos si se contradicen, no compara elegibles (pinned exits). No observado en recibo físico. |

No borrar superficies con propósito legítimo distinto (contrafácticos/perfiles/experimentos, señales vs salidas, resumen vs salud). Histórico 16–18: ledger exacto all_match, 803 intents BUY con pruebas de ingreso; no evidencia de lookahead FCI en código de reserva/forward/asignación, no atribuir rentabilidad candidata o latencia nueva.

## Recursos y causalidad

Dos muestras de 20s **postdeploy CLOSED**, no comparación pre/post controlada: CPU busy 44,94→85,17%, PSI some 4,39→22,70%, SHADOW 0,027→0,812 cores, sin OOM. SHADOW full CLOSED 36,29s/27,00 CPU, >=16 publicaciones. Prueba shallow 0,75s vencida en decision_evidence_snapshots, exact profunda disponible 1,727s. La primera impide armar baseline idle; probable amplificación, no prueba de trabajo drenado. Fix local fallback profundo bounded manteniendo identidad/mode de prueba, igualdad exacta antes/después, COLD COMPLETE, aprendizaje DRAINED y phase/settlement. Ninguna modificación OPEN o EXIT; nueva medición en runtime requerida.

DAILY_RISK 180 y EQUITY_MARK 26 en 15min son consistentes con 5s y 30s + costo; p95 1859/5183 ms y espera de BEGIN casi nula, sin demostrar lock contention o duplicación. No reducir controles de salida por intuición. OPEN performance, capacidad, frescura, latencia real, admission y deferred-learning siguen NO_VERIFICADO hasta evidencia de rueda manual. El usuario pidió medición manual durante rueda, no usar comparador offhours como certif.

FINANCIAL_REFRESH (12h), backups suspendidos y verificación web pública simple estaban antes de dispatch scanner sin fase, pese a no ser autoridad PAPER/EXIT; gate de despacho CLOSED tras el floor EOD vigente y con calendario conocido: 17:15 para el régimen anterior, 18:15 tras COM19031; no comenzar en captura tardía, PREOPEN ni madrugada antes de rueda. No garantiza tiempo máximo de un backup in-flight (suspendido por política). SRE, structured captura SHADOW y news potencialmente temporal se mantienen bajo su propio contrato; no cambiar cadencia, seguridad ni política.

Inventario uno por uno de 34 timers, 42 servicios y workers internos en [RC6_313_WORKERS_TIMERS_INVENTORY_2026-12-21.md](RC6_313_WORKERS_TIMERS_INVENTORY_2026-12-21.md). Duraciones, ventanas, owner y decisión, diferenciando estado observado de configuración declarada.

Catálogo scheduler legacy: reemplazar exclusión textual agregada de CAUCION/SCALP por recibos persistidos tipados de roles (no representan liveness ni éxito), mostrar FCI sólo cuando existe recibo causal; preservar contratos residuales deshabilitados.

Sistema: fechas estructuradas y reloj/estado en Integraciones, Workers y Scheduler; último estado histórico neutro, vigencia separada; next firing sin evidencia se muestra NA. No se extiende frescura ni se modifica ningún productor.

## Corrección postclose (DESARROLLADO, pendiente de evidencia runtime nuevo)

Causa: presupuesto total 120s incompatible con un pipeline secuencial de hasta 600s por etapa. Usar el intervalo calendar-aware existente de siete minutos (floor+8..+15), no crear nuevo timer ni cambiar sus horas. Deadline acumulado mínimo entre inicio+7min y fin de ventana, con reserva 10s; cada Docker exec tiene GNU timeout interno con TERM y kill-after 2s, y el host también tiene presupuesto. Etapas quedan registradas con elapsed, salida no cero y razón controlada si falla; validación conserva máximo propio de 60s y todas las pruebas de origen. Installer canónico conserva fingerprint de configuración preexistente, instala sólo drop-in gestionado de presupuesto si inactivo/fallido, no reinicia timer por este cambio, verifica TimeoutStartUSec=7min efectivo, no resetea el fallo histórico. GNU coreutils timeout observado en image #313 y probado en build candidato. No se afirma ejecución física nueva hasta nuevo recibo en su ventana hábil.

Si la validación devuelve NOT_DUE tras haber admitido y ejecutado la secuencia, el resultado es BLOQUEADO parcial; PUBLISHED/UNCHANGED son los únicos exitosos en esa etapa.

## Primer gate del candidato (PR #1421)

[Predeploy #1632](https://github.com/mbalbo2023/Porota-trading/actions/runs/50945561892) rechazó `ab37e453d540ee5c57ed64774ec59fc49fa03d57` antes de admisión de artefacto. 1092 replay aislados PASS, 186 decisiones PASS con digest igual, Python semantic delta 0 PASS y HTTP PAPER 4/4 + rutas reales bloqueadas PASS. Fallo puntual reportado: `tests/test_rc6_732_family_ui_contract.py::test_shadow_family_channel_is_explicit`, AttributeError en `views_universe.py:82` con proyección no-IOL mock p=None. RCA reproducido localmente: lectura prematura de filtro exclusivo IOL antes de distinguir la ruta no-IOL. Fix-forward conserva el contrato SHADOW histórico, consulta p.filters únicamente en IOL; el test original se conserva como guard permanente, regresión local 13/13 (contrato + nuevas semánticas). No se mergeó ni desplegó el candidato rechazado; #313 permanece instalado. Diagnóstico offhost de tiempo no se usa como afirmación de runtime OPEN.

## Segundo gate del candidato

[Predeploy #1633](https://github.com/mbalbo2023/Porota-trading/actions/runs/50948895226) rechazó `8999d60d7b85c63e6be6eeab88d6677debef44cd` con `tests/test_ws_integ_03_runtime_audit.py::test_runtime_route_contract_tracks_frozen_terminal_manifest`, AssertionError línea 198, shard 15, sin evento cgroup OOM. Replay 1092 y paridad 186 ya aprobados, delta Python 0. RCA: el título intencional de `/riesgo/pnl` cambió a `Riesgo > P&L realizado` sin actualizar el manifest congelado. Regeneración determinista: 106 rutas, 104 paths, ninguna alta/baja, exactamente una propiedad `title_or_surface` modificada. Se conserva el test de igualdad íntegra del inventario como guard permanente. No se promueve este candidato rechazado.

Regresión local activa: 99 aprobadas; una prueba de protocolo anterior excluida conforme a `ops/policy/retired-release-tests.json` (retiro preexistente, no se cambió la política).
