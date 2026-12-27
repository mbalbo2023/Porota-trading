# ADR 0001 — Monolito modular por capacidades y fronteras de autoridad

**PROPUESTO.** Baseline candidato `fc94ecd5f717c818062f51a5a610451d6ad65636`,
árbol `0a26feda9c3a7df2252313c6e42338a6bf6edd6e`. El guard se desarrolla
en copia aislada; la transición de ingeniería antecede a cualquier nueva promoción. Reutilizar la
[arquitectura medida](../audit/RC6_COMPLEXITY_ARCHITECTURE_20261226.md)
y consolidación #1310; no repetir.

## Decisión y alternativas

**Verticales por capacidades de negocio, con subfronteras de autoridad y
dependencias dirigidas.** Mantener el monolito modular con roles físicos
observer, shadow y dashboard, y un artefacto inmutable. La propiedad de
escritura, credenciales, procesos, recibos y pruebas son fronteras reales;
los nombres de carpetas no son fronteras de seguridad.

- IOL acquisition/gateway posee sesión, stream, presupuesto y lease; entrega
  observaciones con identidad, moneda, plazo, procedencia y reloj. No crear
  otra sesión por motor, UI o diagnóstico.
- PAPER posee admisión, estrategia aprobada, fills, riesgo, capital, caja,
  liquidación y ledger de simulación. Preservar atomicidad, Decimal, modelos
  versionados y prohibición de órdenes reales.
- SHADOW posee hipótesis, CF y aprendizaje; consume snapshots de forma
  unidireccional y tiene su propio estado/evidencia. No admite, bloquea,
  ejecuta ni modifica decisiones PAPER.
- Dominio/referencias comunes sólo contienen invariantes puras versionadas,
  no autoridad de escritura ni estrategia experimental mutable; los
  adaptadores implementan puertos estrechos y la composición conecta roles.
- Dashboard proyecta read-only y cualquier intent administrativo conserva su
  contrato. Observabilidad/DevOps controlan evidencia, no estrategia.

Sólo por motor facilita ver autoridades pero tiende a duplicar calendarios,
unidades, identificación, redondeos y adquisición. Distinguir esa duplicación
evitable de los modelos PAPER V1 congelados frente a hipótesis SHADOW:
su independencia deliberada debe preservarse. Compartir sólo invariantes
puras versionadas. Capas horizontales puras (services/models/controllers)
diluyen ownership por decisión y pueden reconstruir el SCC central; combinar
verticales de negocio y capas auxiliares delgadas por puertos. Microservicios
o múltiples imágenes añadirían procesos, memoria, RPC, autenticación,
clocks, colas y divergencia de artefactos. En Droplet de 2 GiB, con split
existente, no hay evidencia para esa expansión. Un paquete no implica
otro proceso ni ahorro automático de RAM.

## Mapa objetivo orientativo

    src/porota/
      contracts/                    # identidad, tiempo, recibos, moneda
      capabilities/
        instrument_master/          # catálogo y reglas por familia
        market_data/                # adquisición/normalización y ports
        selection/{paper,shared}/   # snapshot dueño PAPER
        risk/paper/
        execution/paper/            # broker, EXIT, ledger, familias
        treasury/paper/             # FCI/caución/deuda/liquidación
        learning/shadow/            # hipótesis, CF, tenure, evidencia
        history/                    # COLD, retención, consultas
        reporting/                  # métricas y proyecciones
      domain/                       # invariantes puras versionadas
      adapters/{market,transport}/
      storage/                      # SQLite/archivo por owner
      presentation/dashboard/
      observability/
      apps/{observer,shadow_worker,dashboard,jobs}/
    reference/frozen/
    infra/{docker,systemd,rootless}/
    ops/policy/
    tests/{unit,contract,integration,replay,security,host,ci,ui,archive}/
    docs/{architecture,adr,audit,history}/
    .github/workflows/

No crear un common de conveniencia que mezcle autoridad. Cada capacidad
posee contrato, interfaz, owner de datos y pruebas.

| Frontera | Fuente actual | Trabajo posterior |
|---|---|---|
| Contratos | `bs_instrument_contracts.py`, `ak_byma_calendar.py`, `co_market_sessions_hf6.py`, `cf_sale_settlement.py` | Pureza y equivalencia reloj ART/rounding. |
| Mercado | `rc6_iol_market_gateway.py`, `iol_rest_readonly_rc6.py`, `rc6_readonly_unix_transport.py` | Gateway importa `iol_shadow_collector_rc6` y políticas `rc6_dynamic_universe`; extraer contrato neutral, único owner IOL. |
| Selección | `rc6_paper_operational_selector.py`, `rc6_dynamic_universe/` | Selector instancia `ShadowRuntime(...paper_selection_owner=True)`: owner/downstream excluyentes pero acoplamiento estático. Extraer cómputo/clock puro sin transferir autoridad. |
| Ejecución/tesorería | `be_paper_engine.py` (PaperStore/PaperBroker), `bm_exit_supervisor.py`, `bw_daily_risk.py`, `rc6_fixed_income_paper_contract.py` | Puerto/transacción por owner; no alterar fills, caja ni EXIT. JSON fijo en paquete SHADOW: move sólo con bytes/digest/versiones equivalentes. |
| SHADOW | `rc6_shadow_runtime/`, `rc6_counterfactual_learning.py`, `rc6_counterfactual_close.py` | Estado analítico separado y preservación del corte causal. |
| Analítica/UI | `rc6_performance/`, `rc6_trader_dashboard/`, `o_dashboard.py` | Proyección sin mutación; costes puros versionados si son comunes. |
| Host | `bv_paper_runtime.py`, `scripts/porota_rootless_jobs.py`, `systemd/`, `ops/systemd/`, `deploy/systemd/` | Inventario versionado, thin CLI y launcher, sin tocar Droplet hasta evidencia. |

## Primera regresión: deuda explícita, no GREEN artificial

`scripts/rc6_architecture_guard.py` analiza AST sin importar/ejecutar
producto ni exigir .git. Resuelve imports absolutos, relativos, submódulos
explícitos y literales importlib/__import__, e informa dinámicos no resueltos.
Bloquea nuevos sitios no resolubles dentro de PAPER/SHADOW. No demuestra
toda la clausura de import runtime, loaders arbitrarios, subprocess, llamadas
dinámicas indirectas, archivos de datos o permisos.

Árbol base más guard propio sin edges productivos: 623 módulos, 2.408
aristas posibles, 14 SCC (197 miembros, 780 aristas cíclicas), 11 aristas
PAPER→SHADOW. 178 módulos REVIEW_REQUIRED. **No comparar** estos números como
regresión del censo #322: distinto método incluye aristas posibles,
submódulos, scripts hermanos, relativos y condicionales.

`ops/policy/rc6-architecture-import-debt-v1.json` fija aristas actuales por
IDs ARCH-SCC y ARCH-PAPER-SHADOW. Taxonomía de owners provisional:
no acredita propiedad física ni permiso de retiro. El test bloquea arista
cíclica nueva incluso dentro de un SCC preexistente y dependencia directa
PAPER→SHADOW nueva; exige reducir deuda al quitar una arista para impedir
su reintroducción silenciosa. Todo cambio de policy requiere review de
arquitectura, SHA, motivo y plan de retiro; no usar una allowlist para
autorizar automáticamente acoplamiento nuevo. Dependencias transitivas y
autoridad runtime requieren defensas y trazas posteriores. PASS equivale
a no ampliar deuda estática; no cero ciclos ni VALIDADO_RUNTIME.

Inventario: `python -B scripts/rc6_architecture_guard.py --detail`.
Sin --detail: conteos por owner/capa, dinámicos y nuevos/retirados.

## Fases de ingeniería anteriores al nuevo candidato y criterios

0. Consolidar `main` como única autoridad de código y release, con CI protegido y catálogo exacto de workflows; no promover hasta demostrar exclusividad remota. Conservar historia y evidencia.
1. ADR, mapa, ledger y WRITE_OWNER por capacidad; inventariar consumidores.
2. Invariantes puras y referencias congeladas en cohortes pequeñas, shims
   temporales, tests/digest iguales; sin modificar parámetros.
3. Puertos de mercado/selección; eliminar dependencia selector→ShadowRuntime
   con regresión: mutación o apagado SHADOW no altera PAPER.
4. Ledger/queries/reporting y composición; reducir debt IDs por cohorte,
   luego límites transitivos de imports y ownership.
5. Infraestructura/documentación tras paridad. .github workflows, control de
   permisos, mutex, Predeploy/Promote build-once y rootless; main mediante
   historia, protección y contrato migratorio explícito sin perder CI/Watch.
6. Único candidato integrado, CI completa y mismo artefacto postflight. No
   desplegar cada rename ni crear workers por paquete. La secuencia precede
   al único Predeploy de release; no se cierra deuda sin evidencia.

Gates: no nuevos ciclos/fronteras, deuda decreciente y trazas por rol, objetivo
cero ciclos entre capacidades; negativos de proveedor/credenciales/escrituras
no autorizadas, independencia PAPER, EXIT, diez familias, caja, dedupe,
clocks y CF. Paridad golden receipts, 186 replay y quorum archive exacto
instalado donde aplique. CPU, PSS/RSS, I/O, arranque e imports comparables
por fase/carga. Sin rollback, resize, órdenes ni reactivación PPI.
Sólo postflight vinculado acredita runtime.

## Seguimiento 27/12 — separación progresiva, no cambio de nombres masivo

El árbol de aplicación ya converge en `main` mediante [PR #1455](https://github.com/mbalbo2023/Porota-trading/pull/1455), merge `d53f34648ca5a295f104b424c3d7f89b8d1edf05`, fuente CI integral verde y HOLD de release. Stage7 prepara contratos ya probados sin crear otra rama productiva: mediciones, términos, escenarios y autoridad de origen son código neutral de una sola implementación; deja shims históricos donde hay consumidores. La auditoría local mide **1770 Python tracked, 382 en raíz, 1045 tests, 232 scripts**, antes del siguiente corte. No se deduce que los módulos de raíz sean eliminables. Los módulos de owner y las fronteras import estáticas se cuentan con otro universo y no deben confundirse con el censo de paths.

Ratchet ahora incluye corredor transitivo de primeras fronteras PAPER, inicializadores de paquete implícitos y roots empaquetados externos; estático posible, no traza runtime. Último corte integrado local al iniciar esta actualización: 721 módulos, 2531 aristas, 16 SCC, 778 aristas cíclicas, 4 directas PAPER→SHADOW, 646 pares de primera frontera, 1330 triples, 556 aristas de corredor, 4490 reach. Cero imports dinámicos neutral reconocidos sin resolver dentro de su alcance; no significa clausura completa. Mantener IDs 001/003/005/011 abiertos hasta eliminar autoridad real y reproducir recibos. Los siguientes cortes del mismo candidato deben continuar reduciendo el ledger, no reemplazarlo por una allowlist nueva. La extracción de workspace/ identidad sólo se admite después de probar path/dev/inode, contratos de DB y receipts exactos.

No reorganizar físicamente todos los paths hasta que estén clasificados consumidores y owners, paridad funcional y compatibilidad de bootstrap. Tras las cohortes de puertos, mover una capacidad por PR manteniendo import público temporal y pruebas de consumidor/bytes; borrar shim sólo tras acreditar ausencia de consumidores y custodia. Source retirement de scripts sin autoridad se hace por inventario ejecutable y guard, no por el prefijo de archivo. Shadow OPEN capture reducido y descarga de referencia analítica no demuestran terminación de proceso ni reducción del cgroup físico; la próxima fase separa cadencia/launcher/postflight con lógica de calendario y recibos antes de cambiar Compose/systemd.

Corte posterior: contrato STORAGE de identidad/paths y requisito de proceso por fase integrado, guard de frontera PASS, 756 aristas cíclicas y cuatro directas PAPER→SHADOW (sin nuevas). Un SCC puede descomponerse en varios subgrupos al retirar aristas; el número de grupos no es por sí solo regresión. El guard mide aristas nuevas y deuda exacta. 280 pruebas +2 subtests en la integración de los cambios adyacentes, incluida admisión, capture y cutoff 30/12. [Diseño de migración y evidencia de proceso/identidad](https://github.com/mbalbo2023/Porota-trading/commit/c6e69cf064bcb87ff1674617463536e94f6973dc). `PhaseRunScope` es un requisito opt-in aún no invocado por el launcher de producción; no alterar Compose/systemd/postflight de forma independiente. El selector debe conservar una única implementación de la matemática aprobada: extraer consultas read-only y contratos, luego composición de productor PAPER y auditor SHADOW, no un facade que siga ejecutando ShadowRuntime ni duplicar estrategia. Demostrar que cambiar/apagar SHADOW no cambia recibo ni ledger PAPER antes de retirar 011.

### Stage8 — validación adicional de fronteras antes de integrar

Se elimina el acoplamiento 003/005 del estampado diferido: contrato neutral de captura, evaluador v1 histórico sin cambiar sus bytes ni digest, mismos recibos y productores PAPER operativos en fixture con el módulo analítico denegado. Comparación exacta local: 724 módulos/2535 aristas, 17 SCC/752 aristas cíclicas, 2 dependencias directas PAPER→SHADOW (4 en stage7), 530 pares/1091 triples, 539 aristas de corredor/reach3769, cero nuevas fronteras/dinámicas reconocidas. El guard no es traza de autoridad runtime. Deuda 001/011 sigue abierta. 001 añade prerrequisito de puerto de velas desde copia privada físicamente segura; preserva SQL y resultados en DB estable y falla cerrado en fuente no verificable. No se afirma que toda la lectura legacy sea barata ni que el proceso PAPER pueda correr con SHADOW completamente ausente. [Recibos de ingeniería](https://github.com/mbalbo2023/Porota-trading/commit/8eaefe270a827e7f11ce53a7ce01e4cba7ecc936). La fase one-shot y la persistencia atómica de lease son prototipos probados, no configuración instalada. Cierre requiere los puertos reales restantes, emisor y receptor de confianza, activación física y evidencia posterior.
