# RC6 #323 — motivos de rechazo del códec PAPER y del calendario FCI

Base exacta `b2ea56301ccca97b6302b6b82a0c90dbf2f863b3`. Desarrollo y QA
locales en rama aislada, sin publicación, llamadas a proveedores ni acciones
sobre el Droplet.

## ERROR → RCA → FIX

El códec canónico usado por la traza, el preopen y la evidencia nativa,
y el calendario usado por el gateway y runtime FCI, todavía emitían motivos
de error nombrados bajo una modalidad retirada. No eran una autorización de
ejecución, pero confundían el diagnóstico actual con el contrato histórico.
El cambio es exclusivamente de seis literales de rechazo:

- `PAPER_CANONICAL_STREAM_NOT_ASCII` en los dos caminos de comprobación ASCII.
- `PAPER_STREAM_CANONICAL_ENCODER_REQUIRED` para configuración incompatible
  del codificador canónico.
- `FCI_SETTLEMENT_CALENDAR_UNKNOWN` al salir del año auditado, agotar la
  búsqueda o solicitar la fecha de valuación fuera del calendario.

Se conserva la implementación de la codificación exacta, los bytes y el digest
válidos, el predicado nativo, las fechas auditadas y el bloqueo fail-closed.
La búsqueda de consumidores de los valores anteriores no encontró comparadores
operativos; la lista de nombres del lector de custodia A665 se conserva
intacta porque interpreta pruebas de la época anterior. No se han rehecho
recibos, fixtures ni archivos históricos.

## GUARD → TEST → EVIDENCIA

10 nuevos casos de rechazo reproducen los literales anteriores en la base y
pasan con los motivos actuales. Dos controles válidos pasan tanto en la base
como con el cambio (bytes/digest y calendario). La selección de 13 módulos
cubrió el códec y su extensión nativa, traza, streaming de checkpoint,
selector PAPER, NAV FCI, estrategia, runtime y liquidación, lector A665 y guard
de retiro. Resultado: 330 pruebas y 25 subpruebas aprobadas. Se observaron
6 fallos de fixtures A665 que intentan leer el workflow retirado
`rc6-a665-cold-queue-readonly.yml`; los mismos seis se reprodujeron sobre la
base intacta, con el mismo `FileNotFoundError`. No se restauró dicho workflow.

JUnit SHA256 `dfbd7a1de20c19faaf8cf502837a2f1063c58b03f13bacfea753092c1620924b`.
Log de la reproducción base de A665 SHA256
`d0b01f8cab266bd6f4c87dc584be8116808a2b377fc53232c0b42dfe30b436b8`.

Estado: DESARROLLADO y probado localmente. Los seis fallos preexistentes
impiden declarar verde la selección agregada; no acreditan una regresión de
estos dos módulos. No acredita build de artifact, instalación, mercado ni
runtime; tales estados permanecen NO_VERIFICADO.
