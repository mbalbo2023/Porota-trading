# RC6 #323 — prueba exacta de cero órdenes reales

Cambio de fuente local, base original `27e0e2848ec6abfbe9cfce21b0659701e4ea158c`,
en la misma rama aislada que el fix de cobertura de retiro. Sin llamadas al
Droplet, publicación, servicios, mercados ni proveedores.

## ERROR → RCA

El publicador convertía el contador mediante `int(value or 0)`. Una ausencia,
un valor nulo, booleano, decimal fraccionario u otro valor malformado podía
convertirse en cero o provocar una excepción. Con cardinalidad inválida de las
filas observadoras, seleccionaba la primera fila. El consumidor validaba la
estructura y ciertos recibos, pero no reevaluaba el contador ni los motivos de
bloqueo; aceptaba una envoltura `COMPLETE` forjada incluso bajo el contrato
histórico.

## FIX → GUARD

- El publicador exige una sola fila observadora, con ID entero exacto igual a 1.
- El contador se conserva sólo cuando su tipo es exactamente entero y el valor
  no es negativo. Si falta o es inválido, se publica `NO_VERIFICADO` y el motivo
  `REAL_ORDERS_SENT_NO_VERIFICADO`, con estado `BLOCKED`. Un contador positivo sigue
  bloqueado con `REAL_ORDERS_SENT_NONZERO`.
- El consumidor vuelve a calcular los predicados de seguridad. Una prueba
  inválida no puede presentarse como `COMPLETE` y un bloqueo requiere su motivo
  correspondiente. No se ha modificado el esquema del recibo histórico ni los
  bytes de archivos archivados; el fixture históricamente válido sigue pasando.
- No se altera el contrato de las rutas de órdenes ni la observación de servicios.
  La afinidad de SQLite puede almacenar como entero un valor proporcionado de
  otro tipo cuando es exactamente convertible. La prueba verifica el tipo de
  almacenamiento devuelto, no afirma conocer el tipo original de una escritura.

## TEST / EVIDENCIA

31 casos nuevos reprodujeron el fallo (31 fallidos con código base): tipos
inválidos, lectura de SQLite, cardinalidad ambigua, envolturas forjadas actuales
e históricas, y bloqueos incompatibles con su causa. Con el fix: 126 pruebas
superadas, 0 fallos, 0 errores, 0 omitidas, en los módulos
`tests/test_ws_infra_12_runtime_evidence.py` y `tests/test_rc6_299_runtime_publisher.py`
con el entorno diagnóstico local y su SDK archivado. JUnit SHA256
`2fa1f67950a33edac86529fc070c4d6a95638d7bbeec1d8feb0d0788426b9b16`.

Estado: desarrollado y probado localmente. No constituye evidencia de que el
Droplet esté actualizado, ni de que su contador valga cero: eso requiere un
recibo válido de runtime ligado a despliegue y revisión exactos.
