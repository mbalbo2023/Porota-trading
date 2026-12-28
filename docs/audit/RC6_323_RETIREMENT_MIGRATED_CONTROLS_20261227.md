# RC6 #323 — retiro de rutas y controles migrados (2026-12-27)

Ámbito fuente: SHA base `e165197d8fa7f3a0d93a962341ee821dce4edc91`,
WRITE_OWNER del ciclo #980/8129927222. No se toca host, release, CF productivo,
credenciales ni rutas de mercado. Esta auditoría no certifica estado físico.

## ERROR → RCA → FIX: nombres de controles antiguos

El guard de retiros detectó 11 rutas de tests con nombres del componente
retirado, pero **ninguna de esas 11 pruebas de módulo era prescindible**.
Sus casos vigentes cubren la liveness factual del tablero, ausencia de señales
inventadas, veto de salidas, términos nativos de Letras, ausencia de macro
BCRA, presupuesto de transformación, codec C, preopen, carga SQLite/WAL,
diagnóstico de consultas y límites de streaming. No corresponde borrar estos
controles ni moverlos al archivo histórico por nombre.

Se trasladaron los 11 módulos a rutas de función factual y se cambiaron
exclusivamente cinco imports de consumidores externos. Nueve módulos tienen
exactamente el mismo blob antes y después; los otros dos cambian sólo un
import/docstring o el nombre de fuente sintética actual. Permanecen todos los
asserts, fixtures y nodos con el prefijo de ruta actualizado. Se verificó
identidad de los 144 nodos ejecutados antes/después normalizando exclusivamente
los nombres de módulos; cero nodos faltantes o nuevos en ese conjunto.

Nueve funciones negativas conservan literalmente los campos/eventos antiguos
que prueban que no confieren autoridad. Se reconocen únicamente por SHA-256
de su span AST completo en sus cuatro nuevos módulos. No hay exención de
archivo, patrón, directorio o resultado. El nuevo test independiente altera
cada span e inserta una referencia fuera de él y comprueba ambas violaciones.

Los registros históricos deben permanecer exactos: en especial la matriz
histórica de migración, el recibo de custodia de tests removidos y los 37
nodos retirados exactos R163 del manifiesto de release. El enlace antiguo de
la matriz se lee sobre su checkout histórico, no se modifica; su sucesor
vigente es [test_rc6_paper_preopen_runtime.py](../../tests/test_rc6_paper_preopen_runtime.py).
El plan dual no delegaba ninguno de los 11 módulos ni sus cinco importadores;
se conserva la partición y su manifest, sin exclusión por resultado.

## ERROR → RCA → FIX: reconciliación sin productor

El módulo `rc6_ppi_iol_reconciliation_rc6.py` implementaba una cascada de
prioridad de un proveedor retirado con estado de promoción antiguo. La
búsqueda de todas sus referencias en el checkout sólo encontró cuatro
módulos de pruebas consumidores y una afirmación del grafo de arquitectura.
No tenía productor, invocador operativo, unidad ni selector actual. El
`COPY . .` lo seguía empaquetando pese a que no podía aportar autoridad.
Se retiran sus 226 líneas y el test exclusivo de 39 líneas (cinco casos).

Se preserva la cobertura que sí protege contratos existentes: en
`test_rc6_final_family_source_policy.py` se prueba el reloj, identidad exacta
y ausencia de autoridad frente al consolidator de lectura vigente; en
`test_rc6_family_readiness.py` se comprueba el significado del origen
histórico de los campos sobre la evidencia del mismo consolidator y se
preserva la proyección de compatibilidad; en `test_rc6_nocturnal_findings.py`
se mantiene el rechazo de números no finitos en las rutas observacionales,
la comparación con base cero y el safety de SDK. Las afirmaciones de receipts
exactos de los otros consumidores se mantienen; se retiran exclusivamente dos
huellas de salida del productor eliminado. Las pruebas existentes de
`test_rc6_source_consolidation.py` cubren comparación, divergencia, reloj
vencido, complemento del mismo instrumento, conflicto de moneda y cascada de
proveniencia sin entrada. No se modifica su implementación ni se atribuye
operatividad a evidencias históricas. El guard de arquitectura conserva los
consumidores reales del contrato neutral.

La nueva regresión prueba ausencia del módulo anterior en el checkout y en
el sistema de imports. No se elimina el módulo `rc6_family_readiness.py`
ni `rc6_source_consolidation.py`: tienen consumidores vigentes. No se borran
rieles de seguridad ni datos históricos.

## Custodia Git exacta

Todos los contenidos anteriores son recuperables en el commit base indicado.
La tabla identifica el blob original, SHA-256 de sus bytes y sucesor; el path
original se recupera mediante `git ls-tree -r` del SHA base y el blob. El diff
Git de renames conserva la identidad de las rutas. No se copian los bytes
anteriores a un alias importable. Para los documentos ya byte-pinned se retiene
el contenido sin cambio.

| Sucesor | Blob anterior | SHA-256 anterior |
|---|---|---|
| `tests/test_rc6_679_dashboard_factual_liveness.py` | `398beb9e903032244a975a51ac49e76fb0ea857a` | `cbdfdf5407ce625f9bd05c5821ceeb84d6034f0025c168afe17b6732c0be1b00` |
| `tests/test_rc6_exit_historical_dashboard_marker.py` | `5ec8c78109b3a989d3f0852f4fca77682cce166b` | `b1bad199b787d6379180f6971432eeece6fa08af6bd1a345f6ffefefbf035670` |
| `tests/test_rc6_exit_admission_factual_veto.py` | `afc551141dd07050245bc59aa385b6657d1a663e` | `7a229b17a7239d9ba90b15de0f0fd56ef14dfe95056f1608689f50d016bc246a` |
| `tests/test_rc6_letter_native_dispatch.py` | `25d19e4d0f16ce895667dcb95298611de323bdb7` | `98526e82c11a1d12156f74e27579f82525a5eec027231c91db6ac7781795641d` |
| `tests/test_rc6_retired_macro_risk_boundary.py` | `72ab5465bf3947a82034522b3f2b0eede4884a2b` | `af6620b44d53eb75cce2a874acab9fb919e908d4ae1cbed463bdf40b3dd65c68` |
| `tests/test_rc6_paper_contract_projection.py` | `21eee69a209d25af59badb2a57b8d60474944d52` | `0e72ce4871c84dd1c963b1e409a6688762679d25f2096e4401c0bbffcbcddeac` |
| `tests/test_rc6_json_native_bound.py` | `93832f9dcafcc3599cd33512bf8b846a06d4ac14` | `199e4a26fb9c6fffa35de43138277ff4a9b62714a2b0ce95aada803a1d63d69c` |
| `tests/test_rc6_paper_preopen_runtime.py` | `6d7dbec0e701c850fb1186c7672ce0cfb63e194f` | `341f6e03859f2d54c2728260bdfd9622494104f4f29f23bedb378ec0f8efdafb` |
| `tests/test_rc6_paper_sqlite_load.py` | `d5e13efc61e2d7afccf078c975909ad849e7fa20` | `cb50f16cce669d6a48ebbf0b66e0ab7aa51f41a9681fa84c2500202b3982f656` |
| `tests/test_rc6_paper_sqlite_stage_diagnostics.py` | `a0dcc1007e0bf22e1e4968a061b6081dc4fc5d22` | `8d457beb4c3f02eb3df77abf8d8c1e34bf1351e30ac97472d2b14b3595c4dce6` |
| `tests/test_rc6_paper_streaming_cost.py` | `972deaed8ff657f2376fde460d787e2aae0a6f44` | `3e964b489e7d770ee8fddc7ae2ae9ce9b7ba69e73ff8d158bbea8cf409b666bf` |
| `tests/test_rc6_297_exit.py` | `cfc4967928a41470c59cf8026853e0cf6141b2ab` | `93b5dbc916e5ef51fb1a991c721ad6c8d37e233b7821e21f67d3de4adde0278d` |
| `tests/test_rc6_297_preopen.py` | `9d4da45fa7e15c2208fa52af1315aedec8d81d04` | `1b7737db45bb052ffe46b545b72890adc759ffb019cca4029f889eb537a41924` |
| `tests/test_rc6_298_reader.py` | `6c8371701a642b4e7d97b8cd3ae297435f3428de` | `a8db7baf0562bc0bfa44cf3ed9e3c6a4c05ecb6bf95f80c5b18d05dc0c50076d` |
| `tests/test_rc6_299_rank.py` | `04fbffeb22794a21416396046acc8cd1174186e2` | `820f554526d1e1978cc8bdc2d848898ab1ba38653683d5d192f0c8f74897ea6e` |
| `tests/test_rc6_postflight_290.py` | `6629cce71dba09fde0910f06d2210f9fcf6a92c1` | `265ec0fbf8653cc8ff8a51f1ad10f97be3f9941288e814c4b6a266c36a3661a8` |
| `tests/test_rc6_architecture_import_debt.py` | `bcfdebdb2f6d6a09d370f650173af93f8a63b8e0` | `fde5d4d090c4489a3c909cc59886990eae126f4ca23a7fe75fed356c729d7927` |
| `tests/test_rc6_family_readiness.py` | `dced7b962f9a3ee58e4549bfb23eebace05084ac` | `3e1eb477befc4a0fb787f321a3083193fb19d8f5b87a7b878513c55e3882d2c5` |
| `tests/test_rc6_final_family_source_policy.py` | `0f6e3d7aa8afaf8a0b17214efd3d518db5455ba6` | `5275bc793e88503cc3e69a1c1d1877291213ee0b8b52811fd882575880dab711` |
| `tests/test_rc6_nocturnal_findings.py` | `ff01500538345918fdab7d50d4282ccac408d8d7` | `cb865cfdb8fe4af504365dbf8ec15bf22ab8742844d2a7d5c1f9b6fbff60961b` |
| `Retirado sin sustitución ejecutable` | `3d9229036b7e06961e23fe7ef94b5f5c91c63f64` | `ffc34703858d3bade87c0550c12b7e04c1e9acf7c1d19283ae28d2fea7a195e8` |
| `Retirado: 5 casos exclusivos del productor anterior` | `93ca6272d5aaededb94a42e585ac73ee5ae772f2` | `d541a8f6a47f7b0063c74cbf0b0fb1c4e7811d7cbd807774f3de47a50c584868` |

## EVIDENCIA, límites

- 144 PASS antes y 144 PASS después de la migración; conjunto de nodos
  normalizado idéntico, sin skips, fallos ni errores.
- 126 PASS de consumidores de reconciliación/compatibilidad y grafo, sin SDK
  externo; una prueba de safety SDK preservada y ejecutada aislada con el
  overlay histórico, PASS. Exacto nodeid en `ops/policy/sdk-archive-tests.json`
  no se altera. 45 PASS del guard y cinco nuevas regresiones PASS de la
  custodia negativa/ausencia del productor.
- Guard de arquitectura PASS; guard de retirados 997→936 referencias y
  240→225 rutas, **11→0 rutas de nombre prohibido**. Conserva REVIEW_REQUIRED
  para las 936 referencias residuales; no se declara limpieza total.
- Plan dual antes/después byte-idéntico, digest
  `22eb45b7ae7ddf8f0c378e4f272f0e36f16203721adf48a3e2a1b4e0f55f9082`,
  PROPOSAL_SOURCE_VERIFIED, no admisión, autoridad runtime ni GO.
- Suite ampliada del selector nativo: 12 PASS, un golden RED en el candidato;
  reproducido en checkout aislado del SHA base con la misma huella observada
  `7a13f32fa0e12b7fd93046db7060fac38d4e7123f3ee4863afdc18d44d678edf`
  vs esperada `65d7b0fe6af8e5497cfea8fab84870ce1c03fe97906b983672e3d0b530326a3c`.
  No se modifica este golden: el resultado exacto prueba preexistencia, no
  causa. Su RCA es un pendiente separado; no se acredita validación completa.
