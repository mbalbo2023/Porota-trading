# RC6 #323 — Ingreso de evidencia sellada al issuer propuesto (HOLD)

**Base aislada:** `d99a2eae0dc547ece3c5ca439592569576348ab2`.
**Estado:** DESARROLLADO/offhost; SOURCE_BRIDGE_HOLD. No ejecución hosted,
credenciales, transferencia, publicación, release, host o runtime validados.

## ERROR → RCA

El runner de partición ya produce los tres archivos de evidencia
`collected.json`, `executed.json`, `junit.xml` y sus digests. El issuer puro
recibe manifests convertidos y un path de JUnit, coteja colección plena y
SHA256 de XML independientes, y genera el recibo existente SIN autoridad.
Faltaba el ingreso acotado posterior a una transferencia **privada y
autenticada**: no basta la igualdad semántica del JSON ni un path del
productor para ligar los tres archivos exactos al run/attempt, plan, scope
y anclas de una adquisición independiente. El consumidor REST posterior
valida el recibo final; no adquiere ni prueba esos tres archivos de origen.
Esto no confirma que ya exista una custodia independiente real.

## FIX → GUARD

`propose_sealed_control_receipt` amplía el owner existente
`scripts/rc6_control_partition_issuer.py`, sin nuevo esquema de recibo/gate.
Por cada fase HISTORICAL y CURRENT exige exactamente tres archivos `bytes`
inmutables, límites iguales al productor, SHA256 no nulos de cada archivo,
JSON estricto sin claves duplicadas. El ancla de custodia tiene schema exacto:
`identity` (repo/workflow/candidato/tree/run/attempt), `phase`, `scope_sha256`,
`plan_sha256`, manifest de **colección plena independiente**,
`pytest_exit_code` independiente y `file_sha256` de los tres archivos.
No acepta paths, ZIP o miembros adicionales, ni reutiliza un ancla de otra
fase/attempt. Tras validar bytes los materializa sólo para la interfaz JUnit
vigente en un directorio temporal propio 0700, nombres fijos, creación
exclusiva no-symlink (0600). La función existente vuelve a verificar igualdad
exacta de manifests, source/tree, nodos, JUnit, digest y contadores, y limpia
el scratch privado. Resultado contiene digests y el mismo recibo propuesto;
no expone datos crudos ni path. Todas las autoridades permanecen false,
`trusted_provenance=NO_VERIFICADO`, y el estado de contenido nuevo es
`PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY`.

La prueba de ancla independiente requiere ejecución verdaderamente aislada,
colección previa confiable, cierre de procesos descendientes, custodia y
transporte privado/autenticado y revisión del emisor en protected-main. Este
adaptador no demuestra ninguna de esas condiciones ni verifica el canal,
no cifra/descifra, no accede REST, no ejecuta código candidato ni publica.
El scratch debe estar dentro del host efímero del issuer sin procesos
candidatos o lectores ajenos; 0700 no es prueba de aislamiento físico.
No pasar un ancla fabricada por quien aporta bytes o un digest de origen no
independiente como evidencia de custodia. El consumer REST de same-run, los
pins de workflow, el synthetic canary y los gates HOLD no cambian. No se
activa CONFIGURED_MAIN ni se concede permiso de release.

## TEST → EVIDENCIA local

- RED inicial: 4 casos JUnit / 27 entradas agregadas fallidas, 0 errors/skips,
  por ausencia de la función. SHA256 XML
  `6e958e5089eda0ab95f8b84fb361841b0706523c5291010a5c1fcfe9e387a0b2`.
- GREEN final exacto: 75 casos JUnit / 192 entradas agregadas, 0 fallas,
  errores o skips, exit 0, Python 3.12.16. SHA256 XML
  `a93a6da2e5583e228bac229101bc95cb0e156c9fa4250afe990e26780d7c4f78`.
  Timestamp XML `2026-12-28T00:11:27.892065+00:00` (27/12 21:11:27 ART).
  Scope: issuer, runner, junit quorum, shard quorum, synthetic canary.
  Regresiones: alteración de cada miembro, tipo mutable/path, miembros
  faltantes/adicionales, bounds, cero bytes/digest, fase/attempt/scope/plan
  extraño, exit incorrecto, JSON duplicado/malformado aun reseal, JUnit
  inválido, contador agregado rojo, colección falsa aun con digests
  correspondientes, mismo recibo sin acceso al archivo original de prueba.
- `python -m scripts.rc6_dual_suite_plan`: exit 0,
  `PROPOSAL_SOURCE_VERIFIED`, digest
  `d1536ddc0e5d90bf94d636cb66115de76f5e2b217c4f995e23e95bc3b8e5a86a`,
  mismos 91 módulos sólo control, 78 current, 19 whole historical, 95 nodes,
  `trusted_receipt_issuer=NO_VERIFICADO` y autoridades false. El módulo de
  test afectado no está en los pins explícitos del plan: no se repinea.

No reemplaza un canary real ni los checks de fuente, artefacto, ownership,
autoridad remota o DR. Debe integrarse sólo en el candidato coherente
posterior al run source-only en curso, no mutar su head ni confundir la prueba
local con una ejecución trusted issuer.
