# RC6 #323 — anti-caller for retired PPI benchmark

**Estado:** PROPUESTO local, source-only, `SOURCE_BRIDGE_HOLD`. Base exacta `a9604e75ceb01628e67acdd92206b5046d66d6ca`, tree `5d04d4fb9fa3de030d2dbaea0ed6a34c6cad3b2a`. Delta aislado con sólo este RCA y su prueba; publicación/índice/CI reservados al publicador único. Sin operaciones guest, PPI, Watch, credenciales o Actions.

## ERROR → RCA

El CLI histórico `scripts/rc6_ppi_capacity_benchmark.py:36-42` ya bloquea la adquisición live y admite únicamente revisión local de recibos. El planner público exige IOL_REST y no admite capacidad experimental PPI. El controller de capacidad rechaza SHADOW/APPROVED como autoridad dinámica. Estos fixes previos se conservan.

Sin embargo, `rc6_dynamic_universe/benchmark.py:208-253` retiene el callable histórico `run_benchmark`, con reader real por defecto; dentro de OPEN y con datos/credenciales/lease exigidos, puede intentar construir el reader y solicitar login. Su uso histórico sintético intercepta la red y simula el lease. No se identificó un caller operacional actual, ni se realizó un login, lectura de credencial o petición remota. El riesgo es de **reentrada potencial**, no un error live ni una concesión de autoridad SHADOW constatada.

La guarda léxica actual no reconoce ni el nombre calificado del módulo ni su vía de importación desde el paquete. El guard anti-caller de A665/A724/A726/A730 sólo cubre esos cuatro módulos. La arquitectura general tampoco declara este API retirado como frontera específica. La imagen fuente incluye el módulo para las pruebas históricas; eliminarlo o alterar la matemática/fixtures no corresponde a este scope.

## FIX → GUARD

`tests/test_rc6_retired_benchmark_callers.py` reutiliza el inventario de fuentes y la selección de callers del guard anti-caller existente, en checkout Git y en la alternativa de árbol materializado sin .git. Rechaza reintroducción del módulo exacto y duplicación de su ruta; reconoce imports absolutos y relativos, alias/modulo-miembro, import dinámico literal (incluye parámetros keyword, literal plegado y escape), y referencias de invocación explícitas en shell, Actions, systemd y JSON. No prohibe nombres genéricos de benchmark ni selectores históricos. Conserva el propio módulo histórico y sus tests; no modifica el CLI offline, v1, reader, SDK, scheduler, proveedor ni budget.

El control es estático y conservador: una referencia textual al módulo exacto en fuente/config operacional requiere revisión, no acredita una llamada física. Markdown histórico y fixtures bajo tests no son callers; el código ejecutable bajo docs sigue escaneado. No demuestra ausencia de nombres construidos arbitrariamente, código externo, fuentes fuera del inventario o estado instalado en runtime. El guard no importa ni ejecuta el benchmark, ni concede autoridad.

## TEST → EVIDENCIA

Todas las pruebas fueron locales con el venv existente; los mutantes son archivos sintéticos temporales, no modificaciones al árbol compartido.

- RED inicial 19/19 mutantes inesperadamente aceptados; exit 1 (27/12/2026 19:51:01 ART). JUnit SHA256 `0ba43ccd555cfcc2e53378f992352f38494889f34895802766c12d6d7538eb23`.
- Primer GREEN 21/21 (incl. árbol fuente real y compatibilidad explícita); exit 0. JUnit SHA256 `ef1f7381b61d392bed56fa47111f716982f7a6565c7494f409709af4d6472c3c`.
- RED adicional: parámetro keyword de import relativo omitido, 1/4 falla esperada (tres controles pasan); exit 1. JUnit SHA256 `864ac58004c018c7867824ebd0aa0a3adc3127333e2eb0ac1f79719dff233155`.
- GREEN final 25/25, 0 errores/fallos/skips, exit 0 (19:53:12 ART). JUnit SHA256 `c8b1eb208d7bd9ec3f4a8c1fd1e9870eea76e32432c43c402851e3a80a995385`.
- Cruce de guard existente y CLI offline histórico 31/31, 0 errores/fallos/skips, exit 0 (19:52:30 ART). JUnit SHA256 `4d346e8d17eaa25f05a99aaededebd06f0b9b63ba902025e6a0bf37c301debe3`.

No se repitió suite completa ni se omitió/inactivó un test. La integración del índice, discovery y cualquier policy pin aplicable se verifica por separado con el publicador; no implica CI hosted aprobado. No se publica ni se activa ruta nueva. Estado de custodia física y runtime permanece NO_VERIFICADO; HOLD.

## Revisión independiente — aliases del loader builtin

En el delta `c6f7c8c340232674f4fa8bfbfe6956a61b965739`, la revisión detectó dos referencias literales al paquete y miembro retirado que no eran reconocidas: llamada a `builtins.__import__` bajo alias de módulo y alias de la importación directa de `__import__` desde builtins. El import real no se ejecutó; sólo se analizó código sintético. El sucesor resuelve esos dos orígenes AST exactos y vuelve a aplicar la identificación del package y fromlist, sin confundir otros atributos/nombres con este API.

- RED independiente 2/2 mutantes inesperadamente aceptados, exit 1 (19:55:10 ART). JUnit SHA256 `7c28219611a69f11302cee6df69a138e91a95e5cebf57b89ce16c55084a3a2ff`.
- GREEN final sucesor 27/27, 0 errores/fallos/skips, exit 0 (19:55:23 ART). JUnit SHA256 `e49e89809b609c4d20fe4f0586aaf15a4a1679adf83eb7890144dfa9818d80cc`. Los 31 controles relacionados previos no cambiaron, no se repiten.

Los límites del análisis estático, custodia histórica, alcance source-only y SOURCE_BRIDGE_HOLD continúan intactos.
