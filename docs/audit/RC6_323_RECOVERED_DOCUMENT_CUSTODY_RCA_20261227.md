# RC6 #323 — Reconciliación de custodia documental recuperada

Fuente base exacta 80efa245862896854c6a73d57c6ed05ec75b518b.
El guard estricto detectó un registro histórico ampliado sin actualizar su digest,
y un RCA de routing nuevo que cita el texto anterior como evidencia. No son
capacidad operativa. Se revisaron los dos archivos completos y el delta:
- El commit 79f8916 agregó dos registros de custodia, no alteró los anteriores.
  Se verificaron los dos blobs del commit 01393f96, sus SHA256 y los siete
  selectores mediante AST. La proyección histórica eliminada cubría cuatro
  pruebas (archivo ausente); el archivo mixto conserva las nuevas pruebas
  actuales de reloj y resolución. El sucesor indicado existe y las regresiones
  del delta de colecta se verificaron de forma separada (120 casos).
- El RCA del commit 98fbfeb1 es sólo evidencia histórica del contrato V3 y su
  reemplazo V4, incluyendo derivación independiente de goldens y no autoridad.

Se fijaron exclusivamente sus dos hashes exactos en el ledger existente.
No se amplió ningún patrón, allowlist ejecutable, selector, ni permiso de
release. La regresión de custodia rechaza cambios de un byte, archivos vivos
fuera de los paths exactos y referencias no clasificadas. El resultado de retiro
continúa REVIEW_REQUIRED; actualizar dos recibos no declara retiro total.

Complemento: el guard del HEAD recuperado también marcaba dos referencias
al ejecutor de transición exacta de índices SQLite en el único adaptador de
deploy autorizado por el fence (`scripts/rc6_sqlite_index_deploy.py`). El módulo
no ofrece CLI ni mutación al inicio; comprueba identidad de archivo, reserva,
exclusividad de SQLite, barrera de despliegue y ausencia de otros lectores antes
y después de ejecutar sólo el plan medido. Es un control de retiro de índices,
no un lector operativo de índices retirados. Se fijan exclusivamente el import
exacto y la función `perform` preexistente, sin modificar el ejecutor o la
barrera. Una referencia nueva fuera de esos spans y alteración de los bytes
revisados siguen siendo rojas; el contrato de transición y las pruebas de su
seguridad quedan intactos.
