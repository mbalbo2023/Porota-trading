# RC6 #323 — autoridad histórica de workflows: congelación propuesta

Corte READ_ONLY del 27/12/2026 UTC; ámbito local WRITE_OWNER [#980 / 8131381652](https://github.com/mbalbo2023/Porota-trading/issues/980#issuecomment-8131381652), **no** lease físico ni autorización de cambios remotos. Fuente local base `338325dfb64ff21fa225355b517208357507192a`, árbol `97294a465ee93b35ca3a498f29cf56311753d0dd`, `SOURCE_BRIDGE_HOLD`. Sin guest, secretos, órdenes, PPI, settings ni workflows remotos modificados.

## ERROR → RCA

Retirar YAML del candidato y estacionar sus jobs no elimina permisos de workflows registrados ni de refs antiguos. Restringir `production` no contiene jobs que consumen las cuatro credenciales `DO_*` de alcance repo sin entorno. El mutex de promoción tampoco contiene todas las rutas históricas (inspect rootless usaba grupo por run). Las observaciones prueban rutas no congeladas, no autenticación SSH ni estado de sesiones.

| Evidencia | Resultado |
|---|---:|
| Paths retirados consultados individualmente a GitHub | 193 |
| `active` / `disabled_manually` / `deleted` / 404 | 136 / 24 / 30 / 3 |
| Activos retirados que referencian los cuatro `DO_*` sin entorno en YAML histórico exacto | 59 |
| Activos retirados sin referencia directa detectada, no clasificados como seguros | 77 |
| Rutas retiradas activas comprobadas en puntas actuales con selector `push` de su rama | 11 |
| Ramas observadas / SHA de punta diferentes (22 páginas no atómicas) | 2162 / 2126 |

Main observado `7acec79ac43f5f1f3104459d77c0a578491c04da`: tres jobs host estacionados pero aún con alias legacy en fuente; producto histórico `f7cdd37b0c8d73d7ad56a4572742714acb1141d3`. IDs canónicos compartidos: Promote 367852515 (último run [51943299218](https://github.com/mbalbo2023/Porota-trading/actions/runs/51943299218)), Rearm 401188487 ([51339205666](https://github.com/mbalbo2023/Porota-trading/actions/runs/51339205666)), Rootless 418814242 ([46502809424](https://github.com/mbalbo2023/Porota-trading/actions/runs/46502809424)). Este último tenía gate main, no permiso directo en rama producto. Runs completados no aseguran sesiones cerradas.

| Ref y SHA observados | IDs activos con `DO_*` y selector push correspondiente |
|---|---|
| `fix/rc6-w10-sector-map-binding-20260910`, `be5e7f06209e5590ff62d2dd3e5d5d9213c5f406` | 355368369, 356003093, 356005687, 356004285, 355316109 |
| `candidate/v17.0.0-rc6-weekend-20260905`, `5d1a53fc51ca234224c70322967c1de51d32eb1b` | 351279841, 351300491, 351284187, 351632758, 351301067 |
| `ops/ws-ops-preopen-closure-20260930`, `b01b28a937e9e30c5fcca29d5b794f3944486955` | 371659700 |

Algunos selectores también tienen filtros de paths; no se ejecutó disparo. Los 136 YAML retirados activos fueron observados por SHA del manifiesto, no en todas las puntas. El conector rechazó la lista global de workflows y runs por ID. No hay cierre de inventario de los 2126 árboles. Snapshot de runs no terminales: cinco CI en curso, cero queued/requested/waiting/pending a la hora de consulta; no prueba de estado posterior. Evidencia saneada externa `authority-remote-route-observation.json` (95.429 bytes), SHA-256 `33f1dcf3e669b590197de639204a80363024998643802225d610cb38eb3978be`; no está incorporada al repo.

## FIX → GUARD (fuente/observación únicamente)

`ops/policy/rc6-legacy-workflow-freeze-plan-v1.json` es **PROPUESTO**, no ejecución aprobada. Digest JSON canónico `a2693346c8001fbeb94f6f8fd842db0ef9022f83a5fbcb80459301a19859d523`. Fija 62 targets (59 retirados con referencia directa + 3 compartidos), cada ID/path/SHA, 11 puntas demostradas. Los 131 históricos no-target forman piso de inventario, **no** targets. Preserva CI 339026861, checkpoint 357459012, canario 404918197 y predeploy offhost 366199103. Los 77 no clasificados bloquean por falta de evidencia; los tres 404 requieren resolución corroborada por catálogo exhaustivo y refs elegibles, nunca aceptar 404 como ausencia. No disable general, reenable, cancel, borrado de ramas ni rollback.

Verificador puro `scripts/rc6_legacy_workflow_freeze.py`, sin CLI, HTTP mutante, credenciales o workflow nuevo. Antes de implementar una ruta futura exige:

- Aprobación externa exacta distinta del comentario local, lease global #980, owner, main protegido/no bypass, SHA/árbol/bytes del workflow, run/job/attempt 1, mutex `rc6-unified-paper-deploy` sin cancelación, ventana máxima 15 minutos. El path reservado `.github/workflows/rc6-security-legacy-workflow-freeze.yml` **no fue creado**.
- Catálogo completo antes y después, piso de IDs/paths, cobertura de todos los refs elegibles y prueba independiente de no-target activos y código exacto de sus intentos no terminales offhost. Bloqueo admin de creación/re-enable y exclusividad. Contadores repo y por workflow conciliados; desconocidos, datos ambiguos o parciales bloquean.
- Tres pins externos independientes (aprobación, autoridad previa, ancla final); el verificador no autentica su origen comparando hashes autoaportados. No inputs de candidato ni autoatestación de workflow.
- Por ID aprobado: observación `active → HTTP 204 disable → disabled_manually`, o constancia de ya `disabled_manually`/`deleted` **sin** PUT. Nunca ampliar el scope, cancelar ni reenable. Después cero runs no terminales en targets **y en todos los workflows inactivos**, catálogo/refs reobservados sin drift o cambios a no-target. Aun deshabilitado un workflow puede tener ejecuciones anteriores.

[API oficial](https://docs.github.com/en/rest/actions/workflows#disable-a-workflow): disable usa permiso Actions write y HTTP 204. [GITHUB_TOKEN](https://docs.github.com/en/actions/concepts/security/github_token) es token de instalación limitado al repo; permiso real y elegibilidad NO_VERIFICADOS. [Disable](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows) impide triggers/reruns pero no cancela runs existentes. Una futura ruta revisada usaría sólo token efímero de alcance mínimo, no PAT ni `DO_*` ni guest.

Incluso match completo devuelve `FREEZE_OBSERVATION_MATCH_ONLY_HOLD` y todos los flags de autorización en falso. No autentica autoridad externa ni certifica freeze real, custodia o cierre de sesiones. Política SSH efectiva, exclusividad de claves y sesiones siguen pendientes, sin SECURITY_PRECHECK ni promoción automática.

## TEST → EVIDENCIA

Regresiones sintéticas locales: pin exacto, targets extra/faltante, falso lease/go del scope local, 404, catálogo incompleto, IDs/paths nuevos, drift de no-target, HTTP 403, enable/cancel, secuencia parcial, run todavía activo aunque workflow inactivo, contadores incoherentes, testigos viejos o ausentes. Ninguna consulta externa ni mutación. Estado: DESARROLLADO local, `SOURCE_BRIDGE_HOLD`; autorización real y runtime NO_VERIFICADOS.

## Sucesor local: ensayo de secuencia, no ejecutor operativo

Ámbito local [#980 / 8131951220](https://github.com/mbalbo2023/Porota-trading/issues/980#issuecomment-8131951220), base `aa5d2bd2dc650f70162a474b347c919572564192`, árbol `1e51b4cbe27939f5f3d17b6a5c30eb3eb785ee56`. `scripts/rc6_legacy_workflow_freeze_actions.py` ensaya la futura secuencia mediante un transporte **concreto en memoria**, no un cliente intercambiable. Rechaza otros tipos/subclases y objetos callback; las aprobaciones y pins son sintéticos, no se leen variables ambientales, tokens ni API. No existe CLI, adaptador de red, workflow operativo ni capacidad de PUT real.

Reutiliza el plan/contratos exactos: sin pins de aprobación, autoridad y control o sin modo explícito `SYNTHETIC_FIXTURE_ONLY`, cero operaciones aun en el fixture. Valida catálogo completo previo, vigencia/identidad de lease + main/SHA/árbol + workflow/run/job/attempt + mutex + prueba admin/refs, repetidos antes y después de cada transición. Simula GET exacto, únicamente disable ID aprobado activo con respuesta 204, y GET readback `disabled_manually`; si ya estaba inactivo, solo GET. Rechazo, drift, 404 o readback incorrecto detienen la primera secuencia afectada, sin retry, cancel, re-enable ni rollback. Una simulación exitosa de los 62 no emite ancla final independiente: revalida catálogo y contadores post y devuelve `REHEARSAL_SEQUENCE_MATCHED_HOLD`, `actual_remote_operations=0`, todas las autoridades en falso. Una secuencia parcial o no quiescente no libera HOLD.

**Bloqueo administrativo real**: [#1093 / 8131974794](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8131974794), snapshot READ_ONLY `github-rulesets-admin-observation.json` (2.636 bytes, SHA-256 `5489548f2ed184ceff5168e61141abf1acb46e2510cc5c8d00fdca6bf114bda5`, 22:24:03.266 UTC). Main protegido (tres checks requeridos: `Infrastructure preflight`, `Repository tests / application when present`, `checkpoint-attestation`), detalles de protección HTTP 403 con integración. Las tres rulesets activas 25040503/25040409/25040548 solo cubren `rc6-control-human-v2`, su probe o `rc6-control-pulses-v2`; **no prueban** congelación global de creación/escritura de refs o re-enable legacy. Falta acreditar restricciones administrativas efectivas equivalentes sobre todos los refs elegibles, actores/apps/llaves con capacidad de escritura/re-enable, protección main sin bypass y alcance de permisos Actions. El `GITHUB_TOKEN` solicitado no prueba su elegibilidad ni permite sustituir evidencia admin independiente; no se solicita ni usa token en este ensayo.

Para una futura ejecución real hace falta otra intervención de fuente revisada, con aprobación GO y lease reales inmutables del owner, pin distinto a inputs de candidato, evidencia admin autenticada e inventario completo. Un comentario de aprobación se vincularía a scope exacto, SHA/árbol, run/job/attempt y snapshot previo; su propio ID se incorpora de la observación GitHub, no un hash circular autoaportado. Se requieren GET paginados completos de workflows/refs/runs, revisión de todas las versiones elegibles, recheck de estado/autoridad antes de cualquier PUT y ancla final independiente; la fase de ensayo no implementa ese adaptador ni esos permisos. No autoriza settings, freeze remoto, rotación, guest o despliegue. RED→GREEN focal: rechazo de adaptador/callback, falta de pins, drift/404/403/readback, vigencia/lease, quiescencia y partial stop, sin mutación fuera de memoria.
