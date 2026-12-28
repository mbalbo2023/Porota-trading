# RC6 #323 — Collector de control: aislamiento y drenaje de descendientes (HOLD)

**Base:** `742aa28bc3760319311f82ec4076b7fe099a631c`, trabajo aislado offhost.
**Estado:** DESARROLLADO, canary kernel local VERIFICADO; GitHub-hosted,
colección real, custodia/trust/transferencia y release NO_VERIFICADO. No
workflow, policy, repo remoto, credencial, droplet o runtime modificado.

## ERROR → RCA

El runner original verificaba exit de pytest, manifest/JUnit y digest pero
`subprocess.run` no prueba terminación de descendientes daemonizados;
colección y ejecución compartían output y el proceso candidato podía ver
el filesystem del collector y alterar evidencia entre exit y sellado.
El ingreso de bytes sellados (742aa28) no sustituye contención del productor.
El equipo offhost no tiene cgroup v2 montado ni systemd disponible. Sí se
observó soporte **real local** de user/pid/net/ipc/mount namespace. El bwrap
con `--unshare-net` falló por NETLINK_ROUTE; la combinación explícita de
unshare net/ipc y bwrap filesystem/PID funcionó. No usar process group solo
como demostración de cierre (setsid puede escapar).

## FIX → GUARD

El runner existente recibe **opt-in** `namespace_tool_pins` (mapa exacto
`unshare`, `bwrap`, `setpriv` a SHA256 independientes). No existe fallback en
modo solicitado; tools no disponibles, permisos de tools/parents inseguros,
pins inválidos, setup o ejecución rojos devuelven HOLD. La omisión conserva
local-only HOLD sin afirmar drenaje. No activa ningún workflow ni gate.

El módulo invocado `rc6_control_partition_namespace.py` utiliza únicamente
herramientas absolutas pinneadas: `unshare --user --map-current-user --net
--ipc --fork --kill-child` seguido de bwrap con nuevo user/pid, nested userns
desactivados y verificados, `--as-pid-1 --die-with-parent --new-session
--cap-drop ALL`, `setpriv --no-new-privs`. Bootstrap confiable comprueba
antes de pytest PID1, UID/GID non-root, CapEff/Prm/Amb/Inh=0, NNP=1 y las
cinco identidades de namespaces diferentes al padre. La salida del PID1
termina descendientes dentro del namespace, incluyendo setsid/doble-fork;
el padre espera el supervisor y sólo entonces recoge outputs. Timeout o
interrupción mata grupo supervisor con parent-death cascade, sin sellado.

El filesystem de cada ejecución contiene `/usr`/enlaces de sistema y los
prefijos específicos del intérprete revisado RO, checkout RO, únicamente
los dos plugins pinneados RO, proc propio, dev mínimo y tmpfs; **no** host
root, home, run, sys, workspace global, scratch padre ni evidencia final
montados. Cwd y env son estériles, stdin/stdout/stderr DEVNULL, fds cerrados.
Checkout estricto exige clone sin config Git de transporte/credenciales
(check de nombres exclusivamente, no valores). No es scanner de secrets.
Colección y ejecución tienen tres mounts privados separados (home/tmp/output)
y no acceden a outputs previos ni a la evidencia final. El collector externo
valida directorio y members exactos post-drain, lee regulares privados con
bounds y crea los archivos finales O_EXCL/O_NOFOLLOW fuera del sandbox. La
verificación de manifests y node-id/JUnit y el sellado por digest existentes
se mantienen. El resultado indica `namespace_drain_observed` y
`isolated_output_sealed` sólo por la ruta estricta exit 0; todas las flags
de autoridad/custodia y certificación de red permanecen false.

**Límites:** recursos/cgroup, kernel/image/herramientas confiables y sin
credenciales, ningún proceso externo co-residente no confiable con acceso
al mismo UID, runtime/checkout sin material secreto dentro de mounts,
revisión de plugins/collector y expectativas de los tests, adquisición
independiente y autorización del collector requieren verificación externa.
No es una VM ni aislamiento físico certificado. El canary no prueba el
sandbox de GitHub, la suite real ni que un test adversario no fabrique su
propio manifest/JUnit en proceso. No usar un host con producción/secretos.

## EVIDENCIA local exacta

Python 3.12.16, Linux local `6.18.64`, UID 1000; `RC6_REQUIRE_NAMESPACE_CANARY=1`
hizo obligatorio el canary kernel (sin esta variable un host no soportado
prueba exclusivamente HOLD; ello NO es validación del kernel hosted).

- RED inicial 2 casos/5 entradas, 1 fallo, SHA256 XML
  `4308a84bc8e95e2c8879c6a29362a1b90ceb8a25005ce3e0a2781130aa51910e`:
  inspección netlink del canary no permitida por sandbox local. Sustituida
  por lectura `/proc/net/dev` y `/proc/net/route` dentro del namespace.
- GREEN final 79 casos / 199 entradas agregadas, cero failures/errors/skips,
  exit 0; SHA256 XML
  `53edcad9bbe5fdc004995bba7b8ca138127220380e457726dac1b41de89edae1`;
  timestamp `2026-12-28T00:20:27.682681+00:00` (27/12 21:20:27 ART).
  Scope runner, issuer, junit quorum, shard quorum, synthetic canary.
  Prueba daemon setsid doble-fork con handshake real y marker tardío ausente
  tras salida PID1; segundo canary timeout con daemon iniciado y marker
  tardío ausente tras parent-death. Checkout RO, archivo privado externo
  invisible, sin rutas/interfaces exteriores, nested userns rechazados,
  pins ausentes/incorrectos HOLD y Git credential config rechazado sin
  exposición, runner estricto ejecuta 3/3 nodos sintéticos y sella evidencia
  fuera de mounts. La ruta legacy permanece local-only.
- `python -m scripts.rc6_dual_suite_plan`: exit 0, digest
  `d1536ddc0e5d90bf94d636cb66115de76f5e2b217c4f995e23e95bc3b8e5a86a`,
  autoridades todas false. No cambiados pins/scope del plan.

## Integración real pendiente (no ejecutar en HOLD)

1. Job dedicado sin autoridad host/productiva, wrapper y kernel/image
   revisados desde protected-main, herramientas y runtime pins obtenidos
   independientemente. Crear clone exacto limpio sin persist-credentials,
   eliminar transport config, revisar árbol/runtime sin secrets, y no
   permitir checkout/token dentro del sandbox. Ejecutar el canary obligatorio
   `RC6_REQUIRE_NAMESPACE_CANARY=1 ... pytest -k actual_strict_kernel_canary`
   en el runner hosted exacto y validar tercero el resultado/digests. Si
   AppArmor/userns bloqueado, NO fallback: runner/VM efímero autorizado y
   aislado requerido, con límites de recursos y nueva prueba real.
2. El collector externo usa el mismo `run_control_partition` con pins y
   colección plena independiente en ambas fases; no usar salida de código
   candidato como ancla. Desde fuera, obtiene digests bytes y exit tras drain;
   arma por fase la identidad y ancla del `propose_sealed_control_receipt`
   existente. Ningún proceso candidato tiene acceso al publisher o anclas.
3. Transferir los tres archivos por fase cifrados a un public key exacto
   pinneado del issuer independiente, con envelope autenticado que ligue
   identidad/fase/run/attempt/plan y los tres digests, y artifact REST
   inmutable. E.g. herramienta criptográfica de paquete estándar revisada,
   clave public pin sin clave privada en jobs de ejecución, private key sólo
   en dominio issuer. Verificar digest de ciphertext REST, clave/key ID y
   contexto antes de decrypt; no subir XML ni manifests en claro, ni pasar
   path al issuer; entregar bytes acotados a su adaptador. El collector y el
   canal privado/cifrado real quedan NO_VERIFICADO; no se aprovisionó clave,
   no se eligió herramienta/versión externa no revisada, no se creó uploader.
4. El issuer hosted independiente revisado verifica anclas y archivos con
   adaptador 742aa28, emite únicamente recibo propuesto del run exacto y el
   consumidor same-run REST existente vuelve a cotejar identidad y bytes.
   Revisión de autoridad remota y de protección antes de CONFIGURED_MAIN,
   Predeploy/Promote únicos. Estas etapas no quedan habilitadas por el canary.
