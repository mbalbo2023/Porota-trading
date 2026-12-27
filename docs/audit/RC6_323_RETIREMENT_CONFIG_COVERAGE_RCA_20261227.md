# RC6 #323 — cobertura del guard de retiro sobre todo el árbol rastreado

WRITE_OWNER #980/8130536248, base exacta
`27e0e2848ec6abfbe9cfce21b0659701e4ea158c`,
tree `fb2b334dc507dc161701681a245486dcdf1070b2`.
Cambio de fuente y QA local. No GitHub host action, proveedor, ni servidor.

## ERROR → RCA

El escaneo de retiro excluía todo nombre que no coincidía con una lista de
extensiones. En particular, `.env.example` conservaba la antigua variable
de aislamiento de Yahoo sin que el guard la contara. El mismo bypass omitía
otros archivos de entorno, Dockerfiles con sufijo, ejecutables sin extensión
y texto con extensiones de respaldo o documento. Adicionalmente, una ruta
rastreada que desaparecía, o cuyo directorio padre era un alias simbólico,
podía ser reportada limpia. La guardia se ejecutaba sobre nombres, no sobre
el contenido de **todo** el árbol registrado.

Reproducción RED: 12 casos específicos fallaron antes del cambio
(`retirement-27e0e-red.log`), incluidos alias, ausencia de ruta,
UTF-8 inválido y custodia binaria; ninguno intenta abrir mercado o servidor.

## FIX → guard permanente

- Leer y escanear todo archivo Git-rastreado UTF-8, cualquiera sea su
  extensión; negar ausencia, alias de archivo o ancestro, CERO/NUL y bytes
  no-textuales inesperados de manera explícita y fail-closed.
- No se permite una exención por extensión ni un directorio de binarios.
  Los cuatro archivos binarios históricos existentes (dos PDF de backtest,
  un censo JSONL comprimido y un ZIP de métricas de PR/Actions) se conservan
  exclusivamente por nombre exacto y SHA-256 en la custodia. La lista de
  entradas ZIP inspeccionada consiste en documentación y métricas, no
  invocadores operativos. Archivo faltante, alias o bytes alterados deniega.
- Sustituir la variable heredada por `YFINANCE_RESEARCH_ONLY` en fuente,
  metadatos de configuración y ejemplo de entorno. El valor predeterminado
  es true; cualquier valor inválido también falla cerrado. Sólo false
  explícito puede afectar el comportamiento de investigación fuera de PAPER.
  La identidad fija de la release `PRODUCTION_PAPER`, que veta tanto la
  caché Yahoo como el transporte, impide que cualquiera de esos valores
  habilite Yahoo en PAPER. No se consulta Yahoo ni se recupera configuración
  antigua del servidor.
- Cuatro helpers de aserción nombrados por el componente retirado, usados
  sólo por las pruebas de reconciliación, identidad A3, nominales y planner
  histórico, ya no se exportan del source productivo. Las cuatro pruebas
  conservan cada condición directamente, más sus controles de imports
  DB/network/routes; no se eliminó ningún caso ni capacidad de cálculo.

## TEST → evidencia

Python 3.12.16 del venv recuperado, overlay SDK histórico únicamente en
`PYTHONPATH` local para los tests de compatibilidad. Sin credenciales
reales ni actividad de host.
- 12 RED previos; los 12 están incluidos en el conjunto posterior.
- 144 casos de siete módulos (guard, Yahoo, seguridad operativa, los
  cuatro consumidores offline) PASS en 4.18 s, 0 fail/error/skip.
  JUnit `retirement-27e0e-focal.xml`.
- Un intento temprano de suite focal falló por ausencia del SDK histórico
  en el venv; el overlay versionado recuperado permite reproducir la suite
  de compatibilidad sin instalar dependencia operativa nueva.
- Escaneo exacto inicial: 936 coincidencias / 225 rutas. Después: 912 /
  212, con extensión de cobertura a todos los archivos UTF-8, incluidas
  las configuraciones antes omitidas. No aparecieron nuevas faltas de
  custodia ni encoding; las 912 coincidencias remanentes requieren revisión
  factual; no son 912 procesos ni defectos runtime probados.
- El control general continúa REVIEW_REQUIRED: no se rebaja ni promueve
  un resultado rojo por reducción de coincidencias. Suite integral,
  autoridad, estado físico y deploy permanecen NO_VERIFICADO.

Lección: una guardia de retiro basada sólo en sufijos no puede certificar
configuración ni nombres de entrada; el inventario de Git debe ser el
universo y la única excepción debe poseer custodia exacta verificable.
