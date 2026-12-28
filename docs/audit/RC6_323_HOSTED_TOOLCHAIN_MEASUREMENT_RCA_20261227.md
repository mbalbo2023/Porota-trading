# RC6 #323 — observación independiente del toolchain Ubuntu para canary hosted

**Estado:** desarrollo OFFHOST, pruebas sintéticas. No se contactó el archivo real, no hubo instalación, dispatch, cambios remotos ni intervención en el droplet.

## RCA

El canary hosted HOLD exige pines de versiones y bytes (unshare, setpriv, bwrap, Python 3.12). Un hash tomado aislado del binario del runner no acredita procedencia del paquete. La etapa de medición no puede autoaprobar estos pines, ejecutar sus binarios, ni ampliar autoridad productiva.

## Fix/guard

scripts/rc6_hosted_toolchain_measurement.py:

- contexto push exacto protected main, repo esperado, runner GitHub-hosted Ubuntu 24.04 amd64, primer intento, misma SHA de workflow/checkout y checkout sin cambios tracked; usuario no-root;
- keyring provisionado /usr/share/keyrings/ubuntu-archive-keyring.gpg regular root-owned no escribible por otro usuario, digest al inicio/final. Es el ancla de confianza del runner, **no** una atestación criptográfica independiente del equipo;
- APT aislado en directorio temporal privado, entorno vacío salvo valores operativos fijos y APT_CONFIG propio, sin config/proxy/sources/caché/status del host, sin sudo ni hooks. Sólo HTTPS oficial archive.ubuntu.com/ubuntu noble + noble-updates y security.ubuntu.com/ubuntu noble-security, amd64 main/universe, signed-by exacto, error mode any, verificación TLS, fecha/release freshness, rechazo de fuentes inseguras. No reusar índices anteriores ni aceptar fallos parciales; updates y descargas con timeout, sin instalar;
- las versiones de util-linux y python3.12-minimal provienen de dpkg-query installed/amd64 y se contrastan con apt-cache show paquete:amd64=versión del índice autenticado, sin sustituciones por una versión más reciente; bubblewrap es el candidato del archivo exacto, aún no instalado. Cada metadato exige nombre, arch, versión, Filename pool, SHA256 y Size coherentes. Se rechazan metadata duplicada conflictiva, tamaño fuera de límite y versión ausente; si la versión del runner ya no existe en los índices de la distribución, HOLD explícito;
- apt-get download deposita únicamente un .deb por paquete, SHA256 y tamaño se contrastan independientemente con metadata firmada; dpkg-deb -f/-x comprueba identidad y extrae archivos regulares sin ejecutar scripts de maintainer. SHA256 de binario extraído coincide con instalado para unshare, setpriv, python3.12; bwrap tiene sólo SHA de archivo firmado. Las versiones instaladas y bytes de esos tres binarios se reobservan al final para detectar drift. Ningún candidato binario se ejecuta;
- manifest acotado a hashes, identidad de paquete, versión, fuentes públicas y coordenadas de run/SHA. No stdout/stderr de gestor, datos privados, secretos, ni rutas operacionales. automatic_go=false, release_authority=false siempre. Error tipado fijo BLOQUEADO.

## Invocación propuesta (integración por owner único)

Job CI push protected main exact SHA, runs-on: ubuntu-24.04, permissions: contents: read, checkout exacto con persist-credentials false y sin secretos. Después de checkout limpio:

    /usr/bin/python3.12 -B -m scripts.rc6_hosted_toolchain_measurement --output "$RUNNER_TEMP/rc6-hosted-toolchain.json"

Subir artefacto con el nombre/attempt/sha propios del run incluso si falla la medición. Inspeccionar y adoptar cada pin sólo en una revisión explícita posterior del commit/artefacto; no copiar automáticamente al workflow ni habilitar dispatch, releases, namespace, guest o credenciales. El binario Python del runner que ejecuta la lectura se apoya en el entorno provisionado; el manifest no convierte ese entorno en una raíz de confianza externa.

## Evidencia y límites

Pruebas unitarias con runner falso e índices/archivos .deb sintéticos: éxito exacto, digest incorrecto, hash ambiguo, symlink extraído, arquitectura .deb inválida, bytes instalados alterados, versión instalada que deriva, metadata faltante/invalid y protected/ref/attempt falsos. No se ejecutó apt-get, dpkg-deb, ninguna herramienta candidata ni CI real en la estación de desarrollo. La medición hosted efectiva sigue NO_VERIFICADO hasta el run autenticado de main exacto; el canary y el deploy siguen HOLD.

## ERROR observado en main protegido — 28/12/2026 UTC

[Run 52220518398](https://github.com/mbalbo2023/Porota-trading/actions/runs/52220518398),
commit protegido `18069a50e150daa702fdd5fcec68c77f90851f90`, intento 1,
[artefacto 18018614419](https://github.com/mbalbo2023/Porota-trading/actions/runs/52220518398/artifacts/18018614419).
ZIP descargado y verificado: 1232 bytes, SHA256
`dcb71cdc49ab9a7735d8cd6069091efb5e356ffec9d1052660cd3b82c093e3b2`.
Ancla independiente verificada; el keyring instalado no utilizado
(/usr/share del runner modo 0777). Receipt BLOQUEADO:
`HOSTED_TOOLCHAIN_ARCHIVE_EXACT_VERSION_MISSING`, etapa ARCHIVE_CENSUS.
No hubo descarga de paquetes ni pines de binario. El job de controles
161485245561 pasó 2082 tests actuales, 1730 subtests y 2066 históricos;
no autoriza release ni acredita el toolchain.

| Paquete | Versión requerida | Candidato observado | Registros exactos |
| --- | --- | --- | ---: |
| util-linux | 2.39.3-9ubuntu6.6 | 2.39.3-9ubuntu6.7 | 0 |
| python3.12-minimal | 3.12.3-1ubuntu0.17 | 3.12.3-1ubuntu0.19 | 0 |
| openssh-client | 1:9.6p1-3ubuntu13.20 | 1:9.6p1-3ubuntu13.20 | 1 |
| bubblewrap | 0.9.0-1ubuntu0.3 | 0.9.0-1ubuntu0.3 | 1 |

RCA: la actualización del catálogo vigente ha sustituido las dos versiones
instaladas por la imagen Actions. Sustituir versiones rompería la
correspondencia exacta con los bytes instalados.

Fecha candidata común 20261001T000000Z, respaldada por fuentes oficiales,
no por un índice histórico autenticado:
- util-linux .6: [aceptación security 31/08](https://lists.ubuntu.com/archives/noble-changes/2026-August/058612.html);
  [.7 aviso 02/12](https://lists.ubuntu.com/archives/ubuntu-security-announce/2026-December/011958.html).
  [Catálogo amd64](https://packages.ubuntu.com/en/noble/amd64/util-linux/download):
  1128326 bytes, SHA256 08eb17ba3b83378ed1e73d8335d0ce03b429c0bbeb07e374f536234edab02465.
- python3.12 .17: [security 10/09 09:27:56 UTC](https://lists.ubuntu.com/archives/noble-changes/2026-September/058839.html),
  [updates 10/09 11:05:55 UTC](https://lists.ubuntu.com/archives/noble-changes/2026-September/058858.html);
  [.18 01/12](https://lists.ubuntu.com/archives/ubuntu-security-announce/2026-December/011824.html),
  [.19 16/12](https://lists.ubuntu.com/archives/ubuntu-security-announce/2026-December/012415.html).
  [Catálogo amd64](https://packages.ubuntu.com/noble/amd64/python3.12-minimal/download):
  2334634 bytes, SHA256 d452689b9660845345a4c3e05e4ad82c082d5474e04031b7aa47f1a6d5610a6e.

El [servicio de snapshots oficial](https://ubuntu.com/server/docs/how-to/software/snapshot-service/)
documenta la consulta por fecha fija. Índice histórico firmado, entradas,
vigencia y bytes reales todavía NO_VERIFICADO. Un checksum publicado no
es suficiente. No se sustituye versión ni se deshabilitan firma/vigencia.

## FIX → GUARD → TEST (OFFHOST)

Consulta alternativa única, aislada, sólo para los dos pares exactos
instalado/candidato anteriores y tras cero entradas del instalado en el
catálogo corriente autenticado. No se emplea si hay conflicto de metadatos
o si otro paquete no acredita su identidad. APT conserva las comprobaciones
de firma, fecha, Valid-Until y TLS sin redirect, y el mismo contexto privado
de snapshot se usa para la descarga. InRelease exacto, fecha/suite/codename,
SHA256 y eventual Valid-Until se registran y revalidan. Se cotejan ruta,
tamaño y hash publicado aparte contra la entrada firmada; identidad DEB,
bytes extraídos e instalados y versiones se verifican como antes. Si falla
un control queda HOLD; no se introducen versiones sustitutas ni instalaciones.
RED reproducido (1 fallo); GREEN 27 pruebas focalizadas, 0 F/E/S,
JUnit SHA256 3df192b7a006fb5516b051d97e51eeff879e157cbc705f1e30d951452eb81ec3.
El snapshot/índice/bytes reales no se observaron aún.

Authenticated 28 Dec 01:39 ART: main aa85798fb5271c50ca5eb5ffd1d1a375b20329cf, run 52225747254 artifact 18021917310 exact ZIP 2049 bytes SHA256 de78bd1f414ae82dfeaab574fb76152509fe066f687850c1b9172adf6ab326d8. JSON 2f1911f2d11e5272e879f369dba07d74112bd3b791d94b60e5b083294fa69186 OBSERVED COMPLETE; four packages, two exact signed snapshots, no substitution, installed binaires match except bwrap absent (archive pin observed). Catalog RCA closed; namespace runtime trust pending. Canario 52226236677 prepare MATCH_ONLY, then 2 RED namespace tests (job 161503407578), RCA in progress.
Protected-main run 52225747254 all four jobs GREEN after exact tree merge; product 14828/0F/E/S (14569 active, 259 archived), JUnit 18e378027329c303604e20465c3a5e7cb07a7e6d88bded301316d6818d5caa8d; controls 2084 + 1730 subtests + 2066 historical. No image, artifact or runtime evidence.
