# RC6 #323 — identidad global del ledger y workspace en el preflight rootless

Base exacta `a9604e75ceb01628e67acdd92206b5046d66d6ca`
(tree `5d04d4fb9fa3de030d2dbaea0ed6a34c6cad3b2a`, equivalente al
head remoto `02df8233f6433870d9421e6ac4d962c5bf5413be`).
Alcance aislado OFFHOST, hallazgos #1093/8132688629 y #1093/8132773231.
No se acredita falla física, operación real, deploy ni estado de la base
en el servidor.

## ERROR → RCA

`scripts/porota_rootless_host.py::database_snapshot` consultaba dos tablas
filtrando por ID 1 antes de verificar cardinalidad. Una base importada o
malformada, sin el CHECK canónico, podía contener una segunda fila de otro
ID sin ser rechazada. SQLite también considera REAL 1.0 igual a INTEGER 1
en el filtro. El workspace aceptaba valores numéricos/binarios de dataset
por coerción a texto y comprobaba sólo el valor truthy. Además, SQLite no
vinculaba los dos SELECT a una misma transacción explícita: en WAL una
escritura concurrente podía cambiar el workspace entre lecturas.

El camino anterior podía emitir una prueba `PRODUCTION_PAPER/0` e identidad
de dataset que no describía una única vista. El preflight usa el recibo
antes de mutaciones posteriores, y la verificación de inventario integral
tiene una comprobación independiente de cardinalidad; no se demostró una
aceptación integral errónea de un despliegue. Los datos adversariales en
esta regresión son sintéticos.

## FIX → GUARD

- Reutiliza el predicado puro `exact_paper_ledger_zero` del módulo de
  identidad existente (límite de dos filas global, cardinalidad 1,
  ID entero exacto 1, modo PAPER y contador entero exacto 0).
- Comprueba `paper_workspace` con SELECT global LIMIT 2, exactamente una
  fila, tipo/valor de ID exactos y `dataset_id` texto no vacío; conserva
  el SHA256 de sus bytes UTF-8 en una fila legítima. No modifica schema,
  namespace, identificador ni formato del recibo.
- `mode=ro`, `PRAGMA query_only=ON` y `BEGIN` unen ambos SELECT al mismo
  snapshot. Conserva alias/sidecar/inodo y los códigos
  PAPER_DATABASE_SAFETY/PAPER_DATABASE_UNREADABLE. Cerrar la conexión
  no escribe datos.
- El import es local a la función: la operación bootstrap prepare no
  consulta la base y transfiere solamente los scripts host/setup;
  los caminos deploy/migrate y postflight que sí la consultan transfieren
  el checkout completo verificado.

## TESTS → EVIDENCIA

La regresión usa SQLite real local, fixtures sin afinidad para probar clases
almacenadas y 23 combinaciones adversariales, más una conexión WAL separada
que modifica ambas tablas entre lecturas de un lector instrumentado.
Confirma que la lectura mantiene query_only y una única transacción, devuelve
el SHA de la identidad previa y rechaza el estado nuevo al invocar el control
posterior. Los casos inválidos no alteran los bytes de su archivo.

- RED antes: 25 casos JUnit, 8 fallos (7 aceptaciones adversariales y
  mezcla de snapshots; 0 errores, 0 skip).
  XML SHA256 `095db5088b8130f4092c884ab03f627e27dbea5cd6f88ceeb18f5ec503bbb84f`.
- GREEN focal: 28 casos JUnit, 0 fallos/errores/skip; incluye controles de
  base ausente, alias, recibo válido e inode.
  XML SHA256 `98da98a4a55ccd89d1f30eeed3e6dadb10fd36a50ea5e939dfc0776c5af8d394`.
- GREEN archivo completo afectado: 215 casos JUnit, 0 fallos/errores/skip
  (`tests/test_porota_rootless_host.py`).
  XML SHA256 `9c42918d1c04828463a1e281ebc09ff6d4f1d70353945ffcebf9faae350f9023`.
- Inventario estático de arquitectura PASS, cero unresolved PAPER.
  No se ejecutó producto, host, API de mercado, runtime ni orden real.
  CI remoto del sucesor / prueba física: NO_VERIFICADO.
