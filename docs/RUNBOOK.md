# Porota RC6 — procedimiento de trabajo y release

Este procedimiento aplica al alcance autorizado por el usuario. Consultar el
[índice de autoridad y vigencia](ACTIVE_DOCUMENTATION.md). Las reglas
estables están en [AGENTS.md](../AGENTS.md) y la
[política estructurada](../ops/policy/porota-policy.yaml). El historial sirve para
investigar un problema concreto; sus checkpoints, aprobaciones y pendientes no
se convierten en puertas automáticas de una tarea nueva.

## 1. Retomar una tarea

1. Identificar objetivo, criterio de éxito, componentes afectados y exclusiones.
2. Consultar HEAD de las ramas relevantes, candidato, runs y ownership vigentes.
   La política de fuente selecciona `CONFIGURED_MAIN / GITHUB_MANAGED_V1`
   con `main` como ref canónico. No inferir release ni runtime de esa etiqueta.
   Consultar el [índice vigente](ACTIVE_DOCUMENTATION.md) y los
   [antecedentes de convergencia](audit/RC6_REPOSITORY_HYGIENE_20261226.md);
   ninguna rama prueba por sí sola el runtime.
3. Reusar implementación y evidencia aplicables. Buscar antecedentes donde haya
   una duplicación o duda concreta; no reconstruir el proyecto en cada chat.
4. Declarar `READ_ONLY` o registrar `WRITE_OWNER` con rama, SHA base y scope.
   Resolver sólo los solapamientos reales; paralelizar el trabajo independiente.

La orden del usuario autoriza su alcance. Continuar sin permisos repetidos por
micropasos ni rondas ficticias de unanimidad. Una decisión que cambie alcance,
acceso o efecto operativo requiere tratar ese cambio concreto, no reiniciar el
proceso entero.

Cuando una operación esté expresamente admitida por la política/workflow y
ownership vigente, ejecutarla por su workflow: no crear una rama o un PR para
disparar una inspección, pausa o despliegue. Un job histórico en HOLD no está
disponible; no circunvalarlo mediante otro ref o SSH.
Las ramas aíslan cambios de código; los frentes paralelos se integran en un
único candidato. Integrar no autoriza borrar una rama. Antes de proponer su
archivo, comprobar SHA exacto y ancla retenida, protección, PR abiertos y
cerrados, Actions/artefactos, ownership y referencias. Preservar ramas REVIEW,
con evidencia única o de un owner activo; no retirar por edad o nombre.
El clasificador [read-only de ramas](../scripts/rc6_branch_hygiene_readonly.py)
requiere el snapshot de heads y PR abiertos congruente con el SHA exacto de
main, un DAG local completo y búsqueda literal conservadora en los árboles
de main y candidato. Sus resultados son lotes de revisión, no permisos de
borrado; `DELETE_SAFE=0` incluso para ancestría comprobada y ninguna referencia
textual encontrada. Verificar consumidores externos y custodia antes de toda
decisión, y volver a comprobar el SHA del ref antes de ejecutarla.

## 2. Cambiar y comprobar

| Cambio | Comprobación suficiente según impacto |
|---|---|
| Documentación | Enlaces, referencias y coherencia; sin imagen ni deploy |
| Política/CI | Parseo y contratos de los consumidores modificados; caminos de aceptación y rechazo |
| Código funcional | Pruebas del comportamiento y sus consumidores; integración afectada |
| Dependencias/imagen/runtime | Instalación, imports, arranque y funciones afectadas dentro de la imagen final |
| Seguridad/datos/promoción | Regresión del riesgo concreto, aislamiento, identidad y transición afectada |

Registrar qué se ejecutó y por qué. Repetir una suite sólo cuando un cambio
invalide su evidencia o cuando la prueba sea necesaria para el contrato vigente.
Un fallo acotado pide causa, corrección y regresión pertinente; no una sucesión
de builds y suites completas. Distinguir fallo del producto, prueba obsoleta,
entorno y falta de evidencia. No borrar una regresión útil para obtener verde.

## 3. Un candidato, dos workflows de release

**Estado de fuente: CONFIGURED_MAIN / GITHUB_MANAGED_V1.** El catálogo
exacto admite sólo la forma de release administrado por GitHub; no sustituye
evidencia de protección efectiva, ownership, exclusividad de escritor,
autorización ni identidad instalada. La antigua ruta de seis roles CP311
se conserva como antecedente HOLD, no se afirma cumplida. No se habilitan
otros escritores: mantenimiento y rearm continúan retenidos. No circunvalar
gates mediante refs antiguos o SSH; comprobar autoridad efectiva por acción.

| Workflow | Responsabilidad | Evidencia |
|---|---|---|
| [Predeploy V2](../.github/workflows/porota-predeploy-v2.yml) | Clasificar impacto; construir una vez; probar código y comportamiento funcional en la misma imagen; empaquetar | SHA, imagen/digest, manifest, resultados y artefacto inmutable |
| [Promote V2](../.github/workflows/porota-deploy-v2-promote-production.yml) | Verificar el paquete admitido; comprobar precondiciones; promover; validar runtime y limpiar lo propio | Run, identidad instalada, salud, PAPER/0 medido, limpieza o retención justificada |

Los frentes de desarrollo se integran en el candidato vigente. Antes de generar
el release, revisar su diff, pruebas y dependencias y fijar el SHA final.
No reconstruir en el Droplet ni cambiar el contenido después de probarlo.
El manifest debe derivarse del checkout y describir el paquete real.

Después de fusionar el candidato mediante PR protegido, obtener CI exitosa
exacta del push de main (control independiente y producto). Predeploy
`workflow_dispatch` sólo desde main protegido, por el propietario y primer
intento, con `candidate_sha`, `base_sha` y `ci_run_id` exactos. El gate
comprueba GitHub API, identidad checkout y resultados; si requiere release,
construye una sola imagen y la prueba allí. El cambio documental no genera
artefacto. Promote `workflow_dispatch` solamente en ese main protegido,
primer intento, con `candidate_sha`, `ci_run_id`, `predeploy_run_id`,
`artifact_id` y `artifact_digest`. Comprueba CI y paquete exactos nuevamente;
sin ownership exclusivo y preflight bloqueante no hay cambio físico.
Fusionar documentación o abrir un chat no inicia automáticamente un deploy.

Las pruebas funcionales deben ejercer el recorrido afectado con datos
controlados y órdenes reales bloqueadas. Un import o un mock aislado no acredita
ese recorrido. Código y pruebas funcionales identifican la misma imagen;
Promote verifica esa identidad antes de usarla.

Las pruebas históricas de host, COLD, ROOT o cadenas A/B/C/D/E sólo son exigibles
si el contrato actual y el cambio las necesitan. Preservar su evidencia y los
riesgos que detectaban; retirar mecanismos sustituidos mediante revisión y
regresiones equivalentes. La documentación no acredita por sí sola ese retiro.

## 4. Preparación rootless separada

Los flujos retenidos de mantenimiento/inspección y rearm no se ejecutan
en el contrato administrado; no reactivar procedimientos anteriores sin
un contrato actual autorizado.

El bootstrap prepara el daemon y las rutas rootless exclusivos de Porota bajo
la cuenta SSH destinada a operarlo, su transporte de Actions y configuración
mínima. No se ejecuta por cada release. Su existencia e identidad se verifican
por recibos; escribir una guía o fusionar código no prueba preparación física.

La promoción usa el entorno ya preparado, con destino de Docker explícito y
recursos identificados como Porota. No recurrir al socket del daemon global ni
instalar permisos elevados para hacer pasar un release. La configuración de
acceso y cualquier migración inicial de datos se realizan en su scope separado
por Actions, con privilegios acotados cuando sean necesarios; las credenciales
nunca van en el repo o en sus recibos públicos.

Otros servicios, volúmenes y datos ajenos permanecen fuera del scope. PPI y
PPI Watch están retirados del alcance operativo por decisión del propietario:
no reinstalarlos, reactivarlos ni exigir su presencia como condición de release.
La propiedad de los recursos debe comprobarse antes de sustituir el runtime de
Porota; un recibo de no intervención no demuestra por sí solo ausencia física.

## 5. Promover y verificar

Sólo tras comprobar la autoridad efectiva y los recibos de la sección 3:

1. Reconciliar el release autorizado y tomar `DEPLOY_OWNER` antes del primer
   cambio host. Mantenerlo hasta terminar la verificación y limpieza.
2. Conservar `rc6-unified-paper-deploy` con `cancel-in-progress: false`.
3. Preflight: verificar SHA/artefacto/digest, destino rootless, propiedad de
   recursos, capacidad disponible, configuración y datos necesarios. Comprobar
   lo que debe existir antes de instalar; no exigir el futuro contenedor activo.
4. Transferir/cargar el paquete admitido, promover una vez y registrar qué se
   modificó. Un fallo debe indicar si dejó el runtime intacto o requiere una
   corrección hacia adelante; no efectuar rollback.
5. Validar después del arranque: imagen y procesos esperados, observer/dashboard,
   salud, DB activa cuando aplique, modo PAPER, rutas reales bloqueadas y
   `real_orders_sent=0` con evidencia actual. Probar también el comportamiento
   afectado que no podía observarse offhost.

Mercado cerrado o proveedor externo degradado no bloquean por sí solos una
promoción técnica segura. Cada instrumento conserva su admisión fail-closed;
las pruebas que requieren sesión real quedan `NO_VERIFICADO` hasta observarla.
Corrupción de identidad, artefacto, datos o seguridad sí bloquea la acción afectada.

## 6. Datos y limpieza

No reinterpretar ni borrar datos para superar un gate. Identidades ambiguas,
moneda, procedencia y relojes causales deben conservarse. Una migración requiere
su contrato y comprobación propios; este runbook no habilita purgas, reingestas
masivas, VACUUM, cambios de backups ni activación de timers.

Después de cada intento, retirar sólo staging e imágenes/cache/contenedores
inequívocamente Porota y no referenciados, cuando sea seguro. Verificar propiedad
y referencias antes de borrar; medir espacio antes/después. Prohibidos prune
global, force, volúmenes/DB y cualquier recurso ajeno. Si algo debe conservarse,
registrar identidad y motivo. El espacio libre no demuestra que hubo limpieza.

## 7. IOL REST/stream — propietario único y evidencia por instrumento

IOL REST y el stream de negocios IOL son el camino operativo del release PAPER.
El gateway de mercado es propietario de su sesión autenticada; scanner y
consumidores deben obtener la evidencia por el contrato read-only, con prioridad
EXIT y límites de presupuesto. No instanciar un segundo cliente autenticado
como sonda ni reutilizar una respuesta vencida como READY.

El transporte local AF_UNIX autentica el PID real del peer, el nacimiento del
proceso y la generación del propietario; tanto éxito como rechazo requieren un
recibo de identidad válido. Una denegación no autoriza ni modifica el registro.
Mantener PAPER autónomo y la prohibición de órdenes reales.

Conservar identidad de cinco campos y relojes causales por contrato; no elegir
identidades ambiguas ni confundir histórico/stale con READY. Registrar el
motivo exacto del HOLD, según evidencia de sesión, calendario, presupuesto,
stream/REST y contrato nativo. Toda simulación conserva origen y fecha.

El procedimiento PPI Current/Book anterior se preserva en el
[SHA histórico](https://github.com/mbalbo2023/Porota-trading/blob/f7cdd37b0c8d73d7ad56a4572742714acb1141d3/docs/RUNBOOK.md#7-ppi-currentbook--una-sesión-y-evidencia-por-instrumento);
no describe el camino operativo actual. Los campos y recibos históricos PPI
conservan su semántica de compatibilidad, no constituyen una autoridad de
mercado vigente. PPI Watch está retirado; el monitor GitHub Market Watch
READ_ONLY y su watchdog A358 eran independientes de ese retiro. Sus definiciones
se conservan en el [manifiesto histórico de fuente](../ops/policy/retired-workflows.json)
y no forman parte del catálogo ejecutable compacto de este árbol. No reactivarlas
por un incidente de cadencia ni inferir su deshabilitación remota; el canario
A386 sólo observa entrega nativa de GitHub y no restablece vigilancia física.
Antes de autorizar un sustituto IOL-safe, probar paridad de observación y alertas
sin duplicar rutas de credenciales. Este apartado no certifica por sí solo
configuración del host, vigilancia física ni rueda abierta.

## 8. Evidencia, incidentes y cierre

Registrar por separado código SHA/PR, run de Actions, manifest/digest, instalación
y comportamiento. `ARTEFACTO_VALIDADO`, `DESPLEGADO` y `VALIDADO_RUNTIME` exigen
su evidencia correspondiente; lo ausente queda `NO_VERIFICADO`. Un SUCCESS de
workflow, una instalación o cero errores de import no sustituyen las otras capas.

Para un incidente significativo: síntoma verificable → RCA → corrección mínima →
defensa permanente → prueba pertinente → enlace de evidencia. Si no puede
automatizarse la defensa, explicar el límite sin inventar otro control.
El [registro de aprendizaje tipado](audit/RC6_323_RCA_TYPED_LEARNING_2026-12-26.md)
reconoce síntomas revisados mediante recibos y publica su diagnóstico sin
autoridad de promoción. UNKNOWN exige investigación; ninguna firma reemplaza
RCA, regresión ni evidencia del runtime.

Cerrar con un delta breve en la fuente de continuidad vigente: resultado,
SHA/PR/run/artefacto/recibo aplicables, pruebas reutilizadas o nuevas, incertidumbre
material y próximo paso. Liberar ownership y preservar trabajo en Git antes de
cambiar de chat. No acumular nuevos runbooks ni duplicar ese estado en archivos.

## 9. Aprendizaje de cierre PAPER

El único productor de contrafácticos admite una rueda por día hábil
auditado, después del cierre BYMA, A3 y US, dentro de la ventana canónica.
Durante la rueda se registran exclusivamente hechos, configuración nativa,
zona horaria y huellas del input PAPER; ningún cálculo hipotético se ejecuta.
El contrato de captura v2 preserva linaje y hashes de política/evaluador.
La comparación v4 se publica en el almacén de cierre, no en el ledger ni
en un informe vivo. Los resultados monetarios leen las comparaciones ya
persistidas y los lotes PAPER reconciliados. No sintetizan un fill, no
recalculan criterios y no consultan parámetros de hoy para una decisión
anterior. Las hipótesis de umbral conservan las compuertas de seguridad.
Sin cierre autenticado, el Dashboard informa NO_VERIFICADO. Las versiones
anteriores permanecen como evidencia histórica, sin crédito operativo.

Rendimiento real lee el corte mensual de ARS que publica ese mismo cierre. El
retorno exige marcas de patrimonio válidas de ambos extremos y la base de
capital fija del dataset. El histórico anterior guardaba una única fila de
calidad por moneda, reemplazada en cada valuación. Por eso una cifra antigua de
patrimonio sola no acredita un retorno, aun con capital conocido. La caja, las
posiciones y los cobros pendientes pertenecen a la misma valuación. La cohorte
de win rate concilia entradas, cierres y ventas parciales por posición. Cada
mes distingue el IPC observado de la edición y fecha de conocimiento del REM.
