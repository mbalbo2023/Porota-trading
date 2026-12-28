# RC6 #323 — prueba exacta de seguridad de snapshots sanitizados

**Estado:** PROPUESTO local, `SOURCE_BRIDGE_HOLD`. Base exacta `a9604e75ceb01628e67acdd92206b5046d66d6ca`, tree `5d04d4fb9fa3de030d2dbaea0ed6a34c6cad3b2a`. Alcance exclusivo del exportador offhost `rc6_audit_evidence/package.py`, regresión y este RCA. Sin modificaciones de guest, runtime, scheduler, proveedor, credenciales, repositorio remoto o workflows. Publicación e integración reservadas al publicador único.

## ERROR → RCA

El exportador de veinte sesiones sanitizadas aplicaba `WHERE id=1 LIMIT 2` al leer `observer_state`; de este modo excluía otras filas antes de probar la cardinalidad global. También una única fila con clase de almacenamiento REAL `id=1.0` satisfacía el filtro. La base canónica en `be_paper_engine.py` contiene `id INTEGER PRIMARY KEY CHECK(id=1)`, pero una fuente importada, histórica o corrupta no tiene por qué conservar esa restricción ni las afinidades canónicas.

Reproducción offhost previa al cambio: fuente SQLite sintética explícita con dos filas `(1, PRODUCTION_PAPER, 0)` y `(2, PRODUCTION_PAPER, 7)`, una posición spot OPEN y un único fill BUY_SIMULATED. El predicado común exacto devolvió `False`, pero `export_package` publicó `PACKAGE_RECOMPUTED`, `real_orders_sent=0`, `source_safety=SNAPSHOT_PRODUCTION_PAPER_ZERO_REAL_ORDERS`; `verify_package` devolvió `RECOMPUTED`. El mismo recibo mantenía `EXTERNAL_EVIDENCE_PENDING_UNTIL_SOURCE_OWNER_RECONCILIATION`. La autenticación de fuentes siempre es externa: el defecto es una afirmación local de seguridad insuficientemente respaldada, no prueba de órdenes reales, de datos operativos corruptos ni de concesión de autoridad.

La RCA de `3ab0aa3` (`RC6_323_EXACT_PAPER_LEDGER_ZERO_RCA_20261227.md`) documentó el mismo mecanismo en las fronteras de lectura del selector; no cubría este exportador. `package.py` y `recompute.py` son componentes de lectura/recomputación offhost, no un consumidor de admisión ni un motor SHADOW.

## FIX → GUARD

- Reutilizar `exact_paper_ledger_zero` de `rc6_workspace_identity_contract.py`, dentro de la misma conexión copiada, transacción de lectura y authorizer existentes. El predicado consulta `observer_state LIMIT 2` sin filtro: requiere una sola fila global, ID entero exacto 1, modo `PRODUCTION_PAPER` y contador entero exacto 0.
- Conservar el motivo `PAPER_SOURCE_SAFETY_REQUIRED`; ningún paquete se publica al fallar. No se altera el tratamiento de errores SQLite ni los límites de fuente/snapshot/exportación.
- Conservar lectores, esquema, datos y etiquetas históricas v1/v2 (incluido el valor de wire `PAPER/SHADOW`) y el requisito externo de reconciliación. No hay nuevo schema, nuevo proveedor, ni autorización operativa. Paquetes previos no se reescriben ni se certifican retroactivamente: verificar sus bytes y semántica no autentica su origen.
- El predicado acredita la clase de almacenamiento retornada por SQLite, no el tipo previo a una eventual conversión de afinidad. Los tests importados sin afinidad reproducen tipos incorrectos en forma real; los controles válidos prueban también la forma canónica de INTEGER y CHECK.

## TEST → EVIDENCIA

Pruebas locales únicamente; fixtures SQLite temporales, pseudónimos sintéticos y destino privado fuera del checkout. Cada rechazo exige el código exacto y ausencia de todo destino/archivo residual. Los casos GREEN contrastan bytes SHA256, dispositivo/inodo, permisos, size, atime, mtime, ctime y sidecars de la fuente antes/después; no se abre la fuente original en modo escritura por el exportador. Los controles de validación v1 conservan el manifiesto y el resultado `RECOMPUTED`; las suites adyacentes cubren v1/v2 con voids administrativos spot y FI.

- RED 14 casos, 4 fallos esperados (fila adicional nonzero, fila adicional zero, fila adicional nonzero anterior al ID 1 y REAL id), 10 controles pasan, exit 1 (27/12/2026 20:02:37 ART). JUnit SHA256 `fece0575450f00e04d168e9776d38a5de9d94d6c2b652b04f139d4c4baaaddde`.
- GREEN focal 14/14, 0 errores/fallos/skips, exit 0 (20:02:51 ART). JUnit SHA256 `81933f2ea2e939a427009355ffcaa0156e2227fac0a22dff3e1e89e4d00001f4`.
- GREEN adyacente 13/13 (`test_rc6_a207_sanitized_evidence_v2.py`, `test_rc6_fi_admin_evidence_projection.py` y dos controles de arquitectura del árbol efectivo: deuda estática y puertos/owners), 0 errores/fallos/skips, exit 0 (20:03:11 ART). JUnit SHA256 `3d68d0e90bbf86cd676e6725e47870ea3c1fff69824fc9e779cd1e5869e6e80b`.

El nuevo import apunta al contrato de lectura de STORAGE sin dependencias de runtime. Los dos controles de arquitectura local confirman que el árbol no amplía deuda ni rompe independencia. No se modifica el inventario de owners o su política. No se repitió la suite completa. Integración/índice/discovery/pipeline hosted quedan por certificar en el candidato único. No se desplegó, no se evaluó una fuente real y runtime permanece **NO_VERIFICADO**; HOLD.
