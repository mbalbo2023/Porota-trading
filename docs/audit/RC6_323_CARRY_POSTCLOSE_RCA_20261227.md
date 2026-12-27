# RC6 #323 — spot carry gap sensitivity fuera de rueda
**2026-12-27 · WRITE_OWNER local aislado, #980/8131469617 · base exacta
`338325dfb64ff21fa225355b517208357507192a`, tree
`97294a465ee93b35ca3a498f29cf56311753d0dd`.**

## ERROR → RCA

La evaluación viva de EOD `rc6_spot_carry._risk`, dentro del
`BEGIN IMMEDIATE` de `supervise_carry`, calculaba los escenarios
económicos y el stress necesarios para decidir PAPER, y además evaluaba
la sensibilidad no vinculante flat-gap y leave-one-session-out. Esa última
rama persistía una decisión alternativa `SHADOW` en el recibo factual.
La ruta viva ya no debe realizar aprendizaje contrafáctico. La sensibilidad
era útil (dependencia de una sola sesión favorable), por lo que borrarla
sin sustitución perdería evidencia; promoverla a PAPER alteraría autoridad.

## FIX → GUARD

- El cálculo factual de `same_day`, `reference`, `scenarios`, media,
  stress, ventaja, veto y reserva PAPER queda intacto. No se alteran señales,
  fees, precios, tiempos de gestión, decisiones ni cantidades. Capturar
  sólo los netos ya calculados como `gap_inputs`, schema
  `rc6.carry-gap-inputs.v1`: lista ordenada y número de sesiones. No hay
  cálculo de decisión alternativa en PAPER y no se agrega I/O.
- Reutilizar la única ejecución programada ya existente del materializador
  contrafáctico `rc6_counterfactual_close.materialize()`: guardas del
  calendario, fuente PAPER exacta, cero órdenes reales, simulation, lock
  exclusivo, estado cerrado, snapshot SQLite read-only, revalidación de
  identidad y commit de la transacción de aprendizaje. Sin timer, daemon,
  workflow, proceso separado ni cambio de schema PAPER.
- Captura en el mismo snapshot source BEGIN que el manifest de decisión,
  con metadata acotada y relojes ISO conscientes de zona convertidos a ART
  (no filtrar la rueda por fecha lexical). Recibo nativo y evento
  `PAPER_SPOT_CARRY` deben coincidir byte a byte, identidad exacta del lote
  PAPER, reloj de evaluación y de la rueda, evento único, sin claves JSON
  duplicadas. Detectar evento nuevo huérfano, fila/evento alterado o ausente,
  números no finitos o fuera de cota; revalidar media/stress/ventaja del recibo
  desde los netos congelados antes de calcular sensibilidad.
- Publicar resultados de aprendizaje independientes en
  `carry_gap_evaluations` dentro de la misma transacción diaria, keyed por
  closure y paper_id; recibo original exacto y SHA256, reloj de captura y
  publicación, resultado observe-only. No hay consumidor PAPER. Reconciliar
  append-only: un recibo previamente publicado no puede cambiar ni desaparecer.
  La evidencia histórica con `gap_sensitivity` o sin nuevos inputs no se
  reevalúa ni se modifica; contratos históricos de entry, digest, revisión y
  recibo diario ALREADY_PUBLISHED no cambian.
- Los recibos PAPER EXIT posteriores a cálculo de riesgo conservan inputs
  factuales y se comparan posrueda sin modificar su decisión. EXIT temprano
  sin inputs no es una evaluación. Una sola sesión mantiene NO_VERIFICADO
  para leave-one-out; con dos o más se conserva la misma fórmula anterior.

## Límites deliberados y custodia

- El nuevo campo copia como máximo 512 escenarios, números Decimal finitos
  con máximos 128 dígitos/exponente absoluto 128. El calendario nativo
  auditado actualmente sólo cubre 2026 y produce como máximo un par por
  sesión histórica; superar la cota en calendarios/fixtures futuros deja
  evidencia `CARRY_GAP_INPUT_BUDGET_EXCEEDED`/NO_VERIFICADO sin truncar,
  recortar el universo ni afectar PAPER. Es una decisión técnica conservadora,
  no una nueva política operativa.
- Cada lectura posrueda acota metadatos a 20.000 filas por ledger/eventos,
  512 por sesión, recibo a 256 KiB, contenido fuente contabilizado a 8 MiB
  por sesión, tiempo dentro de los 20 s del manifest preexistente y del
  deadline global de 75 s. No se abre una segunda ventana temporal para
  evaluación; progress handlers y límites hacen fallar cerrado.
  `paper_spot_carry` no tiene índice temporal: scan estrecho, sin afirmar
  costo de producción; los eventos usan un único scan por tipo, elegible
  para el índice canónico `idx_rc6_paper_event_type_at_jd`, y fetch por PK.
  Medir carga/duración sobre DB real y, si fuera necesario, diseñar el índice
  de carry con scope de migración aparte. No se toca ese schema en este delta.
- Un workspace histórico sin tablas/input nuevos no se considera corrupto
  por ausencia; ausencia de fila/recibo/evento correlacionado con input
  nuevo o previamente publicado bloquea la publicación. No se afirma
  cobertura de datos a partir de cero filas de aprendizaje.
- SHA256 y duplicado exacto son integridad dentro del trust boundary PAPER:
  **no** firma externa de origen; una modificación coordinada de ambos
  recibos antes de primera publicación que también satisface los hechos
  reconciliados no puede detectarse necesariamente. No se reabre ni
  revalora `market_snapshots`, no se reconstruyen comisiones ni datos
  históricos que hayan sido podados. Se confía en los netos factuales ya
  calculados bajo el mismo ledger PAPER; se conserva el bruto exacto en
  learning además del hash. Una alteración posterior de la evidencia
  fuente se detecta en la próxima reconciliación, no se repite el daily
  cut cerrado. Sin mutaciones de PAPER por learning.
- El cálculo Decimal utiliza el mismo contexto por defecto: inspección
  de llamadas productivas no encontró mutación global, sólo contextos
  locales de módulos ajenos. Si la media/stress/ventaja no reconcilia se
  rechaza, no se infiere.

## TEST / EVIDENCIA

RED genuino previo al fix: caso real de única sesión ganadora falló porque
PAPER persistía `gap_sensitivity`; caso del materializador falló por
ausencia de la tabla de aprendizaje. Casos nuevos prueban:
- fixture real PAPER via broker/exit supervisor y materializador DIARIO
  de 2026-12-02 sin modificar guards: decisión factual CARRY, alternativa
  EXIT sólo posrueda, recibo PAPER idéntico;
- EXIT por risk gate, EXIT temprano, única sesión, dos sesiones,
  recibos históricos, cap con PAPER intacto, repetición daily inmutable;
- hash del bruto exacto, divergencia de evento/reloj/identidad/stress,
  duplicación JSON/evento, número NaN/exponente extremo, reloj offset
  que cruza el día lexical, evento huérfano, cap agregado, mutación o
  borrado en reconciliación siguiente;
- reutilizar pruebas de carry, maxhold/scalping, materializador, learning
  y dashboard existentes; guardas de arquitectura y autoridad transitiva
  PAPER→postclose sin nueva deuda.

## Estado

DESARROLLADO/COMMIT local únicamente; no GitHub mutation, no deploy,
no Droplet, sin runtime certificado. NO_VERIFICADO latencia/disco/CPU
en producción y publicación posrueda efectiva; mantener HOLD y candidato
integrado único. Hallazgo aparte (no atribuir a este fix): para fixture
2026-08-28 `postclose_window` era 17:23–17:30 ART, mientras A3 RFX20 y
ACCIONES estaban OPEN; `scheduled_due` no admite esa rueda. Registrar
auditoría de calendario por owner independiente; no cambiar horario aquí.

Ejecución final aislada con Python 3.12 / pytest del entorno existente,
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, sin levantar servicios:
- 179 PASS / 12,70 s: `test_rc6_spot_carry`, `test_rc6_302_scalping_max_hold`,
  `test_rc6_counterfactual_close`, `test_rc6_counterfactual_retirement_boundary`,
  `test_rc6_counterfactual_learning`, `test_rc6_counterfactual_results`,
  `test_rc6_live_entry_profiles`, `test_rc6_results_dashboard`,
  `test_rc6_signal_comparison_278`.
- 2 PASS / 10,79 s: `test_current_static_debt_cannot_grow_or_be_silently_reintroduced`
  y `test_product_paper_has_no_possible_postclose_authority_import`.
- `git diff --check` limpio. No se ejecutó suite integral ni CI; no se
  afirma deploy o runtime.
