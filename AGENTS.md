# Porota Trading RC6 — instrucciones para agentes

## Auditoría de horarios y rueda PAPER

- Para cada timer y worker, identificar la unidad o el bucle que ejecutó el
  trabajo, el rol, la variante y su ventana vigente en ART. Cruzar el disparo,
  la ejecución y el recibo del proveedor o de SQLite. Un servicio que termina
  con código cero puede haber omitido la consulta.
- Reconstruir la fecha ART completa por ID de posición, fill y venta parcial.
  Conciliar aperturas anteriores, costos asignados, saldo y P&L realizado en
  la moneda de la operación. Los contadores desde la instalación se registran
  con su intervalo y SHA. Una evaluación vencida se cuenta como tal.
- En Playwright, abrir los detalles de primera página y comprobar sus valores
  contra el mismo origen, fecha y contrato. Para publicar una captura saneada,
  verificar también el contenido visible del diálogo abierto. El informe
  histórico de ese ciclo está en [#1093](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7431270685).

## Migración a IOL REST

- En cauciones, cruzar el identificador y vencimiento que devuelve IOL con los
  días de liquidación de BYMA. Conservar por separado las tasas y cantidades
  de tomadores y colocadores, la fecha del libro y la de recepción.
- Para FCI, la ficha de un símbolo tiene su propio reloj, fuente, moneda y
  plazo de cotización. Acreditar por separado clase, horario del canal, NAV y
  rescate. Para opciones, verificar también subyacentes CEDEAR y título público,
  con contrato y ajustes de la serie antes de usar el lote en una simulación.
  Probar el arranque con caché vacía. Un inventario anterior puede indicar qué
  símbolo consultar. La fecha de la respuesta nativa acredita la observación.
  Para contrastar clases IOL y CAFCI, comparar VCP por una cuotaparte en dos
  fechas de valuación y la misma moneda. Registrar colisiones, cierres faltantes
  y cuándo se conoció el cruce. La clase inferida sirve para análisis de NAV.
- Iniciar el histórico diario de FCI con la identidad nativa de IOL
  (símbolo, mercado, tipo FCI y moneda), también al arrancar sin caché de
  CAFCI. Conservar fecha de valuación, primera recepción del valor y última
  consulta como tres campos distintos. Comparar contra la sesión de
  valuación que le corresponde al fondo. Si una respuesta trae cero barras,
  conservar el último valor fechado y volver a consultar en su próxima
  ventana. Una revisión de la fuente no altera retroactivamente una decisión.
  Para nuevas simulaciones por símbolo, usar el plazo de rescate publicado
  para ese fondo y moneda por IOL desde que se observó. Mostrar el plazo de
  la clase CAFCI y la fecha de cada fuente si difieren.
- Usar el código de clase CAFCI como evidencia financiera, no como identidad
  operable si IOL aún no vincula el símbolo. Conciliar débito, cuotapartes,
  valuación de rescate y efectivo disponible según el ledger y los recibos.
- En A3, resolver los símbolos mensuales del histórico público con el mapeador
  de CEM. Verificar producto, mes y año, conservar cierre y ajuste por separado
  y rechazar dos identidades que pidan el mismo contrato. La admisión usa su
  propio calendario de vencimientos, libro, márgenes y reglas de liquidación.

- IOL REST y su stream de negocios son la fuente operativa de mercado del
  release PAPER. El observer recibe las credenciales de mercado de IOL por un
  archivo privado de solo lectura.
- El comparador histórico #1290 estaba limitado a testing por su marcador;
  no reactivarlo por una referencia histórica. Una vez admitido el próximo
  corte de release, usar Predeploy V2 y Promote V2. El replay posdeploy usa
  el digest instalado en un contenedor sin red ni datos de la rueda.
- Acreditar GO, READY, apertura y salida con evidencia independiente por familia.
  Registrar el primer fallo, el RCA y los avances en la
  [matriz histórica de migración](docs/auditoria-rc6/MATRIZ_MIGRACION_RUEDA.md)
  cuando corresponda y en la continuidad actual de GitHub.
- Para FCI, cauciones, bonos y ON, auditar entradas, gestión y salidas en
  Trading por familia, con el comprobante del ledger PAPER, la identidad,
  hora, moneda y costos. Probar reinicio con posición abierta, dato vencido
  y continuidad cuando falta el preopen de acciones.

La entrada de trabajo es AGENTS. El [índice de vigencia](docs/ACTIVE_DOCUMENTATION.md)
distingue documentación activa de evidencia e historia. El procedimiento está en
[docs/RUNBOOK.md](docs/RUNBOOK.md); los documentos retirados se consultan desde
[el índice histórico](docs/history/README.md). La documentación describe reglas;
el código, Actions y los recibos prueban lo que realmente existe o se ejecutó.

## Alcance y autonomía

- Ejecutar la tarea autorizada hasta su resultado verificable. La instrucción
  actual del usuario prevalece sobre planes y procedimientos anteriores.
- No pedir de nuevo autorización dentro de ese alcance, ni imponer micropasos,
  rondas de personajes, unanimidad ficticia o porcentajes de una misión antigua.
- Revisar HEAD, componentes afectados, ownership y evidencia pertinente. Reusar
  trabajo y pruebas válidas. Consultar antecedentes cuando resuelvan una duda
  concreta; no releer todo el historial ni reabrir trabajos cerrados por rutina.
- Una limitación real de acceso, una escritura solapada o una ampliación del
  alcance se informa con su causa y el siguiente paso concreto. No inventar
  permisos, controles satisfechos ni restricciones comerciales.
- Paralelizar tareas independientes y revisar cambios según su riesgo. La
  revisión real no se sustituye por un checklist o un número de agentes.

## Seguridad permanente

- PAPER ONLY; modo esperado `PRODUCTION_PAPER / SIMULATION`.
- Órdenes reales bloqueadas. `real_orders_sent=0` es un requisito; sólo declararlo
  medido con evidencia del runtime correspondiente.
- IOL REST es la única integración operativa de mercado; las fuentes propias
  BYMA/A3/ROFEX sólo complementan con evidencia nativa válida. No iniciar,
  autorizar ni recurrir a proveedores retirados. La procedencia histórica no
  constituye autoridad operativa. No alterar servicios ajenos al ownership.
- PPI y PPI Watch están retirados del alcance operativo por decisión vigente
  del propietario: no reactivarlos ni exigir su presencia como gate. Los
  nombres y campos PPI conservados en recibos, fixtures, código archivado o
  históricos mantienen únicamente su significado de compatibilidad. Un
  marcador `ppi_watch_touched=false` prueba no intervención, no una
  enumeración física de ausencia. Market Watch READ_ONLY de GitHub y los
  controles de cadencia A358/A386 son componentes distintos de PPI Watch.
  A358 consultaba slots/runs de Market Watch sin host y, en el puente,
  sin notificación. El catálogo compacto de este árbol retira las dos
  definiciones de fuente A358 y Market Watch (ver
  [manifiesto](ops/policy/retired-workflows.json)); no certifica retiro remoto
  ni deshabilita sus refs históricos. A386 conserva sólo el evento del
  scheduler nativo. No interpretarlo como evidencia de mercado, salud del
  host o sustitución de vigilancia física. Exigir prueba de paridad y
  autoridad antes de autorizar un sustituto IOL-safe; hasta entonces, cobertura
  física y de alertas NO_VERIFICADO.
- FIX-FORWARD ONLY: no rollback de runtime.
- GitHub y GitHub Actions son el control normal. SSH/manual es break-glass;
  Codespaces no es el entorno operativo. Evitar tareas manuales rutinarias para
  el usuario, que opera por voz; cualquier entrega copiable debe ser breve.
- No publicar secretos, datos de cuentas, bases productivas ni logs privados.

## Concurrencia e integración

- `READ_ONLY` no bloquea otros trabajos.
- `WRITE_OWNER` declara responsable, rama aislada, SHA base y rutas/componentes.
  Revisar solapamientos vigentes antes de escribir o integrar; no recuperar
  leases históricos como si siguieran activos.
- `DEPLOY_OWNER` es exclusivo global para cambios de runtime. Mientras esté
  activo, otro trabajo no despliega, reinicia, modifica systemd/DB ni limpia Docker.
- No escribir desarrollo directamente en `main` ni en la rama productiva.
  Usar branches y PRs, reconciliados contra HEAD real.
- Política de fuente: `CONFIGURED_MAIN / GITHUB_MANAGED_V1`, único ref
  canónico `main`. El catálogo exacto define el límite de GitHub Actions
  administrado: CI independiente de control/producto, propietario en main
  protegido, primer intento, SHA/árbol y recibo/artefacto vinculados mediante
  API. No presume protección ni exclusividad remotas, ejecución aprobada o
  estado físico. Conservá los contratos de mantenimiento/rearm en HOLD y la
  observación GitHub-only acotada. No restaures rutas legacy ni exijas que
  la custodia histórica CP311 de seis roles sea una autoridad actual.
  Ver [índice vigente](docs/ACTIVE_DOCUMENTATION.md) y
  [antecedentes de convergencia](docs/audit/RC6_REPOSITORY_HYGIENE_20261226.md).
- Integrar en el candidato vigente; conservar historia y heads con evidencia
  única. No abrir PRs de almacenamiento ni cerrar, fusionar o borrar por edad.
- Mantener `group: rc6-unified-paper-deploy` y `cancel-in-progress: false`.
  Los frentes convergen en un candidato y una promoción final coherente.

## Reutilización y no duplicación (regla permanente)

- Antes de crear o extender una capacidad, buscar sus contratos, semántica,
  implementaciones, consumidores, tests y cambios en GitHub (PR/branches).
  Identificar owner, fuente canónica, interfaces y alcance. Elegir y justificar:
  reutilizar, extender, reemplazar con equivalencia demostrada o crear sólo lo
  faltante. No repetir trabajos válidos ni crear otro productor de la misma
  autoridad en paralelo para resolver una limitación local.
- Criterio de aceptación: no introducir duplicación injustificada de reglas de
  negocio, servicios, timers, writers, políticas, workflows ni suites; respetar
  los límites del [ADR modular](docs/adr/0001-modular-monolith-capabilities-authority.md)
  y el [guard de arquitectura](scripts/rc6_architecture_guard.py).
  Reutilizar lógica pura semánticamente equivalente; conservar seguridad y
  comportamiento con regresiones al sustituir código. No borrar historia,
  fixtures, pruebas o ramas por coincidencia de nombre/AST, ni rebaselinar
  deuda para obtener verde.
- Excepciones acotadas: oráculos de auditoría independientes que no compartan
  la ruta de error del productor; adaptadores de contratos realmente distintos;
  fixtures, replay y evidencia histórica custodiada; estructuras repetidas
  exigidas por un contrato. Registrar paths/owners, diferencia semántica o
  razón de independencia, evidencia/regresión y criterio de conservación o
  retiro. Una coincidencia heurística no prueba redundancia ni autoriza borrar.
- La detección incremental automatizada de clones semánticos, con baseline
  comparable, huellas, excepciones revisadas y ratchet de nueva deuda, sigue
  PROPUESTA: implementación y CI NO_VERIFICADO. Aplicar la regla por revisión
  mientras tanto. No crear otro workflow/owner ni afirmar que el guard actual
  detecta todos los clones. El [antecedente de diseño](docs/audit/RC6_323_CI_CD_LESSONS_20261228.md)
  es evidencia histórica, no otro gate operativo.

## Pruebas y despliegue

- Elegir pruebas por comportamiento cambiado, consumidores y riesgo. Agregar una
  regresión cuando detecte un defecto real. Ampliar la suite sólo por una
  dependencia concreta o un contrato vigente; explicar la selección.
- Reusar evidencia aplicable. Un cambio sólo documental no invalida pruebas de
  código inalterado; no construir ni desplegar documentación.
- Predeploy y Promote son los dos workflows de release manuales y sujetos
  a sus gates; CI verde no es una autorización de ejecución. El bootstrap
  rootless es una preparación separada; nunca instalar permisos ni migrar
  datos como efecto implícito de una promoción.
- Construir una sola imagen del SHA final. Probar código y comportamiento
  funcional en esa misma imagen, identificarla con manifest/digest y promoverla
  sin reconstruir en el Droplet.
- El preflight comprueba precondiciones que pueden existir antes de instalar.
  La validación posterior comprueba el resultado real. No exigir que el futuro
  contenedor ya esté corriendo como precondición de su creación.
- Antes de modificar runtime: verificar artefacto, destino rootless, aislamiento,
  capacidad, datos necesarios y seguridad PAPER. Después: identidad de procesos,
  salud, rutas reales bloqueadas y evidencia de cero órdenes reales.
- Una caída de proveedor o mercado cerrado no veta por sí sola el deploy
  técnico; bloquea la admisión del instrumento afectado. Corrupción de identidad,
  datos, artefacto o seguridad PAPER sí bloquea la operación correspondiente.
- Limpiar sólo recursos de Porota identificados y no referenciados, con medida
  antes/después. No hacer prune global, borrar DB/volúmenes o tocar imágenes
  referenciadas. Registrar lo retenido y su motivo sin inventar una nueva barrera.

## Datos y resultados

- Para PAPER, distinguir un recibo nativo de mercado, un supuesto versionado del
  simulador y un comprobante de cuenta. No exigir un archivo externo sin productor
  como condición implícita de toda simulación. Conservar fuentes, clocks y límites
  del modelo; nunca presentar un supuesto como tarifa, profundidad o pago real.
- Una referencia diaria de cuotaparte o cierre tiene una obligación y calendario
  propios. No heredar automáticamente la ventana de un escáner spot. Cuota o
  autenticación compartida diferida no equivalen a identidad inválida del fondo.
- Conservar la identidad y procedencia del catálogo y del histórico. El scanner
  IOL recertifica en rueda ficha, moneda, plazo, negocio y libro por clave
  exacta. Los contratos especializados requieren fuentes y recibos acreditados
  por familia. Una clave ambigua queda en HOLD.
- Readiness es por instrumento y fail-closed. `ALL_CONTRACT_FAMILIES` no significa
  todos READY; CI verde, más operaciones o un replay rentable no prueban edge.
- Cambios de estrategia conservan baseline, causalidad temporal y costos;
  evaluar únicamente contrafácticos posrueda desde capturas factuales PAPER.
  No hay autoridad de entrada o salida en los resultados contrafácticos.
  Preservar linaje y datos.

## Evidencia y cierre

Usar `PROPUESTO`, `DESARROLLADO`, `COMMITTEADO`, `EN_GITHUB`,
`ARTEFACTO_VALIDADO`, `DESPLEGADO`, `VALIDADO_RUNTIME`, `NO_VERIFICADO`, `BLOQUEADO`.
GitHub/SHA prueba código; Actions prueba pipeline; manifest/digest prueba paquete;
runtime prueba instalación; DB/logs/APIs prueban comportamiento. El chat no es
fuente de verdad operacional. Workflow SUCCESS no equivale a runtime correcto.

La regla anti-alucinación es permanente: cada afirmación de implementación,
prueba, despliegue, estado financiero u operativo debe distinguir observación,
hipótesis, RCA y propuesta. Identificar alcance, fuente y corte UTC/ART;
vincular el SHA/árbol, run/intento/job, ID/digest de artefacto, identidad
instalada y recibo DB/log/API según la capa que se afirma. Incluir denominador,
resultado, excepciones y límite material; un ensayo sintético no certifica
una ejecución física, ni un checkout afirma qué está instalado. No inventar
permisos, errores, tiempos, métricas, órdenes, causas, identidades o resultados.
Si no existe evidencia suficiente, marcar NO_VERIFICADO; una contradicción
o rechazo medido se registra BLOQUEADO cuando afecta la acción correspondiente.
No convertir falta de evidencia en PASS, ni omitir/reescribir un RED previo.
Ninguna afirmación asciende de estado por inferencia, consenso, resumen de chat
o un recibo de otra capa. Antes de aceptar un cambio, comprobar estos vínculos
y la evidencia pertinente; las pruebas del alcance no se suman como casos
únicos si se solapan.

Cerrar incidentes significativos con `ERROR → RCA → FIX → GUARD → TEST → EVIDENCIA`;
dejar defensa permanente cuando sea técnicamente posible y explicar cualquier
límite. Registrar sólo el delta útil: cambio, SHA/PR, pruebas, recibo o
`NO_VERIFICADO`, pendiente y siguiente acción. Liberar ownership al terminar.
