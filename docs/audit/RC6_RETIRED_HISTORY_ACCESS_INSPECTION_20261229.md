# #323 — Inspección distinta de metadatos ACCESS_DENIED (2026-12-29)

## Evidencia y alcance

La promoción run 52596782086 quedó BLOQUEADA en preflight, sin claim del
árbol fallido. La observación anterior run 52614869777 attempt 1 (artefacto
18184077117, ZIP SHA-256
`e6f2b420e4e7ed0ca6f02d7ff394e15518bb45b2acb08dd57929ba804fb63b17`;
recibo SHA-256
`ae33512407634bdeae950b2ac58a96bac8f6df5869f573616e00d6bbbef01154`)
tipificó RETIRED_HISTORY_ACCESS_DENIED, pero no conocía familia, operación
ni metadatos del objeto. No demuestra el objeto que originó la denegación,
estado efectivo de PAUSE, seguridad de la DB, roles vivos, ni runtime de #323.

El alcance autorizado es una sola inspección distinta, exclusivamente
metadatos READ_ONLY de las raíces fijas y con los mismos límites de recorrido,
identidad de Droplet/cuenta, locks compartidos preexistentes, y comprobaciones
pre/post del recibo del predecesor, PAUSE persistente y ausencia de claim.
El nuevo workflow verifica el recibo fallido y el artefacto de la observación
anterior antes de habilitar las credenciales de host. Sin entrada de comando
o rutas arbitrarias, sin lectura de payload histórico o SQLite, sin apertura
de permisos, sin elevación ni mutación. Se informa familia, operación, motivo
tipificado y metadatos observados sólo en el grado que el recorrido permite;
no se asegura contenido, permisos ACL ni identidad de un objeto inaccesible.
No se producen datos comerciales, paths privados ni mensajes de error brutos.

## Defensa de autoridad

La ruta de fuente consumida se retira; su revisión, pruebas, documentación,
módulos y YAML exactos quedan en custodia inerte
`RC6_RETIRED_HISTORY_PRECLAIM_READONLY_SOURCE_CUSTODY_20261229.json`, enlazados
a sus hashes originales. El nuevo catálogo conserva las 15 coordenadas
anteriores y permite una sola coordenada distinta de diagnóstico temporal.
El guard verifica la forma exacta del workflow, pins de fuente y custodia,
rechaza reintroducción de la ruta anterior, y sólo admite la transición en
`CONFIGURED_MAIN / GITHUB_MANAGED_V1`. El workflow no admite inputs ni forks:
ref main protegido, propietario y actor desencadenante exactos, run_number
1 y run_attempt 1, con mutex rc6-unified-paper-deploy sin cancelación.
La misma identidad SSH es general; esto NO certifica RBAC server-side
READ_ONLY ni exclusividad remota. El catálogo no autoriza release, artefacto,
GO, mutación ni eliminación. La ausencia en fuente no demuestra que el
workflow anterior esté deshabilitado remotamente; no redispatch.

La inspección no reemplaza custodia, preflight ni un recibo de runtime;
si es incompleta, conserva HOLD. Retirar esta autoridad temporal antes
del candidato de producto final; integrar solamente el delta causal con
regresiones, CI exacta, Predeploy nuevo y Promote único. Sin intervención
manual, reactivación o rollback.

## Estado de evidencia

Documento de alcance/guard y RCA tipificado anterior. Ejecución de la
inspección distinta, RCA de objeto exacto, nuevos tests en CI y estado físico
actual: NO_VERIFICADO hasta sus recibos verificables.
