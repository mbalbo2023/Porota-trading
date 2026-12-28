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
