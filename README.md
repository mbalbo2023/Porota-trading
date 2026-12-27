# Porota Trading RC6

Sistema de análisis y simulación para el mercado argentino.
**PAPER/SHADOW ONLY**: modo esperado `PRODUCTION_PAPER / SIMULATION`, rutas de
órdenes reales bloqueadas y requisito `real_orders_sent=0`.

## Documentación vigente

El [índice de autoridad y vigencia](docs/ACTIVE_DOCUMENTATION.md) distingue
reglas activas, referencias técnicas, evidencia y documentos históricos.

## Trabajo y operación

GitHub y GitHub Actions son el plano de control. Trabajar en ramas aisladas,
revisar el cambio y reunir los frentes en un candidato. En
`SOURCE_BRIDGE_HOLD` no hay ref de release autorizado. Tras el corte comprobado
a la rama objetivo main, Predeploy construye una imagen y prueba ese mismo
paquete; Promote la instala sin reconstruirla. El bootstrap del entorno
rootless es independiente del release.

El repositorio contiene código y evidencia de distintas fechas. Confirmar los
SHA de `main`, producto y candidato antes de una acción; el HEAD de una rama no
certifica qué está instalado. Las ejecuciones y recibos actuales determinan el
estado: [Actions](https://github.com/mbalbo2023/Porota-trading/actions),
[PRs abiertos](https://github.com/mbalbo2023/Porota-trading/pulls),
[continuidad](https://github.com/mbalbo2023/Porota-trading/issues/1093) y
[ownership](https://github.com/mbalbo2023/Porota-trading/issues/980).

IOL REST es la integración operativa de mercado. PPI y PPI Watch fueron
retirados del alcance operativo por decisión del propietario; no se reactivan
ni se requieren para validar un release. Sus referencias históricas y campos
de compatibilidad no prueban un proceso activo. Market Watch READ_ONLY de
GitHub era un monitor distinto: sus definiciones y las de A358 se conservan en
el [manifiesto de retiro de fuente](ops/policy/retired-workflows.json),
fuera del catálogo ejecutable compacto de este árbol. A386 conserva sólo la
observación del scheduler nativo de GitHub, no de host o mercado; la sustitución
física y de alertas queda NO_VERIFICADO. Esto no revoca rutas de refs históricos
ni acredita retiro remoto. Los cambios son fix-forward; la documentación
por sí sola no instala servicios, acredita ausencias físicas ni autoriza
operaciones reales.
