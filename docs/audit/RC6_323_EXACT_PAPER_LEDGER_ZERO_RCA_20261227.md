# RC6 #323 — prueba exacta de cero órdenes del selector PAPER

Scope #980/8131351017. Base exacta
`338325dfb64ff21fa225355b517208357507192a`. Cambio de fuente local en rama
aislada. Sin operaciones sobre servidores, proveedores, credenciales, GitHub
remoto o workflows.

## ERROR → RCA

Las cinco fronteras de lectura del selector comprobaban el modo y el contador
mediante igualdad numérica, consultando solamente la primera fila de ID 1.
Esto acepta un valor SQLite de clase REAL `0.0`, un identificador almacenado
como REAL `1.0`, o una fila aparentemente correcta dentro de una cardinalidad
corrupta. La salida del selector puede afirmar un cero que la entrada no
acredita. También la entrada directa al plan admitía `False` y `0.0` debido a
la igualdad numérica en Python, o producía una excepción de tipo imprevisto si
su objeto de seguridad no era un diccionario.

Esto es un defecto de la evidencia para observación PAPER, no prueba de envío
de órdenes reales ni autorización de ingreso. La última barrera transaccional
para admisión continúa separada. La RCA anterior del publicador de runtime
corrigió su productor y consumidor de recibos; no corregía las fronteras de
lectura de este selector.

## FIX → GUARD

- Una sola función de lectura en `rc6_workspace_identity_contract.py`, sobre
  la conexión y snapshot existentes, consulta `observer_state` con límite de
  dos filas. Requiere exactamente una fila global, ID entero exacto igual a 1,
  modo `PRODUCTION_PAPER` y `real_orders_sent` de tipo entero exacto igual a 0.
  No crea, altera, migra ni escribe la base, ni cambia transacciones.
- Las cinco fronteras usan ese predicado: metadatos del propietario, lectura
  runtime del plan, preopen, identidad para publicación y para consumo. Cada
  frontera conserva su motivo de bloqueo preexistente. No cambia el contenido,
  identidad, versión o esquema de un reporte válido.
- El plan directo exige un diccionario de seguridad y contador entero exacto
  cero. Conserva los modos aceptados y la barrera IOL ya existente; no agrega
  autoridad de ejecución ni acceso a órdenes.
- La afinidad INTEGER de SQLite puede almacenar `0.0`, `False` o texto
  numérico exactamente convertible como un INTEGER. Se acredita la clase de
  almacenamiento devuelta al lector, no se afirma conocer el tipo original de
  una escritura. Los fixtures sin afinidad preservan REAL/texto para demostrar
  el rechazo real. Las entradas directas booleanas/decimales se rechazan sin
  conversión.

## TEST / EVIDENCIA

47 casos nuevos: sobre la base, 24 reproducen el fallo y 23 controles válidos
o previamente rechazados pasan. Con el cambio: 171/171 pruebas de los cuatro
módulos focalizados y 73/73 pruebas cruzadas de retiro del selector, lectores,
identidad de workspace, seguridad del runtime y proyección del dashboard.
Cero fallos, errores u omisiones en ambas ejecuciones. Los controles de afinidad
verifican la identidad del selector y el reporte válidos, sin cambios.

- JUnit focal SHA256 `4d5fa04683ba87a039117ec767f5e6b74c831b976fe1c1bfd11a21ad541efe94`.
- Log RED SHA256 `37e112add375c97681d4bfdc743c637309040bf6cac04059b6ccb4726791ad5b`.
- JUnit cruzado SHA256 `345d47179633135d5cb72d8a7dc714ca6953b9b2569d603be99e718b50182a8e`.
- Guard de arquitectura: PASS, todos los grupos de problemas vacíos. Las dos
  nuevas importaciones al contrato compartido no introducen ciclos ni dueño
  no permitido.

Estado: desarrollado y probado localmente. La evidencia acredita el
comportamiento de los fixtures, no una actualización del Droplet, un artifact
ni un contador efectivo en producción. Runtime y despliegue NO_VERIFICADO.
