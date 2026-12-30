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
# Retirement of the one-shot retired-history access authority

- Workflow 473620639, run 52636295595 (run number 1, attempt 1), GitHub success 2026-12-29T23:24:30Z (20:24:30 ART); authenticated artifact 18191814536, 752 bytes, SHA256 `82fbb9ad5e4b3f682aea87f4a96920e94d5fa7dfec8fbaf4080f9a1f9a14a20d`.
- Receipt 1118 bytes, SHA256 `f61b659500685a95746022b76e9a643236af56efa001e658ae13f22a82cb9317`; source commit 484eb1dcd1b4e36051e4c24c2c09ad6ab74d5d8e, tree ece541d9ee3fb58211833400f41073fc41f37b49.
- Physical result BLOCKED, RETIRED_HISTORY_INVENTORY_UNVERIFIED: cold2, COLD2_ROOT, OPEN_DIRECTORY, EACCES, depth 0, TARGET UID:GID 0:0, mode octal 0700, no owner/group match. This is metadata observation only, not removal or payload custody. Claim absence, predecessor and persistent PAUSE verified; effective PAUSE, live DB/roles, PAPER zero and runtime remain NO_VERIFICADO.
- GitHub workflow state disabled_manually verified at 2026-12-29T23:42:20Z (20:42:20 ART). Retire source workflow and both executable entry points. Preserve both exact source archives and immutable predecessor manifest rows; no reactivation.
- No runtime admission, rearm, deletion or host authorization. Correct causal inventory issue separately, retain historical data unless custody and safety gates independently pass.

## Fix-forward: retiro de la dependencia operativa COLD2

- RCA: el inventario genérico de históricos equiparaba la disponibilidad de paquetes de recuperación fallida COLD2 con la integridad de los datos de la aplicación actual. El recibo observado demuestra EACCES al abrir una raíz COLD2 root:root 0700. Su lectura no es una condición de readiness PAPER.
- Contrato vigente `rc6.retired-history.v3`: `DECOMMISSIONED_OUT_OF_SCOPE`. No escanear el directorio deploy para localizar COLD2 ni leer, abrir, transportar, cambiar permisos, borrar o calcular hashes de sus paquetes en la promoción. No declarar custodia íntegra COLD2; distinguir la comprobación no-COLD2. El histórico v1 sólo es evidencia pasada, no admisión de un nuevo runtime.
- Se mantienen validación del artefacto exacto, identidad de host, mutex, PAUSE, PAPER-only, cero órdenes reales, protección y conciliación de DB, roles del predecesor, postflight e inventario no-COLD2. El retiro no autoriza activar Shadow o recuperar snapshots fallidos.
- La eliminación física definitiva queda como mantenimiento independiente, estrictamente acotado al inventario verificable y posterior a la validación del runtime. No ampliar sudo ni restaurar un workflow histórico para obtener acceso. No se afirma eliminación física ni runtime #323 sin recibo.
