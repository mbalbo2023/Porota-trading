# RC6-323 — Comparación neutral de fuentes, sucesor activo versionado

Fecha: 2026-12-27. Base: `aa5d2bd2dc650f70162a474b347c919572564192`.
Ownership local y aislado: #980/8131944831. PAPER / observación solamente.
Sin acceso a servidor, proveedores, GitHub remoto, PPI Watch o workflows.

## ERROR → RCA

La reconciliación de fuentes que consume el exportador de familias emitía el
campo legado `shadow_promotion`, aun cuando su valor era únicamente el
predicado `not review` de la comparación. Este campo no era leído como
autoridad de selección, admisión o ejecución. Podía resultar verdadero para
una referencia de identidad no resuelta o una fuente complementaria sin
primaria: ausencia de conflicto no equivale a READY.

La misma constante de esquema v1 era compartida por dos envelopes diferentes:
la comparación de instrumentos y la captura pública. Cambiarla directamente
rompería lectores de la captura y los hashes fijados de la comparación v1.
La RCA no acredita una ruta de órdenes activada ni un fallo de autorización.

## FIX → GUARD

- `consolidate_observation()` genera sólo la comparación activa
  `rc6-consolidated-source-comparison-v2`, con `comparison_conflict_free` de
  tipo booleano exacto. El único productor activo que lo invoca es
  `scripts/rc6_full_universe_evidence.py`, como `source_reconciliation` dentro
  del mismo envelope externo de familias v2. Su decisión continúa basada en
  `review_status`, no en el marcador neutral.
- Se conserva el API histórico `consolidate()` con su esquema v1, campo
  anterior, orden de campos y valores exactos. La misma lógica de comparación
  y resolución alimenta ambas versiones; no se reescriben recibos históricos
  ni se repinan hashes. La captura pública `collect_public_sources()` y sus
  validadores conservan el esquema v1 y su forma `sources`, sin incorporar
  el envelope de comparación.
- Identidades, relojes, conflictos, completitud, selección elegible,
  procedencia y todas las demás propiedades permanecen idénticas. Ambos
  envelopes mantienen `OBSERVE_ONLY`, `entry_authority=false` y
  `real_money_authorized=false`; cada fila también conserva
  `live_decision_authority=false`. No hay nueva autoridad ni acceso de red.
- El alias histórico de evidencia runtime y el contrato de PPI Watch quedan
  fuera del scope. Este cambio no autoriza ninguna operación sobre ellos.

## TEST → EVIDENCIA

- RED: ocho casos nuevos del contrato unitario fallaron por falta del
  entrypoint v2; la prueba del exportador real falló por emitir el esquema v1
  en `source_reconciliation`. Pruebas sintéticas/off-host, sin red.
- GREEN: 63/63 en `test_rc6_source_consolidation.py` y
  `test_rc6_final_family_source_policy.py` (incluidos los dos hashes fijados
  de comparación v1 `a2d056a3264e22a9ccada6993ea63f3ec1ebc752ab355ae84b4a2e1063dfe83f`
  y `3c9751836e93a7688ef8cdc0e874c0b3eb10a94018f60b051fe3538e88712350`,
  sin cambios a ninguno de ellos).
- Paridad JSON sin ordenar campos: 7/7 fixtures comparados byte por byte con
  el código base, mediante carga local del archivo obtenido de `git show`.
  Incluyen coincidencia, discrepancia vigente, duplicado, identidad no
  vinculada, complemento sin primaria, dato obsoleto y colección vacía.
- Cruce de lectores: 188/188 pruebas productivas focalizadas en join,
  selector de fuente pública, pipeline BYMA, layouts de familia A420,
  readiness, diagnóstico A410 y snapshot A385. Una corrida sin las
  exclusiones gobernadas registró 188/192: cuatro pruebas de existencia de
  workflows retirados A410/A420 fallaron porque dichos archivos tampoco
  existen en la base. Los cuatro node IDs ya están declarados exactamente en
  `.github/control-ci-scopes.json` y `ops/policy/rc6-dual-suite-plan-v1.json`;
  el segundo cruce aplicó sólo esas exclusiones preexistentes. No se agregó
  ni modificó ninguna exclusión.

Estado: DESARROLLADO y probado localmente, no publicado; CI del candidato
actual, artefacto, despliegue y runtime de este sucesor NO_VERIFICADO.
