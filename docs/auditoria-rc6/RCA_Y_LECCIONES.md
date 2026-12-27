# RCA y lecciones de Porota RC6

## Índice de aprendizaje y seguimiento (no autoridad operativa)

- [Índice de autoridad actual](../ACTIVE_DOCUMENTATION.md); [original exacto del índice de noviembre](https://github.com/mbalbo2023/Porota-trading/blob/5116bd6a51f06c34d5d238bc8ab5fae019e026ee/docs/auditoria-rc6/RCA_Y_LECCIONES.md).
- [Auditoría de fallos y aprendizaje tipado de diciembre](../audit/RC6_323_RCA_TYPED_LEARNING_2026-12-26.md) — causa observada, alcance y estado de defensa. No convierte una causa desconocida en verificada.
- [Continuidad #1093](https://github.com/mbalbo2023/Porota-trading/issues/1093), [ownership #980](https://github.com/mbalbo2023/Porota-trading/issues/980) y recibos aplicables del SHA/árbol/artefacto/runtime.
- ERROR → RCA → FIX → GUARD → TEST/CI/PREFLIGHT → EVIDENCIA. Registrar cada incidente repetible con prueba permanente; una propuesta, un guard escrito o una prueba parcial no cierran por sí solos un incidente. La evidencia que sigue acredita su corte, no la salud actual ni la vigencia de autoridades retiradas.

## Lecciones de ingeniería CI/CD — 26–27/12/2026

| Incidente y evidencia | Causa demostrada | Defensa permanente y estado al corte |
| --- | --- | --- |
| Fanout del puente #1433: 15 checks antiguos fallidos, 24 instancias / 23 nodos distintos ([RCA](https://github.com/mbalbo2023/Porota-trading/pull/1433#issuecomment-8109973602)) | Los mismos tests históricos se ejecutaban en la CI central y en 22 workflows PR/push redundantes contra un árbol nuevo para otro plano de control. | #1434 particiona los 41 nodos exactos y conserva su ejecución en el árbol inmutable; #1435 verifica la convergencia con sólo tres runs y sin skips. El catálogo compacto amplía el inventario exacto a 104 nodos; conserva pruebas históricas, no confunde el resultado con aplicación o runtime. |
| Atestación de ownership #1454 ([run RED](https://github.com/mbalbo2023/Porota-trading/actions/runs/52048755710/job/160934531789), [CI central GREEN](https://github.com/mbalbo2023/Porota-trading/actions/runs/52048755723)) | El checkout superficial del trusted base no contiene el blob histórico df91d7de2f792e7c88f3093f3f1e2d1069e21ac7; el test de catálogo 36 pide historia antes de validar el ownership. No es una falla de permisos ni de la aplicación. | Resolver la dependencia por checkout histórico de commit/árbol exactos, verificación de integridad y regresión de checkout limpio; no desactivar el control ni modificar la evidencia previa. Estado: RED del intento original; reproducción en checkout shallow real (17/18 + 17 gobernanza, 1 error), corrección local 18/18 + 17/17 en la misma base shallow con historia exacta; 86 pruebas y 125 subtests locales. Python 3.11 y lock verificable alineados con CI. Corrección integrada por #1454: [CI 5641/0 skips](https://github.com/mbalbo2023/Porota-trading/actions/runs/52050040275), [ownership GREEN](https://github.com/mbalbo2023/Porota-trading/actions/runs/52050240732) y [CI post-merge GREEN](https://github.com/mbalbo2023/Porota-trading/actions/runs/52050318076); sin autoridad de release/runtime. |
| CI source-only #1455 ([run RED](https://github.com/mbalbo2023/Porota-trading/actions/runs/52052551089/job/160946843401), [RCA](https://github.com/mbalbo2023/Porota-trading/pull/1455#issuecomment-8111201909)) | El lanzamiento `env -i` no fijaba locale; CPython 3.12.16 inyecta `LC_CTYPE` por coerción, contrario al conjunto cerrado del guard. Reproducido con proceso real aislado; runtime wheels (153) y SDK archivístico (2) instalados, pip check OK, suite productiva no iniciada. | Fijar `LANG=LC_ALL=C.UTF-8` explícitos en el launcher sin ampliar el allowlist; guard de locale, prueba real del proceso y negativos de inyección/config incorrecta. [Detalle técnico](../audit/RC6_323_RCA_TYPED_LEARNING_2026-12-26.md#source-only-ci--locale-de-arranque-del-intérprete-pr-1455). Estado DESARROLLADO y regresiones focales locales; CI completa todavía NO_VERIFICADA. No Predeploy. |
| RC6-CI-20261227-RED-DIAG — [CI source-only RED](https://github.com/mbalbo2023/Porota-trading/actions/runs/52053736762/job/160950667068) | El runner llegó a pytest y reportó SHARD_PYTEST_NONZERO, pero la validación plana de métodos de clase y el descarte global de un campo inválido pueden truncar toda evidencia. Identidad real de tests del run NO_VERIFICADA. | REGRESIÓN: rescate granular de identidades/coords estáticas y truncamiento tipado; rechazo de input adversarial, no salida privada. 113 pruebas +17 subtests PASS local exacto. |
| RC6-CI-20261227-REARM-PHASE — test activo reproducido en 9c763a93 | El contrato textual pre-HOLD exigía operador/ref en un job que debe permanecer literalmente false en SOURCE_BRIDGE_HOLD. Error reproducido en pytest exacto, no atribución sin prueba al run anterior. | REGRESIÓN: contrato por fase con negativos para relajación futura, sin habilitar rearm. 19 pruebas PASS y 242 adyacentes +16 subtests PASS, 37 descartes históricos exactos preexistentes. |
| RC6-CI-20261227-PARALLEL-PLANES — control omitido en ambos RED source-only | El check de control dependía del éxito del producto: un RED impedía obtener evidencia de control aunque los planos podían ejecutarse en paralelo. | REGRESIÓN: jobs de control y producto independientes sobre mismo SHA/tree, tras scanner de infraestructura; agregado requerido always y failclosed si cualquier resultado/scope/SHA/tree difiere, no artefacto ni autoridad. |
| RC6-CI-20261227-DURABLE-REPINS — DUAL_SUITE_IMMUTABLE_GIT_UNVERIFIED en checkout recuperado | Generador dependía de tres commits locales no custodiados; reinicio eliminó esos objetos. | REGRESIÓN: plan v3 con commits GitHub exactos de #322, #1454 y #1455; preservar plan v2 histórico por SHA/digest, 4 solapes físicos + 2 controles actuales explícitamente duales, 91 control-only, misma cobertura y negativos de reclasificación. No aceptar árbol por semejanza ni inferir custodia. |
| Limpieza de refs ([verificación](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8110633953)) | La antigüedad, una coincidencia de nombre o ser ancestro no bastan para descartar un ref de custodia. | Conservar anclaje al mismo SHA, comprobar consumidores/PR/runs, proteger evidencia única, excluir REVIEW/protegidas y verificar por API después de borrar. Diez aliases retirados; consumidores externos no indexados y artefactos expirados no acreditados. |
| PPI retirado seguía produciendo falso gap ([RCA](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8110710042)) | El publicador por defecto enumeraba un servicio fuera de alcance; cero coincidencias causaba INCOMPLETE, aun cuando el resto del bundle estaba completo. Reproducción del productor #322 con fixtures, no una lectura física nueva. | Eliminación de llamada y lógica de enumeración activa, compatibilidad de recibos v1 y nuevo contrato nested v2 RETIRED_NOT_QUERIED_BY_POLICY, rechazo de policy que intenta reactivar, sin inventar ausencia física ni ocultar otros gaps. 104 pruebas locales únicas exitosas; candidato exacto todavía requiere CI y runtime. |
| Ciclo nuevo en los ejecutores CI ([guard que bloqueó el candidato](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8110859218)) | El particionado dual introducía imports recíprocos entre porota_ci y rc6_ci_parallel_runner; el AST guard rechazó dos aristas nuevas antes de CI/Predeploy. | Extraer parser de retiros al módulo neutral rc6_dual_suite_plan. Guard integrado posterior PASS, cero ciclos/aristas nuevas, sin alterar allowlist. La deuda previa de 16 SCC posibles (incluye 2 heredados de main) y 10 aristas directas PAPER→SHADOW no está resuelta. |
| Bloqueo tipado del control de release sin código admitido (Stage2 local) | El productor de receipt rechazaba la nueva fase DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED antes de escribir su fallo tipado; el lector RCA también tenía una enumeración cerrada. La regresión del productor real lo detectó. | Reconciliar ambas enumeraciones, emitir FAIL antes de subprocess, mantener RCA UNKNOWN hasta causa probada. Prueba del productor, fase-only UNKNOWN y casos negativos del lector: 32 casos focalizados locales y otros tests de productor/guard. No inferir autoridad de promoción a partir de este receipt. |
| Escáner de secretos frente al corpus de control histórico | 13 detecciones de 8 archivos de tests byte-idénticos al main histórico: cinco cabeceras privadas sintéticas/truncadas, seis canarios no válidos de formato Telegram, dos expresiones Python keyword no literales. No claves reales detectadas en esas coincidencias. | Política exacta por path/bytes/row/kind con digest fijado; cualquier archivo o fila cambiada, ausente o extra, o tamper de policy, falla cerrada. Sin ignorar carpeta tests. 18 regresiones locales y full scan integrado GREEN 2008 textos/13 excepciones exactas/4 binarios excluidos de scanner; extracción offline de esos cuatro revisada sin coincidencias, no equivale a análisis universal de secretos. |
| Autoridad GitHub distinta de la fuente ([RCA](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8109752899)) | HOLD y main en el árbol nuevo no revocan por sí solos refs antiguos, runs reejecutables ni credenciales de alcance de repositorio. | No autorizar release hasta exclusividad externa, credenciales segregadas, prueba negativa de refs viejos y positiva de main, sin cambios de host fuera del DEPLOY_OWNER. Registro de configuración y evidencia física por separado. BLOQUEADO. |

El resultado de una CI no equivale a Predeploy, aprobación de un artefacto o
validación física: no trasladar resultados al SHA siguiente aunque se parezcan
los árboles. En particular, no utilizar reintentos de Predeploy para localizar
errores de tests, scope, runner ni dependencias del repositorio.

### Deuda de separación PAPER/SHADOW (no certificada)

En el candidato de fuente se retiró una arista directa mediante reloj neutral;
quedan diez. No convertir PASS de no-ampliación en independencia física. El
censo distingue tres helpers de cálculo/serialización relativamente puros, un
camino diagnóstico histórico, dos bindings de aprendizaje dentro de la
transacción de decisión, tres dependencias de contratos/economía (renta fija
y términos), y el selector PAPER que todavía usa ShadowRuntime para ejecutar
selección PREOPEN/OPEN. Cohortes: extraer invariantes con paridad exacta;
aislar diagnóstico histórico; capturar evidencia causal con registro inmutable
sin importar ni ejecutar aprendizaje; separar DTOs de economía revisada de
hipótesis; finalmente selector PAPER propietario y kernel neutral. Cada cohorte
requiere pruebas con SHADOW ausente, envenenado o apagado, mismos inputs, decisión,
lote/caja/ledger, cronología, restart/cierre, sin escrituras de SHADOW ni nuevas
consultas a proveedor. Los dos SCC de control heredados conservan ocho aristas:
sin workflow/systemd consumidor directo, pero algunos tests vigentes de
custodia/instalación requieren sus módulos; no retirar en forma aislada sin
transición a archivo histórico exacto y sustituto probado. Estado: pendiente.
No cambio de host, no nuevos procesos, no resize.

## Datos, preopen y Gateway del 25/11

- El 429 prueba una limitación observada. La cuota pública o de cuenta y la concurrencia se acreditan por separado. La telemetría guarda el reloj del límite y la cola de EXIT. Scalping vuelve a su rotación después del backoff real.
- Un cambio de firmante debe preservar la identidad acreditada durante su vigencia y exigir el firmante activo para incorporar evidencia nueva. La frescura de la rueda mantiene sus propios relojes por clave.
- Una falla de Book puede dejar un Current útil para velas muestreadas. Su recibo, fuente y fecha quedan visibles. La ejecución requiere sus propios datos y contrato.
- La recuperación de históricos usa el inventario existente, un guard por clave y fecha y un recibo de reanudación. La base de ajuste y la moneda de RAW requieren autoridad específica.

[RCA y criterios de cierre](RCA_DATOS_PREOPEN_2026-11-25.md) · [PR de producto](https://github.com/mbalbo2023/Porota-trading/pull/1275)

## Auditoría PAPER del 25/11 y fix-forward #1272

| Hallazgo | RCA | Defensa y comprobación |
| --- | --- | --- |
| Familias y claves sin turno de prueba | El selector omitía familias con una clave admitida y consultaba siempre el primer elemento de las restantes. | Rotación estable por familia y clave, con avance también ante un rechazo y vuelta al inicio. La regresión cubre los tres resultados dentro de la cuota anterior. |
| La verificación del censo podía mirar el pin de otra DB | El publicador abría la ruta explícita de SQLite para el censo y resolvía el pin con el argumento por defecto. | El verificador queda ligado a la misma base que produce el censo. La prueba conserva dos bases y una firma válida para una sola. |
| Dependencia faltante en el publicador host | El import del nuevo recibo buscaba un módulo que el checkout host conservado no provee. Reconstrucción aislada del error de importación. | El launcher existente verifica y lee el source privado bajo su lock, con el wrapper incluido en el mismo release. Si falta el verificador, el censo registra el rechazo del plazo. |
| Diagnóstico de Gateway transitoriamente sin recibo al arranque | El primer chequeo registró `CONTAINER_PROBE_UNAVAILABLE` en el probe acotado. El reporte agrupa fallos de longitud, JSON, subprocess y plazo. La causa de esa lectura puntual queda acotada al diagnóstico. | La lectura estabilizada acreditó dueño, roles y construcción sin login adicional en el mismo árbol. Conservar ambos recibos y la distinción entre diagnóstico local y una ronda EXIT en mercado. [#460](https://github.com/mbalbo2023/Porota-trading/actions/runs/45537926257/artifacts/14987483063) · [#461](https://github.com/mbalbo2023/Porota-trading/actions/runs/45538260228/artifacts/14988041697) |
| Interpretación de READY y del dato más reciente | Un fixture puede pasar el guard sin fill y una cotización archivada puede ser fresca sólo al recibir. | Conservar primera barrera, ciclo de caja y ledger de prueba por clave, y tres cortes de reloj. La verificación física enlaza identidad, reloj, primer libro o NAV/TNA, riesgo y asiento. |

La [auditoría](BACKTEST_PAPER_2026-11-25.md) conserva la evidencia y el criterio de cierre de las causas dependientes de la rueda y los proveedores. El [manifiesto](https://github.com/mbalbo2023/Porota-trading/blob/5116bd6a51f06c34d5d238bc8ab5fae019e026ee/docs/auditoria-rc6/RECIBOS_PAPER_2026-11-25.json) fija bases, archivos de prueba, fuentes, relojes y digests. [PR #1272](https://github.com/mbalbo2023/Porota-trading/pull/1272) · [Predeploy exacto](https://github.com/mbalbo2023/Porota-trading/actions/runs/45535126618/artifacts/14986798842) · [Promote #207](https://github.com/mbalbo2023/Porota-trading/actions/runs/45537154370)

## Lecciones verificadas del cierre #205 y #206

- **Separar identidad, procedencia y permiso.** Guardar el literal observado, el plazo consultado y el recibo nativo de la pareja en campos distintos. Anclar firma, generación, catálogo y relojes. Publicar la evidencia y recalcular candidatos en la misma transacción. Probar cambio de SHA, recibo incompleto, firma ajena, reloj inválido y clave ambigua. [RCA del plazo](RCA_RUEDA_2026-11-24.md#cierre-técnico-posterior-a-la-rueda) · [PR #1270](https://github.com/mbalbo2023/Porota-trading/pull/1270)
- **Medir la última etapa que efectivamente se ejercitó.** Ocho fixtures llegaron al guard, con cero posiciones. La compra requiere señal, economía, riesgo, profundidad y ledger. Cauciones pide términos y libro de colocación. FCI pide clase, NAV, calendario, corte y recibos separados de suscripción, asignación y rescate. [Casos y procedimiento](BACKTEST_PAPER_2026-11-24.md)
- **Aislar el release de las pruebas y comprobar el real en runtime.** El fixture de firma ahora fija sus SHAs; el test adversarial conserva el rechazo por identidad distinta. Vincular el artefacto primario de Predeploy con el recibo del mismo código, árbol e imagen. Comprobar GO, EXIT y frescura aparte. [CI inicial](https://github.com/mbalbo2023/Porota-trading/actions/runs/45520005231) · [Predeploy corregido](https://github.com/mbalbo2023/Porota-trading/actions/runs/45521938932/artifacts/14980649015) · [Promote #206](https://github.com/mbalbo2023/Porota-trading/actions/runs/45523776489/artifacts/14980838451)
- **Conservar el reloj que responde cada pregunta.** El dashboard #1269 usa `market_snapshots.observed_at` para recepción. El replay usa esa hora como corte y retiene trade y libro con relojes propios. Para velas e históricos, probar además qué estaba publicado en `known_at` al evaluar. [Recepción #1269](https://github.com/mbalbo2023/Porota-trading/pull/1269) · [Replay físico](https://github.com/mbalbo2023/Porota-trading/actions/runs/45508220641/artifacts/14975086071)

## RCA histórico de la rueda del 24/11

El [RCA completo](RCA_RUEDA_2026-11-24.md) contiene la evidencia por fase y el criterio de cierre de cada frente. El [handoff histórico de noviembre](HANDOFF.md) resume el camino crítico.

- **Release y admisión.** El T−10 de la mañana habilitó el SHA de la mañana. El release nuevo rechazó el recibo anterior. Acreditar siempre la identidad vigente, READY por instrumento y capacidad de EXIT antes de abrir nuevas posiciones PAPER. [Postflight](https://github.com/mbalbo2023/Porota-trading/actions/runs/45457257511/artifacts/14951650853)
- **Relojes PPI y sesión.** Conservar por separado último attach, HTTP, breaker, último par Current/Book válido, reloj global y sesión independiente. El censo de las 16:50 ya informó Auth OK con 0 READY. El reporte de las 16:35 había dado OK durante el desacuerdo de sesión porque la regla sólo evalúa alertas de PPI en `MARKET_OPEN`. Incorporar esa combinación a la prueba de regresión de alertas. [Censo de las 16:50](https://github.com/mbalbo2023/Porota-trading/commit/e9e35204b02b2e0da8092d31726aa4ce511e671e) · [Introspección de las 16:35](https://github.com/mbalbo2023/Porota-trading/blob/3ec1d8c1bce01b18af6712e5f1d7c044a4e996f3/runtime/introspection/latest.json)
- **Trabajo útil.** Un rol puede estar vivo y completar ciclos con cero candidatos o sin avanzar el cursor. Registrar por separado catálogo, elegibilidad, tradeable, DISCOVERY, WARM, HOT, señal, economía, riesgo y asientos. [Embudo y ledger](https://github.com/mbalbo2023/Porota-trading/issues/1259#issuecomment-7143249175)
- **Plazos, históricos y SQLite.** El literal del plazo en el cuerpo, el plazo pedido y la autoridad del contrato requieren campos separados. La referencia histórica admitida necesita su propio rótulo y el cutoff RAW necesita pruebas de cobertura y procedencia. La integridad de ejecución y la restauración de una copia también requieren recibos propios. [RCA histórico](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7118958757)
- **Replay con reloj causal.** Usar la recepción persistida como hora de evaluación, conservar los relojes del proveedor y repetir inmediatamente antes de la recepción y al cierre. Las seis filas de AL30 y GGAL en ARS 24 h fueron frescas al recibir, y las seis quedaron rechazadas en los otros dos cortes. Registrar denominador, cobertura, resultado del reloj y primer gate de identidad por clave. [Artefacto del 24/11](https://github.com/mbalbo2023/Porota-trading/actions/runs/45508220641/artifacts/14975086071)
- **Conservar el reloj de cada capa.** `observed_at` es la recepción persistida de la cotización en `market_snapshots`. La proyección del dashboard la exhibía como `as_of` y buscaba otra columna para `received_at`. Reconciliar la proyección con la fila canónica y probar tanto recepción válida como hora ausente o inválida. Para vigencia contractual usar el reloj de la identidad PPI. [RCA de recepción](RCA_RUEDA_2026-11-24.md#replay-de-las-cotizaciones-del-2411)
- **Separar descubrimiento de admisión.** Registrar Auth OK, rueda abierta, catálogo parcial y presupuesto EXIT con sus recibos. El #1267 quedó instalado con 9.152 pruebas aprobadas y el postflight aún observó 0 de 17.473 READY. La verificación de rueda empieza por la acreditación PPI de la clave y el T−10 para ese release. [Predeploy](https://github.com/mbalbo2023/Porota-trading/actions/runs/45502152749/artifacts/14969919928) · [Postflight](https://github.com/mbalbo2023/Porota-trading/actions/runs/45505318106/artifacts/14972172388)

## RCA del corte posterior al Deploy V2 #202

El [handoff del 23/11](HANDOFF.md) enlaza los SHAs, artefactos y recibos. El estado de cada RCA se limita al alcance comprobado.

| Incidente | Causa comprobada | Corrección, defensa y evidencia |
| --- | --- | --- |
| Venta PAPER sin autoridad en el #200 | Faltaban política, anclajes del release y del firmante e inyección del testigo. El supervisor podía crear otra decisión si cambiaba el último libro mientras esperaba la prueba de la anterior. La primera condición se observó en el Droplet y la segunda se reprodujo con una prueba de código. | [#1255](https://github.com/mbalbo2023/Porota-trading/pull/1255) conserva una decisión por posición y alcance, registra ACK de una transacción ya comprometida y verifica el primer libro posterior. Ante una clave revocada preserva el ACK y rearma con otro libro. Las pruebas cubren idempotencia, rotación, identidad y profundidad. El [recibo #202](https://github.com/mbalbo2023/Porota-trading/actions/runs/45273533386/artifacts/14866098686) acredita política y firmante activos. Primera ejecución en rueda `NO_VERIFICADO`. [Hallazgo físico #200](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7100580224) · [replay de seis claves](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7112589354) |
| IOL MCP completaba el consentimiento y fallaba el canje | El canje OAuth recibió HTTP 403 HTML con desafío de Cloudflare, antes de iniciar la sesión MCP. La petición incompleta sí recibió un 400 JSON. La regla exacta del proveedor queda `NO_VERIFICADO`. | Se derivó el caso al soporte y se adoptó el REST oficial para el recolector secundario. [#1254](https://github.com/mbalbo2023/Porota-trading/pull/1254) fija la identidad SQLite PAPER y las lecturas de mercado en el despachador del release. El [recibo #201](https://github.com/mbalbo2023/Porota-trading/actions/runs/45224047602/artifacts/14843870280) acredita cliente REST, timers y ficha GD30. [Diagnóstico del canje](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7100580224) · [derivación a soporte](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7101111981) |
| Scheduler mostraba resultado sin ejecución acreditada | El exportador deducía el servicio del nombre del timer. Las plantillas A3 declaran otro destino en `Unit=`. El valor `Result=success` de systemd puede ser el valor por defecto si falta evidencia de invocación. | La corrección usa el servicio efectivo, su registro de ejecución y el estado del exportador. La regresión cubre destino ausente, servicio nunca ejecutado y servicio que salió con código 2. Quedó integrada antes del #202. [PR #1253](https://github.com/mbalbo2023/Porota-trading/pull/1253) · [pruebas del Scheduler](https://github.com/mbalbo2023/Porota-trading/actions/runs/45095184150/artifacts/14782069284) |
| Gate de preopen con autoridad de horario pendiente | El recibo del 20/11 señaló `byma_morning_watch`. Se cotejó el digest de la página COM19031 y se verificó el PDF contra el contrato horario existente. | [#1253](https://github.com/mbalbo2023/Porota-trading/pull/1253) admite los digests revisados dentro del contrato de URL, alcance y vigencia. El replay conserva cerrada la salida en feriado y preapertura. El nuevo recibo en ventana hábil queda por observar. [Preopen del 20/11](https://github.com/mbalbo2023/Porota-trading/actions/runs/45097237720/artifacts/14783284041) |
| CI #1254 intermitente al copiar SQLite | El fixture A207 podía cerrar sus conexiones durante el inventario. Se reprodujo la desaparición de WAL/SHM y el estado `SOURCE_SNAPSHOT_BUSY`. | Conservar la fuente sintética durante el snapshot y probar la recolección de conexiones en esa fase. La corrección y su prueba quedaron en #1254. [RCA y regresión](https://github.com/mbalbo2023/Porota-trading/pull/1254#issuecomment-7107810015) |

## Lecciones incorporadas al handoff

- **Autoridad del testigo.** Fijar la clave pública del lector EXIT al proceso realmente iniciado y al release exacto. La propia fila del ledger aporta evidencia de la decisión. La clave pública recibida por el supervisor permite comprobar su firma. Verificar ambos relojes y la generación PPI antes de aceptar el libro posterior.
- **Identidad y economía.** Conservar ticker, familia, mercado, moneda y plazo. Etiquetar el plazo de la consulta como `REQUEST_CANDIDATE` si el cuerpo de PPI omite ese dato. Registrar el modelo histórico de VN, base de precio y costos como supuestos de la simulación.
- **Resultados reproducibles.** Guardar un único intento pendiente por alcance y exigir firma antes de reservar profundidad o contabilizar el fill. Un reinicio del firmante conserva los recibos comprometidos. El replay usa libros archivados y relojes de prueba: acreditar la próxima ejecución física en su propia rueda.
- **Deploy verificable.** Separar el SHA del candidato, el árbol probado, el merge y la imagen. La solicitud iniciada desde la UI sólo queda confirmada cuando aparece el run de producto. Comprobar rama y SHA antes de reintentar. El [run #202](https://github.com/mbalbo2023/Porota-trading/actions/runs/45273533386) fue la única promoción física del candidato.
- **Continuidad de fuentes.** Tratar la sesión, el transporte y la cobertura por separado. IOL REST acredita lecturas complementarias en su propio recibo. PPI aporta el libro y su identidad. Un proveedor degradado deja pendiente su verificación por instrumento.

## Registro histórico del 22/11

Corte observado el 22/11/2026. Base desplegada `223725e2860b295533d480d6ad24aee46f098b8e`. Este registro conserva el resultado de [los 32 timers](TIMERS.md) y el estado de [#1251](https://github.com/mbalbo2023/Porota-trading/pull/1251) en ese corte.

| Hallazgo | Causa y evidencia | Defensa, prueba y estado |
| --- | --- | --- |
| Descarte de plazo legítimo | GET Current/Book lleva Settlement en consulta. Si el cuerpo incluye campos equivalentes, el extractor comparaba sus textos en vez de su significado. `CI/INMEDIATA` y `a-24hs/T1` fallaban en evidencia aunque la comparación de identidad los normalizaba. | [#1251](https://github.com/mbalbo2023/Porota-trading/pull/1251) preserva el primer literal, normaliza equivalencias, conserva `ABSENT` y descarta contradicciones o texto inválido. Reproducción roja y 181 pruebas luego del cambio. `EN_GITHUB`, DRAFT. |
| Servicio equivocado en Scheduler | El exportador construía el servicio por nombre de timer. Las tres unidades A3 versionadas usan `Unit=...` con plantilla. Además systemd admite default Result=success para un servicio ausente o jamás ejecutado. | [#1251](https://github.com/mbalbo2023/Porota-trading/pull/1251) toma Unit/Triggers y sólo acredita resultado con unidad cargada y ejecución registrada. La prueba reproduce una plantilla que salió 2, un destino ausente y un destino sano. Los tres timers A3 observados estaban enmascarados. |
| Venta native PAPER BONOS/ON pendiente | `rc6_paper_causal_decision_receipt.py` tiene pins de autoridad y release sin fijar. `bv_paper_runtime.py` no inyecta un proveedor de testigo. La evidencia postcommit y el Book2 son observaciones distintas del cálculo contable. | Replay con firma de fixture valida venta, idempotencia, fill parcial, cupón y rechazo de manipulación. El camino nativo instalado permanece `BLOQUEADO`. Próxima decisión sobre política económica por instrumento, custodia y fuente independiente. |
| IOL OAuth | El [recibo físico](https://github.com/mbalbo2023/Porota-trading/actions/runs/45081613140/artifacts/14777706130) a las 20:08:35 ART registró `IOL_MCP_OAUTH_REFRESH_FAILED`, HTTP 403 y `REAUTH_REQUIRED`. | La fuente es complementaria SHADOW. La próxima acreditación requiere reautenticación autorizada y una lectura positiva. La motivación del 403 en el proveedor sigue sin evidencia. |
| Preopen anterior | Último [recibo](https://github.com/mbalbo2023/Porota-trading/actions/runs/45081613140/artifacts/14777706130) del 20/11 10:20:16 ART dice `NO_GO_PAPER_SCALPING`, `PREOPEN_OR_RELEASE_NOT_GREEN` y pertenece al release previo. Se observaron los disparos efectivos T-45 y T-10. | Acreditar la próxima T-10 en `223725e2860b295533d480d6ad24aee46f098b8e`. El journal de sistema no fue accesible en esta inspección; el check raíz del rechazo del viernes queda `NO_VERIFICADO`. |
| Running no es ausencia de solapamientos | A las 19:54:15 ART salud ligera y exportador estuvieron activos simultáneamente durante 2 s. Los 13 pares nominales de calendario de la rueda prevista no equivalen a carreras sobre un mismo recurso. | Salud usa SQLite read-only. El exportador usa lock y reemplazo atómico. El dispatcher usa lock compartido contra deploy; distintos jobs pueden coexistir. EOD local protege destino con lock propio. [Medición](https://github.com/mbalbo2023/Porota-trading/actions/runs/45080576897/artifacts/14777037929). |
| Deuda histórica y rutas de soporte | El análisis de referencias reduce 28 módulos Python a lista de revisión. Hay timers legados, pruebas retiradas por manifiesto y rutas de compatibilidad. Un token inicial en query se canjea por cookie, aunque el request inicial merece cobertura de logs y proxies, según comentario de `o_dashboard.py`. | Ver dependencias de artefacto y uso dinámico antes de retirar código. Auditar acceso legado desde el borde y su canje por sesión. Fuente auditable CI y verdad de rutas del SHA exacto. |

### Lecciones del corte histórico

- Separar la autoridad económica por instrumento de la disponibilidad de una cotización y de su cálculo. El resultado de un replay demuestra la lógica bajo entradas conocidas.
- Conservar tres cosas de una lectura PPI: clave solicitada, literal reportado cuando existe y evidencia del transporte. Comparar versiones normalizadas y preservar el valor de origen.
- Revisar todos los `OnCalendar=` y `OnUnitActiveSec=` efectivos. Mantener la fecha del recibo junto con la del servicio. Los timers de cada fuente pueden resolver feriados dentro del job.
- Aplicar `ERROR → RCA → FIX → GUARD → TEST → EVIDENCIA` con el SHA y la época correspondientes. Infra, proveedor y ruedas dejan indicadores distintos.
- Revisar dependencias por ruta real, imports relativos, `python -m`, shell, Action y activación por systemd antes de ordenar una limpieza.

### RC6-CI-20261227-AST-ABI — la huella del código no depende del intérprete

ERROR/RCA: [source CI 52099260220](https://github.com/mbalbo2023/Porota-trading/actions/runs/52099260220),
control job 161096164968, `DUAL_SUITE_PLAN_MISMATCH`, test identificado.
Python 3.11.18 vs 3.12.16: las huellas de `ast.dump()` cambian por `type_params`
aunque no cambie el código ni los selectores (97/97 en reproducción de la
geometría AST). No confundir diferencias de entorno con cambios de fuente.
FIX/GUARD/REGRESION: schema v4, gramática 3.11, hash del rango de bytes de
cada declaración incluidos decoradores, hash de fichero completo y política
conservados; pruebas negativas de mutación y cambio de geometría del AST.
Verificación local cruzada 3.12/3.13: mismo digest. Entorno hosted 3.11
pendiente de revalidar. [RCA detallado](../audit/RC6_323_RCA_TYPED_LEARNING_2026-12-26.md#source-ci-stage-3--interpreter-independent-selector-attestation).
HOLD: CI-only, sin Predeploy ni autoridad de release.

### RC6-CI-20261227-SCAN-POLICY-ORDER, VOLUME-UID y SHADOW-BATCH-RELEASE

Source CI 52099260220, diagnóstico completo 16/16 shards, 22/24 subsets PASS,
3 fallas nominadas en dos subsets. [Recibo tipado y RCA](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8119283290).
- Un test de scanner no debe depender del orden de hallazgos; ausencia de
  política y detección del secreto sintético deben acreditarse independientemente.
  Regresión negativa completa, no cambios a scanner ni política.
- UID/GID de la suite que ejercita custodia física deben reproducir contrato
  1000:1000; 1001:1001 rechaza correctamente ambos casos (PAYLOAD no publicado,
  CLI 79). No relajar el guard ni saltar los casos. El número de UID hosted
  original no quedó publicado; validación de identidad debe ser explícita.
- La finalización de un lote SHADOW debe liberar el objeto analítico antes de
  dormir; probar weakref y trim después de soltar, reloj cruzando PREOPEN/OPEN,
  custodia pendiente y no renovación de frescura. Ahorro físico NO_VERIFICADO.

HOLD: todas las regresiones se integran en el candidato CI-only en conjunto;
ningún Predeploy hasta convergencia y estabilización.
