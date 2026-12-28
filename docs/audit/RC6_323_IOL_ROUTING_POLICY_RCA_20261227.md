# RC6 #323 — RCA de autoridad declarativa en routing (2026-12-27)

**Alcance:** fuente local, PAPER/SHADOW. Base
`01393f965031fcc9a2ad9479382a5a1b97bae50a`, árbol
`22b7017b8871a773de8589577fdea70258409306`.
No constituye un cambio de proveedor, promoción, cobertura, readiness, ni
prueba de runtime.

## ERROR → RCA

El contrato `RC6_FAMILY_OBSERVATION_POLICY_V3` de `strategy_route` aún
declaraba `PPI_PRIMARY_IDENTITY_CONTRACT`. La proyección de mediciones del
selector PAPER copiaba ese texto para todas las familias, incluso sin
inventario; no incorporaba la versión del contrato de routing. La política
vigente del árbol declara `operational_market_provider: IOL_REST`, impide
rutas retiradas, e impide que procedencia histórica otorgue autoridad
operativa. El AGENTS.md vigente especifica el retiro de PPI/PPI Watch. El
texto del routing no correspondía a esa política; no demuestra por sí solo
que una consulta a PPI se haya realizado ni que una identidad sea operable.

## FIX → GUARD

- Versionar como V4 la descripción de la política requerida:
  `IOL_REST_EXACT_IDENTITY_REQUIRED; EXACT_IDENTITY_COMPLEMENTS_WITH_PROVENANCE`.
  Es declarativa, no prueba efectiva de procedencia, frescura, suficiencia de
  datos, ni permiso de entrada.
- La proyección de familias de nuevas mediciones incorpora `policy_version`
  junto a `source_authority`; se mantiene el esquema de mediciones v1 porque
  es un campo aditivo de metadata. No se cambian selección, conteos, señales,
  muestras, cadencias, lifecycles, estados, ni `entry_authority=false`.
- Routing es consumido por el orchestrator, la cobertura, el motor PAPER y
  vistas de capacidad; ninguna de esas decisiones usa el texto para conceder
  permiso. El productor de las mediciones actuales es el selector PAPER;
  las vías de lectura comprueban SHA/árbol y digest de la evidencia, no
  recalculan el contrato. No se cambia ningún lector ni retención, ni se
  reetiquetan recibos persistidos. El contrato histórico independiente
  `rc6_source_authority_contract.py` V1 queda intacto.
- La prueba de regresión comprueba la metadata V4 para todas las familias,
  incluso en escenarios degradados o sin planes, y mantiene cuatro goldens
  completos independientes; una prueba de un recibo sintético V3 verifica
  que su metadata, digest y bytes siguen intactos y que no se acepta con las
  coordenadas de otro release.

## TEST / evidencia de paridad histórica

Para no rebasar los goldens a partir de la implementación bajo prueba, se
extrajeron con `git show 01393f965031fcc9a2ad9479382a5a1b97bae50a:<ruta>` los
dos módulos históricos `rc6_dynamic_universe/routing.py` y
`rc6_dynamic_universe/selection_measurement_contract.py`. Se ejecutaron en
módulos separados con `__package__="rc6_dynamic_universe"` y se sustituyó
el `strategy_route` importado del kernel histórico exclusivamente por
`historical_routing.strategy_route`. Con los mismos cuatro casos existentes
del test `test_measurement_kernel_matches_frozen_source_measurements`:

1. Verificar digest histórico igual al golden previamente congelado.
2. Copiar el resultado histórico y, para cada familia, verificar que contiene
   el texto V3 y carece de `policy_version`; modificar sólo esas dos claves
   con los literales V4 indicados arriba.
3. Comprobar la igualdad del objeto histórico transformado y del objeto
   devuelto por el kernel activo; congelar el digest de la transformación
   independiente.

| Caso | Digest previo verificado | Digest derivado independientemente |
|---|---|---|
| Base | `ee61d959f400acb424eae9a78c4061e76117897e3e484d1563297afaf38a4ea8` | `30cc326cc40732332bde23a1d5698a3213bc87ef5e0489f0f322ab472d4882a2` |
| Señal y transición nativas | `73987b94b7fee5b6dc8b55a4e3d7ecf7f09074ab2c9787276572c7e1e064adf0` | `30f184dac907fd6067728688e3f245db7edd11a9c7ad052ce824a3c9594c2bec` |
| Falta SCALPING | `5fe42a378f5c79e2ba7dce03c0ca0aecb58598fef4f8c890f0475942dc1b9ccc` | `35507421293c535e42ac3114c75f14e1d72b8779e1f5c37dd877343ee4d57557` |
| Sin planes | `714df0f99fecb9d56b445d081d523e52faa194053a24bb1d22c407fcd31e1e3e` | `168d9edd276b859d3acf81ed507cc72472d7e2d40651fbc5aa8727e75acbf153` |

Resultado de la comparación completa: 4/4 objetos idénticos tras la única
transformación descrita. Los resultados fuente locales no acreditan el
artefacto de distribución, CI remoto, ni comportamiento de runtime.

Regresión focal local (venv Python 3.12, extensión JSON nativa del mismo
fuente C): 82 casos principales y 41 subpruebas, cero fallos/errores/omisiones,
exit 0. Suites: selección/trace, dashboard de selección, límites de alias,
hold ETF, runtime familiar y los diez casos de política familiar. Reporte
JUnit SHA256 `e8413c1394c1524fe6cc6175c9f6db58c74d6618593ef6d538e393062ae89ccf`.
El escenario V3 es sintético y no representa una descarga de producción.
