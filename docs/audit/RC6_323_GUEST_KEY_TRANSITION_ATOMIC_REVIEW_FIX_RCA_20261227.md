# RC6 #323 — Fix-forward revisión independiente: staging y cleanup atómico

**Base aislada:** `8f95655bb414a32d7d6eb597926893c9a0b5868c`.
**Estado:** DESARROLLADO / regresión sintética local GREEN; NO_VERIFICADO guest,
executor autorizado, identidad/credenciales reales, revocación y runtime.
No nuevo CLI, secret, SSH, Github, droplet ni autoridad. No rollback.

## ERROR → RCA

El primitive anterior verificaba firma de stat del temporal después del
write/fsync y reobservaba bytes del destino tras rename, pero una alteración
same-size del staging antes de capturar esa firma podía instalar bytes
incorrectos y detectarse solamente después. `finally` podía propagar
OSError crudo de close/unlink, ocultar HOLD, dejar el lock/FD de directorio
abierto, o eliminar un nombre temporal reemplazado por otro inode. El
lock por inode de `.ssh` y el stat relativo a un homefd desplazado tampoco
ligaban el path absoluto del usuario; un rename concurrente del home podía
dar un match sobre el inode desplazado. Canonicalización de plan antes de
shape completo podía consumir estructuras arbitrarias. Cambiar inode con
xattrs desconocidos/ACL/labels podía alterar seguridad efectiva.

## FIX → GUARD

- `O_RDWR` en temporal exclusivo; tras fsync y reobservación del original,
  se cotejan **bytes** vía `pread` acotado del mismo FD con after exacto,
  uid/gid/mode/nlink/size y firmas antes/después + nombre nofollow. Nueva
  verificación del original inmediatamente antes del rename. Reread final
  e inode del staging siguen obligatorios; HOLD después de rename jamás
  significa no cambio, jamás ejecuta rollback.
- Cleanup intenta independientemente unlink propio, close temporal,
  unlock explícito si se adquirió flock, close directorio y close home.
  Todos los errores de cleanup ordinarios se condensan en el mismo
  `LOCAL_KEY_TRANSITION_UNVERIFIED`, incluso después de rename exitoso.
  Unlink sólo si inode observado por FD y dentry nofollow coincide con
  identidad capturada al crear, regular y nlink 1; una sustitución observada
  o identidad/firma inobservable se deja para reobservación, no se borra a
  ciegas. No reintenta `close` ambiguo (riesgo de reutilizar FD). Todos los
  cierres se **intentan** aun si otro falla; un syscall fallido no prueba
  cierre/terminación. Ejecutor futuro debe aislar/disponer proceso y
  reconciliar antes de cualquier operación posterior.
- Reabre home absoluto por resolver no-symlink vigente al adquirir lock,
  antes y después de rename; identidad de home original/reabierto, dotfd y
  `.ssh` por ambos directorios debe permanecer exacta. Detecta el home
  desplazado sin modificar el nuevo path. El HOLD post-rename conserva el
  estado visible, requiere reobservación independiente del path efectivo.
- Shape estrictamente tipada y acotada de escalares, records y prior probe
  antes del digest canónico; error fijo incluye RecursionError defensivo.
  Semántica ENROLL/REVOKE, exactitud de plan/after, conservación ajena y
  receipt `authority_verified=false` sin cambios.
- Lista de xattrs íntegramente vacía por FD, antes/después de lectura de
  original/staging/postrename. Cualquier xattr (ACL/label/user), API ausente
  o error de observación es HOLD. No se leen ni copian valores. Host donde
  labels obligatorios/ACL sean necesarios no es admitido por la primitiva;
  requiere diseño/revisión explícita, no quitar el guard.

**Límite externo no eliminado:** no existe CAS atómico de bytes/identidad
para rename/unlink bajo actor no cooperante usando estas primitivas. Los
checks estrechan y detectan ventanas observadas; actor/root/otro agente
capaz de alterar inode/dentry después del último check aún requiere
exclusividad real, verificación fuente efectiva sshd, identidad, aprobación
externa y cierre de sesiones. `flock` sólo serializa escritores cooperantes,
no certifica exclusividad, ni el helper autoriza tocar guest. No se confirma
cierre de descriptor si kernel niega el cierre. No comprobar por inferencia.

## TEST → EVIDENCIA exacta

- RED focal 10 casos, 9 fallos, 0 errores/skips, exit 1: corrupción staging
  visible tras rename; raw cleanup; borrado inode sustituto; home drift
  pre/post; xattrs no verificados. XML SHA256
  `11f46d460570357720fe419d35f584fec20ee9a034f334f804d14a7f26bee487`.
- Shape RED adicional determinista (canonicalizador no debe recibir plan
  malformado), 1 fallo, exit 1; XML SHA256
  `af92e349b298c2649155454995282b66004803ff586f876f89f2d362fc198b17`.
- GREEN focal 10 casos, 0 F/E/S, exit 0; XML SHA256
  `20c3c009a8eef99a5b6ef607db8a44d2864afaeb331c74495cbc04d2b39aa150`.
- GREEN final 29 casos del único módulo dueño (12 nuevas + 17 regresiones
  pertinentes al código puro y de I/O modificado), 0 F/E/S, exit 0,
  Python 3.12.16; XML SHA256
  `97b5e093545ec6df2ab621fd906633ab21da95dbabd16a561a7a26462d2af6e1`,
  timestamp `2026-12-28T00:49:17.611739+00:00` (27/12 21:49:17 ART).
  Test adicional xattr sintético real conserva el fichero anterior y valor
  original en HOLD; observación local separada `LOCAL_SYNTHETIC_XATTR_LIST_MATCH True`.
  Fallo de close temporal postrename verifica HOLD fijo, no rollback,
  FDs cerrados en canary simulado y lock disponible; error de unlink
  conserva original, no elimina inode ajeno, reobservación. No repetida
  suite adyacente de 43 ni fuente/CI/remoto completo.

Integración posterior por owner único; no modificar candidato en curso.
El ejecutor real permanece NO_VERIFICADO y requiere aprobación independiente,
plan de operación/identidad y exclusividad previamente acreditados.
