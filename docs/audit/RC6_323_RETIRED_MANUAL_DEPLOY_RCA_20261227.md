# RC6 #323 — retiro del ejecutable de despliegue manual HF6 (2026-12-27)

Ámbito: árbol fuente; no se ejecutó el programa retirado, ni se contactó el
host, ni se habilitó una ruta de release. La operación física permanece
NO_VERIFICADO. El contrato de Predeploy V2 / Promote V2 y el HOLD vigente no
se modifican por este retiro.

## ERROR → RCA → FIX

El checkout conservaba `scripts/v17_rc3_hf6_deploy.py`, una transacción local
HF5→HF6. No era un lector de evidencia: construía una imagen en el host,
activaba contenedores, persistía código, podía instalar unidades y, ante el
fallo del corte, invocaba `rollback(repo)`. Así mantenía un plano de mutación
paralelo que contradice build once, artefacto inmutable y FIX-FORWARD ONLY.
Además, el `COPY . .` del Dockerfile admitía el ejecutable en el contexto de
producto. La prueba estática histórica exigía conservarlo en ese contexto.

La búsqueda exacta en todo el árbol, anterior al cambio, identificó sólo el
propio script, el último test de `tests/test_hotfix_rc3_hf6.py` y dos manifiestos
históricos. No hubo invocación desde workflows, unidades, control activo o
selector del plan dual. Se elimina el script y exclusivamente
`test_deploy_hf6_construye_y_prueba_antes_del_corte_sin_backup_ni_red`; los 14
tests restantes del módulo se conservan sin alteración de sus cuerpos. Los
manifiestos históricos no se regeneran. No hay nueva ruta de despliegue.

## GUARD → TEST

`tests/test_rc6_retired_manual_deploy.py` es una regresión independiente,
compatible con un contexto de producto sin `.git`. Comprueba ausencia de la
ruta original y de huellas específicas de la transacción en las superficies
fuente de aplicación, scripts, configuración de host y Actions. Introduce en
un directorio temporal la ruta original, la transacción renombrada, una
referencia de workflow y una unidad, y observa su detección sin ejecutar nada.
Comprueba también que los nombres históricos en los dos manifiestos no
constituyen una ruta ejecutable. No reemplaza el control de autoridad de
workflows ni acredita ausencia física de un ejecutable en el Droplet.

La protección canónica existente (`tests/test_rc6_workflow_authority_guard.py`)
conserva las pruebas de ruta de release única, rechazo de alternativas de
mutación, mutex y HOLD. La partición de suites no se altera: el nuevo test
pertenece a la colección de producto, los nodos de control histórico retienen
su selector exacto y la propuesta no habilita admisión de artefactos.

## Custodia exacta, no operativa

Los bytes antiguos no se copian a un nuevo ejecutable ni se borran del historial
Git. Se verificaron estos objetos en el repositorio recuperado:

| Material | Commit exacto con ese contenido | Blob Git | SHA-256 |
|---|---|---|---|
| `scripts/v17_rc3_hf6_deploy.py` (33.409 bytes, 684 líneas; modo checkout `100644`) | `d53f34648ca5a295f104b424c3d7f89b8d1edf05` | `c3da4acbabee860fcfd0c242ba6e7986e476d822` | `1b986ba980a2a87211092ac4f12694ade0e07c240bda611f3c6bc53d82113c9b` |
| `tests/test_hotfix_rc3_hf6.py` (incluido el nodo estático retirado, últimas líneas 255–268) | `219fa6178f0e46020b84113f7f29cbbd12bdd0af` | `8eeb65030bd3b54bfd3cb2bba094fc9d6e0886dc` | `366d1f0db0ad275499c0e10ed793d76149112eabf36a310ce81c6567236b5644` |

En `HF6_EXPORT_MANIFEST.json:171` permanece registrado el digest del programa
con el modo de exportación `0755`; en `RC4_PACKAGE_MANIFEST.json:1189` permanece
el mismo digest con modo `0o644` y tamaño de 33.409 bytes. Sus propios digests
SHA-256 antes del retiro son respectivamente
`300780bc6c9c12bccb7aea62d169923f56d23d93366e3989b51581fc58e9591d` y
`b318b3016975a9d2c5e05cbd2b3531e7b85d412ecfc666e0af2caae892e9b4ae`.
Los manifiestos y sus diferencias históricas de modo se preservan byte a byte.
El acceso posterior a la evidencia debe ser lectura del objeto Git, no
restauración en la ruta ejecutable. La custodia no otorga autoridad de runtime.

## EVIDENCIA de validación local

- Regresión sobre el árbol anterior: RED (detectó la ruta exacta); los seis
  casos de mutación/custodia independientes, PASS.
- En el árbol corregido: 89 pruebas PASS, cero fallos, errores o saltos en el
  módulo nuevo, el módulo HF6 conservado y el guard de autoridad de workflows.
- Verificación del plan dual antes y después: salida idéntica,
  `PROPOSAL_SOURCE_VERIFIED`, digest
  `5e448332dff8d48cf0b814a172bcdcd949238703ee71af62df89e4f3e1302c6a`;
  `artifact_admission=false`, `runtime_authority=false`, `automatic_go=false`.
- Guard de arquitectura PASS; guard de componentes retirados conserva el
  resultado previo REVIEW_REQUIRED de 1.004 referencias en 245 rutas. Este
  retiro no constituye aprobación global de aquellas referencias.
