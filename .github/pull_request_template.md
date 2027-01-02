## Cambio y motivo

[Autoridad y alcance actuales](../docs/ACTIVE_DOCUMENTATION.md).

Describir el problema, el cambio y el comportamiento resultante.

## Ownership

Completar estos campos con el scope de esta PR y la declaración activa en
[el registro de ownership vigente](https://github.com/mbalbo2023/Porota-trading/issues/1502).
El [registro histórico #980](https://github.com/mbalbo2023/Porota-trading/issues/980)
queda sellado; consultar siempre la época vigente fijada por el workflow de main
protegido. Un recibo de una época anterior no autoriza una nueva PR.
La lista de paths incluye archivos eliminados y ambos lados de un rename.

Workstream ID: [identificador]
Owner declaration URL: [URL del comentario activo]
Work branch: [rama head de esta PR]
Base SHA: [SHA completo actual de la base]
Scope paths: [paths exactos separados por comas]

## Reutilización obligatoria y destino del PR

Antes de escribir código: inventariar HEAD, ramas, PR previos abiertos/cerrados,
issues, parches locales, tests y workflows para este defecto. Enlazar la solución
parcial recuperada o justificar con evidencia por qué no sirve. No duplicar código
ni abrir otro PR por la misma solución.

Declarar owner y disposición del PR (`INTEGRAR`, `COMPLETAR`,
`RETENER_CON_CAUSA`, `SUPERSEDIDO_CON_REFERENCIA` o `CERRAR_CON_EVIDENCIA`),
siguiente acción y plazo. Ningún PR queda sin responsable ni se elimina por edad.

## Evidencia y revisión

Indicar qué se verificó, con su SHA y resultado, y qué sigue NO_VERIFICADO.
Explicar limitaciones y riesgos que afecten la revisión. Distinguir SHA/árbol,
CI de control y aplicación, paquete/manifest/digest exactos, y evidencia física
de instalación, salud y comportamiento. No inferir uno de otro. La configuración
`CONFIGURED_MAIN / GITHUB_MANAGED_V1` exige CI exacta de main protegido y
Predeploy/Promote manuales con vinculación GitHub API. No acredita release,
protección remota efectiva ni runtime por sí sola. Otros escritores siguen HOLD.
Un cambio puramente Markdown no construye ni despliega.

Si corrige un incidente: ERROR → RCA → FIX → GUARD → TEST/CI/PREFLIGHT →
EVIDENCIA; enlazar la causa demostrada, la regresión permanente y su resultado
exacto. Con causa o prueba pendiente, declarar NO_VERIFICADO y el próximo paso.

Se mantienen PAPER ONLY, PRODUCTION_PAPER / SIMULATION, bloqueo de órdenes
reales y FIX-FORWARD. PPI y PPI Watch están retirados del alcance operativo;
no reactivar rutas/credenciales legacy. IOL REST es fuente operativa; preservar
nomenclatura histórica como compatibilidad, no como autoridad. Toda acción
sobre el host exige DEPLOY_OWNER exclusivo y el flujo autorizado. Los valores
observados de runtime requieren evidencia actual; esta plantilla no los certifica.
Mercado cerrado no veta deploy técnico 24×7, pero identidad contenedor/controlador,
manifest, PAPER/0 y health siguen bloqueantes. Cotización/libro nativos de IOL
disponibles para la próxima rueda: registrar instrumento, owner, plazo y Acción
de QA; no promover a READY por ausencia de datos ni reactivar Current/Book PPI. `NO_VERIFICADO` no es cierre ni licencia para inventar PASS.
