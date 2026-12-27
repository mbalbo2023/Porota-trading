# RC6 #323 — clasificación actual y proyección histórica de familias v2

Base exacta `7d45f854b934e38d2f54c1fe30bce06e69c88732`. Trabajo de fuente y
pruebas locales; sin exposición de credenciales, publicación, proveedores ni
operaciones sobre el Droplet.

## ERROR → RCA → FIX

El dashboard actual consumía los nombres de roles del reporte histórico v2,
a pesar de que los tres espacios exploratorios son referencias sin autoridad
de admisión PAPER. Cambiar esos nombres globalmente habría mutado el contrato
histórico y los bytes de reportes reproducidos. La autoridad de ejecución no
estaba concedida por esas etiquetas; se trata de un desacoplamiento semántico.

- `active_family_role()` es el único clasificador de familia y padre. Devuelve
  `BENCHMARK_REFERENCE_ONLY` para índices y `CROSS_BORDER_REFERENCE_ONLY` para
  las demás referencias transfronterizas, sin padre PAPER. Las familias
  canónicas, contextos y padres permanecen idénticos.
- `family_role()` conserva la interfaz histórica, traduciendo exclusivamente
  los dos nombres de referencia al vocabulario exacto anterior. `evaluate()`
  mantiene el esquema v2 y sus tres proyecciones históricas de roles sin
  modificar campos, estados, autoridad ni nombres de reporte.
- Los dos lectores del dashboard usan exclusivamente `active_family_role()`.
  Se conserva la normalización de inventario y el agrupamiento de letras y
  subtipos FCI; las referencias exploratorias no se cuentan como familias
  operativas independientes.
- Sólo se reconoce el span de la función de traducción histórica por SHA256
  exacto `162a59b4c761642b269d625333b877566c2c25fd52a92a30c2a346dd954a23ac`.
  El guard sigue rechazando una nueva aparición del mismo literal fuera de
  ese span y un cambio del propio span. No se clasificó el archivo completo
  ni se modificaron reportes o fixtures históricos.

## GUARD → TEST → EVIDENCIA

12 regresiones RED (10 clases/padres, separación del consumidor y custodia
exacta); el control de reporte histórico pasa antes del cambio. 13/13 GREEN
con el cambio. Un reporte v2 con 19 familias y 10 instrumentos preserva la
serialización JSON canónica SHA256
`d62b54171a80d5a8051dd68956ffe1ee42797584ba6e844eed4038cda78c4a54`, medida
sobre la base y verificada en el nuevo candidato. Se conservaron las
aserciones históricas originales.

211/211 pruebas aprobadas, 0 errores, 0 omitidas en ocho módulos focalizados:
readiness, dashboard de control, guard de retiro, proyección pública, claridad
de catálogo, consolidación, identidad de referencia y retiro del selector.
JUnit SHA256 `ebe0170c6f3e5becb46e02acbf337fb8d2e54e6076b7f535128019f9de8ec58e`.

Estado: DESARROLLADO y probado manualmente fuera del host. No acredita un
artifact ni ejecución del pipeline; runtime y despliegue NO_VERIFICADO.
