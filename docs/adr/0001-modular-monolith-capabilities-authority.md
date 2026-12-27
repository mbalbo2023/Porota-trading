# ADR 0001 — Monolito modular por capacidades y autoridad PAPER

**ACEPTADO.** Decisión del propietario del 27-12-2026: retirar enteramente
el motor auxiliar. Diseño objetivo; la implementación, CI y runtime deben
acreditarse por separado. La versión anterior de este ADR permanece en el
[árbol de referencia](https://github.com/mbalbo2023/Porota-trading/blob/cb7ab710cacc084e0848da9f69062e39b67036be/docs/adr/0001-modular-monolith-capabilities-authority.md).
No volver a implementar la arquitectura anterior ni reciclar sus nombres.

## Autoridad y dependencias

- IOL REST: única adquisición operativa; contratos de identidad, moneda,
  plazo, reloj y procedencia. BYMA/A3/ROFEX complementan con evidencia.
- PAPER: dueño de selección, admisión, estrategias, caja, riesgo, entradas,
  salidas, fills simulados, liquidación y ledger. No consume una evaluación
  hipotética como parámetro, autorización ni veto.
- Contrafácticos: un job posrueda financiera auditada. Lee capturas factuales
  firmadas, produce un almacén independiente, no escribe el ledger. No hay
  servicio, worker residente, sesión IOL o captura analítica adicional.
- Auditoría de hitos retirada por mandato del propietario. Conservar
  controles directos PAPER, identidad, contabilidad, riesgo, runtime y release.
- Dashboard: lectura factual PAPER y cierre contrafáctico publicado. Sin
  fallback a un motor previo ni fabricación de resultados. NO_VERIFICADO
  cuando la evidencia independiente falta.
- Control: GitHub main es la única rama canónica de código. Branches de trabajo
  aisladas, PR, CI fuente independiente, artefacto inmutable, Predeploy
  bloqueante y promoción técnica sólo luego de la autorización vigente.
  Release intent HOLD hasta cierre de la transición. No órdenes reales.

## Organización objetivo (no confundir con paths ya migrados)

```
src/porota/
  contracts/       # identidad, relojes, moneda, hashes y recibos
  capabilities/
    market_data/   # adquisición IOL, cache, normalización
    selection/     # selección, cobertura, aptitud PAPER
    execution/     # estrategia, riesgo, entradas, EXIT, ledger
    treasury/      # renta fija, FCI, cauciones y liquidación
    counterfactual/# única evaluación retrospectiva
    reporting/     # proyección factual y cierres publicados
  domain/          # invariantes compartidas y puras
  adapters/        # puertos de transporte y fuentes
  storage/         # SQLite y artefactos por autoridad
  apps/            # observer, dashboard y jobs puntuales
ops/               # políticas, evidencia y contratos de release
scripts/           # herramientas acotadas del plano de control
tests/             # test unitario, integración, contrato, browser
docs/              # índice único, runbook, ADR, evidencia histórica
.github/workflows/ # catálogo mínimo y explícito
```

Mover por cohorte sólo después de mapear imports, datos de referencia,
contratos y comportamiento preservado. No generar una segunda implementación
para acomodar una carpeta. Evitar ciclos y dependencias ascendentes:
PAPER hacia contratos/datos; contrafáctico hacia hechos de PAPER; proyección
hacia fuentes read-only. El núcleo contrafáctico no es un motor de ejecución.

## Aprendizajes convertidos en acciones y regresiones

1. Una dependencia compartida puede arrastrar lógica hipotética al selector:
   conservar exclusivamente selección nativa y demostrar equivalencia en
   SQLite, incluyendo planes, hashes, capacidad, preopen y campos factuales.
2. Un informe de lectura no es un productor de hipótesis: la única evaluación
   se realiza al cierre desde captura v2; cierre v4, manifest y política
   versionados. El resultado monetario consume las comparaciones guardadas,
   no ejecuta nuevamente el cálculo ni reconstruye precios/umbrales futuros.
3. Un recurso obsoleto puede sobrevivir aunque se retire su UI: retirar
   servicios, entrypoints, timers, contratos, rutas y fixtures exclusivos.
   La custodia de evidencia histórica se comprueba por huella, no se borra.
4. Un workflow verde parcial no es una promoción: siempre conciliar
   colecciones, artefacto y recibos reales. La prueba negativa impide
   reintroducir componentes retirados en fuente, config o presentación.
5. Un test histórico de un componente retirado debe clasificarse por
   identidad. Si contiene seguridad, PAPER o conciliación, migrar la
   regresión; nunca aceptar un verde por una exclusión indiscriminada.
6. Reloj de cierre: día auditable, BYMA/A3/US cerrados y slot canónico.
   Una recepción idéntica ya publicada no vuelve a evaluar. Fuera de
   ventana, fines de semana y feriados, denegar antes de tocar el writer.

## Criterio de cierre

Guard de retiro íntegro y arquitectura con ciclos/dependencias revisados;
tests fuente y navegador verdes; ningún archivo/entrypoint activo del motor
retirado; único candidato y único artefacto; confirmar topología instalada
observer+dashboard, ausencia de workers/timers obsoletos y consistencia
PAPER/contrafácticos mediante evidencia física. CPU/RAM, DB, workers y
timers se miden antes/después, no se estiman como ahorro logrado.
