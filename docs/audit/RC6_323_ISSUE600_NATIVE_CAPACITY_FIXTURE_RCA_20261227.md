# RC6 #323 — reconciliación de fixture nativo de selección #600

Scope #980/8131575810. Base local
`c17320bb0c9c42495080b64e5a8b5ff69ce8b5dc`, árbol
`1b505581228902c41f5801c0a4dfc7d339423bcb`. Sólo prueba y registro RCA, sin
modificación del contrato de producto, pipeline, proveedor o servidor.

## ERROR → RCA

Product CI run 52175816032, job 161341530345, shard 10 RED sobre SHA
`b3761dcae23d75f6e8d4e9f997cab338e2a220ce`, árbol
`97294a465ee93b35ca3a498f29cf56311753d0dd` (idéntico al árbol local 338325d).
El diagnóstico completo identifica los dos casos de regresión #600 en la
línea 381 del fixture y la excepción `ValueError` en la línea 110 del contrato.
Diagnóstico SHA256
`e4f4f52a38735012411339b65005004f7903f3cbb4dd6a507f5aaf0bbeb2ceb9`.

El fixture `committed_selection()` emitía `capacity={}`. Desde el commit
`3e557d7b99156a655139b12fe75f5bf802e2434b`, el productor nativo exige estado de
capacidad explícito y modo `PRODUCTION_PAPER`; una capacidad vacía no acredita
la selección. La validación es deliberada y no se debe relajar. El fixture
había quedado desactualizado; no es una regresión del contrato nativo ni de la
posterior corrección de prueba del contador. Sobre c17320b se reprodujeron sólo
los dos casos afectados: ambos fallaron con
`PAPER_SELECTION_CAPACITY_NATIVE_REQUIRED`.

## FIX → GUARD → TEST

Se reemplaza exclusivamente el fixture de capacidad vacío por una envoltura
**sintética** explícitamente nativa IOL, con capacidad de un turno, identidades
medidas de ejemplo, relojes, hashes de fixture, cero órdenes reales, rutas no
llamadas y límites productivos intactos. No se atribuye medición de mercado
real a dicha envoltura. La comprobación positiva valida que el escritor y
lector conservan exactamente la capacidad entregada, incluida su modalidad.

Se mantienen todas las aserciones previas de escritura real del archivo,
lectura, revocación por fallo, vencimiento, fin de semana, digest del recibo
retenido, manipulación del digest interno, traversal e inexistencia de
artefacto. Cinco casos negativos exigen rechazo de la capacidad vacía o con
estado/modo incompleto o inválido, y ausencia de publicación física.

Prueba local focalizada: **7/7 PASS**, incluidos los dos nodos RED originales
más los cinco negativos. Cero fallos, errores u omisiones. No se repitió el
suite completo. Log RED SHA256
`f366b54dd57d838f192447d6def86c33f32bcc0bcf2c5ca58da70f7610c489b5`.
JUnit focal SHA256
`22f883465b1c5398ddc36cff0e8228afe9f9d1ead99c7dc343eecd83856bf234`.

Estado: DESARROLLADO y probado localmente. No acredita Product CI GREEN,
artifact, instalación ni runtime. Se requiere nuevo pipeline sobre el
candidato integrado exacto.
