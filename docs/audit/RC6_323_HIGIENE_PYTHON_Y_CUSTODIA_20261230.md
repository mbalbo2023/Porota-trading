# RC6 #323 — higiene, redundancias y disposición del histórico técnico
Corte 30/12/2026 ART. Informe para PR #1492, base protegida
`3412b640c3f66d0fbd5affb0a4bf507faa1a8640`
(árbol `aa36315549252b2939338fc7acecc0fb9bae612d`).
La medición estática inicial del candidato se hizo sobre el árbol
`20fb3376391d383db4765b78a778aba9a5f7d224` más los cambios locales iniciales
IOL, FCI, T−10 y riesgo causal. No es una medición física ni prueba de módulos cargados.
No se otorga autoridad de GO, ejecución real, despliegue ni disposición de datos.

## 1. Histórico físico: RCA, evidencia y cierre exigido

- [Promote 52742119911](https://github.com/mbalbo2023/Porota-trading/actions/runs/52742119911):
  preflight `TOTAL_BYTES`: 2.293.366.084 bytes acumulados > 2.147.483.648.
  Esa cifra fue un límite inferior antes de terminar el inventario, no el tamaño
  de un archivo ni el espacio reclamable. Una falla anterior de acceso era un
  incidente diferente.
- [Promote 52764168258](https://github.com/mbalbo2023/Porota-trading/actions/runs/52764168258):
  instalación física del candidato, resultado postflight FAILURE. El recibo
  V3 registra **286 archivos / 300 entradas / 2.979.393.526 bytes lógicos**
  (2,775 GiB), agregado SHA-256
  `b736cc15caba88c4115278b0e059326787fc7f82b55cee5a2e97602917da8bd6`.
  Se preservó el histórico no-COLD2 en esa instalación. No equivale a 286
  archivos descartables. No hay tamaño máximo individual/bytes asignados
  verificados ni recibo de eliminación.
- El sucesor de diagnóstico del PR incorpora censo metadata-only de máximo individual lógico/asignado dentro del mismo recorrido V3, 286/300 ancla histórica y roles fijos. Es código de diagnóstico protegido, no recibo actual, no abre SQLite, no autoriza eliminar.
- La corrección anterior separó la custodia de las rutas descomisionadas y
  aplicó el límite revisado de 3 GiB. No se debe volver a aumentar a ciegas.
- El clasificador lógico existente y el plan puro incluido en este candidato
  solamente aceptan un grupo de segmentos si el inventario original coincide
  exactamente, el manifiesto es completo, no existen sidecars pendientes y
  todos los segmentos tienen equivalencia de contenido nativo demostrada.
  Se preservan los grupos ambiguos, los registros de salidas y todo dato de
  trading/custodia necesario. La proyección nunca retorna autoridad de borrado.
  Suite localizada del clasificador y plan: 22 PASS, datos sintéticos.
- Para certificar eliminación física: censo nuevo exacto, digest/custodia
  vigente, ficheros identificados por identidad no por nombre/tamaño, prueba
  independiente de contenido y ausencia de consumidores/sidecars, transición
  explícitamente autorizada de custodia, mutex global, PAPER pausado, cero
  órdenes reales verificado y ejecución por GitHub Actions; comprobar cambio
  de inventario, espacio asignado/libre real y conservación de ledger,
  conciliación, salidas e histórico financiero. No usar rm indiscriminado,
  ni modificar el recibo original. A fecha de este informe, la eliminación
  física sigue NO_VERIFICADO/BLOQUEADA por falta de esa evidencia.

## 2. Código cuya retirada ya consta en Git

Ausencia observada en árbol de revisión, con custodia de origen establecida
en las fuentes citadas (no es una nueva eliminación de este PR):

| Archivo retirado | Custodia fuente |
|---|---|
| `rc6_performance/capture.py` | `RC6_PERFORMANCE_RETIREMENT_SOURCE_CUSTODY_20261227.json` |
| `rc6_performance/report.py` | `RC6_PERFORMANCE_READER_RETIREMENT_SOURCE_CUSTODY_20261229.json` |
| `rc6_performance/segments.py` | misma |
| `scripts/rc6_performance_report.py` | misma |
| `tests/performance_archive_fixture.py` | misma |
| `rc6_performance/controller_timing.py` | `RC6_PERFORMANCE_TIMING_RETIREMENT_SOURCE_CUSTODY_20261229.json` |
| `rc6_performance/writer_timing.py` | misma |
| `rc6_paper_selector_timing.py` | `RC6_SELECTOR_TIMING_READER_RETIREMENT_SOURCE_CUSTODY_20261229.json` |
| `tests/test_rc6_paper_selector_timing.py` | misma |

Fuente: archivos de custodia en `docs/audit/`. Las pruebas retiradas eran
exclusivas de mecanismos retirados, con selectores contabilizados; preservar
pruebas de economía, salida, integridad, capacidad y regresiones nativas.
El módulo de etiquetas de la campaña antigua fue retirado previamente por no tener consumidores,
con guardia de no reintroducción y evidencia en
`RC6_323_MODULE_INVENTORY_NATIVE_SCALE_RCA_20261227.md`.
No afirmar retiro completo de todo archivo con nombre legado; los contratos
históricos y negaciones de ejecución pueden ser requerimientos.

## 3. Censo estático actualizado, sin interpretar disco como RAM

El índice Git inicial de PR #1492 contenía 1.815 archivos Python (incluye QA).
La exploración inicial de source_files() de la guardia de arquitectura, que
excluye QA y documentación, analizó 739 archivos, sin error de parseo:
2.451 aristas explícitas, 16 componentes cíclicos, 164 módulos involucrados,
601 aristas cíclicas, 0 sitios dinámicos neutrales no resueltos alcanzables
desde PAPER, guardia PASS. La anterior auditoría de 26/12 utilizó un árbol y
una clasificación diferentes; no comparar porcentajes directamente.
El inventario de módulos raíz clasificó 378: 270 alcanzables desde raíces,
47 sólo QA, 29 CLI/build, 16 scheduler, 4 legacy retirados con contratos
históricos y otros 12 con roles específicos. Cero REVIEW_REQUIRED en ese
inventario, que no sustituye prueba física de ejecución.

- Archivos fuente completos duplicados por SHA-256: **0 grupos**.
- Archivos fuente completos duplicados por AST exacto: **0 grupos**.
- Funciones AST exactas en archivos distintos, >=100 nodos AST: **22 grupos**.
  No se incluyó similitud aproximada ni renombrado de variables; no hay
  estimación automática de ahorro en bytes/RAM/latencia.
- Clasificación verificable de grupos:
  - 8 grupos introspección/publicación HF4/HF6 vs RC6: funciones auxiliares,
    compare/main, escritura atómica, publicación/status. Existen manifiestos,
    scripts/servicios legacy y QA vinculados. Candidatos a retirar tras
    transferencia verificable de consumidores; no eliminación a ciegas.
  - 3 grupos de contratos RC4/RC6: calendario de política local y normalizador
    de instrumentos/opciones; están bajo QA/compatibilidad histórica.
  - 4 grupos de transporte compartido vs transporte neutral read-only:
    identidad de proceso, permiso, handler y cierre. Consumidores y límites de
    autoridad distintos; no fusionarlos sin contrato de seguridad equivalente.
  - 6 grupos actor diagnóstico V1/V2: lectura exacta, fuentes instaladas,
    loader, audit hook, argv docker y sidecars; V1 pertenece a autoridad
    consumida e inmutable, V2 es sucesor de fuente. No repinar o modificar
    V1 para reducir conteo. Retención explícita.
  - 1 grupo filtro de perfiles contrafácticos: duplicación deliberada de
    contrato de captura sin imports/evaluación; equivalencia de funciones
    y política ya probada por regressión, independencia PAPER/postcierre.
- No existen candidatos DELETE_SAFE demostrados por este censo. La ausencia
  de import estático no prueba inutilidad: entradas host, scripts, YAML,
  artefactos probados, consumidores externos y archivos de custodia cuentan.
  Mantener salidas, posiciones, riesgo, identidades, controles y pruebas.

### Censo del árbol integrado tras el sucesor de diagnóstico amplio

1.836 Python tracked (incluye QA); 748 fuentes en la guardia estática,
2.487 aristas explícitas, 16 componentes cíclicos; PASS arquitectura.
Cero archivos fuente completos duplicados tanto por contenido como AST.
**24 grupos de funciones exactas**, dos más que el censo inicial:
`binding` y `main` del actor de metadatos amplio frente a V2 FCI;
cinco grupos existentes amplían sus miembros al nuevo actor. Corresponden
a construcción standalone, autoridad/entrada estrictamente versionadas,
no a duplicaciones de workers del motor. No se falsifica una reducción
de líneas o archivos; las nuevas pruebas y el diagnóstico necesario
amplían la fuente. Los otros 16 grupos mantienen la división descrita arriba.

### Recomendaciones y aceptación de higiene
El candidato también incorpora el modo opcional `--redundancy` en la
guardia de arquitectura existente, sin servicio nuevo ni costo extra en el
camino ordinario de CI. Reutiliza la misma selección de archivos, compara
contenido y AST exactos, emite grupos reproducibles y jamás autoridad de
borrado. La regresión comprueba duplicados exactos, diferencias de comentario,
código semánticamente distinto, exclusión de QA y ausencia de modificación.
El plan de custodia reutiliza los límites y nombres históricos ya autorizados
del propietario de inventario; no agrega una segunda configuración de límites.

El recibo físico de #323 observó los servicios RC6 de introspección y
publicación con última ejecución exit_status=1 (13:35 y 13:42 UTC, ambas
**anteriores** a la instalación de 13:58 UTC), timers active/enabled. La unidad
residual HF4 aparecía inactive y su timer disabled. Esto no demuestra la
salud actual ni la retirada de todos los wrappers antiguos. Por eso no
se elimina el único sucesor activo ni se supone que las versiones legacy
puedan desaparecer antes de probar consumidores y recuperar esos servicios.

No fijar una meta arbitraria de reducir 700 archivos. Retirar únicamente
rutas cuya equivalencia funcional, consumidor y ausencia de autoridad
necesaria hayan sido confirmados; mover historia a custodia no ejecutable
sin alterar bytes, no reconstruir un mecanismo retirado. Para las 8
funciones de introspección, verificar el servicio realmente instalado,
reemplazo y paridad del formato antes de mover la versión anterior.
Las métricas físicas de memoria, CPU e I/O sólo se compararán sobre el mismo
trabajo y recibos de los roles efectivamente instalados, antes/después.

## 4. Regla de cierre del PR
La auditoría estática, las pruebas sintéticas y la aprobación de CI son
evidencia de código, no de runtime. La disposición segura, el censo del
droplet, FCI, BYMA, T−10, salud de integraciones y estado de la misión
requieren evidencia contemporánea de la autoridad correspondiente. No se
confundirán pendientes bloqueados por falta de prueba con cierre.

Adenda fix-forward CI: 1.837 archivos Python tracked tras añadir una guarda de límite de fixtures source/nativo (código de QA, no proceso productivo). Se conserva el censo de 748 fuentes, 2.487 aristas y 16 ciclos; guardia PASS en nuevo código frío causal. Se añadió una defensa, no se simula una reducción de archivos ni se retiran pruebas nativas. La disposición física histórica continúa sin autorización de borrado por el plan puro.
